"""统一零明文加密盲索引引擎（路线 B）：
基于 Sealer HKDF + 截断 HMAC-SHA256 与 Postgres GIN 索引，统一替代 domains / life_recall 的全表内存 AES 解密扫描。

数学与安全不变量：
1. 库内零明文：仅存截断 HMAC-SHA256 词片（10 字节 base64url）；
2. 跨集合防关联：每个 entity_kind 使用独立 HKDF 上下文 `hakoniwa-search-v1:{entity_kind}` 派生子密钥；
3. 封存权限物理隔离：每个实体的明文字段与封存字段分存在 `is_sealed=FALSE` 与 `is_sealed=TRUE` 两行，
   无 `sealed` 权限的查询恒带 `is_sealed=FALSE`，连封存字段关键词的存在性都无法探测；
4. 零漏召回不变量（q.lower() in doc.lower() => query_tokens(q) <= doc_tokens(doc) OR doc.truncated）：
   - ASCII 连续片段（len >= 3）发全部 3-gram，覆盖任意英文子串与域名（如 scholar/ship/chao/example.com）；
   - CJK/假名/韩文连续片段（len >= 2）发全部 2-gram；
   - 单字 CJK/假名或 <3 字纯 ASCII 查词返回空词片，由调用方安全回退精确扫描；
   - 极长文档超词片/字符上限时置 `truncated=TRUE`，查询恒并入 `truncated=TRUE` 候选行，杜绝尾部静默漏召回；
5. 100% 可重建 + 旁路写安全：重建在单事务内加表级 SHARE 锁；任何绕过 domains 的直接 SQL 写入由语句级触发器自动清空水位。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
from datetime import date, datetime, timezone
from typing import Any

import asyncpg

from .seal import Sealer

MAX_DOC_TOKENS = 4096
MAX_QUERY_TOKENS = 24
TEXT_CAP_CHARS = 32000

_ASCII_RUN_RE = re.compile(r"[a-z0-9._@+-]+")
_CJK_RUN_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+")


def _context_for(entity_kind: str) -> bytes:
    return f"hakoniwa-search-v1:{entity_kind}".encode("utf-8")


def _as_timestamptz(val: Any) -> datetime:
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
    if isinstance(val, date):
        return datetime(val.year, val.month, val.day, tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def _open_if_needed(sealer: Sealer, val: Any, *, is_sealed: bool) -> str:
    if val is None:
        return ""
    if isinstance(val, (list, tuple)):
        return " ".join(_open_if_needed(sealer, x, is_sealed=is_sealed) for x in val if x is not None)
    text = str(val)
    if not text:
        return ""
    if is_sealed:
        try:
            return sealer.open(text)
        except Exception:  # noqa: BLE001
            return ""
    return text


def extract_substring_terms(text: str, *, max_tokens: int = MAX_DOC_TOKENS) -> tuple[list[str], bool]:
    """提取满足子串必要条件的词片集（ASCII 3-gram + CJK 2-gram），并返回是否发生截断。"""
    raw = (text or "").lower()
    if not raw.strip():
        return [], False
    truncated = len(raw) > TEXT_CAP_CHARS
    chunk = raw[:TEXT_CAP_CHARS]
    toks: list[str] = []
    seen: set[str] = set()

    def push(tok: str) -> bool:
        nonlocal truncated
        if tok in seen:
            return True
        if len(toks) >= max_tokens:
            truncated = True
            return False
        seen.add(tok)
        toks.append(tok)
        return True

    for m in _ASCII_RUN_RE.finditer(chunk):
        run = m.group(0)
        if len(run) >= 3:
            for i in range(len(run) - 2):
                if not push(f"a:{run[i : i + 3]}"):
                    return toks, truncated
    for m in _CJK_RUN_RE.finditer(chunk):
        run = m.group(0)
        if len(run) >= 2:
            for i in range(len(run) - 1):
                if not push(f"c:{run[i : i + 2]}"):
                    return toks, truncated
    return toks, truncated


def _hmac_terms(sealer: Sealer, entity_kind: str, terms: list[str]) -> list[str]:
    if not sealer.ready or not terms:
        return []
    key = sealer.derive_key(_context_for(entity_kind))
    return [
        base64.urlsafe_b64encode(hmac.new(key, t.encode("utf-8"), hashlib.sha256).digest()[:10]).decode().rstrip("=")
        for t in terms
    ]


def build_tokens(sealer: Sealer, entity_kind: str, text: str, *, max_tokens: int = MAX_DOC_TOKENS) -> tuple[list[str], bool]:
    if not sealer.ready or not (text or "").strip():
        return [], False
    terms, truncated = extract_substring_terms(text, max_tokens=max_tokens)
    return _hmac_terms(sealer, entity_kind, terms), truncated


def query_tokens(sealer: Sealer, entity_kind: str, q: str) -> list[str]:
    """将搜索词转为子串必含盲索引词片；单字 CJK/假名或 <3 字纯 ASCII 返回空，交调用方回退安全扫描。"""
    if not sealer.ready or not (q or "").strip():
        return []
    terms, _ = extract_substring_terms(q.strip()[:120], max_tokens=MAX_QUERY_TOKENS)
    return _hmac_terms(sealer, entity_kind, terms)


async def mark_indexing_tx(conn: asyncpg.Connection, entity_kind: str) -> None:
    """在当前事务中声明本条 domains SQL 将同步维护盲索引，避免触发器误删水位。"""
    await conn.execute("SELECT set_config('hakoniwa.search_indexing', $1, true)", entity_kind)


async def clear_indexing_tx(conn: asyncpg.Connection) -> None:
    """结束单条 domains SQL 豁免，使后续钩子里的任何直接 SQL 仍受触发器保护。"""
    await conn.execute("SELECT set_config('hakoniwa.search_indexing', '', true)")


def extract_collection_texts(c: Any, row: Any, sealer: Sealer) -> tuple[str, str, datetime]:
    """从 domains 集合行中拆分非封存文本与封存文本（严格尊重集合级与字段级 sealed 标记）。"""
    plain_parts: list[str] = []
    sealed_parts: list[str] = []
    row_keys = set(row.keys())
    for f in c.fields:
        if f.name not in row_keys or f.type not in ("text", "longtext", "choice", "tags"):
            continue
        is_field_sealed = bool(c.sealed or f.sealed)
        txt = _open_if_needed(sealer, row[f.name], is_sealed=bool(f.sealed))
        if not txt:
            continue
        if is_field_sealed:
            sealed_parts.append(txt)
        else:
            plain_parts.append(txt)
    occ = (
        row["on_date"] if "on_date" in row_keys and row["on_date"] is not None
        else row["occurred_at"] if "occurred_at" in row_keys and row["occurred_at"] is not None
        else row["updated_at"] if "updated_at" in row_keys and row["updated_at"] is not None
        else row["created_at"] if "created_at" in row_keys and row["created_at"] is not None
        else datetime.now(timezone.utc)
    )
    return " ".join(plain_parts), " ".join(sealed_parts), _as_timestamptz(occ)


async def upsert_entity(
    conn: asyncpg.Connection,
    sealer: Sealer,
    entity_kind: str,
    entity_id: int,
    *,
    plain_text: str = "",
    sealed_text: str = "",
    occurred_at: Any = None,
) -> None:
    """在当前事务内原子同步单条实体的非封存/封存两份盲索引行，清空不再含词片的旧行。"""
    if not sealer.ready:
        return
    eid = int(entity_id)
    occ = _as_timestamptz(occurred_at)
    # is_sealed=FALSE 仅含明文词片（无 sealed 权限绝不可探测封存字段）；
    # is_sealed=TRUE 含 明文+封存 合并词片，确保有权限用户的跨字段多词查询单次 GIN 即可命中！
    combined_sealed = f"{plain_text} {sealed_text}".strip() if (sealed_text or "").strip() else ""
    for is_sealed, text in ((False, plain_text), (True, combined_sealed)):
        toks, truncated = build_tokens(sealer, entity_kind, text)
        if toks or truncated:
            await conn.execute(
                """INSERT INTO search_tokens_index(entity_kind, entity_id, is_sealed, occurred_at, tokens, truncated)
                   VALUES ($1, $2, $3, $4, $5::text[], $6)
                   ON CONFLICT (entity_kind, entity_id, is_sealed) DO UPDATE
                   SET occurred_at = EXCLUDED.occurred_at,
                       tokens = EXCLUDED.tokens,
                       truncated = EXCLUDED.truncated""",
                entity_kind, eid, is_sealed, occ, toks, truncated,
            )
        else:
            await conn.execute(
                "DELETE FROM search_tokens_index WHERE entity_kind=$1 AND entity_id=$2 AND is_sealed=$3",
                entity_kind, eid, is_sealed,
            )
    await conn.execute(
        """UPDATE search_index_watermark
           SET max_entity_id = GREATEST(max_entity_id, $2), rebuilt_at = now()
           WHERE entity_kind = $1""",
        entity_kind, eid,
    )


async def delete_entity(conn: asyncpg.Connection, entity_kind: str, entity_id: int) -> None:
    await conn.execute(
        "DELETE FROM search_tokens_index WHERE entity_kind=$1 AND entity_id=$2",
        entity_kind, int(entity_id),
    )


async def index_collection_row(conn: asyncpg.Connection, c: Any, row: Any, sealer: Sealer) -> None:
    plain_text, sealed_text, occ = extract_collection_texts(c, row, sealer)
    await upsert_entity(
        conn, sealer, c.name, int(row["id"]),
        plain_text=plain_text, sealed_text=sealed_text, occurred_at=occ,
    )


async def is_kind_ready(conn: asyncpg.Connection, entity_kind: str, table: str) -> bool:
    """仅当该集合已完成历史回填、未被旁路 SQL 失效，且权威表不存在高于水位的未索引新行时，才信任索引覆盖全历史。"""
    wm = await conn.fetchval(
        "SELECT max_entity_id FROM search_index_watermark WHERE entity_kind=$1",
        entity_kind,
    )
    if wm is None:
        return False
    newer = await conn.fetchval(f"SELECT 1 FROM {table} WHERE id > $1 LIMIT 1", int(wm))
    return newer is None


async def fetch_candidate_ids(
    conn: asyncpg.Connection,
    sealer: Sealer,
    entity_kind: str,
    q: str,
    *,
    can_sealed: bool,
    limit: int = 200,
) -> tuple[list[int], bool]:
    """经 GIN 索引查出匹配所有查询词片（或超长截断兜底）的候选实体 ID（按时间倒序）。返回 (ids, used_index)。"""
    q_toks = query_tokens(sealer, entity_kind, q)
    if not q_toks:
        return [], False
    cap = max(1, min(int(limit or 200), 1000))
    if can_sealed:
        rows = await conn.fetch(
            """SELECT entity_id, max(occurred_at) AS occ
               FROM search_tokens_index
               WHERE entity_kind = $1 AND (tokens @> $2::text[] OR truncated = TRUE)
               GROUP BY entity_id
               ORDER BY occ DESC, entity_id DESC
               LIMIT $3""",
            entity_kind, q_toks, cap,
        )
    else:
        rows = await conn.fetch(
            """SELECT entity_id
               FROM search_tokens_index
               WHERE entity_kind = $1 AND is_sealed = FALSE AND (tokens @> $2::text[] OR truncated = TRUE)
               ORDER BY occurred_at DESC, entity_id DESC
               LIMIT $3""",
            entity_kind, q_toks, cap,
        )
    return [int(r["entity_id"]) for r in rows], True


async def rebuild_collection(conn: asyncpg.Connection, c: Any, sealer: Sealer, *, batch: int = 500) -> int:
    """在单事务内加表级 SHARE 锁，从权威集合表 100% 原子重建该集合盲索引（不阻塞读，杜绝并发覆盖与半截可见）。"""
    if not sealer.ready:
        return 0
    total = 0
    async with conn.transaction():
        await conn.execute(f"LOCK TABLE {c.table} IN SHARE MODE")
        await conn.execute("DELETE FROM search_tokens_index WHERE entity_kind=$1", c.name)
        last_id = 0
        while True:
            rows = await conn.fetch(
                f"SELECT * FROM {c.table} WHERE id > $1 ORDER BY id ASC LIMIT $2",
                last_id, batch,
            )
            if not rows:
                break
            recs: list[tuple[str, int, bool, datetime, list[str], bool]] = []
            for r in rows:
                eid = int(r["id"])
                last_id = eid
                plain_text, sealed_text, occ = extract_collection_texts(c, r, sealer)
                combined_sealed = f"{plain_text} {sealed_text}".strip() if (sealed_text or "").strip() else ""
                for is_sealed, text in ((False, plain_text), (True, combined_sealed)):
                    toks, truncated = build_tokens(sealer, c.name, text)
                    if toks or truncated:
                        recs.append((c.name, eid, is_sealed, occ, toks, truncated))
                total += 1
            if recs:
                await conn.executemany(
                    """INSERT INTO search_tokens_index(entity_kind, entity_id, is_sealed, occurred_at, tokens, truncated)
                       VALUES ($1, $2, $3, $4, $5::text[], $6)
                       ON CONFLICT (entity_kind, entity_id, is_sealed) DO UPDATE
                       SET occurred_at = EXCLUDED.occurred_at,
                           tokens = EXCLUDED.tokens,
                           truncated = EXCLUDED.truncated""",
                    recs,
                )
        await conn.execute(
            """INSERT INTO search_index_watermark(entity_kind, max_entity_id, row_count, rebuilt_at)
               VALUES ($1, $2, $3, now())
               ON CONFLICT (entity_kind) DO UPDATE
               SET max_entity_id = GREATEST(search_index_watermark.max_entity_id, EXCLUDED.max_entity_id),
                   row_count = EXCLUDED.row_count,
                   rebuilt_at = now()""",
            c.name, last_id, total,
        )
    return total
