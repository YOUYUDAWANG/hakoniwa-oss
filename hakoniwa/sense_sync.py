"""生活感知同步：确定性 life/mail → concerns，独立于已停用的 Heart v1。

不调用 LLM；不衰减其它 origin；读取失败 ≠ 来源为空。
观测状态写 settings（无私人原文）。生产开关不依赖 heart.enabled。
"""

from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime, timedelta
from typing import Any

import anyio
import asyncpg

from . import commitment_miner, context_builder, growth, heart, sense_distill
from .db import heartbeat
from .seal import Sealer

log = logging.getLogger("hakoniwa.sense_sync")

ENABLED_KEY = "sense_sync.enabled"
LAST_OK_KEY = "sense_sync.last_ok_at"
LAST_RUN_KEY = "sense_sync.last_run"
DEFAULT_INTERVAL = 600.0  # 10 分钟
STARTUP_DELAY = 20.0
LOCK_KEY = "hakoniwa.sense_sync"
ORIGINS = ("life", "mail")

# key 前缀 → 采集源（用于「该源失败时不结案」）
_KEY_SOURCE_PREFIXES: tuple[tuple[str, str], ...] = (
    ("life:sleep:", "health"),
    ("life:health:", "health"),
    ("life:screen:", "screen"),
    ("life:phone:", "phone"),
    ("life:rec-todo", "recording"),
    ("life:qq-said:", "qq"),
    ("mail:todo:", "mail"),
)


def _source_for_key(key: str) -> str | None:
    for prefix, src in _KEY_SOURCE_PREFIXES:
        if key.startswith(prefix):
            return src
    return None


async def _get(conn: asyncpg.Connection, key: str) -> str:
    return await conn.fetchval("SELECT value FROM settings WHERE key=$1", key) or ""


async def _set(conn: asyncpg.Connection, key: str, value: str, who: str = "sense_sync") -> None:
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
           ON CONFLICT (key) DO UPDATE
           SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
        key, value, who,
    )


async def enabled(conn: asyncpg.Connection) -> bool:
    """缺省开启；只有显式 false 才关。"""
    raw = (await _get(conn, ENABLED_KEY)).strip().lower()
    return raw != "false"


async def set_enabled(conn: asyncpg.Connection, on: bool, who: str = "sense_sync") -> None:
    await _set(conn, ENABLED_KEY, "true" if on else "false", who)


async def status(conn: asyncpg.Connection) -> dict[str, Any]:
    last_run: dict[str, Any] = {}
    raw = await _get(conn, LAST_RUN_KEY)
    if raw:
        try:
            last_run = json.loads(raw)
        except json.JSONDecodeError:
            last_run = {"parse_error": True}
    return {
        "enabled": await enabled(conn),
        "last_ok_at": await _get(conn, LAST_OK_KEY) or None,
        "last_run": last_run,
        "depends_on_heart": False,
        "llm": False,
    }


def _safe_run_blob(stats: dict[str, Any]) -> str:
    """写入 settings 的摘要：只含计数与错误类名，不含标题/正文。"""
    return json.dumps(stats, ensure_ascii=False, separators=(",", ":"))[:4000]


async def sync_once(
    pool: asyncpg.Pool,
    sealer: Sealer,
    today_d: date,
    now: datetime,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """跑一轮 life/mail 同步。已有实例占锁时返回 busy。"""
    async with pool.acquire() as lock:
        if not await lock.fetchval("SELECT pg_try_advisory_lock(hashtext($1))", LOCK_KEY):
            return {"busy": True, "ok": False}
        try:
            async with pool.acquire() as conn:
                if not force and not await enabled(conn):
                    return {"ok": True, "skipped": "disabled"}
            return await _sync_body(pool, sealer, today_d, now)
        finally:
            await lock.execute("SELECT pg_advisory_unlock(hashtext($1))", LOCK_KEY)


async def _sync_body(
    pool: asyncpg.Pool,
    sealer: Sealer,
    today_d: date,
    now: datetime,
) -> dict[str, Any]:
    t0 = time.monotonic()
    stats: dict[str, Any] = {
        "at": now.isoformat(timespec="seconds"),
        "day": today_d.isoformat(),
        "added": 0,
        "updated": 0,
        "closed": 0,
        "reopened": 0,
        "unchanged": 0,
        "sources": {},
        "skip_close": [],
        "error": "",
        "ok": False,
        "duration_ms": 0,
        "llm": False,
    }
    try:
        async with pool.acquire() as conn:
            collected = await sense_distill.collect_life_mail(conn, sealer, today_d, now)
        stats["sources"] = {
            name: {
                "ok": bool(block.get("ok")),
                "n": len(block.get("candidates") or []) if block.get("ok") else 0,
                "error": block.get("error") or "",
            }
            for name, block in (collected.get("sources") or {}).items()
        }
        by_origin: dict[str, list[dict[str, Any]]] = {
            "life": list(collected.get("life") or []),
            "mail": list(collected.get("mail") or []),
        }
        ok_sources = {
            name for name, block in (collected.get("sources") or {}).items() if block.get("ok")
        }
        # 某 origin 下没有任何成功源 → 本轮不对它结案
        origin_ok = {
            "life": bool(ok_sources & {"health", "screen", "phone", "recording", "qq"}),
            "mail": "mail" in ok_sources,
        }
        for origin, ok in origin_ok.items():
            if not ok:
                stats["skip_close"].append(origin)

        async with pool.acquire() as conn, conn.transaction():
            for origin in ORIGINS:
                cands = by_origin.get(origin) or []
                found_keys = {c["key"] for c in cands}
                # 更新或新增
                for c in sorted(cands, key=lambda x: -float(x.get("weight") or 0)):
                    action = await _upsert_candidate(conn, sealer, origin, c, now, origin_ok[origin])
                    if action in stats:
                        stats[action] += 1
                # 结案：仅当该 origin 有成功采集，且关注属于成功源
                if not origin_ok[origin]:
                    continue
                rows = await conn.fetch(
                    """SELECT id, key, status, user_mark, log, title, why FROM concerns
                       WHERE origin=$1 AND status IN ('open', 'waiting')""",
                    origin,
                )
                for r in rows:
                    key = r["key"]
                    if key in found_keys:
                        continue
                    if r["user_mark"] == "pin":
                        continue
                    src = _source_for_key(key)
                    # 只自动了结明确属于本轮成功源前缀的条目；未知前缀（如手动/虹夏以 origin='life' 写的挂念）绝不误杀
                    if src is None or src not in ok_sources:
                        continue
                    note = f"sense_sync：来源 {src} 本轮已成功且不再出现该键，系统自动了结"
                    await conn.execute(
                        """UPDATE concerns SET status='closed', log=$2, updated_at=now()
                           WHERE id=$1 AND status IN ('open', 'waiting')""",
                        r["id"],
                        heart._log_add(sealer, r["log"], "system", note, now),  # noqa: SLF001
                    )
                    stats["closed"] += 1

            # paused / dropped：只刷新 source_seen_at，不恢复
            all_keys = [c["key"] for cs in by_origin.values() for c in cs]
            if all_keys:
                await conn.execute(
                    """UPDATE concerns SET source_seen_at=now()
                       WHERE key = ANY($1::text[]) AND status IN ('paused', 'dropped', 'closed')""",
                    all_keys,
                )

            stats["duration_ms"] = int((time.monotonic() - t0) * 1000)
            stats["ok"] = True
            await _set(conn, LAST_RUN_KEY, _safe_run_blob(stats))
            await _set(conn, LAST_OK_KEY, now.isoformat(timespec="seconds"))
        log.info(
            "sense_sync ok day=%s added=%s updated=%s closed=%s reopened=%s ms=%s",
            today_d.isoformat(), stats["added"], stats["updated"], stats["closed"],
            stats["reopened"], stats["duration_ms"],
        )
        return stats
    except Exception as exc:  # noqa: BLE001
        stats["error"] = type(exc).__name__
        stats["duration_ms"] = int((time.monotonic() - t0) * 1000)
        log.exception("sense_sync failed")
        try:
            async with pool.acquire() as conn:
                await _set(conn, LAST_RUN_KEY, _safe_run_blob(stats))
        except Exception:  # noqa: BLE001
            pass
        return stats


async def _upsert_candidate(
    conn: asyncpg.Connection,
    sealer: Sealer,
    origin: str,
    c: dict[str, Any],
    now: datetime,
    origin_readable: bool,
) -> str:
    key = str(c["key"])[:120]
    title = " ".join(str(c.get("title") or "").split())[:200]
    why = (str(c.get("why") or "").strip())[:1500]
    weight = float(c.get("weight") if c.get("weight") is not None else heart.START_WEIGHT.get(origin, 1.0))
    r = await conn.fetchrow("SELECT * FROM concerns WHERE key=$1 FOR UPDATE", key)
    if r is None:
        if not origin_readable:
            return "unchanged"
        new_id = await heart.add(conn, sealer, origin, key, title, why, weight)
        if new_id is None:
            return "unchanged"
        row = await conn.fetchrow("SELECT log FROM concerns WHERE id=$1", new_id)
        await conn.execute(
            "UPDATE concerns SET log=$2, source_seen_at=now(), updated_at=now() WHERE id=$1",
            new_id,
            heart._log_add(sealer, row["log"] if row else "", "system", "sense_sync：从生活源新建", now),  # noqa: SLF001
        )
        return "added"

    status = r["status"]
    mark = r["user_mark"] or ""
    if status == "paused" or mark == "mute" or status == "dropped":
        await conn.execute("UPDATE concerns SET source_seen_at=now() WHERE id=$1", r["id"])
        return "unchanged"

    if status == "closed":
        # 仅系统自动结案（log 最后一条为 system）后来源再现才恢复；
        # 虹夏或用户明确收掉/了结的，不再反复捞回（防止「刚收掉十分钟又冒出来」）。
        try:
            entries = json.loads(sealer.open(r["log"])) if r["log"] else []
        except ValueError:
            entries = []
        last_kind = str((entries[-1] if entries else {}).get("kind") or "")
        if last_kind and last_kind != "system":
            await conn.execute("UPDATE concerns SET source_seen_at=now() WHERE id=$1", r["id"])
            return "unchanged"
        new_log = heart._log_add(sealer, r["log"], "system", "sense_sync：来源再现，系统恢复关注", now)  # noqa: SLF001
        await conn.execute(
            """UPDATE concerns SET status='open', title=$2, why=$3, weight=$4, log=$5,
                   source_seen_at=now(), next_look=NULL, updated_at=now()
               WHERE id=$1""",
            r["id"], sealer.seal(title), sealer.seal(why), weight, new_log,
        )
        return "reopened"

    # open / waiting：刷新；标题或理由变了记一笔（仍只存摘要级 why，候选本身不含正文）
    old_title = sealer.open(r["title"]) if r["title"] else ""
    old_why = sealer.open(r["why"]) if r["why"] else ""
    if old_title == title and old_why == why:
        await conn.execute(
            "UPDATE concerns SET source_seen_at=now(), weight=greatest(weight, $2), updated_at=now() WHERE id=$1",
            r["id"], weight,
        )
        return "unchanged"
    note = "sense_sync：来源信号更新"
    new_log = heart._log_add(sealer, r["log"], "system", note, now)  # noqa: SLF001
    await conn.execute(
        """UPDATE concerns SET title=$2, why=$3, weight=greatest(weight, $4), log=$5,
               source_seen_at=now(), updated_at=now()
           WHERE id=$1""",
        r["id"], sealer.seal(title), sealer.seal(why), weight, new_log,
    )
    return "updated"


async def run_sense_sync(
    pool: asyncpg.Pool,
    sealer: Sealer,
    today_fn,
    now_fn,
    *,
    interval: float = DEFAULT_INTERVAL,
    initial_delay: float = STARTUP_DELAY,
) -> None:
    """进程内周期同步：启动先补偿一轮，再按 interval 跑。不启动 Heart v1。"""
    await anyio.sleep(initial_delay)
    while True:
        try:
            out = await sync_once(pool, sealer, today_fn(), now_fn())
            try:
                await context_builder.observe_tick(pool, sealer, today_fn())
            except Exception:  # noqa: BLE001
                log.warning("observational memory tick skipped", exc_info=True)
            try:
                await commitment_miner.mine_tick(pool, sealer, today_fn(), now_fn())
            except Exception:  # noqa: BLE001
                log.warning("commitment miner tick skipped", exc_info=True)
            try:
                await growth.backfill_missing_better_replies(pool, sealer, limit=3)
            except Exception:  # noqa: BLE001
                log.warning("fermi better_reply backfill skipped", exc_info=True)
            if out.get("ok"):   # 关着（skipped）也算这一轮跑到了；出错或另一个实例占着锁不记
                async with pool.acquire() as conn:
                    await heartbeat(conn, "sense_sync", "disabled" if out.get("skipped") else "")
        except Exception:  # noqa: BLE001
            log.exception("sense_sync loop tick failed")
        await anyio.sleep(interval)
