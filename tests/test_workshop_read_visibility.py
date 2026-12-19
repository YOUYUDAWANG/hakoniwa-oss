"""Read projection only. Synthetic metadata; inaccessible messages have no readable body."""
from types import SimpleNamespace

import pytest

from hakoniwa import workshop_recall, workshop_state
from hakoniwa.seal import Sealer
from test_workshop_attempt_identity import isolated_lookup  # noqa: F401
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("target", ["root", "edit", "latest", "other", "inbox"])
async def test_direct_workshop_links_require_both_owner_contexts(pool, clean, settings, isolated_lookup, monkeypatch, target):
    st = SimpleNamespace(sealer=Sealer(settings.seal_key.get_secret_value()))
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        jobs = {k: await _owner(c, st, tid, "合成") for k in ("root", "edit", "latest", "other", "current")}
        root = jobs["root"][0]
        for key in ("edit", "latest"):
            await c.execute("UPDATE nijika_inbox SET timing=$2 WHERE id=$1", jobs[key][2],
                            {"t3_amends": [{"root": root, "env": "fixture", "thread": "a"}]})
        await workshop_state._save_nijika_watches(c, {
            "fixture:" + thread: dict(env_id="fixture", thread_id=thread, origin="chat", tell_thread=tid,
                title="同名稿件", commission_message_id=jobs[start][0], origin_message_id=jobs[end][0],
                origin_run_id=jobs[end][1], stop_requested=thread == "a", rev=rev)
            for thread, start, end, rev in [("a", "root", "latest", 3), ("b", "other", "other", 1)]
        })
        current, run, task = jobs["current"]
        await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id<>$1", task)
        await c.execute("UPDATE butler_runs SET status='done' WHERE id<>$1", run)
        inactive = jobs["latest" if target == "inbox" else target]
        await c.execute("UPDATE chat_messages SET parts='inaccessible' WHERE id=$1", inactive[0])
        if target == "inbox":
            await c.execute("""UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true')
                               WHERE id=$1""", inactive[2])
        else:
            await c.execute("UPDATE butler_runs SET request_context=$2 WHERE id=$1", inactive[1],
                            st.sealer.seal('{"wake":{"no_observe":true}}'))
        unseal = st.sealer.open

        def guarded(value):
            if value == "inaccessible":
                pytest.fail("Denied message must be excluded before opening its parts")
            return unseal(value)

        monkeypatch.setattr(st.sealer, "open", guarded)
        async with c.transaction(readonly=True):
            for key in ("root", "edit", "latest", "other"):
                choices, partial = await workshop_recall.find_candidates(
                    c, st.sealer, thread_id=tid, current_message_id=current, origin_message_id=jobs[key][0])
                assert not partial
                if key == target or (target in ("root", "latest", "inbox") and key != "other"):
                    if choices:
                        pytest.fail("Invalid owner context must not select a source")
                    continue
                assert len(choices) == 1
                got = await workshop_recall.read_candidate(c, st.sealer, choices[0], thread_id=tid)
                assert got["status"] == ("unconfirmed" if key == "other" else "stop_requested")
                assert got["origin"]["workshop_thread_id"] == ("b" if key == "other" else "a")


@pytest.mark.asyncio(loop_scope="session")
async def test_start_notice_rechecks_saved_turn_before_showing_status(pool, clean, settings, isolated_lookup, monkeypatch):
    st = SimpleNamespace(sealer=Sealer(settings.seal_key.get_secret_value()))
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, run, task = await _owner(c, st, tid, "合成")
        await c.execute("UPDATE nijika_inbox SET timing=$2 WHERE id=$1", task,
                        {"t3_starts": {"sample": {
                            "environment": "fixture", "outcome": "failed",
                            "description": st.sealer.seal('["fixture","fixture"]'),
                            "watch": st.sealer.seal('{"origin":"chat","tell_thread":%d}' % tid)}}})
        async with c.transaction(readonly=True):
            choices, partial = await workshop_recall.find_candidates(
                c, st.sealer, thread_id=tid, current_message_id=0, origin_message_id=mid)
            assert not partial and len(choices) == 1
            assert (await workshop_recall.read_candidate(c, st.sealer, choices[0], thread_id=tid))["status"] == "launch_failed"
            read_notice = workshop_recall._start_delivery

            async def before_notice(*args):
                async with pool.acquire() as second:
                    await second.execute("UPDATE butler_runs SET request_context=$2 WHERE id=$1", run,
                                         st.sealer.seal('{"wake":{"trusted_input":false}}'))
                return await read_notice(*args)

            monkeypatch.setattr(workshop_recall, "_start_delivery", before_notice)
            denied = await workshop_recall.read_candidate(c, st.sealer, choices[0], thread_id=tid)
            assert denied.get("match") == "not_found" and not denied.get("ok")
