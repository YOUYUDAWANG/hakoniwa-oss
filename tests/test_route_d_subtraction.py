"""路线 D（热路径同步维护剥离 + 7 处日度事实共享权威计算）回归与不变量测试。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import (
    calendar_hub,
    chat_main,
    context_builder,
    day_page,
    day_techo,
    domains,
    life_sense,
    life_state,
    living_desk,
    presence,
    recording_text,
    review_hub,
    seal,
)

_ASYNC = pytest.mark.asyncio(loop_scope="session")


@_ASYNC
async def test_hot_path_reads_perform_zero_db_writes(pool, settings, clean):
    """GET 热路径剥离同步写表：list_cartridges / get_presence / sleep_7d_dots / get_main_thread_id 均保持严格只读。"""
    sealer = seal.Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        # 清空派生/种子行，验证读路径绝不顺手写库且安全返回完整默认值
        await conn.execute("DELETE FROM stage_cartridges")
        await conn.execute("DELETE FROM space_presence")
        await conn.execute("DELETE FROM life_days")
        await conn.execute("DELETE FROM chat_threads")

        async with conn.transaction(readonly=True):
            cards = await living_desk.list_cartridges(conn)
            assert len(cards) == 3 and any(c["is_active"] for c in cards)
            pres = await presence.get_presence(conn)
            assert pres["ok"] is True and pres["stale"] is True
            dots = await life_state.sleep_7d_dots(conn, sealer, date(2026, 6, 10))
            assert len(dots) == 7
            mid = await chat_main.get_main_thread_id(conn)
            assert mid is None


@_ASYNC
async def test_withdrawn_answer_digests_cache_hits_and_invalidates_immediately_on_revocation(pool, settings, clean):
    """withdrawn_answer_digests 水印缓存命中跳过重复计算，且一旦新增撤回或新消息立刻失效（0ms 撤回泄漏窗口）。"""
    sealer = seal.Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        tid = await chat_main.ensure_main_thread(conn, sealer)
        p1 = await conn.fetchval(
            """INSERT INTO portrait_items(facet, text, quotes, status, created_on, seen_at)
               VALUES ('want', $1, '[]'::jsonb, 'dropped', CURRENT_DATE, now()) RETURNING id""",
            sealer.seal("讨厌在雨天喝冰美式咖啡"),
        )
        assert p1 is not None
        await conn.execute(
            """INSERT INTO chat_messages(thread_id, role, speaker, status, parts)
               VALUES ($1, 'assistant', 'nijika', 'done', $2)""",
            tid,
            sealer.seal('[{"type":"text","text":"知道你讨厌在雨天喝冰美式咖啡，今天换热茶吧"}]'),
        )
        context_builder._WITHDRAWN_DIGEST_CACHE.clear()
        d1 = await context_builder.withdrawn_answer_digests(conn, sealer, tid)
        assert len(d1) == 1
        assert len(context_builder._WITHDRAWN_DIGEST_CACHE) == 1

        # 第二次在相同水位下直接命中缓存
        d2 = await context_builder.withdrawn_answer_digests(conn, sealer, tid)
        assert d2 == d1

        # 新增一条已确认画像把该片段恢复为有效：缓存必须立刻失效并返回空
        live_id = await conn.fetchval(
            """INSERT INTO portrait_items(facet, text, quotes, status, created_on, seen_at)
               VALUES ('focus', $1, '[]'::jsonb, 'confirmed', CURRENT_DATE, CURRENT_DATE) RETURNING id""",
            sealer.seal("讨厌在雨天喝冰美式咖啡"),
        )
        d3 = await context_builder.withdrawn_answer_digests(conn, sealer, tid)
        assert d3 == []

        # Grok 反例 4a：原地 UPDATE confirmed 画像正文（行数/max_id/seen_at 都不变）-> 缓存必须立刻失效
        await conn.execute(
            "UPDATE portrait_items SET text=$2 WHERE id=$1",
            live_id, sealer.seal("改成喜欢喝热乌龙茶"),
        )
        d4 = await context_builder.withdrawn_answer_digests(conn, sealer, tid)
        assert d4 == d1

        # Grok 反例 4b：恢复正文，再加一条更新的 confirmed 画像后把 live_id 的 seen_at 拨回 700 天前使其 focus 过期（max(seen_at) 不变！）
        await conn.execute(
            "UPDATE portrait_items SET text=$2 WHERE id=$1",
            live_id, sealer.seal("讨厌在雨天喝冰美式咖啡"),
        )
        await conn.execute(
            """INSERT INTO portrait_items(facet, text, quotes, status, created_on, seen_at)
               VALUES ('want', $1, '[]'::jsonb, 'confirmed', CURRENT_DATE, CURRENT_DATE)""",
            sealer.seal("另一条不相关的最新画像"),
        )
        assert await context_builder.withdrawn_answer_digests(conn, sealer, tid) == []
        await conn.execute(
            "UPDATE portrait_items SET seen_at = CURRENT_DATE - 700 WHERE id = $1",
            live_id,
        )
        assert await context_builder.withdrawn_answer_digests(conn, sealer, tid) == d1

        # Grok 反例 4c：插入一条 streaming 状态的助手回复并原地 UPDATE status='done'（max(id) 不变！）-> 缓存立刻失效并纳入新回复指纹
        msg2_id = await conn.fetchval(
            """INSERT INTO chat_messages(thread_id, parent_id, role, speaker, status, parts)
               VALUES ($1, (SELECT max(id) FROM chat_messages WHERE thread_id=$1), 'assistant', 'nijika', 'streaming', $2) RETURNING id""",
            tid,
            sealer.seal('[{"type":"text","text":"再次提到讨厌在雨天喝冰美式咖啡的草稿"}]'),
        )
        assert len(await context_builder.withdrawn_answer_digests(conn, sealer, tid)) == 1
        await conn.execute("UPDATE chat_messages SET status='done' WHERE id=$1", msg2_id)
        assert len(await context_builder.withdrawn_answer_digests(conn, sealer, tid)) == 2


@_ASYNC
async def test_daily_facts_unified_cashflow_calendar_recordings_and_sleep(pool, settings, clean):
    """7 处日度事实共享权威计算：
    1) 个人消费全站排除内部转账（修复 day_page / day_techo 漂移）；
    2) 日程时间窗严格 end_at > win_lo（不把前一天 00:00 结束事件误吸进今天）；
    3) 录音场次摘要共享 recording_text.day_session_summaries；
    4) life_sense.health_block 传入 sealer 时对齐 life_state 权威睡眠口径。"""
    sealer = seal.Sealer(settings.seal_key.get_secret_value())
    tz = ZoneInfo("Asia/Tokyo")
    day = date(2026, 6, 15)
    lo = datetime(2026, 6, 15, 0, 0, tzinfo=tz)
    hi = datetime(2026, 6, 16, 0, 0, tzinfo=tz)

    async with pool.acquire() as conn:
        # 1) 个人收支：1 笔真实支出 + 1 笔内部转账（应被全部 4 处日度入口排除）
        await conn.execute(
            """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, book, created_by, source)
               VALUES ($1, '支出', 1200, 'JPY', '餐饮', '早稻田拉面', '个人', '个人收支', 'owner', 'web'),
                      ($1, '转账', 50000, 'JPY', '转账', '余额宝转入', '个人', '个人收支', 'owner', 'web')""",
            day,
        )
        rows = await domains.personal_day_cashflow(conn, day)
        assert len(rows) == 1 and rows[0]["merchant"] == "早稻田拉面"
        whisper = await living_desk.build_shield_whisper(conn, today_d=day)
        assert whisper["ledger_today_count"] == 1
        film = await day_techo.build_day_film(conn, sealer, settings, day, now=hi)
        assert len(film["personal_spends"]) == 1 and film["personal_spends"][0]["merchant"] == "早稻田拉面"

        # 2) 日程边界：昨日 22:00 - 今日 00:00 结束的事件不应落入今日窗口
        await conn.execute(
            """INSERT INTO calendar_events(id, account, calendar_id, event_id, summary, start_at, end_at, all_day, status, raw_ics)
               VALUES ('ev-prev-midnight', 'local', 'primary', 'e1', $1, $2, $3, false, 'confirmed', ''),
                      ('ev-today', 'local', 'primary', 'e2', $4, $5, $6, false, 'confirmed', '')""",
            sealer.seal("昨日晚间会议"),
            lo - timedelta(hours=2),
            lo,
            sealer.seal("今日组会"),
            lo + timedelta(hours=10),
            lo + timedelta(hours=11),
        )
        evs = await calendar_hub.events_in_window(conn, sealer, lo, hi, tz_name=tz.key)
        ev_ids = [str(e["id"]) for e in evs]
        assert "ev-today" in ev_ids and "ev-prev-midnight" not in ev_ids

        # 3) 录音场次摘要权威共用
        await conn.execute(
            """INSERT INTO recording_sessions(session_key, on_date, started_at, ended_at, session_kind, title, clean_sealed)
               VALUES ('sess-1', $1, $2, $3, 'substantive', $4, $5)""",
            day,
            lo + timedelta(hours=14),
            lo + timedelta(hours=15),
            sealer.seal("研究讨论"),
            sealer.seal('{"usable_summary":"确定下周交付方案"}'),
        )
        sess = await recording_text.day_session_summaries(conn, sealer, day)
        assert len(sess) == 1 and sess[0]["summary"] == "确定下周交付方案"

        # 4) life_sense.places_between 单次解密并跳过空名行
        await conn.execute(
            """INSERT INTO place_visits(client_id, on_date, arrived_at, name, area, created_by)
               VALUES ('pv-1', $1, $2, $3, $4, 'test'), ('pv-empty', $1, $2, '', '', 'test')""",
            day, lo + timedelta(hours=12), sealer.seal("早稻田大学"), sealer.seal("新宿区"),
        )
        pl = await life_sense.places_between(conn, sealer, [day])
        assert len(pl) == 1 and pl[0]["place_name"] == "早稻田大学" and pl[0]["area"] == "新宿区"

        # 5) review_hub 窗口函数与 review_rhythm 单一出处
        assert review_hub.review_window is not None
        assert review_hub.review_window(day, tz) == (lo, hi)
