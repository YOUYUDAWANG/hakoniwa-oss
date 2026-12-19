"""煤炉 Shops HiFi 卖家侧来信与同单跟进双路径抑制回归测试（年轮 ref）。

覆盖两条真实消费路径：
1. 早报 / 晨间带回 / 台面材料路径：desk_pack（mail_recent / deadlines）、mail.info、mail.info_today、sense_distill.mail_todo_block；
2. 主动提醒 / 注意力防火墙路径：attention.evaluate_mail / evaluate_event、event_coalescer.ingest_mail_signal / ingest_event、events.route_pending、mail_triage.resolve_thread_lane。

同时验证：
- 脱敏 Fosi Audio DS2 / DAC-Q4 / MC331 / BT20A（不含「HiFi」字样）下单、发货请求与买家催发货均被抑制；
- 同订单仅有 order_ 编号、不含品名的后续跟进同样被抑制（即使历史行 mail_info.order_ref 为空也能从原件关联）；
- 非 HiFi Shops、同域平台安全（2FA/邮箱验证/异常登录）、个人买入（买家侧）不被误挡；
- 仅抑制用户侧候选，绝不标 done_at、不删原件；主动查（mail.info(include_suppressed=True)、sense_distill.recall、mailbox 搜索）仍可查到原件。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from hakoniwa import attention, desk_pack, event_coalescer, events, mail, mail_threads, mail_triage, mailbox, sense_distill
from hakoniwa.seal import Sealer


def test_extract_order_ref_recognizes_mercari_shops_order_token_without_prose_false_positives():
    assert mail.extract_order_ref(
        "【メルカリShops】「Fosi Audio DS2 USB DAC」の発送をお願いします。",
        "",
        "▼注文情報\n注文番号 : order_2JaPt6LcYUtngmeM8a6vjg\n商品代金 : ¥5,000",
    ) == "order_2JaPt6LcYUtngmeM8a6vjg"
    assert mail.extract_order_ref(
        "【メルカリShops】追加の問い合わせ",
        "买家催发货 order_ds2_20261203a",
        "",
    ) == "order_ds2_20261203a"
    # 英文普通下划线词（无数字）不得误判为订单号
    assert mail.extract_order_ref("Order update", "order_confirmation order_details", "") == ""


def test_mercari_shops_hifi_classifier_precision_and_positive_controls():
    # 1. DS2 / DAC-Q4 / MC331 / BT20A 卖家侧（均不含 HiFi 字样）
    assert attention.is_mercari_shops_hifi_seller_mail(
        sender='"メルカリShops" <user@example.com>',
        domain="mercari-shops.com",
        subject="【メルカリShops】「Fosi Audio DS2 USB DAC ポータブルヘッドホンアンプ 美品・付属品完備」の発送をお願いします。",
        summary="买家购入Fosi Audio DS2，请发货。",
        action="按订单发货",
    )
    assert attention.is_mercari_shops_hifi_seller_mail(
        sender='"メルカリShops" <user@example.com>',
        domain="mercari-shops.com",
        subject="【メルカリShops】「Fosi Audio DS2 USB DAC ポータブルヘッドホンアンプ 美品・付属品完備」の購入者から新規の問い合わせを受け付けました",
        summary="买家询问12月3日所购Fosi Audio DS2耳机放大器何时发货。",
        action="回复预计发货时间",
    )
    assert attention.is_mercari_shops_hifi_seller_mail(
        sender='"メルカリShops" <user@example.com>',
        domain="mercari-shops.com",
        subject="【メルカリShops】「【美品・付属品完備】Fosi Audio DAC-Q4 USB DAC / ヘッドホンアンプ」の発送をお願いします。",
    )
    assert attention.is_mercari_shops_hifi_seller_mail(
        sender='"メルカリShops" <user@example.com>',
        domain="mercari-shops.com",
        subject="【メルカリShops】「【美品】Fosi Audio MC331 真空管アンプ VUメーター搭載 付属品完備」の購入者から追加の問い合わせを受け付けました",
    )
    assert attention.is_mercari_shops_hifi_seller_mail(
        sender='"メルカリShops" <user@example.com>',
        domain="mercari-shops.com",
        subject="【メルカリShops】「【美品】Fosi Audio BT20A MAX 48V電源付/LDAC対応/リモコン」への新規の問い合わせを受け付けました",
    )

    # 2. 同单无品名跟进（仅凭 order_ 关联）
    assert attention.is_mercari_shops_hifi_seller_mail(
        sender='"メルカリShops" <user@example.com>',
        domain="mercari-shops.com",
        subject="【メルカリShops】購入者から追加の問い合わせを受け付けました",
        summary="买家追问何时发货",
        body="注文番号 : order_ds2_20261203a\nまだ発送されませんか？",
        known_hifi_orders={"order_ds2_20261203a"},
    )

    # 3. 正对照：非 HiFi Shops 商品不误挡
    assert not attention.is_mercari_shops_hifi_seller_mail(
        sender='"メルカリShops" <user@example.com>',
        domain="mercari-shops.com",
        subject="【メルカリShops】「ポケモンカード ナンジャモ SAR」の購入者から新規の問い合わせを受け付けました",
        summary="买家询问卡牌包装方式",
        body="注文番号 : order_tcg_20261205a",
        known_hifi_orders={"order_ds2_20261203a"},
    )

    # 4. 正对照：同域平台安全（2FA / 邮箱验证 / 登录告警）绝不误挡
    assert not attention.is_mercari_shops_hifi_seller_mail(
        sender="noreply@example.com",
        domain="mercari-shops.com",
        subject="Mercari Shops アカウントに 2 段階認証プロセスを追加しました。",
        kind="security",
        known_hifi_orders={"order_ds2_20261203a"},
    )
    assert not attention.is_mercari_shops_hifi_seller_mail(
        sender='"メルカリShops" <user@example.com>',
        domain="mercari-shops.com",
        subject="Mercari Shops のメールアドレスの確認",
        summary="请点击验证您的邮箱地址",
    )
    assert not mail.is_flea_platform_mail(
        "mercari-shops.com",
        "Mercari Shops アカウントに 2 段階認証プロセスを追加しました。",
    )
    assert not mail.is_flea_platform_mail(
        "mercari-shops.com",
        "【メルカリShops】「ポケモンカード ナンジャモ SAR」の購入者から新規の問い合わせを受け付けました",
    )

    # 5. 正对照：个人买入（买家侧，即使买了 HiFi 设备也不误挡）
    assert not attention.is_mercari_shops_hifi_seller_mail(
        sender='"メルカリShops" <user@example.com>',
        domain="mercari-shops.com",
        subject="【メルカリShops】「Fosi Audio DS2 USB DAC ポータブルヘッドホンアンプ」のご購入ありがとうございます",
        summary="在メルカリShops购入Fosi Audio DS2",
        kind="order",
    )
    assert not attention.is_mercari_shops_hifi_seller_mail(
        sender='"メルカリShops" <user@example.com>',
        domain="mercari-shops.com",
        subject="【メルカリShops】「Fosi Audio DS2 USB DAC」の商品が発送されました",
        summary="卖家已发出你购买的商品",
        kind="shipping",
    )


async def _seed_shops_fixture(conn, sealer: Sealer, now: datetime) -> None:
    acct = "owner@example.org"
    await conn.execute(
        "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ($1, $2, 'readonly', 'owner')",
        acct, sealer.seal("tok"),
    )
    rows = [
        # 1. 历史 DS2 下单/发货请求（刻意令 mail_info.order_ref=''，模拟旧存量行；正文含 order_ds2_20261203a）
        (
            "m_ds2_order", now - timedelta(hours=30), "mercari-shops.com",
            '"メルカリShops" <user@example.com>',
            "【メルカリShops】「Fosi Audio DS2 USB DAC ポータブルヘッドホンアンプ 美品」の発送をお願いします。",
            "下記の商品を購入されました。商品の発送をお願いします。\n商品名 : Fosi Audio DS2 USB DAC ポータブルヘッドホンアンプ 美品\n注文番号 : order_ds2_20261203a",
            "shipping", "买家已付款购入Fosi Audio DS2，请安排发货。", "按订单发货给买家。", False, False, "",
        ),
        # 2. DS2 买家催发货（needs_action=False 但 action 非空，复现 12/06 desk_pack 泄漏场景）
        (
            "m_ds2_urge", now - timedelta(hours=3), "mercari-shops.com",
            '"メルカリShops" <user@example.com>',
            "【メルカリShops】「Fosi Audio DS2 USB DAC ポータブルヘッドホンアンプ 美品」の購入者から新規の問い合わせを受け付けました",
            "お取引中の注文に関して、お客さまからの問い合わせを受け付けました。\n注文番号 : order_ds2_20261203a\nいつ頃発送予定でしょうか？",
            "work", "メルカリShops买家催问12月3日所购Fosi Audio DS2何时发货。", "在店铺询价页回复买家预计发货时间。", False, False, "",
        ),
        # 3. 同单无品名后续跟进（标题与摘要均不含 DS2/Fosi/DAC/HiFi，仅正文带 order_ds2_20261203a）
        (
            "m_ds2_followup", now - timedelta(hours=1), "mercari-shops.com",
            '"メルカリShops" <user@example.com>',
            "【メルカリShops】購入者から追加の問い合わせを受け付けました",
            "お客さまから追加の問い合わせを受け付けました。\n注文番号 : order_ds2_20261203a\nまだ発送されていませんか？",
            "work", "メルカリShops买家追加催发货。", "回复买家预计发货时间。", True, True, "",
        ),
        # 4. 正对照：非 HiFi Shops 买家咨询
        (
            "m_non_hifi_shops", now - timedelta(hours=2), "mercari-shops.com",
            '"メルカリShops" <user@example.com>',
            "【メルカリShops】「ポケモンカード ナンジャモ SAR」の購入者から新規の問い合わせを受け付けました",
            "商品名 : ポケモンカード ナンジャモ SAR\n注文番号 : order_tcg_20261205a\nローダー梱包できますか？",
            "work", "メルカリShops买家询问宝可梦卡ナンジャモSAR包装方式。", "回复买家包装说明。", True, False, "order_tcg_20261205a",
        ),
        # 5. 正对照：同域平台安全通知
        (
            "m_shops_security", now - timedelta(hours=2), "mercari-shops.com",
            "noreply@example.com",
            "Mercari Shops アカウントに 2 段階認証プロセスを追加しました。",
            "アカウントに2段階認証プロセスが追加されました。心当たりがない場合はすぐにご確認ください。",
            "security", "Mercari Shops 账号新增了两步验证。", "如非本人操作请立即检查账号安全。", True, True, "",
        ),
        # 6. 正对照：个人买入（买家侧）
        (
            "m_shops_personal_buy", now - timedelta(hours=4), "mercari-shops.com",
            '"メルカリShops" <user@example.com>',
            "【メルカリShops】「Fosi Audio DS2 USB DAC」の商品が発送されました",
            "ご注文いただいた商品が発送されました。到着後、受取評価をお願いします。\n注文番号 : order_personal_9901",
            "shipping", "你在メルカリShops个人购买的Fosi Audio DS2已发货。", "", False, False, "order_personal_9901",
        ),
    ]
    for mid, recv, dom, sender, subj, body, kind, summ, act, needs_act, imp, oref in rows:
        await conn.execute(
            """INSERT INTO mail_messages(id, account, received_at, sender, sender_domain, subject, sealed_body, status, box)
               VALUES ($1, $2, $3, $4, $5, $6, $7, 'done', 'inbox')""",
            mid, acct, recv, sealer.seal(sender), dom, sealer.seal(subj), sealer.seal(body),
        )
        await conn.execute(
            """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action,
                                     needs_action, due, important, action_kind, can_agent_act, order_ref)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, NULL, $10, $11, false, $12)""",
            mid, acct, recv, sealer.seal(sender), dom, kind, sealer.seal(summ), sealer.seal(act),
            needs_act, imp, "human_only" if needs_act else "none", oref,
        )


@pytest.mark.asyncio(loop_scope="session")
async def test_path1_morning_brief_and_desk_pack_suppress_hifi_and_preserve_originals(pool, clean, settings):
    """路径 1：早报 / 晨间带回 / 台面材料 / 候选摘要抑制 DS2 下单、催发货与同单无品名跟进；正对照与主动查原件均保留。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime.now(timezone.utc)
    today_d = now.date()

    async with pool.acquire() as c:
        await _seed_shops_fixture(c, sealer, now)

        # 1) mail.info 默认候选视图（早报/晨间带回消费口）
        cand_items = await mail.info(c, sealer, days=7, todo=False, limit=40)
        cand_ids = {x["id"] for x in cand_items}
        assert "m_ds2_order" not in cand_ids
        assert "m_ds2_urge" not in cand_ids
        assert "m_ds2_followup" not in cand_ids
        assert {"m_non_hifi_shops", "m_shops_security", "m_shops_personal_buy"} <= cand_ids

        # 2) mail.info_today / sense_distill.mail_todo_block（nijika_context.mail_todos 消费口）
        today_pack = await mail.info_today(c, sealer, today_d)
        todo_ids = {mid for g in today_pack["todo"] for mid in g.get("ids") or [g.get("id")]}
        notable_ids = {x["id"] for x in today_pack["notable"]}
        assert not ({"m_ds2_order", "m_ds2_urge", "m_ds2_followup"} & todo_ids)
        assert not ({"m_ds2_order", "m_ds2_urge", "m_ds2_followup"} & notable_ids)
        assert {"m_non_hifi_shops", "m_shops_security"} <= todo_ids

        todo_block = await sense_distill.mail_todo_block(c, sealer, today_d)
        block_blob = " ".join(str(x.get("title") or "") for x in todo_block["todo"])
        assert "DS2" not in block_blob and "追加催发货" not in block_blob
        assert "两步验证" in block_blob or "ナンジャモ" in block_blob

        # 3) desk_pack.build（活态台面与早报材料包）
        pack = await desk_pack.build(pool, sealer, now_dt=now, today_d=today_d)
        recent_ids = {x["id"] for x in pack["mail_recent"]}
        assert not ({"m_ds2_order", "m_ds2_urge", "m_ds2_followup"} & recent_ids)
        assert {"m_non_hifi_shops", "m_shops_security", "m_shops_personal_buy"} <= recent_ids

        # 4) 仅抑制候选：不把订单标已办、不删原件；主动查（include_suppressed / recall / mailbox）仍可找到原件
        db_rows = {
            r["message_id"]: r["done_at"]
            for r in await c.fetch("SELECT message_id, done_at FROM mail_info WHERE message_id = ANY($1::text[])",
                                   ["m_ds2_order", "m_ds2_urge", "m_ds2_followup"])
        }
        assert db_rows == {"m_ds2_order": None, "m_ds2_urge": None, "m_ds2_followup": None}

        all_items = await mail.info(c, sealer, days=7, todo=False, limit=40, include_suppressed=True)
        assert {"m_ds2_order", "m_ds2_urge", "m_ds2_followup"} <= {x["id"] for x in all_items}

        rec = await sense_distill.recall(c, sealer, query="Fosi Audio DS2", domains=["mail"])
        rec_refs = {h["ref"] for h in rec["hits"]}
        assert "mail:m_ds2_order" in rec_refs or "mail:m_ds2_urge" in rec_refs

        mb = await mailbox.aggregate_inbox(c, sealer, q="order_ds2_20261203a")
        mb_ids = {m["id"] for m in mb["messages"]}
        assert {"m_ds2_order", "m_ds2_urge", "m_ds2_followup"} <= mb_ids


@pytest.mark.asyncio(loop_scope="session")
async def test_path2_proactive_reminders_and_events_suppress_hifi_without_blocking_controls(pool, clean, settings):
    """路径 2：主动提醒（event_coalescer 邮件信号/事件流、events.route_pending、邮局 lane）抑制 DS2 与同单跟进，放行正对照。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime.now(timezone.utc)

    async with pool.acquire() as c:
        await _seed_shops_fixture(c, sealer, now)

        # 1) ingest_mail_signal：DS2 下单通知
        r_order = await event_coalescer.ingest_mail_signal(
            c, sealer,
            message_id="sig_ds2_order",
            sender='"メルカリShops" <user@example.com>',
            domain="mercari-shops.com",
            subject="【メルカリShops】「Fosi Audio DS2 USB DAC ポータブルヘッドホンアンプ」の発送をお願いします。",
            summary="买家已付款，请发货（order_ds2_20261203a）。",
            mail_kind="shipping",
            now=now,
        )
        assert r_order["tier"] == "mute"
        assert r_order["disposition"] == "shielded"
        assert r_order["rule_key"] == attention.MERCARI_SHOPS_HIFI_RULE_KEY
        assert r_order["woke_brain"] is False
        assert r_order["inbox_task_id"] is None

        # 2) ingest_mail_signal：DS2 买家催发货（即便含「催发货」高紧急词也不得唤醒）
        r_urge = await event_coalescer.ingest_mail_signal(
            c, sealer,
            message_id="sig_ds2_urge",
            sender='"メルカリShops" <user@example.com>',
            domain="mercari-shops.com",
            subject="【メルカリShops】「Fosi Audio DS2 USB DAC ポータブルヘッドホンアンプ」の購入者から新規の問い合わせを受け付けました",
            summary="买家催发货，询问何时发出。",
            mail_kind="deadline",
            order_ref="order_ds2_20261203a",
            now=now,
        )
        assert r_urge["tier"] == "mute"
        assert r_urge["disposition"] == "shielded"
        assert r_urge["rule_key"] == attention.MERCARI_SHOPS_HIFI_RULE_KEY
        assert r_urge["woke_brain"] is False

        # 3) ingest_mail_signal：同单无品名后续跟进（仅带 order_ds2_20261203a）
        r_follow = await event_coalescer.ingest_mail_signal(
            c, sealer,
            message_id="sig_ds2_followup",
            sender='"メルカリShops" <user@example.com>',
            domain="mercari-shops.com",
            subject="【メルカリShops】購入者から追加の問い合わせを受け付けました",
            summary="买家追问催发货，注文番号 : order_ds2_20261203a",
            mail_kind="work",
            now=now,
        )
        assert r_follow["tier"] == "mute"
        assert r_follow["disposition"] == "shielded"
        assert r_follow["rule_key"] == attention.MERCARI_SHOPS_HIFI_RULE_KEY
        assert r_follow["woke_brain"] is False

        # 4) ingest_mail_signal 正对照：非 HiFi Shops、平台安全、个人买入均放行
        r_non_hifi = await event_coalescer.ingest_mail_signal(
            c, sealer,
            message_id="sig_non_hifi",
            sender='"メルカリShops" <user@example.com>',
            domain="mercari-shops.com",
            subject="【メルカリShops】「ポケモンカード ナンジャモ SAR」の購入者から新規の問い合わせを受け付けました",
            summary="买家询问卡片包装（order_tcg_20261205a）",
            mail_kind="work",
            now=now,
        )
        assert r_non_hifi["tier"] in ("normal", "urgent")
        assert r_non_hifi["disposition"] in ("queued", "dispatched")

        r_sec = await event_coalescer.ingest_mail_signal(
            c, sealer,
            message_id="sig_shops_sec",
            sender="noreply@example.com",
            domain="mercari-shops.com",
            subject="Mercari Shops アカウントに 2 段階認証プロセスを追加しました。",
            summary="账号新增了两步验证，如非本人请检查。",
            mail_kind="security",
            now=now,
        )
        assert r_sec["tier"] in ("normal", "urgent")
        assert r_sec["disposition"] in ("queued", "dispatched")

        r_buy = await event_coalescer.ingest_mail_signal(
            c, sealer,
            message_id="sig_personal_buy",
            sender='"メルカリShops" <user@example.com>',
            domain="mercari-shops.com",
            subject="【メルカリShops】「Fosi Audio DS2 USB DAC」の商品が発送されました",
            summary="你个人购买的设备已发货",
            mail_kind="shipping",
            now=now,
        )
        assert r_buy["tier"] in ("normal", "urgent")
        assert r_buy["disposition"] in ("queued", "dispatched")

        # 5) ingest_event：仅带同订单号的紧急催发货事件也被抑制，非 HiFi 与安全事件照常放行
        ev_follow = await event_coalescer.ingest_event(
            c, sealer,
            source="mail",
            kind="work",
            title="买家催发货 order_ds2_20261203a",
            summary="追加の問い合わせ",
            urgency="urgent",
            dedupe_key="evt:ds2-follow-1",
            now=now,
        )
        assert ev_follow["tier"] == "mute"
        assert ev_follow["disposition"] == "shielded"
        assert ev_follow["rule_key"] == attention.MERCARI_SHOPS_HIFI_RULE_KEY
        assert ev_follow["woke_brain"] is False

        ev_sec = await event_coalescer.ingest_event(
            c, sealer,
            source="mail",
            kind="security",
            title="Mercari Shops アカウントに 2 段階認証プロセスを追加しました。",
            summary="安全提醒",
            urgency="urgent",
            dedupe_key="evt:shops-sec-1",
            now=now,
        )
        assert ev_sec["tier"] == "urgent"
        assert ev_sec["disposition"] == "dispatched"
        assert ev_sec["woke_brain"] is True

        # 6) events.route_pending：直接落进 events 表的同单催发货事件在路由层静音
        ing = await events.ingest(
            c, sealer,
            source="external",
            kind="notice",
            title="【メルカリShops】买家催发货 order_ds2_20261203a",
            payload={"order_ref": "order_ds2_20261203a", "text": "追加の問い合わせ"},
            actor="test",
            urgency="urgent",
        )
        env = events.Env(pool=pool, sealer=sealer, settings=settings)
        await events.route_pending(env, limit=20)
        ev_row = await c.fetchrow("SELECT status, urgency, note FROM events WHERE id=$1", ing["id"])
        assert ev_row["status"] == "ignored"
        assert ev_row["urgency"] == "quiet"

        # 7) mail_triage.resolve_thread_lane：Shops bundle(allow_urgent=True) 下 HiFi 卖家催发货不突破到 focus，平台安全照常突破
        routes = [{"id": 3, "match_type": "domain", "match_value": "mercari-shops.com", "route": "bundle", "allow_urgent": True}]
        lane_hifi, _, _ = mail_triage.resolve_thread_lane(
            routes, [],
            sender='"メルカリShops" <user@example.com>',
            sender_email="user@example.com",
            domain="mercari-shops.com",
            subject="【メルカリShops】「Fosi Audio DS2 USB DAC ポータブルヘッドホンアンプ」の購入者から新規の問い合わせを受け付けました",
            summary="买家询问何时发货",
            action="回复预计发货时间",
            primary_kind="work",
            has_action=True,
        )
        assert lane_hifi == "bundle"

        lane_sec, _, _ = mail_triage.resolve_thread_lane(
            routes, [],
            sender="noreply@example.com",
            sender_email="noreply@example.com",
            domain="mercari-shops.com",
            subject="Mercari Shops アカウントに 2 段階認証プロセスを追加しました。",
            summary="账号新增了两步验证",
            primary_kind="security",
            has_security=True,
        )
        assert lane_sec == "focus"

        # 8) mail_triage.resolve_thread_lane：同单无品名跟进凭 order_ref + known_hifi_orders 也留在 bundle
        lane_follow, _, _ = mail_triage.resolve_thread_lane(
            routes, [],
            sender='"メルカリShops" <user@example.com>',
            sender_email="user@example.com",
            domain="mercari-shops.com",
            subject="【メルカリShops】購入者から追加の問い合わせを受け付けました",
            summary="买家追问何时发货",
            action="回复买家",
            body="注文番号 : order_ds2_20261203a\nまだ発送されませんか？",
            primary_kind="work",
            has_action=True,
            known_hifi_orders={"order_ds2_20261203a"},
        )
        assert lane_follow == "bundle"


def test_cjk_adjacent_ascii_tokens_and_non_hifi_shops_not_whole_domain_muted():
    """复核阻塞项 #2/#3：CJK 紧邻 ASCII 型号/安全词正确识别，且 mercari-shops.com 不整域静音。"""
    # 1) CJK 紧邻 HiFi 型号词（无空格）
    cjk_hifi_subjects = [
        "【メルカリShops】「新品BT20A アンプ」の発送をお願いします。",
        "【メルカリShops】「BT20A黒」の購入者から新規の問い合わせを受け付けました",
        "【メルカリShops】「MC331真空管」の発送をお願いします。",
        "【メルカリShops】「DAC-Q4ブラック」の発送をお願いします。",
        "【メルカリShops】「USB-DAC搭載アンプ」の発送をお願いします。",
        "【メルカリShops】「HiFiオーディオ機材」の発送をお願いします。",
        "【メルカリShops】「FiiO製ポータブル機」の発送をお願いします。",
        "【メルカリShops】「Fosi製DS2」の発送をお願いします。",
        "【メルカリShops】「オーディオ用 DS2」の発送をお願いします。",
    ]
    for subj in cjk_hifi_subjects:
        assert attention.is_mercari_shops_hifi_seller_mail(
            sender='"メルカリShops" <user@example.com>',
            domain="mercari-shops.com",
            subject=subj,
        ), f"应识别 CJK 紧邻 HiFi 词：{subj}"

    # 2) CJK 紧邻安全词（2FA認証 / OTPコード / KYC確認）绝不被误挡
    for sec_subj in (
        "【メルカリShops】2FA認証の設定が変更されました（Fosi Audio DS2）",
        "【メルカリShops】OTPコードのご案内",
        "【メルカリShops】KYC確認のお願い",
    ):
        assert not attention.is_mercari_shops_hifi_seller_mail(
            sender='"メルカリShops" <user@example.com>',
            domain="mercari-shops.com",
            subject=sec_subj,
            known_hifi_orders={"order_ds2_20261203a"},
        ), f"CJK 紧邻安全词不得误挡：{sec_subj}"

    # 3) mercari-shops.com 不再整域落入 is_flea_platform_mail：非 HiFi 发货、买家侧咨询、非标题安全均不被整域静音
    for non_muted_subj in (
        "【メルカリShops】「遊戯王カード」の発送をお願いします。",
        "【メルカリShops】ショップからの返信があります",
        "【メルカリShops】重要なお知らせ",
    ):
        assert not mail.is_flea_platform_mail("mercari-shops.com", non_muted_subj)
        assert mail.classify_action("notice", "需要处理", "去处理", "mercari-shops.com", non_muted_subj)[0] != "none"


@pytest.mark.asyncio(loop_scope="session")
async def test_explicit_allow_rule_overrides_hifi_suppression_on_both_paths(pool, clean, settings):
    """复核阻塞项 #1：用户显式 allow 规则在路径 1（mail.info / desk_pack / backfill）与路径 2（coalescer / lane）均优先生效。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime.now(timezone.utc)
    today_d = now.date()

    async with pool.acquire() as c:
        await _seed_shops_fixture(c, sealer, now)
        # 用户显式添加针对 DS2 的 allow 规则
        await attention.upsert_rule(
            c,
            {
                "kind": "allow",
                "scope": "mail",
                "sender_domain": "mercari-shops.com",
                "keyword": "DS2",
                "note": "用户显式放行 DS2",
            },
        )

        # 路径 1：mail.info 与 desk_pack 均放行命中 allow 的 DS2 邮件，但不影响未命中 allow 的无品名同单跟进
        cand_items = await mail.info(c, sealer, days=7, todo=False, limit=40)
        cand_ids = {x["id"] for x in cand_items}
        assert {"m_ds2_order", "m_ds2_urge"} <= cand_ids
        assert "m_ds2_followup" not in cand_ids

        pack = await desk_pack.build(pool, sealer, now_dt=now, today_d=today_d)
        recent_ids = {x["id"] for x in pack["mail_recent"]}
        assert {"m_ds2_order", "m_ds2_urge"} <= recent_ids

        # backfill 也不得误清命中 allow 的 DS2 待办
        await c.execute("UPDATE mail_info SET needs_action=true, important=true, action_kind='human_only' WHERE message_id='m_ds2_urge'")
        await mail.backfill_action_kinds(c, sealer)
        row_urge = await c.fetchrow("SELECT needs_action, done_at FROM mail_info WHERE message_id='m_ds2_urge'")
        assert row_urge["needs_action"] is True
        assert row_urge["done_at"] is None

        # 路径 2：ingest_mail_signal -> ingest_event 命中 allow 时不得被二次静音
        r_allow = await event_coalescer.ingest_mail_signal(
            c, sealer,
            message_id="sig_ds2_allowed",
            sender='"メルカリShops" <user@example.com>',
            domain="mercari-shops.com",
            subject="【メルカリShops】「Fosi Audio DS2 USB DAC」の購入者から新規の問い合わせを受け付けました",
            summary="买家催发货 Fosi Audio DS2",
            mail_kind="deadline",
            order_ref="order_ds2_20261203a",
            now=now,
        )
        assert r_allow["tier"] in ("normal", "urgent")
        assert r_allow["disposition"] in ("queued", "dispatched")


@pytest.mark.asyncio(loop_scope="session")
async def test_mail_threads_sync_keeps_hifi_and_followup_in_bundle_and_promotes_controls(pool, clean, settings):
    """复核阻塞项 #4：真实 mail_threads.sync_threads 在 mercari-shops.com(bundle, allow_urgent=true) 下
    保持 HiFi 卖家与同单无品名跟进在 bundle，同时放行非 HiFi 店铺与平台安全突破到 focus。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime.now(timezone.utc)

    async with pool.acquire() as c:
        await _seed_shops_fixture(c, sealer, now)
        # 线上实际规则：mercari-shops.com -> bundle + allow_urgent=True（mail_sender_routes 不在全局 TRUNCATE 列表里，测后清理）
        await c.execute("DELETE FROM mail_sender_routes")
        try:
            await c.execute(
                """INSERT INTO mail_sender_routes(match_type, match_value, route, allow_urgent)
                   VALUES ('domain', 'mercari-shops.com', 'bundle', true)"""
            )
            # 让 m_ds2_urge 也带 needs_action=true 以强测 allow_urgent 不会突破
            await c.execute("UPDATE mail_info SET needs_action=true, important=true WHERE message_id='m_ds2_urge'")

            await mail_threads.sync_threads(c, sealer=sealer)
            lanes = {
                r["thread_key"]: r["lane"]
                for r in await c.fetch("SELECT thread_key, lane FROM mail_threads")
            }
            assert lanes["m_ds2_order"] == "bundle"
            assert lanes["m_ds2_urge"] == "bundle"
            assert lanes["m_ds2_followup"] == "bundle"
            assert lanes["m_non_hifi_shops"] == "focus"
            assert lanes["m_shops_security"] == "focus"
        finally:
            await c.execute("DELETE FROM mail_sender_routes")
