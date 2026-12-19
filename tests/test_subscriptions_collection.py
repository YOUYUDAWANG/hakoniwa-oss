"""固定订阅进虹夏能用的集合（2026-11-15 体验审查回归）。

用户当面说「每个月固定订阅还有谷歌的 20X Ultra 每个月 28 号付费 一个月是 420 人民币」：
她查 subscriptions 报「没有这个集合」，只记了日程，又给了一张写年轮的确认卡、说「点完就能并进个人账」，
实际点了经济页「个人固定订阅」也不会变；速查搜「订阅」也搜不到 Google One。"""

from __future__ import annotations

from datetime import date

import httpx
import pytest

from hakoniwa import cellar, domains, observatory
from hakoniwa import card_actions as actions
from hakoniwa.nenrin import NenrinClient
from hakoniwa.seal import Sealer

from fakes import FakeNenrin

TODAY = date(2026, 11, 15)
SAID = {"type": "add", "collection": "subscriptions",
        "data": {"service": "谷歌 20X Ultra", "amount": 420, "currency": "CNY", "period": "month", "next_renewal": "2026-11-28"}}


def test_model_guesses_resolve_to_the_subscription_table():
    for name in ("subscriptions", "订阅", "manual_subscriptions"):
        assert domains.get_collection(name).name == "manual_subscriptions"
    for guess in ("schedule", "schedules", "calendar_events", "日程"):   # 她猜过的集合名：给出该用哪个工具，不只是报「没有」
        with pytest.raises(domains.Invalid, match="calendar"):
            domains.get_collection(guess)


def test_user_said_subscription_can_be_recorded_directly():
    a = actions.parse(SAID)
    assert a["collection"] == "manual_subscriptions"
    assert actions.direct_allowed(a, said=True) is None
    assert actions.direct_allowed(a, said=False) is None   # 2026-11-23 Wave B 解绑：自带 undo 的本地集合增改不再设墙


def test_currency_is_required_so_it_never_silently_becomes_usd():
    bad = {**SAID["data"]}
    bad.pop("currency")
    with pytest.raises(domains.Invalid, match="币种"):
        domains._prepare(domains.get_collection("subscriptions"), bad, Sealer(""), partial=False)


@pytest.mark.asyncio(loop_scope="session")
async def test_recorded_subscription_shows_on_economy_page_search_and_can_be_undone(pool, clean, settings):
    seal = Sealer(settings.seal_key.get_secret_value())
    env = actions.Env(sealer=seal, nenrin=NenrinClient(settings, transport=httpx.MockTransport(FakeNenrin().handler)), loop=None, today=TODAY)
    async with pool.acquire() as c:
        msg, undo, done = await actions.execute(c, env, actions.parse(SAID), actions.BUTLER, ref="t", said=True)
        assert done["state"] == "done" and "固定订阅" in msg

        pf = await observatory._build_personal_finance(c, seal, TODAY, quote=None)
        subs = [s for s in pf["subscriptions"] if s["service"] == "谷歌 20X Ultra"]
        assert subs and subs[0]["currency"] == "CNY" and float(subs[0]["amount"]) == 420.0

        found = await cellar.search_cellar(c, seal, query="订阅")
        hit = [it for it in found["items"] if it["kind"] == "subscription"]
        assert hit and hit[0]["title"].startswith("谷歌 20X Ultra") and "下次 11/28" in hit[0]["subtitle"]
        sheet = await cellar.get_cellar_sheet(c, seal, kind="subscription", ident=hit[0]["id"])
        assert sheet and sheet["title"] == "谷歌 20X Ultra"

        await actions.undo(c, env, undo)
        assert await c.fetchval("SELECT count(*) FROM manual_subscriptions WHERE service = '谷歌 20X Ultra'") == 0
