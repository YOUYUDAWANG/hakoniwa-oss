"""事件静音护盾的记账（shield_events）和今日分流统计；要人看的事件和信交给她（计划阶段 1.2）。

邮件消化（mail.py）和事件流水（events.py）按注意力规则（attention.py）把琐碎通知收起来以后，调 record_quiet 记一笔；
台面底沿那句「今天按你的静音规则收起了 N 条 · 归档 N 条」和观测台的同一行都读 shield_stats_today。

「15 分钟防抖合并」那一半（ingest_event、ingest_mail_signal、flush_coalesced_queue）2026-11-15 傍晚因为从没接上被删过一次，
当晚按 docs/plans/one-agent-20261115.md 阶段 1.2 接上了：事件路由落进收件箱、要人看的事件（events.route_pending → wake_for_event）
和两天内要回的信（mail.py → ingest_mail_signal）进来，普通的攒 15 分钟一批交给她（events 常驻循环 → flush_due），
紧急的当场交。工作空间可安静归档，需本人知道的再回到对话。
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
import re
from typing import Any
import unicodedata
from zoneinfo import ZoneInfo

import logging

import asyncpg

from . import apns, attention, chat_tasks, growth, interrupt_bandit, jimoty, life_transitions, mail_projection, nijika_bridge, proactivity_metrics, proactivity_policy, task_events, task_execution, task_reliability
from .seal import Sealer

log = logging.getLogger("hakoniwa.shield")

COALESCE_WINDOW_MINUTES = 15
NENRIN_NEXT_WINDOW_MINUTES = 30      # 外部会话刚写进年轮的「待用户」静默缓冲 30 分钟：当场定完关掉的不再跨平台回声打扰
QUIET_DISPOSITIONS: tuple[str, ...] = ("shielded", "auto_ledger", "auto_fixed")

_URGENT_KW_RE = re.compile(
    r"(?:conflict_blocked|紧急|urgent|critical|导师|逾期|催发货|未着|支付失败)",
    re.I,
)
_AUTO_LEDGER_RE = re.compile(r"(?:ledger|charge|receipt|记账|账单归档|消费流水)", re.I)
_AUTO_FIXED_RE = re.compile(r"(?:heal|healthcheck|auto_fix|巡检恢复|自动重试成功)", re.I)

_MAIL_RESEND_MARKER_RE = re.compile(
    r"(?:再送|再通知|再掲|リマインド|リマインダー|再度のご案内|再度のお知らせ|重发|再次提醒|提醒重发|"
    r"\b(?:re-?send|reminder|follow[- ]?up\s+reminder)\b)",
    re.I,
)
_MAIL_REPLY_PREFIX_RE = re.compile(r"^\s*(?:(?:re|fw|fwd|aw|sv|回复|回覆|转发|轉發)\s*[:：]\s*)+", re.I)
_MAIL_LEAD_BRACKET_RE = re.compile(r"^\s*(?:【([^】]{1,40})】|\[([^\]]{1,40})\]|〔([^〕]{1,40})〕|《([^》]{1,40})》)\s*")
_MAIL_META_TAG_RE = re.compile(
    r"^(?:"
    r"(?:再送|再通知|再掲|リマインド|リマインダー|再度のご案内|再度のお知らせ|重发|再次提醒|提醒重发|re-?send|reminder|follow[- ]?up)"
    r"|(?:重要|至急|緊急|必読|お知らせ|ご案内|連絡|通知|重要なお知らせ|important|urgent|notice|info)"
    r"|(?:\d{1,4}年)?\d{1,2}[月/.-]\d{1,2}日?(?:まで|締切|〆切|期限|必着|截止)?"
    r"|(?:締切|〆切|期限|截止)(?:間近|直前|迫る|のご案内|のお知らせ|[:：\s]*(?:\d{1,4}年)?\d{1,2}[月/.-]\d{1,2}日?(?:まで|必着)?)?"
    r"|(?:due|deadline)(?:\s+(?:soon|by\s+[\w/.-]+|[\w/.-]+))?"
    r")[\s!！?？・:：\-]*$",
    re.I,
)
_MAIL_TRAIL_RESEND_RE = re.compile(
    r"\s*(?:[（(【\[][^）)】\]]{0,24}(?:再送|再通知|再掲|リマインド|リマインダー|re-?send|reminder)[^）)】\]]{0,24}[）)】\]])\s*$",
    re.I,
)
_MAIL_CORE_STRIP_RE = re.compile(r"""[\s\-_|·・:：,，.。!！?？~～"'`「」『』()（）\[\]【】]+""")
_MAIL_ADDR_HOST_RE = re.compile(r"@([a-z0-9.\-]+\.[a-z]{2,})", re.I)
_MAIL_TRANSACTIONAL_KINDS = frozenset({
    "order", "receipt", "shipping", "bill", "travel", "appointment", "promo", "newsletter", "social",
})
_NODUE_MATTER_WINDOW_DAYS = 30


def _mail_base_domain(domain: str, sender: str = "") -> str:
    d = (domain or "").strip().lower()
    if not d and sender:
        m = _MAIL_ADDR_HOST_RE.search(sender)
        if m:
            d = m.group(1).lower()
    parts = [x for x in d.split(".") if x]
    if len(parts) <= 1:
        return ".".join(parts)
    n = (
        3
        if len(parts) >= 3
        and len(parts[-1]) == 2
        and parts[-2] in ("co", "ne", "or", "ac", "go", "com", "net", "org", "edu", "gov")
        else 2
    )
    return ".".join(parts[-n:])


def normalize_mail_subject_core(subject: str) -> str:
    """提取邮件主题的稳定事项核心：仅剥离 Re/Fwd、已知再送/截止日/通用提示前置标签与尾部再送标，绝不剥离【奨学金】【学位記】等业务识别标签。"""
    s = unicodedata.normalize("NFKC", subject or "").strip()
    if not s:
        return ""
    while True:
        prev = s
        s = _MAIL_REPLY_PREFIX_RE.sub("", s).strip()
        m = _MAIL_LEAD_BRACKET_RE.match(s)
        if m:
            inner = next((g for g in m.groups() if g is not None), "").strip()
            rest = s[m.end():].strip()
            if rest and inner and _MAIL_META_TAG_RE.fullmatch(inner):
                s = rest
        if s == prev:
            break
    s = _MAIL_TRAIL_RESEND_RE.sub("", s).strip()
    return _MAIL_CORE_STRIP_RE.sub("", s).lower()


def mail_matter_key(
    domain: str,
    subject: str,
    due: date | None,
    *,
    sender: str = "",
    message_id: str = "",
    order_ref: str = "",
) -> str:
    """计算同一封/同一手续邮件的稳定业务身份键（不含易波动的 school/deadline 分类，保留 order_ref 区分不同单据）。"""
    if str(message_id or "").startswith("wait:"):
        return ""
    ref_clean = str(order_ref or "").strip().lower()
    if jimoty.is_jimoty_post_ref(ref_clean):
        return f"mail_matter:jmty.jp:{ref_clean}"[:160]
    bdom = _mail_base_domain(domain, sender)
    core = normalize_mail_subject_core(subject)
    if not bdom or len(core) < 8:
        return ""
    hash_input = f"{core}#{ref_clean}" if ref_clean else core
    digest = hashlib.sha256(hash_input.encode("utf-8")).hexdigest()[:16]
    if due is not None:
        due_iso = due.isoformat() if hasattr(due, "isoformat") else str(due).strip()[:10]
        if due_iso:
            return f"mail_matter:{bdom}:{due_iso}:{digest}"[:160]
    return f"mail_matter:{bdom}:nodue:{digest}"[:160]


def should_dedupe_by_mail_matter(due: date | None, subject: str, *, mail_kind: str = "") -> bool:
    """保守启用跨邮件事项去重：
    1) 主题显式带再送/提醒标时启用（受 30 天时间窗约束）；
    2) 非交易/非电商类（如 school/deadline/work/other）且有明确截止日时启用；
    3) 订单/收据/物流/账单/出行/预约等模板化来信不因解析出同一日期而跨信折叠，防误吞两笔新单。"""
    if _MAIL_RESEND_MARKER_RE.search(unicodedata.normalize("NFKC", subject or "")):
        return True
    if due is not None and (mail_kind or "").strip().lower() not in _MAIL_TRANSACTIONAL_KINDS:
        return True
    return False


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    return now if now.tzinfo else now.replace(tzinfo=timezone.utc)


def _disposition_for_quiet(source: str, kind: str, title: str) -> str:
    blob = f"{source} {kind} {title}"
    if _AUTO_LEDGER_RE.search(blob):
        return "auto_ledger"
    if _AUTO_FIXED_RE.search(blob):
        return "auto_fixed"
    return "shielded"


# ---------- 交给她处理（2026-11-15，计划 docs/plans/one-agent-20261115.md 阶段 1.2） ----------
# 有变化时叫醒她：要人看的事件、要回的信进来，攒 15 分钟合成一批交给她；紧急的当场交。
# 她逐件判断，普通进度可留在工作空间，确需本人知道的按本轮投递方式告诉他。
# 回「（不打扰）」就不写；这一批对应的事件她看过以后不再留在收件箱（events_seen）。
NIGHT = (time(23, 30), time(7, 30))  # 默认静默时段（与 proactivity_policy / apns 对齐）；实际按用户策略实时生效
BATCHES_PER_HOUR = 4                 # 默认每小时最多交几批，实际按用户策略 hourly_batch_cap 生效
RECONCILE_SOURCE = "nenrin_reconcile"
RECONCILE_WINDOW_MINUTES = 2         # 外部会话连续写几条年轮事实时，合到一轮静默核销里
RECONCILE_CAP_PER_HOUR = 8
TOKYO = ZoneInfo("Asia/Tokyo")


def handle_prompt(
    lines: list[str], *, urgent: bool = False, more: int = 0, has_mail: bool = False, has_nenrin: bool = False
) -> str:
    from .plain_chat import SILENT_REPLY
    head = "【有件急事刚进来】" if urgent else f"【刚进来几件事，攒了一会儿一起给你（{len(lines) + more} 件）】"
    body = "\n".join(f"- {x}" for x in lines) + (f"\n- 还有 {more} 件没列出来，同类的照前面的办" if more else "")
    if has_mail:
        handling = (
            "[mail/...] 本轮可核实原信、整理本批邮件待办。日程等个人记录只读，不能联系对方。"
            "逐封看实际影响。无需回信也可能需要他行动，这类保留待办，及时提醒有时限或影响安排的变化。"
            "无需行动也无需提醒的，直接用 mail_info_done(id=...) 结办对应邮件，不写进给他的话。"
            "避免双卡重复。确需把邮件待办换成带具体选项的建议卡时，先收掉原待办再出卡。回信等他确认后再拟。"
            "对于ジモティー（jmty.jp）站内信提醒：绝不要再另建「打开ジモティー站内消息 / 去网页查看」查看卡与邮件待办并列；"
            "有站内读取能力时统一调 mail_site_message(op='message', post_title=..., poster=..., sender=..., reply_id=..., body=..., sent_at=..., mail_ids=[...]) 直达发送者与原话并自动按帖子/回复 ID 去重及结办同帖邮件待办；"
            "真实读取失败则调 mail_site_message(op='read_error', post_title=..., poster=..., reason=..., mail_ids=[...]) 诚实记录阻塞，绝不冒充已读或反复弹卡。"
        )
    else:
        handling = (
            "逐件用工具查清，在权限里能直接办的就办（可撤销的常规事不用问他）。"
            "要他拿主意的写成等他定的事（hakoniwa_nijika_action 的 suggest 或 inquire，一句话说清是什么事、给最多三个选项）。"
            "不用管的就算了。"
        )
    nenrin_hint = (
        "\n注意：来源为 [nenrin/...] 的待办带有 (nenrin_id=编号)。"
        "如果这件事确实还需要用户拍板而要建卡（hakoniwa_nijika_action 的 suggest 或 inquire），"
        "请务必传入 basis=编号，这样无论他在箱庭还是别的软件里拍板，两边都会自动同步销账，绝不再重问。"
        if has_nenrin
        else ""
    )
    return (f"{head}\n{body}\n{handling}{nenrin_hint}\n"
            "只用一两句告诉他需要知道的变化和下一步。"
            f"整批都不必告诉他时只回复「{SILENT_REPLY}」。")


def reconcile_prompt(
    facts: list[str],
    open_items: list[dict[str, Any]],
    open_concerns: list[dict[str, Any]],
) -> str:
    """外部会话往年轮写了新决定/新进展或关掉旧待办时，静默核对箱庭里是否还有已过时的「等你定」卡或「心事」。"""
    fact_block = "\n".join(f"- {x}" for x in facts)
    item_block = "\n".join(
        f"- #{it['id']} [{it['key']}] {it['title']}" + (f"（{it['why'][:140]}）" if it.get("why") else "")
        for it in open_items
    ) or "- （当前没有在挂的待定卡片）"
    concern_block = "\n".join(
        f"- #{c['id']} [{c['key']}] {c['title']}"
        for c in open_concerns
    ) or "- （当前没有进行中的心事）"
    return (
        "【静默对账 · 外部会话刚同步进年轮的新进展/决定】\n"
        f"刚进来的年轮变化：\n{fact_block}\n\n"
        f"箱庭现在还挂着的「等你定」卡片：\n{item_block}\n\n"
        f"箱庭现在还开着的「心事」：\n{concern_block}\n\n"
        "请逐条核对：\n"
        "1. 若某张「等你定」卡片已经由上述新事实决定、完成或明显过时，立刻调 hakoniwa_nijika_action(op='resolve_item', item_id=..., decision='withdraw', reason='...') 收起，不要留给 kumo 二次复核；\n"
        "2. 若某条「心事」已被上述新事实解决或取代，调 hakoniwa_nijika_concern(op='resolve', concern_id=..., note='...') 收掉。\n"
        "单向对账纪律：本轮只收起箱庭本地过时卡片与心事，不反向写或关闭年轮事实；没关系或证据不足的条目不要误收。本轮是静默对账，不要向用户发消息，处理完直接回复「（不打扰）」。"
    )


async def enqueue_nenrin_reconcile(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    fact_id: int | str | None,
    project: str,
    category: str,
    text: str,
    change_kind: str = "created",
    now: datetime | None = None,
) -> bool:
    """年轮出现外部新 decision / verified 或关闭 next 时，若箱庭确有在挂的待定卡（或决定类变更且有开着的心事），排入 2 分钟防抖静默核销。"""
    fid = str(fact_id or "").strip()
    if not fid:
        return False
    has_open_items = bool(await conn.fetchval(
        "SELECT 1 FROM butler_items WHERE mode='suggested' AND status IN ('open', 'later') LIMIT 1"
    ))
    has_open_concerns = False
    if not has_open_items and (category == "decision" or change_kind == "closed"):
        has_open_concerns = bool(await conn.fetchval(
            "SELECT 1 FROM concerns WHERE status IN ('open', 'waiting') LIMIT 1"
        ))
    if not has_open_items and not has_open_concerns:
        return False
    ts = _utc_now(now)
    dedupe_key = f"{RECONCILE_SOURCE}:{change_kind}:{fid}"[:160]
    if await conn.fetchval(
        "SELECT 1 FROM shield_events WHERE dedupe_key = $1 AND occurred_at >= $2::timestamptz - interval '6 hours' LIMIT 1",
        dedupe_key,
        ts,
    ):
        return False
    title = f"#{fid} [{project or '未归类'}/{category}/{change_kind}]"[:200]
    summary = " ".join(str(text or "").split())[:500]
    payload = {"fact_id": fid, "project": project, "category": category, "change_kind": change_kind}
    await conn.execute(
        """INSERT INTO shield_events
           (source, kind, dedupe_key, tier, disposition, rule_key, title_sealed, summary_sealed,
            payload_sealed, window_until, occurred_at)
           VALUES ($1, $2, $3, 'normal', 'queued', '', $4, $5, $6, $7, $8)""",
        RECONCILE_SOURCE,
        f"{change_kind}.{category}"[:64],
        dedupe_key,
        sealer.seal(title),
        sealer.seal(summary) if summary else "",
        sealer.seal(json.dumps(payload, ensure_ascii=False)),
        ts + timedelta(minutes=RECONCILE_WINDOW_MINUTES),
        ts,
    )
    return True


def _decode_payload_dict(sealer: Sealer, raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        opened = sealer.open(str(raw))
        pl = json.loads(opened) if opened else {}
        return pl if isinstance(pl, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _event_ids(payloads: list[dict[str, Any]]) -> list[int]:
    out = []
    for p in payloads:
        v = p.get("event_id") if isinstance(p, dict) else None
        if isinstance(v, int) or (isinstance(v, str) and v.isdigit()):
            out.append(int(v))
    return out


def _topic(texts: list[str]) -> str | None:
    """这一批事件属于哪一段常驻对话（计划阶段 2.5）：每一件都认到同一段才算，她看完要说的话就写进那段；否则照旧写进「虹夏找你」。"""
    from .plain_chat import pin_for_text
    keys = {pin_for_text(t) for t in texts}
    return next(iter(keys)) if len(keys) == 1 and None not in keys else None


async def wake_for_event(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    event_id: int,
    source: str,
    kind: str,
    title: str,
    body: str = "",
    urgency: str = "normal",
    nenrin_fact_id: int | None = None,
    external_id: str = "",
    window_minutes: int | None = None,
) -> dict[str, Any]:
    """事件路由落进收件箱、要人看的那条：交给她（普通 15 分钟合并，年轮「待用户」静默缓冲 30 分钟，紧急当场交）。"""
    payload: dict[str, Any] = {"event_id": int(event_id)}
    ext_clean = str(external_id or "").strip()
    if ext_clean:
        payload["external_id"] = ext_clean[:120]
        dkey = f"event:{source}:{kind}:{ext_clean}"[:160]
    else:
        dkey = f"event:{int(event_id)}"
    win = window_minutes if window_minutes is not None else COALESCE_WINDOW_MINUTES
    if source == "nenrin" and nenrin_fact_id is not None:
        payload["nenrin_fact_id"] = int(nenrin_fact_id)
        dkey = f"nenrin_next:{int(nenrin_fact_id)}"
        if window_minutes is None:
            win = NENRIN_NEXT_WINDOW_MINUTES
    return await ingest_event(
        conn, sealer, source=source, kind=kind, title=title, summary=body, urgency=urgency,
        payload=payload, dedupe_key=dkey, window_minutes=win,
    )


async def cancel_closed_nenrin(conn: asyncpg.Connection, fact_ids: list[int], *, now: datetime | None = None) -> dict[str, int]:
    """源头年轮事实已关闭时，确定性取消尚在 30 分钟缓冲窗里的唤醒事件，并结案对应 events 收件箱条目。"""
    clean_ids = sorted({int(x) for x in fact_ids if isinstance(x, int) and not isinstance(x, bool) and x > 0})
    if not clean_ids:
        return {"cancelled_shield": 0, "closed_events": 0}
    ts = _utc_now(now)
    dkeys = [f"nenrin_next:{fid}" for fid in clean_ids]
    s_rows = await conn.fetch(
        """UPDATE shield_events
           SET disposition = 'auto_fixed', flushed_at = $2
           WHERE disposition = 'queued' AND dedupe_key = ANY($1::text[])
           RETURNING id""",
        dkeys,
        ts,
    )
    e_rows = await conn.fetch(
        """UPDATE events
           SET status = 'done', note = '源头年轮事实已关闭，自动结案'
           WHERE source = 'nenrin'
             AND status = 'inbox'
             AND external_id LIKE 'created:%'
             AND split_part(external_id, ':', 2) = ANY($1::text[])
           RETURNING id""",
        [str(fid) for fid in clean_ids],
    )
    return {"cancelled_shield": len(s_rows), "closed_events": len(e_rows)}


async def dispatch_life_transitions(
    pool: asyncpg.Pool,
    sealer: Sealer,
    touched_days: list[date] | set[date],
    *,
    tz_id: str = "Asia/Tokyo",
) -> dict[str, Any]:
    """统一生活态切换唤醒转发入口（与 event_coalescer 共用 router 循环，避免 events→nijika_bridge 循环依赖）。"""
    return await life_transitions.evaluate_and_dispatch(pool, sealer, touched_days, tz_id=tz_id)


async def flush_apns_outbox(pool: asyncpg.Pool, sealer: Sealer, settings: Any) -> dict[str, int]:
    """消费 APNs 推送出箱（未配 .p8 密钥时零开销返回）。"""
    return await apns.process_outbox(pool, sealer, settings)


def _quiet_window_key(local_dt: datetime) -> str:
    """生成当前夜间免打扰窗口的确定性标识键（同一免打扰窗口 / 同一天最多记一次观测）。"""
    win_date = local_dt.date()
    if NIGHT[0] > NIGHT[1] and local_dt.time() < NIGHT[1]:
        win_date = win_date - timedelta(days=1)
    return f"night_window:{win_date.isoformat()}"


def _hourly_cap_window_key(local_dt: datetime) -> str:
    """生成当前小时配额窗口的确定性标识键（同一小时窗口内最多记一次观测）。"""
    return f"hourly_cap:{local_dt.strftime('%Y-%m-%dT%H')}"


def _bandit_defer_topic_key(defer_ids: list[int]) -> str:
    """按待延后批次事件 ID 签名生成确定性标识键，避免同一批事件在专注期重复轮询刷屏。"""
    sig = hashlib.sha256(",".join(str(x) for x in sorted(defer_ids)).encode("utf-8")).hexdigest()[:16]
    return f"focus_defer:{sig}"


async def flush_due(pool: asyncpg.Pool, sealer: Sealer, *, now: datetime | None = None) -> dict[str, Any]:
    """到点的那批交给她：按用户主动打扰策略（静默时段 / 专注免打扰 / 类别开关 / 每小时上限）控制普通批次，故障告警与静默年轮对账照常透传。"""
    ts = _utc_now(now)
    try:
        return await _flush_due_inner(pool, sealer, ts=ts)
    finally:
        # Phase B (B2b/B4/P1-02/R5 P0-03): 外层业务事务之外运行独立执行器对账（注入生产停止重试与快照观测）、审批续跑恢复与事件发件箱消费者
        try:
            await task_execution.reconcile_pending_executions(
                pool,
                sealer,
                stop_workshop_fn=chat_tasks.make_production_stop_workshop_fn(pool),
                snapshot_status_fn=chat_tasks.observe_kettu_snapshot_status,
            )
        except Exception:  # noqa: BLE001
            log.warning("task_execution: reconcile_pending_executions failed", exc_info=True)
        recover_launch_fn = chat_tasks._runtime_hooks.get("recover_launch")
        try:
            await task_reliability.reconcile_pending_resumes(pool, sealer, recover_launch_fn=recover_launch_fn)
        except Exception:  # noqa: BLE001
            log.warning("task_reliability: reconcile_pending_resumes failed", exc_info=True)
        start_turn_fn = chat_tasks._runtime_hooks.get("start_turn")
        if start_turn_fn is not None:
            try:
                # R6 P0-D：生产调用透传原始 now（None）以强制使用数据库真实 now() 核验租约，仅测试显式传入 synthetic clock 才覆盖
                await task_events.process_pending_triggers(
                    pool, sealer, start_turn_fn=start_turn_fn, recover_launch_fn=recover_launch_fn, now=now
                )
            except Exception:  # noqa: BLE001
                log.warning("task_events: flush_due trigger sweep failed", exc_info=True)


async def _flush_due_inner(pool: asyncpg.Pool, sealer: Sealer, *, ts: datetime) -> dict[str, Any]:
    local_dt = ts.astimezone(TOKYO)
    async with pool.acquire() as conn:
        policy = await proactivity_policy.load_policy(conn, now=ts)
        dnd_on = proactivity_policy.is_dnd_active_for(ts, policy)
        in_night = proactivity_policy.is_quiet_hours_for(ts, policy)
        batches_off = not bool(policy.get("allow_event_batches", True))
        hourly_cap = max(1, int(policy.get("hourly_batch_cap") or BATCHES_PER_HOUR))
        fault_only = dnd_on or in_night or batches_off

        if batches_off:
            # 长期关闭事件汇总时直接收纳到期普通事件，避免日后重新开启时积压集中轰炸（故障/对账与受保护委托项绝不误收纳）
            shielded_count = 0
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock_shared(hashtext($1))", proactivity_policy.LOCK_KEY)
                fresh_pol = await proactivity_policy.load_policy(conn, now=ts)
                if not bool(fresh_pol.get("allow_event_batches", True)):
                    cand_rows = await conn.fetch(
                        """SELECT id, source, kind, title_sealed, summary_sealed, payload_sealed
                           FROM shield_events
                           WHERE disposition = 'queued' AND window_until <= $1
                             AND NOT (
                                 source IN ('ops', 'watch', 'github', $2)
                                 OR kind ILIKE '%fail%' OR kind ILIKE '%fault%' OR kind ILIKE '%error%'
                             )
                           FOR UPDATE SKIP LOCKED""",
                        ts,
                        RECONCILE_SOURCE,
                    )
                    to_shield: list[int] = []
                    for r in cand_rows:
                        ttl = sealer.open(r["title_sealed"]) if r["title_sealed"] else ""
                        summ = sealer.open(r["summary_sealed"]) if r["summary_sealed"] else ""
                        pl_d = _decode_payload_dict(sealer, r["payload_sealed"])
                        item_d = {"source": str(r["source"] or ""), "kind": str(r["kind"] or ""), "title": ttl, "summary": summ}
                        if growth.ops_protection_flags(item_d, pl_d):
                            continue
                        to_shield.append(int(r["id"]))
                    if to_shield:
                        await conn.execute(
                            """UPDATE shield_events
                               SET disposition = 'shielded',
                                   rule_key = 'policy:event_batches_off',
                                   flushed_at = $2
                               WHERE id = ANY($1::bigint[])""",
                            to_shield,
                            ts,
                        )
                        shielded_count = len(to_shield)
            if shielded_count:
                await proactivity_metrics.record_reach_decision(
                    conn,
                    source="coalescer",
                    decision="suppressed",
                    reason="category_paused",
                    topic_key=f"policy:event_batches_off:{local_dt.strftime('%Y-%m-%dT%H')}",
                    created_at=ts,
                    dedupe_window=timedelta(hours=1),
                )

        if fault_only:
            has_fault_or_reconcile = await conn.fetchval(
                """SELECT 1 FROM shield_events
                   WHERE disposition = 'queued' AND window_until <= $1
                     AND (source IN ('ops', 'watch', 'github', $2)
                          OR kind ILIKE '%fail%' OR kind ILIKE '%fault%' OR kind ILIKE '%error%')
                   LIMIT 1""",
                ts,
                RECONCILE_SOURCE,
            )
            if not has_fault_or_reconcile:
                if batches_off:
                    return {"ok": True, "flushed_count": 0, "held": "category_paused"}
                has_due_candidate = await conn.fetchval(
                    "SELECT 1 FROM shield_events WHERE disposition = 'queued' AND window_until <= $1 LIMIT 1",
                    ts,
                )
                if has_due_candidate:
                    if dnd_on:
                        await proactivity_metrics.record_reach_decision(
                            conn,
                            source="coalescer",
                            decision="suppressed",
                            reason="dnd_active",
                            topic_key=proactivity_policy.dnd_window_key(policy),
                            created_at=ts,
                            dedupe_window=timedelta(hours=24),
                        )
                    else:
                        await proactivity_metrics.record_reach_decision(
                            conn,
                            source="coalescer",
                            decision="suppressed",
                            reason="quiet_hours",
                            topic_key=proactivity_policy.quiet_window_key(local_dt, policy),
                            created_at=ts,
                            dedupe_window=timedelta(hours=24),
                        )
                return {"ok": True, "flushed_count": 0, "held": "dnd" if dnd_on else "night"}
        sent = await conn.fetchval(
            "SELECT count(*) FROM nijika_inbox WHERE sender='event_coalescer' AND task_kind='agent_note' "
            "AND payload->'context'->>'signal_kind' = 'coalesced_batch' AND created_at > $1::timestamptz - interval '1 hour'", ts)
        if int(sent or 0) >= hourly_cap:
            has_ops_or_reconcile = await conn.fetchval(
                """SELECT 1 FROM shield_events
                   WHERE disposition = 'queued' AND window_until <= $1
                     AND (source IN ('ops', 'watch', 'github', $2)
                          OR kind ILIKE '%fail%' OR kind ILIKE '%fault%' OR kind ILIKE '%error%')
                   LIMIT 1""",
                ts,
                RECONCILE_SOURCE,
            )
            if not has_ops_or_reconcile:
                has_due_candidate = await conn.fetchval(
                    """SELECT 1 FROM shield_events
                       WHERE disposition = 'queued' AND window_until <= $1
                         AND ($2::boolean = false
                              OR source IN ('ops', 'watch', 'github', $3)
                              OR kind ILIKE '%fail%' OR kind ILIKE '%fault%' OR kind ILIKE '%error%')
                       LIMIT 1""",
                    ts,
                    fault_only,
                    RECONCILE_SOURCE,
                )
                if has_due_candidate:
                    await proactivity_metrics.record_reach_decision(
                        conn,
                        source="coalescer",
                        decision="suppressed",
                        reason="budget",
                        topic_key=_hourly_cap_window_key(local_dt),
                        created_at=ts,
                        dedupe_window=timedelta(hours=1),
                    )
                return {"ok": True, "flushed_count": 0, "held": "hourly_cap"}
            # 满额时仍允许静默对账与纯运维/故障静默巡检透传（不占用 coalesced_batch 配额）
            return await flush_coalesced_queue(conn, sealer, now=ts, fault_only=True, hourly_cap=hourly_cap)
        return await flush_coalesced_queue(conn, sealer, now=ts, fault_only=fault_only, hourly_cap=hourly_cap)


async def record_quiet(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    source: str,
    kind: str = "",
    title: str = "",
    tier: str = "mute",
    rule_key: str = "",
    dedupe_key: str = "",
    now: datetime | None = None,
) -> int | None:
    """只记一笔：现有管线（邮件消化、事件流水）已经按注意力规则把这条收起来了，这里把它记进 shield_events。

    2026-11-12：静音其实一直在生效（mail.extract、events.route 里的注意力规则），只是从没记过账，
    线上 shield_events 是 0 行，台面上那句「替你接住了」就成了没有依据的话。这个函数只补记账：
    不排队、不唤醒虹夏；同一个 dedupe_key 只记一次；记不成只回滚这一笔，不影响主流程。"""
    try:
        src = (source or "external").strip()[:64]
        knd = (kind or "event").strip()[:64]
        ttl = (title or "").strip()[:200]
        lvl = tier if tier in ("mute", "quiet") else "mute"
        key = (dedupe_key or "")[:160]
        async with conn.transaction():   # 已在事务里时这是保存点
            if key and await conn.fetchval("SELECT 1 FROM shield_events WHERE dedupe_key = $1 LIMIT 1", key):
                return None
            rec_ts = _utc_now(now)
            rid = int(await conn.fetchval(
                """INSERT INTO shield_events
                   (source, kind, dedupe_key, tier, disposition, rule_key, title_sealed, occurred_at)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8) RETURNING id""",
                src, knd, key, lvl, _disposition_for_quiet(src, knd, ttl), (rule_key or "")[:80],
                sealer.seal(ttl) if ttl else "", rec_ts,
            ))
            await proactivity_metrics.record_reach_decision(
                conn,
                source=src,
                decision="suppressed",
                reason="muted",
                topic_key=(rule_key or key or knd)[:160],
                created_at=rec_ts,
            )
            return rid
    except Exception:  # noqa: BLE001 — 记账失败不能拖住邮件和事件的处理
        log.warning("record_quiet failed for %s/%s", source, kind, exc_info=True)
        return None


def _is_retryable_failed_shield(dup: asyncpg.Record) -> bool:
    """上次任务以 error/cancelled 结束且无实际送达证据（未写主对话消息且无 fallback_delivered）时，允许重试恢复。
    不以 nijika_inbox.reply 是否为空作为送达凭据，因为流式中途断线也会在 error 时保存半截回复。"""
    return (
        dup["disposition"] in ("dispatched", "coalesced")
        and dup["inbox_task_id"] is not None
        and dup["inbox_status"] in ("error", "cancelled")
        and dup["fallback_delivered"] != "true"
        and not bool(dup["has_delivered_msg"])
    )


async def _find_matter_duplicate(
    conn: asyncpg.Connection,
    mkey: str,
    *,
    exclude_shield_id: int | None = None,
    exclude_queued: bool = False,
    sealer: Sealer | None = None,
    mail_meta: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> asyncpg.Record | dict[str, Any] | None:
    """在已持 shield_matter 锁的事务内检查同一业务事项是否已排队/已送达（含升级前历史兄弟信兜底）。"""
    if not mkey:
        return None
    ref_now = _utc_now(now or (mail_meta.get("now") if isinstance(mail_meta, dict) else None))
    is_nodue = ":nodue:" in mkey
    skip_disps = list(QUIET_DISPOSITIONS) + (["queued"] if exclude_queued else [])
    if is_nodue:
        mdup = await conn.fetchrow(
            """SELECT s.id, s.tier, s.disposition, s.inbox_task_id,
                      i.bridge_status AS inbox_status,
                      COALESCE(i.payload #>> '{context,fallback_delivered}', '') AS fallback_delivered,
                      (i.run_id IS NOT NULL AND EXISTS (
                          SELECT 1 FROM chat_messages cm WHERE cm.run_id = i.run_id AND cm.role = 'assistant'
                      )) AS has_delivered_msg
               FROM shield_events s
               LEFT JOIN nijika_inbox i ON i.id = s.inbox_task_id
               WHERE s.matter_key <> ''
                 AND s.matter_key = $1
                 AND ($2::bigint IS NULL OR s.id <> $2)
                 AND s.disposition <> ALL($3::text[])
                 AND s.occurred_at >= $4::timestamptz - make_interval(days => $5)
               ORDER BY s.id DESC
               LIMIT 1""",
            mkey,
            exclude_shield_id,
            skip_disps,
            ref_now,
            _NODUE_MATTER_WINDOW_DAYS,
        )
    else:
        mdup = await conn.fetchrow(
            """SELECT s.id, s.tier, s.disposition, s.inbox_task_id,
                      i.bridge_status AS inbox_status,
                      COALESCE(i.payload #>> '{context,fallback_delivered}', '') AS fallback_delivered,
                      (i.run_id IS NOT NULL AND EXISTS (
                          SELECT 1 FROM chat_messages cm WHERE cm.run_id = i.run_id AND cm.role = 'assistant'
                      )) AS has_delivered_msg
               FROM shield_events s
               LEFT JOIN nijika_inbox i ON i.id = s.inbox_task_id
               WHERE s.matter_key <> ''
                 AND s.matter_key = $1
                 AND ($2::bigint IS NULL OR s.id <> $2)
                 AND s.disposition <> ALL($3::text[])
               ORDER BY s.id DESC
               LIMIT 1""",
            mkey,
            exclude_shield_id,
            skip_disps,
        )
    if mdup is not None and not _is_retryable_failed_shield(mdup):
        return mdup

    if is_nodue:
        reached = await conn.fetchval(
            """SELECT 1 FROM her_reach_log
               WHERE subject_key = $1 AND held = ''
                 AND created_at >= $2::timestamptz - make_interval(days => $3)
               LIMIT 1""",
            mkey,
            ref_now,
            _NODUE_MATTER_WINDOW_DAYS,
        )
    else:
        reached = await conn.fetchval(
            "SELECT 1 FROM her_reach_log WHERE subject_key = $1 AND held = '' LIMIT 1",
            mkey,
        )
    if reached:
        return {"id": 0, "tier": "normal", "disposition": "dispatched", "inbox_task_id": None}

    # 兼容升级前存量历史邮件（shield_events.matter_key 为空）：按同基础域名 + 同截止日（或 30 天内无截止）缩小候选再比对
    if sealer is not None and isinstance(mail_meta, dict) and mail_meta.get("message_id"):
        cur_mid = str(mail_meta["message_id"])
        due_val = mail_meta.get("due")
        bdom = _mail_base_domain(str(mail_meta.get("domain") or ""), str(mail_meta.get("sender") or ""))
        if not bdom:
            return None
        sibs = await mail_projection.fetch_coalescer_sibling_mails(
            conn,
            exclude_id=cur_mid,
            base_domain=bdom,
            due=due_val,
            ref_now=ref_now,
            lookback_days=_NODUE_MATTER_WINDOW_DAYS,
        )
        for sib in sibs:
            try:
                sib_subj = sealer.open(sib["subject"]) if sib["subject"] else ""
                sib_dom = str(sib["sender_domain"] or "")
                sib_sender = "" if sib_dom else (sealer.open(sib["sender"]) if sib["sender"] else "")
            except Exception:  # noqa: BLE001 — 单封旧密文损坏/换钥(InvalidTag)隔离跳过，绝不回滚整批收信
                continue
            sib_mk = mail_matter_key(
                sib_dom,
                sib_subj,
                sib["due"],
                sender=sib_sender,
                message_id=str(sib["message_id"]),
                order_ref=str(sib["order_ref"] or ""),
            )
            if sib_mk != mkey:
                continue
            sib_dup = await conn.fetchrow(
                """SELECT s.id, s.tier, s.disposition, s.inbox_task_id,
                          i.bridge_status AS inbox_status,
                          COALESCE(i.payload #>> '{context,fallback_delivered}', '') AS fallback_delivered,
                          (i.run_id IS NOT NULL AND EXISTS (
                              SELECT 1 FROM chat_messages cm WHERE cm.run_id = i.run_id AND cm.role = 'assistant'
                          )) AS has_delivered_msg
                   FROM shield_events s
                   LEFT JOIN nijika_inbox i ON i.id = s.inbox_task_id
                   WHERE s.dedupe_key = $1
                     AND ($2::bigint IS NULL OR s.id <> $2)
                     AND s.disposition <> ALL($3::text[])
                   ORDER BY s.id DESC
                   LIMIT 1""",
                f"mail:{sib['message_id']}"[:160],
                exclude_shield_id,
                skip_disps,
            )
            if sib_dup is not None and not _is_retryable_failed_shield(sib_dup):
                return sib_dup
            if sib["done_at"] is not None:
                return {"id": 0, "tier": "normal", "disposition": "dispatched", "inbox_task_id": None}
    return None


async def _find_active_or_delivered_shield(
    conn: asyncpg.Connection,
    dedupe_key: str,
    *,
    matter_key: str = "",
    check_matter: bool = False,
    sealer: Sealer | None = None,
    mail_meta: dict[str, Any] | None = None,
) -> asyncpg.Record | dict[str, Any] | None:
    """在事务内按稳定 dedupe_key（及可选稳定业务 matter_key）串行加锁判重；若上次派发任务失败且未送达则放行重试。"""
    dkey = (dedupe_key or "").strip()[:160]
    mkey = (matter_key or "").strip()[:160]
    use_matter = bool(check_matter and mkey)
    if not dkey and not use_matter:
        return None
    # 固定加锁顺序（先 matter_key 再 dedupe_key），避免并发不同 message_id 同事项时死锁
    if use_matter:
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"shield_matter:{mkey}")
    if dkey:
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"shield_dedupe:{dkey}")
        dup = await conn.fetchrow(
            """SELECT s.id, s.tier, s.disposition, s.inbox_task_id,
                      i.bridge_status AS inbox_status,
                      COALESCE(i.payload #>> '{context,fallback_delivered}', '') AS fallback_delivered,
                      (i.run_id IS NOT NULL AND EXISTS (
                          SELECT 1 FROM chat_messages cm WHERE cm.run_id = i.run_id AND cm.role = 'assistant'
                      )) AS has_delivered_msg
               FROM shield_events s
               LEFT JOIN nijika_inbox i ON i.id = s.inbox_task_id
               WHERE s.dedupe_key = $1
               ORDER BY s.id DESC
               LIMIT 1""",
            dkey,
        )
        if dup is not None and not _is_retryable_failed_shield(dup):
            return dup

    if use_matter:
        return await _find_matter_duplicate(
            conn,
            mkey,
            sealer=sealer,
            mail_meta=mail_meta,
        )
    return None


async def ingest_event(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    source: str,
    kind: str = "",
    title: str,
    summary: str = "",
    urgency: str = "normal",
    payload: dict[str, Any] | None = None,
    dedupe_key: str = "",
    matter_key: str = "",
    check_matter: bool = False,
    mail_meta: dict[str, Any] | None = None,
    now: datetime | None = None,
    window_minutes: int = COALESCE_WINDOW_MINUTES,
    allow_override: bool = False,
) -> dict[str, Any]:
    """评估单条外部/系统事件并执行静音拦截、防抖排队或 0 秒直通唤醒。"""
    ts = _utc_now(now)
    src = (source or "external").strip()[:64]
    knd = (kind or "event").strip()[:64]
    ttl = (title or src).strip()[:200]
    summ = (summary or "").strip()[:500]
    urg = (urgency or "normal").strip().lower()
    mkey = (matter_key or "").strip()[:160]

    if allow_override:
        verdict, matched_rule = "allow", None
    else:
        rules = await attention.list_rules(conn)
        payload_txt = attention.payload_search_text(payload)
        hifi_orders: set[str] = set()
        if attention.maybe_needs_hifi_order_lookup(src, ttl, summ, payload_txt):
            hifi_orders = await attention.load_mercari_shops_hifi_orders(conn, sealer)
        verdict, matched_rule = attention.evaluate_event(
            rules,
            source=src,
            kind=knd,
            title=f"{ttl} {summ}".strip(),
            urgency=urg,
            summary=summ,
            payload_text=payload_txt,
            known_hifi_orders=hifi_orders,
        )
    rule_key = str((matched_rule or {}).get("rule_key") or "")

    # 决定分流层级（煤炉 Shops HiFi 卖家侧窄规则即使带「催发货」紧急词也强制静音，平台安全已在规则内放行）
    if verdict in ("mute", "quiet") and (
        urg not in ("urgent", "critical") or rule_key == attention.MERCARI_SHOPS_HIFI_RULE_KEY
    ):
        tier = verdict
    elif urg in ("urgent", "critical") or _URGENT_KW_RE.search(f"{src} {knd} {ttl} {summ}"):
        tier = "urgent"
    else:
        tier = "normal"

    eff_payload: dict[str, Any] = dict(payload or {})
    if mkey and check_matter:
        eff_payload["check_matter"] = True
    sealed_title = sealer.seal(ttl) if ttl else ""
    sealed_sum = sealer.seal(summ) if summ else ""
    sealed_payload = sealer.seal(json.dumps(eff_payload, ensure_ascii=False)) if eff_payload else ""

    inbox_task_id: int | None = None
    woke_brain = False

    async with conn.transaction():
        is_jmty_burst = bool(mkey and mkey.startswith("mail_matter:jmty.jp:") and tier not in ("mute", "quiet"))
        if is_jmty_burst:
            check_matter = False
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"shield_matter:{mkey}")
            burst_dup = await conn.fetchrow(
                """SELECT s.id, s.tier, s.disposition, s.inbox_task_id,
                          i.bridge_status AS inbox_status,
                          COALESCE(i.payload #>> '{context,fallback_delivered}', '') AS fallback_delivered,
                          (i.run_id IS NOT NULL AND EXISTS (
                              SELECT 1 FROM chat_messages cm WHERE cm.run_id = i.run_id AND cm.role = 'assistant'
                          )) AS has_delivered_msg
                   FROM shield_events s
                   LEFT JOIN nijika_inbox i ON i.id = s.inbox_task_id
                   WHERE s.matter_key = $1
                     AND (
                         s.disposition = 'queued'
                         OR (s.disposition IN ('coalesced', 'dispatched')
                             AND s.occurred_at >= $2::timestamptz - make_interval(mins => $3))
                     )
                   ORDER BY s.id DESC LIMIT 1""",
                mkey,
                ts,
                jimoty.BURST_DEDUPE_MINUTES,
            )
            if burst_dup is not None and not _is_retryable_failed_shield(burst_dup):
                # 同帖连发 A->B 时，若 A 仍在排队中且可能被新信 B 折叠结办，就地把 queued 记录刷新指向最新信 B，
                # 确保只唤醒 1 次且到点 flush 时不会因旧信 A 已结办而把 B 一并丢弃。
                if burst_dup["disposition"] == "queued":
                    await conn.execute(
                        """UPDATE shield_events
                           SET dedupe_key = CASE WHEN $2 <> '' THEN $2 ELSE dedupe_key END,
                               title_sealed = CASE WHEN $3 <> '' THEN $3 ELSE title_sealed END,
                               summary_sealed = CASE WHEN $4 <> '' THEN $4 ELSE summary_sealed END,
                               payload_sealed = CASE WHEN $5 <> '' THEN $5 ELSE payload_sealed END,
                               occurred_at = GREATEST(occurred_at, $6)
                           WHERE id = $1 AND disposition = 'queued' AND occurred_at <= $6""",
                        int(burst_dup["id"]),
                        (dedupe_key or "").strip()[:160],
                        sealed_title,
                        sealed_sum,
                        sealed_payload,
                        ts,
                    )
                await proactivity_metrics.record_reach_decision(
                    conn,
                    source=src,
                    decision="suppressed",
                    reason="dedupe",
                    topic_key=mkey or dedupe_key or knd,
                    created_at=ts,
                )
                return {
                    "ok": True,
                    "deduplicated": True,
                    "shield_event_id": int(burst_dup["id"]),
                    "tier": burst_dup["tier"],
                    "disposition": burst_dup["disposition"],
                    "inbox_task_id": int(burst_dup["inbox_task_id"]) if burst_dup["inbox_task_id"] is not None else None,
                    "woke_brain": False,
                }
        if dedupe_key or (check_matter and mkey):
            dup = await _find_active_or_delivered_shield(
                conn,
                dedupe_key,
                matter_key=mkey,
                check_matter=bool(check_matter and tier not in ("mute", "quiet")),
                sealer=sealer,
                mail_meta=mail_meta,
            )
            if dup is not None:
                await proactivity_metrics.record_reach_decision(
                    conn,
                    source=src,
                    decision="suppressed",
                    reason="dedupe",
                    topic_key=mkey or dedupe_key or knd,
                    created_at=ts,
                )
                return {
                    "ok": True,
                    "deduplicated": True,
                    "shield_event_id": int(dup["id"]) if dup["id"] else None,
                    "tier": dup["tier"],
                    "disposition": dup["disposition"],
                    "inbox_task_id": int(dup["inbox_task_id"]) if dup["inbox_task_id"] is not None else None,
                    "woke_brain": False,
                }

        if tier in ("mute", "quiet"):
            disp = _disposition_for_quiet(src, knd, f"{ttl} {summ}")
            row_id = await conn.fetchval(
                """INSERT INTO shield_events
                   (source, kind, dedupe_key, matter_key, tier, disposition, rule_key, title_sealed, summary_sealed, payload_sealed, occurred_at)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
                   RETURNING id""",
                src,
                knd,
                dedupe_key[:160],
                mkey,
                tier,
                disp,
                rule_key,
                sealed_title,
                sealed_sum,
                sealed_payload,
                ts,
            )
            await proactivity_metrics.record_reach_decision(
                conn,
                source=src,
                decision="suppressed",
                reason="muted",
                topic_key=rule_key or mkey or dedupe_key or knd,
                created_at=ts,
            )
        elif tier == "urgent":
            disp = "dispatched"
            mid = str(eff_payload.get("message_id") or "").strip() if src == "mail" else ""
            mail_tag = f" (mail_id={mid})" if mid else ""
            urgent_item = {"source": src, "kind": knd, "title": ttl, "summary": summ}
            urgent_protected = growth.ops_protection_flags(urgent_item, eff_payload)
            is_ops_urgent = growth.is_pure_ops_item(urgent_item, eff_payload)
            prompt = handle_prompt(
                [f"[{src}/{knd}] {ttl}{mail_tag}" + (f"：{summ}" if summ else "")],
                urgent=True,
                has_mail=(src == "mail"),
            )
            inbox_task_id = await nijika_bridge.enqueue_task(
                conn,
                sealer,
                task_kind="agent_note",
                prompt=prompt,
                sender="event_coalescer",
                priority="urgent",
                context={
                    "signal_kind": "ops_urgent" if is_ops_urgent else "urgent_event",
                    **({"urgent": True} if not is_ops_urgent else {}),
                    "source": src,
                    "kind": knd,
                    "title": ttl,
                    "summary": summ,
                    "tell": not is_ops_urgent,
                    "tell_topic": _topic([f"{src} {knd} {ttl} {summ}"]),
                    "events_seen": _event_ids([eff_payload]),
                    **urgent_protected,
                    **({"delivery_key": f"evt:{dedupe_key[:140]}"} if dedupe_key else {}),
                    **({"subject_key": mkey, "state_hash": mkey} if (mkey and check_matter) else {}),
                    **({"message_id": mid} if mid else {}),
                },
                persist_history=not is_ops_urgent,
            )
            row_id = await conn.fetchval(
                """INSERT INTO shield_events
                   (source, kind, dedupe_key, matter_key, tier, disposition, rule_key, title_sealed, summary_sealed,
                    payload_sealed, inbox_task_id, occurred_at, flushed_at)
                   VALUES ($1, $2, $3, $4, 'urgent', 'dispatched', $5, $6, $7, $8, $9, $10, $10)
                   RETURNING id""",
                src,
                knd,
                dedupe_key[:160],
                mkey,
                rule_key,
                sealed_title,
                sealed_sum,
                sealed_payload,
                inbox_task_id,
                ts,
            )
            if is_ops_urgent:
                await proactivity_metrics.record_reach_decision(
                    conn,
                    source=src,
                    decision="suppressed",
                    reason="ops_split",
                    topic_key=dedupe_key or mkey or knd,
                    created_at=ts,
                )
            woke_brain = True
        else:
            disp = "queued"
            win_until = ts + timedelta(minutes=max(1, int(window_minutes)))
            row_id = await conn.fetchval(
                """INSERT INTO shield_events
                   (source, kind, dedupe_key, matter_key, tier, disposition, rule_key, title_sealed, summary_sealed,
                    payload_sealed, window_until, occurred_at)
                   VALUES ($1, $2, $3, $4, 'normal', 'queued', $5, $6, $7, $8, $9, $10)
                   RETURNING id""",
                src,
                knd,
                dedupe_key[:160],
                mkey,
                rule_key,
                sealed_title,
                sealed_sum,
                sealed_payload,
                win_until,
                ts,
            )

    if woke_brain:
        nijika_bridge.notify_inbox_wakeup()

    return {
        "ok": True,
        "deduplicated": False,
        "shield_event_id": int(row_id),
        "tier": tier,
        "disposition": disp,
        "rule_key": rule_key,
        "inbox_task_id": inbox_task_id,
        "woke_brain": woke_brain,
    }


async def ingest_mail_signal(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    message_id: str,
    sender: str,
    domain: str = "",
    list_id: str = "",
    subject: str,
    summary: str = "",
    mail_kind: str = "other",
    due: date | None = None,
    known_person: bool = False,
    order_ref: str = "",
    received_at: datetime | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """对新入箱邮件套用 `attention.evaluate_mail` 护盾并接入三级合并流。"""
    ts = _utc_now(now)
    mail_ts = _utc_now(received_at) if received_at is not None else ts
    if jimoty.is_jimoty_post_ref(order_ref):
        if await jimoty.is_mail_covered_by_site_state(conn, order_ref, mail_ts) or await jimoty.is_mail_error_suppressed(
            conn, order_ref, message_id, now=ts
        ):
            await proactivity_metrics.record_reach_decision(
                conn,
                source="mail",
                decision="suppressed",
                reason="dedupe",
                topic_key=order_ref or f"mail:{message_id}",
                created_at=ts,
            )
            return {
                "ok": True,
                "deduplicated": True,
                "shield_event_id": None,
                "tier": "quiet",
                "disposition": "auto_fixed",
                "rule_key": "jimoty-linked",
                "inbox_task_id": None,
                "woke_brain": False,
            }
    rules = await attention.list_rules(conn)
    hifi_orders: set[str] = set()
    if attention.maybe_needs_hifi_order_lookup(order_ref, subject, summary, domain=domain, sender=sender):
        hifi_orders = await attention.load_mercari_shops_hifi_orders(conn, sealer)
    verdict, matched_rule = attention.evaluate_mail(
        rules,
        sender=sender,
        domain=domain,
        list_id=list_id,
        subject=subject,
        summary=summary,
        kind=mail_kind,
        due=due,
        known_person=known_person,
        order_ref=order_ref,
        known_hifi_orders=hifi_orders,
    )
    rule_key = str((matched_rule or {}).get("rule_key") or "")

    near_due = due is not None and (due - ts.astimezone(TOKYO).date()).days <= 2
    if verdict in ("mute", "quiet"):
        tier = verdict
        urg = "low"
    elif known_person or (mail_kind in ("deadline", "school") and near_due) or _URGENT_KW_RE.search(f"{sender} {subject} {summary}"):
        tier = "urgent"
        urg = "urgent"
    else:
        tier = "normal"
        urg = "normal"

    mkey = mail_matter_key(domain, subject, due, sender=sender, message_id=message_id, order_ref=order_ref)
    chk_matter = bool(mkey) and should_dedupe_by_mail_matter(due, subject, mail_kind=mail_kind)

    # 若命中邮件专属 mute/quiet，直接落库静音记录（同样按稳定 mail:<id> 去重）
    if tier in ("mute", "quiet"):
        disp = "auto_ledger" if mail_kind == "bill" else "shielded"
        mail_dkey = f"mail:{message_id}"[:160]
        async with conn.transaction():
            dup = await _find_active_or_delivered_shield(conn, mail_dkey)
            if dup is not None:
                await proactivity_metrics.record_reach_decision(
                    conn,
                    source="mail",
                    decision="suppressed",
                    reason="dedupe",
                    topic_key=mkey or mail_dkey,
                    created_at=ts,
                )
                return {
                    "ok": True,
                    "deduplicated": True,
                    "shield_event_id": int(dup["id"]) if dup["id"] else None,
                    "tier": dup["tier"],
                    "disposition": dup["disposition"],
                    "rule_key": rule_key,
                    "inbox_task_id": int(dup["inbox_task_id"]) if dup["inbox_task_id"] is not None else None,
                    "woke_brain": False,
                }
            row_id = await conn.fetchval(
                """INSERT INTO shield_events
                   (source, kind, dedupe_key, matter_key, tier, disposition, rule_key, title_sealed, summary_sealed, payload_sealed, occurred_at)
                   VALUES ('mail', $1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                   RETURNING id""",
                mail_kind,
                mail_dkey,
                mkey,
                tier,
                disp,
                rule_key,
                sealer.seal(subject[:200]) if subject else "",
                sealer.seal(summary[:500]) if summary else "",
                sealer.seal(json.dumps({"message_id": message_id, "sender": sender}, ensure_ascii=False)),
                ts,
            )
            await proactivity_metrics.record_reach_decision(
                conn,
                source="mail",
                decision="suppressed",
                reason="muted",
                topic_key=rule_key or mkey or mail_dkey,
                created_at=ts,
            )
        return {
            "ok": True,
            "deduplicated": False,
            "shield_event_id": int(row_id),
            "tier": tier,
            "disposition": disp,
            "rule_key": rule_key,
            "inbox_task_id": None,
            "woke_brain": False,
        }

    res = await ingest_event(
        conn,
        sealer,
        source="mail",
        kind=mail_kind,
        title=subject,
        summary=summary or f"来自 {sender}",
        urgency=urg,
        payload={"message_id": message_id, "sender": sender},
        dedupe_key=f"mail:{message_id}",
        matter_key=mkey,
        check_matter=chk_matter,
        mail_meta={
            "message_id": message_id,
            "domain": domain,
            "sender": sender,
            "subject": subject,
            "due": due,
            "now": ts,
        },
        now=ts,
        allow_override=bool(verdict == "allow" and matched_rule is not None),
    )
    # Phase B (B4a · P0-01): 严格对齐 ingest_event 真实返回契约（ok + not deduplicated + disposition in queued/dispatched），
    # 仅对真实需本人行动的邮件在同一业务事务内落一条 pending 候选（外层回滚自动撤销）
    is_real_actionable = (
        bool(res.get("ok"))
        and not bool(res.get("deduplicated"))
        and str(res.get("disposition") or "") in ("queued", "dispatched")
        and str(urg or "").lower() in ("urgent", "normal")
        and str(mail_kind or "").strip().lower() not in task_events._NON_ACTIONABLE_MAIL_KINDS
    )
    if is_real_actionable:
        try:
            async with conn.transaction():
                await task_events.maybe_enqueue_mail_trigger(
                    conn,
                    sealer,
                    mail_id=str(message_id),
                    sender=sender,
                    subject=subject,
                    snippet=summary or "",
                    mail_kind=mail_kind,
                    actionable=True,
                    due_iso=due.isoformat() if due is not None else "",
                )
        except Exception:  # noqa: BLE001
            task_events.ENQUEUE_ERROR_COUNT += 1
            log.warning("task_events: enqueue mail candidate failed for mail=%s", message_id, exc_info=True)
    return res


UNTRUSTED_EVENT_SOURCES = frozenset({
    "mail",
    "email",
    "gmail",
    "web",
    "webhook",
    "external_webhook",
    "inbound",
    "external",
})


def is_untrusted_event_source(source: str, kind: str = "") -> bool:
    """判定事件是否来自外部不可信文本源（外部邮件、第三方 Webhook 等）。
    纯本机采集、systemd 告警、日历、健康等内部源返回 False。"""
    s = (source or "").strip().lower()
    k = (kind or "").strip().lower()
    if s in UNTRUSTED_EVENT_SOURCES:
        return True
    if "webhook" in s and s not in ("webhook:fanear", "webhook:overland"):
        return True
    if s == "mail" or k.startswith("mail.") or k.startswith("email."):
        return True
    return False


async def flush_coalesced_queue(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    now: datetime | None = None,
    force: bool = False,
    batch_limit: int = 40,
    fault_only: bool = False,
    reconcile_only: bool = False,
    hourly_cap: int | None = None,
) -> dict[str, Any]:
    """将已满防抖窗口的 `normal` 事件以 `FOR UPDATE SKIP LOCKED` 按可信源分级打包为信箱任务。
    纯内部可信事件与含外部不可信文本事件（邮件正文/第三方 Webhook）分批入队，避免互相连坐。
    `nenrin_reconcile` 独立打包为静默对账回合（tell=False、priority=low、persist_history=False），绝不打扰用户。
    fault_only=True 时（夜间静默/免打扰/类别暂停）只放行故障/告警/运维类事件与静默年轮对账。"""
    ts = _utc_now(now)
    inbox_task_ids: list[int] = []
    event_ids: list[int] = []

    async with conn.transaction():
        remaining_budget: int | None = None
        if hourly_cap is not None and not force and not reconcile_only:
            await conn.execute("SELECT pg_advisory_xact_lock_shared(hashtext($1))", proactivity_policy.LOCK_KEY)
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", "event_coalescer:hourly_budget")
            sent_last_hour = int(await conn.fetchval(
                "SELECT count(*) FROM nijika_inbox WHERE sender='event_coalescer' AND task_kind='agent_note' "
                "AND payload->'context'->>'signal_kind' = 'coalesced_batch' AND created_at > $1::timestamptz - interval '1 hour'",
                ts,
            ) or 0)
            remaining_budget = max(0, int(hourly_cap) - sent_last_hour)
        rows = await conn.fetch(
            """SELECT id, source, kind, dedupe_key, matter_key, title_sealed, summary_sealed, payload_sealed, occurred_at
               FROM shield_events
               WHERE disposition = 'queued'
                 AND ($2::boolean = true OR window_until <= $1)
                 AND ($5::boolean = false OR source = $6)
                 AND ($4::boolean = false
                      OR source IN ('ops', 'watch', 'github', $6)
                      OR kind ILIKE '%fail%'
                      OR kind ILIKE '%fault%'
                      OR kind ILIKE '%error%')
               ORDER BY occurred_at ASC, id ASC
               LIMIT $3
               FOR UPDATE SKIP LOCKED""",
            ts,
            bool(force),
            max(1, min(int(batch_limit), 100)),
            bool(fault_only),
            bool(reconcile_only),
            RECONCILE_SOURCE,
        )
        if not rows:
            return {"ok": True, "flushed_count": 0, "inbox_task_id": None}

        reconcile_rows = [r for r in rows if str(r["source"] or "") == RECONCILE_SOURCE]
        other_rows = [r for r in rows if str(r["source"] or "") != RECONCILE_SOURCE]

        if reconcile_rows:
            rec_batch = reconcile_rows[:25]
            rec_ids = [int(r["id"]) for r in rec_batch]
            event_ids.extend(rec_ids)
            rec_facts: list[str] = []
            rec_items_ctx: list[dict[str, Any]] = []
            has_decision_or_close = False
            for r in rec_batch:
                ttl = sealer.open(r["title_sealed"]) if r["title_sealed"] else r["kind"]
                summ = sealer.open(r["summary_sealed"]) if r["summary_sealed"] else ""
                knd = str(r["kind"] or "")
                if "decision" in knd or knd.startswith("closed."):
                    has_decision_or_close = True
                rec_facts.append(f"{ttl}" + (f"：{summ[:400]}" if summ else ""))
                rec_items_ctx.append({"id": int(r["id"]), "source": RECONCILE_SOURCE, "kind": knd, "title": ttl})

            open_item_rows = await conn.fetch(
                """SELECT id, key, title, why FROM butler_items
                   WHERE mode = 'suggested' AND status IN ('open', 'later')
                   ORDER BY id DESC LIMIT 20"""
            )
            open_items = [
                {
                    "id": int(r["id"]),
                    "key": str(r["key"] or ""),
                    "title": sealer.open(r["title"]) if r["title"] else "",
                    "why": sealer.open(r["why"]) if r["why"] else "",
                }
                for r in open_item_rows
            ]
            open_concern_rows = await conn.fetch(
                """SELECT id, key, title FROM concerns
                   WHERE status IN ('open', 'waiting')
                   ORDER BY weight DESC, id DESC LIMIT 20"""
            )
            open_concerns = [
                {
                    "id": int(r["id"]),
                    "key": str(r["key"] or ""),
                    "title": sealer.open(r["title"]) if r["title"] else "",
                }
                for r in open_concern_rows
            ]
            sent_rec = await conn.fetchval(
                "SELECT count(*) FROM nijika_inbox WHERE sender='event_coalescer' AND task_kind='agent_note' "
                "AND payload->'context'->>'signal_kind' = 'nenrin_reconcile' AND created_at > $1::timestamptz - interval '1 hour'",
                ts,
            )
            should_wake = bool(open_items) or (has_decision_or_close and bool(open_concerns))
            rec_tid: int | None = None
            if should_wake and int(sent_rec or 0) < RECONCILE_CAP_PER_HOUR:
                rec_tid = await nijika_bridge.enqueue_task(
                    conn,
                    sealer,
                    task_kind="agent_note",
                    prompt=reconcile_prompt(rec_facts, open_items, open_concerns),
                    sender="event_coalescer",
                    priority="low",
                    context={
                        "signal_kind": "nenrin_reconcile",
                        "count": len(rec_batch),
                        "event_ids": rec_ids,
                        "items": rec_items_ctx,
                        "tell": False,
                    },
                    persist_history=False,
                )
                inbox_task_ids.append(rec_tid)
            await conn.execute(
                """UPDATE shield_events
                   SET disposition = 'coalesced',
                       inbox_task_id = $2,
                       flushed_at = $3
                   WHERE id = ANY($1::bigint[])""",
                rec_ids,
                rec_tid,
                ts,
            )

        trusted_rows = [r for r in other_rows if not is_untrusted_event_source(str(r["source"] or ""), str(r["kind"] or ""))]
        untrusted_rows = [r for r in other_rows if is_untrusted_event_source(str(r["source"] or ""), str(r["kind"] or ""))]

        def _row_is_ops(row: asyncpg.Record) -> bool:
            ttl = sealer.open(row["title_sealed"]) if row["title_sealed"] else ""
            summ = sealer.open(row["summary_sealed"]) if row["summary_sealed"] else ""
            pl_d = _decode_payload_dict(sealer, row["payload_sealed"])
            return growth.is_pure_ops_item(
                {
                    "source": str(row["source"] or ""),
                    "kind": str(row["kind"] or ""),
                    "title": ttl,
                    "summary": summ,
                },
                pl_d,
            )

        # 同一信任等级内拆开邮件与纯系统运维事件：纯运维不与生活事件混批，静默送后台巡检。
        groups: list[tuple[list[asyncpg.Record], bool]] = []
        for rows_of_trust in (trusted_rows, untrusted_rows):
            for mail in (False, True):
                sub = [r for r in rows_of_trust if (r["source"] == "mail") == mail]
                if not sub:
                    continue
                if mail:
                    groups.append((sub, False))
                else:
                    ops_sub = [r for r in sub if _row_is_ops(r)]
                    life_sub = [r for r in sub if not _row_is_ops(r)]
                    if life_sub:
                        groups.append((life_sub, False))
                    if ops_sub:
                        groups.append((ops_sub, True))

        bandit_gate: dict[str, Any] | None = None
        if groups and not force and not fault_only and not reconcile_only:
            bandit_gate = await interrupt_bandit.should_deliver_now(
                conn,
                sealer,
                oldest_queued_at=other_rows[0]["occurred_at"],
                now=ts,
            )
            if not bandit_gate["deliver"]:
                defer_ids = [int(r["id"]) for r in other_rows]
                await conn.execute(
                    "UPDATE shield_events SET window_until = $2 WHERE id = ANY($1::bigint[])",
                    defer_ids,
                    ts + timedelta(minutes=interrupt_bandit.DEFER_STEP_MINUTES),
                )
                await proactivity_metrics.record_reach_decision(
                    conn,
                    source="coalescer",
                    decision="suppressed",
                    reason="bandit_defer",
                    topic_key=_bandit_defer_topic_key(defer_ids),
                    created_at=ts,
                    dedupe_window=timedelta(minutes=max(interrupt_bandit.MAX_DEFER_MINUTES + 30, 120)),
                )
                groups = []

        for group, is_ops_group in groups:
            if not is_ops_group and remaining_budget is not None and remaining_budget <= 0:
                continue
            # 严格只推进实际放进提示词的那批（最多 25 条），多出来的留待下一轮继续 flush，绝不把未展示条目误标成已看
            batch_rows = group[:25]
            decoded_rows: list[tuple[asyncpg.Record, dict[str, Any], int | None, str, bool, dict[str, Any] | None]] = []
            nenrin_fids: list[int] = []
            legacy_mail_ids: list[str] = []
            for r in batch_rows:
                try:
                    pl = json.loads(sealer.open(r["payload_sealed"])) if r["payload_sealed"] else {}
                except Exception:  # noqa: BLE001
                    pl = {}
                pl_d = pl if isinstance(pl, dict) else {}
                nfid = pl_d.get("nenrin_fact_id") if r["source"] == "nenrin" else None
                nfid_int = int(nfid) if isinstance(nfid, int) and not isinstance(nfid, bool) and nfid > 0 else None
                if nfid_int is not None:
                    nenrin_fids.append(nfid_int)
                row_mk = str(r["matter_key"] or "").strip()
                row_mid = str(pl_d.get("message_id") or "").strip() if r["source"] == "mail" else ""
                if r["source"] == "mail" and row_mid and not row_mk:
                    legacy_mail_ids.append(row_mid)
                decoded_rows.append((r, pl_d, nfid_int, row_mk, bool(pl_d.get("check_matter")), None))

            legacy_mail_map: dict[str, asyncpg.Record] = {}
            all_mail_ids = sorted({
                str(pl_d.get("message_id") or "").strip()
                for r, pl_d, _n, _mk, _chk, _mm in decoded_rows
                if r["source"] == "mail" and str(pl_d.get("message_id") or "").strip()
            })
            done_mail_ids = await mail_projection.fetch_done_mail_ids(conn, all_mail_ids) if all_mail_ids else set()
            legacy_mail_map = await mail_projection.fetch_legacy_mail_info_map(conn, legacy_mail_ids) if legacy_mail_ids else {}

            resolved_rows: list[tuple[asyncpg.Record, dict[str, Any], int | None, str, bool, dict[str, Any] | None]] = []
            matter_locks: set[str] = set()
            for r, pl_d, nfid_int, row_mk, row_chk, _ in decoded_rows:
                mm: dict[str, Any] | None = None
                if r["source"] == "mail":
                    row_mid = str(pl_d.get("message_id") or "").strip()
                    try:
                        row_ttl = sealer.open(r["title_sealed"]) if r["title_sealed"] else ""
                    except Exception:  # noqa: BLE001
                        row_ttl = ""
                    linfo = legacy_mail_map.get(row_mid)
                    if not row_mk and linfo is not None:
                        row_mk = mail_matter_key(
                            str(linfo["sender_domain"] or ""),
                            row_ttl,
                            linfo["due"],
                            sender=str(pl_d.get("sender") or ""),
                            message_id=row_mid,
                            order_ref=str(linfo["order_ref"] or ""),
                        )
                        row_chk = bool(row_mk) and should_dedupe_by_mail_matter(
                            linfo["due"], row_ttl, mail_kind=str(linfo["kind"] or r["kind"] or ""),
                        )
                    if row_mk and row_mk.startswith("mail_matter:jmty.jp:"):
                        row_chk = False
                    if row_mk and row_chk and row_mid:
                        dom_val = str((linfo["sender_domain"] if linfo is not None else "") or "")
                        due_val = linfo["due"] if linfo is not None else None
                        if due_val is None and row_mk.startswith("mail_matter:"):
                            parts_mk = row_mk.split(":")
                            if len(parts_mk) >= 4 and parts_mk[2] != "nodue":
                                try:
                                    due_val = date.fromisoformat(parts_mk[2])
                                except ValueError:
                                    due_val = None
                            if not dom_val and len(parts_mk) >= 4:
                                dom_val = parts_mk[1]
                        mm = {
                            "message_id": row_mid,
                            "domain": dom_val,
                            "sender": str(pl_d.get("sender") or ""),
                            "subject": row_ttl,
                            "due": due_val,
                            "now": ts,
                        }
                        matter_locks.add(row_mk)
                resolved_rows.append((r, pl_d, nfid_int, row_mk, row_chk, mm))

            for mk_lock in sorted(matter_locks):
                await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"shield_matter:{mk_lock}")

            closed_nfids: set[int] = set()
            if nenrin_fids:
                c_rows = await conn.fetch(
                    "SELECT fact_id FROM nenrin_closed WHERE fact_id = ANY($1::bigint[])",
                    sorted(set(nenrin_fids)),
                )
                closed_nfids = {int(x["fact_id"]) for x in c_rows}

            stale_shield_ids: list[int] = []
            stale_event_ids: list[int] = []
            g_ids: list[int] = []
            lines: list[str] = []
            items_ctx: list[dict[str, Any]] = []
            payloads: list[dict[str, Any]] = []
            batch_protected: dict[str, bool] = {}
            kept_matters: set[str] = set()
            seen_batch_matters: set[str] = set()
            has_mail = False
            has_nenrin = False
            for r, pl, nfid_int, row_mk, row_chk, mm in resolved_rows:
                eid = int(r["id"])
                if r["source"] == "mail":
                    m_check = str(pl.get("message_id") or "").strip() if isinstance(pl, dict) else ""
                    if m_check and m_check in done_mail_ids:
                        stale_shield_ids.append(eid)
                        event_ids.append(eid)
                        continue
                    if row_mk and row_mk.startswith("mail_matter:jmty.jp:"):
                        j_pref = row_mk.removeprefix("mail_matter:jmty.jp:")
                        if await jimoty.is_mail_covered_by_site_state(conn, j_pref, r["occurred_at"]):
                            stale_shield_ids.append(eid)
                            event_ids.append(eid)
                            continue
                if nfid_int is not None and nfid_int in closed_nfids:
                    stale_shield_ids.append(eid)
                    event_ids.append(eid)
                    raw_ev_id = pl.get("event_id")
                    if isinstance(raw_ev_id, int) or (isinstance(raw_ev_id, str) and raw_ev_id.isdigit()):
                        stale_event_ids.append(int(raw_ev_id))
                    continue
                if row_mk and row_chk:
                    if row_mk in seen_batch_matters:
                        stale_shield_ids.append(eid)
                        event_ids.append(eid)
                        continue
                    fdup = await _find_matter_duplicate(
                        conn,
                        row_mk,
                        exclude_shield_id=eid,
                        exclude_queued=True,
                        sealer=sealer,
                        mail_meta=mm,
                        now=ts,
                    )
                    if fdup is not None:
                        stale_shield_ids.append(eid)
                        event_ids.append(eid)
                        continue
                    kept_matters.add(row_mk)
                if row_mk:
                    seen_batch_matters.add(row_mk)
                payloads.append(pl)
                g_ids.append(eid)
                event_ids.append(eid)
                ttl = sealer.open(r["title_sealed"]) if r["title_sealed"] else r["source"]
                summ = sealer.open(r["summary_sealed"]) if r["summary_sealed"] else ""
                mid = str(pl.get("message_id") or "").strip() if r["source"] == "mail" and isinstance(pl, dict) else ""
                if r["source"] == "mail":
                    has_mail = True
                if nfid_int is not None:
                    has_nenrin = True
                mail_tag = f" (mail_id={mid})" if mid else ""
                nenrin_tag = f" (nenrin_id={nfid_int})" if nfid_int is not None else ""
                lines.append(f"[{r['source']}/{r['kind']}] {ttl}{mail_tag}{nenrin_tag}" + (f"：{summ[:500]}" if summ else ""))
                item_flags = growth.ops_protection_flags(
                    {"source": r["source"], "kind": r["kind"], "title": ttl, "summary": summ},
                    pl,
                )
                for fk, fv in item_flags.items():
                    if fv:
                        batch_protected[fk] = True
                items_ctx.append({
                    "id": eid,
                    "source": r["source"],
                    "kind": r["kind"],
                    "title": ttl,
                    "summary": summ[:500],
                    **item_flags,
                    **({"message_id": mid} if mid else {}),
                    **({"nenrin_fact_id": nfid_int} if nfid_int is not None else {}),
                })

            if stale_shield_ids:
                await conn.execute(
                    "UPDATE shield_events SET disposition = 'auto_fixed', flushed_at = $2 WHERE id = ANY($1::bigint[])",
                    stale_shield_ids,
                    ts,
                )
                stale_set = set(stale_shield_ids)
                for r, _pl, _nfid, row_mk, _chk, _mm in resolved_rows:
                    if int(r["id"]) in stale_set:
                        await proactivity_metrics.record_reach_decision(
                            conn,
                            source=str(r["source"] or "external"),
                            decision="suppressed",
                            reason="dedupe",
                            topic_key=row_mk or str(r["dedupe_key"] or r["kind"] or ""),
                            created_at=ts,
                        )
            if stale_event_ids:
                await conn.execute(
                    "UPDATE events SET status = 'done', note = '30 分钟静默窗内已在年轮结案，无需打扰' WHERE id = ANY($1::bigint[]) AND status = 'inbox'",
                    stale_event_ids,
                )
            if not g_ids:
                continue

            prompt = handle_prompt(
                lines, more=max(0, len(group) - len(batch_rows)), has_mail=has_mail, has_nenrin=has_nenrin
            )
            batch_dkeys = sorted({str(r["dedupe_key"] or "").strip() for r, _, _, _, _, _ in resolved_rows if int(r["id"]) in g_ids and str(r["dedupe_key"] or "").strip()})
            batch_delivery_key = (
                f"evt:{batch_dkeys[0][:140]}"
                if len(batch_dkeys) == 1
                else (
                    f"evtb:{hashlib.sha256('|'.join(batch_dkeys).encode('utf-8')).hexdigest()[:24]}"
                    if batch_dkeys
                    else ""
                )
            )
            single_matter = next(iter(kept_matters)) if (len(g_ids) == 1 and len(kept_matters) == 1) else ""
            tid = await nijika_bridge.enqueue_task(
                conn,
                sealer,
                task_kind="agent_note",
                prompt=prompt,
                sender="event_coalescer",
                priority="low" if is_ops_group else "normal",
                context={
                    "signal_kind": "ops_silent" if is_ops_group else "coalesced_batch",
                    "count": len(g_ids),
                    "event_ids": g_ids,
                    "items": items_ctx,
                    "tell": not is_ops_group,
                    "tell_topic": _topic([f"{i['source']} {i['kind']} {i['title']} {i['summary']}" for i in items_ctx]),
                    "events_seen": _event_ids(payloads),
                    **batch_protected,
                    **({"delivery_key": batch_delivery_key} if batch_delivery_key else {}),
                    **({"subject_key": single_matter, "state_hash": single_matter} if single_matter else {}),
                },
                persist_history=not is_ops_group,
            )
            inbox_task_ids.append(tid)
            if not is_ops_group and remaining_budget is not None:
                remaining_budget = max(0, remaining_budget - 1)
            await conn.execute(
                """UPDATE shield_events
                   SET disposition = 'coalesced',
                       inbox_task_id = $2,
                       flushed_at = $3
                   WHERE id = ANY($1::bigint[])""",
                g_ids,
                tid,
                ts,
            )
            if is_ops_group:
                for item in items_ctx:
                    await proactivity_metrics.record_reach_decision(
                        conn,
                        source=str(item.get("source") or "ops"),
                        decision="suppressed",
                        reason="ops_split",
                        topic_key=str(item.get("kind") or ""),
                        created_at=ts,
                    )

    if inbox_task_ids:
        nijika_bridge.notify_inbox_wakeup()
    out_res: dict[str, Any] = {
        "ok": True,
        "flushed_count": len(event_ids),
        "event_ids": event_ids,
        "inbox_task_id": inbox_task_ids[0] if inbox_task_ids else None,
        "inbox_task_ids": inbox_task_ids,
    }
    if bandit_gate is not None:
        out_res["deferred_by_bandit"] = not bandit_gate["deliver"]
        out_res["bandit"] = bandit_gate
    return out_res


async def shield_stats_today(conn: asyncpg.Connection, *, now: datetime | None = None, today_d: date | None = None) -> dict[str, int]:
    """今天静音护盾分流了多少，按用户的自然日算（东京时间零点切日）。

    台面底沿那句「今天按你的静音规则收起了 N 条 · 归档 N 条」和观测台的「今日静音收起 N 条 · 归档 N 条」都调这里，是同一个数。
    today_d 由调用方传（server.today()）；没传就按 now 落在东京时间的哪一天算。
    2026-11-15 以前这里和台面各查一遍，查的都是滚动 24 小时，标签却写「今天」「今日」：昨天下午收起的，今天上午还算在「今天」里。"""
    row = await conn.fetchrow(
        """SELECT
               count(*) FILTER (WHERE disposition = 'shielded') AS muted,
               count(*) FILTER (WHERE disposition = 'auto_ledger') AS auto_ledger,
               count(*) FILTER (WHERE disposition = 'auto_fixed') AS auto_fixed
           FROM shield_events
           WHERE (occurred_at AT TIME ZONE 'Asia/Tokyo')::date
                 = coalesce($1::date, ($2::timestamptz AT TIME ZONE 'Asia/Tokyo')::date)""",
        today_d,
        _utc_now(now),
    )
    got = {k: int((row[k] if row else 0) or 0) for k in ("muted", "auto_ledger", "auto_fixed")}
    got["archived"] = got["auto_ledger"] + got["auto_fixed"]   # 「归档 N 条」：自动入账的账单通知，加上自动恢复的巡检告警
    return got