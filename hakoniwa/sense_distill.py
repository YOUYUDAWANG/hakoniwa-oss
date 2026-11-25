"""感知蒸馏：把已入库的生活数据变成可进 concerns / 可引用的高信号摘录。

阶段 0 利用率基线（代码真源，不是口号）：

| 域 | 入库 | 进 nijika_context | 能驱动 concern（本模块前） | 能影响行动 |
|---|---|---|---|---|
| 健康 | health_metrics/samples | rhythm.health 快照 | 否（仅 salience 0.3） | pulse 睡眠张力 |
| 地点/足迹 | place_visits / fanear | 近 2 日 | 否 | Reach 一行 |
| 录音 | day_recordings / fanear_notes | 48h 摘录 | 否 | stream 手工 |
| 电脑时长 | events AW | screen_today | 否 | 否 |
| 手机时长 | screentime / app_switch | rhythm.phone | 否 | 否 |
| 历史日记 | journal | 否（trajectory 短摘） | 否 | 否 |
| 邮件 | mail_info | 否（须 mail_*） | 否 | evening 预取 |
| QQ | events said/heard | 否 | said→day_talk | 日记背景 |

硬约束：不放宽 sealed/mail；QQ heard 不当设计说明；place_visits 不存经纬度；
蒸馏只产引用与短摘要，不复制全文进第二套库。
"""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timedelta
from typing import Any

import asyncpg

from . import clock, life_sense, mail
from .seal import Sealer
from . import confirm_cards, desk_pack
from . import domains as _domains
from . import calendar_hub
from . import cinema as _cinema

# 同时从生活源长出的心事上限（与 heart.ORIGIN_CAP 对齐）
LIFE_CAP = 4
MAIL_CAP = 8
JOURNAL_HIT_LIMIT = 20
RECALL_BODY_CHARS = 1000

UTILIZATION_MATRIX: list[dict[str, str]] = [
    {"domain": "health", "stored": "yes", "in_context": "snapshot", "drives_concern": "via_seed", "drives_action": "pulse"},
    {"domain": "places_gps", "stored": "yes_names", "in_context": "2d", "drives_concern": "via_seed_sparse", "drives_action": "reach"},
    {"domain": "recordings", "stored": "transcript", "in_context": "48h_excerpt", "drives_concern": "via_seed_todo", "drives_action": "stream"},
    {"domain": "computer_aw", "stored": "events", "in_context": "today", "drives_concern": "via_seed_heavy", "drives_action": "no"},
    {"domain": "phone_screen", "stored": "events", "in_context": "today_yday", "drives_concern": "via_seed_heavy", "drives_action": "no"},
    {"domain": "journal_history", "stored": "yes", "in_context": "no_default", "drives_concern": "via_recall", "drives_action": "no"},
    {"domain": "mail", "stored": "yes", "in_context": "mail_todo_block", "drives_concern": "via_seed", "drives_action": "mail_tools"},
    {"domain": "qq", "stored": "events", "in_context": "said_digest", "drives_concern": "via_seed_said", "drives_action": "day_talk"},
]


def utilization_audit() -> dict[str, Any]:
    return {
        "ok": True,
        "note": "入库≠进判断；本模块把高信号蒸馏进 concerns，并提供按需 recall。",
        "matrix": UTILIZATION_MATRIX,
        "constraints": [
            "sealed/mail 不放松",
            "QQ heard 只作背景统计",
            "place_visits 无经纬度",
            "不每轮灌全量历史",
        ],
    }


def _clip(text: str, n: int) -> str:
    s = " ".join((text or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _key(prefix: str, raw: str) -> str:
    return f"{prefix}:{hashlib.sha1(raw.encode()).hexdigest()[:12]}"


async def _from_mail(conn: asyncpg.Connection, sealer: Sealer, today_d: date) -> list[dict[str, Any]]:
    pack = await mail.info_today(conn, sealer, today_d)
    out: list[dict[str, Any]] = []
    for g in (pack.get("todo") or [])[:MAIL_CAP]:
        if not isinstance(g, dict):
            continue
        domain = str(g.get("domain") or "mail")
        kind = str(g.get("kind") or "todo")
        title = _clip(str(g.get("summary") or g.get("action") or f"{domain} 邮件待办"), 80)
        count = int(g.get("count") or 1)
        due = g.get("due") or ""
        key = f"mail:todo:{mail.todo_key(domain, kind)}"
        why_bits = [f"source_extracted mail_info 待办组 {domain}/{kind}，约 {count} 封（非用户亲口确认）"]
        if due:
            why_bits.append(f"截止相关 {due}")
        why_bits.append(f"证据 ref=mail_todo:{domain}:{kind}")
        out.append({
            "origin": "mail",
            "key": key[:120],
            "title": f"邮件待办：{title}",
            "why": "。".join(why_bits),
            "weight": 2.8 if due else 2.2,
            "evidence": [{"kind": "mail_todo", "ref": f"{domain}:{kind}", "trust": "source_extracted"}],
            "source": "mail",
        })
    return out


async def collect_life_mail(
    conn: asyncpg.Connection,
    sealer: Sealer,
    today_d: date,
    now_dt: datetime,
) -> dict[str, Any]:
    """W3-3：停止按硬阈值（屏幕>10h/睡眠<5.5h/群聊>=3句等）平行硬算伪心事；
    仅保留真实结构化邮件待办输入，生活信号交给助手在脉搏与对话中自行理解判断。"""
    del now_dt
    sources: dict[str, dict[str, Any]] = {
        name: {"ok": True, "candidates": [], "error": ""}
        for name in ("health", "screen", "recording", "qq")
    }
    try:
        mail_c = list(await _from_mail(conn, sealer, today_d) or [])[:MAIL_CAP]
        sources["mail"] = {"ok": True, "candidates": mail_c, "error": ""}
    except Exception as exc:  # noqa: BLE001
        mail_c = []
        sources["mail"] = {"ok": False, "candidates": None, "error": type(exc).__name__}
    return {"life": [], "mail": mail_c, "sources": sources}


async def life_candidates(
    conn: asyncpg.Connection,
    sealer: Sealer,
    today_d: date,
    now_dt: datetime,
) -> dict[str, list[dict[str, Any]]]:
    """兼容旧调用：只返回 life/mail 列表（失败源当作未贡献候选，不假装空来源可结案）。"""
    pack = await collect_life_mail(conn, sealer, today_d, now_dt)
    return {"life": list(pack.get("life") or []), "mail": list(pack.get("mail") or [])}


async def mail_todo_block(conn: asyncpg.Connection, sealer: Sealer, today_d: date, *, limit: int = 5) -> dict[str, Any]:
    """进 nijika_context 的轻量邮件待办块（不是全文信箱）。"""
    try:
        pack = await mail.info_today(conn, sealer, today_d)
    except Exception as exc:  # noqa: BLE001
        return {"unavailable": f"{type(exc).__name__}：这次没取到"}
    todos = []
    for g in (pack.get("todo") or [])[:limit]:
        if not isinstance(g, dict):
            continue
        todos.append({
            "domain": g.get("domain") or "",
            "kind": g.get("kind") or "",
            "title": _clip(str(g.get("summary") or g.get("action") or ""), 100),
            "count": int(g.get("count") or 1),
            "due": g.get("due"),
            "trust": "source_extracted",
        })
    return {
        "todo": todos,
        "todo_total": int(pack.get("todo_total") or 0),
        "todo_more": int(pack.get("todo_more") or 0),
        "hint": "细节用 mail_info / mail_search / mail_read（mail 作用域）；结办用 mail_info_done。",
    }


async def qq_said_digest(conn: asyncpg.Connection, sealer: Sealer, today_d: date, *, limit: int = 6) -> dict[str, Any]:
    start = clock.start_of_day(today_d) - timedelta(days=1)   # 昨天和今天（用户时区）
    try:
        rows = await conn.fetch(
            """SELECT payload, received_at FROM events
               WHERE source='qq' AND kind='said' AND received_at >= $1
               ORDER BY received_at DESC LIMIT $2""",
            start, limit,
        )
        heard_n = int(await conn.fetchval(
            """SELECT count(*) FROM events WHERE source='qq' AND kind='heard' AND received_at >= $1""",
            start,
        ) or 0)
    except Exception as exc:  # noqa: BLE001
        return {"unavailable": f"{type(exc).__name__}：这次没取到"}
    lines = []
    for r in rows:
        try:
            raw = sealer.open(r["payload"]) if r["payload"] else ""
        except Exception:  # noqa: BLE001
            continue
        text = raw
        if raw.startswith("{"):
            try:
                import json
                obj = json.loads(raw)
                text = str(obj.get("text") or obj.get("content") or raw)
            except Exception:  # noqa: BLE001
                pass
        lines.append({
            "at": r["received_at"].isoformat() if r["received_at"] else None,
            "text": _clip(text, 80),
            "trust": "sensor_observed",
        })
    return {
        "said": lines,
        "heard_count_background_only": heard_n,
        "note": "heard 仅背景计数，不可当作设计说明或同学可引用原话。",
    }


async def recall(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    query: str,
    domains: list[str] | None = None,
    day: str = "",
    from_day: str = "",
    to_day: str = "",
    limit: int = 8,
    settings: Any = None,
    use_semantic: bool = True,
    nenrin: Any = None,
) -> dict[str, Any]:
    """按话题/日期检索日记、录音摘录、邮件摘要、QQ said、健康序列，以及账本、日历、人和往来、听歌、项目和派活、
    对话里的文件、年轮（计划阶段 3.3「一次问完的找」）。结果带引用，不灌全文。不指定 domains 时每个域最多给 3 条。

    日记走 life_recall（跨年扫描 + 可选 Hindsight 核原文）；不再只扫最近 80 篇。
    """
    from . import life_recall, wechat_archive

    q = " ".join((query or "").split())
    if not q or len(q) > 200:
        raise ValueError("query 要 1–200 字")
    asked = {d.strip().lower() for d in (domains or []) if d and d.strip()}
    wanted = asked or set(ALL_DOMAINS)
    lim = max(1, min(int(limit or 12), 50))
    on = life_sense.parse_day(day) if day else None
    from_d = life_sense.parse_day(from_day) if from_day else None
    to_d = life_sense.parse_day(to_day) if to_day else None
    hits: list[dict[str, Any]] = []
    journal_meta: dict[str, Any] = {}

    if "journal" in wanted:
        jpack = await life_recall.recall_journals(
            conn, sealer, q,
            day=day, from_day=from_day, to_day=to_day, limit=min(lim, JOURNAL_HIT_LIMIT),
            settings=settings, use_semantic=use_semantic,
        )
        journal_meta = {
            "keyword": jpack.get("keyword"),
            "semantic": jpack.get("semantic"),
            "note": jpack.get("note"),
        }
        hits.extend(jpack.get("hits") or [])

    recording_meta: dict[str, Any] = {}
    if "recording" in wanted:
        rpack = await life_recall.recall_recordings(
            conn, sealer, q, day=day, from_day=from_day, to_day=to_day, limit=lim,
        )
        recording_meta = {
            "scanned_recordings": rpack.get("scanned_recordings"),
            "scan_truncated": rpack.get("scan_truncated"),
            "empty_corpus": rpack.get("empty_corpus"),
            "note": rpack.get("note"),
        }
        hits.extend(rpack.get("hits") or [])

    unavailable: dict[str, str] = {}
    if "mail" in wanted:
        try:
            anchor_day = min((d for d in (on, from_d) if d is not None), default=None)
            if anchor_day is not None:
                mail_days = max(14, min(400, (clock.today() - anchor_day).days + 7))
            else:
                mail_days = 90
            items = await mail.info(conn, sealer, days=mail_days, todo=False, limit=120)
            ql = q.lower()
            parts = [p for p in re.split(r"[\s,，、|+]+", ql) if len(p) >= 2]
            for it in items:
                blob = " ".join(str(it.get(k) or "") for k in ("summary", "action", "sender", "subject", "kind")).lower()
                if ql not in blob and not (parts and any(p in blob for p in parts)):
                    continue
                hits.append({
                    "domain": "mail",
                    "ref": f"mail:{it.get('id') or it.get('message_id')}",
                    "on_date": str(it.get("received_at") or "")[:10] or None,
                    "excerpt": _clip(str(it.get("summary") or it.get("action") or ""), RECALL_BODY_CHARS),
                    "trust": "source_extracted",
                })
        except Exception as exc:  # noqa: BLE001 — 单域故障不拖垮全库回忆
            unavailable["mail"] = f"{type(exc).__name__}：这次没取到"

    if "qq" in wanted:
        try:
            import json as _json

            rows = await conn.fetch(
                """SELECT id, payload, received_at FROM events
                   WHERE source='qq' AND kind='said' AND received_at >= now() - interval '90 days'
                   ORDER BY received_at DESC LIMIT 200"""
            )
            ql = q.lower()
            parts = [p for p in re.split(r"[\s,，、|+]+", ql) if len(p) >= 2]
            for r in rows:
                try:
                    raw = sealer.open(r["payload"]) if r["payload"] else ""
                except Exception:  # noqa: BLE001
                    continue
                text = raw
                if raw.startswith("{"):
                    try:
                        obj = _json.loads(raw)
                        if isinstance(obj, dict):
                            text = " ".join(str(obj.get(k) or "") for k in ("text", "content", "message") if obj.get(k)) or raw
                    except ValueError:
                        pass
                tl = text.lower()
                if ql not in tl and not (parts and any(p in tl for p in parts)):
                    continue
                hits.append({
                    "domain": "qq",
                    "ref": f"qq:said:{r['id']}",
                    "on_date": r["received_at"].date().isoformat() if r["received_at"] else None,
                    "excerpt": _clip(text, RECALL_BODY_CHARS),
                    "trust": "sensor_observed",
                })
        except Exception as exc:  # noqa: BLE001 — 单域故障不拖垮全库回忆
            unavailable["qq"] = f"{type(exc).__name__}：这次没取到"

    if "health" in wanted:
        try:
            block = await life_sense.health_block(conn, on or clock.today())
            for m in block.get("metrics") or []:
                kind_s = str(m.get("kind") or "")
                if q not in kind_s and q.lower() not in kind_s.lower():
                    if not any(p in kind_s for p in re.split(r"[\s,，、]+", q) if len(p) >= 1):
                        continue
                hits.append({
                    "domain": "health",
                    "ref": f"health:{m.get('kind')}:{m.get('on_date')}",
                    "on_date": m.get("on_date"),
                    "excerpt": _clip(
                        f"{m.get('kind')}={m.get('value')}{m.get('unit') or ''} anomaly={m.get('anomaly')} {m.get('shift') or ''}",
                        200,
                    ),
                    "trust": "sensor_observed",
                })
        except Exception as exc:  # noqa: BLE001 — 单域故障不拖垮全库回忆
            unavailable["health"] = f"{type(exc).__name__}：这次没取到"

    wechat_meta: dict[str, Any] = {}
    if "wechat" in wanted:
        try:
            wpack = await wechat_archive.search_sessions(
                conn, sealer, q,
                on=on, from_day=from_d, to_day=to_d, limit=lim,
                overview_allowed=("wechat" in asked),
            )
            wechat_meta = {
                "scanned": wpack.get("scanned"),
                "scan_truncated": wpack.get("scan_truncated"),
                "empty_corpus": wpack.get("empty_corpus"),
            }
            hits.extend(wpack.get("hits") or [])
        except Exception as exc:  # noqa: BLE001 — 一个域读不到，不拖垮别的域
            unavailable["wechat"] = f"{type(exc).__name__}：这次没取到"

    for dom in MORE_DOMAINS:
        if dom not in wanted:
            continue
        try:
            hits.extend(await _MORE[dom](conn, sealer, q, on=on, nenrin=nenrin))
        except Exception as exc:  # noqa: BLE001 — 一个域读不到，不拖垮别的域
            unavailable[dom] = f"{type(exc).__name__}：这次没取到"
    if asked:
        picked = hits[:lim]
    else:   # 一次问完：每个域最多 PER_DOMAIN 条，按域的顺序排
        per: dict[str, int] = {}
        picked = []
        for h in hits:
            if per.get(h["domain"], 0) < PER_DOMAIN:
                per[h["domain"]] = per.get(h["domain"], 0) + 1
                picked.append(h)
    out: dict[str, Any] = {
        "ok": True,
        "query": q,
        "day": on.isoformat() if on else "",
        "from_day": from_day or "",
        "to_day": to_day or "",
        "domains": sorted(wanted),
        "as_of": clock.now().isoformat(timespec="minutes"),   # 计划阶段 3.6：检索做的时候
        "hits": picked,
        "hit_count": len(picked),
        "note": (
            "摘录可引用；日记=user_confirmed（observation 除外）；"
            "健康/QQ=sensor_observed；邮件/录音/微信摘录=source_extracted。"
            "语义与原文不一致时 hit.uncertain=true，以 excerpt / verify 回原文。"
        ),
    }
    if journal_meta:
        out["journal"] = journal_meta
    if recording_meta:
        out["recording"] = recording_meta
    if wechat_meta:
        out["wechat"] = wechat_meta
    if unavailable:
        out["unavailable"] = unavailable
    return out


# ---------- 计划阶段 3.3：「找」多出来的几个域（每个域只读它自己的出处，最多给 MORE_CAP 条） ----------
ALL_DOMAINS = ("journal", "recording", "mail", "wechat", "qq", "health", "ledger", "calendar", "people", "music", "cinema", "projects", "files", "nenrin")
MORE_DOMAINS = ("ledger", "calendar", "people", "music", "cinema", "projects", "files", "nenrin")
PER_DOMAIN = 10
MORE_CAP = 16


def _hit_text(text: str, q: str) -> bool:
    low, ql = (text or "").lower(), q.lower()
    return ql in low or any(p in low for p in re.split(r"[\s,，、。]+", ql) if len(p) >= 2)


async def _more_ledger(conn: asyncpg.Connection, sealer: Sealer, q: str, *, on: date | None, nenrin: Any) -> list[dict[str, Any]]:
    since = (on or clock.today()) - timedelta(days=0 if on else 365)
    rows = await _domains.list_items(conn, _domains.COLLECTIONS["transactions"], sealer, since=since, until=on, limit=2000)
    out = []
    for r in rows:
        blob = " ".join(str(r.get(k) or "") for k in ("merchant", "category", "note", "book"))
        if _hit_text(blob, q):
            out.append({"domain": "ledger", "ref": f"transactions:{r['id']}", "on_date": r.get("on_date"),
                        "excerpt": _clip(f"{r.get('on_date')} {r.get('merchant') or ''} {r.get('direction') or ''} {r.get('amount')} {r.get('currency') or ''} {r.get('category') or ''} {r.get('note') or ''}".strip(), 200),
                        "trust": "user_recorded"})
            if len(out) >= MORE_CAP:
                break
    return out


async def _more_calendar(conn: asyncpg.Connection, sealer: Sealer, q: str, *, on: date | None, nenrin: Any) -> list[dict[str, Any]]:
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Asia/Tokyo")
    rows = await conn.fetch("""SELECT * FROM calendar_events WHERE status <> 'cancelled'
                               AND start_at BETWEEN now() - interval '365 days' AND now() + interval '180 days'
                               ORDER BY abs(extract(epoch FROM start_at - now())) LIMIT 3000""")
    out = []
    for r in rows:
        e = calendar_hub.serialize_event_row(r, sealer, tz)
        if on and e["date"] != on.isoformat():
            continue
        if _hit_text(f"{e['title']} {e['location']} {e['description']}", q):
            out.append({"domain": "calendar", "ref": f"calendar:{e['id']}", "on_date": e["date"],
                        "excerpt": _clip(f"{e['date']} {e['start_time'] or '全天'} {e['title']} {e['location']}".strip(), 200), "trust": "source_synced"})
            if len(out) >= MORE_CAP:
                break
    return out


async def _more_people(conn: asyncpg.Connection, sealer: Sealer, q: str, *, on: date | None, nenrin: Any) -> list[dict[str, Any]]:
    people = await _domains.list_items(conn, _domains.COLLECTIONS["people"], sealer, limit=1000)
    names = {p["id"]: p.get("name") or "" for p in people}
    out = []
    for p in people:
        if _hit_text(" ".join(str(p.get(k) or "") for k in ("name", "aka", "relation", "note")), q):
            out.append({"domain": "people", "ref": f"people:{p['id']}", "on_date": None,
                        "excerpt": _clip(f"{p.get('name')}（{p.get('relation') or '没写关系'}）{p.get('note') or ''}", 200), "trust": "user_recorded"})
    inter = await _domains.list_items(conn, _domains.COLLECTIONS["interactions"], sealer, since=on, until=on, limit=1000)
    for it in inter:
        who = names.get(it.get("person_id"), "")
        if _hit_text(f"{who} {it.get('summary') or ''}", q):
            out.append({"domain": "people", "ref": f"interactions:{it['id']}", "on_date": it.get("on_date"),
                        "excerpt": _clip(f"{it.get('on_date')} 和{who}：{it.get('summary') or ''}", 200), "trust": "user_recorded"})
    return out[:MORE_CAP]


async def _more_music(conn: asyncpg.Connection, sealer: Sealer, q: str, *, on: date | None, nenrin: Any) -> list[dict[str, Any]]:
    rows = await conn.fetch("SELECT title, artist, album, started_at FROM music_plays ORDER BY started_at DESC LIMIT 5000")
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
        if on and r["started_at"] and r["started_at"].date() != on:
            continue
        key = (r["title"] or "", r["artist"] or "")
        if key in seen:
            seen[key]["times"] += 1
            continue
        if _hit_text(f"{r['title']} {r['artist']} {r['album']}", q):
            seen[key] = {"last": r["started_at"], "times": 1, "album": r["album"] or ""}
    return [{"domain": "music", "ref": f"music:{t}|{a}", "on_date": v["last"].date().isoformat() if v["last"] else None,
             "excerpt": _clip(f"《{t}》{a}（{v['album']}），最近 {v['last'].date().isoformat() if v['last'] else '?'}，听过 {v['times']} 次", 200),
             "trust": "sensor_observed"} for (t, a), v in list(seen.items())[:MORE_CAP]]


async def _more_cinema(conn: asyncpg.Connection, sealer: Sealer, q: str, *, on: date | None, nenrin: Any) -> list[dict[str, Any]]:
    return await _cinema.recall_hits(conn, _hit_text, q, on=on, cap=MORE_CAP)


async def _more_projects(conn: asyncpg.Connection, sealer: Sealer, q: str, *, on: date | None, nenrin: Any) -> list[dict[str, Any]]:
    out = []
    for r in await conn.fetch("SELECT project, status, stage_summary, updated_at FROM project_digests ORDER BY updated_at DESC NULLS LAST LIMIT 60"):
        if _hit_text(f"{r['project']} {r['stage_summary']}", q):
            out.append({"domain": "projects", "ref": f"project:{r['project']}", "on_date": r["updated_at"].date().isoformat() if r["updated_at"] else None,
                        "excerpt": _clip(f"{r['project']}（{r['status']}）{r['stage_summary'] or ''}", 240), "trust": "agent_digest"})
    for r in await conn.fetch("SELECT id, project, title, summary, state, created_at FROM dev_deliverables ORDER BY id DESC LIMIT 300"):
        if _hit_text(f"{r['project']} {r['title']} {r['summary']}", q):
            out.append({"domain": "projects", "ref": f"deliverable:{r['id']}", "on_date": r["created_at"].date().isoformat() if r["created_at"] else None,
                        "excerpt": _clip(f"{r['project']} 派活 #{r['id']}（{r['state']}）{r['title'] or ''}：{r['summary'] or ''}", 240), "trust": "agent_report"})
    return out[:MORE_CAP]


async def _more_files(conn: asyncpg.Connection, sealer: Sealer, q: str, *, on: date | None, nenrin: Any) -> list[dict[str, Any]]:
    out = []
    for r in await conn.fetch("SELECT id, name, mime, text, created_at FROM chat_files ORDER BY created_at DESC LIMIT 300"):
        name = sealer.open(r["name"]) if r["name"] else ""
        text = sealer.open(r["text"]) if r["text"] else ""
        if _hit_text(name, q) or _hit_text(text[:20000], q):
            ql = q.lower()
            at = text.lower().find(ql)
            snippet = text[max(0, at - 60):at + 160] if at >= 0 else text[:200]
            out.append({"domain": "files", "ref": f"chat_file:{r['id']}", "on_date": r["created_at"].date().isoformat() if r["created_at"] else None,
                        "excerpt": _clip(f"{name}：{snippet}", 260), "trust": "user_shared"})
            if len(out) >= MORE_CAP:
                break
    return out


async def _more_nenrin(conn: asyncpg.Connection, sealer: Sealer, q: str, *, on: date | None, nenrin: Any) -> list[dict[str, Any]]:
    if nenrin is None:
        return []
    res = await nenrin.call_tool("search_facts", query=q, limit=MORE_CAP)
    facts = (res or {}).get("facts") or []
    return [{"domain": "nenrin", "ref": f"nenrin:{f.get('id')}", "on_date": f.get("evidence_date"),
             "excerpt": _clip(f"[{f.get('project') or ''}·{f.get('category') or ''}] {f.get('text') or ''}", 260), "trust": "shared_memory"}
            for f in facts[:MORE_CAP] if isinstance(f, dict)]


_MORE = {"ledger": _more_ledger, "calendar": _more_calendar, "people": _more_people, "music": _more_music, "cinema": _more_cinema,
         "projects": _more_projects, "files": _more_files, "nenrin": _more_nenrin}


async def apply_verify_to_concern(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    concern_key: str,
    outcome: str,
    summary: str,
    evidence: str,
    item_id: int | None,
    now: datetime,
    evidence_class: str = "",
) -> dict[str, Any] | None:
    """派活核验结果写回挂念（真源在 PG，不只靠后台摘要）。"""
    key = (concern_key or "").strip()
    if not key:
        return None
    from . import heart

    r = await conn.fetchrow("SELECT * FROM concerns WHERE key=$1 FOR UPDATE", key[:120])
    if r is None:
        return None
    from . import intent_loop

    layer = f"/{evidence_class}" if evidence_class else ""
    if r["status"] == "paused":
        note = f"关联派活 #{item_id} 结果 {outcome}{layer}，但关注已暂停，只记不推进"
    else:
        note = f"关联派活 #{item_id} 核验 {outcome}{layer}：{summary}"
    new_log = heart._log_add(sealer, r["log"], "verify", _clip(note + ("；" + evidence if evidence else ""), 400), now)  # noqa: SLF001
    progress = intent_loop.goal_progress_after_verify(
        outcome=outcome, evidence_class=evidence_class or "", concern_status=r["status"],
    )
    view = sealer.seal(_clip(f"[{outcome}{layer}] {summary}｜{progress['next']}", 1500))
    status = r["status"]
    next_look = r["next_look"]
    waiting = ""
    if status != "paused":
        if outcome == "done":
            waiting = sealer.seal("关联派活已核验完成")
        elif outcome in ("failed", "unclear"):
            waiting = sealer.seal("关联派活未完成，待决定重试或换路")
        elif outcome == "cancelled":
            waiting = sealer.seal("关联派活已取消")
    updated = await conn.fetchrow(
        """UPDATE concerns SET view=$2, log=$3, waiting_for=$4, status=$5, next_look=$6,
               weight=CASE WHEN $7::text IN ('failed','unclear') THEN greatest(weight, 3.0) ELSE weight END,
               updated_at=now()
           WHERE id=$1 RETURNING *""",
        int(r["id"]),
        view,
        new_log,
        waiting if waiting else r["waiting_for"],
        status,
        next_look,
        outcome,
    )
    return heart._open(sealer, updated)  # noqa: SLF001


confirm_cards.set_verify_concern_hook(apply_verify_to_concern)
