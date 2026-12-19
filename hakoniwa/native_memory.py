"""原生长期记忆层（H1：pgvector 叙事语义检索 + 年度摘要/增量修订周综合，替代 Hindsight）。

设计边界（2026-11-26 经 Fable & Astra 双审、用户拍板方案 A）：
- 只索引叙事类原件（日记带外键级联删除；认知结论、经历、往来、录音剖析结论定期对账清孤儿），
  不索引收据/物流邮件与年轮事实（年轮自有检索引擎，避免双索引）。
- 精确余弦扫描（全量约 600–800 条，<2ms），不建近似索引、不启独立容器。
- 家里显卡 TEI 不可用时显式报错/降级，由调用方平滑退回原文关键词检索。
- 长期洞察采用「历年年度摘要（缓存）+ 近期新材料 + 用户确认/纠正/拒绝画像 + 上一版增量修订」，
  不喂未证实猜测，断绝回声链；加密存储于 native_insights。
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import hashlib
import logging
import re
import time
import weakref
from datetime import date, datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

import asyncpg
import httpx

from . import clock, portrait
from .config import Settings
from .seal import Sealer, open_if_sealed as _open

log = logging.getLogger("hakoniwa.native_memory")

EMBED_DIM = 768
EMBED_MODEL = "jinaai/jina-embeddings-v2-base-zh"
EMBED_BATCH = 16
EMBED_MAX_CHARS = 1800
MIN_SCORE = 0.35
BRIEF_ID = "brief"
BRIEF_MAX_CHARS = 4000
REFRESH_EVERY = timedelta(days=7)

MODEL_SPECS: tuple[tuple[str, str, str], ...] = (
    ("mainline", "人生主线", "我现在人生的主线是什么？我的精力和时间实际花在哪些事情上，和我自己说想要的目标是否一致？"),
    ("patterns", "反复出现的模式", "我做决定和做事时反复出现的模式有哪些？哪些是长处，哪些需要警惕？每条给出证据。"),
    ("shaping", "经历与认知如何影响现在", "哪些过往经历和认知结论在影响我现在的判断和目标？把「经历 → 认知 → 现在的选择」的链条讲清楚，只用有证据的链条。"),
    ("people", "重要的人", "我生活里重要的人有哪些？和他们的关系近况如何，我答应过他们什么、欠他们什么？"),
    ("gaps", "说的和做的", "我说过的原则、偏好和决定，与我实际的行动之间有哪些不一致或张力？"),
    ("desire", "真正想要的", "我真正想要什么？什么事让我有劲，什么事让我提不起劲？只用我自己说过、写过的话当证据，没有证据就说不知道。"),
    (
        "crosslinks",
        "跨项覆写与断链检视",
        "检查近期各项目的决定、约束与悬置待办之间，有没有：① 后写决定在正文里点名推翻、取消或收窄了更早一条仍挂着的有效决定（含跨项目标签）；"
        "② 同一件事的验收口径或归属口径出现前后反转或断链。要求：只列有明确日期和 #编号 原文锚点的真实条目；"
        "后写的、范围更窄的边界放前面，旧文标为历史，绝不把两条冲突决定硬合并成一句更顺的话；"
        "每条必须写明最强反例（能推翻该怀疑的反方解释）和最小只读核验办法；"
        "严禁编造编号、严禁打数值分、严禁把导入日或明显错填的日期当演化时长、严禁自动新建待办或把推测升格为用户既定事实；"
        "没有真发现就直接写「近期未见明确跨项覆写或断链」。",
    ),
    (
        BRIEF_ID,
        "给虹夏的速写",
        "写一份关于我的速写，给每天和我聊天的陪伴者看，让她知道我是个什么样的人。不超过 600 字，不分标题，不列证据，不给建议。"
        "依次写：我真正想要什么；什么让我有劲、什么让我提不起劲；我做事和做决定时反复出现的模式；我现在实际在忙什么、心思在哪；对我重要的人。"
        "每点一两句，尽量用我自己的词。只写记录里有依据的，没有依据的那一点直接不写。",
    ),
)
MODEL_BY_ID: dict[str, tuple[str, str, str]] = {m[0]: m for m in MODEL_SPECS}

class NativeMemoryError(Exception):
    pass


def _sha(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _vec_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{float(x):.6f}" for x in vec) + "]"


def _clip(text: str, n: int) -> str:
    s = " ".join((text or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


_EMBED_CACHE_MAX = 512
_EMBED_CACHE_TTL_SEC = 300.0
# 进程内跨模块共享向量计算缓存（零明文键，按规范化端点+模型+查询位+文本哈希+transport 唯一令牌隔离）
_EMBED_COMPUTE_CACHE: OrderedDict[tuple[str, str, bool, str, int], tuple[float, tuple[float, ...]]] = OrderedDict()
_TRANSPORT_TOKENS: "weakref.WeakKeyDictionary[Any, int]" = weakref.WeakKeyDictionary()
_TRANSPORT_SEQ = 0


def _transport_token(transport: Any) -> int:
    global _TRANSPORT_SEQ
    if transport is None:
        return 0
    try:
        tok = _TRANSPORT_TOKENS.get(transport)
        if tok is None:
            _TRANSPORT_SEQ += 1
            tok = _TRANSPORT_SEQ
            _TRANSPORT_TOKENS[transport] = tok
        return tok
    except TypeError:
        # 不可弱引用的测试替身：跳过进程内缓存（返回唯一负令牌）
        _TRANSPORT_SEQ += 1
        return -_TRANSPORT_SEQ


def normalize_embed_endpoint(embed_url: str) -> str:
    url = (embed_url or "").strip().rstrip("/")
    if url.endswith("/embed"):
        return url[:-6]
    return url


def embed_cache_key(
    embed_url: str,
    model: str,
    text: str,
    *,
    is_query: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[str, str, bool, str, int]:
    norm_url = normalize_embed_endpoint(embed_url)
    eff_model = (model or "").strip() or EMBED_MODEL
    is_openai = norm_url.endswith(("/embeddings", "/v1")) or "/v1/" in norm_url
    # 模型名始终参与缓存键隔离；OpenAI 端点或 Qwen3 非对称模型按 is_query 隔离，纯 TEI 对称端点仅同模型共享
    eff_query = bool(is_query) if (is_openai or "qwen3" in f"{eff_model} {norm_url}".lower()) else False
    return (norm_url, eff_model, eff_query, _sha(text), _transport_token(transport))


def embed_cache_get(key: tuple[str, str, bool, str, int], *, expected_dim: int | None = None) -> list[float] | None:
    if key[4] < 0:
        return None
    entry = _EMBED_COMPUTE_CACHE.get(key)
    if entry is None:
        return None
    ts, vec = entry
    if (time.monotonic() - ts) > _EMBED_CACHE_TTL_SEC:
        _EMBED_COMPUTE_CACHE.pop(key, None)
        return None
    if expected_dim is not None and len(vec) != expected_dim:
        _EMBED_COMPUTE_CACHE.pop(key, None)
        return None
    _EMBED_COMPUTE_CACHE.move_to_end(key)
    return list(vec)


def embed_cache_put(key: tuple[str, str, bool, str, int], vec: list[float]) -> None:
    if key[4] < 0 or not vec:
        return
    _EMBED_COMPUTE_CACHE[key] = (time.monotonic(), tuple(float(x) for x in vec))
    _EMBED_COMPUTE_CACHE.move_to_end(key)
    while len(_EMBED_COMPUTE_CACHE) > _EMBED_CACHE_MAX:
        _EMBED_COMPUTE_CACHE.popitem(last=False)


def clear_embed_cache() -> None:
    _EMBED_COMPUTE_CACHE.clear()


def _parse_pgvector_text(raw: Any) -> list[float] | None:
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)):
        try:
            return [float(x) for x in raw]
        except (TypeError, ValueError):
            return None
    s = str(raw).strip()
    if len(s) < 3 or not (s.startswith("[") and s.endswith("]")):
        return None
    try:
        return [float(p) for p in s[1:-1].split(",") if p.strip()]
    except ValueError:
        return None


async def embed_texts(
    texts: list[str],
    embed_url: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = 12.0,
) -> list[list[float]]:
    """调用同机可达的 TEI /embed 接口（与年轮复用同一家里显卡服务；同文本同配置共享进程内计算缓存与批内去重）。"""
    if not texts:
        return []
    url = (embed_url or "").strip().rstrip("/")
    if not url:
        raise NativeMemoryError("未配置 embed_url，跳过语义向量化")
    clipped = [t[:EMBED_MAX_CHARS] for t in texts]
    keys = [embed_cache_key(url, EMBED_MODEL, t, is_query=False, transport=transport) for t in clipped]
    resolved: dict[tuple[str, str, bool, str, int], list[float]] = {}
    missing_keys: list[tuple[str, str, bool, str, int]] = []
    missing_texts: list[str] = []
    seen_missing: set[tuple[str, str, bool, str, int]] = set()
    for k, txt in zip(keys, clipped, strict=True):
        cached = embed_cache_get(k, expected_dim=EMBED_DIM)
        if cached is not None:
            resolved[k] = cached
        elif k not in seen_missing:
            seen_missing.add(k)
            missing_keys.append(k)
            missing_texts.append(txt)

    if missing_texts:
        endpoint = url if url.endswith("/embed") else f"{url}/embed"
        fetched: list[list[float]] = []
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=3.0), transport=transport) as client:
            for i in range(0, len(missing_texts), EMBED_BATCH):
                chunk = missing_texts[i : i + EMBED_BATCH]
                try:
                    resp = await client.post(endpoint, json={"inputs": chunk})
                    resp.raise_for_status()
                    vecs = resp.json()
                except Exception as exc:  # noqa: BLE001
                    raise NativeMemoryError(f"向量服务不可用：{type(exc).__name__}") from exc
                if not isinstance(vecs, list) or len(vecs) != len(chunk) or any(len(v) != EMBED_DIM for v in vecs):
                    raise NativeMemoryError("向量服务返回维度或数量异常")
                fetched.extend([float(x) for x in v] for v in vecs)
        for k, v in zip(missing_keys, fetched, strict=True):
            embed_cache_put(k, v)
            resolved[k] = v

    return [list(resolved[k]) for k in keys]


async def _collect_narratives(conn: asyncpg.Connection, sealer: Sealer) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """收集 5 类叙事源：日记（独立外键表）+ 认知结论 / 经历 / 往来 / 录音剖析结论。"""
    journals: list[dict[str, Any]] = []
    for r in await conn.fetch("SELECT id, on_date, mood, body, tags FROM journal ORDER BY id"):
        body = _open(sealer, r["body"]).strip()
        if not body or body.startswith("【验收】"):
            continue
        d_str = r["on_date"].isoformat() if r["on_date"] else ""
        head = f"{d_str} 日记" + (f"（心情 {r['mood']}/5）" if r["mood"] else "")
        tags = f" 标签：{r['tags']}" if r["tags"] else ""
        text = f"{head}：{body}{tags}"
        journals.append({"id": int(r["id"]), "on_date": r["on_date"], "text": text, "hash": _sha(text)})

    others: list[dict[str, Any]] = []
    for r in await conn.fetch("SELECT id, domain, on_date, title, body FROM conclusions ORDER BY id"):
        text = f"{r['on_date'] or ''} 认知结论（{r['domain'] or ''}）：{r['title']}。{_open(sealer, r['body'])}".strip()
        if text:
            others.append({"kind": "conclusion", "id": int(r["id"]), "on_date": r["on_date"], "text": text, "hash": _sha(text)})
    for r in await conn.fetch("SELECT id, on_date, title, kind, place, people, detail FROM life_events ORDER BY id"):
        text = f"{r['on_date'] or ''} 经历（{r['kind'] or ''}）：{r['title']} {r['place'] or ''} {r['people'] or ''} {_open(sealer, r['detail'])}".strip()
        if text:
            others.append({"kind": "life_event", "id": int(r["id"]), "on_date": r["on_date"], "text": text, "hash": _sha(text)})
    for r in await conn.fetch(
        "SELECT i.id, i.on_date, i.kind, i.summary, p.name AS person_name "
        "FROM interactions i LEFT JOIN people p ON p.id = i.person_id ORDER BY i.id"
    ):
        who = r["person_name"] or "某人"
        text = f"{r['on_date'] or ''} 与{who}往来（{r['kind'] or ''}）：{_open(sealer, r['summary'])}".strip()
        if text:
            others.append({"kind": "interaction", "id": int(r["id"]), "on_date": r["on_date"], "text": text, "hash": _sha(text)})
    if await conn.fetchval("SELECT to_regclass('public.review_analysis_items') IS NOT NULL"):
        for r in await conn.fetch("SELECT id, on_date, dimension, category, summary_sealed FROM review_analysis_items ORDER BY id"):
            summary = _open(sealer, r["summary_sealed"]).strip()
            if summary:
                text = f"{r['on_date'] or ''} 录音剖析（{r['dimension'] or ''}/{r['category'] or ''}）：{summary}"
                others.append({"kind": "review_item", "id": int(r["id"]), "on_date": r["on_date"], "text": text, "hash": _sha(text)})
    return journals, others


async def sync_embeddings(
    pool: asyncpg.Pool,
    sealer: Sealer,
    settings: Settings,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    limit: int = 300,
) -> dict[str, Any]:
    """按内容哈希增量同步 5 类叙事源的向量；未改动跳过，孤儿行自动清理。"""
    embed_url = (getattr(settings, "embed_url", "") or "").strip()
    if not embed_url:
        return {"ok": True, "skipped": "embed_url_empty", "embedded": 0, "deleted": 0}
    async with pool.acquire() as conn:
        if not await conn.fetchval("SELECT to_regclass('public.journal_embeddings') IS NOT NULL"):
            return {"ok": False, "error": "migration_168_missing"}
        journals, others = await _collect_narratives(conn, sealer)
        existing_j = {
            int(r["journal_id"]): r["content_hash"]
            for r in await conn.fetch("SELECT journal_id, content_hash FROM journal_embeddings WHERE model=$1", EMBED_MODEL)
        }
        existing_o = {
            (r["source_kind"], int(r["source_id"])): r["content_hash"]
            for r in await conn.fetch("SELECT source_kind, source_id, content_hash FROM narrative_embeddings WHERE model=$1", EMBED_MODEL)
        }

    todo_j = [j for j in journals if existing_j.get(j["id"]) != j["hash"]][:limit]
    rem = max(0, limit - len(todo_j))
    todo_o = [o for o in others if existing_o.get((o["kind"], o["id"])) != o["hash"]][:rem]

    live_o_keys = {(o["kind"], o["id"]) for o in others}
    stale_o_keys = [k for k in existing_o if k not in live_o_keys]

    reused_j: list[tuple[dict[str, Any], list[float]]] = []
    if todo_j:
        async with pool.acquire() as conn:
            if await conn.fetchval("SELECT to_regclass('public.journal_rag_embeddings') IS NOT NULL"):
                rag_rows = await conn.fetch(
                    "SELECT journal_id, content_hash, embedding::text AS emb_text "
                    "FROM journal_rag_embeddings WHERE model=$1 AND journal_id = ANY($2::bigint[])",
                    EMBED_MODEL, [j["id"] for j in todo_j],
                )
                rag_by_id = {int(r["journal_id"]): (str(r["content_hash"]), r["emb_text"]) for r in rag_rows}
                still_todo_j: list[dict[str, Any]] = []
                for j in todo_j:
                    hit = rag_by_id.get(j["id"])
                    if hit and hit[0] == j["hash"]:
                        vec = _parse_pgvector_text(hit[1])
                        if vec is not None and len(vec) == EMBED_DIM:
                            reused_j.append((j, vec))
                            continue
                    still_todo_j.append(j)
                todo_j = still_todo_j

    embedded = 0
    if reused_j or todo_j or todo_o:
        vecs: list[list[float]] = []
        if todo_j or todo_o:
            texts = [x["text"] for x in todo_j] + [x["text"] for x in todo_o]
            vecs = await embed_texts(texts, embed_url, transport=transport)
        async with pool.acquire() as conn:
            for item, vec in [*reused_j, *list(zip(todo_j, vecs[: len(todo_j)], strict=True))]:
                await conn.execute(
                    """INSERT INTO journal_embeddings(journal_id, content_hash, model, embedding, updated_at)
                       VALUES ($1, $2, $3, $4::vector, now())
                       ON CONFLICT (journal_id) DO UPDATE
                       SET content_hash = EXCLUDED.content_hash, model = EXCLUDED.model,
                           embedding = EXCLUDED.embedding, updated_at = now()""",
                    item["id"], item["hash"], EMBED_MODEL, _vec_literal(vec),
                )
            for item, vec in zip(todo_o, vecs[len(todo_j) :], strict=True):
                await conn.execute(
                    """INSERT INTO narrative_embeddings(source_kind, source_id, on_date, content_hash, model, embedding, updated_at)
                       VALUES ($1, $2, $3, $4, $5, $6::vector, now())
                       ON CONFLICT (source_kind, source_id) DO UPDATE
                       SET on_date = EXCLUDED.on_date, content_hash = EXCLUDED.content_hash,
                           model = EXCLUDED.model, embedding = EXCLUDED.embedding, updated_at = now()""",
                    item["kind"], item["id"], item["on_date"], item["hash"], EMBED_MODEL, _vec_literal(vec),
                )
        embedded = len(todo_j) + len(todo_o)

    deleted = 0
    if stale_o_keys:
        async with pool.acquire() as conn:
            for kind, sid in stale_o_keys:
                await conn.execute("DELETE FROM narrative_embeddings WHERE source_kind=$1 AND source_id=$2", kind, sid)
                deleted += 1

    return {
        "ok": True,
        "total_journals": len(journals),
        "total_others": len(others),
        "embedded": embedded,
        "reused": len(reused_j),
        "deleted": deleted,
    }


async def recall(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Settings,
    query: str,
    *,
    limit: int = 10,
    journal_only: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """精确余弦语义召回，并实时回原表解密原文（零独立明文副本）。"""
    q = " ".join((query or "").split())
    if not q:
        return {"results": [], "note": "query 为空"}
    lim = max(1, min(int(limit or 10), 25))
    vec = (await embed_texts([q], getattr(settings, "embed_url", ""), transport=transport))[0]
    vlit = _vec_literal(vec)

    scored: list[tuple[float, str, str | None, str]] = []
    j_rows = await conn.fetch(
        """SELECT e.journal_id, j.on_date, j.mood, j.body, (1.0 - (e.embedding <=> $1::vector)) AS score
           FROM journal_embeddings e
           JOIN journal j ON j.id = e.journal_id
           WHERE e.model = $2
           ORDER BY e.embedding <=> $1::vector
           LIMIT $3""",
        vlit, EMBED_MODEL, lim * 2,
    )
    for r in j_rows:
        body = _open(sealer, r["body"]).strip()
        if not body:
            continue
        d_str = r["on_date"].isoformat() if r["on_date"] else None
        scored.append((float(r["score"]), f"journal:{int(r['journal_id'])}", d_str, _clip(body, 360)))

    if not journal_only and await conn.fetchval("SELECT to_regclass('public.narrative_embeddings') IS NOT NULL"):
        n_rows = await conn.fetch(
            """SELECT source_kind, source_id, on_date, (1.0 - (embedding <=> $1::vector)) AS score
               FROM narrative_embeddings
               WHERE model = $2
               ORDER BY embedding <=> $1::vector
               LIMIT $3""",
            vlit, EMBED_MODEL, lim * 2,
        )
        for r in n_rows:
            sk, sid = str(r["source_kind"]), int(r["source_id"])
            txt, d_val = await _hydrate_narrative(conn, sealer, sk, sid)
            if not txt:
                continue
            d_str = d_val.isoformat() if isinstance(d_val, date) else (r["on_date"].isoformat() if r["on_date"] else None)
            prefix = {"conclusion": "conclusion", "life_event": "event", "interaction": "interaction", "review_item": "review"}[sk]
            scored.append((float(r["score"]), f"{prefix}:{sid}", d_str, _clip(txt, 360)))

    scored.sort(key=lambda x: x[0], reverse=True)
    results = [
        {"type": "world", "source": src, "when": when, "text": txt, "score": round(sc, 4)}
        for sc, src, when, txt in scored
        if sc >= MIN_SCORE
    ][:lim]
    return {
        "results": results,
        "note": "原生 pgvector 精确叙事语义召回，所有结果均实时回原表解密核对。",
    }


async def _hydrate_narrative(conn: asyncpg.Connection, sealer: Sealer, kind: str, sid: int) -> tuple[str, Any]:
    if kind == "conclusion":
        r = await conn.fetchrow("SELECT on_date, domain, title, body FROM conclusions WHERE id=$1", sid)
        return (f"认知结论（{r['domain'] or ''}）：{r['title']}。{_open(sealer, r['body'])}", r["on_date"]) if r else ("", None)
    if kind == "life_event":
        r = await conn.fetchrow("SELECT on_date, kind, title, place, detail FROM life_events WHERE id=$1", sid)
        return (f"经历（{r['kind'] or ''}）：{r['title']} {r['place'] or ''} {_open(sealer, r['detail'])}".strip(), r["on_date"]) if r else ("", None)
    if kind == "interaction":
        r = await conn.fetchrow(
            "SELECT i.on_date, i.kind, i.summary, p.name AS pname FROM interactions i LEFT JOIN people p ON p.id=i.person_id WHERE i.id=$1", sid
        )
        return (f"与{r['pname'] or '某人'}往来（{r['kind'] or ''}）：{_open(sealer, r['summary'])}", r["on_date"]) if r else ("", None)
    if kind == "review_item":
        r = await conn.fetchrow("SELECT on_date, dimension, category, summary_sealed FROM review_analysis_items WHERE id=$1", sid)
        return (f"录音剖析（{r['dimension'] or ''}/{r['category'] or ''}）：{_open(sealer, r['summary_sealed'])}", r["on_date"]) if r else ("", None)
    return "", None


# ---------- 三层年度摘要 + 增量修订周综合（替代 Hindsight 7 份常驻洞察） ----------

AskFn = Callable[[str, str, str], Awaitable[str]]  # (purpose, system_prompt, user_prompt) -> text


async def ensure_year_summaries(
    pool: asyncpg.Pool,
    sealer: Sealer,
    ask: AskFn,
    *,
    today_d: date,
    force: bool = False,
) -> dict[str, Any]:
    """按年份缓存日记纵览摘要：过去年份只算一次并永久缓存（指纹不变跳过），当年至多 7 天刷新一次。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT id, on_date, mood, body, updated_at FROM journal WHERE on_date IS NOT NULL ORDER BY on_date ASC, id ASC")
        cached = {
            r["id"]: dict(r)
            for r in await conn.fetch("SELECT id, source_fingerprint, refreshed_at FROM native_insights WHERE kind='year_summary'")
        }
    by_year: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        body = _open(sealer, r["body"]).strip()
        if not body or body.startswith("【验收】"):
            continue
        y = int(r["on_date"].year)
        by_year.setdefault(y, []).append({"id": int(r["id"]), "d": r["on_date"].isoformat(), "mood": r["mood"], "body": body, "upd": str(r["updated_at"])})

    now_utc = datetime.now(timezone.utc)
    todo: list[tuple[int, str, str, list[dict[str, Any]]]] = []
    for y, items in sorted(by_year.items()):
        yid = f"year:{y}"
        fp = _sha("|".join(f"{x['id']}:{x['upd']}" for x in items))
        old = cached.get(yid)
        if not force and old and old["source_fingerprint"] == fp:
            continue
        if not force and y == today_d.year and old and old["refreshed_at"] and (now_utc - old["refreshed_at"]) < REFRESH_EVERY:
            continue
        todo.append((y, yid, fp, items))

    sem = asyncio.Semaphore(4)
    updated_years: list[int] = []

    async def _run_year(y: int, yid: str, fp: str, items: list[dict[str, Any]]) -> None:
        lines = [f"[{x['d']}] {_clip(x['body'], 280)}" for x in items]
        prompt = (
            f"下面是 {y} 年的 {len(items)} 篇日记摘录。请直接整理一份 350–500 字的年度脉络："
            f"主线事件、反复出现的情绪或卡点、重要的人与关键转向。重要事实顺手带日期，只写原文有的，不编造也不给建议。\n\n"
            + "\n".join(lines)[:28000]
        )
        async with sem:
            summary = (await ask("native_memory.year_summary", "你是忠实的个人档案整理者，只提炼日记里有依据的事实与变化，简洁直接。", prompt)).strip()
        if summary:
            async with pool.acquire() as conn:
                await conn.execute(
                    """INSERT INTO native_insights(id, kind, name, question, content_sealed, source_fingerprint, refreshed_at)
                       VALUES ($1, 'year_summary', $2, '', $3, $4, now())
                       ON CONFLICT (id) DO UPDATE
                       SET content_sealed=EXCLUDED.content_sealed, source_fingerprint=EXCLUDED.source_fingerprint, refreshed_at=now()""",
                    yid, f"{y} 年度日记脉络", sealer.seal(summary[:4000]), fp,
                )
            updated_years.append(y)

    if todo:
        await asyncio.gather(*(_run_year(y, yid, fp, items) for y, yid, fp, items in todo))
    updated_years.sort()
    return {"ok": True, "years": sorted(by_year), "updated": updated_years}


from .nenrin import (
    FACT_REF_RE as _FACT_REF_RE,
    LEGACY_OVERRIDE_CUE_RE as _OVERRIDE_CUE_RE,
    extract_explicit_crossrefs,
)


# 纠正和拒记是终态，取确切的来源集合，不靠最大 id/时间猜（迟到的可能正是旧条目）。
# 没有句级引用的综合，只能整份失效；画像本身、年度摘要和其它原件不改。
# 被二次否决的纠正也标上来源，只有命中过这种链的旧综合才需额外失效。
_VETO_MEMBER = "concat_ws('>', id, corrects_id)"
_VETO_SQL = f"""(SELECT COALESCE(encode(sha256(convert_to(string_agg({_VETO_MEMBER}, ',' ORDER BY id), 'UTF8')), 'hex'), '')
                FROM portrait_items WHERE status IN ('corrected','dropped'))"""
_CURRENT_SQL = f"split_part(source_fingerprint, ':', 2) = {_VETO_SQL}"


async def _build_synthesis_pack(
    conn: asyncpg.Connection,
    sealer: Sealer,
    nenrin: Any,
    today_d: date,
    *,
    include_crosslinks: bool = False,
) -> tuple[str, str]:
    """组装三层抗遗忘综合输入（年度摘要 + 近 60 天日记/认知/经历 + 确认与纠正/拒绝画像 + 年轮决定，不喂未证实猜测）。"""
    parts: list[str] = []
    fp_bits: list[str] = []

    ys = await conn.fetch("SELECT id, name, content_sealed, source_fingerprint FROM native_insights WHERE kind='year_summary' ORDER BY id")
    if ys:
        parts.append("## 历年日记纵览\n" + "\n".join(f"### {r['name']}\n{_open(sealer, r['content_sealed'])}" for r in ys))
        fp_bits.extend(f"{r['id']}:{r['source_fingerprint'][:12]}" for r in ys)

    recent_j = await conn.fetch(
        "SELECT id, on_date, body, updated_at FROM journal WHERE on_date >= $1 ORDER BY on_date DESC LIMIT 25",
        today_d - timedelta(days=60),
    )
    if recent_j:
        j_lines = [f"- [{r['on_date']}] {_clip(_open(sealer, r['body']), 320)}" for r in recent_j if _open(sealer, r["body"]).strip()]
        if j_lines:
            parts.append("## 近 60 天日记\n" + "\n".join(j_lines))
            fp_bits.append(f"j:{recent_j[0]['id']}:{recent_j[0]['updated_at']}")

    concs = await conn.fetch("SELECT id, on_date, domain, title, body FROM conclusions ORDER BY on_date DESC NULLS LAST, id DESC LIMIT 25")
    if concs:
        parts.append("## 近期认知结论\n" + "\n".join(f"- [{r['on_date'] or ''}] {r['title']}：{_clip(_open(sealer, r['body']), 160)}" for r in concs))
        fp_bits.append(f"c:{concs[0]['id']}")

    p_rows = await conn.fetch(
        f"SELECT id, facet, text, prior_text, status, {portrait.CURRENT_CORRECTION_SQL}, updated_at, "
        f"{_VETO_MEMBER} AS veto_member FROM portrait_with_source p "
        "WHERE status IN ('confirmed', 'corrected', 'dropped') ORDER BY (status='confirmed'), decided_at DESC NULLS LAST, id"
    )
    vetoes = sorted((r["id"], r["veto_member"]) for r in p_rows if r["status"] in ("corrected", "dropped"))
    if p_rows:
        p_lines = []
        for r in p_rows:
            lbl = portrait.FACETS.get(r["facet"], (r["facet"],))[0]
            txt = portrait.reading(r, sealer) if r["status"] == "confirmed" else _open(sealer, r["text"])
            if r["status"] == "confirmed":
                p_lines.append(f"- [已确认·{lbl}] {txt}")
            elif r["status"] == "corrected":
                replacement = f"，本人说法：{_open(sealer, r['correction'])}" if r["correction"] else ""
                p_lines.append(f"- [用户已纠正·{lbl}] 否定了「{txt}」{replacement}")
            else:
                p_lines.append(f"- [用户拒记·{lbl}] 不得再主张「{txt}」")
        # 画像否决优先于年度摘要，不能让旧日记把后来的纠正挤出输入预算。
        parts.insert(0, "## 用户明确表态过的理解（权威边界：纠正/拒记条目绝不可违背）\n" + "\n".join(p_lines))
        fp_bits.append(f"p:{len(p_rows)}:{max(str(r['updated_at']) for r in p_rows)}")

    if nenrin is not None and hasattr(nenrin, "facts"):
        try:
            n_facts = await nenrin.facts(categories=["decision", "constraint"], limit=100 if include_crosslinks else 60)
            all_seen: list[dict[str, Any]] = list(n_facts or [])
            if n_facts:
                n_lines = [
                    f"- #{f.get('id', '')} [{f.get('evidence_date', '')}] ({f.get('project', '')}|{f.get('category', '')}) {_clip(str(f.get('text') or ''), 420)}"
                    for f in n_facts[: (55 if include_crosslinks else 40)]
                ]
                parts.append("## 年轮近期核心决定与约束（后写、更窄边界优先，勿强行合并冲突项）\n" + "\n".join(n_lines))
                fp_bits.append(f"n:{n_facts[0].get('id')}")
            if include_crosslinks:
                next_facts = await nenrin.facts(categories=["next"], limit=40)
                if next_facts:
                    all_seen.extend(next_facts)
                    nx_lines = [
                        f"- #{f.get('id', '')} [{f.get('evidence_date', '')}] ({f.get('project', '')}|next) {_clip(str(f.get('text') or ''), 320)}"
                        for f in next_facts[:25]
                    ]
                    parts.append("## 跨项目活跃待办 next（只读对照，严禁自动结案或新建待办）\n" + "\n".join(nx_lines))
                    fp_bits.append(f"nx:{len(next_facts)}:{next_facts[0].get('id')}")
                xrefs = extract_explicit_crossrefs(all_seen)
                if xrefs:
                    parts.append("## 显式点名互引线索（后写置前，旧文作历史对照）\n" + "\n".join(xrefs))
                    fp_bits.append(f"xr:{len(xrefs)}")
        except Exception:  # noqa: BLE001
            pass

    fp = _sha("|".join(fp_bits))
    if vetoes:
        fp += ":" + _sha(",".join(member for _, member in vetoes))
    return "\n\n".join(parts)[:32000], fp


async def synthesize(
    pool: asyncpg.Pool,
    sealer: Sealer,
    nenrin: Any,
    ask: AskFn,
    model_id: str,
    *,
    today_d: date,
    force: bool = False,
) -> dict[str, Any]:
    """生成或按周增量修订单份洞察/速写，存入 native_insights（加密）。"""
    if model_id not in MODEL_BY_ID:
        raise NativeMemoryError(f"未知洞察编号：{model_id}")
    mid, name, question = MODEL_BY_ID[model_id]
    now_utc = datetime.now(timezone.utc)
    async with pool.acquire() as conn:
        old = await conn.fetchrow("SELECT content_sealed, source_fingerprint, refreshed_at FROM native_insights WHERE id=$1", mid)
        if old and not force and now_utc - old["refreshed_at"] < REFRESH_EVERY:
            return {"ok": True, "id": mid, "skipped": "fresh_or_unchanged", "refreshed_at": old["refreshed_at"].isoformat()}
        pack_text, fp = await _build_synthesis_pack(conn, sealer, nenrin, today_d, include_crosslinks=(mid == "crosslinks"))

    if old and not force and old["source_fingerprint"] == fp:
        return {"ok": True, "id": mid, "skipped": "fresh_or_unchanged", "refreshed_at": old["refreshed_at"].isoformat()}

    veto = fp.partition(":")[2]
    prev_txt = _open(sealer, old["content_sealed"]) if old and old["source_fingerprint"].partition(":")[2] == veto else ""
    prev_block = f"\n\n## 上一版正文（请在此基础上吸收新证据做增量修订，不要丢掉跨年反例与已纠正结论）\n{prev_txt}" if prev_txt else ""
    sys_p = "你是严谨忠实的个人长期理解综合器。严格依据提供的历年日记摘要、近期原件、用户表态和年轮决定作答；凡标注「用户已纠正/拒记」的绝不沿用旧判；没有依据的点直接留空不编造；论断附具体日期。"
    usr_p = f"问题：{question}\n\n{pack_text}{prev_block}"
    content = (await ask("native_memory.synthesize", sys_p, usr_p)).strip()
    if not content:
        raise NativeMemoryError(f"生成 {mid} 返回空内容")

    kind = "brief" if mid == BRIEF_ID else "model"
    async with pool.acquire() as conn:
        saved = await conn.fetchval(
            f"""INSERT INTO native_insights(id, kind, name, question, content_sealed, source_fingerprint, refreshed_at)
               SELECT $1, $2, $3, $4, $5, $6, now() WHERE {_VETO_SQL} = $7
               ON CONFLICT (id) DO UPDATE
               SET name=EXCLUDED.name, question=EXCLUDED.question, content_sealed=EXCLUDED.content_sealed,
                   source_fingerprint=EXCLUDED.source_fingerprint, refreshed_at=now()
               WHERE native_insights.refreshed_at = $8 RETURNING id""",
            mid, kind, name, question, sealer.seal(content[:16000]), fp, veto, old["refreshed_at"] if old else None,
        )
        if not saved:
            return {"ok": True, "id": mid, "skipped": "sources_changed"}
    return {"ok": True, "id": mid, "chars": len(content), "refreshed_at": now_utc.isoformat()}


async def read_brief(pool: asyncpg.Pool, sealer: Sealer) -> str:
    """读已综合的密封速写。每次使用当前库和密钥，跨进程替换或撤回立即可见。"""
    async with pool.acquire() as conn:
        if not await conn.fetchval("SELECT to_regclass('public.native_insights') IS NOT NULL"):
            return ""
        row = await conn.fetchrow(f"SELECT content_sealed FROM native_insights WHERE id=$1 AND {_CURRENT_SQL}", BRIEF_ID)
    text = _open(sealer, row["content_sealed"]).strip() if row else ""
    text = text[:BRIEF_MAX_CHARS] + ("…" if len(text) > BRIEF_MAX_CHARS else "")
    return text


async def read_models(
    pool: asyncpg.Pool,
    sealer: Sealer,
    model_id: str | None = None,
    *,
    nenrin: Any = None,
    ask: AskFn | None = None,
    today_d: date | None = None,
) -> dict[str, Any]:
    """读取全部洞察目录或单份洞察全文（6 题支持按需首次生成并缓存）。"""
    async with pool.acquire() as conn:
        if not await conn.fetchval("SELECT to_regclass('public.native_insights') IS NOT NULL"):
            return {"models": [], "note": "原生洞察表尚未初始化"}
        rows = {
            r["id"]: dict(r)
            for r in await conn.fetch(f"""SELECT id, content_sealed, refreshed_at FROM native_insights
                                          WHERE kind IN ('brief','model') AND {_CURRENT_SQL}""")
        }
    if model_id:
        if model_id not in MODEL_BY_ID:
            raise NativeMemoryError(f"没有这份洞察：{model_id}")
        mid, name, question = MODEL_BY_ID[model_id]
        r = rows.get(mid)
        if r is None and ask is not None:
            # 过期综合不可作答，但仍遵守原来的每周上限；只读/目录请求不触发生成。
            await synthesize(pool, sealer, nenrin, ask, mid, today_d=today_d or clock.today())
            return await read_models(pool, sealer, mid)
        content = _open(sealer, r["content_sealed"]) if r else ""
        refreshed = r["refreshed_at"].isoformat() if (r and r.get("refreshed_at")) else None
        return {
            "id": mid,
            "name": name,
            "question": question,
            "content": content,
            "refreshed_at": refreshed,
            "updated_at": refreshed,
            "ready": r is not None,
            "stale": r is None,
        }
    items = []
    for mid, name, question in MODEL_SPECS:
        r = rows.get(mid)
        refreshed = r["refreshed_at"].isoformat() if (r and r.get("refreshed_at")) else None
        items.append({
            "id": mid,
            "name": name,
            "question": question,
            "refreshed_at": refreshed,
            "updated_at": refreshed,
            "ready": r is not None,
            "stale": r is None,
        })
    return {
        "models": items,
        "note": "给 id 才返回全文（按需生成并缓存，每周至多刷新一次）。内容由原生长期记忆基于日记、画像与年轮综合产出。",
    }
