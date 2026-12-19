"""主动打扰策略单一真源（Phase 3 Track A）。

将原先散落在 event_coalescer（00:30-07:30）、apns（23:30-07:30）、growth 与 schedule 的
主动触达规则收口到 PG `settings['proactivity.policy']`，并带乐观锁版本号（version）防多端覆盖。

关键不变量：
1. 本人委托（user_origin / owner_commission / origin='user'）、紧急事项与待拍板卡绝不因策略被静默丢弃；
2. 夜间静默 / 专注免打扰期间，iOS APNs 统一降级 passive（不响铃不亮屏），Web Push 暂停，不打扰；
3. 只读旁观（who.is_viewer）禁止读取或修改此策略（GET/PUT 均返回 403）。
"""

from __future__ import annotations

import json
import re
from datetime import datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import clock

SETTINGS_KEY = "proactivity.policy"
LOCK_KEY = "settings:proactivity.policy"
TOKYO = ZoneInfo("Asia/Tokyo")

DEFAULT_QUIET_START = "23:30"
DEFAULT_QUIET_END = "07:30"
DEFAULT_HOURLY_BATCH_CAP = 4
MIN_HOURLY_BATCH_CAP = 1
MAX_HOURLY_BATCH_CAP = 12
MAX_DND_MINUTES = 24 * 60

_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _utc_now(now: datetime | None = None) -> datetime:
    dt = now if now is not None else clock.now()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_hhmm(raw: str) -> time:
    m = _HHMM_RE.match(str(raw or "").strip())
    if not m:
        raise ValueError(f"时间格式必须为 HH:MM（24 小时制），收到：{raw!r}")
    return time(int(m.group(1)), int(m.group(2)))


def _parse_iso_utc(raw: Any) -> datetime | None:
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str):
        raise ValueError("dnd_until 必须为 ISO8601 时间字符串或 null")
    s = raw.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError as exc:
        raise ValueError("dnd_until 时间格式无效") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TOKYO)
    return dt.astimezone(timezone.utc)


def default_policy() -> dict[str, Any]:
    return {
        "version": 1,
        "quiet_hours_enabled": True,
        "quiet_start": DEFAULT_QUIET_START,
        "quiet_end": DEFAULT_QUIET_END,
        "dnd_until": None,
        "allow_event_batches": True,
        "allow_autonomous_followup": True,
        "hourly_batch_cap": DEFAULT_HOURLY_BATCH_CAP,
        "event_tasks_mode": "off",
        "updated_at": None,
    }


def normalize_policy(raw: dict[str, Any] | None, *, now: datetime | None = None) -> dict[str, Any]:
    """将数据库/默认 JSON 规范化为合法策略快照；已过期的 dnd_until 自动归零为 None。"""
    base = default_policy()
    if not isinstance(raw, dict):
        return base
    ts = _utc_now(now)
    try:
        ver = int(raw.get("version") or 1)
        base["version"] = ver if ver >= 1 else 1
    except (TypeError, ValueError):
        base["version"] = 1
    if isinstance(raw.get("quiet_hours_enabled"), bool):
        base["quiet_hours_enabled"] = raw["quiet_hours_enabled"]
    try:
        qs = str(raw.get("quiet_start") or DEFAULT_QUIET_START).strip()
        qe = str(raw.get("quiet_end") or DEFAULT_QUIET_END).strip()
        if parse_hhmm(qs) != parse_hhmm(qe):
            base["quiet_start"] = qs
            base["quiet_end"] = qe
    except ValueError:
        pass
    try:
        dnd_dt = _parse_iso_utc(raw.get("dnd_until"))
        if dnd_dt is not None and dnd_dt > ts:
            base["dnd_until"] = dnd_dt.isoformat(timespec="seconds")
        else:
            base["dnd_until"] = None
    except ValueError:
        base["dnd_until"] = None
    if isinstance(raw.get("allow_event_batches"), bool):
        base["allow_event_batches"] = raw["allow_event_batches"]
    if isinstance(raw.get("allow_autonomous_followup"), bool):
        base["allow_autonomous_followup"] = raw["allow_autonomous_followup"]
    raw_etm = str(raw.get("event_tasks_mode") or "off").strip().lower()
    if raw_etm in ("off", "observe", "prepare"):
        base["event_tasks_mode"] = raw_etm
    try:
        cap = int(raw.get("hourly_batch_cap", DEFAULT_HOURLY_BATCH_CAP))
        if not isinstance(raw.get("hourly_batch_cap"), bool):
            base["hourly_batch_cap"] = max(MIN_HOURLY_BATCH_CAP, min(MAX_HOURLY_BATCH_CAP, cap))
    except (TypeError, ValueError):
        pass
    updated = raw.get("updated_at")
    if isinstance(updated, str) and updated.strip():
        base["updated_at"] = updated.strip()
    return base


def is_quiet_hours_for(now_dt: datetime | None, policy: dict[str, Any]) -> bool:
    """判断指定时刻是否处于用户配置的静默时段（支持同日与跨午夜区间）。"""
    if not policy.get("quiet_hours_enabled", True):
        return False
    try:
        start = parse_hhmm(str(policy.get("quiet_start") or DEFAULT_QUIET_START))
        end = parse_hhmm(str(policy.get("quiet_end") or DEFAULT_QUIET_END))
    except ValueError:
        start = parse_hhmm(DEFAULT_QUIET_START)
        end = parse_hhmm(DEFAULT_QUIET_END)
    if start == end:
        return False
    local_t = _utc_now(now_dt).astimezone(TOKYO).time()
    if start < end:
        return start <= local_t < end
    return local_t >= start or local_t < end


def quiet_window_key(local_dt: datetime, policy: dict[str, Any]) -> str:
    """按静默窗口起始日期生成确定性标识键（跨午夜窗口凌晨归属前一日开始的同一窗口）。"""
    ldt = local_dt.astimezone(TOKYO) if local_dt.tzinfo is not None else local_dt.replace(tzinfo=TOKYO)
    try:
        start = parse_hhmm(str(policy.get("quiet_start") or DEFAULT_QUIET_START))
        end = parse_hhmm(str(policy.get("quiet_end") or DEFAULT_QUIET_END))
    except ValueError:
        start = parse_hhmm(DEFAULT_QUIET_START)
        end = parse_hhmm(DEFAULT_QUIET_END)
    win_date = ldt.date()
    if start > end and ldt.time() < end:
        win_date = win_date - timedelta(days=1)
    return f"night_window:{win_date.isoformat()}"


def is_dnd_active_for(now_dt: datetime | None, policy: dict[str, Any]) -> bool:
    raw = policy.get("dnd_until")
    if not raw:
        return False
    try:
        dnd_dt = _parse_iso_utc(raw)
    except ValueError:
        return False
    if dnd_dt is None:
        return False
    return _utc_now(now_dt) < dnd_dt


def is_silent_delivery_for(now_dt: datetime | None, policy: dict[str, Any]) -> bool:
    return is_dnd_active_for(now_dt, policy) or is_quiet_hours_for(now_dt, policy)


def dnd_window_key(policy: dict[str, Any]) -> str:
    raw = str(policy.get("dnd_until") or "").strip()
    return f"dnd:{raw[:16]}" if raw else "dnd:active"


def enrich_policy_status(policy: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    ts = _utc_now(now)
    dnd_on = is_dnd_active_for(ts, policy)
    quiet_on = is_quiet_hours_for(ts, policy)
    return {
        **policy,
        "dnd_active": dnd_on,
        "quiet_active": quiet_on,
        "silent_delivery_active": dnd_on or quiet_on,
        "timezone": "Asia/Tokyo",
    }


async def load_policy(conn: asyncpg.Connection | None, *, now: datetime | None = None) -> dict[str, Any]:
    """直读 PG settings['proactivity.policy']（无进程级陈旧缓存）；极简无表 mock 回退默认。"""
    if conn is None or not hasattr(conn, "fetchval"):
        return default_policy()
    try:
        raw = await conn.fetchval("SELECT value FROM settings WHERE key = $1", SETTINGS_KEY)
    except (asyncpg.UndefinedTableError, AttributeError):
        return default_policy()
    except Exception:
        # 极简单测 fake conn 若未实现 settings 查询，不阻断既有用例
        if not isinstance(conn, asyncpg.Connection):
            return default_policy()
        raise
    if not raw:
        return default_policy()
    try:
        parsed = json.loads(str(raw))
    except ValueError:
        return default_policy()
    return normalize_policy(parsed, now=now)


async def is_silent_delivery_now(conn: asyncpg.Connection | None, now_dt: datetime | None = None) -> bool:
    policy = await load_policy(conn, now=now_dt)
    return is_silent_delivery_for(now_dt, policy)


async def is_dnd_active_now(conn: asyncpg.Connection | None, now_dt: datetime | None = None) -> bool:
    policy = await load_policy(conn, now=now_dt)
    return is_dnd_active_for(now_dt, policy)


ALLOWED_PATCH_KEYS = frozenset({
    "expected_version",
    "quiet_hours_enabled",
    "quiet_start",
    "quiet_end",
    "dnd_until",
    "dnd_minutes",
    "allow_event_batches",
    "allow_autonomous_followup",
    "hourly_batch_cap",
    "event_tasks_mode",
})


def _apply_patch(cur: dict[str, Any], patch: dict[str, Any], *, ts: datetime) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise ValueError("请求体必须是 JSON 对象")
    unknown = sorted(k for k in patch.keys() if k not in ALLOWED_PATCH_KEYS)
    if unknown:
        raise ValueError(f"包含不支持的配置字段：{', '.join(unknown[:6])}")
    nxt = dict(cur)

    if "quiet_hours_enabled" in patch:
        if not isinstance(patch["quiet_hours_enabled"], bool):
            raise ValueError("quiet_hours_enabled 必须是布尔值")
        nxt["quiet_hours_enabled"] = patch["quiet_hours_enabled"]

    if "quiet_start" in patch:
        qs = str(patch["quiet_start"] or "").strip()
        parse_hhmm(qs)
        nxt["quiet_start"] = qs

    if "quiet_end" in patch:
        qe = str(patch["quiet_end"] or "").strip()
        parse_hhmm(qe)
        nxt["quiet_end"] = qe

    if parse_hhmm(nxt["quiet_start"]) == parse_hhmm(nxt["quiet_end"]):
        raise ValueError("静默开始时间与结束时间不能相同")

    if "allow_event_batches" in patch:
        if not isinstance(patch["allow_event_batches"], bool):
            raise ValueError("allow_event_batches 必须是布尔值")
        nxt["allow_event_batches"] = patch["allow_event_batches"]

    if "allow_autonomous_followup" in patch:
        if not isinstance(patch["allow_autonomous_followup"], bool):
            raise ValueError("allow_autonomous_followup 必须是布尔值")
        nxt["allow_autonomous_followup"] = patch["allow_autonomous_followup"]

    if "hourly_batch_cap" in patch:
        cap = patch["hourly_batch_cap"]
        if isinstance(cap, bool) or not isinstance(cap, int):
            raise ValueError("hourly_batch_cap 必须是整数")
        if cap < MIN_HOURLY_BATCH_CAP or cap > MAX_HOURLY_BATCH_CAP:
            raise ValueError(f"每小时汇总上限必须在 {MIN_HOURLY_BATCH_CAP} 到 {MAX_HOURLY_BATCH_CAP} 之间")
        nxt["hourly_batch_cap"] = cap

    if "event_tasks_mode" in patch:
        etm = str(patch["event_tasks_mode"] or "").strip().lower()
        if etm not in ("off", "observe", "prepare"):
            raise ValueError("event_tasks_mode 只能是 off、observe 或 prepare")
        nxt["event_tasks_mode"] = etm

    if "dnd_minutes" in patch and "dnd_until" in patch:
        raise ValueError("dnd_minutes 与 dnd_until 不能同时提交")

    if "dnd_minutes" in patch:
        mins = patch["dnd_minutes"]
        if isinstance(mins, bool):
            raise ValueError("dnd_minutes 必须是整数，不能是布尔值")
        if mins is None or mins == 0:
            nxt["dnd_until"] = None
        else:
            if not isinstance(mins, int):
                raise ValueError("dnd_minutes 必须是整数")
            if mins < 0 or mins > MAX_DND_MINUTES:
                raise ValueError(f"专注免打扰时长必须在 0 到 {MAX_DND_MINUTES} 分钟之间")
            nxt["dnd_until"] = (ts + timedelta(minutes=mins)).isoformat(timespec="seconds")
    elif "dnd_until" in patch:
        dnd_dt = _parse_iso_utc(patch["dnd_until"])
        if dnd_dt is None or dnd_dt <= ts:
            nxt["dnd_until"] = None
        else:
            if dnd_dt > ts + timedelta(minutes=MAX_DND_MINUTES):
                raise ValueError("专注免打扰最长不可超过 24 小时")
            nxt["dnd_until"] = dnd_dt.isoformat(timespec="seconds")

    return nxt


async def save_policy(
    pool: asyncpg.Pool,
    patch: dict[str, Any],
    *,
    actor: str,
    expected_version: int | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Any], bool]:
    """在 PG 事务与咨询锁内校验版本并更新策略；返回 (policy, is_conflict)。"""
    ts = _utc_now(now)
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", LOCK_KEY)
        cur = await load_policy(conn, now=ts)
        if expected_version is not None and int(expected_version) != int(cur["version"]):
            return cur, True
        nxt = _apply_patch(cur, patch, ts=ts)
        nxt["version"] = int(cur["version"]) + 1
        nxt["updated_at"] = ts.isoformat(timespec="seconds")
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by)
               VALUES ($1, $2, $3)
               ON CONFLICT (key) DO UPDATE
               SET value = EXCLUDED.value, updated_at = now(), updated_by = EXCLUDED.updated_by""",
            SETTINGS_KEY,
            json.dumps(nxt, ensure_ascii=False),
            str(actor or "owner")[:80],
        )
    return nxt, False


def build_routes(
    *,
    api_wrap: Any,
    state: Any,
    body_fn: Any,
    json_fn: Any,
    now_fn: Any,
    audit_fn: Any,
) -> list[Route]:
    async def api_get_policy(request: Request, who: Any) -> Response:
        if who.is_viewer:
            return json_fn(403, {"error": "forbidden", "detail": "只读旁观账号不可查看主动打扰配置"})
        now_dt = now_fn()
        async with state.pool.acquire() as conn:
            policy = await load_policy(conn, now=now_dt)
        return json_fn(200, {"ok": True, "policy": enrich_policy_status(policy, now=now_dt)})

    async def api_put_policy(request: Request, who: Any) -> Response:
        if who.is_viewer:
            return json_fn(403, {"error": "forbidden", "detail": "只读旁观账号不可修改主动打扰配置"})
        body = await body_fn(request)
        if not isinstance(body, dict):
            return json_fn(400, {"error": "bad_request", "detail": "请求体必须是 JSON 对象"})
        if "expected_version" not in body or body["expected_version"] is None:
            return json_fn(400, {"error": "bad_request", "detail": "必须提供当前配置版本号 expected_version"})
        ev = body["expected_version"]
        if isinstance(ev, bool) or not isinstance(ev, int) or ev < 1:
            return json_fn(400, {"error": "bad_request", "detail": "expected_version 必须是正整数"})
        expected_version = ev
        now_dt = now_fn()
        try:
            saved, conflict = await save_policy(
                state.pool,
                body,
                actor=who.actor,
                expected_version=expected_version,
                now=now_dt,
            )
        except ValueError as exc:
            return json_fn(400, {"error": "bad_request", "detail": str(exc)})
        if conflict:
            return json_fn(
                409,
                {
                    "ok": False,
                    "error": "version_conflict",
                    "detail": "配置已在另一台设备更新，已为你刷新最新状态",
                    "policy": enrich_policy_status(saved, now=now_dt),
                },
            )
        # 在释放数据库连接之后再记录审计，绝不持连接写审计
        await audit_fn(
            who,
            "proactivity_policy_update",
            {
                "version": saved["version"],
                "quiet_hours_enabled": saved["quiet_hours_enabled"],
                "quiet_start": saved["quiet_start"],
                "quiet_end": saved["quiet_end"],
                "dnd_until": saved["dnd_until"],
                "allow_event_batches": saved["allow_event_batches"],
                "allow_autonomous_followup": saved["allow_autonomous_followup"],
                "hourly_batch_cap": saved["hourly_batch_cap"],
            },
            {"ok": True},
        )
        return json_fn(200, {"ok": True, "policy": enrich_policy_status(saved, now=now_dt)})

    return [
        Route("/api/proactivity/policy", api_wrap("sealed", owner_only=True)(api_get_policy), methods=["GET"]),
        Route("/api/proactivity/policy", api_wrap("sealed", owner_only=True)(api_put_policy), methods=["PUT"]),
    ]
