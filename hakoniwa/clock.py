"""「今天」「现在」只从这里取（docs/backend-standard.md 规范 4）。

服务器在 OCI，时钟是 UTC；用户在日本。裸的 date.today 取的是服务器的日期，按 UTC 取日也一样，
东京 0 点到 9 点之间会比用户的「今天」早一天。时区读配置 `Settings.timezone`（默认 Asia/Tokyo），
和数据库连接池的会话时区（db.create_pool）是同一个值。

用法：调用方手里有 today（`server.today()`、`env.today`、`today_fn()`）就用传进来的；
没有调用方可问的地方（后台收尾、命令行）才调这里。
「凌晨 4 点切日」（日记、复盘、台面）是另一种口径，不在这里。
"""

from __future__ import annotations

from datetime import date, datetime, time
from zoneinfo import ZoneInfo


def zone(tz: str | None = None) -> ZoneInfo:
    """用户所在的时区。不传就读配置。"""
    if not tz:
        from .config import get_settings
        tz = get_settings().timezone
    return ZoneInfo(tz)


def now(tz: str | None = None) -> datetime:
    """用户时区里的现在（带时区）。"""
    return datetime.now(zone(tz))


def today(tz: str | None = None) -> date:
    """用户时区里的今天。"""
    return now(tz).date()


def start_of_day(day: date, tz: str | None = None) -> datetime:
    """用户时区里这一天的 0 点（带时区），拿去和 timestamptz 比。"""
    return datetime.combine(day, time.min, tzinfo=zone(tz))


def local_date(dt: datetime, tz: str | None = None) -> date:
    """把带时区的时刻折成用户时区的自然日（不按服务器 UTC 切日）；无时区 datetime 直接取 date。"""
    if dt.tzinfo is None:
        return dt.date()
    return dt.astimezone(zone(tz)).date()
