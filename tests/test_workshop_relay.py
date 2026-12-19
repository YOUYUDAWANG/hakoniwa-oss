"""Real issue/claim/return/progress in synthetic PG. No live device, model or push."""
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from PIL import Image
from starlette.applications import Starlette

from hakoniwa import apns, auth, http_core, nijika_bridge as bridge, plain_chat
from hakoniwa import t3_chat_bridge as receipt, t3_workspace, workshop_kettu, workshop_state
from test_atelier import _png
from test_bg_control import HER, _claim, _dispatch
from test_butler import FakeLLM, make_brain
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("mode", ["intermediate", "attached", "alert", "direct", "relay", "separate", "withdrawn", "revise", "revise_stop", "revise_revoke", "revise_twice", "revise_plus", "recall_one", "recall_two"])
async def test_return_through_owner_relay(pool, clean, settings, monkeypatch, mode):
    llm = FakeLLM()
    brain, _ = await make_brain(pool, settings, llm)
    seal = brain.sealer
    st = SimpleNamespace(pool=pool, brain=brain, sealer=seal, settings=settings,
                         auth=auth.Authenticator(pool, settings.model_copy(update={"dev_owner": True})))
    monkeypatch.setattr(settings, "workshop_kettu_enabled", True)
    env_id = workshop_kettu.ENV_ID
    ep = receipt.WorkshopTarget(env_id, workshop_kettu.ENV_LABEL)
    start_calls: list[dict] = []
    send_calls: list[dict] = []

    async def _fake_kettu_rpc(action: str, payload: dict, *, timeout: float = 25.0):
        if action == "start":
            start_calls.append(dict(payload))
            return dict(thread_id="task", environment_id=env_id, environment_label=workshop_kettu.ENV_LABEL,
                        project=payload.get("project") or "合成", agent="antigravity", model="gemini-4-neon", status="running")
        if action == "send":
            seq = len(send_calls) + 1
            rec = {**payload, "messageId": f"msg-kettu-{seq}"}
            send_calls.append(rec)
            return dict(ok=True, thread_id=payload["thread_id"], environment_id=env_id,
                        environment_label=workshop_kettu.ENV_LABEL, status="steered",
                        mode="steer_active", message_id=rec["messageId"])
        if action == "interrupt":
            return dict(ok=True, thread_id=payload["thread_id"], environment_id=env_id)
        raise AssertionError(f"unexpected kettu rpc: {action}")

    monkeypatch.setattr(http_core, "state", st)
    monkeypatch.setattr(http_core, "audit", AsyncMock())
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(apns, "notify_nijika_complete", AsyncMock())
    monkeypatch.setattr(workshop_kettu, "is_online", lambda max_age=60.0: True)
    monkeypatch.setattr(workshop_kettu, "rpc_call", _fake_kettu_rpc)
    monkeypatch.setattr(bridge, "_T3_WATCH_COMPLETE_HOOK", receipt.on_t3_watch_task_complete)
    monkeypatch.setattr(bridge, "_T3_WATCH_CLAIM_HOOK", receipt.prepare_t3_watch_claim)
    monkeypatch.setattr(receipt, "_ATTACHMENT_FETCHER_FN", AsyncMock(return_value=(_png((4, 2)), "image/png")))
    app = Starlette(routes=plain_chat.routes())
    async with (pool.acquire() as c,
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as ac):
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        independent = None
        if mode == "recall_two":
            prior, run, owner = await _owner(c, st, tid, "另一笔方案，核对尺寸")
            independent = await _dispatch(st, monkeypatch, run, owner, "方案尺寸")
            assert (await _claim(pool, seal))["task_id"] == independent
            await bridge.complete_task(pool, seal, None, dict(task_id=independent, status="done", reply="尺寸核对好了。"))
            await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", owner)
        mid, rid, front = await _owner(c, st, tid, "发一份夜景方案")
        url = f"/api/chat/threads/{tid}/messages/{mid}/progress"
        if mode == "direct":
            meta = dict(task_id=front, run_id=rid, lane="chat")
        else:
            bid = await _dispatch(st, monkeypatch, rid, front, "夜景方案")
            assert (await _claim(pool, seal))["task_id"] == bid
            meta = dict(task_id=bid, lane="subconscious")
        monkeypatch.setattr(bridge, "current_mcp_turn_meta", lambda: meta)
        got = await t3_workspace.nijika_t3_op(st, HER, op="start", environment=env_id, project="合成",
                                               title="夜景", prompt="合成夜景", inject_capsule=False)
        assert got["ok"] and got["watch_registered"]
        watch = (await workshop_state._load_nijika_watches(c))[f"{env_id}:task"]
        if mode in ("intermediate", "alert", "attached"):
            await c.execute("""UPDATE nijika_inbox SET timing=timing || '{"workspace":"mercari"}'::jsonb WHERE id=$1""", bid)
            assert await receipt.wake_nijika_for_t3_watch(st, env_id=env_id, env_label="合成", thread_id="task",
                project="合成", title="取数", status="completed", summary="", detail_excerpt="取数完成", watch=watch,
                sig="completed:one", run_id="run-one", endpoint=ep,
                claim_watch={"watch_key": f"{env_id}:task", "expected_rev": watch["rev"], "retire_on_done": False})
            task = await bridge.claim_task(pool, seal, lane="general")
            text = ("【现在告诉他】" if mode == "alert" else "") + "已取数"
            body = dict(task_id=task["task_id"], status="done", reply=text)
            if mode == "attached":
                body["reply"] += " [明细](/srv/niji/out/test.csv)"
                body["reply_files"] = [dict(name="test.csv", path="/srv/niji/out/test.csv", b64="YSxiCjEsMgo=")]
            await bridge.complete_task(pool, seal, brain, body)
            row = await c.fetchrow("SELECT thread_id,parts FROM chat_messages ORDER BY id DESC LIMIT 1")
            assert "已取数" in seal.open(row["parts"])
            assert (row["thread_id"] == tid) == (mode != "intermediate")
            if mode == "attached":
                assert "/api/chat/files/" in seal.open(row["parts"])
            if mode == "intermediate":
                assert not bridge._push_told.called
                assert await c.fetchval("SELECT unread_at IS NULL FROM chat_threads WHERE id=$1", row["thread_id"])
            return
        if mode != "direct":
            await bridge.complete_task(pool, seal, None, dict(task_id=bid, status="done",
                reply="另一份独立报告。" if mode == "separate" else "（不打扰）"))
        await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", front)
        if mode.startswith("recall"):
            await _without_anchor(st, c, ep, tid, mid, independent, monkeypatch)
            assert len(start_calls) == 1 and not llm.requests
            return
        if mode.startswith("revise"):
            await _revise(st, c, ac, ep, tid, mid, mode, send_calls, monkeypatch)
            assert len(start_calls) == 1 and not llm.requests
            return
        newer, _, _ = await _owner(c, st, tid, "发一份夜景方案")
        assert await receipt.wake_nijika_for_t3_watch(st, env_id=env_id, env_label="合成", thread_id="task",
            project="合成", title="夜景", status="completed", summary="", detail_excerpt="合成已完成", watch=watch,
            sig="completed:one", run_id="run-one", endpoint=ep,
            image_attachments=[{"id": "one", "name": "夜景.png", "mime_type": "image/png"}],
            claim_watch={"watch_key": f"{env_id}:task", "expected_rev": watch["rev"], "retire_on_done": False})
        task = (await bridge.poll_and_claim(pool, seal, host="isolated", lane="bg", wait_sec=0))["task"]
        assert task["job"] == "t3_watch_update"
        if mode == "withdrawn":
            await c.execute("UPDATE butler_runs SET request_context=$2 WHERE id=$1", rid, seal.seal('{"scope":"work"}'))
        await bridge.complete_task(pool, seal, None, dict(task_id=task["task_id"], status="done", reply="合成文件到了。"))
        await workshop_state.unregister_nijika_watch(st, env_id=env_id, thread_id="task")
        reports = await c.fetch("""SELECT m.parts FROM her_reach_log l JOIN chat_messages m ON m.id=l.message_id
            WHERE m.thread_id=$1 AND l.held='' AND l.delivery_key<>''""", tid)
        out = (await ac.get(url)).json()
        assert out == (await ac.get(url)).json()
        assert not (await ac.get(f"/api/chat/threads/{tid}/messages/{newer}/progress")).json()["files"]
        assert not llm.requests and len(start_calls) == 1
        if mode == "withdrawn":
            assert not reports and not out["files"]
            return
        if mode == "separate":
            assert len(reports) == 2 and "不止" in out["line"] and not out["files"]
            return
        report, = reports
        parts = plain_chat._parts(seal, report["parts"])
        assert [p["message_id"] for p in parts if p["type"] == "reply_to"] == [mid]
        fid, = [p["file_id"] for p in parts if p["type"] == "image"]
        file, = out["files"]
        assert file["url"] == f"/api/chat/files/{fid}" and out["reply"] == "合成文件到了。"
        assert Image.open(io.BytesIO((await ac.get(file["url"])).content)).size == (4, 2)
        if mode == "relay":
            # No attachment recovery by the same title, or after losing observation rights.
            original = await c.fetchval("SELECT timing FROM nijika_inbox WHERE id=$1", bid)
            await c.execute("UPDATE nijika_inbox SET timing='{}' WHERE id=$1", bid)
            assert not (await ac.get(url)).json()["files"]
            await c.execute("UPDATE nijika_inbox SET timing=$2 WHERE id=$1", bid, original)
            assert (await ac.get(url)).json()["files"] == [file]
            await c.execute("UPDATE butler_runs SET request_context=$2 WHERE id=$1", rid,
                            seal.seal('{"wake":{"no_observe":true}}'))
            assert not (await ac.get(url)).json()["files"]


async def _revise(st, c, ac, ep, tid, mid, mode, send_calls, monkeypatch):
    """Hold the first claimed callback until the device accepts an edit via another background turn."""
    pool, seal = st.pool, st.sealer
    env_id = ep.env_id

    async def claim(name, size):
        watch = (await workshop_state._load_nijika_watches(c))[f"{env_id}:task"]
        monkeypatch.setattr(receipt, "_ATTACHMENT_FETCHER_FN", AsyncMock(return_value=(_png(size), "image/png")))
        assert await receipt.wake_nijika_for_t3_watch(st, env_id=env_id, env_label="合成", thread_id="task",
            project="合成", title="夜景", status="completed", summary="", detail_excerpt="合成已完成", watch=watch,
            sig="completed:" + name, run_id="run-" + name, endpoint=ep,
            image_attachments=[{"id": name, "name": "居然同名.png", "mime_type": "image/png"}],
            claim_watch={"watch_key": f"{env_id}:task", "expected_rev": watch["rev"], "retire_on_done": False})
        task = (await bridge.poll_and_claim(pool, seal, host="isolated", lane="bg", wait_sec=0))["task"]
        assert task["job"] == "t3_watch_update"
        return task["task_id"]

    async def finish(task_id, text):
        await bridge.complete_task(pool, seal, None, dict(task_id=task_id, status="done", reply=text))

    async def read(anchor):
        return (await ac.get(f"/api/chat/threads/{tid}/messages/{anchor}/progress")).json()

    twice = mode in ("revise_twice", "revise_plus")
    old = None if twice else await claim("old", (4, 2))
    edit, erid, eqid = await _owner(c, st, tid, "改成白天")
    turn = await _dispatch(st, monkeypatch, erid, eqid, "改成白天")
    assert (await _claim(pool, seal))["task_id"] == turn
    monkeypatch.setattr(bridge, "current_mcp_turn_meta", lambda: dict(task_id=turn, lane="subconscious"))
    monkeypatch.setattr(t3_workspace, "run_workshop_sync", AsyncMock())
    out = await t3_workspace.nijika_t3_op(st, HER, op="steer", thread_id="task", environment=env_id, message="改成白天")
    cmd = send_calls[-1]
    assert cmd["mode"] == "steer"
    await finish(turn, "另有一件事办好了。" if mode == "revise_plus" else "（不打扰）")
    if twice:
        await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", eqid)
        last, run, owner = await _owner(c, st, tid, "白天改为清晨")
        task = await _dispatch(st, monkeypatch, run, owner, "白天改为清晨")
        assert (await _claim(pool, seal))["task_id"] == task
        monkeypatch.setattr(bridge, "current_mcp_turn_meta", lambda: dict(task_id=task, lane="subconscious"))
        revised = await t3_workspace.nijika_t3_op(st, HER, op="steer", thread_id="task", environment=env_id, message="白天改为清晨")
        assert revised["watch_registered"] and revised["status"] == "steered"
        assert cmd["messageId"] != send_calls[-1]["messageId"]
        cmd = send_calls[-1]
        await finish(task, "（不打扰）")

    if mode == "revise_stop":
        await t3_workspace.nijika_t3_op(st, HER, op="interrupt", thread_id="task", environment=env_id, message="停")
    if old:
        await finish(old, "旧夜景")
    original = await read(mid)
    assert not original["files"] and "旧夜景" not in str(original)
    assert out["watch_registered"] and out["status"] == "steered"
    assert (await workshop_state._load_nijika_watches(c))[f"{env_id}:task"]["dispatch_message_id"] == cmd["messageId"]
    if mode == "revise_stop":
        for anchor in (mid, edit):
            assert "停止" in (await read(anchor))["line"]
        return
    new = await claim("new", (7, 3))
    if mode == "revise_revoke":
        await c.execute("UPDATE butler_runs SET request_context=$2 WHERE id=$1", erid, seal.seal('{"wake":{"no_observe":true}}'))
    answer = "新清晨" if twice else "新白天"
    await finish(new, answer)
    await workshop_state.unregister_nijika_watch(st, env_id=env_id, thread_id="task")
    twin, _, _ = await _owner(c, st, tid, "改成白天")
    assert not (await read(twin))["files"]
    count = await c.fetchval("""SELECT count(*) FROM her_reach_log l JOIN chat_messages m ON m.id=l.message_id
                                WHERE m.thread_id=$1 AND l.held=''""", tid)
    assert count == {"revise_revoke": 0, "revise_plus": 2}.get(mode, 1)
    for anchor in ((mid, last, edit) if twice else (mid, edit)):
        result = await read(anchor)
        if mode == "revise_plus" and anchor == edit:
            assert "不止" in result["line"] and not result["files"]
        elif mode == "revise_revoke":
            assert not result["files"] and not result.get("reply")
        else:
            assert result.get("reply") == answer, result
            file, = result["files"]
            assert Image.open(io.BytesIO((await ac.get(file["url"])).content)).size == (7, 3)
    if mode == "revise_twice":
        from hakoniwa import commission_recall
        result = await commission_recall.read(c, seal, thread_id=tid, current_message_id=twin,
                                               query="改成白天", blob_dir=st.settings.blob_dir)
        assert result["match"] == "unique" and result["artifacts"][0]["url"] == file["url"]
        # Losing the intermediate handoff removes just that shortcut, not the original/latest.
        await c.execute("UPDATE butler_runs SET request_context=$2 WHERE id=$1", erid, seal.seal('{"wake":{"no_observe":true}}'))
        assert not (await read(edit))["files"]
        assert (await read(mid))["files"] == (await read(last))["files"] == [file]

async def _without_anchor(st, c, ep, tid, mid, independent, monkeypatch):
    """A launch and three revisions are one job; none can crowd out a different one."""
    from hakoniwa import bg_control_tool
    from test_bubble_scope import _claim as claim_chat, _online
    from test_butler import OWNER

    pool, seal = st.pool, st.sealer
    env_id = ep.env_id
    monkeypatch.setattr(t3_workspace, "run_workshop_sync", AsyncMock())
    for goal in ("方案改成白天", "方案改为清晨", "方案改为早春"):
        _, run, owner = await _owner(c, st, tid, goal)
        task = await _dispatch(st, monkeypatch, run, owner, goal)
        assert (await _claim(pool, seal))["task_id"] == task
        monkeypatch.setattr(bridge, "current_mcp_turn_meta", lambda: dict(task_id=task, lane="subconscious"))
        out = await t3_workspace.nijika_t3_op(st, HER, op="steer", thread_id="task", environment=env_id, message=goal)
        assert out["watch_registered"] and out["status"] == "steered"
        await bridge.complete_task(pool, seal, None, dict(task_id=task, status="done", reply="（不打扰）"))
        await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", owner)

    await _online(pool, st.brain)
    text = "上次那件事后来呢"
    current = await c.fetchval("""INSERT INTO chat_messages(thread_id,parent_id,role,speaker,parts,status)
        VALUES ($1,(SELECT max(id) FROM chat_messages WHERE thread_id=$1),'user','user',$2,'done')
        RETURNING id""", tid, plain_chat._seal_parts(seal, [{"type":"text", "text":text}]))
    ctx = await plain_chat._extra({}, OWNER)
    ctx.update(chat_thread_id=tid, origin_message_id=current)
    run, _, _ = await st.brain._begin_full("ask", "owner", text, None, context=ctx)
    issued = await claim_chat(pool, st.brain)
    assert issued["run_id"] == run
    monkeypatch.setattr(bridge, "current_mcp_turn_meta",
                        lambda: dict(task_id=issued["task_id"], run_id=run, lane="chat"))

    async def lookup(**kw):
        return await bg_control_tool.control_op(st, HER, op="status", task_id=0, **kw)
    if independent:
        assert (await lookup(query="尺寸"))["task_id"] == independent
    assert (await lookup(origin_message_id=mid))["origin"]["latest_goal"] == "方案改为早春"
    for result in (await lookup(), await lookup(query="方案")):
        if independent:
            assert result["match"] == "ambiguous", result
            assert {(r["source"], r.get("task_id")) for r in result["choices"]} == {
                ("background", independent), ("workshop", None)}
        else:
            assert result["match"] == "unique" and result["origin"]["origin_message_id"] == mid
