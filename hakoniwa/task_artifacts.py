"""服务端可信任务产物证据、Muse 结构化步骤与摘要/正文分离（Phase B · B3）。

严格落实 GPT-6.3 Astra R1 审校 P0-06、P1-07、P1-08、P1-09、P2-01 与 P2-05：
1. 唯一编解码器（schema_version=1），加密列全为 Sealer.seal() TEXT，兼容历史 report/commit/artifact；
2. 摘要与加密正文物理分离：列表/回执/刘海/MCP list 仅返轻量摘要，正文走按需鉴权端点
   GET /api/chat/tasks/{thread_id}/deliverables/{artifact_uid}?generation=N；
3. 严格 UTF-8 字节预算（单件正文 ≤ 24 KiB，meta ≤ 4 KiB，表格 ≤ 12 列 × 60 行），显式标明 truncated；
4. 服务端只认真实可核验来源（chat_files / mail_outbox / kettu_exec / 完整终稿），区分 verified_server 与 model_candidate；
5. 步骤带稳定 id、唯一 active 约束、阻塞原因与 revision 合并，杜绝整包覆盖。
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import logging
import re
from typing import Any
from urllib.parse import urlparse

import asyncpg
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from .seal import Sealer

log = logging.getLogger("hakoniwa.task_artifacts")

SCHEMA_VERSION = 1
MAX_DELIVERABLES_PER_GEN = 12
MAX_CANDIDATES_PER_GEN = 4
MAX_CONTENT_BYTES = 24 * 1024
MAX_META_BYTES = 4 * 1024
MAX_TABLE_COLS = 12
MAX_TABLE_ROWS = 60
MAX_TABLE_CELL_CHARS = 200
MAX_PLAN_STEPS = 12

ALLOWED_DELIVERABLE_KINDS: frozenset[str] = frozenset({
    "markdown", "diff", "email_draft", "table", "file", "link", "note",
    # 兼容历史 Slice 1 类型
    "report", "commit", "artifact",
})
ALLOWED_STEP_STATUSES: frozenset[str] = frozenset({"pending", "active", "done", "blocked"})
ALLOWED_PROVENANCE: frozenset[str] = frozenset({"verified_server", "model_output", "model_candidate"})
ALLOWED_VERIFICATION: frozenset[str] = frozenset({"unverified", "pending_verify", "source_verified", "acceptance_verified"})
ALLOWED_DELIVERY_STATE: frozenset[str] = frozenset({"candidate", "delivered", "stale", "revoked"})
ALLOWED_ARTIFACT_STATUS: frozenset[str] = frozenset({"ready", "truncated", "stale", "revoked"})

_MD_HEADING_RE = re.compile(r"(?m)^#{1,3}\s+\S")
_MD_TABLE_RE = re.compile(r"(?m)^\|.+\|\s*\n\|[\s:|-]+\|")
_CHAT_FILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
_CHAT_FILE_URL_RE = re.compile(r"/api/chat/files/([A-Za-z0-9_-]{6,64})")


def _clip(text: Any, limit: int = 120) -> str:
    clean = " ".join(str(text or "").split()).strip()
    return clean if len(clean) <= limit else clean[: max(1, limit - 1)] + "…"


def clip_utf8_bytes(text: str, max_bytes: int = MAX_CONTENT_BYTES) -> tuple[str, int, bool]:
    raw = str(text or "")
    encoded = raw.encode("utf-8")
    if len(encoded) <= max_bytes:
        return raw, len(encoded), False
    cut = encoded[:max_bytes].decode("utf-8", errors="ignore")
    out_bytes = len(cut.encode("utf-8"))
    return cut, out_bytes, True


def safe_url(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s or len(s) > 600:
        return ""
    if s.startswith("#/space/"):
        return s
    if s.startswith("/api/"):
        return s
    try:
        parsed = urlparse(s)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            return s
    except Exception:  # noqa: BLE001
        return ""
    return ""


def _sanitize_table_meta(meta: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    truncated = False
    raw_cols = meta.get("columns") if isinstance(meta.get("columns"), list) else []
    cols = [_clip(c, 60) for c in raw_cols[:MAX_TABLE_COLS]]
    if len(raw_cols) > MAX_TABLE_COLS:
        truncated = True
    raw_rows = meta.get("rows") if isinstance(meta.get("rows"), list) else []
    rows: list[list[str]] = []
    for r in raw_rows[:MAX_TABLE_ROWS]:
        if isinstance(r, list):
            rows.append([str(c or "")[:MAX_TABLE_CELL_CHARS] for c in r[: max(len(cols), MAX_TABLE_COLS)]])
    if len(raw_rows) > MAX_TABLE_ROWS:
        truncated = True
    return {"columns": cols, "rows": rows, "rows_count": len(rows)}, truncated


def sanitize_meta(kind: str, raw_meta: Any) -> tuple[dict[str, Any], bool]:
    if not isinstance(raw_meta, dict):
        return {}, False
    truncated = False
    out: dict[str, Any] = {}
    if kind == "table":
        out, truncated = _sanitize_table_meta(raw_meta)
    elif kind == "email_draft":
        for k, lim in (("to", 200), ("subject", 200), ("account", 120), ("status", 40)):
            if raw_meta.get(k) not in (None, ""):
                out[k] = _clip(raw_meta[k], lim)
        if isinstance(raw_meta.get("draft_id"), int) and raw_meta["draft_id"] > 0:
            out["draft_id"] = int(raw_meta["draft_id"])
    elif kind in ("diff", "commit"):
        for k, lim in (("branch", 120), ("commit", 64), ("workshop_id", 120), ("project", 80)):
            if raw_meta.get(k) not in (None, ""):
                out[k] = _clip(raw_meta[k], lim)
        if isinstance(raw_meta.get("files_changed"), int):
            out["files_changed"] = max(0, int(raw_meta["files_changed"]))
    elif kind == "file":
        for k, lim in (("filename", 180), ("mime", 80)):
            if raw_meta.get(k) not in (None, ""):
                out[k] = _clip(raw_meta[k], lim)
        raw_fid = raw_meta.get("file_id")
        if isinstance(raw_fid, str) and _CHAT_FILE_ID_RE.match(raw_fid.strip()):
            out["file_id"] = raw_fid.strip()
        elif isinstance(raw_fid, int) and raw_fid > 0:
            out["file_id"] = str(raw_fid)
        if isinstance(raw_meta.get("size_bytes"), int) and raw_meta["size_bytes"] >= 0:
            out["size_bytes"] = int(raw_meta["size_bytes"])
    else:
        for k in ("source", "label", "format"):
            if raw_meta.get(k) not in (None, ""):
                out[k] = _clip(raw_meta[k], 120)

    encoded = json.dumps(out, ensure_ascii=False).encode("utf-8")
    if len(encoded) > MAX_META_BYTES:
        truncated = True
        if kind == "table" and isinstance(out.get("rows"), list):
            while out["rows"] and len(json.dumps(out, ensure_ascii=False).encode("utf-8")) > MAX_META_BYTES:
                out["rows"].pop()
            out["rows_count"] = len(out["rows"])
        else:
            out = {k: v for k, v in list(out.items())[:4]}
        # P2-04：裁剪后再核对最终 UTF-8 字节预算，超限时逐步削减值长度直至严格 <= MAX_META_BYTES
        while len(json.dumps(out, ensure_ascii=False).encode("utf-8")) > MAX_META_BYTES and out:
            longest_k = max(out.keys(), key=lambda k: len(str(out[k])))
            if isinstance(out[longest_k], str) and len(out[longest_k]) > 32:
                out[longest_k] = out[longest_k][: max(16, len(out[longest_k]) // 2)] + "…"
            else:
                out.pop(longest_k, None)
    return out, truncated


def _compact_meta_summary(kind: str, meta: dict[str, Any]) -> dict[str, Any]:
    """列表/回执里只放极轻元数据徽章，绝不回传表格行数组、邮件收件人明细或大段文本（P2-04）。"""
    if not isinstance(meta, dict):
        return {}
    if kind == "table":
        return {"columns": (meta.get("columns") or [])[:6], "rows_count": int(meta.get("rows_count") or len(meta.get("rows") or []))}
    if kind == "email_draft":
        return {k: meta[k] for k in ("draft_id", "status") if k in meta}
    if kind in ("diff", "commit"):
        return {k: meta[k] for k in ("branch", "commit", "files_changed", "workshop_id", "project") if k in meta}
    if kind == "file":
        return {k: meta[k] for k in ("filename", "file_id", "size_bytes", "mime") if k in meta}
    return {}


def make_artifact_uid(task_thread_id: int, task_generation: int, kind: str, key_material: str) -> str:
    digest = hashlib.sha256(f"{task_thread_id}:{task_generation}:{kind}:{key_material}".encode("utf-8")).hexdigest()[:16]
    return f"art_{task_thread_id}_{task_generation}_{digest}"


def normalize_plan_steps(
    raw_steps: Any,
    *,
    existing_steps: list[dict[str, Any]] | None = None,
    existing_revision: int = 0,
    replace: bool = False,
) -> tuple[list[dict[str, Any]], int]:
    """按稳定 id 局部合并步骤（默认保留未提及的既有步骤，删除须显式 remove=True 或 replace=True），强制唯一 active 并递增 revision（P2-01）。"""
    if not isinstance(raw_steps, list):
        return list(existing_steps or []), int(existing_revision or 0)
    now_iso = datetime.now(timezone.utc).isoformat()
    existing_order: list[str] = []
    existing_map: dict[str, dict[str, Any]] = {}
    for s in (existing_steps or []):
        if isinstance(s, dict) and s.get("id"):
            sid_k = str(s["id"])
            existing_order.append(sid_k)
            existing_map[sid_k] = dict(s)

    incoming_order: list[str] = []
    incoming_map: dict[str, dict[str, Any]] = {}
    removed_ids: set[str] = set()
    for idx, item in enumerate(raw_steps[:MAX_PLAN_STEPS]):
        if isinstance(item, str):
            label = _clip(item, 80)
            if not label:
                continue
            sid = f"step_{idx + 1}"
            st = "pending"
            detail = ""
            blocked_reason = ""
        elif isinstance(item, dict):
            sid = re.sub(r"[^a-zA-Z0-9_-]", "", str(item.get("id") or ""))[:32] or f"step_{idx + 1}"
            if item.get("remove") is True:
                removed_ids.add(sid)
                continue
            prev = existing_map.get(sid)
            label = _clip(item.get("label") or item.get("title") or item.get("text") or (prev.get("label") if prev else "") or "", 80)
            if not label:
                continue
            st = str(item.get("status") or (prev.get("status") if prev else "pending") or "pending").strip().lower()
            if st not in ALLOWED_STEP_STATUSES:
                st = "pending"
            detail = _clip(item.get("detail") if item.get("detail") is not None else (prev.get("detail") if prev else ""), 160)
            blocked_reason = _clip(
                item.get("blocked_reason") if item.get("blocked_reason") is not None else (prev.get("blocked_reason") if prev else ""),
                160,
            )
        else:
            continue
        row: dict[str, Any] = {"id": sid, "label": label, "status": st, "updated_at": now_iso}
        if detail:
            row["detail"] = detail
        if st == "blocked" and blocked_reason:
            row["blocked_reason"] = blocked_reason
        incoming_map[sid] = row
        if sid not in incoming_order:
            incoming_order.append(sid)

    merged: list[dict[str, Any]] = []
    if replace or not existing_order:
        for sid in incoming_order:
            merged.append(incoming_map[sid])
    else:
        seen: set[str] = set()
        for sid in existing_order:
            if sid in removed_ids:
                continue
            merged.append(incoming_map[sid] if sid in incoming_map else existing_map[sid])
            seen.add(sid)
        for sid in incoming_order:
            if sid not in seen and len(merged) < MAX_PLAN_STEPS:
                merged.append(incoming_map[sid])
                seen.add(sid)

    active_seen = False
    for row in merged:
        if row["status"] == "active":
            if active_seen:
                row["status"] = "pending"
            else:
                active_seen = True

    return merged, int(existing_revision or 0) + 1


def advance_plan_steps_for_status(
    steps: list[dict[str, Any]],
    *,
    task_status: str,
    blocked_reason: str = "",
) -> list[dict[str, Any]]:
    if not steps:
        return []
    now_iso = datetime.now(timezone.utc).isoformat()
    out = [dict(s) for s in steps]
    if task_status == "done":
        for s in out:
            if s.get("status") in ("pending", "active", "blocked"):
                s["status"] = "done"
                s.pop("blocked_reason", None)
                s["updated_at"] = now_iso
    elif task_status == "waiting_user":
        target = next((s for s in out if s.get("status") == "active"), None) or next((s for s in out if s.get("status") == "pending"), None)
        if target is not None:
            target["status"] = "blocked"
            target["blocked_reason"] = _clip(blocked_reason or "等你确认后继续", 160)
            target["updated_at"] = now_iso
    elif task_status in ("failed", "stopped"):
        target = next((s for s in out if s.get("status") == "active"), None)
        if target is not None:
            target["status"] = "blocked"
            target["blocked_reason"] = _clip(blocked_reason or ("任务已停止" if task_status == "stopped" else "执行中断"), 160)
            target["updated_at"] = now_iso
    elif task_status == "running":
        if not any(s.get("status") == "active" for s in out):
            target = next((s for s in out if s.get("status") in ("blocked", "pending")), None)
            if target is not None:
                target["status"] = "active"
                target.pop("blocked_reason", None)
                target["updated_at"] = now_iso
    return out


def seal_plan_steps(sealer: Sealer, steps: list[dict[str, Any]], revision: int) -> str:
    payload = {"schema_version": SCHEMA_VERSION, "revision": int(revision), "steps": steps}
    return sealer.seal(json.dumps(payload, ensure_ascii=False))


def open_plan_steps(sealer: Sealer, sealed_raw: Any, fallback_revision: int = 0) -> tuple[list[dict[str, Any]], int]:
    if not sealed_raw:
        return [], int(fallback_revision or 0)
    try:
        data = json.loads(sealer.open(sealed_raw))
    except Exception:  # noqa: BLE001
        return [], int(fallback_revision or 0)
    if isinstance(data, dict) and isinstance(data.get("steps"), list):
        rev = int(data.get("revision") or fallback_revision or 0)
        return [s for s in data["steps"] if isinstance(s, dict)], rev
    if isinstance(data, list):
        return [s for s in data if isinstance(s, dict)], int(fallback_revision or 0)
    return [], int(fallback_revision or 0)


def plan_progress_summary(steps: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(steps)
    done = sum(1 for s in steps if s.get("status") == "done")
    blocked = sum(1 for s in steps if s.get("status") == "blocked")
    active_step = next((s for s in steps if s.get("status") == "active"), None)
    blocked_step = next((s for s in steps if s.get("status") == "blocked"), None)
    return {
        "total": total,
        "done": done,
        "blocked": blocked,
        "active_label": str((active_step or {}).get("label") or ""),
        "blocked_reason": str((blocked_step or {}).get("blocked_reason") or ""),
        "badge": f"{done}/{total} 步" if total > 0 else "",
    }


async def count_deliverables(
    conn: asyncpg.Connection,
    *,
    task_thread_id: int,
    task_generation: int,
) -> dict[str, int]:
    """区分正式已核验交付物与候选产物计数（P1-06 / P2-01）：
    - delivered：delivery_state='delivered' AND verification_level IN ('source_verified', 'acceptance_verified')；
    - candidates：未核验/待核验/候选状态产物；
    - verified：来源非纯模型候选的已落盘产物；
    - total：全部非 revoked 产物。"""
    row = await conn.fetchrow(
        """SELECT
               count(*) FILTER (WHERE status <> 'revoked') AS total,
               count(*) FILTER (
                   WHERE status <> 'revoked'
                     AND delivery_state = 'delivered'
                     AND verification_level IN ('source_verified', 'acceptance_verified')
               ) AS delivered,
               count(*) FILTER (WHERE status <> 'revoked' AND provenance IN ('verified_server', 'model_output')) AS verified,
               count(*) FILTER (
                   WHERE status <> 'revoked'
                     AND (
                         delivery_state <> 'delivered'
                         OR verification_level NOT IN ('source_verified', 'acceptance_verified')
                     )
               ) AS candidates
           FROM task_artifact_evidence
           WHERE task_thread_id = $1 AND task_generation = $2""",
        task_thread_id,
        task_generation,
    )
    if row is None:
        return {"total": 0, "delivered": 0, "verified": 0, "candidates": 0}
    return {
        "total": int(row["total"] or 0),
        "delivered": int(row["delivered"] or 0),
        "verified": int(row["verified"] or 0),
        "candidates": int(row["candidates"] or 0),
    }


async def record_evidence(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    task_thread_id: int,
    task_generation: int,
    kind: str,
    title: str,
    summary: str = "",
    content: str = "",
    meta: dict[str, Any] | None = None,
    url: str = "",
    provenance: str = "verified_server",
    verification_level: str = "",
    delivery_state: str = "",
    source_ref: str = "",
    run_id: int | None = None,
    tool_call_id: str = "",
    truncated: bool = False,
    status: str = "ready",
) -> dict[str, Any] | None:
    clean_kind = str(kind or "note").strip().lower()
    if clean_kind not in ALLOWED_DELIVERABLE_KINDS:
        clean_kind = "note"
    clean_title = _clip(title, 120)
    if not clean_title:
        return None
    clean_prov = provenance if provenance in ALLOWED_PROVENANCE else "model_candidate"
    default_vlevel = "source_verified" if clean_prov == "verified_server" else "unverified"
    clean_vlevel = verification_level if verification_level in ALLOWED_VERIFICATION else default_vlevel
    default_dstate = "delivered" if clean_prov in ("verified_server", "model_output") else "candidate"
    clean_dstate = delivery_state if delivery_state in ALLOWED_DELIVERY_STATE else default_dstate
    clean_status = status if status in ALLOWED_ARTIFACT_STATUS else "ready"
    clean_url = safe_url(url)
    clipped_content, content_bytes, content_cut = clip_utf8_bytes(content, MAX_CONTENT_BYTES)
    clean_meta, meta_cut = sanitize_meta(clean_kind, meta)
    is_trunc = bool(truncated or content_cut or meta_cut)
    if is_trunc and clean_status == "ready":
        clean_status = "truncated"
    clean_summary = _clip(summary or (clipped_content.splitlines()[0] if clipped_content else ""), 240)
    clean_ref = str(source_ref or "").strip()[:160]

    # P1-06 / R5 P1-06：强制在事务（或嵌套保存点）内持有线程级咨询锁，覆盖来源查重、配额统计与落盘写入
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(724802, $1)", int(task_thread_id))
        existing_uid: str | None = None
        if clean_ref:
            existing_uid = await conn.fetchval(
                """SELECT artifact_uid FROM task_artifact_evidence
                   WHERE task_thread_id = $1 AND task_generation = $2 AND source_ref = $3
                   LIMIT 1""",
                task_thread_id, task_generation, clean_ref,
            )
        if existing_uid is None:
            counts = await count_deliverables(conn, task_thread_id=task_thread_id, task_generation=task_generation)
            if clean_prov == "model_candidate":
                if counts["candidates"] >= MAX_CANDIDATES_PER_GEN or counts["total"] >= MAX_DELIVERABLES_PER_GEN:
                    return None
            elif counts["total"] >= MAX_DELIVERABLES_PER_GEN:
                return None

        uid = existing_uid or make_artifact_uid(
            task_thread_id, task_generation, clean_kind, clean_ref or f"{clean_title}:{clean_url}"
        )

        # 已有 verified_server 证据时，禁止被低可信度的 model_candidate 覆盖
        await conn.execute(
            """INSERT INTO task_artifact_evidence(
                   artifact_uid, task_thread_id, task_generation, run_id, tool_call_id,
                   kind, provenance, verification_level, delivery_state, status, source_ref, title_sealed, summary_sealed,
                   payload_sealed, meta_sealed, url, content_bytes, truncated, schema_version
               )
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19)
               ON CONFLICT (artifact_uid) DO UPDATE SET
                   status = CASE
                       WHEN task_artifact_evidence.provenance = 'verified_server' AND EXCLUDED.provenance = 'model_candidate'
                       THEN task_artifact_evidence.status
                       ELSE EXCLUDED.status
                   END,
                   verification_level = CASE
                       WHEN task_artifact_evidence.provenance = 'verified_server' AND EXCLUDED.provenance = 'model_candidate'
                       THEN task_artifact_evidence.verification_level
                       WHEN task_artifact_evidence.verification_level = 'acceptance_verified' AND EXCLUDED.verification_level <> 'acceptance_verified'
                       THEN task_artifact_evidence.verification_level
                       ELSE EXCLUDED.verification_level
                   END,
                   delivery_state = CASE
                       WHEN task_artifact_evidence.provenance = 'verified_server' AND EXCLUDED.provenance = 'model_candidate'
                       THEN task_artifact_evidence.delivery_state
                       ELSE EXCLUDED.delivery_state
                   END,
                   title_sealed = CASE
                       WHEN task_artifact_evidence.provenance = 'verified_server' AND EXCLUDED.provenance = 'model_candidate'
                       THEN task_artifact_evidence.title_sealed
                       ELSE EXCLUDED.title_sealed
                   END,
                   summary_sealed = CASE
                       WHEN task_artifact_evidence.provenance = 'verified_server' AND EXCLUDED.provenance = 'model_candidate'
                       THEN task_artifact_evidence.summary_sealed
                       ELSE EXCLUDED.summary_sealed
                   END,
                   payload_sealed = CASE
                       WHEN task_artifact_evidence.provenance = 'verified_server' AND EXCLUDED.provenance = 'model_candidate'
                       THEN task_artifact_evidence.payload_sealed
                       ELSE EXCLUDED.payload_sealed
                   END,
                   meta_sealed = CASE
                       WHEN task_artifact_evidence.provenance = 'verified_server' AND EXCLUDED.provenance = 'model_candidate'
                       THEN task_artifact_evidence.meta_sealed
                       ELSE EXCLUDED.meta_sealed
                   END,
                   url = CASE
                       WHEN task_artifact_evidence.provenance = 'verified_server' AND EXCLUDED.provenance = 'model_candidate'
                       THEN task_artifact_evidence.url
                       ELSE EXCLUDED.url
                   END,
                   content_bytes = CASE
                       WHEN task_artifact_evidence.provenance = 'verified_server' AND EXCLUDED.provenance = 'model_candidate'
                       THEN task_artifact_evidence.content_bytes
                       ELSE EXCLUDED.content_bytes
                   END,
                   truncated = CASE
                       WHEN task_artifact_evidence.provenance = 'verified_server' AND EXCLUDED.provenance = 'model_candidate'
                       THEN task_artifact_evidence.truncated
                       ELSE EXCLUDED.truncated
                   END,
                   provenance = CASE
                       WHEN task_artifact_evidence.provenance = 'verified_server' THEN 'verified_server'
                       ELSE EXCLUDED.provenance
                   END,
                   updated_at = now()""",
            uid,
            task_thread_id,
            task_generation,
            run_id,
            str(tool_call_id or "")[:120],
            clean_kind,
            clean_prov,
            clean_vlevel,
            clean_dstate,
            clean_status,
            clean_ref,
            sealer.seal(clean_title),
            sealer.seal(clean_summary) if clean_summary else "",
            sealer.seal(clipped_content) if clipped_content else "",
            sealer.seal(json.dumps(clean_meta, ensure_ascii=False)) if clean_meta else "",
            clean_url,
            content_bytes,
            is_trunc,
            SCHEMA_VERSION,
        )
    return {
        "id": uid,
        "artifact_uid": uid,
        "kind": clean_kind,
        "title": clean_title,
        "detail": clean_summary,
        "url": clean_url,
        "provenance": clean_prov,
        "verification_level": clean_vlevel,
        "delivery_state": clean_dstate,
        "status": clean_status,
        "truncated": is_trunc,
        "content_bytes": content_bytes,
        "has_content": bool(clipped_content or clean_meta),
        "generation": task_generation,
        "meta_summary": _compact_meta_summary(clean_kind, clean_meta),
    }


async def record_model_candidates(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    task_thread_id: int,
    task_generation: int,
    deliverables: Any,
    run_id: int | None = None,
) -> list[dict[str, Any]]:
    if not isinstance(deliverables, list):
        return []
    # 新一批模型候选交付物以最新提交为准，先撤回同代旧 model_candidate（绝不碰 verified_server 权威证据）
    await conn.execute(
        """UPDATE task_artifact_evidence
              SET status = 'revoked', updated_at = now()
            WHERE task_thread_id = $1 AND task_generation = $2 AND provenance = 'model_candidate' AND status <> 'revoked'""",
        task_thread_id,
        task_generation,
    )
    saved: list[dict[str, Any]] = []
    for item in deliverables[:MAX_DELIVERABLES_PER_GEN]:
        if isinstance(item, str):
            res = await record_evidence(
                conn, sealer,
                task_thread_id=task_thread_id, task_generation=task_generation,
                kind="note", title=item, provenance="model_candidate", run_id=run_id,
            )
            if res:
                saved.append(res)
            continue
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or item.get("type") or "note").strip().lower()
        title = str(item.get("title") or item.get("label") or item.get("name") or "").strip()
        if not title:
            continue
        detail = str(item.get("detail") or item.get("summary") or "").strip()
        content = str(item.get("content") or item.get("body") or item.get("markdown") or item.get("diff") or "").strip()
        meta = item.get("meta") if isinstance(item.get("meta"), dict) else None
        url = str(item.get("url") or item.get("href") or "").strip()
        res = await record_evidence(
            conn, sealer,
            task_thread_id=task_thread_id, task_generation=task_generation,
            kind=kind, title=title, summary=detail, content=content, meta=meta, url=url,
            provenance="model_candidate", run_id=run_id,
        )
        if res:
            saved.append(res)
    return saved


def open_authoritative_mail_field(sealer: Sealer, raw_val: Any) -> tuple[bool, str, str]:
    """R6 P1-05：严格区分邮件草稿字段的合法空值、正常 enc:v1: 密文解密、损坏/畸形密文与未封存旧明文。
    返回 (verified_ok, plaintext, kind)，kind ∈ {'empty', 'sealed_ok', 'corrupted_cipher', 'unsealed_legacy'}。"""
    if raw_val is None:
        return True, "", "empty"
    s = str(raw_val)
    if s == "":
        return True, "", "empty"
    if s.startswith("enc:v1:"):
        try:
            return True, str(sealer.open(s)), "sealed_ok"
        except Exception:  # noqa: BLE001
            return False, "", "corrupted_cipher"
    if s.startswith("enc:"):
        return False, "", "corrupted_cipher"
    if getattr(sealer, "ready", True):
        return False, "", "unsealed_legacy"
    return True, s, "unsealed_legacy"


async def record_bridge_reply_files(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    *,
    ctx_dict: dict[str, Any] | None,
    image_rows: list[tuple[str, str, str, int, bytes]],
    reply_text: str,
    run_id: int | None = None,
    assistant_message_id: int | None = None,
    origin_message_id: int | None = None,
) -> list[dict[str, Any]]:
    """R7 P1-05：将桥接回复中真实入库 chat_files 的文件/图片归属到原始回合代际。
    明确区分 assistant_message_id 与生产 inbox 透传的 origin_message_id（通常为 role='user'）：
    - 有 run_id 时优先通过 run_id 查 task_turns；
    - 无 run_id 但有明确 assistant_message_id 时查 task_turns；
    - 仅持有 user origin_message_id 时，通过同线程 parent_id -> assistant + task_turns 仅在唯一候选时归属，多分支/无法确认时保留文件不错登。"""
    if not image_rows or sealer is None or not isinstance(ctx_dict, dict):
        return []
    raw_tid = ctx_dict.get("chat_thread_id")
    if not (isinstance(raw_tid, int) or (isinstance(raw_tid, str) and raw_tid.isdigit())):
        return []
    tid = int(raw_tid)
    trow = await conn.fetchrow(
        "SELECT thread_kind, task_generation, task_active_message_id FROM chat_threads WHERE id = $1",
        tid,
    )
    if trow is None or str(trow["thread_kind"] or "") != "task":
        return []
    cur_gen = int(trow["task_generation"] or 0)
    gen: int | None = None
    msg_id: int | None = None

    def _to_pos_int(v: Any) -> int | None:
        if isinstance(v, int) and not isinstance(v, bool) and v > 0:
            return v
        if isinstance(v, str) and v.isdigit() and int(v) > 0:
            return int(v)
        return None

    if isinstance(run_id, int) and run_id > 0:
        msg_id = await conn.fetchval(
            "SELECT id FROM chat_messages WHERE thread_id = $1 AND run_id = $2 AND role = 'assistant' ORDER BY id DESC LIMIT 1",
            tid,
            run_id,
        )
    if msg_id is None:
        msg_id = _to_pos_int(assistant_message_id) or _to_pos_int(ctx_dict.get("assistant_message_id")) or _to_pos_int(ctx_dict.get("chat_message_id"))

    if msg_id is None:
        orig_id = _to_pos_int(origin_message_id)
        if orig_id is not None:
            orig_row = await conn.fetchrow(
                "SELECT id, role FROM chat_messages WHERE id = $1 AND thread_id = $2",
                orig_id,
                tid,
            )
            if orig_row is not None:
                if str(orig_row["role"] or "") == "assistant":
                    msg_id = int(orig_row["id"])
                elif str(orig_row["role"] or "") == "user":
                    # 同线程用户消息 -> 查其直接 assistant 子消息在 task_turns 中的映射，仅唯一可信候选才采用
                    cand_rows = await conn.fetch(
                        """SELECT m.id AS asst_id, tt.task_generation
                           FROM chat_messages m
                           JOIN task_turns tt
                             ON tt.assistant_message_id = m.id
                            AND tt.task_thread_id = $1
                           WHERE m.thread_id = $1
                             AND m.parent_id = $2
                             AND m.role = 'assistant'
                           ORDER BY m.id ASC
                           LIMIT 2""",
                        tid,
                        orig_id,
                    )
                    if len(cand_rows) == 1:
                        msg_id = int(cand_rows[0]["asst_id"])
                        gen = int(cand_rows[0]["task_generation"])
                    elif len(cand_rows) > 1:
                        log.warning(
                            "task_artifacts: ambiguous assistant children for origin user msg tid=%s origin_mid=%s; deferring attribution",
                            tid, orig_id,
                        )
                        return []

    if gen is None and ((isinstance(run_id, int) and run_id > 0) or msg_id is not None):
        mapped_gen = await conn.fetchval(
            """SELECT task_generation FROM task_turns
               WHERE task_thread_id = $1
                 AND (
                     ($2::bigint IS NOT NULL AND run_id = $2::bigint)
                     OR ($3::bigint IS NOT NULL AND assistant_message_id = $3::bigint)
                 )
               ORDER BY id DESC LIMIT 1""",
            tid,
            int(run_id) if isinstance(run_id, int) and run_id > 0 else None,
            int(msg_id) if msg_id is not None else None,
        )
        if mapped_gen is not None:
            gen = int(mapped_gen)
            if msg_id is not None and isinstance(run_id, int) and run_id > 0:
                await conn.execute(
                    "UPDATE task_turns SET run_id = $2 WHERE assistant_message_id = $1 AND run_id IS NULL",
                    int(msg_id), run_id,
                )
        elif msg_id is not None and trow["task_active_message_id"] is not None and int(msg_id) == int(trow["task_active_message_id"]):
            gen = cur_gen

    if gen is None:
        log.warning(
            "task_artifacts: unable to resolve immutable generation for late bridge reply tid=%s run_id=%s msg_id=%s origin_id=%s; skipping mis-attribution",
            tid, run_id, msg_id, origin_message_id,
        )
        return []
    saved: list[dict[str, Any]] = []
    snippet = reply_text[:64000]
    for fid, sealed_name, mime, size, _sealed in image_rows:
        if f"/api/chat/files/{fid}" not in snippet:
            continue
        try:
            fname = sealer.open(sealed_name) if sealed_name else f"文件-{fid[:8]}"
        except Exception:  # noqa: BLE001
            fname = f"文件-{fid[:8]}"
        res = await record_evidence(
            conn,
            sealer,
            task_thread_id=tid,
            task_generation=gen,
            kind="file",
            title=fname,
            summary=f"{mime or '文件'} · {int(size or 0)} 字节",
            meta={"file_id": str(fid), "filename": fname, "mime": str(mime or ""), "size_bytes": int(size or 0)},
            url=f"/api/chat/files/{fid}",
            provenance="verified_server",
            verification_level="source_verified",
            delivery_state="delivered",
            source_ref=f"chat_file:{fid}",
            run_id=run_id,
        )
        if res:
            saved.append(res)
    return saved


async def extract_verified_evidence_on_settle(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    task_thread_id: int,
    task_generation: int,
    settled_status: str,
    final_text: str = "",
    parts: list[dict[str, Any]] | None = None,
    run_id: int | None = None,
    task_title: str = "",
) -> list[dict[str, Any]]:
    """结算时抽取服务端可核验产物证据（绝不凭空造假，绝不在事务内发外网请求）。"""
    created: list[dict[str, Any]] = []
    if settled_status != "done":
        return created

    # 1) P0-07 / P1-03：仅采信本轮结构化附件部件（file/image），禁止从自由正文文本 URL 盲提他人附件冒充本任务交付
    file_ids: list[str] = []
    seen_fids: set[str] = set()
    for p in (parts or []):
        if not isinstance(p, dict):
            continue
        ptype = str(p.get("type") or "").strip().lower()
        if ptype in ("file", "image"):
            raw_fid = str(p.get("file_id") or "").strip()
            if raw_fid and _CHAT_FILE_ID_RE.match(raw_fid) and raw_fid not in seen_fids:
                seen_fids.add(raw_fid)
                file_ids.append(raw_fid)
    if file_ids:
        frows = await conn.fetch(
            "SELECT id, name, mime, size FROM chat_files WHERE id = ANY($1::text[]) ORDER BY id ASC LIMIT 6",
            file_ids[:6],
        )
        for fr in frows:
            fid = str(fr["id"])
            try:
                fname = sealer.open(fr["name"]) if fr["name"] else f"文件-{fid[:8]}"
            except Exception:  # noqa: BLE001
                fname = str(fr["name"] or f"文件-{fid[:8]}")
            res = await record_evidence(
                conn, sealer,
                task_thread_id=task_thread_id, task_generation=task_generation,
                kind="file",
                title=fname,
                summary=f"{fr['mime'] or '文件'} · {int(fr['size'] or 0)} 字节",
                meta={"file_id": fid, "filename": fname, "mime": str(fr["mime"] or ""), "size_bytes": int(fr["size"] or 0)},
                url=f"/api/chat/files/{fid}",
                provenance="verified_server",
                verification_level="source_verified",
                delivery_state="delivered",
                source_ref=f"chat_file:{fid}",
                run_id=run_id,
            )
            if res:
                created.append(res)

    # 2) P1-06 / R5 P1-09：仅文案/调研/通用任务的长篇终稿可作为正式 model_output 交付；
    # 工程/邮件/财务/运营等外部行动域任务的长篇总结仅作候选说明材料，不可顶替外部履约证据计入正式交付数！
    text = str(final_text or "").strip()
    if len(text) >= 300 and (_MD_HEADING_RE.search(text) or _MD_TABLE_RE.search(text)):
        has_doc = await conn.fetchval(
            """SELECT 1 FROM task_artifact_evidence
               WHERE task_thread_id = $1 AND task_generation = $2 AND kind IN ('markdown', 'report', 'table')
                 AND status <> 'revoked'
               LIMIT 1""",
            task_thread_id, task_generation,
        )
        if not has_doc:
            t_dom = str(
                await conn.fetchval("SELECT COALESCE(NULLIF(task_domain, ''), task_specialist, 'general') FROM chat_threads WHERE id = $1", task_thread_id)
                or "general"
            ).strip().lower()
            is_prose_domain = t_dom in ("general", "research", "writing")
            res = await record_evidence(
                conn, sealer,
                task_thread_id=task_thread_id, task_generation=task_generation,
                kind="markdown",
                title=_clip(f"{task_title or '任务'} · 完整结论", 90),
                summary=_clip(text.splitlines()[0].lstrip("# ").strip(), 180),
                content=text,
                provenance="model_output",
                verification_level="source_verified" if is_prose_domain else "unverified",
                delivery_state="delivered" if is_prose_domain else "candidate",
                source_ref=f"final_reply:{task_thread_id}:{task_generation}",
                run_id=run_id,
            )
            if res:
                created.append(res)
    return created


def _row_to_summary(sealer: Sealer, row: Any) -> dict[str, Any]:
    kind = str(row["kind"] or "note")
    title = sealer.open(row["title_sealed"]) if row["title_sealed"] else "成品"
    summary = sealer.open(row["summary_sealed"]) if row["summary_sealed"] else ""
    meta: dict[str, Any] = {}
    if row["meta_sealed"]:
        try:
            meta = json.loads(sealer.open(row["meta_sealed"]))
        except Exception:  # noqa: BLE001
            meta = {}
    return {
        "id": str(row["artifact_uid"]),
        "artifact_uid": str(row["artifact_uid"]),
        "kind": kind,
        "title": title,
        "detail": summary,
        "url": str(row["url"] or ""),
        "provenance": str(row["provenance"] or "model_candidate"),
        "verification_level": str(row.get("verification_level") or "unverified"),
        "delivery_state": str(row.get("delivery_state") or "candidate"),
        "status": str(row["status"] or "ready"),
        "truncated": bool(row["truncated"]),
        "content_bytes": int(row["content_bytes"] or 0),
        "has_content": bool(row["payload_sealed"] or row["meta_sealed"]),
        "generation": int(row["task_generation"] or 0),
        "meta_summary": _compact_meta_summary(kind, meta),
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] is not None else None,
        "schema_version": int(row["schema_version"] or 1),
    }


async def list_deliverable_summaries(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    task_thread_id: int,
    task_generation: int | None = None,
) -> list[dict[str, Any]]:
    if task_generation is not None:
        rows = await conn.fetch(
            """SELECT artifact_uid, task_generation, kind, provenance, verification_level, delivery_state,
                      status, title_sealed, summary_sealed,
                      (payload_sealed <> '') AS payload_sealed, meta_sealed, url, content_bytes, truncated,
                      schema_version, updated_at
               FROM task_artifact_evidence
               WHERE task_thread_id = $1 AND task_generation = $2 AND status <> 'revoked'
               ORDER BY CASE provenance WHEN 'verified_server' THEN 0 WHEN 'model_output' THEN 1 ELSE 2 END, id ASC
               LIMIT $3""",
            task_thread_id, task_generation, MAX_DELIVERABLES_PER_GEN,
        )
    else:
        rows = await conn.fetch(
            """SELECT artifact_uid, task_generation, kind, provenance, verification_level, delivery_state,
                      status, title_sealed, summary_sealed,
                      (payload_sealed <> '') AS payload_sealed, meta_sealed, url, content_bytes, truncated,
                      schema_version, updated_at
               FROM task_artifact_evidence
               WHERE task_thread_id = $1 AND status <> 'revoked'
               ORDER BY task_generation DESC, CASE provenance WHEN 'verified_server' THEN 0 WHEN 'model_output' THEN 1 ELSE 2 END, id ASC
               LIMIT $2""",
            task_thread_id, MAX_DELIVERABLES_PER_GEN,
        )
    return [_row_to_summary(sealer, r) for r in rows]


async def list_deliverable_summaries_batch(
    conn: asyncpg.Connection,
    sealer: Sealer,
    thread_gens: list[tuple[int, int]],
) -> dict[int, list[dict[str, Any]]]:
    """P1-09：SQL 层直接按 (task_thread_id, task_generation) 精确关联，绝不拉取历史代际再丢弃。"""
    if not thread_gens:
        return {}
    tids = [int(t) for t, _ in thread_gens]
    gens = [int(g) for _, g in thread_gens]
    rows = await conn.fetch(
        """SELECT e.task_thread_id, e.artifact_uid, e.task_generation, e.kind, e.provenance,
                  e.verification_level, e.delivery_state, e.status, e.title_sealed, e.summary_sealed,
                  (e.payload_sealed <> '') AS payload_sealed, e.meta_sealed, e.url, e.content_bytes, e.truncated,
                  e.schema_version, e.updated_at
           FROM task_artifact_evidence e
           JOIN unnest($1::bigint[], $2::int[]) AS p(tid, gen)
             ON e.task_thread_id = p.tid AND e.task_generation = p.gen
           WHERE e.status <> 'revoked'
           ORDER BY e.task_thread_id, CASE e.provenance WHEN 'verified_server' THEN 0 WHEN 'model_output' THEN 1 ELSE 2 END, e.id ASC""",
        tids,
        gens,
    )
    out: dict[int, list[dict[str, Any]]] = {tid: [] for tid in tids}
    for r in rows:
        tid = int(r["task_thread_id"])
        bucket = out.setdefault(tid, [])
        if len(bucket) < MAX_DELIVERABLES_PER_GEN:
            bucket.append(_row_to_summary(sealer, r))
    return out


async def get_deliverable_detail(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    task_thread_id: int,
    artifact_uid: str,
    generation: int | None = None,
) -> dict[str, Any] | None:
    if generation is not None:
        row = await conn.fetchrow(
            """SELECT * FROM task_artifact_evidence
               WHERE task_thread_id = $1 AND artifact_uid = $2 AND task_generation = $3 AND status <> 'revoked'""",
            task_thread_id, artifact_uid, generation,
        )
    else:
        row = await conn.fetchrow(
            """SELECT * FROM task_artifact_evidence
               WHERE task_thread_id = $1 AND artifact_uid = $2 AND status <> 'revoked'""",
            task_thread_id, artifact_uid,
        )
    if row is None:
        return None
    summary_obj = _row_to_summary(sealer, row)
    content = sealer.open(row["payload_sealed"]) if row["payload_sealed"] else ""
    meta: dict[str, Any] = {}
    if row["meta_sealed"]:
        try:
            meta = json.loads(sealer.open(row["meta_sealed"]))
        except Exception:  # noqa: BLE001
            meta = {}
    return {
        **summary_obj,
        "content": content,
        "meta": meta,
        "source_ref": str(row["source_ref"] or ""),
    }


def build_routes(*, api_wrap: Any, state: Any, json_fn: Any) -> list[Route]:
    guard = api_wrap("sealed", owner_only=True)

    async def api_deliverable_detail(request: Request, who: Any) -> Response:
        if who is None or getattr(who, "kind", None) != "owner" or getattr(who, "via", None) == "viewer":
            return json_fn(403, {"ok": False, "error": "forbidden", "detail": "仅本人登录可查看任务成品详情"})
        tid = int(request.path_params["thread_id"])
        uid = str(request.path_params["artifact_uid"] or "").strip()
        raw_gen = request.query_params.get("generation")
        gen: int | None = None
        if raw_gen is not None and raw_gen != "":
            if not raw_gen.isdigit():
                return json_fn(400, {"ok": False, "error": "invalid_generation", "detail": "generation 必须为非负整数"})
            gen = int(raw_gen)
        async with state.pool.acquire() as conn:
            is_task = await conn.fetchval(
                "SELECT 1 FROM chat_threads WHERE id = $1 AND thread_kind = 'task' AND NOT archived",
                tid,
            )
            if not is_task:
                return json_fn(404, {"ok": False, "error": "not_found", "detail": "未找到该任务次对话"})
            item = await get_deliverable_detail(conn, state.sealer, task_thread_id=tid, artifact_uid=uid, generation=gen)
        if item is None:
            return json_fn(404, {"ok": False, "error": "not_found", "detail": "未找到对应代际的成品记录"})
        return json_fn(200, {"ok": True, "deliverable": item})

    return [
        Route("/api/chat/tasks/{thread_id:int}/deliverables/{artifact_uid:str}", guard(api_deliverable_detail), methods=["GET"]),
    ]
