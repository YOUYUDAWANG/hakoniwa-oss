"""计划阶段 3.4：一次问完的「这天」。hakoniwa_nijika_context(day=…) 的 day_full 里放齐那天的日程、花了什么、
重要的信、电脑和手机在用什么、听了什么、和她说过什么、QQ 上说过什么。哪块读不到写进 more_unavailable，不拖垮别的。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import domains, nijika_mcp, plain_chat
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer, new_key

TZ = ZoneInfo("Asia/Tokyo")


@pytest.mark.asyncio(loop_scope="session")
async def test_day_full_has_the_whole_day(pool, clean):
    sealer = Sealer(new_key())
    day = date(2026, 11, 14)
    noon = datetime(2026, 11, 14, 12, tzinfo=TZ)
    async with pool.acquire() as c:
        await domains.create(c, domains.COLLECTIONS["transactions"], {"on_date": day.isoformat(), "direction": "支出", "amount": 1280,
                                                                     "currency": "JPY", "category": "餐饮", "merchant": "すき家"}, sealer, "test", "fixture")
        await c.execute("""INSERT INTO calendar_events(id, account, calendar_id, event_id, summary, start_at, end_at, sync_state)
                           VALUES ('a/p/x', 'me@example.com', 'primary', 'x', $1, $2, $3, 'synced')""",
                        sealer.seal("组会"), noon, noon + timedelta(hours=1))
        await c.execute("""INSERT INTO music_plays(owner, play_id, song_id, title, artist, album, reason, outcome, started_at)
                           VALUES ('o', 'p1', 's1', 'Nevermore', '理芽', '', 'ended', 'finished', $1),
                                  ('o', 'p2', 's1', 'Nevermore', '理芽', '', 'ended', 'finished', $2)""", noon, noon + timedelta(minutes=5))
        tid = await c.fetchval("INSERT INTO chat_threads(title) VALUES ($1) RETURNING id", sealer.seal("t"))
        for text in ("组会改时间了吗", "【验收】这句不是他说的"):
            await c.execute("INSERT INTO chat_messages(thread_id, role, speaker, parts, status, created_at) VALUES ($1, 'user', 'user', $2, 'done', $3)",
                            tid, plain_chat._seal_parts(sealer, [{"type": "text", "text": text}]), noon)
        role_tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        await c.execute("INSERT INTO persona_cards(id,card_sealed,thread_id) VALUES ($1,$2,$3)", 'card_'+'8'*24,sealer.seal('{}'),role_tid)
        await c.execute("INSERT INTO chat_messages(thread_id,role,speaker,parts,status,created_at) VALUES ($1,'user','user',$2,'done',$3)",role_tid,plain_chat._seal_parts(sealer,[{'type':'text','text':'角色私密蓝书签'}]),noon)
    brain = SimpleNamespace(now_fn=lambda: datetime(2026, 11, 16, 12, tzinfo=TZ), today_fn=lambda: date(2026, 11, 16),
                            settings=SimpleNamespace(timezone="Asia/Tokyo"))
    st = SimpleNamespace(pool=pool, sealer=sealer, brain=brain, settings=brain.settings)
    out = await nijika_mcp.nijika_context_op(st, Principal("key", "her", frozenset({"read", "sealed", "nijika"})), day=day.isoformat())
    d = out["day_full"]
    assert [e["title"] for e in d["schedule"]["events"]] == ["组会"]
    assert d["schedule"]["google_calendar_coverage"] == "unconfigured"
    assert d["spending"]["expense_by_currency"] == {"JPY": 1280.0} and "すき家" in d["spending"]["items"][0]
    assert d["music"] == ["《Nevermore》理芽 ×2"]
    assert d["talked_with_her"] == ["组会改时间了吗"]                         # 借他对话框发的验收那句不算他说的
    assert d["mail"] == {"withheld": "邮件要 mail 权限"}                         # 没有 mail 不给信
    assert "screens" in d and "qq_said" in d


@pytest.mark.asyncio(loop_scope="session")
async def test_context_says_which_data_is_old(pool, clean):
    """计划阶段 3.6：上下文带 freshness，旧了的、一条都没有的数据源列出来。"""
    async with pool.acquire() as c:
        await c.execute("INSERT INTO machine_samples(node_id, sampled_at, cpu_pct) VALUES ('oci', now() - interval '3 hours', 5)")
    brain = SimpleNamespace(now_fn=lambda: datetime.now(TZ), today_fn=lambda: date.today(), settings=SimpleNamespace(timezone="Asia/Tokyo"))
    st = SimpleNamespace(pool=pool, sealer=Sealer(new_key()), brain=brain, settings=brain.settings)
    out = await nijika_mcp.nijika_context_op(st, Principal("key", "her", frozenset({"read", "sealed", "nijika"})))
    f = out["freshness"]
    assert f["as_of"] and any(s.startswith("电脑和服务器的状态") for s in f["stale"]) and "邮箱" in f["no_data"]
