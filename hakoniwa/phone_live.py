"""手机自己实时报上来的 App 切换。

箱庭手机应用有一个「记下 App 切换」动作，由用户在快捷指令里建的自动化在打开、关闭 App 时调用，
事件是 iphone/app_switch：{app, event: opened|closed|locked, at}。locked 是应用正好活着时看到手机锁上了。

电脑读的那份（mac-collector/screentime）完整，但实测晚 6–17 小时；这一份是实时的，但只有自动化里勾选的 App。
这里把一条条事件配成使用时段，再按小时汇总成和那一份同样的形状，给电脑那份还没同步到的小时用。"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from . import phone_apps

JST = ZoneInfo("Asia/Tokyo")
LIVE_MAX_SECONDS = 3600          # 一段没等到关闭（漏了一条，或者锁屏了应用没看到）最多算这么久
LIVE_STALE = timedelta(hours=36)  # 这么久没有新事件，就当自动化已经停了，不再说「实时」
EVENTS = ("opened", "closed", "locked")
_BUNDLE_RE = re.compile(r"^[A-Za-z0-9-]+(\.[A-Za-z0-9_-]+)+$")


def parse_at(value: Any) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def app_name(raw: Any, names: dict[str, str] | None = None) -> str:
    """自动化传进来的可能是 App 的名字，也可能是包名。包名就按名字表换成名字。"""
    text = str(raw or "").strip()[:120]
    if _BUNDLE_RE.match(text):
        return phone_apps.display_name({"bundle": text, "app": text.rsplit(".", 1)[-1]}, names)
    return text[:40]


def intervals(events: list[dict[str, Any]], now: datetime) -> tuple[list[tuple[str, datetime, datetime]], dict[str, Any] | None]:
    """按时间排好的事件 → ([(App, 开始, 结束)], 现在还开着的那个)。
    打开和关闭配成一段；没等到关闭就打开了别的，前一段算到那一刻；锁屏结束当前这一段；
    一段最多算 LIVE_MAX_SECONDS。最后一段还没结束的算到现在（同样封顶），并单独返回。"""
    cap = timedelta(seconds=LIVE_MAX_SECONDS)
    out: list[tuple[str, datetime, datetime]] = []
    cur: tuple[str, datetime] | None = None

    def close(until: datetime) -> None:
        nonlocal cur
        if cur and until > cur[1]:
            out.append((cur[0], cur[1], min(until, cur[1] + cap)))
        cur = None

    for e in sorted((e for e in events if e.get("at") and e.get("event") in EVENTS), key=lambda e: e["at"]):
        if e["at"] > now + timedelta(minutes=5):
            continue                      # 手机时钟不对的事件不算
        if e["event"] == "opened":
            close(e["at"])
            if e.get("app"):
                cur = (e["app"], e["at"])
        elif e["event"] == "locked" or (cur and cur[0] == e.get("app")):
            close(e["at"])
    current = None
    if cur and now - cur[1] < cap:
        current = {"app": cur[0], "since": cur[1]}
        out.append((cur[0], cur[1], max(cur[1], min(now, cur[1] + cap))))
    return out, current


def hourly_payloads(spans: list[tuple[str, datetime, datetime]], tz: Any = None) -> list[dict[str, Any]]:
    """使用时段 → 每小时一条，形状和电脑那份的小时摘要一样，多一个 live=True。"""
    target_tz = tz or JST
    buckets: dict[datetime, dict[str, float]] = {}
    for app, start, end in spans:
        t = start.astimezone(target_tz)
        stop = end.astimezone(target_tz)
        while t < stop:
            hour = t.replace(minute=0, second=0, microsecond=0)
            upto = min(stop, hour + timedelta(hours=1))
            buckets.setdefault(hour, {})
            buckets[hour][app] = buckets[hour].get(app, 0.0) + (upto - t).total_seconds()
            t = upto
    out = []
    for hour, apps in sorted(buckets.items()):
        items = [{"app": a, "seconds": int(round(s))} for a, s in sorted(apps.items(), key=lambda kv: -kv[1]) if round(s) > 0]
        total = min(3600, sum(i["seconds"] for i in items))
        if total > 0:
            out.append({"host": "iphone", "device": "live", "live": True, "window_start": hour.isoformat(),
                        "window_end": (hour + timedelta(hours=1)).isoformat(), "active_seconds": total, "apps": items[:12]})
    return out


def summarize(raw_events: list[dict[str, Any]], now: datetime, names: dict[str, str] | None = None) -> dict[str, Any] | None:
    """库里解开的事件（payload）→ {payloads, first, last, now}。一条能用的都没有、或者太久没来新的，返回 None。"""
    events = []
    for p in raw_events:
        at = parse_at(p.get("at"))
        ev = str(p.get("event") or "")
        if at is None or ev not in EVENTS:
            continue
        events.append({"app": app_name(p.get("app"), names), "event": ev, "at": at})
    if not events:
        return None
    first, last = min(e["at"] for e in events), max(e["at"] for e in events)
    if now - last > LIVE_STALE:
        return None
    spans, current = intervals(events, now)
    return {"payloads": hourly_payloads(spans), "first": first, "last": last, "now": current}
