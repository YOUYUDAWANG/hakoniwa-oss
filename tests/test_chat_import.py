"""以前的对话并进新对话页的列表（hakoniwa/plain_chat.py 的 import_legacy，迁移 094）。

2026-11-15 新对话页接进顶部导航、替换旧的整页对话。旧的整页对话和台面就地气泡的每一轮都在 butler_runs 里，
气泡以后还会接着往那里产生新的对话。新页面的列表要是唯一的一份：这些轮并成 chat_threads / chat_messages。
这里往 butler_runs 里直接摆几段旧对话（有分支、失败、取消、还在跑的、带旧附件的、她做过事的），用真的 brain 读它们。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from hakoniwa import plain_chat, server

from test_plain_chat import Gateway, chat_clean, names, parse, read, running, say, started, use_fake_brain  # noqa: F401  chat_clean 是夹具

T0 = datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)


async def legacy(c, seal, text, answer="", *, parent=None, status="done", error="", job="ask", trigger="owner", minute=0, context=None, transcript=None) -> int:
    """往 butler_runs 里摆一轮旧对话，和整页对话、气泡当时写进去的是同一种形状。"""
    at = T0 + timedelta(minutes=minute)
    return await c.fetchval(
        """INSERT INTO butler_runs(job, trigger, model, status, input, summary, error, thread_id, started_at, finished_at, request_context, transcript)
           VALUES ($1, $2, 'hermes-nijika', $3, $4, $5, $6, $7, $8, $9, $10, $11) RETURNING id""",
        job, trigger, status, seal.seal(text) if text else "", seal.seal(answer) if answer else "", error, parent, at,
        None if status == "running" else at + timedelta(seconds=40),
        seal.seal(json.dumps(context, ensure_ascii=False)) if context else "", seal.seal(json.dumps(transcript, ensure_ascii=False)) if transcript else "")


def texts(parts) -> str:
    return "".join(p["text"] for p in parts if p["type"] == "text")


@pytest.mark.asyncio(loop_scope="session")
async def test_old_conversations_are_merged_into_the_one_list_and_can_be_continued(pool, chat_clean, settings, monkeypatch):
    from hakoniwa.seal import Sealer
    seal = Sealer(settings.seal_key.get_secret_value())
    att = uuid.uuid4()
    async with pool.acquire() as c:
        # 甲：有分支（改写过第二句）、有失败的一轮、有被停下的一轮；有他自己起的标题
        r1 = await legacy(c, seal, "东京塔多高", "333 米。", minute=0)
        r2 = await legacy(c, seal, "晴空塔呢", "634 米。", parent=r1, minute=1)
        r3 = await legacy(c, seal, "改问：大阪城呢", "", parent=r1, status="failed", error="等待助手书房响应超时：她那边 4 分钟没有任何进展", minute=2)
        r4 = await legacy(c, seal, "哪个更高", "写到一半", parent=r2, status="cancelled", minute=3)
        await c.execute("INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'owner:test')", f"chat_title:{r1}", seal.seal("塔的高度"))
        # 乙：她做过事（做了作品、写了日历）、他当时带了旧附件；归档了
        await c.execute("INSERT INTO chat_attachments(id, actor, name, extracted, method, chars) VALUES ($1, 'owner:test', $2, $3, 'text', 4)",
                        att, seal.seal("发票.png"), seal.seal("一共三千"))
        transcript = [
            {"role": "assistant", "tool_calls": [
                {"id": "c1", "function": {"name": "hakoniwa_nijika_sanctuary", "arguments": json.dumps({"op": "create", "slug": "tooth-card"})}},
                {"id": "c2", "function": {"name": "record", "arguments": json.dumps({"action": {"type": "schedule_add", "date": "2026-11-20"}})}}]},
            {"role": "tool", "tool_call_id": "c1", "content": json.dumps({"ok": True})},
            {"role": "tool", "tool_call_id": "c2", "content": json.dumps({"ok": True})},
        ]
        r5 = await legacy(c, seal, "周五看牙，记一下", "记好了。", minute=10, context={"attachments": [str(att)]}, transcript=transcript)
        await c.execute("INSERT INTO settings(key, value, updated_by) VALUES ($1, '1', 'owner:test')", f"chat_archived:{r5}")
        # 不算他和她的对话：定时任务跑的、别的 agent 经 key 问的、整理这类不是说话的轮
        r6 = await legacy(c, seal, "早报", "早。", trigger="schedule", minute=11)
        r7 = await legacy(c, seal, "", "整理好了", job="organize", minute=12)
        await legacy(c, seal, "外面的 agent 问的", "答了", trigger="key:codex", minute=13)
        # 接在一轮「不算对话」后面的：自己成一段
        r8 = await legacy(c, seal, "刚才整理了什么", "整理了三件事。", parent=r7, minute=14)
        # 按钮触发、带着专注上下文的那种输入
        r10 = await legacy(c, seal, "【意图】帮我看看这首歌\n【当前专注上下文】桌面应用「听歌」。\n设计说明：帮我看看这首歌", "这首是城市流行。", minute=21)

    gw = Gateway()
    async with running(settings, monkeypatch, gw) as ac:
        brain = server.state.brain                                           # 真的 brain：并旧对话读的是它给的快照
        monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 0.01)
        # 启动时已经并好了：列表是唯一的一份，按最后说话的时间排；归档的在归档里
        listed = (await ac.get("/api/chat/threads")).json()["threads"]
        by_title = {t["title"] or t["preview"]: t for t in listed}
        # 没名字的旧对话用他说的第一句当名字（线上并进来的 43 段里 37 段没名字，列表里显示成了她回答的开头）
        assert [t["title"] or t["preview"] for t in listed] == ["帮我看看这首歌", "刚才整理了什么", "塔的高度"]
        a = by_title["塔的高度"]["id"]
        archived = (await ac.get("/api/chat/threads?archived=1")).json()["threads"]
        assert len(archived) == 1 and archived[0]["preview"] == "记好了。"
        b = archived[0]["id"]
        async with server.state.pool.acquire() as c:
            roots = {r["legacy_root"]: r for r in await c.fetch("SELECT * FROM chat_threads")}
            assert set(roots) == {r1, r5, r8, r10}                             # 定时任务、key 问的、整理那一轮都没并
            assert roots[r1]["title"].startswith("enc:v1:") and roots[r1]["created_at"] == T0
            assert roots[r1]["updated_at"] == T0 + timedelta(minutes=3, seconds=40) and roots[r5]["archived"] is True
            assert await c.fetchval("SELECT count(*) FROM chat_messages WHERE run_id = ANY($1::bigint[])", [r6, r7]) == 0
            assert all(p.startswith("enc:v1:") for p in [r["parts"] for r in await c.fetch("SELECT parts FROM chat_messages WHERE parts <> ''")])
            run_of = {r["id"]: r["run_id"] for r in await c.fetch("SELECT id, run_id FROM chat_messages")}

        # 甲：每轮一条他的话、一条她的回答，按原来的树挂；失败和被停下的照实
        tree = (await ac.get(f"/api/chat/threads/{a}")).json()["messages"]
        by_run = {run_of[m["id"]]: m for m in tree if m["role"] == "assistant"}
        said = {m["id"]: m for m in tree if m["role"] == "user"}
        assert len(tree) == 8 and set(by_run) == {r1, r2, r3, r4}
        u = {rid: said[by_run[rid]["parent_id"]] for rid in by_run}
        assert [texts(u[r]["parts"]) for r in (r1, r2, r3, r4)] == ["东京塔多高", "晴空塔呢", "改问：大阪城呢", "哪个更高"]
        assert u[r1]["parent_id"] is None and u[r2]["parent_id"] == by_run[r1]["id"] == u[r3]["parent_id"] and u[r4]["parent_id"] == by_run[r2]["id"]
        assert by_run[r1]["status"] == "done" and by_run[r1]["parts"] == [{"type": "text", "text": "333 米。"}] and by_run[r1]["speaker"] == "nijika"
        assert by_run[r3]["status"] == "failed" and by_run[r3]["parts"] == []
        assert by_run[r3]["error"] == "这一轮没跑通：等待助手书房响应超时：她那边 4 分钟没有任何进展。你的话已经收到，可以再说一遍。"
        assert by_run[r4]["status"] == "stopped" and by_run[r4]["parts"] == [{"type": "text", "text": "写到一半"}]
        assert by_run[r1]["created_at"].startswith("2026-11-10T09:00:00")       # 时间是那一轮自己的时间

        # 乙：她做过的事照样能点；他当时带的旧附件只留一句文件名
        tree_b = (await ac.get(f"/api/chat/threads/{b}")).json()["messages"]
        assert texts(tree_b[0]["parts"]) == "周五看牙，记一下\n\n（当时带的附件：发票.png）"
        kinds = [p["type"] for p in tree_b[1]["parts"]]
        assert kinds == ["tool", "text", "page", "goto"]
        assert tree_b[1]["parts"][2:] == [{"type": "page", "slug": "tooth-card"}, {"type": "goto", "page": "calendar", "label": "日历", "date": "2026-11-20"}]
        # 带着专注上下文的那种输入，显示的是他的话
        song = (await ac.get(f"/api/chat/threads/{by_title['帮我看看这首歌']['id']}")).json()["messages"]
        assert texts(song[0]["parts"]) == "帮我看看这首歌"

        # 再跑多少遍都一样：不重复并，不改已经并过来的
        async with server.state.pool.acquire() as c:
            before = await c.fetchval("SELECT count(*) FROM chat_messages")
        assert await plain_chat.import_legacy(force=True) == {"threads": 0, "turns": 0, "settled": 0}
        assert await plain_chat.import_legacy() == {"threads": 0, "turns": 0, "settled": 0}
        async with server.state.pool.acquire() as c:
            assert await c.fetchval("SELECT count(*) FROM chat_messages") == before == 14 and await c.fetchval("SELECT count(*) FROM chat_threads") == 4
            assert await c.fetchval("SELECT value FROM settings WHERE key='chat.import_cursor'") == str(r10)

        # 气泡的「整页」：拿旧对话的根（或里面任意一轮）的编号找到并过来的那一段
        assert (await ac.get(f"/api/chat/threads/by-root/{r1}")).json()["thread"]["id"] == a
        assert (await ac.get(f"/api/chat/threads/by-root/{r4}")).json()["thread"]["id"] == a
        assert (await ac.get("/api/chat/threads/by-root/999999")).status_code == 404
        assert (await ac.get(f"/api/chat/threads/by-root/{r6}")).status_code == 404

        # 气泡里刚说、她还在答的一轮：取列表时并成「还没答完」，打开时照常盯上，她答完就收尾
        async with server.state.pool.acquire() as c:
            r9 = await legacy(c, seal, "慢慢查", status="running", minute=30)
        newest = (await ac.get("/api/chat/threads")).json()["threads"][0]
        assert newest["preview"] == "慢慢查"
        waiting = (await ac.get(f"/api/chat/threads/{newest['id']}")).json()["messages"]
        assert [m["status"] for m in waiting] == ["done", "streaming"]
        async with server.state.pool.acquire() as c:
            assert await c.fetchval("SELECT run_id FROM chat_messages WHERE id=$1", waiting[1]["id"]) == r9
        follow = asyncio.create_task(ac.get(f"/api/chat/messages/{waiting[1]['id']}/events"))
        await asyncio.sleep(0.1)
        async with server.state.pool.acquire() as c:
            await c.execute("UPDATE butler_runs SET status='done', summary=$2, finished_at=now() WHERE id=$1", r9, seal.seal("查完了。"))
        ev = parse((await asyncio.wait_for(follow, 5)).text)
        assert names(ev)[-1] == "done" and "title" not in names(ev) and ev[-1][2]["message"]["parts"] == [{"type": "text", "text": "查完了。"}]   # 并进来时已经用他的第一句起了名，答完不再另起

        # 气泡里又接着聊了一轮：取列表时并进来，那一段按这一轮的时间往前排（刚才答完的那段是此刻，排它前面）
        async with server.state.pool.acquire() as c:
            await legacy(c, seal, "那富士山呢", "3776 米。", parent=r2, minute=60)
        again = (await ac.get("/api/chat/threads")).json()["threads"]
        assert [t["id"] for t in again[:2]] == [newest["id"], a] and again[1]["preview"] == "3776 米。"
        tree = (await ac.get(f"/api/chat/threads/{a}")).json()["messages"]
        assert len(tree) == 10 and texts(tree[-2]["parts"]) == "那富士山呢" and tree[-2]["parent_id"] == by_run[r2]["id"]   # 和「哪个更高」是同一句下面的两支

        # 气泡里刚说、还在跑、没人打开过；后来她答完了：下次取列表时照她的结果补上，不会一直挂着「还没答完」
        async with server.state.pool.acquire() as c:
            r12 = await legacy(c, seal, "顺便问一句", status="running", minute=61)
        await ac.get("/api/chat/threads")
        async with server.state.pool.acquire() as c:
            assert await c.fetchval("SELECT status FROM chat_messages WHERE run_id=$1", r12) == "streaming"
            await c.execute("UPDATE butler_runs SET status='failed', error='服务重启，这一轮没跑完', finished_at=now() WHERE id=$1", r12)
        await ac.get("/api/chat/threads")
        async with server.state.pool.acquire() as c:
            row = await c.fetchrow("SELECT status, error FROM chat_messages WHERE run_id=$1", r12)
        assert row["status"] == "failed" and "服务重启，这一轮没跑完" in row["error"]

        # 并过来的对话能接着聊：接的是那一支最后一轮
        fake = use_fake_brain(monkeypatch)
        last = next(m for m in tree if m["role"] == "assistant" and run_of.get(m["id"]) == r4)
        task = say(ac, a, "那我周末去晴空塔", parent=last["id"])
        s1 = await started(fake, 1)
        assert s1["thread_id"] == r4 and s1["text"] == "那我周末去晴空塔"
        fake.finish(s1["run"], answer="好，记得带相机。")
        assert names(await read(task))[-1] == "done"                          # 已经有名字的那段不再起标题
        monkeypatch.setattr(server.state, "brain", brain)
        assert await plain_chat.import_legacy(force=True) == {"threads": 0, "turns": 0, "settled": 0}
