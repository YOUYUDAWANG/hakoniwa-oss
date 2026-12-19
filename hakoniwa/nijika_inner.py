"""小夏自己的内心（2026-11-22，V8 解放独立观点主位）：这会儿的心情、她自己的日记、她的长期看法与开放疑问。

起因：预期爱丽丝「非常懂我」，而虹夏同一晚只会记录和提问。对照爱丽丝的做法（alice-self 的 inner / self_layer）：
她有随时间积累的心情、日记和独立看法，每一轮都带在身上。
这里是他/审美/技术/创作/世界都可承载的自我层：她用工具 hakoniwa_nijika_inner 显式写入，箱庭在对话里附给她。
和画像（portrait）的分工：画像是他确认过的事实；这里的 view 是小夏自己的独立判断、审美转向与开放疑问（含 1 句适用/失效边界 scope_condition），可以和他的偏好不同，不用他点头；但晋升与退役必须由模型/Agent 核对多日证据与实测结果后显式调用，严禁外围脚本自动替她盖章写入。
"""

from __future__ import annotations

import json
from typing import Any

import asyncpg

from . import daytalk, growth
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
        if kind == "feel":
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock(hashtext('nijika_inner:feel'))")
                await conn.execute("UPDATE nijika_inner SET active=false WHERE kind='feel' AND active")
            return {"ok": True, "cleared": True, "kind": "feel"}
        return {"ok": False, "error": "要写内容"}
    if len(body) > MAX_BODY:
        return {"ok": False, "error": f"太长了，最多 {MAX_BODY} 字"}
    if kind == "view" and not about:
        return {"ok": False, "error": "看法要写 about：主题标签（几个字，比如「极繁排版」「声学节拍」「对自己」）；同一个 about 再写就是更新"}
    prev_claim: str | None = None
    async with conn.transaction():
        if kind == "feel":
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('nijika_inner:feel'))")
            await conn.execute("UPDATE nijika_inner SET active=false WHERE kind='feel' AND active")
        elif kind == "view":
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('nijika_inner:view'))")
            prev_row = await conn.fetchrow(
                "SELECT body FROM nijika_inner WHERE kind='view' AND about=$1 AND active ORDER BY created_at DESC LIMIT 1",
                about,
            )
            if prev_row is not None:
                prev_claim = sealer.open(prev_row["body"])
            await conn.execute("UPDATE nijika_inner SET active=false WHERE kind='view' AND about=$1 AND active", about)
            n = await conn.fetchval("SELECT count(*) FROM nijika_inner WHERE kind='view' AND active")
            if n >= MAX_VIEWS:
                return {"ok": False, "error": f"在用的看法已经 {MAX_VIEWS} 条了，先用 op='drop' 收掉不再成立的"}
        r = await conn.fetchrow("INSERT INTO nijika_inner(kind, about, body) VALUES ($1, $2, $3) RETURNING *", kind, about, sealer.seal(body))
    out: dict[str, Any] = {"ok": True, "item": _row(sealer, r)}
    if prev_claim is not None:
        out["previous_claim"] = prev_claim
    return out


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
    """每轮对话带给她的自我连续性：这会儿的心情、最近两篇日记、她的长期看法与开放疑问。没写过就是空的。"""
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
        f"""SELECT m.id, m.thread_id, m.role, m.parts, m.parent_id, m.created_at,
                   t.title AS thread_title, t.pin_key, br.request_context, br.origin_message_id,
                   origin_user.parts AS origin_parts
            FROM chat_messages m
            LEFT JOIN chat_threads t ON t.id = m.thread_id
            LEFT JOIN butler_runs br ON br.id = m.run_id
            LEFT JOIN chat_messages origin_user
              ON origin_user.id = br.origin_message_id
             AND origin_user.thread_id = m.thread_id
             AND origin_user.role = 'user'
            WHERE m.created_at > now() - interval '{hours} hours' AND m.status = 'done'
              AND coalesce(t.created_by, '') = ''
              AND NOT EXISTS(SELECT 1 FROM persona_cards p WHERE p.thread_id=m.thread_id)
            ORDER BY m.thread_id, m.id""")
    rows_by_id = {int(r["id"]): r for r in rows}
    marks = await growth.marks_for(conn, [int(r["id"]) for r in rows if r["role"] == "assistant"])

    def text_of(r: asyncpg.Record) -> str:
        try:
            parts = plain_chat._parts(sealer, r["parts"])
        except Exception:  # noqa: BLE001
            return ""
        return " ".join(str(p.get("text") or "") for p in parts if isinstance(p, dict) and p.get("type") == "text").strip()

    def is_no_observe_row(r: asyncpg.Record) -> bool:
        raw_rc = r.get("request_context")
        if not raw_rc:
            return False
        try:
            parsed = json.loads(sealer.open(raw_rc))
            return isinstance(parsed, dict) and bool(parsed.get("no_observe"))
        except Exception:  # noqa: BLE001
            return False

    probe_threads: set[int] = set()
    no_observe_mids: set[int] = set()
    for r in rows:
        if r["thread_title"] and daytalk.is_probe_label(sealer.open(r["thread_title"])):
            probe_threads.add(int(r["thread_id"]))
        if is_no_observe_row(r):
            no_observe_mids.add(int(r["id"]))
            if r["pin_key"] != "main":
                probe_threads.add(int(r["thread_id"]))
    pairs: list[dict[str, Any]] = []
    for i, r in enumerate(rows):
        if int(r["thread_id"]) in probe_threads or int(r["id"]) in no_observe_mids or r["role"] != "assistant":
            continue
        mine = text_of(r)
        if not mine:
            continue
        prev = rows[i - 1] if i and rows[i - 1]["thread_id"] == r["thread_id"] else None
        nxt = rows[i + 1] if i + 1 < len(rows) and rows[i + 1]["thread_id"] == r["thread_id"] else None
        origin_his = text_of({"parts": r["origin_parts"]}) if r["role"] == "assistant" and r["origin_parts"] else ""
        if not origin_his and r["role"] == "assistant":
            try:
                parts = plain_chat._parts(sealer, r["parts"])
            except Exception:  # noqa: BLE001
                parts = []
            reply_id = next(
                (int(p["message_id"]) for p in parts if isinstance(p, dict)
                 and p.get("type") == "reply_to" and str(p.get("message_id") or "").isdigit()),
                None,
            )
            replied = rows_by_id.get(reply_id) if reply_id is not None else None
            if replied is not None and replied["role"] == "user":
                origin_his = text_of(replied)
            elif reply_id is not None:
                raw_replied = await conn.fetchval(
                    "SELECT parts FROM chat_messages WHERE id=$1 AND thread_id=$2 AND role='user'",
                    reply_id, int(r["thread_id"]),
                )
                if raw_replied:
                    origin_his = text_of({"parts": raw_replied})
        his = origin_his or (text_of(nxt) if nxt is not None and nxt["role"] == "user" else "")
        if daytalk.is_probe(his) or (prev is not None and prev["role"] == "user" and daytalk.is_probe(text_of(prev))):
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
            "how_to_read": "he_replied=false、lapsed 或 by_system 只代表无态度沉默（如睡了或未看），绝不能当成拒绝或立新规矩；his_mark 是他亲手点的（懂我 / 没懂 / 别发这种）。"
                           "四类信息严格隔离：① feel 为 ≤36h 临时运行态情绪，不升入 view 也不入年轮；② diary 必须写清主语（kumo 的… vs 小夏自己…）；③ 未实现想法或脑洞保留 [未实现草稿] 标签；④ view 可记录小夏自己的审美转向、独立观点与开放疑问（不限于关于他，尽量附 1 句适用/失效边界 scope_condition），仅沉淀跨会话 ≥2 次独立证据或实测印证的持久判断（绝不因单次抱怨建规矩；晋升与淘汰必须由模型/Agent 核对多日证据与实测后显式调用，严禁外围脚本自动替她盖章写入），同 about 更新时核对返回的 previous_claim 保留原有判断范围防单场景窄化，遇确凿反例主动 op='drop' 淘汰。"
                           "marks_waiting 里是他点了「没懂」或「别发这种」的句子：优先用 answer_mark 的 better_reply 写出当时面对他那句 he_said 你真正该怎么自然接话（具体正反例最管用，少写空泛检讨规矩），"
                           "text 写一句人话回应他在成长页看得到。已取消每日开口次数硬限制和 20 题考试，由你自己拿捏分寸。"}


async def op(
    st: Any, *, op: str, kind: str = "", text: str = "", about: str = "",
    item_id: int | None = None, limit: int = 20, better_reply: str = "",
) -> dict[str, Any]:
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
            return await growth.answer_mark(conn, st.sealer, int(item_id), text, pattern=about, better_reply=better_reply)
        if act == "drop":
            if item_id is None:
                return {"ok": False, "error": "drop 要给 item_id"}
            return await drop(conn, int(item_id))
    return {"ok": False, "error": "op 只能是 read、feel、diary、view、drop、lookback 或 answer_mark"}
