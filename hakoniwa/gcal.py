"""Google 日历与统一日程底座（2026-11-08 接入，2026-11-14 升级双向同步）：
复用 Gmail 账号 OAuth（新授权请求 calendar.events 读写，兼容旧 calendar.readonly 只读），并与本地日程、Apple CalDAV 共用 calendar_events。

- 每个有日历权限的 Gmail 账号：先冲刷还没上 Google 的本地/CalDAV 待推送，再按 syncToken 增量拉取（待推送的 Google 行也回填重复身份），最后冲刷已经在 Google 上的待推送；
  410 说明 token 过期，清掉重来。事件进 calendar_events（标题、地点、描述、参加者、原始 ICS 封存），取消的标 cancelled。
- 新出现的、别人组织的、还没开始的事件 → 进事件进料口（gcal/invite，normal）让人看见；自己建的只存不扰。
- 开始前 30 分钟（非全天）→ gcal/starting（urgent），推手机和中台；每个事件只提醒一次。
- 虹夏通过 schedule_add 写进他日程的记在本表（account=local, source_kind=local, sync_state=pending_push）：只增不改，管家可撤销；有 Google 写权限时后台冲刷推到外部日历（2026-11-14 用户要求）。
  创建请求不带资源编号：2026-11-16 早上线上实测，客户端自填的 32 位编号会被 400 退回，能写的账号整轮同步跟着失败。编号由对方生成，同一条靠日程自己的 uid 认回。
  创建请求已经发出、响应还没回来就撤销的，留下取消痕迹；响应丢失后，远端那条要么删掉，要么再拉回来时也不显示。
  按 uid 删完并标成已同步后，痕迹可能仍停在原来的本地主键上；同一创建身份的旧拉取结果也不能再显示出来。
- 主人在日历模块或 Apple 日历（CalDAV）新建、修改、删除的日程统一落本表并双向同步。
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import asyncpg
import httpx

from . import domain_registry, events, gcal_shadow, google_oauth, ics_recurrence
from .seal import Sealer

log = logging.getLogger("hakoniwa.gcal")
SCOPE = "https://www.googleapis.com/auth/calendar.readonly"
WRITE_SCOPE = "https://www.googleapis.com/auth/calendar.events"
FULL_SCOPE = "https://www.googleapis.com/auth/calendar"
READ_SCOPES = frozenset({SCOPE, WRITE_SCOPE, FULL_SCOPE})
WRITE_SCOPES = frozenset({WRITE_SCOPE, FULL_SCOPE})
LIST_SCOPES = frozenset({SCOPE, FULL_SCOPE})
API = "https://www.googleapis.com/calendar/v3"
PAST_DAYS, FUTURE_DAYS = 30, 180
REMIND_MINUTES = 30
DESC_MAX = 2000
LOCAL_ACCOUNT = "local"          # 虹夏或本地创建的日程
LOCAL_CALENDAR = "hakoniwa"
CALDAV_ACCOUNT = "caldav"
CALDAV_CALENDAR = "default"
MAIL_INVITE_CALENDAR = "mail_ics"  # 邮件邀请落库，不是 Google 日历
# 这些日历 id 绝不是 Google 上的日历。邮箱账号加上其中任何一个，仍是本地 / Apple / 邮件邀请。
_NOT_GOOGLE_CALENDARS = frozenset({"", LOCAL_CALENDAR, CALDAV_CALENDAR, MAIL_INVITE_CALENDAR})


class ScheduleWriteError(Exception):
    """本地日程写不进去，或这次撤销不该动那一条。"""


def has_scope(scope: str) -> bool:
    return bool(set((scope or "").split()) & READ_SCOPES)


def has_write_scope(scope: str) -> bool:
    return bool(set((scope or "").split()) & WRITE_SCOPES)


def has_list_scope(scope: str) -> bool:
    return bool(set((scope or "").split()) & LIST_SCOPES)


def make_etag(rid: str, status: str, seq: int) -> str:
    return hashlib.sha256(f"{rid}:{status}:{seq}".encode("utf-8")).hexdigest()[:24]


_CAL_API_OFF = "Google Cloud 项目尚未启用 Google Calendar API，请在 GCP 控制台启用"
_CAL_SCOPE_OFF = "Google 没给日历权限：到设置页重新连接 Gmail，并勾上日历权限"
_CAL_NOT_USER = "该账号未开通 Google 日历"


def calendar_api_error(status_code: int, body: str, *, what: str = "日历") -> google_oauth.GoogleOAuthError:
    """403 要看响应体：项目没启用 Calendar API、未开通日历服务和没勾日历权限不是同一件事。"""
    text = body or ""
    if status_code == 403 and ("accessNotConfigured" in text or "Calendar API has not been used" in text):
        return google_oauth.GoogleOAuthError(_CAL_API_OFF)
    if status_code == 403 and ("notACalendarUser" in text or "must be signed up for Google Calendar" in text):
        return google_oauth.GoogleOAuthError(_CAL_NOT_USER)
    if status_code == 403:
        return google_oauth.GoogleOAuthError(_CAL_SCOPE_OFF)
    detail = ""
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, dict):
                detail = str(err.get("message") or "").strip()
            elif isinstance(err, str):
                detail = err.strip()
    except Exception:
        detail = ""
    if not detail:
        detail = " ".join(text.split())[:120]
    if status_code == 404 and detail.lower() in ("not found", ""):
        return google_oauth.GoogleOAuthError(f"{what}返回 404（远端不存在或已取消订阅）")
    return google_oauth.GoogleOAuthError(f"{what}返回 {status_code}：{detail[:120]}")


def _when(v: dict[str, Any] | None) -> tuple[datetime | None, bool]:
    if not v:
        return None, False
    if v.get("dateTime"):
        d = datetime.fromisoformat(v["dateTime"].replace("Z", "+00:00"))
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)), False
    if v.get("date"):
        tz = ZoneInfo(v.get("timeZone") or "Asia/Tokyo")
        return datetime.combine(date.fromisoformat(v["date"]), datetime.min.time(), tz), True
    return None, False


# 创建时写进 Google 私有扩展属性。响应丢失后，增量同步仍能靠它认出「这就是刚撤掉的那条」。
_CLIENT_UID_KEY = "hakoniwaUid"
_PUSHING = "pushing"


def _gcal_original_start(e: dict[str, Any]) -> str:
    raw = e.get("originalStartTime")
    if not isinstance(raw, dict):
        return ""
    return str(raw.get("dateTime") or raw.get("date") or "")[:200]


def _col(row: Any, key: str, default: Any = "") -> Any:
    try:
        if key in row:
            val = row[key]
            return default if val is None else val
    except (KeyError, IndexError, TypeError):
        return default
    return default


def _is_google_backed(row: Any) -> bool:
    """这一行对应 Google 上的事件。

    来源标成 gcal 的算。箱庭或 Apple 里新建、推上去之后来源仍是 local，但账号已是邮箱、
    日历 id 已是 Google 的日历，也算。本地日历、Apple 日历、邮件邀请不算。
    """
    if str(_col(row, "source_kind", "") or "") == "gcal":
        return True
    account = str(_col(row, "account", "") or "")
    calendar_id = str(_col(row, "calendar_id", "") or "")
    return "@" in account and calendar_id not in _NOT_GOOGLE_CALENDARS


_READONLY_INVITE = "他人组织的谷歌日历邀请不能在这里改或删"
_READONLY_RECURRING = "从 Google 日历同步来的重复日程目前设为只读（暂不支持安全写回重复规则），请在 Google 日历中修改或删除"
_READONLY_CORRUPT = "这条日程的重复数据读不出来，暂不能在这里改删"


def recurrence_plaintext(row: Any, sealer: Sealer | None) -> tuple[str, str]:
    """raw_ics 的规范明文。返回 (明文, 失败码)。

    失败码 '' 表示正常；'corrupt_ics' 表示密文解不开；'invalid_ics' 表示解得开但不是合法 VCALENDAR。
    失败绝不返回 ('', '')——「读不出来」与「本来就没有」必须分开，禁止把损坏周期资源静默退成单次。
    """
    sealed = str(_col(row, "raw_ics", "") or "")
    if not sealed:
        return "", ""
    if sealer is None:
        plain = sealed
    else:
        try:
            plain = str(sealer.open(sealed) or "")
        except Exception:  # noqa: BLE001
            return "", "corrupt_ics"
        if not plain:
            return "", "corrupt_ics"
    try:
        ics_recurrence.parse_ics_resource(plain)
    except (ValueError, ics_recurrence.RecurrenceSafetyError):
        return "", "invalid_ics"
    return plain, ""


def is_gcal_recurring(row: Any, sealer: Sealer | None = None) -> bool:
    """这条是不是 Google 重复日程。只认 API 带回的权威身份，或解密后 raw_ics 里的 RRULE/RDATE。

    不看标题像不像、日期间隔、event id 是否带 `_YYYYMMDD`。本人的普通单次 Google 日程必须是 False。
    本地新建再推到 Google 的行，来源仍是 local，只要人在 Google 上把它改成了重复，这里也认。
    raw_ics 损坏或解析失败时按不可写（True）失败关闭，绝不退成单次。
    """
    if not _is_google_backed(row):
        return False
    if str(_col(row, "gcal_recurring_event_id", "") or ""):
        return True
    if bool(_col(row, "gcal_has_recurrence", False)):
        return True
    raw, err = recurrence_plaintext(row, sealer)
    if err:
        return True
    return bool(raw) and ics_recurrence.ics_has_recurrence(raw)


def readonly_reason(row: Any, sealer: Sealer | None = None) -> str:
    """非空即整条只读。他人组织的邀请优先于重复规则。"""
    if not _is_google_backed(row):
        return ""
    if not bool(_col(row, "organizer_self", False)):
        return _READONLY_INVITE
    if str(_col(row, "gcal_recurring_event_id", "") or "") or bool(_col(row, "gcal_has_recurrence", False)):
        return _READONLY_RECURRING
    raw, err = recurrence_plaintext(row, sealer)
    if err:
        return _READONLY_CORRUPT
    if raw and ics_recurrence.ics_has_recurrence(raw):
        return _READONLY_RECURRING
    return ""


def parse_event(e: dict[str, Any]) -> dict[str, Any]:
    start, all_day = _when(e.get("start"))
    end, _ = _when(e.get("end"))
    attendees = [
        {"email": a.get("email", ""), "name": a.get("displayName", ""), "response": a.get("responseStatus", "")}
        for a in e.get("attendees") or []
    ][:50]
    private = ((e.get("extendedProperties") or {}).get("private") or {})
    client_uid = str(private.get(_CLIENT_UID_KEY) or "")[:200]
    return {
        "event_id": e["id"],
        "ical_uid": (e.get("iCalUID") or "")[:200],
        "client_uid": client_uid,
        "status": e.get("status") or "confirmed",
        "summary": (e.get("summary") or "")[:300],
        "location": (e.get("location") or "")[:300],
        "description": (e.get("description") or "")[:DESC_MAX],
        "attendees": attendees,
        "organizer_self": bool((e.get("organizer") or {}).get("self", True)),
        "start_at": start,
        "end_at": end,
        "all_day": all_day,
        "html_link": e.get("htmlLink") or "",
        "remote_updated": datetime.fromisoformat(e["updated"].replace("Z", "+00:00")) if e.get("updated") else None,
        "recurring_event_id": str(e.get("recurringEventId") or "")[:1024],
        "original_start": _gcal_original_start(e),
        "has_recurrence": bool(e.get("recurrence")),
    }


def to_gcal_payload(
    *,
    summary: str,
    location: str,
    description: str,
    start_at: datetime,
    end_at: datetime | None,
    all_day: bool,
    tz_name: str = "Asia/Tokyo",
) -> dict[str, Any]:
    z = ZoneInfo(tz_name)
    body: dict[str, Any] = {
        "summary": summary[:300] or "（无标题）",
        "location": location[:300],
        "description": description[:DESC_MAX],
    }
    if all_day:
        s_day = start_at.astimezone(z).date()
        e_day = end_at.astimezone(z).date() if end_at else (s_day + timedelta(days=1))
        if e_day <= s_day:
            e_day = s_day + timedelta(days=1)
        body["start"] = {"date": s_day.isoformat()}
        body["end"] = {"date": e_day.isoformat()}
    else:
        s_dt = start_at.astimezone(z)
        e_dt = (end_at if end_at and end_at > start_at else (start_at + timedelta(hours=1))).astimezone(z)
        body["start"] = {"dateTime": s_dt.isoformat(), "timeZone": tz_name}
        body["end"] = {"dateTime": e_dt.isoformat(), "timeZone": tz_name}
    return body


async def _get(http: httpx.AsyncClient, url: str, params: dict[str, Any], h: dict[str, str]) -> httpx.Response:
    try:
        return await http.get(url, params=params, headers=h, timeout=30)
    except httpx.HTTPError as exc:
        raise google_oauth.GoogleOAuthError(f"连不上 Google 日历：{type(exc).__name__}") from exc


async def _req(http: httpx.AsyncClient, method: str, url: str, h: dict[str, str], json_body: dict[str, Any] | None = None) -> httpx.Response:
    try:
        return await http.request(method, url, headers=h, json=json_body, timeout=30)
    except httpx.HTTPError as exc:
        raise google_oauth.GoogleOAuthError(f"连不上 Google 日历：{type(exc).__name__}") from exc


async def _calendars(http: httpx.AsyncClient, h: dict[str, str]) -> list[dict[str, Any]]:
    out, page = [], None
    while True:
        r = await _get(http, f"{API}/users/me/calendarList", {"minAccessRole": "reader", "showHidden": "false", **({"pageToken": page} if page else {})}, h)
        if r.status_code >= 400:
            raise calendar_api_error(r.status_code, r.text, what="日历列表")
        j = r.json()
        out += [c for c in j.get("items") or [] if c.get("selected", True) and not c.get("deleted")]
        page = j.get("nextPageToken")
        if not page:
            return out


async def _next_seq(conn: asyncpg.Connection) -> int:
    val = await conn.fetchval("SELECT nextval('calendar_events_seq')")
    return int(val or 1)


def _correlation_keys(ev: dict[str, Any]) -> list[str]:
    keys: list[str] = []
    for candidate in (ev.get("client_uid") or "", ev.get("ical_uid") or ""):
        if candidate and candidate not in keys:
            keys.append(candidate)
    return keys


async def _lock_local_create_identity(
    conn: asyncpg.Connection, rid: str, keys: list[str], event_id: str,
) -> None:
    """写入事务内按固定顺序锁住本地创建身份行与远端目标主键行，消除取消查询与落表之间的交错窗口。"""
    await conn.fetch(
        """SELECT id FROM calendar_events
           WHERE id = $1
              OR (
                source_kind = 'local'
                AND (
                  (uid <> '' AND uid = ANY($2::text[]))
                  OR ($3 <> '' AND event_id = $3)
                )
              )
           ORDER BY (source_kind <> 'local'), id
           FOR UPDATE""",
        rid, keys, event_id,
    )


async def _absorb_inflight_cancel_locked(
    conn: asyncpg.Connection, account: str, cal_id: str, ev: dict[str, Any],
) -> bool:
    keys = _correlation_keys(ev)
    event_id = ev.get("event_id") or ""
    if not keys and not event_id:
        return False
    remote_rid = f"{account}/{cal_id}/{event_id}"
    tomb = await conn.fetchrow(
        """SELECT id, sync_state FROM calendar_events
           WHERE status = 'cancelled'
             AND source_kind = 'local'
             AND sync_state IN ('pending_delete', 'pushing', 'synced')
             AND (
               (uid <> '' AND uid = ANY($1::text[]))
               OR ($2 <> '' AND event_id = $2)
             )
           ORDER BY seq DESC
           LIMIT 1
           FOR UPDATE""",
        keys,
        event_id,
    )
    if tomb is None:
        return False
    if tomb["sync_state"] == "synced":
        # 旧拉取可能已经先写成一条确认日程。清掉它，留下已完成的取消痕迹。
        # 痕迹自己已经占着远端主键时不能删这行；调用方不再写入，旧的 confirmed 结果就盖不回来。
        if event_id and tomb["id"] != remote_rid:
            await conn.execute(
                "DELETE FROM calendar_events WHERE id=$1 AND status <> 'cancelled'",
                remote_rid,
            )
        return True
    seq = await _next_seq(conn)
    etag = make_etag(remote_rid, "cancelled", seq)
    if tomb["id"] != remote_rid:
        await conn.execute("DELETE FROM calendar_events WHERE id=$1", remote_rid)
        await conn.execute(
            """UPDATE calendar_events
               SET id=$2, account=$3, calendar_id=$4, event_id=$5,
                   status='cancelled', sync_state='pending_delete',
                   html_link=$6, remote_updated=$7, seq=$8, etag=$9, updated_at=now()
               WHERE id=$1""",
            tomb["id"], remote_rid, account, cal_id, event_id,
            ev.get("html_link") or "", ev.get("remote_updated"), seq, etag,
        )
    else:
        await conn.execute(
            """UPDATE calendar_events
               SET status='cancelled', sync_state='pending_delete', seq=$2, etag=$3, updated_at=now()
               WHERE id=$1""",
            tomb["id"], seq, etag,
        )
    return True


async def _absorb_inflight_cancel(
    conn: asyncpg.Connection, account: str, cal_id: str, ev: dict[str, Any],
) -> bool:
    """创建响应丢失后，同步若又拉回同一条，不能把它当成新日程显示。

    对上本地撤销痕迹（uid，或创建时指定、响应里没回来的 event id）。
    删除还在排队时，把远端 id 记到这行上并继续排删除。同一事务里改完主键，避免副本和痕迹并存。
    删除已经完成时，痕迹会标成 synced。它可能仍停在原来的本地主键上，
    也可能已被第一次拉取改写成远端主键。两种情况下，远端主键上的 pending 检查都对不上。
    这里按创建身份挡住旧的 confirmed 结果，包括主键已经是这条远端 id 的已完成痕迹，
    且不再把已完成的删除排回去。
    """
    keys = _correlation_keys(ev)
    event_id = ev.get("event_id") or ""
    if not keys and not event_id:
        return False
    async with conn.transaction():
        return await _absorb_inflight_cancel_locked(conn, account, cal_id, ev)


async def _fill_gcal_identity(conn: asyncpg.Connection, rid: str, ev: dict[str, Any]) -> None:
    """只回填 Google 给出的重复身份。标题、时间和待推送状态都不动。"""
    recurring_id = str(ev.get("recurring_event_id") or "")
    original = str(ev.get("original_start") or "")
    has_rule = bool(ev.get("has_recurrence"))
    state = await conn.fetchval(
        """UPDATE calendar_events
           SET gcal_recurring_event_id=$2,
               gcal_original_start=$3,
               gcal_has_recurrence=$4,
               updated_at=now()
           WHERE id=$1
             AND (
               gcal_recurring_event_id IS DISTINCT FROM $2
               OR gcal_original_start IS DISTINCT FROM $3
               OR gcal_has_recurrence IS DISTINCT FROM $4
             )
           RETURNING sync_state""",
        rid, recurring_id, original, has_rule,
    )
    if state in ("pending_push", "pending_delete") and (recurring_id or has_rule):
        log.warning(
            "待回推的日程在 Google 上已是重复日程，身份已回填，回推会被拦住 id=%s state=%s",
            rid, state,
        )


async def _upsert(conn: asyncpg.Connection, sealer: Sealer, account: str, cal_id: str, ev: dict[str, Any]) -> tuple[bool, bool]:
    """写一条；返回 (新建的, 之前没见过且别人组织且还没开始)。若本地有尚未冲刷的修改/删除则保留本地版本。

    待推送、待删除的行不盖标题和时间，但 Google 这次带回的重复身份照写。身份说的是远端这条是什么，和本地有没有还没推的修改无关。
    """
    rid = f"{account}/{cal_id}/{ev['event_id']}"
    pending = await conn.fetchval("SELECT sync_state FROM calendar_events WHERE id=$1", rid)
    if pending in ("pending_push", "pending_delete"):
        await _fill_gcal_identity(conn, rid, ev)
        return False, False
    if await _absorb_inflight_cancel(conn, account, cal_id, ev):
        return False, False
    sealed_summary = sealer.seal(ev["summary"]) if ev["summary"] else ""
    sealed_location = sealer.seal(ev["location"]) if ev["location"] else ""
    sealed_description = sealer.seal(ev["description"]) if ev["description"] else ""
    sealed_attendees = sealer.seal(json.dumps(ev["attendees"], ensure_ascii=False)) if ev["attendees"] else ""
    uid = ev.get("client_uid") or ev.get("ical_uid") or ev["event_id"]
    keys = _correlation_keys(ev)
    event_id = ev.get("event_id") or ""
    async with conn.transaction():
        await _lock_local_create_identity(conn, rid, keys, event_id)
        if await _absorb_inflight_cancel_locked(conn, account, cal_id, ev):
            return False, False
        pending_now = await conn.fetchval("SELECT sync_state FROM calendar_events WHERE id=$1", rid)
        if pending_now in ("pending_push", "pending_delete"):
            await _fill_gcal_identity(conn, rid, ev)
            return False, False
        seq = await _next_seq(conn)
        etag = make_etag(rid, ev["status"], seq)
        row = await conn.fetchrow(
            """INSERT INTO calendar_events(
                 id, account, calendar_id, event_id, status, summary, location, description, attendees, organizer_self,
                 start_at, end_at, all_day, html_link, remote_updated, uid, etag, sync_state, source_kind, seq,
                 gcal_recurring_event_id, gcal_original_start, gcal_has_recurrence
               )
               SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, $10,
                      $11::timestamptz, $12::timestamptz, $13, $14, $15::timestamptz,
                      $16, $17, 'synced', 'gcal', $18, $20, $21, $22
               WHERE NOT EXISTS (
                 SELECT 1 FROM calendar_events c
                 WHERE (c.id = $1 AND c.sync_state IN ('pending_push', 'pending_delete'))
                    OR (
                      c.status = 'cancelled'
                      AND c.source_kind = 'local'
                      AND c.sync_state IN ('pending_delete', 'pushing', 'synced')
                      AND (
                        (c.uid <> '' AND c.uid = ANY($19::text[]))
                        OR ($4 <> '' AND c.event_id = $4)
                      )
                    )
               )
               ON CONFLICT (id) DO UPDATE SET
                 status=EXCLUDED.status, summary=EXCLUDED.summary, location=EXCLUDED.location, description=EXCLUDED.description,
                 attendees=EXCLUDED.attendees, organizer_self=EXCLUDED.organizer_self, start_at=EXCLUDED.start_at, end_at=EXCLUDED.end_at,
                 all_day=EXCLUDED.all_day, html_link=EXCLUDED.html_link, remote_updated=EXCLUDED.remote_updated,
                 uid=COALESCE(NULLIF(calendar_events.uid, ''), EXCLUDED.uid),
                 etag=EXCLUDED.etag, sync_state='synced', seq=EXCLUDED.seq, updated_at=now(),
                 gcal_recurring_event_id=EXCLUDED.gcal_recurring_event_id,
                 gcal_original_start=EXCLUDED.gcal_original_start,
                 gcal_has_recurrence=EXCLUDED.gcal_has_recurrence
               WHERE calendar_events.sync_state NOT IN ('pending_push', 'pending_delete')
                 AND NOT (calendar_events.source_kind = 'local' AND calendar_events.status = 'cancelled')
               RETURNING (xmax = 0) AS fresh""",
            rid, account, cal_id, event_id, ev["status"],
            sealed_summary, sealed_location, sealed_description, sealed_attendees,
            ev["organizer_self"], ev["start_at"], ev["end_at"], ev["all_day"], ev["html_link"], ev["remote_updated"],
            uid, etag, seq, keys,
            str(ev.get("recurring_event_id") or ""),
            str(ev.get("original_start") or ""),
            bool(ev.get("has_recurrence")),
        )
        if row is None:
            await _fill_gcal_identity(conn, rid, ev)
            return False, False
    fresh = bool(row["fresh"])
    invite = fresh and not ev["organizer_self"] and ev["status"] != "cancelled" and ev["start_at"] is not None and ev["start_at"] > datetime.now(timezone.utc)
    return fresh, invite


def _schedule_uid(row_or_uid: asyncpg.Record | str) -> str:
    raw = row_or_uid if isinstance(row_or_uid, str) else (row_or_uid["uid"] or "")
    return raw[:200]


def _event_is_this_schedule(event: dict[str, Any], uid: str) -> bool:
    """远端这条是不是本条日程：扩展属性 hakoniwaUid 或 iCalUID 等于日程自己的 uid。取消的不算。"""
    if not uid or not event.get("id"):
        return False
    if (event.get("status") or "confirmed") == "cancelled":
        return False
    private = ((event.get("extendedProperties") or {}).get("private") or {})
    if str(private.get(_CLIENT_UID_KEY) or "") == uid:
        return True
    return str(event.get("iCalUID") or "") == uid


def _stamp_create_identity(payload: dict[str, Any], row: asyncpg.Record) -> None:
    """创建请求不写资源编号。响应丢了以后，靠日程自己的 uid 认回同一条。

    2026-11-16 早上线上实测：客户端自填的 32 位编号会被拒，400「Invalid resource id value」。
    从带上自填编号的那一版起，新建的一条都推不出去；更早推成的编号是对方生成的短编号。
    扩展属性不是退回原因，hakoniwaUid 照旧留下；iCalUID 写成这条日程已有的 uid。"""
    uid = _schedule_uid(row)
    if not uid:
        return
    payload["iCalUID"] = uid
    payload["extendedProperties"] = {"private": {_CLIENT_UID_KEY: uid}}


async def _delete_google_event(http: httpx.AsyncClient, h: dict[str, str], calendar_id: str, event_id: str) -> None:
    url = str(httpx.URL(f"{API}/calendars/{calendar_id}/events/{event_id}"))
    r = await _req(http, "DELETE", url, h)
    if r.status_code not in (200, 204, 404, 410) and r.status_code >= 400:
        raise calendar_api_error(r.status_code, r.text, what="删除 Google 日程")


async def _remote_events_for_schedule(
    http: httpx.AsyncClient, h: dict[str, str], calendar_id: str, uid: str,
) -> list[dict[str, Any]] | None:
    """按日程自己的 uid 找远端事件（私有扩展属性 hakoniwaUid；对得上的 iCalUID 也算）。
    None 表示这次查询失败，不能当成「远端没有」。"""
    if not uid:
        return []
    try:
        r = await _get(http, f"{API}/calendars/{calendar_id}/events",
                       {"privateExtendedProperty": f"{_CLIENT_UID_KEY}={uid}", "showDeleted": "false"}, h)
    except google_oauth.GoogleOAuthError:
        return None
    if r.status_code >= 400:
        return None
    try:
        items = r.json().get("items") or []
    except ValueError:
        return None
    return [e for e in items if _event_is_this_schedule(e, uid)]


async def _remote_event_ids(http: httpx.AsyncClient, h: dict[str, str], calendar_id: str, uid: str) -> list[str] | None:
    """`_remote_events_for_schedule` 的编号列表。None 表示查询失败。"""
    found = await _remote_events_for_schedule(http, h, calendar_id, uid)
    if found is None:
        return None
    return [str(e["id"]) for e in found]


async def _mark_cancelled_synced(conn: asyncpg.Connection, rid: str) -> None:
    seq = await _next_seq(conn)
    await conn.execute(
        """UPDATE calendar_events
           SET status='cancelled', sync_state='synced', seq=$2, etag=$3, updated_at=now()
           WHERE id=$1 AND status='cancelled'""",
        rid, seq, make_etag(rid, "cancelled", seq),
    )


async def _restore_push_queue(conn: asyncpg.Connection, rid: str) -> None:
    await conn.execute(
        """UPDATE calendar_events
           SET sync_state='pending_push', updated_at=now()
           WHERE id=$1 AND sync_state=$2 AND status <> 'cancelled'""",
        rid, _PUSHING,
    )


async def _cancel_won(conn: asyncpg.Connection, rid: str) -> bool:
    row = await conn.fetchrow("SELECT status, sync_state FROM calendar_events WHERE id=$1", rid)
    if row is None:
        return True
    return row["status"] == "cancelled" or row["sync_state"] == "pending_delete"


async def _ensure_cancel_queued(conn: asyncpg.Connection, original: asyncpg.Record) -> None:
    """撤销已经发生、或本地行在创建途中被拿掉时，保证还留着一条取消痕迹，供之后的拉取对上。"""
    rid = original["id"]
    async with conn.transaction():
        current = await conn.fetchrow(
            "SELECT id, status, sync_state FROM calendar_events WHERE id=$1 FOR UPDATE", rid,
        )
        seq = await _next_seq(conn)
        etag = make_etag(rid, "cancelled", seq)
        if current is None:
            await conn.execute(
                """INSERT INTO calendar_events(
                     id, account, calendar_id, event_id, status, summary, location, description, attendees,
                     organizer_self, start_at, end_at, all_day, html_link, uid, etag, sync_state, source_kind, seq
                   )
                   VALUES ($1,$2,$3,$4,'cancelled',$5,$6,$7,$8,$9,$10,$11,$12,'',$13,$14,'pending_delete',$15,$16)""",
                rid, original["account"], original["calendar_id"], original["event_id"],
                original["summary"] or "", original["location"] or "", original["description"] or "",
                original["attendees"] or "", bool(original["organizer_self"]),
                original["start_at"], original["end_at"], bool(original["all_day"]),
                original["uid"] or "", etag, original["source_kind"] or "local", seq,
            )
            return
        if current["status"] == "cancelled" and current["sync_state"] == "pending_delete":
            return
        await conn.execute(
            """UPDATE calendar_events
               SET status='cancelled', sync_state='pending_delete', seq=$2, etag=$3, updated_at=now()
               WHERE id=$1""",
            rid, seq, etag,
        )


async def _delete_unmapped_create(http: httpx.AsyncClient, h: dict[str, str], row: asyncpg.Record) -> bool:
    """创建响应没回来时，按日程自己的 uid 删掉远端那条。

    不按本地那条 32 位编号去删：对方不认这个编号，删它自己也会被退回，而且远端编号是对方生成的。
    没查到、或查失败，都返回 False，让取消痕迹继续排队。空结果不能当成「远端根本没有」。
    """
    found = await _remote_event_ids(http, h, "primary", _schedule_uid(row))
    if not found:
        return False
    try:
        for eid in found:
            await _delete_google_event(http, h, "primary", eid)
    except google_oauth.GoogleOAuthError:
        return False
    return True


async def _settle_lost_create(
    conn: asyncpg.Connection, http: httpx.AsyncClient, h: dict[str, str], original: asyncpg.Record,
) -> bool:
    """创建响应丢失。撤销已落地则保持撤销并尽量删远端，返回 True。人还没撤就恢复成待推送，返回 False 让调用方继续抛错。"""
    rid = original["id"]
    if not await _cancel_won(conn, rid):
        await _restore_push_queue(conn, rid)
        return False
    await _ensure_cancel_queued(conn, original)
    current = await conn.fetchrow("SELECT * FROM calendar_events WHERE id=$1", rid)
    if current is not None and await _delete_unmapped_create(http, h, current):
        await _mark_cancelled_synced(conn, current["id"])
    return True


async def _apply_create_response(
    conn: asyncpg.Connection,
    http: httpx.AsyncClient,
    h: dict[str, str],
    target_account: str,
    original: asyncpg.Record,
    ge: dict[str, Any],
) -> bool:
    """创建响应回来了。若这时本地已经撤销，不能把行改回确认，并删掉刚建出来的远端事件。"""
    ge_id = str(ge.get("id") or "")
    if not ge_id:
        raise google_oauth.GoogleOAuthError("新建 Google 日程没有返回事件 id")
    new_rid = f"{target_account}/primary/{ge_id}"
    remote_up = datetime.fromisoformat(ge["updated"].replace("Z", "+00:00")) if ge.get("updated") else datetime.now(timezone.utc)
    link = ge.get("htmlLink") or ""
    keep_uid = original["uid"] or ge.get("iCalUID") or ge_id
    old_rid = original["id"]
    async with conn.transaction():
        current = await conn.fetchrow(
            "SELECT id, status, sync_state FROM calendar_events WHERE id=$1 FOR UPDATE", old_rid,
        )
        seq = await _next_seq(conn)
        cancelled = current is None or current["status"] == "cancelled" or current["sync_state"] == "pending_delete"
        if new_rid != old_rid:
            await conn.execute("DELETE FROM calendar_events WHERE id=$1", new_rid)
        if current is None:
            await conn.execute(
                """INSERT INTO calendar_events(
                     id, account, calendar_id, event_id, status, summary, location, description, attendees,
                     organizer_self, start_at, end_at, all_day, html_link, remote_updated, uid, etag,
                     sync_state, source_kind, seq
                   )
                   VALUES ($1,$2,'primary',$3,'cancelled',$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,'pending_delete',$16,$17)""",
                new_rid, target_account, ge_id,
                original["summary"] or "", original["location"] or "", original["description"] or "",
                original["attendees"] or "", bool(original["organizer_self"]),
                original["start_at"], original["end_at"], bool(original["all_day"]),
                link, remote_up, keep_uid, make_etag(new_rid, "cancelled", seq),
                original["source_kind"] or "local", seq,
            )
        elif cancelled:
            await conn.execute(
                """UPDATE calendar_events
                   SET id=$2, account=$3, calendar_id='primary', event_id=$4, html_link=$5,
                       remote_updated=$6, uid=$7, status='cancelled', sync_state='pending_delete',
                       seq=$8, etag=$9, updated_at=now()
                   WHERE id=$1""",
                old_rid, new_rid, target_account, ge_id, link, remote_up, keep_uid,
                seq, make_etag(new_rid, "cancelled", seq),
            )
        else:
            await conn.execute(
                """UPDATE calendar_events
                   SET id=$2, account=$3, calendar_id='primary', event_id=$4, html_link=$5,
                       remote_updated=$6, uid=$7, sync_state='synced', seq=$8, etag=$9, updated_at=now()
                   WHERE id=$1""",
                old_rid, new_rid, target_account, ge_id, link, remote_up, keep_uid,
                seq, make_etag(new_rid, current["status"], seq),
            )
    if not cancelled:
        return True
    try:
        await _delete_google_event(http, h, "primary", ge_id)
    except google_oauth.GoogleOAuthError:
        return False
    await _mark_cancelled_synced(conn, new_rid)
    return True


async def _adopt_existing_schedule(
    conn: asyncpg.Connection,
    http: httpx.AsyncClient,
    h: dict[str, str],
    target_account: str,
    row: asyncpg.Record,
) -> bool | None:
    """远端已经有这条日程时，用它的编号把本地行认回来。

    None 表示没查到或这次查询失败，调用方继续创建。查到了就不再发创建请求。
    """
    found = await _remote_events_for_schedule(http, h, "primary", _schedule_uid(row))
    if found is None:
        raise google_oauth.GoogleOAuthError("查询 Google 远端日程失败，暂不新建以免重复")
    if not found:
        return None
    return await _apply_create_response(conn, http, h, target_account, row, found[0])


async def _push_row_to_google(
    conn: asyncpg.Connection,
    sealer: Sealer,
    http: httpx.AsyncClient,
    h: dict[str, str],
    target_account: str,
    row: asyncpg.Record,
    tz_name: str = "Asia/Tokyo",
) -> bool:
    """将单行 pending_push 或 pending_delete 推送到 Google Calendar API。"""
    rid = row["id"]
    reason = readonly_reason(row, sealer)
    if reason:
        # 守卫拦下不是远端确认：保留挂起态等待用户处置或后续周期写回执行器接手，绝不伪标 synced。
        log.warning("只读日程跳过回推，挂起保留 id=%s state=%s reason=%s", rid, row["sync_state"], reason)
        return False
    state = row["sync_state"]
    is_remote_gcal = row["account"] == target_account and row["calendar_id"] not in ("", LOCAL_CALENDAR, CALDAV_CALENDAR)

    if state == "pending_delete":
        if is_remote_gcal:
            await _delete_google_event(http, h, row["calendar_id"], row["event_id"])
            await _mark_cancelled_synced(conn, rid)
            return True
        # 主键还停在本地：创建请求可能已经在远端成功，只是响应没回来。
        # 不能在没删掉（或没把握远端根本不存在）时标成已同步，否则下一次拉取会插回一条确认的日程。
        if (row["source_kind"] or "") == "local" and row["status"] == "cancelled" and row["account"] in (LOCAL_ACCOUNT, CALDAV_ACCOUNT):
            if not await _delete_unmapped_create(http, h, row):
                return False
            await _mark_cancelled_synced(conn, rid)
            return True
        await _mark_cancelled_synced(conn, rid)
        return True

    if state == "pending_push" and row["status"] != "cancelled" and row["start_at"] is not None:
        # 发给 Google 的只有单次的起止时间，带不上 RRULE / EXDATE / 例外块。带重复规则或 raw_ics 损坏的行绝不作为单次外发。
        plain_ics, ics_err = recurrence_plaintext(row, sealer)
        if ics_err or (plain_ics and ics_recurrence.ics_has_recurrence(plain_ics)):
            if is_remote_gcal:
                log.warning("带重复规则或损坏 raw_ics 的远端日程跳过推送 id=%s err=%s", rid, ics_err)
                return False
            await conn.execute(
                "UPDATE calendar_events SET sync_state='local_only', updated_at=now() WHERE id=$1 AND sync_state='pending_push'", rid,
            )
            return False

        summary = sealer.open(row["summary"]) if row["summary"] else ""
        location = sealer.open(row["location"]) if row["location"] else ""
        description = sealer.open(row["description"]) if row["description"] else ""
        payload = to_gcal_payload(
            summary=summary,
            location=location,
            description=description,
            start_at=row["start_at"],
            end_at=row["end_at"],
            all_day=bool(row["all_day"]),
            tz_name=tz_name,
        )
        if is_remote_gcal:
            r = await _req(http, "PATCH", f"{API}/calendars/{row['calendar_id']}/events/{row['event_id']}", h, payload)
            if r.status_code >= 400:
                raise calendar_api_error(r.status_code, r.text, what="更新 Google 日程")
            ge = r.json()
            remote_up = datetime.fromisoformat(ge["updated"].replace("Z", "+00:00")) if ge.get("updated") else datetime.now(timezone.utc)
            seq = await _next_seq(conn)
            await conn.execute(
                """UPDATE calendar_events
                   SET html_link=$2, remote_updated=$3, sync_state='synced', seq=$4, etag=$5, updated_at=now()
                   WHERE id=$1 AND status <> 'cancelled' AND sync_state <> 'pending_delete'""",
                rid, ge.get("htmlLink") or row["html_link"], remote_up, seq, make_etag(rid, row["status"], seq),
            )
            return True
        _stamp_create_identity(payload, row)
        claimed = await conn.fetchval(
            """UPDATE calendar_events
               SET sync_state=$2, updated_at=now()
               WHERE id=$1 AND sync_state='pending_push' AND status <> 'cancelled'
               RETURNING id""",
            rid, _PUSHING,
        )
        if not claimed:
            return False
        fresh = await conn.fetchrow("SELECT status, sync_state FROM calendar_events WHERE id=$1", rid)
        if fresh is None or fresh["status"] == "cancelled" or fresh["sync_state"] != _PUSHING:
            return False
        # 上次创建其实成功了、只是响应丢了：对方编号不是我们自填的那个，按日程 uid 认回，不再建第二条。
        try:
            adopted = await _adopt_existing_schedule(conn, http, h, target_account, row)
        except google_oauth.GoogleOAuthError:
            await _restore_push_queue(conn, rid)
            raise
        if adopted is not None:
            return adopted
        try:
            r = await _req(http, "POST", f"{API}/calendars/primary/events", h, payload)
        except google_oauth.GoogleOAuthError:
            if await _settle_lost_create(conn, http, h, row):
                return False
            raise
        if r.status_code == 409:
            try:
                adopted = await _adopt_existing_schedule(conn, http, h, target_account, row)
            except google_oauth.GoogleOAuthError:
                await _restore_push_queue(conn, rid)
                raise
            if adopted is not None:
                return adopted
        if r.status_code >= 400:
            if await _cancel_won(conn, rid):
                await _ensure_cancel_queued(conn, row)
                return False
            await _restore_push_queue(conn, rid)
            raise calendar_api_error(r.status_code, r.text, what="新建 Google 日程")
        return await _apply_create_response(conn, http, h, target_account, row, r.json())
    return False


async def flush_outbound(
    conn: asyncpg.Connection,
    sealer: Sealer,
    http: httpx.AsyncClient,
    h: dict[str, str],
    account: str,
    *,
    accept_unassigned: bool = False,
    only_unassigned: bool = False,
) -> dict[str, int]:
    """冲刷该账号下待写回 Google 日历的事件。主写账号顺带接管新建的本地/CalDAV 待同步事件。

    only_unassigned 只推还没上 Google 的本地/CalDAV 行。已经在 Google 上的行要等这一轮拉取把重复身份写上再推。
    """
    tz = (await _session_tz(conn)).key
    if only_unassigned:
        rows = await conn.fetch(
            """SELECT * FROM calendar_events
               WHERE sync_state IN ('pending_push', 'pending_delete')
                 AND account IN ($1, $2)
               ORDER BY seq""",
            LOCAL_ACCOUNT, CALDAV_ACCOUNT,
        )
    elif accept_unassigned:
        rows = await conn.fetch(
            """SELECT * FROM calendar_events
               WHERE sync_state IN ('pending_push', 'pending_delete')
                 AND (account = $1 OR account IN ($2, $3))
               ORDER BY seq""",
            account, LOCAL_ACCOUNT, CALDAV_ACCOUNT,
        )
    else:
        rows = await conn.fetch(
            """SELECT * FROM calendar_events
               WHERE sync_state IN ('pending_push', 'pending_delete') AND account = $1
               ORDER BY seq""",
            account,
        )
    pushed, deleted = 0, 0
    for r in rows:
        st = r["sync_state"]
        ok = await _push_row_to_google(conn, sealer, http, h, account, r, tz)
        if ok:
            if st == "pending_delete":
                deleted += 1
            else:
                pushed += 1
    return {"pushed": pushed, "deleted": deleted}


async def sync_calendar(conn: asyncpg.Connection, sealer: Sealer, http: httpx.AsyncClient, h: dict[str, str], account: str, cal: dict[str, Any], *,
                        bootstrap: bool) -> dict[str, int]:
    cal_id = cal["id"]
    cal_summary = str(cal.get("summary") or "").strip()
    st = await conn.fetchrow("SELECT sync_token FROM calendar_sync WHERE account=$1 AND calendar_id=$2", account, cal_id)
    token = st["sync_token"] if st else ""
    out = {"new": 0, "updated": 0, "invites": 0}
    page, new_token = None, None
    now = datetime.now(timezone.utc)
    while True:
        params: dict[str, Any] = {"singleEvents": "true", "showDeleted": "true", "maxResults": 250}
        if token:
            params["syncToken"] = token
        else:
            params["timeMin"] = (now - timedelta(days=PAST_DAYS)).isoformat()
            params["timeMax"] = (now + timedelta(days=FUTURE_DAYS)).isoformat()
        if page:
            params["pageToken"] = page
        r = await _get(http, f"{API}/calendars/{cal_id}/events", params, h)
        if r.status_code == 410 and token:   # syncToken 过期：清掉，全量重来
            token = ""
            page = None
            continue
        if r.status_code >= 400:
            raise calendar_api_error(r.status_code, r.text, what=f"日历 {cal_summary or cal_id}")
        j = r.json()
        if j.get("summary") and (cal.get("primary") or not cal_summary):
            cal_summary = str(j["summary"]).strip()
        for e in j.get("items") or []:
            if not e.get("id"):
                continue
            ev = parse_event(e)
            fresh, invite = await _upsert(conn, sealer, account, cal_id, ev)
            out["new" if fresh else "updated"] += 1
            if invite and not bootstrap:
                out["invites"] += 1
                await events.ingest(
                    conn, sealer, source="gcal", kind="invite", actor="calendar_sync",
                    external_id=f"{account}/{cal_id}/{ev['event_id']}",
                    occurred_at=ev["remote_updated"], title=f"日历邀请 · {ev['summary'] or '（无标题）'}",
                    payload={
                        "summary": ev["summary"],
                        "start_at": ev["start_at"].isoformat() if ev["start_at"] else None,
                        "location": ev["location"],
                        "organizer": (e.get("organizer") or {}).get("email", ""),
                        "link": ev["html_link"],
                        "calendar": cal_summary,
                    },
                )
        page = j.get("nextPageToken")
        new_token = j.get("nextSyncToken") or new_token
        if not page:
            break
    await conn.execute(
        """INSERT INTO calendar_sync(account, calendar_id, summary, sync_token, last_sync, last_error, events_seen, covered_from, covered_until)
           VALUES ($1, $2, $3, $4, now(), '', $5, $6, $7)
           ON CONFLICT (account, calendar_id) DO UPDATE SET
             summary=EXCLUDED.summary, sync_token=EXCLUDED.sync_token, last_sync=now(), last_error='',
             covered_from=coalesce(EXCLUDED.covered_from,calendar_sync.covered_from),
             covered_until=coalesce(EXCLUDED.covered_until,calendar_sync.covered_until),
             events_seen=calendar_sync.events_seen + EXCLUDED.events_seen""",
        account, cal_id, sealer.seal(cal_summary), new_token or token, out["new"] + out["updated"],
        None if token else now - timedelta(days=PAST_DAYS), None if token else now + timedelta(days=FUTURE_DAYS),
    )
    return out


async def _pick_primary_writable_email(conn: asyncpg.Connection) -> str:
    rows = await google_oauth.list_calendar_credentials(conn, active_only=True, primary_first=True)
    for r in rows:
        if has_write_scope(r["scope"]):
            return r["email"]
    return ""


async def sync(pool: asyncpg.Pool, sealer: Sealer, http: httpx.AsyncClient) -> dict[str, Any]:
    """所有有日历权限的 Gmail 账号双向同步一轮，再发开始前的提醒。

    还没上 Google 的本地/CalDAV 先推。已经在 Google 上的待推送要等这次拉取把重复身份写上再推，
    否则迁移窗口里改过的重复日程会在身份落库前被一次不带重复规则的修改盖掉。
    """
    out: dict[str, Any] = {}
    async with pool.acquire() as conn:
        client = await google_oauth.load_client(conn, sealer)
        primary_writable = await _pick_primary_writable_email(conn)
        accounts = await google_oauth.list_calendar_credentials(conn, active_only=True)
        for a in accounts:
            if not has_scope(a["scope"]):
                out[a["email"]] = "没有日历权限（重新连接 Gmail 时勾上日历权限）"
                continue
            if client is None:
                out[a["email"]] = "失败：Gmail 客户端没配"
                continue
            try:
                token = await google_oauth.access_token(http, client, sealer.open(a["refresh_token"]))
                h = {"Authorization": f"Bearer {token}"}
                totals: dict[str, int] = {"calendars": 0, "new": 0, "updated": 0, "invites": 0, "pushed": 0, "deleted": 0}
                if has_write_scope(a["scope"]) and a["email"] == primary_writable:
                    flushed = await flush_outbound(
                        conn, sealer, http, h, a["email"], only_unassigned=True,
                    )
                    totals["pushed"] += flushed["pushed"]
                    totals["deleted"] += flushed["deleted"]
                first = not await conn.fetchval("SELECT 1 FROM calendar_sync WHERE account=$1", a["email"])
                skipped: list[str] = []
                if has_list_scope(a["scope"]):
                    try:
                        cals = await _calendars(http, h)
                    except google_oauth.GoogleOAuthError as exc:
                        if str(exc) == _CAL_SCOPE_OFF and has_write_scope(a["scope"]):
                            cals = [{"id": "primary", "summary": a["email"], "primary": True}]
                        else:
                            raise
                else:
                    # 仅有 calendar.events 权限时 Google 拒绝 /users/me/calendarList（403），但允许直接同步 primary 日历事件
                    cals = [{"id": "primary", "summary": a["email"], "primary": True}]
                for cal in cals:
                    # 一个日历拉不下来（2026-11-15 线上：订阅的「Holidays in Japan」一直返回 404）只记在它自己那一行，
                    # 跳过它接着同步这个账号的其他日历。以前整个账号算失败，排在它后面的日历都没同步。
                    try:
                        res = await sync_calendar(conn, sealer, http, h, a["email"], cal, bootstrap=first)
                    except google_oauth.GoogleOAuthError as exc:
                        if "返回 404" not in str(exc):
                            raise
                        await conn.execute(
                            """INSERT INTO calendar_sync(account, calendar_id, summary, last_error) VALUES ($1, $2, $3, $4)
                               ON CONFLICT (account, calendar_id) DO UPDATE SET last_error=EXCLUDED.last_error""",
                            a["email"], cal["id"], str(cal.get("summary") or "")[:200], str(exc)[:300])
                        skipped.append(str(cal.get("summary") or cal["id"]))
                        continue
                    totals["calendars"] += 1
                    for k in ("new", "updated", "invites"):
                        totals[k] += res[k]
                    await conn.execute("UPDATE calendar_sync SET last_error='' WHERE account=$1 AND calendar_id=$2", a["email"], cal["id"])
                    # 只读主事件/例外影子同步与对账：独立表与游标，异常严格隔离，绝不阻断实例流
                    try:
                        await gcal_shadow.sync_master_shadow(conn, sealer, http, h, a["email"], cal)
                        await gcal_shadow.reconcile_calendar_shadow(conn, sealer, a["email"], cal["id"])
                    except Exception as shadow_exc:  # noqa: BLE001
                        log.warning("gcal shadow sync skipped for %s/%s: %s", a["email"], cal["id"], shadow_exc)
                # 拉取可能刚把「创建响应丢失」的远端 id 记到取消痕迹上，同一轮里把它删掉。
                if has_write_scope(a["scope"]):
                    again = await flush_outbound(
                        conn, sealer, http, h, a["email"],
                        accept_unassigned=(a["email"] == primary_writable),
                    )
                    totals["pushed"] += again["pushed"]
                    totals["deleted"] += again["deleted"]
                out[a["email"]] = totals | ({"skipped": skipped} if skipped else {})
                # 恢复成功后清理该账号历史错误占位与标记，零报错自动续接
                await conn.execute("DELETE FROM calendar_sync WHERE account=$1 AND calendar_id='_'", a["email"])
            except (google_oauth.GoogleOAuthError, httpx.HTTPError) as exc:
                await conn.execute(
                    """INSERT INTO calendar_sync(account, calendar_id, last_error) VALUES ($1, '_', $2)
                       ON CONFLICT (account, calendar_id) DO UPDATE SET last_error=EXCLUDED.last_error""",
                    a["email"], str(exc)[:300],
                )
                out[a["email"]] = f"失败：{exc}"
        out["reminders"] = await remind(conn, sealer)
    return out


async def try_flush_single(conn: asyncpg.Connection, sealer: Sealer, http: httpx.AsyncClient | None, rid: str) -> str:
    """在单次操作后尝试即时将事件推向 Google 日历；网络不通或未授权读写时安静留待后台队列补推。"""
    if http is None:
        return "queued"
    row = await conn.fetchrow("SELECT * FROM calendar_events WHERE id=$1", rid)
    if row is None or row["sync_state"] not in ("pending_push", "pending_delete"):
        return "local"
    client = await google_oauth.load_client(conn, sealer)
    if client is None:
        return "queued"
    target_email = row["account"] if "@" in (row["account"] or "") else await _pick_primary_writable_email(conn)
    if not target_email:
        return "queued"
    acct = await google_oauth.get_calendar_credential(conn, target_email, active_only=True)
    if acct is None or not has_write_scope(acct["scope"]):
        return "needs_write_scope"
    try:
        token = await google_oauth.access_token(http, client, sealer.open(acct["refresh_token"]))
        tz = (await _session_tz(conn)).key
        await _push_row_to_google(conn, sealer, http, {"Authorization": f"Bearer {token}"}, target_email, row, tz)
        return "synced"
    except (google_oauth.GoogleOAuthError, httpx.HTTPError):
        log.warning("instant gcal push deferred to background sync for %s", rid)
        return "queued"


async def remind(conn: asyncpg.Connection, sealer: Sealer, now: datetime | None = None) -> int:
    """开始前 REMIND_MINUTES 分钟内、还没提醒过的非全天事件（含 raw_ics 周期展开实例）：进事件进料口（urgent）。"""
    now = now or datetime.now(timezone.utc)
    win_lo = now - timedelta(minutes=5)
    win_hi = now + timedelta(minutes=REMIND_MINUTES)
    # `reminded_at` 只在单次事件提醒后写入，周期实例靠实例级 external_id 去重、从不写它。所以「还没提醒过」和「不是全天」
    # 直接放在外层 WHERE：一次就在 SQL 里排除全部全天单次事件和全部提醒过的单次事件（包括带 raw_ics 的邮件邀请和 CalDAV 单次日程），
    # 不再把它们逐行取出来解密。定时周期事件不受影响，2018 年起的周会照样按周提醒。
    rows = await conn.fetch(
        """SELECT * FROM calendar_events
           WHERE status <> 'cancelled'
             AND NOT all_day
             AND reminded_at IS NULL
             AND (
               (start_at > $1 AND start_at <= $2)
               OR (raw_ics <> '' AND start_at <= $2 AND series_id = '' AND source_kind <> 'gcal')
             )
           ORDER BY start_at""",
        win_lo, win_hi,
    )
    tz = await _session_tz(conn)
    expanded = ics_recurrence.expand_calendar_rows_in_window(
        rows, sealer, win_lo, win_hi, tz_name=tz.key,
        exclude_all_day=True, start_gt=win_lo, start_lte=win_hi,
    )
    n = 0
    for r in expanded:
        is_rec = bool(r.get("is_recurring_raw"))
        summary = r.get("_plain_summary") or (sealer.open(r["summary"]) if r["summary"] else "（无标题）")
        location = r.get("_plain_location") if "_plain_location" in r else (sealer.open(r["location"]) if r["location"] else "")
        local = r["start_at"].astimezone(tz)
        if is_rec:
            occ_iso = r["start_at"].astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            raw_ext = f"starting:{r['id']}:{occ_iso}"
            if len(raw_ext) > 200:
                rid_h = hashlib.sha256(str(r["id"]).encode("utf-8")).hexdigest()[:24]
                ext_id = f"starting:{rid_h}:{occ_iso}"
            else:
                ext_id = raw_ext
        else:
            ext_id = f"starting:{r['id']}"
        ing = await events.ingest(
            conn, sealer, source="gcal", kind="starting", actor="calendar_sync",
            external_id=ext_id, occurred_at=now,
            title=f"{local:%H:%M} {summary}", urgency="urgent",
            payload={
                "calendar_event_id": r["id"],
                "summary": summary,
                "start_at": r["start_at"].isoformat(),
                "location": location,
                "link": r["html_link"],
                **({"occurrence_start": r["occurrence_start"], "recurrence_id": r["recurrence_id"]} if is_rec else {}),
            },
        )
        if not is_rec:
            await conn.execute("UPDATE calendar_events SET reminded_at=now() WHERE id=$1", r["id"])
        if ing.get("created", True):
            n += 1
    return n


def _row(r: asyncpg.Record | dict[str, Any], sealer: Sealer, tz: ZoneInfo) -> dict[str, Any]:
    is_rec = bool(r["is_recurring_raw"]) if "is_recurring_raw" in r else False
    out = {
        "id": r["id"],
        "uid": r["uid"] if "uid" in r else r["event_id"],
        "summary": r["_plain_summary"] if "_plain_summary" in r else (sealer.open(r["summary"]) if r["summary"] else ""),
        "location": r["_plain_location"] if "_plain_location" in r else (sealer.open(r["location"]) if r["location"] else ""),
        "description": r["_plain_description"] if "_plain_description" in r else (sealer.open(r["description"]) if r["description"] else ""),
        "start_at": r["start_at"].astimezone(tz).isoformat() if r["start_at"] else None,
        "end_at": r["end_at"].astimezone(tz).isoformat() if r["end_at"] else None,
        "all_day": r["all_day"],
        "status": r["status"],
        "organizer_self": r["organizer_self"],
        "link": r["html_link"],
        "local": r["account"] == LOCAL_ACCOUNT,
        "account": r["account"],
        "source_kind": r["source_kind"] if "source_kind" in r else ("local" if r["account"] == LOCAL_ACCOUNT else "gcal"),
        "sync_state": r["sync_state"] if "sync_state" in r else "synced",
        "attendees": json.loads(sealer.open(r["attendees"])) if r["attendees"] else [],
    }
    if is_rec:
        out["is_recurring_raw"] = True
        if "occurrence_start" in r and r["occurrence_start"]:
            out["occurrence_start"] = r["occurrence_start"]
        if "recurrence_id" in r and r["recurrence_id"]:
            out["recurrence_id"] = r["recurrence_id"]
    return out


async def _session_tz(conn: asyncpg.Connection) -> ZoneInfo:
    """连接池的会话时区就是他的时区（建池时按 settings.timezone 设的）。"""
    name = await conn.fetchval("SHOW timezone")
    try:
        return ZoneInfo(name or "Asia/Tokyo")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("Asia/Tokyo")


def _same_ts(cur: datetime | None, old: str | None) -> bool:
    if cur is None and not old:
        return True
    if cur is None or not old:
        return False
    other = datetime.fromisoformat(old)
    if other.tzinfo is None:
        other = other.replace(tzinfo=timezone.utc)
    return cur.astimezone(timezone.utc) == other.astimezone(timezone.utc)


async def write_local(conn: asyncpg.Connection, sealer: Sealer, spec: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """新增一件日程（供虹夏 schedule_add 使用）。只增不改；先落本地并标 pending_push，有 Google 写权限时由同步冲刷推到外部。调用方负责事务。"""
    if spec.get("id") or spec.get("event_id"):
        raise ScheduleWriteError("日程只能新增，不能改已经在日程里的事")
    title = str(spec.get("title") or "").strip()
    if not title:
        raise ScheduleWriteError("日程要有标题")
    on = date.fromisoformat(spec["date"])
    z = await _session_tz(conn)
    clock = spec.get("time") or ""
    if clock:
        hh, mm = clock.split(":")
        start = datetime.combine(on, datetime.min.time(), z).replace(hour=int(hh), minute=int(mm))
        end_clock = spec.get("end") or ""
        end = None
        if end_clock:
            eh, em = end_clock.split(":")
            end = datetime.combine(on, datetime.min.time(), z).replace(hour=int(eh), minute=int(em))
            if end <= start:
                raise ScheduleWriteError("结束时间要晚于开始时间")
        all_day = False
    else:
        start = datetime.combine(on, datetime.min.time(), z)
        end = start + timedelta(days=1)   # 全天算到次日零点，第二天的日程里不会再出现一次
        all_day = True
    loc, note = str(spec.get("location") or ""), str(spec.get("note") or "")
    eid = uuid.uuid4().hex
    rid = f"{LOCAL_ACCOUNT}/{LOCAL_CALENDAR}/{eid}"
    uid = f"hk-{eid}@hakoniwa"
    seq = await _next_seq(conn)
    etag = make_etag(rid, "confirmed", seq)
    await conn.execute(
        """INSERT INTO calendar_events(
             id, account, calendar_id, event_id, status, summary, location, description, attendees, organizer_self,
             start_at, end_at, all_day, html_link, uid, etag, sync_state, source_kind, seq
           )
           VALUES ($1, $2, $3, $4, 'confirmed', $5, $6, $7, '', true, $8, $9, $10, '', $11, $12, 'pending_push', 'local', $13)""",
        rid, LOCAL_ACCOUNT, LOCAL_CALENDAR, eid,
        sealer.seal(title), sealer.seal(loc) if loc else "", sealer.seal(note) if note else "",
        start, end, all_day, uid, etag, seq,
    )
    when = f"{on.isoformat()} {clock}" if clock else f"{on.isoformat()} 全天"
    undo = {
        "type": "remove_schedule", "id": rid, "uid": uid, "summary": title, "location": loc, "description": note,
        "start_at": start.isoformat(), "end_at": end.isoformat() if end else None, "all_day": all_day,
    }
    return f"日程写上了：{when} {title}", undo, {"state": "done", "id": rid}


async def undo_local(conn: asyncpg.Connection, sealer: Sealer, u: dict[str, Any]) -> str:
    """撤掉她写上的那一件。已推到 Google 的按 uid/原 id 找回，标取消并排队远端删除；内容被改过的不动。

    创建请求已发出、响应还没落地（sync_state=pushing）时不能直接删行：远端可能已经建好，
    响应一丢，下次同步会把它当成新日程拉回来。这种时候留取消痕迹，等响应或下一次拉取去删。
    """
    async with conn.transaction():
        rid = u.get("id")
        uid = (u.get("uid") or "").strip()
        row = await conn.fetchrow("SELECT * FROM calendar_events WHERE id=$1 FOR UPDATE", rid)
        if row is None and uid:
            row = await conn.fetchrow(
                """SELECT * FROM calendar_events
                   WHERE uid = $1 AND status <> 'cancelled' AND source_kind = 'local'
                   ORDER BY seq DESC LIMIT 1 FOR UPDATE""",
                uid,
            )
        if row is None and isinstance(rid, str) and "/" in rid:
            # 推送成功后主键会从 local/hakoniwa/<eid> 改成邮箱/primary/<gcal_id>，用末段或 uid 再找一次
            tail = rid.rsplit("/", 1)[-1]
            row = await conn.fetchrow(
                """SELECT * FROM calendar_events
                   WHERE source_kind = 'local' AND status <> 'cancelled'
                     AND (event_id = $1 OR uid = $1 OR uid = $2)
                   ORDER BY seq DESC LIMIT 1 FOR UPDATE""",
                tail, f"hk-{tail}@hakoniwa",
            )
        if row is None:
            raise ScheduleWriteError("那件事已经不在日程里了")
        if (row["source_kind"] or "") != "local" and row["account"] != LOCAL_ACCOUNT:
            raise ScheduleWriteError("这不是写进他日程的那一件，没撤")
        reason = readonly_reason(row, sealer)
        if reason:
            raise ScheduleWriteError(reason)
        summary = sealer.open(row["summary"]) if row["summary"] else ""
        location = sealer.open(row["location"]) if row["location"] else ""
        description = sealer.open(row["description"]) if row["description"] else ""
        if (
            summary != (u.get("summary") or "")
            or location != (u.get("location") or "")
            or description != (u.get("description") or "")
            or bool(row["all_day"]) != bool(u.get("all_day"))
            or not _same_ts(row["start_at"], u.get("start_at"))
            or not _same_ts(row["end_at"], u.get("end_at"))
            or row["status"] == "cancelled"
        ):
            raise ScheduleWriteError("这件日程后来被改过，没撤")
        # 还没发出创建请求：直接删。已经推到 Google，或创建请求正在飞：留取消痕迹并排队远端删除。
        pushed = "@" in (row["account"] or "") and row["calendar_id"] not in ("", LOCAL_CALENDAR, CALDAV_CALENDAR)
        if pushed or row["sync_state"] in ("synced", _PUSHING):
            seq = await _next_seq(conn)
            await conn.execute(
                """UPDATE calendar_events
                   SET status='cancelled', sync_state='pending_delete', seq=$2, etag=$3, updated_at=now()
                   WHERE id=$1""",
                row["id"], seq, make_etag(row["id"], "cancelled", seq),
            )
        else:
            await conn.execute("DELETE FROM calendar_events WHERE id=$1", row["id"])
    return f"日程里「{summary}」撤掉了"


# ---- 她改、删他日程里的事（计划阶段 4.2，2026-11-16）----------------------------------------------------------
# 只碰箱庭里建的，以及本人组织的普通单次 Google 日程（推到 Google 以后照样能改能删）。
# 他人组织的谷歌邀请、以及 Google 重复日程，和日历页一样只读（readonly_reason）。
# 都能撤：改的撤回改前的样子，删的撤销是恢复原样。
# 动作里只改本地行、排队推送，不在事务里调 Google；推送由 gcal.sync 的冲刷做（和 schedule_add 同一条路）。


def _is_remote(row: asyncpg.Record) -> bool:
    return "@" in (row["account"] or "") and row["calendar_id"] not in ("", LOCAL_CALENDAR, CALDAV_CALENDAR)


def _snap(row: asyncpg.Record, sealer: Sealer) -> dict[str, Any]:
    return {
        "summary": sealer.open(row["summary"]) if row["summary"] else "",
        "location": sealer.open(row["location"]) if row["location"] else "",
        "description": sealer.open(row["description"]) if row["description"] else "",
        "start_at": row["start_at"].isoformat() if row["start_at"] else None,
        "end_at": row["end_at"].isoformat() if row["end_at"] else None,
        "all_day": bool(row["all_day"]),
        "local_only": row["sync_state"] == "local_only",
    }


def _same_snap(row: asyncpg.Record, sealer: Sealer, want: dict[str, Any]) -> bool:
    cur = _snap(row, sealer)
    return (all(cur[k] == (want.get(k) or "") for k in ("summary", "location", "description"))
            and cur["all_day"] == bool(want.get("all_day"))
            and _same_ts(row["start_at"], want.get("start_at")) and _same_ts(row["end_at"], want.get("end_at")))


async def _owned_event(conn: asyncpg.Connection, ref: str, sealer: Sealer | None = None) -> asyncpg.Record:
    """她要改或删的那一件：按行号或 uid 找（推到 Google 以后行号会变，uid 不变）。"""
    ref = str(ref or "").strip()
    row = await conn.fetchrow("SELECT * FROM calendar_events WHERE id = $1 AND status <> 'cancelled' FOR UPDATE", ref)
    if row is None:
        row = await conn.fetchrow(
            """SELECT * FROM calendar_events WHERE (uid = $1 OR event_id = $1) AND status <> 'cancelled'
               ORDER BY seq DESC LIMIT 1 FOR UPDATE""", ref)
    if row is None:
        raise ScheduleWriteError("日程里找不到这一件（id 用查日程时给的那个）")
    reason = readonly_reason(row, sealer)
    if reason:
        raise ScheduleWriteError(reason)
    return row


def _when_text(start: datetime, end: datetime | None, all_day: bool, z: ZoneInfo) -> str:
    s = start.astimezone(z)
    if all_day:
        return f"{s.date().isoformat()} 全天"
    e = end.astimezone(z) if end else None
    return f"{s.date().isoformat()} {s:%H:%M}" + (f"–{e:%H:%M}" if e and e.date() == s.date() else "")


async def edit_event(conn: asyncpg.Connection, sealer: Sealer, spec: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """改一件日程（schedule_update）。只写了的字段才改；只改日期时保留原来的钟点和时长。返回（结果，撤销办法，执行情况）。"""
    from . import caldav
    z = await _session_tz(conn)
    row = await _owned_event(conn, spec["id"], sealer)
    before = _snap(row, sealer)
    cur_s = row["start_at"].astimezone(z)
    cur_e = row["end_at"].astimezone(z) if row["end_at"] else None
    all_day = bool(row["all_day"])
    on = date.fromisoformat(spec["date"]) if spec.get("date") else cur_s.date()
    if spec.get("all_day"):
        start, end, all_day = datetime.combine(on, datetime.min.time(), z), None, True
    elif spec.get("time"):
        hh, mm = (int(x) for x in spec["time"].split(":"))
        start = datetime.combine(on, datetime.min.time(), z).replace(hour=hh, minute=mm)
        if spec.get("end"):
            eh, em = (int(x) for x in spec["end"].split(":"))
            end = datetime.combine(on, datetime.min.time(), z).replace(hour=eh, minute=em)
        else:
            end = start + ((cur_e - cur_s) if (cur_e and not all_day and cur_e > cur_s) else timedelta(hours=1))
        all_day = False
    elif spec.get("end"):
        if all_day:
            raise ScheduleWriteError("全天的事只改结束时间不行，要连开始时间（time）一起写")
        eh, em = (int(x) for x in spec["end"].split(":"))
        start = datetime.combine(on, cur_s.time(), z)
        end = datetime.combine(on, datetime.min.time(), z).replace(hour=eh, minute=em)
    else:   # 只改日期（或没改时间）：钟点和时长照旧
        shift = on - cur_s.date()
        start, end = cur_s + shift, (cur_e + shift if cur_e else None)
    if end is not None and end <= start:
        raise ScheduleWriteError("结束时间要晚于开始时间")
    if all_day:
        end = start + max(timedelta(days=1), (cur_e - cur_s) if (row["all_day"] and cur_e and not spec.get("all_day")) else timedelta(days=1))
    title = spec.get("title") or before["summary"]
    location = spec["location"] if "location" in spec else before["location"]
    note = spec["note"] if "note" in spec else before["description"]
    new, _, _ = await caldav.save_owner_event(
        conn, sealer, rid=row["id"], title=title, start_at=start, end_at=end, all_day=all_day, location=location,
        description=note, sync_target="local" if before["local_only"] else "auto", http=None)
    after = _snap(new, sealer)
    undo = {"type": "schedule_restore", "id": new["id"], "uid": new["uid"] or "", "before": before, "after": after}
    was = _when_text(row["start_at"], row["end_at"], bool(row["all_day"]), z)
    now = _when_text(new["start_at"], new["end_at"], bool(new["all_day"]), z)
    moved = f"（原来是 {was}）" if was != now else ""
    return f"日程改好了：{now} {after['summary']}{moved}", undo, {"state": "done", "id": new["id"]}


async def remove_event(conn: asyncpg.Connection, sealer: Sealer, spec: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """删一件日程（schedule_delete）：标取消；推到过 Google 的（或创建请求正在飞的）排队远端删除。撤销是恢复原样。"""
    row = await _owned_event(conn, spec["id"], sealer)
    before = _snap(row, sealer)
    remote = _is_remote(row)
    state = "pending_delete" if (remote or row["sync_state"] in ("synced", _PUSHING)) else "local_only"
    seq = await _next_seq(conn)
    await conn.execute(
        """UPDATE calendar_events SET status='cancelled', sync_state=$2, seq=$3, etag=$4, updated_at=now() WHERE id=$1""",
        row["id"], state, seq, make_etag(row["id"], "cancelled", seq))
    z = await _session_tz(conn)
    undo = {"type": "schedule_restore", "id": row["id"], "uid": row["uid"] or "", "before": before, "after": None}
    return (f"日程里「{before['summary']}」（{_when_text(row['start_at'], row['end_at'], bool(row['all_day']), z)}）删掉了",
            undo, {"state": "done", "id": row["id"]})


async def restore_event(conn: asyncpg.Connection, sealer: Sealer, u: dict[str, Any]) -> str:
    """撤销她改或删的那一下。改的：现在还是她改完的样子才改回去；删的：恢复原样。
    Google 那边已经删掉的不去「复活」那一条，照原样新建一条推过去（id 会变，内容一样）。"""
    from . import caldav
    b = u.get("before") or {}
    rid, uid = str(u.get("id") or ""), str(u.get("uid") or "")
    row = await conn.fetchrow("SELECT * FROM calendar_events WHERE id = $1 FOR UPDATE", rid)
    if row is None and uid:
        row = await conn.fetchrow("SELECT * FROM calendar_events WHERE uid = $1 ORDER BY seq DESC LIMIT 1 FOR UPDATE", uid)
    if row is None:
        raise ScheduleWriteError("那件日程已经不在了")
    reason = readonly_reason(row, sealer)
    if reason:
        raise ScheduleWriteError(reason)
    start = datetime.fromisoformat(b["start_at"])
    end = datetime.fromisoformat(b["end_at"]) if b.get("end_at") else None
    target = "local" if b.get("local_only") else "auto"
    kw = dict(title=b.get("summary") or "", start_at=start, end_at=end, all_day=bool(b.get("all_day")),
              location=b.get("location") or "", description=b.get("description") or "", sync_target=target, http=None)
    if u.get("after") is not None:   # 撤「改」
        if row["status"] == "cancelled" or not _same_snap(row, sealer, u["after"]):
            raise ScheduleWriteError("这件日程后来又被改过或删了，没撤")
        try:
            await caldav.save_owner_event(conn, sealer, rid=row["id"], **kw)
        except (caldav.CalDAVForbiddenError, caldav.InvalidICSError, caldav.CalDAVConflictError) as exc:
            raise ScheduleWriteError(str(exc)) from exc
        return f"日程里「{b.get('summary')}」改回原样了"
    if row["status"] != "cancelled":   # 撤「删」
        raise ScheduleWriteError("这件日程已经又在日程里了")
    try:
        if row["sync_state"] in ("pending_delete", "local_only"):
            await caldav.save_owner_event(conn, sealer, rid=row["id"], **kw)      # 远端还没删 / 从没推过：原地恢复
        elif row["sync_state"] == "synced":
            await caldav.save_owner_event(conn, sealer, source_kind="local", **kw)   # 远端已经删了：照原样新建一条
        else:
            raise ScheduleWriteError("这件日程的删除还没同步完，稍后再撤")
    except (caldav.CalDAVForbiddenError, caldav.InvalidICSError, caldav.CalDAVConflictError) as exc:
        raise ScheduleWriteError(str(exc)) from exc
    return f"日程里「{b.get('summary')}」恢复了"


async def agenda(conn: asyncpg.Connection, sealer: Sealer, on: date, days: int = 1, tz: str = "Asia/Tokyo") -> list[dict[str, Any]]:
    """某天起 days 天的日程（本地时区，含 RFC 5545 raw_ics 周期展开），按开始时间。"""
    z = ZoneInfo(tz)
    lo = datetime.combine(on, datetime.min.time(), z)
    hi = lo + timedelta(days=max(1, min(days, 60)))
    rows = await conn.fetch(
        """SELECT * FROM calendar_events WHERE status <> 'cancelled' AND start_at < $2
             AND (end_at > $1 OR (end_at IS NULL AND start_at >= $1) OR raw_ics <> '')
             ORDER BY all_day DESC, start_at""",
        lo, hi,
    )
    expanded = ics_recurrence.expand_calendar_rows_in_window(rows, sealer, lo, hi, tz_name=tz, all_day_first=True)
    return [_row(r, sealer, z) for r in expanded]


async def window_coverage(conn: asyncpg.Connection, lo: datetime, hi: datetime) -> str:
    accounts = await google_oauth.list_calendar_credentials(conn)
    if not accounts or not any(has_scope(a["scope"]) for a in accounts):
        return "unconfigured"
    sync_rows = await conn.fetch(
        """SELECT account,
                  (last_error='' AND covered_from <= $1 AND covered_until >= $2 AND last_sync >= $2) AS covered
           FROM calendar_sync WHERE account = ANY($3::text[])""",
        lo, hi, [a["email"] for a in accounts],
    )
    by_acct: dict[str, list[bool]] = {}
    for s in sync_rows:
        by_acct.setdefault(str(s["account"]), []).append(bool(s["covered"]))
    for a in accounts:
        if not has_scope(a["scope"]) or a["needs_reauth"]:
            return "unknown"
        covs = by_acct.get(a["email"])
        if not covs or not all(covs):
            return "unknown"
    return "covered"


async def pulse_source(conn: asyncpg.Connection, now_dt: datetime | None = None) -> str:
    """只传新鲜度，不把账号、授权信息或错误原文带到台面/对话。"""
    cover = await coverage(conn, now_dt=now_dt)
    if not cover["connected"]:
        return "unknown" if cover["accounts_with_calendar"] or cover["last_sync"] or cover["missing_accounts"] else "unconfigured"
    return "stale" if cover["stale"] or cover["missing_accounts"] else "current"


async def coverage(conn: asyncpg.Connection, stale_hours: int = 6, *, now_dt: datetime | None = None) -> dict[str, Any]:
    """日历数据靠不靠得住：有没有哪个账号授权了日历、同步过没有、最后一次同步多久前。空日程要靠这个分清「没安排」和「不知道」。"""
    accounts = await google_oauth.list_calendar_credentials(conn)
    scoped = sum(1 for a in accounts if has_scope(a["scope"]) and not a["needs_reauth"])
    writable = sum(1 for a in accounts if has_write_scope(a["scope"]) and not a["needs_reauth"])
    missing_accounts = [a["email"] for a in accounts if not has_scope(a["scope"]) or a["needs_reauth"]]
    readonly_accounts = [
        a["email"] for a in accounts
        if has_scope(a["scope"]) and not has_write_scope(a["scope"]) and not a["needs_reauth"]
    ]
    # 一个账号的新记录不能覆盖另一个日历的断连、首次同步或旧快照。
    last, incomplete = await conn.fetchrow(
        """SELECT max(last_sync) FILTER (WHERE calendar_id <> '_'),
                  bool_or(calendar_id IS NULL OR last_error <> '' OR
                          (calendar_id <> '_' AND (last_sync IS NULL OR last_sync < $1)))
           FROM unnest($2::text[]) AS active(email) LEFT JOIN calendar_sync ON account=active.email""",
        (now_dt or datetime.now(timezone.utc)) - timedelta(hours=stale_hours),
        [a["email"] for a in accounts if a["email"] not in missing_accounts])
    connected = bool(scoped and last)
    stale = bool(connected and incomplete)
    return {
        "connected": connected,
        "writable": bool(writable),
        "accounts_with_calendar": scoped,
        "accounts_with_write": writable,
        "readonly_accounts": readonly_accounts,
        "last_sync": last.isoformat() if last else None,
        "stale": stale,
        "missing_accounts": missing_accounts,
        "reauth_path": "/#/settings?tab=mail",
        "reauth_guide": (
            "到「设置 > 邮件与日历」重新连接 Gmail 账号并勾选 Google 日历权限（/#/settings?tab=mail）"
            if missing_accounts
            else ""
        ),
    }


async def status(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, Any]:
    accounts = await google_oauth.list_calendar_credentials(conn)
    cals = await conn.fetch("SELECT * FROM calendar_sync WHERE calendar_id <> '_' ORDER BY account, calendar_id")
    errors = {r["account"]: r["last_error"] for r in await conn.fetch("SELECT account, last_error FROM calendar_sync WHERE last_error <> ''")}
    return {
        "accounts": [
            {
                "email": a["email"],
                "calendar": has_scope(a["scope"]),
                "calendar_write": has_write_scope(a["scope"]),
                "needs_reauth": a["needs_reauth"],
                "error": errors.get(a["email"], ""),
            }
            for a in accounts
        ],
        "calendars": [
            {
                "account": c["account"],
                "id": c["calendar_id"],
                "summary": sealer.open(c["summary"]) if c["summary"] else "",
                "last_sync": c["last_sync"].isoformat() if c["last_sync"] else None,
                "events": c["events_seen"],
            }
            for c in cals
        ],
        "upcoming": await conn.fetchval("SELECT count(*) FROM calendar_events WHERE status <> 'cancelled' AND start_at > now()"),
    }


async def check_ics_conflicts(
    conn: asyncpg.Connection,
    sealer: Sealer,
    invite: dict[str, Any],
) -> list[dict[str, Any]]:
    """对照箱庭 calendar_events（按 uid/event_id 排除自身）检查邮件 .ics 邀请的时间冲突。"""
    st = datetime.fromisoformat(invite["start_at"].replace("Z", "+00:00"))
    ed = datetime.fromisoformat(invite["end_at"].replace("Z", "+00:00"))
    ev_uid = (invite.get("uid") or "").strip()
    rows = await conn.fetch(
        """SELECT id, uid, event_id, summary, start_at, end_at, all_day, source_kind, series_id, raw_ics, status
           FROM calendar_events
           WHERE status <> 'cancelled'
             AND start_at < $2
             AND ((NOT all_day AND end_at > $1) OR raw_ics <> '')
           ORDER BY start_at ASC""",
        st, ed,
    )
    expanded = ics_recurrence.expand_calendar_rows_in_window(
        rows, sealer, st, ed, tz_name="Asia/Tokyo", exclude_all_day=True,
    )
    conflicts: list[dict[str, Any]] = []
    for r in expanded:
        if ev_uid and (
            str(r["uid"] or "").strip() == ev_uid
            or str(r["event_id"] or "").strip() == ev_uid
            or str(r["id"]).endswith("/" + ev_uid)
        ):
            continue
        conflicts.append({
            "id": r["id"],
            "summary": r.get("_plain_summary") or (sealer.open(r["summary"]) if r["summary"] else "已有日程"),
            "start_at": r["start_at"].isoformat() if r["start_at"] else "",
            "end_at": r["end_at"].isoformat() if r["end_at"] else "",
        })
    return conflicts[:5]


async def upsert_mail_ics_invite(
    conn: asyncpg.Connection,
    sealer: Sealer,
    acct_email: str,
    msg_id: str,
    invite: dict[str, Any],
    raw_ics_plain: str,
    status: str,
) -> dict[str, Any]:
    """按 uid 去重将邮件 .ics 会议邀请写入/更新到箱庭 calendar_events（Google 重复日程只读则跳过写回）。"""
    sealed_raw_ics = sealer.seal(raw_ics_plain) if raw_ics_plain else ""
    ev_uid = (invite.get("uid") or f"mail-{msg_id}")[:120]
    ev_id = f"{acct_email}/{MAIL_INVITE_CALENDAR}/{ev_uid}"
    cal_status = {"accept": "confirmed", "tentative": "tentative", "decline": "cancelled"}[status]
    st = datetime.fromisoformat(invite["start_at"].replace("Z", "+00:00"))
    ed = datetime.fromisoformat(invite["end_at"].replace("Z", "+00:00"))
    calendar_updated = True
    calendar_note = ""
    async with conn.transaction():
        existing = await conn.fetchrow(
            """SELECT * FROM calendar_events
               WHERE uid=$1 OR event_id=$1 OR id=$2
               ORDER BY (id=$2) DESC
               LIMIT 1
               FOR UPDATE""",
            ev_uid, ev_id,
        )
        if existing is not None:
            ev_id = existing["id"]
            reason = readonly_reason(existing, sealer)
            if reason:
                calendar_updated = False
                calendar_note = reason
            else:
                await conn.execute(
                    """UPDATE calendar_events
                       SET status=$2, summary=$3, location=$4, description=$5, attendees=$6,
                           start_at=$7, end_at=$8, all_day=$9, html_link=$10,
                           uid=CASE WHEN uid='' THEN $11 ELSE uid END,
                           raw_ics=CASE WHEN $12 <> '' THEN $12 ELSE raw_ics END,
                           seq=nextval('calendar_events_seq'),
                           etag=md5($1 || ':' || $2 || ':' || extract(epoch from now())::text),
                           updated_at=now()
                       WHERE id=$1""",
                    ev_id, cal_status,
                    sealer.seal(invite["title"]), sealer.seal(invite["location"]), sealer.seal(invite["description"]),
                    sealer.seal(json.dumps(invite.get("attendees") or [], ensure_ascii=False)),
                    st, ed, bool(invite.get("all_day")), invite.get("meeting_link") or "", ev_uid, sealed_raw_ics,
                )
        else:
            await conn.execute(
                """INSERT INTO calendar_events(id, account, calendar_id, event_id, uid, source_kind, sync_state, etag,
                                               status, summary, location, description, attendees, organizer_self,
                                               start_at, end_at, all_day, html_link, raw_ics, updated_at)
                   VALUES ($1, $2, $3, $4, $4, 'local', 'local_only', md5($1 || ':' || $5 || ':' || extract(epoch from now())::text),
                           $5, $6, $7, $8, $9, false, $10, $11, $12, $13, $14, now())""",
                ev_id, acct_email, MAIL_INVITE_CALENDAR, ev_uid, cal_status,
                sealer.seal(invite["title"]), sealer.seal(invite["location"]), sealer.seal(invite["description"]),
                sealer.seal(json.dumps(invite.get("attendees") or [], ensure_ascii=False)),
                st, ed, bool(invite.get("all_day")), invite.get("meeting_link") or "", sealed_raw_ics,
            )
    return {
        "calendar_event_id": ev_id,
        "calendar_updated": calendar_updated,
        "calendar_note": calendar_note,
    }


def register_mail_calendar_hooks() -> None:
    domain_registry.register_mail_calendar_hooks(
        domain_registry.MailCalendarHooks(
            check_ics_conflicts_fn=check_ics_conflicts,
            upsert_mail_ics_invite_fn=upsert_mail_ics_invite,
        )
    )


def unregister_mail_calendar_hooks() -> None:
    domain_registry.unregister_mail_calendar_hooks()


register_mail_calendar_hooks()
