"""主动打断的断点感知与在线上下文赌博机门控（Breakpoint Detection + LinUCB Contextual Bandit）。

用 7 维现场特征与对主动搭话的明确标记（chat_message_marks）替代固定次数配额。消息相邻与沉默不算反馈：
- 紧急事件（urgent）、用户刚问完的回话（user_origin / reply_back）、夜间运维告警与静默年轮对账永不拦截；
- 普通合并批次（coalesced_batch）若恰好撞上连续专注且未到任务切换断点，自动顺延 10 分钟等下一个断点（最长兜底等待 90 分钟绝不饿死）。
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from . import daytalk, screen_time
from .seal import Sealer

SETTINGS_KEY = "growth.interrupt_bandit"
DIM = 7
ALPHA = 0.25
DELIVER_THRESHOLD = 0.22
MAX_DEFER_MINUTES = 90
DEFER_STEP_MINUTES = 10
PENDING_CAP = 32
REWARDED_CAP = 80
STALE_PENDING_HOURS = 12.0
# 主动探访与事件才进陪伴学习；定时例行、运维、未知来源和受托回报不当作闲聊样本。
LEARNABLE_TELL_CLASSES = ("event", "follow_up")
# 旧日志把所有到点回看都写作 follow_up。仅有能回到原挂念的自主探访才参与学习；
# 一条消息若还载有回报或来源不明，不能把评价归给其中的搭话。
AUTONOMOUS_CONCERN_SQL = "c.origin <> 'user' AND c.watch_kind = ''"
_LEARNABLE_REACH_SQL = f"""
    bool_and(r.tell_class = ANY($2::text[]) AND (
        r.tell_class <> 'follow_up' OR EXISTS (
            SELECT 1 FROM concerns c
            WHERE r.subject_key = 'concern:' || c.id::text AND {AUTONOMOUS_CONCERN_SQL}
        )
    ))
"""
# 成长页和时机学习共用同一组真实主动发言，不能按前后句猜来源。
OUTREACH_MESSAGES_SQL = f"""
    SELECT m.id, m.thread_id, m.run_id, m.created_at
    FROM (
        SELECT r.message_id FROM her_reach_log r
        WHERE r.held = '' AND r.message_id IS NOT NULL AND r.created_at >= $1
        GROUP BY r.message_id HAVING {_LEARNABLE_REACH_SQL}
    ) s JOIN chat_messages m ON m.id = s.message_id
    WHERE m.role = 'assistant' AND m.speaker = 'nijika' AND m.status = 'done'
      AND m.created_at >= $1 AND NOT EXISTS(SELECT 1 FROM persona_cards p WHERE p.thread_id=m.thread_id)
"""
TOKYO = ZoneInfo("Asia/Tokyo")

FEATURE_NAMES: tuple[str, ...] = (
    "bias",
    "task_breakpoint",
    "deep_focus",
    "chat_warmth",
    "hist_accept_rate",
    "quiet_hours_norm",
    "leisure_window",
)
# 冷启动先验：偏好任务切换断点与刚聊过天的热乎窗口，避开连续深度专注
DEFAULT_B: tuple[float, ...] = (0.05, 0.45, -0.55, 0.35, 0.25, 0.12, 0.18)


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    return now if now.tzinfo else now.replace(tzinfo=timezone.utc)


def _fresh_state() -> dict[str, Any]:
    eye = [[1.0 if i == j else 0.0 for j in range(DIM)] for i in range(DIM)]
    return {"A": eye, "b": list(DEFAULT_B), "n": 0, "pending": {}, "rewarded": []}


def _valid_state(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return _fresh_state()
    a = raw.get("A")
    b = raw.get("b")
    if (
        not isinstance(a, list) or len(a) != DIM
        or any(not isinstance(r, list) or len(r) != DIM for r in a)
        or not isinstance(b, list) or len(b) != DIM
    ):
        return _fresh_state()
    return {
        "A": [[float(v) for v in r] for r in a],
        "b": [float(v) for v in b],
        "n": int(raw.get("n") or 0),
        "pending": dict(raw["pending"]) if isinstance(raw.get("pending"), dict) else {},
        "rewarded": [str(x) for x in (raw.get("rewarded") or [])][-REWARDED_CAP:],
    }


def _invert_matrix(mat: list[list[float]]) -> list[list[float]]:
    n = len(mat)
    aug = [
        [float(mat[i][j]) for j in range(n)] + [1.0 if i == j else 0.0 for j in range(n)]
        for i in range(n)
    ]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(aug[r][col]))
        if abs(aug[pivot][col]) < 1e-9:
            return [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
        aug[col], aug[pivot] = aug[pivot], aug[col]
        div = aug[col][col]
        aug[col] = [v / div for v in aug[col]]
        for r in range(n):
            if r != col and aug[r][col] != 0.0:
                factor = aug[r][col]
                aug[r] = [aug[r][c] - factor * aug[col][c] for c in range(2 * n)]
    return [row[n:] for row in aug]


def score_features(state: dict[str, Any], x: list[float], *, alpha: float = ALPHA) -> dict[str, float]:
    a_inv = _invert_matrix(state["A"])
    b = state["b"]
    theta = [sum(a_inv[i][j] * b[j] for j in range(DIM)) for i in range(DIM)]
    mean = sum(theta[i] * x[i] for i in range(DIM))
    quad = sum(x[i] * sum(a_inv[i][j] * x[j] for j in range(DIM)) for i in range(DIM))
    bonus = float(alpha) * math.sqrt(max(0.0, quad))
    return {"ucb": round(mean + bonus, 4), "mean": round(mean, 4), "bonus": round(bonus, 4)}


def _apply_update(state: dict[str, Any], x: list[float], reward: float) -> None:
    raw_r = float(reward)
    if not math.isfinite(raw_r) or len(x) != DIM or any(not math.isfinite(float(v)) for v in x):
        return
    r = max(0.0, min(1.0, raw_r))
    for i in range(DIM):
        state["b"][i] = round(state["b"][i] + r * x[i], 6)
        for j in range(DIM):
            state["A"][i][j] = round(state["A"][i][j] + x[i] * x[j], 6)
    state["n"] = int(state.get("n") or 0) + 1


async def _load_state(conn: asyncpg.Connection, *, for_update: bool = False) -> dict[str, Any]:
    sql = "SELECT value FROM settings WHERE key = $1" + (" FOR UPDATE" if for_update else "")
    raw = await conn.fetchval(sql, SETTINGS_KEY)
    if not raw:
        return _fresh_state()
    try:
        return _valid_state(json.loads(raw))
    except ValueError:
        return _fresh_state()


async def _save_state(conn: asyncpg.Connection, state: dict[str, Any]) -> None:
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'interrupt_bandit')
           ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = 'interrupt_bandit', updated_at = now()""",
        SETTINGS_KEY,
        json.dumps(state, ensure_ascii=False, separators=(",", ":")),
    )


async def extract_context(
    conn: asyncpg.Connection, sealer: Sealer, *, now: datetime | None = None
) -> tuple[list[float], dict[str, Any]]:
    ts = _utc_now(now)
    local = ts.astimezone(TOKYO)
    st = await screen_time.load(conn, sealer, ts - timedelta(hours=2), ts + timedelta(minutes=1), now=ts, tz=TOKYO)

    phone_just_closed = False
    phone_open_now = bool((st.live or {}).get("now"))
    if not phone_open_now and st.phone_live_spans:
        last_end = max(end_at for _, _, end_at in st.phone_live_spans)
        phone_just_closed = timedelta(seconds=0) <= (ts - last_end) <= timedelta(minutes=4)

    presence_age_s: float | None = None
    if await conn.fetchval("SELECT to_regclass('public.space_presence') IS NOT NULL"):
        p_ts = await conn.fetchval("SELECT updated_at FROM space_presence WHERE id = 1")
        if isinstance(p_ts, datetime):
            presence_age_s = max(0.0, (ts - p_ts).total_seconds())

    adhd_active = False
    adhd_just_ended = False
    if await conn.fetchval("SELECT to_regclass('public.adhd_sessions') IS NOT NULL"):
        adhd_active = bool(await conn.fetchval(
            "SELECT 1 FROM adhd_sessions WHERE status = 'active' AND ended_at IS NULL AND started_at >= $1 LIMIT 1",
            ts - timedelta(hours=4),
        ))
        adhd_just_ended = bool(await conn.fetchval(
            "SELECT 1 FROM adhd_sessions WHERE ended_at >= $1 AND ended_at <= $2 LIMIT 1",
            ts - timedelta(minutes=10),
            ts,
        ))

    cur_hour = local.replace(minute=0, second=0, microsecond=0)
    mac_cur_mins = st.mac[cur_hour].minutes if cur_hour in st.mac else 0.0

    user_rows = await conn.fetch(
        "SELECT parts, created_at FROM chat_messages WHERE role = 'user' AND status = 'done' AND NOT EXISTS(SELECT 1 FROM persona_cards p WHERE p.thread_id=chat_messages.thread_id) ORDER BY id DESC LIMIT 6"
    )
    chat_warmth = 0.0
    mins_since_user: float | None = None
    for r in user_rows:
        try:
            pts = json.loads(sealer.open(r["parts"])) if r["parts"] else []
        except Exception:  # noqa: BLE001
            pts = []
        txt = " ".join(str(p.get("text") or "") for p in pts if isinstance(p, dict) and p.get("type") == "text")
        if daytalk.is_probe(txt):
            continue
        mins_since_user = max(0.0, (ts - r["created_at"]).total_seconds() / 60.0)
        if mins_since_user <= 120.0:
            chat_warmth = round(math.exp(-mins_since_user / 30.0), 4)
        break

    is_breakpoint = 1.0 if (
        phone_just_closed
        or adhd_just_ended
        or (presence_age_s is not None and presence_age_s <= 180.0)
    ) else 0.0

    is_deep_focus = 1.0 if (
        not is_breakpoint
        and (mins_since_user is None or mins_since_user > 15.0)
        and (adhd_active or mac_cur_mins >= 25.0)
    ) else 0.0

    proactive_row = await conn.fetchrow(
        f"""WITH outreach AS ({OUTREACH_MESSAGES_SQL})
           SELECT count(k.message_id) AS rated,
                  count(*) FILTER (WHERE k.verdict = 'got') AS taken,
                  max(m.created_at) AS last_at
           FROM outreach m LEFT JOIN chat_message_marks k ON k.message_id = m.id""",
        ts - timedelta(days=14), list(LEARNABLE_TELL_CLASSES),
    )
    rated = int((proactive_row["rated"] if proactive_row else 0) or 0)
    taken = int((proactive_row["taken"] if proactive_row else 0) or 0)
    accept_rate = round((taken + 2.0) / (rated + 4.0), 4)
    last_proactive = proactive_row["last_at"] if proactive_row else None
    quiet_norm = (
        round(min(1.0, max(0.0, (ts - last_proactive).total_seconds() / (6.0 * 3600.0))), 4)
        if isinstance(last_proactive, datetime)
        else 1.0
    )
    is_leisure = 1.0 if (local.hour in (12, 13) or 18 <= local.hour <= 23) else 0.0

    x = [1.0, is_breakpoint, is_deep_focus, chat_warmth, accept_rate, quiet_norm, is_leisure]
    meta = {
        "breakpoint": bool(is_breakpoint),
        "deep_focus": bool(is_deep_focus),
        "phone_just_closed": phone_just_closed,
        "mac_hour_minutes": round(mac_cur_mins, 1),
        "chat_warmth": chat_warmth,
        "accept_rate": accept_rate,
    }
    return x, meta


def _settle_stale_pending(state: dict[str, Any], ts: datetime) -> bool:
    pending = state.get("pending")
    if not isinstance(pending, dict) or not pending:
        return False
    changed = False
    for k, entry in list(pending.items()):
        if not isinstance(entry, dict):
            pending.pop(k, None)
            changed = True
            continue
        try:
            at = datetime.fromisoformat(str(entry.get("at") or ""))
            if not at.tzinfo:
                at = at.replace(tzinfo=timezone.utc)
        except ValueError:
            pending.pop(k, None)
            changed = True
            continue
        if (ts - at).total_seconds() >= STALE_PENDING_HOURS * 3600.0:
            # 用户没有明确反馈：只释放等待，不记成拒接或接受。
            pending.pop(k, None)
            changed = True
    return changed


async def should_deliver_now(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    oldest_queued_at: datetime | None,
    now: datetime | None = None,
) -> dict[str, Any]:
    ts = _utc_now(now)
    wait_mins = (
        max(0.0, (ts - _utc_now(oldest_queued_at)).total_seconds() / 60.0)
        if oldest_queued_at is not None
        else 0.0
    )
    x, meta = await extract_context(conn, sealer, now=ts)
    async with conn.transaction():
        state = await _load_state(conn, for_update=True)
        if _settle_stale_pending(state, ts):
            await _save_state(conn, state)
    scored = score_features(state, x)
    forced_max_wait = wait_mins >= MAX_DEFER_MINUTES
    deliver = bool(forced_max_wait or scored["ucb"] >= DELIVER_THRESHOLD)
    return {
        "deliver": deliver,
        "forced_max_wait": forced_max_wait,
        "wait_minutes": round(wait_mins, 1),
        "ucb": scored["ucb"],
        "mean": scored["mean"],
        "bonus": scored["bonus"],
        "threshold": DELIVER_THRESHOLD,
        "features": x,
        "meta": meta,
    }


async def note_proactive_message(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    message_id: int,
    now: datetime | None = None,
) -> None:
    ts = _utc_now(now)
    x, _ = await extract_context(conn, sealer, now=ts)
    key = f"msg:{int(message_id)}"
    async with conn.transaction():
        state = await _load_state(conn, for_update=True)
        pending = dict(state.get("pending") or {})
        pending[key] = {"x": x, "at": ts.isoformat(timespec="seconds")}
        if len(pending) > PENDING_CAP:
            oldest_keys = list(pending.keys())[:-PENDING_CAP]
            for ok in oldest_keys:
                pending.pop(ok, None)
        state["pending"] = pending
        await _save_state(conn, state)


async def record_reward(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    message_id: int,
    reward: float,
    now: datetime | None = None,
) -> bool:
    key = f"msg:{int(message_id)}"
    ts = _utc_now(now)
    async with conn.transaction():
        state = await _load_state(conn, for_update=True)
        if key in set(state.get("rewarded") or []):
            return False
        is_proactive = await conn.fetchval(
            f"""SELECT {_LEARNABLE_REACH_SQL}
               FROM her_reach_log r JOIN chat_messages m ON m.id = r.message_id
               WHERE r.message_id = $1 AND r.held = '' AND m.role = 'assistant'
                 AND m.speaker = 'nijika' AND m.status = 'done'
                 AND NOT EXISTS (SELECT 1 FROM persona_cards p WHERE p.thread_id=m.thread_id)""",
            int(message_id), list(LEARNABLE_TELL_CLASSES),
        )
        if not is_proactive:
            return False
        pending = dict(state.get("pending") or {})
        entry = pending.pop(key, None)
        if isinstance(entry, dict) and isinstance(entry.get("x"), list) and len(entry["x"]) == DIM:
            x = [float(v) for v in entry["x"]]
        else:
            x, _ = await extract_context(conn, sealer, now=ts)
        _apply_update(state, x, reward)
        state["pending"] = pending
        state["rewarded"] = ([*state.get("rewarded", []), key])[-REWARDED_CAP:]
        await _save_state(conn, state)
    return True


async def summary(conn: asyncpg.Connection) -> dict[str, Any]:
    state = await _load_state(conn, for_update=False)
    a_inv = _invert_matrix(state["A"])
    b = state["b"]
    theta = {
        FEATURE_NAMES[i]: round(sum(a_inv[i][j] * b[j] for j in range(DIM)), 3)
        for i in range(DIM)
    }
    return {
        "updates": int(state.get("n") or 0),
        "pending": len(state.get("pending") or {}),
        "threshold": DELIVER_THRESHOLD,
        "weights": theta,
    }
