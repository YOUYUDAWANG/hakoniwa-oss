"""箱庭新空间浅色 UI 模式与外观切换回归测试（2026-11-26）。"""

from __future__ import annotations

import subprocess
from pathlib import Path

TESTS = Path(__file__).resolve().parent
STATIC = TESTS.parent / "hakoniwa" / "static"


def test_space_appearance_module_and_fouc_guard_wired():
    """首屏 index.html 同步读取 hk.space.appearance 防闪屏，外壳与设置共用同一状态源。"""
    index_html = (STATIC / "index.html").read_text(encoding="utf-8")
    appearance_js = (STATIC / "space" / "space-appearance.js").read_text(encoding="utf-8")
    shell_js = (STATIC / "space" / "space-shell.js").read_text(encoding="utf-8")
    settings_js = (STATIC / "space" / "space-settings.js").read_text(encoding="utf-8")

    assert "hk.space.appearance" in index_html
    assert "spaceAppearance" in index_html
    assert "export function toggleSpaceAppearance" in appearance_js
    assert "sp-appearance-btn" in appearance_js
    assert "data-light-stage" in appearance_js
    assert "createSpaceAppearanceChrome" in shell_js
    assert "data-appearance-opt" in settings_js


def test_space_light_appearance_browser_behavior():
    """真浏览器验证顶栏切换、暖纸纯底对比度、沉浸影音保留画境底、跟随系统与窄屏零溢出。"""
    r = subprocess.run(
        ["node", str(TESTS / "space_light_appearance_behavior.mjs")],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]
