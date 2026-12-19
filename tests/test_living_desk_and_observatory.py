"""活态书桌（Living Desk）、全景观测台（ref 双轨财务隔离）、原件地窖与共处意识端到端测试。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
from zoneinfo import ZoneInfo

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import (
    cellar,
    daytalk,
    domains,
    insight,
    living_desk,
    loop,
    nenrin,
    nijika_bridge,
    observatory,
    presence,
    pulse,
    server,
    streams,
)
from hakoniwa.auth import Principal, create_key
from hakoniwa.seal import Sealer

from fakes import FakeHub, FakeNenrin

JST = ZoneInfo("Asia/Tokyo")
OWNER_HEADERS = {"Cf-Access-Authenticated-User-Email": "owner@example.com"}


def _mcp_call(tc: TestClient, key: str, tool: str, args: dict) -> tuple[str, dict | str]:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
    resp = tc.post(
        "/mcp",
        json=body,
        headers={
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        },
    )
    assert resp.status_code == 200
    res = resp.json().get("result", {})
    text = "".join(c.get("text", "") for c in res.get("content", []))
    if res.get("isError"):
        return "error", text
    return "ok", res.get("structuredContent") or json.loads(text)


def _setup_external_mocks(monkeypatch):
    fake = FakeNenrin()
    hub = FakeHub()
    real_nenrin = nenrin.NenrinClient
    real_loop = loop.LoopClient
    real_insight = insight.client
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_nenrin(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(loop, "LoopClient", lambda s: real_loop(s, transport=httpx.MockTransport(hub.handler)))
    monkeypatch.setattr(
        insight,
        "client",
        lambda st_cfg, transport=None, timeout=60.0: real_insight(
            st_cfg, transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"items": [], "results": [], "content": ""})), timeout=timeout
        ),
    )


# ---------- 1. 默认熟食台面合成、Sealer 密文存储、反黑话门禁与 30 版回退栈 ----------


@pytest.mark.asyncio(loop_scope="session")
async def test_living_desk_synthesis_encryption_plain_guard_and_30_version_rollback(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    today_d = date(2026, 11, 12)

    async with pool.acquire() as conn:
        # 1a. 还没人摆过台面：程序每次现合成一份，照实标 system，不落库、不署虹夏的名（2026-11-12）。
        # 原来第一次读就存成第 1 版，写着「清晨自动为你摆好首屏台面」，下午还挂着这句。
        snap0 = await living_desk.get_desk_snapshot(conn, sealer, today_d=today_d)
        assert snap0["ok"] is True
        assert snap0["version"] == 0 and snap0["actor"] == "system" and snap0["curated_by"] == "system"
        assert snap0["reason_note"] == "" and snap0["can_rollback"] is False
        assert snap0["cartridge"] == "sunlit"
        assert snap0["manifest"]["lead_compass"]["title"] == "现在没有等你定的事"
        assert snap0["manifest"]["lead_compass"]["why_now"] == ""          # 空库就说空，不编一句迎宾词
        assert snap0["manifest"]["shield_whisper"]["text"] == ""           # 没挡过东西就不说「都替你接住了」
        assert len(snap0["manifest"]["curated_cards"]) <= 3
        assert await conn.fetchval("SELECT count(*) FROM desk_state") == 0

        # 一个「进行中」的目标不会被程序顶上来当主线（预期过那三个目标没有想做的感觉）
        await conn.execute("INSERT INTO goals(title, status, created_by) VALUES ('日语进阶', '进行中', 'test')")
        snap_goal = await living_desk.get_desk_snapshot(conn, sealer, today_d=today_d)
        assert snap_goal["manifest"]["lead_compass"]["id"] == "empty"

        # 虹夏摆了第 1 版：从这时起才有版本、理由和密文
        await living_desk.update_desk_manifest(
            conn, sealer,
            manifest={"lead_compass": {"title": "晴窗下先把发表稿过一遍", "why_now": "周五就要讲了。", "half_step": "对照表已经放在手边。"}, "curated_cards": []},
            reason_note="今天只放发表这一件", actor="nijika", today_d=today_d,
        )
        snap1 = await living_desk.get_desk_snapshot(conn, sealer, today_d=today_d)
        assert snap1["version"] == 1 and snap1["actor"] == "nijika" and snap1["curated_by"] == "nijika"
        assert snap1["reason_note"] == "今天只放发表这一件"
        assert snap1["manifest"]["lead_compass"]["title"] == "晴窗下先把发表稿过一遍"
        # 推给网页的变更也要带上是谁摆的，不然页面内容是她的、最上面却写「虹夏还没摆台面」
        pushed = [ev for ev in streams.recent_space_events(limit=5) if ev["event"] == "desk_patch"][-1]["data"]
        assert pushed["actor"] == "nijika" and pushed["curated_by"] == "nijika" and pushed["reason_note"] == "今天只放发表这一件"
        assert living_desk.desk_patch_payload(snap0)["curated_by"] == "system"

        # 核验数据库底层密文存储
        raw_sealed = await conn.fetchval("SELECT manifest_sealed FROM desk_state WHERE version = 1")
        assert raw_sealed.startswith("enc:v1:")
        assert "晴窗" not in raw_sealed

        # 1b. 写入跨源卷宗与心愿单，核验密文落盘与合成提取
        d1 = await living_desk.upsert_dossier(
            conn,
            sealer,
            slug="waseda-seminar",
            title="及川研周五发表幻灯片定稿",
            narrative="教务与研究室来信已对齐，重点补充实验对照表。",
            half_step="已替你把三组基准延迟整理成表格草稿，过目即可贴入。",
            priority=90,
            due_date=today_d + timedelta(days=2),
            project="早稻田研究",
            evidence_refs=[{"kind": "mail", "id": "msg_waseda_1", "label": "研究室日程信"}],
        )
        w1 = await living_desk.upsert_wish(
            conn,
            sealer,
            slug="bocchi-vinyl",
            kind="release",
            title="結束バンド黑胶再版预约",
            query_hint="結束バンド アナログ盤",
            target_price=5500,
            status="hit",
            note="塔店涩谷刚放出少量补货名额",
            hit_summary="涩谷店今日开放预约，符合心理价位",
        )
        d_raw = await conn.fetchrow("SELECT narrative_sealed, half_step_sealed FROM dossiers WHERE id = $1", d1["id"])
        assert d_raw["narrative_sealed"].startswith("enc:v1:")
        assert d_raw["half_step_sealed"].startswith("enc:v1:")
        w_raw = await conn.fetchval("SELECT note_sealed FROM wishes WHERE id = $1", w1["id"])
        assert w_raw.startswith("enc:v1:")

        synth = await living_desk.synthesize_default_manifest(conn, sealer, today_d=today_d)
        assert synth["lead_compass"]["dossier_slug"] == "waseda-seminar"
        assert any(c["kind"] == "wish" for c in synth["curated_cards"])

        # 1c. Wave B 解绑：超额副卡温和截取到 MAX_CURATED_CARDS，不再抛 ValueError 拒收整份台面
        sliced = await living_desk.update_desk_manifest(
            conn,
            sealer,
            manifest={
                "lead_compass": {"title": "今日主线"},
                "curated_cards": [
                    {"title": "第一张卡"},
                    {"title": "第二张卡"},
                    {"title": "第三张卡"},
                    {"title": "第四张超限卡"},
                ],
            },
            today_d=today_d,
        )
        assert len(sliced["manifest"]["curated_cards"]) == living_desk.MAX_CURATED_CARDS

        # 1d. 连续写入至第 35 版（含初始第 1 版与 1c 的第 2 版），核验严格保留最近 30 版 + 连续栈式撤回 + SSE 广播
        streams.clear_space_events()
        for i in range(3, 36):
            await living_desk.update_desk_manifest(
                conn,
                sealer,
                manifest={
                    "lead_compass": {
                        "title": f"第{i}次台面编排主焦点",
                        "why_now": "按最新轻重缓急为你重新理顺桌面。",
                        "half_step": "草稿已备妥在手边。",
                    },
                    "curated_cards": [{"title": f"随手副卡第{i}版", "summary": "点开即可查阅原件。"}],
                },
                mode="deep_work",
                reason_note=f"第{i}轮桌面轻调",
                today_d=today_d,
            )

        total_rows = await conn.fetchval("SELECT count(*) FROM desk_state")
        min_ver = await conn.fetchval("SELECT min(version) FROM desk_state")
        max_ver = await conn.fetchval("SELECT max(version) FROM desk_state")
        assert total_rows == 30
        assert min_ver == 6
        assert max_ver == 35

        rb1 = await living_desk.rollback_desk(conn, sealer, today_d=today_d)
        assert rb1["version"] == 34
        assert rb1["manifest"]["lead_compass"]["title"] == "第34次台面编排主焦点"

        rb2 = await living_desk.rollback_desk(conn, sealer, today_d=today_d)
        assert rb2["version"] == 33
        assert rb2["manifest"]["lead_compass"]["title"] == "第33次台面编排主焦点"

        recent_sse = streams.recent_space_events(limit=5)
        assert any(ev["event"] == "desk_patch" and ev["data"].get("rolled_back") is True for ev in recent_sse)


# ---------- 2. 视觉演出卡带切换、锁死保护、1 秒回退与 CSS 安全门禁 ----------


@pytest.mark.asyncio(loop_scope="session")
async def test_stage_cartridges_lock_rollback_and_css_whitelist(pool, clean):
    async with pool.acquire() as conn:
        listed = await living_desk.stage_op(conn, op="list")
        slugs = [c["slug"] for c in listed["cartridges"]]
        assert slugs[:3] == ["sunlit", "midnight", "zine"]
        assert listed["cartridge"] == "sunlit"

        # 本人切到雨夜暗房并锁定
        mounted = await living_desk.stage_op(conn, op="mount", cartridge_id="midnight", actor="owner", reason_note="深夜写代码切暗房")
        assert mounted["ok"] is True
        assert mounted["cartridge"] == "midnight"

        locked = await living_desk.stage_op(conn, op="lock", cartridge_id="midnight", actor="owner")
        assert locked["active"]["locked"] is True

        # 虹夏后台自动尝试切画报折页 -> 被锁礼貌拦下
        blocked = await living_desk.stage_op(conn, op="mount", cartridge_id="zine", actor="nijika")
        assert blocked["ok"] is False
        assert blocked["locked"] is True
        assert blocked["cartridge"] == "midnight"

        # 本人亲自切换仍可放行，且点 rollback 1 秒退回上一套
        owner_switch = await living_desk.stage_op(conn, op="mount", cartridge_id="zine", actor="owner")
        assert owner_switch["ok"] is True
        assert owner_switch["cartridge"] == "zine"

        reverted = await living_desk.stage_op(conn, op="rollback", actor="owner")
        assert reverted["cartridge"] == "midnight"

        # 拦截危险 CSS 注入与越界变量名
        with pytest.raises(ValueError, match="命名空间"):
            await living_desk.stage_op(
                conn,
                op="register",
                cartridge_id="bad-var",
                name="非法变量测试",
                css_vars={"--evil-global": "#000"},
            )
        with pytest.raises(ValueError, match="不安全内容"):
            await living_desk.stage_op(
                conn,
                op="register",
                cartridge_id="bad-url",
                name="外部注入测试",
                css_vars={"--space-bg": "url(https://evil.example/x.png)"},
            )


# ---------- 4. 全景观测台 ref 双轨财务物理隔离、原件地窖防跨轨穿透、共处意识与 MCP 全链路 ----------


@pytest.mark.asyncio(loop_scope="session")
async def test_observatory_dual_finance_cellar_presence_and_mcp_e2e(pool, clean, settings, monkeypatch):
    _setup_external_mocks(monkeypatch)
    sealer = Sealer(settings.seal_key.get_secret_value())
    today_d = date.today()

    async with pool.acquire() as conn:
        # 写入个人预算、个人流水与个人订阅
        await domains.create(
            conn,
            domains.COLLECTIONS["budgets"],
            {"category": "餐饮", "owner": "个人", "currency": "JPY", "monthly_limit": 45000},
            sealer,
            "owner",
            "test",
        )
        personal_tx = await domains.create(
            conn,
            domains.COLLECTIONS["transactions"],
            {
                "on_date": today_d.isoformat(),
                "direction": "支出",
                "amount": 1280,
                "currency": "JPY",
                "category": "餐饮",
                "merchant": "下北泽咖喱食堂",
                "owner": "个人",
                "note": "和同学午饭聚餐",
            },
            sealer,
            "owner",
            "test",
        )
        await conn.execute(
            """INSERT INTO manual_subscriptions (service, plan, amount, currency, period, next_renewal, owner, active)
               VALUES ('Apple Music', '学生月付', 580, 'JPY', 'month', $1, '个人', true)""",
            today_d,
        )

        # 写入公司经营支出、公司回款收入与煤炉在途单（测试 ref 绝不混入个人账！）
        company_cost_tx = await domains.create(
            conn,
            domains.COLLECTIONS["transactions"],
            {
                "on_date": today_d.isoformat(),
                "direction": "支出",
                "amount": 32000,
                "currency": "JPY",
                "category": "公司经营",
                "merchant": "秋叶原卡牌仕入",
                "owner": "公司",
                "note": "整盒采购批次A",
            },
            sealer,
            "owner",
            "test",
        )
        await domains.create(
            conn,
            domains.COLLECTIONS["transactions"],
            {
                "on_date": today_d.isoformat(),
                "direction": "收入",
                "amount": 50000,
                "currency": "JPY",
                "category": "收入",
                "merchant": "メルカリ売上振込",
                "owner": "公司",
                "note": "十月下旬煤炉结算回款",
            },
            sealer,
            "owner",
            "test",
        )
        escrow_id = await conn.fetchval(
            """INSERT INTO escrow_orders
               (source, ext_id, marketplace, title, ordered_on, gross_amount, est_net_amount, currency, owner, stage, note)
               VALUES ('mercari_system', 'm99887766', 'mercari', '結束バンド 初回限定アクスタ', $1, 8800, 7720, 'JPY', '公司', 'awaiting_shipment', '买家已付款待今晚便利店寄出')
               RETURNING id""",
            today_d,
        )

        # 写入一封加密原信、一位联系人、一条健康睡眠与一条 ActivityWatch 采样
        await conn.execute(
            "INSERT INTO mail_accounts (email, kind, refresh_token, scope, connected_by) VALUES ('owner@example.com', 'gmail', 'tok', 'readonly', 'owner') ON CONFLICT (email) DO NOTHING"
        )
        await conn.execute(
            """INSERT INTO mail_messages (id, account, subject, sender, received_at, body, sealed_body)
               VALUES ('msg_prof_1', 'owner@example.com', $1, $2, now(), '', $3)""",
            sealer.seal("下周研究室组会时间确认"),
            sealer.seal("及川教授 <prof@example.com>"),
            sealer.seal("同学你好，下周三下午三点在 63 号馆讨论原型进展。"),
        )
        person = await domains.create(
            conn,
            domains.COLLECTIONS["people"],
            {"name": "山田凉", "relation": "伙伴", "how_met": "下北泽 STARRY 演出", "contact": "ryo@example.com", "note": "经常借饭钱但贝斯编曲极稳"},
            sealer,
            "owner",
            "test",
        )
        await conn.execute(
            "INSERT INTO health_metrics (kind, on_date, value, unit, source, created_by) VALUES ('睡眠', $1, 7.2, '小时', 'manual', 'owner'), ('睡眠', $2, 7.4, '小时', 'manual', 'owner'), ('步数', $1, 6800, '步', 'manual', 'owner')",
            today_d,
            today_d - timedelta(days=1),
        )
        await conn.execute(
            """INSERT INTO events (source, kind, actor, hash, title, payload, occurred_at)
               VALUES ('mac-collector', 'activitywatch', 'collector', 'aw_hash_1', 'Cursor 专注编码', $1, now())""",
            sealer.seal(json.dumps({"apps": {"Cursor": 42, "Arc": 12}})),
        )

        nijika_key = await create_key(conn, "wsl-nijika-test", ["read", "write", "sealed", "nijika"])

    s = settings.model_copy(update={"dev_owner": True})
    app = server.build_app(s)
    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        origin_hdrs = {**OWNER_HEADERS, "Origin": s.origin}

        # 4a. 验证全景观测台双轨财务物理隔离（ref）与 30s 缓存
        r_obs1 = tc.get("/api/observatory/snapshot?force=1", headers=OWNER_HEADERS)
        assert r_obs1.status_code == 200
        obs = r_obs1.json()
        assert obs["cached"] is False
        assert obs["personal_finance"]["month_spent"] == 1280.0
        assert obs["personal_finance"]["budget_total"] == 45000.0
        assert obs["personal_finance"]["budget_remaining"] == 43720.0
        assert obs["personal_finance"]["upcoming_subscriptions_total"] == 580.0
        # 公司经营账独立出块，不与个人生活账混算
        assert obs["company_finance"]["month_spent"] == 32000.0
        assert obs["company_finance"]["month_spent"] != obs["personal_finance"]["month_spent"]

        assert obs["mercari_studio"]["in_transit_total"] == 7720.0
        # 2026-11-12：不再把「实收 − 在日本买卡的支出」叫净利（共同商品的成本和分成都没算进去）；只报实收
        assert obs["mercari_studio"]["received_30d"] == 50000.0
        assert "net_profit_30d" not in obs["mercari_studio"] and "avg_margin_pct" not in obs["mercari_studio"]
        assert obs["mercari_studio"]["shop"]["orders"] == 0
        assert any(f["stage"] == "awaiting_shipment" and f["count"] == 1 for f in obs["mercari_studio"]["funnel"])

        assert len(obs["rhythm_telemetry"]["hourly_spectrum"]) == 24
        assert obs["rhythm_telemetry"]["rings"]["sleep"]["current"] == 7.2
        assert len(obs["fleet_telemetry"]["nodes"]) >= 4
        assert {n["id"] for n in obs["fleet_telemetry"]["nodes"]} >= {"wsl-nijika", "oci", "macbook", "macmini"}

        r_obs2 = tc.get("/api/observatory/snapshot", headers=OWNER_HEADERS)
        assert r_obs2.status_code == 200
        assert r_obs2.json()["cached"] is True

        # 4b. 验证原件地窖按需解密钻取 & 严禁跨账本穿透
        r_mail_sheet = tc.get("/api/cellar/sheet?kind=mail&id=msg_prof_1", headers=OWNER_HEADERS)
        assert r_mail_sheet.status_code == 200
        assert "63 号馆讨论原型进展" in r_mail_sheet.json()["body_text"]

        r_pfin_ok = tc.get(f"/api/cellar/sheet?kind=personal_finance&id={personal_tx['id']}", headers=OWNER_HEADERS)
        assert r_pfin_ok.status_code == 200
        assert r_pfin_ok.json()["title"] == "下北泽咖喱食堂"

        # 拿公司采购流水 ID 查 personal_finance 必须返回 404 物理隔离
        r_cross_blocked = tc.get(f"/api/cellar/sheet?kind=personal_finance&id={company_cost_tx['id']}", headers=OWNER_HEADERS)
        assert r_cross_blocked.status_code == 404

        r_co_ok = tc.get(f"/api/cellar/sheet?kind=company_finance&id={company_cost_tx['id']}", headers=OWNER_HEADERS)
        assert r_co_ok.status_code == 200
        assert r_co_ok.json()["title"] == "秋叶原卡牌仕入"
        r_co_blocked = tc.get(f"/api/cellar/sheet?kind=company_finance&id={personal_tx['id']}", headers=OWNER_HEADERS)
        assert r_co_blocked.status_code == 404

        r_mercari_sheet = tc.get(f"/api/cellar/sheet?kind=mercari&id={escrow_id}", headers=OWNER_HEADERS)
        assert r_mercari_sheet.status_code == 200
        assert "初回限定アクスタ" in r_mercari_sheet.json()["title"]

        r_person_sheet = tc.get(f"/api/cellar/sheet?kind=person&id={person['id']}", headers=OWNER_HEADERS)
        assert r_person_sheet.status_code == 200
        assert "贝斯编曲极稳" in r_person_sheet.json()["body_text"]

        r_search = tc.get("/api/cellar/search?q=下北泽", headers=OWNER_HEADERS)
        assert r_search.status_code == 200
        assert len(r_search.json()["items"]) >= 2

        # 4c. 验证 SSE 实时流探活端点
        r_sse = tc.get("/api/space/stream?once=1", headers=OWNER_HEADERS)
        assert r_sse.status_code == 200
        assert "event: desk_patch" in r_sse.text

        # 4d. 验证 MCP 新工具及 alife_* 兼容别名
        st_desk, out_desk = _mcp_call(
            tc,
            nijika_key,
            "hakoniwa_nijika_desk",
            {
                "op": "curate",
                "mode": "morning",
                "reason_note": "为你摆好组会前的清爽台面",
                "manifest": {
                    "lead_compass": {
                        "title": "确认周三下午组会原型演示要点",
                        "why_now": "及川教授刚发来教室与时间确认信。",
                        "half_step": "已替你拟好两句收到回复草稿。",
                        "next_label": "过目并寄出",
                    },
                    "curated_cards": [
                        {"kind": "mercari", "title": "今晚顺路寄出一件立牌包裹", "summary": "买家已付款，去便利店扫码即可。"}
                    ],
                },
            },
        )
        assert st_desk == "ok" and out_desk["ok"] is True

        st_alias, out_alias = _mcp_call(tc, nijika_key, "hakoniwa_nijika_wish", {"op": "track", "title": "下北泽二手效果器巡店", "kind": "gear"})
        assert st_alias == "ok" and out_alias["wish"]["title"] == "下北泽二手效果器巡店"

        st_stage, out_stage = _mcp_call(tc, nijika_key, "hakoniwa_nijika_stage", {"op": "mount", "cartridge_id": "zine", "reason_note": "午后切画报模式"})
        assert st_stage == "ok" and out_stage["cartridge"] == "zine"

        st_sanc, out_sanc = _mcp_call(tc, nijika_key, "hakoniwa_nijika_sanctuary", {"op": "list"})
        assert st_sanc == "ok" and out_sanc["count"] >= 2
        st_sanc_al, out_sanc_al = _mcp_call(
            tc, nijika_key, "hakoniwa_nijika_sanctuary", {"op": "kv_set", "slug": "movie-scratch", "key": "fav_genre", "value": "动画剧场版"}
        )
        assert st_sanc_al == "ok" and out_sanc_al["ok"] is True

        # 4e. 验证空间共处意识上报 + 对话入口自动拼入且不污染 daytalk 设计约定
        # 「正在听」以播放器心跳为准（2026-11-15）：播放器正报着这首歌，页面上报的歌名本身不算数
        r_play = tc.post(
            "/api/music/sessions/0c0c0c0c-0000-4000-8000-00000000cccc",
            headers=origin_hdrs,
            json={"state": {"revision": 1, "status": "playing", "song": {"id": "trk_1", "title": "光の中へ", "artist": "結束バンド"}}},
        )
        assert r_play.status_code == 200, r_play.text
        r_pres = tc.post(
            "/api/space/presence",
            headers=origin_hdrs,
            json={
                "posture": "observatory",
                "lens": "finance",
                "finance_track": "personal",
                "cartridge": "zine",
                "song": {"id": "trk_1", "title": "光の中へ", "artist": "結束バンド", "lyric_line": "揺れる陽炎の向こうへ"},
                "focus_card": {"kind": "mail", "id": "msg_prof_1", "title": "下周研究室组会时间确认"},
            },
        )
        assert r_pres.status_code == 200
        assert r_pres.json()["song"]["title"] == "光の中へ"

        # 模拟 WSL 虹夏桥心跳在线，发起本人聊天，核验桥接任务自动携带现场快照且 daytalk 原话纯净
        r_hb = tc.post(
            "/api/nijika/bridge/poll",
            headers={"Authorization": f"Bearer {nijika_key}"},
            json={"host": "wsl-test", "session_id": "sess-1", "wait_sec": 0},
        )
        assert r_hb.status_code == 200
        user_raw_msg = "帮我看看这封信要不要今晚就回？"
        r_chat = tc.post(
            "/api/butler/run",
            headers=origin_hdrs,
            json={"job": "ask", "text": user_raw_msg},
        )
        assert r_chat.status_code == 200
        run_id = r_chat.json()["run"]

        # 认领桥接任务并结案，免留后台等待任务
        r_poll = tc.post(
            "/api/nijika/bridge/poll",
            headers={"Authorization": f"Bearer {nijika_key}"},
            json={"host": "wsl-test", "session_id": "sess-1", "wait_sec": 0},
        )
        assert r_poll.status_code == 200
        claimed = r_poll.json()["task"]
        assert claimed is not None
        assert "光の中へ" in claimed["prompt"]
        assert "全景视界" in claimed["prompt"]
        assert claimed["context"]["space_presence"]["focus_card"]["id"] == "msg_prof_1"

        r_comp = tc.post(
            "/api/nijika/bridge/complete",
            headers={"Authorization": f"Bearer {nijika_key}"},
            json={"task_id": claimed["task_id"], "run_id": run_id, "status": "done", "reply": "今晚顺手回一句收到最稳妥。"},
        )
        assert r_comp.status_code == 200

    # 核验 daytalk 原话完全干净，丝毫未混入现场快照前缀
    async with pool.acquire() as conn:
        d_date = daytalk.diary_date(datetime.now(JST))
        said_lines = await daytalk.lines(conn, sealer, d_date, JST)
        matched = [ln for ln in said_lines if ln["run_id"] == run_id]
        assert len(matched) == 1
        assert matched[0]["text"] == user_raw_msg


@pytest.mark.asyncio(loop_scope="session")
async def test_awaiting_handoffs_stay_accessible_when_nijika_curated_desk_excludes_workshop(pool, clean, settings):
    from hakoniwa import t3_dispatch

    sealer = Sealer(settings.seal_key.get_secret_value())
    today_d = date.today()
    async with pool.acquire() as conn:
        deliv = await t3_dispatch.handle_dev_report_payload(
            conn,
            {
                "kind": "dev_deliverable",
                "event_id": "evt-handoff-badge-01",
                "project": "箱庭",
                "title": "预览窗口补充项目与协作信息",
                "summary": "补充了预览顶栏信息",
                "branch": "wt/dev-badge-01",
                "head_sha": "c" * 40,
                "base_sha": "d" * 40,
                "coder_hand": "grok-cli",
                "touches_ui": True,
                "test_passed": 12,
                "test_failed": 0,
                "test_skipped": 0,
                "files_changed": ["hakoniwa/static/space/workshop-drawer.js"],
                "screenshots": [
                    {"label": "改前 · 主界面", "url": "data:image/png;base64,iVBORw0KGgo="},
                    {"label": "改后 · 主界面", "url": "data:image/png;base64,iVBORw0KGgo="},
                ],
            },
            sealer=sealer,
            loop_client=None,
        )
        await living_desk.update_desk_manifest(
            conn,
            sealer,
            manifest={
                "lead_compass": {
                    "id": "ship-stand",
                    "title": "把亚克力立牌寄掉",
                    "why_now": "买家今天下午拍下的",
                    "half_step": "快递二维码已整理好",
                    "next_label": "看寄件码",
                },
                "curated_cards": [],
            },
            reason_note="今晚把立牌寄掉就早点休息",
            actor="nijika",
            today_d=today_d,
        )
        snap = await living_desk.get_desk_snapshot(conn, sealer, today_d=today_d)
        assert snap["manifest"]["workshop_strip"]["items"] == []
        awaiting = snap["awaiting_handoffs"]
        assert len(awaiting) == 1
        assert awaiting[0]["deliverable_id"] == deliv["id"]
        assert len(awaiting[0]["screenshots"]) == 2
        assert awaiting[0]["screenshots"][0]["label"] == "改前 · 主界面"
        patch = living_desk.desk_patch_payload(snap)
        assert len(patch["awaiting_handoffs"]) == 1

        assert living_desk.resolve_desk_mode("flow", datetime(2026, 11, 13, 14, 15, tzinfo=timezone.utc)) == "deep_work"
        assert living_desk.resolve_desk_mode("auto", datetime(2026, 11, 13, 21, 0, tzinfo=timezone.utc)) == "evening"
        assert living_desk.resolve_desk_mode("night_care", None) == "evening"
        assert living_desk.resolve_desk_mode("sanctuary", None) == "observatory"


@pytest.mark.asyncio(loop_scope="session")
async def test_awaiting_handoffs_count_every_waiting_deliverable_not_just_the_latest_six(pool, clean, settings):
    from hakoniwa import t3_dispatch

    sealer = Sealer(settings.seal_key.get_secret_value())
    today_d = datetime.now(JST).date()
    now = datetime.now(timezone.utc)
    async with pool.acquire() as conn:
        ids: list[int] = []
        for n in range(10):
            d = await t3_dispatch.handle_dev_report_payload(
                conn,
                {"kind": "dev_deliverable", "event_id": f"evt-await-full-{n}", "project": "箱庭", "title": f"第 {n} 份改动", "summary": "改好了",
                 "branch": f"wt/await-full-{n}", "head_sha": f"{n:x}" * 40, "base_sha": "d" * 40, "coder_hand": "grok-cli",
                 "touches_ui": True, "test_passed": 5, "test_failed": 0, "test_skipped": 0,
                 "files_changed": ["hakoniwa/static/space/desk-view.js"],
                 "screenshots": [{"label": "改后", "url": "data:image/png;base64,iVBORw0KGgo="}]},
                sealer=sealer, loop_client=None)
            ids.append(d["id"])
        waiting, busy = ids[:4], ids[4:]
        for k, did in enumerate(waiting):
            await conn.execute("UPDATE dev_deliverables SET state='ready', updated_at=$2 WHERE id=$1", did, now - timedelta(hours=10 + k))
        for k, did in enumerate(busy):
            await conn.execute("UPDATE dev_deliverables SET state='revising', updated_at=$2 WHERE id=$1", did, now - timedelta(minutes=k))

        snap = await living_desk.get_desk_snapshot(conn, sealer, today_d=today_d)
        strip = snap["manifest"]["workshop_strip"]["items"]
        assert [w["deliverable_id"] for w in strip] == busy
        awaiting = snap["awaiting_handoffs"]
        assert [w["deliverable_id"] for w in awaiting] == waiting
        assert all(w["awaiting"] for w in awaiting)
        assert all(w["screenshots"] == [] for w in awaiting)

        assert await t3_dispatch.count_awaiting(conn) == len(awaiting) == 4
        assert await t3_dispatch.awaiting_by_project(conn) == {"箱庭": 4}
        board = {r["name"]: r for r in await observatory._build_projects_momentum(conn, sealer, today_d)}
        assert board["箱庭"]["awaiting_count"] == 4 and board["箱庭"]["status_label"] == "4 份等你点头"
        await conn.execute("UPDATE dev_deliverables SET state='deployed' WHERE id = ANY($1::bigint[])", busy)
        for n in range(10, 21):
            d = await t3_dispatch.handle_dev_report_payload(
                conn,
                {"kind": "dev_deliverable", "event_id": f"evt-await-full-{n}", "project": "箱庭", "title": f"第 {n} 份改动", "summary": "改好了",
                 "branch": f"wt/await-full-{n}", "head_sha": f"{n:040x}", "base_sha": "d" * 40, "coder_hand": "grok-cli",
                 "touches_ui": True, "test_passed": 5, "test_failed": 0, "test_skipped": 0,
                 "files_changed": ["hakoniwa/static/space/desk-view.js"]},
                sealer=sealer, loop_client=None)
            await conn.execute("UPDATE dev_deliverables SET state='deployed', updated_at=$2 WHERE id=$1", d["id"], now + timedelta(minutes=n))
        doc = await cellar.get_cellar_sheet(conn, sealer, kind="project", ident="箱庭")
        assert len(doc["deliverables"]) == 10 and not any(d["awaiting"] for d in doc["deliverables"])
        assert "4 份改动等你点头" in doc["subtitle"]


def test_desk_card_and_drawer_say_the_same_thing_about_one_deliverable():
    from hakoniwa import t3_dispatch

    for state in ("ready", "deployed", "failed", "revising"):
        rd = {"id": 31, "project": "箱庭", "title": "对话页不再把草稿弄丢", "summary": "切走再回来，输入框里的字还在",
              "state": state, "branch": "nijika/t3-31", "files_changed": ["hakoniwa/static/space/talk-view.js"], "touches_ui": True,
              "test_passed": 20, "test_skipped": 0, "test_failed": 0, "coder_hand": "agy",
              "reviewer_hand": "agy", "review_verdict": "pass", "deployed_sha": "a" * 40, "raw_evidence": "[]"}
        drawer = t3_dispatch.format_deliverable(rd)
        card = living_desk.format_deliverable_for_space(rd)
        assert card["state_words"] == drawer["status_label"]
        assert card["state_short"] == drawer["status_short"]
        for k in ("awaiting", "can_merge", "can_revise", "can_revert", "can_discard"):
            assert card[k] == drawer[k]


@pytest.mark.asyncio(loop_scope="session")
async def test_desk_mark_belongs_to_the_displayed_edition(pool, clean, settings):
    """同一个默认主卡 ID 会跨版复用，回退后版本号本身也会复用。"""
    app = server.build_app(settings.model_copy(update={"dev_owner": True, "background_loops": False}))
    path = "/api/space/desk"
    with TestClient(app, client=("127.0.0.1", 5000), headers={"Origin": settings.origin}) as client:
        def publish(title):
            result = client.post(path, json={"manifest": {"lead_compass": {"title": title},
                                                          "curated_cards": [{"title": "副卡", "id": "spare"}]}})
            assert result.status_code == 200, result.text
            return result.json()

        prior = publish("上一个版本")
        first = publish("寄件甲")
        mark = {"card_id": "lead-compass", "verdict": "done", "expected_version": first["version"],
                "expected_updated_at": first["updated_at"]}
        # 同一版处理另一张卡，不会让之前的操作失效。
        assert client.post(path + "/mark", json={**mark, "card_id": "spare"}).status_code == 200
        publish("联络乙")
        assert client.post(path + "/mark", json=mark).status_code == 409
        assert client.get(path).json()["manifest"]["lead_compass"]["title"] == "联络乙"

        assert client.post(path + "/rollback", json={"target_version": prior["version"]}).status_code == 200
        newer = publish("交稿丙")
        assert first["version"] == newer["version"] and first["updated_at"] != newer["updated_at"]
        for change in (mark, {**mark, "verdict": "hide"}, {**mark, "expected_updated_at": None},
                       {k: v for k, v in mark.items() if k != "expected_updated_at"}):
            assert client.post(path + "/mark", json=change).status_code == 409
        assert client.get(path).json()["manifest"]["lead_compass"]["title"] == "交稿丙"
        async with pool.acquire() as conn:
            assert not await conn.fetchval("SELECT count(*) FROM desk_card_marks WHERE card_id='lead-compass'")

        current = {**mark, "expected_updated_at": newer["updated_at"]}
        for _ in range(2):
            assert client.post(path + "/mark", json=current).json()["manifest"]["lead_compass"] is None
        # 无前提的旧客户端仍能完成自己的卡。
        legacy = client.post(path + "/mark", json={"card_id": "spare", "verdict": "done"})
        assert legacy.json()["cleared"]
