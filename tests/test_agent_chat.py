"""带 agent_chat 的钥匙可以走网页对话那条管道和虹夏说话，只限它自己开的对话。

不授这个作用域的钥匙什么都得不到。迁移本身不给任何钥匙加上它。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from starlette.responses import Response

from hakoniwa import auth, chat_main, nijika_bridge, nijika_mcp, plain_chat, server
from hakoniwa.auth import Principal, agent_chat_notice, create_key, grant_scope
from hakoniwa.brain.llm import load_config
from hakoniwa.chat_bridge_runtime import ButlerOff

from test_plain_chat import Gateway, parse, running, until, use_fake_brain

ROOT = Path(__file__).resolve().parents[1]


def test_speaker_notice_names_grokbot_and_refuses_owner_authority():
    text = agent_chat_notice("agent:grokbot")
    assert "GrokBot" in text and "agent:grokbot" in text
    assert "不是用户本人" in text and "日记" in text
    ctx = nijika_bridge._turn_ctx_from_dict(
        {
            "agent_chat": True,
            "actor": "key:grokbot",
            "_caller_scopes": ["write", "sealed", "agent_chat"],
            "wake": {"trusted_input": True},
        },
        sender="key:grokbot",
    )
    # 既有收窄：外部钥匙的 caller_scopes 就是它自己的作用域，不是 None（None 会跳过收窄，用上虹夏桥接钥匙的全部权限）。
    assert ctx["caller_scopes"] == frozenset({"write", "sealed", "agent_chat"})
    assert ctx["trusted_input"] is False
    ask = (ROOT / "frontend" / "src" / "ask.tsx").read_text(encoding="utf-8")
    assert "function speakerLabel" in ask and "GrokBot" in ask and "ask-said-who" in ask
    assert "ask-said-who" in (ROOT / "frontend" / "src" / "ask.css").read_text(encoding="utf-8")


@pytest.mark.asyncio(loop_scope="session")
async def test_grant_scope_adds_one_scope_and_does_not_touch_other_keys(pool, clean):
    async with pool.acquire() as c:
        await create_key(c, "grokbot", ["write", "sealed"], "bot")
        await create_key(c, "other", ["read"])
        scopes = await grant_scope(c, "grokbot", "agent_chat")
        assert scopes == ["write", "sealed", "agent_chat"]
        assert await grant_scope(c, "grokbot", "agent_chat") == ["write", "sealed", "agent_chat"]
        other = await c.fetchval("SELECT scopes FROM api_keys WHERE name='other'")
        assert list(other) == ["read"]
        with pytest.raises(ValueError):
            await grant_scope(c, "grokbot", "root")
        with pytest.raises(LookupError):
            await grant_scope(c, "missing", "agent_chat")


@pytest.mark.asyncio(loop_scope="session")
async def test_resolve_item_refuses_agent_chat_even_as_an_answer():
    out = await nijika_mcp._mcp_resolve_item(
        None, item_id=1, decision="answer", quote="就这样", user_text="就这样", chat_ctx={"agent_chat": True},
    )
    assert out["ok"] is False and "代理对话" in out["error"]


@pytest.mark.asyncio(loop_scope="session")
async def test_agent_chat_key_uses_own_thread_and_cannot_touch_the_owners(pool, clean, settings, monkeypatch):
    gw = Gateway()
    async with pool.acquire() as c:
        plain = await create_key(c, "plain", ["write", "sealed"])
        bot = await create_key(c, "grokbot", ["write", "sealed"])
        await grant_scope(c, "grokbot", "agent_chat")
        other = await create_key(c, "other-bot", ["agent_chat"])
    bot_h = {"Authorization": f"Bearer {bot}"}
    plain_h = {"Authorization": f"Bearer {plain}"}
    other_h = {"Authorization": f"Bearer {other}"}

    async def say(ac, tid, text, headers=None, **extra):
        task = asyncio.create_task(ac.post(
            f"/api/chat/threads/{tid}/messages",
            headers=headers,
            json={"parent_id": None, "text": text, **extra},
        ))
        n = len(fake.starts) + 1
        await until(lambda: len(fake.starts) >= n)
        return task, fake.starts[n - 1]

    async with running(settings, monkeypatch, gw, model_chat="claude-sonnet-5-5") as ac:
        fake = use_fake_brain(monkeypatch)
        assert (await ac.get("/api/chat/models")).status_code == 200
        assert (await ac.get("/api/chat/her")).status_code == 200
        assert (await ac.get("/api/chat/current")).status_code == 200
        # dev_owner 把本机没带钥匙的请求当成本人。不存在的钥匙才是没登录。
        assert (await ac.get("/api/chat/models", headers={"Authorization": "Bearer hk_nope"})).status_code == 401
        owner_thread = (await ac.post("/api/chat/threads")).json()["thread"]
        assert "by" not in owner_thread
        owner_task, owner_turn = await say(ac, owner_thread["id"], "我自己的话")
        assert owner_turn["trigger"] == "owner"
        fake.finish(owner_turn["run"], answer="在。")
        assert (await asyncio.wait_for(owner_task, 5)).status_code == 200
        assert (await ac.get("/api/chat/current")).json()["thread"]["id"] == owner_thread["id"]

        for method, path, body in (
            ("GET", "/api/chat/models", None),
            ("GET", "/api/chat/threads", None),
            ("POST", "/api/chat/threads", {}),
            ("GET", f"/api/chat/threads/{owner_thread['id']}", None),
            ("POST", f"/api/chat/threads/{owner_thread['id']}/messages", {"parent_id": None, "text": "hi"}),
        ):
            denied = await ac.request(method, path, headers=plain_h, json=body)
            assert denied.status_code == 403, (method, path, denied.text)
        assert (await ac.get("/api/chat/her", headers=plain_h)).status_code == 403
        assert (await ac.get("/api/chat/her", headers=bot_h)).json()["detail"] == "需要 本人登录"
        assert (await ac.get("/api/chat/current", headers=bot_h)).status_code == 403
        assert (await ac.patch(f"/api/chat/threads/{owner_thread['id']}", headers=bot_h, json={"title": "改掉"})).status_code == 403

        assert (await ac.get("/api/chat/models", headers=bot_h)).status_code == 200
        assert (await ac.get(f"/api/chat/threads/{owner_thread['id']}", headers=bot_h)).status_code == 404
        assert (await ac.post(
            f"/api/chat/threads/{owner_thread['id']}/messages",
            headers=bot_h,
            json={"parent_id": None, "text": "偷看主对话"},
        )).status_code == 404
        assert (await ac.get("/api/chat/threads", headers=bot_h)).json() == {"threads": [], "more": False}

        made = (await ac.post("/api/chat/threads", headers=bot_h)).json()["thread"]
        assert made["by"] == "agent:grokbot"
        assert [t["id"] for t in (await ac.get("/api/chat/threads", headers=bot_h)).json()["threads"]] == [made["id"]]
        assert (await ac.get(f"/api/chat/threads/{made['id']}", headers=other_h)).status_code == 404

        task, started = await say(ac, made["id"], "帮我看一下今天的安排", headers=bot_h, model="stolen-model", origin_message_id=999999)
        assert started["trigger"] == "key:grokbot"
        assert started["context"]["agent_chat"] is True
        assert "origin_message_id" not in started["context"]
        assert started["context"]["agent_speaker"] == "agent:grokbot"
        assert started["context"]["actor"] == "key:grokbot"
        assert started["context"]["no_observe"] is True
        assert set(started["context"]["_caller_scopes"]) == {"write", "sealed", "agent_chat"}
        assert started["context"].get("main_thread") is not True
        fake.runs[started["run"]]["tool_log"] = [{"label": "查记录", "ok": True}]
        fake.finish(started["run"], answer="查过了。")
        sent = await asyncio.wait_for(task, 5)
        assert sent.status_code == 200, sent.text
        events = parse(sent.text)
        user = next(ev[2]["user"] for ev in events if ev[1] == "start")
        assert user["author"] == "agent:grokbot" and user["role"] == "user"
        done = next(ev[2]["message"] for ev in reversed(events) if ev[1] == "done")
        assert any(part.get("type") == "tool" and part.get("steps") for part in done["parts"])
        assert "查过了" in "".join(part.get("text") or "" for part in done["parts"] if part.get("type") == "text")

        body = (await ac.get(f"/api/chat/threads/{made['id']}", headers=bot_h)).json()
        said = next(m for m in body["messages"] if m["role"] == "user")
        assert said["author"] == "agent:grokbot"
        reply = next(m for m in body["messages"] if m["role"] == "assistant")
        assert any(part.get("type") == "tool" for part in reply["parts"])
        resumed = await ac.get(f"/api/chat/messages/{reply['id']}/events", headers=bot_h)
        assert resumed.status_code == 200 and "event: done" in resumed.text
        assert (await ac.get(f"/api/chat/messages/{reply['id']}/events", headers=other_h)).status_code == 404
        assert (await ac.post(f"/api/chat/messages/{reply['id']}/stop", headers=bot_h)).status_code == 200

        owner_view = (await ac.get("/api/chat/threads")).json()["threads"]
        seen = next(t for t in owner_view if t["id"] == made["id"])
        assert seen["by"] == "agent:grokbot"
        owner_messages = (await ac.get(f"/api/chat/threads/{made['id']}")).json()["messages"]
        assert next(m for m in owner_messages if m["role"] == "user")["author"] == "agent:grokbot"
        # 钥匙后说的话不能把「当前这一段」从本人那里抢走。
        assert (await ac.get("/api/chat/current")).json()["thread"]["id"] == owner_thread["id"]

        async with server.state.pool.acquire() as c:
            cfg = await load_config(c, server.state.sealer)
            assert cfg.model_chat == "claude-sonnet-5-5"
            stored = await c.fetchval("SELECT author FROM chat_messages WHERE id=$1", said["id"])
            assert stored == "agent:grokbot"
            owner_author = await c.fetchval(
                "SELECT count(*) FROM chat_messages WHERE thread_id=$1 AND author <> ''", owner_thread["id"],
            )
            assert owner_author == 0
            main_id = await chat_main.ensure_main_thread(c, server.state.sealer)
        assert (await ac.get(f"/api/chat/threads/{main_id}", headers=bot_h)).status_code == 404
        assert (await ac.post(
            f"/api/chat/threads/{main_id}/messages", headers=bot_h, json={"parent_id": None, "text": "插进主对话"},
        )).status_code == 404
        async with server.state.pool.acquire() as c:
            await c.execute("UPDATE api_keys SET scopes = ARRAY['write','sealed']::text[] WHERE name='grokbot' AND revoked_at IS NULL")
        assert (await ac.get("/api/chat/models", headers=bot_h)).status_code == 403
        assert (await ac.get(f"/api/chat/threads/{made['id']}", headers=bot_h)).status_code == 403


def _mcp_body(response) -> tuple[str, object]:
    res = response.json().get("result", {})
    text = "".join(part.get("text", "") for part in res.get("content", []))
    if res.get("isError"):
        return "error", text
    body = res.get("structuredContent")
    if body is None and text:
        try:
            body = json.loads(text)
        except json.JSONDecodeError:
            body = {"text": text}
    return "ok", body or {}


@pytest.mark.asyncio(loop_scope="session")
async def test_real_bridge_narrows_agent_turn_and_keeps_it_on_followups(pool, clean, settings, monkeypatch):
    """走真的 brain.start / 收件箱 / MCP 工具层，不用假 brain。

    以前代理对话把 caller_scopes 设成 None，scoped_principal 就跳过收窄，这一轮用上虹夏桥接钥匙的全部权限。
    """
    gw = Gateway()
    monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 0.01)
    async with pool.acquire() as c:
        her = await create_key(c, "nijika-bridge", ["read", "write", "sealed", "mail", "nijika"])
        bot = await create_key(c, "narrow-bot", ["read", "write", "agent_chat"])
    bot_h = {"Authorization": f"Bearer {bot}"}
    async with running(settings, monkeypatch, gw) as ac:
        async with server.state.pool.acquire() as c:
            await c.execute("UPDATE nijika_bridge_state SET host='wsl-nijika', last_seen_at=now() WHERE id=1")
        made = (await ac.post("/api/chat/threads", headers=bot_h)).json()["thread"]
        who = Principal("key", "narrow-bot", frozenset({"read", "write", "agent_chat"}))
        job = await plain_chat.start_turn(
            who, made["id"], None, "看看我的日记和邮件", [], "", plain_chat._agent_extra(who),
        )
        assert not isinstance(job, Response)
        await until(lambda: job.run_id is not None, timeout=8)
        run_id = int(job.run_id)
        claimed = (await nijika_bridge.poll_and_claim(
            server.state.pool, server.state.sealer, host="wsl-nijika", wait_sec=0, lane="chat",
        ))["task"]
        assert claimed is not None and claimed["run_id"] == run_id
        assert "pulse_header" not in claimed["context"] and "memory_pack" not in claimed["context"]
        assert "standing_notes" not in claimed["context"]
        task_id = claimed["task_id"]
        async with server.state.pool.acquire() as c:
            prompt = server.state.sealer.open(await c.fetchval("SELECT content FROM nijika_inbox WHERE id=$1", task_id))
            assert "agent:narrow-bot" in prompt and "不是用户本人" in prompt
            stored = json.loads(server.state.sealer.open(
                await c.fetchval("SELECT request_context FROM butler_runs WHERE id=$1", run_id)))
            assert set(stored["_caller_scopes"]) == {"read", "write", "agent_chat"}
            scopes = await nijika_bridge.active_caller_scopes(c, server.state.sealer, explicit_run_id=run_id)
            bridge = Principal("key", "nijika-bridge", frozenset({"read", "write", "sealed", "mail", "nijika"}))
            narrowed = await nijika_mcp.scoped_principal(c, server.state, bridge, explicit_run_id=run_id)
        assert scopes == frozenset({"read", "write", "agent_chat"})
        assert scopes is not None
        assert "mail" not in narrowed.scopes and "sealed" not in narrowed.scopes
        assert not auth.allows(narrowed, "mail") and not auth.allows(narrowed, "sealed_data")
        assert auth.allows(bridge, "mail") and auth.allows(bridge, "sealed_data")

        bridge_h = {
            "Authorization": f"Bearer {her}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "X-Hakoniwa-Bridge-Task": str(task_id),
            "X-Hakoniwa-Bridge-Run": str(run_id),
        }

        async def call(tool: str, args: dict, headers: dict | None = None):
            response = await ac.post("/mcp", headers=headers or bridge_h, json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": tool, "arguments": args},
            })
            assert response.status_code == 200, response.text
            return _mcp_body(response)

        status, err = await call("mail_info", {})
        assert status == "error" and "mail" in str(err)
        status, err = await call("hakoniwa_list", {"collection": "journal"})
        assert status == "error" and "封存" in str(err)
        status, err = await call("hakoniwa_nijika_sanctuary", {"op": "list"})
        assert status == "error" and "自留地" in str(err)
        status, body = await call("hakoniwa_nijika_portrait", {"op": "confirm", "item_id": 1, "quotes": ["对"]})
        assert status == "error" or (isinstance(body, dict) and body.get("ok") is False)
        status, body = await call("hakoniwa_subconscious", {"task": "去读他的日记"})
        assert status == "error" or (isinstance(body, dict) and body.get("ok") is False)
        async with server.state.pool.acquire() as c:
            assert await c.fetchval("SELECT count(*) FROM nijika_inbox WHERE sender='subconscious'") == 0
            child = await nijika_bridge.enqueue_task(
                c, server.state.sealer, task_kind="agent_note", prompt="后台接着查",
                sender="subconscious", job="subconscious",
                context={
                    "actor": "key:narrow-bot",
                    "agent_chat": True,
                    "_caller_scopes": sorted(scopes),
                    "wake": {"trusted_input": False, "allow_silence": True},
                },
            )
            await c.execute("UPDATE nijika_inbox SET bridge_status='claimed', claimed_at=now() WHERE id=$1", child)
            child_scopes = await nijika_bridge.active_caller_scopes(
                c, server.state.sealer, explicit_task_id=child, lane="bg",
            )
        assert child_scopes == scopes
        child_h = {
            "Authorization": f"Bearer {her}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "X-Hakoniwa-Bridge-Task": str(child),
            "X-Hakoniwa-Bridge-Lane": "bg",
        }
        status, err = await call("mail_info", {}, child_h)
        assert status == "error" and "mail" in str(err)
        status, err = await call("hakoniwa_list", {"collection": "journal"}, child_h)
        assert status == "error" and "封存" in str(err)

        monkeypatch.setattr("hakoniwa.chat_bridge_runtime.HOURLY_LIMIT", 1)
        with pytest.raises(ButlerOff):
            await server.state.brain.start(
                "ask", "key:narrow-bot", "再来一轮",
                context={"agent_chat": True, "actor": "key:narrow-bot", "_caller_scopes": sorted(scopes)},
            )
        owner_run = await server.state.brain.start("ask", "owner", "本人不受这把钥匙的上限")
        assert isinstance(owner_run, int)

        async with server.state.pool.acquire() as c:
            await c.execute(
                "UPDATE butler_runs SET status='cancelled', finished_at=now() WHERE status='running' AND id = ANY($1::bigint[])",
                [run_id, owner_run],
            )
        await asyncio.wait_for(job.settled.wait(), 5)
