"""第 4 块后端测试：054_app_insights_and_focus 迁移、GET /api/os/insights 指纹增量刷新、
POST /api/os/focus-glance 安静陪伴边界与 offers.offer() 白名单闭环、以及 offers.py 留骨去肉核验。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import app_insights, domains, offers, server
from hakoniwa.seal import Sealer

from test_butler import FakeLLM, make_brain

OWNER = "owner:dev"


def test_offers_skeleton_kept_and_mechanical_templates_removed():
    """核验 offers.py 留骨去肉：登记表与节制骨架保留，机械拼句与关键词猜词函数彻底移除。"""
    for dead_fn in ("_infer_event_kinds", "_infer_tx_categories", "_draft_context_offer"):
        assert not hasattr(offers, dead_fn), f"机械模板函数 {dead_fn} 必须彻底移除"
    for bone in ("ACTIONS", "PACED", "offer", "log", "decide", "mute", "held", "quiet", "execute_offer_action", "undo_offer_action"):
        assert hasattr(offers, bone), f"核心骨架 {bone} 必须完整保留"
    assert "os.focus" in offers.PACED


@pytest.mark.asyncio(loop_scope="session")
async def test_app_insights_zero_ms_cache_and_fingerprint_gated_refresh(pool, clean, settings):
    today_ = datetime.now().date()
    llm = FakeLLM([
        json.dumps({
            "line": "论文初稿离截止只剩一天，今天还没记进展。",
            "options": [
                {"label": "记今日推进", "action": "goal.log_progress"},
                {"label": "越权假动作", "action": "fake.nonexistent"},
            ],
        }, ensure_ascii=False),
    ])
    brain, _ = await make_brain(pool, settings, llm)
    sealer = Sealer(settings.seal_key.get_secret_value())
    transport = httpx.MockTransport(llm.handler)

    app = server.build_app(settings.model_copy(update={"dev_owner": True}))
    h = {"Origin": settings.origin}

    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        server.state.llm_transport = transport
        server.state.brain.transport = transport
        # 1) 初始空库读取：0 次模型调用，全部返回空串 ""
        r0 = tc.get("/api/os/insights", headers=h)
        assert r0.status_code == 200, r0.text
        data0 = r0.json()
        assert set(app_insights.APP_IDS).issubset(set(data0["items"].keys()))
        assert data0["items"]["goals"]["line"] == ""
        assert llm.requests == []

    # 2) 写入一条真实目标，触发 goals 单窗口刷新：调用 1 次轻量模型，过滤掉 fake.nonexistent
    async with pool.acquire() as c:
        g_row = await domains.create(
            c, domains.COLLECTIONS["goals"],
            {"title": "完成硕士论文初稿", "status": "进行中", "target_date": today_.isoformat()},
            sealer, OWNER, "test",
        )

    cfg = await brain.config()
    stat1 = await app_insights.refresh_app_insights(
        pool, cfg, sealer, None, today_=today_, transport=transport, app_ids=("goals",),
    )
    assert stat1["refreshed"] == 1
    assert len(llm.requests) == 1

    # 3) 数据未变再次刷新：指纹命中，0 次模型调用！
    stat2 = await app_insights.refresh_app_insights(
        pool, cfg, sealer, None, today_=today_, transport=transport, app_ids=("goals",),
    )
    assert stat2["refreshed"] == 0 and stat2["skipped_unchanged"] == 1
    assert len(llm.requests) == 1

    # 4) GET /api/os/insights 秒读缓存，且只含合法登记动作
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        cached = tc.get("/api/os/insights", headers=h).json()
        g_ins = cached["items"]["goals"]
        assert "论文初稿" in g_ins["line"]
        assert [o["action"] for o in g_ins["options"]] == ["goal.log_progress"]

    # 5) 一句话洞察与点选提议走快速模型（max_tokens=1024），同时不抹空事实句
    llm_factual = FakeLLM([json.dumps({"line": "请检查  与 goal_steps 表", "options": []}, ensure_ascii=False)])
    async with pool.acquire() as c:
        await domains.update(c, domains.COLLECTIONS["goals"], g_row["id"], {"progress": 40}, sealer, actor=OWNER)
    await app_insights.refresh_app_insights(
        pool, cfg, sealer, None, today_=today_, transport=httpx.MockTransport(llm_factual.handler), app_ids=("goals",),
    )
    assert llm_factual.requests[0]["model"] == cfg.model_fast and llm_factual.requests[0]["max_tokens"] == 1024
    async with pool.acquire() as c:
        after_factual = await app_insights.read_insights_cache(c)
        assert after_factual["items"]["goals"]["line"] == "请检查  与 goal_steps 表"

    # 6) 目标归档清空后刷新：0 次模型调用直接清空陈旧洞察
    llm_empty = FakeLLM(["绝不应被调用"])
    async with pool.acquire() as c:
        await domains.update(c, domains.COLLECTIONS["goals"], g_row["id"], {"status": "完成"}, sealer, actor=OWNER)
    stat3 = await app_insights.refresh_app_insights(
        pool, cfg, sealer, None, today_=today_, transport=httpx.MockTransport(llm_empty.handler), app_ids=("goals",),
    )
    assert stat3["cleared_empty"] == 1
    assert llm_empty.requests == []


@pytest.mark.asyncio(loop_scope="session")
async def test_focus_glance_human_only_silence_whitelist_act_undo_and_damping(pool, clean, settings):
    today_iso = datetime.now().date().isoformat()
    llm = FakeLLM([
        # 第 1 次：human_only 焦点（W3-5 允许纯事实提醒，但任何动作按钮都被置空禁止）
        json.dumps({
            "line": "楽天卡 11 月账单 54,200 日元将在 11 月 27 日扣款，记得留够余额。",
            "options": [{"label": "帮我付款", "action": "mail.archive"}],
        }, ensure_ascii=False),
        # 第 2 次：给 goal 返回 1 句自然陪伴 + 2 个真动作 + 1 个编造假动作（应被白名单剔除）
        json.dumps({
            "line": "初稿今天就是原定截止日，要是已经推进了一段可以先记上一笔。",
            "options": [
                {"label": "记今日推进", "action": "goal.log_progress"},
                {"label": "顺延一周", "action": "goal.defer_target", "arg": "2026-11-18", "confirm": "确认把截止日顺延到 2026-11-18？"},
                {"label": "自动写完论文", "action": "goal.auto_finish_magic"},
            ],
        }, ensure_ascii=False),
        # 第 3 次：普通项目焦点，模型觉得无需打扰，返回空串安静陪伴
        json.dumps({"line": "", "options": []}, ensure_ascii=False),
        # 第 4 次：阶段 2 取消 7 天硬冷却阻尼后，模型自行决定是否说话
        json.dumps({"line": "初稿进度有变化可以随时记一笔。", "options": []}, ensure_ascii=False),
    ])
    await make_brain(pool, settings, llm)
    sealer = Sealer(settings.seal_key.get_secret_value())
    transport = httpx.MockTransport(llm.handler)

    async with pool.acquire() as c:
        g_row = await domains.create(
            c, domains.COLLECTIONS["goals"],
            {"title": "完成硕士论文初稿", "status": "进行中", "target_date": today_iso},
            sealer, OWNER, "test",
        )
        gid = g_row["id"]

    app = server.build_app(settings.model_copy(update={"dev_owner": True}))
    h = {"Origin": settings.origin}

    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        server.state.llm_transport = transport
        server.state.brain.transport = transport

        # 1) W3-5：can_agent_act === False（如信用卡还款/实名认证/本人寄件）：允许纯事实提醒，但严格禁止附带自动动作按钮
        r_human = tc.post(
            "/api/os/focus-glance",
            headers=h,
            json={
                "app": "mail",
                "kind": "mail_todo",
                "id": "msg-rakuten-bill",
                "title": "楽天カード 11月ご請求額確定のお知らせ",
                "summary": "11月27日需本人网银扣款 54,200 日元",
                "can_agent_act": False,
            },
        )
        assert r_human.status_code == 200
        assert "54,200" in r_human.json()["line"] and r_human.json()["options"] == []
        assert len(llm.requests) == 1

        # 2) 可协同的领域焦点（goal）：调用快速模型，过滤掉编造动作，落库 nijika_offers 并支持执行+撤销
        r_goal = tc.post(
            "/api/os/focus-glance",
            headers=h,
            json={
                "app": "goals",
                "domain": "goal",
                "kind": "goal",
                "id": gid,
                "title": "完成硕士论文初稿",
                "summary": "进行中",
                "can_agent_act": True,
            },
        )
        assert r_goal.status_code == 200, r_goal.text
        body = r_goal.json()
        assert "初稿今天就是原定截止日" in body["line"]
        assert [o["action"] for o in body["options"]] == ["goal.log_progress", "goal.defer_target"]
        oid = body["offer"]["id"]

        act_res = tc.post("/api/offers/act", headers=h, json={"offer_id": oid, "action": "goal.log_progress"}).json()
        assert act_res["ok"] is True and act_res["undoable"] is True
        undo_res = tc.post("/api/offers/undo", headers=h, json={"offer_id": oid}).json()
        assert undo_res["ok"] is True

        # 3) 模型判断没必要插嘴时：安静返回空
        r_quiet = tc.post(
            "/api/os/focus-glance",
            headers=h,
            json={"app": "projects", "kind": "project", "id": "hakoniwa", "title": "hakoniwa", "summary": "平稳运行中", "can_agent_act": True},
        ).json()
        assert r_quiet["line"] == "" and r_quiet["options"] == []

        # 4) 阶段 2 已拆 7 天硬冷却阻尼：即使连着忽略 3 次也不锁死模型，模型正常走深想链路自行判断
        async with pool.acquire() as c:
            sample = offers.offer("goal.focus", "顺手记一笔？", [{"label": "记今日推进", "action": "goal.log_progress"}])
            for _ in range(3):
                logged = await offers.log(c, OWNER, sample)
                await offers.decide(c, OWNER, logged["id"], "ignored")

        req_count_before = len(llm.requests)
        r_after = tc.post(
            "/api/os/focus-glance",
            headers=h,
            json={"app": "goals", "domain": "goal", "id": gid, "title": "完成硕士论文初稿", "can_agent_act": True},
        ).json()
        assert "初稿进度" in r_after["line"] and r_after["options"] == []
        assert len(llm.requests) == req_count_before + 1
        assert llm.requests[-1]["max_tokens"] == 1024


@pytest.mark.asyncio(loop_scope="session")
async def test_all_nine_app_snapshots_and_full_refresh_endpoint(pool, clean, settings):
    """覆盖不传 app_ids 的全量 9 窗口刷新与 GET /api/os/insights?refresh=1，逐项核验真实表字段映射。"""
    from datetime import timedelta

    today_ = datetime.now().date()
    now_ = datetime.now(timezone.utc)
    sealer = Sealer(settings.seal_key.get_secret_value())

    async with pool.acquire() as c:
        await domains.create(
            c, domains.COLLECTIONS["goals"],
            {"title": "准备周五研讨会发表", "status": "进行中", "target_date": today_.isoformat()},
            sealer, OWNER, "test",
        )
        await c.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ($1, $2, $3, $4)",
            "me@example.com", sealer.seal("tok"), "gmail.readonly gmail.send", OWNER,
        )
        await c.execute(
            """INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, sender, status)
               VALUES ($1, $2, $3, $4, $5, $6, 'done')""",
            "msg-todo-1", "me@example.com", now_, "example.edu",
            sealer.seal("金曜ゼミ発表資料提出"), sealer.seal("导师 <seminar@example.com>"),
        )
        await c.execute(
            """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, due, important)
               VALUES ($1, $2, $3, $4, $5, 'school', $6, $7, true, $8, true)""",
            "msg-todo-1", "me@example.com", now_,
            sealer.seal("导师 <seminar@example.com>"), "example.edu",
            sealer.seal("周五研讨会前提交发表幻灯片"), sealer.seal("周四晚前发出定稿"), today_,
        )
        await c.execute(
            """INSERT INTO mail_outbox(account, to_addrs, subject, body, why, status, created_by)
               VALUES ($1, $2, $3, $4, $5, 'pending', $6)""",
            "me@example.com", ["seminar@example.com"],
            sealer.seal("Re: 金曜ゼミ発表資料"), sealer.seal("先生、添付いたします。"), "拟好的回信", "butler:organize",
        )
        p_row = await domains.create(
            c, domains.COLLECTIONS["people"],
            {"name": "示例联系人", "relation": "朋友", "every_days": 7},
            sealer, OWNER, "test",
        )
        await domains.create(
            c, domains.COLLECTIONS["interactions"],
            {"person_id": p_row["id"], "on_date": (today_ - timedelta(days=20)).isoformat(), "kind": "消息", "summary": "上次聊合作"},
            sealer, OWNER, "test",
        )
        await domains.create(
            c, domains.COLLECTIONS["transactions"],
            {"on_date": today_.isoformat(), "direction": "支出", "amount": 18500, "currency": "JPY", "category": "餐饮", "owner": "个人"},
            sealer, OWNER, "test",
        )
        await domains.create(
            c, domains.COLLECTIONS["health_metrics"],
            {"on_date": today_.isoformat(), "kind": "睡眠", "value": 7.5, "unit": "小时"},
            sealer, OWNER, "test",
        )
        await domains.create(
            c, domains.COLLECTIONS["life_events"],
            {"on_date": today_.isoformat(), "kind": "学业", "title": "完成箱庭第四块联调"},
            sealer, OWNER, "test",
        )
        await c.execute(
            "INSERT INTO watch_state(key, fails, since) VALUES ($1, 3, $2)",
            "probe:cardmkt-web", now_,
        )

        # 直接核验 5 个关键快照字段不丢数、不错位
        mail_snap, mail_has = await app_insights._collect_single_app_snapshot(c, sealer, None, "mail", today_)
        assert mail_has is True
        assert mail_snap["open_todos"][0]["action"] == "周四晚前发出定稿"
        assert mail_snap["pending_drafts"][0]["to"] == "seminar@example.com"

        people_snap, people_has = await app_insights._collect_single_app_snapshot(c, sealer, None, "people", today_)
        assert people_has is True
        assert people_snap["quiet_people"] == [{"name": "示例联系人", "days_quiet": 20}]

        money_snap, money_has = await app_insights._collect_single_app_snapshot(c, sealer, None, "money", today_)
        assert money_has is True
        assert money_snap["month_spent"] == {"JPY": 18500.0}

        dev_snap, dev_has = await app_insights._collect_single_app_snapshot(c, sealer, None, "devices", today_)
        assert dev_has is True
        assert dev_snap["down_heartbeats"] == ["probe:cardmkt-web"]

        today_snap, today_has = await app_insights._collect_single_app_snapshot(c, sealer, None, "today", today_)
        assert today_has is True
        assert today_snap["urgent_mail"] == ["周四晚前发出定稿"]
        assert today_snap["drafts_count"] == 1

    # 全量 9 窗口刷新（不传 app_ids，且走 GET /api/os/insights?refresh=1）
    llm = FakeLLM([
        json.dumps({"line": f"第 {idx} 个窗口有新动向值得留意。", "options": []}, ensure_ascii=False)
        for idx in range(1, 12)
    ])
    brain, _ = await make_brain(pool, settings, llm)
    transport = httpx.MockTransport(llm.handler)
    cfg = await brain.config()

    stat_all = await app_insights.refresh_app_insights(
        pool, cfg, sealer, None, today_=today_, transport=transport,
    )
    # 8 个有真实数据的窗口刷新（projects 因 nenrin=None 为空置 0）
    assert stat_all["refreshed"] == 8
    assert stat_all["cleared_empty"] == 1

    app = server.build_app(settings.model_copy(update={"dev_owner": True}))
    h = {"Origin": settings.origin}
    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        server.state.llm_transport = transport
        server.state.brain.transport = transport
        r_force = tc.get("/api/os/insights?refresh=1", headers=h)
        assert r_force.status_code == 200, r_force.text
        items = r_force.json()["items"]
        for active_aid in ("today", "goals", "mail", "people", "money", "health", "memories", "devices"):
            assert "窗口有新动向" in items[active_aid]["line"]
        assert items["projects"]["line"] == ""


@pytest.mark.asyncio(loop_scope="session")
async def test_is_human_only_mail_db_fallback_via_mail_info(pool, clean, settings):
    """未显式传 can_agent_act: false 时，focus-glance 通过 mail_info(message_id=...) 准确识别仅限本人办理邮件。"""
    now_ = datetime.now(timezone.utc)
    llm = FakeLLM([json.dumps({"line": "建行账单本期应还 91.69 元，记得按期还款。", "options": [{"label": "帮我还", "action": "mail.archive"}]}, ensure_ascii=False)])
    await make_brain(pool, settings, llm)
    sealer = Sealer(settings.seal_key.get_secret_value())
    transport = httpx.MockTransport(llm.handler)

    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ($1, $2, $3, $4)",
            "me@example.com", sealer.seal("tok"), "gmail.readonly", OWNER,
        )
        for mid, dom, kind in (
            ("imap:qq:ccb-bill-1", "vip.ccb.com", "bill"),
            ("gmail-prof-1", "example.edu", "school"),
        ):
            await c.execute(
                """INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, sender, status)
                   VALUES ($1, 'me@example.com', $2, $3, $4, $5, 'done')""",
                mid, now_, dom, sealer.seal(mid), sealer.seal(dom),
            )
            await c.execute(
                """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action)
                   VALUES ($1, 'me@example.com', $2, $3, $4, $5, $6, $7, true)""",
                mid, now_, sealer.seal(dom), dom, kind, sealer.seal("摘要"), sealer.seal("待办"),
            )

        # 若 053 已合入（存在 action_kind / can_agent_act 列），显式设置两封信的分流列；
        # 若尚未合入 053，也在子事务内模拟 053 列并验证完回滚，两种环境均 100% 覆盖！
        cols = {
            r["column_name"]
            for r in await c.fetch(
                "SELECT column_name FROM information_schema.columns WHERE table_name='mail_info' AND table_schema='public'"
            )
        }
        if "action_kind" in cols and "can_agent_act" in cols:
            await c.execute(
                "UPDATE mail_info SET action_kind='human_only', can_agent_act=false WHERE message_id='imap:qq:ccb-bill-1'"
            )
            await c.execute(
                "UPDATE mail_info SET action_kind='draft_reply', can_agent_act=true WHERE message_id='gmail-prof-1'"
            )
            assert await app_insights._is_human_only_mail(c, "imap:qq:ccb-bill-1") is True
            assert await app_insights._is_human_only_mail(c, "gmail-prof-1") is False
        else:
            assert await app_insights._is_human_only_mail(c, "imap:qq:ccb-bill-1") is True
            assert await app_insights._is_human_only_mail(c, "gmail-prof-1") is False
            tr = c.transaction()
            await tr.start()
            try:
                await c.execute("ALTER TABLE mail_info ADD COLUMN action_kind text NOT NULL DEFAULT 'none'")
                await c.execute("ALTER TABLE mail_info ADD COLUMN can_agent_act boolean NOT NULL DEFAULT false")
                await c.execute(
                    "UPDATE mail_info SET action_kind='human_only', can_agent_act=false WHERE message_id='imap:qq:ccb-bill-1'"
                )
                await c.execute(
                    "UPDATE mail_info SET action_kind='draft_reply', can_agent_act=true WHERE message_id='gmail-prof-1'"
                )
                assert await app_insights._is_human_only_mail(c, "imap:qq:ccb-bill-1") is True
                assert await app_insights._is_human_only_mail(c, "gmail-prof-1") is False
            finally:
                await tr.rollback()

    app = server.build_app(settings.model_copy(update={"dev_owner": True}))
    h = {"Origin": settings.origin}
    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        server.state.llm_transport = transport
        server.state.brain.transport = transport
        # W3-5：不传 can_agent_act 时，服务端仍通过 mail_info 识别 human_only，允许纯事实提醒但彻底剔除动作按钮
        r_bill = tc.post(
            "/api/os/focus-glance",
            headers=h,
            json={
                "app": "mail",
                "kind": "mail_todo",
                "id": "imap:qq:ccb-bill-1",
                "title": "中国建设银行信用卡电子账单",
                "summary": "本期应还 91.69 元",
            },
        )
        assert r_bill.status_code == 200
        assert "91.69" in r_bill.json()["line"] and r_bill.json()["options"] == []
        assert len(llm.requests) == 1
