from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from . import workshop_rules
from .workshop_delivery import MODELS, resolve_phase_model, session_title

BRIDGE_PATH = "/Applications/Kettu.app/Contents/Resources/helpers/kettu-mcp-bridge"
BRIDGE_ARGS = ["mcp", "connect", "kettu"]
SETTINGS_PATH = Path("~/Library/Application Support/Kettu/settings.json")
AGENT = "antigravity"
_ANTIGRAVITY_READY_PRIORITY: tuple[str, ...] = (
    "antigravity",
    "antigravity~agent",
    "antigravity~cat",
    "antigravity~midori",
)
_FULL_ACCESS_MODE = "dangerously-skip-permissions"
_ALLOWED_DELIVERY_MODES = ("default", _FULL_ACCESS_MODE)
PHASE_MODELS: dict[str, str] = {
    p: resolve_phase_model(p)
    for p in ("develop", "fix", "review", "recheck", "second", "accept")
}


class PreStartError(RuntimeError):
    """R10 P0-02：明确发生于发出 start_session 调用前的准备失败（零外部启动，可直接释放 Worker）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
_PENDING_TOOL_RE = re.compile(r"^\s*\[tool:\s*(.+?)\s*\(pending\)\]\s*$")
_COMPLETED_TOOL_RE = re.compile(r"^\s*\[tool:\s*(.+?)\s*\(completed\)\]\s*$", re.I)
_IMAGE_VIEW_RE = re.compile(r"^(?:Viewed image|File)\s+(.+?\.(?:png|jpe?g|webp))$", re.I)
_SCREENSHOT_TOOL_RE = re.compile(r"(?:^|[\s:：_])browser_take_screenshot(?:$|[\s(])", re.I)
_UNSAFE_SHELL_CHARS = frozenset(";&|`$><()\n\r\0")
_SAFE_TEST_PREFIXES: tuple[tuple[str, ...], ...] = (
    ("pytest",),
    ("python", "-m", "pytest"),
    ("python3", "-m", "pytest"),
    ("uv", "run", "pytest"),
)

McpCall = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


def _ensure_stdio_authorized() -> None:
    path = SETTINGS_PATH.expanduser()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            "无法读取 Kettu 设置，需要本人授权开启本机 stdio（mcp.kettu.external.enabled=true 且 httpEnabled=false）"
        ) from exc
    external = ((data.get("mcp") or {}).get("kettu") or {}).get("external") if isinstance(data, dict) else None
    if not isinstance(external, dict) or external.get("enabled") is not True or external.get("httpEnabled") is not False:
        raise RuntimeError(
            "Kettu 外部本机 stdio MCP 未开启或配置不符合安全要求，请由本人授权设置 enabled=true 且 httpEnabled=false"
        )


@asynccontextmanager
async def connect() -> AsyncIterator[McpCall]:
    _ensure_stdio_authorized()
    params = StdioServerParameters(command=BRIDGE_PATH, args=list(BRIDGE_ARGS))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            # Kettu Desktop 新字段（如 running 会话的 model_wait）可能领先于 outputSchema，放宽客户端 schema 校验防误炸 get_session
            async def _tolerant_validate(_tool_name: str, _tool_res: Any) -> None:
                return None
            session.validate_tool_result = _tolerant_validate  # type: ignore[method-assign]

            async def call(name: str, args: dict[str, Any]) -> dict[str, Any]:
                result = await session.call_tool(name, args)
                is_err = getattr(result, "is_error", None)
                if is_err is None:
                    is_err = getattr(result, "isError", False)
                if is_err:
                    err_parts: list[str] = []
                    for item in (getattr(result, "content", None) or []):
                        txt = getattr(item, "text", None) or (item.get("text") if isinstance(item, dict) else None)
                        if isinstance(txt, str) and txt.strip():
                            err_parts.append(txt.strip())
                    detail = " | ".join(err_parts)[:240]
                    raise RuntimeError(f"Kettu MCP 调用失败: {name}" + (f"（{detail}）" if detail else ""))
                content = getattr(result, "structured_content", None)
                if content is None:
                    content = getattr(result, "structuredContent", None)
                if not isinstance(content, dict):
                    raise RuntimeError(f"Kettu MCP 返回缺少 structuredContent: {name}")
                return content

            yield call


def _resolve_workspace(workspace: Path) -> Path:
    if not isinstance(workspace, Path):
        raise TypeError("workspace 必须是 Path")
    resolved = workspace.resolve()
    if not resolved.is_dir() or not (resolved / ".git").exists():
        raise ValueError(f"workspace 必须是已核实的独立 git worktree 或 clone 目录: {workspace}")
    return resolved


def _resolve_model(phase: str) -> str:
    model = PHASE_MODELS.get(phase)
    if not model:
        raise ValueError(f"不支持的 phase: {phase!r}")
    return model


def is_antigravity_agent(raw_agent: Any) -> bool:
    """兼容裸 antigravity 与带非空无空白后缀的 antigravity~<suffix>，严拒空串/裸波浪号/空白后缀/其他代理。"""
    if not isinstance(raw_agent, str):
        return False
    s = raw_agent.strip()
    if s == AGENT:
        return True
    if s.startswith(f"{AGENT}~"):
        suffix = s[len(AGENT) + 1:]
        return bool(suffix) and not any(ch.isspace() for ch in suffix)
    return False


async def resolve_ready_antigravity_agent(
    call: McpCall,
    *,
    raise_prestart: bool = False,
) -> tuple[str, dict[str, Any] | None]:
    """统一解析就绪的 Antigravity 代理（先查裸 antigravity，未命中或报未知 agent 时回退全量列表按优先级选取 antigravity~*）。"""
    first_exc: Exception | None = None
    agents: list[dict[str, Any]] | None = None
    try:
        agents_res = await call("list_agents", {"agent": AGENT})
    except Exception as exc:  # noqa: BLE001
        first_exc = exc
    else:
        raw_agents = agents_res.get("agents") if isinstance(agents_res, dict) else None
        if not isinstance(raw_agents, list) or not all(isinstance(a, dict) for a in raw_agents):
            if raise_prestart:
                raise PreStartError("pre_start_check_failed", "list_agents 返回非法 agents 结构")
            return AGENT, None
        agents = raw_agents
        exact = next((a for a in agents if a.get("id") == AGENT and a.get("status") == "ready"), None)
        if exact is not None:
            return AGENT, exact
        cand_id, cand_info = _resolve_ready_agent(agents, AGENT)
        if cand_info is not None and cand_info.get("status") == "ready":
            return cand_id, cand_info
    try:
        all_res = await call("list_agents", {})
    except Exception as exc:  # noqa: BLE001
        if raise_prestart:
            if first_exc is not None:
                raise PreStartError("agent_not_ready", f"list_agents 调用失败: {exc}") from exc
            return AGENT, next((a for a in (agents or []) if a.get("id") == AGENT), None)
        return AGENT, None
    all_agents = all_res.get("agents") if isinstance(all_res, dict) else None
    if not isinstance(all_agents, list) or not all(isinstance(a, dict) for a in all_agents):
        if raise_prestart:
            raise PreStartError("pre_start_check_failed", "list_agents 返回非法 agents 结构")
        return AGENT, None
    return _resolve_ready_agent(all_agents, AGENT)


def pending_request_version(item: dict[str, Any], *, fallback_request_id: str = "") -> str:
    """对权限请求的完整审批内容（request_id、kind、title、command、reason、origin、app、risk、native_only 及排序后的选项）生成逐字节确定性短版本指纹。"""
    rid = str(item.get("request_id") or item.get("entry_id") or fallback_request_id or "")
    raw_kind = str(item.get("kind") or "")
    kind_norm = raw_kind.strip().lower()
    opt_tuples = sorted(
        (
            str(o.get("id") or ""),
            str(o.get("kind") or ""),
            str(o.get("name") or ""),
            str(o.get("label") or ""),
        )
        for o in (item.get("options") or [])
        if isinstance(o, dict) and str(o.get("id") or "").strip()
    )
    native_only = (item.get("native_only") is True) or not (kind_norm == "tool" and bool(opt_tuples))
    canonical = json.dumps(
        {
            "request_id": rid,
            "kind": raw_kind,
            "title": str(item.get("title") or ""),
            "command": str(item.get("command") or ""),
            "reason": str(item.get("reason") or ""),
            "origin": str(item.get("origin") or ""),
            "app": str(item.get("app") or ""),
            "risk": str(item.get("risk") or ""),
            "native_only": native_only,
            "options": opt_tuples,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return "kpv-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


_OPT_KIND_TO_DECISION: dict[str, tuple[str, str]] = {
    "allow_once": ("accept", "同意本次"),
    "allow": ("accept", "同意继续"),
    "allow_session": ("acceptForSession", "本次会话均同意"),
    "allow_always": ("acceptAlways", "始终同意"),
    "reject_once": ("decline", "先拒绝"),
    "reject": ("decline", "先拒绝"),
    "deny": ("decline", "先拒绝"),
}


def _derive_decisions_from_options(opts: list[dict[str, Any]]) -> list[dict[str, str]]:
    """严格从桌面真实选项推导审批决策按钮，绝不伪造桌面未提供的授权范围。"""
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for o in opts:
        okind = str(o.get("kind") or "").strip().lower().replace("-", "_")
        mapped = _OPT_KIND_TO_DECISION.get(okind)
        if not mapped:
            continue
        dec, default_lbl = mapped
        if dec in seen:
            continue
        seen.add(dec)
        lbl = str(o.get("label") or o.get("name") or default_lbl).strip() or default_lbl
        out.append({"decision": dec, "label": lbl[:48]})
    return out


def _verify_session(
    data: dict[str, Any],
    *,
    session_id: str,
    project_path: Path,
    expected_model: str,
    require_model: bool,
) -> str:
    if not isinstance(data, dict) or data.get("id") != session_id:
        raise RuntimeError("Kettu 会话 id 不匹配")
    if data.get("started_by_you") is not True or data.get("archived") is not False:
        raise RuntimeError("拒绝未核对会话（非本人发起或已归档）")
    actual_agent = data.get("agent")
    if not is_antigravity_agent(actual_agent):
        raise RuntimeError(f"会话 agent 异常: {data.get('agent')!r}")
    raw_project = data.get("project")
    if not isinstance(raw_project, str) or not raw_project or Path(raw_project).resolve() != project_path:
        raise RuntimeError("会话 project 路径与托管工作树不匹配")
    mode_obj = data.get("mode")
    mode_id = mode_obj.get("id") if isinstance(mode_obj, dict) else mode_obj
    if mode_id is not None and mode_id not in _ALLOWED_DELIVERY_MODES:
        raise RuntimeError(f"会话 mode 异常: {mode_id!r}")
    status = data.get("status")
    if not isinstance(status, str) or not status:
        raise RuntimeError("会话缺少有效 status")
    model_obj = data.get("model")
    model_id = model_obj.get("id") if isinstance(model_obj, dict) else model_obj
    if model_id is None:
        if require_model:
            raise RuntimeError("会话缺少期望模型信息")
    elif model_id != expected_model:
        raise RuntimeError(f"会话模型不匹配: 期望 {expected_model!r}, 实际 {model_id!r}")
    return status


def _safe_test_command(raw_cmd: str) -> str | None:
    if len(raw_cmd) > 260 or any(ch in _UNSAFE_SHELL_CHARS for ch in raw_cmd):
        return None
    try:
        tokens = shlex.split(raw_cmd)
    except ValueError:
        return None
    if not tokens or any(".." in Path(tok).parts for tok in tokens):
        return None
    for prefix in _SAFE_TEST_PREFIXES:
        if tuple(tokens[:len(prefix)]) == prefix and all(
            t in ("-q", "-v", "-x") or re.fullmatch(r"tests/(?:[a-z0-9_]+/)*test_[a-z0-9_]+\.py", t)
            for t in tokens[len(prefix):]
        ):
            return raw_cmd.strip()
    return None


def _permission_hint(history: dict[str, Any]) -> str:
    turns = history.get("turns") if isinstance(history, dict) else None
    safe_cmds: list[str] = []
    if isinstance(turns, list) and turns and isinstance(turns[-1], dict):
        text = turns[-1].get("text")
        if isinstance(text, str):
            for line in text.splitlines():
                match = _PENDING_TOOL_RE.match(line)
                if match and (cmd := _safe_test_command(match.group(1))) and cmd not in safe_cmds:
                    safe_cmds.append(cmd)
    base = "会话正在等待权限审批，请前往 Kettu 原会话查看请求详情"
    if safe_cmds:
        return f"待批本地测试命令提示（仅供参考，无法证明待批原因）: {'; '.join(safe_cmds)}。{base}"
    return base


async def start(call: McpCall, *, workspace: Path, request: str, phase: str, prompt: str) -> str:
    # Phase 1（R10 P0-02 / R11 P1-02）：发出 start_session 之前的所有参数校验、list_agents、响应解析与参数构造
    # 全部纳入 PreStartError 边界，任何格式/类型/就绪异常均确定为零外部启动，绝不进入 start_unconfirmed！
    try:
        project_path = _resolve_workspace(workspace)
        req = request.strip() if isinstance(request, str) else ""
        if not req or not isinstance(prompt, str) or not prompt.strip():
            raise PreStartError("pre_start_check_failed", "request 和 prompt 必须是非空字符串")
        model_id = _resolve_model(phase)
        resolved_agent, agent_info = await resolve_ready_antigravity_agent(call, raise_prestart=True)
        if not agent_info or agent_info.get("status") != "ready":
            raise PreStartError("agent_not_ready", f"Kettu agent {resolved_agent!r} 未就绪")
        raw_models = agent_info.get("models")
        if not isinstance(raw_models, list) or not all(
            isinstance(m, dict) and isinstance(m.get("id"), str) and bool(m["id"].strip()) for m in raw_models
        ):
            raise PreStartError("pre_start_check_failed", "Kettu agent 返回非法 models 结构")
        # R13 P1：对全部模型的 efforts 执行逐元素强校验（不因未选中其他模型而放行畸形载荷）
        for m in raw_models:
            m_effs = m.get("efforts")
            if m_effs is not None and (
                not isinstance(m_effs, (list, tuple, set))
                or not all(isinstance(e, str) and bool(e.strip()) for e in m_effs)
            ):
                raise PreStartError("pre_start_check_failed", "Kettu 模型列表包含非法 efforts 结构")
        model_ids = {m["id"] for m in raw_models}
        if model_id not in model_ids:
            raise PreStartError("model_unavailable", f"模型 {model_id!r} 在 {AGENT!r} 中不可用")
        selected = next(m for m in raw_models if m["id"] == model_id)
        raw_efforts = selected.get("efforts")
        if raw_efforts is not None and raw_efforts and "high" not in raw_efforts:
            raise PreStartError("model_unavailable", f"模型 {model_id!r} 不支持 high 档推理")
        raw_modes = agent_info.get("modes")
        offered_modes: set[str] = set()
        if raw_modes is not None:
            if not isinstance(raw_modes, (list, tuple, set)):
                raise PreStartError("pre_start_check_failed", "Kettu agent 返回非法 modes 结构")
            for m in raw_modes:
                if isinstance(m, str) and m.strip():
                    offered_modes.add(m.strip())
                elif isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"].strip():
                    offered_modes.add(m["id"].strip())
                else:
                    raise PreStartError("pre_start_check_failed", "Kettu agent modes 包含非法元素")
        chosen_mode = _FULL_ACCESS_MODE if _FULL_ACCESS_MODE in offered_modes else "default"
        start_args = {
            "project": str(project_path),
            "worktree": False,
            "agent": resolved_agent,
            "model": model_id,
            **({"effort": "high"} if isinstance(raw_efforts, (list, tuple, set)) and "high" in raw_efforts else {}),
            "mode": chosen_mode,
            "title": session_title(req, phase),
            "prompt": prompt,
        }
    except PreStartError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise PreStartError("pre_start_check_failed", str(exc)) from exc
    # Phase 2：真正发出外部 start_session（此后任何异常结果未知，交由 start_unconfirmed 对账）
    res = await call("start_session", start_args)
    if res.get("held") or res.get("worktree_gone"):
        raise RuntimeError("Kettu 未确认发送，请在原会话核对")
    session_id = res.get("id")
    if not isinstance(session_id, str) or not session_id:
        raise RuntimeError("start_session 未返回有效 id")
    _verify_session(res, session_id=session_id, project_path=project_path, expected_model=model_id, require_model=res.get("status") != "starting")
    return session_id


async def find_session_for_request(
    call: McpCall,
    *,
    workspace: Path,
    request: str,
    phase: str,
) -> dict[str, Any]:
    """R9 P0-01：启动回执丢失或 worker 重启后，按托管工作树路径与完整身份校验向 Kettu 反查真实会话。
    严格区分四类结果：found / unverified / ambiguous / not_found_unconfirmed。
    启动调用结果未知后，校验失败、标题变更、模型未就绪或单次空列表均绝不可返回 confirmed_absent=True！"""
    project_path = _resolve_workspace(workspace)
    req = request.strip() if isinstance(request, str) else ""
    if not req:
        return {"status": "not_found_unconfirmed", "found": False, "confirmed_absent": False}
    expected_title = session_title(req, phase)
    expected_model = _resolve_model(phase)
    try:
        res = await call("list_sessions", {"project": str(project_path)})
    except Exception:  # noqa: BLE001
        return {"status": "not_found_unconfirmed", "found": False, "confirmed_absent": False}
    if not isinstance(res, dict) or not isinstance(res.get("sessions"), list):
        return {"status": "not_found_unconfirmed", "found": False, "confirmed_absent": False}
    workspace_candidates: list[dict[str, Any]] = []
    verified_matches: list[str] = []
    unverified_count = 0
    for s in res["sessions"]:
        if not isinstance(s, dict):
            continue
        raw_proj = s.get("project")
        if not isinstance(raw_proj, str) or not raw_proj:
            continue
        try:
            if Path(raw_proj).resolve() != project_path:
                continue
        except OSError:
            continue
        if s.get("archived") is True:
            continue
        workspace_candidates.append(s)
        sid = str(s.get("id") or "").strip()
        if not sid:
            unverified_count += 1
            continue
        if str(s.get("title") or "").strip() != expected_title:
            unverified_count += 1
            continue
        try:
            _verify_session(
                s,
                session_id=sid,
                project_path=project_path,
                expected_model=expected_model,
                require_model=True,
            )
        except Exception:  # noqa: BLE001
            unverified_count += 1
            continue
        verified_matches.append(sid)
    if len(workspace_candidates) == 0:
        return {"status": "not_found_unconfirmed", "found": False, "confirmed_absent": False}
    if len(workspace_candidates) > 1 or len(verified_matches) > 1:
        return {"status": "ambiguous", "found": False, "confirmed_absent": False, "ambiguous": True}
    if len(verified_matches) == 1 and unverified_count == 0:
        return {"status": "found", "found": True, "confirmed_absent": False, "session_id": verified_matches[0]}
    return {"status": "unverified", "found": False, "confirmed_absent": False, "unverified": True}


def _image_mime(path: Path) -> str | None:
    try:
        if not path.is_file():
            return None
        head = path.read_bytes()[:12]
    except OSError:
        return None
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def _workspace_min_mtime(project_path: Path) -> float:
    git_entry = project_path / ".git"
    marker = (git_entry / "HEAD") if git_entry.is_dir() else git_entry
    try:
        return marker.stat().st_mtime
    except OSError:
        return 0.0


def _visual_evidence(
    history: dict[str, Any],
    *,
    workspace: Path,
    reply: str = "",
    min_mtime: float = 0.0,
) -> list[dict[str, Any]]:
    turns = history.get("turns") if isinstance(history, dict) else None
    if not isinstance(turns, list) or not turns or not isinstance(turns[-1], dict):
        return []
    text = turns[-1].get("text")
    if not isinstance(text, str) or not text:
        return []
    # Never let prose inside last_reply spoof a completed tool line.
    trimmed = reply.strip()
    if trimmed:
        idx = text.rfind(trimmed)
        if idx != -1:
            text = text[:idx]
    attachments: list[dict[str, Any]] = []
    seen: set[str] = set()
    shot_idx = 0
    for line in text.splitlines():
        match = _COMPLETED_TOOL_RE.match(line)
        if not match:
            continue
        desc = match.group(1).strip()
        if _SCREENSHOT_TOOL_RE.search(desc):
            shot_idx += 1
            aid = f"kettu-browser-shot-{shot_idx}"
            if aid not in seen:
                seen.add(aid)
                attachments.append({"id": aid, "type": "image", "mime_type": "image/png"})
        else:
            img_match = _IMAGE_VIEW_RE.match(desc)
            if not img_match:
                continue
            raw_path = img_match.group(1).strip()
            candidate = Path(raw_path).expanduser()
            if not candidate.is_absolute():
                candidate = workspace / candidate
            try:
                resolved = candidate.resolve()
                st = resolved.stat()
            except OSError:
                continue
            if min_mtime > 0 and st.st_mtime < min_mtime - 1.0:
                continue
            mime = _image_mime(resolved)
            if not mime:
                continue
            digest = hashlib.sha256(f"{resolved}:{st.st_size}:{st.st_mtime_ns}".encode()).hexdigest()[:12]
            aid = f"kettu-shot-{digest}"
            if aid not in seen:
                seen.add(aid)
                attachments.append({"id": aid, "type": "image", "mime_type": mime})
        if len(attachments) >= 8:
            break
    return attachments


async def inspect_session(
    call: McpCall,
    *,
    workspace: Path,
    session_id: str,
    phase: str,
    require_model_strict: bool = False,
) -> dict[str, Any]:
    project_path = _resolve_workspace(workspace)
    if not isinstance(session_id, str) or not session_id.strip():
        raise ValueError("session_id 必须是非空字符串")
    model_id = _resolve_model(phase)
    res = await call("get_session", {"id": session_id})
    status = _verify_session(
        res,
        session_id=session_id,
        project_path=project_path,
        expected_model=model_id,
        require_model=(True if require_model_strict else res.get("status") != "starting"),
    )
    if res.get("worktree_gone"):
        raise RuntimeError(f"会话 {session_id} 对应的工作树已消失")
    reply = res.get("last_reply") if status == "ready" and not res.get("reply_cut") and isinstance(res.get("last_reply"), str) else None
    hint = _permission_hint(await call("read_session_history", {"id": session_id, "limit": 1})) if status == "awaiting_permission" else None
    out: dict[str, Any] = {"status": status, "reply": reply, "hint": hint}
    if status == "ready" and phase == "accept" and reply is not None:
        hist = await call("read_session_history", {"id": session_id, "limit": 1})
        shots = _visual_evidence(hist, workspace=project_path, reply=reply, min_mtime=_workspace_min_mtime(project_path))
        if shots:
            out["attachments"] = shots
    return out


_STATUS_MAP = {
    "running": "running",
    "starting": "running",
    "awaiting_permission": "waiting",
    "waiting": "waiting",
    "ready": "completed",
    "error": "failed",
    "failed": "failed",
    "closed": "idle",
}
_TOOL_LINE_RE = re.compile(
    r"^\s*\[tool:\s*(.+?)\s*\((completed|pending|running|error|failed|cancelled)(?:\s*,\s*(?:exit(?:_code|\s+code|\s+status)?|code)\s*[=:]?\s*(-?\d+))?\)\]\s*$",
    re.I,
)
_HISTORY_EXIT_CODE_HEADER_RE = re.compile(
    r"^\s*Command exited with code (-?\d+)\.?\s*$",
)
_SCREENSHOT_PATH_RE = re.compile(
    r"""(?:"([^"]+?\.(?:png|jpe?g|webp))"|'([^']+?\.(?:png|jpe?g|webp))'|((?:/|~/|\./)[^\s"'<>|]+?\.(?:png|jpe?g|webp)))""",
    re.I,
)
_MAX_DIFF_BYTES = 120_000
_MAX_DETAIL_IMAGES = 3
_MAX_DETAIL_IMAGE_BYTES = 1_500_000
_MAX_DETAIL_IMAGES_TOTAL_BYTES = 3_000_000


def map_status(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    return _STATUS_MAP.get(s, s or "idle")


def _extract_id(val: Any) -> str:
    if isinstance(val, dict):
        return str(val.get("id") or "").strip()
    return str(val or "").strip()


def _extract_name(val: Any) -> str:
    if isinstance(val, dict):
        return str(val.get("name") or val.get("id") or "").strip()
    return str(val or "").strip()


def _read_managed_job_project(workspace: Path) -> str:
    """R10 P0-01：从托管工作树 .git/hakoniwa-job.json 读取真实项目归属（四项目通用，取消 /kettu-jobs/ 硬编码箱庭）。"""
    meta_path = workspace / ".git" / "hakoniwa-job.json"
    try:
        if meta_path.is_file():
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                proj = str(data.get("project") or "").strip()
                if proj:
                    return proj
    except (OSError, ValueError):
        pass
    return ""


def infer_project(raw_path: str, project_map: dict[str, Path] | None = None) -> str:
    text = str(raw_path or "").strip()
    if not text:
        return "随手对话"
    norm = text.replace("\\", "/")
    if "/Kettu/scratch/" in norm or "/.t3/scratch" in norm:
        return "随手对话"
    p = Path(text).expanduser()
    try:
        resolved = p.resolve()
    except OSError:
        resolved = p
    managed_proj = _read_managed_job_project(resolved)
    if managed_proj:
        return managed_proj
    for name, root in (project_map or {}).items():
        try:
            r = root.expanduser().resolve()
        except OSError:
            r = root
        if resolved == r or resolved.is_relative_to(r):
            return name
    lower_parts = [part.lower() for part in resolved.parts]
    for part in reversed(lower_parts):
        if part.startswith("hakoniwa") or part == "alife":
            return "箱庭"
        if part.startswith("nenrin"):
            return "年轮"
        if part.startswith("gacha"):
            return "抽卡工坊"
        if part.startswith("rigu"):
            return "日谷自拼盒"
    return resolved.name or "随手对话"


def _split_turn_user_and_body(text: str, agent_name: str) -> tuple[str, str]:
    raw = str(text or "").strip()
    if not raw:
        return "", ""
    rest = raw
    if rest.startswith("The user:"):
        rest = rest[len("The user:"):].lstrip("\n")
    marker = f"\n\n{agent_name}:" if agent_name else ""
    if marker and marker in rest:
        user_text, body = rest.split(marker, 1)
        return user_text.strip(), body
    m = re.search(r"\n\n([A-Z][A-Za-z0-9 _.-]{1,40}):\n", rest)
    if m:
        return rest[:m.start()].strip(), rest[m.end():]
    return rest.strip(), ""


def _strip_reply_tail(body: str, reply: str) -> str:
    trimmed = str(reply or "").strip()
    if not trimmed:
        return body
    idx = body.rfind(trimmed)
    return body[:idx] if idx != -1 else body


def _extract_tool_exit_code(detail: str, status: str, inline_code: int | None = None) -> int | None:
    """仅识别内联退出码或工具头部（Command output: 之前的前 2 行非空行）精确锚定的 Command exited with code N；
    绝不从普通命令输出体宽松匹配，也绝不对无退出码的 (completed) 命令盲目伪造 0。"""
    codes: list[int] = []
    if isinstance(inline_code, int) and not isinstance(inline_code, bool):
        codes.append(inline_code)
    non_empty_seen = 0
    for line in (detail or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith("command output:"):
            break
        non_empty_seen += 1
        if non_empty_seen > 2:
            break
        m = _HISTORY_EXIT_CODE_HEADER_RE.match(line)
        if m:
            try:
                codes.append(int(m.group(1)))
            except ValueError:
                continue
    if not codes:
        return None
    for code in codes:
        if code != 0:
            return code
    if status == "completed":
        return 0
    return None


def _allowed_detail_image_roots(workspace: Path | None) -> tuple[Path, ...]:
    candidates: list[Path] = []
    if workspace is not None:
        try:
            if workspace.is_dir():
                candidates.append(workspace.resolve())
        except OSError:
            pass
    for raw_root in (
        Path("/tmp"),
        Path.home() / "Library" / "Application Support" / "Kettu" / "scratch",
    ):
        try:
            resolved = raw_root.resolve()
            if resolved not in candidates:
                candidates.append(resolved)
        except OSError:
            continue
    return tuple(candidates)


def _extract_turn_image_attachments(
    turn_text: str,
    *,
    workspace: Path | None,
    reply: str = "",
    agent_name: str = "",
    max_images: int = _MAX_DETAIL_IMAGES,
) -> list[dict[str, Any]]:
    """安全提取最新一轮真实图片附件（防 last_reply 伪造、防符号链接/越权目录读取、校验真实位图魔数并受控 base64 编码）。"""
    _, body = _split_turn_user_and_body(turn_text, agent_name)
    if not body:
        return []
    body = _strip_reply_tail(body, reply)
    if not body.strip():
        return []

    raw_candidates: list[str] = []
    in_screenshot_tool = False
    shot_lines_seen = False
    for line in body.splitlines():
        tm = _TOOL_LINE_RE.match(line)
        if tm:
            desc = tm.group(1).strip()
            raw_st = tm.group(2).strip().lower()
            in_screenshot_tool = False
            shot_lines_seen = False
            if raw_st != "completed":
                continue
            img_match = _IMAGE_VIEW_RE.match(desc)
            if img_match:
                raw_candidates.append(img_match.group(1).strip())
            elif _SCREENSHOT_TOOL_RE.search(desc):
                in_screenshot_tool = True
                for pm in _SCREENSHOT_PATH_RE.finditer(desc):
                    hit = next((g for g in pm.groups() if g), "")
                    if hit:
                        raw_candidates.append(hit.strip())
            continue
        if in_screenshot_tool:
            if not line.strip() and shot_lines_seen:
                in_screenshot_tool = False
                shot_lines_seen = False
                continue
            if line.strip():
                shot_lines_seen = True
                for pm in _SCREENSHOT_PATH_RE.finditer(line):
                    hit = next((g for g in pm.groups() if g), "")
                    if hit:
                        raw_candidates.append(hit.strip())

    if not raw_candidates:
        return []

    allowed_roots = _allowed_detail_image_roots(workspace)
    if not allowed_roots:
        return []

    attachments: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    total_bytes = 0
    for raw_path in raw_candidates:
        if len(attachments) >= max_images:
            break
        if not raw_path or "\x00" in raw_path:
            continue
        try:
            cand = Path(raw_path).expanduser()
        except (OSError, RuntimeError):
            continue
        if not cand.is_absolute():
            if workspace is None:
                continue
            cand = workspace / cand
        try:
            if cand.is_symlink():
                continue
            resolved = cand.resolve(strict=True)
            if not resolved.is_file():
                continue
            if not any(resolved.is_relative_to(root) for root in allowed_roots):
                continue
            st = resolved.stat()
        except OSError:
            continue
        if st.st_size <= 0 or st.st_size > _MAX_DETAIL_IMAGE_BYTES or total_bytes + st.st_size > _MAX_DETAIL_IMAGES_TOTAL_BYTES:
            continue
        mime = _image_mime(resolved)
        if not mime:
            continue
        try:
            raw_bytes = resolved.read_bytes()
        except OSError:
            continue
        if not raw_bytes or len(raw_bytes) > _MAX_DETAIL_IMAGE_BYTES or total_bytes + len(raw_bytes) > _MAX_DETAIL_IMAGES_TOTAL_BYTES:
            continue
        digest = hashlib.sha256(raw_bytes).hexdigest()[:12]
        aid = f"kettu-img-{digest}"
        if aid in seen_ids:
            continue
        seen_ids.add(aid)
        total_bytes += len(raw_bytes)
        attachments.append({
            "id": aid,
            "type": "image",
            "mime_type": mime,
            "name": resolved.name[:120],
            "size": len(raw_bytes),
            "data_b64": base64.b64encode(raw_bytes).decode("ascii"),
        })
    return attachments


def parse_turn_text(text: str, agent_name: str, turn_number: int, *, reply: str = "") -> tuple[str, list[dict[str, Any]], str]:
    """Split a Kettu turn string into (user_text, activities, assistant_text)."""
    user_text, body = _split_turn_user_and_body(text, agent_name)
    if not user_text and not body:
        return "", [], ""
    tool_body = _strip_reply_tail(body, reply) if reply else body
    activities: list[dict[str, Any]] = []
    prose_lines: list[str] = []
    current_tool: dict[str, Any] | None = None
    current_inline_ec: int | None = None
    tool_output: list[str] = []

    def _flush_tool() -> None:
        nonlocal current_tool, current_inline_ec, tool_output
        if current_tool is not None:
            detail = "\n".join(tool_output).strip()
            if detail:
                current_tool["detail"] = detail[:1200]
            if current_tool.get("type") == "command_execution":
                ec = _extract_tool_exit_code(detail, str(current_tool.get("status") or ""), current_inline_ec)
                if ec is not None:
                    current_tool["exit_code"] = ec
                    current_tool["exit_code_source"] = "history_text"
                elif str(current_tool.get("status") or "") == "failed":
                    current_tool["exit_code_source"] = "history_text"
            activities.append(current_tool)
            current_tool = None
            current_inline_ec = None
            tool_output = []

    for line in tool_body.splitlines():
        tm = _TOOL_LINE_RE.match(line)
        if tm:
            _flush_tool()
            raw_cmd = tm.group(1).strip()
            raw_st = tm.group(2).strip().lower()
            raw_ec = tm.group(3)
            try:
                current_inline_ec = int(raw_ec) if raw_ec is not None else None
            except ValueError:
                current_inline_ec = None
            st = "completed" if raw_st == "completed" else ("failed" if raw_st in ("error", "failed") else "running")
            is_cmd = not raw_cmd.startswith(("mcp__", '"'))
            current_tool = {
                "id": f"kettu-t{turn_number}-a{len(activities) + 1}",
                "run_id": f"turn-{turn_number}",
                "type": "command_execution" if is_cmd else "tool_call",
                "command": raw_cmd,
                "status": st,
                "detail": "",
            }
            continue
        if current_tool is not None:
            if not line.strip() and tool_output:
                _flush_tool()
            else:
                tool_output.append(line)
        else:
            prose_lines.append(line)
    _flush_tool()
    assistant_text = str(reply or "").strip() if reply and str(reply).strip() else "\n".join(prose_lines).strip()
    return user_text.strip(), activities, assistant_text


def _read_git_state(workspace: str, *, full: bool = False) -> dict[str, Any]:
    path = Path(workspace).expanduser() if workspace else None
    if not path or not path.is_dir() or not (path / ".git").exists():
        return {"branch": "", "files_changed": [], "additions": 0, "deletions": 0, "diff_excerpt": "", "diff_truncated": False, "dirty": False}
    env = {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin", "GIT_TERMINAL_PROMPT": "0"}
    def _run(*args: str) -> str:
        res = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=8)
        return res.stdout if res.returncode == 0 else ""

    branch = _run("rev-parse", "--abbrev-ref", "HEAD").strip()
    porcelain = _run("status", "--porcelain")
    dirty = bool(porcelain.strip())
    diff_range = "HEAD" if dirty else "HEAD~1..HEAD"
    numstat = _run("diff", "--numstat", diff_range)
    files: list[str] = []
    additions = 0
    deletions = 0
    for row in numstat.splitlines():
        parts = row.split("\t")
        if len(parts) >= 3:
            a, d, fname = parts[0], parts[1], parts[2]
            if fname and fname not in files:
                files.append(fname)
            if a.isdigit():
                additions += int(a)
            if d.isdigit():
                deletions += int(d)
    for row in porcelain.splitlines():
        if row.startswith("?? "):
            u = row[3:].strip()
            if u and u not in files:
                files.append(u)
    raw_diff = _run("diff", diff_range)
    cap = _MAX_DIFF_BYTES if full else 16_000
    return {
        "branch": branch,
        "files_changed": files[:200],
        "additions": additions,
        "deletions": deletions,
        "diff_excerpt": raw_diff[:cap],
        "diff_truncated": len(raw_diff) > cap,
        "dirty": dirty,
    }


def _normalize_session_row(s: dict[str, Any], project_map: dict[str, Path] | None = None, *, now_iso: str = "") -> dict[str, Any]:
    raw_path = str(s.get("project") or "").strip()
    title = str(s.get("title") or "").strip() or "Kettu 会话"
    status = map_status(s.get("status"))
    # R10/R13 P1-01：严格保留设备原始环境声明与冲突标记，绝不在归一化时抹平原始环境冲突！
    has_s_env = "environment_id" in s
    has_s_raw_env = "raw_environment_id" in s
    s_env_val = str(s.get("environment_id") or "").strip() if has_s_env else ""
    s_raw_env_val = str(s.get("raw_environment_id") or "").strip() if has_s_raw_env else ""
    env_conflict = False
    if has_s_env and has_s_raw_env and s_env_val != s_raw_env_val:
        raw_env_out = ""
        env_conflict = True
    elif has_s_raw_env:
        raw_env_out = s_raw_env_val
        env_conflict = s_raw_env_val != "kettu-studio"
    elif has_s_env:
        raw_env_out = s_env_val
        env_conflict = s_env_val != "kettu-studio"
    else:
        raw_env_out = "kettu-studio"
    raw_agent = _extract_id(s.get("agent"))
    agent_id = raw_agent or AGENT
    model_id = _extract_id(s.get("model"))
    updated = str(s.get("updated_at") or now_iso or datetime.now(timezone.utc).isoformat())
    parent_id = str(s.get("parent_id") or "").strip()
    return {
        "environment_id": "kettu-studio",
        "raw_environment_id": raw_env_out,
        "raw_environment_conflict": env_conflict,
        "environment_label": "Mac Studio · Kettu",
        "engine": "kettu",
        "thread_id": str(s.get("id") or "").strip(),
        "title": title,
        "project": infer_project(raw_path, project_map),
        "agent": agent_id,
        "provider": agent_id,
        "raw_agent": raw_agent,
        "started_by_you": s.get("started_by_you") if "started_by_you" in s else None,
        "model": model_id,
        "status": status,
        "archived": bool(s.get("archived")),
        "settled": str(s.get("status") or "").lower() == "closed",
        "pinned": False,
        "updated_at": updated,
        "created_at": updated,
        "parent_thread_id": parent_id,
        "is_subagent": bool(parent_id),
        "is_dispatch": title.startswith(("工坊 · ", "虹夏派活 · ")),
        "worktree_path": raw_path,
        "branch": "",
        "latest_message": "",
        "mode": _extract_id(s.get("mode")),
        "effort": _extract_id(s.get("effort")),
    }


async def list_snapshot(call: McpCall, project_map: dict[str, Path] | None = None) -> dict[str, Any]:
    now_iso = datetime.now(timezone.utc).isoformat()
    agents_raw = await call("list_agents", {})
    sessions_raw = await call("list_sessions", {"project": "*"})
    agents_out: list[dict[str, Any]] = []
    providers_out: list[dict[str, Any]] = []
    for a in (agents_raw.get("agents") or []):
        if not isinstance(a, dict) or not a.get("id"):
            continue
        models = [
            {
                "id": str(m.get("id") or ""),
                "name": str(m.get("name") or m.get("id") or ""),
                "efforts": list(m.get("efforts") or []),
            }
            for m in (a.get("models") or [])
            if isinstance(m, dict) and m.get("id")
        ]
        agents_out.append({
            "id": str(a["id"]),
            "name": str(a.get("name") or a["id"]),
            "harness": str(a.get("harness") or a.get("name") or a["id"]),
            "status": str(a.get("status") or "unknown"),
            "models": models,
        })
        providers_out.append({
            "provider": str(a["id"]),
            "label": str(a.get("name") or a["id"]),
            "status": str(a.get("status") or "unknown"),
            "ready": a.get("status") == "ready",
            "models": [{"slug": m["id"], "name": m["name"], "efforts": m["efforts"]} for m in models],
        })
    threads: list[dict[str, Any]] = []
    for s in (sessions_raw.get("sessions") or []):
        if not isinstance(s, dict) or not s.get("id"):
            continue
        row = _normalize_session_row(s, project_map, now_iso=now_iso)
        if not row["archived"]:
            threads.append(row)
    projects_out = [
        {"id": f"kettu:{name}", "title": name, "project": name, "workspace": str(path), "environment_id": "kettu-studio", "environment_label": "Mac Studio · Kettu"}
        for name, path in (project_map or {}).items()
    ]
    return {
        "sampled_at": now_iso,
        "environment": {"id": "kettu-studio", "label": "Mac Studio · Kettu", "engine": "kettu", "online": True},
        "agents": agents_out,
        "capabilities": {"ok": True, "environment_id": "kettu-studio", "environment_label": "Mac Studio · Kettu", "providers": providers_out},
        "projects": projects_out,
        "threads": threads,
    }


async def read_session_detail(
    call: McpCall,
    session_id: str,
    project_map: dict[str, Path] | None = None,
    *,
    include_diff: bool = True,
    max_messages: int = 60,
    include_images: bool = False,
) -> dict[str, Any]:
    now_iso = datetime.now(timezone.utc).isoformat()
    meta_raw = await call("get_session", {"id": session_id})
    hist_raw = await call("read_session_history", {"id": session_id, "limit": max(1, min(int(max_messages or 20), 20))})
    meta = _normalize_session_row(meta_raw, project_map, now_iso=now_iso)
    raw_status = str(meta_raw.get("status") or "").lower()
    raw_turns = hist_raw.get("turns") if isinstance(hist_raw.get("turns"), list) else []
    dict_turns = [(orig_idx, t) for orig_idx, t in enumerate(raw_turns) if isinstance(t, dict)]

    def _turn_num(t: dict[str, Any]) -> int | None:
        val = t.get("number")
        if isinstance(val, int) and not isinstance(val, bool):
            return val
        if isinstance(val, str) and val.strip().isdigit():
            return int(val.strip())
        return None

    if any(_turn_num(t) is not None for _, t in dict_turns):
        # 无论 Kettu MCP 按升序还是 latest-first 倒序返回，均按原生 number 升序归一化，确保最新轮次确定性绑定到最高编号
        dict_turns.sort(key=lambda pair: (0 if _turn_num(pair[1]) is None else 1, _turn_num(pair[1]) or 0, pair[0]))
    turns = [t for _, t in dict_turns]
    messages: list[dict[str, Any]] = []
    activities: list[dict[str, Any]] = []
    runs: list[dict[str, Any]] = []
    image_attachments: list[dict[str, Any]] = []
    workspace_path: Path | None = None
    if meta.get("worktree_path"):
        try:
            cand_ws = Path(str(meta["worktree_path"])).expanduser()
            if cand_ws.is_dir():
                workspace_path = cand_ws.resolve()
        except (OSError, RuntimeError):
            workspace_path = None
    last_reply_raw = meta_raw.get("last_reply") if isinstance(meta_raw.get("last_reply"), str) else ""
    for idx, turn in enumerate(turns):
        tnum = _turn_num(turn) or (idx + 1)
        run_id = f"turn-{tnum}"
        is_last = idx == len(turns) - 1
        turn_reply = last_reply_raw.strip() if is_last and last_reply_raw.strip() else ""
        turn_text = str(turn.get("text") or "")
        turn_agent = str(turn.get("agent") or "")
        u_txt, acts, a_txt = parse_turn_text(turn_text, turn_agent, tnum, reply=turn_reply)
        if is_last and include_images:
            image_attachments = _extract_turn_image_attachments(
                turn_text,
                workspace=workspace_path,
                reply=turn_reply or a_txt,
                agent_name=turn_agent,
            )
        msg_atts = (
            [
                {"id": a["id"], "type": a["type"], "mime_type": a["mime_type"], "name": a["name"], "size": a["size"]}
                for a in image_attachments
            ]
            if is_last and image_attachments
            else []
        )
        if u_txt:
            messages.append({"id": f"{run_id}-u", "role": "user", "text": u_txt, "run_id": run_id, "created_at": meta["updated_at"], "attachments": []})
        activities.extend(acts)
        if a_txt or msg_atts:
            messages.append({"id": f"{run_id}-a", "role": "assistant", "text": a_txt, "run_id": run_id, "created_at": meta["updated_at"], "attachments": msg_atts})
        run_status = meta["status"] if is_last else "completed"
        runs.append({"id": run_id, "status": run_status, "created_at": meta["updated_at"], "completed_at": "" if run_status in ("running", "waiting") else meta["updated_at"]})
    if not messages and last_reply_raw.strip():
        messages.append({"id": "turn-1-a", "role": "assistant", "text": last_reply_raw.strip(), "run_id": "turn-1", "created_at": meta["updated_at"], "attachments": []})
    last_run_id = runs[-1]["id"] if runs else ""
    verify_facts = workshop_rules.extract_turn_verify_facts(activities, run_id=last_run_id)
    meta["run_count"] = len(runs)
    meta["latest_run_id"] = last_run_id
    meta["active_run_id"] = last_run_id if meta["status"] in ("running", "waiting") else ""
    if messages:
        meta["latest_message"] = str(messages[-1].get("text") or "")[:240]
    pending_requests: list[dict[str, Any]] = []
    raw_pending = meta_raw.get("pending_requests")
    if isinstance(raw_pending, list) and raw_pending:
        for item in raw_pending:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "approval")
            req_id = str(item.get("request_id") or item.get("entry_id") or f"kettu-perm:{session_id}:{last_run_id}")
            title = str(item.get("title") or ("等待站点授权" if kind == "origin" else "等待 Kettu 桌面确认"))
            parts = [p for p in (
                f"命令：{item['command']}" if item.get("command") else "",
                f"原因：{item['reason']}" if item.get("reason") else "",
                f"站点：{item['origin']}" if item.get("origin") else "",
                f"应用：{item['app']}" if item.get("app") else "",
            ) if p]
            opts = [
                {"id": str(o.get("id") or ""), "label": str(o.get("name") or o.get("id") or ""), "kind": str(o.get("kind") or "")}
                for o in (item.get("options") or [])
                if isinstance(o, dict) and o.get("id")
            ]
            is_native_only = (item.get("native_only") is True) or not (kind == "tool" and bool(opts))
            derived_decisions = [] if is_native_only else _derive_decisions_from_options(opts)
            req_ver = pending_request_version(item, fallback_request_id=req_id)
            pending_requests.append({
                "request_id": req_id,
                "request_version": req_ver,
                "kind": "approval" if kind == "tool" else kind,
                "is_approval": bool(kind in ("tool", "approval")),
                "title": title,
                "prompt": " · ".join(parts) if parts else _permission_hint(hist_raw),
                "command": str(item.get("command") or ""),
                "reason": str(item.get("reason") or ""),
                "risk": str(item.get("risk") or ""),
                "options": opts,
                "decisions": derived_decisions,
                "native_only": is_native_only,
                "user_only": is_native_only,
                "response_capability": "user_only" if is_native_only else "full",
            })
    elif raw_status == "awaiting_permission":
        hint = _permission_hint(hist_raw)
        fallback_rid = f"kettu-perm:{session_id}:{last_run_id}"
        pending_requests.append({
            "request_id": fallback_rid,
            "request_version": pending_request_version({"request_id": fallback_rid, "kind": "approval", "title": "等待 Kettu 桌面确认", "options": [], "native_only": True}),
            "kind": "approval",
            "is_approval": True,
            "title": "等待 Kettu 桌面确认",
            "prompt": hint,
            "options": [],
            "decisions": [],
            "native_only": True,
            "user_only": True,
            "response_capability": "user_only",
        })
    git_info = _read_git_state(meta["worktree_path"], full=False) if include_diff else {}
    if git_info.get("branch"):
        meta["branch"] = git_info["branch"]
    return {
        "ok": True,
        "sampled_at": now_iso,
        "meta": meta,
        "thread": {"id": session_id, "title": meta["title"], "activeRunId": meta["active_run_id"]},
        "messages": messages,
        "activities": activities,
        "runs": runs,
        "pending_requests": pending_requests,
        "plans": [],
        "subagents": [],
        "queued_messages": [],
        "git": git_info,
        "verify_facts": verify_facts,
        "image_attachments": image_attachments,
        "has_more": int(hist_raw.get("total_turns") or 0) > len(turns),
        "next_before": None,
    }


async def read_session_diff(call: McpCall, session_id: str, project_map: dict[str, Path] | None = None, *, full: bool = False) -> dict[str, Any]:
    meta_raw = await call("get_session", {"id": session_id})
    raw_path = str(meta_raw.get("project") or "").strip()
    git_info = _read_git_state(raw_path, full=full)
    return {
        "ok": True,
        "environment_id": "kettu-studio",
        "thread_id": session_id,
        "branch": git_info.get("branch", ""),
        "files_changed": git_info.get("files_changed", []),
        "additions": git_info.get("additions", 0),
        "deletions": git_info.get("deletions", 0),
        "diff": git_info.get("diff_excerpt", ""),
        "diff_truncated": bool(git_info.get("diff_truncated")),
        "dirty": bool(git_info.get("dirty")),
    }


class UncertainRpcError(RuntimeError):
    """Raised after a mutating Kettu MCP RPC was dispatched and its outcome is unknown."""


class RespondRejectedError(RuntimeError):
    """Raised when Kettu explicitly rejected a permission response (not uncertain)."""


class UncertainLaunchError(UncertainRpcError):
    """Raised when start_session was invoked and outcome cannot be safely retried."""

    def __init__(self, message: str, *, thread_id: str = "", returned_project: str = "", quarantined: bool = False) -> None:
        super().__init__(message)
        self.thread_id = thread_id
        self.returned_project = returned_project
        self.quarantined = quarantined


class LaunchQuarantineError(UncertainLaunchError):
    """Raised after a session ID was created but its verified repo identity does not match."""

    def __init__(self, message: str, *, thread_id: str, returned_project: str = "") -> None:
        super().__init__(message, thread_id=thread_id, returned_project=returned_project, quarantined=True)


def _probe_git_identity(path: Path) -> tuple[str, tuple[Path, Path] | None, str]:
    """区分确认 Git 仓库、确认非 Git 目录与 Git 探测异常：
    返回 ('git', (toplevel, common_dir), '') | ('not_git', None, '') | ('error', None, reason)。"""
    if not path.is_dir():
        return "error", None, "目标路径不存在或不是目录"
    has_dot_git = (path / ".git").exists()
    try:
        proc = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--show-toplevel", "--git-common-dir"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            env={**os.environ, "LC_ALL": "C", "LANG": "C", "GIT_TERMINAL_PROMPT": "0"},
        )
    except subprocess.TimeoutExpired:
        return "error", None, "git rev-parse 超时"
    except (OSError, subprocess.SubprocessError) as exc:
        return "error", None, str(exc)
    if proc.returncode != 0:
        stderr_low = (proc.stderr or "").lower()
        if not has_dot_git and proc.returncode == 128 and "not a git repository" in stderr_low:
            return "not_git", None, ""
        err_msg = (proc.stderr or proc.stdout or f"git rev-parse 退出码 {proc.returncode}").strip()
        return "error", None, err_msg[:200]
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    if len(lines) < 2:
        return "error", None, "git rev-parse 输出不完整"
    top = Path(lines[0])
    common = Path(lines[1])
    if not common.is_absolute():
        common = (path / common).resolve()
    else:
        common = common.resolve()
    return "git", (top.resolve(), common), ""


def _git_identity(path: Path) -> tuple[Path, Path] | None:
    """Return (toplevel, git_common_dir) for an existing directory inside a Git repo, else None."""
    state, ident, _ = _probe_git_identity(path)
    return ident if state == "git" else None


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _assert_session_isolation_flags(sid: str, obj: dict[str, Any], *, require_worktree: bool) -> None:
    obj_id = str(obj.get("id") or "").strip()
    ret_proj = str(obj.get("project") or "").strip()
    if obj_id and obj_id != sid:
        raise LaunchQuarantineError(
            f"已创建会话 {sid}，但会话详情返回不一致编号（{obj_id}），已隔离待核（禁止重派）",
            thread_id=sid,
            returned_project=ret_proj,
        )
    if obj.get("held") or obj.get("worktree_gone"):
        raise LaunchQuarantineError(
            f"已创建会话 {sid}，但 Kettu 报告 held/worktree_gone，无法确认隔离状态，已隔离待核（禁止重派）",
            thread_id=sid,
            returned_project=ret_proj,
        )
    if require_worktree and obj.get("worktree") is False:
        raise LaunchQuarantineError(
            f"已创建会话 {sid}，但 Kettu 降级为非隔离工作区（worktree=False），已隔离待核（禁止重派）",
            thread_id=sid,
            returned_project=ret_proj,
        )


def _path_matches_project(
    returned_project: str,
    expected_path: Path,
    *,
    expected_git: tuple[Path, Path] | None = None,
    require_isolated_worktree: bool = False,
) -> bool:
    """Verify returned session path matches expected project via real filesystem & git-common-dir identity."""
    raw = str(returned_project or "").strip()
    if not raw:
        return False
    try:
        actual = Path(raw).expanduser()
    except (OSError, RuntimeError):
        return False
    if not actual.is_dir():
        return False
    exp_git = expected_git if expected_git is not None else _git_identity(expected_path)
    if exp_git is not None:
        act_git = _git_identity(actual)
        if act_git is None:
            return False
        if not _same_file(act_git[1], exp_git[1]):
            return False
        if require_isolated_worktree and _same_file(act_git[0], exp_git[0]):
            return False
        return True
    if require_isolated_worktree:
        return False
    return _same_file(actual, expected_path)


def _resolve_ready_agent(agents: list[dict[str, Any]], requested: str = "") -> tuple[str, dict[str, Any] | None]:
    """解析目标 Kettu Agent；当默认/别名指向裸 antigravity 且本机使用账号后缀（如 antigravity~agent / antigravity~cat）时自动落到就绪主力号。"""
    req = (requested or "").strip()
    alias_map = {
        "blue": "antigravity",
        "agy": "antigravity",
        "agent": "antigravity~agent",
        "主号": "antigravity~agent",
        "cat": "antigravity~cat",
        "midori": "antigravity~midori",
        "claude": "claude-code",
        "claudeAgent": "claude-code",
    }
    eff = alias_map.get(req, req) or AGENT
    if eff.startswith(f"{AGENT}~") and not is_antigravity_agent(eff):
        return eff, None
    exact = next((a for a in agents if a.get("id") == eff), None)
    if exact and exact.get("status") == "ready":
        return eff, exact
    if eff == AGENT:
        for cand in _ANTIGRAVITY_READY_PRIORITY:
            hit = next((a for a in agents if a.get("id") == cand and a.get("status") == "ready"), None)
            if hit is not None:
                return cand, hit
        any_agy = next((a for a in agents if is_antigravity_agent(a.get("id")) and a.get("status") == "ready"), None)
        if any_agy is not None:
            return str(any_agy["id"]), any_agy
    return eff, exact


def _extract_offered_modes(raw_modes: Any) -> set[str]:
    offered: set[str] = set()
    if isinstance(raw_modes, (list, tuple, set)):
        for m in raw_modes:
            if isinstance(m, str) and m.strip():
                offered.add(m.strip())
            elif isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"].strip():
                offered.add(m["id"].strip())
    return offered


async def launch_interactive(
    call: McpCall,
    *,
    project_path: Path | None,
    project_name: str,
    prompt: str,
    title: str = "",
    agent: str = "",
    model: str = "",
    effort: str = "high",
    worktree: bool = True,
) -> dict[str, Any]:
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("请写清楚要做的事")
    eff_project_name = (project_name or "").strip()
    if not eff_project_name:
        raise ValueError("缺少明确的目标项目")
    resolved_project_path: Path | None = None
    expected_git: tuple[Path, Path] | None = None
    if eff_project_name != "随手对话":
        if project_path is None or not project_path.is_dir():
            raise ValueError(f"目标项目「{eff_project_name}」路径无效或不存在")
        resolved_project_path = project_path.resolve()
        expected_git = _git_identity(resolved_project_path)
        if worktree and expected_git is None:
            raise ValueError(f"目标项目「{eff_project_name}」不是 Git 仓库，已拒绝降级启动隔离工作区")
    agents_res = await call("list_agents", {})
    agents = [a for a in (agents_res.get("agents") or []) if isinstance(a, dict)]
    eff_agent, agent_info = _resolve_ready_agent(agents, agent)
    if not agent_info or agent_info.get("status") != "ready":
        raise RuntimeError(f"Kettu Agent「{eff_agent}」当前未就绪")
    models = [m for m in (agent_info.get("models") or []) if isinstance(m, dict) and m.get("id")]
    req_model = (model or "").strip()
    chosen_model = ""
    chosen_effort = ""
    if req_model:
        hit = next((m for m in models if m.get("id") == req_model), None)
        if hit:
            chosen_model = str(hit["id"])
            if effort and effort in (hit.get("efforts") or []):
                chosen_effort = effort
    elif eff_agent == AGENT or eff_agent.startswith(f"{AGENT}~"):
        hit = next((m for m in models if m.get("id") == "gemini-4-neon"), models[0] if models else None)
        if hit:
            chosen_model = str(hit["id"])
            if "high" in (hit.get("efforts") or []):
                chosen_effort = "high"
    offered_modes = _extract_offered_modes(agent_info.get("modes"))
    args: dict[str, Any] = {
        "agent": eff_agent,
        "prompt": prompt.strip(),
        "report": False,
    }
    if _FULL_ACCESS_MODE in offered_modes:
        args["mode"] = _FULL_ACCESS_MODE
    if title.strip():
        args["title"] = title.strip()[:80]
    if chosen_model:
        args["model"] = chosen_model
    if chosen_effort:
        args["effort"] = chosen_effort
    if resolved_project_path is not None:
        args["project"] = str(resolved_project_path)
        if worktree:
            args["worktree"] = True
    else:
        # Kettu 外部 MCP 要求显式传 project=null 才能开随手/scratch 会话（不能省略字段）
        args["project"] = None
    try:
        res = await call("start_session", args)
    except Exception as exc:
        raise UncertainLaunchError(f"Kettu 启动会话调用中断，结果未明，请核对后再操作: {exc}") from exc
    sid = str((res or {}).get("id") or "").strip() if isinstance(res, dict) else ""
    if not sid:
        raise UncertainLaunchError("Kettu 启动会话未返回有效编号，结果未明，请核对后再操作")

    # Anything failing AFTER a valid SID was created MUST quarantine that SID (never report as clean reject).
    require_wt = bool(resolved_project_path is not None and worktree)
    try:
        _assert_session_isolation_flags(sid, res, require_worktree=require_wt)
        returned_project = str((res.get("worktree_path") if require_wt else "") or res.get("project") or "").strip()
        if resolved_project_path is not None:
            matched = bool(returned_project) and _path_matches_project(
                returned_project,
                resolved_project_path,
                expected_git=expected_git,
                require_isolated_worktree=require_wt,
            )
            if not matched:
                meta = await call("get_session", {"id": sid})
                if isinstance(meta, dict):
                    _assert_session_isolation_flags(sid, meta, require_worktree=require_wt)
                    returned_project = str((meta.get("worktree_path") if require_wt else "") or meta.get("project") or returned_project).strip()
                matched = bool(returned_project) and _path_matches_project(
                    returned_project,
                    resolved_project_path,
                    expected_git=expected_git,
                    require_isolated_worktree=require_wt,
                )
            if not matched:
                raise LaunchQuarantineError(
                    f"已创建会话 {sid}，但其仓库路径（{returned_project or '空'}）未满足目标项目「{eff_project_name}」（{resolved_project_path}{' · 需独立 worktree' if worktree else ''}）身份校验，已隔离待核（禁止重派）",
                    thread_id=sid,
                    returned_project=returned_project,
                )
        resolved_ret_path = ""
        if returned_project:
            resolved_ret_path = str(Path(returned_project).expanduser().resolve())
        elif resolved_project_path is not None:
            resolved_ret_path = str(resolved_project_path)
        return {
            "ok": True,
            "thread_id": sid,
            "environment_id": "kettu-studio",
            "environment_label": "Mac Studio · Kettu",
            "engine": "kettu",
            "project": eff_project_name,
            "project_path": resolved_ret_path,
            "worktree": bool(resolved_project_path is not None and worktree),
            "agent": eff_agent,
            "provider": eff_agent,
            "model": _extract_id(res.get("model")) or chosen_model,
            "title": str(res.get("title") or title.strip() or prompt.strip()[:56]),
            "status": map_status(res.get("status") or "running"),
        }
    except LaunchQuarantineError:
        raise
    except Exception as exc:
        raise LaunchQuarantineError(
            f"已创建会话 {sid}，但后续路径核验或结果构造异常，已隔离待核（禁止重派）: {exc}",
            thread_id=sid,
            returned_project=str(res.get("project") or "").strip() if isinstance(res, dict) else "",
        ) from exc


async def send_session_message(call: McpCall, *, session_id: str, text: str, steer: bool = False) -> dict[str, Any]:
    res = await call("send_message", {"id": session_id, "text": text, "now": bool(steer), "report": False})
    return {
        "ok": True,
        "thread_id": session_id,
        "environment_id": "kettu-studio",
        "environment_label": "Mac Studio · Kettu",
        "status": "steered" if steer else "started",
        "raw": res,
    }


async def stop_session_turn(call: McpCall, *, session_id: str) -> dict[str, Any]:
    await call("stop_session", {"id": session_id})
    return {"ok": True, "thread_id": session_id, "environment_id": "kettu-studio", "status": "interrupted"}


async def organize_session(call: McpCall, *, session_id: str, action: str, value: str = "") -> dict[str, Any]:
    act = (action or "").strip().lower()
    if act in ("archive", "settle"):
        await call("archive_session", {"id": session_id})
    elif act in ("unarchive", "unsettle"):
        await call("unarchive_session", {"id": session_id})
    elif act == "rename":
        if not value.strip():
            raise ValueError("重命名需要提供新标题")
        await call("rename_session", {"id": session_id, "title": value.strip()[:120]})
    else:
        raise ValueError(f"Kettu 会话暂不支持整理动作: {act}")
    return {"ok": True, "thread_id": session_id, "environment_id": "kettu-studio", "action": act}


async def answer_session_permission(call: McpCall, *, session_id: str, request_id: str, option_id: str) -> dict[str, Any]:
    try:
        res = await call("answer_permission", {"id": session_id, "request_id": request_id, "option_id": option_id})
    except Exception as exc:  # noqa: BLE001
        raise UncertainRpcError(f"Kettu 权限响应调用中断或超时，结果未明，请核对后再操作: {exc}") from exc
    if not isinstance(res, dict) or res.get("ok") is False or res.get("answered") is not True:
        err = str(res.get("error") or "").strip() if isinstance(res, dict) else ""
        raise RespondRejectedError(err or f"Kettu 未接受权限响应（request_id={request_id}）")
    return {
        "ok": True,
        "thread_id": session_id,
        "environment_id": "kettu-studio",
        "request_id": request_id,
        "option_id": option_id,
        "answered": True,
    }


async def read_agent_usage_limits(call: McpCall, *, agent: str = "") -> dict[str, Any]:
    args: dict[str, Any] = {"agent": agent.strip()} if agent and agent.strip() else {}
    res = await call("get_agent_usage_limits", args)
    return {
        "ok": True,
        "environment_id": "kettu-studio",
        "agents": list(res.get("agents") or []) if isinstance(res, dict) else [],
    }
