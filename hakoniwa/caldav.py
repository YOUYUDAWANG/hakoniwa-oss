"""箱庭内建 CalDAV 双向同步服务（RFC 4791 + RFC 5545，2026-11-14）：
让 iPhone / iPad / Mac 系统原生「日历」App（以及 Fantastical、Thunderbird、DAVx⁵ 等标准客户端）
无需第三方中转，直接与箱庭 `calendar_events` 实时双向读写，并与 Google 日历无缝互通。

安全设计：
- 使用独立签发的专用 CalDAV 密码（`hkcal_...`，封存于 `settings` 表 `calendar.caldav_token`），不暴露主人主密钥。
- 所有敏感文本（标题、地点、备注、原始 `.ics` 扩展字段）一律经 `Sealer` 加密落库。
- 完整支持 `/.well-known/caldav` 发现、`PROPFIND`、`REPORT`（`calendar-multiget` / `calendar-query` / `sync-collection`）、
  `PUT`（含 `If-Match` / `If-None-Match` 并发锁）、`DELETE`、`PROPPATCH`、`MKCALENDAR`。
"""

from __future__ import annotations

import base64
import binascii
import hmac
import logging
import secrets
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, unquote
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

import asyncpg
import httpx
from starlette.requests import Request
from starlette.responses import Response

from . import gcal, ics_recurrence, viewer
from .config import Settings
from .seal import Sealer

log = logging.getLogger("hakoniwa.caldav")


def _open(sealer: Sealer, sealed: str, default: str, *, what: str = "", row_id: Any = None) -> str:
    """解密一个封存字段；Sealer 未就绪或密文损坏时返回 `default` 并记一条日志，不让一次读写变成 500。"""
    if not sealed:
        return default
    try:
        return str(sealer.open(sealed) or default)
    except Exception as exc:  # noqa: BLE001
        log.warning("%s解密失败，按默认值处理 id=%s: %s", what, row_id, exc)
        return default


def _patch_tz_name(start_at: datetime) -> str:
    """解析 / 补丁 raw_ics 时用的默认时区：跟随库里的会话时区，取不到就用东京。"""
    return getattr(start_at.tzinfo, "key", None) or "Asia/Tokyo"

METHODS = ["OPTIONS", "GET", "HEAD", "PUT", "DELETE", "PROPFIND", "PROPPATCH", "REPORT", "MKCALENDAR"]
SETTINGS_TOKEN_KEY = "calendar.caldav_token"
BASE_PREFIX = "/dav/calendar"
PRINCIPAL_HREF = "/dav/calendar/principal/"
HOME_HREF = "/dav/calendar/calendars/"
DEFAULT_CAL_HREF = "/dav/calendar/calendars/default/"
SYNC_TOKEN_PREFIX = "http://hakoniwa.local/ns/sync/"
MAX_ICS_BYTES = 256 * 1024

NS_DAV = "DAV:"
NS_CALDAV = "urn:ietf:params:xml:ns:caldav"
NS_CS = "http://calendarserver.org/ns/"
NS_ICAL = "http://apple.com/ns/ical/"

TOKYO_VTIMEZONE = ics_recurrence.TOKYO_VTIMEZONE


class CalDAVConflictError(Exception):
    """ETag 并发校验未通过（412 Precondition Failed）。"""


class CalDAVForbiddenError(Exception):
    """只读来源：他人组织的谷歌邀请，或还不能安全写回的谷歌重复日程。"""


class InvalidICSError(ValueError):
    """无法解析的 iCalendar 载荷（400 Bad Request）。"""


def _dav_headers() -> dict[str, str]:
    return {
        "DAV": "1, 2, 3, calendar-access",
        "Allow": ", ".join(METHODS),
    }


def _unauth_response() -> Response:
    return Response(
        status_code=401,
        headers={**_dav_headers(), "WWW-Authenticate": 'Basic realm="Hakoniwa CalDAV", charset="UTF-8"'},
    )


async def token_status(conn: asyncpg.Connection, sealer: Sealer, settings: Settings) -> dict[str, Any]:
    raw = await conn.fetchval("SELECT value FROM settings WHERE key = $1", SETTINGS_TOKEN_KEY)
    token = sealer.open(raw) if raw else ""
    masked = f"{token[:9]}…{token[-4:]}" if len(token) > 14 else ""
    origin = settings.origin.rstrip("/")
    host = origin.split("://", 1)[-1]
    return {
        "enabled": True,
        "token_ready": bool(token),
        "token_masked": masked,
        "server_host": host,
        "server_url": f"{origin}{BASE_PREFIX}/",
        "principal_url": f"{origin}{PRINCIPAL_HREF}",
        "calendar_url": f"{origin}{DEFAULT_CAL_HREF}",
        "username": "owner",
    }


async def ensure_or_rotate_token(
    conn: asyncpg.Connection,
    sealer: Sealer,
    who: str,
    *,
    rotate: bool = False,
) -> str:
    if not rotate:
        raw = await conn.fetchval("SELECT value FROM settings WHERE key = $1", SETTINGS_TOKEN_KEY)
        if raw:
            existing = sealer.open(raw)
            if existing:
                return existing
    if not viewer.writes_allowed():
        return ""
    token = "hkcal_" + secrets.token_urlsafe(18)
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
           ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
        SETTINGS_TOKEN_KEY,
        sealer.seal(token),
        who,
    )
    return token


async def verify_caldav_auth(conn: asyncpg.Connection, sealer: Sealer, auth_header: str | None) -> bool:
    if not auth_header or not auth_header.lower().startswith("basic "):
        return False
    raw_setting = await conn.fetchval("SELECT value FROM settings WHERE key = $1", SETTINGS_TOKEN_KEY)
    if not raw_setting:
        return False
    expected = sealer.open(raw_setting)
    if not expected:
        return False
    try:
        decoded = base64.b64decode(auth_header[6:].strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return False
    username, sep, password = decoded.partition(":")
    if not sep or not username.strip():
        return False
    return hmac.compare_digest(password.strip(), expected)


# ============================================================================
# Shared Atomic Event CRUD (used by both Web UI and CalDAV)
# ============================================================================
async def save_owner_event(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    rid: str | None = None,
    uid: str | None = None,
    title: str,
    start_at: datetime,
    end_at: datetime | None,
    all_day: bool,
    location: str = "",
    description: str = "",
    raw_ics: str = "",
    source_kind: str = "local",
    sync_target: str = "auto",
    if_match: str | None = None,
    if_none_match_star: bool = False,
    http: httpx.AsyncClient | None = None,
    keep_row_fields: bool = False,
) -> tuple[asyncpg.Record, bool, str]:
    """原子保存主人创建或编辑的日程，并在可连接 Google 时即时同步（失败则入队重试）。
    返回 (最新数据库记录, 是否新建, 同步回执状态)。

    `raw_ics` 只含 RECURRENCE-ID 例外块而库里已有同一 UID 的重复主串时（CalDAV 客户端改期 / 取消单次），
    例外块被并进原主串，主规则原样保留；此时 `keep_row_fields` 为真则主行的标题、地点、备注、起止时间也不被这一次的字段覆盖。
    """
    clean_title = (title or "").strip()[:300] or "（无标题）"
    clean_loc = (location or "").strip()[:300]
    clean_desc = (description or "").strip()[: gcal.DESC_MAX]
    if end_at is not None and end_at <= start_at:
        end_at = start_at + (timedelta(days=1) if all_day else timedelta(hours=1))
    elif end_at is None and all_day:
        end_at = start_at + timedelta(days=1)

    async with conn.transaction():
        existing: asyncpg.Record | None = None
        if rid:
            existing = await conn.fetchrow("SELECT * FROM calendar_events WHERE id = $1 FOR UPDATE", rid)
        elif uid:
            uid_rows = await conn.fetch(
                """SELECT * FROM calendar_events
                   WHERE uid = $1 OR event_id = $1
                   ORDER BY (status <> 'cancelled') DESC, seq DESC
                   FOR UPDATE""",
                uid,
            )
            active_rows = [r for r in uid_rows if r["status"] != "cancelled"]
            if len(active_rows) > 1 and any((r["source_kind"] or "") == "gcal" for r in active_rows):
                raise CalDAVConflictError("同一 UID 有多条日程，请先在日历里核对")
            existing = uid_rows[0] if uid_rows else None

        if existing is not None:
            reason = gcal.readonly_reason(existing, sealer)
            if reason:
                raise CalDAVForbiddenError(reason)
            if existing["raw_ics"]:
                _, raw_err = gcal.recurrence_plaintext(existing, sealer)
                if raw_err:
                    raise CalDAVForbiddenError("这条日程的重复数据读不出来，不能改删（数据损坏，不是网络问题）")

        active_existing = existing is not None and existing["status"] != "cancelled"
        if if_none_match_star and active_existing:
            raise CalDAVConflictError("目标日程已存在（If-None-Match: *）")
        if if_match is not None:
            want = if_match.strip().strip('"')
            if not active_existing or existing["etag"] != want:
                raise CalDAVConflictError("日程已被其他设备修改（ETag 不匹配）")

        seq = await gcal._next_seq(conn)
        final_uid = ((uid or existing["uid"] or existing["event_id"])[:200]) if existing is not None else ""

        # 主行字段：合并单次例外时沿用库里这一行的，不被这一次的改期字段污染。
        if keep_row_fields and existing is not None:
            clean_title = _open(sealer, existing["summary"], clean_title, what="标题", row_id=existing["id"])
            clean_loc = _open(sealer, existing["location"], "", what="地点", row_id=existing["id"])
            clean_desc = _open(sealer, existing["description"], "", what="备注", row_id=existing["id"])
            start_at, end_at, all_day = existing["start_at"], existing["end_at"], bool(existing["all_day"])

        merge_into_series = False
        merged = ""
        patched = ""
        if raw_ics:
            sealed_ics = sealer.seal(raw_ics)
            try:
                merge_into_series = not ics_recurrence.parse_ics_resource(raw_ics, tz_name=_patch_tz_name(start_at)).has_master
            except ValueError:
                merge_into_series = False
            if merge_into_series and existing is not None and existing["raw_ics"]:
                old_ics, _ = gcal.recurrence_plaintext(existing, sealer)
                # 传来的只是例外块：并进库里的重复主串，绝不把整串重复规则洗成单次事件。
                if old_ics and ics_recurrence.ics_has_recurrence(old_ics):
                    try:
                        merged = ics_recurrence.merge_ics_put(old_ics, raw_ics, tz_name=_patch_tz_name(start_at))
                    except ValueError as exc:
                        raise InvalidICSError(str(exc)) from exc
                else:
                    merged = ""
                if merged:
                    sealed_ics = sealer.seal(merged)
                else:
                    # 库里没有可合并的主串（例如旧串没有 RRULE）：按普通单次资源保存。
                    merge_into_series = False
            elif merge_into_series:
                # 库里还没有主串时收到纯例外块（例如客户端先新建了一条单例外），按普通单次保存，不崩溃。
                merge_into_series = False
        elif existing is not None and source_kind != "caldav" and existing["raw_ics"]:
            old_ics, _ = gcal.recurrence_plaintext(existing, sealer)
            if old_ics:
                try:
                    patched = ics_recurrence.patch_ics_master(
                        old_ics,
                        title=clean_title,
                        location=clean_loc,
                        description=clean_desc,
                        start_at=start_at,
                        end_at=end_at,
                        all_day=all_day,
                        status="confirmed",
                        uid=final_uid,
                        tz_name=_patch_tz_name(start_at),
                    )
                except ValueError as exc:
                    raise InvalidICSError(str(exc)) from exc
            sealed_ics = sealer.seal(patched) if patched else existing["raw_ics"]
        else:
            sealed_ics = ""

        # 推到 Google 的载荷只有单次的起止时间，带不上重复规则。含重复规则的资源如果照推，Google 上只剩主实例那一场，
        # 两边从此分叉；所以这类行只留在本地（已经对应 Google 远端事件的行除外，由推送入口另行拦住）。
        effective_ics = merged if merge_into_series else (raw_ics or patched)
        keeps_rule_local = bool(effective_ics) and ics_recurrence.ics_has_recurrence(effective_ics)

        if existing is not None:
            cur_id = existing["id"]
            is_remote_gcal = "@" in (existing["account"] or "") and existing["calendar_id"] not in ("", gcal.LOCAL_CALENDAR, gcal.CALDAV_CALENDAR)
            next_sync = "local_only" if (sync_target == "local" and not is_remote_gcal) or (keeps_rule_local and not is_remote_gcal) else "pending_push"
            etag = gcal.make_etag(cur_id, "confirmed", seq)
            row = await conn.fetchrow(
                """UPDATE calendar_events
                   SET status='confirmed',
                       summary=$2,
                       location=$3,
                       description=$4,
                       start_at=$5,
                       end_at=$6,
                       all_day=$7,
                       uid=$8,
                       etag=$9,
                       sync_state=$10,
                       raw_ics=$11,
                       seq=$12,
                       updated_at=now()
                   WHERE id=$1
                   RETURNING *""",
                cur_id,
                sealer.seal(clean_title),
                sealer.seal(clean_loc) if clean_loc else "",
                sealer.seal(clean_desc) if clean_desc else "",
                start_at,
                end_at,
                all_day,
                final_uid,
                etag,
                next_sync,
                sealed_ics,
                seq,
            )
            created = not active_existing
        else:
            eid = uuid.uuid4().hex
            acct = gcal.CALDAV_ACCOUNT if source_kind == "caldav" else gcal.LOCAL_ACCOUNT
            cal_id = gcal.CALDAV_CALENDAR if source_kind == "caldav" else gcal.LOCAL_CALENDAR
            cur_id = f"{acct}/{cal_id}/{eid}"
            final_uid = (uid or f"hk-{eid}@hakoniwa")[:200]
            next_sync = "local_only" if sync_target == "local" or keeps_rule_local else "pending_push"
            etag = gcal.make_etag(cur_id, "confirmed", seq)
            row = await conn.fetchrow(
                """INSERT INTO calendar_events(
                     id, account, calendar_id, event_id, status, summary, location, description, attendees,
                     organizer_self, start_at, end_at, all_day, html_link, uid, etag, sync_state, source_kind, raw_ics, seq
                   )
                   VALUES ($1, $2, $3, $4, 'confirmed', $5, $6, $7, '', true, $8, $9, $10, '', $11, $12, $13, $14, $15, $16)
                   RETURNING *""",
                cur_id,
                acct,
                cal_id,
                eid,
                sealer.seal(clean_title),
                sealer.seal(clean_loc) if clean_loc else "",
                sealer.seal(clean_desc) if clean_desc else "",
                start_at,
                end_at,
                all_day,
                final_uid,
                etag,
                next_sync,
                source_kind,
                sealed_ics,
                seq,
            )
            created = True

    flush_note = "local"
    if row["sync_state"] == "pending_push" and http is not None:
        flush_note = await gcal.try_flush_single(conn, sealer, http, row["id"])
        refreshed = await conn.fetchrow(
            "SELECT * FROM calendar_events WHERE id = $1 OR uid = $2 ORDER BY seq DESC LIMIT 1",
            row["id"],
            row["uid"],
        )
        if refreshed is not None:
            row = refreshed
    return row, created, flush_note


async def delete_owner_event(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    rid: str | None = None,
    uid: str | None = None,
    if_match: str | None = None,
    http: httpx.AsyncClient | None = None,
) -> tuple[bool, str]:
    """原子取消/删除一条日程，并在关联了 Google 日历时同步删除远端事件。"""
    async with conn.transaction():
        existing: asyncpg.Record | None = None
        if rid:
            existing = await conn.fetchrow(
                "SELECT * FROM calendar_events WHERE id = $1 AND status <> 'cancelled' FOR UPDATE",
                rid,
            )
        elif uid:
            uid_rows = await conn.fetch(
                """SELECT * FROM calendar_events
                   WHERE (uid = $1 OR event_id = $1) AND status <> 'cancelled'
                   ORDER BY seq DESC
                   FOR UPDATE""",
                uid,
            )
            if len(uid_rows) > 1 and any((r["source_kind"] or "") == "gcal" for r in uid_rows):
                raise CalDAVConflictError("同一 UID 有多条日程，请先在日历里核对")
            existing = uid_rows[0] if uid_rows else None
        if existing is None:
            return False, "not_found"
        reason = gcal.readonly_reason(existing, sealer)
        if reason:
            raise CalDAVForbiddenError(reason)
        if existing["raw_ics"]:
            _, raw_err = gcal.recurrence_plaintext(existing, sealer)
            if raw_err:
                raise CalDAVForbiddenError("这条日程的重复数据读不出来，不能改删（数据损坏，不是网络问题）")
        if if_match is not None:
            want = if_match.strip().strip('"')
            if want and want != "*" and existing["etag"] != want:
                raise CalDAVConflictError("日程已被其他设备修改（ETag 不匹配）")

        seq = await gcal._next_seq(conn)
        is_remote_gcal = "@" in (existing["account"] or "") and existing["calendar_id"] not in ("", gcal.LOCAL_CALENDAR, gcal.CALDAV_CALENDAR)
        next_sync = "pending_delete" if is_remote_gcal else "local_only"
        etag = gcal.make_etag(existing["id"], "cancelled", seq)
        await conn.execute(
            """UPDATE calendar_events
               SET status='cancelled', sync_state=$2, seq=$3, etag=$4, raw_ics='', updated_at=now()
               WHERE id=$1""",
            existing["id"],
            next_sync,
            seq,
            etag,
        )
        target_id = existing["id"]

    flush_note = "local"
    if next_sync == "pending_delete" and http is not None:
        flush_note = await gcal.try_flush_single(conn, sealer, http, target_id)
    return True, flush_note


# ============================================================================
# RFC 5545 iCalendar (.ics) Parsing & Lossless Serialization (via ics_recurrence)
# ============================================================================
def parse_ics_vevent(raw_ics: str, tz_name: str = "Asia/Tokyo") -> dict[str, Any]:
    try:
        res = ics_recurrence.parse_ics_resource(raw_ics, tz_name=tz_name)
    except ValueError as exc:
        raise InvalidICSError(str(exc)) from exc
    m = res.master
    z = ZoneInfo(tz_name)
    start_at = m.start_at.astimezone(z) if m.start_is_utc else m.start_at
    end_at = m.end_at.astimezone(z) if m.start_is_utc else m.end_at
    return {
        "uid": res.uid or m.uid,
        "title": m.title or "（无标题）",
        "location": m.location,
        "description": m.description,
        "start_at": start_at,
        "end_at": end_at,
        "all_day": m.all_day,
        "status": m.status,
        "has_master": res.has_master,
    }


def _event_uid(r: asyncpg.Record) -> str:
    u = r["uid"] if "uid" in r and r["uid"] else ""
    return u or r["event_id"] or r["id"]


def _href_for_row(r: asyncpg.Record) -> str:
    slug = quote(_event_uid(r), safe="@._+-")
    return f"{DEFAULT_CAL_HREF}{slug}.ics"


def _uid_from_href_path(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    if name.lower().endswith(".ics"):
        name = name[:-4]
    return unquote(name).strip()


def render_event_ics(r: asyncpg.Record, sealer: Sealer, tz_name: str = "Asia/Tokyo") -> str:
    z = ZoneInfo(tz_name)
    uid = _event_uid(r)
    row_id = r["id"] if "id" in r else None
    summary = _open(sealer, r["summary"], "（无标题）", what="标题", row_id=row_id)
    location = _open(sealer, r["location"], "", what="地点", row_id=row_id)
    description = _open(sealer, r["description"], "", what="备注", row_id=row_id)
    updated = (r["updated_at"] or datetime.now(timezone.utc)).astimezone(timezone.utc)
    created = (r["created_at"] or updated).astimezone(timezone.utc)
    start_at: datetime = r["start_at"] or datetime.now(z)
    end_at: datetime | None = r["end_at"]
    all_day = bool(r["all_day"])
    status = r["status"] or "confirmed"
    html_link = r["html_link"] or ""

    sealed_raw = r["raw_ics"] if "raw_ics" in r and r["raw_ics"] else ""
    if sealed_raw:
        try:
            old_ics = _open(sealer, sealed_raw, "", what="raw_ics", row_id=row_id)
            if old_ics:
                # 原资源是什么时区写法就保持什么写法（America/New_York 不会被库里按会话时区读出的 start_at 改写成东京）。
                return ics_recurrence.patch_ics_master(
                    old_ics,
                    uid=uid,
                    title=summary,
                    location=location,
                    description=description,
                    start_at=start_at,
                    end_at=end_at,
                    all_day=all_day,
                    status=status,
                    html_link=html_link or None,
                    tz_name=tz_name,
                    now_utc=updated,
                )
        except Exception as exc:  # noqa: BLE001 —— Sealer 未就绪、密文损坏或坏 ICS：退回按行字段渲染，不让一次 GET 变成 500
            log.warning("raw_ics 修补失败，按行字段渲染 id=%s: %s", r["id"] if "id" in r else "", exc)

    return ics_recurrence.render_basic_event_ics(
        uid=uid,
        title=summary,
        start_at=start_at,
        end_at=end_at,
        all_day=all_day,
        location=location,
        description=description,
        status=status,
        html_link=html_link,
        tz_name=tz_name,
        created_at=created,
        updated_at=updated,
    )


# ============================================================================
# CalDAV XML Multi-Status Builders & Request Handlers
# ============================================================================
def _multistatus_xml(inner_responses: list[str], extra_tail: str = "") -> bytes:
    body = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<D:multistatus xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav" '
        'xmlns:CS="http://calendarserver.org/ns/" xmlns:ICAL="http://apple.com/ns/ical/">'
        + "".join(inner_responses)
        + extra_tail
        + "</D:multistatus>"
    )
    return body.encode("utf-8")


def _privilege_xml() -> str:
    return (
        "<D:current-user-privilege-set>"
        "<D:privilege><D:all/></D:privilege>"
        "<D:privilege><D:read/></D:privilege>"
        "<D:privilege><D:write/></D:privilege>"
        "<D:privilege><D:write-content/></D:privilege>"
        "<D:privilege><D:write-properties/></D:privilege>"
        "<D:privilege><D:bind/></D:privilege>"
        "<D:privilege><D:unbind/></D:privilege>"
        "</D:current-user-privilege-set>"
    )


def _principal_response_xml(href: str) -> str:
    return (
        f"<D:response><D:href>{escape(href)}</D:href><D:propstat><D:prop>"
        "<D:resourcetype><D:collection/><D:principal/></D:resourcetype>"
        "<D:displayname>箱庭主人</D:displayname>"
        f"<D:current-user-principal><D:href>{PRINCIPAL_HREF}</D:href></D:current-user-principal>"
        f"<D:principal-URL><D:href>{PRINCIPAL_HREF}</D:href></D:principal-URL>"
        f"<C:calendar-home-set><D:href>{HOME_HREF}</D:href></C:calendar-home-set>"
        "<C:calendar-user-address-set><D:href>mailto:owner@hakoniwa.local</D:href></C:calendar-user-address-set>"
        + _privilege_xml()
        + "</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
    )


def _home_response_xml() -> str:
    return (
        f"<D:response><D:href>{HOME_HREF}</D:href><D:propstat><D:prop>"
        "<D:resourcetype><D:collection/></D:resourcetype>"
        "<D:displayname>箱庭日历集</D:displayname>"
        f"<D:current-user-principal><D:href>{PRINCIPAL_HREF}</D:href></D:current-user-principal>"
        + _privilege_xml()
        + "</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
    )


def _calendar_collection_xml(ctag: int) -> str:
    return (
        f"<D:response><D:href>{DEFAULT_CAL_HREF}</D:href><D:propstat><D:prop>"
        "<D:resourcetype><D:collection/><C:calendar/></D:resourcetype>"
        "<D:displayname>箱庭日历</D:displayname>"
        "<C:calendar-description>箱庭全景日程（与网页、虹夏、Google 日历双向同步）</C:calendar-description>"
        "<C:supported-calendar-component-set><C:comp name=\"VEVENT\"/></C:supported-calendar-component-set>"
        f"<CS:getctag>\"{ctag}\"</CS:getctag>"
        f"<D:sync-token>{SYNC_TOKEN_PREFIX}{ctag}</D:sync-token>"
        "<ICAL:calendar-color>#E59A4C</ICAL:calendar-color>"
        f"<D:current-user-principal><D:href>{PRINCIPAL_HREF}</D:href></D:current-user-principal>"
        + _privilege_xml()
        + "</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
    )


def _event_prop_xml(r: asyncpg.Record, sealer: Sealer, tz_name: str, *, include_data: bool) -> str:
    href = _href_for_row(r)
    etag = r["etag"] or gcal.make_etag(r["id"], r["status"], int(r["seq"] or 0))
    cal_data = ""
    if include_data:
        ics = render_event_ics(r, sealer, tz_name)
        cal_data = f"<C:calendar-data>{escape(ics)}</C:calendar-data>"
    return (
        f"<D:response><D:href>{escape(href)}</D:href><D:propstat><D:prop>"
        "<D:resourcetype/>"
        f"<D:getetag>\"{escape(etag)}\"</D:getetag>"
        "<D:getcontenttype>text/calendar; charset=utf-8; component=VEVENT</D:getcontenttype>"
        + cal_data
        + "</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
    )


def _not_found_xml(href: str) -> str:
    return (
        f"<D:response><D:href>{escape(href)}</D:href>"
        "<D:status>HTTP/1.1 404 Not Found</D:status></D:response>"
    )


async def _current_ctag(conn: asyncpg.Connection) -> int:
    val = await conn.fetchval("SELECT COALESCE(max(seq), 0) FROM calendar_events")
    return int(val or 0)


def _normalize_subpath(raw_path: str) -> str:
    p = raw_path
    if p.startswith(BASE_PREFIX):
        p = p[len(BASE_PREFIX):]
    return p.strip("/")


async def _find_active_by_uid(conn: asyncpg.Connection, uid: str) -> asyncpg.Record | None:
    if not uid:
        return None
    return await conn.fetchrow(
        """SELECT * FROM calendar_events
           WHERE (uid = $1 OR event_id = $1) AND status <> 'cancelled'
           ORDER BY seq DESC LIMIT 1""",
        uid,
    )


def _parse_report_xml(body: bytes, default_tz: ZoneInfo) -> dict[str, Any]:
    if not body.strip():
        return {"kind": "query", "include_data": True, "start": None, "end": None, "hrefs": [], "sync_seq": 0}
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise InvalidICSError("REPORT XML 语法错误") from exc

    local_tag = root.tag.split("}", 1)[-1]
    include_data = any(el.tag.split("}", 1)[-1] == "calendar-data" for el in root.iter())

    if local_tag == "calendar-multiget":
        hrefs = [(el.text or "").strip() for el in root.iter(f"{{{NS_DAV}}}href") if (el.text or "").strip()]
        return {"kind": "multiget", "include_data": True, "hrefs": hrefs}

    if local_tag == "sync-collection":
        tok_el = root.find(f"{{{NS_DAV}}}sync-token")
        tok = (tok_el.text or "").strip() if tok_el is not None else ""
        seq = 0
        if tok.startswith(SYNC_TOKEN_PREFIX):
            tail = tok[len(SYNC_TOKEN_PREFIX):].strip()
            if tail.isdigit():
                seq = int(tail)
        return {"kind": "sync", "include_data": include_data, "sync_seq": seq}

    # default: calendar-query
    start_dt: datetime | None = None
    end_dt: datetime | None = None
    for el in root.iter(f"{{{NS_CALDAV}}}time-range"):
        s_attr = el.attrib.get("start", "")
        e_attr = el.attrib.get("end", "")
        try:
            if s_attr:
                start_dt, _ = ics_recurrence.parse_ics_datetime(s_attr, {}, default_tz)
            if e_attr:
                end_dt, _ = ics_recurrence.parse_ics_datetime(e_attr, {}, default_tz)
        except ValueError as exc:
            raise InvalidICSError(str(exc)) from exc
        break
    return {"kind": "query", "include_data": include_data or True, "start": start_dt, "end": end_dt}


async def well_known_caldav(request: Request) -> Response:
    del request
    return Response(status_code=301, headers={**_dav_headers(), "Location": f"{BASE_PREFIX}/"})


async def handle_caldav(
    request: Request,
    *,
    pool: asyncpg.Pool,
    sealer: Sealer,
    http: httpx.AsyncClient | None,
    settings: Settings,
) -> Response:
    method = request.method.upper()
    if method == "OPTIONS":
        return Response(status_code=200, headers=_dav_headers())

    async with pool.acquire() as conn:
        if not await verify_caldav_auth(conn, sealer, request.headers.get("authorization")):
            return _unauth_response()

        sub = _normalize_subpath(request.url.path)
        depth = (request.headers.get("depth") or "1").strip().lower()
        tz_name = settings.timezone or "Asia/Tokyo"

        if method == "MKCALENDAR":
            return Response(status_code=201 if sub in ("calendars/default", "default") else 405, headers=_dav_headers())

        if method == "PROPPATCH":
            href = request.url.path if request.url.path.startswith("/") else f"{BASE_PREFIX}/{sub}"
            xml = _multistatus_xml([
                f"<D:response><D:href>{escape(href)}</D:href><D:propstat><D:prop/>"
                "<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
            ])
            return Response(content=xml, status_code=207, media_type="application/xml; charset=utf-8", headers=_dav_headers())

        if method == "PROPFIND":
            if sub in ("", "principal"):
                href = PRINCIPAL_HREF if sub == "principal" else f"{BASE_PREFIX}/"
                items = [_principal_response_xml(href)]
                if sub == "" and depth != "0":
                    items.append(_home_response_xml())
                return Response(content=_multistatus_xml(items), status_code=207, media_type="application/xml; charset=utf-8", headers=_dav_headers())

            if sub == "calendars":
                items = [_home_response_xml()]
                if depth != "0":
                    ctag = await _current_ctag(conn)
                    items.append(_calendar_collection_xml(ctag))
                return Response(content=_multistatus_xml(items), status_code=207, media_type="application/xml; charset=utf-8", headers=_dav_headers())

            if sub in ("calendars/default", "default"):
                ctag = await _current_ctag(conn)
                items = [_calendar_collection_xml(ctag)]
                if depth != "0":
                    rows = await conn.fetch(
                        "SELECT * FROM calendar_events WHERE status <> 'cancelled' ORDER BY start_at NULLS LAST, id"
                    )
                    for r in rows:
                        items.append(_event_prop_xml(r, sealer, tz_name, include_data=False))
                return Response(content=_multistatus_xml(items), status_code=207, media_type="application/xml; charset=utf-8", headers=_dav_headers())

            if sub.endswith(".ics"):
                uid = _uid_from_href_path(sub)
                row = await _find_active_by_uid(conn, uid)
                if row is None:
                    return Response(status_code=404, headers=_dav_headers())
                xml = _multistatus_xml([_event_prop_xml(row, sealer, tz_name, include_data=False)])
                return Response(content=xml, status_code=207, media_type="application/xml; charset=utf-8", headers=_dav_headers())

            return Response(status_code=404, headers=_dav_headers())

        if method == "REPORT":
            body = await request.body()
            try:
                spec = _parse_report_xml(body, ZoneInfo(tz_name))
            except InvalidICSError as exc:
                return Response(str(exc), status_code=400, headers=_dav_headers())

            if spec["kind"] == "multiget":
                items: list[str] = []
                for h in spec["hrefs"]:
                    uid = _uid_from_href_path(h)
                    row = await _find_active_by_uid(conn, uid)
                    if row is None:
                        items.append(_not_found_xml(h))
                    else:
                        items.append(_event_prop_xml(row, sealer, tz_name, include_data=True))
                return Response(content=_multistatus_xml(items), status_code=207, media_type="application/xml; charset=utf-8", headers=_dav_headers())

            if spec["kind"] == "sync":
                ctag = await _current_ctag(conn)
                since = int(spec["sync_seq"] or 0)
                if since <= 0:
                    rows = await conn.fetch("SELECT * FROM calendar_events WHERE status <> 'cancelled' ORDER BY seq")
                else:
                    rows = await conn.fetch("SELECT * FROM calendar_events WHERE seq > $1 ORDER BY seq", since)
                items = []
                for r in rows:
                    if r["status"] == "cancelled":
                        items.append(_not_found_xml(_href_for_row(r)))
                    else:
                        items.append(_event_prop_xml(r, sealer, tz_name, include_data=bool(spec["include_data"])))
                tail = f"<D:sync-token>{SYNC_TOKEN_PREFIX}{ctag}</D:sync-token>"
                return Response(content=_multistatus_xml(items, extra_tail=tail), status_code=207, media_type="application/xml; charset=utf-8", headers=_dav_headers())

            # calendar-query（兼容 raw_ics 周期日程时间窗匹配）
            lo, hi = spec["start"], spec["end"]
            if lo and hi:
                rows = await conn.fetch(
                    """SELECT * FROM calendar_events
                       WHERE status <> 'cancelled' AND start_at < $2
                         AND (end_at > $1 OR (end_at IS NULL AND start_at >= $1) OR raw_ics <> '')
                       ORDER BY start_at""",
                    lo, hi,
                )
                rows = [r for r in rows if ics_recurrence.row_matches_window(r, sealer, lo, hi, tz_name=tz_name)]
            elif lo:
                rows = await conn.fetch(
                    """SELECT * FROM calendar_events
                       WHERE status <> 'cancelled' AND (COALESCE(end_at, start_at) >= $1 OR raw_ics <> '')
                       ORDER BY start_at""",
                    lo,
                )
                rows = [r for r in rows if ics_recurrence.row_matches_window(r, sealer, lo, None, tz_name=tz_name)]
            else:
                rows = await conn.fetch("SELECT * FROM calendar_events WHERE status <> 'cancelled' ORDER BY start_at NULLS LAST")
            items = [_event_prop_xml(r, sealer, tz_name, include_data=bool(spec["include_data"])) for r in rows]
            return Response(content=_multistatus_xml(items), status_code=207, media_type="application/xml; charset=utf-8", headers=_dav_headers())

        if method in ("GET", "HEAD"):
            if not sub.endswith(".ics"):
                return Response(status_code=404, headers=_dav_headers())
            uid = _uid_from_href_path(sub)
            row = await _find_active_by_uid(conn, uid)
            if row is None:
                return Response(status_code=404, headers=_dav_headers())
            ics_bytes = render_event_ics(row, sealer, tz_name).encode("utf-8")
            etag = row["etag"] or gcal.make_etag(row["id"], row["status"], int(row["seq"] or 0))
            hdrs = {
                **_dav_headers(),
                "ETag": f'"{etag}"',
                "Content-Length": str(len(ics_bytes)),
            }
            return Response(
                content=b"" if method == "HEAD" else ics_bytes,
                status_code=200,
                media_type="text/calendar; charset=utf-8",
                headers=hdrs,
            )

        if method == "PUT":
            if not sub.endswith(".ics"):
                return Response(status_code=405, headers=_dav_headers())
            raw_bytes = await request.body()
            if len(raw_bytes) > MAX_ICS_BYTES:
                return Response(status_code=413, headers=_dav_headers())
            raw_text = raw_bytes.decode("utf-8", errors="replace")
            try:
                parsed = parse_ics_vevent(raw_text, tz_name)
            except InvalidICSError as exc:
                return Response(str(exc), status_code=400, headers=_dav_headers())

            path_uid = _uid_from_href_path(sub)
            uid = path_uid or parsed["uid"] or uuid.uuid4().hex
            if_match = request.headers.get("if-match")
            if_none_match = (request.headers.get("if-none-match") or "").strip() == "*"

            # 只提交了一个带 RECURRENCE-ID 的例外块（改期或取消单次）：这是对已有重复日程里某一场的修改，
            # 要并进库里的主串。只有整条资源都标成取消（没有例外块）才是删除整条日程。
            override_only = not parsed.get("has_master", True)
            if override_only and parsed["status"] == "cancelled" and await _find_active_by_uid(conn, uid) is None:
                # 取消一个本地并不存在的重复日程里的一场：没有可合并的主串，落库只会留下一条看不见的记录。按「已取消」回应即可。
                return Response(status_code=204, headers=_dav_headers())
            if parsed["status"] == "cancelled" and not override_only:
                try:
                    await delete_owner_event(conn, sealer, uid=uid, if_match=if_match, http=http)
                except CalDAVConflictError:
                    return Response(status_code=412, headers=_dav_headers())
                except CalDAVForbiddenError as exc:
                    return Response(str(exc), status_code=403, media_type="text/plain; charset=utf-8", headers=_dav_headers())
                return Response(status_code=204, headers=_dav_headers())

            try:
                saved_row, created, _ = await save_owner_event(
                    conn,
                    sealer,
                    uid=uid,
                    title=parsed["title"],
                    start_at=parsed["start_at"],
                    end_at=parsed["end_at"],
                    all_day=parsed["all_day"],
                    location=parsed["location"],
                    description=parsed["description"],
                    raw_ics=raw_text,
                    source_kind="caldav",
                    sync_target="auto",
                    if_match=if_match,
                    if_none_match_star=if_none_match,
                    http=http,
                    keep_row_fields=override_only,
                )
            except InvalidICSError as exc:
                return Response(str(exc), status_code=400, headers=_dav_headers())
            except CalDAVConflictError:
                return Response(status_code=412, headers=_dav_headers())
            except CalDAVForbiddenError as exc:
                return Response(str(exc), status_code=403, media_type="text/plain; charset=utf-8", headers=_dav_headers())

            return Response(
                status_code=201 if created else 204,
                headers={**_dav_headers(), "ETag": f'"{saved_row["etag"]}"'},
            )

        if method == "DELETE":
            if not sub.endswith(".ics"):
                return Response(status_code=405, headers=_dav_headers())
            uid = _uid_from_href_path(sub)
            try:
                removed, _ = await delete_owner_event(
                    conn,
                    sealer,
                    uid=uid,
                    if_match=request.headers.get("if-match"),
                    http=http,
                )
            except InvalidICSError as exc:
                return Response(str(exc), status_code=400, headers=_dav_headers())
            except CalDAVConflictError:
                return Response(status_code=412, headers=_dav_headers())
            except CalDAVForbiddenError as exc:
                return Response(str(exc), status_code=403, media_type="text/plain; charset=utf-8", headers=_dav_headers())
            return Response(status_code=204 if removed else 404, headers=_dav_headers())

        return Response(status_code=405, headers=_dav_headers())
