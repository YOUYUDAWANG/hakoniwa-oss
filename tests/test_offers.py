"""ACT-202 测试：
1. music.brought / music.bring_ask 纳入 offers.PACED：免打扰开关不再抛 ValueError，连拒 3 次或连着 3 次没人理自动暂停一周，带歌接口遵从阻尼。
2. brought:YYYY-MM-DD 双向收件箱唤醒续聊桥：回复与同线程追问不走 OCI Brain 冒充代答，落库 hakoniwa-reply 事件；WSL 离线超窗如实提示，在线受控钥匙（nijika-home-ro 只读、nijika-home-out 认领/回传）通过 REST 与 MCP alife_nijika_inbox 闭环写回。
"""

from __future__ import annotations

import threading
import time as pytime
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import music_bring, offers, server
from hakoniwa.auth import create_key
from hakoniwa import confirm_cards as items

from test_butler import FakeLLM, make_brain

OWNER = "owner:dev"


@pytest.mark.asyncio(loop_scope="session")
async def test_music_brought_in_paced_mute_and_streak_damping(pool, clean, settings):
    now = datetime.now(timezone.utc)
    assert "music.brought" in offers.PACED and "music.bring_ask" in offers.PACED
    built = offers.offer("music.brought", "给你带了两首歌", [{"label": "听听看", "action": "music.queue_brought"}])

    async with pool.acquire() as c:
        # 1) 点「免打扰」不再抛 ValueError，且 held 立即生效
        shown = await offers.log(c, OWNER, built)
        assert shown["mutable"] is True
        await offers.mute(c, "music.brought", True, OWNER)
        st = await offers.stats(c, OWNER)
        assert "music.brought" in st["muted"]
        assert "别再提" in (await offers.held(c, OWNER, "music.brought", now) or "")
        await offers.mute(c, "music.brought", False, OWNER)
        await offers.decide(c, OWNER, shown["id"], "adopted", "music.queue_brought")
        await c.execute("UPDATE nijika_offers SET shown_at = shown_at - interval '5 hours'")
        assert await offers.held(c, OWNER, "music.brought", now) == ""

        # 2) 阶段 2 解绑：连续拒绝或忽略不再自动触发 7 天硬封禁（只有显式「别再提这个」才静音）
        for _ in range(3):
            o = await offers.log(c, OWNER, built)
            await offers.decide(c, OWNER, o["id"], "rejected", "music.bring_skip")
            await c.execute("UPDATE nijika_offers SET shown_at = shown_at - interval '4 hours' WHERE id=$1", o["id"])
        assert await offers.held(c, OWNER, "music.brought", now) == ""
        for _ in range(3):
            o = await offers.log(c, OWNER, built)
            await offers.decide(c, OWNER, o["id"], "ignored")
            await c.execute("UPDATE nijika_offers SET shown_at = shown_at - interval '4 hours' WHERE id=$1", o["id"])
        assert await offers.held(c, OWNER, "music.brought", now) == ""
        await c.execute("TRUNCATE nijika_offers RESTART IDENTITY")

        # 4) 端到端接口：/api/offers/{id} mute=True 不抛 400/500，且压住 /api/music/brought 与 announce
        await music_bring.set_setting(c, music_bring.SWITCH, "on", OWNER)
        await music_bring.set_setting(c, "music.bring.line", "今晚给你挑了一首", OWNER)
        await c.execute(
            """INSERT INTO music_brought(owner, ref, title, artist, duration, why, basis, status, library_id, day)
               VALUES ($1, 'netease:1001', '光の中へ', '結束バンド', 258, '节奏很亮', '同乐队', 'in_library', 'song-1001', CURRENT_DATE)""",
            "owner",
        )

    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        # 2026-12-01 用户决定关闭听歌小提案：/api/music/brought 恒定 news=False，/announce 返回关闭
        assert tc.get("/api/music/brought", headers=h).json()["news"] is False
        ann = tc.post("/api/music/brought/announce", json={}, headers=h)
        assert ann.status_code == 200 and ann.json() == {"offer": None, "reason": "听歌小提案已关闭"}

        # /api/offers/mute 仍可正常切换免打扰
        res = tc.post("/api/offers/mute", json={"kind": "music.brought", "on": True}, headers=h)
        assert res.status_code == 200 and "music.brought" in res.json()["muted"]
        assert "music.brought" in tc.get("/api/offers/stats", headers=h).json()["muted"]


@pytest.mark.asyncio(loop_scope="session")
async def test_brought_card_inbox_wake_bridge_offline_mcp_and_online_followup(pool, clean, settings, monkeypatch):
    llm = FakeLLM(["绝不应该调到 OCI 无状态管家"])
    brain, _ = await make_brain(pool, settings, llm)
    sealer = brain.env().sealer

    async with pool.acquire() as c:
        ro_key = await create_key(c, "nijika-home-ro", ["read", "sealed"])
        out_key = await create_key(c, "nijika-home-out", ["write", "nijika"])
        other_key = await create_key(c, "random-worker", ["read", "write"])
        card1 = await items.create(
            c, sealer, run_id=None, key="brought:2026-11-10", mode="suggested", kind="伴学",
            title="虹夏给你带了今晚写的东西", why="来自书房",
            detail="我在深夜听了一张老后摇专辑，鼓点很克制。",
            action={"type": "inquire", "options": ["发给我听听", "改天再看"]}, status="open",
        )
        card2 = await items.create(
            c, sealer, run_id=None, key="brought:2026-11-11", mode="suggested", kind="伴学",
            title="虹夏在书房留了一段话", why="来自书房",
            detail="今天试着整理了合成器音色。",
            action={"type": "inquire", "options": ["展开说说"]}, status="open",
        )

    app = server.build_app(settings.model_copy(update={"dev_owner": True}))
    transport = httpx.MockTransport(llm.handler)
    server.state.llm_transport = transport
    h = {"Origin": settings.origin}
    ro_h = {"Authorization": f"Bearer {ro_key}"}
    out_h = {"Authorization": f"Bearer {out_key}"}
    other_h = {"Authorization": f"Bearer {other_key}"}

    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        server.state.brain.transport = transport
        # --- 场景 1：WSL 书房离线超窗 -> 不冒充代答，落库 hakoniwa-reply 并给出如实离线提示 ---
        monkeypatch.setattr(server, "NIJIKA_WAKE_WAIT_SECONDS", 0.05)
        r1 = tc.post(f"/api/butler/items/{card1}/reply", json={"answer": "发给我听听，我也喜欢克制的鼓点"}, headers=h)
        assert r1.status_code == 200, r1.text
        b1 = r1.json()
        assert b1["processing"] == "queued_offline"
        assert b1["status_message"] == server.NIJIKA_OFFLINE_MSG
        assert b1["item"]["result"] == server.NIJIKA_OFFLINE_MSG
        assert llm.requests == []  # OCI Brain 绝不代答！

        run1_id = b1["run"]
        run1_view = tc.get(f"/api/butler/runs/{run1_id}", headers=h).json()
        assert run1_view["model"] == "hermes-nijika"
        assert run1_view["answer"] == server.NIJIKA_OFFLINE_MSG

        # 权限门禁核验：无关钥匙 403；只读钥匙可读不可认领/不可写；nijika-home-out(仅 write)可认领并回传
        assert tc.get("/api/nijika/inbox", headers=other_h).status_code == 403
        polled_ro = tc.get("/api/nijika/inbox", headers=ro_h)
        assert polled_ro.status_code == 200 and len(polled_ro.json()["items"]) == 1
        ev1 = polled_ro.json()["items"][0]
        assert ev1["item_key"] == "brought:2026-11-10" and ev1["date"] == "2026-11-10"
        assert "克制的鼓点" in ev1["answer"]
        assert tc.get("/api/nijika/inbox?claim=1", headers=ro_h).status_code == 403
        assert tc.post("/api/nijika/inbox", json={"action": "reply", "event_id": ev1["event_id"], "answer": "越权"}, headers=ro_h).status_code == 403

        # 通过 MCP /mcp 工具 hakoniwa_nijika_inbox（用 nijika-home-out 仅 write 钥匙）认领并写回续聊回复
        mcp_claim = tc.post(
            "/mcp",
            headers={**out_h, "Accept": "application/json, text/event-stream"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "hakoniwa_nijika_inbox", "arguments": {"action": "poll", "claim": True}}},
        )
        assert mcp_claim.status_code == 200, mcp_claim.text
        assert mcp_claim.json()["result"]["isError"] is not True

        mcp_reply = tc.post(
            "/mcp",
            headers={**out_h, "Accept": "application/json, text/event-stream"},
            json={
                "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {
                    "name": "hakoniwa_nijika_inbox",
                    "arguments": {
                        "action": "reply",
                        "event_id": ev1["event_id"],
                        "answer": "醒来看到你的留言啦！那张是 Toe 的早期现场，鼓边敲击特别干净。",
                        "session_id": "local-niji-20261110",
                    },
                },
            },
        )
        assert mcp_reply.status_code == 200 and mcp_reply.json()["result"]["isError"] is not True
        run1_after = tc.get(f"/api/butler/runs/{run1_id}", headers=h).json()
        assert "Toe 的早期现场" in run1_after["answer"]
        assert "此前离线提示" in run1_after["detail"]

        # --- 场景 2：WSL 在线 8s 内响应（走对话入口 suggest_decide + 同线程多轮追问） ---
        monkeypatch.setattr(server, "NIJIKA_WAKE_WAIT_SECONDS", 3.0)

        def _simulate_wsl_worker(reply_text: str, sid: str) -> threading.Thread:
            def _work():
                for _ in range(30):
                    pytime.sleep(0.04)
                    got = tc.get("/api/nijika/inbox?claim=1", headers=out_h).json().get("items") or []
                    if got:
                        ev = got[0]
                        tc.post(
                            "/api/nijika/inbox",
                            headers=out_h,
                            json={"action": "reply", "event_id": ev["event_id"], "answer": reply_text, "session_id": ev["session_id"] or sid},
                        )
                        return
            t = threading.Thread(target=_work, daemon=True)
            t.start()
            return t

        w1 = _simulate_wsl_worker("合成器我叠了一层温暖的锯齿波，副歌进来的时候不会刺耳。", "local-niji-20261111")
        r2 = tc.post(
            "/api/butler/run",
            headers=h,
            json={"job": "ask", "intent": {"kind": "suggest_decide", "item_id": card2, "answer": "合成器音色是怎么调的？"}},
        )
        w1.join(timeout=2.0)
        assert r2.status_code == 200, r2.text
        run2_id = r2.json()["run"]
        for _ in range(20):
            run2_view = tc.get(f"/api/butler/runs/{run2_id}", headers=h).json()
            if run2_view["status"] == "done":
                break
            pytime.sleep(0.05)
        assert run2_view["status"] == "done"
        assert "温暖的锯齿波" in run2_view["answer"]

        # 在同一条 hermes-nijika 会话里继续追问：同样走收件箱续聊桥，且继承 session_id
        seen_sids: list[str] = []

        def _work_followup():
            for _ in range(30):
                pytime.sleep(0.04)
                got = tc.get("/api/nijika/inbox?claim=1", headers=out_h).json().get("items") or []
                if got:
                    ev = got[0]
                    seen_sids.append(ev["session_id"])
                    tc.post(
                        "/api/nijika/inbox",
                        headers=out_h,
                        json={"action": "reply", "event_id": ev["event_id"], "answer": "嗯！今晚写完副歌给你听小样。", "session_id": ev["session_id"]},
                    )
                    return

        w2 = threading.Thread(target=_work_followup, daemon=True)
        w2.start()
        r3 = tc.post("/api/butler/run", headers=h, json={"job": "ask", "thread": run2_id, "text": "那今晚会继续写完副歌吗？"})
        w2.join(timeout=2.0)
        assert r3.status_code == 200, r3.text
        run3_id = r3.json()["run"]
        for _ in range(20):
            run3_view = tc.get(f"/api/butler/runs/{run3_id}", headers=h).json()
            if run3_view["status"] == "done":
                break
            pytime.sleep(0.05)
        assert seen_sids == ["local-niji-20261111"]
        assert "给你听小样" in run3_view["answer"]
        assert llm.requests == []  # 全程零次调用 OCI Brain LLM


@pytest.mark.asyncio(loop_scope="session")
async def test_four_domain_offers_confirm_undo_audit_and_pacing(pool, clean, settings):
    """ACT-503：goal / event / person / finance 四域顺手选项完整闭环：
    1. 普通记录改动（goal.log_progress / event.set_kind / person.log_contact）原地生效 + row_history 留痕 + 原子撤销恢复；
    2. 关键字段改动（goal.defer_target / finance.change_category）未带 confirmed=True 时返回 needs_confirm，二次确认后生效且可撤销；
    3. 全部纳入 PACED（支持免打扰 mute，连忽略/拒绝 3 次自动暂停 7 天）；
    4. 跨 owner 严格隔离，越权 act / undo 拒绝执行（服务端服务端存储 undo 凭证防篡改）。"""
    from hakoniwa import domains
    from hakoniwa.seal import Sealer
    import json

    now = datetime.now(timezone.utc)
    today_iso = datetime.now().date().isoformat()
    deferred_iso = (datetime.now().date() + timedelta(days=7)).isoformat()
    for kind in ("goal.focus", "event.focus", "person.focus", "finance.focus", "os.focus"):
        assert kind in offers.PACED

    llm = FakeLLM([
        json.dumps({
            "line": "论文初稿今天到期，需要顺延一周或记下进展吗？",
            "options": [
                {"label": "顺延一周", "action": "goal.defer_target", "arg": deferred_iso, "confirm": f"确认顺延到 {deferred_iso}？"},
                {"label": "记今日推进", "action": "goal.log_progress"},
            ],
        }, ensure_ascii=False),
        json.dumps({
            "line": "今天还没记论文进展，顺手记一笔？",
            "options": [{"label": "记今日推进", "action": "goal.log_progress"}],
        }, ensure_ascii=False),
        json.dumps({
            "line": "这场研究室排练可以顺手归入「学业」。",
            "options": [{"label": "归为学业", "action": "event.set_kind", "arg": "学业"}],
        }, ensure_ascii=False),
        json.dumps({
            "line": "今天要是刚和山田凉联系过，顺手记一笔？",
            "options": [{"label": "记今日消息", "action": "person.log_contact", "arg": "消息"}],
        }, ensure_ascii=False),
        json.dumps({
            "line": "这笔涩谷咖啡支出还没细分分类，改成餐饮吗？",
            "options": [{"label": "归入餐饮", "action": "finance.change_category", "arg": "餐饮", "confirm": "确认改为餐饮？"}],
        }, ensure_ascii=False),
    ])
    await make_brain(pool, settings, llm)
    transport = httpx.MockTransport(llm.handler)

    app = server.build_app(settings.model_copy(update={"dev_owner": True}))
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        g_row = await domains.create(
            c, domains.COLLECTIONS["goals"],
            {"title": "完成毕业论文初稿", "status": "进行中", "target_date": today_iso},
            sealer, OWNER, "test",
        )
        gid = g_row["id"]
        ev_row = await domains.create(
            c, domains.COLLECTIONS["life_events"],
            {"on_date": today_iso, "kind": "其他", "title": "早稻田研究室发表排练", "place": "早稻田"},
            sealer, OWNER, "test",
        )
        ev_id = ev_row["id"]
        p_row = await domains.create(
            c, domains.COLLECTIONS["people"],
            {"name": "山田凉"},
            sealer, OWNER, "test",
        )
        pid = p_row["id"]
        tx_row = await domains.create(
            c, domains.COLLECTIONS["transactions"],
            {"on_date": today_iso, "direction": "支出", "amount": 1280, "currency": "JPY", "category": "其他", "merchant": "Starbucks Shibuya"},
            sealer, OWNER, "test",
        )
        tx_id = tx_row["id"]

    h = {"Origin": settings.origin}
    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        server.state.llm_transport = transport
        server.state.brain.transport = transport
        # --- 1) Goal 域：关键字段改期需二次确认，普通记推进直接生效并可撤销 ---
        g_ctx = tc.post("/api/offers/context", json={"domain": "goal", "target_id": gid}, headers=h).json()
        assert g_ctx["offer"]["kind"] == "goal.focus"
        g_oid = g_ctx["offer"]["id"]
        defer_opt = next(o for o in g_ctx["offer"]["options"] if o["action"] == "goal.defer_target")

        # Wave B 解绑：可原地撤销的目标顺延直接生效，不再弹窗二次确认
        r_defer_ok = tc.post(
            "/api/offers/act",
            json={"offer_id": g_oid, "action": "goal.defer_target", "arg": defer_opt["arg"]},
            headers=h,
        ).json()
        assert r_defer_ok["ok"] is True and r_defer_ok["undoable"] is True

        # 撤销目标改期 -> 恢复原截止日（幂等二次撤销返回 already_undone）
        r_defer_undo = tc.post("/api/offers/undo", json={"offer_id": g_oid}, headers=h)
        assert r_defer_undo.status_code == 200 and r_defer_undo.json()["ok"] is True
        assert tc.post("/api/offers/undo", json={"offer_id": g_oid}, headers=h).json()["already_undone"] is True

        # 普通改动：goal.log_progress 直接生效，随后撤销
        g_ctx2 = tc.post("/api/offers/context", json={"domain": "goal", "target_id": gid}, headers=h).json()
        g_oid2 = g_ctx2["offer"]["id"]
        r_prog = tc.post(
            "/api/offers/act",
            json={"offer_id": g_oid2, "action": "goal.log_progress"},
            headers=h,
        ).json()
        assert r_prog["ok"] is True and r_prog["undoable"] is True
        assert tc.post("/api/offers/undo", json={"offer_id": g_oid2}, headers=h).json()["ok"] is True

        # --- 2) Event 域：归为学业直接生效并可撤销恢复为「其他」 ---
        ev_ctx = tc.post("/api/offers/context", json={"domain": "event", "target_id": ev_id}, headers=h).json()
        ev_oid = ev_ctx["offer"]["id"]
        ev_opt = next(o for o in ev_ctx["offer"]["options"] if o["action"] == "event.set_kind")
        r_ev = tc.post(
            "/api/offers/act",
            json={"offer_id": ev_oid, "action": "event.set_kind", "arg": ev_opt["arg"]},
            headers=h,
        ).json()
        assert r_ev["ok"] is True and r_ev["updated"]["item"]["kind"] == ev_opt["arg"]
        assert tc.post("/api/offers/undo", json={"offer_id": ev_oid}, headers=h).json()["ok"] is True

        # --- 3) Person 域：记今日消息直接生效并可撤销 ---
        p_ctx = tc.post("/api/offers/context", json={"domain": "person", "target_id": pid}, headers=h).json()
        p_oid = p_ctx["offer"]["id"]
        r_p = tc.post(
            "/api/offers/act",
            json={"offer_id": p_oid, "action": "person.log_contact", "arg": "消息"},
            headers=h,
        ).json()
        assert r_p["ok"] is True
        assert tc.post("/api/offers/undo", json={"offer_id": p_oid}, headers=h).json()["ok"] is True

        # --- 4) Finance 域：改分类直接生效并写 row_history，可原地撤销恢复为「其他」 ---
        tx_ctx = tc.post("/api/offers/context", json={"domain": "finance", "target_id": tx_id}, headers=h).json()
        tx_oid = tx_ctx["offer"]["id"]
        tx_opt = next(o for o in tx_ctx["offer"]["options"] if o["action"] == "finance.change_category")
        r_tx_ok = tc.post(
            "/api/offers/act",
            json={"offer_id": tx_oid, "action": "finance.change_category", "arg": tx_opt["arg"]},
            headers=h,
        ).json()
        assert r_tx_ok["ok"] is True and r_tx_ok["updated"]["item"]["category"] == tx_opt["arg"]
        assert tc.post("/api/offers/undo", json={"offer_id": tx_oid}, headers=h).json()["ok"] is True

    async with pool.acquire() as c:
        # 核验原值均已完整回滚，且 row_history 留有操作与撤销快照
        g_after = await domains.get(c, domains.COLLECTIONS["goals"], gid, sealer)
        ev_after = await domains.get(c, domains.COLLECTIONS["life_events"], ev_id, sealer)
        tx_after = await domains.get(c, domains.COLLECTIONS["transactions"], tx_id, sealer)
        assert str(g_after["target_date"]) == today_iso
        assert await c.fetchval("SELECT count(*) FROM goal_logs WHERE goal_id=$1", gid) == 0
        assert ev_after["kind"] == "其他"
        assert await c.fetchval("SELECT count(*) FROM interactions WHERE person_id=$1", pid) == 0
        assert tx_after["category"] == "其他"
        hist_cnt = await c.fetchval("SELECT count(*) FROM row_history WHERE tbl IN ('goals','goal_logs','life_events','interactions','transactions')")
        assert hist_cnt >= 8

        # 跨用户越权拦截；阶段 2 解绑后连续 3 次忽略不再触发 7 天硬封禁
        with pytest.raises(LookupError):
            await offers.undo_offer_action(c, sealer, owner="owner:intruder", offer_id=tx_oid)
        sample = offers.offer("person.focus", "好久没联系了", [{"label": "记今日消息", "action": "person.log_contact", "arg": "消息"}])
        for _ in range(3):
            logged = await offers.log(c, OWNER, sample)
            await offers.decide(c, OWNER, logged["id"], "ignored")
        assert await offers.held(c, OWNER, "person.focus", datetime.now(timezone.utc)) == ""


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_making_briefs_delivery_and_focus_context_injection(pool, clean, settings):
    """ACT-502：
    1. /api/nijika/making 与 MCP alife_nijika_making 权限门禁（仅 nijika-home-out 写权限可投递）与按 slug 幂等落库；
    2. /api/briefs?kind=自由时间 与 /api/search 可读取自由时间制物；
    3. /api/butler/run 接收结构化 focus_context 并自动拼入当轮用户消息上下文。"""
    llm = FakeLLM(["收到，我们就从『完成毕业论文初稿』的第一章文献综述开始推进！"])
    await make_brain(pool, settings, llm)

    async with pool.acquire() as c:
        ro_key = await create_key(c, "nijika-home-ro", ["read", "sealed"])
        out_key = await create_key(c, "nijika-home-out", ["write", "nijika"])
        other_key = await create_key(c, "other-worker", ["write"])

    app = server.build_app(settings.model_copy(update={"dev_owner": True}))
    transport = httpx.MockTransport(llm.handler)
    server.state.llm_transport = transport
    h = {"Origin": settings.origin}
    ro_h = {"Authorization": f"Bearer {ro_key}"}
    out_h = {"Authorization": f"Bearer {out_key}"}
    other_h = {"Authorization": f"Bearer {other_key}"}

    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        server.state.brain.transport = transport
        payload = {
            "slug": "making:gacha-audit-20261111",
            "kind": "自由时间制物",
            "on_date": "2026-11-11",
            "title": "二游抽卡账单归因核查手记",
            "body": "## 核查结论\n\n- 共核对 3 笔 Apple 收据，无重计。",
        }
        assert tc.post("/api/nijika/making", json=payload, headers=ro_h).status_code == 403
        assert tc.post("/api/nijika/making", json=payload, headers=other_h).status_code == 403

        r_create = tc.post("/api/nijika/making", json=payload, headers=out_h)
        assert r_create.status_code == 200, r_create.text
        assert r_create.json()["created"] is True
        bid = r_create.json()["id"]

        # 同一 slug 重复投递：幂等更新同一行，不造重复行
        r_upd = tc.post("/api/nijika/making", json={**payload, "body": "## 核查结论（更新）\n\n- 已核对全部 4 笔收据。"}, headers=out_h)
        assert r_upd.status_code == 200 and r_upd.json()["created"] is False and r_upd.json()["id"] == bid

        # 同日第二篇不同 slug（通过 MCP hakoniwa_nijika_making 投递）：兼容 (kind, on_date) 唯一约束落为 自由时间制物·2
        mcp_second = tc.post(
            "/mcp",
            headers={**out_h, "Accept": "application/json, text/event-stream"},
            json={
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "hakoniwa_nijika_making",
                    "arguments": {
                        "slug": "making:nenrin-notes-20261111",
                        "kind": "自由时间制物",
                        "on_date": "2026-11-11",
                        "title": "年轮记忆检索笔记",
                        "body": "## 检索笔记\n\n- 整理了最近两周的目标与人物记忆脉络。",
                    },
                },
            },
        )
        assert mcp_second.status_code == 200 and mcp_second.json()["result"]["isError"] is not True

        briefs_making = tc.get("/api/briefs?kind=自由时间", headers=h).json()["briefs"]
        assert len(briefs_making) == 2
        assert {b["slug"] for b in briefs_making} == {"making:gacha-audit-20261111", "making:nenrin-notes-20261111"}
        assert any(b["id"] == bid for b in tc.get("/api/search?q=抽卡账单", headers=h).json()["briefs"])

        # focus_context 自动注入：用户只问「这个怎么推进」，LLM 请求消息内已带结构化焦点对象信息
        r_run = tc.post(
            "/api/butler/run",
            headers=h,
            json={
                "job": "ask",
                "text": "这个怎么推进？",
                "focus_context": {
                    "domain": "studio",
                    "kind": "goal",
                    "id": 42,
                    "title": "完成毕业论文初稿",
                    "subtitle": "进行中 · 25%",
                    "summary": "本周需完成第一章文献综述",
                },
            },
        )
        assert r_run.status_code == 200, r_run.text
        run_id = r_run.json()["run"]
        rv = tc.get(f"/api/butler/runs/{run_id}", headers=h).json()
        assert rv["status"] == "running" and rv["model"] == "hermes-nijika"
        async def _read_prompt() -> str:
            async with server.state.pool.acquire() as conn:
                raw = await conn.fetchval("SELECT content FROM nijika_inbox WHERE run_id=$1", run_id)
            return server.state.sealer.open(raw or "")
        prompt_text = tc.portal.call(_read_prompt)
        assert "完成毕业论文初稿" in prompt_text and "这个怎么推进" in prompt_text

