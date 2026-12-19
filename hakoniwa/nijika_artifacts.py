"""桥接上传产物的只读回读：稳定编号 → 大小、sha256、按字节分段的内容。

只认 `chat_files.origin` 是 'bridge_upload' 或 'research_artifact' 的行（nijika_bridge.api_bridge_upload 写入时打标）。
用户在聊天里自己发的附件没有标记，这里一律拒绝：它们的取回仍只有 /api/chat/files（owner_only）。

两种标记的区别（不可信回合只认后一种）：
- bridge_upload：桥接的普通上传，包括虹夏自己回复里带的大附件，可能含从私人内容派生的字节；只有 nijika 作用域的取回口读得到。
- research_artifact：上传方在上传时明确声明（?deliver=research_artifact）「这是交给虹夏的研究产物」，服务端才打这个标。
"""
from __future__ import annotations

import base64
import hashlib
from typing import Any

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import blobstore, http_core
from .auth import NIJIKA_SCOPE_HINT, Principal, can_nijika

BRIDGE_ORIGIN = "bridge_upload"
RESEARCH_ORIGIN = "research_artifact"   # 明确交付给虹夏的研究产物；2026-12-06 起不可信回合只能读这一种
READABLE_ORIGINS = (BRIDGE_ORIGIN, RESEARCH_ORIGIN)
MAX_HTTP_RANGE = 4 * 1024 * 1024    # 一次最多取 4 MiB；64 MB 的文件分段取完再核总 sha256
DEFAULT_TOOL_WINDOW = 4096          # 工具返回内联上限 12000 字符，base64 后 6000 字节约 8000 字符
MAX_TOOL_WINDOW = 6000


class ArtifactNotReadable(PermissionError):
    """文件存在但不是桥接上传的产物。"""


def upload_origin(deliver: str | None) -> str:
    """桥接上传的标记由服务端按上传方的明确声明定（?deliver=research_artifact）；文件名和字节定不了它。"""
    deliver = (deliver or "").strip()
    if deliver not in ("", RESEARCH_ORIGIN):
        raise ValueError("deliver 只能省略或写 research_artifact")
    return RESEARCH_ORIGIN if deliver else BRIDGE_ORIGIN


async def readable_in_untrusted_turn(conn: Any, file_id: str) -> bool:
    """上传时明确声明为研究产物（origin=research_artifact）的音频：只含音频字节和哈希，不含用户私数据，所以外部 agent 发起的
    （trusted_input=False）回合也能读。规则只看文件自己的服务端标记，不看这一回合是谁发起的，所以定时唤醒等后续合法唤醒照样取得回。
    其它文件（用户聊天附件、封存原文、普通桥接上传包括虹夏自己回复里的音频、非音频文件）仍走 recall 原来的可信回合闸。"""
    fid = (file_id or "").strip().removeprefix("chat_file:")
    if not fid:
        return False
    row = await conn.fetchrow("SELECT origin, mime FROM chat_files WHERE id=$1", fid)
    return row is not None and row["origin"] == RESEARCH_ORIGIN and str(row["mime"]).startswith("audio/")


def _ref(fid: str) -> str:
    return f"chat_file:{fid}"


async def _load(conn: Any, sealer: Any, fid: str, blob_dir: str | None) -> tuple[dict[str, Any], bytes] | None:
    row = await conn.fetchrow("SELECT name, mime, size, data, blob_key, origin, sha256, uploaded_by FROM chat_files WHERE id=$1", fid)
    if row is None:
        return None
    if row["origin"] not in READABLE_ORIGINS:
        raise ArtifactNotReadable("403 该文件不是桥接上传的产物，不能读取")
    raw = await blobstore.read_chat_file(row, sealer=sealer, blob_dir=blob_dir)
    if raw is None:
        return None
    actual = hashlib.sha256(raw).hexdigest()
    meta = {
        "ref": _ref(fid), "name": sealer.open(row["name"]), "mime": row["mime"], "size": len(raw),
        "sha256": actual, "stored_sha256": row["sha256"], "sha256_match": row["sha256"] == actual,
        "origin": row["origin"], "uploaded_by": row["uploaded_by"],
    }
    return meta, raw


def _window(size: int, start: int, end: int | None, cap: int, default: int) -> tuple[int, int]:
    start = min(size, max(0, start))
    stop = start + default if end is None else end
    return start, max(start, min(size, stop, start + cap))


async def segment(conn: Any, sealer: Any, file_id: str, start: int, end: int | None, *, blob_dir: str | None = None) -> dict[str, Any]:
    """file_segment 的音视频分支：seg_start/seg_end 是字节位置，内容 base64。"""
    try:
        got = await _load(conn, sealer, file_id, blob_dir)
    except blobstore.BlobError:
        return {"ok": False, "error": "unavailable"}
    if got is None:
        return {"ok": False, "error": "missing_source"}
    meta, raw = got
    a, b = _window(len(raw), start, end, MAX_TOOL_WINDOW, DEFAULT_TOOL_WINDOW)
    chunk = raw[a:b]
    return {**meta, "ok": True, "start": a, "end": b, "bytes_b64": base64.b64encode(chunk).decode(),
            "range_sha256": hashlib.sha256(chunk).hexdigest(), "trust": meta.get("origin") or BRIDGE_ORIGIN}


def unavailable_response() -> Response:
    # WebKit 直接打开附件时会把未标字符集的 JSON 当西文页面显示。
    response = http_core._json(503, {"error": "unavailable", "detail": blobstore.CHAT_FILE_UNAVAILABLE})
    response.headers["Content-Type"] = "application/json; charset=utf-8"
    return response


async def _load_or_response(request: Request) -> tuple[dict[str, Any], bytes] | Response:
    st = http_core.state
    try:
        async with st.pool.acquire() as conn:
            got = await _load(conn, st.sealer, request.path_params["file_id"], getattr(getattr(st, "settings", None), "blob_dir", None))
    except blobstore.BlobError:
        return unavailable_response()
    except ArtifactNotReadable as exc:
        return http_core._json(403, {"error": "forbidden", "detail": str(exc)})
    return got if got is not None else http_core._json(404, {"error": "not_found", "detail": "没有这个产物"})


async def api_artifact(request: Request, who: Principal) -> Response:
    """GET /api/nijika/artifacts/{id}：大小、sha256 等信息（不含内容）。"""
    got = await _load_or_response(request)
    return got if isinstance(got, Response) else http_core._json(200, {"ok": True, **got[0]})


async def api_artifact_bytes(request: Request, who: Principal) -> Response:
    """GET /api/nijika/artifacts/{id}/bytes?offset=&length=：原始字节的一段（最多 4 MiB），头里带整份 sha256 和这一段的 sha256。"""
    try:
        offset = int(request.query_params.get("offset", "0"))
        length = int(request.query_params.get("length", str(MAX_HTTP_RANGE)))
    except ValueError:
        return http_core._json(400, {"error": "invalid", "detail": "offset 和 length 要是整数"})
    got = await _load_or_response(request)
    if isinstance(got, Response):
        return got
    meta, raw = got
    a, b = _window(len(raw), offset, None if length <= 0 else offset + length, MAX_HTTP_RANGE, MAX_HTTP_RANGE)
    chunk = raw[a:b]
    return Response(chunk, media_type="application/octet-stream", headers={
        "X-Artifact-Size": str(len(raw)), "X-Artifact-SHA256": meta["sha256"],
        "X-Range-Start": str(a), "X-Range-End": str(b), "X-Range-SHA256": hashlib.sha256(chunk).hexdigest(),
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
    })


def routes() -> list[Route]:
    guard = http_core.api(("nijika", "read"), audit_writes=False, allow=can_nijika, allow_hint=NIJIKA_SCOPE_HINT)
    return [
        Route("/api/nijika/artifacts/{file_id}", guard(api_artifact), methods=["GET"]),
        Route("/api/nijika/artifacts/{file_id}/bytes", guard(api_artifact_bytes), methods=["GET"]),
    ]
