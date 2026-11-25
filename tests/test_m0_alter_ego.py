"""阶段 M0：当面交代放宽字段和年轮直写、批量改写可整批撤销、卡牌归属公司、邮件提醒不再双写、日历 403 和晨间带回安静归档。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import httpx
import pytest

from hakoniwa import domains, events, finance, gcal, mail
from types import SimpleNamespace
from hakoniwa import card_actions as actions, confirm_cards as items, nijika_mcp
from hakoniwa.chat_bridge_runtime import TOOL_LABELS
from hakoniwa.seal import Sealer

from fakes import FakeHub, FakeNenrin
from test_butler import OWNER, TODAY, FakeLLM, make_brain


def test_said_opens_business_fields_and_nenrin_background_stays_closed():
    # 2026-11-23 Wave B：本地可逆修改与非 user_decision 年轮事实均自带撤销快照，不再按白名单截留；
    # 不可逆底线（invite / login_help）和批量参数校验仍保留。
    owner = actions.parse({"type": "update", "collection": "transactions", "id": 1, "data": {"owner": "公司"}})
    assert actions.direct_allowed(owner, said=False) is None
    assert actions.direct_allowed(owner, said=True) is None
    amount = actions.parse({"type": "update", "collection": "transactions", "id": 1, "data": {"amount": 1200}})
    assert actions.direct_allowed(amount, said=False) is None
    acct = actions.parse({"type": "update", "collection": "accounts", "id": 1, "data": {"note": "公户"}})
    assert actions.direct_allowed(acct, said=False) is None
    batch = actions.parse({"type": "batch_update", "collection": "transactions", "ids": [1, 2], "data": {"owner": "公司"}})
    assert actions.direct_allowed(batch, said=False) is None
    add = actions.parse({"type": "batch_add", "collection": "transactions", "rows": [{"amount": 10, "merchant": "店"}]})
    assert actions.direct_allowed(add, said=False) is None
    fact = actions.parse({"type": "nenrin_fact", "project": "年轮", "category": "next", "text": "把卡牌进货归到公司"})
    assert actions.direct_allowed(fact, said=False) is None
    facts = actions.parse({"type": "write_facts", "facts": [{"project": "年轮", "category": "background", "text": "卡牌进货算公司经营"}]})
    assert actions.direct_allowed(facts, said=False) is None
    assert actions.direct_allowed(actions.parse({"type": "invite"}), said=True) is not None
    assert actions.direct_allowed(actions.parse({"type": "login_help", "site": "x", "resume": "继续"}), said=True) is not None
    assert actions.parse({"type": "batch_update", "collection": "transactions", "ids": [1, "2"], "data": {"owner": "公司"}})["ids"] == [1, 2]
    for bad_ids in ([], [True], [1.9], [0], ["1.5"], [-3]):
        with pytest.raises(actions.ActionError):
            actions.parse({"type": "batch_update", "collection": "transactions", "ids": bad_ids, "data": {"owner": "公司"}})
    with pytest.raises(actions.ActionError):
        actions.parse({"type": "batch_add", "collection": "transactions", "rows": [{} for _ in range(201)]})


def test_card_and_flea_rules_beat_daily_goods():
    assert finance.guess_category("セブン-イレブン") == "餐饮"
    assert finance.guess_category("ユニクロ") == "日用"
    assert finance.guess_category("magic shop") == "其他"
    assert finance.guess_category("ポケモンカード ボックス") == "公司经营"
    assert finance.guess_category("PSA 10 ピカチュウ") == "公司经营"
    assert finance.guess_category("メルカリ 仕入れ") == "公司经营"
    assert finance.guess_category("メルカリ", "チルタリスCHR等4枚") == "公司经营"
    assert finance.guess_category("駿河屋", "井芹仁菜 アクリルスタンド") == "公司经营"
    assert finance.guess_category("メルカリ", "掃除機") == "日用"
    assert finance.money_owner(source="mail", blob="メルカリ 掃除機", category="日用", direction="支出") == "个人"
    assert finance.money_owner(source="csv", blob="メルカリ 売上金", category="收入", direction="收入") == "公司"
    assert finance.guess_category("Yahoo!フリマ トレカ") == "公司经营"
    _, mercari_in = finance.parse_csv("商品名,販売利益,取引完了日\nピカチュウ,3000,2026-11-02\n")
    assert mercari_in[0]["source"] == "mercari" and mercari_in[0]["direction"] == "收入" and mercari_in[0]["owner"] == "公司"
    _, mercari_out = finance.parse_csv("商品名,販売価格,取引完了日\nカード,1500,2026-11-02\n")
    assert mercari_out[0]["category"] == "公司经营" and mercari_out[0]["owner"] == "公司"
    _, explicit = finance.parse_csv("商品名,販売利益,取引完了日,owner\nピカチュウ,1000,2026-11-02,个人\n")
    assert explicit[0]["owner"] == "个人"
    _, yahoo = finance.parse_csv("date,amount,merchant,direction\n2026-11-02,1200,Yahoo!フリマ,收入\n")
    assert yahoo[0]["category"] == "收入" and yahoo[0]["owner"] == "公司"
    _, ebay = finance.parse_csv(
        "Order number,Transaction ID,Net amount,Item title,Transaction creation date,Type\n"
        "1,T1,20.00,Card,2026-11-02,Order\n")
    assert ebay[0]["source"] == "ebay" and ebay[0]["owner"] == "公司"


async def _tx(conn, sealer, **extra) -> int:
    data = {"amount": 100, "direction": "支出", "currency": "JPY", "category": "其他", "merchant": "店",
            "owner": "个人", "on_date": "2026-11-01", "note": "进货备注"}
    data.update(extra)
    item = await domains.create(conn, domains.COLLECTIONS["transactions"], data, sealer, "test", "web")
    return item["id"]


@pytest.mark.asyncio(loop_scope="session")
async def test_said_update_owner_keeps_full_undo(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    env = brain.env()
    async with pool.acquire() as c:
        tid = await _tx(c, env.sealer, merchant="メルカリ")
        msg, undo, _ = await actions.execute(c, env, actions.parse(
            {"type": "update", "collection": "transactions", "id": tid, "data": {"owner": "公司", "amount": 880}}),
            actions.BUTLER, ref="said:owner", said=True)
        assert "归属" in msg and undo["old"]["owner"] == "个人" and undo["new"]["owner"] == "公司" and undo["old"]["amount"] == 100
        iid = await items.create(c, env.sealer, run_id=None, key="said:owner", mode="done", kind="记录", title="改归属",
                                 why="", action={"type": "update", "collection": "transactions", "id": tid, "data": {"owner": "公司"}},
                                 undo=undo, status="done", result=msg)
        assert await c.fetchval("SELECT owner FROM transactions WHERE id=$1", tid) == "公司"
        await items.undo(c, env, iid, OWNER)
        assert await c.fetchval("SELECT owner FROM transactions WHERE id=$1", tid) == "个人"
        assert await c.fetchval("SELECT amount FROM transactions WHERE id=$1", tid) == 100

        keep = await _tx(c, env.sealer, merchant="PayPay")
        dup = await _tx(c, env.sealer, merchant="邮件收据")
        await c.execute("UPDATE transactions SET dup_of=$2, not_dup=false WHERE id=$1", dup, keep)
        _, dup_undo, _ = await actions.execute(c, env, actions.parse(
            {"type": "batch_update", "collection": "transactions", "ids": [dup], "data": {"not_dup": True}}),
            actions.BUTLER, ref="said:notdup", said=True)
        assert await c.fetchval("SELECT dup_of FROM transactions WHERE id=$1", dup) is None
        assert dup_undo["prev"][0]["old"]["dup_of"] == keep
        dup_iid = await items.create(c, env.sealer, run_id=None, key="said:notdup", mode="done", kind="记录", title="取消疑似重复",
                                     why="", action={"type": "batch_update", "collection": "transactions", "ids": [dup], "data": {"not_dup": True}},
                                     undo=dup_undo, status="done")
        await items.undo(c, env, dup_iid, OWNER)
        row = await c.fetchrow("SELECT dup_of, not_dup FROM transactions WHERE id=$1", dup)
        assert row["dup_of"] == keep and row["not_dup"] is False


@pytest.mark.asyncio(loop_scope="session")
async def test_batch_update_is_atomic_and_undoes_as_one(pool, clean, settings, monkeypatch):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    env = brain.env()
    async with pool.acquire() as c:
        a, b = await _tx(c, env.sealer, merchant="甲"), await _tx(c, env.sealer, merchant="乙")
        action = actions.parse({"type": "batch_update", "collection": "transactions", "ids": [a, b],
                                 "data": {"owner": "公司", "category": "公司经营", "note": "整批归公司"}})
        msg, undo, _ = await actions.execute(c, env, action, actions.BUTLER, ref="batch:owner", said=True)
        assert "2" in msg and undo["type"] == "batch_restore" and [p["id"] for p in undo["prev"]] == [a, b]
        assert all(p["old"]["owner"] == "个人" and p["new"]["owner"] == "公司" for p in undo["prev"])
        iid = await items.create(c, env.sealer, run_id=None, key="batch:owner", mode="done", kind="记录", title="整批改归属",
                                 why="", action=action, undo=undo, status="done", result=msg)
        await domains.update(c, domains.COLLECTIONS["transactions"], b, {"owner": "个人"}, env.sealer, actor="test")
        with pytest.raises(items.ItemError, match="之后又改过"):
            await items.undo(c, env, iid, OWNER)
        assert await c.fetchval("SELECT owner FROM transactions WHERE id=$1", a) == "公司"
        assert await c.fetchval("SELECT owner FROM transactions WHERE id=$1", b) == "个人"

        c_id, d = await _tx(c, env.sealer, merchant="丙"), await _tx(c, env.sealer, merchant="丁")
        action2 = actions.parse({"type": "batch_update", "collection": "transactions", "ids": [c_id, d], "data": {"owner": "公司"}})
        _, undo2, _ = await actions.execute(c, env, action2, actions.BUTLER, ref="batch:ok", said=True)
        iid2 = await items.create(c, env.sealer, run_id=None, key="batch:ok", mode="done", kind="记录", title="整批再改",
                                  why="", action=action2, undo=undo2, status="done")
        restored = await items.undo(c, env, iid2, OWNER)
        assert "改回去了" in restored["result"]
        assert await c.fetchval("SELECT count(*) FROM transactions WHERE id = ANY($1::bigint[]) AND owner='个人'", [c_id, d]) == 2

        real = domains.update
        calls = {"n": 0}

        async def boom(conn, coll, item_id, data, sealer, *, actor="", if_updated_at=None):
            calls["n"] += 1
            if calls["n"] == 2:
                raise domains.Invalid("第二笔故意失败")
            return await real(conn, coll, item_id, data, sealer, actor=actor, if_updated_at=if_updated_at)

        monkeypatch.setattr(domains, "update", boom)
        e, f = await _tx(c, env.sealer, merchant="戊"), await _tx(c, env.sealer, merchant="己")
        with pytest.raises(domains.Invalid, match="第二笔故意失败"):
            await actions.execute(c, env, actions.parse(
                {"type": "batch_update", "collection": "transactions", "ids": [e, f], "data": {"owner": "公司"}}),
                actions.BUTLER, ref="batch:boom", said=True)
        assert await c.fetchval("SELECT count(*) FROM transactions WHERE id = ANY($1::bigint[]) AND owner='个人'", [e, f]) == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_batch_add_rolls_back_and_skips_existing_ext_id(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    env = brain.env()
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, ext_id, note, created_by, source)
               VALUES ('2026-11-01', '支出', 50, 'JPY', '其他', '已有', '个人', 'OLD-1', '', 'test', 'butler_batch')""")
        kept = await c.fetchval("SELECT id FROM transactions WHERE ext_id='OLD-1'")
        action = actions.parse({"type": "batch_add", "collection": "transactions", "rows": [
            {"amount": 10, "merchant": "跳过", "on_date": "2026-11-02", "direction": "支出", "ext_id": "OLD-1"},
            {"amount": 20, "merchant": "新的", "on_date": "2026-11-02", "direction": "支出", "category": "公司经营", "owner": "公司", "ext_id": "NEW-1"},
        ]})
        msg, undo, ex = await actions.execute(c, env, action, actions.BUTLER, ref="batch:add", said=True)
        assert ex["skipped"] == 1 and len(ex["ids"]) == 1 and "跳过" in msg
        new_id = ex["ids"][0]
        row = await c.fetchrow("SELECT source, ext_id, owner FROM transactions WHERE id=$1", new_id)
        assert row["source"] == "butler_batch" and row["ext_id"] == "NEW-1" and row["owner"] == "公司"
        iid = await items.create(c, env.sealer, run_id=None, key="batch:add", mode="done", kind="记录", title="整批记入",
                                 why="", action=action, undo=undo, status="done", result=msg)
        gone = await items.undo(c, env, iid, OWNER)
        assert gone["status"] == "undone" and "删掉了" in gone["result"]
        assert await c.fetchval("SELECT count(*) FROM transactions WHERE id=$1", new_id) == 0
        assert await c.fetchval("SELECT id FROM transactions WHERE ext_id='OLD-1'") == kept

        before = await c.fetchval("SELECT count(*) FROM transactions")
        with pytest.raises(domains.Invalid, match="不存在"):
            await actions.execute(c, env, actions.parse({"type": "batch_add", "collection": "transactions", "rows": [
                {"amount": 30, "merchant": "会滚回去", "on_date": "2026-11-03", "direction": "支出"},
                {"amount": 40, "merchant": "坏账户", "on_date": "2026-11-03", "direction": "支出", "account_id": 999999},
            ]}), actions.BUTLER, ref="batch:fk", said=True)
        assert await c.fetchval("SELECT count(*) FROM transactions") == before
        assert await c.fetchval("SELECT count(*) FROM transactions WHERE merchant='会滚回去'") == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_said_nenrin_and_write_facts(pool, clean, settings):
    brain, fake = await make_brain(pool, settings, FakeLLM(), fake=FakeNenrin())
    env = brain.env()
    fact = actions.parse({"type": "nenrin_fact", "project": "年轮", "category": "next", "text": "当面交代的待办"})
    facts = actions.parse({"type": "write_facts", "facts": [{"project": "年轮", "category": "background", "text": "卡牌进货归公司"}]})
    async with pool.acquire() as c:
        msg, _, _ = await actions.execute(c, env, fact, actions.BUTLER, ref="fact:next", said=True)
        assert "年轮记了一条" in msg
        msg2, _, _ = await actions.execute(c, env, facts, actions.BUTLER, ref="facts:bg", said=True)
        assert "年轮记了 1 条" in msg2
    st = SimpleNamespace(pool=pool, sealer=env.sealer, settings=settings, brain=SimpleNamespace(env=lambda: env))
    rec = await nijika_mcp._mcp_record(st, key="facts:tool", kind="记录", title="记年轮背景", action={"type": "write_facts", "facts": [{"project": "年轮", "category": "verified", "text": "已核实"}]}, said=True)
    assert rec["ok"] is True and "已记下" in rec["note"] or "记下了" in rec["note"]
    assert [w["category"] for w in fake.writes] == ["next", "background", "verified"]
    # 无真实设计说明（answered_quote=""）时不得采信模型自编 source_quote，自动降级为 agent_report
    async with pool.acquire() as c:
        await actions.execute(c, env, actions.parse(
            {"type": "nenrin_fact", "project": "年轮", "category": "decision", "text": "拍板",
             "source_kind": "user_decision", "source_quote": "拍板"}), actions.BUTLER, ref="fact:dec", said=True, answered_quote="")
    assert fake.writes[-1]["source_kind"] == "agent_report"
    assert not fake.writes[-1].get("source_quote")


@pytest.mark.asyncio(loop_scope="session")
async def test_sync_charges_card_business_owner_is_company(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await c.execute("INSERT INTO settings(key, value, updated_by) VALUES ('finance.mail_since', '2026-11-01', 'test')")
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', 'tok', 's', 'owner')")
        await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, body, status) VALUES ('m1', 'me@example.com', now(), 'x.com', '', '', 'done')")
        await c.execute(
            """INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, note)
               VALUES ('m1', 'me@example.com', '晴れる屋', 'ポケモンカード', 'one_time', 3000, 'JPY', 'none', '2026-11-02', ''),
                      ('m1', 'me@example.com', 'Amazon', '本', 'one_time', 1500, 'JPY', 'none', '2026-11-03', '')""")
        await finance.sync_charges(c, sealer, "mail")
        card = await c.fetchrow("SELECT owner, category FROM transactions WHERE merchant LIKE '晴れる屋%'")
        daily = await c.fetchrow("SELECT owner, category FROM transactions WHERE merchant LIKE 'Amazon%'")
    assert card["owner"] == "公司" and card["category"] == "公司经营"
    assert daily["owner"] == "个人" and daily["category"] == "日用"


@pytest.mark.asyncio(loop_scope="session")
async def test_mail_mute_does_not_swallow_bills_and_skips_mail_todo(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    today_ = date(2026, 11, 6)
    now = datetime(2026, 11, 6, tzinfo=timezone.utc)
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO butler_items(key, mode, kind, title, why, action, undo, status, reject_reason, decided_at)
               VALUES ('mute:remind', 'suggested', '提醒', 't', 'w', '{}', '{}', 'rejected', $1, now())""",
            items.MUTE_REASON)
        assert await items.muted_kind(c, "提醒")
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', 'tok', 's', 'owner')")
        await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, body, status) VALUES ('m1', 'me@example.com', now(), 'anthropic.com', '', '', 'done')")
        await c.execute(
            """INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, next_renewal, note)
               VALUES ('m1', 'me@example.com', 'Anthropic', 'Claude Max', 'subscription', 200, 'USD', 'month', '2026-10-10', '2026-11-10', ''),
                      ('m1', 'me@example.com', 'Apple Store', '配件', 'one_time', 15800, 'JPY', 'none', '2026-11-05', NULL, '')""")
        for mid, dom, kind in (("bill1", "power.example", "bill"), ("due1", "school.example", "deadline"), ("sch1", "class.example", "school")):
            await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, status) VALUES ($1, 'me@example.com', $2, $3, 'done')", mid, now, dom)
            await c.execute(
                """INSERT INTO mail_info(message_id, account, received_at, sender_domain, kind, summary, action, needs_action, due, important)
                   VALUES ($1, 'me@example.com', $2, $3, $4, $5, $6, true, $7, true)""",
                mid, now, dom, kind, sealer.seal(f"{kind} 摘要"), sealer.seal(f"{kind} 要办"), today_ + timedelta(days=3))
        out = await mail.post_extract_events(c, sealer, today_)
        assert out["suggestions"] == 2
        assert await c.fetchval("SELECT count(*) FROM butler_items WHERE key LIKE 'mail-todo:%'") == 0
        assert await c.fetchval("SELECT count(*) FROM butler_items WHERE key LIKE 'renew:%'") == 1
        assert await c.fetchval("SELECT count(*) FROM butler_items WHERE key LIKE 'charge-big:%'") == 1
        todo = (await mail.info_today(c, sealer, today_))["todo"]
        kinds = {g["kind"] for g in todo}
    assert {"bill", "deadline", "school"} <= kinds
    assert all(g["in_days"] == 3 for g in todo)
    assert mail.remind_muted_blocks("bill", True) is False
    assert mail.remind_muted_blocks("deadline", True) is False
    assert mail.remind_muted_blocks("school", True) is False
    assert mail.remind_muted_blocks("renewal", True) is False
    assert mail.remind_muted_blocks("charge", True) is False
    assert mail.remind_muted_blocks("other", True) is True


@pytest.mark.asyncio
async def test_gcal_403_access_not_configured_is_specific():
    def off(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": {"errors": [{"reason": "accessNotConfigured"}],
                                                   "message": "Calendar API has not been used in project 1 before or it is disabled."}})

    def scope(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": {"status": "PERMISSION_DENIED", "message": "insufficient scopes"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(off)) as http:
        with pytest.raises(mail.MailError, match="尚未启用 Google Calendar API"):
            await gcal._calendars(http, {})
    async with httpx.AsyncClient(transport=httpx.MockTransport(scope)) as http:
        with pytest.raises(mail.MailError, match="没给日历权限"):
            await gcal._calendars(http, {})


@pytest.mark.asyncio(loop_scope="session")
async def test_home_brought_is_quiet_archive(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    hub = FakeHub()
    brain, _ = await make_brain(pool, settings, FakeLLM(), hub=hub)
    env = events.Env(pool, sealer, brain.settings, None, None, brain.loop, lambda: TODAY)
    async with pool.acquire() as c:
        await events.ingest(c, sealer, source="nijika-home", kind="brought", actor="key:nijika-home-out", external_id="2026-11-08",
                            payload={"date": "2026-11-08", "text": "我翻到你三年前写过同一个困惑"})
        await events.ingest(c, sealer, source="nijika-home", kind="brought", actor="key:nijika-home-out", external_id="again",
                            payload={"date": "2026-11-08", "text": "同一天又来一样"})
    await events.route_pending(env)
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM butler_items") == 0
        rows = await c.fetch("SELECT status, routed_to, urgency FROM events WHERE source='nijika-home' ORDER BY id")
    assert rows[0]["status"] == "routed" and rows[0]["routed_to"] == "brought:2026-11-08" and rows[0]["urgency"] == "quiet"
    assert rows[1]["status"] == "routed" and rows[1]["routed_to"].startswith("brought:2026-11-08:") and rows[1]["urgency"] == "quiet"
    assert hub.posts("/v1/tell") == []
