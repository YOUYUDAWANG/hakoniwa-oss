"""外出自动收口、六路手机信号消费、EventKit 分代快照、端侧 OCR 摘记与手表 75 秒书签切片（Stage 2）。

复用既有 settings['review.place_anchors'] 封存锚点（不建第二套地点库），由 life_state 统一调用。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from . import life_state_math, place_names
from .seal import Sealer

PLACE_ANCHORS_KEY = "review.place_anchors"
_HOME_LABELS = frozenset({"家", "家里", "家中", "住所", "Home", "home"})
_TRANSIENT_PREFIX_RE = re.compile(r"^(?:到达|抵达|离开|出发)\s+")


def _open_str(sealer: Sealer, raw: str | None) -> str:
    if not raw:
        return ""
    try:
        return sealer.open(raw) if str(raw).startswith("enc:") else str(raw)
    except Exception:  # noqa: BLE001
        return ""


def _open_json(sealer: Sealer, raw: str | None) -> Any:
    txt = _open_str(sealer, raw)
    if not txt:
        return None
    try:
        return json.loads(txt)
    except ValueError:
        return None


def _is_home_label(label: str, home_aliases: set[str]) -> bool:
    clean = _TRANSIENT_PREFIX_RE.sub("", (label or "").strip())
    return clean in _HOME_LABELS or clean.lower() in home_aliases


async def load_home_aliases(conn: asyncpg.Connection, sealer: Sealer) -> tuple[set[str], list[dict[str, Any]]]:
    raw = await conn.fetchval("SELECT value FROM settings WHERE key = $1", PLACE_ANCHORS_KEY)
    anchors = _open_json(sealer, str(raw)) if raw else []
    if not isinstance(anchors, list):
        anchors = []
    aliases = {x.lower() for x in _HOME_LABELS}
    for a in anchors:
        if not isinstance(a, dict):
            continue
        if a.get("is_home") or str(a.get("name") or "").strip() in _HOME_LABELS:
            for tok in [a.get("name"), a.get("address"), *(a.get("aliases") or [])]:
                s = str(tok or "").strip().lower()
                if s:
                    aliases.add(s)
    return aliases, anchors


async def ingest_eventkit_snapshot(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    kind: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """按 (installation_id, kind) 分代收齐 EventKit 日历/提醒快照。
    只有收齐全部分片且未截断，才替换有效视图；缺块/截断绝不误删旧事项，解决 A->B->A 哈希吞变。
    """
    install_id = str(payload.get("installation_id") or "default-iphone").strip()[:80]
    seq = int(payload.get("snapshot_seq") or 0)
    total = max(1, min(int(payload.get("total") or 1), 64))
    part = max(0, min(int(payload.get("part") or 0), total - 1))
    truncated = bool(payload.get("truncated"))
    items = payload.get("items") if isinstance(payload.get("items"), list) else []
    captured_raw = payload.get("captured_at")
    try:
        captured_at = datetime.fromisoformat(str(captured_raw).replace("Z", "+00:00")) if captured_raw else datetime.now().astimezone()
    except ValueError:
        captured_at = datetime.now().astimezone()

    row = await conn.fetchrow(
        "SELECT snapshot_seq, total_parts, received_parts, truncated, active_sealed, active_count FROM iphone_snapshots WHERE installation_id=$1 AND kind=$2 FOR UPDATE",
        install_id, kind,
    )
    if row is not None and seq > 0 and seq < int(row["snapshot_seq"]):
        return {"accepted": False, "reason": "stale_seq", "seq": seq}

    is_new_gen = row is None or seq == 0 or seq > int(row["snapshot_seq"])
    parts_map: dict[str, Any] = {} if is_new_gen else (json.loads(row["received_parts"]) if isinstance(row["received_parts"], str) else dict(row["received_parts"] or {}))
    parts_map[str(part)] = items
    complete = len(parts_map) >= total
    eff_truncated = truncated or (not is_new_gen and bool(row["truncated"]))
    eff_seq = seq if seq > 0 else (int(row["snapshot_seq"]) + 1 if row else 1)

    active_sealed = row["active_sealed"] if row is not None else ""
    active_count = int(row["active_count"]) if row is not None else 0
    merged_items: list[Any] | None = None
    if complete and not eff_truncated:
        merged: list[Any] = []
        for idx in range(total):
            merged.extend(parts_map.get(str(idx)) or [])
        active_sealed = sealer.seal(json.dumps(merged, ensure_ascii=False))
        active_count = len(merged)
        merged_items = merged

    await conn.execute(
        """INSERT INTO iphone_snapshots
             (installation_id, kind, snapshot_seq, captured_at, total_parts, received_parts, complete, truncated, active_sealed, active_count, updated_at)
           VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7, $8, $9, $10, now())
           ON CONFLICT (installation_id, kind) DO UPDATE
             SET snapshot_seq = EXCLUDED.snapshot_seq,
                 captured_at = EXCLUDED.captured_at,
                 total_parts = EXCLUDED.total_parts,
                 received_parts = EXCLUDED.received_parts,
                 complete = EXCLUDED.complete,
                 truncated = EXCLUDED.truncated,
                 active_sealed = EXCLUDED.active_sealed,
                 active_count = EXCLUDED.active_count,
                 updated_at = now()""",
        install_id, kind, eff_seq, captured_at, total, json.dumps(parts_map, ensure_ascii=False),
        complete, eff_truncated, active_sealed, active_count,
    )
    res: dict[str, Any] = {
        "accepted": True,
        "seq": eff_seq,
        "complete": complete,
        "truncated": eff_truncated,
        "active_count": active_count,
    }
    if merged_items is not None:
        res["merged_items"] = merged_items
    return res


async def ingest_photo_ocr(
    conn: asyncpg.Connection,
    sealer: Sealer,
    payload: dict[str, Any],
    tz: ZoneInfo,
) -> dict[str, Any]:
    """接收手机端侧 Apple Vision OCR 结构化摘记（严禁原图字节入库）。"""
    asset_id = str(payload.get("asset_id") or "").strip()[:120]
    if not asset_id:
        raise ValueError("缺少 asset_id")
    # 防误传原图/base64
    for forbidden_key in ("image_base64", "image_bytes", "jpeg", "png", "thumbnail"):
        if payload.get(forbidden_key):
            raise ValueError("端侧 OCR 只收结构化文本摘记，不收原图字节")
    raw_taken = payload.get("taken_at")
    taken_at = datetime.fromisoformat(str(raw_taken).replace("Z", "+00:00")) if raw_taken else datetime.now(tz)
    local_day = taken_at.astimezone(tz).date()
    note_kind = str(payload.get("note_kind") or "general").strip()[:32]
    conf = max(0.0, min(1.0, float(payload.get("confidence") or 0.0)))
    clean_payload = {
        "summary": str(payload.get("summary") or "")[:600],
        "merchant": str(payload.get("merchant") or "")[:120],
        "amount": payload.get("amount"),
        "currency": str(payload.get("currency") or "")[:8],
        "lines": [str(x)[:160] for x in (payload.get("lines") or [])[:12]],
        "place": str(payload.get("place") or "")[:80],
    }
    sealed = sealer.seal(json.dumps(clean_payload, ensure_ascii=False))
    await conn.execute(
        """INSERT INTO photo_ocr_notes (asset_id, taken_at, local_day, note_kind, confidence, payload_sealed, revoked_at, updated_at)
           VALUES ($1, $2, $3, $4, $5, $6, NULL, now())
           ON CONFLICT (asset_id) DO UPDATE
             SET taken_at = EXCLUDED.taken_at,
                 local_day = EXCLUDED.local_day,
                 note_kind = EXCLUDED.note_kind,
                 confidence = EXCLUDED.confidence,
                 payload_sealed = EXCLUDED.payload_sealed,
                 revoked_at = NULL,
                 updated_at = now()""",
        asset_id, taken_at, local_day, note_kind, conf, sealed,
    )
    return {"asset_id": asset_id, "local_day": local_day.isoformat(), "note_kind": note_kind}


async def ingest_watch_bookmark(
    conn: asyncpg.Connection,
    sealer: Sealer,
    payload: dict[str, Any],
    tz: ZoneInfo,
) -> dict[str, Any]:
    """登记手表操作按钮 / 双指互点时间书签，并尝试从已有录音转写中截取 -45s..+30s 片段。"""
    bid = str(payload.get("id") or "").strip()[:120]
    raw_at = payload.get("recorded_at") or payload.get("at")
    rec_at = datetime.fromisoformat(str(raw_at).replace("Z", "+00:00")) if raw_at else datetime.now(tz)
    if not bid:
        bid = "bm:" + hashlib.sha1(rec_at.isoformat().encode("utf-8")).hexdigest()[:16]
    local_day = rec_at.astimezone(tz).date()
    seg_id = str(payload.get("segment_id") or payload.get("segment_client_id") or "")[:120]
    offset_sec = max(0.0, float(payload.get("offset_sec") or 0.0))

    # 若录音切片已落库，提取书签前后 [-45s, +30s] 窗口句段
    clip_text = await extract_bookmark_clip(conn, sealer, rec_at, tz)
    status = "extracted" if clip_text else "pending"
    await conn.execute(
        """INSERT INTO watch_bookmarks (id, recorded_at, local_day, segment_client_id, offset_sec, clip_transcript_sealed, status, updated_at)
           VALUES ($1, $2, $3, $4, $5, $6, $7, now())
           ON CONFLICT (id) DO UPDATE
             SET clip_transcript_sealed = CASE WHEN EXCLUDED.clip_transcript_sealed <> '' THEN EXCLUDED.clip_transcript_sealed ELSE watch_bookmarks.clip_transcript_sealed END,
                 status = CASE WHEN EXCLUDED.status = 'extracted' THEN 'extracted' ELSE watch_bookmarks.status END,
                 updated_at = now()""",
        bid, rec_at, local_day, seg_id, offset_sec, sealer.seal(clip_text) if clip_text else "", status,
    )
    return {"id": bid, "local_day": local_day.isoformat(), "status": status}


async def extract_bookmark_clip(
    conn: asyncpg.Connection,
    sealer: Sealer,
    bookmark_at: datetime,
    tz: ZoneInfo,
) -> str:
    """从命中时间窗的 day_recordings 里截出 [-45s, +30s] 的高优书签片段文本。"""
    lo = bookmark_at - timedelta(seconds=45)
    hi = bookmark_at + timedelta(seconds=30)
    rows = await conn.fetch(
        """SELECT started_at, ended_at, transcript FROM day_recordings
           WHERE started_at <= $2 AND ended_at >= $1
           ORDER BY started_at ASC LIMIT 3""",
        lo, hi,
    )
    if not rows:
        return ""
    snippets: list[str] = []
    for r in rows:
        txt = _open_str(sealer, r["transcript"]).strip()
        if not txt:
            continue
        lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
        if not lines:
            continue
        # 若行首含 [HH:MM] / HH:MM:SS，按精确时刻筛选 [-45s, +30s]；无时间戳时才按起止线性比例截取
        lo_loc, hi_loc = lo.astimezone(tz), hi.astimezone(tz)
        base_d = r["started_at"].astimezone(tz).date()
        timed_hits: list[str] = []
        has_ts = False
        for ln in lines:
            m_ts = re.match(r"^\[?(\d{1,2}):(\d{2})(?::(\d{2}))?\]?", ln)
            if not m_ts:
                continue
            has_ts = True
            hh, mm, ss = int(m_ts.group(1)), int(m_ts.group(2)), int(m_ts.group(3) or 0)
            if 0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59:
                cand = datetime(base_d.year, base_d.month, base_d.day, hh, mm, ss, tzinfo=tz)
                if cand < r["started_at"].astimezone(tz) - timedelta(hours=6):
                    cand += timedelta(days=1)
                if lo_loc <= cand <= hi_loc:
                    timed_hits.append(ln)
        if has_ts and timed_hits:
            snippets.append("\n".join(timed_hits))
            continue
        dur = max(1.0, (r["ended_at"] - r["started_at"]).total_seconds())
        rel_lo = max(0.0, (lo - r["started_at"]).total_seconds() / dur)
        rel_hi = min(1.0, (hi - r["started_at"]).total_seconds() / dur)
        i0 = max(0, int(len(lines) * rel_lo) - 1)
        i1 = min(len(lines), max(i0 + 1, int(len(lines) * rel_hi) + 1))
        snippets.append("\n".join(lines[i0:i1]))
    return "\n".join(snippets)[:1200]


async def load_phone_signals_summary(
    conn: asyncpg.Connection,
    sealer: Sealer,
    local_day: date,
    tz: ZoneInfo,
) -> dict[str, Any]:
    """按证据强弱消费六路手机信号（辅助锚，绝不当强诊断）。"""
    day_lo = datetime.combine(local_day, time.min, tz)
    day_hi = day_lo + timedelta(days=1)
    rows = await conn.fetch(
        """SELECT kind, occurred_at, payload FROM events
           WHERE source = 'iphone'
             AND kind = ANY($1::text[])
             AND occurred_at >= $2 AND occurred_at < $3
           ORDER BY occurred_at ASC LIMIT 400""",
        ["battery_state", "audio_route", "device_state", "network_state", "geofence_transition", "motion_activity"],
        day_lo, day_hi,
    )
    first_unplug: str | None = None
    last_plug_in: str | None = None
    battery_seen = False
    latest_battery_state: str | None = None
    first_unlock: str | None = None
    headphone_sessions: list[dict[str, str]] = []
    geofences: list[dict[str, Any]] = []
    net_latest: str | None = None

    for r in rows:
        p = _open_json(sealer, r["payload"]) or {}
        if not isinstance(p, dict):
            continue
        at_loc = r["occurred_at"].astimezone(tz)
        hhmm = at_loc.strftime("%H:%M")
        k = str(r["kind"])
        st = str(p.get("state") or "")
        detail = str(p.get("detail") or "")
        if k == "battery_state":
            battery_seen = True
            if st:
                latest_battery_state = st
            if st == "unplugged":
                if first_unplug is None and at_loc.hour >= 5:
                    first_unplug = hhmm
                if at_loc.hour >= 18:
                    last_plug_in = None
            elif st in ("charging", "full") and at_loc.hour >= 18:
                last_plug_in = hhmm
        elif k == "device_state" and st == "unlocked" and first_unlock is None and at_loc.hour >= 5:
            first_unlock = hhmm
        elif k == "audio_route" and st == "connected" and len(headphone_sessions) < 8:
            headphone_sessions.append({"at": hhmm, "device": detail[:40]})
        elif k == "geofence_transition":
            geofences.append({"at": at_loc.isoformat(), "hhmm": hhmm, "state": st, "place": detail[:40]})
        elif k == "network_state" and st:
            net_latest = st

    # 读取最新完整 EventKit 快照计数
    snap_rows = await conn.fetch(
        "SELECT kind, active_count, captured_at, complete, truncated FROM iphone_snapshots ORDER BY updated_at DESC"
    )
    eventkit = {
        str(sr["kind"]): {
            "count": int(sr["active_count"]),
            "complete": bool(sr["complete"]),
            "truncated": bool(sr["truncated"]),
            "captured_at": sr["captured_at"].astimezone(tz).isoformat() if sr["captured_at"] else None,
        }
        for sr in snap_rows
    }
    return {
        "first_unplug": first_unplug,
        "last_plug_in": last_plug_in,
        "battery_seen": battery_seen,
        "latest_battery_state": latest_battery_state,
        "first_unlock": first_unlock,
        "headphone_connects": headphone_sessions,
        "geofence_transitions": geofences,
        "latest_network": net_latest,
        "eventkit_snapshots": eventkit,
    }


def _is_unnamed_place(label: str, anchors: list[dict[str, Any]]) -> bool:
    s = (label or "").strip()
    if not s or _TRANSIENT_PREFIX_RE.match(s):
        return False
    low = s.lower()
    for a in anchors:
        if not isinstance(a, dict):
            continue
        for tok in [a.get("name"), a.get("address"), *(a.get("aliases") or [])]:
            if tok and str(tok).strip().lower() == low:
                return False
    # 含「丁目 / 区 / 市 / 町」等门牌/街道式地名视为待命名常去地点候选
    return bool(re.search(r"(?:丁目|番地|\d+-\d+|区.+[町丁目]|市.+[町丁目])", s))


async def refresh_pending_bookmarks(
    conn: asyncpg.Connection,
    sealer: Sealer,
    local_day: date,
    tz: ZoneInfo,
) -> int:
    """录音后到时，把当天仍处于 pending 的手表书签补齐 [-45s, +30s] 片段。"""
    rows = await conn.fetch(
        "SELECT id, recorded_at FROM watch_bookmarks WHERE local_day = $1 AND status = 'pending' ORDER BY recorded_at ASC LIMIT 30",
        local_day,
    )
    updated = 0
    for r in rows:
        clip = await extract_bookmark_clip(conn, sealer, r["recorded_at"], tz)
        if clip:
            await conn.execute(
                "UPDATE watch_bookmarks SET clip_transcript_sealed = $2, status = 'extracted', updated_at = now() WHERE id = $1",
                r["id"], sealer.seal(clip),
            )
            updated += 1
    return updated


async def load_day_ocr_and_bookmarks(
    conn: asyncpg.Connection,
    sealer: Sealer,
    local_day: date,
    tz: ZoneInfo,
) -> dict[str, list[dict[str, Any]]]:
    ocr_rows = await conn.fetch(
        """SELECT asset_id, taken_at, note_kind, confidence, payload_sealed
           FROM photo_ocr_notes WHERE local_day = $1 AND revoked_at IS NULL
           ORDER BY taken_at ASC LIMIT 40""",
        local_day,
    )
    bm_rows = await conn.fetch(
        """SELECT id, recorded_at, segment_client_id, offset_sec, clip_transcript_sealed, status
           FROM watch_bookmarks WHERE local_day = $1 ORDER BY recorded_at ASC LIMIT 40""",
        local_day,
    )
    return {
        "photo_ocr": [
            {
                "asset_id": r["asset_id"],
                "taken_at": r["taken_at"].astimezone(tz).isoformat(),
                "note_kind": r["note_kind"],
                "confidence": round(float(r["confidence"] or 0.0), 3),
                "payload": _open_json(sealer, r["payload_sealed"]) or {},
            }
            for r in ocr_rows
        ],
        "watch_bookmarks": [
            {
                "id": r["id"],
                "recorded_at": r["recorded_at"].astimezone(tz).isoformat(),
                "segment_client_id": r["segment_client_id"],
                "offset_sec": round(float(r["offset_sec"] or 0.0), 1),
                "status": r["status"],
                "clip": _open_str(sealer, r["clip_transcript_sealed"]),
            }
            for r in bm_rows
        ],
    }


async def _pick_place_alias_suggestion(
    conn: asyncpg.Connection,
    sealer: Sealer,
    local_day: date,
    anchors: list[dict[str, Any]],
    candidate_labels: list[str],
) -> dict[str, Any] | None:
    """每天最多建议 1 个连续到访 >= 3 次的未命名常去地点（不弹窗、只在收口卡末行轻问一句）。"""
    clean_cands = [c for c in candidate_labels if _is_unnamed_place(c, anchors)]
    if not clean_cands:
        return None
    since_d = local_day - timedelta(days=30)
    rows = await conn.fetch(
        "SELECT name, area, arrived_at FROM place_visits WHERE on_date BETWEEN $1 AND $2 ORDER BY arrived_at DESC LIMIT 300",
        since_d, local_day,
    )
    counts: dict[str, int] = {}
    last_at: dict[str, datetime] = {}
    for r in rows:
        raw_n = _open_str(sealer, r["name"]) or _open_str(sealer, r["area"])
        lbl = place_names.name(raw_n)
        if not lbl or not _is_unnamed_place(lbl, anchors):
            continue
        counts[lbl] = counts.get(lbl, 0) + 1
        if lbl not in last_at:
            last_at[lbl] = r["arrived_at"]
    for c in clean_cands:
        if counts.get(c, 0) >= 3:
            return {
                "raw_label": c,
                "visits_30d": counts[c],
                "prompt": f"「{c}」近 30 天去过 {counts[c]} 次，要给它起个常去地点别名吗？",
            }
    return None


async def build_day_outings(
    conn: asyncpg.Connection,
    sealer: Sealer,
    local_day: date,
    tz: ZoneInfo,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """把当天离家外出聚合成稳定锚点的 outing 片段 + <=4 行收口摘要，迟到小票/转写只修订同一片段。"""
    home_aliases, anchors = await load_home_aliases(conn, sealer)
    day_lo = datetime.combine(local_day, time.min, tz)
    day_hi = day_lo + timedelta(days=1)

    v_rows = await conn.fetch(
        """SELECT client_id, arrived_at, departed_at, name, area
           FROM place_visits
           WHERE on_date = $1 OR (arrived_at < $3 AND coalesce(departed_at, arrived_at) >= $2)
           ORDER BY arrived_at ASC""",
        local_day, day_lo, day_hi,
    )
    t_rows = await conn.fetch(
        """SELECT tapped_at, card, merchant, amount, station_name
           FROM transit_taps WHERE tapped_at >= $1 AND tapped_at < $2
           ORDER BY tapped_at ASC""",
        day_lo, day_hi,
    )
    tx_rows = await conn.fetch(
        """SELECT id, occurred_at, direction, amount, currency, category, merchant
           FROM transactions
           WHERE on_date = $1 AND book = '个人收支' AND direction = '支出' AND dup_of IS NULL AND void_reason = ''
           ORDER BY occurred_at ASC NULLS LAST, id ASC""",
        local_day,
    )
    ph_rows = await conn.fetch(
        "SELECT taken_at FROM photo_assets WHERE taken_at >= $1 AND taken_at < $2 AND NOT trashed",
        day_lo, day_hi,
    )
    ocr_rows = await conn.fetch(
        "SELECT asset_id, taken_at, note_kind, payload_sealed FROM photo_ocr_notes WHERE local_day = $1 AND revoked_at IS NULL",
        local_day,
    )
    bm_rows = await conn.fetch(
        "SELECT id, recorded_at, status FROM watch_bookmarks WHERE local_day = $1",
        local_day,
    )
    rec_rows = await conn.fetch(
        "SELECT client_id, started_at, ended_at, flagged FROM day_recordings WHERE on_date = $1",
        local_day,
    )

    # 切分外出段：遇到「家」停留即作为收口边界；其余非家停留与刷卡并入当前外出
    events_seq: list[dict[str, Any]] = []
    for r in v_rows:
        raw_name = _open_str(sealer, r["name"])
        raw_area = _open_str(sealer, r["area"])
        lbl_raw = raw_name or raw_area
        if _TRANSIENT_PREFIX_RE.match(lbl_raw.strip()):
            is_h = _is_home_label(lbl_raw, home_aliases)
            if is_h:
                events_seq.append({"type": "home_mark", "start": r["arrived_at"], "end": r["departed_at"] or r["arrived_at"], "leaving": lbl_raw.strip().startswith(("离开", "出发"))})
            continue
        clean_lbl = place_names.name(lbl_raw) or lbl_raw.strip()[:40]
        if _is_home_label(clean_lbl, home_aliases):
            events_seq.append({"type": "home", "start": r["arrived_at"], "end": r["departed_at"] or r["arrived_at"]})
        elif clean_lbl:
            events_seq.append({"type": "stop", "start": r["arrived_at"], "end": r["departed_at"] or r["arrived_at"], "label": clean_lbl})

    for t in t_rows:
        st = str(t["station_name"] or "").strip()
        events_seq.append({"type": "tap", "start": t["tapped_at"], "end": t["tapped_at"], "station": st, "amount": float(t["amount"] or 0)})

    events_seq.sort(key=lambda x: x["start"])
    spans: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for ev in events_seq:
        et = ev["type"]
        if et == "home" or (et == "home_mark" and not ev.get("leaving")):
            if cur is not None:
                cur["returned_home"] = True
                cur["end"] = max(cur["end"], ev["start"])
                spans.append(cur)
                cur = None
            continue
        if et == "home_mark" and ev.get("leaving"):
            continue
        if cur is not None and (ev["start"] - cur["end"]).total_seconds() > 4 * 3600:
            spans.append(cur)
            cur = None
        if cur is None:
            cur = {"start": ev["start"], "end": ev["end"], "stops": [], "taps": 0, "stations": [], "returned_home": False}
        else:
            cur["end"] = max(cur["end"], ev["end"])
        if et == "stop":
            if ev["label"] not in cur["stops"]:
                cur["stops"].append(ev["label"])
        elif et == "tap":
            cur["taps"] += 1
            if ev["station"] and ev["station"] not in cur["stations"]:
                cur["stations"].append(ev["station"])
    if cur is not None:
        spans.append(cur)

    all_stop_labels = [s for sp in spans for s in sp["stops"]]
    suggestion = await _pick_place_alias_suggestion(conn, sealer, local_day, anchors, all_stop_labels)
    suggestion_used = False

    episodes: list[dict[str, Any]] = []
    for sp in spans:
        win_lo = sp["start"] - timedelta(minutes=10)
        win_hi = sp["end"] + timedelta(minutes=20)
        matched_tx = [
            tx for tx in tx_rows
            if tx["occurred_at"] is not None and win_lo <= tx["occurred_at"] <= win_hi
        ]
        spend_jpy = sum(float(tx["amount"] or 0) for tx in matched_tx if tx["direction"] == "支出" and tx["currency"] == "JPY")
        photos_cnt = sum(1 for p in ph_rows if win_lo <= p["taken_at"] <= win_hi)
        ocr_in = [o for o in ocr_rows if win_lo <= o["taken_at"] <= win_hi]
        bm_in = [b for b in bm_rows if win_lo <= b["recorded_at"] <= win_hi]
        rec_in = [r for r in rec_rows if r["started_at"] <= win_hi and r["ended_at"] >= win_lo]

        start_loc = sp["start"].astimezone(tz)
        end_loc = sp["end"].astimezone(tz)
        places_str = " · ".join((sp["stops"] or sp["stations"] or ["外出"])[:3])
        start_prefix = "前日 " if start_loc.date() < local_day else ""
        lines: list[str] = [f"{start_prefix}{start_loc.strftime('%H:%M')}–{end_loc.strftime('%H:%M')} {places_str}"]

        seg2_parts: list[str] = []
        if sp["taps"]:
            seg2_parts.append(f"交通 {sp['taps']} 次")
        if matched_tx:
            spend_txt = f"（¥{int(round(spend_jpy))}）" if spend_jpy > 0 else ""
            seg2_parts.append(f"消费 {len(matched_tx)} 笔{spend_txt}")
        if seg2_parts:
            lines.append(" · ".join(seg2_parts))

        seg3_parts: list[str] = []
        if photos_cnt:
            seg3_parts.append(f"照片 {photos_cnt} 张")
        if ocr_in:
            seg3_parts.append(f"摘记 {len(ocr_in)} 条")
        if bm_in:
            seg3_parts.append(f"书签 {len(bm_in)} 处")
        elif rec_in:
            seg3_parts.append(f"随身录 {len(rec_in)} 段")
        if seg3_parts:
            lines.append(" · ".join(seg3_parts))

        if suggestion and not suggestion_used and suggestion["raw_label"] in sp["stops"]:
            lines.append(suggestion["prompt"])
            suggestion_used = True

        anchor_key = f"outing:{local_day.isoformat()}:{start_loc.strftime('%H%M')}"
        episodes.append({
            "kind": "outing",
            "anchor_key": anchor_key,
            "start_at": sp["start"],
            "end_at": sp["end"],
            "status": "confirmed" if sp["returned_home"] else "open",
            "payload": {
                "places": sp["stops"][:6],
                "stations": sp["stations"][:6],
                "returned_home": sp["returned_home"],
                "transit_taps": sp["taps"],
                "tx_count": len(matched_tx),
                "spend_jpy": round(spend_jpy, 1),
                "photo_count": photos_cnt,
                "ocr_ids": [o["asset_id"] for o in ocr_in[:10]],
                "bookmark_ids": [b["id"] for b in bm_in[:10]],
                "recording_count": len(rec_in),
                "summary_lines": lines[:4],
            },
        })
    return episodes, suggestion


async def sync_day_outings(
    conn: asyncpg.Connection,
    sealer: Sealer,
    local_day: date,
    tz_id: str,
    outings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """幂等写入当天 outing 片段：同一锚点有迟到收据/转写时只增版修订，不发第二张卡。"""
    keep_keys = [ep["anchor_key"] for ep in outings]
    if keep_keys:
        await conn.execute(
            """DELETE FROM life_episodes
               WHERE tz_id = $1 AND local_day = $2 AND kind = 'outing'
                 AND NOT (anchor_key = ANY($3::text[]))""",
            tz_id, local_day, keep_keys,
        )
    else:
        await conn.execute(
            "DELETE FROM life_episodes WHERE tz_id = $1 AND local_day = $2 AND kind = 'outing'",
            tz_id, local_day,
        )
    refs: list[dict[str, Any]] = []
    for ep in outings:
        digest = life_state_math.semantic_digest({
            "kind": "outing",
            "start_at": ep["start_at"].isoformat(),
            "end_at": ep["end_at"].isoformat() if ep["end_at"] else None,
            "status": ep["status"],
            "payload": ep["payload"],
        })
        existing = await conn.fetchrow(
            "SELECT id, revision, basis_digest FROM life_episodes WHERE anchor_key = $1",
            ep["anchor_key"],
        )
        if existing and existing["basis_digest"] == digest:
            refs.append({"id": str(existing["id"]), "kind": "outing", "anchor_key": ep["anchor_key"], "revision": int(existing["revision"])})
            continue
        sealed = sealer.seal(json.dumps(ep["payload"], ensure_ascii=False))
        row = await conn.fetchrow(
            """INSERT INTO life_episodes (kind, anchor_key, tz_id, local_day, start_at, end_at, revision, status, basis_digest, payload_sealed, computed_at, updated_at)
               VALUES ('outing', $1, $2, $3, $4, $5, 1, $6, $7, $8, now(), now())
               ON CONFLICT (anchor_key) DO UPDATE
                 SET start_at = EXCLUDED.start_at,
                     end_at = EXCLUDED.end_at,
                     status = EXCLUDED.status,
                     basis_digest = EXCLUDED.basis_digest,
                     payload_sealed = EXCLUDED.payload_sealed,
                     revision = life_episodes.revision + 1,
                     computed_at = now(),
                     updated_at = now()
               RETURNING id, revision""",
            ep["anchor_key"], tz_id, local_day, ep["start_at"], ep["end_at"], ep["status"], digest, sealed,
        )
        refs.append({"id": str(row["id"]), "kind": "outing", "anchor_key": ep["anchor_key"], "revision": int(row["revision"])})
    return refs


async def confirm_place_alias(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    name: str,
    raw_label: str = "",
    lat: float | None = None,
    lon: float | None = None,
    radius_m: int = 65,
    is_home: bool = False,
) -> dict[str, Any]:
    """把用户确认的常去地点别名直接写回封存的 settings['review.place_anchors']（复用唯一地点真源）。"""
    clean_name = (name or "").strip()[:40]
    if not clean_name:
        raise ValueError("地点别名不能为空")
    _, anchors = await load_home_aliases(conn, sealer)

    # 若未显式传坐标，尝试从最近 30 天匹配该 raw_label 的停留时刻附近 gps_points 补坐标
    eff_lat, eff_lon = lat, lon
    if (eff_lat is None or eff_lon is None) and raw_label:
        v_rows = await conn.fetch("SELECT arrived_at, name, area FROM place_visits ORDER BY arrived_at DESC LIMIT 200")
        for vr in v_rows:
            lbl = place_names.name(_open_str(sealer, vr["name"]) or _open_str(sealer, vr["area"]))
            if lbl == raw_label:
                g_row = await conn.fetchrow(
                    """SELECT payload_sealed FROM gps_points
                       WHERE recorded_at BETWEEN $1 AND $2
                       ORDER BY abs(extract(epoch FROM (recorded_at - $3))) ASC LIMIT 1""",
                    vr["arrived_at"] - timedelta(minutes=15),
                    vr["arrived_at"] + timedelta(minutes=15),
                    vr["arrived_at"],
                )
                gp = _open_json(sealer, g_row["payload_sealed"]) if g_row else None
                if isinstance(gp, dict) and gp.get("lat") is not None and gp.get("lon") is not None:
                    eff_lat, eff_lon = float(gp["lat"]), float(gp["lon"])
                break

    existing = next((a for a in anchors if isinstance(a, dict) and str(a.get("name") or "").strip() == clean_name), None)
    if existing is not None:
        al = list(existing.get("aliases") or [])
        if raw_label and raw_label not in al:
            al.append(raw_label[:80])
        existing["aliases"] = al[:12]
        if eff_lat is not None and eff_lon is not None:
            existing["lat"] = round(float(eff_lat), 6)
            existing["lon"] = round(float(eff_lon), 6)
        saved = existing
    else:
        if eff_lat is None or eff_lon is None:
            raise ValueError("找不到这个地点的真实 GPS 坐标，请先在足迹地图上点选具体位置后再命名")
        lat_val = round(float(eff_lat), 6)
        lon_val = round(float(eff_lon), 6)
        aid = "home" if (is_home or clean_name in _HOME_LABELS) else "place-" + hashlib.sha1(f"{clean_name}:{raw_label}".encode("utf-8")).hexdigest()[:10]
        saved = {
            "id": aid,
            "name": clean_name,
            "lat": lat_val,
            "lon": lon_val,
            "radius_m": max(25, min(150, int(radius_m or 65))),
            "is_home": bool(is_home or clean_name in _HOME_LABELS),
            "address": raw_label[:120],
            "aliases": [raw_label[:80]] if raw_label else [],
        }
        anchors.append(saved)

    sealed = sealer.seal(json.dumps(anchors, ensure_ascii=False))
    await conn.execute(
        """INSERT INTO settings (key, value, updated_by, updated_at) VALUES ($1, $2, 'owner', now())
           ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by, updated_at = now()""",
        PLACE_ANCHORS_KEY, sealed,
    )
    return {"anchor": saved, "total": len(anchors)}
