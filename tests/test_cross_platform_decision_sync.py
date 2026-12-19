"""跨平台决策同步回归测试（2026-11-26）：
1. 年轮「待用户」待办进入 30 分钟静默缓冲，若 30 分钟内在外部会话关闭则确定性消音，不叫醒虹夏、不发通知；
2. 30 分钟后仍未关闭的年轮待办在唤醒提示词中显式带 (nenrin_id=编号) 与 basis 绑定要求；
3. 虹夏发 inquire 提问卡不再向中台 / QQ 爱丽丝抄送单向副本，并支持显式 basis 与文本回退提取；
4. 双向自动销账：在箱庭 reply / decide（accept/reject）绑定了 basis 的卡片后，自动取代关闭年轮里的对应 next 待办，
   并向活跃 iOS 设备排队静默 APNs badge/reconcile 后台同步；反之年轮关闭时秒级作废卡片、清掉收件箱并排队静默同步。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

from hakoniwa import apns, confirm_cards, event_coalescer, events, follow, nijika_bridge, nijika_mcp
from hakoniwa.auth import Principal
from hakoniwa.nenrin import NenrinClient

from fakes import FakeNenrin
from test_butler import FakeLLM, TODAY, make_brain


def _change(fid: int, cat: str, project: str, text: str, *, kind: str = "created", by: str = "antigravity") -> dict:
    return {
        "kind": kind,
        "at": f"2026-11-26T09:{fid % 60:02d}:00+00:00",
        "fact": {"id": fid, "version": 1, "category": cat, "project": project, "text": text, "created_by": by},
    }


async def _online_env(pool, settings, fake_nenrin: FakeNenrin):
    brain, _ = await make_brain(pool, settings, FakeLLM(["ok"]))
    s = settings.model_copy(update={"nenrin_url": "http://nenrin.test", "nenrin_key": type(settings.nenrin_key)("nr_test")})
    nc = NenrinClient(s, transport=httpx.MockTransport(fake_nenrin.handler))
    brain.nenrin = nc
    env = events.Env(pool, brain.sealer, s, nc, brain, None, lambda: TODAY)
    async with pool.acquire() as c:
        await nijika_bridge.ensure_state_row(c)
        await c.execute("UPDATE nijika_bridge_state SET host='wsl-nijika', last_seen_at=now() WHERE id=1")
    return env, brain, nc


@pytest.mark.asyncio(loop_scope="session")
async def test_nenrin_waiting_user_uses_30m_grace_and_auto_cancels_when_closed_in_time(pool, clean, settings):
    fake = FakeNenrin()
    fake.changes = [_change(1, "verified", "箱庭", "bootstrap")]
    env, _, nc = await _online_env(pool, settings, fake)
    await events.pull_nenrin(env)

    # 外部会话写入「待用户」待办 ref
    fake.changes.append(_change(4491, "next", "箱庭", "待用户：导出推送密钥"))
    await events.pull_nenrin(env)
    await events.route_pending(env)

    async with pool.acquire() as c:
        # 1) 不再 0 秒直通唤醒虹夏，而是进 30 分钟缓冲队列
        assert await c.fetchval("SELECT count(*) FROM nijika_inbox WHERE sender='event_coalescer'") == 0
        sh = await c.fetchrow("SELECT disposition, dedupe_key, window_until, occurred_at FROM shield_events WHERE source='nenrin'")
        assert sh["disposition"] == "queued"
        assert sh["dedupe_key"] == "nenrin_next:4491"
        assert (sh["window_until"] - sh["occurred_at"]) == timedelta(minutes=30)

        # 20 分钟时还未到期
        res20 = await event_coalescer.flush_coalesced_queue(c, env.sealer, now=sh["occurred_at"] + timedelta(minutes=20))
        assert res20["flushed_count"] == 0

    # 2) 用户在电脑会话里当场解决并关闭了 ref
    fake.changes.append(_change(4491, "next", "箱庭", "待用户：导出推送密钥", kind="closed"))
    await events.pull_nenrin(env)
    await events.route_pending(env)

    async with pool.acquire() as c:
        # 排队事件与收件箱均被确定性取消/结案，35 分钟后也不会叫醒虹夏
        assert await c.fetchval("SELECT disposition FROM shield_events WHERE dedupe_key='nenrin_next:4491'") == "auto_fixed"
        assert await c.fetchval("SELECT status FROM events WHERE external_id LIKE 'created:4491:%'") == "done"
        res35 = await event_coalescer.flush_coalesced_queue(c, env.sealer, now=datetime.now(timezone.utc) + timedelta(minutes=40))
        assert res35["flushed_count"] == 0
        assert await c.fetchval("SELECT count(*) FROM nijika_inbox WHERE sender='event_coalescer'") == 0
    await nc.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_nenrin_waiting_user_after_30m_carries_nenrin_id_for_basis_binding(pool, clean, settings):
    fake = FakeNenrin()
    fake.changes = [_change(1, "verified", "箱庭", "bootstrap")]
    env, _, nc = await _online_env(pool, settings, fake)
    await events.pull_nenrin(env)

    fake.changes.append(_change(4468, "next", "卡牌套利与价格数据", "待用户：点一次橙联授权"))
    await events.pull_nenrin(env)
    await events.route_pending(env)

    async with pool.acquire() as c:
        flushed = await event_coalescer.flush_coalesced_queue(c, env.sealer, now=datetime.now(timezone.utc) + timedelta(minutes=35))
        assert flushed["flushed_count"] == 1
    task = (await nijika_bridge.poll_and_claim(pool, env.sealer, host="wsl-nijika", wait_sec=0, lane="bg"))["task"]
    assert "(nenrin_id=4468)" in task["prompt"]
    assert "basis=编号" in task["prompt"]
    await nc.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_inquire_no_longer_broadcasts_to_qq_and_bidirectional_sync_closes_nenrin_and_syncs_apns(pool, clean, settings):
    fake = FakeNenrin()
    fake.known_projects.add("箱庭")
    fake.nexts = [
        {"id": 4436, "version": 1, "project": "箱庭", "category": "next",
         "text": "待用户：自进化写代码时能不能看对话原文", "evidence_date": "2026-11-25", "source_kind": "agent_report"},
        {"id": 4501, "version": 2, "project": "箱庭", "category": "next",
         "text": "待用户：要不要开启自动归档", "evidence_date": "2026-11-26", "source_kind": "agent_report"},
    ]
    env, brain, nc = await _online_env(pool, settings, fake)

    class SpyLoop:
        s = SimpleNamespace(loop_source_key=SimpleNamespace(get_secret_value=lambda: "secret"))
        called = 0

        async def event(self, **kw):
            self.called += 1
            return {"routed": []}

        async def tell(self, *a, **kw):
            self.called += 1
            return {"card": 999}

    spy_loop = SpyLoop()
    brain.loop = spy_loop
    st = SimpleNamespace(pool=pool, sealer=brain.sealer, brain=brain, settings=env.settings)

    # 注册一个活跃 iOS 推送端点，验证跨端拍板后自动排队静默角标/通知同步
    async with pool.acquire() as c:
        await apns.register_endpoint(c, brain.sealer, installation_id="ios-test-1", token="a" * 64, token_kind="device")

    # 1) 虹夏发 inquire（显式传 basis=4436）：绝不再往中台/QQ 爱丽丝抄送
    who_nijika = Principal("key", "nijika", frozenset({"read", "write", "sealed", "nijika"}), via="mcp")
    res_inq = await nijika_mcp.nijika_action_op(
        st, who_nijika, op="inquire", key="ask:self-evolve", title="自进化写代码时，看不看你的对话原文",
        why="来自年轮 ref", options=[{"label": "可以看原文"}, {"label": "不给原文"}], basis=4436,
    )
    assert res_inq["ok"] is True
    assert "outside" not in res_inq
    assert spy_loop.called == 0

    # 2) 用户在箱庭回答该叩问卡 → 自动将回答以 user_decision 写回年轮并取代 ref
    owner = Principal("owner", "passkey:Mac", frozenset({"read", "write", "sealed"}), via="web")
    async with pool.acquire() as c:
        replied = await confirm_cards.reply(c, brain.env(), res_inq["item"], "可以看原文", owner)
    assert replied["basis"] == 4436
    assert replied["exec"]["nenrin_sync"]["closed_fact"] == 4436
    assert len(fake.writes) == 1
    w1 = fake.writes[0]
    assert w1["supersedes"] == 4436 and w1["expected_version"] == 1
    assert w1["category"] == "decision" and w1["source_kind"] == "user_decision" and w1["source_quote"] == "可以看原文"

    # 3) 虹夏发 suggest 没显式传 basis，但 why 里写了「年轮 ref」→ 自动回退提取 basis=4501；用户拒绝后自动结案年轮 ref（不伪造 user_decision）
    res_sug = await nijika_mcp.nijika_action_op(
        st, who_nijika, op="suggest", key="sug:auto-archive", kind="其他",
        title="开启自动归档", why="来源：年轮 ref", action={"type": "none"},
    )
    assert res_sug["ok"] is True
    async with pool.acquire() as c:
        rejected = await confirm_cards.decide(c, brain.env(), res_sug["item"], "reject", owner, reason="不重要")
    assert rejected["basis"] == 4501
    assert rejected["exec"]["nenrin_sync"]["closed_fact"] == 4501
    assert len(fake.writes) == 2
    w2 = fake.writes[1]
    assert w2["supersedes"] == 4501 and w2["expected_version"] == 2
    assert w2["category"] == "decision" and w2["source_kind"] == "agent_report" and "source_quote" not in w2

    # 4) 验证静默 APNs 后台同步已入箱（badge=0, sync="decide"）
    async with pool.acquire() as c:
        rows = await c.fetch("SELECT push_type, payload_json FROM push_deliveries WHERE push_type='background' ORDER BY id")
    assert len(rows) >= 2
    last_payload = rows[-1]["payload_json"]
    if isinstance(last_payload, str):
        import json
        last_payload = json.loads(last_payload)
    assert last_payload == {"aps": {"content-available": 1, "badge": 0}, "sync": "decide"}

    # 5) 反向验证：年轮外部关闭 ref 时，绑定 basis=4502 的卡片秒级作废并触发静默 APNs 同步
    async with pool.acquire() as c:
        iid3 = await confirm_cards.create(
            c, brain.sealer, run_id=None, key="sug:from-t3", mode="suggested", kind="其他",
            title="外部已定待办", why="", action={"type": "none"}, status="open", basis=4502,
        )
        took = await follow.take_changes(c, [_change(4502, "next", "箱庭", "外部已定待办", kind="closed")])
        assert took["expired"] == 1
        st3 = await c.fetchval("SELECT status FROM butler_items WHERE id=$1", iid3)
        assert st3 == "expired"
    await nc.aclose()
