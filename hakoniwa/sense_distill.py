"""感知蒸馏：把已入库的生活数据变成可进 concerns / 可引用的高信号摘录。

阶段 0 利用率基线（代码真源，不是口号）：

| 域 | 入库 | 进 nijika_context | 能驱动 concern（本模块前） | 能影响行动 |
|---|---|---|---|---|
| 健康 | health_metrics/samples | rhythm.health 快照 | 否（仅 salience 0.3） | pulse 睡眠张力 |
| 地点/足迹 | place_visits / fanear | 近 2 日 | 否 | Reach 一行 |
| 录音 | day_recordings / fanear_notes | 48h 摘录 | 否 | stream 手工 |
| 电脑时长 | events AW | screen_today | 否 | 否 |
| 手机时长 | screentime / app_switch | rhythm.phone | 否 | 否 |
| 历史日记 | journal | 否（trajectory 短摘） | 否 | 否 |
| 邮件 | mail_info | 否（须 mail_*） | 否 | evening 预取 |
| QQ | events said/heard | 否 | said→day_talk | 日记背景 |

硬约束：不放宽 sealed/mail；QQ heard 不当设计约定；place_visits 不存经纬度；
蒸馏只产引用与短摘要，不复制全文进第二套库。
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from . import attachments, clock, cognition_retrieval, ics_recurrence, life_sense, mail_projection, nenrin as _nenrin, nijika_artifacts
from .seal import Sealer
from . import confirm_cards, desk_pack, plain_chat
from . import domains as _domains
from . import calendar_hub, domain_registry

# 同时从生活源长出的心事上限（与 heart.ORIGIN_CAP 对齐）
LIFE_CAP = 4
MAIL_CAP = 8
JOURNAL_HIT_LIMIT = 20
RECALL_BODY_CHARS = 1000
WEEKLY_BRIEF_EXCERPT_CHARS = 1600
WEEKLY_BRIEF_SCAN_CAP = 120
WEEKLY_BRIEF_TIME_RANGE_MAX_SPAN_DAYS = 31
WEEKLY_BRIEF_TIME_RANGE_CAP = 3

_BRIEF_RANGE_RE = re.compile(
    r"(?:(?P<y1>\d{4})[年./-])?(?P<m1>\d{1,2})[月./-](?P<d1>\d{1,2})日?"
    r"\s*[–—\-~～至到]+\s*"
    r"(?:(?P<y2>\d{4})[年./-])?(?:(?P<m2>\d{1,2})[月./-])?(?P<d2>\d{1,2})日?"
)
_BRIEF_SINGLE_DATE_RE = re.compile(
    r"(?:(?P<y>\d{4})[年./-])?(?P<m>\d{1,2})[月./-](?P<d>\d{1,2})日?"
)


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _weekly_brief_window(on_date: date, title: str, body: str) -> tuple[date, date]:
    """按周回顾标题/开头显式周周期（4~13天）或默认 7 天事件窗计算 [ev_start, ev_end]；
    避免正文开头出现单件事的 1~3 天短日期（如 8/5–6）把整周事件窗错误收窄。"""
    for head in (title or "", (body or "")[:240]):
        for m in _BRIEF_RANGE_RE.finditer(head):
            y2 = int(m.group("y2")) if m.group("y2") else on_date.year
            m1 = int(m.group("m1"))
            d1 = int(m.group("d1"))
            m2 = int(m.group("m2")) if m.group("m2") else m1
            d2 = int(m.group("d2"))
            y1 = int(m.group("y1")) if m.group("y1") else (y2 - 1 if m1 > m2 else y2)
            s_day = _safe_date(y1, m1, d1)
            e_day = _safe_date(y2, m2, d2)
            if s_day is None or e_day is None:
                continue
            span = (e_day - s_day).days
            if 4 <= span <= 13 and abs((on_date - e_day).days) <= 7:
                return s_day, e_day
    return on_date - timedelta(days=6), on_date


def _window_overlaps(
    ev_start: date,
    ev_end: date,
    *,
    on: date | None,
    from_d: date | None,
    to_d: date | None,
) -> bool:
    q_start = on if on is not None else from_d
    q_end = on if on is not None else to_d
    if q_start is not None and q_end is not None and q_start > q_end:
        return False
    if q_start is not None and ev_end < q_start:
        return False
    if q_end is not None and ev_start > q_end:
        return False
    return True


def _paragraph_mentions_window(
    paragraph: str,
    *,
    anchor_year: int,
    q_start: date | None,
    q_end: date | None,
) -> bool:
    if q_start is None and q_end is None:
        return False
    for m in _BRIEF_RANGE_RE.finditer(paragraph):
        y2 = int(m.group("y2")) if m.group("y2") else anchor_year
        m1, d1 = int(m.group("m1")), int(m.group("d1"))
        m2 = int(m.group("m2")) if m.group("m2") else m1
        d2 = int(m.group("d2"))
        y1 = int(m.group("y1")) if m.group("y1") else (y2 - 1 if m1 > m2 else y2)
        s_day, e_day = _safe_date(y1, m1, d1), _safe_date(y2, m2, d2)
        if s_day and e_day and s_day <= e_day and _window_overlaps(s_day, e_day, on=None, from_d=q_start, to_d=q_end):
            return True
    for m in _BRIEF_SINGLE_DATE_RE.finditer(paragraph):
        y = int(m.group("y")) if m.group("y") else anchor_year
        d_val = _safe_date(y, int(m.group("m")), int(m.group("d")))
        if d_val and _window_overlaps(d_val, d_val, on=None, from_d=q_start, to_d=q_end):
            return True
    return False


def _select_weekly_brief_excerpt(
    title: str,
    body: str,
    *,
    query: str,
    terms: list[str],
    anchor_year: int,
    q_start: date | None,
    q_end: date | None,
    max_chars: int = WEEKLY_BRIEF_EXCERPT_CHARS,
) -> tuple[str, str]:
    """保留周回顾核心内容：短文全文保留；长文优先保留命中词与查询时间窗内日期段落，避免关键事件被尾部截断。"""
    clean_title = " ".join((title or "").split())
    clean_body = (body or "").strip()
    full_flat = f"{clean_title}：{clean_body}" if clean_title and clean_body else (clean_title or clean_body)
    flat_norm = " ".join(full_flat.split())
    if len(flat_norm) <= max_chars:
        return flat_norm, "full"

    paras = [p.strip() for p in re.split(r"\n{2,}", clean_body) if p.strip()]
    if len(paras) <= 1:
        paras = [p.strip() for p in clean_body.splitlines() if p.strip()]
    ql = query.lower()
    picked_idx: list[int] = []
    seen_idx: set[int] = set()

    def _add_idx(i: int) -> None:
        if 0 <= i < len(paras) and i not in seen_idx:
            seen_idx.add(i)
            picked_idx.append(i)

    for idx, p in enumerate(paras):
        pl = p.lower()
        if (len(ql) >= 2 and ql in pl) or any(t in pl for t in terms):
            _add_idx(idx)
    for idx, p in enumerate(paras):
        if _paragraph_mentions_window(p, anchor_year=anchor_year, q_start=q_start, q_end=q_end):
            _add_idx(idx)
    for idx in range(len(paras)):
        _add_idx(idx)

    selected: list[int] = []
    budget = max_chars - (len(clean_title) + 2 if clean_title else 0)
    used = 0
    for idx in picked_idx:
        p_flat = " ".join(paras[idx].split())
        need = len(p_flat) + (3 if selected else 0)
        if selected and used + need > budget:
            continue
        selected.append(idx)
        used += need
        if used >= budget:
            break
    selected.sort()
    joined = " / ".join(" ".join(paras[i].split()) for i in selected)
    combined = f"{clean_title}：{joined}" if clean_title else joined
    return _clip(combined, max_chars), "truncated"


async def recall_weekly_briefs(
    conn: asyncpg.Connection,
    sealer: Sealer,
    query: str,
    *,
    on: date | None = None,
    from_d: date | None = None,
    to_d: date | None = None,
    limit: int = 8,
    content_terms_fn: Any = None,
) -> dict[str, Any]:
    """检索已授权范围的周回顾（briefs.kind='周回顾'）：按事件覆盖时间窗过滤，保留 brief:<id> 出处。"""
    q = " ".join((query or "").split())
    ql = q.lower()
    has_time_range = any(x is not None for x in (on, from_d, to_d))
    q_start = on if on is not None else from_d
    q_end = on if on is not None else to_d
    if q_start is not None and q_end is not None and q_start > q_end:
        return {"ok": True, "hits": [], "scanned": 0, "has_time_range": True}

    span_days: int | None = None
    if on is not None:
        span_days = 1
    elif from_d is not None and to_d is not None:
        span_days = (to_d - from_d).days + 1
    elif from_d is not None:
        span_days = max(1, (clock.today() - from_d).days + 1)
    allow_time_range_fallback = bool(
        has_time_range and span_days is not None and 1 <= span_days <= WEEKLY_BRIEF_TIME_RANGE_MAX_SPAN_DAYS
    )

    sql_lo = (q_start - timedelta(days=3)) if q_start is not None else None
    sql_hi = (q_end + timedelta(days=10)) if q_end is not None else None
    rows = await conn.fetch(
        """SELECT id, kind, on_date, title, body
           FROM briefs
           WHERE kind = '周回顾'
             AND ($1::date IS NULL OR on_date >= $1)
             AND ($2::date IS NULL OR on_date <= $2)
           ORDER BY on_date DESC, id DESC
           LIMIT $3""",
        sql_lo, sql_hi, WEEKLY_BRIEF_SCAN_CAP,
    )

    raw_parts = [p for p in re.split(r"[\s,，、|+。]+", ql) if len(p) >= 2]
    terms = list(content_terms_fn(ql)) if callable(content_terms_fn) else []
    for p in raw_parts:
        if p not in terms:
            terms.append(p)

    kw_hits: list[dict[str, Any]] = []
    range_hits: list[dict[str, Any]] = []
    cap = max(1, min(int(limit or 8), PER_DOMAIN))

    for r in rows:
        on_d = r["on_date"]
        if on_d is None:
            continue
        try:
            title = sealer.open(r["title"]) if r["title"] else ""
            body = sealer.open(r["body"]) if r["body"] else ""
        except Exception:  # noqa: BLE001
            continue
        if not (title.strip() or body.strip()):
            continue
        ev_start, ev_end = _weekly_brief_window(on_d, title, body)
        if has_time_range and not _window_overlaps(ev_start, ev_end, on=on, from_d=from_d, to_d=to_d):
            continue

        hay = f"{title}\n{body}".lower()
        is_exact = bool(len(ql) >= 2 and ql in hay)
        is_kw = is_exact or any(t in hay for t in terms)
        if not is_kw and not allow_time_range_fallback:
            continue

        excerpt, completeness = _select_weekly_brief_excerpt(
            title,
            body,
            query=q,
            terms=terms,
            anchor_year=on_d.year,
            q_start=q_start,
            q_end=q_end,
        )
        bid = int(r["id"])
        item: dict[str, Any] = {
            "id": f"brief:{bid}",
            "domain": "briefs",
            "ref": f"brief:{bid}",
            "on_date": on_d.isoformat(),
            "event_window": {"from": ev_start.isoformat(), "to": ev_end.isoformat()},
            "kind": str(r["kind"] or "周回顾"),
            "title": _clip(title, 120),
            "excerpt": excerpt,
            "trust": "nijika_digest",
            "match": "exact" if is_exact else ("keyword" if is_kw else "time_range"),
            "completeness": completeness,
            "uncertain": False,
            "verify": {
                "ok": True,
                "via": "briefs",
                "brief_id": bid,
                "kind": str(r["kind"] or "周回顾"),
                "event_from": ev_start.isoformat(),
                "event_to": ev_end.isoformat(),
            },
        }
        if is_kw:
            kw_hits.append(item)
        elif len(range_hits) < WEEKLY_BRIEF_TIME_RANGE_CAP:
            range_hits.append(item)

    merged = (kw_hits + range_hits)[:cap]
    return {
        "ok": True,
        "hits": merged,
        "scanned": len(rows),
        "has_time_range": has_time_range,
        "time_range_fallback": allow_time_range_fallback,
    }

UTILIZATION_MATRIX: list[dict[str, str]] = [
    {"domain": "health", "stored": "yes", "in_context": "life_state", "drives_concern": "no", "drives_action": "life_state"},
    {"domain": "places_gps", "stored": "yes_names", "in_context": "2d", "drives_concern": "no", "drives_action": "life_state"},
    {"domain": "recordings", "stored": "transcript", "in_context": "48h_excerpt", "drives_concern": "no", "drives_action": "review"},
    {"domain": "computer_aw", "stored": "events", "in_context": "today", "drives_concern": "no", "drives_action": "life_state"},
    {"domain": "phone_screen", "stored": "events", "in_context": "today_yday", "drives_concern": "no", "drives_action": "life_state"},
    {"domain": "journal_history", "stored": "yes", "in_context": "no_default", "drives_concern": "no", "drives_action": "recall"},
    {"domain": "mail", "stored": "yes", "in_context": "mail_todo_block", "drives_concern": "via_seed", "drives_action": "mail_tools"},
    {"domain": "qq", "stored": "events", "in_context": "said_digest", "drives_concern": "no", "drives_action": "day_talk"},
]


def utilization_audit() -> dict[str, Any]:
    return {
        "ok": True,
        "note": "入库≠进判断；本模块把高信号蒸馏进 concerns，并提供按需 recall。",
        "matrix": UTILIZATION_MATRIX,
        "constraints": [
            "sealed/mail 不放松",
            "QQ heard 只作背景统计",
            "place_visits 无经纬度",
            "不每轮灌全量历史",
        ],
    }


def _clip(text: str, n: int) -> str:
    s = " ".join((text or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _key(prefix: str, raw: str) -> str:
    return f"{prefix}:{hashlib.sha1(raw.encode()).hexdigest()[:12]}"


def qualify_state_inference(
    evidence_refs: list[str],
    *,
    counter_examples: list[str] | None = None,
    multi_domain_unverified: bool = False,
) -> dict[str, Any]:
    """为跨源生活感知与状态推断补齐来源引用、反例与不确定性限定，防止把异源同日巧合强行因果归因。"""
    clean_ev = [str(r).strip() for r in (evidence_refs or []) if str(r).strip()]
    clean_ce = [str(c).strip() for c in (counter_examples or []) if str(c).strip()]
    unc_bits: list[str] = []
    if not clean_ev:
        unc_bits.append("缺乏直接证据引用")
    if multi_domain_unverified:
        unc_bits.append("异源同日记录共现不等于因果关联，未经本人确认")
    if clean_ce:
        unc_bits.append("存在本人纠正或反例记录")
    return {
        "evidence_refs": clean_ev,
        "counter_examples": clean_ce,
        "uncertain": bool(not clean_ev or multi_domain_unverified or clean_ce),
        "uncertainty_note": "；".join(unc_bits) if unc_bits else "基于单源摘录的初步观察，非本人定论",
    }


async def _from_mail(conn: asyncpg.Connection, sealer: Sealer, today_d: date) -> list[dict[str, Any]]:
    pack = await mail_projection.info_today(conn, sealer, today_d)
    out: list[dict[str, Any]] = []
    for g in (pack.get("todo") or [])[:MAIL_CAP]:
        if not isinstance(g, dict):
            continue
        domain = str(g.get("domain") or "mail")
        kind = str(g.get("kind") or "todo")
        title = _clip(str(g.get("summary") or g.get("action") or f"{domain} 邮件待办"), 80)
        count = int(g.get("count") or 1)
        due = g.get("due") or ""
        key = f"mail:todo:{mail_projection.todo_key(domain, kind)}"
        why_bits = [f"source_extracted mail_info 待办组 {domain}/{kind}，约 {count} 封（非用户亲口确认）"]
        if due:
            why_bits.append(f"截止相关 {due}")
        why_bits.append(f"证据 ref=mail_todo:{domain}:{kind}")
        qual = qualify_state_inference([f"mail_todo:{domain}:{kind}"])
        out.append({
            "origin": "mail",
            "key": key[:120],
            "title": f"邮件待办：{title}",
            "why": "。".join(why_bits),
            "weight": 2.8 if due else 2.2,
            "evidence": [{"kind": "mail_todo", "ref": f"{domain}:{kind}", "trust": "source_extracted"}],
            "counter_examples": qual["counter_examples"],
            "uncertainty": qual["uncertainty_note"],
            "source": "mail",
        })
    return out


async def collect_life_mail(
    conn: asyncpg.Connection,
    sealer: Sealer,
    today_d: date,
    now_dt: datetime,
) -> dict[str, Any]:
    """仅保留真实结构化邮件待办输入；不再对未计算的 health/screen/recording/qq 伪造 ok=True，
    避免下游 sense_sync 把空候选误判成「来源正常且已解决」从而自动结案旧挂念。"""
    del now_dt
    sources: dict[str, dict[str, Any]] = {}
    try:
        mail_c = list(await _from_mail(conn, sealer, today_d) or [])[:MAIL_CAP]
        sources["mail"] = {"ok": True, "candidates": mail_c, "error": ""}
    except Exception as exc:  # noqa: BLE001
        mail_c = []
        sources["mail"] = {"ok": False, "candidates": None, "error": type(exc).__name__}
    return {"life": [], "mail": mail_c, "sources": sources}


async def life_candidates(
    conn: asyncpg.Connection,
    sealer: Sealer,
    today_d: date,
    now_dt: datetime,
) -> dict[str, list[dict[str, Any]]]:
    """兼容旧调用：只返回 life/mail 列表（失败源当作未贡献候选，不假装空来源可结案）。"""
    pack = await collect_life_mail(conn, sealer, today_d, now_dt)
    return {"life": list(pack.get("life") or []), "mail": list(pack.get("mail") or [])}


async def mail_todo_block(conn: asyncpg.Connection, sealer: Sealer, today_d: date, *, limit: int = 5) -> dict[str, Any]:
    """进 nijika_context 的轻量邮件待办块（不是全文信箱）。"""
    try:
        pack = await mail_projection.info_today(conn, sealer, today_d)
    except Exception as exc:  # noqa: BLE001
        return {"unavailable": f"{type(exc).__name__}：这次没取到"}
    todos = []
    for g in (pack.get("todo") or [])[:limit]:
        if not isinstance(g, dict):
            continue
        todos.append({
            "domain": g.get("domain") or "",
            "kind": g.get("kind") or "",
            "title": _clip(str(g.get("summary") or g.get("action") or ""), 100),
            "count": int(g.get("count") or 1),
            "due": g.get("due"),
            "trust": "source_extracted",
        })
    return {
        "todo": todos,
        "todo_total": int(pack.get("todo_total") or 0),
        "todo_more": int(pack.get("todo_more") or 0),
        "hint": "细节用 mail_info / mail_search / mail_read（mail 作用域）；结办用 mail_info_done。",
    }


async def qq_said_digest(conn: asyncpg.Connection, sealer: Sealer, today_d: date, *, limit: int = 6) -> dict[str, Any]:
    start = clock.start_of_day(today_d) - timedelta(days=1)   # 昨天和今天（用户时区）
    try:
        rows = await conn.fetch(
            """SELECT payload, received_at FROM events
               WHERE source='qq' AND kind='said' AND received_at >= $1
               ORDER BY received_at DESC LIMIT $2""",
            start, limit,
        )
        heard_n = int(await conn.fetchval(
            """SELECT count(*) FROM events WHERE source='qq' AND kind='heard' AND received_at >= $1""",
            start,
        ) or 0)
    except Exception as exc:  # noqa: BLE001
        return {"unavailable": f"{type(exc).__name__}：这次没取到"}
    lines = []
    for r in rows:
        try:
            raw = sealer.open(r["payload"]) if r["payload"] else ""
        except Exception:  # noqa: BLE001
            continue
        text = raw
        if raw.startswith("{"):
            try:
                import json
                obj = json.loads(raw)
                text = str(obj.get("text") or obj.get("content") or raw)
            except Exception:  # noqa: BLE001
                pass
        lines.append({
            "at": r["received_at"].isoformat() if r["received_at"] else None,
            "text": _clip(text, 80),
            "trust": "sensor_observed",
        })
    return {
        "said": lines,
        "heard_count_background_only": heard_n,
        "note": "heard 仅背景计数，不可当作设计约定或同学可引用原话。",
    }


async def recall(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    query: str,
    domains: list[str] | None = None,
    day: str = "",
    from_day: str = "",
    to_day: str = "",
    limit: int = 8,
    settings: Any = None,
    use_semantic: bool = True,
    nenrin: Any = None,
) -> dict[str, Any]:
    """按话题/日期检索日记、录音摘录、邮件摘要、QQ said、健康序列，以及账本、日历、人和往来、听歌、项目和派活、
    对话里的文件、年轮（计划阶段 3.3「一次问完的找」）。结果带引用，不灌全文。不指定 domains 时每个域最多给 3 条。

    日记走 life_recall（跨年扫描 + 可选 Hindsight 核原文）；不再只扫最近 80 篇。
    """
    from . import life_recall, wechat_archive

    q = " ".join((query or "").split())
    if not q or len(q) > 200:
        raise ValueError("query 要 1–200 字")
    asked = {d.strip().lower() for d in (domains or []) if d and d.strip()}
    wanted = asked or set(ALL_DOMAINS)
    if not cognition_retrieval.retrieval_v2_enabled(settings):
        wanted = {d for d in wanted if d != "portrait"}
    lim = max(1, min(int(limit or 12), 50))
    on = life_sense.parse_day(day) if day else None
    from_d = life_sense.parse_day(from_day) if from_day else None
    to_d = life_sense.parse_day(to_day) if to_day else None
    hits: list[dict[str, Any]] = []
    journal_meta: dict[str, Any] = {}
    briefs_meta: dict[str, Any] = {}
    unavailable: dict[str, str] = {}

    if "journal" in wanted:
        jpack = await life_recall.recall_journals(
            conn, sealer, q,
            day=day, from_day=from_day, to_day=to_day, limit=min(lim, JOURNAL_HIT_LIMIT),
            settings=settings, use_semantic=use_semantic,
        )
        journal_meta = {
            "keyword": jpack.get("keyword"),
            "semantic": jpack.get("semantic"),
            "note": jpack.get("note"),
        }
        hits.extend(jpack.get("hits") or [])

    if "briefs" in wanted:
        try:
            bpack = await recall_weekly_briefs(
                conn, sealer, q,
                on=on, from_d=from_d, to_d=to_d, limit=lim,
                content_terms_fn=life_recall.content_terms,
            )
            briefs_meta = {
                "scanned": bpack.get("scanned"),
                "has_time_range": bpack.get("has_time_range"),
                "n": len(bpack.get("hits") or []),
            }
            hits.extend(bpack.get("hits") or [])
        except Exception as exc:  # noqa: BLE001 — 单域故障不拖垮全库回忆
            unavailable["briefs"] = f"{type(exc).__name__}：这次没取到"

    recording_meta: dict[str, Any] = {}
    if "recording" in wanted:
        rpack = await life_recall.recall_recordings(
            conn, sealer, q, day=day, from_day=from_day, to_day=to_day, limit=lim,
        )
        recording_meta = {
            "scanned_recordings": rpack.get("scanned_recordings"),
            "scan_truncated": rpack.get("scan_truncated"),
            "empty_corpus": rpack.get("empty_corpus"),
            "note": rpack.get("note"),
        }
        hits.extend(rpack.get("hits") or [])

    if "mail" in wanted:
        try:
            anchor_day = min((d for d in (on, from_d) if d is not None), default=None)
            if anchor_day is not None:
                mail_days = max(14, min(400, (clock.today() - anchor_day).days + 7))
            else:
                mail_days = 90
            items = await mail_projection.info(conn, sealer, days=mail_days, todo=False, limit=120, include_suppressed=True)
            ql = q.lower()
            parts = [p for p in re.split(r"[\s,，、|+]+", ql) if len(p) >= 2]
            for it in items:
                blob = " ".join(str(it.get(k) or "") for k in ("summary", "action", "sender", "subject", "kind")).lower()
                if ql not in blob and not (parts and any(p in blob for p in parts)):
                    continue
                hits.append({
                    "domain": "mail",
                    "ref": f"mail:{it.get('id') or it.get('message_id')}",
                    "on_date": str(it.get("received_at") or "")[:10] or None,
                    "excerpt": _clip(str(it.get("summary") or it.get("action") or ""), RECALL_BODY_CHARS),
                    "trust": "source_extracted",
                })
        except Exception as exc:  # noqa: BLE001 — 单域故障不拖垮全库回忆
            unavailable["mail"] = f"{type(exc).__name__}：这次没取到"

    if "qq" in wanted:
        try:
            import json as _json

            rows = await conn.fetch(
                """SELECT id, payload, received_at FROM events
                   WHERE source='qq' AND kind='said' AND received_at >= now() - interval '90 days'
                   ORDER BY received_at DESC LIMIT 200"""
            )
            ql = q.lower()
            parts = [p for p in re.split(r"[\s,，、|+]+", ql) if len(p) >= 2]
            for r in rows:
                try:
                    raw = sealer.open(r["payload"]) if r["payload"] else ""
                except Exception:  # noqa: BLE001
                    continue
                text = raw
                if raw.startswith("{"):
                    try:
                        obj = _json.loads(raw)
                        if isinstance(obj, dict):
                            text = " ".join(str(obj.get(k) or "") for k in ("text", "content", "message") if obj.get(k)) or raw
                    except ValueError:
                        pass
                tl = text.lower()
                if ql not in tl and not (parts and any(p in tl for p in parts)):
                    continue
                hits.append({
                    "domain": "qq",
                    "ref": f"qq:said:{r['id']}",
                    "on_date": r["received_at"].date().isoformat() if r["received_at"] else None,
                    "excerpt": _clip(text, RECALL_BODY_CHARS),
                    "trust": "sensor_observed",
                })
        except Exception as exc:  # noqa: BLE001 — 单域故障不拖垮全库回忆
            unavailable["qq"] = f"{type(exc).__name__}：这次没取到"

    if "health" in wanted:
        try:
            block = await life_sense.health_block(conn, on or clock.today())
            for m in block.get("metrics") or []:
                kind_s = str(m.get("kind") or "")
                if q not in kind_s and q.lower() not in kind_s.lower():
                    if not any(p in kind_s for p in re.split(r"[\s,，、]+", q) if len(p) >= 1):
                        continue
                hits.append({
                    "domain": "health",
                    "ref": f"health:{m.get('kind')}:{m.get('on_date')}",
                    "on_date": m.get("on_date"),
                    "excerpt": _clip(
                        f"{m.get('kind')}={m.get('value')}{m.get('unit') or ''} anomaly={m.get('anomaly')} {m.get('shift') or ''}",
                        200,
                    ),
                    "trust": "sensor_observed",
                })
        except Exception as exc:  # noqa: BLE001 — 单域故障不拖垮全库回忆
            unavailable["health"] = f"{type(exc).__name__}：这次没取到"

    wechat_meta: dict[str, Any] = {}
    if "wechat" in wanted:
        try:
            wpack = await wechat_archive.search_sessions(
                conn, sealer, q,
                on=on, from_day=from_d, to_day=to_d, limit=lim,
                overview_allowed=("wechat" in asked),
            )
            wechat_meta = {
                "scanned": wpack.get("scanned"),
                "scan_truncated": wpack.get("scan_truncated"),
                "empty_corpus": wpack.get("empty_corpus"),
            }
            hits.extend(wpack.get("hits") or [])
        except Exception as exc:  # noqa: BLE001 — 一个域读不到，不拖垮别的域
            unavailable["wechat"] = f"{type(exc).__name__}：这次没取到"

    if "chat" in wanted:
        try:
            hits.extend(await _recall_chat_messages(conn, sealer, q, on=on, from_day=from_d, to_day=to_d, limit=lim))
        except Exception as exc:  # noqa: BLE001 — 一个域读不到，不拖垮别的域
            unavailable["chat"] = f"{type(exc).__name__}：这次没取到"

    for dom in MORE_DOMAINS:
        if dom not in wanted:
            continue
        try:
            if dom == "portrait":
                if not cognition_retrieval.retrieval_v2_enabled(settings):
                    continue
                hits.extend(await cognition_retrieval.recall_portrait_domain(conn, sealer, q, settings=settings, limit=MORE_CAP))
            else:
                hits.extend(await _MORE[dom](conn, sealer, q, on=on, nenrin=nenrin))
        except Exception as exc:  # noqa: BLE001 — 一个域读不到，不拖垮别的域
            unavailable[dom] = f"{type(exc).__name__}：这次没取到"
    if asked:
        if len(asked) > 1 and len(hits) > lim:
            seen_dom: set[str] = set()
            first_each: list[dict[str, Any]] = []
            rest: list[dict[str, Any]] = []
            for h in hits:
                dom_k = str(h.get("domain") or "")
                if dom_k not in seen_dom:
                    seen_dom.add(dom_k)
                    first_each.append(h)
                else:
                    rest.append(h)
            picked = (first_each + rest)[:lim]
        else:
            picked = hits[:lim]
    else:   # 一次问完：每个域最多 PER_DOMAIN 条，按域的顺序排
        per: dict[str, int] = {}
        picked = []
        for h in hits:
            if per.get(h["domain"], 0) < PER_DOMAIN:
                per[h["domain"]] = per.get(h["domain"], 0) + 1
                picked.append(h)
    attach_recall_witness(picked)
    out: dict[str, Any] = {
        "ok": True,
        "query": q,
        "day": on.isoformat() if on else "",
        "from_day": from_day or "",
        "to_day": to_day or "",
        "domains": sorted(wanted),
        "as_of": clock.now().isoformat(timespec="minutes"),   # 计划阶段 3.6：检索做的时候
        "hits": picked,
        "hit_count": len(picked),
        "note": (
            "摘录可引用；日记=user_confirmed（observation 除外）；周回顾=nijika_digest（按事件覆盖窗 event_window 纳入，ref=brief:<id>，须核对段落内事件日期）；"
            "健康/QQ=sensor_observed；邮件/录音/微信摘录=source_extracted。"
            "只依据命中的真实证据回答，来源没写的事和细节不要脑补或编造；没有相关证据或不足以回答时，直接自然说没想起来或手头没记到。"
            "hit.witness 仅作视角线索（标签本身也可能出错，不可当作亲历证据）："
            "不把读自日记/周报/档案/外部记录的事说成当时在场亲历，但也不要每次回忆都机械报幕「根据你的日记/年轮」，自然融入即可，仅在易混淆在场与听说时轻柔带过。"
            "语义与原文不一致时 hit.uncertain=true，以 excerpt / verify 回原文。"
        ),
    }
    if journal_meta:
        out["journal"] = journal_meta
    if briefs_meta:
        out["briefs"] = briefs_meta
    if recording_meta:
        out["recording"] = recording_meta
    if wechat_meta:
        out["wechat"] = wechat_meta
    if unavailable:
        out["unavailable"] = unavailable
    return out


# ---------- 计划阶段 3.3：「找」多出来的几个域（每个域只读它自己的出处，最多给 MORE_CAP 条） ----------
ALL_DOMAINS = ("journal", "briefs", "portrait", "recording", "mail", "wechat", "qq", "chat", "health", "ledger", "calendar", "people", "music", "cinema", "projects", "files", "nenrin")
MORE_DOMAINS = ("portrait", "ledger", "calendar", "people", "music", "cinema", "projects", "files", "nenrin")
PER_DOMAIN = 10
MORE_CAP = 16


def effective_recall_domains(
    wanted: set[str] | list[str] | tuple[str, ...] | None,
    allowed: set[str] | frozenset[str],
    *,
    has_time_range: bool = False,
) -> list[str]:
    """计算受权后的实际检索域：带时间范围的个人日记经历回忆在已获 briefs 权限时一并纳入周回顾。"""
    req = list(wanted) if wanted else list(ALL_DOMAINS)
    if has_time_range and "journal" in req and "briefs" not in req and "briefs" in allowed:
        req.append("briefs")
    return [d for d in req if d in allowed]


def _hit_text(text: str, q: str) -> bool:
    low, ql = (text or "").lower(), q.lower()
    return ql in low or any(p in low for p in re.split(r"[\s,，、。]+", ql) if len(p) >= 2)


_WITNESS_BY_DOMAIN: dict[str, str] = {
    "journal": "user_diary",
    "briefs": "weekly_brief",
    "portrait": "user_profile",
    "nenrin": "shared_archive",
    "chat": "direct_chat",
    "wechat": "external_record",
    "qq": "external_record",
    "mail": "external_record",
    "recording": "external_record",
}


CHAT_RECALL_SCAN_LIMIT = 4000
_CHAT_SPECIFIC_TOKEN_RE = re.compile(r"[0-9\u30a0-\u30ff]{2,}|[a-z0-9._%+-]+@[a-z0-9.-]+", re.I)


def _extract_chat_parts_text(sealer: Sealer, raw_parts: Any) -> str:
    """从 chat_messages.parts（可能经 Sealer 加密）提取纯文本。"""
    if not raw_parts:
        return ""
    val: Any = raw_parts
    if isinstance(val, str):
        val = sealer.open(val)
        if isinstance(val, str):
            s = val.strip()
            if s.startswith("[") or s.startswith("{"):
                try:
                    val = json.loads(s)
                except ValueError:
                    return s
            else:
                return s
    if isinstance(val, list):
        chunks: list[str] = []
        for p in val:
            if isinstance(p, dict):
                if p.get("type") in (None, "", "text"):
                    t = str(p.get("text") or "").strip()
                    if t:
                        chunks.append(t)
            elif isinstance(p, str) and p.strip():
                chunks.append(p.strip())
        return "\n".join(chunks)
    if isinstance(val, dict):
        return str(val.get("text") or "").strip()
    return ""


def _split_chat_query_tokens(q: str) -> list[str]:
    raw_parts = [p.strip().lower() for p in re.split(r"[\s,，、。/|]+", q or "") if p.strip()]
    toks: list[str] = []
    seen: set[str] = set()
    for p in raw_parts:
        if p in ("or", "and", "not"):
            continue
        if len(p) < 2:
            continue
        if p not in seen:
            seen.add(p)
            toks.append(p)
    if not toks and (q or "").strip():
        toks.append((q or "").strip().lower())
    return toks


async def _recall_chat_messages(
    conn: asyncpg.Connection,
    sealer: Sealer,
    q: str,
    *,
    on: date | None,
    from_day: date | None,
    to_day: date | None,
    limit: int,
) -> list[dict[str, Any]]:
    """按关键词或日期范围检索箱庭本人历史聊天（chat_messages），支持多词 OR 打分与时间过滤。"""
    tz = clock.zone()
    where = [
        "m.role IN ('user', 'assistant')",
        "coalesce(m.author, '') NOT LIKE 'agent:%'",
        "NOT EXISTS (SELECT 1 FROM persona_cards p WHERE p.thread_id = m.thread_id)",
    ]
    args: list[Any] = []
    if on is not None:
        lo = datetime.combine(on, time.min, tz)
        hi = lo + timedelta(days=1)
        args.extend([lo, hi])
        where.append(f"m.created_at >= ${len(args)-1} AND m.created_at < ${len(args)}")
    else:
        if from_day is not None:
            args.append(datetime.combine(from_day, time.min, tz))
            where.append(f"m.created_at >= ${len(args)}")
        if to_day is not None:
            args.append(datetime.combine(to_day + timedelta(days=1), time.min, tz))
            where.append(f"m.created_at < ${len(args)}")

    lim = max(1, min(int(limit or 10), 20))
    args.append(CHAT_RECALL_SCAN_LIMIT)
    rows = await conn.fetch(
        f"""SELECT m.id, m.thread_id, m.role, m.parts, m.created_at
            FROM chat_messages m
            WHERE {' AND '.join(where)}
            ORDER BY m.id DESC
            LIMIT ${len(args)}""",
        *args,
    )
    ql = (q or "").strip().lower()
    toks = _split_chat_query_tokens(ql)
    scored: list[tuple[int, float, dict[str, Any]]] = []
    for r in rows:
        text = _extract_chat_parts_text(sealer, r["parts"])
        if not text or text.startswith("【验收】"):
            continue
        low = text.lower()
        score = 0
        if ql:
            if ql in low:
                score += 100
            matched = 0
            for tok in toks:
                if tok in low:
                    matched += 1
                    score += 15 if _CHAT_SPECIFIC_TOKEN_RE.search(tok) else 10
            if score == 0:
                continue
            if matched > 1:
                score += matched * 5
        elif on is None and from_day is None and to_day is None:
            continue

        role = str(r["role"] or "user")
        if role == "user":
            score += 4
        created = r["created_at"]
        local_dt = created.astimezone(tz) if isinstance(created, datetime) else None
        on_date = local_dt.date().isoformat() if local_dt else None
        hm = local_dt.strftime("%Y-%m-%d %H:%M") if local_dt else ""
        who_label = "kumo" if role == "user" else "小夏"
        ts_val = created.timestamp() if isinstance(created, datetime) else 0.0
        scored.append((
            score,
            ts_val,
            {
                "domain": "chat",
                "ref": f"chat:{r['thread_id']}:{r['id']}",
                "on_date": on_date,
                "role": role,
                "excerpt": _clip(f"[{who_label} {hm}] {text}", RECALL_BODY_CHARS),
                "trust": "user_confirmed" if role == "user" else "system_record",
                "witness": "direct_chat",
            },
        ))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in scored[:lim]]


def attach_recall_witness(hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """RoleWorld #186 视角轻标尺：标明命中源自日记/档案/外部记录而非当面亲历，不动条数与排序。"""
    for h in hits:
        if isinstance(h, dict) and not h.get("witness"):
            dom = str(h.get("domain") or "").strip().lower()
            h["witness"] = _WITNESS_BY_DOMAIN.get(dom, "system_record")
    return hits


async def _more_ledger(conn: asyncpg.Connection, sealer: Sealer, q: str, *, on: date | None, nenrin: Any) -> list[dict[str, Any]]:
    since = (on or clock.today()) - timedelta(days=0 if on else 365)
    rows = await _domains.list_items(conn, _domains.COLLECTIONS["transactions"], sealer, since=since, until=on, limit=2000)
    out = []
    for r in rows:
        blob = " ".join(str(r.get(k) or "") for k in ("merchant", "category", "note", "book"))
        if _hit_text(blob, q):
            out.append({"domain": "ledger", "ref": f"transactions:{r['id']}", "on_date": r.get("on_date"),
                        "excerpt": _clip(f"{r.get('on_date')} {r.get('merchant') or ''} {r.get('direction') or ''} {r.get('amount')} {r.get('currency') or ''} {r.get('category') or ''} {r.get('note') or ''}".strip(), 200),
                        "trust": "user_recorded"})
            if len(out) >= MORE_CAP:
                break
    return out


async def _more_calendar(conn: asyncpg.Connection, sealer: Sealer, q: str, *, on: date | None, nenrin: Any) -> list[dict[str, Any]]:
    tz = ZoneInfo("Asia/Tokyo")
    now_dt = datetime.now(tz)
    win_lo = datetime.combine(on, time.min, tz) if on else (now_dt - timedelta(days=365))
    win_hi = (win_lo + timedelta(days=1)) if on else (now_dt + timedelta(days=180))
    rows = await conn.fetch(
        """SELECT * FROM calendar_events
           WHERE status <> 'cancelled' AND start_at < $2
             AND (end_at > $1 OR (end_at IS NULL AND start_at >= $1) OR raw_ics <> '')
           ORDER BY (raw_ics <> '') DESC, abs(extract(epoch FROM start_at - now())) LIMIT 3000""",
        win_lo,
        win_hi,
    )
    expanded = ics_recurrence.expand_calendar_rows_in_window(rows, sealer, win_lo, win_hi, tz_name="Asia/Tokyo")
    out = []
    for r in expanded:
        e = calendar_hub.serialize_event_row(r, sealer, tz)
        if on and e["date"] != on.isoformat():
            continue
        if _hit_text(f"{e['title']} {e['location']} {e['description']}", q):
            out.append({"domain": "calendar", "ref": f"calendar:{e['id']}", "on_date": e["date"],
                        "excerpt": _clip(f"{e['date']} {e['start_time'] or '全天'} {e['title']} {e['location']}".strip(), 200), "trust": "source_synced"})
            if len(out) >= MORE_CAP:
                break
    return out


async def _more_people(conn: asyncpg.Connection, sealer: Sealer, q: str, *, on: date | None, nenrin: Any) -> list[dict[str, Any]]:
    people = await _domains.list_items(conn, _domains.COLLECTIONS["people"], sealer, limit=1000)
    names = {p["id"]: p.get("name") or "" for p in people}
    out = []
    for p in people:
        if _hit_text(" ".join(str(p.get(k) or "") for k in ("name", "aka", "relation", "note")), q):
            out.append({"domain": "people", "ref": f"people:{p['id']}", "on_date": None,
                        "excerpt": _clip(f"{p.get('name')}（{p.get('relation') or '没写关系'}）{p.get('note') or ''}", 200), "trust": "user_recorded"})
    inter = await _domains.list_items(conn, _domains.COLLECTIONS["interactions"], sealer, since=on, until=on, limit=1000)
    for it in inter:
        who = names.get(it.get("person_id"), "")
        if _hit_text(f"{who} {it.get('summary') or ''}", q):
            out.append({"domain": "people", "ref": f"interactions:{it['id']}", "on_date": it.get("on_date"),
                        "excerpt": _clip(f"{it.get('on_date')} 和{who}：{it.get('summary') or ''}", 200), "trust": "user_recorded"})
    return out[:MORE_CAP]


async def _more_music(conn: asyncpg.Connection, sealer: Sealer, q: str, *, on: date | None, nenrin: Any) -> list[dict[str, Any]]:
    provider = domain_registry.get_recall_provider("music")
    if provider is None:
        return []
    return await provider(conn, _hit_text, q, on=on, cap=MORE_CAP)


async def _more_cinema(conn: asyncpg.Connection, sealer: Sealer, q: str, *, on: date | None, nenrin: Any) -> list[dict[str, Any]]:
    provider = domain_registry.get_recall_provider("cinema")
    if provider is None:
        return []
    return await provider(conn, _hit_text, q, on=on, cap=MORE_CAP)


async def _more_projects(conn: asyncpg.Connection, sealer: Sealer, q: str, *, on: date | None, nenrin: Any) -> list[dict[str, Any]]:
    out = []
    for r in await conn.fetch("SELECT project, status, stage_summary, updated_at FROM project_digests ORDER BY updated_at DESC NULLS LAST LIMIT 60"):
        if _hit_text(f"{r['project']} {r['stage_summary']}", q):
            out.append({"domain": "projects", "ref": f"project:{r['project']}", "on_date": r["updated_at"].date().isoformat() if r["updated_at"] else None,
                        "excerpt": _clip(f"{r['project']}（{r['status']}）{r['stage_summary'] or ''}", 240), "trust": "agent_digest"})
    for r in await conn.fetch("SELECT id, project, title, summary, state, created_at FROM dev_deliverables ORDER BY id DESC LIMIT 300"):
        if _hit_text(f"{r['project']} {r['title']} {r['summary']}", q):
            out.append({"domain": "projects", "ref": f"deliverable:{r['id']}", "on_date": r["created_at"].date().isoformat() if r["created_at"] else None,
                        "excerpt": _clip(f"{r['project']} 派活 #{r['id']}（{r['state']}）{r['title'] or ''}：{r['summary'] or ''}", 240), "trust": "agent_report"})
    return out[:MORE_CAP]


def _parse_attachment_uuid(raw_id: str) -> uuid.UUID | None:
    s = (raw_id or "").strip()
    for pfx in ("attachment:", "chat_attachment:", "butler_attachment:"):
        if s.startswith(pfx):
            s = s[len(pfx):].strip()
            break
    try:
        return uuid.UUID(s)
    except (ValueError, AttributeError, TypeError):
        return None


async def _attachment_segment(
    conn: asyncpg.Connection, sealer: Sealer, att_uuid: uuid.UUID, start: int, end: int | None
) -> dict[str, Any] | None:
    row = await conn.fetchrow(
        "SELECT id, name, extracted, method, images_sealed FROM chat_attachments WHERE id = $1", att_uuid
    )
    if not row:
        return None
    aid = str(row["id"])
    name = sealer.open(row["name"]) if row["name"] else ""
    text = sealer.open(row["extracted"]) if row["extracted"] else ""
    meta: dict[str, Any] = {"ref": f"attachment:{aid}", "name": name, "method": row["method"] or ""}
    if row["images_sealed"] and (not text or text == attachments.EMPTY_IMAGE_FALLBACK):
        imgs = await attachments.context_images(conn, sealer, [aid], max_images=1)
        if imgs:
            out: dict[str, Any] = {**meta, "ok": True, "image": imgs[0], "trust": "source_extracted"}
            if text:
                out.update(excerpt=text, start=0, end=len(text), extracted_chars=len(text))
            return out
    if not text:
        return {**meta, "ok": False, "error": "no_extracted_text"}
    s = min(len(text), max(0, start))
    e = max(s, min(len(text), s + 4000, end if end is not None else len(text)))
    return {
        **meta, "ok": True, "excerpt": text[s:e], "start": s, "end": e,
        "extracted_chars": len(text), "trust": "source_extracted",
    }


async def file_segment(conn: asyncpg.Connection, sealer: Sealer, file_id: str, start: int, end: int | None, *, blob_dir: str | None = None):
    """Use the same sealed source as file search, with stable character offsets (chat_files + legacy chat_attachments)."""
    raw = (file_id or "").strip()
    if raw.startswith(("attachment:", "chat_attachment:", "butler_attachment:")):
        att_u = _parse_attachment_uuid(raw)
        if att_u is None:
            return {"ok": False, "error": "missing_source"}
        got = await _attachment_segment(conn, sealer, att_u, start, end)
        return got if got is not None else {"ok": False, "error": "missing_source"}

    fid = raw.removeprefix("chat_file:")
    row = await conn.fetchrow("SELECT name, mime, text FROM chat_files WHERE id=$1", fid)
    if not row:
        if not raw.startswith("chat_file:") and (att_u := _parse_attachment_uuid(fid)) is not None:
            got = await _attachment_segment(conn, sealer, att_u, start, end)
            if got is not None:
                return got
        return {"ok": False, "error": "missing_source"}
    meta = {"ref": f"chat_file:{fid}", "name": sealer.open(row["name"]), "mime": row["mime"]}
    if row["mime"].startswith("image/"):
        images = await plain_chat.files_images(conn, sealer, [fid], limit=1, blob_dir=blob_dir)
        if not images:
            return {**meta, "ok": False, "error": "missing_source"}
        return {**meta, "ok": True, "image": images[0]}
    if row["mime"].startswith(("audio/", "video/")):
        return await nijika_artifacts.segment(conn, sealer, fid, start, end, blob_dir=blob_dir)
    text = sealer.open(row["text"]) if row["text"] else ""
    if not text:
        return {**meta, "ok": False, "error": "no_extracted_text"}
    start = min(len(text), max(0, start))
    end = max(start, min(len(text), start + 4000, end if end is not None else len(text)))
    return {
        **meta, "ok": True, "excerpt": text[start:end], "start": start, "end": end,
        "extracted_chars": len(text), "trust": "source_extracted",
    }


async def _more_files(conn: asyncpg.Connection, sealer: Sealer, q: str, *, on: date | None, nenrin: Any) -> list[dict[str, Any]]:
    out = []
    ql = q.lower()
    for r in await conn.fetch("SELECT id, name, mime, text, created_at FROM chat_files ORDER BY created_at DESC LIMIT 300"):
        if on and r["created_at"] and r["created_at"].date() != on:
            continue
        name = sealer.open(r["name"]) if r["name"] else ""
        text = sealer.open(r["text"]) if r["text"] else ""
        if _hit_text(name, q) or _hit_text(text[:20000], q):
            at = text.lower().find(ql)
            snippet = text[max(0, at - 60):at + 160] if at >= 0 else text[:200]
            out.append({"domain": "files", "ref": f"chat_file:{r['id']}", "on_date": r["created_at"].date().isoformat() if r["created_at"] else None,
                        "excerpt": _clip(f"{name}：{snippet}", 260), "trust": "user_shared"})
            if len(out) >= MORE_CAP:
                return out
    for r in await conn.fetch("SELECT id, name, extracted, created_at FROM chat_attachments ORDER BY created_at DESC LIMIT 300"):
        if on and r["created_at"] and r["created_at"].date() != on:
            continue
        name = sealer.open(r["name"]) if r["name"] else ""
        text = sealer.open(r["extracted"]) if r["extracted"] else ""
        if _hit_text(name, q) or _hit_text(text[:20000], q):
            at = text.lower().find(ql)
            snippet = text[max(0, at - 60):at + 160] if at >= 0 else text[:200]
            out.append({"domain": "files", "ref": f"attachment:{r['id']}", "on_date": r["created_at"].date().isoformat() if r["created_at"] else None,
                        "excerpt": _clip(f"{name}：{snippet}", 260), "trust": "user_shared"})
            if len(out) >= MORE_CAP:
                break
    return out


async def _more_nenrin(conn: asyncpg.Connection, sealer: Sealer, q: str, *, on: date | None, nenrin: Any) -> list[dict[str, Any]]:
    if nenrin is None:
        return []
    res = await nenrin.call_tool("search_facts", query=q, limit=MORE_CAP)
    facts = [f for f in ((res or {}).get("facts") or []) if isinstance(f, dict)]
    if hasattr(nenrin, "annotate_with_crossrefs"):
        facts = await nenrin.annotate_with_crossrefs(facts, inject_cross_project=True, max_injected=3)
    else:
        facts = _nenrin.resolve_fact_crossrefs(facts, inject_cross_project=False, max_injected=0)
    out: list[dict[str, Any]] = []
    for f in facts[:MORE_CAP]:
        item: dict[str, Any] = {
            "domain": "nenrin",
            "ref": f"nenrin:{f.get('id')}",
            "on_date": f.get("evidence_date"),
            "source_kind": f.get("source_kind"),
            "version": f.get("version"),
            "trust": "shared_memory",
            "excerpt": _nenrin.format_fact_with_crossref(f, clip=300),
        }
        if f.get("overridden_by"):
            item["overridden_by"] = f["overridden_by"]
        if f.get("overrides_ids"):
            item["overrides_ids"] = f["overrides_ids"]
        if f.get("crossref_injected"):
            item["crossref_injected"] = True
        if f.get("scope_narrowed"):
            item["scope_narrowed"] = True
        out.append(item)
    return out


_MORE = {"ledger": _more_ledger, "calendar": _more_calendar, "people": _more_people, "music": _more_music, "cinema": _more_cinema,
         "projects": _more_projects, "files": _more_files, "nenrin": _more_nenrin}


async def apply_verify_to_concern(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    concern_key: str,
    outcome: str,
    summary: str,
    evidence: str,
    item_id: int | None,
    now: datetime,
    evidence_class: str = "",
) -> dict[str, Any] | None:
    """派活核验结果写回挂念（真源在 PG，不只靠后台摘要）。"""
    key = (concern_key or "").strip()
    if not key:
        return None
    from . import heart

    r = await conn.fetchrow("SELECT * FROM concerns WHERE key=$1 FOR UPDATE", key[:120])
    if r is None:
        return None
    from . import intent_loop

    layer = f"/{evidence_class}" if evidence_class else ""
    if r["status"] == "paused":
        note = f"关联派活 #{item_id} 结果 {outcome}{layer}，但关注已暂停，只记不推进"
    else:
        note = f"关联派活 #{item_id} 核验 {outcome}{layer}：{summary}"
    new_log = heart._log_add(sealer, r["log"], "verify", _clip(note + ("；" + evidence if evidence else ""), 400), now)  # noqa: SLF001
    progress = intent_loop.goal_progress_after_verify(
        outcome=outcome, evidence_class=evidence_class or "", concern_status=r["status"],
    )
    view = sealer.seal(_clip(f"[{outcome}{layer}] {summary}｜{progress['next']}", 1500))
    status = r["status"]
    next_look = r["next_look"]
    waiting = ""
    if status != "paused":
        if outcome == "done":
            waiting = sealer.seal("关联派活已核验完成")
        elif outcome in ("failed", "unclear"):
            waiting = sealer.seal("关联派活未完成，待决定重试或换路")
        elif outcome == "cancelled":
            waiting = sealer.seal("关联派活已取消")
    updated = await conn.fetchrow(
        """UPDATE concerns SET view=$2, log=$3, waiting_for=$4, status=$5, next_look=$6,
               weight=CASE WHEN $7::text IN ('failed','unclear') THEN greatest(weight, 3.0) ELSE weight END,
               updated_at=now()
           WHERE id=$1 RETURNING *""",
        int(r["id"]),
        view,
        new_log,
        waiting if waiting else r["waiting_for"],
        status,
        next_look,
        outcome,
    )
    return heart._open(sealer, updated)  # noqa: SLF001


confirm_cards.set_verify_concern_hook(apply_verify_to_concern)
