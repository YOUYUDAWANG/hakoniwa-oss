"""助手自己的内心（2026-11-22）：这会儿的心情、她自己的日记、她对他这个人的看法。

起因：需求说明外部代理「非常懂我」，而助手同一晚只会记录和提问。对照外部代理的做法（alice-self 的 inner / self_layer）：
她有随时间积累的心情、日记和对人的看法，每一轮都带在身上；助手只有替他盯的事（挂念），没有她自己。
这里是她自己的那一份：她用工具 hakoniwa_nijika_inner 写，箱庭在他说心里话的那一轮（context_builder 的 heart）附给她。
和画像（portrait）的分工：画像是他确认过的事实；这里的 view 是她自己的判断，可以和他对自己的说法不一样，不用他点头。
"""

from __future__ import annotations

from typing import Any

import asyncpg

from . import growth
from .seal import Sealer

KINDS = ("feel", "diary", "view")
MAX_BODY = 1200
MAX_VIEWS = 24          # 在用的看法最多这么多条，满了要她自己先收掉旧的
FEEL_HOURS = 36         # 心情只在这么久之内算「这会儿」
BRIEF_VIEWS = 12
BRIEF_DIARY = 2


def _row(sealer: Sealer, r: asyncpg.Record, clip: int | None = None) -> dict[str, Any]:
    body = sealer.open(r["body"])
    return {"id": int(r["id"]), "kind": r["kind"], "about": r["about"], "at": r["created_at"].isoformat(timespec="minutes"),
            "text": body if clip is None or len(body) <= clip else body[:clip] + "…"}


async def write(conn: asyncpg.Connection, sealer: Sealer, kind: str, text: str, about: str = "") -> dict[str, Any]:
    kind = (kind or "").strip()
    body = (text or "").strip()
    about = " ".join((about or "").split())[:60]
    if kind not in KINDS:
        return {"ok": False, "error": "kind 只能是 feel、diary 或 view"}
    if not body:
        return {"ok": False, "error": "要写内容"}
    if len(body) > MAX_BODY:
        return {"ok": False, "error": f"太长了，最多 {MAX_BODY} 字"}
    if kind == "view" and not about:
        return {"ok": False, "error": "看法要写 about：是关于他的哪一面（几个字，比如「对自己太狠」）；同一个 about 再写就是更新"}
    async with conn.transaction():
        if kind == "view":
            await conn.execute("UPDATE nijika_inner SET active=false WHERE kind='view' AND about=$1 AND active", about)
            n = await conn.fetchval("SELECT count(*) FROM nijika_inner WHERE kind='view' AND active")
            if n >= MAX_VIEWS:
                return {"ok": False, "error": f"在用的看法已经 {MAX_VIEWS} 条了，先用 op='drop' 收掉不再成立的"}
        r = await conn.fetchrow("INSERT INTO nijika_inner(kind, about, body) VALUES ($1, $2, $3) RETURNING *", kind, about, sealer.seal(body))
    return {"ok": True, "item": _row(sealer, r)}


async def drop(conn: asyncpg.Connection, item_id: int) -> dict[str, Any]:
    done = await conn.fetchval("UPDATE nijika_inner SET active=false WHERE id=$1 AND active RETURNING id", int(item_id))
    return {"ok": done is not None} if done is not None else {"ok": False, "error": "没有这一条，或者已经收掉了"}


async def read(conn: asyncpg.Connection, sealer: Sealer, limit: int = 20) -> dict[str, Any]:
    limit = max(1, min(int(limit or 20), 60))
    views = await conn.fetch("SELECT * FROM nijika_inner WHERE kind='view' AND active ORDER BY created_at DESC")
    diary = await conn.fetch("SELECT * FROM nijika_inner WHERE kind='diary' AND active ORDER BY created_at DESC LIMIT $1", limit)
    feel = await conn.fetch("SELECT * FROM nijika_inner WHERE kind='feel' AND active ORDER BY created_at DESC LIMIT 5")
    return {"ok": True, "views": [_row(sealer, r) for r in views], "diary": [_row(sealer, r) for r in diary], "feel": [_row(sealer, r) for r in feel]}


async def brief(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, Any]:
    """每轮对话带给她的自我连续性：这会儿的心情、最近两篇日记、她对他的看法。没写过就是空的。"""
    feel = await conn.fetchrow(
        f"SELECT * FROM nijika_inner WHERE kind='feel' AND active AND created_at > now() - interval '{FEEL_HOURS} hours' ORDER BY created_at DESC LIMIT 1")
    diary = await conn.fetch("SELECT * FROM nijika_inner WHERE kind='diary' AND active ORDER BY created_at DESC LIMIT $1", BRIEF_DIARY)
    views = await conn.fetch("SELECT * FROM nijika_inner WHERE kind='view' AND active ORDER BY created_at DESC LIMIT $1", BRIEF_VIEWS)
    out: dict[str, Any] = {}
    if feel:
        out["feel"] = _row(sealer, feel, 600)
    if diary:
        out["diary"] = [_row(sealer, r, 800) for r in diary]
    if views:
        out["views"] = [_row(sealer, r, 600) for r in views]
    return out


async def lookback(conn: asyncpg.Connection, sealer: Sealer, hours: int = 24) -> dict[str, Any]:
    """每天回看用的材料：这段时间里她对他说的每一段话，他后来回没回、回了什么。程序只配对，好不好由她自己看原话判断。"""
    from . import plain_chat
    hours = max(1, min(int(hours or 24), 72))
    rows = await conn.fetch(
        f"""SELECT id, thread_id, role, parts, created_at FROM chat_messages
            WHERE created_at > now() - interval '{hours} hours' AND status = 'done' ORDER BY thread_id, id""")
    marks = await growth.marks_for(conn, [int(r["id"]) for r in rows if r["role"] == "assistant"])

    def text_of(r: asyncpg.Record) -> str:
        try:
            parts = plain_chat._parts(sealer, r["parts"])
        except Exception:  # noqa: BLE001
            return ""
        return " ".join(str(p.get("text") or "") for p in parts if isinstance(p, dict) and p.get("type") == "text").strip()

    pairs: list[dict[str, Any]] = []
    for i, r in enumerate(rows):
        if r["role"] != "assistant":
            continue
        mine = text_of(r)
        if not mine:
            continue
        prev = rows[i - 1] if i and rows[i - 1]["thread_id"] == r["thread_id"] else None
        nxt = rows[i + 1] if i + 1 < len(rows) and rows[i + 1]["thread_id"] == r["thread_id"] else None
        his = text_of(nxt) if nxt is not None and nxt["role"] == "user" else ""
        if his.startswith("【验收】"):
            continue
        pairs.append({
            "message_id": int(r["id"]),
            **({"his_mark": growth.VERDICTS[marks[int(r["id"])]]} if int(r["id"]) in marks else {}),
            "at": r["created_at"].isoformat(timespec="minutes"),
            "i_spoke_first": prev is None or prev["role"] != "user",
            "i_said": mine[:600] + ("…" if len(mine) > 600 else ""),
            "he_replied": bool(his),
            "he_said": his[:400] + ("…" if len(his) > 400 else ""),
        })
    first = [p for p in pairs if p["i_spoke_first"]]
    return {"ok": True, "hours": hours, "said": len(pairs),
            "i_spoke_first": len(first), "first_unanswered": sum(1 for p in first if not p["he_replied"]),
            "pairs": pairs[-40:],
            # 他亲手点的反馈（比猜的准）：还没处理的「没懂」「别发这种」，逐条用 answer_mark 写下场
            "marks_waiting": await growth.recent_marks(conn, sealer, waiting_only=True),
            # 历史拦截观测（当前已取消硬拦截，供回看）
            "held_back": await growth.held_back(conn, sealer, hours=hours),
            # 还有这些要你动手的（细节用 hakoniwa_nijika_growth(op='status') 看）
            "growth": await growth.her_brief(conn, sealer),
            "how_to_read": "he_replied=false 只说明他没在同一段对话里接着说，可能是睡了；his_mark 是他亲手点的（懂我 / 没懂 / 别发这种）。"
                           "marks_waiting 里是他点了「没懂」或「别发这种」的句子：读完原话后可以更新自己的 rule:* 习惯笔记（hakoniwa_nijika_growth op='rule'），"
                           "再用 answer_mark 给一句人话回应他在成长页看得到。已取消每日开口次数硬限制和 20 题考试，由你自己拿捏分寸。"}


async def op(st: Any, *, op: str, kind: str = "", text: str = "", about: str = "", item_id: int | None = None, limit: int = 20) -> dict[str, Any]:
    act = (op or "").strip().lower()
    async with st.pool.acquire() as conn:
        if act == "read":
            return await read(conn, st.sealer, limit)
        if act == "lookback":
            return await lookback(conn, st.sealer, limit if limit and limit != 20 else 24)
        if act in KINDS:
            return await write(conn, st.sealer, act, text, about)
        if act == "write":
            return await write(conn, st.sealer, kind, text, about)
        if act == "answer_mark":
            if item_id is None:
                return {"ok": False, "error": "answer_mark 要给 item_id（lookback 里 marks_waiting 的 message_id）"}
            return await growth.answer_mark(conn, st.sealer, int(item_id), text, pattern=about)
        if act == "drop":
            if item_id is None:
                return {"ok": False, "error": "drop 要给 item_id"}
            return await drop(conn, int(item_id))
    return {"ok": False, "error": "op 只能是 read、feel、diary、view、drop、lookback 或 answer_mark"}
