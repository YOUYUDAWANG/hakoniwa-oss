"""跟着年轮的变更流（/v1/changes），让「人生」里的快照跟得上：

- 记下被关掉的事实（取代、退役、判错、到期）进 nenrin_closed，简报和建议据此标「之后有变化」。
- 建议要取代的那条事实已经被别人关了：建议自动作废（status=expired），不再拿过时的事问用户。
- 派出去的活，原待办在年轮里被关掉（agent 做完后取代了它）：这件派活记成「待核验」，带上新那条的编号（closed_dispatches）。
- 顺带（chores）：没同步进年轮的目标重试（goal_sync.retry）；采纳后执行到一半断掉、一直停在 running 的建议标成「结果不确定」（stale_running）。

变更流只由 events.pull_nenrin 一个消费者拉、一份游标（2026-11-15 规范 4）：它每拉到一页，在同一个事务里先交给这里的
take_changes，再进事件表。这里不自己拉、不存游标。下面每一步都可以重放：同一页处理两遍结果一样（见各函数的说明）。
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime
from typing import Any

import asyncpg

from . import apns, clock, domains, event_coalescer, goal_sync
from .nenrin import NenrinClient

log = logging.getLogger("hakoniwa.follow")
REF_RE = re.compile(r"#(\d{1,7})")


async def take_changes(conn: asyncpg.Connection, changes: list[dict[str, Any]]) -> dict[str, int]:
    """处理一页年轮变更（调用方开好事务）。重放安全：nenrin_closed 只往更晚的关闭时间改；作废建议、派活待核验只改还在
    open/later、queued/running 的；目标跟进到新事实只改还指着旧编号的；目标进展按「[年轮 #编号]」查重。"""
    rows = [(c["fact"]["id"], c["kind"], c.get("closure_kind"), c.get("superseded_by"), datetime.fromisoformat(c["at"]))
            for c in changes if c["kind"] in ("closed", "expired")]
    created = [c["fact"] for c in changes if c["kind"] == "created" and isinstance(c.get("fact"), dict)]
    expired = 0
    if rows:
        closed_ids = [r[0] for r in rows]
        await conn.executemany(
            """INSERT INTO nenrin_closed(fact_id, kind, closure_kind, superseded_by, closed_at) VALUES ($1, $2, $3, $4, $5)
               ON CONFLICT (fact_id) DO UPDATE SET kind=EXCLUDED.kind, closure_kind=EXCLUDED.closure_kind,
                 superseded_by=EXCLUDED.superseded_by, closed_at=EXCLUDED.closed_at
               WHERE nenrin_closed.closed_at < EXCLUDED.closed_at
                  OR (nenrin_closed.closed_at = EXCLUDED.closed_at AND EXCLUDED.kind='closed')""", rows)
        expired = await expire_suggestions(conn, closed_ids)
        await closed_dispatches(conn, closed_ids)
        await event_coalescer.cancel_closed_nenrin(conn, closed_ids)
        if expired > 0:
            rem = int(await conn.fetchval(
                "SELECT count(*) FROM butler_items WHERE mode='suggested' AND (status='open' OR (status='later' AND snooze_until <= $1::date))",
                clock.today(),
            ) or 0)
            await apns.enqueue_decide_sync(conn, rem, tag=f"follow-{closed_ids[0]}")
    if rows or created:
        await sync_goal_facts(conn, rows, created)
    return {"closed": len(rows), "expired": expired}


async def chores(pool: asyncpg.Pool, nenrin: NenrinClient | None, today: str) -> None:
    """不靠变更触发的两件事，由变更流那个循环定期调（原来 run_follow 每 15 秒一轮）。出错往上抛，调用方记日志、不写 follow 心跳。"""
    if nenrin is not None:
        g = await goal_sync.retry(pool, nenrin, today)
        if g["ok"] or g["failed"]:
            log.info("goal sync retry: %s", g)
    async with pool.acquire() as conn:
        if n := await stale_running(conn):
            log.warning("marked %s butler items as uncertain (stuck in running)", n)


async def expire_suggestions(conn: asyncpg.Connection, fact_ids: list[int]) -> int:
    """等用户定的建议，要取代的那条已经关了：作废。"""
    rows = await conn.fetch(
        """UPDATE butler_items b SET status='expired', decided_at=now(), decided_by='follow',
             result = '要取代的年轮 #' || b.basis || ' 已经' || CASE WHEN c.superseded_by IS NOT NULL THEN '被 #' || c.superseded_by || ' 取代' ELSE '关掉' END || '，这条建议作废了'
           FROM nenrin_closed c
           WHERE c.fact_id = b.basis AND b.basis = ANY($1::bigint[]) AND b.mode='suggested' AND b.status IN ('open', 'later')
           RETURNING b.id""", fact_ids)
    return len(rows)


async def closed_dispatches(conn: asyncpg.Connection, fact_ids: list[int]) -> int:
    """事实关闭只是生命周期事件，不是执行验收；保留原因，等待核验。"""
    rows = await conn.fetch(
        """UPDATE butler_items b SET exec = b.exec || jsonb_build_object('state', 'needs_review',
             'closure_kind', c.closure_kind, 'closure_event', c.kind,
             'closed_by', c.superseded_by, 'closed_at', c.closed_at)
           FROM nenrin_closed c
           WHERE c.fact_id = b.basis AND b.basis = ANY($1::bigint[]) AND b.mode='suggested' AND b.status='accepted'
             AND b.exec->>'state' IN ('queued', 'running')
           RETURNING b.id""", fact_ids)
    return len(rows)


def _goal_title_mentioned(title: str, text: str) -> bool:
    """短目标名（3-5 字，如「学英语」「找工作」）容易误撞日常闲聊，要求明确引号标出；>=6 字才允许子串匹配。"""
    t = (title or "").strip()
    if len(t) < 3:
        return False
    low_t, low_text = t.lower(), text.lower()
    if len(t) >= 6:
        return low_t in low_text
    return f"「{low_t}」" in low_text or f"《{low_t}》" in low_text


async def sync_goal_facts(conn: asyncpg.Connection, closed_rows: list[tuple[Any, ...]], created_facts: list[dict[str, Any]]) -> int:
    """外部 Agent（如 Grok Bot、爱丽丝、Claude）在年轮里改了目标事实或写了新成果时，自动回流到「箱庭」的目标与进展：
    1. 目标关联的 nenrin_fact 被取代时，把 goals.nenrin_fact 跟进到新事实编号；
    2. 外部 Agent 新写的 verified 事实如果明确提到某个进行中目标的标题（且不是 hakoniwa 自己写的），自动记一笔幂等的 goal_logs 进展。"""
    synced = 0
    created_versions = {
        int(f["id"]): int(f["version"])
        for f in (created_facts or [])
        if f.get("id") and f.get("version")
    }
    for fid, _kind, _ckind, sup_by, _at in closed_rows:
        if sup_by:
            new_ver = created_versions.get(int(sup_by))
            if new_ver is not None:
                n = await conn.execute(
                    "UPDATE goals SET nenrin_fact=$2, nenrin_version=$3 WHERE nenrin_fact=$1",
                    fid, sup_by, new_ver,
                )
            else:
                n = await conn.execute(
                    "UPDATE goals SET nenrin_fact=$2, nenrin_version=COALESCE(nenrin_version, 0) + 1 WHERE nenrin_fact=$1",
                    fid, sup_by,
                )
            if n != "UPDATE 0":
                synced += 1
    if not created_facts:
        return synced
    active_goals = await conn.fetch("SELECT id, title, nenrin_fact, updated_at FROM goals WHERE status='进行中'")
    if not active_goals:
        return synced
    for f in created_facts:
        fid = f.get("id")
        text = str(f.get("text") or "").strip()
        by = str(f.get("created_by") or "")
        cat = str(f.get("category") or "")
        if not fid or not text or any(tag in by.lower() for tag in ("hakoniwa", "alife", "nijika-home")) or by in ("箱庭", "人生"):
            continue
        written_at = f.get("created_at")
        # Replay is useful for missed logs, but an old fact must not undo a later local edit.
        written_at = datetime.fromisoformat(written_at) if written_at else None
        for g in active_goals:
            if g["nenrin_fact"] == fid:
                for st in domains.GOAL_CLOSED:
                    if re.search(rf"状态[:：]?\s*{re.escape(st)}", text) and (written_at is None or written_at >= g["updated_at"]):
                        await conn.execute("UPDATE goals SET status=$2, updated_at=now() WHERE id=$1 AND ($3::timestamptz IS NULL OR updated_at <= $3)", g["id"], st, written_at)
                        synced += 1
                        break
            elif cat == "verified" and _goal_title_mentioned(g["title"], text):
                tag = f"[年轮 #{fid}]"
                exists = await conn.fetchval("SELECT 1 FROM goal_logs WHERE goal_id=$1 AND note LIKE $2 || '%'", g["id"], tag)
                if not exists:
                    ev_date = date.fromisoformat(str(f.get("evidence_date"))[:10]) if f.get("evidence_date") else clock.today()
                    await conn.execute(
                        "INSERT INTO goal_logs(goal_id, on_date, note, created_by, source) VALUES ($1, $2, $3, $4, 'nenrin')",
                        g["id"], ev_date, f"{tag} {text[:240]}", by or "nenrin",
                    )
                    synced += 1
    return synced


async def stale_running(conn: asyncpg.Connection, minutes: int = 15) -> int:
    """采纳后执行到一半断掉（服务重启、网络断）：不自动重做，免得做两遍；标成结果不确定，让人去年轮、中台核对。
    4B：同时把 effect_state 记为 unknown，禁止盲目重派。"""
    rows = await conn.fetch(
        """UPDATE butler_items
           SET status='failed',
               result=left('执行中断，结果不确定：请到年轮或中台核对这件事做没做，再决定要不要重提。' || result, 500),
               exec = exec || jsonb_build_object(
                   'effect_state', 'unknown',
                   'effect_unknown_reason', 'stale_running',
                   'verify_phase', 'pending_verify'
               )
           WHERE status='running' AND decided_at < now() - make_interval(mins => $1) RETURNING id""", minutes)
    return len(rows)


def refs(*texts: str) -> list[int]:
    return sorted({int(x) for t in texts if t for x in REF_RE.findall(t)})


async def changed_since(conn: asyncpg.Connection, ids: list[int], since: datetime) -> list[dict[str, Any]]:
    """这些事实里，since 之后被关掉的。"""
    if not ids:
        return []
    rows = await conn.fetch("SELECT fact_id, kind, closure_kind, superseded_by, closed_at FROM nenrin_closed WHERE fact_id = ANY($1::bigint[]) AND closed_at > $2 ORDER BY fact_id",
                            ids, since)
    out = []
    for r in rows:
        latest, seen = r["superseded_by"], {r["fact_id"]}
        while latest and latest not in seen and len(seen) < 20:  # 被取代了好几次：一路找到现在还开着的那条
            seen.add(latest)
            nxt = await conn.fetchval("SELECT superseded_by FROM nenrin_closed WHERE fact_id=$1", latest)
            if not nxt:
                break
            latest = nxt
        out.append({"id": r["fact_id"], "kind": r["kind"], "closure_kind": r["closure_kind"], "superseded_by": r["superseded_by"],
                    "latest": latest, "closed_at": r["closed_at"].isoformat()})
    return out
