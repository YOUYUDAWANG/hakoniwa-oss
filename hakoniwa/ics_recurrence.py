"""统一 RFC 5545 iCalendar (.ics) 解析、周期展开、无损补丁与窗口投影引擎。

层级约束：零第三方依赖、零 DB/HTTP/箱庭内部模块依赖的纯标准库叶子模块，
可被 caldav / mail_safety / calendar_hub / gcal / mailbox / living_desk / review_hub /
review_footprints / sense_distill / nijika_bridge 安全顶层导入，严格遵守 .importlinter 契约。
"""

from __future__ import annotations

import calendar as pycal
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone, tzinfo
import logging
import re
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

log = logging.getLogger("hakoniwa.ics_recurrence")

MAX_PERIOD_STEPS = 50_000
MAX_OCCURRENCES = 2000
MAX_DAILY_TIMESET = 48

_OFFSET_RE = re.compile(r"^([+-])(\d{2})(\d{2})(?:(\d{2}))?$")
_WEEKDAY_MAP = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
_BYDAY_TOKEN_RE = re.compile(r"^([+-]?\d+)?(MO|TU|WE|TH|FR|SA|SU)$")
_DUR_RE = re.compile(
    r"^(?P<sign>[+-])?P(?:(?P<weeks>\d+)W)?(?:(?P<days>\d+)D)?"
    r"(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$",
    re.I,
)
_SUPPORTED_BY_KEYS = frozenset(
    {"BYMONTH", "BYMONTHDAY", "BYDAY", "BYSETPOS", "BYHOUR", "BYMINUTE", "BYSECOND", "BYWEEKNO", "BYYEARDAY"}
)

_RECURRENCE_HINT_RE = re.compile(r"(?:^|\r|\n)\s*(?:RRULE|RDATE|RECURRENCE-ID)\s*[;:]", re.I)

WINDOWS_TZ_MAP: dict[str, str] = {
    "eastern standard time": "America/New_York",
    "us eastern standard time": "America/New_York",
    "central standard time": "America/Chicago",
    "mountain standard time": "America/Denver",
    "pacific standard time": "America/Los_Angeles",
    "tokyo standard time": "Asia/Tokyo",
    "china standard time": "Asia/Shanghai",
    "taipei standard time": "Asia/Taipei",
    "singapore standard time": "Asia/Singapore",
    "korea standard time": "Asia/Seoul",
    "india standard time": "Asia/Kolkata",
    "gmt standard time": "Europe/London",
    "greenwich standard time": "UTC",
    "utc": "UTC",
    "w. europe standard time": "Europe/Berlin",
    "romance standard time": "Europe/Paris",
    "central europe standard time": "Europe/Budapest",
    "central european standard time": "Europe/Warsaw",
    "aus eastern standard time": "Australia/Sydney",
}

TOKYO_VTIMEZONE_LINES: tuple[str, ...] = (
    "BEGIN:VTIMEZONE",
    "TZID:Asia/Tokyo",
    "BEGIN:STANDARD",
    "TZOFFSETFROM:+0900",
    "TZOFFSETTO:+0900",
    "TZNAME:JST",
    "DTSTART:19700101T000000",
    "END:STANDARD",
    "END:VTIMEZONE",
)
TOKYO_VTIMEZONE = "\r\n".join(TOKYO_VTIMEZONE_LINES) + "\r\n"


class RecurrenceSafetyError(ValueError):
    """不受信任的 RRULE 触及高频或有界展开安全熔断上限时抛出。"""

    def __init__(self, message: str = "", *, code: str = "unsupported_rule") -> None:
        super().__init__(message)
        # unsupported_rule：这条规则现在展不开；window_limit：规则没问题，只是这一次要看的范围太大。
        self.code = code


# 展开被拦下时给用户看的一句话。技术原因留在日志和 `detail` 里。
DEGRADE_REASONS: dict[str, tuple[str, str]] = {
    "unsupported_rule": (
        "recurrence_unsupported",
        "这条日程的重复规则暂时读不了，先按第一场显示",
    ),
    "window_limit": (
        "recurrence_window_limit",
        f"这段时间里这场重复日程的场次太多，只列出了前 {MAX_OCCURRENCES} 场，缩小查看范围可以看到全部",
    ),
    "corrupt_ics": (
        "recurrence_data_damaged",
        "这条日程的重复数据已损坏，只显示第一场",
    ),
}


def degrade_reason(code: str, detail: str = "") -> dict[str, str]:
    """降级原因的结构化说明：`code` 给程序判断，`reason_code` / `detail` 给界面。"""
    reason_code, text = DEGRADE_REASONS.get(code, DEGRADE_REASONS["unsupported_rule"])
    return {"code": code, "reason_code": reason_code, "detail": text, "raw": detail[:200]}


# ============================================================================
# 1. 自定义 VTIMEZONE（STANDARD / DAYLIGHT）与 PEP 495 DST 缺口/回拨处理
# ============================================================================
def parse_utc_offset(raw: str) -> timedelta | None:
    m = _OFFSET_RE.match((raw or "").strip())
    if not m:
        return None
    sign = -1 if m.group(1) == "-" else 1
    delta = timedelta(
        hours=int(m.group(2)),
        minutes=int(m.group(3)),
        seconds=int(m.group(4) or 0),
    )
    return sign * delta


@dataclass(frozen=True)
class VtzObservance:
    kind: str  # "STANDARD" | "DAYLIGHT"
    dtstart_naive: datetime
    offset_from: timedelta
    offset_to: timedelta
    tzname: str
    bymonth: int | None = None
    byday: tuple[int | None, int] | None = None
    bymonthday: int | None = None
    # 无 RRULE 时 observance 的显式过渡点：DTSTART 本身，加上 RFC 5545 允许的 RDATE 列出的后续历史过渡。
    rdates: tuple[datetime, ...] = ()

    @property
    def is_ruleless(self) -> bool:
        return self.bymonth is None and self.byday is None and self.bymonthday is None

    def transition_local_in_year(self, year: int) -> datetime | None:
        if self.is_ruleless:
            return None  # 无规则 observance 的过渡点由 fixed_transitions() 整体给出，不逐年生成
        if year < self.dtstart_naive.year:
            return None
        month = self.bymonth or self.dtstart_naive.month
        if not (1 <= month <= 12):
            return None
        last_d = pycal.monthrange(year, month)[1]
        target_day: date | None = None
        if self.byday is not None:
            ord_n, wd = self.byday
            wd_days = [date(year, month, d) for d in range(1, last_d + 1) if date(year, month, d).weekday() == wd]
            if not wd_days:
                return None
            if ord_n is None or ord_n == 1:
                target_day = wd_days[0]
            elif ord_n > 0 and ord_n <= len(wd_days):
                target_day = wd_days[ord_n - 1]
            elif ord_n < 0 and abs(ord_n) <= len(wd_days):
                target_day = wd_days[ord_n]
        elif self.bymonthday is not None:
            md = self.bymonthday if self.bymonthday > 0 else (last_d + 1 + self.bymonthday)
            if 1 <= md <= last_d:
                target_day = date(year, month, md)
        elif self.dtstart_naive.day <= last_d:
            target_day = date(year, month, self.dtstart_naive.day)
        if target_day is None:
            return None
        cand = datetime.combine(target_day, self.dtstart_naive.time())
        return cand if cand >= self.dtstart_naive else None

    def fixed_transitions(self) -> tuple[datetime, ...]:
        """无规则 observance 的全部本地过渡壁钟（DTSTART + RDATE），升序。"""
        return tuple(sorted({self.dtstart_naive, *self.rdates}))


class CustomVTimezone(tzinfo):
    """解析自 iCalendar VTIMEZONE 块的纯标准库动态时区实现。"""

    def __init__(self, tzid: str, observances: list[VtzObservance]) -> None:
        self.key = tzid
        self._obs = list(observances)
        stds = [o.offset_to for o in observances if o.kind == "STANDARD"]
        self._std_offset = stds[0] if stds else (observances[0].offset_to if observances else timedelta(0))

    def _transitions(self, year: int) -> list[tuple[datetime, datetime, VtzObservance]]:
        """过渡表 [(UTC 生效时刻, 本地过渡壁钟, 之后生效的 observance)]，按 UTC 升序。

        无 RRULE 的 observance 只有 DTSTART 一个过渡点，始终收入表中：它的偏移保持到下一条过渡为止，
        下一条可能永远不来，所以 1970 年的规则到 2026 年仍是最后一次生效的偏移。
        带 RRULE 的 observance 取 `year-1 .. year+1` 三年（决定当前偏移的只可能是最近一年内的那次过渡）。
        """
        out: list[tuple[datetime, datetime, VtzObservance]] = []
        for o in self._obs:
            points = o.fixed_transitions() if o.is_ruleless else tuple(
                tl for y in range(max(o.dtstart_naive.year, year - 1), min(9999, year + 1) + 1)
                if (tl := o.transition_local_in_year(y)) is not None
            )
            out.extend((tl - o.offset_from, tl, o) for tl in points)
        out.sort(key=lambda x: x[0])
        return out

    def _resolve(self, dt: datetime | None) -> VtzObservance | None:
        if not self._obs:
            return None
        if dt is None or len(self._obs) == 1:
            return self._obs[0]
        wall = dt.replace(tzinfo=None)
        trans = self._transitions(wall.year)
        if not trans:
            earliest = min(self._obs, key=lambda o: o.dtstart_naive)
            return next(
                (o for o in self._obs if o.offset_to == earliest.offset_from),
                VtzObservance("STANDARD", earliest.dtstart_naive, earliest.offset_from, earliest.offset_from, earliest.tzname),
            )
        _first_utc, _first_local, first_obs = trans[0]
        # 早于一切过渡时的偏移：最早那条过渡的 TZOFFSETFROM。绝不提前套用未来过渡的 TZOFFSETTO。
        # 名字和种类取「本来就用这个偏移」的那个 observance（多半是标准时间），这样 2 月不会被标成夏令时。
        before_first = next(
            (o for o in self._obs if o.offset_to == first_obs.offset_from),
            VtzObservance("STANDARD", first_obs.dtstart_naive, first_obs.offset_from, first_obs.offset_from, first_obs.tzname),
        )

        def offset_at(utc_guess: datetime) -> VtzObservance:
            """UTC 轴上 `utc_guess` 时刻生效的 observance：最后一条不晚于它的过渡。"""
            hit = before_first
            for utc_at, _local, obs in trans:
                if utc_at > utc_guess:
                    break
                hit = obs
            return hit

        # PEP 495：tzinfo 收到的壁钟可能来自本地时间，也可能是 Python 从 UTC 换算途中传入的，无法区分，
        # 所以只认「自洽」——假设一个偏移把壁钟换成 UTC，再用那个时刻的真实偏移复核，前后一致才算数。
        offsets = {before_first.offset_to, *(o.offset_to for o in self._obs)}
        consistent = sorted(
            {o.offset_to: o for off in offsets for o in [offset_at(wall - off)] if o.offset_to == off}.values(),
            key=lambda o: o.offset_to,
        )
        if len(consistent) == 1:
            return consistent[0]
        if len(consistent) > 1:
            # 回拨区间：同一个壁钟出现两遍，fold=0 是偏移较大的那一遍（夏令时），fold=1 是另一遍。
            return consistent[-1] if not dt.fold else consistent[0]

        skipped = [(local_at, obs) for _utc, local_at, obs in trans if local_at <= wall < local_at + (obs.offset_to - obs.offset_from)]
        # 没有自洽解 = 春跳缺口，这个壁钟不存在。返回过渡之前的偏移：02:30-05:00 = 07:30Z，
        # 换回本地正好是顺延后的 03:30 EDT，与 IANA ZoneInfo 一致（返回新偏移反而会倒退成 01:30 EST）。
        # 名字取过渡之前的那个 observance 的（缺口里仍是标准时间），与 IANA 的 EST 标签一致。
        prior = next((o for o in self._obs if o.offset_to == skipped[0][1].offset_from), None)
        return prior or before_first

    def resolve_wall(self, wall: datetime) -> datetime:
        """把一个本地壁钟（不带 tzinfo）定位成真实时刻；落在春跳缺口里的壁钟向前顺延到缺口结束后的同一时刻。

        tzinfo 协议下 utcoffset() 对缺口里的壁钟只能返回过渡之前的偏移，所以 02:30（02:00->03:00 缺口）会被定位成
        01:30 标准时间。IANA ZoneInfo 的做法是把它当成 03:30 夏令时：真实时刻 = 壁钟 - 过渡前的偏移。
        """
        if len(self._obs) >= 2:
            for _utc, local_at, obs in self._transitions(wall.year):
                shift = obs.offset_to - obs.offset_from
                if shift > timedelta(0) and local_at <= wall < local_at + shift:
                    return (wall - obs.offset_from).replace(tzinfo=timezone.utc).astimezone(self)
        return wall.replace(tzinfo=self, fold=0)

    def fromutc(self, dt: datetime) -> datetime:
        """UTC -> 本地。`dt` 是「UTC 壁钟 + 本时区」，在 UTC 轴上查表没有歧义。

        tzinfo 的默认实现靠 `utcoffset() - dst()` 反推本地壁钟，落在过渡附近时会把壁钟推进春跳缺口
        （07:30Z 被算成 02:30 标准时间，而它其实是 03:30 夏令时）。这里直接按 UTC 生效时刻取偏移。
        """
        utc_wall = dt.replace(tzinfo=None)
        if not self._obs:
            return dt.replace(tzinfo=self)
        hit_utc, hit = None, None
        for utc_at, _local, obs in self._transitions(utc_wall.year):
            if utc_at > utc_wall:
                break
            hit_utc, hit = utc_at, obs
        if hit is None:
            first = min(self._obs, key=lambda o: o.dtstart_naive)
            return (dt + first.offset_from).replace(tzinfo=self)
        local = dt + hit.offset_to
        # 秋回拨：时钟拨回之后的那一小时里，同一个壁钟会再出现一遍。UTC 上处在后一遍时标 fold=1（PEP 495）。
        overlap = hit.offset_from - hit.offset_to
        in_second_pass = overlap > timedelta(0) and utc_wall - hit_utc < overlap
        return local.replace(tzinfo=self, fold=1 if in_second_pass else 0)

    def utcoffset(self, dt: datetime | None) -> timedelta:
        obs = self._resolve(dt)
        return obs.offset_to if obs is not None else timedelta(0)

    def dst(self, dt: datetime | None) -> timedelta:
        obs = self._resolve(dt)
        if obs is None or obs.kind != "DAYLIGHT":
            return timedelta(0)
        return max(timedelta(0), obs.offset_to - self._std_offset)

    def tzname(self, dt: datetime | None) -> str:
        obs = self._resolve(dt)
        return (obs.tzname or self.key) if obs is not None else self.key


def combine_wall_time(d: date, t: time, tz: tzinfo) -> datetime:
    """组合本地日期与壁钟时间：春跳缺口向前顺延，秋回拨锚定 fold=0。"""
    if isinstance(tz, CustomVTimezone):
        return tz.resolve_wall(datetime.combine(d, t))
    cand = datetime.combine(d, t, tz).replace(fold=0)
    roundtrip = cand.astimezone(timezone.utc).astimezone(tz)
    if roundtrip.replace(tzinfo=None) != cand.replace(tzinfo=None):
        return roundtrip
    return cand


# ============================================================================
# 2. RFC 5545 文本解析、属性切分与多 VEVENT 资源解析
# ============================================================================
def unfold_ics_lines(raw_ics: str) -> list[str]:
    norm = (raw_ics or "").replace("\r\n", "\n").replace("\r", "\n")
    unfolded = re.sub(r"\n[ \t]", "", norm)
    return [ln for ln in unfolded.split("\n") if ln.strip()]


def unescape_ics_text(val: str) -> str:
    out: list[str] = []
    i = 0
    s = val or ""
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n:
            nxt = s[i + 1]
            if nxt in ("n", "N"):
                out.append("\n")
            elif nxt == "r" and i + 3 < n and s[i + 2 : i + 4] == "\\n":
                out.append("\n")
                i += 2
            elif nxt in ("\\", ";", ","):
                out.append(nxt)
            else:
                out.append(nxt)
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def escape_ics_text(val: str) -> str:
    return (
        (val or "")
        .replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def split_ics_prop(line: str) -> tuple[str, dict[str, str], str]:
    """按 RFC 5545 切分属性行，严格尊重参数双引号内的冒号与分号。"""
    in_q = False
    colon_idx = -1
    for i, ch in enumerate(line):
        if ch == '"':
            in_q = not in_q
        elif ch == ":" and not in_q:
            colon_idx = i
            break
    if colon_idx <= 0:
        return line.strip().upper(), {}, ""
    left, value = line[:colon_idx], line[colon_idx + 1 :]
    segs: list[str] = []
    buf: list[str] = []
    in_q = False
    for ch in left:
        if ch == '"':
            in_q = not in_q
            buf.append(ch)
        elif ch == ";" and not in_q:
            segs.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    segs.append("".join(buf))
    name = segs[0].strip().upper()
    params: dict[str, str] = {}
    for p in segs[1:]:
        if "=" in p:
            pk, pv = p.split("=", 1)
            params[pk.strip().upper()] = pv.strip().strip('"')
    return name, params, value


def parse_vtimezone_block(lines: list[str]) -> tuple[str, tzinfo] | None:
    tzid = ""
    observances: list[VtzObservance] = []
    cur_kind = ""
    cur_props: dict[str, str] = {}
    cur_rdates: list[datetime] = []

    def _naive_dt(raw: str) -> datetime:
        raw = (raw or "").strip().rstrip("Z")
        try:
            return datetime(
                int(raw[0:4]), int(raw[4:6]), int(raw[6:8]),
                int(raw[9:11]) if len(raw) >= 11 else 0,
                int(raw[11:13]) if len(raw) >= 13 else 0,
                int(raw[13:15]) if len(raw) >= 15 else 0,
            )
        except (ValueError, IndexError):
            return datetime(1970, 1, 1)

    for ln in lines:
        up = ln.strip().upper()
        if up in ("BEGIN:STANDARD", "BEGIN:DAYLIGHT"):
            cur_kind = up.split(":", 1)[1]
            cur_props = {}
            cur_rdates = []
            continue
        if up in ("END:STANDARD", "END:DAYLIGHT"):
            if cur_kind and "TZOFFSETTO" in cur_props:
                off_to = parse_utc_offset(cur_props["TZOFFSETTO"])
                off_from = parse_utc_offset(cur_props.get("TZOFFSETFROM", cur_props["TZOFFSETTO"]))
                dt_naive = _naive_dt(cur_props.get("DTSTART", "19700101T000000"))
                bymonth = bymonthday = None
                byday = None
                if "RRULE" in cur_props:
                    for kv in cur_props["RRULE"].split(";"):
                        if "=" not in kv:
                            continue
                        rk, rv = kv.split("=", 1)
                        rk, rv = rk.strip().upper(), rv.strip().upper()
                        try:
                            if rk == "BYMONTH":
                                bymonth = int(rv.split(",")[0])
                            elif rk == "BYMONTHDAY":
                                bymonthday = int(rv.split(",")[0])
                            elif rk == "BYDAY":
                                m = _BYDAY_TOKEN_RE.match(rv.split(",")[0].strip())
                                if m:
                                    byday = (int(m.group(1)) if m.group(1) else None, _WEEKDAY_MAP[m.group(2)])
                        except ValueError:
                            continue
                if off_to is not None and off_from is not None:
                    observances.append(
                        VtzObservance(
                            kind=cur_kind,
                            dtstart_naive=dt_naive,
                            offset_from=off_from,
                            offset_to=off_to,
                            tzname=cur_props.get("TZNAME", tzid),
                            bymonth=bymonth,
                            byday=byday,
                            bymonthday=bymonthday,
                            rdates=tuple(cur_rdates),
                        )
                    )
            cur_kind = ""
            continue
        k, _params, v = split_ics_prop(ln)
        if cur_kind:
            if k == "RDATE":
                cur_rdates.extend(_naive_dt(item) for item in v.split(",") if item.strip())
                continue
            cur_props[k] = v.strip()
        elif k == "TZID":
            tzid = v.strip().strip('"')

    if not tzid or not observances:
        return None
    if len(observances) == 1 and observances[0].is_ruleless and not observances[0].rdates:
        return tzid, timezone(observances[0].offset_to, name=observances[0].tzname or tzid)
    return tzid, CustomVTimezone(tzid, observances)


def resolve_tz(
    tzid: str,
    default_tz: tzinfo,
    vtz_map: dict[str, tzinfo] | None = None,
    *,
    unknown_fallback_utc: bool = False,
) -> tuple[tzinfo, bool]:
    """解析 TZID：优先 IANA/Windows 标准映射，其次自定义 VTIMEZONE，未知则按策略回落并标记 tz_unknown。"""
    clean = (tzid or "").strip().strip('"')
    if not clean:
        return default_tz, False
    mapped = WINDOWS_TZ_MAP.get(clean.lower(), clean)
    try:
        return ZoneInfo(mapped), False
    except (ZoneInfoNotFoundError, ValueError):
        pass
    if vtz_map and clean in vtz_map:
        return vtz_map[clean], False
    return (timezone.utc if unknown_fallback_utc else default_tz), True


def parse_ics_datetime(
    val: str,
    params: dict[str, str],
    default_tz: tzinfo,
    vtz_map: dict[str, tzinfo] | None = None,
    *,
    keep_utc_tz: bool = False,
    unknown_fallback_utc: bool = False,
    return_unknown: bool = False,
) -> Any:
    """解析 iCalendar DATE / DATE-TIME；VALUE=DATE 作为浮动全天日期绝不误套 UTC 偏移。"""
    s = (val or "").strip()
    is_date = params.get("VALUE", "").upper() == "DATE" or (len(s) == 8 and s.isdigit())
    if is_date:
        if len(s) < 8 or not s[:8].isdigit():
            raise ValueError(f"不认识的 iCalendar 日期格式：{val!r}")
        d = date(int(s[0:4]), int(s[4:6]), int(s[6:8]))
        dt = combine_wall_time(d, time.min, default_tz)
        return (dt, True, False) if return_unknown else (dt, True)

    is_utc = s.endswith("Z") or s.endswith("z")
    core = s[:-1] if is_utc else s
    if "T" not in core or len(core) < 15:
        raise ValueError(f"不认识的 iCalendar 时间格式：{val!r}")
    d_part = date(int(core[0:4]), int(core[4:6]), int(core[6:8]))
    t_part = time(int(core[9:11]), int(core[11:13]), int(core[13:15]))
    if is_utc:
        dt_utc = datetime.combine(d_part, t_part, timezone.utc)
        dt = dt_utc if keep_utc_tz else dt_utc.astimezone(default_tz)
        return (dt, False, False) if return_unknown else (dt, False)
    tz, unknown = resolve_tz(
        params.get("TZID", ""), default_tz, vtz_map, unknown_fallback_utc=unknown_fallback_utc
    )
    dt = combine_wall_time(d_part, t_part, tz)
    return (dt, False, unknown) if return_unknown else (dt, False)


def parse_ics_duration(val: str) -> timedelta | None:
    m = _DUR_RE.match((val or "").strip().upper())
    if not m:
        return None
    delta = timedelta(
        weeks=int(m.group("weeks") or 0),
        days=int(m.group("days") or 0),
        hours=int(m.group("hours") or 0),
        minutes=int(m.group("minutes") or 0),
        seconds=int(m.group("seconds") or 0),
    )
    if delta.total_seconds() == 0:
        return None
    return -delta if m.group("sign") == "-" else delta


@dataclass
class VEventComponent:
    uid: str
    title: str
    start_at: datetime
    end_at: datetime
    all_day: bool
    status: str = "confirmed"
    location: str = ""
    description: str = ""
    rrule: str = ""
    exdates: list[datetime] = field(default_factory=list)
    # EXDATE;VALUE=DATE：只有日期、没有时刻。定时事件按「主事件时区下的本地日期」匹配，不能当成午夜的瞬间。
    exdate_dates: set[date] = field(default_factory=set)
    rdates: list[datetime] = field(default_factory=list)
    # RDATE;VALUE=PERIOD：(开始, 结束)，各自带时长，不被主事件时长截断。
    rdate_periods: list[tuple[datetime, datetime]] = field(default_factory=list)
    recurrence_id: datetime | None = None
    preserved_lines: list[str] = field(default_factory=list)
    raw_block_lines: list[str] = field(default_factory=list)
    raw_wall_time: time | None = None
    has_summary: bool = False
    tz_unknown: bool = False
    sequence: str = "0"
    organizer_email: str = ""
    organizer_name: str = ""
    attendees: list[dict[str, str]] = field(default_factory=list)
    start_tzid: str = ""
    start_is_utc: bool = False
    # DTEND 原有的时区写法；为空表示跟随 DTSTART。
    end_tzid: str = ""
    end_is_utc: bool = False


@dataclass
class ParsedCalendarResource:
    uid: str
    method: str
    master: VEventComponent
    overrides: list[VEventComponent] = field(default_factory=list)
    # 是否存在不带 RECURRENCE-ID 的主 VEVENT。CalDAV 客户端只 PUT 一个例外块时为 False：
    # 此时 master 只是展示用的回退视图，绝不代表「重复规则被删掉了」。
    has_master: bool = True
    calendar_props: list[str] = field(default_factory=list)
    vtimezone_blocks: list[list[str]] = field(default_factory=list)
    vtz_map: dict[str, tzinfo] = field(default_factory=dict)


@dataclass(frozen=True)
class ExpandedOccurrence:
    uid: str
    instance_key: str
    recurrence_id: datetime
    title: str
    start_at: datetime
    end_at: datetime
    all_day: bool
    location: str = ""
    description: str = ""
    status: str = "confirmed"
    is_override: bool = False
    is_recurring: bool = False


_EDITABLE_KEYS = frozenset(
    {"UID", "SUMMARY", "LOCATION", "DESCRIPTION", "DTSTART", "DTEND", "DURATION", "STATUS", "DTSTAMP", "LAST-MODIFIED"}
)


def _parse_single_vevent(
    block_lines: list[str],
    default_tz: tzinfo,
    vtz_map: dict[str, tzinfo],
    *,
    unknown_fallback_utc: bool = False,
) -> VEventComponent:
    sub_depth = 0
    props: dict[str, tuple[dict[str, str], str]] = {}
    exdates: list[datetime] = []
    rdates: list[datetime] = []
    rdate_periods: list[tuple[datetime, datetime]] = []
    exdate_dates: set[date] = set()
    attendees: list[dict[str, str]] = []
    preserved: list[str] = []

    for ln in block_lines:
        up = ln.strip().upper()
        if up.startswith("BEGIN:"):
            sub_depth += 1
            preserved.append(ln)
            continue
        if up.startswith("END:"):
            sub_depth = max(0, sub_depth - 1)
            preserved.append(ln)
            continue
        if sub_depth > 0:
            preserved.append(ln)
            continue
        name, params, val = split_ics_prop(ln)
        if name == "EXDATE":
            for item in val.split(","):
                if item.strip():
                    dt, is_date = parse_ics_datetime(
                        item.strip(), params, default_tz, vtz_map,
                        keep_utc_tz=True, unknown_fallback_utc=unknown_fallback_utc,
                    )
                    if is_date:
                        exdate_dates.add(dt.date())
                    else:
                        exdates.append(dt)
            preserved.append(ln)
        elif name == "RDATE":
            if params.get("VALUE", "").upper() == "PERIOD":
                # RFC 5545 3.3.6：显式周期的结束时间是 start/duration 或 start/end 两种写法之一。
                for item in val.split(","):
                    pieces = item.strip().split("/")
                    if len(pieces) != 2:
                        continue
                    try:
                        st, _ = parse_ics_datetime(
                            pieces[0], params, default_tz, vtz_map,
                            keep_utc_tz=True, unknown_fallback_utc=unknown_fallback_utc,
                        )
                        if pieces[1].upper().startswith("P"):
                            dur = parse_ics_duration(pieces[1])
                            en = st + dur if dur else None
                        else:
                            en, _ = parse_ics_datetime(
                                pieces[1], params, default_tz, vtz_map,
                                keep_utc_tz=True, unknown_fallback_utc=unknown_fallback_utc,
                            )
                    except ValueError:
                        continue
                    if en is not None and en > st:
                        rdate_periods.append((st, en))
            else:
                for item in val.split(","):
                    if item.strip():
                        dt, _ = parse_ics_datetime(
                            item.strip(), params, default_tz, vtz_map,
                            keep_utc_tz=True, unknown_fallback_utc=unknown_fallback_utc,
                        )
                        rdates.append(dt)
            preserved.append(ln)
        elif name == "ATTENDEE":
            addr = re.sub(r"^mailto:", "", val.strip(), flags=re.I).strip()
            attendees.append({
                "name": params.get("CN", "") or addr.split("@")[0],
                "email": addr,
                "role": params.get("ROLE", "REQ-PARTICIPANT"),
                "status": params.get("PARTSTAT", "NEEDS-ACTION").upper(),
            })
            preserved.append(ln)
        else:
            if name not in props:
                props[name] = (params, val)
            if name not in _EDITABLE_KEYS:
                preserved.append(ln)

    if "DTSTART" not in props:
        raise ValueError("iCalendar 缺少 VEVENT 或 DTSTART")
    dtstart_params, dtstart_val = props["DTSTART"]
    dtstart_raw = dtstart_val.strip()
    start_at, all_day, start_unknown = parse_ics_datetime(
        dtstart_raw, dtstart_params, default_tz, vtz_map,
        keep_utc_tz=True, unknown_fallback_utc=unknown_fallback_utc, return_unknown=True,
    )
    start_is_utc = (not all_day) and dtstart_raw.upper().endswith("Z")
    raw_wall_t: time | None = None
    if not all_day and not start_is_utc and "T" in dtstart_raw and len(dtstart_raw) >= 15:
        raw_wall_t = time(int(dtstart_raw[9:11]), int(dtstart_raw[11:13]), int(dtstart_raw[13:15]))

    end_at: datetime | None = None
    end_unknown = False
    if "DTEND" in props:
        end_at, _, end_unknown = parse_ics_datetime(
            props["DTEND"][1], props["DTEND"][0], default_tz, vtz_map,
            keep_utc_tz=True, unknown_fallback_utc=unknown_fallback_utc, return_unknown=True,
        )
    elif "DURATION" in props:
        dur = parse_ics_duration(props["DURATION"][1])
        if dur and dur > timedelta(0):
            end_at = start_at + dur
    if end_at is None or end_at <= start_at:
        end_at = start_at + (timedelta(days=1) if all_day else timedelta(hours=1))

    rec_id: datetime | None = None
    if "RECURRENCE-ID" in props:
        rec_id, _ = parse_ics_datetime(
            props["RECURRENCE-ID"][1], props["RECURRENCE-ID"][0], default_tz, vtz_map,
            keep_utc_tz=True, unknown_fallback_utc=unknown_fallback_utc,
        )

    st_raw = props["STATUS"][1].strip().lower() if "STATUS" in props else "confirmed"
    status = st_raw if st_raw in ("confirmed", "tentative", "cancelled") else "confirmed"
    has_summary = "SUMMARY" in props and bool(unescape_ics_text(props["SUMMARY"][1]).strip())
    summary = unescape_ics_text(props["SUMMARY"][1]).strip() if "SUMMARY" in props else ""
    org_params, org_val = props.get("ORGANIZER", ({}, ""))
    org_email = re.sub(r"^mailto:", "", org_val.strip(), flags=re.I).strip()
    org_name = org_params.get("CN", "") or org_email

    return VEventComponent(
        uid=unescape_ics_text(props["UID"][1]).strip() if "UID" in props else "",
        title=summary or "（无标题）",
        start_at=start_at,
        end_at=end_at,
        all_day=all_day,
        status=status,
        location=unescape_ics_text(props["LOCATION"][1]).strip() if "LOCATION" in props else "",
        description=unescape_ics_text(props["DESCRIPTION"][1]).strip() if "DESCRIPTION" in props else "",
        rrule=props["RRULE"][1].strip() if "RRULE" in props else "",
        exdates=exdates,
        exdate_dates=exdate_dates,
        rdates=rdates,
        rdate_periods=rdate_periods,
        recurrence_id=rec_id,
        preserved_lines=preserved,
        raw_block_lines=list(block_lines),
        raw_wall_time=raw_wall_t,
        has_summary=has_summary,
        tz_unknown=bool(start_unknown or end_unknown),
        sequence=(props["SEQUENCE"][1].strip() if "SEQUENCE" in props else "") or "0",
        organizer_email=org_email,
        organizer_name=org_name,
        attendees=attendees,
        start_tzid=dtstart_params.get("TZID", "").strip().strip('"'),
        start_is_utc=start_is_utc,
        end_tzid=(props["DTEND"][0].get("TZID", "").strip().strip('"') if "DTEND" in props else ""),
        end_is_utc=bool("DTEND" in props and props["DTEND"][1].strip().upper().endswith("Z")),
    )


def parse_ics_resource(
    raw_ics: str,
    tz_name: str = "Asia/Tokyo",
    *,
    unknown_fallback_utc: bool = False,
) -> ParsedCalendarResource:
    """解析完整 VCALENDAR 资源（含多 VTIMEZONE 与多 VEVENT 主事件 + RECURRENCE-ID 例外块）。"""
    lines = unfold_ics_lines(raw_ics)
    default_tz = ZoneInfo(tz_name)
    method = "PUBLISH"
    cal_props: list[str] = []
    vtz_blocks: list[list[str]] = []
    cur_vtz: list[str] | None = None
    vtz_map: dict[str, tzinfo] = {}
    vevent_blocks: list[list[str]] = []
    cur_ev: list[str] | None = None
    ev_sub_depth = 0

    for ln in lines:
        up = ln.strip().upper()
        if cur_ev is not None:
            if up.startswith("BEGIN:"):
                ev_sub_depth += 1
                cur_ev.append(ln)
            elif up == "END:VEVENT" and ev_sub_depth == 0:
                vevent_blocks.append(cur_ev)
                cur_ev = None
            elif up.startswith("END:"):
                ev_sub_depth = max(0, ev_sub_depth - 1)
                cur_ev.append(ln)
            else:
                cur_ev.append(ln)
            continue

        if cur_vtz is not None:
            cur_vtz.append(ln)
            if up == "END:VTIMEZONE":
                vtz_blocks.append(cur_vtz)
                parsed_vtz = parse_vtimezone_block(cur_vtz)
                if parsed_vtz is not None:
                    vtz_map[parsed_vtz[0]] = parsed_vtz[1]
                cur_vtz = None
            continue

        if up == "BEGIN:VTIMEZONE":
            cur_vtz = [ln]
            continue
        if up == "BEGIN:VEVENT":
            cur_ev = []
            ev_sub_depth = 0
            continue
        if up in ("BEGIN:VCALENDAR", "END:VCALENDAR"):
            continue
        k, _, v = split_ics_prop(ln)
        if k == "METHOD":
            method = v.strip().upper() or "PUBLISH"
        cal_props.append(ln)

    if not vevent_blocks:
        raise ValueError("iCalendar 缺少 VEVENT 组件")

    parsed_events = [
        _parse_single_vevent(b, default_tz, vtz_map, unknown_fallback_utc=unknown_fallback_utc)
        for b in vevent_blocks
    ]
    masters = [ev for ev in parsed_events if ev.recurrence_id is None]
    overrides = [ev for ev in parsed_events if ev.recurrence_id is not None]
    has_master = bool(masters)
    # 全部是 RECURRENCE-ID 例外块时（CalDAV 客户端只 PUT 一个例外）：没有主事件，master 只是展示用的回退视图。
    master = masters[0] if masters else parsed_events[0]
    uid = master.uid or (overrides[0].uid if overrides else "")
    return ParsedCalendarResource(
        uid=uid,
        method=method,
        master=master,
        overrides=overrides,
        has_master=has_master,
        calendar_props=cal_props,
        vtimezone_blocks=vtz_blocks,
        vtz_map=vtz_map,
    )


# ============================================================================
# 3. RFC 5545 重复规则展开引擎（O(1) 快进 + WKST/BYSETPOS + DST + 安全熔断）
# ============================================================================
def parse_rrule_dict(rrule_str: str) -> dict[str, str]:
    s = (rrule_str or "").strip()
    if s.upper().startswith("RRULE:"):
        s = s[6:].strip()
    out: dict[str, str] = {}
    for part in s.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip().upper()] = v.strip().upper()
    return out


def rrule_summary_label(rrule_str: str) -> tuple[str, str]:
    """将 RFC 5545 RRULE 压缩为前端友好的 (rule_code, 中文标签)。"""
    spec = parse_rrule_dict(rrule_str)
    freq = spec.get("FREQ", "")
    try:
        interval = max(1, int(spec.get("INTERVAL", "1")))
    except ValueError:
        interval = 1
    if freq == "DAILY":
        return ("daily", "每天") if interval == 1 else ("rrule", f"每 {interval} 天")
    if freq == "WEEKLY":
        if interval == 1:
            return ("weekly", "每周")
        if interval == 2:
            return ("biweekly", "每两周")
        return ("rrule", f"每 {interval} 周")
    if freq == "MONTHLY":
        return ("monthly", "每月") if interval == 1 else ("rrule", f"每 {interval} 个月")
    if freq == "YEARLY":
        return ("yearly", "每年") if interval == 1 else ("rrule", f"每 {interval} 年")
    return ("rrule", "重复")


def _day_matches_bymonthday(d: date, bymonthday: list[int]) -> bool:
    if not bymonthday:
        return True
    last_d = pycal.monthrange(d.year, d.month)[1]
    for md in bymonthday:
        pos = md if md > 0 else (last_d + 1 + md)
        if pos == d.day:
            return True
    return False


def _month_candidates(
    year: int,
    month: int,
    byday: list[tuple[int | None, int]],
    bymonthday: list[int],
    default_day: int,
) -> list[date]:
    last_d = pycal.monthrange(year, month)[1]
    all_days = [date(year, month, d) for d in range(1, last_d + 1)]
    cands = all_days
    if bymonthday:
        resolved_md = set()
        for md in bymonthday:
            pos = md if md > 0 else (last_d + 1 + md)
            if 1 <= pos <= last_d:
                resolved_md.add(pos)
        cands = [d for d in cands if d.day in resolved_md]
    if byday:
        matched: set[date] = set()
        for ord_n, wd in byday:
            wd_days = [d for d in all_days if d.weekday() == wd]
            if ord_n is None:
                matched.update(wd_days)
            elif ord_n > 0 and ord_n <= len(wd_days):
                matched.add(wd_days[ord_n - 1])
            elif ord_n < 0 and abs(ord_n) <= len(wd_days):
                matched.add(wd_days[ord_n])
        cands = [d for d in cands if d in matched] if bymonthday else sorted(matched)
    if not byday and not bymonthday:
        cands = [date(year, month, default_day)] if default_day <= last_d else []
    return sorted(cands)


def _week_year(d: date, wkst: int) -> tuple[int, int]:
    """`(d 所属周的年, 周号)`，按 RFC 5545：第一周是包含该年首个 `wkst` 日的那一周，所以 12 月末可能已属下一年第 1 周。"""
    for y in (d.year + 1, d.year, d.year - 1):
        first = _first_week_start(y, wkst)
        if d >= first:
            return y, (d - first).days // 7 + 1
    return d.year, 1


def _first_week_start(year: int, wkst: int) -> date:
    """`year` 第 1 周的起点。

    RFC 5545：第 1 周是「包含 1 月 1 日所在那一周」里属于本年至少 4 天的那一周。所以 1 月 1 日落在
    周五/六/日（WKST=MO）时，那几天属于上一年最后一周，本年第 1 周从下一个 `wkst` 日开始。
    """
    jan1 = date(year, 1, 1)
    start = jan1 - timedelta(days=(jan1.weekday() - wkst) % 7)
    return start if (7 - (jan1 - start).days) >= 4 else start + timedelta(days=7)


def _weeks_in_year(year: int, wkst: int) -> int:
    """`year` 按 RFC 5545 周编号共有几周（52 或 53）。"""
    return (_first_week_start(year + 1, wkst) - _first_week_start(year, wkst)).days // 7


def _year_candidates(
    year: int,
    bymonth: list[int],
    byweekno: list[int],
    byyearday: list[int],
    byday: list[tuple[int | None, int]],
    bymonthday: list[int],
    start_day: date,
    wkst: int,
) -> list[date]:
    """YEARLY 的候选日，按 RFC 5545 §3.3.10 依次收窄：BYMONTH → BYWEEKNO → BYYEARDAY → BYMONTHDAY → BYDAY。

    BYWEEKNO / BYYEARDAY / BYMONTHDAY 都没给时，才退回 DTSTART 的月日（闰日只在闰年出现）。
    """
    d0 = date(year, 1, 1)
    n_days = 366 if pycal.isleap(year) else 365
    # 按 BYWEEKNO 取周时，选中的周可能跨年（第 53 周延伸到下一年，第 1 周从上一年开始），所以日历范围向外各扩一周。
    pad = 7 if byweekno else 0
    days = [d0 + timedelta(days=i) for i in range(-pad, n_days + pad)]

    if bymonth:
        days = [d for d in days if d.month in bymonth]
    if byweekno:
        wanted = {w if w > 0 else _weeks_in_year(year, wkst) + 1 + w for w in byweekno}
        # 周号按「这一周属于哪一年」计：2027-01-02 属于 2026 年第 53 周，要算进 2026 年的展开里。
        days = [d for d in days if _week_year(d, wkst) in {(year, w) for w in wanted}]
    if byyearday:
        wanted_days = {y if y > 0 else n_days + 1 + y for y in byyearday}
        days = [d for d in days if (d - d0).days + 1 in wanted_days]
    if not bymonthday and not byyearday and not byweekno and not byday:
        if not bymonth:
            days = [d for d in days if (d.month, d.day) == (start_day.month, start_day.day)]
        else:
            days = [d for d in days if d.day == start_day.day]
    if bymonthday:
        days = [d for d in days if _day_matches_bymonthday(d, bymonthday)]
    if byday:
        # RFC 5545 §3.3.10：带 BYWEEKNO 相对周，带 BYMONTH 相对月，否则相对整年。
        days = _match_byday(days, byday, scope="week" if byweekno else ("month" if bymonth else "year"), wkst=wkst)
    return sorted(set(days))


def _match_byday(
    days: list[date],
    byday: list[tuple[int | None, int]],
    *,
    scope: str,
    wkst: int = 0,
) -> list[date]:
    """按 BYDAY 筛选：序号（如 1MO / -1SU）是相对 `scope`（week / month / year）内的第几个该星期几。"""
    matched: set[date] = set()
    groups: dict[Any, list[date]] = {}
    for d in days:
        key = _week_year(d, wkst) if scope == "week" else ((d.year, d.month) if scope == "month" else d.year)
        groups.setdefault(key, []).append(d)
    for ord_n, wd in byday:
        for grp in groups.values():
            hits = [d for d in grp if d.weekday() == wd]
            if ord_n is None:
                matched.update(hits)
            elif ord_n > 0 and ord_n <= len(hits):
                matched.add(hits[ord_n - 1])
            elif ord_n < 0 and abs(ord_n) <= len(hits):
                matched.add(hits[ord_n])
    return [d for d in days if d in matched]


def _select_bysetpos_datetimes(cands: list[datetime], bysetpos: list[int]) -> list[datetime]:
    if not bysetpos or not cands:
        return cands
    picked: list[datetime] = []
    n = len(cands)
    for p in bysetpos:
        idx = (p - 1) if p > 0 else (n + p)
        if 0 <= idx < n and cands[idx] not in picked:
            picked.append(cands[idx])
    return sorted(picked)


def _inst_key(dt: datetime, all_day: bool, tz: tzinfo) -> str:
    if all_day:
        return dt.astimezone(tz).date().isoformat()
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _generate_rrule_starts(
    *,
    freq: str,
    interval: int,
    wkst: int,
    start_dt: datetime,
    timeset: list[time],
    base_dur: timedelta,
    ev_tz: tzinfo,
    win_start: datetime,
    win_end: datetime,
    count_cap: int | None,
    until_dt: datetime | None,
    bymonth: list[int],
    bymonthday: list[int],
    byday: list[tuple[int | None, int]],
    bysetpos: list[int],
    byweekno: tuple[int, ...] = (),
    byyearday: tuple[int, ...] = (),
    count_before: datetime | None = None,
    max_instances: int | None = None,
    all_day: bool = False,
    span_days: int = 0,
    out_tz: tzinfo | None = None,
) -> tuple[list[datetime], int]:
    """按 RFC 5545 生成落入查询窗口的起始时间，并返回 `count_before` 之前的总发生次数。

    `max_instances` 为 None（默认）：窗口内实例超过 MAX_OCCURRENCES 时抛 RecurrenceSafetyError（熔断）。
    给了数值：窗口内产出这么多实例就立刻停止生成，不再往后算——调用方只要「窗口里有没有」时传一个小数，
    10 年的每日重复也只需一步就能确认，不会因为实例多而被熔断误判成「没有」。

    RFC 5545 §203.0.113.1：DTSTART 总是序列的第一个实例，即使它的日期不匹配 BYDAY / BYMONTHDAY
    （周三开始 + BYDAY=MO：首实例是周三，之后才是各个周一）。规则本身生成的与 DTSTART 同一天的实例算作重复，不再发第二次。
    """
    start_day = start_dt.astimezone(ev_tz).date()
    cmp_tz = out_tz or ev_tz
    win_lo_ev = win_start.astimezone(cmp_tz if all_day else ev_tz)
    win_hi_ev = win_end.astimezone(cmp_tz if all_day else ev_tz)
    win_lo_day = (win_lo_ev - base_dur - timedelta(days=2)).date()

    emitted_in_win: list[datetime] = []
    total_count = 0
    prior_count = 0
    steps = 0

    def emit_one(dt: datetime) -> bool:
        """计入一个实例；返回 False 表示序列到此为止（超出 UNTIL / COUNT / 窗口）。"""
        nonlocal total_count, prior_count
        if until_dt is not None and dt > until_dt:
            return False
        total_count += 1
        if count_before is not None and dt < count_before:
            prior_count += 1
        if all_day:
            s_d = dt.astimezone(ev_tz).date()
            dt_s = combine_wall_time(s_d, time.min, cmp_tz)
            dt_end = combine_wall_time(s_d + timedelta(days=max(1, span_days)), time.min, cmp_tz)
            in_win = dt_end > win_lo_ev and dt_s < win_hi_ev
        else:
            dt_s = dt
            dt_end = (dt.astimezone(timezone.utc) + base_dur) if base_dur > timedelta(0) else dt
            in_win = (dt_end > win_lo_ev if base_dur > timedelta(0) else dt >= win_lo_ev) and dt < win_hi_ev
        if in_win:
            emitted_in_win.append(dt)
            if max_instances is not None:
                if len(emitted_in_win) >= max_instances:
                    return False  # 够数了，立即停止生成
            elif len(emitted_in_win) > MAX_OCCURRENCES:
                # 规则本身没问题，只是这个窗口里的场次超过了能完整列出的数量。
                raise RecurrenceSafetyError(f"Window occurrences exceeded {MAX_OCCURRENCES}", code="window_limit")
        if count_cap is not None and total_count >= count_cap:
            return False
        return not (dt_s >= win_hi_ev and (count_before is None or dt >= count_before))

    def emit_period_days(days: list[date]) -> bool:
        period_dts = [combine_wall_time(d, t, ev_tz) for d in days for t in timeset]
        period_dts = _select_bysetpos_datetimes(period_dts, bysetpos)
        for dt in period_dts:
            if dt < start_dt or dt == start_dt:
                continue  # DTSTART 已经作为首实例发出；比它早的不算
            if not emit_one(dt):
                return False
        return True

    if not emit_one(start_dt):
        return emitted_in_win, prior_count

    can_fast_forward = count_cap is None and count_before is None

    if freq == "DAILY":
        cur = start_day
        if can_fast_forward and cur < win_lo_day:
            skip = max(0, ((win_lo_day - cur).days - 1) // interval)
            cur += timedelta(days=skip * interval)
        wds = {wd for _, wd in byday} if byday else None
        while True:
            steps += 1
            if steps > MAX_PERIOD_STEPS:
                raise RecurrenceSafetyError(f"DAILY exceeded {MAX_PERIOD_STEPS} steps")
            if (not bymonth or cur.month in bymonth) and _day_matches_bymonthday(cur, bymonthday):
                if wds is None or cur.weekday() in wds:
                    if not emit_period_days([cur]):
                        break
            if combine_wall_time(cur, timeset[0], ev_tz) >= win_hi_ev and (
                count_before is None or combine_wall_time(cur, timeset[0], ev_tz) >= count_before
            ):
                break
            cur += timedelta(days=interval)

    elif freq == "WEEKLY":
        target_wds = sorted({wd for _, wd in byday}) if byday else [start_day.weekday()]
        offset_from_wkst = (start_day.weekday() - wkst) % 7
        first_week_start = start_day - timedelta(days=offset_from_wkst)
        first_days = [
            first_week_start + timedelta(days=i)
            for i in range(7)
            if (first_week_start + timedelta(days=i)).weekday() in target_wds
            and (not bymonth or (first_week_start + timedelta(days=i)).month in bymonth)
            and _day_matches_bymonthday(first_week_start + timedelta(days=i), bymonthday)
        ]
        keep_going = emit_period_days(first_days)
        week_start = first_week_start + timedelta(days=7 * interval)
        if keep_going and can_fast_forward and week_start < win_lo_day - timedelta(days=7):
            skip = max(0, ((win_lo_day - week_start).days - 7) // (7 * interval))
            week_start += timedelta(days=skip * 7 * interval)
        while keep_going:
            steps += 1
            if steps > MAX_PERIOD_STEPS:
                raise RecurrenceSafetyError(f"WEEKLY exceeded {MAX_PERIOD_STEPS} steps")
            week_days = [
                week_start + timedelta(days=i)
                for i in range(7)
                if (week_start + timedelta(days=i)).weekday() in target_wds
                and (not bymonth or (week_start + timedelta(days=i)).month in bymonth)
                and _day_matches_bymonthday(week_start + timedelta(days=i), bymonthday)
            ]
            if not emit_period_days(week_days):
                break
            if combine_wall_time(week_start, timeset[0], ev_tz) >= win_hi_ev and (
                count_before is None or combine_wall_time(week_start, timeset[0], ev_tz) >= count_before
            ):
                break
            week_start += timedelta(days=7 * interval)

    elif freq == "MONTHLY":
        y, m = start_day.year, start_day.month
        if can_fast_forward:
            m_diff = (win_lo_day.year * 12 + win_lo_day.month - 1) - (y * 12 + m - 1)
            skip = max(0, (m_diff - 1) // interval)
            if skip > 0:
                y, m0 = divmod((y * 12 + m - 1) + skip * interval, 12)
                m = m0 + 1
        while True:
            steps += 1
            if steps > MAX_PERIOD_STEPS:
                raise RecurrenceSafetyError(f"MONTHLY exceeded {MAX_PERIOD_STEPS} steps")
            if not bymonth or m in bymonth:
                cands = _month_candidates(y, m, byday, bymonthday, start_day.day)
                if not emit_period_days(cands):
                    break
            if combine_wall_time(date(y, m, 1), timeset[0], ev_tz) >= win_hi_ev and (
                count_before is None or combine_wall_time(date(y, m, 1), timeset[0], ev_tz) >= count_before
            ):
                break
            y, m0 = divmod((y * 12 + m - 1) + interval, 12)
            m = m0 + 1
            if y > 9998:
                break

    elif freq == "YEARLY":
        y = start_day.year
        if can_fast_forward and y < win_lo_day.year - 1:
            skip = max(0, (win_lo_day.year - 1 - y) // interval)
            y += skip * interval
        while True:
            steps += 1
            if steps > MAX_PERIOD_STEPS:
                raise RecurrenceSafetyError(f"YEARLY exceeded {MAX_PERIOD_STEPS} steps")
            year_cands = _year_candidates(y, bymonth, list(byweekno), list(byyearday), byday, bymonthday, start_day, wkst)
            if not emit_period_days(year_cands):
                break
            if combine_wall_time(date(y, 1, 1), timeset[0], ev_tz) >= win_hi_ev and (
                count_before is None or combine_wall_time(date(y, 1, 1), timeset[0], ev_tz) >= count_before
            ):
                break
            y += interval
            if y > 9998:
                break

    return emitted_in_win, prior_count


def _parse_validated_rrule(
    rrule_str: str,
    s_wall_time: time,
    ev_tz: tzinfo,
) -> dict[str, Any]:
    spec = parse_rrule_dict(rrule_str)
    freq = spec.get("FREQ", "")
    if freq in ("SECONDLY", "MINUTELY", "HOURLY"):
        raise RecurrenceSafetyError(f"Unsupported high-frequency RRULE FREQ={freq}")
    if freq not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
        raise RecurrenceSafetyError(f"Unknown RRULE FREQ={freq!r}")
    interval = int(spec.get("INTERVAL", "1"))
    if interval <= 0:
        raise ValueError(f"Invalid INTERVAL={interval}")
    wkst_raw = spec.get("WKST", "MO")
    if wkst_raw not in _WEEKDAY_MAP:
        raise ValueError(f"Invalid WKST={wkst_raw!r}")
    wkst = _WEEKDAY_MAP[wkst_raw]

    count_cap = int(spec["COUNT"]) if "COUNT" in spec else None
    if count_cap is not None and (count_cap <= 0 or count_cap > MAX_PERIOD_STEPS):
        raise RecurrenceSafetyError(f"RRULE COUNT={count_cap} exceeds safety cap")

    until_dt: datetime | None = None
    if "UNTIL" in spec:
        u_raw = spec["UNTIL"]
        u_parsed, u_is_date = parse_ics_datetime(u_raw, {}, ev_tz, keep_utc_tz=True)
        until_dt = combine_wall_time(u_parsed.date(), time.max, ev_tz) if u_is_date else u_parsed

    unsupported = sorted(k for k in spec if k.startswith("BY") and k not in _SUPPORTED_BY_KEYS)
    if unsupported:
        # 静默忽略会把规则展开成另一套日期；宁可拒绝并让读路径降级回原行。
        raise RecurrenceSafetyError(f"Unsupported RRULE part(s): {', '.join(unsupported)}")

    bymonth = [int(x) for x in spec["BYMONTH"].split(",") if x] if "BYMONTH" in spec else []
    byweekno = [int(x) for x in spec["BYWEEKNO"].split(",") if x] if "BYWEEKNO" in spec else []
    if byweekno and freq != "YEARLY":
        raise RecurrenceSafetyError("BYWEEKNO is only valid with FREQ=YEARLY")
    byyearday = [int(x) for x in spec["BYYEARDAY"].split(",") if x] if "BYYEARDAY" in spec else []
    if byyearday and freq in ("DAILY", "WEEKLY", "MONTHLY"):
        raise RecurrenceSafetyError(f"BYYEARDAY is not valid with FREQ={freq}")
    bymonthday = [int(x) for x in spec["BYMONTHDAY"].split(",") if x] if "BYMONTHDAY" in spec else []
    bysetpos = [int(x) for x in spec["BYSETPOS"].split(",") if x] if "BYSETPOS" in spec else []
    byday: list[tuple[int | None, int]] = []
    if "BYDAY" in spec:
        for tok in spec["BYDAY"].split(","):
            m = _BYDAY_TOKEN_RE.match(tok.strip())
            if not m:
                raise ValueError(f"Invalid BYDAY token: {tok!r}")
            byday.append((int(m.group(1)) if m.group(1) else None, _WEEKDAY_MAP[m.group(2)]))

    byhours = sorted({int(x) for x in spec["BYHOUR"].split(",") if x}) if "BYHOUR" in spec else [s_wall_time.hour]
    bymins = sorted({int(x) for x in spec["BYMINUTE"].split(",") if x}) if "BYMINUTE" in spec else [s_wall_time.minute]
    bysecs = sorted({int(x) for x in spec["BYSECOND"].split(",") if x}) if "BYSECOND" in spec else [s_wall_time.second]
    if len(byhours) * len(bymins) * len(bysecs) > MAX_DAILY_TIMESET:
        raise RecurrenceSafetyError("Daily BYHOUR/BYMINUTE/BYSECOND product exceeds safety cap")
    timeset = [time(h, mi, se) for h in byhours for mi in bymins for se in bysecs]
    return {
        "freq": freq,
        "interval": interval,
        "wkst": wkst,
        "count_cap": count_cap,
        "until_dt": until_dt,
        "bymonth": bymonth,
        "byweekno": tuple(byweekno),
        "byyearday": tuple(byyearday),
        "bymonthday": bymonthday,
        "byday": byday,
        "bysetpos": bysetpos,
        "timeset": timeset,
    }


def _project_all_day_bounds(start_dt: datetime, end_dt: datetime, src_tz: tzinfo, out_tz: ZoneInfo) -> tuple[datetime, datetime]:
    s_d = start_dt.astimezone(src_tz).date()
    e_d = end_dt.astimezone(src_tz).date()
    if e_d <= s_d:
        e_d = s_d + timedelta(days=1)
    return combine_wall_time(s_d, time.min, out_tz), combine_wall_time(e_d, time.min, out_tz)


def expand_resource_window(
    resource: ParsedCalendarResource,
    win_start: datetime,
    win_end: datetime,
    *,
    display_tz: ZoneInfo | None = None,
    stop_after: int | None = None,
) -> list[ExpandedOccurrence]:
    """展开一个已解析的 VCALENDAR 资源在 `[win_start, win_end)` 内的逻辑实例。

    `stop_after=N` 时凑够 N 个命中窗口的真实实例就立刻返回（结果最多 N 个，顺序不变）。
    调用方只需要回答「窗口里有没有」时用它：大窗口下的每日重复不会因为实例数多而被熔断误判成「没有」。
    """
    master = resource.master
    if master.status == "cancelled" and not resource.overrides:
        return []
    ev_tz: tzinfo = master.start_at.tzinfo or display_tz or ZoneInfo("Asia/Tokyo")
    out_tz = display_tz or (ev_tz if isinstance(ev_tz, ZoneInfo) else ZoneInfo("Asia/Tokyo"))
    span_days = max(1, (master.end_at.astimezone(ev_tz).date() - master.start_at.astimezone(ev_tz).date()).days) if master.all_day else 0
    base_dur = (
        timedelta(days=span_days)
        if master.all_day
        else max(timedelta(0), master.end_at.astimezone(timezone.utc) - master.start_at.astimezone(timezone.utc))
    )
    s_wall_time = master.raw_wall_time or master.start_at.astimezone(ev_tz).time()

    raw_starts: list[datetime] = []
    if not master.rrule:
        raw_starts.append(master.start_at)
    else:
        parsed = _parse_validated_rrule(master.rrule, s_wall_time, ev_tz)
        # 规则实例里可能被 EXDATE / RECURRENCE-ID 覆盖块替换掉；按日 EXDATE 可排除同一天内的全部 timeset 场次
        slack = (
            len(master.exdates)
            + len(master.exdate_dates) * max(1, len(parsed["timeset"]))
            + len(master.rdates)
            + len(master.rdate_periods)
            + len(resource.overrides)
        )
        cap = None if stop_after is None else stop_after + slack
        emitted, _ = _generate_rrule_starts(
            freq=parsed["freq"],
            interval=parsed["interval"],
            wkst=parsed["wkst"],
            start_dt=master.start_at,
            timeset=parsed["timeset"],
            base_dur=base_dur,
            ev_tz=ev_tz,
            win_start=win_start,
            win_end=win_end,
            count_cap=parsed["count_cap"],
            until_dt=parsed["until_dt"],
            bymonth=parsed["bymonth"],
            bymonthday=parsed["bymonthday"],
            byday=parsed["byday"],
            bysetpos=parsed["bysetpos"],
            byweekno=parsed["byweekno"],
            byyearday=parsed["byyearday"],
            max_instances=cap,
            all_day=master.all_day,
            span_days=span_days,
            out_tz=out_tz,
        )
        raw_starts.extend(emitted)

    seen_keys = {_inst_key(dt, master.all_day, ev_tz) for dt in raw_starts}
    for rd in master.rdates:
        rk = _inst_key(rd, master.all_day, ev_tz)
        if rk not in seen_keys:
            seen_keys.add(rk)
            raw_starts.append(rd)
    raw_starts.sort()

    ex_keys = {_inst_key(dt, master.all_day, ev_tz) for dt in master.exdates}

    def is_excluded(st: datetime) -> bool:
        """EXDATE 命中：带时刻的按 UTC 瞬间精确比较；EXDATE;VALUE=DATE 按主事件时区下的本地日期比较。"""
        if _inst_key(st, master.all_day, ev_tz) in ex_keys:
            return True
        return bool(master.exdate_dates) and st.astimezone(ev_tz).date() in master.exdate_dates
    ov_by_key: dict[str, VEventComponent] = {}
    for ov in resource.overrides:
        if ov.recurrence_id is not None:
            ov_by_key[_inst_key(ov.recurrence_id, master.all_day, ev_tz)] = ov

    results: list[ExpandedOccurrence] = []
    consumed_ov_keys: set[str] = set()
    is_rec = bool(master.rrule or master.rdates or resource.overrides)

    def _emit_override(k: str, ov: VEventComponent) -> None:
        if ov.status == "cancelled":
            return
        if ov.all_day:
            s_out, e_out = _project_all_day_bounds(ov.start_at, ov.end_at, ov.start_at.tzinfo or ev_tz, out_tz)
        else:
            s_out, e_out = ov.start_at.astimezone(out_tz), ov.end_at.astimezone(out_tz)
        if s_out < win_end and e_out > win_start:
            results.append(
                ExpandedOccurrence(
                    uid=resource.uid,
                    instance_key=k,
                    recurrence_id=ov.recurrence_id or ov.start_at,
                    title=ov.title,
                    start_at=s_out,
                    end_at=e_out,
                    all_day=ov.all_day,
                    location=ov.location,
                    description=ov.description,
                    status=ov.status,
                    is_override=True,
                    is_recurring=True,
                )
            )

    for st in raw_starts:
        if is_excluded(st):
            continue
        k = _inst_key(st, master.all_day, ev_tz)
        if k in ov_by_key:
            consumed_ov_keys.add(k)
            _emit_override(k, ov_by_key[k])
            continue
        if master.status == "cancelled":
            continue
        if master.all_day:
            s_d = st.astimezone(ev_tz).date()
            s_out = combine_wall_time(s_d, time.min, out_tz)
            e_out = combine_wall_time(s_d + timedelta(days=span_days), time.min, out_tz)
        else:
            s_out = st.astimezone(out_tz)
            e_out = (st.astimezone(timezone.utc) + base_dur).astimezone(out_tz)
        if s_out < win_end and e_out > win_start:
            results.append(
                ExpandedOccurrence(
                    uid=resource.uid,
                    instance_key=k,
                    recurrence_id=st,
                    title=master.title,
                    start_at=s_out,
                    end_at=e_out,
                    all_day=master.all_day,
                    location=master.location,
                    description=master.description,
                    status=master.status,
                    is_override=False,
                    is_recurring=is_rec,
                )
            )

    for k, ov in ov_by_key.items():
        if k not in consumed_ov_keys:
            _emit_override(k, ov)

    # RDATE;VALUE=PERIOD 自带时长，不被主事件时长截断，但仍服从 EXDATE。
    for st, en in master.rdate_periods:
        if is_excluded(st):
            continue
        s_out, e_out = st.astimezone(out_tz), en.astimezone(out_tz)
        if master.status != "cancelled" and s_out < win_end and e_out > win_start:
            results.append(
                ExpandedOccurrence(
                    uid=resource.uid,
                    instance_key=_inst_key(st, master.all_day, ev_tz),
                    recurrence_id=st,
                    title=master.title,
                    start_at=s_out,
                    end_at=e_out,
                    all_day=master.all_day,
                    location=master.location,
                    description=master.description,
                    status=master.status,
                    is_override=False,
                    is_recurring=True,
                )
            )

    results.sort(key=lambda o: (o.start_at, o.end_at, o.instance_key))
    return results[:stop_after] if stop_after is not None else results


# ============================================================================
# 4. 无损补丁与序列化（CalDAV 双向保真 + scope="one"|"following"|"all"）
# ============================================================================
def _resolve_tzid(tzid: str, default_tz: tzinfo, vtz_map: Mapping[str, tzinfo] | None = None) -> tzinfo:
    """把 TZID 解析成时区对象；认不出（未知 Windows 名、缺失的 VTIMEZONE）时退回 `default_tz`，不猜。"""
    tz, _unknown = resolve_tz(tzid, default_tz, dict(vtz_map or {}))
    return tz


def _format_dt_prop(
    prop_name: str,
    dt: datetime,
    *,
    tzid: str = "",
    utc: bool = False,
    all_day: bool = False,
    default_tz: tzinfo | None = None,
    vtimezones: Mapping[str, tzinfo] | None = None,
) -> str:
    """把一个时刻写成一行 iCalendar 日期属性，形式跟随目标属性原有的写法。

    - `tzid` 非空：输出 `TZID=<tzid>` 加该时区的壁钟。`dt` 带什么时区都无所谓（数据库会话时区常是 Asia/Tokyo），
      先换算到 `tzid` 再取壁钟，所以 America/New_York 的 09:00 不会被改写成东京的 22:00。
    - `utc`：输出 UTC 的 `Z` 形式。
    - `all_day`：输出 `VALUE=DATE`，日期按 `tzid`（或 `default_tz`）的本地日历取。
    """
    target_tz = _resolve_tzid(tzid, default_tz or ZoneInfo("Asia/Tokyo"), vtimezones) if tzid else (default_tz or dt.tzinfo or timezone.utc)
    if all_day:
        return f"{prop_name};VALUE=DATE:{dt.astimezone(target_tz):%Y%m%d}"
    if utc or not tzid:
        return f"{prop_name}:{dt.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}"
    return f"{prop_name};TZID={tzid}:{dt.astimezone(target_tz):%Y%m%dT%H%M%S}"


def _walk_component(lines: Sequence[str], on_top: Any) -> list[str]:
    """按深度遍历一个 VEVENT 的属性行：顶层属性行交给 `on_top(行)`，子组件（VALARM 等）原样保留。

    这是原先三处各自维护 BEGIN/END 深度计数的遍历骨架合并后的唯一实现；`on_top` 返回字符串表示替换该行，
    返回 None 表示保留原行，返回空串表示删除该行。
    """
    out: list[str] = []
    depth = 0
    for ln in lines:
        up = ln.strip().upper()
        if up.startswith("BEGIN:"):
            depth += 1
            out.append(ln)
            continue
        if up.startswith("END:"):
            depth = max(0, depth - 1)
            out.append(ln)
            continue
        if depth > 0:
            out.append(ln)
            continue
        res = on_top(ln)
        if res is None:
            out.append(ln)
        elif res:
            out.append(res)
    return out


def _extract_subcomponents(lines: Sequence[str], comp_name: str = "VALARM") -> list[str]:
    """取出所有名为 `comp_name` 的直接子组件（含 BEGIN/END 行）。"""
    target_begin, target_end = f"BEGIN:{comp_name.upper()}", f"END:{comp_name.upper()}"
    out: list[str] = []
    inside = False
    for ln in lines:
        up = ln.strip().upper()
        if up == target_begin:
            inside = True
            out.append(ln)
        elif inside:
            out.append(ln)
            if up == target_end:
                inside = False
    return out


def _replace_top_level_prop(lines: Sequence[str], prop_name: str, new_line: str | None) -> list[str]:
    """替换（或用 None 删除）顶层的某个属性；没有该属性且 `new_line` 非空时追加到末尾。"""
    replaced = False

    def on_top(ln: str) -> str | None:
        nonlocal replaced
        if split_ics_prop(ln)[0] != prop_name.upper():
            return None
        if new_line is not None and not replaced:
            replaced = True
            return new_line
        return ""

    out = _walk_component(lines, on_top)
    if new_line is not None and not replaced:
        out.append(new_line)
    return out


def _filter_prop_date_lines(
    lines: Sequence[str],
    prop_name: str,
    keep_fn: Any,
    default_tz: tzinfo,
    vtz_map: Mapping[str, tzinfo],
) -> list[str]:
    """按实例条件过滤顶层 EXDATE / RDATE 行（尊重单行多值，VALARM 等子组件原样保留）。"""

    def on_top(ln: str) -> str | None:
        name, params, val = split_ics_prop(ln)
        if name != prop_name.upper():
            return None
        is_period = params.get("VALUE", "").upper() == "PERIOD"
        kept = [item.strip() for item in val.split(",") if item.strip()]
        survivors: list[str] = []
        for raw_item in kept:
            head_raw = raw_item.split("/", 1)[0].strip() if is_period else raw_item
            try:
                dt, _ = parse_ics_datetime(head_raw, params, default_tz, dict(vtz_map), keep_utc_tz=True)
            except ValueError:
                survivors.append(raw_item)  # 看不懂的值原样留着，不替用户删东西
                continue
            if keep_fn(dt):
                survivors.append(raw_item)
        if not survivors:
            return ""
        left = ln.split(":", 1)[0]
        return f"{left}:{','.join(survivors)}"

    return _walk_component(lines, on_top)


def _format_dt_value(dt: datetime, *, is_date: bool, tzid: str, utc: bool, default_tz: tzinfo, vtimezones: Mapping[str, tzinfo]) -> str:
    """只写属性的值部分（不含 `NAME;PARAM=` 前缀），形式由 `is_date` / `tzid` / `utc` 三选一决定。"""
    if is_date:
        return dt.astimezone(_resolve_tzid(tzid, default_tz, vtimezones) if tzid else default_tz).strftime("%Y%m%d")
    if utc:
        return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return dt.astimezone(_resolve_tzid(tzid, default_tz, vtimezones)).strftime("%Y%m%dT%H%M%S")


def _parse_dt_value(raw: str, params: Mapping[str, str], default_tz: tzinfo, vtz_map: Mapping[str, tzinfo]) -> tuple[datetime, bool] | None:
    """解析一个日期属性的值，返回 (时刻, 是否纯日期)；看不懂返回 None。"""
    try:
        dt, is_date = parse_ics_datetime(raw.strip(), dict(params), default_tz, dict(vtz_map), keep_utc_tz=True)
    except (ValueError, OverflowError):
        return None
    return dt, is_date


def _shift_date_lines(
    lines: Sequence[str],
    prop_name: str,
    delta: timedelta,
    *,
    default_tz: tzinfo,
    vtz_map: Mapping[str, tzinfo],
    day_delta: int | None = None,
) -> list[str]:
    """把顶层某个日期属性（EXDATE / RDATE / RECURRENCE-ID）的每个值都加上 `delta`，保留各值原有的写法。"""
    eff_days = delta.days if day_delta is None else day_delta
    if delta == timedelta(0) and eff_days == 0:
        return list(lines)

    def on_top(ln: str) -> str | None:
        name, params, val = split_ics_prop(ln)
        if name != prop_name.upper():
            return None
        if params.get("VALUE", "").upper() == "PERIOD":
            # RDATE;VALUE=PERIOD：开始和结束（或时长）各自平移，保留原有 Z / TZID 与独立时长。
            p_tzid = params.get("TZID", "")
            shifted: list[str] = []
            for item in val.split(","):
                raw_item = item.strip()
                pieces = raw_item.split("/")
                if len(pieces) == 2:
                    p0 = _parse_dt_value(pieces[0], params, default_tz, vtz_map)
                    if p0 is not None:
                        st = p0[0] + delta
                        head = _format_dt_value(
                            st,
                            is_date=False,
                            tzid=p_tzid,
                            utc=pieces[0].upper().endswith("Z"),
                            default_tz=default_tz,
                            vtimezones=vtz_map,
                        )
                        if pieces[1].upper().startswith("P"):
                            shifted.append(f"{head}/{pieces[1]}")
                            continue
                        p1 = _parse_dt_value(pieces[1], params, default_tz, vtz_map)
                        if p1 is not None:
                            en = p1[0] + delta
                            tail = _format_dt_value(
                                en,
                                is_date=False,
                                tzid=p_tzid,
                                utc=pieces[1].upper().endswith("Z"),
                                default_tz=default_tz,
                                vtimezones=vtz_map,
                            )
                            shifted.append(f"{head}/{tail}")
                            continue
                shifted.append(raw_item)
            return f"{ln.split(':', 1)[0]}:{','.join(x for x in shifted if x)}" if any(shifted) else ""

        new_vals: list[str] = []
        for item in val.split(","):
            raw_item = item.strip()
            if not raw_item:
                continue
            parsed = _parse_dt_value(raw_item, params, default_tz, vtz_map)
            if parsed is None:
                new_vals.append(raw_item)  # 看不懂的值原样留着
                continue
            dt, is_date = parsed
            moved = dt + delta
            if is_date:
                # 纯日期按日历天差平移：只提前钟点时 eff_days=0，不会被负秒数借位挪到前一天。
                moved = combine_wall_time(dt.astimezone(default_tz).date() + timedelta(days=eff_days), time.min, default_tz)
            new_vals.append(_format_dt_value(moved, is_date=is_date, tzid=params.get("TZID", ""), utc=raw_item.upper().endswith("Z"), default_tz=default_tz, vtimezones=vtz_map))
        if not new_vals:
            return ""
        return f"{ln.split(':', 1)[0]}:{','.join(new_vals)}"

    return _walk_component(lines, on_top)
def _calendar_header(resource: ParsedCalendarResource | None) -> list[str]:
    """VCALENDAR 头部加资源原有的日历级属性和全部 VTIMEZONE 块。"""
    out = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Hakoniwa//Panoramic Calendar//CN", "CALSCALE:GREGORIAN"]
    if resource is not None:
        out += [cp for cp in resource.calendar_props if split_ics_prop(cp)[0] not in ("VERSION", "PRODID", "CALSCALE")]
        for blk in resource.vtimezone_blocks:
            out.extend(blk)
    return out


def _uses_tokyo(tzid: str) -> bool:
    return tzid == "Asia/Tokyo"


def render_basic_event_ics(
    *,
    uid: str,
    title: str,
    start_at: datetime,
    end_at: datetime | None,
    all_day: bool,
    location: str = "",
    description: str = "",
    status: str = "confirmed",
    html_link: str = "",
    tz_name: str = "Asia/Tokyo",
    created_at: datetime | None = None,
    updated_at: datetime | None = None,
    extra_lines: list[str] | None = None,
    vtimezone_blocks: list[list[str]] | None = None,
) -> str:
    """从字段构造标准 RFC 5545 .ics 文本（无原始 raw_ics 时的基础序列化）。"""
    stamp = (updated_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    created = (created_at or stamp).astimezone(timezone.utc)
    z = ZoneInfo(tz_name)
    eff_end = end_at if (end_at is not None and end_at > start_at) else (
        start_at + (timedelta(days=1) if all_day else timedelta(hours=1))
    )
    tzid = "" if all_day else (getattr(start_at.tzinfo, "key", None) or tz_name)
    out = _calendar_header(None)
    if vtimezone_blocks:
        for blk in vtimezone_blocks:
            out.extend(blk)
    elif _uses_tokyo(tzid):
        out.extend(TOKYO_VTIMEZONE_LINES)
    out += [
        "BEGIN:VEVENT",
        f"UID:{escape_ics_text(uid)}",
        f"DTSTAMP:{stamp:%Y%m%dT%H%M%SZ}",
        f"CREATED:{created:%Y%m%dT%H%M%SZ}",
        f"LAST-MODIFIED:{stamp:%Y%m%dT%H%M%SZ}",
        _format_dt_prop("DTSTART", start_at, tzid=tzid, all_day=all_day, default_tz=z),
        _format_dt_prop("DTEND", eff_end, tzid=tzid, all_day=all_day, default_tz=z),
        f"SUMMARY:{escape_ics_text(title or '（无标题）')}",
    ]
    if location:
        out.append(f"LOCATION:{escape_ics_text(location)}")
    if description:
        out.append(f"DESCRIPTION:{escape_ics_text(description)}")
    if html_link:
        out.append(f"URL:{html_link}")
    st_up = (status or "confirmed").upper()
    if st_up in ("CONFIRMED", "TENTATIVE", "CANCELLED"):
        out.append(f"STATUS:{st_up}")
    if extra_lines:
        out.extend(extra_lines)
    out += ["END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(out) + "\r\n"


def _rewrite_rrule_for_shift(rrule_str: str, *, old_weekday: int, new_weekday: int, old_day: int, new_day: int) -> str:
    """整串换了星期 / 月日时，同步改写 RRULE 里唯一的那个 BYDAY / BYMONTHDAY。

    只处理「单值且恰好等于旧主事件」的情况：BYDAY=TU 而主事件原本就是周二，现在整串挪到周三，规则应变成 BYDAY=WE。
    多值（BYDAY=MO,WE,FR）或带序号（2TU）的规则描述的是一套模式，不随单次平移改写。
    """
    spec = parse_rrule_dict(rrule_str)
    set_kv: dict[str, str] = {}
    if new_weekday != old_weekday:
        days = [x.strip().upper() for x in spec.get("BYDAY", "").split(",") if x.strip()]
        if len(days) == 1:
            m = _BYDAY_TOKEN_RE.match(days[0])
            if m and m.group(1) is None and _WEEKDAY_MAP.get(m.group(2)) == old_weekday:
                set_kv["BYDAY"] = next(k for k, v in _WEEKDAY_MAP.items() if v == new_weekday)
    if new_day != old_day:
        days_n = [x.strip() for x in spec.get("BYMONTHDAY", "").split(",") if x.strip()]
        if len(days_n) == 1 and days_n[0].lstrip("+-").isdigit() and int(days_n[0]) == old_day:
            set_kv["BYMONTHDAY"] = str(new_day)
    return _rewrite_rrule_parts(rrule_str, drop_keys=set(), set_kv=set_kv or None) if set_kv else rrule_str


def _shift_wall_delta(old_start: datetime, new_start: datetime, *, all_day: bool, ev_tz: tzinfo) -> tuple[timedelta, int]:
    """整串平移量：在主事件自己的时区里按壁钟算，同时单独返回纯日历天差供 VALUE=DATE 属性使用。"""
    o, n = old_start.astimezone(ev_tz), new_start.astimezone(ev_tz)
    day_delta = (n.date() - o.date()).days
    if all_day:
        return timedelta(days=day_delta), day_delta
    return (
        timedelta(days=day_delta, seconds=(n.hour * 3600 + n.minute * 60 + n.second) - (o.hour * 3600 + o.minute * 60 + o.second)),
        day_delta,
    )


def _render_resource(
    resource: ParsedCalendarResource,
    *,
    tz_name: str = "Asia/Tokyo",
    uid: str | None = None,
    title: str | None = None,
    location: str | None = None,
    description: str | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    all_day: bool | None = None,
    status: str | None = None,
    html_link: str | None = None,
    master_preserved: list[str] | None = None,
    overrides_blocks: list[list[str]] | None = None,
    master_start_tzid: str | None = None,
    master_start_utc: bool | None = None,
    now_utc: datetime | None = None,
) -> str:
    stamp = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    m = resource.master
    eff_uid = uid if uid is not None else (resource.uid or m.uid)
    eff_title = m.title if title is None else (title or "（无标题）")
    eff_loc = m.location if location is None else location
    eff_desc = m.description if description is None else description
    eff_all_day = m.all_day if all_day is None else bool(all_day)
    eff_start = m.start_at if start_at is None else start_at
    eff_end = m.end_at if end_at is None else end_at
    if eff_end is None or eff_end <= eff_start:
        eff_end = eff_start + (timedelta(days=1) if eff_all_day else timedelta(hours=1))
    eff_status = (m.status if status is None else status).upper()
    preserved = list(m.preserved_lines if master_preserved is None else master_preserved)
    if html_link:
        preserved = _replace_top_level_prop(preserved, "URL", f"URL:{html_link}")

    tzid = m.start_tzid if master_start_tzid is None else master_start_tzid
    use_utc = bool(m.start_is_utc if master_start_utc is None else master_start_utc)
    dtstart_ln = _format_dt_prop("DTSTART", eff_start, tzid=tzid, utc=use_utc, all_day=eff_all_day, default_tz=ZoneInfo(tz_name), vtimezones=resource.vtz_map)
    dtend_ln = _format_dt_prop("DTEND", eff_end, tzid=(m.end_tzid or tzid), utc=use_utc, all_day=eff_all_day, default_tz=ZoneInfo(tz_name), vtimezones=resource.vtz_map)

    out = _calendar_header(resource)
    if not resource.vtimezone_blocks and _uses_tokyo(tzid):
        out.extend(TOKYO_VTIMEZONE_LINES)
    out += [
        "BEGIN:VEVENT",
        f"UID:{escape_ics_text(eff_uid)}",
        f"DTSTAMP:{stamp:%Y%m%dT%H%M%SZ}",
        f"LAST-MODIFIED:{stamp:%Y%m%dT%H%M%SZ}",
        dtstart_ln,
        dtend_ln,
        f"SUMMARY:{escape_ics_text(eff_title)}",
    ]
    if eff_loc:
        out.append(f"LOCATION:{escape_ics_text(eff_loc)}")
    if eff_desc:
        out.append(f"DESCRIPTION:{escape_ics_text(eff_desc)}")
    if eff_status in ("CONFIRMED", "TENTATIVE", "CANCELLED"):
        out.append(f"STATUS:{eff_status}")
    out.extend(preserved)
    out.append("END:VEVENT")

    ov_list = [ov.raw_block_lines for ov in resource.overrides] if overrides_blocks is None else overrides_blocks
    for blk in ov_list:
        out.append("BEGIN:VEVENT")
        out.extend(blk)
        out.append("END:VEVENT")
    out.append("END:VCALENDAR")
    return "\r\n".join(out) + "\r\n"


def _resolve_recurrence_id(resource: ParsedCalendarResource, target_dt: datetime, *, strict: bool = False) -> datetime:
    """把调用方给的「要改哪一次」对回某个实例的原始 RECURRENCE-ID。

    调用方可能回传展开结果里改期后的开始时间（`occurrence_start`），它不等于原实例的 RECURRENCE-ID。
    若该时刻未直接命中已有 RECURRENCE-ID，且它本身就是一条未覆写的自然场次（某次例外恰好改到了这一时刻），
    则保持原身份绝不劫持那一场；否则若命中了唯一对应的改期后开始时间，再映射回其原 RECURRENCE-ID。
    strict=True 时若三条均未命中则抛 ValueError，绝不给不存在的场次造例外或截断。
    """
    m = resource.master
    ev_tz: tzinfo = m.start_at.tzinfo or ZoneInfo("Asia/Tokyo")
    target_key = _inst_key(target_dt, m.all_day, ev_tz)
    if any(ov.recurrence_id is not None and _inst_key(ov.recurrence_id, m.all_day, ev_tz) == target_key for ov in resource.overrides):
        return target_dt
    disp_tz = ev_tz if isinstance(ev_tz, ZoneInfo) else ZoneInfo("Asia/Tokyo")
    probe = expand_resource_window(
        resource,
        target_dt - timedelta(days=1),
        target_dt + timedelta(days=2),
        display_tz=disp_tz,
        stop_after=64,
    )
    if any(not occ.is_override and occ.instance_key == target_key for occ in probe):
        return target_dt
    for ov in resource.overrides:
        if ov.recurrence_id is not None and _inst_key(ov.start_at, m.all_day, ev_tz) == target_key:
            return ov.recurrence_id
    if strict:
        raise ValueError("recurrence_id 不在这条重复日程里")
    return target_dt


def resolve_occurrence_identity(raw_ics: str, target_dt: datetime, *, tz_name: str = "Asia/Tokyo") -> datetime:
    """严格版场次身份校验：target_dt 必须命中已有例外、自然场次或唯一改期映射，否则抛 ValueError。"""
    resource = parse_ics_resource(raw_ics, tz_name=tz_name)
    return _resolve_recurrence_id(resource, target_dt, strict=True)


def _shift_series(
    resource: ParsedCalendarResource,
    *,
    delta: timedelta,
    day_delta: int | None = None,
    new_rrule: str | None,
    default_tz: tzinfo,
    vtz_map: Mapping[str, tzinfo],
) -> tuple[list[str], list[list[str]]]:
    """整串平移 `delta`：主事件的 EXDATE / RDATE 和所有例外块的 RECURRENCE-ID 一起重设基准。

    `delta` 为 0 时原样返回，绝不改动任何日期——CalDAV GET 回填 `start_at` 与原 DTSTART 是同一瞬间时走的就是这条路。
    例外块自己的 DTSTART / DTEND 是用户改过的值，不平移。
    """
    preserved = list(resource.master.preserved_lines)
    overrides = [list(ov.raw_block_lines) for ov in resource.overrides]
    eff_days = delta.days if day_delta is None else day_delta
    if delta == timedelta(0) and eff_days == 0:
        if new_rrule is not None:
            preserved = _replace_top_level_prop(preserved, "RRULE", new_rrule)
        return preserved, overrides
    for prop in ("EXDATE", "RDATE"):
        preserved = _shift_date_lines(preserved, prop, delta, default_tz=default_tz, vtz_map=vtz_map, day_delta=eff_days)
    if new_rrule is not None:
        preserved = _replace_top_level_prop(preserved, "RRULE", new_rrule)
    overrides = [_shift_date_lines(blk, "RECURRENCE-ID", delta, default_tz=default_tz, vtz_map=vtz_map, day_delta=eff_days) for blk in overrides]
    return preserved, overrides


def patch_ics_master(
    raw_ics: str,
    *,
    title: str = None,
    location: str = None,
    description: str = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    all_day: bool | None = None,
    status: str | None = None,
    uid: str | None = None,
    html_link: str | None = None,
    tz_name: str = "Asia/Tokyo",
    now_utc: datetime | None = None,
    **_ignored: Any,
) -> str:
    """无损修补主 VEVENT，保留 RRULE / EXDATE / RDATE / VALARM / VTIMEZONE / 未知属性及全部 RECURRENCE-ID 派生块。

    主事件时间相对原 DTSTART 有非零平移时（scope="all" 改期），EXDATE / RDATE / 各例外块的 RECURRENCE-ID
    按同一平移量重设基准，RRULE 里唯一的 BYDAY / BYMONTHDAY 也随之改写；平移量为 0 时这些都不动。
    时区写法跟随原资源（原属性是 America/New_York 就还是 America/New_York），不随传入 `start_at` 的 tzinfo 改变。
    """
    res = parse_ics_resource(raw_ics, tz_name=tz_name)
    m = res.master
    default_tz = ZoneInfo(tz_name)
    eff_start = m.start_at if start_at is None else start_at
    eff_all_day = m.all_day if all_day is None else bool(all_day)
    ev_tz: tzinfo = m.start_at.tzinfo or default_tz
    delta, day_delta = _shift_wall_delta(m.start_at, eff_start, all_day=eff_all_day, ev_tz=ev_tz)

    new_rrule: str | None = None
    if (delta != timedelta(0) or day_delta != 0) and m.rrule:
        spec = parse_rrule_dict(m.rrule)
        freq = spec.get("FREQ", "")
        old_local, new_local = m.start_at.astimezone(ev_tz), eff_start.astimezone(ev_tz)
        if freq in ("WEEKLY", "MONTHLY", "YEARLY"):
            new_rrule = "RRULE:" + _rewrite_rrule_for_shift(
                m.rrule,
                old_weekday=old_local.weekday(), new_weekday=new_local.weekday(),
                old_day=old_local.day, new_day=new_local.day,
            )

    master_preserved, overrides_blocks = _shift_series(
        res, delta=delta, day_delta=day_delta, new_rrule=new_rrule, default_tz=default_tz, vtz_map=res.vtz_map,
    )
    return _render_resource(
        res,
        tz_name=tz_name,
        uid=uid,
        title=title,
        location=location,
        description=description,
        start_at=start_at,
        end_at=end_at,
        all_day=all_day,
        status=status,
        html_link=html_link,
        master_preserved=master_preserved,
        overrides_blocks=overrides_blocks,
        now_utc=now_utc,
    )


def upsert_ics_override(
    raw_ics: str,
    recurrence_id: datetime,
    *,
    title: str,
    start_at: datetime,
    end_at: datetime,
    all_day: bool,
    location: str = "",
    description: str = "",
    status: str = "confirmed",
    tz_name: str = "Asia/Tokyo",
    now_utc: datetime | None = None,
) -> str:
    """单次改期/改内容（scope='one'）：新增或更新 RECURRENCE-ID 例外块，保留主事件规则与其他例外。"""
    res = parse_ics_resource(raw_ics, tz_name=tz_name)
    m = res.master
    default_tz = ZoneInfo(tz_name)
    ev_tz: tzinfo = m.start_at.tzinfo or default_tz
    recurrence_id = _resolve_recurrence_id(res, recurrence_id)
    target_key = _inst_key(recurrence_id, m.all_day, ev_tz)
    stamp = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)

    # 移除与本次改期冲突的同实例 EXDATE
    new_preserved = _filter_prop_date_lines(
        m.preserved_lines,
        "EXDATE",
        lambda dt: _inst_key(dt, m.all_day, ev_tz) != target_key,
        default_tz,
        res.vtz_map,
    )

    eff_end = end_at if (end_at is not None and end_at > start_at) else (
        start_at + (timedelta(days=1) if all_day else timedelta(hours=1))
    )
    tzid = "" if all_day else (m.start_tzid or getattr(start_at.tzinfo, "key", None) or tz_name)
    dtstart_ln = _format_dt_prop("DTSTART", start_at, tzid=tzid, all_day=all_day, default_tz=default_tz, vtimezones=res.vtz_map)
    dtend_ln = _format_dt_prop("DTEND", eff_end, tzid=(m.end_tzid or tzid), all_day=all_day, default_tz=default_tz, vtimezones=res.vtz_map)
    rec_ln = _format_dt_prop(
        "RECURRENCE-ID", recurrence_id, tzid=m.start_tzid, utc=m.start_is_utc, all_day=m.all_day, default_tz=default_tz, vtimezones=res.vtz_map,
    )

    kept_overrides: list[list[str]] = []
    extra_ov_lines: list[str] = []
    for ov in res.overrides:
        if ov.recurrence_id is not None and _inst_key(ov.recurrence_id, m.all_day, ev_tz) == target_key:
            # 同一个实例再次修改：沿用旧例外块里除 RECURRENCE-ID 以外的扩展属性
            extra_ov_lines = _replace_top_level_prop(ov.preserved_lines, "RECURRENCE-ID", None)
        else:
            kept_overrides.append(ov.raw_block_lines)
    if not extra_ov_lines:
        # 新建的例外块在日历客户端眼里是「这一场的完整替代品」，所以要带上主事件的提醒（VALARM）。
        extra_ov_lines = _extract_subcomponents(m.preserved_lines, "VALARM")

    ov_block = [
        f"UID:{escape_ics_text(res.uid or m.uid)}",
        f"DTSTAMP:{stamp:%Y%m%dT%H%M%SZ}",
        f"LAST-MODIFIED:{stamp:%Y%m%dT%H%M%SZ}",
        rec_ln,
        dtstart_ln,
        dtend_ln,
        f"SUMMARY:{escape_ics_text(title or '（无标题）')}",
    ]
    if location:
        ov_block.append(f"LOCATION:{escape_ics_text(location)}")
    if description:
        ov_block.append(f"DESCRIPTION:{escape_ics_text(description)}")
    st_up = (status or "confirmed").upper()
    if st_up in ("CONFIRMED", "TENTATIVE", "CANCELLED"):
        ov_block.append(f"STATUS:{st_up}")
    ov_block.extend(extra_ov_lines)
    kept_overrides.append(ov_block)

    return _render_resource(
        res,
        tz_name=tz_name,
        master_preserved=new_preserved,
        overrides_blocks=kept_overrides,
        now_utc=stamp,
    )


def add_ics_exdate(
    raw_ics: str,
    recurrence_id: datetime,
    *,
    tz_name: str = "Asia/Tokyo",
    now_utc: datetime | None = None,
) -> str:
    """单次删除（scope='one'）：向主事件追加 EXDATE，并移除同实例的 RECURRENCE-ID 覆盖块与 RDATE。"""
    res = parse_ics_resource(raw_ics, tz_name=tz_name)
    m = res.master
    default_tz = ZoneInfo(tz_name)
    ev_tz: tzinfo = m.start_at.tzinfo or default_tz
    recurrence_id = _resolve_recurrence_id(res, recurrence_id)
    target_key = _inst_key(recurrence_id, m.all_day, ev_tz)

    new_preserved = _filter_prop_date_lines(
        m.preserved_lines,
        "RDATE",
        lambda dt: _inst_key(dt, m.all_day, ev_tz) != target_key,
        default_tz,
        res.vtz_map,
    )
    existing_ex = {_inst_key(dt, m.all_day, ev_tz) for dt in m.exdates}
    if target_key not in existing_ex:
        new_preserved.append(_format_dt_prop(
            "EXDATE", recurrence_id, tzid=m.start_tzid, utc=m.start_is_utc, all_day=m.all_day, default_tz=default_tz, vtimezones=res.vtz_map,
        ))

    kept_overrides = [
        ov.raw_block_lines
        for ov in res.overrides
        if ov.recurrence_id is None or _inst_key(ov.recurrence_id, m.all_day, ev_tz) != target_key
    ]
    return _render_resource(
        res,
        tz_name=tz_name,
        master_preserved=new_preserved,
        overrides_blocks=kept_overrides,
        now_utc=now_utc,
    )


def _rrule_slots_before(resource: ParsedCalendarResource, split: datetime, parsed: dict[str, Any], m: VEventComponent, ev_tz: tzinfo, base_dur: timedelta) -> int:
    """原规则在 `split` 之前一共生成了多少个实例（RFC 5545 的 COUNT 数的就是这个，被 EXDATE 排除的也算）。"""
    _, prior = _generate_rrule_starts(
        freq=parsed["freq"], interval=parsed["interval"], wkst=parsed["wkst"], start_dt=m.start_at,
        timeset=parsed["timeset"], base_dur=base_dur, ev_tz=ev_tz,
        win_start=split, win_end=split + timedelta(seconds=1),
        count_cap=parsed["count_cap"], until_dt=parsed["until_dt"],
        bymonth=parsed["bymonth"], bymonthday=parsed["bymonthday"], byday=parsed["byday"], bysetpos=parsed["bysetpos"],
        byweekno=parsed["byweekno"], byyearday=parsed["byyearday"],
        count_before=split,
    )
    return prior


def truncate_ics_following(
    raw_ics: str,
    split_recurrence_id: datetime,
    *,
    new_event: dict[str, Any] | None = None,
    tz_name: str = "Asia/Tokyo",
    now_utc: datetime | None = None,
) -> tuple[str | None, str | None]:
    """处理 scope='following' 截断或拆分：返回 (截断后的原串 .ics 或 None, 新建后续串 .ics 或 None)。

    拆分前后用户看到的实例集合不变：
    - 旧串保留分裂点之前的 EXDATE / RDATE / 例外块，规则用 UNTIL 截到分裂点前一场；
    - 新串带走分裂点及之后的 EXDATE / RDATE 和分裂点之后的例外块（例外块的 UID 改成新串的），
      分裂点正上方的旧例外块被这次改写取代；新串时间有平移时，这些日期跟着平移；
    - `COUNT` 按规则槽位守恒：新串 COUNT = 原 COUNT - 旧串已经用掉的槽位数（RFC 5545 的 COUNT 把之后被 EXDATE 排除的也算在内）。
    从第一场就分裂时旧串不存在（返回 None），新串沿用原 UID，行上的 uid / CalDAV href 因此保持一致。
    """
    res = parse_ics_resource(raw_ics, tz_name=tz_name)
    m = res.master
    default_tz = ZoneInfo(tz_name)
    ev_tz: tzinfo = m.start_at.tzinfo or default_tz
    split_recurrence_id = _resolve_recurrence_id(res, split_recurrence_id)
    stamp = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)

    is_from_first = (
        split_recurrence_id.astimezone(ev_tz).date() <= m.start_at.astimezone(ev_tz).date()
        if m.all_day else split_recurrence_id <= m.start_at
    )

    truncated_old: str | None = None
    if not is_from_first:
        # 分裂点之前的 EXDATE / RDATE 留在旧串。
        new_preserved = _filter_prop_date_lines(m.preserved_lines, "RDATE", lambda dt: dt < split_recurrence_id, default_tz, res.vtz_map)
        new_preserved = _filter_prop_date_lines(new_preserved, "EXDATE", lambda dt: dt < split_recurrence_id, default_tz, res.vtz_map)
        if m.rrule:
            if m.all_day:
                until_val = f"{(split_recurrence_id.astimezone(ev_tz).date() - timedelta(days=1)):%Y%m%d}"
            else:
                until_val = f"{(split_recurrence_id - timedelta(seconds=1)).astimezone(timezone.utc):%Y%m%dT%H%M%SZ}"
            new_preserved = _replace_top_level_prop(
                new_preserved, "RRULE", "RRULE:" + _rewrite_rrule_parts(m.rrule, drop_keys={"COUNT", "UNTIL"}, set_kv={"UNTIL": until_val}),
            )
        truncated_old = _render_resource(
            res, tz_name=tz_name, master_preserved=new_preserved,
            overrides_blocks=[ov.raw_block_lines for ov in res.overrides if ov.recurrence_id is None or ov.recurrence_id < split_recurrence_id],
            now_utc=stamp,
        )

    new_following: str | None = None
    if new_event is not None:
        new_start: datetime = new_event["start_at"]
        new_end: datetime | None = new_event.get("end_at")
        shift, shift_days = _shift_wall_delta(split_recurrence_id, new_start, all_day=bool(new_event.get("all_day", m.all_day)), ev_tz=ev_tz)
        # 从第一场就分裂时旧串不复存在，新串就是这条日程本身：沿用原 UID，行上的 uid 和 CalDAV href 才不会和资源里的 UID 对不上。
        new_uid = str(res.uid or m.uid) if is_from_first else str(new_event.get("uid") or res.uid or m.uid)

        extra_lines: list[str] = []
        if m.rrule:
            spec = parse_rrule_dict(m.rrule)
            next_rrule = m.rrule
            if "COUNT" in spec and not is_from_first:
                try:
                    old_cnt = int(spec["COUNT"])
                    parsed = _parse_validated_rrule(m.rrule, m.raw_wall_time or m.start_at.astimezone(ev_tz).time(), ev_tz)
                    prior = _rrule_slots_before(res, split_recurrence_id, parsed, m, ev_tz, max(timedelta(0), m.end_at - m.start_at))
                    next_rrule = _rewrite_rrule_parts(m.rrule, drop_keys=set(), set_kv={"COUNT": str(max(1, old_cnt - prior))})
                except (ValueError, RecurrenceSafetyError):
                    pass
            extra_lines.append(f"RRULE:{next_rrule}")

        # 分裂点及之后的 EXDATE / RDATE 跟着新串走；分裂点正上方的例外块不带走（那一场由这次改写取代）。
        carried = _filter_prop_date_lines(m.preserved_lines, "RDATE", lambda dt: dt >= split_recurrence_id, default_tz, res.vtz_map)
        carried = _filter_prop_date_lines(carried, "EXDATE", lambda dt: dt >= split_recurrence_id, default_tz, res.vtz_map)

        # 新串的顶层属性：重写后的 RRULE（已在 extra_lines 里）+ 平移后的 EXDATE / RDATE + 原样保留的其余属性和 VALARM。
        carried = _shift_date_lines(carried, "EXDATE", shift, default_tz=default_tz, vtz_map=res.vtz_map, day_delta=shift_days)
        carried = _shift_date_lines(carried, "RDATE", shift, default_tz=default_tz, vtz_map=res.vtz_map, day_delta=shift_days)
        extra_lines += [ln for ln in carried if split_ics_prop(ln)[0] != "RRULE"]

        moved_overrides = [
            _replace_top_level_prop(
                _shift_date_lines(ov.raw_block_lines, "RECURRENCE-ID", shift, default_tz=default_tz, vtz_map=res.vtz_map, day_delta=shift_days),
                "UID", f"UID:{escape_ics_text(new_uid)}",
            )
            for ov in res.overrides
            if ov.recurrence_id is not None and ov.recurrence_id > split_recurrence_id
        ]
        new_following = _render_resource(
            res, tz_name=tz_name, uid=new_uid, title=str(new_event.get("title") or m.title), start_at=new_start, end_at=new_end,
            all_day=bool(new_event.get("all_day", m.all_day)), location=str(new_event.get("location") or ""),
            description=str(new_event.get("description") or ""), status=str(new_event.get("status") or "confirmed"),
            master_preserved=extra_lines, overrides_blocks=moved_overrides, now_utc=stamp,
        )

    return truncated_old, new_following


def merge_ics_put(existing_ics: str, incoming_ics: str, *, tz_name: str = "Asia/Tokyo") -> str:
    """CalDAV 客户端只 PUT 了带 RECURRENCE-ID 的例外块时，把它并进库里已有的重复主串，主规则保持不变。

    客户端这样做是合法的（RFC 4791 允许对单个实例改期 / 取消时只提交例外块）。传入的每个例外块按
    RECURRENCE-ID 替换旧串里的同一场例外，没有则追加；例外块用到的 VTIMEZONE 一并带上。
    """
    res = parse_ics_resource(existing_ics, tz_name=tz_name)
    inc = parse_ics_resource(incoming_ics, tz_name=tz_name)
    if inc.has_master:
        return incoming_ics  # 传的是完整资源，按整体覆盖处理

    m = res.master
    ev_tz: tzinfo = m.start_at.tzinfo or ZoneInfo(tz_name)
    incoming_by_key = {
        _inst_key(ov.recurrence_id, m.all_day, ev_tz): ov.raw_block_lines
        for ov in inc.overrides
        if ov.recurrence_id is not None
    }
    merged: list[list[str]] = []
    seen: set[str] = set()
    for ov in res.overrides:
        if ov.recurrence_id is None:
            merged.append(ov.raw_block_lines)
            continue
        key = _inst_key(ov.recurrence_id, m.all_day, ev_tz)
        if key in incoming_by_key:
            merged.append(_replace_top_level_prop(incoming_by_key[key], "UID", f"UID:{escape_ics_text(res.uid or m.uid)}"))
            seen.add(key)
        else:
            merged.append(ov.raw_block_lines)
    for key, blk in incoming_by_key.items():
        if key not in seen:
            merged.append(_replace_top_level_prop(blk, "UID", f"UID:{escape_ics_text(res.uid or m.uid)}"))

    # 例外块新用到的 VTIMEZONE 也要带上，否则它的 TZID 在新资源里解析不了。
    known = {split_ics_prop(b[1])[2].strip() if len(b) > 1 and b[0].upper() == "BEGIN:VTIMEZONE" else "" for b in res.vtimezone_blocks}
    vtz_blocks = list(res.vtimezone_blocks)
    for blk in inc.vtimezone_blocks:
        tzid = next((split_ics_prop(ln)[2].strip() for ln in blk if split_ics_prop(ln)[0] == "TZID"), "")
        if tzid and tzid not in known:
            vtz_blocks.append(blk)
    out = ParsedCalendarResource(
        uid=res.uid, method=res.method, master=res.master, overrides=res.overrides, has_master=res.has_master,
        calendar_props=res.calendar_props, vtimezone_blocks=vtz_blocks, vtz_map={**inc.vtz_map, **res.vtz_map},
    )
    return _render_resource(out, tz_name=tz_name, master_preserved=m.preserved_lines, overrides_blocks=merged)


def _rewrite_rrule_parts(rrule_str: str, *, drop_keys: set[str], set_kv: dict[str, str] | None = None) -> str:
    s = (rrule_str or "").strip()
    if s.upper().startswith("RRULE:"):
        s = s[6:].strip()
    parts: list[str] = []
    seen: set[str] = set()
    for part in s.split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        ku = k.strip().upper()
        if ku in drop_keys:
            continue
        if set_kv and ku in set_kv:
            parts.append(f"{ku}={set_kv[ku]}")
            seen.add(ku)
        else:
            parts.append(f"{ku}={v.strip()}")
            seen.add(ku)
    if set_kv:
        for k, v in set_kv.items():
            if k not in seen:
                parts.append(f"{k}={v}")
    return ";".join(parts)


# ============================================================================
# 5. 统一窗口展开入口（防双重展开 + 坏数据安全降级）
# ============================================================================
def ics_has_recurrence(raw_ics: str) -> bool:
    """快速预检 .ics 是否含周期规则或派生例外（RRULE / RDATE / RECURRENCE-ID）。"""
    return bool(raw_ics and _RECURRENCE_HINT_RE.search(raw_ics))


def _row_get(row: Mapping[str, Any], key: str, default: Any = None) -> Any:
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


def _row_in_window(
    row: Mapping[str, Any],
    win_start: datetime,
    win_end: datetime,
    *,
    exclude_all_day: bool = False,
    start_gt: datetime | None = None,
    start_lte: datetime | None = None,
) -> bool:
    s = _row_get(row, "start_at")
    if s is None:
        return False
    ad = bool(_row_get(row, "all_day", False))
    if exclude_all_day and ad:
        return False
    if start_gt is not None or start_lte is not None:
        if start_gt is not None and not (s > start_gt):
            return False
        if start_lte is not None and not (s <= start_lte):
            return False
        return True
    e = _row_get(row, "end_at")
    if s >= win_end:
        return False
    if e is None:
        eff_end = s + timedelta(days=1) if ad else s
        return eff_end >= win_start if ad else s >= win_start
    return e > win_start


def _recurring_ics_text(row: Mapping[str, Any], sealer: Any) -> str:
    """这一行要按 RFC 5545 展开时返回解密后的 .ics 原文，否则返回空串。

    空串的三种情况：没有 raw_ics；已由箱庭 `series_id` 拆成多行（再展开会重复）；`source_kind == 'gcal'`
    （经 singleEvents=true 拉回的已是平面实例）。

    解密失败不返回空串而是抛 `RecurrenceSafetyError(code="corrupt_ics")`：这种行带着重复数据，却只能显示出第一场，
    调用方必须知道并告诉用户，不能和「本来就不是重复日程」混为一谈。
    """
    sealed = str(row.get("raw_ics") or "")
    if not sealed or str(row.get("series_id") or "").strip() or str(row.get("source_kind") or "").strip() == "gcal":
        return ""
    if sealer is None:
        return sealed
    try:
        return str(sealer.open(sealed) or "")
    except Exception as exc:  # noqa: BLE001
        raise RecurrenceSafetyError(f"raw_ics cannot be decrypted: {exc}", code="corrupt_ics") from exc


def expand_calendar_rows_in_window(
    rows: Sequence[Mapping[str, Any]],
    sealer: Any,
    win_start: datetime,
    win_end: datetime,
    *,
    tz_name: str = "Asia/Tokyo",
    exclude_all_day: bool = False,
    start_gt: datetime | None = None,
    start_lte: datetime | None = None,
    all_day_first: bool = False,
) -> list[dict[str, Any]]:
    """统一将数据库 calendar_events 行在 `[win_start, win_end)` 内展开为逻辑实例列表。

    严格不变量：
    1. 已由箱庭 `series_id <> ''` 拆分为独立多行的事件，绝不再次按 `raw_ics` 展开；
    2. `source_kind == 'gcal'`（经 `singleEvents=true` 拉取）的记录，绝不再次按 `raw_ics` 展开；
    3. 仅当 `raw_ics` 非空且含 `RRULE`/`RDATE`/`RECURRENCE-ID` 且非上述已展开行时做 RFC 5545 展开；
    4. 遇到损坏 `.ics` 或触发 `RecurrenceSafetyError` 熔断时，安全降级回原始 `start_at/end_at`，绝不 500。
       降级不再是无声的：降下来的那一行带 `degraded`（哪一类原因和给用户看的一句话），由日历接口透传到界面。
    """
    tz = ZoneInfo(tz_name)
    out: list[dict[str, Any]] = []

    for r in rows:
        base = dict(r)
        try:
            raw_text = _recurring_ics_text(base, sealer)
        except RecurrenceSafetyError as exc:
            raw_text, degraded = "", str(exc.code)
        else:
            degraded = ""

        if not degraded and ics_has_recurrence(raw_text):
            truncated = ""
            try:
                res = parse_ics_resource(raw_text, tz_name=tz_name)
                occs = expand_resource_window(res, win_start, win_end, display_tz=tz)
            except RecurrenceSafetyError as exc:
                if exc.code == "window_limit":
                    # 规则没问题，只是这个窗口里的场次超过了能完整列出的数量：列出前面 MAX_OCCURRENCES 场，
                    # 并给每一场都标上「后面还有」。比整条退回只剩第一场有用得多，也不用用户先收窄范围才看得见日程。
                    occs = expand_resource_window(res, win_start, win_end, display_tz=tz, stop_after=MAX_OCCURRENCES)
                    truncated = degrade_reason("window_limit")
                else:
                    # 规则本身展不开：退回只显示第一场，但留下原因。
                    degraded = str(exc.code)
                    log.warning("raw_ics 周期展开被拦下（%s），安全降级原行 id=%s: %s", degraded, base.get("id"), exc)
            except Exception as exc:  # noqa: BLE001
                # .ics 本身坏了（解析不了）。同样是数据问题，按损坏处理；具体报错留在日志里。
                degraded = "corrupt_ics"
                log.warning("raw_ics 周期展开失败，安全降级原行 id=%s: %s", base.get("id"), exc)

            if not degraded:
                for occ in occs:
                    if exclude_all_day and occ.all_day:
                        continue
                    if start_gt is not None and not (occ.start_at > start_gt):
                        continue
                    if start_lte is not None and not (occ.start_at <= start_lte):
                        continue
                    item = dict(base)
                    item["start_at"] = occ.start_at
                    item["end_at"] = occ.end_at
                    item["all_day"] = occ.all_day
                    item["status"] = occ.status
                    if occ.is_override:
                        item["_plain_summary"] = occ.title
                        item["_plain_location"] = occ.location
                        item["_plain_description"] = occ.description
                    else:
                        db_sum = sealer.open(base["summary"]) if (sealer is not None and base.get("summary")) else ""
                        db_loc = sealer.open(base["location"]) if (sealer is not None and base.get("location")) else ""
                        db_desc = sealer.open(base["description"]) if (sealer is not None and base.get("description")) else ""
                        item["_plain_summary"] = db_sum or occ.title
                        item["_plain_location"] = db_loc or occ.location
                        item["_plain_description"] = db_desc or occ.description
                    item["occurrence_start"] = occ.start_at.astimezone(tz).isoformat()
                    item["recurrence_id"] = occ.recurrence_id.astimezone(timezone.utc).isoformat()
                    item["instance_key"] = occ.instance_key
                    item["is_override"] = occ.is_override
                    item["is_recurring_raw"] = True
                    item["rrule"] = res.master.rrule
                    if truncated:
                        item["degraded"] = dict(truncated)
                    out.append(item)
                continue

        if _row_in_window(
            base, win_start, win_end,
            exclude_all_day=exclude_all_day, start_gt=start_gt, start_lte=start_lte,
        ):
            base["is_recurring_raw"] = False
            if degraded:
                base["degraded"] = degrade_reason(degraded)
            out.append(base)

    epoch = datetime.min.replace(tzinfo=timezone.utc)
    if all_day_first:
        out.sort(key=lambda x: (not bool(x.get("all_day")), x.get("start_at") or epoch, str(x.get("id") or ""), str(x.get("instance_key") or "")))
    else:
        out.sort(key=lambda x: (x.get("start_at") or epoch, str(x.get("id") or ""), str(x.get("instance_key") or "")))
    return out


def row_matches_window(
    row: Mapping[str, Any],
    sealer: Any,
    win_start: datetime | None,
    win_end: datetime | None,
    *,
    tz_name: str = "Asia/Tokyo",
) -> bool:
    """判断单行日程（含周期规则）是否至少有一个实例与查询窗重叠（供 CalDAV REPORT calendar-query）。

    只要「有没有」，所以展开时凑够 1 个就停：18 个月甚至 10 年的每日重复都是快进到窗口起点后一步确认，
    不会因为窗口内实例数超过物化上限而被误判成「窗口里没有」。
    """
    if win_start is None and win_end is None:
        return True
    lo = win_start or datetime(1970, 1, 1, tzinfo=timezone.utc)
    hi = win_end or (lo + timedelta(days=3660))
    try:
        raw_text = _recurring_ics_text(row, sealer)
        if ics_has_recurrence(raw_text):
            res = parse_ics_resource(raw_text, tz_name=tz_name)
            return bool(expand_resource_window(res, lo, hi, display_tz=ZoneInfo(tz_name), stop_after=1))
    except Exception as exc:  # noqa: BLE001
        # 解不开密或规则展不开：这里只回答「这个窗口里有没有」，答不了就按原行的起止时间判。
        log.warning("raw_ics 周期展开失败，按原行判定 id=%s: %s", row.get("id"), exc)
    return _row_in_window(row, lo, hi)
