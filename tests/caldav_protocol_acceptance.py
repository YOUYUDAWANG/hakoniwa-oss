"""W7 · 真实 CalDAV 协议验收（第一层）：起一个一次性的箱庭服务端，用真正的 HTTP 走 Apple 日历的 CalDAV 流程。

只连一次性 PG 容器，只监听 127.0.0.1，不碰任何真实日历账户。协议顺序照 Apple 日历的实际做法：

  PROPFIND 发现 → PUT 建重复系列 → PUT 单场例外（改期）→ PUT 整个资源（整串改）→
  PUT 从某一场起改写（following 切分）→ PUT 例外块带 STATUS:CANCELLED（单场取消）→
  跨时区（Tokyo / New York / UTC）往返 → DELETE 整串。

每一步之后都用 REPORT calendar-query 把资源取回来，核对服务端真正交出去的 .ics。

用法：HAKONIWA_TEST_DATABASE_URL=... python tests/caldav_protocol_acceptance.py
"""

from __future__ import annotations

import asyncio
import base64
import os
import re
import socket
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DSN = os.environ["HAKONIWA_TEST_DATABASE_URL"]
PORT = int(os.environ.get("W7_CAL_PORT", "18890"))
ORIGIN = f"http://127.0.0.1:{PORT}"
DAV = f"{ORIGIN}/dav/calendar"
CAL = f"{DAV}/calendars/default/"
NS_DAV = "DAV:"
NS_CALDAV = "urn:ietf:params:xml:ns:caldav"

CHECKS: list[tuple[str, str, bool]] = []   # (编号, 说明了什么, 是否通过)


def check(label: str, ok: bool, detail: str = "") -> None:
    CHECKS.append((label, detail, bool(ok)))
    print(f"  [{'通过' if ok else '失败'}] {label}" + (f"  —— {detail}" if detail and not ok else ""), flush=True)


# ---------------------------------------------------------------------------
# 载荷：按 Apple 日历的写法构造（CRLF、IANA TZID、VTIMEZONE、展开行）
# ---------------------------------------------------------------------------
CRLF = "\r\n"


def tz_block(tzid: str) -> list[str]:
    """Apple 日历会随资源带上用到的 VTIMEZONE；这里给出与 IANA 一致的 STANDARD / DAYLIGHT 定义。"""
    if tzid == "Asia/Tokyo":
        return ["BEGIN:VTIMEZONE", f"TZID:{tzid}", "BEGIN:STANDARD", "DTSTART:19700101T000000",
                "TZOFFSETFROM:+0900", "TZOFFSETTO:+0900", "TZNAME:JST", "END:STANDARD", "END:VTIMEZONE"]
    if tzid == "America/New_York":
        return [
            "BEGIN:VTIMEZONE", f"TZID:{tzid}",
            "BEGIN:DAYLIGHT", "DTSTART:19700308T020000", "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU",
            "TZOFFSETFROM:-0500", "TZOFFSETTO:-0400", "TZNAME:EDT", "END:DAYLIGHT",
            "BEGIN:STANDARD", "DTSTART:19701101T020000", "RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU",
            "TZOFFSETFROM:-0400", "TZOFFSETTO:-0500", "TZNAME:EST", "END:STANDARD",
            "END:VTIMEZONE",
        ]
    if tzid == "UTC":
        return ["BEGIN:VTIMEZONE", "TZID:UTC", "BEGIN:STANDARD", "DTSTART:19700101T000000",
                "TZOFFSETFROM:+0000", "TZOFFSETTO:+0000", "TZNAME:UTC", "END:STANDARD", "END:VTIMEZONE"]
    raise ValueError(tzid)


def vevent(lines: list[str]) -> list[str]:
    return ["BEGIN:VEVENT", *lines, "END:VEVENT"]


def ical(*parts: list[str], tzids: tuple[str, ...] = ()) -> str:
    out = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Apple Inc.//macOS 15.1//EN", "CALSCALE:GREGORIAN"]
    for tz in tzids:
        out += tz_block(tz)
    for p in parts:
        out += p
    out.append("END:VCALENDAR")
    return CRLF.join(out) + CRLF


def prop(ics: str, name: str) -> list[str]:
    """取资源里顶层（主 VEVENT）的某个属性行，原样返回。"""
    out: list[str] = []
    depth = 0
    for ln in ics.replace("\r\n", "\n").split("\n"):
        u = ln.strip().upper()
        if u == "BEGIN:VEVENT":
            depth += 1
            continue
        if u == "END:VEVENT":
            depth -= 1
            continue
        if depth == 1 and u.startswith(name + ";") or (depth == 1 and u.startswith(name + ":")):
            out.append(ln.strip())
    return out


def blocks(ics: str) -> list[list[str]]:
    """按出现顺序返回每个 VEVENT 的属性行。"""
    out: list[list[str]] = []
    cur: list[str] | None = None
    for ln in ics.replace("\r\n", "\n").split("\n"):
        u = ln.strip().upper()
        if u == "BEGIN:VEVENT":
            cur = []
        elif u == "END:VEVENT":
            if cur is not None:
                out.append(cur)
            cur = None
        elif cur is not None and u and not u.startswith(("Begin:", "End:")):
            cur.append(ln.strip())
    return out


served: dict[str, list[str]] = {}   # {资源名: [服务端每次交出的 .ics 原文]}


class Dav:
    def __init__(self, token: str) -> None:
        self.h = {"Authorization": "Basic " + base64.b64encode(f"owner:{token}".encode()).decode()}

    def req(self, method: str, url: str, **kw: Any) -> httpx.Response:
        kw.setdefault("timeout", 30.0)
        return httpx.request(method, url, headers={**self.h, **kw.pop("headers", {})}, **kw)

    def report(self, body: str) -> dict[str, str]:
        """calendar-query：返回 {href: 日历数据}。"""
        r = self.req("REPORT", CAL, headers={"Depth": "1", "Content-Type": "application/xml"}, content=body)
        r.raise_for_status()
        root = ET.fromstring(r.text)
        out: dict[str, str] = {}
        for resp in root.findall(f"{{{NS_DAV}}}response"):
            href = (resp.findtext(f"{{{NS_DAV}}}href") or "").strip()
            data = resp.find(f".//{{{NS_CALDAV}}}calendar-data")
            if href and data is not None and data.text:
                name = href.rsplit("/", 1)[-1]
                out[name] = data.text
                served.setdefault(name, []).append(data.text)   # 留一份服务端真正交出去的字节
        return out

    def query(self, start: str, end: str) -> dict[str, str]:
        return self.report(
            '<?xml version="1.0" encoding="utf-8"?>'
            f'<C:calendar-query xmlns:D="DAV:" xmlns:C="{NS_CALDAV}"><D:prop><D:getetag/><C:calendar-data/></D:prop>'
            f'<C:filter><C:comp-filter name="VCALENDAR"><C:comp-filter name="VEVENT">'
            f'<C:time-range start="{start}" end="{end}"/>'
            "</C:comp-filter></C:comp-filter></C:filter></C:calendar-query>"
        )

    def multiget(self, *hrefs: str) -> dict[str, str]:
        hs = "".join(f"<D:href>{h}</D:href>" for h in hrefs)
        return self.report(
            '<?xml version="1.0" encoding="utf-8"?>'
            f'<D:calendar-multiget xmlns:D="DAV:" xmlns:C="{NS_CALDAV}"><D:prop><D:getetag/><C:calendar-data/></D:prop>{hs}</D:calendar-multiget>'
        )


def occurrences(ics: str, tz: str = "Asia/Tokyo") -> list[str]:
    """用引擎把服务端交回的资源展开，得到各场的本地开始时间（给断言用，也对应用户在日历上看到的）。"""
    from datetime import datetime  # noqa: PLC0415
    from zoneinfo import ZoneInfo  # noqa: PLC0415

    from hakoniwa import ics_recurrence  # noqa: PLC0415

    z = ZoneInfo(tz)
    res = ics_recurrence.parse_ics_resource(ics, tz_name=tz)
    lo = datetime(2026, 11, 1, tzinfo=z)
    hi = datetime(2027, 3, 1, tzinfo=z)
    occs = ics_recurrence.expand_resource_window(res, lo, hi, display_tz=z)
    return [f"{o.start_at:%m-%d %H:%M}|{o.title}|{'改期' if o.is_override else '原场'}" for o in occs]


# ---------------------------------------------------------------------------
# 服务端：建库 → 迁移 → 起进程 → 等 /health
# ---------------------------------------------------------------------------
async def prepare_db() -> None:
    import asyncpg  # noqa: PLC0415

    from hakoniwa import db  # noqa: PLC0415

    conn = await asyncpg.connect(DSN)
    try:
        await conn.execute("DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public;")
    finally:
        await conn.close()
    applied = await db.migrate(DSN)
    print(f"  已建库并迁移 {len(applied)} 份", flush=True)


def free_port() -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", PORT)) != 0


def start_server(seal_key: str) -> subprocess.Popen[bytes]:
    env = {
        **os.environ,
        "HAKONIWA_DATABASE_URL": DSN,
        "HAKONIWA_SEAL_KEY": seal_key,
        "HAKONIWA_HOST": "127.0.0.1",
        "HAKONIWA_PORT": str(PORT),
        "HAKONIWA_ORIGIN": ORIGIN,
        "HAKONIWA_ALLOWED_HOSTS": f"127.0.0.1:{PORT},localhost:{PORT}",
        "HAKONIWA_DEV_OWNER": "true",
        "HAKONIWA_OWNER_EMAILS": "owner@example.com",
        "HAKONIWA_NENRIN_URL": "",
        "HAKONIWA_TIMEZONE": "Asia/Tokyo",
        "HAKONIWA_MACHINES": "[]",
        # 这些目录在 Mac 上本来就不该被测试读到；全部指到不存在的位置，和 conftest 一致
        "HAKONIWA_GALLERY_CACHE_DIR": "/nonexistent/w7-gallery",
        "HAKONIWA_VOICE_MODEL_DIR": "/nonexistent/w7-voice-models",
        "HAKONIWA_BLOB_DIR": "/nonexistent/w7-blobs",
        "HAKONIWA_COVER_CACHE_DIR": "/nonexistent/w7-covers",
        "HAKONIWA_HERMES_BACKUP_DIR": "/nonexistent/w7-hermes",
        "HAKONIWA_ZLIB_BIN": "/nonexistent/w7-zlib",
        "HAKONIWA_ZLIB_HOME_DIR": "/nonexistent/w7-zlib-home",
        "HAKONIWA_BOOKS_DIR": "/nonexistent/w7-books",
        "HAKONIWA_BESZEL_DB": "/nonexistent/w7-beszel.db",
        "HAKONIWA_NAVIDROME_DB": "/nonexistent/w7-navidrome.db",
        "HAKONIWA_MUSIC_ONLINE_URL": "http://127.0.0.1:1",
        "HAKONIWA_MUSIC_ONLINE_KEY_FILE": "/nonexistent/w7-online.key",
        "HAKONIWA_EMBY_KEY_FILE": "/nonexistent/w7-emby.key",
    }
    log_path = Path(os.environ.get("W7_SERVER_LOG", "/tmp/w7-cal-server.log"))
    log = open(log_path, "wb")  # noqa: SIM115
    proc = subprocess.Popen(  # noqa: S603
        [sys.executable, "-m", "hakoniwa.server"], cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    deadline = time.time() + 60
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"服务端启动即退出（码 {proc.returncode}），日志：{log_path}")
        try:
            if httpx.get(f"{ORIGIN}/health", timeout=2.0).status_code == 200:
                return proc
        except httpx.HTTPError:
            pass
        time.sleep(0.4)
    proc.kill()
    raise RuntimeError(f"服务端 60 秒内没就绪，日志：{log_path}")


async def owner_token() -> tuple[str, str]:
    """以主人身份向临时服务端要 CalDAV 专用密码（走真实 HTTP）。"""
    h = {"Cf-Access-Authenticated-User-Email": "owner@example.com", "Origin": ORIGIN}
    async with httpx.AsyncClient(base_url=ORIGIN, headers=h, timeout=30.0) as c:
        r = await c.post("/api/space/calendar/caldav-token", json={"rotate": True})
        r.raise_for_status()
        return r.json()["token"], r.json()["calendar_url"]


async def web_events(day: str) -> list[dict[str, Any]]:
    """箱庭日历接口里某一天的日程（用来核对网页上看到的是不是同一回事）。"""
    h = {"Cf-Access-Authenticated-User-Email": "owner@example.com", "Origin": ORIGIN}
    async with httpx.AsyncClient(base_url=ORIGIN, headers=h, timeout=30.0) as c:
        r = await c.get("/api/space/calendar", params={"month": day[:7], "selected": day})
        r.raise_for_status()
        return r.json()["selected_detail"]["events"]


# ---------------------------------------------------------------------------
# 协议流程
# ---------------------------------------------------------------------------
def run_flow(dav: Dav, base: str) -> None:
    print("\n① 发现与集合属性", flush=True)
    r = dav.req("OPTIONS", DAV + "/")
    check("OPTIONS 声明 calendar-access", "calendar-access" in r.headers.get("dav", ""))
    r = dav.req("PROPFIND", DAV + "/", headers={"Depth": "0"}, content='<?xml version="1.0"?><D:propfind xmlns:D="DAV:"><D:prop><D:current-user-principal/></D:prop></D:propfind>')
    check("PROPFIND 根 → 207 并指向主人", r.status_code == 207 and "/dav/calendar/principal/" in r.text)
    r = dav.req("PROPFIND", CAL, headers={"Depth": "1"}, content='<?xml version="1.0"?><D:propfind xmlns:D="DAV:" xmlns:CS="http://calendarserver.org/ns/"><D:prop><D:resourcetype/><CS:getctag/><D:current-user-privilege-set/><D:getetag/></D:prop></D:propfind>')
    check("PROPFIND 日历集合 → 可写、带同步标记", r.status_code == 207 and "D:write" in r.text.replace("d:", "D:") and "getctag" in r.text)
    r = httpx.request("PROPFIND", DAV + "/", headers={"Depth": "0"})
    check("未带凭据 → 401 并质询 Basic", r.status_code == 401 and "Basic" in r.headers.get("www-authenticate", ""))

    print("\n② 建重复系列（每周三 19:00 东京，带 VTIMEZONE）", flush=True)
    series_uid = f"{base}-weekly@p01-imac.local"
    href = f"{CAL}{series_uid}.ics"
    master = ical(
        vevent(["UID:" + series_uid, "DTSTAMP:20261120T010000Z", "DTSTART;TZID=Asia/Tokyo:20261202T190000",
                "DTEND;TZID=Asia/Tokyo:20261202T203000", "SUMMARY:周三组会", "RRULE:FREQ=WEEKLY;COUNT=6",
                "BEGIN:VALARM", "TRIGGER:-PT15M", "ACTION:DISPLAY", "DESCRIPTION:提醒", "END:VALARM"]),
        tzids=("Asia/Tokyo",),
    )
    r = dav.req("PUT", href, headers={"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"}, content=master)
    check("PUT 新建 → 201", r.status_code == 201, f"实际 {r.status_code} {r.text[:120]}")
    etag = r.headers.get("etag", "")
    r = dav.req("PUT", href, headers={"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"}, content=master)
    check("同一地址再建 → 412（防覆盖）", r.status_code == 412, f"实际 {r.status_code}")
    r = dav.req("PUT", href, headers={"Content-Type": "text/calendar; charset=utf-8", "If-Match": '"stale"'}, content=master)
    check("过期标记更新 → 412", r.status_code == 412, f"实际 {r.status_code}")

    got = dav.query("20261201T000000Z", "20270201T000000Z").get(href.rsplit("/", 1)[-1], "")
    occ = occurrences(got)
    check("REPORT 取回并展开为 6 场（12-02 起，每周三）", occ == [f"12-{d:02d} 19:00|周三组会|原场" for d in (2, 9, 16, 23, 30)] + ["01-06 19:00|周三组会|原场"], str(occ))
    check("取回的资源保留 VTIMEZONE、VALARM 与 RRULE", "BEGIN:VTIMEZONE" in got and "BEGIN:VALARM" in got and "RRULE:FREQ=WEEKLY;COUNT=6" in got)
    check("取回的资源仍是东京时区写法", "DTSTART;TZID=Asia/Tokyo:20261202T190000" in got, str(prop(got, "DTSTART")))

    print("\n③ 单场改期（Apple 只提交带 RECURRENCE-ID 的例外块）", flush=True)
    exc_uid = f"{base}-weekly@p01-imac.local"
    override = ical(
        vevent(["UID:" + exc_uid, "DTSTAMP:20261121T010000Z", "RECURRENCE-ID;TZID=Asia/Tokyo:20261216T190000",
                "DTSTART;TZID=Asia/Tokyo:20261217T180000", "DTEND;TZID=Asia/Tokyo:20261217T193000", "SUMMARY:周三组会（改到周四）"]),
        tzids=("Asia/Tokyo",),
    )
    r = dav.req("PUT", href, headers={"Content-Type": "text/calendar; charset=utf-8", "If-Match": etag}, content=override)
    check("PUT 例外块 → 204", r.status_code == 204, f"实际 {r.status_code} {r.text[:120]}")
    etag = r.headers.get("etag", etag)
    got = dav.query("20261201T000000Z", "20270201T000000Z").get(href.rsplit("/", 1)[-1], "")
    occ = occurrences(got)
    want = ["12-02 19:00|周三组会|原场", "12-09 19:00|周三组会|原场", "12-17 18:00|周三组会（改到周四）|改期",
            "12-23 19:00|周三组会|原场", "12-30 19:00|周三组会|原场", "01-06 19:00|周三组会|原场"]
    check("12-16 那场挪到 12-17 18:00，其余 5 场不变", occ == want, str(occ))
    check("主事件仍是原规则（没被例外块洗成单场）", "RRULE:FREQ=WEEKLY;COUNT=6" in got and len(blocks(got)) == 2, f"VEVENT 数 {len(blocks(got))}")
    check("例外块带 RECURRENCE-ID 且时区写法不变", "RECURRENCE-ID;TZID=Asia/Tokyo:20261216T190000" in got)

    print("\n④ 整串修改（提交完整资源：主事件改名改时间，例外块原样带上）", flush=True)
    whole = ical(
        vevent(["UID:" + series_uid, "DTSTAMP:20261122T010000Z", "DTSTART;TZID=Asia/Tokyo:20261202T200000",
                "DTEND;TZID=Asia/Tokyo:20261202T213000", "SUMMARY:周三组会（整串改名）", "RRULE:FREQ=WEEKLY;COUNT=6"]),
        vevent(["UID:" + exc_uid, "DTSTAMP:20261121T010000Z", "RECURRENCE-ID;TZID=Asia/Tokyo:20261216T200000",
                "DTSTART;TZID=Asia/Tokyo:20261217T180000", "DTEND;TZID=Asia/Tokyo:20261217T193000", "SUMMARY:周三组会（改到周四）"]),
        tzids=("Asia/Tokyo",),
    )
    r = dav.req("PUT", href, headers={"Content-Type": "text/calendar; charset=utf-8", "If-Match": etag}, content=whole)
    check("PUT 完整资源 → 204", r.status_code == 204, f"实际 {r.status_code}")
    etag = r.headers.get("etag", etag)
    got = dav.query("20261201T000000Z", "20270201T000000Z").get(href.rsplit("/", 1)[-1], "")
    occ = occurrences(got)
    check("整串改为 20:00、标题更新，例外块保留", [o.split("|")[0] for o in occ[:1]] == ["12-02 20:00"] and "整串改名" in occ[0] and "12-17 18:00" in occ[2] and len(occ) == 6, str(occ))

    print("\n⑤ 从某一场起改写（Apple 的「此后的所有事件」= 把原串截断 + 新建一串）", flush=True)
    split_at = "20261223T200000"   # 原串的第 5 场
    old_part = ical(
        vevent(["UID:" + series_uid, "DTSTAMP:20261123T010000Z", "DTSTART;TZID=Asia/Tokyo:20261202T200000",
                "DTEND;TZID=Asia/Tokyo:20261202T213000", "SUMMARY:周三组会（整串改名）",
                "RRULE:FREQ=WEEKLY;UNTIL=20261216T150000Z"]),
        vevent(["UID:" + exc_uid, "DTSTAMP:20261121T010000Z", "RECURRENCE-ID;TZID=Asia/Tokyo:20261216T200000",
                "DTSTART;TZID=Asia/Tokyo:20261217T180000", "DTEND;TZID=Asia/Tokyo:20261217T193000", "SUMMARY:周三组会（改到周四）"]),
        tzids=("Asia/Tokyo",),
    )
    new_uid = f"{base}-weekly-tail@p01-imac.local"
    new_part = ical(
        vevent(["UID:" + new_uid, "DTSTAMP:20261123T010000Z", "DTSTART;TZID=Asia/Tokyo:20261223T210000",
                "DTEND;TZID=Asia/Tokyo:20261223T223000", "SUMMARY:周三组会（整串改名）", "RRULE:FREQ=WEEKLY;COUNT=2"]),
        tzids=("Asia/Tokyo",),
    )
    r_old = dav.req("PUT", href, headers={"Content-Type": "text/calendar; charset=utf-8", "If-Match": etag}, content=old_part)
    r_new = dav.req("PUT", f"{CAL}{new_uid}.ics", headers={"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"}, content=new_part)
    check("旧串截断 → 204，新串新建 → 201", r_old.status_code == 204 and r_new.status_code == 201, f"{r_old.status_code}/{r_new.status_code}")
    both = dav.query("20261201T000000Z", "20270201T000000Z")
    got_old = both.get(f"{series_uid}.ics", "")
    got_new = both.get(f"{new_uid}.ics", "")
    check("旧串只剩 12-02、12-09 和改期的 12-17", sorted(o.split("|")[0] for o in occurrences(got_old)) == ["12-02 20:00", "12-09 20:00", "12-17 18:00"], str(occurrences(got_old)))
    check("新串从 12-23 21:00 起，共 2 场", [o.split("|")[0] for o in occurrences(got_new)] == ["12-23 21:00", "12-30 21:00"], str(occurrences(got_new)))
    check("旧串的规则以 UTC 的 UNTIL 截到 12-16", "RRULE:FREQ=WEEKLY;UNTIL=20261216T150000Z" in got_old, str(prop(got_old, "RRULE")))

    print("\n⑥ 单场取消（例外块带 STATUS:CANCELLED）", flush=True)
    cancel = ical(
        vevent(["UID:" + new_uid, "DTSTAMP:20261124T010000Z", "RECURRENCE-ID;TZID=Asia/Tokyo:20261230T210000",
                "DTSTART;TZID=Asia/Tokyo:20261230T210000", "DTEND;TZID=Asia/Tokyo:20261230T223000",
                "SUMMARY:周三组会（整串改名）", "STATUS:CANCELLED", "SEQUENCE:1"]),
        tzids=("Asia/Tokyo",),
    )
    r = dav.req("PUT", f"{CAL}{new_uid}.ics", headers={"Content-Type": "text/calendar; charset=utf-8", "If-Match": r_new.headers.get("etag", '"x"')}, content=cancel)
    check("PUT 取消例外 → 204（不是整条删除）", r.status_code == 204, f"实际 {r.status_code}")
    got_new = dav.query("20261201T000000Z", "20270201T000000Z").get(f"{new_uid}.ics", "")
    check("12-30 那场消失，12-23 仍在", [o.split("|")[0] for o in occurrences(got_new)] == ["12-23 21:00"], str(occurrences(got_new)))
    check("资源里留着取消的例外块（STATUS:CANCELLED）", "STATUS:CANCELLED" in got_new and "RECURRENCE-ID;TZID=Asia/Tokyo:20261230T210000" in got_new)
    # 取消块本身要带 DTSTART 和同值的 RECURRENCE-ID（客户端靠它认出取消的是哪一场）；只有主事件的 DTSTART 才不该是它
    cancelled = [b for b in blocks(got_new) if "STATUS:CANCELLED" in b]
    check("取消块带同值的 DTSTART 与 RECURRENCE-ID", len(cancelled) == 1
          and any(x.startswith("DTSTART;TZID=Asia/Tokyo:20261230T210000") for x in cancelled[0])
          and any(x.startswith("RECURRENCE-ID;TZID=Asia/Tokyo:20261230T210000") for x in cancelled[0]), str(cancelled))

    print("\n⑦ 跨时区往返（东京 / 纽约 / UTC）", flush=True)
    # 纽约 09:00 的每日例会：跨夏令时切换（2026-11-01 纽约转标准时间），钟点必须一直是 9 点
    ny_uid = f"{base}-ny@p01-imac.local"
    ny = ical(
        vevent(["UID:" + ny_uid, "DTSTAMP:20261101T010000Z", "DTSTART;TZID=America/New_York:20261028T090000",
                "DTEND;TZID=America/New_York:20261028T093000", "SUMMARY:纽约晨会", "RRULE:FREQ=DAILY;COUNT=8"]),
        tzids=("America/New_York",),
    )
    r = dav.req("PUT", f"{CAL}{ny_uid}.ics", headers={"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"}, content=ny)
    check("PUT 纽约时区资源 → 201", r.status_code == 201, f"实际 {r.status_code}")
    got = dav.query("20261001T000000Z", "20261201T000000Z").get(f"{ny_uid}.ics", "")
    from datetime import datetime  # noqa: PLC0415
    from zoneinfo import ZoneInfo  # noqa: PLC0415

    from hakoniwa import ics_recurrence  # noqa: PLC0415

    nyz = ZoneInfo("America/New_York")
    res = ics_recurrence.parse_ics_resource(got, tz_name="America/New_York")
    occs = ics_recurrence.expand_resource_window(res, datetime(2026, 10, 1, tzinfo=nyz), datetime(2026, 12, 1, tzinfo=nyz), display_tz=nyz)
    check("8 场在纽约都是 09:00（跨 11-01 夏令时结束）", [o.start_at.strftime("%m-%d %H:%M") for o in occs] == [f"{m}-{d:02d} 09:00" for m, d in [("10", 28), ("10", 29), ("10", 30), ("10", 31), ("11", 1), ("11", 2), ("11", 3), ("11", 4)]], str([o.start_at.strftime("%m-%d %H:%M") for o in occs]))
    check("取回时仍是纽约时区写法（没被库里的东京会话时区改写）", "DTSTART;TZID=America/New_York:20261028T090000" in got, str(prop(got, "DTSTART")))
    check("取回时带上纽约的 VTIMEZONE（含夏令时规则）", "TZID:America/New_York" in got and "BEGIN:DAYLIGHT" in got, got[:200])
    # 同一个时刻用 UTC 写：09:00 纽约 = 13:00Z（夏令时）/ 14:00Z（标准时间），取回仍是 Z 形式
    utc_uid = f"{base}-utc@p01-imac.local"
    utc = ical(vevent(["UID:" + utc_uid, "DTSTAMP:20261101T010000Z", "DTSTART:20261105T140000Z", "DTEND:20261105T143000Z", "SUMMARY:UTC 例会"]), tzids=("UTC",))
    r = dav.req("PUT", f"{CAL}{utc_uid}.ics", headers={"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"}, content=utc)
    check("PUT UTC 资源 → 201", r.status_code == 201, f"实际 {r.status_code}")
    got = dav.query("20261101T000000Z", "20261201T000000Z").get(f"{utc_uid}.ics", "")
    check("UTC 写法原样取回（Z 结尾）", "DTSTART:20261105T140000Z" in got, str(prop(got, "DTSTART")))
    # 东京 00:30 的跨午夜场景：东京比纽约早 14 小时，同一个瞬间在三地是不同的日历日
    tk_uid = f"{base}-tk-midnight@p01-imac.local"
    tk = ical(vevent(["UID:" + tk_uid, "DTSTAMP:20261101T010000Z", "DTSTART;TZID=Asia/Tokyo:20261215T003000", "DTEND;TZID=Asia/Tokyo:20261215T013000", "SUMMARY:东京零点后"]), tzids=("Asia/Tokyo",))
    r = dav.req("PUT", f"{CAL}{tk_uid}.ics", headers={"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"}, content=tk)
    check("PUT 东京 00:30 → 201", r.status_code == 201, f"实际 {r.status_code}")
    got = dav.query("20261214T000000Z", "20261216T000000Z").get(f"{tk_uid}.ics", "")
    check("东京 00:30 原样取回", "DTSTART;TZID=Asia/Tokyo:20261215T003000" in got, str(prop(got, "DTSTART")))

    print("\n⑧ 增量同步与删除", flush=True)
    r = dav.req("REPORT", CAL, headers={"Depth": "1", "Content-Type": "application/xml"}, content='<?xml version="1.0"?><D:sync-collection xmlns:D="DAV:"><D:sync-token/><D:sync-level>1</D:sync-level><D:prop><D:getetag/></D:prop></D:sync-collection>')
    token = re.search(r"<D:sync-token>([^<]+)</D:sync-token>", r.text) or re.search(r"<[a-zA-Z]*:?sync-token[^>]*>([^<]+)<", r.text)
    check("sync-collection 首次全量 → 带回同步标记", r.status_code == 207 and token is not None, r.text[:200])
    r2 = dav.req("REPORT", CAL, headers={"Depth": "1", "Content-Type": "application/xml"}, content=f'<?xml version="1.0"?><D:sync-collection xmlns:D="DAV:"><D:sync-token>{token.group(1) if token else ""}</D:sync-token><D:sync-level>1</D:sync-level><D:prop><D:getetag/></D:prop></D:sync-collection>')
    check("没有变化时增量为空", r2.status_code == 207 and "404" not in r2.text and r2.text.count("<D:href>") == 0, r2.text[:300])
    mg = dav.multiget(CAL + f"{utc_uid}.ics", CAL + f"{base}user@example.com")
    check("calendar-multiget 取回已有的、报告不存在的", f"{utc_uid}.ics" in mg and "404" in dav.req("REPORT", CAL, headers={"Depth": "1", "Content-Type": "application/xml"}, content='<?xml version="1.0"?><D:calendar-multiget xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav"><D:prop><D:getetag/><C:calendar-data/></D:prop><D:href>' + CAL + f"{base}user@example.com" + "</D:href></D:calendar-multiget>").text)
    r = dav.req("DELETE", f"{CAL}{utc_uid}.ics", headers={"If-Match": '"wrong"'})
    check("DELETE 带错误标记 → 412", r.status_code == 412, f"实际 {r.status_code}")
    r = dav.req("GET", f"{CAL}{utc_uid}.ics")
    real_etag = r.headers.get("etag", "")
    check("GET 取回单条资源", r.status_code == 200 and "SUMMARY:UTC 例会" in r.text and real_etag.startswith('"'))
    served.setdefault(f"{utc_uid}.ics", []).append(r.text)
    r = dav.req("DELETE", f"{CAL}{utc_uid}.ics", headers={"If-Match": real_etag})
    check("DELETE 带正确标记 → 204", r.status_code == 204, f"实际 {r.status_code}")
    check("删除后 GET → 404", dav.req("GET", f"{CAL}{utc_uid}.ics").status_code == 404)
    check("删除后 REPORT 里不再有它", f"{utc_uid}.ics" not in dav.query("20261101T000000Z", "20261201T000000Z"))

    print("\n⑨ 边界与异常输入（真实客户端会发、顺利路径不会遇到的）", flush=True)
    # a) 取消一个本地并不存在的重复日程里的一场（客户端缓存过期）：没有可合并的主串，按已取消回应，且不留下记录
    ghost = f"{base}-ghost@p01-imac.local"
    r = dav.req("PUT", f"{CAL}{ghost}.ics", headers={"Content-Type": "text/calendar; charset=utf-8"},
                content=ical(vevent(["UID:" + ghost, "DTSTAMP:20261124T010000Z", "RECURRENCE-ID;TZID=Asia/Tokyo:20261216T190000",
                                     "DTSTART;TZID=Asia/Tokyo:20261216T190000", "SUMMARY:幽灵", "STATUS:CANCELLED"]), tzids=("Asia/Tokyo",)))
    check("取消不存在的重复日程里的一场 → 204", r.status_code == 204, f"实际 {r.status_code}")
    check("并且没有留下看不见的记录", dav.req("GET", f"{CAL}{ghost}.ics").status_code == 404)

    # b) 例外的 RECURRENCE-ID 指向系列里不存在的时刻：合并进资源（客户端之后会自行修正），整条不受影响
    odd_uid = f"{base}-odd@p01-imac.local"
    r = dav.req("PUT", f"{CAL}{odd_uid}.ics", headers={"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"},
                content=ical(vevent(["UID:" + odd_uid, "DTSTAMP:20261101T010000Z", "DTSTART;TZID=Asia/Tokyo:20261201T100000",
                                     "DTEND;TZID=Asia/Tokyo:20261201T110000", "SUMMARY:每周一例会", "RRULE:FREQ=WEEKLY;COUNT=4"]), tzids=("Asia/Tokyo",)))
    check("建一条每周一的系列 → 201", r.status_code == 201, f"实际 {r.status_code}")
    r = dav.req("PUT", f"{CAL}{odd_uid}.ics", headers={"Content-Type": "text/calendar; charset=utf-8"},
                content=ical(vevent(["UID:" + odd_uid, "DTSTAMP:20261102T010000Z", "RECURRENCE-ID;TZID=Asia/Tokyo:20261225T100000",
                                     "DTSTART;TZID=Asia/Tokyo:20261225T150000", "SUMMARY:每周一例会（错位）"]), tzids=("Asia/Tokyo",)))
    check("提交指向不存在场次的例外 → 204，不报 500", r.status_code == 204, f"实际 {r.status_code} {r.text[:120]}")
    got = dav.query("20261101T000000Z", "20270101T000000Z").get(f"{odd_uid}.ics", "")
    check("原有的 4 场周一例会不受影响", [o.split("|")[0] for o in occurrences(got) if "错位" not in o] == ["12-01 10:00", "12-08 10:00", "12-15 10:00", "12-22 10:00"], str(occurrences(got)))

    # c) 两台设备同时改同一条：后提交的那台带着过期标记，必须被 412 拦下，不能悄悄覆盖
    cur = dav.req("GET", f"{CAL}{odd_uid}.ics")
    stale = cur.headers["etag"]
    r1 = dav.req("PUT", f"{CAL}{odd_uid}.ics", headers={"Content-Type": "text/calendar; charset=utf-8", "If-Match": stale},
                 content=ical(vevent(["UID:" + odd_uid, "DTSTAMP:20261103T010000Z", "DTSTART;TZID=Asia/Tokyo:20261201T100000",
                                      "DTEND;TZID=Asia/Tokyo:20261201T110000", "SUMMARY:设备 A 改的", "RRULE:FREQ=WEEKLY;COUNT=4"]), tzids=("Asia/Tokyo",)))
    check("设备 A 先提交 → 204", r1.status_code == 204, f"实际 {r1.status_code}")
    r2 = dav.req("PUT", f"{CAL}{odd_uid}.ics", headers={"Content-Type": "text/calendar; charset=utf-8", "If-Match": stale},
                 content=ical(vevent(["UID:" + odd_uid, "DTSTAMP:20261103T020000Z", "DTSTART;TZID=Asia/Tokyo:20261201T100000",
                                      "DTEND;TZID=Asia/Tokyo:20261201T110000", "SUMMARY:设备 B 改的", "RRULE:FREQ=WEEKLY;COUNT=4"]), tzids=("Asia/Tokyo",)))
    check("设备 B 带着过期标记提交 → 412，不覆盖", r2.status_code == 412, f"实际 {r2.status_code}")
    check("留下的仍是设备 A 的修改", "设备 A 改的" in dav.req("GET", f"{CAL}{odd_uid}.ics").text)

    # d) 把主事件整体标成取消（没有例外块）：这是删除整条日程
    r = dav.req("PUT", f"{CAL}{odd_uid}.ics", headers={"Content-Type": "text/calendar; charset=utf-8"},
                content=ical(vevent(["UID:" + odd_uid, "DTSTAMP:20261104T010000Z", "DTSTART;TZID=Asia/Tokyo:20261201T100000",
                                     "SUMMARY:每周一例会", "STATUS:CANCELLED", "SEQUENCE:2"]), tzids=("Asia/Tokyo",)))
    check("主事件整体取消 → 204（视为删除整条）", r.status_code == 204, f"实际 {r.status_code}")
    check("整条已不在日历里", dav.req("GET", f"{CAL}{odd_uid}.ics").status_code == 404 and f"{odd_uid}.ics" not in dav.query("20261101T000000Z", "20270101T000000Z"))

    # e) 时间窗只覆盖系列的中间几场：REPORT 只交出落在窗内的资源，但交出的是完整资源（客户端自己再裁）
    r = dav.req("PUT", f"{CAL}{base}user@example.com", headers={"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"},
                content=ical(vevent(["UID:" + base + "-win@p01-imac.local", "DTSTAMP:20261101T010000Z", "DTSTART;TZID=Asia/Tokyo:20261101T090000",
                                     "DTEND;TZID=Asia/Tokyo:20261101T100000", "SUMMARY:每天站会", "RRULE:FREQ=DAILY;COUNT=60"]), tzids=("Asia/Tokyo",)))
    check("建一条 60 天的每日系列 → 201", r.status_code == 201, f"实际 {r.status_code}")
    hit = dav.query("20261220T000000Z", "20261223T000000Z")   # 系列第 50 天前后，主事件的开始时间远在窗口之外
    check("窗口内只有中间几场时也能被 REPORT 找到（不因主事件在窗口外而漏掉）", f"{base}user@example.com" in hit)
    miss = dav.query("20270210T000000Z", "20270301T000000Z")  # 系列早已结束
    check("系列结束之后的窗口里不再出现", f"{base}user@example.com" not in miss)

    # f) 超大载荷被拒，不会把服务端拖垮
    big = ical(vevent(["UID:" + base + "-big@p01-imac.local", "DTSTAMP:20261101T010000Z", "DTSTART:20261201T090000Z",
                       "SUMMARY:大", "DESCRIPTION:" + "x" * (300 * 1024)]))
    r = dav.req("PUT", f"{CAL}{base}user@example.com", headers={"Content-Type": "text/calendar; charset=utf-8"}, content=big)
    check("超过 256KB 的载荷 → 413，不落库", r.status_code == 413 and dav.req("GET", f"{CAL}{base}user@example.com").status_code == 404, f"实际 {r.status_code}")

    # g) 解析不了的日历数据 → 400，而不是 500
    r = dav.req("PUT", f"{CAL}{base}user@example.com", headers={"Content-Type": "text/calendar; charset=utf-8"}, content="这不是日历数据")
    check("不是日历的数据 → 400", r.status_code == 400, f"实际 {r.status_code}")
    r = dav.req("REPORT", CAL, headers={"Depth": "1", "Content-Type": "application/xml"}, content="<不是 xml")
    check("坏掉的 REPORT 请求 → 400", r.status_code == 400, f"实际 {r.status_code}")

    # 给网页核对留下来的东西
    return {"series": series_uid, "tail": new_uid, "ny": ny_uid, "midnight": tk_uid}


async def check_web_view(marks: dict[str, str]) -> None:
    print("\n⑩ 箱庭网页上看到的是同一回事", flush=True)
    evs = await web_events("2026-12-17")
    moved = [e for e in evs if "改到周四" in e["title"]]
    check("改期的那场出现在 12-17 的网页日程里", len(moved) == 1 and moved[0]["start_time"] == "18:00", str([(e["title"], e["start_time"]) for e in evs]))
    check("它标着来自 Apple 日历", bool(moved) and moved[0]["source_label"] == "Apple 日历")
    evs = await web_events("2026-12-30")
    check("已取消的 12-30 那场不在网页上", not any("整串改名" in e["title"] for e in evs), str([e["title"] for e in evs]))
    evs = await web_events("2026-12-15")
    mid = [e for e in evs if "东京零点后" in e["title"]]
    check("东京 00:30 的日程落在 12-15", len(mid) == 1 and mid[0]["start_time"] == "00:30", str([(e["title"], e["start_time"]) for e in evs]))
    # 带重复规则的日程只留在箱庭和 Apple 日历：接口把它标成不同步到 Google
    evs = await web_events("2026-12-23")
    tail = [e for e in evs if "整串改名" in e["title"]]
    check("带重复规则的日程被标为只留本地（不写回 Google）", bool(tail) and tail[0]["sync_state"] == "local_only", str([(e["title"], e["sync_state"]) for e in evs]))


async def amain() -> int:
    from hakoniwa.seal import new_key  # noqa: PLC0415

    print("准备一次性数据库", flush=True)
    await prepare_db()
    seal_key = new_key()
    if not free_port():
        print(f"端口 {PORT} 已被占用，换一个（W7_CAL_PORT）再跑")
        return 2
    Path(os.environ.get("W7_SERVED_DIR", "/tmp/w7-cal-served")).mkdir(parents=True, exist_ok=True)
    proc = start_server(seal_key)
    try:
        token, calendar_url = await owner_token()
        check("拿到 CalDAV 专用密码（hkcal_ 开头）", token.startswith("hkcal_"))
        check("服务端给出的日历地址", calendar_url == CAL, calendar_url)
        dav = Dav(token)
        base = "w7-" + os.urandom(3).hex()
        marks = run_flow(dav, base)
        await check_web_view(marks)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)

    out_dir = Path(os.environ.get("W7_SERVED_DIR", "/tmp/w7-cal-served"))
    n = 0
    for name, versions in served.items():
        for i, text in enumerate(versions):
            (out_dir / f"{i:02d}-{name}").write_text(text, encoding="utf-8", newline="")
            n += 1
    print(f"\n服务端先后交出 {n} 份资源原文，已存到 {out_dir}（供第三方解析器复核）", flush=True)

    failed = [c for c in CHECKS if not c[2]]
    print(f"\n合计 {len(CHECKS)} 项：通过 {len(CHECKS) - len(failed)}，失败 {len(failed)}", flush=True)
    for label, detail, _ in failed:
        print(f"  失败：{label} —— {detail}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(amain()))
