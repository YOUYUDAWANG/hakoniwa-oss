"""箱庭 · 工坊统一接口层（Mac Studio Kettu 主链路 + 轻量会话卡片/插话/看板/心跳接口）。

设计遵守后端规范 1 / 3 / 5 / 7 / 10：
- 权限：全部接口只允许本人会话（`api("sealed", owner_only=True)`），旁观与非授权 key 一律拦在门外；
- 状态：`/api/t3/overview` 与 `/api/t3/board` 返回真实 `sampled_at` 与 `reachable`，连不上设备时照实说，绝不伪造空列表或假成功；
- 纯化：旧 T3 传输/选路/网关层已于 Step 2D P3 彻底退役，现役工坊完全基于 Mac Studio Kettu + `workshop_state` / `workshop_rules` / `workshop_delivery`。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from functools import partial
from typing import Any
from urllib.parse import urlencode

from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import BaseRoute, Route

from . import (
    apns,
    auth as auth_gate,
    card_actions,
    clock as _clk,
    confirm_cards,
    coordinator_protocol,
    db,
    feedback,
    heart,
    http_core,
    nenrin as _nenrin,
    nijika_bridge,
    quota_unified,
    relayed_consent,
    streams,
    t3_board,
    t3_chat_bridge,
    task_execution,
    viewer,
    workshop_delivery,
    workshop_kettu,
    workshop_recall,
    workshop_state,
)
from .workshop_focus import (
    PROJECT_ALIASES,
    canon_project_name as _canon_project_name,
    focused_t3_thread as _focused_t3_thread,
    focus_line_for_subconscious,
)
from .workshop_relay import resolve_origin_chat_thread as _resolve_origin_chat_thread
from .workshop_rules import (
    WorkshopError,
    WorkshopRequestChanged,
    WorkshopUncertainDeliveryError,
    merge_overview_threads as _merge_overview_threads,
    parse_thread_ref,
    resolve_explicit_project_name as _resolve_explicit_project_name,
)

log = logging.getLogger("hakoniwa.t3_workspace")

CONNECT_TIMEOUT = 6.0
CAPSULE_MAX_CHARS = 900
SYNC_INTERVAL_SEC = 25.0
AUTOMATED_PREFIXES = ("虹夏派活", "WSL 派活", "异构复查", "异构审查", "自动复查", "t3-run", "自进化", "每日 T3", "自动收尾", "T3·")

_BOUND_STATE: Any = None
_THREAD_STREAM_EVENTS: dict[str, set[asyncio.Event]] = {}


class T3WorkspaceError(ValueError):
    """请求参数错误（400）。"""


class T3ForbiddenError(PermissionError):
    """只读旁观会话不允许访问工坊工作台（403）。"""


class T3UnreachableError(RuntimeError):
    """连不上 Mac Studio Kettu 工作台（502）。"""


def _require_real_owner(who: Any) -> None:
    if getattr(who, "via", "") == "viewer" or not viewer.writes_allowed():
        raise T3ForbiddenError("只读旁观登录不能查看或接手 T3 工作台")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clip_line(raw: str, max_len: int = 140) -> str:
    s = re.sub(r"\s+", " ", (raw or "")).strip()
    return s if len(s) <= max_len else s[: max_len - 1] + "…"


async def build_project_capsule(
    st: Any,
    project: str,
    task_text: str = "",
    *,
    include_concerns: bool = False,
) -> str:
    """组装精简「项目记忆胶囊」（≤900 字）：仅含年轮项目事实、工程经验 lesson:* 与可选同项目挂念，绝不触碰日记/邮件/健康/财务。"""
    canon = _canon_project_name(project)
    nenrin_lines: list[str] = []
    nenrin_cli = getattr(st, "nenrin", None)
    if nenrin_cli is None and getattr(st, "brain", None) is not None and hasattr(st.brain, "env"):
        try:
            nenrin_cli = st.brain.env().nenrin
        except Exception:  # noqa: BLE001
            nenrin_cli = None
    if nenrin_cli is not None and hasattr(nenrin_cli, "call_tool"):
        try:
            res = await asyncio.wait_for(
                nenrin_cli.call_tool("context_for_task", project=canon, task=(task_text or canon)[:240]),
                timeout=3.5,
            )
            nenrin_lines = await _nenrin.extract_capsule_lines(nenrin_cli, res, limit=4)
        except Exception:  # noqa: BLE001
            nenrin_lines = []

    lesson_lines: list[str] = []
    concern_lines: list[str] = []
    pool = getattr(st, "pool", None)
    sealer = getattr(st, "sealer", None)
    if pool is not None and sealer is not None:
        try:
            async with pool.acquire() as conn:
                if bool(await conn.fetchval("SELECT to_regclass('public.butler_notes') IS NOT NULL")):
                    rows = await conn.fetch(
                        """SELECT key, body FROM butler_notes
                           WHERE key LIKE 'lesson:exec:%' OR key LIKE 'lesson:ux:%'
                           ORDER BY updated_at DESC LIMIT 24"""
                    )
                    proj_tokens = {canon.lower()} | {a.lower() for a, target in PROJECT_ALIASES.items() if target == canon}
                    for r in rows:
                        k = str(r["key"] or "")
                        body = sealer.open(r["body"]) if r["body"] else ""
                        # 本人主聊的复盘可能含私有凭证，不进入编码手的项目资料。
                        if body.startswith(feedback.LESSON_TOPIC_PREFIX):
                            continue
                        hay = f"{k} {body}".lower()
                        if canon == "箱庭" or any(tok in hay for tok in proj_tokens):
                            lesson_lines.append(_clip_line(f"{k}：{body}", 135))
                        if len(lesson_lines) >= 2:
                            break
                if include_concerns and bool(await conn.fetchval("SELECT to_regclass('public.concerns') IS NOT NULL")):
                    raw_c = await heart.listing(conn, sealer, ("open", "waiting"))
                    for c in raw_c:
                        title = str(c.get("title") or "").strip()
                        key_c = str(c.get("key") or "").strip()
                        if canon.lower() in f"{key_c} {title}".lower():
                            note = _clip_line(str(c.get("view") or c.get("why") or c.get("waiting_for") or ""), 80)
                            concern_lines.append(_clip_line(f"{title}" + (f"（{note}）" if note else ""), 125))
                        if len(concern_lines) >= 2:
                            break
        except Exception:  # noqa: BLE001
            pass

    if not (nenrin_lines or lesson_lines or concern_lines):
        return ""

    sections = [f"【箱庭·项目记忆胶囊（{canon} · 自动附带）】"]
    if nenrin_lines:
        sections.append("共同记忆：\n" + "\n".join(f"- {x}" for x in nenrin_lines))
    if lesson_lines:
        sections.append("踩坑经验：\n" + "\n".join(f"- {x}" for x in lesson_lines))
    if concern_lines:
        sections.append("当前挂念：\n" + "\n".join(f"- {x}" for x in concern_lines))
    sections.append("（更多项目事实可调 nenrin MCP context_for_task/search_facts；需要向虹夏交接留话可调 hakoniwa MCP hakoniwa_note_to_nijika。）")
    text = "\n".join(sections)
    return text if len(text) <= CAPSULE_MAX_CHARS else text[: CAPSULE_MAX_CHARS - 1] + "…"


async def api_overview(request: Request, who: Any) -> Response:
    _require_real_owner(who)
    raw_limit = request.query_params.get("limit") if request is not None else None
    try:
        thread_limit = max(20, min(int(raw_limit or 100), 150))
    except ValueError:
        thread_limit = 100
    out = await _gather_overview(thread_limit)
    out.pop("subagents", None)
    return http_core._json(200, out)


async def api_commissions(request: Request, who: Any) -> Response:
    _require_real_owner(who)
    snapshot = workshop_kettu.get_snapshot()
    items = await workshop_delivery.commissions(http_core.state, snapshot, workshop_kettu.ENV_ID)
    return http_core._json(200, {"items": items, "sampled_at": _now_iso(), "online": snapshot["online"]})


async def api_board(request: Request, who: Any) -> Response:
    """全局状态板：各会话按「在跑 / 等你 / 已完成」排好，子代理挂在父会话下（分组在 t3_board 里算）。"""
    _require_real_owner(who)
    ov = await _gather_overview(150, include_subagents=True)
    board = t3_board.build_board(
        ov.get("threads") or [],
        ov.get("subagents") or [],
        environment=ov.get("environment"),
        primary_reachable=bool(ov.get("primary_reachable")),
        peers=ov.get("peers") or [],
        sampled_at=str(ov.get("sampled_at") or ""),
        now=datetime.now(timezone.utc),
    )
    board["configured"] = bool(ov.get("configured"))
    board["reachable"] = bool(ov.get("reachable"))
    if ov.get("detail"):
        board["detail"] = ov["detail"]
    return http_core._json(200, board)


async def _gather_overview(thread_limit: int, *, include_subagents: bool = False) -> dict[str, Any]:
    """汇总 Mac Studio Kettu 实时快照、本地历史投影与自动交付委托列表。"""
    projected_threads = await workshop_state.list_projected_threads(http_core.state, limit=thread_limit)
    merged_threads = _merge_overview_threads([], [], projected_threads, limit=thread_limit)
    kettu_on = workshop_kettu.enabled(http_core.state)
    out: dict[str, Any] = {
        "ok": True,
        "configured": kettu_on,
        "reachable": False,
        "primary_reachable": False,
        "sampled_at": _now_iso(),
        "environment": None,
        "peers": [],
        "pool": {},
        "projects": [],
        "threads": merged_threads,
        "deliveries": await workshop_delivery.overview(http_core.state),
    }
    if not kettu_on:
        out["detail"] = "Mac Studio Kettu 连接尚未启用"
    if include_subagents:
        out["subagents"] = []
    return workshop_kettu.apply_overview(out, merge_threads_fn=_merge_overview_threads, thread_limit=thread_limit)


async def _read_thread_unified(
    st: Any,
    thread_ref: str,
    *,
    environment: str = "",
    include_diff: bool = True,
    max_messages: int = 60,
    before: str | None = None,
    full_text: bool = False,
) -> dict[str, Any]:
    """读取 Mac Studio Kettu 单条会话完整详情。"""
    del before, full_text
    if workshop_kettu.is_target(st, thread_ref, environment):
        try:
            return await workshop_kettu.read_detail(thread_ref, include_diff=include_diff, max_messages=max_messages)
        except RuntimeError as exc:
            raise WorkshopError(str(exc)) from exc
    raise WorkshopError("旧 T3 传输层已退役，请改用 Mac Studio Kettu 会话")


async def _send_thread_unified(
    st: Any,
    thread_ref: str,
    message: str,
    *,
    environment: str = "",
    mode: str = "auto",
) -> dict[str, Any]:
    """向 Mac Studio Kettu 会话发送消息。"""
    if workshop_kettu.is_target(st, thread_ref, environment):
        try:
            return await workshop_kettu.send_message(thread_ref, message, mode=mode)
        except RuntimeError as exc:
            raise WorkshopError(str(exc)) from exc
    raise WorkshopError("旧 T3 传输层已退役，请改用 Mac Studio Kettu 会话")


def _is_missing_workshop_thread_error(msg: str) -> bool:
    s = str(msg or "").strip()
    low = s.lower()
    if not s or "离线" in s or "offline" in low or "method not found" in low or "unknown method" in low:
        return False
    return (
        ("找不到" in s and ("会话" in s or "thread" in low))
        or ("未找到" in s and ("会话" in s or "thread" in low))
        or "会话不存在" in s
        or "thread not found" in low
        or "session not found" in low
        or "no such thread" in low
        or "no such session" in low
        or "unknown thread" in low
        or "unknown session" in low
    )


async def api_thread_detail(request: Request, who: Any) -> Response:
    _require_real_owner(who)
    tid = (request.path_params.get("thread_id") or "").strip()
    if not tid:
        raise T3WorkspaceError("缺少会话编号")
    env_hint = (request.query_params.get("env") or "").strip()
    include_diff = (request.query_params.get("include_diff") or "1").strip().lower() not in ("0", "false", "no")
    try:
        max_messages = max(1, min(int(request.query_params.get("max_messages") or 60), 120))
    except ValueError:
        max_messages = 60
    before = (request.query_params.get("before") or "").strip() if "before" in request.query_params else None
    if before == "":
        raise T3WorkspaceError("分页游标 before 不能为空")
    full_text = (request.query_params.get("full_text") or "0").strip().lower() in ("1", "true", "yes")
    try:
        out = await _read_thread_unified(
            http_core.state,
            tid,
            environment=env_hint,
            include_diff=include_diff,
            max_messages=max_messages,
            before=before,
            full_text=full_text,
        )
    except WorkshopError as exc:
        msg = str(exc)
        if _is_missing_workshop_thread_error(msg):
            return http_core._json(404, {"error": "thread_not_found", "detail": msg})
        return http_core._json(502, {"error": "t3_thread", "detail": msg})
    return http_core._json(200, out)


def _default_attachment_caption(raw_atts: list[dict[str, Any]] | None) -> str:
    atts = raw_atts or []
    if any(str(a.get("mimeType") or a.get("mime_type") or "").startswith("video/") for a in atts if isinstance(a, dict)):
        return "请看附上的视频"
    if any(str(a.get("mimeType") or a.get("mime_type") or "").startswith("image/") or str(a.get("type") or "") == "image" for a in atts if isinstance(a, dict)):
        return "请看附上的图片"
    return "请看附上的附件"


async def api_thread_send(request: Request, who: Any) -> Response:
    _require_real_owner(who)
    tid = (request.path_params.get("thread_id") or "").strip()
    body = await http_core._body(request)
    msg = str(body.get("message") or "").strip()
    mode = str(body.get("mode") or "auto").strip().lower()
    env_hint = str(body.get("environment_id") or body.get("environment") or "").strip()
    raw_atts = body.get("attachments") if isinstance(body.get("attachments"), list) else None
    if not tid or (not msg and not raw_atts):
        raise T3WorkspaceError("请填写要发送的内容")
    try:
        out = await _send_thread_unified(
            http_core.state,
            tid,
            msg or _default_attachment_caption(raw_atts),
            environment=env_hint,
            mode=mode,
        )
    except WorkshopError as exc:
        await http_core.audit(who, "t3_thread_send", {"thread_id": tid}, {"error": str(exc)}, ok=False)
        return http_core._json(502, {"error": "t3_send", "detail": str(exc)})
    out_tid = str(out.get("thread_id") or workshop_kettu.bare_id(tid))
    out_env = str(out.get("environment_id") or env_hint or workshop_kettu.ENV_ID)
    _notify_thread_stream(out_tid)
    _notify_thread_stream(tid)
    asyncio.create_task(_reconcile_open_t3_cards(
        http_core.state,
        target_env_id=out_env,
        target_thread_id=out_tid,
        action_types=("t3_send",),
        force_withdraw=True,
    ))
    streams.publish_space_event("resource_changed", {"collection": "workshop", "thread_id": out_tid, **({"env_id": out_env} if out_env else {})})
    await http_core.audit(who, "t3_thread_send", {"thread_id": out_tid, "env": out_env, "mode": mode, "atts": len(raw_atts or [])}, {"status": out.get("status")})
    return http_core._json(200, out)


async def api_thread_interrupt(request: Request, who: Any) -> Response:
    _require_real_owner(who)
    tid = (request.path_params.get("thread_id") or "").strip()
    body = await http_core._body(request)
    env_hint = str((body or {}).get("environment_id") or (body or {}).get("environment") or "").strip()
    if not tid:
        raise T3WorkspaceError("缺少会话编号")
    if not workshop_kettu.is_target(http_core.state, tid, env_hint):
        return http_core._json(502, {"error": "t3_interrupt", "detail": "旧 T3 传输层已退役，请改用 Mac Studio Kettu 会话"})
    resp = await workshop_kettu.handle_http_action(who, "interrupt", tid=tid, notify_fn=_notify_thread_stream)
    if resp.status_code == 200:
        bare = workshop_kettu.bare_id(tid)
        await workshop_state.sync_after_t3_interrupt(http_core.state, env_id=workshop_kettu.ENV_ID, thread_id=bare)
        asyncio.create_task(_reconcile_open_t3_cards(http_core.state, target_env_id=workshop_kettu.ENV_ID, target_thread_id=bare, force_withdraw=True))
    return resp


async def api_thread_respond(request: Request, who: Any) -> Response:
    _require_real_owner(who)
    tid = (request.path_params.get("thread_id") or "").strip()
    body = await http_core._body(request)
    env_hint = str(body.get("environment_id") or body.get("environment") or "").strip()
    rid = str(body.get("request_id") or "").strip()
    decision = str(body.get("decision") or "").strip()
    answers = body.get("answers") if isinstance(body.get("answers"), dict) else None
    feedback_txt = str(body.get("feedback") or "").strip()
    if not tid:
        raise T3WorkspaceError("缺少会话编号")
    version = str(body.get("request_version") or "").strip()
    try:
        ep, bare_tid, out = await t3_chat_bridge.dispatch_respond_checked(
            http_core.state,
            tid,
            environment=env_hint,
            request_id=rid,
            decision=decision,
            answers=answers,
            feedback=feedback_txt,
            request_version=version,
        )
    except WorkshopRequestChanged as exc:
        return http_core._json(409, {"error": "request_changed", "detail": str(exc), "accepted": False})
    except WorkshopUncertainDeliveryError as exc:
        await http_core.audit(who, "t3_thread_respond", {"thread_id": tid}, {"error": str(exc), "uncertain": True}, ok=False)
        return http_core._json(502, {"error": "uncertain_delivery", "detail": str(exc)})
    except WorkshopError as exc:
        await http_core.audit(who, "t3_thread_respond", {"thread_id": tid}, {"error": str(exc)}, ok=False)
        return http_core._json(400 if "没有待答复" in str(exc) or "请提供" in str(exc) else 502, {"error": "t3_respond", "detail": str(exc)})
    _notify_thread_stream(bare_tid)
    resolved_rid = str(out.get("request_id") or rid)
    await workshop_state.sync_after_t3_respond(
        http_core.state,
        env_id=ep.env_id,
        thread_id=bare_tid,
        request_id=resolved_rid,
        request_version=version,
        decision=decision,
        answers=answers,
        feedback=feedback_txt,
        default_chosen="已在工坊答复",
    )
    asyncio.create_task(_reconcile_open_t3_cards(
        http_core.state,
        target_env_id=ep.env_id,
        target_thread_id=bare_tid,
        target_request_id=resolved_rid,
        target_request_version=version,
        action_types=("t3_respond",),
        force_withdraw=True,
    ))
    await http_core.audit(who, "t3_thread_respond", {"thread_id": bare_tid, "env": ep.env_id}, {"request_id": out.get("request_id")})
    return http_core._json(200, out)


async def api_thread_organize(request: Request, who: Any) -> Response:
    _require_real_owner(who)
    tid = (request.path_params.get("thread_id") or "").strip()
    body = await http_core._body(request)
    action = str(body.get("action") or "").strip().lower()
    value = str(body.get("value") or "").strip()
    env_hint = str(body.get("environment_id") or body.get("environment") or "").strip()
    if not tid or not action:
        raise T3WorkspaceError("请提供 thread_id 与 action")
    if not workshop_kettu.is_target(http_core.state, tid, env_hint):
        return http_core._json(502, {"error": "t3_organize", "detail": "旧 T3 传输层已退役，请改用 Mac Studio Kettu 会话"})
    resp = await workshop_kettu.handle_http_action(
        who, "organize", tid=tid, payload={"action": action, "value": value}, notify_fn=_notify_thread_stream
    )
    if resp.status_code == 200:
        bare = workshop_kettu.bare_id(tid)
        if action == "archive":
            await workshop_state.unregister_nijika_watch(http_core.state, env_id=workshop_kettu.ENV_ID, thread_id=bare)
        if action in ("settle", "archive"):
            asyncio.create_task(_reconcile_open_t3_cards(http_core.state, target_env_id=workshop_kettu.ENV_ID, target_thread_id=bare, force_withdraw=True))
    return resp


async def api_settle_completed(request: Request, who: Any) -> Response:
    _require_real_owner(who)
    body = await http_core._body(request)
    env_hint = str((body or {}).get("environment_id") or (body or {}).get("environment") or "").strip()
    out = {"ok": True, "settled": 0, "skipped": 0, "errors": [], "detail": "Kettu 会话由桌面端自动收尾"}
    await http_core.audit(who, "t3_settle_completed", {"env": env_hint}, {"settled": 0})
    return http_core._json(200, out)


async def api_search(request: Request, who: Any) -> Response:
    _require_real_owner(who)
    q = (request.query_params.get("q") or "").strip()
    env_hint = (request.query_params.get("env") or "").strip()
    limit = int(request.query_params.get("limit") or 15)
    if not q:
        return http_core._json(200, {"ok": True, "query": "", "matches": []})
    matches = await workshop_kettu.search_threads(q, env_hint)
    return http_core._json(200, {"ok": True, "query": q, "matches": matches[:limit]})


async def api_capabilities(request: Request, who: Any) -> Response:
    _require_real_owner(who)
    if workshop_kettu.enabled(http_core.state):
        return http_core._json(
            200,
            workshop_kettu.get_snapshot().get("capabilities")
            or {"ok": True, "environment_id": workshop_kettu.ENV_ID, "environment_label": workshop_kettu.ENV_LABEL, "providers": []},
        )
    return http_core._json(200, {"ok": True, "environment_id": "", "environment_label": "", "providers": []})


async def api_thread_configure(request: Request, who: Any) -> Response:
    _require_real_owner(who)
    tid = (request.path_params.get("thread_id") or "").strip()
    if not tid:
        raise T3WorkspaceError("缺少会话编号")
    return http_core._json(400, {"error": "t3_configure", "detail": "旧 T3 远程配置已退役，请在 Mac Studio Kettu 中调整会话模型与模式"})


async def api_thread_queue(request: Request, who: Any) -> Response:
    _require_real_owner(who)
    tid = (request.path_params.get("thread_id") or "").strip()
    if not tid:
        raise T3WorkspaceError("缺少会话编号")
    return http_core._json(400, {"error": "t3_queue", "detail": "旧 T3 排队管理已退役，请在 Mac Studio Kettu 中管理会话"})


async def api_attachment_upload(request: Request, who: Any) -> Response:
    _require_real_owner(who)
    return http_core._json(400, {"error": "t3_upload", "detail": "旧 T3 附件通道已退役，请在 Mac Studio Kettu 中附带文件"})


async def api_attachment_download(request: Request, who: Any) -> Response:
    _require_real_owner(who)
    return http_core._json(404, {"error": "t3_attachment_download", "detail": "旧 T3 附件通道已退役"})


async def api_archived_threads(request: Request, who: Any) -> Response:
    _require_real_owner(who)
    env_hint = (request.query_params.get("env") or "").strip()
    kettu_rows = await workshop_kettu.archived_threads(env_hint)
    return http_core._json(200, {"ok": True, "threads": kettu_rows[:120]})


async def api_thread_turn_diff(request: Request, who: Any) -> Response:
    _require_real_owner(who)
    tid = (request.path_params.get("thread_id") or "").strip()
    env_hint = (request.query_params.get("env") or "").strip()
    if not tid:
        raise T3WorkspaceError("缺少会话编号")
    full = (request.query_params.get("full") or "0").strip().lower() in ("1", "true", "yes")
    if workshop_kettu.is_target(http_core.state, tid, env_hint):
        return await workshop_kettu.handle_http_action(who, "diff", tid=tid, payload={"full": full})
    return http_core._json(502, {"error": "t3_turn_diff", "detail": "旧 T3 传输层已退役，请改用 Mac Studio Kettu 会话"})


def _detail_stream_digest(detail: dict[str, Any]) -> str:
    """对详情快照的关键展示字段算轻量摘要，仅在内容真有变化时向客户端推送 SSE 帧。"""
    meta = detail.get("meta") if isinstance(detail.get("meta"), dict) else {}
    sig_obj = {
        "status": meta.get("status"),
        "active_run_id": meta.get("active_run_id"),
        "settled": meta.get("settled"),
        "archived": meta.get("archived"),
        "pinned": meta.get("pinned"),
        "interaction_mode": meta.get("interaction_mode"),
        "runtime_mode": meta.get("runtime_mode"),
        "model": meta.get("model"),
        "run_count": meta.get("run_count"),
        "runs": [(r.get("id"), r.get("status")) for r in detail.get("runs") or [] if isinstance(r, dict)],
        "last_error": meta.get("last_error"),
        "messages": detail.get("messages"),
        "has_more": detail.get("has_more"),
        "next_before": detail.get("next_before"),
        "activities": detail.get("activities"),
        "pending_requests": detail.get("pending_requests"),
        "plans": detail.get("plans"),
        "subagents": detail.get("subagents"),
        "queued_messages": detail.get("queued_messages"),
    }
    raw = json.dumps(sig_obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()


def _notify_thread_stream(thread_id: str) -> None:
    """发消息/中断/状态更新后 0ms 唤醒对应会话的 SSE 流。"""
    key = str(thread_id or "").strip()
    if not key:
        return
    for ev in list(_THREAD_STREAM_EVENTS.get(key) or ()):
        ev.set()


async def api_thread_stream(request: Request, who: Any) -> Response:
    """单条 Kettu 工坊会话的节流实时 SSE 流（操作后 0ms 立刻唤醒）。"""
    _require_real_owner(who)
    tid = (request.path_params.get("thread_id") or "").strip()
    env_hint = (request.query_params.get("env") or "").strip()
    if not tid:
        raise T3WorkspaceError("缺少会话编号")
    if not workshop_kettu.is_target(http_core.state, tid, env_hint):
        return http_core._json(404, {"error": "t3_stream", "detail": "找不到对应的 Mac Studio Kettu 会话"})
    bare_tid = workshop_kettu.bare_id(tid)

    async def _gen():
        wake_ev = asyncio.Event()
        bucket = _THREAD_STREAM_EVENTS.setdefault(bare_tid, set())
        bucket.add(wake_ev)
        last_digest = ""
        last_emit = time.monotonic()
        started = time.monotonic()
        max_duration = 300.0
        try:
            while (time.monotonic() - started) < max_duration and not http_core.server_stopping():
                if await request.is_disconnected():
                    break
                wake_ev.clear()
                is_live = False
                try:
                    detail = await workshop_kettu.rpc_call(
                        "detail", {"thread_id": bare_tid, "include_diff": False, "max_messages": 60}, timeout=12.0
                    )
                    detail.setdefault("sampled_at", _now_iso())
                    digest = _detail_stream_digest(detail)
                    st_str = str((detail.get("meta") or {}).get("status") or "").lower()
                    is_live = st_str in ("running", "starting", "queued", "waiting")
                    if digest != last_digest:
                        last_digest = digest
                        last_emit = time.monotonic()
                        payload = json.dumps(detail, ensure_ascii=False, separators=(",", ":"))
                        yield f"event: detail\ndata: {payload}\n\n"
                    elif (time.monotonic() - last_emit) >= 15.0:
                        last_emit = time.monotonic()
                        yield ": keepalive\n\n"
                except (WorkshopError, RuntimeError) as exc:
                    err_payload = json.dumps({"detail": str(exc)}, ensure_ascii=False)
                    yield f"event: error\ndata: {err_payload}\n\n"
                    await asyncio.sleep(min(2.0, float(http_core.STOP_POLL)))
                    continue
                except asyncio.CancelledError:
                    break
                wait_deadline = time.monotonic() + (1.2 if is_live else 2.5)
                while not http_core.server_stopping():
                    remain = wait_deadline - time.monotonic()
                    if remain <= 0:
                        break
                    try:
                        await asyncio.wait_for(wake_ev.wait(), timeout=min(remain, float(http_core.STOP_POLL)))
                        break
                    except asyncio.TimeoutError:
                        if await request.is_disconnected():
                            break
        finally:
            bucket.discard(wake_ev)
            if not bucket:
                _THREAD_STREAM_EVENTS.pop(bare_tid, None)

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


async def api_thread_start(request: Request, who: Any) -> Response:
    _require_real_owner(who)
    body = await http_core._body(request)
    prompt = str(body.get("prompt") or "").strip()
    raw_atts = body.get("attachments") if isinstance(body.get("attachments"), list) else None
    if not prompt and not raw_atts:
        raise T3WorkspaceError("请写清楚要做的事")
    eff_prompt = prompt or "请看附上的图片"
    project_name = _resolve_explicit_project_name(str(body.get("project") or ""))
    if not project_name:
        return http_core._json(400, {"error": "invalid_project", "accepted": False, "detail": "请明确指定目标项目"})
    initial_message_id = str(body.get("initial_message_id") or body.get("client_request_id") or "").strip()
    if not initial_message_id:
        return http_core._json(400, {"error": "invalid_request_id", "accepted": False, "detail": "缺少开单编号（initial_message_id）"})
    if len(initial_message_id) > 120:
        return http_core._json(400, {"error": "invalid", "accepted": False, "detail": "开单编号过长"})
    title = str(body.get("title") or eff_prompt.splitlines()[0][:64]).strip()
    if not workshop_kettu.enabled(http_core.state):
        return http_core._json(502, {"error": "t3_unreachable", "accepted": False, "detail": "Mac Studio Kettu 尚未启用"})
    want_capsule = bool(body.get("inject_capsule", True))

    async def _build_capsule() -> str:
        return await build_project_capsule(http_core.state, project_name, eff_prompt, include_concerns=True)

    return await workshop_kettu.handle_http_action(
        who,
        "start",
        payload={
            "project": project_name,
            "title": title,
            "prompt": eff_prompt,
            "raw_prompt": eff_prompt,
            "inject_capsule": want_capsule,
            "worktree": bool(body.get("worktree", True)),
            "agent": str(body.get("agent") or body.get("provider") or "").strip(),
            "model": str(body.get("model") or "").strip(),
            "effort": str(body.get("effort") or "high").strip(),
            "initial_message_id": initial_message_id,
        },
        notify_fn=_notify_thread_stream,
        build_capsule_fn=_build_capsule if want_capsule else None,
    )


async def api_dev_t3_capsule(request: Request, who: Any) -> Response:
    proj = (request.query_params.get("project") or "箱庭").strip()
    task_txt = (request.query_params.get("task") or "").strip()
    allow_concerns = bool(getattr(who, "can", lambda _: False)("sealed") or getattr(who, "can", lambda _: False)("nijika"))
    capsule = await build_project_capsule(http_core.state, proj, task_txt, include_concerns=allow_concerns)
    return http_core._json(200, {
        "ok": True,
        "project": _canon_project_name(proj),
        "capsule": capsule,
    })


async def _is_unattended_bg_turn(st: Any, turn_meta: dict[str, Any] | None) -> bool:
    """区分「无人看管的纯后台任务（定时/巡检/事件触发）」与「用户当面说话触发的前台/潜意识查办」。"""
    meta = turn_meta or {}
    lane = str(meta.get("lane") or "").strip().lower()
    if lane in ("", "chat", "fg", "subconscious"):
        return False
    if lane != "bg":
        return False
    task_id = meta.get("task_id")
    pool = getattr(st, "pool", None)
    if isinstance(task_id, int) and pool is not None:
        try:
            async with pool.acquire() as conn:
                row = await conn.fetchrow("SELECT sender, job, payload FROM nijika_inbox WHERE id = $1", task_id)
            if row is not None and str(row["sender"] or "") == "subconscious" and str(row["job"] or "") == "subconscious":
                payload_d = nijika_bridge._json_dict(row["payload"])
                ctx_d = payload_d.get("context") if isinstance(payload_d.get("context"), dict) else {}
                if bool(ctx_d.get("user_origin")):
                    return False
        except Exception:  # noqa: BLE001
            pass
    return True


async def live_t3_digest_for_context(st: Any) -> dict[str, Any] | None:
    """供 `hakoniwa_nijika_context(dispatches/fleet)` 挂载的工坊实况（融合 Mac Studio Kettu 实时快照与本地状态）。"""
    focused = await _focused_t3_thread(st)
    kettu_snap = workshop_kettu.get_snapshot() if workshop_kettu.enabled(st) else None
    return await workshop_state.build_context_digest(st, focused_thread=focused, kettu_snapshot=kettu_snap)


async def _bg_guard_manual_thread(st: Any, tid: str, environment: str) -> dict[str, Any] | None:
    """后台回合护栏：允许操作自动化派活单及小夏本人正在盯梢监管的工坊会话；未盯梢的纯手动会话仍拦下。"""
    active_watch = await workshop_state.find_active_watch(st, thread_id=tid, env_id=environment)
    if active_watch is not None:
        return None
    try:
        info = await _read_thread_unified(st, tid, environment=environment, include_diff=False)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"核验目标工坊会话归属失败，后台回合不予执行（{type(exc).__name__}）"}
    meta = info.get("meta") if isinstance(info.get("meta"), dict) else {}
    th_obj = info.get("thread") if isinstance(info.get("thread"), dict) else {}
    th_title = str(meta.get("title") or th_obj.get("title") or "").strip()
    is_auto = bool(meta.get("is_dispatch")) or any(th_title.startswith(pfx) for pfx in AUTOMATED_PREFIXES)
    if not is_auto:
        return {
            "ok": False,
            "blocked_by": "bg_manual_thread_guard",
            "thread_id": tid,
            "title": th_title,
            "error": "后台回合只允许对自动化派活会话或小夏正在监管的工坊会话直接操作，不能擅自插手用户手动开启的交互会话；如需帮他处理，请改用 op='propose' 推一张待拍板轻卡。",
        }
    return None


async def propose_thread_card(
    st: Any,
    *,
    env_id: str,
    env_label: str,
    thread_id: str,
    project: str,
    title: str,
    why: str,
    action: dict[str, Any],
    choices: list[dict[str, str]] | None = None,
    card_key: str = "",
) -> int | None:
    """幂等为待续推/待拍板的工坊会话创建一张箱庭待拍板轻卡。"""
    del env_label, project
    req_suffix = str(action.get("request_id") or "")[:12]
    default_key = f"t3:{env_id[:8]}:{thread_id[:20]}:{action.get('type', 't3_send')}" + (f":{req_suffix}" if req_suffix else "")
    eff_key = re.sub(r"\s+", "-", (card_key or default_key).strip().lower())[:80]
    card_id = await _create_proactive_t3_card(
        st,
        key=eff_key,
        title=title[:120],
        why=why[:320],
        action=action,
        choices=choices,
    )
    if card_id is not None:
        streams.publish_space_event("resource_changed", {"collection": "workshop", "thread_id": thread_id, "env_id": env_id})
        return int(card_id)
    return None


async def execute_card_action(a: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """供 `card_actions.execute` 回调：本人点卡后执行 `t3_respond` / `t3_send` / `t3_settle`。"""
    st = _BOUND_STATE
    if st is None:
        raise WorkshopError("工坊模块尚未完成初始化绑定")
    env_hint = str(a.get("environment_id") or "").strip()
    tid = str(a.get("thread_id") or "").strip()
    if a["type"] == "t3_respond":
        req_id_s = str(a.get("request_id") or "")
        version = str(a.get("request_version") or "")
        dec_s = str(a.get("decision") or "")
        fb_s = str(a.get("feedback") or "")
        ep, bare_tid, res = await t3_chat_bridge.dispatch_respond_checked(
            st,
            tid,
            environment=env_hint,
            request_id=req_id_s,
            request_version=version,
            decision=dec_s,
            answers=a.get("answers"),
            feedback=fb_s,
        )
        await workshop_state.sync_after_t3_respond(
            st,
            env_id=ep.env_id,
            thread_id=bare_tid,
            request_id=str(res.get("request_id") or req_id_s),
            request_version=version,
            decision=dec_s,
            answers=a.get("answers"),
            feedback=fb_s,
            default_chosen="已在台面处理",
        )
        return f"已回复 {ep.label} 上的工坊会话", {}, {
            "state": "done",
            "thread_id": bare_tid,
            "environment_id": ep.env_id,
            "request_id": res.get("request_id"),
        }
    if not workshop_kettu.is_target(st, tid, env_hint):
        raise WorkshopError("旧 T3 传输层已退役，请改用 Mac Studio Kettu 会话")
    bare_tid = workshop_kettu.bare_id(tid)
    if a["type"] == "t3_send":
        res = await workshop_kettu.send_message(bare_tid, a["message"], mode=str(a.get("mode") or "auto"))
        streams.publish_space_event("resource_changed", {"collection": "workshop", "thread_id": bare_tid, "env_id": workshop_kettu.ENV_ID})
        return f"已送入 {workshop_kettu.ENV_LABEL} 的工坊会话（{res.get('status') or 'queued'}）", {}, {
            "state": "done",
            "thread_id": bare_tid,
            "environment_id": workshop_kettu.ENV_ID,
        }
    await workshop_kettu.rpc_call("organize", {"thread_id": bare_tid, "action": "settle", "value": ""})
    streams.publish_space_event("resource_changed", {"collection": "workshop", "thread_id": bare_tid, "env_id": workshop_kettu.ENV_ID})
    return f"已收尾 {workshop_kettu.ENV_LABEL} 上的这条工坊会话", {}, {
        "state": "done",
        "thread_id": bare_tid,
        "environment_id": workshop_kettu.ENV_ID,
    }


async def nijika_t3_op(
    st: Any,
    who: auth_gate.Principal,
    *,
    op: str,
    thread_id: str = "",
    environment: str = "",
    project: str = "",
    message: str = "",
    prompt: str = "",
    title: str = "",
    worktree: bool = True,
    provider: str = "",
    model: str = "",
    mode: str = "auto",
    action: str = "",
    value: str = "",
    query: str = "",
    request_id: str = "",
    request_version: str = "",
    decision: str = "",
    answers: dict[str, Any] | None = None,
    feedback: str = "",
    why: str = "",
    include_diff: bool = True,
    inject_capsule: bool = True,
    only_attention: bool = False,
    limit: int = 12,
    relayed_consent_ctx: dict[str, Any] | None = None,
    autonomy_level: str = "",
    redlines: list[str] | str | None = None,
    acceptance_criteria: list[str] | str | None = None,
    supersedes_execution_id: int | None = None,
) -> dict[str, Any]:
    """虹夏直连工坊工具（Mac Studio Kettu 主链路：overview | status | read | search | send | interrupt | respond | organize | propose | start | deliver | focus | routing）。"""
    if not auth_gate.can_nijika(who):
        raise PermissionError(f"403 {auth_gate.NIJIKA_SCOPE_HINT}")
    if who.kind != "owner" and not who.can("sealed"):
        raise PermissionError("403 当前回合未获授本机工作台（sealed）权限，不能代操作工坊会话")

    act = (op or "overview").strip().lower()
    if act == "routing":
        async with st.pool.acquire() as conn:
            return await workshop_recall.routing_report(conn, st.sealer, limit=limit)

    turn_meta = nijika_bridge.current_mcp_turn_meta() or {}
    lane = str(turn_meta.get("lane") or "").strip().lower()
    is_bg = False if relayed_consent_ctx else await _is_unattended_bg_turn(st, turn_meta)

    kettu_res = await workshop_kettu.try_nijika_op(
        st,
        who,
        act=act,
        thread_id=thread_id,
        environment=environment,
        project=project,
        prompt=prompt,
        message=message,
        title=title,
        worktree=worktree,
        provider=provider,
        model=model,
        action=action,
        value=value,
        inject_capsule=inject_capsule,
        relayed_consent_ctx=relayed_consent_ctx,
        turn_meta=turn_meta,
        is_bg=is_bg,
        canon_project_fn=_canon_project_name,
        resolve_chat_fn=_resolve_origin_chat_thread,
        capsule_fn=build_project_capsule,
        notify_fn=_notify_thread_stream,
        observe=quota_unified.shadow_advice,
        autonomy_level=autonomy_level,
        redlines=redlines,
        acceptance_criteria=acceptance_criteria,
        supersedes_execution_id=supersedes_execution_id,
    )
    if kettu_res is not None:
        return kettu_res

    kettu_on = workshop_kettu.enabled(st)
    kettu_snap = workshop_kettu.get_snapshot() if kettu_on else None
    kettu_online = bool(kettu_snap and kettu_snap.get("online"))
    focused = await _focused_t3_thread(st, turn_meta=turn_meta)
    eff_env_ref = environment.strip() or (focused.get("environment_id", "") if not thread_id.strip() and not is_bg else "")
    rc_sum = relayed_consent.summary_dict(relayed_consent_ctx)

    if act in ("overview", "list", "status"):
        if act == "status" and thread_id.strip():
            return {
                "ok": False,
                "configured": kettu_on,
                "reachable": kettu_online,
                "sampled_at": _now_iso(),
                "error": "未找到对应的 Mac Studio Kettu 会话（旧 T3 传输层已退役）",
            }
        projected_threads = await workshop_state.list_projected_threads(st, limit=48)
        kettu_threads = list((kettu_snap or {}).get("threads") or [])
        threads = _merge_overview_threads(kettu_threads, [], projected_threads, limit=None)
        canon_filter = _canon_project_name(project) if project.strip() else ""
        if canon_filter:
            threads = [t for t in threads if t.get("project") == canon_filter]
        if environment.strip():
            eh = environment.strip().lower()
            threads = [
                t for t in threads
                if eh in f"{t.get('environment_label') or ''} {t.get('environment_id') or ''}".lower()
            ]
        attention = [t for t in threads if t.get("status") in ("waiting", "failed") and not t.get("settled")]
        shown = attention if only_attention else threads
        cap = max(1, min(int(limit or 12), 40))
        native_digest = await workshop_state.build_context_digest(st, focused_thread=focused, kettu_snapshot=kettu_snap)
        watched_out = (native_digest or {}).get("watched_matters") or []
        retryable_failed: list[dict[str, Any]] = []
        if getattr(st, "pool", None) is not None and turn_meta.get("task_id"):
            async with st.pool.acquire() as rc_conn:
                t_inf = await task_execution.resolve_task_for_inbox(rc_conn, int(turn_meta["task_id"]))
                if t_inf is not None:
                    retryable_failed = await task_execution.list_retryable_failed_executions(
                        rc_conn, st.sealer, task_thread_id=int(t_inf["task_thread_id"])
                    )
        if not kettu_online and not threads and not watched_out and not retryable_failed:
            return {
                "ok": False,
                "configured": kettu_on,
                "reachable": False,
                "sampled_at": (native_digest or {}).get("sampled_at") or _now_iso(),
                "error": "当前连不上工坊设备（Mac Studio Kettu 未在线）",
            }
        return {
            "ok": True,
            "engine": "kettu",
            "kettu_online": kettu_online,
            "kettu_agents": list((kettu_snap or {}).get("agents") or []),
            "deliveries": await workshop_delivery.overview(st),
            "retryable_failed_executions": retryable_failed,
            "reachable": kettu_online,
            "sampled_at": ((kettu_snap or {}).get("sampled_at") if kettu_online else "")
            or ((native_digest or {}).get("sampled_at") or _now_iso()),
            "environment": (kettu_snap or {}).get("environment") if kettu_online else None,
            "peers": [],
            "pool": {},
            "focused_thread": focused or None,
            "watched_matters": watched_out,
            "today_summary": (native_digest or {}).get("today_summary") or [],
            "attention_count": len(attention),
            "attention_threads": attention[:8],
            "threads": shown[:cap],
            **({"warning": "当前实时连不上 Mac Studio Kettu，以下为本地最后已知投影快照"} if not kettu_online else {}),
        }

    if act in ("search", "find"):
        q = (query or prompt or message).strip()
        if not q:
            return {"ok": False, "error": "search 需要提供 query 搜索关键词"}
        matches = await workshop_kettu.search_threads(q, environment)
        return {"ok": True, "query": q, "count": len(matches[: limit or 12]), "matches": matches[: limit or 12]}

    if act in ("read", "detail", "show", "diff"):
        tid = thread_id.strip() or (focused.get("thread_id", "") if not is_bg else "")
        if not tid:
            return {
                "ok": False,
                "error": "请传 thread_id（若他正打开工坊某条会话，我会自动认出眼前那条，当前未检测到焦点会话）",
            }
        try:
            body_json = await _read_thread_unified(st, tid, environment=eff_env_ref, include_diff=include_diff)
        except WorkshopError as exc:
            return {"ok": False, "error": str(exc)}
        resolved_read_tid = str((body_json.get("meta") or {}).get("thread_id") or workshop_kettu.bare_id(tid))
        assistant_msgs = [
            str(m.get("text") or "").strip()
            for m in (body_json.get("messages") or [])
            if isinstance(m, dict) and m.get("role") == "assistant" and str(m.get("text") or "").strip()
        ]
        last_reply = assistant_msgs[-1] if assistant_msgs else str((body_json.get("meta") or {}).get("latest_message") or "").strip()
        milestone = coordinator_protocol.parse_milestone_report(last_reply) if last_reply else None
        return {
            **body_json,
            "ok": True,
            "thread_id": resolved_read_tid,
            "auto_from_presence": not bool(thread_id.strip()),
            **({"milestone": milestone.to_dict(), "milestone_summary": milestone.to_companion_summary()} if milestone is not None else {}),
        }

    if act in ("send", "steer", "reply"):
        tid = thread_id.strip() or (focused.get("thread_id", "") if not is_bg else "")
        msg = (message or prompt).strip()
        eff_mode = "steer" if act == "steer" else (mode or "auto").strip().lower()
        if not tid:
            return {"ok": False, "error": "send 需要传 thread_id（或在前台对话时由他在工坊点开目标会话）"}
        if not msg:
            return {"ok": False, "error": "send 需要传 message 内容"}
        if is_bg:
            if blocked := await _bg_guard_manual_thread(st, tid, eff_env_ref):
                return blocked
        try:
            out = await _send_thread_unified(st, tid, msg, environment=eff_env_ref, mode=eff_mode)
        except WorkshopError as exc:
            await http_core.audit(who, "nijika_t3_send", {"thread_id": tid, "lane": lane or "fg"}, {"error": str(exc)}, ok=False)
            return {"ok": False, "error": str(exc)}
        resolved_tid = str(out.get("thread_id") or workshop_kettu.bare_id(tid))
        env_id_out = str(out.get("environment_id") or workshop_kettu.ENV_ID)
        env_label_out = str(out.get("environment_label") or workshop_kettu.ENV_LABEL)
        watch_state = "skipped"
        qa_rework_round = 0
        if resolved_tid and env_id_out and getattr(st, "pool", None) is not None:
            if not is_bg:
                origin_chat_tid = await _resolve_origin_chat_thread(st, turn_meta)
                watch_state = await workshop_state.register_nijika_watch(
                    st,
                    env_id=env_id_out,
                    env_label=env_label_out,
                    thread_id=resolved_tid,
                    project=project.strip(),
                    title=title.strip(),
                    tell_thread=origin_chat_tid,
                    origin="chat",
                    keep_notified_sig=True,
                    sent=str(out.get("status") or "queued"),
                    owner_task_id=turn_meta.get("task_id"),
                    dispatch_message_id=str(out.get("message_id") or ""),
                    confirmed_steer=bool(out.get("ok") and (out.get("mode") == "steer_active" or eff_mode == "steer")),
                )
            else:
                active_w = await workshop_state.find_active_watch(st, env_id=env_id_out, thread_id=resolved_tid)
                if active_w is not None:
                    qa_rework_round = int(active_w.get("qa_rework_round") or 0) + 1
                    watch_state = await workshop_state.register_nijika_watch(
                        st,
                        env_id=env_id_out,
                        env_label=env_label_out or str(active_w.get("env_label") or ""),
                        thread_id=resolved_tid,
                        project=project.strip() or str(active_w.get("project") or ""),
                        title=title.strip() or str(active_w.get("title") or ""),
                        tell_thread=active_w.get("tell_thread"),
                        origin=str(active_w.get("origin") or "chat"),
                        keep_notified_sig=True,
                        sent=str(out.get("status") or "queued"),
                        qa_rework=True,
                    )
        superseded = watch_state in ("stop_requested", "superseded")
        if not superseded:
            await _reconcile_open_t3_cards(
                st, target_env_id=env_id_out, target_thread_id=resolved_tid, action_types=("t3_send",), force_withdraw=True
            )
        _notify_thread_stream(resolved_tid)
        streams.publish_space_event("resource_changed", {"collection": "workshop", "thread_id": resolved_tid, "env_id": env_id_out})
        await http_core.audit(who, "nijika_t3_send", {"thread_id": resolved_tid, "env": env_id_out, "mode": eff_mode, "lane": lane or "fg"}, {"status": out.get("status")})
        await relayed_consent.log_pool_use(
            st,
            relayed_consent_ctx,
            action_kind="t3_send",
            target_ref=f"t3:{env_id_out}:{resolved_tid}",
            matter=title or msg[:200],
            turn_meta=turn_meta,
            actor=who.actor,
            detail=f"mode={eff_mode}",
        )
        return {
            "ok": True,
            "thread_id": resolved_tid,
            "environment_id": env_id_out,
            "environment_label": env_label_out,
            "status": watch_state if superseded else out.get("status") or "queued",
            **({"device_status": out.get("status"), "note": "旧操作的迟到回执，不能视为恢复执行。"} if superseded else {}),
            "lane": lane or "fg",
            "watch_registered": watch_state == "registered",
            **({"qa_rework_round": qa_rework_round} if qa_rework_round else {}),
            **rc_sum,
            "ui": {"kind": "page", "page": "workshop", "thread_id": resolved_tid, "env_id": env_id_out},
        }

    if act in ("interrupt", "stop", "cancel"):
        return {"ok": False, "error": "仅支持中断 Mac Studio Kettu 会话（旧 T3 传输层已退役）"}

    if act in ("respond", "answer", "approve"):
        tid = thread_id.strip() or (focused.get("thread_id", "") if not is_bg else "")
        if not tid:
            return {"ok": False, "error": "respond 需要传 thread_id"}
        if is_bg:
            if blocked := await _bg_guard_manual_thread(st, tid, eff_env_ref):
                return blocked
        try:
            ep, bare_tid, out = await t3_chat_bridge.dispatch_respond_checked(
                st,
                tid,
                environment=eff_env_ref or parse_thread_ref(tid)[0],
                request_id=request_id.strip(),
                request_version=request_version.strip(),
                decision=decision.strip(),
                answers=answers,
                feedback=(feedback or message).strip() if decision.strip() else (feedback or message),
            )
        except WorkshopUncertainDeliveryError as exc:
            await http_core.audit(who, "nijika_t3_respond", {"thread_id": tid}, {"error": str(exc), "uncertain": True}, ok=False)
            return {
                "ok": False,
                "uncertain_delivery": True,
                "error": f"回复请求已发出但回执中断（{exc}），请先 read 核对提问是否仍待答复，切勿盲目重发。",
            }
        except WorkshopError as exc:
            await http_core.audit(who, "nijika_t3_respond", {"thread_id": tid}, {"error": str(exc)}, ok=False)
            return {"ok": False, "error": str(exc)}
        ans_rid = str(out.get("request_id") or request_id or "").strip()
        if bare_tid and ep.env_id:
            if not is_bg:
                origin_chat_tid = await _resolve_origin_chat_thread(st, turn_meta)
                await workshop_state.register_nijika_watch(
                    st,
                    env_id=ep.env_id,
                    env_label=ep.label,
                    thread_id=bare_tid,
                    project=project.strip(),
                    title=title.strip(),
                    tell_thread=origin_chat_tid,
                    origin="chat",
                    keep_notified_sig=True,
                    sent="started",
                    seed_notified_sig=(f"waiting:{ans_rid}" if ans_rid else ""),
                )
            else:
                active_w = await workshop_state.find_active_watch(st, env_id=ep.env_id, thread_id=bare_tid)
                if active_w is not None:
                    await workshop_state.register_nijika_watch(
                        st,
                        env_id=ep.env_id,
                        env_label=ep.label or str(active_w.get("env_label") or ""),
                        thread_id=bare_tid,
                        project=project.strip() or str(active_w.get("project") or ""),
                        title=title.strip() or str(active_w.get("title") or ""),
                        tell_thread=active_w.get("tell_thread"),
                        origin=str(active_w.get("origin") or "chat"),
                        keep_notified_sig=True,
                        sent="started",
                        seed_notified_sig=(f"waiting:{ans_rid}" if ans_rid else ""),
                    )
        await workshop_state.sync_after_t3_respond(
            st,
            env_id=ep.env_id,
            thread_id=bare_tid,
            request_id=ans_rid,
            request_version=request_version.strip(),
            decision=decision.strip(),
            answers=answers,
            feedback=(feedback or message).strip(),
            default_chosen="虹夏已代为回复",
        )
        await _reconcile_open_t3_cards(
            st,
            target_env_id=ep.env_id,
            target_thread_id=bare_tid,
            target_request_id=ans_rid,
            target_request_version=request_version.strip(),
            action_types=("t3_respond",),
            force_withdraw=True,
        )
        await http_core.audit(who, "nijika_t3_respond", {"thread_id": bare_tid, "env": ep.env_id}, {"request_id": out.get("request_id")})
        await relayed_consent.log_pool_use(
            st,
            relayed_consent_ctx,
            action_kind="t3_respond",
            target_ref=f"t3:{ep.env_id}:{bare_tid}",
            matter=title or (feedback or message or decision or bare_tid)[:200],
            turn_meta=turn_meta,
            actor=who.actor,
        )
        return {
            "ok": True,
            **out,
            "watch_registered": bool(not is_bg and bare_tid and ep.env_id),
            **rc_sum,
            "ui": {"kind": "page", "page": "workshop", "thread_id": bare_tid, "env_id": ep.env_id},
        }

    if act in ("organize", "settle", "archive", "pin", "snooze", "rename", "settle_completed"):
        org_act = (action or ("" if act == "organize" else act)).strip().lower()
        if org_act == "settle_completed":
            await http_core.audit(who, "nijika_t3_settle_completed", {"env": environment}, {"settled": 0})
            return {"ok": True, "settled": 0, "skipped": 0, "errors": [], "detail": "Kettu 会话由桌面端自动收尾"}
        return {"ok": False, "error": "仅支持整理 Mac Studio Kettu 会话（旧 T3 传输层已退役）"}

    if act in ("propose", "card"):
        tid = thread_id.strip() or (focused.get("thread_id", "") if not is_bg else "")
        if not tid:
            return {"ok": False, "error": "propose 需要传 thread_id"}
        try:
            ep, bare_tid = await t3_chat_bridge.resolve_workshop_target(st, tid, environment=eff_env_ref)
        except WorkshopError as exc:
            return {"ok": False, "error": str(exc)}
        detail_meta: dict[str, Any] = {}
        pending: list[dict[str, Any]] = []
        try:
            detail_obj = await t3_chat_bridge.fetch_workshop_detail(ep, bare_tid, include_diff=False, max_messages=3)
            detail_meta = dict(detail_obj.get("meta") or {})
            pending = [p for p in detail_obj.get("pending_requests") or [] if p.get("request_id") == request_id.strip()]
        except Exception:  # noqa: BLE001
            pending = []
        workshop_url = f"#/space/workshop?env={urlencode({'e': ep.env_id})[2:]}&thread={urlencode({'t': bare_tid})[2:]}"
        prop_act = (action or "").strip().lower()
        accept_lbl = (value or "").strip()[:28]
        if prop_act == "settle":
            card_action: dict[str, Any] = {"type": "t3_settle", "environment_id": ep.env_id, "thread_id": bare_tid}
            choices = [
                {"label": accept_lbl or "收尾这条会话", "does": "accept"},
                {"label": "先留着", "does": "later", "url": workshop_url},
            ]
        elif decision.strip() or answers or feedback.strip() or request_id.strip():
            version = request_version.strip()
            if (
                not request_id.strip()
                or len(pending) != 1
                or not (decision.strip() or answers or feedback.strip())
                or bool(decision.strip()) != workshop_state.is_approval_request(pending[0])
                or (not version and not decision.strip())
                or (version and version != pending[0].get("request_version"))
            ):
                return {"ok": False, "error": "请先 read 核对并展示当前问题，不得挪用旧答案。答题需带原题 request_id、request_version；普通补充仅传 message。"}
            if not decision.strip() and t3_chat_bridge.needs_full_question(pending[0]):
                return {
                    "ok": False,
                    "error": "简卡无法完整展示当前题目，请打开工坊核对后作答。",
                    "ui": {"kind": "page", "page": "workshop", "thread_id": bare_tid, "env_id": ep.env_id},
                }
            card_action = {
                "type": "t3_respond",
                "environment_id": ep.env_id,
                "thread_id": bare_tid,
                "request_id": request_id.strip(),
                "request_version": version,
                **({"decision": decision.strip()} if decision.strip() else {}),
                **({"answers": answers} if answers else {}),
                **({"feedback": (feedback or message).strip() if decision.strip() else (feedback or message)}
                   if (feedback or message).strip() else {}),
            }
            default_lbl = accept_lbl
            if not default_lbl:
                if answers:
                    qid, first_ans = next(iter(answers.items()))
                    opts = next((q.get("option_items") for q in pending[0].get("questions") or [] if q["id"] == qid), None)
                    label = next((o["label"] for o in opts or [] if o["value"] == first_ans), first_ans)
                    if not isinstance(label, str) or len(label) > 37 or len(answers) > 1:
                        return {
                            "ok": False,
                            "error": "请在工坊核对全部答案后作答，不凭节选确认。",
                            "ui": {"kind": "page", "page": "workshop", "thread_id": bare_tid, "env_id": ep.env_id},
                        }
                    default_lbl = f"选「{label}」" if label else "按这个答复"
                elif not decision.strip():
                    default_lbl = "按这个答复"
                elif decision.strip() == "decline":
                    default_lbl = "拒绝这次操作"
                else:
                    default_lbl = "同意并继续"
            if decision.strip():
                choices = [
                    {"label": default_lbl, "does": "accept"},
                    {"label": "先拒绝", "does": "reject", "url": workshop_url},
                ]
            else:
                choices = [
                    {"label": default_lbl, "does": "accept"},
                    {"label": "先放着", "does": "later", "url": workshop_url},
                ]
        else:
            msg_txt = (message or prompt).strip()
            if not msg_txt:
                return {"ok": False, "error": "propose 需要传 decision/answers（答复提问）、message（续推指令）或 action='settle'"}
            card_action = {
                "type": "t3_send",
                "environment_id": ep.env_id,
                "thread_id": bare_tid,
                "message": msg_txt,
                "mode": (mode or "auto").strip().lower(),
            }
            choices = [
                {"label": accept_lbl or "按这个继续推进", "does": "accept"},
                {"label": "我自己去说", "does": "later", "url": workshop_url},
            ]
        raw_th_title = str(detail_meta.get("title") or "").strip()
        card_title = (title or raw_th_title).strip()
        card_why = (why or feedback or message or "").strip()
        if not card_title or not card_why:
            return {"ok": False, "error": "propose 必须提供自然人话的 title（结论标题）与 why（具体前因后果），禁止发无实质内容的模板卡"}
        cid = await propose_thread_card(
            st,
            env_id=ep.env_id,
            env_label=ep.label,
            thread_id=bare_tid,
            project=_canon_project_name(project or str(detail_meta.get("project") or "箱庭")),
            title=card_title,
            why=card_why,
            action=card_action,
            choices=choices,
        )
        return {
            "ok": True,
            "card_id": cid,
            "deduped": cid is None,
            "thread_id": bare_tid,
            "environment_id": ep.env_id,
            "ui": {"kind": "page", "page": "workshop", "thread_id": bare_tid, "env_id": ep.env_id},
        }

    if act in ("focus", "open", "show_on_screen"):
        tid = thread_id.strip()
        env_id_out = environment.strip()
        if tid:
            parsed_env, bare_tid = parse_thread_ref(tid)
            if parsed_env:
                env_id_out = parsed_env
                tid = bare_tid
            elif not env_id_out and workshop_kettu.has_thread(tid):
                env_id_out = workshop_kettu.ENV_ID
                tid = workshop_kettu.bare_id(tid)
        streams.publish_space_event(
            "space_action",
            {
                "op": "navigate",
                "posture": "workshop",
                **({"thread_id": tid} if tid else {}),
                **({"env_id": env_id_out} if env_id_out else {}),
            },
        )
        return {
            "ok": True,
            "navigated": True,
            "thread_id": tid,
            "environment_id": env_id_out,
            "ui": {"kind": "page", "page": "workshop", **({"thread_id": tid} if tid else {}), **({"env_id": env_id_out} if env_id_out else {})},
        }

    if act in ("start", "create", "new", "deliver"):
        return {
            "ok": False,
            "configured": kettu_on,
            "reachable": kettu_online,
            "error": "Mac Studio Kettu 未启用或暂未在线，无法发起新的工坊会话（旧 T3 传输层已退役）",
        }

    return {"ok": False, "error": "op 只能是 overview、read、search、send、interrupt、respond、organize、propose、start、deliver 或 focus"}


async def _create_proactive_t3_card(
    st: Any,
    *,
    key: str,
    title: str,
    why: str,
    action: dict[str, Any],
    choices: list[dict[str, str]] | None = None,
) -> int | None:
    pool = getattr(st, "pool", None)
    sealer = getattr(st, "sealer", None)
    if pool is None or sealer is None:
        return None
    today_d = _clk.today()
    async with pool.acquire() as conn:
        if await confirm_cards.blocked(conn, key, "suggested", today_d):
            return None
        clean_ch = confirm_cards.clean_choices(choices) if choices else []
        cid = await confirm_cards.create(
            conn, sealer, run_id=None, key=key, mode="suggested", kind="待办",
            title=title[:120], why=why[:320], action=action, status="open", choices=clean_ch or None,
        )
        await apns.notify_decision_card(
            conn, cid, kind="待办", title=title[:120], why=why[:320],
            action_type=str(action.get("type") or ""), header="工坊提案等你拍板",
        )
        return cid


async def _reconcile_open_t3_cards(
    st: Any,
    *,
    target_env_id: str = "",
    target_thread_id: str = "",
    target_request_id: str = "",
    target_request_version: str = "",
    action_types: tuple[str, ...] | None = None,
    force_withdraw: bool = False,
    withdraw_reason: str = "",
) -> int:
    """自动销账：当原工坊会话已继续运行/答复/完结/收尾时，自动收起对应待定卡。"""
    pool = getattr(st, "pool", None)
    sealer = getattr(st, "sealer", None)
    if pool is None or sealer is None:
        return 0
    today_d = _clk.today()
    withdrawn = 0
    allowed_types = action_types or ("t3_respond", "t3_send", "t3_settle")
    eff_req_id = str(target_request_id or "").strip()
    kettu_live = {
        str(t.get("thread_id") or ""): t
        for t in (workshop_kettu.get_snapshot().get("threads") or [])
        if isinstance(t, dict) and t.get("thread_id")
    }
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT id, key, action FROM butler_items
               WHERE mode = 'suggested'
                 AND status IN ('open', 'later')
                 AND (key LIKE 't3:%' OR EXISTS (SELECT 1 FROM unnest(targets) u WHERE u LIKE 't3_%'))
               ORDER BY id DESC LIMIT 40"""
        )
        if not rows:
            return 0
        has_proj = await workshop_state._has_projection_table(conn)
        for r in rows:
            try:
                act = json.loads(sealer.open(r["action"]) or "{}")
            except Exception:  # noqa: BLE001
                continue
            atype = str(act.get("type") or "")
            if atype not in allowed_types:
                continue
            a_env = str(act.get("environment_id") or "").strip()
            a_tid = str(act.get("thread_id") or "").strip()
            a_req = str(act.get("request_id") or "").strip()
            if not a_tid:
                continue
            if target_thread_id and a_tid != target_thread_id:
                continue
            if target_env_id and a_env and a_env != target_env_id:
                continue
            if eff_req_id and a_req != eff_req_id:
                continue
            if target_request_version and act.get("request_version") != target_request_version:
                continue

            reason = ""
            if force_withdraw:
                reason = withdraw_reason or "你已在工坊直接处理这条会话"
            elif a_env == workshop_kettu.ENV_ID and a_tid in kettu_live:
                kt = kettu_live[a_tid]
                k_stat = str(kt.get("status") or "").lower()
                if bool(kt.get("archived")):
                    reason = "原工坊会话已归档"
                elif atype == "t3_settle" and bool(kt.get("settled")):
                    reason = "原工坊会话已收尾归档"
                elif atype == "t3_respond" and k_stat != "waiting":
                    reason = "原工坊会话已在推进或完结"
                elif atype == "t3_send" and k_stat in ("running", "starting", "queued"):
                    reason = "原工坊会话已在运行中"
            elif has_proj:
                t_row = (
                    await conn.fetchrow(
                        "SELECT status, settled, archived, is_dispatch, pending_request_sealed FROM t3_threads WHERE environment_id=$1 AND thread_id=$2",
                        a_env, a_tid,
                    )
                    if a_env
                    else await conn.fetchrow(
                        "SELECT status, settled, archived, is_dispatch, pending_request_sealed FROM t3_threads WHERE thread_id=$1 ORDER BY updated_at DESC LIMIT 1",
                        a_tid,
                    )
                )
                if t_row is not None:
                    cur_status = str(t_row["status"] or "").lower()
                    if bool(t_row["settled"]) or bool(t_row["archived"]):
                        reason = "原工坊会话已收尾归档"
                    elif bool(t_row["is_dispatch"]):
                        reason = "自动化子任务不占用待定列表"
                    elif atype == "t3_respond":
                        if cur_status != "waiting":
                            reason = "原工坊会话已在推进或完结"
                        elif a_req:
                            cur_req_id = ""
                            raw_pr = t_row["pending_request_sealed"]
                            if raw_pr:
                                try:
                                    pr_str = sealer.open(raw_pr) if str(raw_pr).startswith("enc:v1:") else str(raw_pr)
                                    cur_req_id = str((json.loads(pr_str) or {}).get("request_id") or "")
                                except Exception:  # noqa: BLE001
                                    cur_req_id = ""
                            if cur_req_id and cur_req_id != a_req:
                                reason = "原工坊提问已更新"
                    elif atype == "t3_send" and cur_status in ("running", "starting", "queued"):
                        reason = "原工坊会话已在运行中"
            if not reason:
                continue
            try:
                await confirm_cards.butler_withdraw_item(conn, sealer, int(r["id"]), reason, today_d, system_reconcile=True)
                withdrawn += 1
            except confirm_cards.ItemError:
                continue
    if withdrawn:
        streams.publish_space_event("resource_changed", {"collection": "butler"})
    return withdrawn


async def on_t3_chat_widget_dismissed(
    st: Any, t3_target: dict[str, Any], *, discussed: bool = False, tell_thread: int | None = None, watch_recorded: bool = False,
) -> int:
    """聊天内略过或点「先聊聊」收起工坊提问卡：同步广播跨端收起；「先聊聊」时保留台面待定提醒并登记 discussed 在盯状态。"""
    env_id = str(t3_target.get("env_id") or "").strip()
    tid = str(t3_target.get("thread_id") or "").strip()
    req_id = str(t3_target.get("request_id") or "").strip()
    if not tid:
        return 0
    if discussed and env_id and not watch_recorded:
        await workshop_state.mark_watch_discussed(
            st,
            env_id=env_id,
            env_label=str(t3_target.get("env_label") or ""),
            thread_id=tid,
            project=str(t3_target.get("project") or ""),
            title=str(t3_target.get("title") or ""),
            request_id=req_id,
            tell_thread=tell_thread,
        )
    streams.publish_space_event("resource_changed", {"collection": "chat", "reason": "t3_widget_dismissed", "thread_id": tid, "env_id": env_id, "request_id": req_id})
    if discussed:
        return 0
    return await _reconcile_open_t3_cards(
        st,
        target_env_id=env_id,
        target_thread_id=tid,
        target_request_id=req_id,
        action_types=("t3_respond",),
        force_withdraw=True,
        withdraw_reason="已在聊天中收起这条待确认卡",
    )


async def sync_once(st: Any, *, run_governance: bool = True) -> dict[str, Any]:
    """工坊巡检单轮（Kettu-only）：回收孤儿回执、巡检自动交付委托与直连 Kettu 盯梢、自动销账已处理台面卡。"""
    pool = getattr(st, "pool", None)
    sealer = getattr(st, "sealer", None)
    cards_withdrawn = 0
    kettu_woken = 0
    if pool is not None:
        try:
            cards_withdrawn = int(await _reconcile_open_t3_cards(st) or 0)
        except Exception:  # noqa: BLE001
            log.warning("workshop_sync: card_reconciler failed", exc_info=True)
        if run_governance:
            try:
                await t3_chat_bridge.reap_orphaned_t3_watch_tasks(pool, sealer)
            except Exception:  # noqa: BLE001
                log.debug("workshop_sync: reap_orphaned_t3_watch_tasks failed", exc_info=True)
            try:
                await t3_chat_bridge.inspect_start_receipts(st)
            except Exception:  # noqa: BLE001
                log.debug("workshop_sync: inspect_start_receipts failed", exc_info=True)
            try:
                await workshop_delivery.patrol(st, wake=t3_chat_bridge.wake_nijika_for_t3_watch)
            except Exception:  # noqa: BLE001
                log.debug("workshop_sync: workshop_delivery.patrol failed", exc_info=True)
            try:
                kettu_woken = int(await workshop_kettu.patrol_direct_watches(st, wake=t3_chat_bridge.wake_nijika_for_t3_watch) or 0)
            except Exception:  # noqa: BLE001
                log.debug("workshop_sync: patrol_direct_watches failed", exc_info=True)
    return {
        "ok": True,
        "kettu_online": workshop_kettu.is_online(),
        "kettu_woken": kettu_woken,
        "cards_withdrawn": cards_withdrawn,
        "sampled_at": _now_iso(),
    }


async def run_workshop_sync(st: Any) -> None:
    """常驻后台循环（jobs_registry: workshop_sync）：定时执行 Kettu 盯梢与委托巡检并写心跳。"""
    await asyncio.sleep(4.0)
    while True:
        try:
            await sync_once(st, run_governance=True)
            pool = getattr(st, "pool", None)
            if pool is not None:
                async with pool.acquire() as conn:
                    await db.heartbeat(conn, "workshop_sync")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("workshop_sync: 本轮巡检异常，下轮重试")
        await asyncio.sleep(SYNC_INTERVAL_SEC)


is_t3_approval_target = t3_chat_bridge.is_t3_approval_target
step_widget_delivery = t3_chat_bridge.step_widget_delivery
reconcile_t3_message_echo = t3_chat_bridge.reconcile_t3_message_echo
build_t3_chat_widget = t3_chat_bridge.build_t3_chat_widget
refresh_t3_widgets = t3_chat_bridge.refresh_t3_widgets
handle_t3_widget_submit = t3_chat_bridge.handle_t3_widget_submit
handle_t3_widget_action = t3_chat_bridge.handle_t3_widget_action
collect_watched_t3_tasks = t3_chat_bridge.collect_watched_t3_tasks
on_t3_watch_task_complete = t3_chat_bridge.on_t3_watch_task_complete
_wake_nijika_for_t3_watch = t3_chat_bridge.wake_nijika_for_t3_watch


def bind_native_hooks(st: Any) -> None:
    """将工坊流唤醒、聊天卡结算、盯梢回收与卡片执行回调绑定到现役 Kettu / 委托栈。"""
    global _BOUND_STATE
    _BOUND_STATE = st
    workshop_kettu.bind_stream_notifier(_notify_thread_stream)
    workshop_state.bind_chat_widget_settler(t3_chat_bridge.settle_open_t3_chat_widgets)
    t3_chat_bridge.bind_workspace_callbacks(reconcile_cards=_reconcile_open_t3_cards)
    nijika_bridge.set_t3_watch_complete_hook(t3_chat_bridge.on_t3_watch_task_complete)
    nijika_bridge.set_t3_watch_claim_hook(t3_chat_bridge.prepare_t3_watch_claim)
    nijika_bridge.bridge_lease.bind_t3_reaper(t3_chat_bridge.reap_orphaned_t3_watch_tasks)
    card_actions.set_t3_executor(execute_card_action)


async def shutdown() -> None:
    """应用停机回收：唤醒所有活跃工坊 SSE 流以便干净退出。"""
    for bucket in list(_THREAD_STREAM_EVENTS.values()):
        for ev in list(bucket):
            ev.set()


def routes() -> list[BaseRoute]:
    http_core.register_error(T3WorkspaceError, 400, "invalid")
    http_core.register_error(T3ForbiddenError, 403, "forbidden")
    http_core.register_error(T3UnreachableError, 502, "t3_unreachable")
    owner_read = http_core.api("sealed", owner_only=True)
    owner_write = http_core.api(("sealed", "write"), owner_only=True)
    owner_start = http_core.api(("sealed", "write"), owner_only=True, rejected_fields={"accepted": False})
    capsule_read = http_core.api("read")
    return [
        Route("/api/workshop/kettu/exchange", http_core.api("kettu_studio")(
            partial(workshop_kettu.api_exchange, observe=quota_unified.shadow_advice)), methods=["POST"]),
        Route("/api/dev/t3-capsule", capsule_read(api_dev_t3_capsule), methods=["GET"]),
        Route("/api/t3/overview", owner_read(api_overview), methods=["GET"]),
        Route("/api/t3/commissions", owner_read(api_commissions), methods=["GET"]),
        Route("/api/t3/board", owner_read(api_board), methods=["GET"]),
        Route("/api/t3/archived", owner_read(api_archived_threads), methods=["GET"]),
        Route("/api/t3/capabilities", owner_read(api_capabilities), methods=["GET"]),
        Route("/api/t3/search", owner_read(api_search), methods=["GET"]),
        Route("/api/t3/attachments", owner_write(api_attachment_upload), methods=["POST"]),
        Route("/api/t3/attachments/{attachment_id}", owner_read(api_attachment_download), methods=["GET"]),
        Route("/api/t3/threads/start", owner_start(api_thread_start), methods=["POST"]),
        Route("/api/t3/threads/settle-completed", owner_write(api_settle_completed), methods=["POST"]),
        Route("/api/t3/threads/{thread_id}/send", owner_write(api_thread_send), methods=["POST"]),
        Route("/api/t3/threads/{thread_id}/configure", owner_write(api_thread_configure), methods=["POST"]),
        Route("/api/t3/threads/{thread_id}/queue", owner_write(api_thread_queue), methods=["POST"]),
        Route("/api/t3/threads/{thread_id}/interrupt", owner_write(api_thread_interrupt), methods=["POST"]),
        Route("/api/t3/threads/{thread_id}/respond", owner_write(api_thread_respond), methods=["POST"]),
        Route("/api/t3/threads/{thread_id}/organize", owner_write(api_thread_organize), methods=["POST"]),
        Route("/api/t3/threads/{thread_id}/diff", owner_read(api_thread_turn_diff), methods=["GET"]),
        Route("/api/t3/threads/{thread_id}/stream", owner_read(api_thread_stream), methods=["GET"]),
        Route("/api/t3/threads/{thread_id}", owner_read(api_thread_detail), methods=["GET"]),
    ]
