"""Cinema 实时能力边界适配器（Step 5.2 PR 3：核心与 Cinema 域的最后一道解耦接缝）。

职责：
1. 统一封装全部核心 → Cinema 实时入点：
   - `watching_now(...)`（供 `nijika_bridge.py` 脉搏头调用）；
   - `call_cinema_mcp_op(...)`（供 `mcp_tools.py` / `nijika_mcp.py` 调）；
   - `execute_cinema_maintain(...)` / `undo_cinema_maintain(...)`（供 `card_actions.py` 调）；
   - `run_cinema_media_routine(...)`（供 `media_routines.py` 调）；
   - `dispatch_cinema_discovery(...)`（供 `brain/schedule.py` 调）；
   - `scrub_cinema_text(...)` / `slim_emby_detail(...)`（供 `mcp_tools.py` / `nijika_mcp.py` 脱敏与兼容调用）。
2. 双模无缝切换：
   - 默认模式（`settings.cinema_internal_url` 为空）：直接进程内调用 `cinema*`，零网络开销、100% 保持现网行为；
   - 独立服务模式（`settings.cinema_internal_url` 非空）：通过带 `X-Hakoniwa-Internal-Token` 的内部 HTTP POST 调用
     `${cinema_internal_url}/internal/cinema/*`，超时可控；`watching_now` 与 `discovery-tick` 不可达时平滑降级绝不拖死主脑。
3. 核心侧主权守卫：独立服务模式下，`maintain` / `popular` 返回的结构化 `card_proposal` 载荷由核心侧经
   `domain_registry.get_maintain_card_bridge()` 加密落盘至核心拍板卡表；`op=routine` 始终由核心 `routines` 承接。
"""

from __future__ import annotations

from datetime import date, datetime
import logging
import re
from types import SimpleNamespace
from typing import Any

import asyncpg
import httpx

from . import auth, cinema, cinema_curator, cinema_discovery, cinema_mcp, clock, domain_registry
from .config import Settings, get_settings

log = logging.getLogger("hakoniwa.cinema_runtime_adapter")

INTERNAL_TOKEN_HEADER = "X-Hakoniwa-Internal-Token"
DEFAULT_WATCHING_NOW_TIMEOUT = 3.0
DEFAULT_MCP_OP_TIMEOUT = 120.0
DEFAULT_MAINTAIN_TIMEOUT = 120.0
DEFAULT_ROUTINE_TIMEOUT = 120.0
DEFAULT_DISCOVERY_TIMEOUT = 5.0

_RAW_LINK_RX = re.compile(r"(?:magnet:|ed2k://|https?://)\S+", re.I)
_PASS_CODE_RX = re.compile(r"(?:提取码|访问码|密码|pass(?:word)?|pwd|code)\s*[:：=]?\s*[A-Za-z0-9]{4}\b", re.I)
_BARE_HASH_RX = re.compile(r"\b(?:[0-9a-fA-F]{40}|[A-Z2-7]{32})\b")

_RUNTIME_STATE: Any = None
_CORE_BUSY_RUN_ID_FN: Any = None
_CORE_ROUTINE_HANDLER: Any = None

_ROUTINE_ALIASES = frozenset({"routine", "routines", "media_routine", "teach", "schedule_media"})
_CARD_PROPOSAL_OPS = frozenset({
    "maintain", "curate", "reidentify", "fill_missing", "auto_subtitle",
    "catchup", "propose_upgrade", "propose_cleanup",
    "popular", "popular_status", "popular_set", "hot", "popularsubscribe",
})


class CinemaAdapterError(Exception):
    """Cinema 实时能力边界统一异常（屏蔽底层 Cinema/Media 异常与远端 HTTP 错误细节）。"""

    def __init__(self, message: str, *, status_code: int = 400, code: str = "cinema") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


def set_runtime_state(st: Any) -> None:
    """由启动层/测试层绑定共享运行时状态（settings / pool / sealer / 测试 transport），避免反向导入 http_core。"""
    global _RUNTIME_STATE
    _RUNTIME_STATE = st


def set_core_hooks(*, busy_run_id_fn: Any = None, routine_handler: Any = None) -> None:
    """由核心编排层（nijika_mcp）注册活跃 run_id 查询与 routines 管理回调，避免循环依赖。"""
    global _CORE_BUSY_RUN_ID_FN, _CORE_ROUTINE_HANDLER
    if busy_run_id_fn is not None:
        _CORE_BUSY_RUN_ID_FN = busy_run_id_fn
    if routine_handler is not None:
        _CORE_ROUTINE_HANDLER = routine_handler


def scrub_cinema_text(raw: Any, *, fallback: str = "", max_len: int = 120) -> str:
    """统一脱敏：剔除裸链接、提取码与裸 Hash，供核心审计与日志复用而无需导入 cinema_media。"""
    s = _RAW_LINK_RX.sub("", str(raw or ""))
    s = _PASS_CODE_RX.sub("", s)
    s = _BARE_HASH_RX.sub("", s)
    s = " ".join(s.split()).strip(" -·|,:：;；")
    return (s or fallback)[:max_len]


def slim_emby_detail(detail: dict[str, Any]) -> dict[str, Any]:
    """裁剪 Emby 详情大图字段（经适配器转发，供核心兼容入口使用）。"""
    return cinema_curator.slim_emby_detail(detail)


def _resolve_settings(settings: Settings | None = None, st: Any = None) -> Settings:
    if settings is not None:
        return settings
    if st is not None and getattr(st, "settings", None) is not None:
        return st.settings
    if _RUNTIME_STATE is not None and getattr(_RUNTIME_STATE, "settings", None) is not None:
        return _RUNTIME_STATE.settings
    return get_settings()


def _internal_url(settings: Settings) -> str:
    return str(getattr(settings, "cinema_internal_url", "") or "").strip().rstrip("/")


def _internal_token(settings: Settings) -> str:
    raw = getattr(settings, "cinema_internal_token", "")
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
        t = getattr(st, "cinema_internal_transport", None)
        if t is not None:
            return t
    if _RUNTIME_STATE is not None:
        return getattr(_RUNTIME_STATE, "cinema_internal_transport", None)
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
        cinema_transport=getattr(eff_st, "cinema_transport", None),
        cinema_media_transport=getattr(eff_st, "cinema_media_transport", None),
        cinema_extras_transport=getattr(eff_st, "cinema_extras_transport", None),
        cinema_internal_transport=getattr(eff_st, "cinema_internal_transport", None),
    )


def _serialize_principal(who: auth.Principal) -> dict[str, Any]:
    return {
        "kind": str(who.kind),
        "name": str(who.name),
        "scopes": sorted(str(s) for s in (who.scopes or ())),
        "via": str(who.via or "key"),
        "key_id": who.key_id,
    }


def _serialize_live_item_ids(
    live_item_ids: set[str] | frozenset[str] | dict[str, set[str]] | None,
) -> Any:
    if live_item_ids is None:
        return None
    if isinstance(live_item_ids, dict):
        return {str(k): sorted(str(x) for x in v) for k, v in live_item_ids.items()}
    return sorted(str(x) for x in live_item_ids)


def _extract_error_info(resp: httpx.Response) -> tuple[str, str]:
    try:
        data = resp.json()
    except ValueError:
        data = None
    if isinstance(data, dict):
        code = str(data.get("error") or "cinema_remote_error").strip()
        detail = str(data.get("detail") or data.get("message") or f"Cinema 服务返回 HTTP {resp.status_code}").strip()
        return code, detail
    return "cinema_remote_error", f"Cinema 服务返回 HTTP {resp.status_code}"


def _resolve_now_dt(st: Any, eff_settings: Settings) -> datetime:
    brain = getattr(st, "brain", None) if st is not None else None
    if brain is not None and hasattr(brain, "now_fn"):
        return brain.now_fn()
    if st is not None and hasattr(st, "now_fn"):
        return st.now_fn()
    return clock.now(getattr(eff_settings, "timezone", None))


async def _persist_deferred_card_proposal(
    st: Any,
    day: date,
    out: dict[str, Any],
) -> dict[str, Any]:
    """将独立 Cinema 服务返回的未落盘 `card_proposal` 在核心侧经 `maintain_card_bridge` 落盘。"""
    bridge = domain_registry.get_maintain_card_bridge()
    if bridge is None:
        return out
    pool = getattr(st, "pool", None)
    sealer = getattr(st, "sealer", None)
    if pool is None or sealer is None:
        return out

    async def _save_one(block: dict[str, Any]) -> dict[str, Any]:
        proposal = block.get("card_proposal")
        if not isinstance(proposal, dict):
            return block
        if block.get("persisted") is True and isinstance(block.get("confirm_item_id"), int):
            return block
        async with pool.acquire() as conn:
            created = await bridge(conn, sealer, day, proposal)
        merged = dict(created)
        for extra_k in ("enabled", "changed"):
            if extra_k in block and extra_k not in merged:
                merged[extra_k] = block[extra_k]
        return merged

    if isinstance(out.get("card_proposal"), dict) and (
        out.get("persisted") is False or out.get("confirm_item_id") is None
    ):
        return await _save_one(out)
    if isinstance(out.get("cleanup_confirm"), dict) and isinstance(out["cleanup_confirm"].get("card_proposal"), dict):
        out = dict(out)
        out["cleanup_confirm"] = await _save_one(out["cleanup_confirm"])
    return out


async def watching_now(
    conn: asyncpg.Connection,
    jst_now: datetime,
    *,
    hours: float = 2,
    live_item_ids: set[str] | frozenset[str] | dict[str, set[str]] | None = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_WATCHING_NOW_TIMEOUT,
) -> str:
    """脉搏头实时观影摘要（进程内 / HTTP 双模；独立服务不可达时平滑降级为空，不拖死主脑）。"""
    eff_settings = _resolve_settings(settings)
    base_url = _internal_url(eff_settings)
    if not base_url:
        return await cinema.watching_now(conn, jst_now, hours=hours, live_item_ids=live_item_ids)

    tok = _internal_token(eff_settings)
    headers = {INTERNAL_TOKEN_HEADER: tok} if tok else {}
    eff_transport = _resolve_transport(transport)
    req_body = {
        "now": jst_now.isoformat(),
        "hours": float(hours),
        "live_item_ids": _serialize_live_item_ids(live_item_ids),
    }
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post("/internal/cinema/watching-now", json=req_body, headers=headers)
        if resp.status_code != 200:
            code, detail = _extract_error_info(resp)
            log.warning(
                "cinema_runtime_adapter: watching-now 远端降级 (status=%s code=%s detail=%s)",
                resp.status_code,
                code,
                detail[:120],
            )
            return ""
        data = resp.json()
    except (httpx.HTTPError, OSError, ValueError) as exc:
        log.warning("cinema_runtime_adapter: watching-now 不可达平滑降级 (%s)", type(exc).__name__)
        return ""
    if not isinstance(data, dict):
        return ""
    return str(data.get("text") or "")


async def call_cinema_mcp_op(
    st: Any,
    who: auth.Principal,
    *,
    op: str,
    title: str = "",
    pick: int = 1,
    limit: int = 0,
    q: str = "",
    season: int | None = None,
    tmdb_id: int | None = None,
    enabled: str | bool | None = None,
    movie: str | bool | None = None,
    tv: str | bool | None = None,
    anime: str | bool | None = None,
    times: str = "",
    weekdays: str = "",
    routine_id: int | None = None,
    action_json: str = "",
    view: str = "",
    item_id: str = "",
    action: str = "",
    sort: str = "",
    watched: str = "",
    genre: str = "",
    year: str = "",
    kind: str = "",
    offset: int = 0,
    mood: str = "",
    max_minutes: int = 0,
    staging_root: str = "",
    library_folder: str = "",
    episode: int | None = None,
    run_id: int | None = None,
    routine_handler: Any = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_MCP_OP_TIMEOUT,
) -> dict[str, Any]:
    """统一执行 `hakoniwa_nijika_cinema` MCP 操作（进程内 / HTTP 双模 + 核心侧拍板卡与例行主权）。"""
    cinema_mcp.check_nijika_scope(who)
    raw_act = (op or "").strip().lower()
    eff_settings = _resolve_settings(settings, st=st)
    eff_routine_handler = routine_handler or _CORE_ROUTINE_HANDLER

    # 影音例行属于核心 `routines` 表主权：无论进程内还是独立服务模式，都在核心侧管理例行表
    # （当立刻执行一拍时，routines.run_media -> media_routines.execute 会再经本适配器把 Cinema 动作发往 Cinema 域）
    if raw_act in _ROUTINE_ALIASES:
        if episode is not None:
            return {"ok": False, "error": "episode 只用于 item 只读查询，不会代为执行其他操作"}
        if eff_routine_handler is None:
            return {"ok": False, "error": "核心影音例行处理器未注册"}
        name = " ".join(str(title or q or "").split())[:100]
        owner = who.actor if who.kind == "owner" else "owner:dev"
        return await eff_routine_handler(
            st,
            owner=owner,
            name=name,
            enabled=enabled,
            times=times,
            weekdays=weekdays,
            routine_id=routine_id,
            action_json=action_json,
            limit=limit,
        )

    eff_run_id = run_id
    if (
        eff_run_id is None
        and raw_act in _CARD_PROPOSAL_OPS
        and _CORE_BUSY_RUN_ID_FN is not None
        and getattr(st, "pool", None) is not None
    ):
        try:
            async with st.pool.acquire() as conn:
                eff_run_id = await _CORE_BUSY_RUN_ID_FN(conn)
        except Exception as exc:  # noqa: BLE001
            log.warning("cinema_runtime_adapter: 获取活跃 run_id 降级 (%s)", type(exc).__name__)
            eff_run_id = None

    eff_now = _resolve_now_dt(st, eff_settings)
    base_url = _internal_url(eff_settings)
    if not base_url:
        return await cinema_mcp.nijika_cinema_op(
            _resolve_local_state(st, eff_settings),
            who,
            op=op,
            title=title,
            pick=pick,
            limit=limit,
            q=q,
            season=season,
            tmdb_id=tmdb_id,
            enabled=enabled,
            movie=movie,
            tv=tv,
            anime=anime,
            times=times,
            weekdays=weekdays,
            routine_id=routine_id,
            action_json=action_json,
            view=view,
            item_id=item_id,
            action=action,
            sort=sort,
            watched=watched,
            genre=genre,
            year=year,
            kind=kind,
            offset=offset,
            mood=mood,
            max_minutes=max_minutes,
            staging_root=staging_root,
            library_folder=library_folder,
            episode=episode,
            run_id=eff_run_id,
            now_dt=eff_now,
            routine_handler=eff_routine_handler,
        )

    tok = _internal_token(eff_settings)
    headers = {INTERNAL_TOKEN_HEADER: tok} if tok else {}
    eff_transport = _resolve_transport(transport, st=st)
    req_body: dict[str, Any] = {
        "principal": _serialize_principal(who),
        "op": op,
        "title": title,
        "pick": int(pick or 1),
        "limit": int(limit or 0),
        "q": q,
        "season": season,
        "tmdb_id": tmdb_id,
        "enabled": enabled,
        "movie": movie,
        "tv": tv,
        "anime": anime,
        "times": times,
        "weekdays": weekdays,
        "routine_id": routine_id,
        "action_json": action_json,
        "view": view,
        "item_id": item_id,
        "action": action,
        "sort": sort,
        "watched": watched,
        "genre": genre,
        "year": year,
        "kind": kind,
        "offset": int(offset or 0),
        "mood": mood,
        "max_minutes": int(max_minutes or 0),
        "staging_root": staging_root,
        "library_folder": library_folder,
        "episode": episode,
        "run_id": eff_run_id,
        "now": eff_now.isoformat(),
    }
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post("/internal/cinema/mcp-op", json=req_body, headers=headers)
    except httpx.TimeoutException as exc:
        raise CinemaAdapterError("Cinema 独立服务响应超时，请稍后重试", status_code=504, code="cinema_timeout") from exc
    except httpx.HTTPError as exc:
        raise CinemaAdapterError(
            f"Cinema 独立服务不可达（{type(exc).__name__}）",
            status_code=503,
            code="cinema_unreachable",
        ) from exc

    if resp.status_code != 200:
        code, detail = _extract_error_info(resp)
        if resp.status_code == 403 and code == "forbidden":
            raise PermissionError(detail)
        if resp.status_code == 400 and code == "invalid":
            raise ValueError(detail)
        raise CinemaAdapterError(detail, status_code=resp.status_code, code=code)

    try:
        out = resp.json()
    except ValueError as exc:
        raise CinemaAdapterError("Cinema 独立服务返回了非法 JSON", status_code=502, code="cinema_bad_gateway") from exc

    if not isinstance(out, dict):
        raise CinemaAdapterError("Cinema 独立服务返回格式异常", status_code=502, code="cinema_bad_gateway")

    return await _persist_deferred_card_proposal(st, eff_now.date(), out)


async def execute_cinema_maintain(
    conn: asyncpg.Connection,
    action: dict[str, Any],
    *,
    actor: str,
    st: Any = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_MAINTAIN_TIMEOUT,
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """执行已拍板的 `cinema_maintain` 整理/热榜动作（进程内 / HTTP 双模）。"""
    eff_settings = _resolve_settings(settings, st=st)
    base_url = _internal_url(eff_settings)
    if not base_url:
        try:
            return await cinema_mcp.execute_cinema_maintain_local(
                conn,
                _resolve_local_state(st, eff_settings),
                action,
                actor=actor,
            )
        except ValueError as exc:
            raise CinemaAdapterError(str(exc), status_code=400, code="cinema_maintain") from exc

    tok = _internal_token(eff_settings)
    headers = {INTERNAL_TOKEN_HEADER: tok} if tok else {}
    eff_transport = _resolve_transport(transport, st=st)
    req_body = {"kind": "execute", "action": action, "actor": actor}
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post("/internal/cinema/maintain", json=req_body, headers=headers)
    except httpx.TimeoutException as exc:
        raise CinemaAdapterError("执行片库整理超时，请核对状态后重试", status_code=504, code="cinema_timeout") from exc
    except httpx.HTTPError as exc:
        raise CinemaAdapterError(
            f"Cinema 独立服务不可达，无法执行片库整理（{type(exc).__name__}）",
            status_code=503,
            code="cinema_unreachable",
        ) from exc

    if resp.status_code != 200:
        code, detail = _extract_error_info(resp)
        raise CinemaAdapterError(detail, status_code=resp.status_code, code=code)

    try:
        data = resp.json()
    except ValueError as exc:
        raise CinemaAdapterError("Cinema 独立服务返回了非法 JSON", status_code=502, code="cinema_bad_gateway") from exc
    if not isinstance(data, dict) or not data.get("ok"):
        raise CinemaAdapterError(str((data or {}).get("detail") or (data or {}).get("error") or "执行片库整理未成功"))
    return (
        str(data.get("message") or ""),
        dict(data.get("undo") or {}),
        dict(data.get("meta") or {}),
    )


async def undo_cinema_maintain(
    conn: asyncpg.Connection,
    undo: dict[str, Any],
    *,
    st: Any = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_MAINTAIN_TIMEOUT,
) -> str:
    """撤销 `cinema_quarantine_restore` / `cinema_popular_off`（进程内 / HTTP 双模）。"""
    eff_settings = _resolve_settings(settings, st=st)
    base_url = _internal_url(eff_settings)
    if not base_url:
        try:
            return await cinema_mcp.undo_cinema_maintain_local(
                conn,
                _resolve_local_state(st, eff_settings),
                undo,
            )
        except ValueError as exc:
            raise CinemaAdapterError(str(exc), status_code=400, code="cinema_maintain_undo") from exc

    tok = _internal_token(eff_settings)
    headers = {INTERNAL_TOKEN_HEADER: tok} if tok else {}
    eff_transport = _resolve_transport(transport, st=st)
    req_body = {"kind": "undo", "undo": undo}
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post("/internal/cinema/maintain", json=req_body, headers=headers)
    except httpx.TimeoutException as exc:
        raise CinemaAdapterError("撤销片库整理超时，请核对状态后重试", status_code=504, code="cinema_timeout") from exc
    except httpx.HTTPError as exc:
        raise CinemaAdapterError(
            f"Cinema 独立服务不可达，无法撤销片库整理（{type(exc).__name__}）",
            status_code=503,
            code="cinema_unreachable",
        ) from exc

    if resp.status_code != 200:
        code, detail = _extract_error_info(resp)
        raise CinemaAdapterError(detail, status_code=resp.status_code, code=code)

    try:
        data = resp.json()
    except ValueError as exc:
        raise CinemaAdapterError("Cinema 独立服务返回了非法 JSON", status_code=502, code="cinema_bad_gateway") from exc
    if not isinstance(data, dict) or not data.get("ok"):
        raise CinemaAdapterError(str((data or {}).get("detail") or (data or {}).get("error") or "撤销片库整理未成功"))
    return str(data.get("message") or "")


async def run_cinema_media_routine(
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
    """执行 Cinema 域影音例行动作（进程内 / HTTP 双模）。"""
    eff_settings = _resolve_settings(settings, st=st)
    base_url = _internal_url(eff_settings)
    if not base_url:
        return await cinema_mcp.run_cinema_media_routine_local(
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
    op = str(action.get("op") or "").strip().lower()
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post("/internal/cinema/routine", json=req_body, headers=headers)
    except httpx.TimeoutException:
        return {"ok": False, "op": op, "error": "Cinema 独立服务响应超时", "unavailable": True}
    except httpx.HTTPError as exc:
        return {
            "ok": False,
            "op": op,
            "error": f"Cinema 独立服务不可达（{type(exc).__name__}）",
            "unavailable": True,
        }

    if resp.status_code != 200:
        _code, detail = _extract_error_info(resp)
        return {"ok": False, "op": op, "error": detail, "unavailable": resp.status_code >= 500}

    try:
        data = resp.json()
    except ValueError:
        return {"ok": False, "op": op, "error": "Cinema 独立服务返回了非法 JSON", "unavailable": True}
    return data if isinstance(data, dict) else {"ok": False, "op": op, "error": "Cinema 独立服务返回格式异常"}


async def trigger_cinema_discovery_tick(
    *,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_DISCOVERY_TIMEOUT,
) -> dict[str, Any]:
    """向独立 Cinema 服务触发一次探索入库队列巡检（不可达时平滑降级不抛异常）。"""
    eff_settings = _resolve_settings(settings)
    base_url = _internal_url(eff_settings)
    if not base_url:
        return {"ok": False, "dispatched": False, "error": "cinema_internal_url_empty"}
    tok = _internal_token(eff_settings)
    headers = {INTERNAL_TOKEN_HEADER: tok} if tok else {}
    eff_transport = _resolve_transport(transport)
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post("/internal/cinema/discovery-tick", json={}, headers=headers)
        if resp.status_code != 200:
            code, detail = _extract_error_info(resp)
            log.warning(
                "cinema_runtime_adapter: discovery-tick 远端降级 (status=%s code=%s detail=%s)",
                resp.status_code,
                code,
                detail[:120],
            )
            return {"ok": False, "dispatched": False, "status_code": resp.status_code, "error": code}
        data = resp.json()
        return data if isinstance(data, dict) else {"ok": True, "dispatched": True}
    except (httpx.HTTPError, OSError, ValueError) as exc:
        log.warning("cinema_runtime_adapter: discovery-tick 不可达平滑降级 (%s)", type(exc).__name__)
        return {"ok": False, "dispatched": False, "error": type(exc).__name__}


def dispatch_cinema_discovery(
    brain: Any,
    *,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_DISCOVERY_TIMEOUT,
) -> None:
    """触发探索入库后台队列巡检（进程内直调 `cinema_discovery.dispatch`；独立服务模式异步 POST 内部端点）。"""
    eff_settings = _resolve_settings(settings, st=brain)
    base_url = _internal_url(eff_settings)
    if not base_url:
        cinema_discovery.dispatch(brain)
        return
    spawn = getattr(brain, "spawn", None)
    if spawn is None:
        return
    eff_transport = _resolve_transport(transport, st=brain)

    async def _run() -> None:
        await trigger_cinema_discovery_tick(settings=eff_settings, transport=eff_transport, timeout=timeout)

    spawn(_run)
