"""主对话 + 独立任务次对话运行时真源（Slice 1 · R04–R12）。

设计原则（严格吸纳 GPT-6.3 Astra 红队 R1 审校与 rokbot 源码实战机制）：
1. 复用现有对话管道（start_turn → _start_nijika → Brain.start），通过独立 lane='task' 泳道隔离容量，绝不饿死主对话；
2. 模型调 hakoniwa_task(update/complete) 只提交候选摘要与交付物，所有终态（done/waiting_user/failed/stopped）均由真实运行时结算 Hook 按 task_generation 乐观锁落库；
3. 自动交接单标记 author='system:task_handoff'，从 current_thread、daytalk 与用户授权推断中彻底排除；
4. 严格本人鉴权（HTTP 显式校验 owner_can_read 禁 viewer；MCP 严格校验已认领 task + running run + 真 owner 主线，拒绝 work/agent_chat/viewer/转述授权/缺上下文调用）；
5. 公共空间 SSE 仅发无内容失效信号 tasks_changed，零隐私泄露；人话进度翻译与自然语言“别跑了”诚实停机吸收自 rokbot task-progress.mjs。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse

import asyncpg
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import agent_ui, http_core, nijika_bridge, persona_cards, persona_runtime, streams, task_artifacts, task_execution, task_reliability, task_specialists, viewer, workshop_kettu, workshop_state
from .auth import Principal
from .seal import Sealer

log = logging.getLogger("hakoniwa.chat_tasks")

TASK_HANDOFF_AUTHOR = "system:task_handoff"
MAX_ACTIVE_TASKS = 3
MAX_DELIVERABLES = 12
MAX_TITLE_CHARS = 80
MAX_GOAL_CHARS = 4000
MAX_SUMMARY_CHARS = 1200
MAX_PROGRESS_CHARS = 160

SPECIALIST_LABELS: dict[str, str] = {
    "general": "通用执行",
    "engineering": "开发工坊",
    "research": "深度调研",
    "finance": "财务",
    "mail": "邮件与事务",
    "ops": "设备与运维",
    "mercari": "煤炉经营",
    "ebay": "eBay 经营",
}

TASK_STATUS_ORDER: dict[str, int] = {
    "waiting_user": 0,
    "running": 1,
    "done": 2,
    "failed": 3,
    "stopped": 4,
}

_BOOKKEEPING_TOOL_RE = re.compile(
    r"^(?:hakoniwa_task|create_?tracked_?tasks|update_?tracked_?tasks|list_?tracked_?tasks|todo_?write|set_?status|update_?state|send_?to_?user)$",
    re.IGNORECASE,
)
_STOP_NEGATION_RE = re.compile(
    r"(?:不要|别|不用|勿|别去|先别|暂不|切勿|don'?t|do\s+not|never|not)\s*(?:停|停止|取消|终止|stop|cancel)",
    re.IGNORECASE,
)
_STOP_CMD_RE = re.compile(
    r"^(?:先|现在|立刻|马上|请|帮我|直接|赶紧|给我|都)?"
    r"(?:别跑了?|不用跑了?|不要跑了?|停一下|停掉(?:吧|任务|这个任务|它)?|"
    r"停止(?:运行|执行|任务|这个任务|吧)?|取消(?:当前|这个|全部)?任务|"
    r"我自己(?:去)?(?:做|解决|处理)(?:吧)?|"
    r"stop(?:\s+(?:it|now|this|all|running|tasks?))?|"
    r"cancel(?:\s+(?:it|this|all|current|tasks?))?)"
    r"[！!。.~～，,\s]*$",
    re.IGNORECASE,
)

# 回调依赖注入（由 plain_chat 启动时挂载，避免循环 import 与懒导入）
_runtime_hooks: dict[str, Any] = {
    "start_turn": None,
    "stop_message": None,
    "steer_message": None,
    "live_job": None,
    "recover_launch": None,
}


def register_runtime(
    *,
    start_turn_fn: Any = None,
    stop_message_fn: Any = None,
    steer_message_fn: Any = None,
    live_job_fn: Any = None,
    recover_launch_fn: Any = None,
) -> None:
    if start_turn_fn is not None:
        _runtime_hooks["start_turn"] = start_turn_fn
        task_reliability.register_hooks(start_turn_fn=start_turn_fn, reconcile_stale_tasks_fn=reconcile_stale_tasks)
    if stop_message_fn is not None:
        _runtime_hooks["stop_message"] = stop_message_fn
    if steer_message_fn is not None:
        _runtime_hooks["steer_message"] = steer_message_fn
    if live_job_fn is not None:
        _runtime_hooks["live_job"] = live_job_fn
    if recover_launch_fn is not None:
        _runtime_hooks["recover_launch"] = recover_launch_fn


def specialist_label(raw: Any) -> str:
    return task_specialists.get_specialist_spec(raw, strict=False).label


def normalize_specialist(raw: Any) -> str:
    domain, _ = task_specialists.resolve_specialist(raw, strict=False)
    return domain


def _clip(text: Any, limit: int = 120) -> str:
    clean = " ".join(str(text or "").split()).strip()
    return clean if len(clean) <= limit else clean[: max(1, limit - 1)] + "…"


def _normalize_tool_key(name: str) -> str:
    s = str(name or "").strip()
    s = re.sub(r"^mcp__[^_]+__", "", s)
    return re.sub(r"[^a-z0-9]", "", s.lower())


def is_bookkeeping_tool(raw: Any) -> bool:
    text = str(raw or "").strip()
    if not text:
        return True
    head = re.split(r"[:：\s]", text, maxsplit=1)[0]
    return bool(_BOOKKEEPING_TOOL_RE.match(head))


def _summarize_shell(cmd: str) -> str:
    low = " ".join(cmd.split()).lower()
    if not low:
        return "正在执行终端命令"
    if re.search(r"(?:^|[;&|\s])(?:pytest|vitest|jest|bun\s+test|npm\s+test|xcodebuild)\b", low):
        return "运行测试与构建验证"
    if re.search(r"(?:^|[;&|\s])git\b", low):
        return "执行 Git 操作"
    if re.search(r"(?:^|[;&|\s])(?:scp|rsync|sftp)\b", low):
        return "传输同步文件"
    if re.search(r"(?:^|[;&|\s])(?:curl|wget)\b", low):
        return "请求接口或拉取数据"
    if re.search(r"(?:^|[;&|\s])(?:docker|systemctl|launchctl)\b", low):
        return "检查与管理服务"
    if re.search(r"(?:^|[;&|\s])ssh\b", low):
        return "远程机器检查"
    return f"执行命令：{_clip(cmd, 36)}"


def humanize_activity_label(raw: Any) -> str:
    """将底层工具名/命令翻译为人话实时进度（吸收自 rokbot task-progress.mjs）。"""
    text = " ".join(str(raw or "").split()).strip()
    if not text:
        return ""
    text = re.sub(r"^\[(?:running|done|error|pending)\]\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^执行工具[:：]\s*", "", text)
    text = re.sub(r"^mcp__[^_]+__", "", text).strip()
    if not text:
        return ""
    if ":" in text:
        head, detail = text.split(":", 1)
        head, detail = head.strip(), detail.strip()
    else:
        head, detail = text, ""
    if re.fullmatch(r"[A-Za-z0-9_.-]+", head):
        key = _normalize_tool_key(head)
        if key in ("shell", "bash", "runshell", "exec", "terminal", "command", "runcommand"):
            return _summarize_shell(detail) if detail else "正在执行终端命令"
        if key in ("read", "readfile", "readnote", "listfiles", "listdir", "glob", "ls"):
            return f"查看文件：{_clip(detail, 36)}" if detail else "查看文件内容"
        if key in ("write", "writefile", "edit", "editfile", "strreplace", "applypatch"):
            return f"修改文件：{_clip(detail, 36)}" if detail else "编辑文件"
        if key in ("grep", "search", "searchnotes", "contentsearch", "findinfiles"):
            return f"检索内容：{_clip(detail, 36)}" if detail else "搜索代码与资料"
        if key in ("websearch", "webfetch", "fetchurl", "searchweb"):
            return f"检索网页：{_clip(detail, 36)}" if detail else "检索网络信息"
        if key == "hakoniwanijikat3":
            return "跟进开发工坊会话"
        if key == "hakoniwalist":
            return "查询箱庭日程与账目"
        if key.startswith("mail"):
            return "检索与整理邮件"
        if key.startswith("browser") or key.startswith("computer"):
            return "操作浏览器页面"
        if key == "thinking":
            return "正在分析与思考"
        if key == "hakoniwatask":
            return ""
    return _clip(text, MAX_PROGRESS_CHARS)


def is_stop_task_prompt(text: Any) -> bool:
    """仅识别语义明确的独立停止指令（绝不误杀“不要停止，继续检查”或“把停止按钮改小”）。"""
    if not isinstance(text, str):
        return False
    cleaned = " ".join(text.split()).strip()
    if not cleaned or len(cleaned) > 36:
        return False
    if _STOP_NEGATION_RE.search(cleaned):
        return False
    return bool(_STOP_CMD_RE.match(cleaned))


def _clean_deliverable_url(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s or len(s) > 1000:
        return ""
    if s.startswith("/"):
        return s
    try:
        u = urlparse(s)
    except ValueError:
        return ""
    if u.scheme not in ("https", "http") or not u.netloc:
        return ""
    host = (u.hostname or "").lower()
    if u.scheme == "http" and host not in ("127.0.0.1", "localhost"):
        return ""
    return s


def normalize_deliverables(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, str]] = []
    for item in raw[:MAX_DELIVERABLES]:
        if isinstance(item, str):
            title = _clip(item, 120)
            if title:
                out.append({"title": title, "kind": "note", "detail": "", "url": ""})
            continue
        if not isinstance(item, dict):
            continue
        title = _clip(item.get("title") or item.get("name") or item.get("label") or "", 120)
        if not title:
            continue
        kind = str(item.get("kind") or item.get("type") or "note").strip().lower()
        if kind not in ("link", "file", "note", "report", "commit", "artifact"):
            kind = "note"
        url = _clean_deliverable_url(item.get("url") or item.get("href") or "")
        detail = _clip(item.get("detail") or item.get("summary") or item.get("path") or "", 240)
        out.append({"title": title, "kind": kind, "detail": detail, "url": url})
    return out


def open_deliverables(sealer: Sealer, raw: Any) -> list[dict[str, str]]:
    if not raw:
        return []
    try:
        parsed = json.loads(sealer.open(str(raw)))
    except (ValueError, TypeError):
        return []
    return normalize_deliverables(parsed)


def _plain_from_parts(parts: list[dict[str, Any]]) -> str:
    chunks = [str(p.get("text") or "").strip() for p in parts if isinstance(p, dict) and p.get("type") == "text"]
    return "\n".join(c for c in chunks if c).strip()


def _extract_live_step_label(steps: Any) -> str:
    if not isinstance(steps, list):
        return ""
    for step in reversed(steps):
        if not isinstance(step, dict):
            continue
        name = str(step.get("tool") or step.get("name") or step.get("label") or "").strip()
        if not name or is_bookkeeping_tool(name):
            continue
        detail = str(step.get("summary") or step.get("detail") or step.get("title") or "").strip()
        raw = f"{name}: {detail}" if detail and detail != name else name
        human = humanize_activity_label(raw)
        if human:
            return human
    return ""


def _publish_tasks_changed(reason: str = "update", thread_id: int | None = None) -> None:
    """公共空间 SSE 仅广播无内容失效 ping（R12 / P2-02：带单调版本序号，绝不泄露私密标题或摘要）。"""
    try:
        task_execution.publish_tasks_changed_after_commit(reason, thread_id=thread_id)
    except Exception:  # noqa: BLE001
        log.debug("chat_tasks: failed to publish tasks_changed ping", exc_info=True)


def task_row_view(
    sealer: Sealer,
    row: Any,
    *,
    live_progress: str = "",
    stopping: bool = False,
    deliverables_override: list[dict[str, Any]] | None = None,
    retryable_failed_executions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    keys = set(row.keys()) if hasattr(row, "keys") else set()
    status = str(row["task_status"] or "running")
    raw_spec = (row["task_domain"] if ("task_domain" in keys and row["task_domain"]) else None) or row["task_specialist"]
    spec_obj = task_specialists.get_specialist_spec(raw_spec, strict=False)
    progress = live_progress or (sealer.open(row["task_progress_label"]) if row["task_progress_label"] else "")
    if stopping and status == "running":
        progress = "正在安全停下…"
    elif not progress and status == "running":
        progress = "正在推进任务…"
    summary = sealer.open(row["task_summary"]) if row["task_summary"] else ""
    goal = sealer.open(row["task_goal"]) if row["task_goal"] else ""
    deliverables = deliverables_override if deliverables_override is not None else open_deliverables(sealer, row["task_deliverables"])
    plan_steps, steps_rev = task_artifacts.open_plan_steps(
        sealer,
        row["task_plan_steps"] if "task_plan_steps" in keys else "",
        int(row["task_steps_revision"] or 0) if "task_steps_revision" in keys else 0,
    )
    workshop_id = str(row["task_workshop_id"] or "") if "task_workshop_id" in keys else ""
    task_source = str(row["task_source"] or "user") if "task_source" in keys else "user"
    exec_identity = str(row["task_execution_identity"] or "owner_task") if "task_execution_identity" in keys else "owner_task"
    # R5 P1-09：统一正式交付、候选与总产物三口径（与回执严格一致）
    delivered_count = sum(
        1 for d in deliverables
        if isinstance(d, dict)
        and d.get("delivery_state") == "delivered"
        and d.get("verification_level") in ("source_verified", "acceptance_verified")
    )
    total_artifacts_count = len(deliverables)
    candidates_count = max(0, total_artifacts_count - delivered_count)
    # R5 P2-02：完整生命周期停止可用性与不可停止原因
    resume_pending = bool(row["task_resume_pending"]) if "task_resume_pending" in keys else False
    stop_req_at = row["task_stop_requested_at"] if "task_stop_requested_at" in keys else None
    can_stop = status in ("running", "waiting_user") or resume_pending or (stop_req_at is not None and status not in ("done", "failed", "stopped"))
    stop_disabled_reason = "" if can_stop else f"任务已处于终态（{status}）"
    return {
        "id": int(row["id"]),
        "thread_id": int(row["id"]),
        "title": sealer.open(row["title"]) if row["title"] else "后台任务",
        "thread_kind": "task",
        "status": "stopping" if (stopping and status == "running") else status,
        "raw_status": status,
        "specialist": spec_obj.domain,
        "task_domain": spec_obj.domain,
        "execution_profile": spec_obj.execution_profile,
        "specialist_label": spec_obj.label,
        "profile_label": spec_obj.profile_label,
        "goal": goal,
        "summary": summary,
        "progress_label": progress,
        "plan_steps": plan_steps,
        "steps_revision": steps_rev,
        "plan_progress": task_artifacts.plan_progress_summary(plan_steps),
        "workshop_id": workshop_id,
        "task_source": task_source,
        "execution_identity": exec_identity,
        "deliverables": deliverables,
        "deliverables_count": delivered_count,
        "candidates_count": candidates_count,
        "total_artifacts_count": total_artifacts_count,
        "parent_thread_id": int(row["parent_thread_id"]) if row["parent_thread_id"] is not None else None,
        "parent_message_id": int(row["parent_message_id"]) if row["parent_message_id"] is not None else None,
        "active_message_id": int(row["task_active_message_id"]) if row["task_active_message_id"] is not None else None,
        "generation": int(row["task_generation"] or 0),
        "started_at": row["task_started_at"].isoformat() if row["task_started_at"] is not None else None,
        "finished_at": row["task_finished_at"].isoformat() if row["task_finished_at"] is not None else None,
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] is not None else None,
        "unread": row["unread_at"] is not None,
        "stoppable": can_stop,
        "can_stop": can_stop,
        "stop_disabled_reason": stop_disabled_reason,
        "stopping": bool((stopping or stop_req_at is not None) and status == "running"),
        **({"retryable_failed_executions": list(retryable_failed_executions)} if retryable_failed_executions is not None else {}),
    }


def task_card_part(view: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "task_card",
        "task_thread_id": view["thread_id"],
        "title": view["title"],
        "specialist": view["specialist"],
        "specialist_label": view["specialist_label"],
        "status": view["status"],
        "progress_label": view["progress_label"],
        "summary": view["summary"],
        "deliverables_count": view["deliverables_count"],
        "candidates_count": view.get("candidates_count", 0),
        "total_artifacts_count": view.get("total_artifacts_count", view["deliverables_count"]),
        "generation": view["generation"],
    }


async def cleanup_leftover_streaming_on_startup(conn: asyncpg.Connection) -> str:
    """R5 P0-02：生产进程启动清理未建 run 的 streaming 消息时，精确豁免可恢复的事件启动/审批续跑原始消息；
    已被用户请求停止或归档的任务绝不豁免、绝不复活。"""
    return await conn.execute(
        """UPDATE chat_messages m
              SET status = 'stopped', finished_at = coalesce(finished_at, now())
            WHERE m.status = 'streaming'
              AND m.run_id IS NULL
              AND NOT EXISTS (
                  SELECT 1
                  FROM chat_messages u
                  JOIN chat_threads t ON t.id = m.thread_id
                  WHERE u.id = m.parent_id AND u.role = 'user' AND u.client_nonce IS NOT NULL
                    AND t.thread_kind = 'task' AND NOT t.archived
                    AND t.task_stop_requested_at IS NULL
                    AND t.task_status NOT IN ('done', 'failed', 'stopped')
                    AND (
                        EXISTS (
                            SELECT 1 FROM task_event_triggers et
                            WHERE et.task_thread_id = t.id
                              AND et.start_idempotency_key = u.client_nonce
                              AND et.status IN ('claimed', 'starting', 'message_created', 'retry_wait')
                        )
                        OR EXISTS (
                            SELECT 1 FROM task_approval_resumes ar
                            WHERE ar.task_thread_id = t.id
                              AND ar.resume_idempotency_key = u.client_nonce
                              AND ar.status IN ('pending', 'claimed', 'message_created')
                        )
                    )
              )"""
    )


async def on_turn_started(conn: asyncpg.Connection, thread_id: int, assistant_message_id: int) -> int | None:
    """任务次对话开启新回合（要求调用方已按 thread→message 锁序持有 chat_threads FOR UPDATE）。
    R5 P0-05/P0-06/P0-07/P1-07：
    - 持久化不可变 task_turns(task_thread_id, task_generation, assistant_message_id) 映射；
    - 仅本人手动发新消息才清空既有 task_stop_requested_at，自动启动（system:task_handoff）绝不无条件清停止意图；
    - 当已认证 owner 本人在 event_prepare 任务次对话里亲自发消息接管时，将线程从只读受限预备升级为 owner_task，
      让本人的明确指示（写备忘、改账本、推进后续）能当场落地；自动启动与审批续跑（system:task_handoff）保持 event_prepare 不提权；
    - 继承上一代尚未解除的必要履约执行器（含审批前刚失败且未被替代的执行器）。"""
    parent_row = await conn.fetchrow(
        """SELECT u.id AS uid, u.role AS urole, u.author AS uauthor
           FROM chat_messages a
           JOIN chat_messages u ON u.id = a.parent_id
           WHERE a.id = $1""",
        int(assistant_message_id),
    )
    parent_author = str(parent_row["uauthor"] or "") if parent_row is not None else ""
    is_automated = parent_author == TASK_HANDOFF_AUTHOR
    is_owner_direct_msg = (
        parent_row is not None
        and str(parent_row["urole"] or "") == "user"
        and parent_author == ""
    )
    row = await conn.fetchrow(
        """UPDATE chat_threads
           SET task_status = 'running',
               task_active_message_id = $2,
               task_generation = task_generation + 1,
               task_summary = '',
               task_progress_label = '',
               task_deliverables = '',
               task_chat_outcome = 'streaming',
               task_stop_requested_at = CASE WHEN $3 THEN task_stop_requested_at ELSE NULL END,
               task_execution_identity = CASE
                   WHEN $4 AND task_execution_identity = 'event_prepare' THEN 'owner_task'
                   ELSE task_execution_identity
               END,
               task_started_at = COALESCE(task_started_at, now()),
               task_finished_at = NULL,
               updated_at = now()
           WHERE id = $1 AND thread_kind = 'task'
           RETURNING task_generation""",
        int(thread_id),
        int(assistant_message_id),
        is_automated,
        is_owner_direct_msg,
    )
    if row is None:
        return None
    new_gen = int(row["task_generation"])
    await conn.execute(
        """INSERT INTO task_turns(task_thread_id, task_generation, assistant_message_id, run_id)
           SELECT $1, $2, $3, m.run_id
             FROM chat_messages m
            WHERE m.id = $3
           ON CONFLICT (assistant_message_id) DO UPDATE
              SET run_id = COALESCE(task_turns.run_id, EXCLUDED.run_id)""",
        int(thread_id),
        new_gen,
        int(assistant_message_id),
    )
    if is_automated and new_gen > 1:
        # R7 P1-02：审批触发的自动续跑回合自动继承上一代拒绝指纹约束，防止换代后模型重复申请已被拒绝的操作
        await conn.execute(
            """INSERT INTO task_approval_denials(task_thread_id, task_generation, fingerprint, item_id)
               SELECT task_thread_id, $2, fingerprint, item_id
                 FROM task_approval_denials
                WHERE task_thread_id = $1 AND task_generation = $2 - 1
               ON CONFLICT (task_thread_id, task_generation, fingerprint) DO NOTHING""",
            int(thread_id),
            new_gen,
        )
    await task_execution.inherit_active_executions_on_new_gen(
        conn, task_thread_id=int(thread_id), new_generation=new_gen
    )
    return new_gen


async def _launch_auto_backfill_promise_task(
    *,
    task_thread_id: int,
    message_id: int,
    title: str,
    goal: str,
    start_turn_fn: Any,
) -> None:
    """事务提交后自动拉起空头支票补建任务，避免“我在后台接着弄”沦为口头放鸽子。"""
    await asyncio.sleep(0.05)
    owner_who = Principal("owner", "owner", frozenset({"read", "write", "sealed"}), via="unbacked_promise_backfill")
    handoff_text = _build_handoff_prompt(title, goal, "general")
    try:
        job = await start_turn_fn(
            owner_who,
            int(task_thread_id),
            None,
            handoff_text,
            [],
            "",
            {
                "client_nonce": f"unbacked_promise:{int(message_id)}",
                "reply_form": "page",
                "task_thread": True,
                "task_handoff": True,
                "task_specialist": "general",
                "task_domain": "general",
                "task_execution_profile": "general",
                "task_source": "user",
                "task_execution_identity": "owner_task",
                "main_thread": False,
                "user_author": TASK_HANDOFF_AUTHOR,
            },
            audit_as="chat_task_auto_backfill",
        )
        if isinstance(job, Response):
            raise RuntimeError(f"start_turn returned HTTP {getattr(job, 'status_code', 503)}")
        _publish_tasks_changed()
    except Exception as exc:  # noqa: BLE001
        log.warning("chat_tasks: auto-backfill launch failed for task=%s: %s", task_thread_id, exc)
        st = http_core.state
        if st is not None and getattr(st, "pool", None) is not None:
            try:
                async with st.pool.acquire() as c:
                    await c.execute(
                        """UPDATE chat_threads
                              SET task_status = 'failed',
                                  task_progress_label = $2,
                                  task_finished_at = now(),
                                  updated_at = now()
                            WHERE id = $1 AND thread_kind = 'task' AND task_generation = 0""",
                        int(task_thread_id),
                        st.sealer.seal(f"自动补建跟进启动失败：{str(exc)[:80]}"),
                    )
                _publish_tasks_changed()
            except Exception:  # noqa: BLE001
                log.exception("chat_tasks: failed to mark auto-backfill task=%s failed", task_thread_id)


async def _try_prepare_unbacked_promise_task(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    main_thread_id: int,
    message_id: int,
    assistant_text: str,
) -> tuple[int, str, str, Any] | None:
    """在主对话已持锁事务内原子准备自动补建任务线程（受 MAX_ACTIVE_TASKS 与幂等去重保护）。"""
    start_turn_fn = _runtime_hooks.get("start_turn")
    if start_turn_fn is None:
        return None
    await conn.execute("SELECT pg_advisory_xact_lock(724801)")
    exists = await conn.fetchval(
        "SELECT id FROM chat_threads WHERE thread_kind = 'task' AND parent_message_id = $1 AND NOT archived LIMIT 1",
        int(message_id),
    )
    if exists is not None:
        return None
    active_cnt = int(
        await conn.fetchval(
            """SELECT count(*) FROM chat_threads
               WHERE thread_kind = 'task' AND NOT archived AND task_status IN ('running', 'waiting_user')"""
        )
        or 0
    )
    if active_cnt >= MAX_ACTIVE_TASKS:
        return None
    meta = await conn.fetchrow(
        """SELECT a.parent_id AS origin_uid, a.run_id AS origin_run_id, u.parts AS user_parts
           FROM chat_messages a
           LEFT JOIN chat_messages u ON u.id = a.parent_id
           WHERE a.id = $1""",
        int(message_id),
    )
    user_excerpt = ""
    if meta is not None and meta["user_parts"]:
        try:
            u_pts = json.loads(sealer.open(meta["user_parts"]))
            if isinstance(u_pts, list):
                user_excerpt = _plain_from_parts(u_pts)[:400]
        except (ValueError, TypeError):
            user_excerpt = ""
    promise_excerpt = _clip(assistant_text, 400)
    title_seed = _clip(user_excerpt or promise_excerpt or "主对话后续跟进", 32)
    title = _clip(f"自动跟进：{title_seed}", MAX_TITLE_CHARS)
    goal = (
        "【运行时自动补建跟进任务】小夏在主对话中承诺将继续/后台推进，但当轮未建后台任务，系统已自动接管为可见任务次对话。\n"
        f"- 原用户诉求：{user_excerpt or '（见主对话上下文）'}\n"
        f"- 主对话承诺的下一步：{promise_excerpt}\n"
        "请直接把上述承诺的可逆后续办到终态并验证；遇到 4 条物理红线再发确认卡，完成后调用 hakoniwa_task(op='complete', ...) 回报结果。"
    )[:MAX_GOAL_CHARS]
    init_steps, init_rev = task_artifacts.normalize_plan_steps(
        task_specialists.default_plan_steps("general"), existing_steps=[], existing_revision=0
    )
    new_row = await conn.fetchrow(
        """INSERT INTO chat_threads(
               title, thread_kind, parent_thread_id, parent_message_id,
               task_origin_user_message_id, task_origin_run_id,
               task_status, task_specialist, task_domain, task_goal, task_progress_label,
               task_plan_steps, task_steps_revision, task_source, task_execution_identity,
               task_generation, task_started_at
           )
           VALUES ($1, 'task', $2, $3, $4, $5, 'running', 'general', 'general', $6, $7, $8, $9, 'user', 'owner_task', 0, now())
           RETURNING id""",
        sealer.seal(title),
        int(main_thread_id),
        int(message_id),
        int(meta["origin_uid"]) if (meta is not None and meta["origin_uid"] is not None) else None,
        int(meta["origin_run_id"]) if (meta is not None and meta["origin_run_id"] is not None) else None,
        sealer.seal(goal),
        sealer.seal("系统检测到后台跟进承诺，已自动建任务继续推进…"),
        task_artifacts.seal_plan_steps(sealer, init_steps, init_rev),
        init_rev,
    )
    return int(new_row["id"]), title, goal, start_turn_fn


async def on_turn_settled(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    thread_id: int,
    message_id: int,
    final_status: str,
    error_text: str = "",
    parts: list[dict[str, Any]] | None = None,
    has_blocking_approval: bool | None = None,
) -> dict[str, Any] | None:
    """运行时真实终态结算 Hook（红队 P0-4/P0-5：严格按 active_message_id 结算，失败/停止优先，开放审批转 waiting_user）。"""
    row = await conn.fetchrow(
        """SELECT id, thread_kind, task_status, task_active_message_id, task_generation, task_summary
           FROM chat_threads
           WHERE id = $1
           FOR UPDATE""",
        int(thread_id),
    )
    if row is None:
        return None
    if str(row["thread_kind"] or "") != "task":
        # R15: 主对话回复完成时检测“承诺稍后回报却无后台任务/定时”的空头支票
        if final_status == "done" and parts is not None:
            tool_names = [
                str(p.get("tool") or p.get("name") or "")
                for p in parts
                if isinstance(p, dict) and p.get("type") == "tool"
            ]
            unbacked = await task_reliability.detect_unbacked_promise(
                conn,
                thread_id=int(thread_id),
                message_id=int(message_id),
                assistant_text=_plain_from_parts(parts),
                tool_names=tool_names,
            )
            if unbacked is not None:
                auto_info = await _try_prepare_unbacked_promise_task(
                    conn,
                    sealer,
                    main_thread_id=int(thread_id),
                    message_id=int(message_id),
                    assistant_text=_plain_from_parts(parts),
                )
                if auto_info is not None:
                    backfill_tid, backfill_title, backfill_goal, backfill_start_fn = auto_info
                    unbacked = {
                        **unbacked,
                        "auto_spawned_task_id": backfill_tid,
                        "message": f"系统核查：刚才的回复提到了后台跟进，已自动补建可见任务（#{backfill_tid}）继续推进，点顶部任务胶囊可随时查看或叫停。",
                    }
                    asyncio.create_task(
                        _launch_auto_backfill_promise_task(
                            task_thread_id=backfill_tid,
                            message_id=int(message_id),
                            title=backfill_title,
                            goal=backfill_goal,
                            start_turn_fn=backfill_start_fn,
                        )
                    )
                parts.append(unbacked)
                await conn.execute(
                    "UPDATE chat_messages SET parts = $2 WHERE id = $1",
                    int(message_id),
                    sealer.seal(json.dumps(parts, ensure_ascii=False)),
                )
        return None
    active_mid = row["task_active_message_id"]
    if active_mid is None or int(active_mid) != int(message_id):
        # 未绑定活跃消息或已被更新一代回合接管，绝不拿旧回合覆盖当前状态
        return None

    expected_gen = int(row["task_generation"] or 0)
    blocking = (
        bool(has_blocking_approval)
        if has_blocking_approval is not None
        else (final_status == "done" and agent_ui.has_open_inline_approval(parts))
    )
    msg_run_id = await conn.fetchval("SELECT run_id FROM chat_messages WHERE id = $1", int(message_id))
    settled = await task_execution.settle_task_state(
        conn,
        sealer,
        task_thread_id=int(thread_id),
        expected_generation=expected_gen,
        chat_settled_status=final_status,
        chat_error=error_text,
        chat_final_text=_plain_from_parts(parts or []),
        chat_parts=parts or [],
        run_id=int(msg_run_id) if msg_run_id is not None else None,
        has_open_approval=True if blocking else None,
        live_chat_streaming=False,
    )
    if settled.get("ok"):
        updated = await conn.fetchrow("SELECT * FROM chat_threads WHERE id = $1 AND thread_kind = 'task'", int(thread_id))
        if updated is not None:
            deliv_sums = await task_artifacts.list_deliverable_summaries(
                conn, sealer, task_thread_id=int(thread_id), task_generation=expected_gen
            )
            return task_row_view(sealer, updated, deliverables_override=deliv_sums)
    return None


async def reconcile_stale_tasks(conn: asyncpg.Connection, sealer: Sealer) -> int:
    """回收孤儿或已脱离观察但任务仍标 running 的残留状态（P0-08：排除受有效事件启动租约保护的零代任务）。"""
    rows = await conn.fetch(
        """SELECT t.id, t.task_active_message_id, t.task_generation,
                  m.status AS msg_status, m.error AS msg_error, m.parts AS msg_parts
           FROM chat_threads t
           LEFT JOIN chat_messages m ON m.id = t.task_active_message_id
           WHERE t.thread_kind = 'task' AND NOT t.archived AND t.task_status = 'running'
             AND NOT COALESCE(t.task_resume_pending, FALSE)
             AND NOT EXISTS (
                 SELECT 1 FROM task_executions te
                 WHERE te.task_thread_id = t.id
                   AND te.required_for_completion
                   AND te.execution_status IN ('starting', 'running', 'waiting_user', 'reconciling', 'stopping')
             )
             AND NOT EXISTS (
                 SELECT 1 FROM task_event_triggers et
                 WHERE et.task_thread_id = t.id
                   AND (
                       (et.status IN ('claimed', 'starting', 'message_created') AND et.lease_until IS NOT NULL AND et.lease_until > now())
                       OR et.status IN ('message_created', 'retry_wait')
                   )
             )
             AND NOT EXISTS (
                 SELECT 1 FROM task_approval_resumes ar
                 WHERE ar.task_thread_id = t.id
                   AND ar.status IN ('pending', 'claimed', 'message_created')
             )
             AND (
                 (t.task_active_message_id IS NOT NULL AND m.status IS DISTINCT FROM 'streaming')
                 OR (t.task_active_message_id IS NULL AND t.task_generation = 0 AND t.updated_at < now() - interval '30 seconds')
             )
           ORDER BY t.id ASC
           LIMIT 30"""
    )
    fixed = 0
    for r in rows:
        tid = int(r["id"])
        amid = r["task_active_message_id"]
        if amid is None:
            async with conn.transaction():
                res = await conn.execute(
                    """UPDATE chat_threads
                       SET task_status = 'failed', task_summary = $2, task_progress_label = '',
                           task_finished_at = now(), updated_at = now()
                       WHERE id = $1 AND thread_kind = 'task' AND task_status = 'running'
                         AND task_generation = 0 AND task_active_message_id IS NULL""",
                    tid,
                    sealer.seal("任务启动中断，已自动回收"),
                )
                if res.endswith("1"):
                    fixed += 1
        else:
            msg_status = str(r["msg_status"] or "stopped")
            raw_parts = r["msg_parts"]
            parsed_parts: list[dict[str, Any]] = []
            if raw_parts:
                try:
                    data = json.loads(sealer.open(raw_parts))
                    if isinstance(data, list):
                        parsed_parts = data
                except (ValueError, TypeError):
                    pass
            async with conn.transaction():
                settled = await on_turn_settled(
                    conn,
                    sealer,
                    thread_id=tid,
                    message_id=int(amid),
                    final_status="failed" if msg_status == "error" else (msg_status if msg_status in ("done", "failed", "stopped") else "stopped"),
                    error_text=str(r["msg_error"] or ""),
                    parts=parsed_parts,
                )
                if settled is not None:
                    fixed += 1
    if fixed:
        _publish_tasks_changed()
    return fixed


async def on_confirm_item_decided(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    item_id: int,
    resumed_threads: list[int] | None = None,
    decision: str = "",
    item_title: str = "",
) -> bool:
    """审批卡处理后同步检查关联的 waiting_user 任务次对话（R6 P0-A/P0-B/P0-C/P1-10）：
    - later（稍后再说）或非法决策绝不写续跑意图，也绝不把任务迁出 waiting_user；
    - accept/reject 幂等复用 record_approval_resume_in_tx（与 butler_items.decide 同事务提交的意图精确对齐）；
    - 绝不在外层事务提交前发 SSE，只返回 changed 由拥有最外层事务的调用方提交后再发。"""
    clean_dec = str(decision or "").strip().lower()[:16]
    if clean_dec not in ("accept", "reject"):
        return False
    # R8 P0-01：若本张审批卡本身仍为 running 或外部副作用回执 unknown/uncertain，绝不登记续跑也绝不解除 waiting_user！
    if await task_reliability.is_approval_item_blocking(conn, int(item_id)):
        return False
    will_resume = {int(x) for x in (resumed_threads or [])}
    if will_resume:
        await task_reliability.record_approval_resume_in_tx(
            conn, sealer, item_id=int(item_id), decision=clean_dec, item_title=str(item_title or ""),
        )
    rows = await conn.fetch(
        """SELECT t.id, t.task_generation, t.task_active_message_id
           FROM chat_threads t
           JOIN chat_messages m ON m.id = t.task_active_message_id
           WHERE t.thread_kind = 'task' AND t.task_status = 'waiting_user' AND m.run_id IS NOT NULL
             AND (
                 EXISTS (SELECT 1 FROM butler_items bi WHERE bi.id = $1 AND bi.run_id = m.run_id)
                 OR EXISTS (SELECT 1 FROM butler_chat_items bci WHERE bci.item_id = $1 AND bci.run_id = m.run_id)
             )
           ORDER BY t.id ASC
           FOR UPDATE OF t""",
        int(item_id),
    )
    changed = False
    for r in rows:
        tid = int(r["id"])
        cur_gen = int(r["task_generation"] or 0)
        blocking_cnt = await task_reliability.count_blocking_approvals_for_message(conn, r["task_active_message_id"])
        if blocking_cnt == 0:
            res = await task_execution.settle_task_state(
                conn,
                sealer,
                task_thread_id=tid,
                expected_generation=cur_gen,
                has_open_approval=False,
            )
            if res.get("changed"):
                changed = True
    return changed


async def attach_task_cards(
    conn: asyncpg.Connection,
    sealer: Sealer,
    messages: list[dict[str, Any]],
    *,
    who: Any = None,
) -> None:
    """将绑定到主对话消息的任务次对话水合为实时 TaskCard（红队 P0-1：仅本人可水合，绝不泄露给旁观账号）。"""
    if who is not None and not persona_cards.owner_can_read(who):
        return
    mids = [int(m["id"]) for m in messages if isinstance(m.get("id"), int) and m.get("role") == "assistant"]
    if not mids:
        return
    rows = await conn.fetch(
        """SELECT * FROM chat_threads
           WHERE thread_kind = 'task' AND parent_message_id = ANY($1::bigint[]) AND NOT archived
           ORDER BY id ASC""",
        mids,
    )
    if not rows:
        return
    deliv_map = await task_artifacts.list_deliverable_summaries_batch(
        conn, sealer, [(int(r["id"]), int(r["task_generation"] or 0)) for r in rows]
    )
    by_parent: dict[int, list[dict[str, Any]]] = {}
    live_job_fn = _runtime_hooks.get("live_job")
    for r in rows:
        amid = r["task_active_message_id"]
        job = live_job_fn(int(amid)) if (live_job_fn and amid is not None) else None
        stopping = bool(job and getattr(job, "stop_requested", False) and not getattr(job, "finished", False))
        card = task_card_part(task_row_view(sealer, r, stopping=stopping, deliverables_override=deliv_map.get(int(r["id"]), [])))
        by_parent.setdefault(int(r["parent_message_id"]), []).append(card)
    for m in messages:
        mid = m.get("id")
        if not isinstance(mid, int) or mid not in by_parent:
            continue
        existing = [p for p in (m.get("parts") or []) if not (isinstance(p, dict) and p.get("type") == "task_card")]
        m["parts"] = existing + by_parent[mid]
    await task_reliability.attach_task_receipts(conn, sealer, messages, who=who)


async def _verify_mcp_owner_turn(
    conn: asyncpg.Connection,
    st: Any,
    who: Principal,
) -> tuple[dict[str, Any] | None, str | None]:
    """红队 P0-6 严格鉴权：必须绑定当前 claimed task + running owner run + 拒绝 work/agent_chat/viewer/转述授权/缺元数据。"""
    if getattr(who, "kind", None) == "viewer" or getattr(who, "via", None) == "viewer":
        return None, "旁观账号无权操作任务次对话"
    scopes = getattr(who, "scopes", frozenset()) or frozenset()
    if getattr(who, "kind", None) != "owner" and "nijika" not in scopes:
        return None, "当前凭证缺少虹夏桥接权限，禁止操作任务次对话"
    turn_meta = nijika_bridge.current_mcp_turn_meta() or {}
    meta_run_id = turn_meta.get("run_id")
    meta_task_id = turn_meta.get("task_id")
    lane = str(turn_meta.get("lane") or "").strip().lower()
    if not isinstance(meta_task_id, int) or not isinstance(meta_run_id, int):
        return None, "缺少已绑定的桥接回合上下文，禁止调用 hakoniwa_task"

    # 必须传 who=None，强制基于 nijika_inbox + butler_runs 真源解析回合隔离态，绝不因 owner 身份短路跳过校验
    tctx = await nijika_bridge.active_turn_context(
        conn,
        st.sealer,
        explicit_run_id=meta_run_id,
        explicit_task_id=meta_task_id,
        lane=lane or None,
        who=None,
        trusted_local_key_ids=getattr(getattr(st, "settings", None), "trusted_local_key_ids", None),
    )
    if tctx.get("_invalid_turn"):
        return None, "当前桥接回合已结束或上下文无效"
    if tctx.get("scope") == "work":
        return None, "工作分舱（work）回合禁止操作个人任务次对话"
    if tctx.get("agent_chat") or tctx.get("trusted_input") is False:
        return None, "外部或非本人受限回合禁止操作任务次对话"
    if tctx.get("relayed_consent_id") or tctx.get("relayed_consent_verified"):
        return None, "转述授权回合禁止创建或改写任务次对话"
    if tctx.get("caller_scopes") is not None or str(tctx.get("actor") or "").startswith("key:"):
        return None, "非本人密钥回合禁止操作任务次对话"

    trow = await conn.fetchrow(
        "SELECT id, run_id, bridge_status, payload FROM nijika_inbox WHERE id = $1",
        meta_task_id,
    )
    if trow is None or str(trow["bridge_status"] or "") != "claimed":
        return None, "当前桥接任务未处于已认领（claimed）状态"
    if trow["run_id"] is not None and int(trow["run_id"]) != int(meta_run_id):
        return None, "桥接任务与回合编号不匹配"

    rrow = await conn.fetchrow(
        """SELECT id, status, coalesce(cancel_requested, false) AS cancelled, trigger, persona_id, origin_thread_id, origin_message_id
           FROM butler_runs WHERE id = $1 FOR SHARE""",
        meta_run_id,
    )
    if rrow is None or rrow["cancelled"] or str(rrow["status"] or "") != "running":
        return None, "当前对话回合已取消或已结束"
    if str(rrow["trigger"] or "") != "owner":
        return None, "仅本人直接发起的回合可操作任务次对话"
    if str(rrow["persona_id"] or persona_runtime.PRIMARY_PERSONA_ID) != persona_runtime.PRIMARY_PERSONA_ID:
        return None, "角色卡隔离会话不可操作主线任务次对话"

    payload_d = nijika_bridge._json_dict(trow["payload"])
    ctx_d = payload_d.get("context") if isinstance(payload_d.get("context"), dict) else {}
    raw_tid = ctx_d.get("chat_thread_id")
    resolved_tid: int | None = None
    if isinstance(raw_tid, int) or (isinstance(raw_tid, str) and raw_tid.isdigit()):
        resolved_tid = int(raw_tid)
    elif rrow["origin_thread_id"] is not None:
        resolved_tid = int(rrow["origin_thread_id"])
    else:
        tid_val = await conn.fetchval("SELECT thread_id FROM chat_messages WHERE run_id = $1 ORDER BY id LIMIT 1", meta_run_id)
        if tid_val is not None:
            resolved_tid = int(tid_val)
    if resolved_tid is None:
        return None, "无法确认当前所属对话线程"

    if await conn.fetchval("SELECT 1 FROM persona_cards WHERE thread_id = $1", resolved_tid):
        return None, "角色卡会话不可操作主线任务次对话"

    asst_mid = await conn.fetchval(
        "SELECT id FROM chat_messages WHERE run_id = $1 AND role = 'assistant' ORDER BY id DESC LIMIT 1",
        meta_run_id,
    )
    return {
        "run_id": int(meta_run_id),
        "task_id": int(meta_task_id),
        "thread_id": int(resolved_tid),
        "assistant_message_id": int(asst_mid) if asst_mid is not None else None,
        "origin_message_id": int(rrow["origin_message_id"]) if rrow["origin_message_id"] is not None else None,
        "context": ctx_d,
    }, None


async def _verify_mcp_event_prepare_turn(
    conn: asyncpg.Connection,
    st: Any,
    who: Principal,
) -> tuple[dict[str, Any] | None, str | None]:
    """Phase B (P0-04): 独立服务端 event_prepare 验证入口。
    仅允许真实 event_prepare:event_prepare 触发的运行操作其唯一绑定的事件预备任务次对话，
    绝不放宽普通 owner 鉴权，绝不跨线程访问。"""
    if getattr(who, "kind", None) == "viewer" or getattr(who, "via", None) == "viewer":
        return None, "旁观账号无权操作任务次对话"
    scopes = getattr(who, "scopes", frozenset()) or frozenset()
    if getattr(who, "kind", None) != "event_prepare" and "nijika" not in scopes:
        return None, "当前凭证无权操作受限事件预备任务"

    turn_meta = nijika_bridge.current_mcp_turn_meta() or {}
    meta_run_id = turn_meta.get("run_id")
    meta_task_id = turn_meta.get("task_id")
    if not isinstance(meta_task_id, int) or not isinstance(meta_run_id, int):
        return None, "缺少已绑定的事件预备桥接回合上下文"

    trow_in = await conn.fetchrow(
        "SELECT id, run_id, bridge_status, sender, payload FROM nijika_inbox WHERE id = $1",
        meta_task_id,
    )
    if trow_in is None or str(trow_in["bridge_status"] or "") != "claimed":
        return None, "当前事件预备桥接任务未处于 claimed 状态"
    if trow_in["run_id"] is not None and int(trow_in["run_id"]) != int(meta_run_id):
        return None, "事件预备桥接任务与运行编号不匹配"

    rrow = await conn.fetchrow(
        """SELECT id, status, coalesce(cancel_requested, false) AS cancelled, trigger, persona_id, origin_thread_id, origin_message_id
           FROM butler_runs WHERE id = $1 FOR SHARE""",
        meta_run_id,
    )
    if rrow is None or rrow["cancelled"] or str(rrow["status"] or "") != "running":
        return None, "当前事件预备回合已取消或已结束"
    if str(rrow["trigger"] or "") != "event_prepare:event_prepare":
        return None, "仅真实 event_prepare 触发的回合可走受限事件入口"
    if str(rrow["persona_id"] or persona_runtime.PRIMARY_PERSONA_ID) != persona_runtime.PRIMARY_PERSONA_ID:
        return None, "角色卡会话不可走事件预备入口"

    payload_d = nijika_bridge._json_dict(trow_in["payload"])
    ctx_d = payload_d.get("context") if isinstance(payload_d.get("context"), dict) else {}
    if str(ctx_d.get("scope") or "").strip().lower() == "work" or bool(ctx_d.get("agent_chat")):
        return None, "工作分舱或外部受限上下文禁止走事件预备入口"
    raw_tid = ctx_d.get("chat_thread_id")
    resolved_tid: int | None = None
    if isinstance(raw_tid, int) or (isinstance(raw_tid, str) and raw_tid.isdigit()):
        resolved_tid = int(raw_tid)
    elif rrow["origin_thread_id"] is not None:
        resolved_tid = int(rrow["origin_thread_id"])
    if resolved_tid is None:
        return None, "无法确认事件预备任务线程"

    if await conn.fetchval("SELECT 1 FROM persona_cards WHERE thread_id = $1", resolved_tid):
        return None, "角色卡会话不可作为事件预备任务"

    task_row = await conn.fetchrow(
        """SELECT id, thread_kind, task_source, task_execution_identity, task_event_trigger_id,
                  task_active_message_id, task_generation, archived
           FROM chat_threads WHERE id = $1""",
        resolved_tid,
    )
    if (
        task_row is None
        or bool(task_row["archived"])
        or str(task_row["thread_kind"] or "") != "task"
        or str(task_row["task_source"] or "") != "event"
        or str(task_row["task_execution_identity"] or "") != "event_prepare"
        or task_row["task_event_trigger_id"] is None
    ):
        return None, "当前线程不是有效的受限事件预备任务"

    ev_ok = await conn.fetchval(
        "SELECT id FROM task_event_triggers WHERE id = $1 AND task_thread_id = $2",
        int(task_row["task_event_trigger_id"]),
        resolved_tid,
    )
    if ev_ok is None:
        return None, "事件触发记录与任务线程不匹配"

    asst_mid = await conn.fetchval(
        "SELECT id FROM chat_messages WHERE run_id = $1 AND role = 'assistant' ORDER BY id DESC LIMIT 1",
        meta_run_id,
    )
    if asst_mid is None or task_row["task_active_message_id"] is None or int(asst_mid) != int(task_row["task_active_message_id"]):
        return None, "当前事件预备回合未绑定到最新活跃消息"

    return {
        "run_id": int(meta_run_id),
        "task_id": int(meta_task_id),
        "thread_id": int(resolved_tid),
        "assistant_message_id": int(asst_mid),
        "origin_message_id": int(rrow["origin_message_id"]) if rrow["origin_message_id"] is not None else None,
        "context": ctx_d,
        "is_event_prepare": True,
        "event_trigger_id": int(ev_ok),
    }, None


def _build_handoff_prompt(title: str, goal: str, specialist: str, *, execution_identity: str = "owner_task") -> str:
    spec = task_specialists.get_specialist_spec(specialist, strict=False)
    directive = task_specialists.build_specialist_directive(specialist, execution_identity=execution_identity)
    return (
        f"【任务次对话交接 · 专才：{spec.label}（{spec.profile_label}）】\n"
        f"任务标题：{title}\n"
        f"任务目标与约束：\n{goal}\n\n"
        f"{directive}\n\n"
        "【执行指引】\n"
        "1. 推进关键阶段时用 hakoniwa_task(op='update', progress='简短人话进度', plan_steps=[...]) 同步可见步骤与进度。\n"
        "2. 办妥前用 hakoniwa_task(op='complete', summary='简明结果摘要', deliverables=[...], plan_steps=[...]) 提交候选交付物，随后直接给出清晰自然的最终回复；最终状态由箱庭运行时统一结算。\n"
        "3. 若遇到需要用户拍板的歧义或敏感边界，直接向用户提问确认，不要擅自猜测。"
    )


async def hakoniwa_task_op(
    st: Any,
    who: Principal,
    *,
    op: str,
    title: str = "",
    goal: str = "",
    specialist: str = "general",
    progress: str = "",
    summary: str = "",
    deliverables: list[Any] | None = None,
    plan_steps: list[Any] | None = None,
    expected_steps_revision: int | None = None,
    action: dict[str, Any] | None = None,
    tool_call_id: str = "",
    tool_name: str = "",
    tool_args: Any = None,
    tool_result: Any = None,
) -> dict[str, Any]:
    """MCP hakoniwa_task 入口：spawn / update / complete / list / check_approval / journal_admit / journal_complete。"""
    clean_op = str(op or "").strip().lower()
    if clean_op not in ("spawn", "update", "complete", "list", "check_approval", "journal_admit", "journal_complete"):
        return {"ok": False, "error": "op 只能是 spawn、update、complete、list、check_approval、journal_admit 或 journal_complete"}

    updated_steps_rev: int | None = None
    async with st.pool.acquire() as conn:
        async with conn.transaction():
            # P0-04：独立分流 event_prepare 与普通 owner 回合，互不放宽
            turn_meta = nijika_bridge.current_mcp_turn_meta() or {}
            meta_run_id = turn_meta.get("run_id")
            is_ep_run = getattr(who, "kind", None) == "event_prepare"
            if not is_ep_run and isinstance(meta_run_id, int):
                trig_v = await conn.fetchval("SELECT trigger FROM butler_runs WHERE id = $1", meta_run_id)
                if str(trig_v or "") == "event_prepare:event_prepare":
                    is_ep_run = True
            if is_ep_run:
                bound, err = await _verify_mcp_event_prepare_turn(conn, st, who)
            else:
                bound, err = await _verify_mcp_owner_turn(conn, st, who)
            if err or bound is None:
                return {"ok": False, "error": err or "无权操作任务次对话"}
            tid = bound["thread_id"]
            trow = await conn.fetchrow(
                """SELECT id, pin_key, thread_kind, task_status, task_active_message_id, task_generation,
                          task_plan_steps, task_steps_revision, task_execution_identity
                   FROM chat_threads WHERE id = $1 FOR UPDATE""",
                tid,
            )
            if trow is None:
                return {"ok": False, "error": "当前对话不存在"}
            exec_identity = str(trow["task_execution_identity"] or "owner_task")
            if (is_ep_run or exec_identity == "event_prepare") and clean_op not in ("update", "complete", "list", "check_approval"):
                return {"ok": False, "error": f"受限事件预备身份（event_prepare）禁止执行 hakoniwa_task(op='{clean_op}')"}

            if clean_op == "list":
                if is_ep_run or exec_identity == "event_prepare":
                    # event_prepare 严禁读取其他用户任务列表，仅返回自身绑定的任务线程
                    rows = await conn.fetch("SELECT * FROM chat_threads WHERE id = $1 AND thread_kind = 'task' AND NOT archived", tid)
                else:
                    rows = await conn.fetch(
                        """SELECT * FROM chat_threads
                           WHERE thread_kind = 'task' AND NOT archived
                           ORDER BY CASE task_status WHEN 'waiting_user' THEN 0 WHEN 'running' THEN 1 ELSE 2 END, updated_at DESC
                           LIMIT 20"""
                    )
                deliv_map = await task_artifacts.list_deliverable_summaries_batch(
                    conn, st.sealer, [(int(r["id"]), int(r["task_generation"] or 0)) for r in rows]
                )
                retry_map = await task_execution.list_retryable_failed_executions_batch(
                    conn, st.sealer, [int(r["id"]) for r in rows]
                )
                items = [
                    task_row_view(
                        st.sealer,
                        r,
                        deliverables_override=deliv_map.get(int(r["id"]), []),
                        retryable_failed_executions=retry_map.get(int(r["id"]), []),
                    )
                    for r in rows
                ]
                return {"ok": True, "tasks": items, "active_count": sum(1 for x in items if x["raw_status"] in ("running", "waiting_user"))}

            if clean_op == "check_approval":
                policy = await task_reliability.check_approval_policy(
                    conn,
                    task_thread_id=tid if str(trow["thread_kind"] or "") == "task" else None,
                    task_generation=int(trow["task_generation"] or 0),
                    item_or_action=action if isinstance(action, dict) else {"title": title, "action": {"type": specialist}},
                )
                return {"ok": True, **policy}

            if clean_op == "journal_admit":
                if str(trow["thread_kind"] or "") != "task":
                    return {"ok": False, "error": "journal_admit 只能在任务次对话里调用"}
                res_j = await task_reliability.admit_tool_intent(
                    conn, st.sealer,
                    task_thread_id=tid,
                    task_generation=int(trow["task_generation"] or 0),
                    tool_call_id=tool_call_id,
                    tool_name=tool_name,
                    args=tool_args,
                )
                return {"ok": True, **res_j}

            if clean_op == "journal_complete":
                if str(trow["thread_kind"] or "") != "task":
                    return {"ok": False, "error": "journal_complete 只能在任务次对话里调用"}
                saved = await task_reliability.complete_tool_intent(
                    conn, st.sealer,
                    task_thread_id=tid,
                    task_generation=int(trow["task_generation"] or 0),
                    tool_call_id=tool_call_id,
                    result=tool_result,
                )
                return {"ok": True, "completed": saved}

            if clean_op in ("update", "complete"):
                if str(trow["thread_kind"] or "") != "task":
                    return {"ok": False, "error": "update / complete 只能在任务次对话里调用"}
                cur_asst = bound.get("assistant_message_id")
                if cur_asst is None or trow["task_active_message_id"] is None or int(trow["task_active_message_id"]) != int(cur_asst):
                    return {"ok": False, "error": "当前回合未绑定到该任务的最新活跃消息，拒绝覆盖"}
                cur_gen = int(trow["task_generation"] or 0)
                sets: list[str] = ["updated_at = now()"]
                args: list[Any] = [tid, cur_gen]
                if progress.strip():
                    human = humanize_activity_label(progress) or _clip(progress, MAX_PROGRESS_CHARS)
                    args.append(st.sealer.seal(human))
                    sets.append(f"task_progress_label = ${len(args)}")
                if summary.strip():
                    args.append(st.sealer.seal(_clip(summary, MAX_SUMMARY_CHARS)))
                    sets.append(f"task_summary = ${len(args)}")
                if plan_steps is not None:
                    existing_steps, existing_rev = task_artifacts.open_plan_steps(
                        st.sealer, trow["task_plan_steps"], int(trow["task_steps_revision"] or 0)
                    )
                    if expected_steps_revision is not None and int(expected_steps_revision) != existing_rev:
                        return {
                            "ok": False,
                            "error": "steps_revision_conflict",
                            "current_steps_revision": existing_rev,
                            "detail": f"步骤版本已更新为 {existing_rev}，请基于最新版本增量更新",
                        }
                    merged_steps, next_rev = task_artifacts.normalize_plan_steps(
                        plan_steps, existing_steps=existing_steps, existing_revision=existing_rev
                    )
                    updated_steps_rev = next_rev
                    args.append(task_artifacts.seal_plan_steps(st.sealer, merged_steps, next_rev))
                    sets.append(f"task_plan_steps = ${len(args)}")
                    args.append(next_rev)
                    sets.append(f"task_steps_revision = ${len(args)}")
                if deliverables is not None:
                    await task_artifacts.record_model_candidates(
                        conn, st.sealer,
                        task_thread_id=tid, task_generation=cur_gen,
                        deliverables=deliverables, run_id=bound.get("run_id"),
                    )
                    deliv_summaries = await task_artifacts.list_deliverable_summaries(
                        conn, st.sealer, task_thread_id=tid, task_generation=cur_gen
                    )
                    args.append(st.sealer.seal(json.dumps(deliv_summaries, ensure_ascii=False)))
                    sets.append(f"task_deliverables = ${len(args)}")
                # 红队 P0-4：update/complete 绝不直接把 task_status 改成 done，终态严格由唯一结算器落库
                await conn.execute(
                    f"UPDATE chat_threads SET {', '.join(sets)} WHERE id = $1 AND thread_kind = 'task' AND task_generation = $2",
                    *args,
                )
            else:
                # op == "spawn"：先核查运行时 hook 已挂载再建线程，防止产出无活跃消息的孤儿任务（红队 P1-1）
                start_turn_fn = _runtime_hooks.get("start_turn")
                if start_turn_fn is None:
                    return {"ok": False, "error": "任务运行时尚未挂载 start_turn"}
                if str(trow["pin_key"] or "") != "main":
                    return {"ok": False, "error": "只有主对话（小夏）可以新开任务次对话"}
                clean_title = _clip(title, MAX_TITLE_CHARS)
                clean_goal = str(goal or "").strip()[:MAX_GOAL_CHARS]
                if not clean_title or not clean_goal:
                    return {"ok": False, "error": "spawn 需要提供非空的 title 和 goal"}
                try:
                    clean_domain, exec_profile = task_specialists.resolve_specialist(specialist, strict=True)
                except ValueError as exc:
                    return {"ok": False, "error": str(exc)}
                spec_obj = task_specialists.get_specialist_spec(clean_domain, strict=False)

                # 与事件任务共享容量串行化锁（advisory lock），防止并发超额
                await conn.execute("SELECT pg_advisory_xact_lock(724801)")
                active_cnt = int(
                    await conn.fetchval(
                        """SELECT count(*) FROM chat_threads
                           WHERE thread_kind = 'task' AND NOT archived AND task_status IN ('running', 'waiting_user')"""
                    )
                    or 0
                )
                if active_cnt >= MAX_ACTIVE_TASKS:
                    return {
                        "ok": False,
                        "error": f"当前已有 {active_cnt} 个进行中或待确认的任务（上限 {MAX_ACTIVE_TASKS} 个），请先等待完成、处理待确认项或停掉一个再开新任务。",
                    }

                # 同一主回合去重（相同 domain+title+goal 不重复建次对话）
                dedup_parent_mid = bound.get("assistant_message_id")
                if dedup_parent_mid is not None:
                    siblings = await conn.fetch(
                        "SELECT * FROM chat_threads WHERE thread_kind = 'task' AND parent_message_id = $1 AND NOT archived ORDER BY id ASC",
                        dedup_parent_mid,
                    )
                    want_fp = hashlib.sha256(f"{clean_domain}:{clean_title}:{clean_goal}".encode("utf-8")).hexdigest()
                    for sib in siblings:
                        sib_title = st.sealer.open(sib["title"]) if sib["title"] else ""
                        sib_goal = st.sealer.open(sib["task_goal"]) if sib["task_goal"] else ""
                        sib_dom, sib_prof = task_specialists.resolve_specialist(sib["task_domain"] or sib["task_specialist"], strict=False)
                        sib_fp = hashlib.sha256(f"{sib_dom}:{sib_title}:{sib_goal}".encode("utf-8")).hexdigest()
                        if sib_fp == want_fp:
                            return {
                                "ok": True,
                                "deduplicated": True,
                                "task_thread_id": int(sib["id"]),
                                "title": sib_title,
                                "specialist": sib_dom,
                                "task_domain": sib_dom,
                                "execution_profile": sib_prof,
                                "specialist_label": specialist_label(sib_dom),
                                "status": str(sib["task_status"] or "running"),
                            }

                init_raw_steps = plan_steps if isinstance(plan_steps, list) and plan_steps else task_specialists.default_plan_steps(clean_domain)
                init_steps, init_rev = task_artifacts.normalize_plan_steps(init_raw_steps, existing_steps=[], existing_revision=0)
                new_row = await conn.fetchrow(
                    """INSERT INTO chat_threads(
                           title, thread_kind, parent_thread_id, parent_message_id,
                           task_origin_user_message_id, task_origin_run_id,
                           task_status, task_specialist, task_domain, task_goal, task_progress_label,
                           task_plan_steps, task_steps_revision, task_source, task_execution_identity,
                           task_generation, task_started_at
                       )
                       VALUES ($1, 'task', $2, $3, $4, $5, 'running', $6, $6, $7, $8, $9, $10, 'user', 'owner_task', 0, now())
                       RETURNING id""",
                    st.sealer.seal(clean_title),
                    tid,
                    dedup_parent_mid,
                    bound.get("origin_message_id"),
                    bound.get("run_id"),
                    clean_domain,
                    st.sealer.seal(clean_goal),
                    st.sealer.seal("任务已派发，准备开始…"),
                    task_artifacts.seal_plan_steps(st.sealer, init_steps, init_rev),
                    init_rev,
                )
                new_tid = int(new_row["id"])

    # 事务已提交，再发无内容 SSE 失效信号（P2-02）
    if clean_op in ("update", "complete"):
        _publish_tasks_changed()
        return {
            "ok": True,
            "task_thread_id": tid,
            "generation": cur_gen,
            **({"steps_revision": updated_steps_rev} if updated_steps_rev is not None else {}),
            "note": "候选进展与交付物已记录，最终状态将在本轮真实结算后自动更新。" if clean_op == "complete" else "任务进展与步骤已更新。",
        }

    # 红队 P0-2：事务提交后通过完整 start_turn → _start_nijika → Brain.start 管道启动任务，绝不写裸 inbox
    owner_who = Principal("owner", who.actor or "owner", frozenset({"read", "write", "sealed"}), via="task_spawn")
    handoff_text = _build_handoff_prompt(clean_title, clean_goal, clean_domain)
    try:
        job = await start_turn_fn(
            owner_who,
            new_tid,
            None,
            handoff_text,
            [],
            "",
            {
                "reply_form": "page",
                "task_thread": True,
                "task_handoff": True,
                "task_specialist": clean_domain,
                "task_domain": clean_domain,
                "task_execution_profile": exec_profile,
                "task_source": "user",
                "task_execution_identity": "owner_task",
                "main_thread": False,
                "user_author": TASK_HANDOFF_AUTHOR,
            },
            audit_as="chat_task_spawn",
        )
    except Exception as exc:  # noqa: BLE001
        log.exception("chat_tasks: failed to start spawned task thread %s", new_tid)
        async with st.pool.acquire() as conn:
            await conn.execute(
                """UPDATE chat_threads
                   SET task_status = 'failed', task_summary = $2, task_progress_label = '', task_finished_at = now(), updated_at = now()
                   WHERE id = $1 AND thread_kind = 'task' AND task_generation = 0 AND task_active_message_id IS NULL""",
                new_tid,
                st.sealer.seal(f"任务启动失败：{_clip(str(exc), 180)}"),
            )
        _publish_tasks_changed()
        return {"ok": False, "error": f"任务启动失败：{_clip(str(exc), 180)}"}

    if isinstance(job, Response):
        async with st.pool.acquire() as conn:
            await conn.execute(
                """UPDATE chat_threads
                   SET task_status = 'failed', task_summary = $2, task_progress_label = '', task_finished_at = now(), updated_at = now()
                   WHERE id = $1 AND thread_kind = 'task' AND task_generation = 0 AND task_active_message_id IS NULL""",
                new_tid,
                st.sealer.seal("箱庭正在忙或重启，任务未能启动"),
            )
        _publish_tasks_changed()
        return {"ok": False, "error": "箱庭当前正忙或重启中，任务未能启动"}

    _publish_tasks_changed()
    return {
        "ok": True,
        "task_thread_id": new_tid,
        "title": clean_title,
        "specialist": clean_domain,
        "task_domain": clean_domain,
        "execution_profile": exec_profile,
        "specialist_label": spec_obj.label,
        "status": "running",
        "active_message_id": int(getattr(job, "message_id", 0) or 0),
        "note": "任务次对话已开启并在独立任务泳道执行。请在主对话简短告诉用户已派单即可，无需重复执行该任务。",
    }


async def stop_workshop_execution(
    pool_or_state: Any,
    *,
    workshop_thread_id: str,
    environment_id: str,
    execution_kind: str,
) -> dict[str, Any]:
    """Phase B (R5 P0-03/P0-04): 唯一可复用生产工坊停止服务（HTTP 停止、自然语言停止、定时对账重试共用）。
    1. mark_watch_stop_requested：持久化 stop_requested 阻止续派并解析真实活动 session；
    2. 未接单自动交付在持锁落盘 stop_requested 后直接确认已停；
    3. 所有其他情形（离线/超时/RPC 受理）一律返回 confirmed_stopped=False，由设备权威观测确认后落 stopped。"""
    st_obj = pool_or_state if hasattr(pool_or_state, "pool") else SimpleNamespace(pool=pool_or_state)
    bare = workshop_kettu.bare_id(workshop_thread_id)
    if environment_id != workshop_kettu.ENV_ID:
        return {"accepted": False, "confirmed_stopped": False}
    try:
        watch_info = await workshop_state.mark_watch_stop_requested(
            st_obj, env_id=environment_id, thread_id=bare
        )
    except Exception:  # noqa: BLE001
        log.warning("chat_tasks: mark_watch_stop_requested failed for wid=%s", bare, exc_info=True)
        watch_info = {"found": False, "is_delivery": False, "active_session_id": bare, "claimed": False}

    if (
        execution_kind == "kettu_delivery"
        and watch_info.get("found")
        and watch_info.get("is_delivery")
        and not watch_info.get("active_session_id")
        and not watch_info.get("claimed")
    ):
        return {"accepted": True, "confirmed_stopped": True}

    target_sid = str(watch_info.get("active_session_id") or "").strip()
    if not target_sid and execution_kind != "kettu_delivery":
        target_sid = bare
    if not target_sid:
        return {"accepted": False, "confirmed_stopped": False}

    rpc_ok = False
    if workshop_kettu.is_online():
        try:
            await workshop_kettu.rpc_call("interrupt", {"thread_id": target_sid})
            rpc_ok = True
        except Exception:  # noqa: BLE001
            log.warning("chat_tasks: interrupt rpc failed for target_sid=%s (root=%s)", target_sid, bare, exc_info=True)
    return {"accepted": rpc_ok, "confirmed_stopped": False, "active_session_id": target_sid}


def make_production_stop_workshop_fn(pool_or_state: Any):
    """生成绑定当前池/状态的生产停止回调，供 event_coalescer / reconcile_pending_executions 注入使用（R5 P0-03）。"""
    async def _stop(*, workshop_thread_id: str, environment_id: str, execution_kind: str) -> dict[str, Any]:
        return await stop_workshop_execution(
            pool_or_state,
            workshop_thread_id=workshop_thread_id,
            environment_id=environment_id,
            execution_kind=execution_kind,
        )
    return _stop


def observe_kettu_snapshot_status(environment_id: str, session_id: str) -> dict[str, Any] | None:
    """从 Kettu 实时内存快照读取带在线标记与采样时间的设备权威观测（R6 P0-E：离线/旧快照绝不可充当终态证明）。"""
    if environment_id != workshop_kettu.ENV_ID or not session_id:
        return None
    snap = workshop_kettu.get_snapshot() or {}
    online = bool(snap.get("online"))
    sampled_at = str(snap.get("sampled_at") or "").strip()
    if not online or not sampled_at:
        return None
    for t in (snap.get("threads") or []):
        if isinstance(t, dict) and str(t.get("thread_id") or "") == session_id:
            raw = str(t.get("status") or "").strip().lower()
            if raw == "idle" and t.get("settled"):
                raw = "completed"
            if not raw:
                return None
            return {
                "status": raw,
                "online": True,
                "sampled_at": sampled_at,
                "source": "kettu_live_snapshot",
                "session_id": session_id,
                "run_id": str(t.get("active_run_id") or t.get("latest_run_id") or ""),
            }
    return None


def build_routes(*, api_wrap: Any, state: Any, body_fn: Any, json_fn: Any) -> list[Route]:
    guard = api_wrap("sealed", owner_only=True)

    def _forbid_non_owner(who: Any) -> Response | None:
        if not persona_cards.owner_can_read(who):
            return json_fn(403, {"ok": False, "error": "forbidden", "detail": "仅本人登录可查看或操作任务次对话"})
        return None

    async def api_list_tasks(request: Request, who: Any) -> Response:
        if (bad := _forbid_non_owner(who)) is not None:
            return bad
        limit = 30
        raw_limit = request.query_params.get("limit")
        if raw_limit and raw_limit.isdigit():
            limit = max(1, min(int(raw_limit), 80))

        async with state.pool.acquire() as conn:
            await task_reliability.watchdog_sweep(conn, state.sealer)
            rows = await conn.fetch(
                """SELECT * FROM chat_threads
                   WHERE thread_kind = 'task' AND NOT archived
                   ORDER BY CASE task_status
                       WHEN 'waiting_user' THEN 0
                       WHEN 'running' THEN 1
                       WHEN 'done' THEN 2
                       WHEN 'failed' THEN 3
                       WHEN 'stopped' THEN 4
                       ELSE 9
                   END ASC, updated_at DESC, id DESC
                   LIMIT $1""",
                limit,
            )
            live_mids = [
                int(r["task_active_message_id"])
                for r in rows
                if r["task_status"] == "running" and r["task_active_message_id"] is not None
            ]
            run_steps_by_mid: dict[int, str] = {}
            if live_mids:
                mrows = await conn.fetch(
                    "SELECT id, run_id FROM chat_messages WHERE id = ANY($1::bigint[])",
                    live_mids,
                )
                live_runs = getattr(getattr(state, "brain", None), "live_runs", None) or {}
                for mr in mrows:
                    rid = mr["run_id"]
                    live = live_runs.get(rid) if rid is not None else None
                    if not isinstance(live, dict):
                        continue
                    lbl = _extract_live_step_label(live.get("tool_log"))
                    if not lbl and live.get("active_tool"):
                        lbl = humanize_activity_label(live.get("active_tool"))
                    if lbl:
                        run_steps_by_mid[int(mr["id"])] = lbl

        async with state.pool.acquire() as conn:
            deliv_map = await task_artifacts.list_deliverable_summaries_batch(
                conn, state.sealer, [(int(r["id"]), int(r["task_generation"] or 0)) for r in rows]
            )
            retry_map = await task_execution.list_retryable_failed_executions_batch(
                conn, state.sealer, [int(r["id"]) for r in rows]
            )
        live_job_fn = _runtime_hooks.get("live_job")
        items: list[dict[str, Any]] = []
        counts = {"waiting_user": 0, "running": 0, "done": 0, "failed": 0, "stopped": 0, "total_active": 0}
        for r in rows:
            amid = int(r["task_active_message_id"]) if r["task_active_message_id"] is not None else None
            job = live_job_fn(amid) if (live_job_fn and amid is not None) else None
            stopping = bool(
                (job and getattr(job, "stop_requested", False) and not getattr(job, "finished", False))
                or (r.get("task_stop_requested_at") is not None and str(r["task_status"] or "") == "running")
            )
            live_lbl = run_steps_by_mid.get(amid, "") if amid is not None else ""
            item = task_row_view(
                state.sealer,
                r,
                live_progress=live_lbl,
                stopping=stopping,
                deliverables_override=deliv_map.get(int(r["id"]), []),
                retryable_failed_executions=retry_map.get(int(r["id"]), []),
            )
            items.append(item)
            st_key = item["raw_status"]
            if st_key in counts:
                counts[st_key] += 1
            if st_key in ("waiting_user", "running"):
                counts["total_active"] += 1

        return json_fn(200, {"ok": True, "tasks": items, "counts": counts})

    async def _stop_task_unified(request: Request, who: Any, tid: int, expected_mid: int | None) -> Response:
        stop_fn = _runtime_hooks.get("stop_message")

        async def _stop_msg(mid: int) -> tuple[int, dict[str, Any]]:
            if stop_fn is None:
                return 503, {"ok": False, "error": "unavailable"}
            resp = await stop_fn(request, who, mid)
            return int(getattr(resp, "status_code", 202)), {}

        code, payload = await task_execution.request_stop(
            state.pool,
            state.sealer,
            task_thread_id=tid,
            expected_message_id=expected_mid,
            stop_message_fn=_stop_msg if stop_fn is not None else None,
            stop_workshop_fn=make_production_stop_workshop_fn(state),
        )
        return json_fn(code, payload)

    async def api_stop_task(request: Request, who: Any) -> Response:
        if (bad := _forbid_non_owner(who)) is not None:
            return bad
        tid = int(request.path_params["thread_id"])
        expected_mid: int | None = None
        try:
            body = await body_fn(request)
            if isinstance(body, dict) and isinstance(body.get("message_id"), int):
                expected_mid = int(body["message_id"])
        except Exception:  # noqa: BLE001
            pass
        return await _stop_task_unified(request, who, tid, expected_mid)

    async def api_steer_task(request: Request, who: Any) -> Response:
        if (bad := _forbid_non_owner(who)) is not None:
            return bad
        tid = int(request.path_params["thread_id"])
        body = await body_fn(request)
        text = str((body or {}).get("text") or "").strip()
        if not text:
            return json_fn(400, {"ok": False, "error": "empty_text", "detail": "请输入要补充的内容"})
        async with state.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT id, task_status, task_active_message_id FROM chat_threads WHERE id = $1 AND thread_kind = 'task'",
                tid,
            )
        if row is None:
            return json_fn(404, {"ok": False, "error": "not_found", "detail": "未找到该任务次对话"})
        amid = row["task_active_message_id"]
        if row["task_status"] == "running":
            # 吸收 rokbot task-progress.mjs：运行中直接说“别跑了/停掉”走统一停止协调器（同步停聊天与工坊）
            if is_stop_task_prompt(text):
                return await _stop_task_unified(request, who, tid, int(amid) if amid is not None else None)
            if amid is not None:
                steer_fn = _runtime_hooks.get("steer_message")
                if steer_fn is not None:
                    return await steer_fn(request, who, int(amid), text)
        return json_fn(409, {"ok": False, "error": "not_running", "detail": "该任务当前不在运行中，请直接作为新消息发送"})

    return [
        Route("/api/chat/tasks", guard(api_list_tasks), methods=["GET"]),
        Route("/api/chat/tasks/{thread_id:int}/stop", guard(api_stop_task), methods=["POST"]),
        Route("/api/chat/tasks/{thread_id:int}/steer", guard(api_steer_task), methods=["POST"]),
    ]
