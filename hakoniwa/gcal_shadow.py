"""Google Calendar 主事件/例外只读影子同步与对账（Wave 10 Batch 5）。

核心不变量：
1. 独立游标：只读写 calendar_gcal_master_sync / series / instances / reconcile，绝不修改 calendar_events 或 calendar_sync。
2. 全量拉取不带 timeMin/timeMax，使用 singleEvents=false & showDeleted=true，保留已取消例外墓碑。
3. 对账复用 ics_recurrence.parse_ics_resource 与 expand_resource_window，不另起展开器。
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import asyncpg
import httpx

from . import ics_recurrence
from .seal import SealError, Sealer

API = "https://www.googleapis.com/calendar/v3"
DEFAULT_TZ = ZoneInfo("Asia/Tokyo")
RECONCILE_PAST_DAYS = 30
RECONCILE_FUTURE_DAYS = 90


def _extract_orig_start(ev: dict[str, Any]) -> tuple[str, str, str, dict[str, Any]]:
    raw = ev.get("originalStartTime")
    if not isinstance(raw, dict):
        return "", "", "", {}
    if raw.get("date"):
        return "date", str(raw["date"]), str(raw.get("timeZone") or ""), raw
    if raw.get("dateTime"):
        return "dateTime", str(raw["dateTime"]), str(raw.get("timeZone") or ""), raw
    return "", "", str(raw.get("timeZone") or ""), raw


def _parse_iso_dt(raw: str) -> datetime | None:
    s = (raw or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


async def sync_master_shadow(
    conn: asyncpg.Connection,
    sealer: Sealer,
    http: httpx.AsyncClient,
    h: dict[str, str],
    account: str,
    cal: dict[str, Any],
) -> dict[str, int]:
    """拉取 singleEvents=false 主事件与例外流并写入只读影子表；410 仅重置影子游标。"""
    cal_id = str(cal["id"])
    st = await conn.fetchrow(
        "SELECT sync_token FROM calendar_gcal_master_sync WHERE account=$1 AND calendar_id=$2",
        account, cal_id,
    )
    token = str(st["sync_token"] or "") if st else ""
    known_masters = {
        r["master_event_id"]
        for r in await conn.fetch(
            "SELECT master_event_id FROM calendar_gcal_series WHERE account=$1 AND calendar_id=$2",
            account, cal_id,
        )
    }
    page: str | None = None
    new_token = ""
    out = {"series": 0, "instances": 0, "reset": 0}
    encoded_cal = quote(cal_id, safe="")

    while True:
        params: dict[str, Any] = {"singleEvents": "false", "showDeleted": "true", "maxResults": 250}
        if token:
            params["syncToken"] = token
        if page:
            params["pageToken"] = page
        r = await http.get(f"{API}/calendars/{encoded_cal}/events", params=params, headers=h)
        if r.status_code == 410 and token:
            token = ""
            page = None
            out["reset"] += 1
            continue
        if r.status_code >= 400:
            err_msg = f"HTTP {r.status_code}: {(r.text or '')[:200]}"
            await conn.execute(
                """INSERT INTO calendar_gcal_master_sync(account, calendar_id, last_error)
                   VALUES ($1, $2, $3)
                   ON CONFLICT (account, calendar_id) DO UPDATE SET last_error = EXCLUDED.last_error""",
                account, cal_id, err_msg,
            )
            raise RuntimeError(err_msg)
        j = r.json()
        for e in j.get("items") or []:
            eid = str(e.get("id") or "").strip()
            if not eid:
                continue
            rec_parent = str(e.get("recurringEventId") or "").strip()
            rec_lines = [str(x) for x in (e.get("recurrence") or []) if isinstance(x, str) and x.strip()]
            status = str(e.get("status") or "confirmed")
            ical_uid = str(e.get("iCalUID") or "")
            etag = str(e.get("etag") or "")
            seq = int(e.get("sequence") or 0)
            sealed = sealer.seal(json.dumps(e, ensure_ascii=False))

            if rec_parent:
                kind, val, tz_s, raw_obj = _extract_orig_start(e)
                await conn.execute(
                    """INSERT INTO calendar_gcal_instances(
                           account, calendar_id, event_id, master_event_id, ical_uid, etag, sequence,
                           status, orig_start_kind, orig_start_value, orig_start_tz, orig_start_raw,
                           remote_resource, updated_at
                       ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12::jsonb,$13,now())
                       ON CONFLICT (account, calendar_id, event_id) DO UPDATE SET
                           master_event_id=EXCLUDED.master_event_id, ical_uid=EXCLUDED.ical_uid,
                           etag=EXCLUDED.etag, sequence=EXCLUDED.sequence, status=EXCLUDED.status,
                           orig_start_kind=EXCLUDED.orig_start_kind, orig_start_value=EXCLUDED.orig_start_value,
                           orig_start_tz=EXCLUDED.orig_start_tz, orig_start_raw=EXCLUDED.orig_start_raw,
                           remote_resource=EXCLUDED.remote_resource, updated_at=now()""",
                    account, cal_id, eid, rec_parent, ical_uid, etag, seq, status,
                    kind, val, tz_s, json.dumps(raw_obj, ensure_ascii=False), sealed,
                )
                out["instances"] += 1
            elif rec_lines or eid in known_masters:
                start_obj = e.get("start") if isinstance(e.get("start"), dict) else {}
                start_tz = str(start_obj.get("timeZone") or "")
                await conn.execute(
                    """INSERT INTO calendar_gcal_series(
                           account, calendar_id, master_event_id, ical_uid, etag, sequence,
                           status, recurrence_lines, start_tz, remote_resource, updated_at
                       ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9,$10,now())
                       ON CONFLICT (account, calendar_id, master_event_id) DO UPDATE SET
                           ical_uid=EXCLUDED.ical_uid, etag=EXCLUDED.etag, sequence=EXCLUDED.sequence,
                           status=EXCLUDED.status,
                           recurrence_lines=CASE WHEN jsonb_array_length(EXCLUDED.recurrence_lines) > 0
                                                 THEN EXCLUDED.recurrence_lines
                                                 ELSE calendar_gcal_series.recurrence_lines END,
                           start_tz=CASE WHEN EXCLUDED.start_tz <> '' THEN EXCLUDED.start_tz
                                         ELSE calendar_gcal_series.start_tz END,
                           remote_resource=EXCLUDED.remote_resource, updated_at=now()""",
                    account, cal_id, eid, ical_uid, etag, seq, status,
                    json.dumps(rec_lines, ensure_ascii=False), start_tz, sealed,
                )
                known_masters.add(eid)
                out["series"] += 1

        page = j.get("nextPageToken")
        if j.get("nextSyncToken"):
            new_token = str(j["nextSyncToken"])
        if not page:
            break

    await conn.execute(
        """INSERT INTO calendar_gcal_master_sync(
               account, calendar_id, sync_token, last_sync, last_error, series_seen, instances_seen
           ) VALUES ($1,$2,$3,now(),'', $4, $5)
           ON CONFLICT (account, calendar_id) DO UPDATE SET
               sync_token=EXCLUDED.sync_token, last_sync=now(), last_error='',
               series_seen=calendar_gcal_master_sync.series_seen + EXCLUDED.series_seen,
               instances_seen=calendar_gcal_master_sync.instances_seen + EXCLUDED.instances_seen""",
        account, cal_id, new_token or token, out["series"], out["instances"],
    )
    return out


def _ics_escape(val: str) -> str:
    return (val or "").replace("\\", "\\\\").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;")


def _is_dst_fold1(obj: dict[str, Any] | None, fallback_tz: str = "") -> bool:
    if not isinstance(obj, dict) or obj.get("date"):
        return False
    dt = _parse_iso_dt(str(obj.get("dateTime") or "").strip())
    tz_name = str(obj.get("timeZone") or fallback_tz or "").strip()
    if dt is None or not tz_name or tz_name.upper() == "UTC":
        return False
    try:
        return dt.astimezone(ZoneInfo(tz_name)).fold == 1
    except Exception:
        return False


def _format_gcal_dt_prop(
    prop: str,
    obj: dict[str, Any] | None,
    fallback_tz: str = "",
    *,
    allow_utc_fold: bool = True,
    force_utc: bool = False,
) -> str | None:
    """将 Google Calendar 的 start/end/originalStartTime 精确转成带 TZID 或 DATE 的 ICS 行。"""
    if not isinstance(obj, dict):
        return None
    if obj.get("date"):
        d_raw = str(obj["date"]).strip().replace("-", "")
        if len(d_raw) == 8 and d_raw.isdigit():
            return f"{prop};VALUE=DATE:{d_raw}"
        return None
    dt_raw = str(obj.get("dateTime") or "").strip()
    dt = _parse_iso_dt(dt_raw)
    if dt is None:
        return None
    tz_name = str(obj.get("timeZone") or fallback_tz or "").strip()
    if not force_utc and tz_name and tz_name.upper() != "UTC":
        try:
            zi = ZoneInfo(tz_name)
            local_dt = dt.astimezone(zi)
            # 非重复事件落在夏令时回拨第二遍（fold=1）时用 UTC Z 保住精确瞬时；重复主事件保留 TZID 防跨季壁钟漂移
            if local_dt.fold == 0 or not allow_utc_fold:
                return f"{prop};TZID={tz_name}:{local_dt.strftime('%Y%m%dT%H%M%S')}"
        except Exception:
            pass
    utc_dt = dt.astimezone(timezone.utc)
    return f"{prop}:{utc_dt.strftime('%Y%m%dT%H%M%SZ')}"


def master_to_ics(series_json: dict[str, Any], exceptions_json: list[dict[str, Any]]) -> str:
    """将 Google 主事件 JSON 与其全部例外 JSON 组装为标准 VCALENDAR 供 ics_recurrence 展开。"""
    uid = str(series_json.get("iCalUID") or series_json.get("id") or "gcal-shadow")
    start_obj = series_json.get("start") if isinstance(series_json.get("start"), dict) else {}
    master_tz = str(start_obj.get("timeZone") or "")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Hakoniwa//GCalShadow//EN"]

    lines.append("BEGIN:VEVENT")
    lines.append(f"UID:{uid}")
    if series_json.get("summary"):
        lines.append(f"SUMMARY:{_ics_escape(str(series_json['summary']))}")
    status = str(series_json.get("status") or "confirmed").upper()
    lines.append(f"STATUS:{status}")
    has_rrule = any(isinstance(rec, str) and rec.strip().upper().startswith("RRULE:") for rec in (series_json.get("recurrence") or []))
    master_force_utc = (not has_rrule) and (
        _is_dst_fold1(start_obj, master_tz) or _is_dst_fold1(series_json.get("end"), master_tz)
    )
    if (dt_s := _format_gcal_dt_prop("DTSTART", start_obj, master_tz, allow_utc_fold=not has_rrule, force_utc=master_force_utc)):
        lines.append(dt_s)
    if (dt_e := _format_gcal_dt_prop("DTEND", series_json.get("end"), master_tz, allow_utc_fold=not has_rrule, force_utc=master_force_utc)):
        lines.append(dt_e)
    for rec in series_json.get("recurrence") or []:
        if isinstance(rec, str) and rec.strip():
            lines.append(rec.strip())
    lines.append("END:VEVENT")

    for exc in exceptions_json:
        rec_id_line = _format_gcal_dt_prop("RECURRENCE-ID", exc.get("originalStartTime"), master_tz)
        if not rec_id_line:
            continue
        exc_status = str(exc.get("status") or "confirmed").upper()
        lines.append("BEGIN:VEVENT")
        lines.append(f"UID:{uid}")
        lines.append(rec_id_line)
        lines.append(f"STATUS:{exc_status}")
        if exc.get("summary"):
            lines.append(f"SUMMARY:{_ics_escape(str(exc['summary']))}")
        exc_force_utc = _is_dst_fold1(exc.get("start"), master_tz) or _is_dst_fold1(exc.get("end"), master_tz)
        exc_start = _format_gcal_dt_prop("DTSTART", exc.get("start"), master_tz, force_utc=exc_force_utc)
        exc_end = _format_gcal_dt_prop("DTEND", exc.get("end"), master_tz, force_utc=exc_force_utc)
        if exc_start:
            lines.append(exc_start)
        elif exc_status == "CANCELLED":
            # 取消墓碑常无 start/end，用 originalStartTime 兜底以便解析器通过
            fallback_s = _format_gcal_dt_prop("DTSTART", exc.get("originalStartTime"), master_tz)
            if fallback_s:
                lines.append(fallback_s)
        if exc_end:
            lines.append(exc_end)
        lines.append("END:VEVENT")

    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


async def reconcile_series(
    conn: asyncpg.Connection,
    sealer: Sealer,
    account: str,
    cal_id: str,
    master_event_id: str,
    *,
    window_from: datetime | None = None,
    window_until: datetime | None = None,
    display_tz: ZoneInfo = DEFAULT_TZ,
) -> dict[str, Any]:
    """只读对账：将影子主事件+例外用 ics_recurrence 展开后，与 calendar_events 实例流对比并记录诊断。"""
    now_dt = datetime.now(timezone.utc)
    win_start = window_from or (now_dt - timedelta(days=RECONCILE_PAST_DAYS))
    win_end = window_until or (now_dt + timedelta(days=RECONCILE_FUTURE_DAYS))
    if window_from is None or window_until is None:
        cov = await conn.fetchrow(
            "SELECT covered_from, covered_until FROM calendar_sync WHERE account=$1 AND calendar_id=$2",
            account, cal_id,
        )
        if cov:
            if window_from is None and cov["covered_from"] is not None:
                win_start = max(win_start, cov["covered_from"])
            if window_until is None and cov["covered_until"] is not None:
                win_end = min(win_end, cov["covered_until"])
    if win_end <= win_start:
        win_end = win_start + timedelta(days=1)

    s_row = await conn.fetchrow(
        """SELECT master_event_id, status, start_tz, remote_resource
           FROM calendar_gcal_series
           WHERE account=$1 AND calendar_id=$2 AND master_event_id=$3""",
        account, cal_id, master_event_id,
    )
    if s_row is None:
        return {"status": "missing_series", "expected_count": 0, "actual_count": 0, "diff": {}}

    async def _save(status: str, exp_n: int, act_n: int, diff: dict[str, Any]) -> dict[str, Any]:
        await conn.execute(
            """INSERT INTO calendar_gcal_reconcile(
                   account, calendar_id, master_event_id, status, window_from, window_until,
                   expected_count, actual_count, diff_json, checked_at
               ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9::jsonb,now())
               ON CONFLICT (account, calendar_id, master_event_id) DO UPDATE SET
                   status=EXCLUDED.status, window_from=EXCLUDED.window_from, window_until=EXCLUDED.window_until,
                   expected_count=EXCLUDED.expected_count, actual_count=EXCLUDED.actual_count,
                   diff_json=EXCLUDED.diff_json, checked_at=now()""",
            account, cal_id, master_event_id, status, win_start, win_end,
            exp_n, act_n, json.dumps(diff, ensure_ascii=False),
        )
        return {"status": status, "expected_count": exp_n, "actual_count": act_n, "diff": diff}

    try:
        series_json = json.loads(sealer.open(s_row["remote_resource"]))
        exc_rows = await conn.fetch(
            """SELECT remote_resource FROM calendar_gcal_instances
               WHERE account=$1 AND calendar_id=$2 AND master_event_id=$3
               ORDER BY event_id""",
            account, cal_id, master_event_id,
        )
        exceptions_json = [json.loads(sealer.open(r["remote_resource"])) for r in exc_rows if r["remote_resource"]]
    except Exception as exc:  # noqa: BLE001 — 覆盖 SealError / InvalidTag / JSON 损坏，单条坏密文绝不中断整轮扫描
        return await _save("decrypt_failed", 0, 0, {"error": f"{type(exc).__name__}: {str(exc)[:160]}"})

    # 选择系列自身时区（避免全天事件在东于 Asia/Tokyo 的时区折算成前一天导致系统性假 mismatch）
    series_tz_raw = str(((series_json.get("start") or {}) if isinstance(series_json.get("start"), dict) else {}).get("timeZone") or s_row["start_tz"] or "").strip()
    parse_tz_name = display_tz.key
    if series_tz_raw:
        try:
            ZoneInfo(series_tz_raw)
            parse_tz_name = series_tz_raw
        except Exception:
            pass

    # 已取消主事件（增量墓碑常不带 start/recurrence）且无未取消例外：期望实例集为空，直接与实例流对账
    has_live_override = any(str(ex.get("status") or "confirmed") != "cancelled" for ex in exceptions_json)
    if str(series_json.get("status") or s_row["status"] or "") == "cancelled" and not has_live_override:
        ev_tz = ZoneInfo(parse_tz_name)
        exp_keys: set[str] = set()
    else:
        raw_ics = master_to_ics(series_json, exceptions_json)
        try:
            parsed = ics_recurrence.parse_ics_resource(raw_ics, tz_name=parse_tz_name)
            if parsed.master.tz_unknown:
                return await _save("unsupported", 0, 0, {"reason": "unknown_tz", "start_tz": s_row["start_tz"]})
            ev_tz = parsed.master.start_at.tzinfo or ZoneInfo(parse_tz_name)
            expanded = ics_recurrence.expand_resource_window(parsed, win_start, win_end, display_tz=display_tz)
        except Exception as exc:  # noqa: BLE001
            return await _save("unsupported", 0, 0, {"error": f"{type(exc).__name__}: {str(exc)[:160]}"})

        exp_keys = {
            ics_recurrence._inst_key(occ.start_at, occ.all_day, ev_tz)  # noqa: SLF001
            for occ in expanded
            if win_start <= occ.start_at < win_end
        }

    actual_rows = await conn.fetch(
        """SELECT event_id, start_at, all_day, status
           FROM calendar_events
           WHERE account=$1 AND calendar_id=$2 AND gcal_recurring_event_id=$3
             AND status <> 'cancelled'
             AND start_at IS NOT NULL AND start_at >= $4 AND start_at < $5""",
        account, cal_id, master_event_id, win_start, win_end,
    )
    act_keys = {
        ics_recurrence._inst_key(r["start_at"], bool(r["all_day"]), ev_tz)  # noqa: SLF001
        for r in actual_rows
    }

    missing = sorted(exp_keys - act_keys)
    extra = sorted(act_keys - exp_keys)
    status = "match" if (not missing and not extra) else "mismatch"
    diff = {"missing_in_instance_stream": missing[:50], "extra_in_instance_stream": extra[:50]}
    return await _save(status, len(exp_keys), len(act_keys), diff)


async def reconcile_calendar_shadow(
    conn: asyncpg.Connection,
    sealer: Sealer,
    account: str,
    cal_id: str,
    *,
    display_tz: ZoneInfo = DEFAULT_TZ,
) -> dict[str, int]:
    """对某个日历下的全部影子主事件执行只读对账并返回状态计数。"""
    rows = await conn.fetch(
        "SELECT master_event_id FROM calendar_gcal_series WHERE account=$1 AND calendar_id=$2 ORDER BY master_event_id",
        account, cal_id,
    )
    counts: dict[str, int] = {"match": 0, "mismatch": 0, "unsupported": 0, "decrypt_failed": 0}
    for r in rows:
        res = await reconcile_series(conn, sealer, account, cal_id, r["master_event_id"], display_tz=display_tz)
        st = str(res.get("status") or "")
        counts[st] = counts.get(st, 0) + 1
    return counts
