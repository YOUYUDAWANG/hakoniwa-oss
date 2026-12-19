"""角色助手运行时（V0.3）：人格与能力解耦、服务端工具权限交集、任务与回叫归属、全生命周期事务。

核心硬不变式：
1. 角色卡 JSON、提示词与角色自身请求绝不能扩大工具或数据权限；有效权限严格等于：
   `effective_capabilities = server_card_grants ∩ caller_allowed_caps ∩ trusted_turn_gate`。
2. 敏感数据（封存集合、信件、密钥、虹夏私密日记/心事/主肖像）与未审批写操作对外部角色默认不可见、不可调；
   任何写意向或外部副作用只允许经 `task_delegate` 走既有 `suggest / inquire` 待本人拍板确认卡或 T3 审批流。
3. 复用既有 `butler_runs`、`nijika_inbox`、`t3.nijika_watches` 与 `step_widget_delivery` 五态机，
   通过 `persona_callback_receipts(delivery_key PRIMARY KEY)` 单事务保障恰好一次投递、停用暂存与卸载迟到归档。
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime
from typing import Any

import asyncpg

from . import agent_ui, clock, cognition_retrieval, context_builder, portrait
from .auth import Principal
from .seal import Sealer

log = logging.getLogger("hakoniwa.persona_runtime")

PRIMARY_PERSONA_ID = "nijika"
_TASK_DONE_NOTIFIER: Any = None


def bind_task_done_notifier(fn: Any) -> None:
    global _TASK_DONE_NOTIFIER
    _TASK_DONE_NOTIFIER = fn


def notify_persona_tasks_done(task_ids: list[int]) -> None:
    if _TASK_DONE_NOTIFIER is not None:
        for tid in task_ids:
            _TASK_DONE_NOTIFIER(int(tid))

# 服务端可授予角色的能力域目录（仅允许本人经服务端接口配置，绝不从角色卡 JSON 读取）
CAPABILITY_CATALOG: dict[str, dict[str, Any]] = {
    "clock": {
        "label": "时间与天气",
        "hermes_tools": ("hakoniwa_tokyo_time", "hakoniwa_tokyo_weather"),
        "mcp_tools": (),
    },
    "calendar_read": {
        "label": "已授权日程只读",
        "hermes_tools": ("mcp__alife__hakoniwa_list",),
        "mcp_tools": ("hakoniwa_list",),
    },
    "shared_memory_read": {
        "label": "共享记忆检索",
        "hermes_tools": (
            "mcp__nenrin__search_facts",
            "mcp__nenrin__context_for_task",
            "mcp__nenrin__get_fact",
            "mcp__alife__hakoniwa_nijika_recall",
        ),
        "mcp_tools": ("hakoniwa_nijika_recall",),
    },
    "projects_read": {
        "label": "项目与进展只读",
        "hermes_tools": (
            "mcp__alife__hakoniwa_digest",
            "mcp__alife__hakoniwa_goal_steps",
            "mcp__alife__hakoniwa_nijika_brief",
            "mcp__alife__hakoniwa_nijika_t3",
        ),
        "mcp_tools": ("hakoniwa_digest", "hakoniwa_goal_steps", "hakoniwa_nijika_brief", "hakoniwa_nijika_t3"),
    },
    "life_state_read": {
        "label": "已授权生活状态只读",
        "hermes_tools": (
            "mcp__alife__hakoniwa_pulse",
            "mcp__alife__hakoniwa_list",
            "mcp__alife__hakoniwa_nijika_music",
        ),
        "mcp_tools": ("hakoniwa_pulse", "hakoniwa_list", "hakoniwa_nijika_music"),
    },
    "web_research": {
        "label": "研究与网页只读检索",
        "hermes_tools": ("web_search", "web_extract"),
        "mcp_tools": (),
    },
    "task_delegate": {
        "label": "受控任务委派与待批建议",
        "hermes_tools": (
            "mcp__alife__hakoniwa_subconscious",
            "mcp__alife__hakoniwa_nijika_t3",
            "mcp__alife__hakoniwa_nijika_action",
        ),
        "mcp_tools": ("hakoniwa_subconscious", "hakoniwa_nijika_t3", "hakoniwa_nijika_action"),
    },
}

VALID_CAPABILITIES: frozenset[str] = frozenset(CAPABILITY_CATALOG.keys())
_PUBLIC_RECALL_DOMAINS: frozenset[str] = frozenset({"projects", "nenrin"})
_LIFE_LIST_COLLECTIONS: frozenset[str] = frozenset({"books", "cinema"})
_CALENDAR_NAMES: frozenset[str] = frozenset({"calendar", "日历", "日程", "schedule"})


def normalize_capabilities(raw: Any) -> list[str]:
    """过滤并排序合法的服务端能力域标识；未知字段/越权名称一律丢弃或报校验错。"""
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple, set, frozenset)):
        raise ValueError("能力授权列表格式不正确")
    cleaned: set[str] = set()
    for item in raw:
        name = str(item or "").strip().lower()
        if not name:
            continue
        if name not in VALID_CAPABILITIES:
            raise ValueError(f"不支持的角色能力授权项：{name}")
        cleaned.add(name)
    return sorted(cleaned)


def compute_effective_capabilities(
    row_grants: Any,
    *,
    card_id: str,
    clock_card_id: str = "",
    allow_shared: bool = True,
    trusted_turn: bool = True,
    caller_scopes: set[str] | frozenset[str] | list[str] | None = None,
) -> list[str]:
    """服务端授权交集：角色卡自身零权限，仅对数据库已授能力与当前调用方/唤醒上下文求交集。"""
    if not allow_shared or not trusted_turn:
        return []
    grants = {str(x).strip() for x in (row_grants or ()) if str(x).strip() in VALID_CAPABILITIES}
    if clock_card_id and card_id == clock_card_id:
        grants.add("clock")
    if not grants:
        return []
    if caller_scopes is not None:
        sc = {str(s).strip() for s in caller_scopes if s}
        # 若调用方连基础 read 都没有，仅保留零箱庭数据读取的纯外部能力
        if not (sc & {"read", "sealed", "nijika"}):
            grants &= {"clock", "web_research"}
        # 日程、生活状态、共享记忆涉及个人私域，调用方必须具备 sealed 或 nijika 授权
        if not (sc & {"sealed", "nijika"}):
            grants.difference_update({"calendar_read", "life_state_read", "shared_memory_read", "task_delegate"})
        # task_delegate 要求触发方同时具备写/主脑上下文
        if not (sc & {"write", "sealed", "nijika"}):
            grants.discard("task_delegate")
    return sorted(grants)


def hermes_tool_allowlist(capabilities: list[str] | set[str] | tuple[str, ...]) -> list[str]:
    """由有效能力集确定性映射为 Hermes 会话允许暴露的工具白名单。"""
    tools: set[str] = set()
    has_alife_mcp = False
    for cap in capabilities:
        spec = CAPABILITY_CATALOG.get(str(cap))
        if spec:
            tools.update(spec["hermes_tools"])
            if spec.get("mcp_tools"):
                has_alife_mcp = True
    if has_alife_mcp:
        tools.add("mcp__alife__hakoniwa_tool_artifact")
    return sorted(tools)


def is_mcp_call_allowed(
    capabilities: set[str] | frozenset[str],
    tool_name: str,
    arguments: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """服务端工具名 + 参数级细粒度门禁：杜绝同名工具借 op/collection/domains 越权。"""
    args = arguments or {}
    name = (tool_name or "").strip()
    if not capabilities:
        return False, "当前角色未获任何服务端工具授权"

    if name == "hakoniwa_tool_artifact":
        return True, ""

    if name == "hakoniwa_list":
        col = str(args.get("collection") or "").strip().lower()
        if col in _CALENDAR_NAMES and "calendar_read" in capabilities:
            return True, ""
        if col in _LIFE_LIST_COLLECTIONS and "life_state_read" in capabilities:
            return True, ""
        return False, f"角色未获集合 {col or 'unknown'} 的读取授权"

    if name == "hakoniwa_digest":
        kind = str(args.get("kind") or "").strip().lower()
        if "projects_read" in capabilities and kind in ("goals", "devices"):
            return True, ""
        return False, f"角色未获摘要 {kind or 'unknown'} 的读取授权"

    if name == "hakoniwa_goal_steps":
        act = str(args.get("action") or "list").strip().lower()
        if "projects_read" in capabilities and act == "list":
            return True, ""
        return False, "角色仅可只读查看目标子步骤，修改请走待批建议卡"

    if name == "hakoniwa_nijika_brief":
        op = str(args.get("op") or "").strip().lower()
        if "projects_read" in capabilities and op == "pm_pack":
            return True, ""
        return False, "角色仅可读取项目进展简报包（pm_pack）"

    if name == "hakoniwa_pulse":
        if "life_state_read" in capabilities:
            return True, ""
        return False, "角色未获生活状态只读授权"

    if name == "hakoniwa_nijika_music":
        op = str(args.get("op") or "status").strip().lower()
        if "life_state_read" in capabilities and op in ("status", "recent", "search"):
            return True, ""
        return False, "角色仅可只读查看近期听歌状态"

    if name == "hakoniwa_nijika_recall":
        if "shared_memory_read" not in capabilities:
            return False, "角色未获共享记忆检索授权"
        raw_doms = args.get("domains")
        if raw_doms is None:
            return False, "角色调用 recall 必须显式指定已授权共享域（projects/nenrin）"
        doms = {str(d).strip().lower() for d in (raw_doms if isinstance(raw_doms, list) else [raw_doms]) if str(d).strip()}
        if not doms or not doms.issubset(_PUBLIC_RECALL_DOMAINS):
            return False, "角色禁止检索封存私密域（仅允许 projects/nenrin）"
        return True, ""

    if name == "hakoniwa_nijika_t3":
        op = str(args.get("op") or "").strip().lower()
        if op in ("overview", "read", "search") and ("projects_read" in capabilities or "task_delegate" in capabilities):
            return True, ""
        if op in ("start", "send", "propose") and "task_delegate" in capabilities:
            return True, ""
        return False, f"角色未获工坊操作 {op or 'unknown'} 的授权（审批卡必须由用户本人确认）"

    if name == "hakoniwa_subconscious":
        if "task_delegate" in capabilities:
            return True, ""
        return False, "角色未获后台任务委派授权"

    if name == "hakoniwa_nijika_action":
        op = str(args.get("op") or "").strip().lower()
        if "task_delegate" in capabilities and op in ("suggest", "inquire"):
            raw_act = args.get("action")
            if isinstance(raw_act, str) and raw_act.strip().startswith("{"):
                try:
                    raw_act = json.loads(raw_act)
                except ValueError:
                    raw_act = None
            act_type = str(raw_act.get("type") or "").strip().lower() if isinstance(raw_act, dict) else ""
            if act_type == "close_nexts":
                return False, "角色回合禁止通过 close_nexts 绕过审批卡直接结案写年轮"
            return True, ""
        return False, "敏感修改与外部动作必须通过 suggest/inquire 提交本人审批，禁止角色直接落库或自批"

    return False, f"工具 {name} 不在角色授权交集内"


async def resolve_mcp_persona_turn(
    conn: asyncpg.Connection,
    settings: Any,
    turn_meta: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """实时从数据库解析当前 MCP 调用所属的角色回合与最新权限交集。虹夏主回合返回 None。"""
    meta = turn_meta or {}
    tid = meta.get("task_id")
    rid = meta.get("run_id")
    lane = str(meta.get("lane") or "").strip().lower()

    inbox = None
    if isinstance(tid, int) and tid > 0:
        inbox = await conn.fetchrow(
            "SELECT id, sender, job, run_id, persona_id, origin_thread_id, payload, bridge_status FROM nijika_inbox WHERE id=$1",
            tid,
        )
    elif isinstance(rid, int) and rid > 0:
        inbox = await conn.fetchrow(
            "SELECT id, sender, job, run_id, persona_id, origin_thread_id, payload, bridge_status FROM nijika_inbox WHERE run_id=$1 ORDER BY id DESC LIMIT 1",
            rid,
        )
    elif lane in ("bg", "subconscious"):
        bg_rows = await conn.fetch(
            """SELECT id, sender, job, run_id, persona_id, origin_thread_id, payload, bridge_status
               FROM nijika_inbox WHERE bridge_status='claimed' AND task_kind <> 'user_chat'
               ORDER BY claimed_at DESC NULLS LAST, id DESC"""
        )
        non_primary_bg = [r for r in bg_rows if str(r["persona_id"] or PRIMARY_PERSONA_ID) != PRIMARY_PERSONA_ID]
        if len(bg_rows) == 1:
            inbox = bg_rows[0]
        elif len(bg_rows) > 1 and non_primary_bg:
            return {
                "persona_id": str(non_primary_bg[0]["persona_id"]),
                "active": False,
                "capabilities": frozenset(),
                "reason": "多后台回合并发且缺少显式 task_id，拒绝模糊授权",
            }
    else:
        busy_row = await conn.fetchrow(
            """SELECT i.id, i.sender, i.job, i.run_id, i.persona_id, i.origin_thread_id, i.payload, i.bridge_status
               FROM nijika_inbox i WHERE i.bridge_status='claimed'
               AND i.id=(SELECT busy_task_id FROM nijika_bridge_state WHERE id=1)"""
        )
        if busy_row is not None:
            inbox = busy_row
        else:
            role_rows = await conn.fetch(
                """SELECT id, sender, job, run_id, persona_id, origin_thread_id, payload, bridge_status
                   FROM nijika_inbox WHERE bridge_status='claimed' AND COALESCE(persona_id, 'nijika') <> 'nijika'
                   ORDER BY claimed_at DESC NULLS LAST, id DESC"""
            )
            if len(role_rows) == 1:
                inbox = role_rows[0]
            elif len(role_rows) > 1:
                return {
                    "persona_id": str(role_rows[0]["persona_id"]),
                    "active": False,
                    "capabilities": frozenset(),
                    "reason": "多角色回合并发且缺少显式 task_id，拒绝模糊授权",
                }

    persona_id = PRIMARY_PERSONA_ID
    chat_tid: int | None = None
    payload_ctx: dict[str, Any] = {}
    if inbox is not None:
        raw_p = inbox["payload"]
        p_dict = raw_p if isinstance(raw_p, dict) else (json.loads(raw_p) if isinstance(raw_p, str) and raw_p.strip() else {})
        payload_ctx = p_dict.get("context") if isinstance(p_dict.get("context"), dict) else p_dict
        persona_id = str(inbox["persona_id"] or payload_ctx.get("persona_id") or PRIMARY_PERSONA_ID).strip() or PRIMARY_PERSONA_ID
        raw_ct = inbox["origin_thread_id"] or payload_ctx.get("origin_thread_id") or payload_ctx.get("chat_thread_id") or payload_ctx.get("tell_thread")
        if isinstance(raw_ct, int) or (isinstance(raw_ct, str) and raw_ct.isdigit()):
            chat_tid = int(raw_ct)

    if persona_id == PRIMARY_PERSONA_ID and isinstance(rid, int) and rid > 0:
        r_row = await conn.fetchrow("SELECT persona_id, origin_thread_id FROM butler_runs WHERE id=$1", rid)
        if r_row is not None:
            if str(r_row["persona_id"] or PRIMARY_PERSONA_ID) != PRIMARY_PERSONA_ID:
                persona_id = str(r_row["persona_id"])
            if chat_tid is None and r_row["origin_thread_id"] is not None:
                chat_tid = int(r_row["origin_thread_id"])

    if persona_id == PRIMARY_PERSONA_ID and chat_tid is not None:
        mapped = await conn.fetchval("SELECT id FROM persona_cards WHERE thread_id=$1", chat_tid)
        if mapped:
            persona_id = str(mapped)

    if persona_id == PRIMARY_PERSONA_ID:
        return None

    if inbox is not None and str(inbox["bridge_status"] or "") != "claimed":
        return {"persona_id": persona_id, "active": False, "capabilities": frozenset(), "reason": "角色桥接回合已结束或取消"}

    card_row = await conn.fetchrow(
        "SELECT id, status, thread_id, granted_capabilities, card_version FROM persona_cards WHERE id=$1",
        persona_id,
    )
    preview_on = bool(getattr(settings, "persona_preview_enabled", False))
    if card_row is None or not preview_on or str(card_row["status"]) != "active":
        return {
            "persona_id": persona_id,
            "active": False,
            "capabilities": frozenset(),
            "reason": "角色当前已停用、已卸载或未开放运行",
        }

    wake = payload_ctx.get("wake") if isinstance(payload_ctx.get("wake"), dict) else {}
    trusted = wake.get("trusted_input") is not False
    allow_shared = not any(payload_ctx.get(k) for k in ("scope", "chat_scope", "sensitive", "no_observe"))
    raw_sc = payload_ctx.get("_caller_scopes")
    caller_sc = set(raw_sc) if isinstance(raw_sc, list) else None
    caps = compute_effective_capabilities(
        card_row["granted_capabilities"],
        card_id=persona_id,
        clock_card_id=str(getattr(settings, "persona_clock_card_id", "") or ""),
        allow_shared=allow_shared,
        trusted_turn=trusted,
        caller_scopes=caller_sc,
    )
    return {
        "persona_id": persona_id,
        "thread_id": int(card_row["thread_id"]) if card_row["thread_id"] is not None else chat_tid,
        "active": True,
        "capabilities": frozenset(caps),
        "card_version": int(card_row["card_version"] or 1),
    }


def narrow_persona_principal(who: Principal) -> Principal:
    """外部角色回合的基础资源作用域一律收窄为只读交集（剥离 sealed/write/mail/nijika，且绝不向无 read 调用方赋权）。"""
    allowed = frozenset({"read"}) if (set(who.scopes) & {"read", "sealed"}) else frozenset()
    return Principal(who.kind, who.name, allowed, who.via)


async def resolve_attribution_for_thread(
    conn: asyncpg.Connection,
    *,
    chat_thread_id: int | None = None,
    origin_run_id: int | None = None,
    explicit_persona_id: str | None = None,
    explicit_message_id: int | None = None,
) -> dict[str, Any]:
    """解析一次聊天或异步委派的发起角色、原会话与原请求消息归属。"""
    persona_id = str(explicit_persona_id or "").strip()
    origin_tid = int(chat_thread_id) if isinstance(chat_thread_id, int) and chat_thread_id > 0 else None
    origin_rid = int(origin_run_id) if isinstance(origin_run_id, int) and origin_run_id > 0 else None
    origin_mid = int(explicit_message_id) if isinstance(explicit_message_id, int) and explicit_message_id > 0 else None

    if origin_rid is not None and (not persona_id or origin_tid is None or origin_mid is None):
        r = await conn.fetchrow(
            "SELECT persona_id, origin_thread_id, origin_message_id FROM butler_runs WHERE id=$1",
            origin_rid,
        )
        if r is not None:
            if not persona_id and r["persona_id"]:
                persona_id = str(r["persona_id"])
            if origin_tid is None and r["origin_thread_id"] is not None:
                origin_tid = int(r["origin_thread_id"])
            if origin_mid is None and r["origin_message_id"] is not None:
                origin_mid = int(r["origin_message_id"])

    if origin_tid is not None and (not persona_id or persona_id == PRIMARY_PERSONA_ID):
        pid = await conn.fetchval("SELECT id FROM persona_cards WHERE thread_id=$1", origin_tid)
        if pid:
            persona_id = str(pid)

    if origin_mid is None and origin_tid is not None:
        uid = await conn.fetchval(
            "SELECT id FROM chat_messages WHERE thread_id=$1 AND role='user' AND author = '' ORDER BY id DESC LIMIT 1",
            origin_tid,
        )
        if uid is None:
            # Phase B (P0-01): 合法本人任务次对话首轮由 system:task_handoff 交接，保留原 author 语义但正确回溯 origin_message_id
            uid = await conn.fetchval(
                """SELECT m.id FROM chat_messages m
                   JOIN chat_threads t ON t.id = m.thread_id
                   WHERE m.thread_id=$1 AND m.role='user' AND m.author='system:task_handoff'
                     AND t.thread_kind='task' AND t.task_source='user'
                     AND t.task_execution_identity='owner_task'
                   ORDER BY m.id DESC LIMIT 1""",
                origin_tid,
            )
        if uid is not None:
            origin_mid = int(uid)

    return {
        "persona_id": persona_id or PRIMARY_PERSONA_ID,
        "origin_thread_id": origin_tid,
        "origin_run_id": origin_rid,
        "origin_message_id": origin_mid,
    }


def canonical_callback_key(key: Any) -> str:
    """将任意回叫投递键规范化为跨角色（虹夏与全部次角色）统一的底层事件键（<=160 字符）。"""
    clean = str(key or "").strip()
    if not clean:
        return ""
    if clean.startswith("pdel:"):
        parts = clean.split(":", 2)
        if len(parts) == 3 and parts[2].strip():
            clean = parts[2].strip()
    return clean[:160]


def make_delivery_key(
    *,
    persona_id: str,
    task_id: int | None = None,
    explicit_key: str = "",
    sender: str = "",
    job: str = "",
    origin_run_id: int | None = None,
) -> str:
    """生成跨角色全局唯一的稳定幂等回叫投递键，确保重试、恢复与跨角色竞争下严格恰好一次落盘。"""
    clean = canonical_callback_key(explicit_key)
    if clean:
        return clean
    if task_id is not None:
        return f"cb:task:{int(task_id)}"[:160]
    raw = f"{sender}:{job}:{origin_run_id or 0}:{persona_id}"
    return "cb:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _build_persona_callback_parts(
    body_text: str,
    extra_parts: list[dict[str, Any]] | None = None,
    reply_to: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    msg_parts: list[dict[str, Any]] = [{"type": "text", "text": body_text[:64000]}]
    if extra_parts:
        msg_parts.extend(
            {k: v for k, v in p.items() if k != "value"}
            for p in extra_parts
            if isinstance(p, dict) and p.get("type")
        )
    skip_pages = {str(p.get("page")) for p in msg_parts if p.get("type") == "goto" and p.get("page")}
    msg_parts.extend(
        agent_ui.page_mentions(
            body_text[:64000],
            skip_pages,
            has_open_approval=agent_ui.has_open_inline_approval(msg_parts),
        )
    )
    if reply_to:
        msg_parts.append(reply_to)
    return msg_parts


async def _persona_reply_to_part(
    conn: asyncpg.Connection,
    sealer: Sealer,
    thread_id: int,
    *,
    origin_message_id: int | None = None,
    origin_run_id: int | None = None,
) -> dict[str, Any] | None:
    """当用户在委派任务发出后又继续发了新消息时，回叫自动附带指向原始用户请求的 reply_to 引用。"""
    said = None
    if origin_message_id is not None:
        said = await conn.fetchrow(
            "SELECT id, parts FROM chat_messages WHERE id=$1 AND thread_id=$2 AND role='user'",
            origin_message_id, thread_id,
        )
    if said is None and origin_run_id is not None:
        said = await conn.fetchrow(
            """SELECT u.id, u.parts FROM chat_messages a JOIN chat_messages u ON u.id=a.parent_id
               WHERE a.thread_id=$1 AND a.run_id=$2 AND u.role='user' ORDER BY a.id LIMIT 1""",
            thread_id, origin_run_id,
        )
    if said is None:
        return None
    moved_on = await conn.fetchval(
        "SELECT 1 FROM chat_messages WHERE thread_id=$1 AND role='user' AND id>$2 LIMIT 1",
        thread_id, int(said["id"]),
    )
    if not moved_on:
        return None
    raw_parts = json.loads(sealer.open(said["parts"]) or "[]") if said["parts"] else []
    quote = " ".join(
        str(p.get("text") or "").strip() for p in raw_parts if isinstance(p, dict) and p.get("type") == "text"
    ).strip()
    one_line = " ".join(quote.split())[:60] or "刚才那件事"
    return {"type": "reply_to", "message_id": int(said["id"]), "text": one_line}


async def guard_primary_callback_once(conn: asyncpg.Connection, delivery_key: str | None) -> bool:
    """主会话（虹夏）投递后台回叫前的跨角色全局单次锁：若同一规范事件键已被次角色或主会话处理，返回 False 阻断双投。"""
    dkey = canonical_callback_key(delivery_key)
    if not dkey:
        return True
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"hk_cb:{dkey}")
    in_persona = await conn.fetchval(
        "SELECT 1 FROM persona_callback_receipts WHERE delivery_key=$1", dkey,
    )
    if in_persona:
        return False
    in_primary = await conn.fetchval(
        "SELECT 1 FROM her_reach_log WHERE delivery_key=$1 AND held=''", dkey,
    )
    if in_primary:
        return False
    return True


async def deliver_persona_callback(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    persona_id: str,
    delivery_key: str,
    text: str,
    origin_thread_id: int | None = None,
    origin_run_id: int | None = None,
    origin_message_id: int | None = None,
    run_id: int | None = None,
    task_id: int | None = None,
    exec_ref: str = "",
    extra_parts: list[dict[str, Any]] | None = None,
    is_silent: bool = False,
) -> dict[str, Any]:
    """在调用方事务内执行角色回叫恰好一次投递（含跨角色虹夏↔次角色A↔次角色B互斥防双投，以及停用暂存/迟到归档）。绝不回落至虹夏主线程。"""
    dkey = canonical_callback_key(delivery_key)
    if not dkey:
        raise ValueError("persona callback 缺少 delivery_key")

    await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"hk_cb:{dkey}")
    existing = await conn.fetchrow(
        "SELECT delivery_key, persona_id, status, origin_thread_id, message_id FROM persona_callback_receipts WHERE delivery_key=$1 FOR UPDATE",
        dkey,
    )
    if existing is not None:
        same_persona = str(existing["persona_id"] or "") == str(persona_id or "")
        return {
            "already_recorded": True,
            "cross_persona_blocked": not same_persona,
            "status": str(existing["status"]) if same_persona else "delivered_by_other_persona",
            "delivery_key": dkey,
            "thread_id": int(existing["origin_thread_id"]) if existing["origin_thread_id"] is not None else None,
            "message_id": int(existing["message_id"]) if existing["message_id"] is not None else None,
        }
    primary_done = await conn.fetchrow(
        "SELECT message_id FROM her_reach_log WHERE delivery_key=$1 AND held='' LIMIT 1",
        dkey,
    )
    if primary_done is not None:
        return {
            "already_recorded": True,
            "cross_persona_blocked": True,
            "status": "delivered_by_primary",
            "delivery_key": dkey,
            "thread_id": None,
            "message_id": int(primary_done["message_id"]) if primary_done["message_id"] is not None else None,
        }

    card_row = await conn.fetchrow(
        "SELECT id, status, thread_id FROM persona_cards WHERE id=$1 FOR UPDATE",
        persona_id,
    )
    eff_tid = int(origin_thread_id) if origin_thread_id is not None else (
        int(card_row["thread_id"]) if (card_row is not None and card_row["thread_id"] is not None) else None
    )
    clean_text = (text or "").strip()[:64000]
    clean_extra = [
        {k: v for k, v in p.items() if k != "value"}
        for p in (extra_parts or [])
        if isinstance(p, dict) and p.get("type")
    ]
    sealed_payload = sealer.seal(json.dumps({"text": clean_text, "extra_parts": clean_extra}, ensure_ascii=False)) if (clean_text or clean_extra) else ""

    if is_silent or not clean_text:
        await conn.execute(
            """INSERT INTO persona_callback_receipts(
                   delivery_key, persona_id, origin_thread_id, origin_run_id, origin_message_id, task_id, exec_ref, status, payload_sealed
               ) VALUES ($1,$2,$3,$4,$5,$6,$7,'silent','')
               ON CONFLICT (delivery_key) DO NOTHING""",
            dkey, persona_id, eff_tid, origin_run_id, origin_message_id, task_id, exec_ref[:160],
        )
        return {"already_recorded": False, "status": "silent", "delivery_key": dkey, "thread_id": eff_tid, "message_id": None}

    card_status = str(card_row["status"]) if card_row is not None else "archived"
    if card_status == "paused":
        await conn.execute(
            """INSERT INTO persona_callback_receipts(
                   delivery_key, persona_id, origin_thread_id, origin_run_id, origin_message_id, task_id, exec_ref, status, payload_sealed
               ) VALUES ($1,$2,$3,$4,$5,$6,$7,'held_paused',$8)
               ON CONFLICT (delivery_key) DO NOTHING""",
            dkey, persona_id, eff_tid, origin_run_id, origin_message_id, task_id, exec_ref[:160], sealed_payload,
        )
        return {"already_recorded": False, "status": "held_paused", "delivery_key": dkey, "thread_id": eff_tid, "message_id": None}

    # 已卸载或会话不存在/不匹配时归入迟到归档收据，绝不写入孤儿消息或落回虹夏线程
    valid_tid = (
        card_row is not None
        and card_status == "active"
        and eff_tid is not None
        and card_row["thread_id"] is not None
        and int(card_row["thread_id"]) == eff_tid
        and bool(await conn.fetchval("SELECT 1 FROM chat_threads WHERE id=$1 AND NOT archived", eff_tid))
    )
    if not valid_tid:
        await conn.execute(
            """INSERT INTO persona_callback_receipts(
                   delivery_key, persona_id, origin_thread_id, origin_run_id, origin_message_id, task_id, exec_ref, status, payload_sealed
               ) VALUES ($1,$2,$3,$4,$5,$6,$7,'archived_late',$8)
               ON CONFLICT (delivery_key) DO NOTHING""",
            dkey, persona_id, eff_tid, origin_run_id, origin_message_id, task_id, exec_ref[:160], sealed_payload,
        )
        return {"already_recorded": False, "status": "archived_late", "delivery_key": dkey, "thread_id": eff_tid, "message_id": None}

    assert eff_tid is not None
    await conn.execute("SELECT 1 FROM chat_threads WHERE id=$1 FOR UPDATE", eff_tid)
    parent = await conn.fetchval("SELECT id FROM chat_messages WHERE thread_id=$1 ORDER BY id DESC LIMIT 1", eff_tid)
    reply_to = await _persona_reply_to_part(
        conn, sealer, eff_tid, origin_message_id=origin_message_id, origin_run_id=origin_run_id,
    )
    msg_parts = _build_persona_callback_parts(clean_text, clean_extra, reply_to)
    sealed_parts = sealer.seal(json.dumps(msg_parts, ensure_ascii=False))
    mid = await conn.fetchval(
        """INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, run_id, finished_at)
           VALUES ($1, $2, 'assistant', $3, $4, 'done', $5, now()) RETURNING id""",
        eff_tid, parent, persona_id, sealed_parts, run_id,
    )
    await conn.execute(
        "UPDATE chat_threads SET updated_at=now(), unread_at=now(), archived=false WHERE id=$1",
        eff_tid,
    )
    await conn.execute(
        """INSERT INTO persona_callback_receipts(
               delivery_key, persona_id, origin_thread_id, origin_run_id, origin_message_id, task_id, exec_ref, status, message_id, payload_sealed
           ) VALUES ($1,$2,$3,$4,$5,$6,$7,'delivered',$8,'')
           ON CONFLICT (delivery_key) DO NOTHING""",
        dkey, persona_id, eff_tid, origin_run_id, origin_message_id, task_id, exec_ref[:160], int(mid),
    )
    first = " ".join(clean_text.splitlines()[0].split())[:120] if clean_text else ""
    return {
        "already_recorded": False,
        "status": "delivered",
        "delivery_key": dkey,
        "thread_id": eff_tid,
        "message_id": int(mid),
        "first": first,
    }


async def release_paused_callbacks(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    persona_id: str,
    thread_id: int,
) -> list[int]:
    """角色从停用态恢复为启用态时，在同一事务内按序补投停用期间暂存的回叫结果。"""
    held = await conn.fetch(
        """SELECT delivery_key, origin_run_id, origin_message_id, payload_sealed
           FROM persona_callback_receipts
           WHERE persona_id=$1 AND status='held_paused'
           ORDER BY created_at ASC, delivery_key ASC
           FOR UPDATE""",
        persona_id,
    )
    if not held:
        return []
    await conn.execute("SELECT 1 FROM chat_threads WHERE id=$1 FOR UPDATE", thread_id)
    delivered_ids: list[int] = []
    for row in held:
        raw_p = json.loads(sealer.open(row["payload_sealed"]) or "{}") if row["payload_sealed"] else {}
        text = str(raw_p.get("text") or "").strip()
        extra_parts = raw_p.get("extra_parts") if isinstance(raw_p.get("extra_parts"), list) else []
        if not text:
            await conn.execute(
                "UPDATE persona_callback_receipts SET status='silent', payload_sealed='', updated_at=now() WHERE delivery_key=$1",
                row["delivery_key"],
            )
            continue
        parent = await conn.fetchval("SELECT id FROM chat_messages WHERE thread_id=$1 ORDER BY id DESC LIMIT 1", thread_id)
        reply_to = await _persona_reply_to_part(
            conn, sealer, thread_id, origin_message_id=row["origin_message_id"], origin_run_id=row["origin_run_id"],
        )
        msg_parts = _build_persona_callback_parts(text, extra_parts, reply_to)
        mid = await conn.fetchval(
            """INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, finished_at)
               VALUES ($1, $2, 'assistant', $3, $4, 'done', now()) RETURNING id""",
            thread_id, parent, persona_id, sealer.seal(json.dumps(msg_parts, ensure_ascii=False)),
        )
        await conn.execute(
            """UPDATE persona_callback_receipts
               SET status='delivered', origin_thread_id=$2, message_id=$3, payload_sealed='', updated_at=now()
               WHERE delivery_key=$1""",
            row["delivery_key"], thread_id, int(mid),
        )
        delivered_ids.append(int(mid))
    if delivered_ids:
        await conn.execute("UPDATE chat_threads SET updated_at=now(), unread_at=now(), archived=false WHERE id=$1", thread_id)
    return delivered_ids


COGNITIVE_PROFILE_FIELDS: dict[str, int] = {
    "attention_focus": 400,
    "judgment_style": 400,
    "perspective_lens": 400,
    "expression_structure": 400,
    "disagreement_posture": 400,
    "relationship_stance": 400,
}


def extract_cognitive_profile(raw_data: dict[str, Any]) -> dict[str, str]:
    """从 V2/V3 角色卡 extensions.hakoniwa_persona 提取纯认知姿态描述（严禁夹带权限/工具/系统越权字段）。"""
    ext = raw_data.get("extensions")
    if not isinstance(ext, dict):
        return {}
    hp = ext.get("hakoniwa_persona")
    if not isinstance(hp, dict):
        return {}
    out: dict[str, str] = {}
    for field, limit in COGNITIVE_PROFILE_FIELDS.items():
        val = hp.get(field, "")
        if isinstance(val, str) and val.strip():
            if len(val) > limit:
                raise ValueError(f"角色认知维度 {field} 超过长度上限")
            out[field] = val.strip()
    return out


PERSONA_NO_TOOLS_BOUNDARY_NOTE = (
    "本回合未接终端或外部工具，未知状态或当前时刻直说未查/不知道，绝不编造或输出工具调用代码。"
)
ROLE_SCOPE_GUARD = (
    "严守角色自身身份与已授权范围，绝不切换成通用运维或开发助手去代改配置、写补丁或接管生产变更。"
)


def build_persona_system_prompt(
    persona_card: dict[str, Any],
    *,
    capabilities: list[str] | tuple[str, ...] = (),
    turn_mode: str = "chat",
) -> str:
    """将角色设定编译为深层认知与关系运作准则，根治多轮长对话向通用客服腔同质化（绝不堆砌口癖或固定句式模板）。"""
    name = str(persona_card.get("name") or "角色").strip()
    desc = str(persona_card.get("description") or "").strip()
    personality = str(persona_card.get("personality") or "").strip()
    scenario = str(persona_card.get("scenario") or "").strip()
    cog = persona_card.get("cognitive_profile") if isinstance(persona_card.get("cognitive_profile"), dict) else {}

    lines = [
        f"你是「{name}」，正在属于你与用户的独立对话空间中交流。你拥有独立的观察视角与这段对话里累积的共同经历，不共享其他角色的私人记忆。",
        "",
        "【人物内核与处境】",
        f"- 角色介绍：{desc}",
    ]
    if personality:
        lines.append(f"- 性格特质：{personality}")
    if scenario:
        lines.append(f"- 相处情境：{scenario}")

    lines.extend([
        "",
        "【长会话认知与互动准则（保持一贯思考方式，禁止退化为通用AI助手）】",
        f"- 注意力倾向：{cog.get('attention_focus') or '优先捕捉与你自身关切、审美品味和情境直接相关的具体细节，不面面俱到地罗列百科清单。'}",
        f"- 判断方式：{cog.get('judgment_style') or '依据你自己的价值排序给出有取舍的真实判断，说清你在意什么、舍弃什么，不做两边讨好的折中和稀泥。'}",
        f"- 思考视角：{cog.get('perspective_lens') or '始终站在你本人的生活经验与专业直觉里看问题，不切换成居高临下的咨询师或说明书口吻。'}",
        f"- 表达组织：{cog.get('expression_structure') or '按自然交谈的呼吸感推进，说到重点即止；严禁机械分点模板、严禁每轮末尾强行反问、严禁刻意堆砌口头禅或语气词刷存在感。'}",
        f"- 分歧处理：{cog.get('disagreement_posture') or '当用户的前提自相矛盾或你并不认同时，平静直接地指出分歧与理由，不无原则迎合，也不说教。'}",
        f"- 关系连续性：{cog.get('relationship_stance') or '只引用你们在这段独立对话中真实聊过的事与明确授权的共享事实；不确定或未获授权的私事坦诚说不知道，绝不臆造。'}",
        f"- 身份边界：{ROLE_SCOPE_GUARD}",
    ])
    cap_labels = [CAPABILITY_CATALOG[c]["label"] for c in (capabilities or ()) if c in CAPABILITY_CATALOG]
    if cap_labels:
        lines.append(f"\n【当前服务端已授权能力】{'、'.join(cap_labels)}。需要写入或外部变更时，只可提交待用户本人确认的建议卡，绝不越权直接改动。")
    else:
        lines.append(f"\n【当前能力边界】{PERSONA_NO_TOOLS_BOUNDARY_NOTE}")
    if turn_mode == "callback":
        lines.append("\n【后台回执播报】这是你刚才替用户跟进/查办事项的最新回执。请保持你一贯的判断视角与说话分寸简明转达关键结论；若确无打扰必要，仅回复「（不打扰）」。")
    return "\n".join(lines)


async def cancel_pending_persona_turns(
    conn: asyncpg.Connection,
    persona_id: str,
    reason: str,
    *,
    archive_thread: bool = False,
) -> list[int]:
    """在单事务内清理角色停用/卸载时仍排队的未执行回合；在途外部工坊/派单保留归属以便迟到回叫安全落入收据表。"""
    cancelled_tasks = [
        int(r["id"])
        for r in await conn.fetch(
            """UPDATE nijika_inbox
               SET bridge_status='cancelled', error=$2, replied_at=now()
               WHERE persona_id=$1 AND bridge_status='pending'
               RETURNING id""",
            persona_id, reason[:200],
        )
    ]
    cancelled_runs = [
        int(r["id"])
        for r in await conn.fetch(
            """UPDATE butler_runs
               SET cancel_requested=true,
                   status=CASE WHEN NOT EXISTS (
                       SELECT 1 FROM nijika_inbox i WHERE i.run_id=butler_runs.id AND i.bridge_status='claimed'
                   ) THEN 'cancelled' ELSE status END,
                   error=CASE WHEN status='running' THEN $2 ELSE error END,
                   finished_at=CASE WHEN NOT EXISTS (
                       SELECT 1 FROM nijika_inbox i WHERE i.run_id=butler_runs.id AND i.bridge_status='claimed'
                   ) THEN coalesce(finished_at, now()) ELSE finished_at END
               WHERE persona_id=$1 AND status='running'
               RETURNING id, status""",
            persona_id, reason[:200],
        )
        if str(r["status"]) == "cancelled"
    ]
    if archive_thread:
        await conn.execute(
            """UPDATE chat_threads SET archived=true, unread_at=NULL, updated_at=now()
               WHERE id IN (SELECT thread_id FROM persona_cards WHERE id=$1 AND thread_id IS NOT NULL)""",
            persona_id,
        )
        await conn.execute(
            """UPDATE chat_messages SET status='stopped', error=$2, finished_at=coalesce(finished_at, now())
               WHERE status='streaming' AND thread_id IN (SELECT thread_id FROM persona_cards WHERE id=$1 AND thread_id IS NOT NULL)""",
            persona_id, reason[:200],
        )
    return cancelled_tasks, cancelled_runs


def _shared_ref(row: Any) -> str:
    return f"portrait:{row['id']}:" + hashlib.sha256(row["text"].encode()).hexdigest()[:24]


async def shared_facts_for_persona(
    conn: Any, sealer: Sealer, query: str, *, versioned: bool = True, settings: Any = None,
) -> list[dict[str, str]]:
    if await context_builder.get_mode(conn) != "inject":
        return []
    use_v2 = cognition_retrieval.retrieval_v2_enabled(settings)
    items, _ = await cognition_retrieval.retrieve_turn_portraits(
        conn, sealer, query, settings=settings, require_shared=True, versioned_ref=versioned,
        strategy_override=None if use_v2 else "lexical_legacy",
        auto_sync=use_v2,
    )
    return [{"ref": it["ref"], "text": it["excerpt"]} for it in items]


async def invalid_shared_refs_for_thread(conn: Any, tid: int, *, allowed: bool) -> list[str]:
    prior = await conn.fetch(
        """SELECT DISTINCT r.ref FROM nijika_inbox i
           CROSS JOIN LATERAL jsonb_array_elements_text(i.payload->'portrait_refs') r(ref)
           WHERE i.task_kind='user_chat' AND i.bridge_status='done'
             AND i.payload->'context'->>'chat_thread_id'=$1""",
        str(tid),
    )
    refs = {r["ref"] for r in prior}
    if not refs or not allowed or await context_builder.get_mode(conn) != "inject":
        return sorted(refs)
    ids = [int(ref.split(":")[1]) for ref in refs if ref.startswith("portrait:") and ref.split(":")[1].isdigit()]
    rows = await conn.fetch(
        """SELECT id, text, facet, status, seen_at FROM portrait_items
           WHERE id=ANY($1::bigint[]) AND status='confirmed' AND share
             AND facet=ANY($2::text[])""",
        ids, list(portrait.SHARE_SLOTS),
    )
    valid = {_shared_ref(r) for r in rows if not portrait._is_expired_row(r, clock.today())}
    return sorted(refs - valid)


def _fallback_callback_summary(task: dict[str, Any], ctx: dict[str, Any]) -> str:
    fb = str(ctx.get("fallback_text") or "").strip()
    if fb:
        return fb
    env_meta = ctx.get("envelope") if isinstance(ctx.get("envelope"), dict) else None
    if env_meta is not None:
        proj = str(env_meta.get("project") or "工坊")
        title = str(env_meta.get("title") or "任务")
        st_zh = str(env_meta.get("status_zh") or "已更新")
        body = str(env_meta.get("excerpt") or env_meta.get("summary") or "").strip()[:600]
        return f"【{proj} · {title}】{st_zh}" + (f"：{body}" if body else "")
    raw = str(task.get("prompt") or "").strip()
    return raw.splitlines()[0][:240] if raw else ""


async def restore_persona_claim(
    conn: Any,
    sealer: Any,
    settings: Any,
    task: dict[str, Any],
    *,
    allow_private: bool,
    allow_shared: bool,
) -> Any:
    """认领桥接任务时判定并装配角色运行时上下文：
    - 返回 False：虹夏主通道任务；
    - 返回 None：被拦截或已由停用/归档收据直接吸收的角色任务；
    - 返回 dict：装配好严格权限交集与认知提示词的角色回合。
    """
    raw_ctx = dict(task.get("context") or {})
    tid = raw_ctx.get("chat_thread_id")
    if type(tid) is not int and type(raw_ctx.get("tell_thread")) is int:
        tid = raw_ctx["tell_thread"]

    inbox_meta = await conn.fetchrow(
        "SELECT persona_id, origin_thread_id, origin_run_id, origin_message_id, delivery_key, sender FROM nijika_inbox WHERE id=$1",
        int(task["task_id"]),
    )
    persona_id = PRIMARY_PERSONA_ID
    if inbox_meta is not None:
        if inbox_meta["persona_id"] and str(inbox_meta["persona_id"]) != PRIMARY_PERSONA_ID:
            persona_id = str(inbox_meta["persona_id"])
        if type(tid) is not int and inbox_meta["origin_thread_id"] is not None:
            tid = int(inbox_meta["origin_thread_id"])

    card_row = None
    if persona_id != PRIMARY_PERSONA_ID:
        card_row = await conn.fetchrow("SELECT * FROM persona_cards WHERE id=$1", persona_id)
    elif type(tid) is int:
        card_row = await conn.fetchrow("SELECT * FROM persona_cards WHERE thread_id=$1", tid)
        if card_row is not None:
            persona_id = str(card_row["id"])

    if card_row is None and persona_id == PRIMARY_PERSONA_ID:
        return False

    kind = str(task.get("kind") or "")
    job = str(task.get("job") or "")
    is_callback = kind in ("agent_note", "hand_callback") and job in (
        "subconscious", "t3_watch_update", "t3_watch_stall", "hands", "verify",
    )
    preview_on = bool(getattr(settings, "persona_preview_enabled", False))
    active_ok = (
        sealer is not None
        and allow_private
        and preview_on
        and card_row is not None
        and str(card_row["status"]) == "active"
    )

    if not active_ok:
        if is_callback and sealer is not None and persona_id != PRIMARY_PERSONA_ID:
            dkey = (
                str((inbox_meta["delivery_key"] if inbox_meta else "") or raw_ctx.get("delivery_key") or raw_ctx.get("dedup_key") or "")
                or make_delivery_key(persona_id=persona_id, task_id=int(task["task_id"]), sender=str(inbox_meta["sender"] if inbox_meta else ""), job=job)
            )
            summary_txt = _fallback_callback_summary(task, raw_ctx)
            extra_p = raw_ctx.get("extra_parts") if isinstance(raw_ctx.get("extra_parts"), list) else None
            async with conn.transaction():
                await deliver_persona_callback(
                    conn, sealer,
                    persona_id=persona_id,
                    delivery_key=dkey,
                    text=summary_txt,
                    origin_thread_id=tid if type(tid) is int else None,
                    origin_run_id=(int(inbox_meta["origin_run_id"]) if inbox_meta and inbox_meta["origin_run_id"] is not None else None),
                    origin_message_id=(int(inbox_meta["origin_message_id"]) if inbox_meta and inbox_meta["origin_message_id"] is not None else None),
                    task_id=int(task["task_id"]),
                    exec_ref=job,
                    extra_parts=extra_p,
                    is_silent=not bool(summary_txt),
                )
                await conn.execute(
                    "UPDATE nijika_inbox SET bridge_status='done', replied_at=now(), error='角色非活跃态，回执已转入收据账本' WHERE id=$1 AND bridge_status IN ('pending', 'claimed')",
                    int(task["task_id"]),
                )
            notify_persona_tasks_done([int(task["task_id"])])
            return "settled"
        return None

    assert card_row is not None
    eff_tid = int(card_row["thread_id"]) if card_row["thread_id"] is not None else (tid if type(tid) is int else None)
    if eff_tid is None:
        await conn.execute("UPDATE nijika_inbox SET bridge_status='cancelled', replied_at=now(), error='角色会话未挂载' WHERE id=$1 AND bridge_status IN ('pending', 'claimed')", int(task["task_id"]))
        return None

    history_state = await conn.fetchrow(
        """SELECT t.archived, EXISTS(SELECT 1 FROM chat_messages m
           WHERE m.thread_id=t.id AND m.role='assistant' AND m.status='done') AS has_history
           FROM chat_threads t WHERE t.id=$1""",
        eff_tid,
    )
    if history_state is None or history_state["archived"]:
        await conn.execute("UPDATE nijika_inbox SET bridge_status='cancelled', replied_at=now(), error='角色会话已归档' WHERE id=$1 AND bridge_status IN ('pending', 'claimed')", int(task["task_id"]))
        return None

    if kind == "user_chat":
        if task.get("user_source") != "owner" or "user_text_length" not in task:
            await conn.execute("UPDATE nijika_inbox SET bridge_status='cancelled', replied_at=now(), error='非本人直接角色对话已拦截' WHERE id=$1 AND bridge_status IN ('pending', 'claimed')", int(task["task_id"]))
            return None
        task["prompt"] = task["prompt"][: task["user_text_length"]]
        turn_mode = "chat"
    elif is_callback:
        turn_mode = "callback"
    else:
        await conn.execute("UPDATE nijika_inbox SET bridge_status='cancelled', replied_at=now(), error='不支持的角色任务类型' WHERE id=$1 AND bridge_status IN ('pending', 'claimed')", int(task["task_id"]))
        return None

    card_data = json.loads(sealer.open(card_row["card_sealed"]))
    c_ver = int(card_row.get("card_version") or 1)
    card = {"id": str(card_row["id"]), **card_data, **({"card_version": c_ver} if c_ver > 1 else {})}
    raw_sc = raw_ctx.get("_caller_scopes")
    caller_sc = set(raw_sc) if isinstance(raw_sc, list) else None
    caps = compute_effective_capabilities(
        card_row.get("granted_capabilities"),
        card_id=card["id"],
        clock_card_id=str(getattr(settings, "persona_clock_card_id", "") or ""),
        allow_shared=allow_shared,
        trusted_turn=True,
        caller_scopes=caller_sc,
    )
    out_ctx: dict[str, Any] = {
        "persona_card": card,
        "chat_thread_id": eff_tid,
        "main_thread": False,
        "persona_history_exists": bool(history_state["has_history"]),
    }
    if caps:
        out_ctx["persona_capabilities"] = caps
        out_ctx["persona_tool_allowlist"] = hermes_tool_allowlist(caps)
    if "clock" in caps:
        out_ctx["persona_read_clock"] = True
    if turn_mode == "callback":
        out_ctx["persona_id"] = card["id"]
        out_ctx["persona_turn_mode"] = "callback"
        out_ctx["persona_system_prompt"] = build_persona_system_prompt(card, capabilities=caps, turn_mode="callback")
        for keep_key in ("tell", "tell_thread", "origin_run_id", "delivery_key", "dedup_key", "extra_parts", "wake", "environment_id", "thread_id", "watch_sig", "watch_status", "watch_rev", "retire_on_done", "watch_event_key", "merged_watches"):
            if keep_key in raw_ctx:
                out_ctx[keep_key] = raw_ctx[keep_key]
        out_ctx["tell_thread"] = eff_tid
    else:
        can_share = allow_shared
        if can_share and (facts := await shared_facts_for_persona(conn, sealer, task["prompt"], versioned=True, settings=settings)):
            out_ctx["shared_facts"] = facts
        refs = [fact["ref"] for fact in out_ctx.get("shared_facts", [])]
        invalid = await invalid_shared_refs_for_thread(conn, eff_tid, allowed=can_share)
        if refs:
            out_ctx["portrait_refs"] = refs
            await conn.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{portrait_refs}',$2::jsonb) WHERE id=$1", task["task_id"], refs)
        else:
            await conn.execute("UPDATE nijika_inbox SET payload=payload-'portrait_refs' WHERE id=$1 AND payload ? 'portrait_refs'", task["task_id"])
        if invalid:
            out_ctx["withdrawn_portrait_refs"] = invalid

    task["context"] = out_ctx
    task.pop("chat_history", None)
    return task
