"""生活态切换事件驱动虹夏唤醒（Stage 3，2026-11-26）。

核心约束：
1. 只在实时脏窗重算后评估，绝不在 backfill_recent 历史回填中触发通知或唤醒；
2. 复用既有 shield_events 去重 + nijika_inbox(task_kind='agent_note') 通道，不另建第二套轮询或闹钟；
3. 带 not_before / expires_at 时效窗口，过期切换静默放弃，不半夜迟发；
4. 支持 settings['life.transitions_mode'] = 'shadow'（只记观察不唤醒）与 'live'（默认）。
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from . import clock, interrupt_bandit, life_state, nijika_bridge
from .seal import Sealer

log = logging.getLogger("hakoniwa.life_transitions")

MODE_SETTING_KEY = "life.transitions_mode"
DEDUPE_HOURS = 18
# 刚醒来晨报与固定日程出发/会前小抄属于硬时效锚点，准点送达不顺延；其余软状态关怀在深度专注时等任务断点或窗口收尾前放行。
URGENT_TRANSITIONS = frozenset({"wake_up", "pre_depart", "pre_meeting_brief"})
EXPIRY_SAFETY_MINUTES = 15.0


def _open_json(sealer: Sealer, raw: str | None) -> Any:
    if not raw:
        return None
    try:
        txt = sealer.open(raw) if str(raw).startswith("enc:") else str(raw)
        return json.loads(txt)
    except Exception:  # noqa: BLE001
        return None


async def _already_emitted(conn: asyncpg.Connection, dedupe_key: str, now_dt: datetime | None = None) -> bool:
    """按稳定 dedupe_key 永久判重；若上次投递的 inbox 任务失败/取消且未送达，则放行重试不误吞。"""
    del now_dt
    dkey = (dedupe_key or "").strip()[:160]
    if not dkey:
        return False
    row = await conn.fetchrow(
        """SELECT s.disposition, s.inbox_task_id,
                  i.bridge_status AS inbox_status,
                  COALESCE(i.reply, '') AS inbox_reply,
                  COALESCE(i.payload #>> '{context,fallback_delivered}', '') AS fallback_delivered
           FROM shield_events s
           LEFT JOIN nijika_inbox i ON i.id = s.inbox_task_id
           WHERE s.dedupe_key = $1
           ORDER BY s.id DESC
           LIMIT 1""",
        dkey,
    )
    if row is None:
        return False
    if (
        row["disposition"] in ("dispatched", "coalesced")
        and row["inbox_task_id"] is not None
        and row["inbox_status"] in ("error", "cancelled")
        and not row["inbox_reply"]
        and row["fallback_delivered"] != "true"
    ):
        return False
    return True


async def detect_transitions(
    conn: asyncpg.Connection,
    sealer: Sealer,
    local_day: date,
    *,
    now_dt: datetime,
    tz_id: str = life_state.DEFAULT_TZ,
) -> list[dict[str, Any]]:
    """纯检测当天尚未过期的可行动生活切换事件（醒来 / 出门前 / 回家收口 / 22:45 睡前跑道）。"""
    tz = ZoneInfo(tz_id)
    now_loc = now_dt.astimezone(tz)
    if local_day != now_loc.date():
        # 历史日期补算绝不产生实时唤醒
        return []

    st = await life_state.read_state(conn, sealer, day=local_day, tz_id=tz_id, now_dt=now_loc, include=("now", "episodes"))
    now_block = st.get("now") or {}
    sleep = now_block.get("sleep") or {}
    phone_sig = now_block.get("phone_signals") or {}
    episodes = st.get("episodes") or []
    out: list[dict[str, Any]] = []

    # 读取最新手表贴身感知快照（<20 分钟内新鲜才参与实时门控与疲劳感知）
    raw_ws = await conn.fetchval("SELECT value FROM settings WHERE key = 'life.watch_sensor_latest' AND updated_by='watch_sensor'")
    ws_obj = _open_json(sealer, raw_ws)
    watch_sensor: dict[str, Any] = ws_obj if isinstance(ws_obj, dict) else {}
    watch_fresh = False
    if watch_sensor.get("captured_at"):
        try:
            ws_dt = datetime.fromisoformat(str(watch_sensor["captured_at"])).astimezone(tz)
            watch_fresh = timedelta(0) <= (now_loc - ws_dt) <= life_state.WATCH_FRESH_FOR
        except ValueError:
            watch_fresh = False
    ambient_db = watch_sensor.get("ambient_db") if watch_fresh else None
    is_noisy_context = isinstance(ambient_db, (int, float)) and ambient_db >= -26

    # 1. 真正醒来：完整睡眠刚结束 <= 90 分钟，且处于清醒时段（05:30–14:00）
    if sleep.get("state") == "fresh" and sleep.get("end_at"):
        try:
            wake_dt = datetime.fromisoformat(str(sleep["end_at"])).astimezone(tz)
            if 5 <= wake_dt.hour <= 14 and timedelta(0) <= (now_loc - wake_dt) <= timedelta(minutes=90):
                out.append({
                    "kind": "wake_up",
                    "dedupe_key": f"life_tr:wake_up:{local_day.isoformat()}",
                    "not_before": wake_dt,
                    "expires_at": wake_dt + timedelta(hours=2),
                    "push_template": "her_message",
                    "push_public": False,
                    "title": f"刚醒来（{sleep.get('bedtime_clock') or '?'}→{sleep.get('wake_clock') or '?'}，{sleep.get('hours')}h）",
                    "prompt": (
                        f"【生活态切换 · 刚醒来晨报】他刚刚结束主睡眠（{sleep.get('bedtime_clock') or '?'}→{sleep.get('wake_clock') or '?'}，"
                        f"共 {sleep.get('hours')} 小时）。请用 2～3 句轻柔利落的口吻拼出今早开工首句（适合手腕和耳机 20 秒听完）："
                        "点出今天第一场固定日程、昨晚要紧来信或煤炉发货提醒；没急事就轻柔早安。"
                    ),
                })
        except ValueError:
            pass

    # 2. 回家外出收口：confirmed 外出片段刚结束 <= 60 分钟且有消费/摘记/书签/地点建议（嘈杂开会/在途态自动静默暂缓）
    if not is_noisy_context:
        for ep in episodes:
            if ep.get("kind") != "outing" or ep.get("status") != "confirmed" or not ep.get("end_at"):
                continue
            p = ep.get("payload") or {}
            has_actionable = bool(p.get("tx_count") or p.get("ocr_ids") or p.get("bookmark_ids") or now_block.get("place_suggestion"))
            if not has_actionable:
                continue
            try:
                end_dt = datetime.fromisoformat(str(ep["end_at"])).astimezone(tz)
                if timedelta(0) <= (now_loc - end_dt) <= timedelta(minutes=60):
                    summary = "；".join(p.get("summary_lines") or [])[:240]
                    out.append({
                        "kind": "outing_closed",
                        "dedupe_key": f"life_tr:outing:{ep.get('anchor_key')}",
                        "not_before": end_dt,
                        "expires_at": end_dt + timedelta(minutes=90),
                        "push_template": "her_message",
                        "push_public": False,
                        "title": f"外出已回家收口：{summary[:60]}",
                        "prompt": (
                            f"【生活态切换 · 刚回到家】刚才这趟外出已自动收口：{summary}。"
                            "如需帮他核对这趟的账单/摘记/书签，用不超过 3 行轻轻收个尾；没有需要打扰的就只回「（不打扰）」。"
                        ),
                    })
            except ValueError:
                pass

    # 3. 固定日程出发前 25–65 分钟 + 见人前 5–20 分钟「人物小抄」
    snap_row = await conn.fetchrow(
        "SELECT active_sealed FROM iphone_snapshots WHERE kind = 'calendar_events' AND complete = true AND NOT truncated ORDER BY updated_at DESC LIMIT 1"
    )
    cal_items = _open_json(sealer, snap_row["active_sealed"]) if (snap_row and snap_row["active_sealed"]) else []
    if isinstance(cal_items, list):
        for ev in cal_items:
            if not isinstance(ev, dict) or ev.get("all_day") or not ev.get("start_at"):
                continue
            try:
                st_dt = datetime.fromisoformat(str(ev["start_at"]).replace("Z", "+00:00")).astimezone(tz)
            except ValueError:
                continue
            mins_left = (st_dt - now_loc).total_seconds() / 60.0
            # 同一场跨午夜、换时区表示或改标题不重发；同日改期、同名的另一场分别判断。
            # EventKit 的备用 ID 可能包含标题。摘要完整身份，不截前缀，也不明文存进提醒键。
            identity = ev.get("id") or [ev.get("calendar"), ev.get("title"), ev.get("location")]
            occurrence = hashlib.sha256(json.dumps([identity, int(st_dt.timestamp())]).encode()).hexdigest()[:32]
            ev_title = str(ev.get("title") or "日程")[:60]
            ev_loc = str(ev.get("location") or "").strip()[:40]
            if 25.0 <= mins_left <= 65.0:
                out.append({
                    "kind": "pre_depart",
                    "dedupe_key": f"life_tr:depart:{occurrence}",
                    "not_before": st_dt - timedelta(minutes=65),
                    "expires_at": st_dt,
                    "push_template": "depart",
                    "push_public": True,
                    "title": f"出发前缓冲：{ev_title}（{st_dt.strftime('%H:%M')}）",
                    "prompt": (
                        f"【生活态切换 · 出发前缓冲】{st_dt.strftime('%H:%M')} 有日程「{ev_title}」"
                        + (f"（地点：{ev_loc}）" if ev_loc else "")
                        + f"，距开始约 {int(round(mins_left))} 分钟。提醒他留出门缓冲，一两句即可；若不需要打扰回「（不打扰）」。"
                    ),
                })
            if 5.0 <= mins_left <= 20.0:
                out.append({
                    "kind": "pre_meeting_brief",
                    "dedupe_key": f"life_tr:meeting_brief:{occurrence}",
                    "not_before": st_dt - timedelta(minutes=20),
                    "expires_at": st_dt,
                    "push_template": "her_message",
                    "push_public": False,
                    "title": f"会前小抄：{ev_title}（{st_dt.strftime('%H:%M')}）",
                    "prompt": (
                        f"【生活态切换 · 见人前人物小抄】{int(round(mins_left))} 分钟后是「{ev_title}」"
                        + (f"（{ev_loc}）" if ev_loc else "")
                        + "。请快速查一下与这场日程相关的人物档案、最近往来邮件或上次约定，"
                        "压成不超过 2 行的超短「手腕人物小抄」（例如上次聊到哪、今天要带什么）；若无具体背景可补就只回「（不打扰）」。"
                    ),
                })

    # 4. 久坐 + 疲劳温柔拉一把（手表实时静坐 >= 90 分钟 + 心率偏紧或 HRV 偏低，且非嘈杂开会态）
    if watch_fresh and not is_noisy_context and time(9, 30) <= now_loc.time() <= time(22, 0):
        stat_dt = life_state.stationary_start(watch_sensor, now_loc)
        hr = watch_sensor.get("heart_rate")
        hrv = watch_sensor.get("hrv_ms")
        if stat_dt is not None:
            sit_mins = (now_loc - stat_dt).total_seconds() / 60.0
            strained = (isinstance(hr, (int, float)) and hr >= 88) or (isinstance(hrv, (int, float)) and 0 < hrv <= 35)
            if sit_mins >= 90.0 and strained:
                # 用既有连续段起点判重；提醒键不暴露传感器时刻或数值。
                segment = sealer.hmac_hex(stat_dt.astimezone(ZoneInfo("UTC")).isoformat(),
                                          context=b"hakoniwa-fatigue-segment-v1")
                out.append({
                    "kind": "fatigue_nudge",
                    "dedupe_key": f"life_tr:fatigue:{segment}",
                    "not_before": now_loc - timedelta(minutes=5),
                    "expires_at": now_loc + timedelta(minutes=30),
                    "push_template": "her_message",
                    "push_public": False,
                    "title": f"久坐疲劳轻拍（连坐 {int(sit_mins)}m）",
                    "prompt": (
                        f"【手表贴身感知 · 久坐疲劳】手表测到他已经连续静坐约 {int(sit_mins)} 分钟"
                        + (f"，当前心率 {int(hr)}" if isinstance(hr, (int, float)) else "")
                        + (f"，HRV {int(hrv)}ms" if isinstance(hrv, (int, float)) else "")
                        + "。用一句极温柔不催促的话提醒他站起来喝口水走 3 分钟，或问要不要先歇 5 分钟再 2 分钟微点火；若刚才聊过休息就回「（不打扰）」。"
                    ),
                })

    # 5. 22:45 睡前跑道（18:00 后已插上充电则跳过；没收到电池信号时只按时间温和收尾，绝不凭空假报「没充电」）
    is_charging = bool(phone_sig.get("last_plug_in")) or phone_sig.get("latest_battery_state") in ("charging", "full")
    if time(22, 40) <= now_loc.time() <= time(23, 10) and not is_charging:
        nb = datetime.combine(local_day, time(22, 40), tz)
        exp = datetime.combine(local_day, time(23, 45), tz)
        hhmm_now = now_loc.strftime("%H:%M")
        charge_note = "，手机尚未插上睡前充电" if phone_sig.get("battery_seen") else "，到了睡前收尾时段"
        out.append({
            "kind": "wind_down",
            "dedupe_key": f"life_tr:wind_down:{local_day.isoformat()}",
            "not_before": nb,
            "expires_at": exp,
            "push_template": "wind_down",
            "push_public": True,
            "title": f"睡前跑道（{hhmm_now}）",
            "prompt": (
                f"【生活态切换 · 睡前跑道】现在是 {hhmm_now}{charge_note}。"
                "温和帮他收一收手头进度、给一个可随时停手的收尾句；不催促不批评。若刚才已经在聊睡前就只回「（不打扰）」。"
            ),
        })

    # 6. 深夜防熬夜存断点（00:30–02:30 且手表刚有新鲜活动、未入睡）
    if watch_fresh and time(0, 30) <= now_loc.time() <= time(2, 30) and sleep.get("state") != "fresh":
        nb = datetime.combine(local_day, time(0, 30), tz)
        exp = datetime.combine(local_day, time(2, 45), tz)
        out.append({
            "kind": "late_night_dump",
            "dedupe_key": f"life_tr:late_night:{local_day.isoformat()}",
            "not_before": nb,
            "expires_at": exp,
            "push_template": "wind_down",
            "push_public": False,
            "title": "深夜防熬夜存断点",
            "prompt": (
                f"【手表贴身感知 · 深夜未睡】现在已经 {now_loc.strftime('%H:%M')}，手表显示他还醒着。"
                "温和说一句「脑子里还怕明天忘的事，抬腕一口气说完交给我存好，先安心睡吧」；绝不说教。"
            ),
        })

    return [t for t in out if t["not_before"] <= now_loc <= t["expires_at"]]


async def evaluate_and_dispatch(
    pool: asyncpg.Pool,
    sealer: Sealer,
    touched_days: list[date] | set[date],
    *,
    now_dt: datetime | None = None,
    tz_id: str = life_state.DEFAULT_TZ,
) -> dict[str, Any]:
    """针对实时刚重算的自然日评估切换事件；按 dedupe_key 幂等，支持 shadow/live 两种模式。"""
    cur_now = now_dt or clock.now()
    tz = ZoneInfo(tz_id)
    today_loc = cur_now.astimezone(tz).date()
    if today_loc not in set(touched_days):
        return {"detected": 0, "dispatched": 0, "shadow": 0, "skipped_dedupe": 0}

    dispatched = shadow = skipped = deferred = 0
    woke = False
    async with pool.acquire() as conn:
        mode = str(await conn.fetchval("SELECT value FROM settings WHERE key = $1", MODE_SETTING_KEY) or "live").strip().lower()
        candidates = await detect_transitions(conn, sealer, today_loc, now_dt=cur_now, tz_id=tz_id)
        # 每轮每种日程提醒仍只给一条机会；已触达的场次不能挡住下一场。
        calendar_sent = set()
        for tr in candidates:
            if tr["kind"] in calendar_sent:
                continue
            dkey = tr["dedupe_key"]
            if mode != "shadow" and tr["kind"] not in URGENT_TRANSITIONS:
                mins_to_expiry = (tr["expires_at"] - cur_now.astimezone(tz)).total_seconds() / 60.0
                if mins_to_expiry > EXPIRY_SAFETY_MINUTES:
                    if not await _already_emitted(conn, dkey, cur_now):
                        gate = await interrupt_bandit.should_deliver_now(
                            conn, sealer, oldest_queued_at=tr["not_before"], now=cur_now,
                        )
                        if not gate["deliver"]:
                            deferred += 1
                            continue
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"shield_dedupe:{dkey[:160]}")
                if await _already_emitted(conn, dkey, cur_now):
                    skipped += 1
                    continue
                if tr["kind"] in ("pre_depart", "pre_meeting_brief"):
                    calendar_sent.add(tr["kind"])
                if mode == "shadow":
                    await conn.execute(
                        """INSERT INTO shield_events
                             (source, kind, dedupe_key, tier, disposition, rule_key, title_sealed, occurred_at)
                           VALUES ('life_state', $1, $2, 'quiet', 'shielded', 'life_transition_shadow', $3, $4)""",
                        tr["kind"], dkey[:160], sealer.seal(tr["title"]), cur_now,
                    )
                    shadow += 1
                    continue
                task_id = await nijika_bridge.enqueue_task(
                    conn,
                    sealer,
                    task_kind="agent_note",
                    prompt=tr["prompt"],
                    sender="life_transitions",
                    priority="normal",
                    context={
                        "signal_kind": "life_transition",
                        "transition_kind": tr["kind"],
                        "delivery_key": dkey[:160],
                        "tell": True,
                        "push_public": bool(tr.get("push_public", False)),
                        "push_template": str(tr.get("push_template") or "her_message"),
                        "wake": {"allow_silence": True},
                    },
                    persist_history=True,
                )
                await conn.execute(
                    """INSERT INTO shield_events
                         (source, kind, dedupe_key, tier, disposition, rule_key, title_sealed, inbox_task_id, occurred_at, flushed_at)
                       VALUES ('life_state', $1, $2, 'normal', 'dispatched', 'life_transition', $3, $4, $5, $5)""",
                    tr["kind"], dkey[:160], sealer.seal(tr["title"]), task_id, cur_now,
                )
                dispatched += 1
                woke = True
    if woke:
        nijika_bridge.notify_inbox_wakeup()
    return {
        "detected": len(candidates),
        "dispatched": dispatched,
        "shadow": shadow,
        "skipped_dedupe": skipped,
        "deferred_by_bandit": deferred,
    }
