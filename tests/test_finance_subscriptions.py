"""计划阶段 3.2：订阅和扣费并进财务汇总。在用的订阅、未来 30 天要扣的、近 30 天扣过的；以前她读不到扣费明细。"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from hakoniwa import domains
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope="session")
async def test_finance_digest_carries_subscriptions(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date.today()
    async with pool.acquire() as c:
        await domains.create(c, domains.COLLECTIONS["manual_subscriptions"],
                             {"service": "Netflix", "amount": 1490, "currency": "JPY", "period": "month",
                              "next_renewal": (today + timedelta(days=12)).isoformat()}, sealer, "test", "fixture")
        await domains.create(c, domains.COLLECTIONS["manual_subscriptions"],
                             {"service": "年费的云盘", "amount": 12000, "currency": "JPY", "period": "year",
                              "next_renewal": (today + timedelta(days=90)).isoformat()}, sealer, "test", "fixture")
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', $1, '', 'test')",
                        sealer.seal("not-a-token"))
        await c.execute("""INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, sender, sealed_body, status)
                           VALUES ('m1', 'me@example.com', now(), 'spotify.com', $1, $1, $1, 'done')""", sealer.seal("x"))
        await c.execute("""INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, note)
                           VALUES ('m1', 'me@example.com', 'Spotify', 'Premium', 'subscription', 980, 'JPY', 'month', $1, '')""",
                        today - timedelta(days=3))
        out = await domains.finance_digest(c, sealer, today)
    subs = out["subscriptions"]
    assert [s["merchant"] for s in subs["next_30_days"]] == ["Netflix", "Spotify"]            # 90 天后那笔不在 30 天里
    assert subs["next_30_days"][1]["estimated"] is True                                        # Spotify 是按上次扣费推的
    assert subs["next_30_days"][0]["on"] == (today + timedelta(days=12)).isoformat() and subs["next_30_days"][0]["manual"] is True
    assert [c["merchant"] for c in subs["charged_last_30_days"]] == ["Spotify"]
    assert subs["active"] >= 2 and subs["monthly_by_currency"]["JPY"] > 1490
    assert list(out)[0] == "subscriptions"     # 短的放前面：她那边超长结果只留头尾
    # 他手记的订阅带编号（2026-11-16 评测 S2：汇总里没编号，她看出币种记错了也没法直接改，就先问了他）
    assert subs["next_30_days"][0]["id"] == subs["manual"][0]["id"]
    assert [m["service"] for m in subs["manual"]] == ["Netflix", "年费的云盘"] and all(isinstance(m["id"], int) for m in subs["manual"])


@pytest.mark.asyncio(loop_scope="session")
async def test_subscription_lifecycle_rollover_installments_and_mail_links(pool, clean, settings):
    """回归 2026-11-26：
    1) 1A：房租与分期到扣款日自动入当月支出并推进下期，分期扣满最后一期自动停用；
    2) 涨价扣款失败通知不复活已停订服务，免费赠金不混入在订，公司订阅（eBay）不串入个人固定订阅与个人日历；
    3) 3A：预授权先入账，取消通知自动撤回，正式清算更新差额；手动改单为外币自动按汇率折算成日元；
    4) 邮件与账本/固定消费双向关联（mail_message_id + finance_links）。
    """
    from datetime import datetime, timezone
    from decimal import Decimal
    import httpx
    from hakoniwa import calendar_hub, cellar, finance, fx, mail, mailbox

    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date(2026, 11, 27)
    fx_now = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)

    def _fx_feed(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "amount": 1.0,
            "base": "EUR",
            "date": "2026-11-26",
            "rates": {"JPY": "215", "CNY": "10", "TRY": "47.777778", "USD": "1.414474"},
        })

    quote = await fx.latest_quote(now=fx_now, transport=httpx.MockTransport(_fx_feed), force=True)
    async with pool.acquire() as c:
        await c.execute("INSERT INTO settings(key, value, updated_by) VALUES ('finance.mail_since', '2026-11-01', 'test') ON CONFLICT (key) DO UPDATE SET value='2026-11-01'")

        # 房租（固定扣款）+ Paidy 分期（第 36/36 最后一期）+ 已停用的 Apple Google One（1989.99 TRY）
        rent = await mail.save_manual_subscription(c, {
            "service": "房租", "plan": "每月 27 日扣款", "kind": "fixed", "category": "住房", "book": "个人收支",
            "amount": 73440, "currency": "JPY", "period": "month", "next_renewal": "2026-11-27", "mail_billed": False,
        })
        paidy_last = await mail.save_manual_subscription(c, {
            "service": "Paidy 分期", "plan": "36 期分期 · 本期第 36 期", "kind": "installment",
            "installment_current": 36, "installment_total": 36, "category": "数码", "book": "个人收支",
            "amount": 611, "currency": "JPY", "period": "month", "next_renewal": "2026-11-27", "mail_billed": False,
        })
        await mail.save_manual_subscription(c, {
            "service": "Google One", "plan": "5X", "amount": 1989.99, "currency": "TRY", "period": "month",
            "next_renewal": "2026-11-27", "replaces_key": "auto:cy@example.com:apple:TRY:1989.99:month", "active": False,
        })

        # 邮件账号与四封代表邮件：1) 三井住友扣款预告；2) Apple 涨价 2949.99 TRY 扣款失败；3) Google Cloud $300 免费赠金；4) eBay 店铺月租；5) 预授权后取消
        for addr in ("cy@example.com", "biz@example.com"):
            await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ($1, $2, '', 'test')", addr, sealer.seal("tok"))
        for mid, acct, dom, subj in (
            ("m-smbc", "biz@example.com", "smbc.co.jp", "口座引き落としの事前お知らせ"),
            ("m-apple-fail", "cy@example.com", "apple.com", "お支払いに問題があります"),
            ("m-gcp-free", "cy@example.com", "google.com", "Welcome credit"),
            ("m-ebay", "biz@example.com", "ebay.com", "Basic Store"),
            ("m-preauth", "cy@example.com", "mercari.jp", "利用のお知らせ"),
            ("m-cancel", "cy@example.com", "mercari.jp", "取消のお知らせ"),
        ):
            await c.execute(
                """INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, sender, sealed_body, status)
                   VALUES ($1, $2, '2026-11-26T02:00:00Z', $3, $4, $4, $4, 'done')""",
                mid, acct, dom, sealer.seal(subj),
            )
        await c.execute(
            """INSERT INTO subscription_mail_links(message_id, subscription_id, link_kind, scheduled_on, amount, currency)
               VALUES ('m-smbc', $1, 'notice', '2026-11-27', 73440, 'JPY')""",
            rent["id"],
        )
        # Apple 涨价扣款失败通知 + Google Cloud 免费额度 + eBay 公司店铺月租
        await c.execute(
            """INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, note)
               VALUES ('m-apple-fail', 'cy@example.com', 'Apple', 'Google 30 TB', 'renewal_notice', 2949.99, 'TRY', 'month', '2026-11-22', '扣款失败：お支払いに問題'),
                      ('m-gcp-free', 'cy@example.com', 'Google Cloud', 'Free Trial（$300 Welcome credit）', 'trial', 300, 'USD', 'none', '2026-11-20', '免费额度'),
                      ('m-ebay', 'biz@example.com', 'eBay', 'Basic Store 店铺订阅', 'subscription', 3232, 'JPY', 'none', '2026-11-14', '')"""
        )
        # 3A 预授权 + 取消信
        msg_pre = await c.fetchrow("SELECT * FROM mail_messages WHERE id='m-preauth'")
        msg_can = await c.fetchrow("SELECT * FROM mail_messages WHERE id='m-cancel'")
        await mail.save_charge(c, msg_pre, {
            "kind": "one_time", "auth_stage": "preauth", "merchant": "ヨドバシカメラ", "product": "電池",
            "category": "数码", "book": "个人收支", "amount": Decimal("282"), "currency": "JPY",
            "period": "none", "charged_on": date(2026, 11, 25), "next_renewal": None, "note": "利用承認照会", "order_ref": "ORD-282",
        })
        await finance.sync_charges(c, sealer, "mail", today=date(2026, 11, 25))
        assert await c.fetchval("SELECT count(*) FROM transactions WHERE merchant='ヨドバシカメラ'") == 1

        got_cancel = await mail.save_charge(c, msg_can, {
            "kind": "cancel", "auth_stage": "final", "merchant": "ヨドバシカメラ", "product": "電池",
            "amount": Decimal("282"), "currency": "JPY", "period": "none",
            "charged_on": date(2026, 11, 26), "next_renewal": None, "note": "承認取消", "order_ref": "ORD-282",
        })
        assert got_cancel == "voided"
        assert await c.fetchval("SELECT count(*) FROM transactions WHERE merchant='ヨドバシカメラ'") == 0

        # 11/27 当天同步：房租与最后一期 Paidy 自动入账；房租推进到 12/27，Paidy 扣满停用；幂等重跑不重复入账
        await finance.sync_charges(c, sealer, "mail", today=today)
        await finance.sync_charges(c, sealer, "mail", today=today)
        rent_tx = await c.fetchrow("SELECT * FROM transactions WHERE merchant='房租' AND on_date='2026-11-27'")
        paidy_tx = await c.fetchrow("SELECT * FROM transactions WHERE merchant='Paidy 分期' AND on_date='2026-11-27'")
        assert rent_tx is not None and float(rent_tx["amount"]) == 73440.0 and rent_tx["category"] == "住房"
        assert paidy_tx is not None and float(paidy_tx["amount"]) == 611.0
        rent_after = await c.fetchrow("SELECT * FROM manual_subscriptions WHERE id=$1", rent["id"])
        paidy_after = await c.fetchrow("SELECT * FROM manual_subscriptions WHERE id=$1", paidy_last["id"])
        assert rent_after["next_renewal"] == date(2026, 12, 27) and rent_after["active"] is True
        assert paidy_after["active"] is False and paidy_after["next_renewal"] is None

        # 订阅聚合：Apple 2949.99 TRY 不复活、Google Cloud $300 不出现、eBay 归属公司且周期自动识别为 month
        pack = await mail.subscriptions(c, today)
        live_subs = [s for s in pack["subscriptions"] if not s["lapsed"]]
        names_personal = [s["merchant"] for s in live_subs if s["owner"] == "个人"]
        assert "房租" in names_personal
        assert "Apple" not in names_personal
        assert "Google Cloud" not in names_personal
        ebay_subs = [s for s in live_subs if s["merchant"] == "eBay"]
        assert len(ebay_subs) == 1 and ebay_subs[0]["owner"] == "公司" and ebay_subs[0]["period"] == "month"

        # 个人日历不含 eBay 公司订阅
        cal = await calendar_hub.build_panoramic_calendar(c, sealer, settings, today_d=today, selected_param="2026-11-14", quote=quote)
        nov14 = next(cell for cell in cal["cells"] if cell["date"] == "2026-11-14")
        assert not any("eBay" in m["title"] for m in nov14["markers"])

        # 手动修改流水币种为 CNY 时自动折算为 JPY 并留存原币备注
        created_tx = await domains.create(
            c, domains.COLLECTIONS["transactions"],
            {"merchant": "测试小店", "amount": 100, "currency": "JPY", "direction": "支出", "category": "日用", "book": "个人收支", "on_date": "2026-11-26"},
            sealer, "test", "manual",
        )
        updated_tx = await domains.update(
            c, domains.COLLECTIONS["transactions"], created_tx["id"],
            {"amount": 100, "currency": "CNY"}, sealer, actor="test",
        )
        assert updated_tx["currency"] == "JPY" and float(updated_tx["amount"]) == 2150.0 and "原 100 CNY" in updated_tx["note"]

        # 双向联动：原件弹窗带 mail_message_id，邮箱读信带 finance_links
        ebay_tx = await c.fetchrow("SELECT id FROM transactions WHERE merchant='eBay'")
        tx_sheet = await cellar.get_cellar_sheet(c, sealer, kind="book_partner", ident=str(ebay_tx["id"]), today_d=today)
        assert tx_sheet["mail_message_id"] == "m-ebay"
        smbc_msg = await mailbox.read_for_user(None, c, sealer, "m-smbc", "biz@example.com")
        assert smbc_msg["finance_links"]["subscriptions"][0]["service"] == "房租"
    await fx.settle_refresh()


@pytest.mark.asyncio(loop_scope="session")
async def test_advance_period_and_settlement_keep_month_end_anchor_across_february(pool, clean, settings):
    """多期追平与统一步进在跨 2 月/小月时保留原锚定日，不永久漂移到 28 日。"""
    from hakoniwa import finance, mail

    assert finance.advance_period_date(date(2026, 1, 31), "month", steps=1) == date(2026, 2, 28)
    assert finance.advance_period_date(date(2026, 1, 31), "month", steps=2) == date(2026, 3, 31)
    assert finance.advance_period_date(date(2026, 1, 31), "month", steps=3) == date(2026, 4, 30)
    assert finance.advance_period_date(date(2026, 2, 28), "month", anchor_day=31) == date(2026, 3, 31)
    assert finance.advance_period_date(date(2024, 2, 29), "year", steps=4) == date(2028, 2, 29)

    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await c.execute("INSERT INTO settings(key, value, updated_by) VALUES ('finance.mail_since', '2026-01-01', 'test') ON CONFLICT (key) DO UPDATE SET value='2026-01-01'")
        sub = await mail.save_manual_subscription(c, {
            "service": "月底健身房",
            "plan": "每月月底扣款",
            "kind": "fixed",
            "category": "其他",
            "book": "个人收支",
            "amount": 9800,
            "currency": "JPY",
            "period": "month",
            "next_renewal": "2026-01-31",
            "mail_billed": False,
        })
        res = await finance.settle_due_subscriptions(
            c, sealer, date(2026, 4, 5), actor="test",
        )
        assert res["settled_tx"] == 3 and res["advanced"] == 3
        tx_dates = [
            r["on_date"]
            for r in await c.fetch("SELECT on_date FROM transactions WHERE merchant='月底健身房' ORDER BY on_date")
        ]
        assert tx_dates == [date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31)]
        after = await c.fetchrow("SELECT next_renewal, last_settled_on FROM manual_subscriptions WHERE id=$1", sub["id"])
        assert after["last_settled_on"] == date(2026, 3, 31)
        assert after["next_renewal"] == date(2026, 4, 30)


@pytest.mark.asyncio(loop_scope="session")
async def test_month_end_anchor_day_persists_across_february_all_four_paths_and_backfill(pool, clean, settings):
    """回归 2026-12-04（用户拍板新增 anchor_day 列）：
    1) 198 迁移连跑两次幂等不报错，且能从历史扣款/落账记录恢复被截在 28/30 日的 29/30/31 原始锚点日；
    2) 1/31 创建 → 1/31 到期落库为 2027-02-28 → 2 月期间翻看 3/4/5 月日历准确显在 3/31、4/30、5/31 → 2/28 再次到期落库恢复 2027-03-31；
    3) 2/28 收到扣款邮件对账推进（_reconcile_charge_with_subscription）恢复 2027-03-31；
    4) 邮箱自动识别订阅（1/31 + 2/28 两笔扣款）推断下期为 2027-03-31 且日历投影对齐月底；
    5) 2 月期间修改金额/备注不冲掉 anchor_day=31，主动修改扣款日为 15 日时同步更新 anchor_day=15。
    """
    from decimal import Decimal
    from pathlib import Path
    from hakoniwa import calendar_hub, finance, mail

    mig_sql = (
        Path(__file__).resolve().parents[1]
        / "hakoniwa"
        / "migrations"
        / "198_manual_subscriptions_anchor_day.sql"
    ).read_text(encoding="utf-8")
    sealer = Sealer(settings.seal_key.get_secret_value())

    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO settings(key, value, updated_by) VALUES ('finance.mail_since', '2027-01-01', 'test') "
            "ON CONFLICT (key) DO UPDATE SET value='2027-01-01'"
        )
        await c.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('u@example.com', $1, '', 'test')",
            sealer.seal("tok"),
        )
        for mid in ("m-hist", "m-jan31", "m-feb28", "m-auto-1", "m-auto-2"):
            await c.execute(
                """INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, sender, sealed_body, status)
                   VALUES ($1, 'u@example.com', '2027-01-31T02:00:00Z', 'example.com', $2, $2, $2, 'done')""",
                mid, sealer.seal(mid),
            )

        # ---- A. 历史回填与迁移 SQL 幂等性（连跑两次） ----
        id_settled = await c.fetchval(
            """INSERT INTO manual_subscriptions(service, amount, currency, period, next_renewal, last_settled_on, mail_billed)
               VALUES ('存量A_结算恢复', 1000, 'JPY', 'month', '2027-02-28', '2027-01-31', false) RETURNING id"""
        )
        id_link = await c.fetchval(
            """INSERT INTO manual_subscriptions(service, amount, currency, period, next_renewal, mail_billed)
               VALUES ('存量B_已漂移到3月28', 2000, 'JPY', 'month', '2027-03-28', true) RETURNING id"""
        )
        await c.execute(
            """INSERT INTO subscription_mail_links(message_id, subscription_id, link_kind, scheduled_on, amount, currency)
               VALUES ('m-hist', $1, 'charge', '2027-01-31', 2000, 'JPY')""",
            id_link,
        )
        id_tx = await c.fetchval(
            """INSERT INTO manual_subscriptions(service, amount, currency, period, next_renewal, mail_billed)
               VALUES ('存量C_季付小月', 3000, 'JPY', 'quarter', '2027-04-30', false) RETURNING id"""
        )
        await c.execute(
            """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, ext_id, note, created_by, source, book, book_by)
               VALUES ('2027-01-31', '支出', 3000, 'JPY', '通讯订阅', '存量C_季付小月', '个人', $1, $2, 'test', 'subscription', '个人收支', 'rule')""",
            f"sub:{id_tx}:2027-01-31", sealer.seal("q1"),
        )
        id_plain28 = await c.fetchval(
            """INSERT INTO manual_subscriptions(service, amount, currency, period, next_renewal, mail_billed)
               VALUES ('存量D_本来就是28日', 1500, 'JPY', 'month', '2027-02-28', false) RETURNING id"""
        )
        # 模拟迁移前 anchor_day 为 NULL（暂时禁用触发器置空）
        await c.execute("ALTER TABLE manual_subscriptions DISABLE TRIGGER trg_manual_subscriptions_anchor_day")
        await c.execute("UPDATE manual_subscriptions SET anchor_day = NULL")
        await c.execute("ALTER TABLE manual_subscriptions ENABLE TRIGGER trg_manual_subscriptions_anchor_day")

        await c.execute(mig_sql)
        await c.execute(mig_sql)  # 连跑第二次，验证 100% 幂等

        backfilled = {
            r["id"]: r["anchor_day"]
            for r in await c.fetch(
                "SELECT id, anchor_day FROM manual_subscriptions WHERE id = ANY($1::bigint[])",
                [id_settled, id_link, id_tx, id_plain28],
            )
        }
        assert backfilled == {id_settled: 31, id_link: 31, id_tx: 31, id_plain28: 28}
        await c.execute("UPDATE manual_subscriptions SET active = false WHERE id = ANY($1::bigint[])", [id_settled, id_link, id_tx, id_plain28])

        # ---- B. 链路 1（跨月分次落库自动推进）+ 链路 4（2 月期间看 3/4/5 月日历投影） ----
        sub_auto = await mail.save_manual_subscription(c, {
            "service": "月底服务器", "plan": "月付", "kind": "fixed", "category": "数码", "book": "个人收支",
            "amount": 3200, "currency": "JPY", "period": "month", "next_renewal": "2027-01-31", "mail_billed": False,
        })
        assert sub_auto["anchor_day"] == 31

        # 第 1 次到期（2027-01-31）：落库变成 2027-02-28
        await finance.settle_due_subscriptions(c, sealer, date(2027, 1, 31), actor="test")
        row_feb = await c.fetchrow("SELECT next_renewal, anchor_day FROM manual_subscriptions WHERE id=$1", sub_auto["id"])
        assert row_feb["next_renewal"] == date(2027, 2, 28)
        assert row_feb["anchor_day"] == 31

        # 2 月期间（next_renewal=2027-02-28）翻看 3/4/5 月日历：必须投影在 3/31、4/30、5/31
        for month_focus_d, expected_day in (
            ("2027-03-15", "2027-03-31"),
            ("2027-04-15", "2027-04-30"),
            ("2027-05-15", "2027-05-31"),
        ):
            cal = await calendar_hub.build_panoramic_calendar(
                c, sealer, settings, today_d=date(2027, 2, 10),
                month_param=month_focus_d[:7], selected_param=month_focus_d, quote=None,
            )
            hit_days = [
                cell["date"]
                for cell in cal["cells"]
                if any(m["kind"] == "subscription" and "月底服务器" in m["title"] for m in cell["markers"])
            ]
            assert expected_day in hit_days, f"{month_focus_d} 期望落在 {expected_day}，实际: {hit_days}"
            wrong_28 = f"{expected_day[:8]}28"
            assert wrong_28 not in hit_days, f"{month_focus_d} 不得退化到 {wrong_28}"

        # 2 月期间改金额/备注但原样回传 2027-02-28：anchor_day 保持 31 不丢
        kept = await mail.save_manual_subscription(c, {
            "id": sub_auto["id"], "service": "月底服务器", "plan": "月付升级", "kind": "fixed",
            "category": "数码", "book": "个人收支", "amount": 3500, "currency": "JPY",
            "period": "month", "next_renewal": "2027-02-28", "mail_billed": False,
        })
        assert kept["anchor_day"] == 31
        kept_dom = await domains.update(
            c, domains.COLLECTIONS["manual_subscriptions"], sub_auto["id"],
            {"note": "备注微调", "next_renewal": "2027-02-28"}, sealer, actor="owner:test",
        )
        assert kept_dom["anchor_day"] == 31

        # 第 2 次真实跨月到期（2027-02-28 独立再跑）：必须恢复到 2027-03-31，绝不退化为 2027-03-28
        await finance.settle_due_subscriptions(c, sealer, date(2027, 2, 28), actor="test")
        row_mar = await c.fetchrow("SELECT next_renewal, anchor_day FROM manual_subscriptions WHERE id=$1", sub_auto["id"])
        assert row_mar["next_renewal"] == date(2027, 3, 31)
        assert row_mar["anchor_day"] == 31

        # ---- C. 链路 2（2/28 收到扣款邮件对账推进） ----
        sub_mail = await mail.save_manual_subscription(c, {
            "service": "Claude Max", "plan": "20x", "kind": "fixed", "category": "通讯订阅", "book": "个人收支",
            "amount": 200, "currency": "USD", "period": "month", "next_renewal": "2027-01-31", "mail_billed": True,
        })
        msg_jan = await c.fetchrow("SELECT * FROM mail_messages WHERE id='m-jan31'")
        msg_feb = await c.fetchrow("SELECT * FROM mail_messages WHERE id='m-feb28'")
        await mail.save_charge(c, msg_jan, {
            "kind": "subscription", "auth_stage": "final", "merchant": "Claude Max", "product": "Max Plan",
            "amount": Decimal("200"), "currency": "USD", "period": "month",
            "charged_on": date(2027, 1, 31), "next_renewal": None, "note": "", "order_ref": "CL-01",
        })
        await finance.sync_charges(c, sealer, "mail", today=date(2027, 1, 31))
        assert await c.fetchval("SELECT next_renewal FROM manual_subscriptions WHERE id=$1", sub_mail["id"]) == date(2027, 2, 28)

        await mail.save_charge(c, msg_feb, {
            "kind": "subscription", "auth_stage": "final", "merchant": "Claude Max", "product": "Max Plan",
            "amount": Decimal("200"), "currency": "USD", "period": "month",
            "charged_on": date(2027, 2, 28), "next_renewal": None, "note": "", "order_ref": "CL-02",
        })
        await finance.sync_charges(c, sealer, "mail", today=date(2027, 2, 28))
        assert await c.fetchval("SELECT next_renewal FROM manual_subscriptions WHERE id=$1", sub_mail["id"]) == date(2027, 3, 31)

        # ---- D. 链路 3（邮箱自动识别订阅 1/31 + 2/28 推断 3/31） ----
        await c.execute(
            """INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, note)
               VALUES ('m-auto-1', 'u@example.com', 'ChatGPT Plus', 'Plus', 'subscription', 20, 'USD', 'month', '2027-01-31', ''),
                      ('m-auto-2', 'u@example.com', 'ChatGPT Plus', 'Plus', 'subscription', 20, 'USD', 'month', '2027-02-28', '')"""
        )
        pack = await mail.subscriptions(c, date(2027, 2, 28))
        gpt_sub = next(s for s in pack["subscriptions"] if s["merchant"] == "ChatGPT Plus")
        assert gpt_sub["anchor_day"] == 31
        assert gpt_sub["next_renewal"] == "2027-03-31"

        # ---- E. 主动把扣款日改成 15 号时同步更新 anchor_day=15 ----
        moved = await domains.update(
            c, domains.COLLECTIONS["manual_subscriptions"], sub_auto["id"],
            {"next_renewal": "2027-03-15"}, sealer, actor="owner:test",
        )
        assert moved["anchor_day"] == 15
