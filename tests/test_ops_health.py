"""箱庭自身外部能力的故障信号：连续失败打开，成功关掉。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from hakoniwa import ops_health


NOW = datetime(2026, 11, 14, 8, 0, tzinfo=timezone.utc)


@pytest.mark.asyncio(loop_scope="session")
async def test_ops_health_opens_after_consecutive_fails_and_clears_on_ok(pool, clean):
    async with pool.acquire() as conn:
        first = await ops_health.record_fail(conn, "fx", "汇率暂时取不到", now=NOW)
        assert first["ok"] is False
        assert first["fails"] == 1
        assert first["open"] is False

        second = await ops_health.record_fail(
            conn, "fx", "汇率暂时取不到", now=NOW + timedelta(minutes=1)
        )
        assert second["fails"] == 2
        assert second["open"] is True
        assert second["open_since"]

        opened = await ops_health.list_open(conn)
        assert [r["key"] for r in opened] == ["fx"]
        assert opened[0]["label"] == "公开汇率"

        cleared = await ops_health.record_ok(
            conn, "fx", detail={"rate_date": "2026-11-13"}, now=NOW + timedelta(minutes=5)
        )
        assert cleared["ok"] is True
        assert cleared["fails"] == 0
        assert cleared["open"] is False
        assert await ops_health.list_open(conn) == []


@pytest.mark.asyncio(loop_scope="session")
async def test_fx_reports_fail_and_ok_into_ops_health(pool, clean, monkeypatch):
    from hakoniwa import fx
    import httpx

    fx.bind_pool(pool)
    fx.invalidate_cache()
    try:
        def boom(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(503)

        with pytest.raises(fx.FxUnavailable):
            await fx.latest_quote(
                now=NOW, transport=httpx.MockTransport(boom), allow_stale=False, force=True
            )
        async with pool.acquire() as conn:
            row = await ops_health.get(conn, "fx")
            assert row is not None
            assert row["ok"] is False
            assert row["fails"] >= 1

        def ok(request: httpx.Request) -> httpx.Response:
            assert "frankfurter.dev" in str(request.url)
            return httpx.Response(200, json={
                "amount": 1.0,
                "base": "EUR",
                "date": "2026-11-13",
                "rates": {"JPY": "176.83", "CNY": "7.3738", "TRY": "55.6667", "USD": "1.1052"},
            })

        quote = await fx.latest_quote(
            now=NOW + timedelta(minutes=20), transport=httpx.MockTransport(ok), force=True
        )
        assert quote.rates_to_jpy["CNY"] > 0
        assert "TRY" in quote.rates_to_jpy
        async with pool.acquire() as conn:
            row = await ops_health.get(conn, "fx")
            assert row["ok"] is True
            assert row["open"] is False
            stored = await conn.fetchval("SELECT value FROM settings WHERE key='fx.last_quote'")
            assert stored and "CNY" in stored
    finally:
        fx.bind_pool(None)
        fx.invalidate_cache()


@pytest.mark.asyncio(loop_scope="session")
async def test_llm_400_model_not_found_opens_ops_health_fault(pool, clean):
    import httpx
    from hakoniwa.brain import llm

    ops_health.bind_pool(pool)
    cfg = llm.Config("openai", "https://gw.test/v1", "sk-test", "dead-model", "", True)
    try:
        # 普通 400 参数错不记网关故障
        t_param = httpx.MockTransport(lambda _r: httpx.Response(400, text='{"error":{"message":"invalid temperature"}}'))
        with pytest.raises(llm.LLMError):
            await llm.LLM(cfg, transport=t_param, purpose="mail.extract").chat("dead-model", "s", [{"role": "user", "content": "x"}], [])
        async with pool.acquire() as conn:
            assert await ops_health.get(conn, "model") is None

        # 400 model_not_found / unknown provider 必须记故障，连错两次打开故障灯
        t_dead = httpx.MockTransport(
            lambda _r: httpx.Response(400, json={"error": {"message": "unknown provider for model dead-model", "code": "model_not_found"}})
        )
        for _ in range(2):
            with pytest.raises(llm.LLMError):
                await llm.LLM(cfg, transport=t_dead, purpose="mail.extract").chat("dead-model", "s", [{"role": "user", "content": "x"}], [])
        async with pool.acquire() as conn:
            row = await ops_health.get(conn, "model")
            assert row is not None and row["ok"] is False and row["open"] is True
            assert "model_not_found" in row["last_error"]
    finally:
        ops_health.bind_pool(None)


@pytest.mark.asyncio(loop_scope="session")
async def test_image_gateway_fault_reports_to_ops_health_but_moderation_does_not(pool, clean):
    import base64
    import httpx
    from hakoniwa import space_wallpaper

    ops_health.bind_pool(pool)
    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32).decode()
    try:
        # 单图内容拦截不算网关故障
        t_mod = httpx.MockTransport(lambda _r: httpx.Response(400, json={"error": {"code": "moderation_blocked", "message": "safety system"}}))
        with pytest.raises(space_wallpaper.WallpaperError):
            await space_wallpaper.generate_image(base_url="https://gw.test/v1", api_key="sk-img", model="gpt-image-2.6", prompt="x", size="1024x1024", transport=t_mod)
        async with pool.acquire() as conn:
            assert await ops_health.get(conn, "image") is None

        # 网关 524 / 429 连续两次打开 image 故障，和 model 独立不互相遮盖
        t_524 = httpx.MockTransport(lambda _r: httpx.Response(524, text="<html>timeout</html>"))
        for _ in range(2):
            with pytest.raises(space_wallpaper.WallpaperError):
                await space_wallpaper.generate_image(base_url="https://gw.test/v1", api_key="sk-img", model="gpt-image-2.6", prompt="x", size="1024x1024", transport=t_524)
        async with pool.acquire() as conn:
            row = await ops_health.get(conn, "image")
            assert row is not None and row["ok"] is False and row["open"] is True and row["label"] == "生图模型"

        # 成功后清掉 image 故障
        t_ok = httpx.MockTransport(lambda _r: httpx.Response(200, json={"data": [{"b64_json": png_b64}]}))
        await space_wallpaper.generate_image(base_url="https://gw.test/v1", api_key="sk-img", model="gpt-image-2.6", prompt="x", size="1024x1024", transport=t_ok)
        async with pool.acquire() as conn:
            row = await ops_health.get(conn, "image")
            assert row is not None and row["ok"] is True and row["open"] is False
    finally:
        ops_health.bind_pool(None)
