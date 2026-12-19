"""Apple APNs HTTP/2 推送与远程灵动岛通道（2026-12-01 升级：支持真实摘要、iOS 原生交互分类与多场景灵动岛调度）。

核心约束：
1. 录音/采集字眼（ref）、医疗与羞耻词绝不送上锁屏或灵动岛（统一经 notify.sanitize_push_text 清洗）；
   其他通知支持真实摘要 + iOS 原生交互分类（快捷回复、Face ID 鉴权拍板/批准）与分组折叠（ref）。
2. 灵动岛有事才亮、无事自动收岛（ref），统一由 sync_live_lane 按优先级协调 T3 工坊 / 专注倒计时 / 生图 / 虹夏长思考。
3. 设备与灵动岛 token 一律加密落库（token_sealed）+ HMAC 去重，绝不写日志；410/BadDeviceToken 按 generation 安全失活。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg
import httpx
import jwt

from . import clock, notify, proactivity_policy
from .config import Settings
from .dispatch_reply_order import newer_reply_posted, owner_alert_hold, posted_reply_key
from .seal import Sealer

log = logging.getLogger("hakoniwa.apns")

APNS_PROD_HOST = "https://api.push.apple.com"
APNS_SANDBOX_HOST = "https://api.sandbox.push.apple.com"
LIVE_SURFACE_MODES = frozenset({
    "standby", "working", "depart", "focus", "windDown", "needsLook", "workshop", "generating",
})
INTERACTIVE_CATEGORIES = frozenset({
    "HAKONIWA_CHAT",
    "HAKONIWA_DECIDE",
    "HAKONIWA_INQUIRE",
    "HAKONIWA_T3_APPROVE",
    "HAKONIWA_T3_REPLY",
    "HAKONIWA_WATCH_GUARD",
})
_ACTION_META_KEYS = frozenset({
    "decision_id",
    "thread_id",
    "env_id",
    "request_id",
    "request_version",
    "chat_thread_id",
    "message_id",
    "session_id",
    "item_kind",
    "action_type",
    "t3_event",
    "t3_req_kind",
})
LIVE_LANES_SETTING_KEY = "apns.live_lanes"
MAX_ATTEMPTS = 5
LEASE_SECONDS = 60

_jwt_cache: dict[str, tuple[float, str]] = {}


def is_configured(settings: Settings) -> bool:
    if not (settings.apns_team_id and settings.apns_key_id and settings.apns_bundle_id):
        return False
    if settings.apns_key_pem.get_secret_value().strip():
        return True
    p = str(settings.apns_key_path or "").strip()
    return bool(p and Path(p).expanduser().is_file())


def _load_key_pem(settings: Settings) -> str:
    inline = settings.apns_key_pem.get_secret_value().strip()
    if inline:
        return inline
    p = Path(settings.apns_key_path).expanduser()
    return p.read_text(encoding="utf-8").strip()


def provider_jwt(settings: Settings, *, now_ts: float | None = None) -> str:
    """生成并缓存 45 分钟有效期的 APNs ES256 Provider JWT（苹果上限 60 分钟）。"""
    ts = float(now_ts if now_ts is not None else time.time())
    cache_key = f"{settings.apns_team_id}:{settings.apns_key_id}"
    cached = _jwt_cache.get(cache_key)
    if cached and (ts - cached[0]) < 45 * 60:
        return cached[1]
    pem = _load_key_pem(settings)
    token = jwt.encode(
        {"iss": settings.apns_team_id, "iat": int(ts)},
        pem,
        algorithm="ES256",
        headers={"alg": "ES256", "kid": settings.apns_key_id},
    )
    if isinstance(token, bytes):
        token = token.decode("ascii")
    _jwt_cache[cache_key] = (ts, token)
    return token


def _token_hmac(sealer: Sealer, token: str) -> str:
    # 用 sealer.seal 不可比较，用 HMAC-SHA256(key_fp, token) 做可索引去重键而不泄露明文
    salt = hashlib.sha256(b"hakoniwa:apns:token:v1").digest()
    return hmac.new(salt, token.encode("utf-8"), hashlib.sha256).hexdigest()


def t3_visible_request_version(request: dict[str, Any], body: str, *, approval: bool) -> str:
    """仅允许对通知上展示的完整题目快捷答复；摘要、脱敏、多题均需回到原会话。"""
    version = str(request.get("request_version") or "")
    if not version or not request.get("request_id") or not body or body != notify.sanitize_push_text(body, max_len=160):
        return ""
    if approval:
        return version if body == request.get("prompt") else ""
    questions = request.get("questions") or []
    if len(questions) != 1 or not isinstance(questions[0], dict) or body != questions[0].get("question"):
        return ""
    return version


def build_public_payload(
    push_type: str,
    *,
    template_key: str = "her_message",
    title: str = "",
    subtitle: str = "",
    body: str = "",
    category: str = "",
    thread_id: str = "",
    collapse_id: str = "",
    interruption_level: str = "",
    action_meta: dict[str, Any] | None = None,
    live_event: str = "update",
    live_mode: str = "standby",
    session_id: str = "",
    is_running: bool = False,
    target_ts: float | None = None,
    needs_attention: bool = False,
    live_title: str = "",
    live_subtitle: str = "",
    session_kind: str = "",
    active_session_id: str = "",
    deep_link: str = "",
    progress: float | None = None,
    badge_count: int | None = None,
    dismissal_delay: int = 15,
    url: str = "",
    badge: int | None = None,
    sync_kind: str = "",
    now_ts: int | None = None,
) -> dict[str, Any]:
    """构造 APNs 载荷：统一过滤录音/采集/医疗/羞耻词，支持真实摘要、iOS 原生交互分类与灵动岛富状态。"""
    ts = int(now_ts if now_ts is not None else time.time())
    if push_type == "background":
        aps_bg: dict[str, Any] = {"content-available": 1}
        if badge is not None:
            aps_bg["badge"] = max(0, int(badge))
        bg_out: dict[str, Any] = {"aps": aps_bg}
        if sync_kind in ("decide", "life"):
            bg_out["sync"] = sync_kind
        return bg_out
    if push_type == "liveactivity":
        mode = live_mode if live_mode in LIVE_SURFACE_MODES else "standby"
        ev = live_event if live_event in ("start", "update", "end") else "update"
        content_state: dict[str, Any] = {
            "mode": mode,
            "isRunning": bool(is_running),
            "needsAttention": bool(needs_attention),
        }
        if target_ts is not None:
            content_state["targetDate"] = float(target_ts) - 978307200.0
        clean_lt = notify.sanitize_push_text(live_title or title, max_len=44)
        clean_ls = notify.sanitize_push_text(live_subtitle or subtitle, max_len=64)
        if clean_lt:
            content_state["title"] = clean_lt
        if clean_ls:
            content_state["subtitle"] = clean_ls
        if session_kind:
            content_state["sessionKind"] = str(session_kind).strip()[:24]
        if active_session_id:
            content_state["activeSessionID"] = str(active_session_id).strip()[:80]
        eff_link = str(deep_link or url or "").strip()[:200]
        if eff_link:
            content_state["deepLink"] = eff_link
        if progress is not None:
            content_state["progress"] = round(max(0.0, min(1.0, float(progress))), 3)
        if badge_count is not None and int(badge_count) > 0:
            content_state["badgeCount"] = int(badge_count)
        aps: dict[str, Any] = {
            "timestamp": ts,
            "event": ev,
            "content-state": content_state,
        }
        if ev == "start":
            aps["attributes-type"] = "HakoniwaCaptureAttributes"
            aps["attributes"] = {"sessionID": (session_id or active_session_id or "hakoniwa-live")[:64]}
            tpl_title, tpl_body = notify.PUBLIC_PUSH_TEMPLATES.get(template_key, notify.PUBLIC_PUSH_TEMPLATES["event"])
            aps["alert"] = {
                "title": clean_lt or tpl_title,
                "body": clean_ls or tpl_body,
            }
        elif ev == "end":
            aps["dismissal-date"] = ts + max(0, min(120, int(dismissal_delay)))
        return {"aps": aps}
    safe_key = template_key if template_key in notify.PUBLIC_PUSH_TEMPLATES else "her_message"
    tpl_title, tpl_body = notify.PUBLIC_PUSH_TEMPLATES[safe_key]
    clean_title = notify.sanitize_push_text(title, max_len=48) or tpl_title
    clean_subtitle = notify.sanitize_push_text(subtitle, max_len=64)
    clean_body = notify.sanitize_push_text(body, max_len=160) or tpl_body
    alert_obj: dict[str, Any] = {"title": clean_title, "body": clean_body}
    if clean_subtitle:
        alert_obj["subtitle"] = clean_subtitle
    level = interruption_level if interruption_level in ("passive", "active", "time-sensitive") else (
        "time-sensitive" if safe_key in ("depart", "watch_guard", "t3_waiting") else "active"
    )
    aps_alert: dict[str, Any] = {
        "alert": alert_obj,
        "interruption-level": level,
    }
    if level != "passive":
        aps_alert["sound"] = "default"
    if category in INTERACTIVE_CATEGORIES:
        aps_alert["category"] = category
    if thread_id:
        aps_alert["thread-id"] = str(thread_id).strip()[:64]
    if badge is not None:
        aps_alert["badge"] = max(0, int(badge))
    payload: dict[str, Any] = {"aps": aps_alert, "template": safe_key}
    if url:
        payload["url"] = str(url)[:240]
    if collapse_id:
        payload["_apns_collapse_id"] = str(collapse_id).strip()[:64]
    if isinstance(action_meta, dict):
        for k, v in action_meta.items():
            if k in _ACTION_META_KEYS and v is not None and v != "":
                payload[k] = str(v)[:160] if isinstance(v, str) else v
    return payload


async def _enqueue_live_event_for_endpoint(
    conn: asyncpg.Connection,
    *,
    endpoint_id: Any,
    dedupe_key: str,
    live_event: str,
    live_mode: str = "standby",
    session_id: str = "",
    is_running: bool = False,
    target_ts: float | None = None,
    needs_attention: bool = False,
    live_title: str = "",
    live_subtitle: str = "",
    session_kind: str = "",
    active_session_id: str = "",
    deep_link: str = "",
    progress: float | None = None,
    badge_count: int | None = None,
    dismissal_delay: int = 12,
    template_key: str = "event",
    ttl_seconds: int = 300,
    now_dt: datetime | None = None,
) -> int:
    """定向向单个 live_activity 端点入队一条 update/end（用于清理被顶替或迟到上报的僵尸灵动岛）。"""
    cur_now = now_dt or clock.now()
    payload = build_public_payload(
        "liveactivity",
        template_key=template_key,
        live_event=live_event,
        live_mode=live_mode,
        session_id=session_id,
        is_running=is_running,
        target_ts=target_ts,
        needs_attention=needs_attention,
        live_title=live_title,
        live_subtitle=live_subtitle,
        session_kind=session_kind,
        active_session_id=active_session_id,
        deep_link=deep_link,
        progress=progress,
        badge_count=badge_count,
        dismissal_delay=dismissal_delay,
        now_ts=int(cur_now.timestamp()),
    )
    expires_at = cur_now + timedelta(seconds=max(30, int(ttl_seconds)))
    dkey = f"{dedupe_key}:{endpoint_id}"[:180] if dedupe_key else ""
    res = await conn.execute(
        """INSERT INTO push_deliveries
             (endpoint_id, push_type, dedupe_key, template_key, payload_json, status, next_attempt_at, expires_at, created_at, updated_at)
           VALUES ($1, 'liveactivity', $2, $3, $4::jsonb, 'pending', $5, $6, $5, now())
           ON CONFLICT (dedupe_key) WHERE dedupe_key <> '' DO NOTHING""",
        endpoint_id, dkey, template_key, json.dumps(payload, ensure_ascii=False), cur_now, expires_at,
    )
    if res == "INSERT 0 1":
        try:
            await conn.execute("SELECT pg_notify('alife_events', 'apns')")
        except Exception:  # noqa: BLE001
            pass
        return 1
    return 0


async def register_endpoint(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    installation_id: str,
    token: str,
    token_kind: str = "device",
    device_kind: str = "ios",
    environment: str = "production",
    activity_id: str = "",
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    inst = str(installation_id or "").strip()[:80]
    tok = str(token or "").strip()
    if not inst or len(tok) < 16:
        raise ValueError("缺少有效的 installation_id 或 APNs token")
    if token_kind not in ("device", "live_start", "live_activity"):
        raise ValueError("token_kind 只能是 device / live_start / live_activity")
    if device_kind not in ("ios", "watch", "mac"):
        raise ValueError("device_kind 只能是 ios / watch / mac")
    env_norm = "sandbox" if str(environment).strip().lower() == "sandbox" else "production"
    act_id = str(activity_id or "").strip()[:80]
    thmac = _token_hmac(sealer, tok)
    tsealed = sealer.seal(tok)
    cur_now = now_dt or clock.now()

    async def _register_live_activity_body() -> dict[str, Any]:
        # 防止乱序到达的旧 live_activity 注册请求复活已被 superseded/ended/client_ended 的僵尸活动反杀新活动
        if act_id and callable(getattr(conn, "fetchrow", None)):
            existing = await conn.fetchrow(
                """SELECT id, generation, active, invalidated_reason
                   FROM push_endpoints
                   WHERE installation_id = $1 AND token_kind = 'live_activity' AND activity_id = $2""",
                inst, act_id,
            )
            if existing and not existing["active"] and str(existing["invalidated_reason"] or "") in ("superseded", "ended", "client_ended"):
                out_rej: dict[str, Any] = {
                    "endpoint_id": str(existing["id"]),
                    "generation": int(existing["generation"]),
                    "active": False,
                    "rejected": True,
                }
                if callable(getattr(conn, "fetchval", None)):
                    try:
                        out_rej["live_state"] = await _read_live_state_readonly(conn, sealer=sealer, cur_now=cur_now)
                    except Exception:  # noqa: BLE001
                        pass
                return out_rej

        superseded_ids: list[Any] = []
        fetch_fn = getattr(conn, "fetch", None)
        if callable(fetch_fn):
            old_rows = await fetch_fn(
                """UPDATE push_endpoints
                   SET active = false, invalidated_reason = 'superseded', updated_at = now()
                   WHERE installation_id = $1 AND token_kind = 'live_activity' AND activity_id <> $2 AND active = true
                   RETURNING id""",
                inst, act_id,
            )
            superseded_ids = [r["id"] for r in (old_rows or []) if r and r.get("id") is not None]
        else:
            await conn.execute(
                """UPDATE push_endpoints
                   SET active = false, invalidated_reason = 'superseded', updated_at = now()
                   WHERE installation_id = $1 AND token_kind = 'live_activity' AND activity_id <> $2 AND active = true""",
                inst, act_id,
            )

        row = await conn.fetchrow(
            """INSERT INTO push_endpoints
                 (installation_id, device_kind, token_kind, environment, activity_id, token_hmac, token_sealed, generation, active, invalidated_reason, updated_at)
               VALUES ($1, $2, $3, $4, $5, $6, $7, 1, true, '', now())
               ON CONFLICT (installation_id, token_kind, activity_id) DO UPDATE
                 SET device_kind = EXCLUDED.device_kind,
                     environment = EXCLUDED.environment,
                     token_hmac = EXCLUDED.token_hmac,
                     token_sealed = EXCLUDED.token_sealed,
                     generation = CASE WHEN push_endpoints.token_hmac <> EXCLUDED.token_hmac THEN push_endpoints.generation + 1 ELSE push_endpoints.generation END,
                     active = true,
                     invalidated_reason = '',
                     updated_at = now()
               RETURNING id, generation, active""",
            inst, device_kind, token_kind, env_norm, act_id, thmac, tsealed,
        )
        out: dict[str, Any] = {"endpoint_id": str(row["id"]), "generation": int(row["generation"]), "active": bool(row["active"])}
        for old_ep_id in superseded_ids:
            await _enqueue_live_event_for_endpoint(
                conn,
                endpoint_id=old_ep_id,
                dedupe_key=f"la:superseded:{int(cur_now.timestamp() * 1000)}",
                live_event="end",
                live_mode="standby",
                live_title="已更新",
                dismissal_delay=0,
                ttl_seconds=180,
                now_dt=cur_now,
            )
        if callable(getattr(conn, "fetchval", None)):
            try:
                out["live_state"] = await _reconcile_registered_live_endpoint_locked(
                    conn, sealer=sealer, endpoint_id=row["id"], now_dt=cur_now
                )
            except Exception:  # noqa: BLE001 — 极简 mock 连接无 settings/atelier_jobs 表时跳过对账
                log.debug("reconcile registered live_activity endpoint skipped", exc_info=True)
        return out

    if token_kind == "live_activity":
        tx_fn = getattr(conn, "transaction", None)
        if callable(tx_fn):
            async with tx_fn():
                await conn.execute("SELECT pg_advisory_xact_lock(hashtext('apns.live_lanes'))")
                return await _register_live_activity_body()
        return await _register_live_activity_body()

    # device / live_start：重装 App 后新 installation_id 拿到同一物理 token，自动失活旧安装行防止重装双发
    await conn.execute(
        """UPDATE push_endpoints
           SET active = false, invalidated_reason = 'reinstalled', updated_at = now()
           WHERE token_hmac = $1 AND token_kind = $2 AND installation_id <> $3 AND active = true""",
        thmac, token_kind, inst,
    )
    row = await conn.fetchrow(
        """INSERT INTO push_endpoints
             (installation_id, device_kind, token_kind, environment, activity_id, token_hmac, token_sealed, generation, active, invalidated_reason, updated_at)
           VALUES ($1, $2, $3, $4, $5, $6, $7, 1, true, '', now())
           ON CONFLICT (installation_id, token_kind, activity_id) DO UPDATE
             SET device_kind = EXCLUDED.device_kind,
                 environment = EXCLUDED.environment,
                 token_hmac = EXCLUDED.token_hmac,
                 token_sealed = EXCLUDED.token_sealed,
                 generation = CASE WHEN push_endpoints.token_hmac <> EXCLUDED.token_hmac THEN push_endpoints.generation + 1 ELSE push_endpoints.generation END,
                 active = true,
                 invalidated_reason = '',
                 updated_at = now()
           RETURNING id, generation, active""",
        inst, device_kind, token_kind, env_norm, act_id, thmac, tsealed,
    )
    return {"endpoint_id": str(row["id"]), "generation": int(row["generation"]), "active": bool(row["active"])}


async def deactivate_installation(conn: asyncpg.Connection, installation_id: str, *, activity_id: str = "") -> int:
    inst = str(installation_id or "").strip()[:80]
    act = str(activity_id or "").strip()[:80]
    if act:
        res = await conn.execute(
            """UPDATE push_endpoints
               SET active = false, invalidated_reason = 'client_ended', updated_at = now()
               WHERE installation_id = $1 AND token_kind = 'live_activity' AND activity_id = $2 AND active = true""",
            inst, act,
        )
    else:
        res = await conn.execute(
            "UPDATE push_endpoints SET active = false, invalidated_reason = 'logout', updated_at = now() WHERE installation_id = $1 AND active = true",
            inst,
        )
    try:
        return int(str(res).split()[-1])
    except Exception:  # noqa: BLE001
        return 0


HER_MESSAGE_BURST_SEC = 600
DECISION_HER_DEDUPE_SEC = 120
CHAT_DONE_MIN_ELAPSED_SEC = 180.0
CHAT_DONE_INACTIVE_SEC = 180
QUIET_HOURS_TZ = ZoneInfo("Asia/Tokyo")
QUIET_START_MINUTE = 23 * 60 + 30  # 23:30 JST
QUIET_END_MINUTE = 7 * 60 + 30     # 07:30 JST

_PROBE_DECISION_EXACT = frozenset({
    "probe",
    "noop",
    "noop-check",
    "pending-cards-check",
    "smoke",
    "smoke-test",
    "selftest",
    "self-test",
    "health-check",
    "healthcheck",
})
_PROBE_DECISION_PREFIXES = ("probe:", "probe-", "noop-", "noop:", "test-probe", "selftest:")


def is_quiet_hours(now_dt: datetime | None = None) -> bool:
    """判断当前是否处于夜间静默时段（23:30–07:30 JST）：该时段所有推送降级 passive，不响铃不亮屏。"""
    dt = now_dt or clock.now()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(QUIET_HOURS_TZ)
    minute_of_day = local.hour * 60 + local.minute
    return minute_of_day >= QUIET_START_MINUTE or minute_of_day < QUIET_END_MINUTE


def is_probe_decision_title(title: str | None) -> bool:
    """识别内部自检/探针类脏卡片标题，避免误发到真机锁屏。"""
    t = str(title or "").strip().lower()
    if not t:
        return False
    return t in _PROBE_DECISION_EXACT or t.startswith(_PROBE_DECISION_PREFIXES)


async def is_user_active_in_space(
    conn: asyncpg.Connection,
    *,
    within_seconds: int = 120,
    only_postures: tuple[str, ...] | None = None,
    exclude_inbox_id: int | None = None,
    now_dt: datetime | None = None,
) -> bool:
    """判断用户刚刚是否正在操作箱庭页面或在对话中活跃（复用 space_presence 与最近 owner 发信记录）。"""
    cur_now = now_dt or clock.now()
    try:
        row = await conn.fetchrow("SELECT posture, updated_at FROM space_presence WHERE id = 1")
    except Exception:  # noqa: BLE001 — 极简测试库无此表时按不在线处理
        row = None
    if row and row["updated_at"] is not None:
        age_s = (cur_now - row["updated_at"]).total_seconds()
        if -5.0 <= age_s <= float(within_seconds):
            if only_postures is None or str(row["posture"] or "") in only_postures:
                return True
    # 停留在聊天页持续问答时未必频繁切页刷新 space_presence；补充检查最近本人发起的对话消息
    if only_postures is None or "talk" in only_postures:
        try:
            recent_chat = await conn.fetchval(
                """SELECT 1 FROM nijika_inbox
                   WHERE task_kind = 'user_chat'
                     AND sender = 'owner'
                     AND ($3::bigint IS NULL OR id <> $3)
                     AND created_at >= $1
                     AND created_at <= $2
                   LIMIT 1""",
                cur_now - timedelta(seconds=max(1, int(within_seconds))),
                cur_now + timedelta(seconds=5),
                int(exclude_inbox_id) if exclude_inbox_id is not None else None,
            )
            if recent_chat:
                return True
        except Exception:  # noqa: BLE001 — 极简测试库无此表时降级忽略
            pass
    return False


async def should_suppress_talk_push(pool: asyncpg.Pool, *, within_seconds: int = 120) -> bool:
    """用户正停留在对话页或刚刚发过聊天消息时跳过响铃推送（查表失败时放行不吞消息）。"""
    try:
        async with pool.acquire() as conn:
            return await is_user_active_in_space(conn, within_seconds=within_seconds, only_postures=("talk",))
    except Exception:  # noqa: BLE001
        return False


async def _independent_receipt(conn, meta, key, cards) -> bool:
    """不同会话的独立回报可静默保留。同会话只例外处理另一轮已撤回、各端均未出箱的提问。"""
    if not isinstance(meta, dict) or not isinstance(cards, list) or not cards or None in cards:
        return False
    mid, tid = meta.get("message_id"), meta.get("chat_thread_id")
    if not all(type(x) is int and 0 < x < 2**63 for x in (mid, tid)) or key != f"her:{mid}":
        return False
    return bool(await conn.fetchval(
        """SELECT count(*)=1 FROM her_reach_log l
           JOIN chat_messages m ON m.id=l.message_id AND m.thread_id=$2 AND m.role='assistant' AND m.speaker='nijika'
           JOIN nijika_inbox n ON n.delivery_key=l.delivery_key AND n.origin_thread_id=m.thread_id
           JOIN butler_runs r ON r.id=n.origin_run_id AND r.origin_thread_id=m.thread_id AND r.trigger='owner'
           JOIN chat_messages u ON u.id=r.origin_message_id AND u.id=n.origin_message_id AND u.thread_id=m.thread_id
           WHERE l.message_id=$1 AND l.tell_class='reply_back' AND l.held='' AND l.delivery_key<>''
             AND n.bridge_status='done' AND u.role='user' AND n.payload #>> '{context,user_origin}'='true'
             AND NOT r.cancel_requested AND r.status<>'cancelled' AND n.persona_id='nijika'
             AND coalesce(n.payload #>> '{context,no_observe}', 'false')='false'
             AND coalesce(n.payload #>> '{context,wake,no_observe}', 'false')='false'
             AND NOT EXISTS (SELECT 1 FROM her_reach_log h WHERE h.message_id=m.id AND h.id<>l.id AND h.held='')
             AND (SELECT count(*) FROM butler_items i JOIN butler_runs b ON b.id=i.run_id
                  JOIN chat_messages v ON v.id=b.origin_message_id AND v.thread_id=b.origin_thread_id AND v.role='user'
                  WHERE i.id=ANY($3::bigint[]) AND b.trigger='owner'
                    AND NOT EXISTS (SELECT 1 FROM butler_chat_items WHERE item_id=i.id AND run_id=r.id)
                    AND (v.thread_id<>m.thread_id OR (
                        i.mode='suggested' AND i.atype='inquire'
                        AND i.status='expired' AND i.decided_by='butler' AND v.id<>u.id AND b.id<>r.id
                        AND (SELECT bool_and(d.status='pending' AND d.attempts=0 AND d.lease_until IS NULL
                                            AND d.last_status IS NULL AND d.template_key='decision' AND d.push_type='alert')
                             FROM push_endpoints e JOIN push_deliveries d
                               ON d.dedupe_key='butler-open:'||i.id::text||':'||e.id::text
                              AND d.dedupe_key<>'' AND d.endpoint_id=e.id)
                        AND n.task_kind='hand_callback' AND n.sender='hand:hands' AND n.job='hands'
                        AND n.payload #>> '{context,wake,trusted_input}'='true'
                        AND n.payload #>> '{context,dedup_key}'=l.delivery_key
                        AND EXISTS (SELECT 1 FROM butler_items a
                            WHERE a.run_id=r.id AND a.atype='dispatch' AND a.exec->>'state'='needs_review'
                              AND a.id::text=n.payload #>> '{context,item_id}'
                              AND l.delivery_key='single:'||a.id::text||':r'||coalesce(a.exec->>'revise_count','0')
                                  ||':needs_review:report:'||(SELECT max(id)::text FROM hand_reports WHERE item_id=a.id))
                    ))
                 )=cardinality($3)""", mid, tid, cards))


async def enqueue_for_active_endpoints(
    conn: asyncpg.Connection,
    *,
    push_type: str,
    dedupe_key: str,
    template_key: str = "her_message",
    title: str = "",
    subtitle: str = "",
    body: str = "",
    category: str = "",
    thread_id: str = "",
    collapse_id: str = "",
    interruption_level: str = "",
    action_meta: dict[str, Any] | None = None,
    live_event: str = "update",
    live_mode: str = "standby",
    session_id: str = "",
    is_running: bool = False,
    target_ts: float | None = None,
    needs_attention: bool = False,
    live_title: str = "",
    live_subtitle: str = "",
    session_kind: str = "",
    active_session_id: str = "",
    deep_link: str = "",
    progress: float | None = None,
    badge_count: int | None = None,
    dismissal_delay: int = 15,
    url: str = "",
    badge: int | None = None,
    sync_kind: str = "",
    ttl_seconds: int = 3600,
    now_dt: datetime | None = None,
) -> int:
    """按 push_type 匹配当前活跃端点写入 push_deliveries 出箱（按 dedupe_key 幂等去重，并立即唤醒 router 消费）。"""
    cur_now = now_dt or clock.now()
    want_token_kinds = (
        ["live_start"] if (push_type == "liveactivity" and live_event == "start")
        else (["live_activity"] if push_type == "liveactivity" else ["device"])
    )
    if want_token_kinds == ["live_activity"]:
        # 仅匹配 10 小时内刷新的活跃灵动岛 token，避免多天前未关闭的死活动挤占名额
        eps = await conn.fetch(
            """SELECT id FROM push_endpoints
               WHERE active = true AND token_kind = 'live_activity'
                 AND updated_at > $1
               ORDER BY updated_at DESC LIMIT 8""",
            cur_now - timedelta(hours=10),
        )
    else:
        eps = await conn.fetch(
            "SELECT id FROM push_endpoints WHERE active = true AND token_kind = ANY($1::text[]) ORDER BY updated_at DESC LIMIT 8",
            want_token_kinds,
        )
    if not eps:
        return 0
    eff_collapse_id = collapse_id
    eff_interruption_level = interruption_level
    clean_tid = str(thread_id or "").strip()[:64]
    # 建卡双杀消重：刚推完「等你拍板/等你答复」卡片后的 2 分钟内，紧随其后的小夏主动口播不再二次弹窗
    if (
        push_type == "alert"
        and template_key == "her_message"
        and str(dedupe_key or "").startswith("her:")
    ):
        try:
            recent_decision = await conn.fetchval(
                """SELECT array_agg(DISTINCT substring(dedupe_key FROM
                       ('^butler-open:([1-9][0-9]{0,17}):' || endpoint_id::text || '$'))::bigint)
                   FROM push_deliveries
                   WHERE push_type = 'alert'
                     AND template_key = 'decision'
                     AND status <> 'dropped'
                     AND created_at >= $1
                     AND created_at <= $2""",
                cur_now - timedelta(seconds=DECISION_HER_DEDUPE_SEC),
                cur_now,
            )
        except Exception:  # noqa: BLE001 — 极简 mock conn 未实现 fetchval 时不阻断
            recent_decision = None
        if recent_decision:
            if not await _independent_receipt(conn, action_meta, dedupe_key, recent_decision):
                return 0
            eff_interruption_level = "passive"
    # 夜间静默 / 专注免打扰（单一真源 proactivity_policy）：所有非测试通知统一降级为 passive，不响铃不亮屏，仅静默留在通知中心
    if push_type == "alert" and template_key != "test" and await proactivity_policy.is_silent_delivery_now(conn, cur_now):
        eff_interruption_level = "passive"
    # 连续来信降噪：同线程默认折叠替换原横幅，10 分钟内续发 her_message 一律降级 passive 静音更新
    if push_type == "alert" and template_key == "her_message":
        if clean_tid and not eff_collapse_id:
            eff_collapse_id = clean_tid
        if not eff_interruption_level:
            try:
                recent_her = await conn.fetchval(
                    """SELECT 1 FROM push_deliveries
                       WHERE push_type = 'alert'
                         AND template_key = 'her_message'
                         AND status <> 'dropped'
                         AND created_at >= $1
                         AND created_at <= $2
                       LIMIT 1""",
                    cur_now - timedelta(seconds=HER_MESSAGE_BURST_SEC),
                    cur_now,
                )
                if recent_her:
                    eff_interruption_level = "passive"
            except Exception:  # noqa: BLE001
                pass
    if push_type == "alert" and not eff_collapse_id and dedupe_key:
        eff_collapse_id = hashlib.sha256(str(dedupe_key).encode("utf-8")).hexdigest()[:32]
    payload = build_public_payload(
        push_type,
        template_key=template_key,
        title=title,
        subtitle=subtitle,
        body=body,
        category=category,
        thread_id=thread_id,
        collapse_id=eff_collapse_id,
        interruption_level=eff_interruption_level,
        action_meta=action_meta,
        live_event=live_event,
        live_mode=live_mode,
        session_id=session_id,
        is_running=is_running,
        target_ts=target_ts,
        needs_attention=needs_attention,
        live_title=live_title,
        live_subtitle=live_subtitle,
        session_kind=session_kind,
        active_session_id=active_session_id,
        deep_link=deep_link,
        progress=progress,
        badge_count=badge_count,
        dismissal_delay=dismissal_delay,
        url=url,
        badge=badge,
        sync_kind=sync_kind,
        now_ts=int(cur_now.timestamp()),
    )
    expires_at = cur_now + timedelta(seconds=max(30, int(ttl_seconds)))
    queued = 0
    for ep in eps:
        dkey = f"{dedupe_key}:{ep['id']}"[:180] if dedupe_key else ""
        res = await conn.execute(
            """INSERT INTO push_deliveries
                 (endpoint_id, push_type, dedupe_key, template_key, payload_json, status, next_attempt_at, expires_at, created_at, updated_at)
               VALUES ($1, $2, $3, $4, $5::jsonb, 'pending', $6, $7, $6, now())
               ON CONFLICT (dedupe_key) WHERE dedupe_key <> '' DO NOTHING""",
            ep["id"], push_type, dkey, template_key, json.dumps(payload, ensure_ascii=False), cur_now, expires_at,
        )
        if res == "INSERT 0 1":
            queued += 1
    if queued > 0:
        try:
            await conn.execute("SELECT pg_notify('alife_events', 'apns')")
        except Exception:  # noqa: BLE001 — 唤醒失败不影响轮询兜底
            pass
    return queued


def _lane_priority(lane: dict[str, Any]) -> int:
    src = str(lane.get("source") or "")
    if src == "t3" and lane.get("needs_attention"):
        return 100
    if src == "focus":
        return 85
    if src == "atelier":
        return 70
    if src == "t3":
        return 60
    if src == "nijika":
        return 45
    return 10


def _lane_signature(lane: dict[str, Any] | None) -> str:
    if not lane:
        return ""
    prog = lane.get("progress")
    prog_bucket = round(float(prog), 2) if prog is not None else None
    target_bucket = int(float(lane["target_ts"])) if lane.get("target_ts") is not None else None
    return json.dumps({
        "source": lane.get("source", ""),
        "mode": lane.get("mode", "standby"),
        "title": lane.get("title", ""),
        "subtitle": lane.get("subtitle", ""),
        "needs_attention": bool(lane.get("needs_attention")),
        "is_running": bool(lane.get("is_running")),
        "target_ts": target_bucket,
        "session_kind": lane.get("session_kind", ""),
        "active_session_id": lane.get("active_session_id", ""),
        "deep_link": lane.get("deep_link", ""),
        "progress": prog_bucket,
        "badge_count": lane.get("badge_count"),
    }, sort_keys=True, ensure_ascii=False)


LIVE_UPDATE_MIN_INTERVAL_SEC = 45.0
LIVE_START_COOLDOWN_SEC = 20.0


def _load_live_lanes_store(raw_store: Any) -> dict[str, Any]:
    if not isinstance(raw_store, str) or not raw_store.strip():
        return {}
    try:
        loaded = json.loads(raw_store)
        return loaded if isinstance(loaded, dict) else {}
    except ValueError:
        return {}


def _prune_live_lanes(lanes: dict[str, Any], now_ts: float) -> tuple[dict[str, Any], bool]:
    pruned: dict[str, Any] = {}
    changed = False
    for k, entry in lanes.items():
        if isinstance(entry, dict) and float(entry.get("expires_ts") or 0.0) > now_ts:
            pruned[k] = entry
        else:
            changed = True
    return pruned, changed


def _format_live_state(winner: dict[str, Any] | None, last_end: dict[str, Any] | None, cur_now: datetime) -> dict[str, Any]:
    return {
        "active": winner is not None,
        "winner": (
            {
                "source": str(winner.get("source") or ""),
                "mode": str(winner.get("mode") or "standby"),
                "title": str(winner.get("title") or ""),
                "subtitle": str(winner.get("subtitle") or ""),
                "is_running": bool(winner.get("is_running")),
                "needs_attention": bool(winner.get("needs_attention")),
                "target_ts": winner.get("target_ts"),
                "session_kind": str(winner.get("session_kind") or ""),
                "active_session_id": str(winner.get("active_session_id") or ""),
                "deep_link": str(winner.get("deep_link") or ""),
                "progress": winner.get("progress"),
                "badge_count": winner.get("badge_count"),
            }
            if winner
            else None
        ),
        "last_end": (
            {
                "title": str(last_end.get("title") or ""),
                "subtitle": str(last_end.get("subtitle") or ""),
                "ts": float(last_end.get("ts") or 0.0),
            }
            if (winner is None and isinstance(last_end, dict) and last_end.get("title"))
            else None
        ),
        "sampled_at": cur_now.isoformat(),
    }


def _build_atelier_lane_spec(
    running_rows: list[Any],
    *,
    sealer: Sealer | None = None,
    fallback_job: Any = None,
    fallback_title: str = "",
) -> dict[str, Any]:
    """根据当前 running 的 atelier_jobs 列表构造统一的 atelier 通道参数。"""
    lead = running_rows[0]
    is_song_art = any(str(r["purpose"] or "") == "image.song_art" for r in running_rows)
    total_want = sum(max(1, int(r["want"] or 1)) for r in running_rows)
    total_done = sum(max(0, min(max(1, int(r["want"] or 1)), int(r["done"] or 0))) for r in running_rows)
    clean_title = ""
    if fallback_job is not None and int(fallback_job.get("id") or -1) == int(lead["id"]) and str(fallback_title or "").strip():
        clean_title = str(fallback_title).strip()
    elif sealer is not None and lead["work_title_sealed"]:
        try:
            clean_title = str(sealer.open(lead["work_title_sealed"]) or "").strip()
        except Exception:  # noqa: BLE001
            clean_title = ""
    elif str(fallback_title or "").strip():
        clean_title = str(fallback_title).strip()
    head = "曲绘生成中" if is_song_art else "画桌生图中"
    if len(running_rows) > 1:
        sub = f"{clean_title} 等 {len(running_rows)} 项 · {total_done}/{total_want}" if clean_title else f"进行中 {len(running_rows)} 项 · {total_done}/{total_want}"
    else:
        sub = f"{clean_title} · {total_done}/{total_want}" if clean_title else f"第 {min(total_want, total_done + 1)}/{total_want} 张"
    prog = max(0.08, float(total_done) / float(total_want)) if total_done > 0 else 0.08
    return {
        "source": "atelier",
        "mode": "generating",
        "title": notify.sanitize_push_text(head, max_len=44),
        "subtitle": notify.sanitize_push_text(sub, max_len=64),
        "target_ts": None,
        "needs_attention": False,
        "is_running": True,
        "session_kind": "atelier",
        "active_session_id": f"atelier-{lead['id']}",
        "deep_link": "hakoniwa://atelier",
        "progress": round(max(0.0, min(1.0, float(prog))), 3),
        "badge_count": len(running_rows) if len(running_rows) > 1 else None,
        "template_key": "event",
    }


async def _query_running_atelier_rows(conn: asyncpg.Connection) -> list[Any]:
    # 2026-12-07：听歌后台自动生成的曲绘（image.song_art / author='song_art'）不走 APNs 远程灵动岛与 push-to-start 弹窗，
    # 仅保留画桌主动发起的生图任务。
    return list(
        await conn.fetch(
            """SELECT j.id, j.purpose, j.done, j.want, j.started_at, w.title AS work_title_sealed
               FROM atelier_jobs j
               LEFT JOIN atelier_versions v ON v.id = j.version_id
               LEFT JOIN atelier_works w ON w.id = v.work_id
               WHERE j.state IN ('running', 'queued')
                 AND COALESCE(j.purpose, '') <> 'image.song_art'
                 AND COALESCE(w.author, '') <> 'song_art'
               ORDER BY (j.state = 'running') DESC, j.started_at DESC NULLS LAST, j.id DESC"""
        )
    )


async def _read_live_state_readonly(
    conn: asyncpg.Connection,
    *,
    sealer: Sealer | None,
    cur_now: datetime,
) -> dict[str, Any]:
    """零写库、零入队的纯内存权威灵动岛状态计算（供 hk_view 只读旁观与只读 sealed Key 使用）。"""
    now_ts = cur_now.timestamp()
    raw_store = await conn.fetchval("SELECT value FROM settings WHERE key = $1", LIVE_LANES_SETTING_KEY)
    store = _load_live_lanes_store(raw_store)
    lanes, _ = _prune_live_lanes(dict(store.get("lanes") or {}), now_ts)
    if await conn.fetchval("SELECT to_regclass('public.atelier_jobs') IS NOT NULL"):
        running_rows = await _query_running_atelier_rows(conn)
        if running_rows:
            spec = _build_atelier_lane_spec(running_rows, sealer=sealer)
            spec["expires_ts"] = now_ts + 600
            lanes["atelier"] = spec
        else:
            lanes.pop("atelier", None)
    winner = max(lanes.values(), key=_lane_priority) if lanes else None
    last_end = store.get("last_end") if isinstance(store.get("last_end"), dict) else None
    return _format_live_state(winner, last_end, cur_now)


async def _reconcile_registered_live_endpoint_locked(
    conn: asyncpg.Connection,
    *,
    sealer: Sealer | None,
    endpoint_id: Any,
    now_dt: datetime,
) -> dict[str, Any]:
    """在已持有 pg_advisory_xact_lock('apns.live_lanes') 下，对刚登记的 live_activity 令牌立刻与后端真源对账：
    - 若此前发出的 push-to-start 在令牌到达前任务就已结束（pending_end_for_unregistered_start=True），定向补发一次 ev=end 并消费标记（绝不误杀用户稍后新开的纯本地灵动岛）；
    - 若任务仍在跑且状态相对 start 已推进（如并发第二单合入），定向补发 ev=update；
    - 同步清除 pending_start_ts，并返回权威 live_state 给客户端即时自愈。
    """
    if not await conn.fetchval("SELECT to_regclass('public.settings') IS NOT NULL"):
        return _format_live_state(None, None, now_dt)
    has_atelier = bool(await conn.fetchval("SELECT to_regclass('public.atelier_jobs') IS NOT NULL"))
    if has_atelier:
        pre_store = _load_live_lanes_store(await conn.fetchval("SELECT value FROM settings WHERE key = $1", LIVE_LANES_SETTING_KEY))
        pre_atelier = (pre_store.get("lanes") or {}).get("atelier") if isinstance(pre_store.get("lanes"), dict) else None
        if isinstance(pre_atelier, dict) and str(pre_atelier.get("active_session_id") or "").startswith("atelier-"):
            await _reconcile_atelier_live_locked(conn, sealer=sealer, now_dt=now_dt, only_if_stale=True)

    now_ts = now_dt.timestamp()
    raw_store = await conn.fetchval("SELECT value FROM settings WHERE key = $1", LIVE_LANES_SETTING_KEY)
    store = _load_live_lanes_store(raw_store)
    lanes, pruned = _prune_live_lanes(dict(store.get("lanes") or {}), now_ts)
    last_sig = str(store.get("last_sig") or "")
    last_push_ts = float(store.get("last_push_ts") or 0.0)
    pending_start_ts = float(store.get("pending_start_ts") or 0.0)
    pending_end = bool(store.get("pending_end_for_unregistered_start"))
    last_end = store.get("last_end") if isinstance(store.get("last_end"), dict) else None
    winner = max(lanes.values(), key=_lane_priority) if lanes else None
    new_sig = _lane_signature(winner)
    dirty = pruned or pending_start_ts > 0.0 or pending_end

    if winner is None:
        end_title = str((last_end or {}).get("title") or "已完成")
        end_sub = str((last_end or {}).get("subtitle") or "")
        recent_end = isinstance(last_end, dict) and 0.0 <= (now_ts - float(last_end.get("ts") or 0.0)) <= 120.0
        pending_end_fresh = pending_end and (recent_end or (pending_start_ts > 0.0 and 0.0 <= (now_ts - pending_start_ts) <= 120.0))
        pending_start_fresh = pending_start_ts > 0.0 and 0.0 <= (now_ts - pending_start_ts) <= 120.0
        # 仅当确实有未送达的近期收岛（pending_end_fresh / 未清空 last_sig / 尚在飞行中的 start）时才定向补发 ev=end，绝不误杀用户新开的纯本地活动
        if pending_end_fresh or last_sig or pending_start_fresh:
            await _enqueue_live_event_for_endpoint(
                conn,
                endpoint_id=endpoint_id,
                dedupe_key=f"la:late-end:{int(now_ts * 1000)}",
                live_event="end",
                live_mode="standby",
                live_title=end_title,
                live_subtitle=end_sub,
                dismissal_delay=8 if recent_end else 0,
                ttl_seconds=300,
                now_dt=now_dt,
            )
            last_sig = ""
            last_push_ts = now_ts
            pending_end = False
            dirty = True
    else:
        pending_end = False
        if new_sig != last_sig:
            sig_hash = hashlib.sha256(f"reg-upd:{new_sig}:{int(now_ts // 5)}".encode("utf-8")).hexdigest()[:16]
            await _enqueue_live_event_for_endpoint(
                conn,
                endpoint_id=endpoint_id,
                dedupe_key=f"la:reg-upd:{winner['source']}:{sig_hash}",
                live_event="update",
                live_mode=str(winner["mode"]),
                session_id=str(winner.get("active_session_id") or f"hk-{winner['source']}"),
                is_running=bool(winner.get("is_running")),
                target_ts=winner.get("target_ts"),
                needs_attention=bool(winner.get("needs_attention")),
                live_title=str(winner.get("title") or ""),
                live_subtitle=str(winner.get("subtitle") or ""),
                session_kind=str(winner.get("session_kind") or ""),
                active_session_id=str(winner.get("active_session_id") or ""),
                deep_link=str(winner.get("deep_link") or ""),
                progress=winner.get("progress"),
                badge_count=winner.get("badge_count"),
                template_key=str(winner.get("template_key") or "event"),
                ttl_seconds=600,
                now_dt=now_dt,
            )
            last_sig = new_sig
            last_push_ts = now_ts
            dirty = True

    if dirty:
        new_store = {
            "lanes": lanes,
            "last_sig": last_sig,
            "last_push_ts": last_push_ts,
            "pending_start_ts": 0.0,
            "pending_end_for_unregistered_start": pending_end,
            "last_end": last_end,
        }
        await conn.execute(
            """INSERT INTO settings (key, value, updated_by, updated_at)
               VALUES ($1, $2, 'apns', now())
               ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = 'apns', updated_at = now()""",
            LIVE_LANES_SETTING_KEY,
            json.dumps(new_store, ensure_ascii=False),
        )
    return _format_live_state(winner, last_end, now_dt)


async def get_authoritative_live_state(
    conn: asyncpg.Connection,
    *,
    sealer: Sealer | None = None,
    now_dt: datetime | None = None,
    allow_write: bool = True,
) -> dict[str, Any]:
    """供 iOS 前台恢复对账的唯一权威灵动岛状态（支持只读旁观模式零写库，写模式在锁内对账真库与过期通道）。"""
    cur_now = now_dt or clock.now()
    if not allow_write:
        return await _read_live_state_readonly(conn, sealer=sealer, cur_now=cur_now)

    async def _body() -> dict[str, Any]:
        if await conn.fetchval("SELECT to_regclass('public.atelier_jobs') IS NOT NULL"):
            await _reconcile_atelier_live_locked(conn, sealer=sealer, now_dt=cur_now, only_if_stale=True)
        now_ts = cur_now.timestamp()
        raw_store = await conn.fetchval("SELECT value FROM settings WHERE key = $1", LIVE_LANES_SETTING_KEY)
        store = _load_live_lanes_store(raw_store)
        lanes, pruned = _prune_live_lanes(dict(store.get("lanes") or {}), now_ts)
        if pruned:
            await _sync_live_lane_locked(
                conn,
                source="_prune", active=False, mode="standby", title="", subtitle="",
                target_ts=None, needs_attention=False, is_running=False, session_kind="",
                active_session_id="", deep_link="", progress=None, badge_count=None,
                template_key="event", ttl_seconds=60, end_title="已结束", end_subtitle="", cur_now=cur_now,
            )
            raw_store = await conn.fetchval("SELECT value FROM settings WHERE key = $1", LIVE_LANES_SETTING_KEY)
            store = _load_live_lanes_store(raw_store)
            lanes, _ = _prune_live_lanes(dict(store.get("lanes") or {}), now_ts)
        winner = max(lanes.values(), key=_lane_priority) if lanes else None
        last_end = store.get("last_end") if isinstance(store.get("last_end"), dict) else None
        return _format_live_state(winner, last_end, cur_now)

    tx_fn = getattr(conn, "transaction", None)
    if callable(tx_fn):
        async with tx_fn():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('apns.live_lanes'))")
            return await _body()
    return await _body()


async def reap_expired_live_lanes(pool: asyncpg.Pool, *, now_dt: datetime | None = None) -> int:
    """周期清理已过期的 apns.live_lanes 并在全部清空时补发 ev=end（复用 router 出箱循环，零新增定时任务）。"""
    cur_now = now_dt or clock.now()
    now_ts = cur_now.timestamp()
    try:
        async with pool.acquire() as conn:
            raw_store = await conn.fetchval("SELECT value FROM settings WHERE key = $1", LIVE_LANES_SETTING_KEY)
            if not isinstance(raw_store, str) or not raw_store.strip():
                return 0
            store = _load_live_lanes_store(raw_store)
            lanes = store.get("lanes")
            if not isinstance(lanes, dict) or not lanes:
                return 0
            has_expired = any(
                not isinstance(entry, dict) or float(entry.get("expires_ts") or 0.0) <= now_ts
                for entry in lanes.values()
            )
            if not has_expired:
                return 0
            return await sync_live_lane(conn, source="_reap", active=False, end_title="已结束", now_dt=cur_now)
    except Exception:  # noqa: BLE001 — 极简测试库无 settings 表时跳过
        return 0


async def get_current_live_session_id(
    conn: asyncpg.Connection,
    *,
    source: str = "t3",
    now_dt: datetime | None = None,
) -> str:
    """读取 apns.live_lanes 中指定 source 当前未过期的 active_session_id（无则返回空串）。"""
    raw_store = await conn.fetchval("SELECT value FROM settings WHERE key = $1", LIVE_LANES_SETTING_KEY)
    if not isinstance(raw_store, str) or not raw_store.strip():
        return ""
    try:
        store = json.loads(raw_store)
    except ValueError:
        return ""
    if not isinstance(store, dict):
        return ""
    lanes = store.get("lanes")
    if not isinstance(lanes, dict):
        return ""
    entry = lanes.get(str(source or "").strip()[:24])
    if not isinstance(entry, dict):
        return ""
    now_ts = (now_dt or clock.now()).timestamp()
    if float(entry.get("expires_ts") or 0.0) <= now_ts:
        return ""
    return str(entry.get("active_session_id") or "").strip()


def _parse_sig_meta(sig: str) -> dict[str, Any]:
    if not sig:
        return {}
    try:
        parsed = json.loads(sig)
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


async def sync_live_lane(
    conn: asyncpg.Connection,
    *,
    source: str,
    active: bool,
    mode: str = "standby",
    title: str = "",
    subtitle: str = "",
    target_ts: float | None = None,
    needs_attention: bool = False,
    is_running: bool = False,
    session_kind: str = "",
    active_session_id: str = "",
    deep_link: str = "",
    progress: float | None = None,
    badge_count: int | None = None,
    template_key: str = "event",
    ttl_seconds: int = 900,
    end_title: str = "",
    end_subtitle: str = "",
    now_dt: datetime | None = None,
) -> int:
    """统一多场景灵动岛调度器（T3 工坊 / 专注倒计时 / 画桌曲绘生图 / 虹夏长思考）。

    - 自动淘汰过期通道，按优先级选出唯一胜出状态；
    - 状态未变时零开销跳过，不刷屏；
    - 有活跃 live_activity 令牌发 update，否则发 live_start（push-to-start）；
    - 所有场景全部结束时自动发 end 收岛，严守「有事才亮、无事不常驻」（ref）。
    """
    cur_now = now_dt or clock.now()
    tx_fn = getattr(conn, "transaction", None)
    if callable(tx_fn):
        async with tx_fn():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('apns.live_lanes'))")
            return await _sync_live_lane_locked(
                conn,
                source=source,
                active=active,
                mode=mode,
                title=title,
                subtitle=subtitle,
                target_ts=target_ts,
                needs_attention=needs_attention,
                is_running=is_running,
                session_kind=session_kind,
                active_session_id=active_session_id,
                deep_link=deep_link,
                progress=progress,
                badge_count=badge_count,
                template_key=template_key,
                ttl_seconds=ttl_seconds,
                end_title=end_title,
                end_subtitle=end_subtitle,
                cur_now=cur_now,
            )
    return await _sync_live_lane_locked(
        conn,
        source=source,
        active=active,
        mode=mode,
        title=title,
        subtitle=subtitle,
        target_ts=target_ts,
        needs_attention=needs_attention,
        is_running=is_running,
        session_kind=session_kind,
        active_session_id=active_session_id,
        deep_link=deep_link,
        progress=progress,
        badge_count=badge_count,
        template_key=template_key,
        ttl_seconds=ttl_seconds,
        end_title=end_title,
        end_subtitle=end_subtitle,
        cur_now=cur_now,
    )


async def _sync_live_lane_locked(
    conn: asyncpg.Connection,
    *,
    source: str,
    active: bool,
    mode: str,
    title: str,
    subtitle: str,
    target_ts: float | None,
    needs_attention: bool,
    is_running: bool,
    session_kind: str,
    active_session_id: str,
    deep_link: str,
    progress: float | None,
    badge_count: int | None,
    template_key: str,
    ttl_seconds: int,
    end_title: str,
    end_subtitle: str,
    cur_now: datetime,
) -> int:
    now_ts = cur_now.timestamp()
    raw_store = await conn.fetchval("SELECT value FROM settings WHERE key = $1", LIVE_LANES_SETTING_KEY)
    store = _load_live_lanes_store(raw_store)
    lanes: dict[str, Any] = dict(store.get("lanes") or {})
    last_sig = str(store.get("last_sig") or "")
    last_push_ts = float(store.get("last_push_ts") or 0.0)
    pending_start_ts = float(store.get("pending_start_ts") or 0.0)
    pending_end = bool(store.get("pending_end_for_unregistered_start"))
    last_end = store.get("last_end") if isinstance(store.get("last_end"), dict) else None

    # 清理已过期的旧通道（防止进程异常退出导致灵动岛长期挂死）
    lanes, _ = _prune_live_lanes(lanes, now_ts)

    src = str(source or "").strip()[:24]
    if active and mode in LIVE_SURFACE_MODES and mode != "standby":
        lanes[src] = {
            "source": src,
            "mode": mode,
            "title": notify.sanitize_push_text(title, max_len=44),
            "subtitle": notify.sanitize_push_text(subtitle, max_len=64),
            "target_ts": float(target_ts) if target_ts is not None else None,
            "needs_attention": bool(needs_attention),
            "is_running": bool(is_running),
            "session_kind": str(session_kind or src)[:24],
            "active_session_id": str(active_session_id or "")[:80],
            "deep_link": str(deep_link or "")[:200],
            "progress": round(max(0.0, min(1.0, float(progress))), 3) if progress is not None else None,
            "badge_count": int(badge_count) if badge_count is not None and int(badge_count) > 0 else None,
            "template_key": template_key,
            "expires_ts": now_ts + max(60, int(ttl_seconds)),
        }
    else:
        lanes.pop(src, None)

    winner = max(lanes.values(), key=_lane_priority) if lanes else None
    new_sig = _lane_signature(winner)

    queued = 0
    if winner is not None:
        pending_end = False
        if new_sig != last_sig:
            has_live_act = bool(await conn.fetchval(
                "SELECT 1 FROM push_endpoints WHERE active = true AND token_kind = 'live_activity' AND updated_at > $1 LIMIT 1",
                cur_now - timedelta(hours=10),
            ))
            if has_live_act:
                pending_start_ts = 0.0
            ev = "update" if has_live_act else "start"
            # push-to-start 发出后 20s 冷却期内，手机尚未回传 live_activity 令牌前严禁重发第二个 live_start（避免双岛孤儿转圈）
            suppress_duplicate_start = (
                ev == "start"
                and pending_start_ts > 0.0
                and 0.0 <= (now_ts - pending_start_ts) < LIVE_START_COOLDOWN_SEC
            )
            prev_meta = _parse_sig_meta(last_sig)
            new_prog = winner.get("progress")
            new_prog_bucket = round(float(new_prog), 2) if new_prog is not None else None
            # 同 source 持续 running -> running 的低优高频 update 45s 内节流防抖；waiting/focus/start/end 与 atelier 进度跳变仍立刻推
            skip_redundant_update = (
                ev == "update"
                and bool(prev_meta)
                and prev_meta.get("source") == winner["source"]
                and prev_meta.get("mode") == winner["mode"]
                and bool(prev_meta.get("needs_attention")) == bool(winner.get("needs_attention"))
                and bool(prev_meta.get("is_running"))
                and bool(winner.get("is_running"))
                and not bool(winner.get("needs_attention"))
                and (now_ts - last_push_ts) < LIVE_UPDATE_MIN_INTERVAL_SEC
                and winner["source"] != "focus"
                and not (winner["source"] == "atelier" and prev_meta.get("progress") != new_prog_bucket)
            )
            if not skip_redundant_update and not suppress_duplicate_start:
                sig_hash = hashlib.sha256(f"{ev}:{new_sig}:{int(now_ts // 5)}".encode("utf-8")).hexdigest()[:16]
                queued = await enqueue_for_active_endpoints(
                    conn,
                    push_type="liveactivity",
                    dedupe_key=f"la:{ev}:{winner['source']}:{sig_hash}",
                    template_key=str(winner.get("template_key") or "event"),
                    live_event=ev,
                    live_mode=str(winner["mode"]),
                    session_id=str(winner.get("active_session_id") or f"hk-{winner['source']}"),
                    is_running=bool(winner.get("is_running")),
                    target_ts=winner.get("target_ts"),
                    needs_attention=bool(winner.get("needs_attention")),
                    live_title=str(winner.get("title") or ""),
                    live_subtitle=str(winner.get("subtitle") or ""),
                    session_kind=str(winner.get("session_kind") or ""),
                    active_session_id=str(winner.get("active_session_id") or ""),
                    deep_link=str(winner.get("deep_link") or ""),
                    progress=winner.get("progress"),
                    badge_count=winner.get("badge_count"),
                    ttl_seconds=600,
                    now_dt=cur_now,
                )
                if queued > 0:
                    last_sig = new_sig
                    last_push_ts = now_ts
                    if ev == "start":
                        pending_start_ts = now_ts
                    else:
                        pending_start_ts = 0.0
    elif last_sig:
        # 所有通道都已清空：自动收岛；若发出过 live_start 但尚无 live_activity 令牌送达，记下 pending_end 供迟到令牌自愈收岛
        clean_end_title = notify.sanitize_push_text(end_title or "已完成", max_len=44) or "已完成"
        clean_end_sub = notify.sanitize_push_text(end_subtitle, max_len=64)
        end_hash = hashlib.sha256(f"{src}:{last_sig}:{clean_end_title}:{clean_end_sub}".encode("utf-8")).hexdigest()[:12]
        queued = await enqueue_for_active_endpoints(
            conn,
            push_type="liveactivity",
            dedupe_key=f"la:end:{src}:{int(now_ts * 1000)}:{end_hash}",
            live_event="end",
            live_mode="standby",
            is_running=False,
            needs_attention=False,
            live_title=clean_end_title,
            live_subtitle=clean_end_sub,
            dismissal_delay=12,
            ttl_seconds=300,
            now_dt=cur_now,
        )
        last_sig = ""
        last_push_ts = now_ts
        if queued == 0 and pending_start_ts > 0.0 and 0.0 <= (now_ts - pending_start_ts) < 120.0:
            pending_end = True
            # 仍在 20s 冷却期内保留 pending_start_ts，避免立刻重画再次双发 live_start
        else:
            pending_end = False
            pending_start_ts = 0.0
        last_end = {"title": clean_end_title, "subtitle": clean_end_sub, "ts": now_ts}

    new_store = {
        "lanes": lanes,
        "last_sig": last_sig,
        "last_push_ts": last_push_ts,
        "pending_start_ts": pending_start_ts,
        "pending_end_for_unregistered_start": pending_end,
        "last_end": last_end,
    }
    await conn.execute(
        """INSERT INTO settings (key, value, updated_by, updated_at)
           VALUES ($1, $2, 'apns', now())
           ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = 'apns', updated_at = now()""",
        LIVE_LANES_SETTING_KEY,
        json.dumps(new_store, ensure_ascii=False),
    )
    return queued


async def notify_decision_card(
    conn: asyncpg.Connection,
    item_id: int,
    *,
    kind: str,
    title: str,
    why: str = "",
    action_type: str = "",
    header: str = "",
) -> int:
    """新建待定提案/叩问卡时入队交互式 APNs 通知（支持 Face ID 锁屏直采/稍后/跳过/答复）。"""
    if is_probe_decision_title(title):
        return 0
    try:
        is_inquire = str(action_type or "") == "inquire"
        head = header or ("等你答复" if is_inquire else f"等你拍板 · {kind}")
        return await enqueue_for_active_endpoints(
            conn,
            push_type="alert",
            dedupe_key=f"butler-open:{item_id}",
            template_key="decision",
            title=head,
            subtitle=str(title or "").strip()[:120],
            body=(str(why or "").strip() or str(title or "").strip())[:160],
            category="HAKONIWA_INQUIRE" if is_inquire else "HAKONIWA_DECIDE",
            thread_id="hakoniwa-decide",
            collapse_id=f"decide-{item_id}",
            action_meta={"decision_id": str(item_id), "item_kind": "butler", "action_type": str(action_type or "")},
            url=f"hakoniwa://desk?item={item_id}",
        )
    except Exception:  # noqa: BLE001 — APNs 排队失败绝不阻断主流程
        return 0


async def _reconcile_atelier_live_locked(
    conn: asyncpg.Connection,
    *,
    sealer: Sealer | None = None,
    end_title: str = "",
    end_subtitle: str = "",
    fallback_job: Any = None,
    fallback_title: str = "",
    now_dt: datetime | None = None,
    only_if_stale: bool = False,
) -> int:
    """在已持有 pg_advisory_xact_lock('apns.live_lanes') 下原子对账 atelier_jobs 与 atelier 通道，消除 TOCTOU。"""
    if not await conn.fetchval("SELECT to_regclass('public.push_endpoints') IS NOT NULL AND to_regclass('public.atelier_jobs') IS NOT NULL"):
        return 0
    cur_now = now_dt or clock.now()
    running_rows = await _query_running_atelier_rows(conn)
    raw_store = await conn.fetchval("SELECT value FROM settings WHERE key = $1", LIVE_LANES_SETTING_KEY)
    store = _load_live_lanes_store(raw_store)
    lanes = store.get("lanes") if isinstance(store.get("lanes"), dict) else {}
    existing_atelier = lanes.get("atelier") if isinstance(lanes.get("atelier"), dict) else None

    if running_rows:
        spec = _build_atelier_lane_spec(
            running_rows, sealer=sealer, fallback_job=fallback_job, fallback_title=fallback_title
        )
        if only_if_stale and existing_atelier is not None:
            if (
                _lane_signature(existing_atelier) == _lane_signature(spec)
                and float(existing_atelier.get("expires_ts") or 0.0) > cur_now.timestamp()
            ):
                return 0
        return await _sync_live_lane_locked(
            conn,
            source="atelier",
            active=True,
            mode=spec["mode"],
            title=spec["title"],
            subtitle=spec["subtitle"],
            target_ts=None,
            needs_attention=False,
            is_running=True,
            session_kind="atelier",
            active_session_id=spec["active_session_id"],
            deep_link=spec["deep_link"],
            progress=spec["progress"],
            badge_count=spec["badge_count"],
            template_key="event",
            ttl_seconds=600,
            end_title="",
            end_subtitle="",
            cur_now=cur_now,
        )

    # 库里已无 running 任务：仅当 lanes 里确实挂着 atelier 通道时才执行收岛，绝不误伤或错标其他过期通道
    if existing_atelier is None:
        return 0
    is_song_art = bool(
        (fallback_job and str(fallback_job.get("purpose") or "") == "image.song_art")
        or str(existing_atelier.get("title") or "").startswith("曲绘")
    )
    eff_end_title = end_title or ("曲绘已完成" if is_song_art else "画桌生图完成")
    eff_end_sub = str(end_subtitle or fallback_title or "").strip()
    return await _sync_live_lane_locked(
        conn,
        source="atelier",
        active=False,
        mode="standby",
        title="",
        subtitle="",
        target_ts=None,
        needs_attention=False,
        is_running=False,
        session_kind="atelier",
        active_session_id="",
        deep_link="",
        progress=None,
        badge_count=None,
        template_key="event",
        ttl_seconds=60,
        end_title=eff_end_title,
        end_subtitle=eff_end_sub,
        cur_now=cur_now,
    )


async def reconcile_atelier_live_conn(
    conn: asyncpg.Connection,
    *,
    sealer: Sealer | None = None,
    end_title: str = "",
    end_subtitle: str = "",
    fallback_job: Any = None,
    fallback_title: str = "",
    now_dt: datetime | None = None,
    only_if_stale: bool = False,
) -> int:
    """以 atelier_jobs(state='running') 为唯一真源（事务锁内查询+更新）同步灵动岛 atelier 通道。"""
    tx_fn = getattr(conn, "transaction", None)
    if callable(tx_fn):
        async with tx_fn():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('apns.live_lanes'))")
            return await _reconcile_atelier_live_locked(
                conn,
                sealer=sealer,
                end_title=end_title,
                end_subtitle=end_subtitle,
                fallback_job=fallback_job,
                fallback_title=fallback_title,
                now_dt=now_dt,
                only_if_stale=only_if_stale,
            )
    return await _reconcile_atelier_live_locked(
        conn,
        sealer=sealer,
        end_title=end_title,
        end_subtitle=end_subtitle,
        fallback_job=fallback_job,
        fallback_title=fallback_title,
        now_dt=now_dt,
        only_if_stale=only_if_stale,
    )


async def reconcile_atelier_live(
    pool: asyncpg.Pool | None,
    *,
    sealer: Sealer | None = None,
    end_title: str = "",
    end_subtitle: str = "",
    fallback_job: Any = None,
    fallback_title: str = "",
    now_dt: datetime | None = None,
) -> int:
    if pool is None:
        return 0
    try:
        async with pool.acquire() as conn:
            return await reconcile_atelier_live_conn(
                conn,
                sealer=sealer,
                end_title=end_title,
                end_subtitle=end_subtitle,
                fallback_job=fallback_job,
                fallback_title=fallback_title,
                now_dt=now_dt,
            )
    except Exception:  # noqa: BLE001
        log.debug("atelier live activity reconcile failed", exc_info=True)
        return 0


async def sync_atelier_job(
    pool: asyncpg.Pool | None,
    *,
    active: bool,
    job: Any,
    work_title: str = "",
    done: int = 0,
    want: int = 1,
    end_title: str = "",
    sealer: Sealer | None = None,
    now_dt: datetime | None = None,
) -> int:
    """将画桌 / 曲绘生图任务同步到 iPhone 灵动岛（以库内真实 running 任务集合为唯一真源）。"""
    del active, done, want
    return await reconcile_atelier_live(
        pool,
        sealer=sealer,
        end_title=end_title,
        end_subtitle=work_title,
        fallback_job=job,
        fallback_title=work_title,
        now_dt=now_dt,
    )


_IS_PERSONA_CHAT = """SELECT 1 FROM nijika_inbox i JOIN chat_messages m ON m.run_id=i.run_id
    JOIN persona_cards p ON p.thread_id=m.thread_id WHERE i.id=$1 LIMIT 1"""
_NIJIKA_LIVE_PROGRESS_THROTTLE_SEC = 30.0
_nijika_progress_live_cache: dict[tuple[int, str], tuple[bool, str, float]] = {}


def _evict_nijika_progress_cache(task_id: int) -> None:
    tid = int(task_id)
    for k in [key for key in _nijika_progress_live_cache if key[0] == tid]:
        _nijika_progress_live_cache.pop(k, None)


async def notify_nijika_progress(
    conn: asyncpg.Connection,
    *,
    task_id: int,
    prog_row: Any,
    body: dict[str, Any],
) -> None:
    """2026-12-07 用户拍板：不再为「小夏在整理」发远程灵动岛 push-to-start 横幅，直接静默返回。"""
    del conn, task_id, prog_row, body
    return None


async def notify_nijika_complete(
    pool: asyncpg.Pool,
    *,
    task_id: int,
    inbox_row: Any,
    raw_status: str,
    reply_text: str,
    told: Any,
    ctx_dict: dict[str, Any],
    resolved_run_id: int | None,
) -> None:
    """虹夏对话完成：自动收起长思考灵动岛；仅在耗时较长且用户已离开箱庭界面时补发 APNs 摘要通知。"""
    _evict_nijika_progress_cache(task_id)
    if str(inbox_row["task_kind"] or "") != "user_chat":
        return
    elapsed_s = (datetime.now(timezone.utc) - inbox_row["created_at"]).total_seconds() if inbox_row["created_at"] is not None else 0.0
    try:
        async with pool.acquire() as conn:
            if await conn.fetchval(_IS_PERSONA_CHAT, task_id): return
            await sync_live_lane(
                conn, source="nijika", active=False,
                end_title="小夏回好了" if raw_status == "done" else "小夏对话结束",
                end_subtitle=reply_text[:48] if raw_status == "done" else "",
            )
            sender_val = str(inbox_row.get("sender") or "").strip() if hasattr(inbox_row, "get") else str(inbox_row["sender"] or "").strip() if "sender" in inbox_row else ""
            is_owner_chat = (not sender_val) or sender_val == "owner"
            if (
                raw_status == "done"
                and is_owner_chat
                and told is None
                and reply_text
                and elapsed_s >= CHAT_DONE_MIN_ELAPSED_SEC
                and not await is_user_active_in_space(conn, within_seconds=CHAT_DONE_INACTIVE_SEC, exclude_inbox_id=task_id)
            ):
                raw_tid = ctx_dict.get("thread_id")
                chat_tid = int(raw_tid) if isinstance(raw_tid, (int, str)) and str(raw_tid).isdigit() else None
                if chat_tid is None and resolved_run_id is not None:
                    chat_tid = await conn.fetchval("SELECT thread_id FROM chat_messages WHERE run_id = $1 ORDER BY id DESC LIMIT 1", resolved_run_id)
                await enqueue_for_active_endpoints(
                    conn, push_type="alert", dedupe_key=f"chat-done:{task_id}", template_key="her_message",
                    title="小夏", body=reply_text, category="HAKONIWA_CHAT",
                    thread_id=f"chat-{chat_tid}" if chat_tid else "chat-main",
                    action_meta=({"chat_thread_id": int(chat_tid)} if chat_tid else None),
                    url=f"hakoniwa://chat?thread={chat_tid}" if chat_tid else "hakoniwa://chat",
                )
    except Exception:  # noqa: BLE001
        log.debug("nijika live activity / chat completion APNs failed (task=%s)", task_id, exc_info=True)


async def send_test_push(
    pool: asyncpg.Pool,
    sealer: Sealer,
    settings: Settings,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """供 /api/push/test 触发真实 APNs 交互通知或远程灵动岛测试并立即消费出箱。"""
    b = body if isinstance(body, dict) else {}
    mode = str(b.get("mode") or "").strip().lower()
    ts_tag = int(clock.now().timestamp())
    async with pool.acquire() as conn:
        if mode == "live_start":
            apns_q = await sync_live_lane(
                conn, source="t3", active=True, mode="workshop",
                title=str(b.get("title") or "工坊 · 箱庭"),
                subtitle=str(b.get("subtitle") or "通知与灵动岛联通验证中"),
                needs_attention=bool(b.get("needs_attention", False)),
                is_running=not bool(b.get("needs_attention", False)),
                session_kind="t3", active_session_id="test-live",
                deep_link="hakoniwa://t3", badge_count=1, ttl_seconds=180,
            )
        elif mode == "live_end":
            apns_q = await sync_live_lane(conn, source="t3", active=False, end_title="联通验证完成")
        elif mode in ("chat", "decide", "t3"):
            cat_map = {"chat": "HAKONIWA_CHAT", "decide": "HAKONIWA_DECIDE", "t3": "HAKONIWA_T3_REPLY"}
            def_title = {"chat": "小夏", "decide": "等你拍板", "t3": "工坊 · 箱庭"}[mode]
            def_url = {"chat": "hakoniwa://chat", "decide": "hakoniwa://desk", "t3": "hakoniwa://t3"}[mode]
            apns_q = await enqueue_for_active_endpoints(
                conn, push_type="alert", dedupe_key=f"push-test:{mode}:{ts_tag}", template_key="test",
                title=str(b.get("title") or def_title), subtitle=str(b.get("subtitle") or ""),
                body=str(b.get("body") or "长按这条通知可以直接回复或操作，不用点进 App。"),
                category=cat_map[mode], url=str(b.get("url") or def_url),
            )
        else:
            apns_q = await enqueue_for_active_endpoints(
                conn, push_type="alert", dedupe_key=f"push-test:default:{ts_tag}", template_key="test",
                title="箱庭", body="推送与交互通知通道已就绪。", category="HAKONIWA_CHAT", url="hakoniwa://chat",
            )
    if apns_q > 0 and is_configured(settings):
        return await process_outbox(pool, sealer, settings, limit=10)
    return {"queued": apns_q, "configured": is_configured(settings)}


async def enqueue_decide_sync(conn: asyncpg.Connection, pending_count: int, *, tag: str = "") -> int:
    """跨端拍板或年轮销账后，向活跃 iOS 设备发一条静默后台同步（更新角标并让手机撤回旧锁屏通知）。"""
    try:
        ts_sec = int(time.time())
        dkey = f"decide-sync:{tag or ts_sec}:{max(0, int(pending_count))}"
        return await enqueue_for_active_endpoints(
            conn,
            push_type="background",
            dedupe_key=dkey,
            template_key="event",
            badge=max(0, int(pending_count)),
            sync_kind="decide",
            ttl_seconds=300,
        )
    except Exception:  # noqa: BLE001 — 后台静默同步失败不影响主交易
        return 0


async def _rejected_event_overtaken(conn, tid, mid, endpoint, collapse_id) -> bool:
    """已明确拒绝的主动事件重试，不用同一折叠键盖过该端已送交的较新回报。"""
    if collapse_id != f"chat-{tid}":
        return False
    newer = await conn.fetchrow(
        """SELECT m.id, d.payload_json FROM chat_message_marks k
           JOIN chat_messages old ON old.id=k.message_id AND old.thread_id=$2
           JOIN her_reach_log e ON e.message_id=old.id AND e.held='' AND e.tell_class='event'
           JOIN chat_messages m ON m.thread_id=old.thread_id AND m.id>old.id
           JOIN her_reach_log r ON r.message_id=m.id AND r.held='' AND r.tell_class='reply_back'
           JOIN push_deliveries d ON d.endpoint_id=$3 AND d.dedupe_key='her:'||m.id::text||':'||d.endpoint_id::text
           WHERE k.message_id=$1 AND k.verdict='dont' AND old.role='assistant' AND old.speaker='nijika'
             AND old.status='done' AND m.role='assistant' AND m.speaker='nijika' AND m.status='done'
             AND NOT EXISTS (SELECT 1 FROM her_reach_log x WHERE x.message_id=old.id AND x.held='' AND x.id<>e.id)
             AND d.template_key='her_message' AND d.push_type='alert' AND d.status='sent' AND d.last_status=200
           ORDER BY m.id DESC LIMIT 1""", mid, tid, endpoint)
    if not newer:
        return False
    payload = newer["payload_json"]
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return False
    return (isinstance(payload, dict) and payload.get("_apns_collapse_id") == collapse_id
            and payload.get("chat_thread_id") == tid and payload.get("message_id") == newer["id"])


async def retire_answered_t3_alerts(conn, *, env_id: str, thread_id: str, request_id: str, request_version: str) -> None:
    """同版本回答已确认，只收起还没被出箱器取走的快捷答题提醒。"""
    if not all((env_id, thread_id, request_id, request_version)):
        return
    expected = {"template": "t3_waiting", "t3_event": "waiting", "aps": {"category": "HAKONIWA_T3_REPLY"},
                "env_id": env_id, "thread_id": thread_id, "request_id": request_id, "request_version": request_version}
    # payload_json 在不同连接上可能是 JSON 对象或其字符串；空路径取文本后统一匹配。
    try:
        async with conn.transaction():  # savepoint: 通知异常不能回滚已确认的回答
            await conn.execute(
                """WITH waiting AS (
                       SELECT d.id, d.payload_json FROM push_endpoints e JOIN push_deliveries d
                         ON d.endpoint_id=e.id AND d.dedupe_key=$1 || ':' || e.id::text AND d.dedupe_key<>''
                       WHERE d.push_type='alert' AND d.template_key='t3_waiting'
                         AND d.lease_until IS NULL
                         AND ((d.status='pending' AND d.attempts=0 AND d.last_status IS NULL)
                           OR (d.status='retry' AND d.attempts>0 AND d.last_status IN (429,500,502,503,504)))
                       FOR UPDATE OF d SKIP LOCKED
                   )
                   UPDATE push_deliveries d SET status='dropped', last_error='answered_t3_request', updated_at=now()
                   FROM waiting w WHERE d.id=w.id AND (w.payload_json #>> '{}')::jsonb @> $2::text::jsonb""",
                f"t3:{env_id}:{thread_id}:waiting:{request_id}", json.dumps(expected))
    except Exception:  # noqa: BLE001
        log.warning("Unable to retire answered workshop alert")


async def _closed_inquiry(pool, payload, delivery, collapse_id, now_dt, tz) -> bool:
    """只拦这张已答、已拒、过期或仍在延后的提问；读过、撤销延后都不算结案。"""
    iid = payload.get("decision_id")
    if not (payload.get("item_kind") == "butler" and payload.get("action_type") == "inquire"
            and isinstance(iid, str) and 0 < len(iid) <= 19 and iid.isascii() and iid.isdecimal()
            and iid[0] != "0" and int(iid) < 2**63 and collapse_id == f"decide-{iid}"
            and delivery["dedupe_key"] == f"butler-open:{iid}:{delivery['endpoint_id']}"):
        return False
    try:
        return bool(await pool.fetchval(
            """SELECT status IN ('accepted', 'rejected', 'expired')
                      OR (status='later' AND snooze_until > $2::date)
               FROM butler_items WHERE id=$1 AND mode='suggested' AND atype='inquire'""",
            int(iid), clock.local_date(now_dt or clock.now(), tz)))
    except Exception:  # noqa: BLE001 — 无法核实时维持原通知，不推断已经答过
        log.warning("Unable to recheck queued inquiry")
        return False


async def _chat_alert_state(pool, payload: dict[str, Any], delivery, now_dt: datetime | None, collapse_id: str) -> str:
    """出箱前核对是否撤单、同条明确反馈和聊天在场。自动刷新清掉的未读点不作证。"""
    mid, tid = payload.get("message_id"), payload.get("chat_thread_id")
    if payload.get("template") != "her_message" or not all(type(x) is int and 0 < x < 2**63 for x in (mid, tid)):
        return ""
    async with pool.acquire() as conn:
        passive = await is_user_active_in_space(conn, only_postures=("talk",), now_dt=now_dt)
        if not passive:
            passive = bool(await conn.fetchval(
                """SELECT 1 FROM chat_message_marks k JOIN chat_messages m ON m.id=k.message_id
                   WHERE m.id=$1 AND m.thread_id=$2 AND m.role='assistant' AND m.speaker='nijika'""", mid, tid))
        # 在场和标记只影响静音。即使等候这些读取期间撤回，也要在交给发送端前核对。
        if delivery["dedupe_key"] == f"her:{mid}:{delivery['endpoint_id']}":
            key = await posted_reply_key(conn, tid, mid)
            if key and await newer_reply_posted(conn, tid, key):
                return "superseded_report"
            if key and (hold := await owner_alert_hold(conn, tid, mid, key)):
                return hold
            if not key and delivery["attempts"] and await _rejected_event_overtaken(
                    conn, tid, mid, delivery["endpoint_id"], collapse_id):
                return "superseded_event"
        return "passive" if passive else ""


async def process_outbox(
    pool: asyncpg.Pool,
    sealer: Sealer,
    settings: Settings,
    *,
    limit: int = 20,
    transport: httpx.AsyncBaseTransport | None = None,
    now_dt: datetime | None = None,
) -> dict[str, int]:
    """可靠发送 APNs 出箱：SKIP LOCKED 租约、410 按 generation 失活、429/5xx 退避重试、过期自动丢弃。"""
    if not is_configured(settings) and transport is None:
        return {"claimed": 0, "sent": 0, "retry": 0, "dropped": 0, "failed": 0}
    cur_now = now_dt or clock.now()
    await reap_expired_live_lanes(pool, now_dt=cur_now)
    claimed: list[dict[str, Any]] = []
    async with pool.acquire() as conn, conn.transaction():
        rows = await conn.fetch(
            """SELECT d.id, d.endpoint_id, d.push_type, d.dedupe_key, d.payload_json, d.attempts, d.expires_at,
                      e.token_sealed, e.environment, e.generation, e.active, e.installation_id, e.token_kind,
                      e.invalidated_reason
               FROM push_deliveries d
               JOIN push_endpoints e ON e.id = d.endpoint_id
               WHERE d.status IN ('pending', 'retry')
                 AND d.next_attempt_at <= $1
                 AND (d.lease_until IS NULL OR d.lease_until < $1)
               ORDER BY d.created_at ASC
               LIMIT $2
               FOR UPDATE OF d SKIP LOCKED""",
            cur_now, max(1, int(limit)),
        )
        for r in rows:
            await conn.execute(
                "UPDATE push_deliveries SET lease_until = $2 WHERE id = $1",
                r["id"], cur_now + timedelta(seconds=LEASE_SECONDS),
            )
            claimed.append(dict(r))

    if not claimed:
        return {"claimed": 0, "sent": 0, "retry": 0, "dropped": 0, "failed": 0}

    sent = retry = dropped = failed = 0
    auth_jwt = provider_jwt(settings, now_ts=cur_now.timestamp()) if is_configured(settings) else "test-jwt"
    use_h2 = transport is None
    async with httpx.AsyncClient(http2=use_h2, timeout=10.0, transport=transport) as client:
        for item in claimed:
            did = item["id"]
            ptype = item["push_type"]
            stored_obj = json.loads(item["payload_json"]) if isinstance(item["payload_json"], str) else dict(item["payload_json"] or {})
            # 严格分离持久化 payload（保留 _apns_collapse_id 等内部元数据）与实际发送 payload
            body_obj = {k: (dict(v) if k == "aps" and isinstance(v, dict) else v) for k, v in stored_obj.items()}
            is_live_end = ptype == "liveactivity" and isinstance(body_obj.get("aps"), dict) and body_obj["aps"].get("event") == "end"
            # 被新活动顶替（superseded）的旧 live_activity 令牌仍允许发出那一条收尾 ev=end，避免手机端残留孤儿岛
            allow_superseded_end = (
                is_live_end
                and item.get("token_kind") == "live_activity"
                and item.get("invalidated_reason") == "superseded"
            )
            if (not item["active"] and not allow_superseded_end) or (item["expires_at"] and item["expires_at"] <= cur_now):
                async with pool.acquire() as c:
                    await c.execute(
                        "UPDATE push_deliveries SET status='dropped', last_error='expired_or_inactive', lease_until=NULL, updated_at=now() WHERE id=$1",
                        did,
                    )
                dropped += 1
                continue
            token = sealer.open(item["token_sealed"])
            use_sb = item["environment"] == "sandbox" or bool(settings.apns_use_sandbox)
            base = APNS_SANDBOX_HOST if use_sb else APNS_PROD_HOST
            topic = f"{settings.apns_bundle_id}.push-type.liveactivity" if ptype == "liveactivity" else settings.apns_bundle_id
            headers = {
                "authorization": f"bearer {auth_jwt}",
                "apns-topic": topic,
                "apns-push-type": ptype,
                "apns-priority": "5" if ptype == "background" else "10",
            }
            if ptype == "background":
                headers["apns-collapse-id"] = "hakoniwa-decide-sync"
            if item["expires_at"]:
                headers["apns-expiration"] = str(int(item["expires_at"].timestamp()))
            collapse_id = str(body_obj.pop("_apns_collapse_id", "") or "").strip()[:64]
            if collapse_id and "apns-collapse-id" not in headers:
                headers["apns-collapse-id"] = collapse_id
            payload_downgraded = False
            try:
                # 同线程共用折叠键，过时回执不能反过来覆盖已送的新消息。静音策略只降噪，不恢复响铃。
                aps = body_obj.get("aps")
                if ptype == "alert" and isinstance(aps, dict) and body_obj.get("template") != "test":
                    state = await _chat_alert_state(pool, body_obj, item, now_dt, collapse_id)
                    if body_obj.get("template") == "decision" and await _closed_inquiry(
                            pool, body_obj, item, collapse_id, now_dt, settings.timezone):
                        state = "inactive_inquiry"
                    if state in ("superseded_report", "owner_stopped_report", "owner_muted_follow_up", "superseded_event", "inactive_inquiry"):
                        await pool.execute(
                            """UPDATE push_deliveries SET status='dropped', last_error=$2,
                               lease_until=NULL, updated_at=now() WHERE id=$1""", did, state)
                        dropped += 1
                        continue
                    item_now = now_dt or clock.now()
                    silent_policy_now = False
                    async with pool.acquire() as pc:
                        silent_policy_now = await proactivity_policy.is_silent_delivery_now(pc, item_now)
                    if state == "passive" or silent_policy_now:
                        if aps.get("interruption-level") != "passive" or "sound" in aps:
                            payload_downgraded = True
                        aps["interruption-level"] = "passive"
                        aps.pop("sound", None)
                        stored_aps = stored_obj.get("aps")
                        if isinstance(stored_aps, dict):
                            stored_aps["interruption-level"] = "passive"
                            stored_aps.pop("sound", None)
                resp = await client.post(f"{base}/3/device/{token}", headers=headers, json=body_obj)
                code = int(resp.status_code)
                apns_id = str(resp.headers.get("apns-id") or "")[:80]
                err_reason = ""
                if code != 200:
                    try:
                        err_reason = str((resp.json() or {}).get("reason") or resp.text[:120])
                    except Exception:  # noqa: BLE001
                        err_reason = resp.text[:120]
            except Exception as exc:  # noqa: BLE001
                code, apns_id, err_reason = 599, "", str(exc)[:120]

            async with pool.acquire() as c, c.transaction():
                attempts = int(item["attempts"] or 0) + 1
                if code == 200:
                    await c.execute(
                        "UPDATE push_deliveries SET status='sent', attempts=$2, apns_id=$3, last_status=200, last_error='', lease_until=NULL, updated_at=now() WHERE id=$1",
                        did, attempts, apns_id,
                    )
                    if is_live_end:
                        await c.execute(
                            """UPDATE push_endpoints
                               SET active = false, invalidated_reason = 'ended', updated_at = now()
                               WHERE id = $1 AND token_kind = 'live_activity' AND generation = $2""",
                            item["endpoint_id"], int(item["generation"]),
                        )
                    sent += 1
                elif code == 410 or (code == 400 and err_reason in ("BadDeviceToken", "Unregistered", "DeviceTokenNotForTopic")):
                    # 按 generation 安全失活：如果期间设备已换新 token（generation 递增），旧投递 410 绝不误杀新端点
                    invalidated_id = await c.fetchval(
                        """UPDATE push_endpoints
                           SET active = false, invalidated_reason = $3, updated_at = now()
                           WHERE id = $1 AND generation = $2
                           RETURNING id""",
                        item["endpoint_id"], int(item["generation"]), f"{code}:{err_reason}"[:80],
                    )
                    if (
                        invalidated_id is not None
                        and item.get("token_kind") == "device"
                        and item.get("installation_id")
                        and (code == 410 or err_reason in ("BadDeviceToken", "Unregistered"))
                    ):
                        # device 端点因卸载/失效被关闭时，联动清理同 installation_id 下残留的 live_start / live_activity 僵尸端点
                        await c.execute(
                            """UPDATE push_endpoints
                               SET active = false, invalidated_reason = 'device_unregistered', updated_at = now()
                               WHERE installation_id = $1
                                 AND token_kind IN ('live_start', 'live_activity')
                                 AND active = true""",
                            item["installation_id"],
                        )
                    await c.execute(
                        "UPDATE push_deliveries SET status='dropped', attempts=$2, last_status=$3, last_error=$4, lease_until=NULL, updated_at=now() WHERE id=$1",
                        did, attempts, code, err_reason[:120],
                    )
                    dropped += 1
                elif code in (429, 500, 502, 503, 504, 599) and attempts < MAX_ATTEMPTS:
                    delay_s = min(900, 15 * (2 ** attempts))
                    if payload_downgraded:
                        # 已降级为 passive 的重试任务写回 stored_obj（仅修改 aps，完整保留 _apns_collapse_id 等内部元数据）
                        await c.execute(
                            """UPDATE push_deliveries
                               SET status='retry', attempts=$2, next_attempt_at=$3, last_status=$4, last_error=$5,
                                   payload_json=$6::jsonb, lease_until=NULL, updated_at=now()
                               WHERE id=$1""",
                            did, attempts, cur_now + timedelta(seconds=delay_s), code, err_reason[:120],
                            json.dumps(stored_obj, ensure_ascii=False),
                        )
                    else:
                        await c.execute(
                            """UPDATE push_deliveries
                               SET status='retry', attempts=$2, next_attempt_at=$3, last_status=$4, last_error=$5, lease_until=NULL, updated_at=now()
                               WHERE id=$1""",
                            did, attempts, cur_now + timedelta(seconds=delay_s), code, err_reason[:120],
                        )
                    retry += 1
                else:
                    await c.execute(
                        "UPDATE push_deliveries SET status='failed', attempts=$2, last_status=$3, last_error=$4, lease_until=NULL, updated_at=now() WHERE id=$1",
                        did, attempts, code, err_reason[:120],
                    )
                    failed += 1
    return {"claimed": len(claimed), "sent": sent, "retry": retry, "dropped": dropped, "failed": failed}
