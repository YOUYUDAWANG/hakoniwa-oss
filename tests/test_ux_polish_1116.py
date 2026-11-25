"""2026-11-16 UX 打磨：过时「等你定」曲绘提案收起；【验收】会话不进默认列表；
等你定 sampled_at；听歌页 / 与底册 ⌘/ 分流；气泡发送键可停下。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

from hakoniwa import server
from hakoniwa import confirm_cards as items
from hakoniwa.seal import Sealer


def test_obsolete_song_art_cover_patch_removed():
    """Wave B 已彻底删除一次性硬编码过时提案补丁 obsolete_song_art_cover / expire_obsolete。"""
    assert not hasattr(items, "obsolete_song_art_cover")
    assert not hasattr(items, "expire_obsolete")


@pytest.mark.asyncio(loop_scope="session")
async def test_pending_returns_open_cards_without_hardcoded_obsolete_sweep(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    d = datetime.now(ZoneInfo(settings.timezone)).date()
    async with pool.acquire() as c:
        keep = await items.create(
            c, sealer, run_id=None, key="ux:keep-other", mode="suggested", kind="整理",
            title="两篇重复的日记，建议留完整那篇", why="",
            action={"type": "none"}, status="open", did="比对过了", due=d + timedelta(days=1),
            choices=[{"label": "留完整那篇", "does": "accept"}, {"label": "两篇都留", "does": "reject"}],
            recommend=1)
        pending = await items.pending(c, sealer, d)

    assert [i["id"] for i in pending] == [keep]


@pytest.mark.asyncio(loop_scope="session")
async def test_chat_threads_hide_probe_sessions(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())

    def parts(text: str) -> str:
        return sealer.seal(json.dumps([{"type": "text", "text": text}], ensure_ascii=False))

    async with pool.acquire() as c:
        probe = await c.fetchval(
            "INSERT INTO chat_threads(title, archived) VALUES ($1, false) RETURNING id",
            sealer.seal("验收查询今日日"))
        real = await c.fetchval(
            "INSERT INTO chat_threads(title, archived) VALUES ($1, false) RETURNING id",
            sealer.seal("周末去箱根"))
        for tid, text in (
            (probe, "【验收】查一下今天的日程"),
            (real, "周末想去箱根，帮我看看天气"),
        ):
            await c.execute(
                """INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, finished_at)
                   VALUES ($1, NULL, 'user', 'user', $2, 'done', now())""",
                tid, parts(text))

    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        listed = tc.get("/api/chat/threads", headers=h).json()["threads"]
        ids = [t["id"] for t in listed]
        assert real in ids and probe not in ids
        with_probe = tc.get("/api/chat/threads", params={"include_probe": "1"}, headers=h).json()["threads"]
        assert {t["id"] for t in with_probe} >= {probe, real}


@pytest.mark.asyncio(loop_scope="session")
async def test_her_thread_and_threads_he_spoke_in_are_not_hidden_as_probe(pool, clean, settings):
    """回归（2026-11-22）：「助手找你」那一段最早的一句碰巧是 agent 的【验收】，整段被当成验收会话藏了：
    她先开口的话他在列表和搜索里都找不到，顶栏却亮着「她有新话」。
    只有他本人一句都没说过的才算验收会话；「助手找你」那一段任何时候都不藏。"""
    from hakoniwa import plain_chat
    sealer = Sealer(settings.seal_key.get_secret_value())

    def parts(text: str) -> str:
        return sealer.seal(json.dumps([{"type": "text", "text": text}], ensure_ascii=False))

    async def say(c, tid: int, role: str, text: str) -> None:
        await c.execute(
            """INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, finished_at)
               VALUES ($1, NULL, $2, $3, $4, 'done', now())""",
            tid, role, "user" if role == "user" else "nijika", parts(text))

    async with pool.acquire() as c:
        her = await plain_chat.her_thread(c, sealer)
        await say(c, her, "user", "【验收】这首歌是谁唱的")
        await say(c, her, "assistant", "郭子豪请你进他的工作空间，要不要接？")
        await c.execute("UPDATE chat_threads SET unread_at=now() WHERE id=$1", her)
        mixed = await c.fetchval("INSERT INTO chat_threads(title) VALUES ($1) RETURNING id", sealer.seal("煤炉发货"))
        await say(c, mixed, "user", "【验收】煤炉有没有要寄的")
        await say(c, mixed, "user", "那三张女武神今晚寄掉")
        probe = await c.fetchval("INSERT INTO chat_threads(title) VALUES ($1) RETURNING id", sealer.seal("收到"))
        await say(c, probe, "user", "【验收】只看一眼")
        await say(c, probe, "assistant", "收到")

    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        listed = tc.get("/api/chat/threads", headers=h).json()["threads"]
        ids = [t["id"] for t in listed]
        assert her in ids and mixed in ids and probe not in ids
        assert next(t for t in listed if t["id"] == her)["unread"] is True
        found = tc.get("/api/chat/threads", params={"q": "工作空间"}, headers=h).json()["threads"]
        assert [t["id"] for t in found] == [her]
        assert [t["id"] for t in tc.get("/api/chat/threads", params={"q": "女武神"}, headers=h).json()["threads"]] == [mixed]
