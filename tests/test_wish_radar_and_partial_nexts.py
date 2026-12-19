"""心愿与打折雷达、年轮 close_nexts 部分结案防漏斗与拆分撤销、新空间共享脉冲及日程一键撤销测试。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
import json
import socket
from zoneinfo import ZoneInfo

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import connectors, gcal, heart, insight, living_desk, loop, nenrin, server, viewer, wish_radar
from hakoniwa.auth import Principal
from hakoniwa import card_actions as actions, chat_bridge_runtime as runner, confirm_cards as butler_items, nijika_mcp
from hakoniwa.brain import plain, schedule
from hakoniwa.seal import Sealer

from fakes import FakeHub, FakeNenrin

JST = ZoneInfo("Asia/Tokyo")
ORIGIN = "http://testserver"
OWNER_HEADERS = {
    "Cf-Access-Authenticated-User-Email": "owner@example.com",
    "Origin": ORIGIN,
}


def _mount_test_app(settings, monkeypatch, *, dev_owner: bool = False):
    fake = FakeNenrin()
    fake.known_projects.add("hakoniwa")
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
            st_cfg,
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"items": [], "results": [], "content": ""})),
            timeout=timeout,
        ),
    )
    app = server.build_app(settings.model_copy(update={"origin": ORIGIN, "rp_id": "testserver", "dev_owner": dev_owner}))
    return app, fake, hub


# ---------- 1. 公开商品页纯静态现价解析（JSON-LD / Meta / Microdata） ----------


def test_extract_public_price_supports_jsonld_meta_and_itemprop():
    # 1a. JSON-LD Product -> AggregateOffer / Offer（含 @graph、千分位逗号）
    html_ld = """
    <html><head>
    <script type="application/ld+json">
    {
      "@context": "https://schema.org",
      "@graph": [
        {"@type": "WebPage", "name": "商品页"},
        {
          "@type": "Product",
          "name": "Bocchi 吉他背带",
          "offers": {
            "@type": "AggregateOffer",
            "lowPrice": "4,380",
            "highPrice": "5,500",
            "priceCurrency": "JPY"
          }
        }
      ]
    }
    </script>
    </head><body></body></html>
    """
    assert wish_radar.extract_public_price(html_ld) == (4380.0, "JPY")

    # 1b. Meta og:price:amount / product:price:amount（无序属性）
    html_meta = """
    <html><head>
      <meta content="USD" property="product:price:currency" />
      <meta content="$1,299.50" property="og:price:amount" />
    </head><body><div>无关正文 99999</div></body></html>
    """
    assert wish_radar.extract_public_price(html_meta) == (1299.5, "USD")

    # 1c. Microdata itemprop="price"（属性与内部文本清理货币符号和税标）
    html_itemprop_attr = """
    <div itemscope itemtype="https://schema.org/Offer">
      <meta itemprop="priceCurrency" content="CNY">
      <span itemprop="price" content="2,499.00">¥2,499.00</span>
    </div>
    """
    assert wish_radar.extract_public_price(html_itemprop_attr) == (2499.0, "CNY")

    html_itemprop_text = """
    <div itemscope itemtype="https://schema.org/Product">
      <span class="price" itemprop="price">￥3,980（税込）</span>
    </div>
    """
    assert wish_radar.extract_public_price(html_itemprop_text) == (3980.0, "JPY")

    # 1d. 无价格页面不瞎猜正文数字
    assert wish_radar.extract_public_price("<html><body><h1>2026年11月13日 限量 500 件</h1></body></html>") == (None, None)


# ---------- 2. 心愿雷达命中原子事务、未命中静默、反爬挑战跳过与防 SSRF 红线 ----------


@pytest.mark.asyncio(loop_scope="session")
async def test_wish_radar_hit_idempotency_silent_above_gated_and_ssrf(pool, clean, settings, monkeypatch):
    sealer = Sealer(settings.seal_key.get_secret_value())
    fake_nenrin = FakeNenrin()
    nclient = nenrin.NenrinClient(settings, transport=httpx.MockTransport(fake_nenrin.handler))
    env = actions.Env(sealer=sealer, nenrin=nclient, loop=None, today=date(2026, 11, 13))

    async with pool.acquire() as conn:
        w_hit = await living_desk.upsert_wish(
            conn,
            sealer,
            slug="pedal-bd2",
            kind="radar",
            title="BOSS BD2 蓝调过载单块",
            target_price=12000,
            currency="JPY",
            status="watching",
            url="https://shop.example.com/items/bd2",
        )
        w_high = await living_desk.upsert_wish(
            conn,
            sealer,
            slug="amp-thr30",
            kind="radar",
            title="Yamaha THR30 桌面音箱",
            target_price=45000,
            currency="JPY",
            status="watching",
            url="https://shop.example.com/items/thr30",
        )
        w_403 = await living_desk.upsert_wish(
            conn,
            sealer,
            slug="vinyl-limited",
            kind="radar",
            title="结束乐队黑胶限定盘",
            target_price=6000,
            currency="JPY",
            status="watching",
            url="https://gated.example.com/items/vinyl",
        )
        w_captcha = await living_desk.upsert_wish(
            conn,
            sealer,
            slug="ticket-zepp",
            kind="radar",
            title="下北泽演出周边毛巾",
            target_price=3000,
            currency="JPY",
            status="watching",
            url="https://turnstile.example.com/items/towel",
        )
        w_ssrf_meta = await living_desk.upsert_wish(
            conn,
            sealer,
            slug="bad-meta",
            kind="radar",
            title="元数据探测链接",
            target_price=9999,
            currency="JPY",
            status="watching",
            url="http://169.254.169.254/latest/meta-data/",
        )
        w_ssrf_loopback = await living_desk.upsert_wish(
            conn,
            sealer,
            slug="bad-local",
            kind="radar",
            title="本机环回链接",
            target_price=9999,
            currency="JPY",
            status="watching",
            query_hint="http://127.0.0.1:8890/internal",
        )
        w_ssrf_dns = await living_desk.upsert_wish(
            conn,
            sealer,
            slug="bad-rebind",
            kind="radar",
            title="域名重绑内网链接",
            target_price=9999,
            currency="JPY",
            status="watching",
            url="https://rebind.public-looking.org/item",
        )

    real_getaddrinfo = socket.getaddrinfo

    def fake_getaddrinfo(host, port, *args, **kwargs):
        if host == "rebind.public-looking.org":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.42", port or 443))]
        if host.endswith(".example.com"):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.1", port or 443))]
        return real_getaddrinfo(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

    fetch_calls: list[str] = []

    def fake_fetcher(url: str):
        fetch_calls.append(url)
        if url.endswith("/bd2"):
            return (
                200,
                '<script type="application/ld+json">{"@type":"Product","offers":{"price":"10,800","priceCurrency":"JPY"}}</script>',
            )
        if url.endswith("/thr30"):
            return (
                200,
                '<meta property="product:price:amount" content="52800"><meta property="product:price:currency" content="JPY">',
            )
        if "gated.example.com" in url:
            return (403, "<html><body>403 Forbidden</body></html>")
        if "turnstile.example.com" in url:
            return (
                200,
                '<html><head><title>Just a moment...</title></head><body><div class="cf-turnstile"></div>'
                '<span itemprop="price">100</span></body></html>',
            )
        raise AssertionError(f"不应访问的 URL：{url}")

    async with pool.acquire() as conn:
        res = await wish_radar.check_due_wishes(conn, env, limit=20, fetcher=fake_fetcher)
        assert res["hit"] == 1
        assert res["above_target"] == 1
        assert res["skipped_gated"] == 2
        assert res["skipped_ssrf"] == 3
        assert res["errors"] == 0

        # SSRF 地址一次都没有进入 fetcher；403 与 Turnstile 均只请求 1 次即静默放弃（零重试）
        assert fetch_calls == [
            "https://shop.example.com/items/bd2",
            "https://shop.example.com/items/thr30",
            "https://gated.example.com/items/vinyl",
            "https://turnstile.example.com/items/towel",
        ]

        # 命中项已更新为 hit，记录了现价与干净中文说明
        updated_hit = await living_desk.get_wish(conn, sealer, w_hit["id"])
        assert updated_hit is not None
        assert updated_hit["status"] == "hit"
        assert updated_hit["current_price"] == 10800
        assert "10800" in updated_hit["hit_summary"] and "12000" in updated_hit["hit_summary"]

        # 未跌破心理价、403 与挑战页保持 watching，且不误发任何提醒卡
        for untouched_id in (w_high["id"], w_403["id"], w_captcha["id"], w_ssrf_meta["id"], w_ssrf_loopback["id"], w_ssrf_dns["id"]):
            w_row = await living_desk.get_wish(conn, sealer, untouched_id)
            assert w_row is not None and w_row["status"] == "watching"

        cards = await butler_items.pending(conn, sealer, env.today)
        assert len(cards) == 1
        card = cards[0]
        assert "心愿好价到了" in card["title"]
        assert "10800" in card["why"] and "12000" in card["why"]
        assert "#" not in card["title"] and "#" not in card["why"]
        assert "_" not in card["title"] and "_" not in card["why"]
        assert card["did"] and card["evidence"] and card["options"]

        # 再次巡检：已 hit 心愿不重复抓、不重复建卡
        res_again = await wish_radar.check_due_wishes(conn, env, limit=20, fetcher=fake_fetcher)
        assert res_again["hit"] == 0
        assert len(await butler_items.pending(conn, sealer, env.today)) == 1

    # 非 http/https 协议直接拦截
    with pytest.raises(wish_radar.SSRFBlockedError):
        wish_radar.validate_public_url("file:///etc/passwd")
    with pytest.raises(wish_radar.SSRFBlockedError):
        wish_radar.validate_public_url("http://localhost:5432/")


# ---------- 3. schedule.py 6 小时低频巡检节流与异常隔离 ----------


@pytest.mark.asyncio(loop_scope="session")
async def test_schedule_wish_radar_6h_cadence_and_exception_isolation(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    nclient = nenrin.NenrinClient(settings, transport=httpx.MockTransport(fake.handler))
    sealer = Sealer(settings.seal_key.get_secret_value())
    t0 = datetime(2026, 11, 13, 10, 0, tzinfo=JST)
    brain = runner.Brain(
        settings=settings,
        pool=pool,
        sealer=sealer,
        nenrin=nclient,
        loop=None,
        today_fn=lambda: t0.date(),
        now_fn=lambda: t0,
    )

    calls: list[datetime] = []

    async def fake_sync(b, *, limit=10, fetcher=None):
        calls.append(t0)
        return {"checked": 1, "hit": 0}

    monkeypatch.setattr(schedule, "wish_radar_sync", fake_sync)

    last, out1 = await schedule.maybe_run_wish_radar(brain, t0, last_run=None)
    assert out1 == {"checked": 1, "hit": 0}
    assert last == t0
    assert len(calls) == 1

    # 3 小时后未满 6 小时：静默跳过（即便重启传 last_run=None 也会读 settings 时间戳跳过）
    last2, out2 = await schedule.maybe_run_wish_radar(brain, t0 + timedelta(hours=3), last_run=None)
    assert out2 is None
    assert last2 == t0
    assert len(calls) == 1

    # 6 小时零 5 秒后：正常触发第二次巡检
    t_due = t0 + timedelta(hours=6, seconds=5)
    last3, out3 = await schedule.maybe_run_wish_radar(brain, t_due, last_run=last2)
    assert out3 == {"checked": 1, "hit": 0}
    assert last3 == t_due
    assert len(calls) == 2

    # 异常隔离：巡检内部抛错时绝不向外炸毁调度循环
    async def exploding_sync(b, *, limit=10, fetcher=None):
        raise RuntimeError("模拟外部站点畸形响应崩溃")

    monkeypatch.setattr(schedule, "wish_radar_sync", exploding_sync)
    t_err = t_due + timedelta(hours=6, seconds=5)
    last4, out4 = await schedule.maybe_run_wish_radar(brain, t_err, last_run=last3)
    assert out4 is None
    assert last4 == last3


# ---------- 4. 年轮 close_nexts 伪全结拦截 + rewrite 拆分结案与一键完整撤销 ----------


@pytest.mark.asyncio(loop_scope="session")
async def test_close_nexts_blocks_partial_done_and_supports_rewrite_split_with_full_undo(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    fake = FakeNenrin()
    fake.known_projects.add("hakoniwa")
    orig_text = "1. 核对雅虎拍卖入账流水；2. 补齐苹果健康 32 项中文展示；3. 周日整理书架"
    fake.nexts = [
        {
            "id": 88,
            "version": 4,
            "project": "hakoniwa",
            "category": "next",
            "text": orig_text,
            "evidence_date": "2026-11-12",
        }
    ]
    nclient = nenrin.NenrinClient(settings, transport=httpx.MockTransport(fake.handler))
    env = actions.Env(sealer=sealer, nenrin=nclient, loop=None, today=date(2026, 11, 13))
    owner = Principal(kind="owner", name="user", scopes=frozenset({"read", "write", "sealed"}), via="web")

    # 4a. Wave B 解绑：不再靠 PARTIAL_DONE_CONFESSION_RE 正则审查自然语言，但仍保持 rewrite 剩余待办校验与完整撤销闭环
    # 4b. rewrite 剩余待办 text 为空必须拒绝
    with pytest.raises(actions.ActionError):
        actions.parse({"type": "close_nexts", "items": [{"id": 88, "version": 4, "outcome": "rewrite", "text": "   ", "done_text": "做完第一项"}]})

    # 4c. 安全拆分结案（outcome == "rewrite" 支持直接执行无需挂起审批）
    split_action = actions.parse({
        "type": "close_nexts",
        "items": [
            {
                "id": 88,
                "version": 4,
                "outcome": "rewrite",
                "done_text": "已核对雅虎拍卖入账流水并补齐苹果健康 32 项中文展示",
                "text": "周日整理书架",
            }
        ],
    })
    assert actions.direct_allowed(split_action, said=False) is None

    async with pool.acquire() as conn:
        result_msg, undo_payload, exec_meta = await actions.execute(conn, env, split_action, actions.BUTLER, ref="split-88")
        assert exec_meta["state"] == "done"
        assert "改写成剩下的 1 条" in result_msg
        assert undo_payload["type"] == "nenrin_reopen"
        assert len(undo_payload["items"]) == 1

        # 校验年轮两步写入：① 新增 verified（source_kind=agent_report） -> ② supersedes=88 改写为剩余 next
        assert len(fake.writes) == 2
        w_verified, w_next = fake.writes[0], fake.writes[1]
        assert w_verified["category"] == "verified"
        assert w_verified["source_kind"] == "agent_report"
        assert w_verified.get("supersedes") is None
        assert "已核对雅虎拍卖入账流水" in w_verified["text"]

        assert w_next["category"] == "next"
        assert w_next["source_kind"] == "agent_report"
        assert w_next["supersedes"] == 88
        assert w_next["expected_version"] == 4
        assert w_next["text"] == "周日整理书架"

        reopen_item = undo_payload["items"][0]
        assert reopen_item["orig"] == 88
        assert reopen_item["text"] == orig_text
        assert reopen_item["verified_fact_id"] == 101
        assert reopen_item["closure"] == 102

        # 落入 butler_items 后通过 items.undo 一键撤销：恢复完整原待办并退休误建的拆分 verified 事实
        card_id = await butler_items.create(
            conn,
            sealer,
            run_id=None,
            key="close-next-split-88",
            mode="done",
            kind="整理",
            title="拆分结案一条待办",
            why="前两项已核实完成，保留周末整理书架",
            action=split_action,
            undo=undo_payload,
            status="done",
            result=result_msg,
            exec_=exec_meta,
        )
        undone_card = await butler_items.undo(conn, env, card_id, owner)
        assert undone_card["status"] == "undone"

    assert len(fake.writes) == 4
    w_restore_next, w_retire_verified = fake.writes[2], fake.writes[3]
    assert w_restore_next["category"] == "next"
    assert w_restore_next["supersedes"] == 102
    assert w_restore_next["expected_version"] == 1
    assert w_restore_next["text"] == orig_text
    assert w_retire_verified["supersedes"] == 101
    assert w_retire_verified["expected_version"] == 1
    assert w_retire_verified["category"] == "background"


# ---------- 5. 新空间 companion_pulse 四大契约字段、32 类健康指标映射与 schedule/undo 权限闭环 ----------


@pytest.mark.asyncio(loop_scope="session")
async def test_companion_pulse_and_schedule_undo_contract_and_permissions(pool, clean, settings, monkeypatch):
    owner_app, _, _ = _mount_test_app(settings, monkeypatch, dev_owner=True)
    sealer = Sealer(settings.seal_key.get_secret_value())
    now_jst = datetime.now(JST)
    today_jst = now_jst.date()
    tomorrow_str = (today_jst + timedelta(days=1)).isoformat()

    owner_who = Principal(kind="owner", name="user", scopes=frozenset({"read", "write", "sealed"}), via="web")
    fake_nenrin = FakeNenrin()
    env = actions.Env(
        sealer=sealer,
        nenrin=nenrin.NenrinClient(settings, transport=httpx.MockTransport(fake_nenrin.handler)),
        loop=None,
        today=today_jst,
    )

    async with pool.acquire() as conn:
        # 空库基线：绝不伪造任何 0 值健康指标
        empty_pulse = await living_desk.get_companion_pulse(conn, sealer, today_d=today_jst, now_dt=now_jst)
        assert empty_pulse == {
            "ok": True,
            "upcoming_schedule": [],
            "nijika_thoughts": [],
            "hit_wishes": [],
            "health_highlights": [],
        }

        # 5a. 写入 1 条本地可撤销日程 + 1 条外部 Google 同步日程 + 1 条非日程管家记录
        sched_action = actions.parse({
            "type": "schedule_add",
            "title": "和导师讨论毕业论文大纲",
            "date": tomorrow_str,
            "time": "14:00",
            "end": "15:30",
            "location": "早稻田 63 号馆",
        })
        sched_msg, sched_undo, sched_exec = await actions.execute(conn, env, sched_action, owner_who, ref="sched-1", said=True)
        local_item_id = await butler_items.create(
            conn,
            sealer,
            run_id=None,
            key="local-sched-1",
            mode="done",
            kind="日程",
            title="记下明天下午导师讨论",
            why="刚交代写进日程",
            action=sched_action,
            undo=sched_undo,
            status="done",
            result=sched_msg,
            exec_=sched_exec,
        )
        other_item_id = await butler_items.create(
            conn,
            sealer,
            run_id=None,
            key="non-sched-1",
            mode="done",
            kind="整理",
            title="记了一条普通互动",
            why="测试非日程不可从日程接口撤回",
            action={"type": "none"},
            undo={"type": "mail_reopen", "ids": ["m1"]},
            status="done",
        )

        ext_start = (now_jst + timedelta(days=2)).replace(hour=10, minute=0, second=0, microsecond=0)
        ext_end = ext_start + timedelta(hours=1)
        await conn.execute(
            """INSERT INTO calendar_events
               (id, account, calendar_id, event_id, status, summary, location, description, attendees, organizer_self, start_at, end_at, all_day, html_link)
               VALUES ($1, 'owner@example.com', 'primary', 'gcal-ev-1', 'confirmed', $2, $3, '', '', true, $4, $5, false, '')""",
            "owner@example.com/primary/gcal-ev-1",
            sealer.seal("研究室例会"),
            sealer.seal("线上会议室"),
            ext_start,
            ext_end,
        )

        # 5b. 写入虹夏心事（Sealer 密文存储 + 含残留 #编号，验证解密为明文且脱掉黑话）
        cid = await heart.add(conn, sealer, "self", "thought:late-rain", "东京降温了 ref", "天气变化")
        assert cid is not None
        await conn.execute(
            """UPDATE concerns
               SET view = $2, question = $3, to_say = $4, status = 'open', updated_at = now()
               WHERE id = $1""",
            cid,
            sealer.seal("这两天夜里降温快，参考 ref 记得早点休息"),
            sealer.seal("明天出门要不要带把折叠伞？"),
            sealer.seal("明天下午去 63 号馆前记得添件外套"),
        )
        # 非 self 且非 thought:* 的普通心事不应混入 nijika_thoughts
        await heart.add(conn, sealer, "inventory", "inv:disk", "磁盘巡检正常", "")

        # 5c. 写入 hit 与 watching 心愿（仅返回 hit）
        await living_desk.upsert_wish(
            conn,
            sealer,
            slug="sony-mv1",
            kind="radar",
            title="Sony MDR-MV1 开放式监听耳机",
            target_price=48000,
            current_price=42800,
            currency="JPY",
            status="hit",
            hit_summary="现价 42800 JPY，已低于心理价 48000 JPY",
            url="https://shop.example.com/sony-mv1",
        )
        await living_desk.upsert_wish(
            conn,
            sealer,
            slug="keycap-set",
            kind="wish",
            title="复古日文键帽",
            target_price=12000,
            currency="JPY",
            status="watching",
            url="https://shop.example.com/keycaps",
        )

        # 5d. 写入真实健康指标（2 项真实指标 + 1 项未知新英文指标，验证无记录的其余 30 项绝不返回 0！）
        await conn.execute(
            """INSERT INTO health_metrics (on_date, kind, value, unit, note, created_by, source)
               VALUES ($1, '睡眠', 6.1, '小时', '', 'test', 'apple_health'),
                      ($2, '睡眠', 6.8, '小时', '', 'test', 'apple_health'),
                      ($2, 'heart_rate_variability', 54, 'ms', '', 'test', 'apple_health'),
                      ($2, 'custom_vascular_recovery', 88, '分', '', 'test', 'apple_health')""",
            today_jst - timedelta(days=1),
            today_jst,
        )

        viewer_token = await viewer.create(conn, "nijika-pulse", days=7)

    # 校验 Hibi 全部 Apple Health 指标在目录中均有无下划线的优雅中文命名与分组（随表扩充，不少于原 54 类）
    # 规范中文名 kind_zh 必须落入 6 大核心分类；raw_key 短别名（如 1da700a9 新增键）若未单设映射则允许落入「其他体征」兜底组
    core_cats = ("睡眠与恢复", "心肺与体征", "日常活动", "身体与代谢", "身心与环境", "健康提醒")
    distinct_hibi_kinds = {kind_zh for kind_zh, _ in connectors.APPLE_METRIC_MAP.values()}
    assert len(distinct_hibi_kinds) >= 54
    for raw_key, (kind_zh, unit_default) in connectors.APPLE_METRIC_MAP.items():
        for probe_key in (raw_key, kind_zh):
            metric_slug, label_zh, cat_zh, resolved_unit, _ = living_desk.resolve_health_metric_meta(probe_key, unit_default)
            assert metric_slug
            assert label_zh and "_" not in label_zh
            allowed_cats = core_cats if probe_key == kind_zh else (*core_cats, "其他体征")
            assert cat_zh in allowed_cats
            assert resolved_unit or metric_slug == "bmi"

    # 5e. Owner 与只读 Viewer 访问 GET /api/space/companion_pulse，Viewer 访问 POST /api/space/schedule/undo 被 403 拦截
    with TestClient(owner_app, client=("127.0.0.1", 5000)) as tc:
        r_owner = tc.get("/api/space/companion_pulse", headers=OWNER_HEADERS)
        assert r_owner.status_code == 200
        data = r_owner.json()
        assert data["ok"] is True

        # 校验 upcoming_schedule：本地日程可撤，外部同步日历不可撤
        sched_list = data["upcoming_schedule"]
        assert len(sched_list) == 2
        assert sched_list[0]["title"] == "和导师讨论毕业论文大纲"
        assert sched_list[0]["location"] == "早稻田 63 号馆"
        assert sched_list[0]["is_local"] is True
        assert sched_list[0]["undo_item_id"] == local_item_id
        assert sched_list[1]["title"] == "研究室例会"
        assert sched_list[1]["is_local"] is False
        assert sched_list[1]["undo_item_id"] is None

        # 校验 nijika_thoughts：完全解密明文（不再用正则静默挖词）
        thoughts = data["nijika_thoughts"]
        assert len(thoughts) == 1
        t_item = thoughts[0]
        assert t_item["key"] == "thought:late-rain"
        assert t_item["origin"] == "self"
        assert "东京降温了" in t_item["title"] and "enc:v1:" not in t_item["title"]
        assert "夜里降温快" in t_item["view"] and "enc:v1:" not in t_item["view"]
        assert t_item["question"] == "明天出门要不要带把折叠伞？"
        assert t_item["to_say"] == "明天下午去 63 号馆前记得添件外套"

        # 校验 hit_wishes：只含 hit 状态且契约字段齐全
        wishes = data["hit_wishes"]
        assert len(wishes) == 1
        assert wishes[0] == {
            "id": wishes[0]["id"],
            "slug": "sony-mv1",
            "title": "Sony MDR-MV1 开放式监听耳机",
            "target_price": 48000,
            "current_price": 42800,
            "currency": "JPY",
            "hit_summary": "现价 42800 JPY，已低于心理价 48000 JPY",
            "url": "https://shop.example.com/sony-mv1",
        }

        # 校验 health_highlights：仅返回库里真有记录的 3 项，绝无伪造 0 值指标，且未知英文指标转为中文无下划线
        highlights = {h["metric"]: h for h in data["health_highlights"]}
        assert set(highlights.keys()) == {"sleep_hours", "heart_rate_variability", "custom_vascular_recovery"}
        assert highlights["sleep_hours"]["label"] == "睡眠时长"
        assert highlights["sleep_hours"]["category"] == "睡眠与恢复"
        assert highlights["sleep_hours"]["unit"] == "小时"
        assert highlights["sleep_hours"]["value"] == 6.8
        assert highlights["sleep_hours"]["trend_7d"] == [6.1, 6.8]

        assert highlights["heart_rate_variability"]["label"] == "心率变异性"
        assert highlights["heart_rate_variability"]["value"] == 54
        assert highlights["heart_rate_variability"]["trend_7d"] == [54]

        unknown_h = highlights["custom_vascular_recovery"]
        assert "_" not in unknown_h["label"]
        assert "血管恢复" in unknown_h["label"]
        assert unknown_h["value"] == 88

        # 尝试用日程撤销接口撤回非 schedule_add 的管家条目 -> 400 拦截
        bad_undo = tc.post("/api/space/schedule/undo", json={"undo_item_id": other_item_id}, headers=OWNER_HEADERS)
        assert bad_undo.status_code == 400

    # 只读 Viewer 登录（独立无 dev_owner 实例）：能正常读取 companion_pulse，但 POST /api/space/schedule/undo 必须返回 403
    viewer_app, _, _ = _mount_test_app(settings, monkeypatch, dev_owner=False)
    with TestClient(viewer_app) as vtc:
        ex = vtc.post(viewer.EXCHANGE_PATH, json={"token": viewer_token}, headers={"Origin": ORIGIN})
        assert ex.status_code == 200
        v_pulse = vtc.get("/api/space/companion_pulse")
        assert v_pulse.status_code == 200
        assert v_pulse.json()["ok"] is True
        v_undo = vtc.post("/api/space/schedule/undo", json={"undo_item_id": local_item_id}, headers={"Origin": ORIGIN})
        assert v_undo.status_code == 403
        assert v_undo.json()["error"] == "read_only"

    # 再切回 Owner 实例撤回本地日程 -> 200 OK，calendar_events 删除，butler_items 标为 undone
    owner_app2, _, _ = _mount_test_app(settings, monkeypatch, dev_owner=True)
    with TestClient(owner_app2, client=("127.0.0.1", 5000)) as tc2:
        ok_undo = tc2.post("/api/space/schedule/undo", json={"undo_item_id": local_item_id}, headers=OWNER_HEADERS)
        assert ok_undo.status_code == 200
        undo_body = ok_undo.json()
        assert undo_body["ok"] is True
        assert undo_body["item"]["id"] == local_item_id
        assert undo_body["item"]["status"] == "undone"

        # 再次拉取 companion_pulse：本地日程已撤消，仅剩外部日历例会
        after_pulse = tc2.get("/api/space/companion_pulse", headers=OWNER_HEADERS).json()
        assert [s["title"] for s in after_pulse["upcoming_schedule"]] == ["研究室例会"]

    async with pool.acquire() as conn:
        local_left = await conn.fetchval("SELECT count(*) FROM calendar_events WHERE account = $1", gcal.LOCAL_ACCOUNT)
        assert local_left == 0


# ---------- 6. 币种错配保护、429/503 挑战门禁、t_record 直接拆分闭环与二次撤销防重 ----------


@pytest.mark.asyncio(loop_scope="session")
async def test_edge_cases_currency_mismatch_t_record_rewrite_and_double_undo(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    fake = FakeNenrin()
    fake.known_projects.add("hakoniwa")
    fake.nexts = [
        {
            "id": 91,
            "version": 2,
            "project": "hakoniwa",
            "category": "next",
            "text": "核对周报数据并整理下月器材预算",
            "evidence_date": "2026-11-12",
        }
    ]
    nclient = nenrin.NenrinClient(settings, transport=httpx.MockTransport(fake.handler))
    env = actions.Env(sealer=sealer, nenrin=nclient, loop=None, today=date(2026, 11, 13))

    async with pool.acquire() as conn:
        # 6a. 心理价 5000 JPY 但页面现价是 45 USD 时，绝不能因数值 45 < 5000 误判为命中！
        w_cur = await living_desk.upsert_wish(
            conn,
            sealer,
            slug="import-synth",
            kind="radar",
            title="海外合成器模块",
            target_price=5000,
            currency="JPY",
            status="watching",
            url="https://shop.example.com/synth-usd",
        )
        w_503 = await living_desk.upsert_wish(
            conn,
            sealer,
            slug="maint-item",
            kind="radar",
            title="维护中商品",
            target_price=5000,
            currency="JPY",
            status="watching",
            url="https://shop.example.com/503",
        )

        def edge_fetcher(url: str):
            if url.endswith("/synth-usd"):
                return (200, '<meta property="og:price:amount" content="45.00"><meta property="og:price:currency" content="USD">')
            return (503, "Service Temporarily Unavailable")

        res = await wish_radar.check_due_wishes(conn, env, limit=10, fetcher=edge_fetcher)
        assert res["hit"] == 0
        assert res["skipped_currency_mismatch"] == 1
        assert res["skipped_gated"] == 1
        assert (await living_desk.get_wish(conn, sealer, w_cur["id"]))["status"] == "watching"
        assert (await living_desk.get_wish(conn, sealer, w_503["id"]))["status"] == "watching"

        # 6b. 直接执行 close_nexts outcome='rewrite'（无需挂起审批，直接落库 status='done'）
        from types import SimpleNamespace
        run_id = await conn.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, status, input) VALUES ('morning', 'schedule', 'test', 'running', '') RETURNING id"
        )
        fake_st = SimpleNamespace(pool=pool, settings=settings, sealer=sealer, brain=SimpleNamespace(env=lambda: env))
        rec = await nijika_mcp._mcp_record(
            fake_st,
            key="close:fact-91-split",
            kind="整理",
            title="拆分已完成的周报核对",
            action={
                "type": "close_nexts",
                "items": [
                    {
                        "id": 91,
                        "version": 2,
                        "outcome": "rewrite",
                        "done_text": "周报数据已全部核对无误",
                        "text": "整理下月器材预算",
                    }
                ],
            },
            why="前半项已核实完成，保留下半项待办",
            run_id=run_id,
        )
        assert rec["ok"] is True
        saved_card = await butler_items.get(conn, sealer, rec["item"], env.today)
        assert saved_card is not None
        assert saved_card["mode"] == "done" and saved_card["status"] == "done" and saved_card["can_undo"] is True

        # 6c. 本地日程通过 undo_local_schedule_item(who="user") 撤销后，二次撤销抛 ItemError 防重
        sched_act = actions.parse({"type": "schedule_add", "title": "去邮局寄件", "date": "2026-11-15", "time": "11:00"})
        s_msg, s_undo, s_ex = await actions.execute(conn, env, sched_act, actions.BUTLER, ref="s-post", said=True)
        s_card_id = await butler_items.create(
            conn,
            sealer,
            run_id=None,
            key="sched:post-office",
            mode="done",
            kind="日程",
            title="记下周日去邮局寄件",
            why="刚交代写进日程",
            action=sched_act,
            undo=s_undo,
            status="done",
            result=s_msg,
            exec_=s_ex,
        )
        first_undo = await living_desk.undo_local_schedule_item(conn, env, s_card_id, who="user")
        assert first_undo["ok"] is True and first_undo["item"]["status"] == "undone"
        with pytest.raises(butler_items.ItemError):
            await living_desk.undo_local_schedule_item(conn, env, s_card_id, who="user")



# ---------- 7. Wave 7：预算拆分与空闲借用；每次检查的真实状态与观察价格落盘 ----------


def _wish_plan_cases():
    """(说明, 正常公开链接数, 失败重试链接数, 预算, 期望的两类名额)。"""
    return [
        ("10 条永远打不开 + 5 条公开好价，预算 10：好价不被堵在后面", 5, 10, 10, (5, 5)),
        ("5 条刚恢复的店、预算 5、没有别的公开链接：全部重查", 0, 5, 5, (0, 5)),
        ("5 条恢复的店 + 2 条公开，预算 5：公开用不完的名额借给重试", 2, 5, 5, (2, 3)),
        ("只有公开链接：不浪费名额", 20, 0, 10, (10, 0)),
        ("只有失败链接：不浪费名额", 0, 20, 10, (0, 10)),
        ("两边都很多：对半", 20, 20, 10, (5, 5)),
        ("失败类只有 1 条：剩下的给公开", 20, 1, 10, (9, 1)),
        ("公开类只有 1 条：剩下的给重试", 1, 20, 10, (1, 9)),
        ("预算 1 且两边都有：唯一名额给公开类（5,5,1）", 5, 5, 1, (1, 0)),
        ("预算 1 且两边各 1：唯一名额给公开类（1,1,1）", 1, 1, 1, (1, 0)),
        ("预算 1 只有公开：给公开（5,0,1）", 5, 0, 1, (1, 0)),
        ("预算 1 只有重试：借给重试（0,5,1）", 0, 5, 1, (0, 1)),
        ("奇数预算 3 且两边都多：余数给公开类（10,10,3）", 10, 10, 3, (2, 1)),
        ("偶数预算 2 且两边都多：对半（10,10,2）", 10, 10, 2, (1, 1)),
        ("预算为 0：都不分配（5,5,0）", 5, 5, 0, (0, 0)),
    ]


@pytest.mark.parametrize("label,n_healthy,n_retry,budget,want", _wish_plan_cases())
def test_wish_radar_budget_reserves_a_floor_and_lends_the_rest(label, n_healthy, n_retry, budget, want):
    assert wish_radar._plan_budget(n_healthy, n_retry, budget) == want, label


async def _wish_state(conn, wish_id: int) -> dict:
    r = await conn.fetchrow(
        "SELECT status, last_checked_at, last_attempt_at, last_check_status, last_observed_price, last_observed_currency FROM wishes WHERE id = $1",
        wish_id,
    )
    return dict(r)


async def _add_wish(conn, sealer, slug: str, url: str, *, target: int = 1000) -> dict:
    return await living_desk.upsert_wish(
        conn, sealer, slug=f"w7-{slug}", kind="radar", title=f"巡检查例 {slug}", target_price=target,
        currency="JPY", status="watching", url=url,
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_wish_radar_stuck_links_do_not_starve_public_ones(pool, clean, settings, monkeypatch):
    """Wave 6 场景一：10 条永远打不开的链接排在队头，后面 5 条公开链接的好价必须抓得到。

    第一拍时这些链接都还没查过，系统无从知道哪些打不开：所以第一拍只能如实地试，查到打不开的就记下来。
    从第二拍起，这 10 条已经是"已知打不开"的，它们最多占一半名额，另一半一定留给还没轮到的公开链接。
    改动之前它们永远排在队头，好价永远轮不到。
    """
    sealer = Sealer(settings.seal_key.get_secret_value())
    env = actions.Env(sealer=sealer, nenrin=None, loop=None, today=date(2026, 12, 5))
    stuck = [f"https://gated.example.com/items/{n}" for n in range(10)]
    public = [f"https://shop.example.com/items/good{n}" for n in range(5)]
    seen: list[str] = []

    def fetcher(url: str):
        seen.append(url)
        if "gated.example.com" in url:
            return (403, "<html><body>403 Forbidden</body></html>")
        return (200, '<meta property="product:price:amount" content="800"><meta property="product:price:currency" content="JPY">')

    async with pool.acquire() as conn:
        stuck_ids = [(await _add_wish(conn, sealer, f"stuck{n}", u))["id"] for n, u in enumerate(stuck)]
        public_ids = [(await _add_wish(conn, sealer, f"good{n}", u))["id"] for n, u in enumerate(public)]

        # 第一拍：全是没查过的链接，按顺序先试了前 10 条，恰好都是打不开的。好价这一拍还没轮到。
        first = await wish_radar.check_due_wishes(conn, env, limit=10, fetcher=fetcher)
        assert first["hit"] == 0 and first["skipped_gated"] == 10
        for wid in stuck_ids:
            st = await _wish_state(conn, wid)
            assert st["last_check_status"] == "gated" and st["last_attempt_at"] is not None   # 如实记下"试过、打不开"
        for wid in public_ids:
            assert (await _wish_state(conn, wid))["last_attempt_at"] is None                 # 没轮到的不写成"检查过"

        # 第二拍：已知打不开的 10 条最多占一半名额，另外 5 个名额给还没查过的公开链接 —— 5 条好价全部抓到
        seen.clear()
        second = await wish_radar.check_due_wishes(conn, env, limit=10, fetcher=fetcher)
        assert second["hit"] == 5, f"第二拍抓到 {second['hit']} 条好价"
        assert second["skipped_gated"] == 5                                                  # 另一半名额重试了 5 条打不开的
        assert len(seen) == 10
        assert sum("shop.example.com" in u for u in seen) == 5
        for wid in public_ids:
            st = await _wish_state(conn, wid)
            assert st["status"] == "hit" and st["last_check_status"] == "hit"
            assert float(st["last_observed_price"]) == 800

        # 好价命中后就不再巡检：剩下的一半名额全部用来重试，打不开的链接照旧如实记录
        seen.clear()
        third = await wish_radar.check_due_wishes(conn, env, limit=10, fetcher=fetcher)
        assert third["hit"] == 0 and third["skipped_gated"] == 10


@pytest.mark.asyncio(loop_scope="session")
async def test_wish_radar_recovered_shop_gets_rechecked_on_the_same_tick(pool, clean, settings, monkeypatch):
    """Wave 6 场景二：打不开的店只在下一拍恢复、而且只有那一拍有好价，预算只有 5 —— 5 条都要查到。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    env = actions.Env(sealer=sealer, nenrin=None, loop=None, today=date(2026, 12, 5))
    urls = [f"https://turnstile.example.com/items/rec{n}" for n in range(5)]
    open_now = {"on": False}
    seen: list[str] = []

    def fetcher(url: str):
        seen.append(url)
        if not open_now["on"]:
            return (200, '<html><head><title>Just a moment...</title></head><body><div class="cf-turnstile"></div></body></html>')
        return (200, '<script type="application/ld+json">{"@type":"Product","offers":{"price":"900","priceCurrency":"JPY"}}</script>')

    async with pool.acquire() as conn:
        ids = [(await _add_wish(conn, sealer, f"rec{n}", u))["id"] for n, u in enumerate(urls)]

        # 第一拍：店还打不开，5 条全部记成被门禁挡住
        first = await wish_radar.check_due_wishes(conn, env, limit=5, fetcher=fetcher)
        assert first["skipped_gated"] == 5 and len(seen) == 5
        for wid in ids:
            assert (await _wish_state(conn, wid))["last_check_status"] == "gated"

        # 下一拍：店恢复了。没有别的公开链接，5 个名额全部用来重查这 5 条
        seen.clear()
        open_now["on"] = True
        second = await wish_radar.check_due_wishes(conn, env, limit=5, fetcher=fetcher)
        assert second["hit"] == 5, f"恢复的那一拍只抓到 {second['hit']} 条"
        assert len(seen) == 5
        for wid in ids:
            st = await _wish_state(conn, wid)
            assert st["status"] == "hit" and float(st["last_observed_price"]) == 900


@pytest.mark.asyncio(loop_scope="session")
async def test_wish_radar_every_outcome_is_recorded_truthfully(pool, clean, settings, monkeypatch):
    """高于心理价、缺价格、币种不符、报错、被拦下：都写下真实的尝试时间和状态，看到的价格留着。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    env = actions.Env(sealer=sealer, nenrin=None, loop=None, today=date(2026, 12, 5))

    def fetcher(url: str):
        if url.endswith("/high"):
            return (200, '<meta property="product:price:amount" content="5200"><meta property="product:price:currency" content="JPY">')
        if url.endswith("/noprice"):
            return (200, "<html><body><h1>商品介绍</h1></body></html>")
        if url.endswith("/usd"):
            return (200, '<meta property="og:price:amount" content="45.00"><meta property="og:price:currency" content="USD">')
        if url.endswith("/broken"):
            return (503, "Service Temporarily Unavailable")
        raise AssertionError(f"不应访问的 URL：{url}")

    async with pool.acquire() as conn:
        w_high = (await _add_wish(conn, sealer, "high", "https://shop.example.com/items/high"))["id"]
        w_noprice = (await _add_wish(conn, sealer, "noprice", "https://shop.example.com/items/noprice"))["id"]
        w_usd = (await _add_wish(conn, sealer, "usd", "https://shop.example.com/items/usd"))["id"]
        w_broken = (await _add_wish(conn, sealer, "broken", "https://shop.example.com/items/broken"))["id"]
        w_blocked = (await _add_wish(conn, sealer, "blocked", "http://169.254.169.254/latest/meta-data/"))["id"]
        res = await wish_radar.check_due_wishes(conn, env, limit=10, fetcher=fetcher)

        assert res["above_target"] == 1
        assert res["skipped_no_price"] == 1
        assert res["skipped_currency_mismatch"] == 1
        assert res["skipped_gated"] == 1          # 503：服务端出错，按现有分类算被门禁挡住
        assert res["skipped_ssrf"] == 1
        assert res["errors"] == 0
        assert res["hit"] == 0

        high = await _wish_state(conn, w_high)
        assert high["last_check_status"] == "above_target"
        assert float(high["last_observed_price"]) == 5200 and high["last_observed_currency"] == "JPY"   # 价格接近的轨迹留着
        assert high["status"] == "watching" and high["last_checked_at"] is not None

        noprice = await _wish_state(conn, w_noprice)
        assert noprice["last_check_status"] == "no_price" and noprice["last_observed_price"] is None   # 没看到价格就不编
        assert noprice["last_checked_at"] is not None

        usd = await _wish_state(conn, w_usd)
        assert usd["last_check_status"] == "currency_mismatch"
        assert float(usd["last_observed_price"]) == 45 and usd["last_observed_currency"] == "USD"       # 连同它自己的币种记下

        broken = await _wish_state(conn, w_broken)
        assert broken["last_check_status"] == "gated" and broken["last_attempt_at"] is not None

        blocked = await _wish_state(conn, w_blocked)
        assert blocked["last_check_status"] == "ssrf_blocked" and blocked["last_attempt_at"] is not None

        # 没有任何一条变成命中，也没有发出任何提醒卡
        for w in (w_high, w_noprice, w_usd, w_broken, w_blocked):
            assert (await _wish_state(conn, w))["status"] == "watching"
        assert await butler_items.pending(conn, sealer, env.today) == []


@pytest.mark.asyncio(loop_scope="session")
async def test_wish_radar_price_keeps_the_latest_real_observation(pool, clean, settings, monkeypatch):
    """价格先高后降：留的是最近一次真实看到的价。之后一次打不开，旧价格不会被清掉，也不会被当成新的。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    env = actions.Env(sealer=sealer, nenrin=None, loop=None, today=date(2026, 12, 5))
    price = {"now": "4800"}

    def fetcher(url: str):
        return (200, f'<meta property="product:price:amount" content="{price["now"]}"><meta property="product:price:currency" content="JPY">')

    async with pool.acquire() as conn:
        wid = (await _add_wish(conn, sealer, "trend", "https://shop.example.com/items/trend"))["id"]
        await wish_radar.check_due_wishes(conn, env, limit=1, fetcher=fetcher)
        assert float((await _wish_state(conn, wid))["last_observed_price"]) == 4800
        price["now"] = "3100"
        await wish_radar.check_due_wishes(conn, env, limit=1, fetcher=fetcher)
        st = await _wish_state(conn, wid)
        assert float(st["last_observed_price"]) == 3100 and st["last_check_status"] == "above_target"

        # 之后一次打不开（403 门禁）：记录 gated 状态，但不清空也不覆盖上次真实观测到的 3100
        def gated_fetcher(url: str):
            return (403, "<html><body>403 Forbidden</body></html>")

        await wish_radar.check_due_wishes(conn, env, limit=1, fetcher=gated_fetcher)
        st_gated = await _wish_state(conn, wid)
        assert st_gated["last_check_status"] == "gated"
        assert float(st_gated["last_observed_price"]) == 3100


@pytest.mark.asyncio(loop_scope="session")
async def test_wish_radar_limit_one_checks_public_before_known_stuck(pool, clean, settings, monkeypatch):
    """回归（R2）：预算只有 limit=1 时，已知打不开（gated）的链接绝不能再次独占队头饿死未查公开链接。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    env = actions.Env(sealer=sealer, nenrin=None, loop=None, today=date(2026, 12, 5))
    seen: list[str] = []

    def fetcher(url: str):
        seen.append(url)
        if "stuck-one" in url:
            return (403, "<html><body>403 Forbidden</body></html>")
        return (200, '<meta property="product:price:amount" content="800"><meta property="product:price:currency" content="JPY">')

    async with pool.acquire() as conn:
        stuck_id = (await _add_wish(conn, sealer, "stuck-one", "https://gated.example.com/items/stuck-one"))["id"]
        pub_id = (await _add_wish(conn, sealer, "pub-one", "https://shop.example.com/items/pub-one"))["id"]
        # 模拟第一拍已经查过 stuck_id 并记成 gated
        await wish_radar._record_check(conn, stuck_id, wish_radar.CHECK_GATED)

        res = await wish_radar.check_due_wishes(conn, env, limit=1, fetcher=fetcher)
        assert res["hit"] == 1
        assert seen == ["https://shop.example.com/items/pub-one"]
        assert (await _wish_state(conn, pub_id))["status"] == "hit"
        assert (await _wish_state(conn, stuck_id))["status"] == "watching"
