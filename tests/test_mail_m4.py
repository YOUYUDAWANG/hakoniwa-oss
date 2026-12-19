"""M4 自动化与运维闭环测试：三级 AI 分流漏斗（L0→L1→L2）、延后/等回复自动唤醒、一键静音与 RFC 8058 防 SSRF 退订、账号短标签与色标设置。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json

import httpx
import pytest

from hakoniwa import attention, mail, mail_threads, ops_health, server
from hakoniwa.brain.llm import Config
from hakoniwa.seal import Sealer

from test_mailbox import BOTH, FakeGmail, app, connect_account, msg  # noqa: F401


@pytest.mark.asyncio(loop_scope="session")
async def test_three_tier_triage_funnel_routes_noise_to_l1_and_money_to_l2(pool, clean, settings):
    """M4：配了独立 model_fast 时，普通推广由 L1 快模型结单（记 mail.triage），含金额/账单的信直通 L2 强模型（记 mail.extract）。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer)
    now = datetime.now(timezone.utc)

    async with pool.acquire() as c:
        await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
            "id": "m-l1-promo", "received_at": now - timedelta(minutes=10), "sender_domain": "news.example.com",
            "subject": "每周设计精选", "body": "本周灵感合集与文章推荐，欢迎浏览。",
            "full_body": "本周灵感合集与文章推荐，欢迎浏览。", "sender": "Digest <news@news.example.com>",
            "thread_id": "th-promo", "list_id": "design.news.example.com", "unread": True, "box": "inbox",
            "html": "", "links": [], "attachments": [],
        })
        await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
            "id": "m-l2-bill", "received_at": now - timedelta(minutes=5), "sender_domain": "cloud.example.com",
            "subject": "Monthly Invoice", "body": "Total charged: $20.00 for Pro Plan subscription.",
            "full_body": "Total charged: $20.00 for Pro Plan subscription.", "sender": "Billing <billing@cloud.example.com>",
            "thread_id": "th-bill", "list_id": "", "unread": True, "box": "inbox",
            "html": "", "links": [], "attachments": [],
        })

    seen_calls: list[tuple[str, str]] = []

    def llm_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        model = body["model"]
        sys_txt = body["messages"][0]["content"]
        seen_calls.append((model, sys_txt))
        if model == "fast-model":
            # L1 只会看到 m-l1-promo（m-l2-bill 含金额直接绕过 L1）
            user_txt = body["messages"][1]["content"]
            assert "每周设计精选" in user_txt
            assert "Monthly Invoice" not in user_txt
            return httpx.Response(200, json={
                "choices": [{"message": {"content": json.dumps([
                    {"i": 0, "escalate": False, "kind": "promo", "summary": "设计周刊推送", "important": False}
                ], ensure_ascii=False)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 20},
            })
        assert model == "deep-model"
        user_txt = body["messages"][1]["content"]
        assert "Monthly Invoice" in user_txt
        assert "每周设计精选" not in user_txt
        return httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps({"items": [
                {
                    "i": 0, "kind": "receipt", "summary": "Cloud Pro 月费扣款", "action": "",
                    "important": False,
                    "charges": [{"merchant": "Cloud", "product": "Pro Plan", "kind": "subscription", "amount": 20, "currency": "USD", "period": "month"}],
                }
            ]}, ensure_ascii=False)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 60},
        })

    ops_health.bind_pool(pool)
    cfg = Config("openai", "https://llm.test/v1", "k", model_deep="deep-model", model_fast="fast-model", enabled=True)
    counts = await mail.extract(pool, sealer, cfg, transport=httpx.MockTransport(llm_handler), batch=6)
    assert counts["done"] == 2
    assert counts["l1_settled"] == 1
    assert counts["charges"] == 1
    assert [m for m, _ in seen_calls] == ["fast-model", "deep-model"]

    async with pool.acquire() as c:
        purposes = {r["purpose"] for r in await c.fetch("SELECT purpose FROM model_calls")}
        assert {"mail.triage", "mail.extract"} <= purposes
        promo_info = await c.fetchrow("SELECT kind, needs_action, important FROM mail_info WHERE message_id='m-l1-promo'")
        assert promo_info["kind"] == "promo" and promo_info["needs_action"] is False


@pytest.mark.asyncio(loop_scope="session")
async def test_process_mail_timers_wakes_snooze_and_overdue_waiting_once(pool, clean, settings):
    """M4：到点延后自动回箱标未读；逾期未回触发一次合并信号并记 waiting_notified_at，不重复刷屏。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer)
    past = datetime.now(timezone.utc) - timedelta(hours=2)

    async with pool.acquire() as c:
        await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
            "id": "m-snz-1", "received_at": past - timedelta(days=1), "sender_domain": "example.com",
            "subject": "奖学金申请表", "body": "周五截止", "full_body": "周五截止",
            "sender": "教务 <office@example.com>", "thread_id": "th-snz", "list_id": "",
            "unread": False, "box": "inbox", "html": "", "links": [], "attachments": [],
        })
        await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
            "id": "m-wait-1", "received_at": past - timedelta(days=4), "sender_domain": "partner.jp",
            "subject": "合作报价确认", "body": "麻烦确认下周档期", "full_body": "麻烦确认下周档期",
            "sender": "田中 <tanaka@example.com>", "thread_id": "th-wait", "list_id": "",
            "unread": False, "box": "inbox", "html": "", "links": [], "attachments": [],
        })
        await mail_threads.sync_threads(c)
        await c.execute(
            "UPDATE mail_threads SET snoozed_until=$1 WHERE thread_key='th-snz'",
            datetime.now(timezone.utc) - timedelta(minutes=5),
        )
        await c.execute(
            "UPDATE mail_threads SET waiting_reply_since=$1, waiting_reply_due=$2 WHERE thread_key='th-wait'",
            past - timedelta(days=3), datetime.now(timezone.utc) - timedelta(minutes=10),
        )

    res1 = await mail.process_mail_timers(pool, sealer)
    assert res1 == {"snooze_woken": 1, "waiting_woken": 1}

    async with pool.acquire() as c:
        snz_th = await c.fetchrow("SELECT snoozed_until, unread_count FROM mail_threads WHERE thread_key='th-snz'")
        assert snz_th["snoozed_until"] is None and snz_th["unread_count"] >= 1
        assert await c.fetchval("SELECT unread FROM mail_messages WHERE id='m-snz-1'") is True
        wait_th = await c.fetchrow("SELECT waiting_notified_at FROM mail_threads WHERE thread_key='th-wait'")
        assert wait_th["waiting_notified_at"] is not None

    # 第二次巡检：不会重复唤醒同一条逾期等回复
    res2 = await mail.process_mail_timers(pool, sealer)
    assert res2 == {"snooze_woken": 0, "waiting_woken": 0}


@pytest.mark.asyncio(loop_scope="session")
async def test_mute_sender_rfc8058_unsubscribe_ssrf_guard_and_account_meta(pool, clean, settings, app, monkeypatch):
    """M4：一键静音写 attention_rules + 批量归档同源收件 + RFC 8058 退订（拦截内网 SSRF）；账号短标签与色标接口生效。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer, scope=f"{BOTH} {mail.MODIFY_SCOPE}")
    now = datetime.now(timezone.utc)
    g = FakeGmail([msg("m-promo1", "限时大促 1", "欢迎选购", sender="Shop <promo@shop.example.com>")])

    async with pool.acquire() as c:
        await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
            "id": "m-promo1", "received_at": now - timedelta(hours=1), "sender_domain": "shop.example.com",
            "subject": "限时大促 1", "body": "促销", "full_body": "促销",
            "sender": "Shop <promo@shop.example.com>", "thread_id": "th-p1", "list_id": "deals.shop.example.com",
            "unread": True, "box": "inbox", "html": "", "links": [], "attachments": [],
            "list_unsubscribe": "https://unsub.shop.example.com/optout?t=1", "list_unsubscribe_post": True,
        })
        await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
            "id": "m-promo2", "received_at": now - timedelta(hours=3), "sender_domain": "shop.example.com",
            "subject": "限时大促 2", "body": "促销", "full_body": "促销",
            "sender": "Shop <promo@shop.example.com>", "thread_id": "th-p2", "list_id": "deals.shop.example.com",
            "unread": True, "box": "inbox", "html": "", "links": [], "attachments": [],
            "list_unsubscribe": "https://127.0.0.1/evil-unsub", "list_unsubscribe_post": True,
        })

    unsub_hits: list[tuple[str, str]] = []

    def unsub_handler(req: httpx.Request) -> httpx.Response:
        unsub_hits.append((str(req.url), req.content.decode("utf-8", "ignore")))
        return httpx.Response(200, text="ok")

    monkeypatch.setattr(server.state, "unsubscribe_transport", httpx.MockTransport(unsub_handler), raising=False)

    with app(g) as tc:
        H = {"Origin": settings.origin}
        # 1) 合法公网 HTTPS + RFC 8058 -> 写静音规则、归档两封同 list_id 收件、发一次 One-Click POST
        r = tc.post("/api/mailbox/messages/m-promo1/mute-sender", json={"archive_existing": True, "unsubscribe": True}, headers=H).json()
        assert r["ok"] is True
        assert r["archived_count"] == 2
        assert r["unsubscribed"] is True
        assert r["rule"]["kind"] == "mute" and r["rule"]["list_id"] == "deals.shop.example.com"
        assert len(unsub_hits) == 1 and "List-Unsubscribe=One-Click" in unsub_hits[0][1]

        # 2) 内网退订地址（SSRF）必须被拦截，绝不外发请求
        r_bad = tc.post("/api/mailbox/messages/m-promo2/mute-sender", json={"archive_existing": False, "unsubscribe": True}, headers=H).json()
        assert r_bad["ok"] is True and r_bad["unsubscribed"] is False
        assert "禁止" in r_bad["unsubscribe_error"]
        assert len(unsub_hits) == 1

        # 3) 设置账号短标签与色标
        st = tc.post("/api/mail/accounts/me@example.com/meta", json={"display_label": "主力", "color_tag": "emerald"}, headers=H).json()
        acct = next(a for a in st["accounts"] if a["email"] == "me@example.com")
        assert acct["display_label"] == "主力" and acct["badge_label"] == "主力" and acct["color_tag"] == "emerald"

    async with pool.acquire() as c:
        rules = await attention.list_rules(c)
        assert any(rl["kind"] == "mute" and rl["list_id"] == "deals.shop.example.com" for rl in rules)
        boxes = {r["id"]: r["box"] for r in await c.fetch("SELECT id, box FROM mail_messages")}
        assert boxes["m-promo1"] == "archived" and boxes["m-promo2"] == "archived"
