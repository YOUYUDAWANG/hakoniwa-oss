"""整页对话右边「后台动态」那一栏：云盘转存、潜意识查办、派活与改动交付、工坊在盯的会话，汇成一份带采样时间的任务清单。
2026-12-02 从 plain_chat.py 原样搬出（只管对话的那个文件超过了行数上限）。"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import asyncpg

from . import bg_control, clock, dispatch_delivery, gdrive_ops, http_core, persona_runtime, status, t3_dispatch, t3_workspace, words, workspaces
from . import confirm_cards as butler_items
from . import t3_chat_bridge, workshop_state
from .seal import Sealer


def one_line(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def outline_alternative(parts, parent_parts, summary: str, focus: str) -> str:
    """Keep a bounded second preview for plain, clipped text, never a card or attachment."""
    if len(summary) != 25 or not summary.endswith("…") or len(parts) != 1 or parts[0].get("type") != "text":
        return ""
    if parent_parts is None or any(p.get("type") != "text" for p in parent_parts):
        return ""
    text = one_line(parts[0].get("text") or "").strip(" ，。！？!?；;：:")
    prefix = f"{focus[:10]} · " if focus and focus not in text else ""
    if len(prefix + text) <= 24 or not (prefix + text).startswith(summary[:-1]) or "://" in text or "](" in text:
        return ""
    tail = min(10, (23 - len(prefix)) // 2)
    return summary[:23 - tail] + "…" + text[-tail:]


def distinct_outline(rows: list[tuple[str, dict[str, Any], bool]]) -> list[dict[str, Any]]:
    """Compare only visible landmarks. If a group still collides, leave it alone."""
    summaries = [item["summary"] for _, item, _ in rows]
    options = [alt if summaries.count(item["summary"]) > 1 else "" for alt, item, _ in rows]
    allowed = {title for title in summaries if all(
        alt and alt not in summaries and options.count(alt) == 1
        for key, alt in zip(summaries, options) if key == title
    )}
    return [{**item, "summary": alt} if item["summary"] in allowed else item for alt, item, _ in rows]


SIDE_TASKS_MAX = 8
_GDRIVE_STALL_AFTER = timedelta(minutes=5)
_DISPATCH_STALL_AFTER = timedelta(minutes=25)
_DELIV_STALL_AFTER = timedelta(minutes=30)
_RECENT_DONE_WINDOW = timedelta(hours=3)
_RECENT_GDRIVE_DONE = timedelta(hours=12)
_PHASE_RANK = {"running": 0, "queued": 1, "waiting": 2, "stalled": 3, "failed": 4, "done": 5}
_DRIVE_TOPIC_RE = re.compile(r"云盘|网盘|转存|gdrive|google\s*drive|colab", re.I)


def _parse_iso_dt(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _fmt_bytes(n: int) -> str:
    if n <= 0:
        return ""
    if n >= 1024 * 1024 * 1024:
        return f"{n / (1024 ** 3):.1f} GB"
    if n >= 1024 * 1024:
        return f"{n / (1024 ** 2):.1f} MB"
    return f"{max(1, n // 1024)} KB"


def local_today():
    st = getattr(http_core, "state", None)
    tz = getattr(getattr(st, "settings", None), "timezone", None) or "Asia/Tokyo"
    return clock.today(tz)


def _first_line(text: Any, limit: int = 90) -> str:
    for ln in str(text or "").splitlines():
        s = ln.strip()
        if s:
            return s[:limit]
    return ""


async def has_pending_subconscious(conn: asyncpg.Connection, thread_id: int | None) -> bool:
    if thread_id is None:
        return False
    return bool(
        await conn.fetchval(
            """SELECT 1 FROM nijika_inbox
               WHERE bridge_status IN ('pending', 'claimed')
                 AND (
                     (sender = 'subconscious' AND payload->'context'->>'tell_thread' = $1)
                     OR (steer_followup_of IS NOT NULL AND COALESCE(payload->'context'->>'chat_thread_id', payload->'context'->>'tell_thread') = $1)
                 )
               LIMIT 1""",
            str(int(thread_id)),
        )
    )


async def collect_background_tasks(
    conn: asyncpg.Connection,
    sealer: Sealer,
    thread_id: int | None,
    *,
    thread_hint: str = "",
    here_concern_keys: set[str] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """汇聚后台正在跑/停滞/待核验/刚结束的任务，供对话浮条与右栏「上下文」共用（规范 1：单一真源带采样时间）。"""
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat(timespec="seconds")
    tasks: list[dict[str, Any]] = []
    here_keys = here_concern_keys or set()
    thread_runs: set[int] = set()
    if thread_id is not None:
        r_rows = await conn.fetch(
            """SELECT DISTINCT m.run_id FROM chat_messages m JOIN butler_runs r ON r.id = m.run_id
               WHERE m.thread_id = $1 AND r.trigger = 'owner'""", thread_id,
        )
        thread_runs = {int(r["run_id"]) for r in r_rows}

    # 0) 潜意识后台查办（单次快照查询，严格对齐 bg_recall 原委托归属与可观察性，活跃全部保留 + 近期失败最多 4 条，按 task_id 去重）
    sub_rows: list[Any] = []
    if thread_id is not None:
        sub_rows = list(await conn.fetch(
            """SELECT i.id, i.bridge_status, i.content, i.payload, i.timing, i.created_at, i.updated_at, i.replied_at,
                      r.request_context, u.id AS origin_user_mid
               FROM nijika_inbox i
               JOIN butler_runs r ON r.id = i.origin_run_id AND r.trigger = 'owner' AND r.persona_id = $3
               LEFT JOIN chat_messages u ON u.id = coalesce(r.origin_message_id, (
                   SELECT min(a.parent_id) FROM chat_messages a
                   WHERE a.run_id = r.id AND a.role = 'assistant' AND a.speaker = 'nijika' AND a.thread_id = $2
                   HAVING count(DISTINCT a.parent_id) = 1))
                 AND u.thread_id = $2 AND u.role = 'user'
               WHERE i.sender = 'subconscious'
                 AND i.job = 'subconscious'
                 AND i.task_kind = 'agent_note'
                 AND i.run_id IS NULL
                 AND i.persona_id = $3
                 AND i.origin_thread_id = $2
                 AND coalesce(r.origin_thread_id, $2) = $2
                 AND i.payload #>> '{context,tell_thread}' = $1
                 AND i.payload #>> '{context,user_origin}' = 'true'
                 AND coalesce(i.payload #>> '{context,no_observe}', 'false') <> 'true'
                 AND coalesce(i.payload #>> '{context,wake,no_observe}', 'false') <> 'true'
                 AND (
                     i.bridge_status IN ('pending', 'claimed')
                     OR (i.bridge_status = 'error' AND i.replied_at >= now() - interval '30 minutes')
                 )
               ORDER BY (i.bridge_status IN ('pending', 'claimed')) DESC,
                        coalesce(i.replied_at, i.updated_at, i.created_at) DESC,
                        i.id DESC""",
            str(int(thread_id)),
            int(thread_id),
            persona_runtime.PRIMARY_PERSONA_ID,
        ))

    seen_sub_ids: set[int] = set()
    failed_sub_kept = 0
    for sr in sub_rows:
        sid = int(sr["id"])
        if sid in seen_sub_ids:
            continue
        if sealer is not None and not dispatch_delivery._observable(sealer, sr):
            continue
        seen_sub_ids.add(sid)
        p_obj = json.loads(sr["payload"]) if isinstance(sr["payload"], str) else (sr["payload"] or {})
        p_ctx = p_obj.get("context") if isinstance(p_obj, dict) and isinstance(p_obj.get("context"), dict) else {}
        t_obj = json.loads(sr["timing"]) if isinstance(sr["timing"], str) else (sr["timing"] or {})
        ws_key = str((t_obj.get("workspace") if isinstance(t_obj, dict) else "") or p_ctx.get("workspace") or "").strip()
        ws_label = workspaces.LABELS.get(ws_key, "")
        sub_title = f"{ws_label}查办" if ws_label else "正在后台查证"
        try:
            plain_p = sealer.open(sr["content"]) if (sr["content"] and sealer is not None) else ""
            m_task = re.search(r"查清或办妥：\n(.+?)(?:\n\n|$)", plain_p, re.S)
            if m_task:
                sub_title = one_line(m_task.group(1))[:52] or sub_title
        except Exception:  # noqa: BLE001
            pass
        bstatus = str(sr["bridge_status"] or "")
        ctrl = bg_control.control_of(p_obj)
        in_flight = bool(str(ctrl.get("in_flight") or "").strip())
        tools_done = int(ctrl.get("tools_done") or 0)
        if bstatus == "error":
            if failed_sub_kept >= 4:
                continue
            failed_sub_kept += 1
            upd_sub = sr["replied_at"] or sr["updated_at"] or sr["created_at"] or now
            det_parts = [x for x in (ws_label, f"已收到 {tools_done} 个步骤回执" if tools_done > 0 else "") if x]
            tasks.append({
                "id": f"subconscious:{sid}",
                "task_id": sid,
                "kind": "subconscious",
                "kind_label": f"专员 · {ws_label}" if ws_label else "后台查办",
                "workspace": ws_key,
                "workspace_label": ws_label,
                "title": sub_title,
                "phase": "failed",
                "status_text": "后台执行出错，未自动重试",
                "detail": " · ".join(det_parts),
                "progress": None,
                "progress_label": "",
                "updated_at": upd_sub.isoformat(timespec="seconds"),
                "started_at": None,
                "age_label": status.ago(now - upd_sub),
                "stale": False,
                "here": True,
                "stopping": False,
                "stoppable": False,
            })
            continue
        upd_sub = sr["updated_at"] or sr["created_at"] or now
        condition, started = t3_chat_bridge.background_condition(sr, now)
        # 等执行端回执，保留活跃轮询；已失联的仍展示未核实，不把请求当作停妥。
        stopping = ctrl.get("cancel_requested") is True
        phase = "stalled" if condition else ("running" if started and not stopping else "queued")
        state_text = t3_chat_bridge._CONDITION_TEXT.get(condition) or ("正在执行" if started else "等待实际开工")
        step_parts: list[str] = []
        if stopping and condition:
            step_parts.append(state_text)
        elif in_flight:
            step_parts.append("正在执行步骤")
        if tools_done > 0:
            step_parts.append(f"已收到 {tools_done} 个步骤回执")
        has_verified_origin = sr["origin_user_mid"] is not None
        tasks.append({
            "id": f"subconscious:{sid}",
            "task_id": sid,
            "kind": "subconscious",
            "kind_label": f"专员 · {ws_label}" if ws_label else "后台查办",
            "workspace": ws_key,
            "workspace_label": ws_label,
            "title": sub_title,
            "phase": phase,
            "status_text": "已要求停止，还没收到停止回执。" if stopping else state_text,
            "detail": " · ".join(step_parts),
            "progress": None,
            "progress_label": "",
            "updated_at": upd_sub.isoformat(timespec="seconds"),
            "started_at": started.isoformat(timespec="seconds") if started else None,
            "age_label": status.ago(now - upd_sub),
            "stale": bool(condition),
            "here": True,
            "stopping": stopping,
            "stoppable": has_verified_origin and (not stopping) and bstatus in ("pending", "claimed"),
        })

    t3_snap = await t3_dispatch.get_fresh_t3_active_threads(conn)
    t3_threads = [t for t in (t3_snap.get("threads") or []) if isinstance(t, dict)]
    confirmed_t3: dict[tuple[str, str], datetime] = {}
    matched_t3_ids: set[str] = set()
    native_tids = sorted({str(t["thread_id"]) for t in t3_threads if t.get("environment_id") and t.get("thread_id")})
    if native_tids and await workshop_state._has_projection_table(conn):  # noqa: SLF001
        for row in await conn.fetch(
            """SELECT thread_id, environment_id, status, active_run_id, latest_run_id, updated_at, synced_at
               FROM t3_threads WHERE thread_id=ANY($1::text[]) AND NOT archived AND NOT settled""",
            native_tids,
        ):
            if t3_chat_bridge.chat_execution_sample(row, now):
                confirmed_t3[(str(row["environment_id"]), str(row["thread_id"]))] = row["updated_at"]

    def _match_t3(tid: str, env: str = "") -> datetime | None:
        # Same project/branch is not proof that an executor picked up this dispatch.
        hits = [t for t in t3_threads if tid and str(t.get("thread_id") or "") == tid
                and (not env or str(t.get("environment_id") or "") == env)]
        if len(hits) != 1 or (observed := confirmed_t3.get((str(hits[0].get("environment_id") or ""), tid))) is None:
            return None
        matched_t3_ids.add(tid)
        return observed

    # 1) 谷歌云盘后台转存任务（Postgres 持久化状态 + 进程内协程存活校验）
    drive_here = bool(_DRIVE_TOPIC_RE.search(thread_hint))
    for job in await gdrive_ops.list_transfer_jobs(conn, limit=6):
        st = str(job.get("status") or "")
        alive = bool(job.get("alive"))
        upd_dt = _parse_iso_dt(job.get("updated_at")) or _parse_iso_dt(job.get("started_at")) or now
        fin_dt = _parse_iso_dt(job.get("finished_at"))
        if st == "cancelled" or (st in ("done", "done_with_errors", "error") and fin_dt and (now - fin_dt) > _RECENT_GDRIVE_DONE):
            continue
        age = status.ago(now - upd_dt)
        total = int(job.get("total_files") or 0)
        processed = int(job.get("processed") or 0)
        copied = int(job.get("copied") or 0)
        exists_n = int(job.get("already_exists") or 0)
        skipped_n = int(job.get("skipped_count") or 0)
        failed_n = int(job.get("failed_count") or 0)
        vol = _fmt_bytes(int(job.get("copied_bytes") or 0))
        progress = round(min(1.0, processed / total), 4) if total > 0 else None
        progress_label = f"{processed}/{total}" if total > 0 else ""
        stale = False
        if st == "running":
            if not alive:
                phase, status_text, stale = "failed", "转存已中断停止", True
            elif (now - upd_dt) > _GDRIVE_STALL_AFTER:
                dur = age.removesuffix("前")
                phase, status_text, stale = "stalled", f"超过 {dur} 无进展，可能卡住了", True
            else:
                phase, status_text = "running", f"正在转存 {progress_label}".strip()
        elif st in ("queued", "scanning"):
            if not alive:
                phase, status_text, stale = "failed", "转存未启动或已中断", True
            else:
                phase = "running" if st == "scanning" else "queued"
                status_text = "正在清点目录树" if st == "scanning" else "排队准备转存"
        elif st == "error":
            phase, status_text = "failed", "转存出错已停"
        elif st == "done_with_errors":
            phase, status_text = "waiting", f"转存结束（{failed_n} 项失败）"
        else:
            phase, status_text = "done", "转存完成"
        parts = [f"已复制 {copied}" + (f"（{vol}）" if vol else "")]
        if exists_n:
            parts.append(f"已有 {exists_n}")
        if skipped_n:
            parts.append(f"跳过 {skipped_n}")
        if failed_n:
            parts.append(f"失败 {failed_n}")
        if job.get("error"):
            parts.append(_first_line(job["error"], 60))
        tasks.append({
            "id": f"gdrive:{job['job_id']}",
            "kind": "gdrive",
            "kind_label": "云盘转存",
            "title": str(job.get("dest_folder") or "谷歌云盘转存")[:60],
            "phase": phase,
            "status_text": status_text,
            "detail": " · ".join(parts),
            "progress": progress,
            "progress_label": progress_label,
            "updated_at": upd_dt.isoformat(timespec="seconds"),
            "started_at": job.get("started_at") or None,
            "age_label": age,
            "stale": stale,
            "here": drive_here,
        })

    # 2) 派活与关联交付单（进行中 + 近 3 小时结案/失败）
    today_d = local_today()
    d_rows = await conn.fetch(
        """SELECT * FROM butler_items
           WHERE atype LIKE 'dispatch%'
             AND (
               status = 'running'
               OR (status = 'accepted' AND (
                     exec->>'state' IN ('queued', 'running', 'sent', 'needs_review')
                     OR exec->>'state' IS NULL
                     OR (exec->>'state' = 'done' AND exec ? 'closed_at' AND NOT (exec ? 'verified_by'))
                  ))
               OR coalesce(decided_at, created_at) > now() - interval '3 hours'
             )
           ORDER BY coalesce(decided_at, created_at) DESC, id DESC
           LIMIT 14"""
    )
    item_ids = [int(r["id"]) for r in d_rows]
    item_event_ids = [
        str((json.loads(r["exec"]) if isinstance(r["exec"], str) else (r["exec"] or {})).get("event_id") or "")
        for r in d_rows
    ]
    item_event_ids = [e for e in item_event_ids if e]
    deliv_by_item: dict[int, dict[str, Any]] = {}
    deliv_by_event: dict[str, dict[str, Any]] = {}
    if item_ids or item_event_ids:
        dv_rows = await conn.fetch(
            """SELECT * FROM dev_deliverables
               WHERE (item_id IS NOT NULL AND item_id = ANY($1::bigint[]))
                  OR (event_id <> '' AND event_id = ANY($2::text[]))
               ORDER BY updated_at DESC, id DESC""",
            item_ids or [-1],
            item_event_ids or [""],
        )
        for dv in dv_rows:
            fmt = t3_dispatch.format_deliverable(dv)
            if dv["item_id"] is not None and int(dv["item_id"]) not in deliv_by_item:
                deliv_by_item[int(dv["item_id"])] = fmt
            if dv["event_id"] and str(dv["event_id"]) not in deliv_by_event:
                deliv_by_event[str(dv["event_id"])] = fmt
    rep_by_item: dict[int, dict[str, Any]] = {}
    if item_ids:
        rp_rows = await conn.fetch(
            "SELECT DISTINCT ON (item_id) item_id, hand, body, created_at FROM hand_reports WHERE item_id = ANY($1::bigint[]) ORDER BY item_id, id DESC",
            item_ids,
        )
        for rp in rp_rows:
            try:
                body_txt = sealer.open(rp["body"]) if rp["body"] else ""
            except ValueError:
                body_txt = ""
            rep_by_item[int(rp["item_id"])] = {"hand": rp["hand"] or "", "at": rp["created_at"], "line": _first_line(body_txt, 80)}

    seen_deliv_ids: set[int] = set()
    for r in d_rows:
        it = butler_items._out(r, sealer, today_d)  # noqa: SLF001
        if it.get("status") in ("rejected", "expired", "undone", "later"):
            continue
        if it.get("mode") == "suggested" and it.get("status") == "open":
            continue
        iid = int(it["id"])
        ex = it.get("exec") if isinstance(it.get("exec"), dict) else {}
        act = it.get("action") if isinstance(it.get("action"), dict) else {}
        dv = deliv_by_item.get(iid) or deliv_by_event.get(str(ex.get("event_id") or ""))
        rep = rep_by_item.get(iid)
        is_here = (it.get("run_id") in thread_runs) or (bool(it.get("concern_key")) and it["concern_key"] in here_keys)
        hand_name = words.hand_label(ex.get("coder_hand") or ex.get("hand") or act.get("coder_hand") or act.get("to") or "")
        proj = str(act.get("project") or ex.get("project") or "").strip()
        created_dt = _parse_iso_dt(it.get("decided_at")) or _parse_iso_dt(it.get("created_at")) or now
        stale = False

        if dv is not None:
            seen_deliv_ids.add(int(dv["id"]))
            d_state = str(dv.get("state") or "")
            upd_dt = _parse_iso_dt(dv.get("updated_at")) or created_dt
            live_t3 = _match_t3(str(dv.get("t3_thread_id") or ""), str(dv.get("t3_env_id") or ""))
            if live_t3 and d_state in ("running", "revising", "merging", "reverting"):
                upd_dt = max(upd_dt, live_t3)
            age = status.ago(now - upd_dt)
            dur = age.removesuffix("前")
            if d_state in ("running", "revising", "merging", "reverting"):
                if live_t3:
                    phase, status_text = "running", f"{dv['status_short']} · 后台运行中"
                elif (now - upd_dt) > _DELIV_STALL_AFTER:
                    phase, status_text, stale = "stalled", f"{dv['status_short']}已 {dur}无回音，可能卡住了", True
                else:
                    phase, status_text = "queued", "等待执行回执"
            elif d_state == "failed":
                phase, status_text = "failed", str(dv.get("status_label") or "没跑成")
            elif d_state in ("conflict_blocked", "needs_fix"):
                phase, status_text = "stalled", "遇到阻塞，后台待排查"
            elif dv.get("awaiting"):
                phase, status_text = "waiting", str(dv.get("status_label") or "等你点头")
            elif d_state in t3_dispatch.AWAITING_STATES:
                phase, status_text = "waiting", "等待后台核验"
            elif d_state in ("deployed", "merged"):
                if (now - upd_dt) > _RECENT_DONE_WINDOW:
                    continue
                phase, status_text = "done", "已上线"
            else:
                continue
            det_parts = [x for x in (dv.get("coder_label") or hand_name, dv.get("project") or proj) if x]
            if dv.get("test_failed"):
                det_parts.append(f"{dv['test_failed']} 项检查没过")
            elif dv.get("test_passed"):
                det_parts.append(f"{dv['test_passed']} 项检查通过")
            if dv.get("status_reason"):
                det_parts.append(_first_line(dv["status_reason"], 60))
            tasks.append({
                "id": f"dispatch:{iid}",
                "kind": "deliverable",
                "kind_label": "改动交付",
                "title": str(dv.get("title") or it.get("title") or f"任务 #{iid}")[:64],
                "phase": phase,
                "status_text": status_text,
                "detail": " · ".join(det_parts),
                "progress": None,
                "progress_label": "",
                "updated_at": upd_dt.isoformat(timespec="seconds"),
                "started_at": it.get("created_at"),
                "age_label": age,
                "stale": stale,
                "here": is_here,
                "item_id": iid,
                "deliverable_id": int(dv["id"]),
                "needs_owner": bool(dv.get("awaiting")),
            })
            continue

        ex_state = str(ex.get("state") or "")
        run_fail = ex.get("run_failure") if isinstance(ex.get("run_failure"), dict) else None
        upd_dt = _parse_iso_dt(ex.get("verified_at")) or _parse_iso_dt(ex.get("reported_at")) or (rep["at"] if rep else None) or created_dt
        live_t3 = _match_t3(str(ex.get("t3_thread_id") or ""), str(ex.get("t3_env_id") or "")) if ex_state in ("queued", "sent", "running", "") and not run_fail else None
        if live_t3:
            upd_dt = max(upd_dt, live_t3)
        age = status.ago(now - upd_dt)
        if run_fail or ex_state == "failed":
            phase = "failed"
            status_text = "没跑成"
            fail_msg = _first_line((run_fail or {}).get("reason") or ex.get("error") or (rep["line"] if rep else ""), 72)
            det_parts = [x for x in (hand_name, proj, fail_msg) if x]
        elif ex_state == "done" and ex.get("verified_by"):
            if (now - upd_dt) > _RECENT_DONE_WINDOW:
                continue
            # “你不在时”仅把 done 派单列作核验过的工作；有落款、引用或自述不等于核验通过。
            evidence = butler_items.dispatch_evidence(iid, act, ex, ex_state)
            label = {"owner_verdict": "本人已确认完成", "program_checks": "程序核验通过",
                     "stored_receipt": "回执已核验"}.get(evidence["evidence_source"])
            if label and evidence["verify_phase"] == "success":
                phase, status_text = "done", label
            else:
                phase, status_text = "waiting", "执行已结束，结果待核验"
            det_parts = [x for x in (hand_name, proj, _first_line(ex.get("verify_summary") or (rep["line"] if rep else ""), 72)) if x]
        elif ex_state == "needs_review" or (ex_state == "done" and not ex.get("verified_by")):
            phase = "waiting"
            status_text = "此前程序核验未通过，待复核" if butler_items.prior_check_not_passed(ex) else "已交回结果，待核验"
            det_parts = [x for x in (hand_name, proj, (rep["line"] if rep else "")) if x]
        elif ex_state == "cancelled":
            continue
        else:
            if live_t3:
                phase, status_text = "running", "执行手正在处理"
            elif (now - upd_dt) > _DISPATCH_STALL_AFTER:
                dur = age.removesuffix("前")
                phase, status_text, stale = "stalled", f"已派出 {dur}，暂未收到进展", True
            else:
                phase, status_text = "queued", "已派出，等待接单或回执"
            det_parts = [x for x in (hand_name, proj) if x]
        tasks.append({
            "id": f"dispatch:{iid}",
            "kind": "dispatch",
            "kind_label": "派活",
            "title": str(it.get("title") or f"派活 #{iid}")[:64],
            "phase": phase,
            "status_text": status_text,
            "detail": " · ".join(det_parts),
            "progress": None,
            "progress_label": "",
            "updated_at": upd_dt.isoformat(timespec="seconds"),
            "started_at": it.get("created_at"),
            "age_label": age,
            "stale": stale,
            "here": is_here,
            "item_id": iid,
        })

    # 3) 独立交付单（未挂在上面派活里的活跃/近期交付）
    extra_dv = await conn.fetch(
        """SELECT * FROM dev_deliverables
           WHERE state = ANY($1::text[])
              OR (state IN ('deployed', 'merged') AND updated_at > now() - interval '3 hours')
           ORDER BY updated_at DESC, id DESC LIMIT 8""",
        sorted(t3_dispatch.OPEN_STATES),
    )
    for r in extra_dv:
        if int(r["id"]) in seen_deliv_ids:
            continue
        dv = t3_dispatch.format_deliverable(r)
        d_state = str(dv.get("state") or "")
        upd_dt = _parse_iso_dt(dv.get("updated_at")) or now
        live_t3 = _match_t3(str(dv.get("t3_thread_id") or ""), str(dv.get("t3_env_id") or ""))
        if live_t3 and d_state in ("running", "revising", "merging", "reverting"):
            upd_dt = max(upd_dt, live_t3)
        age = status.ago(now - upd_dt)
        stale = False
        if d_state in ("running", "revising", "merging", "reverting"):
            if live_t3:
                phase, status_text = "running", f"{dv['status_short']} · 后台运行中"
            elif (now - upd_dt) > _DELIV_STALL_AFTER:
                dur = age.removesuffix("前")
                phase, status_text, stale = "stalled", f"{dv['status_short']}已 {dur}无回音，可能卡住了", True
            else:
                phase, status_text = "queued", "等待执行回执"
        elif d_state == "failed":
            phase, status_text = "failed", str(dv.get("status_label") or "没跑成")
        elif d_state in ("conflict_blocked", "needs_fix"):
            phase, status_text = "stalled", "遇到阻塞，后台待排查"
        elif dv.get("awaiting"):
            phase, status_text = "waiting", str(dv.get("status_label") or "等你点头")
        elif d_state in t3_dispatch.AWAITING_STATES:
            phase, status_text = "waiting", "等待后台核验"
        else:
            phase, status_text = "done", "已上线"
        det_parts = [x for x in (dv.get("coder_label"), dv.get("project")) if x]
        if dv.get("test_passed"):
            det_parts.append(f"{dv['test_passed']} 项检查通过")
        tasks.append({
            "id": f"deliverable:{dv['id']}",
            "kind": "deliverable",
            "kind_label": "改动交付",
            "title": str(dv.get("title") or f"改动 #{dv['id']}")[:64],
            "phase": phase,
            "status_text": status_text,
            "detail": " · ".join(det_parts),
            "progress": None,
            "progress_label": "",
            "updated_at": upd_dt.isoformat(timespec="seconds"),
            "started_at": dv.get("created_at") or None,
            "age_label": age,
            "stale": stale,
            "here": False,
            "deliverable_id": int(dv["id"]),
            "needs_owner": bool(dv.get("awaiting")),
        })

    # 4) 未被派活/交付单覆盖的活跃自动化 T3 线程
    for t in t3_threads:
        tid_s = str(t.get("thread_id") or "")
        if not t.get("is_dispatch") or (tid_s and tid_s in matched_t3_ids):
            continue
        observed = confirmed_t3.get((str(t.get("environment_id") or ""), tid_s))
        updated = observed or _parse_iso_dt(t.get("updated_at"))
        age = status.ago(now - updated) if updated else ""
        tasks.append({
            "id": f"t3:{tid_s or t.get('title', '')[:24]}",
            "kind": "t3",
            "kind_label": "后台执行",
            "title": str(t.get("title") or "T3 执行任务")[:64],
            "phase": "running" if observed else "waiting",
            "status_text": "正在后台运行" if observed else "等待设备确认执行",
            "detail": " · ".join(x for x in (str(t.get("project") or ""), str(t.get("branch") or ""), str(t.get("host") or "")) if x),
            "progress": None,
            "progress_label": "",
            "updated_at": updated.isoformat(timespec="seconds") if updated else None,
            "started_at": None,
            "age_label": age,
            "stale": False,
            "here": False,
        })
    tasks.extend(await t3_workspace.collect_watched_t3_tasks(conn, sealer, thread_id, now, matched_t3_ids=matched_t3_ids))
    for t in tasks: t.setdefault("state", t["phase"]); t.setdefault("status_label", t["status_text"])
    sort_key = lambda x: (not x["here"], not x.get("needs_owner"), _PHASE_RANK.get(x["phase"], 9), -(_parse_iso_dt(x.get("updated_at")) or now).timestamp())
    tasks.sort(key=sort_key)
    # 本对话活跃可停委托与待本人确认项绝不被其他来源任务挤出截断窗口。
    must_keep = [
        t for t in tasks
        if (t.get("here") and t.get("kind") == "subconscious" and t.get("phase") != "failed")
        or t.get("needs_owner")
    ]
    must_ids = {t["id"] for t in must_keep}
    rest = [t for t in tasks if t["id"] not in must_ids]
    selected = must_keep + rest[:max(0, SIDE_TASKS_MAX - len(must_keep))]
    selected.sort(key=sort_key)
    return selected, now_iso
