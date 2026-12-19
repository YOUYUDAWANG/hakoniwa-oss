"""极简 WSL T3 直连派活与交付模块（2026-11-23 阶段 1 重构，年轮 ref）。

替代原 11 个官僚模块（worktree_ops / mission_drive / issue_autonomy / workshop_live /
devloop_state / gate_brief / handoff_notes / deliverable_http / review_pack / freshness /
nonretry_rejection，共 8,711 行）。

原则：
- 零数据库破坏：继续读写现有 dev_deliverables / project_repos / butler_items / settings 表，
  兼容历史遗留状态只读展示，绝不 DROP TABLE。
- 只守不可逆物理安全底线：生产红线（煤炉/eBay/example.com/鉴权密钥/删库）禁止自动上线，
  其余自有项目测试零跳过通过后直接自动合并上线，支持一键撤回。
- 状态唯一写入口：dev_deliverables 的所有状态变更统一经 transition() 执行（后端规范 2）。
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import asyncpg
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import streams, words, workshop_review, workshop_state
from .auth import Principal, can_nijika
from .hands import set_dispatch_exec_state

log = logging.getLogger("hakoniwa.t3_dispatch")

_STATE: Any = None
_BRIDGE: Any = None
_HC: Any = None

AUTO_MERGE_KEY = "devloop.auto_merge"
T3_ACTIVE_SETTING_KEY = "t3.active_threads"
T3_ACTIVE_TTL = timedelta(minutes=10)
DEFAULT_CODER_HAND = "agy"

AWAITING_STATES = frozenset({"ready", "ready_unreviewed"})
ACTIONABLE_STATES = frozenset({"ready", "ready_unreviewed", "needs_fix", "conflict_blocked", "failed"})
OPEN_STATES = frozenset({"running", "revising", "merging", "reverting", *ACTIONABLE_STATES})
CLOSED_STATES = frozenset({"deployed", "merged", "discarded", "reverted", "closed"})

PROJECT_ALIASES: dict[str, str] = {
    "hakoniwa": "箱庭",
    "alife": "箱庭",
    "人生": "箱庭",
    "箱庭": "箱庭",
    "nenrin": "年轮",
    "年轮": "年轮",
    "hibi": "日々",
    "日々": "日々",
    "mercari": "煤炉管家",
    "煤炉管家": "煤炉管家",
    "gacha": "抽卡工坊",
    "抽卡工坊": "抽卡工坊",
    "buyna": "Buyna",
    "日谷自拼盒": "日谷自拼盒",
}

_SENSITIVE_PATH_RE = re.compile(
    r"(?:^|/)(?:auth\.py|seal\.py|config\.py|\.env|deploy/apply\.sh|deploy/push\.sh|migrations/.*drop)",
    re.I,
)
_SENSITIVE_PROJ_RE = re.compile(r"煤炉|mercari|ebay|www\.buyna\.jp", re.I)
_UI_EXT_RE = re.compile(r"\.(?:css|html|js|mjs|ts|tsx|jsx|vue|svelte|swift|svg|webp|png)$", re.I)
_AUTOMATED_T3_PREFIXES = ("虹夏派活", "WSL 派活", "异构复查", "自动复查", "t3-run", "自进化")


class DeliverableError(ValueError):
    """请求参数或交付单内容无效（400）。"""


class DeliverableNotFoundError(LookupError):
    """交付单不存在（404）。"""


class DeliverableConflictError(RuntimeError):
    """交付单当前状态不允许该操作（409）。"""


def bind(state: Any, *, bridge: Any = None) -> None:
    global _STATE, _BRIDGE
    _STATE = state
    if bridge is not None:
        _BRIDGE = bridge


def _get_state() -> Any:
    if _STATE is None:
        raise RuntimeError("t3_dispatch 尚未 bind(state)")
    return _STATE


def canonical_project(raw: str | None) -> str:
    s = str(raw or "").strip()
    if not s:
        return "箱庭"
    return PROJECT_ALIASES.get(s.lower(), PROJECT_ALIASES.get(s, s))


def normalize_coder_hand(raw: str | None) -> str:
    s = str(raw or "").strip().lower()
    if not s:
        return ""
    aliases = {
        "antigravity": "agy",
        "neon": "agy",
        "devin": "devin-swe",
        "acpregistry_devin": "devin-swe",
        "swe": "devin-swe",
        "grok": "grok-cli",
        "grok-build": "grok-cli",
    }
    return aliases.get(s, s[:32])


def _decode_json(val: Any, default: Any) -> Any:
    if val is None:
        return default
    if isinstance(val, (dict, list)):
        return val
    if isinstance(val, str):
        try:
            return json.loads(val)
        except ValueError:
            return default
    return default


def _norm_files(raw: Any) -> list[str]:
    items = _decode_json(raw, [])
    if not isinstance(items, list):
        return []
    out: list[str] = []
    for x in items:
        s = workshop_review._unquote_git_path(str(x or "").strip(), strip_ab=False)
        if s:
            out.append(s)
    return out


def _extract_meta(raw_evidence: Any) -> tuple[list[Any], dict[str, Any]]:
    """从 raw_evidence JSONB 中分离普通证据与内部 meta 字典（兼容历史记录）。"""
    ev = _decode_json(raw_evidence, [])
    if isinstance(ev, dict):
        return [], dict(ev)
    if not isinstance(ev, list):
        return [], {}
    vis: list[Any] = []
    meta: dict[str, Any] = {}
    for item in ev:
        if isinstance(item, dict) and item.get("_meta"):
            meta.update({k: v for k, v in item.items() if k != "_meta"})
        else:
            vis.append(item)
    return vis, meta


def _pack_evidence(vis: list[Any], meta: dict[str, Any]) -> list[Any]:
    arr = list(vis)
    if meta:
        arr.append({"_meta": True, **meta})
    return arr


def detect_touches_ui(files_changed: list[str]) -> bool:
    return any(_UI_EXT_RE.search(f) for f in files_changed)


def detect_sensitivity(
    project: str,
    files_changed: list[str],
    *,
    diff_stat: str = "",
    diff: str = "",
    sensitive_always_ask: bool = False,
) -> tuple[bool, str]:
    """物理安全红线判定：生产红线或鉴权密钥相关改动绝不自动合入，必须本人点卡。"""
    if sensitive_always_ask or _SENSITIVE_PROJ_RE.search(project or ""):
        return True, f"项目「{project}」属于生产红线，必须由本人确认后合并"
    hit_files = [f for f in files_changed if _SENSITIVE_PATH_RE.search(f)]
    if hit_files:
        return True, f"触及安全/鉴权/部署底层文件（{', '.join(hit_files[:3])}），需本人确认"
    if re.search(r"\bDROP\s+TABLE\b", f"{diff_stat or ''}\n{diff or ''}", re.I):
        return True, "改动包含 DROP TABLE，需本人确认"
    return False, ""


async def is_auto_merge_enabled(conn: asyncpg.Connection) -> bool:
    val = await conn.fetchval("SELECT value FROM settings WHERE key=$1", AUTO_MERGE_KEY)
    return str(val or "on").strip().lower() not in ("off", "0", "false")


async def set_auto_merge_enabled(conn: asyncpg.Connection, enabled: bool, actor: str) -> bool:
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
           ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
        AUTO_MERGE_KEY, "on" if enabled else "off", actor[:60],
    )
    return bool(enabled)


def is_self_evolve_deliverable(row: asyncpg.Record | dict[str, Any]) -> bool:
    """是否为自动巡检/自进化产生的交付单（非敏感项全程自治，绝不塞进「等你定」打扰本人）。"""
    if str(row.get("origin") or "").strip().lower() == "self-evolve":
        return True
    if str(row.get("event_id") or "").strip().startswith("evolve-"):
        return True
    return str(row.get("title") or "").strip().startswith("[自进化]")


DESK_HIDDEN_STATES = frozenset({"conflict_blocked", "failed", "needs_fix"})


def awaiting_owner(row: asyncpg.Record | dict[str, Any]) -> bool:
    """该交付单是否正在等用户本人点头（仅改好待确认、且排除非敏感自动巡检单）。"""
    if str(row.get("state") or "") not in AWAITING_STATES:
        return False
    if is_self_evolve_deliverable(row) and not bool(row.get("is_sensitive")):
        return False
    return True


def visible_on_desk_strip(row: asyncpg.Record | dict[str, Any]) -> bool:
    """该交付单是否应出现在首页台面工坊条（对齐 2026-11-26 治理口径）：
    - 冲突/报错/检查未过由后台自动重做或虹夏排查，不占用首页纯享壁纸；
    - 自进化巡检单非敏感项全程自治，仅真正等本人拍板的敏感单（awaiting_owner）才上台面。"""
    st = str(row.get("state") or "")
    if st not in words.OPEN_STATES or st in DESK_HIDDEN_STATES:
        return False
    if is_self_evolve_deliverable(row) and not awaiting_owner(row):
        return False
    return True


def format_deliverable(row: asyncpg.Record | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    state = str(d.get("state") or "ready")
    sw = words.state_words(state)
    files = _norm_files(d.get("files_changed"))
    vis_ev, meta = _extract_meta(d.get("raw_evidence"))
    shots = _decode_json(d.get("screenshots"), [])
    if not isinstance(shots, list):
        shots = []
    change_notes = _decode_json(d.get("change_notes"), {})
    if not isinstance(change_notes, dict):
        change_notes = {}
    coder = normalize_coder_hand(d.get("coder_hand")) or DEFAULT_CODER_HAND
    rev_text, rev_label = words.review_words(d.get("review_verdict"), d.get("reviewer_hand"))
    tp, ts, tf = int(d.get("test_passed") or 0), int(d.get("test_skipped") or 0), int(d.get("test_failed") or 0)
    awaiting = awaiting_owner(d)
    t3_thread_id = str(meta.get("t3_thread_id") or "")
    rp = dict(meta.get("review_policy")) if isinstance(meta.get("review_policy"), dict) else {}
    if not rp and workshop_review.is_legacy_review_locked(meta):
        rp = {
            "version": workshop_review.POLICY_VERSION,
            "tier": workshop_review.TIER_HIGH,
            "tier_label": workshop_review.TIER_LABELS[workshop_review.TIER_HIGH],
            "independent_review_required": True,
            "min_review_rounds": 2,
            "preserve_existing_review": True,
            "required_final_reviewer": str(meta.get("required_final_reviewer") or ""),
            "review_origin_ref": str(meta.get("review_origin_ref") or ""),
            "rounds": [],
            "open_blocking_issues": [],
            "non_blocking_notes": [],
        }
    merge_block = evaluate_merge_block_reason(d, is_owner=True)
    can_merge = merge_block is None
    merge_block_reason = "" if can_merge else str(merge_block or "")
    raw_status_reason = str(meta.get("status_reason") or d.get("sensitivity_reason") or "")
    status_reason = raw_status_reason or (merge_block_reason if state in ACTIONABLE_STATES else "")
    can_request_review = bool(
        state in (AWAITING_STATES | frozenset({"needs_fix"}))
        and not can_merge
        and str(d.get("head_sha") or "").strip()
    )
    return {
        "id": int(d["id"]),
        "event_id": str(d.get("event_id") or ""),
        "item_id": int(d["item_id"]) if d.get("item_id") is not None else None,
        "project": canonical_project(d.get("project")),
        "title": str(d.get("title") or "T3 开发改动"),
        "summary": str(d.get("summary") or ""),
        "branch": str(d.get("branch") or ""),
        "base_sha": str(d.get("base_sha") or ""),
        "head_sha": str(d.get("head_sha") or ""),
        "deployed_sha": str(d.get("deployed_sha") or ""),
        "pre_deploy_sha": str(d.get("pre_deploy_sha") or ""),
        "files_changed": files,
        "files_count": len(files),
        "diff_stat": str(d.get("diff_stat") or ""),
        "test_passed": tp,
        "test_skipped": ts,
        "test_failed": tf,
        "reviewer_hand": str(d.get("reviewer_hand") or ""),
        "review_verdict": str(d.get("review_verdict") or ""),
        "review_note": str(d.get("review_note") or ""),
        "review_words": rev_text,
        "reviewer_label": rev_label,
        "risk_tier": str(rp.get("tier") or ""),
        "risk_tier_label": str(rp.get("tier_label") or ""),
        "review_policy": rp,
        "touches_ui": bool(d.get("touches_ui")),
        "is_sensitive": bool(d.get("is_sensitive")),
        "sensitivity_reason": str(d.get("sensitivity_reason") or ""),
        "screenshots": shots,
        "change_notes": change_notes,
        "gate_brief": None,
        "gate_problems": [],
        "has_diff": bool(d.get("diff_excerpt_sealed")),
        "coder_hand": coder,
        "coder_label": {
            "agy": "Antigravity (hiro)",
            "antigravity_jimi": "Antigravity (cat/hajimi)",
            "antigravity_hifumi": "Antigravity (hifumi)",
            "antigravity_blue": "Antigravity (blue)",
            "devin-swe": "Devin SWE-2",
            "cursor-cli": "Cursor",
            "grok-cli": "Grok",
        }.get(coder, coder),
        "t3_thread_id": t3_thread_id,
        "merge_attempt": int(meta.get("merge_attempt") or 0),
        "state": state,
        "status_label": sw.label,
        "status_short": sw.short,
        "status_reason": status_reason,
        "awaiting": awaiting,
        "can_merge": can_merge,
        "merge_block_reason": merge_block_reason,
        "can_request_review": can_request_review,
        "review_requested_at": str(meta.get("review_requested_at") or ""),
        "can_revise": state in ACTIONABLE_STATES,
        "can_revert": state in ("deployed", "merged") and bool(d.get("deployed_sha")),
        "can_discard": state in OPEN_STATES,
        "evidence": vis_ev,
        "created_at": d["created_at"].isoformat() if hasattr(d.get("created_at"), "isoformat") else str(d.get("created_at") or ""),
        "updated_at": d["updated_at"].isoformat() if hasattr(d.get("updated_at"), "isoformat") else str(d.get("updated_at") or ""),
    }


async def list_deliverables(
    conn: asyncpg.Connection,
    *,
    project: str | None = None,
    states: list[str] | None = None,
    include_closed: bool = False,
    limit: int = 40,
    backstage: bool = False,
) -> dict[str, Any]:
    conds, params = [], []
    if project:
        params.append(canonical_project(project))
        conds.append(f"project = ${len(params)}")
    if states:
        params.append(list(states))
        conds.append(f"state = ANY(${len(params)}::text[])")
    elif not include_closed:
        params.append(sorted(OPEN_STATES))
        conds.append(f"state = ANY(${len(params)}::text[])")
    params.append(max(1, min(int(limit), 200)))
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    rows = await conn.fetch(f"SELECT * FROM dev_deliverables {where} ORDER BY updated_at DESC, id DESC LIMIT ${len(params)}", *params)
    items = [format_deliverable(r) for r in rows]
    return {
        "items": items,
        "auto_merge": await is_auto_merge_enabled(conn),
        "awaiting_count": sum(1 for it in items if it["awaiting"]),
    }


async def awaiting_by_project(conn: asyncpg.Connection) -> dict[str, int]:
    rows = await conn.fetch(
        "SELECT project, state, origin, event_id, title, is_sensitive FROM dev_deliverables WHERE state = ANY($1::text[])",
        sorted(AWAITING_STATES),
    )
    out: dict[str, int] = {}
    for r in rows:
        if not awaiting_owner(r):
            continue
        p = canonical_project(r["project"])
        out[p] = out.get(p, 0) + 1
    return out


async def count_awaiting(conn: asyncpg.Connection) -> int:
    rows = await conn.fetch(
        "SELECT state, origin, event_id, title, is_sensitive FROM dev_deliverables WHERE state = ANY($1::text[])",
        sorted(AWAITING_STATES),
    )
    return sum(1 for r in rows if awaiting_owner(r))


async def transition(
    conn: asyncpg.Connection,
    deliverable_id: int,
    to_state: str,
    *,
    summary: str | None = None,
    deployed_sha: str | None = None,
    pre_deploy_sha: str | None = None,
    reviewer_hand: str | None = None,
    review_verdict: str | None = None,
    review_note: str | None = None,
    meta_patch: dict[str, Any] | None = None,
    allowed_from: set[str] | frozenset[str] | None = None,
    emit_event: bool = True,
) -> dict[str, Any]:
    """dev_deliverables 唯一状态变更入口（后端规范 2）：锁行、校验来源状态、合并 meta、统一更新。"""
    async with conn.transaction():
        row = await conn.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1 FOR UPDATE", int(deliverable_id))
        if row is None:
            raise DeliverableNotFoundError(f"找不到交付单 #{deliverable_id}")
        cur_state = str(row["state"] or "")
        if allowed_from is not None and cur_state not in allowed_from:
            raise DeliverableConflictError(f"交付单 #{deliverable_id} 当前状态为 {cur_state}，不能流转到 {to_state}")
        if allowed_from is None and cur_state in CLOSED_STATES:
            raise DeliverableConflictError(f"交付单 #{deliverable_id} 已处于终态 {cur_state}，未显式授权不得覆盖或流转到 {to_state}")
        vis, meta = _extract_meta(row["raw_evidence"])
        if meta_patch:
            meta.update(meta_patch)
        updated = await conn.fetchrow(
            """UPDATE dev_deliverables
               SET state = $2,
                   summary = COALESCE($3, summary),
                   deployed_sha = COALESCE($4, deployed_sha),
                   pre_deploy_sha = COALESCE($5, pre_deploy_sha),
                   raw_evidence = $6::jsonb,
                   reviewer_hand = COALESCE($7, reviewer_hand),
                   review_verdict = COALESCE($8, review_verdict),
                   review_note = COALESCE($9, review_note),
                   updated_at = now()
               WHERE id = $1
               RETURNING *""",
            int(deliverable_id),
            to_state,
            summary,
            deployed_sha,
            pre_deploy_sha,
            _pack_evidence(vis, meta),
            reviewer_hand,
            review_verdict,
            review_note,
        )
    out = format_deliverable(updated)
    if emit_event:
        try:
            streams.publish_space_event(
                "resource_changed",
                {"collection": "deliverables", "id": int(deliverable_id), "state": to_state, "project": out["project"]},
            )
        except Exception:  # noqa: BLE001
            log.debug("t3_dispatch: SSE 广播跳过 (#%s -> %s)", deliverable_id, to_state, exc_info=True)
    return out


async def _repo_info(conn: asyncpg.Connection, project: str) -> dict[str, Any]:
    canon = canonical_project(project)
    row = await conn.fetchrow(
        "SELECT project, repo_path, test_cmd, deploy_cmd, rules_note, auto_merge_backend, sensitive_always_ask FROM project_repos WHERE project = ANY($1::text[]) LIMIT 1",
        list(dict.fromkeys([canon, project, "人生" if canon == "箱庭" else canon])),
    )
    if row is None:
        return {"repo_path": "", "test_cmd": "", "deploy_cmd": "", "rules_note": "", "auto_merge_backend": False, "sensitive_always_ask": False}
    return {
        "repo_path": str(row["repo_path"] or ""),
        "test_cmd": str(row["test_cmd"] or ""),
        "deploy_cmd": str(row["deploy_cmd"] or ""),
        "rules_note": str(row["rules_note"] or ""),
        "auto_merge_backend": bool(row["auto_merge_backend"]),
        "sensitive_always_ask": bool(row["sensitive_always_ask"]),
    }


async def _emit_loop(
    loop_client: Any,
    event_type: str,
    event_id: str,
    payload: dict[str, Any],
    *,
    subject: str = "",
    summary: str = "",
) -> bool:
    """发事件到 agent-autoloop 中台：使用 LoopClient.event() 真实接口（兼容测试替身 emit），无规则接单时抛错绝不静默假装成功。"""
    if loop_client is None:
        return False
    event_fn = getattr(loop_client, "event", None)
    if callable(event_fn):
        res = await event_fn(
            id=event_id,
            type=event_type,
            subject=subject or f"deliverable:{payload.get('deliverable_id', '')}",
            summary=(summary or f"{event_type} #{payload.get('deliverable_id', '')}")[:240],
            detail=json.dumps(payload, ensure_ascii=False),
        )
        if isinstance(res, dict) and "routed" in res and not (res.get("routed") or []):
            raise DeliverableError(f"中台没有规则接 {event_type}，已停止避免卡死")
        return True
    emit_fn = getattr(loop_client, "emit", None)
    if callable(emit_fn):
        await emit_fn(event_type, event_id=event_id, payload=payload)
        return True
    raise DeliverableError(f"中台客户端缺少 event 接口，无法派发 {event_type}")


async def _sync_linked_item(
    conn: asyncpg.Connection,
    deliverable: dict[str, Any],
    *,
    sealer: Any = None,
    notify_nijika: bool = False,
    excerpt: str = "",
    bridge: Any = None,
) -> None:
    """把交付单状态同步回关联的 butler_items 派活记录，并在结案/失败/冲突时唤醒虹夏复核或接力。"""
    item_id = deliverable.get("item_id")
    if item_id is None and deliverable.get("event_id"):
        found = await conn.fetchval(
            "SELECT id FROM butler_items WHERE exec->>'event_id' = $1 ORDER BY id DESC LIMIT 1",
            str(deliverable["event_id"]),
        )
        if found is not None:
            item_id = int(found)
    if item_id is None:
        return
    d_state = str(deliverable.get("state") or "")
    exec_state_map = {
        "deployed": "done",
        "merged": "done",
        "reverted": "done",
        "discarded": "done",
        "ready": "ready_for_merge",
        "ready_unreviewed": "ready_for_merge",
        "merging": "ready_for_merge",
        "revising": "running",
        "running": "running",
        "reverting": "running",
        "needs_fix": "needs_review",
        "conflict_blocked": "needs_review",
        "failed": "needs_review",
    }
    patch: dict[str, Any] = {
        "deliverable_id": int(deliverable["id"]),
        "deliverable_state": d_state,
    }
    if deliverable.get("deployed_sha"):
        patch["deployed_sha"] = str(deliverable["deployed_sha"])
    if d_state in ("deployed", "merged", "reverted", "discarded"):
        patch["verified_by"] = "devloop"
        patch["verified_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    await set_dispatch_exec_state(
        conn,
        int(item_id),
        state=exec_state_map.get(d_state, "needs_review"),
        exec_patch=patch,
        drop_keys=("run_failure",) if d_state in ("deployed", "merged", "ready", "merging") else (),
    )
    if d_state in ("deployed", "merged"):
        await conn.execute("UPDATE butler_items SET status='done' WHERE id=$1 AND status IN ('accepted', 'running')", int(item_id))
    br = bridge or _BRIDGE
    if notify_nijika and sealer is not None and br is not None and d_state in ("deployed", "merged", "reverted", "failed", "conflict_blocked", "needs_fix"):
        try:
            tid = await br.on_hand_item_settled(
                conn, sealer, int(item_id),
                report_excerpt=excerpt or str(deliverable.get("status_reason") or deliverable.get("summary") or "")[:500],
                source="devloop",
            )
            if tid is not None:
                br.notify_inbox_wakeup()
        except Exception:  # noqa: BLE001
            log.warning("t3_dispatch: 唤醒虹夏失败 (item_id=%s)", item_id, exc_info=True)


async def handle_dev_report_payload(
    conn: asyncpg.Connection,
    payload: dict[str, Any],
    *,
    actor: str = "cli:dev-report",
    loop_client: Any = None,
    sealer: Any = None,
    bridge: Any = None,
    trusted_coordinator: bool = False,
) -> dict[str, Any]:
    """统一接收 T3 开发交付（dev_deliverable）、原子合并占位（claim_merge）、独立审查（review_result）与上线/撤回回执（release_result）。"""
    kind = str(payload.get("kind") or ("release_result" if payload.get("outcome") else "dev_deliverable")).strip()
    if kind == "claim_merge":
        did = payload.get("deliverable_id")
        if did is None:
            raise DeliverableError("claim_merge 缺少 deliverable_id")
        expected_sha = str(payload.get("head_sha") or "").strip()
        if not expected_sha:
            raise DeliverableError("claim_merge 必须显式提供待发布提交号 head_sha")
        # 始终使用非本人 auto 身份走原子锁内 direct_merge_block_reason 复验并锁定 merging，禁止脚本绕过门禁
        safe_actor = f"auto:{actor}" if not str(actor or "").startswith("auto:") else str(actor)
        return await merge_deliverable(
            conn,
            int(did),
            actor=safe_actor,
            loop_client=None,
            expected_head_sha=expected_sha,
            require_attempt_match=True,
        )
    if kind == "review_result":
        did = payload.get("deliverable_id")
        if did is None:
            raise DeliverableError("review_result 缺少 deliverable_id")
        return await record_deliverable_review(
            conn,
            int(did),
            reviewer_hand=str(payload.get("reviewer_hand") or ""),
            verdict=str(payload.get("verdict") or payload.get("review_verdict") or ""),
            head_sha=str(payload.get("head_sha") or ""),
            scope=str(payload.get("scope") or payload.get("review_scope") or ""),
            objective=str(payload.get("objective") or payload.get("verification_goal") or ""),
            review_id=str(payload.get("review_id") or payload.get("review_run_id") or ""),
            blocking_issues=payload.get("blocking_issues") if isinstance(payload.get("blocking_issues"), list) else None,
            non_blocking_notes=payload.get("non_blocking_notes") if isinstance(payload.get("non_blocking_notes"), list) else None,
            verified_blocker_ids=payload.get("verified_blocker_ids") if isinstance(payload.get("verified_blocker_ids"), list) else None,
            note=str(payload.get("note") or payload.get("review_note") or ""),
            actor=actor,
            sealer=sealer,
            trusted_coordinator=trusted_coordinator,
        )
    if kind == "release_result":
        did = payload.get("deliverable_id")
        if did is None:
            raise DeliverableError("release_result 缺少 deliverable_id")
        outcome = str(payload.get("outcome") or "").strip().lower()
        state_map = {
            "deployed": "deployed",
            "merged": "deployed",
            "reverted": "reverted",
            "discarded": "discarded",
            "conflict": "conflict_blocked",
            "conflict_blocked": "conflict_blocked",
            "failed": "failed",
        }
        to_state = state_map.get(outcome)
        if not to_state:
            raise DeliverableError(f"未知的 release_result outcome: {outcome}")
        summary_txt = str(payload.get("summary") or "").strip() or None
        raw_att = payload.get("merge_attempt") if payload.get("merge_attempt") is not None else payload.get("attempt")
        rep_attempt: int | None
        if raw_att in (None, ""):
            rep_attempt = None
        elif isinstance(raw_att, bool) or not isinstance(raw_att, (int, str)):
            raise DeliverableError(f"release_result 的 merge_attempt 必须是非负整数：{raw_att!r}")
        elif isinstance(raw_att, str):
            s_att = raw_att.strip()
            if not (s_att.isascii() and s_att.isdigit()):
                raise DeliverableError(f"release_result 的 merge_attempt 必须是非负整数：{raw_att!r}")
            rep_attempt = int(s_att)
        else:
            if raw_att < 0:
                raise DeliverableError(f"release_result 的 merge_attempt 不能为负数：{raw_att!r}")
            rep_attempt = raw_att
        rep_sha = str(payload.get("head_sha") or "").strip()
        ev_row = await conn.fetchrow("SELECT event_id FROM dev_deliverables WHERE id=$1", int(did))
        if ev_row is None:
            raise DeliverableNotFoundError(f"找不到交付单 #{did}")
        ev_id = str(ev_row["event_id"] or "").strip()
        if to_state == "reverted":
            allowed_from: frozenset[str] = frozenset({"reverting", "deployed", "merged"})
        elif to_state == "discarded":
            allowed_from = OPEN_STATES | frozenset({"conflict_blocked", "failed", "needs_fix"})
        else:
            allowed_from = OPEN_STATES
        async with conn.transaction():
            if ev_id:
                await conn.execute("SELECT pg_advisory_xact_lock(hashtext('dev_deliverable:' || $1))", ev_id)
            existing = await conn.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1 FOR UPDATE", int(did))
            if existing is None:
                raise DeliverableNotFoundError(f"找不到交付单 #{did}")
            cur_st = str(existing["state"] or "")
            if cur_st == to_state:
                return format_deliverable(existing)
            _, cur_meta = _extract_meta(existing["raw_evidence"])
            cur_attempt = int(cur_meta.get("merge_attempt") or 0)
            cur_merging_sha = str(cur_meta.get("merging_head_sha") or existing["head_sha"] or "").strip()
            require_att = bool(cur_meta.get("merge_attempt_required"))
            # 校验占位轮次与提交号（区分省略 None 与显式 0）：
            # 1) claim_merge 占位（self_evolve + t3-release.sh）一律要求精确匹配 merge_attempt；
            # 2) 对所有非终态（不仅限于 cur_st == "merging"），只要回执显式传入的轮次或 SHA 与当前记录不匹配，
            #    即说明该回执属于旧提交/旧轮次的迟到回报，严格拒绝覆盖！
            if to_state in ("deployed", "failed", "conflict_blocked", "discarded", "reverted"):
                if cur_st == "merging" and require_att and cur_attempt > 0 and rep_attempt != cur_attempt:
                    raise DeliverableConflictError(
                        f"交付单 #{did} 当前处于严格合并占位（attempt={cur_attempt}），回执轮次（{rep_attempt if rep_attempt is not None else '缺失'}）不匹配，拒绝解除占位"
                    )
                if rep_attempt is not None and cur_attempt > 0 and rep_attempt != cur_attempt:
                    raise DeliverableConflictError(
                        f"上线回执轮次（attempt={rep_attempt}）与当前轮次（attempt={cur_attempt}）不匹配，拒绝覆盖"
                    )
                expected_sha = cur_merging_sha if cur_st == "merging" else str(existing["head_sha"] or "").strip()
                if rep_sha and expected_sha and rep_sha != expected_sha:
                    raise DeliverableConflictError(
                        f"上线回执提交号（{rep_sha[:12]}）与当前交付提交（{expected_sha[:12]}）不一致，拒绝覆盖"
                    )
            out = await transition(
                conn,
                int(did),
                to_state,
                summary=summary_txt,
                deployed_sha=str(payload.get("deployed_sha") or "").strip() or None,
                pre_deploy_sha=str(payload.get("pre_deploy_sha") or "").strip() or None,
                meta_patch={
                    "last_release_actor": actor,
                    "last_release_outcome": outcome,
                    **({"status_reason": summary_txt[:300]} if summary_txt and to_state in ("failed", "conflict_blocked", "discarded") else {}),
                },
                allowed_from=allowed_from,
                emit_event=False,
            )
        try:
            streams.publish_space_event(
                "resource_changed",
                {"collection": "deliverables", "id": int(did), "state": out["state"], "project": out["project"]},
            )
        except Exception:  # noqa: BLE001
            log.debug("t3_dispatch: SSE 广播跳过 (#%s -> %s)", did, out["state"], exc_info=True)
        if to_state == "discarded":
            await _sync_linked_item(conn, out, sealer=sealer, notify_nijika=False, excerpt=summary_txt or "", bridge=bridge)
            return out
        # 普通派活单合入撞冲突：后台自动退回原 T3 会话 fetch + rebase 重做（最多 2 轮），绝不抛给用户解冲突
        if to_state == "conflict_blocked" and not is_self_evolve_deliverable(existing):
            _, existing_meta = _extract_meta(existing["raw_evidence"])
            auto_conflict_round = int(existing_meta.get("auto_conflict_round") or 0)
            if loop_client is not None and auto_conflict_round < 2 and existing["branch"]:
                rebase_fb = (
                    f"分支 {existing['branch']} 合入最新主干时发生代码冲突。"
                    "请先 git fetch 获取最新远端主干并 rebase 对齐解决冲突，跑通受影响测试后重新提交交付，不要打扰用户。"
                )
                try:
                    revised = await revise_deliverable(
                        conn,
                        int(did),
                        feedback=rebase_fb,
                        actor="auto:conflict-rebase",
                        loop_client=loop_client,
                        extra_meta={"auto_conflict_round": auto_conflict_round + 1},
                    )
                    await _sync_linked_item(conn, revised, sealer=sealer, notify_nijika=False, excerpt=summary_txt or "", bridge=bridge)
                    return revised
                except Exception as exc:  # noqa: BLE001
                    log.warning("t3_dispatch: 冲突自动退回重做失败 (#%s): %s", did, exc)
        notify_bg = not is_self_evolve_deliverable(existing)
        await _sync_linked_item(conn, out, sealer=sealer, notify_nijika=notify_bg, excerpt=summary_txt or "", bridge=bridge)
        if notify_bg and to_state in ("conflict_blocked", "failed") and out.get("item_id") is None:
            await _notify_nijika_stalled_deliverable(
                conn, sealer, out, summary_txt or "上线遇到冲突或门禁未通过，转后台处理", bridge=bridge,
            )
        return out

    event_id = str(payload.get("event_id") or "").strip()
    if not event_id:
        raise DeliverableError("dev_deliverable 缺少 event_id")
    project = canonical_project(payload.get("project"))
    branch = str(payload.get("branch") or "").strip()
    title = str(payload.get("title") or f"{project} 改动").strip()[:160]
    summary = str(payload.get("summary") or "").strip()[:4000]
    files = _norm_files(payload.get("files_changed"))
    diff_stat = str(payload.get("diff_stat") or "").strip()[:500]
    diff_full = str(payload.get("diff") or "")
    diff_truncated = bool(payload.get("diff_truncated")) or (payload.get("diff_complete") is False)
    diff_excerpt = diff_full[:40000]
    tp = int(payload.get("test_passed") or 0)
    ts = int(payload.get("test_skipped") or 0)
    tf = int(payload.get("test_failed") or 0)
    coder = normalize_coder_hand(payload.get("coder_hand")) or DEFAULT_CODER_HAND
    shots = payload.get("screenshots") if isinstance(payload.get("screenshots"), list) else []
    touches_ui = bool(payload.get("touches_ui")) or detect_touches_ui(files)

    repo = await _repo_info(conn, project)
    sens_always = repo["sensitive_always_ask"]
    auto_proj = repo["auto_merge_backend"]
    is_sens, sens_reason = detect_sensitivity(project, files, diff_stat=diff_stat, diff=diff_full, sensitive_always_ask=sens_always)
    if payload.get("is_sensitive"):
        is_sens = True
        sens_reason = str(payload.get("sensitivity_reason") or sens_reason or "标记为敏感改动")

    resolved_item_id: int | None = int(payload["item_id"]) if payload.get("item_id") is not None else None
    if resolved_item_id is None:
        found_item = await conn.fetchval(
            "SELECT id FROM butler_items WHERE exec->>'event_id' = $1 ORDER BY id DESC LIMIT 1",
            event_id,
        )
        if found_item is not None:
            resolved_item_id = int(found_item)

    head_sha = str(payload.get("head_sha") or "").strip()
    extra_sig = payload.get("risk_signals") if isinstance(payload.get("risk_signals"), dict) else None
    diff_sealed = sealer.seal(diff_excerpt) if (sealer is not None and diff_excerpt) else None

    # 按 event_id 事务级串行化读、计算、写入，防并发报告/阻塞回执互抹，且敏感审批要求单调保持
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('dev_deliverable:' || $1))", event_id)
        existing_row = await conn.fetchrow(
            "SELECT * FROM dev_deliverables WHERE event_id=$1 ORDER BY id DESC LIMIT 1 FOR UPDATE",
            event_id,
        )
        if existing_row is not None:
            ex_st = str(existing_row["state"] or "")
            if ex_st in CLOSED_STATES:
                return format_deliverable(existing_row)
            if ex_st in ("merging", "reverting"):
                raise DeliverableConflictError(f"交付单 #{existing_row['id']} 当前正在流转中（{ex_st}），不能覆写为新开发交付")
        existing_vis, existing_meta = _extract_meta(existing_row["raw_evidence"]) if existing_row is not None else ([], {})
        existing_head = str(existing_row["head_sha"] or "") if existing_row is not None else ""
        if existing_row is not None and (bool(existing_row["is_sensitive"]) or bool(existing_meta.get("ever_sensitive"))):
            is_sens = True
            sens_reason = str(sens_reason or existing_row["sensitivity_reason"] or "历史提交已触发敏感红线，须由本人确认")
        has_cur_ev = isinstance(payload.get("evidence"), list)
        cur_ev = payload["evidence"] if has_cur_ev else []
        vis_ev = cur_ev if has_cur_ev else existing_vis

        policy = workshop_review.build_or_update_policy(
            project=project,
            files_changed=files,
            diff=diff_full,
            diff_stat=diff_stat,
            diff_truncated=diff_truncated,
            head_sha=head_sha,
            touches_ui=touches_ui,
            is_sensitive=is_sens,
            sensitive_always_ask=sens_always,
            has_obvious_doubt=bool(payload.get("has_obvious_doubt")),
            page_verified=payload.get("page_verified") if "page_verified" in payload else None,
            page_verify_note=str(payload.get("page_verify_note") or ""),
            screenshots=shots,
            evidence=cur_ev,
            extra_signals=extra_sig,
            existing_meta=existing_meta,
            existing_head_sha=existing_head,
            coder_hand=coder,
        )
        gate_ok, state, gate_reason = workshop_review.evaluate_deliverable_gate(
            policy,
            test_passed=tp,
            test_skipped=ts,
            test_failed=tf,
            head_sha=head_sha,
            coder_hand=coder,
            is_sensitive=is_sens,
            sensitivity_reason=sens_reason,
        )

        meta = dict(existing_meta)
        for k in ("t3_thread_id", "worktree_path"):
            if payload.get(k):
                meta[k] = payload[k]
        meta["submitted_by"] = actor
        meta["review_policy"] = policy
        if is_sens:
            meta["ever_sensitive"] = True
        if gate_reason:
            meta["status_reason"] = gate_reason[:300]
        elif not is_sens:
            meta.pop("status_reason", None)
        raw_ev = _pack_evidence(vis_ev, meta)

        # 开发报告绝不允许自填独立复查通过（仅保留已有 record_deliverable_review 写入的复查记录）
        row = await conn.fetchrow(
            """INSERT INTO dev_deliverables(
                   event_id, item_id, project, title, summary, origin, branch, base_sha, head_sha,
                   files_changed, diff_stat, test_passed, test_skipped, test_failed,
                   reviewer_hand, review_verdict, review_note, touches_ui, is_sensitive, sensitivity_reason,
                   screenshots, state, raw_evidence, coder_hand, diff_excerpt_sealed
               ) VALUES (
                   $1,$2,$3,$4,$5,$6,$7,$8,$9,$10::jsonb,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20,$21::jsonb,$22,$23::jsonb,$24,$25
               )
               ON CONFLICT (event_id) DO UPDATE SET
                   item_id=COALESCE(EXCLUDED.item_id, dev_deliverables.item_id),
                   title=EXCLUDED.title, summary=EXCLUDED.summary, branch=EXCLUDED.branch,
                   base_sha=EXCLUDED.base_sha, head_sha=EXCLUDED.head_sha,
                   files_changed=EXCLUDED.files_changed, diff_stat=EXCLUDED.diff_stat,
                   test_passed=EXCLUDED.test_passed, test_skipped=EXCLUDED.test_skipped, test_failed=EXCLUDED.test_failed,
                   reviewer_hand=CASE WHEN dev_deliverables.head_sha IS DISTINCT FROM EXCLUDED.head_sha THEN '' ELSE dev_deliverables.reviewer_hand END,
                   review_verdict=CASE WHEN dev_deliverables.head_sha IS DISTINCT FROM EXCLUDED.head_sha THEN '' ELSE dev_deliverables.review_verdict END,
                   review_note=CASE WHEN dev_deliverables.head_sha IS DISTINCT FROM EXCLUDED.head_sha THEN '' ELSE dev_deliverables.review_note END,
                   touches_ui=EXCLUDED.touches_ui,
                   is_sensitive=(dev_deliverables.is_sensitive OR EXCLUDED.is_sensitive),
                   sensitivity_reason=COALESCE(NULLIF(EXCLUDED.sensitivity_reason, ''), dev_deliverables.sensitivity_reason),
                   screenshots=EXCLUDED.screenshots, state=EXCLUDED.state, raw_evidence=EXCLUDED.raw_evidence,
                   coder_hand=EXCLUDED.coder_hand,
                   diff_excerpt_sealed=COALESCE(EXCLUDED.diff_excerpt_sealed, dev_deliverables.diff_excerpt_sealed),
                   updated_at=now()
               WHERE dev_deliverables.state NOT IN ('deployed', 'merged', 'discarded', 'reverted', 'closed', 'merging', 'reverting')
               RETURNING *""",
            event_id,
            resolved_item_id,
            project, title, summary, str(payload.get("origin") or "t3-wsl"),
            branch, str(payload.get("base_sha") or ""), head_sha,
            files, diff_stat, tp, ts, tf,
            "", "", "", touches_ui, is_sens, sens_reason,
            shots, state, raw_ev, coder, diff_sealed,
        )
    if row is None:
        existing = await conn.fetchrow("SELECT * FROM dev_deliverables WHERE event_id=$1 ORDER BY id DESC LIMIT 1", event_id)
        if existing is None:
            raise DeliverableError(f"交付单 {event_id} 写入失败")
        return format_deliverable(existing)
    out = format_deliverable(row)
    # 物理红线 + 风险分级审查门禁双通过且允许自动合入：自动触发上线（未审/门禁未过绝不进入自动合并路径）
    if (
        gate_ok
        and out["can_merge"]
        and state == "ready"
        and not is_sens
        and not policy.get("diff_truncated")
        and auto_proj
        and tp > 0 and ts == 0 and tf == 0
        and branch
        and not bool(payload.get("skip_auto_merge"))
        and await is_auto_merge_enabled(conn)
        and loop_client is not None
        and await direct_merge_block_reason(conn, row, sealer=sealer) is None
    ):
        try:
            merged = await merge_deliverable(conn, out["id"], actor="auto:t3", loop_client=loop_client)
            await _sync_linked_item(conn, merged, sealer=sealer, notify_nijika=False, bridge=bridge)
            return merged
        except Exception as exc:  # noqa: BLE001
            log.warning("t3_dispatch: 自动触发合并失败 (#%s): %s", out["id"], exc)
            failed = await transition(conn, out["id"], "failed", meta_patch={"status_reason": f"自动发起上线失败：{str(exc)[:200]}"})
            await _sync_linked_item(conn, failed, sealer=sealer, notify_nijika=True, excerpt=str(exc), bridge=bridge)
            return failed
    try:
        streams.publish_space_event(
            "resource_changed",
            {"collection": "deliverables", "id": out["id"], "state": out["state"], "project": out["project"]},
        )
    except Exception:  # noqa: BLE001
        pass
    await _sync_linked_item(conn, out, sealer=sealer, notify_nijika=(state == "failed" and not is_self_evolve_deliverable(row)), excerpt=summary, bridge=bridge)
    return out


def _effective_review_policy(row: asyncpg.Record | dict[str, Any], *, diff_text: str = "", sensitive_always_ask: bool = False) -> dict[str, Any]:
    vis, meta = _extract_meta(row.get("raw_evidence"))
    rp = meta.get("review_policy")
    if isinstance(rp, dict) and rp.get("version"):
        return dict(rp)
    return workshop_review.build_or_update_policy(
        project=canonical_project(row.get("project")),
        files_changed=_norm_files(row.get("files_changed")),
        diff=diff_text,
        diff_stat=str(row.get("diff_stat") or ""),
        head_sha=str(row.get("head_sha") or ""),
        touches_ui=bool(row.get("touches_ui")),
        is_sensitive=bool(row.get("is_sensitive")),
        sensitive_always_ask=sensitive_always_ask,
        screenshots=_decode_json(row.get("screenshots"), []),
        evidence=vis,
        existing_meta=meta,
        coder_hand=normalize_coder_hand(row.get("coder_hand")) or DEFAULT_CODER_HAND,
    )


async def record_deliverable_review(
    conn: asyncpg.Connection,
    deliverable_id: int,
    *,
    reviewer_hand: str,
    verdict: str,
    head_sha: str = "",
    scope: str = "",
    objective: str = "",
    review_id: str = "",
    blocking_issues: list[Any] | None = None,
    non_blocking_notes: list[Any] | None = None,
    verified_blocker_ids: list[str] | None = None,
    note: str = "",
    actor: str = "",
    sealer: Any = None,
    trusted_coordinator: bool = False,
) -> dict[str, Any]:
    """在事务行锁内登记一轮独立审查/定向复核结果（全仓仍只经 transition() 写 dev_deliverables）。"""
    eff_sha = str(head_sha or "").strip()
    if not eff_sha:
        raise DeliverableError("独立审查回执必须显式提供所审提交号 head_sha")
    ev_row = await conn.fetchrow("SELECT event_id FROM dev_deliverables WHERE id=$1", int(deliverable_id))
    if ev_row is None:
        raise DeliverableNotFoundError(f"找不到交付单 #{deliverable_id}")
    ev_id = str(ev_row["event_id"] or "").strip()
    reviewable_states = AWAITING_STATES | frozenset({"needs_fix"})
    async with conn.transaction():
        # 与 handle_dev_report_payload / merge_deliverable 保持同一加锁顺序：先 event_id 咨询锁，再行锁 FOR UPDATE
        if ev_id:
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('dev_deliverable:' || $1))", ev_id)
        row = await conn.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1 FOR UPDATE", int(deliverable_id))
        if row is None:
            raise DeliverableNotFoundError(f"找不到交付单 #{deliverable_id}")
        cur_state = str(row["state"] or "")
        if cur_state in CLOSED_STATES:
            raise DeliverableConflictError(f"交付单 #{deliverable_id} 已终结（{cur_state}），不能再写复查记录")
        if cur_state not in reviewable_states:
            raise DeliverableConflictError(f"交付单 #{deliverable_id} 当前状态为 {cur_state}（进行中或非待审态），不能写入复查记录")
        cur_head = str(row["head_sha"] or "").strip()
        if not cur_head:
            raise DeliverableError(f"交付单 #{deliverable_id} 缺少当前提交号（head_sha），无法登记独立审查，请先补齐提交信息")
        if eff_sha != cur_head:
            raise DeliverableError(f"复查提交号（{eff_sha[:12]}）与当前交付提交（{cur_head[:12]}）不一致，请基于最新提交复查")
        diff_text = ""
        if row["diff_excerpt_sealed"]:
            use_sealer = sealer or (getattr(_STATE, "sealer", None) if _STATE is not None else None)
            if use_sealer is not None:
                try:
                    diff_text = use_sealer.open(row["diff_excerpt_sealed"]) or ""
                except Exception:  # noqa: BLE001
                    diff_text = ""
        repo = await _repo_info(conn, str(row["project"] or ""))
        _, cur_meta = _extract_meta(row["raw_evidence"])
        policy = _effective_review_policy(row, diff_text=diff_text, sensitive_always_ask=bool(repo["sensitive_always_ask"]))
        coder = normalize_coder_hand(row["coder_hand"]) or DEFAULT_CODER_HAND
        try:
            updated_policy = workshop_review.apply_review_round(
                policy,
                coder_hand=coder,
                reviewer_hand=reviewer_hand,
                verdict=verdict,
                head_sha=eff_sha,
                scope=scope,
                objective=objective,
                review_id=review_id,
                blocking_issues=blocking_issues,
                non_blocking_notes=non_blocking_notes,
                verified_blocker_ids=verified_blocker_ids,
                note=note,
                actor=actor,
                submitted_by=str(cur_meta.get("submitted_by") or ""),
                trusted_coordinator=trusted_coordinator,
            )
        except ValueError as exc:
            raise DeliverableError(str(exc)) from exc

        gate_ok, next_state, gate_reason = workshop_review.evaluate_deliverable_gate(
            updated_policy,
            test_passed=int(row["test_passed"] or 0),
            test_skipped=int(row["test_skipped"] or 0),
            test_failed=int(row["test_failed"] or 0),
            head_sha=eff_sha,
            coder_hand=coder,
            is_sensitive=bool(row["is_sensitive"]),
            sensitivity_reason=str(row["sensitivity_reason"] or ""),
        )
        meta_patch: dict[str, Any] = {"review_policy": updated_policy}
        meta_patch["status_reason"] = gate_reason[:300] if gate_reason else ""
        out = await transition(
            conn,
            int(deliverable_id),
            next_state,
            reviewer_hand=reviewer_hand.strip(),
            review_verdict=verdict.strip().lower(),
            review_note=(note or objective or "").strip()[:500],
            meta_patch=meta_patch,
            allowed_from=reviewable_states,
            emit_event=False,
        )
    try:
        streams.publish_space_event(
            "resource_changed",
            {"collection": "deliverables", "id": int(deliverable_id), "state": out["state"], "project": out["project"]},
        )
    except Exception:  # noqa: BLE001
        log.debug("t3_dispatch: SSE 广播跳过 (#%s -> %s)", deliverable_id, out["state"], exc_info=True)
    await _sync_linked_item(conn, out, sealer=sealer, notify_nijika=False)
    return out


def evaluate_merge_block_reason(
    row: asyncpg.Record | dict[str, Any],
    *,
    diff_text: str = "",
    sensitive_always_ask: bool = False,
    is_owner: bool = False,
) -> str | None:
    """单一真源：计算交付单能否合并及明确阻塞原因（供 can_merge、merge、auto_merge 与卡片检查共用，不留绕过开关）。"""
    d = dict(row)
    state = str(d.get("state") or "")
    if state in CLOSED_STATES or state not in ACTIONABLE_STATES:
        return f"交付单当前状态为 {state or 'unknown'}，不能发起合并"
    if not str(d.get("branch") or "").strip():
        return "该交付单没有可合并的分支"
    tp = int(d.get("test_passed") or 0)
    ts = int(d.get("test_skipped") or 0)
    tf = int(d.get("test_failed") or 0)
    if tf > 0:
        return f"存在 {tf} 个失败测试，禁止合并上线"
    if ts > 0:
        return f"存在 {ts} 个跳过测试，违反零跳过门禁"
    if tp <= 0:
        return "缺少通过的相关测试证据（test_passed=0），禁止合并上线"
    _, meta = _extract_meta(d.get("raw_evidence"))
    policy = _effective_review_policy(d, diff_text=diff_text, sensitive_always_ask=sensitive_always_ask)
    gate_ok, _, gate_reason = workshop_review.evaluate_deliverable_gate(
        policy,
        test_passed=tp,
        test_skipped=ts,
        test_failed=tf,
        head_sha=str(d.get("head_sha") or ""),
        coder_hand=normalize_coder_hand(d.get("coder_hand")) or DEFAULT_CODER_HAND,
        is_sensitive=bool(d.get("is_sensitive")),
        sensitivity_reason=str(d.get("sensitivity_reason") or ""),
    )
    if not gate_ok:
        return gate_reason
    allowed_merge_states = frozenset({"ready", "failed", "conflict_blocked"}) if is_owner else frozenset({"ready"})
    if state not in allowed_merge_states:
        return str(meta.get("status_reason") or "").strip() or f"交付单当前状态为 {state or 'unknown'}，尚未通过技术与审查门禁"
    return None


async def technical_merge_block_reason(
    conn: asyncpg.Connection,
    row: asyncpg.Record | dict[str, Any],
    *,
    sealer: Any = None,
    is_owner: bool = False,
) -> str | None:
    """所有角色（含本人审批）都必须先通过的统一技术与风险分级审查门禁，严禁未审绕过。"""
    project = canonical_project(row.get("project"))
    repo = await _repo_info(conn, project)
    diff_text = ""
    if row.get("diff_excerpt_sealed"):
        use_sealer = sealer or (getattr(_STATE, "sealer", None) if _STATE is not None else None)
        if use_sealer is not None:
            try:
                diff_text = use_sealer.open(row["diff_excerpt_sealed"]) or ""
            except Exception:  # noqa: BLE001
                diff_text = ""
    return evaluate_merge_block_reason(
        row,
        diff_text=diff_text,
        sensitive_always_ask=bool(repo["sensitive_always_ask"]),
        is_owner=is_owner,
    )


async def direct_merge_block_reason(conn: asyncpg.Connection, row: asyncpg.Record | dict[str, Any], *, sealer: Any = None) -> str | None:
    """自动合并/非本人直接合并准入校验：既有物理/审批红线 + 统一技术与审查门禁独立同时生效。"""
    project = canonical_project(row.get("project"))
    repo = await _repo_info(conn, project)
    if row.get("is_sensitive"):
        if tech := await technical_merge_block_reason(conn, row, sealer=sealer, is_owner=False):
            return tech
        return str(row.get("sensitivity_reason") or "该交付单已标记为敏感改动，必须由本人在卡片上确认")
    if tech := await technical_merge_block_reason(conn, row, sealer=sealer, is_owner=False):
        return tech
    _, meta = _extract_meta(row.get("raw_evidence"))
    rp = meta.get("review_policy") if isinstance(meta.get("review_policy"), dict) else {}
    if rp.get("diff_truncated"):
        return "改动 diff 已被截断，无法自动排除敏感红线，请由本人在卡片上确认"
    if not await is_auto_merge_enabled(conn):
        return "自动合并总开关已关闭，请由本人在卡片上确认合并"
    if not repo["auto_merge_backend"]:
        return f"项目「{project}」未开放自动合并，必须由本人在卡片上确认"
    diff_text = ""
    if row.get("diff_excerpt_sealed"):
        use_sealer = sealer or (getattr(_STATE, "sealer", None) if _STATE is not None else None)
        if use_sealer is not None:
            try:
                diff_text = use_sealer.open(row["diff_excerpt_sealed"]) or ""
            except Exception:  # noqa: BLE001
                diff_text = ""
    is_sens, sens_reason = detect_sensitivity(
        project,
        _norm_files(row.get("files_changed")),
        diff_stat=str(row.get("diff_stat") or ""),
        diff=diff_text,
        sensitive_always_ask=bool(repo["sensitive_always_ask"]),
    )
    if is_sens:
        return sens_reason
    return None


async def merge_deliverable(
    conn: asyncpg.Connection,
    deliverable_id: int,
    *,
    actor: str,
    loop_client: Any = None,
    expected_head_sha: str = "",
    require_attempt_match: bool = False,
) -> dict[str, Any]:
    ev_row = await conn.fetchrow("SELECT event_id FROM dev_deliverables WHERE id=$1", int(deliverable_id))
    if ev_row is None:
        raise DeliverableNotFoundError(f"找不到交付单 #{deliverable_id}")
    ev_id = str(ev_row["event_id"] or "").strip()
    is_owner_actor = actor == "owner" or actor.startswith("owner:")
    exp_sha = str(expected_head_sha or "").strip()
    # 原子锁内完成门禁校验与 merging 状态流转，锁定发布提交号，防检查与发布之间并发换头或状态变更
    async with conn.transaction():
        if ev_id:
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('dev_deliverable:' || $1))", ev_id)
        row = await conn.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1 FOR UPDATE", int(deliverable_id))
        if row is None:
            raise DeliverableNotFoundError(f"找不到交付单 #{deliverable_id}")
        prev_state = str(row["state"] or "")
        if prev_state not in ACTIONABLE_STATES:
            raise DeliverableConflictError(f"交付单 #{deliverable_id} 当前状态为 {prev_state}，不能发起合并")
        if not row["branch"]:
            raise DeliverableError("该交付单没有可合并的分支")
        locked_head_sha = str(row["head_sha"] or "").strip()
        if exp_sha and locked_head_sha != exp_sha:
            raise DeliverableConflictError(
                f"交付单 #{deliverable_id} 当前提交（{locked_head_sha[:12] or '空'}）与请求发布提交（{exp_sha[:12]}）不一致，已阻止合并"
            )
        if is_owner_actor:
            if tech_block := await technical_merge_block_reason(conn, row, is_owner=True):
                raise DeliverableConflictError(tech_block)
        else:
            if block := await direct_merge_block_reason(conn, row):
                raise DeliverableConflictError(block)
        _, meta = _extract_meta(row["raw_evidence"])
        attempt = int(meta.get("merge_attempt") or 0) + 1
        repo = await _repo_info(conn, str(row["project"] or ""))
        item = await transition(
            conn, int(deliverable_id), "merging",
            meta_patch={
                "merge_actor": actor,
                "merge_attempt": attempt,
                "merging_head_sha": locked_head_sha,
                "merge_attempt_required": bool(require_attempt_match),
            },
            allowed_from=frozenset({prev_state}),
            emit_event=False,
        )
    try:
        streams.publish_space_event(
            "resource_changed",
            {"collection": "deliverables", "id": int(deliverable_id), "state": "merging", "project": item["project"]},
        )
    except Exception:  # noqa: BLE001
        log.debug("t3_dispatch: SSE 广播跳过 (#%s -> merging)", deliverable_id, exc_info=True)
    if loop_client is None:
        return item
    payload = {
        "action": "merge",
        "deliverable_id": int(deliverable_id),
        "event_id": item["event_id"],
        "project": item["project"],
        "repo_path": repo["repo_path"],
        "test_cmd": repo["test_cmd"],
        "deploy_cmd": repo["deploy_cmd"],
        "rules_note": repo["rules_note"],
        "push_github": True,
        "branch": item["branch"],
        "base_sha": item["base_sha"],
        "head_sha": locked_head_sha,
        "files_changed": item["files_changed"],
        "worktree_path": str(meta.get("worktree_path") or ""),
        "attempt": attempt,
        "auto_merged": actor.startswith("auto:"),
        "owner_approved": is_owner_actor,
    }
    try:
        await _emit_loop(
            loop_client,
            "butler.dev.merge",
            f"dev-merge-{deliverable_id}-a{attempt}-{int(datetime.now(timezone.utc).timestamp())}",
            payload,
            subject=f"deliverable:{deliverable_id}",
            summary=f"采纳上线 · {item['project']}：{item['title'][:80]}",
        )
    except Exception as exc:
        await transition(
            conn,
            int(deliverable_id),
            prev_state,
            meta_patch={"status_reason": f"未能发往中台上线：{str(exc)[:200]}"},
            allowed_from=frozenset({"merging"}),
        )
        raise
    return item


async def revise_deliverable(
    conn: asyncpg.Connection,
    deliverable_id: int,
    *,
    feedback: str,
    actor: str,
    loop_client: Any = None,
    extra_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    fb = (feedback or "").strip()
    if not fb:
        raise DeliverableError("请写清楚要重改什么")
    row = await conn.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", int(deliverable_id))
    if row is None:
        raise DeliverableNotFoundError(f"找不到交付单 #{deliverable_id}")
    prev_state = str(row["state"] or "")
    if prev_state not in ACTIONABLE_STATES:
        raise DeliverableConflictError(f"交付单 #{deliverable_id} 当前状态为 {prev_state}，不能发起重改")
    _, meta = _extract_meta(row["raw_evidence"])
    rev_round = int(meta.get("revise_round") or 0) + 1
    repo = await _repo_info(conn, str(row["project"] or ""))
    item = await transition(
        conn, int(deliverable_id), "revising",
        meta_patch={"last_feedback": fb[:1000], "revise_actor": actor, "revise_round": rev_round, **(extra_meta or {})},
        allowed_from=ACTIONABLE_STATES,
    )
    if loop_client is None:
        return item
    payload = {
        "action": "revise",
        "mode": "revise",
        "deliverable_id": int(deliverable_id),
        "event_id": item["event_id"],
        "project": item["project"],
        "repo_path": repo["repo_path"],
        "test_cmd": repo["test_cmd"],
        "title": item["title"],
        "branch": item["branch"],
        "base_sha": item["base_sha"],
        "head_sha": item["head_sha"],
        "worktree_path": str(meta.get("worktree_path") or ""),
        "t3_thread_id": str(meta.get("t3_thread_id") or ""),
        "coder_hand": item["coder_hand"],
        "feedback": fb,
        "task": fb,
        "revise_round": rev_round,
        "attempt": rev_round,
    }
    try:
        await _emit_loop(
            loop_client,
            "butler.dispatch.worktree-revise",
            f"dev-revise-{deliverable_id}-r{rev_round}-{int(datetime.now(timezone.utc).timestamp())}",
            payload,
            subject=f"deliverable:{deliverable_id}",
            summary=f"让它重改 · {item['project']}：{item['title'][:80]}",
        )
    except Exception as exc:
        await transition(conn, int(deliverable_id), prev_state, meta_patch={"status_reason": f"未能发往中台重改：{str(exc)[:200]}"})
        raise
    return item


async def revert_deliverable(conn: asyncpg.Connection, deliverable_id: int, *, actor: str, reason: str = "", loop_client: Any = None) -> dict[str, Any]:
    row = await conn.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", int(deliverable_id))
    if row is None:
        raise DeliverableNotFoundError(f"找不到交付单 #{deliverable_id}")
    prev_state = str(row["state"] or "")
    if prev_state not in ("deployed", "merged"):
        raise DeliverableConflictError(f"交付单 #{deliverable_id} 尚未上线（当前 {prev_state}），无法撤回")
    if not row["deployed_sha"]:
        raise DeliverableError("缺少已上线提交号 deployed_sha，无法自动撤回")
    repo = await _repo_info(conn, str(row["project"] or ""))
    item = await transition(
        conn, int(deliverable_id), "reverting",
        meta_patch={"revert_actor": actor, "revert_reason": (reason or "")[:300]},
        allowed_from=frozenset({"deployed", "merged"}),
    )
    if loop_client is None:
        return item
    payload = {
        "action": "revert",
        "deliverable_id": int(deliverable_id),
        "project": item["project"],
        "repo_path": repo["repo_path"],
        "deploy_cmd": repo["deploy_cmd"],
        "target_sha": item["deployed_sha"],
        "deployed_sha": item["deployed_sha"],
        "pre_deploy_sha": item["pre_deploy_sha"],
        "owner_approved": True,
    }
    try:
        await _emit_loop(
            loop_client,
            "butler.dev.revert",
            f"dev-revert-{deliverable_id}-{int(datetime.now(timezone.utc).timestamp())}",
            payload,
            subject=f"deliverable:{deliverable_id}",
            summary=f"撤回上线 · {item['project']}：{item['title'][:80]}",
        )
    except Exception as exc:
        await transition(conn, int(deliverable_id), prev_state, meta_patch={"status_reason": f"未能发往中台撤回：{str(exc)[:200]}"})
        raise
    return item


async def dispatch_deliverable_action(
    conn: asyncpg.Connection,
    *,
    action: str,
    item_id: int,
    actor: str,
    loop_client: Any = None,
    sealer: Any = None,
    summary: str = "",
    task: str = "",
    detail: str = "",
    to: str = "",
    outcome: str = "",
    verify_spec: dict[str, Any] | None = None,
    trusted_coordinator: bool = False,
) -> dict[str, Any]:
    """统一执行 nijika_dispatch_op 的交付单操作（merge/revise/revert/discard/review）。"""
    target_did = int(item_id)
    exists_direct = await conn.fetchval("SELECT 1 FROM dev_deliverables WHERE id = $1", target_did)
    if not exists_direct:
        by_item = await conn.fetchval(
            "SELECT id FROM dev_deliverables WHERE item_id = $1 ORDER BY id DESC LIMIT 1",
            target_did,
        )
        if by_item is not None:
            target_did = int(by_item)
    if action == "merge":
        return await merge_deliverable(conn, target_did, actor=actor, loop_client=loop_client)
    if action == "revise":
        return await revise_deliverable(conn, target_did, feedback=summary or task or detail, actor=actor, loop_client=loop_client)
    if action == "revert":
        return await revert_deliverable(conn, target_did, actor=actor, reason=summary or detail, loop_client=loop_client)
    if action == "review":
        spec = verify_spec if isinstance(verify_spec, dict) else {}
        return await record_deliverable_review(
            conn,
            target_did,
            reviewer_hand=str(spec.get("reviewer_hand") or to or ""),
            verdict=str(spec.get("verdict") or spec.get("review_verdict") or outcome or ""),
            head_sha=str(spec.get("head_sha") or ""),
            scope=str(spec.get("scope") or spec.get("review_scope") or ""),
            objective=str(spec.get("objective") or spec.get("verification_goal") or summary or ""),
            review_id=str(spec.get("review_id") or spec.get("review_run_id") or ""),
            blocking_issues=spec.get("blocking_issues") if isinstance(spec.get("blocking_issues"), list) else None,
            non_blocking_notes=spec.get("non_blocking_notes") if isinstance(spec.get("non_blocking_notes"), list) else None,
            verified_blocker_ids=spec.get("verified_blocker_ids") if isinstance(spec.get("verified_blocker_ids"), list) else None,
            note=str(spec.get("note") or detail or summary or ""),
            actor=actor,
            sealer=sealer,
            trusted_coordinator=trusted_coordinator,
        )
    return await discard_deliverable(conn, target_did, actor=actor, reason=summary or detail, loop_client=loop_client)


async def request_deliverable_review(
    conn: asyncpg.Connection,
    deliverable_id: int,
    *,
    actor: str,
    note: str = "",
    sealer: Any = None,
    bridge: Any = None,
) -> dict[str, Any]:
    """为未审交付单登记排审/请求独立复查并唤醒虹夏安排异构审查（不跳过门禁、不推进至 ready）。"""
    row = await conn.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", int(deliverable_id))
    if row is None:
        raise DeliverableNotFoundError(f"找不到交付单 #{deliverable_id}")
    cur_state = str(row["state"] or "")
    reviewable = AWAITING_STATES | frozenset({"needs_fix"})
    if cur_state not in reviewable:
        raise DeliverableConflictError(f"交付单 #{deliverable_id} 当前状态为 {cur_state}，不能排审")
    head_sha = str(row["head_sha"] or "").strip()
    if not head_sha:
        raise DeliverableError(f"交付单 #{deliverable_id} 缺少当前提交号（head_sha），请先补齐提交后再排审")
    if await technical_merge_block_reason(conn, row, sealer=sealer, is_owner=True) is None:
        raise DeliverableConflictError(f"交付单 #{deliverable_id} 已通过当前提交的审查门禁，可直接采纳，无需重复排审")
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    clean_note = str(note or "").strip()[:400]
    item = await transition(
        conn,
        int(deliverable_id),
        cur_state,
        meta_patch={
            "review_requested_at": now_iso,
            "review_requested_by": str(actor or "")[:60],
            "review_requested_sha": head_sha,
            **({"review_request_note": clean_note} if clean_note else {}),
        },
        allowed_from=frozenset({cur_state}),
    )
    enqueued = False
    br = bridge or _BRIDGE
    use_sealer = sealer or (getattr(_STATE, "sealer", None) if _STATE is not None else None)
    if use_sealer is not None and br is not None:
        dedup_key = f"request_review:{int(deliverable_id)}:{head_sha[:16]}"[:120]
        already = await conn.fetchval(
            "SELECT id FROM nijika_inbox WHERE task_kind = 'hand_callback' AND payload->'context'->>'dedup_key' = $1 LIMIT 1",
            dedup_key,
        )
        if not already:
            prompt = (
                f"【工坊排审请求】交付单 #{item['id']}「{item['title']}」（项目：{item['project']}，分支：{item['branch'] or '-'}，提交：{head_sha[:12]}，编码手：{item['coder_hand']}）。\n"
                f"当前未满足合并门禁：{item.get('merge_block_reason') or item.get('status_reason') or '尚未完成独立审查'}。\n"
                + (f"补充说明：{clean_note}\n" if clean_note else "")
                + "请安排与编码手不同家族的独立审查会话（严禁自审），针对当前提交 head_sha 核查后通过 review 接口回写结论。"
            )
            tid = await br.enqueue_task(
                conn,
                use_sealer,
                task_kind="hand_callback",
                prompt=prompt,
                sender="workshop:request-review",
                priority="high",
                job="hands",
                context={
                    "dedup_key": dedup_key,
                    "deliverable_id": int(item["id"]),
                    "project": item["project"],
                    "head_sha": head_sha,
                    "tell": True,
                },
                persist_history=True,
            )
            if tid is not None:
                br.notify_inbox_wakeup()
                enqueued = True
    return {"item": item, "enqueued": enqueued}


async def discard_deliverable(conn: asyncpg.Connection, deliverable_id: int, *, actor: str, reason: str = "", loop_client: Any = None) -> dict[str, Any]:
    row = await conn.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", int(deliverable_id))
    if row is None:
        raise DeliverableNotFoundError(f"找不到交付单 #{deliverable_id}")
    if row["state"] in CLOSED_STATES:
        return format_deliverable(row)
    out = await transition(conn, int(deliverable_id), "discarded", meta_patch={"discard_actor": actor, "discard_reason": (reason or "")[:300]})
    await _sync_linked_item(conn, out, notify_nijika=False)
    return out


async def _notify_nijika_stalled_deliverable(
    conn: asyncpg.Connection,
    sealer: Any,
    deliv: dict[str, Any],
    reason: str,
    *,
    bridge: Any = None,
) -> bool:
    """交付单停滞且自动重试无果时，幂等叫醒虹夏：自己查明重做或向用户汇报卡点。"""
    br = bridge or _BRIDGE
    if sealer is None or br is None:
        return False
    did = int(deliv["id"])
    dedup_key = f"stalled_deliverable:{did}:{deliv.get('state')}:{deliv.get('updated_at') or ''}"[:120]
    already = await conn.fetchval(
        "SELECT id FROM nijika_inbox WHERE task_kind = 'hand_callback' AND payload->'context'->>'dedup_key' = $1 LIMIT 1",
        dedup_key,
    )
    if already:
        return False
    prompt = (
        f"【后台任务停滞提醒】交付单 #{did}「{deliv.get('title') or ''}」（项目：{deliv.get('project') or ''}，分支：{deliv.get('branch') or '-'}）卡住了：{reason}。\n"
        "请立刻核查现场：\n"
        "1. 若是可自动修复的冲突、测试或合并问题，直接调 dispatch(op='revise' / 'merge') 重做推进，不用打扰 kumo；\n"
        "2. 若已有更新版本覆盖或确实废掉，调 dispatch(op='discard') 清理掉，别让旧单一直挂着；\n"
        "3. 若卡在需要 kumo 拍板或人工介入的问题，直接把卡在哪、需要他做什么简洁说给他。"
    )
    tid = await br.enqueue_task(
        conn,
        sealer,
        task_kind="hand_callback",
        prompt=prompt,
        sender="watch:stalled",
        priority="high",
        job="hands",
        context={
            "dedup_key": dedup_key,
            "deliverable_id": did,
            "project": deliv.get("project") or "",
            "tell": True,
        },
        persist_history=True,
    )
    if tid is not None:
        br.notify_inbox_wakeup()
        return True
    return False


async def sweep_stalled_dispatches(
    conn: asyncpg.Connection,
    *,
    sealer: Any = None,
    loop_client: Any = None,
    bridge: Any = None,
    max_age_hours: int | None = None,
    merge_stall_minutes: int = 25,
    work_stall_minutes: int = 60,
    dispatch_stall_minutes: int = 45,
) -> dict[str, int]:
    """巡检卡住的交付单与派活：先补齐漏关联与自动重跑一次，仍无回音则标失败并叫醒虹夏重做或汇报。"""
    br = bridge or _BRIDGE
    if max_age_hours is not None:
        merge_stall_minutes = int(max_age_hours) * 60
        work_stall_minutes = int(max_age_hours) * 60
        dispatch_stall_minutes = int(max_age_hours) * 60

    counts = {"reconciled": 0, "retried": 0, "failed": 0, "notified": 0}
    now = datetime.now(timezone.utc)
    t3_snap = await get_fresh_t3_active_threads(conn)
    live_t3 = [t for t in (t3_snap.get("threads") or []) if isinstance(t, dict)]

    def _has_live_t3(t3_tid: str = "", branch: str = "", event_id: str = "") -> bool:
        slug = re.sub(r"[^A-Za-z0-9._-]", "", event_id or "")[:48]
        for t in live_t3:
            if t3_tid and str(t.get("thread_id") or "") == t3_tid:
                return True
            if branch and str(t.get("branch") or "") == branch:
                return True
            if slug and t.get("is_dispatch") and (
                slug in str(t.get("branch") or "")
                or slug in str(t.get("workspace") or "")
                or slug in str(t.get("title") or "")
            ):
                return True
        return False

    # 1) 补齐同 event_id 已有交付单但尚未同步 exec 的派活，消除假停滞
    open_items = await conn.fetch(
        """SELECT id, exec, coalesce(decided_at, created_at) AS ref_at FROM butler_items
           WHERE atype LIKE 'dispatch%'
             AND (status='running' OR (status='accepted' AND coalesce(exec->>'state','') IN ('','queued','sent','running')))
           ORDER BY id DESC LIMIT 40"""
    )
    for it in open_items:
        ex = _decode_json(it["exec"], {})
        eid = str(ex.get("event_id") or "").strip()
        if eid:
            dv_row = await conn.fetchrow("SELECT * FROM dev_deliverables WHERE event_id=$1 ORDER BY id DESC LIMIT 1", eid)
            if dv_row is not None:
                fmt = format_deliverable(dv_row)
                await _sync_linked_item(conn, {**fmt, "item_id": int(it["id"])}, sealer=sealer, notify_nijika=False, bridge=br)
                counts["reconciled"] += 1
                continue
        ref_at = it["ref_at"]
        if ref_at is None or (now - ref_at) < timedelta(minutes=dispatch_stall_minutes):
            continue
        if ex.get("run_failure"):
            continue
        if _has_live_t3(str(ex.get("t3_thread_id") or ""), str(ex.get("branch") or ""), eid):
            continue
        has_rep = await conn.fetchval("SELECT 1 FROM hand_reports WHERE item_id=$1 LIMIT 1", int(it["id"]))
        if has_rep:
            continue
        age_m = int((now - ref_at).total_seconds() // 60)
        reason = f"派出去已经 {age_m} 分钟未收到任何进度和结果"
        await set_dispatch_exec_state(
            conn,
            int(it["id"]),
            state="needs_review",
            exec_patch={"run_failure": {"kind": "stalled", "reason": reason, "at": now.isoformat(timespec="seconds")}},
            only_if_unverified=True,
        )
        counts["failed"] += 1
        if sealer is not None and br is not None:
            try:
                tid = await br.on_hand_item_settled(
                    conn, sealer, int(it["id"]), report_excerpt=reason, source="watch:stalled",
                )
                if tid is not None:
                    br.notify_inbox_wakeup()
                    counts["notified"] += 1
            except Exception:  # noqa: BLE001
                log.warning("t3_dispatch: 停滞派活唤醒虹夏失败 (#%s)", it["id"], exc_info=True)

    # 2) 巡检卡在 running / revising / merging / reverting 的交付单
    rows = await conn.fetch(
        """SELECT * FROM dev_deliverables
           WHERE state IN ('running', 'revising', 'merging', 'reverting')
           ORDER BY updated_at ASC LIMIT 30"""
    )
    for r in rows:
        did = int(r["id"])
        st = str(r["state"] or "")
        upd = r["updated_at"]
        if upd is None:
            continue
        limit_min = merge_stall_minutes if st in ("merging", "reverting") else work_stall_minutes
        if (now - upd) < timedelta(minutes=limit_min):
            continue
        _, meta = _extract_meta(r["raw_evidence"])
        if st in ("running", "revising") and _has_live_t3(str(meta.get("t3_thread_id") or ""), str(r["branch"] or ""), str(r["event_id"] or "")):
            continue

        # merging 卡住且尚未自动重发过：先校验门禁与自动合并条件，未过审绝不偷偷推成 ready 或重合
        retried_to_ready = False
        if (
            st == "merging"
            and loop_client is not None
            and r["branch"]
            and not r["is_sensitive"]
            and int(r["test_failed"] or 0) == 0
            and int(meta.get("auto_stall_retry") or 0) < 1
        ):
            retry_block = await direct_merge_block_reason(conn, {**dict(r), "state": "ready"}, sealer=sealer)
            if retry_block is None:
                try:
                    await transition(
                        conn,
                        did,
                        "ready",
                        allowed_from=frozenset({"merging"}),
                        meta_patch={"auto_stall_retry": int(meta.get("auto_stall_retry") or 0) + 1},
                    )
                    retried_to_ready = True
                    await merge_deliverable(conn, did, actor="auto:stall-retry", loop_client=loop_client)
                    counts["retried"] += 1
                    continue
                except DeliverableConflictError:
                    # 并发已被回执推至新状态（如已上线 deployed），跳过不覆盖也不中断整轮巡检
                    continue
                except Exception as exc:  # noqa: BLE001
                    log.warning("t3_dispatch: 停滞合并自动重试失败 (#%s): %s", did, exc)
            else:
                log.info("t3_dispatch: 停滞合并单 #%s 未满足自动合并门禁，跳过自动重试：%s", did, retry_block)

        age_m = int((now - upd).total_seconds() // 60)
        sw = words.state_words(st)
        reason = f"{sw.short}超过 {age_m} 分钟无回音，已停止等待并转交处理"
        auto_evolve = is_self_evolve_deliverable(r) and not bool(r.get("is_sensitive"))
        to_st = "discarded" if auto_evolve else "failed"
        allowed_fail_from = frozenset({st, "ready"}) if retried_to_ready else frozenset({st})
        try:
            failed_item = await transition(
                conn,
                did,
                to_st,
                allowed_from=allowed_fail_from,
                meta_patch={"status_reason": reason},
            )
        except DeliverableConflictError:
            continue
        counts["failed"] += 1
        notify_bg = not is_self_evolve_deliverable(r)
        await _sync_linked_item(conn, failed_item, sealer=sealer, notify_nijika=notify_bg, excerpt=reason, bridge=br)
        if notify_bg:
            if failed_item.get("item_id") is None:
                if await _notify_nijika_stalled_deliverable(conn, sealer, failed_item, reason, bridge=br):
                    counts["notified"] += 1
            elif sealer is not None and br is not None:
                counts["notified"] += 1
    return counts


def _is_automated_t3_thread(entry: dict[str, Any]) -> bool:
    title = str(entry.get("title") or "").strip()
    return any(title.startswith(p) for p in _AUTOMATED_T3_PREFIXES)


async def save_t3_active_threads(conn: asyncpg.Connection, *, host: str, threads: list[dict[str, Any]], actor: str) -> dict[str, Any]:
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    clean: list[dict[str, Any]] = []
    for t in threads[:80]:
        if not isinstance(t, dict):
            continue
        clean.append({
            "thread_id": str(t.get("thread_id") or "")[:80],
            "title": str(t.get("title") or "")[:160],
            "project": canonical_project(t.get("project") or ""),
            "workspace": str(t.get("workspace") or "")[:240],
            "branch": str(t.get("branch") or "")[:120],
            "status": str(t.get("status") or "running")[:32],
            "host": host[:64],
            "is_dispatch": bool(t.get("is_dispatch")) or _is_automated_t3_thread(t),
        })
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('settings:' || $1))", T3_ACTIVE_SETTING_KEY)
        raw = await conn.fetchval("SELECT value FROM settings WHERE key=$1 FOR UPDATE", T3_ACTIVE_SETTING_KEY)
        store = _decode_json(raw, {})
        if not isinstance(store, dict):
            store = {}
        store[host[:64]] = {"sampled_at": now_iso, "threads": clean}
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
               ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
            T3_ACTIVE_SETTING_KEY, json.dumps(store, ensure_ascii=False), actor[:60],
        )
    return {"host": host[:64], "sampled_at": now_iso, "threads": clean}


async def get_fresh_t3_active_threads(conn: asyncpg.Connection, *, ttl: timedelta = T3_ACTIVE_TTL) -> dict[str, Any]:
    raw = await conn.fetchval("SELECT value FROM settings WHERE key=$1", T3_ACTIVE_SETTING_KEY)
    store = _decode_json(raw, {})
    now = datetime.now(timezone.utc)
    threads: list[dict[str, Any]] = []
    hosts: dict[str, str] = {}
    if isinstance(store, dict):
        for host, rec in store.items():
            if not isinstance(rec, dict):
                continue
            try:
                ts = datetime.fromisoformat(str(rec.get("sampled_at") or "").replace("Z", "+00:00"))
            except ValueError:
                continue
            if now - ts <= ttl:
                hosts[str(host)] = str(rec.get("sampled_at"))
                for t in rec.get("threads") or []:
                    if isinstance(t, dict):
                        threads.append(t)
    return {"sampled_at": now.isoformat(timespec="seconds"), "hosts": hosts, "threads": threads}


async def find_conflicting_t3_threads(conn: asyncpg.Connection, *, project: str) -> list[dict[str, Any]]:
    canon = canonical_project(project)
    snap = await get_fresh_t3_active_threads(conn)
    hits = [t for t in snap["threads"] if not t.get("is_dispatch") and canonical_project(t.get("project")) == canon]
    try:
        sealer = getattr(_STATE, "sealer", None) if _STATE is not None else None
        seen = {str(h.get("thread_id") or "") for h in hits}
        for mt in await workshop_state.find_active_manual_conflicts(conn, sealer, canon):
            if mt["thread_id"] not in seen:
                hits.append(mt)
                seen.add(mt["thread_id"])
    except Exception:  # noqa: BLE001
        pass
    return hits


def _json_resp(status: int, data: dict[str, Any]) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})


async def api_list_deliverables(request: Request, who: Principal) -> Response:
    st = _get_state()
    q = request.query_params
    project = (q.get("project") or "").strip() or None
    raw_state = (q.get("state") or "").strip()
    states = [s.strip() for s in raw_state.split(",") if s.strip()] if raw_state else None
    include_closed = q.get("include_closed", "").lower() in ("1", "true", "yes")
    limit = int(q.get("limit") or 40)
    async with st.pool.acquire() as conn:
        out = await list_deliverables(conn, project=project, states=states, include_closed=include_closed, limit=limit)
    return _json_resp(200, out)


async def api_deliverable_detail(request: Request, who: Principal) -> Response:
    st = _get_state()
    did = int(request.path_params["deliverable_id"])
    async with st.pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", did)
    if row is None:
        raise DeliverableNotFoundError(f"找不到交付单 #{did}")
    diff_text = ""
    if row["diff_excerpt_sealed"] and getattr(st, "sealer", None) is not None:
        try:
            diff_text = st.sealer.open(row["diff_excerpt_sealed"])
        except Exception:  # noqa: BLE001
            diff_text = ""
    return _json_resp(200, {"ok": True, "deliverable": format_deliverable(row), "diff": diff_text})


async def api_set_auto_merge(request: Request, who: Principal) -> Response:
    body = await _HC._body(request)
    if "auto_merge" not in body and "enabled" not in body:
        raise DeliverableError("请传 auto_merge: true/false")
    enabled = bool(body["auto_merge"] if "auto_merge" in body else body["enabled"])
    async with _get_state().pool.acquire() as conn:
        val = await set_auto_merge_enabled(conn, enabled, who.actor)
    return _json_resp(200, {"ok": True, "auto_merge": val})


async def api_merge_deliverable(request: Request, who: Principal) -> Response:
    st = _get_state()
    body = await _HC._body(request)
    expected_head_sha = str(body.get("expected_head_sha") or body.get("head_sha") or "").strip()
    async with st.pool.acquire() as conn:
        item = await merge_deliverable(
            conn,
            int(request.path_params["deliverable_id"]),
            actor=who.actor,
            loop_client=st.loop,
            expected_head_sha=expected_head_sha,
        )
    return _json_resp(200, {"ok": True, "item": item})


async def api_revise_deliverable(request: Request, who: Principal) -> Response:
    st = _get_state()
    body = await _HC._body(request)
    fb = str(body.get("feedback") or body.get("note") or body.get("reason") or body.get("text") or "").strip()
    async with st.pool.acquire() as conn:
        item = await revise_deliverable(conn, int(request.path_params["deliverable_id"]), feedback=fb, actor=who.actor, loop_client=st.loop)
    return _json_resp(200, {"ok": True, "item": item})


async def api_revert_deliverable(request: Request, who: Principal) -> Response:
    st = _get_state()
    body = await _HC._body(request)
    reason = str(body.get("reason") or body.get("note") or "").strip()
    async with st.pool.acquire() as conn:
        item = await revert_deliverable(conn, int(request.path_params["deliverable_id"]), actor=who.actor, reason=reason, loop_client=st.loop)
    return _json_resp(200, {"ok": True, "item": item})


async def api_discard_deliverable(request: Request, who: Principal) -> Response:
    st = _get_state()
    body = await _HC._body(request)
    reason = str(body.get("reason") or body.get("note") or "").strip()
    async with st.pool.acquire() as conn:
        item = await discard_deliverable(conn, int(request.path_params["deliverable_id"]), actor=who.actor, reason=reason, loop_client=st.loop)
    return _json_resp(200, {"ok": True, "item": item})


async def api_request_review_deliverable(request: Request, who: Principal) -> Response:
    st = _get_state()
    body = await _HC._body(request)
    note = str(body.get("note") or body.get("reason") or "").strip()
    async with st.pool.acquire() as conn:
        res = await request_deliverable_review(
            conn,
            int(request.path_params["deliverable_id"]),
            actor=who.actor,
            note=note,
            sealer=st.sealer,
        )
    return _json_resp(200, {"ok": True, **res})


async def api_review_deliverable(request: Request, who: Principal) -> Response:
    st = _get_state()
    body = await _HC._body(request)
    is_trusted = can_nijika(who)
    async with st.pool.acquire() as conn:
        item = await record_deliverable_review(
            conn,
            int(request.path_params["deliverable_id"]),
            reviewer_hand=str(body.get("reviewer_hand") or ""),
            verdict=str(body.get("verdict") or body.get("review_verdict") or ""),
            head_sha=str(body.get("head_sha") or ""),
            scope=str(body.get("scope") or body.get("review_scope") or ""),
            objective=str(body.get("objective") or body.get("verification_goal") or ""),
            review_id=str(body.get("review_id") or body.get("review_run_id") or ""),
            blocking_issues=body.get("blocking_issues") if isinstance(body.get("blocking_issues"), list) else None,
            non_blocking_notes=body.get("non_blocking_notes") if isinstance(body.get("non_blocking_notes"), list) else None,
            verified_blocker_ids=body.get("verified_blocker_ids") if isinstance(body.get("verified_blocker_ids"), list) else None,
            note=str(body.get("note") or body.get("review_note") or ""),
            actor=who.actor,
            sealer=st.sealer,
            trusted_coordinator=is_trusted,
        )
    return _json_resp(200, {"ok": True, "item": item})


async def api_connector_dev_deliverable(request: Request, who: Principal) -> Response:
    st = _get_state()
    body = await _HC._body(request)
    is_trusted = can_nijika(who)
    async with st.pool.acquire() as conn:
        out = await handle_dev_report_payload(
            conn, body, actor=who.actor, loop_client=st.loop, sealer=st.sealer, trusted_coordinator=is_trusted,
        )
    return _json_resp(200, {"ok": True, "result": out})


async def api_get_t3_active(request: Request, who: Principal) -> Response:
    async with _get_state().pool.acquire() as conn:
        snap = await get_fresh_t3_active_threads(conn)
    return _json_resp(200, {"ok": True, **snap})


async def api_post_t3_active(request: Request, who: Principal) -> Response:
    body = await _HC._body(request)
    host = str(body.get("host") or "").strip()
    threads = body.get("threads")
    if not host or not isinstance(threads, list):
        raise DeliverableError("需要 host 与 threads 列表")
    async with _get_state().pool.acquire() as conn:
        saved = await save_t3_active_threads(conn, host=host, threads=threads, actor=who.actor)
    return _json_resp(200, {"ok": True, "host": saved["host"], "sampled_at": saved["sampled_at"], "count": len(saved["threads"])})


def routes(hc: Any) -> list[Route]:
    global _HC
    _HC = hc
    hc.register_error(DeliverableNotFoundError, 404, "not_found")
    hc.register_error(DeliverableConflictError, 409, "conflict")
    hc.register_error(DeliverableError, 400, "invalid")
    read_api = hc.api("read")
    owner_write_api = hc.api("write", allow=lambda w: w.kind == "owner", allow_hint="需要本人登录")
    review_api = hc.api(("nijika", "write"), allow=can_nijika, allow_hint="独立审查登记需要本人登录或虹夏（nijika）受控作用域")
    t3_probe_write_api = hc.api("write", audit_writes=False)
    write_api = hc.api("write")
    return [
        Route("/api/dev/deliverables", read_api(api_list_deliverables), methods=["GET"]),
        Route("/api/dev/deliverables/{deliverable_id:int}/detail", read_api(api_deliverable_detail), methods=["GET"]),
        Route("/api/dev/t3-active", read_api(api_get_t3_active), methods=["GET"]),
        Route("/api/dev/t3-active", t3_probe_write_api(api_post_t3_active), methods=["POST"]),
        Route("/api/dev/auto-merge", owner_write_api(api_set_auto_merge), methods=["POST"]),
        Route("/api/dev/deliverables/{deliverable_id:int}/merge", owner_write_api(api_merge_deliverable), methods=["POST"]),
        Route("/api/dev/deliverables/{deliverable_id:int}/revise", owner_write_api(api_revise_deliverable), methods=["POST"]),
        Route("/api/dev/deliverables/{deliverable_id:int}/revert", owner_write_api(api_revert_deliverable), methods=["POST"]),
        Route("/api/dev/deliverables/{deliverable_id:int}/discard", owner_write_api(api_discard_deliverable), methods=["POST"]),
        Route("/api/dev/deliverables/{deliverable_id:int}/request-review", owner_write_api(api_request_review_deliverable), methods=["POST"]),
        Route("/api/dev/deliverables/{deliverable_id:int}/review", review_api(api_review_deliverable), methods=["POST"]),
        Route("/api/connectors/dev-deliverable", write_api(api_connector_dev_deliverable), methods=["POST"]),
    ]
