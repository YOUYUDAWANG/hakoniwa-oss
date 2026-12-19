"""复盘后台自动整理与剖析调度（由 review_hub.py 外拆）。

负责：
1. 近 2 天已沉淀场次的切场、V3 精洗与重要对话自动剖析（默认不自动重洗历史积压）；
2. 会话级防重入锁 `hakoniwa.review.auto` 保护的 5 分钟主循环（每次至多 limit 场 + 晚间/清晨导师短评按需刷新）；
3. 兼容旧入口 `auto_analyze`。
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from . import recording_text, transcript_clean
from .brain import llm as brain_llm
from .config import Settings
from .review_rhythm import _safe_open, logical_review_date
from .seal import Sealer

log = logging.getLogger("hakoniwa.review_auto")

TIDY_ACTOR = "review.tidy"
TIDY_TRIES = 3
AUTO_ANALYZE_TRIES = 3
AUTO_ANALYZE_ACTOR = "auto:review"
AUTO_REVIEW_LOCK = "hakoniwa.review.auto"


def should_auto_analyze_daytime(row: Any, clean_obj: dict[str, Any]) -> bool:
    """白天沉淀后是否顺手自动出复盘要点：正事对话、打星重点或有实质内容的较长独白。"""
    if bool(row["flagged"]):
        return True
    ev = clean_obj.get("session_eval") if isinstance(clean_obj.get("session_eval"), dict) else {}
    eff_kind = str(ev.get("recommended_kind") or row["session_kind"] or "")
    if eff_kind == "substantive":
        return True
    if eff_kind == "monologue" and ev.get("show_in_day") and int(ev.get("kept_chars") or 0) >= 120:
        return True
    return False


def session_needs_clean(raw_clean: dict[str, Any], turns: list[dict[str, Any]], chunk_digest: str) -> bool:
    """本场是否仍需自动清洗：已有完整 V3 正式对话且录音切片未变（chunk_digest 相同）时，
    不因声纹软提示或行聚合微调而反复重洗历史场次。"""
    if raw_clean.get("source") != "llm_clean" or not transcript_clean.tidy_complete(raw_clean):
        return True
    if recording_text.clean_matches(raw_clean, turns):
        return False
    return not (
        bool(chunk_digest)
        and str(raw_clean.get("chunk_digest") or "") == chunk_digest
        and transcript_clean.dialogue_ready(raw_clean)
    )


def auto_analyze_target(now: datetime, tz: ZoneInfo) -> date | None:
    """晚间/清晨自动刷新导师短评的时段判定（22:00–02:00 / 04:00–06:00）。"""
    loc = now.astimezone(tz)
    if loc.hour >= 22:
        return logical_review_date(loc, tz)
    if 0 <= loc.hour < 2 or 4 <= loc.hour < 6:
        return logical_review_date(loc, tz) - timedelta(days=1)
    return None


async def _save_tries(conn: asyncpg.Connection, key: str, data: dict[str, int], actor: str) -> None:
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
           ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now(), updated_by = EXCLUDED.updated_by""",
        key, json.dumps(data), actor,
    )


async def _load_tries(conn: asyncpg.Connection, key: str) -> dict[str, int]:
    try:
        return json.loads(await conn.fetchval("SELECT value FROM settings WHERE key = $1", key) or "{}")
    except ValueError:
        return {}


async def tidy_pending_sessions(
    hub: Any,
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Settings,
    now: datetime,
    *,
    days: int = 2,
    limit: int = 6,
    settle_minutes: int = 20,
    backlog_days: int = 0,
    auto_analyze_important: bool = True,
    can_mail: bool = True,
    llm_transport: Any = None,
) -> dict[str, Any]:
    """最近几天录完且已沉淀超过 settle_minutes 的场次：先切场、精洗对话；重要对话顺手出复盘要点。"""
    tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
    cfg = await brain_llm.load_config(conn, sealer)
    if not cfg.ready:
        return {"skipped": "llm_not_ready"}
    today = logical_review_date(now.astimezone(tz), tz)
    since = await hub.cut_since(conn, today)
    for n in range(max(1, days)):
        d = today - timedelta(days=n)
        if d >= since:
            try:
                await hub.decide_session_cuts(conn, sealer, settings, d, now, settle_minutes=settle_minutes, llm_transport=llm_transport)
            except Exception as exc:  # noqa: BLE001
                log.warning("session cuts for %s failed: %s", d, str(exc)[:160])
        await hub.sync_recording_sessions(conn, sealer, settings, d)
    recent_from = today - timedelta(days=max(1, days) - 1)
    rows = await conn.fetch(
        """SELECT * FROM recording_sessions
           WHERE on_date >= $1 AND session_kind <> 'noise' AND ended_at <= $2 ORDER BY started_at DESC, id DESC""",
        today - timedelta(days=max(days, backlog_days, 1) - 1), now - timedelta(minutes=settle_minutes),
    )
    key = f"review.tidy:{today.isoformat()}"
    an_key = f"review.auto_analyze:{today.isoformat()}"
    tries = await _load_tries(conn, key)
    an_tries = await _load_tries(conn, an_key)
    people_by_id, people_by_name, aliases, people_by_aka = await hub._load_people_maps(conn, sealer)
    done: list[int] = []
    failed: list[int] = []
    analyzed: list[int] = []
    analyze_failed: list[int] = []
    worked = 0
    hit_rate_limit = False
    for r in rows:
        if hit_rate_limit or worked >= limit:
            break
        sid = int(r["id"])
        chunks = await recording_text.load_chunks(conn, sealer, r["chunk_ids"] or [])
        turns, _ = hub.parse_transcript_turns(
            chunks, tz, speaker_map=hub._json_dict(r["speaker_map"]), aliases=aliases,
            people_by_id=people_by_id, people_by_name=people_by_name, people_by_aka=people_by_aka)
        if not turns:
            continue
        raw_clean = hub._load_clean_obj(sealer, hub._row_clean_sealed(r))
        chunk_digest = str(r["chunk_digest"] or hub._chunk_digest(chunks))
        need_clean = session_needs_clean(raw_clean, turns, chunk_digest)
        existing = hub._clean_for_turns(raw_clean, turns) or (raw_clean if not need_clean else {})
        if (r["on_date"] < recent_from and existing.get("source") == "llm_clean" and transcript_clean.tidy_ready(existing)
                and not int((existing.get("tidy") or {}).get("failed_batches") or 0)):
            need_clean = False
        mark = f"{sid}:{chunk_digest or hub.turns_hash(turns)}"
        session_worked = False
        if need_clean and int(tries.get(mark, 0)) < TIDY_TRIES:
            session_worked = True
            tries[mark] = int(tries.get(mark, 0)) + 1
            await _save_tries(conn, key, tries, TIDY_ACTOR)
            limited = False
            try:
                res = await hub.clean_recording_session(conn, sealer, settings, sid, llm_transport=llm_transport)
                limited = bool(res.get("tidy_rate_limited"))
            except hub.ReviewError as exc:
                limited = exc.code == "rate_limited"
                log.warning("tidy session %s failed: %s", sid, str(exc.detail)[:160])
            except Exception as exc:  # noqa: BLE001
                log.warning("tidy session %s failed: %s", sid, str(exc)[:160])
            got = hub._load_clean_obj(sealer, await conn.fetchval("SELECT clean_sealed FROM recording_sessions WHERE id = $1", sid))
            ok = not session_needs_clean(got, turns, chunk_digest)
            (done if ok else failed).append(sid)
            if limited and not ok:
                tries[mark] = max(0, int(tries.get(mark, 1)) - 1)
                await conn.execute("UPDATE settings SET value = $2, updated_at = now() WHERE key = $1", key, json.dumps(tries))
                hit_rate_limit = True
                continue
            existing = got
        if (
            auto_analyze_important and not hit_rate_limit and r["on_date"] >= recent_from
            and not session_needs_clean(existing, turns, chunk_digest)
        ):
            latest_row = await conn.fetchrow("SELECT id, session_kind, flagged, analysis_sealed FROM recording_sessions WHERE id = $1", sid)
            if latest_row and should_auto_analyze_daytime(latest_row, existing):
                a_obj = hub._load_clean_obj(sealer, latest_row["analysis_sealed"])
                if not (a_obj.get("source") == "llm_verified" and not a_obj.get("stale_llm")) and int(an_tries.get(mark, 0)) < AUTO_ANALYZE_TRIES:
                    session_worked = True
                    an_tries[mark] = int(an_tries.get(mark, 0)) + 1
                    await _save_tries(conn, an_key, an_tries, AUTO_ANALYZE_ACTOR)
                    try:
                        await hub.analyze_recording_session(
                            conn, sealer, settings, sid, skip_clean=True, can_mail=can_mail, llm_transport=llm_transport,
                        )
                    except Exception as exc:  # noqa: BLE001
                        log.warning("daytime auto analyze session %s failed: %s", sid, str(exc)[:160])
                    got_a = hub._load_clean_obj(sealer, await conn.fetchval("SELECT analysis_sealed FROM recording_sessions WHERE id = $1", sid))
                    (analyzed if (got_a.get("source") == "llm_verified" and not got_a.get("stale_llm")) else analyze_failed).append(sid)
        if session_worked:
            worked += 1
    return {"done": done, "failed": failed, "analyzed": analyzed, "analyze_failed": analyze_failed}


async def auto_review_cycle(
    hub: Any,
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Settings,
    now: datetime,
    *,
    days: int = 2,
    limit: int = 1,
    settle_minutes: int = 20,
    force_mentor: bool = False,
    llm_transport: Any = None,
) -> dict[str, Any]:
    """统一自动整理主循环（hakoniwa-review.timer 每 5 分钟触发）：防重入锁 → 近 2 天整理剖析 → 晚间导师短评按需刷新。"""
    if not await conn.fetchval("SELECT pg_try_advisory_lock(hashtext($1))", AUTO_REVIEW_LOCK):
        return {"skipped": "busy"}
    try:
        tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
        if not (await brain_llm.load_config(conn, sealer)).ready:
            return {"skipped": "llm_not_ready"}
        out = await tidy_pending_sessions(
            hub, conn, sealer, settings, now,
            days=days, limit=limit, settle_minutes=settle_minutes, backlog_days=0,
            auto_analyze_important=True, can_mail=True, llm_transport=llm_transport,
        )
        # 2026-11-26：取消晚间 22:00 自动出导师短评（避免与 22:45 睡前降落跑道冲突），仅在显式 force_mentor 时刷新。
        target = logical_review_date(now.astimezone(tz), tz) if force_mentor else None
        mentor_refreshed = False
        if target is not None:
            m_key = f"review.auto_analyze:{target.isoformat()}"
            m_tries = await _load_tries(conn, m_key)
            if int(m_tries.get("mentor_fails", 0)) < 3:
                dr_row = await conn.fetchrow("SELECT mentor_critique, updated_at FROM daily_reviews WHERE on_date = $1", target)
                has_llm_mentor = False
                if dr_row and dr_row["mentor_critique"]:
                    try:
                        cached_m = json.loads(_safe_open(sealer, dr_row["mentor_critique"]) or "{}")
                        has_llm_mentor = isinstance(cached_m, dict) and cached_m.get("source") == "llm"
                    except ValueError:
                        has_llm_mentor = False
                should_check = (
                    bool(out.get("done") or out.get("analyzed")) or not has_llm_mentor
                    or (dr_row is not None and dr_row["updated_at"] is not None and dr_row["updated_at"] < now - timedelta(minutes=30))
                )
                if should_check:
                    try:
                        snap = await hub.build_daily_review(
                            conn, sealer, settings, on_d=target, today_d=logical_review_date(now.astimezone(tz), tz),
                            now_dt=now, refresh_mentor=True, llm_transport=llm_transport,
                        )
                        if (snap.get("mentor") or {}).get("source") == "llm":
                            mentor_refreshed = True
                        else:
                            m_tries["mentor_fails"] = int(m_tries.get("mentor_fails", 0)) + 1
                            await _save_tries(conn, m_key, m_tries, AUTO_ANALYZE_ACTOR)
                    except Exception as exc:  # noqa: BLE001
                        m_tries["mentor_fails"] = int(m_tries.get("mentor_fails", 0)) + 1
                        await _save_tries(conn, m_key, m_tries, AUTO_ANALYZE_ACTOR)
                        log.warning("auto mentor critique for %s failed: %s", target, str(exc)[:160])
        out["mentor_refreshed"] = mentor_refreshed
        return out
    finally:
        await conn.execute("SELECT pg_advisory_unlock(hashtext($1))", AUTO_REVIEW_LOCK)


async def auto_analyze(
    hub: Any,
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Settings,
    now: datetime,
    *,
    limit: int = 12,
    force: bool = False,
    refresh_daily_mentor: bool = False,
    llm_transport: Any = None,
) -> dict[str, Any]:
    """兼容入口：按晚间时段剖析指定逻辑日未剖析正事录音，并按需刷新导师短评。"""
    tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
    target = auto_analyze_target(now, tz) or (logical_review_date(now.astimezone(tz), tz) if force else None)
    if target is None:
        return {"skipped": "not_time"}
    if not (await brain_llm.load_config(conn, sealer)).ready:
        return {"skipped": "llm_not_ready", "date": target.isoformat()}
    await hub.sync_recording_sessions(conn, sealer, settings, target)
    rows = await conn.fetch(
        "SELECT id, session_kind, flagged, clean_sealed, analysis_sealed FROM recording_sessions WHERE on_date = $1 ORDER BY started_at, id",
        target,
    )
    key = f"review.auto_analyze:{target.isoformat()}"
    tries = await _load_tries(conn, key)
    analyzed: list[int] = []
    failed: list[int] = []
    for r in rows:
        if len(analyzed) + len(failed) >= limit:
            break
        clean_obj = hub._load_clean_obj(sealer, r["clean_sealed"]) if r["clean_sealed"] else {}
        llm_eval = clean_obj.get("session_eval") if isinstance(clean_obj.get("session_eval"), dict) else {}
        eff_kind = str(llm_eval.get("recommended_kind") or r["session_kind"] or "")
        if eff_kind == "noise" and not r["flagged"]:
            continue
        if eff_kind not in ("substantive", "monologue") and not r["flagged"]:
            continue
        if eff_kind == "monologue" and not r["flagged"] and not llm_eval.get("show_in_day"):
            continue
        try:
            a_obj = json.loads(_safe_open(sealer, r["analysis_sealed"]) or "{}")
        except ValueError:
            a_obj = {}
        if a_obj.get("source") == "llm_verified" and not a_obj.get("stale_llm"):
            continue
        sid = int(r["id"])
        if int(tries.get(str(sid), 0)) >= AUTO_ANALYZE_TRIES:
            continue
        tries[str(sid)] = int(tries.get(str(sid), 0)) + 1
        await _save_tries(conn, key, tries, AUTO_ANALYZE_ACTOR)
        try:
            await hub.analyze_recording_session(conn, sealer, settings, sid, can_mail=True, llm_transport=llm_transport)
        except Exception as exc:  # noqa: BLE001
            log.warning("auto analyze session %s failed: %s", sid, str(exc)[:160])
        try:
            got = json.loads(_safe_open(sealer, await conn.fetchval(
                "SELECT analysis_sealed FROM recording_sessions WHERE id = $1", sid)) or "{}")
        except ValueError:
            got = {}
        (analyzed if got.get("source") == "llm_verified" else failed).append(sid)
    if refresh_daily_mentor and int(tries.get("mentor", 0)) < 3:
        try:
            tries["mentor"] = int(tries.get("mentor", 0)) + 1
            await _save_tries(conn, key, tries, AUTO_ANALYZE_ACTOR)
            await hub.build_daily_review(
                conn, sealer, settings, on_d=target, today_d=logical_review_date(now.astimezone(tz), tz),
                now_dt=now, refresh_mentor=True, llm_transport=llm_transport,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("auto mentor critique for %s failed: %s", target, str(exc)[:160])
    return {"date": target.isoformat(), "analyzed": analyzed, "failed": failed}
