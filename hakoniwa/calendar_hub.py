"""箱庭全景个人日历聚合与交互路由（2026-11-14）：
把日程（本地 / 虹夏 / Apple CalDAV / Google 日历）与箱庭里的订阅扣费日、证件/设备保修到期、
复查体检、亲友生日、带日期的目标/约定，以及过去日期的花销与生活足迹汇成一幅清爽的月历与 7 天议程。
"""

from __future__ import annotations

import calendar as pycal
import re
import logging
import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

import asyncpg
import httpx
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import caldav, domains, finance, fx, gcal, ics_recurrence, subscriptions, task_events
from .auth import Principal
from .config import Settings
from .seal import Sealer

WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")
DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
BDAY_FULL_RE = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$")
BDAY_MD_RE = re.compile(r"^(\d{1,2})[-/.](\d{1,2})$")


class CalendarInputError(ValueError):
    """前端传入的日历字段校验错误（400）。"""


# 重复日程：建成一串单独的日程（同一个串号，迁移 122），不用 Google 的重复规则。
# 条数和跨度都封顶：建错了也不会一下往 Google 日历里塞上百条；整串能一步删掉。
REPEAT_RULES = {"daily": "每天", "weekly": "每周", "biweekly": "每两周", "monthly": "每月"}
REPEAT_MAX = 30
REPEAT_SPAN_DAYS = 366
SERIES_SCOPES = ("one", "following", "all")
log = logging.getLogger("hakoniwa.calendar_hub")


def repeat_dates(start: date, rule: str, until: date, cap: int = REPEAT_MAX) -> list[date]:
    """从 start 起按规则排到 until（含）为止，最多 cap 次。每月：同一天，没有这一天的月份跳过（和 Google、Apple 一样）。"""
    out: list[date] = []
    if rule == "monthly":
        y, m = start.year, start.month
        while len(out) < cap:
            if start.day <= pycal.monthrange(y, m)[1]:
                d = date(y, m, start.day)
                if d > until:
                    break
                out.append(d)
            m += 1
            if m > 12:
                y, m = y + 1, 1
            if date(y, m, 1) > until:
                break
        return out
    step = {"daily": 1, "weekly": 7, "biweekly": 14}[rule]
    d = start
    while d <= until and len(out) < cap:
        out.append(d)
        d += timedelta(days=step)
    return out


def parse_repeat(body: dict[str, Any], start_day: date) -> tuple[str, list[date]] | None:
    """新建时的 {repeat: {rule, until}}：不重复返回 None；排出来只有一次的也当不重复。"""
    raw = body.get("repeat")
    if not isinstance(raw, dict) or not raw.get("rule") or raw.get("rule") == "none":
        return None
    rule = str(raw.get("rule"))
    if rule not in REPEAT_RULES:
        raise CalendarInputError("重复只能是每天、每周、每两周或每月")
    until_raw = str(raw.get("until") or "").strip()
    if not DATE_RE.match(until_raw):
        raise CalendarInputError("重复到哪天为止：日期格式应为 YYYY-MM-DD")
    try:
        until = date.fromisoformat(until_raw)
    except ValueError as exc:
        raise CalendarInputError("重复到哪天为止：不是有效的日期") from exc
    if until < start_day:
        raise CalendarInputError("重复到哪天为止不能早于第一次")
    if (until - start_day).days > REPEAT_SPAN_DAYS:
        raise CalendarInputError("重复最多排一年")
    days = repeat_dates(start_day, rule, until)
    return (rule, days) if len(days) > 1 else None


def _moved(start_at: datetime, end_at: datetime | None, all_day: bool, day: date, z: ZoneInfo) -> tuple[datetime, datetime | None]:
    """把一条日程挪到 day 那天：钟点、跨几天都不变（按本地时间算，跨夏令时也是同一个钟点）。"""
    s_loc = start_at.astimezone(z)
    new_start = datetime.combine(day, s_loc.time(), z)
    if end_at is None:
        return new_start, None
    e_loc = end_at.astimezone(z)
    return new_start, datetime.combine(day + (e_loc.date() - s_loc.date()), e_loc.time(), z)


def _safe_month_date(year: int, month: int, day: int) -> date:
    last_day = pycal.monthrange(year, month)[1]
    return date(year, month, min(day, last_day))


def _project_renewals_in_window(
    next_renewal: date, period: str, win_start: date, win_end: date, *, anchor_day: int | None = None
) -> list[date]:
    if next_renewal >= win_end:
        return []
    p = (period or "").strip().lower()
    hits: list[date] = []
    if next_renewal >= win_start:
        hits.append(next_renewal)
    if p not in domains.SUB_PERIODS:
        return hits
    for step in range(1, 120):
        cur = finance.advance_period_date(next_renewal, p, steps=step, anchor_day=anchor_day)
        if cur >= win_end:
            break
        if cur >= win_start:
            hits.append(cur)
    return hits


def _project_birthday_in_window(raw_bday: str, win_start: date, win_end: date) -> list[tuple[date, int | None]]:
    s = (raw_bday or "").strip()
    birth_year: int | None = None
    m_full = BDAY_FULL_RE.match(s)
    if m_full:
        birth_year = int(m_full.group(1))
        month, day = int(m_full.group(2)), int(m_full.group(3))
    else:
        m_md = BDAY_MD_RE.match(s)
        if not m_md:
            return []
        month, day = int(m_md.group(1)), int(m_md.group(2))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return []
    out: list[tuple[date, int | None]] = []
    for y in range(win_start.year, win_end.year + 1):
        try:
            d = _safe_month_date(y, month, day)
        except ValueError:
            continue
        if win_start <= d < win_end:
            age = (y - birth_year) if (birth_year and 1900 < birth_year <= y) else None
            out.append((d, age))
    return out


_QUOTE_UNSET = object()


def _currency_code(raw: Any) -> str:
    cur = str(raw or "JPY").strip().upper()
    return cur or "JPY"


def _fmt_money(amount: float | int | None, currency: str = "JPY") -> str:
    if amount is None:
        return ""
    cur = _currency_code(currency)
    if cur == "JPY":
        return f"¥{round(float(amount)):,}"
    if cur == "USD":
        return f"${float(amount):,.2f}".rstrip("0").rstrip(".")
    if cur == "CNY":
        return f"RMB {float(amount):,.2f}".rstrip("0").rstrip(".")
    return f"{cur} {float(amount):,.2f}".rstrip("0").rstrip(".")


def _fmt_money_bag(bag: dict[str, float]) -> str:
    return " + ".join(_fmt_money(amt, cur) for cur, amt in fx.ordered_bag(bag).items())


def _summarize_money_bag(
    bag: dict[str, float] | None,
    quote: fx.FxQuote | None,
    *,
    prefix: str = "",
) -> tuple[int | None, str, dict[str, float]]:
    """把单日单向流水按公开中间价折成整日元；缺牌价时绝不返回 0 或吞掉外币，返回 None 与原币汇总文本。"""
    cleaned = fx.ordered_bag(bag)
    if not cleaned:
        return 0, "", {}
    folded = fx.fold_to_jpy(cleaned, quote)
    if folded is not None:
        yen = max(1, round(folded)) if folded > 0 else round(folded)
        return yen, (f"{prefix}{_fmt_money(yen, 'JPY')}" if yen else ""), cleaned
    return None, f"{prefix}{_fmt_money_bag(cleaned)}", cleaned


async def _resolve_calendar_quote(
    conn: asyncpg.Connection,
    foreign: list[str],
    quote: Any,
    moment: datetime,
) -> tuple[fx.FxQuote | None, bool]:
    """与 observatory 共用同一套非阻塞牌价缓存；页面打开不等外部接口，缺牌价时后台刷新。"""
    if not foreign:
        return None, False
    if quote is not _QUOTE_UNSET:
        return (quote if isinstance(quote, fx.FxQuote) else None), False
    await fx.hydrate_persisted()
    cached = fx.cached_quote(moment)
    if cached is not None:
        if not all(code in cached.rates_to_jpy for code in foreign):
            fx.schedule_refresh(moment)
        resolved: fx.FxQuote | None = cached
    else:
        stale = fx.cached_quote(moment, allow_stale=True)
        if stale is not None:
            fx.schedule_refresh(moment)
            resolved = stale
        else:
            stored = await fx.quote_for_conn(conn, allow_network=False)
            fx.schedule_refresh(moment)
            resolved = stored
    refreshing = bool(fx.refresh_in_flight() and not fx.in_fail_cooldown(moment))
    return resolved, refreshing


def _source_label(source_kind: str, account: str) -> str:
    if source_kind == "caldav" or account == gcal.CALDAV_ACCOUNT:
        return "Apple 日历"
    if "@" in (account or "") or source_kind == "gcal":
        return "Google 日历"
    return "箱庭日程"


def _event_covered_days(start_local: datetime, end_local: datetime | None, all_day: bool, win_start: date, win_end: date) -> list[date]:
    s_day = start_local.date()
    if all_day:
        e_day = end_local.date() if end_local else (s_day + timedelta(days=1))
        if e_day <= s_day:
            e_day = s_day + timedelta(days=1)
        lo = max(s_day, win_start)
        hi = min(e_day, win_end)
        days: list[date] = []
        cur = lo
        while cur < hi:
            days.append(cur)
            cur += timedelta(days=1)
        return days

    if end_local is None or end_local <= start_local:
        return [s_day] if win_start <= s_day < win_end else []
    # 若结束时间恰为某天 00:00，结束当日不算跨天展示
    last_inclusive = (end_local - timedelta(microseconds=1)).date()
    lo = max(s_day, win_start)
    hi_inc = min(last_inclusive, win_end - timedelta(days=1))
    days = []
    cur = lo
    while cur <= hi_inc:
        days.append(cur)
        cur += timedelta(days=1)
    return days


def _rel_day_label(d: date, today_d: date) -> str:
    diff = (d - today_d).days
    if diff == 0:
        return "今天"
    if diff == 1:
        return "明天"
    if diff == 2:
        return "后天"
    if diff == -1:
        return "昨天"
    return WEEKDAY_CN[d.weekday()]


def _parse_event_datetimes(body: dict[str, Any], tz_name: str) -> tuple[str, datetime, datetime | None, bool, str, str, str]:
    title = str(body.get("title") or "").strip()
    if not title:
        raise CalendarInputError("请填写日程标题")
    if len(title) > 300:
        raise CalendarInputError("日程标题过长（最多 300 字）")

    raw_date = str(body.get("date") or "").strip()
    if not DATE_RE.match(raw_date):
        raise CalendarInputError("日期格式应为 YYYY-MM-DD")
    try:
        start_day = date.fromisoformat(raw_date)
    except ValueError as exc:
        raise CalendarInputError("不是有效的日历日期") from exc

    raw_end_date = str(body.get("end_date") or "").strip()
    end_day = start_day
    if raw_end_date:
        if not DATE_RE.match(raw_end_date):
            raise CalendarInputError("结束日期格式应为 YYYY-MM-DD")
        try:
            end_day = date.fromisoformat(raw_end_date)
        except ValueError as exc:
            raise CalendarInputError("不是有效的结束日期") from exc
        if end_day < start_day:
            raise CalendarInputError("结束日期不能早于开始日期")

    all_day_flag = body.get("all_day")
    raw_start_time = str(body.get("start_time") if body.get("start_time") is not None else (body.get("time") or "")).strip()
    raw_end_time = str(body.get("end_time") if body.get("end_time") is not None else (body.get("end") or "")).strip()
    # 时间可空。没填开始时间就记成全天，不替他发明一个钟点。
    all_day = bool(all_day_flag) or not raw_start_time

    z = ZoneInfo(tz_name)
    if all_day:
        start_at = datetime.combine(start_day, time.min, z)
        end_at = datetime.combine(end_day + timedelta(days=1), time.min, z)
    else:
        m_st = TIME_RE.match(raw_start_time)
        if not m_st:
            raise CalendarInputError("开始时间格式应为 HH:MM")
        sh, sm = int(m_st.group(1)), int(m_st.group(2))
        if not (0 <= sh <= 23 and 0 <= sm <= 59):
            raise CalendarInputError("开始时间超出范围")
        start_at = datetime.combine(start_day, time(sh, sm), z)
        if raw_end_time:
            m_et = TIME_RE.match(raw_end_time)
            if not m_et:
                raise CalendarInputError("结束时间格式应为 HH:MM")
            eh, em = int(m_et.group(1)), int(m_et.group(2))
            if not (0 <= eh <= 23 and 0 <= em <= 59):
                raise CalendarInputError("结束时间超出范围")
            end_at = datetime.combine(end_day, time(eh, em), z)
            if end_at <= start_at:
                raise CalendarInputError("结束时间要晚于开始时间")
        else:
            end_at = start_at + timedelta(hours=1)

    location = str(body.get("location") or "").strip()[:300]
    description = str(body.get("description") if body.get("description") is not None else (body.get("note") or "")).strip()[: gcal.DESC_MAX]
    sync_target = str(body.get("sync_target") or "auto").strip().lower()
    if sync_target not in ("auto", "local"):
        sync_target = "auto"
    return title, start_at, end_at, all_day, location, description, sync_target


def serialize_event_row(r: asyncpg.Record | dict[str, Any], sealer: Sealer, tz: ZoneInfo) -> dict[str, Any]:
    s_loc = r["start_at"].astimezone(tz) if r["start_at"] else None
    e_loc = r["end_at"].astimezone(tz) if r["end_at"] else None
    all_day = bool(r["all_day"])
    s_date = s_loc.date().isoformat() if s_loc else ""
    if all_day and e_loc and s_loc:
        inc_end = max(s_loc.date(), e_loc.date() - timedelta(days=1))
        e_date = inc_end.isoformat()
    elif e_loc and s_loc:
        e_date = (e_loc - timedelta(microseconds=1)).date().isoformat() if e_loc > s_loc else s_date
    else:
        e_date = s_date

    src_kind = r["source_kind"] if "source_kind" in r else ("local" if r["account"] == gcal.LOCAL_ACCOUNT else "gcal")
    sync_state = r["sync_state"] if "sync_state" in r else "synced"
    title = r["_plain_summary"] if "_plain_summary" in r else (sealer.open(r["summary"]) if r["summary"] else "（无标题）")
    location = r["_plain_location"] if "_plain_location" in r else (sealer.open(r["location"]) if r["location"] else "")
    description = r["_plain_description"] if "_plain_description" in r else (sealer.open(r["description"]) if r["description"] else "")
    is_rec_raw = bool(r["is_recurring_raw"]) if "is_recurring_raw" in r else False
    extra: dict[str, Any] = {}
    if "series_id" in r and r["series_id"]:
        extra["series"] = {
            "id": r["series_id"],
            "rule": r["series_rule"],
            "label": REPEAT_RULES.get(r["series_rule"], "重复"),
        }
    elif is_rec_raw:
        r_code, r_label = ics_recurrence.rrule_summary_label(str(r["rrule"] if "rrule" in r else ""))
        extra["series"] = {
            "id": (r["uid"] if "uid" in r and r["uid"] else r["id"]),
            "rule": r_code,
            "label": r_label,
            "kind": "ics",
        }
    if is_rec_raw:
        extra["is_recurring_raw"] = True
        if "occurrence_start" in r and r["occurrence_start"]:
            extra["occurrence_start"] = r["occurrence_start"]
        if "recurrence_id" in r and r["recurrence_id"]:
            extra["recurrence_id"] = r["recurrence_id"]
        if "instance_key" in r and r["instance_key"]:
            extra["instance_key"] = r["instance_key"]
        if "is_override" in r:
            extra["is_override"] = bool(r["is_override"])
    # 展开不了的那一条（规则读不了 / 数据损坏 / 这个范围里场次太多）：把原因原样交给界面，不在这里再拼一套说法。
    if r.get("degraded"):
        extra["degraded"] = r["degraded"]

    reason = gcal.readonly_reason(r, sealer)
    out = {
        "id": r["id"],
        "uid": r["uid"] if "uid" in r and r["uid"] else r["event_id"],
        "title": title or "（无标题）",
        "location": location,
        "description": description,
        "date": s_date,
        "end_date": e_date,
        "start_time": "" if (all_day or not s_loc) else s_loc.strftime("%H:%M"),
        "end_time": "" if (all_day or not e_loc) else e_loc.strftime("%H:%M"),
        "start_at": s_loc.isoformat() if s_loc else None,
        "end_at": e_loc.isoformat() if e_loc else None,
        "all_day": all_day,
        "source_kind": src_kind,
        "source_label": _source_label(src_kind, r["account"] or ""),
        "editable": not bool(reason),
        "gcal_recurring": gcal.is_gcal_recurring(r, sealer),
        "account": r["account"] or "",
        "organizer_self": bool(r["organizer_self"]),
        "link": r["html_link"] or "",
        "sync_state": sync_state,
        **extra,
    }
    if reason:
        out["readonly_reason"] = reason
    return out


async def events_in_window(
    conn: asyncpg.Connection,
    sealer: Sealer,
    win_lo: datetime,
    win_hi: datetime,
    *,
    tz_name: str = "Asia/Tokyo",
    all_day_first: bool = True,
) -> list[dict[str, Any]]:
    """权威时间窗日程展开（含 RFC 5545 周期展开、严格 end_at > win_lo 边界）：
    供日历页、日页、手帐、一日复盘与活态书桌共用，免去全站 markers/subscriptions 冗余查询与边界漂移。"""
    order = "all_day DESC, start_at ASC, id ASC" if all_day_first else "start_at ASC, id ASC"
    ev_rows = await conn.fetch(
        f"""SELECT * FROM calendar_events
            WHERE status <> 'cancelled' AND start_at < $2
              AND (end_at > $1 OR (end_at IS NULL AND start_at >= $1) OR raw_ics <> '')
            ORDER BY {order}""",
        win_lo,
        win_hi,
    )
    return list(
        ics_recurrence.expand_calendar_rows_in_window(
            ev_rows, sealer, win_lo, win_hi, tz_name=tz_name, all_day_first=all_day_first,
        )
    )


async def day_entries(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Settings,
    *,
    win_start: date,
    win_end: date,
    today_d: date,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """[win_start, win_end) 里每天的日程（events_by_day）和全景标记（markers_by_day：订阅续费和已扣、证件到期、保修、复查、生日、
    目标截止、约定待办），键是 YYYY-MM-DD。第三项是还在订、但没写下次扣款日的订阅，不放到任何一天上。
    日历页和虹夏查任意日期的日程（hakoniwa_list collection=calendar，计划阶段 3.2）同一个出处。"""
    tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
    win_lo_dt = datetime.combine(win_start, time.min, tz)
    win_hi_dt = datetime.combine(win_end, time.min, tz)

    # 1. 日程事件（calendar_events，含 RFC 5545 raw_ics 周期展开）
    tz_name = settings.timezone or "Asia/Tokyo"
    expanded_rows = await events_in_window(
        conn, sealer, win_lo_dt, win_hi_dt, tz_name=tz_name, all_day_first=True,
    )
    events_by_day: dict[str, list[dict[str, Any]]] = {}
    for r in expanded_rows:
        if not r["start_at"]:
            continue
        item = serialize_event_row(r, sealer, tz)
        s_loc = r["start_at"].astimezone(tz)
        e_loc = r["end_at"].astimezone(tz) if r["end_at"] else None
        for d in _event_covered_days(s_loc, e_loc, bool(r["all_day"]), win_start, win_end):
            events_by_day.setdefault(d.isoformat(), []).append(item)

    # 2. 全景标记：订阅续费、证件到期、设备保修、复查体检、生日、进行中目标与未完成约定。
    # 额度表 quotas 的重置日（resets_on，含 5 小时窗口、每日、每周、本期额度）不进日历。
    # 额度页继续读这张表；月历格子、近 7 天议程、当天详情都不引用。
    markers_by_day: dict[str, list[dict[str, Any]]] = {}

    def add_marker(on_d: date, mk: dict[str, Any]) -> None:
        if win_start <= on_d < win_end:
            markers_by_day.setdefault(on_d.isoformat(), []).append(mk)

    sub_pack = await subscriptions.subscriptions(conn, today_d)
    undated_subscriptions: list[dict[str, Any]] = []
    for idx, s in enumerate(sub_pack.get("subscriptions") or []):
        if s.get("lapsed"):
            continue
        if str(s.get("owner") or "个人").strip() == "公司":
            continue
        if not s.get("next_renewal"):
            amt_txt = _fmt_money(s.get("amount"), s.get("currency") or "JPY")
            undated_subscriptions.append({
                "service": s["merchant"],
                "plan": s.get("product") or "",
                "amount": s.get("amount"),
                "currency": _currency_code(s.get("currency") or "JPY"),
                "period": s.get("period") or "month",
                "amount_text": amt_txt,
                "manual_id": s.get("manual_id"),
                "sub_key": s.get("sub_key") or "",
            })
            continue
        try:
            nxt_d = date.fromisoformat(s["next_renewal"])
        except ValueError:
            continue
        amt_txt = _fmt_money(s.get("amount"), s.get("currency") or "JPY")
        sub_desc = (s.get("product") or "").strip()
        if sub_desc.lower() == (s["merchant"] or "").strip().lower():
            sub_desc = ""
        for occ in _project_renewals_in_window(
            nxt_d,
            s.get("period") or "none",
            win_start,
            win_end,
            anchor_day=finance.normalize_anchor_day(s.get("anchor_day")),
        ):
            add_marker(occ, {
                "id": f"sub:{idx}:{occ.isoformat()}",
                "kind": "subscription",
                "badge": "订阅续费",
                "title": f"{s['merchant']} 续费",
                "subtitle": sub_desc,
                "amount_text": amt_txt,
                "estimated": bool(s.get("estimated")),
                "manual_id": s.get("manual_id"),
                "sub_key": s.get("sub_key") or "",
            })

    # 过去窗口内已发生的真实个人订阅扣费记录（公司经营、代购、已退货作废或重复单不混入个人日历）
    if win_start <= today_d:
        past_charges = await conn.fetch(
            """SELECT c.id, c.merchant, c.product, c.amount, c.currency, c.charged_on, t.id AS tx_id
               FROM charges c
               LEFT JOIN transactions t ON t.source = 'mail' AND t.ext_id = 'charge:' || c.id::text
               WHERE c.voided_by = '' AND c.kind = 'subscription'
                 AND c.charged_on >= $1 AND c.charged_on <= $2
                 AND (
                   (t.id IS NOT NULL AND t.book = '个人收支' AND t.void_reason = '' AND t.dup_of IS NULL)
                   OR (t.id IS NULL AND c.book NOT IN ('代购', '合伙卡牌', '自营生意'))
                 )
               ORDER BY c.charged_on, c.id""",
            win_start,
            min(today_d, win_end - timedelta(days=1)),
        )
        for cr in past_charges:
            amt_txt = _fmt_money(float(cr["amount"]) if cr["amount"] is not None else None, cr["currency"] or "JPY")
            prod = (cr["product"] or "").strip()
            merch = (cr["merchant"] or "").strip()
            sub_desc = prod if (prod and prod.lower() != merch.lower()) else ""
            add_marker(cr["charged_on"], {
                "id": f"charge:{cr['id']}",
                "kind": "subscription_paid",
                "badge": "已扣订阅",
                "title": f"{cr['merchant']} 已扣费",
                "subtitle": sub_desc,
                "amount_text": amt_txt,
                "tx_id": int(cr["tx_id"]) if cr["tx_id"] is not None else None,
            })

    doc_rows = await conn.fetch(
        """SELECT id, title, kind, owner, expires_on
           FROM documents
           WHERE NOT archived AND expires_on >= $1 AND expires_on < $2
           ORDER BY expires_on, id""",
        win_start,
        win_end,
    )
    for dr in doc_rows:
        add_marker(dr["expires_on"], {
            "id": f"doc:{dr['id']}",
            "kind": "expiry",
            "badge": f"{dr['kind'] or '证件'}到期",
            "title": f"{dr['title']} 到期",
            "subtitle": f"{dr['owner'] or '个人'} · {dr['kind'] or '证件与合同'}",
            "amount_text": "",
        })

    dev_rows = await conn.fetch(
        """SELECT id, name, model, warranty_until
           FROM devices
           WHERE status IN ('在用', '备用') AND warranty_until >= $1 AND warranty_until < $2
           ORDER BY warranty_until, id""",
        win_start,
        win_end,
    )
    for dv in dev_rows:
        add_marker(dv["warranty_until"], {
            "id": f"dev:{dv['id']}",
            "kind": "expiry",
            "badge": "保修到期",
            "title": f"{dv['name']} 保修到期",
            "subtitle": dv["model"] or "在用设备",
            "amount_text": "",
        })

    hr_rows = await conn.fetch(
        """SELECT id, title, kind, next_due
           FROM health_records
           WHERE next_due >= $1 AND next_due < $2
           ORDER BY next_due, id""",
        win_start,
        win_end,
    )
    for hr in hr_rows:
        add_marker(hr["next_due"], {
            "id": f"health:{hr['id']}",
            "kind": "health",
            "badge": "健康提醒",
            "title": hr["title"],
            "subtitle": f"{hr['kind'] or '复查/体检'}预约日",
            "amount_text": "",
        })

    people_rows = await conn.fetch("SELECT id, name, relation, birthday, archived FROM people ORDER BY id")
    people_names = {int(pr["id"]): pr["name"] for pr in people_rows}
    for pr in people_rows:
        if pr["archived"] or not pr["birthday"]:
            continue
        for occ_d, age in _project_birthday_in_window(pr["birthday"], win_start, win_end):
            age_txt = f"满 {age} 岁" if age else ""
            sub_bits = [b for b in (pr["relation"] or "", age_txt) if b]
            add_marker(occ_d, {
                "id": f"bday:{pr['id']}:{occ_d.year}",
                "kind": "birthday",
                "badge": "生日",
                "title": f"{pr['name']} 生日",
                "subtitle": " · ".join(sub_bits),
                "amount_text": "",
            })

    goal_rows = await conn.fetch(
        """SELECT id, title, area, progress, target_date
           FROM goals
           WHERE status = '进行中' AND target_date >= $1 AND target_date < $2
           ORDER BY target_date, id""",
        win_start,
        win_end,
    )
    for gr in goal_rows:
        add_marker(gr["target_date"], {
            "id": f"goal:{gr['id']}",
            "kind": "todo",
            "badge": "目标截止",
            "title": gr["title"],
            "subtitle": f"{gr['area'] or '目标'} · 进度 {int(gr['progress'] or 0)}%",
            "amount_text": "",
        })

    promise_rows = await conn.fetch(
        """SELECT id, person_id, direction, what, due
           FROM promises
           WHERE NOT done AND due >= $1 AND due < $2
           ORDER BY due, id""",
        win_start,
        win_end,
    )
    for pm in promise_rows:
        what_txt = sealer.open(pm["what"]) if pm["what"] else ""
        pname = people_names.get(int(pm["person_id"])) if pm["person_id"] else ""
        sub_bits = [b for b in (pname, pm["direction"] or "") if b]
        add_marker(pm["due"], {
            "id": f"promise:{pm['id']}",
            "kind": "todo",
            "badge": "约定待办",
            "title": what_txt or "约定事项",
            "subtitle": " · ".join(sub_bits),
            "amount_text": "",
        })
    return events_by_day, markers_by_day, undated_subscriptions


async def build_panoramic_calendar(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Settings,
    *,
    today_d: date,
    month_param: str = "",
    selected_param: str = "",
    quote: Any = _QUOTE_UNSET,
    now: datetime | None = None,
) -> dict[str, Any]:
    tz_name = settings.timezone or "Asia/Tokyo"
    tz = ZoneInfo(tz_name)

    m_match = MONTH_RE.match((month_param or "").strip())
    if m_match:
        year, month = int(m_match.group(1)), int(m_match.group(2))
        if not (1970 <= year <= 2100 and 1 <= month <= 12):
            year, month = today_d.year, today_d.month
    else:
        year, month = today_d.year, today_d.month

    first_of_month = date(year, month, 1)
    grid_start = first_of_month - timedelta(days=first_of_month.weekday())
    grid_end = grid_start + timedelta(days=42)

    if DATE_RE.match((selected_param or "").strip()):
        try:
            selected_d = date.fromisoformat(selected_param.strip())
        except ValueError:
            selected_d = today_d if (today_d.year == year and today_d.month == month) else first_of_month
    else:
        selected_d = today_d if (today_d.year == year and today_d.month == month) else first_of_month

    agenda_end = today_d + timedelta(days=7)
    win_start = min(grid_start, selected_d, today_d)
    win_end = max(grid_end, selected_d + timedelta(days=1), agenda_end)

    events_by_day, markers_by_day, undated_subscriptions = await day_entries(
        conn, sealer, settings, win_start=win_start, win_end=win_end, today_d=today_d,
    )

    # 3. 过去与今天的日格子消费/生活痕迹概览（多币种与经济页同口径按 fx.fold_to_jpy 折算）
    footprint_end = min(win_end, today_d + timedelta(days=1))
    tx_bags_by_day: dict[str, dict[str, Any]] = {}
    trace_counts_by_day: dict[str, dict[str, int]] = {}

    tx_agg = await conn.fetch(
        """SELECT on_date,
                  direction,
                  COALESCE(NULLIF(currency, ''), 'JPY') AS currency,
                  COALESCE(SUM(amount), 0) AS total,
                  COUNT(*) AS cnt
           FROM transactions
           WHERE dup_of IS NULL AND void_reason = '' AND book = '个人收支'
             AND direction = ANY($4::text[])
             AND ((on_date >= $1 AND on_date < $2) OR on_date = $3)
           GROUP BY on_date, direction, 3""",
        win_start,
        footprint_end,
        selected_d,
        list(domains.DAILY_CASHFLOW_DIRECTIONS),
    )
    for tr in tx_agg:
        k = tr["on_date"].isoformat()
        slot = tx_bags_by_day.setdefault(k, {"expense": {}, "income": {}, "tx_count": 0})
        slot["tx_count"] += int(tr["cnt"] or 0)
        amt = round(float(tr["total"] or 0.0), 2)
        if abs(amt) < 1e-9:
            continue
        cur = _currency_code(tr["currency"])
        if tr["direction"] == "支出":
            slot["expense"][cur] = round(slot["expense"].get(cur, 0.0) + amt, 2)
        elif tr["direction"] == "收入":
            slot["income"][cur] = round(slot["income"].get(cur, 0.0) + amt, 2)

    moment = now if (now is not None and now.tzinfo) else (
        now.replace(tzinfo=timezone.utc) if now is not None else datetime.now(timezone.utc)
    )
    all_foreign = fx.foreign_currencies(
        *(slot["expense"] for slot in tx_bags_by_day.values()),
        *(slot["income"] for slot in tx_bags_by_day.values()),
    )
    resolved_quote, refreshing = await _resolve_calendar_quote(conn, all_foreign, quote, moment)

    if win_start < footprint_end:
        for tbl, col_key in (("journal", "journal"), ("day_recordings", "recordings")):
            if await conn.fetchval(f"SELECT to_regclass('public.{tbl}') IS NOT NULL"):
                cnt_rows = await conn.fetch(
                    f"SELECT on_date, COUNT(*) AS n FROM {tbl} WHERE on_date >= $1 AND on_date < $2 GROUP BY on_date",
                    win_start,
                    footprint_end,
                )
                for cr in cnt_rows:
                    trace_counts_by_day.setdefault(cr["on_date"].isoformat(), {})[col_key] = int(cr["n"] or 0)

        le_rows = await conn.fetch(
            """SELECT on_date, COALESCE(end_date, on_date) AS end_d
               FROM life_events
               WHERE on_date < $2 AND COALESCE(end_date, on_date) >= $1""",
            win_start,
            footprint_end,
        )
        for lr in le_rows:
            cur = max(lr["on_date"], win_start)
            hi = min(lr["end_d"], footprint_end - timedelta(days=1))
            while cur <= hi:
                d_key = cur.isoformat()
                bucket = trace_counts_by_day.setdefault(d_key, {})
                bucket["life_events"] = bucket.get("life_events", 0) + 1
                cur += timedelta(days=1)

    # 4. 组装 42 格月历网格
    cells: list[dict[str, Any]] = []
    for i in range(42):
        d = grid_start + timedelta(days=i)
        iso = d.isoformat()
        day_events = events_by_day.get(iso, [])
        day_markers = markers_by_day.get(iso, [])
        day_slot = tx_bags_by_day.get(iso) if d < footprint_end else None
        cell_exp_jpy, cell_exp_text, cell_exp_by_cur = _summarize_money_bag(
            day_slot["expense"] if day_slot else None,
            resolved_quote,
            prefix="-",
        )
        tr_cnt = trace_counts_by_day.get(iso, {})
        cells.append({
            "date": iso,
            "day": d.day,
            "in_month": d.year == year and d.month == month,
            "is_today": d == today_d,
            "is_past": d < today_d,
            "is_weekend": d.weekday() >= 5,
            "weekday": d.weekday(),
            "events": day_events,
            "markers": day_markers,
            "expense_jpy": cell_exp_jpy,
            "expense_text": cell_exp_text,
            "expense_by_currency": cell_exp_by_cur,
            "tx_count": day_slot["tx_count"] if day_slot else 0,
            "has_traces": bool(tr_cnt.get("journal") or tr_cnt.get("life_events") or tr_cnt.get("recordings")),
            "trace_counts": tr_cnt,
        })

    # 5. 选中日期的完整详情流（日程 + 标记 + 当天收支明细 + 生活记录）
    sel_iso = selected_d.isoformat()
    sel_tx_rows = await conn.fetch(
        """SELECT id, direction, amount, currency, category, merchant, owner, note
           FROM transactions
           WHERE dup_of IS NULL AND void_reason = '' AND book = '个人收支'
             AND direction = ANY($2::text[]) AND on_date = $1
           ORDER BY id DESC LIMIT 50""",
        selected_d,
        list(domains.DAILY_CASHFLOW_DIRECTIONS),
    )
    sel_tx_items: list[dict[str, Any]] = []
    for r in sel_tx_rows:
        amt = float(r["amount"] or 0)
        cur = _currency_code(r["currency"])
        note_plain = sealer.open(r["note"]) if r["note"] else ""
        sign = "-" if r["direction"] == "支出" else ("+" if r["direction"] == "收入" else "")
        sel_tx_items.append({
            "id": int(r["id"]),
            "direction": r["direction"],
            "amount": amt,
            "currency": cur,
            "amount_text": f"{sign}{_fmt_money(amt, cur)}",
            "category": r["category"] or "日常",
            "merchant": r["merchant"] or r["category"] or "收支记录",
            "owner": r["owner"] or "个人",
            "note": note_plain[:160],
        })

    sel_slot = tx_bags_by_day.get(sel_iso)
    sel_exp_jpy, sel_exp_text, sel_exp_by_cur = _summarize_money_bag(
        sel_slot["expense"] if sel_slot else None,
        resolved_quote,
    )
    sel_inc_jpy, sel_inc_text, sel_inc_by_cur = _summarize_money_bag(
        sel_slot["income"] if sel_slot else None,
        resolved_quote,
        prefix="+",
    )
    sel_foreign = fx.foreign_currencies(sel_exp_by_cur, sel_inc_by_cur)
    sel_fx = fx.fx_status(
        sel_foreign,
        resolved_quote,
        now=moment,
        loading=refreshing and resolved_quote is None,
    )

    sel_life_rows = await conn.fetch(
        """SELECT id, title, kind, place, people, detail
           FROM life_events
           WHERE on_date <= $1 AND COALESCE(end_date, on_date) >= $1
           ORDER BY id DESC LIMIT 20""",
        selected_d,
    )
    sel_life_items = [
        {
            "id": int(r["id"]),
            "title": r["title"],
            "kind": r["kind"] or "经历",
            "place": r["place"] or "",
            "people": r["people"] or "",
            "detail": (sealer.open(r["detail"]) if r["detail"] else "")[:240],
        }
        for r in sel_life_rows
    ]

    sel_journal_rows = await conn.fetch(
        "SELECT id, mood, body, tags FROM journal WHERE on_date = $1 ORDER BY id DESC LIMIT 10",
        selected_d,
    )
    sel_journal_items = [
        {
            "id": int(r["id"]),
            "mood": int(r["mood"]) if r["mood"] is not None else None,
            "body": (sealer.open(r["body"]) if r["body"] else "")[:360],
            "tags": r["tags"] or "",
        }
        for r in sel_journal_rows
    ]

    rec_count, rec_flagged = 0, 0
    if await conn.fetchval("SELECT to_regclass('public.day_recordings') IS NOT NULL"):
        rec_row = await conn.fetchrow(
            """SELECT COUNT(*) AS cnt, COUNT(*) FILTER (WHERE flagged) AS flg
               FROM day_recordings WHERE on_date = $1""",
            selected_d,
        )
        if rec_row:
            rec_count = int(rec_row["cnt"] or 0)
            rec_flagged = int(rec_row["flg"] or 0)

    selected_detail = {
        "date": sel_iso,
        "weekday_label": WEEKDAY_CN[selected_d.weekday()],
        "rel_label": _rel_day_label(selected_d, today_d),
        "is_today": selected_d == today_d,
        "is_past": selected_d < today_d,
        "events": events_by_day.get(sel_iso, []),
        "markers": markers_by_day.get(sel_iso, []),
        "finance": {
            "expense_jpy": sel_exp_jpy,
            "income_jpy": sel_inc_jpy,
            "expense_by_currency": sel_exp_by_cur,
            "income_by_currency": sel_inc_by_cur,
            "expense_text": sel_exp_text,
            "income_text": sel_inc_text,
            "fx": sel_fx,
            "items": sel_tx_items,
        },
        "traces": {
            "life_events": sel_life_items,
            "journal": sel_journal_items,
            "recordings_count": rec_count,
            "recordings_flagged": rec_flagged,
        },
    }

    # 6. 近 7 天议程视图
    agenda_7d: list[dict[str, Any]] = []
    for offset in range(7):
        d = today_d + timedelta(days=offset)
        iso = d.isoformat()
        agenda_7d.append({
            "date": iso,
            "weekday_label": WEEKDAY_CN[d.weekday()],
            "rel_label": _rel_day_label(d, today_d),
            "is_today": offset == 0,
            "events": events_by_day.get(iso, []),
            "markers": markers_by_day.get(iso, []),
        })

    # 7. 双向同步状态（Google + Apple CalDAV）
    g_status = await gcal.status(conn, sealer)
    g_cov = await gcal.coverage(conn)
    pending_cnt = int(
        await conn.fetchval(
            "SELECT COUNT(*) FROM calendar_events WHERE sync_state IN ('pending_push', 'pending_delete')"
        )
        or 0
    )
    caldav_info = await caldav.token_status(conn, sealer, settings)

    # 8. 这次的范围里没能完整展开的日程（按日程去重：一条超限的重复日程列出上千场，只提示一次）
    degraded: list[dict[str, Any]] = []
    seen_degraded: set[str] = set()
    for day_items in events_by_day.values():
        for ev in day_items:
            why = ev.get("degraded")
            if why and ev["id"] not in seen_degraded:
                seen_degraded.add(ev["id"])
                degraded.append({
                    "id": ev["id"],
                    "title": ev["title"],
                    "reason_code": why["reason_code"],
                    "detail": why["detail"],
                })

    month_fx = fx.fx_status(
        all_foreign,
        resolved_quote,
        now=moment,
        loading=refreshing and resolved_quote is None,
    )

    return {
        "ok": True,
        "today": today_d.isoformat(),
        "month": f"{year:04d}-{month:02d}",
        "year": year,
        "month_num": month,
        "selected_date": sel_iso,
        "cells": cells,
        "selected_detail": selected_detail,
        "agenda_7d": agenda_7d,
        "undated_subscriptions": undated_subscriptions,
        "degraded": degraded,
        "fx": month_fx,
        "sync": {
            "google": {
                "connected": g_cov["connected"],
                "writable": g_cov["writable"],
                "last_sync": g_cov["last_sync"],
                "stale": g_cov["stale"],
                "pending_count": pending_cnt,
                "accounts": g_status["accounts"],
                "readonly_accounts": g_cov["readonly_accounts"],
                "missing_accounts": g_cov["missing_accounts"],
                "reauth_path": g_cov["reauth_path"],
            },
            "caldav": caldav_info,
        },
    }


def _plain_recurring_ics(sealer: Any, row: Any) -> str:
    """这一行要按 raw_ics 改 / 删时返回解密后的原文；密文损坏或 ICS 非法时抛 RecurrenceSafetyError，绝不退成单次。"""
    if row is None or row["series_id"] or (row["source_kind"] or "") == "gcal" or not row["raw_ics"]:
        return ""
    plain, err = gcal.recurrence_plaintext(row, sealer)
    if err:
        raise ics_recurrence.RecurrenceSafetyError(f"raw_ics unreadable: {err}", code=err)
    return plain


def _invalid_ics_response(json_fn: Callable[[int, Any], Response], exc: Exception) -> Response:
    """存储里的 .ics 坏到无法修补：这是数据问题，不是服务器故障，返回 400 让调用方知道这一条改不了。"""
    return json_fn(400, {"error": "invalid_recurrence_ics", "detail": str(exc)[:300]})


def _invalid_occ_response(json_fn: Callable[[int, Any], Response], exc: Exception) -> Response:
    """场次身份缺失、格式非法或不属于该重复系列，返回 400 拒绝猜测。"""
    return json_fn(400, {"error": "invalid_recurrence_id", "detail": str(exc)[:300]})


def _recurring_patch(
    scope: str,
    raw_ics: str,
    occ_dt: datetime,
    *,
    title: str,
    start_at: datetime,
    end_at: datetime | None,
    all_day: bool,
    location: str,
    description: str,
    tz_name: str,
    master_start: datetime,
    new_uid: str = "",
) -> Any:
    """按 scope 计算改完后应写回的 .ics（只计算、不落库）：one / all 返回一个字符串，following 返回 (旧串, 新串)。

    坏 .ics 或不存在的场次身份在这里抛 CalendarInputError / ValueError / RecurrenceSafetyError，由调用方统一回 400。
    """
    try:
        occ_dt = ics_recurrence.resolve_occurrence_identity(raw_ics, occ_dt, tz_name=tz_name)
    except ValueError as exc:
        if "recurrence_id 不在这条重复日程里" in str(exc):
            raise CalendarInputError(str(exc)) from exc
        raise
    if scope == "one":
        return ics_recurrence.upsert_ics_override(
            raw_ics, occ_dt, title=title, start_at=start_at, end_at=end_at, all_day=all_day,
            location=location, description=description, tz_name=tz_name,
        )
    if scope == "following":
        return ics_recurrence.truncate_ics_following(
            raw_ics, occ_dt,
            new_event={
                "uid": new_uid, "title": title, "start_at": start_at, "end_at": end_at,
                "all_day": all_day, "location": location, "description": description,
            },
            tz_name=tz_name,
        )
    shift = start_at.astimezone(ZoneInfo(tz_name)).date() - occ_dt.astimezone(ZoneInfo(tz_name)).date()
    m_start, m_end = _moved(
        start_at, end_at, all_day, master_start.astimezone(ZoneInfo(tz_name)).date() + shift, ZoneInfo(tz_name),
    )
    return ics_recurrence.patch_ics_master(
        raw_ics, title=title, location=location, description=description,
        start_at=m_start, end_at=m_end, all_day=all_day, tz_name=tz_name,
    )


def _parse_occurrence_dt(raw: Any, tz: ZoneInfo) -> datetime:
    s = str(raw or "").strip()
    if not s:
        raise CalendarInputError("改删重复日程的某一次必须带 recurrence_id")
    if DATE_RE.match(s):
        try:
            return datetime.combine(date.fromisoformat(s), time.min, tz)
        except ValueError:
            raise CalendarInputError("recurrence_id 不是有效日期") from None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        raise CalendarInputError("recurrence_id 不是有效时间") from None
    return dt if dt.tzinfo else dt.replace(tzinfo=tz)


async def _series_targets(conn: asyncpg.Connection, row: asyncpg.Record, scope: str) -> list[asyncpg.Record]:
    """改 / 删作用到哪几条：这一次；这一次和以后的；整串。不是一串里的就只有它自己。"""
    if scope == "one" or not row["series_id"]:
        return [row]
    rows = await conn.fetch(
        """SELECT * FROM calendar_events
           WHERE series_id = $1 AND status <> 'cancelled' AND source_kind <> 'gcal' AND ($2 OR start_at >= $3)
           ORDER BY start_at""",
        row["series_id"], scope == "all", row["start_at"])
    return rows if any(r["id"] == row["id"] for r in rows) else [row, *rows]


async def _lock_mutable_rows(conn: asyncpg.Connection, rid: str, scope: str) -> asyncpg.Record | None:
    """按 id 顺序锁住这次要读、要写的行。锁没放开之前，别人改不了其中某一条的只读身份。"""
    head = await conn.fetchrow(
        "SELECT id, series_id FROM calendar_events WHERE id=$1 AND status <> 'cancelled'",
        rid,
    )
    if head is None:
        return None
    if scope != "one" and head["series_id"]:
        await conn.fetch(
            """SELECT id FROM calendar_events
               WHERE series_id=$1 AND status <> 'cancelled'
               ORDER BY id
               FOR UPDATE""",
            head["series_id"],
        )
    else:
        await conn.fetch("SELECT id FROM calendar_events WHERE id=$1 FOR UPDATE", rid)
    return await conn.fetchrow(
        "SELECT * FROM calendar_events WHERE id=$1 AND status <> 'cancelled'",
        rid,
    )


async def _reject_if_readonly_batch(
    conn: asyncpg.Connection,
    sealer: Sealer,
    existing: asyncpg.Record,
    scope: str,
) -> str:
    """这一批里只要有一条只读来源，整批都不动。先看主行，再看将要写入的目标，以及同一串里被滤掉的谷歌行。"""
    reason = gcal.readonly_reason(existing, sealer)
    if reason or scope == "one" or not (existing["series_id"] or ""):
        return reason
    targets = await _series_targets(conn, existing, scope)
    seen = {existing["id"]}
    for target in targets:
        if target["id"] in seen:
            continue
        seen.add(target["id"])
        reason = gcal.readonly_reason(target, sealer)
        if reason:
            return reason
    siblings = await conn.fetch(
        """SELECT * FROM calendar_events
           WHERE series_id = $1 AND status <> 'cancelled' AND NOT (id = ANY($2::text[]))""",
        existing["series_id"], list(seen),
    )
    for target in siblings:
        reason = gcal.readonly_reason(target, sealer)
        if reason:
            return reason
    return ""


def build_routes(
    *,
    api_wrap: Callable[..., Any],
    state: Any,
    body_fn: Callable[[Request], Any],
    json_fn: Callable[[int, Any], Response],
    today_fn: Callable[[], date],
    http_factory: Callable[[], Any] | None = None,
) -> list[Route]:
    def _new_http() -> httpx.AsyncClient:
        if http_factory is not None:
            return http_factory()
        return httpx.AsyncClient(timeout=30.0, transport=getattr(state, "google_transport", None))

    @api_wrap("read")
    async def api_space_calendar_get(request: Request, who: Principal) -> Response:
        del who
        q = request.query_params
        async with state.pool.acquire() as conn:
            out = await build_panoramic_calendar(
                conn,
                state.sealer,
                state.settings,
                today_d=today_fn(),
                month_param=q.get("month") or "",
                selected_param=q.get("selected") or "",
            )
        return json_fn(200, out)

    @api_wrap("write")
    async def api_space_calendar_create(request: Request, who: Principal) -> Response:
        del who
        b = await body_fn(request)
        if not isinstance(b, dict):
            return json_fn(400, {"error": "invalid_body", "detail": "请求体必须是 JSON 对象"})
        tz_name = state.settings.timezone or "Asia/Tokyo"
        try:
            title, start_at, end_at, all_day, location, description, sync_target = _parse_event_datetimes(b, tz_name)
            repeat = parse_repeat(b, start_at.astimezone(ZoneInfo(tz_name)).date())
        except CalendarInputError as exc:
            return json_fn(400, {"error": "invalid_event", "detail": str(exc)})

        z = ZoneInfo(tz_name)
        days = repeat[1] if repeat else [start_at.astimezone(z).date()]
        series = uuid.uuid4().hex[:16] if repeat else ""
        async with state.pool.acquire() as conn, _new_http() as http_client:
            first = None
            flush_note = "local"
            # P1-05：本地日程写入与冲突事件候选放进同一本地事务，外部 Google 同步在提交后独立执行
            async with conn.transaction():
                for i, day in enumerate(days):
                    s_at, e_at = _moved(start_at, end_at, all_day, day, z) if i else (start_at, end_at)
                    row, _, note = await caldav.save_owner_event(
                        conn,
                        state.sealer,
                        title=title,
                        start_at=s_at,
                        end_at=e_at,
                        all_day=all_day,
                        location=location,
                        description=description,
                        source_kind="local",
                        sync_target=sync_target,
                        http=None,
                    )
                    if series:
                        row = await conn.fetchrow("UPDATE calendar_events SET series_id=$2, series_rule=$3 WHERE id=$1 RETURNING *",
                                                  row["id"], series, repeat[0]) or row
                    if i == 0:
                        first, flush_note = row, note
                # Phase B (B4c · P0-01 / P1-05): 若新建日程在未来 48 小时内存在时间冲突，同本地事务落盘日程预备候选
                if not all_day and first is not None:
                    now_utc = datetime.now(timezone.utc)
                    s_utc = start_at.astimezone(timezone.utc)
                    e_utc = (end_at.astimezone(timezone.utc) if end_at is not None else (s_utc + timedelta(hours=1)))
                    if now_utc <= s_utc <= now_utc + timedelta(hours=48):
                        try:
                            async with conn.transaction():
                                overlap = await conn.fetchrow(
                                    """SELECT id, summary FROM calendar_events
                                       WHERE id <> $1 AND status <> 'cancelled' AND NOT all_day
                                         AND start_at < $3 AND COALESCE(end_at, start_at + interval '1 hour') > $2
                                       ORDER BY start_at ASC LIMIT 1""",
                                    first["id"], s_utc, e_utc,
                                )
                                if overlap is not None:
                                    ov_title = state.sealer.open(overlap["summary"]) if overlap["summary"] else ""
                                    await task_events.maybe_enqueue_schedule_prep_trigger(
                                        conn,
                                        state.sealer,
                                        event_id=str(first["id"]),
                                        title=title,
                                        start_iso=start_at.isoformat(),
                                        conflict_with=ov_title,
                                    )
                        except Exception:  # noqa: BLE001
                            task_events.ENQUEUE_ERROR_COUNT += 1
                            log.warning("task_events: enqueue schedule candidate failed for %s", first["id"], exc_info=True)
            # 本地事务已提交，再异步推送首条外部同步（不占用数据库锁）
            if first is not None and first["sync_state"] == "pending_push":
                flush_note = await gcal.try_flush_single(conn, state.sealer, http_client, first["id"])
                refreshed = await conn.fetchrow(
                    "SELECT * FROM calendar_events WHERE id = $1 OR uid = $2 ORDER BY seq DESC LIMIT 1",
                    first["id"], first["uid"],
                )
                if refreshed is not None:
                    first = refreshed
            ev = serialize_event_row(first, state.sealer, z)
            if series:
                ev["series_count"] = len(days)
        from .streams import publish_space_event
        # 带 date：新空间能翻到那一天（与 schedule_add 的 ui.date 同口径）
        publish_space_event(
            "resource_changed",
            {"collection": "calendar_events", "date": ev.get("date") or ""},
        )
        return json_fn(201, {"ok": True, "event": ev, "sync_result": flush_note})

    async def _do_update(request: Request, path_id: str = "") -> Response:
        b = await body_fn(request)
        if not isinstance(b, dict):
            return json_fn(400, {"error": "invalid_body", "detail": "请求体必须是 JSON 对象"})
        rid = (path_id or str(b.get("id") or request.query_params.get("id") or "")).strip()
        if not rid:
            return json_fn(400, {"error": "missing_id", "detail": "缺少日程 id"})
        tz_name = state.settings.timezone or "Asia/Tokyo"
        try:
            title, start_at, end_at, all_day, location, description, sync_target = _parse_event_datetimes(b, tz_name)
        except CalendarInputError as exc:
            return json_fn(400, {"error": "invalid_event", "detail": str(exc)})

        scope = str(b.get("scope") or "one")
        if scope not in SERIES_SCOPES:
            return json_fn(400, {"error": "invalid_scope", "detail": "改动只能作用于这一次、这一次和以后的、或整串"})
        # 展开结果里的 occurrence_start 是「改期后的开始时间」，recurrence_id 才是这一场在原串里的身份；以后者为准。
        raw_occ = b.get("recurrence_id") or b.get("occurrence_start") or request.query_params.get("recurrence_id") or request.query_params.get("occurrence_start") or ""
        z = ZoneInfo(tz_name)
        async with state.pool.acquire() as conn, _new_http() as http_client:
            tx = conn.transaction()
            await tx.start()
            try:
                existing = await _lock_mutable_rows(conn, rid, scope)
                if existing is None:
                    await tx.rollback()
                    return json_fn(404, {"error": "not_found", "detail": "找不到这条日程"})
                reason = await _reject_if_readonly_batch(conn, state.sealer, existing, scope)
                if reason:
                    raise caldav.CalDAVForbiddenError(reason)

                try:
                    raw_ics_plain = _plain_recurring_ics(state.sealer, existing)
                except ics_recurrence.RecurrenceSafetyError as exc:
                    await tx.rollback()
                    return _invalid_ics_response(json_fn, exc)
                if ics_recurrence.ics_has_recurrence(raw_ics_plain):
                    try:
                        occ_dt = _parse_occurrence_dt(raw_occ, z)
                    except CalendarInputError as exc:
                        await tx.rollback()
                        return _invalid_occ_response(json_fn, exc)
                    m_title = state.sealer.open(existing["summary"]) if existing["summary"] else "（无标题）"
                    m_loc = state.sealer.open(existing["location"]) if existing["location"] else ""
                    m_desc = state.sealer.open(existing["description"]) if existing["description"] else ""
                    keep_sync = "local" if existing["sync_state"] == "local_only" else sync_target
                    follow_uid = f"hk-{uuid.uuid4().hex}@hakoniwa"
                    try:
                        # 真正拆出的新串用新 UID；从第一场就分裂时旧串不复存在，引擎会让新串沿用原 UID。
                        new_ics = _recurring_patch(
                            scope, raw_ics_plain, occ_dt, title=title, start_at=start_at, end_at=end_at, all_day=all_day,
                            location=location, description=description, tz_name=tz_name, master_start=existing["start_at"],
                            new_uid=follow_uid,
                        )
                    except CalendarInputError as exc:
                        await tx.rollback()
                        return _invalid_occ_response(json_fn, exc)
                    except (ValueError, ics_recurrence.RecurrenceSafetyError, caldav.InvalidICSError) as exc:
                        await tx.rollback()
                        return _invalid_ics_response(json_fn, exc)
                    if scope == "one":
                        patched_ics = new_ics
                        row, _, flush_note = await caldav.save_owner_event(
                            conn, state.sealer, rid=existing["id"],
                            title=m_title, start_at=existing["start_at"], end_at=existing["end_at"],
                            all_day=bool(existing["all_day"]), location=m_loc, description=m_desc,
                            raw_ics=patched_ics, source_kind=existing["source_kind"] or "local",
                            sync_target=keep_sync, http=http_client,
                        )
                        ev = serialize_event_row(
                            {
                                **dict(row),
                                "start_at": start_at, "end_at": end_at, "all_day": all_day,
                                "_plain_summary": title, "_plain_location": location, "_plain_description": description,
                                "is_recurring_raw": True, "is_override": True,
                                "occurrence_start": start_at.astimezone(z).isoformat(),
                                "recurrence_id": occ_dt.astimezone(timezone.utc).isoformat(),
                            },
                            state.sealer, z,
                        )
                        ev["changed"] = 1
                    elif scope == "following":
                        old_ics, new_ics = new_ics
                        if old_ics is None:
                            # 行上的 uid 不变，和资源里的 UID 保持一致（CalDAV 的 href 也跟着不变）。
                            row, _, flush_note = await caldav.save_owner_event(
                                conn, state.sealer, rid=existing["id"],
                                title=title, start_at=start_at, end_at=end_at, all_day=all_day,
                                location=location, description=description, raw_ics=new_ics or raw_ics_plain,
                                source_kind=existing["source_kind"] or "local", sync_target=keep_sync, http=http_client,
                            )
                            ev = serialize_event_row(row, state.sealer, z)
                            ev["changed"] = 1
                        else:
                            await caldav.save_owner_event(
                                conn, state.sealer, rid=existing["id"],
                                title=m_title, start_at=existing["start_at"], end_at=existing["end_at"],
                                all_day=bool(existing["all_day"]), location=m_loc, description=m_desc,
                                raw_ics=old_ics, source_kind=existing["source_kind"] or "local",
                                sync_target=keep_sync, http=None,
                            )
                            new_row, _, flush_note = await caldav.save_owner_event(
                                conn, state.sealer, uid=follow_uid,
                                title=title, start_at=start_at, end_at=end_at, all_day=all_day,
                                location=location, description=description, raw_ics=new_ics or "",
                                source_kind=existing["source_kind"] or "local", sync_target=keep_sync, http=http_client,
                            )
                            ev = serialize_event_row(new_row, state.sealer, z)
                            ev["changed"] = 2
                    else:
                        shift = start_at.astimezone(z).date() - occ_dt.astimezone(z).date()
                        m_start, m_end = _moved(start_at, end_at, all_day, existing["start_at"].astimezone(z).date() + shift, z)
                        patched_ics = new_ics
                        row, _, flush_note = await caldav.save_owner_event(
                            conn, state.sealer, rid=existing["id"],
                            title=title, start_at=m_start, end_at=m_end, all_day=all_day,
                            location=location, description=description, raw_ics=patched_ics,
                            source_kind=existing["source_kind"] or "local", sync_target=keep_sync, http=http_client,
                        )
                        ev = serialize_event_row(row, state.sealer, z)
                        ev["changed"] = 1
                else:
                    targets = await _series_targets(conn, existing, scope)
                    # 这一条挪了几天，一串里别的也挪几天；钟点、标题、地点、备注都照这一次填的
                    shift = start_at.astimezone(z).date() - existing["start_at"].astimezone(z).date()
                    row, flush_note = None, "local"
                    for t in targets:
                        if t["id"] == rid:
                            s_at, e_at = start_at, end_at
                        else:
                            s_at, e_at = _moved(start_at, end_at, all_day, t["start_at"].astimezone(z).date() + shift, z)
                        saved, _, note = await caldav.save_owner_event(
                            conn,
                            state.sealer,
                            rid=t["id"],
                            title=title,
                            start_at=s_at,
                            end_at=e_at,
                            all_day=all_day,
                            location=location,
                            description=description,
                            sync_target=sync_target,
                            http=http_client if t["id"] == rid else None,
                        )
                        if t["id"] == rid:
                            row, flush_note = saved, note
                    ev = serialize_event_row(row, state.sealer, z)
                    ev["changed"] = len(targets)
                await tx.commit()
            except caldav.CalDAVForbiddenError as exc:
                if conn.is_in_transaction():
                    await tx.rollback()
                return json_fn(403, {"error": "readonly_source", "detail": str(exc)})
            except BaseException:
                if conn.is_in_transaction():
                    await tx.rollback()
                raise
        from .streams import publish_space_event
        publish_space_event(
            "resource_changed",
            {"collection": "calendar_events", "date": ev.get("date") or ""},
        )
        return json_fn(200, {"ok": True, "event": ev, "sync_result": flush_note})

    @api_wrap("write")
    async def api_space_calendar_update_body(request: Request, who: Principal) -> Response:
        del who
        return await _do_update(request)

    @api_wrap("write")
    async def api_space_calendar_update_path(request: Request, who: Principal) -> Response:
        del who
        return await _do_update(request, str(request.path_params.get("event_id") or ""))

    async def _do_delete(request: Request, path_id: str = "") -> Response:
        rid = (path_id or str(request.query_params.get("id") or "")).strip()
        raw_occ = str(request.query_params.get("recurrence_id") or request.query_params.get("occurrence_start") or "").strip()
        if not rid:
            try:
                b = await body_fn(request)
                if isinstance(b, dict):
                    rid = str(b.get("id") or "").strip()
                    raw_occ = raw_occ or str(b.get("recurrence_id") or b.get("occurrence_start") or "").strip()
            except Exception:  # noqa: BLE001
                rid = ""
        if not rid:
            return json_fn(400, {"error": "missing_id", "detail": "缺少日程 id"})
        scope = str(request.query_params.get("scope") or "one")
        if scope not in SERIES_SCOPES:
            return json_fn(400, {"error": "invalid_scope", "detail": "删除只能作用于这一次、这一次和以后的、或整串"})
        tz_name = state.settings.timezone or "Asia/Tokyo"
        z = ZoneInfo(tz_name)
        async with state.pool.acquire() as conn, _new_http() as http_client:
            tx = conn.transaction()
            await tx.start()
            try:
                existing = await _lock_mutable_rows(conn, rid, scope)
                if existing is not None:
                    reason = await _reject_if_readonly_batch(conn, state.sealer, existing, scope)
                    if reason:
                        raise caldav.CalDAVForbiddenError(reason)
                try:
                    raw_ics_plain = _plain_recurring_ics(state.sealer, existing)
                except ics_recurrence.RecurrenceSafetyError as exc:
                    await tx.rollback()
                    return _invalid_ics_response(json_fn, exc)
                if existing is not None and scope in ("one", "following") and ics_recurrence.ics_has_recurrence(raw_ics_plain):
                    try:
                        occ_dt = _parse_occurrence_dt(raw_occ, z)
                        occ_dt = ics_recurrence.resolve_occurrence_identity(raw_ics_plain, occ_dt, tz_name=tz_name)
                    except (CalendarInputError, ValueError) as exc:
                        await tx.rollback()
                        return _invalid_occ_response(json_fn, exc)
                    m_title = state.sealer.open(existing["summary"]) if existing["summary"] else "（无标题）"
                    m_loc = state.sealer.open(existing["location"]) if existing["location"] else ""
                    m_desc = state.sealer.open(existing["description"]) if existing["description"] else ""
                    keep_sync = "local" if existing["sync_state"] == "local_only" else "auto"
                    try:
                        if scope == "one":
                            # 单次删除：occ_dt 是这一场在原串里的身份，改过期的实例按它原来的 RECURRENCE-ID 删。
                            patched_ics = ics_recurrence.add_ics_exdate(raw_ics_plain, occ_dt, tz_name=tz_name)
                        else:
                            old_ics, _ = ics_recurrence.truncate_ics_following(raw_ics_plain, occ_dt, new_event=None, tz_name=tz_name)
                    except (ValueError, ics_recurrence.RecurrenceSafetyError, caldav.InvalidICSError) as exc:
                        await tx.rollback()
                        return _invalid_ics_response(json_fn, exc)
                    if scope == "one":
                        _, _, flush_note = await caldav.save_owner_event(
                            conn, state.sealer, rid=existing["id"],
                            title=m_title, start_at=existing["start_at"], end_at=existing["end_at"],
                            all_day=bool(existing["all_day"]), location=m_loc, description=m_desc,
                            raw_ics=patched_ics, source_kind=existing["source_kind"] or "local",
                            sync_target=keep_sync, http=http_client,
                        )
                        removed, count = True, 1
                    else:
                        if old_ics is None:
                            removed, flush_note = await caldav.delete_owner_event(conn, state.sealer, rid=existing["id"], http=http_client)
                            count = int(removed)
                        else:
                            _, _, flush_note = await caldav.save_owner_event(
                                conn, state.sealer, rid=existing["id"],
                                title=m_title, start_at=existing["start_at"], end_at=existing["end_at"],
                                all_day=bool(existing["all_day"]), location=m_loc, description=m_desc,
                                raw_ics=old_ics, source_kind=existing["source_kind"] or "local",
                                sync_target=keep_sync, http=http_client,
                            )
                            removed, count = True, 1
                else:
                    targets = await _series_targets(conn, existing, scope) if existing is not None else [{"id": rid}]
                    removed, flush_note, count = False, "local", 0
                    for t in targets:
                        # 点的这一条马上同步删；一串里别的排进同步队列（Google 那边后台跟着删）
                        gone, note = await caldav.delete_owner_event(conn, state.sealer, rid=t["id"], http=http_client if t["id"] == rid else None)
                        count += int(gone)
                        if t["id"] == rid:
                            removed, flush_note = gone, note
                    if not removed:
                        await tx.rollback()
                        return json_fn(404, {"error": "not_found", "detail": "那条日程已经不在了"})
                await tx.commit()
            except caldav.CalDAVForbiddenError as exc:
                if conn.is_in_transaction():
                    await tx.rollback()
                return json_fn(403, {"error": "readonly_source", "detail": str(exc)})
            except BaseException:
                if conn.is_in_transaction():
                    await tx.rollback()
                raise
        return json_fn(200, {"ok": True, "deleted": rid, "count": count, "sync_result": flush_note})

    @api_wrap("write")
    async def api_space_calendar_delete_query(request: Request, who: Principal) -> Response:
        del who
        return await _do_delete(request)

    @api_wrap("write")
    async def api_space_calendar_delete_path(request: Request, who: Principal) -> Response:
        del who
        return await _do_delete(request, str(request.path_params.get("event_id") or ""))

    @api_wrap("write")
    async def api_space_calendar_sync_now(request: Request, who: Principal) -> Response:
        del request, who
        async with _new_http() as http_client:
            res = await gcal.sync(state.pool, state.sealer, http_client)
        errors: list[str] = []
        synced = 0
        if isinstance(res, dict):
            for k, v in res.items():
                if k == "reminders":
                    continue
                if isinstance(v, str) and v.startswith("失败"):
                    errors.append(f"{k}：{v}")
                elif isinstance(v, dict):
                    synced += 1
        return json_fn(200, {
            "ok": len(errors) == 0,
            "synced_accounts": synced,
            "errors": errors,
            "result": res,
        })

    @api_wrap("write")
    async def api_space_calendar_caldav_token(request: Request, who: Principal) -> Response:
        b = await body_fn(request)
        rotate = bool(isinstance(b, dict) and b.get("rotate"))
        async with state.pool.acquire() as conn:
            tok = await caldav.ensure_or_rotate_token(conn, state.sealer, f"{who.kind}:{who.name}", rotate=rotate)
            info = await caldav.token_status(conn, state.sealer, state.settings)
        return json_fn(200, {"ok": True, "token": tok, **info})

    return [
        Route("/api/space/calendar", api_space_calendar_get, methods=["GET"]),
        Route("/api/space/calendar/events", api_space_calendar_create, methods=["POST"]),
        Route("/api/space/calendar/events", api_space_calendar_update_body, methods=["PATCH"]),
        Route("/api/space/calendar/events", api_space_calendar_delete_query, methods=["DELETE"]),
        Route("/api/space/calendar/events/{event_id:path}", api_space_calendar_update_path, methods=["PATCH"]),
        Route("/api/space/calendar/events/{event_id:path}", api_space_calendar_delete_path, methods=["DELETE"]),
        Route("/api/space/calendar/sync", api_space_calendar_sync_now, methods=["POST"]),
        Route("/api/space/calendar/caldav-token", api_space_calendar_caldav_token, methods=["POST"]),
    ]
