"""Mac 外壳的原生看图在网页这边的代理：对外壳层和助手的看图会话，它和网页版看图是同一套接口。"""
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPACE = ROOT / "hakoniwa" / "static" / "space"


def test_proxy_keeps_snapshot_revision_commands_and_wallpaper():
    r = subprocess.run(["node", str(Path(__file__).parent / "gallery_native_proxy_check.mjs")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr


def test_gallery_view_hands_over_to_native_shell_only_when_it_is_on():
    picker = (SPACE / "wallpaper-picker.js").read_text(encoding="utf-8")
    # 外壳带原生看图且开着：整页看图换成代理；否则网页版照旧
    assert "if (nativeGalleryOn()) {" in picker
    assert "return createNativeGalleryProxy({" in picker
    # 挂壁纸走和网页版同一个回调，站内静态图才记进本机
    assert "rememberWallpaper" in picker and "WALLPAPER_KEY" in picker
    # 代理和网页版对外是同一套接口
    proxy = (SPACE / "gallery-native-proxy.js").read_text(encoding="utf-8")
    for name in ("root", "snapshot", "command", "holdingDraft", "invalidate", "reveal", "hasBackLayer", "dismissBackLayer", "hushForConverse", "destroy"):
        assert name in proxy, name
