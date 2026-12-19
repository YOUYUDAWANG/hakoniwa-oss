"""运行上的故障先交给虹夏，不直接推给本人。

防的失败方式（2026-11-17：一周里经中台发给本人的 123 张卡片，有 46 张是「连续 10 次没跑成」的报错原文，12 张是服务探测抖动）：
- 派出去的活没跑成的报错原文、服务短暂连不上，又被当场推到本人的手机和聊天里；
- 反过来，真拖久了的故障没人告诉本人；
- 给本人的话里又让他自己去翻日志。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from pydantic import SecretStr

from fakes import FakeHub, FakeNenrin
from hakoniwa import cli, events, loop
from hakoniwa.nenrin import NenrinClient
from hakoniwa.seal import Sealer

TODAY = date(2026, 11, 6)


def _client(settings, hub):
    s = settings.model_copy(update={"loop_url": "http://hub.test", "loop_source_key": SecretStr("src"), "loop_channel_key": SecretStr("ch")})
    return s, loop.LoopClient(s, transport=httpx.MockTransport(hub.handler))


def test_only_notices_from_a_run_are_hers():
    stopped = {"id": 191, "version": 1, "kind": "notice", "state": "open", "rule": "能力表 · 独立发布仓合并撤回清理",
               "title": "能力表 · 独立发布仓合并撤回清理", "text": "连续 10 次自动处理没跑完（卡在：退出码 1：…），不再自动重试。"}
    assert loop.is_run_notice(stopped) is True
    assert loop.is_run_notice({**stopped, "kind": "ask"}) is False          # 要本人回答的提问照常给本人
    assert loop.is_run_notice({**stopped, "rule": None}) is False           # 箱庭自己发的提醒（到期、每日等你的事）没有规则名
    assert loop.is_run_notice({**stopped, "rule": ""}) is False
    assert loop.is_run_notice({**stopped, "state": "closed"}) is False      # 已经结案的那一版、生来结案的完成说明：不再交一遍


def test_unit_failure_words_do_not_send_the_owner_to_the_logs():
    text = cli.unit_failed_text("hakoniwa-backup.service")
    assert "journalctl" not in text and "systemd" not in text
    assert "hakoniwa-backup" in text and "虹夏" in text and "连着两天" in text


@pytest.mark.asyncio(loop_scope="session")
async def test_owner_hears_about_a_failed_unit_only_when_it_failed_yesterday_too(pool, clean, settings):
    """防的失败方式：后台任务失败一次就发给本人（多半是抖动，或她当天就修好了）；反过来，连着坏了两天他还不知道。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    unit, today_ = "hakoniwa-backup.service", date(2026, 11, 18)

    async def failed_on(c, day: date) -> None:
        await events.ingest(c, sealer, source="ops", kind="unit-failed", external_id=f"{unit}-{day.isoformat()}",
                            title=f"后台任务失败 · {unit}", urgency="normal", actor="alert-unit", payload={"unit": unit, "log": ""})

    async with pool.acquire() as c:
        assert await cli.unit_failed_yesterday(c, unit, today_) is False              # 头一回失败：只交给她
        await failed_on(c, today_ - timedelta(days=2))
        assert await cli.unit_failed_yesterday(c, unit, today_) is False              # 前天失败过、昨天好的：不算连着
        await failed_on(c, today_)
        assert await cli.unit_failed_yesterday(c, unit, today_) is False              # 今天这一条自己不算
        await failed_on(c, today_ - timedelta(days=1))
        assert await cli.unit_failed_yesterday(c, unit, today_) is True               # 昨天也失败：告诉本人
        assert await cli.unit_failed_yesterday(c, "hakoniwa-mail.service", today_) is False   # 别的单元不受影响
        # 改规则以前只有提醒、没有事件：昨天发过提醒也算昨天失败过
        other = "hakoniwa-voice.service"
        await c.execute("INSERT INTO told(key) VALUES ($1)", cli.alert_key(other, today_ - timedelta(days=1)))
        assert await cli.unit_failed_yesterday(c, other, today_) is True


@pytest.mark.asyncio(loop_scope="session")
async def test_a_stopped_run_becomes_her_event_and_the_hub_card_is_closed(pool, clean, settings):
    hub = FakeHub()
    s, client = _client(settings, hub)
    sealer = Sealer(settings.seal_key.get_secret_value())
    card = {"id": 191, "version": 1, "kind": "notice", "state": "open", "rule": "能力表 · 独立副本写代码",
            "title": "能力表 · 独立副本写代码", "text": "连续 10 次自动处理没跑完（卡在：退出码 1：没跑成：未知项目 AstrBot），不再自动重试。"}
    try:
        async with pool.acquire() as c:
            await loop.store_card(c, card)
        assert await loop.take_over_run_notice(pool, client, sealer, card) is True
        assert await loop.take_over_run_notice(pool, client, sealer, card) is False     # 同一张卡只交一次
        answered = [b for m, p, b in hub.calls if p == "/v1/cards/191/answer"]
        assert answered and answered[0]["by"] == "虹夏"
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT state FROM loop_cards WHERE id=191") == "closed"
            assert await c.fetchval("SELECT count(*) FROM events WHERE source='loop' AND kind='run-notice'") == 1

        # 落地：进她的收件箱，不推手机、不进中台
        env = events.Env(pool, sealer, s, None, None, client, lambda: TODAY)
        stats = await events.route_pending(env)
        assert stats["inbox"] == 1 and stats["notified"] == 0
        assert hub.posts("/v1/tell") == []
        async with pool.acquire() as c:
            row = await c.fetchrow("SELECT status, urgency FROM events WHERE source='loop'")
        assert (row["status"], row["urgency"]) == ("inbox", "normal")
    finally:
        await client.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_a_blip_goes_to_her_and_only_a_long_outage_reaches_the_owner(pool, clean, settings):
    hub, fake = FakeHub(), FakeNenrin()
    s, client = _client(settings, hub)
    nen = NenrinClient(s, transport=httpx.MockTransport(fake.handler))
    sealer = Sealer(settings.seal_key.get_secret_value())
    down: set[str] = set()      # 现在连不上的；"*" 表示全部
    seen: set[str] = set()      # 假年轮里登记的全部地址

    async def probe(values, **kw):
        seen.update(values)
        return {v: {"state": "down", "status": 502} if ("*" in down or v in down) else {"state": "up", "status": 200} for v in values}

    async def events_of(kind: str) -> int:
        async with pool.acquire() as c:
            return await c.fetchval("SELECT count(*) FROM events WHERE source='watch' AND kind=$1", kind)

    async def run(at: datetime) -> dict:
        return await loop.watch_once(pool, client, nen, s, TODAY, probe=probe, now=at, sealer=sealer)

    def down_tells() -> list[dict]:
        return [b for b in hub.posts("/v1/tell") if "连不上" in b["text"] or "恢复了" in b["text"]]

    t0 = datetime(2026, 11, 6, 3, 0, tzinfo=timezone.utc)
    try:
        # 全部抖了 20 分钟：要提醒的那个只交给她（标了不提醒的照旧不管），本人一句都没收到；恢复也只告诉她
        down.add("*")
        await run(t0)
        second = await run(t0 + timedelta(minutes=10))
        handed = second["handed"]
        assert handed and second["down"] == []
        target = sorted(handed)[0]
        assert "comfy.example.com" not in seen and "comfy.example.com" not in handed  # 标了不提醒的不在后台反复探，也不会交出去
        down.clear()
        third = await run(t0 + timedelta(minutes=20))
        assert third["recovered"] == [] and down_tells() == []
        assert await events_of("down") == len(handed) and await events_of("up") == len(handed)

        # 真坏了：先交给她；连着两小时没好才告诉本人，只说一次；恢复了再说一声
        down.add(target)
        t1 = t0 + timedelta(hours=5)
        await run(t1)
        await run(t1 + timedelta(minutes=10))
        await run(t1 + timedelta(minutes=110))
        assert down_tells() == []                                   # 还不到两小时
        long = await run(t1 + timedelta(minutes=130))
        assert long["down"] == [target] and len(down_tells()) == 1
        await run(t1 + timedelta(minutes=140))
        assert len(down_tells()) == 1
        down.clear()
        back = await run(t1 + timedelta(minutes=150))
        assert back["recovered"] == [target] and "恢复了" in down_tells()[-1]["text"]
    finally:
        await client.aclose()
        await nen.aclose()
