"""工具链给人看的人话标签：原名 / 假 label / 空摘要都不应露到聊天里。"""

from __future__ import annotations

from hakoniwa.nijika_bridge import resolve_tool_label


def test_resolve_maps_hermes_computer_tools():
    assert resolve_tool_label("browser_exec") == "在页面上点按"
    assert resolve_tool_label("vision_analyze") == "看图"
    assert resolve_tool_label("terminal") == "在终端里查"
    assert resolve_tool_label("search_files") == "搜文件"
    assert resolve_tool_label("skills_list") == "翻技能清单"


def test_resolve_ignores_jargon_explicit_label():
    # Hermes 常把工具原名塞进 label；必须映射，不能原样返回
    assert resolve_tool_label("browser_exec", "browser_exec") == "在页面上点按"
    assert resolve_tool_label("vision_analyze", "vision_analyze") == "看图"
    assert resolve_tool_label("mcp__alife__list_resources", "mcp__alife__list_resources") == "查箱庭资源"


def test_resolve_keeps_human_explicit_label():
    assert resolve_tool_label("unknown_tool", "翻了翻桌面") == "翻了翻桌面"
    assert resolve_tool_label("协调执行手派单", "协调执行手派单") == "派执行手去办"
