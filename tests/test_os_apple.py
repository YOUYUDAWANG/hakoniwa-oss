"""旧桌面退役后保留的共享音乐门面与无残留护栏（2026-11-27）。"""

from __future__ import annotations

from pathlib import Path


def test_legacy_desktop_music_window_is_removed_and_facade_kept():
    """彻底删除废弃的旧版经典桌面窗口与 spatial.js，只留共享播放门面与顶栏迷你浮层。"""
    static = Path(__file__).parent.parent / "hakoniwa" / "static"
    assert not (static / "spatial.js").exists()
    assert not (static / "views" / "settings.js").exists()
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
