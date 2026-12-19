"""Wave 3 反蠢改造回归测试：
1. 底册/邮箱/对话多词检索、公司流水与单条安全事件核对单、录音场次与笔记检索；
2. 事件聚合器夜间仅放行故障与收紧普通教务邮件加急、线上在线时不重复双推；
3. 思考层同步不因队首坏文档/冷却文档饿死新文档；
4. 日页 close_pack 纳入年轮当日决定 + day_close 完成后立即重封日页；
5. offers 尊重用户传入内容且拒绝写空模板、follow 冒号状态匹配与短目标名防误撞；
6. 气泡 409 返回正在流式的 assistant_id 供前端自动插话；
7. Mac 采集器 phone_apps 失败短退避、Biome 封存分段跳过、心跳延后与看门狗余量。
"""
from __future__ import annotations

import importlib.util
import json
import struct
import zlib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import (
    cellar,
    day_page,
    domains,
    event_coalescer,
    events,
    follow,
    insight,
    mailbox,
    nijika_bridge,
    offers,
    plain_chat,
    server,
)
from hakoniwa.seal import Sealer
from tests.test_insight import FakeHindsight, nenrin_client

OWNER = "owner:me"
DEPLOY_MAC = Path(__file__).resolve().parent.parent / "deploy" / "mac"


def _load_collector():
    spec = importlib.util.spec_from_file_location("hakoniwa_collector_w3", str(DEPLOY_MAC / "hakoniwa-collector.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.asyncio(loop_scope="session")
async def test_cellar_multiword_extended_search_and_sheets(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    today_ = date(2026, 11, 24)
    async with pool.acquire() as c:
        ctx_id = await c.fetchval(
            """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, book, note, created_by)
               VALUES ($1, '支出', 12800, 'JPY', '其他', '緑華包装', '公司', '合伙卡牌', $2, $3) RETURNING id""",
            today_, sealer.seal("采购纸箱与气泡膜"), OWNER,
        )
        sh_res = await event_coalescer.ingest_event(
            c, sealer,
            source="ops",
            kind="health.fail",
            title="节点磁盘告警",
            summary="OCI 根分区使用率 91%",
            urgency="urgent",
        )
        sh_id = sh_res["shield_event_id"]
        await c.execute(
            """INSERT INTO recording_sessions(session_key, on_date, started_at, ended_at, session_kind, title, place_label, clean_sealed)
               VALUES ('sess-w3-1', $1, $2, $3, 'substantive', $4, $5, $6)""",
            today_,
            datetime(2026, 11, 24, 1, 0, tzinfo=timezone.utc),
            datetime(2026, 11, 24, 1, 30, tzinfo=timezone.utc),
            sealer.seal("及川研究室例会"),
            sealer.seal("早稻田大学"),
            sealer.seal(json.dumps({"usable_summary": "讨论论文第三章消融实验设计"}, ensure_ascii=False)),
        )
        await c.execute(
            """INSERT INTO butler_notes(key, body) VALUES ('pref:coffee', $1)""",
            sealer.seal("手冲浅烘埃塞俄比亚耶加雪菲"),
        )
        await c.execute(
            """INSERT INTO mail_accounts(email, refresh_token, scope, connected_by)
               VALUES ('me@example.com', $1, 'gmail.readonly', $2)""",
            sealer.seal("tok"), OWNER,
        )
        await c.execute(
            """INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, sender, sealed_body, box)
               VALUES ('m-w3-1', 'me@example.com', now(), 'example.com', $1, $2, $3, 'inbox')""",
            sealer.seal("奖学金审核通知"),
            sealer.seal("admin@example.com"),
            sealer.seal("请在周五前提交在学证明与成绩单"),
        )
        await c.execute(
            """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, action_kind, can_agent_act)
               VALUES ('m-w3-1', 'me@example.com', now(), $1, 'example.com', 'school', $2, $3, true, 'human_only', false)""",
            sealer.seal("admin@example.com"),
            sealer.seal("早稻田学务课发来材料补交要求"),
            sealer.seal("提交在学证明"),
        )

        # 1) 多词检索跨标题与正文/摘要命中（邮件、公司账、录音、观察笔记）
        res_mail = await cellar.search_cellar(c, sealer, query="奖学金 成绩单", kind="mail")
        assert any(it["id"] == "m-w3-1" for it in res_mail["items"])

        res_co = await cellar.search_cellar(c, sealer, query="緑華 气泡膜", kind="all")
        assert any(it["kind"] == "company_finance" and it["id"] == str(ctx_id) for it in res_co["items"])

        res_rec = await cellar.search_cellar(c, sealer, query="及川 消融实验", kind="all")
        assert any(it["kind"] == "recording_session" for it in res_rec["items"])

        res_note = await cellar.search_cellar(c, sealer, query="浅烘 耶加雪菲", kind="all")
        assert any(it["kind"] == "note" and it["id"] == "pref:coffee" for it in res_note["items"])

        # 2) 空查询不污染默认浏览结果
        res_empty = await cellar.search_cellar(c, sealer, query="", kind="all")
        assert all(it["kind"] not in ("company_finance", "recording_session", "note") for it in res_empty["items"])

        # 3) company_tx:<id> 核对单返回完整公司流水表单
        co_sheet = await cellar.get_cellar_sheet(c, sealer, kind="mercari", ident=f"company_tx:{ctx_id}")
        assert co_sheet["kind"] == "company_finance" and co_sheet["sheet_mode"] == "tx_edit"
        assert co_sheet["record"]["category"] == "其他"

        # 4) shield:<numeric_id> 返回单条安全事件详情（而非 40 条大列表）
        sh_sheet = await cellar.get_cellar_sheet(c, sealer, kind="shield", ident=str(sh_id))
        assert sh_sheet["kind"] == "shield" and sh_sheet["id"] == str(sh_id) and "节点磁盘告警" in sh_sheet["title"]
        assert "91%" in sh_sheet["summary"] and "91%" in sh_sheet["body_text"]

        # 5) decision 核对单优先调用年轮 search_facts 命中深层决策并带 source_quote
        class _FakeNenrin:
            async def call_tool(self, name, **kwargs):
                assert name == "search_facts" and "ref" in kwargs["query"]
                return {"facts": [{
                    "id": 99999, "project": "箱庭", "category": "decision",
                    "text": "严禁防御性打补丁", "source_quote": "不要用新墙治旧墙",
                    "evidence_date": "2026-11-23", "created_by": "owner",
                }]}

        dec_sheet = await cellar.get_cellar_sheet(c, sealer, kind="decision", ident="99999", nenrin=_FakeNenrin())
        assert dec_sheet["id"] == "99999" and "严禁防御性打补丁" in dec_sheet["title"]
        assert any(f["label"] == "原话" and "不要用新墙治旧墙" in f["value"] for f in dec_sheet["fields"])


@pytest.mark.asyncio(loop_scope="session")
async def test_mailbox_and_plain_chat_multiword_search(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO mail_accounts(email, refresh_token, scope, connected_by)
               VALUES ('me@example.com', $1, 'gmail.readonly', $2)""",
            sealer.seal("tok"), OWNER,
        )
        await c.execute(
            """INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, sender, sealed_body, box)
               VALUES ('mb-1', 'me@example.com', now(), 'rakuten.jp', $1, $2, $3, 'inbox')""",
            sealer.seal("楽天カード 11月账单"),
            sealer.seal("billing@example.com"),
            sealer.seal("本月扣款金额 54200 日元"),
        )
        got_mail = await mailbox.aggregate_inbox(c, sealer, q="楽天 54200")
        assert len(got_mail["messages"]) == 1 and got_mail["messages"][0]["id"] == "mb-1"

        tid = await c.fetchval(
            "INSERT INTO chat_threads(title) VALUES ($1) RETURNING id",
            sealer.seal("箱庭架构梳理"),
        )
        await c.execute(
            """INSERT INTO chat_messages(thread_id, role, status, parts)
               VALUES ($1, 'user', 'done', $2)""",
            tid, sealer.seal(json.dumps([{"type": "text", "text": "帮我排查同步阻塞问题"}], ensure_ascii=False)),
        )
        hits = await plain_chat.search_threads(c, sealer, "架构 阻塞")
        assert len(hits) == 1 and hits[0]["id"] == tid


@pytest.mark.asyncio(loop_scope="session")
async def test_coalescer_night_fault_only_and_school_urgency(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    base_now = datetime(2026, 11, 24, 2, 0, tzinfo=timezone.utc)
    async with pool.acquire() as c:
        # 1) 普通教务邮件（无近期截止日）保持 normal，不误升 urgent
        r_school = await event_coalescer.ingest_mail_signal(
            c, sealer,
            message_id="m-school-plain",
            sender="notice@example.com",
            subject="早稻田大学 教务常规通知",
            summary="下月选课说明已发布",
            mail_kind="school",
            due=None,
            now=base_now,
        )
        assert r_school["tier"] == "normal"

        # 2) 2 天内到期的截止邮件应升 urgent
        r_due = await event_coalescer.ingest_mail_signal(
            c, sealer,
            message_id="m-deadline-near",
            sender="admin@example.com",
            subject="论文提交确认",
            summary="请于明日提交",
            mail_kind="deadline",
            due=date(2026, 11, 25),
            now=base_now,
        )
        assert r_due["tier"] == "urgent"

        # 3) 夜间 fault_only=True 仅放行故障/告警事件，日常邮件与日历同步留在队列里
        await event_coalescer.ingest_event(
            c, sealer,
            source="ops",
            kind="service.fail",
            title="PostgreSQL 连接告警",
            summary="连接池超时",
            urgency="normal",
            now=base_now - timedelta(minutes=30),
        )
        await event_coalescer.ingest_event(
            c, sealer,
            source="calendar",
            kind="calendar.sync",
            title="日历增量同步完成",
            summary="无变化",
            urgency="normal",
            now=base_now - timedelta(minutes=30),
        )
        flushed_night = await event_coalescer.flush_coalesced_queue(
            c, sealer, now=base_now, fault_only=True,
        )
        assert flushed_night["flushed_count"] == 1
        still_queued = await c.fetchval(
            "SELECT count(*) FROM shield_events WHERE disposition = 'queued' AND source IN ('calendar', 'mail')"
        )
        assert still_queued >= 2


@pytest.mark.asyncio(loop_scope="session")
async def test_route_pending_skips_double_push_when_bridge_online(pool, clean, settings, monkeypatch):
    sealer = Sealer(settings.seal_key.get_secret_value())
    pushed: list[str] = []

    async def _fake_notify(p, s, loop, *, key, title, body, urgency="normal"):
        pushed.append(f"{key}:{title}")
        return {"push": {"sent": 1}}

    async def _fake_wake(conn, s, *, event_id, source, kind, title, body, urgency, nenrin_fact_id=None):
        return {"ok": True, "inbox_task_id": 1}

    monkeypatch.setattr(events.notify, "notify", _fake_notify)
    monkeypatch.setattr(event_coalescer, "wake_for_event", _fake_wake)
    env = events.Env(pool=pool, sealer=sealer, settings=settings, loop=None, nenrin=None)

    async with pool.acquire() as c:
        await events.ingest(
            c, sealer, source="mail", kind="mail.notice", external_id="ext-w3-on",
            title="在线测试事件", payload={}, urgency="normal", actor="mail",
        )
    # 在线：已交给虹夏的 inbox 事件不再叠加直推
    async def _online(_conn):
        return True
    monkeypatch.setattr(nijika_bridge, "bridge_is_online", _online)
    await events.route_pending(env)
    assert pushed == []

    # 离线：回落直推提醒
    async with pool.acquire() as c:
        await events.ingest(
            c, sealer, source="mail", kind="mail.notice", external_id="ext-w3-off",
            title="离线测试事件", payload={}, urgency="normal", actor="mail",
        )
    async def _offline(_conn):
        return False
    monkeypatch.setattr(nijika_bridge, "bridge_is_online", _offline)
    await events.route_pending(env)
    assert any("离线测试事件" in p for p in pushed)


@pytest.mark.asyncio(loop_scope="session")
async def test_insight_sync_does_not_starve_behind_exhausted_or_cooling_docs(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    on = settings.model_copy(update={"insight_url": "http://hs.test"})
    now_ = datetime(2026, 11, 24, 3, 0, tzinfo=timezone.utc)
    nen = nenrin_client(settings, facts=[])
    async with pool.acquire() as c:
        g1 = await domains.create(c, domains.COLLECTIONS["goals"], {"title": "旧卡死目标", "status": "进行中"}, sealer, OWNER, "test")
        g2 = await domains.create(c, domains.COLLECTIONS["goals"], {"title": "冷却中目标", "status": "进行中"}, sealer, OWNER, "test")
        g3 = await domains.create(c, domains.COLLECTIONS["goals"], {"title": "全新目标", "status": "进行中"}, sealer, OWNER, "test")

    docs = await insight.collect(pool, nen, sealer)
    by_id = {d["document_id"]: d for d in docs}
    d1, d2 = by_id[f"goal:{g1['id']}"], by_id[f"goal:{g2['id']}"]
    h1, h2 = insight.content_hash(d1["content"]), insight.content_hash(d2["content"])
    await insight.save_attempts(pool, {
        d1["document_id"]: {"h": h1, "n": 5, "level": len(insight.variants(d1)) - 1, "sent": h1, "at": (now_ - timedelta(hours=2)).isoformat()},
        d2["document_id"]: {"h": h2, "n": 1, "level": 0, "sent": h2, "at": (now_ - timedelta(minutes=2)).isoformat()},
    })

    fake = FakeHindsight()
    res = await insight.sync(pool, nen, sealer, on, limit=1, now=now_, transport=httpx.MockTransport(fake.handler))
    assert res["submitted"] == 1
    assert [it["document_id"] for it in fake.retained] == [f"goal:{g3['id']}"]
    assert res["pending"] == [d2["document_id"]]
    assert res["gave_up"] == [d1["document_id"]]


@pytest.mark.asyncio(loop_scope="session")
async def test_day_page_close_pack_decided_and_day_close_auto_freeze(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    yday = date(2026, 11, 23)
    now_ = datetime(2026, 11, 24, 1, 0, tzinfo=timezone.utc)

    class _FakeNenrin:
        async def facts(self, *, limit=500):
            return [{
                "id": 4301, "project": "箱庭", "category": "decision",
                "source_kind": "user_decision",
                "text": "全面清理箱庭运行短板", "evidence_date": yday.isoformat(),
            }]

    async with pool.acquire() as c:
        pack = await day_page.close_pack(c, sealer, settings, yday, now=now_, nenrin=_FakeNenrin())
        assert pack is not None
        assert pack["decided"]["facts"] == 1
        assert pack["decided"]["decisions"][0]["text"] == "全面清理箱庭运行短板"

        tid = await c.fetchval(
            """INSERT INTO nijika_inbox(sender, task_kind, job, content, payload, bridge_status)
               VALUES ('system', 'scheduled_job', 'day_close', $1, $2::jsonb, 'claimed') RETURNING id""",
            sealer.seal("日终收尾"),
            json.dumps({"context": {"slot": yday.isoformat()}}),
        )
        await domains.create(
            c, domains.COLLECTIONS["journal"],
            {"on_date": yday.isoformat(), "body": "今日收尾日记已写好"},
            sealer, "nijika", "chat",
        )

    fake_brain = SimpleNamespace(
        settings=settings,
        nenrin=_FakeNenrin(),
        live_runs={},
        now=lambda: now_,
    )
    out = await nijika_bridge.complete_task(
        pool, sealer, fake_brain,
        {"task_id": tid, "status": "done", "reply": "昨日日记已落库"},
    )
    assert out["ok"] is True
    async with pool.acquire() as c:
        frozen = await day_page.latest(c, sealer, yday)
        assert frozen is not None and frozen["version"] == 1
        assert any("今日收尾日记已写好" in j["body"] for j in frozen["page"]["journal"])


@pytest.mark.asyncio(loop_scope="session")
async def test_offers_and_follow_quality_guards(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    today_ = date(2026, 11, 24)
    async with pool.acquire() as c:
        g = await domains.create(c, domains.COLLECTIONS["goals"], {"title": "论文推进", "status": "进行中"}, sealer, OWNER, "test")
        ev = await domains.create(c, domains.COLLECTIONS["life_events"], {"title": "逛下北泽", "on_date": today_.isoformat()}, sealer, OWNER, "test")
        p = await domains.create(c, domains.COLLECTIONS["people"], {"name": "华维"}, sealer, OWNER, "test")

        # 1) goal.log_progress 尊重传入的具体进展文案
        of_g = await offers.log(
            c, OWNER,
            offers.offer("goal.focus", "记一笔", [{"label": "记进展", "action": "goal.log_progress"}]),
            usage={"domain": "goal", "target_id": g["id"]},
        )
        res_g = await offers.execute_offer_action(c, sealer, owner=OWNER, offer_id=of_g["id"], action="goal.log_progress", arg="写完第三章实验分析", today_=today_)
        assert res_g["updated"]["goal_log"]["note"] == "写完第三章实验分析"

        # 2) event.add_journal 拒绝空模板污染，传入实话才写入
        of_ev = await offers.log(
            c, OWNER,
            offers.offer("event.focus", "记随感", [{"label": "补随感", "action": "event.add_journal"}]),
            usage={"domain": "event", "target_id": ev["id"]},
        )
        with pytest.raises(offers.OfferActionError):
            await offers.execute_offer_action(c, sealer, owner=OWNER, offer_id=of_ev["id"], action="event.add_journal", arg="", today_=today_)
        res_ev = await offers.execute_offer_action(c, sealer, owner=OWNER, offer_id=of_ev["id"], action="event.add_journal", arg="在旧唱片店淘到绝版专辑", today_=today_)
        assert res_ev["updated"]["journal"]["body"] == "在旧唱片店淘到绝版专辑"

        # 3) person.log_contact 支持「渠道：内容」
        of_p = await offers.log(
            c, OWNER,
            offers.offer("person.focus", "记往来", [{"label": "记联系", "action": "person.log_contact", "arg": "电话：对账本周代购运费"}]),
            usage={"domain": "person", "target_id": p["id"]},
        )
        res_p = await offers.execute_offer_action(c, sealer, owner=OWNER, offer_id=of_p["id"], action="person.log_contact", arg="电话：对账本周代购运费", today_=today_)
        assert res_p["updated"]["interaction"]["kind"] == "电话"
        assert res_p["updated"]["interaction"]["summary"] == "对账本周代购运费"

        # 4) follow.sync_goal_facts：冒号状态关闭目标；3 字短目标防误撞但引号命中
        g_short = await domains.create(c, domains.COLLECTIONS["goals"], {"title": "学英语", "status": "进行中"}, sealer, OWNER, "test")
        g_linked = await domains.create(c, domains.COLLECTIONS["goals"], {"title": "早稻田学位申请", "status": "进行中"}, sealer, OWNER, "test")
        await c.execute("UPDATE goals SET nenrin_fact = 8801 WHERE id = $1", g_linked["id"])
        synced = await follow.sync_goal_facts(c, [], [
            {"id": 8801, "category": "decision", "text": "学位申请状态：完成", "created_by": "claude"},
            {"id": 8802, "category": "verified", "text": "路上随便聊起学英语的方法", "created_by": "claude", "evidence_date": today_.isoformat()},
            {"id": 8803, "category": "verified", "text": "「学英语」精听 40 分钟", "created_by": "claude", "evidence_date": today_.isoformat()},
        ])
        assert synced == 2
        assert await c.fetchval("SELECT status FROM goals WHERE id=$1", g_linked["id"]) == "完成"
        notes = [r["note"] for r in await c.fetch("SELECT note FROM goal_logs WHERE goal_id=$1", g_short["id"])]
        assert len(notes) == 1 and "ref" in notes[0]


@pytest.mark.asyncio(loop_scope="session")
async def test_bubble_409_returns_streaming_assistant_id(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    app = server.build_app(settings.model_copy(update={"dev_owner": True}))
    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        # 在服务启动后再插入流式回复（避免 lifespan 启动恢复把预置的 streaming 标记成失败）
        async with pool.acquire() as c:
            tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
            aid = await c.fetchval(
                """INSERT INTO chat_messages(thread_id, role, status, parts)
                   VALUES ($1, 'assistant', 'streaming', $2) RETURNING id""",
                tid, sealer.seal("[]"),
            )
        r = tc.post(
            "/api/chat/bubble",
            headers={"Origin": settings.origin},
            json={"thread_id": tid, "text": "顺便补充一句"},
        )
        assert r.status_code == 409
        body = r.json()
        assert body["error"] == "busy" and body["assistant_id"] == aid


def test_collector_wave3_backoff_biome_cache_heartbeat_and_wall(tmp_path):
    c = _load_collector()
    now = datetime(2026, 11, 24, 3, 0, tzinfo=timezone.utc)

    # 1) phone_apps 失败短退避 15 分钟，成功后才记 6 小时 asked_at
    ev1, st1 = c.collect_phone_apps({}, now=now, run=lambda *_a, **_k: None)
    assert ev1 == [] and "asked_at" not in st1 and st1["retry_after"] == now.timestamp() + c.PHONE_APPS_FAIL_BACKOFF
    ev2, st2 = c.collect_phone_apps(st1, now=now + timedelta(minutes=5), run=lambda *_a, **_k: {"x": "y"})
    assert ev2 == []   # 5 分钟内退避
    def _ok_run(args, timeout=20):
        if "devices" in args:
            return {"result": {"devices": [{
                "identifier": "u1",
                "hardwareProperties": {"reality": "physical", "deviceType": "iPhone"},
                "connectionProperties": {"pairingState": "paired"},
            }]}}
        return {"result": {"apps": [{"bundleIdentifier": "com.test.app", "name": "测试应用"}]}}
    ev3, st3 = c.collect_phone_apps(st1, now=now + timedelta(minutes=16), run=_ok_run)
    assert len(ev3) == 1 and st3["asked_at"] == (now + timedelta(minutes=16)).timestamp()
    assert "retry_after" not in st3

    # 2) _entry_wall 给父进程留足 AW/Biome/Git 60s 余量
    wall = c._entry_wall(["--vault", "/v", "--photos", "/p", "--screentime"])
    assert wall >= sum(c.PART_SECONDS.values()) + 3 * c.KILL_GRACE + 70

    # 3) run_split 在后续还要跑 AW/Biome/Git 时，两个子进程都不提前发心跳
    seen_argvs = []
    def _fake_runner(argv, part, sec):
        seen_argvs.append((part, list(argv)))
        return 0
    args = SimpleNamespace(
        vault="/v", photos="/p", photos_since="", server="https://x", name="mac",
        bootstrap=False, allow_mass_delete=False, aw=True, screentime=False, git=False,
    )
    assert c.run_split(args, runner=_fake_runner) == 0
    assert all("--no-heartbeat" in argv for _, argv in seen_argvs)

    # 4) Biome 封存分段缓存：早于 since_ts 的旧分段二轮直接跳过读取，最新 2 段始终重读
    dev_dir = tmp_path / "DEV1"
    dev_dir.mkdir()
    def _write_segb(name, apple_ts, bundle):
        b = bundle.encode()
        payload = b"\x18\x01\x21" + struct.pack("<d", apple_ts) + b"\x32" + bytes([len(b)]) + b
        body = struct.pack("<Ii", zlib.crc32(payload), 0) + payload
        trailer = struct.pack("<iid", len(body), 1, apple_ts)
        body += b"\0" * (-len(body) % 4)
        (dev_dir / name).write_bytes(b"SEGB" + struct.pack("<id", 1, 0.0) + b"\0" * 16 + body + b"\0" * 64 + trailer)

    old_unix = now.timestamp() - 72 * 3600
    recent_unix = now.timestamp() - 3600
    _write_segb("0001", old_unix - c.APPLE_EPOCH, "com.old.one")
    _write_segb("0002", recent_unix - c.APPLE_EPOCH, "com.new.two")
    _write_segb("0003", recent_unix - c.APPLE_EPOCH + 60, "com.new.three")
    span_cache: dict = {}
    since_ts = now.timestamp() - 24 * 3600
    evs_first = c.biome_device_events(str(dev_dir), since_ts=since_ts, span_cache=span_cache)
    assert "0001" in span_cache and "0002" not in span_cache and "0003" not in span_cache
    assert len(evs_first) == 3

    parsed_files: list[str] = []
    orig_segb = c.segb_entries
    def _spy_segb(path):
        parsed_files.append(Path(path).name)
        return orig_segb(path)
    c.segb_entries = _spy_segb
    evs_second = c.biome_device_events(str(dev_dir), since_ts=since_ts, span_cache=span_cache)
    assert "0001" not in parsed_files and parsed_files == ["0002", "0003"]
    assert len(evs_second) == 2
