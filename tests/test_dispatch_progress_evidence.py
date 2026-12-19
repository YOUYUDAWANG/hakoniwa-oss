"""Read the requested main-chat message, not a more recent commission with the same title."""
from unittest.mock import AsyncMock

import pytest

from hakoniwa import chat_main, confirm_cards, http_core, nijika_bridge
from test_butler import OWNER
from test_dispatch_recall import _item, _turn
from test_oauth import _owner_session
from test_plain_chat import Gateway, chat_clean, running  # noqa: F401


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["self_report", "item_reference", "stored_receipt", "owner_verdict"])
async def test_progress_matches_dispatch_evidence(pool, chat_clean, settings, monkeypatch, file_receipt, case):
    gateway, pushes = Gateway(), AsyncMock()
    monkeypatch.setattr(nijika_bridge, "_push_told", pushes)
    settings = settings.model_copy(update={"background_loops": False})
    async with running(settings, monkeypatch, gateway, owner=False) as ac, pool.acquire() as c:
        st = http_core.state
        ac.cookies.set("hk_session", await _owner_session(pool, settings))
        env = st.brain.env()
        tid = await chat_main.ensure_main_thread(c, st.sealer)
        phrase = "核对纸船海报的尺寸。"
        mid, rid = await _turn(c, st.sealer, tid, phrase)
        iid = await _item(c, st.sealer, rid, "first")
        newer, twin_run = await _turn(c, st.sealer, tid, phrase)
        twin = await _item(c, st.sealer, twin_run, "second")
        unregistered, _ = await _turn(c, st.sealer, tid, phrase)
        if case == "owner_verdict":
            await confirm_cards.verify_dispatch(c, env, iid, "done", "合成验收依据", OWNER)
        else:
            if case == "stored_receipt":
                await confirm_cards.attach_verify_spec(c, iid, file_receipt["verify_spec"])
            refs = [{"item_id": iid, "kind": "report"}] if case == "item_reference" else []
            await confirm_cards.butler_verify_dispatch(c, env, iid, "done", "核对过了", "合成验收依据", refs=refs)

        async def snapshot():
            return await c.fetch("SELECT id,status,action,exec FROM butler_items WHERE id IN ($1,$2) ORDER BY id", iid, twin)

        async def progress(message):
            res = await ac.get(f"/api/chat/threads/{tid}/messages/{message}/progress")
            assert res.status_code == 200 and not res.json()["files"] and not res.json().get("reply")
            assert "合成验收依据" not in res.text
            return res.json()["line"]

        before = await snapshot()
        tasks = (await ac.get(f"/api/chat/side?thread={tid}")).json()["tasks"]
        side, = [t for t in tasks if t.get("item_id") == iid]
        label = {"owner_verdict": "本人已确认完成", "stored_receipt": "回执已核验"}.get(case, "待核验")
        assert label in side["status_text"]
        assert "没找到" in await progress(unregistered)
        assert "还没收到结果" in await progress(newer)
        line = await progress(mid)
        assert "还不能确认有结果发回" in line
        progress_label = "这笔委托有核验回执记录。" if case == "stored_receipt" else label
        assert progress_label in line, (side["status_text"], line)
        assert before == await snapshot()
        if case != "owner_verdict":
            await confirm_cards.verify_dispatch(c, env, iid, "cancelled", "合成改判", OWNER)
            assert await progress(mid) == "已取消。"
            assert "还没收到结果" in await progress(newer)
        assert not await c.fetchval("SELECT count(*) FROM nijika_inbox")
        assert not gateway.calls and not pushes.await_count
