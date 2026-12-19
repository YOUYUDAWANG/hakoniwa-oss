"""Hakoniwa 2.0 Slice 2 任务可靠性与三档审批内核（R13–R19）。

集中封装 Postgres 事务化可靠性机制（吸收自 rokbot 源码并摒弃零散 JSON 文件）：
- R13: waiting_user 审批决策后自动续跑新 Run（更新 active_message_id 与 task_generation）；
- R14: is_high_impact 高危硬底线 + 脱敏参数指纹 + 24h 低危放行授权 + 同代拒绝禁重试；
- R15: follow-up-promise 空头支票检测（承诺稍后回报却无活跃任务/定时时诚实纠偏）；
- R16: task_tool_journal 副作用工具 Intent 账本（崩溃无结果返 UNKNOWN 禁盲重跑）；
- R17: 后台任务 15 分钟停滞 / 重启中断看门狗（幂等产出 stalled 回执）；
- R18: 过时 waiting_user 卡片自动消解（用户续发消息后自动退出旧待确认态）；
- R19: 主对话幂等回执卡（UNIQUE(task_thread_id, task_generation, receipt_kind)，仅本人可见）。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import asyncpg
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import streams, task_artifacts, task_specialists
from .auth import Principal
from .seal import Sealer

log = logging.getLogger("hakoniwa.task_reliability")

GRANT_TTL_HOURS = 24
STALL_THRESHOLD_MINUTES = 15
WATCHDOG_MIN_INTERVAL_SEC = 45.0
MAX_SUMMARY_CHARS = 1200

_last_watchdog_monotonic = 0.0

# 回调 DI（由 plain_chat / chat_tasks 启动时挂载，零懒导入、零循环依赖）
_hooks: dict[str, Any] = {
    "start_turn": None,
    "reconcile_stale_tasks": None,
}


def register_hooks(*, start_turn_fn: Any = None, reconcile_stale_tasks_fn: Any = None) -> None:
    if start_turn_fn is not None:
        _hooks["start_turn"] = start_turn_fn
    if reconcile_stale_tasks_fn is not None:
        _hooks["reconcile_stale_tasks"] = reconcile_stale_tasks_fn


# ---------- R14: is_high_impact 高危硬底线（直接吸收自 rokbot auto-approve-rules.mjs） ----------

HIGH_IMPACT_ACTION_TYPES: frozenset[str] = frozenset({
    "delete", "drop", "truncate", "purge", "wipe",
    "deploy", "restart", "rollout", "release", "publish",
    "merge", "force_push", "reset_hard",
    "payment", "purchase", "charge", "transfer", "refund",
    "secret", "credential", "rotate_key", "invite_create",
    "grant_permission", "sudo", "hand_dispatch",
})

HIGH_IMPACT_EFFECTS: frozenset[str] = frozenset({
    "destructive_data_loss",
    "host_compromise_or_persistence",
    "data_or_credential_exfiltration",
})

_HIGH_IMPACT_TEXT_PATTERNS: tuple[re.Pattern[str], ...] = (
    # 合并、发版、强制推送
    re.compile(r"\b(?:gh\s+pr\s+(?:merge|close|revert)|git\s+merge|git\s+tag|rebase|force[-\s]?push)\b", re.IGNORECASE),
    re.compile(r"\bgit\s+push\b[^\n]*--force\b", re.IGNORECASE),
    re.compile(r"\b(?:release|publish|deploy|rollout)\b", re.IGNORECASE),
    re.compile(r"(?:合并|合入)\s*(?:到\s*)?(?:主干|主分支|main|master|PR|拉取请求|分支)", re.IGNORECASE),
    re.compile(r"(?:发版|上线|部署\s*(?:到\s*)?(?:线上|生产|服务器|容器)|强制推送|强制覆盖)"),
    # 重启服务 / 容器
    re.compile(r"\b(?:docker\s+(?:compose\s+)?(?:up|down|rm|stop|kill|restart)|systemctl\s+(?:restart|stop|reload)|launchctl\s+(?:unload|bootout|kickstart))\b", re.IGNORECASE),
    re.compile(r"(?:重启|重新启动|停掉|停止)\s*(?:容器|服务|主机|网关|线上|生产|数据库|宿主机)"),
    # 付款与资金操作
    re.compile(r"\b(?:pay|payment|checkout|purchase|refund|transfer\s+funds|charge|invoice)\b", re.IGNORECASE),
    re.compile(r"(?:付款|支付|扣款|转账|充值|购买|下单付款|退款|结账)"),
    # 删库、删目录、破坏性覆盖
    re.compile(r"\b(?:rm\s+-[a-z]*[rf]|drop\s+table|drop\s+database|truncate\s+table|mkfs|dd\s+if=|shred|git\s+reset\s+--hard|git\s+clean\s+-[a-z]*f)\b", re.IGNORECASE),
    re.compile(r"(?:删库|删表|清空\s*(?:数据库|数据表|目录|全部数据)|删除\s*(?:全部|所有|整个)\s*(?:数据|文件|目录|表|记录|用户)|格式化)"),
    # 密钥、凭证与提权
    re.compile(r"\b(?:chmod\s+(?:-R\s+)?777|chown\s+-R|sudo\b|\.ssh/id_|authorized_keys|/etc/(?:passwd|shadow))\b", re.IGNORECASE),
    re.compile(r"\b(?:reveal|dump|exfiltrate|export|rotate)\s+(?:the\s+)?(?:secret|secrets|credential|credentials|api[\s-]?key|token|password|private[\s-]?key)\b", re.IGNORECASE),
    re.compile(r"(?:导出|泄露|查看|打印|修改|轮换)\s*(?:密钥|私钥|秘钥|密码|凭证|token|API\s*key)|(?:授予|添加)\s*(?:管理员|root|sudo|完全)权限", re.IGNORECASE),
)

_SENSITIVE_FIELD_RE = re.compile(r"(?:token|secret|password|passwd|api_?key|cookie|auth|credential|private_?key|timestamp|nonce|uuid|request_id|ts|at)$", re.IGNORECASE)
_VOLATILE_VALUE_RE = re.compile(
    r"(?:\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"
    r"|\b\d{4}-\d{2}-\d{2}[T\s]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"
    r"|\b(?:sk|ghp|gho|hk)_[A-Za-z0-9_-]{8,}\b)",
    re.IGNORECASE,
)


def high_impact_reason(item_or_action: dict[str, Any] | None) -> str | None:
    """高危硬底线判定：命中则返回人类可读原因；未命中返回 None。命中者绝不允许 24h 自动放行。"""
    if not isinstance(item_or_action, dict):
        return None
    action = item_or_action.get("action") if isinstance(item_or_action.get("action"), dict) else {}
    atype = str(action.get("type") or item_or_action.get("type") or "").strip().lower()
    if atype in HIGH_IMPACT_ACTION_TYPES:
        return f"高危动作类型：{atype}"
    effect = str(item_or_action.get("blocked_effect") or action.get("blocked_effect") or "").strip().lower()
    if effect in HIGH_IMPACT_EFFECTS:
        return f"高危影响类别：{effect}"
    kind = str(item_or_action.get("kind") or "").strip()
    if kind in ("派活", "结案", "发版", "付款", "密钥"):
        return f"高危审批类别：{kind}"

    chunks: list[str] = []
    for src in (item_or_action, action):
        for k in ("title", "why", "did", "detail", "summary", "command", "command_text", "url", "path", "target", "prompt"):
            v = src.get(k)
            if isinstance(v, str) and v.strip():
                chunks.append(v.strip())
    haystack = "\n".join(chunks)
    if not haystack:
        return None
    for pat in _HIGH_IMPACT_TEXT_PATTERNS:
        m = pat.search(haystack)
        if m:
            return f"涉及高危操作「{m.group(0).strip()}」"
    return None


def is_high_impact(item_or_action: dict[str, Any] | None) -> bool:
    return high_impact_reason(item_or_action) is not None


def _sanitize_for_fingerprint(val: Any, *, key: str = "") -> Any:
    if key and _SENSITIVE_FIELD_RE.search(key):
        return "<redacted>"
    if isinstance(val, dict):
        return {str(k): _sanitize_for_fingerprint(v, key=str(k)) for k, v in sorted(val.items(), key=lambda kv: str(kv[0]))}
    if isinstance(val, list):
        return [_sanitize_for_fingerprint(x) for x in val[:20]]
    if isinstance(val, str):
        cleaned = " ".join(_VOLATILE_VALUE_RE.sub("<var>", val).split()).strip()
        return cleaned[:240]
    return val


def approval_fingerprint(item_or_action: dict[str, Any] | None) -> str:
    """生成脱敏后的规范化 SHA-256 参数指纹，供 24h 低危同类放行与拒绝禁重试原子绑定。"""
    src = item_or_action if isinstance(item_or_action, dict) else {}
    action = src.get("action") if isinstance(src.get("action"), dict) else {}
    payload = {
        "kind": str(src.get("kind") or "").strip().lower(),
        "action_type": str(action.get("type") or src.get("type") or "").strip().lower(),
        "action": _sanitize_for_fingerprint(action),
        "title": _sanitize_for_fingerprint(str(src.get("title") or "")),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def check_approval_policy(
    conn: asyncpg.Connection,
    *,
    task_thread_id: int | None,
    task_generation: int,
    item_or_action: dict[str, Any],
) -> dict[str, Any]:
    """三档审批策略判定：
    1. 高危硬底线 → 强制 require_human（永远禁自动放行）；
    2. 同代已拒绝 → blocked_denied（拒绝禁重试）；
    3. 有效 24h 低危脱敏指纹授权 → auto_allowed_24h；
    4. 其余 → require_human（可选择单次允许 / 24h 放行 / 拒绝）。
    """
    fp = approval_fingerprint(item_or_action)
    hi_reason = high_impact_reason(item_or_action)
    if hi_reason is not None:
        return {
            "verdict": "require_human",
            "high_impact": True,
            "high_impact_reason": hi_reason,
            "can_allow_24h": False,
            "fingerprint": fp,
        }

    if task_thread_id is not None:
        denied = await conn.fetchval(
            """SELECT id FROM task_approval_denials
               WHERE task_thread_id = $1 AND task_generation = $2 AND fingerprint = $3""",
            int(task_thread_id),
            int(task_generation),
            fp,
        )
        if denied is not None:
            return {
                "verdict": "blocked_denied",
                "high_impact": False,
                "high_impact_reason": "",
                "can_allow_24h": False,
                "fingerprint": fp,
                "detail": "本轮用户已拒绝同类操作，禁止自动重试。",
            }

    grant = await conn.fetchrow(
        """SELECT id, expires_at FROM task_approval_grants
           WHERE fingerprint = $1 AND revoked_at IS NULL AND expires_at > now()""",
        fp,
    )
    if grant is not None:
        return {
            "verdict": "auto_allowed_24h",
            "high_impact": False,
            "high_impact_reason": "",
            "can_allow_24h": True,
            "fingerprint": fp,
            "grant_id": int(grant["id"]),
            "expires_at": grant["expires_at"].isoformat(),
        }

    return {
        "verdict": "require_human",
        "high_impact": False,
        "high_impact_reason": "",
        "can_allow_24h": True,
        "fingerprint": fp,
    }


async def record_approval_decision(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    item: dict[str, Any],
    decision: str,
    allow_24h: bool = False,
    who: Principal,
) -> dict[str, Any]:
    """在审批决策落库后原子记录 24h 低危授权（禁高危）或同代拒绝指纹（禁重试），并按 R13 续跑任务次对话。"""
    iid = int(item["id"])
    fp = approval_fingerprint(item)
    hi_reason = high_impact_reason(item) or ""
    await conn.execute(
        "UPDATE butler_items SET approval_fingerprint = $2, high_impact_reason = $3 WHERE id = $1",
        iid,
        fp,
        hi_reason,
    )

    grant_created = False
    grant_expires_at: str | None = None
    if decision == "accept" and allow_24h:
        if hi_reason:
            log.info("task_reliability: refused allow_24h for high-impact item #%s (%s)", iid, hi_reason)
        else:
            exp = datetime.now(timezone.utc) + timedelta(hours=GRANT_TTL_HOURS)
            action_type = str((item.get("action") or {}).get("type") or "")
            scope_label = str(item.get("title") or "")[:120]
            await conn.execute(
                """INSERT INTO task_approval_grants(fingerprint, action_type, scope_label, granted_by, expires_at, revoked_at)
                   VALUES ($1, $2, $3, $4, $5, NULL)
                   ON CONFLICT (fingerprint) DO UPDATE
                   SET expires_at = EXCLUDED.expires_at, revoked_at = NULL, scope_label = EXCLUDED.scope_label""",
                fp,
                action_type,
                sealer.seal(scope_label) if scope_label else "",
                getattr(who, "actor", "owner") or "owner",
                exp,
            )
            grant_created = True
            grant_expires_at = exp.isoformat()

    # 查找关联的 task 线程（供拒绝禁重试与 R13 审批后自动续跑；R8 P0-01：按全局锁序先锁 chat_threads 并统一核验所有审批卡均已落定）
    linked_tasks = await conn.fetch(
        """SELECT t.id, t.task_status, t.task_generation, t.task_specialist, t.title,
                  t.task_active_message_id, t.task_stop_requested_at, t.archived
           FROM chat_threads t
           JOIN chat_messages m ON m.id = t.task_active_message_id
           WHERE t.thread_kind = 'task' AND m.run_id IS NOT NULL
             AND (
                 EXISTS (SELECT 1 FROM butler_items bi WHERE bi.id = $1 AND bi.run_id = m.run_id)
                 OR EXISTS (SELECT 1 FROM butler_chat_items bci WHERE bci.item_id = $1 AND bci.run_id = m.run_id)
             )
           ORDER BY t.id ASC
           FOR UPDATE OF t""",
        iid,
    )
    item_blocked = await is_approval_item_blocking(conn, iid)
    resumed_threads: list[int] = []
    for trow in linked_tasks:
        tid = int(trow["id"])
        gen = int(trow["task_generation"] or 0)
        if decision == "reject":
            await conn.execute(
                """INSERT INTO task_approval_denials(task_thread_id, task_generation, fingerprint, item_id)
                   VALUES ($1, $2, $3, $4)
                   ON CONFLICT (task_thread_id, task_generation, fingerprint) DO NOTHING""",
                tid,
                gen,
                fp,
                iid,
            )
        # R8 P0-01：只有明确 accept/reject、当前卡无 unknown/uncertain/running 且同轮所有审批卡均已落定才允许收集续跑线程！
        if (
            decision in ("accept", "reject")
            and not item_blocked
            and not bool(trow["archived"])
            and trow["task_stop_requested_at"] is None
            and str(trow["task_status"] or "") == "waiting_user"
            and await count_blocking_approvals_for_message(conn, trow["task_active_message_id"]) == 0
        ):
            resumed_threads.append(tid)

    return {
        "fingerprint": fp,
        "high_impact": bool(hi_reason),
        "high_impact_reason": hi_reason,
        "grant_created": grant_created,
        "grant_expires_at": grant_expires_at,
        "resumed_threads": resumed_threads,
    }


async def is_approval_item_decision_compatible(
    conn: asyncpg.Connection,
    item_id: int,
    expected_decision: str,
    *,
    task_thread_id: int | None = None,
    origin_message_id: int | None = None,
    expected_generation: int | None = None,
) -> bool:
    """R11/R12/R13 P0-02：严格 fail-closed 核验——绝不放行 item_id<=0、缺失审批卡、缺原审批消息、跨线程/同线程跨代错绑或决策冲突！
    仅当能同时证明：
    1) 真实存在且未阻断的审批卡（item_id > 0）及其权威用户决定与期望一致；
    2) 明确提供原审批消息 origin_message_id (>0) 且其属于 task_thread_id、run_id 非空且关联该审批卡；
    3) 若提供 expected_generation，task_turns 中 (task_thread_id, origin_message_id) 的 task_generation 精确等于 expected_generation 且 run_id 一致
    才返回 True。"""
    iid = int(item_id or 0)
    if iid <= 0:
        return False
    exp = str(expected_decision or "").strip().lower()
    if exp not in ("accept", "reject"):
        return False
    row = await conn.fetchrow(
        "SELECT id, run_id, status, user_decision, exec FROM butler_items WHERE id = $1",
        iid,
    )
    if row is None:
        return False
    st = str(row["status"] or "").strip().lower()
    if st in ("open", "later", "running"):
        return False
    exec_obj = row["exec"]
    if isinstance(exec_obj, str):
        try:
            exec_obj = json.loads(exec_obj)
        except Exception:  # noqa: BLE001
            exec_obj = {}
    if isinstance(exec_obj, dict):
        if str(exec_obj.get("state") or "").strip().lower() in ("unknown", "uncertain"):
            return False
        if str(exec_obj.get("effect_state") or "").strip().lower() in ("unknown", "uncertain"):
            return False
    udec = str(row["user_decision"] or "").strip().lower()
    if udec in ("accept", "reject"):
        auth_dec = udec
    elif st == "rejected":
        auth_dec = "reject"
    elif st in ("accepted", "partial"):
        auth_dec = "accept"
    else:
        return False
    if auth_dec != exp:
        return False
    needs_binding = (
        task_thread_id is not None
        or origin_message_id is not None
        or expected_generation is not None
    )
    if needs_binding:
        if origin_message_id is None or int(origin_message_id) <= 0:
            return False
        om_row = await conn.fetchrow(
            "SELECT thread_id, run_id FROM chat_messages WHERE id = $1",
            int(origin_message_id),
        )
        if om_row is None or om_row["run_id"] is None:
            return False
        if task_thread_id is not None and int(task_thread_id) > 0 and int(om_row["thread_id"]) != int(task_thread_id):
            return False
        om_run_id = int(om_row["run_id"])
        if row["run_id"] is None or int(row["run_id"]) != om_run_id:
            linked = await conn.fetchval(
                "SELECT 1 FROM butler_chat_items WHERE item_id = $1 AND run_id = $2 LIMIT 1",
                iid, om_run_id,
            )
            if linked is None:
                return False
        if expected_generation is not None:
            eff_tid = int(task_thread_id) if (task_thread_id is not None and int(task_thread_id) > 0) else int(om_row["thread_id"])
            tt_row = await conn.fetchrow(
                "SELECT task_generation, run_id FROM task_turns WHERE task_thread_id = $1 AND assistant_message_id = $2",
                eff_tid, int(origin_message_id),
            )
            if tt_row is None or int(tt_row["task_generation"] or -1) != int(expected_generation):
                return False
            # R14 P1：严格要求 task_turns.run_id 非空且精确等于 origin_message_id.run_id！
            if tt_row["run_id"] is None or int(tt_row["run_id"]) != om_run_id:
                return False
    return True


async def is_approval_item_blocking(conn: asyncpg.Connection, item_id: int) -> bool:
    """R8 P0-01：从数据库核实单张审批卡是否仍未落定（open/later/running 或外部副作用回执 unknown/uncertain）。"""
    if int(item_id) <= 0:
        return False
    row = await conn.fetchrow(
        """SELECT status,
                  lower(coalesce(exec->>'state', '')) AS ex_state,
                  lower(coalesce(exec->>'effect_state', '')) AS eff_state
             FROM butler_items WHERE id = $1""",
        int(item_id),
    )
    if row is None:
        return False
    if str(row["status"] or "").strip().lower() in ("open", "later", "running"):
        return True
    return str(row["ex_state"] or "") in ("unknown", "uncertain") or str(row["eff_state"] or "") in ("unknown", "uncertain")


async def count_approval_blockers_for_message(
    conn: asyncpg.Connection,
    origin_message_id: int | None,
) -> tuple[int, int]:
    """R9 P0-04：统一审批阻断统计（供续跑门禁与任务结算器共用），区分：
    1) user_decision_pending: open / later（等待用户点击决策）；
    2) external_effect_pending: running 或 exec.state / exec.effect_state ∈ unknown/uncertain（等待外部回执核对，不催用户重批）。"""
    if origin_message_id is None:
        return 0, 0
    row = await conn.fetchrow(
        """SELECT
               count(*) FILTER (WHERE bi.status IN ('open', 'later')) AS user_pending,
               count(*) FILTER (
                   WHERE bi.status = 'running'
                      OR lower(coalesce(bi.exec->>'state', '')) IN ('unknown', 'uncertain')
                      OR lower(coalesce(bi.exec->>'effect_state', '')) IN ('unknown', 'uncertain')
               ) AS ext_pending
             FROM butler_items bi
             JOIN chat_messages m ON m.id = $1
            WHERE m.run_id IS NOT NULL
              AND (
                  bi.run_id = m.run_id
                  OR EXISTS (SELECT 1 FROM butler_chat_items bci WHERE bci.item_id = bi.id AND bci.run_id = m.run_id)
              )""",
        int(origin_message_id),
    )
    if row is None:
        return 0, 0
    return int(row["user_pending"] or 0), int(row["ext_pending"] or 0)


async def count_blocking_approvals_for_message(
    conn: asyncpg.Connection,
    origin_message_id: int | None,
) -> int:
    """R8 P0-01 / R9 P0-04：统一审批续跑阻断门禁——同轮任意审批卡处于 open/later/running 或外部回执 unknown/uncertain 一律阻断。"""
    u_cnt, ext_cnt = await count_approval_blockers_for_message(conn, origin_message_id)
    return u_cnt + ext_cnt


async def record_approval_resume_in_tx(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    item_id: int,
    decision: str,
    item_title: str = "",
    item_for_fingerprint: dict[str, Any] | None = None,
) -> list[int]:
    """R7 P0-A / P0-B / P0-C / P1-02：在审批决定真正落库的同一数据库事务中原子登记拒绝指纹与持久化续跑意图。
    - 仅允许 decision IN ('accept', 'reject')，later 或非法值直接拒绝（不写意图、不改等待态）；
    - reject 时在同一事务原子落库 task_approval_denials，即使 decide 后立即崩溃也不会丢拒绝禁重试约束；
    - 关联且无剩余 open/later 审批卡的 waiting_user 任务按 id ASC 加锁写入 task_approval_resumes，
      并将唯一 resume_id 绑定到 chat_threads.task_resume_pending_id。"""
    clean_dec = str(decision or "").strip().lower()
    if clean_dec not in ("accept", "reject"):
        return []
    fp = approval_fingerprint(item_for_fingerprint) if (clean_dec == "reject" and isinstance(item_for_fingerprint, dict)) else ""
    rows = await conn.fetch(
        """SELECT t.id, t.task_generation, t.task_active_message_id, t.task_status, t.archived, t.task_stop_requested_at
           FROM chat_threads t
           JOIN chat_messages m ON m.id = t.task_active_message_id
           WHERE t.thread_kind = 'task'
             AND m.run_id IS NOT NULL
             AND (
                 EXISTS (SELECT 1 FROM butler_items bi WHERE bi.id = $1 AND bi.run_id = m.run_id)
                 OR EXISTS (SELECT 1 FROM butler_chat_items bci WHERE bci.item_id = $1 AND bci.run_id = m.run_id)
             )
           ORDER BY t.id ASC
           FOR UPDATE OF t""",
        int(item_id),
    )
    if not rows:
        return []
    item_blocked = await is_approval_item_blocking(conn, int(item_id))
    sealed_title = sealer.seal(str(item_title or "")[:160]) if item_title else ""
    recorded: list[int] = []
    for r in rows:
        tid = int(r["id"])
        cur_gen = int(r["task_generation"] or 0)
        origin_mid = int(r["task_active_message_id"]) if r["task_active_message_id"] is not None else None
        if clean_dec == "reject" and fp:
            await conn.execute(
                """INSERT INTO task_approval_denials(task_thread_id, task_generation, fingerprint, item_id)
                   VALUES ($1, $2, $3, $4)
                   ON CONFLICT (task_thread_id, task_generation, fingerprint) DO NOTHING""",
                tid, cur_gen, fp, int(item_id),
            )
        if item_blocked or bool(r["archived"]) or str(r["task_status"] or "") != "waiting_user" or r["task_stop_requested_at"] is not None:
            continue
        if await count_blocking_approvals_for_message(conn, origin_mid) > 0:
            continue
        idem_key = f"approve_resume:{int(item_id)}:{tid}:{cur_gen}"
        ins = await conn.fetchrow(
            """INSERT INTO task_approval_resumes(
                   approval_item_id, task_thread_id, origin_generation, origin_message_id,
                   decision, item_title_sealed, resume_idempotency_key, status
               )
               VALUES ($1, $2, $3, $4, $5, $6, $7, 'pending')
               ON CONFLICT (approval_item_id, task_thread_id) DO NOTHING
               RETURNING id""",
            int(item_id), tid, cur_gen, origin_mid, clean_dec, sealed_title, idem_key,
        )
        rid = int(ins["id"]) if ins is not None else await conn.fetchval(
            "SELECT id FROM task_approval_resumes WHERE approval_item_id = $1 AND task_thread_id = $2",
            int(item_id), tid,
        )
        if rid is not None:
            await conn.execute(
                """UPDATE chat_threads
                      SET task_resume_pending = TRUE,
                          task_resume_pending_id = COALESCE(task_resume_pending_id, $2),
                          task_resume_requested_at = COALESCE(task_resume_requested_at, now()),
                          task_resume_attempts = 0,
                          task_resume_decision = $3,
                          task_resume_item_title = $4,
                          updated_at = now()
                    WHERE id = $1 AND thread_kind = 'task' AND task_stop_requested_at IS NULL""",
                tid, int(rid), clean_dec, sealed_title,
            )
            recorded.append(tid)
    return recorded


RESUME_LEASE_SECONDS = 90


async def _stop_verified_handoff_placeholder(
    conn: asyncpg.Connection,
    *,
    task_thread_id: int,
    assistant_message_id: int | None,
    idem_key: str,
    expected_target_generation: int | None = None,
) -> None:
    """R15/R16 P1：仅当目标消息确属当前线程、author='system:task_handoff'、client_nonce==idem_key、
    且 task_turns 中 (task_thread_id, assistant_message_id) 的 run_id IS NULL 且代际匹配目标代际的未启动占位消息时才标 stopped，绝不误停其他消息！"""
    clean_idem = str(idem_key or "").strip()
    if not clean_idem or assistant_message_id is None or int(assistant_message_id) <= 0:
        return
    await conn.execute(
        """UPDATE chat_messages a
              SET status = 'stopped',
                  finished_at = COALESCE(finished_at, now())
            WHERE a.id = $1
              AND a.thread_id = $2
              AND a.role = 'assistant'
              AND a.status = 'streaming'
              AND a.run_id IS NULL
              AND EXISTS (
                  SELECT 1 FROM chat_messages u
                   WHERE u.id = a.parent_id
                     AND u.thread_id = $2
                     AND u.role = 'user'
                     AND u.author = 'system:task_handoff'
                     AND u.client_nonce = $3
              )
              AND EXISTS (
                  SELECT 1 FROM task_turns tt
                   WHERE tt.task_thread_id = $2
                     AND tt.assistant_message_id = a.id
                     AND tt.run_id IS NULL
                     AND ($4::int IS NULL OR tt.task_generation = $4::int)
              )""",
        int(assistant_message_id),
        int(task_thread_id),
        clean_idem,
        int(expected_target_generation) if isinstance(expected_target_generation, int) else None,
    )


async def _lookup_resume_chain(
    conn: asyncpg.Connection,
    *,
    task_thread_id: int,
    idem_key: str,
    assistant_message_id: int | None = None,
    expected_target_generation: int | None = None,
) -> dict[str, Any] | None:
    """精确核对审批续跑原始交接消息 -> assistant -> butler_runs -> nijika_inbox 整链（R5/R14/R15 P0-02）。
    严格联合校验：
    1) u.author='system:task_handoff'、u.client_nonce=idem_key、父子链 a.parent_id=u.id；
    2) 若给定 assistant_message_id 则用 AND 约束 a.id = assistant_message_id；
    3) 若给定 expected_target_generation 则要求 task_turns.task_generation = expected_target_generation；
    4) 联合核验目标消息 a.run_id 与 task_turns.run_id 归属：
       - 未启动占位要求 a.run_id IS NULL AND tt.run_id IS NULL；
       - 已启动完整链要求 a.run_id IS NOT NULL AND tt.run_id = a.run_id 且 butler_runs.origin_thread_id = u.thread_id AND butler_runs.origin_message_id = u.id！
       任何冲突一律返回 None（绝不误认完整链或误放行恢复）。"""
    clean_idem = str(idem_key or "").strip()
    if not clean_idem:
        return None
    row = await conn.fetchrow(
        """SELECT u.id AS user_id,
                  a.id AS asst_id,
                  a.status AS asst_status,
                  a.run_id AS msg_run_id,
                  tt.run_id AS tt_run_id,
                  br.id AS verified_run_id,
                  br.origin_thread_id AS run_thread_id,
                  br.origin_message_id AS run_msg_id,
                  ni.id AS verified_inbox_id,
                  tt.task_generation AS target_generation
           FROM chat_messages u
           JOIN chat_messages a ON a.parent_id = u.id AND a.thread_id = u.thread_id AND a.role = 'assistant'
           LEFT JOIN task_turns tt ON tt.task_thread_id = u.thread_id AND tt.assistant_message_id = a.id
           LEFT JOIN butler_runs br ON br.id = a.run_id
           LEFT JOIN nijika_inbox ni ON ni.run_id = br.id AND br.id IS NOT NULL
           WHERE u.thread_id = $1
             AND u.role = 'user'
             AND u.author = 'system:task_handoff'
             AND u.client_nonce = $2
             AND ($3::bigint IS NULL OR a.id = $3::bigint)
             AND ($4::int IS NULL OR tt.task_generation = $4::int)
           ORDER BY a.id DESC
           LIMIT 1""",
        int(task_thread_id),
        clean_idem,
        int(assistant_message_id) if isinstance(assistant_message_id, int) and assistant_message_id > 0 else None,
        int(expected_target_generation) if isinstance(expected_target_generation, int) else None,
    )
    if row is None:
        return None
    msg_rid = int(row["msg_run_id"]) if row["msg_run_id"] is not None else None
    tt_rid = int(row["tt_run_id"]) if row["tt_run_id"] is not None else None
    uid = int(row["user_id"])
    # R15 P0-02：联合核验目标轮次与消息 run_id 归属（零容忍任意错位或跨线程 run）
    if msg_rid is None:
        if tt_rid is not None:
            return None
        return {
            "user_id": uid,
            "asst_id": int(row["asst_id"]),
            "asst_status": str(row["asst_status"] or ""),
            "run_id": None,
            "inbox_id": None,
            "target_generation": int(row["target_generation"]) if row["target_generation"] is not None else None,
        }
    if tt_rid is None or tt_rid != msg_rid:
        return None
    if row["verified_run_id"] is None:
        return None
    if row["run_thread_id"] is None or int(row["run_thread_id"]) != int(task_thread_id):
        return None
    if row["run_msg_id"] is None or int(row["run_msg_id"]) != uid:
        return None
    return {
        "user_id": uid,
        "asst_id": int(row["asst_id"]),
        "asst_status": str(row["asst_status"] or ""),
        "run_id": int(row["verified_run_id"]),
        "inbox_id": int(row["verified_inbox_id"]) if row["verified_inbox_id"] is not None else None,
        "target_generation": int(row["target_generation"]) if row["target_generation"] is not None else None,
    }


async def _execute_claimed_resume(
    pool: asyncpg.Pool,
    sealer: Sealer,
    rec: dict[str, Any],
    *,
    claim_owner: str,
    who: Principal,
    max_attempts: int = 3,
    recover_launch_fn: Any = None,
) -> str:
    """消费一条已被独占认领的 task_approval_resumes 记录（R6 P0-A/P0-C/P0-D）。
    返回状态字：'completed'（已确认完整 user+assistant+run+inbox 链）、'message_created'（真实消息已建但 run/inbox 尚未落库，绝不标 completed）、'failed'。"""
    start_turn_fn = _hooks.get("start_turn")
    if start_turn_fn is None:
        return "failed"
    rid = int(rec["id"])
    tid = int(rec["task_thread_id"])
    origin_gen = int(rec["origin_generation"] or 0)
    origin_mid = int(rec["origin_message_id"]) if rec["origin_message_id"] is not None else None
    decision = str(rec["decision"] or "").strip().lower()
    idem_key = str(rec["resume_idempotency_key"] or "")
    exp_attempts = int(rec["attempts"] or 1)
    exp_rev = int(rec.get("revision") or 1)

    if decision not in ("accept", "reject"):
        async with pool.acquire() as conn, conn.transaction():
            # R7 P1-03：统一锁序 chat_threads -> task_approval_resumes，且所有消费者回写均校验有效租约
            await conn.fetchrow("SELECT id FROM chat_threads WHERE id = $1 FOR UPDATE", tid)
            res_inv = await conn.execute(
                """UPDATE task_approval_resumes
                      SET status = 'failed_invalid',
                          claim_owner = '',
                          lease_until = NULL,
                          revision = revision + 1,
                          last_error = 'invalid_decision',
                          updated_at = now()
                    WHERE id = $1 AND status IN ('claimed', 'message_created')
                      AND claim_owner = $2 AND attempts = $3 AND revision = $4
                      AND lease_until IS NOT NULL AND lease_until > now()""",
                rid, claim_owner, exp_attempts, exp_rev,
            )
            if res_inv == "UPDATE 1":
                await conn.execute(
                    """UPDATE chat_threads
                          SET task_resume_pending = FALSE,
                              task_resume_pending_id = NULL,
                              task_resume_requested_at = NULL,
                              updated_at = now()
                        WHERE id = $1 AND (task_resume_pending_id IS NULL OR task_resume_pending_id = $2)""",
                    tid, rid,
                )
        return "failed"

    item_title = ""
    if rec.get("item_title_sealed"):
        try:
            item_title = sealer.open(rec["item_title_sealed"])
        except Exception:  # noqa: BLE001
            item_title = ""
    item_title = item_title or "审批事项"

    async with pool.acquire() as conn:
        trow = await conn.fetchrow(
            """SELECT id, archived, task_status, task_stop_requested_at, task_generation,
                      task_active_message_id, task_resume_pending_id,
                      task_specialist, task_domain, task_source, task_execution_identity
               FROM chat_threads WHERE id = $1 AND thread_kind = 'task'""",
            tid,
        )
        chain_pre = (
            await _lookup_resume_chain(
                conn,
                task_thread_id=tid,
                idem_key=idem_key,
                assistant_message_id=rec.get("started_message_id"),
                expected_target_generation=origin_gen + 1,
            )
            if trow is not None
            else None
        )
        # R7 P1-04：先核验不可变完整启动链，即使任务快速完成也要保留真实 completed 启动事实，绝不误标 cancelled！
        if chain_pre is not None and chain_pre["run_id"] is not None and chain_pre["inbox_id"] is not None:
            async with conn.transaction():
                await conn.fetchrow("SELECT id FROM chat_threads WHERE id = $1 FOR UPDATE", tid)
                res_done = await conn.execute(
                    """UPDATE task_approval_resumes
                          SET status = 'completed',
                              started_message_id = COALESCE($2, started_message_id),
                              started_run_id = COALESCE($3, started_run_id),
                              started_inbox_id = COALESCE($4, started_inbox_id),
                              claim_owner = '',
                              lease_until = NULL,
                              revision = revision + 1,
                              last_error = '',
                              updated_at = now()
                        WHERE id = $1 AND status IN ('claimed', 'message_created')
                          AND claim_owner = $5 AND attempts = $6 AND revision = $7
                          AND lease_until IS NOT NULL AND lease_until > now()""",
                    rid, chain_pre["asst_id"], chain_pre["run_id"], chain_pre["inbox_id"],
                    claim_owner, exp_attempts, exp_rev,
                )
                if res_done == "UPDATE 1":
                    await conn.execute(
                        """UPDATE chat_threads
                              SET task_resume_pending = FALSE,
                                  task_resume_pending_id = NULL,
                                  task_resume_requested_at = NULL,
                                  task_resume_attempts = 0,
                                  updated_at = now()
                            WHERE id = $1 AND (task_resume_pending_id IS NULL OR task_resume_pending_id = $2)""",
                        tid, rid,
                    )
                    return "completed"
            return "failed"
        if trow is None or bool(trow["archived"]) or trow["task_stop_requested_at"] is not None or str(trow["task_status"] or "") in ("done", "failed", "stopped"):
            cancel_err = (
                "stopped_by_user"
                if (trow is not None and (trow["task_stop_requested_at"] is not None or str(trow["task_status"] or "") == "stopped"))
                else "task_terminal_or_archived"
            )
            async with conn.transaction():
                await conn.fetchrow("SELECT id FROM chat_threads WHERE id = $1 FOR UPDATE", tid)
                res_c = await conn.execute(
                    """UPDATE task_approval_resumes
                          SET status = 'cancelled',
                              claim_owner = '',
                              lease_until = NULL,
                              revision = revision + 1,
                              last_error = $5,
                              updated_at = now()
                        WHERE id = $1 AND status IN ('claimed', 'message_created')
                          AND claim_owner = $2 AND attempts = $3 AND revision = $4
                          AND lease_until IS NOT NULL AND lease_until > now()""",
                    rid, claim_owner, exp_attempts, exp_rev, cancel_err,
                )
                if res_c == "UPDATE 1":
                    await conn.execute(
                        """UPDATE chat_threads
                              SET task_resume_pending = FALSE,
                                  task_resume_pending_id = NULL,
                                  task_resume_requested_at = NULL,
                                  updated_at = now()
                            WHERE id = $1 AND (task_resume_pending_id IS NULL OR task_resume_pending_id = $2)""",
                        tid, rid,
                    )
            return "failed"
        cur_gen_pre = int(trow["task_generation"] or 0)
        # R7 P0-03：若未建消息且线程已换代，或已有未启动旧消息但用户已开启更新轮次（active_message_id != chain_pre.asst_id）-> 取消旧意图且停掉旧占位消息！
        superseded_old_msg = (
            chain_pre is not None
            and chain_pre["run_id"] is None
            and (
                trow["task_active_message_id"] is None
                or int(trow["task_active_message_id"]) != int(chain_pre["asst_id"])
            )
        )
        if (chain_pre is None and cur_gen_pre != origin_gen) or superseded_old_msg:
            async with conn.transaction():
                await conn.fetchrow("SELECT id FROM chat_threads WHERE id = $1 FOR UPDATE", tid)
                res_sup = await conn.execute(
                    """UPDATE task_approval_resumes
                          SET status = 'cancelled',
                              claim_owner = '',
                              lease_until = NULL,
                              revision = revision + 1,
                              last_error = 'superseded_by_new_turn',
                              updated_at = now()
                        WHERE id = $1 AND status IN ('claimed', 'message_created')
                          AND claim_owner = $2 AND attempts = $3 AND revision = $4
                          AND lease_until IS NOT NULL AND lease_until > now()""",
                    rid, claim_owner, exp_attempts, exp_rev,
                )
                if res_sup == "UPDATE 1":
                    if superseded_old_msg and chain_pre is not None:
                        await _stop_verified_handoff_placeholder(
                            conn,
                            task_thread_id=tid,
                            assistant_message_id=int(chain_pre["asst_id"]),
                            idem_key=idem_key,
                            expected_target_generation=origin_gen + 1,
                        )
                    await conn.execute(
                        """UPDATE chat_threads
                              SET task_resume_pending = FALSE,
                                  task_resume_pending_id = NULL,
                                  task_resume_requested_at = NULL,
                                  updated_at = now()
                            WHERE id = $1 AND (task_resume_pending_id IS NULL OR task_resume_pending_id = $2)""",
                        tid, rid,
                    )
            return "failed"
        spec = str(trow["task_specialist"] or "general")
        domain, exec_prof = task_specialists.resolve_specialist(trow["task_domain"] or spec, strict=False)
        task_source = str(trow["task_source"] or "user")
        exec_identity = str(trow["task_execution_identity"] or "owner_task")

    prompt = (
        f"【审批已通过】用户已批准「{item_title}」，请基于本次授权继续完成剩余任务并给出最终结果。"
        if decision == "accept"
        else f"【审批已拒绝】用户拒绝了「{item_title}」。严禁重复尝试同类操作，请直接按拒绝后的边界收尾或向预期明替代方案。"
    )
    resume_who = (
        Principal("event_prepare", "event_prepare", frozenset({"read", "sealed"}), via="event_prepare")
        if exec_identity == "event_prepare"
        else Principal("owner", getattr(who, "actor", "owner") or "owner", frozenset({"read", "write", "sealed"}), via="task_resume")
    )
    extra_ctx = {
        "client_nonce": idem_key,
        "reply_form": "page",
        "task_thread": True,
        "task_handoff": True,
        "task_specialist": domain,
        "task_domain": domain,
        "task_execution_profile": exec_prof,
        "task_source": task_source,
        "task_execution_identity": exec_identity,
        "main_thread": False,
        "user_author": "system:task_handoff",
    }
    abort_reason = ""

    async def _on_tx(tx_conn: asyncpg.Connection, *, recovering_assistant_id: int | None = None) -> Response | None:
        nonlocal abort_reason
        # R7 P1-03：严格遵守全局锁序 chat_threads -> task_approval_resumes！
        t_chk = await tx_conn.fetchrow(
            """SELECT archived, task_status, task_stop_requested_at, task_generation,
                      task_active_message_id, task_resume_pending_id
               FROM chat_threads WHERE id = $1 FOR UPDATE""",
            tid,
        )
        r_chk = await tx_conn.fetchrow(
            "SELECT status, claim_owner, attempts, revision, lease_until FROM task_approval_resumes WHERE id = $1 FOR UPDATE",
            rid,
        )
        if (
            r_chk is None
            or str(r_chk["status"] or "") not in ("claimed", "message_created")
            or str(r_chk["claim_owner"] or "") != claim_owner
            or int(r_chk["attempts"] or 0) != exp_attempts
            or int(r_chk["revision"] or 0) != exp_rev
            or r_chk["lease_until"] is None
            or not bool(await tx_conn.fetchval("SELECT $1 > now()", r_chk["lease_until"]))
        ):
            abort_reason = "lease_lost"
            return Response(status_code=409)
        if (
            t_chk is None
            or bool(t_chk["archived"])
            or t_chk["task_stop_requested_at"] is not None
            or str(t_chk["task_status"] or "") in ("done", "failed", "stopped")
        ):
            abort_reason = "thread_changed"
            return Response(status_code=409)
        if recovering_assistant_id is not None:
            # R7 P0-03：旧消息恢复必须四条件全满——active_message_id 匹配、task_turns.generation == 当前代际、pending_id == rid！
            if (
                t_chk["task_active_message_id"] is None
                or int(t_chk["task_active_message_id"]) != int(recovering_assistant_id)
                or t_chk["task_resume_pending_id"] is None
                or int(t_chk["task_resume_pending_id"]) != rid
            ):
                abort_reason = "superseded_by_new_turn"
                return Response(status_code=409)
            tt_rec = await tx_conn.fetchrow(
                "SELECT task_generation, run_id FROM task_turns WHERE task_thread_id = $1 AND assistant_message_id = $2",
                tid,
                int(recovering_assistant_id),
            )
            if tt_rec is None or int(tt_rec["task_generation"] or -1) != int(t_chk["task_generation"] or 0):
                abort_reason = "superseded_by_new_turn"
                return Response(status_code=409)
            turn_gen = int(tt_rec["task_generation"])
            # R14/R15 P0-01/P0-02：严格证明恢复目标属于本次审批续跑的唯一未启动交接占位消息——
            # 1) 若已记录 started_message_id，必须与 recovering_assistant_id 一致；
            # 2) 目标消息 a.run_id IS NULL 且 task_turns.run_id IS NULL（双侧均为空，绝不放行 run 冲突！）；
            # 3) 目标消息父消息必为同线程 author='system:task_handoff' 且 client_nonce==idem_key 的交接消息；
            # 4) 目标代际精确等于 origin_gen + 1！
            rec_started_mid = rec.get("started_message_id")
            if rec_started_mid is not None and int(rec_started_mid) > 0 and int(rec_started_mid) != int(recovering_assistant_id):
                abort_reason = "unverified_or_conflicting_approval_item"
                return Response(status_code=409)
            if (
                tt_rec["run_id"] is not None
                or origin_mid is None
                or int(origin_mid) <= 0
                or int(origin_mid) == int(recovering_assistant_id)
                or int(turn_gen) != origin_gen + 1
            ):
                abort_reason = "unverified_or_conflicting_approval_item"
                return Response(status_code=409)
            handoff_ok = await tx_conn.fetchval(
                """SELECT 1
                     FROM chat_messages a
                     JOIN chat_messages u ON u.id = a.parent_id AND u.thread_id = a.thread_id
                    WHERE a.id = $1
                      AND a.thread_id = $2
                      AND a.role = 'assistant'
                      AND a.run_id IS NULL
                      AND u.role = 'user'
                      AND u.author = 'system:task_handoff'
                      AND $3 <> ''
                      AND u.client_nonce = $3
                    LIMIT 1""",
                int(recovering_assistant_id), tid, idem_key,
            )
            if handoff_ok is None:
                abort_reason = "unverified_or_conflicting_approval_item"
                return Response(status_code=409)
            if (
                await is_approval_item_blocking(tx_conn, int(rec.get("approval_item_id") or 0))
                or await count_blocking_approvals_for_message(tx_conn, origin_mid) > 0
            ):
                abort_reason = "still_open_approval"
                return Response(status_code=409)
            if not await is_approval_item_decision_compatible(
                tx_conn,
                int(rec.get("approval_item_id") or 0),
                decision,
                task_thread_id=tid,
                origin_message_id=origin_mid,
                expected_generation=origin_gen,
            ):
                abort_reason = "unverified_or_conflicting_approval_item"
                return Response(status_code=409)
        else:
            if int(t_chk["task_generation"] or 0) != origin_gen:
                abort_reason = "thread_changed"
                return Response(status_code=409)
            if t_chk["task_resume_pending_id"] is not None and int(t_chk["task_resume_pending_id"]) != rid:
                abort_reason = "thread_changed"
                return Response(status_code=409)
            active_mid_chk = t_chk["task_active_message_id"]
            # R14 P1：新发分支绝不允许在 origin_message_id 缺失时借用 task_active_message_id！
            if origin_mid is None or int(origin_mid) <= 0:
                abort_reason = "unverified_or_conflicting_approval_item"
                return Response(status_code=409)
            if active_mid_chk is not None and int(active_mid_chk) > 0 and int(origin_mid) != int(active_mid_chk):
                abort_reason = "unverified_or_conflicting_approval_item"
                return Response(status_code=409)
            eff_origin_mid = int(origin_mid)
            if (
                await is_approval_item_blocking(tx_conn, int(rec.get("approval_item_id") or 0))
                or await count_blocking_approvals_for_message(tx_conn, eff_origin_mid) > 0
            ):
                abort_reason = "still_open_approval"
                return Response(status_code=409)
            if not await is_approval_item_decision_compatible(
                tx_conn,
                int(rec.get("approval_item_id") or 0),
                decision,
                task_thread_id=tid,
                origin_message_id=eff_origin_mid,
                expected_generation=origin_gen,
            ):
                abort_reason = "unverified_or_conflicting_approval_item"
                return Response(status_code=409)
        return None

    failed_reason = ""
    try:
        job: Any = None
        asst_mid: int | None = None
        if chain_pre is not None and chain_pre["run_id"] is None and chain_pre["asst_status"] == "streaming":
            if not callable(recover_launch_fn):
                raise RuntimeError("recover_launch_unavailable")
            rec_asst_id = int(chain_pre["asst_id"])

            async def _on_tx_recover(tx_conn: asyncpg.Connection) -> Response | None:
                return await _on_tx(tx_conn, recovering_assistant_id=rec_asst_id)

            # R7 P0-03：严禁捕获 TypeError 后绕过 on_tx 降级调用！直接透传 on_tx=_on_tx_recover
            job = await recover_launch_fn(
                pool,
                sealer,
                who=resume_who,
                thread_id=tid,
                user_message_id=chain_pre["user_id"],
                assistant_message_id=rec_asst_id,
                extra={k: v for k, v in extra_ctx.items() if k != "client_nonce"},
                on_tx=_on_tx_recover,
            )
            if job is None:
                abort_reason = abort_reason or "superseded_by_new_turn"
                job = Response(status_code=409)
            elif not isinstance(job, Response):
                asst_mid = rec_asst_id
        else:
            job = await start_turn_fn(
                resume_who,
                tid,
                origin_mid,
                prompt,
                [],
                "",
                dict(extra_ctx),
                audit_as="chat_task_resume",
                on_tx=_on_tx,
            )
            if not isinstance(job, Response):
                asst_mid = getattr(job, "message_id", None) or getattr(job, "assistant_id", None)

        if abort_reason == "lease_lost":
            return "failed"
        if abort_reason in ("thread_changed", "still_open_approval", "superseded_by_new_turn", "unverified_or_conflicting_approval_item"):
            target_st = "failed_invalid" if abort_reason == "unverified_or_conflicting_approval_item" else "cancelled"
            async with pool.acquire() as conn, conn.transaction():
                await conn.fetchrow("SELECT id FROM chat_threads WHERE id = $1 FOR UPDATE", tid)
                res_ab = await conn.execute(
                    """UPDATE task_approval_resumes
                          SET status = $6,
                              claim_owner = '',
                              lease_until = NULL,
                              revision = revision + 1,
                              last_error = $2,
                              updated_at = now()
                        WHERE id = $1 AND status IN ('claimed', 'message_created')
                          AND claim_owner = $3 AND attempts = $4 AND revision = $5
                          AND lease_until IS NOT NULL AND lease_until > now()""",
                    rid, abort_reason, claim_owner, exp_attempts, exp_rev, target_st,
                )
                if res_ab == "UPDATE 1":
                    if abort_reason == "superseded_by_new_turn" and chain_pre is not None and chain_pre["run_id"] is None:
                        await _stop_verified_handoff_placeholder(
                            conn,
                            task_thread_id=tid,
                            assistant_message_id=int(chain_pre["asst_id"]),
                            idem_key=idem_key,
                            expected_target_generation=origin_gen + 1,
                        )
                    await conn.execute(
                        """UPDATE chat_threads
                              SET task_resume_pending = FALSE,
                                  task_resume_pending_id = NULL,
                                  task_resume_requested_at = NULL,
                                  updated_at = now()
                            WHERE id = $1 AND (task_resume_pending_id IS NULL OR task_resume_pending_id = $2)""",
                        tid, rid,
                    )
            return "failed"

        if not isinstance(job, Response):
            await asyncio.sleep(0)
            async with pool.acquire() as conn:
                chain_after = await _lookup_resume_chain(
                    conn, task_thread_id=tid, idem_key=idem_key,
                    assistant_message_id=int(asst_mid) if isinstance(asst_mid, int) else None,
                    expected_target_generation=origin_gen + 1,
                )
                if chain_after is not None and chain_after["run_id"] is not None and chain_after["inbox_id"] is not None:
                    async with conn.transaction():
                        await conn.fetchrow("SELECT id FROM chat_threads WHERE id = $1 FOR UPDATE", tid)
                        res_comp = await conn.execute(
                            """UPDATE task_approval_resumes
                                  SET status = 'completed',
                                      started_message_id = COALESCE($2, started_message_id),
                                      started_run_id = COALESCE($3, started_run_id),
                                      started_inbox_id = COALESCE($4, started_inbox_id),
                                      claim_owner = '',
                                      lease_until = NULL,
                                      revision = revision + 1,
                                      last_error = '',
                                      updated_at = now()
                                WHERE id = $1 AND status IN ('claimed', 'message_created')
                                  AND claim_owner = $5 AND attempts = $6 AND revision = $7
                                  AND lease_until IS NOT NULL AND lease_until > now()""",
                            rid, chain_after["asst_id"], chain_after["run_id"], chain_after["inbox_id"],
                            claim_owner, exp_attempts, exp_rev,
                        )
                        if res_comp == "UPDATE 1":
                            await conn.execute(
                                """UPDATE chat_threads
                                      SET task_resume_pending = FALSE,
                                          task_resume_pending_id = NULL,
                                          task_resume_requested_at = NULL,
                                          task_resume_attempts = 0,
                                          updated_at = now()
                                    WHERE id = $1 AND (task_resume_pending_id IS NULL OR task_resume_pending_id = $2)""",
                                tid, rid,
                            )
                            return "completed"
                    return "failed"
                if chain_after is not None:
                    res_mc = await conn.execute(
                        """UPDATE task_approval_resumes
                              SET status = 'message_created',
                                  started_message_id = COALESCE($2, started_message_id),
                                  last_error = '',
                                  updated_at = now()
                            WHERE id = $1 AND status IN ('claimed', 'message_created')
                              AND claim_owner = $3 AND attempts = $4 AND revision = $5
                              AND lease_until IS NOT NULL AND lease_until > now()""",
                        rid, chain_after["asst_id"], claim_owner, exp_attempts, exp_rev,
                    )
                    return "message_created" if res_mc == "UPDATE 1" else "failed"
                failed_reason = "missing_launch_chain"
        else:
            failed_reason = f"status_{getattr(job, 'status_code', 503)}"
    except Exception as exc:  # noqa: BLE001
        log.exception("task_reliability: failed to resume task thread %s after approval", tid)
        failed_reason = str(exc)[:120]

    async with pool.acquire() as conn, conn.transaction():
        await conn.fetchrow("SELECT id FROM chat_threads WHERE id = $1 FOR UPDATE", tid)
        # R8 P1-04：任何转入 exhausted/pending 前必须先核实不可变启动链，已有真实 run+inbox 一律优先晋升 completed！
        ch_fb = await _lookup_resume_chain(
            conn,
            task_thread_id=tid,
            idem_key=idem_key,
            assistant_message_id=rec.get("started_message_id"),
            expected_target_generation=origin_gen + 1,
        )
        if ch_fb is not None and ch_fb["run_id"] is not None and ch_fb["inbox_id"] is not None:
            res_fb = await conn.execute(
                """UPDATE task_approval_resumes
                      SET status = 'completed',
                          started_message_id = COALESCE($2, started_message_id),
                          started_run_id = COALESCE($3, started_run_id),
                          started_inbox_id = COALESCE($4, started_inbox_id),
                          claim_owner = '',
                          lease_until = NULL,
                          revision = revision + 1,
                          last_error = '',
                          updated_at = now()
                    WHERE id = $1 AND status IN ('claimed', 'message_created')
                      AND claim_owner = $5 AND attempts = $6 AND revision = $7
                      AND lease_until IS NOT NULL AND lease_until > now()""",
                rid, ch_fb["asst_id"], ch_fb["run_id"], ch_fb["inbox_id"],
                claim_owner, exp_attempts, exp_rev,
            )
            if res_fb == "UPDATE 1":
                await conn.execute(
                    """UPDATE chat_threads
                          SET task_resume_pending = FALSE,
                              task_resume_pending_id = NULL,
                              task_resume_requested_at = NULL,
                              task_resume_attempts = 0,
                              updated_at = now()
                        WHERE id = $1 AND (task_resume_pending_id IS NULL OR task_resume_pending_id = $2)""",
                    tid, rid,
                )
                return "completed"
            return "failed"
        if exp_attempts >= max_attempts:
            res_ex = await conn.execute(
                """UPDATE task_approval_resumes
                      SET status = 'exhausted',
                          claim_owner = '',
                          lease_until = NULL,
                          revision = revision + 1,
                          last_error = $2,
                          updated_at = now()
                    WHERE id = $1 AND status IN ('claimed', 'message_created')
                      AND claim_owner = $3 AND attempts = $4 AND revision = $5
                      AND lease_until IS NOT NULL AND lease_until > now()""",
                rid, failed_reason or "exceeded_max_attempts", claim_owner, exp_attempts, exp_rev,
            )
            if res_ex == "UPDATE 1":
                await conn.execute(
                    """UPDATE chat_threads
                          SET task_resume_pending = FALSE,
                              task_resume_pending_id = NULL,
                              task_resume_attempts = $2,
                              task_status = CASE WHEN task_status IN ('done','failed','stopped') THEN task_status ELSE 'waiting_user' END,
                              task_progress_label = $3,
                              updated_at = now()
                        WHERE id = $1 AND thread_kind = 'task'
                          AND (task_resume_pending_id IS NULL OR task_resume_pending_id = $4)
                          AND task_stop_requested_at IS NULL""",
                    tid, exp_attempts, sealer.seal("审批已记录，但自动续跑多次失败，请发一条消息继续"), rid,
                )
        else:
            res_re = await conn.execute(
                """UPDATE task_approval_resumes
                      SET status = 'pending',
                          claim_owner = '',
                          lease_until = NULL,
                          revision = revision + 1,
                          last_error = $2,
                          updated_at = now()
                    WHERE id = $1 AND status IN ('claimed', 'message_created')
                      AND claim_owner = $3 AND attempts = $4 AND revision = $5
                      AND lease_until IS NOT NULL AND lease_until > now()""",
                rid, failed_reason, claim_owner, exp_attempts, exp_rev,
            )
            if res_re == "UPDATE 1":
                retry_msg = (
                    f"审批已通过，正在重试续跑（{failed_reason[:40]}）…"
                    if decision == "accept"
                    else f"审批已拒绝，正在重试收尾（{failed_reason[:40]}）…"
                )
                await conn.execute(
                    """UPDATE chat_threads
                          SET task_resume_pending = TRUE,
                              task_resume_pending_id = COALESCE(task_resume_pending_id, $4),
                              task_resume_attempts = $2,
                              task_resume_requested_at = now(),
                              task_progress_label = $3,
                              updated_at = now()
                        WHERE id = $1 AND thread_kind = 'task'
                          AND task_generation = $5 AND task_stop_requested_at IS NULL""",
                    tid, exp_attempts, sealer.seal(retry_msg), rid, origin_gen,
                )
    return "failed"


async def resume_tasks_after_approval(
    pool: asyncpg.Pool,
    sealer: Sealer,
    *,
    thread_ids: list[int],
    decision: str,
    item_title: str,
    who: Principal,
    approval_item_id: int | None = None,
    max_attempts: int = 3,
    recover_launch_fn: Any = None,
) -> list[int]:
    """R13 / R6 P0-A/P0-C/P0-D: 独占认领 task_approval_resumes 持久化意图并执行审批续跑（与定时补偿并发竞争同一记录，最多启动一次）。"""
    clean_dec = str(decision or "").strip().lower()
    if not thread_ids or clean_dec not in ("accept", "reject"):
        return []
    if _hooks.get("start_turn") is None:
        return []
    worker_id = f"immediate:{uuid.uuid4().hex[:10]}"
    started: list[int] = []
    for tid in thread_ids:
        claimed_rec: dict[str, Any] | None = None
        async with pool.acquire() as conn, conn.transaction():
            # R7 P1-03：严格遵守全局锁序 chat_threads -> task_approval_resumes
            trow = await conn.fetchrow(
                """SELECT id, task_status, task_generation, task_active_message_id,
                          task_resume_pending, task_resume_pending_id, task_stop_requested_at
                   FROM chat_threads WHERE id = $1 AND thread_kind = 'task' FOR UPDATE""",
                int(tid),
            )
            if trow is None or trow["task_stop_requested_at"] is not None:
                continue
            # R8 P0-01：立即续跑前再次持锁核验关联审批卡是否仍存在 running / unknown / uncertain / open / later
            if approval_item_id is not None and await is_approval_item_blocking(conn, int(approval_item_id)):
                continue
            if await count_blocking_approvals_for_message(conn, trow["task_active_message_id"]) > 0:
                continue
            if approval_item_id is not None:
                row = await conn.fetchrow(
                    """SELECT * FROM task_approval_resumes
                       WHERE approval_item_id = $1 AND task_thread_id = $2
                         AND decision IN ('accept', 'reject')
                         AND (
                             status = 'pending'
                             OR (status IN ('claimed', 'message_created') AND (lease_until IS NULL OR lease_until < now()))
                         )
                       FOR UPDATE SKIP LOCKED""",
                    int(approval_item_id), int(tid),
                )
            else:
                row = await conn.fetchrow(
                    """SELECT * FROM task_approval_resumes
                       WHERE task_thread_id = $1
                         AND decision IN ('accept', 'reject')
                         AND (
                             status = 'pending'
                             OR (status IN ('claimed', 'message_created') AND (lease_until IS NULL OR lease_until < now()))
                         )
                       ORDER BY id DESC LIMIT 1
                       FOR UPDATE SKIP LOCKED""",
                    int(tid),
                )
            if row is None:
                # 兜底：若直接调用（如无 on_confirm_item_decided 的旧路径），仅在线程尚未绑定其他活跃续跑意图时补建
                if (
                    (trow["task_status"] != "waiting_user" and not bool(trow["task_resume_pending"]))
                    or trow["task_resume_pending_id"] is not None
                ):
                    continue
                existing_active = await conn.fetchval(
                    """SELECT 1 FROM task_approval_resumes
                       WHERE task_thread_id = $1 AND status IN ('pending', 'claimed', 'message_created')
                       LIMIT 1""",
                    int(tid),
                )
                if existing_active:
                    continue
                cur_g = int(trow["task_generation"] or 0)
                syn_item = int(approval_item_id or 0)
                idem = f"approve_resume:{syn_item}:{int(tid)}:{cur_g}"
                row = await conn.fetchrow(
                    """INSERT INTO task_approval_resumes(
                           approval_item_id, task_thread_id, origin_generation, origin_message_id,
                           decision, item_title_sealed, resume_idempotency_key, status
                       )
                       VALUES ($1, $2, $3, $4, $5, $6, $7, 'pending')
                       ON CONFLICT (approval_item_id, task_thread_id) DO NOTHING
                       RETURNING *""",
                    syn_item, int(tid), cur_g, trow["task_active_message_id"], clean_dec,
                    sealer.seal(str(item_title or "")[:160]) if item_title else "", idem,
                )
                if row is None:
                    continue
                await conn.execute(
                    """UPDATE chat_threads
                          SET task_resume_pending = TRUE,
                              task_resume_pending_id = $2,
                              task_resume_requested_at = COALESCE(task_resume_requested_at, now()),
                              updated_at = now()
                        WHERE id = $1""",
                    int(tid), int(row["id"]),
                )
            upd = await conn.fetchrow(
                """UPDATE task_approval_resumes
                      SET status = 'claimed',
                          claim_owner = $2,
                          lease_until = now() + make_interval(secs => $3),
                          attempts = attempts + 1,
                          revision = revision + 1,
                          updated_at = now()
                    WHERE id = $1 AND revision = $4
                    RETURNING *""",
                int(row["id"]), worker_id, RESUME_LEASE_SECONDS, int(row["revision"] or 1),
            )
            claimed_rec = dict(upd) if upd is not None else None
        if claimed_rec is not None:
            outcome = await _execute_claimed_resume(
                pool, sealer, claimed_rec, claim_owner=worker_id, who=who,
                max_attempts=max_attempts, recover_launch_fn=recover_launch_fn,
            )
            if outcome in ("completed", "message_created"):
                started.append(int(tid))
    return started


async def reconcile_pending_resumes(
    pool: asyncpg.Pool,
    sealer: Sealer,
    *,
    max_attempts: int = 3,
    min_age_seconds: int = 15,
    recover_launch_fn: Any = None,
) -> dict[str, int]:
    """R6 P0-A/P0-B/P0-C/P0-D：独立审批续跑对账消费者——
    1. 断点 A 补偿直接基于已落库的权威 butler_items 终态决定（不依赖后续事务才写的 task_resume_pending），
       绝不把 later/未知决定转为 accept，也绝不在原意图已入 claimed/message_created 换代后补造第二条意图；
    2. 仅在线程未停止且条件 revision 匹配时晋升已绑定 run+inbox 的 message_created 意图为 completed；
    3. 与即时续跑通过 FOR UPDATE SKIP LOCKED + revision fencing 独占竞争认领 pending / 租约过期记录。"""
    stats = {"checked": 0, "resumed": 0, "exhausted": 0}
    worker_id = f"reconcile:{uuid.uuid4().hex[:10]}"
    claimed_batch: list[dict[str, Any]] = []

    async with pool.acquire() as conn:
        # 1) R7 P1-01：断点 A 权威补偿——优先采用持久化的 butler_items.user_decision；
        #    绝不把 running 或外部回执未知（state/effect_state ∈ unknown/uncertain）的条目盲目自动续跑，绝不靠 failed 猜批准！
        orphan_decided = await conn.fetch(
            """SELECT DISTINCT ON (t.id)
                      t.id AS task_thread_id,
                      t.task_generation,
                      t.task_active_message_id,
                      bi.id AS item_id,
                      bi.status AS item_status,
                      bi.user_decision AS item_user_decision,
                      bi.exec AS item_exec,
                      bi.title AS item_title_sealed
               FROM chat_threads t
               JOIN chat_messages m ON m.id = t.task_active_message_id
               JOIN butler_items bi ON (
                   bi.run_id = m.run_id
                   OR EXISTS (SELECT 1 FROM butler_chat_items bci WHERE bci.item_id = bi.id AND bci.run_id = m.run_id)
               )
               WHERE t.thread_kind = 'task'
                 AND NOT t.archived
                 AND t.task_status = 'waiting_user'
                 AND t.task_stop_requested_at IS NULL
                 AND t.task_resume_pending_id IS NULL
                 AND m.run_id IS NOT NULL
                 AND bi.status IN ('accepted', 'partial', 'rejected', 'failed')
                 AND (bi.decided_at IS NULL OR bi.decided_at <= now() - make_interval(secs => $1))
                 AND NOT EXISTS (
                     SELECT 1 FROM butler_items bi2
                     WHERE (
                         bi2.status IN ('open', 'later', 'running')
                         OR lower(coalesce(bi2.exec->>'state', '')) IN ('unknown', 'uncertain')
                         OR lower(coalesce(bi2.exec->>'effect_state', '')) IN ('unknown', 'uncertain')
                     )
                       AND (
                           bi2.run_id = m.run_id
                           OR EXISTS (SELECT 1 FROM butler_chat_items bci2 WHERE bci2.item_id = bi2.id AND bci2.run_id = m.run_id)
                       )
                 )
                 AND NOT EXISTS (
                     SELECT 1 FROM task_approval_resumes ar
                     WHERE ar.task_thread_id = t.id
                       AND (
                           ar.approval_item_id = bi.id
                           OR ar.status IN ('pending', 'claimed', 'message_created')
                           OR ar.origin_generation = t.task_generation
                       )
                 )
               ORDER BY t.id ASC, bi.decided_at DESC NULLS LAST, bi.id DESC
               LIMIT 10""",
            int(max(0, min_age_seconds)),
        )
        for od in orphan_decided:
            tid_o = int(od["task_thread_id"])
            gen_o = int(od["task_generation"] or 0)
            iid_o = int(od["item_id"])
            st_o = str(od["item_status"] or "").strip().lower()
            raw_ex = od["item_exec"]
            ex_d = json.loads(raw_ex) if isinstance(raw_ex, str) else (raw_ex if isinstance(raw_ex, dict) else {})
            if (
                str(ex_d.get("state") or "").lower() in ("unknown", "uncertain")
                or str(ex_d.get("effect_state") or "").lower() in ("unknown", "uncertain")
            ):
                # 外部副作用回执未知：必须等待对账核实，严禁自动盲续跑！
                continue
            udec = str(od["item_user_decision"] or "").strip().lower()
            if udec in ("accept", "reject"):
                dec_o = udec
            elif st_o == "rejected":
                dec_o = "reject"
            elif st_o in ("accepted", "partial"):
                dec_o = "accept"
            else:
                # 缺少明确 user_decision 的 failed 记录绝不猜测为 accept！
                continue
            idem_o = f"approve_resume:{iid_o}:{tid_o}:{gen_o}"
            async with conn.transaction():
                await conn.fetchrow("SELECT id FROM chat_threads WHERE id = $1 FOR UPDATE", tid_o)
                if await is_approval_item_blocking(conn, iid_o) or await count_blocking_approvals_for_message(conn, od["task_active_message_id"]) > 0:
                    continue
                ins_o = await conn.fetchrow(
                    """INSERT INTO task_approval_resumes(
                           approval_item_id, task_thread_id, origin_generation, origin_message_id,
                           decision, item_title_sealed, resume_idempotency_key, status
                       )
                       VALUES ($1, $2, $3, $4, $5, $6, $7, 'pending')
                       ON CONFLICT (approval_item_id, task_thread_id) DO NOTHING
                       RETURNING id""",
                    iid_o, tid_o, gen_o, od["task_active_message_id"], dec_o,
                    str(od["item_title_sealed"] or ""), idem_o,
                )
                if ins_o is not None:
                    await conn.execute(
                        """UPDATE chat_threads
                              SET task_resume_pending = TRUE,
                                  task_resume_pending_id = COALESCE(task_resume_pending_id, $2),
                                  task_resume_requested_at = COALESCE(task_resume_requested_at, now()),
                                  task_resume_decision = $3,
                                  updated_at = now()
                            WHERE id = $1 AND thread_kind = 'task' AND task_stop_requested_at IS NULL""",
                        tid_o, int(ins_o["id"]), dec_o,
                    )

        # 1b) R12 P0-02：兼容升级前遗留仅设了 task_resume_pending=TRUE 的历史记录——严格 fail-closed，
        #     绝不再生成 approval_item_id=0 的无证据意图！仅当能在当前轮次证明真实非阻断且决策匹配的 butler_items 时才按真实 item_id 物化，否则清标志保持 waiting_user。
        legacy_rows = await conn.fetch(
            """SELECT id, task_generation, task_active_message_id, task_resume_decision, task_resume_item_title
               FROM chat_threads t
               WHERE t.thread_kind = 'task' AND NOT t.archived
                 AND COALESCE(t.task_resume_pending, FALSE) = TRUE
                 AND t.task_resume_pending_id IS NULL
                 AND t.task_stop_requested_at IS NULL
                 AND t.task_resume_decision IN ('accept', 'reject')
                 AND (t.task_resume_requested_at IS NULL OR t.task_resume_requested_at <= now() - make_interval(secs => $1))
                 AND NOT EXISTS (
                     SELECT 1 FROM task_approval_resumes ar
                     WHERE ar.task_thread_id = t.id
                       AND (
                           ar.status IN ('pending', 'claimed', 'message_created', 'failed_invalid')
                           OR ar.origin_generation = t.task_generation
                           OR ar.started_message_id = t.task_active_message_id
                       )
                 )
               LIMIT 10""",
            int(max(0, min_age_seconds)),
        )
        for lr in legacy_rows:
            tid_l = int(lr["id"])
            gen_l = int(lr["task_generation"] or 0)
            dec_l = str(lr["task_resume_decision"] or "").strip().lower()
            origin_mid_l = lr["task_active_message_id"]
            if dec_l not in ("accept", "reject"):
                continue
            async with conn.transaction():
                await conn.fetchrow("SELECT id FROM chat_threads WHERE id = $1 FOR UPDATE", tid_l)
                matched_bi = None
                if origin_mid_l is not None and int(origin_mid_l) > 0:
                    if await count_blocking_approvals_for_message(conn, int(origin_mid_l)) == 0:
                        matched_bi = await conn.fetchrow(
                            """SELECT bi.id, bi.title
                                 FROM chat_messages m
                                 JOIN butler_items bi ON (
                                     m.run_id IS NOT NULL
                                     AND (
                                         bi.run_id = m.run_id
                                         OR EXISTS (SELECT 1 FROM butler_chat_items bci WHERE bci.item_id = bi.id AND bci.run_id = m.run_id)
                                     )
                                 )
                                WHERE m.id = $1 AND m.thread_id = $2
                                  AND (
                                      CASE
                                          WHEN lower(coalesce(bi.user_decision, '')) IN ('accept', 'reject') THEN lower(bi.user_decision)
                                          WHEN bi.status = 'rejected' THEN 'reject'
                                          WHEN bi.status IN ('accepted', 'partial') THEN 'accept'
                                          ELSE ''
                                      END
                                  ) = $3
                                  AND bi.status NOT IN ('open', 'later', 'running')
                                  AND lower(coalesce(bi.exec->>'state', '')) NOT IN ('unknown', 'uncertain')
                                  AND lower(coalesce(bi.exec->>'effect_state', '')) NOT IN ('unknown', 'uncertain')
                                ORDER BY bi.decided_at DESC NULLS LAST, bi.id DESC
                                LIMIT 1""",
                            int(origin_mid_l), tid_l, dec_l,
                        )
                if matched_bi is None:
                    await conn.execute(
                        """UPDATE chat_threads
                              SET task_resume_pending = FALSE,
                                  task_resume_requested_at = NULL,
                                  task_resume_decision = '',
                                  task_status = CASE WHEN task_status IN ('done', 'failed', 'stopped') THEN task_status ELSE 'waiting_user' END,
                                  updated_at = now()
                            WHERE id = $1 AND task_resume_pending_id IS NULL""",
                        tid_l,
                    )
                    continue
                real_iid = int(matched_bi["id"])
                ins_l = await conn.fetchrow(
                    """INSERT INTO task_approval_resumes(
                           approval_item_id, task_thread_id, origin_generation, origin_message_id,
                           decision, item_title_sealed, resume_idempotency_key, status
                       )
                       VALUES ($1, $2, $3, $4, $5, $6, $7, 'pending')
                       ON CONFLICT (approval_item_id, task_thread_id) DO NOTHING
                       RETURNING id""",
                    real_iid, tid_l, gen_l, int(origin_mid_l), dec_l,
                    str(matched_bi["title"] or lr["task_resume_item_title"] or ""),
                    f"approve_resume:{real_iid}:{tid_l}:{gen_l}",
                )
                if ins_l is not None:
                    await conn.execute(
                        "UPDATE chat_threads SET task_resume_pending_id = COALESCE(task_resume_pending_id, $2) WHERE id = $1",
                        tid_l, int(ins_l["id"]),
                    )

        # 2) R7 P1-03/P1-04：晋升 message_created 意图——统一按 chat_threads -> task_approval_resumes 锁序防死锁，
        #    并先核实不可变启动链（快速完成保留 completed，绝不误记用户取消）！
        mc_candidates = await conn.fetch(
            "SELECT id, task_thread_id FROM task_approval_resumes WHERE status = 'message_created' ORDER BY id ASC LIMIT 20"
        )
        for cand in mc_candidates:
            rid_m = int(cand["id"])
            tid_m = int(cand["task_thread_id"])
            async with conn.transaction():
                t_m = await conn.fetchrow(
                    "SELECT archived, task_stop_requested_at, task_status, task_active_message_id FROM chat_threads WHERE id = $1 FOR UPDATE",
                    tid_m,
                )
                mcr = await conn.fetchrow(
                    """SELECT id, origin_generation, resume_idempotency_key, started_message_id, revision
                       FROM task_approval_resumes
                       WHERE id = $1 AND status = 'message_created'
                       FOR UPDATE SKIP LOCKED""",
                    rid_m,
                )
                if mcr is None:
                    continue
                rev_m = int(mcr["revision"] or 1)
                ch = await _lookup_resume_chain(
                    conn,
                    task_thread_id=tid_m,
                    idem_key=str(mcr["resume_idempotency_key"] or ""),
                    assistant_message_id=mcr["started_message_id"],
                    expected_target_generation=int(mcr["origin_generation"] or 0) + 1,
                )
                if ch is not None and ch["run_id"] is not None and ch["inbox_id"] is not None:
                    res_prom = await conn.execute(
                        """UPDATE task_approval_resumes
                              SET status = 'completed',
                                  started_message_id = COALESCE($2, started_message_id),
                                  started_run_id = COALESCE($3, started_run_id),
                                  started_inbox_id = COALESCE($4, started_inbox_id),
                                  claim_owner = '',
                                  lease_until = NULL,
                                  revision = revision + 1,
                                  last_error = '',
                                  updated_at = now()
                            WHERE id = $1 AND status = 'message_created' AND revision = $5""",
                        rid_m, ch["asst_id"], ch["run_id"], ch["inbox_id"], rev_m,
                    )
                    if res_prom == "UPDATE 1":
                        await conn.execute(
                            """UPDATE chat_threads
                                  SET task_resume_pending = FALSE,
                                      task_resume_pending_id = NULL,
                                      task_resume_requested_at = NULL,
                                      task_resume_attempts = 0,
                                      updated_at = now()
                                WHERE id = $1 AND (task_resume_pending_id IS NULL OR task_resume_pending_id = $2)""",
                            tid_m, rid_m,
                        )
                        stats["resumed"] += 1
                    continue
                superseded_m = (
                    t_m is not None
                    and mcr["started_message_id"] is not None
                    and (t_m["task_active_message_id"] is None or int(t_m["task_active_message_id"]) != int(mcr["started_message_id"]))
                )
                if (
                    t_m is None
                    or bool(t_m["archived"])
                    or t_m["task_stop_requested_at"] is not None
                    or str(t_m["task_status"] or "") in ("done", "failed", "stopped")
                    or superseded_m
                ):
                    c_reason = (
                        "stopped_by_user"
                        if (t_m is not None and (t_m["task_stop_requested_at"] is not None or str(t_m["task_status"] or "") == "stopped"))
                        else ("superseded_by_new_turn" if superseded_m else "thread_terminal_or_archived")
                    )
                    res_mc = await conn.execute(
                        """UPDATE task_approval_resumes
                              SET status = 'cancelled',
                                  claim_owner = '',
                                  lease_until = NULL,
                                  revision = revision + 1,
                                  last_error = $3,
                                  updated_at = now()
                            WHERE id = $1 AND status = 'message_created' AND revision = $2""",
                        rid_m, rev_m, c_reason,
                    )
                    if res_mc == "UPDATE 1":
                        if superseded_m and mcr["started_message_id"] is not None:
                            await _stop_verified_handoff_placeholder(
                                conn,
                                task_thread_id=tid_m,
                                assistant_message_id=int(mcr["started_message_id"]),
                                idem_key=str(mcr["resume_idempotency_key"] or ""),
                                expected_target_generation=int(mcr["origin_generation"] or 0) + 1,
                            )
                        await conn.execute(
                            """UPDATE chat_threads
                                  SET task_resume_pending = FALSE,
                                      task_resume_pending_id = NULL,
                                      updated_at = now()
                                WHERE id = $1 AND (task_resume_pending_id IS NULL OR task_resume_pending_id = $2)""",
                            tid_m, rid_m,
                        )

        # 3) R7 P1-03：独占认领 pending / 租约过期记录——同样统一先锁 chat_threads 再锁 task_approval_resumes，杜绝反向锁序！
        claim_candidates = await conn.fetch(
            """SELECT id, task_thread_id FROM task_approval_resumes
               WHERE (
                   status = 'pending'
                   AND updated_at <= now() - make_interval(secs => $1)
               ) OR (
                   status IN ('claimed', 'message_created')
                   AND (lease_until IS NULL OR lease_until < now())
               )
               ORDER BY id ASC
               LIMIT 10""",
            int(max(0, min_age_seconds)),
        )
        for cand_c in claim_candidates:
            rid_c = int(cand_c["id"])
            tid_c = int(cand_c["task_thread_id"])
            async with conn.transaction():
                await conn.fetchrow("SELECT id FROM chat_threads WHERE id = $1 FOR UPDATE", tid_c)
                row = await conn.fetchrow(
                    """SELECT * FROM task_approval_resumes
                       WHERE id = $1
                         AND (
                             (status = 'pending' AND updated_at <= now() - make_interval(secs => $2))
                             OR (status IN ('claimed', 'message_created') AND (lease_until IS NULL OR lease_until < now()))
                         )
                       FOR UPDATE SKIP LOCKED""",
                    rid_c, int(max(0, min_age_seconds)),
                )
                if row is None:
                    continue
                stats["checked"] += 1
                rev_c = int(row["revision"] or 1)
                # R8 P1-04：无论是否达到 max_attempts，租约过期/认领前一律先查不可变启动链！
                # 若上一次尝试已真实建出 run+inbox 并在意图回写前崩溃，必须优先晋升 completed，绝不误标 exhausted 或重派！
                ch_c = await _lookup_resume_chain(
                    conn,
                    task_thread_id=tid_c,
                    idem_key=str(row["resume_idempotency_key"] or ""),
                    assistant_message_id=row["started_message_id"],
                    expected_target_generation=int(row["origin_generation"] or 0) + 1,
                )
                if ch_c is not None and ch_c["run_id"] is not None and ch_c["inbox_id"] is not None:
                    res_done_c = await conn.execute(
                        """UPDATE task_approval_resumes
                              SET status = 'completed',
                                  started_message_id = COALESCE($2, started_message_id),
                                  started_run_id = COALESCE($3, started_run_id),
                                  started_inbox_id = COALESCE($4, started_inbox_id),
                                  claim_owner = '',
                                  lease_until = NULL,
                                  revision = revision + 1,
                                  last_error = '',
                                  updated_at = now()
                            WHERE id = $1 AND revision = $5""",
                        rid_c, ch_c["asst_id"], ch_c["run_id"], ch_c["inbox_id"], rev_c,
                    )
                    if res_done_c == "UPDATE 1":
                        await conn.execute(
                            """UPDATE chat_threads
                                  SET task_resume_pending = FALSE,
                                      task_resume_pending_id = NULL,
                                      task_resume_requested_at = NULL,
                                      task_resume_attempts = 0,
                                      updated_at = now()
                                WHERE id = $1 AND (task_resume_pending_id IS NULL OR task_resume_pending_id = $2)""",
                            tid_c, rid_c,
                        )
                        stats["resumed"] += 1
                    continue
                if str(row["decision"] or "").strip().lower() not in ("accept", "reject"):
                    res_bad = await conn.execute(
                        """UPDATE task_approval_resumes
                              SET status = 'failed_invalid',
                                  claim_owner = '',
                                  lease_until = NULL,
                                  revision = revision + 1,
                                  last_error = 'invalid_decision',
                                  updated_at = now()
                            WHERE id = $1 AND revision = $2""",
                        rid_c, rev_c,
                    )
                    if res_bad == "UPDATE 1":
                        await conn.execute(
                            """UPDATE chat_threads
                                  SET task_resume_pending = FALSE,
                                      task_resume_pending_id = NULL,
                                      updated_at = now()
                                WHERE id = $1 AND (task_resume_pending_id IS NULL OR task_resume_pending_id = $2)""",
                            tid_c, rid_c,
                        )
                    continue
                if int(row["attempts"] or 0) >= max_attempts:
                    res_ex = await conn.execute(
                        """UPDATE task_approval_resumes
                              SET status = 'exhausted',
                                  claim_owner = '',
                                  lease_until = NULL,
                                  revision = revision + 1,
                                  last_error = 'exceeded_max_attempts',
                                  updated_at = now()
                            WHERE id = $1 AND revision = $2""",
                        rid_c, rev_c,
                    )
                    if res_ex == "UPDATE 1":
                        await conn.execute(
                            """UPDATE chat_threads
                                  SET task_resume_pending = FALSE,
                                      task_resume_pending_id = NULL,
                                      task_status = CASE WHEN task_status IN ('done','failed','stopped') THEN task_status ELSE 'waiting_user' END,
                                      task_progress_label = $2,
                                      updated_at = now()
                                WHERE id = $1 AND thread_kind = 'task'
                                  AND (task_resume_pending_id IS NULL OR task_resume_pending_id = $3)
                                  AND task_stop_requested_at IS NULL""",
                            tid_c,
                            sealer.seal("审批已记录，但自动续跑多次失败，请发一条消息继续"),
                            rid_c,
                        )
                        stats["exhausted"] += 1
                    continue
                # R8 P0-01：补偿认领前持锁核验审批卡均已落定，若仍存在 running/unknown/uncertain 则暂缓认领
                if await is_approval_item_blocking(conn, int(row["approval_item_id"] or 0)) or await count_blocking_approvals_for_message(conn, row["origin_message_id"]) > 0:
                    continue
                upd = await conn.fetchrow(
                    """UPDATE task_approval_resumes
                          SET status = 'claimed',
                              claim_owner = $2,
                              lease_until = now() + make_interval(secs => $3),
                              attempts = attempts + 1,
                              revision = revision + 1,
                              updated_at = now()
                        WHERE id = $1 AND revision = $4
                        RETURNING *""",
                    rid_c, worker_id, RESUME_LEASE_SECONDS, rev_c,
                )
                if upd is not None:
                    claimed_batch.append(dict(upd))

    owner_who = Principal("owner", "owner", frozenset({"read", "write", "sealed"}), via="task_resume_reconcile")
    for rec in claimed_batch:
        outcome = await _execute_claimed_resume(
            pool, sealer, rec, claim_owner=worker_id, who=owner_who,
            max_attempts=max_attempts, recover_launch_fn=recover_launch_fn,
        )
        if outcome == "completed":
            stats["resumed"] += 1
        elif outcome == "failed":
            async with pool.acquire() as conn:
                st_after = await conn.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", int(rec["id"]))
                if str(st_after or "") == "exhausted":
                    stats["exhausted"] += 1
    return stats


# ---------- R15: follow-up-promise 空头支票防吞（吸收自 rokbot follow-up-promise.mjs） ----------

_EN_LATER = r"(?:later|soon|shortly|momentarily|in a (?:moment|minute|sec(?:ond)?|bit|few (?:minutes|moments|seconds))|once|when|after|as soon as|the moment)"
_EN_FUTURE_I = r"(?:i'?ll|i will|i'?m going to|i am going to|i shall|we'?ll|we will)"
_EN_REPORT = r"(?:let you know|tell you|update you|ping you|notify you|message you|send (?:you|it|them|the (?:results?|answer|details|report))|share (?:it|them|the (?:results?|answer|details)))"

_PROMISE_EN_RE: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:get|come)\s+back\s+to\s+you\b", re.IGNORECASE),
    re.compile(r"\breport\s+back\b", re.IGNORECASE),
    re.compile(r"\bcircle\s+back\b", re.IGNORECASE),
    re.compile(r"\bfollow\s+up\s+with\s+you\b", re.IGNORECASE),
    re.compile(r"\b(?:stand\s+by|hang\s+tight|give\s+me\s+a\s+(?:moment|minute|sec(?:ond)?|bit))\b", re.IGNORECASE),
    re.compile(rf"\b{_EN_FUTURE_I}\b[^.!?\n]{{0,80}}\b{_EN_REPORT}\b[^.!?\n]{{0,60}}\b{_EN_LATER}\b", re.IGNORECASE),
    re.compile(rf"\b{_EN_LATER}\b[^.!?\n]{{0,60}}\b{_EN_FUTURE_I}\b[^.!?\n]{{0,40}}\b{_EN_REPORT}\b", re.IGNORECASE),
    re.compile(r"\blet\s+me\s+(?:check|look\s+into|look|find\s+out|dig\s+into|verify|confirm)\b[^.!?\n]{0,40}[.!…]*\s*$", re.IGNORECASE),
)

_ZH_REPORT = r"(?:告诉|通知|回复|告知|同步给?|发给|反馈给?|联系)(?:你|您)|汇报|回报|反馈结果"
_PROMISE_ZH_RE: tuple[re.Pattern[str], ...] = (
    re.compile(rf"(?:稍后|稍候|待会儿?|等会儿?|一会儿?|过会儿?|回头|随后|晚点|马上|很快)[^。！？\n]{{0,20}}(?:{_ZH_REPORT})"),
    re.compile(rf"(?:完成|结束|做完|跑完|好了|搞定|出结果|有结果|有消息|有进展|弄好)(?:之后|以后|后|了|时)?[^。！？\n]{{0,20}}(?:{_ZH_REPORT})"),
    re.compile(r"请(?:稍等|稍候)|稍等(?:一下|片刻)?|等我(?:一下|查|看|确认)"),
    re.compile(r"我(?:先|去|这就)(?:查|看|确认|检查|核实)(?:一下|下)?[^。！？\n]{0,12}[。！…]*\s*$"),
    re.compile(r"(?:我在后台|在后台我)(?:接着|继续|帮你|去)?(?:弄|做|查|处理|搞|跟进|跑|设)"),
    re.compile(r"(?:接下来|下一步)我(?:先去|再去|继续|去|会去)[^。！？\n]{0,28}(?:查|弄|设|限制|改|办|处理|看|试)"),
)

_SCHEDULING_TOOL_RE = re.compile(r"routine|automation|schedul|remind|wakeup|wake_up|cron|timer|hakoniwa_task|subconscious", re.IGNORECASE)


def promises_later_report(text: Any) -> bool:
    """判断助手回复是否对用户承诺了“稍后回报/完成后通知/我去查一下”。"""
    if not isinstance(text, str):
        return False
    val = text.strip()
    if not val:
        return False
    return any(p.search(val) for p in _PROMISE_ZH_RE) or any(p.search(val) for p in _PROMISE_EN_RE)


def schedules_future_work(tool_names: list[str] | tuple[str, ...]) -> bool:
    return any(isinstance(n, str) and bool(_SCHEDULING_TOOL_RE.search(n)) for n in (tool_names or ()))


async def detect_unbacked_promise(
    conn: asyncpg.Connection,
    *,
    thread_id: int,
    message_id: int,
    assistant_text: str,
    tool_names: list[str],
    has_pending_subconscious: bool = False,
) -> dict[str, Any] | None:
    """R15 / P2-03：若主对话回复承诺“稍后回报”，必须核查真实持久化证据（本轮新建任务、有效后台回执或定时），
    绝不能仅凭工具名包含 hakoniwa_task/subconscious 就放行（防止 list/失败 spawn 逃逸）。"""
    if not promises_later_report(assistant_text):
        return None
    if has_pending_subconscious:
        return None
    is_main = await conn.fetchval("SELECT pin_key = 'main' FROM chat_threads WHERE id = $1", int(thread_id))
    if not is_main:
        return None
    # P2-03：仅以本轮实际派出的任务（parent_message_id = 本轮消息 id）作为已派单证据
    spawned_this_turn = await conn.fetchval(
        """SELECT id FROM chat_threads
           WHERE thread_kind = 'task' AND NOT archived
             AND parent_message_id = $1
           LIMIT 1""",
        int(message_id),
    )
    if spawned_this_turn is not None:
        return None
    # 检查本轮运行是否实际入队了有效的潜意识/提醒/定时后台记录（非纯工具名猜测）
    msg_run_id = await conn.fetchval("SELECT run_id FROM chat_messages WHERE id = $1", int(message_id))
    if msg_run_id is not None:
        has_bg_inbox = await conn.fetchval(
            """SELECT 1 FROM nijika_inbox
               WHERE origin_run_id = $1 AND task_kind = 'agent_note'
                 AND bridge_status IN ('pending', 'claimed')
               LIMIT 1""",
            int(msg_run_id),
        )
        if has_bg_inbox:
            return None
        if schedules_future_work(tool_names) and any(
            k in str(n or "").lower() for n in (tool_names or ()) for k in ("routine", "automation", "schedul", "remind", "cron", "timer")
        ):
            # R5 P2-01：仅采信真实带截止/计划时间的提醒记录或已启用的定时任务，普通审批/待办绝不顶替定时证据
            has_sched_item = await conn.fetchval(
                "SELECT 1 FROM butler_items WHERE run_id = $1 AND status = 'open' AND kind = '提醒' AND due IS NOT NULL LIMIT 1",
                int(msg_run_id),
            )
            if has_sched_item:
                return None
    return {
        "type": "unbacked_promise",
        "reason": "no_active_background_work",
        "message": "系统核查：刚才的回复提到了稍后回报，但当前没有后台任务或定时在运行；如需后台异步推进，直接告诉我即可另开任务。",
    }


# ---------- R16: 副作用工具 Intent 账本（吸收自 rokbot tool-journal.mjs） ----------

async def admit_tool_intent(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    task_thread_id: int,
    task_generation: int,
    tool_call_id: str,
    tool_name: str,
    args: Any,
) -> dict[str, Any]:
    """持久化副作用工具执行意向：
    - 首次准入：写入 status='started' 返回 admitted=True；
    - 已有 completed 且参数指纹一致：安全重放上次结果；
    - 已有 started/unknown（崩溃无结果）或参数漂移：标记 unknown 并阻断盲目重试。
    """
    clean_cid = str(tool_call_id or "").strip()[:160]
    clean_name = str(tool_name or "").strip()[:120]
    if not clean_cid or not clean_name:
        return {"admitted": False, "status": "unknown", "automatic_replay_blocked": True, "message": "缺少 tool_call_id 或 tool_name"}

    fp = hashlib.sha256(
        json.dumps({"name": clean_name, "args": _sanitize_for_fingerprint(args)}, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    inserted = await conn.fetchval(
        """INSERT INTO task_tool_journal(task_thread_id, task_generation, tool_call_id, tool_name, args_fingerprint, status)
           VALUES ($1, $2, $3, $4, $5, 'started')
           ON CONFLICT (task_thread_id, task_generation, tool_call_id) DO NOTHING
           RETURNING id""",
        int(task_thread_id),
        int(task_generation),
        clean_cid,
        clean_name,
        fp,
    )
    if inserted is not None:
        return {"admitted": True, "status": "started", "journal_id": int(inserted), "fingerprint": fp}

    existing = await conn.fetchrow(
        """SELECT id, args_fingerprint, status, result_sealed
           FROM task_tool_journal
           WHERE task_thread_id = $1 AND task_generation = $2 AND tool_call_id = $3""",
        int(task_thread_id),
        int(task_generation),
        clean_cid,
    )
    if existing is None:
        return {"admitted": False, "status": "unknown", "automatic_replay_blocked": True, "message": "工具账本状态异常，禁止盲目重跑。"}

    if str(existing["args_fingerprint"] or "") != fp:
        await conn.execute("UPDATE task_tool_journal SET status = 'unknown' WHERE id = $1 AND status = 'started'", existing["id"])
        return {
            "admitted": False,
            "status": "unknown",
            "automatic_replay_blocked": True,
            "message": "Tool execution outcome is UNKNOWN: 同一个 tool_call_id 绑定了不同参数，已阻断重跑，请先核实外部状态。",
        }

    if str(existing["status"] or "") == "completed":
        raw_res = sealer.open(existing["result_sealed"]) if existing["result_sealed"] else ""
        try:
            parsed_res = json.loads(raw_res) if raw_res else None
        except (ValueError, TypeError):
            parsed_res = raw_res
        return {
            "admitted": False,
            "status": "completed",
            "replayed": True,
            "result": parsed_res,
            "journal_id": int(existing["id"]),
        }

    await conn.execute("UPDATE task_tool_journal SET status = 'unknown' WHERE id = $1 AND status = 'started'", existing["id"])
    return {
        "admitted": False,
        "status": "unknown",
        "automatic_replay_blocked": True,
        "journal_id": int(existing["id"]),
        "message": "Tool execution outcome is UNKNOWN. 上一次副作用调用已开始但未记录终态结果，可能已经改变外部状态；禁止自动重试，请先核查现场状态。",
    }


async def complete_tool_intent(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    task_thread_id: int,
    task_generation: int,
    tool_call_id: str,
    result: Any,
) -> bool:
    sealed = sealer.seal(json.dumps(result, ensure_ascii=False, default=str)[:8000])
    res = await conn.execute(
        """UPDATE task_tool_journal
           SET status = 'completed', result_sealed = $4, completed_at = now()
           WHERE task_thread_id = $1 AND task_generation = $2 AND tool_call_id = $3 AND status = 'started'""",
        int(task_thread_id),
        int(task_generation),
        str(tool_call_id or "").strip()[:160],
        sealed,
    )
    return res.endswith("1")


# ---------- R18: 过时 waiting_user 卡片自动消红点 ----------

async def clear_stale_waiting_on_user_turn(conn: asyncpg.Connection, *, thread_id: int) -> int:
    """R18：用户在 waiting_user 任务次对话中继续发言后，自动将旧的未决提示标记为已推进，消除卡死红点。"""
    res = await conn.execute(
        """UPDATE chat_threads
           SET task_status = 'running', task_progress_label = '', updated_at = now()
           WHERE id = $1 AND thread_kind = 'task' AND task_status = 'waiting_user'""",
        int(thread_id),
    )
    return 1 if res.endswith("1") else 0


# ---------- R19: 主对话幂等回执卡（UNIQUE(task_thread_id, task_generation, receipt_kind)） ----------

async def emit_task_receipt(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    task_thread_id: int,
    task_generation: int,
    receipt_kind: str,
    main_thread_id: int | None,
    parent_message_id: int | None,
    summary: str,
    deliverables_count: int = 0,
    publish: bool = True,
) -> dict[str, Any] | None:
    """原子写入幂等回执卡；兼容同代同类型及 idx_task_receipts_terminal_once 互斥终态唯一索引。"""
    if receipt_kind not in ("done", "failed", "stopped", "waiting_user", "stalled"):
        return None
    clean_summary = " ".join(str(summary or "").split()).strip()[:MAX_SUMMARY_CHARS]
    row = None
    try:
        async with conn.transaction():
            row = await conn.fetchrow(
                """INSERT INTO task_receipts(
                       task_thread_id, task_generation, receipt_kind,
                       main_thread_id, parent_message_id, summary_sealed, deliverables_count
                   )
                   VALUES ($1, $2, $3, $4, $5, $6, $7)
                   ON CONFLICT (task_thread_id, task_generation, receipt_kind) DO NOTHING
                   RETURNING *""",
                int(task_thread_id),
                int(task_generation),
                receipt_kind,
                int(main_thread_id) if main_thread_id is not None else None,
                int(parent_message_id) if parent_message_id is not None else None,
                sealer.seal(clean_summary) if clean_summary else "",
                max(0, int(deliverables_count or 0)),
            )
    except asyncpg.UniqueViolationError:
        # 互斥终态部分唯一索引（idx_task_receipts_terminal_once）命中：同代已有终态回执，保留首个已确定终态不覆盖
        return None
    if row is None:
        return None
    if publish:
        try:
            streams.publish_space_event("tasks_changed", {"type": "tasks_changed", "version": int(time.time() * 1000)})
        except Exception:  # noqa: BLE001
            log.debug("task_reliability: publish tasks_changed failed", exc_info=True)
    return {
        "id": int(row["id"]),
        "task_thread_id": int(row["task_thread_id"]),
        "generation": int(row["task_generation"]),
        "receipt_kind": str(row["receipt_kind"]),
        "summary": clean_summary,
        "deliverables_count": int(row["deliverables_count"] or 0),
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
    }


async def attach_task_receipts(
    conn: asyncpg.Connection,
    sealer: Sealer,
    messages: list[dict[str, Any]],
    *,
    who: Any = None,
) -> None:
    """将已落库的幂等回执卡水合到主对话父消息上（严格本人可见，绝不泄露给旁观账号）。"""
    if who is not None and (getattr(who, "kind", None) != "owner" or getattr(who, "via", None) == "viewer"):
        return
    mids = [int(m["id"]) for m in messages if isinstance(m.get("id"), int) and m.get("role") == "assistant"]
    if not mids:
        return
    rows = await conn.fetch(
        """SELECT r.*, t.title AS task_title, t.task_specialist
           FROM task_receipts r
           JOIN chat_threads t ON t.id = r.task_thread_id
           WHERE r.parent_message_id = ANY($1::bigint[]) AND NOT t.archived
           ORDER BY r.id ASC""",
        mids,
    )
    if not rows:
        return
    by_parent: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        tid_r = int(r["task_thread_id"])
        gen_r = int(r["task_generation"] or 0)
        title = sealer.open(r["task_title"]) if r["task_title"] else "后台任务"
        summary = sealer.open(r["summary_sealed"]) if r["summary_sealed"] else ""
        deliv_summaries = await task_artifacts.list_deliverable_summaries(
            conn, sealer, task_thread_id=tid_r, task_generation=gen_r
        )
        deliv_counts = await task_artifacts.count_deliverables(conn, task_thread_id=tid_r, task_generation=gen_r)
        formal_delivs = [
            d for d in deliv_summaries
            if d.get("delivery_state") == "delivered" and d.get("verification_level") in ("source_verified", "acceptance_verified")
        ]
        part = {
            "type": "task_receipt",
            "id": f"rcpt_{int(r['id'])}",
            "receipt_id": int(r["id"]),
            "task_thread_id": tid_r,
            "generation": gen_r,
            "receipt_kind": str(r["receipt_kind"]),
            "title": title,
            "specialist": str(r["task_specialist"] or "general"),
            "summary": summary,
            "deliverables_count": deliv_counts["delivered"],
            "candidates_count": deliv_counts["candidates"],
            "deliverables": (formal_delivs or deliv_summaries)[:4],
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
        }
        by_parent.setdefault(int(r["parent_message_id"]), []).append(part)
    for m in messages:
        mid = m.get("id")
        if not isinstance(mid, int) or mid not in by_parent:
            continue
        existing = [p for p in (m.get("parts") or []) if not (isinstance(p, dict) and p.get("type") == "task_receipt")]
        m["parts"] = existing + by_parent[mid]


# ---------- R17: 后台任务看门狗（15m 停滞 / 重启中断 / 静默失踪） ----------

async def watchdog_sweep(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    stall_minutes: int = STALL_THRESHOLD_MINUTES,
    force: bool = False,
) -> dict[str, int]:
    """扫描重启中断孤儿与超过 stall_minutes 无新进展的运行中任务，幂等写入 stalled 回执并通知主线。"""
    global _last_watchdog_monotonic
    now_m = time.monotonic()
    if not force and (now_m - _last_watchdog_monotonic) < WATCHDOG_MIN_INTERVAL_SEC:
        return {"reconciled": 0, "stalled": 0}
    _last_watchdog_monotonic = now_m

    reconciled = 0
    reconcile_fn = _hooks.get("reconcile_stale_tasks")
    if reconcile_fn is not None:
        reconciled = int(await reconcile_fn(conn, sealer) or 0)

    stall_rows = await conn.fetch(
        """SELECT id, title, task_generation, parent_thread_id, parent_message_id, task_deliverables
           FROM chat_threads t
           WHERE t.thread_kind = 'task' AND NOT t.archived AND t.task_status = 'running'
             AND t.updated_at < now() - make_interval(mins => $1)
             AND NOT EXISTS (
                 SELECT 1 FROM task_executions te
                 WHERE te.task_thread_id = t.id
                   AND te.execution_status IN ('starting', 'running', 'reconciling', 'stopping')
                   AND te.last_observed_at >= now() - make_interval(mins => $1)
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
                   AND ar.origin_generation = t.task_generation
                   AND ar.status IN ('pending', 'claimed')
                   AND ar.lease_until IS NOT NULL AND ar.lease_until > now()
             )
           ORDER BY t.updated_at ASC
           LIMIT 20""",
        max(1, int(stall_minutes)),
    )
    stalled_count = 0
    for r in stall_rows:
        tid = int(r["id"])
        gen = int(r["task_generation"] or 0)
        title = sealer.open(r["title"]) if r["title"] else "后台任务"
        deliv_cnt = 0
        if r["task_deliverables"]:
            try:
                parsed = json.loads(sealer.open(r["task_deliverables"]))
                if isinstance(parsed, list):
                    deliv_cnt = len(parsed)
            except (ValueError, TypeError):
                pass
        receipt = await emit_task_receipt(
            conn,
            sealer,
            task_thread_id=tid,
            task_generation=gen,
            receipt_kind="stalled",
            main_thread_id=r["parent_thread_id"],
            parent_message_id=r["parent_message_id"],
            summary=f"「{title}」已超过 {stall_minutes} 分钟无新进展，建议点进任务查看状态或手动停止。",
            deliverables_count=deliv_cnt,
        )
        if receipt is not None:
            stalled_count += 1
            await conn.execute(
                """UPDATE chat_threads
                   SET task_progress_label = $2
                   WHERE id = $1 AND thread_kind = 'task' AND task_status = 'running' AND task_generation = $3""",
                tid,
                sealer.seal(f"已超过 {stall_minutes} 分钟无进展（建议查看或停止）"),
                gen,
            )
    return {"reconciled": reconciled, "stalled": stalled_count}


# ---------- HTTP 路由（严格本人 owner_can_read） ----------

def build_routes(*, api_wrap: Any, state: Any, json_fn: Any) -> list[Route]:
    guard = api_wrap("sealed", owner_only=True)

    def _forbid(who: Any) -> Response | None:
        if who is None or getattr(who, "kind", None) != "owner" or getattr(who, "via", None) == "viewer":
            return json_fn(403, {"ok": False, "error": "forbidden", "detail": "仅本人登录可查看或管理任务授权与回执"})
        return None

    async def api_list_grants(request: Request, who: Any) -> Response:
        if (bad := _forbid(who)) is not None:
            return bad
        async with state.pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT id, fingerprint, action_type, scope_label, granted_by, expires_at, created_at
                   FROM task_approval_grants
                   WHERE revoked_at IS NULL AND expires_at > now()
                   ORDER BY created_at DESC LIMIT 50"""
            )
        items = [
            {
                "id": int(r["id"]),
                "fingerprint": str(r["fingerprint"]),
                "action_type": str(r["action_type"] or ""),
                "scope_label": state.sealer.open(r["scope_label"]) if r["scope_label"] else "",
                "granted_by": str(r["granted_by"] or "owner"),
                "expires_at": r["expires_at"].isoformat(),
                "created_at": r["created_at"].isoformat(),
            }
            for r in rows
        ]
        return json_fn(200, {"ok": True, "grants": items})

    async def api_revoke_grant(request: Request, who: Any) -> Response:
        if (bad := _forbid(who)) is not None:
            return bad
        gid = int(request.path_params["grant_id"])
        async with state.pool.acquire() as conn:
            res = await conn.execute(
                "UPDATE task_approval_grants SET revoked_at = now() WHERE id = $1 AND revoked_at IS NULL",
                gid,
            )
        return json_fn(200, {"ok": True, "revoked": res.endswith("1")})

    async def api_list_receipts(request: Request, who: Any) -> Response:
        if (bad := _forbid(who)) is not None:
            return bad
        limit = 20
        raw_lim = request.query_params.get("limit")
        if raw_lim and raw_lim.isdigit():
            limit = max(1, min(int(raw_lim), 50))
        async with state.pool.acquire() as conn:
            await watchdog_sweep(conn, state.sealer)
            rows = await conn.fetch(
                """SELECT r.*, t.title AS task_title, t.task_specialist, t.task_status
                   FROM task_receipts r
                   JOIN chat_threads t ON t.id = r.task_thread_id
                   WHERE NOT t.archived
                   ORDER BY r.created_at DESC, r.id DESC
                   LIMIT $1""",
                limit,
            )
        receipts = [
            {
                "id": int(r["id"]),
                "task_thread_id": int(r["task_thread_id"]),
                "generation": int(r["task_generation"] or 0),
                "receipt_kind": str(r["receipt_kind"]),
                "title": state.sealer.open(r["task_title"]) if r["task_title"] else "后台任务",
                "specialist": str(r["task_specialist"] or "general"),
                "task_status": str(r["task_status"] or "done"),
                "summary": state.sealer.open(r["summary_sealed"]) if r["summary_sealed"] else "",
                "deliverables_count": int(r["deliverables_count"] or 0),
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            }
            for r in rows
        ]
        return json_fn(200, {"ok": True, "receipts": receipts})

    return [
        Route("/api/chat/tasks/grants", guard(api_list_grants), methods=["GET"]),
        Route("/api/chat/tasks/grants/{grant_id:int}", guard(api_revoke_grant), methods=["DELETE"]),
        Route("/api/chat/tasks/receipts", guard(api_list_receipts), methods=["GET"]),
    ]
