"""邮件加密盲索引检索（M3）：库内零明文，用 HKDF 派生的截断 HMAC-SHA256 词片支持全历史 GIN 毫秒检索。

层级约束：只依赖 seal（基础层），零延迟内部导入。
"""

from __future__ import annotations

from typing import Any

import anyio
import asyncpg

from .seal import Sealer

SEARCH_CONTEXT = b"hakoniwa-mail-search-v1"
MAX_DOC_TOKENS = 512
MAX_QUERY_TOKENS = 16
BODY_CHARS = 6000


def tokens_for_message(
    sealer: Sealer,
    *,
    subject: str = "",
    sender: str = "",
    summary: str = "",
    action: str = "",
    body: str = "",
) -> list[str]:
    """为单封邮件生成去重盲索引词片（主题/发件人/摘要/待办优先，再补正文开头）。"""
    if not sealer.ready:
        return []
    blob = " ".join(p for p in (subject, sender, summary, action, (body or "")[:BODY_CHARS]) if p)
    return sealer.blind_tokens(blob, context=SEARCH_CONTEXT, max_tokens=MAX_DOC_TOKENS)


def merge_tokens(existing: list[str] | None, extra: list[str] | None, *, cap: int = MAX_DOC_TOKENS) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for seq in (existing or [], extra or []):
        for tok in seq:
            if not tok or tok in seen:
                continue
            seen.add(tok)
            out.append(tok)
            if len(out) >= cap:
                return out
    return out


def query_tokens(sealer: Sealer, q: str) -> list[str]:
    """把搜索词转为盲索引查询词片；太短的纯 ASCII（如单字母）返回空，交调用方回退全扫。"""
    if not sealer.ready or not (q or "").strip():
        return []
    return sealer.blind_tokens(q.strip()[:120], context=SEARCH_CONTEXT, max_tokens=MAX_QUERY_TOKENS)


async def index_message(
    conn: asyncpg.Connection,
    sealer: Sealer,
    msg_id: str,
    *,
    subject: str = "",
    sender: str = "",
    summary: str = "",
    action: str = "",
    body: str = "",
) -> int:
    """为指定邮件写入/合并盲索引词片，返回词片数。"""
    toks = tokens_for_message(sealer, subject=subject, sender=sender, summary=summary, action=action, body=body)
    if not toks:
        return 0
    row = await conn.fetchrow("SELECT search_tokens FROM mail_messages WHERE id=$1", msg_id)
    if row is None:
        return 0
    merged = merge_tokens(list(row["search_tokens"] or []), toks)
    await conn.execute("UPDATE mail_messages SET search_tokens=$2::text[] WHERE id=$1", msg_id, merged)
    return len(merged)


async def fetch_indexed_candidates(
    conn: asyncpg.Connection,
    sealer: Sealer,
    q: str,
    *,
    account: str | None = None,
    limit: int = 240,
    include_archived: bool = True,
    include_spam: bool = False,
    include_trash: bool = False,
) -> tuple[list[asyncpg.Record], bool]:
    """用 Postgres GIN 索引（search_tokens @> $1）全历史检索候选邮件行（不限 400 天）。
    返回 (rows, used_index)。调用方再做一次解密精确校验，消除截断碰撞与 CJK 2-gram 误命中。"""
    q_toks = query_tokens(sealer, q)
    if not q_toks:
        return [], False
    args: list[Any] = [q_toks]
    where = ["m.search_tokens @> $1::text[]"]
    if not (include_archived and include_spam and include_trash):
        box_cond = (
            "m.box <> 'trash'"
            if (include_archived and include_spam)
            else ("m.box NOT IN ('trash', 'spam')" if include_archived else "m.box = 'inbox'")
        )
        where.append(box_cond)
    if account:
        args.append(account)
        where.append(f"m.account = ${len(args)}")
    args.append(max(1, min(int(limit or 240), 500)))
    rows = await conn.fetch(
        f"""SELECT m.id, m.account, m.received_at, m.sender_domain, m.subject, m.sender, m.sealed_body, m.list_id,
                   m.thread_id, m.unread, m.box, m.list_unsubscribe, m.list_unsubscribe_post,
                   i.important, i.needs_action, i.action, i.summary, i.done_at, i.kind
            FROM mail_messages m
            LEFT JOIN mail_info i ON i.message_id = m.id
            WHERE {' AND '.join(where)}
            ORDER BY m.received_at DESC
            LIMIT ${len(args)}""",
        *args,
    )
    return list(rows), True


async def backfill_search_tokens(
    pool: asyncpg.Pool,
    sealer: Sealer,
    *,
    batch: int = 500,
    max_rows: int = 5000,
    reindex_existing: bool = False,
) -> int:
    """为存量邮件按批回填 search_tokens（默认补空行或旧 256 截断长信，reindex_existing=True 强制重切）。"""
    if not sealer.ready:
        return 0
    updated = 0
    last_id = ""
    where_cond = (
        "m.id > $1"
        if reindex_existing
        else "(cardinality(m.search_tokens) = 0 OR (cardinality(m.search_tokens) <= 256 AND length(m.sealed_body) > 1800)) AND m.id > $1"
    )
    while updated < max_rows:
        take = min(batch, max_rows - updated)
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                f"""SELECT m.id, m.subject, m.sender, m.sealed_body, i.summary, i.action
                   FROM mail_messages m
                   LEFT JOIN mail_info i ON i.message_id = m.id
                   WHERE {where_cond}
                   ORDER BY m.id ASC
                   LIMIT $2""",
                last_id, take,
            )
            if not rows:
                break
            last_id = rows[-1]["id"]

            def _compute(batch_rows: list[Any]) -> list[tuple[str, list[str]]]:
                pairs: list[tuple[str, list[str]]] = []
                for r in batch_rows:
                    subj = sealer.open(r["subject"]) if r["subject"] else ""
                    snd = sealer.open(r["sender"]) if r["sender"] else ""
                    summ = sealer.open(r["summary"]) if r["summary"] else ""
                    act = sealer.open(r["action"]) if r["action"] else ""
                    body = sealer.open(r["sealed_body"])[:BODY_CHARS] if r["sealed_body"] else ""
                    toks = tokens_for_message(sealer, subject=subj, sender=snd, summary=summ, action=act, body=body)
                    if toks:
                        pairs.append((r["id"], toks))
                return pairs

            pairs = await anyio.to_thread.run_sync(_compute, list(rows))
            if pairs:
                await conn.executemany(
                    "UPDATE mail_messages SET search_tokens=$2::text[] WHERE id=$1",
                    pairs,
                )
                updated += len(pairs)
            if len(rows) < take:
                break
    return updated
