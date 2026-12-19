"""统一生活态投影引擎（Stage 1 单一真源，2026-11-26）。

数据链：原始领域表 → life_dirty(事务内标脏) → life_episodes + life_days + goal_observations →
        脉冲(_pulse_him_now) / 台面(desk_pack) / 观测台(observatory) / 日页(day_page) / 复盘 / MCP context / HTTP API。

约束：
- 绝不向普通 read 作用域的 goals / goal_logs 写入睡眠、健康或习惯观察；
- 仅语义摘要变化时增版，不比较每次加密不同的密文；
- 回填与实时共用同一套 recompute_day 算法，回填零通知、零唤醒副作用。
"""

from __future__ import annotations

import json
import logging
import statistics
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import adhd_sessions, apns, clock, domains, life_outing, life_state_math, screen_time, viewer, workshop_state
from .auth import Principal
from .seal import Sealer

log = logging.getLogger("hakoniwa.life_state")

ALGORITHM_VERSION = 3
DEFAULT_TZ = "Asia/Tokyo"
DIRTY_LEASE_SECONDS = 120
STATE_VALID_SECONDS = 300
WATCH_FRESH_FOR = timedelta(minutes=20)


def stationary_start(snapshot: dict, at: datetime) -> datetime | None:
    """只延续最近可信的同一静坐段。缺采、倒序、空状态均不能证明连续。"""
    if snapshot.get("activity_state") != "静坐":
        return None
    try:
        start = datetime.fromisoformat(str(snapshot.get("stationary_since")))
        seen = datetime.fromisoformat(str(snapshot.get("captured_at")))
        if start <= seen <= at and at - seen <= WATCH_FRESH_FOR:
            return start
    except (TypeError, ValueError):
        pass
    return None


_DAILY_METRIC_KINDS: dict[str, tuple[str, str, str]] = {
    "hrv_ms": ("心率变异性", "ms", "median"),
    "resting_hr_bpm": ("静息心率", "bpm", "median"),
    "steps": ("步数", "步", "metric"),
    "exercise_min": ("运动", "分钟", "metric"),
    "daylight_min": ("日光下时间", "分钟", "metric"),
    "walking_speed_kmh": ("步行速度", "km/h", "median"),
    "wrist_temp_c": ("睡眠手腕温度", "°C", "median"),
    "active_energy_kcal": ("活动能量", "kcal", "metric"),
    "stand_hours": ("站立小时", "小时", "metric"),
}


def _open_json(sealer: Sealer, raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        txt = sealer.open(raw) if str(raw).startswith("enc:") else str(raw)
        obj = json.loads(txt)
        return obj if isinstance(obj, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


async def mark_dirty(
    conn: asyncpg.Connection,
    days: list[date] | set[date],
    *,
    reason: str,
    tz_id: str = DEFAULT_TZ,
    affected_from: datetime | None = None,
    affected_to: datetime | None = None,
    notify: bool = True,
) -> int:
    """在真实数据写入同一事务内标脏受影响自然日；重复导入只递增 generation，不膨胀队列。"""
    unique_days = sorted({d for d in days if isinstance(d, date)})
    if not unique_days:
        return 0
    reason_tag = str(reason or "update")[:60]
    for d in unique_days:
        await conn.execute(
            """INSERT INTO life_dirty (tz_id, local_day, generation, affected_from, affected_to, reasons, pending_since, lease_until, updated_at)
               VALUES ($1, $2, 1, $3, $4, jsonb_build_array($5::text), now(), NULL, now())
               ON CONFLICT (tz_id, local_day) DO UPDATE
                 SET generation = life_dirty.generation + 1,
                     affected_from = CASE
                       WHEN life_dirty.affected_from IS NULL THEN EXCLUDED.affected_from
                       WHEN EXCLUDED.affected_from IS NULL THEN life_dirty.affected_from
                       ELSE LEAST(life_dirty.affected_from, EXCLUDED.affected_from)
                     END,
                     affected_to = CASE
                       WHEN life_dirty.affected_to IS NULL THEN EXCLUDED.affected_to
                       WHEN EXCLUDED.affected_to IS NULL THEN life_dirty.affected_to
                       ELSE GREATEST(life_dirty.affected_to, EXCLUDED.affected_to)
                     END,
                     reasons = CASE
                       WHEN life_dirty.reasons @> jsonb_build_array($5::text) THEN life_dirty.reasons
                       WHEN jsonb_array_length(life_dirty.reasons) >= 12 THEN life_dirty.reasons
                       ELSE life_dirty.reasons || jsonb_build_array($5::text)
                     END,
                     lease_until = NULL,
                     updated_at = now()""",
            tz_id, d, affected_from, affected_to, reason_tag,
        )
    if notify:
        await conn.execute("SELECT pg_notify('alife_events', 'life_dirty')")
    return len(unique_days)


async def _load_day_metrics(
    conn: asyncpg.Connection,
    local_day: date,
    tz: ZoneInfo,
) -> tuple[dict[str, dict[str, Any]], datetime | None, bool]:
    """读取 local_day 的主要生理与活动特征（来自 health_samples 与 health_metrics）。"""
    day_lo = datetime.combine(local_day, time.min, tz)
    day_hi = day_lo + timedelta(days=1)
    has_any = bool(await conn.fetchval("SELECT EXISTS(SELECT 1 FROM health_samples LIMIT 1) OR EXISTS(SELECT 1 FROM health_metrics LIMIT 1)"))

    sample_kinds = [k for _, (k, _, agg) in _DAILY_METRIC_KINDS.items() if agg == "median"]
    sample_aliases = domains.health_kind_aliases_for(sample_kinds)
    s_rows = await conn.fetch(
        """SELECT kind, value, unit, measured_at FROM health_samples
           WHERE kind = ANY($1::text[])
             AND ((measured_at >= $2 AND measured_at < $3) OR (measured_at IS NULL AND on_date = $4))""",
        sample_aliases, day_lo, day_hi, local_day,
    )
    by_sample_kind: dict[str, list[float]] = {}
    latest_ts: dict[str, datetime] = {}
    observed_through: datetime | None = None
    for r in s_rows:
        canon_k, default_u = domains.canonical_health_metric(str(r["kind"]))
        if r["value"] is not None:
            raw_u = str(r["unit"] or "").strip() or default_u
            _, norm_v = domains.normalize_health_unit(canon_k, raw_u, r["value"])
            by_sample_kind.setdefault(canon_k, []).append(float(norm_v))
        ts = r["measured_at"]
        if isinstance(ts, datetime):
            if canon_k not in latest_ts or ts > latest_ts[canon_k]:
                latest_ts[canon_k] = ts
            if observed_through is None or ts > observed_through:
                observed_through = ts

    # 也查当天最新任意健康样本时间戳，用于 honest observed_through
    max_any_ts = await conn.fetchval(
        "SELECT max(measured_at) FROM health_samples WHERE measured_at >= $1 AND measured_at < $2",
        day_lo, day_hi,
    )
    if isinstance(max_any_ts, datetime) and (observed_through is None or max_any_ts > observed_through):
        observed_through = max_any_ts

    all_kinds = [k for _, (k, _, _) in _DAILY_METRIC_KINDS.items()] + ["睡眠"]
    by_metric_kind = await domains.health_day_metrics(conn, local_day, kinds=all_kinds)

    metrics_out: dict[str, dict[str, Any]] = {}
    for key, (cn_kind, unit, agg) in _DAILY_METRIC_KINDS.items():
        val: float | None = None
        obs_at: str | None = None
        metric_entry = by_metric_kind.get(cn_kind)
        if agg == "median" and by_sample_kind.get(cn_kind) and not (metric_entry and metric_entry.get("has_manual")):
            val = round(float(statistics.median(by_sample_kind[cn_kind])), 2)
            if cn_kind in latest_ts:
                obs_at = latest_ts[cn_kind].astimezone(tz).isoformat()
        elif metric_entry and metric_entry["value"] is not None:
            val = round(float(metric_entry["value"]), 2)
            if isinstance(metric_entry["updated_at"], datetime):
                obs_at = metric_entry["updated_at"].astimezone(tz).isoformat()
        metrics_out[key] = {
            "value": val,
            "unit": unit,
            "state": "fresh" if val is not None else ("missing" if has_any else "unconfigured"),
            "observed_at": obs_at,
        }
    return metrics_out, observed_through, has_any


async def _sync_sleep_episodes(
    conn: asyncpg.Connection,
    sealer: Sealer,
    local_day: date,
    tz_id: str,
    episodes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """幂等写入当天睡眠/午睡 life_episodes，语义未变不增版；样本被删除时清理陈旧片段。"""
    keep_keys = [ep["anchor_key"] for ep in episodes]
    if keep_keys:
        await conn.execute(
            """DELETE FROM life_episodes
               WHERE tz_id = $1 AND local_day = $2 AND kind IN ('sleep', 'sleep_nap', 'sleep_extra')
                 AND NOT (anchor_key = ANY($3::text[]))""",
            tz_id, local_day, keep_keys,
        )
    else:
        await conn.execute(
            "DELETE FROM life_episodes WHERE tz_id = $1 AND local_day = $2 AND kind IN ('sleep', 'sleep_nap', 'sleep_extra')",
            tz_id, local_day,
        )

    refs: list[dict[str, Any]] = []
    for ep in episodes:
        basis_obj = {
            "kind": ep["kind"],
            "start_at": ep["start_at"].isoformat(),
            "end_at": ep["end_at"].isoformat() if ep["end_at"] else None,
            "status": ep["status"],
            "payload": ep["payload"],
        }
        digest = life_state_math.semantic_digest(basis_obj)
        existing = await conn.fetchrow(
            "SELECT id, revision, basis_digest FROM life_episodes WHERE anchor_key = $1",
            ep["anchor_key"],
        )
        if existing and existing["basis_digest"] == digest:
            refs.append({"id": str(existing["id"]), "kind": ep["kind"], "anchor_key": ep["anchor_key"], "revision": int(existing["revision"])})
            continue
        sealed = sealer.seal(json.dumps(ep["payload"], ensure_ascii=False))
        row = await conn.fetchrow(
            """INSERT INTO life_episodes (kind, anchor_key, tz_id, local_day, start_at, end_at, revision, status, basis_digest, payload_sealed, computed_at, updated_at)
               VALUES ($1, $2, $3, $4, $5, $6, 1, $7, $8, $9, now(), now())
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
            ep["kind"], ep["anchor_key"], tz_id, local_day, ep["start_at"], ep["end_at"], ep["status"], digest, sealed,
        )
        refs.append({"id": str(row["id"]), "kind": ep["kind"], "anchor_key": ep["anchor_key"], "revision": int(row["revision"])})
    return refs


async def _sync_goal_observations(
    conn: asyncpg.Connection,
    sealer: Sealer,
    local_day: date,
    features: dict[str, Any],
    baseline: dict[str, Any],
    evidence_rev: int,
    episode_refs: list[dict[str, Any]],
) -> None:
    """只对带私域 measure_spec_sealed 的进行中习惯目标更新 goal_observations，绝不碰普通 read 可读的 goal_logs。"""
    goal_rows = await conn.fetch(
        "SELECT id, measure_spec_sealed FROM goals WHERE status = '进行中' AND measure_spec_sealed <> '' ORDER BY id"
    )
    if not goal_rows:
        return
    refs_sealed = sealer.seal(json.dumps(episode_refs, ensure_ascii=False))
    for g in goal_rows:
        spec = _open_json(sealer, g["measure_spec_sealed"])
        if not spec:
            continue
        existing = await conn.fetchrow(
            "SELECT user_override_sealed FROM goal_observations WHERE goal_id = $1 AND evaluation_day = $2",
            int(g["id"]), local_day,
        )
        override = _open_json(sealer, existing["user_override_sealed"]) if existing else None
        result = life_state_math.evaluate_habit_goal(spec, features, baseline, user_override=override)
        res_sealed = sealer.seal(json.dumps(result, ensure_ascii=False))
        await conn.execute(
            """INSERT INTO goal_observations
                 (goal_id, evaluation_day, rule_version, evidence_revision, result_sealed, source_refs_sealed, computed_at, updated_at)
               VALUES ($1, $2, $3, $4, $5, $6, now(), now())
               ON CONFLICT (goal_id, evaluation_day) DO UPDATE
                 SET rule_version = EXCLUDED.rule_version,
                     evidence_revision = EXCLUDED.evidence_revision,
                     result_sealed = EXCLUDED.result_sealed,
                     source_refs_sealed = EXCLUDED.source_refs_sealed,
                     computed_at = now(),
                     updated_at = now()""",
            int(g["id"]), local_day, int(spec.get("rule_version") or 1), evidence_rev, res_sealed, refs_sealed,
        )


async def _classify_day_from_samples(
    conn: asyncpg.Connection,
    local_day: date,
    tz: ZoneInfo,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """只从健康样本得出这一天的睡眠分栏，不写表、不建基线。"""
    day_lo = datetime.combine(local_day, time.min, tz)
    day_hi = day_lo + timedelta(days=1)
    segs = await domains.load_sleep_sample_segments(conn, day_lo, day_hi, tz, kinds=("睡眠", "卧床时间"))
    merged = domains.merge_sleep_episodes(segs, tz, include_in_bed=True)
    fb_metrics = await domains.health_day_metrics(conn, local_day, kinds=("睡眠",))
    fallback_hrs = float(fb_metrics["睡眠"]["value"]) if "睡眠" in fb_metrics else None
    has_any = bool(segs or fallback_hrs is not None)
    return life_state_math.classify_day_sleep(
        merged, local_day, tz, fallback_metric_hours=fallback_hrs, has_any_health_data=has_any,
    )


async def recompute_day(
    conn: asyncpg.Connection,
    sealer: Sealer,
    local_day: date,
    *,
    tz_id: str = DEFAULT_TZ,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """从原始领域证据重建单个自然日的睡眠片段、日特征、28 天个人基线与私域目标观察。"""
    tz = ZoneInfo(tz_id)
    day_lo = datetime.combine(local_day, time.min, tz)
    day_hi = day_lo + timedelta(days=1)

    metrics_out, observed_through, has_any_health = await _load_day_metrics(conn, local_day, tz)
    segs = await domains.load_sleep_sample_segments(conn, day_lo, day_hi, tz, kinds=("睡眠", "卧床时间"))
    merged = domains.merge_sleep_episodes(segs, tz, include_in_bed=True)

    fb_metrics = await domains.health_day_metrics(conn, local_day, kinds=("睡眠",))
    fallback_hrs = float(fb_metrics["睡眠"]["value"]) if "睡眠" in fb_metrics else None
    sleep_feat, canonical_eps = life_state_math.classify_day_sleep(
        merged, local_day, tz, fallback_metric_hours=fallback_hrs, has_any_health_data=has_any_health,
    )
    ep_refs = await _sync_sleep_episodes(conn, sealer, local_day, tz_id, canonical_eps)
    sleep_feat["evidence_refs"] = [r["id"] for r in ep_refs if r["kind"] == "sleep"]
    if sleep_feat.get("observed_at"):
        sl_ts = datetime.fromisoformat(sleep_feat["observed_at"])
        if observed_through is None or sl_ts > observed_through:
            observed_through = sl_ts

    # Stage 2：补齐挂起的手表 75 秒书签片段、六路手机信号消费与外出收口聚合
    await life_outing.refresh_pending_bookmarks(conn, sealer, local_day, tz)
    phone_signals = await life_outing.load_phone_signals_summary(conn, sealer, local_day, tz)
    outing_eps, place_suggestion = await life_outing.build_day_outings(conn, sealer, local_day, tz)
    outing_refs = await life_outing.sync_day_outings(conn, sealer, local_day, tz_id, outing_eps)
    all_refs = ep_refs + outing_refs

    features = {
        "day": local_day.isoformat(),
        "timezone": tz_id,
        "sleep": sleep_feat,
        "metrics": metrics_out,
        "phone_signals": phone_signals,
        "outings_count": len(outing_eps),
        "place_suggestion": place_suggestion,
        "episode_refs": all_refs,
    }

    # 过去 28 个自然日（不含今天）的日特征 -> 个人基线（基线变化不再递归标脏）
    prior_rows = await conn.fetch(
        """SELECT local_day, algorithm_version, features_sealed FROM life_days
           WHERE tz_id = $1 AND local_day >= $2 AND local_day < $3
           ORDER BY local_day ASC""",
        tz_id, local_day - timedelta(days=life_state_math.BASELINE_WINDOW_DAYS), local_day,
    )
    prior_features = []
    for r in prior_rows:
        feat = _open_json(sealer, r["features_sealed"]) or {}
        if int(r["algorithm_version"] or 0) < ALGORITHM_VERSION and isinstance(feat, dict):
            # 旧投影里的拆夜小时数是错的。基线只重算睡眠分栏，不递归整日重建。
            fresh_sl, _eps = await _classify_day_from_samples(conn, r["local_day"], tz)
            feat = dict(feat)
            feat["sleep"] = fresh_sl
        prior_features.append(feat)
    baseline = life_state_math.compute_personal_baseline(prior_features, features)

    digest = life_state_math.semantic_digest({"v": ALGORITHM_VERSION, "features": features, "baseline": baseline})
    existing = await conn.fetchrow(
        "SELECT revision, inputs_digest, computed_at FROM life_days WHERE tz_id = $1 AND local_day = $2",
        tz_id, local_day,
    )
    if existing and existing["inputs_digest"] == digest:
        rev = int(existing["revision"])
    else:
        feat_sealed = sealer.seal(json.dumps(features, ensure_ascii=False))
        base_sealed = sealer.seal(json.dumps(baseline, ensure_ascii=False))
        row = await conn.fetchrow(
            """INSERT INTO life_days
                 (tz_id, local_day, revision, algorithm_version, inputs_digest, observed_through, computed_at, features_sealed, baseline_sealed)
               VALUES ($1, $2, 1, $3, $4, $5, now(), $6, $7)
               ON CONFLICT (tz_id, local_day) DO UPDATE
                 SET revision = life_days.revision + 1,
                     algorithm_version = EXCLUDED.algorithm_version,
                     inputs_digest = EXCLUDED.inputs_digest,
                     observed_through = EXCLUDED.observed_through,
                     computed_at = now(),
                     features_sealed = EXCLUDED.features_sealed,
                     baseline_sealed = EXCLUDED.baseline_sealed
               RETURNING revision""",
            tz_id, local_day, ALGORITHM_VERSION, digest, observed_through, feat_sealed, base_sealed,
        )
        rev = int(row["revision"])

    await _sync_goal_observations(conn, sealer, local_day, features, baseline, rev, ep_refs)
    del now_dt
    return {
        "day": local_day.isoformat(),
        "timezone": tz_id,
        "revision": rev,
        "observed_through": observed_through.astimezone(tz).isoformat() if observed_through else None,
        "features": features,
        "baseline": baseline,
    }


async def process_dirty_batch(
    pool: asyncpg.Pool,
    sealer: Sealer,
    *,
    limit: int = 14,
    now_dt: datetime | None = None,
) -> dict[str, int]:
    """用短事务 FOR UPDATE SKIP LOCKED 领取脏窗并按 generation 提交，旧 worker 绝不覆盖新代。"""
    claimed: list[tuple[str, date, int]] = []
    async with pool.acquire() as conn, conn.transaction():
        rows = await conn.fetch(
            """SELECT tz_id, local_day, generation FROM life_dirty
               WHERE lease_until IS NULL OR lease_until < now()
               ORDER BY local_day ASC, pending_since ASC
               LIMIT $1
               FOR UPDATE SKIP LOCKED""",
            max(1, int(limit)),
        )
        for r in rows:
            await conn.execute(
                "UPDATE life_dirty SET lease_until = now() + ($3 * interval '1 second') WHERE tz_id = $1 AND local_day = $2",
                r["tz_id"], r["local_day"], DIRTY_LEASE_SECONDS,
            )
            claimed.append((str(r["tz_id"]), r["local_day"], int(r["generation"])))

    processed = 0
    requeued = 0
    processed_days: list[date] = []
    for tz_id, local_day, gen in claimed:
        try:
            async with pool.acquire() as conn, conn.transaction():
                await recompute_day(conn, sealer, local_day, tz_id=tz_id, now_dt=now_dt)
                deleted = await conn.execute(
                    "DELETE FROM life_dirty WHERE tz_id = $1 AND local_day = $2 AND generation = $3",
                    tz_id, local_day, gen,
                )
                if deleted == "DELETE 1":
                    processed += 1
                    processed_days.append(local_day)
                else:
                    # 重算期间又有新数据写进同一天（generation 已递增）：放开租约待下一拍再算
                    await conn.execute(
                        "UPDATE life_dirty SET lease_until = NULL WHERE tz_id = $1 AND local_day = $2",
                        tz_id, local_day,
                    )
                    requeued += 1
        except Exception:  # noqa: BLE001
            log.exception("life_state recompute failed for %s (%s)", local_day, tz_id)
            async with pool.acquire() as conn:
                await conn.execute(
                    "UPDATE life_dirty SET lease_until = NULL WHERE tz_id = $1 AND local_day = $2",
                    tz_id, local_day,
                )
    return {"claimed": len(claimed), "processed": processed, "requeued": requeued, "processed_days": processed_days}


async def backfill_recent(
    pool: asyncpg.Pool,
    sealer: Sealer,
    *,
    days: int = 28,
    today_d: date | None = None,
    tz_id: str = DEFAULT_TZ,
) -> dict[str, Any]:
    """按时间正序影子回填近 N 天（0 推送、0 唤醒、0 外部副作用），保证每天的 28 天基线都只看之前日子。"""
    anchor = today_d or clock.today()
    span = max(1, min(int(days), 90))
    start_d = anchor - timedelta(days=span)
    done = 0
    d = start_d
    while d <= anchor:
        async with pool.acquire() as conn, conn.transaction():
            await recompute_day(conn, sealer, d, tz_id=tz_id)
        done += 1
        d += timedelta(days=1)
    return {"from": start_d.isoformat(), "to": anchor.isoformat(), "days": done, "tz_id": tz_id}


async def ensure_day(
    conn: asyncpg.Connection,
    sealer: Sealer,
    local_day: date,
    *,
    tz_id: str = DEFAULT_TZ,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """读取 life_days 单日投影；若缺失或算法版本落后或仍有挂起脏窗则就地重建。"""
    row = await conn.fetchrow(
        """SELECT d.revision, d.algorithm_version, d.observed_through, d.computed_at,
                  d.features_sealed, d.baseline_sealed,
                  EXISTS(SELECT 1 FROM life_dirty ld WHERE ld.tz_id = $1 AND ld.local_day = $2) AS is_dirty
           FROM life_days d WHERE d.tz_id = $1 AND d.local_day = $2""",
        tz_id, local_day,
    )
    if row is None or int(row["algorithm_version"] or 0) < ALGORITHM_VERSION or bool(row["is_dirty"]):
        return await recompute_day(conn, sealer, local_day, tz_id=tz_id, now_dt=now_dt)
    tz = ZoneInfo(tz_id)
    return {
        "day": local_day.isoformat(),
        "timezone": tz_id,
        "revision": int(row["revision"]),
        "observed_through": row["observed_through"].astimezone(tz).isoformat() if row["observed_through"] else None,
        "computed_at": row["computed_at"].astimezone(tz).isoformat() if row["computed_at"] else None,
        "features": _open_json(sealer, row["features_sealed"]),
        "baseline": _open_json(sealer, row["baseline_sealed"]),
    }


async def get_day_sleep(
    conn: asyncpg.Connection,
    sealer: Sealer,
    local_day: date,
    *,
    tz_id: str = DEFAULT_TZ,
    allow_write: bool = False,
) -> dict[str, Any]:
    """所有页面与接口读取单日规范睡眠的唯一入口（默认纯只读，不因读取触发写表）。"""
    if allow_write:
        pack = await ensure_day(conn, sealer, local_day, tz_id=tz_id)
        sl = dict((pack.get("features") or {}).get("sleep") or {})
        sl["day"] = local_day.isoformat()
        sl["revision"] = pack["revision"]
        return sl

    row = await conn.fetchrow(
        """SELECT d.revision, d.algorithm_version, d.features_sealed,
                  EXISTS(SELECT 1 FROM life_dirty ld WHERE ld.tz_id = $1 AND ld.local_day = $2) AS is_dirty
           FROM life_days d WHERE d.tz_id = $1 AND d.local_day = $2""",
        tz_id, local_day,
    )
    if row is not None and int(row["algorithm_version"] or 0) >= ALGORITHM_VERSION and not bool(row["is_dirty"]):
        sl = dict(_open_json(sealer, row["features_sealed"]).get("sleep") or {})
        sl["day"] = local_day.isoformat()
        sl["revision"] = int(row["revision"])
        return sl

    # 未预计算或尚有未消费脏窗时，纯内存按同一套分栏算法即时算（零写表副作用）
    tz = ZoneInfo(tz_id)
    sl, _ = await _classify_day_from_samples(conn, local_day, tz)
    sl["day"] = local_day.isoformat()
    sl["revision"] = int(row["revision"]) if row is not None else 0
    return sl


async def sleep_7d_dots(
    conn: asyncpg.Connection,
    sealer: Sealer,
    end_day: date,
    *,
    tz_id: str = DEFAULT_TZ,
) -> list[dict[str, Any]]:
    """近 7 晚零羞耻圆点序列（oldest -> newest）：满/可/偏短/残片/无数据，绝不打分或标失败。"""
    start_d = end_day - timedelta(days=6)
    rows = await conn.fetch(
        """SELECT local_day, features_sealed FROM life_days
           WHERE tz_id = $1 AND local_day BETWEEN $2 AND $3
           ORDER BY local_day ASC""",
        tz_id, start_d, end_day,
    )
    by_day = {r["local_day"]: _open_json(sealer, r["features_sealed"]).get("sleep") for r in rows}
    dots: list[dict[str, Any]] = []
    for i in range(7):
        d = start_d + timedelta(days=i)
        sl = by_day.get(d)
        if sl is None:
            sl = await get_day_sleep(conn, sealer, d, tz_id=tz_id)
        dots.append({
            "day": d.isoformat(),
            "status": life_state_math.sleep_dot_status(sl),
            "hours": sl.get("hours") if isinstance(sl, dict) else None,
            "bedtime": sl.get("bedtime_clock") if isinstance(sl, dict) else None,
            "wake": sl.get("wake_clock") if isinstance(sl, dict) else None,
            "state": sl.get("state") if isinstance(sl, dict) else "missing",
        })
    return dots


async def sleep_summary_for_pulse(
    conn: asyncpg.Connection,
    sealer: Sealer,
    jst_now: datetime,
    *,
    tz_id: str = DEFAULT_TZ,
) -> str:
    """给虹夏 [实时脉搏] 头部的一句真实睡眠事实（彻底取代已删的英文 ILIKE '%sleep%' SQL）。"""
    tz = ZoneInfo(tz_id)
    local_day = jst_now.astimezone(tz).date()
    sl = await get_day_sleep(conn, sealer, local_day, tz_id=tz_id)
    if sl.get("hours") is None and jst_now.astimezone(tz).hour < 6:
        sl = await get_day_sleep(conn, sealer, local_day - timedelta(days=1), tz_id=tz_id)
    status = str(sl.get("completeness") or "")
    hrs = sl.get("night_effective_hours")
    if hrs is None:
        hrs = sl.get("hours")
    nap = float(sl.get("nap_hours") or 0.0)
    bed_hrs = float(sl.get("unstaged_in_bed_hours") or 0.0)
    if status == "in_bed_only" and bed_hrs > 0:
        return f"昨晚有 {bed_hrs:.1f} 小时卧床记录，没有睡眠分期"
    if hrs is None:
        if nap > 0:
            return f"没有夜间睡眠，午睡 {nap:.1f} 小时"
        return ""
    if status == "fragment_or_unworn" or sl.get("is_partial"):
        return f"昨晚只录到 {float(hrs):.1f} 小时，分不清是短睡还是没录全（不按失眠判）"
    bed = sl.get("bedtime_clock")
    wake = sl.get("wake_clock")
    window = f"{bed}→{wake} " if bed and wake else ""
    extra = ""
    if status == "split_night":
        extra = "，夜间分了几段已合并"
    elif bed_hrs > 0:
        extra = f"，另有未分期卧床 {bed_hrs:.1f} 小时"
    if nap > 0:
        extra += f"，午睡 {nap:.1f} 小时"
    return f"昨晚 {window}睡了 {float(hrs):.1f} 小时{extra}"


async def read_state(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    day: date,
    tz_id: str = DEFAULT_TZ,
    now_dt: datetime | None = None,
    include: set[str] | tuple[str, ...] = ("now", "episodes", "baseline", "momentum"),
) -> dict[str, Any]:
    """统一生活态只读视图（HTTP /api/life/state 与 MCP hakoniwa_nijika_context 共用）。"""
    tz = ZoneInfo(tz_id)
    cur_now = (now_dt or clock.now()).astimezone(tz)
    want = set(include)
    pack = await ensure_day(conn, sealer, day, tz_id=tz_id, now_dt=cur_now)
    valid_until = (cur_now + timedelta(seconds=STATE_VALID_SECONDS)).isoformat(timespec="seconds")

    out: dict[str, Any] = {
        "schema_version": 1,
        "day": day.isoformat(),
        "timezone": tz_id,
        "revision": int(pack["revision"]),
        "computed_at": pack.get("computed_at") or cur_now.isoformat(timespec="seconds"),
        "observed_through": pack.get("observed_through"),
        "valid_until": valid_until,
    }
    features = pack.get("features") or {}
    baseline = pack.get("baseline") or {}

    if "now" in want:
        # 最近一次停靠地点 + 最近一小时 Mac 活跃（不依赖 life_sense，防循环引入）
        last_place = await conn.fetchrow(
            """SELECT name, area, arrived_at, departed_at FROM place_visits
               WHERE arrived_at >= $1 ORDER BY arrived_at DESC LIMIT 1""",
            cur_now - timedelta(hours=24),
        )
        place_info = None
        if last_place:
            pname = sealer.open(last_place["name"]) if last_place["name"] else ""
            parea = sealer.open(last_place["area"]) if last_place["area"] else ""
            place_info = {
                "name": (pname or parea)[:40],
                "arrived_at": last_place["arrived_at"].astimezone(tz).isoformat(),
                "departed_at": last_place["departed_at"].astimezone(tz).isoformat() if last_place["departed_at"] else None,
            }
        mac_top: list[dict[str, Any]] = []
        try:
            st = await screen_time.load(conn, sealer, cur_now - timedelta(hours=2), cur_now, now=cur_now, tz=tz)
            hrs = st.mac_hours(cur_now - timedelta(hours=2), cur_now)
            if hrs and hrs[-1].apps:
                mac_top = [{"app": n[:30], "minutes": round(m, 1)} for n, m in sorted(hrs[-1].apps.items(), key=lambda kv: -kv[1])[:3]]
        except Exception:  # noqa: BLE001
            mac_top = []
        t3_active: dict[str, Any] | None = None
        try:
            t3_active = await workshop_state.build_life_now_summary(conn, sealer, cur_now)
        except Exception:  # noqa: BLE001
            t3_active = None
        out["now"] = {
            "sleep": features.get("sleep"),
            "metrics": features.get("metrics"),
            "sleep_7d_dots": await sleep_7d_dots(conn, sealer, day, tz_id=tz_id),
            "last_place": place_info,
            "mac_recent_apps": mac_top,
            "t3_active": t3_active,
            "phone_signals": features.get("phone_signals"),
            "place_suggestion": features.get("place_suggestion"),
        }
        sl_acct = life_state_math.sleep_account_summary(features.get("sleep"))
        if sl_acct:
            out["sleep_account"] = sl_acct

    if "episodes" in want:
        ep_rows = await conn.fetch(
            """SELECT id, kind, anchor_key, start_at, end_at, revision, status, payload_sealed, computed_at
               FROM life_episodes WHERE tz_id = $1 AND local_day = $2 ORDER BY start_at ASC""",
            tz_id, day,
        )
        out["episodes"] = [
            {
                "id": str(r["id"]),
                "kind": r["kind"],
                "anchor_key": r["anchor_key"],
                "start_at": r["start_at"].astimezone(tz).isoformat(),
                "end_at": r["end_at"].astimezone(tz).isoformat() if r["end_at"] else None,
                "revision": int(r["revision"]),
                "status": r["status"],
                "payload": _open_json(sealer, r["payload_sealed"]),
            }
            for r in ep_rows
        ]
        out["captures"] = await life_outing.load_day_ocr_and_bookmarks(conn, sealer, day, tz)

    if "baseline" in want:
        out["baseline"] = baseline

    if "momentum" in want:
        g_rows = await conn.fetch(
            """SELECT g.id, g.title, o.evaluation_day, o.result_sealed, o.user_override_sealed
               FROM goals g
               LEFT JOIN goal_observations o
                 ON o.goal_id = g.id AND o.evaluation_day BETWEEN $1 AND $2
               WHERE g.status = '进行中' AND g.measure_spec_sealed <> ''
               ORDER BY g.id, o.evaluation_day ASC""",
            day - timedelta(days=6), day,
        )
        grouped: dict[int, dict[str, Any]] = {}
        for r in g_rows:
            gid = int(r["id"])
            entry = grouped.setdefault(gid, {"goal_id": gid, "title": str(r["title"] or ""), "days": []})
            if r["evaluation_day"] is not None:
                entry["days"].append({
                    "day": r["evaluation_day"].isoformat(),
                    "result": _open_json(sealer, r["result_sealed"]),
                    "user_corrected": bool(r["user_override_sealed"]),
                })
        out["momentum"] = {"goals": list(grouped.values())}

    return out


async def read_episode(conn: asyncpg.Connection, sealer: Sealer, episode_id: str) -> dict[str, Any] | None:
    row = await conn.fetchrow(
        """SELECT id, kind, anchor_key, tz_id, local_day, start_at, end_at, revision, status, payload_sealed, computed_at
           FROM life_episodes WHERE id = $1::uuid""",
        episode_id,
    )
    if row is None:
        return None
    tz = ZoneInfo(str(row["tz_id"] or DEFAULT_TZ))
    return {
        "id": str(row["id"]),
        "kind": row["kind"],
        "anchor_key": row["anchor_key"],
        "timezone": row["tz_id"],
        "day": row["local_day"].isoformat(),
        "start_at": row["start_at"].astimezone(tz).isoformat(),
        "end_at": row["end_at"].astimezone(tz).isoformat() if row["end_at"] else None,
        "revision": int(row["revision"]),
        "status": row["status"],
        "computed_at": row["computed_at"].astimezone(tz).isoformat(),
        "payload": _open_json(sealer, row["payload_sealed"]),
    }


async def update_goal_measure_spec(
    conn: asyncpg.Connection,
    sealer: Sealer,
    goal_id: int,
    spec: dict[str, Any] | None,
    *,
    today_d: date | None = None,
) -> dict[str, Any]:
    """给习惯目标绑定/清空私域测量规格（绝不经过普通 read 可读的 goals CRUD）。"""
    exists = await conn.fetchval("SELECT id FROM goals WHERE id = $1", goal_id)
    if exists is None:
        raise domains.Invalid(f"目标 #{goal_id} 不存在")
    sealed = sealer.seal(json.dumps(spec, ensure_ascii=False)) if spec else ""
    await conn.execute("UPDATE goals SET measure_spec_sealed = $2, updated_at = now() WHERE id = $1", goal_id, sealed)
    if spec:
        anchor = today_d or clock.today()
        await mark_dirty(conn, {anchor - timedelta(days=i) for i in range(7)}, reason="goal_spec")
    return {"goal_id": goal_id, "configured": bool(spec)}


async def record_goal_override(
    conn: asyncpg.Connection,
    sealer: Sealer,
    goal_id: int,
    evaluation_day: date,
    override: dict[str, Any],
) -> dict[str, Any]:
    """记录本人对某晚/某天习惯目标观察的纠正；重建生活态绝不覆盖它。"""
    exists = await conn.fetchval("SELECT id FROM goals WHERE id = $1", goal_id)
    if exists is None:
        raise domains.Invalid(f"目标 #{goal_id} 不存在")
    ov_sealed = sealer.seal(json.dumps(override, ensure_ascii=False))
    res = life_state_math.evaluate_habit_goal({}, {}, {}, user_override=override)
    res_sealed = sealer.seal(json.dumps(res, ensure_ascii=False))
    await conn.execute(
        """INSERT INTO goal_observations
             (goal_id, evaluation_day, rule_version, evidence_revision, result_sealed, user_override_sealed, computed_at, updated_at)
           VALUES ($1, $2, 1, 1, $3, $4, now(), now())
           ON CONFLICT (goal_id, evaluation_day) DO UPDATE
             SET result_sealed = EXCLUDED.result_sealed,
                 user_override_sealed = EXCLUDED.user_override_sealed,
                 updated_at = now()""",
        goal_id, evaluation_day, res_sealed, ov_sealed,
    )
    return {"goal_id": goal_id, "day": evaluation_day.isoformat(), "result": res}


# ---------- HTTP 路由（经 server 注入 api_wrap/state/body_fn/json_fn，避免引入 http_core 造成循环依赖） ----------

def build_routes(*, api_wrap: Any, state: Any, body_fn: Any, json_fn: Any, today_fn: Any, now_fn: Any) -> list[Route]:
    @api_wrap("sealed")
    async def api_life_state(request: Request, who: Principal) -> Response:
        del who
        raw_day = (request.query_params.get("day") or "").strip()
        try:
            target_day = date.fromisoformat(raw_day) if raw_day else today_fn()
        except ValueError:
            return json_fn(400, {"error": "invalid", "detail": "day 格式需为 YYYY-MM-DD"})
        raw_inc = (request.query_params.get("include") or "now,episodes,baseline,momentum").strip()
        allowed = {"now", "episodes", "baseline", "momentum"}
        include = [x.strip() for x in raw_inc.split(",") if x.strip() in allowed] or list(allowed)
        cur_now = now_fn()
        async with state.pool.acquire() as conn:
            data = await read_state(conn, state.sealer, day=target_day, now_dt=cur_now, include=include)
        bucket = int(cur_now.timestamp() // STATE_VALID_SECONDS)
        etag = f'"ls:{target_day.isoformat()}:r{data["revision"]}:b{bucket}:{",".join(sorted(include))}"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "private, no-cache"})
        resp = json_fn(200, data)
        resp.headers["ETag"] = etag
        resp.headers["Cache-Control"] = "private, no-cache"
        return resp

    @api_wrap("sealed")
    async def api_life_episode(request: Request, who: Principal) -> Response:
        del who
        ep_id = str(request.path_params.get("episode_id") or "").strip()
        try:
            async with state.pool.acquire() as conn:
                ep = await read_episode(conn, state.sealer, ep_id)
        except Exception:  # noqa: BLE001
            return json_fn(400, {"error": "invalid", "detail": "无效的片段编号"})
        if ep is None:
            return json_fn(404, {"error": "not_found", "detail": "找不到对应片段"})
        return json_fn(200, ep)

    @api_wrap("sealed", owner_only=True)
    async def api_goal_measure_spec(request: Request, who: Principal) -> Response:
        del who
        gid = int(request.path_params["goal_id"])
        b = await body_fn(request)
        spec = b.get("spec") if "spec" in b else (b if b else None)
        async with state.pool.acquire() as conn:
            out = await update_goal_measure_spec(conn, state.sealer, gid, spec, today_d=today_fn())
        return json_fn(200, out)

    @api_wrap("sealed", owner_only=True)
    async def api_goal_override(request: Request, who: Principal) -> Response:
        del who
        gid = int(request.path_params["goal_id"])
        ev_day = date.fromisoformat(str(request.path_params["day"]))
        b = await body_fn(request)
        async with state.pool.acquire() as conn:
            out = await record_goal_override(conn, state.sealer, gid, ev_day, b)
        return json_fn(200, out)

    def _require_sealed_write(who: Principal) -> Response | None:
        if not who.can("write"):
            return json_fn(403, {"error": "forbidden", "detail": "需要 write 作用域"})
        return None

    @api_wrap("sealed")
    async def api_place_alias(request: Request, who: Principal) -> Response:
        if (deny := _require_sealed_write(who)) is not None:
            return deny
        b = await body_fn(request)
        try:
            async with state.pool.acquire() as conn, conn.transaction():
                out = await life_outing.confirm_place_alias(
                    conn,
                    state.sealer,
                    name=str(b.get("name") or ""),
                    raw_label=str(b.get("raw_label") or ""),
                    lat=b.get("lat"),
                    lon=b.get("lon"),
                    radius_m=int(b.get("radius_m") or 65),
                    is_home=bool(b.get("is_home")),
                )
                await mark_dirty(conn, {today_fn()}, reason="place_alias")
        except ValueError as exc:
            return json_fn(400, {"error": "invalid", "detail": str(exc)})
        return json_fn(200, out)

    @api_wrap("sealed")
    async def api_push_endpoint_register(request: Request, who: Principal) -> Response:
        if (deny := _require_sealed_write(who)) is not None:
            return deny
        b = await body_fn(request)
        try:
            async with state.pool.acquire() as conn:
                out = await apns.register_endpoint(
                    conn,
                    state.sealer,
                    installation_id=str(b.get("installation_id") or ""),
                    token=str(b.get("token") or ""),
                    token_kind=str(b.get("token_kind") or "device"),
                    device_kind=str(b.get("device_kind") or "ios"),
                    environment=str(b.get("environment") or "production"),
                    activity_id=str(b.get("activity_id") or ""),
                    now_dt=now_fn(),
                )
        except ValueError as exc:
            return json_fn(400, {"error": "invalid", "detail": str(exc)})
        return json_fn(200, out)

    @api_wrap("sealed")
    async def api_push_endpoint_delete(request: Request, who: Principal) -> Response:
        if (deny := _require_sealed_write(who)) is not None:
            return deny
        inst = str(request.path_params.get("installation_id") or "")
        act_id = str(request.query_params.get("activity_id") or "")
        async with state.pool.acquire() as conn:
            n = await apns.deactivate_installation(conn, inst, activity_id=act_id)
        return json_fn(200, {"deactivated": n})

    @api_wrap("sealed")
    async def api_push_live_state(request: Request, who: Principal) -> Response:
        del request
        can_write = viewer.writes_allowed() and who.can("write")
        async with state.pool.acquire() as conn:
            out = await apns.get_authoritative_live_state(
                conn, sealer=state.sealer, now_dt=now_fn(), allow_write=can_write
            )
        return json_fn(200, out)

    @api_wrap("sealed")
    async def api_adhd_active(request: Request, who: Principal) -> Response:
        del who
        raw_day = (request.query_params.get("day") or "").strip()
        target_day = date.fromisoformat(raw_day) if raw_day else today_fn()
        async with state.pool.acquire() as conn:
            out = await adhd_sessions.get_active_snapshot(conn, state.sealer, day=target_day, now_dt=now_fn())
        return json_fn(200, out)

    @api_wrap("sealed")
    async def api_adhd_session_start(request: Request, who: Principal) -> Response:
        if (deny := _require_sealed_write(who)) is not None:
            return deny
        b = await body_fn(request)
        raw_target = b.get("target_at")
        target_dt = datetime.fromisoformat(str(raw_target).replace("Z", "+00:00")) if raw_target else None
        try:
            async with state.pool.acquire() as conn, conn.transaction():
                out = await adhd_sessions.start_session(
                    conn,
                    state.sealer,
                    kind=str(b.get("kind") or "body_doubling"),
                    title=str(b.get("title") or ""),
                    duration_min=int(b["duration_min"]) if b.get("duration_min") is not None else None,
                    target_at=target_dt,
                    meta=b.get("meta") if isinstance(b.get("meta"), dict) else None,
                    now_dt=now_fn(),
                )
        except ValueError as exc:
            return json_fn(400, {"error": "invalid", "detail": str(exc)})
        return json_fn(200, out)

    @api_wrap("sealed")
    async def api_adhd_session_extend(request: Request, who: Principal) -> Response:
        if (deny := _require_sealed_write(who)) is not None:
            return deny
        sid = str(request.path_params.get("session_id") or "")
        b = await body_fn(request)
        try:
            async with state.pool.acquire() as conn, conn.transaction():
                out = await adhd_sessions.extend_session(
                    conn,
                    state.sealer,
                    sid,
                    add_minutes=int(b.get("add_minutes") or 10),
                    now_dt=now_fn(),
                )
        except ValueError as exc:
            return json_fn(404, {"error": "not_found", "detail": str(exc)})
        return json_fn(200, out)

    @api_wrap("sealed")
    async def api_adhd_session_end(request: Request, who: Principal) -> Response:
        if (deny := _require_sealed_write(who)) is not None:
            return deny
        sid = str(request.path_params.get("session_id") or "")
        b = await body_fn(request)
        try:
            async with state.pool.acquire() as conn, conn.transaction():
                out = await adhd_sessions.end_session(
                    conn,
                    state.sealer,
                    sid,
                    status=str(b.get("status") or "completed"),
                    resume_note=str(b.get("resume_note") or ""),
                    now_dt=now_fn(),
                )
        except ValueError as exc:
            return json_fn(404, {"error": "not_found", "detail": str(exc)})
        return json_fn(200, out)

    @api_wrap("sealed")
    async def api_adhd_resume_checkpoint(request: Request, who: Principal) -> Response:
        if (deny := _require_sealed_write(who)) is not None:
            return deny
        b = await body_fn(request)
        try:
            async with state.pool.acquire() as conn:
                out = await adhd_sessions.save_resume_checkpoint(
                    conn,
                    state.sealer,
                    note=str(b.get("note") or ""),
                    app_name=str(b.get("app") or ""),
                    workspace=str(b.get("workspace") or ""),
                    session_id=b.get("session_id"),
                    now_dt=now_fn(),
                )
        except ValueError as exc:
            return json_fn(400, {"error": "invalid", "detail": str(exc)})
        return json_fn(200, out)

    @api_wrap("sealed")
    async def api_adhd_focus_category(request: Request, who: Principal) -> Response:
        if (deny := _require_sealed_write(who)) is not None:
            return deny
        b = await body_fn(request)
        async with state.pool.acquire() as conn:
            out = await adhd_sessions.report_session_focus_category(
                conn,
                state.sealer,
                session_id=str(b.get("session_id") or ""),
                category=str(b.get("category") or "other"),
                app_name=str(b.get("app") or ""),
                now_dt=now_fn(),
            )
        return json_fn(200, out)

    @api_wrap("sealed")
    async def api_adhd_energy_anchor(request: Request, who: Principal) -> Response:
        if (deny := _require_sealed_write(who)) is not None:
            return deny
        b = await body_fn(request)
        raw_at = b.get("recorded_at")
        rec_dt = datetime.fromisoformat(str(raw_at).replace("Z", "+00:00")) if raw_at else now_fn()
        async with state.pool.acquire() as conn:
            out = await adhd_sessions.record_energy_anchor(
                conn,
                state.sealer,
                source=str(b.get("source") or "watch"),
                recorded_at=rec_dt,
            )
        return json_fn(200, out)

    return [
        Route("/api/life/state", api_life_state, methods=["GET"]),
        Route("/api/life/episodes/{episode_id}", api_life_episode, methods=["GET"]),
        Route("/api/life/goals/{goal_id:int}/measure-spec", api_goal_measure_spec, methods=["PUT"]),
        Route("/api/life/goals/{goal_id:int}/observations/{day}/override", api_goal_override, methods=["PUT"]),
        Route("/api/life/places/alias", api_place_alias, methods=["POST"]),
        Route("/api/life/push/endpoints", api_push_endpoint_register, methods=["POST"]),
        Route("/api/life/push/endpoints/{installation_id:str}", api_push_endpoint_delete, methods=["DELETE"]),
        Route("/api/life/push/live-state", api_push_live_state, methods=["GET"]),
        Route("/api/life/adhd/active", api_adhd_active, methods=["GET"]),
        Route("/api/life/adhd/sessions", api_adhd_session_start, methods=["POST"]),
        Route("/api/life/adhd/sessions/{session_id:str}/extend", api_adhd_session_extend, methods=["POST"]),
        Route("/api/life/adhd/sessions/{session_id:str}/end", api_adhd_session_end, methods=["POST"]),
        Route("/api/life/adhd/resume-checkpoint", api_adhd_resume_checkpoint, methods=["POST"]),
        Route("/api/life/adhd/focus-category", api_adhd_focus_category, methods=["POST"]),
        Route("/api/life/adhd/energy-anchor", api_adhd_energy_anchor, methods=["POST"]),
    ]
