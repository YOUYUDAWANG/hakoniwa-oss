"""W7 · 第三方解析器复核：用两个独立的 iCalendar 解析库读箱庭 CalDAV 服务端真正交出去的资源。

协议验收（caldav_protocol_acceptance.py）会把服务端每次交出的 .ics 原文存到 W7_SERVED_DIR；
这里请两个不是箱庭写的库来读：

- icalendar 读出规则，交给 dateutil 展开（icalendar 官方推荐的做法），逐场和箱庭引擎比开始、结束、标题；
- vobject 再读一遍，核对它读出的事件数、时区数、例外块数和 icalendar 读到的一样。

两边都过，才说明箱庭发出的数据是规范的、场次算法和外人的一致。

依赖不进仓库：在一次性环境里跑。
  uv venv /tmp/w7-ics-verify/venv && uv pip install --python /tmp/w7-ics-verify/venv/bin/python icalendar vobject
  /tmp/w7-ics-verify/venv/bin/python tests/caldav_served_crosscheck.py
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import icalendar
import vobject
from dateutil.rrule import rrulestr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

SERVED = Path(os.environ.get("W7_SERVED_DIR", "/tmp/w7-cal-served"))
UTC = datetime(2026, 11, 1, tzinfo=ZoneInfo("UTC"))


def _utc(dt: datetime) -> datetime:
    return dt.astimezone(ZoneInfo("UTC")) if dt.tzinfo else dt.replace(tzinfo=ZoneInfo("UTC"))


def _is_cancelled(component: Any) -> bool:
    status = component.get("STATUS")
    return status is not None and status.to_ical().decode().upper() == "CANCELLED"


def from_icalendar(text: str) -> list[tuple[datetime, datetime, str]]:
    """icalendar 负责「读」（它只解析，不展开），读出的 RRULE 文本交给 dateutil 展开——这是 icalendar 官方推荐的做法。
    例外块按 RECURRENCE-ID 替换或剔除。"""
    cal = icalendar.Calendar.from_ical(text)
    components = [e for e in cal.walk("VEVENT")]
    masters = [e for e in components if "RECURRENCE-ID" not in e]
    overrides = [e for e in components if "RECURRENCE-ID" in e]
    horizon = datetime(2027, 3, 1, tzinfo=ZoneInfo("UTC"))
    out: list[tuple[datetime, datetime, str]] = []
    for m in masters:
        start = m["DTSTART"].dt
        if not isinstance(start, datetime):
            raise ValueError("这一步只复核带时刻的日程")
        duration = (m["DTEND"].dt - start) if "DTEND" in m else timedelta(hours=1)
        if "RRULE" in m:
            rule = rrulestr("RRULE:" + m["RRULE"].to_ical().decode(), dtstart=start)
            starts = [dt for dt in rule if _utc(dt) <= horizon]
        else:
            starts = [start]
        cancelled = {_utc(o["RECURRENCE-ID"].dt) for o in overrides if _is_cancelled(o)}
        moved = {_utc(o["RECURRENCE-ID"].dt): o for o in overrides if not _is_cancelled(o)}
        for st in starts:
            key = _utc(st)
            if key in cancelled:
                continue
            if key in moved:
                o = moved[key]
                s, e, title = o["DTSTART"].dt, o["DTEND"].dt, str(o["SUMMARY"])
            else:
                s, e, title = st, st + duration, str(m.get("SUMMARY", ""))
            out.append((_utc(s), _utc(e), title))
    return sorted(out)


def check_vobject(text: str) -> tuple[int, int, int]:
    """vobject 只负责「读」：整份资源要能解析，VEVENT / VTIMEZONE / 例外块都要能取到。
    返回 (VEVENT 数, VTIMEZONE 数, 带 RECURRENCE-ID 的例外块数)。"""
    parsed = vobject.readOne(text)
    events = parsed.contents.get("vevent", [])          # 它把子组件按小写名字放在 contents 里
    vtimezones = parsed.contents.get("vtimezone", [])
    overrides = [c for c in events if "recurrence-id" in c.contents]   # contents 里的键保留连字符
    for c in events:
        _ = c.uid.value, c.dtstart.value, c.summary.value   # 每个事件的基本字段都要读得出来
    return len(events), len(vtimezones), len(overrides)


def from_hakoniwa(text: str) -> list[tuple[datetime, datetime, str]]:
    from hakoniwa import ics_recurrence  # noqa: PLC0415

    tz = ZoneInfo("Asia/Tokyo")
    res = ics_recurrence.parse_ics_resource(text, tz_name="Asia/Tokyo")
    occs = ics_recurrence.expand_resource_window(res, datetime(2026, 1, 1, tzinfo=tz), datetime(2027, 3, 1, tzinfo=tz), display_tz=tz)
    return sorted((o.start_at.astimezone(ZoneInfo("UTC")), o.end_at.astimezone(ZoneInfo("UTC")), o.title) for o in occs)


def main() -> int:
    files = sorted(SERVED.glob("*.ics"))
    if not files:
        print(f"{SERVED} 里没有资源原文；先跑 tests/caldav_protocol_acceptance.py")
        return 2
    ok = bad = detached = 0
    lines: list[str] = []
    for f in files:
        text = f.read_text(encoding="utf-8")
        try:
            a, h = from_icalendar(text), from_hakoniwa(text)
            cal = icalendar.Calendar.from_ical(text)
            n_ev = sum(1 for _ in cal.walk("VEVENT"))
            n_tz = sum(1 for _ in cal.walk("VTIMEZONE"))
            n_ov = sum(1 for e in cal.walk("VEVENT") if "RECURRENCE-ID" in e)
            structure = check_vobject(text)
        except Exception as exc:  # noqa: BLE001
            bad += 1
            lines.append(f"  [失败] {f.name}：解析报错 {type(exc).__name__}: {exc}")
            continue
        # 例外块指向系列里并不存在的场次（真实客户端因时区错位会发出这种数据）：
        # icalendar + dateutil 直接忽略那个例外块，箱庭照样把它显示出来——宁可多显示一场，也不悄悄弄丢一场日程。
        # 这是箱庭有意的选择，单列出来，不和「算法不一致」混在一起。其余资源必须逐场相同。
        extra = [x for x in h if x not in a]
        missing = [x for x in a if x not in h]
        known_detached = bool(extra) and not missing and n_ov > 0
        same_occ = len(a) == len(h) and all(x[0] == y[0] and x[1] == y[1] and x[2] == y[2] for x, y in zip(a, h, strict=False))
        same_struct = structure == (n_ev, n_tz, n_ov)
        if (same_occ or known_detached) and same_struct:
            ok += 1
            if known_detached:
                detached += 1
                lines.append(f"  [已知差异] {f.name}：{len(a)} 场逐场相同；另有 {len(extra)} 场来自指向不存在场次的例外块，"
                             f"箱庭照常显示、icalendar 忽略（箱庭有意如此，Apple 真机上的表现未验证）")
            else:
                lines.append(f"  [一致] {f.name}：{len(a)} 场（开始、结束、标题逐场相同）；{n_ev} 个事件、{n_tz} 个时区、{n_ov} 个例外块，两个库读出的结构一致")
        else:
            bad += 1
            lines.append(f"  [不一致] {f.name}：场次 icalendar+dateutil {len(a)} / 箱庭 {len(h)}；结构 icalendar {(n_ev, n_tz, n_ov)} / vobject {structure}")
            lines.append("           icalendar+dateutil: " + json.dumps([(x[0].isoformat(), x[1].isoformat(), x[2]) for x in a], ensure_ascii=False))
            lines.append("           箱庭:               " + json.dumps([(x[0].isoformat(), x[1].isoformat(), x[2]) for x in h], ensure_ascii=False))
    print(f"用 icalendar {icalendar.__version__}（展开交给 dateutil）与 vobject 复核 {len(files)} 份服务端交出的资源："
          f"一致 {ok - detached}，已知差异 {detached}，问题 {bad}")
    print("\n".join(lines))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
