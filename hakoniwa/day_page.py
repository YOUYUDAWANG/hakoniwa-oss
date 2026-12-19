"""日页：把过去的一天定稿成一份不再重算的记录。

复盘、日历里的「某一天」都是打开时从各张表现算的：表改了、删了、算法变了，那一天就跟着变。
日页在这一天过完以后，把当时能取到的东西原样存一份（封存）。很多年后要看这一天，读的是这一份，不回头再算。

- 一天按自然日 00:00 算起，和日记、复盘同一个切日（daytalk.CUT）。
- 一天两次扫一遍（切日后十分钟 00:10、中午 12:10）：给还没有日页的日子定稿，并回看最近 RECHECK_DAYS 天。
  晚到的材料（清晨才写好的日记、迟同步的照片）让内容变了，就出新的一版；旧版不删。过了这几天不再自动动它，
  要补就手动 `hakoniwa day-page freeze --date`。
- 内容没变不出新版（按明文的 sha256 比）。收集出来的东西不带采集时间，列表顺序固定，日记保留记录 ID 用于合并修订。
- 哪一块当时没取到，记在 unavailable 里，不写成「没有」。回看时某一块这次没取到而上一版有，沿用上一版，
  不让一次读不到把已经存下的东西冲掉。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

import asyncpg

from . import cinema_projection, daytalk, domain_registry, domains, ephemeral_instruments, gcal, life_state, music_projection, reading_projection, recording_text, workshop_state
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


def _journal_content(row: dict[str, Any]) -> dict[str, Any]:
    return {k: row[k] for k in ("body", "mood", "tags", "source", "created_by") if row.get(k) not in (None, "")}


async def collect(conn: asyncpg.Connection | None, sealer: Sealer, settings: Any, day: date, *, now: datetime,
                  nenrin: Any = None, pool: asyncpg.Pool | None = None, nenrin_timeout: float | None = None) -> dict[str, Any]:
    """这一天能取到的东西。每一块读各自的出处；传入 pool 时按连接池并发通道聚合，读不到的那块记进 unavailable，不拖垮别的。"""
    tz = _tz(settings)
    loc = now.astimezone(tz)
    lo, hi = daytalk.window(day, tz)
    page: dict[str, Any] = {
        "schema": SCHEMA, "date": day.isoformat(), "weekday": f"周{WEEKDAYS[day.weekday()]}", "timezone": tz.key,
        "window": {"from": lo.isoformat(), "to": hi.isoformat()},
    }
    unavailable: dict[str, str] = {}

    async def words(c: asyncpg.Connection) -> Any:
        return [{k: row[k] for k in ("at", "text", "where", "asked") if row.get(k)} for row in await daytalk.lines(c, sealer, day, tz)]

    async def journal(c: asyncpg.Connection) -> Any:
        rows = await domains.list_items(c, domains.COLLECTIONS["journal"], sealer, since=day, until=day, limit=50)
        return [{"id": r["id"], **_journal_content(r)} for r in sorted(rows, key=lambda r: r["id"])]

    async def techo(c: asyncpg.Connection) -> Any:
        raw = await c.fetchval("SELECT techo_sealed FROM daily_reviews WHERE on_date = $1", day)
        if not raw:
            return None
        try:
            obj = json.loads(sealer.open(raw) or "{}")
        except ValueError:
            return None
        return obj if isinstance(obj, dict) and obj.get("chapters") else None

    async def events(c: asyncpg.Connection) -> Any:
        rows = await c.fetch("""SELECT title, kind, place, people, detail FROM life_events
                                   WHERE on_date <= $1 AND coalesce(end_date, on_date) >= $1 ORDER BY id""", day)
        return [{k: v for k in ("title", "kind", "place", "people", "detail") if (v := sealer.open(r[k] or ""))} for r in rows]

    async def people(c: asyncpg.Connection) -> Any:
        rows = await c.fetch("""SELECT p.name, i.kind, i.summary FROM interactions i LEFT JOIN people p ON p.id = i.person_id
                                   WHERE i.on_date = $1 ORDER BY i.id""", day)
        return [{k: v for k in ("name", "kind", "summary") if (v := sealer.open(r[k] or ""))} for r in rows]

    async def goals(c: asyncpg.Connection) -> Any:
        rows = await c.fetch("""SELECT g.title, l.amount, l.unit, l.note FROM goal_logs l JOIN goals g ON g.id = l.goal_id
                                   WHERE l.on_date = $1 ORDER BY l.id""", day)
        return [{"goal": r["title"], **({"amount": _num(r["amount"]), "unit": r["unit"] or ""} if r["amount"] is not None else {}),
                 **({"note": n} if (n := sealer.open(r["note"] or "")) else {})} for r in rows]

    async def places(c: asyncpg.Connection) -> Any:
        from . import life_sense
        out = []
        for p in await life_sense.places_between(c, sealer, [day]):
            arrived = datetime.fromisoformat(p["arrived_at"])
            departed = datetime.fromisoformat(p["departed_at"]) if p.get("departed_at") else None
            out.append({"name": p["place_name"], **({"area": p["area"]} if p.get("area") and p["area"] != p["place_name"] else {}),
                        "arrived": _hhmm(arrived, tz), **({"departed": _hhmm(departed, tz)} if departed else {})})
        return out

    async def recordings(c: asyncpg.Connection) -> Any:
        clips = await c.fetchrow("""SELECT count(*) AS n, coalesce(sum(extract(epoch FROM ended_at - started_at)), 0) AS secs
                                       FROM day_recordings WHERE on_date = $1""", day)
        clean_clips = await recording_text.recordings_between(c, sealer, on=day, order="oldest")
        sess_rows = await recording_text.day_session_summaries(c, sealer, day, summary_cap=600)
        sess_out = []
        for r in sess_rows:
            item: dict[str, Any] = {"from": _hhmm(r["started_at"], tz), "to": _hhmm(r["ended_at"], tz)}
            if r["title"]:
                item["title"] = r["title"]
            if r["place"]:
                item["place"] = r["place"]
            if r["summary"]:
                item["summary"] = r["summary"]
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

    async def photos(c: asyncpg.Connection) -> Any:
        from . import photos as _photos
        s = await _photos.summary(c, sealer, day)
        return {k: s[k] for k in ("count", "photos", "videos", "favorites", "video_seconds", "first_at", "last_at", "places")}

    async def music(c: asyncpg.Connection) -> Any:
        return await music_projection.day_effective_music_from_events(c, sealer, lo, hi, top_limit=15)

    async def watched(c: asyncpg.Connection) -> Any:
        return await cinema_projection.day_watches_from_events(c, sealer, lo, hi)

    async def reading(c: asyncpg.Connection) -> Any:
        return await reading_projection.day_reading_from_events(c, sealer, lo, hi)

    async def money(c: asyncpg.Connection) -> Any:
        rows = await domains.personal_day_cashflow(c, day)
        totals: dict[str, dict[str, float]] = {}
        for r in rows:
            if r["amount"] is None:
                continue
            bag = totals.setdefault(r["direction"] or "支出", {})
            cur = r["currency"] or "JPY"
            bag[cur] = round(bag.get(cur, 0.0) + float(r["amount"]), 2)
        out_money: dict[str, Any] = {
            "totals": {d: {cur: _num(v) for cur, v in sorted(bag.items())} for d, bag in sorted(totals.items())},
            "items": [{"merchant": r["merchant"] or "", "direction": r["direction"] or "", "amount": _num(r["amount"] or 0),
                       "currency": r["currency"] or "JPY", "category": r["category"] or ""} for r in rows[:80]],
        }
        if len(rows) > 80:
            out_money["count"] = len(rows)
        return out_money

    async def body(c: asyncpg.Connection) -> Any:
        hm_day = await domains.health_day_metrics(c, day)
        out_body = {k: {"value": _num(v["value"]), "unit": v["unit"] or ""} for k, v in hm_day.items()}
        sl = await life_state.get_day_sleep(c, sealer, day, tz_id=tz.key)
        if sl.get("hours") is not None or sl.get("completeness") not in (None, "", "missing"):
            entry: dict[str, Any] = {
                "value": _num(sl["hours"]) if sl.get("hours") is not None else None,
                "unit": "小时",
                "state": sl.get("state") or "fresh",
                "completeness": sl.get("completeness"),
                "night_effective_hours": sl.get("night_effective_hours"),
                "nap_hours": sl.get("nap_hours"),
                "unstaged_in_bed_hours": sl.get("unstaged_in_bed_hours"),
                "honesty": sl.get("honesty") or "",
            }
            if sl.get("bedtime_clock"):
                entry["bedtime"] = sl["bedtime_clock"]
            if sl.get("wake_clock"):
                entry["wake"] = sl["wake_clock"]
            out_body["睡眠"] = entry
        return out_body

    async def schedule(c: asyncpg.Connection) -> Any:
        from . import calendar_hub
        expanded = await calendar_hub.events_in_window(c, sealer, lo, hi, tz_name=tz.key, all_day_first=True)
        out_evs = []
        for r in expanded:
            if not r["start_at"]:
                continue
            e = calendar_hub.serialize_event_row(r, sealer, tz)
            out_evs.append({k: e[k] for k in ("title", "start_time", "end_time", "location") if e.get(k)})
        return out_evs

    async def screens(c: asyncpg.Connection) -> Any:
        from . import screen_time
        s = await screen_time.load(c, sealer, lo, hi, now=loc, tz=tz)
        apps = s.mac_apps(lo, hi)
        mac, phone = s.observed_day(lo, hi)
        return {**({"computer_minutes": round(mac),
                    "computer_top_apps": [{"app": n, "minutes": round(m)} for n, m in sorted(apps.items(), key=lambda kv: (-kv[1], kv[0]))[:8] if m >= 1]}
                   if mac is not None else {}),
                **({"phone_minutes": round(float(phone.get("minutes") or 0)),
                    "phone_top_apps": [a["app"] for a in (phone.get("top_apps") or [])[:5] if isinstance(a, dict) and a.get("app")]} if phone else {})}

    async def made(c: asyncpg.Connection) -> Any:
        rows = await c.fetch("""SELECT project, title FROM dev_deliverables WHERE created_at >= $1 AND created_at < $2 ORDER BY id""", lo, hi)
        items: list[dict[str, Any]] = [{"project": r["project"] or "", "title": r["title"] or "", "source": "deliverable"} for r in rows]
        try:
            seen_titles = {(x["project"], x["title"]) for x in items}
            for th in await workshop_state.build_day_activity(c, sealer, lo, hi):
                if (th["project"], th["title"]) not in seen_titles:
                    items.append({
                        "project": th["project"],
                        "title": th["title"],
                        "environment": th["environment"],
                        "branch": th["branch"],
                        "status": th["status"],
                        "source": "t3",
                    })
                    seen_titles.add((th["project"], th["title"]))
        except Exception as exc:  # noqa: BLE001
            log.warning("day page %s: made(t3) unavailable", day, exc_info=True)
            unavailable["made_t3"] = f"{type(exc).__name__}：这次没取到"
        return items

    async def drawn(c: asyncpg.Connection) -> Any:
        rows = await c.fetch(
            """SELECT w.id AS work_id, w.title, v.id AS version_id, v.change,
                      (SELECT count(*) FROM atelier_images i WHERE i.version_id = v.id AND i.role = 'result') AS images,
                      (SELECT i.id FROM atelier_images i WHERE i.version_id = v.id AND i.role = 'result' ORDER BY i.id LIMIT 1) AS first_image_id
               FROM atelier_versions v
               JOIN atelier_works w ON w.id = v.work_id
               WHERE v.created_at >= $1 AND v.created_at < $2 AND w.archived_at IS NULL
                 AND w.author <> 'song_art'
               ORDER BY v.id LIMIT 30""",
            lo, hi,
        )
        return [
            {
                "work_id": int(r["work_id"]),
                "title": sealer.open(r["title"]) if str(r["title"] or "").startswith("enc:v1:") else str(r["title"] or ""),
                "version_id": int(r["version_id"]),
                "change": sealer.open(r["change"]) if str(r["change"] or "").startswith("enc:v1:") else str(r["change"] or ""),
                "images": int(r["images"] or 0),
                **({"image_id": int(r["first_image_id"])} if r["first_image_id"] is not None else {}),
            }
            for r in rows
            if int(r["images"] or 0) > 0
        ]

    async def creations(c: asyncpg.Connection) -> Any:
        rows = await c.fetch(
            """SELECT slug, kind, title FROM sanctuary_creations
               WHERE created_at >= $1 AND created_at < $2
                 AND slug NOT IN ('movie-scratch', 'currency-calc')
               ORDER BY id LIMIT 20""",
            lo, hi,
        )
        by_slug: dict[str, dict[str, Any]] = {
            str(r["slug"] or ""): {"slug": str(r["slug"] or ""), "kind": str(r["kind"] or ""), "title": str(r["title"] or "")}
            for r in rows
        }
        try:
            folded = await ephemeral_instruments.folded_for_day(c, sealer, day)
        except Exception:  # noqa: BLE001
            folded = []
        for f in folded:
            by_slug[f["slug"]] = {**by_slug.get(f["slug"], {}), **f}
        return list(by_slug.values())[:24]

    async def decided(_c: Any = None) -> Any:
        if nenrin is None or (getattr(nenrin, "http", None) is not None and not str(getattr(nenrin.http, "base_url", "") or "").strip()):
            raise Uncovered("没接年轮")
        coro = nenrin.facts(limit=NENRIN_LIMIT)
        facts = await (asyncio.wait_for(coro, timeout=nenrin_timeout) if nenrin_timeout else coro)
        iso = day.isoformat()
        dated = [str(f.get("evidence_date") or "").strip() for f in facts if str(f.get("evidence_date") or "").strip()]
        if len(facts) >= NENRIN_LIMIT and dated and min(dated) >= iso:
            raise Uncovered(f"年轮一次只给最新的 {NENRIN_LIMIT} 条，这一天排不到")
        mine = sorted((f for f in facts if str(f.get("evidence_date") or "") == iso), key=lambda f: int(f.get("id") or 0))
        by_project: dict[str, int] = {}
        for f in mine:
            by_project[str(f.get("project") or "")] = by_project.get(str(f.get("project") or ""), 0) + 1
        return {"facts": len(mine), "by_project": dict(sorted(by_project.items(), key=lambda kv: (-kv[1], kv[0]))),
                "decisions": [{"project": str(f.get("project") or ""), "text": str(f.get("text") or "")}
                              for f in mine if f.get("source_kind") == "user_decision"]}

    if pool is not None:
        lanes: tuple[tuple[tuple[str, Callable[[asyncpg.Connection], Awaitable[Any]]], ...], ...] = (
            (("schedule", schedule),),
            (("screens", screens), ("made", made)),
            (("words", words), ("recordings", recordings), ("music", music)),
            (("drawn", drawn), ("body", body), ("places", places), ("photos", photos), ("journal", journal)),
            (("techo", techo), ("events", events), ("people", people), ("goals", goals), ("money", money),
             ("watched", watched), ("reading", reading), ("creations", creations),
             ("google_calendar_coverage", lambda c: gcal.window_coverage(c, lo, hi))),
        )

        async def _run_lane(batch: tuple[tuple[str, Callable[[asyncpg.Connection], Awaitable[Any]]], ...]) -> list[tuple[str, bool, Any]]:
            out_lane: list[tuple[str, bool, Any]] = []
            async with pool.acquire() as c:
                for name, fn in batch:
                    try:
                        async with c.transaction():
                            out_lane.append((name, True, await fn(c)))
                    except Uncovered as exc:
                        out_lane.append((name, False, str(exc)))
                    except Exception as exc:  # noqa: BLE001
                        log.warning("day page %s: %s unavailable", day, name, exc_info=True)
                        out_lane.append((name, False, f"{type(exc).__name__}：这次没取到"))
            return out_lane

        async def _run_decided() -> list[tuple[str, bool, Any]]:
            try:
                return [("decided", True, await decided(None))]
            except Uncovered as exc:
                return [("decided", False, str(exc))]
            except Exception as exc:  # noqa: BLE001
                log.warning("day page %s: decided unavailable", day, exc_info=True)
                return [("decided", False, f"{type(exc).__name__}：这次没取到")]

        for batch_res in await asyncio.gather(*(_run_lane(b) for b in lanes), _run_decided()):
            for name, ok, val in batch_res:
                (page if ok else unavailable)[name] = val
    else:
        assert conn is not None
        parts: tuple[tuple[str, Callable[[asyncpg.Connection], Awaitable[Any]]], ...] = (
            ("techo", techo), ("words", words), ("journal", journal), ("events", events), ("people", people), ("goals", goals), ("places", places),
            ("recordings", recordings), ("photos", photos), ("music", music), ("watched", watched), ("reading", reading),
            ("money", money), ("body", body),
            ("schedule", schedule), ("screens", screens), ("made", made), ("drawn", drawn), ("creations", creations), ("decided", decided),
            ("google_calendar_coverage", lambda c: gcal.window_coverage(c, lo, hi)),
        )
        for name, fn in parts:
            try:
                async with conn.transaction():   # 一块里的查询出错不能把整条连接留在失败的事务里
                    page[name] = await fn(conn)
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
    out = {k: len(page[k]) for k in ("words", "journal", "events", "people", "goals", "places", "watched", "body", "made", "drawn", "creations")
           if isinstance(page.get(k), (list, dict))}
    if isinstance(page.get("schedule"), list):
        out["known_schedule"] = len(page["schedule"])
    for key in ("computer_minutes", "phone_minutes"):
        if (page.get("screens") or {}).get(key) is not None:
            out[key] = page["screens"][key]
    for k, key in (("techo", "chapters"), ("recordings", "clips"), ("photos", "count"), ("music", "plays"), ("decided", "facts"),
                   ("reading", "books")):
        if k in page and page[k] is not None:
            out[k] = n(page[k], key)
    if isinstance(page.get("money"), dict):
        m_obj = page["money"]
        out["money"] = int(m_obj["count"]) if m_obj.get("count") is not None else n(m_obj, "items")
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


async def _legacy_journal_ids(
    conn: asyncpg.Connection, sealer: Sealer, day: date, frozen_at: datetime, entries: list[dict[str, Any]],
) -> dict[str, int]:
    """只用定稿当时的完整内容一对一认回 ID。重复正文或缺乏历史证据时保留旧原件。"""
    legacy = Counter(_canonical(entry) for entry in entries if entry.get("id") is None)
    if not legacy:
        return {}
    rows = await conn.fetch(
        """WITH changed AS (
               SELECT DISTINCT ON (row_id) row_id, before AS entry FROM row_history
               WHERE tbl = 'journal' AND at > $2 AND before->>'on_date' = $1::date::text
                 AND (before->>'updated_at')::timestamptz <= $2
               ORDER BY row_id, at, id
           )
           SELECT row_id, entry FROM changed
           UNION ALL
           SELECT j.id, to_jsonb(j) FROM journal j
           WHERE j.on_date = $1 AND j.updated_at <= $2 AND NOT EXISTS (SELECT 1 FROM changed WHERE row_id = j.id)""",
        day, frozen_at,
    )
    candidates: dict[str, list[int]] = defaultdict(list)
    for row in rows:
        entry = row["entry"]
        content = _canonical(_journal_content({**entry, "body": sealer.open(entry["body"])}))
        if legacy[content] == 1:
            candidates[content].append(row["row_id"])
    return {content: ids[0] for content, ids in candidates.items() if len(ids) == 1}


async def freeze(conn: asyncpg.Connection, sealer: Sealer, settings: Any, day: date, *, now: datetime, nenrin: Any = None) -> dict[str, Any]:
    """给这一天定稿：内容和上一版一样就不动，不一样就出新的一版。返回 {date, version, changed}。"""
    loc = now.astimezone(_tz(settings))
    if day >= daytalk.diary_date(loc):
        raise ValueError("这一天还没过完，不能定稿")
    collected = await collect(conn, sealer, settings, day, now=loc, nenrin=nenrin)
    async with conn.transaction():
        # 按日期串行化写版本：防止并发 freeze 算到相同 version 后被 ON CONFLICT DO NOTHING 静默丢版本
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('day_page:' || $1))", day.isoformat())
        prev = await latest(conn, sealer, day)
        page = json.loads(_canonical(collected))
        if prev is not None:
            old_page = prev["page"]
            if "journal" in page:
                old_entries = old_page.get("journal", [])
                legacy_ids = await _legacy_journal_ids(conn, sealer, day, datetime.fromisoformat(prev["frozen_at"]), old_entries)
                by_id = {}
                unlinked = []
                for entry in old_entries:
                    entry_id = entry.get("id") or legacy_ids.get(_canonical(entry))
                    if entry_id is None:
                        unlinked.append(entry)
                    else:
                        by_id[entry_id] = {**entry, "id": entry_id}
                by_id.update((entry["id"], entry) for entry in page["journal"])
                page["journal"] = unlinked + [by_id[i] for i in sorted(by_id)]
            # 归档源返回空集也可能只是已清理。按真实 page 字段（含 schedule 与 screens 子指标）保留有内容的原块，正常的非空修订仍然生效。
            old_counts = counts(old_page)
            new_counts = counts(page)
            for section, amount in old_counts.items():
                if not amount or new_counts.get(section, 0) != 0 or section in ("money", "body"):
                    continue
                if section == "known_schedule":
                    if "schedule" in page and isinstance(old_page.get("schedule"), list):
                        page["schedule"] = old_page["schedule"]
                elif section in ("computer_minutes", "phone_minutes"):
                    if isinstance(page.get("screens"), dict) and isinstance(old_page.get("screens"), dict):
                        page["screens"][section] = old_page["screens"][section]
                elif section in page:
                    page[section] = old_page[section]
            if (
                isinstance(page.get("screens"), dict)
                and isinstance(old_page.get("screens"), dict)
                and (old_counts.get("computer_minutes", 0) + old_counts.get("phone_minutes", 0)) > 0
                and (new_counts.get("computer_minutes", 0) + new_counts.get("phone_minutes", 0)) == 0
            ):
                page["screens"] = old_page["screens"]
            had_missing = old_page.get("unavailable") or {}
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


async def _frozen_response(c: asyncpg.Connection, sealer: Sealer, day: date) -> dict[str, Any] | None:
    got = await latest(c, sealer, day)
    if got is None:
        return None
    # 旧版定稿只有作品 ID。按仍在的来源记录过滤展示，保留封存原件。
    page = got["page"]
    if drawings := page.get("drawn"):
        song_art = {r["id"] for r in await c.fetch(
            "SELECT id FROM atelier_works WHERE author = 'song_art' AND id = ANY($1::bigint[])",
            [d["work_id"] for d in drawings],
        )}
        page["drawn"] = [d for d in drawings if d["work_id"] not in song_art]
        got["counts"] = counts(page)
    return {"frozen": True, **{k: got[k] for k in ("date", "version", "versions", "frozen_at", "counts", "page")}}


async def view(conn: asyncpg.Connection | None, sealer: Sealer, settings: Any, day: date, *, now: datetime, nenrin: Any = None,
               pool: asyncpg.Pool | None = None, nenrin_timeout: float | None = None) -> dict[str, Any]:
    """给人看的这一天：有定稿读定稿；还没定稿（今天，或者还没扫到）现取一份，标明没定稿。"""
    if conn is not None:
        if (frozen := await _frozen_response(conn, sealer, day)) is not None:
            return frozen
    elif pool is not None:
        async with pool.acquire() as c:
            if (frozen := await _frozen_response(c, sealer, day)) is not None:
                return frozen
    page = await collect(conn, sealer, settings, day, now=now, nenrin=nenrin, pool=pool, nenrin_timeout=nenrin_timeout)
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
    """交给她收尾的材料：这一天他说的话、日记、经历、去过哪、录了什么、日程、做成什么、屏幕、听歌、读书、花销、当日拍板决定。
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
        decided.get("facts"), (page.get("reading") or {}).get("books"), (page.get("reading") or {}).get("highlights"),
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
    if (page.get("reading") or {}).get("books") or (page.get("reading") or {}).get("highlights"):
        pack["reading"] = page["reading"]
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
        if request.query_params.get("only") == "frozen":   # 复盘页只在定稿以后才显示这一块：没定稿就不为它把一天现取一遍
            async with state.pool.acquire() as conn:
                got = await latest(conn, state.sealer, day)
                out = ({"frozen": True, **{k: got[k] for k in ("date", "version", "versions", "frozen_at", "counts", "page")}} if got
                       else {"frozen": False, "date": day.isoformat(), "version": 0, "versions": 0, "frozen_at": None, "counts": {}, "page": None})
        else:
            out = await view(None, state.sealer, state.settings, day, now=now, nenrin=getattr(state, "nenrin", None), pool=state.pool, nenrin_timeout=4.0)
        return json_fn(200, out)

    return [Route("/api/day-page", api_day_page, methods=["GET"])]


domain_registry.register_day_page_reader(latest)
