"""四本账：每笔流水归个人收支、代购、合伙卡牌、自营生意之一（迁移 089）。

用户 2026-11-15：「我现在有好几本账 一本是个人收入与个人支出 还有一本是给人代购 还有一本是我和我的合伙人做生意
也就是煤炉平台上面的游戏王卡片 … 还有一本就是我自己在国内进货 卖一些二次元周边 还有一些其他东西往煤炉上卖」。
同日答：宝可梦卡「也算合伙」；Apple Watch Ultra 4「已经给他退货了」；代购「拿不准就问我」。
回归：原来只有个人 / 公司两轨——代购垫的钱只能记成转账躲开个人支出；退了货的 ¥145,800 还算在本月个人支出里；
自营的周边进货被当成合伙的买卡成本、只扣一半。
"""

from __future__ import annotations

import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path or sys.path[0] != str(_ROOT):
    sys.path.insert(0, str(_ROOT))

from datetime import date

import pytest

from hakoniwa import cellar, domains, finance, observatory, shop
from hakoniwa.seal import Sealer

DAY = date(2026, 11, 15)


def _sealer(settings) -> Sealer:
    return Sealer(settings.seal_key.get_secret_value())


def test_money_book_sorts_cards_goods_daigou_and_says_when_unsure():
    assert finance.money_book(owner="公司", blob="メルカリ仕入：遊戯王 パワー・オブ・ザ・デュエリスト") == ("合伙卡牌", "rule")
    # 宝可梦卡也算合伙（用户 11-15）
    assert finance.money_book(owner="公司", blob="Yahoo! ポケモンカード チルタリスCHR 2枚") == ("合伙卡牌", "rule")
    assert finance.money_book(owner="公司", blob="Mercari 艦これ アクリルスタンド 朧") == ("自营生意", "rule")
    # 「中国限定 … コレクションカード」是周边，不是卡牌
    assert finance.money_book(owner="公司", blob="ゼンゼロ 中国限定 コレクションカード") == ("自营生意", "rule")
    # 备注里说了代购，不管原来记成个人还是公司
    assert finance.money_book(owner="个人", blob="BABYMONSTER 给人代购") == ("代购", "rule")
    assert finance.money_book(owner="个人", blob="まいばすけっと") == ("个人收支", "rule")
    # 生意的钱看不出是卡还是周边：先放合伙，标成拿不准
    assert finance.money_book(owner="公司", blob="Mercari（メルペイ） メルカード決済") == ("合伙卡牌", "guess")
    # 煤炉成交跟着 shop_orders 的归属走
    assert finance.money_book(owner="公司", blob="メルカリ：x", membership="own") == ("自营生意", "rule")
    assert finance.title_kind("ぬいぐるみ ポケモン") == "goods"


def test_user_rules_for_soda_ebay_and_postage():
    """用户 11-15 逐类定了拿不准的 49 笔后说「做成规则」：ソーダ、eBay 进合伙，运费进个人。
    回归：这三类原来每来一笔都落进「拿不准」，运费还被算成生意成本。"""
    def book(merchant, item="", owner=None, direction="支出", source="mail"):
        cat = finance.guess_category(merchant, item)
        blob = f"{merchant} {item}"
        owner = owner or finance.money_owner(source=source, blob=blob, category=cat, direction=direction)
        return cat, finance.money_book(owner=owner, direction=direction, category=cat, blob=blob, source=source)

    # ソーダ 两种写法、经メルペイ付的也认收款方
    assert book("カブシキガイシヤソ-ダ", "メルカード決済")[1] == ("合伙卡牌", "rule")
    assert book("メルペイ", "カブシキガイシヤソ-ダ メルカード決済")[1] == ("合伙卡牌", "rule")
    assert book("eBay", "Basic Store 店铺订阅")[1] == ("合伙卡牌", "rule")
    # 在 eBay 上自己买东西：本来就算个人，不跟着变
    assert finance.money_book(owner="个人", blob="eBay 购入 中古カメラ") == ("个人收支", "rule")
    # 运费：个人收支，分类「其他」；商户是付款渠道时看收款方；备注里写了「送料」也一样
    assert book("YAMATO TRANSPORT CO.", "Mastercard決済") == ("其他", ("个人收支", "rule"))
    assert book("Mercari（メルペイ）", "Mastercard（YAMATO TRANSPORT CO.）") == ("其他", ("个人收支", "rule"))
    assert book("メルペイ", "日本郵便（Mastercard決済）") == ("其他", ("个人收支", "rule"))
    assert book("佐川急便", "コード決済") == ("其他", ("个人收支", "rule"))
    assert finance.money_book(owner="公司", blob="日本郵便 送料") == ("个人收支", "rule")
    # 不算运费的：代收货款的支付公司、商品名里的「ヤマト」、煤炉成交、在 Yahoo!フリマ 上买的
    assert finance.money_book(owner="公司", blob="ヤマトフィナンシャル メルカード決済") == ("合伙卡牌", "guess")
    assert finance.money_book(owner="公司", blob="Mercari 宇宙戦艦ヤマト フィギュア") == ("自营生意", "rule")
    assert finance.money_book(owner="公司", direction="收入", source="mercari_system",
                              blob="メルカリ：ゆうパケット発送 遊戯王 3枚") == ("合伙卡牌", "rule")
    assert finance.money_book(owner="公司", blob="Yahoo!フリマ ゆうパケット") == ("合伙卡牌", "guess")


@pytest.mark.asyncio(loop_scope="session")
async def test_owner_and_book_stay_consistent_for_old_writers(pool, clean):
    async with pool.acquire() as c:
        # 老写法只给 owner：账本跟着走，等细分
        tid = await c.fetchval(
            """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, created_by)
               VALUES ('2026-11-10', '支出', 1200, 'JPY', '公司经营', 'メルカリ仕入：ポケカ', '公司', 't') RETURNING id""")
        r = await c.fetchrow("SELECT owner, book, book_by FROM transactions WHERE id = $1", tid)
        assert (r["owner"], r["book"], r["book_by"]) == ("公司", "合伙卡牌", "pending")
        # 只改 owner：账本拉回个人
        await c.execute("UPDATE transactions SET owner = '个人' WHERE id = $1", tid)
        assert await c.fetchval("SELECT book FROM transactions WHERE id = $1", tid) == "个人收支"
        # 改账本：owner 跟着账本
        await c.execute("UPDATE transactions SET book = '自营生意', book_by = 'manual' WHERE id = $1", tid)
        assert await c.fetchval("SELECT owner FROM transactions WHERE id = $1", tid) == "公司"
        await c.execute("UPDATE transactions SET book = '代购' WHERE id = $1", tid)
        assert await c.fetchval("SELECT owner FROM transactions WHERE id = $1", tid) == "个人"


@pytest.mark.asyncio(loop_scope="session")
async def test_create_and_update_through_the_collection(pool, clean, settings):
    sealer = _sealer(settings)
    col = domains.COLLECTIONS["transactions"]
    async with pool.acquire() as c:
        # 虹夏照用户的话写了账本：明确定的，owner 跟着
        a = await domains.create(c, col, {"on_date": "2026-11-15", "amount": 30000, "merchant": "BOOTH", "book": "代购",
                                          "note": "替朋友买的"}, sealer, "t", "butler")
        assert (a["book"], a["owner"]) == ("代购", "个人")
        assert await c.fetchval("SELECT book_by FROM transactions WHERE id = $1", a["id"]) == "manual"
        # 没写账本：按归属、商家和备注分
        b = await domains.create(c, col, {"on_date": "2026-11-15", "amount": 4499, "merchant": "Mercari", "owner": "公司",
                                          "category": "公司经营", "note": "艦これ アクリルスタンド"}, sealer, "t", "butler")
        assert (b["book"], b["owner"]) == ("自营生意", "公司")
        # 网页上只改了归属：重新细分
        b2 = await domains.update(c, col, b["id"], {"owner": "个人"}, sealer, actor="t")
        assert b2["book"] == "个人收支"
        # 改账本：以后自动分账不再动它
        b3 = await domains.update(c, col, b["id"], {"book": "合伙卡牌"}, sealer, actor="t")
        assert (b3["book"], b3["owner"]) == ("合伙卡牌", "公司")
        await finance.reconcile_books(c, sealer, all_rows=True)
        assert await c.fetchval("SELECT book FROM transactions WHERE id = $1", b["id"]) == "合伙卡牌"


async def _tx(c, on: str, direction: str, amount: int, merchant: str, book: str, *, category: str = "其他",
              void: str = "", source: str = "web", by: str = "manual") -> int:
    return await c.fetchval(
        """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, book, book_by, void_reason,
                                    created_by, source)
           VALUES ($1, $2, $3, 'JPY', $4, $5, $6, $7, $8, 't', $9) RETURNING id""",
        date.fromisoformat(on), direction, amount, category, merchant, book, by, void, source)


@pytest.mark.asyncio(loop_scope="session")
async def test_personal_spend_leaves_out_daigou_and_returned_items(pool, clean, settings):
    sealer = _sealer(settings)
    async with pool.acquire() as c:
        await _tx(c, "2026-11-07", "支出", 145800, "Apple", "个人收支", category="数码", void="已退货（用户 11-15）")
        await _tx(c, "2026-11-11", "支出", 56000, "メルカリ購入：Apple Watch Ultra2", "个人收支", category="数码")
        await _tx(c, "2026-11-12", "支出", 600, "McDonald's", "个人收支", category="餐饮")
        await _tx(c, "2026-11-13", "支出", 30000, "BOOTH", "代购")
        await _tx(c, "2026-11-14", "收入", 10000, "朋友还的", "代购")
        await _tx(c, "2026-11-14", "支出", 1200, "メルカリ仕入：ポケカ", "合伙卡牌", category="公司经营")
        pf = await observatory._build_personal_finance(c, sealer, DAY, owner="个人", quote=None)
        assert pf["month_spent_by_currency"] == {"JPY": 56600.0}
        dg = await observatory._build_daigou_book(c, DAY)
        assert dg["outstanding_by_currency"] == {"JPY": 20000.0}
        assert dg["paid_by_currency"] == {"JPY": 30000.0} and dg["back_by_currency"] == {"JPY": 10000.0}
        fin = await domains.finance_digest(c, sealer, DAY)
        assert fin["period"]["expense_by_owner"]["个人"] == {"JPY": 56600.0}
        assert fin["period"]["by_book"]["代购"]["out"] == {"JPY": 30000.0}
        assert fin["books"]["daigou"]["JPY"]["outstanding"] == 20000.0 and fin["books"]["not_counted_count"] == 1
        assert [x["merchant"] for x in fin["books_detail"]["not_counted"]] == ["Apple"]
        # 虹夏拿到超长结果只看得到头尾：合计在前，长清单在后
        keys = list(fin)
        assert keys[:4] == ["subscriptions", "period", "books", "shop"] and keys[-2:] == ["escrow", "recent"]
        assert next(iter(fin["period"])) == "start" and list(fin["period"])[2] == "by_book"
        # 明细弹窗：代购单看，只有代购；个人账里退货那笔写明不计入、不进合计
        sheet = await cellar.get_cellar_sheet(c, sealer, kind="book_daigou", ident="")
        assert {i["title"] for i in sheet["items"]} == {"BOOTH", "朋友还的"}
        personal = await cellar.get_cellar_sheet(c, sealer, kind="personal_finance", ident="")
        assert "¥56,600" in personal["summary"] or "56,600" in personal["summary"]
        assert any("不计入：已退货" in i["subtitle"] for i in personal["items"])


@pytest.mark.asyncio(loop_scope="session")
async def test_own_purchases_come_off_my_own_profit_not_the_shared_half(pool, clean):
    async with pool.acquire() as c:
        await shop.sync_orders(c, [
            {"ext_id": "mrm:item:m1", "marketplace": "メルカリ", "item_id": "m1", "title": "遊戯王 カード", "sold_on": "2026-11-10",
             "gross_jpy": 5000, "net_jpy": 4000, "cost_fen": None, "membership": "review", "kind": "card"},
            {"ext_id": "mrm:item:m2", "marketplace": "メルカリ", "item_id": "m2", "title": "アクスタ", "sold_on": "2026-11-10",
             "gross_jpy": 7000, "net_jpy": 6000, "cost_fen": None, "membership": "review", "kind": "goods"},
        ])
        await _tx(c, "2026-11-11", "支出", 1000, "メルカリ仕入：ポケカ", "合伙卡牌", category="公司经营")
        await _tx(c, "2026-11-11", "支出", 1500, "Mercari 艦これ アクリルスタンド", "自营生意", category="公司经营")
        # 合伙那边一笔买了又退的：邮箱来的退款抵掉
        await _tx(c, "2026-11-12", "支出", 17777, "ポケモンカード デッキセット", "合伙卡牌", category="公司经营", source="mail")
        await _tx(c, "2026-11-13", "收入", 17777, "ポケモンカード デッキセット 退款", "合伙卡牌", category="收入", source="mail")
        d = await shop.digest(c, date(2026, 11, 1), DAY, auto_sync_mail=False)
    mine = d["mine"]
    assert mine["own"]["purchases_jpy"] == 1500 and mine["own"]["profit_jpy"] == 6000 - 1500
    assert mine["shared_half"]["purchases_jpy"] == 500 and mine["shared_half"]["profit_jpy"] == (4000 - 1000) // 2


@pytest.mark.asyncio(loop_scope="session")
async def test_sales_follow_shop_membership_and_manual_membership_survives_sync(pool, clean):
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, ext_id, created_by, source)
               VALUES ('2026-11-10', '收入', 2000, 'JPY', '收入', 'メルカリ：x', '公司', 'mrm:item:m5', 'mercari-sync', 'mercari_system')""")
        row = {"ext_id": "mrm:item:m5", "marketplace": "メルカリ", "item_id": "m5", "title": "あや様 専用", "sold_on": "2026-11-10",
               "gross_jpy": 2500, "net_jpy": 2000, "cost_fen": None, "membership": "review", "kind": ""}
        res = await shop.sync_orders(c, [row])
        assert res["books"]["checked"] == 1
        assert await c.fetchval("SELECT membership FROM shop_orders WHERE ext_id = 'mrm:item:m5'") == "review"
        r = await c.fetchrow("SELECT book, book_by FROM transactions WHERE ext_id = 'mrm:item:m5'")
        assert (r["book"], r["book_by"]) == ("合伙卡牌", "guess")
        # 预期了这单是自己的：同步不再改回去，流水跟着进自营
        await c.execute("UPDATE shop_orders SET membership = 'own', membership_by = 'manual' WHERE ext_id = 'mrm:item:m5'")
        await shop.sync_orders(c, [row | {"net_jpy": 2100}])
        o = await c.fetchrow("SELECT membership, membership_by, net_jpy FROM shop_orders WHERE ext_id = 'mrm:item:m5'")
        assert (o["membership"], o["membership_by"], int(o["net_jpy"])) == ("own", "manual", 2100)
        assert await c.fetchval("SELECT book FROM transactions WHERE ext_id = 'mrm:item:m5'") == "自营生意"
    # 补货系统没给类别、标题一看就是卡：算共同
    assert shop.resolve_membership("review", "", "遊戯王 調和ノ天救竜 プリズマ") == ("shared", "rule")


@pytest.mark.asyncio(loop_scope="session")
async def test_refund_for_a_returned_purchase_is_not_income(pool, clean, settings):
    async with pool.acquire() as c:
        paid = await _tx(c, "2026-11-07", "支出", 145800, "Apple", "个人收支", category="数码", void="已退货（用户 11-15）")
        refund = await _tx(c, "2026-11-20", "收入", 145800, "Apple", "个人收支", category="收入", source="mail")
        assert await finance.link_refunds_to_returns(c) == 1
        assert await c.fetchval("SELECT void_reason FROM transactions WHERE id = $1", refund) == f"退货的退款（#{paid}），不另算收入"
        assert await finance.link_refunds_to_returns(c) == 0


def test_economy_page_has_the_four_books():
    view = (_ROOT / "hakoniwa" / "static" / "space" / "observatory-view.js").read_text(encoding="utf-8")
    assert "personal: '个人收支'" in view and "daigou: '代购'" in view
    assert "partner: '合伙卡牌'" in view and "own: '自营生意'" in view
    shell = (_ROOT / "hakoniwa" / "static" / "space" / "space-shell.js").read_text(encoding="utf-8")
    assert "if (track === 'company' || track === '公司' || track === 'mercari'" in shell


@pytest.mark.asyncio(loop_scope="session")
async def test_automatic_book_sorting_does_not_look_like_a_human_edit(pool, clean, settings):
    """mail.py 撤单时靠 updated_at 判断流水有没有被人改过；自动分账要是改了它，撤单就会多记一笔退款而不是撤掉原单。"""
    async with pool.acquire() as c:
        tid = await c.fetchval(
            """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, created_by, source,
                                        created_at, updated_at)
               VALUES ('2026-11-10', '支出', 4499, 'JPY', '公司经营', 'Mercari 艦これ アクリルスタンド', '公司', 't', 'mail',
                       now() - interval '1 hour', now() - interval '1 hour') RETURNING id""")
        before = await c.fetchval("SELECT updated_at FROM transactions WHERE id = $1", tid)
        await finance.reconcile_books(c, _sealer(settings))
        r = await c.fetchrow("SELECT book, updated_at FROM transactions WHERE id = $1", tid)
    assert r["book"] == "自营生意" and r["updated_at"] == before


def test_each_business_book_only_reports_its_own_gaps():
    summary = {"mine": {"shared_half": {"cost_missing": 97}, "own": {"cost_missing": 4}, "unassigned": {"orders": 6}},
               "guess_spend": 5, "net_missing": 12, "yahoo_pending": {"orders": 6}}
    own = observatory._book_gaps(summary, "own")
    assert own == ["4 笔没登记进货成本，先按 0 算，补上以后利润会变少"]
    shared = "；".join(observatory._book_gaps(summary, "shared"))
    assert "97 笔没登记" in shared and "6 笔卖出的看不出" in shared and "5 笔支出拿不准" in shared


def test_yahoo_auction_yugioh_card_classifies_to_partner_book():
    """Yahoo!拍卖 上的游戏王/卡盒高罕卡自动判入「合伙卡牌」（ref 回归）；非卡牌普通购买仍留在个人账。"""
    note = "パワー・オブ・ザ・デュエリスト アルティメット レリーフ 3枚 · 商品ID z724722374"
    assert finance.money_owner(source="Yahoo!拍卖", blob=note) == "公司"
    assert finance.money_book(source="Yahoo!拍卖", blob=note, owner="公司", category="其他") == ("合伙卡牌", "rule")

    vals = {"amount": 12000, "merchant": "Yahoo!拍卖", "note": note}
    finance.book_fields(vals, {"merchant": "Yahoo!拍卖", "note": note})
    assert vals["owner"] == "公司"
    assert vals["book"] == "合伙卡牌"
    assert vals["category"] == "公司经营"

    assert finance.money_owner(source="Yahoo!拍卖", blob="ソニー ワイヤレスヘッドホン") == "个人"


@pytest.mark.asyncio(loop_scope="session")
async def test_cellar_finance_sheets_and_edit_contracts(pool, clean, settings):
    """经济页钻取抽屉应按本期/账本隔离返回明细与可编辑原件，改账本后缓存会失效并即时重算。"""
    from datetime import timedelta
    from hakoniwa import cellar, domains, server

    sealer = _sealer(settings)
    today_d = finance.tokyo_today()
    last_month_d = today_d.replace(day=1) - timedelta(days=2)

    async with pool.acquire() as c:
        c_col = domains.COLLECTIONS["transactions"]
        p_cur = await domains.create(
            c, c_col,
            {"on_date": today_d.isoformat(), "direction": "支出", "amount": 1800, "currency": "JPY",
             "category": "餐饮", "merchant": "松屋", "book": "个人收支", "note": "午饭"},
            sealer, "owner", "web",
        )
        await domains.create(
            c, c_col,
            {"on_date": today_d.isoformat(), "direction": "支出", "amount": 9000, "currency": "JPY",
             "category": "餐饮", "merchant": "退货店", "book": "个人收支", "void_reason": "退货"},
            sealer, "owner", "web",
        )
        await domains.create(
            c, c_col,
            {"on_date": last_month_d.isoformat(), "direction": "支出", "amount": 2200, "currency": "JPY",
             "category": "交通", "merchant": "Suica", "book": "个人收支"},
            sealer, "owner", "web",
        )
        await domains.create(
            c, c_col,
            {"on_date": today_d.isoformat(), "direction": "支出", "amount": 12000, "currency": "JPY",
             "merchant": "Yahoo!拍卖", "note": "パワー・オブ・ザ・デュエリスト アルティメット レリーフ 3枚"},
            sealer, "mail", "mail",
        )
        await domains.create(
            c, domains.COLLECTIONS["budgets"],
            {"category": "餐饮", "owner": "个人", "currency": "JPY", "monthly_limit": 30000, "note": "餐饮上限"},
            sealer, "owner", "web",
        )
        await domains.create(
            c, domains.COLLECTIONS["manual_subscriptions"],
            {"service": "Google One", "plan": "2TB", "amount": 1300, "currency": "JPY",
             "period": "month", "owner": "个人", "active": True},
            sealer, "owner", "web",
        )

        m_sheet = await cellar.get_cellar_sheet(c, sealer, kind="personal_finance", ident="month")
        assert m_sheet is not None and m_sheet["sheet_mode"] == "tx_list"
        assert [it["id"] for it in m_sheet["items"]] == [str(p_cur["id"])]
        assert m_sheet["items"][0]["record"]["collection"] == "transactions"
        assert m_sheet["items"][0]["record"]["book"] == "个人收支"

        # 分类在本月有记录时仅看本月；本月无记录时回退历史
        cat_cur = await cellar.get_cellar_sheet(c, sealer, kind="personal_finance", ident="category:餐饮")
        assert [it["id"] for it in cat_cur["items"]] == [str(p_cur["id"])]
        cat_old = await cellar.get_cellar_sheet(c, sealer, kind="personal_finance", ident="category:交通")
        assert len(cat_old["items"]) == 1 and cat_old["items"][0]["title"] == "Suica"

        # 预算与订阅面板均带可编辑原件
        b_sheet = await cellar.get_cellar_sheet(c, sealer, kind="personal_finance", ident="budget")
        assert b_sheet["sheet_mode"] == "budgets"
        assert b_sheet["items"][0]["record"]["collection"] == "budgets"
        assert b_sheet["items"][0]["record"]["monthly_limit"] == 30000.0
        assert "1,800 JPY" in b_sheet["items"][0]["subtitle"]

        s_sheet = await cellar.get_cellar_sheet(c, sealer, kind="personal_finance", ident="subscriptions")
        assert s_sheet["sheet_mode"] == "subscriptions"
        assert s_sheet["items"][0]["record"]["collection"] == "manual_subscriptions"
        assert s_sheet["items"][0]["record"]["service"] == "Google One"

        # 单笔详情与近况列表；把误归类的个人单改成合伙卡牌后隔离立即生效
        tx_sheet = await cellar.get_cellar_sheet(c, sealer, kind="personal_finance", ident=str(p_cur["id"]))
        assert tx_sheet["sheet_mode"] == "tx_edit" and tx_sheet["record"]["id"] == p_cur["id"]

        pf_before = await observatory._build_personal_finance(c, sealer, today_d, owner="个人")
        assert any(it["id"] == str(p_cur["id"]) for it in pf_before["recent_items"])
        pt_before = await observatory._build_business_book(c, today_d, "合伙卡牌", {}, sealer=sealer)
        assert any(it["merchant"] == "Yahoo!拍卖" for it in pt_before["recent_items"])

        moved = await domains.update(
            c, c_col, p_cur["id"], {"book": "合伙卡牌", "category": "公司经营"}, sealer, actor="owner"
        )
        assert moved["book"] == "合伙卡牌" and moved["owner"] == "公司"
        assert await cellar.get_cellar_sheet(c, sealer, kind="personal_finance", ident=str(p_cur["id"])) is None
        pt_after_sheet = await cellar.get_cellar_sheet(c, sealer, kind="book_partner", ident=str(p_cur["id"]))
        assert pt_after_sheet is not None and pt_after_sheet["record"]["book"] == "合伙卡牌"

    # 改了账，观测台的缓存要作废：现在由 domains 层统一广播 resource_changed（streams 里顺手作废缓存），不再按集合在接口里列一份
    from hakoniwa import streams
    before = len(streams._SPACE_RECENT)
    async with pool.acquire() as c:
        await domains.update(c, c_col, p_cur["id"], {"category": "公司经营"}, sealer, actor="owner")
    assert [e["data"] for e in list(streams._SPACE_RECENT)[before:]] == [{"collection": "transactions"}]
