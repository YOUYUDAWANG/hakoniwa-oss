"""近期滚动热观察记忆（Observational Memory，2026-11-26 架构统一瘦身版）。

职责纯粹且单一（与年轮公共真相、portrait 画像、native_memory 长期叙事检索零重叠）：
- 主对话按游标增量采集近期的「本人完结对话 + 非聊天个人日记」，维护 36 行热流滚动窗口与 KV 前缀冻结；
- 观察流不拷贝画像；本人主对话在桥接认领时按当轮话题读取最新已确认条目；
- 不再排除/截断拼装伪「长期反思区」（跨年脉络由 native_memory 年度摘要与《给虹夏的速写》权威负责）；
- 排除 daytalk 自动整理的聊天日记（避免同段对话在 butler_runs / daytalk 日记 / portrait.block 三重注入）；
- 受限页面话题（chat_scope）严守隐私隔离，绝不注入全局个人观察或内心，仅匹配当前页面对象挂念；
- nijika_inbox 只存密文包与无正文元数据，认领时才解密。
"""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import math
from functools import lru_cache
import unicodedata

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import asyncpg

from . import books_runtime_adapter, chat_main, clock, cognition_retrieval, confirm_cards, daytalk, feedback, heart, http_core, music_runtime_adapter, nijika_inner, portrait, say
from .seal import SealError, Sealer, normalize_search_terms
from .serial_refs import SEASON_EPISODE, serial_groups

log = logging.getLogger("hakoniwa.context_builder")

MODE_KEY = "context_builder.mode"  # off | shadow | inject
LAST_RUN_KEY = "context_builder.last_run"
OM_CHAT_CURSOR_KEY = "context_builder.om_chat_cursor"
DEFAULT_MODE = "inject"

MAX_ITEMS = 10
HEART_MAX_ITEMS = 10
MAX_EXCERPT = 1200
OBSERVATION_MAX_LINES = 36

_SCOPED_BLOCKED = frozenset({"journal", "health", "gps", "recording", "mail", "observation"})
_CINEMA_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SONG_ID_RE = re.compile(r"^(?:[A-Za-z0-9_\-.]{1,96}|online:[a-z0-9_-]{2,24}:[A-Za-z0-9_\-.|=]{1,120})$")
_HEART_STOP = frozenset("的了是在有和就都而及与着或把被让给向从到对为以于吗呢吧啊呀哦嗯哈嘿唉唔，。！？、；：""''（）()[]【】…—-·~ ")
_STOP_WORDS = {
    "我", "你", "他", "她", "吗", "呢", "啊", "呀", "吧", "了", "的", "是", "在",
    "有", "没有", "什么", "怎么", "怎样", "这个", "那个", "一下", "现在", "最近",
    "到底", "是不是", "还是", "可以", "先", "别", "请", "一步", "哪一", "卡在",
    "那件", "这件事", "怎样了", "情况",
}
STRIP_FROM_INBOX = ("memory_pack",)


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
    evidence_refs: list[str] = field(default_factory=list)
    counter_examples: list[str] = field(default_factory=list)
    uncertainty_note: str = ""

    def plan_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "ref": self.ref, "domain": self.domain, "on_date": self.on_date,
            "trust": self.trust, "completeness": self.completeness,
            "uncertain": self.uncertain, "reason": self.reason,
        }
        if self.evidence_refs:
            d["evidence_refs"] = list(self.evidence_refs[:6])
        if self.counter_examples:
            d["has_counter_example"] = True
        return d

    def inject_dict(self) -> dict[str, Any]:
        d = self.plan_dict()
        d.pop("has_counter_example", None)
        d["excerpt"] = (self.excerpt or "")[:MAX_EXCERPT]
        if self.evidence_refs:
            d["evidence_refs"] = list(self.evidence_refs[:6])
        if self.counter_examples:
            d["counter_examples"] = [c[:160] for c in self.counter_examples[:3]]
        if self.uncertainty_note:
            d["uncertainty_note"] = self.uncertainty_note[:200]
        return d


@dataclass
class BuildResult:
    mode: str
    items: list[PackItem] = field(default_factory=list)
    observations: list[str] = field(default_factory=list)
    reflections: list[str] = field(default_factory=list)
    om_epoch: int = 1
    elapsed_ms: int = 0
    skipped: str = ""
    degraded: list[str] = field(default_factory=list)
    domains_tried: list[str] = field(default_factory=list)
    intent: str = "observational"
    inner: dict[str, Any] = field(default_factory=dict)
    heart_accompany: bool = False
    note: str = ""

    def meta(self) -> dict[str, Any]:
        return {
            "mode": self.mode, "elapsed_ms": self.elapsed_ms,
            "item_count": len(self.items), "obs_count": len(self.observations),
            "om_epoch": self.om_epoch, "refs": [i.ref for i in self.items],
            "domains": self.domains_tried, "skipped": self.skipped or None,
            "degraded": self.degraded[:6] or None, "intent": self.intent,
            **({"heart_accompany": True} if self.heart_accompany else {}),
        }

    def plan(self) -> dict[str, Any]:
        return {
            "mode": self.mode, "intent": self.intent, "om_epoch": self.om_epoch,
            "obs_count": len(self.observations), "items": [i.plan_dict() for i in self.items],
            "elapsed_ms": self.elapsed_ms, "skipped": self.skipped or None,
            **({"heart_accompany": True} if self.heart_accompany else {}),
        }

    def pack_for_inject(self) -> dict[str, Any] | None:
        if self.mode != "inject":
            return None
        inj_items = [i.inject_dict() for i in self.items if i.excerpt or i.domain == "concern"]
        if not self.observations and not self.reflections and not inj_items and not self.inner and not self.heart_accompany:
            return None
        out: dict[str, Any] = {"version": 2, "lane": self.intent}
        if self.heart_accompany:
            out["heart_accompany"] = True
        if self.note:
            out["note"] = self.note
        if self.observations or self.reflections:
            out["om_epoch"] = self.om_epoch
            out["reflections"] = list(self.reflections)
            out["observations"] = list(self.observations)
        if inj_items:
            out["items"] = inj_items
        if self.inner:
            out["inner"] = self.inner
        return out


def _clip(s: str, n: int = 220) -> str:
    t = " ".join((s or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


def _query_from_text(text: str, *, max_len: int = 48) -> str:
    t = " ".join((text or "").split())
    t = re.sub(r"^(那个|请问|帮我|我想|能不能)\s*", "", t)
    t = re.sub(r"(上次|那次|那通|记得|我以前|日记里|写过|我们|怎么说的|怎样了|怎么样|还在|吗|呢|啊|呀|[？?！!。．…]+)", " ", t)
    t = " ".join(t.split())
    return (t or " ".join((text or "").split()))[:max_len]


_OPEN_TIMING_RE = re.compile(
    r"(?:今天|今晚|这周|周末|接下来|手头|最近).{0,8}(?:先弄哪|先做哪|有什么要紧|有什么落下|还有什么没|还有啥没|忙什么|理理|盘点|安排哪件)"
)


def _is_open_timing_window(text: str) -> bool:
    return bool(_OPEN_TIMING_RE.search((text or "").strip()))


def _concern_evidence_refs(c: dict[str, Any]) -> list[str]:
    evs: list[str] = []
    raw_ev = c.get("evidence")
    if isinstance(raw_ev, list):
        for e in raw_ev:
            if isinstance(e, dict) and e.get("ref"):
                evs.append(f"{e.get('kind') or 'ev'}:{e['ref']}" if e.get("kind") and ":" not in str(e["ref"]) else str(e["ref"]))
            elif isinstance(e, str) and e.strip():
                evs.append(e.strip())
    if not evs and c.get("key"):
        evs.append(f"concern:{c['key']}")
    return evs[:4]


def _concern_query_tokens(text: str) -> list[str]:
    return [t for t in normalize_search_terms(text) if len(t) >= 2 and t not in _STOP_WORDS]


def _score_concern(c: dict[str, Any], tokens: list[str]) -> int:
    subject = f"{c.get('key') or ''} {c.get('title') or ''}".lower()
    base = sum(t in subject for t in tokens)
    if base > 0:
        return base
    waiting_toks = set(normalize_search_terms(str(c.get("waiting_for") or "")))
    return sum(1 for t in tokens if len(t) >= 3 and t in waiting_toks)


def _serial_conflicts(query, names, targets):
    """每次指名单独比较，不能跨作品、跨两次指名拼出不存在的季集。"""
    if not targets or not names:
        return set()
    pattern = r"《([^《》]+)》|" + "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    mentions = list(re.finditer(pattern, query))
    requested = {}
    for i, mention in enumerate(mentions):
        name = (mention[1] or mention[0]).strip()
        if name in names:
            end = mentions[i + 1].start() if i + 1 < len(mentions) else len(query)
            requested.setdefault(name, []).extend(serial_groups(query[mention.end():end]))
    return {
        key for key, (name, groups) in targets.items()
        if requested.get(name) and all(
            any(values and refs[unit] and values.isdisjoint(refs[unit]) for unit, values in target.items())
            for refs in requested[name] for target in groups
        )
    }


def _named_concern_matches(text: str, titles: dict[str, str]) -> dict[str, bool] | None:
    """完整指名优先于共用词片。None 沿用普通相关性；否则只允许映射里的挂念，值标注同名歧义。"""
    def norm(value):
        return " ".join(unicodedata.normalize("NFKC", value).casefold().split())

    def quotes(value):
        return {m.strip() for m in re.findall(r"《([^《》]+)》", value) if m.strip()}

    def ordinal(rest):
        size = 0
        while size < len(rest) and rest[size].isnumeric():
            size += 1
        raw = rest[:size]
        # 普通批次的复合写法不拆字猜值；季集另用共享的 serial_refs。
        if raw.isdecimal():
            return "".join(str(unicodedata.decimal(ch)) for ch in raw)
        if len(raw) == 1 and (value := unicodedata.numeric(raw)).is_integer():
            return str(int(value))
        return raw

    query = norm(text)
    labels = {k: norm(t) for k, t in titles.items()}
    marked = {key: quotes(title) for key, title in labels.items()}
    conflicting = set()
    numbered = {}
    ordinal_query = re.sub(r"《([^《》]+)》", r"\1", query)
    for key, title in labels.items():
        if key.startswith("cinema:") and not marked[key]:
            # 在已有放映厅标签内识别其它成对引号；普通任务中的引语不是作品名。
            match = re.match(r'『([^『』]+)』|「([^「」]+)」|"([^"]+)"|“([^“”]+)”', title)
            if match and match[match.lastindex].strip():
                marked[key] = {match[match.lastindex].strip()}
        # 老挂念的名称和序号也可能连写。共同序号不是身份证据；同名不同批也不能互借。
        head, _, rest = title.partition("第")
        name = re.sub(r"《([^《》]+)》", r"\1", head).strip()
        number = ordinal(rest)
        label = next(iter(marked[key])) if len(marked[key]) == 1 else ""
        if number and len(name) >= 2 and not marked[key]:
            label = name
            marked[key] = {name, title, name + "第" + rest}
        elif not marked[key] and (pair := SEASON_EPISODE.search(title)):
            prefix = title[:pair.start()].strip()
            if len(prefix) >= 2:
                label = prefix
                marked[key] = {label, title}
        if not label:
            continue
        target = serial_groups(re.sub(r"《[^《》]+》", "", title))
        if any(target[0].values()):
            numbered[key] = (label, target)
        elif number and name == label:
            asked = {ordinal(ordinal_query[m.end():]) for m in re.finditer(re.escape(name) + r"\s*第", ordinal_query)}
            if asked - {""} and number not in asked:
                conflicting.add(key)
    wanted = quotes(query)
    # 同一分句内的修饰语不另立对象；其它分句完整点名的任务仍应保留。
    plain = query
    if wanted:
        clauses = re.split(r"[,。;!?、\n]", re.sub(r"《[^《》]+》", "《》", unicodedata.normalize("NFKC", text)))
        plain = norm(" ".join(c for c in clauses if "《》" not in c))
    known = {name for k, title in labels.items() for name in marked[k] or {title} if len(name) >= 2}

    # 有放映厅标签且末段是年份时，也允许用前面的完整名称。
    # 不能把多词标题的首词、或前置动作当成对象。
    for key, title in labels.items():
        if key.startswith("cinema:") and not marked[key]:
            head, _, tail = title.rpartition(" ")
            if len(head) >= 2 and re.fullmatch(r"\d{4}|\(\d{4}\)", tail):
                known.add(head)

    def name_pattern(name):
        left = r"(?<![a-z0-9_])" if name[0].isascii() and name[0].isalnum() else ""
        right = r"(?![a-z0-9_])" if name[-1].isascii() and name[-1].isalnum() else ""
        return re.compile(left + re.escape(name) + right)

    # 同一处从长名；短名在句中另有一次独立出现时仍算点名。先按起点、再按终点倒序。
    spans = sorted((m.start(), -m.end(), name) for name in known for m in name_pattern(name).finditer(plain))
    covered = 0
    for _, neg_end, name in spans:
        if -neg_end > covered:
            wanted.add(name)
            covered = -neg_end
    if not wanted:
        # 问句没有命中已知名称，不等于没有换作品。带作品名或放映厅对象的挂念
        # 不能只凭一段共用动作、编号或等待内容召回。普通受托仍按原相关性挑选。
        bound = {k for k in labels if marked[k] or k.startswith("cinema:")}
        if not bound:
            return None
        # 若两项只共享同一尾注，该尾注也不能替另一个无标签的标题作证。
        tails = {labels[k].rsplit(" ", 1)[-1] for k in bound if " " in labels[k]}
        ordinary = {}
        for key, title in labels.items():
            if key in bound:
                continue
            head, sep, tail = title.rpartition(" ")
            if sep and tail in tails and not name_pattern(head).search(plain):
                continue
            ordinary[key] = False
        return ordinary
    conflicting.update(_serial_conflicts(query, wanted, numbered))
    matches = {}
    for name in wanted:
        # 无书名号的挂念可以在片名旁写进度，但「月痕」不等于「月痕续篇」。
        whole = re.compile(re.escape(name) + r"(?!\w)")
        group = [k for k, title in labels.items()
                 if k not in conflicting and (name in marked[k] if marked[k] else whole.match(title))]
        for key in group:
            matches[key] = matches.get(key, False) or len(group) > 1
    return matches


def _cinema_object(scope: dict[str, Any] | None) -> str:
    if isinstance(scope, dict) and str(scope.get("area") or "").strip().lower() == "cinema":
        return str(scope.get("object") or "").strip()
    return ""


def _different_page_object(scope, key):
    """只否决同域显式异号；不是对象键的普通挂念仍走原相关性。"""
    area = str((scope or {}).get("area") or "").strip().lower()
    obj = str((scope or {}).get("object") or "").strip()
    source, _, other = str(key or "").partition(":")
    if not obj or source != area or obj == other:
        return False
    return ((area == "books" and other.isdigit())
            or (area == "music" and bool(_SONG_ID_RE.fullmatch(other))))


def _scope_match_tokens(chat_scope: dict[str, Any] | None, focus_context: dict[str, Any] | None) -> list[str]:
    tokens: list[str] = []
    seen: set[str] = set()
    for src in (chat_scope or {}, focus_context or {}):
        if not isinstance(src, dict):
            continue
        for k in ("area", "object", "id", "title", "subtitle", "kind", "key"):
            raw = str(src.get(k) or "").strip().lower()
            for part in [raw, *re.split(r"[\s/·\-_|:：]+", raw)]:
                if len(part) >= 2 and part not in seen:
                    seen.add(part)
                    tokens.append(part)
    return tokens


async def get_mode(conn: asyncpg.Connection) -> str:
    raw = (await conn.fetchval("SELECT value FROM settings WHERE key=$1", MODE_KEY) or "").strip().lower()
    return raw if raw in ("off", "shadow", "inject") else DEFAULT_MODE


async def set_mode(conn: asyncpg.Connection, mode: str, who: str = "context_builder") -> str:
    m = (mode or "").strip().lower()
    if m not in ("off", "shadow", "inject"):
        raise ValueError("mode 只能是 off / shadow / inject")
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
           ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
        MODE_KEY, m, who,
    )
    return m


async def record_run(conn: asyncpg.Connection, result: BuildResult) -> None:
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'context_builder')
           ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()""",
        LAST_RUN_KEY, json.dumps(result.meta(), ensure_ascii=False, separators=(",", ":"))[:2000],
    )


async def status(conn: asyncpg.Connection) -> dict[str, Any]:
    raw = await conn.fetchval("SELECT value FROM settings WHERE key=$1", LAST_RUN_KEY) or ""
    try:
        last = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        last = {"parse_error": True}
    return {"mode": await get_mode(conn), "last_run": last, "default": DEFAULT_MODE, "engine": "observational_memory"}

def _open_list(sealer: Sealer, raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        val = json.loads(sealer.open(raw))
        return [str(x) for x in val if isinstance(x, str) and x.strip()] if isinstance(val, list) else []
    except Exception:  # noqa: BLE001
        return []


def _seal_list(sealer: Sealer, lines: list[str]) -> str:
    return sealer.seal(json.dumps(lines, ensure_ascii=False)) if lines else ""


async def _ensure_om_row(conn: asyncpg.Connection) -> bool:
    if not await conn.fetchval("SELECT to_regclass('public.observational_memory') IS NOT NULL"):
        return False
    await conn.execute("INSERT INTO observational_memory (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
    return True


def _open_msg_parts(sealer: Sealer, raw: str | None) -> list[dict[str, Any]]:
    if not raw:
        return []
    try:
        val = json.loads(sealer.open(raw))
        return [p for p in val if isinstance(p, dict)] if isinstance(val, list) else []
    except Exception:  # noqa: BLE001
        return []


def _plain_msg_text(parts: list[dict[str, Any]]) -> str:
    out: list[str] = []
    for p in parts:
        kind = p.get("type")
        if kind == "text":
            t = str(p.get("text") or "").strip()
            if t:
                out.append(t)
        elif kind == "image":
            out.append(f"[图片] {p.get('name') or ''}".strip())
        elif kind == "file":
            out.append(f"[附件] {p.get('name') or ''}".strip())
        elif kind == "secret_sent":
            out.append(f"[安全递交] {p.get('label') or p.get('name') or '敏感内容'}".strip())
    return "\n".join(out).strip()


async def _resolve_chat_cursor(conn: asyncpg.Connection, db_last_run: int) -> tuple[int, bool]:
    """解析 chat_messages 增量游标；首次从旧版 last_run_id 升级或外部重置时平滑映射对应消息水位线。"""
    raw = await conn.fetchval("SELECT value FROM settings WHERE key = $1", OM_CHAT_CURSOR_KEY)
    if raw:
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict) and int(obj.get("anchor_run_id") or 0) == db_last_run:
                return int(obj.get("last_message_id") or 0), True
        except Exception:  # noqa: BLE001
            pass
    if db_last_run <= 0:
        return 0, False
    mapped = await conn.fetchval(
        "SELECT coalesce(max(id), 0) FROM chat_messages WHERE run_id IS NOT NULL AND run_id <= $1",
        db_last_run,
    )
    return int(mapped or 0), False


async def _probe_active_threads(conn: asyncpg.Connection, sealer: Sealer, thread_ids: set[int]) -> set[int]:
    if not thread_ids:
        return set()
    tids = list(thread_ids)
    bad: set[int] = set()
    for r in await conn.fetch("SELECT id, title FROM chat_threads WHERE id = ANY($1::bigint[]) AND title <> ''", tids):
        if daytalk.is_probe_label(sealer.open(r["title"])):
            bad.add(int(r["id"]))
    rem = [t for t in tids if t not in bad]
    if rem:
        for r in await conn.fetch(
            """SELECT DISTINCT ON (thread_id) thread_id, parts
               FROM chat_messages
               WHERE thread_id = ANY($1::bigint[]) AND role = 'user'
               ORDER BY thread_id, id ASC""",
            rem,
        ):
            txt = _plain_msg_text(_open_msg_parts(sealer, r["parts"]))
            if txt and daytalk.is_probe(txt):
                bad.add(int(r["thread_id"]))
    return bad


async def observe_incremental(conn: asyncpg.Connection, sealer: Sealer, today_d: date | None = None) -> dict[str, Any]:
    """后台 Observer：沿 chat_messages 当前活跃主分支链与个人日记按游标增量采集，维护纯粹滑动热观察窗口。"""
    del today_d
    if not await _ensure_om_row(conn):
        return {"ok": False, "skipped": "no_table"}
    async with conn.transaction():
        om = await conn.fetchrow("SELECT * FROM observational_memory WHERE id = 1 FOR UPDATE")
        assert om is not None
        epoch = int(om["epoch"] or 1)
        observations = _open_list(sealer, om["observations_sealed"])
        orig_last_run = int(om["last_run_id"] or 0)
        last_run = orig_last_run
        last_jr = int(om["last_journal_id"] or 0)
        has_legacy_reflections = bool(om["reflections_sealed"])
        orig_msg_cursor, had_cursor_setting = await _resolve_chat_cursor(conn, orig_last_run)
        last_msg_id = orig_msg_cursor

        new_lines: list[str] = []

        # 1. 新个人日记摘录（排除 daytalk 聊天生成日记，冷启动/落后过多时一步对齐最近窗口防反复顶翻 epoch）
        jr_rows = await conn.fetch(
            """SELECT * FROM (
                   SELECT id, on_date, body
                   FROM journal
                   WHERE id > $1 AND COALESCE(source, '') <> $2
                   ORDER BY id DESC LIMIT 20
               ) sub ORDER BY id ASC""",
            last_jr,
            daytalk.SOURCE,
        )
        for r in jr_rows:
            last_jr = max(last_jr, int(r["id"]))
            body = _clip(sealer.open(r["body"]) if r["body"] else "", 200)
            if body and not daytalk.is_probe(body):
                d_str = r["on_date"].isoformat() if r["on_date"] else ""
                new_lines.append(f"[{d_str} · 日记] {body}")

        # 2. 沿 chat_messages 当前活跃主分支链增量提取（天然含 steer 插话与虹夏主动发话，天然排除重生成废弃分支）。
        #    若游标之后存在在途（30 分钟内 streaming）的非探针活跃主链回复，水位线停在其最小 id 之前，防止跨线程先完结消息越过在途回复造成游标空洞。
        streaming_rows = await conn.fetch(
            """WITH RECURSIVE leaves AS (
                   SELECT DISTINCT ON (thread_id) id
                   FROM chat_messages
                   ORDER BY thread_id, id DESC
               ),
               active_chain AS (
                   SELECT m.id, m.thread_id, m.parent_id, m.role, m.speaker, m.status, m.created_at
                   FROM chat_messages m
                   JOIN leaves l ON l.id = m.id
                   UNION ALL
                   SELECT p.id, p.thread_id, p.parent_id, p.role, p.speaker, p.status, p.created_at
                   FROM chat_messages p
                   JOIN active_chain c ON p.id = c.parent_id
               )
               SELECT id, thread_id
               FROM active_chain
               WHERE id > $1 AND role = 'assistant' AND speaker = 'nijika'
                 AND status = 'streaming' AND created_at > now() - interval '30 minutes'""",
            last_msg_id,
        )
        min_streaming_id: int | None = None
        if streaming_rows:
            s_probes = await _probe_active_threads(
                conn, sealer, {int(r["thread_id"]) for r in streaming_rows}
            )
            live_ids = [int(r["id"]) for r in streaming_rows if int(r["thread_id"]) not in s_probes]
            if live_ids:
                min_streaming_id = min(live_ids)

        msg_rows = await conn.fetch(
            """WITH RECURSIVE leaves AS (
                   SELECT DISTINCT ON (thread_id) id
                   FROM chat_messages
                   ORDER BY thread_id, id DESC
               ),
               active_chain AS (
                   SELECT m.id, m.thread_id, m.parent_id, m.role, m.speaker, m.status, m.parts, m.run_id,
                          m.created_at, m.finished_at
                   FROM chat_messages m
                   JOIN leaves l ON l.id = m.id
                   UNION ALL
                   SELECT p.id, p.thread_id, p.parent_id, p.role, p.speaker, p.status, p.parts, p.run_id,
                          p.created_at, p.finished_at
                   FROM chat_messages p
                   JOIN active_chain c ON p.id = c.parent_id
               )
               SELECT * FROM (
                   SELECT ac.id, ac.thread_id, ac.parent_id, ac.parts, ac.run_id,
                          COALESCE(ac.finished_at, ac.created_at) AS msg_at,
                          u.role AS parent_role, u.parts AS parent_parts,
                          br.request_context, t.pin_key AS thread_pin_key
                   FROM active_chain ac
                   LEFT JOIN chat_messages u ON u.id = ac.parent_id
                   LEFT JOIN butler_runs br ON br.id = ac.run_id
                   LEFT JOIN chat_threads t ON t.id = ac.thread_id
                   WHERE ac.id > $1
                     AND ($2::bigint IS NULL OR ac.id < $2)
                     AND ac.role = 'assistant'
                     AND ac.speaker = 'nijika'
                     AND ac.status = 'done'
                   ORDER BY ac.id DESC LIMIT 24
               ) sub ORDER BY id ASC""",
            last_msg_id,
            min_streaming_id,
        )
        probe_threads = await _probe_active_threads(
            conn, sealer, {int(r["thread_id"]) for r in msg_rows}
        )
        for r in msg_rows:
            mid = int(r["id"])
            last_msg_id = max(last_msg_id, mid)
            if r["run_id"] is not None:
                last_run = max(last_run, int(r["run_id"]))
            tid = int(r["thread_id"])
            if tid in probe_threads:
                continue
            req_ctx: dict[str, Any] = {}
            raw_rctx = r.get("request_context")
            if raw_rctx:
                try:
                    parsed_rctx = json.loads(sealer.open(raw_rctx))
                    if isinstance(parsed_rctx, dict):
                        req_ctx = parsed_rctx
                except Exception:  # noqa: BLE001
                    req_ctx = {}
            if (
                str(req_ctx.get("scope") or "").strip().lower() == "work"
                or bool(req_ctx.get("no_observe"))
                or bool(req_ctx.get("sensitive"))
            ):
                if bool(req_ctx.get("no_observe")) and r.get("thread_pin_key") != chat_main.MAIN_PIN_KEY:
                    probe_threads.add(tid)
                continue

            a_parts = _open_msg_parts(sealer, r["parts"])
            steers = [
                str(p.get("text") or "").strip()
                for p in a_parts
                if p.get("type") == "steer" and str(p.get("text") or "").strip()
            ]
            a_text = "\n".join(
                str(p.get("text") or "").strip()
                for p in a_parts
                if p.get("type") == "text" and str(p.get("text") or "").strip()
            ).strip()
            d_str = r["msg_at"].date().isoformat() if r["msg_at"] else ""

            if r["parent_role"] == "user":
                u_text = _plain_msg_text(_open_msg_parts(sealer, r["parent_parts"]))
                if (
                    (u_text and daytalk.is_probe(u_text))
                    or any(daytalk.is_probe(s) for s in steers)
                    or (a_text and daytalk.is_probe(a_text))
                ):
                    probe_threads.add(tid)
                    continue
                if not steers and len(u_text) <= 2:
                    continue
                steer_note = f"（中途补充：「{_clip('；'.join(steers), 120)}」）" if steers else ""
                u_label = (
                    f"他说「{_clip(u_text, 140)}」{steer_note}"
                    if u_text
                    else f"他补充「{_clip('；'.join(steers), 140)}」"
                )
                # 只记录他提到的客观事实与补充，不再把助手旧回复原文写进观察记忆充当风格少样本
                new_lines.append(f"[{d_str} · 对话] {u_label}")
            else:
                if not a_text:
                    continue
                if daytalk.is_probe(a_text):
                    probe_threads.add(tid)
                    continue
                new_lines.append(f"[{d_str} · 已跟进] {_clip(a_text, 160)}")

        cursor_moved = (
            last_msg_id != orig_msg_cursor
            or last_run != orig_last_run
            or last_jr != int(om["last_journal_id"] or 0)
            or (not had_cursor_setting and (orig_last_run > 0 or last_msg_id > 0))
        )
        changed = bool(new_lines) or has_legacy_reflections or cursor_moved
        if not changed:
            return {"ok": True, "appended": 0, "epoch": epoch}

        observations.extend(new_lines)
        if len(observations) > OBSERVATION_MAX_LINES:
            observations = observations[-OBSERVATION_MAX_LINES:]
            epoch += 1
        elif has_legacy_reflections:
            epoch += 1

        await conn.execute(
            """UPDATE observational_memory
               SET epoch = $1, reflections_sealed = '', observations_sealed = $2,
                   last_run_id = $3, last_journal_id = $4, updated_at = now()
               WHERE id = 1""",
            epoch, _seal_list(sealer, observations), last_run, last_jr,
        )
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'context_builder')
               ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""",
            OM_CHAT_CURSOR_KEY,
            json.dumps({"last_message_id": last_msg_id, "anchor_run_id": last_run}, separators=(",", ":")),
        )
        return {"ok": True, "appended": len(new_lines), "epoch": epoch, "obs_count": len(observations)}


async def observe_tick(pool: asyncpg.Pool, sealer: Sealer, today_d: date | None = None) -> dict[str, Any]:
    async with pool.acquire() as conn:
        return await observe_incremental(conn, sealer, today_d)


async def build_for_user_chat(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    user_text: str,
    settings: Any = None,
    chat_scope: dict[str, Any] | None = None,
    focus_context: dict[str, Any] | None = None,
    scope: str = "",
    trigger: str = "owner",
    today_d: date | None = None,
    mode: str | None = None,
) -> BuildResult:
    use_retrieval_v2 = cognition_retrieval.retrieval_v2_enabled(settings)
    t0 = time.perf_counter()
    eff_mode = (mode or await get_mode(conn)).strip().lower()
    if eff_mode == "off":
        return BuildResult(mode="off", skipped="mode_off")
    if trigger != "owner":
        return BuildResult(mode=eff_mode, skipped="non_owner_trigger")

    # 1. 页面受限话题（chat_scope）或工作隔离场景（scope='work'）：严守隐私分舱边界，不读全局潜意识观察、日记或内心，只配当前场景相关挂念
    work_isolated = str(scope or "").strip().lower() == "work"
    if chat_scope or work_isolated:
        res = BuildResult(mode=eff_mode, intent="work_scoped" if work_isolated and not chat_scope else "scoped", domains_tried=["concern"])
        # 放映厅以对象为界。不能用 area、片名、编号片段去遍历其它片子的挂念。
        scope_toks = [] if work_isolated or _cinema_object(chat_scope) else _scope_match_tokens(chat_scope, focus_context)
        if scope_toks:
            try:
                rows = await heart.pursuing(conn, sealer, limit=12)
                if isinstance(rows, list):
                    for c in rows:
                        if not _different_page_object(chat_scope, c.get("key")) and _score_concern(c, scope_toks):
                            res.items.append(PackItem(
                                ref=f"concern:{c.get('key')}", domain="concern",
                                trust="nijika_hypothesis", reason="scoped_related",
                                excerpt=_clip(f"{c.get('title') or ''}：{c.get('view') or ''}".strip("："), 240),
                            ))
                            if len(res.items) >= 3:
                                break
            except Exception as exc:  # noqa: BLE001
                res.degraded.append(f"scoped_concern:{type(exc).__name__}")
        if not work_isolated and isinstance(chat_scope, dict):
            domain = {"books": "reading", "music": "music"}.get(str(chat_scope.get("area") or "").strip().lower())
            if domain:
                res.domains_tried.append(domain)  # 认领时才取最新证据，不把旧原话带进队列。
        res.elapsed_ms = int((time.perf_counter() - t0) * 1000)
        return res

    # 2. 主对话 / 常规本人会话：O(1) 纯只读潜意识观察日志（生产行已就绪时零写锁，仅空库首次冷启初始化一次）+ 当前内心状态 + 问句高相关挂念
    res = BuildResult(mode=eff_mode, intent="observational", domains_tried=["observational", "inner", "concern"])
    try:
        om = await conn.fetchrow("SELECT * FROM observational_memory WHERE id = 1")
    except asyncpg.UndefinedTableError:
        om = None
    else:
        if om is None and await _ensure_om_row(conn):
            om = await conn.fetchrow("SELECT * FROM observational_memory WHERE id = 1")
    if om is not None and int(om["last_run_id"] or 0) == 0 and int(om["last_journal_id"] or 0) == 0:
        await observe_incremental(conn, sealer, today_d or clock.today())
        om = await conn.fetchrow("SELECT * FROM observational_memory WHERE id = 1")
    if om is not None:
        res.om_epoch = int(om["epoch"] or 1)
        res.reflections = []
        res.observations = _open_list(sealer, om["observations_sealed"])

    try:
        res.inner = await nijika_inner.brief(conn, sealer)
    except Exception as exc:  # noqa: BLE001
        res.degraded.append(f"inner:{type(exc).__name__}")

    q_toks = _concern_query_tokens(user_text)
    open_window = use_retrieval_v2 and _is_open_timing_window(user_text)
    if q_toks or open_window:
        try:
            rows = await heart.pursuing(conn, sealer, limit=12)
            if isinstance(rows, list) and rows:
                named = _named_concern_matches(user_text, {c["key"]: c["title"] for c in rows})
                if named is not None:
                    rows = [c for c in rows if c["key"] in named]
            if use_retrieval_v2 and isinstance(rows, list) and rows:
                refuted_snippets: list[tuple[frozenset[str], str]] = []
                if await conn.fetchval("SELECT to_regclass('public.portrait_items') IS NOT NULL"):
                    ce_rows = await conn.fetch(
                        "SELECT id, text, status FROM portrait_items WHERE status IN ('corrected', 'dropped') ORDER BY id DESC LIMIT 8"
                    )
                    for cr in ce_rows:
                        ctoks = _portrait_terms(sealer, cr["text"], width=2)
                        if ctoks:
                            refuted_snippets.append((ctoks, "已有本人纠正或撤回记录，勿沿用旧推断"))
                scored = sorted(
                    ((_score_concern(c, q_toks), c) for c in rows),
                    key=lambda x: (-x[0], -float(x[1].get("weight") or 0.0)),
                )
                picked_concerns: list[tuple[str, dict[str, Any]]] = [("query_concern", c) for sc, c in scored if sc > 0][:2]
                if not picked_concerns and open_window and q_toks:
                    q_set = set(q_toks)
                    open_candidates = [
                        c for c in rows
                        if float(c.get("weight") or 0.0) >= 1.5
                        and bool(q_set & set(normalize_search_terms(f"{c.get('title') or ''} {c.get('why') or ''} {c.get('view') or ''} {c.get('waiting_for') or ''}")))
                    ]
                    if open_candidates:
                        top_c = max(open_candidates, key=lambda item: float(item.get("weight") or 0.0))
                        picked_concerns = [("timely_open_window", top_c)]
                for reason_tag, c in picked_concerns:
                    c_toks = frozenset(normalize_search_terms(f"{c.get('title') or ''} {c.get('view') or ''}"))
                    matched_ce = list(dict.fromkeys(label for rtoks, label in refuted_snippets if len(c_toks.intersection(rtoks)) >= 3))
                    res.items.append(PackItem(
                        ref=f"concern:{c.get('key')}", domain="concern",
                        trust="nijika_hypothesis", uncertain=True, reason=reason_tag,
                        excerpt=_clip(f"{c.get('title') or ''}：{c.get('view') or ''}".strip("："), 240),
                        evidence_refs=_concern_evidence_refs(c),
                        counter_examples=matched_ce[:2],
                        uncertainty_note="你之前的念头，拿不准就直接问他",
                    ))
            elif isinstance(rows, list):
                scored = sorted(
                    ((_score_concern(c, q_toks), c) for c in rows),
                    key=lambda x: (-x[0], -float(x[1].get("weight") or 0.0)),
                )
                for sc, c in scored:
                    if sc <= 0:
                        break
                    res.items.append(PackItem(
                        ref=f"concern:{c.get('key')}", domain="concern",
                        trust="nijika_hypothesis", reason="query_concern",
                        excerpt=_clip(f"{c.get('title') or ''}：{c.get('view') or ''}".strip("："), 240),
                    ))
                    if len(res.items) >= 2:
                        break
        except Exception as exc:  # noqa: BLE001
            res.degraded.append(f"concern:{type(exc).__name__}")

    res.elapsed_ms = int((time.perf_counter() - t0) * 1000)
    return res


@lru_cache(maxsize=1)
def _portrait_lexicon():
    # Public language statistics, not user-derived data. jieba's bundled POS/IDF
    # removes cross-word bigrams and common phrasing without a task-specific list.
    from jieba.analyse import default_tfidf
    lexicon = default_tfidf
    lexicon.postokenizer.tokenizer.initialize()
    return lexicon


def _portrait_search_terms(text: str) -> frozenset[str]:
    lexicon = _portrait_lexicon()
    text = unicodedata.normalize("NFKC", text).casefold()
    return frozenset(
        part.word for part in lexicon.postokenizer.cut(text)
        if len(part.word) >= 2
        and (part.flag.startswith(("n", "v", "a")) or part.flag in {"eng", "x"})
        and part.word not in lexicon.stop_words
        # A language-corpus rarity floor (roughly one document in a thousand),
        # not a list of preferred topics. Unknown names use jieba's median IDF.
        and lexicon.idf_freq.get(part.word, lexicon.median_idf) >= math.log(1000)
    )


def _portrait_terms(sealer: Sealer, sealed: str, *, width: int = 2) -> frozenset[str]:
    """Bounded term cache lives with the existing sealer, not a global key owner.

    Ciphertext changes invalidate terms; status/expiry are always read live.
    Nothing is persisted and cold starts rebuild from the encrypted authority.
    """
    if not sealed:
        return frozenset()
    cache = getattr(sealer, "_portrait_term_cache", None)
    if cache is None:
        cache = sealer._portrait_term_cache = OrderedDict()
    key = (sealed, width)
    if key in cache:
        cache.move_to_end(key)
        return cache[key]
    text = sealer.open(sealed)
    terms = (frozenset(normalize_search_terms(text)) if width == 2 else _exact_fragments(text, width))
    cache[key] = terms
    if len(cache) > 16384:
        cache.popitem(last=False)
    return terms


def _exact_fragments(text: str, width: int = 9) -> frozenset[str]:
    # Long contiguous wording only. No synonym guesses or punctuation joining.
    return frozenset(run[i:i + width] for run in re.findall(r"\w+", text)
                     for i in range(len(run) - width + 1))


_WITHDRAWN_DIGEST_CACHE: dict[tuple[Any, ...], list[str]] = {}


async def withdrawn_answer_digests(conn, sealer, tid, *, dropped=None):
    """Compatibility for recent pre-provenance replies, wholly inside backend.

    Return exact answer fingerprints, never revoked prose. Rephrased summaries
    and replies outside the current visible branch's 48-message window remain
    unknown; matching a short topic alone must not invalidate another answer.
    """
    if dropped is None:
        dropped = await conn.fetch(
            "SELECT text FROM portrait_items WHERE status IN ('dropped', 'corrected') AND facet=ANY($1::text[])",
            list(portrait.SHARE_SLOTS),
        )
    if not dropped:
        return []
    msg_meta = await conn.fetchrow(
        """SELECT max(id) AS max_id,
                  md5(coalesce(string_agg(id::text || ':' || coalesce(parent_id::text, '') || ':' || status || ':' || left(coalesce(parts, ''), 48), ',' ORDER BY id DESC), '')) AS tail_sig
           FROM (
               SELECT id, parent_id, status, parts
               FROM chat_messages
               WHERE thread_id = $1
               ORDER BY id DESC
               LIMIT 96
           ) sub""",
        tid,
    )
    max_msg_id = msg_meta["max_id"] if msg_meta else None
    if max_msg_id is None:
        return []
    today = clock.today()
    live_rows = await conn.fetch(
        "SELECT id, facet, status, seen_at, text FROM portrait_items WHERE status='confirmed' AND facet=ANY($1::text[]) ORDER BY id",
        list(portrait.SHARE_SLOTS),
    )
    dropped_sig = hashlib.sha256("\x00".join(sorted(str(r["text"] or "") for r in dropped)).encode()).hexdigest()[:16]
    live_sig = hashlib.sha256(
        "\x00".join(
            f"{r['id']}|{r['facet']}|{r['seen_at']}|{r['text'] or ''}"
            for r in live_rows
        ).encode()
    ).hexdigest()[:16]
    cache_key = (
        int(tid),
        int(max_msg_id),
        str(msg_meta["tail_sig"] or ""),
        len(dropped),
        dropped_sig,
        len(live_rows),
        live_sig,
        today.isoformat(),
    )
    cached = _WITHDRAWN_DIGEST_CACHE.get(cache_key)
    if cached is not None:
        return list(cached)
    fragments = set().union(*(_portrait_terms(sealer, r["text"], width=9) for r in dropped))
    if not fragments:
        if len(_WITHDRAWN_DIGEST_CACHE) >= 128:
            _WITHDRAWN_DIGEST_CACHE.clear()
        _WITHDRAWN_DIGEST_CACHE[cache_key] = []
        return []
    if live_rows:
        live_fragments = set().union(
            *(
                _portrait_terms(sealer, r["text"], width=9)
                for r in live_rows
                if not portrait._is_expired_row(r, today)
            ),
            set(),
        )
        fragments -= live_fragments
    if not fragments:
        if len(_WITHDRAWN_DIGEST_CACHE) >= 128:
            _WITHDRAWN_DIGEST_CACHE.clear()
        _WITHDRAWN_DIGEST_CACHE[cache_key] = []
        return []
    rows = await conn.fetch(
        """WITH RECURSIVE chain AS (
             SELECT m.id,m.parent_id,m.role,m.speaker,m.status,m.parts,1 AS depth
             FROM chat_messages m WHERE m.id=$2
             UNION ALL
             SELECT m.id,m.parent_id,m.role,m.speaker,m.status,m.parts,c.depth+1
             FROM chat_messages m JOIN chain c ON m.id=c.parent_id WHERE c.depth<48 AND m.thread_id=$1
           ) SELECT parts FROM chain WHERE role='assistant' AND speaker='nijika' AND status='done'""",
        tid,
        int(max_msg_id),
    )
    digests = []
    for row in rows:
        answer = "\n".join(str(p.get("text") or "") for p in _open_msg_parts(sealer, row["parts"]) if p.get("type") == "text")
        if fragments.intersection(_exact_fragments(answer)):
            digests.append(hashlib.sha256(answer.encode()).hexdigest())
    if len(_WITHDRAWN_DIGEST_CACHE) >= 128:
        _WITHDRAWN_DIGEST_CACHE.clear()
    _WITHDRAWN_DIGEST_CACHE[cache_key] = list(digests)
    return digests


def portrait_query_terms(text: str) -> frozenset[str]:
    return cognition_retrieval.portrait_query_terms(text)


def select_portrait_rows(rows: Any, sealer: Sealer, tokens: frozenset[str]) -> list[tuple[Any, str]]:
    """Rank live authorized rows using ciphertext-keyed terms; decrypt only bounded hits."""
    return cognition_retrieval.select_portrait_rows(rows, sealer, tokens)


async def current_main_portrait(
    conn: asyncpg.Connection,
    sealer: Sealer,
    context: dict[str, Any],
    user_text: str,
    *,
    settings: Any = None,
    transport: Any = None,
    mode_verified: bool = False,
    main_verified: bool = False,
) -> list[dict[str, Any]]:
    """认领时按本人这句话通过 L0-L1 逻辑分级策略选当前有效的画像。热路径不触发同步向量回填，不建明文缓存。"""
    tid = context.get("chat_thread_id")
    if type(tid) is not int or context.get("main_thread") is not True:
        return []
    if any(context.get(k) for k in ("scope", "chat_scope", "sensitive", "no_observe")):
        return []
    if not mode_verified and await get_mode(conn) != "inject":
        return []
    if not main_verified and not await conn.fetchval(
        "SELECT 1 FROM chat_threads WHERE id=$1 AND pin_key=$2 AND NOT archived",
        tid, chat_main.MAIN_PIN_KEY,
    ):
        return []
    eff_cfg = settings if settings is not None else getattr(http_core.state, "settings", None)
    use_v2 = cognition_retrieval.retrieval_v2_enabled(eff_cfg)
    items, metrics = await cognition_retrieval.retrieve_turn_portraits(
        conn, sealer, user_text, context=context, settings=eff_cfg, transport=transport,
        strategy_override=None if use_v2 else "lexical_legacy",
        auto_sync=use_v2,
    )
    if items and metrics.triggered_l1 and not metrics.degraded and not metrics.truncated:
        context.setdefault("memory_pack", {"version": 2, "lane": "observational"}).setdefault(
            "note", cognition_retrieval.PORTRAIT_COMPLETE_NOTE
        )
    return [PackItem(
        ref=it["ref"], domain="portrait", on_date=it["on_date"],
        trust="user_confirmed", reason="current_topic", excerpt=it["excerpt"],
    ).inject_dict() for it in items]


def _pack_has_payload(pack: Any) -> bool:
    if not isinstance(pack, dict):
        return False
    return bool(
        pack.get("observations")
        or pack.get("reflections")
        or pack.get("items")
        or pack.get("inner")
        or pack.get("lane") == "heart"
        or pack.get("heart_accompany") is True
    )


def seal_inject_pack(sealer: Sealer, pack: dict[str, Any] | None) -> str | None:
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
        data = json.loads(sealer.open(sealed))
        return data if _pack_has_payload(data) else None
    except Exception:  # noqa: BLE001
        return None


async def _live_page_concerns(conn, sealer, queued, scope, created_at):
    """书页、歌曲页和日历页最多复核原三条；改口后不把主聊的本人纠正或替换后的新正文搬到页面。"""
    refs = [str(item.get("ref") or "") for item in queued[:3]]
    keys = [ref.removeprefix("concern:") for ref in refs if ref.startswith("concern:")]
    keys = [key for key in keys if not _different_page_object(scope, key)]
    if not keys or not created_at:
        return []
    rows = await conn.fetch(
        """SELECT key, title, view FROM concerns
           WHERE key=ANY($1::text[]) AND status IN ('open','waiting')
             AND user_mark <> 'mute' AND correction='' AND NOT goal_on_hold(key)
             AND updated_at <= $2""", keys, datetime.fromisoformat(created_at),
    )
    live = {}
    for row in rows:
        title = sealer.open(row["title"])
        view = sealer.open(row["view"])[:240] if row["view"] else ""
        live[f"concern:{row['key']}"] = _clip(f"{title}：{view}".strip("："), 240)
    return [item for item, ref in zip(queued, refs) if ref in live and item.get("excerpt") == live[ref]]


async def _live_main_concerns(conn, sealer, queued, text):
    """只核对入队时已选的两条。取消、过期或改口后，不能用旧推测填空。"""
    keys = [str(item.get("ref") or "").removeprefix("concern:") for item in queued[:2]]
    # 老队列的前两名可能全是干扰项。只用有权读取的候选标题复核，绝不补发未入队的正文。
    rows = await conn.fetch(
        """SELECT key, title, CASE WHEN key=ANY($1::text[]) THEN view END AS view,
                  CASE WHEN key=ANY($1::text[]) THEN correction END AS correction
           FROM concerns WHERE status IN ('open','waiting') AND user_mark <> 'mute' AND NOT goal_on_hold(key)
           ORDER BY (key=ANY($1::text[])) DESC, (user_mark='pin') DESC, weight DESC, id LIMIT 12""", keys,
    )
    titles = {row["key"]: sealer.open(row["title"]) for row in rows}
    named = _named_concern_matches(text, titles)
    current = {row["key"]: row for row in rows if named is None or row["key"] in named}
    result = []
    for item, key in zip(queued, keys):
        row = current.get(key)
        if not row or item.get("ref") != f"concern:{key}":
            continue
        title = titles[key]
        old = str(item.get("excerpt") or "")
        heading = _clip(title, 240)
        if old != heading and not old.startswith(heading + "："):
            continue  # 同键更名后，旧问题不能借这条新挂念拿到新的本人纠正。
        if row["correction"]:
            # 这是本人对该条挂念的原话，不是新的现状推断，也不沿用旧 view。
            correction = sealer.open(row["correction"])
            if correction.strip():
                # 模型只看见摘录，不看 ref。只标本轮点名且原记录唯一对应的作品，不重放旧判断。
                works = set(re.findall(r"《([^《》]+)》", title)) or {title}
                label = ""
                if len(works) == 1 and named and key in named:
                    work, = works
                    tag = f"《{work}》"
                    if tag in text or (len(current) > 1 and tag in title and work in text):
                        label = tag + "："
                result.append(PackItem(
                    ref=item["ref"], domain="concern", trust="owner_quote", reason="owner_correction",
                    excerpt=f"{label}本人纠正时说：「{correction}」",
                    evidence_refs=[item["ref"]],
                ).inject_dict())
        else:
            view = sealer.open(row["view"])[:240] if row["view"] else ""
            if item.get("excerpt") == _clip(f"{title}：{view}".strip("："), 240):
                result.append(item)
    for item in result:
        if named and named.get(item["ref"].removeprefix("concern:")):
            item["excerpt"] = "同名待辨：" + item["excerpt"]
    return result


async def current_lesson(
    conn: asyncpg.Connection, sealer: Sealer, text: str, *, task_id: int, workspace: str = "",
) -> dict[str, Any] | None:
    """本人主聊和已核实的本人委托共用。工作空间只能看到明确归入该空间的办法。"""
    query = unicodedata.normalize("NFKC", text[:512]).casefold()
    min_phrase = 2 if workspace else 3  # 工作空间已经限定了领域，主聊避免单个短词误触。
    if len(query.strip()) < min_phrase:
        return None
    terms = portrait_query_terms(query)
    prefix = f"lesson:{workspace}:" if workspace else "lesson:"
    rows = await conn.fetch(
        """SELECT n.key, n.body, md5(n.body) AS version FROM butler_notes n
           WHERE starts_with(n.key, $1) AND NOT n.by_user
             AND COALESCE((SELECT outcome FROM lesson_outcomes
                           WHERE lesson_key=n.key AND created_at >= n.updated_at
                             AND outcome IN ('done','failed','unclear')
                           ORDER BY created_at DESC, id DESC LIMIT 1), '') NOT IN ('failed','unclear')
           ORDER BY n.updated_at DESC, n.key""", prefix,
    )
    best, best_hits, version = None, 1, None
    for row in rows:
        try:
            lesson = feedback.lesson_method(sealer.open(row["body"]))
        except SealError:
            continue
        if not lesson:
            continue
        topic, method = lesson
        # 按笔记写明的完整短语定位，包括分词器会略过的日文。做法里的词只作佐证。
        phrases = unicodedata.normalize("NFKC", topic).casefold().split()
        matched = {p for p in phrases if len(p) >= 2 and (p in terms if p.isascii() else p in query)}
        specific = len(matched) > 1 or any(len(p) >= min_phrase for p in matched)
        if not specific and matched.isdisjoint(terms):
            continue
        norm = unicodedata.normalize("NFKC", method).casefold()
        hits = 2 * specific + sum(w in matched or w in norm for w in terms)
        if hits > best_hits:
            best_hits = hits
            version = row["version"]
            best = PackItem(
                ref=row["key"], domain="lesson", trust="experience", reason="current_topic",
                excerpt=f"以往经验，供参考：{method}",
            ).inject_dict()
    if best:
        # 只留密文版本指纹，复盘可以认回当时的参考，改写或删除笔记后自动断开。
        await conn.execute(
            """UPDATE nijika_inbox SET timing=timing || jsonb_build_object('lesson_version',$2::text)
               WHERE id=$1 AND bridge_status='claimed'""", task_id, version,
        )
    return best


async def _current_waiting_items_pack(
    conn: asyncpg.Connection,
    sealer: Sealer,
) -> dict[str, Any] | None:
    """主对话动态感知当前在挂的「等你定」决策卡，便于在对话办妥或过时后顺手收起，不留僵尸卡。"""
    pending_all = await confirm_cards.pending(conn, sealer, clock.today(), limit=8)
    waiting_cards = say.waiting(pending_all)
    if not waiting_cards:
        return None
    lines = [
        f"当前「等你定」里还挂着 {len(waiting_cards)} 张未结卡片"
        "（凡已在对话/脚本/迁移中办妥、不再适用或告警已恢复的普通建议卡，请直接调 "
        "hakoniwa_nijika_action(op='withdraw_item', item_id=..., reason=...) 顺手收起，勿留僵尸卡）："
    ]
    for it in waiting_cards[:6]:
        title = str(it.get("title") or "").strip()[:80]
        created = str(it.get("created_at") or "")[:10]
        suffix = f"（{created}）" if created else ""
        lines.append(f"  - #{it['id']} {title}{suffix}")
    return PackItem(
        ref="waiting:open",
        domain="waiting",
        on_date=clock.today().isoformat(),
        trust="system_record",
        completeness="summary",
        reason="current_waiting_items",
        excerpt="\n".join(lines)[:MAX_EXCERPT],
    ).inject_dict()


async def restore_chat_memory(conn, task, context, sealer, *, allow_private, trusted_input):
    context.pop("portrait_refs", None)
    context.pop("withdrawn_portrait_refs", None)
    context.pop("valid_portrait_refs", None)
    context.pop("withdrawn_answer_digests", None)
    sealed = context.pop("memory_pack_sealed", None)
    context.pop("memory_pack", None)
    if not allow_private or task["kind"] != "user_chat" or sealer is None:
        return
    pack = open_inject_pack(sealer, sealed)
    if pack and pack.get("items"):
        pack["items"] = [it for it in pack["items"] if it.get("domain") not in ("lesson", "waiting")]
    chat_scope = context.get("chat_scope")
    area = str(chat_scope.get("area") or "").strip().lower() if isinstance(chat_scope, dict) else ""
    cinema_object = _cinema_object(chat_scope)
    if cinema_object:
        # 旧版本排队的挂念可能仅仅匹配了 area，不能作为当前对象的依据。
        pack = None
    if area in ("books", "music") and pack:
        # Also remove the old snapshot from turns queued before this version.
        pack["items"] = [item for item in pack.get("items", []) if item.get("domain") not in ("reading", "music")]
    queued_concerns = []
    recheck_page = area in ("books", "music", "calendar")
    if pack and (recheck_page or (not chat_scope and context.get("main_thread") is True)):
        # 先剥离快照，鉴权、主会话或读取失败都不回退到旧挂念。
        queued_concerns = [it for it in pack.get("items", []) if it.get("domain") == "concern"]
        if queued_concerns:
            pack["items"] = [it for it in pack["items"] if it.get("domain") != "concern"]
    if _pack_has_payload(pack):
        context["memory_pack"] = pack
    meta = context.get("memory_pack_meta")
    if (task.get("user_source") != "owner" or not trusted_input or
            not isinstance(meta, dict) or meta.get("mode") != "inject"):
        return
    try:
        text = task["prompt"][:task["user_text_length"]]
        if cinema_object:
            obj = cinema_object
            focus = context.get("focus_context") or {}
            if (not _CINEMA_ID_RE.fullmatch(obj) or not isinstance(focus, dict)
                    or (focus.get("id") and str(focus["id"]) != obj)
                    or obj == str(focus.get("title") or "").strip()
                    or context.get("scope") or context.get("no_observe") or context.get("sensitive")
                    or await get_mode(conn) != "inject"):
                return
            # 仅取确切同键、仍有效的那一条。纠正内容不属于页面，不把它或原判断带过来。
            key = f"cinema:{obj}"
            row = await conn.fetchrow(
                """SELECT title, view FROM concerns WHERE key=$1 AND status IN ('open','waiting')
                   AND user_mark <> 'mute' AND correction='' AND NOT goal_on_hold(key)""", key,
            )
            if row:
                title = sealer.open(row["title"])
                view = sealer.open(row["view"]) if row["view"] else ""
                context["memory_pack"] = {"version": 2, "lane": "scoped", "items": [PackItem(
                    ref=f"concern:{key}", domain="concern", trust="nijika_hypothesis",
                    reason="scoped_related", excerpt=_clip(f"{title}：{view}".strip("："), 240),
                ).inject_dict()]}
            return
        if recheck_page and queued_concerns:
            focus = context.get("focus_context") or {}
            obj = str(chat_scope.get("object") or "").strip()
            # 日历的话题是日期，焦点可能是当天某一件日程，不比较不同种类的标识。
            if (isinstance(focus, dict) and (area == "calendar" or not obj or not focus.get("id") or obj == str(focus["id"]))
                    and not any(context.get(k) for k in ("scope", "no_observe", "sensitive"))
                    and await get_mode(conn) == "inject"):
                live = await _live_page_concerns(conn, sealer, queued_concerns, chat_scope, task.get("created_at"))
                if live:
                    context.setdefault("memory_pack", {"version": 2, "lane": "scoped"}).setdefault("items", []).extend(live)
        if area == "music":
            focus = context.get("focus_context")
            if (not isinstance(focus, dict) or focus.get("kind") != "song"
                    or context.get("no_observe") or context.get("sensitive")
                    or await get_mode(conn) != "inject"):
                return
            sid = str(focus.get("id") or "").strip()
            title = str(focus.get("title") or "").strip()
            if not sid or not title or sid != str(chat_scope.get("object") or ""):
                return
            song = {"id": sid, "title": title, "artist": str(focus.get("subtitle") or "")}
            tz = clock.zone()
            info = await music_runtime_adapter.build_music_context(
                conn, sealer, owner=task["user_source"], song=song, tz=tz, exact_version=True,
            )
            rendered = str(info.get("rendered") or "")
            if rendered:
                task["prompt"] += "\n" + rendered
            if info.get("notes"):
                pack = context.setdefault("memory_pack", {"version": 2, "lane": "scoped"})
                pack["note"] = "本版听歌笔记，按新到旧。原话只说明当时，不代表现在；若本人更正，不沿用已纠正的说法。"
                for n in info["notes"]:
                    ref = f"song_note:{n['id']}"
                    pack.setdefault("items", []).append(PackItem(
                        ref=ref, domain="music", trust="owner_quote", reason="scoped_song_note",
                        on_date=clock.local_date(datetime.fromisoformat(n["created_at"])).isoformat(),
                        excerpt=f"《{n['title']}》{n['artist']}：「{n['quote']}」", evidence_refs=[ref],
                    ).inject_dict())
            return
        if area == "books":
            if await get_mode(conn) == "inject":
                reading_items = await books_runtime_adapter.build_reading_pack_items(
                    conn, sealer, chat_scope=chat_scope, focus_context=context.get("focus_context"), user_text=text,
                )
                if reading_items:
                    pack = context.setdefault("memory_pack", {"version": 2, "lane": "scoped"})
                    pack["items"] = [*pack.get("items", []), *(PackItem(
                        ref=item["ref"], domain="reading", trust=item["trust"], reason=item["reason"],
                        excerpt=item["excerpt"], evidence_refs=list(item.get("evidence_refs") or []),
                    ).inject_dict() for item in reading_items)]
            return
        tid = context.get("chat_thread_id")
        is_main_eligible = (
            context.get("main_thread") is True
            and type(tid) is int
            and not any(context.get(k) for k in ("scope", "chat_scope", "sensitive", "no_observe"))
        )
        mode_inject = is_main_eligible and (await get_mode(conn) == "inject")
        main_active = bool(
            mode_inject
            and await conn.fetchval(
                "SELECT 1 FROM chat_threads WHERE id=$1 AND pin_key=$2 AND NOT archived",
                tid, chat_main.MAIN_PIN_KEY,
            )
        )
        items = (
            await current_main_portrait(conn, sealer, context, text, mode_verified=True, main_verified=True)
            if main_active
            else []
        )
        if main_active and queued_concerns:
            try:
                items = [*await _live_main_concerns(conn, sealer, queued_concerns, text), *items]
            except Exception as exc:
                log.warning("主对话挂念核对失败 (%s)", type(exc).__name__)
        if main_active:
            try:
                if lesson := await current_lesson(conn, sealer, text, task_id=task["task_id"]):
                    items.append(lesson)
            except Exception as exc:
                log.warning("主对话经验读取降级 (%s)", type(exc).__name__)
            try:
                if waiting_pack := await _current_waiting_items_pack(conn, sealer):
                    items.append(waiting_pack)
            except Exception as exc:
                log.warning("主对话待定卡片读取降级 (%s)", type(exc).__name__)
        if items:
            pack = context.setdefault("memory_pack", {"version": 2, "lane": "observational"})
            pack["items"] = [*pack.get("items", []), *items]
        # Persist provenance only, never the decrypted evidence. The envelope is
        # server-owned and survives bridge/Hermes restarts.
        if mode_inject:
            refs = [item["ref"] for item in context.get("memory_pack", {}).get("items", [])
                    if item.get("domain") == "portrait" and item.get("excerpt")]
            if refs:
                await conn.execute(
                    "UPDATE nijika_inbox SET payload=jsonb_set(payload,'{portrait_refs}',$2::jsonb) WHERE id=$1",
                    task["task_id"], refs,
                )
            else:
                # A retry may no longer use the original claim's sources.
                await conn.execute("UPDATE nijika_inbox SET payload=payload-'portrait_refs' WHERE id=$1 AND payload ? 'portrait_refs'", task["task_id"])
            context["portrait_refs"] = refs
            context["withdrawn_portrait_refs"] = []
            context["valid_portrait_refs"] = []
            context["withdrawn_answer_digests"] = []
            if main_active:
                prior_rows = await conn.fetch(
                    """SELECT DISTINCT r.ref FROM nijika_inbox i
                       CROSS JOIN LATERAL jsonb_array_elements_text(i.payload->'portrait_refs') r(ref)
                       WHERE i.task_kind='user_chat' AND i.bridge_status='done'
                         AND i.payload->'context'->>'chat_thread_id'=$1""",
                    str(context["chat_thread_id"]),
                )
                prior_refs = [str(r["ref"]) for r in prior_rows if r["ref"]]
                if prior_refs:
                    pids = sorted({
                        int(ref.split(":")[1])
                        for ref in prior_refs
                        if ref.startswith("portrait:") and len(ref.split(":")) >= 2 and ref.split(":")[1].isdigit()
                    })
                    live_rows = (
                        await conn.fetch(
                            """SELECT id, status, text FROM portrait_items
                               WHERE id=ANY($1::bigint[]) AND facet=ANY($2::text[])""",
                            pids, list(portrait.SHARE_SLOTS),
                        )
                        if pids
                        else []
                    )
                    revoked_base: set[str] = set()
                    confirmed_base: set[str] = set()
                    for lr in live_rows:
                        base_ref = f"portrait:{lr['id']}"
                        if lr["status"] in ("dropped", "corrected"):
                            revoked_base.add(base_ref)
                        elif lr["status"] == "confirmed":
                            confirmed_base.add(base_ref)
                    # CL-F3 + F1 不变量：withdrawn_portrait_refs 仅放 status∈{dropped,corrected} 的基座 portrait:<id>，
                    # 不将历史各种哈希后缀冗余扩入撤回集；valid_portrait_refs 原样收集历史已写入的 confirmed 引用串。
                    live_confirmed_refs: set[str] = set()
                    for ref in set(prior_refs):
                        if (
                            ref.startswith("portrait:")
                            and len(ref.split(":")) >= 2
                            and ref.split(":")[1].isdigit()
                            and f"portrait:{ref.split(':')[1]}" in confirmed_base
                        ):
                            live_confirmed_refs.add(ref)
                    context["valid_portrait_refs"] = sorted(live_confirmed_refs)
                    context["withdrawn_portrait_refs"] = sorted(revoked_base)
                revoked_rows = await conn.fetch(
                    "SELECT id, text FROM portrait_items WHERE status IN ('dropped', 'corrected') AND facet=ANY($1::text[])",
                    list(portrait.SHARE_SLOTS),
                )
                if revoked_rows:
                    context["withdrawn_answer_digests"] = await withdrawn_answer_digests(
                        conn, sealer, context["chat_thread_id"], dropped=revoked_rows
                    )

    except Exception as exc:  # 摘要不可用时仍交付原对话，不记录正文。
        log.warning("主对话画像读取降级 (%s)", type(exc).__name__)


def restore_chat_history(task, context, payload, sealer, *, trusted_bridge):
    """Only the server's sealed envelope may import authored turns into Hermes."""
    legacy = context.pop("recent_history_sealed", None)
    context.pop("recent_history", None)
    if task["kind"] != "user_chat" or sealer is None or not trusted_bridge:
        return
    if sealed := payload.get("chat_history_sealed"):
        history = json.loads(sealer.open(sealed))
        ancestors = history.get("ancestors", [])
        if ancestors:
            context["recent_history"] = ancestors
        task["chat_history"] = {"delivered": history["delivered"], "has_ancestors": bool(ancestors)}
    elif isinstance(legacy, str) and legacy:
        try:
            recent = json.loads(sealer.open(legacy))
            if isinstance(recent, list) and recent:
                context["recent_history"] = recent
        except Exception:  # Legacy rows can also have an invalid authentication tag.
            log.warning("旧对话历史解密失败 (task_id=%s)", task["task_id"])


def format_memory_pack_block(pack: dict[str, Any] | None) -> str:
    if not _pack_has_payload(pack):
        return ""
    assert isinstance(pack, dict)
    lines: list[str] = []
    refs = [str(x) for x in (pack.get("reflections") or []) if str(x).strip()]
    obs = [str(x) for x in (pack.get("observations") or []) if str(x).strip()]
    if refs or obs:
        lines.append("【近期滚动热观察（近况对话与个人日记，自然融入认知，不要逐条复读）】")
        lines.extend(f"- {x}" for x in refs)
        lines.extend(f"- {x}" for x in obs)
    note = str(pack.get("note") or "").strip()
    items = pack.get("items") if isinstance(pack.get("items"), list) else []
    if items:
        lines.append("【本轮相关记忆（需要查原文时调 hakoniwa_nijika_recall）】")
        if note:
            lines.append(note)
        for it in items[:MAX_ITEMS]:
            if not isinstance(it, dict):
                continue
            excerpt = str(it.get("excerpt") or "").strip()
            if not excerpt:
                continue
            day = str(it.get("on_date") or "").strip()
            suffix_bits: list[str] = []
            if day:
                suffix_bits.append(day)
            if it.get("trust") == "nijika_hypothesis" or it.get("uncertain"):
                suffix_bits.append("你之前的念头，拿不准就直接问他")
            if cognition_retrieval.retrieval_v2_enabled():
                counters = [str(x).strip() for x in (it.get("counter_examples") or []) if str(x).strip()]
                if counters:
                    suffix_bits.append("注意：" + "；".join(counters[:2]))
            suffix = f"（{'；'.join(suffix_bits)}）" if suffix_bits else ""
            lines.append(f"- {excerpt}{suffix}")
    inner = pack.get("inner") if isinstance(pack.get("inner"), dict) else {}
    mine: list[str] = []
    feel = inner.get("feel") if isinstance(inner.get("feel"), dict) else None
    if feel and str(feel.get("text") or "").strip():
        at = f"（{feel['at']}）" if feel.get("at") else ""
        mine.append(f"- 你记录的心情{at}：{str(feel['text']).strip()}")
    for v in (inner.get("views") or [])[:12]:
        if isinstance(v, dict) and str(v.get("text") or "").strip():
            mine.append(f"- 你的长期看法（{str(v.get('about') or '').strip()}）：{str(v['text']).strip()}")
    for d in (inner.get("diary") or [])[:2]:
        if isinstance(d, dict) and str(d.get("text") or "").strip():
            mine.append(f"- 你的日记（{str(d.get('at') or '')[:10]}）：{str(d['text']).strip()}")
    if mine:
        lines.append("【你自己的（你的心情、你的看法、你写过的日记）】")
        lines.extend(mine)
    return "\n".join(lines)
