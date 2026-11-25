"""计划阶段 4.4：她在自己的浏览器里碰到要他登录的网站。

她建一张卡（action.type=login_help），按钮固定：「去她的屏幕登录」（点了打开 #/space/screen 接手）和「先不登」。
他点了去登录，箱庭记一笔；他在屏幕上点「交还」时，三小时内记过的就交给她一条「他登好了，接着做……」。箱庭不经手密码。
"""

from __future__ import annotations

from datetime import date

import pytest

from fakes import FakeNenrin
from hakoniwa import nijika_screen
from hakoniwa.auth import Principal
from types import SimpleNamespace
from hakoniwa import card_actions as actions, confirm_cards as items, nijika_mcp
from hakoniwa.seal import Sealer

from test_nijika_screen import FakeHermes, running

OWNER = Principal("owner", "test", frozenset({"read", "write", "sealed"}), via="dev")
TODAY = date(2026, 11, 16)


def _env(settings) -> actions.Env:
    return actions.Env(sealer=Sealer(settings.seal_key.get_secret_value()), nenrin=FakeNenrin(), loop=None, today=TODAY)


def test_parse_and_it_is_always_a_card():
    a = actions.parse({"type": "login_help", "site": "煤炉", "resume": "把今天的新订单列给他"})
    assert a == {"type": "login_help", "site": "煤炉", "resume": "把今天的新订单列给他"}
    # 合法第三方网站即使 resume 提及后续存云盘，也不误拦
    a2 = actions.parse({"type": "login_help", "site": "煤炉", "resume": "登好后把导出结果存到 Google Drive"})
    assert a2["site"] == "煤炉"
    with pytest.raises(actions.ActionError, match="resume"):
        actions.parse({"type": "login_help", "site": "煤炉"})
    # 回归（2026-11-24）：Gmail / Google Drive / 箱庭设置 OAuth 重连严禁走 login_help（不得推去 agent_host_15 桌面）
    for bad in (
        {"type": "login_help", "site": "箱庭设置 → 邮箱 → cy.liu.ryu@example.com → 重新连接", "resume": "重连后查信"},
        {"type": "login_help", "site": "Gmail", "resume": "重新授权"},
        {"type": "login_help", "site": "Google Drive", "resume": "授权访问网盘"},
        {"type": "login_help", "site": "某个页面", "resume": "在自己的浏览器里完成 Google 授权后查信"},
    ):
        with pytest.raises(actions.ActionError, match="action=\\{'type': 'none'\\}"):
            actions.parse(bad)
    assert "suggest" in actions.direct_allowed(a, said=True)        # 当面说的也不能直接「做」：要他点


@pytest.mark.asyncio(loop_scope="session")
async def test_card_then_hand_back_wakes_her_up(pool, clean, settings, monkeypatch):
    env = _env(settings)
    st = SimpleNamespace(pool=pool, sealer=env.sealer, settings=settings.model_copy(update={"origin": "https://alife.example.org"}), brain=SimpleNamespace(env=lambda: env))
    out = await nijika_mcp._mcp_suggest(st, key="login:mercari", kind="提醒", title="煤炉要你登录一下",
                                        action={"type": "login_help", "site": "煤炉", "resume": "把今天的新订单列给他"},
                                        options=[{"label": "别的按钮", "does": "accept"}])
    assert out["ok"], out
    async with pool.acquire() as c:
        card = await items.get(c, env.sealer, out["item"], TODAY)
    assert [(o["label"], o["does"]) for o in card["options"]] == [("去她的屏幕登录", "accept"), ("先不登", "reject")]   # 按钮固定
    assert card["options"][0]["url"] == "https://alife.example.org/#/space/screen" and card["options"][0]["recommended"]

    async with pool.acquire() as c:
        decided = await items.decide(c, env, out["item"], "accept", OWNER)
        assert decided["status"] == "accepted"
        assert await c.fetchval("SELECT count(*) FROM settings WHERE key=$1", nijika_screen.LOGIN_WAIT_KEY) == 1

    async with FakeHermes() as h, running(settings, monkeypatch, url=h.url) as ac:
        vid = (await ac.post("/api/nijika/screen/observe", json={})).json()["viewer_id"]
        assert (await ac.post("/api/nijika/screen/take", json={"viewer_id": vid})).status_code == 200
        back = await ac.post("/api/nijika/screen/release", json={"viewer_id": vid})
        assert back.status_code == 200 and back.json()["resumed"] is True
        again = await ac.post("/api/nijika/screen/take", json={"viewer_id": vid})
        assert again.status_code == 200
        assert "resumed" not in (await ac.post("/api/nijika/screen/release", json={"viewer_id": vid})).json()   # 只叫一次

    async with pool.acquire() as c:
        rows = await c.fetch("SELECT content FROM nijika_inbox WHERE task_kind='agent_note'")
        assert len(rows) == 1
        prompt = env.sealer.open(rows[0]["content"])
        assert "【他登好了】" in prompt and "煤炉" in prompt and "把今天的新订单列给他" in prompt
        assert await c.fetchval("SELECT count(*) FROM settings WHERE key=$1", nijika_screen.LOGIN_WAIT_KEY) == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_old_login_wait_does_not_wake_her(pool, clean, settings):
    env = _env(settings)
    async with pool.acquire() as c:
        await nijika_screen.wait_for_login(c, "煤炉", "列订单")
        await c.execute("UPDATE settings SET updated_at = now() - interval '4 hours' WHERE key=$1", nijika_screen.LOGIN_WAIT_KEY)
        assert await nijika_screen.resume_after_login(c, env.sealer) is None
        assert await c.fetchval("SELECT count(*) FROM settings WHERE key=$1", nijika_screen.LOGIN_WAIT_KEY) == 0
        assert await c.fetchval("SELECT count(*) FROM nijika_inbox") == 0

