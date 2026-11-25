"""极简 agent_host_15 T3 直连派活与交付模块（2026-11-23 阶段 1 重构，年轮 ）。

替代原 11 个官僚模块（worktree_ops / mission_drive / issue_autonomy / workshop_live /
devloop_state / gate_brief / handoff_notes / deliverable_http / review_pack / freshness /
nonretry_rejection，共 8,711 行）。

原则：
- 零数据库破坏：继续读写现有 dev_deliverables / project_repos / butler_items / settings 表，
  兼容历史遗留状态只读展示，绝不 DROP TABLE。
- 只守不可逆物理安全底线：生产敏感域（鉴权密钥/删库/账务核心）禁止自动上线，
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

from . import words
from .auth import Principal
from .hands import set_dispatch_exec_state

log = logging.getLogger("hakoniwa.t3_dispatch")

_STATE: Any = None
_BRIDGE: Any = None

AUTO_MERGE_KEY = "devloop.auto_merge"
T3_ACTIVE_SETTING_KEY = "t3.active_threads"
T3_ACTIVE_TTL = timedelta(minutes=10)
DEFAULT_CODER_HAND = "agy"

AWAITING_STATES = frozenset({"ready", "ready_unreviewed", "needs_fix", "conflict_blocked", "failed"})
OPEN_STATES = frozenset({"running", "revising", "merging", "reverting", *AWAITING_STATES})
CLOSED_STATES = frozenset({"deployed", "merged", "discarded", "reverted", "closed"})

PROJECT_ALIASES: dict[str, str] = {
    "hakoniwa": "箱庭",
    "箱庭": "箱庭",
    "nenrin": "年轮",
    "年轮": "年轮",
}

_SENSITIVE_PATH_RE = re.compile(
    r"(?:^|/)(?:auth\.py|seal\.py|config\.py|\.env|deploy/apply\.sh|deploy/push\.sh|migrations/.*drop)",
    re.I,
)
_SENSITIVE_PROJ_RE = re.compile(r"production|billing|payment", re.I)
_UI_EXT_RE = re.compile(r"\.(?:css|html|js|mjs|ts|tsx|jsx|vue|svelte|svg|webp|png)$", re.I)
_AUTOMATED_T3_PREFIXES = ("助手派活", "远程派活", "异构复查", "自动复查", "t3-run", "自进化")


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
    return [str(x).strip() for x in items if str(x or "").strip()]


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


def awaiting_owner(row: asyncpg.Record | dict[str, Any]) -> bool:
    """该交付单是否正在等用户本人点头（用于顶栏、台面、观测台统一口径）。"""
    return str(row.get("state") or "") in AWAITING_STATES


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
            "agy": "Antigravity",
            "devin-swe": "Devin SWE",
            "cursor-cli": "Cursor",
            "grok-cli": "Grok",
        }.get(coder, coder),
        "t3_thread_id": t3_thread_id,
        "state": state,
        "status_label": sw.label,
        "status_short": sw.short,
        "status_reason": str(meta.get("status_reason") or d.get("sensitivity_reason") or ""),
        "awaiting": awaiting,
        "can_merge": state in AWAITING_STATES and bool(d.get("branch")),
        "can_revise": state in AWAITING_STATES,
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
        "SELECT project, count(*) AS cnt FROM dev_deliverables WHERE state = ANY($1::text[]) GROUP BY project",
        sorted(AWAITING_STATES),
    )
    out: dict[str, int] = {}
    for r in rows:
        p = canonical_project(r["project"])
        out[p] = out.get(p, 0) + int(r["cnt"])
    return out


async def count_awaiting(conn: asyncpg.Connection) -> int:
    return int(await conn.fetchval(
        "SELECT count(*) FROM dev_deliverables WHERE state = ANY($1::text[])",
        sorted(AWAITING_STATES),
    ) or 0)


async def transition(
    conn: asyncpg.Connection,
    deliverable_id: int,
    to_state: str,
    *,
    summary: str | None = None,
    deployed_sha: str | None = None,
    pre_deploy_sha: str | None = None,
    meta_patch: dict[str, Any] | None = None,
    allowed_from: set[str] | frozenset[str] | None = None,
) -> dict[str, Any]:
    """dev_deliverables 唯一状态变更入口（后端规范 2）：锁行、校验来源状态、合并 meta、统一更新。"""
    async with conn.transaction():
        row = await conn.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1 FOR UPDATE", int(deliverable_id))
        if row is None:
            raise DeliverableNotFoundError(f"找不到交付单 #{deliverable_id}")
        cur_state = str(row["state"] or "")
        if allowed_from is not None and cur_state not in allowed_from:
            raise DeliverableConflictError(f"交付单 #{deliverable_id} 当前状态为 {cur_state}，不能流转到 {to_state}")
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
                   updated_at = now()
               WHERE id = $1
               RETURNING *""",
            int(deliverable_id),
            to_state,
            summary,
            deployed_sha,
            pre_deploy_sha,
            _pack_evidence(vis, meta),
        )
    return format_deliverable(updated)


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
    """把交付单状态同步回关联的 butler_items 派活记录，并在结案/失败/冲突时唤醒助手复核或接力。"""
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
            log.warning("t3_dispatch: 唤醒助手失败 (item_id=%s)", item_id, exc_info=True)


async def handle_dev_report_payload(
    conn: asyncpg.Connection,
    payload: dict[str, Any],
    *,
    actor: str = "cli:dev-report",
    loop_client: Any = None,
    sealer: Any = None,
    bridge: Any = None,
) -> dict[str, Any]:
    """统一接收 T3 开发交付（dev_deliverable）与上线/撤回回执（release_result）。"""
    kind = str(payload.get("kind") or ("release_result" if payload.get("outcome") else "dev_deliverable")).strip()
    if kind == "release_result":
        did = payload.get("deliverable_id")
        if did is None:
            raise DeliverableError("release_result 缺少 deliverable_id")
        outcome = str(payload.get("outcome") or "").strip().lower()
        state_map = {
            "deployed": "deployed",
            "merged": "deployed",
            "reverted": "reverted",
            "conflict": "conflict_blocked",
            "conflict_blocked": "conflict_blocked",
            "failed": "failed",
        }
        to_state = state_map.get(outcome)
        if not to_state:
            raise DeliverableError(f"未知的 release_result outcome: {outcome}")
        summary_txt = str(payload.get("summary") or "").strip() or None
        existing = await conn.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", int(did))
        if existing is None:
            raise DeliverableNotFoundError(f"找不到交付单 #{did}")
        cur_st = str(existing["state"] or "")
        if cur_st == to_state:
            return format_deliverable(existing)
        if to_state == "reverted":
            allowed_from: frozenset[str] = frozenset({"reverting", "deployed", "merged"})
        elif to_state == "deployed":
            allowed_from = OPEN_STATES
        else:
            allowed_from = OPEN_STATES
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
                **({"status_reason": summary_txt[:300]} if summary_txt and to_state in ("failed", "conflict_blocked") else {}),
            },
            allowed_from=allowed_from,
        )
        await _sync_linked_item(conn, out, sealer=sealer, notify_nijika=True, excerpt=summary_txt or "", bridge=bridge)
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
    diff_raw = str(payload.get("diff") or "")[:40000]
    tp = int(payload.get("test_passed") or 0)
    ts = int(payload.get("test_skipped") or 0)
    tf = int(payload.get("test_failed") or 0)
    coder = normalize_coder_hand(payload.get("coder_hand")) or DEFAULT_CODER_HAND
    shots = payload.get("screenshots") if isinstance(payload.get("screenshots"), list) else []
    touches_ui = bool(payload.get("touches_ui")) or detect_touches_ui(files)

    repo = await _repo_info(conn, project)
    sens_always = repo["sensitive_always_ask"]
    auto_proj = repo["auto_merge_backend"]
    is_sens, sens_reason = detect_sensitivity(project, files, diff_stat=diff_stat, diff=diff_raw, sensitive_always_ask=sens_always)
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

    meta = {k: payload[k] for k in ("t3_thread_id", "worktree_path") if payload.get(k)}
    meta["submitted_by"] = actor
    vis_ev = payload.get("evidence") if isinstance(payload.get("evidence"), list) else []
    raw_ev = _pack_evidence(vis_ev, meta)
    diff_sealed = sealer.seal(diff_raw) if (sealer is not None and diff_raw) else None

    state = "failed" if tf > 0 else "ready"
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
               reviewer_hand=EXCLUDED.reviewer_hand, review_verdict=EXCLUDED.review_verdict, review_note=EXCLUDED.review_note,
               touches_ui=EXCLUDED.touches_ui, is_sensitive=EXCLUDED.is_sensitive, sensitivity_reason=EXCLUDED.sensitivity_reason,
               screenshots=EXCLUDED.screenshots, state=EXCLUDED.state, raw_evidence=EXCLUDED.raw_evidence,
               coder_hand=EXCLUDED.coder_hand,
               diff_excerpt_sealed=COALESCE(EXCLUDED.diff_excerpt_sealed, dev_deliverables.diff_excerpt_sealed),
               updated_at=now()
           WHERE dev_deliverables.state NOT IN ('deployed', 'merged', 'discarded', 'reverted', 'closed')
           RETURNING *""",
        event_id,
        resolved_item_id,
        project, title, summary, str(payload.get("origin") or "t3-agent_host_15"),
        branch, str(payload.get("base_sha") or ""), str(payload.get("head_sha") or ""),
        files, diff_stat, tp, ts, tf,
        str(payload.get("reviewer_hand") or ""), str(payload.get("review_verdict") or ""),
        str(payload.get("review_note") or ""), touches_ui, is_sens, sens_reason,
        shots, state, raw_ev, coder, diff_sealed,
    )
    if row is None:
        existing = await conn.fetchrow("SELECT * FROM dev_deliverables WHERE event_id=$1 ORDER BY id DESC LIMIT 1", event_id)
        if existing is None:
            raise DeliverableError(f"交付单 {event_id} 写入失败")
        return format_deliverable(existing)
    out = format_deliverable(row)
    # 物理底线通过（非敏感、零失败零跳过、有变更且允许自动合入）：自动触发上线
    if (
        state == "ready"
        and not is_sens
        and auto_proj
        and tp > 0 and ts == 0 and tf == 0
        and branch
        and not bool(payload.get("skip_auto_merge"))
        and await is_auto_merge_enabled(conn)
        and loop_client is not None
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
    await _sync_linked_item(conn, out, sealer=sealer, notify_nijika=(state == "failed"), excerpt=summary, bridge=bridge)
    return out


async def direct_merge_block_reason(conn: asyncpg.Connection, row: asyncpg.Record | dict[str, Any], *, sealer: Any = None) -> str | None:
    """管家直接发起 dev_merge 的完整物理安全与自动合并准入校验（与 submit_deliverable 自动合入同一真源）。"""
    state = str(row.get("state") or "")
    if state != "ready":
        return f"交付单当前状态为 {state or 'unknown'}，必须由本人在卡片上确认合并"
    if not str(row.get("branch") or "").strip():
        return "该交付单没有可合并的分支"
    if int(row.get("test_passed") or 0) <= 0 or int(row.get("test_skipped") or 0) != 0 or int(row.get("test_failed") or 0) != 0:
        return "测试未通过或存在跳过的用例，禁止合并上线"
    if not await is_auto_merge_enabled(conn):
        return "自动合并总开关已关闭，请由本人在卡片上确认合并"
    project = canonical_project(row.get("project"))
    repo = await _repo_info(conn, project)
    if not repo["auto_merge_backend"]:
        return f"项目「{project}」未开放自动合并，必须由本人在卡片上确认"
    if row.get("is_sensitive"):
        return str(row.get("sensitivity_reason") or "该交付单已标记为敏感改动，必须由本人在卡片上确认")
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


async def merge_deliverable(conn: asyncpg.Connection, deliverable_id: int, *, actor: str, loop_client: Any = None) -> dict[str, Any]:
    row = await conn.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", int(deliverable_id))
    if row is None:
        raise DeliverableNotFoundError(f"找不到交付单 #{deliverable_id}")
    prev_state = str(row["state"] or "")
    if prev_state not in AWAITING_STATES:
        raise DeliverableConflictError(f"交付单 #{deliverable_id} 当前状态为 {prev_state}，不能发起合并")
    if not row["branch"]:
        raise DeliverableError("该交付单没有可合并的分支")
    _, meta = _extract_meta(row["raw_evidence"])
    attempt = int(meta.get("merge_attempt") or 0) + 1
    repo = await _repo_info(conn, str(row["project"] or ""))
    item = await transition(
        conn, int(deliverable_id), "merging",
        meta_patch={"merge_actor": actor, "merge_attempt": attempt},
        allowed_from=AWAITING_STATES,
    )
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
        "head_sha": item["head_sha"],
        "files_changed": item["files_changed"],
        "worktree_path": str(meta.get("worktree_path") or ""),
        "attempt": attempt,
        "auto_merged": actor.startswith("auto:"),
        "owner_approved": actor.startswith("owner") or actor == "owner",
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
        await transition(conn, int(deliverable_id), prev_state, meta_patch={"status_reason": f"未能发往中台上线：{str(exc)[:200]}"})
        raise
    return item


async def revise_deliverable(conn: asyncpg.Connection, deliverable_id: int, *, feedback: str, actor: str, loop_client: Any = None) -> dict[str, Any]:
    fb = (feedback or "").strip()
    if not fb:
        raise DeliverableError("请写清楚要重改什么")
    row = await conn.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", int(deliverable_id))
    if row is None:
        raise DeliverableNotFoundError(f"找不到交付单 #{deliverable_id}")
    prev_state = str(row["state"] or "")
    if prev_state not in AWAITING_STATES:
        raise DeliverableConflictError(f"交付单 #{deliverable_id} 当前状态为 {prev_state}，不能发起重改")
    _, meta = _extract_meta(row["raw_evidence"])
    rev_round = int(meta.get("revise_round") or 0) + 1
    repo = await _repo_info(conn, str(row["project"] or ""))
    item = await transition(
        conn, int(deliverable_id), "revising",
        meta_patch={"last_feedback": fb[:1000], "revise_actor": actor, "revise_round": rev_round},
        allowed_from=AWAITING_STATES,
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
    """交付单停滞且自动重试无果时，幂等叫醒助手：自己查明重做或向用户汇报卡点。"""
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
        "1. 若是可自动修复的冲突、测试或合并问题，直接调 dispatch(op='revise' / 'merge') 重做推进，不用打扰用户；\n"
        "2. 若已有更新版本覆盖或确实废掉，调 dispatch(op='discard') 清理掉，别让旧单一直挂着；\n"
        "3. 若卡在需要用户拍板或人工介入的问题，直接把卡在哪、需要做什么简洁说明。"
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
    """巡检卡住的交付单与派活：先补齐漏关联与自动重跑一次，仍无回音则标失败并叫醒助手重做或汇报。"""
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
                log.warning("t3_dispatch: 停滞派活唤醒助手失败 (#%s)", it["id"], exc_info=True)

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

        # merging 卡住且尚未自动重发过：自动重试一次真实合并，不白白干等（测试已有失败的不盲目重合）
        if (
            st == "merging"
            and loop_client is not None
            and r["branch"]
            and not r["is_sensitive"]
            and int(r["test_failed"] or 0) == 0
            and int(meta.get("auto_stall_retry") or 0) < 1
        ):
            try:
                await transition(conn, did, "ready", meta_patch={"auto_stall_retry": int(meta.get("auto_stall_retry") or 0) + 1})
                await merge_deliverable(conn, did, actor="auto:stall-retry", loop_client=loop_client)
                counts["retried"] += 1
                continue
            except Exception as exc:  # noqa: BLE001
                log.warning("t3_dispatch: 停滞合并自动重试失败 (#%s): %s", did, exc)

        age_m = int((now - upd).total_seconds() // 60)
        sw = words.state_words(st)
        reason = f"{sw.short}超过 {age_m} 分钟无回音，已停止等待并转交处理"
        failed_item = await transition(conn, did, "failed", meta_patch={"status_reason": reason})
        counts["failed"] += 1
        await _sync_linked_item(conn, failed_item, sealer=sealer, notify_nijika=True, excerpt=reason, bridge=br)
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
    raw = await conn.fetchval("SELECT value FROM settings WHERE key=$1", T3_ACTIVE_SETTING_KEY)
    store = _decode_json(raw, {})
    if not isinstance(store, dict):
        store = {}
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
    return [t for t in snap["threads"] if not t.get("is_dispatch") and canonical_project(t.get("project")) == canon]


def _json_resp(status: int, data: dict[str, Any]) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})


async def _read_json(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except ValueError as exc:
        raise DeliverableError("请求体不是合法的 JSON") from exc
    if not isinstance(body, dict):
        raise DeliverableError("请求体必须是 JSON 对象")
    return body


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
    body = await _read_json(request)
    if "auto_merge" not in body and "enabled" not in body:
        raise DeliverableError("请传 auto_merge: true/false")
    enabled = bool(body["auto_merge"] if "auto_merge" in body else body["enabled"])
    async with _get_state().pool.acquire() as conn:
        val = await set_auto_merge_enabled(conn, enabled, who.actor)
    return _json_resp(200, {"ok": True, "auto_merge": val})


async def api_merge_deliverable(request: Request, who: Principal) -> Response:
    st = _get_state()
    async with st.pool.acquire() as conn:
        item = await merge_deliverable(conn, int(request.path_params["deliverable_id"]), actor=who.actor, loop_client=st.loop)
    return _json_resp(200, {"ok": True, "item": item})


async def api_revise_deliverable(request: Request, who: Principal) -> Response:
    st = _get_state()
    body = await _read_json(request)
    fb = str(body.get("feedback") or body.get("note") or body.get("reason") or body.get("text") or "").strip()
    async with st.pool.acquire() as conn:
        item = await revise_deliverable(conn, int(request.path_params["deliverable_id"]), feedback=fb, actor=who.actor, loop_client=st.loop)
    return _json_resp(200, {"ok": True, "item": item})


async def api_revert_deliverable(request: Request, who: Principal) -> Response:
    st = _get_state()
    body = await _read_json(request) if (await request.body()).strip() else {}
    reason = str(body.get("reason") or body.get("note") or "").strip()
    async with st.pool.acquire() as conn:
        item = await revert_deliverable(conn, int(request.path_params["deliverable_id"]), actor=who.actor, reason=reason, loop_client=st.loop)
    return _json_resp(200, {"ok": True, "item": item})


async def api_discard_deliverable(request: Request, who: Principal) -> Response:
    st = _get_state()
    body = await _read_json(request) if (await request.body()).strip() else {}
    reason = str(body.get("reason") or body.get("note") or "").strip()
    async with st.pool.acquire() as conn:
        item = await discard_deliverable(conn, int(request.path_params["deliverable_id"]), actor=who.actor, reason=reason, loop_client=st.loop)
    return _json_resp(200, {"ok": True, "item": item})


async def api_connector_dev_deliverable(request: Request, who: Principal) -> Response:
    st = _get_state()
    body = await _read_json(request)
    async with st.pool.acquire() as conn:
        out = await handle_dev_report_payload(conn, body, actor=who.actor, loop_client=st.loop, sealer=st.sealer)
    return _json_resp(200, {"ok": True, "result": out})


async def api_get_t3_active(request: Request, who: Principal) -> Response:
    async with _get_state().pool.acquire() as conn:
        snap = await get_fresh_t3_active_threads(conn)
    return _json_resp(200, {"ok": True, **snap})


async def api_post_t3_active(request: Request, who: Principal) -> Response:
    body = await _read_json(request)
    host = str(body.get("host") or "").strip()
    threads = body.get("threads")
    if not host or not isinstance(threads, list):
        raise DeliverableError("需要 host 与 threads 列表")
    async with _get_state().pool.acquire() as conn:
        saved = await save_t3_active_threads(conn, host=host, threads=threads, actor=who.actor)
    return _json_resp(200, {"ok": True, "host": saved["host"], "sampled_at": saved["sampled_at"], "count": len(saved["threads"])})


def routes(hc: Any) -> list[Route]:
    hc.register_error(DeliverableNotFoundError, 404, "not_found")
    hc.register_error(DeliverableConflictError, 409, "conflict")
    hc.register_error(DeliverableError, 400, "invalid")
    read_api = hc.api("read")
    owner_write_api = hc.api("write", allow=lambda w: w.kind == "owner", allow_hint="需要本人登录")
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
        Route("/api/connectors/dev-deliverable", write_api(api_connector_dev_deliverable), methods=["POST"]),
    ]
