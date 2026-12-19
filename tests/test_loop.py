"""中台对接：离线连续两次才提醒、标了不提醒的不发、恢复再说一声、到期按档提醒，已发过的（含从年轮搬来的）不再发。"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from pydantic import SecretStr

from hakoniwa import loop
from hakoniwa.nenrin import NenrinClient

from fakes import FakeHub, FakeNenrin

KEY_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
TODAY = date(2026, 11, 6)


@pytest.mark.asyncio(loop_scope="session")
async def test_watch_alerts_once_skips_opted_out_and_reports_recovery(pool, clean, settings):
    hub, fake = FakeHub(), FakeNenrin()
    s = settings.model_copy(update={"loop_url": "http://hub.test", "loop_source_key": SecretStr("src"), "loop_channel_key": SecretStr("ch")})
    client = loop.LoopClient(s, transport=httpx.MockTransport(hub.handler))
    nen = NenrinClient(s, transport=httpx.MockTransport(fake.handler))
    state = {"nenrin.example.com": "down", "comfy.example.com": "down", "cpa.example.com": "up"}

    async def probe(values, **kw):
        return {v: {"state": state[v], "status": 502 if state[v] == "down" else 200} for v in values}

    # 从年轮搬来时已经发过 30 天那档的到期提醒
    async with pool.acquire() as c:
        await c.execute("INSERT INTO told(key) VALUES ($1)", loop.renew_key("ChatGPT Team", "2026-11-16", 30))
    t0 = datetime(2026, 11, 6, 3, 0, tzinfo=timezone.utc)
    first = await loop.watch_once(pool, client, nen, s, TODAY, probe=probe, now=t0)
    assert first == {"down": [], "recovered": [], "renew": []}  # 到期已经发过，离线才一次
    second = await loop.watch_once(pool, client, nen, s, TODAY, probe=probe, now=t0 + timedelta(minutes=10))
    assert second["down"] == ["nenrin.example.com"]
    told = hub.posts("/v1/tell")
    assert len(told) == 1 and "年轮 连不上" in told[0]["text"] and all(KEY_RE.match(b["key"]) for b in told)
    assert await loop.watch_once(pool, client, nen, s, TODAY, probe=probe, now=t0 + timedelta(minutes=20)) == {"down": [], "recovered": [], "renew": []}
    state["nenrin.example.com"] = "up"
    fourth = await loop.watch_once(pool, client, nen, s, TODAY, probe=probe, now=t0 + timedelta(minutes=40))
    assert fourth["recovered"] == ["nenrin.example.com"] and "约 40 分钟" in hub.posts("/v1/tell")[-1]["text"]
    seven = await loop.watch_once(pool, client, nen, s, date(2026, 11, 9), probe=probe, now=t0 + timedelta(days=3))
    assert seven["renew"] == ["ChatGPT Team"]  # 还有 7 天，进了下一档
    await client.aclose()
    await nen.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_cards_keep_newest_version(pool, clean):
    async with pool.acquire() as c:
        await loop.store_card(c, {"id": 7, "version": 2, "kind": "ask", "state": "decided", "title": "t", "text": "", "options": ["a"]})
        await loop.store_card(c, {"id": 7, "version": 1, "kind": "ask", "state": "open", "title": "t", "text": "", "options": ["a"]})
        assert await c.fetchval("SELECT state FROM loop_cards WHERE id=7") == "decided"


# ---------- 对外通知预算与可答式提问（2026-11-11 ACT-403） ----------

from fakes import ASK  # noqa: E402
from test_butler import FakeLLM, make_brain  # noqa: E402


def _client(settings, hub):
    s = settings.model_copy(update={"loop_url": "http://hub.test", "loop_source_key": SecretStr("src"), "loop_channel_key": SecretStr("ch")})
    return loop.LoopClient(s, transport=httpx.MockTransport(hub.handler))


async def _told_today(pool, tz="Asia/Tokyo") -> int:
    async with pool.acquire() as c:
        return await c.fetchval("SELECT count(*) FROM told WHERE (at AT TIME ZONE $1)::date = (now() AT TIME ZONE $1)::date", tz)


def test_which_notices_are_urgent():
    assert all(loop.is_urgent_key(k) for k in ("down-abc-202611100900", "up-abc-202611100900", "event-12", loop.renew_key("X", "2026-11-11", 1), loop.renew_key("X", "2026-11-10", 0)))
    assert not any(loop.is_urgent_key(k) for k in ("brief-morning-2026-11-10", "reach-2026-11-10", "inquire-ask-x-2026-11-10", loop.renew_key("X", "2026-11-16", 7), loop.renew_key("X", "2026-12-10", 30)))


@pytest.mark.asyncio(loop_scope="session")
async def test_daily_budget_stops_noise_but_keeps_room_for_urgent_and_never_exceeds_eight(pool, clean, settings):
    hub = FakeHub()
    client = _client(settings, hub)
    sent = [await loop.notify_once(pool, client, f"brief-x-{i}", f"第 {i} 条") for i in range(8)]
    assert [bool(x) for x in sent] == [True] * (loop.TOLD_DAILY_BUDGET - loop.URGENT_RESERVE) + [False] * (8 - (loop.TOLD_DAILY_BUDGET - loop.URGENT_RESERVE))   # 不要紧的只能用前 5 条
    assert len(hub.posts("/v1/tell")) == 5 and await _told_today(pool) == 5
    for i in range(6):   # event- 紧急通知占用预留的 3 条直到 8 条封顶
        await loop.notify_once(pool, client, f"event-svc{i}-202611100900", f"紧急事件 {i}")
    assert len(hub.posts("/v1/tell")) == 8 and await _told_today(pool) == 8
    async with pool.acquire() as c:
        day = await c.fetchval("SELECT to_char(now() AT TIME ZONE 'Asia/Tokyo', 'YYYYMMDD')")
        assert int(await c.fetchval("SELECT value FROM settings WHERE key=$1", f"told.suppressed.{day}")) == 3 + 3     # 压下了多少，看得见
    assert await loop.notify_once(pool, client, "brief-x-0", "同一条重复") is None   # 记过的仍然不重发
    await client.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_unit_failure_alert_goes_out_even_when_the_daily_budget_is_used_up(pool, clean, settings):
    # 2026-11-15 / 2026-11-23：8 条额度用满后，systemd 单元失败和服务离线/恢复告警（down-/up-）绝不能被日常额度吞掉。
    from hakoniwa.cli import alert_key
    hub = FakeHub()
    client = _client(settings, hub)
    for i in range(loop.TOLD_DAILY_BUDGET):
        await loop.notify_once(pool, client, f"event-fill-{i}-202611150900", f"事件 {i}")
    assert await _told_today(pool) == loop.TOLD_DAILY_BUDGET
    assert await loop.notify_once(pool, client, "event-late-202611151500", "额度满了，普通 event 照样压") is None
    assert await loop.notify_once(pool, client, "down-late-202611151500", "服务掉线不受 8 条额度拦截")
    assert await loop.notify_once(pool, client, "up-late-202611151500", "服务恢复不受 8 条额度拦截")
    key = alert_key("s10-phone-guard.service", date.today())
    assert loop.is_urgent_key(key)
    assert await loop.notify_once(pool, client, key, "箱庭：systemd 单元 s10-phone-guard.service 执行失败")
    assert len(hub.posts("/v1/tell")) == loop.TOLD_DAILY_BUDGET + 3
    assert await loop.notify_once(pool, client, key, "同一个单元同一天") is None   # 一天仍只提醒一次
    await client.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_a_failed_send_does_not_use_up_budget_or_block_the_retry(pool, clean, settings):
    hub = FakeHub()
    client = _client(settings, hub)
    down = {"on": True}
    real = hub.handler

    async def flaky(req):
        if down["on"] and req.url.path == "/v1/tell":
            return httpx.Response(503, json={"error": "中台忙"})
        return await real(req)
    client = loop.LoopClient(client.s, transport=httpx.MockTransport(flaky))
    with pytest.raises(loop.LoopError):
        await loop.notify_once(pool, client, "reach-2026-11-10", "开场白")
    assert await _told_today(pool) == 0
    down["on"] = False
    assert await loop.notify_once(pool, client, "reach-2026-11-10", "开场白")
    assert await _told_today(pool) == 1
    await client.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_ask_once_opens_an_answerable_card_through_a_rule_or_falls_back_to_a_numbered_notice(pool, clean, settings):
    hub = FakeHub()                      # 默认有规则接事件
    client = _client(settings, hub)
    r = await loop.ask_once(pool, client, "inquire-ask:m2-2026-11-10", "煤炉两件商品枚数标错，要改吗", "枚数和标题不一致", ["改成三张组", "先不动"])
    assert r["mode"] == "ask" and r["routed"] == ["管家派活"]
    [ev] = hub.posts("/v1/events")
    assert ev["type"] == "inquire.ask" and loop.HUB_KEY_RE.match(ev["id"]) and json.loads(ev["detail"])["options"] == ["改成三张组", "先不动"]
    assert hub.posts("/v1/tell") == []   # 开的是可答的卡，不是单向提醒
    assert await loop.ask_once(pool, client, "inquire-ask:m2-2026-11-10", "x", "", []) is None   # 同一个问题一天一次

    hub.rules = []                       # 没有规则接：退回成带编号选项的提醒，至少 QQ 里看得见问什么
    r = await loop.ask_once(pool, client, "inquire-ask:m3-2026-11-10", "日语口语近 30 天没有记录", "想知道有没有练", ["练了没记", "没练"])
    assert r["mode"] == "notice"
    [told] = hub.posts("/v1/tell")
    assert "【虹夏问你】日语口语近 30 天没有记录" in told["text"] and "1. 练了没记" in told["text"] and "2. 没练" in told["text"] and "回编号" in told["text"]
    await client.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_archive_noise_closes_old_open_notices_only(pool, clean):
    async with pool.acquire() as c:
        for cid, kind, state, age in ((1, "notice", "open", 5), (2, "notice", "open", 1), (3, "ask", "open", 9), (4, "notice", "closed", 9)):
            await c.execute("INSERT INTO loop_cards(id, version, kind, state, title, received_at) VALUES ($1, 1, $2, $3, 't', now() - make_interval(days => $4))", cid, kind, state, age)
    assert await loop.archive_noise(pool, days=3) == 1
    assert await loop.archive_noise(pool, days=3) == 0   # 幂等
    async with pool.acquire() as c:
        assert {r["id"]: r["state"] for r in await c.fetch("SELECT id, state FROM loop_cards")} == {1: "closed", 2: "open", 3: "open", 4: "closed"}


@pytest.mark.asyncio(loop_scope="session")
async def test_watch_once_silences_exact_quiet_host_clears_watch_state_and_keeps_peers_alerting(pool, clean, settings):
    graph = [
        {
            "id": 101,
            "name": "moss-asr",
            "type": "service",
            "cur": {
                "service.endpoint": [
                    {"value": ep, "entity": None, "entity_id": None, "entity_type": None,
                     "scope": "", "fact_id": 1, "evidence_date": "2026-12-04", "others": []}
                    for ep in ("asr.example.com", "asr.example.com/healthz", "127.0.0.1:7998")
                ],
            },
        },
        {
            "id": 102,
            "name": "箱庭",
            "type": "service",
            "cur": {
                "service.endpoint": [
                    {"value": ep, "entity": None, "entity_id": None, "entity_type": None,
                     "scope": "", "fact_id": 2, "evidence_date": "2026-12-04", "others": []}
                    for ep in ("hakoniwa.example.com", "sub.asr.example.com")
                ],
            },
        },
    ]
    hub, fake = FakeHub(), FakeNenrin(graph=graph)
    s = settings.model_copy(update={
        "loop_url": "http://hub.test",
        "loop_source_key": SecretStr("src"),
        "loop_channel_key": SecretStr("ch"),
        "watch_quiet_hosts": "asr.example.com",
    })
    client = loop.LoopClient(s, transport=httpx.MockTransport(hub.handler))
    nen = NenrinClient(s, transport=httpx.MockTransport(fake.handler))
    probed: list[list[str]] = []

    async def probe(values, **_kw):
        probed.append(list(values))
        return {
            v: ({"state": "skip"} if v == "127.0.0.1:7998" else {"state": "down", "status": 530})
            for v in values
        }

    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO watch_state(key, fails, since, card_id) VALUES "
            "('asr.example.com', 18, now(), 321), ('asr.example.com/healthz', 5, now(), -2)"
        )

    t0 = datetime(2026, 12, 4, 0, 0, tzinfo=timezone.utc)
    first = await loop.watch_once(pool, client, nen, s, TODAY, probe=probe, now=t0)
    second = await loop.watch_once(pool, client, nen, s, TODAY, probe=probe, now=t0 + timedelta(minutes=10))

    assert first["down"] == []
    assert sorted(second["down"]) == ["hakoniwa.example.com", "sub.asr.example.com"]
    assert all("asr.example.com" not in batch and "asr.example.com/healthz" not in batch for batch in probed)
    assert all("127.0.0.1:7998" in batch for batch in probed)

    async with pool.acquire() as c:
        keys = {r["key"] for r in await c.fetch("SELECT key FROM watch_state")}
    assert "asr.example.com" not in keys and "asr.example.com/healthz" not in keys
    assert keys == {"hakoniwa.example.com", "sub.asr.example.com"}

    await client.aclose()
    await nen.aclose()
