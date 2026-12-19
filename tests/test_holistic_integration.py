"""全模块整体性打通回归测试（2026-11-26 Phase 1–4）：
1. 触及：presence 跨姿态自动清旧卡 + 兼容 focus / creationSlug / focus_card + nijika_context(economy,fleet)；
2. 操纵：agent_ui 深层指针与集合映射 + nijika_stage_goto 深层子对象广播；
3. 打通：day_page 收录画桌作品与自留地造物 + cellar 全局搜画桌/自留地并记录零命中搜索词；
4. 改进：growth 摩擦池 propose_improvement / resolve_improvement -> feedback.evolve_signals 唤醒自进化。
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import agent_ui, cellar, day_page, feedback, growth, living_desk, nijika_mcp, plain_chat, presence, streams
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer

TZ = ZoneInfo("Asia/Tokyo")


def test_agent_ui_deep_references_and_expanded_collections():
    # 目标 / 日记写入自动生成页面指针；people 仍保持无指针
    assert agent_ui.tool_ui_reference("hakoniwa_add", {"collection": "goals", "data": {"title": "学日语"}}) == {
        "kind": "page", "page": "projects",
    }
    assert agent_ui.tool_ui_reference("record", {"action": {"type": "add", "collection": "journal", "data": {"on_date": "2026-11-25", "body": "x"}}}) == {
        "kind": "page", "page": "review", "date": "2026-11-25",
    }
    assert agent_ui.tool_ui_reference("record", {"action": {"type": "add", "collection": "people", "data": {"name": "x"}}}) is None

    # 画桌、邮箱、成长、挂念锚点深层指针（不含正文/金额）
    assert agent_ui.tool_ui_reference("hakoniwa_atelier", {"op": "draw", "work_id": 15, "version_id": 3, "instruction": "secret"}) == {
        "kind": "page", "page": "atelier", "work_id": 15, "version_id": 3,
    }
    assert agent_ui.tool_ui_reference("mail_draft", {"reply_to": "msg-123", "body": "secret"}) == {
        "kind": "page", "page": "mail", "message_id": "msg-123",
    }
    assert agent_ui.tool_ui_reference("hakoniwa_nijika_growth", {"op": "propose_improvement", "text": "优化切页"}) == {
        "kind": "page", "page": "growth",
    }
    assert agent_ui.tool_ui_reference("hakoniwa_nijika_concern", {"op": "upsert", "watch_anchor": "mail:abc_99"}) == {
        "kind": "page", "page": "mail", "message_id": "abc_99",
    }
    assert agent_ui.validated_reference({
        "kind": "page", "page": "workshop", "thread_id": "th-1", "env_id": "env-oci", "secret": "drop",
    }) == {
        "kind": "page", "page": "workshop", "thread_id": "th-1", "env_id": "env-oci",
    }

    # plain_chat.nijika_ops 端到端保留全部校验深链字段，且同页面不同对象（如两封不同邮件）不被错误折叠
    ops = plain_chat.nijika_ops({
        "tool_log": [
            {"ok": True, "ui": {"kind": "page", "page": "mail", "message_id": "m-1"}},
            {"ok": True, "ui": {"kind": "page", "page": "mail", "message_id": "m-2"}},
            {"ok": True, "ui": {"kind": "page", "page": "atelier", "work_id": 42, "version_id": 7}},
        ],
    })
    assert ops == [
        {"type": "goto", "page": "mail", "message_id": "m-1", "label": "邮箱"},
        {"type": "goto", "page": "mail", "message_id": "m-2", "label": "邮箱"},
        {"type": "goto", "page": "atelier", "work_id": 42, "version_id": 7, "label": "画桌"},
    ]


@pytest.mark.asyncio(loop_scope="session")
async def test_presence_clears_stale_card_on_posture_switch_and_accepts_all_view_shapes(pool, clean):
    async with pool.acquire() as conn:
        # 1) 工坊上报结构化 focus_card
        s1 = await presence.update_presence(conn, {
            "posture": "workshop",
            "focus_card": {"kind": "t3_thread", "id": "t-88", "title": "工坊 · 修复配对"},
        })
        assert s1["focus_card"]["id"] == "t-88"

        # 2) 切去日历但未传 focus_card：旧工坊焦点卡必须自动清掉，不串页
        s2 = await presence.update_presence(conn, {"posture": "calendar"})
        assert s2["posture"] == "calendar"
        assert s2["focus_card"] == {"kind": "", "id": "", "title": ""}

        # 3) 画桌/复盘仅传 focus 字符串时也能落成同看焦点；粘住回显「她改了…」不污染焦点卡
        s3 = await presence.update_presence(conn, {"posture": "atelier", "focus": "画桌 · 雨后下北泽"})
        assert s3["focus_card"] == {"kind": "atelier", "id": "", "title": "画桌 · 雨后下北泽"}
        line, _ = await presence.build_chat_presence_block(conn)
        assert "雨后下北泽" in line

        s4 = await presence.update_presence(conn, {"posture": "atelier", "focus": "她改了画桌"})
        assert s4["focus_card"]["title"] == "画桌 · 雨后下北泽"

        # 4) 自留地传 creationSlug 自动转成结构化焦点卡
        s5 = await presence.update_presence(conn, {"posture": "sanctuary", "creationSlug": "yen-calc", "focus": "自留地 · 汇率小算盘"})
        assert s5["focus_card"] == {"kind": "sanctuary", "id": "yen-calc", "title": "自留地 · 汇率小算盘"}

        # 5) 隐私边界（Grok P1）：邮件主题与复盘封存录音标题不进入未加密的 space_presence.focus_card
        s6 = await presence.update_presence(conn, {
            "posture": "mail",
            "focus_card": {"kind": "mail", "id": "secret-msg-99", "title": "来信 · 银行账单敏感主题"},
        })
        assert s6["focus_card"] == {"kind": "mail", "id": "secret-msg-99", "title": "邮箱 · 读信"}
        s7 = await presence.update_presence(conn, {"posture": "review", "focus": "复盘 · 与导师私密谈话录音"})
        assert s7["focus_card"]["title"] == "复盘 · 录音复盘"


@pytest.mark.asyncio(loop_scope="session")
async def test_stage_goto_deep_targets_and_context_economy_fleet(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    streams.clear_space_events()
    st = SimpleNamespace(
        pool=pool,
        sealer=sealer,
        settings=settings,
        nenrin=None,
        live=None,
        brain=SimpleNamespace(
            today_fn=lambda: date(2026, 11, 26),
            now_fn=lambda: datetime(2026, 11, 26, 15, 0, tzinfo=TZ),
            settings=settings,
        ),
    )
    out = await living_desk.nijika_stage_goto(
        st,
        posture="atelier",
        work_id=42,
        version_id=7,
        wait_s=0.0,
    )
    assert out["ok"] is True
    ev = streams.recent_space_events()[-1]
    assert ev["event"] == "space_action"
    assert ev["data"]["posture"] == "atelier"
    assert ev["data"]["work_id"] == 42 and ev["data"]["version_id"] == 7

    owner = Principal("owner", "test", frozenset({"read", "write", "sealed", "nijika", "mail"}))
    ctx_pack = await nijika_mcp.nijika_context_op(st, owner, sections="economy,fleet")
    assert ctx_pack["ok"] is True
    assert "economy" in ctx_pack and "fleet" in ctx_pack
    assert "personal" in ctx_pack["economy"]
    assert "jobs_health" in ctx_pack["fleet"]


@pytest.mark.asyncio(loop_scope="session")
async def test_day_page_and_cellar_include_atelier_and_sanctuary_and_friction_loop(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    day = date(2026, 11, 20)
    noon = datetime.combine(day, time(14, 30), TZ)
    next_morning = datetime.combine(day + timedelta(days=1), time(5, 0), TZ)

    async with pool.acquire() as conn:
        wid = await conn.fetchval(
            "INSERT INTO atelier_works(title, author, created_at, updated_at) VALUES ($1, 'owner', $2, $2) RETURNING id",
            sealer.seal("黄昏海边电车"), noon,
        )
        vid = await conn.fetchval(
            "INSERT INTO atelier_versions(work_id, segments, change, created_by, created_at) VALUES ($1, $2, $3, 'owner', $4) RETURNING id",
            wid, sealer.seal('{"subject":"海边电车"}'), sealer.seal("第一版"), noon,
        )
        image_id = await conn.fetchval(
            "INSERT INTO atelier_images(version_id, role, content_type, width, height, nbytes, created_by, created_at) VALUES ($1, 'result', 'image/png', 1024, 1024, 128, 'owner', $2) RETURNING id",
            vid, noon,
        )
        await conn.execute(
            """INSERT INTO sanctuary_creations(slug, kind, title, code_html, nijika_words, created_at, updated_at)
               VALUES ('pack-list', 'mini_tool', '出行打包核对器', '<div>ok</div>', $1, $2, $2)""",
            sealer.seal("照着勾就行"), noon,
        )

        # 1) 一日定稿收录画桌作品与自留地造物
        frozen = await day_page.freeze(conn, sealer, settings, day, now=next_morning)
        assert frozen["changed"] is True
        kept = await day_page.view(conn, sealer, settings, day, now=next_morning)
        assert kept["page"]["drawn"] == [{"work_id": wid, "title": "黄昏海边电车", "version_id": vid, "change": "第一版", "images": 1, "image_id": image_id}]
        assert kept["page"]["creations"] == [{"slug": "pack-list", "kind": "mini_tool", "title": "出行打包核对器"}]
        assert kept["counts"]["drawn"] == 1 and kept["counts"]["creations"] == 1

        # 2) 底册全局搜索可搜到画桌与自留地
        hit_atl = await cellar.search_cellar(conn, sealer, query="海边电车")
        assert any(i["kind"] == "atelier_work" and i["work_id"] == wid for i in hit_atl["items"])
        hit_sanc = await cellar.search_cellar(conn, sealer, query="打包核对器")
        assert any(i["kind"] == "sanctuary_creation" and i["slug"] == "pack-list" for i in hit_sanc["items"])

        # 3) 虹夏通过 growth(propose_improvement) 投递体验改进信号 → evolve_signals 立即捕获 → resolve 结案
        st = SimpleNamespace(pool=pool, sealer=sealer)
        prop = await growth.her_op(
            st,
            op="propose_improvement",
            kind="mail",
            key="mail-ledger-bridge",
            text="邮箱读信栏收到收据邮件时，应允许一键带原信编号记入账本避免手抄",
        )
        assert prop["ok"] is True
        sig_id = prop["signal"]["id"]

        sig_pack = await feedback.evolve_signals(
            conn,
            sealer,
            datetime.now(timezone.utc) + timedelta(seconds=5),
            TZ,
            since=datetime.now(timezone.utc) - timedelta(minutes=5),
        )
        assert sig_pack["has_new"] is True
        assert any(s["id"] == f"friction:{sig_id}" for s in sig_pack["signals"])

        gm = await growth.metrics(conn, sealer)
        assert any(f["id"] == sig_id and f["module"] == "mail" for f in gm["friction_open"])

        res = await growth.her_op(st, op="resolve_improvement", item_id=sig_id, status="shipped", text="已上线一键入账")
        assert res["ok"] is True and res["status"] == "shipped"
        gm_after = await growth.metrics(conn, sealer)
        assert not any(f["id"] == sig_id for f in gm_after["friction_open"])

        # 4) 加密与状态机边界（Grok P1）：dedupe_key 仅存单向散列不露明文，resolution_note_sealed 落盘加密，shipped 重复命中不回退成 open
        raw_row = await conn.fetchrow("SELECT dedupe_key, resolution_note_sealed, status FROM space_friction_signals WHERE id = $1", sig_id)
        assert "mail-ledger-bridge" not in raw_row["dedupe_key"]
        assert raw_row["resolution_note_sealed"].startswith("enc:v1:")
        assert sealer.open(raw_row["resolution_note_sealed"]) == "已上线一键入账"

        t_after_ship = datetime.now(timezone.utc) + timedelta(seconds=1)
        await growth.her_op(
            st,
            op="propose_improvement",
            kind="mail",
            key="mail-ledger-bridge",
            text="邮箱读信栏收到收据邮件时，应允许一键带原信编号记入账本避免手抄",
        )
        sig_pack_after = await feedback.evolve_signals(conn, sealer, t_after_ship + timedelta(seconds=5), TZ, since=t_after_ship)
        assert not any(s["id"] == f"friction:{sig_id}" for s in sig_pack_after["signals"])
