"""第三阶段 Context Builder：为 user_chat 挑选少量相关个人记忆。

计划（refs/域名/理由）可进 inbox；解密片段只在认领时 hydrate，不进
nijika_inbox.payload / 普通审计 / settings。模式：off | shadow | inject。
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import asyncpg

from . import clock, nijika_inner
from .seal import Sealer

log = logging.getLogger("hakoniwa.context_builder")

MODE_KEY = "context_builder.mode"  # off | shadow | inject
LAST_RUN_KEY = "context_builder.last_run"
DEFAULT_MODE = "shadow"

MAX_ITEMS = 10
MAX_EXCERPT = 2000
MAX_PACK_CHARS = 14000
BUILD_TIMEOUT_SEC = 2.0
JOURNAL_BUILD_TIMEOUT_SEC = 2.5
SEMANTIC_BUDGET_SEC = 0.8
SEMANTIC_EMPTY_KW_BUDGET_SEC = 1.5

# 纯寒暄：默认不读日记健康 GPS
_CHITCHAT = re.compile(
    r"^(嗯+|好的?|谢谢|早安|早|晚安|哈哈+|嘿+|嗨+|在吗|你好|ok|OK|收到|行)\s*[!！.。~～]*$",
)
# 不用单独的「记得」：无证据闲聊里「你还记得吗」会误开日记域
_JOURNAL_HINT = re.compile(
    r"(日记|以前|那年|那段日子|那段时间|那次旅行|那时|过去|曾经|当时我|我写过|翻翻|回想|记得我|还记得我|日记里)",
)
_LIFE_KEYWORDS = (
    "坚持", "半途", "放弃", "总是开始", "很难坚持", "为什么总是",
    "这些年", "我这个人", "模式", "反复", "又失败", "又半途",
    "画画", "学画", "练习画", "练画",
)
_LIFE_PATTERN = re.compile("|".join(re.escape(k) for k in _LIFE_KEYWORDS))
_MEETING_HINT = re.compile(
    r"(会议|录音|会上|纪要|说的那句|那通|转写|语音|饭耳)",
)
_MAIL_HINT = re.compile(
    r"(邮件|邮箱|inbox|gmail|信里|回信)",
    re.I,
)
_CONCERN_HINT = re.compile(
    r"(挂念|在追|那件事|还在等|关心的|最近烦|最近忙)",
)
_HEALTH_HINT = re.compile(
    r"(睡眠|身体|健康|头疼|感冒|发烧|步数|心率|用药|注意力|短期记忆|外脑)",
)

# 个人情绪/内心背景线索（2026-11-23 收窄）：不再误抓「我觉得/我想要/我其实/我感觉」这类日常起手词，
# 只在明确的情绪/自我剖析表达时附带她的内心和旧话背景；且不再禁止调工具或屏蔽待办/脉搏。
_HEART_HINT = re.compile(
    r"(孤独|寂寞|空虚|难受|难过|好累|撑不|喘不过气|抑郁|焦虑|自责|负罪|愧疚|亏欠|想哭|哭了|崩溃|没意思|没有意义|泥潭|腐烂|躺尸"
    r"|被理解|懂我|懂不懂我|陪我|陪陪我|爱我|喜欢我|想你|抱抱|睡不着|不配|不敢|做不到|好害怕|很害怕|觉得自己|成不了)",
)
HEART_MAX_ITEMS = 10
HEART_MAX_PACK_CHARS = 14000

# chat_scope 下禁止自动注入的隐私域（含 concern：只允许对象相关匹配）
_SCOPED_BLOCKED = frozenset({"journal", "health", "gps", "recording", "mail"})


@dataclass
class PackItem:
    ref: str
    domain: str
    on_date: str | None = None
    trust: str = "source_extracted"
    completeness: str = "full"
    uncertain: bool = False
    reason: str = ""
    excerpt: str = ""
    query: str = ""

    def plan_dict(self) -> dict[str, Any]:
        # 不含 query：用户问句提取词可能敏感，不得进未密封 inbox JSON
        return {
            "ref": self.ref,
            "domain": self.domain,
            "on_date": self.on_date,
            "trust": self.trust,
            "completeness": self.completeness,
            "uncertain": self.uncertain,
            "reason": self.reason,
        }

    def inject_dict(self) -> dict[str, Any]:
        d = self.plan_dict()
        d["excerpt"] = (self.excerpt or "")[:MAX_EXCERPT]
        return d


@dataclass
class BuildResult:
    mode: str
    items: list[PackItem] = field(default_factory=list)
    elapsed_ms: int = 0
    skipped: str = ""
    degraded: list[str] = field(default_factory=list)
    domains_tried: list[str] = field(default_factory=list)
    intent: str = ""
    inner: dict[str, Any] = field(default_factory=dict)   # 陪伴车道：她自己这会儿的心情、最近的日记和对他的看法（封存后才出库）

    def meta(self) -> dict[str, Any]:
        """可进 settings / 审计：无正文。"""
        return {
            "mode": self.mode,
            "elapsed_ms": self.elapsed_ms,
            "item_count": len(self.items),
            "refs": [i.ref for i in self.items],
            "domains": [i.domain for i in self.items],
            "skipped": self.skipped or None,
            "degraded": self.degraded[:6] or None,
            "domains_tried": self.domains_tried,
            "intent": self.intent,
        }

    def plan(self) -> dict[str, Any]:
        """可进 inbox：无 excerpt。"""
        return {
            "mode": self.mode,
            "intent": self.intent,
            "items": [i.plan_dict() for i in self.items],
            "elapsed_ms": self.elapsed_ms,
            "skipped": self.skipped or None,
            "degraded": self.degraded[:6] or None,
        }

    def pack_for_inject(self) -> dict[str, Any] | None:
        if self.mode != "inject":
            return None
        if self.intent == "heart":
            # 陪伴车道：没有摘到旧话也要告诉她这一轮是他在说自己（lane），她才不会照办事的规矩回
            items = [i.inject_dict() for i in self.items if i.excerpt]
            blob = json.dumps(items, ensure_ascii=False)
            while len(blob) > HEART_MAX_PACK_CHARS and len(items) > 1:
                items.pop()
                blob = json.dumps(items, ensure_ascii=False)
            return {"version": 1, "lane": "heart", "items": items, "inner": self.inner or {}}
        items = [i.inject_dict() for i in self.items if i.excerpt or i.domain == "concern"]
        if not items and not self.inner:
            return None
        blob = json.dumps(items, ensure_ascii=False)
        while len(blob) > MAX_PACK_CHARS and len(items) > 1:
            items.pop()
            blob = json.dumps(items, ensure_ascii=False)
        if len(blob) > MAX_PACK_CHARS and items:
            items[0]["excerpt"] = (items[0].get("excerpt") or "")[:1000]
        out: dict[str, Any] = {
            "version": 1,
            "items": items,
        }
        if items:
            out["note"] = (
                "以上是箱庭预取的相关记忆参考（trust 分标："
                "user_confirmed / source_extracted / nijika_hypothesis），"
                "需要全文或更多细节时可随时调用 hakoniwa_nijika_recall 核对。"
            )
        if self.inner:
            out["inner"] = self.inner
        return out


async def _get(conn: asyncpg.Connection, key: str) -> str:
    return await conn.fetchval("SELECT value FROM settings WHERE key=$1", key) or ""


async def _set(conn: asyncpg.Connection, key: str, value: str, who: str = "context_builder") -> None:
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
           ON CONFLICT (key) DO UPDATE
           SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
        key, value, who,
    )


async def get_mode(conn: asyncpg.Connection) -> str:
    raw = (await _get(conn, MODE_KEY)).strip().lower()
    if raw in ("off", "shadow", "inject"):
        return raw
    return DEFAULT_MODE


async def set_mode(conn: asyncpg.Connection, mode: str, who: str = "context_builder") -> str:
    m = (mode or "").strip().lower()
    if m not in ("off", "shadow", "inject"):
        raise ValueError("mode 只能是 off / shadow / inject")
    await _set(conn, MODE_KEY, m, who)
    return m


async def status(conn: asyncpg.Connection) -> dict[str, Any]:
    last: dict[str, Any] = {}
    raw = await _get(conn, LAST_RUN_KEY)
    if raw:
        try:
            last = json.loads(raw)
        except json.JSONDecodeError:
            last = {"parse_error": True}
    return {"mode": await get_mode(conn), "last_run": last, "default": DEFAULT_MODE}


def classify_intent(user_text: str, *, chat_scope: dict[str, Any] | None) -> str:
    """返回 empty | scoped | heart | lean_concern | journal | recording | mail | mixed。"""
    text = " ".join((user_text or "").split())
    if not text:
        return "empty"
    # 任何页面 scoped：不走全局 pursuing；由 scoped 匹配另判
    if chat_scope:
        return "scoped"
    if _CHITCHAT.match(text):
        return "empty"
    # 明确情绪/内心表达：优先补充个人旧话与她的内心（同时不屏蔽录音/邮件/挂念等叠加域）
    if _HEART_HINT.search(text):
        return "heart"
    hits = []
    if _JOURNAL_HINT.search(text) or _HEALTH_HINT.search(text) or _LIFE_PATTERN.search(text):
        hits.append("journal")
    if _MEETING_HINT.search(text):
        hits.append("recording")
    if _MAIL_HINT.search(text):
        hits.append("mail")
    if _CONCERN_HINT.search(text):
        hits.append("concern")
    if not hits:
        # 有实质长度的日常话：给精简挂念，不默认翻日记
        if len(text) >= 8:
            return "lean_concern"
        return "empty"
    if len(hits) == 1:
        return hits[0]
    return "mixed"


def _clip(s: str, n: int = MAX_EXCERPT) -> str:
    t = " ".join((s or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


def _query_from_text(text: str, *, max_len: int = 48) -> str:
    t = " ".join((text or "").split())
    t = re.sub(r"^(那个|请问|帮我|我想|能不能)\s*", "", t)
    # 去掉问句壳，留下可检索的名词块（不做验收探针特判）
    t = re.sub(
        r"(上次|那次|那通|记得|我以前|日记里|写过|我们|怎么说的|怎样了|怎么样|还在|吗|呢|啊|呀|[？?！!。．…]+)",
        " ",
        t,
    )
    t = " ".join(t.split())
    return (t or " ".join((text or "").split()))[:max_len]


def _scope_match_tokens(
    chat_scope: dict[str, Any] | None,
    focus_context: dict[str, Any] | None,
) -> list[str]:
    """从页面 scope / focus 抽出可与 concern 标题匹配的短词；无词则拒绝全局 pursuing。"""
    tokens: list[str] = []
    for src in (chat_scope or {}, focus_context or {}):
        if not isinstance(src, dict):
            continue
        for k in ("area", "object", "id", "title", "subtitle", "kind", "key"):
            raw = str(src.get(k) or "").strip().lower()
            if len(raw) < 2:
                continue
            tokens.append(raw)
            for part in re.split(r"[\s/·\-_|:：]+", raw):
                if len(part) >= 2:
                    tokens.append(part)
    # 去重保序
    out: list[str] = []
    seen: set[str] = set()
    for t in tokens:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


def _concern_matches_scope(c: dict[str, Any], tokens: list[str]) -> bool:
    if not tokens:
        return False
    blob = " ".join(
        str(c.get(k) or "") for k in ("key", "title", "view", "waiting_for", "origin")
    ).lower()
    return any(t in blob for t in tokens)


def _concern_query_tokens(text: str) -> list[str]:
    """从用户话里抽可与挂念标题匹配的词；含滑动汉字 n-gram，便于「壁纸」「订阅」命中。"""
    t = " ".join((text or "").split()).lower()
    stop = {
        "我", "你", "他", "她", "吗", "呢", "啊", "呀", "吧", "了", "的", "是", "在",
        "有", "没有", "什么", "怎么", "怎样", "这个", "那个", "一下", "现在", "最近",
        "到底", "是不是", "还是", "可以", "先", "别", "请", "一步", "哪一", "卡在",
        "那件", "这件事", "怎样了", "情况",
    }
    out: list[str] = []
    seen: set[str] = set()

    def add(w: str) -> None:
        if len(w) < 2 or w in stop or w in seen:
            return
        seen.add(w)
        out.append(w)

    for p in re.split(r"[\s,，。！？?！、；;:：/|·\-]+", t):
        add(p)
    chars = re.findall(r"[\u4e00-\u9fff]", t)
    for n in (2, 3, 4):
        for i in range(0, max(0, len(chars) - n + 1)):
            add("".join(chars[i : i + n]))
    return out[:48]


def _score_concern(c: dict[str, Any], tokens: list[str]) -> int:
    if not tokens:
        return 0
    blob = " ".join(
        str(c.get(k) or "") for k in ("key", "title", "view", "waiting_for", "to_say", "origin")
    ).lower()
    return sum(1 for t in tokens if t in blob)


async def _add_concerns(
    conn: asyncpg.Connection,
    sealer: Sealer,
    items: list[PackItem],
    *,
    limit: int = 2,
    tokens: list[str] | None = None,
    query_text: str = "",
    reason: str = "active_concern",
) -> None:
    from . import heart
    try:
        # 多取一些再按问句相关性重排，避免永远只塞权重最高的两条无关挂念
        fetch_n = 12
        rows = await heart.pursuing(conn, sealer, limit=fetch_n)
    except Exception as exc:  # noqa: BLE001
        log.info("context_builder concerns degraded: %s", type(exc).__name__)
        return
    if isinstance(rows, dict) and rows.get("unavailable"):
        return
    rows = list(rows or [])
    if tokens is not None:
        rows = [c for c in rows if _concern_matches_scope(c, tokens)]
        q_tokens = tokens
    else:
        q_tokens = _concern_query_tokens(query_text)
        if q_tokens:
            scored = [(_score_concern(c, q_tokens), i, c) for i, c in enumerate(rows)]
            scored.sort(key=lambda x: (-x[0], x[1]))
            # 有正分时优先相关挂念；全 0 分退回 pursuing 原序（分量序）
            if any(s[0] > 0 for s in scored):
                rows = [c for s, _, c in scored if s > 0]
            else:
                rows = [c for _, _, c in scored]
    for c in rows:
        if len(items) >= MAX_ITEMS or limit <= 0:
            break
        key = str(c.get("key") or c.get("id") or "")
        if not key:
            continue
        title = str(c.get("title") or "")
        view = str(c.get("view") or "")
        rel = _score_concern(c, q_tokens) if q_tokens else 0
        items.append(PackItem(
            ref=f"concern:{key}",
            domain="concern",
            on_date=None,
            trust="nijika_hypothesis" if view else "source_extracted",
            completeness="truncated",
            uncertain=True,
            reason="concern_query_match" if rel > 0 else reason,
            excerpt=_clip(f"{title} — {view}" if view else title),
        ))
        limit -= 1


def _append_journal_hits(items: list[PackItem], hits: list[dict[str, Any]], *, limit: int, reason: str, cap: int = MAX_ITEMS) -> None:
    # 自动注入只要可回指 journal: 的原文；observation 无锚点，留给工具检索，避免装成「日记证据」
    ordered = sorted(
        hits,
        key=lambda h: (0 if str(h.get("ref") or "").startswith("journal:") else 1),
    )
    for h in ordered:
        if len(items) >= cap:
            break
        ref = str(h.get("ref") or h.get("id") or "")
        if not ref or any(i.ref == ref for i in items):
            continue
        if ref.startswith("observation:"):
            continue
        items.append(PackItem(
            ref=ref,
            domain="journal",
            on_date=h.get("on_date"),
            trust=str(h.get("trust") or "user_confirmed"),
            completeness=str(h.get("completeness") or "full"),
            uncertain=bool(h.get("uncertain")),
            reason=reason,
            excerpt=_clip(str(h.get("excerpt") or "")),
        ))
        limit -= 1
        if limit <= 0:
            break


async def _add_journals(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Any,
    items: list[PackItem],
    query: str,
    *,
    limit: int = 2,
    use_semantic: bool = True,
    cap: int = MAX_ITEMS,
) -> list[str]:
    """先关键词（快）再语义（慢）；语义超时仍保留关键词命中。"""
    degraded: list[str] = []
    if not query.strip():
        return degraded
    from . import life_recall
    before = sum(1 for i in items if i.domain == "journal")
    try:
        kw = await life_recall.search_journals_keyword(conn, sealer, query, limit=limit)
        _append_journal_hits(items, kw.get("hits") or [], limit=limit, reason="journal_keyword", cap=cap)
    except Exception as exc:  # noqa: BLE001
        degraded.append(f"journal_keyword:{type(exc).__name__}")
        return degraded

    if not use_semantic:
        return degraded

    # 语义单独预算：失败/超时不回滚已写入的关键词结果。
    # 仅当关键词为空时加长预算（间接人生问句常见）；有关键词时保持短补强，不拖长所有闲聊。
    kw_n = sum(1 for i in items if i.domain == "journal") - before
    # 本轮关键词有命中→短补强；整包仍无日记→加长语义
    have_journal = any(i.domain == "journal" for i in items)
    sem_budget = SEMANTIC_BUDGET_SEC if (kw_n > 0 or have_journal) else SEMANTIC_EMPTY_KW_BUDGET_SEC
    try:
        with anyio_fail_after(sem_budget):
            sem = await life_recall.search_journals_semantic(
                conn, sealer, settings, query, limit=limit,
            )
        if sem.get("ok"):
            _append_journal_hits(items, sem.get("hits") or [], limit=limit, reason="journal_semantic", cap=cap)
        elif sem.get("degraded"):
            degraded.append("journal:semantic_unavailable")
    except Exception as exc:  # noqa: BLE001
        degraded.append(f"journal:semantic_timeout_kept_keyword:{type(exc).__name__}")
    return degraded


async def _add_recordings(
    conn: asyncpg.Connection,
    sealer: Sealer,
    items: list[PackItem],
    query: str,
    *,
    limit: int = 2,
) -> list[str]:
    degraded: list[str] = []
    if not query.strip():
        return degraded
    from . import life_recall
    try:
        out = await life_recall.recall_recordings(conn, sealer, query, limit=limit)
    except Exception as exc:  # noqa: BLE001
        degraded.append(f"recording:{type(exc).__name__}")
        return degraded
    for h in (out.get("hits") or [])[:limit]:
        if len(items) >= MAX_ITEMS:
            break
        items.append(PackItem(
            ref=str(h.get("ref") or ""),
            domain="recording",
            on_date=h.get("on_date"),
            trust=str(h.get("trust") or "source_extracted"),
            completeness=str(h.get("completeness") or "truncated"),
            uncertain=bool(h.get("uncertain")),
            reason="recording_recall",
            excerpt=_clip(str(h.get("excerpt") or "")),
            query=query,
        ))
    if out.get("empty_corpus"):
        degraded.append("recording:empty_corpus")
    return degraded


async def _add_portrait_confirmed(
    conn: asyncpg.Connection,
    sealer: Sealer,
    items: list[PackItem],
    today_d: date,
    *,
    limit: int = 1,
) -> None:
    from . import portrait
    try:
        rows = await portrait.listing(conn, sealer, today_d)
    except Exception:  # noqa: BLE001
        return
    confirmed = [p for p in rows if str(p.get("status") or "") in ("confirmed", "accepted", "user_confirmed")]
    for p in confirmed[:limit]:
        if len(items) >= MAX_ITEMS:
            break
        pid = p.get("id")
        items.append(PackItem(
            ref=f"portrait:{pid}",
            domain="portrait",
            on_date=None,
            trust="user_confirmed",
            completeness="full",
            uncertain=False,
            reason="confirmed_portrait",
            excerpt=_clip(f"{p.get('facet') or ''}: {p.get('text') or ''}"),
        ))


_HEART_STOP = frozenset("我你他她的了是在有不也就都和很好想要觉得感觉自己一个什么怎么这个那个可以没有但是因为所以还是如果然后现在真的其实")


def _heart_tokens(text: str) -> list[str]:
    """从他这句话里取两到四个字的片段，用来在他确认过的理解和旧话里找相关的。不调模型。"""
    clean = re.sub(r"[^\u4e00-\u9fffA-Za-z]+", " ", text or "")
    out: list[str] = []
    for chunk in clean.split():
        for n in (4, 3, 2):
            for i in range(0, max(0, len(chunk) - n + 1)):
                tok = chunk[i:i + n]
                if all(ch in _HEART_STOP for ch in tok):
                    continue
                if tok not in out:
                    out.append(tok)
    return out[:120]


async def _add_heart_portrait(conn: asyncpg.Connection, sealer: Sealer, items: list[PackItem], today_d: date,
                              user_text: str, *, limit: int = 3) -> None:
    """他确认过的「她对他的理解」里，和这句话沾边的那几条；一条都不沾边时给最近被印证的两条。"""
    from . import portrait
    try:
        rows = await portrait.listing(conn, sealer, today_d)
    except Exception:  # noqa: BLE001
        return
    confirmed = [p for p in rows if str(p.get("status") or "") == "confirmed"]
    toks = _heart_tokens(user_text)
    scored = sorted(((sum(len(t) for t in toks if t in str(p.get("text") or "")), -i, p) for i, p in enumerate(confirmed)),
                    key=lambda x: (x[0], x[1]), reverse=True)
    picked = [p for sc, _, p in scored if sc > 0][:limit] or [p for _, _, p in scored][:2]
    for p in picked:
        if len(items) >= HEART_MAX_ITEMS:
            break
        items.append(PackItem(ref=f"portrait:{p.get('id')}", domain="portrait", trust="user_confirmed", completeness="full",
                              reason="heart_portrait", excerpt=_clip(f"{p.get('facet_label') or p.get('facet') or ''}：{p.get('text') or ''}")))


async def _add_heart_words(conn: asyncpg.Connection, sealer: Sealer, items: list[PackItem], user_text: str, *, limit: int = 2) -> None:
    """他以前对她说过的、和这句话沾边的原话（最近 30 天的对话）。"""
    toks = [t for t in _heart_tokens(user_text) if len(t) >= 2]
    if not toks:
        return
    try:
        rows = await conn.fetch(
            """SELECT r.id, r.input, r.started_at FROM butler_runs r
               WHERE r.trigger = 'owner' AND r.job IN ('ask','intake','mentor') AND r.started_at > now() - interval '30 days'
               ORDER BY r.id DESC LIMIT 160""")
    except Exception:  # noqa: BLE001
        return
    cur = " ".join((user_text or "").split())
    scored: list[tuple[int, Any, str]] = []
    for r in rows:
        try:
            said = " ".join((sealer.open(r["input"]) or "").split())
        except Exception:  # noqa: BLE001
            continue
        if not said or said == cur or said.startswith("【验收】") or len(said) < 12:
            continue
        sc = sum(len(t) for t in toks if t in said)
        if sc >= 4:
            scored.append((sc, r, said))
    scored.sort(key=lambda x: (-x[0], -x[1]["id"]))
    for _, r, said in scored[:limit]:
        if len(items) >= HEART_MAX_ITEMS:
            break
        items.append(PackItem(ref=f"said:{r['id']}", domain="said", on_date=r["started_at"].date().isoformat(), trust="user_confirmed",
                              completeness="truncated" if len(said) > MAX_EXCERPT else "full", reason="heart_his_words", excerpt=_clip(said)))


def _filter_scoped(items: list[PackItem], chat_scope: dict[str, Any] | None) -> list[PackItem]:
    if not chat_scope:
        return items
    return [i for i in items if i.domain not in _SCOPED_BLOCKED]


async def build_for_user_chat(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    user_text: str,
    settings: Any = None,
    chat_scope: dict[str, Any] | None = None,
    focus_context: dict[str, Any] | None = None,
    trigger: str = "owner",
    today_d: date | None = None,
    mode: str | None = None,
) -> BuildResult:
    """为 user_chat 构建记忆计划（含 excerpt，供 hydrate/inject；入队前会剥掉）。"""
    t0 = time.perf_counter()
    mode_eff = (mode or await get_mode(conn)).strip().lower()
    if mode_eff not in ("off", "shadow", "inject"):
        mode_eff = DEFAULT_MODE
    result = BuildResult(mode=mode_eff)

    if mode_eff == "off":
        result.skipped = "mode_off"
        result.elapsed_ms = int((time.perf_counter() - t0) * 1000)
        return result
    if trigger != "owner":
        result.skipped = "non_owner_trigger"
        result.elapsed_ms = int((time.perf_counter() - t0) * 1000)
        return result

    intent = classify_intent(user_text, chat_scope=chat_scope)
    result.intent = intent
    if intent == "empty":
        # 2026-11-23 Wave G：普通短句也带入助手自己的内心连续性（feel/views/diary），不再只在命中心里话关键词时才给她
        try:
            result.inner = await nijika_inner.brief(conn, sealer)
            if result.inner:
                result.domains_tried.append("inner")
        except Exception as exc:  # noqa: BLE001
            result.degraded.append(f"inner:{type(exc).__name__}")
        if not result.inner:
            result.skipped = "no_personal_signal"
        result.elapsed_ms = int((time.perf_counter() - t0) * 1000)
        return result

    items: list[PackItem] = []
    q = _query_from_text(user_text)
    day = today_d or clock.today()
    scope_tokens = _scope_match_tokens(chat_scope, focus_context) if intent == "scoped" else None

    async def _work() -> None:
        nonlocal items
        if intent == "scoped":
            # 页面专属：禁止全局 pursuing；仅注入与当前对象标题/id 明确相关的 concern
            result.domains_tried.append("concern_scoped")
            if scope_tokens:
                await _add_concerns(
                    conn, sealer, items, limit=2,
                    tokens=scope_tokens, reason="scoped_related_concern",
                )
            else:
                result.skipped = "scoped_no_object_tokens"
            return
        # 非 scoped 本人对话默认带入助手自己的内心状态（不再被关键词门禁隔离）
        result.domains_tried.append("inner")
        try:
            result.inner = await nijika_inner.brief(conn, sealer)
        except Exception as exc:  # noqa: BLE001
            result.degraded.append(f"inner:{type(exc).__name__}")
        if intent == "heart":
            result.domains_tried.extend(["portrait", "said", "journal"])
            await _add_heart_portrait(conn, sealer, items, day, user_text)
            await _add_heart_words(conn, sealer, items, user_text)
            result.degraded.extend(await _add_journals(conn, sealer, settings, items, q, limit=2, use_semantic=True, cap=HEART_MAX_ITEMS))
            # 允许情绪表达与其他业务线索叠加，不因命中 heart 提前丢掉挂念/录音/邮件域
            if _CONCERN_HINT.search(user_text):
                result.domains_tried.append("concern")
                await _add_concerns(conn, sealer, items, limit=2, query_text=user_text)
            if _MEETING_HINT.search(user_text):
                result.domains_tried.append("recording")
                result.degraded.extend(await _add_recordings(conn, sealer, items, user_text[:200], limit=2))
            if _MAIL_HINT.search(user_text):
                result.domains_tried.append("mail")
                result.degraded.append("mail:use_tool")
            return
        if intent in ("lean_concern", "concern", "mixed", "journal", "recording", "mail"):
            result.domains_tried.append("concern")
            await _add_concerns(
                conn, sealer, items,
                limit=2 if intent == "lean_concern" else 1,
                query_text=user_text,
            )
        if intent in ("journal", "mixed"):
            result.domains_tried.append("journal")
            # 人生模式：用词表里真正出现的短词检索（避免「很难坚持」整段在日记里不存在）
            if _LIFE_PATTERN.search(user_text):
                themes = [k for k in _LIFE_KEYWORDS if k in user_text]
                # 短词优先（坚持 优于 很难坚持），提高日记命中率
                themes.sort(key=len)
                for theme in themes:
                    if len([i for i in items if i.domain == "journal"]) >= 2:
                        break
                    result.degraded.extend(
                        await _add_journals(
                            conn, sealer, settings, items, theme,
                            limit=2, use_semantic=False,
                        )
                    )
            result.degraded.extend(
                await _add_journals(conn, sealer, settings, items, q, limit=2, use_semantic=True)
            )
            if intent == "journal" and len(items) < 2:
                await _add_portrait_confirmed(conn, sealer, items, day, limit=1)
        if intent in ("recording", "mixed"):
            result.domains_tried.append("recording")
            result.degraded.extend(await _add_recordings(conn, sealer, items, user_text[:200], limit=2))
        if intent == "mail":
            # 邮件只给挂念级提示，避免把信正文塞进包；细节留给 mail_* / recall
            result.domains_tried.append("mail")
            result.degraded.append("mail:use_tool")
            # 邮件意图下仍可按问句匹配相关挂念（已在上面加过）；不注入信正文

    build_timeout = (
        JOURNAL_BUILD_TIMEOUT_SEC if intent in ("journal", "mixed", "heart") else BUILD_TIMEOUT_SEC
    )
    try:
        with anyio_fail_after(build_timeout):
            await _work()
    except Exception as exc:  # noqa: BLE001
        result.degraded.append(f"timeout_or_error:{type(exc).__name__}")

    items = _filter_scoped(items, chat_scope)
    # 去重 ref
    seen: set[str] = set()
    uniq: list[PackItem] = []
    for it in items:
        if not it.ref or it.ref in seen:
            continue
        seen.add(it.ref)
        uniq.append(it)
    result.items = uniq[:HEART_MAX_ITEMS if intent == "heart" else MAX_ITEMS]
    result.elapsed_ms = int((time.perf_counter() - t0) * 1000)
    return result


def anyio_fail_after(seconds: float):
    """本地超时上下文；anyio 不可用时退化为空上下文。"""
    try:
        import anyio
        return anyio.fail_after(seconds)
    except Exception:  # noqa: BLE001
        from contextlib import nullcontext
        return nullcontext()


async def record_run(conn: asyncpg.Connection, result: BuildResult) -> None:
    """settings 只写 meta，无正文。"""
    await _set(conn, LAST_RUN_KEY, json.dumps(result.meta(), ensure_ascii=False, separators=(",", ":"))[:2000])


def _pack_has_payload(pack: Any) -> bool:
    if not isinstance(pack, dict):
        return False
    return bool(pack.get("items") or pack.get("lane") == "heart" or pack.get("inner"))


def seal_inject_pack(sealer: Sealer, pack: dict[str, Any] | None) -> str | None:
    """把可注入包封成密文，可进 inbox；认领时再解。"""
    if not _pack_has_payload(pack):
        return None
    try:
        return sealer.seal(json.dumps(pack, ensure_ascii=False))
    except Exception:  # noqa: BLE001
        return None


def open_inject_pack(sealer: Sealer, sealed: str | None) -> dict[str, Any] | None:
    if not sealed or not isinstance(sealed, str):
        return None
    try:
        raw = sealer.open(sealed)
        data = json.loads(raw)
        return data if _pack_has_payload(data) else None
    except Exception:  # noqa: BLE001
        return None


def format_memory_pack_block(pack: dict[str, Any] | None) -> str:
    """供 agent_host_15 Hermes format_turn_prompt 使用的纯函数。"""
    if not _pack_has_payload(pack):
        return ""
    assert isinstance(pack, dict)
    items = pack.get("items") if isinstance(pack.get("items"), list) else []
    is_heart = str(pack.get("lane") or "") == "heart"
    lines: list[str] = []
    if items:
        lines.extend([
            "【本轮相关记忆（箱庭已按相关性挑选；摘要、证据和推测已分开标出）】",
            "这些摘录就是这一轮已经拿到的证据。够回答时直接说，需要核对原文时再按需调工具。",
        ])
        if any(
            bool(it.get("uncertain")) or str(it.get("completeness") or "") == "truncated"
            for it in items
            if isinstance(it, dict)
        ):
            lines.append("标了截断或不确定的，可用 hakoniwa_nijika_recall 核对原文。")
        note = str(pack.get("note") or "").strip()
        if note:
            lines.append(note)
        cap = HEART_MAX_ITEMS if is_heart else MAX_ITEMS
        for it in items[:cap]:
            if not isinstance(it, dict):
                continue
            trust = str(it.get("trust") or "?")
            ref = str(it.get("ref") or "")
            day = str(it.get("on_date") or "")
            comp = str(it.get("completeness") or "")
            unc = " · 不确定需核原文" if it.get("uncertain") else ""
            lines.append(f"- [{trust}] {ref}" + (f" · {day}" if day else "") + f" · {comp}{unc}")
            excerpt = str(it.get("excerpt") or "").strip()
            if excerpt:
                lines.append(f"  {excerpt}")
    inner = pack.get("inner") if isinstance(pack.get("inner"), dict) else {}
    mine: list[str] = []
    feel = inner.get("feel") if isinstance(inner.get("feel"), dict) else None
    if feel and str(feel.get("text") or "").strip():
        mine.append(f"- 你这会儿的心情：{str(feel['text']).strip()}")
    for v in (inner.get("views") or [])[:12]:
        if isinstance(v, dict) and str(v.get("text") or "").strip():
            mine.append(f"- 你对他的看法（{str(v.get('about') or '').strip()}）：{str(v['text']).strip()}")
    for d in (inner.get("diary") or [])[:2]:
        if isinstance(d, dict) and str(d.get("text") or "").strip():
            mine.append(f"- 你的日记（{str(d.get('at') or '')[:10]}）：{str(d['text']).strip()}")
    if mine:
        lines.append("【你自己的（你的心情、你的看法、你写过的日记）】")
        lines.extend(mine)
    return "\n".join(lines)


# 明文包不得进 inbox；密文包可进，认领后解出 memory_pack
STRIP_FROM_INBOX = ("memory_pack",)
