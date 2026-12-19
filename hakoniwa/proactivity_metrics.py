"""主动性数据驱动度量闭环（Step 6.3：按来源分组统计真实接话率 + 候选拦截理由可观测性）。

职责：
1. `record_reach_decision(...)`：无侵入、幂等记录主动触达候选的放行（`sent`）与拦截（`suppressed`）决策；
   任何异常仅记录日志并由 SAVEPOINT 隔离，绝不阻断或改变既有主动触达/静默主链；
2. `build_proactivity_report(conn, *, days=14, now=None)`：
   - 融合 `proactivity_reach_decisions` 与历史 `her_reach_log`（按 `message_id` 去重，上线首日即具备历史基线）；
   - 按 `source` 分组统计 `candidates`、`sent`、`suppressed` 与拦截原因分布（`ops_split` / `dedupe` / `quiet_hours` / `muted` / `budget` 等）；
   - 关联 `chat_messages` 同线程真实用户回复时间戳，计算 2h / 12h 真实接话率与中位回复延迟（绝不伪造指标）；
   - 对发送 ≥ 5 条且 12h 接话率 < 10% 的来源标注 `low_engagement_candidate` 告警提示；
3. `build_routes(...)`：暴露只读 `GET /api/proactivity/metrics?days=14`（`owner_only=True`）。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from statistics import median
from typing import Any

import asyncpg
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from .auth import Principal

log = logging.getLogger("hakoniwa.proactivity_metrics")

VALID_DECISIONS = frozenset({"sent", "suppressed"})
DEFAULT_DAYS = 14
MAX_DAYS = 365
REPLY_WINDOW_SHORT_SECONDS = 2 * 3600
REPLY_WINDOW_LONG_SECONDS = 12 * 3600
LOW_ENGAGEMENT_MIN_SENT = 5
LOW_ENGAGEMENT_RATE_THRESHOLD = 0.10

_HELD_REASON_MAP: dict[str, str] = {
    "ops": "ops_split",
    "repeat": "dedupe",
    "no_change": "dedupe",
    "quiet": "quiet",
    "budget": "budget",
    "refused": "refused",
}


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    return now.astimezone(timezone.utc) if now.tzinfo else now.replace(tzinfo=timezone.utc)


def normalize_source(source: Any, *, fallback: str = "unknown") -> str:
    raw = str(source or "").strip().lower()
    if not raw:
        raw = str(fallback or "unknown").strip().lower()
    return (raw or "unknown")[:64]


def normalize_reason(reason: Any) -> str:
    raw = str(reason or "").strip().lower()
    if not raw:
        return ""
    return _HELD_REASON_MAP.get(raw, raw)[:64]


def primary_reach_source(sources: Any, tell_class: str = "") -> str:
    if isinstance(sources, (list, tuple)):
        for item in sources:
            clean = str(item or "").strip().lower()
            if clean:
                return clean[:64]
    elif isinstance(sources, str) and sources.strip():
        return sources.strip().lower()[:64]
    return normalize_source(tell_class, fallback="unknown")


async def record_reach_decision(
    conn: asyncpg.Connection,
    *,
    source: str,
    decision: str,
    reason: str = "",
    topic_key: str = "",
    tell_class: str = "",
    message_id: int | None = None,
    created_at: datetime | None = None,
    dedupe_window: timedelta | None = None,
) -> bool:
    """安全幂等记录一次候选触达决策（sent | suppressed）。写入失败绝不阻断或污染主链事务。

    传入正数 `dedupe_window` 且为 `suppressed` + 非空 `topic_key` 时，基于 PG 事务咨询锁 + 窗口查询做 DB 级防抖，
    确保轮询路径在同窗口/重启后至多落库 1 条决策记录。"""
    dec = str(decision or "").strip().lower()
    if dec not in VALID_DECISIONS:
        log.debug("proactivity_metrics: 忽略非法 decision=%r", decision)
        return False

    src = normalize_source(source, fallback=tell_class or "unknown")
    rsn = "" if dec == "sent" else normalize_reason(reason)
    tkey = str(topic_key or "").strip()[:160]
    tcls = str(tell_class or "").strip().lower()[:64]
    mid = int(message_id) if isinstance(message_id, int) and not isinstance(message_id, bool) and message_id > 0 else None
    ts = _utc_now(created_at) if created_at is not None else None
    use_dedupe = (
        isinstance(dedupe_window, timedelta)
        and dedupe_window.total_seconds() > 0
        and dec == "suppressed"
        and bool(tkey)
    )
    if use_dedupe and ts is None:
        ts = _utc_now()

    async def _insert() -> None:
        if use_dedupe:
            assert ts is not None and dedupe_window is not None
            lock_key = f"proactivity_dedupe:{src}:{dec}:{rsn}:{tkey}"
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", lock_key)
            dup = await conn.fetchval(
                """SELECT 1 FROM proactivity_reach_decisions
                   WHERE source = $1
                     AND decision = $2
                     AND reason = $3
                     AND topic_key = $4
                     AND created_at >= $5
                     AND created_at <= $6
                   LIMIT 1""",
                src,
                dec,
                rsn,
                tkey,
                ts - dedupe_window,
                ts + dedupe_window,
            )
            if dup:
                return
        if ts is not None:
            await conn.execute(
                """INSERT INTO proactivity_reach_decisions
                       (source, decision, reason, topic_key, tell_class, message_id, created_at)
                   VALUES ($1, $2, $3, $4, $5, $6, $7)
                   ON CONFLICT DO NOTHING""",
                src,
                dec,
                rsn,
                tkey,
                tcls,
                mid,
                ts,
            )
        else:
            await conn.execute(
                """INSERT INTO proactivity_reach_decisions
                       (source, decision, reason, topic_key, tell_class, message_id)
                   VALUES ($1, $2, $3, $4, $5, $6)
                   ON CONFLICT DO NOTHING""",
                src,
                dec,
                rsn,
                tkey,
                tcls,
                mid,
            )

    try:
        in_tx = bool(callable(getattr(conn, "is_in_transaction", None)) and conn.is_in_transaction())
        if (in_tx or use_dedupe) and hasattr(conn, "transaction"):
            async with conn.transaction():
                await _insert()
        else:
            await _insert()
        return True
    except Exception as exc:  # noqa: BLE001 — 观测记账绝不阻断主链
        log.debug("proactivity_metrics: 写入决策观测跳过 (%s: %s)", type(exc).__name__, exc)
        return False


def _rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator, 4)


def _median_stats(delays: list[float]) -> tuple[float | None, float | None]:
    if not delays:
        return None, None
    med_sec = float(median(delays))
    return round(med_sec, 1), round(med_sec / 60.0, 2)


async def _has_decisions_table(conn: asyncpg.Connection) -> bool:
    return bool(await conn.fetchval("SELECT to_regclass('public.proactivity_reach_decisions') IS NOT NULL"))


async def build_proactivity_report(
    conn: asyncpg.Connection,
    *,
    days: int = DEFAULT_DAYS,
    now: datetime | None = None,
) -> dict[str, Any]:
    """按来源分组聚合候选触达放行/拦截分布、2h/12h 真实用户接话率、中位回复延迟与低接话率告警。"""
    eff_days = max(1, min(int(days or DEFAULT_DAYS), MAX_DAYS))
    ref_now = _utc_now(now)
    window_start = ref_now - timedelta(days=eff_days)

    buckets: dict[str, dict[str, Any]] = {}

    def _bucket(src: str) -> dict[str, Any]:
        key = normalize_source(src)
        b = buckets.get(key)
        if b is None:
            b = {
                "source": key,
                "sent": 0,
                "suppressed": 0,
                "sent_tracked": 0,
                "replied_2h": 0,
                "replied_12h": 0,
                "reply_delays": [],
                "suppressed_by_reason": {},
            }
            buckets[key] = b
        return b

    seen_sent_msg_ids: set[int] = set()
    recorded_sent_rows: list[tuple[str, int | None]] = []

    if await _has_decisions_table(conn):
        dec_rows = await conn.fetch(
            """SELECT source, decision, reason, message_id
               FROM proactivity_reach_decisions
               WHERE created_at >= $1 AND created_at <= $2""",
            window_start,
            ref_now,
        )
        for r in dec_rows:
            src = normalize_source(r["source"])
            dec = str(r["decision"] or "").strip().lower()
            b = _bucket(src)
            if dec == "sent":
                b["sent"] += 1
                mid = int(r["message_id"]) if r["message_id"] is not None else None
                if mid is not None:
                    seen_sent_msg_ids.add(mid)
                recorded_sent_rows.append((src, mid))
            elif dec == "suppressed":
                b["suppressed"] += 1
                rsn = normalize_reason(r["reason"]) or "unspecified"
                b["suppressed_by_reason"][rsn] = b["suppressed_by_reason"].get(rsn, 0) + 1

    # 兼容窗口内尚未写入观测表的历史 her_reach_log 已发出消息（按 message_id 严格去重，避免双计）
    if await conn.fetchval("SELECT to_regclass('public.her_reach_log') IS NOT NULL"):
        legacy_sent_rows = await conn.fetch(
            """SELECT message_id, tell_class, sources
               FROM her_reach_log
               WHERE held = ''
                 AND message_id IS NOT NULL
                 AND created_at >= $1 AND created_at <= $2""",
            window_start,
            ref_now,
        )
        for r in legacy_sent_rows:
            mid = int(r["message_id"])
            if mid in seen_sent_msg_ids:
                continue
            seen_sent_msg_ids.add(mid)
            srcs = r["sources"] if isinstance(r["sources"], list) else []
            src = primary_reach_source(srcs, str(r["tell_class"] or ""))
            b = _bucket(src)
            b["sent"] += 1
            recorded_sent_rows.append((src, mid))

    # 基于真实 chat_messages 时间戳计算每个已发出 message_id 的首次同线程用户回复延迟（最多 12h 窗）
    tracked_ids = sorted(seen_sent_msg_ids)
    reply_map: dict[int, float | None] = {}
    if tracked_ids:
        reply_rows = await conn.fetch(
            """SELECT m.id AS message_id,
                      EXTRACT(EPOCH FROM (u.created_at - m.created_at)) AS delay_seconds
               FROM chat_messages m
               LEFT JOIN LATERAL (
                   SELECT cm.created_at
                   FROM chat_messages cm
                   WHERE cm.thread_id = m.thread_id
                     AND cm.role = 'user'
                     AND cm.created_at > m.created_at
                     AND cm.created_at <= LEAST($2::timestamptz, m.created_at + interval '12 hours')
                   ORDER BY cm.created_at ASC, cm.id ASC
                   LIMIT 1
               ) u ON TRUE
               WHERE m.id = ANY($1::bigint[])""",
            tracked_ids,
            ref_now,
        )
        for r in reply_rows:
            mid = int(r["message_id"])
            raw_delay = r["delay_seconds"]
            reply_map[mid] = float(raw_delay) if raw_delay is not None else None

    for src, mid in recorded_sent_rows:
        if mid is None or mid not in reply_map:
            continue
        b = _bucket(src)
        b["sent_tracked"] += 1
        delay = reply_map[mid]
        if delay is not None and delay >= 0.0:
            if delay <= REPLY_WINDOW_SHORT_SECONDS:
                b["replied_2h"] += 1
            if delay <= REPLY_WINDOW_LONG_SECONDS:
                b["replied_12h"] += 1
                b["reply_delays"].append(delay)

    all_delays: list[float] = []
    tot_sent = 0
    tot_suppressed = 0
    tot_tracked = 0
    tot_r2h = 0
    tot_r12h = 0
    tot_reasons: dict[str, int] = {}

    source_items: list[dict[str, Any]] = []
    alerts: list[dict[str, Any]] = []

    for b in buckets.values():
        sent = b["sent"]
        suppressed = b["suppressed"]
        candidates = sent + suppressed
        tracked = b["sent_tracked"]
        r2h = b["replied_2h"]
        r12h = b["replied_12h"]
        rate_2h = _rate(r2h, tracked)
        rate_12h = _rate(r12h, tracked)
        med_sec, med_min = _median_stats(b["reply_delays"])
        reasons_sorted = dict(sorted(b["suppressed_by_reason"].items(), key=lambda kv: (-kv[1], kv[0])))

        flags: list[str] = []
        if tracked >= LOW_ENGAGEMENT_MIN_SENT and rate_12h is not None and rate_12h < LOW_ENGAGEMENT_RATE_THRESHOLD:
            flags.append("low_engagement_candidate")
            alerts.append({
                "code": "low_engagement_candidate",
                "source": b["source"],
                "sent": sent,
                "sent_tracked": tracked,
                "replied_12h": r12h,
                "reply_rate_12h": rate_12h,
                "detail": (
                    f"来源 {b['source']} 近 {eff_days} 天发出 {tracked} 条可追踪触达，"
                    f"12h 真实接话率仅 {rate_12h * 100:.1f}%（< {LOW_ENGAGEMENT_RATE_THRESHOLD * 100:.0f}%），建议复核分流或静默策略。"
                ),
            })

        source_items.append({
            "source": b["source"],
            "candidates": candidates,
            "sent": sent,
            "suppressed": suppressed,
            "sent_tracked": tracked,
            "replied_2h": r2h,
            "replied_12h": r12h,
            "reply_rate_2h": rate_2h,
            "reply_rate_12h": rate_12h,
            "median_reply_seconds": med_sec,
            "median_reply_minutes": med_min,
            "suppressed_by_reason": reasons_sorted,
            "flags": flags,
        })

        tot_sent += sent
        tot_suppressed += suppressed
        tot_tracked += tracked
        tot_r2h += r2h
        tot_r12h += r12h
        all_delays.extend(b["reply_delays"])
        for rk, rv in reasons_sorted.items():
            tot_reasons[rk] = tot_reasons.get(rk, 0) + rv

    source_items.sort(key=lambda item: (-item["candidates"], -item["sent"], item["source"]))
    alerts.sort(key=lambda item: (item["reply_rate_12h"], -item["sent_tracked"], item["source"]))
    tot_med_sec, tot_med_min = _median_stats(all_delays)

    return {
        "ok": True,
        "days": eff_days,
        "window_start": window_start.isoformat(),
        "window_end": ref_now.isoformat(),
        "totals": {
            "candidates": tot_sent + tot_suppressed,
            "sent": tot_sent,
            "suppressed": tot_suppressed,
            "sent_tracked": tot_tracked,
            "replied_2h": tot_r2h,
            "replied_12h": tot_r12h,
            "reply_rate_2h": _rate(tot_r2h, tot_tracked),
            "reply_rate_12h": _rate(tot_r12h, tot_tracked),
            "median_reply_seconds": tot_med_sec,
            "median_reply_minutes": tot_med_min,
            "suppressed_by_reason": dict(sorted(tot_reasons.items(), key=lambda kv: (-kv[1], kv[0]))),
        },
        "sources": source_items,
        "alerts": alerts,
    }


def format_proactivity_report_text(report: dict[str, Any]) -> str:
    """将聚合报表格式化为适合 CLI 终端阅读的简洁摘要。"""
    t = report.get("totals") or {}
    r2 = f"{t['reply_rate_2h'] * 100:.1f}%" if t.get("reply_rate_2h") is not None else "n/a"
    r12 = f"{t['reply_rate_12h'] * 100:.1f}%" if t.get("reply_rate_12h") is not None else "n/a"
    med = f"{t['median_reply_minutes']:.1f}m" if t.get("median_reply_minutes") is not None else "n/a"
    lines = [
        f"主动性度量报表（近 {report.get('days', DEFAULT_DAYS)} 天）",
        f"总计：候选 {t.get('candidates', 0)} | 发出 {t.get('sent', 0)}（可追踪 {t.get('sent_tracked', 0)}）"
        f" | 拦截 {t.get('suppressed', 0)} | 2h接话率 {r2} | 12h接话率 {r12} | 中位回复延迟 {med}",
    ]
    reasons = t.get("suppressed_by_reason") or {}
    if reasons:
        lines.append("拦截原因分布：" + "、".join(f"{k}={v}" for k, v in reasons.items()))
    sources = report.get("sources") or []
    if sources:
        lines.append("按来源明细：")
        for s in sources:
            sr2 = f"{s['reply_rate_2h'] * 100:.1f}%" if s.get("reply_rate_2h") is not None else "n/a"
            sr12 = f"{s['reply_rate_12h'] * 100:.1f}%" if s.get("reply_rate_12h") is not None else "n/a"
            smed = f"{s['median_reply_minutes']:.1f}m" if s.get("median_reply_minutes") is not None else "n/a"
            flag_txt = f" [{','.join(s['flags'])}]" if s.get("flags") else ""
            rsn_txt = (
                " (" + ", ".join(f"{k}:{v}" for k, v in (s.get("suppressed_by_reason") or {}).items()) + ")"
                if s.get("suppressed_by_reason")
                else ""
            )
            lines.append(
                f"  - {s['source']}: 候选={s['candidates']} 发出={s['sent']} 拦截={s['suppressed']}{rsn_txt}"
                f" | 2h={sr2} 12h={sr12} 中位={smed}{flag_txt}"
            )
    alerts = report.get("alerts") or []
    if alerts:
        lines.append("告警提示：")
        for al in alerts:
            lines.append(f"  ! [{al['code']}] {al['detail']}")
    return "\n".join(lines)


def build_routes(*, api_wrap: Any, state: Any, json_fn: Any) -> list[Route]:
    """注册只读主动性度量 HTTP 接口（GET /api/proactivity/metrics?days=14，仅本人可访问）。"""

    @api_wrap("read", owner_only=True)
    async def api_proactivity_metrics(request: Request, who: Principal) -> Response:
        del who
        raw_days = str(request.query_params.get("days") or "").strip()
        if not raw_days:
            days = DEFAULT_DAYS
        else:
            try:
                days = int(raw_days)
            except ValueError:
                return json_fn(400, {"error": "invalid", "detail": "days 必须是整数"})
            if days < 1 or days > MAX_DAYS:
                return json_fn(400, {"error": "invalid", "detail": f"days 必须在 1 到 {MAX_DAYS} 之间"})
        async with state.pool.acquire() as conn:
            report = await build_proactivity_report(conn, days=days)
        return json_fn(200, report)

    return [
        Route("/api/proactivity/metrics", api_proactivity_metrics, methods=["GET"]),
    ]
