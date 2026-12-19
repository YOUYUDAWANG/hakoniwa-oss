"""虹夏对用户的理解（2026-11-10 阶段 B）：每条必须有设计约定当依据，用户能说对、不对、别记；会过期；只给本人和虹夏看。模型是假的。"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

from hakoniwa import context_builder, nijika_bridge, nijika_mcp, portrait, server
from hakoniwa.auth import Principal, create_key
from hakoniwa import chat_bridge_runtime as jobs
from hakoniwa.seal import Sealer

from test_butler import FakeLLM, make_brain
from test_daytalk import said

TZ = ZoneInfo("Asia/Tokyo")
TODAY = date(2026, 11, 8)
SAID = "最近一做音乐播放器就停不下来，论文反而完全不想碰"


def at(hour: int, minute: int = 0, day: date = TODAY) -> datetime:
    return datetime.combine(day, time(hour, minute), TZ)


@pytest.mark.asyncio(loop_scope="session")
async def test_chat_correction_survives_until_the_next_related_conversation(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    st = SimpleNamespace(pool=pool, sealer=sealer, settings=settings, nenrin=None,
                         brain=SimpleNamespace(now_fn=lambda: at(15)))
    who = Principal(kind="key", name="bridge", scopes=frozenset({"nijika"}), via="test")
    words = "是以前的想法了"
    async with pool.acquire() as conn:
        old = await conn.fetchval("""INSERT INTO portrait_items(facet,text,quotes,status,seen_at,created_on)
            VALUES ('want',$1,$2,'confirmed',$3,$3) RETURNING id""", sealer.seal("想每天练钢琴"), sealer.seal("[]"), TODAY)
        rid = await conn.fetchval("INSERT INTO butler_runs(job,trigger,input) VALUES ('ask','owner',$1) RETURNING id", sealer.seal(words))
        tid = await conn.fetchval("""INSERT INTO nijika_inbox(sender,task_kind,bridge_status,run_id)
            VALUES ('owner','user_chat','claimed',$1) RETURNING id""", rid)

    async def respond(lane, quote):
        token = nijika_bridge.set_mcp_turn_meta({"task_id": tid, "run_id": rid, "lane": lane})
        try:
            return await nijika_mcp.nijika_portrait_op(st, who, op="correct", item_id=old, quotes=[quote])
        finally:
            nijika_bridge.reset_mcp_turn_meta(token)

    assert not (await respond("bg", words))["ok"]
    assert (await respond("chat", words))["ok"]
    async with pool.acquire() as conn:
        await context_builder.observe_incremental(conn, sealer, TODAY)
        built = await context_builder.build_for_user_chat(conn, sealer, user_text="我说过练钢琴的事吗", today_d=TODAY, mode="inject")
        joined_obs = "\n".join(built.observations)
        assert "想每天练钢琴" not in joined_obs
        profile = await portrait.block(conn, sealer, TODAY)
        assert "纠正了旧判断「想每天练钢琴」" in profile and words in profile
        child, = await portrait.listing(conn, sealer, TODAY)
        assert child["quotes"][0]["quote"] == words and not child["share"]
        await conn.execute("UPDATE butler_runs SET status='done' WHERE id=$1", rid)
    assert not (await respond("chat", words))["ok"]


@pytest.mark.asyncio(loop_scope="session")
async def test_portrait_api_is_for_the_owner_only(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        pid = await c.fetchval("INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on) VALUES ('focus', $1, $2, 'proposed', CURRENT_DATE, CURRENT_DATE) RETURNING id",
                               sealer.seal("最近心思在音乐播放器上"), sealer.seal(json.dumps([{"quote": "一做音乐播放器就停不下来", "kind": "talk", "date": "2026-11-08"}], ensure_ascii=False)))
        key = await create_key(c, "agent-k", ["read", "write", "sealed"])
    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        assert tc.get("/api/portrait", headers={"Authorization": f"Bearer {key}"}).status_code == 403     # key 再大也看不了
        assert tc.post(f"/api/portrait/{pid}", json={"verdict": "confirm"}, headers={"Authorization": f"Bearer {key}"}).status_code == 403
        got = tc.get("/api/portrait").json()
        assert got["items"][0]["text"] == "最近心思在音乐播放器上" and got["items"][0]["quotes"][0]["quote"] == "一做音乐播放器就停不下来"
        assert got["facets"]["health"]["can_share"] is False
        assert tc.post(f"/api/portrait/{pid}", json={"share": True}).status_code == 400                     # 没确认不能共享
        assert tc.post(f"/api/portrait/{pid}", json={"verdict": "confirm"}).json()["item"]["status"] == "confirmed"
        assert tc.post(f"/api/portrait/{pid}", json={"share": True}).json()["item"]["share"] is True
        assert tc.post(f"/api/portrait/{pid}", json={"verdict": "correct"}).status_code == 400              # 已处理过；说不对也得带原话
        assert tc.post(f"/api/portrait/{pid}", json={}).status_code == 400


class StubNenrin:
    def __init__(self):
        self.writes: list[dict] = []
        self.down = False

    async def write_fact(self, **a):
        if self.down:
            raise RuntimeError("年轮连不上")
        self.writes.append(a)
        return {"fact": {"id": 500 + len(self.writes), "version": 1}}


@pytest.mark.asyncio(loop_scope="session")
async def test_confirmed_and_shared_understanding_reaches_every_agent_and_can_be_taken_back(pool, clean, settings):
    """阶段 D（用户 2026-11-10「四步都做」）：确认过且打开共享的理解写进年轮身份槽位；又被印证就续期；关掉、过期就收回；
    没确认的、没打开的、不许共享的类别一条都不出去；年轮连不上时本地不变，下一轮补上。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    nen = StubNenrin()
    async with pool.acquire() as c:
        async def put(facet, text, status="confirmed", share=False, days_ago=0):
            return await c.fetchval("INSERT INTO portrait_items(facet, text, quotes, status, share, seen_at, created_on) VALUES ($1,$2,$3,$4,$5,$6,$6) RETURNING id",
                                    facet, sealer.seal(text), sealer.seal(json.dumps([{"quote": "这句是依据", "kind": "talk", "date": TODAY.isoformat()}], ensure_ascii=False)),
                                    status, share, TODAY - timedelta(days=days_ago))
        focus = await put("focus", "最近心思在音乐播放器上", share=True)
        drive = await put("drive", "有人管着时更有干劲", share=True)
        await put("drive", "做东西时有劲", share=False)                    # 没打开
        await put("state", "最近很累", status="proposed", share=True)      # 没确认（正常打不开，直接改库也出不去）
        await put("health", "睡得少", share=True)                          # 不许共享的类别
        nen.down = True
        r = await portrait.sync_shared(c, sealer, nen, TODAY)
        assert r["written"] == [] and len(r["errors"]) == 2 and await c.fetchval("SELECT count(nenrin_fact) FROM portrait_items") == 0
        nen.down = False
        r = await portrait.sync_shared(c, sealer, nen, TODAY)
        assert r["written"] == [focus, drive] and r["errors"] == []
        w = {x["slot"]["slot"]: x for x in nen.writes}
        assert set(w) == {"user.current_focus", "user.drive"}
        f = w["user.current_focus"]
        assert f["project"] == "用户画像与偏好" and f["source_kind"] == "agent_report" and f["slot"]["subject"] == "用户" and f["slot"]["value"] in f["text"] and "用户" in f["text"]
        assert f["until"] == (TODAY + timedelta(days=14)).isoformat() and w["user.drive"]["until"] is None and f["source_quote"] == "这句是依据"
        assert (await portrait.sync_shared(c, sealer, nen, TODAY))["written"] == [] and len(nen.writes) == 2      # 没变化不重写
        assert (await portrait.get(c, sealer, focus))["in_nenrin"] is True
        # 过了几天又被印证：续期，取代旧的那条
        await c.execute("UPDATE portrait_items SET seen_at=$2 WHERE id=$1", focus, TODAY + timedelta(days=5))
        await portrait.sync_shared(c, sealer, nen, TODAY + timedelta(days=5))
        assert nen.writes[-1]["supersedes"] == 501 and nen.writes[-1]["until"] == (TODAY + timedelta(days=19)).isoformat()
        # 用户关掉共享：收回，换成一条当天到期、不带内容的说明
        await portrait.set_share(c, sealer, drive, False)
        r = await portrait.sync_shared(c, sealer, nen, TODAY + timedelta(days=5))
        back = nen.writes[-1]
        assert r["withdrawn"] == [drive] and back["supersedes"] == 502 and back["until"] == (TODAY + timedelta(days=4)).isoformat() and "有人管着" not in back["text"]
        assert back["source_kind"] == "agent_report" and "source_quote" not in back
        assert back["slot"] == {"slot": "user.drive", "subject": "用户", "value": "已收回"} and "已收回" in back["text"] and "用户" in back["text"]   # 年轮要求取代时带同一个槽位，until 写昨天当场过期
        assert (await portrait.get(c, sealer, drive))["in_nenrin"] is False
        # 近况类 14 天没印证失效：年轮那条跟着收回
        r = await portrait.sync_shared(c, sealer, nen, TODAY + timedelta(days=30))
        assert r["withdrawn"] == [focus] and await c.fetchval("SELECT count(nenrin_fact) FROM portrait_items") == 0
        # 困惑这一类不共享；想要的可以（用户 2026-11-10「也分发」）
        with pytest.raises(portrait.PortraitError):
            await portrait.set_share(c, sealer, await put("puzzle", "没想清为什么提不起劲"), True)
        want = await put("want", "想亲手造出美的东西")
        await portrait.set_share(c, sealer, want, True)
        await portrait.sync_shared(c, sealer, nen, TODAY + timedelta(days=30))
        assert nen.writes[-1]["slot"]["slot"] == "user.want" and nen.writes[-1]["until"] is None


@pytest.mark.asyncio(loop_scope="session")
async def test_one_step_confirm_share_and_missing_facets_proposal(pool, clean, settings):
    """ACT-102：一步确认并共享（confirm_share）在单事务内确认并打开共享，当场同步年轮；非共享维度与对话工具禁止 confirm_share；
    缺失的 focus/state 可从近期本人真实原话提议为 proposed（绝不自动确认或偷开 share，且拦截群聊他人发言）。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    nen = StubNenrin()
    await said(pool, sealer, "这几天一直在推进箱庭和虹夏书房的联动，感觉节奏终于顺起来了", at(14))
    async with pool.acquire() as c:
        # 注入一条群聊他人发言，验证 propose_missing_facets 不会误采别人的话
        await c.execute(
            "INSERT INTO events(source, kind, hash, occurred_at, actor, title, payload, urgency) VALUES ('qq','heard','h1',$1,'collector:qq','',$2,'quiet')",
            at(13), sealer.seal(json.dumps({"name": "同学甲", "text": "我这周一直在忙毕业答辩，感觉特别累"}, ensure_ascii=False)),
        )
        # Wave B 已彻底删除死空壳 propose_missing_facets
        assert not hasattr(portrait, "propose_missing_facets")

        focus_item = await portrait.propose(c, sealer, "focus", "这几天一直在推进箱庭和虹夏书房的联动", ["这几天一直在推进箱庭和虹夏书房的联动"], TODAY, TZ)
        state_item = await portrait.propose(c, sealer, "state", "感觉节奏终于顺起来了", ["感觉节奏终于顺起来了"], TODAY, TZ)
        # 对话工具侧（owner:chat）不能调 confirm_share 替用户打开共享
        with pytest.raises(portrait.PortraitError):
            await portrait.decide(c, sealer, focus_item["id"], "confirm_share", "", TODAY, "owner:chat", nenrin=nen)
        # 非共享类别（puzzle / health）拒绝 confirm_share
        puz_id = await c.fetchval(
            "INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on) VALUES ('puzzle', $1, $2, 'proposed', $3, $3) RETURNING id",
            sealer.seal("没想清先投哪家"), sealer.seal("[]"), TODAY,
        )
        with pytest.raises(portrait.PortraitError):
            await portrait.decide(c, sealer, puz_id, "confirm_share", "", TODAY, "owner", nenrin=nen)

        # 本人一步点「对，并记进年轮」：当场 confirmed + share=True + 写入年轮，再调 sync_shared 幂等零重写
        done = await portrait.decide(c, sealer, focus_item["id"], "confirm_share", "", TODAY, "owner", nenrin=nen)
        assert done["status"] == "confirmed" and done["share"] is True and done["in_nenrin"] is True
        assert len(nen.writes) == 1 and nen.writes[0]["slot"]["slot"] == "user.current_focus"
        again = await portrait.sync_shared(c, sealer, nen, TODAY)
        assert again["written"] == [] and len(nen.writes) == 1

        # 查重拒绝（duplicate_of）时自动转为 supersedes 乐观锁取代，不用 force
        class DupOnceNenrin(StubNenrin):
            def __init__(self):
                super().__init__()
                self.first = True

            async def write_fact(self, **a):
                assert "force" not in a
                if self.first and "supersedes" not in a:
                    self.first = False
                    raise RuntimeError('{"error": "duplicate", "duplicate_of": {"id": 888, "version": 3}}')
                return await super().write_fact(**a)

        dup_nen = DupOnceNenrin()
        done_state = await portrait.decide(c, sealer, state_item["id"], "confirm_share", "", TODAY, "owner", nenrin=dup_nen)
        assert done_state["in_nenrin"] is True
        assert dup_nen.writes[-1]["supersedes"] == 888 and dup_nen.writes[-1]["expected_version"] == 3

    # HTTP 路由单步 POST /api/portrait/{id} {"verdict": "confirm_share"} 端到端验证
    async with pool.acquire() as c:
        wid = await c.fetchval(
            "INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on) VALUES ('want', $1, $2, 'proposed', CURRENT_DATE, CURRENT_DATE) RETURNING id",
            sealer.seal("想做一个真正懂自己的箱庭"), sealer.seal(json.dumps([{"quote": "真正懂自己", "kind": "talk", "date": TODAY.isoformat()}], ensure_ascii=False)),
        )
    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        resp = tc.post(f"/api/portrait/{wid}", json={"verdict": "confirm_share"})
        assert resp.status_code == 200
        body = resp.json()["item"]
        assert body["status"] == "confirmed" and body["share"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_portrait_block_keeps_all_confirmed_wants_ahead_of_other_facets(pool, clean, settings):
    """回归（2026-11-21）：线上 32 条 confirmed 画像达 1971 字时旧 1500 字上限截掉了 confirmed want 项。
    放宽 BLOCK_LIMIT 并将 want/focus/drive 排在 confirmed 前列，保证全部 confirmed want 完整到达虹夏。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        # 21 条其他维度（含更晚的 seen_at）+ 11 条更早确认的 want，总字数超过旧 1500 上限
        for i in range(21):
            await c.execute(
                "INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on) VALUES ('puzzle', $1, $2, 'confirmed', $3, $3)",
                sealer.seal(f"关于日常与人际里一直没想透的长期困惑第{i:02d}条，需要慢慢结合经历去体悟和消化。"),
                sealer.seal("[]"),
                TODAY,
            )
        for i in range(11):
            await c.execute(
                "INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on) VALUES ('want', $1, $2, 'confirmed', $3, $3)",
                sealer.seal(f"亲口确认过的想要的事第{i:02d}条：亲手创造美的东西并掌控自己的时间与生活秩序。"),
                sealer.seal("[]"),
                TODAY - timedelta(days=10 + i),
            )
        blk = await portrait.block(c, sealer, TODAY)
    assert len(blk) > 1500
    for i in range(11):
        assert f"亲口确认过的想要的事第{i:02d}条" in blk, f"want #{i} 被截断"
    assert blk.index("亲口确认过的想要的事第00条") < blk.index("一直没想透的长期困惑第00条")
