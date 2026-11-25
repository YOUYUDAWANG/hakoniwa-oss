"""计划阶段 5.3：手机快捷指令「随口记一句」进的是整页对话那一份存储，列表里看得到。

以前它起一轮后台的一句话录入（butler_runs，job=intake），对话列表读的是 chat_threads / chat_messages，所以他在列表里找不到
自己记过的那句、也没法接着聊。现在新开一段对话交给她，她按气泡的形态短着回；箱庭正在重启时才走老的录入。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from hakoniwa import events, plain_chat, server

from test_plain_chat import Gateway, chat_clean, running, started, use_fake_brain  # noqa: F401  chat_clean 是夹具


async def test_shortcut_note_lands_in_the_conversation_list(pool, chat_clean, settings, monkeypatch):  # noqa: F811
    async with running(settings, monkeypatch, Gateway()) as ac:
        fake = use_fake_brain(monkeypatch)
        env = events.Env(pool=server.state.pool, sealer=server.state.sealer, settings=server.state.settings, brain=fake)
        ev = {"payload": {"text": "明天下午三点牙医", "url": "https://example.com/clinic"}, "actor": "key:shortcut",
              "occurred_at": datetime.now(timezone.utc)}
        async with server.state.pool.acquire() as c:
            out = await events._shortcut_note(env, c, ev)
        assert out.status == "routed" and out.routed_to.startswith("chat_thread:")
        tid = int(out.routed_to.split(":")[1])

        s1 = await started(fake, 1)
        assert s1["job"] == "ask" and s1["text"] == "明天下午三点牙医\nhttps://example.com/clinic"
        assert s1["context"]["reply_form"] == "bubble"                      # 短着回
        assert not any(s["job"] == "intake" for s in fake.starts)          # 不再起老的一句话录入
        fake.finish(s1["run"], answer="记下了，明天 15 点牙医。")

        listed = (await ac.get("/api/chat/threads")).json()["threads"]
        assert [t["id"] for t in listed] == [tid]                           # 列表里看得到
        for _ in range(100):
            page = (await ac.get(f"/api/chat/threads/{tid}")).json()
            if page["messages"][-1]["status"] == "done":
                break
            await asyncio.sleep(0.02)
        assert [m["role"] for m in page["messages"]] == ["user", "assistant"]
        assert page["messages"][-1]["status"] == "done"


async def test_falls_back_to_intake_while_restarting(pool, chat_clean, settings, monkeypatch):  # noqa: F811
    async with running(settings, monkeypatch, Gateway()):
        fake = use_fake_brain(monkeypatch)
        monkeypatch.setattr(plain_chat, "_stopping", True)
        env = events.Env(pool=server.state.pool, sealer=server.state.sealer, settings=server.state.settings, brain=fake)
        async with server.state.pool.acquire() as c:
            out = await events._shortcut_note(env, c, {"payload": {"text": "买牛奶"}, "actor": "key:shortcut",
                                                        "occurred_at": datetime.now(timezone.utc)})
        assert out.routed_to.startswith("butler_run:") and fake.starts[0]["job"] == "intake"
        async with server.state.pool.acquire() as c:
            assert await c.fetchval("SELECT count(*) FROM chat_threads") == 0
