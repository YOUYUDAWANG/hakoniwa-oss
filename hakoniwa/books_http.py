"""电子书 HTTP 路由（Z-Library 搜索下载与微信读书绑定推送，2026-11-29；箱庭阅读的封面、进度、划线与书签，本地导入与删书，2026-12-07）。

全部路由走 http_core.api() 统一认证、作用域、CSRF、异常翻译与审计（规范 7）。
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import FileResponse, Response
from starlette.routing import Route

from . import (
    auth,
    books,
    books_manga,
    reading_compile,
    reading_extras,
    reading_partner,
    reading_profile,
    reading_tts,
    reading_tts_director,
    reading_tts_script,
)
from .http_core import _body, _json, api, audit, register_error, state

log = logging.getLogger("hakoniwa.books_http")

register_error(books.BooksAuthRequired, 401, "books_auth")
register_error(books.BooksUnavailable, 503, "books_unavailable")
register_error(books.BooksNotFound, 404, "not_found")
register_error(books.BooksError, 400, "books")


def _can_books(who: auth.Principal) -> bool:
    return auth.allows(who, "books")


@api("read")
async def books_status(request: Request, who: auth.Principal) -> Response:
    live = request.query_params.get("live", "1").lower() not in ("0", "false", "no")
    return _json(200, await books.status_snapshot(state.settings, live=live))


@api("read")
async def books_doctor(request: Request, who: auth.Principal) -> Response:
    return _json(200, {"ok": True, "domains": await books.doctor(state.settings)})


@api("sealed", owner_only=True)
async def books_zlib_login(request: Request, who: auth.Principal) -> Response:
    b = await _body(request)
    out = await books.login_zlibrary(
        state.settings,
        email=str(b.get("email") or ""),
        password=str(b.get("password") or ""),
        cookies_text=str(b.get("cookies") or ""),
        domain=str(b.get("domain") or ""),
    )
    await audit(who, "books_zlib_login", {"mode": "cookies" if b.get("cookies") else "password", "domain": out.get("domain", "")}, {"ok": True})
    return _json(200, out)


@api("sealed", owner_only=True)
async def books_zlib_logout(request: Request, who: auth.Principal) -> Response:
    out = await books.logout_zlibrary(state.settings)
    await audit(who, "books_zlib_logout", {}, {"ok": True})
    return _json(200, out)


@api("sealed", owner_only=True)
async def books_weread_login_start(request: Request, who: auth.Principal) -> Response:
    out = await books.start_weread_login(state.settings)
    await audit(who, "books_weread_login_start", {"session_id": out.get("session_id", "")}, {"ok": True})
    return _json(200, out)


@api("sealed", owner_only=True)
async def books_weread_login_poll(request: Request, who: auth.Principal) -> Response:
    sid = str(request.path_params.get("session_id") or "")
    return _json(200, await books.poll_weread_login(sid))


@api("sealed", owner_only=True)
async def books_weread_login_cancel(request: Request, who: auth.Principal) -> Response:
    sid = str(request.path_params.get("session_id") or "")
    await books.cancel_weread_login(sid)
    return _json(200, {"ok": True})


@api("sealed", owner_only=True)
async def books_weread_logout(request: Request, who: auth.Principal) -> Response:
    out = await books.logout_weread(state.settings)
    await audit(who, "books_weread_logout", {}, {"ok": True})
    return _json(200, out)


@api(("write", "nijika"), allow=_can_books, allow_hint=auth.RESOURCE_HINTS["books"])
async def books_search(request: Request, who: auth.Principal) -> Response:
    qp = request.query_params
    out = await books.search_books(
        qp.get("q", ""),
        settings=state.settings,
        count=int(qp.get("count") or 12),
        page=int(qp.get("page") or 1),
        ext=qp.get("ext", ""),
        language=qp.get("language", ""),
        from_year=int(qp.get("from_year") or 0),
        to_year=int(qp.get("to_year") or 0),
        order=qp.get("order", ""),
        exact=qp.get("exact", "").lower() in ("1", "true"),
    )
    return _json(200, out)


@api("read")
async def books_library(request: Request, who: auth.Principal) -> Response:
    try:
        limit = min(200, max(1, int(request.query_params.get("limit") or 30)))
        offset = max(0, int(request.query_params.get("offset") or 0))
    except ValueError:
        return _json(400, {"error": "invalid pagination"})
    raw_sort = str(request.query_params.get("sort") or "added").strip().lower()
    sort = raw_sort if raw_sort in ("recent", "added", "title", "progress") else "added"
    async with state.pool.acquire() as conn:
        items = await books.list_library(conn, limit=limit + 1, sort=sort, offset=offset)
    return _json(200, {"ok": True, "books": items[:limit], "next_offset": offset + limit if len(items) > limit else None})


@api("read")
async def books_cover(request: Request, who: auth.Principal) -> Response:
    bid = int(request.path_params["book_id"])
    async with state.pool.acquire() as conn:
        path, media = await books.book_cover(conn, bid, settings=state.settings)
    return FileResponse(path, media_type=media, headers={"Cache-Control": "private, max-age=604800"})


# 划线和想法是他自己写的话：读要 sealed（只读旁观拿不到），和日页同一道口
@api("sealed")
async def books_reading_get(request: Request, who: auth.Principal) -> Response:
    bid = int(request.path_params["book_id"])
    client = str(request.query_params.get("client") or "").strip().lower()[:40]
    async with state.pool.acquire() as conn:
        out = await books.get_reading(conn, bid, client=client)
        try:
            out["spoiler_boundary"] = await reading_compile.compute_spoiler_boundary(conn, bid)
            out["cognition_enabled"] = True
        except Exception as exc:  # noqa: BLE001
            log.warning("books_reading_get cognition degraded (book_id=%s): %s", bid, exc)
            out["spoiler_boundary"] = None
            out["cognition_enabled"] = False
        return _json(200, out)


# 翻页时防抖上报的阅读进度：高频、只动进度与时长，不逐条进审计
@api(("write", "nijika"), allow=_can_books, allow_hint=auth.RESOURCE_HINTS["books"], audit_writes=False)
async def books_reading_put(request: Request, who: auth.Principal) -> Response:
    bid = int(request.path_params["book_id"])
    b = await _body(request)
    raw_ch = b.get("chapter_index")
    ch_idx = int(raw_ch) if raw_ch is not None and str(raw_ch).lstrip("-").isdigit() else None
    spoiler_mode = None if "spoiler_mode" not in b else str(b.get("spoiler_mode") or "")
    async with state.pool.acquire() as conn:
        out = await books.save_reading(
            conn, bid,
            cfi=str(b.get("cfi") or ""),
            fraction=b.get("fraction"),
            chapter_title=str(b.get("chapter_title") or ""),
            session_seconds=b.get("session_seconds") or 0,
            client=str(b.get("client") or "web"),
            prefs=b.get("prefs"),
            chapter_index=ch_idx,
            spoiler_mode=spoiler_mode,
            client_updated_at=b.get("client_updated_at"),
            base_cfi=None if "base_cfi" not in b or b.get("base_cfi") is None else str(b.get("base_cfi")),
            force_position=bool(b.get("force_position", False)),
            sealer=state.sealer,
            actor=who.actor,
        )
        if ch_idx is not None and ch_idx >= 0 and not out["position_conflict"]:
            try:
                await reading_compile.reprioritize_around_chapter(conn, bid, ch_idx)
                reading_compile.kick_book_worker(state, bid)
            except Exception as exc:  # noqa: BLE001
                log.warning("books_reading_put cognition kick failed (book_id=%s): %s", bid, exc)
    return _json(200, out)


@api(("write", "nijika"), allow=_can_books, allow_hint=auth.RESOURCE_HINTS["books"])
async def books_highlight_add(request: Request, who: auth.Principal) -> Response:
    bid = int(request.path_params["book_id"])
    b = await _body(request)
    async with state.pool.acquire() as conn:
        out = await books.add_highlight(
            conn, bid, cfi=str(b.get("cfi") or ""), quote=str(b.get("quote") or ""), note=str(b.get("note") or ""),
            chapter_title=str(b.get("chapter_title") or ""), color=str(b.get("color") or "amber"),
            sealer=state.sealer, actor=who.actor,
        )
    return _json(200, out)


@api(("write", "nijika"), allow=_can_books, allow_hint=auth.RESOURCE_HINTS["books"])
async def books_highlight_patch(request: Request, who: auth.Principal) -> Response:
    bid, hid = int(request.path_params["book_id"]), int(request.path_params["highlight_id"])
    b = await _body(request)
    async with state.pool.acquire() as conn:
        out = await books.update_highlight(
            conn, bid, hid,
            note=None if "note" not in b else str(b.get("note") or ""),
            color=None if "color" not in b else str(b.get("color") or ""),
            sealer=state.sealer, actor=who.actor,
        )
    return _json(200, out)


@api(("write", "nijika"), allow=_can_books, allow_hint=auth.RESOURCE_HINTS["books"])
async def books_highlight_delete(request: Request, who: auth.Principal) -> Response:
    bid, hid = int(request.path_params["book_id"]), int(request.path_params["highlight_id"])
    async with state.pool.acquire() as conn:
        return _json(200, await books.delete_highlight(conn, bid, hid, sealer=state.sealer, actor=who.actor))


@api(("write", "nijika"), allow=_can_books, allow_hint=auth.RESOURCE_HINTS["books"])
async def books_bookmark_add(request: Request, who: auth.Principal) -> Response:
    bid = int(request.path_params["book_id"])
    b = await _body(request)
    async with state.pool.acquire() as conn:
        out = await books.add_bookmark(
            conn, bid, cfi=str(b.get("cfi") or ""), fraction=b.get("fraction"),
            chapter_title=str(b.get("chapter_title") or ""), excerpt=str(b.get("excerpt") or ""),
        )
    return _json(200, out)


@api(("write", "nijika"), allow=_can_books, allow_hint=auth.RESOURCE_HINTS["books"])
async def books_bookmark_delete(request: Request, who: auth.Principal) -> Response:
    bid, mid = int(request.path_params["book_id"]), int(request.path_params["bookmark_id"])
    async with state.pool.acquire() as conn:
        return _json(200, await books.delete_bookmark(conn, bid, mid))


# 本地导入：multipart 的 file（可带 title / authors）；文件先由 Starlette 落到临时文件，再按 200MB 上限拷进书库目录
@api("write", owner_only=True)
async def books_upload(request: Request, who: auth.Principal) -> Response:
    declared = request.headers.get("content-length") or ""
    limit_mb = books.UPLOAD_MAX_BYTES // (1024 * 1024)
    if declared.isdigit() and int(declared) > books.UPLOAD_MAX_BYTES + 1024 * 1024:
        return _json(413, {"error": "too_large", "detail": f"文件超过 {limit_mb} MB"})
    if not (request.headers.get("content-type") or "").lower().startswith("multipart/form-data"):
        raise books.BooksError("要用 multipart/form-data 上传，文件放在 file 字段")
    async with request.form(max_files=1, max_fields=8) as form:
        upload = form.get("file")
        if upload is None or not hasattr(upload, "file"):
            raise books.BooksError("没收到文件（file 字段）")
        async with state.pool.acquire() as conn:
            out = await books.import_upload(
                conn, upload.file, str(getattr(upload, "filename", "") or ""), actor=who.actor, settings=state.settings,
                title=str(form.get("title") or ""), authors=str(form.get("authors") or ""),
            )
    book = out.get("book") or {}
    if book.get("id") and book.get("readable") and str(book.get("extension") or "").lower() not in ("pdf", "cbz") and not out.get("reused"):
        try:
            async with state.pool.acquire() as conn:
                await reading_compile.enqueue_book_compilation(conn, int(book["id"]), priority_chapter=0, settings=state.settings)
            reading_compile.kick_book_worker(state, int(book["id"]))
            if str(book.get("language") or "").lower().startswith("ja"):
                reading_tts_director.kick_book_drama_prep(state, int(book["id"]), priority_chapter=0, actor=who.actor)
        except Exception as exc:  # noqa: BLE001
            log.warning("books_upload cognition enqueue failed (book_id=%s): %s", book.get("id"), exc)
    await audit(who, "books_upload", {"extension": book.get("extension", ""), "size": book.get("file_size", 0)},
                {"id": book.get("id"), "reused": out.get("reused", False)})
    return _json(200, out)


@api("write", owner_only=True)
async def books_delete(request: Request, who: auth.Principal) -> Response:
    bid = int(request.path_params["book_id"])
    async with state.pool.acquire() as conn:
        out = await books.delete_book(conn, bid, settings=state.settings)
    await audit(who, "books_delete", {"id": bid}, {"title": out.get("title", ""), "removed_file": out.get("removed_file", False)})
    return _json(200, out)


@api(("write", "nijika"), allow=_can_books, allow_hint=auth.RESOURCE_HINTS["books"])
async def books_download(request: Request, who: auth.Principal) -> Response:
    b = await _body(request)
    async with state.pool.acquire() as conn:
        out = await books.download_book(
            conn,
            str(b.get("ref") or b.get("book_ref") or ""),
            actor=who.actor,
            settings=state.settings,
            send_to_weread=bool(b.get("send_to_weread", True)),
            force=bool(b.get("force", False)),
            title_hint=str(b.get("title") or ""),
            authors_hint=str(b.get("authors") or ""),
            extension_hint=str(b.get("extension") or ""),
            year_hint=str(b.get("year") or ""),
            language_hint=str(b.get("language") or ""),
        )
    book = out.get("book") or {}
    if book.get("id") and book.get("readable") and str(book.get("extension") or "").lower() not in ("pdf", "cbz"):
        try:
            async with state.pool.acquire() as conn:
                await reading_compile.enqueue_book_compilation(conn, int(book["id"]), priority_chapter=0, settings=state.settings)
            reading_compile.kick_book_worker(state, int(book["id"]))
            if str(book.get("language") or "").lower().startswith("ja"):
                reading_tts_director.kick_book_drama_prep(state, int(book["id"]), priority_chapter=0, actor=who.actor)
        except Exception as exc:  # noqa: BLE001
            log.warning("books_download cognition enqueue failed (book_id=%s): %s", book.get("id"), exc)
    await audit(
        who,
        "books_download",
        {"ref": book.get("zlib_ref", ""), "send_to_weread": bool(b.get("send_to_weread", True))},
        {"id": book.get("id"), "weread_status": book.get("weread_status", "")},
    )
    return _json(200, out)


@api(("write", "nijika"), allow=_can_books, allow_hint=auth.RESOURCE_HINTS["books"])
async def books_send_weread(request: Request, who: auth.Principal) -> Response:
    bid = int(request.path_params["book_id"])
    b = await _body(request)
    force = bool(b.get("force", False))
    async with state.pool.acquire() as conn:
        out = await books.send_library_book_to_weread(conn, bid, settings=state.settings, force=force)
    await audit(who, "books_send_weread", {"id": bid, "force": force}, {"ok": True})
    return _json(200, out)


@api("read")
async def books_file(request: Request, who: auth.Principal) -> Response:
    bid = int(request.path_params["book_id"])
    async with state.pool.acquire() as conn:
        rec = await books.get_library_record(conn, bid)
    if rec is None:
        return _json(404, {"error": "not_found", "detail": "找不到这本书的记录"})
    fp = books._safe_book_path(rec.get("_file_path") or "", state.settings)
    if not fp.is_file():
        return _json(404, {"error": "not_found", "detail": "本地文件已不在磁盘上"})
    fname = Path(rec.get("file_name") or fp.name).name
    ext = (rec.get("extension") or fp.suffix.lstrip(".")).lower()
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}",
        "Cache-Control": "private, max-age=86400",
    }
    return FileResponse(fp, media_type=books.MEDIA_TYPES.get(ext, "application/octet-stream"), headers=headers)


@api("read")
async def books_ebook(request: Request, who: auth.Principal) -> Response:
    """阅读器直读流：原始文件原样返回；若为 TXT 则无损打包成虚拟 EPUB3 供 foliate-js 分页/CFI/划线，原 TXT 磁盘一字不变。"""
    bid = int(request.path_params["book_id"])
    async with state.pool.acquire() as conn:
        rec = await books.get_library_record(conn, bid)
    if rec is None:
        return _json(404, {"error": "not_found", "detail": "找不到这本书的记录"})
    fp = books._safe_book_path(rec.get("_file_path") or "", state.settings)
    if not fp.is_file():
        return _json(404, {"error": "not_found", "detail": "本地文件已不在磁盘上"})
    ext = (rec.get("extension") or fp.suffix.lstrip(".")).lower()
    if ext == "txt":
        vpath = await asyncio.to_thread(
            books.ensure_cached_virtual_epub,
            bid, fp,
            title=str(rec.get("title") or fp.stem),
            authors=str(rec.get("authors") or ""),
            language=str(rec.get("language") or ""),
            sha256=str(rec.get("sha256") or ""),
            settings=state.settings,
        )
        return FileResponse(vpath, media_type="application/epub+zip", headers={"Cache-Control": "private, max-age=86400"})
    return FileResponse(fp, media_type=books.MEDIA_TYPES.get(ext, "application/octet-stream"),
                        headers={"Cache-Control": "private, max-age=86400"})


@api("sealed")
async def books_enhancement(request: Request, who: auth.Principal) -> Response:
    bid = int(request.path_params["book_id"])
    qp = request.query_params
    ch = int(qp.get("chapter") or 0) if str(qp.get("chapter") or "").lstrip("-").isdigit() else 0
    furigana = str(qp.get("furigana") or "smart").strip().lower()
    aid = str(qp.get("aid") or "adaptive").strip().lower()
    async with state.pool.acquire() as conn:
        out = await reading_compile.get_chapter_enhancement(
            conn, bid, chapter_index=ch, furigana_mode=furigana, aid_mode=aid,
            settings=state.settings, state_obj=state,
        )
    return _json(200, out)


@api("write", owner_only=True)
async def books_compile_action(request: Request, who: auth.Principal) -> Response:
    bid = int(request.path_params["book_id"])
    b = await _body(request)
    act = str(b.get("action") or "kick").strip().lower()
    ch = int(b.get("chapter_index") or 0) if str(b.get("chapter_index") or "").lstrip("-").isdigit() else 0
    async with state.pool.acquire() as conn:
        if act == "set_spoiler_mode":
            res = await books.save_reading(conn, bid, spoiler_mode=str(b.get("spoiler_mode") or "protect"))
            boundary = await reading_compile.compute_spoiler_boundary(conn, bid)
            return _json(200, {"ok": True, "state": res["state"], "spoiler_boundary": boundary})
        if act == "toggle_ai":
            ai_on = bool(b.get("ai_enabled", True))
            await conn.execute("UPDATE book_compilations SET ai_enabled=$2, updated_at=now() WHERE book_id=$1", bid, ai_on)
            return _json(200, {"ok": True, "book_id": bid, "ai_enabled": ai_on})
        if act == "reprioritize":
            await reading_compile.reprioritize_around_chapter(conn, bid, ch)
        else:
            await reading_compile.enqueue_book_compilation(conn, bid, priority_chapter=ch, settings=state.settings)
        reading_compile.kick_book_worker(state, bid)
        boundary = await reading_compile.compute_spoiler_boundary(conn, bid)
    return _json(200, {"ok": True, "book_id": bid, "action": act, "spoiler_boundary": boundary})


@api(("write", "nijika"), allow=_can_books, allow_hint=auth.RESOURCE_HINTS["books"], audit_writes=False)
async def books_lookup(request: Request, who: auth.Principal) -> Response:
    """<10ms 零模型消耗实时点查（Tap-to-Lookup）：覆盖全书任意页任意词。"""
    bid = int(request.path_params["book_id"])
    b = await _body(request)
    ch = int(b.get("chapter_index") or 0) if str(b.get("chapter_index") or "").lstrip("-").isdigit() else 0
    raw_p = b.get("p_idx")
    p_idx = int(raw_p) if raw_p is not None and str(raw_p).lstrip("-").isdigit() else None
    async with state.pool.acquire() as conn:
        out = await reading_compile.lookup_in_chapter(
            conn,
            book_id=bid,
            chapter_index=ch,
            quote=str(b.get("quote") or b.get("surface") or ""),
            p_idx=p_idx,
            sentence=str(b.get("sentence") or ""),
            settings=state.settings,
        )
    return _json(200, out)


@api(("write", "nijika"), allow=_can_books, allow_hint=auth.RESOURCE_HINTS["books"], audit_writes=False)
async def books_explain(request: Request, who: auth.Principal) -> Response:
    bid = int(request.path_params["book_id"])
    b = await _body(request)
    ch = int(b.get("chapter_index") or 0) if str(b.get("chapter_index") or "").lstrip("-").isdigit() else 0
    depth = int(b.get("depth") or 2) if str(b.get("depth") or "").isdigit() else 2
    raw_p = b.get("p_idx")
    p_idx = int(raw_p) if raw_p is not None and str(raw_p).lstrip("-").isdigit() else None
    async with state.pool.acquire() as conn:
        out = await reading_compile.explain_passage_progressive(
            conn, book_id=bid, chapter_index=ch, quote=str(b.get("quote") or ""),
            requested_depth=depth, p_idx=p_idx,
            sentence=str(b.get("sentence") or ""),
            paragraph=str(b.get("paragraph") or ""),
            settings=state.settings, sealer=state.sealer,
            transport=getattr(state, "llm_transport", None),
        )
    return _json(200, out)


@api("sealed")
async def books_cognition_profile(request: Request, who: auth.Principal) -> Response:
    want_cal = str(request.query_params.get("calibration") or "").lower() in ("1", "true", "yes")
    want_detail = str(request.query_params.get("detail") or "").lower() in ("1", "true", "yes")
    lang = str(request.query_params.get("lang") or "ja").strip().lower()
    async with state.pool.acquire() as conn:
        profile = await reading_profile.load_profile_snapshot(conn)
        out = reading_profile.build_profile_summary(profile, include_detail=want_detail)
        if want_cal:
            cal = await reading_partner.build_voluntary_calibration(conn, lang=lang)
            out["calibration"] = cal["items"]
    return _json(200, out)


@api("write", owner_only=True)
async def books_cognition_feedback(request: Request, who: auth.Principal) -> Response:
    b = await _body(request)
    kind = str(b.get("kind") or "").strip().lower()
    async with state.pool.acquire() as conn:
        if kind == "save_thought":
            out = await reading_partner.save_reading_thought(
                conn, state.sealer,
                book_id=int(b.get("book_id") or 0),
                chapter_title=str(b.get("chapter_title") or ""),
                quote=str(b.get("quote") or ""),
                comment=str(b.get("comment") or ""),
                epistemic_role=str(b.get("epistemic_role") or "user_view"),
                tags=b.get("tags") if isinstance(b.get("tags"), list) else [],
                actor=who.actor,
            )
            await audit(who, "books_save_thought", {"book_id": b.get("book_id"), "role": out["epistemic_role"]}, {"ok": True})
            return _json(200, out)
        out = await reading_profile.record_observation_and_update(
            conn, state.sealer,
            signal_kind=kind,
            lang=str(b.get("lang") or "ja"),
            target_kind=str(b.get("target_kind") or "lexicon"),
            target_key=str(b.get("target_key") or ""),
            reading=str(b.get("reading") or ""),
            sense_key=str(b.get("sense_key") or ""),
            correction_kind=str(b.get("correction_kind") or "already_known"),
            book_id=int(b["book_id"]) if str(b.get("book_id") or "").isdigit() else None,
            chapter_index=int(b["chapter_index"]) if str(b.get("chapter_index") or "").lstrip("-").isdigit() else None,
            quote=str(b.get("quote") or ""),
            detail=str(b.get("detail") or ""),
            idempotency_key=str(b.get("idempotency_key") or "").strip() or None,
        )
    return _json(200, out)


@api("write", owner_only=True)
async def books_update_meta(request: Request, who: auth.Principal) -> Response:
    bid = int(request.path_params["book_id"])
    b = await _body(request)
    async with state.pool.acquire() as conn:
        out = await reading_extras.update_book_metadata(
            conn, bid,
            title=None if "title" not in b else str(b.get("title") or ""),
            authors=None if "authors" not in b else str(b.get("authors") or ""),
            reading_status=None if "reading_status" not in b else str(b.get("reading_status") or ""),
            tags=b.get("shelf_tags") if isinstance(b.get("shelf_tags"), list) else (
                b.get("tags") if isinstance(b.get("tags"), list) else None
            ),
        )
    await audit(who, "books_update_meta", {"id": bid}, {"ok": True})
    return _json(200, out)


@api("write", owner_only=True)
async def books_upload_cover(request: Request, who: auth.Principal) -> Response:
    bid = int(request.path_params["book_id"])
    data = await request.body()
    async with state.pool.acquire() as conn:
        out = await reading_extras.save_custom_cover(conn, bid, data, settings=state.settings)
    await audit(who, "books_upload_cover", {"id": bid, "bytes": len(data)}, {"ok": True})
    return _json(200, out)


@api("sealed")
async def books_enhancement_bundle(request: Request, who: auth.Principal) -> Response:
    bid = int(request.path_params["book_id"])
    qp = request.query_params
    furigana = str(qp.get("furigana") or "smart").strip().lower()
    aid = str(qp.get("aid") or "adaptive").strip().lower()
    async with state.pool.acquire() as conn:
        out = await reading_extras.build_book_enhancement_bundle(
            conn, bid, furigana_mode=furigana, aid_mode=aid,
            settings=state.settings, state_obj=state,
        )
    return _json(200, out)


@api("sealed")
async def books_notes_list(request: Request, who: auth.Principal) -> Response:
    qp = request.query_params
    q = str(qp.get("q") or "")
    bid = int(qp.get("book_id") or 0) if str(qp.get("book_id") or "").isdigit() else 0
    lim = int(qp.get("limit") or 200) if str(qp.get("limit") or "").isdigit() else 200
    fmt = str(qp.get("format") or "json").strip().lower()
    async with state.pool.acquire() as conn:
        out = await reading_extras.list_all_notes(conn, query=q, book_id=bid, limit=lim)
    if fmt in ("md", "markdown"):
        md = reading_extras.render_notes_markdown(out["notes"])
        return Response(md, status_code=200, media_type="text/markdown; charset=utf-8")
    return _json(200, out)


@api("read")
async def books_stats_get(request: Request, who: auth.Principal) -> Response:
    days = int(request.query_params.get("days") or 30) if str(request.query_params.get("days") or "").isdigit() else 30
    async with state.pool.acquire() as conn:
        out = await reading_extras.reading_stats(conn, days=days)
    return _json(200, out)


@api("read")
async def books_dict_status(request: Request, who: auth.Principal) -> Response:
    return _json(200, reading_extras.mobile_dict_status(state.settings))


@api("read")
async def books_dict_mobile(request: Request, who: auth.Principal) -> Response:
    gz = await reading_extras.ensure_mobile_dict_gzip(state.settings)
    st = gz.stat()
    etag = f'W/"{st.st_size}-{int(st.st_mtime)}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return FileResponse(
        gz,
        media_type="application/gzip",
        headers={
            "Content-Disposition": 'attachment; filename="reading_dicts.db.gz"',
            "Cache-Control": "private, max-age=86400",
            "ETag": etag,
        },
    )


@api("read")
async def books_tts_catalog_get(request: Request, who: auth.Principal) -> Response:
    q = str(request.query_params.get("q") or "").strip()
    lang = str(request.query_params.get("lang") or "ja").strip()
    tag = str(request.query_params.get("tag") or "anime").strip()
    limit = int(request.query_params.get("limit") or 20) if str(request.query_params.get("limit") or "").isdigit() else 20
    out = await reading_tts.search_tts_catalog(
        query=q,
        lang=lang,
        tag=tag,
        limit=limit,
        transport=getattr(state, "llm_transport", None),
    )
    return _json(200, out)


@api("read")
async def books_tts_voices_get(request: Request, who: auth.Principal) -> Response:
    async with state.pool.acquire() as conn:
        out = await reading_tts.list_tts_voices(conn)
    return _json(200, out)


@api("write", owner_only=True)
async def books_tts_voices_post(request: Request, who: auth.Principal) -> Response:
    b = await _body(request)
    async with state.pool.acquire() as conn:
        out = await reading_tts.save_tts_voice(
            conn,
            action=str(b.get("action") or "add"),
            voice_id=str(b.get("reference_id") or b.get("id") or b.get("voice_id") or ""),
            name=str(b.get("name") or ""),
            lang=str(b.get("lang") or "auto"),
            description=str(b.get("description") or ""),
            sample_audio=str(b.get("sample_audio") or ""),
            actor=who.actor,
        )
    await audit(who, "books_tts_voices", {"action": b.get("action") or "add"}, {"ok": True})
    return _json(200, out)


@api("read")
async def books_tts_preview_get(request: Request, who: auth.Principal) -> Response:
    model = str(request.query_params.get("model") or reading_tts.EDGE_TTS_MODEL).strip()
    voice = str(request.query_params.get("voice") or "").strip()
    res = await reading_tts.synthesize_voice_preview(
        model=model,
        voice=voice,
        settings=state.settings,
        transport=getattr(state, "llm_transport", None),
    )
    return FileResponse(
        res.path,
        media_type=res.media_type,
        headers={
            "Cache-Control": "private, max-age=604800",
            "X-TTS-Provider": res.provider,
            "X-TTS-Cache": "hit" if res.cache_hit else "miss",
        },
    )


@api(("write", "nijika"), allow=_can_books, allow_hint=auth.RESOURCE_HINTS["books"], audit_writes=False)
async def books_tts_synthesize(request: Request, who: auth.Principal) -> Response:
    bid = int(request.path_params["book_id"])
    b = await _body(request)
    raw_sentences = b.get("sentences")
    sentences = raw_sentences if isinstance(raw_sentences, list) else None
    async with state.pool.acquire() as conn:
        book = await books._require_book(conn, bid)
    raw_act = b.get("acting_level")
    acting_level = int(raw_act) if raw_act is not None and str(raw_act).lstrip("-").isdigit() else None
    res = await reading_tts.synthesize_book_tts_chunk(
        None,
        state.sealer,
        pool=state.pool,
        text=str(b.get("text") or b.get("input") or ""),
        sentences=sentences,
        book_id=bid,
        lang=str(b.get("lang") or b.get("language") or book.get("language") or ""),
        model=str(b.get("model") or ""),
        voice=str(b.get("voice") or b.get("reference_id") or ""),
        style_caption=str(b.get("style_caption") or ""),
        acting_level=acting_level,
        role=str(b.get("role") or ""),
        continuation_text=str(b.get("continuation_text") or ""),
        response_format=str(b.get("format") or b.get("response_format") or "mp3"),
        settings=state.settings,
        transport=getattr(state, "llm_transport", None),
    )
    headers = {
        "Cache-Control": "private, max-age=604800",
        "X-TTS-Provider": res.provider,
        "X-TTS-Cache": "hit" if res.cache_hit else "miss",
        "X-TTS-Duration-Ms": str(res.duration_ms),
    }
    if res.timings:
        headers["X-TTS-Timings"] = json.dumps(res.timings, separators=(",", ":"))
    return FileResponse(res.path, media_type=res.media_type, headers=headers)


@api("read")
async def books_tts_pronunciations_get(request: Request, who: auth.Principal) -> Response:
    raw_bid = request.query_params.get("book_id")
    bid = int(raw_bid) if raw_bid and str(raw_bid).isdigit() else None
    async with state.pool.acquire() as conn:
        rules = await reading_tts.load_tts_pronunciations(conn, book_id=bid)
    return _json(200, {"ok": True, "rules": rules})


@api("write", owner_only=True)
async def books_tts_pronunciations_post(request: Request, who: auth.Principal) -> Response:
    b = await _body(request)
    raw_bid = b.get("book_id")
    bid = int(raw_bid) if raw_bid is not None and str(raw_bid).isdigit() else None
    async with state.pool.acquire() as conn:
        out = await reading_tts.save_tts_pronunciation(
            conn,
            action=str(b.get("action") or "add"),
            rule_id=str(b.get("id") or b.get("rule_id") or ""),
            source=str(b.get("source") or ""),
            reading=str(b.get("reading") or ""),
            scope=str(b.get("scope") or ("book" if bid is not None else "global")),
            book_id=bid,
            lang=str(b.get("lang") or "auto"),
            actor=who.actor,
        )
    await audit(who, "books_tts_pronunciations", {"action": b.get("action") or "add", "scope": b.get("scope") or "book"}, {"ok": True})
    return _json(200, out)


@api("write", owner_only=True)
async def books_tts_defaults_post(request: Request, who: auth.Principal) -> Response:
    b = await _body(request)
    async with state.pool.acquire() as conn:
        defaults = await reading_tts_script.save_tts_defaults(
            conn,
            lang=str(b.get("lang") or ""),
            profile=b.get("profile") if isinstance(b.get("profile"), dict) else None,
            cast_pool=b.get("cast_pool") if isinstance(b.get("cast_pool"), list) else None,
            actor=who.actor,
        )
    await audit(who, "books_tts_defaults", {"lang": str(b.get("lang") or ""), "has_pool": isinstance(b.get("cast_pool"), list)}, {"ok": True})
    return _json(200, {"ok": True, "defaults": defaults})


@api(("write", "nijika"), allow=_can_books, allow_hint=auth.RESOURCE_HINTS["books"], audit_writes=False)
async def books_tts_script_post(request: Request, who: auth.Principal) -> Response:
    bid = int(request.path_params["book_id"])
    b = await _body(request)
    ch = int(b.get("chapter_index") or 0) if str(b.get("chapter_index") or "").lstrip("-").isdigit() else 0
    raw_sents = b.get("sentences")
    sents = raw_sents if isinstance(raw_sents, list) else []
    raw_focus = b.get("focus_start_id")
    focus_start_id = int(raw_focus) if raw_focus is not None and str(raw_focus).lstrip("-").isdigit() else None
    out = await reading_tts_script.analyze_chapter_tts_script(
        None,
        state.sealer,
        pool=state.pool,
        book_id=bid,
        chapter_index=ch,
        lang=str(b.get("lang") or b.get("language") or "ja"),
        model=str(b.get("model") or reading_tts.DEFAULT_TTS_MODEL),
        narrator_voice=str(b.get("narrator_voice") or b.get("voice") or ""),
        sentences=sents,
        refresh=bool(b.get("refresh", False)),
        window_only=bool(b.get("window_only", False)),
        focus_start_id=focus_start_id,
        settings=state.settings,
        transport=getattr(state, "llm_transport", None),
        actor=who.actor,
    )
    return _json(200, out)


@api("write", allow=lambda who: who.can("sealed"), allow_hint="导入听书台本需要图书原文读取权限")
async def books_tts_script_put(request: Request, who: auth.Principal) -> Response:
    bid = int(request.path_params["book_id"])
    data = await _body(request)
    ch = data.get("chapter_index")
    if type(ch) is not int or ch < 0:
        raise books.BooksError("章节编号无效")
    async with state.pool.acquire() as conn:
        count = await reading_tts_script.save_prepared_script(
            conn, bid, ch, data, actor=who.actor, settings=state.settings,
        )
    await audit(who, "books_tts_script_import", {"book_id": bid, "chapter": ch}, {"count": count})
    return _json(200, {"ok": True, "count": count})


@api("write", owner_only=True)
async def books_tts_cast_post(request: Request, who: auth.Principal) -> Response:
    bid = int(request.path_params["book_id"])
    b = await _body(request)
    async with state.pool.acquire() as conn:
        await books._require_book(conn, bid)
        out = await reading_tts_script.update_book_tts_cast(
            conn,
            bid,
            model=str(b.get("model") or reading_tts.DEFAULT_TTS_MODEL),
            speaker=str(b.get("speaker") or ""),
            voice_id=str(b.get("voice_id") or b.get("reference_id") or ""),
            reset=bool(b.get("reset", False)),
            actor=who.actor,
        )
    await audit(who, "books_tts_cast", {"book_id": bid, "reset": bool(b.get("reset", False))}, {"ok": True})
    return _json(200, out)


@api("sealed")
async def books_tts_chapter_get(request: Request, who: auth.Principal) -> Response:
    bid = int(request.path_params["book_id"])
    raw_ch = request.query_params.get("chapter") or "0"
    ch = int(raw_ch) if str(raw_ch).lstrip("-").isdigit() else 0
    async with state.pool.acquire() as conn:
        out = await reading_tts_script.get_chapter_tts_sentences(conn, bid, ch, settings=state.settings)
    return _json(200, out)


@api("read")
async def books_tts_prepare_overview_get(request: Request, who: auth.Principal) -> Response:
    raw_lim = request.query_params.get("limit") or "40"
    limit = int(raw_lim) if str(raw_lim).isdigit() else 40
    async with state.pool.acquire() as conn:
        out = await reading_tts_director.list_shelf_drama_prep_overview(conn, limit=limit, settings=state.settings)
    return _json(200, out)


@api("read")
async def books_tts_prepare_get(request: Request, who: auth.Principal) -> Response:
    bid = int(request.path_params["book_id"])
    async with state.pool.acquire() as conn:
        out = await reading_tts_director.get_book_drama_prep_status(conn, bid, settings=state.settings)
    return _json(200, out)


@api(("write", "nijika"), allow=_can_books, allow_hint=auth.RESOURCE_HINTS["books"])
async def books_tts_prepare_post(request: Request, who: auth.Principal) -> Response:
    bid = int(request.path_params["book_id"])
    b = await _body(request)
    raw_ch = b.get("priority_chapter")
    priority_ch = int(raw_ch) if raw_ch is not None and str(raw_ch).lstrip("-").isdigit() else None
    force_voices = bool(b.get("force_voices", False))
    force_script = bool(b.get("force_script", False))
    skip_voices = bool(b.get("skip_voices", False))
    skip_script = bool(b.get("skip_script", False))
    raw_models = b.get("models")
    director_models = [str(m).strip() for m in raw_models if str(m or "").strip()] if isinstance(raw_models, list) else None
    async with state.pool.acquire() as conn:
        await books._require_book(conn, bid)
    started = reading_tts_director.kick_book_drama_prep(
        state,
        bid,
        priority_chapter=priority_ch,
        force_voices=force_voices,
        force_script=force_script,
        skip_voices=skip_voices,
        skip_script=skip_script,
        director_models=director_models,
        actor=who.actor,
    )
    async with state.pool.acquire() as conn:
        st = await reading_tts_director.get_book_drama_prep_status(conn, bid, settings=state.settings)
    st["started"] = started
    await audit(who, "books_tts_prepare", {"book_id": bid, "force_voices": force_voices, "force_script": force_script}, {"started": started})
    return _json(200, st)


def routes() -> list[Route]:
    return [
        *books_manga.routes(),
        Route("/api/books/status", books_status, methods=["GET"]),
        Route("/api/books/doctor", books_doctor, methods=["GET"]),
        Route("/api/books/zlibrary/login", books_zlib_login, methods=["POST"]),
        Route("/api/books/zlibrary/logout", books_zlib_logout, methods=["POST"]),
        Route("/api/books/weread/login", books_weread_login_start, methods=["POST"]),
        Route("/api/books/weread/login/{session_id}", books_weread_login_poll, methods=["GET"]),
        Route("/api/books/weread/login/{session_id}/cancel", books_weread_login_cancel, methods=["POST"]),
        Route("/api/books/weread/logout", books_weread_logout, methods=["POST"]),
        Route("/api/books/search", books_search, methods=["GET"]),
        Route("/api/books/library", books_library, methods=["GET"]),
        Route("/api/books/notes", books_notes_list, methods=["GET"]),
        Route("/api/books/stats", books_stats_get, methods=["GET"]),
        Route("/api/books/dict/status", books_dict_status, methods=["GET"]),
        Route("/api/books/dict/mobile", books_dict_mobile, methods=["GET"]),
        Route("/api/books/tts/voices", books_tts_voices_get, methods=["GET"]),
        Route("/api/books/tts/voices", books_tts_voices_post, methods=["POST"]),
        Route("/api/books/tts/defaults", books_tts_defaults_post, methods=["POST"]),
        Route("/api/books/tts/pronunciations", books_tts_pronunciations_get, methods=["GET"]),
        Route("/api/books/tts/pronunciations", books_tts_pronunciations_post, methods=["POST"]),
        Route("/api/books/tts/prepare/overview", books_tts_prepare_overview_get, methods=["GET"]),
        Route("/api/books/tts/catalog", books_tts_catalog_get, methods=["GET"]),
        Route("/api/books/tts/preview", books_tts_preview_get, methods=["GET"]),
        Route("/api/books/download", books_download, methods=["POST"]),
        Route("/api/books/upload", books_upload, methods=["POST"]),
        Route("/api/books/cognition/profile", books_cognition_profile, methods=["GET"]),
        Route("/api/books/cognition/feedback", books_cognition_feedback, methods=["POST"]),
        Route("/api/books/{book_id:int}", books_update_meta, methods=["PATCH"]),
        Route("/api/books/{book_id:int}", books_delete, methods=["DELETE"]),
        Route("/api/books/{book_id:int}/weread", books_send_weread, methods=["POST"]),
        Route("/api/books/{book_id:int}/file", books_file, methods=["GET"]),
        Route("/api/books/{book_id:int}/ebook", books_ebook, methods=["GET"]),
        Route("/api/books/{book_id:int}/cover", books_cover, methods=["GET"]),
        Route("/api/books/{book_id:int}/cover", books_upload_cover, methods=["PUT"]),
        Route("/api/books/{book_id:int}/reading", books_reading_get, methods=["GET"]),
        Route("/api/books/{book_id:int}/reading", books_reading_put, methods=["PUT"]),
        Route("/api/books/{book_id:int}/enhancement", books_enhancement, methods=["GET"]),
        Route("/api/books/{book_id:int}/enhancements/bundle", books_enhancement_bundle, methods=["GET"]),
        Route("/api/books/{book_id:int}/compile", books_compile_action, methods=["POST"]),
        Route("/api/books/{book_id:int}/lookup", books_lookup, methods=["POST"]),
        Route("/api/books/{book_id:int}/explain", books_explain, methods=["POST"]),
        Route("/api/books/{book_id:int}/tts/synthesize", books_tts_synthesize, methods=["POST"]),
        Route("/api/books/{book_id:int}/tts/script", books_tts_script_post, methods=["POST"]),
        Route("/api/books/{book_id:int}/tts/script", books_tts_script_put, methods=["PUT"]),
        Route("/api/books/{book_id:int}/tts/cast", books_tts_cast_post, methods=["POST"]),
        Route("/api/books/{book_id:int}/tts/chapter", books_tts_chapter_get, methods=["GET"]),
        Route("/api/books/{book_id:int}/tts/prepare", books_tts_prepare_get, methods=["GET"]),
        Route("/api/books/{book_id:int}/tts/prepare", books_tts_prepare_post, methods=["POST"]),
        Route("/api/books/{book_id:int}/highlights", books_highlight_add, methods=["POST"]),
        Route("/api/books/{book_id:int}/highlights/{highlight_id:int}", books_highlight_patch, methods=["PATCH"]),
        Route("/api/books/{book_id:int}/highlights/{highlight_id:int}", books_highlight_delete, methods=["DELETE"]),
        Route("/api/books/{book_id:int}/bookmarks", books_bookmark_add, methods=["POST"]),
        Route("/api/books/{book_id:int}/bookmarks/{bookmark_id:int}", books_bookmark_delete, methods=["DELETE"]),
    ]
