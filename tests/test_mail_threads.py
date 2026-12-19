"""M3 会话聚合、四视图分栏、延后（Snooze）与等回复（Waiting on Reply）测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from hakoniwa import mail
from hakoniwa.seal import Sealer

from test_mailbox import BOTH, FakeGmail, app, connect_account, msg  # noqa: F401


@pytest.mark.asyncio(loop_scope="session")
async def test_thread_aggregation_timeline_and_four_tabs(pool, clean, settings, app):
    """同一 thread_id 归并成单条会话；详情按时间线合并收信与本地已发回信；待处理过滤掉纯噪声收据。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer, scope=f"{BOTH} {mail.MODIFY_SCOPE}")
    now = datetime.now(timezone.utc)

    async with pool.acquire() as c:
        await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
            "id": "m-th-1", "received_at": now - timedelta(hours=4), "sender_domain": "example.com",
            "subject": "ゼミ発表順", "body": "第一封：请确认时间", "full_body": "第一封：请确认时间",
            "sender": "佐藤 <sato@example.com>", "thread_id": "th-semi", "list_id": "",
            "unread": False, "box": "inbox", "html": "", "links": [], "attachments": [],
        })
        await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
            "id": "m-th-2", "received_at": now - timedelta(hours=1), "sender_domain": "example.com",
            "subject": "Re: ゼミ発表順", "body": "第二封：周四前回复即可", "full_body": "第二封：周四前回复即可",
            "sender": "佐藤 <sato@example.com>", "thread_id": "th-semi", "list_id": "",
            "unread": True, "box": "inbox", "html": "", "links": [], "attachments": [],
        })
        await c.execute(
            """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, important)
               VALUES ('m-th-2', 'me@example.com', $1, $2, 'example.com', 'school', $3, $4, true, true)""",
            now - timedelta(hours=1), sealer.seal("佐藤 <sato@example.com>"), sealer.seal("ゼミ安排"), sealer.seal("确认发表题目"),
        )
        # 一封已发回复，同属 th-semi
        await c.execute(
            """INSERT INTO mail_outbox(account, to_addrs, cc_addrs, subject, body, reply_to, thread_id, status, created_by, sent_at)
               VALUES ('me@example.com', ARRAY['sato@example.com'], ARRAY[]::text[], $1, $2, 'm-th-1', 'th-semi', 'sent', 'owner:test', $3)""",
            sealer.seal("Re: ゼミ発表順"), sealer.seal("收到，我周三确认。"), now - timedelta(hours=2),
        )
        # 一封纯收据（已读、无待办、no-reply）：不进「待处理」，进「全部」
        await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
            "id": "m-apple-1", "received_at": now - timedelta(minutes=30), "sender_domain": "apple.com",
            "subject": "Your receipt from Apple.", "body": "iCloud+ ¥450", "full_body": "iCloud+ ¥450",
            "sender": "Apple <user@example.com>", "thread_id": "th-apple", "list_id": "",
            "unread": False, "box": "inbox", "html": "", "links": [], "attachments": [],
        })

    with app(FakeGmail([])) as tc:
        H = {"Origin": settings.origin}
        todo = tc.get("/api/mailbox/threads?tab=todo", headers=H).json()
        assert [t["thread_key"] for t in todo["threads"]] == ["th-semi"]
        assert todo["threads"][0]["message_count"] == 2
        assert todo["threads"][0]["unread_count"] == 1
        assert todo["counts"]["todo"] == 1

        all_tab = tc.get("/api/mailbox/threads?tab=all", headers=H).json()
        assert {t["thread_key"] for t in all_tab["threads"]} == {"th-semi", "th-apple"}

        detail = tc.get("/api/mailbox/threads/th-semi", headers=H).json()
        assert detail["thread"]["thread_key"] == "th-semi"
        assert [m["direction"] for m in detail["messages"]] == ["inbound", "outbound", "inbound"]
        assert detail["messages"][1]["body"] == "收到，我周三确认。"


@pytest.mark.asyncio(loop_scope="session")
async def test_thread_snooze_waiting_reply_auto_clear_and_archive(pool, clean, settings, app):
    """延后移出待处理并进已延后；发信勾选等回复进等回复，对方来新回信自动解除等回复；归档同步远端整条会话。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer, scope=f"{BOTH} {mail.MODIFY_SCOPE}")
    now = datetime.now(timezone.utc)
    g = FakeGmail([msg("m-s10001", "发表确认", "请回复", sender="佐藤 <sato@example.com>", thread="th-work")])

    async with pool.acquire() as c:
        await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
            "id": "m-s10001", "received_at": now - timedelta(hours=2), "sender_domain": "example.com",
            "subject": "发表确认", "body": "请回复", "full_body": "请回复",
            "sender": "佐藤 <sato@example.com>", "thread_id": "th-work", "list_id": "",
            "unread": True, "box": "inbox", "html": "", "links": [], "attachments": [],
        })
        await c.execute(
            """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, important)
               VALUES ('m-s10001', 'me@example.com', $1, $2, 'example.com', 'school', $3, $4, true, true)""",
            now - timedelta(hours=2), sealer.seal("佐藤 <sato@example.com>"), sealer.seal("发表确认"), sealer.seal("回复确认"),
        )

    with app(g) as tc:
        H = {"Origin": settings.origin}
        # 1) 延后到明早 -> 离开 todo，进入 snoozed
        sn = tc.post("/api/mailbox/threads/th-work/snooze", json={"preset": "tomorrow"}, headers=H).json()
        assert sn["ok"] is True and sn["snoozed_until"]
        assert tc.get("/api/mailbox/threads?tab=todo", headers=H).json()["threads"] == []
        snoozed = tc.get("/api/mailbox/threads?tab=snoozed", headers=H).json()
        assert [t["thread_key"] for t in snoozed["threads"]] == ["th-work"]
        assert snoozed["counts"]["snoozed"] == 1

        # 2) 取消延后 -> 回到 todo
        assert tc.post("/api/mailbox/threads/th-work/unsnooze", json={}, headers=H).json()["ok"] is True
        assert [t["thread_key"] for t in tc.get("/api/mailbox/threads?tab=todo", headers=H).json()["threads"]] == ["th-work"]

        # 3) 回信并勾选「等回复 3 天」 -> 进入 waiting 视图
        sent = tc.post("/api/mailbox/outbox", json={
            "reply_to": "m-s10001", "body": "已确认题目，请查收。", "send": True, "wait_reply_days": 3,
        }, headers=H)
        assert sent.status_code == 201 and sent.json()["status"] == "sent"
        waiting = tc.get("/api/mailbox/threads?tab=waiting", headers=H).json()
        assert [t["thread_key"] for t in waiting["threads"]] == ["th-work"]
        assert waiting["counts"]["waiting"] == 1

        # 4) 对方发来新回信 -> sync_threads 自动解除等回复
        async with pool.acquire() as c:
            await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
                "id": "m-s20002", "received_at": datetime.now(timezone.utc) + timedelta(seconds=5), "sender_domain": "example.com",
                "subject": "Re: 发表确认", "body": "收到，谢谢！", "full_body": "收到，谢谢！",
                "sender": "佐藤 <sato@example.com>", "thread_id": "th-work", "list_id": "",
                "unread": True, "box": "inbox", "html": "", "links": [], "attachments": [],
            })
        waiting_after = tc.get("/api/mailbox/threads?tab=waiting", headers=H).json()
        assert waiting_after["threads"] == [] and waiting_after["counts"]["waiting"] == 0

        # 5) 整条会话归档 + 撤销归档
        g.msgs["m-s20002"] = msg("m-s20002", "Re: 发表确认", "收到，谢谢！", sender="佐藤 <sato@example.com>", thread="th-work")
        ar = tc.post("/api/mailbox/threads/th-work/archive", json={}, headers=H).json()
        assert ar["ok"] is True and ar["affected"] == 2
        assert tc.get("/api/mailbox/threads?tab=all", headers=H).json()["threads"] == []
        un = tc.post("/api/mailbox/threads/th-work/unarchive", json={}, headers=H).json()
        assert un["ok"] is True
        assert [t["thread_key"] for t in tc.get("/api/mailbox/threads?tab=all", headers=H).json()["threads"]] == ["th-work"]


@pytest.mark.asyncio(loop_scope="session")
async def test_v3_screener_platform_bundles_batch_and_shield(pool, clean, settings, app):
    """v3：煤炉/佩佩自动进「自动聚合」不淹没「值得看」；读信返回门卫画像并记 reviewed_at；
    「留要紧·其余存档」「平台全归存档」「批量动作」「一键筛查」「护盾撤销」全闭环。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer, scope=f"{BOTH} {mail.MODIFY_SCOPE}")
    now = datetime.now(timezone.utc)

    async with pool.acquire() as c:
        # 1) 真实学校邮件 -> 进「值得看」和「学校日程」
        await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
            "id": "m-school-1", "received_at": now - timedelta(minutes=20), "sender_domain": "example.com",
            "subject": "研究室会议通知", "body": "周五下午三点汇报", "full_body": "周五下午三点汇报",
            "sender": "导师 <prof@example.com>", "thread_id": "th-prof", "list_id": "",
            "unread": True, "box": "inbox", "html": "", "links": [], "attachments": [],
        })
        await c.execute(
            """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, important)
               VALUES ('m-school-1', 'me@example.com', $1, $2, 'example.com', 'school', $3, $4, true, true)""",
            now - timedelta(minutes=20), sealer.seal("导师 <prof@example.com>"), sealer.seal("周五汇报"), sealer.seal("准备汇报PPT"),
        )
        # 2) 两封未读煤炉自动通知 -> 即使 list_id='' 且未读，也自动归入「自动聚合」，绝不污染「值得看」
        for idx, subj in enumerate(["商品が売れました", "いいね！した商品が値下げされました"], 1):
            await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
                "id": f"m-mer-{idx}", "received_at": now - timedelta(minutes=10 * idx), "sender_domain": "mercari.jp",
                "subject": subj, "body": "メルカリ通知", "full_body": "メルカリ通知",
                "sender": "メルカリ <user@example.com>", "thread_id": f"th-mer-{idx}", "list_id": "",
                "unread": True, "box": "inbox", "html": "", "links": [], "attachments": [],
            })
        # 3) 两封通知类域名（其中 1 封有真实未结待办，1 封为普通通知）用于测试「留要紧·其余存档」
        await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
            "id": "m-shop-act", "received_at": now - timedelta(minutes=5), "sender_domain": "shop.example.jp",
            "subject": "您的退款需要确认银行账户", "body": "请补充收款账户", "full_body": "请补充收款账户",
            "sender": "Shop <no-reply@shop.example.jp>", "thread_id": "th-shop-act", "list_id": "",
            "unread": True, "box": "inbox", "html": "", "links": [], "attachments": [],
        })
        await c.execute(
            """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, important)
               VALUES ('m-shop-act', 'me@example.com', $1, $2, 'shop.example.jp', 'bill', $3, $4, true, true)""",
            now - timedelta(minutes=5), sealer.seal("Shop <no-reply@shop.example.jp>"), sealer.seal("退款待确认"), sealer.seal("补充收款账户"),
        )
        await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
            "id": "m-shop-promo", "received_at": now - timedelta(minutes=4), "sender_domain": "shop.example.jp",
            "subject": "周末满减大促", "body": "全场 8 折", "full_body": "全场 8 折",
            "sender": "Shop <no-reply@shop.example.jp>", "thread_id": "th-shop-promo", "list_id": "promo.shop.example.jp",
            "unread": True, "box": "inbox", "html": "", "links": [], "attachments": [],
        })
        await c.execute(
            """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, important)
               VALUES ('m-shop-promo', 'me@example.com', $1, $2, 'shop.example.jp', 'newsletter', $3, $4, false, false)""",
            now - timedelta(minutes=4), sealer.seal("Shop <no-reply@shop.example.jp>"), sealer.seal("大促推送"), sealer.seal(""),
        )

    with app(FakeGmail([])) as tc:
        H = {"Origin": settings.origin}
        # 值得看：只有导师邮件和有待办的 shop，两封煤炉与 shop 大促已被自动隔离开
        todo = tc.get("/api/mailbox/threads?tab=todo", headers=H).json()
        assert {t["thread_key"] for t in todo["threads"]} == {"th-prof", "th-shop-act"}
        assert todo["per_account_unread"]["me@example.com"] == 5

        # 自动聚合（grouped=1）：煤炉折叠成 1 个平台簇（2 组，2 未读）
        bundle = tc.get("/api/mailbox/threads?tab=bundle&grouped=1", headers=H).json()
        mer_cluster = next(cl for cl in bundle["clusters"] if cl["domain"] == "mercari.jp")
        assert mer_cluster["thread_count"] == 2 and mer_cluster["unread_count"] == 2

        # 读煤炉信：返回门卫画像（推荐 archive），并标记 reviewed_at
        det = tc.get("/api/mailbox/threads/th-mer-1", headers=H).json()
        assert det["sender_profile"]["domain"] == "mercari.jp"
        assert det["sender_profile"]["recommended_route"] == "archive"
        assert det["thread"]["reviewed"] is True

        # 平台簇一键「全部归入分流存档」：两封煤炉直接离开自动聚合，标已读并进入「分流存档」
        b_res = tc.post("/api/mailbox/bundles/action", json={"domain": "mercari.jp", "action": "archive_all"}, headers=H).json()
        assert b_res["ok"] is True and b_res["archived_noise"] == 2
        mer_rule_id = b_res["rule"]["id"]
        archived_view = tc.get("/api/mailbox/threads?tab=archived_noise", headers=H).json()
        assert {t["thread_key"] for t in archived_view["threads"]} == {"th-mer-1", "th-mer-2"}
        # 归入分流存档后不再污染账号未读角标
        after_todo = tc.get("/api/mailbox/threads?tab=todo", headers=H).json()
        assert after_todo["per_account_unread"]["me@example.com"] == 3

        # 读过一次后设「留要紧·其余存档」（allow_urgent=True）：shop.example.jp 保留 th-shop-act 在重点，归档 th-shop-promo
        s_res = tc.post("/api/mailbox/sender-routes", json={
            "match_type": "domain", "match_value": "shop.example.jp", "route": "archive", "allow_urgent": True, "apply_existing": True,
        }, headers=H).json()
        assert s_res["ok"] is True and s_res["kept_focus"] == 1 and s_res["archived_noise"] == 1
        assert {t["thread_key"] for t in tc.get("/api/mailbox/threads?tab=todo", headers=H).json()["threads"]} == {"th-prof", "th-shop-act"}
        assert "th-shop-promo" in {t["thread_key"] for t in tc.get("/api/mailbox/threads?tab=archived_noise", headers=H).json()["threads"]}

        # 批量动作：将 th-shop-act 标已读并移回分流存档
        batch_r = tc.post("/api/mailbox/threads/batch", json={"thread_keys": ["th-shop-act"], "action": "to_archive"}, headers=H).json()
        assert batch_r["ok"] is True and batch_r["succeeded"] == 1

        # 护盾总览 & 撤销煤炉规则后自动回到自动聚合
        shield = tc.get("/api/mailbox/shield", headers=H).json()
        assert shield["stats"]["sender_routes_count"] == 2
        del_r = tc.delete(f"/api/mailbox/sender-routes/{mer_rule_id}", headers=H).json()
        assert del_r["ok"] is True
        bundle_after = tc.get("/api/mailbox/threads?tab=bundle&grouped=1", headers=H).json()
        assert any(cl["domain"] == "mercari.jp" for cl in bundle_after["clusters"])


@pytest.mark.asyncio(loop_scope="session")
async def test_platform_routine_and_marketing_excluded_from_worth_seeing_while_critical_and_mixed_preserved(
    pool, clean, settings, app,
):
    """煤炉/佩佩/福利妈/eBay 例行通知与促销营销只归类不占「值得看」与 aggregate useful；
    安全验证/退款纠纷/硬期限/真实发货待办/混合会话关键信/真人来信不得误藏，且不改动外部信箱状态。"""
    from hakoniwa import mailbox as _mailbox

    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer, scope=f"{BOTH} {mail.MODIFY_SCOPE}")
    now = datetime.now(timezone.utc)
    due_soon = (now + timedelta(days=2)).date()

    async with pool.acquire() as c:
        async def _ins(mid, tid, dom, sender, subj, *, kind, summary="", action="", needs=False, imp=False, due=None, list_id="", unsub="", unread=True, mins_ago=10):
            ts = now - timedelta(minutes=mins_ago)
            await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
                "id": mid, "received_at": ts, "sender_domain": dom,
                "subject": subj, "body": summary or subj, "full_body": summary or subj,
                "sender": sender, "thread_id": tid, "list_id": list_id,
                "list_unsubscribe": unsub, "unread": unread, "box": "inbox",
                "html": "", "links": [], "attachments": [],
            })
            if kind:
                await c.execute(
                    """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, due, important)
                       VALUES ($1, 'me@example.com', $2, $3, $4, $5, $6, $7, $8, $9, $10)""",
                    mid, ts, sealer.seal(sender), dom, kind,
                    sealer.seal(summary or subj), sealer.seal(action), needs, due, imp,
                )

        # ---- 应移出「值得看」的例行通知与营销信 ----
        await _ins("m-mer-routine", "th-mer-routine", "mercari.jp", "メルカリ <user@example.com>",
                   "いいね！した商品が値下げされました", kind="notice", summary="收藏商品降价", imp=True, mins_ago=30)
        await _ins("m-pp-routine", "th-pp-routine", "paypay.ne.jp", "PayPay <user@example.com>",
                   "PayPayポイント付与のお知らせ", kind="notice", summary="积分到账通知", imp=True, mins_ago=29)
        await _ins("m-yf-routine", "th-yf-routine", "mail.yahoo.co.jp", "Yahoo!フリマ <user@example.com>",
                   "【Yahoo!フリマ】週末クーポン配布のお知らせ", kind="notice", summary="周末优惠券", imp=True, mins_ago=28)
        await _ins("m-ebay-webinar", "th-ebay-webinar", "japan.ebay.com", "eBay Japan <info@example.com>",
                   "eBay セラーウェビナーのご案内", kind="appointment", summary="卖家线上宣讲会", imp=False, mins_ago=27)
        await _ins("m-ebay-promo-dl", "th-ebay-promo-dl", "ebay.com", "eBay <ebay@example.com>",
                   "今週末限定クーポン締切のお知らせ", kind="deadline", summary="促销券本周末截止", imp=True, due=None, mins_ago=26)
        await _ins("m-mkt-promo", "th-mkt-promo", "promo.shop.jp", "Shop <promo@example.com>",
                   "限时5折大促・全场包邮", kind="promo", summary="限时大促", unsub="https://promo.shop.jp/unsub", imp=False, mins_ago=25)
        await _ins("m-mer-stale-due", "th-mer-stale-due", "mercari.jp", "メルカリ <user@example.com>",
                   "発送手続きが完了しました", kind="shipping", summary="历史已完成发货",
                   due=(now - timedelta(days=15)).date(), needs=False, imp=False, unread=False, mins_ago=24)
        await _ins("m-mer-read-login", "th-mer-read-login", "mercari.jp", "メルカリ <user@example.com>",
                   "ログイン通知", kind="security", summary="常规登录通知",
                   needs=False, imp=False, unread=False, mins_ago=23)

        # ---- 必须留在「值得看」的关键信、真实发货待办与混合会话 ----
        await _ins("m-mer-ship", "th-mer-ship", "mercari.jp", "メルカリ <user@example.com>",
                   "商品が売れました・発送のお願い", kind="shipping", summary="买家已付款待发货",
                   action="请在明日18:00前完成发货", needs=True, imp=True, mins_ago=20)
        await _ins("m-pp-sec", "th-pp-sec", "paypay.ne.jp", "PayPay <security@example.com>",
                   "【PayPay】本人確認・不審なログイン検知のお知らせ", kind="security",
                   summary="检测到异常登录请确认", imp=True, mins_ago=19)
        await _ins("m-ebay-dispute", "th-ebay-dispute", "ebay.com", "eBay <ebay@example.com>",
                   "Return request opened - action required", kind="order",
                   summary="买家发起退货纠纷", action="请在3天内回应退货申请", needs=True, imp=True, mins_ago=18)
        await _ins("m-hard-due", "th-hard-due", "bank.example.jp", "Bank <billing@bank.example.jp>",
                   "口座引落残高不足・支払期限", kind="bill", summary="扣款余额不足",
                   due=due_soon, needs=False, imp=True, mins_ago=17)
        # 混合会话：旧信是 eBay 安全验证，新信是 eBay 营销周报 -> 绝不能被新营销信盖掉而隐藏
        await _ins("m-mix-sec", "th-ebay-mixed", "ebay.com", "eBay <ebay@example.com>",
                   "Security alert: verify your eBay account", kind="security",
                   summary="账号安全验证", imp=True, mins_ago=120)
        await _ins("m-mix-news", "th-ebay-mixed", "ebay.com", "eBay <ebay@example.com>",
                   "eBay Weekly Deals Newsletter", kind="newsletter",
                   summary="每周促销精选", imp=False, mins_ago=5)
        await _ins("m-human", "th-human", "friend.example.org", "Ken <ken@friend.example.org>",
                   "周末一起吃饭吗", kind="personal", summary="约周末吃饭", imp=False, mins_ago=10)

    routine_tks = {"th-mer-routine", "th-pp-routine", "th-yf-routine", "th-ebay-webinar", "th-ebay-promo-dl", "th-mkt-promo", "th-mer-stale-due", "th-mer-read-login"}
    critical_tks = {"th-mer-ship", "th-pp-sec", "th-ebay-dispute", "th-hard-due", "th-ebay-mixed", "th-human"}
    routine_mids = {"m-mer-routine", "m-pp-routine", "m-yf-routine", "m-ebay-webinar", "m-ebay-promo-dl", "m-mkt-promo", "m-mer-stale-due", "m-mer-read-login"}
    critical_mids = {"m-mer-ship", "m-pp-sec", "m-ebay-dispute", "m-hard-due", "m-mix-sec"}

    with app(FakeGmail([])) as tc:
        H = {"Origin": settings.origin}
        todo = tc.get("/api/mailbox/threads?tab=todo", headers=H).json()
        todo_keys = {t["thread_key"] for t in todo["threads"]}
        assert critical_tks <= todo_keys, todo_keys
        assert not (routine_tks & todo_keys), routine_tks & todo_keys

        # 保存四个平台 allow_urgent=True 分流规则后，例行通知继续归类，关键信/真实发货待办/混合会话依然留在「值得看」
        for dom in ("mercari.jp", "paypay.ne.jp", "mail.yahoo.co.jp", "ebay.com"):
            r = tc.post("/api/mailbox/sender-routes", json={
                "match_type": "domain", "match_value": dom, "route": "bundle", "allow_urgent": True, "apply_existing": True,
            }, headers=H)
            assert r.status_code == 200 and r.json()["ok"] is True

        todo2 = tc.get("/api/mailbox/threads?tab=todo", headers=H).json()
        todo_keys2 = {t["thread_key"] for t in todo2["threads"]}
        assert critical_tks <= todo_keys2, todo_keys2
        assert not (routine_tks & todo_keys2), routine_tks & todo_keys2

        # 全部仍在收件箱（不删改/移动远端邮件），且搜词可找回
        all_keys = {t["thread_key"] for t in tc.get("/api/mailbox/threads?tab=all", headers=H).json()["threads"]}
        assert routine_tks <= all_keys

    async with pool.acquire() as c:
        boxes = {r["id"]: r["box"] for r in await c.fetch("SELECT id, box FROM mail_messages")}
        assert all(b == "inbox" for b in boxes.values())
        useful = await _mailbox.aggregate_inbox(c, sealer, filt="useful")
        useful_ids = {m["id"] for m in useful["messages"]}
        assert critical_mids <= useful_ids, useful_ids
        assert not (routine_mids & useful_ids), routine_mids & useful_ids


@pytest.mark.asyncio(loop_scope="session")
async def test_decide_mail_todo_direct_open_multi_account_and_not_found(pool, clean, settings, app):
    """等你定→去邮箱看原信：mail_todo 带 id/account/thread_key；按 message_id+account 直达完整会话并读出历史目标原信；
    错账号绝不跨账号误开，原信缺失返回明确错误，无 mail 权限被 403 拒绝。"""
    from starlette.testclient import TestClient
    from hakoniwa import auth, server

    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer, scope=f"{BOTH} {mail.MODIFY_SCOPE}")
    now = datetime.now(timezone.utc)

    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('s@example.com', $1, $2, 'owner:test')",
            sealer.seal("rt-waseda"), f"{BOTH} {mail.MODIFY_SCOPE}",
        )
        # 学校账号的两封往来：待办指向第 1 封（非末封），第 1 封故意不写 full_body 以验证按目标原信回源可读
        await mail._store(c, sealer, "s@example.com", {  # noqa: SLF001
            "id": "m-w-1", "received_at": now - timedelta(hours=5), "sender_domain": "example.com",
            "subject": "【及川研】研究伦理签字确认", "body": "请确认附件签字页", "full_body": "第一封目标原信正文：请于周五前提交签字页。",
            "sender": "教务处 <office@example.com>", "thread_id": "th-waseda-semi", "list_id": "",
            "unread": False, "box": "inbox", "html": "", "links": [], "attachments": [],
        })
        await mail._store(c, sealer, "s@example.com", {  # noqa: SLF001
            "id": "m-w-2", "received_at": now - timedelta(hours=1), "sender_domain": "example.com",
            "subject": "Re: 【及川研】研究伦理签字确认", "body": "补充：也可以发 PDF", "full_body": "补充：也可以发 PDF",
            "sender": "教务处 <office@example.com>", "thread_id": "th-waseda-semi", "list_id": "",
            "unread": True, "box": "inbox", "html": "", "links": [], "attachments": [],
        })
        await c.execute(
            """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, important)
               VALUES ('m-w-1', 's@example.com', $1, $2, 'example.com', 'school', $3, $4, true, true)""",
            now - timedelta(hours=5), sealer.seal("教务处 <office@example.com>"),
            sealer.seal("需要提交研究伦理签字页"), sealer.seal("周五前提交电子签字页"),
        )
        # 主账号也有一封信，确保错账号查询不会误开
        await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
            "id": "m-main-1", "received_at": now - timedelta(minutes=30), "sender_domain": "example.com",
            "subject": "主账号邮件", "body": "主账号内容", "full_body": "主账号内容",
            "sender": "Alice <alice@example.com>", "thread_id": "th-main-1", "list_id": "",
            "unread": True, "box": "inbox", "html": "", "links": [], "attachments": [],
        })
        # 创建一个没有 mail scope 的 API key，校验鉴权保护
        no_mail_key = await auth.create_key(c, "no-mail-agent", ["read"], "owner:test")

    g = FakeGmail([])
    with app(g) as tc:
        H = {"Origin": settings.origin}
        # 1) /api/space/decide 返回的 mail_todo 含完整 id / account / thread_key
        decide = tc.get("/api/space/decide", headers=H)
        assert decide.status_code == 200
        todos = decide.json()["mail_todo"]
        hit = next((x for x in todos if x["id"] == "m-w-1"), None)
        assert hit is not None, todos
        assert hit["account"] == "s@example.com"
        assert hit["thread_key"] == "th-waseda-semi"

        # 2) 按 message_id + account 打开：返回完整两封时间线并标出 target_msg_id=m-w-1
        det_res = tc.get("/api/mailbox/threads/m-w-1?account=s@example.com&message_id=m-w-1", headers=H)
        assert det_res.status_code == 200, det_res.text
        det = det_res.json()
        assert det["thread"]["thread_key"] == "th-waseda-semi"
        assert det["thread"]["account"] == "s@example.com"
        assert det["thread"]["target_msg_id"] == "m-w-1"
        assert [m["id"] for m in det["messages"]] == ["m-w-1", "m-w-2"]
        assert "第一封目标原信正文" in det["messages"][0]["body"]
        assert det["thread"]["summary"] == "需要提交研究伦理签字页"
        assert det["thread"]["action"] == "周五前提交电子签字页"
        assert det["messages"][0]["summary"] == "需要提交研究伦理签字页"

        # 3) 多账号防误开：拿 s@example.com 的 m-w-1 查 me@example.com -> 严格报错，绝不跨账号返回
        wrong_acct = tc.get("/api/mailbox/threads/m-w-1?account=me@example.com&message_id=m-w-1", headers=H)
        assert wrong_acct.status_code == 409, wrong_acct.text
        assert "找不到" in wrong_acct.json().get("detail", "")

        wrong_msg = tc.get("/api/mailbox/messages/m-w-1?account=me@example.com", headers=H)
        assert wrong_msg.status_code == 409, wrong_msg.text
        assert "找不到" in wrong_msg.json().get("detail", "")

        # 4) 原信确实找不到 -> 明确错误，不降级或误开（即便传了同会话仍存在的 thread_key，只要指定的 message_id 不在也绝不默默开同会话其他信）
        missing = tc.get("/api/mailbox/threads/m-missing-404?account=s@example.com&message_id=m-missing-404", headers=H)
        assert missing.status_code == 409, missing.text
        assert any(k in missing.json().get("detail", "") for k in ("找不到", "没有这封"))

        missing_in_thread = tc.get("/api/mailbox/threads/th-waseda-semi?account=s@example.com&message_id=m-deleted-in-thread", headers=H)
        assert missing_in_thread.status_code == 409, missing_in_thread.text
        assert any(k in missing_in_thread.json().get("detail", "") for k in ("找不到", "没有这封"))

    # 5) 保护邮件鉴权：无 mail 作用域的 key 访问会话详情必须返回 403
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": False})), client=("127.0.0.1", 5000)) as tc_auth:
        r_denied = tc_auth.get(
            "/api/mailbox/threads/m-w-1?account=s@example.com&message_id=m-w-1",
            headers={"Authorization": f"Bearer {no_mail_key}"},
        )
        assert r_denied.status_code == 403, r_denied.text


@pytest.mark.asyncio(loop_scope="session")
async def test_school_tab_excludes_commerce_and_shipping_deadlines(pool, clean, settings, app):
    """电商/跳蚤/快递的发货截止（deadline）与预计派送日（appointment）严禁混入「学校日程」与角标计数。"""
    from hakoniwa import mail_triage

    assert mail_triage.normalize_extracted_kind("deadline", "mercari.jp", "请在12月20日前发货", "去便利店発送") == "shipping"
    assert mail_triage.normalize_extracted_kind("appointment", "kuronekoyamato.co.jp", "预计明日上午送达", "") == "shipping"
    assert mail_triage.normalize_extracted_kind("school", "example.com", "ゼミ発表日程", "") == "school"
    assert mail_triage.normalize_extracted_kind("appointment", "clinics-app.com", "周五上午牙科预约", "") == "appointment"

    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer, scope=f"{BOTH} {mail.MODIFY_SCOPE}")
    now = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        for mid, dom, sender, subj, kind in (
            ("m-sch-1", "example.com", "Waseda <info@example.com>", "ゼミ発表確認", "school"),
            ("m-sch-2", "clinics-app.com", "Clinic <noreply@example.com>", "诊所预约确认", "appointment"),
            ("m-ship-1", "mercari.jp", "メルカリ <user@example.com>", "発送期限のお知らせ", "deadline"),
            ("m-ship-2", "japan.ebay.com", "eBay <ebay@example.com>", "预计送达通知", "appointment"),
            ("m-ship-3", "kuronekoyamato.co.jp", "ヤマト <mail@example.com>", "お届け予定日", "appointment"),
        ):
            await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
                "id": mid, "received_at": now - timedelta(hours=1), "sender_domain": dom,
                "subject": subj, "body": subj, "full_body": subj, "html": "", "sender": sender,
                "thread_id": f"th-{mid}", "unread": True, "box": "inbox",
            })
            await c.execute(
                """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, important)
                   VALUES ($1, 'me@example.com', $2, $3, $4, $5, $6, '', false, true)""",
                mid, now - timedelta(hours=1), sealer.seal(sender), dom, kind, sealer.seal(subj),
            )
    with app(FakeGmail()) as tc:
        resp = tc.get("/api/mailbox/threads?tab=school&account=all")
        assert resp.status_code == 200, resp.text
        data = resp.json()
    domains = {t["sender_domain"] for t in data["threads"]}
    assert "example.com" in domains
    assert "clinics-app.com" in domains
    assert "mercari.jp" not in domains
    assert "japan.ebay.com" not in domains
    assert "kuronekoyamato.co.jp" not in domains
    assert data["counts"]["school"] == len(data["threads"]) == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_mark_all_read_clears_entire_tab_and_syncs_remote(pool, clean, settings, app, monkeypatch):
    """POST /api/mailbox/threads/mark-all-read 无分页上限一键清空全部未读并调用批量远端标已读。"""
    from hakoniwa import mail_drivers

    remote_calls: list[list[str]] = []

    async def _fake_batch(_http, _conn, _sealer, _acct, ids):
        remote_calls.append(list(ids))
        return len(ids)

    monkeypatch.setattr(mail_drivers, "gmail_batch_mark_read", _fake_batch)

    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer, scope=f"{BOTH} {mail.MODIFY_SCOPE}")
    now = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        for i in range(65):
            mid = f"m-bulk-un-{i}"
            await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
                "id": mid, "received_at": now - timedelta(minutes=i), "sender_domain": "friend.example",
                "subject": f"未读信 {i}", "body": f"正文 {i}", "full_body": f"正文 {i}", "html": "",
                "sender": f"Friend <f{i}@friend.example>", "thread_id": f"th-bulk-{i}", "unread": True, "box": "inbox",
            })

    with app(FakeGmail()) as tc:
        before = tc.get("/api/mailbox/threads?tab=unread&account=all").json()
        assert before["counts"]["unread"] == 65
        res = tc.post("/api/mailbox/threads/mark-all-read", json={"tab": "unread", "account": "all"})
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["ok"] is True
        assert body["affected_messages"] == 65
        assert body["affected_threads"] == 65
        assert body["remote_synced"] == 65
        assert len(remote_calls) == 1 and len(remote_calls[0]) == 65

        after = tc.get("/api/mailbox/threads?tab=unread&account=all").json()
        assert after["counts"]["unread"] == 0
        assert after["threads"] == []


@pytest.mark.asyncio(loop_scope="session")
async def test_trash_tab_and_batch_untrash_recovery(pool, clean, settings, app):
    """回归：废纸篓视图（tab=trash）返回已删会话与计数，批量 untrash 支持一键恢复回 inbox。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer, scope=f"{BOTH} {mail.MODIFY_SCOPE}")
    now = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
            "id": "m-trash-1", "received_at": now - timedelta(minutes=2), "sender_domain": "friend.example",
            "subject": "误删的重要邮件", "body": "请恢复", "full_body": "请恢复", "html": "",
            "sender": "Friend <f@friend.example>", "thread_id": "th-trash-1", "unread": False, "box": "trash",
        })

    H = {"Origin": settings.origin}
    g = FakeGmail([msg("m-trash-1", "误删的重要邮件", "请恢复")])
    g.msgs["m-trash-1"]["labelIds"] = ["TRASH"]
    with app(g) as tc:
        tr = tc.get("/api/mailbox/threads?tab=trash", headers=H).json()
        assert tr["counts"]["trash"] == 1
        assert [t["thread_key"] for t in tr["threads"]] == ["th-trash-1"]

        rec = tc.post("/api/mailbox/threads/batch", json={
            "items": [{"account": "me@example.com", "thread_key": "th-trash-1"}],
            "action": "untrash",
        }, headers=H)
        assert rec.status_code == 200 and rec.json()["succeeded"] == 1

        after_tr = tc.get("/api/mailbox/threads?tab=trash", headers=H).json()
        assert after_tr["counts"]["trash"] == 0
        assert after_tr["threads"] == []






