"""跨端统一 ADHD 执行功能会话引擎（Stage 4，2026-11-26）。

一条 session_id 同步驱动 iOS / Watch / Mac 刘海浮条 / 灵动岛：
- body_doubling（一起做 25/45min）：仅在开启期间允许走神类别感知（用户拍板红线）
- departure（出门时间锚倒计时）
- wind_down（22:45 睡前跑道：自动保存工作断点，绝不强锁电脑屏）
- micro_ignition（2 分钟微点火：复用 dossiers.half_step 直达具体落点，不经过对话）
- energy_anchors（手表第 2 页无字能量锚点：推算黄金窗/过渡窗，全链路零药名与零诊断词）
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from . import apns, clock, viewer
from .seal import Sealer

RESUME_CHECKPOINT_KEY = "adhd.last_resume_checkpoint"
_SESSION_TO_LIVE_MODE: dict[str, tuple[str, str, str]] = {
    "body_doubling": ("focus", "event", "专注进行中"),
    "departure": ("depart", "depart", "准备出门"),
    "wind_down": ("windDown", "wind_down", "睡前收尾"),
    "micro_ignition": ("focus", "event", "2 分钟启动"),
}


def _open_str(sealer: Sealer, raw: str | None) -> str:
    if not raw:
        return ""
    try:
        return sealer.open(raw) if str(raw).startswith("enc:") else str(raw)
    except Exception:  # noqa: BLE001
        return ""


def _open_json(sealer: Sealer, raw: str | None) -> dict[str, Any]:
    txt = _open_str(sealer, raw)
    if not txt:
        return {}
    try:
        obj = json.loads(txt)
        return obj if isinstance(obj, dict) else {}
    except ValueError:
        return {}


async def start_session(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    kind: str,
    title: str = "",
    duration_min: int | None = None,
    target_at: datetime | None = None,
    meta: dict[str, Any] | None = None,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    if kind not in _SESSION_TO_LIVE_MODE:
        raise ValueError("kind 只能是 body_doubling / departure / wind_down / micro_ignition")
    cur_now = now_dt or clock.now()
    eff_target = target_at
    if eff_target is None and duration_min is not None and int(duration_min) > 0:
        eff_target = cur_now + timedelta(minutes=min(240, int(duration_min)))
    elif eff_target is None and kind == "micro_ignition":
        eff_target = cur_now + timedelta(minutes=2)
    elif eff_target is None and kind == "body_doubling":
        eff_target = cur_now + timedelta(minutes=25)

    # 结束同 kind 的旧活跃会话，避免多张灵动岛重叠
    await conn.execute(
        "UPDATE adhd_sessions SET status='completed', ended_at=$2, updated_at=now() WHERE kind=$1 AND status='active'",
        kind, cur_now,
    )
    row = await conn.fetchrow(
        """INSERT INTO adhd_sessions (kind, status, title_sealed, target_at, started_at, meta_sealed, updated_at)
           VALUES ($1, 'active', $2, $3, $4, $5, now())
           RETURNING id, kind, status, started_at, target_at, revision""",
        kind,
        sealer.seal(str(title or "")[:120]) if title else "",
        eff_target,
        cur_now,
        sealer.seal(json.dumps(meta or {}, ensure_ascii=False)) if meta else "",
    )
    sid = str(row["id"])
    live_mode, tpl, default_label = _SESSION_TO_LIVE_MODE[kind]
    clean_title = str(title or "").strip()[:120]
    ttl_s = max(600, int((eff_target - cur_now).total_seconds()) + 600) if eff_target else 7200
    await apns.sync_live_lane(
        conn,
        source="focus",
        active=True,
        mode=live_mode,
        title=clean_title or default_label,
        subtitle=default_label if clean_title else "",
        target_ts=eff_target.timestamp() if eff_target else None,
        is_running=True,
        session_kind=kind,
        active_session_id=sid,
        deep_link="hakoniwa://desk",
        template_key=tpl,
        ttl_seconds=ttl_s,
        now_dt=cur_now,
    )
    return {
        "session_id": sid,
        "kind": row["kind"],
        "status": row["status"],
        "title": clean_title,
        "started_at": row["started_at"].isoformat(),
        "target_at": row["target_at"].isoformat() if row["target_at"] else None,
        "live_mode": live_mode,
        "revision": int(row["revision"]),
    }


async def extend_session(
    conn: asyncpg.Connection,
    sealer: Sealer,
    session_id: str,
    *,
    add_minutes: int = 10,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """延后正在进行的专注/出门会话（供灵动岛 +10 分钟原生按钮与跨端调用）。"""
    cur_now = now_dt or clock.now()
    delta_min = max(1, min(120, int(add_minutes)))
    row = await conn.fetchrow(
        """UPDATE adhd_sessions
           SET target_at = GREATEST(coalesce(target_at, $2), $2) + make_interval(mins => $3),
               revision = revision + 1,
               updated_at = now()
           WHERE id = $1::uuid AND status = 'active'
           RETURNING id, kind, status, title_sealed, started_at, target_at, revision""",
        session_id, cur_now, delta_min,
    )
    if row is None:
        raise ValueError("找不到进行中的会话")
    sid = str(row["id"])
    kind = str(row["kind"])
    live_mode, tpl, default_label = _SESSION_TO_LIVE_MODE.get(kind, ("focus", "event", "专注进行中"))
    clean_title = _open_str(sealer, row["title_sealed"]).strip()
    eff_target = row["target_at"]
    ttl_s = max(600, int((eff_target - cur_now).total_seconds()) + 600) if eff_target else 7200
    await apns.sync_live_lane(
        conn,
        source="focus",
        active=True,
        mode=live_mode,
        title=clean_title or default_label,
        subtitle=default_label if clean_title else "",
        target_ts=eff_target.timestamp() if eff_target else None,
        is_running=True,
        session_kind=kind,
        active_session_id=sid,
        deep_link="hakoniwa://desk",
        template_key=tpl,
        ttl_seconds=ttl_s,
        now_dt=cur_now,
    )
    return {
        "session_id": sid,
        "kind": kind,
        "status": row["status"],
        "title": clean_title,
        "started_at": row["started_at"].isoformat(),
        "target_at": eff_target.isoformat() if eff_target else None,
        "live_mode": live_mode,
        "revision": int(row["revision"]),
        "added_minutes": delta_min,
    }


async def end_session(
    conn: asyncpg.Connection,
    sealer: Sealer,
    session_id: str,
    *,
    status: str = "completed",
    resume_note: str = "",
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    st = status if status in ("completed", "cancelled", "paused") else "completed"
    cur_now = now_dt or clock.now()
    note_clean = str(resume_note or "").strip()[:240]
    row = await conn.fetchrow(
        """UPDATE adhd_sessions
           SET status = $2,
               ended_at = $3,
               resume_note_sealed = CASE WHEN $4 <> '' THEN $4 ELSE resume_note_sealed END,
               revision = revision + 1,
               updated_at = now()
           WHERE id = $1::uuid
           RETURNING id, kind, status, title_sealed, ended_at, revision""",
        session_id, st, cur_now, sealer.seal(note_clean) if note_clean else "",
    )
    if row is None:
        raise ValueError("找不到对应会话")
    if note_clean:
        await save_resume_checkpoint(conn, sealer, note=note_clean, session_id=str(row["id"]), now_dt=cur_now)
    clean_title = _open_str(sealer, row["title_sealed"]).strip()
    await apns.sync_live_lane(
        conn,
        source="focus",
        active=False,
        end_title="已完成" if st == "completed" else "已结束",
        end_subtitle=clean_title,
        now_dt=cur_now,
    )
    return {"session_id": str(row["id"]), "kind": row["kind"], "status": row["status"], "revision": int(row["revision"])}


async def save_resume_checkpoint(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    note: str,
    app_name: str = "",
    workspace: str = "",
    session_id: str | None = None,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """保存 1 行「做到哪儿了」工作断点（22:45 自动保存或手动暂停保存，绝不锁屏）。"""
    clean_note = str(note or "").strip()[:240]
    if not clean_note:
        raise ValueError("断点内容不能为空")
    cur_now = now_dt or clock.now()
    obj = {
        "note": clean_note,
        "app": str(app_name or "").strip()[:60],
        "workspace": str(workspace or "").strip()[:80],
        "session_id": str(session_id or "")[:64],
        "saved_at": cur_now.isoformat(),
    }
    await conn.execute(
        """INSERT INTO settings (key, value, updated_by, updated_at)
           VALUES ($1, $2, 'owner', now())
           ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = 'owner', updated_at = now()""",
        RESUME_CHECKPOINT_KEY,
        sealer.seal(json.dumps(obj, ensure_ascii=False)),
    )
    return obj


async def report_session_focus_category(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    session_id: str,
    category: str,
    app_name: str = "",
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """仅在活跃 body_doubling 会话期间接收前景 App 类别变化（用户拍板：非陪做期间严禁抓包走神）。"""
    cur_now = now_dt or clock.now()
    row = await conn.fetchrow(
        "SELECT id, kind, status, meta_sealed FROM adhd_sessions WHERE id = $1::uuid",
        session_id,
    )
    if row is None or row["kind"] != "body_doubling" or row["status"] != "active":
        return {"accepted": False, "reason": "no_active_body_doubling"}
    cat = str(category or "other").strip().lower()[:32]
    meta = _open_json(sealer, row["meta_sealed"])
    events_list = list(meta.get("focus_categories") or [])[-29:]
    events_list.append({"at": cur_now.isoformat(), "category": cat, "app": str(app_name or "")[:40]})
    meta["focus_categories"] = events_list
    meta["latest_category"] = cat
    drift_warn = cat in ("social", "video", "shopping", "game", "entertainment")
    meta["drift_count"] = int(meta.get("drift_count") or 0) + (1 if drift_warn else 0)
    await conn.execute(
        "UPDATE adhd_sessions SET meta_sealed = $2, revision = revision + 1, updated_at = now() WHERE id = $1::uuid",
        session_id, sealer.seal(json.dumps(meta, ensure_ascii=False)),
    )
    return {"accepted": True, "category": cat, "gentle_nudge": drift_warn}


async def record_energy_anchor(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    source: str = "watch",
    recorded_at: datetime | None = None,
    tz_id: str = "Asia/Tokyo",
) -> dict[str, Any]:
    """登记无字能量锚点（仅时间戳，零药名、零医学词）。"""
    tz = ZoneInfo(tz_id)
    ts = (recorded_at or clock.now()).astimezone(tz)
    row = await conn.fetchrow(
        "INSERT INTO energy_anchors (recorded_at, local_day, source, note_sealed) VALUES ($1, $2, $3, '') RETURNING id, recorded_at, local_day",
        ts, ts.date(), str(source or "watch")[:32],
    )
    del sealer
    return {"id": int(row["id"]), "recorded_at": row["recorded_at"].astimezone(tz).isoformat(), "local_day": row["local_day"].isoformat()}


async def compute_energy_arc(
    conn: asyncpg.Connection,
    local_day: date,
    *,
    now_dt: datetime,
    tz_id: str = "Asia/Tokyo",
) -> dict[str, Any]:
    """根据当日能量锚点推算中性节律区间（起势 / 黄金专注窗 / 平稳段 / 收坡提醒），零医学词。"""
    tz = ZoneInfo(tz_id)
    now_loc = now_dt.astimezone(tz)
    rows = await conn.fetch(
        "SELECT id, recorded_at, source FROM energy_anchors WHERE local_day = $1 ORDER BY recorded_at ASC LIMIT 4",
        local_day,
    )
    if not rows:
        return {"anchored": False, "phase": "unmarked", "anchors": [], "windows": []}
    first_at = rows[0]["recorded_at"].astimezone(tz)
    elapsed_h = (now_loc - first_at).total_seconds() / 3600.0
    if elapsed_h < 0.5:
        phase = "starting"
    elif elapsed_h < 5.5:
        phase = "golden"
    elif elapsed_h < 8.5:
        phase = "steady"
    elif elapsed_h < 10.5:
        phase = "taper"
    else:
        phase = "evening"
    return {
        "anchored": True,
        "phase": phase,
        "anchors": [{"id": int(r["id"]), "at": r["recorded_at"].astimezone(tz).strftime("%H:%M"), "source": r["source"]} for r in rows],
        "windows": [
            {"kind": "golden", "label": "高专注窗", "start": (first_at + timedelta(minutes=45)).strftime("%H:%M"), "end": (first_at + timedelta(hours=5, minutes=30)).strftime("%H:%M")},
            {"kind": "taper", "label": "柔和收坡", "start": (first_at + timedelta(hours=8, minutes=30)).strftime("%H:%M"), "end": (first_at + timedelta(hours=10, minutes=30)).strftime("%H:%M")},
        ],
    }


async def get_micro_ignition(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, Any] | None:
    """2 分钟微点火：直接复用 dossiers.half_step 最高优半步，跳过聊天直达具体动作。"""
    row = await conn.fetchrow(
        """SELECT slug, title, project, half_step_sealed, narrative_sealed
           FROM dossiers
           WHERE status IN ('active', 'waiting') AND half_step_sealed <> ''
           ORDER BY priority ASC, updated_at DESC LIMIT 1"""
    )
    if row is None:
        return None
    half = _open_str(sealer, row["half_step_sealed"]).strip()
    if not half:
        return None
    return {
        "slug": row["slug"],
        "title": str(row["title"] or "")[:80],
        "project": str(row["project"] or "")[:60],
        "half_step": half[:200],
        "duration_sec": 120,
        "deep_link": f"hakoniwa://desk?dossier={row['slug']}",
    }


async def get_active_snapshot(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    day: date,
    tz_id: str = "Asia/Tokyo",
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    tz = ZoneInfo(tz_id)
    cur_now = (now_dt or clock.now()).astimezone(tz)
    stale_cutoff = cur_now - timedelta(hours=3)
    if viewer.writes_allowed():
        await conn.execute(
            """UPDATE adhd_sessions
               SET status = 'completed', ended_at = coalesce(target_at, started_at), updated_at = now()
               WHERE status = 'active'
                 AND ((target_at IS NOT NULL AND target_at < $1)
                      OR (target_at IS NULL AND started_at < $2))""",
            stale_cutoff, cur_now - timedelta(hours=12),
        )
    sess_rows = await conn.fetch(
        """SELECT id, kind, status, title_sealed, target_at, started_at, meta_sealed, revision
           FROM adhd_sessions
           WHERE status = 'active'
             AND ((target_at IS NOT NULL AND target_at >= $1)
                  OR (target_at IS NULL AND started_at >= $2))
           ORDER BY started_at DESC LIMIT 6""",
        stale_cutoff, cur_now - timedelta(hours=12),
    )
    active_sessions = []
    for r in sess_rows:
        live_mode = _SESSION_TO_LIVE_MODE.get(r["kind"], ("standby", "event"))[0]
        rem_sec = int(max(0, (r["target_at"] - cur_now).total_seconds())) if r["target_at"] else None
        active_sessions.append({
            "session_id": str(r["id"]),
            "kind": r["kind"],
            "live_mode": live_mode,
            "title": _open_str(sealer, r["title_sealed"]),
            "started_at": r["started_at"].astimezone(tz).isoformat(),
            "target_at": r["target_at"].astimezone(tz).isoformat() if r["target_at"] else None,
            "remaining_sec": rem_sec,
            "revision": int(r["revision"]),
        })
    raw_cp = await conn.fetchval("SELECT value FROM settings WHERE key = $1", RESUME_CHECKPOINT_KEY)
    resume_cp = _open_json(sealer, str(raw_cp)) if raw_cp else None
    energy_arc = await compute_energy_arc(conn, day, now_dt=cur_now, tz_id=tz_id)
    ignition = await get_micro_ignition(conn, sealer)
    return {
        "day": day.isoformat(),
        "now": cur_now.isoformat(timespec="seconds"),
        "active_sessions": active_sessions,
        "resume_checkpoint": resume_cp if resume_cp else None,
        "energy_arc": energy_arc,
        "micro_ignition": ignition,
    }
