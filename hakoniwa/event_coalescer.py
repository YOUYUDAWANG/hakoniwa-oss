"""事件静音护盾的记账（shield_events）和今日分流统计；要人看的事件和信交给她（计划阶段 1.2）。

邮件消化（mail.py）和事件流水（events.py）按注意力规则（attention.py）把琐碎通知收起来以后，调 record_quiet 记一笔；
台面底沿那句「今天按你的静音规则收起了 N 条 · 归档 N 条」和观测台的同一行都读 shield_stats_today。

「15 分钟防抖合并」那一半（ingest_event、ingest_mail_signal、flush_coalesced_queue）2026-11-15 傍晚因为从没接上被删过一次，
当晚按 docs/plans/one-agent-20261115.md 阶段 1.2 接上了：事件路由落进收件箱、要人看的事件（events.route_pending → wake_for_event）
和两天内要回的信（mail.py → ingest_mail_signal）进来，普通的攒 15 分钟一批交给她（events 常驻循环 → flush_due），
紧急的当场交；她这一轮的回复写进「助手找你」那段对话（nijika_bridge.complete_task 的 tell）。
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import json
import re
from typing import Any
from zoneinfo import ZoneInfo

import logging

import asyncpg

from . import attention, nijika_bridge
from .seal import Sealer

log = logging.getLogger("hakoniwa.shield")

COALESCE_WINDOW_MINUTES = 15
QUIET_DISPOSITIONS: tuple[str, ...] = ("shielded", "auto_ledger", "auto_fixed")

_URGENT_KW_RE = re.compile(
    r"(?:conflict_blocked|紧急|urgent|critical|导师|逾期|催发货|未着|支付失败)",
    re.I,
)
_AUTO_LEDGER_RE = re.compile(r"(?:ledger|charge|receipt|记账|账单归档|消费流水)", re.I)
_AUTO_FIXED_RE = re.compile(r"(?:heal|healthcheck|auto_fix|巡检恢复|自动重试成功)", re.I)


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
# 她对每一件自己判断：直接办 / 写成要他定的事 / 不用管。她这一轮的回复写进「助手找你」那段对话并推到手机（tell），
# 回「（不打扰）」就不写；这一批对应的事件她看过以后不再留在收件箱（events_seen）。
NIGHT = (time(0, 30), time(7, 30))   # 他睡觉的时段：普通的一批先攒着，早上再交；紧急的照常（数值是 agent 定的）
BATCHES_PER_HOUR = 4                 # 一小时最多交几批，超了留到下一个小时合并（上限只防失控）
RECONCILE_SOURCE = "nenrin_reconcile"
RECONCILE_WINDOW_MINUTES = 2         # 外部会话连续写几条年轮事实时，合到一轮静默核销里
RECONCILE_CAP_PER_HOUR = 8
TOKYO = ZoneInfo("Asia/Tokyo")


def handle_prompt(lines: list[str], *, urgent: bool = False, more: int = 0, has_mail: bool = False) -> str:
    from .plain_chat import SILENT_REPLY
    head = "【有件急事刚进来】" if urgent else f"【刚进来几件事，攒了一会儿一起给你（{len(lines) + more} 件）】"
    body = "\n".join(f"- {x}" for x in lines) + (f"\n- 还有 {more} 件没列出来，同类的照前面的办" if more else "")
    mail_hint = (
        "\n注意：来源为 [mail/...] 的待办已经直接挂在「等你定」里并自带一键「处理了」；"
        "能直接查清或拟回信草稿（mail_draft）就直接办，不用他办的调 mail_info_done(id=...) 结掉，"
        "不要再为同一封信另建 suggest / inquire 卡片造成双卡重复（真要换成带多个具体选项的建议卡，先 mail_info_done 收掉原邮件待办再出卡）。"
        if has_mail
        else ""
    )
    return (f"{head}\n{body}\n"
            "一件一件看，用工具查清楚再定：在你权限里能直接办的就办（可撤销的常规事不用问他）；"
            "要他拿主意的写成等他定的事（hakoniwa_nijika_action 的 suggest 或 inquire，一句话说清是什么事、给最多三个选项）；"
            f"不用管的就算了。{mail_hint}\n"
            "你这一轮最后的回复会原样发到他的「助手」主对话、并推到他手机：只写他需要知道的（你办了什么、要他定什么），一两句，先说结果；"
            f"都不用告诉他，就只回复「{SILENT_REPLY}」。")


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
        "1. 若某张「等你定」卡片已经由上述新事实决定、完成或明显过时，立刻调 hakoniwa_nijika_action(op='resolve_item', item_id=..., decision='withdraw', reason='...') 收起，不要留给用户二次复核；\n"
        "2. 若某条「心事」已被上述新事实解决或取代，调 hakoniwa_nijika_concern(op='resolve', concern_id=..., note='...') 收掉；\n"
        "3. 若年轮里还有被这些新事实明显解决的旧 next 待办，顺手 retire_fact 结掉。\n"
        "没关系或证据不足的条目不要误收。本轮是静默对账，不要向用户发消息，处理完直接回复「（不打扰）」。"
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


def _event_ids(payloads: list[dict[str, Any]]) -> list[int]:
    out = []
    for p in payloads:
        v = p.get("event_id") if isinstance(p, dict) else None
        if isinstance(v, int) or (isinstance(v, str) and v.isdigit()):
            out.append(int(v))
    return out


def _topic(texts: list[str]) -> str | None:
    """这一批事件属于哪一段常驻对话（计划阶段 2.5）：每一件都认到同一段才算，她看完要说的话就写进那段；否则照旧写进「助手找你」。"""
    from .plain_chat import pin_for_text
    keys = {pin_for_text(t) for t in texts}
    return next(iter(keys)) if len(keys) == 1 and None not in keys else None


async def wake_for_event(conn: asyncpg.Connection, sealer: Sealer, *, event_id: int, source: str, kind: str,
                         title: str, body: str = "", urgency: str = "normal") -> dict[str, Any]:
    """事件路由落进收件箱、要人看的那条：交给她（普通的进 15 分钟合并窗口，紧急的当场交）。"""
    return await ingest_event(conn, sealer, source=source, kind=kind, title=title, summary=body, urgency=urgency,
                              payload={"event_id": int(event_id)}, dedupe_key=f"event:{int(event_id)}")


async def flush_due(pool: asyncpg.Pool, sealer: Sealer, *, now: datetime | None = None) -> dict[str, Any]:
    """到点的那批交给她：夜间默认暂存普通通知，仅透传故障告警与静默年轮对账（不推手机、不进主对话）；一小时最多 BATCHES_PER_HOUR 批。"""
    ts = _utc_now(now)
    local = ts.astimezone(TOKYO).time()
    in_night = NIGHT[0] <= local < NIGHT[1]
    async with pool.acquire() as conn:
        if in_night:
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
                return {"ok": True, "flushed_count": 0, "held": "night"}
        sent = await conn.fetchval(
            "SELECT count(*) FROM nijika_inbox WHERE sender='event_coalescer' AND task_kind='agent_note' "
            "AND payload->'context'->>'signal_kind' = 'coalesced_batch' AND created_at > $1::timestamptz - interval '1 hour'", ts)
        if int(sent or 0) >= BATCHES_PER_HOUR:
            has_reconcile = await conn.fetchval(
                "SELECT 1 FROM shield_events WHERE disposition = 'queued' AND window_until <= $1 AND source = $2 LIMIT 1",
                ts,
                RECONCILE_SOURCE,
            )
            if not has_reconcile:
                return {"ok": True, "flushed_count": 0, "held": "hourly_cap"}
            return await flush_coalesced_queue(conn, sealer, now=ts, fault_only=in_night, reconcile_only=True)
        return await flush_coalesced_queue(conn, sealer, now=ts, fault_only=in_night)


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
    不排队、不唤醒助手；同一个 dedupe_key 只记一次；记不成只回滚这一笔，不影响主流程。"""
    try:
        src = (source or "external").strip()[:64]
        knd = (kind or "event").strip()[:64]
        ttl = (title or "").strip()[:200]
        lvl = tier if tier in ("mute", "quiet") else "mute"
        key = (dedupe_key or "")[:160]
        async with conn.transaction():   # 已在事务里时这是保存点
            if key and await conn.fetchval("SELECT 1 FROM shield_events WHERE dedupe_key = $1 LIMIT 1", key):
                return None
            return int(await conn.fetchval(
                """INSERT INTO shield_events
                   (source, kind, dedupe_key, tier, disposition, rule_key, title_sealed, occurred_at)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8) RETURNING id""",
                src, knd, key, lvl, _disposition_for_quiet(src, knd, ttl), (rule_key or "")[:80],
                sealer.seal(ttl) if ttl else "", _utc_now(now),
            ))
    except Exception:  # noqa: BLE001 — 记账失败不能拖住邮件和事件的处理
        log.warning("record_quiet failed for %s/%s", source, kind, exc_info=True)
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
    now: datetime | None = None,
    window_minutes: int = COALESCE_WINDOW_MINUTES,
) -> dict[str, Any]:
    """评估单条外部/系统事件并执行静音拦截、防抖排队或 0 秒直通唤醒。"""
    ts = _utc_now(now)
    src = (source or "external").strip()[:64]
    knd = (kind or "event").strip()[:64]
    ttl = (title or src).strip()[:200]
    summ = (summary or "").strip()[:500]
    urg = (urgency or "normal").strip().lower()

    rules = await attention.list_rules(conn)
    verdict, matched_rule = attention.evaluate_event(
        rules,
        source=src,
        kind=knd,
        title=f"{ttl} {summ}".strip(),
        urgency=urg,
    )
    rule_key = str((matched_rule or {}).get("rule_key") or "")

    # 决定分流层级
    if verdict in ("mute", "quiet") and urg not in ("urgent", "critical"):
        tier = verdict
    elif urg in ("urgent", "critical") or _URGENT_KW_RE.search(f"{src} {knd} {ttl} {summ}"):
        tier = "urgent"
    else:
        tier = "normal"

    sealed_title = sealer.seal(ttl) if ttl else ""
    sealed_sum = sealer.seal(summ) if summ else ""
    sealed_payload = sealer.seal(json.dumps(payload or {}, ensure_ascii=False)) if payload else ""

    inbox_task_id: int | None = None
    woke_brain = False

    async with conn.transaction():
        if dedupe_key:
            dup = await conn.fetchrow(
                """SELECT id, tier, disposition, inbox_task_id
                   FROM shield_events
                   WHERE dedupe_key = $1 AND occurred_at >= $2::timestamptz - interval '6 hours'
                   ORDER BY id DESC LIMIT 1""",
                dedupe_key[:160],
                ts,
            )
            if dup is not None:
                return {
                    "ok": True,
                    "deduplicated": True,
                    "shield_event_id": int(dup["id"]),
                    "tier": dup["tier"],
                    "disposition": dup["disposition"],
                    "inbox_task_id": int(dup["inbox_task_id"]) if dup["inbox_task_id"] is not None else None,
                    "woke_brain": False,
                }

        if tier in ("mute", "quiet"):
            disp = _disposition_for_quiet(src, knd, f"{ttl} {summ}")
            row_id = await conn.fetchval(
                """INSERT INTO shield_events
                   (source, kind, dedupe_key, tier, disposition, rule_key, title_sealed, summary_sealed, payload_sealed, occurred_at)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                   RETURNING id""",
                src,
                knd,
                dedupe_key[:160],
                tier,
                disp,
                rule_key,
                sealed_title,
                sealed_sum,
                sealed_payload,
                ts,
            )
        elif tier == "urgent":
            disp = "dispatched"
            mid = str((payload or {}).get("message_id") or "").strip() if src == "mail" else ""
            mail_tag = f" (mail_id={mid})" if mid else ""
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
                    "signal_kind": "urgent_event",
                    "source": src,
                    "kind": knd,
                    "title": ttl,
                    "summary": summ,
                    "tell": True,
                    "tell_topic": _topic([f"{src} {knd} {ttl} {summ}"]),
                    "events_seen": _event_ids([payload or {}]),
                },
                persist_history=True,
            )
            row_id = await conn.fetchval(
                """INSERT INTO shield_events
                   (source, kind, dedupe_key, tier, disposition, rule_key, title_sealed, summary_sealed,
                    payload_sealed, inbox_task_id, occurred_at, flushed_at)
                   VALUES ($1, $2, $3, 'urgent', 'dispatched', $4, $5, $6, $7, $8, $9, $9)
                   RETURNING id""",
                src,
                knd,
                dedupe_key[:160],
                rule_key,
                sealed_title,
                sealed_sum,
                sealed_payload,
                inbox_task_id,
                ts,
            )
            woke_brain = True
        else:
            disp = "queued"
            win_until = ts + timedelta(minutes=max(1, int(window_minutes)))
            row_id = await conn.fetchval(
                """INSERT INTO shield_events
                   (source, kind, dedupe_key, tier, disposition, rule_key, title_sealed, summary_sealed,
                    payload_sealed, window_until, occurred_at)
                   VALUES ($1, $2, $3, 'normal', 'queued', $4, $5, $6, $7, $8, $9)
                   RETURNING id""",
                src,
                knd,
                dedupe_key[:160],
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
    now: datetime | None = None,
) -> dict[str, Any]:
    """对新入箱邮件套用 `attention.evaluate_mail` 护盾并接入三级合并流。"""
    ts = _utc_now(now)
    rules = await attention.list_rules(conn)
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

    # 若命中邮件专属 mute/quiet，直接落库静音记录
    if tier in ("mute", "quiet"):
        disp = "auto_ledger" if mail_kind == "bill" else "shielded"
        async with conn.transaction():
            row_id = await conn.fetchval(
                """INSERT INTO shield_events
                   (source, kind, dedupe_key, tier, disposition, rule_key, title_sealed, summary_sealed, payload_sealed, occurred_at)
                   VALUES ('mail', $1, $2, $3, $4, $5, $6, $7, $8, $9)
                   RETURNING id""",
                mail_kind,
                f"mail:{message_id}"[:160],
                tier,
                disp,
                rule_key,
                sealer.seal(subject[:200]) if subject else "",
                sealer.seal(summary[:500]) if summary else "",
                sealer.seal(json.dumps({"message_id": message_id, "sender": sender}, ensure_ascii=False)),
                ts,
            )
        return {
            "ok": True,
            "shield_event_id": int(row_id),
            "tier": tier,
            "disposition": disp,
            "rule_key": rule_key,
            "inbox_task_id": None,
            "woke_brain": False,
        }

    return await ingest_event(
        conn,
        sealer,
        source="mail",
        kind=mail_kind,
        title=subject,
        summary=summary or f"来自 {sender}",
        urgency=urg,
        payload={"message_id": message_id, "sender": sender},
        dedupe_key=f"mail:{message_id}",
        now=ts,
    )


UNTRUSTED_EVENT_SOURCES = frozenset({
    "mail",
    "email",
    "gmail",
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
) -> dict[str, Any]:
    """将已满防抖窗口的 `normal` 事件以 `FOR UPDATE SKIP LOCKED` 按可信源分级打包为信箱任务。
    纯内部可信事件与含外部不可信文本事件（邮件正文/第三方 Webhook）分批入队，避免互相连坐。
    `nenrin_reconcile` 独立打包为静默对账回合（tell=False、priority=low、persist_history=False），绝不打扰用户。
    fault_only=True 时（夜间静默段）只放行故障/告警/运维类事件与静默年轮对账，日常琐事留到次晨再唤醒。"""
    ts = _utc_now(now)
    inbox_task_ids: list[int] = []
    event_ids: list[int] = []

    async with conn.transaction():
        rows = await conn.fetch(
            """SELECT id, source, kind, title_sealed, summary_sealed, payload_sealed, occurred_at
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
        groups = [g for g in (trusted_rows, untrusted_rows) if g]

        for group in groups:
            # 严格只推进实际放进提示词的那批（最多 25 条），多出来的留待下一轮继续 flush，绝不把未展示条目误标成已看
            batch_rows = group[:25]
            g_ids: list[int] = []
            lines: list[str] = []
            items_ctx: list[dict[str, Any]] = []
            payloads: list[dict[str, Any]] = []
            has_mail = False
            for r in batch_rows:
                try:
                    pl = json.loads(sealer.open(r["payload_sealed"])) if r["payload_sealed"] else {}
                except ValueError:
                    pl = {}
                payloads.append(pl)
                eid = int(r["id"])
                g_ids.append(eid)
                event_ids.append(eid)
                ttl = sealer.open(r["title_sealed"]) if r["title_sealed"] else r["source"]
                summ = sealer.open(r["summary_sealed"]) if r["summary_sealed"] else ""
                mid = str(pl.get("message_id") or "").strip() if r["source"] == "mail" and isinstance(pl, dict) else ""
                if r["source"] == "mail":
                    has_mail = True
                mail_tag = f" (mail_id={mid})" if mid else ""
                lines.append(f"- [{r['source']}/{r['kind']}] {ttl}{mail_tag}" + (f"：{summ[:500]}" if summ else ""))
                items_ctx.append({
                    "id": eid,
                    "source": r["source"],
                    "kind": r["kind"],
                    "title": ttl,
                    "summary": summ[:500],
                })

            prompt = handle_prompt(lines, more=max(0, len(group) - len(batch_rows)), has_mail=has_mail)
            tid = await nijika_bridge.enqueue_task(
                conn,
                sealer,
                task_kind="agent_note",
                prompt=prompt,
                sender="event_coalescer",
                priority="normal",
                context={
                    "signal_kind": "coalesced_batch",
                    "count": len(batch_rows),
                    "event_ids": g_ids,
                    "items": items_ctx,
                    "tell": True,
                    "tell_topic": _topic([f"{i['source']} {i['kind']} {i['title']} {i['summary']}" for i in items_ctx]),
                    "events_seen": _event_ids(payloads),
                },
                persist_history=True,
            )
            inbox_task_ids.append(tid)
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

    if inbox_task_ids:
        nijika_bridge.notify_inbox_wakeup()
    return {
        "ok": True,
        "flushed_count": len(event_ids),
        "event_ids": event_ids,
        "inbox_task_id": inbox_task_ids[0] if inbox_task_ids else None,
        "inbox_task_ids": inbox_task_ids,
    }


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