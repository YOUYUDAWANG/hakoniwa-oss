"""计划阶段 2.3（用户 11-16 选了「A 左下角」，年轮 ref）：她先开口、他还没看的话，在新空间台面左下角挂一句。
挂的是那段对话里她最后一句话的第一句，带「看看」「晚点」；节制和旧的角落一句同一套：
三小时内不重复、看过之后没有新的不再说、连着三次没人理停一周；记进 nijika_offers 的不带内容（对话是封存的）。"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from starlette.testclient import TestClient

from hakoniwa import offers, plain_chat, say, server

from test_butler import FakeLLM, make_brain

OWNER = "owner:test"


async def _age(c, hours):
    """把已经记下的「出现」和对话的未读时间一起往前挪，等于时间过去了这么久。"""
    await c.execute("UPDATE nijika_offers SET shown_at = shown_at - make_interval(hours => $1)", hours)
    await c.execute("UPDATE chat_threads SET unread_at = unread_at - make_interval(hours => $1) WHERE unread_at IS NOT NULL", hours)


@pytest.mark.asyncio(loop_scope="session")
async def test_her_line_is_her_first_sentence_and_keeps_it_out_of_the_log(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    sealer = brain.env().sealer
    now = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        assert (await say.her_line(c, sealer, OWNER, now))["offer"] is None                        # 她没先开口：不说
        assert await plain_chat.post_from_her(c, sealer, text="（不打扰）") is None                   # 「不打扰」不写进对话，也不挂
        assert (await say.her_line(c, sealer, OWNER, now))["offer"] is None
        posted = await plain_chat.post_from_her(c, sealer, text="铃木老师那封信这周内要回。草稿我拟好了，你看一眼就能发。")
        one = (await say.her_line(c, sealer, OWNER, now))["offer"]
        assert one["line"] == "铃木老师那封信这周内要回。" and one["thread_id"] == posted["thread_id"]
        assert [o["label"] for o in one["options"]] == ["看看", "晚点"] and one["kind"] == "say.pending"
        row = await c.fetchrow("SELECT line, outcome FROM nijika_offers WHERE id=$1", one["id"])
        assert row["line"] == "她先开口找你" and "铃木" not in row["line"] and row["outcome"] == "shown"
        # 2026-11-23 解绑：不再受 3 小时冷却封口，未读消息仍在时如实展示，读完（unread_at=NULL）自然消失
        again = await say.her_line(c, sealer, OWNER, now)
        assert again["offer"] is not None and again["offer"]["line"] == "铃木老师那封信这周内要回。"
        await c.execute("UPDATE chat_threads SET unread_at=NULL")                                  # 他打开那段看过了
        await _age(c, 4)
        assert (await say.her_line(c, sealer, OWNER, now))["offer"] is None


@pytest.mark.asyncio(loop_scope="session")
async def test_her_line_after_look_waits_for_something_new_and_pauses_after_three_ignores(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    sealer = brain.env().sealer
    now = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        await plain_chat.post_from_her(c, sealer, text="周六晚上我回来看你图表做到哪了。")
        first = (await say.her_line(c, sealer, OWNER, now))["offer"]
        assert await offers.decide(c, OWNER, first["id"], "adopted", "say.open")                   # 点了「看看」
        await _age(c, 5)
        # 2026-11-23 解绑：只要该段对话仍未读就不被旧 7 天/冷却门禁静音；新消息会更新为最新一句
        still = await say.her_line(c, sealer, OWNER, now)
        assert still["offer"] is not None and still["offer"]["line"] == "周六晚上我回来看你图表做到哪了。"
        await plain_chat.post_from_her(c, sealer, text="Netflix 那笔币种记错了，我改成日元了。")
        newer = (await say.her_line(c, sealer, OWNER, now))["offer"]
        assert newer["line"] == "Netflix 那笔币种记错了，我改成日元了。"
        ids = [newer["id"]]
        for _ in range(3):                                                                         # 连着三次没人理也不再封口一周
            await offers.decide(c, OWNER, ids[-1], "ignored")
            await _age(c, 4)
            await plain_chat.post_from_her(c, sealer, text="还有一件事。")
            ids.append((await say.her_line(c, sealer, OWNER, now))["offer"]["id"])
        assert len(ids) == 4


@pytest.mark.asyncio(loop_scope="session")
async def test_her_line_endpoint_and_later(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    async with pool.acquire() as c:
        await plain_chat.post_from_her(c, brain.env().sealer, text="铃木老师那封信这周内要回。")
    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        r = tc.post("/api/say/her", json={}, headers=h)
        assert r.status_code == 200, r.text
        o = r.json()["offer"]
        assert o["line"] == "铃木老师那封信这周内要回。" and isinstance(o["thread_id"], int)
        assert tc.post(f"/api/offers/{o['id']}", json={"outcome": "rejected", "action": "say.later"}, headers=h).json() == {"ok": True}
        # 点了晚点不再触发 3 小时硬锁；等真正读过对话后才消失
        later = tc.post("/api/say/her", json={}, headers=h).json()
        assert later["offer"] is not None and later["offer"]["line"] == "铃木老师那封信这周内要回。"


def test_her_line_frontend_behavior():
    """台面那一句的前端（hakoniwa/static/space/her-line.js，壳子里 space-shell.js 接上）：能挂时才去问、点「看看」进那段对话、
    「晚点」记拒绝、呼出对话栏就收起。"""
    import subprocess
    from pathlib import Path
    r = subprocess.run(["node", str(Path(__file__).parent / "space_her_line_behavior.mjs")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
    shell = (Path(__file__).parents[1] / "hakoniwa" / "static" / "space" / "space-shell.js").read_text(encoding="utf-8")
    assert "createHerLine" in shell and "herLine?.hide()" in shell and "activePosture === 'desk'" in shell
