"""主页手头工具组件库：规格校验、desk 门禁、原生渲染入口。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from hakoniwa import desk_kit, sanctuary
from hakoniwa.creation_style import CREATION_STYLE_GUIDE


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
    mount = desk[desk.index("const kitItems") : desk.index("if (disposed) return")]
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
