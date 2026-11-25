"""成长反馈回路（2026-11-23 阶段 2 重构，年轮 ）。

保留用户 2026-11-22 要求的真实反馈机制：
- 反馈标记：用户对助手每句话可点「懂我 / 没懂 / 别发这种」（chat_message_marks），助手晚间回看原话并写下场（answer_mark）；
- 自立规矩：助手可直接把吸取到的习惯写成每轮生效的 rule:* 笔记，废除 20 题刷题考试（growth_bank）与经验上限卡关（growth_lessons）；
- 主动开口：废除每日 4 次硬配额、2 次拒接封禁、bigram 拦重与正则沉默，只过滤纯运维/心跳噪音（ops），让助手自己拿捏分寸。
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

import asyncpg
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from . import http_core
from .seal import Sealer

VERDICTS = {"got": "懂我", "missed": "没懂", "dont": "别发这种"}
NEEDS_ANSWER = ("missed", "dont")
ANSWER_HOURS = 48
GATE_KEY = "growth.reach_gate"
RULE_PREFIX = "rule:"
OPS_SOURCES = frozenset({"watch", "loop", "ops", "hg", "mac-collector", "soak-guardian"})
HELD_LABEL = {"ops": "运行上的事"}
_NOISE = re.compile(r"[\s\W_]+", re.U)


def _is_ops_item(item: dict[str, Any]) -> bool:
    src = str(item.get("source") or "")
    if src == "nenrin":
        return "待用户" not in f"{item.get('title') or ''}{item.get('summary') or ''}"
    return src in OPS_SOURCES


def classify(ctx: dict[str, Any], *, sender: str = "", job: str = "") -> tuple[str, list[str]]:
    if ctx.get("user_origin"):
        return "reply_back", ["user_origin"]
    items = [i for i in (ctx.get("items") or []) if isinstance(i, dict)] if isinstance(ctx.get("items"), list) else []
    if not items and ctx.get("signal_kind") == "urgent_event":
        items = [{"source": ctx.get("source"), "kind": ctx.get("kind"), "title": ctx.get("title"), "summary": ctx.get("summary")}]
    if items:
        srcs = sorted({f"{i.get('source') or '?'}/{i.get('kind') or '?'}" for i in items})
        return ("ops" if all(_is_ops_item(i) for i in items) else "event"), srcs
    if sender in OPS_SOURCES:
        return "ops", [sender]
    if job in ("follow_up", "routine"):
        return job, []
    return "other", []


def _text_of(sealer: Sealer, raw_parts: Any) -> str:
    if not raw_parts:
        return ""
    try:
        parts = json.loads(sealer.open(raw_parts))
    except Exception:  # noqa: BLE001
        return ""
    return " ".join(str(p.get("text") or "") for p in parts if isinstance(p, dict) and p.get("type") == "text").strip() if isinstance(parts, list) else ""


def _first(text: str) -> str:
    return " ".join(re.split(r"(?<=[。！？!?\n])", (text or "").strip(), maxsplit=1)[0].split())[:120]


async def gate(conn: asyncpg.Connection, sealer: Sealer, *, text: str, ctx: dict[str, Any], sender: str = "", job: str = "",
               allow_silence: bool = True) -> tuple[str, str, list[str]]:
    """2026-11-23 Wave G 解绑：移除出口硬拦截，仅返回非阻塞分类供观测，由助手自行决定发声或回复「（不打扰）」。"""
    del conn, sealer, text, allow_silence
    cls, srcs = classify(ctx, sender=sender, job=job)
    return "", cls, srcs


async def log_reach(conn: asyncpg.Connection, sealer: Sealer, *, message_id: int | None, held: str, tell_class: str,
                    sources: list[str], text: str) -> None:
    await conn.execute(
        "INSERT INTO her_reach_log(message_id, held, tell_class, sources, body) VALUES ($1, $2, $3, $4::jsonb, $5)",
        message_id, held, tell_class, json.dumps(sources, ensure_ascii=False), sealer.seal(text[:4000]) if held else "")


async def held_back(conn: asyncpg.Connection, sealer: Sealer, *, hours: int = 24, limit: int = 8) -> dict[str, Any]:
    rows = await conn.fetch(
        "SELECT held, body, created_at FROM her_reach_log WHERE held <> '' AND created_at > now() - make_interval(hours => $1) ORDER BY id DESC",
        int(hours))
    by: dict[str, int] = {}
    for r in rows:
        by[r["held"]] = by.get(r["held"], 0) + 1
    return {
        "count": len(rows), "by_reason": by,
        "recent": [{"at": r["created_at"].isoformat(timespec="minutes"), "why": HELD_LABEL.get(r["held"], r["held"]),
                    "first": _first(sealer.open(r["body"]) if r["body"] else "")} for r in rows[:limit]],
    }


def rule_key(about: str) -> str:
    return RULE_PREFIX + _NOISE.sub("", (about or "").lower())[:40]


async def list_rules(conn: asyncpg.Connection, sealer: Sealer) -> list[dict[str, Any]]:
    rows = await conn.fetch("SELECT key, body, updated_at FROM butler_notes WHERE key LIKE $1 ORDER BY updated_at DESC", RULE_PREFIX + "%")
    return [{"about": r["key"][len(RULE_PREFIX):], "rule": sealer.open(r["body"]), "since": r["updated_at"].date().isoformat()} for r in rows]


async def set_rule(conn: asyncpg.Connection, sealer: Sealer, about: str, text: str) -> dict[str, Any]:
    key, text = rule_key(about), (text or "").strip()
    if len(key) <= len(RULE_PREFIX) + 1 or not text:
        return {"ok": False, "error": "about 写这条规矩管的是什么，text 写规矩本身"}
    await conn.execute(
        "INSERT INTO butler_notes(key, body) VALUES ($1, $2) ON CONFLICT (key) DO UPDATE SET body=EXCLUDED.body, updated_at=now()",
        key, sealer.seal(text[:1200]))
    return {"ok": True, "rule": key[len(RULE_PREFIX):], "note": "已记下，以后每一轮对话都会带着它。"}


async def drop_rule(conn: asyncpg.Connection, about: str) -> dict[str, Any]:
    gone = await conn.fetchval("DELETE FROM butler_notes WHERE key=$1 AND NOT by_user RETURNING key", rule_key(about))
    return {"ok": True, "dropped": gone[len(RULE_PREFIX):]} if gone else {"ok": False, "error": "没有这条规矩"}


async def set_mark(conn: asyncpg.Connection, message_id: int, verdict: str) -> dict[str, Any] | None:
    role = await conn.fetchval("SELECT role FROM chat_messages WHERE id=$1", int(message_id))
    if role != "assistant":
        return None
    if not verdict:
        await conn.execute("DELETE FROM chat_message_marks WHERE message_id=$1", int(message_id))
        return {"message_id": int(message_id), "mark": None}
    await conn.execute(
        """INSERT INTO chat_message_marks(message_id, verdict) VALUES ($1, $2)
           ON CONFLICT (message_id) DO UPDATE SET
             handled_at = CASE WHEN chat_message_marks.verdict = EXCLUDED.verdict THEN chat_message_marks.handled_at END,
             handled_note = CASE WHEN chat_message_marks.verdict = EXCLUDED.verdict THEN chat_message_marks.handled_note ELSE '' END,
             verdict = EXCLUDED.verdict, updated_at = now()""",
        int(message_id), verdict)
    return {"message_id": int(message_id), "mark": verdict}


async def marks_for(conn: asyncpg.Connection, message_ids: list[int]) -> dict[int, str]:
    if not message_ids:
        return {}
    rows = await conn.fetch("SELECT message_id, verdict FROM chat_message_marks WHERE message_id = ANY($1::bigint[])", message_ids)
    return {int(r["message_id"]): r["verdict"] for r in rows}


async def recent_marks(conn: asyncpg.Connection, sealer: Sealer, *, days: int = 14, limit: int = 20, waiting_only: bool = False) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """SELECT k.message_id, k.verdict, k.updated_at, k.handled_at, k.handled_note, m.parts
           FROM chat_message_marks k JOIN chat_messages m ON m.id = k.message_id
           WHERE k.updated_at > now() - make_interval(days => $1)
             AND (NOT $3::bool OR (k.handled_at IS NULL AND k.verdict = ANY($4::text[])))
           ORDER BY k.updated_at DESC LIMIT $2""", int(days), int(limit), bool(waiting_only), list(NEEDS_ANSWER))
    now = datetime.now(timezone.utc)
    out = []
    for r in rows:
        said = _text_of(sealer, r["parts"])
        item: dict[str, Any] = {
            "message_id": int(r["message_id"]), "his_mark": r["verdict"], "label": VERDICTS[r["verdict"]],
            "at": r["updated_at"].isoformat(timespec="minutes"), "i_said": said[:600] + ("…" if len(said) > 600 else ""),
        }
        if r["verdict"] in NEEDS_ANSWER:
            if r["handled_at"]:
                item["answer"] = sealer.open(r["handled_note"]) if r["handled_note"] else ""
                item["answered_at"] = r["handled_at"].isoformat(timespec="minutes")
            else:
                item["waiting_hours"] = int((now - r["updated_at"]).total_seconds() // 3600)
        out.append(item)
    return out


async def answer_mark(conn: asyncpg.Connection, sealer: Sealer, message_id: int, note: str, *, pattern: str = "", lesson_key: str = "") -> dict[str, Any]:
    note = (note or "").strip()
    pat = rule_key(pattern)[len(RULE_PREFIX):] if pattern else ""
    if not note:
        return {"ok": False, "error": "text 写这条反馈的下场：你改了什么、以后怎么做，或者为什么不改"}
    waiting = await conn.fetchval("SELECT 1 FROM chat_message_marks WHERE message_id=$1 AND verdict = ANY($2::text[])", int(message_id), list(NEEDS_ANSWER))
    if not waiting:
        return {"ok": False, "error": "这句话上没有待处理的反馈"}
    await conn.execute("UPDATE chat_message_marks SET handled_at=now(), handled_note=$2, pattern=$3 WHERE message_id=$1",
                       int(message_id), sealer.seal(note[:600]), pat)
    return {"ok": True, "message_id": int(message_id), "pattern": pat}


async def marks_block(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, Any]:
    counts = {r["verdict"]: r["n"] for r in await conn.fetch(
        "SELECT verdict, count(*) AS n FROM chat_message_marks WHERE updated_at > now() - interval '14 days' GROUP BY 1")}
    bad = [m for m in await recent_marks(conn, sealer, limit=12) if m["his_mark"] in NEEDS_ANSWER][:6]
    return {"days": 14, "counts": {VERDICTS[k]: counts.get(k, 0) for k in VERDICTS},
            "not_landed": [{"his_mark": m["label"], "i_said": m["i_said"][:600], "at": m["at"],
                            **({"answer": m["answer"]} if m.get("answer") else {})} for m in bad]}


async def reach_stats(conn: asyncpg.Connection, sealer: Sealer, *, days: int = 7) -> dict[str, int]:
    rows = await conn.fetch(
        """WITH seq AS (
             SELECT id, role, created_at, lag(role) OVER w AS prev_role, lead(role) OVER w AS next_role, lead(parts) OVER w AS next_parts
             FROM chat_messages WHERE status='done' WINDOW w AS (PARTITION BY thread_id ORDER BY id))
           SELECT s.id, s.next_role, s.next_parts, k.verdict FROM seq s LEFT JOIN chat_message_marks k ON k.message_id = s.id
           WHERE s.role='assistant' AND s.created_at > now() - make_interval(days => $1) AND coalesce(s.prev_role, '') <> 'user'""", int(days))
    spoke = taken = refused = 0
    for r in rows:
        his = _text_of(sealer, r["next_parts"]) if r["next_role"] == "user" else ""
        if his.startswith("【验收】"):
            continue
        spoke += 1
        if r["verdict"] in NEEDS_ANSWER:
            refused += 1
        elif his or r["verdict"] == "got":
            taken += 1
    return {"spoke_first": spoke, "taken": taken, "refused": refused}


def _frac(n: int, d: int) -> float | None:
    return (n / d) if d else None


async def metrics(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, Any]:
    reach = await reach_stats(conn, sealer)
    cards = await conn.fetchrow(
        """SELECT count(*) AS total, count(*) FILTER (WHERE him) AS by_him,
                  count(*) FILTER (WHERE him AND status IN ('accepted','done','partial')) AS took,
                  count(*) FILTER (WHERE him AND status IN ('rejected','later','expired','undone')) AS passed
           FROM (SELECT status, decided_at IS NOT NULL AND split_part(coalesce(decided_by,''), ':', 1) IN ('owner','mail') AS him
                 FROM butler_items WHERE mode='suggested' AND created_at > now() - interval '14 days') t""")
    dont = await conn.fetchval("SELECT count(*) FROM chat_message_marks WHERE verdict='dont' AND updated_at > now() - interval '14 days'")
    portrait = {r["status"]: r["n"] for r in await conn.fetch("SELECT status, count(*) AS n FROM portrait_items GROUP BY 1")}
    briefs = await conn.fetchrow("SELECT count(*) AS total, count(seen_at) AS seen FROM briefs WHERE on_date >= current_date - 7")
    came = await conn.fetchval(
        """SELECT count(*) FROM (SELECT 1 FROM nijika_inbox WHERE task_kind='user_chat' AND created_at > now() - interval '7 days'
                                 GROUP BY (created_at AT TIME ZONE 'Asia/Tokyo')::date HAVING count(*) >= 3) t""")
    held = await held_back(conn, sealer, hours=24 * 7, limit=10)
    marks = await recent_marks(conn, sealer)
    rules = await list_rules(conn, sealer)

    def outcome(key: str, name: str, n: int | None, d: int | None, goals: tuple[float, float] | None, window: str, note: str = "") -> dict[str, Any]:
        return {"key": key, "name": name, "n": n, "d": d, "ratio": _frac(n, d) if n is not None and d else None,
                "goals": list(goals) if goals else None, "window": window, "note": note}

    confirmed = int(portrait.get("confirmed", 0))
    judged = confirmed + int(portrait.get("corrected", 0)) + int(portrait.get("dropped", 0))
    outcomes = [
        outcome("reach", "她主动找你，你接住的", reach["taken"], reach["spoke_first"], (0.4, 0.6), "近 7 天", "不算听歌搭话；回了话或点「懂我」算接住"),
        outcome("dont", "你点「别发这种」的", int(dont or 0), None, None, "近 14 天", "目标是 0"),
        outcome("cards", "建议卡你接的", int(cards["took"]), int(cards["took"]) + int(cards["passed"]), (0.75, 0.85), "近 14 天"),
        outcome("portrait", "对你的理解准头", confirmed, judged, (0.9, 0.9), "全部", "你确认的 ÷（确认 + 纠正 + 否掉）"),
        outcome("made", "她做的东西你点开的", int(briefs["seen"]), int(briefs["total"]), None, "近 7 天"),
        outcome("came", "一周里你来聊的天数", int(came or 0), 7, None, "近 7 天"),
    ]
    return {
        "sampled_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "outcomes": outcomes,
        "marks": {"labels": VERDICTS, "answer_hours": ANSWER_HOURS, "recent": marks},
        "held": {"days": 7, **held},
        "rules": rules,
    }


HER_OPS = "status、rule、drop_rule"


async def her_op(st: Any, *, op: str, key: str = "", text: str = "", about: str = "", kind: str = "", item_id: int | None = None) -> dict[str, Any]:
    act = (op or "").strip().lower()
    async with st.pool.acquire() as conn:
        if act == "status":
            return {"ok": True, "rules": await list_rules(conn, st.sealer), "marks_waiting": await recent_marks(conn, st.sealer, waiting_only=True)}
        if act == "rule":
            return await set_rule(conn, st.sealer, about or key, text)
        if act == "drop_rule":
            return await drop_rule(conn, about or key)
    return {"ok": False, "error": f"op 只能是 {HER_OPS}"}


async def her_brief(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, Any]:
    waiting = await recent_marks(conn, sealer, waiting_only=True, limit=10)
    return {"marks_waiting": len(waiting), "rules": len(await list_rules(conn, sealer))}


async def api_mark(request: Request, who: Any) -> Response:
    body = await http_core._body(request)
    verdict = str(body.get("verdict") or "").strip()
    if verdict and verdict not in VERDICTS:
        return http_core._json(400, {"error": "bad_verdict", "detail": "verdict 只能是 got、missed、dont，或空串收回"})
    async with http_core.state.pool.acquire() as conn:
        out = await set_mark(conn, int(request.path_params["message_id"]), verdict)
    if out is None:
        return http_core._json(404, {"error": "not_found", "detail": "没有这句话，或这句不是她说的"})
    return http_core._json(200, out)


async def api_growth(request: Request, who: Any) -> Response:
    st = http_core.state
    async with st.pool.acquire() as conn:
        return http_core._json(200, await metrics(conn, st.sealer))


async def page(request: Request, who: Any) -> Response:
    return RedirectResponse("/#/space/growth", status_code=302)


def routes() -> list[Route]:
    owner = http_core.api("sealed", owner_only=True)
    return [
        Route("/growth", http_core.api("read", owner_only=True)(page), methods=["GET"]),
        Route("/api/growth", owner(api_growth), methods=["GET"]),
        Route("/api/chat/messages/{message_id:int}/mark", owner(api_mark), methods=["PUT"]),
    ]
