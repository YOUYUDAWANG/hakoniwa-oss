"""虹夏自己画图（2026-11-15）。

设计约定：「我原本是想要为了实现我的愿景 尽可能给她权限」，看过方案后答「接成工具」。
以下是 agent 定的做法，可以改：
- 走箱庭已经存着的模型网关和钥匙（设置里的生图模型），钥匙只在服务端，她拿不到，也不会进她派出去的手里。
- 画好先存进 nijika_drawings，不直接换壁纸；想挂时用 mount 挂，挂法和 generate_wallpaper 一样（上一张可以回退）。
- 生图背后是订阅账号，自动大量画可能连累账号，所以一天最多 DAILY_LIMIT 张（东京时间算天）。
"""

from __future__ import annotations

import asyncio
import io
import logging
from typing import Any

import asyncpg
from PIL import Image
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import atelier, blobstore, gallery_runtime_adapter, space_wallpaper, viewer
from .auth import NIJIKA_SCOPE_HINT, Principal, can_nijika
from .seal import Sealer

log = logging.getLogger("hakoniwa.nijika_drawings")
_BG_MIRROR_TASKS: set[asyncio.Task[Any]] = set()

DAILY_LIMIT = 200
DEFAULT_SIZE = "1536x1024"
PROMPT_MAX = 4000
NOTE_MAX = 500
LIST_MAX = 30

_TODAY_START = "date_trunc('day', now() AT TIME ZONE 'Asia/Tokyo') AT TIME ZONE 'Asia/Tokyo'"


def image_url(drawing_id: int) -> str:
    return f"/api/nijika/drawings/{int(drawing_id)}/image"


def shrink_if_needed(raw: bytes) -> bytes:
    """网关回来的 PNG 偶尔超过 4MB：转成 WebP 再存。没超就原样。"""
    if len(raw) <= space_wallpaper.MAX_BYTES:
        return raw
    try:
        with Image.open(io.BytesIO(raw)) as im:
            im.load()
            rgb = im.convert("RGB")
    except Exception as exc:
        raise space_wallpaper.WallpaperError("这张图读不出来") from exc
    for quality in (90, 80, 70):
        buf = io.BytesIO()
        rgb.save(buf, format="WEBP", quality=quality, method=4)
        if buf.tell() <= space_wallpaper.MAX_BYTES:
            return buf.getvalue()
    raise space_wallpaper.WallpaperError("图片要在 4MB 以内", status=413)


async def drawn_today(conn: asyncpg.Connection) -> int:
    return int(await conn.fetchval(f"SELECT count(*) FROM nijika_drawings WHERE created_at >= {_TODAY_START}") or 0)


def _row_out(row: Any, sealer: Sealer) -> dict[str, Any]:
    url = image_url(row["id"])
    return {
        "id": int(row["id"]),
        "url": url,
        "markdown": f"![图片]({url})",
        "prompt": sealer.open(row["prompt"]) if row["prompt"] else "",
        "note": sealer.open(row["note"]) if row["note"] else "",
        "model": row["model"] or "",
        "size": row["size"] or "",
        "content_type": row["content_type"],
        "bytes": int(row["nbytes"] or 0),
        "created_at": row["created_at"].isoformat(),
        "mounted_at": row["mounted_at"].isoformat() if row["mounted_at"] else None,
        "atelier_image_id": int(row["atelier_image_id"]) if row.get("atelier_image_id") else None,
    }


async def _mirror_drawing_bg(
    st: Any,
    *,
    drawing_id: int,
    raw: bytes,
    mime: str,
    title: str,
    who: str,
) -> None:
    """异步镜像画作到谷歌相册（经 gallery_runtime_adapter 双模调用），不阻塞对话热路径。"""
    try:
        await gallery_runtime_adapter.mirror_drawing(
            None,
            st,
            drawing_id=drawing_id,
            raw=raw,
            mime=mime,
            title=title,
            who=who,
        )
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        log.debug("background gphotos mirror_drawing failed drawing_id=%s", drawing_id, exc_info=True)


async def draw(
    st: Any,
    *,
    prompt: str,
    size: str = DEFAULT_SIZE,
    note: str = "",
    model_hint: str = "",
    actor: str,
) -> dict[str, Any]:
    """画一张存起来，不换壁纸。网关、钥匙和模型都用设置里存的。"""
    from .brain.llm import load_config

    text = str(prompt or "").strip()
    if not text:
        return {"ok": False, "error": "需要一段画面描述（prompt）"}
    chosen_size = str(size or "").strip() or DEFAULT_SIZE
    async with st.pool.acquire() as conn:
        cfg = await load_config(conn, st.sealer)
        used = await drawn_today(conn)
    if used >= DAILY_LIMIT:
        return {"ok": False, "error": f"今天已经画了 {used} 张，到每天 {DAILY_LIMIT} 张的上限了，明天再画", "today": used, "daily_limit": DAILY_LIMIT}
    model = space_wallpaper.resolve_image_model(cfg.model_image, {"model": model_hint} if model_hint else None)
    if not model:
        return {"ok": False, "error": "请先在设置里选生图模型"}
    if not cfg.base_url or not cfg.api_key:
        return {"ok": False, "error": "请先在设置里保存模型网关"}
    try:
        raw, used_size = await space_wallpaper.fetch_generated_image(
            purpose="image.nijika",
            base_url=cfg.base_url,
            api_key=cfg.api_key,
            model=model,
            prompt=text[:PROMPT_MAX],
            size=chosen_size,
            transport=getattr(st, "llm_transport", None),
        )
        raw = shrink_if_needed(raw)
        mime = space_wallpaper.validate_image(raw)
    except space_wallpaper.WallpaperError as exc:
        return {"ok": False, "error": space_wallpaper._redact(str(exc), cfg.api_key)}
    blob_dir = getattr(getattr(st, "settings", None), "blob_dir", None)
    bkey = await blobstore.put_async(raw, "nijika_drawings", sealer=st.sealer, blob_dir=blob_dir)
    has_gphotos = False
    async with st.pool.acquire() as conn:
        row = await conn.fetchrow(
            """INSERT INTO nijika_drawings (prompt, note, model, size, content_type, image, blob_key, nbytes, created_by)
               VALUES ($1, $2, $3, $4, $5, NULL, $6, $7, $8)
               RETURNING id, prompt, note, model, size, content_type,
                         COALESCE(NULLIF(nbytes, 0), octet_length(image), 0) AS nbytes, created_at, mounted_at""",
            st.sealer.seal(text[:PROMPT_MAX]),
            st.sealer.seal(str(note or "").strip()[:NOTE_MAX]) if str(note or "").strip() else "",
            model,
            used_size,
            mime,
            bkey,
            len(raw),
            actor[:200],
        )
        has_gphotos = await gallery_runtime_adapter.is_gphotos_connected(conn, st=st)
    out = _row_out(row, st.sealer)
    out.update({"ok": True, "today": used + 1, "daily_limit": DAILY_LIMIT})
    # 2026-11-16 画桌阶段 3：她画的也并进画桌（用户四项里定的「虹夏的画并进画桌」，ref）。并不进去不影响这次画画的结果。
    try:
        async with st.pool.acquire() as conn:
            linked = await atelier.link_drawing(conn, st.sealer, int(row["id"]))
        if linked:
            out["atelier_image_id"] = linked
    except Exception:  # noqa: BLE001
        pass
    # 连了谷歌相册就在后台异步镜像一份；失败不影响画画结果，不再把 3MB 上传阻塞在对话回合里。
    if has_gphotos:
        try:
            task = asyncio.create_task(
                _mirror_drawing_bg(
                    st, drawing_id=int(row["id"]), raw=raw, mime=mime, title=text[:120], who=actor,
                )
            )
            _BG_MIRROR_TASKS.add(task)
            task.add_done_callback(_BG_MIRROR_TASKS.discard)
        except RuntimeError:
            pass
    return out


async def recent(conn: asyncpg.Connection, sealer: Sealer, limit: int = 12) -> dict[str, Any]:
    n = max(1, min(int(limit or 12), LIST_MAX))
    rows = await conn.fetch(
        """SELECT id, prompt, note, model, size, content_type, atelier_image_id,
                  COALESCE(NULLIF(nbytes, 0), octet_length(image), 0) AS nbytes, created_at, mounted_at
             FROM nijika_drawings ORDER BY id DESC LIMIT $1""",
        n,
    )
    used = await drawn_today(conn)
    return {"ok": True, "drawings": [_row_out(r, sealer) for r in rows], "today": used, "daily_limit": DAILY_LIMIT}


async def read_image_bytes(
    row: Any,
    sealer: Sealer,
    *,
    blob_dir: str | None = None,
    conn: asyncpg.Connection | None = None,
    state: Any = None,
) -> bytes | None:
    raw = await blobstore.read_or_fallback(
        row.get("blob_key"), row.get("image"), "nijika_drawings", sealer=sealer, blob_dir=blob_dir
    )
    if raw is not None:
        return raw
    aid = row.get("atelier_image_id")
    if aid and conn is not None:
        got = await atelier.image_bytes(conn, int(aid), state=state, sealer=sealer, blob_dir=blob_dir)
        if got is not None:
            return got[0]
    return None


async def mount(conn: asyncpg.Connection, sealer: Sealer, *, drawing_id: int = 0, actor: str, blob_dir: str | None = None) -> dict[str, Any]:
    """把一张画挂成新空间壁纸。没给编号时挂最新那张。"""
    if drawing_id:
        row = await conn.fetchrow("SELECT id, image, blob_key, atelier_image_id FROM nijika_drawings WHERE id = $1", int(drawing_id))
    else:
        row = await conn.fetchrow("SELECT id, image, blob_key, atelier_image_id FROM nijika_drawings ORDER BY id DESC LIMIT 1")
    if row is None:
        return {"ok": False, "error": "没有这张画" if drawing_id else "还没有画过"}
    raw = await read_image_bytes(dict(row), sealer, blob_dir=blob_dir, conn=conn)
    if not raw:
        return {"ok": False, "error": "这张画的内容暂时读不出来"}
    try:
        hung = await space_wallpaper.put_image(conn, shrink_if_needed(raw), actor=actor, sealer=sealer, blob_dir=blob_dir)
    except space_wallpaper.WallpaperError as exc:
        return {"ok": False, "error": str(exc)}
    await conn.execute("UPDATE nijika_drawings SET mounted_at = now() WHERE id = $1", row["id"])
    hung.update({"drawing_id": int(row["id"]), "drawing_url": image_url(row["id"])})
    return hung


async def delete_drawing(conn: asyncpg.Connection, drawing_id: int, *, state: Any = None) -> dict[str, Any]:
    """永久删除一张虹夏画作；若已并入画桌则联动彻底删除画桌成图及谷歌相册「箱庭」专辑项。"""
    did = int(drawing_id)
    row = await conn.fetchrow("SELECT id, blob_key, atelier_image_id FROM nijika_drawings WHERE id = $1", did)
    if row is None:
        return {"ok": False, "error": "没有这张画"}
    if row["atelier_image_id"]:
        try:
            out = await atelier.delete_result_image(conn, int(row["atelier_image_id"]), state=state)
            return {**out, "drawing_id": did}
        except atelier.AtelierError as exc:
            return {"ok": False, "error": str(exc)}
    bkey = str(row["blob_key"] or "")
    async with conn.transaction():
        await gallery_runtime_adapter.clear_trash_entry(conn, kind="draw", local_key=str(did), st=state)
        await conn.execute("DELETE FROM nijika_drawings WHERE id = $1", did)
    if bkey:
        blob_dir = getattr(getattr(state, "settings", None), "blob_dir", None)
        try:
            still_used = await conn.fetchval("SELECT 1 FROM nijika_drawings WHERE blob_key = $1 LIMIT 1", bkey)
            if not still_used:
                p = blobstore.blob_path(bkey, "nijika_drawings", blob_dir=blob_dir)
                if p.exists():
                    p.unlink(missing_ok=True)
        except OSError:
            log.debug("nijika_drawings: 清理本地 blob %s 跳过", bkey, exc_info=True)
    gp_res: dict[str, Any] = {"purged": 0, "gphotos_removed": False, "gphotos_note": ""}
    if state is not None and getattr(state, "sealer", None) is not None:
        gp_res = await gallery_runtime_adapter.purge_media(
            conn,
            state,
            kind_keys=[("drawing", str(did))],
        )
    return {
        "ok": True,
        "drawing_id": did,
        "deleted": True,
        "gphotos_removed": bool(gp_res.get("gphotos_removed")),
        "gphotos_note": str(gp_res.get("gphotos_note") or ""),
    }


async def stage_drawing_op(st: Any, who: Principal, *, op: str, prompt: str, size: str, note: str,
                           drawing_id: int, tokens: dict[str, Any] | None) -> dict[str, Any]:
    """hakoniwa_nijika_stage 的 draw / drawings / mount_drawing 三个 op（多版本改图、参考图生图统一走 hakoniwa_atelier）。"""
    if not can_nijika(who):
        raise PermissionError(f"403 {NIJIKA_SCOPE_HINT}")
    bag = tokens if isinstance(tokens, dict) else {}
    kind = (op or "").strip().lower()
    if kind == "draw":
        # 和 generate_wallpaper 同一套：顶层没写 prompt 时，prompt 和 size 都从 tokens 读
        text, chosen = space_wallpaper.resolve_wallpaper_args(prompt=prompt, size=size or DEFAULT_SIZE, tokens=bag)
        return await draw(st, prompt=text, size=chosen, note=note, model_hint=str(bag.get("model") or ""), actor=who.actor)
    async with st.pool.acquire() as conn:
        if kind == "drawings":
            return await recent(conn, st.sealer, int(bag.get("limit") or 12))
        return await mount(conn, st.sealer, drawing_id=int(drawing_id or bag.get("drawing_id") or 0), actor=who.actor)


DRAWING_OPS = frozenset({"draw", "drawings", "mount_drawing"})

_IMAGE_HEADERS = {"Cache-Control": "private, max-age=86400", "CDN-Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def build_routes(*, api_wrap: Any, state: Any, json_fn: Any) -> list[Route]:
    @api_wrap(("read", "nijika"))
    async def api_drawings(request: Request, who: Principal) -> Response:
        try:
            limit = int(request.query_params.get("limit") or 12)
        except ValueError:
            limit = 12
        async with state.pool.acquire() as conn:
            out = await recent(conn, state.sealer, limit)
        return json_fn(200, out)

    @api_wrap(("read", "nijika"))
    async def api_drawing_image(request: Request, who: Principal) -> Response:
        try:
            did = int(request.path_params["drawing_id"])
        except (KeyError, ValueError):
            return json_fn(404, {"error": "not_found"})
        async with state.pool.acquire() as conn:
            row = await conn.fetchrow("SELECT image, blob_key, content_type, atelier_image_id FROM nijika_drawings WHERE id = $1", did)
            if row is None:
                return json_fn(404, {"error": "not_found", "detail": "没有这张画"})
            blob_dir = getattr(getattr(state, "settings", None), "blob_dir", None)
            raw = await read_image_bytes(dict(row), state.sealer, blob_dir=blob_dir, conn=conn, state=state)
        if not raw:
            return json_fn(404, {"error": "not_found", "detail": "没有这张画"})
        return Response(raw, media_type=row["content_type"], headers=_IMAGE_HEADERS)

    # 本人在画廊里「用作背景」：权限与换回默认背景同级（write + owner），不要求虹夏钥匙。
    @api_wrap("write", owner_only=True)
    async def api_drawing_mount(request: Request, who: Principal) -> Response:
        if who.via == "viewer" or not viewer.writes_allowed():
            return json_fn(403, {"ok": False, "error": "read_only", "detail": "只读旁观不能挂这张画"})
        try:
            did = int(request.path_params["drawing_id"])
        except (KeyError, ValueError):
            return json_fn(404, {"ok": False, "error": "没有这张画"})
        async with state.pool.acquire() as conn:
            out = await mount(conn, state.sealer, drawing_id=did, actor=who.actor)
        if not out.get("ok"):
            return json_fn(404 if "没有这张画" in str(out.get("error") or "") else 400, out)
        return json_fn(200, out)

    @api_wrap("write", owner_only=True)
    async def api_drawing_delete(request: Request, who: Principal) -> Response:
        if who.via == "viewer" or not viewer.writes_allowed():
            return json_fn(403, {"ok": False, "error": "read_only", "detail": "只读旁观不能删画"})
        try:
            did = int(request.path_params["drawing_id"])
        except (KeyError, ValueError):
            return json_fn(404, {"ok": False, "error": "没有这张画"})
        async with state.pool.acquire() as conn:
            out = await delete_drawing(conn, did, state=state)
        if not out.get("ok"):
            return json_fn(404 if "没有这张" in str(out.get("error") or "") else 400, out)
        return json_fn(200, out)

    return [
        Route("/api/nijika/drawings/{drawing_id:int}/image", api_drawing_image, methods=["GET"]),
        Route("/api/nijika/drawings/{drawing_id:int}/mount", api_drawing_mount, methods=["POST"]),
        Route("/api/nijika/drawings/{drawing_id:int}/delete", api_drawing_delete, methods=["POST"]),
        Route("/api/nijika/drawings/{drawing_id:int}", api_drawing_delete, methods=["DELETE"]),
        Route("/api/nijika/drawings", api_drawings, methods=["GET"]),
    ]
