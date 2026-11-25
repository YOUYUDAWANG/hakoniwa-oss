"""日页：把过去的一天定稿成一份不再重算的记录。

复盘、日历里的「某一天」都是打开时从各张表现算的：表改了、删了、算法变了，那一天就跟着变。
日页在这一天过完以后，把当时能取到的东西原样存一份（封存）。很多年后要看这一天，读的是这一份，不回头再算。

- 一天按自然日 00:00 算起，和日记、复盘同一个切日（daytalk.CUT）。
- 一天两次扫一遍（切日后十分钟 00:10、中午 12:10）：给还没有日页的日子定稿，并回看最近 RECHECK_DAYS 天。
  晚到的材料（清晨才写好的日记、迟同步的照片）让内容变了，就出新的一版；旧版不删。过了这几天不再自动动它，
  要补就手动 `hakoniwa day-page freeze --date`。
- 内容没变不出新版（按明文的 sha256 比）。所以收集出来的东西必须稳定：不带采集时间，列表顺序固定，不带内部编号。
- 哪一块当时没取到，记在 unavailable 里，不写成「没有」。回看时某一块这次没取到而上一版有，沿用上一版，
  不让一次读不到把已经存下的东西冲掉。
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import date, datetime, timedelta
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

import asyncpg

from . import daytalk, domains, gcal, recording_text
from .seal import Sealer

log = logging.getLogger("hakoniwa.day_page")

SCHEMA = 2
SETTLE = timedelta(minutes=10)            # 切日后等一会儿再定稿：最后几分钟的记录还在路上
NOON = timedelta(hours=12, minutes=10)    # 切日后十二小时十分（12:10）再扫一遍：收进清晨才写好的日记
RECHECK_DAYS = 7
RETRY = timedelta(minutes=10)             # 一遍没扫成，隔这么久再试，不每分钟重来
SWEEP_KEY = "day_page.last_sweep"
WEEKDAYS = "一二三四五六日"
NENRIN_LIMIT = 500                        # 年轮的事实列表一次最多给这么多条，新到旧
PACK_WORDS_MAX = 40_000                   # W2-6：与 daytalk.MAX_TOTAL 对齐为 40,000 字，不再在 12,000 字处截丢最早原话

_retry_after: datetime | None = None


class Uncovered(Exception):
    """这一天已经排到来源给得出的范围之外：不是没有，是这次取不到。"""


def _tz(settings: Any) -> ZoneInfo:
    return ZoneInfo(getattr(settings, "timezone", None) or "Asia/Tokyo")


def _hhmm(ts: datetime | None, tz: ZoneInfo) -> str:
    return ts.astimezone(tz).strftime("%H:%M") if ts else ""


def _num(v: Any) -> float | int:
    f = round(float(v), 2)
    return int(f) if f == int(f) else f


async def collect(conn: asyncpg.Connection, sealer: Sealer, settings: Any, day: date, *, now: datetime,
                  nenrin: Any = None) -> dict[str, Any]:
    """这一天能取到的东西。每一块读各自的出处；读不到的那块记进 unavailable，不拖垮别的。"""
    tz = _tz(settings)
    loc = now.astimezone(tz)
    lo, hi = daytalk.window(day, tz)
    page: dict[str, Any] = {
        "schema": SCHEMA, "date": day.isoformat(), "weekday": f"周{WEEKDAYS[day.weekday()]}", "timezone": tz.key,
        "window": {"from": lo.isoformat(), "to": hi.isoformat()},
    }
    unavailable: dict[str, str] = {}

    async def words() -> Any:
        return [{k: row[k] for k in ("at", "text", "where", "asked") if row.get(k)} for row in await daytalk.lines(conn, sealer, day, tz)]

    async def journal() -> Any:
        rows = await domains.list_items(conn, domains.COLLECTIONS["journal"], sealer, since=day, until=day, limit=50)
        return [{k: r[k] for k in ("body", "mood", "tags", "source") if r.get(k) not in (None, "")} for r in sorted(rows, key=lambda r: r["id"])]

    async def events() -> Any:
        rows = await conn.fetch("""SELECT title, kind, place, people, detail FROM life_events
                                   WHERE on_date <= $1 AND coalesce(end_date, on_date) >= $1 ORDER BY id""", day)
        return [{k: v for k in ("title", "kind", "place", "people", "detail") if (v := sealer.open(r[k] or ""))} for r in rows]

    async def people() -> Any:
        rows = await conn.fetch("""SELECT p.name, i.kind, i.summary FROM interactions i LEFT JOIN people p ON p.id = i.person_id
                                   WHERE i.on_date = $1 ORDER BY i.id""", day)
        return [{k: v for k in ("name", "kind", "summary") if (v := sealer.open(r[k] or ""))} for r in rows]

    async def goals() -> Any:
        rows = await conn.fetch("""SELECT g.title, l.amount, l.unit, l.note FROM goal_logs l JOIN goals g ON g.id = l.goal_id
                                   WHERE l.on_date = $1 ORDER BY l.id""", day)
        return [{"goal": r["title"], **({"amount": _num(r["amount"]), "unit": r["unit"] or ""} if r["amount"] is not None else {}),
                 **({"note": n} if (n := sealer.open(r["note"] or "")) else {})} for r in rows]

    async def places() -> Any:
        from . import life_sense
        out = []
        for p in await life_sense.places_between(conn, sealer, [day]):
            arrived = datetime.fromisoformat(p["arrived_at"])
            departed = datetime.fromisoformat(p["departed_at"]) if p.get("departed_at") else None
            out.append({"name": p["place_name"], **({"area": p["area"]} if p.get("area") and p["area"] != p["place_name"] else {}),
                        "arrived": _hhmm(arrived, tz), **({"departed": _hhmm(departed, tz)} if departed else {})})
        return out

    async def recordings() -> Any:
        clips = await conn.fetchrow("""SELECT count(*) AS n, coalesce(sum(extract(epoch FROM ended_at - started_at)), 0) AS secs
                                       FROM day_recordings WHERE on_date = $1""", day)
        # 走 recording_text 唯一出处（已合并声纹、清洗与非人声剔除），不再塞未清洗裸转写进日页
        clean_clips = await recording_text.recordings_between(conn, sealer, on=day, order="oldest")
        rows = await conn.fetch("""SELECT started_at, ended_at, title, place_label, clean_sealed, analysis_sealed FROM recording_sessions
                                   WHERE on_date = $1 AND session_kind <> 'noise' ORDER BY started_at, id""", day)
        sess_out = []
        for r in rows:
            item: dict[str, Any] = {"from": _hhmm(r["started_at"], tz), "to": _hhmm(r["ended_at"], tz)}
            if t := sealer.open(r["title"] or ""):
                item["title"] = t
            if p := sealer.open(r["place_label"] or ""):
                item["place"] = p
            summary_txt = ""
            if r["clean_sealed"]:
                try:
                    cobj = json.loads(sealer.open(r["clean_sealed"]) or "{}")
                    summary_txt = str(cobj.get("usable_summary") or "").strip()
                except ValueError:
                    summary_txt = ""
            if not summary_txt and r["analysis_sealed"]:
                try:
                    aobj = json.loads(sealer.open(r["analysis_sealed"]) or "{}")
                    concs = aobj.get("conclusions") or []
                    if concs and isinstance(concs[0], dict):
                        summary_txt = str(concs[0].get("text") or "").strip()
                except ValueError:
                    summary_txt = ""
            if summary_txt:
                item["summary"] = summary_txt[:600]
            # 附带该场时间窗内经声纹与清洗的转写原话（封存进日页，确保未来不再重算也留得住原话）
            parts_txt = []
            for cr in clean_clips:
                if cr["started_at"] is None or r["started_at"] is None:
                    continue
                c_end = cr["ended_at"] or cr["started_at"]
                s_end = r["ended_at"] or r["started_at"]
                if cr["started_at"] <= s_end and c_end >= r["started_at"]:
                    txt = recording_text.as_text(cr.get("lines") or []).strip()
                    if txt:
                        parts_txt.append(txt)
            if parts_txt:
                item["transcript"] = "\n".join(parts_txt)[:4000]
            sess_out.append(item)
        out: dict[str, Any] = {"clips": int(clips["n"]), "minutes": round(float(clips["secs"]) / 60), "sessions": sess_out}
        if not sess_out and clean_clips:
            excerpts = []
            for cr in clean_clips:
                txt = recording_text.as_text(cr.get("lines") or []).strip()
                if txt:
                    excerpts.append({"from": _hhmm(cr["started_at"], tz), "to": _hhmm(cr["ended_at"], tz), "text": txt[:2000]})
            if excerpts:
                out["transcripts"] = excerpts
        return out

    async def photos() -> Any:
        from . import photos as _photos
        s = await _photos.summary(conn, sealer, day)
        return {k: s[k] for k in ("count", "photos", "videos", "favorites", "video_seconds", "first_at", "last_at", "places")}

    async def music() -> Any:
        total = await conn.fetchval("SELECT count(*) FROM music_plays WHERE started_at >= $1 AND started_at < $2", lo, hi)
        rows = await conn.fetch("""SELECT title, artist, count(*) AS n FROM music_plays WHERE started_at >= $1 AND started_at < $2 AND title <> ''
                                   GROUP BY title, artist ORDER BY n DESC, title, artist LIMIT 15""", lo, hi)
        return {"plays": int(total), "top": [{"title": r["title"], "artist": r["artist"] or "", "times": int(r["n"])} for r in rows]}

    async def watched() -> Any:
        from . import cinema
        return await cinema.day_watches(conn, lo, hi)

    async def money() -> Any:
        # 只收个人的流水：公司经营的账另有出处，不混进他的一天。作废的、疑似重复的不算。
        rows = await conn.fetch("""SELECT direction, amount, currency, category, merchant FROM transactions
                                   WHERE on_date = $1 AND coalesce(owner, '个人') = '个人' AND coalesce(void_reason, '') = '' AND dup_of IS NULL
                                   ORDER BY id LIMIT 80""", day)
        totals: dict[str, dict[str, float]] = {}
        for r in rows:
            if r["amount"] is None:
                continue
            bag = totals.setdefault(r["direction"] or "支出", {})
            cur = r["currency"] or "JPY"
            bag[cur] = round(bag.get(cur, 0.0) + float(r["amount"]), 2)
        return {"totals": {d: {c: _num(v) for c, v in sorted(bag.items())} for d, bag in sorted(totals.items())},
                "items": [{"merchant": r["merchant"] or "", "direction": r["direction"] or "", "amount": _num(r["amount"] or 0),
                           "currency": r["currency"] or "JPY", "category": r["category"] or ""} for r in rows]}

    async def body() -> Any:
        rows = await conn.fetch("SELECT DISTINCT ON (kind) kind, value, unit FROM health_metrics WHERE on_date = $1 ORDER BY kind, id DESC", day)
        return {r["kind"]: {"value": _num(r["value"]), "unit": r["unit"] or ""} for r in rows}

    async def schedule() -> Any:
        from . import calendar_hub
        evs, _marks, _undated = await calendar_hub.day_entries(conn, sealer, settings, win_start=day, win_end=day + timedelta(days=1), today_d=day)
        return [{k: e[k] for k in ("title", "start_time", "end_time", "location") if e.get(k)} for e in evs.get(day.isoformat(), [])]

    async def screens() -> Any:
        from . import screen_time
        s = await screen_time.load(conn, sealer, lo, hi, now=loc, tz=tz)
        apps: dict[str, float] = {}
        for h in s.mac_hours(lo, hi):
            for name, minutes in h.apps.items():
                apps[name] = apps.get(name, 0.0) + minutes
        mac, phone = s.observed_day(lo, hi)
        # 这一天电脑或手机一条记录都没有：那一项不写，不编成 0 分钟
        return {**({"computer_minutes": round(mac),
                    "computer_top_apps": [{"app": n, "minutes": round(m)} for n, m in sorted(apps.items(), key=lambda kv: (-kv[1], kv[0]))[:8] if m >= 1]}
                   if mac is not None else {}),
                **({"phone_minutes": round(float(phone.get("minutes") or 0)),
                    "phone_top_apps": [a["app"] for a in (phone.get("top_apps") or [])[:5] if isinstance(a, dict) and a.get("app")]} if phone else {})}

    async def made() -> Any:
        # 按创建时间算在哪一天：状态以后还会变（复查、上线），不能让一件交付在几天之间挪来挪去
        rows = await conn.fetch("""SELECT project, title FROM dev_deliverables WHERE created_at >= $1 AND created_at < $2 ORDER BY id""", lo, hi)
        return [{"project": r["project"] or "", "title": r["title"] or ""} for r in rows]

    async def decided() -> Any:
        if nenrin is None:
            raise Uncovered("没接年轮")
        facts = await nenrin.facts(limit=NENRIN_LIMIT)
        iso = day.isoformat()
        if len(facts) >= NENRIN_LIMIT and min(str(f.get("evidence_date") or "") for f in facts) >= iso:
            raise Uncovered(f"年轮一次只给最新的 {NENRIN_LIMIT} 条，这一天排不到")
        mine = sorted((f for f in facts if str(f.get("evidence_date") or "") == iso), key=lambda f: int(f.get("id") or 0))
        by_project: dict[str, int] = {}
        for f in mine:
            by_project[str(f.get("project") or "")] = by_project.get(str(f.get("project") or ""), 0) + 1
        return {"facts": len(mine), "by_project": dict(sorted(by_project.items(), key=lambda kv: (-kv[1], kv[0]))),
                "decisions": [{"project": str(f.get("project") or ""), "text": str(f.get("text") or "")}
                              for f in mine if f.get("source_kind") == "user_decision"]}

    parts: tuple[tuple[str, Callable[[], Awaitable[Any]]], ...] = (
        ("words", words), ("journal", journal), ("events", events), ("people", people), ("goals", goals), ("places", places),
        ("recordings", recordings), ("photos", photos), ("music", music), ("watched", watched), ("money", money), ("body", body),
        ("schedule", schedule), ("screens", screens), ("made", made), ("decided", decided),
        ("google_calendar_coverage", lambda: gcal.window_coverage(conn, lo, hi)),
    )
    for name, fn in parts:
        try:
            async with conn.transaction():   # 一块里的查询出错不能把整条连接留在失败的事务里
                page[name] = await fn()
        except Uncovered as exc:
            unavailable[name] = str(exc)
        except Exception as exc:  # noqa: BLE001 — 一块读不到不拖垮整页
            log.warning("day page %s: %s unavailable", day, name, exc_info=True)
            unavailable[name] = f"{type(exc).__name__}：这次没取到"
    if unavailable:
        page["unavailable"] = dict(sorted(unavailable.items()))
    return page


def counts(page: dict[str, Any]) -> dict[str, int]:
    """每一块有几条（不含内容）。"""
    def n(v: Any, key: str) -> int:
        v = v.get(key) if isinstance(v, dict) else None
        return len(v) if isinstance(v, (list, dict)) else int(v or 0)
    out = {k: len(page[k]) for k in ("words", "journal", "events", "people", "goals", "places", "watched", "body", "made")
           if isinstance(page.get(k), (list, dict))}
    if isinstance(page.get("schedule"), list):
        out["known_schedule"] = len(page["schedule"])
    for key in ("computer_minutes", "phone_minutes"):
        if (page.get("screens") or {}).get(key) is not None:
            out[key] = page["screens"][key]
    for k, key in (("recordings", "clips"), ("photos", "count"), ("music", "plays"), ("money", "items"), ("decided", "facts")):
        if k in page:
            out[k] = n(page[k], key)
    return out


def _canonical(page: dict[str, Any]) -> str:
    return json.dumps(page, ensure_ascii=False, sort_keys=True, default=str)


def _row(r: asyncpg.Record, sealer: Sealer) -> dict[str, Any]:
    page = json.loads(sealer.open(r["payload"]))
    page.setdefault("google_calendar_coverage", "unknown")
    return {"date": r["on_date"].isoformat(), "version": int(r["version"]), "versions": int(r["versions"]), "frozen_at": r["frozen_at"].isoformat(),
            "digest": r["digest"], "counts": counts(page), "page": page}


async def latest(conn: asyncpg.Connection, sealer: Sealer, day: date) -> dict[str, Any] | None:
    """这一天最新的一版日页；还没定稿过返回 None。"""
    r = await conn.fetchrow("""SELECT on_date, version, payload, digest, counts, frozen_at,
                                      (SELECT count(*) FROM day_pages WHERE on_date = $1) AS versions
                               FROM day_pages WHERE on_date = $1 ORDER BY version DESC LIMIT 1""", day)
    return _row(r, sealer) if r else None


async def freeze(conn: asyncpg.Connection, sealer: Sealer, settings: Any, day: date, *, now: datetime, nenrin: Any = None) -> dict[str, Any]:
    """给这一天定稿：内容和上一版一样就不动，不一样就出新的一版。返回 {date, version, changed}。"""
    loc = now.astimezone(_tz(settings))
    if day >= daytalk.diary_date(loc):
        raise ValueError("这一天还没过完，不能定稿")
    prev = await latest(conn, sealer, day)
    page = await collect(conn, sealer, settings, day, now=loc, nenrin=nenrin)
    if prev is not None:
        had_missing = prev["page"].get("unavailable") or {}
        for name in list(page.get("unavailable") or {}):
            retained = prev["page"].get("retained_versions") or {}
            if name in prev["page"] and (name not in had_missing or name in retained):
                page[name] = prev["page"][name]
                page.setdefault("retained_versions", {})[name] = retained.get(name, prev["version"])
        if not page.get("unavailable"):
            page.pop("unavailable", None)
    text = _canonical(page)
    digest = hashlib.sha256(text.encode()).hexdigest()
    tally = counts(page)
    if prev is not None and prev["digest"] == digest:
        return {"date": day.isoformat(), "version": prev["version"], "changed": False}
    version = (prev["version"] if prev else 0) + 1
    done = await conn.execute("""INSERT INTO day_pages (on_date, version, payload, digest, counts) VALUES ($1, $2, $3, $4, $5)
                                 ON CONFLICT (on_date, version) DO NOTHING""", day, version, sealer.seal(text), digest, tally)
    return {"date": day.isoformat(), "version": version, "changed": done.endswith(" 1")}


async def view(conn: asyncpg.Connection, sealer: Sealer, settings: Any, day: date, *, now: datetime, nenrin: Any = None) -> dict[str, Any]:
    """给人看的这一天：有定稿读定稿；还没定稿（今天，或者还没扫到）现取一份，标明没定稿。"""
    got = await latest(conn, sealer, day)
    if got is not None:
        return {"frozen": True, **{k: got[k] for k in ("date", "version", "versions", "frozen_at", "counts", "page")}}
    page = await collect(conn, sealer, settings, day, now=now, nenrin=nenrin)
    return {"frozen": False, "date": day.isoformat(), "version": 0, "versions": 0, "frozen_at": None, "counts": counts(page), "page": page}


def due_slot(now: datetime, tz: ZoneInfo) -> str | None:
    """这会儿该不该扫一遍，该的话是哪一期。切日后十分钟起是上午那一期，中午起是下午那一期。"""
    loc = now.astimezone(tz)
    day = daytalk.diary_date(loc)
    lo, _ = daytalk.window(day, tz)
    if loc < lo + SETTLE:
        return None
    return f"{day.isoformat()}-{'pm' if loc >= lo + NOON else 'am'}"


async def sweep(pool: asyncpg.Pool, sealer: Sealer, settings: Any, now: datetime, *, nenrin: Any = None,
                days: int = RECHECK_DAYS) -> dict[str, Any] | None:
    """定时循环每分钟叫一次；到了该扫的一期才真干活：给最近 days 天定稿或回看。这一期扫成了记下来，不重复扫。"""
    global _retry_after
    from .db import heartbeat
    tz = _tz(settings)
    loc = now.astimezone(tz)
    slot = due_slot(loc, tz)
    if slot is None or (_retry_after is not None and loc < _retry_after):
        return None
    async with pool.acquire() as conn:
        if await conn.fetchval("SELECT value FROM settings WHERE key = $1", SWEEP_KEY) == slot:
            return None
        today = daytalk.diary_date(loc)
        done: list[dict[str, Any]] = []
        failed: list[str] = []
        for back in range(1, days + 1):
            day = today - timedelta(days=back)
            try:
                done.append(await freeze(conn, sealer, settings, day, now=loc, nenrin=nenrin))
            except Exception:  # noqa: BLE001 — 一天没定成不耽误别的天
                log.warning("day page freeze failed: %s", day, exc_info=True)
                failed.append(day.isoformat())
        if failed:
            _retry_after = loc + RETRY
            return {"slot": slot, "done": done, "failed": failed}
        _retry_after = None
        await conn.execute("""INSERT INTO settings (key, value, updated_by) VALUES ($1, $2, 'day-page')
                              ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""", SWEEP_KEY, slot)
        await heartbeat(conn, "day-page", f"{slot} new={sum(1 for d in done if d['changed'])}")
    return {"slot": slot, "done": done, "failed": []}


async def close_pack(conn: asyncpg.Connection, sealer: Sealer, settings: Any, day: date, *, now: datetime, nenrin: Any = None) -> dict[str, Any] | None:
    """交给她收尾的材料：这一天他说的话、日记、经历、去过哪、录了什么、日程、做成什么、屏幕、听歌、花销、当日拍板决定。
    只有整天所有维度都空时才返回 None；宅家没说话但写了日记/有屏幕/有交付/有听歌/有消费的日子照常收尾。"""
    page = await collect(conn, sealer, settings, day, now=now, nenrin=nenrin)
    lines = list(page.get("words") or [])
    rec = page.get("recordings") or {}
    decided = page.get("decided") or {}
    has_any = any((
        lines, page.get("places"), rec.get("sessions"), rec.get("transcripts"),
        page.get("journal"), page.get("events"), page.get("made"), page.get("screens"),
        (page.get("music") or {}).get("plays"), (page.get("money") or {}).get("items"),
        page.get("watched"), (page.get("photos") or {}).get("count"),
        decided.get("facts"),
    ))
    if not has_any:
        return None
    total, kept = 0, []
    for row in reversed(lines):
        total += len(row.get("text") or "")
        if total > PACK_WORDS_MAX and kept:
            break
        kept.append(row)
    kept.reverse()
    pack: dict[str, Any] = {"date": page["date"], "weekday": page["weekday"], "words": kept}
    if len(kept) < len(lines):
        pack["words_omitted_earlier"] = len(lines) - len(kept)
    for name in ("journal", "events", "people", "places", "schedule", "watched", "made", "screens",
                 "google_calendar_coverage", "retained_versions"):
        if page.get(name):
            pack[name] = page[name]
    if decided.get("facts"):
        pack["decided"] = decided
    if rec.get("sessions"):
        pack["recordings"] = rec["sessions"]
    elif rec.get("transcripts"):
        pack["recordings"] = rec["transcripts"]
    if (page.get("money") or {}).get("items"):
        pack["money"] = page["money"]
    if (page.get("photos") or {}).get("count"):
        pack["photos"] = {k: page["photos"][k] for k in ("count", "places")}
    if (page.get("music") or {}).get("top"):
        pack["music"] = page["music"]["top"][:5]
    missing = dict(page.get("unavailable") or {})
    if missing:
        pack["unavailable"] = missing
    return pack


def build_routes(*, api_wrap: Callable[..., Any], state: Any, json_fn: Callable[[int, Any], Any], now_fn: Callable[[], datetime]) -> list[Any]:
    from starlette.requests import Request
    from starlette.routing import Route

    @api_wrap("sealed")
    async def api_day_page(request: Request, who: Any) -> Any:
        """某一天的日页。date 不传就是今天（自然日 00:00–24:00）；还没定稿的现取一份，frozen 是 false。
        only=frozen 时只给定稿的那一份，没定稿 page 是空的。"""
        del who
        now = now_fn().astimezone(_tz(state.settings))
        raw = (request.query_params.get("date") or "").strip()
        try:
            day = date.fromisoformat(raw) if raw else daytalk.diary_date(now)
        except ValueError:
            return json_fn(400, {"error": "date 写成 YYYY-MM-DD"})
        if not 1970 <= day.year <= 2100:
            return json_fn(400, {"error": "date 写成 YYYY-MM-DD"})
        async with state.pool.acquire() as conn:
            if request.query_params.get("only") == "frozen":   # 复盘页只在定稿以后才显示这一块：没定稿就不为它把一天现取一遍
                got = await latest(conn, state.sealer, day)
                out = ({"frozen": True, **{k: got[k] for k in ("date", "version", "versions", "frozen_at", "counts", "page")}} if got
                       else {"frozen": False, "date": day.isoformat(), "version": 0, "versions": 0, "frozen_at": None, "counts": {}, "page": None})
            else:
                out = await view(conn, state.sealer, state.settings, day, now=now, nenrin=getattr(state, "nenrin", None))
        return json_fn(200, out)

    return [Route("/api/day-page", api_day_page, methods=["GET"])]
