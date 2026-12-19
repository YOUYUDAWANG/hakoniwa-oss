"""2026-11-15：新连煤炉邮箱回溯旧信，历史补拉和公司进货生成了一串 charge-big:*，
把明天到期的订阅叩问挤出 waiting_today 前三，并顶满 ref 眼下三件事，新的叩问提不出去。

大额提醒只留给近两日、个人、非重复的扣费；同步收尾把存量里不合条件的 open 收成 dismissed。
三件事上限和 waiting_today 把纯告知（kind=提醒 或 charge-big:*）排在要拍板的提案 / 叩问后面，不占名额。
"""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from hakoniwa import finance, mail, nijika_mcp
from hakoniwa.auth import Principal
from hakoniwa import confirm_cards as items
from hakoniwa.seal import Sealer

from test_butler import FakeLLM, make_brain

TODAY = date(2026, 11, 6)  # 不是跑测试那天：生成和收起都必须认传入的今天，不能认墙上的钟


async def _charge(c, mid: str, merchant: str, product: str, amount: int, on: date) -> None:
    await c.execute(
        """INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, body, status)
           VALUES ($1, 'me@example.com', $2, 'x.com', '', '', 'done')""",
        mid, on)
    await c.execute(
        """INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, note)
           VALUES ($1, 'me@example.com', $2, $3, 'one_time', $4, 'JPY', 'none', $5, '')""",
        mid, merchant, product, amount, on)


async def _open_charge_big(c, sealer, amount: int) -> None:
    cid = await c.fetchval("SELECT id FROM charges WHERE amount = $1", amount)
    await items.create(c, sealer, run_id=None, key=f"charge-big:{cid}", mode="suggested", kind="提醒",
                       title="一笔大额扣费已记账", why="", action={"type": "none"}, status="open")


async def _status(c, amount: int) -> str | None:
    cid = await c.fetchval("SELECT id FROM charges WHERE amount = $1", amount)
    return await c.fetchval("SELECT status FROM butler_items WHERE key = $1", f"charge-big:{cid}")


@pytest.mark.asyncio(loop_scope="session")
async def test_charge_big_skips_history_company_and_dups_then_dismisses_stale(pool, clean, settings):
    """今天和昨天的个人大额才挂 open 提醒。早于昨天（仍落在旧的 7 日窗口里）、公司归属、疑似重复不挂。
    同一轮同步里刚标上的 dup_of，以及事先开着的历史 / 公司提醒，收成 dismissed；近两日的个人提醒留着。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await c.execute("INSERT INTO settings(key, value, updated_by) VALUES ('finance.mail_since', '2026-10-01', 'test')")
        await c.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', 'tok', 's', 'owner')")
        await _charge(c, "today", "Apple", "配件", 15800, TODAY)
        await _charge(c, "yest", "Apple", "配件", 16800, TODAY - timedelta(days=1))
        await _charge(c, "old", "Apple", "配件", 17800, TODAY - timedelta(days=2))  # 早于昨天，但在旧的 7 日窗口内
        await _charge(c, "co", "晴れる屋", "ポケモンカード", 45000, TODAY)
        await _charge(c, "dup", "Apple", "配件", 22000, TODAY)
        kept = await items.create(c, sealer, run_id=None, key="inq:keep-sub", mode="suggested", kind="叩问",
                                  title="订阅明天到期，还继续用吗", why="收据上下次扣款是明天", action={"type": "inquire", "options": ["继续用", "先停掉"]}, status="open")

        first = await mail.post_extract_events(c, sealer, TODAY)
        assert first["suggestions"] == 3
        assert await _status(c, 15800) == "open"
        assert await _status(c, 16800) == "open"
        assert await _status(c, 22000) == "open"
        assert await _status(c, 17800) is None
        assert await _status(c, 45000) is None
        assert await c.fetchval("SELECT owner FROM transactions WHERE source='mail' AND amount = 45000") == "公司"

        await _open_charge_big(c, sealer, 17800)
        await _open_charge_big(c, sealer, 45000)
        await c.execute(
            """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, note, created_by, source)
               VALUES ($1, '支出', 22000, 'JPY', '数码', 'Apple', '个人', '', 'test', 'web')""",
            TODAY)
        second = await mail.post_extract_events(c, sealer, TODAY)
        assert second == {"tx_synced": 0, "suggestions": 0}
        assert await _status(c, 15800) == "open"
        assert await _status(c, 16800) == "open"
        assert await _status(c, 22000) == "dismissed"
        assert await _status(c, 17800) == "dismissed"
        assert await _status(c, 45000) == "dismissed"
        assert await c.fetchval("SELECT dup_of IS NOT NULL FROM transactions WHERE source='mail' AND amount = 22000")
        assert await c.fetchval(
            "SELECT decided_by FROM butler_items WHERE key = $1",
            f"charge-big:{await c.fetchval('SELECT id FROM charges WHERE amount = 17800')}") == "mail"
        assert await c.fetchval("SELECT status FROM butler_items WHERE id = $1", kept) == "open"
        assert await c.fetchval("SELECT count(*) FROM butler_items WHERE key LIKE 'charge-big:%' AND status = 'open'") == 2

        third = await mail.post_extract_events(c, sealer, TODAY)
        assert third == {"tx_synced": 0, "suggestions": 0}
        assert await _status(c, 22000) == "dismissed"
        assert await c.fetchval("SELECT count(*) FROM butler_items WHERE key LIKE 'charge-big:%' AND status = 'open'") == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_waiting_cap_ignores_reminders_and_sorts_decisions_first(pool, clean, settings, monkeypatch):
    """一堆 charge-big / kind=提醒 不能堵死 inquire 和 suggest，也不能把真正要拍板的挤出 waiting_today 前三。
    有期限的提醒在旧排序里会排到最前；现在要拍板的仍占第一席。满三件提案之后，第 4 件才被 ref 拦住。"""
    day = date(2026, 11, 15)
    brain, _ = await make_brain(pool, settings, FakeLLM(), today=day)
    who = Principal("owner", "test", frozenset({"read", "write", "sealed", "nijika"}), via="test")
    st = SimpleNamespace(pool=pool, sealer=brain.sealer, brain=brain, settings=brain.settings)
    async with pool.acquire() as c:
        await items.create(c, brain.sealer, run_id=None, key="inq:sub-tomorrow", mode="suggested", kind="叩问",
                           title="订阅明天到期，还继续用吗", why="收据上下次扣款是明天",
                           action={"type": "inquire", "options": ["继续用", "先停掉"]}, status="open")
        await items.create(c, brain.sealer, run_id=None, key="renew:soon", mode="suggested", kind="提醒",
                           title="有一笔订阅快续费了", why="", action={"type": "none"}, status="open", due=day)
        for n in range(1, 6):
            await items.create(c, brain.sealer, run_id=None, key=f"charge-big:b{n}", mode="suggested", kind="提醒",
                               title="一笔大额扣费已记账", why="", action={"type": "none"}, status="open")
        assert await items.open_count(c, day) == 7
        assert await items.decision_open_count(c, day) == 1
        pend = await items.pending(c, brain.sealer, day, limit=3)
        assert [p["key"] for p in pend] == ["inq:sub-tomorrow", "renew:soon", "charge-big:b5"]
        full = await items.pending(c, brain.sealer, day, limit=30)
        informational = [p["kind"] == "提醒" or str(p["key"]).startswith("charge-big:") for p in full]
        assert informational == sorted(informational)

    ctx = await nijika_mcp.nijika_context_op(st, who)
    assert ctx["ok"] is True
    assert [it["key"] for it in ctx["waiting_today"]] == [p["key"] for p in full]
    assert ctx["waiting_open_count"] == 1
    assert ctx["waiting_cap"] == nijika_mcp.WAITING_CAP_2193
    monkeypatch.setattr(nijika_mcp, "WAITING_CAP_2193", 3)

    first = await nijika_mcp.nijika_action_op(
        st, who, op="suggest", key="sug:real-1", kind="待办", title="把订阅的事单独提出来",
        action={"type": "none"}, why="明天要扣款", did="对过收据上的日期")
    assert first["ok"] is True, first
    asked = await nijika_mcp.nijika_action_op(
        st, who, op="inquire", key="inq:real-2", title="这个订阅明天到期，还继续用吗",
        why="收据上的下次扣款是明天", did="对过最近两封收据",
        options=[{"label": "继续用", "then": "我按继续用记下一笔预算"},
                 {"label": "先停掉", "then": "我把这笔从下月预算里拿掉"}])
    assert asked["ok"] is True, asked
    blocked = await nijika_mcp.nijika_action_op(
        st, who, op="suggest", key="sug:real-4", kind="待办", title="第四件要拍板的事先别提",
        action={"type": "none"}, why="名额已经满了", did="数过正在等的提案")
    # 阶段二：不再硬拒第 4 张待拍板卡，改为放行并软提醒
    assert blocked["ok"] is True
    assert "待拍板卡" in blocked.get("note", "")
