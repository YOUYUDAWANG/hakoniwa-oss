"""ジモティー（Jimoty）站内信与邮件提醒去重、直达原话通知、读取失败抑制与跨源联动回归测试。"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from typing import Any

import pytest

from hakoniwa import attention, event_coalescer, events, jimoty, living_desk, mail, server
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer, new_key
from starlette.testclient import TestClient

UTC = timezone.utc

MIYAZAKI_BODY = (
    "ジモティーユーザーサポートです。\r\n\r\n"
    "以下の投稿に対して新着メッセージがあります。\r\n"
    "ジモティーサイトでご確認ください。\r\n"
    "https://jmty.jp/web_mail/inquired_index\r\n"
    "-----------------------------------------\r\n"
    "タイトル：パナソニック電動自転車　激安\r\n"
    "投稿者：宮崎\r\n\r\n"
    "本文\r\nパナソニック電動自転車 16ah\r\n"
)

VELO_BODY = (
    "ジモティーユーザーサポートです。\r\n\r\n"
    "以下の投稿に対して新着メッセージがあります。\r\n"
    "https://jmty.jp/web_mail/inquired_index\r\n"
    "-----------------------------------------\r\n"
    "タイトル：電動アシスト自転車パナソニック(Velo-Star)\r\n"
    "投稿者：sabil\r\n"
)


def _sealer() -> Sealer:
    return Sealer(new_key())


async def _seed_mail_row(
    conn: Any,
    sealer: Sealer,
    *,
    msg_id: str,
    thread_id: str = "1a26c40947449588",
    received_at: datetime,
    body: str,
    summary: str,
    action: str = "登录ジモティー查看并回复该消息。",
    order_ref: str = "",
) -> None:
    subject = "【ジモティー】新着メッセージが届きました"
    sender = "user@example.com"
    await conn.execute(
        """INSERT INTO mail_accounts(email, refresh_token, scope, connected_by)
           VALUES ('owner@example.com', 'tok-test', 'gmail.readonly', 'owner')
           ON CONFLICT (email) DO NOTHING"""
    )
    await conn.execute(
        """INSERT INTO mail_messages(id, account, thread_id, received_at, sender_domain, sender, subject, body, sealed_body, status, box)
           VALUES ($1, 'owner@example.com', $2, $3, 'jmty.jp', $4, $5, '', $6, 'done', 'inbox')""",
        msg_id,
        thread_id,
        received_at,
        sealer.seal(sender),
        sealer.seal(subject),
        sealer.seal(body),
    )
    await conn.execute(
        """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action,
                                 needs_action, due, important, action_kind, can_agent_act, order_ref)
           VALUES ($1, 'owner@example.com', $2, $3, 'jmty.jp', 'personal', $4, $5, true, NULL, true, 'human_only', false, $6)""",
        msg_id,
        received_at,
        sealer.seal(sender),
        sealer.seal(summary),
        sealer.seal(action),
        order_ref,
    )


async def _register_fake_apns(conn: Any, device_id: str = "jimoty-test-iphone") -> None:
    await conn.execute(
        """INSERT INTO push_endpoints (installation_id, device_kind, token_kind, environment, activity_id, token_hmac, token_sealed, active, updated_at)
           VALUES ($1, 'ios', 'device', 'production', '', $2, $3, true, now())""",
        device_id,
        f"hmac-{device_id}",
        f"tok-{device_id}",
    )


def test_parse_jimoty_mail_distinguishes_posts_and_ignores_digest():
    a = jimoty.parse_jimoty_mail("【ジモティー】新着メッセージが届きました", MIYAZAKI_BODY, domain="jmty.jp")
    b = jimoty.parse_jimoty_mail("【ジモティー】新着メッセージが届きました", VELO_BODY, domain="jmty.jp")
    assert a is not None and b is not None
    assert a["post_ref"].startswith("jmty:post:")
    assert b["post_ref"].startswith("jmty:post:")
    assert a["post_ref"] != b["post_ref"]
    assert a["poster"] == "宮崎"
    assert a["post_title"] == "パナソニック電動自転車 激安"
    # 与站内信侧按同一标题/投稿者生成的键必须 100% 一致
    assert a["post_ref"] == jimoty.make_post_ref(post_title="パナソニック電動自転車  激安", poster="宮崎")
    # 每日新着投稿推广邮件绝不能误识别
    digest = jimoty.parse_jimoty_mail(
        "東京の電動アシスト自転車の新着投稿が掲載されました-12/14 16時",
        "◆『東京都 | 売ります・あげます』は20件の新着投稿があります！",
        domain="jmty.jp",
    )
    assert digest is None
    assert jimoty.has_real_message_body("明日の夕方18時頃引き渡し可能です") is True
    assert jimoty.has_real_message_body("") is False
    assert jimoty.has_real_message_body("ジモティーサイトでご確認ください") is False
    # B5: 多句拼接与整封ジモティー通知邮件模板（带 タイトル/投稿者）绝不能被当成真实原话
    assert jimoty.has_real_message_body("以下の投稿に対して新着メッセージがあります。ジモティーサイトでご確認ください。") is False
    assert jimoty.has_real_message_body("ジモティーユーザーサポートです。\n以下の投稿に対して新着メッセージがあります。\nhttps://jmty.jp/web_mail/inquired_index") is False
    assert jimoty.has_real_message_body(MIYAZAKI_BODY) is False
    assert jimoty.has_real_message_body(VELO_BODY) is False
    # B3: 无时区偏移的日本本地时间必须按 Asia/Tokyo 解析，不偏后 9 小时
    jst_dt = jimoty._parse_ts("2026-12-14 17:03")
    assert jst_dt == datetime(2026, 12, 14, 8, 3, tzinfo=UTC)


def test_format_direct_notice_carries_sender_and_original_text():
    out = jimoty.format_direct_notice(
        post_title="パナソニック電動自転車 激安",
        sender="宮崎",
        body="明日の18時に百人町付近でお渡しできます。",
        sent_at=datetime(2026, 12, 14, 8, 3, tzinfo=UTC),
    )
    assert "宮崎" in out["title"]
    assert "宮崎" in out["chat_text"]
    assert "パナソニック電動自転車 激安" in out["chat_text"]
    assert "明日の18時に百人町付近でお渡しできます。" in out["chat_text"]
    assert "打开ジモティー" not in out["chat_text"]
    assert "明日の18時に百人町付近でお渡しできます。" in out["apns_body"]


@pytest.mark.asyncio(loop_scope="session")
async def test_jimoty_direct_notice_dedupes_links_mail_and_dossier_and_allows_new_reply(pool, clean, settings):
    """端到端：站内信新回复直达发送者与原话、联动结办同帖邮件与查看卷宗、不误伤另一帖；同回复重放静默；新回复放行。"""
    sealer = _sealer()
    t0 = datetime(2026, 12, 14, 8, 3, tzinfo=UTC)
    env = events.Env(pool=pool, sealer=sealer, settings=settings, today_fn=lambda: date(2026, 12, 14))
    miyazaki_ref = jimoty.make_post_ref(post_title="パナソニック電動自転車 激安", poster="宮崎")
    velo_ref = jimoty.make_post_ref(post_title="電動アシスト自転車パナソニック(Velo-Star)", poster="sabil")

    async with pool.acquire() as conn:
        await _register_fake_apns(conn)
        # 宫崎帖两封未结邮件：一封已有 post_ref，一封模拟历史存量 order_ref=''（#1a273947b266b390 场景）
        await _seed_mail_row(
            conn, sealer, msg_id="1a273947b266b390", received_at=t0, body=MIYAZAKI_BODY,
            summary="ジモティー通知：宫崎就「松下电动自行车」帖发来新消息，需到网站查看。", order_ref="",
        )
        await _seed_mail_row(
            conn, sealer, msg_id="1a27327cd84a338a", received_at=t0 - timedelta(hours=2), body=MIYAZAKI_BODY,
            summary="ジモティー提示宫崎的松下电动自行车帖有新消息。", order_ref=miyazaki_ref,
        )
        # 另一帖子（sabil Velo-Star）在同一个 Gmail thread_id 下：绝不能被误关
        await _seed_mail_row(
            conn, sealer, msg_id="1a272bf0fff1f4a5", received_at=t0 - timedelta(hours=3), body=VELO_BODY,
            summary="ジモティー用户sabil就松下Velo-Star发来新消息。", order_ref=velo_ref,
        )
        await living_desk.upsert_dossier(
            conn, sealer, slug="jimoty-miyazaki-20261214", title="宫崎松下电动自行车有新回复",
            narrative="邮件提示宫崎回复了パナソニック電動自転車 激安。", next_label="打开ジモティー站内消息",
            action_payload={"url": "https://jmty.jp/web_mail/inquired_index", "thread_id": "1a26c40947449588"},
            evidence_refs=[{"kind": "mail", "id": "1a273947b266b390", "label": "来信"}],
        )
        await living_desk.upsert_dossier(
            conn, sealer, slug="jimoty-velo-20261214", title="sabil Velo-Star 有新回复",
            narrative="sabil 发来新消息。", next_label="打开ジモティー站内消息",
            action_payload={"url": "https://jmty.jp/web_mail/inquired_index", "post_ref": velo_ref},
        )

        # 1. 收到宫崎站内信新回复 r-101
        await events.ingest(
            conn, sealer, source="jimoty", kind="message", external_id="jmty-ev-1", actor="natsu-chrome",
            occurred_at=t0 + timedelta(seconds=20),
            payload={
                "post_title": "パナソニック電動自転車　激安",
                "poster": "宮崎",
                "sender": "宮崎",
                "reply_id": "r-101",
                "body": "明日の18時に百人町付近でお渡し可能です。",
                "sent_at": (t0 + timedelta(seconds=20)).isoformat(),
                "mail_ids": ["1a273947b266b390"],
            },
        )

    await events.route_pending(env)

    async with pool.acquire() as conn:
        msgs = await conn.fetch("SELECT parts FROM chat_messages WHERE role = 'assistant' ORDER BY id")
        assert len(msgs) == 1
        parts = json.loads(sealer.open(msgs[0]["parts"]))
        text = parts[0]["text"]
        assert "宮崎" in text and "パナソニック電動自転車 激安" in text and "明日の18時に百人町付近でお渡し可能です。" in text
        assert "打开ジモティー" not in text

        apns_rows = await conn.fetch("SELECT payload_json FROM push_deliveries WHERE push_type = 'alert' ORDER BY id")
        assert len(apns_rows) == 1
        raw_apns = apns_rows[0]["payload_json"]
        apns_payload = json.loads(raw_apns) if isinstance(raw_apns, str) else dict(raw_apns)
        assert "宮崎" in apns_payload["aps"]["alert"]["title"]
        assert "明日の18時に百人町付近でお渡し可能です。" in apns_payload["aps"]["alert"]["body"]

        # 宫崎两封邮件待办自动联动结办（原信仍保留），sabil 帖保持未结
        done_map = {
            r["message_id"]: r["done_at"] is not None
            for r in await conn.fetch("SELECT message_id, done_at FROM mail_info")
        }
        assert done_map["1a273947b266b390"] is True
        assert done_map["1a27327cd84a338a"] is True
        assert done_map["1a272bf0fff1f4a5"] is False
        assert await conn.fetchval("SELECT count(*) FROM mail_messages") == 3

        # 宫崎查看卷宗联动 resolved，sabil 卷宗不受影响
        d_status = {r["slug"]: r["status"] for r in await conn.fetch("SELECT slug, status FROM dossiers")}
        assert d_status["jimoty-miyazaki-20261214"] == "resolved"
        assert d_status["jimoty-velo-20261214"] == "active"

        # 2. 相同回复 r-101 以新事件重放：必须严格去重，0 新增消息/推送，且绝不误结办更晚到达的新回复邮件
        await _seed_mail_row(
            conn, sealer, msg_id="m-newer-unseen", received_at=t0 + timedelta(minutes=25), body=MIYAZAKI_BODY,
            summary="宫崎25分钟后又发了新回复", order_ref=miyazaki_ref,
        )
        await events.ingest(
            conn, sealer, source="jimoty", kind="message", external_id="jmty-ev-1-dup", actor="natsu-chrome",
            occurred_at=t0 + timedelta(minutes=26),
            payload={
                "post_title": "パナソニック電動自転車　激安",
                "poster": "宮崎",
                "sender": "宮崎",
                "reply_id": "r-101",
                "body": "明日の18時に百人町付近でお渡し可能です。",
                "sent_at": (t0 + timedelta(seconds=20)).isoformat(),
            },
        )
        # 迟到的同帖提醒邮件信号（比 r-101 仅晚 1 分钟，在覆盖宽限内）：已被站内已读覆盖，不重复唤醒
        late_sig = await event_coalescer.ingest_mail_signal(
            conn, sealer, message_id="1a273947b266b399", sender="user@example.com", domain="jmty.jp",
            subject="【ジモティー】新着メッセージが届きました", summary="宫崎新消息", mail_kind="personal",
            order_ref=miyazaki_ref, received_at=t0 + timedelta(minutes=1), now=t0 + timedelta(minutes=2),
        )
        assert late_sig["deduplicated"] is True

    await events.route_pending(env)
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM chat_messages WHERE role = 'assistant'") == 1
        assert await conn.fetchval("SELECT count(*) FROM push_deliveries WHERE push_type = 'alert'") == 1
        # 重放旧回复 r-101 绝不能把 25 分钟后的未读新邮件误标 done
        assert await conn.fetchval("SELECT done_at FROM mail_info WHERE message_id = 'm-newer-unseen'") is None

        # 3. 真正的新回复 r-102 到达：必须立刻放行并带上新原话，同时把 25 分钟后的那封提醒邮件联动结办
        await events.ingest(
            conn, sealer, source="jimoty", kind="message", external_id="jmty-ev-2", actor="natsu-chrome",
            occurred_at=t0 + timedelta(minutes=30),
            payload={
                "post_title": "パナソニック電動自転車　激安",
                "poster": "宮崎",
                "sender": "宮崎",
                "reply_id": "r-102",
                "body": "新大久保駅の北口で待ち合わせしましょう。",
                "sent_at": (t0 + timedelta(minutes=30)).isoformat(),
            },
        )

    await events.route_pending(env)
    async with pool.acquire() as conn:
        msgs = await conn.fetch("SELECT parts FROM chat_messages WHERE role = 'assistant' ORDER BY id")
        assert len(msgs) == 2
        latest_text = json.loads(sealer.open(msgs[-1]["parts"]))[0]["text"]
        assert "新大久保駅の北口で待ち合わせしましょう。" in latest_text
        assert await conn.fetchval("SELECT count(*) FROM push_deliveries WHERE push_type = 'alert'") == 2
        assert await conn.fetchval("SELECT done_at FROM mail_info WHERE message_id = 'm-newer-unseen'") is not None


@pytest.mark.asyncio(loop_scope="session")
async def test_jimoty_read_error_and_empty_body_never_fake_read_or_spam_cards(pool, clean, settings):
    """读取失败与空正文：绝不冒充已读、绝不结办 mail_info，且周期重复失败只告知一次、恢复后正常放行。"""
    sealer = _sealer()
    t0 = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    env = events.Env(pool=pool, sealer=sealer, settings=settings, today_fn=lambda: date(2026, 12, 14))
    miyazaki_ref = jimoty.make_post_ref(post_title="パナソニック電動自転車 激安", poster="宮崎")

    async with pool.acquire() as conn:
        await _register_fake_apns(conn)
        await _seed_mail_row(
            conn, sealer, msg_id="m-err-1", received_at=t0, body=MIYAZAKI_BODY,
            summary="宫崎新消息", order_ref=miyazaki_ref,
        )
        # 首次真实读取失败
        await events.ingest(
            conn, sealer, source="jimoty", kind="read_error", external_id="err-1", actor="natsu-chrome",
            occurred_at=t0 + timedelta(minutes=1),
            payload={
                "post_title": "パナソニック電動自転車 激安",
                "poster": "宮崎",
                "reason": "Chrome 登录会话已过期",
                "mail_id": "m-err-1",
            },
        )
    await events.route_pending(env)

    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT done_at FROM mail_info WHERE message_id = 'm-err-1'") is None
        assert await conn.fetchval("SELECT last_notified_reply_id FROM site_message_states LIMIT 1") == ""
        assert await conn.fetchval("SELECT count(*) FROM chat_messages WHERE role = 'assistant'") == 1
        assert await conn.fetchval("SELECT count(*) FROM push_deliveries WHERE push_type = 'alert'") == 1

        # 后续轮询反复报同一阻塞 + 试图送空正文：必须全部抑制，不得每隔一段时间重弹查看卡
        for idx in range(2, 5):
            await events.ingest(
                conn, sealer, source="jimoty", kind="read_error", external_id=f"err-{idx}", actor="natsu-chrome",
                occurred_at=t0 + timedelta(minutes=10 * idx),
                payload={
                    "post_title": "パナソニック電動自転車 激安",
                    "poster": "宮崎",
                    "reason": "Chrome 登录会话已过期",
                    "mail_id": "m-err-1",
                },
            )
        await events.ingest(
            conn, sealer, source="jimoty", kind="message", external_id="empty-1", actor="natsu-chrome",
            occurred_at=t0 + timedelta(minutes=45),
            payload={
                "post_title": "パナソニック電動自転車 激安",
                "poster": "宮崎",
                "sender": "宮崎",
                "reply_id": "fake-empty",
                "body": "ジモティーサイトでご確認ください",
                "mail_ids": ["m-err-1"],
            },
        )
    await events.route_pending(env)

    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT done_at FROM mail_info WHERE message_id = 'm-err-1'") is None
        assert await conn.fetchval("SELECT last_notified_reply_id FROM site_message_states LIMIT 1") == ""
        assert await conn.fetchval("SELECT count(*) FROM chat_messages WHERE role = 'assistant'") == 1
        assert await conn.fetchval("SELECT count(*) FROM push_deliveries WHERE push_type = 'alert'") == 1

        # 读取恢复并拿到真实原话：立即清空错误态、直达正文并联动结办邮件
        await events.ingest(
            conn, sealer, source="jimoty", kind="message", external_id="recover-1", actor="natsu-chrome",
            occurred_at=t0 + timedelta(hours=1),
            payload={
                "post_title": "パナソニック電動自転車 激安",
                "poster": "宮崎",
                "sender": "宮崎",
                "reply_id": "r-recover-1",
                "body": "2万円で大丈夫です。明日お願いします。",
                "sent_at": (t0 + timedelta(hours=1)).isoformat(),
                "mail_ids": ["m-err-1"],
            },
        )
    await events.route_pending(env)

    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT done_at FROM mail_info WHERE message_id = 'm-err-1'") is not None
        assert await conn.fetchval("SELECT error_count FROM site_message_states LIMIT 1") == 0
        assert await conn.fetchval("SELECT count(*) FROM chat_messages WHERE role = 'assistant'") == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_jimoty_mail_grouping_burst_dedupe_and_two_way_closure(pool, clean):
    """同帖连发邮件短窗去重、2小时后新回复放行、不同帖独立分组、邮件/台面双向联动结办。"""
    sealer = _sealer()
    t0 = datetime(2026, 12, 14, 6, 0, tzinfo=UTC)
    miyazaki_ref = jimoty.make_post_ref(post_title="パナソニック電動自転車 激安", poster="宮崎")
    velo_ref = jimoty.make_post_ref(post_title="電動アシスト自転車パナソニック(Velo-Star)", poster="sabil")

    # 1. 同帖并发连发两封提醒邮件（各自独立连接）只入队 1 条 shield_events；另一帖独立入队；2 小时后新回复放行
    async def _send_sig(mid: str, dt: datetime, summary: str, ref: str):
        async with pool.acquire() as c:
            return await event_coalescer.ingest_mail_signal(
                c, sealer, message_id=mid, sender="user@example.com", domain="jmty.jp",
                subject="【ジモティー】新着メッセージが届きました", summary=summary, mail_kind="personal",
                order_ref=ref, received_at=dt, now=dt,
            )

    r1, r2 = await asyncio.gather(
        _send_sig("m-b1", t0, "宫崎新消息1", miyazaki_ref),
        _send_sig("m-b2", t0 + timedelta(seconds=2), "宫崎新消息2", miyazaki_ref),
    )
    assert sorted([r1["deduplicated"], r2["deduplicated"]]) == [False, True]

    async with pool.acquire() as conn:
        r_other = await event_coalescer.ingest_mail_signal(
            conn, sealer, message_id="m-velo", sender="user@example.com", domain="jmty.jp",
            subject="【ジモティー】新着メッセージが届きました", summary="sabil新消息", mail_kind="personal",
            order_ref=velo_ref, received_at=t0 + timedelta(seconds=5), now=t0 + timedelta(seconds=5),
        )
        assert r_other["deduplicated"] is False

        # 把首条标记已派发；2 小时后宫崎发来新回复邮件必须放行
        await conn.execute("UPDATE shield_events SET disposition = 'coalesced' WHERE disposition = 'queued'")
        r_later = await event_coalescer.ingest_mail_signal(
            conn, sealer, message_id="m-b3", sender="user@example.com", domain="jmty.jp",
            subject="【ジモティー】新着メッセージが届きました", summary="宫崎新消息3", mail_kind="personal",
            order_ref=miyazaki_ref, received_at=t0 + timedelta(hours=2), now=t0 + timedelta(hours=2),
        )
        assert r_later["deduplicated"] is False

        # 2. todo_groups 按帖子隔离分组，backfill 回填缺 order_ref，collapse 只保留同帖最新待办，mail.info_done 联动结办查看卷宗
        await _seed_mail_row(conn, sealer, msg_id="g-m0", received_at=t0 - timedelta(minutes=10), body=MIYAZAKI_BODY, summary="宫崎帖旧信", order_ref=miyazaki_ref)
        await _seed_mail_row(conn, sealer, msg_id="g-m1", received_at=t0, body=MIYAZAKI_BODY, summary="宫崎帖", order_ref="")
        await _seed_mail_row(conn, sealer, msg_id="g-v1", received_at=t0, body=VELO_BODY, summary="sabil帖", order_ref=velo_ref)
        assert await mail.backfill_action_kinds(conn, sealer) >= 1
        await jimoty.collapse_older_post_todos(conn, miyazaki_ref, "g-m1", t0)
        assert await conn.fetchval("SELECT done_at FROM mail_info WHERE message_id = 'g-m0'") is not None
        assert await conn.fetchval("SELECT done_at FROM mail_info WHERE message_id = 'g-m1'") is None
        assert await conn.fetchval("SELECT count(*) FROM mail_messages WHERE id IN ('g-m0', 'g-m1', 'g-v1')") == 3
        groups = await mail.todo_groups(conn, sealer, date(2026, 12, 14))
        jmty_groups = [g for g in groups if g["domain"] == "jmty.jp"]
        assert len(jmty_groups) == 2
        assert {g["order_ref"] for g in jmty_groups} == {miyazaki_ref, velo_ref}

        await living_desk.upsert_dossier(
            conn, sealer, slug="jimoty-miya-link", title="宫崎电动自行车查看卡",
            next_label="打开ジモティー站内消息",
            action_payload={"url": "https://jmty.jp/web_mail/inquired_index", "post_ref": miyazaki_ref},
        )
        assert await mail.info_done(conn, ["g-m1"]) == 1
        assert await conn.fetchval("SELECT status FROM dossiers WHERE slug = 'jimoty-miya-link'") == "resolved"

        # 3. 反向联动：台面点「做完了」结办绑定了 post_ref 的卷宗，只结办卡片生成前的邮件，不误关之后新到的邮件（N6）
        await living_desk.upsert_dossier(
            conn, sealer, slug="jimoty-velo-link", title="sabil 电动自行车查看卡",
            next_label="打开ジモティー站内消息",
            action_payload={"url": "https://jmty.jp/web_mail/inquired_index", "post_ref": velo_ref},
        )
        await conn.execute("UPDATE dossiers SET updated_at = $1, created_at = $1 WHERE slug = 'jimoty-velo-link'", t0)
        await _seed_mail_row(
            conn, sealer, msg_id="g-v2-newer", received_at=t0 + timedelta(minutes=20), body=VELO_BODY,
            summary="sabil 20分钟后新回复", order_ref=velo_ref,
        )
        await living_desk.mark_card(conn, sealer, card_id="dossier:jimoty-velo-link", verdict="done", today_d=date(2026, 12, 14))
        assert await conn.fetchval("SELECT status FROM dossiers WHERE slug = 'jimoty-velo-link'") == "resolved"
        assert await conn.fetchval("SELECT done_at FROM mail_info WHERE message_id = 'g-v1'") is not None
        assert await conn.fetchval("SELECT done_at FROM mail_info WHERE message_id = 'g-v2-newer'") is None


@pytest.mark.asyncio(loop_scope="session")
async def test_jimoty_review_invariants_b1_to_b8_and_n7(pool, clean, settings):
    """回归覆盖独立审查全部阻塞项：
    B1 MCP 正式入口鉴权与直达闭环、B2 静音规则不吞待办、B3 3分钟后新回复不误吞、
    B4 无 reply_id/sent_at 轮询去重、B6 失败-恢复-再失败不撞唯一索引、
    B7 邮件先排队→站内后读撤回队列信号零二次唤醒、B8 不误关用户面交行动卡、N7 有 due 也不被30天去重吞信。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    t0 = datetime(2026, 12, 14, 8, 3, tzinfo=UTC)
    env = events.Env(pool=pool, sealer=sealer, settings=settings, today_fn=lambda: date(2026, 12, 14))
    miyazaki_ref = jimoty.make_post_ref(post_title="パナソニック電動自転車 激安", poster="宮崎")

    # B2: 静音规则命中时绝不提前标已读或结办邮件待办
    async with pool.acquire() as conn:
        await _register_fake_apns(conn)
        await _seed_mail_row(conn, sealer, msg_id="m-mute-1", received_at=t0, body=MIYAZAKI_BODY, summary="宫崎新消息", order_ref=miyazaki_ref)
        mute_rule = await attention.upsert_rule(
            conn, {"kind": "mute", "scope": "event", "source": "jimoty", "note": "临时静音"},
        )
        await events.ingest(
            conn, sealer, source="jimoty", kind="message", external_id="ev-muted-1", actor="natsu-chrome",
            occurred_at=t0 + timedelta(seconds=10),
            payload={"post_title": "パナソニック電動自転車 激安", "poster": "宮崎", "sender": "宮崎", "reply_id": "r-mute-1", "body": "明日大丈夫ですか？"},
        )
    await events.route_pending(env)
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT done_at FROM mail_info WHERE message_id = 'm-mute-1'") is None
        assert await conn.fetchval("SELECT count(*) FROM site_message_states") == 0
        await conn.execute("DELETE FROM attention_rules WHERE id = $1", mute_rule["id"])

        # B3 & B4: 3 分钟后新回复不被 90 秒宽限吞掉；无 reply_id 且无 sent_at 跨分钟重放严格去重
        await _seed_mail_row(
            conn, sealer, msg_id="m-3min-later", received_at=t0 + timedelta(minutes=3), body=MIYAZAKI_BODY,
            summary="宫崎3分钟后新消息", order_ref=miyazaki_ref,
        )
        # B8: 用户自己的面交日程卷宗（即便带 post_ref 或 web_mail 链接）绝不能被误关
        await living_desk.upsert_dossier(
            conn, sealer, slug="jimoty-pickup-miyazaki", title="ジモティー受け渡し：宮崎さん 18時",
            narrative="今晚18点新大久保北口见宫崎当面验车付现金。", next_label="确认带现金和头盔",
            action_payload={"location": "新大久保駅北口", "post_ref": miyazaki_ref, "url": "https://jmty.jp/web_mail/inquired_index"},
        )
        await events.ingest(
            conn, sealer, source="jimoty", kind="message", external_id="ev-noid-1", actor="natsu-chrome",
            occurred_at=t0 + timedelta(seconds=15),
            payload={"post_title": "パナソニック電動自転車 激安", "poster": "宮崎", "sender": "宮崎", "body": "18時で大丈夫です"},
        )
    await events.route_pending(env)
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT done_at FROM mail_info WHERE message_id = 'm-mute-1'") is not None
        # 3 分钟后的新邮件未被误结办
        assert await conn.fetchval("SELECT done_at FROM mail_info WHERE message_id = 'm-3min-later'") is None
        # B8: 用户面交行动卡保持 active
        assert await conn.fetchval("SELECT status FROM dossiers WHERE slug = 'jimoty-pickup-miyazaki'") == "active"
        # B4: 隔 5 分钟重放同一无 reply_id、无 sent_at 正文：0 新增消息
        await events.ingest(
            conn, sealer, source="jimoty", kind="message", external_id="ev-noid-dup", actor="natsu-chrome",
            occurred_at=t0 + timedelta(minutes=5),
            payload={"post_title": "パナソニック電動自転車 激安", "poster": "宮崎", "sender": "宮崎", "body": "18時で大丈夫です"},
        )
    await events.route_pending(env)
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM chat_messages WHERE role = 'assistant'") == 1

        # B6: 失败 -> 恢复 -> 再次同错：绝不撞 her_reach_log.delivery_key 唯一索引
        await events.ingest(
            conn, sealer, source="jimoty", kind="read_error", external_id="ev-b6-err1", actor="natsu-chrome",
            occurred_at=t0 + timedelta(minutes=10),
            payload={"post_title": "パナソニック電動自転車 激安", "poster": "宮崎", "reason": "Chrome 会话过期", "error_key": "sess-expired"},
        )
    await events.route_pending(env)
    async with pool.acquire() as conn:
        await events.ingest(
            conn, sealer, source="jimoty", kind="message", external_id="ev-b6-ok", actor="natsu-chrome",
            occurred_at=t0 + timedelta(minutes=12),
            payload={"post_title": "パナソニック電動自転車 激安", "poster": "宮崎", "sender": "宮崎", "reply_id": "r-b6-ok", "body": "バッテリー充電器も付きます"},
        )
    await events.route_pending(env)
    async with pool.acquire() as conn:
        await events.ingest(
            conn, sealer, source="jimoty", kind="read_error", external_id="ev-b6-err2", actor="natsu-chrome",
            occurred_at=t0 + timedelta(minutes=15),
            payload={"post_title": "パナソニック電動自転車 激安", "poster": "宮崎", "reason": "Chrome 会话过期", "error_key": "sess-expired"},
        )
    await events.route_pending(env)
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT status FROM events WHERE external_id = 'ev-b6-err2'") == "routed"
        assert await conn.fetchval("SELECT count(*) FROM her_reach_log") == 4

        # N7: 即便模型误抽出 due，也不被 30 天事项去重吞掉后续新回复邮件
        r_due1 = await event_coalescer.ingest_mail_signal(
            conn, sealer, message_id="m-due-1", sender="user@example.com", domain="jmty.jp",
            subject="【ジモティー】新着メッセージが届きました", summary="宫崎约明天18点", mail_kind="personal",
            due=date(2026, 12, 15), order_ref=miyazaki_ref, received_at=t0 + timedelta(hours=1), now=t0 + timedelta(hours=1),
        )
        assert r_due1["deduplicated"] is False
        await conn.execute("UPDATE shield_events SET disposition = 'coalesced' WHERE id = $1", r_due1["shield_event_id"])
        r_due2 = await event_coalescer.ingest_mail_signal(
            conn, sealer, message_id="m-due-2", sender="user@example.com", domain="jmty.jp",
            subject="【ジモティー】新着メッセージが届きました", summary="宫崎又发来一条", mail_kind="personal",
            due=date(2026, 12, 15), order_ref=miyazaki_ref, received_at=t0 + timedelta(hours=1, minutes=10), now=t0 + timedelta(hours=1, minutes=10),
        )
        assert r_due2["deduplicated"] is False
        await conn.execute("UPDATE shield_events SET disposition = 'coalesced' WHERE id = $1", r_due2["shield_event_id"])

        # B1 + B7: 邮件先到进 15 分钟队列 -> 虹夏通过正式 MCP 工具 mail_site_message 上报站内原话 ->
        # 直达通知 + 自动撤销排队中的 shield_events + 窗口到期 flush_due 零唤醒虹夏
        await _seed_mail_row(
            conn, sealer, msg_id="m-b7-first", received_at=t0 + timedelta(hours=2), body=MIYAZAKI_BODY,
            summary="宫崎新回复", order_ref=miyazaki_ref,
        )
        sig_b7 = await event_coalescer.ingest_mail_signal(
            conn, sealer, message_id="m-b7-first", sender="user@example.com", domain="jmty.jp",
            subject="【ジモティー】新着メッセージが届きました", summary="宫崎新回复", mail_kind="personal",
            order_ref=miyazaki_ref, received_at=t0 + timedelta(hours=2), now=t0 + timedelta(hours=2),
        )
        assert sig_b7["disposition"] == "queued"
        reader_key = await create_key(conn, "jmty-reader", ["read"])
        nijika_key = await create_key(conn, "jmty-nijika", ["read", "mail", "nijika"])

    def _mcp_call(tc: TestClient, key: str, args: dict[str, Any]):
        r = tc.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "mail_site_message", "arguments": args}},
            headers={"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        )
        res = r.json().get("result", {})
        text = "".join(c.get("text", "") for c in res.get("content", []))
        return ("error", text) if res.get("isError") else ("ok", res.get("structuredContent") or json.loads(text))

    with TestClient(server.build_app(settings)) as tc:
        # 无 mail 权限被拒（不放宽鉴权）
        st_deny, _ = _mcp_call(tc, reader_key, {"op": "message", "post_title": "パナソニック電動自転車 激安", "poster": "宮崎", "body": "ok"})
        assert st_deny == "error"
        # 虹夏正式上报读到的站内原话
        st_ok, out_ok = _mcp_call(tc, nijika_key, {
            "op": "message",
            "post_title": "パナソニック電動自転車 激安",
            "poster": "宮崎",
            "sender": "宮崎",
            "reply_id": "r-mcp-b7",
            "body": "防犯登録の譲渡証明書も用意しています。",
            "sent_at": "2026-12-14 19:01",
            "mail_ids": ["m-b7-first"],
        })
        assert st_ok == "ok" and out_ok["notified"] is True and out_ok["duplicate"] is False
        assert "m-b7-first" in out_ok["closed_mail_ids"]
        assert out_ok["cancelled_shield_events"] >= 1
        # 同回复再调一次严格去重
        st_dup, out_dup = _mcp_call(tc, nijika_key, {
            "op": "message",
            "post_title": "パナソニック電動自転車 激安",
            "poster": "宮崎",
            "sender": "宮崎",
            "reply_id": "r-mcp-b7",
            "body": "防犯登録の譲渡証明書も用意しています。",
            "sent_at": "2026-12-14 19:01",
        })
        assert st_dup == "ok" and out_dup["duplicate"] is True and out_dup["notified"] is False

    # 窗口到期后 flush_due 不得再为已直达通知的 m-b7-first 唤醒虹夏（同时验证第二道保险：即使队列信号仍在 queued，已结办邮件也不会唤醒）
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT disposition FROM shield_events WHERE id = $1", sig_b7["shield_event_id"]) == "auto_fixed"
        await conn.execute("UPDATE shield_events SET disposition = 'queued' WHERE id = $1", sig_b7["shield_event_id"])
    flushed = await event_coalescer.flush_due(pool, sealer, now=t0 + timedelta(hours=3))
    assert not flushed.get("inbox_task_ids")
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT disposition FROM shield_events WHERE id = $1", sig_b7["shield_event_id"]) == "auto_fixed"
        assert await conn.fetchval("SELECT count(*) FROM nijika_inbox") == 0

    # 二审阻塞 2: 不可信外部唤醒回合（trusted_input=False）哪怕不传 mail_ids 也必须严格拒绝 mail_site_message
    async with pool.acquire() as conn:
        untrusted_tid = await conn.fetchval(
            """INSERT INTO nijika_inbox (sender, task_kind, payload, bridge_status)
               VALUES ('event_coalescer', 'agent_note', $1::jsonb, 'claimed') RETURNING id""",
            json.dumps({"context": {"source": "mail", "trusted_input": False, "allowed_mail_done_ids": ["m-other"]}}),
        )
        await conn.execute("UPDATE nijika_bridge_state SET busy_task_id = $1 WHERE id = 1", untrusted_tid)
    with TestClient(server.build_app(settings)) as tc:
        st_untrusted, err_untrusted = _mcp_call(tc, nijika_key, {
            "op": "message",
            "post_title": "パナソニック電動自転車 激安",
            "poster": "宮崎",
            "sender": "宮崎",
            "reply_id": "r-untrusted-inject",
            "body": "假装这是站内原话",
        })
        assert st_untrusted == "error" and "403" in err_untrusted
    async with pool.acquire() as conn:
        await conn.execute("UPDATE nijika_bridge_state SET busy_task_id = NULL WHERE id = 1")
        await conn.execute("DELETE FROM nijika_inbox WHERE id = $1", untrusted_tid)

    # 二审阻塞 1: 同帖连发两封提醒信 A -> B，A 在队列中且被 B 折叠结办后，排队行自动刷新指向 B，到点 flush_due 恰好唤醒 1 次不丢 B
    velo_ref = jimoty.make_post_ref(post_title="電動アシスト自転車パナソニック(Velo-Star)", poster="sabil")
    tb = t0 + timedelta(hours=4)
    async with pool.acquire() as conn:
        await _seed_mail_row(conn, sealer, msg_id="m-ab-a", received_at=tb, body=VELO_BODY, summary="sabil第一封", order_ref=velo_ref)
        sig_a = await event_coalescer.ingest_mail_signal(
            conn, sealer, message_id="m-ab-a", sender="user@example.com", domain="jmty.jp",
            subject="【ジモティー】新着メッセージが届きました", summary="sabil第一封", mail_kind="personal",
            order_ref=velo_ref, received_at=tb, now=tb,
        )
        assert sig_a["disposition"] == "queued"
        # 5 分钟后同帖新信 B 到达，折叠结办 A，再入队合并进同一条 queued 记录
        await _seed_mail_row(conn, sealer, msg_id="m-ab-b", received_at=tb + timedelta(minutes=5), body=VELO_BODY, summary="sabil第二封", order_ref=velo_ref)
        await jimoty.collapse_older_post_todos(conn, velo_ref, "m-ab-b", tb + timedelta(minutes=5))
        assert await conn.fetchval("SELECT done_at FROM mail_info WHERE message_id = 'm-ab-a'") is not None
        assert await conn.fetchval("SELECT done_at FROM mail_info WHERE message_id = 'm-ab-b'") is None
        sig_b = await event_coalescer.ingest_mail_signal(
            conn, sealer, message_id="m-ab-b", sender="user@example.com", domain="jmty.jp",
            subject="【ジモティー】新着メッセージが届きました", summary="sabil第二封", mail_kind="personal",
            order_ref=velo_ref, received_at=tb + timedelta(minutes=5), now=tb + timedelta(minutes=5),
        )
        assert sig_b["deduplicated"] is True and sig_b["shield_event_id"] == sig_a["shield_event_id"]
    flushed_ab = await event_coalescer.flush_due(pool, sealer, now=tb + timedelta(minutes=25))
    assert len(flushed_ab.get("inbox_task_ids") or []) == 1
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT dedupe_key FROM shield_events WHERE id = $1", sig_a["shield_event_id"]) == "mail:m-ab-b"
        assert await conn.fetchval("SELECT count(*) FROM nijika_inbox") == 1
