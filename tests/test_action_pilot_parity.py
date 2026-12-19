"""Wave 3 & Wave 4 单契约多入口（HTTP / MCP / 交互卡片 / Offer）一致性、事务隔离与并发回归验证。

覆盖：
1. goal_steps 正常路径、非法输入原子回滚、权限与跨目标边界；
2. 嵌套 flush_events_after_commit() savepoint 隔离与 conn.transaction() 顺序误用保护；
3. goal_steps 目标/步骤模糊匹配重名/前缀歧义检测与 LIKE 通配符转义；
4. goal_steps 并发双写（asyncpg 双连接）与幂等语义、全四入口角色/可见性矩阵；
5. 二次试点 person_actions（person.log_contact / person.done_promise）四入口一致性、渠道漂移修复、建人原子性、封存作用域与并发幂等。
"""

from __future__ import annotations

import asyncio
from datetime import date
import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import card_actions, confirm_cards, domains, nenrin, offers, server, streams
from hakoniwa.auth import Principal, ScopeError, create_key
from hakoniwa.domain_action import ActionContext, ActionNotFound, flush_events_after_commit
from hakoniwa.goal_step_actions import GOAL_STEP_DELETE, GOAL_STEP_UPDATE, GOAL_STEPS_ADD, GOAL_STEPS_LIST
from hakoniwa.person_actions import PERSON_DONE_PROMISE, PERSON_LOG_CONTACT
from hakoniwa.seal import Sealer
from tests.fakes import FakeNenrin


TODAY = date(2026, 12, 5)


def _mcp(tc: TestClient, key: str, name: str, arguments: dict) -> tuple[str, dict | str]:
    r = tc.post(
        "/mcp",
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
    )
    assert r.status_code == 200, r.text
    res = r.json()["result"]
    if res.get("isError"):
        return "error", "".join(c.get("text", "") for c in res.get("content", []))
    return "ok", res["structuredContent"]


def _new_collection_events(since_seq: int, collection: str) -> list[dict]:
    return [
        ev for ev in streams.recent_space_events(since_id=since_seq, limit=200)
        if ev.get("event") == "resource_changed" and (ev.get("data") or {}).get("collection") == collection
    ]


def _new_goal_step_events(since_seq: int) -> list[dict]:
    return _new_collection_events(since_seq, "goal_steps")


@pytest.mark.asyncio(loop_scope="session")
async def test_goal_steps_three_entries_happy_path_and_sse_parity(pool, clean, settings, monkeypatch):
    """HTTP / MCP / 交互卡片 / Offer 执行同类动作：DB 状态、进展日志与 SSE 广播口径 100% 一致。"""
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    sealer = Sealer(settings.seal_key.get_secret_value())
    owner = Principal(kind="owner", name="tester", scopes=frozenset({"read", "write", "sealed"}), via="cookie")

    async with pool.acquire() as c:
        rw_key = await create_key(c, "rw-pilot", ["read", "write"])
        goal = await domains.create(c, domains.COLLECTIONS["goals"], {"title": "三入口试点目标", "status": "进行中"}, sealer, "owner:tester", "web")
        gid = int(goal["id"])

    with TestClient(server.build_app(settings)) as tc:
        # 1) ADD via HTTP
        seq0 = streams.space_seq()
        r_add = tc.post(
            f"/api/goals/{gid}/steps",
            headers={"Authorization": f"Bearer {rw_key}"},
            json={"steps": [{"title": "HTTP步骤", "due": "2026-12-20", "note": "来自HTTP"}]},
        )
        assert r_add.status_code == 200, r_add.text
        http_step = r_add.json()["steps"][0]
        evs_http_add = _new_goal_step_events(seq0)
        assert len(evs_http_add) == 1
        assert evs_http_add[0]["data"] == {
            "collection": "goal_steps",
            "action": "goal_steps.add",
            "goal_id": gid,
            "step_ids": [http_step["id"]],
        }

        # 2) ADD via MCP
        seq1 = streams.space_seq()
        st_m, mcp_add = _mcp(tc, rw_key, "hakoniwa_goal_steps", {
            "goal": str(gid),
            "action": "add",
            "steps": [{"title": "MCP步骤", "due": "2026-12-21", "note": "来自MCP"}],
        })
        assert st_m == "ok", mcp_add
        mcp_step = mcp_add["created"][0]
        evs_mcp_add = _new_goal_step_events(seq1)
        assert len(evs_mcp_add) == 1
        assert evs_mcp_add[0]["data"] == {
            "collection": "goal_steps",
            "action": "goal_steps.add",
            "goal_id": gid,
            "step_ids": [mcp_step["id"]],
        }

        # 3) ADD via Interactive Card (confirm_cards.create -> decide accept)
        env = card_actions.Env(sealer=sealer, nenrin=None, loop=None, today=TODAY)
        seq2 = streams.space_seq()
        async with pool.acquire() as c:
            card_id = await confirm_cards.create(
                c, sealer, run_id=None, key="pilot:add", mode="suggested", kind="目标",
                title="卡片新增步骤", why="试点",
                action=card_actions.parse({
                    "type": "goal_steps_add",
                    "goal_id": gid,
                    "steps": [{"title": "卡片步骤", "due": "2026-12-22", "note": "来自卡片"}],
                }),
                status="open",
            )
            decided = await confirm_cards.decide(c, env, card_id, "accept", owner)
        assert decided["status"] == "accepted"
        card_step = decided["exec"]["steps"][0]
        evs_card_add = _new_goal_step_events(seq2)
        assert len(evs_card_add) == 1
        assert evs_card_add[0]["data"] == {
            "collection": "goal_steps",
            "action": "goal_steps.add",
            "goal_id": gid,
            "step_ids": [card_step["id"]],
        }

        # Verify all 3 steps exist in DB with accurate attribution & identical schema
        async with pool.acquire() as c:
            rows = await c.fetch("SELECT title, due, note, source, done FROM goal_steps WHERE goal_id=$1 ORDER BY id", gid)
        assert [(r["title"], r["due"].isoformat(), r["note"], r["source"], r["done"]) for r in rows] == [
            ("HTTP步骤", "2026-12-20", "来自HTTP", "api", False),
            ("MCP步骤", "2026-12-21", "来自MCP", "mcp", False),
            ("卡片步骤", "2026-12-22", "来自卡片", "butler", False),
        ]

        # 4) DONE via HTTP / MCP / Card (all write goal_logs + emit identical SSE payload)
        seq3 = streams.space_seq()
        r_done = tc.post(
            f"/api/goals/steps/{http_step['id']}",
            headers={"Authorization": f"Bearer {rw_key}"},
            json={"done": True},
        )
        assert r_done.status_code == 200 and r_done.json()["step"]["done"] is True
        assert _new_goal_step_events(seq3)[0]["data"] == {
            "collection": "goal_steps", "action": "goal_steps.update", "goal_id": gid, "step_id": http_step["id"], "done": True,
        }

        seq4 = streams.space_seq()
        st_md, mcp_done = _mcp(tc, rw_key, "hakoniwa_goal_steps", {
            "goal": str(gid), "action": "done", "step_id": mcp_step["id"],
        })
        assert st_md == "ok" and mcp_done["step"]["done"] is True
        assert _new_goal_step_events(seq4)[0]["data"] == {
            "collection": "goal_steps", "action": "goal_steps.update", "goal_id": gid, "step_id": mcp_step["id"], "done": True,
        }

        seq5 = streams.space_seq()
        async with pool.acquire() as c:
            done_card_id = await confirm_cards.create(
                c, sealer, run_id=None, key="pilot:done", mode="suggested", kind="目标",
                title="卡片勾步骤", why="试点",
                action=card_actions.parse({"type": "goal_step_done", "step_id": card_step["id"]}),
                status="open",
            )
            done_decided = await confirm_cards.decide(c, env, done_card_id, "accept", owner)
        assert done_decided["status"] == "accepted" and done_decided["exec"]["step"]["done"] is True
        assert _new_goal_step_events(seq5)[0]["data"] == {
            "collection": "goal_steps", "action": "goal_steps.update", "goal_id": gid, "step_id": card_step["id"], "done": True,
        }

        # 5) Offer entry (offers.apply_offer_action goal.step_done) + deferred SSE after commit
        async with pool.acquire() as c:
            extra = (await domains.add_goal_steps(c, gid, [{"title": "提议步骤"}], "owner:tester", "web"))[0]
            offer_id = await c.fetchval(
                """INSERT INTO nijika_offers(owner, kind, song_id, line, options, usage, outcome)
                   VALUES ('owner', 'goal.nudge', $1, '顺手勾掉这步？', $2::jsonb, $3::jsonb, 'shown') RETURNING id""",
                f"goal:{gid}",
                f'[{{"label": "勾掉", "action": "goal.step_done", "arg": "{extra["id"]}"}}]',
                f'{{"domain": "goal", "target_id": {gid}}}',
            )
            seq6 = streams.space_seq()
            offer_out = await offers.execute_offer_action(
                c, sealer, owner="owner", offer_id=int(offer_id),
                action="goal.step_done", arg=str(extra["id"]), actor="owner:tester", today_=TODAY,
            )
        assert offer_out["ok"] is True and offer_out["updated"]["step"]["done"] is True
        assert _new_goal_step_events(seq6)[0]["data"] == {
            "collection": "goal_steps", "action": "goal_steps.update", "goal_id": gid, "step_id": extra["id"], "done": True,
        }

        # Verify all 4 steps created matching goal_logs(source='step') and did not alter goal.progress
        async with pool.acquire() as c:
            logs = await c.fetch("SELECT note FROM goal_logs WHERE goal_id=$1 AND source='step' ORDER BY id", gid)
            prog = await c.fetchval("SELECT progress FROM goals WHERE id=$1", gid)
        assert [r["note"] for r in logs] == ["完成步骤：HTTP步骤", "完成步骤：MCP步骤", "完成步骤：卡片步骤", "完成步骤：提议步骤"]
        assert prog == 0

        # 6) DELETE via HTTP & MCP emit identical SSE; deleting missing step emits ZERO SSE
        seq7 = streams.space_seq()
        r_del = tc.post(f"/api/goals/steps/{http_step['id']}/delete", headers={"Authorization": f"Bearer {rw_key}"})
        assert r_del.status_code == 200 and r_del.json() == {"ok": True}
        assert _new_goal_step_events(seq7)[0]["data"] == {
            "collection": "goal_steps", "action": "goal_steps.delete", "goal_id": gid, "step_id": http_step["id"], "deleted": True,
        }

        seq8 = streams.space_seq()
        st_del, mcp_del = _mcp(tc, rw_key, "hakoniwa_goal_steps", {"goal": str(gid), "action": "delete", "step_id": mcp_step["id"]})
        assert st_del == "ok" and mcp_del["ok"] is True
        assert _new_goal_step_events(seq8)[0]["data"] == {
            "collection": "goal_steps", "action": "goal_steps.delete", "goal_id": gid, "step_id": mcp_step["id"], "deleted": True,
        }

        seq9 = streams.space_seq()
        assert tc.post(f"/api/goals/steps/{http_step['id']}/delete", headers={"Authorization": f"Bearer {rw_key}"}).status_code == 404
        st_miss, _ = _mcp(tc, rw_key, "hakoniwa_goal_steps", {"goal": str(gid), "action": "delete", "step_id": http_step["id"]})
        assert st_miss == "error"
        assert _new_goal_step_events(seq9) == []


@pytest.mark.asyncio(loop_scope="session")
async def test_goal_steps_validation_and_atomic_rollback_parity(pool, clean, settings, monkeypatch):
    """非法输入校验与批量事务原子性在 HTTP / MCP / 卡片三入口完全一致，失败不落半条数据且零 SSE 广播。"""
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    sealer = Sealer(settings.seal_key.get_secret_value())

    async with pool.acquire() as c:
        rw_key = await create_key(c, "rw-val", ["read", "write"])
        goal = await domains.create(c, domains.COLLECTIONS["goals"], {"title": "校验与原子性目标", "status": "进行中"}, sealer, "owner:t", "web")
        gid = int(goal["id"])

    bad_payloads = [
        [],                                                           # 空列表
        [{"title": f"s{i}"} for i in range(21)],                      # 超出 20 步上限
        ["not-a-dict"],                                               # 非对象元素（修复旧 HTTP/MCP 500 AttributeError）
        [{"title": "x" * 201}],                                       # 超长标题（修复旧卡片静默截断）
        [{"title": "非法日期", "due": "not-a-date"}],                  # 非法日期（修复旧卡片 parse/check 放行）
        [{"title": "布尔排序", "ord": True}],                          # 布尔 ord
        [{"title": "非法排序", "ord": "--1"}],                         # 非法字符串 ord
        [{"title": "Unicode上标排序", "ord": "²"}],                    # Unicode isdigit 陷阱
        [{"title": "超大排序", "ord": 2_147_483_648}],                 # int32 溢出
        [{"title": "第一步合法"}, {"title": "第二步坏日期", "due": "2026-99-99"}],  # 原子性：第一步绝不能半写入
    ]

    with TestClient(server.build_app(settings)) as tc:
        seq0 = streams.space_seq()
        for bad_steps in bad_payloads:
            # HTTP -> 400 (never 500)
            r = tc.post(f"/api/goals/{gid}/steps", headers={"Authorization": f"Bearer {rw_key}"}, json={"steps": bad_steps})
            assert r.status_code == 400, (bad_steps, r.status_code, r.text)

            # MCP -> ToolError (isError=True)
            st, msg = _mcp(tc, rw_key, "hakoniwa_goal_steps", {"goal": str(gid), "action": "add", "steps": bad_steps})
            assert st == "error", (bad_steps, st, msg)

            # Card -> ActionError at parse()
            with pytest.raises(card_actions.ActionError):
                card_actions.parse({"type": "goal_steps_add", "goal_id": gid, "steps": bad_steps})

        # Confirm zero partial rows written & zero SSE events emitted
        async with pool.acquire() as c:
            cnt = await c.fetchval("SELECT count(*) FROM goal_steps WHERE goal_id=$1", gid)
        assert cnt == 0
        assert _new_goal_step_events(seq0) == []

        # Non-existent goal -> HTTP 404, MCP error, Card preflight error, zero SSE
        seq1 = streams.space_seq()
        r404 = tc.post("/api/goals/999999/steps", headers={"Authorization": f"Bearer {rw_key}"}, json={"steps": [{"title": "幽灵步骤"}]})
        assert r404.status_code == 404
        st404, _ = _mcp(tc, rw_key, "hakoniwa_goal_steps", {"goal": "999999", "action": "add", "title": "幽灵步骤"})
        assert st404 == "error"
        env = card_actions.Env(sealer=sealer, nenrin=None, loop=None, today=TODAY)
        async with pool.acquire() as c:
            with pytest.raises(card_actions.ActionError):
                await card_actions.check(c, env, {"type": "goal_steps_add", "goal_id": 999999, "steps": [{"title": "幽灵步骤"}]}, direct=False)
        assert _new_goal_step_events(seq1) == []


@pytest.mark.asyncio(loop_scope="session")
async def test_goal_steps_permissions_visibility_cross_goal_and_anti_spoofing(pool, clean, settings, monkeypatch):
    """权限边界、入口可见性、跨目标归属校验（修复 MCP 跨目标越权改删）与宿主上下文防伪造。"""
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    sealer = Sealer(settings.seal_key.get_secret_value())

    async with pool.acquire() as c:
        ro_key = await create_key(c, "ro-pilot", ["read"])
        rw_key = await create_key(c, "rw-pilot2", ["read", "write"])
        niji_key = await create_key(c, "niji-pilot", ["read", "sealed", "nijika"])
        g1 = await domains.create(c, domains.COLLECTIONS["goals"], {"title": "目标甲", "status": "进行中"}, sealer, "owner:t", "web")
        g2 = await domains.create(c, domains.COLLECTIONS["goals"], {"title": "目标乙", "status": "进行中"}, sealer, "owner:t", "web")
        gid1, gid2 = int(g1["id"]), int(g2["id"])
        step_g2 = (await domains.add_goal_steps(c, gid2, [{"title": "目标乙专属步骤"}], "owner:t", "web"))[0]

    with TestClient(server.build_app(settings)) as tc:
        seq0 = streams.space_seq()
        # 1) Read-only key: can list, cannot write on HTTP or MCP or direct DomainAction
        assert tc.get(f"/api/goals/{gid2}/steps", headers={"Authorization": f"Bearer {ro_key}"}).status_code == 200
        st_l, _ = _mcp(tc, ro_key, "hakoniwa_goal_steps", {"goal": str(gid2), "action": "list"})
        assert st_l == "ok"

        assert tc.post(f"/api/goals/{gid1}/steps", headers={"Authorization": f"Bearer {ro_key}"}, json={"title": "越权"}).status_code == 403
        st_ro_w, err_ro_w = _mcp(tc, ro_key, "hakoniwa_goal_steps", {"goal": str(gid1), "action": "add", "title": "越权"})
        assert st_ro_w == "error" and "write" in err_ro_w

        # 2) nijika-only key (no write): rejected on HTTP 403, allowed on MCP (ref)
        assert tc.post(f"/api/goals/{gid1}/steps", headers={"Authorization": f"Bearer {niji_key}"}, json={"title": "HTTP越权"}).status_code == 403
        async with pool.acquire() as c:
            ro_p = Principal(kind="key", name="ro-pilot", scopes=frozenset({"read"}))
            niji_p = Principal(kind="key", name="niji-pilot", scopes=frozenset({"read", "nijika"}))
            with pytest.raises(ScopeError):
                await GOAL_STEPS_ADD.run(c, ActionContext(caller="ui", principal=ro_p, today=TODAY), {"goal_id": gid1, "title": "直调越权"})
            with pytest.raises(ScopeError):
                await GOAL_STEPS_ADD.run(c, ActionContext(caller="ui", principal=niji_p, today=TODAY), {"goal_id": gid1, "title": "nijika走UI越权"})
            # 3) Visibility boundary: card cannot call GOAL_STEP_DELETE
            owner_p = Principal(kind="owner", name="tester", scopes=frozenset({"read", "write"}))
            with pytest.raises(ScopeError):
                await GOAL_STEP_DELETE.run(c, ActionContext(caller="card", principal=owner_p, today=TODAY), {"step_id": step_g2["id"]})

        # 4) Cross-goal IDOR guard on MCP: cannot done or delete goal2's step under goal1
        st_xd, err_xd = _mcp(tc, rw_key, "hakoniwa_goal_steps", {"goal": str(gid1), "action": "done", "step_id": step_g2["id"]})
        assert st_xd == "error" and "不属于目标" in err_xd
        st_xdel, err_xdel = _mcp(tc, rw_key, "hakoniwa_goal_steps", {"goal": str(gid1), "action": "delete", "step_id": step_g2["id"]})
        assert st_xdel == "error" and "不属于目标" in err_xdel
        assert _new_goal_step_events(seq0) == []

        async with pool.acquire() as c:
            row = await c.fetchrow("SELECT done FROM goal_steps WHERE id=$1", step_g2["id"])
        assert row is not None and row["done"] is False

        # 5) Host-signed context anti-spoofing: payload cannot spoof caller/actor/source
        r_spoof = tc.post(
            f"/api/goals/{gid1}/steps",
            headers={"Authorization": f"Bearer {rw_key}"},
            json={"caller": "card", "actor": "owner:forged", "source": "butler", "title": "防伪造步骤"},
        )
        assert r_spoof.status_code == 200
        sid_spoof = r_spoof.json()["steps"][0]["id"]
        async with pool.acquire() as c:
            r_row = await c.fetchrow("SELECT created_by, source FROM goal_steps WHERE id=$1", sid_spoof)
        assert r_row["created_by"] == "key:rw-pilot2" and r_row["source"] == "api"

        # 6) nijika key succeeds on MCP add and emits SSE
        seq1 = streams.space_seq()
        st_n, out_n = _mcp(tc, niji_key, "hakoniwa_goal_steps", {"goal": str(gid1), "action": "add", "title": "虹夏MCP拆步"})
        assert st_n == "ok" and len(out_n["created"]) == 1
        assert len(_new_goal_step_events(seq1)) == 1

        # 7) Outer transaction rollback must discard buffered SSE events; bare nested tx must raise RuntimeError
        seq2 = streams.space_seq()
        owner_p = Principal(kind="owner", name="tester", scopes=frozenset({"read", "write"}))
        async with pool.acquire() as c:
            with pytest.raises(RuntimeError, match="flush_events_after_commit"):
                async with c.transaction():
                    await GOAL_STEPS_ADD.run(c, ActionContext(caller="card", principal=owner_p, today=TODAY), {"goal_id": gid1, "title": "未包外层护栏"})
            with pytest.raises(ValueError, match="forced_rollback"):
                async with flush_events_after_commit(), c.transaction():
                    await GOAL_STEPS_ADD.run(c, ActionContext(caller="card", principal=owner_p, today=TODAY), {"goal_id": gid1, "title": "外层回滚不发SSE"})
                    raise ValueError("forced_rollback")
            leaked = await c.fetchval("SELECT count(*) FROM goal_steps WHERE goal_id=$1 AND title='外层回滚不发SSE'", gid1)
        assert leaked == 0
        assert _new_goal_step_events(seq2) == []

        # 8) Unicode superscript "²" and int64 overflow rejected cleanly across MCP / Card (no 500)
        st_uni, _ = _mcp(tc, rw_key, "hakoniwa_goal_steps", {"goal": "²", "action": "add", "title": "测试"})
        assert st_uni == "error"
        with pytest.raises(card_actions.ActionError):
            card_actions.parse({"type": "goal_step_done", "step_id": "²"})
        with pytest.raises(card_actions.ActionError):
            card_actions.parse({"type": "goal_step_done", "step_id": 10**20})


@pytest.mark.asyncio(loop_scope="session")
async def test_nested_savepoint_rollback_and_transaction_order_misuse_guards(pool, clean, settings, monkeypatch):
    """Wave 4 加固：
    1. 嵌套 savepoint 回滚而外层事务提交时，内层 DomainAction 与 domains.create 的 SSE 均整批丢弃，绝不污染外层广播；
    2. confirm_cards.decide() 内部 savepoint 回滚写失败回执时零假 SSE 泄漏；
    3. `conn.transaction(), flush_events_after_commit()` 顺序写反（无论是否传 conn）必抛 RuntimeError 且零假 SSE 广播。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    owner_p = Principal(kind="owner", name="tester", scopes=frozenset({"read", "write", "sealed"}), via="cookie")
    actx = ActionContext(caller="card", principal=owner_p, today=TODAY, sealer=sealer)

    async with pool.acquire() as c:
        goal = await domains.create(c, domains.COLLECTIONS["goals"], {"title": "嵌套事务隔离目标", "status": "进行中"}, sealer, "owner:t", "web")
        gid = int(goal["id"])

        # 1) 外层提交 + 内层 savepoint 回滚：仅外层步骤落库且仅广播外层 1 条 SSE（内层 goal_steps 与 goal_logs 零泄漏）
        seq0 = streams.space_seq()
        async with flush_events_after_commit(c), c.transaction():
            outer_res = await GOAL_STEPS_ADD.run(c, actx, {"goal_id": gid, "title": "外层提交步骤"})
            with pytest.raises(ValueError, match="inner_savepoint_boom"):
                async with flush_events_after_commit(c), c.transaction():
                    await GOAL_STEPS_ADD.run(c, actx, {"goal_id": gid, "title": "内层回滚步骤"})
                    await domains.create(
                        c, domains.COLLECTIONS["goal_logs"],
                        {"goal_id": gid, "on_date": TODAY.isoformat(), "note": "内层回滚日志"},
                        sealer, "owner:t", "butler",
                    )
                    raise ValueError("inner_savepoint_boom")
        outer_sid = outer_res.data["created"][0]["id"]
        titles = [r["title"] for r in await c.fetch("SELECT title FROM goal_steps WHERE goal_id=$1 ORDER BY id", gid)]
        log_cnt = await c.fetchval("SELECT count(*) FROM goal_logs WHERE goal_id=$1", gid)
        assert titles == ["外层提交步骤"]
        assert log_cnt == 0
        assert [e["data"] for e in _new_goal_step_events(seq0)] == [{
            "collection": "goal_steps", "action": "goal_steps.add", "goal_id": gid, "step_ids": [outer_sid],
        }]
        assert _new_collection_events(seq0, "goal_logs") == []

        # 2) confirm_cards.decide() 内层 savepoint 中先执行一次 DomainAction 再抛 ActionError：外层写 failed 回执且零假 SSE
        env = card_actions.Env(sealer=sealer, nenrin=None, loop=None, today=TODAY)
        card_id = await confirm_cards.create(
            c, sealer, run_id=None, key="pilot:nested-fail", mode="suggested", kind="目标",
            title="半途失败卡片", why="测试 savepoint SSE 隔离",
            action=card_actions.parse({"type": "goal_steps_add", "goal_id": gid, "steps": [{"title": "应回滚卡片步"}]}),
            status="open",
        )
        real_exec = card_actions.execute

        async def _boom_after_add(conn, env_, a, who, ref="", **kw):
            await real_exec(conn, env_, a, who, ref=ref, **kw)
            raise card_actions.ActionError("后置步骤失败触发 savepoint 回滚")

        monkeypatch.setattr(card_actions, "execute", _boom_after_add)
        seq1 = streams.space_seq()
        decided = await confirm_cards.decide(c, env, card_id, "accept", owner_p)
        monkeypatch.setattr(card_actions, "execute", real_exec)
        assert decided["status"] == "failed"
        assert await c.fetchval("SELECT count(*) FROM goal_steps WHERE goal_id=$1 AND title='应回滚卡片步'", gid) == 0
        assert _new_goal_step_events(seq1) == []

        # 3) 顺序误用保护：传 conn 入口即拦；不传 conn 退出外层缓冲时检测 conn.is_in_transaction() 拦截并丢弃缓冲 SSE
        seq2 = streams.space_seq()
        with pytest.raises(RuntimeError, match="必须包在最外层 conn.transaction\\(\\) 之外"):
            async with c.transaction():
                async with flush_events_after_commit(c):
                    await GOAL_STEPS_ADD.run(c, actx, {"goal_id": gid, "title": "顺序反了带conn"})
        assert await c.fetchval("SELECT count(*) FROM goal_steps WHERE goal_id=$1 AND title='顺序反了带conn'", gid) == 0
        assert _new_goal_step_events(seq2) == []

        seq3 = streams.space_seq()
        with pytest.raises(RuntimeError, match="必须包在最外层 conn.transaction\\(\\) 之外"):
            async with c.transaction():
                async with flush_events_after_commit():
                    await GOAL_STEPS_ADD.run(c, actx, {"goal_id": gid, "title": "顺序反了无conn"})
        assert await c.fetchval("SELECT count(*) FROM goal_steps WHERE goal_id=$1 AND title='顺序反了无conn'", gid) == 0
        assert _new_goal_step_events(seq3) == []

    # 4) 外层 flush_events_after_commit() 内嵌套 pool.acquire()：退出 acquire 归还连接后再退出 flush 绝不因 PoolConnectionProxy 已释放抛 InterfaceError
    seq4 = streams.space_seq()
    async with flush_events_after_commit():
        async with pool.acquire() as temp_c:
            await GOAL_STEPS_ADD.run(temp_c, actx, {"goal_id": gid, "title": "连接归还后冲刷"})
    assert len(_new_goal_step_events(seq4)) == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_goal_steps_fuzzy_title_ambiguity_and_like_wildcard_guards(pool, clean, settings, monkeypatch):
    """Wave 4 加固：目标/步骤按标题模糊匹配存在重名或前缀歧义时必报错，绝不 LIMIT 1 静默误改；LIKE 通配符转义。"""
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    sealer = Sealer(settings.seal_key.get_secret_value())

    async with pool.acquire() as c:
        rw_key = await create_key(c, "rw-ambig", ["read", "write"])
        g1 = await domains.create(c, domains.COLLECTIONS["goals"], {"title": "毕业论文", "status": "进行中"}, sealer, "owner:t", "web")
        g2 = await domains.create(c, domains.COLLECTIONS["goals"], {"title": "毕业论文答辩", "status": "进行中"}, sealer, "owner:t", "web")
        gid1 = int(g1["id"])
        steps = await domains.add_goal_steps(
            c, gid1,
            [
                {"title": "准备材料"},
                {"title": "准备材料"},
                {"title": "写测试"},
                {"title": "写测试报告"},
            ],
            "owner:t", "web",
        )

    with TestClient(server.build_app(settings)) as tc:
        seq0 = streams.space_seq()
        # 1) 目标前缀歧义：传「毕业」同时匹配「毕业论文」与「毕业论文答辩」，拒绝静默命中
        st_g, err_g = _mcp(tc, rw_key, "hakoniwa_goal_steps", {"goal": "毕业", "action": "add", "title": "新步"})
        assert st_g == "error" and "请用编号" in err_g and str(gid1) in err_g and str(g2["id"]) in err_g
        st_g_exact, out_g_exact = _mcp(tc, rw_key, "hakoniwa_goal_steps", {"goal": "毕业论文", "action": "list"})
        assert st_g_exact == "ok" and out_g_exact["goal_id"] == gid1

        # 2) 步骤精确匹配优先（同名含前缀不被误杀）+ 重名歧义 + 前缀歧义均报请用 step_id
        st_dup, err_dup = _mcp(tc, rw_key, "hakoniwa_goal_steps", {"goal": str(gid1), "action": "done", "title": "准备材料"})
        assert st_dup == "error" and "请用 step_id" in err_dup
        assert str(steps[0]["id"]) in err_dup and str(steps[1]["id"]) in err_dup

        st_pfx_d, err_pfx_d = _mcp(tc, rw_key, "hakoniwa_goal_steps", {"goal": str(gid1), "action": "done", "title": "写"})
        assert st_pfx_d == "error" and "请用 step_id" in err_pfx_d
        assert str(steps[2]["id"]) in err_pfx_d and str(steps[3]["id"]) in err_pfx_d

        st_pfx_del, err_pfx_del = _mcp(tc, rw_key, "hakoniwa_goal_steps", {"goal": str(gid1), "action": "delete", "title": "写"})
        assert st_pfx_del == "error" and "请用 step_id" in err_pfx_del

        # 3) LIKE 通配符 % / _ 不应误撞任意目标或步骤
        for bad_kw in ("%", "_"):
            st_w1, _ = _mcp(tc, rw_key, "hakoniwa_goal_steps", {"goal": bad_kw, "action": "list"})
            assert st_w1 == "error"
            st_w2, _ = _mcp(tc, rw_key, "hakoniwa_goal_steps", {"goal": str(gid1), "action": "done", "title": bad_kw})
            assert st_w2 == "error"

        assert _new_goal_step_events(seq0) == []
        async with pool.acquire() as c:
            rows = await c.fetch("SELECT id, done FROM goal_steps WHERE goal_id=$1 ORDER BY id", gid1)
        assert len(rows) == 4 and all(not r["done"] for r in rows)

        # 4) 精确完整标题「写测试」即使存在「写测试报告」也可精准命中；明确传 step_id 消除重名歧义
        st_exact, out_exact = _mcp(tc, rw_key, "hakoniwa_goal_steps", {"goal": str(gid1), "action": "done", "title": "写测试"})
        assert st_exact == "ok" and out_exact["step"]["id"] == steps[2]["id"] and out_exact["step"]["done"] is True
        st_ok, out_ok = _mcp(tc, rw_key, "hakoniwa_goal_steps", {"goal": str(gid1), "action": "done", "step_id": steps[0]["id"]})
        assert st_ok == "ok" and out_ok["step"]["id"] == steps[0]["id"] and out_ok["step"]["done"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_goal_steps_concurrent_double_write_idempotency_and_full_role_matrix(pool, clean, settings):
    """Wave 4 加固：PG16 双连接并发双写（add/done/delete）、重复提交幂等语义与 ui/mcp/card/offer 全入口权限隔离。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    owner_p = Principal(kind="owner", name="tester", scopes=frozenset({"read", "write", "sealed"}), via="cookie")
    ro_p = Principal(kind="key", name="ro-m", scopes=frozenset({"read"}))
    niji_p = Principal(kind="key", name="niji-m", scopes=frozenset({"read", "nijika"}))

    async with pool.acquire() as c:
        goal = await domains.create(c, domains.COLLECTIONS["goals"], {"title": "并发与权限目标", "status": "进行中"}, sealer, "owner:t", "web")
        gid = int(goal["id"])

    # 1) 两路异步并发向同一目标新增子步骤：goals 行锁串行化 max(ord)，绝不产生重复 ord
    async def _add_batch(tag: str):
        async with pool.acquire() as conn:
            return await GOAL_STEPS_ADD.run(
                conn, ActionContext(caller="ui", principal=owner_p, today=TODAY),
                {"goal_id": gid, "steps": [{"title": f"{tag}-1"}, {"title": f"{tag}-2"}]},
            )

    r_a, r_b = await asyncio.gather(_add_batch("A"), _add_batch("B"))
    assert len(r_a.data["created"]) == 2 and len(r_b.data["created"]) == 2
    async with pool.acquire() as c:
        ords = [int(r["ord"]) for r in await c.fetch("SELECT ord FROM goal_steps WHERE goal_id=$1 ORDER BY ord", gid)]
    assert ords == [1, 2, 3, 4]

    s1_id = r_a.data["created"][0]["id"]
    s2_id = r_a.data["created"][1]["id"]
    s3_id = r_b.data["created"][0]["id"]

    # 2) 两路异步并发对同一步骤执行 UI/MCP 幂等完成（require_undone=False）：仅记 1 条 goal_logs，不重复记进展
    async def _idempotent_done(caller: str):
        async with pool.acquire() as conn:
            return await GOAL_STEP_UPDATE.run(
                conn, ActionContext(caller=caller, principal=owner_p, today=TODAY),
                {"step_id": s1_id, "patch": {"done": True}},
            )

    u1, u2 = await asyncio.gather(_idempotent_done("ui"), _idempotent_done("mcp"))
    assert u1.data["step"]["done"] is True and u2.data["step"]["done"] is True
    first_done_at = u1.data["step"]["done_at"]
    # 第三次顺序重复提交仍保持 done_at 不变且零重复 goal_logs
    async with pool.acquire() as c:
        u3 = await GOAL_STEP_UPDATE.run(c, ActionContext(caller="ui", principal=owner_p, today=TODAY), {"step_id": s1_id, "patch": {"done": True}})
        logs_s1 = await c.fetch("SELECT note FROM goal_logs WHERE goal_id=$1 AND note LIKE $2", gid, f"%{r_a.data['created'][0]['title']}%")
    assert u3.data["step"]["done_at"] == first_done_at
    assert len(logs_s1) == 1

    # 3) 两路异步并发对同一步骤执行严格单次完成（require_undone=True，模拟卡片/Offer 双击）：恰 1 胜 1 败，仅 1 条日志与 1 条 SSE
    seq_race = streams.space_seq()

    async def _strict_done(caller: str):
        async with pool.acquire() as conn:
            return await GOAL_STEP_UPDATE.run(
                conn, ActionContext(caller=caller, principal=owner_p, today=TODAY),
                {"step_id": s2_id, "patch": {"done": True}, "require_undone": True},
            )

    res_pair = await asyncio.gather(_strict_done("card"), _strict_done("offer"), return_exceptions=True)
    ok_list = [x for x in res_pair if not isinstance(x, BaseException)]
    err_list = [x for x in res_pair if isinstance(x, BaseException)]
    assert len(ok_list) == 1 and len(err_list) == 1
    assert isinstance(err_list[0], domains.Invalid) and "已经是完成的了" in str(err_list[0])
    assert len(_new_goal_step_events(seq_race)) == 1
    async with pool.acquire() as c:
        logs_s2 = await c.fetch("SELECT note FROM goal_logs WHERE goal_id=$1 AND note LIKE $2", gid, f"%{r_a.data['created'][1]['title']}%")
    assert len(logs_s2) == 1

    # 4) 并发更新 vs 删除同一步骤：无死锁、无 500，删除后不再存在
    async def _upd_s3():
        async with pool.acquire() as conn:
            return await GOAL_STEP_UPDATE.run(conn, ActionContext(caller="ui", principal=owner_p, today=TODAY), {"step_id": s3_id, "patch": {"done": True}})

    async def _del_s3():
        async with pool.acquire() as conn:
            return await GOAL_STEP_DELETE.run(conn, ActionContext(caller="mcp", principal=owner_p, today=TODAY), {"step_id": s3_id})

    upd_r, del_r = await asyncio.gather(_upd_s3(), _del_s3(), return_exceptions=True)
    assert not isinstance(del_r, BaseException) and del_r.data["ok"] is True
    assert not isinstance(upd_r, BaseException) or isinstance(upd_r, ActionNotFound)
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM goal_steps WHERE id=$1", s3_id) == 0

    # 5) 全四入口（ui/mcp/card/offer）可见性与角色隔离矩阵
    async with pool.acquire() as c:
        for bad_caller, action, payload in [
            ("offer", GOAL_STEPS_LIST, {"goal_id": gid}),
            ("offer", GOAL_STEPS_ADD, {"goal_id": gid, "title": "越权"}),
            ("offer", GOAL_STEP_DELETE, {"step_id": s1_id}),
            ("card", GOAL_STEPS_LIST, {"goal_id": gid}),
            ("card", GOAL_STEP_DELETE, {"step_id": s1_id}),
        ]:
            with pytest.raises(ScopeError):
                await action.run(c, ActionContext(caller=bad_caller, principal=owner_p, today=TODAY), payload)
        for bad_principal, caller in [(ro_p, "ui"), (ro_p, "mcp"), (ro_p, "offer"), (niji_p, "ui"), (niji_p, "offer")]:
            with pytest.raises(ScopeError):
                await GOAL_STEP_UPDATE.run(c, ActionContext(caller=caller, principal=bad_principal, today=TODAY), {"step_id": s1_id, "patch": {"done": False}})


@pytest.mark.asyncio(loop_scope="session")
async def test_person_actions_second_pilot_four_entries_parity_drift_fixes_and_concurrency(pool, clean, settings, monkeypatch):
    """Wave 4 二次试点（person.log_contact / person.done_promise）：
    1. HTTP / MCP / Card / Offer 四入口共用同一契约，DB 归属、来源与提交后精确 SSE（无重复裸事件）完全一致；
    2. 消除 5 项行为漂移：Offer 渠道别名（微信/LINE/邮件/通话/短信）不再 400 崩溃；MCP log_interaction 建人+记往来单事务原子回滚零孤儿人；
       数字 ID 与重别名歧义检测；已归档人物四入口统一拦截；person.done_promise 非法 ID（含 ² 与 int64 溢出）与跨人 IDOR 拦截；
    3. 封存作用域（sealed）严格隔离 + PG16 双连接并发兑现约定（恰 1 胜 1 败）与 UI/MCP 重复提交幂等零冗余历史。"""
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    sealer = Sealer(settings.seal_key.get_secret_value())
    owner_p = Principal(kind="owner", name="tester", scopes=frozenset({"read", "write", "sealed"}), via="cookie")

    async with pool.acquire() as c:
        rw_sealed_key = await create_key(c, "rw-sealed-p2", ["read", "write", "sealed"])
        rw_no_seal_key = await create_key(c, "rw-noseal-p2", ["read", "write"])
        niji_sealed_key = await create_key(c, "niji-sealed-p2", ["read", "sealed", "nijika"])
        niji_no_seal_key = await create_key(c, "niji-noseal-p2", ["read", "nijika"])

        p1 = await domains.create(c, domains.COLLECTIONS["people"], {"name": "山田凉", "aka": "凉"}, sealer, "owner:t", "web")
        p2 = await domains.create(c, domains.COLLECTIONS["people"], {"name": "后藤一里", "aka": "波奇"}, sealer, "owner:t", "web")
        p_arch = await domains.create(c, domains.COLLECTIONS["people"], {"name": "已归档旧友", "archived": True}, sealer, "owner:t", "web")
        pid1, pid2, pid_arch = int(p1["id"]), int(p2["id"]), int(p_arch["id"])

        pr_ui = await domains.create(c, domains.COLLECTIONS["promises"], {"person_id": pid1, "what": "UI约定"}, sealer, "owner:t", "web")
        pr_mcp = await domains.create(c, domains.COLLECTIONS["promises"], {"person_id": pid1, "what": "MCP约定"}, sealer, "owner:t", "web")
        pr_card = await domains.create(c, domains.COLLECTIONS["promises"], {"person_id": pid1, "what": "卡片约定"}, sealer, "owner:t", "web")
        pr_offer = await domains.create(c, domains.COLLECTIONS["promises"], {"person_id": pid1, "what": "提议约定"}, sealer, "owner:t", "web")
        pr_p2 = await domains.create(c, domains.COLLECTIONS["promises"], {"person_id": pid2, "what": "他人约定"}, sealer, "owner:t", "web")
        pr_race = await domains.create(c, domains.COLLECTIONS["promises"], {"person_id": pid1, "what": "并发约定"}, sealer, "owner:t", "web")

    with TestClient(server.build_app(settings)) as tc:
        # 1) 四入口正常记录往来：HTTP / MCP / Card / Offer，均发单条带 action+id 的精确 SSE（无重复裸事件）
        # HTTP 严格模式直接拒收企图伪造 caller/actor 的未知字段（400）
        r_spoof_ui = tc.post(
            "/api/c/interactions",
            headers={"Authorization": f"Bearer {rw_sealed_key}"},
            json={"person_id": pid1, "kind": "见面", "summary": "HTTP排练", "caller": "card", "actor": "owner:forged"},
        )
        assert r_spoof_ui.status_code == 400 and "没有这些字段" in r_spoof_ui.text

        seq0 = streams.space_seq()
        r_ui = tc.post(
            "/api/c/interactions",
            headers={"Authorization": f"Bearer {rw_sealed_key}"},
            json={"person_id": pid1, "kind": "见面", "summary": "HTTP排练"},
        )
        assert r_ui.status_code == 200, r_ui.text
        ui_iid = r_ui.json()["item"]["id"]
        assert r_ui.json()["item"]["source"] == "api" and r_ui.json()["item"]["created_by"] == "key:rw-sealed-p2"
        evs_ui = _new_collection_events(seq0, "interactions")
        assert [e["data"] for e in evs_ui] == [{
            "collection": "interactions", "action": "person.log_contact", "person_id": pid1, "interaction_id": ui_iid,
        }]

        seq1 = streams.space_seq()
        st_m, out_m = _mcp(tc, niji_sealed_key, "log_interaction", {"person": str(pid1), "summary": "MCP按编号记往来", "kind": "聊天"})
        assert st_m == "ok" and out_m["person_id"] == pid1 and out_m["new_person"] is False
        assert [e["data"] for e in _new_collection_events(seq1, "interactions")] == [{
            "collection": "interactions", "action": "person.log_contact", "person_id": pid1, "interaction_id": out_m["item"]["id"],
        }]

        env = card_actions.Env(sealer=sealer, nenrin=None, loop=None, today=TODAY)
        seq2 = streams.space_seq()
        async with pool.acquire() as c:
            cid = await confirm_cards.create(
                c, sealer, run_id=None, key="pilot:person-add", mode="suggested", kind="联系",
                title="卡片记往来", why="试点",
                action=card_actions.parse({"type": "add", "collection": "interactions", "data": {"person_id": pid1, "kind": "电话", "summary": "卡片电话"}}),
                status="open",
            )
            dec = await confirm_cards.decide(c, env, cid, "accept", owner_p)
        assert dec["status"] == "accepted"
        evs_card = _new_collection_events(seq2, "interactions")
        assert len(evs_card) == 1 and evs_card[0]["data"]["action"] == "person.log_contact" and evs_card[0]["data"]["person_id"] == pid1

        # Offer 入口 + 修复渠道别名漂移（旧代码传「微信」/「微信：...」/「邮件：...」/「通话：...」全 400 崩溃！）
        async with pool.acquire() as c:
            for arg_in, want_kind, want_sub in [
                ("微信", "消息", "微信"),
                ("微信：周末一起看演出", "消息", "周末一起看演出"),
                ("邮件：发了合同草稿", "消息", "发了合同草稿"),
                ("通话：确认明晚排练", "电话", "确认明晚排练"),
            ]:
                oid = await c.fetchval(
                    """INSERT INTO nijika_offers(owner, kind, song_id, line, options, usage, outcome)
                       VALUES ('owner', 'person.focus', $1, '顺手记一笔？', $2::jsonb, $3::jsonb, 'shown') RETURNING id""",
                    f"person:{pid1}",
                    f'[{{"label": "记联系", "action": "person.log_contact", "arg": "{arg_in}"}}]',
                    f'{{"domain": "person", "target_id": {pid1}}}',
                )
                seq_o = streams.space_seq()
                out_o = await offers.execute_offer_action(
                    c, sealer, owner="owner", offer_id=int(oid),
                    action="person.log_contact", arg=arg_in, actor="owner:tester", today_=TODAY,
                )
                assert out_o["ok"] is True
                it = out_o["updated"]["interaction"]
                assert it["kind"] == want_kind and want_sub in it["summary"]
                assert [e["data"] for e in _new_collection_events(seq_o, "interactions")] == [{
                    "collection": "interactions", "action": "person.log_contact", "person_id": pid1, "interaction_id": it["id"],
                }]

        # 2) 修复 MCP log_interaction 建人+记往来原子性：建人成功后记往来失败，事务整体回滚绝不遗留孤儿人物且零 SSE
        seq_atom = streams.space_seq()
        st_bad, err_bad = _mcp(tc, rw_sealed_key, "log_interaction", {"person": "绝不能残留的孤儿联系人", "summary": "坏方式", "kind": "飞鸽传书"})
        assert st_bad == "error" and "方式只能是" in err_bad

        orig_domains_create = domains.create

        async def _fail_on_interactions(conn, col, data, *args, **kwargs):
            if col.name == "interactions":
                raise domains.Invalid("模拟建人后写入往来失败")
            return await orig_domains_create(conn, col, data, *args, **kwargs)

        monkeypatch.setattr(domains, "create", _fail_on_interactions)
        st_mid_fail, err_mid = _mcp(tc, rw_sealed_key, "log_interaction", {"person": "绝不能残留的孤儿联系人", "summary": "中途失败", "kind": "聊天"})
        monkeypatch.setattr(domains, "create", orig_domains_create)
        assert st_mid_fail == "error" and "模拟建人后写入往来失败" in err_mid
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT count(*) FROM people WHERE name='绝不能残留的孤儿联系人'") == 0
        assert _new_collection_events(seq_atom, "people") == []
        assert _new_collection_events(seq_atom, "interactions") == []

        # 3) 重别名歧义检测 + 已归档人物（按编号与按姓名）四入口统一拦截
        async with pool.acquire() as c:
            await domains.create(c, domains.COLLECTIONS["people"], {"name": "小林", "aka": "阿林"}, sealer, "owner:t", "web")
            await domains.create(c, domains.COLLECTIONS["people"], {"name": "大林", "aka": "阿林"}, sealer, "owner:t", "web")
        st_amb, err_amb = _mcp(tc, rw_sealed_key, "log_interaction", {"person": "阿林", "summary": "撞别名"})
        assert st_amb == "error" and "请用编号" in err_amb

        seq_arch = streams.space_seq()
        assert tc.post("/api/c/interactions", headers={"Authorization": f"Bearer {rw_sealed_key}"}, json={"person_id": pid_arch, "summary": "归档"}).status_code == 400
        st_arch_m, err_arch_m = _mcp(tc, rw_sealed_key, "log_interaction", {"person": str(pid_arch), "summary": "归档"})
        assert st_arch_m == "error" and "已归档" in err_arch_m
        st_arch_name, err_arch_name = _mcp(tc, rw_sealed_key, "log_interaction", {"person": "已归档旧友", "summary": "按名记归档"})
        assert st_arch_name == "error" and "已归档" in err_arch_name
        async with pool.acquire() as c:
            with pytest.raises(domains.Invalid, match="已归档"):
                await PERSON_LOG_CONTACT.run(c, ActionContext(caller="offer", principal=owner_p, today=TODAY, sealer=sealer), {"person_id": pid_arch, "contact_arg": "消息"})
            assert await c.fetchval("SELECT count(*) FROM people WHERE name='已归档旧友'") == 1
        assert _new_collection_events(seq_arch, "interactions") == []

        # 4) person.done_promise 四入口一致性 + 非法 ID（²/int64 溢出）+ 跨人 IDOR 拦截 + 重复提交幂等
        seq_p1 = streams.space_seq()
        r_pui = tc.post(f"/api/c/promises/{pr_ui['id']}", headers={"Authorization": f"Bearer {rw_sealed_key}"}, json={"done": True})
        assert r_pui.status_code == 200 and r_pui.json()["item"]["done"] is True
        assert [e["data"] for e in _new_collection_events(seq_p1, "promises")] == [{
            "collection": "promises", "action": "person.done_promise", "person_id": pid1, "promise_id": pr_ui["id"], "done": True,
        }]
        # 重复提交 done=True：幂等成功、不再写冗余 row_history，且不广播无变化 SSE
        async with pool.acquire() as c:
            h_before = await c.fetchval("SELECT count(*) FROM row_history WHERE tbl='promises' AND row_id=$1", pr_ui["id"])
        seq_idem = streams.space_seq()
        r_pui2 = tc.post(f"/api/c/promises/{pr_ui['id']}", headers={"Authorization": f"Bearer {rw_sealed_key}"}, json={"done": True})
        assert r_pui2.status_code == 200 and r_pui2.json()["item"]["done"] is True
        async with pool.acquire() as c:
            h_after = await c.fetchval("SELECT count(*) FROM row_history WHERE tbl='promises' AND row_id=$1", pr_ui["id"])
        assert h_after == h_before
        assert _new_collection_events(seq_idem, "promises") == []

        seq_p2 = streams.space_seq()
        st_pm, out_pm = _mcp(tc, niji_sealed_key, "hakoniwa_update", {"collection": "promises", "id": pr_mcp["id"], "data": {"done": True}})
        assert st_pm == "ok" and out_pm["item"]["done"] is True
        assert [e["data"] for e in _new_collection_events(seq_p2, "promises")] == [{
            "collection": "promises", "action": "person.done_promise", "person_id": pid1, "promise_id": pr_mcp["id"], "done": True,
        }]

        seq_p3 = streams.space_seq()
        async with pool.acquire() as c:
            pcid = await confirm_cards.create(
                c, sealer, run_id=None, key="pilot:promise-done", mode="suggested", kind="联系",
                title="卡片兑现约定", why="试点",
                action=card_actions.parse({"type": "update", "collection": "promises", "id": pr_card["id"], "data": {"done": True}}),
                status="open",
            )
            pdec = await confirm_cards.decide(c, env, pcid, "accept", owner_p)
        assert pdec["status"] == "accepted"
        assert [e["data"] for e in _new_collection_events(seq_p3, "promises")] == [{
            "collection": "promises", "action": "person.done_promise", "person_id": pid1, "promise_id": pr_card["id"], "done": True,
        }]

        async with pool.acquire() as c:
            poid = await c.fetchval(
                """INSERT INTO nijika_offers(owner, kind, song_id, line, options, usage, outcome)
                   VALUES ('owner', 'person.focus', $1, '约定兑现了？', $2::jsonb, $3::jsonb, 'shown') RETURNING id""",
                f"person:{pid1}",
                f'[{{"label": "兑现", "action": "person.done_promise", "arg": "{pr_offer["id"]}"}}]',
                f'{{"domain": "person", "target_id": {pid1}}}',
            )
            seq_p4 = streams.space_seq()
            pout = await offers.execute_offer_action(
                c, sealer, owner="owner", offer_id=int(poid),
                action="person.done_promise", arg=str(pr_offer["id"]), actor="owner:tester", today_=TODAY,
            )
            assert pout["ok"] is True and pout["updated"]["promise"]["done"] is True
            assert [e["data"] for e in _new_collection_events(seq_p4, "promises")] == [{
                "collection": "promises", "action": "person.done_promise", "person_id": pid1, "promise_id": pr_offer["id"], "done": True,
            }]

            # 跨人 IDOR + 非法 ID（Unicode ² / 非数字 / int64 溢出）：全部返回 OfferActionError，绝不 500
            for bad_arg in (str(pr_p2["id"]), "²", "not-an-id", str(10**20)):
                bad_oid = await c.fetchval(
                    """INSERT INTO nijika_offers(owner, kind, song_id, line, options, usage, outcome)
                       VALUES ('owner', 'person.focus', $1, '越权/坏ID', $2::jsonb, $3::jsonb, 'shown') RETURNING id""",
                    f"person:{pid1}",
                    f'[{{"label": "兑现", "action": "person.done_promise", "arg": "{bad_arg}"}}]',
                    f'{{"domain": "person", "target_id": {pid1}}}',
                )
                with pytest.raises(offers.OfferActionError):
                    await offers.execute_offer_action(
                        c, sealer, owner="owner", offer_id=int(bad_oid),
                        action="person.done_promise", arg=bad_arg, actor="owner:tester", today_=TODAY,
                    )
            assert await c.fetchval("SELECT done FROM promises WHERE id=$1", pr_p2["id"]) is False

        # 5) 封存作用域（sealed）与入口权限严格隔离
        assert tc.post("/api/c/interactions", headers={"Authorization": f"Bearer {rw_no_seal_key}"}, json={"person_id": pid1, "summary": "无sealed"}).status_code == 403
        assert tc.post("/api/c/interactions", headers={"Authorization": f"Bearer {niji_sealed_key}"}, json={"person_id": pid1, "summary": "nijika走UI"}).status_code == 403
        assert tc.post(f"/api/c/promises/{pr_p2['id']}", headers={"Authorization": f"Bearer {rw_no_seal_key}"}, json={"done": True}).status_code == 403
        st_ns1, _ = _mcp(tc, rw_no_seal_key, "log_interaction", {"person": str(pid1), "summary": "无sealed"})
        st_ns2, _ = _mcp(tc, niji_no_seal_key, "log_interaction", {"person": str(pid1), "summary": "nijika无sealed"})
        assert st_ns1 == "error" and st_ns2 == "error"

    # 6) PG16 双连接并发兑现同一约定（require_undone=True）：FOR UPDATE 串行化，恰 1 胜 1 败，仅 1 条历史与 1 条 SSE
    seq_prace = streams.space_seq()

    async def _done_race(caller: str):
        async with pool.acquire() as conn:
            return await PERSON_DONE_PROMISE.run(
                conn, ActionContext(caller=caller, principal=owner_p, today=TODAY, sealer=sealer),
                {"promise_id": pr_race["id"], "expected_person_id": pid1, "done": True, "require_undone": True},
            )

    r_pair = await asyncio.gather(_done_race("offer"), _done_race("card"), return_exceptions=True)
    ok_r = [x for x in r_pair if not isinstance(x, BaseException)]
    err_r = [x for x in r_pair if isinstance(x, BaseException)]
    assert len(ok_r) == 1 and len(err_r) == 1
    assert isinstance(err_r[0], domains.Invalid) and "已经标为完成了" in str(err_r[0])
    assert len(_new_collection_events(seq_prace, "promises")) == 1
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM row_history WHERE tbl='promises' AND row_id=$1", pr_race["id"]) == 1

    # 7) PG16 双连接并发建同一新联系人：顾问锁串行化建人，绝不产生重名双人行
    async def _log_new(tag: str):
        async with pool.acquire() as conn:
            return await PERSON_LOG_CONTACT.run(
                conn, ActionContext(caller="mcp", principal=owner_p, today=TODAY, sealer=sealer),
                {"person": "并发同名新朋友", "summary": f"并发-{tag}", "kind": "聊天", "create_if_missing": True},
            )

    pn1, pn2 = await asyncio.gather(_log_new("1"), _log_new("2"))
    assert pn1.data["person_id"] == pn2.data["person_id"]
    assert {pn1.data["new_person"], pn2.data["new_person"]} == {True, False}
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM people WHERE name='并发同名新朋友'") == 1
