"""把非日元折成日元。

用取数当时的公开中间价（欧洲央行每日参考汇率，一份买卖中间的牌价），成功的结果缓存几个小时，
避免每次打开个人生活账都去打外部接口。缓存过期时先继续用上一份成功牌价，并标明它的取值时间；
一份牌价都还没有、正在第一次取时，不把「正在取」说成失败。真的失败了，才退回按币种分开。
不能把 298 人民币当成 298 日元加进去。

界面只说「公开中间价」和「欧洲央行」，不带网址、接口名。
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from zoneinfo import ZoneInfo

import asyncpg
import httpx

from . import viewer

log = logging.getLogger("hakoniwa.fx")

JST = ZoneInfo("Asia/Tokyo")
CACHE_TTL = timedelta(hours=6)
FAIL_TTL = timedelta(minutes=15)
SOURCE_LABEL = "欧洲央行"
# 欧洲央行参考汇率的公开转述。只在取数时用，不放进返回给界面的字段。
# 2026-11-14：旧域名 api.frankfurter.app 永久跳到 .dev；直连新地址，避免跳转在部分环境下失败。
_FEED_URL = "https://api.frankfurter.dev/v1/latest?base=EUR"
_LAST_QUOTE_KEY = "fx.last_quote"
_CENT = Decimal("0.01")
_RATE_Q = Decimal("0.000001")
_ORDER = ("JPY", "CNY", "TRY", "USD", "EUR", "GBP", "HKD", "KRW", "TWD", "AUD", "CAD", "CHF", "SGD")
_NAMES = {
    "CNY": "人民币",
    "TRY": "里拉",
    "USD": "美元",
    "EUR": "欧元",
    "GBP": "英镑",
    "HKD": "港币",
    "KRW": "韩元",
    "TWD": "新台币",
    "AUD": "澳元",
    "CAD": "加元",
    "CHF": "瑞士法郎",
    "SGD": "新加坡元",
}

_cache_quote: FxQuote | None = None
_cache_until: datetime | None = None
_fail_until: datetime | None = None
_generation = 0
_refresh_task: asyncio.Task | None = None
_pool: asyncpg.Pool | None = None


class FxUnavailable(Exception):
    """这次没有拿到能用的公开中间价。"""


@dataclass(frozen=True)
class FxQuote:
    """1 个单位的外币值多少日元。JPY 自己是 1。"""

    rates_to_jpy: dict[str, float]
    fetched_at: datetime
    rate_date: str
    source_label: str = SOURCE_LABEL
    stale: bool = False


def bind_pool(pool: asyncpg.Pool | None) -> None:
    """进程启动时挂上连接池，成功牌价才写得进库、失败才报得上故障。测试可不绑。"""
    global _pool
    _pool = pool


_detached_refresh: list[asyncio.Task] = []


def invalidate_cache() -> None:
    global _cache_quote, _cache_until, _fail_until, _generation, _refresh_task
    _generation += 1
    _cache_quote = None
    _cache_until = None
    _fail_until = None
    task = _refresh_task
    _refresh_task = None
    if task is not None and not task.done():
        _detached_refresh.append(task)
        task.cancel()


async def settle_refresh() -> None:
    """停掉后台取数，并等到它真正退出。

    只 cancel 不等的话，取数返回后仍会把牌价写进内存和库。后面的测试单独跑时库是干净的，
    连着跑就会读到这份迟到的牌价或故障行，表现为重跑就过。
    """
    invalidate_cache()
    pending = list(_detached_refresh)
    _detached_refresh.clear()
    for task in pending:
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass


def _finish_refresh(task: asyncio.Task) -> None:
    if task.cancelled():
        return
    task.exception()


def _aware(now: datetime | None) -> datetime:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current


async def latest_quote(
    *,
    now: datetime | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    force: bool = False,
    allow_stale: bool = True,
) -> FxQuote:
    """取一份折成日元的中间价。几个小时内复用上一次的成功结果。

    新鲜取数失败时：若 allow_stale，退回内存或库里最近一次成功牌价（带 stale=True）；
    都没有才抛 FxUnavailable。不写死汇率。
    """
    global _cache_quote, _cache_until, _fail_until
    current = _aware(now)
    if not force and _cache_quote is not None and _cache_until is not None and current < _cache_until:
        return _cache_quote
    if not force and _fail_until is not None and current < _fail_until:
        stale = await _stale_quote(current) if allow_stale else None
        if stale is not None:
            return stale
        raise FxUnavailable("汇率暂时取不到")
    gen = _generation
    try:
        quote = await _fetch(current, transport)
    except FxUnavailable as exc:
        if gen != _generation:
            raise
        _fail_until = current + FAIL_TTL
        await _report_fail(str(exc), current)
        if allow_stale:
            stale = await _stale_quote(current)
            if stale is not None:
                return stale
        raise
    # 取数期间缓存被清掉：不要把这份旧结果装回去。否则下一屏会复用已经作废的牌价。
    if gen != _generation:
        raise FxUnavailable("汇率暂时取不到")
    await _persist_quote(quote)
    if gen != _generation:
        raise FxUnavailable("汇率暂时取不到")
    _cache_quote = quote
    _cache_until = current + CACHE_TTL
    _fail_until = None
    await _report_ok(quote, current)
    return quote


def in_fail_cooldown(now: datetime | None = None) -> bool:
    """上一轮拉取已经失败，还在冷却里。这时才可以说「暂时取不到」。"""
    current = _aware(now)
    return _fail_until is not None and current < _fail_until


def cached_quote(now: datetime | None = None, *, allow_stale: bool = False) -> FxQuote | None:
    """页面只用已经在手里的牌价，不去等外部接口。

    allow_stale=True 时，新鲜缓存没有也返回内存里上一份成功牌价。
    缓存刚过期、刷新还没失败时，不标 stale，取值时间仍是那一次真正取到的时间。
    只有失败冷却中才标 stale。库里的牌价由 hydrate_persisted 先放进内存。
    """
    current = _aware(now)
    if _cache_quote is not None and _cache_until is not None and current < _cache_until:
        return _cache_quote
    if allow_stale and _cache_quote is not None:
        if in_fail_cooldown(current):
            return FxQuote(
                rates_to_jpy=dict(_cache_quote.rates_to_jpy),
                fetched_at=_cache_quote.fetched_at,
                rate_date=_cache_quote.rate_date,
                source_label=_cache_quote.source_label,
                stale=True,
            )
        return _cache_quote
    return None


async def hydrate_persisted() -> None:
    """内存还没有牌价时，把库里最近一次成功的牌价放进来。不访问外部接口。"""
    global _cache_quote, _cache_until
    if _cache_quote is not None:
        return
    stored = await _load_persisted()
    if stored is None:
        return
    _cache_quote = stored
    _cache_until = _aware(stored.fetched_at) + CACHE_TTL


def refresh_in_flight() -> bool:
    return _refresh_task is not None and not _refresh_task.done()


def schedule_refresh(now: datetime | None = None) -> None:
    """没有新鲜牌价、也不在失败冷却里时，后台去取。调用立刻返回，页面不用等那最多 4 秒的超时。"""
    global _refresh_task
    current = _aware(now)
    if cached_quote(current) is not None:
        return
    if in_fail_cooldown(current):
        return
    if refresh_in_flight():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _refresh_task = loop.create_task(_refresh_quiet())
    _refresh_task.add_done_callback(_finish_refresh)


async def _refresh_quiet() -> None:
    try:
        await latest_quote(allow_stale=False)
    except FxUnavailable:
        return
    except Exception:
        log.warning("公开汇率后台刷新失败", exc_info=True)


async def _fetch(now: datetime, transport: httpx.AsyncBaseTransport | None) -> FxQuote:
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(4.0, connect=3.0),
            transport=transport,
            trust_env=False,
            follow_redirects=True,
            headers={"User-Agent": "hakoniwa", "Accept": "application/json"},
        ) as client:
            response = await client.get(_FEED_URL)
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("公开汇率暂时取不到")
        raise FxUnavailable("汇率暂时取不到") from exc
    return _parse(payload, now)


def _parse(payload: Any, now: datetime) -> FxQuote:
    if not isinstance(payload, dict):
        raise FxUnavailable("汇率暂时取不到")
    rates = payload.get("rates")
    rate_date = str(payload.get("date") or "")
    if not isinstance(rates, dict) or "JPY" not in rates or not rate_date:
        raise FxUnavailable("汇率暂时取不到")
    try:
        date.fromisoformat(rate_date)
        jpy_per_eur = Decimal(str(rates["JPY"]))
    except (ValueError, ArithmeticError) as exc:
        raise FxUnavailable("汇率暂时取不到") from exc
    if jpy_per_eur <= 0:
        raise FxUnavailable("汇率暂时取不到")
    out: dict[str, float] = {"JPY": 1.0, "EUR": float(jpy_per_eur.quantize(_RATE_Q, rounding=ROUND_HALF_UP))}
    for code, raw in rates.items():
        cur = str(code or "").upper()
        if not cur or cur == "JPY":
            continue
        try:
            per_eur = Decimal(str(raw))
        except (ArithmeticError, ValueError) as exc:
            raise FxUnavailable("汇率暂时取不到") from exc
        if per_eur <= 0:
            continue
        exact_rate = jpy_per_eur / per_eur
        q_rate = float(exact_rate.quantize(_RATE_Q, rounding=ROUND_HALF_UP))
        out[cur] = q_rate if q_rate > 0 else float(exact_rate)
    return FxQuote(rates_to_jpy=out, fetched_at=now, rate_date=rate_date, source_label=SOURCE_LABEL, stale=False)


async def _stale_quote(now: datetime) -> FxQuote | None:
    if _cache_quote is not None:
        return FxQuote(
            rates_to_jpy=dict(_cache_quote.rates_to_jpy),
            fetched_at=_cache_quote.fetched_at,
            rate_date=_cache_quote.rate_date,
            source_label=_cache_quote.source_label,
            stale=True,
        )
    stored = await _load_persisted()
    if stored is None:
        return None
    return FxQuote(
        rates_to_jpy=dict(stored.rates_to_jpy),
        fetched_at=stored.fetched_at,
        rate_date=stored.rate_date,
        source_label=stored.source_label,
        stale=True,
    )


def _quote_blob(quote: FxQuote) -> str:
    return json.dumps(
        {
            "rates_to_jpy": quote.rates_to_jpy,
            "fetched_at": _aware(quote.fetched_at).isoformat(),
            "rate_date": quote.rate_date,
            "source_label": quote.source_label,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _quote_from_blob(raw: str) -> FxQuote | None:
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    rates = data.get("rates_to_jpy")
    rate_date = str(data.get("rate_date") or "")
    fetched_raw = data.get("fetched_at")
    if not isinstance(rates, dict) or "JPY" not in rates or not rate_date or not fetched_raw:
        return None
    try:
        fetched_at = datetime.fromisoformat(str(fetched_raw))
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        cleaned = {str(k).upper(): float(v) for k, v in rates.items() if float(v) > 0}
    except (TypeError, ValueError, ArithmeticError):
        return None
    if "JPY" not in cleaned:
        return None
    return FxQuote(
        rates_to_jpy=cleaned,
        fetched_at=fetched_at,
        rate_date=rate_date,
        source_label=str(data.get("source_label") or SOURCE_LABEL),
        stale=False,
    )


async def _persist_quote(quote: FxQuote) -> None:
    if _pool is None or not viewer.writes_allowed():
        return
    try:
        async with _pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'fx')
                   ON CONFLICT (key) DO UPDATE
                   SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
                _LAST_QUOTE_KEY,
                _quote_blob(quote),
            )
    except Exception:
        log.warning("公开汇率牌价写库失败", exc_info=True)


async def _load_persisted() -> FxQuote | None:
    if _pool is None:
        return None
    try:
        async with _pool.acquire() as conn:
            raw = await conn.fetchval("SELECT value FROM settings WHERE key=$1", _LAST_QUOTE_KEY)
    except Exception:
        log.warning("公开汇率牌价读库失败", exc_info=True)
        return None
    if not raw:
        return None
    return _quote_from_blob(raw)


async def _report_ok(quote: FxQuote, now: datetime) -> None:
    if _pool is None or not viewer.writes_allowed():
        return
    try:
        from . import ops_health
        async with _pool.acquire() as conn:
            await ops_health.record_ok(
                conn,
                "fx",
                detail={"rate_date": quote.rate_date, "currencies": sorted(quote.rates_to_jpy)},
                now=now,
            )
    except Exception:
        log.warning("汇率成功信号写入失败", exc_info=True)


async def _report_fail(error: str, now: datetime) -> None:
    if _pool is None or not viewer.writes_allowed():
        return
    try:
        from . import ops_health
        async with _pool.acquire() as conn:
            await ops_health.record_fail(conn, "fx", error, now=now)
    except Exception:
        log.warning("汇率失败信号写入失败", exc_info=True)


def ordered_bag(bag: dict[str, float] | None) -> dict[str, float]:
    raw_sums: dict[str, float] = {}
    for key, value in (bag or {}).items():
        cur = str(key or "JPY").upper()
        val = float(value or 0)
        if not math.isfinite(val):
            continue
        raw_sums[cur] = raw_sums.get(cur, 0.0) + val
    cleaned = {cur: r for cur, s in raw_sums.items() if (r := round(s, 2))}
    keys = sorted(cleaned, key=lambda cur: (_ORDER.index(cur) if cur in _ORDER else 99, cur))
    return {key: cleaned[key] for key in keys}


def foreign_currencies(*bags: dict[str, float] | None) -> list[str]:
    found: list[str] = []
    for bag in bags:
        for cur in ordered_bag(bag):
            if cur != "JPY" and cur not in found:
                found.append(cur)
    return found


def fold_to_jpy(bag: dict[str, float] | None, quote: FxQuote | None) -> float | None:
    """把一只按币种分开的金额折成日元。缺任何一只非日元的牌价（或含非有限数）就返回 None，不许按 1:1 或写死汇率补上。"""
    for value in (bag or {}).values():
        if value is not None and not math.isfinite(float(value)):
            return None
    total = Decimal("0")
    seen = False
    for cur, amount in ordered_bag(bag).items():
        seen = True
        part = _to_jpy(Decimal(str(amount)), cur, quote)
        if part is None:
            return None
        total += part
    if not seen:
        return 0.0
    return float(total.quantize(_CENT, rounding=ROUND_HALF_UP))


def _to_jpy(amount: Decimal, currency: str, quote: FxQuote | None) -> Decimal | None:
    cur = (currency or "JPY").upper()
    if cur == "JPY":
        return amount
    if quote is None:
        return None
    rate = quote.rates_to_jpy.get(cur)
    if rate is None:
        return None
    return amount * Decimal(str(rate))


def convert_to_jpy(amount: Decimal, currency: str, quote: FxQuote | None) -> Decimal | None:
    """把单笔金额按公开中间价折算成整日元；原币已是 JPY 原样返回，缺牌价返回 None（绝不 1:1 伪造）。"""
    cur = str(currency or "JPY").strip().upper() or "JPY"
    if cur == "JPY":
        return amount
    raw = _to_jpy(amount, cur, quote)
    if raw is None:
        return None
    yen = raw.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    if amount > 0 and yen == 0:
        return Decimal("1")
    if amount < 0 and yen == 0:
        return Decimal("-1")
    return yen


async def quote_for_conn(
    conn: asyncpg.Connection | None,
    *,
    need: str = "",
    allow_network: bool | None = None,
) -> FxQuote | None:
    """为记账入库取一份可用牌价：先读内存缓存，再读当前连接 settings['fx.last_quote']，最后按需在线刷新一次。"""
    need_cur = str(need or "").strip().upper()
    cached = cached_quote(allow_stale=True)
    if cached is not None and (not need_cur or need_cur in cached.rates_to_jpy):
        return cached
    stored: FxQuote | None = None
    if conn is not None and hasattr(conn, "fetchval"):
        try:
            raw = await conn.fetchval("SELECT value FROM settings WHERE key=$1", _LAST_QUOTE_KEY)
            if raw:
                stored = _quote_from_blob(str(raw))
        except Exception:  # noqa: BLE001 — 单测假连接或无 settings 表时跳过读库
            stored = None
    if stored is not None and (not need_cur or need_cur in stored.rates_to_jpy):
        return stored
    can_fetch = (_pool is not None) if allow_network is None else bool(allow_network)
    if can_fetch and not in_fail_cooldown():
        try:
            fresh = await latest_quote(allow_stale=True)
            if not need_cur or need_cur in fresh.rates_to_jpy:
                return fresh
        except FxUnavailable:
            pass
    return stored or cached


def currency_name(code: str) -> str:
    cur = (code or "").upper()
    return _NAMES.get(cur, cur)


def _day_phrase(rate_date: str, now: datetime) -> str:
    try:
        day = date.fromisoformat(rate_date)
    except ValueError:
        return rate_date or "取数那天"
    if day == now.astimezone(JST).date():
        return "今天"
    return f"{day.month}月{day.day}日"


def _fetched_phrase(fetched_at: datetime, now: datetime) -> str:
    local = _aware(fetched_at).astimezone(JST)
    clock = local.strftime("%H:%M")
    if local.date() == now.astimezone(JST).date():
        return f"今天 {clock}"
    return f"{local.month}月{local.day}日 {clock}"


def fx_status(
    currencies: list[str],
    quote: FxQuote | None,
    *,
    now: datetime,
    loading: bool = False,
) -> dict[str, Any]:
    """界面用的一行口径。成功时写折了哪些币、来源和取值时间。

    还没有任何牌价、后台正在第一次拉取时，状态是 loading，不说取不到。
    只有拉取失败（或牌价盖不住要用的币）才说明按币种分开。不含网址。
    """
    now = _aware(now)
    if not currencies:
        return {
            "ok": True,
            "needed": False,
            "loading": False,
            "state": "ok",
            "base": "JPY",
            "note": "",
            "source_label": "",
            "fetched_at": None,
            "fetched_label": "",
            "rate_date": None,
            "stale": False,
            "currencies": [],
        }
    covered = quote is not None and all(code in quote.rates_to_jpy for code in currencies)
    if not covered or quote is None:
        waiting = bool(loading)
        return {
            "ok": False,
            "needed": True,
            "loading": waiting,
            "state": "loading" if waiting else "unavailable",
            "base": "JPY",
            "note": "正在获取最新汇率，暂按币种分开显示" if waiting else "汇率暂时取不到，按币种分开",
            "source_label": "",
            "fetched_at": None,
            "fetched_label": "",
            "rate_date": None,
            "stale": False,
            "currencies": list(currencies),
        }
    names = "、".join(currency_name(code) for code in currencies)
    stale = bool(quote.stale)
    day = _day_phrase(quote.rate_date, now)
    if stale:
        note = f"{names}按{day}的公开中间价折成日元（这是最近一次取到的牌价，此刻取不到新的）"
    else:
        note = f"{names}按{day}的公开中间价折成日元"
    return {
        "ok": True,
        "needed": True,
        "loading": False,
        "state": "stale" if stale else "ok",
        "base": "JPY",
        "note": note,
        "source_label": quote.source_label,
        "fetched_at": quote.fetched_at.isoformat(),
        "fetched_label": _fetched_phrase(quote.fetched_at, now),
        "rate_date": quote.rate_date,
        "stale": stale,
        "currencies": list(currencies),
    }
