"""煤炉（含メルカリShops、メルペイ、メルカード）和 Yahoo!フリマ 发来的信一律不算「要你做的事」。

用户 2026-11-15：「煤炉的那些事情别老是推送到箱庭让我来定 像是什么被买了要发货 还有时间太久了没发货
这些都是以前习惯了的东西 不需要它再来提醒」；agent 只收起交易例行信、留着取消申请、交易消息、付不了款、账单、
账号安全、事务局警告之后，需求：「上面那几类也都不要提醒」。
回归：每封「の発送をお願いします」「発送されていない商品があります」「評価をお願いします」都成了一条只能本人办的待办，
线上一度挂着 530 条没结的，今天页还把它们排在「账单」档；抽成「账单」「截止」的煤炉信还会被安全底线强制放行。
"""
from __future__ import annotations

import pytest

from hakoniwa import mail
from hakoniwa.seal import Sealer

PLATFORM = [
    ("mercari.jp", "【メルカリ】「アジア版　遊戯王 ブラック・マジシャン」の発送をお願いします"),
    ("mercari.jp", "発送されていない商品があります"),
    ("mercari.jp", "【メルカリ】発送期限が本日の商品があります。「遊戯王」など"),
    ("mercari.jp", "【メルカリ】おもちさんの評価をお願いします"),
    ("mercari.jp", "【メルカリ】振込完了のお知らせ"),
    ("mercari.jp", "【メルカリ】取引キャンセルに関するお願い"),
    ("mercari.jp", "re: [40279] キャンセル理由：商品が発送されない"),
    ("mercari.jp", "メルペイの利用上限金額超過でお支払いできません"),
    ("mercari.jp", "【メルペイ】11月のご請求金額のお知らせ"),
    ("mercari.jp", "ご利用状況を確認中のためお待ち下さい"),
    ("mercari.jp", "【重要】事務局にて取引を完了いたしました。受取評価の放置は、警告や利用制限の対象となります"),
    ("mail.yahoo.co.jp", "【Yahoo!フリマ】「ゼンゼロ グッズ セット」が購入されました"),
    ("mail.yahoo.co.jp", "Yahoo!フリマ - 取引メッセージ：ポケモンカードゲーム スペシャルセット"),
    ("mail.yahoo.co.jp", "Yahoo!かんたん決済 - 支払い受付のお知らせ"),
]
# 别家与メルカリShops非HiFi信不受整域静音影响（2026-12-06 ref：mercari-shops.com 不再整域静音，仅窄抑制卖家侧 HiFi 音频）
OTHERS = [
    ("mercari-shops.com", "【総合アニメショップ】ご購入ありがとうございます"),
    ("amazon.co.jp", "ご注文の商品が発送されました"),
    ("mail.yahoo.co.jp", "Yahoo! JAPAN IDの登録情報が変更されました"),
    ("smbc-card.com", "カードご利用代金のお支払い"),
]


@pytest.mark.parametrize("domain,subject", PLATFORM)
def test_flea_platform_mail_is_not_a_todo(domain, subject):
    assert mail.is_flea_platform_mail(domain, subject)
    assert mail.auto_mute_key("user@example.com", domain, subject, "要处理", "去处理") == "flea-platform"
    assert mail.classify_action("bill", "要处理", "去处理", domain, subject) == ("none", False)


@pytest.mark.parametrize("domain,subject", OTHERS)
def test_other_senders_still_count(domain, subject):
    assert not mail.is_flea_platform_mail(domain, subject)
    assert mail.classify_action("notice", "要处理", "去处理", domain, subject)[0] != "none"


def test_flea_mute_beats_the_bill_and_deadline_floor_but_not_a_user_allow_rule():
    # 抽成账单、截止的信，安全底线返回放行（没有命中的规则）：煤炉的照样收起，CI 信不收
    assert mail.auto_mute_wins("allow", None, "flea-platform")
    assert not mail.auto_mute_wins("allow", None, "ci-notification")
    # 用户自己写了放行规则：照放行
    assert not mail.auto_mute_wins("allow", {"kind": "allow", "id": 9}, "flea-platform")
    assert mail.auto_mute_wins("", None, "flea-platform") and mail.auto_mute_wins("quiet", None, "ci-notification")
    assert not mail.auto_mute_wins("", None, "")


@pytest.mark.asyncio(loop_scope="session")
async def test_backfill_clears_open_platform_todos_and_keeps_others(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    acct = "shop@example.org"
    rows = {"ship": PLATFORM[0], "cancel": PLATFORM[5], "bill": PLATFORM[8], "yfrima": PLATFORM[12], "amazon": OTHERS[0]}
    async with pool.acquire() as c:
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ($1, $2, 'readonly', 'owner')",
                        acct, sealer.seal("tok"))
        for mid, (domain, subject) in rows.items():
            await c.execute(
                """INSERT INTO mail_messages(id, account, received_at, sender, sender_domain, subject, sealed_body, status)
                   VALUES ($1, $2, now(), $3, $4, $5, '', 'done')""",
                mid, acct, sealer.seal(f"x <no-reply@{domain}>"), domain, sealer.seal(subject))
            await c.execute(
                """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action,
                                         needs_action, important, action_kind)
                   VALUES ($1, $2, now(), $3, $4, 'bill', $5, $6, true, true, 'human_only')""",
                mid, acct, sealer.seal(f"x <no-reply@{domain}>"), domain, sealer.seal(subject), sealer.seal("去处理"))
        assert await mail.backfill_action_kinds(c, sealer) == 4
        got = {r["message_id"]: (r["needs_action"], r["important"], r["done_at"] is not None)
               for r in await c.fetch("SELECT message_id, needs_action, important, done_at FROM mail_info")}
        assert {got[k] for k in ("ship", "cancel", "bill", "yfrima")} == {(False, False, True)}
        assert got["amazon"] == (True, True, False)
        assert [x["id"] for x in await mail.info(c, sealer, todo=True)] == ["amazon"]
