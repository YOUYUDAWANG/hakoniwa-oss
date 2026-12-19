"""具名转达授权链与开工留痕（2026-12-11，年轮 ref / ref）。

职责：
1. GrokBot、顾问等经服务端认证的具名转达方登记用户同意（设计约定、转达方名字、原消息编号与时间、授权事项），
   生成服务端可独立核验的授权记录（public_id = rc_...）。
2. 服务端严格防冒名、防不具名、防越权：
   - 外部 key 须未吊销、具备 write + sealed（butler_turn），且在服务端允许的具名转达方名单/钥匙编号内；
   - 声明的 relayer 必须与当前认证 key 的规范身份一致（禁止他钥冒充 GrokBot/顾问/本人，也禁止小夏主脑自签）；
   - 原消息编号指向箱庭 chat_messages（chat_msg:<id>）时实时回库核对本人原话与时间；
   - 吊销钥匙或撤销授权后，在途回合立即失权（实时查库熔断）。
3. 每次凭转达同意开工（工坊开单/插话/答复、派活、潜意识续办等）必写一条留痕（relayed_consent_uses），
   用户在箱庭「设置 → 设备与安全」中可直接查看完整原话、转达方、原消息编号、开工轨迹并一键撤销。
4. 核实不了（无记录、过期、不匹配、来源不具名）时，小夏调 ask_owner 直接在用户主对话发一句话 + 一键确认卡片，
   用户点一下即可立刻生效并开工，不默默干等。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import auth, chat_interact, clock, confirm_cards, streams
from .auth import Principal, ScopeError
from .config import Settings, get_settings
from .http_core import _body, _json, api, audit, register_error, state
from .seal import SealError, Sealer

log = logging.getLogger("hakoniwa.relayed_consent")

DEFAULT_TTL_HOURS = 24
MIN_TTL_HOURS = 1
MAX_TTL_HOURS = 72
MAX_SOURCE_AGE_HOURS = 168  # 7 天前的旧话不能被重放成新授权
MAX_FUTURE_SKEW_SECONDS = 300
ASK_OWNER_HOURLY_LIMIT = 6
ASK_OWNER_DEDUP_MINUTES = 10

VALID_SCOPE_KINDS = frozenset({"dispatch", "workshop", "action", "consult", "general"})
ACTIVE_CONSENT_STATUSES = frozenset({"verified", "confirmed_by_owner"})
STATUS_LABELS = {
    "verified": "已核验",
    "confirmed_by_owner": "已本人确认",
    "pending_confirm": "待你确认",
    "rejected": "已拒绝",
    "revoked": "已撤销",
    "expired": "已过期",
}
ACTION_KIND_LABELS = {
    "turn_authorized": "回合核验放行",
    "t3_start": "工坊开单",
    "t3_send": "工坊发消息",
    "t3_respond": "工坊答复",
    "t3_interrupt": "工坊叫停",
    "t3_organize": "工坊整理",
    "dispatch": "派活开工",
    "subconscious": "潜意识续办",
    "action_record": "直接记账/执行",
    "owner_confirmed": "主对话本人一键确认",
    "owner_rejected": "主对话本人拒绝",
    "owner_revoked": "用户手动撤销",
}

_PUBLIC_ID_RE = re.compile(r"^rc_[A-Za-z0-9_-]{8,64}$")
_MSG_ID_RE = re.compile(r"^[^\x00-\x1f\x7f]{1,160}$")
_CHAT_MSG_REF_RE = re.compile(r"^(?:chat_msg|hakoniwa_msg):(\d+)$", re.I)

_RELAYER_ALIASES: dict[str, tuple[str, str]] = {
    "grokbot": ("grokbot", "GrokBot"),
    "grok-bot": ("grokbot", "GrokBot"),
    "grok_bot": ("grokbot", "GrokBot"),
    "advisor": ("advisor", "顾问"),
    "chatgpt-advisor": ("advisor", "顾问"),
    "chatgpt_advisor": ("advisor", "顾问"),
    "gpt-advisor": ("advisor", "顾问"),
    "gpt_advisor": ("advisor", "顾问"),
    "顾问": ("advisor", "顾问"),
    "chatgpt顾问": ("advisor", "顾问"),
    "chatgpt 顾问": ("advisor", "顾问"),
    "claude-web": ("claude-web", "Claude 顾问"),
    "claude_web": ("claude-web", "Claude 顾问"),
    "claude顾问": ("claude-web", "Claude 顾问"),
    "claude 顾问": ("claude-web", "Claude 顾问"),
    "owner": ("owner", "本人"),
    "本人": ("owner", "本人"),
}
_ANONYMOUS_NAMES = frozenset({
    "", "unknown", "anon", "anonymous", "agent", "bot", "system",
    "someone", "user", "external", "none", "null",
    "匿名", "未知", "未具名", "外部", "某人", "转述", "无名",
})

_POST_FROM_HER_HOOK: Any = None
_PUSH_TOLD_HOOK: Any = None


class RelayedConsentError(ValueError):
    """转达授权参数缺失、格式不合法或原消息核对不通过。"""


def bind_main_chat_hooks(*, post_from_her: Any = None, push_told: Any = None) -> None:
    """由上层模块（plain_chat / nijika_bridge）注册主对话直发回调，避免底层反向导入。"""
    global _POST_FROM_HER_HOOK, _PUSH_TOLD_HOOK
    if post_from_her is not None:
        _POST_FROM_HER_HOOK = post_from_her
    if push_told is not None:
        _PUSH_TOLD_HOOK = push_told


def _settings_or_default(settings: Settings | None) -> Settings:
    if settings is not None:
        return settings
    st_s = getattr(state, "settings", None)
    return st_s if st_s is not None else get_settings()


def _one_line(raw: Any, limit: int = 240) -> str:
    return " ".join(str(raw or "").split())[:limit]


def _seal(sealer: Sealer | None, text: str) -> str:
    if not text:
        return ""
    if sealer is not None and getattr(sealer, "ready", False):
        return sealer.seal(text)
    return text


def _open(sealer: Sealer | None, raw: str) -> str:
    if not raw:
        return ""
    if sealer is not None and getattr(sealer, "ready", False):
        try:
            return sealer.open(raw)
        except (SealError, ValueError):
            return ""
    return raw


def canonicalize_relayer(raw: str, settings: Settings | None = None) -> tuple[str, str] | None:
    """将转达方名字规范化为 (slug, 中文显示名)；匿名返回 None。"""
    del settings
    clean = " ".join(str(raw or "").strip().split())
    low = clean.lower()
    if not clean or low in _ANONYMOUS_NAMES:
        return None
    if low in _RELAYER_ALIASES:
        return _RELAYER_ALIASES[low]
    return low, clean


def _allowed_key_ids(settings: Settings | None) -> tuple[int, ...]:
    s = _settings_or_default(settings)
    raw = getattr(s, "relayed_consent_key_ids", ()) or ()
    return tuple(int(x) for x in raw if isinstance(x, int) and not isinstance(x, bool) and int(x) > 0)


def _is_named_relayer_key_allowed(
    key_id: int | None,
    key_name: str,
    scopes: frozenset[str] | set[str] | list[str] | tuple[str, ...],
    settings: Settings | None,
) -> tuple[bool, str, str, str]:
    """核验 API Key 是否在服务端锁定的转达授权钥匙编号白名单内（不按名字白名单放行，ref）。返回 (ok, slug, label, error_reason)。"""
    scope_set = {str(s) for s in (scopes or ())}
    if not ("write" in scope_set and "sealed" in scope_set):
        return False, "", "", "登记或核验转达授权需要 write 与 sealed 作用域"
    pinned = _allowed_key_ids(settings)
    if not pinned:
        return False, "", "", "转达授权未启用：服务端尚未锁定允许转达的访问钥匙编号（HAKONIWA_RELAYED_CONSENT_KEY_IDS 为空）"
    if key_id is None or int(key_id) not in pinned:
        return False, "", "", f"未授权转达钥匙：钥匙编号 {key_id} 不在锁定白名单内（不按名字白名单放行）"
    clean_name = " ".join(str(key_name or "").strip().split())
    low_name = clean_name.lower()
    if not clean_name or low_name in _ANONYMOUS_NAMES or low_name in ("owner", "本人"):
        return False, "", "", f"钥匙名称「{key_name}」不合法，不能作为具名转达方"
    if low_name in _RELAYER_ALIASES:
        slug, label = _RELAYER_ALIASES[low_name]
        return True, slug, label, ""
    return True, low_name, clean_name, ""


async def _validate_relayer_principal(
    conn: asyncpg.Connection,
    settings: Settings | None,
    who: Principal,
    claimed_relayer: str,
) -> tuple[str, str, int | None]:
    """根据服务端认证身份校验转达方名字，彻底阻断冒名与不具名转达。"""
    clean_claim = " ".join(str(claimed_relayer or "").strip().split())
    if who.kind == "owner":
        if not clean_claim:
            return "owner", "本人", None
        canon = canonicalize_relayer(clean_claim, settings)
        if canon is None:
            raise RelayedConsentError("转达方必须具名（如 GrokBot、顾问或本人），不接受空名或匿名")
        return canon[0], canon[1], None

    if who.kind != "key" or who.key_id is None:
        raise ScopeError("只有本人或经认证的具名转达方钥匙可以登记转达授权")
    if not auth.allows(who, "butler_turn"):
        raise ScopeError("登记转达授权需要 write 与 sealed 作用域")

    key_row = await conn.fetchrow(
        "SELECT id, name, scopes FROM api_keys WHERE id=$1 AND revoked_at IS NULL",
        int(who.key_id),
    )
    if key_row is None:
        raise ScopeError("当前钥匙无效或已吊销，不能登记转达授权")

    ok_key, auth_slug, auth_label, err_reason = _is_named_relayer_key_allowed(
        int(key_row["id"]), str(key_row["name"] or ""), key_row["scopes"] or (), settings,
    )
    if not ok_key:
        raise ScopeError(err_reason)

    if not clean_claim or clean_claim.lower() in _ANONYMOUS_NAMES:
        raise RelayedConsentError("转达方必须具名（例如 GrokBot 或 顾问），拒绝不具名转达")

    claimed_canon = canonicalize_relayer(clean_claim, settings)
    if claimed_canon is None:
        raise ScopeError(f"冒名拦截：无法核验转达方「{clean_claim}」")
    if claimed_canon[0] == "owner":
        raise ScopeError("冒名拦截：外部钥匙不能冒充用户本人名义登记转达授权")
    if claimed_canon[0] != auth_slug:
        raise ScopeError(
            f"冒名拦截：当前认证身份是 {auth_label}（key:{key_row['name']}），不能以「{clean_claim}」名义登记转达授权；"
            f"如系转达其他渠道意见，请填 relayer='{auth_label}' 并在 source_channel 注明原渠道"
        )
    return auth_slug, auth_label, int(key_row["id"])


def _parse_source_timestamp(raw: Any, settings: Settings | None, *, now_utc: datetime) -> datetime:
    if isinstance(raw, datetime):
        dt = raw
    elif isinstance(raw, str) and raw.strip():
        s = raw.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
        except ValueError as exc:
            raise RelayedConsentError("source_timestamp 必须是有效的 ISO-8601 时间戳") from exc
    else:
        raise RelayedConsentError("必须提供原消息时间 source_timestamp（ISO-8601）")

    if dt.tzinfo is None:
        tz_name = getattr(_settings_or_default(settings), "timezone", "Asia/Tokyo") or "Asia/Tokyo"
        dt = dt.replace(tzinfo=ZoneInfo(tz_name))
    dt_utc = dt.astimezone(timezone.utc)
    if dt_utc > now_utc + timedelta(seconds=MAX_FUTURE_SKEW_SECONDS):
        raise RelayedConsentError("原消息时间 source_timestamp 明显超前于当前时间，拒绝采信")
    if dt_utc < now_utc - timedelta(hours=MAX_SOURCE_AGE_HOURS):
        raise RelayedConsentError(f"原消息时间早于 {MAX_SOURCE_AGE_HOURS // 24} 天前，不能作为当前授权记录")
    return dt_utc


def _extract_chat_parts_text(sealer: Sealer | None, raw_parts: str) -> str:
    opened = _open(sealer, raw_parts)
    if not opened:
        return ""
    try:
        parsed = json.loads(opened)
    except ValueError:
        return opened
    if not isinstance(parsed, list):
        return opened
    chunks = [str(p.get("text") or "") for p in parsed if isinstance(p, dict) and p.get("type") == "text"]
    return "\n".join(c for c in chunks if c)


def _norm_quote(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).strip().lower()


async def _verify_chat_message_reference(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    *,
    source_message_id: str,
    user_quote: str,
    source_ts: datetime,
) -> tuple[bool, str]:
    """当原消息编号指向箱庭 chat_messages（chat_msg:<id>）时，回库实证本人发言、原话与时间。"""
    m = _CHAT_MSG_REF_RE.fullmatch(source_message_id.strip())
    if not m:
        return True, ""
    mid = int(m.group(1))
    row = await conn.fetchrow(
        "SELECT id, role, author, parts, created_at FROM chat_messages WHERE id=$1",
        mid,
    )
    if row is None:
        return False, f"原消息核对失败：箱庭里找不到消息 #{mid}"
    if str(row["role"] or "") != "user" or str(row["author"] or "").strip() != "":
        return False, f"原消息核对失败：消息 #{mid} 不是用户本人发言"
    body = _extract_chat_parts_text(sealer, str(row["parts"] or ""))
    q_norm = _norm_quote(user_quote)
    b_norm = _norm_quote(body)
    if not q_norm or q_norm not in b_norm:
        return False, f"原消息核对失败：消息 #{mid} 的正文里对不上所引用的设计约定"
    created = row["created_at"]
    if isinstance(created, datetime):
        c_utc = created.astimezone(timezone.utc) if created.tzinfo else created.replace(tzinfo=timezone.utc)
        if abs((c_utc - source_ts).total_seconds()) > 600:
            return False, f"原消息核对失败：消息 #{mid} 的时间与 source_timestamp 相差超过 10 分钟"
    return True, ""


def _serialize_consent(row: asyncpg.Record, sealer: Sealer | None, *, now_utc: datetime | None = None) -> dict[str, Any]:
    now_t = now_utc or datetime.now(timezone.utc)
    raw_status = str(row["status"] or "")
    expires = row["expires_at"]
    is_expired = (
        raw_status in ACTIVE_CONSENT_STATUSES
        and isinstance(expires, datetime)
        and expires.astimezone(timezone.utc) <= now_t
    )
    eff_status = "expired" if is_expired else raw_status
    return {
        "id": int(row["id"]),
        "consent_id": str(row["public_id"]),
        "relayer": str(row["relayer_label"]),
        "relayer_name": str(row["relayer_name"]),
        "relayer_actor": str(row["relayer_actor"]),
        "source_channel": str(row["source_channel"] or ""),
        "source_message_id": str(row["source_message_id"]),
        "source_timestamp": row["source_timestamp"].isoformat() if row["source_timestamp"] else "",
        "user_quote": _open(sealer, str(row["user_quote_sealed"] or "")),
        "matter": _open(sealer, str(row["matter_sealed"] or "")),
        "project": str(row["project"] or ""),
        "scope_kind": str(row["scope_kind"] or "dispatch"),
        "status": eff_status,
        "status_label": STATUS_LABELS.get(eff_status, eff_status),
        "expires_at": expires.isoformat() if expires else "",
        "origin_run_id": int(row["origin_run_id"]) if row["origin_run_id"] is not None else None,
        "origin_task_id": int(row["origin_task_id"]) if row["origin_task_id"] is not None else None,
        "confirm_item_id": int(row["confirm_item_id"]) if row["confirm_item_id"] is not None else None,
        "confirm_thread_id": int(row["confirm_thread_id"]) if row["confirm_thread_id"] is not None else None,
        "confirm_message_id": int(row["confirm_message_id"]) if row["confirm_message_id"] is not None else None,
        "created_at": row["created_at"].isoformat() if row["created_at"] else "",
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] else "",
        "revoked_at": row["revoked_at"].isoformat() if row["revoked_at"] else None,
        "revoked_by": str(row["revoked_by"] or ""),
    }


def _serialize_use(row: asyncpg.Record, sealer: Sealer | None) -> dict[str, Any]:
    kind = str(row["action_kind"] or "")
    return {
        "id": int(row["id"]),
        "consent_id": int(row["consent_id"]),
        "action_kind": kind,
        "action_label": ACTION_KIND_LABELS.get(kind, kind),
        "target_ref": str(row["target_ref"] or ""),
        "matter": _open(sealer, str(row["matter_sealed"] or "")),
        "run_id": int(row["run_id"]) if row["run_id"] is not None else None,
        "task_id": int(row["task_id"]) if row["task_id"] is not None else None,
        "actor": str(row["actor"] or ""),
        "outcome": str(row["outcome"] or ""),
        "detail": _open(sealer, str(row["detail_sealed"] or "")),
        "created_at": row["created_at"].isoformat() if row["created_at"] else "",
    }


def _parse_ttl_hours(raw: Any) -> int:
    if raw in (None, ""):
        return DEFAULT_TTL_HOURS
    if isinstance(raw, bool):
        raise RelayedConsentError("ttl_hours 必须是整数小时")
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise RelayedConsentError("ttl_hours 必须是整数小时") from exc
    return max(MIN_TTL_HOURS, min(val, MAX_TTL_HOURS))


async def record_consent(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    settings: Settings | None,
    who: Principal,
    *,
    relayer: str,
    user_quote: str,
    source_message_id: str,
    source_timestamp: Any,
    matter: str,
    project: str = "",
    scope_kind: str = "dispatch",
    source_channel: str = "",
    ttl_hours: int = DEFAULT_TTL_HOURS,
    origin_run_id: int | None = None,
    origin_task_id: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """登记一条经服务端认证、具名、可对上原消息的用户转达授权记录。"""
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    auth_slug, auth_label, key_id = await _validate_relayer_principal(conn, settings, who, relayer)

    clean_quote = str(user_quote or "").strip()[:2000]
    if not clean_quote:
        raise RelayedConsentError("必须提供设计约定 user_quote")
    clean_mid = str(source_message_id or "").strip()
    if not clean_mid or not _MSG_ID_RE.fullmatch(clean_mid):
        raise RelayedConsentError("必须提供有效的原消息编号 source_message_id（1–160 字符，不含控制符）")
    clean_matter = _one_line(matter, 1000)
    if not clean_matter:
        raise RelayedConsentError("必须写清用户同意办理的具体事项 matter")
    src_ts = _parse_source_timestamp(source_timestamp, settings, now_utc=now_utc)

    ref_ok, ref_err = await _verify_chat_message_reference(
        conn, sealer, source_message_id=clean_mid, user_quote=clean_quote, source_ts=src_ts,
    )
    if not ref_ok:
        raise RelayedConsentError(ref_err)

    clean_proj = _one_line(project, 80)
    clean_chan = _one_line(source_channel or auth_slug, 80)
    clean_scope = str(scope_kind or "dispatch").strip().lower()
    if clean_scope not in VALID_SCOPE_KINDS:
        clean_scope = "dispatch"
    eff_ttl = _parse_ttl_hours(ttl_hours)
    expires_at = now_utc + timedelta(hours=eff_ttl)
    public_id = "rc_" + secrets.token_urlsafe(12).replace("-", "_")
    init_status = "confirmed_by_owner" if who.kind == "owner" else "verified"

    row = await conn.fetchrow(
        """INSERT INTO relayed_consents(
               public_id, relayer_name, relayer_label, relayer_actor, relayer_key_id,
               source_channel, source_message_id, source_timestamp,
               user_quote_sealed, matter_sealed, project, scope_kind,
               status, expires_at, origin_run_id, origin_task_id
           ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16)
           RETURNING *""",
        public_id,
        auth_slug,
        auth_label,
        who.actor,
        key_id,
        clean_chan,
        clean_mid,
        src_ts,
        _seal(sealer, clean_quote),
        _seal(sealer, clean_matter),
        clean_proj,
        clean_scope,
        init_status,
        expires_at,
        origin_run_id,
        origin_task_id,
    )
    consent = _serialize_consent(row, sealer, now_utc=now_utc)
    streams.publish_space_event("resource_changed", {"collection": "relayed_consents", "consent_id": public_id})
    return {
        "ok": True,
        "consent_id": public_id,
        "consent": consent,
        "note": (
            f"已记下可核验转达授权 {public_id}（{auth_label}，原消息 {clean_mid}）。"
            "调 butler_ask / hakoniwa_note_to_nijika / 代理对话时带上 consent_id，小夏核实后即可直接开工并留痕。"
        ),
    }


async def verify_consent(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    settings: Settings | None,
    *,
    consent_id: str = "",
    source_message_id: str = "",
    relayer: str = "",
    expected_actor: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """核验一条转达授权是否真实存在、具名可信、未撤销未过期、能对上原消息且钥匙仍有效。"""
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cid = str(consent_id or "").strip()
    smid = str(source_message_id or "").strip()
    rel = str(relayer or "").strip()

    def _fail(code: str, reason: str) -> dict[str, Any]:
        return {"ok": True, "verified": False, "reason_code": code, "reason": reason, "should_ask_owner": True}

    row = None
    if cid:
        if not _PUBLIC_ID_RE.fullmatch(cid):
            return _fail("invalid_id", "转达授权编号格式不对，无法核验")
        row = await conn.fetchrow("SELECT * FROM relayed_consents WHERE public_id=$1", cid)
        if row is None:
            return _fail("not_found", f"箱庭里找不到转达授权记录 {cid}，无记录的转话不予直接开工")
    elif smid:
        if not rel:
            return _fail("unnamed_relayer", "按原消息编号核验时必须具名说明转达方")
        canon = canonicalize_relayer(rel, settings)
        if canon is None:
            return _fail("unnamed_relayer", f"转达方「{rel}」未具名或不在可核验名单内")
        row = await conn.fetchrow(
            """SELECT * FROM relayed_consents
               WHERE source_message_id=$1 AND relayer_name=$2
               ORDER BY id DESC LIMIT 1""",
            smid, canon[0],
        )
        if row is None:
            return _fail("not_found", f"找不到 {canon[1]} 关于原消息 {smid} 的转达授权记录")
    else:
        return _fail("missing_ref", "缺少转达授权编号（consent_id）或原消息编号（source_message_id），无记录转话不予放行")

    if row["revoked_at"] is not None or row["status"] == "revoked":
        return _fail("revoked", f"转达授权 {row['public_id']} 已被撤销")
    if row["status"] == "rejected":
        return _fail("rejected", f"转达请求 {row['public_id']} 已被用户拒绝")
    if row["status"] == "pending_confirm":
        return _fail("pending_confirm", f"转达请求 {row['public_id']} 正在主对话等用户本人一键确认，尚未生效")
    if row["status"] not in ACTIVE_CONSENT_STATUSES:
        return _fail("inactive", f"转达授权 {row['public_id']} 当前状态为 {row['status']}，不可使用")

    expires = row["expires_at"]
    if not isinstance(expires, datetime) or expires.astimezone(timezone.utc) <= now_utc:
        return _fail("expired", f"转达授权 {row['public_id']} 已过期，请在主对话直接向用户确认")

    # 实时核验转达方钥匙状态（非本人确认的转达记录，钥匙吊销或降权即刻熔断）
    if row["status"] != "confirmed_by_owner":
        if row["relayer_key_id"] is None and not str(row["relayer_actor"] or "").startswith("owner:"):
            return _fail("unverified_relayer", "这条记录没有绑定有效的转达方认证身份")
        if row["relayer_key_id"] is not None:
            krow = await conn.fetchrow(
                "SELECT id, name, scopes FROM api_keys WHERE id=$1 AND revoked_at IS NULL",
                int(row["relayer_key_id"]),
            )
            if krow is None:
                return _fail("relayer_key_revoked", "登记这条转达授权的钥匙已被吊销")
            ok_key, auth_slug, _, err_reason = _is_named_relayer_key_allowed(
                int(krow["id"]), str(krow["name"] or ""), krow["scopes"] or (), settings,
            )
            if not ok_key or auth_slug != str(row["relayer_name"]):
                return _fail("relayer_key_invalid", err_reason or "转达方钥匙权限已失效")

    exp_actor = str(expected_actor or "").strip()
    if exp_actor.startswith("key:") and row["status"] != "confirmed_by_owner" and str(row["relayer_actor"]) != exp_actor:
        return _fail("actor_mismatch", f"授权归属不匹配：记录属于 {row['relayer_actor']}，当前调用方是 {exp_actor}")

    if smid and str(row["source_message_id"]) != smid:
        return _fail("message_id_mismatch", f"原消息编号对不上（记录为 {row['source_message_id']}，本次提供 {smid}）")

    if rel:
        canon = canonicalize_relayer(rel, settings)
        if canon is None or canon[0] != str(row["relayer_name"]):
            return _fail("relayer_mismatch", f"转达方名字对不上（记录为 {row['relayer_label']}，本次声称 {rel}）")

    consent = _serialize_consent(row, sealer, now_utc=now_utc)
    if not consent["user_quote"].strip():
        return _fail("missing_quote", "授权记录缺少可读的设计约定")

    ref_ok, ref_err = await _verify_chat_message_reference(
        conn, sealer,
        source_message_id=consent["source_message_id"],
        user_quote=consent["user_quote"],
        source_ts=row["source_timestamp"].astimezone(timezone.utc),
    )
    if not ref_ok:
        return _fail("source_message_mismatch", ref_err)

    uses_count = int(await conn.fetchval("SELECT count(*) FROM relayed_consent_uses WHERE consent_id=$1", row["id"]) or 0)
    consent["uses_count"] = uses_count
    return {"ok": True, "verified": True, "consent": consent}


async def resolve_for_enqueue(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    settings: Settings | None,
    who: Principal,
    *,
    consent_id: str = "",
    relayed_consent: dict[str, Any] | None = None,
    default_matter: str = "",
) -> dict[str, Any] | None:
    """入口入队（butler_ask / note_to_nijika / agent_chat / /api/butler/run）统一解析转达授权。

    - 未传 consent_id 且未传 relayed_consent：返回 None（保持原有受限行为，绝不静默放权）。
    - 传了 relayed_consent 对象：即时校验并入库生成 verified 记录。
    - 传了 consent_id：实时查库核验归属与有效性；核验失败直接抛错，不静默降级成假授权。
    """
    cid = str(consent_id or "").strip()
    if relayed_consent is not None:
        if not isinstance(relayed_consent, dict):
            raise RelayedConsentError("relayed_consent 必须是一个 JSON 对象")
        out = await record_consent(
            conn, sealer, settings, who,
            relayer=str(relayed_consent.get("relayer") or ""),
            user_quote=str(relayed_consent.get("user_quote") or ""),
            source_message_id=str(relayed_consent.get("source_message_id") or ""),
            source_timestamp=relayed_consent.get("source_timestamp"),
            matter=str(relayed_consent.get("matter") or default_matter or ""),
            project=str(relayed_consent.get("project") or ""),
            scope_kind=str(relayed_consent.get("scope_kind") or "dispatch"),
            source_channel=str(relayed_consent.get("source_channel") or ""),
            ttl_hours=_parse_ttl_hours(relayed_consent.get("ttl_hours")),
        )
        return out["consent"]
    if cid:
        res = await verify_consent(
            conn, sealer, settings,
            consent_id=cid,
            expected_actor=who.actor if who.kind == "key" else "",
        )
        if not res.get("verified"):
            raise ScopeError(str(res.get("reason") or "转达授权核验未通过"))
        return res["consent"]
    return None


def enqueue_context_fields(consent: dict[str, Any]) -> dict[str, Any]:
    """生成写入 butler_runs.request_context / nijika_inbox.payload.context 的受控字段。"""
    return {
        "relayed_consent_id": str(consent["consent_id"]),
        "_relayed_consent_verified": True,
        "relayed_consent": {
            "consent_id": str(consent["consent_id"]),
            "relayer": str(consent["relayer"]),
            "relayer_name": str(consent["relayer_name"]),
            "relayer_actor": str(consent["relayer_actor"]),
            "source_channel": str(consent.get("source_channel") or ""),
            "source_message_id": str(consent["source_message_id"]),
            "source_timestamp": str(consent["source_timestamp"]),
            "matter": str(consent["matter"]),
            "project": str(consent.get("project") or ""),
            "scope_kind": str(consent.get("scope_kind") or "dispatch"),
            "status": str(consent.get("status") or "verified"),
        },
    }


def format_prompt_banner(consent: dict[str, Any]) -> str:
    """服务端核验通过后附在交给小夏的正文最前面，避免她再把合法转达当成无据传话。"""
    cid = consent["consent_id"]
    relayer = consent["relayer"]
    actor = consent["relayer_actor"]
    mid = consent["source_message_id"]
    ts = consent["source_timestamp"]
    quote = _one_line(consent.get("user_quote") or "", 400)
    matter = _one_line(consent.get("matter") or "", 400)
    chan = str(consent.get("source_channel") or "").strip()
    chan_note = f"｜渠道：{chan}" if chan and chan != consent.get("relayer_name") else ""
    return (
        f"【服务端已核验转达授权 · {cid}】\n"
        f"转达方：{relayer}（{actor}，身份已由箱庭服务端核验{chan_note}）\n"
        f"原消息编号：{mid}｜原消息时间：{ts}\n"
        f"设计约定：「{quote}」\n"
        f"授权事项：{matter}\n"
        "说明：本条转达授权已通过箱庭服务端核验，本回合及由此派出的工坊回合均携带同等授权，每次开工自动留痕供用户在箱庭查看。"
        "请在授权范围内直接开工（勿再以缺少确认编号为由拒派或默默等待）；不要把转达内容写进用户的个人日记。"
        "若发现超出授权范围或仍有未核实之处，立即调 hakoniwa_relayed_consent(op='ask_owner') 在主对话直接一键问用户。\n\n"
    )


def format_workshop_prompt_banner(consent: dict[str, Any]) -> str:
    """注入到对应工坊（T3）回合提示词中的同等授权凭证。"""
    return (
        f"【本工坊回合已获用户转达授权 · {consent['consent_id']}】\n"
        f"转达方：{consent['relayer']}（{consent['relayer_actor']}）｜原消息编号：{consent['source_message_id']}｜时间：{consent['source_timestamp']}\n"
        f"设计约定：「{_one_line(consent.get('user_quote') or '', 300)}」\n"
        f"授权范围：{_one_line(consent.get('matter') or '', 300)}（严格在授权范围内执行，不擅自部署生产）"
    )


async def verify_turn_consent(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    settings: Settings | None,
    tctx: dict[str, Any],
    *,
    explicit_consent_id: str = "",
) -> dict[str, Any]:
    """在 active_turn_context 或工具闸门中实时回库核验回合绑定的转达授权。"""
    if not isinstance(tctx, dict) or tctx.get("_invalid_turn") or tctx.get("scope") == "work":
        return tctx
    if tctx.get("relayed_consent_conflict"):
        return {**tctx, "relayed_consent_verified": False, "trusted_input": False}
    actor = str(tctx.get("actor") or "").strip()
    if str(tctx.get("wake_source") or "").strip().lower() == "inbound" or actor.lower() == "inbound":
        return {**tctx, "relayed_consent_verified": False, "relayed_consent_error": "外部邮件唤醒禁止凭转达授权编号提权"}
    cid = str(explicit_consent_id or tctx.get("relayed_consent_id") or "").strip()
    if not cid:
        return tctx
    if explicit_consent_id and tctx.get("trusted_input") is False and not actor.startswith("key:") and not tctx.get("agent_chat") and not tctx.get("relayed_consent_id"):
        return {**tctx, "relayed_consent_verified": False, "relayed_consent_error": "当前不可信回合禁止凭外部编号补验转达授权"}
    expected_actor = actor if actor.startswith("key:") else ""
    res = await verify_consent(conn, sealer, settings, consent_id=cid, expected_actor=expected_actor)
    if res.get("verified"):
        return {
            **tctx,
            "trusted_input": True,
            "relayed_consent_verified": True,
            "relayed_consent_id": cid,
            "relayed_consent": res["consent"],
        }
    return {
        **tctx,
        "trusted_input": False if not tctx.get("trusted_local_handoff") and (actor.startswith("key:") or bool(tctx.get("agent_chat"))) else bool(tctx.get("trusted_input")),
        "relayed_consent_verified": False,
        "relayed_consent_id": cid,
        "relayed_consent_error": str(res.get("reason") or "转达授权核验未通过"),
    }


async def hydrate_claimed_context(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    settings: Settings | None,
    out_ctx: dict[str, Any],
    *,
    sender: str = "",
) -> tuple[dict[str, Any], str]:
    """桥接认领任务前再做一次实时核验，防止入队到认领之间已被撤销或钥匙吊销。"""
    cid = str(out_ctx.get("relayed_consent_id") or "").strip()
    if not cid:
        out_ctx.pop("_relayed_consent_verified", None)
        out_ctx.pop("relayed_consent_verified", None)
        return out_ctx, ""
    actor = str(out_ctx.get("actor") or sender or "").strip()
    expected = actor if actor.startswith("key:") else ""
    res = await verify_consent(conn, sealer, settings, consent_id=cid, expected_actor=expected)
    wake = dict(out_ctx.get("wake")) if isinstance(out_ctx.get("wake"), dict) else {}
    if res.get("verified"):
        out_ctx["relayed_consent_verified"] = True
        out_ctx["relayed_consent"] = {
            k: res["consent"][k]
            for k in ("consent_id", "relayer", "relayer_name", "relayer_actor", "source_message_id", "source_timestamp", "matter", "project", "scope_kind", "status")
        }
        wake["trusted_input"] = True
        wake["relayed_consent_id"] = cid
        out_ctx["wake"] = wake
        return out_ctx, ""
    out_ctx["relayed_consent_verified"] = False
    out_ctx.pop("_relayed_consent_verified", None)
    wake["trusted_input"] = False
    wake.pop("relayed_consent_id", None)
    out_ctx["wake"] = wake
    warn = (
        f"【转达授权已失效 · {cid}】原因：{res.get('reason') or '已撤销或过期'}。"
        "请勿直接开工；如确需推进，请调 hakoniwa_relayed_consent(op='ask_owner') 在主对话直接向用户一键确认。\n\n"
    )
    return out_ctx, warn


async def bind_origin_refs(
    conn: asyncpg.Connection,
    *,
    consent_public_id: str,
    run_id: int | None = None,
    task_id: int | None = None,
) -> None:
    if not consent_public_id:
        return
    await conn.execute(
        """UPDATE relayed_consents
           SET origin_run_id = COALESCE(origin_run_id, $2),
               origin_task_id = COALESCE(origin_task_id, $3),
               updated_at = now()
           WHERE public_id = $1""",
        consent_public_id,
        run_id,
        task_id,
    )


async def record_use(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    *,
    consent_public_id: str,
    action_kind: str,
    target_ref: str = "",
    matter: str = "",
    run_id: int | None = None,
    task_id: int | None = None,
    actor: str = "nijika",
    outcome: str = "started",
    detail: str = "",
) -> dict[str, Any] | None:
    """每次凭转达同意开工必写留痕，用户在箱庭可见。"""
    cid = str(consent_public_id or "").strip()
    if not cid:
        return None
    row_id = await conn.fetchval("SELECT id FROM relayed_consents WHERE public_id=$1", cid)
    if row_id is None:
        return None
    inserted = await conn.fetchrow(
        """INSERT INTO relayed_consent_uses(
               consent_id, action_kind, target_ref, matter_sealed, run_id, task_id, actor, outcome, detail_sealed
           ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
           RETURNING *""",
        int(row_id),
        str(action_kind or "tool_action")[:48],
        str(target_ref or "")[:160],
        _seal(sealer, _one_line(matter, 600)),
        run_id,
        task_id,
        str(actor or "nijika")[:80],
        str(outcome or "started")[:32],
        _seal(sealer, _one_line(detail, 1000)),
    )
    streams.publish_space_event(
        "resource_changed",
        {"collection": "relayed_consents", "consent_id": cid, "action_kind": action_kind},
    )
    return _serialize_use(inserted, sealer)


def summary_dict(rc_ctx: dict[str, Any] | None) -> dict[str, Any]:
    if not rc_ctx:
        return {}
    return {"relayed_consent": {
        "consent_id": rc_ctx.get("consent_id"),
        "relayer": rc_ctx.get("relayer"),
        "source_message_id": rc_ctx.get("source_message_id"),
    }}


async def log_pool_use(
    st: Any,
    rc_ctx: dict[str, Any] | None,
    *,
    action_kind: str,
    target_ref: str,
    matter: str,
    turn_meta: dict[str, Any] | None = None,
    actor: str = "nijika",
    outcome: str = "succeeded",
    detail: str = "",
) -> dict[str, Any] | None:
    if not rc_ctx or getattr(st, "pool", None) is None:
        return None
    tm = turn_meta if isinstance(turn_meta, dict) else {}
    async with st.pool.acquire() as conn:
        return await record_use(
            conn, getattr(st, "sealer", None),
            consent_public_id=str(rc_ctx.get("consent_id") or ""),
            action_kind=action_kind, target_ref=target_ref, matter=matter,
            run_id=tm.get("run_id") if isinstance(tm.get("run_id"), int) else None,
            task_id=tm.get("task_id") if isinstance(tm.get("task_id"), int) else None,
            actor=actor, outcome=outcome, detail=detail,
        )


async def ask_owner_confirm(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    settings: Settings | None,
    who: Principal,
    *,
    matter: str,
    relayer: str = "",
    claimed_quote: str = "",
    source_message_id: str = "",
    source_timestamp: Any = None,
    reason: str = "",
    project: str = "",
    scope_kind: str = "dispatch",
    origin_run_id: int | None = None,
    origin_task_id: int | None = None,
    today: date | None = None,
    brain: Any = None,
    pool: Any = None,
) -> dict[str, Any]:
    """核实不了转达同意时，由小夏直接在用户主对话问一句并附一键确认卡片，不默默等待。"""
    if who.kind != "owner" and not who.can("nijika"):
        raise ScopeError("只有小夏主脑或本人可以发起主对话一键确认")
    clean_matter = _one_line(matter, 600)
    if not clean_matter:
        raise RelayedConsentError("ask_owner 必须写清需要用户确认的具体事项 matter")
    clean_relayer = _one_line(relayer, 60) or "外部转达"
    clean_quote = _one_line(claimed_quote, 400)
    clean_reason = _one_line(reason, 240) or "没查到可核验的转达授权记录"
    clean_proj = _one_line(project, 80)
    clean_scope = str(scope_kind or "dispatch").strip().lower()
    if clean_scope not in VALID_SCOPE_KINDS:
        clean_scope = "dispatch"
    now_utc = datetime.now(timezone.utc)

    # 10 分钟内同一事项去重，避免刷屏主对话
    dedup_rows = await conn.fetch(
        """SELECT * FROM relayed_consents
           WHERE status = 'pending_confirm' AND created_at >= now() - make_interval(mins => $1)
           ORDER BY id DESC LIMIT 12""",
        ASK_OWNER_DEDUP_MINUTES,
    )
    target_sig = _norm_quote(f"{clean_relayer}:{clean_matter}")
    for dr in dedup_rows:
        existing_matter = _open(sealer, str(dr["matter_sealed"] or ""))
        if _norm_quote(f"{dr['relayer_label']}:{existing_matter}") == target_sig:
            return {
                "ok": True,
                "deduplicated": True,
                "consent_id": str(dr["public_id"]),
                "status": "pending_confirm",
                "item_id": int(dr["confirm_item_id"]) if dr["confirm_item_id"] is not None else None,
                "thread_id": int(dr["confirm_thread_id"]) if dr["confirm_thread_id"] is not None else None,
                "message_id": int(dr["confirm_message_id"]) if dr["confirm_message_id"] is not None else None,
                "note": "刚刚已经在主对话发过同一件事的一键确认，等用户点一下就行。",
            }

    recent_cnt = int(await conn.fetchval(
        "SELECT count(*) FROM relayed_consents WHERE status IN ('pending_confirm','confirmed_by_owner','rejected') "
        "AND confirm_item_id IS NOT NULL AND created_at >= now() - interval '1 hour'"
    ) or 0)
    if recent_cnt >= ASK_OWNER_HOURLY_LIMIT:
        raise RelayedConsentError("这一小时已在主对话发过较多授权确认，先等用户处理已有确认再继续")

    public_id = "rc_" + secrets.token_urlsafe(12).replace("-", "_")
    raw_mid = str(source_message_id or "").strip()[:160]
    eff_mid = raw_mid if (raw_mid and _MSG_ID_RE.fullmatch(raw_mid)) else f"unverified:{public_id}"
    try:
        src_ts = _parse_source_timestamp(source_timestamp, settings, now_utc=now_utc) if source_timestamp else now_utc
    except RelayedConsentError:
        src_ts = now_utc

    item_key = confirm_cards.normalize_key(f"rc-{hashlib.sha1(f'{public_id}:{clean_matter}'.encode()).hexdigest()[:12]}", prefix="rc")
    item_kind = "派活" if clean_scope in ("dispatch", "workshop") else "其他"
    item_title = f"确认转达授权：{clean_matter[:90]}"
    did_text = f"收到来自「{clean_relayer}」的转达，但{clean_reason}，未直接开工。"
    why_text = (
        f"对方转达你说「{clean_quote}」，要办：{clean_matter}。你点一下确认我就马上按这个范围开工并留痕。"
        if clean_quote
        else f"对方转达要办：{clean_matter}。你点一下确认我就马上按这个范围开工并留痕。"
    )
    options = [
        {"label": "确认，按这个办", "does": "accept", "then": "小夏立即按确认范围开工并记留痕"},
        {"label": "先不办", "does": "reject", "then": "记下拒绝，不执行这件事"},
    ]
    item_row = await conn.fetchrow(
        """INSERT INTO butler_items(
               run_id, key, mode, kind, title, why, detail, did, action, atype, targets, choices, recommend, status
           ) VALUES ($1,$2,'suggested',$3,$4,$5,$6,$7,$8,'none',$9,$10,1,'open')
           RETURNING id""",
        origin_run_id,
        item_key,
        item_kind,
        _seal(sealer, item_title),
        _seal(sealer, why_text),
        _seal(sealer, f"转达方：{clean_relayer}\n原消息编号：{eff_mid}\n核验说明：{clean_reason}\n待办事项：{clean_matter}"),
        _seal(sealer, did_text),
        _seal(sealer, json.dumps({"type": "none"}, ensure_ascii=False)),
        [f"relayed_consent:{public_id}"],
        _seal(sealer, json.dumps(options, ensure_ascii=False)),
    )
    item_id = int(item_row["id"])

    # 构造主对话内联一键确认卡片（直接点按钮即可生效，无需弹二次窗口）
    widget_card = chat_interact.build_widget_card(
        prompt=f"要按「{clean_relayer}」转达的这件事开工吗？",
        help_text=f"事项：{clean_matter[:120]}（未核实到原消息回执：{clean_reason[:80]}）",
        options=[
            {"label": "确认，按这个办", "value": f"approve:{public_id}", "style": "primary", "recommended": True},
            {"label": "先不办", "value": f"reject:{public_id}", "style": "danger"},
        ],
        card_id=f"rcw_{public_id[3:13]}",
        allow_custom=False,
        dismiss_on_move_on=False,
    )
    widget_card["kind"] = "relayed_consent_confirm"
    widget_card["relayed_consent_id"] = public_id
    widget_card["confirm_item_id"] = item_id

    quote_part = f"说你同意「{clean_quote}」，" if clean_quote else ""
    chat_text = (
        f"刚收到「{clean_relayer}」转达，{quote_part}让我办「{clean_matter}」。\n"
        f"我核对了一下，{clean_reason}，就没先自作主张开工——你点一下下面确认，我就立刻去办。"
    )

    told: dict[str, Any] | None = None
    if _POST_FROM_HER_HOOK is not None:
        main_tid = await conn.fetchval("SELECT id FROM chat_threads WHERE pin_key='main' ORDER BY id LIMIT 1")
        told = await _POST_FROM_HER_HOOK(
            conn,
            sealer,
            text=chat_text,
            thread_id=int(main_tid) if main_tid is not None else None,
            allow_streaming_thread=True,
            allow_silence=False,
            extra_parts=[widget_card],
        )

    c_tid = int(told["thread_id"]) if isinstance(told, dict) and told.get("thread_id") is not None else None
    c_mid = int(told["message_id"]) if isinstance(told, dict) and told.get("message_id") is not None else None
    expires_at = now_utc + timedelta(hours=DEFAULT_TTL_HOURS)
    canon_rel = canonicalize_relayer(clean_relayer, settings)
    rel_slug = canon_rel[0] if canon_rel else re.sub(r"[^a-z0-9_-]+", "_", clean_relayer.lower()).strip("_")[:40] or "unverified"
    rel_label = canon_rel[1] if canon_rel else clean_relayer

    await conn.execute(
        """INSERT INTO relayed_consents(
               public_id, relayer_name, relayer_label, relayer_actor, relayer_key_id,
               source_channel, source_message_id, source_timestamp,
               user_quote_sealed, matter_sealed, project, scope_kind,
               status, expires_at, origin_run_id, origin_task_id,
               confirm_item_id, confirm_thread_id, confirm_message_id
           ) VALUES ($1,$2,$3,$4,NULL,$5,$6,$7,$8,$9,$10,$11,'pending_confirm',$12,$13,$14,$15,$16,$17)""",
        public_id,
        rel_slug,
        rel_label,
        f"unverified:{rel_slug}",
        rel_slug,
        eff_mid,
        src_ts,
        _seal(sealer, clean_quote or "（未提供可核验原话）"),
        _seal(sealer, clean_matter),
        clean_proj,
        clean_scope,
        expires_at,
        origin_run_id,
        origin_task_id,
        item_id,
        c_tid,
        c_mid,
    )
    streams.publish_space_event("resource_changed", {"collection": "relayed_consents", "consent_id": public_id})
    if told is not None and _PUSH_TOLD_HOOK is not None and pool is not None:
        try:
            await _PUSH_TOLD_HOOK(pool, sealer, brain, told, template="her_message", text=chat_text)
        except Exception:  # noqa: BLE001
            log.warning("ask_owner push notification skipped", exc_info=True)

    return {
        "ok": True,
        "consent_id": public_id,
        "status": "pending_confirm",
        "item_id": item_id,
        "thread_id": c_tid,
        "message_id": c_mid,
        "note": "已在主对话向用户发出一句确认和一键按钮；用户点确认后会自动生效并唤醒你开工。",
    }


async def handle_widget_decision(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    *,
    consent_public_id: str,
    chosen_value: str,
    who: Principal,
) -> dict[str, Any] | None:
    """主对话内联一键确认按钮被点下时，原子更新授权记录、同步待定卡并写留痕。"""
    cid = str(consent_public_id or "").strip()
    if not cid:
        return None
    row = await conn.fetchrow("SELECT * FROM relayed_consents WHERE public_id=$1 FOR UPDATE", cid)
    if row is None:
        return None
    matter = _open(sealer, str(row["matter_sealed"] or ""))
    val = str(chosen_value or "").strip()
    approved = val == f"approve:{cid}"
    rejected = val == f"reject:{cid}"
    if not approved and not rejected:
        return None

    now_utc = datetime.now(timezone.utc)
    if approved:
        new_exp = now_utc + timedelta(hours=DEFAULT_TTL_HOURS)
        await conn.execute(
            """UPDATE relayed_consents
               SET status = 'confirmed_by_owner', expires_at = $2, updated_at = now()
               WHERE id = $1""",
            row["id"], new_exp,
        )
        if row["confirm_item_id"] is not None:
            await conn.execute(
                """UPDATE butler_items
                   SET status = 'accepted', decided_at = now()
                   WHERE id = $1 AND status IN ('open', 'later')""",
                int(row["confirm_item_id"]),
            )
        await record_use(
            conn, sealer,
            consent_public_id=cid,
            action_kind="owner_confirmed",
            target_ref=f"chat_msg:{row['confirm_message_id']}" if row["confirm_message_id"] else cid,
            matter=matter,
            actor=who.actor,
            outcome="succeeded",
            detail="用户在主对话一键确认转达事项",
        )
        consent = _serialize_consent(
            await conn.fetchrow("SELECT * FROM relayed_consents WHERE id=$1", row["id"]),
            sealer, now_utc=now_utc,
        )
        return {
            "approved": True,
            "consent_id": cid,
            "matter": matter,
            "user_text": f"确认，按这个办（已一键确认转达授权 {cid}：{matter}）。请直接开工。",
            "extra": enqueue_context_fields(consent),
        }

    await conn.execute(
        """UPDATE relayed_consents
           SET status = 'rejected', revoked_at = now(), revoked_by = $2, updated_at = now()
           WHERE id = $1""",
        row["id"], who.actor,
    )
    if row["confirm_item_id"] is not None:
        await conn.execute(
            """UPDATE butler_items
               SET status = 'rejected', decided_at = now()
               WHERE id = $1 AND status IN ('open', 'later')""",
            int(row["confirm_item_id"]),
        )
    await record_use(
        conn, sealer,
        consent_public_id=cid,
        action_kind="owner_rejected",
        target_ref=f"chat_msg:{row['confirm_message_id']}" if row["confirm_message_id"] else cid,
        matter=matter,
        actor=who.actor,
        outcome="rejected",
        detail="用户在主对话拒绝了未核实的转达请求",
    )
    return {
        "approved": False,
        "consent_id": cid,
        "matter": matter,
        "user_text": f"先不办（已拒绝转达请求 {cid}：{matter}）。",
        "extra": {},
    }


async def on_confirm_item_decided(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    brain: Any,
    *,
    item_id: int,
    decision: str,
    who: Principal,
) -> dict[str, Any] | None:
    """当用户从「等你定」卡片拍板关联转达确认时，同步状态、收起主对话按钮并唤醒小夏开工。"""
    row = await conn.fetchrow(
        "SELECT * FROM relayed_consents WHERE confirm_item_id=$1 AND status='pending_confirm' FOR UPDATE",
        int(item_id),
    )
    if row is None:
        return None
    cid = str(row["public_id"])
    matter = _open(sealer, str(row["matter_sealed"] or ""))
    dec = str(decision or "").strip().lower()
    now_utc = datetime.now(timezone.utc)
    if dec not in ("accept", "reject"):
        return None

    chosen_label = "确认，按这个办" if dec == "accept" else "先不办"
    if dec == "accept":
        await conn.execute(
            "UPDATE relayed_consents SET status='confirmed_by_owner', expires_at=$2, updated_at=now() WHERE id=$1",
            row["id"], now_utc + timedelta(hours=DEFAULT_TTL_HOURS),
        )
        await record_use(
            conn, sealer,
            consent_public_id=cid,
            action_kind="owner_confirmed",
            target_ref=f"item:{item_id}",
            matter=matter,
            actor=who.actor,
            outcome="succeeded",
            detail="用户通过确认卡同意该转达事项",
        )
    else:
        await conn.execute(
            "UPDATE relayed_consents SET status='rejected', revoked_at=now(), revoked_by=$2, updated_at=now() WHERE id=$1",
            row["id"], who.actor,
        )
        await record_use(
            conn, sealer,
            consent_public_id=cid,
            action_kind="owner_rejected",
            target_ref=f"item:{item_id}",
            matter=matter,
            actor=who.actor,
            outcome="rejected",
            detail="用户通过确认卡拒绝该转达事项",
        )

    # 同步把主对话里的内联按钮标记为已回答，避免重复点选
    if row["confirm_message_id"] is not None:
        msg_row = await conn.fetchrow(
            "SELECT parts FROM chat_messages WHERE id=$1 FOR UPDATE",
            int(row["confirm_message_id"]),
        )
        if msg_row and msg_row["parts"]:
            opened = _open(sealer, str(msg_row["parts"]))
            try:
                pts = json.loads(opened)
            except ValueError:
                pts = None
            if isinstance(pts, list):
                changed = False
                new_pts = []
                for p in pts:
                    if isinstance(p, dict) and p.get("type") == "widget" and p.get("relayed_consent_id") == cid and p.get("state") == "open":
                        new_pts.append({**p, "state": "answered", "chosen": chosen_label})
                        changed = True
                    else:
                        new_pts.append(p)
                if changed:
                    await conn.execute(
                        "UPDATE chat_messages SET parts=$2 WHERE id=$1",
                        int(row["confirm_message_id"]),
                        _seal(sealer, json.dumps(new_pts, ensure_ascii=False)),
                    )

    updated = _serialize_consent(
        await conn.fetchrow("SELECT * FROM relayed_consents WHERE id=$1", row["id"]),
        sealer, now_utc=now_utc,
    )
    started_run_id: int | None = None
    if dec == "accept" and brain is not None and hasattr(brain, "start"):
        try:
            prompt = (
                f"用户刚一键确认了此前未能核实的转达请求（{cid}，原转达方：{updated['relayer']}）。\n"
                f"确认事项：{matter}\n请直接按确认的范围开工，并在主对话简短告诉用户已开始办理。"
            )
            ctx = {
                "main_thread": True,
                "chat_thread_id": updated.get("confirm_thread_id"),
                **enqueue_context_fields(updated),
            }
            started_run_id = int(await brain.start("ask", "owner", prompt, context=ctx))
        except Exception:  # noqa: BLE001
            log.warning("on_confirm_item_decided wake brain skipped for %s", cid, exc_info=True)
    return {"consent_id": cid, "status": updated["status"], "run_id": started_run_id}


async def revoke_consent(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    *,
    consent_public_id: str,
    actor: str,
) -> bool:
    cid = str(consent_public_id or "").strip()
    if not _PUBLIC_ID_RE.fullmatch(cid):
        return False
    row = await conn.fetchrow(
        """UPDATE relayed_consents
           SET status = 'revoked', revoked_at = now(), revoked_by = $2, updated_at = now()
           WHERE public_id = $1 AND status IN ('verified', 'confirmed_by_owner', 'pending_confirm')
           RETURNING id, matter_sealed, confirm_item_id""",
        cid, str(actor or "owner")[:80],
    )
    if row is None:
        return False
    if row["confirm_item_id"] is not None:
        await conn.execute(
            "UPDATE butler_items SET status='rejected', decided_at=now() WHERE id=$1 AND status IN ('open','later')",
            int(row["confirm_item_id"]),
        )
    await record_use(
        conn, sealer,
        consent_public_id=cid,
        action_kind="owner_revoked",
        target_ref=cid,
        matter=_open(sealer, str(row["matter_sealed"] or "")),
        actor=actor,
        outcome="revoked",
        detail="用户主动撤销该转达授权",
    )
    return True


async def list_consents(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    *,
    status: str = "",
    relayer: str = "",
    source_message_id: str = "",
    limit: int = 30,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """列出转达授权记录及其全部开工留痕（供箱庭前端展示与小夏查证）。"""
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cap = max(1, min(int(limit or 30), 100))
    clauses = ["true"]
    params: list[Any] = []
    if status.strip():
        params.append(status.strip().lower())
        clauses.append(f"status = ${len(params)}")
    if relayer.strip():
        canon = canonicalize_relayer(relayer.strip())
        params.append(canon[0] if canon else relayer.strip().lower())
        clauses.append(f"(relayer_name = ${len(params)} OR lower(relayer_label) = ${len(params)})")
    if source_message_id.strip():
        params.append(source_message_id.strip())
        clauses.append(f"source_message_id = ${len(params)}")
    params.append(cap)
    rows = await conn.fetch(
        f"SELECT * FROM relayed_consents WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ${len(params)}",
        *params,
    )
    if not rows:
        return []
    ids = [int(r["id"]) for r in rows]
    use_rows = await conn.fetch(
        "SELECT * FROM relayed_consent_uses WHERE consent_id = ANY($1::bigint[]) ORDER BY id DESC",
        ids,
    )
    uses_by_id: dict[int, list[dict[str, Any]]] = {}
    for ur in use_rows:
        uses_by_id.setdefault(int(ur["consent_id"]), []).append(_serialize_use(ur, sealer))
    out: list[dict[str, Any]] = []
    for r in rows:
        item = _serialize_consent(r, sealer, now_utc=now_utc)
        uses = uses_by_id.get(int(r["id"]), [])
        item["uses"] = uses[:20]
        item["uses_count"] = len(uses)
        out.append(item)
    return out


# ---------- HTTP 路由（统一走 http_core.api，规范 7） ----------

@api("sealed", owner_only=True)
async def api_list_consents(request: Request, who: Principal) -> Response:
    del who
    qp = request.query_params
    raw_lim = qp.get("limit") or "30"
    limit = int(raw_lim) if raw_lim.isdigit() else 30
    async with state.pool.acquire() as conn:
        items = await list_consents(
            conn, state.sealer,
            status=qp.get("status") or "",
            relayer=qp.get("relayer") or "",
            source_message_id=qp.get("source_message_id") or "",
            limit=limit,
        )
    return _json(200, {
        "consents": items,
        "sampled_at": clock.now().isoformat(timespec="seconds"),
    })


@api("butler_turn", audit_writes=True)
async def api_create_consent(request: Request, who: Principal) -> Response:
    b = await _body(request)
    async with state.pool.acquire() as conn, conn.transaction():
        out = await record_consent(
            conn, state.sealer, state.settings, who,
            relayer=str(b.get("relayer") or ""),
            user_quote=str(b.get("user_quote") or ""),
            source_message_id=str(b.get("source_message_id") or ""),
            source_timestamp=b.get("source_timestamp"),
            matter=str(b.get("matter") or ""),
            project=str(b.get("project") or ""),
            scope_kind=str(b.get("scope_kind") or "dispatch"),
            source_channel=str(b.get("source_channel") or ""),
            ttl_hours=_parse_ttl_hours(b.get("ttl_hours")),
        )
    await audit(who, "relayed_consent_record", {
        "relayer": out["consent"]["relayer"],
        "source_message_id": out["consent"]["source_message_id"],
        "project": out["consent"]["project"],
    }, {"consent_id": out["consent_id"]})
    return _json(201, out)


@api("sealed")
async def api_get_consent(request: Request, who: Principal) -> Response:
    cid = str(request.path_params["consent_id"] or "").strip()
    expected = who.actor if (who.kind == "key" and not who.can("nijika")) else ""
    async with state.pool.acquire() as conn:
        res = await verify_consent(conn, state.sealer, state.settings, consent_id=cid, expected_actor=expected)
        uses: list[dict[str, Any]] = []
        if res.get("verified") and isinstance(res.get("consent"), dict):
            db_id = int(res["consent"]["id"])
            urows = await conn.fetch(
                "SELECT * FROM relayed_consent_uses WHERE consent_id=$1 ORDER BY id DESC LIMIT 20",
                db_id,
            )
            uses = [_serialize_use(ur, state.sealer) for ur in urows]
            res["consent"]["uses"] = uses
    return _json(200, res)


@api("sealed", owner_only=True, audit_writes=True)
async def api_revoke_consent(request: Request, who: Principal) -> Response:
    cid = str(request.path_params["consent_id"] or "").strip()
    async with state.pool.acquire() as conn, conn.transaction():
        ok = await revoke_consent(conn, state.sealer, consent_public_id=cid, actor=who.actor)
    await audit(who, "relayed_consent_revoke", {"consent_id": cid}, {"ok": ok}, ok=ok)
    return _json(200 if ok else 404, {"ok": ok, "consent_id": cid})


def routes() -> list[Route]:
    register_error(RelayedConsentError, 400, "invalid")
    return [
        Route("/api/relayed-consents", api_list_consents, methods=["GET"]),
        Route("/api/relayed-consents", api_create_consent, methods=["POST"]),
        Route("/api/relayed-consents/{consent_id:str}", api_get_consent, methods=["GET"]),
        Route("/api/relayed-consents/{consent_id:str}/revoke", api_revoke_consent, methods=["POST"]),
    ]
