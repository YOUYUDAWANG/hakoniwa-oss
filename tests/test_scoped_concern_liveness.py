"""Synthetic scope swap and current-source checks at the model request boundary."""
from types import SimpleNamespace

import pytest

from hakoniwa import chat_main, clock, context_builder as cb, heart, music_http, music_talk, nijika_bridge
from test_butler import FakeLLM, make_brain
from test_context_builder import _daemon, sealer


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("area", ["music", "books"])
@pytest.mark.parametrize("change", ["mute", "correct", "pause", "resume", "close", "replace", "same"])
async def test_scoped_concerns_check_live_identity_before_delivery(pool, clean, settings, sealer, change, area):
    gateway = FakeLLM()
    brain, _ = await make_brain(pool, settings, gateway, today=clock.today())
    daemon = _daemon()
    async with pool.acquire() as c:
        tid = await chat_main.ensure_main_thread(c, sealer)
        await cb.set_mode(c, "inject")

        async def seed(key, view):
            return await c.fetchval(
                """INSERT INTO concerns(key,origin,title,view,status)
                   VALUES($1,'user',$2,$3,'waiting') RETURNING id""",
                key, sealer.seal("海岸线"), sealer.seal(view),
            )

        obj = "401"
        if area == "books":
            obj = str(await c.fetchval(
                """INSERT INTO book_downloads(title,authors,extension,file_name,file_path,file_size,actor)
                   VALUES('海岸线','作者','epub','a.epub',$1,0,'owner') RETURNING id""",
                f"/tmp/fictional-53-{change}.epub",
            ))
        other = obj + "0"
        await seed(f"{area}:{other}", "甲版只在这次降调")
        current = await seed(f"{area}:{obj}", "乙版待核对和声")
        await seed("user:123", "海岸线的录音笔记")
        focus = {"collection": area, "id": obj, "title": "海岸线"}
        if area == "music":
            focus.update(kind="song", subtitle="乙演唱者")
            await music_talk.remember_note(c, sealer, music_http.OWNER_KEY,
                                           {"id": obj, "title":"海岸线", "artist":"乙演唱者"}, "乙版的前奏记录")

    context = {"chat_thread_id": tid, "main_thread": True, "_caller_scopes": ["sealed"],
               "chat_scope": {"area": area, "object": obj}, "focus_context": focus}
    _, _, qid = await brain._begin_full("ask", "owner", "这首的和声呢？", None, "fast", context)
    async with pool.acquire() as c:
        sealed = await c.fetchval("SELECT payload#>>'{context,memory_pack_sealed}' FROM nijika_inbox WHERE id=$1", qid)
        pack = cb.open_inject_pack(sealer, sealed)
        assert [i["ref"] for i in pack["items"]] == [f"concern:{area}:{obj}", "concern:user:123"]
        # A prior release could already have sealed the other edition.
        pack["items"].append(cb.PackItem(ref=f"concern:{area}:{other}", domain="concern",
                                         excerpt="海岸线：甲版只在这次降调").inject_dict())
        await c.execute(
            "UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,memory_pack_sealed}',to_jsonb($2::text)) WHERE id=$1",
            qid, cb.seal_inject_pack(sealer, pack),
        )
        if change in ("mute", "correct"):
            await heart.user_mark(c, sealer, current, change, "本人说已经完成", clock.now())
        if change in ("pause", "resume"):
            await heart.set_paused(c, sealer, current, "", True, clock.now())
            if change == "resume":
                await heart.set_paused(c, sealer, current, "", False, clock.now())
        if change == "close":
            await c.execute("UPDATE concerns SET status='closed' WHERE id=$1", current)
        if change == "replace":
            await c.execute("UPDATE concerns SET view=$1 WHERE id=$2", sealer.seal("另一轮的和声"), current)

    task = await nijika_bridge.claim_task(pool, sealer, host="test", lane="chat")
    assert task["task_id"] == qid
    ctx = task["context"]
    prompt = daemon.format_turn_prompt(kind="user_chat", job="ask", prompt=task["prompt"], context=ctx)
    agent = SimpleNamespace(context_compressor=SimpleNamespace(select_context=lambda messages, **kwargs: messages))
    incoming = {"role": "user", "content": "这首的和声呢？"}
    with daemon._tb.request_context(agent, prompt):
        selected = agent.context_compressor.select_context(
            [incoming], conversation_messages=[incoming], incoming_message=incoming, budget_tokens=0)
    body = selected[-1]["content"]
    await nijika_bridge.complete_task(pool, sealer, None, {"task_id": qid, "status": "done", "reply": "收到"})
    assert not gateway.requests
    assert ("乙版待核对和声" in body) == (change == "same")
    assert "本人说已经完成" not in body and "另一轮的和声" not in body
    assert "甲版只在这次降调" not in body
    assert "海岸线的录音笔记" in body
    assert ("乙版的前奏记录" if area == "music" else "正在共读《海岸线》") in body
