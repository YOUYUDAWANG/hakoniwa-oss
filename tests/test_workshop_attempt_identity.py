"""Read-only recall of failed start attempts, with no device and no synthetic business claims."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import commission_recall, t3_chat_bridge, workshop_recall, workshop_state
from hakoniwa.seal import Sealer
from test_workshop_origin_recall import _owner

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.fixture
def isolated_lookup(monkeypatch):
    from hakoniwa import workshop_kettu
    def deny(*args, **kwargs):
        pytest.fail("read-only progress lookup contacted an executor")
    monkeypatch.setattr(workshop_kettu, "rpc_call", deny)


async def _start(st, tid, qid, token):
    assert await t3_chat_bridge.reserve_start_receipt(
        st, qid, token, "dev", "合成", "同名委托", watch={"origin": "chat", "tell_thread": tid}) is None


async def _read(c, st, tid, current, origin=0, query=""):
    async with c.transaction(readonly=True):
        return await commission_recall.read(c, st.sealer, thread_id=tid, current_message_id=current,
                                            origin_message_id=origin, query=query)


async def test_failed_attempt_keeps_its_own_source_not_another_same_title(pool, clean, settings, isolated_lookup):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()))
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        other = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        first, _, q1 = await _owner(c, st, tid, "同名委托：甲稿")
        second, _, q2 = await _owner(c, st, tid, "同名委托：乙稿")
        current, _, _ = await _owner(c, st, tid, "上次后来呢")
        foreign, _, _ = await _owner(c, st, other, "查进度")
        await _start(st, tid, q1, "failed")
        await t3_chat_bridge.record_start_receipt(st, q1, "failed", {"outcome": "failed"})
        reconcile = AsyncMock()
        assert await t3_chat_bridge.inspect_start_receipts(st, reconcile_start=reconcile) == 1
        reconcile.assert_not_called()
        await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE job='start_receipt'")
        await workshop_state.register_nijika_watch(st, env_id="dev", thread_id="bound", title="同名委托",
                                               tell_thread=tid, owner_task_id=q2, sent="started")
        both = await _read(c, st, tid, current, query="同名委托")
        assert both["match"] == "ambiguous"
        assert {i["origin_message_id"] for i in both["choices"]} == {first, second}
        got = await _read(c, st, tid, current, first)
        assert got["match"] == "unique" and got["status"] == "launch_failed"
        assert not got["origin"].get("workshop_thread_id") and not got["artifacts"]
        assert not got.get("delivery_message_id") and not got["release_verified"]
        assert (await _read(c, st, tid, current, second))["origin"]["workshop_thread_id"] == "bound"
        assert (await _read(c, st, other, foreign, first))["match"] == "not_found"
        await c.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true') WHERE id=$1", q1)
        assert (await _read(c, st, tid, current, first))["match"] == "not_found"
        assert not (await workshop_recall.read_candidate(c, st.sealer, got["origin"], thread_id=tid))["ok"]


async def test_late_start_failure_cannot_revert_amended_stopped_work(pool, clean, settings, isolated_lookup):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()))
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        first, _, q1 = await _owner(c, st, tid, "初稿")
        edit, _, q2 = await _owner(c, st, tid, "改为夜景")
        current, _, _ = await _owner(c, st, tid, "后来呢")
        await _start(st, tid, q1, "original-launch")
        await t3_chat_bridge.record_start_receipt(st, q1, "original-launch", {"thread_id": "bound"})
        assert await t3_chat_bridge.register_start_watch(
            st, q1, "original-launch", env_id="dev", thread_id="bound",
            tell_thread=tid, origin="chat", title="同名委托")
        await workshop_state.register_nijika_watch(st, env_id="dev", thread_id="bound", title="同名委托",
                                              tell_thread=tid, owner_task_id=q2, sent="steered")
        await workshop_state.sync_after_t3_interrupt(st, env_id="dev", thread_id="bound")
        await t3_chat_bridge.record_start_receipt(st, q1, "original-launch", {"outcome": "failed"})
        for origin in (first, edit):
            got = await _read(c, st, tid, current, origin)
            assert got["match"] == "unique" and got["status"] == "stop_requested"
            assert got["origin"]["latest_message_id"] == edit and not got["artifacts"]
        await c.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true') WHERE id=$1", q2)
        assert (await _read(c, st, tid, current, first))["match"] == "not_found"


async def test_recovered_start_does_not_keep_a_false_second_commission(pool, clean, settings, isolated_lookup):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()))
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        first, _, q1 = await _owner(c, st, tid, "还原合成原稿")
        current, _, _ = await _owner(c, st, tid, "后来呢")
        await _start(st, tid, q1, "original-launch")
        await t3_chat_bridge.record_start_receipt(st, q1, "original-launch", {"outcome": "failed"})
        before = await _read(c, st, tid, current, first)
        assert before["match"] == "unique" and before["status"] == "launch_failed"
        await t3_chat_bridge.record_start_receipt(st, q1, "original-launch", {"thread_id": "bound"})
        # A late verified thread binding disproves an unbound failure, but
        # neither the binding nor watch registration proves execution.
        bound = await _read(c, st, tid, current, first)
        assert await t3_chat_bridge.register_start_watch(
            st, q1, "original-launch", env_id="dev", thread_id="bound",
            tell_thread=tid, origin="chat", title="同名委托")
        watching = await _read(c, st, tid, current, first)
        for interim in (bound, watching):
            assert interim["status"] == "unconfirmed" and interim["origin"]["workshop_thread_id"] == "bound"
        watch = (await workshop_state._load_nijika_watches(c))["dev:bound"]
        assert await t3_chat_bridge.wake_nijika_for_t3_watch(
            st, env_id="dev", env_label="合成", thread_id="bound", project="合成", title="同名委托",
            status="completed", summary="合成测试", watch=watch, sig="completed:v2", run_id="new-run")
        await workshop_state.unregister_nijika_watch(st, env_id="dev", thread_id="bound")
        await t3_chat_bridge.record_start_receipt(st, q1, "original-launch", {"outcome": "failed"})
        got = await _read(c, st, tid, current, query="合成原稿")
        assert got["match"] == "unique" and got["status"] == "completed"
        assert got["origin"]["workshop_thread_id"] == "bound"
        assert not got["release_verified"] and not got["artifacts"]
        reread = await workshop_recall.read_candidate(c, st.sealer, before["origin"], thread_id=tid)
        assert not reread.get("ok") or reread["status"] != "launch_failed"


async def test_parallel_starts_require_a_receipt_key_not_just_the_owner_turn(pool, clean, settings, isolated_lookup):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()))
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, _, qid = await _owner(c, st, tid, "两件独立委托：合成配乐、合成美术")
        current, _, _ = await _owner(c, st, tid, "后来呢")
        watch = {"origin": "chat", "tell_thread": tid}
        await t3_chat_bridge.reserve_start_receipt(st, qid, "music-first", "studio", "audio", "配乐甲", watch=watch)
        await t3_chat_bridge.record_start_receipt(st, qid, "music-first", {"outcome": "failed"})
        await t3_chat_bridge.reserve_start_receipt(st, qid, "image-second", "peer", "art", "封面乙", watch=watch)
        await t3_chat_bridge.record_start_receipt(st, qid, "image-second", {"thread_id": "cover-only"})
        assert await t3_chat_bridge.register_start_watch(
            st, qid, "image-second", env_id="peer", thread_id="cover-only", project="art", title="封面乙", **watch)
        both = await _read(c, st, tid, current, mid)
        assert both["match"] == "ambiguous" and {x["title"] for x in both["choices"]} == {"配乐甲", "封面乙"}
        music = await _read(c, st, tid, current, query="配乐甲")
        assert music["status"] == "launch_failed" and not music["origin"].get("workshop_thread_id")
        assert (await _read(c, st, tid, current, query="封面乙"))["origin"]["workshop_thread_id"] == "cover-only"
