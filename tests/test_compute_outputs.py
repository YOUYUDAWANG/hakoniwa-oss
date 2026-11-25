"""算力手的结果文件给到浏览器：能直接看的直接看，别的只给下载，地址跑不出结果目录。"""

from __future__ import annotations

import httpx
import pytest
from starlette.applications import Starlette
from starlette.routing import Route

from hakoniwa import compute_outputs as co


def test_names_are_made_address_safe():
    assert co.safe_name("loop 0001(final).mp4") == "loop_0001_final_.mp4"
    assert co.safe_name("../../etc/passwd") == "passwd"
    assert co.safe_name("...") == "file"
    assert co.output_url("dispatch-9-abc", "a_b.mp4") == "/api/compute/outputs/dispatch-9-abc/a_b.mp4"


def test_resolve_stays_inside_the_outputs_dir(tmp_path):
    root = tmp_path / "outputs"
    (root / "run1").mkdir(parents=True)
    (root / "run1" / "a.mp4").write_bytes(b"v")
    (tmp_path / "secret.txt").write_text("x")
    (root / "run1" / "link.txt").symlink_to(tmp_path / "secret.txt")
    assert co.resolve(root, "run1", "a.mp4") == (root / "run1" / "a.mp4").resolve()
    for run, name in [("run1", "nope.mp4"), ("..", "secret.txt"), ("run1", "../a.mp4"), ("run1/x", "a.mp4"),
                      ("run1", "link.txt"), ("", "a.mp4"), ("run1", ".hidden")]:
        assert co.resolve(root, run, name) is None, (run, name)


@pytest.mark.asyncio
async def test_media_opens_inline_and_everything_else_downloads(tmp_path, monkeypatch):
    root = tmp_path / "outputs"
    (root / "run1").mkdir(parents=True)
    (root / "run1" / "clip.mp4").write_bytes(bytes(range(256)) * 8)
    (root / "run1" / "page.html").write_text("<script>alert(1)</script>")
    monkeypatch.setattr(co, "outputs_root", lambda: root)
    app = Starlette(routes=[Route("/api/compute/outputs/{run}/{name}", co.api_output, methods=["GET", "HEAD"])])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
        r = await c.get("/api/compute/outputs/run1/clip.mp4")
        assert r.status_code == 200 and r.headers["content-type"] == "video/mp4" and len(r.content) == 2048
        assert r.headers["content-disposition"].startswith("inline") and r.headers["x-content-type-options"] == "nosniff"
        part = await c.get("/api/compute/outputs/run1/clip.mp4", headers={"Range": "bytes=0-99"})     # 视频拖进度靠这个
        assert part.status_code == 206 and len(part.content) == 100
        r = await c.get("/api/compute/outputs/run1/page.html")      # 工作流写出来的 html 不能以本站的身份打开
        assert r.headers["content-type"] == "application/octet-stream" and r.headers["content-disposition"].startswith("attachment")
        assert (await c.get("/api/compute/outputs/run1/nope.mp4")).status_code == 404
        assert (await c.get("/api/compute/outputs/run1/..%2F..%2Fsecret")).status_code == 404


def test_list_gives_viewable_files_newest_first_with_sizes(tmp_path):
    import os
    import struct
    import zlib
    root = tmp_path / "outputs"
    (root / "run-a").mkdir(parents=True)
    (root / "run-b").mkdir()

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 320, 180, 8, 2, 0, 0, 0)) + chunk(b"IEND", b"")
    (root / "run-a" / "frame.png").write_bytes(png)

    def box(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", 8 + len(body)) + kind + body
    tkhd = box(b"tkhd", b"\x00" * 76 + struct.pack(">II", 608 << 16, 1056 << 16))
    sound = box(b"tkhd", b"\x00" * 76 + struct.pack(">II", 0, 0))
    mp4 = box(b"ftyp", b"isom\x00\x00\x02\x00") + box(b"mdat", b"\x00" * 64) + box(b"moov", box(b"trak", sound) + box(b"trak", tkhd))
    (root / "run-b" / "clip.mp4").write_bytes(mp4)
    (root / "run-b" / "notes.html").write_text("x")          # 不能直接看的不列
    (root / "run-b" / "broken.png").write_bytes(b"not a png")  # 读不出尺寸的照样列，尺寸留空
    os.utime(root / "run-a" / "frame.png", (1_700_000_000, 1_700_000_000))
    os.utime(root / "run-b" / "broken.png", (1_700_000_100, 1_700_000_100))
    os.utime(root / "run-b" / "clip.mp4", (1_700_000_200, 1_700_000_200))

    files = co.list_outputs(root)
    assert [(f["name"], f["kind"], f["width"], f["height"]) for f in files] == [
        ("clip.mp4", "video", 608, 1056), ("broken.png", "image", None, None), ("frame.png", "image", 320, 180)]
    assert files[0]["url"] == "/api/compute/outputs/run-b/clip.mp4" and files[0]["bytes"] == len(mp4)
    assert co.list_outputs(tmp_path / "nowhere") == []


def test_gallery_page_has_a_column_for_these_files():
    """看图页「我的图」里有一类列的就是这里的结果（2026-11-18 加）；视频能在格子里露第一帧、点开播。"""
    from pathlib import Path
    space = Path(__file__).resolve().parent.parent / "hakoniwa" / "static" / "space"
    picker = (space / "wallpaper-picker.js").read_text(encoding="utf-8")
    css = (space / "space-gallery.css").read_text(encoding="utf-8")
    assert "{ id: RENDER_CAT, label: 'Colab' }" in picker and "api('/api/compute/outputs')" in picker
    assert "tileVideo(item.src)" in picker and "viewerVideo.src = item.src" in picker
    assert "stopVideo();" in picker                       # 关掉大图、换到图片时要停
    assert "item.kind === 'render'" in picker             # 只看：不挂背景、不删
    assert ".sp-gal-viewer-video" in css and "video.sp-wall-video" in css
