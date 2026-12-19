"""Music 实时能力边界适配器（Step 5.3 PR 3：核心与 Music 域的最后一道解耦接缝）。

职责：
1. 统一封装全部核心 → Music 实时入点：
   - `now_playing(conn, ...)`（供 `presence.py` 调）；
   - `build_music_context(...)` / `song_focus_line(...)`（供 `context_builder.py`、`chat_bridge_runtime.py`、`nijika_mcp.py` 调）；
   - `verify_music_session(conn, sid, ...)`（供 `plain_chat.py` 与 `butler_http.py` 调）；
   - `call_music_mcp_op(...)`（供 `mcp_tools.py` / `nijika_mcp.py` 调）；
   - `run_music_routine_ingest(...)`（供 `media_routines.py` 调）。
2. 双模无缝切换：
   - 默认模式（`settings.music_internal_url` 为空）：直接进程内调用 `music*`，零网络开销、100% 保持现网行为；
   - 独立服务模式（`settings.music_internal_url` 非空）：通过带 `X-Hakoniwa-Internal-Token` 的内部 HTTP POST 调用
     `${music_internal_url}/internal/music/*`，超时可控；`now_playing`、`build_music_context`、`song_focus_line` 与
     `verify_music_session` 在远端不可达时平滑降级，绝不拖死聊天主链。
3. 核心侧主权守卫：`op=pick` 的用户画像摘要由核心侧钩子预取后下发，确保 `music_mcp` 零反向导入 `portrait`/`daytalk`。
"""

from __future__ import annotations

from datetime import date, datetime
import logging
import re
from types import SimpleNamespace
from typing import Any

import asyncpg
import httpx

from . import auth, clock, music_mcp, music_talk
from .config import Settings, get_settings
from .seal import Sealer

log = logging.getLogger("hakoniwa.music_runtime_adapter")

INTERNAL_TOKEN_HEADER = "X-Hakoniwa-Internal-Token"
FRESH_SECONDS = music_talk.FRESH_SECONDS
_SESSION_ID_RE = re.compile(r"^[a-f0-9-]{36}$")

DEFAULT_NOW_PLAYING_TIMEOUT = 3.0
DEFAULT_CONTEXT_TIMEOUT = 4.0
DEFAULT_SONG_FOCUS_TIMEOUT = 3.0
DEFAULT_SESSION_CHECK_TIMEOUT = 2.0
DEFAULT_MCP_OP_TIMEOUT = 120.0
DEFAULT_ROUTINE_TIMEOUT = 120.0

_RUNTIME_STATE: Any = None
_CORE_PORTRAIT_BLOCK_FN: Any = None


class MusicAdapterError(Exception):
    """Music 实时能力边界统一异常（屏蔽底层 Music 异常与远端 HTTP 错误细节）。"""

    def __init__(self, message: str, *, status_code: int = 400, code: str = "music") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


def set_runtime_state(st: Any) -> None:
    """由启动层/测试层绑定共享运行时状态（settings / pool / sealer / 测试 transport），避免反向导入 http_core。"""
    global _RUNTIME_STATE
    _RUNTIME_STATE = st


def set_core_hooks(*, portrait_block_fn: Any = None) -> None:
    """由核心编排层（nijika_mcp）注册用户画像块预取回调，避免 music_mcp 反向导入 portrait/daytalk。"""
    global _CORE_PORTRAIT_BLOCK_FN
    if portrait_block_fn is not None:
        _CORE_PORTRAIT_BLOCK_FN = portrait_block_fn


async def resolve_music_owner(conn: asyncpg.Connection, who: auth.Principal) -> str:
    """兼容导出：委托至 music_mcp._resolve_music_owner，避免核心模块直接导入 music*。"""
    return await music_mcp._resolve_music_owner(conn, who)  # noqa: SLF001


def _resolve_settings(settings: Settings | None = None, st: Any = None) -> Settings:
    if settings is not None:
        return settings
    if st is not None and getattr(st, "settings", None) is not None:
        return st.settings
    if _RUNTIME_STATE is not None and getattr(_RUNTIME_STATE, "settings", None) is not None:
        return _RUNTIME_STATE.settings
    return get_settings()


def _internal_url(settings: Settings) -> str:
    return str(getattr(settings, "music_internal_url", "") or "").strip().rstrip("/")


def _internal_token(settings: Settings) -> str:
    raw = getattr(settings, "music_internal_token", "")
    if hasattr(raw, "get_secret_value"):
        return str(raw.get_secret_value() or "").strip()
    return str(raw or "").strip()


def _resolve_transport(
    transport: httpx.AsyncBaseTransport | None,
    st: Any = None,
) -> httpx.AsyncBaseTransport | None:
    if transport is not None:
        return transport
    if st is not None:
        t = getattr(st, "music_internal_transport", None)
        if t is not None:
            return t
    if _RUNTIME_STATE is not None:
        return getattr(_RUNTIME_STATE, "music_internal_transport", None)
    return None


def _resolve_local_state(st: Any, settings: Settings | None = None) -> Any:
    eff_st = st if st is not None else _RUNTIME_STATE
    eff_settings = _resolve_settings(settings, st=eff_st)
    if eff_st is None:
        return SimpleNamespace(settings=eff_settings)
    if getattr(eff_st, "settings", None) is eff_settings:
        return eff_st
    return SimpleNamespace(
        settings=eff_settings,
        pool=getattr(eff_st, "pool", None),
        sealer=getattr(eff_st, "sealer", None),
        brain=getattr(eff_st, "brain", None),
        live=getattr(eff_st, "live", None),
        music_transport=getattr(eff_st, "music_transport", None),
        music_media_transport=getattr(eff_st, "music_media_transport", None),
        online_transport=getattr(eff_st, "online_transport", None),
        lore_transport=getattr(eff_st, "lore_transport", None),
        llm_transport=getattr(eff_st, "llm_transport", None),
        music_internal_transport=getattr(eff_st, "music_internal_transport", None),
    )


def _serialize_principal(who: auth.Principal) -> dict[str, Any]:
    return {
        "kind": str(who.kind),
        "name": str(who.name),
        "scopes": sorted(str(s) for s in (who.scopes or ())),
        "via": str(who.via or "key"),
        "key_id": who.key_id,
    }


def _extract_error_info(resp: httpx.Response) -> tuple[str, str]:
    try:
        data = resp.json()
    except ValueError:
        data = None
    if isinstance(data, dict):
        code = str(data.get("error") or "music_remote_error").strip()
        detail = str(data.get("detail") or data.get("message") or f"Music 服务返回 HTTP {resp.status_code}").strip()
        return code, detail
    return "music_remote_error", f"Music 服务返回 HTTP {resp.status_code}"


def _resolve_now_dt(st: Any, eff_settings: Settings) -> datetime:
    brain = getattr(st, "brain", None) if st is not None else None
    if brain is not None and hasattr(brain, "now_fn"):
        return brain.now_fn()
    if st is not None and hasattr(st, "now_fn"):
        return st.now_fn()
    return clock.now(getattr(eff_settings, "timezone", None))


def _tz_name(tz: Any, eff_settings: Settings) -> str:
    key = getattr(tz, "key", None)
    if isinstance(key, str) and key.strip():
        return key.strip()
    return str(getattr(eff_settings, "timezone", None) or "Asia/Tokyo")


async def now_playing(
    conn: asyncpg.Connection,
    owner: str | None = None,
    *,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_NOW_PLAYING_TIMEOUT,
) -> dict[str, Any] | None:
    """播放器当前在放曲目心跳（进程内 / HTTP 双模；独立服务不可达时平滑降级为 None，不拖死聊天与存在感）。"""
    eff_settings = _resolve_settings(settings)
    base_url = _internal_url(eff_settings)
    if not base_url:
        return await music_talk.now_playing(conn, owner)

    tok = _internal_token(eff_settings)
    headers = {INTERNAL_TOKEN_HEADER: tok} if tok else {}
    eff_transport = _resolve_transport(transport)
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post("/internal/music/now-playing", json={"owner": owner}, headers=headers)
        if resp.status_code != 200:
            code, detail = _extract_error_info(resp)
            log.warning(
                "music_runtime_adapter: now-playing 远端降级 (status=%s code=%s detail=%s)",
                resp.status_code,
                code,
                detail[:120],
            )
            return None
        data = resp.json()
    except (httpx.HTTPError, OSError, ValueError) as exc:
        log.warning("music_runtime_adapter: now-playing 不可达平滑降级 (%s)", type(exc).__name__)
        return None
    if not isinstance(data, dict):
        return None
    val = data.get("now_playing")
    return dict(val) if isinstance(val, dict) else None


async def build_music_context(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    owner: str,
    song: dict[str, Any],
    tz: Any = None,
    exact_version: bool = True,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_CONTEXT_TIMEOUT,
) -> dict[str, Any]:
    """构建并渲染单曲听歌上下文（进程内 / HTTP 双模；远端不可达时平滑降级为空，不拖死聊天主链）。"""
    eff_settings = _resolve_settings(settings)
    base_url = _internal_url(eff_settings)
    if not base_url:
        return await music_mcp.build_music_context_local(
            conn,
            sealer,
            owner=owner,
            song=song,
            tz=tz,
            exact_version=exact_version,
        )

    tok = _internal_token(eff_settings)
    headers = {INTERNAL_TOKEN_HEADER: tok} if tok else {}
    eff_transport = _resolve_transport(transport)
    req_body = {
        "owner": owner,
        "song": dict(song) if isinstance(song, dict) else {},
        "timezone": _tz_name(tz, eff_settings),
        "exact_version": bool(exact_version),
    }
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post("/internal/music/context", json=req_body, headers=headers)
        if resp.status_code != 200:
            code, detail = _extract_error_info(resp)
            log.warning(
                "music_runtime_adapter: context 远端降级 (status=%s code=%s detail=%s)",
                resp.status_code,
                code,
                detail[:120],
            )
            return {"rendered": "", "notes": []}
        data = resp.json()
    except (httpx.HTTPError, OSError, ValueError) as exc:
        log.warning("music_runtime_adapter: context 不可达平滑降级 (%s)", type(exc).__name__)
        return {"rendered": "", "notes": []}
    if not isinstance(data, dict):
        return {"rendered": "", "notes": []}
    raw_notes = data.get("notes")
    notes_list = [dict(n) for n in raw_notes if isinstance(n, dict)] if isinstance(raw_notes, list) else []
    return {
        "rendered": str(data.get("rendered") or ""),
        "notes": notes_list,
    }


async def song_focus_line(
    conn: asyncpg.Connection,
    focus_ctx: dict[str, Any] | None,
    *,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_SONG_FOCUS_TIMEOUT,
) -> str:
    """聚焦歌曲的一行摘要与歌词状态（进程内 / HTTP 双模；非歌曲快速短路，远端不可达平滑降级为空）。"""
    if not isinstance(focus_ctx, dict) or str(focus_ctx.get("kind") or "").strip() != "song":
        return ""
    if not str(focus_ctx.get("id") or "").strip():
        return ""

    eff_settings = _resolve_settings(settings)
    base_url = _internal_url(eff_settings)
    if not base_url:
        return await music_talk.song_focus_line(conn, focus_ctx)

    tok = _internal_token(eff_settings)
    headers = {INTERNAL_TOKEN_HEADER: tok} if tok else {}
    eff_transport = _resolve_transport(transport)
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post(
                "/internal/music/song-focus",
                json={"focus_context": focus_ctx},
                headers=headers,
            )
        if resp.status_code != 200:
            code, detail = _extract_error_info(resp)
            log.warning(
                "music_runtime_adapter: song-focus 远端降级 (status=%s code=%s detail=%s)",
                resp.status_code,
                code,
                detail[:120],
            )
            return ""
        data = resp.json()
    except (httpx.HTTPError, OSError, ValueError) as exc:
        log.warning("music_runtime_adapter: song-focus 不可达平滑降级 (%s)", type(exc).__name__)
        return ""
    if not isinstance(data, dict):
        return ""
    return str(data.get("line") or "")


async def verify_music_session(
    conn: asyncpg.Connection,
    raw_sid: Any,
    actor: str,
    *,
    max_age_seconds: int = 15,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_SESSION_CHECK_TIMEOUT,
) -> dict[str, Any] | None:
    """校验播放器会话是否活跃且允许配合（进程内 / HTTP 双模；非法 ID 抛 ValueError，远端不可达平滑降级为 None）。"""
    if not isinstance(raw_sid, str) or not _SESSION_ID_RE.fullmatch(raw_sid):
        raise ValueError("音乐会话无效")
    sid = raw_sid

    eff_settings = _resolve_settings(settings)
    base_url = _internal_url(eff_settings)
    if not base_url:
        return await music_mcp.verify_music_session_local(
            conn, sid, actor, max_age_seconds=max_age_seconds,
        )

    tok = _internal_token(eff_settings)
    headers = {INTERNAL_TOKEN_HEADER: tok} if tok else {}
    eff_transport = _resolve_transport(transport)
    req_body = {
        "session_id": sid,
        "actor": str(actor or ""),
        "max_age_seconds": max(1, min(int(max_age_seconds or 15), 300)),
    }
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post("/internal/music/session-check", json=req_body, headers=headers)
        if resp.status_code != 200:
            code, detail = _extract_error_info(resp)
            log.warning(
                "music_runtime_adapter: session-check 远端降级 (status=%s code=%s detail=%s)",
                resp.status_code,
                code,
                detail[:120],
            )
            return None
        data = resp.json()
    except (httpx.HTTPError, OSError, ValueError) as exc:
        log.warning("music_runtime_adapter: session-check 不可达平滑降级 (%s)", type(exc).__name__)
        return None
    if not isinstance(data, dict):
        return None
    val = data.get("music")
    return dict(val) if isinstance(val, dict) else None


async def call_music_mcp_op(
    st: Any,
    who: auth.Principal,
    *,
    op: str,
    limit: int = 20,
    days: int = 30,
    direction: str = "",
    song_id: str = "",
    lyrics: Any = "",
    note: str = "",
    position: str = "next",
    source: str = "",
    q: str = "",
    ref: str = "",
    title: str = "",
    artist: str = "",
    album: str = "",
    cover_of: str = "",
    why: str = "",
    duration: float | None = None,
    confirmed: bool = False,
    action: str = "",
    seconds: float = 0,
    volume: float = 0.5,
    kind: str = "",
    variant: str = "",
    subject: str = "",
    style: str = "",
    cast: dict[str, list[str] | None] | list[str] | None = None,
    count: str | None = None,
    favorites: list[str] | None = None,
    style_pool: list[str] | None = None,
    moment: bool | None = None,
    auto_favorites: bool | None = None,
    album_reuse: bool | None = None,
    segments: dict[str, Any] | None = None,
    refs: Any = None,
    auto_all: bool | None = None,
    image_id: int | None = None,
    about_user: str | None = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_MCP_OP_TIMEOUT,
) -> dict[str, Any]:
    """统一执行 `hakoniwa_nijika_music` 全部 13 个 MCP 操作（进程内 / HTTP 双模）。"""
    music_mcp.check_nijika_scope(who)
    eff_settings = _resolve_settings(settings, st=st)
    eff_now = _resolve_now_dt(st, eff_settings)
    act = (op or "").strip().lower()

    # 核心侧主权守卫：AI 挑歌需要用户画像块时，由核心侧经注册钩子预取，避免 music_mcp 反向耦合 portrait/daytalk
    eff_about_user = about_user
    if (
        eff_about_user is None
        and act == "pick"
        and not (song_id or "").strip()
        and not music_mcp._pick_named_song(song_id=song_id, title=title, ref=ref, q=q)  # noqa: SLF001
        and _CORE_PORTRAIT_BLOCK_FN is not None
        and getattr(st, "pool", None) is not None
        and getattr(st, "sealer", None) is not None
    ):
        try:
            async with st.pool.acquire() as conn:
                eff_about_user = str(await _CORE_PORTRAIT_BLOCK_FN(conn, st.sealer, eff_now) or "")
        except Exception as exc:  # noqa: BLE001
            log.warning("music_runtime_adapter: 预取用户画像降级 (%s)", type(exc).__name__)
            eff_about_user = ""

    base_url = _internal_url(eff_settings)
    if not base_url:
        return await music_mcp.nijika_music_op(
            _resolve_local_state(st, eff_settings),
            who,
            op=op,
            limit=limit,
            days=days,
            direction=direction,
            song_id=song_id,
            lyrics=lyrics,
            note=note,
            position=position,
            source=source,
            q=q,
            ref=ref,
            title=title,
            artist=artist,
            album=album,
            cover_of=cover_of,
            why=why,
            duration=duration,
            confirmed=confirmed,
            action=action,
            seconds=seconds,
            volume=volume,
            kind=kind,
            variant=variant,
            subject=subject,
            style=style,
            cast=cast,
            count=count,
            favorites=favorites,
            style_pool=style_pool,
            moment=moment,
            auto_favorites=auto_favorites,
            album_reuse=album_reuse,
            segments=segments,
            refs=refs,
            auto_all=auto_all,
            image_id=image_id,
            about_user=eff_about_user,
            now_dt=eff_now,
        )

    tok = _internal_token(eff_settings)
    headers = {INTERNAL_TOKEN_HEADER: tok} if tok else {}
    eff_transport = _resolve_transport(transport, st=st)
    req_body: dict[str, Any] = {
        "principal": _serialize_principal(who),
        "op": op,
        "limit": int(limit or 20),
        "days": int(days or 30),
        "direction": direction,
        "song_id": song_id,
        "lyrics": lyrics,
        "note": note,
        "position": position,
        "source": source,
        "q": q,
        "ref": ref,
        "title": title,
        "artist": artist,
        "album": album,
        "cover_of": cover_of,
        "why": why,
        "duration": duration,
        "confirmed": bool(confirmed),
        "action": action,
        "seconds": float(seconds or 0),
        "volume": float(volume if volume is not None else 0.5),
        "kind": kind,
        "variant": variant,
        "subject": subject,
        "style": style,
        "cast": cast,
        "count": count,
        "favorites": favorites,
        "style_pool": style_pool,
        "moment": moment,
        "auto_favorites": auto_favorites,
        "album_reuse": album_reuse,
        "segments": segments,
        "refs": refs,
        "auto_all": auto_all,
        "image_id": image_id,
        "about_user": eff_about_user or "",
        "now": eff_now.isoformat(),
    }
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post("/internal/music/mcp-op", json=req_body, headers=headers)
    except httpx.TimeoutException as exc:
        raise MusicAdapterError("Music 独立服务响应超时，请稍后重试", status_code=504, code="music_timeout") from exc
    except httpx.HTTPError as exc:
        raise MusicAdapterError(
            f"Music 独立服务不可达（{type(exc).__name__}）",
            status_code=503,
            code="music_unreachable",
        ) from exc

    if resp.status_code != 200:
        code, detail = _extract_error_info(resp)
        if resp.status_code == 403 and code == "forbidden":
            raise PermissionError(detail)
        if resp.status_code == 400 and code == "invalid":
            raise ValueError(detail)
        raise MusicAdapterError(detail, status_code=resp.status_code, code=code)

    try:
        out = resp.json()
    except ValueError as exc:
        raise MusicAdapterError("Music 独立服务返回了非法 JSON", status_code=502, code="music_bad_gateway") from exc

    if not isinstance(out, dict):
        raise MusicAdapterError("Music 独立服务返回格式异常", status_code=502, code="music_bad_gateway")
    return out


async def run_music_routine_ingest(
    conn: asyncpg.Connection,
    st: Any,
    action: dict[str, Any],
    *,
    owner: str,
    day: date,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_ROUTINE_TIMEOUT,
) -> dict[str, Any]:
    """执行 Music 域影音例行带歌动作（进程内 / HTTP 双模）。"""
    eff_settings = _resolve_settings(settings, st=st)
    base_url = _internal_url(eff_settings)
    if not base_url:
        return await music_mcp.run_music_routine_ingest_local(
            conn,
            _resolve_local_state(st, eff_settings),
            action,
            owner=owner,
            day=day,
        )

    tok = _internal_token(eff_settings)
    headers = {INTERNAL_TOKEN_HEADER: tok} if tok else {}
    eff_transport = _resolve_transport(transport, st=st)
    req_body = {"action": action, "owner": owner, "day": day.isoformat()}
    op = str(action.get("op") or "music_ingest").strip().lower()
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post("/internal/music/routine-ingest", json=req_body, headers=headers)
    except httpx.TimeoutException:
        return {"ok": False, "op": op, "error": "Music 独立服务响应超时", "unavailable": True}
    except httpx.HTTPError as exc:
        return {
            "ok": False,
            "op": op,
            "error": f"Music 独立服务不可达（{type(exc).__name__}）",
            "unavailable": True,
        }

    if resp.status_code != 200:
        _code, detail = _extract_error_info(resp)
        return {"ok": False, "op": op, "error": detail, "unavailable": resp.status_code >= 500}

    try:
        data = resp.json()
    except ValueError:
        return {"ok": False, "op": op, "error": "Music 独立服务返回了非法 JSON", "unavailable": True}
    return data if isinstance(data, dict) else {"ok": False, "op": op, "error": "Music 独立服务返回格式异常"}
