"""主页手头工具组件库：规格校验、desk 门禁、原生渲染入口。"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from browser_env import needs_browser
from hakoniwa import desk_kit, sanctuary
from hakoniwa.creation_style import CREATION_STYLE_GUIDE


@needs_browser
def test_desk_widget_edits_and_conversation_draft():
    result = subprocess.run(["node", str(Path(__file__).with_name("desk_kit_browser.mjs"))],
                            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


@needs_browser
def test_typed_question_binds_last_selected_object_in_chromium():
    subprocess.run(["node", str(Path(__file__).with_name("desk_kit_typed_followup.mjs"))],
                   cwd=Path(__file__).resolve().parents[1], check=True, timeout=60)


def test_validate_checklist_and_countdown():
    cl = desk_kit.validate_widget_spec(
        "checklist",
        {
            "title": "今天代买",
            "items": [
                {"id": "towel", "label": "毛巾", "qty": "2"},
                {"id": "soap", "label": "香皂", "note": "无香"},
            ],
        },
    )
    assert cl["title"] == "今天代买"
    assert len(cl["items"]) == 2
    assert cl["items"][0]["qty"] == "2"
    assert cl["allow_add"] is False

    cd = desk_kit.validate_widget_spec(
        "countdown", {"title": "番茄", "seconds": 1500, "label": "专注"}
    )
    assert cd == {"title": "番茄", "seconds": 1500, "label": "专注"}

    with pytest.raises(desk_kit.DeskKitError):
        desk_kit.validate_widget_spec("checklist", {"title": "空", "items": []})
    with pytest.raises(desk_kit.DeskKitError):
        desk_kit.validate_widget_spec("countdown", {"title": "坏", "seconds": 0})


def test_guide_points_to_kit_not_freeform_html():
    assert "widget_type" in CREATION_STYLE_GUIDE
    assert "checklist" in CREATION_STYLE_GUIDE
    assert "countdown" in CREATION_STYLE_GUIDE
    assert "不要写 code_html 来占主页" in CREATION_STYLE_GUIDE or "不要写 code_html" in CREATION_STYLE_GUIDE


@pytest.mark.asyncio
async def test_design_op_returns_kit_guide():
    result = await sanctuary.handle_mcp_sanctuary_op(None, None, "design")
    assert result["ok"]
    assert "widget_type" in result["design_guide"]
    assert result["design_guide"] == CREATION_STYLE_GUIDE


@pytest.mark.asyncio(loop_scope="session")
async def test_desk_requires_kit_and_max_one(pool, clean, settings):
    async with pool.acquire() as conn:
        with pytest.raises(sanctuary.SanctuaryError, match="组件库"):
            await sanctuary.create_creation(
                conn,
                slug="free-html-desk",
                kind="mini_tool",
                title="乱写网页",
                code_html="<button>x</button>",
                placement="desk",
            )

        first = await sanctuary.create_creation(
            conn,
            slug="buy-list",
            kind="mini_tool",
            title="代买",
            placement="desk",
            widget_type="checklist",
            widget_spec={
                "title": "今天代买",
                "items": [{"id": "a", "label": "毛巾"}],
            },
        )
        assert first["placement"] == "desk"
        assert first["widget_type"] == "checklist"
        assert first["is_kit"] is True
        assert first["widget_spec"]["items"][0]["label"] == "毛巾"

        # Wave B 解绑：主页槽位已有旧工具时自动收回到 library，不再抛错卡住模型
        second = await sanctuary.create_creation(
            conn,
            slug="second-desk",
            kind="mini_tool",
            title="倒计时",
            placement="desk",
            widget_type="countdown",
            widget_spec={"title": "钟", "seconds": 90},
        )
        assert second["widget_type"] == "countdown"
        assert second["widget_spec"]["seconds"] == 90
        first_after = await sanctuary.require_creation(conn, first["id"])
        assert first_after["placement"] == "library"

        listed = await sanctuary.list_creations(conn)
        desk = [c for c in listed if c["placement"] == "desk"]
        assert len(desk) == 1
        assert desk[0]["widget_type"] == "countdown"
        assert "code_html" not in desk[0] or desk[0].get("code_html") is None


def test_frontend_kit_files_exist_and_wire():
    root = Path(__file__).resolve().parents[1]
    kit = (root / "hakoniwa/static/space/desk-kit-widget.js").read_text(encoding="utf-8")
    desk = (root / "hakoniwa/static/space/desk-view.js").read_text(encoding="utf-8")
    css = (root / "hakoniwa/static/space/space-clear.css").read_text(encoding="utf-8")
    assert "export function createDeskKitWidget" in kit
    assert "checklist" in kit and "countdown" in kit
    assert "createDeskKitWidget" in desk and "isDeskKitCreation" in desk
    # 有组件库时只挂组件库。没有组件库的主页作品仍要能按内容高度嵌入，所以保留这条入口。
    assert "createSanctuaryView" in desk
    assert "embedded: true" in desk or "embedded:true" in desk.replace(" ", "")
    mount = desk[desk.index("const kitItems") : desk.index("if (disposed) return", desk.index("const kitItems"))]
    assert ".slice(0, 1)" in mount
    assert "isDeskKitCreation(c)" in mount
    assert "kitItems.length" in mount
    assert ".sp-kit-widget" in css and 'grid-area: tool' in css
    assert "max-height:min(35vh" not in css
    assert '"tool tool"' in css or "tool tool" in css
    # 无边界：手头工具不得自带底/边/亮边（用户 2026-11-14「这个边框很丑」）
    kit_block = css[css.index("主页手头工具") : css.index(".is-embedded-creation")]
    assert "background:transparent" in kit_block.replace(" ", "")
    assert "border:0" in kit_block.replace(" ", "")
    assert "box-shadow:none" in kit_block.replace(" ", "")
    assert "linear-gradient(90deg,rgba(18,17,16" not in kit_block.replace(" ", "")
    # 主卡/工具可读行宽，禁止无器物时主卡横跨整屏
    assert "--sp-desk-measure" in css
    assert "28rem" in css
    assert "not(:has(.sp-desk-artifacts)) .sp-compass-card" not in css
    assert "sp-compass-why-block" in css
    assert "formatCompassWhyNodes" in desk
    assert "sp-compass-why-list" not in desk


def test_kit_spec_json_roundtrip_string():
    raw = json.dumps({"title": "列", "items": [{"id": "1", "label": "一"}]}, ensure_ascii=False)
    out = desk_kit.validate_widget_spec("checklist", raw)
    assert out["items"][0]["id"] == "1"


def test_mini_pagekit_all_six_types_and_merge_patch():
    m = desk_kit.validate_widget_spec("metrics", {
        "title": "煤炉今日",
        "items": [{"id": "profit", "label": "净利", "value": "¥18,400", "delta": "+12%", "tone": "up", "hint": "5 单"}],
    })
    assert m["items"][0]["tone"] == "up"

    cmp = desk_kit.validate_widget_spec("compare", {
        "title": "挑耳机",
        "options": [
            {"id": "a", "title": "方案 A", "price": "¥24,800", "pros": ["轻"], "cons": ["续航一般"], "url": "https://example.com/a"},
            {"id": "b", "title": "方案 B", "price": "¥29,000", "url": "javascript:alert(1)"},
        ],
    })
    assert cmp["options"][0]["url"] == "https://example.com/a"
    assert "url" not in cmp["options"][1]   # 拒绝不安全协议

    sc = desk_kit.validate_widget_spec("schedule", {
        "title": "下午节奏",
        "blocks": [{"id": "s1", "time": "14:00", "title": "组会", "note": "带实验图"}],
    })
    assert sc["blocks"][0]["time"] == "14:00"

    board = desk_kit.validate_widget_spec("board", {
        "title": "今天推进",
        "subtitle": "两件重点",
        "sections": [
            {"id": "m", "type": "metrics", "title": "经营", "items": [{"id": "k1", "label": "已出", "value": "5 单", "tone": "up"}]},
            {"id": "c", "type": "checklist", "title": "行动", "items": [{"id": "t1", "label": "打包发货"}], "allow_add": True},
            {"id": "n", "type": "note", "text": "五点前寄出"},
        ],
        "actions": [{"id": "next", "label": "帮我排下一步", "prompt": "按现在进度帮我排下一步"}],
    })
    assert len(board["sections"]) == 3 and board["actions"][0]["id"] == "next"

    merged = desk_kit.merge_widget_spec(board, {
        "sections": [{"id": "m", "type": "metrics", "title": "经营", "items": [{"id": "k1", "label": "已出", "value": "7 单", "tone": "up"}]}],
    })
    validated = desk_kit.validate_widget_spec("board", merged)
    assert validated["sections"][0]["items"][0]["value"] == "7 单"
    assert validated["sections"][1]["id"] == "c" and validated["sections"][2]["id"] == "n"


@pytest.mark.asyncio(loop_scope="session")
async def test_mcp_sanctuary_reader_state_and_partial_patch(pool, clean, settings):
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        created = await sanctuary.handle_mcp_sanctuary_op(
            conn, sealer, op="create",
            slug="today-board", kind="mini_tool", title="今天推进", placement="desk",
            widget_type="board",
            widget_spec={
                "title": "今天推进",
                "sections": [
                    {"id": "m", "type": "metrics", "items": [{"id": "r", "label": "净利", "value": "¥10,000", "tone": "up"}]},
                    {"id": "c", "type": "checklist", "items": [{"id": "a", "label": "寄快递"}], "allow_add": True},
                ],
            },
        )
        cid = created["created"]["id"]
        # 模拟用户在前端勾选并新增条目写入 kit_state
        await sanctuary.kv_set(conn, sealer, cid, "kit_state", json.dumps({"sections": {"c": {"checked": {"a": True}}}}))

        # 1. get 与 list 自动附带 reader_state 供虹夏直接回读
        got = await sanctuary.handle_mcp_sanctuary_op(conn, sealer, op="get", slug="today-board")
        assert got["creation"]["reader_state"]["sections"]["c"]["checked"]["a"] is True
        listed = await sanctuary.handle_mcp_sanctuary_op(conn, sealer, op="list")
        desk_row = next(x for x in listed["creations"] if x["slug"] == "today-board")
        assert desk_row["reader_state"]["sections"]["c"]["checked"]["a"] is True

        # 2. patch=True 局部刷新指标，保留清单区块与用户已勾选的 reader_state
        upd = await sanctuary.handle_mcp_sanctuary_op(
            conn, sealer, op="update", slug="today-board", patch=True,
            widget_spec={"sections": [{"id": "m", "type": "metrics", "items": [{"id": "r", "label": "净利", "value": "¥16,500", "tone": "up"}]}]},
        )
        secs = upd["updated"]["widget_spec"]["sections"]
        assert secs[0]["items"][0]["value"] == "¥16,500"
        assert secs[1]["id"] == "c"
        got2 = await sanctuary.handle_mcp_sanctuary_op(conn, sealer, op="get", slug="today-board")
        assert got2["creation"]["reader_state"]["sections"]["c"]["checked"]["a"] is True


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("origin", [
    {"_invalid_turn": True}, {"trusted_input": False}, {"scope": "work"},
    {"trusted_input": True, "caller_scopes": frozenset({"sealed", "read"})},
])
async def test_sanctuary_uses_the_origin_of_the_current_turn(pool, clean, settings, monkeypatch, origin):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from hakoniwa import nijika_bridge, nijika_mcp
    from hakoniwa.auth import Principal
    from hakoniwa.seal import Sealer

    monkeypatch.setattr(nijika_bridge, "active_turn_context", AsyncMock(return_value=origin))
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()))
    bridge = Principal("key", "bridge", frozenset({"nijika", "sealed", "read", "write"}))
    with pytest.raises(PermissionError):
        await nijika_mcp.nijika_sanctuary_op(st, bridge, op="list")

@pytest.mark.asyncio(loop_scope="session")
async def test_owner_can_reference_either_kit_without_confusing_their_snapshots(pool, clean, settings):
    from hakoniwa.auth import Principal
    from hakoniwa.seal import Sealer
    owner = Principal("owner", "self", frozenset())
    seal = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        kits = [await sanctuary.create_creation(conn, slug=slug, kind="mini_tool", title=slug,
            placement=placement, widget_type="checklist", widget_spec={"title": slug, "items": [{"id": "x", "label": "选项"}]})
            for slug, placement in (("one-kit", "desk"), ("two-kit", "library"))]
        for k in kits:
            scope = {"area": "desk", "object": "kit:" + k["slug"]}
            snap = {**{f:k[f] for f in ("id", "slug", "version")}, "state":{"checked":{"x":True}}}
            view = await sanctuary.kit_focus(conn, seal, scope, snap, owner)
            assert (view["creation_id"], view["id"], view["reader_state"]) == (k["id"], k["slug"], snap["state"])
            with pytest.raises(ValueError, match="对应|不符"):
                await sanctuary.kit_focus(conn, seal, scope, {**snap, "id":next(x["id"] for x in kits if x != k)}, owner)
            assert await sanctuary.kit_focus(conn, seal, scope, snap, Principal("key", "outside", frozenset({"read"}))) is None


@pytest.mark.asyncio(loop_scope="session")
async def test_sandbox_reader_state_belongs_to_object_version_and_owner(pool, clean, settings):
    from hakoniwa.auth import Principal
    from hakoniwa.seal import Sealer
    owner = Principal("owner", "self", frozenset())
    seal = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        apps = [await sanctuary.create_creation(c, slug=s, kind="mini_tool", title=s, code_html='<input id="n" type="range">')
                for s in ("room-a", "room-b")]
        for k, n in zip(apps, (9, 4)):
            identity = {f:k[f] for f in ("id","slug","version")}
            scope = {"area":"sanctuary","object":"slug:"+k["slug"]}
            msg = {**identity, "controls":{"n": n}}
            await sanctuary.kv_set(c, seal, k["id"], "chat_controls", json.dumps(msg))
            await sanctuary.kv_set(c, seal, k["id"], "chat_controls", json.dumps({**msg,"controls":{"enabled":True}}))
            assert (await sanctuary.kit_focus(c, seal, scope, None, owner))["reader_state"] == {"n":n,"enabled":True}
            snap = {**identity, "state":{"n":n+1}}
            assert (await sanctuary.kit_focus(c, seal, scope, snap, owner))["reader_state"] == {"n":n+1}
            assert await sanctuary.kit_focus(c, seal, scope, snap, Principal("key","reader",frozenset({"read"}))) is None
            for bad in ({**msg, "version":0},{**msg, "controls":{"private":"text"}},{**msg,"slug":"elsewhere"}):
                with pytest.raises(ValueError):
                    await sanctuary.kv_set(c, seal, k["id"], "chat_controls", json.dumps(bad))
            with pytest.raises(ValueError):
                await sanctuary.kit_focus(c, seal, scope, {**snap, "id":-1}, owner)
