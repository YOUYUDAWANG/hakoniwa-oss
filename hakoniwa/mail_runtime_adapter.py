"""Mail 实时能力边界适配器（Step 5.5 PR 4：全部 5 个消费 App 主仓解耦接缝的收官拼图）。

职责：
1. 统一封装全部核心 → Mail 实时调用边界：
   - 8 个邮箱 MCP 工具操作（`call_mail_mcp_op` + `sync_threads` 供 `mcp_tools.py` 调用）；
   - 拍板卡动作（`check_mail_done_ids` / `execute_mail_done` / `reopen_mail_done` 供 `card_actions.py` 调用）；
   - 投影聚合与健康探针（`today_summary` / `info_today` / `mailbox_today` / `mail_health_probe`）；
   - 事件驱动线索同步与缓存失效（`sync_threads` / `invalidate_sync_cache` 供 `events.py` 与 `mcp_tools.py` 调用）。
2. 双模无缝切换：
   - 默认模式（`settings.mail_internal_url` 为空）：零开销进程内直调 `mail_mcp`，100% 保持现网行为；
   - 独立服务模式（`settings.mail_internal_url` 非空）：通过带 `X-Hakoniwa-Internal-Token` 的内部 HTTP POST 调用
     `${mail_internal_url}/internal/mail/*`，超时可控；投影、探针与同步/缓存失效在远端不可达时平滑降级，绝不拖死核心主链。
3. 绝对安全铁闸：本适配器严禁暴露任何 `send` / `queue_send` / `flush_due_queued` 入口；真实发信永远只存在于面向主人的
   `@api("mail", owner_only=True)` 外部路由。
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime
from decimal import Decimal
import logging
from types import SimpleNamespace
from typing import Any

import asyncpg
import httpx

from . import auth, domain_registry, jobs_registry, mail_mcp
from .config import Settings, get_settings
from .mail import MailError
from .seal import Sealer

log = logging.getLogger("hakoniwa.mail_runtime_adapter")

INTERNAL_TOKEN_HEADER = "X-Hakoniwa-Internal-Token"
DEFAULT_MCP_OP_TIMEOUT = 30.0
DEFAULT_CARD_ACTION_TIMEOUT = 15.0
DEFAULT_PROJECTION_TIMEOUT = 5.0
DEFAULT_SYNC_TIMEOUT = 10.0
DEFAULT_CACHE_TIMEOUT = 3.0

_RUNTIME_STATE: Any = None
_FORBIDDEN_OP_TOKENS = ("send", "flush", "queue")


class MailAdapterError(Exception):
    """Mail 实时能力边界统一异常（屏蔽底层 MailError 与远端 HTTP 错误细节）。"""

    def __init__(self, message: str, *, status_code: int = 400, code: str = "mail") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


def set_runtime_state(st: Any) -> None:
    """由启动层/测试层绑定共享运行时状态（settings / pool / sealer / 测试 transport），避免反向导入 http_core。"""
    global _RUNTIME_STATE
    _RUNTIME_STATE = st


def normalize_routes_op(op: str) -> str:
    return mail_mcp.normalize_routes_op(op)


def _resolve_settings(settings: Settings | None = None, st: Any = None) -> Settings:
    if settings is not None:
        return settings
    if st is not None and getattr(st, "settings", None) is not None:
        return st.settings
    if _RUNTIME_STATE is not None and getattr(_RUNTIME_STATE, "settings", None) is not None:
        return _RUNTIME_STATE.settings
    return get_settings()


def _internal_url(settings: Settings) -> str:
    return str(getattr(settings, "mail_internal_url", "") or "").strip().rstrip("/")


def _internal_token(settings: Settings) -> str:
    raw = getattr(settings, "mail_internal_token", "")
    if hasattr(raw, "get_secret_value"):
        return str(raw.get_secret_value() or "").strip()
    return str(raw or "").strip()


def _headers(settings: Settings) -> dict[str, str]:
    tok = _internal_token(settings)
    return {INTERNAL_TOKEN_HEADER: tok} if tok else {}


def _resolve_transport(
    transport: httpx.AsyncBaseTransport | None,
    st: Any = None,
) -> httpx.AsyncBaseTransport | None:
    if transport is not None:
        return transport
    if st is not None:
        t = getattr(st, "mail_internal_transport", None)
        if t is not None:
            return t
    if _RUNTIME_STATE is not None:
        return getattr(_RUNTIME_STATE, "mail_internal_transport", None)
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
        google_transport=getattr(eff_st, "google_transport", None),
        llm_transport=getattr(eff_st, "llm_transport", None),
        mail_internal_transport=getattr(eff_st, "mail_internal_transport", None),
    )


def _serialize_principal(who: auth.Principal) -> dict[str, Any]:
    return {
        "kind": str(who.kind),
        "name": str(who.name),
        "scopes": sorted(str(s) for s in (who.scopes or ())),
        "via": str(who.via or "key"),
        "key_id": who.key_id,
    }


def _json_safe(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_safe(v) for v in value]
    return value


def _extract_error_info(resp: httpx.Response) -> tuple[str, str]:
    try:
        data = resp.json()
    except ValueError:
        data = None
    if isinstance(data, dict):
        code = str(data.get("error") or "mail_remote_error").strip()
        detail = str(data.get("detail") or data.get("message") or f"Mail 服务返回 HTTP {resp.status_code}").strip()
        return code, detail
    return "mail_remote_error", f"Mail 服务返回 HTTP {resp.status_code}"


# ---------- 1. MCP 工具操作边界（零发信红线） ----------


async def call_mail_mcp_op(
    st: Any,
    who: auth.Principal,
    *,
    op: str,
    params: dict[str, Any] | None = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_MCP_OP_TIMEOUT,
) -> dict[str, Any]:
    """统一执行邮箱域 MCP 操作（进程内 / HTTP 双模；严禁暴露任何发信/出队操作）。"""
    act = (op or "").strip().lower()
    if any(tok in act for tok in _FORBIDDEN_OP_TOKENS):
        raise PermissionError("内部邮箱通道严禁任何发信/出队操作；真实发信仅限本人外部路由")

    eff_settings = _resolve_settings(settings, st=st)
    eff_params = dict(params or {})
    if act == "search" and not eff_params.get("origin"):
        eff_params["origin"] = str(getattr(eff_settings, "origin", "") or "")

    base_url = _internal_url(eff_settings)
    if not base_url:
        try:
            return await mail_mcp.mail_mcp_op_local(
                _resolve_local_state(st, eff_settings),
                who,
                op=act,
                params=eff_params,
            )
        except MailError as exc:
            raise MailAdapterError(str(exc), status_code=400, code="mail") from exc

    # 独立服务模式：核心侧先做快速作用域检查，避免无效网络往返
    if act == "draft":
        auth.require(who, "mail_draft")
    else:
        auth.require(who, "mail")

    eff_transport = _resolve_transport(transport, st=st)
    req_body = {
        "principal": _serialize_principal(who),
        "op": act,
        "params": _json_safe(eff_params),
    }
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post("/internal/mail/mcp-op", json=req_body, headers=_headers(eff_settings))
    except httpx.TimeoutException as exc:
        raise MailAdapterError("Mail 独立服务响应超时，请稍后重试", status_code=504, code="mail_timeout") from exc
    except httpx.HTTPError as exc:
        raise MailAdapterError(
            f"Mail 独立服务不可达（{type(exc).__name__}）",
            status_code=503,
            code="mail_unreachable",
        ) from exc

    if resp.status_code != 200:
        code, detail = _extract_error_info(resp)
        if resp.status_code == 403 and code == "forbidden":
            raise PermissionError(detail)
        if resp.status_code == 400 and code == "invalid":
            raise ValueError(detail)
        raise MailAdapterError(detail, status_code=resp.status_code, code=code)

    try:
        out = resp.json()
    except ValueError as exc:
        raise MailAdapterError("Mail 独立服务返回了非法 JSON", status_code=502, code="mail_bad_gateway") from exc

    if not isinstance(out, dict):
        raise MailAdapterError("Mail 独立服务返回格式异常", status_code=502, code="mail_bad_gateway")
    return out


# ---------- 2. 拍板卡动作边界（mail_done / mail_reopen / 只读校验） ----------


async def _post_card_action(
    req_body: dict[str, Any],
    *,
    st: Any = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_CARD_ACTION_TIMEOUT,
) -> dict[str, Any]:
    eff_settings = _resolve_settings(settings, st=st)
    base_url = _internal_url(eff_settings)
    eff_transport = _resolve_transport(transport, st=st)
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post("/internal/mail/card-action", json=req_body, headers=_headers(eff_settings))
    except httpx.TimeoutException as exc:
        raise MailAdapterError("Mail 独立服务响应超时，请核对邮件待办状态后重试", status_code=504, code="mail_timeout") from exc
    except httpx.HTTPError as exc:
        raise MailAdapterError(
            f"Mail 独立服务不可达，无法处理邮件待办（{type(exc).__name__}）",
            status_code=503,
            code="mail_unreachable",
        ) from exc

    if resp.status_code != 200:
        code, detail = _extract_error_info(resp)
        raise MailAdapterError(detail, status_code=resp.status_code, code=code)

    try:
        data = resp.json()
    except ValueError as exc:
        raise MailAdapterError("Mail 独立服务返回了非法 JSON", status_code=502, code="mail_bad_gateway") from exc
    if not isinstance(data, dict) or not data.get("ok"):
        raise MailAdapterError(str((data or {}).get("detail") or (data or {}).get("error") or "邮件待办操作未成功"))
    return data


async def check_mail_done_ids(
    conn: asyncpg.Connection,
    ids: list[str],
    *,
    st: Any = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_CARD_ACTION_TIMEOUT,
) -> set[str]:
    """校验给定邮件 ID 集合中哪些存在未结办的 mail_info 待办（进程内 / HTTP 双模）。"""
    clean = [str(x).strip() for x in ids if str(x).strip()]
    if not clean:
        return set()
    eff_settings = _resolve_settings(settings, st=st)
    if not _internal_url(eff_settings):
        return await mail_mcp.check_mail_done_ids_local(conn, clean)
    data = await _post_card_action(
        {"kind": "check_done", "ids": clean},
        st=st,
        settings=eff_settings,
        transport=transport,
        timeout=timeout,
    )
    raw = data.get("open_ids")
    return {str(x) for x in raw if str(x or "").strip()} if isinstance(raw, list) else set()


async def execute_mail_done(
    conn: asyncpg.Connection,
    ids: list[str],
    *,
    st: Any = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_CARD_ACTION_TIMEOUT,
) -> int:
    """将一批邮件待办标为已完成（进程内 / HTTP 双模）。"""
    clean = [str(x).strip() for x in ids if str(x).strip()]
    if not clean:
        return 0
    eff_settings = _resolve_settings(settings, st=st)
    if not _internal_url(eff_settings):
        return await mail_mcp.execute_mail_done_local(conn, clean)
    data = await _post_card_action(
        {"kind": "done", "ids": clean},
        st=st,
        settings=eff_settings,
        transport=transport,
        timeout=timeout,
    )
    return int(data.get("marked") or 0)


async def reopen_mail_done(
    conn: asyncpg.Connection,
    ids: list[str],
    *,
    st: Any = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_CARD_ACTION_TIMEOUT,
) -> int:
    """撤销 mail_done：重开一批邮件待办（进程内 / HTTP 双模）。"""
    clean = [str(x).strip() for x in ids if str(x).strip()]
    if not clean:
        return 0
    eff_settings = _resolve_settings(settings, st=st)
    if not _internal_url(eff_settings):
        return await mail_mcp.reopen_mail_done_local(conn, clean)
    data = await _post_card_action(
        {"kind": "reopen", "ids": clean},
        st=st,
        settings=eff_settings,
        transport=transport,
        timeout=timeout,
    )
    return int(data.get("reopened") or 0)


# ---------- 3. 投影聚合与健康探针（远端不可达时优雅降级，绝不拖死核心主链） ----------


async def _post_projection(
    req_body: dict[str, Any],
    *,
    fallback: dict[str, Any],
    st: Any = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_PROJECTION_TIMEOUT,
) -> dict[str, Any]:
    eff_settings = _resolve_settings(settings, st=st)
    base_url = _internal_url(eff_settings)
    eff_transport = _resolve_transport(transport, st=st)
    kind = str(req_body.get("kind") or "projection")
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post("/internal/mail/projection", json=req_body, headers=_headers(eff_settings))
        if resp.status_code != 200:
            code, detail = _extract_error_info(resp)
            log.warning(
                "mail_runtime_adapter: projection(%s) 远端降级 (status=%s code=%s detail=%s)",
                kind,
                resp.status_code,
                code,
                detail[:120],
            )
            return dict(fallback)
        data = resp.json()
    except (httpx.HTTPError, OSError, ValueError) as exc:
        log.warning("mail_runtime_adapter: projection(%s) 不可达平滑降级 (%s)", kind, type(exc).__name__)
        return dict(fallback)
    payload = data.get("data") if isinstance(data, dict) else None
    return dict(payload) if isinstance(payload, dict) else dict(fallback)


async def today_summary(
    conn: asyncpg.Connection,
    sealer: Sealer,
    today_d: date,
    *,
    st: Any = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_PROJECTION_TIMEOUT,
) -> dict[str, Any]:
    """首页 /api/today 邮箱合集（进程内 / HTTP 双模；远端不可达时平滑降级为空结构）。"""
    eff_settings = _resolve_settings(settings, st=st)
    if not _internal_url(eff_settings):
        return await mail_mcp.today_projection_local(conn, sealer, today_d)
    return await _post_projection(
        {"kind": "today", "today": today_d.isoformat()},
        fallback={"pending": [], "unsure": [], "reauth": [], "todo": [], "todo_total": 0, "todo_more": 0},
        st=st,
        settings=eff_settings,
        transport=transport,
        timeout=timeout,
    )


async def info_today(
    conn: asyncpg.Connection,
    sealer: Sealer,
    today_d: date,
    *,
    st: Any = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_PROJECTION_TIMEOUT,
) -> dict[str, Any]:
    eff_settings = _resolve_settings(settings, st=st)
    if not _internal_url(eff_settings):
        return await mail_mcp.info_today_local(conn, sealer, today_d)
    return await _post_projection(
        {"kind": "info_today", "today": today_d.isoformat()},
        fallback={"todo": [], "todo_total": 0, "todo_more": 0},
        st=st,
        settings=eff_settings,
        transport=transport,
        timeout=timeout,
    )


async def mailbox_today(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    st: Any = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_PROJECTION_TIMEOUT,
) -> dict[str, Any]:
    eff_settings = _resolve_settings(settings, st=st)
    if not _internal_url(eff_settings):
        return await mail_mcp.mailbox_today_local(conn, sealer)
    return await _post_projection(
        {"kind": "mailbox_today"},
        fallback={"pending": [], "unsure": [], "reauth": []},
        st=st,
        settings=eff_settings,
        transport=transport,
        timeout=timeout,
    )


async def mail_health_probe(
    conn: asyncpg.Connection,
    stale_after: float,
    *,
    st: Any = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_PROJECTION_TIMEOUT,
) -> dict[str, Any]:
    """`/health/deep` 邮箱账号同步探针（进程内 / HTTP 双模；远端不可达时平滑降级）。"""
    eff_settings = _resolve_settings(settings, st=st)
    if not _internal_url(eff_settings):
        return await mail_mcp.health_probe_local(conn, stale_after)
    return await _post_projection(
        {"kind": "health", "stale_after": float(stale_after)},
        fallback={"total": 0, "ok_cnt": 0, "stale_errors": 0, "mail_age": None},
        st=st,
        settings=eff_settings,
        transport=transport,
        timeout=timeout,
    )


def install_remote_projection_providers() -> None:
    """将双模投影与健康探针注册到 `domain_registry` / `jobs_registry`（默认空 URL 时仍零开销走进程内）。"""
    domain_registry.register_mail_projection_provider(
        info_today_fn=info_today,
        mailbox_today_fn=mailbox_today,
    )
    jobs_registry.register_mail_health_probe(mail_health_probe)


# ---------- 4. 线索同步与缓存失效（事件联动边界，远端不可达平滑降级） ----------


async def sync_threads(
    conn: asyncpg.Connection,
    *,
    account: str | None = None,
    thread_key: str | None = None,
    sealer: Sealer | None = None,
    allow_watermark_skip: bool = False,
    st: Any = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_SYNC_TIMEOUT,
) -> bool:
    """刷新 `mail_threads` 投影（进程内直调 `mail_threads.sync_threads`；远端模式 POST `/internal/mail/threads/sync`）。"""
    eff_settings = _resolve_settings(settings, st=st)
    base_url = _internal_url(eff_settings)
    if not base_url:
        await mail_mcp.sync_threads_local(
            conn,
            account=account,
            thread_key=thread_key,
            sealer=sealer,
            allow_watermark_skip=allow_watermark_skip,
        )
        return True

    eff_transport = _resolve_transport(transport, st=st)
    req_body = {
        "account": account,
        "thread_key": thread_key,
        "allow_watermark_skip": bool(allow_watermark_skip),
    }
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post("/internal/mail/threads/sync", json=req_body, headers=_headers(eff_settings))
        if resp.status_code != 200:
            code, detail = _extract_error_info(resp)
            log.warning(
                "mail_runtime_adapter: threads/sync 远端降级 (status=%s code=%s detail=%s)",
                resp.status_code,
                code,
                detail[:120],
            )
            return False
        return True
    except (httpx.HTTPError, OSError, ValueError) as exc:
        log.warning("mail_runtime_adapter: threads/sync 不可达平滑降级 (%s)", type(exc).__name__)
        return False


async def invalidate_sync_cache_async(
    *,
    st: Any = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_CACHE_TIMEOUT,
) -> bool:
    """使邮箱会话同步水位缓存失效（进程内直清；远端模式 POST `/internal/mail/cache/invalidate`）。"""
    eff_settings = _resolve_settings(settings, st=st)
    base_url = _internal_url(eff_settings)
    if not base_url:
        mail_mcp.invalidate_sync_cache_local()
        return True

    eff_transport = _resolve_transport(transport, st=st)
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post("/internal/mail/cache/invalidate", json={}, headers=_headers(eff_settings))
        if resp.status_code != 200:
            log.warning("mail_runtime_adapter: cache/invalidate 远端降级 (status=%s)", resp.status_code)
            return False
        return True
    except (httpx.HTTPError, OSError, ValueError) as exc:
        log.warning("mail_runtime_adapter: cache/invalidate 不可达平滑降级 (%s)", type(exc).__name__)
        return False


def invalidate_sync_cache(
    *,
    st: Any = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_CACHE_TIMEOUT,
) -> None:
    """同步版缓存失效钩子（供 `events.set_jimoty_deliver_hooks` 调用）：进程内直清，远端异步派发不阻塞。"""
    eff_st = st if st is not None else _RUNTIME_STATE
    eff_settings = _resolve_settings(settings, st=eff_st)
    if not _internal_url(eff_settings):
        mail_mcp.invalidate_sync_cache_local()
        return

    async def _run() -> None:
        await invalidate_sync_cache_async(
            st=eff_st,
            settings=eff_settings,
            transport=transport,
            timeout=timeout,
        )

    brain = getattr(eff_st, "brain", None) if eff_st is not None else None
    spawn = getattr(brain, "spawn", None) if brain is not None else None
    if spawn is not None:
        spawn(_run)
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    loop.create_task(_run())
