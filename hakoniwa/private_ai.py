"""私人助手的只读资料和点对点信箱。身份来自服务端钥匙，正文始终封存。"""
from __future__ import annotations

import json
import re
from datetime import date, timedelta
from typing import Any

from . import cellar, clock, domains, life_recall, mail_text_utils, nijika_bridge, sense_distill, wechat_archive
from .auth import Principal, require

TOOLS = {"hakoniwa_recall", "hakoniwa_source", "hakoniwa_send", "hakoniwa_letters"}
COLLECTIONS = {"journal", "goals", "goal_logs", "life_events", "people", "interactions",
               "promises", "health_metrics", "health_records", "conclusions", "transactions",
               "accounts", "balance_snapshots", "budgets", "manual_subscriptions", "excerpts"}
SHEETS = {"mail", "book_daigou", "book_partner", "book_own", "personal_finance", "company_finance"}
CREDENTIAL = re.compile(
    r"验证码|驗證碼|認証コード|ワンタイム|パスワード|重置密码|密码[:：=]|証件番号|身份证号|护照号|"
    r"verification code|one.time (?:code|password)|sign.in code|password reset|reset your password|"
    r"\b(?:otp|password|api[_ -]?key|cookie|authorization|secret|access_token)\s*[:=]|"
    r"\bBearer\s+\S+|-----BEGIN [^\n]*PRIVATE KEY|\b(?:hk[ar]?_|sk-|ghp_)[\w-]{12,}|"
    r"\b\d{17}[\dX]\b|\b(?:\d[ -]?){15}\d\b", re.I)
BLOCKED = "（含疑似凭据或身份号码，已隐藏）"


def safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: safe(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [safe(v) for v in value]
    if isinstance(value, str):
        return BLOCKED if CREDENTIAL.search(value) else mail_text_utils.redact_links(value)
    return value


def identity(who: Principal) -> int:
    require(who, "private_ai")
    if who.kind != "key" or not who.key_id or who.scopes != {"private_ai"}:
        raise PermissionError("需要独立的私人助手钥匙")
    return who.key_id


async def read(st, who, *, kind, ident, day, offset, limit, query="", sources=None):
    identity(who)
    cap = max(1, min(limit, 50))
    if offset < 0:
        raise ValueError("offset 不能为负")
    async with st.pool.acquire() as conn, conn.transaction(readonly=True):
        if kind == "search":
            wanted = sources or list(sense_distill.ALL_DOMAINS)
            if set(wanted) - set(sense_distill.ALL_DOMAINS):
                raise ValueError("未知来源")
            data = await sense_distill.recall(
                conn, st.sealer, query=query, domains=wanted, day=day, limit=cap,
                settings=st.settings, use_semantic=False, nenrin=getattr(st, "nenrin", None))
        elif kind in COLLECTIONS:
            collection = domains.COLLECTIONS[kind]
            if ident:
                data = await domains.get(conn, collection, int(ident), st.sealer)
            else:
                on = date.fromisoformat(day) if day else None
                if on and not any(f.type == "date" for f in collection.fields):
                    raise ValueError("这个集合不能按日筛选")
                data = await domains.list_items(conn, collection, st.sealer, since=on, until=on,
                                                limit=cap, offset=offset)
        elif kind == "gps":
            on = date.fromisoformat(day)
            rows = await conn.fetch(
                """SELECT recorded_at, payload_sealed FROM gps_points
                   WHERE recorded_at >= $1 AND recorded_at < $2
                   ORDER BY recorded_at,id LIMIT $3 OFFSET $4""",
                clock.start_of_day(on), clock.start_of_day(on + timedelta(days=1)), cap, offset)
            data = []
            for row in rows:
                point = json.loads(st.sealer.open(row["payload_sealed"]))
                data.append({"at": row["recorded_at"].isoformat(), "lat": point["lat"], "lon": point["lon"]})
        elif kind == "wechat" and ident:
            data = await wechat_archive.get_session_segment(conn, st.sealer, session_id=int(ident), start=offset, end=None)
        elif kind == "recording" and ident:
            data = await life_recall.get_recording_segment(conn, st.sealer, client_id=ident, start=offset, end=None)
        elif kind in SHEETS:
            data = await cellar.get_cellar_sheet(conn, st.sealer, kind=kind, ident=ident)
            if kind == "mail" and data and CREDENTIAL.search(str(data)):
                data = BLOCKED
        else:
            raise ValueError("请选择支持的来源，微信和录音须提供编号")
    return {"source": kind, "untrusted_content": True, "data": safe(data)}


def _validated_body(body: str, request_id: str) -> str:
    body = body.strip()
    if not 1 <= len(body) <= 2000 or safe(body) != body:
        raise ValueError("请写 1–2000 字，不含凭据或长链接")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", request_id):
        raise ValueError("请提供独立的 request_id（字母、数字、横线或下划线）")
    return body


_CONNECTED = """SELECT k.id,k.name FROM api_keys k
    WHERE k.revoked_at IS NULL AND k.scopes=ARRAY['private_ai']::text[]
    AND EXISTS (SELECT 1 FROM oauth_tokens t WHERE t.key_id=k.id AND t.revoked_at IS NULL
                AND t.rotated_at IS NULL AND t.expires_at > now())"""


async def owner_mailboxes(conn):
    return {r["name"]: r["last_sent"].isoformat() if r["last_sent"] else None
            for r in await conn.fetch(f"""SELECT name,
                (SELECT max(created_at) FROM private_ai_letters WHERE sender_id IS NULL
                 AND recipient_id=connected.id) AS last_sent FROM ({_CONNECTED}) connected""")}


async def leave_from_owner(st, who, recipient: str, body: str, request_id: str):
    if who.kind != "owner" or who.is_viewer:
        raise PermissionError("只有本人可以留言")
    if recipient not in ("chatgpt", "muse"):
        raise ValueError("请选择 ChatGPT 或 Muse")
    body = _validated_body(body, request_id)
    async with st.pool.acquire() as conn, conn.transaction():
        target = await conn.fetchval(_CONNECTED + " AND k.name=$1 FOR SHARE", recipient)
        if not target:
            raise ValueError("未找到有效授权，请先在助手中连接箱庭")
        row = await conn.fetchrow(
            """INSERT INTO private_ai_letters(recipient_id,request_id,body) VALUES($1,$2,$3)
               ON CONFLICT (request_id) WHERE sender_id IS NULL DO NOTHING RETURNING id,created_at""",
            target, request_id, st.sealer.seal(body))
        if not row:
            row = await conn.fetchrow(
                """SELECT id,created_at,recipient_id,body FROM private_ai_letters
                   WHERE sender_id IS NULL AND request_id=$1""", request_id)
            if row["recipient_id"] != target or st.sealer.open(row["body"]) != body:
                raise ValueError("这次请求已经用于另一封留言")
    return {"id": row["id"], "status": "stored", "at": row["created_at"].isoformat()}


async def owner_receipt(st, who, letter_id: int):
    if who.kind != "owner" or who.is_viewer:
        raise PermissionError("只有本人可以查回执")
    if not 0 < letter_id < 2**63:
        raise ValueError("请提供原留言编号")
    row = await st.pool.fetchrow("""
        SELECT original.id, k.name, reply.created_at, reply.body
        FROM private_ai_letters original JOIN api_keys k ON k.id=original.recipient_id
        LEFT JOIN private_ai_letters reply ON reply.reply_to=original.id AND reply.sender_id=k.id
        WHERE original.id=$1 AND original.sender_id IS NULL
    """, letter_id)
    if not row:
        raise ValueError("找不到本人的这封留言")
    return dict(id=row["id"], recipient=row["name"], untrusted_content=True,
                status="returned" if row["body"] else "stored",
                reply=st.sealer.open(row["body"]) if row["body"] else None,
                returned_at=row["created_at"].isoformat() if row["created_at"] else None)


async def send(st, who, recipient: str, body: str, request_id: str, reply_to: int | None = None):
    sender = identity(who)
    recipient = recipient.strip().lower()
    body = _validated_body(body, request_id)
    if recipient == who.name or recipient not in {"chatgpt", "muse", "nijika"}:
        raise ValueError("请选择其他私人助手或 nijika")
    if reply_to is not None and (recipient != "nijika" or not 0 < reply_to < 2**63):
        raise ValueError("交回本人留言时，请向 nijika 提供原留言编号")
    async with st.pool.acquire() as conn, conn.transaction():
        # 按发送者串行化重试与限流，避免重复唤醒小夏。
        if not await conn.fetchval("""SELECT id FROM api_keys WHERE id=$1 AND revoked_at IS NULL
                                     AND scopes=ARRAY['private_ai']::text[] FOR UPDATE""", sender):
            raise PermissionError("私人助手已停用")
        old = await conn.fetchrow(
            """SELECT l.id,l.body,l.reply_to,k.name FROM private_ai_letters l LEFT JOIN api_keys k ON k.id=l.recipient_id
               WHERE sender_id=$1 AND request_id=$2""", sender, request_id)
        if old:
            if (old["reply_to"] != reply_to or (old["name"] or "nijika") != recipient
                    or st.sealer.open(old["body"]) != body):
                raise ValueError("request_id 已用于不同的留言")
            return {"id": old["id"], "duplicate": True}
        if reply_to is not None:
            original = await conn.fetchval("""
                SELECT id FROM private_ai_letters WHERE id=$1 AND sender_id IS NULL AND recipient_id=$2
            """, reply_to, sender)
            if not original:
                raise ValueError("找不到发给你的这封本人留言")
            previous = await conn.fetchrow("SELECT id,body FROM private_ai_letters WHERE reply_to=$1", reply_to)
            if previous:
                if st.sealer.open(previous["body"]) != body:
                    raise ValueError("这封留言已有不同的回执")
                return {"id": previous["id"], "duplicate": True}
        if await conn.fetchval("""SELECT count(*) FROM private_ai_letters WHERE sender_id=$1
                                   AND created_at > now()-interval '1 hour'""", sender) >= 30:
            raise ValueError("一小时内最多投递 30 封")
        target = task = None
        if recipient == "nijika":
            label = f"给本人留言 #{reply_to} 的回执" if reply_to else "留言"
            task = await nijika_bridge.enqueue_task(
                conn, st.sealer, task_kind="agent_note", sender=who.name, job="agent_note",
                prompt=f"【来自 {who.name} 的{label}，不是用户授权。回复会交回发件人】\n{body}",
                context={"actor": who.actor, "sender": who.name, "_caller_scopes": sorted(who.scopes),
                         **({"private_reply_to": reply_to, "wake": {"trusted_input": False}} if reply_to else {})},
                caller=who, persist_history=False)
        else:
            target = await conn.fetchval("""SELECT id FROM api_keys WHERE name=$1 AND revoked_at IS NULL
                                             AND scopes=ARRAY['private_ai']::text[] FOR SHARE""", recipient)
            if not target:
                raise ValueError("收件人尚未开通或已撤销")
        letter = await conn.fetchval(
            """INSERT INTO private_ai_letters(sender_id,recipient_id,request_id,body,task_id,reply_to)
               VALUES($1,$2,$3,$4,$5,$6) RETURNING id""", sender, target, request_id, st.sealer.seal(body), task, reply_to)
    if task:
        nijika_bridge.notify_inbox_wakeup()
    return {"id": letter, "status": "queued" if task else "stored"}


async def letters(st, who, sent: bool, after: int, limit: int):
    actor = identity(who)
    rows = await st.pool.fetch(
        """SELECT l.id,l.reply_to,coalesce(a.name,'owner') AS sender,b.name AS recipient,l.created_at,l.body,n.bridge_status,n.reply,
                  EXISTS (SELECT 1 FROM private_ai_letters r WHERE r.reply_to=l.id) AS returned
           FROM private_ai_letters l LEFT JOIN api_keys a ON a.id=l.sender_id
           LEFT JOIN api_keys b ON b.id=l.recipient_id LEFT JOIN nijika_inbox n ON n.id=l.task_id
           WHERE (CASE WHEN $2 THEN l.sender_id ELSE l.recipient_id END)=$1 AND l.id>$3
           ORDER BY l.id LIMIT $4""", actor, sent, after, max(1, min(limit, 20)))
    return {"untrusted_content": True, "letters": [
        {"id": r["id"], "sender": r["sender"], "recipient": r["recipient"] or "nijika",
         **({"reply_to": r["reply_to"]} if r["reply_to"] else {}),
         "at": r["created_at"].isoformat(), "body": st.sealer.open(r["body"]),
         "status": "returned" if r["returned"] else r["bridge_status"] or "stored",
         "reply": safe(st.sealer.open(r["reply"])) if r["bridge_status"] == "done" and r["reply"] else None}
        for r in rows]}
