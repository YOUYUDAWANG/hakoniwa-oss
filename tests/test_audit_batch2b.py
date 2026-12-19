"""2026-11-19 Batch 2B 旧桌面与经典页物理删除、晴窗单卡带锁定、顶栏收敛与报错防黑话回归测试。"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "hakoniwa" / "static"


def test_legacy_os_and_classic_views_physically_removed():
    views = STATIC / "views"
    for gone in (
        "os.js", "os-wm.js", "os-apps.js", "os-app-domains.js", "os-app-today.js",
        "os-app-projects.js", "os-heart.js", "os-understand.js", "os-dock-motion.js",
        "today.js", "chat.js", "finance.js", "goals.js", "health.js", "people.js",
        "projects.js", "resources.js", "search.js", "life.js", "more.js", "inventory.js",
    ):
        assert not (views / gone).exists(), f"旧文件未删除: {gone}"
    app_js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "./views/os.js" not in app_js
    assert "LEGACY_TO_SPACE" in app_js
    settings_js = (STATIC / "space" / "space-settings.js").read_text(encoding="utf-8")
    assert "#/os" not in settings_js


def test_space_shell_locks_sunlit_offers_desk_patch_and_collapses_secondary_tabs():
    shell = (STATIC / "space" / "space-shell.js").read_text(encoding="utf-8")
    assert "let activeCartridgeId = SINGLE_THEME;" in shell
    assert "launchGroups(onPhone())" in shell and "createLaunchpad(" in shell   # 2026-11-22：二级页签收进启动台，原来的下拉菜单没有了
    assert "offerHerSurface('desk'" in shell
    css = (STATIC / "space" / "space.css").read_text(encoding="utf-8")
    assert ".sp-posture-tab.is-secondary-tab { display: none; }" in css   # 不分宽窄都收着


def test_lib_js_formats_pydantic_detail_array_and_components_css_sane_z_index():
    lib_js = (STATIC / "lib.js").read_text(encoding="utf-8")
    assert "Array.isArray(j.detail)" in lib_js
    assert "UniqueViolation" in lib_js
    comp_css = (STATIC / "ui" / "components.css").read_text(encoding="utf-8")
    assert "2147483000" not in comp_css
