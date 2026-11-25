"""公开中间价把个人生活账里的外币折成日元。取不到，或币种没有牌价，合计就按币种分开。"""

from __future__ import annotations

import asyncio
import inspect
import json
import time
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest

from hakoniwa import cellar, fx, observatory

NOW = datetime(2026, 11, 14, 3, 20, tzinfo=fx.JST)
CNY_RATE = 21.5


def _quote() -> fx.FxQuote:
    return fx.FxQuote(
        rates_to_jpy={"JPY": 1.0, "CNY": CNY_RATE, "EUR": 176.0},
        fetched_at=NOW,
        rate_date="2026-11-14",
        source_label="欧洲央行",
    )


@pytest.fixture(autouse=True)
def _clear_fx_cache():
    fx.invalidate_cache()
    observatory.invalidate_cache()
    yield
    fx.invalidate_cache()
    observatory.invalidate_cache()


def test_fold_does_not_treat_foreign_money_as_yen():
    assert fx.fold_to_jpy({"JPY": 1000, "CNY": 298}, None) is None
    assert fx.fold_to_jpy({"JPY": 1280}, None) == 1280
    partial = fx.FxQuote(rates_to_jpy={"JPY": 1.0, "CNY": CNY_RATE}, fetched_at=NOW, rate_date="2026-11-14")
    assert fx.fold_to_jpy({"CNY": 298}, partial) == 6407
    assert fx.fold_to_jpy({"CNY": 298, "TRY": 10}, partial) is None
    status = fx.fx_status(["CNY", "TRY"], partial, now=NOW)
    assert status["ok"] is False
    assert status["loading"] is False
    assert status["note"] == "汇率暂时取不到，按币种分开"
    assert "http" not in json.dumps(status)
    assert "frankfurter" not in json.dumps(status)
    loading = fx.fx_status(["CNY"], None, now=NOW, loading=True)
    assert loading["ok"] is False and loading["loading"] is True and loading["state"] == "loading"
    assert loading["note"] == "正在获取最新汇率，暂按币种分开显示"
    assert "取不到" not in loading["note"]
    assert "http" not in json.dumps(loading)


async def test_public_mid_rate_is_cached_and_failure_is_not_a_hardcoded_rate():
    calls: list[str] = []

    def ok(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json={
            "amount": 1.0,
            "base": "EUR",
            "date": "2026-11-14",
            "rates": {"JPY": "215", "CNY": "10", "USD": "1"},
        })

    start = datetime(2026, 11, 14, tzinfo=timezone.utc)
    transport = httpx.MockTransport(ok)
    first = await fx.latest_quote(now=start, transport=transport)
    second = await fx.latest_quote(now=start + timedelta(hours=5, minutes=59), transport=transport)
    assert first is second
    assert len(calls) == 1
    assert "frankfurter.dev" in calls[0]
    assert first.rates_to_jpy["CNY"] == 21.5
    assert first.rates_to_jpy["EUR"] == 215
    assert first.source_label == "欧洲央行"
    await fx.latest_quote(now=start + timedelta(hours=6, seconds=1), transport=transport)
    assert len(calls) == 2

    fx.invalidate_cache()
    await fx.latest_quote(now=start, transport=transport)
    expired_at = start + timedelta(hours=6, seconds=1)
    held = fx.cached_quote(expired_at, allow_stale=True)
    assert held is not None and held.stale is False
    assert held.rates_to_jpy["CNY"] == 21.5
    assert fx.cached_quote(expired_at) is None
    held_status = fx.fx_status(["CNY"], held, now=expired_at)
    assert held_status["ok"] is True and held_status["stale"] is False and held_status["loading"] is False
    assert "取不到" not in held_status["note"]
    assert held_status["fetched_label"]
    fail_calls: list[int] = []

    def fail(_request: httpx.Request) -> httpx.Response:
        fail_calls.append(1)
        return httpx.Response(503)

    failed = httpx.MockTransport(fail)
    # 默认 allow_stale：取数失败时退回刚才成功的牌价
    stale = await fx.latest_quote(now=start + timedelta(hours=6, seconds=1), transport=failed)
    assert stale.stale is True
    assert stale.rates_to_jpy["CNY"] == 21.5
    assert len(fail_calls) == 1
    status = fx.fx_status(["CNY"], stale, now=start + timedelta(hours=6, seconds=1))
    assert status["ok"] is True and status["stale"] is True
    assert "最近一次" in status["note"]
    cooled = fx.cached_quote(start + timedelta(hours=6, minutes=1), allow_stale=True)
    assert cooled is not None and cooled.stale is True
    assert cooled.rates_to_jpy["CNY"] == 21.5
    # 不要过期牌价时仍按失败处理，并进入冷却
    fx.invalidate_cache()
    with pytest.raises(fx.FxUnavailable):
        await fx.latest_quote(now=start, transport=failed, allow_stale=False, force=True)
    with pytest.raises(fx.FxUnavailable):
        await fx.latest_quote(now=start + timedelta(minutes=10), transport=failed, allow_stale=False)
    assert len(fail_calls) == 2
    with pytest.raises(fx.FxUnavailable):
        await fx.latest_quote(now=start + timedelta(minutes=20), transport=failed, allow_stale=False)
    assert len(fail_calls) == 3

    def missing_jpy(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"date": "2026-11-14", "rates": {"USD": "1.1"}})

    with pytest.raises(fx.FxUnavailable):
        await fx.latest_quote(now=start, transport=httpx.MockTransport(missing_jpy), force=True, allow_stale=False)
    assert fx.fold_to_jpy({"CNY": 298}, None) is None


async def test_schedule_refresh_returns_before_a_slow_feed(monkeypatch):
    """页面路径只看缓存。牌价要等外部接口时，这一次马上返回，不把最多 4 秒的超时加到打开上。"""

    async def slow(_now, _transport):
        await asyncio.sleep(5)
        raise fx.FxUnavailable("汇率暂时取不到")

    monkeypatch.setattr(fx, "_fetch", slow)
    started = time.monotonic()
    fx.schedule_refresh(NOW)
    assert fx.cached_quote(NOW) is None
    assert time.monotonic() - started < 0.5
    fx.invalidate_cache()
    await asyncio.sleep(0)


def test_personal_finance_folds_with_the_quote_and_mercari_is_untouched():
    personal = inspect.getsource(observatory._build_personal_finance)
    mercari = inspect.getsource(observatory._build_mercari_studio)
    assert "fold_to_jpy" in personal
    assert "await fx.latest_quote" not in personal and "await latest_quote" not in personal
    assert "fx_to_jpy" not in personal and "21.2" not in personal and "152.0" not in personal
    assert "latest_quote" not in mercari and "fold_to_jpy" not in mercari


async def test_search_hit_keeps_the_original_currency():
    class Conn:
        def __init__(self):
            self.sql = ""

        async def fetch(self, sql, *args):
            # c4d3d51 起「个人收支」速查还会查固定订阅表；这里只替流水那条查询给一行，别的表当空表
            if "FROM transactions" not in sql:
                return []
            self.sql = sql
            return [{
                "id": 7,
                "on_date": date(2026, 11, 12),
                "direction": "支出",
                "amount": 298,
                "currency": "cny",
                "category": "其他",
                "merchant": "企业微信认证",
                "note": "",
            }]

    conn = Conn()
    out = await cellar.search_cellar(conn, None, query="企业微信", kind="personal_finance")
    item = out["items"][0]
    assert item["amount"] == -298.0
    assert item["currency"] == "CNY"
    assert "currency" in conn.sql


async def test_in_flight_quote_is_dropped_when_the_cache_is_cleared(monkeypatch):
    """取数还没回来就清掉缓存时，这份结果不能再装回内存。

    只取消不等待的话，取数返回后仍会写缓存。后面的测试连着跑就读到它，单独重跑又是干净的。
    """
    gate = {"go": False}

    async def late(_now, _transport):
        while not gate["go"]:
            await asyncio.sleep(0)
        return _quote()

    monkeypatch.setattr(fx, "_fetch", late)
    pending = asyncio.create_task(fx.latest_quote(now=NOW, force=True, allow_stale=False))
    await asyncio.sleep(0)
    fx.invalidate_cache()
    gate["go"] = True
    with pytest.raises(fx.FxUnavailable):
        await pending
    assert fx.cached_quote(NOW) is None
    assert fx.cached_quote(NOW, allow_stale=True) is None
    await fx.settle_refresh()
