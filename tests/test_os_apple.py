"""桌面形态的苹果化护栏（2026-11-09 起由苹果化线负责）。

回归：窗口原来只有 38–56% 不透明，盖住助手时整个窗口（连文字）再降到 86%，专注窗口里的字压在壁纸上看不清。
窗口里是内容层，要用接近不透明的厚材质；内容本身不许整体变透明。
"""

from __future__ import annotations

import re
from pathlib import Path

from hakoniwa import server

CSS = (Path(server.__file__).parent / "static" / "app.css").read_text(encoding="utf-8")
OS = CSS[CSS.index("★ NIJIKA OS × SPOTLIGHT DYNAMIC ISLAND"):]


def _alpha(rule_head: str) -> float:
    m = re.search(re.escape(rule_head) + r"\s*\{[^}]*?background:\s*rgba\([^)]*?,\s*([0-9.]+)\)", OS)
    assert m, f"找不到 {rule_head} 的背景"
    return float(m.group(1))


def test_windows_use_thick_material():
    assert _alpha('.nijika-os-root:not([data-os-theme="night"]) .os-window') >= 0.9
    assert _alpha('.nijika-os-root[data-os-theme="night"] .os-window') >= 0.9
    assert _alpha('.nijika-os-root[data-os-theme="night"][data-stage-mode="focus"] .os-window.is-stage-focused') >= 0.9


def test_window_content_never_turns_translucent():
    assert not re.search(r"\.os-window\.is-over-character\s*\{[^}]*opacity", OS)


def test_desktop_minimum_font_size_is_11px():
    small = [m.group(0) for m in re.finditer(r"font-size:\s*([0-9.]+)(px|rem)\b", OS)
             if float(m.group(1)) * (16 if m.group(2) == "rem" else 1) < 11]
    assert not small, f"桌面形态有小于 11px 的字：{small[:5]}"


def test_drawer_keeps_list_beside_detail_in_wide_windows():
    brain = (Path(server.__file__).parent / "static" / "views" / "os-brain.js").read_text(encoding="utf-8")
    assert "SPLIT_MIN" in brain and "main.hidden = !split" in brain
    assert '.os-drawer-host.is-drawer-open:not(.is-split) >' in CSS, "宽窗口时不该再隐藏列表"


def test_skin_gallery_only_lists_skins_with_layout_and_preview():
    """回归（2026-11-09）：旧版皮肤枚举只留带预览图的四款；2026-11-23 旧 views/settings.js 已彻底退役删除。"""
    from pathlib import Path
    static = Path(__file__).parent.parent / "hakoniwa" / "static"
    spatial = (static / "spatial.js").read_text(encoding="utf-8")
    assert "export const GALLERY_SKINS = SKIN_ORDER.filter((id) => !['terminal', 'planner', 'macos'].includes(id));" in spatial
    assert not (static / "views" / "settings.js").exists()
    nijika = static / "nijika"
    if nijika.exists():   # 插画在本机是软链/同步目录，有就顺手确认四款都有预览图
        for sid in ("nijika", "starry", "washi", "original"):
            assert (nijika / f"skin_{sid}.webp").exists(), sid


def test_legacy_desktop_music_window_is_removed_and_facade_kept():
    """2026-11-23：彻底删除废弃的旧版经典桌面音乐窗与壁纸伴听组件，只留共享播放门面与顶栏迷你浮层。"""
    from pathlib import Path
    static = Path(__file__).parent.parent / "hakoniwa" / "static"
    music = (static / "views" / "os-music.js").read_text(encoding="utf-8")
    widget = (static / "views" / "os-music-widget.js").read_text(encoding="utf-8")
    css = (static / "os-music.css").read_text(encoding="utf-8")
    assert "buildMusicApp" not in music
    for exported in ("export const musicPlayer", "export const musicAuto", "export const musicSession", "export const coverUrl", "export const mmss"):
        assert exported in music, exported
    assert "buildDesktopMusic" not in widget and "buildFocusMusicOffer" not in widget
    assert "export function buildMusicPopover" in widget
    assert ".os-win-music" not in css and ".om-root" not in css and ".os-desktop-music" not in css
    assert ".os-music-popover" in css and ".om-lyric-line.is-current" in css


def test_chat_window_controls_follow_window_theme():
    """窗口里的 .meta / .hint 跟随窗口变量，保证深色底对比度。"""
    from pathlib import Path
    css = (Path(__file__).parent.parent / "hakoniwa" / "static" / "app.css").read_text(encoding="utf-8")
    assert ".os-window :is(.meta, .hint) { color: var(--muted); }" in css
