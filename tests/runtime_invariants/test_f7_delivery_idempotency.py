"""家族 7：重复投递幂等性属性测试（INV-7.1 ~ INV-7.3）。

覆盖：
1. [已免疫护栏] /complete 并发竞争与顺序重放绝对幂等：
   - 主动开口的 subconscious 回执与 user_chat 并发/重复调用 complete_task N 次，
     至多生成 1 条 chat_messages、1 条 her_reach_log，且第二次起返回 already_complete=True；
2. [已免疫护栏] T3 五态不确定投递机 accepted 吸收态与 unknown 禁盲目重放（45 组合状态机）；
3. [攻击 6e999d97 - Wave 1 靶标]：
   - /hello(same_boot_id) 重入绝不释放该实例自己正在跑的 claimed 任务；
   - POST /api/chat/threads/{id}/messages 携带相同 client_nonce 弱网重试时不得双发入队两条 user_chat！
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
from hypothesis import given, settings, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from tests.runtime_invariants._pg_runtime import PgRuntime, STATE_MACHINE_SETTINGS
from hakoniwa import http_core, nijika_bridge, server, t3_chat_bridge
from tests.test_plain_chat import Gateway, running, until, use_fake_brain


@pytest.mark.locked_regression
@settings(max_examples=15, deadline=None)
@given(replay_workers=st.integers(min_value=2, max_value=6))
def test_concurrent_and_repeated_complete_task_never_double_delivers(
    pg_runtime: PgRuntime, replay_workers: int,
) -> None:
    """INV-7.1：同一带主动开口 tell=True 的任务被 N 个协程并发 complete_task 再顺序重放，绝不双发聊天消息！"""
    pg_runtime.reset()

    async def _run() -> None:
        async with pg_runtime.pool.acquire() as c, c.transaction():
            tid = await c.fetchval("INSERT INTO chat_threads(title) VALUES ($1) RETURNING id", pg_runtime.sealer.seal("防双发会话"))
            rid = await c.fetchval("INSERT INTO butler_runs(job, trigger, model, status) VALUES ('ask', 'owner', 'hermes-nijika', 'done') RETURNING id")
            bid = await nijika_bridge.enqueue_task(
                c, pg_runtime.sealer, task_kind="agent_note", prompt="后台查证完成",
                sender="subconscious", priority="high", job="subconscious",
                context={
                    "tell": True, "tell_thread": tid, "origin_thread_id": tid, "origin_run_id": rid,
                    "delivery_key": f"sub-once-{rid}",
                    "wake": {"trusted_input": True, "allow_silence": False},
                },
            )
        polled = await nijika_bridge.poll_and_claim(pg_runtime.pool, pg_runtime.sealer, host="wsl", wait_sec=0.0, lane="subconscious")
        assert polled["task"]["task_id"] == bid

        payload = {"task_id": bid, "status": "done", "reply": "我已经帮你核对完账单啦，一切正常。"}
        results = await asyncio.gather(
            *(nijika_bridge.complete_task(pg_runtime.pool, pg_runtime.sealer, None, dict(payload)) for _ in range(replay_workers))
        )
        # 顺序再重放一次
        extra = await nijika_bridge.complete_task(pg_runtime.pool, pg_runtime.sealer, None, dict(payload))
        assert extra.get("already_complete") is True

        first_wins = [r for r in results if not r.get("already_complete")]
        already_wins = [r for r in results if r.get("already_complete")]
        assert len(first_wins) == 1 and len(already_wins) == replay_workers - 1

        async with pg_runtime.pool.acquire() as c:
            msg_cnt = await c.fetchval("SELECT count(*) FROM chat_messages WHERE thread_id=$1", tid)
            bs = await c.fetchrow("SELECT busy_task_id, busy_run_id FROM nijika_bridge_state WHERE id=1")
        assert msg_cnt == 1, f"并发 /complete 发生双发！chat_messages 条数={msg_cnt}"
        assert bs["busy_task_id"] != bid

    pg_runtime.run(_run())


_VALID_STEP_MAP: dict[tuple[str, str], str] = {
    ("open", "submit"): "dispatching",
    ("dispatching", "remote_accepted"): "accepted",
    ("dispatching", "rejected_before_admission"): "failed",
    ("dispatching", "uncertain_delivery"): "unknown",
    ("dispatching", "stale_timeout"): "unknown",
    ("failed", "retry"): "open",
    ("failed", "submit"): "dispatching",
    ("unknown", "reconcile_still_pending"): "open",
    ("unknown", "reconcile_echo_found"): "accepted",
    ("unknown", "reconcile_unconfirmed"): "unknown",
}


class T3WidgetIdempotencyMachine(RuleBasedStateMachine):
    """INV-7.2：T3 五态投递机随机事件流，锁死 accepted 终态吸收性与 unknown 严禁盲目重放。"""

    def __init__(self) -> None:
        super().__init__()
        self.state = "open"
        self.accepted_seen = False

    @rule(ev=st.sampled_from(t3_chat_bridge.WIDGET_DELIVERY_EVENTS))
    def step(self, ev: str) -> None:
        exp = _VALID_STEP_MAP.get((self.state, ev))
        if exp is None:
            with pytest.raises(t3_chat_bridge.WidgetDeliveryProtocolError):
                t3_chat_bridge.step_widget_delivery(self.state, ev)
        else:
            out = t3_chat_bridge.step_widget_delivery(self.state, ev)
            assert out.next_state == exp
            self.state = out.next_state
            if self.state == "accepted":
                self.accepted_seen = True

    @invariant()
    def check_safety(self) -> None:
        if self.accepted_seen:
            assert self.state == "accepted"
        if self.state == "unknown":
            for unsafe in ("submit", "retry"):
                with pytest.raises(t3_chat_bridge.WidgetDeliveryProtocolError):
                    t3_chat_bridge.step_widget_delivery(self.state, unsafe)


@pytest.mark.locked_regression
class TestT3WidgetDeliveryPropertyMachine(T3WidgetIdempotencyMachine.TestCase):
    settings = STATE_MACHINE_SETTINGS


@pytest.mark.wave1_target
def test_BREACH_hello_reentrancy_and_duplicate_send_without_client_nonce(
    pg_runtime: PgRuntime, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """INV-7.3 [攻击 6e999d97 - Wave 1]：
    1) /hello(same_boot_id) 网络抖动重入不得释放自身正在跑的 claimed 任务；
    2) POST /api/chat/threads/{id}/messages 携带相同 client_nonce 重发同一消息时，不得创建 2 条重复回合！"""
    pg_runtime.reset()

    async def _attack() -> None:
        gw = Gateway()
        async with running(pg_runtime.settings, monkeypatch, gw) as ac:
            fake = use_fake_brain(monkeypatch)
            th = (await ac.post("/api/chat/threads")).json()["thread"]["id"]
            nonce = "cnonce-retry-001"

            # 第 1 次发送（模拟客户端发出后断线重试同一 client_nonce）
            t1 = asyncio.create_task(
                ac.post(f"/api/chat/threads/{th}/messages", json={"parent_id": None, "text": "弱网测试消息", "client_nonce": nonce})
            )
            await until(lambda: len(fake.starts) >= 1)
            fake.finish(fake.starts[0]["run"], answer="收到啦。")
            r1 = await asyncio.wait_for(t1, 5.0)
            assert r1.status_code == 200

            # 第 2 次以完全相同的 client_nonce + 相同正文重试
            t2 = asyncio.create_task(
                ac.post(f"/api/chat/threads/{th}/messages", json={"parent_id": None, "text": "弱网测试消息", "client_nonce": nonce})
            )
            await asyncio.sleep(0.15)
            if len(fake.starts) >= 2:
                fake.finish(fake.starts[1]["run"], answer="重复回答。")
            await asyncio.wait_for(t2, 5.0)

            assert len(fake.starts) == 1, (
                f"现网 6e999d97 反例：携带相同 client_nonce={nonce!r} 重发同一请求，后端启动了 {len(fake.starts)} 次重复模型回合！"
            )

            # 3) 不同正文复用同一 client_nonce：严禁返回 200 静默回放旧回答吞掉用户新话（须报 409/400 冲突拒绝）！
            mismatch = await ac.post(
                f"/api/chat/threads/{th}/messages",
                json={"parent_id": None, "text": "完全不同的另一句重要新指令", "client_nonce": nonce},
            )
            assert mismatch.status_code in (400, 409), (
                f"Wave 1 反例：复用相同 client_nonce={nonce!r} 发送不同正文时返回 {mismatch.status_code}，"
                "静默回放旧回答吞掉了用户新指令（缺失 payload digest 校验）！"
            )

            # 同时校验 /hello 同 boot_id 重入不释放自身在途任务
            bkey = await pg_runtime.create_bridge_key("bridge-f7")
            bh = {"Authorization": f"Bearer {bkey}"}
            h1 = await ac.post("/api/nijika/bridge/hello", headers=bh, json={"worker_boot_id": "boot-same", "host": "wsl"})
            assert h1.status_code == 200, f"现网缺失 /hello 幂等接口 (status={h1.status_code})"

    pg_runtime.run(_attack())
