"""活态书桌（Living Desk）编排内核、跨源策展卷宗（Dossiers）、心愿雷达（Wishes）与视觉演出卡带（Stage Cartridges）。

职责：
1. `DeskManifest` 读写与 `Sealer` 端到端加解密、30 版历史栈丝滑回退（`rollback_desk`）；
2. 内置高品味熟食台面合成（`synthesize_default_manifest`）：当 `desk_state` 为空时，从真实卷宗、待拍板事项、信件草稿、工坊交付单、心愿单与静音护盾优雅合成首屏，绝不报错或白屏；
3. `dossiers` 与 `wishes` 全生命周期 CRUD；
4. `stage_cartridges` 挂载切换、用户锁死保护（`is_locked`）、1 秒回退上一套与 CSS 变量白名单校验；
5. 每次台面或卡带变更自动经 `streams.publish_space_event` 广播 `desk_patch` / `cartridge_patch` SSE 事件；
6. 所有面向用户的文案强制通过 `plain.py` + 架构黑话门禁校验。
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import json
import re
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import asyncpg
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route

from .auth import NIJIKA_SCOPE_HINT, Principal, can_nijika
from . import atelier, calendar_hub, domains, gcal, heart, ics_recurrence, jimoty, mail_projection, t3_dispatch, viewer, words, chat_interact, workshop_state
from . import card_actions as actions, confirm_cards as butler_items
from .brain import plain
from .seal import Sealer, SealError
from . import streams
from .sanctuary import SAMPLE_SLUGS
from . import event_coalescer
from . import life_sense
from . import presence
from . import nijika_drawings
from . import desk_due, desk_marks, desk_workshop_target
from . import space_wallpaper
from . import http_core as _hc

MAX_CURATED_CARDS = 3
MAX_HISTORY_VERSIONS = 30
SPACE_STREAM_PING = 15.0   # 新空间实时流多久没动静发一行保活（测试里调小）
DAY_START = time(0, 0)     # 全系统统一自然日 00:00 切日
DUE_WITHIN_DAYS = desk_due.DUE_WITHIN_DAYS

DESK_MODES = ("morning", "deep_work", "observatory", "evening", "weekend", "auto")
_DESK_MODE_ALIASES = {
    "deep_focus": "deep_work",
    "focus": "deep_work",
    "afternoon": "deep_work",
    "sanctuary": "observatory",
    "night_care": "evening",
    "night": "evening",
    "wind_down": "evening",
}


def resolve_desk_mode(mode: str, now_dt: datetime | None = None) -> str:
    """将编排传入的 mode 归一为合法 DESK_MODES；遇到 'auto'/'flow' 或未知值时若有当前时刻则按时段自动选档。"""
    raw = (mode or "").strip().lower()
    if raw in _DESK_MODE_ALIASES:
        return _DESK_MODE_ALIASES[raw]
    if raw in DESK_MODES and raw != "auto":
        return raw
    if now_dt is not None:
        h = now_dt.hour
        if 5 <= h < 12:
            return "morning"
        if 12 <= h < 18:
            return "deep_work"
        return "evening"
    return "auto" if raw == "auto" else "morning"
DOSSIER_STATUSES = ("active", "waiting", "snoozed", "resolved", "archived")
WISH_KINDS = ("wish", "radar", "trip", "release", "gift", "gear")
WISH_STATUSES = ("watching", "hit", "fulfilled", "paused", "archived")

_CSS_FORBIDDEN_RE = re.compile(r"(?:url\s*\(|expression\s*\(|javascript\s*:|@import|<script|</script|[;{}<>\\])", re.I)
_CSS_VAR_NAME_RE = re.compile(r"^--space-[a-z0-9-]{1,40}$")
_SAFE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")

BUILTIN_CARTRIDGES: tuple[dict[str, Any], ...] = (
    {
        "slug": "sunlit", "name": "晴窗琉璃", "subtitle": "暖米白纸感与晴窗晨光，适合白昼清朗推进", "author": "builtin",
        "tokens": {"theme": "light", "layout_grid": "editorial-airy", "paper_grain": 0.06, "accent_mood": "shimokitazawa-gold"},
        "css_vars": {"--space-bg": "#fbfaf6", "--space-surface": "rgba(255,253,248,0.82)", "--space-ink": "#1f2328", "--space-accent": "#e6a817", "--space-secondary": "#3a7ca5"},
        "is_active": True, "is_locked": False, "previous_slug": "sunlit", "reason_note": "清晨默认晴窗母版",
    },
    {
        "slug": "midnight", "name": "雨夜暗房", "subtitle": "暖调深炭与琥珀台灯，深夜写代码与听歌不刺眼", "author": "builtin",
        "tokens": {"theme": "dark", "layout_grid": "studio-focus", "paper_grain": 0.04, "accent_mood": "amber-lamp"},
        "css_vars": {"--space-bg": "#141619", "--space-surface": "rgba(28,31,36,0.86)", "--space-ink": "#f2efe9", "--space-accent": "#f0b429", "--space-secondary": "#6cb2eb"},
        "is_active": False, "is_locked": False, "previous_slug": "sunlit", "reason_note": "深夜护眼暗房母版",
    },
    {
        "slug": "zine", "name": "画报折页", "subtitle": "独立杂志衬线标题与大留白折页，适合周末慢读与复盘", "author": "builtin",
        "tokens": {"theme": "light", "layout_grid": "magazine-spread", "paper_grain": 0.10, "accent_mood": "editorial-vermilion"},
        "css_vars": {"--space-bg": "#f6f2e9", "--space-surface": "rgba(252,249,242,0.92)", "--space-ink": "#1b1917", "--space-accent": "#d9534f", "--space-secondary": "#2b6cb0"},
        "is_active": False, "is_locked": False, "previous_slug": "sunlit", "reason_note": "周末画报慢读母版",
    },
)


def sanitize_plain_text(text: str, *, max_len: int = 280) -> str:
    """仅做空白规整与温和截断，不再用正则静默挖空 snake_case、路径、日期或编号。"""
    s = re.sub(r"\s{2,}", " ", str(text or "")).strip()
    if len(s) > max_len:
        s = s[: max_len - 1].rstrip() + "…"
    return s


def _normalize_slug(raw: str, fallback_prefix: str = "item") -> str:
    s = re.sub(r"[^a-z0-9_-]+", "-", (raw or "").strip().lower()).strip("-_")
    if not s:
        digest = abs(hash((raw, datetime.now(timezone.utc).isoformat()))) % 1000000
        s = f"{fallback_prefix}-{digest}"
    return s[:63]


def _json_list(val: Any) -> list[Any]:
    if isinstance(val, list):
        return val
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            return parsed if isinstance(parsed, list) else []
        except ValueError:
            return []
    return []


def _json_dict(val: Any) -> dict[str, Any]:
    if isinstance(val, dict):
        return val
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def _clean_evidence_refs(refs: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in _json_list(refs)[:8]:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "note").strip()[:32]
        rid = str(item.get("id") if item.get("id") is not None else "").strip()[:80]
        label = sanitize_plain_text(str(item.get("label") or item.get("title") or kind), max_len=60) or "关联原件"
        cleaned: dict[str, Any] = {"kind": kind, "id": rid, "label": label}
        raw_url = str(item.get("url") or "").strip()
        if raw_url.startswith(("http://", "https://")):
            cleaned["url"] = raw_url[:500]
        if item.get("current_price") is not None and not isinstance(item.get("current_price"), bool):
            try:
                cp = float(item["current_price"])
                if cp > 0:
                    cleaned["current_price"] = round(cp, 2)
            except (TypeError, ValueError):
                pass
        raw_cur = str(item.get("currency") or "").strip().upper()
        if raw_cur:
            cleaned["currency"] = raw_cur[:8]
        out.append(cleaned)
    return out


async def _table_exists(conn: asyncpg.Connection, table_name: str) -> bool:
    return bool(await conn.fetchval("SELECT to_regclass($1) IS NOT NULL", f"public.{table_name}"))


# ---------- 视觉卡带（Stage Cartridges） ----------


def _validate_css_vars(css_vars: dict[str, Any] | None) -> dict[str, str]:
    cleaned: dict[str, str] = {}
    for k, v in (css_vars or {}).items():
        key = str(k or "").strip()
        val = str(v or "").strip()
        if not _CSS_VAR_NAME_RE.match(key):
            raise ValueError(f"视觉卡带变量名不合法：{key}（仅允许 --space-* 命名空间）")
        if not val or len(val) > 80 or _CSS_FORBIDDEN_RE.search(val):
            raise ValueError(f"视觉卡带变量值包含不安全内容：{key}")
        cleaned[key] = val
    return cleaned


def _validate_tokens(tokens: dict[str, Any] | None) -> dict[str, Any]:
    allowed_keys = {"theme", "layout_grid", "paper_grain", "accent_mood", "font_pair", "density"}
    cleaned: dict[str, Any] = {}
    for k, v in (tokens or {}).items():
        if k not in allowed_keys:
            continue
        if isinstance(v, (int, float, bool)):
            cleaned[k] = v
        elif isinstance(v, str) and len(v) <= 48 and not _CSS_FORBIDDEN_RE.search(v):
            cleaned[k] = v.strip()
    return cleaned


async def ensure_builtin_cartridges(conn: asyncpg.Connection) -> None:
    """确保三套内置母版存在且至少有一套处于激活状态。"""
    count = await conn.fetchval("SELECT count(*) FROM stage_cartridges")
    if int(count or 0) == 0:
        for c in BUILTIN_CARTRIDGES:
            await conn.execute(
                """INSERT INTO stage_cartridges
                   (slug, name, subtitle, author, tokens, css_vars, is_active, is_locked, previous_slug, reason_note)
                   VALUES ($1, $2, $3, $4, $5::jsonb, $6::jsonb, $7, $8, $9, $10)
                   ON CONFLICT (slug) DO NOTHING""",
                c["slug"],
                c["name"],
                c["subtitle"],
                c["author"],
                c["tokens"],
                c["css_vars"],
                c["is_active"],
                c["is_locked"],
                c["previous_slug"],
                c["reason_note"],
            )
    active_slug = await conn.fetchval("SELECT slug FROM stage_cartridges WHERE is_active = true LIMIT 1")
    if not active_slug:
        await conn.execute("UPDATE stage_cartridges SET is_active = (slug = 'sunlit') WHERE slug IN ('sunlit', 'midnight', 'zine')")


def _format_cartridge_row(r: asyncpg.Record) -> dict[str, Any]:
    return {
        "id": r["slug"],
        "slug": r["slug"],
        "name": r["name"],
        "title": r["name"],
        "subtitle": r["subtitle"],
        "author": r["author"],
        "tokens": _json_dict(r["tokens"]),
        "css_vars": _json_dict(r["css_vars"]),
        "is_active": bool(r["is_active"]),
        "locked": bool(r["is_locked"]),
        "is_locked": bool(r["is_locked"]),
        "previous_slug": r["previous_slug"] or "sunlit",
        "reason_note": r["reason_note"] or "",
        "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
    }


async def list_cartridges(conn: asyncpg.Connection) -> list[dict[str, Any]]:
    """纯只读获取视觉演出卡带列表；空表或无激活项时直接内存回退内置母版，绝不在 GET 热路径顺手写库。"""
    rows = await conn.fetch(
        """SELECT * FROM stage_cartridges
           ORDER BY CASE slug WHEN 'sunlit' THEN 1 WHEN 'midnight' THEN 2 WHEN 'zine' THEN 3 ELSE 9 END, slug ASC"""
    )
    if not rows:
        return [
            {
                "id": c["slug"],
                "slug": c["slug"],
                "name": c["name"],
                "title": c["name"],
                "subtitle": c["subtitle"],
                "author": c["author"],
                "tokens": dict(c["tokens"]),
                "css_vars": dict(c["css_vars"]),
                "is_active": bool(c["is_active"]),
                "locked": bool(c["is_locked"]),
                "is_locked": bool(c["is_locked"]),
                "previous_slug": c["previous_slug"] or "sunlit",
                "reason_note": c["reason_note"] or "",
                "updated_at": None,
            }
            for c in BUILTIN_CARTRIDGES
        ]
    cards = [_format_cartridge_row(r) for r in rows]
    if not any(c["is_active"] for c in cards):
        for c in cards:
            if c["slug"] == "sunlit":
                c["is_active"] = True
                break
        else:
            cards[0]["is_active"] = True
    return cards


async def get_active_cartridge(conn: asyncpg.Connection) -> dict[str, Any]:
    cards = await list_cartridges(conn)
    for c in cards:
        if c["is_active"]:
            return c
    return cards[0]


async def stage_op(
    conn: asyncpg.Connection,
    *,
    op: str,
    cartridge_id: str = "",
    actor: str = "owner",
    locked: bool | None = None,
    name: str = "",
    subtitle: str = "",
    tokens: dict[str, Any] | None = None,
    css_vars: dict[str, Any] | None = None,
    reason_note: str = "",
) -> dict[str, Any]:
    """切换、锁定、解锁、回退或注册动态视觉演出卡带。"""
    act = (op or "list").strip().lower()
    if act == "list":
        cards = await list_cartridges(conn)
        active = next((c for c in cards if c["is_active"]), cards[0])
        return {"ok": True, "cartridge": active["slug"], "active": active, "cartridges": cards}
    await ensure_builtin_cartridges(conn)

    if act == "register":
        slug = _normalize_slug(cartridge_id or name, "stage")
        if not _SAFE_SLUG_RE.match(slug):
            raise ValueError("卡带标识只允许小写字母、数字、连字符与下划线")
        clean_title = (name or slug).strip()[:32]
        clean_sub = (subtitle or "").strip()[:100]
        clean_tokens = _validate_tokens(tokens)
        clean_vars = _validate_css_vars(css_vars)
        async with conn.transaction():
            await conn.execute(
                """INSERT INTO stage_cartridges
                   (slug, name, subtitle, author, tokens, css_vars, is_active, is_locked, previous_slug, reason_note, updated_at)
                   VALUES ($1, $2, $3, $4, $5::jsonb, $6::jsonb, false, false, 'sunlit', $7, now())
                   ON CONFLICT (slug) DO UPDATE SET
                       name = EXCLUDED.name,
                       subtitle = EXCLUDED.subtitle,
                       tokens = EXCLUDED.tokens,
                       css_vars = EXCLUDED.css_vars,
                       reason_note = EXCLUDED.reason_note,
                       updated_at = now()""",
                slug,
                clean_title,
                clean_sub,
                "nijika" if actor == "nijika" else "owner",
                clean_tokens,
                clean_vars,
                (reason_note or "").strip()[:120],
            )
        cards = await list_cartridges(conn)
        active = next((c for c in cards if c["is_active"]), cards[0])
        return {"ok": True, "registered": slug, "cartridge": active["slug"], "active": active, "cartridges": cards}

    async with conn.transaction():
        cur_row = await conn.fetchrow("SELECT * FROM stage_cartridges WHERE is_active = true FOR UPDATE")
        if cur_row is None:
            cur_row = await conn.fetchrow("SELECT * FROM stage_cartridges WHERE slug = 'sunlit' FOR UPDATE")
        cur_slug = str(cur_row["slug"])
        cur_locked = bool(cur_row["is_locked"])

        if act in ("lock", "unlock", "toggle_lock"):
            target_slug = (cartridge_id or cur_slug).strip() or cur_slug
            target_row = await conn.fetchrow("SELECT * FROM stage_cartridges WHERE slug = $1 FOR UPDATE", target_slug)
            if target_row is None:
                raise ValueError(f"未找到视觉卡带：{target_slug}")
            next_lock = (not bool(target_row["is_locked"])) if (act == "toggle_lock" and locked is None) else (
                bool(locked) if locked is not None else (act == "lock")
            )
            await conn.execute(
                "UPDATE stage_cartridges SET is_locked = $2, updated_at = now() WHERE slug = $1",
                target_slug,
                next_lock,
            )
        elif act == "mount":
            target_slug = (cartridge_id or "").strip()
            if not target_slug:
                raise ValueError("mount 操作需要提供 cartridge_id")
            target_row = await conn.fetchrow("SELECT * FROM stage_cartridges WHERE slug = $1 FOR UPDATE", target_slug)
            if target_row is None:
                raise ValueError(f"未找到视觉卡带：{target_slug}")
            if cur_locked and actor != "owner" and target_slug != cur_slug:
                cards = await list_cartridges(conn)
                active = next((c for c in cards if c["is_active"]), cards[0])
                return {
                    "ok": False,
                    "locked": True,
                    "detail": f"当前视觉卡带「{cur_row['name']}」已被本人锁定，暂不自动切换",
                    "cartridge": active["slug"],
                    "active": active,
                    "cartridges": cards,
                }
            prev = cur_slug if target_slug != cur_slug else (target_row["previous_slug"] or "sunlit")
            await conn.execute("UPDATE stage_cartridges SET is_active = false WHERE is_active = true")
            await conn.execute(
                """UPDATE stage_cartridges
                   SET is_active = true,
                       previous_slug = $2,
                       reason_note = CASE WHEN $3 <> '' THEN $3 ELSE reason_note END,
                       updated_at = now()
                   WHERE slug = $1""",
                target_slug,
                prev,
                (reason_note or "").strip()[:120],
            )
            await conn.execute(
                "UPDATE desk_state SET cartridge_slug = $1 WHERE is_current = true",
                target_slug,
            )
            await conn.execute(
                "UPDATE space_presence SET cartridge = $1, updated_at = now() WHERE id = 1",
                target_slug,
            )
        elif act == "rollback":
            prev_slug = str(cur_row["previous_slug"] or "sunlit")
            if prev_slug == cur_slug:
                prev_slug = "sunlit" if cur_slug != "sunlit" else "midnight"
            prev_exists = await conn.fetchval("SELECT 1 FROM stage_cartridges WHERE slug = $1", prev_slug)
            if not prev_exists:
                prev_slug = "sunlit"
            await conn.execute("UPDATE stage_cartridges SET is_active = false WHERE is_active = true")
            await conn.execute(
                "UPDATE stage_cartridges SET is_active = true, previous_slug = $2, updated_at = now() WHERE slug = $1",
                prev_slug,
                cur_slug,
            )
            await conn.execute("UPDATE desk_state SET cartridge_slug = $1 WHERE is_current = true", prev_slug)
            await conn.execute("UPDATE space_presence SET cartridge = $1, updated_at = now() WHERE id = 1", prev_slug)
        else:
            raise ValueError("op 只能是 list、mount、lock、unlock、rollback 或 register")

    cards = await list_cartridges(conn)
    active = next((c for c in cards if c["is_active"]), cards[0])
    streams.publish_space_event(
        "cartridge_patch",
        {
            "cartridge": active["slug"],
            "active": active,
            "cartridges": cards,
            "actor": actor,
        },
    )
    return {"ok": True, "cartridge": active["slug"], "active": active, "cartridges": cards}


# ---------- 跨源卷宗（Dossiers）与心愿雷达（Wishes） ----------


def _format_dossier_row(r: asyncpg.Record, sealer: Sealer) -> dict[str, Any]:
    return {
        "id": int(r["id"]),
        "slug": r["slug"],
        "title": r["title"],
        "status": r["status"],
        "priority": int(r["priority"] or 50),
        "due_date": r["due_date"].isoformat() if r["due_date"] else None,
        "project": r["project"] or "",
        "narrative": sealer.open(r["narrative_sealed"]) if r["narrative_sealed"] else "",
        "half_step": sealer.open(r["half_step_sealed"]) if r["half_step_sealed"] else "",
        "next_label": r["next_label"] or "交给我拍板",
        "action_payload": _json_dict(r["action_payload"]),
        "evidence_refs": _clean_evidence_refs(r["evidence_refs"]),
        "snoozed_until": r["snoozed_until"].isoformat() if r["snoozed_until"] else None,
        "created_at": r["created_at"].isoformat() if r["created_at"] else None,
        "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
    }


async def upsert_dossier(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    slug: str = "",
    title: str,
    narrative: str = "",
    half_step: str = "",
    status: str = "active",
    priority: int = 50,
    due_date: date | str | None = None,
    project: str = "",
    next_label: str = "交给我拍板",
    action_payload: dict[str, Any] | None = None,
    evidence_refs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    clean_title = (title or "").strip()
    if not clean_title:
        raise ValueError("卷宗标题不能为空")
    st = (status or "active").strip().lower()
    if st not in DOSSIER_STATUSES:
        raise ValueError(f"卷宗状态只能是 {'、'.join(DOSSIER_STATUSES)}")
    norm_slug = _normalize_slug(slug or clean_title, "dossier")
    parsed_due: date | None = None
    if isinstance(due_date, date):
        parsed_due = due_date
    elif isinstance(due_date, str) and due_date.strip():
        parsed_due = date.fromisoformat(due_date.strip()[:10])
    refs = _clean_evidence_refs(evidence_refs or [])
    payload = _json_dict(action_payload)
    row = await conn.fetchrow(
        """INSERT INTO dossiers
           (slug, title, status, priority, due_date, project, narrative_sealed, half_step_sealed,
            next_label, action_payload, evidence_refs, updated_at)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10::jsonb, $11::jsonb, now())
           ON CONFLICT (slug) DO UPDATE SET
               title = EXCLUDED.title,
               status = EXCLUDED.status,
               priority = EXCLUDED.priority,
               due_date = COALESCE(EXCLUDED.due_date, dossiers.due_date),
               project = CASE WHEN EXCLUDED.project <> '' THEN EXCLUDED.project ELSE dossiers.project END,
               narrative_sealed = CASE WHEN $7 <> '' THEN EXCLUDED.narrative_sealed ELSE dossiers.narrative_sealed END,
               half_step_sealed = CASE WHEN $8 <> '' THEN EXCLUDED.half_step_sealed ELSE dossiers.half_step_sealed END,
               next_label = EXCLUDED.next_label,
               action_payload = CASE WHEN $10::jsonb <> '{}'::jsonb THEN EXCLUDED.action_payload ELSE dossiers.action_payload END,
               evidence_refs = CASE WHEN jsonb_typeof($11::jsonb) = 'array' AND jsonb_array_length($11::jsonb) > 0 THEN EXCLUDED.evidence_refs ELSE dossiers.evidence_refs END,
               updated_at = now()
           RETURNING *""",
        norm_slug,
        clean_title[:120],
        st,
        max(0, min(int(priority), 100)),
        parsed_due,
        (project or "").strip()[:80],
        sealer.seal(narrative.strip()) if (narrative or "").strip() else "",
        sealer.seal(half_step.strip()) if (half_step or "").strip() else "",
        (next_label or "交给我拍板").strip()[:40],
        payload,
        refs,
    )
    return _format_dossier_row(row, sealer)


async def list_dossiers(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    statuses: tuple[str, ...] = ("active", "waiting"),
    limit: int = 20,
) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """SELECT * FROM dossiers
           WHERE status = ANY($1::text[])
             AND (snoozed_until IS NULL OR snoozed_until <= now())
           ORDER BY priority DESC, due_date ASC NULLS LAST, updated_at DESC, id DESC
           LIMIT $2""",
        list(statuses),
        max(1, min(int(limit or 20), 100)),
    )
    return [_format_dossier_row(r, sealer) for r in rows]


async def get_dossier(conn: asyncpg.Connection, sealer: Sealer, ident: int | str) -> dict[str, Any] | None:
    s = str(ident or "").strip()
    if not s:
        return None
    if s.isdigit():
        row = await conn.fetchrow("SELECT * FROM dossiers WHERE id = $1", int(s))
    else:
        row = await conn.fetchrow("SELECT * FROM dossiers WHERE slug = $1", s)
    return _format_dossier_row(row, sealer) if row else None


_WISH_URL_RE = re.compile(r"https?://[^\s<>\"'）)】\]]+")
_WISH_SUMMARY_PRICE_RE = re.compile(r"现价\s*[¥￥$€£]?\s*(\d{1,12}(?:,\d{3})*(?:\.\d{1,2})?)")


def _safe_open_str(sealer: Sealer | None, raw: Any) -> str:
    s = str(raw or "")
    if not s:
        return ""
    if sealer is not None and s.startswith("enc:v1:"):
        return sealer.open(s)
    return s


def _num_or_int(val: float | Decimal | None) -> int | float | None:
    if val is None:
        return None
    d = Decimal(str(val)).quantize(Decimal("0.01"))
    return int(d) if d == d.to_integral_value() else float(d)


def _extract_wish_url_from_row(r: Any, sealer: Sealer | None = None) -> str:
    for item in _json_list(r["evidence_refs"] if "evidence_refs" in r else []):
        if not isinstance(item, dict):
            continue
        for k in ("url", "href", "id"):
            cand = str(item.get(k) or "").strip()
            if cand.startswith(("http://", "https://")):
                return cand
    hint = str(r["query_hint"] or "").strip() if "query_hint" in r else ""
    if hint and (m := _WISH_URL_RE.search(hint)):
        return m.group(0)
    note_plain = _safe_open_str(sealer, r["note_sealed"] if "note_sealed" in r else "")
    if note_plain and (m := _WISH_URL_RE.search(note_plain)):
        return m.group(0)
    return ""


def _extract_wish_current_price(r: Any) -> int | float | None:
    for item in _json_list(r["evidence_refs"] if "evidence_refs" in r else []):
        if isinstance(item, dict) and item.get("current_price") is not None and not isinstance(item.get("current_price"), bool):
            try:
                cp = float(item["current_price"])
                if cp > 0:
                    return _num_or_int(cp)
            except (TypeError, ValueError):
                pass
    summary = str(r["hit_summary"] or "") if "hit_summary" in r else ""
    if summary and (m := _WISH_SUMMARY_PRICE_RE.search(summary)):
        try:
            cp = float(m.group(1).replace(",", ""))
            if cp > 0:
                return _num_or_int(cp)
        except ValueError:
            pass
    return None


def _format_wish_row(r: asyncpg.Record, sealer: Sealer) -> dict[str, Any]:
    return {
        "id": int(r["id"]),
        "slug": r["slug"],
        "kind": r["kind"],
        "title": r["title"],
        "query_hint": r["query_hint"] or "",
        "target_price": float(r["target_price"]) if r["target_price"] is not None else None,
        "current_price": _extract_wish_current_price(r),
        "currency": r["currency"] or "JPY",
        "status": r["status"],
        "note": _safe_open_str(sealer, r["note_sealed"]) if r["note_sealed"] else "",
        "hit_summary": r["hit_summary"] or "",
        "url": _extract_wish_url_from_row(r, sealer),
        "evidence_refs": _clean_evidence_refs(r["evidence_refs"]),
        "last_checked_at": r["last_checked_at"].isoformat() if r["last_checked_at"] else None,
        "hit_at": r["hit_at"].isoformat() if r["hit_at"] else None,
        "created_at": r["created_at"].isoformat() if r["created_at"] else None,
        "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
    }


async def upsert_wish(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    slug: str = "",
    kind: str = "wish",
    title: str,
    query_hint: str = "",
    target_price: float | None = None,
    current_price: float | None = None,
    currency: str = "JPY",
    status: str = "watching",
    note: str = "",
    hit_summary: str = "",
    url: str = "",
    evidence_refs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    clean_title = (title or "").strip()
    if not clean_title:
        raise ValueError("心愿标题不能为空")
    k = (kind or "wish").strip().lower()
    if k not in WISH_KINDS:
        k = "wish"
    st = (status or "watching").strip().lower()
    if st not in WISH_STATUSES:
        raise ValueError(f"心愿状态只能是 {'、'.join(WISH_STATUSES)}")
    norm_slug = _normalize_slug(slug or clean_title, "wish")
    norm_cur = (currency or "JPY").strip().upper()[:8]
    raw_refs = list(evidence_refs or [])
    clean_url = (url or "").strip()
    if clean_url.startswith(("http://", "https://")) or current_price is not None:
        meta_ref: dict[str, Any] = {
            "kind": "radar",
            "id": norm_slug,
            "label": "商品链接" if clean_url else "好价线索",
            "currency": norm_cur,
        }
        if clean_url.startswith(("http://", "https://")):
            meta_ref["url"] = clean_url[:500]
        if current_price is not None:
            meta_ref["current_price"] = round(float(current_price), 2)
        raw_refs = [meta_ref, *[x for x in raw_refs if not (isinstance(x, dict) and x.get("kind") == "radar")]]
    refs = _clean_evidence_refs(raw_refs)
    is_hit = st == "hit" or bool((hit_summary or "").strip())
    row = await conn.fetchrow(
        """INSERT INTO wishes
           (slug, kind, title, query_hint, target_price, currency, status, note_sealed,
            hit_summary, evidence_refs, last_checked_at, hit_at, updated_at)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10::jsonb, now(),
                   CASE WHEN $11 THEN now() ELSE NULL END, now())
           ON CONFLICT (slug) DO UPDATE SET
               kind = EXCLUDED.kind,
               title = EXCLUDED.title,
               query_hint = CASE WHEN EXCLUDED.query_hint <> '' THEN EXCLUDED.query_hint ELSE wishes.query_hint END,
               target_price = COALESCE(EXCLUDED.target_price, wishes.target_price),
               currency = EXCLUDED.currency,
               status = EXCLUDED.status,
               note_sealed = CASE WHEN $8 <> '' THEN EXCLUDED.note_sealed ELSE wishes.note_sealed END,
               hit_summary = CASE WHEN EXCLUDED.hit_summary <> '' THEN EXCLUDED.hit_summary ELSE wishes.hit_summary END,
               evidence_refs = CASE WHEN jsonb_typeof($10::jsonb) = 'array' AND jsonb_array_length($10::jsonb) > 0 THEN EXCLUDED.evidence_refs ELSE wishes.evidence_refs END,
               last_checked_at = now(),
               hit_at = CASE WHEN $11 THEN COALESCE(wishes.hit_at, now()) ELSE wishes.hit_at END,
               updated_at = now()
           RETURNING *""",
        norm_slug,
        k,
        clean_title[:120],
        (query_hint or "").strip()[:500],
        float(target_price) if target_price is not None else None,
        norm_cur,
        st,
        sealer.seal(note.strip()) if (note or "").strip() else "",
        (hit_summary or "").strip()[:200],
        refs,
        is_hit,
    )
    return _format_wish_row(row, sealer)


async def list_wishes(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    statuses: tuple[str, ...] = ("hit", "watching"),
    limit: int = 20,
) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """SELECT * FROM wishes
           WHERE status = ANY($1::text[])
           ORDER BY CASE status WHEN 'hit' THEN 0 WHEN 'watching' THEN 1 ELSE 2 END,
                    updated_at DESC, id DESC
           LIMIT $2""",
        list(statuses),
        max(1, min(int(limit or 20), 100)),
    )
    return [_format_wish_row(r, sealer) for r in rows]


async def get_wish(conn: asyncpg.Connection, sealer: Sealer, ident: int | str) -> dict[str, Any] | None:
    s = str(ident or "").strip()
    if not s:
        return None
    if s.isdigit():
        row = await conn.fetchrow("SELECT * FROM wishes WHERE id = $1", int(s))
    else:
        row = await conn.fetchrow("SELECT * FROM wishes WHERE slug = $1", s)
    return _format_wish_row(row, sealer) if row else None


# ---------- 实时条带与护盾合成器 ----------


# 交付状态怎么说、编程的手叫什么，只在 hakoniwa/words.py 里定。
# 这里原来有自己的三张表（HANDOFF_STATE_WORDS / SHORT / FACT），和后端另一处、旧桌面、新空间的说法都不一样，
# 而且写的是几种实际不会出现的状态；真的状态（重改中、有冲突、等电脑上线……）反倒一律显示成「在处理」。


def format_deliverable_for_space(rd: dict[str, Any], sealer: Sealer | None = None) -> dict[str, Any]:
    """把一条 dev_deliverables 格式化为新空间可点开核验抽屉的结构（统一复用 t3_dispatch.format_deliverable）。"""
    base = t3_dispatch.format_deliverable(rd)
    raw_task = rd.get("item_title") or ""
    if sealer is not None and isinstance(raw_task, str) and raw_task.startswith("enc:v1:"):
        raw_task = sealer.open(raw_task)
    state = base["state"]
    updated_at = rd.get("updated_at") or rd.get("created_at")
    return {
        "id": base["id"],
        "deliverable_id": base["id"],
        "mark_token": desk_workshop_target.token(f"ws:{base['id']}", rd, sealer),
        "item_id": base["item_id"],
        "project": base["project"],
        "title": sanitize_plain_text(rd.get("title") or "T3 改动", max_len=80) or "T3 改动",
        "task_title": sanitize_plain_text(raw_task or "", max_len=90),
        "summary": sanitize_plain_text(base["summary"], max_len=140),
        "coder_hand": base["coder_hand"],
        "coder_label": base["coder_label"] or "T3",
        "state": state,
        "state_words": base["status_label"],
        "state_short": base["status_short"],
        "state_fact": words.state_words(state).fact,
        "awaiting": bool(base["awaiting"]),
        "why_waiting": sanitize_plain_text(base["status_reason"] or base["sensitivity_reason"] or "", max_len=100)
                       if state in t3_dispatch.ACTIONABLE_STATES else "",
        "files_count": base["files_count"],
        "files_changed": base["files_changed"][:20],
        "reviewed": state not in ("ready_unreviewed", "review_later") and words.review_happened(rd.get("review_verdict")),
        "review_words": base["review_words"],
        "reviewer_label": base["reviewer_label"],
        "checks_words": words.checks_words(rd.get("test_passed"), rd.get("test_failed")),
        "change_notes": base["change_notes"],
        "gate_brief": None,
        "has_diff": base["has_diff"],
        "diff_stat": base["diff_stat"],
        "branch": base["branch"],
        "t3_thread_id": base["t3_thread_id"],
        "screenshots": base["screenshots"],
        "touches_ui": base["touches_ui"],
        "test_passed": base["test_passed"],
        "test_failed": base["test_failed"],
        "gate_problems": [],
        "can_merge": base["can_merge"], "merge_block_reason": base["merge_block_reason"],
        "can_request_review": base["can_request_review"], "review_requested_at": base["review_requested_at"],
        "head_sha": base["head_sha"], "review_policy": base["review_policy"],
        "can_revise": base["can_revise"], "can_revert": base["can_revert"], "can_discard": base["can_discard"],
        "preview_url": "",
        "updated_at": updated_at.isoformat() if isinstance(updated_at, datetime) else (str(updated_at) if updated_at else ""),
    }


STRIP_LIMIT = 6


async def _awaiting_handoffs(conn: asyncpg.Connection, sealer: Sealer | None, strip_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    on_strip = {
        int(w["deliverable_id"]): w
        for w in strip_items
        if isinstance(w, dict) and str(w.get("deliverable_id") or "").isdigit()
    }
    rows = await conn.fetch(
        """SELECT d.*, i.title AS item_title
           FROM dev_deliverables d LEFT JOIN butler_items i ON i.id = d.item_id
           WHERE d.state = ANY($1::text[])
           ORDER BY d.updated_at DESC, d.id DESC""",
        list(t3_dispatch.AWAITING_STATES),
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        if not t3_dispatch.awaiting_owner(r):
            continue
        hit = on_strip.get(int(r["id"]))
        out.append(hit if hit is not None else format_deliverable_for_space({**dict(r), "screenshots": []}, sealer))
    return out


async def _build_live_workshop_strip(conn: asyncpg.Connection, sealer: Sealer | None = None) -> dict[str, Any]:
    """编程的手交回来、还没上线的改动。

    2026-11-12 用户看着其中一张说：「他的这个报告写了和没写一样 我都完全不知道他做了什么」。那张卡的标题是
    「箱庭：处理那条记录 审查出的 #/space 明」，正文只有「已在独立副本完成改动并通过全部 117 项测试核对」。
    这里补上能从记录里查到的事实：当初派给它的那件事叫什么（task_title）、动了几个文件、现在要他做什么。"""
    rows = await conn.fetch(
        """SELECT d.*, i.title AS item_title
           FROM dev_deliverables d LEFT JOIN butler_items i ON i.id = d.item_id
           WHERE d.state = ANY($1::text[])
           ORDER BY d.updated_at DESC, d.id DESC
           LIMIT $2""",
        sorted(words.OPEN_STATES - t3_dispatch.DESK_HIDDEN_STATES),   # 仅列真需关注的进行中/待定项：冲突、失败与非敏感自进化留在后台/工坊页，不占首页台面
        max(STRIP_LIMIT * 4, 24),
    )
    items = [
        format_deliverable_for_space(dict(r), sealer)
        for r in rows
        if t3_dispatch.visible_on_desk_strip(r)
    ][:STRIP_LIMIT]
    try:
        seen_tids = {str(it.get("t3_thread_id") or "") for it in items if it.get("t3_thread_id")}
        live_t3 = await workshop_state.build_desk_live_threads(conn, sealer, limit=max(1, STRIP_LIMIT - len(items) + 2))
        for lt in live_t3:
            if lt["t3_thread_id"] not in seen_tids and len(items) < STRIP_LIMIT:
                items.append(lt)
                seen_tids.add(lt["t3_thread_id"])
    except Exception:  # noqa: BLE001
        pass
    return {"active_count": len(items), "items": items}


async def _build_live_sanctuary_peek(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, Any]:
    """台面上那句「自留地有新东西」：只为虹夏自己做的东西亮。样品不算，什么都没有就不出现，不编句子。"""

    samples = list(SAMPLE_SLUGS)
    if await _table_exists(conn, "sanctuary_creations"):
        try:
            row = await conn.fetchrow(
                """SELECT * FROM sanctuary_creations WHERE slug <> ALL($1::text[])
                   ORDER BY created_at DESC, id DESC LIMIT 1""",
                samples,
            )
            if row is not None:
                row_dict = dict(row)
                unseen = int(
                    await conn.fetchval(
                        "SELECT count(*) FROM sanctuary_creations WHERE seen_at IS NULL AND slug <> ALL($1::text[])",
                        samples,
                    )
                    or 0
                )
                if unseen <= 0:   # 都看过了就不再提：这一行是「有新礼物」，不是常驻入口
                    return {}
                words_raw = row_dict.get("nijika_words_sealed") or row_dict.get("nijika_words") or row_dict.get("note") or ""
                words = sealer.open(words_raw) if isinstance(words_raw, str) and words_raw.startswith("enc:v1:") else str(words_raw)
                return {
                    "id": row_dict.get("id"),
                    "slug": str(row_dict.get("slug") or f"creation-{row_dict.get('id')}"),
                    "title": sanitize_plain_text(str(row_dict.get("title") or ""), max_len=60) or "一件新做的东西",
                    "nijika_words": sanitize_plain_text(words, max_len=120),
                    "unseen_count": unseen,
                }
        except Exception:  # noqa: BLE001 — 059 表结构若有差异则平滑降级
            pass
    # 原来这里还会拿她自由时间里写的东西（briefs 里的「自由时间制物」）来顶：17:16 把一份
    # 「旧日记回填数据对账与瘦身底稿」挂到了她刚摆好、写着「只留两件」的台面上。程序不往她的台面上加东西。
    return {}


async def build_shield_whisper(conn: asyncpg.Connection, today_d: date) -> dict[str, Any]:
    """台面底沿那句话。每个数只有一个意思，都按调用方传进来的今天（today_d）算：

    - 静音收起、归档：event_coalescer.shield_stats_today，和观测台「今日静音收起 N 条 · 归档 N 条」是同一个数；
    - 记了几笔个人账：今天这一天的个人流水笔数。

    2026-11-15 以前：前两个数查的是滚动 24 小时，句子却写「今天」；「今天记了 N 笔个人账」有自动入账记录时数的是
    那些记录，没有时改数当天流水，同一句话两个意思，和观测台的「归档 N 条」也不是一个数。"""

    stats = await event_coalescer.shield_stats_today(conn, today_d=today_d)
    muted_cnt, archived_cnt = stats["muted"], stats["archived"]
    ledger_today = len(await domains.personal_day_cashflow(conn, today_d))

    parts: list[str] = []
    if muted_cnt > 0:
        parts.append(f"今天按你的静音规则收起了 {muted_cnt} 条")
    if archived_cnt > 0:
        parts.append(f"归档 {archived_cnt} 条")
    if ledger_today > 0:
        parts.append(f"今天记了 {ledger_today} 笔个人账")
    # 没有任何记录就不说话。原来固定回一句「琐碎通知都在门外替你接住了」，可线上 shield_events 一条都没有（2026-11-12）
    text = " · ".join(parts)
    return {
        "text": text,
        "day": today_d.isoformat(),               # 这句话说的是哪一天
        "muted_count": muted_cnt,
        "archived_count": archived_cnt,           # 和观测台 fleet.shield_today.archived 同一个数
        "auto_ledger_count": stats["auto_ledger"],
        "auto_fixed_count": stats["auto_fixed"],
        "ledger_today_count": ledger_today,
        "ref_kind": "shield",
    }


# ---------- 内置熟食默认台面合成器（首次打开绝不白屏） ----------


async def synthesize_default_manifest(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    today_d: date,
    lead_only: bool = False,
) -> dict[str, Any]:
    """从同一批事实合成台面。聊天只取主卡，不读附卡、邮件、工坊或视觉装饰。"""
    active_dossiers = await list_dossiers(conn, sealer, statuses=("active", "waiting"), limit=4)
    lead: dict[str, Any] | None = None
    cards: list[dict[str, Any]] = []

    if active_dossiers:
        top = active_dossiers[0]
        lead = {
            "id": f"dossier:{top['slug']}",
            "title": sanitize_plain_text(top["title"], max_len=80) or "眼下最值得推进的一件事",
            "why_now": sanitize_plain_text(top["narrative"], max_len=180),
            "half_step": sanitize_plain_text(top["half_step"], max_len=180),
            "next_label": sanitize_plain_text(top["next_label"], max_len=30) or "去看看",
            "dossier_slug": top["slug"],
            "action_payload": top["action_payload"],
            "evidence_refs": top["evidence_refs"],
        }
        if lead_only:
            return {"lead_compass": lead}
        for d in active_dossiers[1 : 1 + MAX_CURATED_CARDS]:
            cards.append({
                "id": f"dossier:{d['slug']}",
                "kind": "dossier",
                "title": sanitize_plain_text(d["title"], max_len=72) or "待推进卷宗",
                "summary": sanitize_plain_text(d["narrative"] or d["half_step"], max_len=140),
                "badge": "卷宗",
                "action_label": sanitize_plain_text(d["next_label"], max_len=24) or "查看与拍板",
                "action_payload": d["action_payload"] or {"kind": "open_dossier", "slug": d["slug"]},
                "evidence_refs": d["evidence_refs"],
            })

    # 2. 从待确认 butler_items 补充
    if lead is None or len(cards) < MAX_CURATED_CARDS:
        pending_items = await butler_items.pending(conn, sealer, today_d, limit=4)
        for r in pending_items:
            t_clean = sanitize_plain_text(r.get("title") or "", max_len=72)
            w_clean = sanitize_plain_text(r.get("why") or "", max_len=150)
            d_clean = sanitize_plain_text(r.get("did") or "", max_len=140)
            if not t_clean:
                continue
            ref = [{"kind": "butler_item", "id": str(r["id"]), "label": "待拍板事项"}]
            if lead is None:
                lead = {
                    "id": f"item:{r['id']}",
                    "kicker": "等你看的事",
                    "half_step_title": "已经做了的",
                    "title": t_clean,
                    "why_now": w_clean,
                    "half_step": d_clean,
                    "next_label": "去看看",
                    "dossier_slug": "",
                    "action_payload": {"kind": "butler_item", "item_id": int(r["id"])},
                    "evidence_refs": ref,
                }
                if lead_only:
                    return {"lead_compass": lead}
            elif len(cards) < MAX_CURATED_CARDS:
                cards.append({
                    "id": f"item:{r['id']}",
                    "kind": "decision",
                    "title": t_clean,
                    "summary": w_clean or d_clean,
                    "badge": str(r.get("kind") or "待定")[:8],
                    "action_label": "去定夺",
                    "action_payload": {"kind": "butler_item", "item_id": int(r["id"])},
                    "evidence_refs": ref,
                })

    if lead_only:
        return {"lead_compass": None}

    # 3. 从信件草稿或重要来信补充
    if len(cards) < MAX_CURATED_CARDS:
        draft = await mail_projection.fetch_latest_pending_outbox(conn)
        if draft is not None:
            subj = sanitize_plain_text(sealer.open(draft["subject"]) if draft["subject"] and str(draft["subject"]).startswith("enc:v1:") else (draft["subject"] or "回信草稿"), max_len=64)
            raw_tos = draft["to_addrs"] or []
            first_to = raw_tos[0] if raw_tos else ""
            to_s = sanitize_plain_text(sealer.open(first_to) if str(first_to).startswith("enc:v1:") else str(first_to), max_len=48)
            cards.append({
                "id": f"outbox:{draft['id']}",
                "kind": "mail_draft",
                "title": subj or "一封待过目的回信草稿",
                "summary": f"收件人 {to_s}，草稿在发件箱里，等你过目后寄出。" if to_s else "草稿在发件箱里，等你过目后寄出。",
                "badge": "回信草稿",
                "action_label": "过目寄出",
                "action_payload": {"kind": "mail_outbox", "outbox_id": int(draft["id"])},
                "evidence_refs": [{"kind": "mail_outbox", "id": str(draft["id"]), "label": "拟好的回信"}],
            })

    # 4. 从心愿与文化雷达补充
    if len(cards) < MAX_CURATED_CARDS:
        wish_list = await list_wishes(conn, sealer, statuses=("hit", "watching"), limit=2)
        for w in wish_list:
            if len(cards) >= MAX_CURATED_CARDS:
                break
            cards.append({
                "id": f"wish:{w['slug']}",
                "kind": "wish",
                "title": sanitize_plain_text(w["title"], max_len=68),
                "summary": sanitize_plain_text(w["hit_summary"] or w["note"] or "", max_len=140),
                "badge": "心愿命中" if w["status"] == "hit" else "心愿守望",
                "action_label": "查看线索",
                "action_payload": {"kind": "wish", "slug": w["slug"]},
                "evidence_refs": w["evidence_refs"] or [{"kind": "wish", "id": str(w["id"]), "label": w["title"][:24]}],
            })

    # 5. 什么都没有：照实说台面是空的。
    # 原来这里会把一个「进行中」的目标顶上来当主线，再不行就摆一张迎宾卡，口吻都是虹夏的。
    # 用户 2026-11-10 说过现有三个目标「完全没有想去做的感觉」；程序不替她挑主线，也不替她说话。
    if lead is None:
        lead = {
            "id": "empty",
            "kicker": "台面是空的",
            "half_step_title": "",
            "title": "现在没有等你定的事",
            "why_now": "",
            "half_step": "",
            "next_label": "跟小夏说说话",
            "dossier_slug": "",
            "action_payload": {"kind": "chat_focus", "prompt": ""},
            "evidence_refs": [],
        }

    return {"lead_compass": lead, "curated_cards": cards[:MAX_CURATED_CARDS]}


def _normalize_manifest(raw: dict[str, Any], *, strict_plain: bool) -> dict[str, Any]:
    """标准化 `DeskManifest`：超额副卡温和截取不报错，不再对文案做黑话拦截或删字。"""
    del strict_plain
    lc_in = _json_dict(raw.get("lead_compass"))
    lead_title = sanitize_plain_text(str(lc_in.get("title") or "").strip(), max_len=90) or "眼下最顺手的一件事"
    lead_why = sanitize_plain_text(str(lc_in.get("why_now") or "").strip(), max_len=200)
    lead_half = sanitize_plain_text(str(lc_in.get("half_step") or "").strip(), max_len=200)
    lead_next = sanitize_plain_text(str(lc_in.get("next_label") or "交给我拍板").strip(), max_len=32) or "交给我拍板"
    lead_kicker = sanitize_plain_text(str(lc_in.get("kicker") or "").strip(), max_len=16)

    raw_cards = _json_list(raw.get("curated_cards"))
    norm_cards: list[dict[str, Any]] = []
    for idx, c in enumerate(raw_cards[:MAX_CURATED_CARDS], 1):
        if not isinstance(c, dict):
            continue
        c_title = str(c.get("title") or "").strip()
        if not c_title:
            continue
        c_sum = str(c.get("summary") or "").strip()
        c_badge = str(c.get("badge") or "策展").strip()[:16]
        c_act = str(c.get("action_label") or "查看").strip()[:28]
        norm_cards.append({
            "id": str(c.get("id") or f"card-{idx}"),
            "kind": str(c.get("kind") or "dossier").strip()[:32],
            "title": sanitize_plain_text(c_title, max_len=90),
            "summary": sanitize_plain_text(c_sum, max_len=200),
            "badge": c_badge,
            "action_label": c_act,
            "action_payload": _json_dict(c.get("action_payload")),
            "evidence_refs": _clean_evidence_refs(c.get("evidence_refs")),
        })

    lead = {
        "id": str(lc_in.get("id") or "lead-compass"),
        "kicker": lead_kicker,
        "title": lead_title,
        "why_now": lead_why,
        "half_step": lead_half,
        "next_label": lead_next,
        "dossier_slug": str(lc_in.get("dossier_slug") or "").strip(),
        "action_payload": _json_dict(lc_in.get("action_payload")),
        "evidence_refs": _clean_evidence_refs(lc_in.get("evidence_refs")),
    }

    ws = _json_dict(raw.get("workshop_strip"))
    if ws:
        ws_items: list[dict[str, Any]] = []
        for w in _json_list(ws.get("items")):
            if not isinstance(w, dict):
                continue
            note = sanitize_plain_text(str(w.get("note") or "").strip(), max_len=160)
            ws_items.append({**w, "note": note})
        ws = {**ws, "items": ws_items, "active_count": len(ws_items)}
    sp = _json_dict(raw.get("sanctuary_peek"))
    sw = _json_dict(raw.get("shield_whisper"))

    return {
        "lead_compass": lead,
        "curated_cards": norm_cards,
        "workshop_strip": ws if ws else {"active_count": 0, "items": []},
        "sanctuary_peek": sp if sp else {},
        "shield_whisper": sw if sw else {},
    }


def desk_patch_payload(snap: dict[str, Any]) -> dict[str, Any]:
    """推给网页的台面变更。要带上是谁摆的：2026-11-12 虹夏摆出第一版后，页面内容换成了她的，
    最上面却还写着「虹夏还没摆台面」——推送里没有 actor，前端当成了程序兜底。"""
    return {
        "version": snap["version"],
        "mode": snap["mode"],
        "cartridge": snap["cartridge"],
        "reason_note": snap["reason_note"],
        "actor": snap["actor"],
        "curated_by": snap["curated_by"],
        "updated_at": snap["updated_at"],
        "can_rollback": snap["can_rollback"],
        "reason_hidden": snap.get("reason_hidden", False),
        "cleared": snap.get("cleared", False),
        "marked_titles": snap.get("marked_titles", []),
        "awaiting_handoffs": snap.get("awaiting_handoffs", []),
        "manifest": snap["manifest"],
    }


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


async def _mark_rows(conn: asyncpg.Connection, version: int, stamp: datetime | None):
    if not await _table_exists(conn, "desk_card_marks"):
        return []
    return await conn.fetch(
        """SELECT card_id, verdict, created_at FROM desk_card_marks
           WHERE desk_version = $1 AND desk_stamp = $2""", version, stamp or _EPOCH)


async def _marks_for(conn: asyncpg.Connection, version: int, stamp: datetime | None, *, previous=None, generated=None, workshop=()) -> dict[str, str]:
    """按版本及创建时间取原始标记；跨夜合成台面还需核对手摆卡实际指向。"""
    return desk_marks.project(await _mark_rows(conn, version, stamp), previous, generated=generated, workshop=workshop)


async def _dynamic_card(conn: asyncpg.Connection, sealer: Sealer, cid: str) -> tuple[str, str, bool, str] | None:
    """从原事项找回动态卡，返回标题、卷宗 slug、是否已结案及到期依据。"""
    kind, _, key = cid.partition(":")
    evidence = ""
    row = None
    match kind:
        case "item" if key.isdigit():
            sql = """SELECT title, mode <> 'suggested' OR status NOT IN ('open', 'later') AS settled
                     FROM butler_items WHERE id = $1"""
            row = await conn.fetchrow(sql, int(key))
        case "dossier" if key:
            # 版戳只保护台面，同卷宗可原地换期。等写者提交后再从同一行读取标题、状态及依据，锁至落标与结案完成。
            row = await conn.fetchrow(
                "SELECT title, status IN ('resolved', 'archived') AS settled, evidence_refs, action_payload FROM dossiers WHERE slug = $1 FOR UPDATE", key)
            if row:
                evidence = desk_marks.occurrence(_clean_evidence_refs(row["evidence_refs"]), _json_dict(row["action_payload"]))
        case "outbox" if key.isdigit():
            row = await mail_projection.fetch_outbox_mark_status(conn, int(key))
        case "wish" if key:
            row = await conn.fetchrow("SELECT title, status IN ('fulfilled', 'archived') AS settled FROM wishes WHERE slug = $1", key)
    if row is None:
        return None
    title = sanitize_plain_text(_safe_open_str(sealer, row["title"]), max_len=200)
    return title or "台面事项", key if kind == "dossier" else "", row["settled"], evidence


async def mark_card(
    conn: asyncpg.Connection, sealer: Sealer, *, card_id: str, verdict: str, today_d: date,
    expected: tuple[int, str | None] | None = None, expected_mark_token: str | None = None,
) -> dict[str, Any]:
    """他点「做完了」或「收起」。已结案的动态卡和重复提交按幂等返回最新台面。"""
    raw_id = str(card_id or "")
    if raw_id != desk_marks.public_id(raw_id):
        raise ValueError("请使用台面上的卡片编号。")
    cid = raw_id.strip()[:120]
    if verdict not in ("done", "hide") or not cid:
        raise ValueError("verdict 只能是 done 或 hide，card_id 不能为空")
    if cid in desk_marks.PLACEHOLDER_LEAD_IDS:
        raise ValueError("台面上没有这张卡（可能已经处理过了）")
    async with conn.transaction():
        # 换版/回退持有 EXCLUSIVE。共享锁保护从核对展示版到落标记，允许同版各卡同时操作。
        await conn.execute("LOCK TABLE desk_state IN SHARE MODE")
        before = await get_desk_snapshot(conn, sealer, today_d=today_d)
        if expected is not None and expected != (before["version"], before["updated_at"]):
            raise ValueError("台面已更新，请刷新后再确认这张卡。")
        changed = await _mark_current_card(conn, sealer, cid, verdict, before, legacy=expected is None,
                                           expected_mark_token=expected_mark_token)
    # 两端同点一张卡时，幂等一方的 before 可能早于另一端的提交。
    snap = await get_desk_snapshot(conn, sealer, today_d=today_d)
    if changed:
        streams.publish_space_event("desk_patch", desk_patch_payload(snap))
    return snap


async def _mark_current_card(
    conn: asyncpg.Connection, sealer: Sealer, cid: str, verdict: str, before: dict[str, Any], *, legacy: bool, expected_mark_token: str | None,
) -> bool:
    cur = await conn.fetchrow("SELECT * FROM desk_state WHERE is_current = true ORDER BY version DESC LIMIT 1")
    version, stamp = (cur["version"], cur["created_at"]) if cur is not None else (0, _EPOCH)
    title, dossier_slug = desk_marks.find_card(before["manifest"], cid, system_generated=before["actor"] == "system")
    # 先收起再做完时，按封存卡的明确链接取原件，而不是把自定义编号当作系统卷宗。
    manual = before["manifest"] if before["actor"] != "system" else None
    if manual is not None and not title and cur is not None:
        manual = _json_dict(sealer.open(cur["manifest_sealed"]))
        title, dossier_slug = desk_marks.find_card(manual, cid)
    system_dossier = before["actor"] == "system" and cid.startswith("dossier:")
    workshop = desk_marks.workshop_source(manual, cid)
    if workshop:
        source = await desk_workshop_target.locked_card(conn, cid, sealer)
        if not source or source[1]:
            return False  # 已撤回、结束或不再等答复，迟到的收起不产生记录。
        token = source[2]
        evidence = "@" + token if token else ""
        dynamic = (_safe_open_str(sealer, source[0]) or "台面事项", "", False, evidence)
    else:
        dynamic = await _dynamic_card(conn, sealer, cid) if not title or system_dossier else None
        evidence = dynamic[3] if dynamic else ""
        token = desk_marks.mark_token(cid, evidence)
    if expected_mark_token != token:
        raise ValueError("这张卡的事项已变化或无法核对，请刷新后再确认。")
    if system_dossier or workshop:
        if title and not dynamic:
            raise ValueError("这件事已不在台面上，请刷新后再确认。")
        title = ""  # 不沿用等待锁前的快照，下面按锁定的原件和既有标记判定。
    previous = _overnight_manifest(cur, sealer, before["overnight_replaced"])
    # 仅无戳旧端允许按独立手摆旧卡回退；明示晨间版不能借昨晚的记录升级。
    key = cid if legacy and not title and not dynamic else desk_marks.storage_key(cid, previous, evidence)
    if legacy and key != cid:
        raise ValueError("台面已更新，请刷新后再确认这张卡。")
    if not title:
        prior = await conn.fetchrow(
            "SELECT title_sealed, verdict FROM desk_card_marks WHERE desk_version = $1 AND desk_stamp = $2 AND card_id = $3",
            version, stamp, key,
        )
        if prior and prior["verdict"] == "done":
            return False
        if dynamic is not None and dynamic[2] and prior is None:
            return False
        if previous and legacy and not dynamic:
            manual = previous
            title, dossier_slug = desk_marks.find_card(manual, cid)
        if not title and dynamic is not None:
            title, dossier_slug = dynamic[:2]
        if not title and prior:
            title = sealer.open(prior["title_sealed"])
        if not title and legacy and cur is not None:
            for prev in await conn.fetch(
                """SELECT version, created_at, manifest_sealed FROM desk_state
                   WHERE is_current = false AND actor <> 'system' ORDER BY version DESC LIMIT 3"""
            ):
                manual = _json_dict(sealer.open(prev["manifest_sealed"]))
                title, dossier_slug = desk_marks.find_card(manual, cid)
                if title:
                    version, stamp = prev["version"], prev["created_at"]
                    break
        if not title:
            raise ValueError("台面上没有这张卡（可能已经处理过了）")

    # 保留手摆原卡的标记。明确的处理对象更换、出现或消失，都不能顺带结束另一个事项。
    if manual and dossier_slug and verdict == "done":
        linked = await _dynamic_card(conn, sealer, f"dossier:{dossier_slug}")
        if not linked or linked[3] != desk_marks.card_occurrence(manual, cid):
            dossier_slug = ""

    # 同版同卡只允许从「收起」升级到「做完了」。在冲突行上判断，迟到的收起不是撤销。
    # 做完请求可能先开事务、后拿到冲突行；升级时间不能用事务开始时的 now()。
    marked_at = await conn.fetchval(
        """INSERT INTO desk_card_marks(desk_version, desk_stamp, card_id, title_sealed, verdict) VALUES ($1, $2, $3, $4, $5)
           ON CONFLICT (desk_version, desk_stamp, card_id) DO UPDATE SET verdict = EXCLUDED.verdict, created_at = clock_timestamp()
           WHERE desk_card_marks.verdict = 'hide' AND EXCLUDED.verdict = 'done' RETURNING created_at""",
        version, stamp, key, sealer.seal(title[:200]), verdict)
    if marked_at is not None and verdict == "done" and dossier_slug:
        d_row = await conn.fetchrow(
            """UPDATE dossiers d SET status = 'resolved', updated_at = $2
               FROM (SELECT id, updated_at AS prev_updated_at FROM dossiers WHERE slug = $1 AND status IN ('active', 'waiting') FOR UPDATE) old
               WHERE d.id = old.id
               RETURNING d.action_payload, d.evidence_refs, d.created_at, old.prev_updated_at""",
            dossier_slug, marked_at,
        )
        await jimoty.close_mail_todos_for_resolved_dossier(conn, sealer, dossier_slug, d_row)
    return marked_at is not None


async def recent_marks(conn: asyncpg.Connection, sealer: Sealer, days: int = 3) -> list[dict[str, Any]]:
    """他最近在台面上点过的：给虹夏下次摆台面时看。"""
    if not await _table_exists(conn, "desk_card_marks"):
        return []
    rows = await conn.fetch(
        """SELECT card_id, title_sealed, verdict, created_at FROM desk_card_marks
           WHERE created_at > now() - make_interval(days => $1)
             AND card_id <> ALL($2::text[])
           ORDER BY created_at DESC LIMIT 20""",
        days, sorted(desk_marks.PLACEHOLDER_LEAD_IDS),
    )
    return [{"title": sealer.open(r["title_sealed"]) if r["title_sealed"] else "", "he": "做完了" if r["verdict"] == "done" else "收起了",
             "at": r["created_at"].isoformat(), "card_id": desk_marks.public_id(r["card_id"])} for r in rows]


DESKTOP_PINS_KEY = "desk_desktop_pins"
_DESKTOP_PIN_MAX = 30
_DESKTOP_PIN_TTL_DAYS = 7


async def list_desktop_pins(conn: asyncpg.Connection, sealer: Sealer) -> list[dict[str, Any]]:
    """读取手机端标为「留回电脑处理置顶」的条目列表（按标记时间倒序，自动过滤 7 天前旧条目）。"""
    if not await _table_exists(conn, "settings"):
        return []
    raw = await conn.fetchval("SELECT value FROM settings WHERE key = $1", DESKTOP_PINS_KEY)
    if not raw:
        return []
    try:
        items = json.loads(sealer.open(raw))
    except Exception:  # noqa: BLE001
        return []
    if not isinstance(items, list):
        return []
    cutoff = datetime.now(timezone.utc) - timedelta(days=_DESKTOP_PIN_TTL_DAYS)
    out: list[dict[str, Any]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        iid = str(it.get("id") or "").strip()
        if not iid:
            continue
        at_s = str(it.get("deferred_at") or "")
        try:
            if at_s and datetime.fromisoformat(at_s.replace("Z", "+00:00")) < cutoff:
                continue
        except ValueError:
            pass
        out.append({
            "id": iid[:160],
            "kind": str(it.get("kind") or "card")[:40],
            "title": str(it.get("title") or "")[:200],
            "device": str(it.get("device") or "iphone")[:40],
            "deferred_at": at_s,
        })
    return out[:_DESKTOP_PIN_MAX]


async def set_desktop_pin(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    item_id: str,
    kind: str = "card",
    title: str = "",
    pinned: bool = True,
    device: str = "iphone",
    actor: str = "owner",
    today_d: date,
) -> dict[str, Any]:
    """标记或取消「留回电脑处理置顶」，存入 settings 并广播 desk_patch 供电脑端即时置顶。"""
    iid = str(item_id or "").strip()[:160]
    if not iid:
        raise ValueError("item_id 不能为空")
    current = [x for x in await list_desktop_pins(conn, sealer) if x["id"] != iid]
    if pinned:
        current.insert(0, {
            "id": iid,
            "kind": str(kind or "card").strip()[:40] or "card",
            "title": str(title or "").strip()[:200],
            "device": str(device or "iphone").strip()[:40] or "iphone",
            "deferred_at": datetime.now(timezone.utc).isoformat(),
        })
        current = current[:_DESKTOP_PIN_MAX]
    sealed = sealer.seal(json.dumps(current, ensure_ascii=False))
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by)
           VALUES ($1, $2, $3)
           ON CONFLICT (key) DO UPDATE
           SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by, updated_at = now()""",
        DESKTOP_PINS_KEY,
        sealed,
        str(actor or "owner")[:80],
    )
    snap = await get_desk_snapshot(conn, sealer, today_d=today_d)
    streams.publish_space_event("desk_patch", desk_patch_payload(snap))
    return {"ok": True, "desktop_pins": current}


DESK_DISMISSED_WHISPERS_KEY = "desk_dismissed_whispers"
_DISMISSED_WHISPER_MAX = 120
_DISMISSED_WHISPER_DEFAULT_DAYS = 14


def _parse_whisper_expiry(raw: Any, now_utc: datetime) -> datetime:
    default_exp = now_utc + timedelta(days=_DISMISSED_WHISPER_DEFAULT_DAYS)
    s = str(raw or "").strip()
    if not s:
        return default_exp
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
    except ValueError:
        return default_exp
    min_exp = now_utc + timedelta(days=1)
    max_exp = now_utc + timedelta(days=35)
    return max(min_exp, min(dt, max_exp))


async def _load_dismissed_whisper_map(
    conn: asyncpg.Connection, sealer: Sealer, *, now_dt: datetime | None = None,
) -> dict[str, str]:
    if not await _table_exists(conn, "settings"):
        return {}
    raw = await conn.fetchval("SELECT value FROM settings WHERE key = $1", DESK_DISMISSED_WHISPERS_KEY)
    if not raw:
        return {}
    try:
        data = json.loads(sealer.open(raw))
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(data, dict):
        return {}
    now_utc = (now_dt or datetime.now(timezone.utc)).astimezone(timezone.utc)
    active: dict[str, str] = {}
    for k, exp_s in data.items():
        ks = str(k or "").strip()[:160]
        if not ks:
            continue
        try:
            exp_dt = datetime.fromisoformat(str(exp_s or "").replace("Z", "+00:00"))
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=timezone.utc)
            if exp_dt <= now_utc:
                continue
        except ValueError:
            continue
        active[ks] = exp_dt.astimezone(timezone.utc).isoformat()
    if len(active) > _DISMISSED_WHISPER_MAX:
        # 仅保留最晚到期的若干条，避免 settings 无限增长
        ordered = sorted(active.items(), key=lambda kv: kv[1], reverse=True)[:_DISMISSED_WHISPER_MAX]
        return dict(ordered)
    return active


async def list_dismissed_whispers(
    conn: asyncpg.Connection, sealer: Sealer, *, now_dt: datetime | None = None,
) -> list[str]:
    """读取尚未过期的台面低语（快到期/日程/好价）收起记录。"""
    return list((await _load_dismissed_whisper_map(conn, sealer, now_dt=now_dt)).keys())


async def dismiss_desk_whisper(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    keys: str | list[str],
    expires_at: str | None = None,
    actor: str = "owner",
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """持久化收起一条或多条台面低语提醒，跨设备与刷新生效，到期后自动清理。"""
    raw_list = [keys] if isinstance(keys, str) else (list(keys) if isinstance(keys, list) else [])
    clean_keys = [str(k or "").strip()[:160] for k in raw_list if str(k or "").strip()]
    if not clean_keys:
        raise ValueError("需要提供有效的提醒标识 key")
    now_utc = (now_dt or datetime.now(timezone.utc)).astimezone(timezone.utc)
    exp_iso = _parse_whisper_expiry(expires_at, now_utc).isoformat()
    current = await _load_dismissed_whisper_map(conn, sealer, now_dt=now_utc)
    for k in clean_keys:
        current[k] = exp_iso
    if len(current) > _DISMISSED_WHISPER_MAX:
        current = dict(sorted(current.items(), key=lambda kv: kv[1], reverse=True)[:_DISMISSED_WHISPER_MAX])
    sealed = sealer.seal(json.dumps(current, ensure_ascii=False))
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by)
           VALUES ($1, $2, $3)
           ON CONFLICT (key) DO UPDATE
           SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by, updated_at = now()""",
        DESK_DISMISSED_WHISPERS_KEY,
        sealed,
        str(actor or "owner")[:80],
    )
    return {"ok": True, "dismissed_whispers": list(current.keys())}


def day_start_before(now_dt: datetime) -> datetime:
    """now_dt 所在自然日的起点（00:00）。"""
    start = datetime.combine(now_dt.date(), DAY_START, now_dt.tzinfo)
    return start if now_dt >= start else start - timedelta(days=1)


async def _left_over_from_last_night(conn: asyncpg.Connection, sealer: Sealer, cur: Any, now_dt: datetime) -> bool:
    """她摆的这一版是不是前一晚或凌晨熬夜时留下的、天亮后不该再沿用的台面：
    1) 摆在今天自然日 00:00 以前，且是夜间档或者卡已全部处理完；
    2) 摆在今天凌晨 00:00–05:00 的夜间档（mode=evening），而现在已到早晨（05:00 及以后）。"""
    if cur is None or cur["created_at"] is None:
        return False
    created_local = cur["created_at"].astimezone(now_dt.tzinfo) if now_dt.tzinfo else cur["created_at"]
    today_start = day_start_before(now_dt)
    if created_local >= today_start:
        if (cur["mode"] or "") == "evening" and created_local.hour < 5 and now_dt.hour >= 5:
            return True
        return False
    if (cur["mode"] or "") == "evening":
        return True
    her = _json_dict(sealer.open(cur["manifest_sealed"]))
    return desk_marks.apply_marks(her, await _marks_for(conn, int(cur["version"]), cur["created_at"]))


def _overnight_manifest(cur, sealer: Sealer, overnight: bool) -> dict[str, Any] | None:
    if overnight and cur is not None and cur["actor"] != "system":
        return _json_dict(sealer.open(cur["manifest_sealed"]))
    return None


def _select_workshop_strip(manifest_data, system_owned, live_ws, awaiting_handoffs):
    """按实际展示范围取原件；未上台面的候选不能占用同编号手摆卡的标记。"""
    if system_owned:
        manifest_data["workshop_strip"] = live_ws
    elif manifest_data.get("workshop_by_her") and isinstance(manifest_data.get("workshop_strip"), dict):
        # 她自己放上去的交付卡：按编号取现在的状态和说明（存的是摆那一刻的样子）
        # 在等他定的那些不受台面张数限制：她放上去的卡不会因为后来又多了几份没了结的就从台面上掉下去
        live = {
            int(w["deliverable_id"]): w
            for w in [*awaiting_handoffs, *live_ws["items"]]
            if isinstance(w, dict) and str(w.get("deliverable_id") or "").isdigit()
        }
        kept = [{**live[int(w["deliverable_id"])], "nijika_note": str(w.get("note") or "")}   # 她写的那句话跟着卡走
                for w in manifest_data["workshop_strip"].get("items") or []
                if isinstance(w, dict) and str(w.get("deliverable_id") or "").isdigit() and int(w["deliverable_id"]) in live]
        manifest_data["workshop_strip"] = {"active_count": len(kept), "items": kept}
    else:
        # 没有「她放的」标记的，都是旧代码在她摆的那一刻顺手存进去的（第 4、5 版里各存着一两张）：不算她摆的，不显示
        manifest_data["workshop_strip"] = {"active_count": 0, "items": []}


async def read_desk_present(conn, sealer, *, today_d: date, now_dt: datetime, lead_only: bool = False, workshop=None):
    """台面与聊天共用同一时点、版本和主卡；只读，不替用户保存一版新台面。"""
    cur = await conn.fetchrow("SELECT * FROM desk_state WHERE is_current = true ORDER BY version DESC LIMIT 1")
    overnight = await _left_over_from_last_night(conn, sealer, cur, now_dt)
    system_owned = cur is None or (cur["actor"] or "system") == "system" or overnight
    m = (await synthesize_default_manifest(conn, sealer, today_d=today_d, lead_only=lead_only)
         if system_owned else _json_dict(sealer.open(cur["manifest_sealed"])))
    mode = resolve_desk_mode("auto", now_dt) if system_owned else resolve_desk_mode(cur["mode"] or "", now_dt)
    if workshop:
        _select_workshop_strip(m, system_owned, *workshop)
    marks = await _marks_for(conn, int(cur["version"]) if cur else 0, cur["created_at"] if cur else None,
                             previous=_overnight_manifest(cur, sealer, overnight), generated=m if system_owned else None,
                             workshop=m["workshop_strip"]["items"] if workshop else ())
    return cur, m, mode, system_owned, overnight, marks


async def desk_pulse_focus(conn, sealer, *, now_dt: datetime) -> tuple[str, str]:
    _, manifest, mode, _, _, marks = await read_desk_present(conn, sealer, today_d=now_dt.date(), now_dt=now_dt, lead_only=True)
    desk_marks.apply_marks(manifest, marks)
    lead = manifest.get("lead_compass") or {}
    title = " ".join(str(lead.get("title") or "").split())[:60]
    return mode, "" if desk_marks.is_placeholder_lead(lead) or title.startswith("gAAAAA") else title


async def get_desk_snapshot(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    today_d: date,
    now_dt: datetime | None = None,
    tz_name: str = "Asia/Tokyo",
) -> dict[str, Any]:
    """读取当前活态书桌状态；若 `desk_state` 为空，自动合成熟食首屏并持久化为第 1 版。"""
    cards = await list_cartridges(conn)
    active_card = next((c for c in cards if c["is_active"]), cards[0])
    now_local = (now_dt or datetime.now(timezone.utc)).astimezone(ZoneInfo(tz_name))
    # 动态刷新工坊条、自留地微光与静音护盾计数，确保实时性
    # 编程手交回来的东西：还没人摆台面时照实列出来；她摆过以后只显示她自己放上去的。
    # 原来不管谁摆的都实时挂上来——18:32 她刚写了「今晚只把立牌寄掉就行」，底下就被挂了一张 Codex 的交付卡。
    # 等他看的交付在材料包的 handoffs 里，摆不摆、什么时候摆由她定（顶栏右上角有安静的待审微标可随时点开，不乱占她的台面）。
    live_ws = await _build_live_workshop_strip(conn, sealer)
    # 等他定的按全量列：原来是从台面那最近 6 份没了结的里面筛，「在重改」「正在上线」也占名额，
    # 等他定的排到第 7 份以后顶栏就不数了，和项目看板的「N 份等你点头」对不上（2026-11-15）
    awaiting_handoffs = await _awaiting_handoffs(conn, sealer, live_ws["items"])
    cur, manifest_data, mode, system_owned, overnight, marks = await read_desk_present(
        conn, sealer, today_d=today_d, now_dt=now_local, workshop=(live_ws, awaiting_handoffs),
    )
    # 「自留地有新东西」是现在的状态，每次现查，不用摆台面那一刻存下来的：
    # 她 17:12 摆的那一版里存着当时亮着的样品「代购汇率速算器」，样品不再算数以后还一直挂在台面上（2026-11-12）
    manifest_data["sanctuary_peek"] = await _build_live_sanctuary_peek(conn, sealer)
    # 底沿那句「今天收起了几条」也是现在的状态，每次现查：原来摆台面那一刻会把这句话存进那一版，
    # 之后只要存着的那句不是空的就一直用它，她哪天摆的，「今天」就停在哪天
    manifest_data["shield_whisper"] = await build_shield_whisper(conn, today_d)

    cur_version = int(cur["version"]) if cur is not None else 0
    marked_titles: list[str] = []
    if marks:
        lead_pre = manifest_data.get("lead_compass")
        if isinstance(lead_pre, dict) and not desk_marks.is_placeholder_lead(lead_pre) and str(lead_pre.get("id") or "") in marks:
            marked_titles.extend(s for s in (lead_pre.get("title"), lead_pre.get("why_now")) if isinstance(s, str) and s.strip())
        for c_pre in manifest_data.get("curated_cards") or []:
            if isinstance(c_pre, dict) and str(c_pre.get("id") or "") in marks:
                marked_titles.extend(s for s in (c_pre.get("title"), c_pre.get("summary")) if isinstance(s, str) and s.strip())
    cleared = desk_marks.apply_marks(manifest_data, marks)
    older_cnt = 0 if system_owned else int(
        await conn.fetchval("SELECT count(*) FROM desk_state WHERE version < $1 AND actor <> 'system'", cur_version) or 0
    )
    total_depth = int(await conn.fetchval("SELECT count(*) FROM desk_state") or 0)

    return {
        "ok": True,
        "version": cur_version,
        "can_rollback": older_cnt > 0,
        "history_depth": total_depth,
        "mode": mode,
        "overnight_replaced": overnight,   # 前一晚那一版到了新的一天自动换下了（不是她今天摆的）
        "cartridge": active_card["slug"],
        "active_cartridge": active_card,
        "reason_note": "" if system_owned else (cur["reason_note"] or ""),
        "actor": "system" if system_owned else (cur["actor"] or "nijika"),
        "curated_by": "system" if system_owned else (cur["actor"] or "nijika"),
        "reason_hidden": "reason" in marks,
        "cleared": cleared,   # 这一版上的卡他都处理了
        "marked_titles": marked_titles,
        "awaiting_handoffs": awaiting_handoffs,   # 当前等他拍板的全部交付单，不限量（供顶栏「等你定」按需点开，不侵占台面）
        "desktop_pins": await list_desktop_pins(conn, sealer),   # 手机端标为「留回电脑处理」的置顶清单
        "updated_at": cur["created_at"].isoformat() if (cur is not None and not system_owned and cur["created_at"]) else None,
        "manifest": manifest_data,
        "cartridges": [
            {
                "id": c["slug"],
                "slug": c["slug"],
                "name": c["name"],
                "subtitle": c["subtitle"],
                "locked": c["locked"],
                "is_active": c["is_active"],
                "tokens": c["tokens"],
                "css_vars": c["css_vars"],
            }
            for c in cards
        ],
    }


async def update_desk_manifest(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    manifest: dict[str, Any],
    mode: str = "morning",
    reason_note: str = "",
    actor: str = "nijika",
    cartridge_slug: str | None = None,
    today_d: date,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """写入新版 `DeskManifest`，维护 30 版快照回退栈，并广播 `desk_patch` SSE 事件。"""
    m_mode = resolve_desk_mode(mode, now_dt=now_dt)

    normalized = _normalize_manifest(manifest, strict_plain=True)
    # 她没放的就不替她放：原来写台面时会把当时在途的编程交付和自留地提示一并存进她的清单，
    # 于是她写着「只留一件」的台面上多出一张她没摆的卡。自留地提示读台面时现查，这里不存。
    if not isinstance(normalized.get("workshop_strip"), dict):
        normalized["workshop_strip"] = {"active_count": 0, "items": []}
    normalized["workshop_by_her"] = bool(normalized["workshop_strip"].get("items"))   # 交付卡是不是她自己放上来的
    normalized["sanctuary_peek"] = {}
    normalized["shield_whisper"] = {}   # 「今天收起了几条」读台面时现查，不把摆台面那一刻的数存进这一版

    if cartridge_slug:
        await stage_op(conn, op="mount", cartridge_id=cartridge_slug, actor=actor, reason_note=reason_note)

    active_card = await get_active_cartridge(conn)
    sealed_blob = sealer.seal(json.dumps(normalized, ensure_ascii=False))

    async with conn.transaction():
        await conn.execute("LOCK TABLE desk_state IN EXCLUSIVE MODE")
        nxt_ver = int(await conn.fetchval("SELECT COALESCE(MAX(version), 0) + 1 FROM desk_state") or 1)
        await conn.execute("UPDATE desk_state SET is_current = false WHERE is_current = true")
        await conn.execute(
            """INSERT INTO desk_state
               (version, mode, cartridge_slug, manifest_sealed, reason_note, actor, is_current)
               VALUES ($1, $2, $3, $4, $5, $6, true)""",
            nxt_ver,
            m_mode,
            active_card["slug"],
            sealed_blob,
            (reason_note or "").strip()[:160],
            actor,
        )
        # 严格保留最近 30 版历史回退栈
        await conn.execute(
            """DELETE FROM desk_state
               WHERE version NOT IN (
                   SELECT version FROM desk_state ORDER BY version DESC LIMIT $1
               )""",
            MAX_HISTORY_VERSIONS,
        )

    snap = await get_desk_snapshot(conn, sealer, today_d=today_d)
    streams.publish_space_event(
        "desk_patch",
        desk_patch_payload(snap),
    )
    return snap


async def rollback_desk(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    target_version: int | None = None,
    today_d: date,
) -> dict[str, Any]:
    """一键丝滑回退到上一版或指定历史版本的 `DeskManifest`（支持最多连续回退 30 版）。"""
    async with conn.transaction():
        await conn.execute("LOCK TABLE desk_state IN EXCLUSIVE MODE")
        cur = await conn.fetchrow("SELECT * FROM desk_state WHERE is_current = true ORDER BY version DESC LIMIT 1")
        if cur is None:
            raise ValueError("当前尚无书桌历史版本可回退")
        cur_ver = int(cur["version"])
        if target_version is not None:
            target = await conn.fetchrow("SELECT * FROM desk_state WHERE version = $1", int(target_version))
            if target is None:
                raise ValueError(f"未找到第 {target_version} 版书桌快照（仅保留最近 {MAX_HISTORY_VERSIONS} 版）")
        else:
            target = await conn.fetchrow(
                "SELECT * FROM desk_state WHERE version < $1 ORDER BY version DESC LIMIT 1",
                cur_ver,
            )
            if target is None:
                raise ValueError("当前已是最初一版台面，没有更早的记录可撤回")

        target_ver = int(target["version"])
        await conn.execute("DELETE FROM desk_state WHERE version > $1", target_ver)
        await conn.execute("UPDATE desk_state SET is_current = (version = $1)", target_ver)

    # 若历史版本记录了不同卡带，按本人权限同步恢复卡带
    target_slug = str(target["cartridge_slug"] or "")
    if target_slug:
        exists = await conn.fetchval("SELECT 1 FROM stage_cartridges WHERE slug = $1", target_slug)
        if exists:
            await stage_op(conn, op="mount", cartridge_id=target_slug, actor="owner")

    snap = await get_desk_snapshot(conn, sealer, today_d=today_d)
    streams.publish_space_event(
        "desk_patch",
        {**desk_patch_payload(snap), "rolled_back": True},
    )
    return snap


async def list_desk_history(conn: asyncpg.Connection, limit: int = 30) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """SELECT version, mode, cartridge_slug, reason_note, actor, is_current, created_at
           FROM desk_state
           ORDER BY version DESC
           LIMIT $1""",
        max(1, min(int(limit or 30), MAX_HISTORY_VERSIONS)),
    )
    return [
        {
            "version": int(r["version"]),
            "mode": r["mode"],
            "cartridge": r["cartridge_slug"],
            "reason_note": r["reason_note"],
            "actor": r["actor"],
            "is_current": bool(r["is_current"]),
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
        }
        for r in rows
    ]


# ---------- MCP 工具受控入口（供 nijika_mcp.py 调用） ----------


async def nijika_desk_op(
    st: Any,
    who: Principal,
    *,
    op: str,
    mode: str = "morning",
    reason_note: str = "",
    manifest: dict[str, Any] | None = None,
    cartridge_slug: str = "",
    target_version: int | None = None,
    slug: str = "",
    title: str = "",
    narrative: str = "",
    half_step: str = "",
    status: str = "active",
    priority: int = 50,
    due_date: str = "",
    project: str = "",
    next_label: str = "交给我拍板",
    action_payload: dict[str, Any] | None = None,
    evidence_refs: list[dict[str, Any]] | None = None,
    day: str = "",
) -> dict[str, Any]:
    if not can_nijika(who):
        raise PermissionError(f"403 {NIJIKA_SCOPE_HINT}")
    on = life_sense.parse_day(day)
    act = (op or "read").strip().lower()
    today_d = st.brain.today_fn()

    if act == "pack":   # 摆台面要看的材料，一次给齐：日程、截止、作息、录音、地点足迹、手机和电脑、健康、目标、他说过的话、等他定的事、项目、这两天的信
        from . import desk_pack
        tz_name = getattr(getattr(st.brain, "settings", None), "timezone", None) or "Asia/Tokyo"
        return await desk_pack.build(st.pool, st.sealer, now_dt=st.brain.now_fn(), today_d=today_d,
                                     tz_name=tz_name, day=on)

    async with st.pool.acquire() as conn:
        if act in ("read", "get"):
            snap = await get_desk_snapshot(conn, st.sealer, today_d=today_d)
            dossiers = await list_dossiers(conn, st.sealer, limit=12)
            return {**snap, "dossiers": dossiers}
        if act in ("curate", "set", "update"):
            if not isinstance(manifest, dict) or not manifest:
                raise ValueError("curate 操作需要传入非空 manifest 字典")
            actor = "owner" if who.kind == "owner" else "nijika"
            from zoneinfo import ZoneInfo
            tz_name = getattr(getattr(st.brain, "settings", None), "timezone", None) or "Asia/Tokyo"
            local_now = st.brain.now_fn().astimezone(ZoneInfo(tz_name))
            return await update_desk_manifest(
                conn,
                st.sealer,
                manifest=manifest,
                mode=mode,
                reason_note=reason_note,
                actor=actor,
                cartridge_slug=cartridge_slug or None,
                today_d=today_d,
                now_dt=local_now,
            )
        if act == "rollback":
            return await rollback_desk(conn, st.sealer, target_version=target_version, today_d=today_d)
        if act == "history":
            return {"ok": True, "history": await list_desk_history(conn)}
        if act == "upsert_dossier":
            d = await upsert_dossier(
                conn,
                st.sealer,
                slug=slug,
                title=title,
                narrative=narrative,
                half_step=half_step,
                status=status,
                priority=priority,
                due_date=due_date or None,
                project=project,
                next_label=next_label,
                action_payload=action_payload,
                evidence_refs=evidence_refs,
            )
            return {"ok": True, "dossier": d}
        if act == "list_dossiers":
            st_tuple = (status,) if status and status != "all" else DOSSIER_STATUSES
            return {"ok": True, "dossiers": await list_dossiers(conn, st.sealer, statuses=st_tuple)}
        if act == "resolve_dossier":
            ident = slug or title
            existing = await get_dossier(conn, st.sealer, ident)
            if not existing:
                raise ValueError(f"未找到卷宗：{ident}")
            await conn.execute(
                "UPDATE dossiers SET status = 'resolved', updated_at = now() WHERE id = $1",
                existing["id"],
            )
            return {"ok": True, "dossier": await get_dossier(conn, st.sealer, existing["id"])}
    raise ValueError("op 只能是 read、curate、rollback、history、upsert_dossier、list_dossiers 或 resolve_dossier")


async def nijika_wish_op(
    st: Any,
    who: Principal,
    *,
    op: str,
    slug: str = "",
    kind: str = "wish",
    title: str = "",
    query_hint: str = "",
    target_price: float | None = None,
    currency: str = "JPY",
    status: str = "watching",
    note: str = "",
    hit_summary: str = "",
    evidence_refs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if not can_nijika(who):
        raise PermissionError(f"403 {NIJIKA_SCOPE_HINT}")
    act = (op or "list").strip().lower()
    async with st.pool.acquire() as conn:
        if act == "list":
            st_tuple = WISH_STATUSES if status == "all" else ("hit", "watching")
            return {"ok": True, "wishes": await list_wishes(conn, st.sealer, statuses=st_tuple, limit=30)}
        if act in ("track", "upsert", "add"):
            w = await upsert_wish(
                conn,
                st.sealer,
                slug=slug,
                kind=kind,
                title=title,
                query_hint=query_hint,
                target_price=target_price,
                currency=currency,
                status=status or "watching",
                note=note,
                hit_summary=hit_summary,
                evidence_refs=evidence_refs,
            )
            return {"ok": True, "wish": w}
        if act in ("hit", "fulfill", "pause", "archive"):
            mapped = {"hit": "hit", "fulfill": "fulfilled", "pause": "paused", "archive": "archived"}[act]
            existing = await get_wish(conn, st.sealer, slug or title)
            if not existing:
                if not title:
                    raise ValueError("未找到对应心愿单，请提供 slug 或 title")
                w = await upsert_wish(
                    conn,
                    st.sealer,
                    slug=slug,
                    kind=kind,
                    title=title,
                    status=mapped,
                    note=note,
                    hit_summary=hit_summary,
                    evidence_refs=evidence_refs,
                )
                return {"ok": True, "wish": w}
            w = await upsert_wish(
                conn,
                st.sealer,
                slug=existing["slug"],
                kind=existing["kind"],
                title=existing["title"],
                query_hint=query_hint or existing["query_hint"],
                target_price=target_price if target_price is not None else existing["target_price"],
                currency=currency or existing["currency"],
                status=mapped,
                note=note,
                hit_summary=hit_summary,
                evidence_refs=evidence_refs,
            )
            return {"ok": True, "wish": w}
    raise ValueError("op 只能是 list、track、hit、fulfill、pause 或 archive")


_SECRET_VAULT_NAME_RE = chat_interact.SECRET_VAULT_NAME_RE
_WIDGET_STYLES = chat_interact.WIDGET_STYLES
build_widget_card = chat_interact.build_widget_card
build_secret_request_card = chat_interact.build_secret_request_card


def resolve_goto_posture(raw: str, *, lens: str = "", track: str = "") -> dict[str, Any]:
    """把虹夏说的页面名收成前端 resolvePosture 能认的目标。非法则抛 ValueError。"""

    text = (raw or "").strip().lower()
    label_map = {v: k for k, v in presence.POSTURE_LABELS.items()}
    # 口语别名（不扩权限，只帮她对准顶栏页）
    aliases = {
        "听歌": "music", "画室": "music", "音乐": "music",
        "看图": "gallery", "壁纸": "gallery", "鉴赏": "gallery",
        "放映": "cinema", "电影": "cinema", "片子": "cinema",
        "台面": "desk", "主页": "desk", "当下": "desk",
        "自留地": "sanctuary", "聊天": "talk", "对话": "talk",
        "画桌": "atelier", "工坊": "workshop", "工作台": "workshop", "t3": "workshop",
        "日历": "calendar", "邮箱": "mail", "复盘": "review",
        "经济": "economy", "项目": "projects", "机器": "fleet", "算力": "fleet",
        "煤炉": "economy", "账本": "economy",
    }
    if text in aliases:
        text = aliases[text]
    elif text in label_map:
        text = label_map[text]
    # 与 space-shell resolvePosture 对齐
    if text in ("ask", "talk-old"):
        text = "talk"
    if text == "rhythm":
        text = "review"
    if text in ("mercari", "ledger"):
        track = track or ("partner" if text == "mercari" else "personal")
        text = "economy"
    if text == "observatory":
        # 旧全景：按透镜落到具体顶栏页
        lens_l = (lens or "").strip().lower()
        if lens_l in ("finance", "收支"):
            text = "economy"
        elif lens_l in ("rhythm", "身心"):
            text = "review"
        elif lens_l in ("projects", "主线", "fleet", "算力"):
            text = "projects" if lens_l in ("projects", "主线") else "fleet"
        else:
            text = "economy"
    if text not in presence.VALID_POSTURES:
        raise ValueError(f"不知道要去哪一页：{raw or '（空）'}。可用：{', '.join(presence.VALID_POSTURES)}")
    out: dict[str, Any] = {"posture": text}
    if track:
        out["track"] = str(track).strip()[:24]
    if lens:
        out["lens"] = str(lens).strip()[:40]
    return out


async def nijika_stage_goto(
    st: Any,
    *,
    posture: str,
    track: str = "",
    lens: str = "",
    tab: str = "",
    date: str = "",
    slug: str = "",
    thread_id: str = "",
    env_id: str = "",
    work_id: int = 0,
    version_id: int = 0,
    message_id: str = "",
    session_id: int = 0,
    item_id: int = 0,
    project: str = "",
    wait_s: float = 2.5,
) -> dict[str, Any]:
    """发布 space_action navigate，短等 presence 对齐后返回回执。

    date / slug / thread_id / work_id / message_id / session_id 只作安全指针，不带金额备注。
    """
    import asyncio
    import re
    import uuid


    target = resolve_goto_posture(posture, lens=lens, track=track)
    action_id = str(uuid.uuid4())
    day = str(date or "").strip()
    if day and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        day = ""
    clean_slug = re.sub(r"[^a-zA-Z0-9_.-]", "", str(slug or "").strip())[:100]
    clean_tid = re.sub(r"[^a-zA-Z0-9_.-]", "", str(thread_id or "").strip())[:100]
    clean_env = re.sub(r"[^a-zA-Z0-9_.-]", "", str(env_id or "").strip())[:100]
    clean_mid = re.sub(r"[^a-zA-Z0-9_:.-]", "", str(message_id or "").strip())[:100]
    clean_proj = str(project or "").strip()[:60]
    wid = int(work_id) if isinstance(work_id, int) or str(work_id).isdigit() else 0
    vid = int(version_id) if isinstance(version_id, int) or str(version_id).isdigit() else 0
    sid = int(session_id) if isinstance(session_id, int) or str(session_id).isdigit() else 0
    iid = int(item_id) if isinstance(item_id, int) or str(item_id).isdigit() else 0
    payload = {
        "op": "navigate",
        "action_id": action_id,
        "posture": target["posture"],
        **({k: target[k] for k in ("track", "lens") if k in target}),
        **({"tab": str(tab).strip()[:40]} if tab else {}),
        **({"date": day} if day else {}),
        **({"slug": clean_slug} if clean_slug else {}),
        **({"thread_id": clean_tid} if (clean_tid and target["posture"] == "workshop") else {}),
        **({"env_id": clean_env} if (clean_env and target["posture"] == "workshop") else {}),
        **({"work_id": wid} if (wid > 0 and target["posture"] == "atelier") else {}),
        **({"version_id": vid} if (vid > 0 and target["posture"] == "atelier") else {}),
        **({"message_id": clean_mid} if (clean_mid and target["posture"] == "mail") else {}),
        **({"session_id": sid} if (sid > 0 and target["posture"] == "review") else {}),
        **({"item_id": iid} if (iid > 0 and target["posture"] == "projects") else {}),
        **({"project": clean_proj} if (clean_proj and target["posture"] == "projects") else {}),
    }
    streams.publish_space_event("space_action", payload)
    confirmed = False
    presence_snap: dict[str, Any] = {}
    deadline = asyncio.get_running_loop().time() + max(0.0, min(float(wait_s or 0), 5.0))
    while asyncio.get_running_loop().time() < deadline:
        async with st.pool.acquire() as conn:
            presence_snap = await presence.get_presence(conn)
        if (
            not presence_snap.get("stale")
            and str(presence_snap.get("posture") or "") == target["posture"]
        ):
            confirmed = True
            break
        await asyncio.sleep(0.25)
    return {
        "ok": True,
        "pushed": True,
        "confirmed": confirmed,
        "action_id": action_id,
        "target": target,
        "presence": {
            "posture": presence_snap.get("posture"),
            "posture_label": presence_snap.get("posture_label"),
            "stale": presence_snap.get("stale"),
            "updated_at": presence_snap.get("updated_at"),
        },
        "note": (
            "页面已切过去"
            if confirmed
            else "已发给开着的箱庭页面；他还没报到目标页（可能没开着、或切页稍慢）"
        ),
    }


async def _scoped_who_for_stage(conn: asyncpg.Connection, st: Any, who: Principal, explicit_run_id: int | None) -> Principal:
    from . import nijika_mcp
    return await nijika_mcp.scoped_principal(conn, st, who, explicit_run_id=explicit_run_id)


async def nijika_stage_op(
    st: Any,
    who: Principal,
    *,
    op: str,
    cartridge_id: str = "",
    locked: bool | None = None,
    name: str = "",
    subtitle: str = "",
    tokens: dict[str, Any] | None = None,
    css_vars: dict[str, Any] | None = None,
    reason_note: str = "",
    prompt: str = "",
    size: str = "1536x1024",
    drawing_id: int = 0,
    posture: str = "",
    track: str = "",
    lens: str = "",
    tab: str = "",
) -> dict[str, Any]:
    if not can_nijika(who):
        raise PermissionError(f"403 {NIJIKA_SCOPE_HINT}")
    act = (op or "").strip().lower()
    if act == "say":
        from . import nijika_bridge
        bag = tokens if isinstance(tokens, dict) else {}
        spoken_raw = (prompt or "").strip() or (reason_note or "").strip() or str(bag.get("text") or "").strip()
        if not spoken_raw:
            raise ValueError("say 需要提供要告知的一句话（prompt 或 reason_note）")
        req_run = bag.get("run_id")
        async with st.pool.acquire() as conn:
            rid = int(req_run) if isinstance(req_run, int) and req_run > 0 else await nijika_bridge.get_busy_run_id(conn)
        said = nijika_bridge.push_live_beat(getattr(st, "brain", None), rid, spoken_raw)
        return {"ok": True, "run_id": rid, "said": said}
    if act == "widget":
        from . import nijika_bridge
        bag = tokens if isinstance(tokens, dict) else {}
        card = build_widget_card(
            prompt=(prompt or "").strip() or str(bag.get("prompt") or name or "").strip(),
            options=bag.get("options"),
            questions=bag.get("questions"),
            mode=str(bag.get("mode") or ""),
            multi=bool(bag.get("multi")),
            presentation=str(bag.get("presentation") or ""),
            card_id=str(bag.get("id") or cartridge_id or ""),
            help_text=(subtitle or "").strip() or str(bag.get("help_text") or reason_note or ""),
            allow_custom=bool(bag.get("allow_custom", True)),
            dismiss_on_move_on=bool(bag.get("dismiss_on_move_on", True)),
        )
        req_run = bag.get("run_id") if who.kind == "owner" else None
        async with st.pool.acquire() as conn:
            eff_who = await _scoped_who_for_stage(conn, st, who, req_run if isinstance(req_run, int) else None)
            if not eff_who.can("write"):
                raise PermissionError("403 需要 write 作用域才能挂载交互卡片")
            rid = int(req_run) if isinstance(req_run, int) and req_run > 0 else await nijika_bridge.get_busy_run_id(conn)
            saved = await nijika_bridge.push_inline_card(
                conn, st.sealer, getattr(st, "brain", None), rid, card, caller_kind=who.kind,
            )
        return {"ok": True, "run_id": rid, "widget": saved}
    if act == "secret_request":
        from . import nijika_bridge
        bag = tokens if isinstance(tokens, dict) else {}
        sec_label = (name or "").strip() or (prompt or "").strip() or str(bag.get("label") or "").strip()
        sec_name = str(bag.get("name") or bag.get("secret_name") or cartridge_id or "").strip()
        card = build_secret_request_card(
            label=sec_label,
            secret_name=sec_name,
            card_id=str(bag.get("id") or ""),
            description=(subtitle or "").strip() or str(bag.get("description") or reason_note or ""),
            placeholder=str(bag.get("placeholder") or ""),
            url=str(bag.get("url") or ""),
            multiline=bool(bag.get("multiline")),
            allow_save=bool(bag.get("allow_save", True)),
            default_save=bool(bag.get("default_save", False)),
        )
        req_run = bag.get("run_id") if who.kind == "owner" else None
        async with st.pool.acquire() as conn:
            eff_who = await _scoped_who_for_stage(conn, st, who, req_run if isinstance(req_run, int) else None)
            if not eff_who.can("sealed") or not eff_who.can("write"):
                raise PermissionError("403 需要 write 与 sealed 作用域才能发起密钥录入卡")
            rid = int(req_run) if isinstance(req_run, int) and req_run > 0 else await nijika_bridge.get_busy_run_id(conn)
            saved = await nijika_bridge.push_inline_card(
                conn, st.sealer, getattr(st, "brain", None), rid, card, caller_kind=who.kind,
            )
        return {
            "ok": True,
            "run_id": rid,
            "secret_request": saved,
            "note": "已向对话流发送脱敏密码框；用户提交后密文直存箱庭保险箱，明文不进对话与日志。",
        }
    if act == "goto":
        # posture 可放参数；没写时从 cartridge_id / tokens.posture / prompt 读（少加工具名）
        bag = tokens if isinstance(tokens, dict) else {}
        want = (
            (posture or "").strip()
            or (cartridge_id or "").strip()
            or str(bag.get("posture") or bag.get("page") or "").strip()
            or (prompt or "").strip()
        )
        return await nijika_stage_goto(
            st,
            posture=want,
            track=track or str(bag.get("track") or ""),
            lens=lens or str(bag.get("lens") or ""),
            tab=tab or str(bag.get("tab") or ""),
            date=str(bag.get("date") or ""),
            slug=str(bag.get("slug") or bag.get("creation_id") or ""),
            thread_id=str(bag.get("thread_id") or bag.get("thread") or ""),
            env_id=str(bag.get("env_id") or bag.get("env") or ""),
            work_id=int(bag.get("work_id") or bag.get("workId") or 0) if str(bag.get("work_id") or bag.get("workId") or "").isdigit() else 0,
            version_id=int(bag.get("version_id") or bag.get("versionId") or 0) if str(bag.get("version_id") or bag.get("versionId") or "").isdigit() else 0,
            message_id=str(bag.get("message_id") or bag.get("messageId") or ""),
            session_id=int(bag.get("session_id") or bag.get("sessionId") or 0) if str(bag.get("session_id") or bag.get("sessionId") or "").isdigit() else 0,
            item_id=int(bag.get("item_id") or bag.get("itemId") or 0) if str(bag.get("item_id") or bag.get("itemId") or "").isdigit() else 0,
            project=str(bag.get("project") or ""),
        )
    if act == "rollback_wallpaper":
        async with st.pool.acquire() as conn:
            return await space_wallpaper.rollback_image(conn, actor=who.actor)
    if act == "set_wallpaper":
        bag = tokens if isinstance(tokens, dict) else {}
        atl_id = int(bag.get("atelier_image_id") or bag.get("image_id") or 0) if str(bag.get("atelier_image_id") or bag.get("image_id") or "").isdigit() else 0
        draw_id = int(drawing_id or bag.get("drawing_id") or 0) if str(drawing_id or bag.get("drawing_id") or "").isdigit() else 0
        if atl_id > 0:
            async with st.pool.acquire() as conn:
                return await atelier.mount(conn, atl_id, actor=who.actor, state=st)
        if draw_id > 0:
            return await nijika_drawings.stage_drawing_op(
                st, who, op="mount_drawing", drawing_id=draw_id, note=reason_note, tokens=bag,
            )
        raise ValueError("set_wallpaper 需要传 tokens.atelier_image_id 或 drawing_id")
    if act in nijika_drawings.DRAWING_OPS:
        return await nijika_drawings.stage_drawing_op(
            st, who, op=op, prompt=prompt, size=size, note=reason_note,
            drawing_id=drawing_id, tokens=tokens if isinstance(tokens, dict) else None,
        )
    if act == "generate_wallpaper":
        return await space_wallpaper.generate_wallpaper(
            st,
            prompt=prompt,
            size=size,
            tokens=tokens if isinstance(tokens, dict) else None,
            actor=who.actor,
        )
    actor = "owner" if who.kind == "owner" else "nijika"
    async with st.pool.acquire() as conn:
        return await stage_op(
            conn,
            op=op,
            cartridge_id=cartridge_id,
            actor=actor,
            locked=locked,
            name=name,
            subtitle=subtitle,
            tokens=tokens,
            css_vars=css_vars,
            reason_note=reason_note,
        )


# ---------- 共享脉冲（Companion Pulse）与本地日程一键撤销 ----------


# 完整覆盖 Hibi 授权的 32 类 Apple Health 指标及常用中英文别名：
# 值结构：(canonical_metric, label_zh, category_zh, default_unit_zh, combine_kind_zh)
_HEALTH_METRIC_SPECS: tuple[tuple[tuple[str, ...], tuple[str, str, str, str, str]], ...] = (
    # 一、睡眠与恢复（4 类核心 + 正念/卧床扩展）
    (("sleep_hours", "sleep", "sleep_analysis", "睡眠", "睡眠时长"), ("sleep_hours", "睡眠时长", "睡眠与恢复", "小时", "睡眠")),
    (("in_bed", "卧床时间", "卧床时长"), ("in_bed", "卧床时间", "睡眠与恢复", "小时", "卧床时间")),
    (("sleeping_wrist_temperature", "wrist_temperature", "睡眠手腕温度"), ("sleeping_wrist_temperature", "睡眠手腕温度", "睡眠与恢复", "°C", "睡眠手腕温度")),
    (("breathing_disturbances", "呼吸紊乱", "夜间呼吸紊乱"), ("breathing_disturbances", "夜间呼吸紊乱", "睡眠与恢复", "次/时", "呼吸紊乱")),
    (("respiratory_rate", "呼吸频率"), ("respiratory_rate", "呼吸频率", "睡眠与恢复", "次/分", "呼吸频率")),
    (("mindful_minutes", "mindfulness", "apple_mindful_session", "正念", "正念时长"), ("mindful_minutes", "正念时长", "睡眠与恢复", "分钟", "正念时长")),
    # 二、心肺与体征（9 类核心）
    (("heart_rate_variability", "hrv", "heart_rate_variability_sdnn", "心率变异性"), ("heart_rate_variability", "心率变异性", "心肺与体征", "ms", "心率变异性")),
    (("resting_heart_rate", "resting_hr", "静息心率"), ("resting_heart_rate", "静息心率", "心肺与体征", "bpm", "静息心率")),
    (("heart_rate", "心率", "实时心率"), ("heart_rate", "心率", "心肺与体征", "bpm", "心率")),
    (("walking_heart_rate_average", "步行平均心率"), ("walking_heart_rate_average", "步行平均心率", "心肺与体征", "bpm", "步行平均心率")),
    (("oxygen_saturation", "spo2", "blood_oxygen", "血氧", "血氧饱和度"), ("oxygen_saturation", "血氧饱和度", "心肺与体征", "%", "血氧")),
    (("vo2_max", "cardio_fitness", "最大摄氧量"), ("vo2_max", "最大摄氧量", "心肺与体征", "ml/kg·min", "最大摄氧量")),
    (("blood_pressure_systolic", "systolic", "血压收缩", "收缩压"), ("blood_pressure_systolic", "收缩压", "心肺与体征", "mmHg", "血压收缩")),
    (("blood_pressure_diastolic", "diastolic", "血压舒张", "舒张压"), ("blood_pressure_diastolic", "舒张压", "心肺与体征", "mmHg", "血压舒张")),
    (("body_temperature", "体温"), ("body_temperature", "体温", "心肺与体征", "°C", "体温")),
    # 三、日常活动与步态（6 类核心 + 步态/站立扩展）
    (("steps", "step_count", "步数"), ("steps", "步数", "日常活动", "步", "步数")),
    (("walking_running_distance", "distance_walking_running", "步行跑步距离"), ("walking_running_distance", "步行跑步距离", "日常活动", "km", "步行跑步距离")),
    (("flights_climbed", "爬楼层数"), ("flights_climbed", "爬楼层数", "日常活动", "层", "爬楼层数")),
    (("active_energy", "active_energy_burned", "活动能量"), ("active_energy", "活动能量", "日常活动", "kcal", "活动能量")),
    (("exercise_minutes", "exercise", "apple_exercise_time", "exercise_time", "运动", "运动时长"), ("exercise_minutes", "运动时长", "日常活动", "分钟", "运动")),
    (("workout", "workouts", "体能训练"), ("workout", "体能训练", "日常活动", "分钟", "体能训练")),
    (("stand_hours", "apple_stand_hour", "站立小时"), ("stand_hours", "站立小时", "日常活动", "小时", "站立小时")),
    (("apple_stand_time", "站立时间", "站立时长"), ("apple_stand_time", "站立时间", "日常活动", "分钟", "站立时间")),
    (("cycling_distance", "distance_cycling", "骑行距离"), ("cycling_distance", "骑行距离", "日常活动", "km", "骑行距离")),
    (("running_speed", "跑步速度"), ("running_speed", "跑步速度", "日常活动", "km/h", "跑步速度")),
    (("running_power", "跑步功率"), ("running_power", "跑步功率", "日常活动", "W", "跑步功率")),
    (("handwashing", "洗手时长"), ("handwashing", "洗手时长", "身心与环境", "秒", "洗手时长")),
    (("toothbrushing", "刷牙时长"), ("toothbrushing", "刷牙时长", "身心与环境", "秒", "刷牙时长")),
    (("dietary_caffeine", "caffeine", "咖啡因"), ("dietary_caffeine", "咖啡因", "身体与代谢", "mg", "咖啡因")),
    (("basal_energy", "basal_energy_burned", "resting_energy", "静息能量", "基础代谢"), ("basal_energy", "静息能量", "日常活动", "kcal", "静息能量")),
    (("walking_speed", "步行速度"), ("walking_speed", "步行速度", "日常活动", "km/h", "步行速度")),
    (("walking_step_length", "步行步长"), ("walking_step_length", "步行步长", "日常活动", "cm", "步行步长")),
    (("walking_asymmetry", "walking_asymmetry_percentage", "步行不对称性"), ("walking_asymmetry", "步行不对称度", "日常活动", "%", "步行不对称性")),
    (("walking_double_support", "walking_double_support_percentage", "双脚支撑时间"), ("walking_double_support", "双脚支撑占比", "日常活动", "%", "双脚支撑时间")),
    (("six_minute_walk", "six_minute_walk_test_distance", "六分钟步行距离"), ("six_minute_walk", "六分钟步行距离", "日常活动", "m", "六分钟步行距离")),
    (("stair_ascent_speed", "上楼速度"), ("stair_ascent_speed", "上楼速度", "日常活动", "m/s", "上楼速度")),
    (("stair_descent_speed", "下楼速度"), ("stair_descent_speed", "下楼速度", "日常活动", "m/s", "下楼速度")),
    # 四、身体与代谢（2 类核心 + 体脂/水分扩展）
    (("weight", "weight_body_mass", "body_mass", "体重"), ("weight", "体重", "身体与代谢", "kg", "体重")),
    (("blood_glucose", "glucose", "血糖"), ("blood_glucose", "血糖", "身体与代谢", "mmol/L", "血糖")),
    (("body_fat_percentage", "body_fat", "体脂率"), ("body_fat_percentage", "体脂率", "身体与代谢", "%", "体脂率")),
    (("bmi", "body_mass_index", "身体质量指数"), ("bmi", "身体质量指数", "身体与代谢", "", "身体质量指数")),
    (("lean_body_mass", "去脂体重"), ("lean_body_mass", "去脂体重", "身体与代谢", "kg", "去脂体重")),
    (("waist_circumference", "腰围"), ("waist_circumference", "腰围", "身体与代谢", "cm", "腰围")),
    (("dietary_water", "water", "饮水量", "喝水"), ("dietary_water", "饮水量", "身体与代谢", "mL", "饮水量")),
    (("dietary_energy", "dietary_energy_consumed", "膳食能量", "摄入热量"), ("dietary_energy", "摄入热量", "身体与代谢", "kcal", "膳食能量")),
    # 五、身心与环境（4 类核心）
    (("time_in_daylight", "daylight", "日光下时间"), ("time_in_daylight", "日光下时间", "身心与环境", "分钟", "日光下时间")),
    (("environmental_audio_exposure", "环境音量"), ("environmental_audio_exposure", "环境音量", "身心与环境", "dB", "环境音量")),
    (("headphone_audio_exposure", "耳机音量"), ("headphone_audio_exposure", "耳机音量", "身心与环境", "dB", "耳机音量")),
    (("state_of_mind", "mood", "心情", "当刻心情"), ("state_of_mind", "当刻心情", "身心与环境", "愉悦度", "心情")),
    # 六、健康异常提醒（7 类核心，凑齐并超越 Hibi 全部 32 类指标！）
    (("alert_high_heart_rate", "high_heart_rate_event", "心率过高提醒"), ("alert_high_heart_rate", "心率过高提醒", "健康提醒", "次", "心率过高提醒")),
    (("alert_low_heart_rate", "low_heart_rate_event", "心率过低提醒"), ("alert_low_heart_rate", "心率过低提醒", "健康提醒", "次", "心率过低提醒")),
    (("alert_irregular_rhythm", "irregular_rhythm_event", "心律不齐提醒"), ("alert_irregular_rhythm", "心律不齐提醒", "健康提醒", "次", "心律不齐提醒")),
    (("alert_sleep_apnea", "sleep_apnea_event", "睡眠呼吸暂停提醒"), ("alert_sleep_apnea", "睡眠呼吸暂停提醒", "健康提醒", "次", "睡眠呼吸暂停提醒")),
    (("alert_low_cardio_fitness", "low_cardio_fitness_event", "心肺适能偏低提醒"), ("alert_low_cardio_fitness", "心肺适能偏低提醒", "健康提醒", "次", "心肺适能偏低提醒")),
    (("alert_environmental_audio", "environmental_audio_event", "环境噪音过大提醒"), ("alert_environmental_audio", "环境噪音提醒", "健康提醒", "次", "环境噪音过大提醒")),
    (("alert_headphone_audio", "headphone_audio_event", "耳机音量过大提醒"), ("alert_headphone_audio", "耳机音量提醒", "健康提醒", "次", "耳机音量过大提醒")),
)

HEALTH_METRIC_CATALOG: dict[str, tuple[str, str, str, str, str]] = {
    alias.lower(): spec
    for aliases, spec in _HEALTH_METRIC_SPECS
    for alias in aliases
}

_METRIC_CATEGORY_ORDER: dict[str, int] = {
    "睡眠与恢复": 0,
    "心肺与体征": 1,
    "日常活动": 2,
    "身体与代谢": 3,
    "身心与环境": 4,
    "健康提醒": 5,
    "其他体征": 6,
}

_UNKNOWN_METRIC_TOKEN_ZH: dict[str, str] = {
    "heart": "心率",
    "rate": "频率",
    "pulse": "脉搏",
    "sleep": "睡眠",
    "deep": "深睡",
    "rem": "快速眼动",
    "core": "核心",
    "awake": "清醒",
    "blood": "血液",
    "pressure": "血压",
    "oxygen": "血氧",
    "glucose": "血糖",
    "sugar": "血糖",
    "temperature": "温度",
    "temp": "温度",
    "wrist": "手腕",
    "skin": "皮肤",
    "body": "身体",
    "mass": "质量",
    "weight": "体重",
    "fat": "体脂",
    "water": "水分",
    "hydration": "水分",
    "energy": "能量",
    "calories": "热量",
    "calorie": "热量",
    "active": "活动",
    "resting": "静息",
    "basal": "基础",
    "walking": "步行",
    "running": "跑步",
    "cycling": "骑行",
    "swimming": "游泳",
    "distance": "距离",
    "speed": "速度",
    "pace": "配速",
    "cadence": "步频",
    "stride": "步幅",
    "step": "步",
    "steps": "步数",
    "stair": "楼梯",
    "flights": "楼层",
    "stand": "站立",
    "time": "时长",
    "duration": "时长",
    "hours": "小时",
    "minutes": "分钟",
    "audio": "音量",
    "noise": "噪音",
    "exposure": "暴露",
    "daylight": "日光",
    "uv": "紫外线",
    "recovery": "恢复",
    "cardio": "心肺",
    "vascular": "血管",
    "age": "年龄",
    "stress": "压力",
    "alert": "提醒",
    "event": "事件",
    "average": "平均",
    "avg": "平均",
    "max": "最高",
    "min": "最低",
    "daily": "每日",
    "night": "夜间",
}

_UNIT_ZH_ALIASES: dict[str, str] = {
    "hr": "小时",
    "hrs": "小时",
    "hour": "小时",
    "hours": "小时",
    "h": "小时",
    "min": "分钟",
    "mins": "分钟",
    "minute": "分钟",
    "minutes": "分钟",
    "count": "次",
    "counts": "次",
    "steps": "步",
    "degc": "°C",
    "celsius": "°C",
    "percent": "%",
    "dbaspl": "dB",
}


def resolve_health_metric_meta(raw_kind: str, raw_unit: str = "") -> tuple[str, str, str, str, str]:
    """将数据库里的 `health_metrics.kind` 映射为 `(metric, label, category, unit, combine_kind)`。
    未知新指标也会优雅转成无下划线中文名称，绝不裸露英文 `snake_case`。"""
    cleaned = (raw_kind or "").strip()
    hit = HEALTH_METRIC_CATALOG.get(cleaned.lower())
    if hit is not None:
        metric, label, cat, default_unit, combine_kind = hit
        u_clean = (raw_unit or "").strip()
        if u_clean:
            norm_u = _UNIT_ZH_ALIASES.get(u_clean.lower(), u_clean)
            if metric == "steps" and norm_u in ("次", "count"):
                norm_u = "步"
        else:
            norm_u = default_unit
        return metric, label, cat, norm_u, combine_kind

    # 若本身已是纯中文名称，直接使用并清理特殊符号
    slug = re.sub(r"[^a-z0-9]+", "_", cleaned.lower()).strip("_") or f"custom_{abs(hash(cleaned)) % 10000}"
    u_norm = _UNIT_ZH_ALIASES.get((raw_unit or "").strip().lower(), (raw_unit or "").strip())
    if re.search(r"[\u4e00-\u9fff]", cleaned):
        zh_label = re.sub(r"[_#`]+", "", cleaned).strip()[:24] or "身体指标"
        return slug, zh_label, "其他体征", u_norm, cleaned

    # 未知英文指标（如 custom_vascular_age）：按词根拼出自然中文名，彻底剥离下划线与英文生词
    tokens = [t for t in re.split(r"[_\-\s./]+", cleaned.lower()) if t and t not in ("apple", "hk", "quantity", "type", "identifier", "custom")]
    zh_parts: list[str] = []
    for tok in tokens:
        mapped = _UNKNOWN_METRIC_TOKEN_ZH.get(tok)
        if mapped and (not zh_parts or zh_parts[-1] != mapped):
            zh_parts.append(mapped)
    zh_label = "".join(zh_parts)[:20] if zh_parts else "身体记录项"
    return slug, zh_label, "其他体征", u_norm, cleaned


def _scrub_thought_field(raw: str, *, max_len: int = 360) -> str:
    """仅做空白规整与长度裁剪，不再用正则静默删掉编号、反引号或英文标识符。"""
    s = re.sub(r"[ \t]{2,}", " ", str(raw or "")).strip()
    if len(s) > max_len:
        s = s[: max_len - 1].rstrip() + "…"
    return s


def _open_concern_row_safe(sealer: Sealer, r: asyncpg.Record) -> dict[str, Any]:
    """优先复用 `heart._open(sealer, r)` 解密；若某列在单测中直接写入了明文也能无损读取。"""
    sealed_cols = ("title", "why", "view", "question", "to_say", "waiting_for", "correction")
    all_sealed_or_empty = all(
        (not r.get(col)) or str(r.get(col)).startswith("enc:v1:")
        for col in sealed_cols
    ) and ((not r.get("log")) or str(r.get("log")).startswith("enc:v1:"))
    if all_sealed_or_empty:
        return heart._open(sealer, r)
    return {
        "id": r["id"],
        "key": r["key"],
        "origin": r["origin"],
        "title": _safe_open_str(sealer, r.get("title")),
        "view": _safe_open_str(sealer, r.get("view")),
        "question": _safe_open_str(sealer, r.get("question")),
        "to_say": _safe_open_str(sealer, r.get("to_say")),
        "updated_at": r["updated_at"].isoformat() if r.get("updated_at") else "",
    }


async def _conn_tz(conn: asyncpg.Connection, fallback_tz: str = "Asia/Tokyo") -> ZoneInfo:
    raw = await conn.fetchval("SHOW timezone")
    for cand in (raw, fallback_tz, "Asia/Tokyo"):
        if not cand:
            continue
        try:
            return ZoneInfo(str(cand))
        except (ZoneInfoNotFoundError, ValueError):
            continue
    return ZoneInfo("Asia/Tokyo")


_renewal_cache: dict[str, Any] = {"day": None, "at": 0.0, "items": []}


async def _marked_due_keys(conn, sealer) -> tuple[set[str], set[str]]:
    cur = await conn.fetchrow("SELECT version, created_at, manifest_sealed, actor FROM desk_state WHERE is_current = true")
    rows = await _mark_rows(conn, cur["version"] if cur else 0, cur["created_at"] if cur else None)
    if not rows:
        return set(), set()
    try:
        raw = _json_dict(sealer.open(cur["manifest_sealed"])) if cur and cur["actor"] != "system" else {}
    except SealError:
        return set(), set()  # 台面原件不可读时，独立的到期来源仍可显示。
    # 手摆卡只认封存时附上的凭据，不拿今天的卷宗反推昨天。
    cards = [raw.get("lead_compass"), *(raw.get("curated_cards") or [])]
    manual = desk_marks.project(rows, None)
    sources = [c.get("evidence_refs") for c in cards if isinstance(c, dict) and str(c.get("id") or "") in manual]
    # 自动卷宗在结案后仍可能被改名、换期、移除，不用现在的内容或更新时间猜旧标记。
    sealed = {r["id"] for refs in sources for r in _clean_evidence_refs(refs)
              if r["kind"] == "due" and r["id"].startswith("due:")}
    return sealed, desk_marks.marked_occurrences(rows)


async def read_due_present(conn, sealer, today_d: date, *, nenrin=None, within=DUE_WITHIN_DAYS, now_dt=None):
    muted = await list_dismissed_whispers(conn, sealer, now_dt=now_dt)
    marked, occurrences = await _marked_due_keys(conn, sealer)
    due = await desk_due.project(conn, sealer, today_d, nenrin=nenrin, cache=_renewal_cache, within=within,
                                 dismissed={*muted, *marked}, marked_occurrences=occurrences)
    return {**due, "dismissed_whispers": muted}


async def build_due_soon(conn, sealer, today_d: date, *, nenrin=None, within=DUE_WITHIN_DAYS):
    return (await read_due_present(conn, sealer, today_d, nenrin=nenrin, within=within))["items"]


async def get_companion_pulse(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    today_d: date,
    now_dt: datetime | None = None,
    tz_name: str = "Asia/Tokyo",
) -> dict[str, Any]:
    """组装新空间共享脉冲数据（纯只读查询，100% 兼容 admin 与只读 viewer 会话）。"""
    tz = await _conn_tz(conn, tz_name)
    real_now = now_dt.astimezone(tz) if now_dt is not None else datetime.now(tz)
    if now_dt is None and real_now.date() != today_d:
        window_start = datetime.combine(today_d, time(0, 0), tz)
    else:
        window_start = real_now
    window_end = datetime.combine(today_d + timedelta(days=8), time(0, 0), tz)
    if window_end <= window_start:
        window_end = window_start + timedelta(days=7)

    # 1. upcoming_schedule：未来 7 天（含今天尚未结束）最多 20 条，关联可撤销 schedule_add 记录
    undo_item_by_event_id: dict[str, int] = {}
    if await _table_exists(conn, "butler_items"):
        sched_items = await conn.fetch(
            """SELECT id, status, action, undo
               FROM butler_items
               WHERE status IN ('done', 'accepted')
                 AND (atype = 'schedule_add' OR atype = '')
               ORDER BY id DESC
               LIMIT 250"""
        )
        for bi in sched_items:
            try:
                act_obj = json.loads(_safe_open_str(sealer, bi["action"]) or "{}")
                undo_obj = json.loads(_safe_open_str(sealer, bi["undo"]) or "{}")
            except ValueError:
                continue
            if (
                isinstance(act_obj, dict)
                and act_obj.get("type") == "schedule_add"
                and isinstance(undo_obj, dict)
                and undo_obj.get("type") == "remove_schedule"
                and undo_obj.get("id")
            ):
                ev_id = str(undo_obj["id"])
                undo_item_by_event_id.setdefault(ev_id, int(bi["id"]))

    upcoming_schedule: list[dict[str, Any]] = []
    if await _table_exists(conn, "calendar_events"):
        expanded_cal = (
            await calendar_hub.events_in_window(conn, sealer, window_start, window_end, tz_name=tz.key, all_day_first=False)
        )[:20]
        for cr in expanded_cal:
            ev_id = str(cr["id"])
            matched_undo = undo_item_by_event_id.get(ev_id)
            is_local = cr["account"] == "local"
            upcoming_schedule.append({
                "id": ev_id,
                "title": cr.get("_plain_summary") or _safe_open_str(sealer, cr["summary"]),
                "start_at": cr["start_at"].astimezone(tz).isoformat() if cr["start_at"] else "",
                "end_at": cr["end_at"].astimezone(tz).isoformat() if cr["end_at"] else "",
                "all_day": bool(cr["all_day"]),
                "location": cr["_plain_location"] if "_plain_location" in cr else _safe_open_str(sealer, cr["location"]),
                "is_local": bool(is_local),
                "undo_item_id": matched_undo if is_local else None,
            })

    # 2. nijika_thoughts：concerns 中 open/waiting 且 (origin='self' 或 key LIKE 'thought:%')，解密 + 脱黑话
    nijika_thoughts: list[dict[str, Any]] = []
    if await _table_exists(conn, "concerns"):
        c_rows = await conn.fetch(
            """SELECT * FROM concerns
               WHERE status IN ('open', 'waiting')
                 AND (origin = 'self' OR key LIKE 'thought:%')
                 AND coalesce(user_mark, '') <> 'mute'
               ORDER BY updated_at DESC, id DESC
               LIMIT 8"""
        )
        for cr in c_rows:
            opened = _open_concern_row_safe(sealer, cr)
            nijika_thoughts.append({
                "id": int(opened["id"]),
                "key": str(opened["key"] or ""),
                "origin": str(opened["origin"] or "self"),
                "title": _scrub_thought_field(opened.get("title") or "", max_len=120),
                "view": _scrub_thought_field(opened.get("view") or "", max_len=360),
                "question": _scrub_thought_field(opened.get("question") or "", max_len=240),
                "to_say": _scrub_thought_field(opened.get("to_say") or "", max_len=300),
                "updated_at": str(opened.get("updated_at") or ""),
            })

    # 3. hit_wishes：wishes 中 status = 'hit' 最多 6 条
    hit_wishes: list[dict[str, Any]] = []
    if await _table_exists(conn, "wishes"):
        w_rows = await conn.fetch(
            """SELECT * FROM wishes
               WHERE status = 'hit'
               ORDER BY coalesce(hit_at, updated_at) DESC, id DESC
               LIMIT 6"""
        )
        for wr in w_rows:
            hit_wishes.append({
                "id": int(wr["id"]),
                "slug": str(wr["slug"]),
                "title": str(wr["title"]),
                "target_price": _num_or_int(wr["target_price"]),
                "current_price": _extract_wish_current_price(wr),
                "currency": str(wr["currency"] or "JPY"),
                "hit_summary": sanitize_plain_text(wr["hit_summary"] or "", max_len=180),
                "url": _extract_wish_url_from_row(wr, sealer),
            })

    # 4. health_highlights：仅聚合 health_metrics 中实际有数据的指标，绝不返回空指标、绝不伪造 0！
    health_highlights: list[dict[str, Any]] = []
    if await _table_exists(conn, "health_metrics"):
        h_rows = await conn.fetch(
            """WITH ranked_days AS (
                   SELECT DISTINCT kind, on_date FROM health_metrics
               ),
               top_days AS (
                   SELECT kind, on_date,
                          row_number() OVER (PARTITION BY kind ORDER BY on_date DESC) AS rn
                   FROM ranked_days
               )
               SELECT m.kind, m.on_date, m.value, m.unit, m.source, m.updated_at
               FROM health_metrics m
               JOIN top_days t ON t.kind = m.kind AND t.on_date = m.on_date
               WHERE t.rn <= 7
               ORDER BY m.kind, m.on_date ASC, m.id ASC"""
        )
        grouped: dict[str, dict[str, Any]] = {}
        for hr in h_rows:
            if hr["value"] is None:
                continue
            metric, label, category, norm_unit, combine_kind = resolve_health_metric_meta(hr["kind"], hr["unit"] or "")
            bucket = grouped.setdefault(
                metric,
                {
                    "metric": metric,
                    "label": label,
                    "category": category,
                    "default_unit": norm_unit,
                    "combine_kind": combine_kind,
                    "days": {},
                    "latest_recorded_at": None,
                    "latest_date": None,
                },
            )
            d_key: date = hr["on_date"]
            bucket["days"].setdefault(d_key, []).append(hr)
            rec_ts: datetime | None = hr["updated_at"]
            if bucket["latest_date"] is None or d_key >= bucket["latest_date"]:
                bucket["latest_date"] = d_key
                if rec_ts is not None:
                    if bucket["latest_recorded_at"] is None or rec_ts >= bucket["latest_recorded_at"]:
                        bucket["latest_recorded_at"] = rec_ts
                if norm_unit:
                    bucket["default_unit"] = norm_unit

        for metric_key, bucket in grouped.items():
            sorted_dates = sorted(bucket["days"].keys())[-7:]
            if not sorted_dates:
                continue
            trend_vals: list[int | float] = []
            latest_val: int | float = 0
            latest_unit: str = bucket["default_unit"]
            for d_key in sorted_dates:
                day_val, day_unit = domains.combine_day(bucket["combine_kind"], bucket["days"][d_key])
                num_val = _num_or_int(day_val)
                assert num_val is not None
                trend_vals.append(num_val)
                latest_val = num_val
                if day_unit:
                    _, _, _, resolved_u, _ = resolve_health_metric_meta(metric_key, day_unit)
                    if resolved_u:
                        latest_unit = resolved_u
            rec_at = (
                bucket["latest_recorded_at"].astimezone(tz).isoformat()
                if bucket["latest_recorded_at"] is not None
                else sorted_dates[-1].isoformat()
            )
            health_highlights.append({
                "metric": metric_key,
                "label": bucket["label"],
                "category": bucket["category"],
                "value": latest_val,
                "unit": latest_unit,
                "recorded_at": rec_at,
                "trend_7d": trend_vals,
            })

        health_highlights.sort(
            key=lambda item: (_METRIC_CATEGORY_ORDER.get(item["category"], 99), item["metric"])
        )

    return {
        "ok": True,
        "upcoming_schedule": upcoming_schedule,
        "nijika_thoughts": nijika_thoughts,
        "hit_wishes": hit_wishes,
        "health_highlights": health_highlights,
    }


async def undo_local_schedule_item(
    conn: asyncpg.Connection,
    env: actions.Env,
    undo_item_id: int,
    who: Principal | str = "user",
) -> dict[str, Any]:
    """在单事务中校验 `butler_items` 确为 `schedule_add` 后调用 `items.undo` 撤回本地日程。"""
    if isinstance(who, str):
        principal = Principal(kind="owner", name=who, scopes=frozenset({"read", "write", "sealed"}), via="web")
    else:
        principal = who
    if principal.via == "viewer" or not viewer.writes_allowed():
        raise PermissionError("只读旁观会话不能撤回日程")
    if isinstance(undo_item_id, bool) or not isinstance(undo_item_id, int) or undo_item_id <= 0:
        raise ValueError("需要提供有效的正整数 undo_item_id")

    async with conn.transaction():
        r = await conn.fetchrow("SELECT id, atype, action FROM butler_items WHERE id = $1 FOR UPDATE", undo_item_id)
        if r is None:
            raise butler_items.ItemError("没有找到对应的日程记录")
        try:
            act_obj = json.loads(env.sealer.open(r["action"]) or "{}")
        except ValueError:
            act_obj = {}
        is_schedule = r["atype"] == "schedule_add" or (isinstance(act_obj, dict) and act_obj.get("type") == "schedule_add")
        if not is_schedule:
            raise ValueError("该记录不是本地日程新增项，不能在此撤回")
        item = await butler_items.undo(conn, env, undo_item_id, principal)
    return {"ok": True, "item": item}


# ---------- Starlette HTTP 路由挂载 ----------


def build_routes(
    *,
    api_wrap: Callable[..., Any],
    state: Any,
    body_fn: Callable[[Request], Any],
    json_fn: Callable[[int, Any], Response],
    today_fn: Callable[[], date],
) -> list[Route]:
    @api_wrap("read")
    async def api_space_desk_get(request: Request, who: Principal) -> Response:
        async with state.pool.acquire() as conn:
            snap = await get_desk_snapshot(conn, state.sealer, today_d=today_fn())
        return json_fn(200, snap)

    @api_wrap("write")
    async def api_space_desk_post(request: Request, who: Principal) -> Response:
        b = await body_fn(request)
        manifest = b.get("manifest") if isinstance(b.get("manifest"), dict) else b
        actor = "owner" if who.kind == "owner" else "nijika"
        try:
            async with state.pool.acquire() as conn:
                snap = await update_desk_manifest(
                    conn,
                    state.sealer,
                    manifest=manifest,
                    mode=str(b.get("mode") or "morning"),
                    reason_note=str(b.get("reason_note") or ""),
                    actor=actor,
                    cartridge_slug=str(b.get("cartridge") or b.get("cartridge_id") or "") or None,
                    today_d=today_fn(),
                )
        except ValueError as exc:
            return json_fn(400, {"ok": False, "detail": str(exc)})
        return json_fn(200, snap)

    @api_wrap("write")
    async def api_space_desk_rollback(request: Request, who: Principal) -> Response:
        b = await body_fn(request) if request.headers.get("content-length") not in (None, "0") else {}
        target_ver = b.get("target_version") if isinstance(b, dict) else None
        try:
            async with state.pool.acquire() as conn:
                snap = await rollback_desk(
                    conn,
                    state.sealer,
                    target_version=int(target_ver) if target_ver is not None else None,
                    today_d=today_fn(),
                )
        except ValueError as exc:
            return json_fn(409, {"ok": False, "detail": str(exc)})
        return json_fn(200, snap)

    @api_wrap("read")
    async def api_space_stage_get(request: Request, who: Principal) -> Response:
        async with state.pool.acquire() as conn:
            out = await stage_op(conn, op="list", actor="owner" if who.kind == "owner" else "nijika")
        return json_fn(200, out)

    @api_wrap("write")
    async def api_space_stage_post(request: Request, who: Principal) -> Response:
        b = await body_fn(request)
        op = str(b.get("op") or "mount")
        cid = str(b.get("cartridge_id") or b.get("slug") or b.get("cartridge") or "")
        actor = "owner" if who.kind == "owner" else "nijika"
        try:
            async with state.pool.acquire() as conn:
                out = await stage_op(
                    conn,
                    op=op,
                    cartridge_id=cid,
                    actor=actor,
                    locked=b.get("locked") if isinstance(b.get("locked"), bool) else None,
                    name=str(b.get("name") or ""),
                    subtitle=str(b.get("subtitle") or ""),
                    tokens=b.get("tokens") if isinstance(b.get("tokens"), dict) else None,
                    css_vars=b.get("css_vars") if isinstance(b.get("css_vars"), dict) else None,
                    reason_note=str(b.get("reason_note") or ""),
                )
        except ValueError as exc:
            return json_fn(400, {"ok": False, "detail": str(exc)})
        status_code = 200 if out.get("ok", True) else 423
        return json_fn(status_code, out)

    @api_wrap("read")
    async def api_space_dossiers_get(request: Request, who: Principal) -> Response:
        st_param = (request.query_params.get("status") or "").strip()
        statuses = DOSSIER_STATUSES if st_param == "all" else ((st_param,) if st_param in DOSSIER_STATUSES else ("active", "waiting"))
        async with state.pool.acquire() as conn:
            items = await list_dossiers(conn, state.sealer, statuses=statuses, limit=30)
        return json_fn(200, {"ok": True, "dossiers": items})

    @api_wrap("write")
    async def api_space_dossiers_post(request: Request, who: Principal) -> Response:
        b = await body_fn(request)
        try:
            async with state.pool.acquire() as conn:
                d = await upsert_dossier(
                    conn, state.sealer, slug=str(b.get("slug") or ""), title=str(b.get("title") or ""),
                    narrative=str(b.get("narrative") or ""), half_step=str(b.get("half_step") or ""),
                    status=str(b.get("status") or "active"), priority=int(b.get("priority") or 50),
                    due_date=b.get("due_date"), project=str(b.get("project") or ""),
                    next_label=str(b.get("next_label") or "交给我拍板"),
                    action_payload=b.get("action_payload") if isinstance(b.get("action_payload"), dict) else None,
                    evidence_refs=b.get("evidence_refs") if isinstance(b.get("evidence_refs"), list) else None,
                )
        except ValueError as exc:
            return json_fn(400, {"ok": False, "detail": str(exc)})
        return json_fn(200, {"ok": True, "dossier": d})

    @api_wrap("read")
    async def api_space_wishes_get(request: Request, who: Principal) -> Response:
        st_param = (request.query_params.get("status") or "").strip()
        statuses = WISH_STATUSES if st_param == "all" else ("hit", "watching")
        async with state.pool.acquire() as conn:
            items = await list_wishes(conn, state.sealer, statuses=statuses, limit=30)
        return json_fn(200, {"ok": True, "wishes": items})

    @api_wrap("write")
    async def api_space_wishes_post(request: Request, who: Principal) -> Response:
        b = await body_fn(request)
        try:
            async with state.pool.acquire() as conn:
                w = await upsert_wish(
                    conn, state.sealer, slug=str(b.get("slug") or ""), kind=str(b.get("kind") or "wish"),
                    title=str(b.get("title") or ""), query_hint=str(b.get("query_hint") or ""),
                    target_price=float(b["target_price"]) if b.get("target_price") is not None else None,
                    current_price=float(b["current_price"]) if b.get("current_price") is not None else None,
                    currency=str(b.get("currency") or "JPY"), status=str(b.get("status") or "watching"),
                    note=str(b.get("note") or ""), hit_summary=str(b.get("hit_summary") or ""),
                    url=str(b.get("url") or ""),
                    evidence_refs=b.get("evidence_refs") if isinstance(b.get("evidence_refs"), list) else None,
                )
        except ValueError as exc:
            return json_fn(400, {"ok": False, "detail": str(exc)})
        return json_fn(200, {"ok": True, "wish": w})

    @api_wrap("read")
    async def api_space_companion_pulse_get(request: Request, who: Principal) -> Response:
        tz_name = getattr(getattr(state, "settings", None), "timezone", "Asia/Tokyo") or "Asia/Tokyo"
        now_dt = state.brain.now_fn() if getattr(state, "brain", None) is not None and hasattr(state.brain, "now_fn") else None
        async with state.pool.acquire() as conn:
            pulse_data = await get_companion_pulse(
                conn,
                state.sealer,
                today_d=today_fn(),
                now_dt=now_dt,
                tz_name=tz_name,
            )
            # 快到期的事与已收起的台面提醒只给本人（带 sealed 的会话）：只读旁观看不到订阅、证件这些
            due = await read_due_present(conn, state.sealer, today_fn(), nenrin=getattr(state, "nenrin", None), now_dt=now_dt) if who.can("sealed") else {}
            pulse_data["due_soon"] = due.get("items", [])
            if due:
                pulse_data["renewal_source"] = due["renewal_source"]
                pulse_data["calendar_source"] = await gcal.pulse_source(conn, now_dt)
            pulse_data["dismissed_whispers"] = due.get("dismissed_whispers", [])
        return json_fn(200, pulse_data)

    @api_wrap("write")
    async def api_space_whisper_dismiss_post(request: Request, who: Principal) -> Response:
        if who.kind != "owner" or who.via == "viewer" or not viewer.writes_allowed():
            return json_fn(403, {"ok": False, "error": "read_only", "detail": "只有本人能收起台面提醒"})
        b = await body_fn(request)
        b = b if isinstance(b, dict) else {}
        keys = b.get("keys") if isinstance(b.get("keys"), list) else str(b.get("key") or "")
        expires_at = b.get("expires_at") if isinstance(b.get("expires_at"), str) else None
        try:
            async with state.pool.acquire() as conn:
                out = await dismiss_desk_whisper(
                    conn, state.sealer, keys=keys, expires_at=expires_at, actor=who.actor,
                )
        except ValueError as exc:
            return json_fn(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        return json_fn(200, out)

    @api_wrap("write")
    async def api_space_schedule_undo_post(request: Request, who: Principal) -> Response:
        if who.via == "viewer" or not viewer.writes_allowed():
            return json_fn(403, {"ok": False, "error": "read_only", "detail": "只读旁观会话不能撤回日程"})
        b = await body_fn(request)
        raw_id = b.get("undo_item_id") if isinstance(b, dict) else None
        if isinstance(raw_id, bool) or raw_id is None:
            return json_fn(400, {"ok": False, "error": "invalid", "detail": "需要提供整数 undo_item_id"})
        try:
            undo_item_id = int(raw_id)
        except (TypeError, ValueError):
            return json_fn(400, {"ok": False, "error": "invalid", "detail": "undo_item_id 必须是整数"})
        if undo_item_id <= 0:
            return json_fn(400, {"ok": False, "error": "invalid", "detail": "undo_item_id 必须是正整数"})
        env = (
            state.brain.env()
            if getattr(state, "brain", None) is not None and hasattr(state.brain, "env")
            else actions.Env(
                sealer=state.sealer,
                nenrin=getattr(state, "nenrin", None),  # type: ignore[arg-type]
                loop=getattr(state, "loop", None),
                today=today_fn(),
            )
        )
        try:
            async with state.pool.acquire() as conn:
                out = await undo_local_schedule_item(conn, env, undo_item_id, who=who)
        except PermissionError as exc:
            return json_fn(403, {"ok": False, "error": "read_only", "detail": str(exc)})
        except ValueError as exc:
            return json_fn(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        except butler_items.ItemError as exc:
            return json_fn(409, {"ok": False, "error": "butler", "detail": str(exc)})
        return json_fn(200, out)

    @api_wrap("read")
    async def api_space_stream(request: Request, who: Principal) -> Response:
        once = request.query_params.get("once") in ("1", "true", "yes")
        since_raw = (request.query_params.get("since") or request.headers.get("last-event-id") or "").strip()

        async def _load_desk_patch() -> dict[str, Any]:
            async with state.pool.acquire() as conn:
                return desk_patch_payload(await get_desk_snapshot(conn, state.sealer, today_d=today_fn()))

        return StreamingResponse(
            streams.iter_space_sse(
                snapshot_fn=_load_desk_patch,
                since_raw=since_raw,
                once=once,
                is_disconnected=request.is_disconnected,
                server_stopping=_hc.server_stopping,
                stop_poll=_hc.STOP_POLL,
                ping_interval=SPACE_STREAM_PING,
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @api_wrap("write")
    async def api_space_desk_mark(request: Request, who: Principal) -> Response:
        if who.kind != "owner":
            return json_fn(403, {"ok": False, "detail": "只有本人能在台面上点做完或收起"})
        b = await body_fn(request)
        b = b if isinstance(b, dict) else {}
        try:
            async with state.pool.acquire() as conn:
                expected = None
                if "expected_version" in b or "expected_updated_at" in b:
                    version, stamp = b.get("expected_version"), b.get("expected_updated_at")
                    if type(version) is not int or "expected_updated_at" not in b or not isinstance(stamp, (str, type(None))):
                        raise ValueError("台面版本信息不完整，请刷新后再试。")
                    expected = (version, stamp)
                snap = await mark_card(conn, state.sealer, card_id=str(b.get("card_id") or ""),
                                       verdict=str(b.get("verdict") or ""), today_d=today_fn(), expected=expected,
                                       expected_mark_token=b.get("expected_mark_token"))
        except ValueError as exc:
            return json_fn(409, {"ok": False, "detail": str(exc)})
        return json_fn(200, snap)

    @api_wrap("read")
    async def api_space_desk_defer_desktop_get(request: Request, who: Principal) -> Response:
        del request, who
        async with state.pool.acquire() as conn:
            pins = await list_desktop_pins(conn, state.sealer)
        return json_fn(200, {"ok": True, "desktop_pins": pins})

    @api_wrap("write")
    async def api_space_desk_defer_desktop_post(request: Request, who: Principal) -> Response:
        if who.kind != "owner":
            return json_fn(403, {"ok": False, "detail": "只有本人能标记留回电脑处理"})
        b = await body_fn(request)
        b = b if isinstance(b, dict) else {}
        try:
            async with state.pool.acquire() as conn:
                res = await set_desktop_pin(
                    conn,
                    state.sealer,
                    item_id=str(b.get("item_id") or b.get("id") or ""),
                    kind=str(b.get("kind") or "card"),
                    title=str(b.get("title") or ""),
                    pinned=bool(b.get("pinned", True)),
                    device=str(b.get("device") or "iphone"),
                    actor=who.actor,
                    today_d=today_fn(),
                )
        except ValueError as exc:
            return json_fn(400, {"ok": False, "detail": str(exc)})
        return json_fn(200, res)

    return [
        Route("/api/space/desk/mark", api_space_desk_mark, methods=["POST"]),
        Route("/api/space/desk/defer-desktop", api_space_desk_defer_desktop_get, methods=["GET"]),
        Route("/api/space/desk/defer-desktop", api_space_desk_defer_desktop_post, methods=["POST"]),
        Route("/api/space/desk", api_space_desk_get, methods=["GET"]),
        Route("/api/space/desk", api_space_desk_post, methods=["POST"]),
        Route("/api/space/desk/rollback", api_space_desk_rollback, methods=["POST"]),
        Route("/api/space/stage", api_space_stage_get, methods=["GET"]),
        Route("/api/space/stage", api_space_stage_post, methods=["POST"]),
        Route("/api/space/cartridge", api_space_stage_post, methods=["POST"]),
        Route("/api/space/dossiers", api_space_dossiers_get, methods=["GET"]),
        Route("/api/space/dossiers", api_space_dossiers_post, methods=["POST"]),
        Route("/api/space/wishes", api_space_wishes_get, methods=["GET"]),
        Route("/api/space/wishes", api_space_wishes_post, methods=["POST"]),
        Route("/api/space/companion_pulse", api_space_companion_pulse_get, methods=["GET"]),
        Route("/api/space/whisper/dismiss", api_space_whisper_dismiss_post, methods=["POST"]),
        Route("/api/space/schedule/undo", api_space_schedule_undo_post, methods=["POST"]),
        Route("/api/space/stream", api_space_stream, methods=["GET"]),
    ]
