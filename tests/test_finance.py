"""钱：流水身份（指纹、eBay 单号、邮箱收据和账单的疑似重复）和财务汇总的时间口径。"""

from __future__ import annotations

import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path or sys.path[0] != str(_ROOT):
    sys.path.insert(0, str(_ROOT))

from datetime import date

import pytest

from hakoniwa import domains, finance
from hakoniwa import card_actions as actions
from hakoniwa.seal import Sealer

TODAY = date(2026, 11, 7)


def _sealer(settings) -> Sealer:
    return Sealer(settings.seal_key.get_secret_value())


async def _add_charge(c, merchant: str, amount: int, on: str, currency: str = "JPY", kind: str = "one_time", mid: str = "m1") -> None:
    await c.execute("INSERT INTO settings(key, value, updated_by) VALUES ('finance.mail_since', '2026-11-01', 'test') ON CONFLICT (key) DO NOTHING")
    await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', 'tok', 's', 'owner') ON CONFLICT DO NOTHING")
    await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, body, status) VALUES ($1, 'me@example.com', now(), 'x.com', '', '', 'done') ON CONFLICT DO NOTHING", mid)
    await c.execute(
        """INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, next_renewal, note)
           VALUES ($1, 'me@example.com', $2, '', $3, $4, $5, 'none', $6, NULL, '')""",
        mid, merchant, kind, amount, currency, date.fromisoformat(on))


# ---------- 1. 没有外部单号时的指纹 ----------

def test_fingerprint_counts_repeats_and_uses_time():
    # 同日同额同商家的两笔：指纹不能撞
    _, rows = finance.parse_csv("date,amount,merchant\n2026-11-05,850,セブン\n2026-11-05,850,セブン\n")
    assert len(rows) == 2 and rows[0]["ext_id"] != rows[1]["ext_id"]
    # 来源给了交易时刻（支付宝没单号的行）：时刻算进指纹
    _, ali = finance.parse_csv(
        "交易时间,交易分类,交易对方,商品说明,收/支,金额,交易状态\n"
        "2026-11-04 12:30:00,餐饮美食,美团,午饭,支出,35.50,交易成功\n"
        "2026-11-04 18:30:00,餐饮美食,美团,午饭,支出,35.50,交易成功\n")
    assert ali[0]["ext_id"] != ali[1]["ext_id"]
    # 同一个文件再解析一次，指纹不变
    _, again = finance.parse_csv("date,amount,merchant\n2026-11-05,850,セブン\n2026-11-05,850,セブン\n")
    assert [r["ext_id"] for r in again] == [r["ext_id"] for r in rows]


@pytest.mark.asyncio(loop_scope="session")
async def test_alipay_neutral_not_counted_as_income_or_expense(pool, clean, settings):
    """回归：支付宝「不计收支」含「收」字，不能被当成收入（也不能当成支出）；
    商家或备注里带「收」字的正常收入（含前后空格/制表符的老版账单）仍照常计入个人收入。"""
    alipay_csv = (
        "交易时间,交易分类,交易对方,商品说明,收/支,金额,交易状态,交易订单号\n"
        "2026-11-04 12:30:00,投资理财,余额宝,余额宝-自动转入, 不计收支\t,500.00,交易成功,ALI_NEUTRAL\n"
        "2026-11-04 13:00:00,转账红包,收款人张三,正常收据-收到货款,收入 ,200.00,交易成功,ALI_INCOME\n"
        "2026-11-04 13:30:00,转账红包,朋友李四,收到分摊款,\t收入\t,100.00,交易成功,ALI_INCOME_TAB\n"
        "2026-11-04 14:00:00,餐饮美食,美团,午饭, 支出 ,35.50,交易成功,ALI_EXPENSE\n"
    )
    source, rows = finance.parse_csv(alipay_csv)
    assert source == "alipay"
    by_id = {r["ext_id"]: r for r in rows}
    assert by_id["ALI_NEUTRAL"]["direction"] == "转账"
    assert by_id["ALI_NEUTRAL"]["category"] == "转账"
    assert by_id["ALI_INCOME"]["direction"] == "收入"
    assert by_id["ALI_INCOME"]["category"] == "收入"
    assert by_id["ALI_INCOME_TAB"]["direction"] == "收入"
    assert by_id["ALI_INCOME_TAB"]["category"] == "收入"
    assert by_id["ALI_EXPENSE"]["direction"] == "支出"

    sealer = _sealer(settings)
    async with pool.acquire() as c:
        imp = await finance.import_csv(c, sealer, alipay_csv, "owner:me")
        assert (imp["imported"], imp["skipped"]) == (4, 0)
        dig = await domains.finance_digest(c, sealer, TODAY)
        assert dig["period"]["income"] == {"CNY": 300.0}
        assert dig["period"]["income_by_owner"]["个人"] == {"CNY": 300.0}
        assert dig["period"]["by_book"]["个人收支"]["income"] == {"CNY": 300.0}
        assert dig["period"]["expense"] == {"CNY": 35.5}
        assert dig["period"]["expense_by_owner"]["个人"] == {"CNY": 35.5}
        assert dig["period"]["by_book"]["个人收支"]["expense"] == {"CNY": 35.5}


@pytest.mark.asyncio(loop_scope="session")
async def test_same_day_same_amount_rows_both_imported_once(pool, clean, settings):
    sealer = _sealer(settings)
    two = "date,amount,merchant\n2026-11-05,850,セブン\n2026-11-05,850,セブン\n"
    async with pool.acquire() as c:
        r1 = await finance.import_csv(c, sealer, two, "owner:me")
        assert (r1["imported"], r1["skipped"]) == (2, 0)
        r2 = await finance.import_csv(c, sealer, two, "owner:me")
        assert (r2["imported"], r2["skipped"]) == (0, 2)
        # 后来导出的文件多了一笔一样的：只进新的那笔
        r3 = await finance.import_csv(c, sealer, two + "2026-11-05,850,セブン\n", "owner:me")
        assert (r3["imported"], r3["skipped"]) == (1, 2)
        assert await c.fetchval("SELECT count(*) FROM transactions") == 3


# ---------- 2. eBay ----------

EBAY_HEAD = "Transaction creation date,Type,Order number,Net amount,Transaction currency,Item title"


def test_ebay_prefers_transaction_id():
    # 有 Transaction ID 就用它，不用订单号；eBay 说它是「买家+商品+价格」，同一件的退款可能还是这个号，所以也带上类型
    _, rows = finance.parse_csv(EBAY_HEAD + ",Transaction ID\n"
                                "2026-11-01,Order,12-345,100.00,USD,Card,T1\n2026-11-01,Order,12-345,30.00,USD,Sleeve,T2\n"
                                "2026-11-03,Refund,12-345,-100.00,USD,Card,T1\n")
    ids = [r["ext_id"] for r in rows]
    assert ids[0].startswith("T1:") and ids[1].startswith("T2:") and ids[2].startswith("T1:")
    assert len(set(ids)) == 3


@pytest.mark.asyncio(loop_scope="session")
async def test_ebay_refund_of_same_order_is_its_own_row(pool, clean, settings):
    text = EBAY_HEAD + "\n2026-11-01,Order,12-345,100.00,USD,Card\n2026-11-03,Refund,12-345,-100.00,USD,Card\n"
    _, rows = finance.parse_csv(text)
    assert rows[0]["ext_id"] != rows[1]["ext_id"]
    assert "Order" in rows[0]["ext_id"] and "Refund" in rows[1]["ext_id"]
    async with pool.acquire() as c:
        r1 = await finance.import_csv(c, _sealer(settings), text, "owner:me")
        assert (r1["imported"], r1["skipped"]) == (2, 0)
        r2 = await finance.import_csv(c, _sealer(settings), text, "owner:me")
        assert (r2["imported"], r2["skipped"]) == (0, 2)
        dirs = [r["direction"] for r in await c.fetch("SELECT direction FROM transactions ORDER BY id")]
        assert dirs == ["收入", "支出"]


# ---------- 3. 邮箱收据和账单的疑似重复 ----------

PAYPAY = "取引日,出金金額（円）,入金金額（円）,取引内容,取引先,取引番号\n{rows}"


@pytest.mark.asyncio(loop_scope="session")
async def test_mail_receipt_marked_dup_when_csv_comes_later_or_earlier(pool, clean, settings):
    sealer = _sealer(settings)
    async with pool.acquire() as c:
        # 邮箱先到，账单后导
        await _add_charge(c, "Amazon.co.jp", 4980, "2026-11-03")
        await finance.sync_charges(c, sealer, "mail")
        mail_id = await c.fetchval("SELECT id FROM transactions WHERE source = 'mail'")
        imp = await finance.import_csv(c, sealer, PAYPAY.format(rows="2026/11/04 10:00:00,4980,,支払い,Amazon,PP1\n"), "owner:me")
        csv_id = await c.fetchval("SELECT id FROM transactions WHERE source = 'paypay'")
        assert imp["dups"] == 1
        assert await c.fetchval("SELECT dup_of FROM transactions WHERE id = $1", mail_id) == csv_id
        assert await c.fetchval("SELECT dup_of FROM transactions WHERE id = $1", csv_id) is None

        # 账单先导，邮箱后到
        await finance.import_csv(c, sealer, PAYPAY.format(rows="2026/11/06 09:00:00,1200,,支払い,ローソン,PP2\n"), "owner:me")
        csv2 = await c.fetchval("SELECT id FROM transactions WHERE ext_id = 'PP2'")
        await _add_charge(c, "Lawson", 1200, "2026-11-04", mid="m2")
        out = await finance.sync_charges(c, sealer, "mail")
        assert out["imported"] == 1 and out["dups"] == 1
        assert await c.fetchval("SELECT dup_of FROM transactions WHERE source = 'mail' AND amount = 1200") == csv2

        # 再同步一次不重复标
        assert (await finance.sync_charges(c, sealer, "mail"))["dups"] == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_dup_match_rules_and_one_to_one(pool, clean, settings):
    sealer = _sealer(settings)
    async with pool.acquire() as c:
        await finance.import_csv(c, sealer, PAYPAY.format(rows="2026/11/05 12:00:00,980,,支払い,Apple,PP1\n"), "owner:me")
        # 同额的两封收据只能有一封算重复；差 3 天、币种不同、方向不同的都不算
        await _add_charge(c, "Apple", 980, "2026-11-05", mid="a")
        await _add_charge(c, "Apple", 980, "2026-11-06", mid="b")
        await _add_charge(c, "Apple", 980, "2026-11-09", mid="c")
        await _add_charge(c, "Apple", 980, "2026-11-05", currency="USD", mid="d")
        await _add_charge(c, "Apple", 980, "2026-11-05", kind="refund", mid="e")
        out = await finance.sync_charges(c, sealer, "mail")
        assert out == {"imported": 5, "skipped": 0, "voided": 0, "dups": 1}
        flagged = await c.fetch("SELECT on_date FROM transactions WHERE dup_of IS NOT NULL")
        assert [r["on_date"] for r in flagged] == [date(2026, 11, 5)]  # 日期最近的那封


@pytest.mark.asyncio(loop_scope="session")
async def test_manual_entry_marks_mail_dup_and_not_dup_sticks(pool, clean, settings):
    sealer = _sealer(settings)
    tx = domains.COLLECTIONS["transactions"]
    async with pool.acquire() as c:
        await c.execute("INSERT INTO budgets(category, owner, currency, monthly_limit, created_by) VALUES ('日用', '个人', 'JPY', 10000, 'owner:me')")
        await _add_charge(c, "Amazon.co.jp", 4000, "2026-11-02")
        await finance.sync_charges(c, sealer, "mail")
        mail_id = await c.fetchval("SELECT id FROM transactions WHERE source = 'mail'")
        manual = await domains.create(c, tx, {"on_date": "2026-11-03", "amount": 4000, "category": "日用", "merchant": "亚马逊"}, sealer, "owner:me", "web")

        row = await domains.get(c, tx, mail_id, sealer)
        assert row["dup_of"] == manual["id"] and row["not_dup"] is False  # 集合里露出这个标记
        dig = await domains.finance_digest(c, sealer, TODAY)
        assert dig["period"]["expense"] == {"JPY": 4000.0}  # 只算一次
        assert dig["budgets"][0]["spent"] == 4000.0

        # 需求说明「不是重复」：标记清掉，两笔都算，再导入、再同步也不再标
        row = await domains.update(c, tx, mail_id, {"not_dup": True}, sealer, actor="test")
        assert row["dup_of"] is None and row["not_dup"] is True
        await finance.import_csv(c, sealer, PAYPAY.format(rows="2026/11/02 08:00:00,4000,,支払い,Amazon,PP9\n"), "owner:me")
        await finance.sync_charges(c, sealer, "mail")
        assert await c.fetchval("SELECT dup_of FROM transactions WHERE id = $1", mail_id) is None
        dig = await domains.finance_digest(c, sealer, TODAY)
        assert dig["period"]["expense"] == {"JPY": 12000.0}


# ---------- 4. 时间口径 ----------

def test_finance_range():
    r = domains.finance_range
    assert r(TODAY) == (date(2026, 11, 1), TODAY)
    assert r(TODAY, "this_month") == (date(2026, 11, 1), TODAY)
    assert r(TODAY, "last_month") == (date(2026, 10, 1), date(2026, 10, 31))
    assert r(date(2026, 1, 2), "last_month") == (date(2025, 12, 1), date(2025, 12, 31))
    assert r(TODAY, "2025") == (date(2025, 1, 1), date(2025, 12, 31))
    assert r(TODAY, "2026-02") == (date(2026, 2, 1), date(2026, 2, 28))
    assert r(TODAY, start="2026-10-15", end="2026-11-01") == (date(2026, 10, 15), date(2026, 11, 1))
    assert r(TODAY, start="2026-10-15") == (date(2026, 10, 15), TODAY)
    for bad in ({"period": "上个月"}, {"start": "2026-11-05", "end": "2026-11-01"}, {"end": "2026-11-01"}, {"start": "2026/11/01"}):
        with pytest.raises(domains.Invalid):
            r(TODAY, **bad)


@pytest.mark.asyncio(loop_scope="session")
async def test_budget_uses_calendar_month_and_digest_takes_range(pool, clean, settings):
    sealer = _sealer(settings)
    async with pool.acquire() as c:
        await c.execute("INSERT INTO budgets(category, owner, currency, monthly_limit, created_by) VALUES ('餐饮', '个人', 'JPY', 30000, 'owner:me')")
        await c.execute(
            """INSERT INTO transactions(on_date, direction, amount, currency, category, owner, created_by) VALUES
               ('2026-10-08', '支出', 20000, 'JPY', '餐饮', '个人', 't'),
               ('2026-10-31', '支出', 5000, 'JPY', '餐饮', '个人', 't'),
               ('2026-11-01', '支出', 1000, 'JPY', '餐饮', '个人', 't'),
               ('2026-11-07', '支出', 2000, 'JPY', '餐饮', '个人', 't'),
               ('2026-11-20', '支出', 9000, 'JPY', '餐饮', '个人', 't')""")
        dig = await domains.finance_digest(c, sealer, TODAY)
        # 近 30 天会把 10 月 8 日、10 月 31 日也算进月预算；当月只有 1 日到今天
        assert dig["budgets"][0]["spent"] == 3000.0
        assert dig["budget_period"] == {"start": "2026-11-01", "end": "2026-11-07"}
        assert dig["period"]["start"] == "2026-11-01" and dig["period"]["end"] == "2026-11-07"
        assert dig["period"]["expense"] == {"JPY": 3000.0}

        oct_ = await domains.finance_digest(c, sealer, TODAY, date(2026, 10, 1), date(2026, 10, 31))
        assert oct_["period"]["expense"] == {"JPY": 25000.0}
        assert oct_["budgets"][0]["spent"] == 3000.0  # 预算永远比当月


@pytest.mark.asyncio(loop_scope="session")
async def test_mail_books_start_from_set_day(pool, clean, settings):
    """2026-11-07 用户：邮箱里的老账算不明白，不要算了，从今天开始。设了开始那天，之前的扣费不进流水，之后的照常进。"""
    sealer = _sealer(settings)
    async with pool.acquire() as c:
        await _add_charge(c, "Weverse Shop", 47000, "2026-04-14", mid="old")
        await _add_charge(c, "Apple", 980, "2026-11-07", mid="new")
        await c.execute("INSERT INTO settings(key, value, updated_by) VALUES ($1, '2026-11-07', 'owner:me') ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value", finance.MAIL_SINCE_KEY)
        out = await finance.sync_charges(c, sealer, "mail")
        assert out["imported"] == 1
        assert [r["merchant"] for r in await c.fetch("SELECT merchant FROM transactions WHERE source = 'mail'")] == ["Apple"]


@pytest.mark.asyncio(loop_scope="session")
async def test_sync_charges_refuses_without_mail_since(pool, clean, settings):
    """ACT-404: 若 settings 未配置 finance.mail_since，拒绝盲目全量入库，返回告警且 imported=0。"""
    sealer = _sealer(settings)
    async with pool.acquire() as c:
        await c.execute("DELETE FROM settings WHERE key=$1", finance.MAIL_SINCE_KEY)
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', 'tok', 's', 'owner') ON CONFLICT DO NOTHING")
        await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, body, status) VALUES ('m_nomail', 'me@example.com', now(), 'x.com', '', '', 'done') ON CONFLICT DO NOTHING")
        await c.execute(
            """INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, next_renewal, note)
               VALUES ('m_nomail', 'me@example.com', 'UnconfiguredCorp', '', 'one_time', 1000, 'JPY', 'none', '2026-11-05', NULL, '')"""
        )
        res = await finance.sync_charges(c, sealer, "business-sync")
        assert res["imported"] == 0
        assert "warning" in res
        assert await c.fetchval("SELECT count(*) FROM transactions WHERE source='mail'") == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_sync_charges_voided_removal_and_idempotency(pool, clean, settings):
    """ACT-404: 幂等防重 + 若 charge 后续被 voided_by 标记，同步清理对应的流水记录，零静默漂移。"""
    sealer = _sealer(settings)
    async with pool.acquire() as c:
        await c.execute("INSERT INTO settings(key, value, updated_by) VALUES ($1, '2026-11-07', 'owner:me') ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value", finance.MAIL_SINCE_KEY)
        # 11-06 (老账，不入库)
        await _add_charge(c, "OldStore", 500, "2026-11-06", mid="c_old")
        # 11-07 (当天，入库)
        await _add_charge(c, "ValidStore1", 1200, "2026-11-07", mid="c_v1")
        # 11-08 (次日，入库)
        await _add_charge(c, "ValidStore2", 2400, "2026-11-08", mid="c_v2")

        # 首次同步：仅 11-07 与 11-08 两笔入库
        out1 = await finance.sync_charges(c, sealer, "mail")
        assert out1["imported"] == 2
        assert out1["skipped"] == 0
        assert out1["voided"] == 0
        assert await c.fetchval("SELECT count(*) FROM transactions WHERE source='mail'") == 2

        # 再次同步：幂等去重（imported=0, skipped=2）
        out2 = await finance.sync_charges(c, sealer, "mail")
        assert out2["imported"] == 0
        assert out2["skipped"] == 2
        assert out2["voided"] == 0

        # 后续标记其中一笔为 voided_by <> ''
        await c.execute("UPDATE charges SET voided_by='order_cancel_123' WHERE message_id='c_v2'")

        # 第三次同步：检测到作废扣费，单事务内自动清理对应流水
        out3 = await finance.sync_charges(c, sealer, "mail")
        assert out3["voided"] == 1
        assert await c.fetchval("SELECT count(*) FROM transactions WHERE source='mail'") == 1
        remaining_ext = await c.fetchval("SELECT ext_id FROM transactions WHERE source='mail'")
        v1_id = await c.fetchval("SELECT id FROM charges WHERE message_id='c_v1'")
        assert remaining_ext == f"charge:{v1_id}"

        # 验证作废删除在 row_history 留存 op='delete' 快照（审查红线）
        v2_id = await c.fetchval("SELECT id FROM charges WHERE message_id='c_v2'")
        hist = await c.fetchrow("SELECT tbl, op, actor, before FROM row_history WHERE tbl='transactions' AND before->>'ext_id'=$1", f"charge:{v2_id}")
        assert hist is not None
        assert hist["op"] == "delete"
        assert hist["actor"] == "mail"
        assert hist["before"]["merchant"] == "ValidStore2"


def test_food_paid_with_the_mercari_card_counts_as_personal() -> None:
    """2026-11-15 用户：用煤炉信用卡买的饭和水「算个人花销」。「メルカード」含「カード」、发件人是 mercari，
    原来会被卡牌/フリマ进货规则判成公司经营。"""
    from hakoniwa import finance

    blob = "メルカード ローソン 天然水 来自 no-reply@example.com メルカリ"
    cat = finance.guess_category("ローソン", "天然水")
    assert cat == "餐饮"
    assert finance.money_owner(source="mail", blob=blob, category=cat) == "个人"
    # 进货照旧算公司；明确写了公司的照写
    assert finance.money_owner(source="mail", blob="メルカリ 遊戯王 パック 5枚", category=finance.guess_category("メルカリ", "遊戯王 パック")) == "公司"
    assert finance.money_owner(source="mail", blob=blob, category=cat, explicit="公司") == "公司"


def test_small_supermarkets_vending_and_table_ordering_are_food() -> None:
    """11-14 前后他在まいばすけっと、ダイニー用メルペイ卡买吃的喝的，原来分到「其他」（2026-11-15）。"""
    from hakoniwa import finance

    for merchant in ("まいばすけっと", "ダイニー", "ミニストップ", "自動販売機"):
        assert finance.guess_category(merchant) == "餐饮", merchant
        assert finance.money_owner(source="mail", blob=f"{merchant} メルペイ Mastercard", category="餐饮") == "个人"


def test_drugstores_are_daily_goods_and_ebay_store_fees_are_business() -> None:
    """抽完煤炉邮箱后核对 11-14：ココカラファイン 落到「其他」，eBay Basic Store 店铺订阅被记成个人（2026-11-15）。"""
    from hakoniwa import finance

    assert finance.guess_category("ココカラファイン") == "日用"
    assert finance.money_owner(source="mail", blob="eBay Basic Store 店铺订阅", category="通讯订阅") == "公司"
    assert finance.money_owner(source="mail", blob="eBay 购入 中古カメラ", category="数码") == "个人"   # 在 eBay 上买东西不算


async def _charge2(c, account: str, mid: str, merchant: str, product: str, amount: int, on: str) -> None:
    await c.execute("INSERT INTO settings(key, value, updated_by) VALUES ('finance.mail_since', '2026-11-01', 'test') ON CONFLICT (key) DO NOTHING")
    await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ($1, 'tok', 's', 'owner') ON CONFLICT DO NOTHING", account)
    await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, body, status) VALUES ($1, $2, now(), 'x.com', '', '', 'done')", mid, account)
    await c.execute(
        """INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, next_renewal, note)
           VALUES ($1, $2, $3, $4, 'one_time', $5, 'JPY', 'none', $6, NULL, '')""",
        mid, account, merchant, product, amount, date.fromisoformat(on))


@pytest.mark.asyncio(loop_scope="session")
async def test_mercari_mailbox_charges_book_right(pool, clean, settings):
    """连上煤炉绑定邮箱后核对 11-07 以后的账（2026-11-15）：
    麦当劳 ¥600 在 163 邮箱（店家收据）和煤炉邮箱（メルペイ付款通知）各一封，记了两次；
    用メルカード付的 So-net、ヨドバシ 被记成公司经营；Amazon ¥1 利用承認照会被当成消费。"""
    sealer = _sealer(settings)
    async with pool.acquire() as c:
        await _charge2(c, "a@163.com", "mc1", "McDonald's Japan", "PoteNage DAI", 600, "2026-11-13")
        await _charge2(c, "m@example.com", "mc2", "マクドナルド", "モバイルオーダー（Apple Pay・メルペイ）", 600, "2026-11-13")
        await _charge2(c, "m@example.com", "so1", "Mercari（メルペイ）", "メルカード 利用（So-net）", 8470, "2026-11-08")
        await _charge2(c, "m@example.com", "yd1", "Mercari（メルペイ）", "ヨドバシカメラ パーソナルストア（メルカード）", 282, "2026-11-08")
        await _charge2(c, "m@example.com", "am1", "Amazon", "メルカード 利用承認照会", 1, "2026-11-12")
        await finance.sync_charges(c, sealer, "mail")
        rows = await c.fetch("SELECT merchant, amount, owner, category, dup_of FROM transactions WHERE source='mail'")
    by = {(r["merchant"], int(r["amount"])): r for r in rows}
    assert by[("マクドナルド", 600)]["dup_of"] is not None and by[("McDonald's Japan", 600)]["dup_of"] is None
    assert (by[("Mercari（メルペイ）", 8470)]["owner"], by[("Mercari（メルペイ）", 8470)]["category"]) == ("个人", "通讯订阅")
    assert (by[("Mercari（メルペイ）", 282)]["owner"], by[("Mercari（メルペイ）", 282)]["category"]) == ("个人", "数码")
    assert not any(r["merchant"] == "Amazon" for r in rows)       # ¥1 验证不入账


@pytest.mark.asyncio(loop_scope="session")
async def test_card_authorization_and_monthly_bill_are_not_extra_spending(pool, clean, settings):
    """补煤炉邮箱 11-07 之前的账（2026-11-15）：煤炉卡一笔消费有授权、确定两封信（取引番号相同，10-17 株式会社ソーダ
    ¥44,800 / ¥42,300）；あと払い 月结 ¥788,860 是把当月消费合起来扣，不是新消费；补账只补这一个邮箱。"""
    sealer = _sealer(settings)
    async with pool.acquire() as c:
        await _charge2(c, "m@example.com", "auth1", "株式会社ソ－ダ（メルカード）", "メルカード利用", 44800, "2026-10-17")
        await _charge2(c, "m@example.com", "fin1", "カブシキカイシャソーダ", "メルカード決済", 42300, "2026-10-17")
        await c.execute("UPDATE mail_messages SET received_at = now() - interval '1 hour' WHERE id='auth1'")
        await c.execute("UPDATE charges SET order_ref='016116242145' WHERE message_id IN ('auth1','fin1')")
        await _charge2(c, "m@example.com", "bill1", "Mercari（メルペイ）", "9月あと払い利用分", 788860, "2026-10-02")
        await _charge2(c, "m@example.com", "ok1", "まいばすけっと", "店舗決済", 947, "2026-08-20")
        await _charge2(c, "other@example.com", "old1", "Netflix", "", 1490, "2026-09-01")
        out = await finance.sync_charges(c, sealer, "owner:test", since=date(2026, 8, 1), account="m@example.com")
        rows = {int(r["amount"]): r for r in await c.fetch("SELECT amount, merchant FROM transactions WHERE source='mail'")}
    assert sorted(rows) == [947, 42300], (out, rows)       # 只留确定金额那笔；月结不算；别的邮箱的旧账没被带进来


def test_mercari_mailbox_backfill_categories() -> None:
    """补煤炉邮箱 11-07 之前的账时核对出来的分错（2026-11-15）：「ana」在 Panasonic 里误中交通；写着 Apple Pay 的 Trip.com、
    RocketNow 外卖成了通讯订阅；商户只写「Mercari（メルペイ）」的焼肉店、肯德基掉进日用；英文的 YAMATO TRANSPORT 运费没认出。"""
    from hakoniwa import finance as F

    cases = {
        ("Mercari（メルペイ）", "Panasonic ACアダプター RC1-80"): ("数码", "个人"),
        ("AP_Trip.com", "Apple Pay 经メルペイ（Mastercard虚拟卡）"): ("娱乐", "个人"),
        ("Mercari（メルペイ）", "ROCKETNOW JPN 消费（Apple Pay）"): ("餐饮", "个人"),
        ("Mercari（メルペイ）", "溝口焼肉 にく野郎 店内消费（Mastercard）"): ("餐饮", "个人"),
        # 运费算个人（用户 11-15 逐类定账本时定的，同日「做成规则」）
        ("Mercari（メルペイ）", "Mastercard（YAMATO TRANSPORT CO.）"): ("其他", "个人"),
        ("Apple", "Apple Pay 消费（APPLE COM BILL，经 Mercari）"): ("通讯订阅", "个人"),
        ("Mercari（メルペイ）", "ポケカ Pokemon GO スペシャルセット"): ("公司经营", "公司"),
        ("Mercari（メルペイ）", "店舗：アス（Mastercard 决済）"): ("其他", "个人"),
        ("カブシキカイシャソーダ", "メルカード決済"): ("公司经营", "公司"),
        ("ポケモンセンターオンライン", "メルカード 消费"): ("公司经营", "公司"),    # 用户 11-15：宝可梦中心那笔是进货
        ("Restaurant Paul", "lunch"): ("其他", "个人"),          # 「au」不再在 restaurant 里误中通讯订阅
    }
    for (m, i), want in cases.items():
        cat = F.guess_category(m, i)
        assert (cat, F.money_owner(source="mail", blob=f"{m} {i}", category=cat)) == want, (m, i, cat)


def test_other_mailbox_spellings_are_recognized() -> None:
    """核对其他邮箱旧账（2026-11-15）：全角字母、片假名之间的各种横线、ソーダ 的另一种写法原来都认不出。"""
    from hakoniwa import finance as F

    cases = {
        ("ＪＲ東日本グループ", ""): ("交通", "个人"),
        ("Ｙａｈｏｏ！フリマ", ""): ("公司经营", "公司"),
        ("メルペイ", "ロ―ソン　Ｈナカノシンバ"): ("餐饮", "个人"),
        ("メルペイ", "とんこつラ－メン　博多風"): ("餐饮", "个人"),
        ("カブシキガイシヤソ-ダ", ""): ("公司经营", "公司"),
        ("オクトパスエナジ－", ""): ("住房", "个人"),
        ("XPRICE", "ネット決済"): ("数码", "个人"),
        ("Jetstar", "JETSTAR JAPAN"): ("交通", "个人"),
        ("SNKRDUNK", "天下独歩の大義賊及宝可梦卡牌等"): ("公司经营", "公司"),
        ("メルペイ", "鳥貴族　秋葉原昭和通り店"): ("餐饮", "个人"),
        ("暮らしのうつわ　花田", "メルカード消费"): ("日用", "个人"),
        ("メルペイ", "SUN MOON LAKE ROPEWAY メルカード決済"): ("娱乐", "个人"),
        ("Anker", "USB 充電器"): ("数码", "个人"),
        ("メルペイ", "アップルジャパン メルカード決済"): ("通讯订阅", "个人"),   # 入账时一次性 ¥30,000 以上再改成数码
    }
    for (m, i), want in cases.items():
        cat = F.guess_category(m, i)
        assert (cat, F.money_owner(source="mail", blob=f"{m} {i}", category=cat)) == want, (m, i, cat)


@pytest.mark.asyncio(loop_scope="session")
async def test_other_mailbox_bills_notices_and_devices(pool, clean, settings):
    """iCloud 邮箱里メルペイ月结写成「5月分利用請求清算」「10月分账单还款」「1月分后付账单还款」，Paidy「后付账单还款」；
    同一邮箱里 Mac Studio 的收据和「Apple Pay決済」通知各一封；APPLE.COM/JP ¥159,800 落到「通讯订阅」（2026-11-15）。"""
    sealer = _sealer(settings)
    async with pool.acquire() as c:
        for i, (merchant, product, amt) in enumerate([("メルペイ", "5月分利用請求清算", 1059151), ("メルペイ", "10月分账单还款", 1028085),
                                                       ("メルペイ", "1月分后付账单还款", 310866), ("Paidy", "Paidy后付账单还款", 5605)]):
            await _charge2(c, "i@example.com", f"bill{i}", merchant, product, amt, "2026-06-04")
        await _charge2(c, "i@example.com", "mac1", "Apple", "Mac Studio", 608800, "2026-06-05")
        await _charge2(c, "i@example.com", "mac2", "Apple", "Apple Pay決済（クレジット）", 608800, "2026-06-05")
        await _charge2(c, "i@example.com", "dev1", "Apple", "APPLE.COM/JP", 159800, "2026-06-10")
        await finance.sync_charges(c, sealer, "owner:test", since=date(2026, 1, 1), account="i@example.com")
        rows = await c.fetch("SELECT amount, category, dup_of FROM transactions WHERE source='mail' ORDER BY amount")
    by = {(int(r["amount"]), r["dup_of"] is not None): r["category"] for r in rows}
    assert not any(int(r["amount"]) in (1059151, 1028085, 310866, 5605) for r in rows)      # 月结都不算消费
    assert sorted(k for k in by if k[0] == 608800) == [(608800, False), (608800, True)]     # Mac Studio 只算一笔
    assert by[(159800, False)] == "数码"


@pytest.mark.asyncio(loop_scope="session")
async def test_kpop_shop_purchases_book_as_proxy_buying(pool, clean, settings):
    """用户 11-15：Weverse、UNIVERSAL MUSIC、タワーレコード、mu-mo、BABYMONSTER 买的都是给人代购——记转账，不算个人消费；
    店家收据和メルペイ通知是同一笔时只算一次。"""
    sealer = _sealer(settings)
    async with pool.acquire() as c:
        await _charge2(c, "w@example.com", "bm1", "BABYMONSTER ONLINE SHOP", "BABYMONSTER周边商品", 707380, "2026-08-28")
        await _charge2(c, "h@example.com", "bm2", "BABYMONSTER ONLINE S", "店铺消费（メルカード）", 707380, "2026-08-29")
        await _charge2(c, "i@example.com", "wv1", "メルペイ", "ｗｅｖｅｒｓｅ　ｓｈｏｐ メルカード決済", 47000, "2026-03-27")
        await _charge2(c, "i@example.com", "food", "メルペイ", "まいばすけっと 店舗決済", 300, "2026-03-27")
        for a in ("w@example.com", "h@example.com", "i@example.com"):
            await finance.sync_charges(c, sealer, "owner:test", since=date(2026, 1, 1), account=a)
        rows = await c.fetch("SELECT amount, direction, category, owner, dup_of, book FROM transactions WHERE source='mail' ORDER BY id")
    kpop = [r for r in rows if int(r["amount"]) in (707380, 47000)]
    assert all(r["direction"] == "转账" and r["category"] == "转账" for r in kpop)
    # 四本账：进代购账（回归：分账先于代购店规则跑，代购被记进个人收支）
    assert all(r["book"] == "代购" for r in kpop)
    assert next(r for r in rows if int(r["amount"]) == 300)["book"] == "个人收支"
    assert sum(1 for r in kpop if int(r["amount"]) == 707380 and r["dup_of"] is None) == 1    # 收据和通知只算一次
    assert next(r for r in rows if int(r["amount"]) == 300)["direction"] == "支出"


@pytest.mark.asyncio(loop_scope="session")
async def test_payment_processor_receipt_is_not_a_second_purchase(pool, clean, settings):
    """2026-11-15：Weverse 的「お支払いが完了しました」发到下单的邮箱，KOMOJU 的「Weverse Shop JAPAN へのお支払い」
    几秒后发到付款时填的示例大学邮箱，两封信里都没写付款渠道，同一笔钱记了两次（25 笔 ¥1,178,300）。
    同一天有好几笔同额的单子，KOMOJU 只给其中一部分发回执；只有代收方单独发来、没有店家那封的照常记。"""
    sealer = _sealer(settings)
    async with pool.acquire() as c:
        for i in range(3):
            await _charge2(c, "cy@example.com", f"wv{i}", "Weverse Shop", "3形態セット×5", 47000, "2026-04-14")
            await c.execute("UPDATE mail_messages SET sender_domain='weverse.io', received_at=now() - make_interval(mins => $2) WHERE id=$1", f"wv{i}", 10 * i)
        for i in range(2):
            await _charge2(c, "w@example.com", f"km{i}", "Weverse Shop JAPAN", "商品购买", 47000, "2026-04-14")
            await c.execute("UPDATE mail_messages SET sender_domain='komoju.com', received_at=now() - make_interval(mins => $2, secs => 6) WHERE id=$1", f"km{i}", 10 * i)
        await _charge2(c, "w@example.com", "sq1", "筒小屋", "商品购买", 20800, "2025-12-19")
        await c.execute("UPDATE mail_messages SET sender_domain='messaging.squareup.com' WHERE id='sq1'")
        for a in ("cy@example.com", "w@example.com"):
            await finance.sync_charges(c, sealer, "owner:test", since=date(2025, 1, 1), account=a)
        rows = await c.fetch(
            """SELECT t.amount, t.dup_of, c.message_id, k.message_id AS keep_mid FROM transactions t
               JOIN charges c ON t.ext_id = 'charge:' || c.id::text
               LEFT JOIN transactions kt ON kt.id = t.dup_of LEFT JOIN charges k ON kt.ext_id = 'charge:' || k.id::text
               WHERE t.source='mail'""")
    by = {r["message_id"]: r for r in rows}
    assert sorted(m for m in by if by[m]["dup_of"] is None and by[m]["amount"] == 47000) == ["wv0", "wv1", "wv2"]
    assert (by["km0"]["keep_mid"], by["km1"]["keep_mid"]) == ("wv0", "wv1")       # 配收信时间最近的那封
    assert by["sq1"]["dup_of"] is None                                              # 只有代收方回执的照常记
