"""普通主聊 → 真实领取 → 合成桥主动选择只读影院工具。不是模型自主选工具的证明。"""
import json
from types import SimpleNamespace

import httpx
import pytest

from hakoniwa import cinema, mcp_tools, nijika_bridge, plain_chat, server
from test_nijika_cinema_media import _FakeEmbyForNijika, _ctx, _who
from test_plain_chat import Gateway, chat_clean, done_message, new_thread, newest_job, read, running, say, until


@pytest.fixture
def screening(settings, tmp_path, monkeypatch):
    emby = _FakeEmbyForNijika()
    for k in ("se2", "mv1"):
        del emby.items_by_id[k]
    emby.items_by_id["se1"].update(Name="纸船", OriginalTitle="Paper Boat")
    for k in ("ep1", "ep2"):
        ep = emby.items_by_id[k]
        ep.update(SeriesName="纸船", Name="启航")
        ep["MediaSources"][0]["Path"] = "https://synthetic.invalid/hidden-source?token=hidden-token"
    key = tmp_path / "fixture.key"
    key.write_text(emby.key)
    cfg = settings.model_copy(update={"emby_url": "https://synthetic.invalid", "emby_key_file": str(key)})
    monkeypatch.setattr(cinema, "_USER", dict(key="", at=0.0, id="", name=""))
    return cfg, emby


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["amend", "stop", "library_only"])
async def test_plain_chat_cinema_readback(pool, chat_clean, screening, monkeypatch, case):
    cfg, emby = screening
    gw = Gateway()
    monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 0.01)
    async with running(cfg, monkeypatch, gw) as ac:
        st = server.state
        monkeypatch.setattr(st, "cinema_transport", httpx.MockTransport(emby.handler), raising=False)
        async def local_only(op, payload):
            assert op == "search"
            return {"matches": []}
        monkeypatch.setattr(st, "cinema_media_transport", local_only, raising=False)
        async with pool.acquire() as conn:
            await conn.execute("UPDATE nijika_bridge_state SET host='wsl-nijika', last_seen_at=now() WHERE id=1")
        tid = await new_thread(ac)
        question = "【验收】帮我把《纸船》第一季第一集能点开的入口发到这里。"
        task = say(ac, tid, question)
        await until(lambda: plain_chat._jobs and newest_job().run_id is not None)
        job = newest_job()
        claim = (await nijika_bridge.poll_and_claim(pool, st.sealer, host="wsl-nijika", wait_sec=0, lane="chat"))["task"]
        assert claim["prompt"].startswith(question) and claim["run_id"] == job.run_id
        ids = dict(task_id=claim["task_id"], run_id=job.run_id)
        ctx = _ctx(_who())
        ctx.request_context.meta = {"bridge_task_id": ids["task_id"], "bridge_run_id": job.run_id, "bridge_lane": "chat"}
        async def call(op, **kwargs):
            return await mcp_tools.hakoniwa_nijika_cinema(op, ctx, title="纸船", **kwargs)
        if case == "library_only":
            lib = await call("library")
            assert lib["emby_matches"][0]["id"] == "se1"
            assert "capsule" not in str(lib)
            reply = "只核到了作品，尚未核实这一集。"
        else:
            first = await call("item", season=1, episode=1)
            reply = first["capsule"]
            assert "play=ep1" in reply
            if case == "amend":
                steer = "改第二季第一集，不要第一季。"
                assert (await ac.post(f"/api/chat/messages/{job.message_id}/steer", json={"text": steer})).status_code == 200
                progress = await nijika_bridge.apply_progress(pool, st.brain, {**ids, "phase": "thinking"})
                assert progress["steer_text"] == steer
                reply = (await call("item", season=2, episode=1))["capsule"]
                assert "play=ep2" in reply
            else:
                assert (await ac.post(f"/api/chat/messages/{job.message_id}/stop")).status_code == 200
                await until(lambda: job.finished)
        await nijika_bridge.complete_task(pool, st.sealer, st.brain, {**ids, "status": "done", "reply": reply})
        got = done_message(await read(task))
        history = (await ac.get(f"/api/chat/threads/{tid}")).json()["messages"]
        assert got["id"] == history[-1]["id"] == job.message_id
        assert len(history) == 2 and "play=ep1" not in str(history)
        if case == "amend":
            play = (await ac.get("/api/cinema/play/ep2")).json()
            assert (play["series_id"], play["season"], play["episode"], play["playable"]) == ("se1", 2, 1, True)
        if case == "stop":
            assert got["status"] == "stopped"
        else:
            assert reply in str(history)
        async with pool.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM cinema_media_jobs") == 0
        assert not gw.calls and all(method == "GET" for method, _, _ in emby.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["missing_season", "unknown", "unplayable", "same_name", "wrong_season", "missing_episode", "revoked", "changed", "same_episode", "ok"])
async def test_cinema_episode_specific_item(screening, monkeypatch, case):
    from datetime import datetime, timezone
    from hakoniwa.auth import Principal
    cfg, emby = screening
    if case == "same_name":
        emby.items_by_id["other"] = dict(emby.items_by_id["se1"], Id="other")
    if case == "unknown":
        emby.items_by_id["ep2"]["MediaSources"] = []
    if case == "unplayable":
        emby.items_by_id["ep2"]["MediaSources"][0]["Container"] = "iso"
    if case == "wrong_season":
        emby.items_by_id["ep2"]["ParentIndexNumber"] = 1

    def handle(req):
        response = emby.handler(req)
        if req.url.path.endswith("/Shows/se1/Episodes") and req.url.params.get("SeasonId") == "sn2":
            if case == "revoked":
                del emby.items_by_id["ep2"]
            elif case == "changed":
                emby.items_by_id["ep2"]["IndexNumber"] = 2
            elif case == "same_episode":
                return httpx.Response(200, json={"Items": response.json()["Items"] * 2})
        return response

    async def no_write(*args, **kwargs):
        pass
    monkeypatch.setattr(mcp_tools, "_audit", no_write)
    monkeypatch.setattr(mcp_tools, "_state", SimpleNamespace(
        settings=cfg, cinema_transport=httpx.MockTransport(handle),
        brain=SimpleNamespace(now_fn=lambda: datetime.now(timezone.utc)),
    ))
    ctx = _ctx(Principal(kind="owner", name="synthetic", scopes=frozenset()))
    args = {} if case == "missing_season" else {"episode": 3 if case == "missing_episode" else 1}
    out = await mcp_tools.hakoniwa_nijika_cinema("item", ctx, title="纸船", season=3 if case == "missing_season" else 2, **args)
    assert "hidden-" not in json.dumps(out) and all(m == "GET" for m, _, _ in emby.calls)
    if case == "ok":
        assert out["ok"] and "play=ep2" in out["capsule"] and "play=ep1" not in str(out)
    else:
        assert not out["ok"] and "capsule" not in out
