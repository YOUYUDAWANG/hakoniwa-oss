"""静音护盾的账要是真的（2026-11-12）。

审查时线上 shield_events 是 0 行：邮件和事件其实一直按注意力规则在静音，只是从没记过账，
台面上却固定写着「琐碎通知都在门外替你接住了」。现在静音的那一刻记一笔；只记账，不排队、不唤醒虹夏。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import attention, cellar, clock, event_coalescer, living_desk
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")


@pytest.mark.asyncio(loop_scope="session")
async def test_record_quiet_only_books_the_muted_item_and_never_wakes_nijika(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    today_d = datetime.now(JST).date()   # 台面那句按「今天」算：记账记在现在，今天就得是真的今天
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM shield_events")
        inbox_before = await conn.fetchval("SELECT count(*) FROM nijika_inbox")
        assert (await living_desk.build_shield_whisper(conn, today_d))["text"] == ""   # 没记录就不说话

        first = await event_coalescer.record_quiet(conn, sealer, source="mail", kind="promo", title="双十一大促最后一天",
                                                   tier="mute", rule_key="promo", dedupe_key="mail:101")
        again = await event_coalescer.record_quiet(conn, sealer, source="mail", kind="promo", title="双十一大促最后一天",
                                                   tier="mute", rule_key="promo", dedupe_key="mail:101")
        other = await event_coalescer.record_quiet(conn, sealer, source="github", kind="ci", title="CI 通过",
                                                   tier="quiet", dedupe_key="event:7")
        assert first and again is None and other        # 同一封只记一次
        rows = await conn.fetch("SELECT source, tier, disposition, title_sealed, inbox_task_id FROM shield_events ORDER BY id")
        assert [(r["source"], r["tier"], r["disposition"]) for r in rows] == [("mail", "mute", "shielded"), ("github", "quiet", "shielded")]
        assert all(r["title_sealed"].startswith("enc:v1:") and r["inbox_task_id"] is None for r in rows)
        assert await conn.fetchval("SELECT count(*) FROM nijika_inbox") == inbox_before   # 不唤醒她

        whisper = await living_desk.build_shield_whisper(conn, today_d)
        assert whisper["muted_count"] == 2 and "收起了 2 条" in whisper["text"]


@pytest.mark.asyncio(loop_scope="session")
async def test_record_quiet_failure_does_not_break_the_caller_transaction(pool, clean, settings, monkeypatch):
    """记账出错（这里让处置值违反表上的约束）只回滚这一笔：返回 None，外层事务照常继续。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM shield_events")
        async with conn.transaction():
            ok_id = await event_coalescer.record_quiet(conn, sealer, source="mail", kind="promo", title="先记一笔", dedupe_key="mail:301")
            monkeypatch.setattr(event_coalescer, "_disposition_for_quiet", lambda *a: "表里没有的处置")
            assert await event_coalescer.record_quiet(conn, sealer, source="mail", kind="promo", title="这笔会失败", dedupe_key="mail:302") is None
            monkeypatch.undo()
            # 外层事务没被拖垮：还能接着查、接着写
            assert await conn.fetchval("SELECT count(*) FROM shield_events") == 1
            assert await event_coalescer.record_quiet(conn, sealer, source="mail", kind="promo", title="后面照常", dedupe_key="mail:303")
        assert ok_id and await conn.fetchval("SELECT count(*) FROM shield_events") == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_desk_whisper_counts_today_and_agrees_with_observatory(pool, clean, settings):
    """回归（2026-11-15 后端审查）：台面那句「今天按你的静音规则收起了 N 条」查的是滚动 24 小时；
    「今天记了 N 笔个人账」有自动入账记录时数的是那些记录、没有时改数当天流水；观测台的「归档 N 条」又是另一个数。
    现在：写「今天」的按今天算，归档条数和观测台调同一个函数，记了几笔个人账只数今天的流水。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime.now(timezone.utc)
    today_d = now.astimezone(JST).date()
    midnight = datetime(today_d.year, today_d.month, today_d.day, tzinfo=JST)
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM shield_events")

        async def book(disposition: str, at: datetime) -> None:
            await conn.execute(
                "INSERT INTO shield_events(source, kind, tier, disposition, occurred_at) VALUES ('mail', 'promo', 'mute', $1, $2)", disposition, at)

        # 昨天夜里的（离现在不到 24 小时，但不是今天）
        for disp in ("shielded", "shielded", "auto_ledger"):
            await book(disp, midnight - timedelta(minutes=1))
        # 今天的：收起 1 条，自动入账 1 条，自动恢复 1 条
        for disp in ("shielded", "auto_ledger", "auto_fixed"):
            await book(disp, midnight + timedelta(seconds=1))

        whisper = await living_desk.build_shield_whisper(conn, today_d)
        assert whisper["muted_count"] == 1 and whisper["archived_count"] == 2
        assert whisper["auto_ledger_count"] == 1 and whisper["auto_fixed_count"] == 1
        assert whisper["text"] == "今天按你的静音规则收起了 1 条 · 归档 2 条" and whisper["day"] == today_d.isoformat()

        # 观测台那一行（fleet.shield_today）调的是同一个函数：不传 today 时按 now 落在东京的哪一天算，是同一个数
        seen = await event_coalescer.shield_stats_today(conn, now=now)
        assert (seen["muted"], seen["archived"]) == (whisper["muted_count"], whisper["archived_count"]) == (1, 2)
        # 昨天那一天单独数，也对得上
        yesterday = await living_desk.build_shield_whisper(conn, today_d - timedelta(days=1))
        assert yesterday["muted_count"] == 2 and yesterday["archived_count"] == 1

        # 「今天记了 N 笔个人账」只数今天的个人流水，有没有自动入账记录都是这个数
        await conn.execute(
            """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, book, created_by)
               VALUES ($1, '支出', 480, 'JPY', '餐饮', '便利店', '个人收支', 'test'),
                      ($1, '支出', 1200, 'JPY', '交通', 'Suica', '个人收支', 'test'),
                      ($2, '支出', 300, 'JPY', '餐饮', '昨天的', '个人收支', 'test')""",
            today_d, today_d - timedelta(days=1))
        whisper = await living_desk.build_shield_whisper(conn, today_d)
        assert whisper["ledger_today_count"] == 2 and whisper["auto_ledger_count"] == 1
        assert whisper["text"] == "今天按你的静音规则收起了 1 条 · 归档 2 条 · 今天记了 2 笔个人账"


@pytest.mark.asyncio(loop_scope="session")
async def test_desk_whisper_is_read_live_not_frozen_when_nijika_arranged_the_desk(pool, clean, settings):
    """虹夏摆台面那一刻的「今天收起了几条」不存进那一版：之后读台面每次现查，她哪天摆的都不影响这句话说的是今天。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    today_d = datetime.now(JST).date()
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM shield_events")
        await event_coalescer.record_quiet(conn, sealer, source="mail", kind="promo", title="促销", tier="mute", dedupe_key="mail:901")
        await living_desk.update_desk_manifest(
            conn, sealer,
            manifest={"lead_compass": {"id": "a", "title": "把立牌寄掉", "why_now": "买家今天拍下的", "half_step": "二维码整理好了", "next_label": "看寄件码"},
                      "curated_cards": []},
            reason_note="今晚只做这一件", actor="nijika", today_d=today_d)
        assert (await living_desk.get_desk_snapshot(conn, sealer, today_d=today_d))["manifest"]["shield_whisper"]["muted_count"] == 1
        await event_coalescer.record_quiet(conn, sealer, source="mail", kind="promo", title="又一封促销", tier="mute", dedupe_key="mail:902")
        later = (await living_desk.get_desk_snapshot(conn, sealer, today_d=today_d))["manifest"]["shield_whisper"]
        assert later["muted_count"] == 2 and "收起了 2 条" in later["text"]
        # 到了明天，昨天收起的不再算进「今天」
        tomorrow = (await living_desk.get_desk_snapshot(conn, sealer, today_d=today_d + timedelta(days=1)))["manifest"]["shield_whisper"]
        assert tomorrow["muted_count"] == 0 and tomorrow["text"] == ""


@pytest.mark.asyncio(loop_scope="session")
async def test_cellar_shield_today_recent_and_detail_align_and_speak_plain_chinese(pool, clean, settings):
    """回归：台面点「今天按你的静音规则收起了 N 条」打开 /api/cellar/sheet?kind=shield&id=today 时，
    必须与 shield_stats_today 100% 同口径（只含今日东京自然日的 shielded/auto_ledger/auto_fixed），
    绝不混入 coalesced/dispatched/queued/nenrin_reconcile/昨日记录，且列表与单条详情均说自然中文。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    today_d = clock.today()
    midnight = datetime(today_d.year, today_d.month, today_d.day, tzinfo=JST)
    today_at = midnight + timedelta(minutes=15)
    yesterday_at = midnight - timedelta(minutes=1)

    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM shield_events")
        await conn.execute("DELETE FROM attention_rules")
        custom_rule = await attention.upsert_rule(
            conn,
            {"kind": "mute", "scope": "mail", "sender_domain": "shop.example.jp", "note": "商城周刊自动收起"},
        )

        async def insert_ev(
            *,
            source: str,
            kind: str,
            tier: str,
            disposition: str,
            rule_key: str,
            title: str,
            summary: str = "",
            payload: str = "",
            occurred_at: datetime,
        ) -> int:
            return int(
                await conn.fetchval(
                    """INSERT INTO shield_events
                       (source, kind, tier, disposition, rule_key, title_sealed, summary_sealed, payload_sealed, occurred_at)
                       VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                       RETURNING id""",
                    source,
                    kind,
                    tier,
                    disposition,
                    rule_key,
                    sealer.seal(title),
                    sealer.seal(summary) if summary else "",
                    sealer.seal(payload) if payload else "",
                    occurred_at,
                )
            )

        # 今日实际静音/自动归档：共 4 条（2 muted + 1 auto_ledger + 1 auto_fixed）
        flea_id = await insert_ev(
            source="mail",
            kind="order",
            tier="mute",
            disposition="shielded",
            rule_key="flea-platform",
            title="メルカリ 商品が購入されました",
            occurred_at=today_at + timedelta(minutes=1),
        )
        await insert_ev(
            source="mail",
            kind="promo",
            tier="mute",
            disposition="shielded",
            rule_key=custom_rule["rule_key"],
            title="周末限定积分活动",
            occurred_at=today_at + timedelta(minutes=2),
        )
        await insert_ev(
            source="mail",
            kind="bill",
            tier="quiet",
            disposition="auto_ledger",
            rule_key="",
            title="Suica 自动充值凭条",
            summary="已自动归档交通消费 ¥2,000",
            occurred_at=today_at + timedelta(minutes=3),
        )
        await insert_ev(
            source="ops",
            kind="health.fail",
            tier="quiet",
            disposition="auto_fixed",
            rule_key="",
            title="收信任务短暂超时后已恢复",
            occurred_at=today_at + timedelta(minutes=4),
        )

        # 今日正常/加急/内部事件总线记录（绝不能混入静音清单）
        await insert_ev(
            source="nenrin_reconcile",
            kind="created.verified",
            tier="normal",
            disposition="coalesced",
            rule_key="",
            title="ref [箱庭/verified/created]",
            summary="内部同步对账",
            occurred_at=today_at + timedelta(minutes=5),
        )
        await insert_ev(
            source="mail",
            kind="other",
            tier="normal",
            disposition="coalesced",
            rule_key="",
            title="Renew to keep using Gemini in Ultra",
            summary="重要订阅续费提醒",
            occurred_at=today_at + timedelta(minutes=6),
        )
        urgent_id = await insert_ev(
            source="watch",
            kind="alert",
            tier="urgent",
            disposition="dispatched",
            rule_key="",
            title="紧急服务告警",
            summary="网关响应超时",
            occurred_at=today_at + timedelta(minutes=7),
        )
        await insert_ev(
            source="mail",
            kind="school",
            tier="normal",
            disposition="queued",
            rule_key="",
            title="教务常规通知",
            occurred_at=today_at + timedelta(minutes=8),
        )

        # 昨日的静音记录（距离现在不到 24 小时，但属于东京时间昨天，不能混进 today）
        await insert_ev(
            source="mail",
            kind="promo",
            tier="mute",
            disposition="shielded",
            rule_key="promo",
            title="昨晚的促销邮件",
            occurred_at=yesterday_at,
        )

        stats = await event_coalescer.shield_stats_today(conn, today_d=today_d)
        assert stats == {"muted": 2, "auto_ledger": 1, "auto_fixed": 1, "archived": 2}

        forbidden = (
            "[normal",
            "[mute",
            "coalesced",
            "shielded]",
            "dispatched",
            "flea-platform",
            "nenrin_reconcile",
            "审计日志",
            "拦截台账",
            "总审计条数",
            "静默拦截",
        )

        def collect_text(sheet: dict) -> str:
            chunks = [
                str(sheet.get("kind_label") or ""),
                str(sheet.get("title") or ""),
                str(sheet.get("subtitle") or ""),
                str(sheet.get("summary") or ""),
                str(sheet.get("body_text") or ""),
            ]
            for f in sheet.get("fields") or []:
                chunks.append(str(f.get("label") or ""))
                chunks.append(str(f.get("value") or ""))
            for it in sheet.get("items") or []:
                chunks.append(str(it.get("title") or ""))
                chunks.append(str(it.get("subtitle") or ""))
            return "\n".join(chunks)

        # 1) ident='today' 严格对齐今日口径
        today_sheet = await cellar.get_cellar_sheet(conn, sealer, kind="shield", ident="today")
        assert today_sheet is not None and today_sheet["id"] == "today"
        assert today_sheet["title"] == "今天收起的提醒"
        assert len(today_sheet["items"]) == stats["muted"] + stats["archived"] == 4
        today_titles = {it["title"] for it in today_sheet["items"]}
        assert today_titles == {
            "メルカリ 商品が購入されました",
            "周末限定积分活动",
            "Suica 自动充值凭条",
            "收信任务短暂超时后已恢复",
        }
        today_blob = collect_text(today_sheet)
        for bad in forbidden:
            assert bad not in today_blob, f"today 弹层泄露了内部黑话: {bad}"
        assert "Gemini in Ultra" not in today_blob and "ref" not in today_blob and "昨晚的促销邮件" not in today_blob
        assert "已按静音规则收起" in today_blob
        assert "已自动记入账本" in today_blob
        assert "已自动恢复" in today_blob
        assert "二手交易平台通知静音" in today_blob
        assert "商城周刊自动收起" in today_blob

        # 2) ident='recent' 保留近期查看，但仍只列静音/自动归档记录
        recent_sheet = await cellar.get_cellar_sheet(conn, sealer, kind="shield", ident="recent")
        assert recent_sheet is not None and recent_sheet["id"] == "recent"
        assert recent_sheet["title"] == "近期收起的提醒"
        assert len(recent_sheet["items"]) == 5
        recent_titles = {it["title"] for it in recent_sheet["items"]}
        assert "昨晚的促销邮件" in recent_titles
        assert "Gemini in Ultra" not in recent_titles and "ref [箱庭/verified/created]" not in recent_titles
        recent_blob = collect_text(recent_sheet)
        for bad in forbidden:
            assert bad not in recent_blob, f"recent 弹层泄露了内部黑话: {bad}"

        # 3) 单条底单 ident=<id>（静音条目与紧急条目）均说自然中文，不暴露 raw tier/disposition/rule_key
        flea_detail = await cellar.get_cellar_sheet(conn, sealer, kind="shield", ident=str(flea_id))
        assert flea_detail is not None and flea_detail["id"] == str(flea_id)
        flea_blob = collect_text(flea_detail)
        for bad in (*forbidden, "mute", "shielded", "order"):
            assert bad not in flea_blob, f"单条静音详情泄露内部枚举: {bad}"
        assert "已按静音规则收起" in flea_blob and "二手交易平台通知静音" in flea_blob and "邮件" in flea_blob

        urgent_detail = await cellar.get_cellar_sheet(conn, sealer, kind="shield", ident=str(urgent_id))
        assert urgent_detail is not None and urgent_detail["id"] == str(urgent_id)
        urgent_blob = collect_text(urgent_detail)
        for bad in (*forbidden, "urgent", "dispatched", "watch"):
            assert bad not in urgent_blob, f"单条提醒详情泄露内部枚举: {bad}"
        assert "已即时提醒处理" in urgent_blob and "后台盯梢" in urgent_blob and "网关响应超时" in urgent_blob

        # 4) 底册检索 kind='shield' 也只搜静音/自动归档记录且不含原始枚举
        search_res = await cellar.search_cellar(conn, sealer, query="", kind="shield")
        assert len(search_res["items"]) == 5
        search_blob = "\n".join(f"{it['title']} {it['subtitle']}" for it in search_res["items"])
        assert "shielded" not in search_blob and "coalesced" not in search_blob and "Gemini in Ultra" not in search_blob
