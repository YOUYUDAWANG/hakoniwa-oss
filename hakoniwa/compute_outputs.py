"""算力手跑出来的结果文件：让本人在浏览器里直接打开（GET /api/compute/outputs/<派活事件号>/<文件名>），
看图页也有一栏把它们列出来（GET /api/compute/outputs）。

结果存在本机磁盘上、启动器目录的 outputs/<派活事件号>/ 里（hands.run_comfy_workflow 存的），不进数据库：
一段视频可能上百 MB。交回的报告里带的就是这里的地址，转给本人时原样带上，点开就能看。

- 只有本人（网页登录）能取，和对话里的文件一样。
- 图片、视频、音频在浏览器里直接看，视频能拖进度；别的后缀一律按下载给，并且不让浏览器自己猜类型：
  结果文件是工作流写出来的，不能让一个 html 以本站的身份打开。
- 事件号和文件名只认字母、数字、点、下划线、短横线（存的时候就改成这样），不认路径。
"""

from __future__ import annotations

import re
import struct
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

INLINE_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".flac": "audio/flac",
}
_SAFE_PART = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$")
LIST_MAX = 300
_HEAD_BYTES = 256 * 1024      # 读尺寸最多看文件头这么多


def outputs_root() -> Path:
    from . import hands
    return hands.colab_outputs_dir()


def safe_name(raw: str) -> str:
    """工作流起的文件名可能带空格、括号、中文：存的时候改成地址里能直接用的。"""
    name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(str(raw)).name).lstrip("._-")[:160]
    return name or "file"


def run_dir_name(run_id: str) -> str:
    return safe_name(run_id)[:80]


def output_url(run: str, name: str) -> str:
    return f"/api/compute/outputs/{quote(run)}/{quote(name)}"


def resolve(root: Path, run: str, name: str) -> Path | None:
    """地址里的两段 → 磁盘上的文件。形状不对、不存在、跑到 root 外面的都是 None。"""
    if not (_SAFE_PART.match(run or "") and _SAFE_PART.match(name or "")) or ".." in run or ".." in name:
        return None
    path = root / run / name
    try:
        real = path.resolve(strict=True)
        real.relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    return real if real.is_file() else None


def file_response(path: Path) -> Response:
    mime = INLINE_TYPES.get(path.suffix.lower())
    return FileResponse(
        path, media_type=mime or "application/octet-stream", filename=path.name,
        content_disposition_type="inline" if mime else "attachment",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=3600"},
    )


def _image_size(head: bytes) -> tuple[int, int] | None:
    """png / gif / jpeg / webp 的宽高，只看文件头。认不出就是 None。"""
    try:
        if head[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">II", head[16:24])
        if head[:6] in (b"GIF87a", b"GIF89a"):
            return struct.unpack("<HH", head[6:10])
        if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            if head[12:16] == b"VP8X":
                return int.from_bytes(head[24:27], "little") + 1, int.from_bytes(head[27:30], "little") + 1
            if head[12:16] == b"VP8 ":
                w, h = struct.unpack("<HH", head[26:30])
                return w & 0x3FFF, h & 0x3FFF
            if head[12:16] == b"VP8L":
                b = int.from_bytes(head[21:25], "little")
                return (b & 0x3FFF) + 1, ((b >> 14) & 0x3FFF) + 1
        if head[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < len(head):
                if head[i] != 0xFF:
                    i += 1
                    continue
                marker = head[i + 1]
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    h, w = struct.unpack(">HH", head[i + 5:i + 9])
                    return w, h
                i += 2 + int.from_bytes(head[i + 2:i + 4], "big")
    except (struct.error, IndexError):
        return None
    return None


def _mp4_size(path: Path) -> tuple[int, int] | None:
    """mp4 / mov 画面的宽高：顺着 moov → trak → tkhd 找第一条有画面的轨。只挪读位置，不把整段视频读进来。"""
    try:
        with open(path, "rb") as fh:
            def boxes(start: int, end: int):
                pos = start
                while pos + 8 <= end:
                    fh.seek(pos)
                    size, kind = struct.unpack(">I4s", fh.read(8))
                    head = 8
                    if size == 1:
                        size = struct.unpack(">Q", fh.read(8))[0]
                        head = 16
                    elif size == 0:
                        size = end - pos
                    if size < head:
                        return
                    yield kind, pos + head, pos + size
                    pos += size
            total = path.stat().st_size
            for kind, a, b in boxes(0, total):
                if kind != b"moov":
                    continue
                for k2, a2, b2 in boxes(a, b):
                    if k2 != b"trak":
                        continue
                    for k3, a3, b3 in boxes(a2, b2):
                        if k3 != b"tkhd":
                            continue
                        fh.seek(b3 - 8)
                        w, h = struct.unpack(">II", fh.read(8))
                        if w >> 16 and h >> 16:      # 16.16 定点数；声音轨是 0
                            return w >> 16, h >> 16
    except (OSError, struct.error):
        return None
    return None


def _kind(suffix: str) -> str:
    return INLINE_TYPES.get(suffix, "").split("/")[0]


def list_outputs(root: Path, limit: int = LIST_MAX) -> list[dict[str, Any]]:
    """结果目录里能直接看的文件（图片、视频、音频），新的在前。尺寸读得出就带上，瀑布流按原比例排。"""
    found: list[tuple[float, Path]] = []
    try:
        runs = [d for d in root.iterdir() if d.is_dir() and _SAFE_PART.match(d.name)]
    except OSError:
        return []
    for run in runs:
        try:
            for f in run.iterdir():
                if f.is_file() and not f.is_symlink() and _SAFE_PART.match(f.name) and f.suffix.lower() in INLINE_TYPES:
                    found.append((f.stat().st_mtime, f))
        except OSError:
            continue
    found.sort(key=lambda x: x[0], reverse=True)
    out: list[dict[str, Any]] = []
    for mtime, f in found[:limit]:
        kind = _kind(f.suffix.lower())
        size = None
        if kind == "image":
            try:
                with open(f, "rb") as fh:
                    size = _image_size(fh.read(_HEAD_BYTES))
            except OSError:
                size = None
        elif kind == "video" and f.suffix.lower() in (".mp4", ".mov"):
            size = _mp4_size(f)
        out.append({
            "run": f.parent.name, "name": f.name, "kind": kind, "url": output_url(f.parent.name, f.name),
            "bytes": f.stat().st_size, "at": datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat(),
            "width": size[0] if size else None, "height": size[1] if size else None,
        })
    return out


async def api_list(request: Request, who: Any = None) -> Response:
    return JSONResponse({"files": list_outputs(outputs_root())})


async def api_output(request: Request, who: Any = None) -> Response:
    path = resolve(outputs_root(), request.path_params["run"], request.path_params["name"])
    if path is None:
        return JSONResponse({"error": "not_found", "detail": "没有这个结果文件"}, status_code=404)
    return file_response(path)


def routes() -> list[Route]:
    from . import http_core
    guard = http_core.api("sealed", owner_only=True)
    return [
        Route("/api/compute/outputs", guard(api_list), methods=["GET"]),
        Route("/api/compute/outputs/{run}/{name}", guard(api_output), methods=["GET", "HEAD"]),
    ]
