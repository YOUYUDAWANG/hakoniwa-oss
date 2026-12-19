"""成长反馈回路（2026-11-23 阶段 2 重构 + 2026-12-16 Step 2.4 瘦身收尾）。

保留真实反馈与投递保护机制，彻底退役机械 21 分五环与二选一刷题题库：
- 反馈标记：用户对虹夏每句话可点「懂我 / 没懂 / 别发这种」（chat_message_marks），虹夏晚间回看原话并写下场（answer_mark），以 FERMI 真实错题正反例替代抽象规矩堆砌；
- 体验改进池：沉淀真实体验摩擦信号（space_friction_signals）与近期自主进化记录；
- 主动开口与投递保护：纯系统运维事件物理分流（ops），投递去重与无进展静默（her_reach_log）并对接主动性度量闭环（proactivity_metrics）。
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import asyncpg
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from . import daytalk, http_core, interrupt_bandit, proactivity_metrics, proactivity_policy, streams
from .brain import llm as brain_llm
from .seal import Sealer

VERDICTS = {"got": "懂我", "missed": "没懂", "dont": "别发这种"}
NEEDS_ANSWER = ("missed", "dont")
# Automatic FERMI uses raw historical turns. Keep it off until there is a verified
# privacy-authorized route with no unapproved retry or fallback. Marks and manual replies remain.
_FERMI_REWRITE_ROUTE_VERIFIED = False
ANSWER_HOURS = 48
OPS_SOURCES = frozenset({"watch", "loop", "ops", "hg", "mac-collector", "soak-guardian"})
HELD_LABEL = {"ops": "运行上的事", "quiet": "免打扰或该类主动提醒已暂停", "repeat": "同一事件已提醒过", "no_change": "巡检无新进展"}
FRICTION_LABELS = {
    "nijika_idea": "她记下的改进点子",
    "user_friction": "对话里提到的卡点",
    "zero_search": "底册没搜到的词",
    "control_miss": "页面操纵未命中",
    "ui_error": "界面运行异常",
    "page_bounce": "打开页面秒退",
    "chat_reformulate": "对话紧接着追问纠正",
    "card_ignored": "台面卡连晒多日未点",
}
_NOISE = re.compile(r"[\s\W_]+", re.U)
# 在不改动 her_reach_log.held DB CHECK 枚举与 prepare_proactive_delivery 6 元组签名的前提下，
# 将精确的策略抑制原因透传给紧随其后的 log_reach -> proactivity_metrics。
_LAST_POLICY_REASON: contextvars.ContextVar[str] = contextvars.ContextVar("growth_last_policy_reason", default="")
_DEDUPE_SAFE = re.compile(r"[^a-zA-Z0-9_:.\-\u4e00-\u9fff]+")
_OPS_PROTECTED_KIND_RE = re.compile(
    r"(?:user_todo|user_task|user_block|owner_block|needs_decision|decision|approval|waiting_user|"
    r"conflict_blocked|blocked|commission|handoff|deadline|overdue|payment_fail|bill_due)",
    re.I,
)
_OPS_PROTECTED_TEXT_RE = re.compile(
    r"(?:待用户|待你|等你定|需要你|请拍板|需拍板|待拍板|待审批|待确认|等待用户|冲突阻塞|conflict_blocked|"
    r"导师|逾期|催发货|支付失败|扣款失败|账单逾期|急诊|违约)",
    re.I,
)


def _truthy_flag(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "y", "on")
    return False


def ops_protection_flags(item: dict[str, Any], payload: dict[str, Any] | None = None) -> dict[str, bool]:
    """识别不得按纯运维静默的受保护标识（本人委托、本人定时、待拍板/阻塞、高风险生活事项）。"""
    flags: dict[str, bool] = {}
    containers: list[dict[str, Any]] = []
    if isinstance(item, dict):
        containers.append(item)
    if isinstance(payload, dict):
        containers.append(payload)
        nested_ctx = payload.get("context")
        if isinstance(nested_ctx, dict):
            containers.append(nested_ctx)

    for box in containers:
        if _truthy_flag(box.get("user_origin")) or str(box.get("origin") or "").strip().lower() in ("user", "owner") or str(box.get("created_by") or "").strip().lower() in ("user", "owner"):
            flags["user_origin"] = True
        if _truthy_flag(box.get("owner_commission")) or _truthy_flag(box.get("owner_requested")):
            flags["owner_commission"] = True
            flags["user_origin"] = True
        if _truthy_flag(box.get("owner_scheduled")):
            flags["owner_scheduled"] = True
        if any(
            _truthy_flag(box.get(k))
            for k in ("needs_decision", "approval_required", "waiting_user", "user_blocking", "require_owner", "needs_owner")
        ):
            flags["needs_decision"] = True
        if _truthy_flag(box.get("life_risk")) or str(box.get("risk_domain") or "").strip().lower() in ("life", "finance", "health", "school", "legal"):
            flags["life_risk"] = True

    if isinstance(item, dict):
        knd = str(item.get("kind") or "")
        text = f"{item.get('title') or ''} {item.get('summary') or ''}"
        if knd and _OPS_PROTECTED_KIND_RE.search(knd):
            flags["needs_decision"] = True
        if text.strip() and _OPS_PROTECTED_TEXT_RE.search(text):
            flags["needs_decision"] = True
    return flags


def is_pure_ops_item(item: dict[str, Any], payload: dict[str, Any] | None = None) -> bool:
    """是否属于可物理隔离出陪伴对话的纯系统运维事件（凡带委托/待拍板/生活风险标识一律返回 False）。"""
    if ops_protection_flags(item, payload):
        return False
    src = str(item.get("source") or "")
    if src == "nenrin":
        return True
    return src in OPS_SOURCES


def classify(ctx: dict[str, Any], *, sender: str = "", job: str = "") -> tuple[str, list[str]]:
    if _truthy_flag(ctx.get("user_origin")):
        return "reply_back", ["user_origin"]
    if _truthy_flag(ctx.get("owner_commission")):
        return "reply_back", ["owner_commission"]
    if sender == "subconscious":
        return "reply_back", ["subconscious"]
    if _truthy_flag(ctx.get("owner_scheduled")):
        return "reply_back", ["owner_scheduled"]
    items = [i for i in (ctx.get("items") or []) if isinstance(i, dict)] if isinstance(ctx.get("items"), list) else []
    if not items and ctx.get("signal_kind") == "urgent_event":
        items = [{
            "source": ctx.get("source"),
            "kind": ctx.get("kind"),
            "title": ctx.get("title"),
            "summary": ctx.get("summary"),
            **ops_protection_flags(ctx),
        }]
    if items:
        srcs = sorted({f"{i.get('source') or '?'}/{i.get('kind') or '?'}" for i in items})
        return ("ops" if all(is_pure_ops_item(i, ctx) for i in items) else "event"), srcs
    if ops_protection_flags(ctx):
        return "event", ([sender] if sender else [])
    if sender in OPS_SOURCES:
        return "ops", [sender]
    if job in ("follow_up", "routine"):
        return job, []
    return "other", []


def _text_of(sealer: Sealer, raw_parts: Any) -> str:
    if not raw_parts:
        return ""
    try:
        parts = json.loads(sealer.open(raw_parts))
    except Exception:  # noqa: BLE001
        return ""
    return " ".join(str(p.get("text") or "") for p in parts if isinstance(p, dict) and p.get("type") == "text").strip() if isinstance(parts, list) else ""


def _first(text: str) -> str:
    return " ".join(re.split(r"(?<=[。！？!?\n])", (text or "").strip(), maxsplit=1)[0].split())[:120]


async def gate(conn: asyncpg.Connection, sealer: Sealer, *, text: str, ctx: dict[str, Any], sender: str = "", job: str = "",
               allow_silence: bool = True) -> tuple[str, str, list[str]]:
    """2026-11-23 Wave G 解绑：移除出口硬拦截，仅返回非阻塞分类供观测，由虹夏自行决定发声或回复「（不打扰）」。"""
    del conn, sealer, text, allow_silence
    cls, srcs = classify(ctx, sender=sender, job=job)
    return "", cls, srcs


_TIME_NOISE_RE = re.compile(r"\d{1,4}[-/:年.\s]\d{1,2}(?:[-/:月.\s]\d{1,2})?(?:日|号|点|分|时)?|\d+")


def _safe_open(sealer: Sealer, raw: Any) -> str:
    if not raw:
        return ""
    s = str(raw)
    try:
        return sealer.open(s) if s.startswith("enc:") else s
    except ValueError:
        return ""


def _normalized_reply_hash(text: str) -> str:
    norm = _NOISE.sub("", _TIME_NOISE_RE.sub("", (text or "").lower()))
    if not norm:
        return ""
    return hashlib.sha256(norm[:800].encode("utf-8")).hexdigest()[:24]


async def _concern_delivery(conn: asyncpg.Connection, sealer: Sealer, concern_id: int) -> tuple[str, bool | None]:
    row = await conn.fetchrow(
        f"""SELECT status, view, question, waiting_for, correction, watch_anchor, log,
                   {interrupt_bandit.AUTONOMOUS_CONCERN_SQL} AS autonomous FROM concerns c WHERE id = $1""",
        int(concern_id),
    )
    if row is None:
        return "", None
    raw_log = _safe_open(sealer, row["log"])
    non_patrol_last = ""
    if raw_log:
        try:
            entries = json.loads(raw_log)
            if isinstance(entries, list):
                for item in reversed(entries):
                    if isinstance(item, dict) and str(item.get("kind") or "") != "follow_up":
                        non_patrol_last = f"{item.get('kind', '')}:{item.get('text', '')}"
                        break
        except ValueError:
            pass
    parts = [
        str(row["status"] or ""),
        _safe_open(sealer, row["view"]),
        _safe_open(sealer, row["question"]),
        _safe_open(sealer, row["waiting_for"]),
        _safe_open(sealer, row["correction"]),
        _safe_open(sealer, row["watch_anchor"]),
        non_patrol_last,
    ]
    return hashlib.sha256("\x1f".join(p.strip() for p in parts).encode("utf-8")).hexdigest()[:24], row["autonomous"]


def _derive_delivery_key(ctx: dict[str, Any], *, job: str) -> str:
    explicit = str(ctx.get("delivery_key") or ctx.get("watch_event_key") or "").strip()
    if explicit:
        return explicit[:160]
    slot_val = str(ctx.get("slot") or "").strip()
    if job and slot_val:
        return f"sched:{job}:{slot_val}"[:160]
    return ""


async def prepare_proactive_delivery(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    ctx: dict[str, Any],
    sender: str = "",
    job: str = "",
    reply_text: str = "",
    allow_silence: bool = True,
    resolved_run_id: int | None = None,
) -> tuple[str, str, list[str], str, str, str]:
    """主动开口投递前统一判重与无进展静默（返回 held, tell_class, sources, delivery_key, subject_key, state_hash）。

    硬豁免（绝不误拦）：本人问的回复/交办结果（user_origin）、强制互动卡（allow_silence=False）、
    本人亲手定时的提醒（owner_scheduled）、携带互动/图片附件、或本轮新建了待拍板卡片。
    """
    tell_class, tell_sources = classify(ctx, sender=sender, job=job)
    extra_parts = ctx.get("extra_parts") if isinstance(ctx.get("extra_parts"), list) else []
    has_rich_part = any(isinstance(p, dict) and str(p.get("type") or "") not in ("", "goto") for p in extra_parts)
    created_open_card = False
    if resolved_run_id is not None:
        created_open_card = bool(
            await conn.fetchval(
                "SELECT 1 FROM butler_items WHERE run_id = $1 AND status = 'open' LIMIT 1",
                int(resolved_run_id),
            )
        )
    _LAST_POLICY_REASON.set("")
    is_urgent = (
        str(ctx.get("signal_kind") or "").strip().lower() == "urgent_event"
        or _truthy_flag(ctx.get("urgent"))
        or str(ctx.get("urgency") or "").strip().lower() == "urgent"
        or str(ctx.get("priority") or "").strip().lower() == "urgent"
    )
    is_exempt = (
        _truthy_flag(ctx.get("user_origin"))
        or _truthy_flag(ctx.get("owner_commission"))
        or sender in ("user_chat", "subconscious")
        or not allow_silence
        or (job == "routine" and _truthy_flag(ctx.get("owner_scheduled")))
        or has_rich_part
        or created_open_card
    )
    if is_exempt and job != "follow_up":
        return "", tell_class, tell_sources, "", "", ""

    # 2026-12-16 v2.1 Step 1：纯系统运维/心跳/内部告警物理分流，不进入虹夏陪伴对话（本人委托、待拍板卡等已由 is_exempt 豁免）。
    if tell_class == "ops":
        return "ops", tell_class, tell_sources, "", "", ""

    delivery_key = _derive_delivery_key(ctx, job=job)
    subject_key = ""
    state_hash = ""
    if job == "follow_up":
        # 归因与投递判重分开：用户委托不是自主探访，也不因此绕过重复回报检查。
        autonomous = None
        try:
            cid = int(ctx.get("concern_id"))
            subject_key = f"concern:{cid}"
            state_hash, autonomous = await _concern_delivery(conn, sealer, cid)
        except (TypeError, ValueError):
            pass
        if tell_class == "follow_up":
            if autonomous is False:
                tell_class, tell_sources = "reply_back", ["user_concern"]
            elif autonomous is None:
                tell_class = "other"
        if is_exempt:
            return "", tell_class, tell_sources, "", subject_key, ""
    elif sender == "t3_workshop" and ctx.get("environment_id") and ctx.get("thread_id"):
        subject_key = str(ctx.get("subject_key") or f"t3:{ctx['environment_id']}:{ctx['thread_id']}")[:160]
        state_hash = str(ctx.get("state_hash") or "").strip()[:64]
        if not state_hash:
            raw_sig = f"{ctx.get('watch_status', '')}|{ctx.get('watch_sig', '')}"
            state_hash = hashlib.sha256(raw_sig.encode("utf-8")).hexdigest()[:24]
    elif job == "routine" and ctx.get("routine_id") is not None and not ctx.get("owner_scheduled"):
        try:
            subject_key = f"routine:{int(ctx['routine_id'])}"
            state_hash = _normalized_reply_hash(reply_text)
        except (TypeError, ValueError):
            pass
    elif ctx.get("subject_key") and ctx.get("state_hash"):
        subject_key = str(ctx.get("subject_key") or "").strip()[:160]
        state_hash = str(ctx.get("state_hash") or "").strip()[:64]

    # 用户主动打扰策略兜底（拦截已入队、在途完成的自主开口；严格放行本人委托 reply_back / t3_workshop 与紧急/豁免项，同时保留完整的 ops 分流与去重链路）。
    # her_reach_log.held 的数据库 CHECK 约束仅允许 ('', 'ops', 'quiet', 'repeat', 'no_change')，因此返回 'quiet'，
    # 精确抑制原因经 _LAST_POLICY_REASON 记入 proactivity_metrics。
    if not is_exempt and not is_urgent and sender != "t3_workshop" and tell_class != "reply_back":
        policy = await proactivity_policy.load_policy(conn)
        if tell_class == "event" and not policy.get("allow_event_batches", True):
            _LAST_POLICY_REASON.set("category_paused")
            return "quiet", tell_class, tell_sources, delivery_key, subject_key, state_hash
        if tell_class == "follow_up" and not policy.get("allow_autonomous_followup", True):
            _LAST_POLICY_REASON.set("category_paused")
            return "quiet", tell_class, tell_sources, delivery_key, subject_key, state_hash
        if tell_class in ("event", "follow_up", "routine", "other") and proactivity_policy.is_dnd_active_for(None, policy):
            _LAST_POLICY_REASON.set("dnd_active")
            return "quiet", tell_class, tell_sources, delivery_key, subject_key, state_hash

    if delivery_key:
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"her_reach:dk:{delivery_key}")
        already = await conn.fetchval(
            "SELECT 1 FROM her_reach_log WHERE delivery_key = $1 AND held = '' LIMIT 1",
            delivery_key,
        )
        if already:
            return "repeat", tell_class, tell_sources, delivery_key, subject_key, state_hash

    if subject_key and state_hash:
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"her_reach:sk:{subject_key}")
        if subject_key.startswith("mail_matter:") and ":nodue:" in subject_key:
            prev_hash = await conn.fetchval(
                """SELECT state_hash FROM her_reach_log
                   WHERE subject_key = $1 AND held = ''
                     AND created_at >= now() - interval '30 days'
                   ORDER BY id DESC LIMIT 1""",
                subject_key,
            )
        else:
            prev_hash = await conn.fetchval(
                "SELECT state_hash FROM her_reach_log WHERE subject_key = $1 AND held = '' ORDER BY id DESC LIMIT 1",
                subject_key,
            )
        if prev_hash and str(prev_hash) == state_hash:
            return "no_change", tell_class, tell_sources, delivery_key, subject_key, state_hash

    return "", tell_class, tell_sources, delivery_key, subject_key, state_hash


async def log_reach(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    message_id: int | None,
    held: str,
    tell_class: str,
    sources: list[str],
    text: str,
    delivery_key: str = "",
    subject_key: str = "",
    state_hash: str = "",
) -> None:
    await conn.execute(
        """INSERT INTO her_reach_log(message_id, held, tell_class, sources, body, delivery_key, subject_key, state_hash)
           VALUES ($1, $2, $3, $4::jsonb, $5, $6, $7, $8)""",
        message_id,
        held,
        tell_class,
        json.dumps(sources, ensure_ascii=False),
        sealer.seal(text[:4000]) if held else "",
        delivery_key[:160],
        subject_key[:160],
        state_hash[:64],
    )
    metric_reason = _LAST_POLICY_REASON.get() if held == "quiet" else ""
    if metric_reason:
        _LAST_POLICY_REASON.set("")
    await proactivity_metrics.record_reach_decision(
        conn,
        source=proactivity_metrics.primary_reach_source(sources, tell_class),
        decision="suppressed" if held else "sent",
        reason=metric_reason or held,
        topic_key=subject_key or delivery_key,
        tell_class=tell_class,
        message_id=message_id if not held else None,
    )
    if message_id is not None and not held and tell_class in interrupt_bandit.LEARNABLE_TELL_CLASSES:
        await interrupt_bandit.note_proactive_message(conn, sealer, message_id=int(message_id))


async def held_back(conn: asyncpg.Connection, sealer: Sealer, *, hours: int = 24, limit: int = 8) -> dict[str, Any]:
    rows = await conn.fetch(
        "SELECT held, body, created_at FROM her_reach_log WHERE held <> '' AND created_at > now() - make_interval(hours => $1) ORDER BY id DESC",
        int(hours))
    by: dict[str, int] = {}
    for r in rows:
        by[r["held"]] = by.get(r["held"], 0) + 1
    return {
        "count": len(rows), "by_reason": by,
        "recent": [{"at": r["created_at"].isoformat(timespec="minutes"), "why": HELD_LABEL.get(r["held"], r["held"]),
                    "first": _first(sealer.open(r["body"]) if r["body"] else "")} for r in rows[:limit]],
    }


def _pattern_slug(about: str) -> str:
    return _NOISE.sub("", (about or "").lower())[:40]


async def _has_friction_table(conn: asyncpg.Connection) -> bool:
    return bool(await conn.fetchval("SELECT to_regclass('public.space_friction_signals') IS NOT NULL"))


def _make_dedupe_key(kind: str, mod: str, raw_key: str) -> str:
    """将去重键单向散列为 kind:module:sha256[:32]，杜绝检索词或摘要明文落入未加密唯一索引列。"""
    norm = (raw_key or "").strip().lower()
    if not norm:
        return ""
    # 已经是散列格式则直接沿用，方便按返回/传入 key 结案
    if re.fullmatch(r"[a-z0-9_-]+:[a-z0-9_-]*:[0-9a-f]{32}", norm):
        return norm
    digest = hashlib.sha256(f"{kind}:{mod}:{norm}".encode("utf-8")).hexdigest()[:32]
    return f"{kind}:{mod or 'space'}:{digest}"


async def record_friction_signal(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    kind: str,
    module: str = "",
    dedupe_key: str = "",
    summary: str = "",
) -> dict[str, Any] | None:
    clean_sum = (summary or "").strip()
    if not clean_sum or not await _has_friction_table(conn):
        return None
    k = kind if kind in FRICTION_LABELS else "nijika_idea"
    mod = _DEDUPE_SAFE.sub("-", (module or "").strip().lower()).strip("-")[:40]
    # 散列完整的收件摘要，不要让相同开头的不同报告合并。
    dkey = _make_dedupe_key(k, mod, dedupe_key or clean_sum)
    if not dkey:
        return None
    r = await conn.fetchrow(
        """INSERT INTO space_friction_signals (kind, module, dedupe_key, summary_sealed, status, hits)
           VALUES ($1, $2, $3, $4, 'open', 1)
           ON CONFLICT (dedupe_key) DO UPDATE SET
             hits = CASE WHEN space_friction_signals.status = 'open' THEN space_friction_signals.hits + 1 ELSE space_friction_signals.hits END,
             summary_sealed = CASE WHEN space_friction_signals.status = 'open' THEN EXCLUDED.summary_sealed ELSE space_friction_signals.summary_sealed END,
             status = space_friction_signals.status,
             updated_at = CASE WHEN space_friction_signals.status = 'open' THEN now() ELSE space_friction_signals.updated_at END
           RETURNING id, kind, module, status, hits, updated_at""",
        k,
        mod,
        dkey,
        sealer.seal(clean_sum[:1200]),
    )
    return {
        "id": int(r["id"]),
        "kind": r["kind"],
        "module": r["module"],
        "status": r["status"],
        "hits": int(r["hits"]),
        "updated_at": r["updated_at"].isoformat(timespec="minutes"),
    }


async def list_open_friction(conn: asyncpg.Connection, sealer: Sealer, *, limit: int = 16) -> list[dict[str, Any]] | dict[str, str]:
    try:
        if not await _has_friction_table(conn):
            return {"unavailable": "摩擦信号表尚未迁移"}
        rows = await conn.fetch(
            """SELECT id, kind, module, dedupe_key, summary_sealed, hits, created_at, updated_at
               FROM space_friction_signals
               WHERE status = 'open'
               ORDER BY updated_at DESC, id DESC
               LIMIT $1""",
            int(limit),
        )
    except Exception as exc:  # noqa: BLE001
        return {"unavailable": f"{type(exc).__name__}：这次没取到"}
    out: list[dict[str, Any]] = []
    for r in rows:
        raw_txt = sealer.open(r["summary_sealed"]) if r["summary_sealed"] else ""
        out.append({
            "id": int(r["id"]),
            "kind": r["kind"],
            "kind_label": FRICTION_LABELS.get(r["kind"], "体验信号"),
            "module": r["module"] or "space",
            "key": r["dedupe_key"],
            "summary": raw_txt,
            "hits": int(r["hits"] or 1),
            "at": r["updated_at"].isoformat(timespec="minutes"),
        })
    return out


async def resolve_friction_signal(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    signal_id: int | None = None,
    dedupe_key: str = "",
    module: str = "",
    status: str = "shipped",
    note: str = "",
    deliverable_id: int | None = None,
) -> dict[str, Any]:
    if not await _has_friction_table(conn):
        return {"ok": False, "error": "摩擦信号表尚未迁移"}
    eff_status = status if status in ("shipped", "dismissed", "open") else "shipped"
    clean_note = (note or "").strip()[:400]
    sealed_note = sealer.seal(clean_note) if clean_note else ""
    if signal_id is not None and int(signal_id) > 0:
        row = await conn.fetchrow(
            """UPDATE space_friction_signals
               SET status = $2, resolution_note_sealed = $3, deliverable_id = COALESCE($4, deliverable_id), updated_at = now()
               WHERE id = $1
               RETURNING id, status""",
            int(signal_id), eff_status, sealed_note, int(deliverable_id) if deliverable_id else None,
        )
    elif dedupe_key.strip():
        mod = _DEDUPE_SAFE.sub("-", (module or "").strip().lower()).strip("-")[:40]
        raw_k = dedupe_key.strip()
        candidates = [
            raw_k.lower(),
            _make_dedupe_key("nijika_idea", mod, f"nijika:{raw_k}"),
            _make_dedupe_key("nijika_idea", mod, raw_k),
        ]
        row = await conn.fetchrow(
            """UPDATE space_friction_signals
               SET status = $2, resolution_note_sealed = $3, deliverable_id = COALESCE($4, deliverable_id), updated_at = now()
               WHERE id = (
                   SELECT min(id) FROM space_friction_signals
                   WHERE dedupe_key = ANY($1::text[])
                   HAVING count(*) = 1
               )
               RETURNING id, status""",
            [c for c in candidates if c], eff_status, sealed_note, int(deliverable_id) if deliverable_id else None,
        )
    else:
        return {"ok": False, "error": "需要提供 item_id 或 key"}
    if row is None:
        error = "没有找到唯一匹配的改进信号，请使用收件编号" if signal_id is None else "未找到对应的改进信号"
        return {"ok": False, "error": error}
    streams.publish_space_event("resource_changed", {"collection": "growth"})
    return {"ok": True, "id": int(row["id"]), "status": row["status"]}


async def recent_evolutions(conn: asyncpg.Connection, *, limit: int = 12) -> list[dict[str, Any]]:
    has_tbl = bool(await conn.fetchval("SELECT to_regclass('public.dev_deliverables') IS NOT NULL"))
    if not has_tbl:
        return []
    rows = await conn.fetch(
        """SELECT id, project, branch, title, summary, state, head_sha, deployed_sha, updated_at
           FROM dev_deliverables
           WHERE project IN ('箱庭', '年轮', '抽卡工坊', 'hakoniwa', 'nenrin', 'gacha')
              OR branch LIKE 'evolve/%'
           ORDER BY updated_at DESC, id DESC
           LIMIT $1""",
        int(limit),
    )
    STATE_LABELS = {
        "deployed": "已上线",
        "reverted": "已撤回",
        "awaiting_owner": "等你验收",
        "verifying": "核验中",
        "coding": "编写中",
        "deploying": "上线中",
        "reverting": "撤回中",
        "failed": "未通过",
        "discarded": "已收起",
    }
    return [
        {
            "id": int(r["id"]),
            "project": r["project"] or "箱庭",
            "branch": r["branch"] or "",
            "title": r["title"] or f"改动 #{r['id']}",
            "summary": (r["summary"] or "").strip()[:280],
            "state": r["state"] or "",
            "state_label": STATE_LABELS.get(r["state"] or "", r["state"] or ""),
            "sha": (r["deployed_sha"] or r["head_sha"] or "")[:8],
            "can_revert": r["state"] == "deployed" and bool(r["deployed_sha"] or r["head_sha"]),
            "at": r["updated_at"].isoformat(timespec="minutes") if r["updated_at"] else "",
        }
        for r in rows
    ]


async def set_mark(conn: asyncpg.Connection, message_id: int, verdict: str, *, sealer: Sealer | None = None) -> dict[str, Any] | None:
    # These marks train Nijika; other assistants have independent relationships.
    speaker = await conn.fetchval(
        "SELECT speaker FROM chat_messages WHERE id=$1 AND role='assistant'", int(message_id)
    )
    if speaker != "nijika":
        return None
    if not verdict:
        await conn.execute("DELETE FROM chat_message_marks WHERE message_id=$1", int(message_id))
        return {"message_id": int(message_id), "mark": None}
    await conn.execute(
        """INSERT INTO chat_message_marks(message_id, verdict) VALUES ($1, $2)
           ON CONFLICT (message_id) DO UPDATE SET
             handled_at = CASE WHEN chat_message_marks.verdict = EXCLUDED.verdict THEN chat_message_marks.handled_at END,
             handled_note = CASE WHEN chat_message_marks.verdict = EXCLUDED.verdict THEN chat_message_marks.handled_note ELSE '' END,
             better_reply = CASE WHEN chat_message_marks.verdict = EXCLUDED.verdict THEN chat_message_marks.better_reply ELSE '' END,
             verdict = EXCLUDED.verdict, updated_at = now()""",
        int(message_id), verdict)
    if sealer is not None and verdict in VERDICTS:
        await interrupt_bandit.record_reward(
            conn, sealer, message_id=int(message_id), reward=1.0 if verdict == "got" else 0.0
        )
    return {"message_id": int(message_id), "mark": verdict}


async def marks_for(conn: asyncpg.Connection, message_ids: list[int]) -> dict[int, str]:
    if not message_ids:
        return {}
    rows = await conn.fetch("SELECT message_id, verdict FROM chat_message_marks WHERE message_id = ANY($1::bigint[])", message_ids)
    return {int(r["message_id"]): r["verdict"] for r in rows}


async def recent_marks(conn: asyncpg.Connection, sealer: Sealer, *, days: int = 14, limit: int = 20, waiting_only: bool = False) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """WITH references_at_claim AS MATERIALIZED (
               SELECT i.run_id, i.delivery_key, i.sender, i.task_kind, n.key
               FROM nijika_inbox i JOIN butler_notes n ON md5(n.body) = i.timing->>'lesson_version'
               WHERE i.bridge_status='done' AND i.timing ? 'lesson_version'
                 AND n.key LIKE 'lesson:%' AND NOT n.by_user)
           SELECT k.verdict, k.updated_at, k.handled_at, k.handled_note, k.better_reply,
                  m.id AS message_id, m.thread_id, m.parts, COALESCE(origin_u.parts, p.parts) AS parent_parts, t.title AS thread_title,
                  (SELECT i.key FROM references_at_claim i
                   WHERE t.pin_key='main' AND NOT t.archived AND m.status='done'
                     AND ((i.sender='owner' AND i.task_kind='user_chat' AND i.run_id=m.run_id)
                        OR (i.sender='subconscious' AND i.task_kind='agent_note' AND i.delivery_key IN (
                          SELECT r.delivery_key FROM her_reach_log r
                          WHERE r.message_id=m.id AND r.held='' AND r.delivery_key<>'')))
                   LIMIT 1) AS lesson_at_claim
           FROM chat_message_marks k
           JOIN chat_messages m ON m.id = k.message_id
           LEFT JOIN chat_messages p ON p.id = m.parent_id AND p.role = 'user'
           LEFT JOIN butler_runs origin_run ON origin_run.id = m.run_id
           LEFT JOIN chat_messages origin_u
             ON origin_u.id = origin_run.origin_message_id
            AND origin_u.thread_id = m.thread_id
            AND origin_u.role = 'user'
           LEFT JOIN chat_threads t ON t.id = m.thread_id
           WHERE k.updated_at > now() - make_interval(days => $1)
             AND (NOT $3::bool OR (k.handled_at IS NULL AND k.verdict = ANY($4::text[])))
           ORDER BY k.updated_at DESC LIMIT $2""", int(days), int(limit), bool(waiting_only), list(NEEDS_ANSWER))
    now = datetime.now(timezone.utc)
    out = []
    for r in rows:
        if r["thread_title"] and daytalk.is_probe_label(sealer.open(r["thread_title"])):
            continue
        said = _text_of(sealer, r["parts"])
        # 主对话里后台回报可能接在他后续一句话后面，post_from_her
        # 会在加密部件中留下显式 reply_to，优先用它，不能再猜相邻 parent。
        try:
            parts = json.loads(sealer.open(r["parts"]))
        except Exception:  # noqa: BLE001
            parts = []
        reply_id = next(
            (int(p["message_id"]) for p in parts if isinstance(p, dict)
             and p.get("type") == "reply_to" and str(p.get("message_id") or "").isdigit()),
            None,
        )
        he_said = ""
        if reply_id is not None:
            reply_parts = await conn.fetchval(
                "SELECT parts FROM chat_messages WHERE id=$1 AND thread_id=$2 AND role='user'",
                reply_id, int(r["thread_id"]),
            )
            he_said = _text_of(sealer, reply_parts) if reply_parts else ""
        if not he_said:
            he_said = _text_of(sealer, r["parent_parts"]) if r["parent_parts"] else ""
        better = sealer.open(r["better_reply"]) if r.get("better_reply") else ""
        item: dict[str, Any] = {
            "message_id": int(r["message_id"]), "his_mark": r["verdict"], "label": VERDICTS[r["verdict"]],
            "at": r["updated_at"].isoformat(timespec="minutes"), "i_said": said[:600] + ("…" if len(said) > 600 else ""),
        }
        if he_said and not daytalk.is_probe(he_said):
            item["he_said"] = he_said[:300] + ("…" if len(he_said) > 300 else "")
        if r["lesson_at_claim"]:
            item["lesson_at_claim"] = r["lesson_at_claim"]
        if better:
            item["better_reply"] = better[:600]
        if r["verdict"] in NEEDS_ANSWER:
            if r["handled_at"]:
                item["answer"] = sealer.open(r["handled_note"]) if r["handled_note"] else ""
                item["answered_at"] = r["handled_at"].isoformat(timespec="minutes")
            else:
                item["waiting_hours"] = int((now - r["updated_at"]).total_seconds() // 3600)
        out.append(item)
    return out


async def answer_mark(
    conn: asyncpg.Connection, sealer: Sealer, message_id: int, note: str,
    *, pattern: str = "", lesson_key: str = "", better_reply: str = "",
) -> dict[str, Any]:
    del lesson_key
    note = (note or "").strip()
    better = (better_reply or "").strip()
    pat = _pattern_slug(pattern) if pattern else ""
    if not note and not better:
        return {"ok": False, "error": "text 写这条反馈的下场，或 better_reply 写重来一次你会怎么回"}
    if not note and better:
        note = f"重来一次我会这么接：「{better[:200]}」"
    waiting = await conn.fetchval("SELECT 1 FROM chat_message_marks WHERE message_id=$1 AND verdict = ANY($2::text[])", int(message_id), list(NEEDS_ANSWER))
    if not waiting:
        return {"ok": False, "error": "这句话上没有待处理的反馈"}
    await conn.execute(
        """UPDATE chat_message_marks
           SET handled_at = now(),
               handled_note = $2,
               pattern = CASE WHEN $3 <> '' THEN $3 ELSE chat_message_marks.pattern END,
               better_reply = CASE WHEN $4 <> '' THEN $4 ELSE chat_message_marks.better_reply END
           WHERE message_id = $1""",
        int(message_id), sealer.seal(note[:600]), pat, sealer.seal(better[:600]) if better else "",
    )
    has_better = bool(better) or bool(await conn.fetchval("SELECT better_reply <> '' FROM chat_message_marks WHERE message_id = $1", int(message_id)))
    return {"ok": True, "message_id": int(message_id), "pattern": pat, "has_better_reply": has_better}


_FERMI_REWRITE_SYSTEM = """你是小夏（kumo 在箱庭里最亲近的同伴）的「错题原话正例重写器」（FERMI 对齐）。
用户在小夏说的某句话上亲手点了「没懂」或「别发这种」。请结合当时的上下文，写出「如果重来一次，小夏真正自然、护短、直击重点的示范回法」，输出严格 JSON：
{"better_reply": "...", "pattern": "2到6字问题归类"}

重写铁律：
1. 用户不看代码与内部排障过程：严禁出现重试几轮、几项测试没过、分支、表名、接口名、锁或容器等黑话；如果是小夏主动开口报了一堆没落地的内部过程噪音，better_reply 请写一句干净利落的人话结果（若纯属不该打扰的半截内部排障，可写：「（不打扰）——后台排障没定论前先安静办妥，办成后再用一句人话告诉他结果」）。
2. 如果是对用户上一句话的回复：精准接住他的真实意图，说人话、不端咨询师架子、不堆客套废话，该追问就追问、该拉他动起来就直给一步，控制在 1～3 句以内，保留小夏真挚利落的日常语气。"""


def _extract_fermi_rewrite_json(raw: str) -> tuple[str, str]:
    txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip(), flags=re.I | re.S).strip()
    s, e = txt.find("{"), txt.rfind("}")
    if s >= 0 and e > s:
        txt = txt[s : e + 1]
    try:
        obj = json.loads(txt)
    except ValueError:
        return "", ""
    if not isinstance(obj, dict):
        return "", ""
    return str(obj.get("better_reply") or "").strip(), str(obj.get("pattern") or "").strip()


async def generate_better_reply_for_mark(
    conn: asyncpg.Connection,
    sealer: Sealer,
    message_id: int,
    *,
    transport: Any = None,
) -> dict[str, Any]:
    """点下「没懂 / 别发这种」后，结合原对话上下文自动生成 FERMI 正例重写句写入 better_reply（不覆盖已有值）。"""
    if not _FERMI_REWRITE_ROUTE_VERIFIED:
        return {"ok": False, "skipped": "private_rewrite_route_unverified"}
    row = await conn.fetchrow(
        """SELECT k.verdict, k.better_reply, m.id, m.thread_id, m.parent_id, m.parts, p.parts AS parent_parts
           FROM chat_message_marks k
           JOIN chat_messages m ON m.id = k.message_id
           LEFT JOIN chat_messages p ON p.id = m.parent_id AND p.role = 'user'
           WHERE k.message_id = $1""",
        int(message_id),
    )
    if row is None or row["verdict"] not in NEEDS_ANSWER:
        return {"ok": False, "skipped": "not_negative_mark"}
    if (sealer.open(row["better_reply"]) if row["better_reply"] else "").strip():
        return {"ok": True, "skipped": "already_populated"}
    her_bad = _text_of(sealer, row["parts"]).strip()
    if not her_bad:
        return {"ok": False, "skipped": "empty_message"}

    cfg = await brain_llm.load_config(conn, sealer)
    if not cfg.ready:
        return {"ok": False, "skipped": "llm_not_ready"}

    he_said = _text_of(sealer, row["parent_parts"]).strip() if row["parent_parts"] else ""
    ctx_rows = await conn.fetch(
        """SELECT role, parts FROM chat_messages
           WHERE thread_id = $1 AND id < $2 AND status = 'done'
           ORDER BY id DESC LIMIT 4""",
        row["thread_id"],
        int(message_id),
    )
    prior_lines: list[str] = []
    for cr in reversed(ctx_rows):
        t = _text_of(sealer, cr["parts"]).strip()
        if t and not daytalk.is_probe(t):
            who_lbl = "他" if cr["role"] == "user" else "小夏"
            prior_lines.append(f"{who_lbl}：{t[:220]}")

    verdict_label = VERDICTS.get(row["verdict"], row["verdict"])
    scene_desc = (
        f"他紧前一句原话：「{he_said[:300]}」"
        if he_said
        else "没有关联的设计约定，不能据此判断是主动搭话还是受托回报。"
    )
    prompt = "\n".join([
        f"用户反馈标记：【{verdict_label}】",
        *(["近期前文：\n" + "\n".join(prior_lines)] if prior_lines else []),
        scene_desc,
        f"小夏当时翻车的原话：\n「{her_bad[:600]}」",
    ])

    eff_transport = transport if transport is not None else getattr(http_core.state, "llm_transport", None)
    client = brain_llm.LLM(cfg, transport=eff_transport, timeout=45.0, purpose="growth.fermi_rewrite")
    try:
        reply = await client.chat(
            cfg.model(deep=True),
            _FERMI_REWRITE_SYSTEM,
            [{"role": "user", "content": prompt}],
            [],
            max_tokens=1024,
        )
    finally:
        await client.aclose()

    better, raw_pat = _extract_fermi_rewrite_json(reply.text)
    if not better:
        return {"ok": False, "skipped": "empty_llm_output"}
    pat = _pattern_slug(raw_pat) if raw_pat else ""
    await conn.execute(
        """UPDATE chat_message_marks
           SET better_reply = CASE WHEN better_reply = '' THEN $2 ELSE better_reply END,
               pattern = CASE WHEN pattern = '' AND $3 <> '' THEN $3 ELSE pattern END
           WHERE message_id = $1 AND verdict = ANY($4::text[])""",
        int(message_id),
        sealer.seal(better[:600]),
        pat,
        list(NEEDS_ANSWER),
    )
    streams.publish_space_event("resource_changed", {"collection": "growth"})
    return {"ok": True, "message_id": int(message_id), "better_reply": better[:600], "pattern": pat}


async def backfill_missing_better_replies(
    pool: asyncpg.Pool,
    sealer: Sealer,
    *,
    limit: int = 3,
    transport: Any = None,
) -> int:
    """周期巡检兜底：把漏填 better_reply 的历史负向反馈自动补齐正例。"""
    if not _FERMI_REWRITE_ROUTE_VERIFIED:
        return 0
    async with pool.acquire() as conn:
        mids = [
            int(r["message_id"])
            for r in await conn.fetch(
                """SELECT message_id FROM chat_message_marks
                   WHERE verdict = ANY($1::text[]) AND better_reply = ''
                   ORDER BY updated_at DESC LIMIT $2""",
                list(NEEDS_ANSWER),
                int(limit),
            )
        ]
    filled = 0
    for mid in mids:
        try:
            async with pool.acquire() as conn:
                res = await generate_better_reply_for_mark(conn, sealer, mid, transport=transport)
            if res.get("ok") and not res.get("skipped"):
                filled += 1
        except Exception:  # noqa: BLE001
            pass
    return filled


def _char_bigrams(text: str) -> set[str]:
    clean = _NOISE.sub("", (text or "").lower())
    if len(clean) < 2:
        return {clean} if clean else set()
    return {clean[i : i + 2] for i in range(len(clean) - 1)}


def _is_no_observe_ctx(sealer: Sealer, raw: str | None) -> bool:
    if not raw:
        return False
    try:
        parsed = json.loads(sealer.open(raw))
        return isinstance(parsed, dict) and bool(parsed.get("no_observe"))
    except Exception:  # noqa: BLE001
        return False


async def fermi_examples(
    conn: asyncpg.Connection,
    sealer: Sealer,
    user_text: str = "",
    *,
    days: int = 60,
    max_neg: int = 2,
    max_pos: int = 1,
) -> dict[str, Any]:
    """FERMI 错题原话正反例选择：用他亲手打过标的真实对话原话（❌ 翻车原话 + ✅ 小夏味正例）替代抽象规矩堆砌。"""
    rows = await conn.fetch(
        """SELECT k.message_id, k.verdict, k.updated_at, k.handled_note, k.better_reply, k.pattern,
                  m.thread_id, m.parts, COALESCE(origin_u.parts, p.parts) AS parent_parts, t.title AS thread_title, br.request_context
           FROM chat_message_marks k
           JOIN chat_messages m ON m.id = k.message_id
           LEFT JOIN chat_messages p ON p.id = m.parent_id AND p.role = 'user'
           LEFT JOIN butler_runs origin_run ON origin_run.id = m.run_id
           LEFT JOIN chat_messages origin_u
             ON origin_u.id = origin_run.origin_message_id
            AND origin_u.thread_id = m.thread_id
            AND origin_u.role = 'user'
           LEFT JOIN chat_threads t ON t.id = m.thread_id
           LEFT JOIN butler_runs br ON br.id = m.run_id
           WHERE k.updated_at > now() - make_interval(days => $1)
             AND coalesce(t.created_by, '') = ''
           ORDER BY k.updated_at DESC LIMIT 40""",
        int(days),
    )
    if not rows:
        return {}
    q_grams = _char_bigrams(user_text)
    neg_pool: list[tuple[float, dict[str, Any]]] = []
    pos_pool: list[tuple[float, dict[str, Any]]] = []
    for idx, r in enumerate(rows):
        if _is_no_observe_ctx(sealer, r.get("request_context")):
            continue
        if r["thread_title"] and daytalk.is_probe_label(sealer.open(r["thread_title"])):
            continue
        her_said = _text_of(sealer, r["parts"]).strip()
        if not her_said:
            continue
        try:
            parts = json.loads(sealer.open(r["parts"]))
        except Exception:  # noqa: BLE001
            parts = []
        reply_id = next(
            (int(p["message_id"]) for p in parts if isinstance(p, dict)
             and p.get("type") == "reply_to" and str(p.get("message_id") or "").isdigit()),
            None,
        )
        he_said = ""
        if reply_id is not None:
            reply_parts = await conn.fetchval(
                "SELECT parts FROM chat_messages WHERE id=$1 AND thread_id=$2 AND role='user'",
                reply_id, int(r["thread_id"]),
            )
            he_said = _text_of(sealer, reply_parts).strip() if reply_parts else ""
        if not he_said:
            he_said = _text_of(sealer, r["parent_parts"]).strip() if r["parent_parts"] else ""
        if daytalk.is_probe(he_said):
            continue
        cand_grams = _char_bigrams(f"{he_said} {r['pattern'] or ''}")
        overlap = (len(q_grams & cand_grams) / max(1, min(len(q_grams), len(cand_grams)))) if (q_grams and cand_grams) else 0.0
        recency = max(0.0, 1.0 - idx * 0.02)
        if r["verdict"] in NEEDS_ANSWER:
            better = (sealer.open(r["better_reply"]) if r.get("better_reply") else "").strip()
            note = (sealer.open(r["handled_note"]) if r.get("handled_note") else "").strip()
            severity = 0.25 if r["verdict"] == "dont" else 0.0
            has_fix = 0.15 if (better or note) else 0.0
            score = overlap * 2.0 + severity + has_fix + recency * 0.3
            entry: dict[str, Any] = {
                "verdict": VERDICTS[r["verdict"]],
                "he_said": he_said[:180],
                "bad_reply": her_said[:260],
            }
            if better:
                entry["good_reply"] = better[:260]
            elif note:
                entry["why_bad"] = note[:200]
            neg_pool.append((score, entry))
        elif r["verdict"] == "got":
            if any(
                tok in her_said
                for tok in ("不想把「能读到」当成「就该读」", "不拿后台的记录替你下结论", "伊地知虹夏", "结束乐队", "STARRY")
            ):
                continue
            score = overlap * 2.0 + recency * 0.3
            pos_pool.append((score, {"he_said": he_said[:180], "good_reply": her_said[:260]}))

    neg_pool.sort(key=lambda x: -x[0])
    pos_pool.sort(key=lambda x: -x[0])
    negatives = [x[1] for x in neg_pool[: max(0, int(max_neg))]]
    positives = [x[1] for x in pos_pool[: max(0, int(max_pos))]]
    if not negatives and not positives:
        return {}
    return {"negatives": negatives, "positives": positives}


async def marks_block(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, Any]:
    counts = {r["verdict"]: r["n"] for r in await conn.fetch(
        "SELECT verdict, count(*) AS n FROM chat_message_marks WHERE updated_at > now() - interval '14 days' GROUP BY 1")}
    bad = [m for m in await recent_marks(conn, sealer, limit=12) if m["his_mark"] in NEEDS_ANSWER][:6]
    return {"days": 14, "counts": {VERDICTS[k]: counts.get(k, 0) for k in VERDICTS},
            "not_landed": [{"his_mark": m["label"], "i_said": m["i_said"][:600], "at": m["at"],
                            **{k: m[k] for k in ("answer", "lesson_at_claim") if k in m}} for m in bad]}


async def reach_stats(conn: asyncpg.Connection, sealer: Sealer, *, days: int = 7) -> dict[str, int]:
    rows = await conn.fetch(
        f"""WITH outreach AS ({interrupt_bandit.OUTREACH_MESSAGES_SQL})
           SELECT k.verdict, t.title AS thread_title, br.request_context
           FROM outreach m
           LEFT JOIN chat_message_marks k ON k.message_id = m.id
           JOIN chat_threads t ON t.id = m.thread_id
           LEFT JOIN butler_runs br ON br.id = m.run_id
           WHERE coalesce(t.created_by, '') = ''""",
        datetime.now(timezone.utc) - timedelta(days=int(days)), list(interrupt_bandit.LEARNABLE_TELL_CLASSES))
    spoke = taken = refused = 0
    for r in rows:
        if _is_no_observe_ctx(sealer, r.get("request_context")):
            continue
        if r["thread_title"] and daytalk.is_probe_label(sealer.open(r["thread_title"])):
            continue
        spoke += 1
        if r["verdict"] in NEEDS_ANSWER:
            refused += 1
        elif r["verdict"] == "got":
            taken += 1
    return {"spoke_first": spoke, "taken": taken, "refused": refused}


def _frac(n: int, d: int) -> float | None:
    return (n / d) if d else None


async def metrics(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, Any]:
    reach = await reach_stats(conn, sealer)
    cards = await conn.fetchrow(
        """SELECT count(*) AS total, count(*) FILTER (WHERE him) AS by_him,
                  count(*) FILTER (WHERE him AND status IN ('accepted','done','partial')) AS took,
                  count(*) FILTER (WHERE him AND status IN ('rejected','later','expired','undone')) AS passed
           FROM (SELECT status, decided_at IS NOT NULL AND split_part(coalesce(decided_by,''), ':', 1) IN ('owner','mail') AS him
                 FROM butler_items WHERE mode='suggested' AND created_at > now() - interval '14 days') t""")
    dont = await conn.fetchval("SELECT count(*) FROM chat_message_marks WHERE verdict='dont' AND updated_at > now() - interval '14 days'")
    portrait = {r["status"]: r["n"] for r in await conn.fetch("SELECT status, count(*) AS n FROM portrait_items GROUP BY 1")}
    briefs = await conn.fetchrow("SELECT count(*) AS total, count(seen_at) AS seen FROM briefs WHERE on_date >= current_date - 7")
    try:
        sanct = await conn.fetchrow("SELECT count(*) AS total, count(seen_at) AS seen FROM sanctuary_creations WHERE created_at >= now() - interval '7 days'")
    except asyncpg.UndefinedTableError:
        sanct = {"total": 0, "seen": 0}
    came = await conn.fetchval(
        """SELECT count(*) FROM (SELECT 1 FROM nijika_inbox WHERE task_kind='user_chat' AND created_at > now() - interval '7 days'
                                 GROUP BY (created_at AT TIME ZONE 'Asia/Tokyo')::date HAVING count(*) >= 3) t""")
    marks = await recent_marks(conn, sealer)

    def outcome(key: str, name: str, n: int | None, d: int | None, goals: tuple[float, float] | None, window: str, note: str = "") -> dict[str, Any]:
        return {"key": key, "name": name, "n": n, "d": d, "ratio": _frac(n, d) if n is not None and d else None,
                "goals": list(goals) if goals else None, "window": window, "note": note}

    confirmed = int(portrait.get("confirmed", 0))
    judged = confirmed + int(portrait.get("corrected", 0)) + int(portrait.get("dropped", 0))
    made_seen = int(briefs["seen"] or 0) + int((sanct["seen"] if sanct else 0) or 0)
    made_total = int(briefs["total"] or 0) + int((sanct["total"] if sanct else 0) or 0)
    outcomes = [
        outcome("reach", "主动搭话中，你点「懂我」的", reach["taken"], reach["taken"] + reach["refused"], None,
                "近 7 天", "只算你评价过的主动搭话，不含受托回报。没评价不算拒绝"),
        outcome("dont", "你点「别发这种」的", int(dont or 0), None, None, "近 14 天"),
        outcome("cards", "建议卡你接的", int(cards["took"]), int(cards["took"]) + int(cards["passed"]), (0.75, 0.85), "近 14 天"),
        outcome("portrait", "对你的理解准头", confirmed, judged, (0.9, 0.9), "全部"),
        outcome("made", "她做的东西你点开的", made_seen, made_total, None, "近 7 天"),
        outcome("came", "一周里你来聊的天数", int(came or 0), 7, None, "近 7 天"),
    ]
    return {
        "sampled_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "outcomes": outcomes,
        "marks": {"labels": VERDICTS, "answer_hours": ANSWER_HOURS, "recent": marks},
        "friction_open": await list_open_friction(conn, sealer, limit=14),
        "evolutions": await recent_evolutions(conn, limit=10),
    }


HER_OPS = ("status", "propose_improvement", "resolve_improvement")


async def her_op(
    st: Any,
    *,
    op: str,
    key: str = "",
    text: str = "",
    about: str = "",
    kind: str = "",
    status: str = "",
    item_id: int | None = None,
) -> dict[str, Any]:
    act = (op or "").strip().lower()
    async with st.pool.acquire() as conn:
        if act == "status":
            return {
                "ok": True,
                "marks_waiting": await recent_marks(conn, st.sealer, waiting_only=True),
                "friction_open": await list_open_friction(conn, st.sealer, limit=12),
                "evolutions": await recent_evolutions(conn, limit=8),
            }
        if act == "propose_improvement":
            if not (text or "").strip():
                return {"ok": False, "error": "text 写清要打磨的具体体验卡点或改进点子（含模块与现象）"}
            rec = await record_friction_signal(
                conn,
                st.sealer,
                kind="nijika_idea",
                module=kind or about or "space",
                dedupe_key=f"nijika:{key or about or text}",
                summary=text,
            )
            if rec is None:
                return {"ok": False, "error": "记录改进点子失败"}
            if rec["status"] != "open":
                state = {"shipped": "已结案", "dismissed": "已忽略"}.get(rec["status"], "不在待处理列表")
                return {"ok": True, "signal": rec, "note": f"找到原收件 #{rec['id']}（{state}），未重新收件。"}
            streams.publish_space_event("resource_changed", {"collection": "growth"})
            return {"ok": True, "signal": rec, "note": "已记入箱庭改进池，成长页可见，自进化轮次会优先消费。"}
        if act == "resolve_improvement":
            raw_st = (status or "").strip().lower()
            mod_hint = kind
            if not raw_st and (kind or "").strip().lower() in ("shipped", "dismissed", "dismiss", "drop", "open"):
                raw_st = (kind or "").strip().lower()
                mod_hint = ""
            if raw_st in ("", "shipped", "done", "resolved"):
                eff_status = "shipped"
            elif raw_st in ("dismissed", "dismiss", "drop"):
                eff_status = "dismissed"
            elif raw_st == "open":
                eff_status = "open"
            else:
                return {"ok": False, "error": "status 只能是 shipped、dismissed 或 open"}
            return await resolve_friction_signal(
                conn,
                st.sealer,
                signal_id=item_id,
                dedupe_key=key or about,
                module=mod_hint or "space",
                status=eff_status,
                note=text,
            )
    return {"ok": False, "error": "op 只能是 " + "、".join(HER_OPS)}


async def her_brief(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, Any]:
    waiting = await recent_marks(conn, sealer, waiting_only=True, limit=10)
    friction = await list_open_friction(conn, sealer, limit=6)
    return {
        "marks_waiting": len(waiting),
        "friction_open": len(friction) if isinstance(friction, list) else 0,
    }


async def _bg_populate_better_reply(pool: asyncpg.Pool, sealer: Sealer, message_id: int, transport: Any) -> None:
    try:
        async with pool.acquire() as conn:
            await generate_better_reply_for_mark(conn, sealer, message_id, transport=transport)
    except Exception:  # noqa: BLE001
        pass


async def api_mark(request: Request, who: Any) -> Response:
    body = await http_core._body(request)
    verdict = str(body.get("verdict") or "").strip()
    if verdict and verdict not in VERDICTS:
        return http_core._json(400, {"error": "bad_verdict", "detail": "verdict 只能是 got、missed、dont，或空串收回"})
    st = http_core.state
    mid = int(request.path_params["message_id"])
    async with st.pool.acquire() as conn:
        out = await set_mark(conn, mid, verdict, sealer=st.sealer)
    if out is None:
        return http_core._json(404, {"error": "not_found", "detail": "没有这句话，或这句不是她说的"})
    if _FERMI_REWRITE_ROUTE_VERIFIED and verdict in NEEDS_ANSWER and st.pool is not None:
        asyncio.create_task(_bg_populate_better_reply(st.pool, st.sealer, mid, getattr(st, "llm_transport", None)))
    streams.publish_space_event("resource_changed", {"collection": "growth", "reason": "chat_message_mark"})
    return http_core._json(200, out)


async def api_friction_report(request: Request, who: Any) -> Response:
    del who
    body = await http_core._body(request)
    kind = str(body.get("kind") or "").strip()
    if kind not in FRICTION_LABELS:
        return http_core._json(400, {"error": "bad_kind", "detail": "未知的摩擦信号类型"})
    summary_txt = str(body.get("summary") or "").strip()[:400]
    if not summary_txt:
        return http_core._json(400, {"error": "empty_summary", "detail": "summary 不能为空"})
    st = http_core.state
    async with st.pool.acquire() as conn:
        rec = await record_friction_signal(
            conn,
            st.sealer,
            kind=kind,
            module=str(body.get("module") or "space")[:40],
            dedupe_key=str(body.get("key") or "")[:120],
            summary=summary_txt,
        )
    return http_core._json(200, {"ok": rec is not None, "signal": rec})


async def api_friction_dismiss(request: Request, who: Any) -> Response:
    del who
    sid = int(request.path_params["signal_id"])
    body = await http_core._body(request)
    st = http_core.state
    async with st.pool.acquire() as conn:
        out = await resolve_friction_signal(conn, st.sealer, signal_id=sid, status="dismissed", note=str(body.get("note") or ""))
    if not out.get("ok"):
        return http_core._json(404, {"error": "not_found", "detail": out.get("error") or "未找到该信号"})
    return http_core._json(200, out)


async def api_growth(request: Request, who: Any) -> Response:
    st = http_core.state
    async with st.pool.acquire() as conn:
        return http_core._json(200, await metrics(conn, st.sealer))


async def page(request: Request, who: Any) -> Response:
    return RedirectResponse("/#/space/growth", status_code=302)


def routes() -> list[Route]:
    owner = http_core.api("sealed", owner_only=True)
    owner_write = http_core.api("write", owner_only=True)
    owner_telemetry = http_core.api("write", owner_only=True, audit_writes=False)
    return [
        Route("/growth", http_core.api("read", owner_only=True)(page), methods=["GET"]),
        Route("/api/growth", owner(api_growth), methods=["GET"]),
        Route("/api/growth/friction", owner_telemetry(api_friction_report), methods=["POST"]),
        Route("/api/growth/friction/{signal_id:int}/dismiss", owner_write(api_friction_dismiss), methods=["POST"]),
        Route("/api/chat/messages/{message_id:int}/mark", owner(api_mark), methods=["PUT"]),
    ]
