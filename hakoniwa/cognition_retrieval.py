"""跨语言与语义记忆检索（L0–L3 逻辑分级策略，同一代码库内分层，零新增常驻服务）。

分层职责（遵循年轮极简约束与 docs/backend-standard.md 规范 11）：
- 统一出口门禁：所有层级实时回原表核验 status='confirmed'、有效期、共享位与 content_hash，已撤回事实零泄漏；
- L0（<5ms 内存级）：即时上下文与去过拟合词法画像（HMM=False 防单字代词粘连、相邻单字实词合并、quotes 联合索引）；
- L1（按门控触发）：多语言向量回忆 + 词法/向量 RRF 混合融合 + 轻量 Reranker 精排。连接被拒绝约十毫秒退回本地词法；端点挂起按在线短超时（默认 1.5 秒）熔断退回，并进入 10 秒冷却。离线批量回填要显式允许才放宽到 15 秒；
- L2（按需工具层）：主模型经 hakoniwa_nijika_recall 深入检索已确认画像与跨语日记原件；
- L3（后台长期层）：面向夜间思考/潜意识/长期综合的来源对账与有效理解聚合（对接多代压缩局部失效）。
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
import asyncio
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import time
from typing import Any
import unicodedata
from urllib.parse import urlsplit

import asyncpg
import httpx

from . import chat_main, clock, native_memory, portrait
from .config import Settings
from .seal import Sealer, normalize_search_terms

log = logging.getLogger("hakoniwa.cognition_retrieval")
_RUNTIME_SETTINGS: Settings | None = None
_ENDPOINT_COOLDOWN_UNTIL: dict[str, float] = {}


def set_runtime_settings(settings: Settings | None) -> None:
    global _RUNTIME_SETTINGS
    _RUNTIME_SETTINGS = settings


def get_runtime_settings() -> Settings | None:
    return _RUNTIME_SETTINGS


def retrieval_v2_enabled(settings: Any = None) -> bool:
    """C2 分级检索开关。未设置时开启；0/off 时调用方改走 lexical_legacy。"""
    raw = os.environ.get("HAKONIWA_COGNITION_RETRIEVAL_V2")
    if raw is None and settings is not None:
        raw = getattr(settings, "cognition_retrieval_v2", None)
    if raw is None:
        return True
    return str(raw).strip().lower() not in {"0", "false", "off", "no"}


def _effective_settings(settings: Settings | None) -> Settings:
    if settings is not None:
        return settings
    if _RUNTIME_SETTINGS is not None:
        return _RUNTIME_SETTINGS
    return Settings()


def shared_model_key(model: str) -> str:
    return f"{model}::shared"


def _endpoint_key(url: str) -> str:
    p = urlsplit((url or "").strip())
    return f"{p.scheme}://{p.netloc}" if p.netloc else (url or "").strip()


def reset_rag_cooldowns() -> None:
    _ENDPOINT_COOLDOWN_UNTIL.clear()


def is_endpoint_in_cooldown(url: str) -> bool:
    key = _endpoint_key(url)
    until = _ENDPOINT_COOLDOWN_UNTIL.get(key, 0.0)
    if until <= 0.0:
        return False
    if time.monotonic() >= until:
        _ENDPOINT_COOLDOWN_UNTIL.pop(key, None)
        return False
    return True


def _mark_endpoint_failed(url: str, cooldown_seconds: float) -> None:
    if cooldown_seconds > 0.0 and url:
        _ENDPOINT_COOLDOWN_UNTIL[_endpoint_key(url)] = time.monotonic() + cooldown_seconds


def _clear_endpoint_cooldown(url: str) -> None:
    if url:
        _ENDPOINT_COOLDOWN_UNTIL.pop(_endpoint_key(url), None)


PORTRAIT_BUDGET_ITEMS = 2
PORTRAIT_BUDGET_CHARS = 240
RRF_K = 60
SEMANTIC_CANDIDATE_CAP = 8
RERANK_CANDIDATE_CAP = 6
EMBED_BATCH_SIZE = 32
DEFAULT_RAG_MODEL = "Qwen/Qwen3-Embedding-0.6B"
DEFAULT_COSINE_FLOOR = 0.46
HYBRID_COSINE_CANDIDATE_FLOOR = 0.33
DEFAULT_RERANK_FLOOR = 0.25

QUERY_EMBED_INSTRUCT = (
    "Instruct: Given a user message, retrieve relevant personal preferences, "
    "past decisions, or diary records that help answer or contextualize it\nQuery: "
)
RERANK_INSTRUCT = (
    "Given a user message in Chinese, Japanese, or English, judge whether the personal "
    "memory record or preference is directly relevant to answering or grounding the message."
)
PORTRAIT_COMPLETE_NOTE = (
    "（已按本轮问题完成个人确认画像全文匹配；除非需另查跨年日记、录音、邮件或文件原件，无需重复检索画像。）"
)

_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_ENG_TOKEN_RE = re.compile(r"[a-zA-Z]{2,}")
_PURE_CALC_RE = re.compile(
    r"(?:"
    r"(?:\d+(?:\.\d+)?|[\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u4e03\u516b\u4e5d\u5341\u767e\u5343\u4e07\u4e24\u96f6]+)\s*"
    r"(?:乘以?|除以?|加上?|减去?|次方|的平方|的立方|[+\-*/×÷^])\s*"
    r"(?:\d+(?:\.\d+)?|[\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u4e03\u516b\u4e5d\u5341\u767e\u5343\u4e07\u4e24\u96f6]+)"
    r".*(?:等于|是多少|得多少|口算|算一下|=\s*[?？]?$)"
    r"|(?:换算|等于多少|是多少|几倍|百分之多少).*(?:华氏|摄氏|米|公里|千米|厘米|毫米|克|千克|公斤|斤|英里|磅|盎司)"
    r"|(?:华氏|摄氏|米|公里|千米|厘米|毫米|克|千克|公斤|斤|英里|磅|盎司).*(?:换算|等于多少)"
    r")"
)
_PERSONAL_MEMORY_REF_RE = re.compile(
    r"(我的|按我|我定|我平时|我习惯|咱们|之前|上次|老规矩|老办法|照旧|いつも|前に|\bmy\b|\bour\b)",
    re.I,
)
_TRIVIAL_ACK_RE = re.compile(r"^(早|早安|晚安|好的|好呀|收到|谢谢|哈哈+|嗯+|哦+|ok|okay|thanks|thank you|はい|うん|ありがとう)[！!。.~～]*$", re.I)

_ZH_STOP_WORDS = frozenset({
    "我们", "你们", "他们", "咱们", "自己", "什么", "怎么", "怎样", "哪里", "哪个", "哪些",
    "这个", "那个", "这些", "那些", "这样", "那样", "这里", "那里", "多少", "是不是",
    "可以", "能不能", "要不要", "没有", "一下", "一点", "一些", "现在", "最近", "之前", "上次", "刚才",
    "还是", "到底", "那件", "这件事", "怎样了", "情况",
})

_ENG_STOP_WORDS = frozenset({
    "a", "an", "the", "is", "am", "are", "was", "were", "be", "been", "being",
    "do", "does", "did", "have", "has", "had", "i", "me", "my", "mine", "we",
    "us", "our", "you", "your", "he", "him", "his", "she", "her", "it", "its",
    "they", "them", "their", "this", "that", "these", "those", "what", "which",
    "who", "whom", "whose", "when", "where", "why", "how", "to", "of", "in",
    "on", "at", "for", "with", "from", "by", "about", "as", "into", "through",
    "after", "over", "between", "out", "against", "during", "without", "before",
    "under", "around", "among", "and", "but", "or", "nor", "so", "if", "than",
    "too", "very", "can", "could", "will", "would", "shall", "should", "may",
    "might", "must", "not", "no", "just",
})

_SINGLE_CHAR_FUNC = frozenset(
    "我你他她它咱您谁哪那这啥什怎几吗呢吧啊呀哦嗯哈嘿唉唔"
    "的了是在有和就都而及与着或把被让给向从到对为以于按跟比连"
    "去来用要能会想看说做打弄点个次下里外上下左右前后来回不没别先再又也还只很太真最更每各某"
)


@dataclass
class RetrievalMetrics:
    strategy: str = "tiered"
    gate_action: str = ""
    triggered_l1: bool = False
    l0_candidates: int = 0
    l1_candidates: int = 0
    reranked_candidates: int = 0
    selected_count: int = 0
    truncated: bool = False
    embed_ms: float = 0.0
    rerank_ms: float = 0.0
    total_ms: float = 0.0
    embed_tokens: int = 0
    rerank_tokens: int = 0
    degraded: str = ""
    top_scores: list[dict[str, Any]] = field(default_factory=list)


def portrait_versioned_ref(row: Any) -> str:
    raw_text = str(row["text"] or "")
    digest = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()[:24]
    return f"portrait:{int(row['id'])}:{digest}"


def parse_portrait_ref(ref: str) -> tuple[int, str | None] | None:
    s = (ref or "").strip()
    if not s.startswith("portrait:"):
        return None
    parts = s.split(":")
    if len(parts) < 2 or not parts[1].isdigit():
        return None
    pid = int(parts[1])
    ver = parts[2].strip() if len(parts) >= 3 and parts[2].strip() else None
    return pid, ver


def is_live_portrait_row(row: Any, today_d: date | None = None, *, require_shared: bool = False) -> bool:
    """L0–L3 统一硬过滤真源：仅已确认、未超期、合乎共享槽位的条目可通过。"""
    if row is None or row["status"] != "confirmed":
        return False
    facet = row["facet"]
    if facet not in portrait.SHARE_SLOTS:
        return False
    if require_shared and not bool(row.get("share")):
        return False
    if portrait._is_expired_row(row, today_d or clock.today()):
        return False
    return True


async def partition_portrait_refs(
    conn: asyncpg.Connection,
    refs: list[str] | set[str],
    *,
    today: date | None = None,
    require_shared: bool = False,
) -> dict[str, Any]:
    """实时回原表核对一组历史引用，供 L3 与 C1 双压缩局部剥离共用（零撤回泄漏）。"""
    today_d = today or clock.today()
    parsed: list[tuple[str, int, str | None]] = []
    seen: set[str] = set()
    for r in refs or []:
        rs = str(r or "").strip()
        if not rs or rs in seen:
            continue
        seen.add(rs)
        p = parse_portrait_ref(rs)
        if p is not None:
            parsed.append((rs, p[0], p[1]))
    if not parsed:
        return {"valid": [], "withdrawn": [], "superseded": {}}

    ids = list({pid for _, pid, _ in parsed})
    rows = await conn.fetch(
        """SELECT p.id, p.facet, p.text, p.status, p.share, p.seen_at,
                  c.id AS replacement_id, c.status AS replacement_status,
                  c.facet AS replacement_facet, c.share AS replacement_share,
                  c.seen_at AS replacement_seen_at, c.text AS replacement_text
           FROM portrait_items p
           LEFT JOIN LATERAL (
               SELECT id, status, facet, share, seen_at, text
               FROM portrait_items
               WHERE corrects_id = p.id
               ORDER BY id DESC LIMIT 1
           ) c ON TRUE
           WHERE p.id = ANY($1::bigint[])""",
        ids,
    )
    by_id = {int(r["id"]): r for r in rows}
    valid: list[str] = []
    withdrawn: list[str] = []
    superseded: dict[str, str] = {}
    for orig_ref, pid, ver in parsed:
        row = by_id.get(pid)
        if row is None or not is_live_portrait_row(row, today_d, require_shared=require_shared):
            withdrawn.append(orig_ref)
            if row is not None and row["replacement_id"] is not None:
                rep_row = {
                    "id": row["replacement_id"],
                    "facet": row["replacement_facet"],
                    "status": row["replacement_status"],
                    "share": row["replacement_share"],
                    "seen_at": row["replacement_seen_at"],
                    "text": row["replacement_text"],
                }
                if is_live_portrait_row(rep_row, today_d, require_shared=require_shared):
                    superseded[orig_ref] = portrait_versioned_ref(rep_row) if ver else f"portrait:{int(row['replacement_id'])}"
            continue
        if ver is not None and portrait_versioned_ref(row).split(":")[2] != ver:
            withdrawn.append(orig_ref)
            continue
        valid.append(orig_ref)
    return {"valid": valid, "withdrawn": withdrawn, "superseded": superseded}


@lru_cache(maxsize=1)
def _lexicon():
    from jieba.analyse import default_tfidf

    lex = default_tfidf
    lex.postokenizer.tokenizer.initialize()
    return lex


def _is_cjk_char(ch: str) -> bool:
    return "\u4e00" <= ch <= "\u9fff"


def legacy_portrait_query_terms(text: str) -> frozenset[str]:
    """ffe434ec 旧基线词法提取（保留供严格配对对照）。"""
    lex = _lexicon()
    norm = unicodedata.normalize("NFKC", (text or "")[:512]).casefold()
    raw = frozenset(
        part.word
        for part in lex.postokenizer.cut(norm)
        if len(part.word) >= 2
        and (part.flag.startswith(("n", "v", "a")) or part.flag in {"eng", "x"})
        and part.word not in lex.stop_words
        and lex.idf_freq.get(part.word, lex.median_idf) >= math.log(1000)
    )
    return raw - chat_main._SIDEBAR_STOP_TOKENS - {
        "我", "你", "他", "她", "吗", "呢", "啊", "呀", "吧", "了", "的", "是", "在",
        "有", "没有", "什么", "怎么", "怎样", "这个", "那个", "一下", "现在", "最近",
        "到底", "是不是", "还是", "可以", "先", "别", "请", "一步", "哪一", "卡在",
        "那件", "这件事", "怎样了", "情况",
    }


def portrait_query_terms(text: str) -> frozenset[str]:
    """L0 词法提取：关闭 HMM 消除单字代词粘连未登录词，按标准实词词性与 IDF 提取并重组相邻单字实词。"""
    lex = _lexicon()
    norm = unicodedata.normalize("NFKC", (text or "")[:512]).casefold()
    cuts = list(lex.postokenizer.cut(norm, HMM=False))
    words: set[str] = set()
    idf_floor = math.log(1000)
    non_content_pos = ("q", "m", "r", "p", "c", "u", "y", "d", "f")

    for part in cuts:
        w, flag = part.word, part.flag
        if len(w) < 2 or w in lex.stop_words or w in _ZH_STOP_WORDS or w in chat_main._SIDEBAR_STOP_TOKENS:
            continue
        if flag == "eng" or w.isascii():
            w_clean = w.strip("._+-")
            if len(w_clean) >= 3 and w_clean not in _ENG_STOP_WORDS and not w_clean.isdigit():
                words.add(w_clean)
            continue
        if flag.startswith(("n", "v", "a", "l", "s")) and not _KANA_RE.search(w):
            if lex.idf_freq.get(w, lex.median_idf) >= idf_floor:
                words.add(w)

    for i in range(len(cuts) - 1):
        w1, f1 = cuts[i].word, cuts[i].flag
        w2, f2 = cuts[i + 1].word, cuts[i + 1].flag
        if (
            len(w1) == 1
            and len(w2) == 1
            and _is_cjk_char(w1)
            and _is_cjk_char(w2)
            and w1 not in _SINGLE_CHAR_FUNC
            and w2 not in _SINGLE_CHAR_FUNC
            and not f1.startswith(non_content_pos)
            and not f2.startswith(non_content_pos)
        ):
            bg = w1 + w2
            if bg not in _ZH_STOP_WORDS and bg not in chat_main._SIDEBAR_STOP_TOKENS and lex.idf_freq.get(bg, lex.median_idf) >= idf_floor:
                words.add(bg)

    return frozenset(words)


def _cached_sealed_terms(sealer: Sealer, sealed: str, *, mode: str = "plain") -> frozenset[str]:
    if not sealed:
        return frozenset()
    cache = getattr(sealer, "_portrait_term_cache", None)
    if cache is None:
        cache = sealer._portrait_term_cache = OrderedDict()
    key = (sealed, mode)
    if key in cache:
        cache.move_to_end(key)
        return cache[key]
    plain = sealer.open(sealed)
    if mode == "quotes":
        try:
            arr = json.loads(plain or "[]")
            q_txt = " ".join(str(x.get("quote") or "") for x in arr if isinstance(x, dict))
        except (ValueError, TypeError):
            q_txt = ""
        terms = frozenset(normalize_search_terms(q_txt))
    else:
        terms = frozenset(normalize_search_terms(plain))
    cache[key] = terms
    if len(cache) > 16384:
        cache.popitem(last=False)
    return terms


def rank_portrait_lexical(
    rows: Any,
    sealer: Sealer,
    tokens: frozenset[str],
    *,
    include_quotes: bool = True,
    require_shared: bool = False,
    today: date | None = None,
) -> list[tuple[float, set[str], Any]]:
    """纯内存密文键控词片打分（按命中高信息词数与 IDF 加权排序，仅在出栈时解密最终命中项）。"""
    if not tokens:
        return []
    today_d = today or clock.today()
    lex = _lexicon()
    query_parts = {w: frozenset(normalize_search_terms(w)) for w in tokens}
    max_q_idf = max((lex.idf_freq.get(t, lex.median_idf) for t in tokens), default=0.0)
    ranked: list[tuple[float, set[str], Any]] = []
    for row in rows:
        if not is_live_portrait_row(row, today_d, require_shared=require_shared):
            continue
        terms = _cached_sealed_terms(sealer, row["text"])
        if not require_shared:
            terms = terms | _cached_sealed_terms(sealer, row.get("prior_text") or "")
            if include_quotes and row.get("quotes"):
                terms = terms | _cached_sealed_terms(sealer, row["quotes"], mode="quotes")
        overlap = {w for w, parts in query_parts.items() if parts and parts <= terms}
        if not overlap:
            continue
        if len(overlap) == 1 and len(tokens) >= 3:
            sole = next(iter(overlap))
            sole_idf = lex.idf_freq.get(sole, lex.median_idf)
            if sole.isascii() or (len(sole) < 3 and sole_idf < max(9.6, max_q_idf - 1.0)):
                continue
        score = sum(max(1.0, lex.idf_freq.get(w, lex.median_idf) / 6.0) for w in overlap)
        ranked.append((score, overlap, row))
    ranked.sort(key=lambda item: (item[0], len(item[1])), reverse=True)
    return ranked


def select_portrait_rows(
    rows: Any,
    sealer: Sealer,
    tokens: frozenset[str],
    *,
    require_shared: bool = False,
    limit: int = PORTRAIT_BUDGET_ITEMS,
    max_chars: int = PORTRAIT_BUDGET_CHARS,
) -> list[tuple[Any, str]]:
    """兼容 context_builder.select_portrait_rows / persona_cards._shared_facts 签名。"""
    ranked = rank_portrait_lexical(rows, sealer, tokens, include_quotes=True, require_shared=require_shared)
    selected: list[tuple[Any, str]] = []
    for _, _, row in ranked:
        excerpt = sealer.open(row["text"]) if require_shared else portrait.reading(row, sealer, max_chars=max_chars)
        if len(excerpt) <= max_chars:
            selected.append((row, excerpt))
            if len(selected) >= limit:
                break
    return selected


def has_cross_lingual_signal(text: str) -> bool:
    s = (text or "").strip()
    if not s:
        return False
    if _KANA_RE.search(s):
        return True
    eng_words = [m.group(0).lower() for m in _ENG_TOKEN_RE.finditer(s)]
    content_eng = [w for w in eng_words if w not in _ENG_STOP_WORDS]
    return len(eng_words) >= 4 or len(content_eng) >= 2


def gate_decision(
    user_text: str,
    l0_ranked: list[tuple[float, set[str], Any]],
    *,
    context: dict[str, Any] | None = None,
    has_semantic_backend: bool = True,
) -> tuple[bool, str]:
    """方案 ⑦：零模型开销的轻量检索门控，决定是否需要升级到 L1 跨语言语义/混合检索。"""
    ctx = context or {}
    if any(ctx.get(k) for k in ("scope", "chat_scope", "sensitive", "no_observe")):
        return False, "blocked_restricted_scope"
    s = " ".join((user_text or "").split())
    if not s or len(s) <= 2 or _TRIVIAL_ACK_RE.match(s):
        return False, "skip_trivial_ack"
    if _PURE_CALC_RE.search(s) and not _PERSONAL_MEMORY_REF_RE.search(s):
        return False, "skip_pure_calculation"
    if not has_semantic_backend:
        return False, "no_semantic_backend_l0_only"
    if has_cross_lingual_signal(s):
        return True, "escalate_cross_lingual"
    if l0_ranked:
        top_score, top_overlap, _ = l0_ranked[0]
        if len(top_overlap) >= 2 or top_score >= 2.2:
            return False, "satisfied_by_l0_strong_lexical"
    return True, "escalate_zero_or_weak_l0"


def _vec_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{float(x):.6f}" for x in vec) + "]"


def _resolve_rag_api_key(settings: Settings | None) -> str:
    if settings is None:
        return ""
    sec = getattr(settings, "rag_api_key", None)
    val = sec.get_secret_value().strip() if sec is not None and hasattr(sec, "get_secret_value") else str(sec or "").strip()
    if val:
        return val
    kf = str(getattr(settings, "rag_api_key_file", "") or "").strip()
    if kf:
        p = Path(kf).expanduser()
        if p.is_file():
            return p.read_text(encoding="utf-8").strip()
    return ""


class RagEndpointCooldownError(RuntimeError):
    """远端向量/重排端点处于短暂故障冷却期，当轮零等待降级至本地检索。"""


async def embed_texts_rag(
    texts: list[str],
    embed_url: str,
    *,
    model: str = "",
    api_key: str = "",
    is_query: bool = False,
    use_query_instruct: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = 1.5,
    cooldown_seconds: float = 10.0,
    allow_slow_backfill: bool = False,
) -> tuple[list[list[float]], float, int]:
    """兼容 OpenAI `/v1/embeddings` 与 TEI `/embed`。

    在线交互保持调用方的短超时（默认 1.5 秒）。连接被拒绝大约十毫秒就失败；
    端点挂起则等到这次短超时，记一次失败并进入冷却（默认 10 秒），冷却期内不再探测。
    只有 `allow_slow_backfill` 为真的离线批量回填，才在非查询且超过 4 条时放宽到 15 秒。
    """
    if not texts:
        return [], 0.0, 0
    url = (embed_url or "").strip().rstrip("/")
    if not url:
        raise ValueError("rag_embed_url 未配置")
    if is_endpoint_in_cooldown(url):
        raise RagEndpointCooldownError(f"embed endpoint in cooldown: {_endpoint_key(url)}")
    is_openai = url.endswith(("/embeddings", "/v1")) or "/v1/" in url
    eff_texts = [
        (QUERY_EMBED_INSTRUCT + t[:1800]) if (is_query and use_query_instruct and is_openai and "qwen3" in (model or url).lower()) else t[:1800]
        for t in texts
    ]
    cache_model = (model or "").strip() if is_openai else ((model or "").strip() or native_memory.EMBED_MODEL)
    expected_dim = native_memory.EMBED_DIM if cache_model == native_memory.EMBED_MODEL else None
    keys = [
        native_memory.embed_cache_key(url, cache_model, t, is_query=is_query, transport=transport)
        for t in eff_texts
    ]
    resolved: dict[tuple[str, str, bool, str, int], list[float]] = {}
    missing_keys: list[tuple[str, str, bool, str, int]] = []
    missing_texts: list[str] = []
    seen_missing: set[tuple[str, str, bool, str, int]] = set()
    for k, txt in zip(keys, eff_texts, strict=True):
        cached = native_memory.embed_cache_get(k, expected_dim=expected_dim)
        if cached is not None:
            resolved[k] = cached
        elif k not in seen_missing:
            seen_missing.add(k)
            missing_keys.append(k)
            missing_texts.append(txt)

    if not missing_texts:
        return [list(resolved[k]) for k in keys], 0.0, 0

    headers: dict[str, str] = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    if allow_slow_backfill and not is_query and len(missing_texts) > 4:
        eff_timeout = max(timeout, 15.0)
    else:
        eff_timeout = timeout
    conn_timeout = min(0.35 if is_query else 1.0, eff_timeout)
    t0 = time.perf_counter()
    fetched: list[list[float]] = []
    total_tokens = 0
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(eff_timeout, connect=conn_timeout), transport=transport) as client:
            for i in range(0, len(missing_texts), EMBED_BATCH_SIZE):
                chunk = missing_texts[i : i + EMBED_BATCH_SIZE]
                if is_openai:
                    body: dict[str, Any] = {"input": chunk}
                    if model:
                        body["model"] = model
                    resp = await asyncio.wait_for(
                        client.post(url if url.endswith("/embeddings") else f"{url}/embeddings", json=body, headers=headers),
                        timeout=eff_timeout,
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    items = sorted(data.get("data") or [], key=lambda x: int(x.get("index") or 0))
                    fetched.extend([float(v) for v in it["embedding"]] for it in items)
                    total_tokens += int((data.get("usage") or {}).get("total_tokens") or 0)
                else:
                    target = url if url.endswith("/embed") else f"{url}/embed"
                    resp = await asyncio.wait_for(
                        client.post(target, json={"inputs": chunk}, headers=headers),
                        timeout=eff_timeout,
                    )
                    resp.raise_for_status()
                    arr = resp.json()
                    fetched.extend([float(v) for v in row] for row in arr)
        _clear_endpoint_cooldown(url)
    except Exception:
        _mark_endpoint_failed(url, cooldown_seconds)
        raise
    if fetched:
        dims = {len(v) for v in fetched}
        if 0 in dims or len(dims) > 1 or (expected_dim is not None and next(iter(dims)) != expected_dim):
            _mark_endpoint_failed(url, cooldown_seconds)
            raise ValueError(f"向量返回维度不一致或非法：{sorted(dims)}")
    for k, vec in zip(missing_keys, fetched, strict=True):
        native_memory.embed_cache_put(k, vec)
        resolved[k] = vec
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return [list(resolved[k]) for k in keys], elapsed_ms, total_tokens


def _sigmoid_logit(score: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, float(score)))))


async def rerank_texts_rag(
    query: str,
    documents: list[str],
    rerank_url: str,
    *,
    api_key: str = "",
    instruction: str = RERANK_INSTRUCT,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = 1.5,
    cooldown_seconds: float = 10.0,
) -> tuple[list[tuple[int, float]], float, int]:
    """轻量跨语言精排（兼容 OpenAI/Cohere `/v1/rerank` 与本地 TEI `/rerank`）。

    连接拒绝约十毫秒失败；端点挂起按短超时熔断并进入冷却。返回 [(doc_idx, score_in_0_1), ...]。
    """
    if not documents:
        return [], 0.0, 0
    url = (rerank_url or "").strip().rstrip("/")
    if not url:
        raise ValueError("rag_rerank_url 未配置")
    if is_endpoint_in_cooldown(url):
        raise RagEndpointCooldownError(f"rerank endpoint in cooldown: {_endpoint_key(url)}")
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    is_v1 = "/v1" in url
    target = url if url.endswith("/rerank") else f"{url}/rerank"
    clipped_docs = [d[:1500] for d in documents]
    if is_v1:
        payload: dict[str, Any] = {"query": query[:1000], "documents": clipped_docs}
        if instruction:
            payload["instruction"] = instruction
    else:
        # TEI / 本地 gpu-infer 精排服务只接受 {"query", "texts"}，返回顶层 [{"index", "score"}]（raw logit）
        payload = {"query": query[:1000], "texts": clipped_docs}
    conn_timeout = min(0.35, timeout)
    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=conn_timeout), transport=transport) as client:
            resp = await asyncio.wait_for(
                client.post(target, json=payload, headers=headers),
                timeout=timeout,
            )
            resp.raise_for_status()
            data = resp.json()
        _clear_endpoint_cooldown(url)
    except Exception:
        _mark_endpoint_failed(url, cooldown_seconds)
        raise
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    if isinstance(data, list):
        toks = 0
        results = [
            (int(r["index"]), _sigmoid_logit(float(r["score"])))
            for r in data
            if isinstance(r, dict) and "index" in r and "score" in r
        ]
    else:
        toks = int(((data.get("meta") or {}).get("tokens") or {}).get("input_tokens") or 0)
        results = [(int(r["index"]), float(r["relevance_score"])) for r in (data.get("results") or [])]
    results.sort(key=lambda x: x[1], reverse=True)
    return results, elapsed_ms, toks


def _portrait_index_text(row: Any, sealer: Sealer, *, shared_only: bool = False) -> str:
    label = portrait.FACETS.get(row["facet"], (row["facet"],))[0]
    if shared_only:
        return f"[{label}] {sealer.open(row['text'])}".strip()
    reading_txt = portrait.reading(row, sealer) if row.get("prior_text") else sealer.open(row["text"])
    q_list: list[str] = []
    if row.get("quotes"):
        try:
            for item in json.loads(sealer.open(row["quotes"]) or "[]"):
                if isinstance(item, dict) and str(item.get("quote") or "").strip():
                    q_list.append(str(item["quote"]).strip())
        except (ValueError, TypeError):
            pass
    tail = f" 原话：{'；'.join(q_list[:3])}" if q_list else ""
    return f"[{label}] {reading_txt}{tail}".strip()


def _cached_portrait_hash(row: Any, sealer: Sealer, *, shared_only: bool = False) -> str:
    """密文元组键控的 64 字节 SHA256 哈希缓存（零明文驻留，千级画像热态同步零解密）。"""
    cache = getattr(sealer, "_rag_hash_cache", None)
    if cache is None:
        cache = sealer._rag_hash_cache = OrderedDict()
    key = (
        "p",
        str(row["facet"]),
        bool(shared_only),
        str(row["text"] or ""),
        "" if shared_only else str(row.get("prior_text") or ""),
        "" if shared_only else str(row.get("quotes") or ""),
    )
    if key in cache:
        cache.move_to_end(key)
        return cache[key]
    txt = _portrait_index_text(row, sealer, shared_only=shared_only)
    digest = hashlib.sha256(txt.encode("utf-8")).hexdigest()
    cache[key] = digest
    if len(cache) > 16384:
        cache.popitem(last=False)
    return digest


def _journal_index_text(row: Any, sealer: Sealer) -> str:
    body = (sealer.open(row["body"]) if row["body"] else "").strip()
    if not body or body.startswith("【验收】"):
        return ""
    d_str = row["on_date"].isoformat() if row["on_date"] else ""
    return f"{d_str} 日记：{body}" + (f" 标签：{row['tags']}" if row["tags"] else "")


def _cached_journal_hash(row: Any, sealer: Sealer) -> str:
    """密文元组键控的日记内容哈希缓存（零明文驻留，多年日记热态同步零解密）。"""
    cache = getattr(sealer, "_rag_hash_cache", None)
    if cache is None:
        cache = sealer._rag_hash_cache = OrderedDict()
    key = (
        "j",
        row["on_date"].isoformat() if row.get("on_date") else "",
        str(row.get("tags") or ""),
        str(row.get("body") or ""),
    )
    if key in cache:
        cache.move_to_end(key)
        return cache[key]
    txt = _journal_index_text(row, sealer)
    digest = hashlib.sha256(txt.encode("utf-8")).hexdigest() if txt else ""
    cache[key] = digest
    if len(cache) > 16384:
        cache.popitem(last=False)
    return digest


async def sync_portrait_embeddings(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    embed_url: str,
    model: str,
    api_key: str = "",
    shared_only: bool = False,
    timeout: float = 1.5,
    cooldown_seconds: float = 10.0,
    allow_slow_backfill: bool = False,
    live_rows: list[Any] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """按内容哈希增量同步有效确认画像的派生向量（共享视图独立模型键隔离，零明文落盘，孤儿行自动清理）。"""
    if not await conn.fetchval("SELECT to_regclass('public.portrait_embeddings') IS NOT NULL"):
        return {"ok": False, "error": "migration_206_missing", "embedded": 0, "deleted": 0}
    db_model = shared_model_key(model) if shared_only else model
    rows = live_rows if live_rows is not None else await conn.fetch(
        """SELECT id, facet, status, share, seen_at, text, prior_text, quotes
           FROM portrait_with_source
           WHERE status = 'confirmed' AND facet = ANY($1::text[])
             AND ($2::boolean = FALSE OR share = TRUE)
           ORDER BY id""",
        list(portrait.SHARE_SLOTS), shared_only,
    )
    today_d = clock.today()
    live_map: dict[int, tuple[Any, str]] = {}
    for r in rows:
        if not is_live_portrait_row(r, today_d, require_shared=shared_only):
            continue
        live_map[int(r["id"])] = (r, _cached_portrait_hash(r, sealer, shared_only=shared_only))

    existing = {
        int(r["portrait_id"]): str(r["content_hash"])
        for r in await conn.fetch("SELECT portrait_id, content_hash FROM portrait_embeddings WHERE model = $1", db_model)
    }
    stale_ids = [pid for pid in existing if pid not in live_map]
    todo_ids = [pid for pid, (_, h) in live_map.items() if existing.get(pid) != h]

    embed_ms = 0.0
    embed_tokens = 0
    reused_candidates: list[tuple[int, str, str, str, int]] = []
    target_dim = await conn.fetchval("SELECT vector_dims(embedding) FROM portrait_embeddings WHERE model = $1 LIMIT 1", db_model)
    if todo_ids:
        # 同模型下对侧视图（全量 <-> ::shared）若内容哈希与向量维度均一致，说明授权文本一字不差，直接复用向量零重复嵌入
        peer_model = model if shared_only else shared_model_key(model)
        peer_rows = await conn.fetch(
            "SELECT portrait_id, content_hash, embedding::text AS emb_text, vector_dims(embedding) AS dims "
            "FROM portrait_embeddings WHERE model = $1 AND portrait_id = ANY($2::bigint[])",
            peer_model, todo_ids,
        )
        peer_by_id = {int(r["portrait_id"]): (str(r["content_hash"]), str(r["emb_text"]), int(r["dims"] or 0)) for r in peer_rows}
        still_todo: list[int] = []
        for pid in todo_ids:
            hit = peer_by_id.get(pid)
            if (
                hit
                and hit[0] == live_map[pid][1]
                and hit[1].startswith("[")
                and hit[2] > 0
                and (target_dim is None or hit[2] == int(target_dim))
            ):
                reused_candidates.append((pid, db_model, live_map[pid][1], hit[1], hit[2]))
            else:
                still_todo.append(pid)
        todo_ids = still_todo

    insert_rows: list[tuple[int, str, str, str]] = []
    reused_count = 0
    if todo_ids:
        todo_texts = [_portrait_index_text(live_map[pid][0], sealer, shared_only=shared_only) for pid in todo_ids]
        vecs, embed_ms, embed_tokens = await embed_texts_rag(
            todo_texts, embed_url, model=model, api_key=api_key, is_query=False,
            timeout=timeout, cooldown_seconds=cooldown_seconds, allow_slow_backfill=allow_slow_backfill,
            transport=transport,
        )
        live_dim = len(vecs[0]) if vecs else None
        # 若本轮新鲜嵌入维度与对侧旧向量维度不符，拒绝混写并改用实时嵌入补齐
        mismatched_pids = [row[0] for row in reused_candidates if live_dim is not None and row[4] != live_dim]
        for row in reused_candidates:
            if live_dim is None or row[4] == live_dim:
                insert_rows.append(row[:4])
                reused_count += 1
        insert_rows.extend((pid, db_model, live_map[pid][1], _vec_literal(vec)) for pid, vec in zip(todo_ids, vecs, strict=True))
        if mismatched_pids:
            mm_texts = [_portrait_index_text(live_map[pid][0], sealer, shared_only=shared_only) for pid in mismatched_pids]
            mm_vecs, mm_ms, mm_tok = await embed_texts_rag(
                mm_texts, embed_url, model=model, api_key=api_key, is_query=False,
                timeout=timeout, cooldown_seconds=cooldown_seconds, allow_slow_backfill=allow_slow_backfill,
                transport=transport,
            )
            embed_ms = round(embed_ms + mm_ms, 2)
            embed_tokens += mm_tok
            insert_rows.extend((pid, db_model, live_map[pid][1], _vec_literal(vec)) for pid, vec in zip(mismatched_pids, mm_vecs, strict=True))
            todo_ids.extend(mismatched_pids)
    else:
        insert_rows = [row[:4] for row in reused_candidates]
        reused_count = len(reused_candidates)
    if insert_rows:
        await conn.executemany(
            """INSERT INTO portrait_embeddings(portrait_id, model, content_hash, embedding, updated_at)
               VALUES ($1, $2, $3, $4::vector, now())
               ON CONFLICT (portrait_id, model) DO UPDATE
               SET content_hash = EXCLUDED.content_hash, embedding = EXCLUDED.embedding, updated_at = now()""",
            insert_rows,
        )
    if stale_ids:
        await conn.execute("DELETE FROM portrait_embeddings WHERE model = $1 AND portrait_id = ANY($2::bigint[])", db_model, stale_ids)
    return {
        "ok": True,
        "live": len(live_map),
        "embedded": len(todo_ids),
        "reused": reused_count,
        "deleted": len(stale_ids),
        "embed_ms": embed_ms,
        "embed_tokens": embed_tokens,
    }


def rrf_fuse(
    lexical_ids: list[int],
    semantic_ids: list[int],
    *,
    k: int = RRF_K,
) -> list[tuple[int, float]]:
    scores: dict[int, float] = {}
    for rank, pid in enumerate(lexical_ids, start=1):
        scores[pid] = scores.get(pid, 0.0) + 1.0 / (k + rank)
    for rank, pid in enumerate(semantic_ids, start=1):
        scores[pid] = scores.get(pid, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda x: x[1], reverse=True)


async def _earlier_correction(conn, sealer, tips, user_text, tokens, today):
    """只追同类、递减且无分叉的纠正外键；较旧的词仅能指向唯一的当前项。"""
    # 分词可能把「普鲁士蓝」截成「普鲁士」，不能从「普鲁士历史」猜回画材。
    query = unicodedata.normalize("NFKC", user_text[:512]).casefold()
    spans = {m[1] for m in re.finditer(r"(?=(\w{4}))", query)
             if any(term in m[1] or m[1] in term for term in tokens)}
    if not spans:
        return None
    aliases = await conn.fetch(
        """WITH RECURSIVE chain AS (
             SELECT id AS tip, id, facet, corrects_id, text, 0 AS depth
             FROM portrait_items WHERE id=ANY($1::bigint[]) AND status='confirmed'
             UNION ALL
             SELECT c.tip, p.id, p.facet, p.corrects_id, p.text, c.depth+1
             FROM chain c JOIN portrait_items p ON p.id=c.corrects_id
             WHERE c.depth < 12 AND p.status='corrected' AND p.facet=c.facet AND p.id<c.id
               AND NOT EXISTS (SELECT 1 FROM portrait_items s WHERE s.corrects_id=p.id AND s.id<>c.id)
           )
           SELECT t.id, t.facet, t.status, t.share, t.seen_at, t.text, c.text AS prior_text
           FROM chain c JOIN portrait_items t ON t.id=c.tip WHERE c.depth>1""",
        tips,
    )
    hits = rank_portrait_lexical(aliases, sealer, tokens, include_quotes=False, today=today)
    matches = {}
    for _, _, row in hits:
        old = unicodedata.normalize("NFKC", sealer.open(row["prior_text"])).casefold()
        if any(span in old for span in spans):
            matches[row["id"]] = row
    return next(iter(matches.values())) if len(matches) == 1 else None


async def retrieve_turn_portraits(
    conn: asyncpg.Connection,
    sealer: Sealer,
    user_text: str,
    *,
    context: dict[str, Any] | None = None,
    settings: Settings | None = None,
    require_shared: bool = False,
    versioned_ref: bool = False,
    strategy_override: str | None = None,
    limit: int = PORTRAIT_BUDGET_ITEMS,
    max_chars: int = PORTRAIT_BUDGET_CHARS,
    cosine_floor: float = DEFAULT_COSINE_FLOOR,
    rerank_floor: float = DEFAULT_RERANK_FLOOR,
    auto_sync: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[list[dict[str, Any]], RetrievalMetrics]:
    """L0–L1 统一检索管线：支持 6 种策略并在出口强制执行原表有效性及 content_hash 强一致过滤。"""
    t0 = time.perf_counter()
    ctx = context or {}
    eff_settings = _effective_settings(settings)
    strategy = (strategy_override or getattr(eff_settings, "rag_strategy", "tiered") or "tiered").strip().lower()
    if not retrieval_v2_enabled(eff_settings):
        strategy = "lexical_legacy"
    metrics = RetrievalMetrics(strategy=strategy)

    if any(ctx.get(k) for k in ("scope", "chat_scope", "sensitive", "no_observe")):
        metrics.gate_action = "blocked_restricted_scope"
        metrics.total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return [], metrics

    today_d = clock.today()
    rows = await conn.fetch(
        """SELECT id, facet, status, share, seen_at, text, prior_text, quotes
           FROM portrait_with_source
           WHERE status = 'confirmed' AND facet = ANY($1::text[])
             AND ($2::boolean = FALSE OR share = TRUE)
           ORDER BY seen_at DESC, id DESC""",
        list(portrait.SHARE_SLOTS), require_shared,
    )
    by_id = {int(r["id"]): r for r in rows if is_live_portrait_row(r, today_d, require_shared=require_shared)}
    if not by_id:
        metrics.gate_action = "empty_live_corpus"
        metrics.total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return [], metrics

    if strategy == "lexical_legacy":
        toks = legacy_portrait_query_terms(user_text)
        l0_ranked = rank_portrait_lexical(list(by_id.values()), sealer, toks, include_quotes=False, require_shared=require_shared, today=today_d)
        metrics.l0_candidates = len(l0_ranked)
        metrics.gate_action = "lexical_legacy_only"
        chosen_rows = [r for _, _, r in l0_ranked]
    else:
        toks = portrait_query_terms(user_text)
        l0_ranked = [] if strategy == "semantic_only" else rank_portrait_lexical(
            list(by_id.values()), sealer, toks, include_quotes=True, require_shared=require_shared, today=today_d,
        )
        metrics.l0_candidates = len(l0_ranked)

        embed_url = str(getattr(eff_settings, "rag_embed_url", "") or "").strip()
        embed_model = str(getattr(eff_settings, "rag_embed_model", "") or DEFAULT_RAG_MODEL).strip()
        rerank_url = str(getattr(eff_settings, "rag_rerank_url", "") or "").strip()
        api_key = _resolve_rag_api_key(eff_settings)
        q_timeout = float(getattr(eff_settings, "rag_query_timeout", 1.5) or 1.5)
        cd_sec = float(getattr(eff_settings, "rag_cooldown_seconds", 10.0) or 0.0)

        if strategy == "lexical_l0":
            run_l1, reason = False, "lexical_l0_only"
        elif strategy in ("semantic_only", "hybrid_rrf", "hybrid_rerank"):
            run_l1, reason = bool(embed_url), f"forced_{strategy}" if embed_url else "missing_embed_url"
        else:
            run_l1, reason = gate_decision(user_text, l0_ranked, context=ctx, has_semantic_backend=bool(embed_url))
        metrics.gate_action = reason
        metrics.triggered_l1 = run_l1

        chosen_rows = [r for _, _, r in l0_ranked]
        if run_l1 and embed_url:
            if is_endpoint_in_cooldown(embed_url):
                metrics.degraded = "l1_cooldown_fallback"
            else:
                try:
                    has_emb_table = await conn.fetchval("SELECT to_regclass('public.portrait_embeddings') IS NOT NULL")
                    if has_emb_table:
                        live_list = list(by_id.values())
                        expected_hashes = {pid: _cached_portrait_hash(r, sealer, shared_only=require_shared) for pid, r in by_id.items()}
                        db_model = shared_model_key(embed_model) if require_shared else embed_model
                        sync_ms = 0.0
                        sync_toks = 0
                        if auto_sync and by_id:
                            existing_hashes = {
                                int(r["portrait_id"]): str(r["content_hash"])
                                for r in await conn.fetch(
                                    "SELECT portrait_id, content_hash FROM portrait_embeddings WHERE model = $1 AND portrait_id = ANY($2::bigint[])",
                                    db_model, list(by_id),
                                )
                            }
                            if any(existing_hashes.get(pid) != expected_hashes[pid] for pid in by_id):
                                sync_res = await sync_portrait_embeddings(
                                    conn, sealer, embed_url=embed_url, model=embed_model, api_key=api_key,
                                    shared_only=require_shared, timeout=q_timeout, cooldown_seconds=cd_sec,
                                    live_rows=live_list, transport=transport,
                                )
                                sync_ms = float(sync_res.get("embed_ms") or 0.0)
                                sync_toks = int(sync_res.get("embed_tokens") or 0)
                        q_vecs, emb_ms, emb_toks = await embed_texts_rag(
                            [user_text[:512]], embed_url, model=embed_model, api_key=api_key, is_query=True,
                            timeout=q_timeout, cooldown_seconds=cd_sec, transport=transport,
                        )
                        metrics.embed_ms = round(sync_ms + emb_ms, 2)
                        metrics.embed_tokens = sync_toks + emb_toks
                        vlit = _vec_literal(q_vecs[0])
                        sem_rows = await conn.fetch(
                            """SELECT e.portrait_id, e.content_hash, (1.0 - (e.embedding <=> $1::vector)) AS cos_score
                               FROM portrait_embeddings e
                               WHERE e.model = $2 AND e.portrait_id = ANY($3::bigint[])
                               ORDER BY e.embedding <=> $1::vector
                               LIMIT $4""",
                            vlit, db_model, list(by_id.keys()), SEMANTIC_CANDIDATE_CAP * 2,
                        )
                        sem_scores: dict[int, float] = {}
                        for sr in sem_rows:
                            pid = int(sr["portrait_id"])
                            if str(sr["content_hash"]) == expected_hashes.get(pid):
                                sem_scores[pid] = float(sr["cos_score"])
                                if len(sem_scores) >= SEMANTIC_CANDIDATE_CAP:
                                    break
                        metrics.l1_candidates = len(sem_scores)

                        if strategy == "semantic_only":
                            chosen_rows = [by_id[pid] for pid, sc in sem_scores.items() if sc >= cosine_floor]
                            metrics.top_scores = [{"id": pid, "cos": round(sc, 4)} for pid, sc in list(sem_scores.items())[:4]]
                        else:
                            lex_ids = [int(r["id"]) for _, _, r in l0_ranked[:SEMANTIC_CANDIDATE_CAP]]
                            lex_set = set(lex_ids)
                            sem_cand_ids = [pid for pid, sc in sem_scores.items() if sc >= HYBRID_COSINE_CANDIDATE_FLOOR]
                            fused = rrf_fuse(lex_ids, sem_cand_ids)
                            cand_ids = [pid for pid, _ in fused[:RERANK_CANDIDATE_CAP]]

                            use_rerank = bool(rerank_url) and strategy in ("hybrid_rerank", "tiered") and not is_endpoint_in_cooldown(rerank_url)
                            if use_rerank and cand_ids:
                                docs = [_portrait_index_text(by_id[pid], sealer, shared_only=require_shared) for pid in cand_ids]
                                try:
                                    rr_res, rr_ms, rr_toks = await rerank_texts_rag(
                                        user_text[:512], docs, rerank_url, api_key=api_key,
                                        timeout=q_timeout, cooldown_seconds=cd_sec, transport=transport,
                                    )
                                    metrics.rerank_ms = rr_ms
                                    metrics.rerank_tokens = rr_toks
                                    metrics.reranked_candidates = len(cand_ids)
                                    chosen_rows = []
                                    for idx, r_score in rr_res:
                                        pid = cand_ids[idx]
                                        metrics.top_scores.append({"id": pid, "rerank": round(r_score, 4), "cos": round(sem_scores.get(pid, 0.0), 4)})
                                        if r_score >= rerank_floor or (pid in lex_set and r_score >= 0.08):
                                            chosen_rows.append(by_id[pid])
                                except Exception as r_exc:  # noqa: BLE001 — Rerank 异常时退回 RRF 余弦排序
                                    metrics.degraded = f"rerank_fallback:{type(r_exc).__name__}"
                                    chosen_rows = [by_id[pid] for pid, _ in fused if pid in lex_set or sem_scores.get(pid, 0.0) >= cosine_floor]
                            else:
                                if bool(rerank_url) and is_endpoint_in_cooldown(rerank_url):
                                    metrics.degraded = "rerank_cooldown_fallback"
                                chosen_rows = []
                                for pid, rrf_sc in fused:
                                    cos_sc = sem_scores.get(pid, 0.0)
                                    metrics.top_scores.append({"id": pid, "rrf": round(rrf_sc, 4), "cos": round(cos_sc, 4)})
                                    if pid in lex_set or cos_sc >= cosine_floor:
                                        chosen_rows.append(by_id[pid])
                except Exception as exc:  # noqa: BLE001 — 远端向量故障平滑退回 L0 词法，不阻塞主对话
                    metrics.degraded = f"l1_fallback:{type(exc).__name__}"
                    log.warning("L1 跨语言检索降级回 L0 (%s)", type(exc).__name__)

    # 本人主聊若仍有空位，只让未被直接命中覆盖的词查唯一纠正链。
    # 已选中的直接证据优先；不把语义检索的未选候选或歧义来源当成别名。
    chain_id = None
    remaining = toks if not l0_ranked and not chosen_rows else frozenset()
    if len(l0_ranked) == len(chosen_rows) == 1 and l0_ranked[0][2]["id"] == chosen_rows[0]["id"]:
        remaining = toks - l0_ranked[0][1]
    if (not require_shared and ctx.get("main_thread") is True and strategy != "semantic_only"
            and remaining and len(chosen_rows) < limit):
        tips = [pid for pid, r in by_id.items() if r.get("prior_text")]
        direct = {r["id"] for r in chosen_rows}
        if any(pid not in direct for pid in tips):
            match = await _earlier_correction(conn, sealer, tips, user_text, remaining, today_d)
            if match is not None and match["id"] not in direct:
                chosen_rows.append(match)
                chain_id = match["id"]

    out: list[dict[str, Any]] = []
    seen_pids: set[int] = set()
    for row in chosen_rows:
        pid = int(row["id"])
        if pid in seen_pids or not is_live_portrait_row(row, today_d, require_shared=require_shared):
            continue
        seen_pids.add(pid)
        excerpt = sealer.open(row["text"]) if require_shared else portrait.reading(row, sealer, max_chars=max_chars, include_prior=pid != chain_id)
        if len(excerpt) > max_chars:
            metrics.truncated = True
            continue
        if len(out) >= limit:
            metrics.truncated = True
            break
        ref = portrait_versioned_ref(row) if versioned_ref else f"portrait:{pid}"
        out.append({
            "ref": ref,
            "version_ref": portrait_versioned_ref(row),
            "domain": "portrait",
            "on_date": row["seen_at"].isoformat() if row.get("seen_at") else None,
            "trust": "user_confirmed",
            "completeness": "full",
            "uncertain": False,
            "reason": "current_topic",
            "excerpt": excerpt,
        })

    metrics.selected_count = len(out)
    metrics.total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return out, metrics


async def sync_journal_rag_embeddings(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    embed_url: str,
    model: str,
    api_key: str = "",
    timeout: float = 1.5,
    cooldown_seconds: float = 10.0,
    allow_slow_backfill: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """L2 多语言日记向量增量同步（密文哈希缓存零重解密，写入独立 journal_rag_embeddings，不动线上 journal_embeddings）。"""
    if not await conn.fetchval("SELECT to_regclass('public.journal_rag_embeddings') IS NOT NULL"):
        return {"ok": False, "error": "migration_206_missing", "embedded": 0, "deleted": 0}
    rows = await conn.fetch("SELECT id, on_date, mood, body, tags FROM journal ORDER BY id")
    live_map: dict[int, tuple[Any, str]] = {}
    for r in rows:
        h = _cached_journal_hash(r, sealer)
        if h:
            live_map[int(r["id"])] = (r, h)

    existing = {
        int(r["journal_id"]): str(r["content_hash"])
        for r in await conn.fetch("SELECT journal_id, content_hash FROM journal_rag_embeddings WHERE model = $1", model)
    }
    stale_ids = [jid for jid in existing if jid not in live_map]
    todo_ids = [jid for jid, (_, h) in live_map.items() if existing.get(jid) != h]
    embed_ms = 0.0
    embed_tokens = 0
    reused_candidates: list[tuple[int, str, str, str, int]] = []
    target_dim = await conn.fetchval("SELECT vector_dims(embedding) FROM journal_rag_embeddings WHERE model = $1 LIMIT 1", model)
    if todo_ids and await conn.fetchval("SELECT to_regclass('public.journal_embeddings') IS NOT NULL"):
        # M1 共享计算：若 journal_embeddings 已有同模型、同 content_hash 且维度一致的向量，直接复用，零重复嵌入请求
        je_rows = await conn.fetch(
            "SELECT journal_id, content_hash, embedding::text AS emb_text, vector_dims(embedding) AS dims "
            "FROM journal_embeddings WHERE model = $1 AND journal_id = ANY($2::bigint[])",
            model, todo_ids,
        )
        je_by_id = {int(r["journal_id"]): (str(r["content_hash"]), str(r["emb_text"]), int(r["dims"] or 0)) for r in je_rows}
        still_todo: list[int] = []
        for jid in todo_ids:
            hit = je_by_id.get(jid)
            if (
                hit
                and hit[0] == live_map[jid][1]
                and hit[1].startswith("[")
                and hit[2] > 0
                and (target_dim is None or hit[2] == int(target_dim))
            ):
                reused_candidates.append((jid, model, live_map[jid][1], hit[1], hit[2]))
            else:
                still_todo.append(jid)
        todo_ids = still_todo

    insert_rows: list[tuple[int, str, str, str]] = []
    reused_count = 0
    if todo_ids:
        todo_texts = [_journal_index_text(live_map[jid][0], sealer) for jid in todo_ids]
        vecs, embed_ms, embed_tokens = await embed_texts_rag(
            todo_texts, embed_url, model=model, api_key=api_key, is_query=False,
            timeout=timeout, cooldown_seconds=cooldown_seconds, allow_slow_backfill=allow_slow_backfill,
            transport=transport,
        )
        live_dim = len(vecs[0]) if vecs else None
        mismatched_jids = [row[0] for row in reused_candidates if live_dim is not None and row[4] != live_dim]
        for row in reused_candidates:
            if live_dim is None or row[4] == live_dim:
                insert_rows.append(row[:4])
                reused_count += 1
        insert_rows.extend((jid, model, live_map[jid][1], _vec_literal(vec)) for jid, vec in zip(todo_ids, vecs, strict=True))
        if mismatched_jids:
            mm_texts = [_journal_index_text(live_map[jid][0], sealer) for jid in mismatched_jids]
            mm_vecs, mm_ms, mm_tok = await embed_texts_rag(
                mm_texts, embed_url, model=model, api_key=api_key, is_query=False,
                timeout=timeout, cooldown_seconds=cooldown_seconds, allow_slow_backfill=allow_slow_backfill,
                transport=transport,
            )
            embed_ms = round(embed_ms + mm_ms, 2)
            embed_tokens += mm_tok
            insert_rows.extend((jid, model, live_map[jid][1], _vec_literal(vec)) for jid, vec in zip(mismatched_jids, mm_vecs, strict=True))
            todo_ids.extend(mismatched_jids)
    else:
        insert_rows = [row[:4] for row in reused_candidates]
        reused_count = len(reused_candidates)
    if insert_rows:
        await conn.executemany(
            """INSERT INTO journal_rag_embeddings(journal_id, model, content_hash, embedding, updated_at)
               VALUES ($1, $2, $3, $4::vector, now())
               ON CONFLICT (journal_id, model) DO UPDATE
               SET content_hash = EXCLUDED.content_hash, embedding = EXCLUDED.embedding, updated_at = now()""",
            insert_rows,
        )
    if stale_ids:
        await conn.execute("DELETE FROM journal_rag_embeddings WHERE model = $1 AND journal_id = ANY($2::bigint[])", model, stale_ids)
    return {
        "ok": True,
        "live": len(live_map),
        "embedded": len(todo_ids),
        "reused": reused_count,
        "deleted": len(stale_ids),
        "embed_ms": embed_ms,
        "embed_tokens": embed_tokens,
    }


async def recall_journal_multilingual(
    conn: asyncpg.Connection,
    sealer: Sealer,
    query: str,
    *,
    settings: Settings | None = None,
    on: date | None = None,
    from_day: date | None = None,
    to_day: date | None = None,
    limit: int = 8,
    auto_sync: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[dict[str, Any]]:
    """L2 按需多语言日记语义召回（自动增量同步派生索引，实时回 journal 原表解密并核对哈希与日期窗）。"""
    eff_settings = _effective_settings(settings)
    if not retrieval_v2_enabled(eff_settings):
        return []
    embed_url = str(getattr(eff_settings, "rag_embed_url", "") or "").strip()
    if not embed_url or is_endpoint_in_cooldown(embed_url):
        return []
    if not await conn.fetchval("SELECT to_regclass('public.journal_rag_embeddings') IS NOT NULL"):
        return []
    model = str(getattr(eff_settings, "rag_embed_model", "") or DEFAULT_RAG_MODEL).strip()
    api_key = _resolve_rag_api_key(eff_settings)
    rerank_url = str(getattr(eff_settings, "rag_rerank_url", "") or "").strip()
    q_timeout = float(getattr(eff_settings, "rag_query_timeout", 1.5) or 1.5)
    cd_sec = float(getattr(eff_settings, "rag_cooldown_seconds", 10.0) or 0.0)
    if auto_sync:
        j_rows = await conn.fetch("SELECT id, on_date, mood, body, tags FROM journal ORDER BY id")
        emb_hashes = {
            int(r["journal_id"]): str(r["content_hash"])
            for r in await conn.fetch("SELECT journal_id, content_hash FROM journal_rag_embeddings WHERE model = $1", model)
        }
        needs_j_sync = any(
            (h := _cached_journal_hash(r, sealer)) and emb_hashes.get(int(r["id"])) != h
            for r in j_rows
        )
        if needs_j_sync:
            await sync_journal_rag_embeddings(
                conn, sealer, embed_url=embed_url, model=model, api_key=api_key,
                timeout=q_timeout, cooldown_seconds=cd_sec, transport=transport,
            )
    vecs, _, _ = await embed_texts_rag(
        [query[:512]], embed_url, model=model, api_key=api_key, is_query=True,
        timeout=q_timeout, cooldown_seconds=cd_sec, transport=transport,
    )
    rows = await conn.fetch(
        """SELECT e.journal_id, e.content_hash, j.on_date, j.tags, j.body, (1.0 - (e.embedding <=> $1::vector)) AS cos_score
           FROM journal_rag_embeddings e
           JOIN journal j ON j.id = e.journal_id
           WHERE e.model = $2
             AND ($3::date IS NULL OR j.on_date = $3)
             AND ($4::date IS NULL OR j.on_date >= $4)
             AND ($5::date IS NULL OR j.on_date <= $5)
           ORDER BY e.embedding <=> $1::vector
           LIMIT $6""",
        _vec_literal(vecs[0]), model, on, from_day, to_day, max(limit * 2, 8),
    )
    cands: list[tuple[int, str | None, str, float]] = []
    for r in rows:
        if float(r["cos_score"]) < HYBRID_COSINE_CANDIDATE_FLOOR:
            continue
        if str(r["content_hash"]) != _cached_journal_hash(r, sealer):
            continue
        body = (sealer.open(r["body"]) if r["body"] else "").strip()
        if not body or body.startswith("【验收】"):
            continue
        cands.append((int(r["journal_id"]), r["on_date"].isoformat() if r["on_date"] else None, body, float(r["cos_score"])))
    if not cands:
        return []
    picked: list[tuple[int, str | None, str]] = []
    if rerank_url and not is_endpoint_in_cooldown(rerank_url):
        try:
            rr, _, _ = await rerank_texts_rag(
                query[:512], [c[2][:1200] for c in cands], rerank_url, api_key=api_key,
                timeout=q_timeout, cooldown_seconds=cd_sec, transport=transport,
            )
            for idx, sc in rr:
                if sc >= DEFAULT_RERANK_FLOOR:
                    jid, d_str, body, _ = cands[idx]
                    picked.append((jid, d_str, body))
        except Exception:  # noqa: BLE001 — Rerank 异常退回余弦排序
            picked = [(jid, d_str, body) for jid, d_str, body, cs in cands if cs >= DEFAULT_COSINE_FLOOR]
    else:
        picked = [(jid, d_str, body) for jid, d_str, body, cs in cands if cs >= DEFAULT_COSINE_FLOOR]
    return [
        {
            "id": f"journal:{jid}", "domain": "journal", "ref": f"journal:{jid}", "on_date": d_str,
            "excerpt": body[:420] + ("…" if len(body) > 420 else ""), "trust": "user_confirmed",
            "match": "semantic", "completeness": "truncated" if len(body) > 420 else "full",
            "uncertain": False, "verify": {"ok": True, "via": "journal_rag_pgvector", "journal_id": jid},
            "kind": "primary",
        }
        for jid, d_str, body in picked[:limit]
    ]


async def recall_portrait_domain(
    conn: asyncpg.Connection,
    sealer: Sealer,
    query: str,
    *,
    settings: Settings | None = None,
    require_shared: bool = False,
    limit: int = 8,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[dict[str, Any]]:
    """L2 按需检索已确认画像域（供 hakoniwa_nijika_recall / sense_distill.recall 调用）。"""
    eff_settings = _effective_settings(settings)
    if retrieval_v2_enabled(eff_settings):
        eff_strategy = "hybrid_rerank" if getattr(eff_settings, "rag_rerank_url", "") else (
            "hybrid_rrf" if getattr(eff_settings, "rag_embed_url", "") else "lexical_l0"
        )
    else:
        eff_strategy = "lexical_legacy"
    items, _ = await retrieve_turn_portraits(
        conn, sealer, query, settings=eff_settings, require_shared=require_shared,
        strategy_override=eff_strategy, limit=max(1, min(limit, 10)), max_chars=420, transport=transport,
    )
    return [
        {
            "domain": "portrait", "ref": it["ref"], "version_ref": it["version_ref"],
            "on_date": it["on_date"], "excerpt": it["excerpt"], "trust": "user_confirmed",
        }
        for it in items
    ]


async def retrieve_l3_long_term(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    topic_query: str = "",
    prior_refs: list[str] | None = None,
    settings: Settings | None = None,
    require_shared: bool = False,
    limit: int = 6,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """L3 后台长期分析与理解接口：聚合有效理解、跨语历史日记并对账已撤回/已取代来源。"""
    provenance = await partition_portrait_refs(conn, prior_refs or [], require_shared=require_shared)
    portraits: list[dict[str, Any]] = []
    journals: list[dict[str, Any]] = []
    if (topic_query or "").strip():
        portraits = await recall_portrait_domain(
            conn, sealer, topic_query, settings=settings, require_shared=require_shared, limit=limit, transport=transport,
        )
        if not require_shared:
            journals = await recall_journal_multilingual(
                conn, sealer, topic_query, settings=settings, limit=limit, transport=transport,
            )
    return {
        "ok": True,
        "provenance": provenance,
        "portraits": portraits,
        "journals": journals,
    }
