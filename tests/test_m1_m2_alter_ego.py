"""阶段 M1/M2：在途订单不进已结算流水、订阅退款与商店代扣去重、注意力防火墙、对话额度与待复核交付。"""

from __future__ import annotations

import base64
import json
from datetime import date, datetime, time as dtime, timedelta
from email.message import EmailMessage
from zoneinfo import ZoneInfo

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import attention, domains, events, mail, t3_dispatch
from hakoniwa.brain.llm import Config
from hakoniwa.chat_bridge_runtime import ButlerOff
from hakoniwa.seal import Sealer

from fakes import FakeNenrin
from test_butler import TODAY, FakeLLM, make_brain

TZ = ZoneInfo("Asia/Tokyo")
DAY = date(2026, 11, 12)


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def _gmail(mid: str, subject: str, body: str, when: datetime, sender: str) -> dict:
    return {
        "id": mid,
        "threadId": "thread-99",
        "internalDate": str(int(when.timestamp() * 1000)),
        "snippet": body[:40],
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [
                {"name": "From", "value": sender},
                {"name": "Subject", "value": subject},
                {"name": "Message-ID", "value": "<m@example.com>"},
                {"name": "List-Id", "value": "News <news.mercari.com>"},
            ],
            "parts": [{"mimeType": "text/plain", "body": {"data": _b64(body)}}],
        },
    }


async def _charge(c, **kw) -> None:
    await c.execute(
        """INSERT INTO charges(account, merchant, product, kind, amount, currency, period, charged_on, next_renewal)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)""",
        kw.get("account", "me@example.com"), kw["merchant"], kw.get("product", ""), kw.get("kind", "subscription"),
        kw.get("amount"), kw.get("currency", "JPY"), kw.get("period", "month"), kw.get("charged_on"), kw.get("next_renewal"))


def _deliverable(**overrides) -> dict:
    base = {
        "event_id": "dispatch-m1-self-01",
        "project": "箱庭",
        "title": "修好晚间脉冲里停滞天数的计算偏差",
        "summary": "跨月目标的停滞天数现在按东京自然日准确统计，不再多算一天。",
        "origin": "日常推进",
        "coder_hand": "cursor",
        "branch": "nijika/hakoniwa-01",
        "base_sha": "22a3b1ba8c3f1a9b5d6c19b4b6d161ea2a9eb30e",
        "head_sha": "99887766554433221100ffeeddccbbaa99887766",
        "worktree_path": "~/.agent-autoloop/worktrees/hakoniwa-01",
        "files_changed": ["hakoniwa/pulse.py", "tests/test_pulse.py"],
        "diff_stat": "2 files changed, 24 insertions(+), 5 deletions(-)",
        "test_passed": 12,
        "test_skipped": 0,
        "test_failed": 0,
        "reviewer_hand": "key:cursor",
        "review_verdict": "pass",
        "review_note": "逻辑核对过",
    }
    base.update(overrides)
    return base


@pytest.mark.asyncio(loop_scope="session")
async def test_finance_digest_splits_owners_and_keeps_escrow_out_of_settled(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, created_by) VALUES
               ('2026-11-03', '收入', 1000, 'JPY', '收入', '工资', '个人', 't'),
               ('2026-11-04', '支出', 200, 'JPY', '餐饮', '午饭', '个人', 't'),
               ('2026-11-04', '收入', 5000, 'JPY', '公司经营', '卖卡', '公司', 't'),
               ('2026-11-05', '支出', 800, 'JPY', '公司经营', '进货', '公司', 't')""")
        await c.execute(
            """INSERT INTO escrow_orders(source, ext_id, marketplace, item_id, title, ordered_on, gross_amount, est_net_amount, currency, owner, stage, note)
               VALUES ('mercari_system', 'co-1', 'mercari', 'm12345678901', '卡盒', '2026-11-10', 3000, NULL, 'JPY', '公司', 'awaiting_settlement', $1),
                      ('mercari_system', 'me-1', 'yahoo', 'z12345678', '个人在途', '2026-11-09', 500, 400, 'JPY', '个人', 'awaiting_shipment', ''),
                      ('mercari_system', 'done-1', 'mercari', 'm10987654321', '已结算', '2026-11-01', 9000, 8000, 'JPY', '公司', 'settled', '')""",
            sealer.seal("买家还没确认收货"))
        dig = await domains.finance_digest(c, sealer, DAY)
    assert dig["default_owner"] == "个人"
    assert dig["period"]["expense"] == {"JPY": 1000.0}
    assert dig["period"]["income"] == {"JPY": 6000.0}
    assert dig["period"]["income_by_owner"] == {"个人": {"JPY": 1000.0}, "公司": {"JPY": 5000.0}}
    assert dig["period"]["expense_by_owner"]["个人"] == {"JPY": 200.0}
    assert dig["period"]["expense_by_owner"]["公司"] == {"JPY": 800.0}
    personal_cats = dig["period"]["by_category_by_owner"]["个人"]
    assert {"category": "餐饮", "currency": "JPY", "amount": 200.0} in personal_cats
    assert dig["period"]["by_category_by_owner"]["公司"][0]["category"] == "公司经营"
    assert dig["tx_count"] == 4
    assert dig["tx_count_by_owner"] == {"个人": 2, "公司": 2}
    escrow = dig["escrow"]
    assert escrow["count"] == 2 and escrow["count_by_owner"] == {"个人": 1, "公司": 1}
    assert escrow["gross"] == {"JPY": 3500.0}
    assert escrow["est_net"] == {"JPY": 3400.0}
    company = next(item for item in escrow["items"] if item["owner"] == "公司")
    assert company["est_net_amount"] is None and company["gross_amount"] == 3000
    assert company["note"] == "买家还没确认收货"
    assert all(item["stage"] != "settled" for item in escrow["items"])

    # 大量公司高频流水不会把个人近期流水挤出 finance_digest.recent；且 money 洞察快照只计个人消费，绝不混入公司经营支出
    from hakoniwa import app_insights
    from pathlib import Path
    async with pool.acquire() as c:
        await c.executemany(
            "INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, created_by) VALUES ('2026-11-11', '收入', 1000, 'JPY', '收入', $1, '公司', 't')",
            [(f"高频卖卡-{i}",) for i in range(110)],
        )
        dig_heavy = await domains.finance_digest(c, sealer, DAY)
        snap, has_money_data = await app_insights._collect_single_app_snapshot(c, sealer, None, "money", DAY)
        await c.execute("DELETE FROM transactions WHERE merchant LIKE '高频卖卡-%'")
    personal_recent = [r for r in dig_heavy["recent"] if r["owner"] == "个人"]
    assert len(personal_recent) == 2
    assert has_money_data is True
    assert snap["month_spent"] == {"JPY": 200.0}

    obs_js = (Path(__file__).parent.parent / "hakoniwa" / "static" / "space" / "observatory-view.js").read_text(encoding="utf-8")
    assert "initialTrack = 'personal'" in obs_js
    assert "personal: '个人收支'" in obs_js and "daigou: '代购'" in obs_js
    assert "isCompany ? 'company_finance' : 'personal_finance'" in obs_js


@pytest.mark.asyncio(loop_scope="session")
async def test_subscriptions_refund_store_dedup_lapse_and_manual(pool, clean):
    async with pool.acquire() as c:
        for prod in ("Google 30 GB", "Google 30 GB"):
            await _charge(c, merchant="Google", product=prod, amount=9.9, currency="TRY", charged_on=date(2026, 11, 3))
        await _charge(c, merchant="Google One", product="30 GB", kind="refund", amount=9.9, currency="TRY", charged_on=date(2026, 11, 3))
        await _charge(c, merchant="Notion", product="Plus", amount=10, currency="USD", charged_on=date(2026, 11, 1))
        await _charge(c, merchant="Notion", product="Plus", kind="refund", amount=10, currency="USD", charged_on=date(2026, 11, 2))
        await _charge(c, merchant="Notion", product="Plus", amount=10, currency="USD", charged_on=date(2026, 11, 5))
        await _charge(c, merchant="Apple", product="20 TB (Monthly)", amount=1989.99, currency="TRY", charged_on=date(2026, 10, 27))
        await _charge(c, merchant="Google", product="Google One 20 TB（月付）", amount=1989.99, currency="TRY", charged_on=date(2026, 10, 27))
        await _charge(c, merchant="Google", product="Google One 2 TB", amount=500, currency="TRY", charged_on=date(2026, 9, 1))
        await _charge(c, merchant="Google", product="Google AI Pro (5 TB)", amount=2500, currency="TRY", charged_on=date(2026, 6, 28), next_renewal=date(2027, 6, 28))
        await _charge(c, merchant="RoxyBrowser", product="Pro", amount=None, currency="USD", charged_on=date(2026, 11, 1))
        await _charge(c, merchant="Slack", product="Free", amount=0, currency="USD", charged_on=date(2026, 11, 1))
        await _charge(c, merchant="メルペイ", product="5月分利用請求清算", amount=12000, currency="JPY", charged_on=date(2026, 11, 1))
        await _charge(c, merchant="Spotify", product="Personal", amount=980, currency="JPY", charged_on=date(2026, 11, 10))
        await _charge(c, merchant="无关商店", product="退货", kind="refund", amount=980, currency="JPY", charged_on=date(2026, 11, 11))
        got = await mail.subscriptions(c, DAY)

    by_key = {}
    for item in got["subscriptions"]:
        by_key.setdefault(item["merchant"], []).append(item)
    assert "RoxyBrowser" not in by_key and "Slack" not in by_key and "メルペイ" not in by_key
    assert all(item["amount"] != 9.9 for item in got["subscriptions"])
    assert by_key["Notion"][0]["lapsed"] is False
    big = [item for item in got["subscriptions"] if item["amount"] == pytest.approx(1989.99)]
    assert len(big) == 1 and big[0]["merchant"] == "Google" and big[0]["via_store"] == "Apple" and big[0]["lapsed"] is False
    assert not any(item["merchant"] == "Apple" for item in got["subscriptions"])
    old = next(item for item in got["subscriptions"] if "2 TB" in item["product"])
    pro = next(item for item in got["subscriptions"] if "AI Pro" in item["product"])
    assert old["lapsed"] is True and old["superseded"] is True
    assert pro["lapsed"] is True and pro["superseded"] is True and pro["next_renewal"] == "2026-07-28"
    assert got["monthly_total"]["TRY"] == pytest.approx(1989.99)
    assert got["monthly_total"]["JPY"] == pytest.approx(980)
    assert got["monthly_total"]["USD"] == pytest.approx(10)
    assert any(item["lapsed"] for item in got["lapsed_subscriptions"])

    spotify = next(item for item in got["subscriptions"] if item["merchant"] == "Spotify")
    google = big[0]
    async with pool.acquire() as c:
        manual = await mail.save_manual_subscription(c, {
            "service": "Spotify", "plan": "个人", "amount": 500, "currency": "JPY", "period": "month",
            "next_renewal": "2026-12-01", "owner": "个人", "replaces_key": spotify["sub_key"],
        })
        replaced = await mail.subscriptions(c, DAY)
        assert all(item["sub_key"] != spotify["sub_key"] for item in replaced["subscriptions"])
        assert any(item["sub_key"] == manual["sub_key"] and item["manual"] is True for item in replaced["subscriptions"])
        assert replaced["monthly_total"]["JPY"] == pytest.approx(500)
        edited = await mail.save_manual_subscription(c, {
            "id": manual["id"], "service": "Spotify", "plan": "家庭", "amount": 600, "currency": "JPY",
            "period": "month", "next_renewal": "2026-12-01", "owner": "个人",
        })
        assert edited["replaces_key"] == spotify["sub_key"]
        after_edit = await mail.subscriptions(c, DAY)
        assert all(item["sub_key"] != spotify["sub_key"] for item in after_edit["subscriptions"])
        assert after_edit["monthly_total"]["JPY"] == pytest.approx(600)
        assert after_edit["monthly_total_by_owner"]["个人"]["JPY"] == pytest.approx(600)
        assert after_edit["monthly_total_by_owner"]["公司"] == {}
        co_sub = await mail.save_manual_subscription(c, {
            "service": "会社ツール", "plan": "Business", "amount": 2000, "currency": "JPY",
            "period": "month", "next_renewal": "2026-12-01", "owner": "公司",
        })
        split_subs = await mail.subscriptions(c, DAY)
        assert split_subs["monthly_total_by_owner"]["个人"]["JPY"] == pytest.approx(600)
        assert split_subs["monthly_total_by_owner"]["公司"]["JPY"] == pytest.approx(2000)
        await mail.mute_subscription(c, {"sub_key": co_sub["sub_key"]})

        await mail.mute_subscription(c, {"sub_key": google["sub_key"], "label": "Google One", "reason": "先不看"})
        muted = await mail.subscriptions(c, DAY)
        assert "TRY" not in muted["monthly_total"]
        await mail.mute_subscription(c, {"sub_key": google["sub_key"], "unmute": True})
        back = await mail.subscriptions(c, DAY)
        assert back["monthly_total"]["TRY"] == pytest.approx(1989.99)

        one = await mail.save_manual_subscription(c, {
            "service": "Google One", "plan": "20 TB", "amount": 1800, "currency": "TRY", "period": "month",
            "next_renewal": "2026-12-01", "owner": "个人", "replaces_key": google["sub_key"],
        })
        upgraded = await mail.subscriptions(c, DAY)
        active_try = [item for item in upgraded["subscriptions"] if item["currency"] == "TRY" and not item["lapsed"]]
        assert [item["sub_key"] for item in active_try] == [one["sub_key"]]
        assert upgraded["monthly_total"]["TRY"] == pytest.approx(1800)
        await mail.mute_subscription(c, {"sub_key": one["sub_key"]})
        hidden = await mail.subscriptions(c, DAY)
        assert all(item["sub_key"] != one["sub_key"] for item in hidden["subscriptions"])
        assert all(item["sub_key"] != google["sub_key"] for item in hidden["subscriptions"])
        assert "TRY" not in hidden["monthly_total"]
        await mail.mute_subscription(c, {"sub_key": one["sub_key"], "unmute": True})
        shown = await mail.subscriptions(c, DAY)
        shown_try = [item for item in shown["subscriptions"] if item["currency"] == "TRY" and not item["lapsed"]]
        assert [item["sub_key"] for item in shown_try] == [one["sub_key"]]
        assert shown["monthly_total"]["TRY"] == pytest.approx(1800)


@pytest.mark.asyncio(loop_scope="session")
async def test_order_ref_thread_and_person_contacts(pool, clean, settings):
    assert mail.extract_order_ref("商品 m12345678901 已购买") == "m12345678901"
    assert mail.extract_order_ref("注文m12345678901完了") == "m12345678901"
    assert mail.extract_order_ref("商品z123456789 待发货") == "z123456789"
    assert mail.extract_order_ref("Order #AB12CD34 thanks") == "AB12CD34"
    assert mail.extract_order_ref("注文番号：ORD-10086", "备用") == "ORD-10086"
    assert mail.extract_order_ref("Orders Are Ready", "", "Order Details\nhttps://www.seagm.com") == ""
    assert mail.extract_order_ref(
        "Payment Success for SEA GAMER MALL SDN BHD [ S-95956126-70164018 ]",
        "",
        "Order Number\n S-95956126-70164018",
    ) == "S-95956126-70164018"
    assert mail.extract_order_ref("SEAGM确认订单P95956126已用支付宝支付277.35元。") == "P95956126"
    assert mail.extract_order_ref("m1234567890123") == ""
    assert mail.extract_order_ref("hello") == ""
    msg = EmailMessage()
    msg["References"] = "<root@example.com> <child@example.com>"
    msg["In-Reply-To"] = "<child@example.com>"
    msg["Message-ID"] = "<self@example.com>"
    msg["List-Id"] = "Dev <dev.lists.example.com>"
    assert mail.message_thread_root(msg) == "root@example.com"
    assert mail.clean_list_id(str(msg["List-Id"])) == "dev.lists.example.com"

    sealer = Sealer(settings.seal_key.get_secret_value())
    parsed = mail.parse_message(_gmail(
        "g-order", "商品 m12345678901 已购买", "谢谢", datetime(2026, 11, 11, 1, tzinfo=TZ), "Mercari <user@example.com>"))
    assert parsed["thread_id"] == "thread-99" and parsed["list_id"] == "news.mercari.com"
    llm = FakeLLM([json.dumps({"items": [{"i": 0, "kind": "receipt", "summary": "买了卡盒", "action": "确认收货", "charges": []}]}, ensure_ascii=False)])
    cfg = Config("openai", "https://gw.test/v1", "sk", "m", "", True)
    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', 'tok', 's', 'owner')")
        await mail._store(c, sealer, "me@example.com", parsed)
        stored = await c.fetchrow("SELECT thread_id, list_id FROM mail_messages WHERE id='g-order'")
        assert stored["thread_id"] == "thread-99" and stored["list_id"] == "news.mercari.com"
    got = await mail.extract(pool, sealer, cfg, transport=httpx.MockTransport(llm.handler))
    assert got["info"] == 1
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT order_ref FROM mail_info WHERE message_id='g-order'") == "m12345678901"
        person = await domains.create(
            c, domains.COLLECTIONS["people"], {"name": "早稻田老师", "contact": "研究室 <office@example.com>，备用 lab@example.com"},
            sealer, "owner:test", "test")
        emails = [r["email"] for r in await c.fetch("SELECT email FROM person_contacts WHERE person_id=$1 ORDER BY email", person["id"])]
        assert emails == ["lab@example.com", "office@example.com"]
        await domains.update(c, domains.COLLECTIONS["people"], person["id"], {"contact": "只留 new@example.com"}, sealer, actor="owner:test")
        emails = [r["email"] for r in await c.fetch("SELECT email FROM person_contacts WHERE person_id=$1", person["id"])]
        assert emails == ["new@example.com"]
        await c.execute("INSERT INTO people(name, contact, created_by) VALUES ('存量朋友', $1, 'owner:test')", sealer.seal("legacy@example.com"))
        known = await mail.known_person_emails(c, sealer)
        assert "legacy@example.com" in known


@pytest.mark.asyncio(loop_scope="session")
async def test_attention_floor_mute_and_route(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        rules = await attention.list_rules(c)
        keys = {r["rule_key"] for r in rules}
        assert {"seed:github-ci-mute", "seed:waseda-allow", "seed:comfy-offline-quiet", "seed:nijika-brought-quiet"} <= keys
        effect, matched = attention.evaluate_mail(
            rules, sender="ci@example.com", domain="github.com", list_id="", subject="workflow run failed",
            summary="", kind="other", due=None)
        assert effect == "mute" and matched["rule_key"] == "seed:github-ci-mute"
        # 2026-11-23 Wave G：显式非影子 mute 压过默认 floor（允许用户按域静默吵闹的账单/学校/系统通知），而显式 allow 仍压过 mute
        for kind in ("bill", "deadline", "school"):
            effect, _ = attention.evaluate_mail(
                rules, sender="ci@example.com", domain="github.com", list_id="", subject="workflow run failed",
                summary="", kind=kind, due=None)
            assert effect == "mute"
        # 无显式 mute 命中时，bill/deadline/school 仍受默认 floor 保护
        floor_eff, _ = attention.evaluate_mail(
            rules, sender="billing@cloud.example", domain="cloud.example", list_id="", subject="月度账单",
            summary="", kind="bill", due=None)
        assert floor_eff == "allow"
        ev_floor_mute = await attention.upsert_rule(c, {"kind": "mute", "source": "hakoniwa", "note": "用户显式静默系统事件"})
        rules_with_sys = await attention.list_rules(c)
        sys_eff, _ = attention.evaluate_event(rules_with_sys, source="hakoniwa", kind="ping", title="t", urgency="normal")
        assert sys_eff == "mute"
        await attention.delete_rule(c, ev_floor_mute["id"])
        effect, _ = attention.evaluate_mail(
            rules, sender="ci@example.com", domain="github.com", list_id="", subject="workflow run failed",
            summary="", kind="other", due=None, known_person=True)
        assert effect == "mute"
        waseda_mute = await attention.upsert_rule(c, {
            "kind": "mute", "scope": "mail", "sender_domain": "example.com", "keyword": "workflow", "note": "不该压过放行"})
        rules = await attention.list_rules(c)
        effect, allow = attention.evaluate_mail(
            rules, sender="office@example.com", domain="example.com", list_id="", subject="workflow 通知",
            summary="", kind="other", due=None)
        assert effect == "allow" and allow["rule_key"] == "seed:waseda-allow"
        shadow = await attention.upsert_rule(c, {
            "kind": "mute", "sender_domain": "shadow.test", "shadow": True, "note": "只观察"})
        rules = await attention.list_rules(c)
        effect, hit = attention.evaluate_mail(
            rules, sender="a@shadow.test", domain="shadow.test", list_id="", subject="hi",
            summary="", kind="newsletter", due=None)
        assert effect == "normal" and hit["id"] == shadow["id"]
        quiet, _ = attention.evaluate_event(rules, source="comfy", kind="probe", title="node offline", urgency="urgent")
        assert quiet == "quiet"
        normal, _ = attention.evaluate_event(rules, source="github", kind="push", title="workflow run failed", urgency="normal")
        assert normal == "normal"
        notice = await attention.record_first_hit_and_pop_notice(c, waseda_mute["id"])
        assert notice["rule_id"] == waseda_mute["id"] and "放行" in notice["note"]
        assert await attention.record_first_hit_and_pop_notice(c, waseda_mute["id"]) is None

        ev_rule = await attention.upsert_rule(c, {"kind": "mute", "source": "lab-src", "event_kind": "ping", "note": "实验事件静音"})
        await events.ingest(c, sealer, source="lab-src", kind="ping", payload={"n": 1}, actor="test", external_id="p1", title="探测")
    env = events.Env(pool, sealer, settings, None, None, None, lambda: DAY)
    stats = await events.route_pending(env)
    assert stats["ignored"] == 1 and stats["notified"] == 0
    async with pool.acquire() as c:
        row = await c.fetchrow("SELECT status, urgency, note FROM events WHERE source='lab-src'")
        assert row["status"] == "ignored" and row["urgency"] == "quiet" and "静音" in row["note"]
        popped = await attention.take_first_muted_notice(c)
        assert popped["rule_id"] == ev_rule["id"]
        assert await attention.take_first_muted_notice(c) is None


@pytest.mark.asyncio(loop_scope="session")
async def test_attention_top3_and_expire(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO butler_items(key, mode, kind, title, status, due, created_at) VALUES
               ('stale-open', 'suggested', '提醒', '旧提醒', 'open', NULL, now() - interval '8 days'),
               ('keep-due', 'suggested', '提醒', '有期限', 'open', '2026-11-20', now() - interval '8 days'),
               ('keep-decision', 'suggested', '决断', '要拍板', 'open', NULL, now() - interval '8 days'),
               ('keep-fresh', 'suggested', '提醒', '还新', 'open', NULL, now() - interval '6 days')""")
        # Wave B 已彻底删除死空壳 expire_stale_items，待定卡全部保持 open
        assert not hasattr(attention, "expire_stale_items")
        statuses = {r["key"]: r["status"] for r in await c.fetch("SELECT key, status FROM butler_items")}
        assert statuses == {"stale-open": "open", "keep-due": "open", "keep-decision": "open", "keep-fresh": "open"}
        await c.execute("UPDATE butler_items SET status='accepted' WHERE status='open'")

        await c.execute(
            """INSERT INTO dev_deliverables(event_id, project, title, state) VALUES
               ('m1-dev-1', '箱庭', '第一份改动', 'ready'),
               ('m1-dev-2', '箱庭', '第二份改动', 'ready'),
               ('m1-dev-3', '箱庭', '第三份改动', 'ready_unreviewed')""")
        only_devs = await attention.build_attention_top3(c, sealer, {}, DAY)
        assert len(only_devs) == 1 and only_devs[0]["kind"] == "dev"
        mixed_dev = await attention.build_attention_top3(c, sealer, {
            "agenda": [
                {"id": "cal-a", "summary": "研究室例会", "start_at": "2026-11-12T10:00:00+09:00", "end_at": "2026-11-12T11:00:00+09:00"},
                {"id": "cal-b", "summary": "导师面谈", "start_at": "2026-11-12T10:30:00+09:00", "end_at": "2026-11-12T11:30:00+09:00"},
            ],
        }, DAY)
        assert len(mixed_dev) == 2 and sum(item["kind"] == "dev" for item in mixed_dev) == 1
        top = await attention.build_attention_top3(c, sealer, {
            "agenda": [
                {"id": "cal-a", "summary": "研究室例会", "start_at": "2026-11-12T10:00:00+09:00", "end_at": "2026-11-12T11:00:00+09:00"},
                {"id": "cal-b", "summary": "导师面谈", "start_at": "2026-11-12T10:30:00+09:00", "end_at": "2026-11-12T11:30:00+09:00"},
            ],
            "soon": [{"name": "Claude Max", "days_left": 1, "plan": "20x"}],
            "mail": {"todo": [
                {"id": "mail-a", "action_kind": "human_only", "action": "先回这封", "summary": "煤炉订单", "order_ref": "m12345678901", "in_days": 0, "due": "2026-11-12"},
                {"id": "mail-b", "action_kind": "human_only", "action": "同一单的另一封", "summary": "煤炉重复", "order_ref": "m12345678901", "in_days": 4, "due": "2026-11-16"},
                {"id": "mail-c", "action_kind": "none", "action": "不要出现", "summary": "忽略", "order_ref": "z12345678", "in_days": 0},
            ]},
        }, DAY)
    assert len(top) == 3
    assert [item["rank"] for item in top] == [1, 2, 3]
    assert sum(item["kind"] == "dev" for item in top) <= 1
    assert [item["ref"] for item in top].count("m12345678901") == 1
    assert all("不要出现" not in item["title"] for item in top)
    assert all({"badge", "urgent", "hot", "kind", "title", "sub", "id", "ref"} <= set(item) for item in top)


@pytest.mark.asyncio(loop_scope="session")
async def test_runner_keeps_interactive_budget(pool, clean, settings):
    """Wave A 拆除每日 token 硬上限熔断：超额后仅记录消耗，不再阻断本人对话或后台任务。"""
    brain, _ = await make_brain(pool, settings, FakeLLM())
    at = datetime.combine(TODAY, dtime(12), TZ)
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO model_calls(purpose, interactive, model, tokens_in, tokens_out, at)
               VALUES ('morning', false, 'm', 8000, 0, $1)""", at)
        opened_bg, _ = await brain._begin("morning", "schedule", "", None)
        assert isinstance(opened_bg, int)
        opened, _cfg = await brain._begin("ask", "owner", "你好", None)
        assert isinstance(opened, int)
        await c.execute(
            """INSERT INTO model_calls(purpose, interactive, model, tokens_in, tokens_out, at)
               VALUES ('ask', true, 'm', 10000, 0, $1)""", at)
        opened_more, _ = await brain._begin("ask", "owner", "再问一句", None)
        assert isinstance(opened_more, int)
        still, _cfg = await brain._begin("intake", "owner", "记一笔午饭", None)
        assert isinstance(still, int)
        await c.execute("DELETE FROM model_calls")
        await c.execute(
            """INSERT INTO model_calls(purpose, interactive, model, tokens_in, tokens_out, at)
               VALUES ('ask', false, 'm', 8500, 0, $1)""", at)
        owner_ok, _cfg = await brain._begin("ask", "owner", "本人对话不被后台占用", None)
        assert isinstance(owner_ok, int)


@pytest.mark.asyncio(loop_scope="session")
async def test_t3_dispatch_aliases_and_ready_deliverable(pool, clean):
    assert t3_dispatch.canonical_project("hakoniwa") == "箱庭"
    assert t3_dispatch.canonical_project("gacha") == "抽卡工坊"
    assert t3_dispatch.canonical_project("mercari") == "煤炉管家"
    async with pool.acquire() as c:
        repos = {r["project"]: r for r in await c.fetch("SELECT project, repo_path, test_cmd, deploy_cmd, auto_merge_backend FROM project_repos")}
        assert repos["抽卡工坊"]["repo_path"].endswith("/抽卡游戏")
        assert repos["抽卡工坊"]["test_cmd"] == "npm test" and repos["抽卡工坊"]["auto_merge_backend"] is True
        assert repos["日谷自拼盒"]["repo_path"].endswith("/日谷自拼盒")
        assert repos["日谷自拼盒"]["deploy_cmd"] == "bash scripts/deploy-oci.sh" and repos["日谷自拼盒"]["auto_merge_backend"] is True
        d = await t3_dispatch.handle_dev_report_payload(c, {
            "kind": "dev_deliverable",
            "event_id": "dispatch-m1-01",
            "project": "箱庭",
            "title": "测试直连交付",
            "summary": "完成并过测",
            "branch": "nijika/hakoniwa-01",
            "head_sha": "88776655",
            "files_changed": ["hakoniwa/pulse.py"],
            "test_passed": 5,
            "test_skipped": 0,
            "test_failed": 0,
            "coder_hand": "agy",
        })
        assert d["state"] == "ready_unreviewed"
        d = await t3_dispatch.record_deliverable_review(
            c, d["id"], reviewer_hand="codex", verdict="pass", head_sha="88776655", actor="reviewer:codex",
        )
        assert d["state"] == "ready" and d["can_merge"] is True and d["can_revise"] is True and d["can_discard"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_subscription_and_attention_endpoints(pool, clean, settings, monkeypatch):
    from hakoniwa import nenrin, server
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        assert tc.post("/api/attention/rules", json={"kind": "mute"}).status_code == 400
        made = tc.post("/api/attention/rules", json={
            "kind": "quiet", "scope": "event", "source": "lab-src", "event_kind": "ping", "note": "接口静音",
        })
        assert made.status_code == 200
        rule_id = made.json()["rule"]["id"]
        listed = tc.get("/api/attention/rules").json()["rules"]
        assert any(r["id"] == rule_id and r["active"] is True for r in listed)
        assert any(r["rule_key"] == "seed:github-ci-mute" for r in listed)
        assert tc.delete(f"/api/attention/rules/{rule_id}").status_code == 200
        after = tc.get("/api/attention/rules").json()["rules"]
        assert next(r for r in after if r["id"] == rule_id)["active"] is False
        manual = tc.post("/api/subscriptions/manual", json={
            "service": "Figma", "plan": "Pro", "amount": 15, "currency": "USD", "period": "quarter",
            "next_renewal": "2026-12-01", "owner": "个人",
        })
        assert manual.status_code == 200
        saved = manual.json()["subscription"]
        sub_key = saved["sub_key"]
        sub_id = saved["id"]
        assert tc.post("/api/subscriptions/mute", json={"sub_key": sub_key}).json()["active"] is False
    async with pool.acquire() as c:
        subs = await mail.subscriptions(c, DAY)
        assert all(item.get("manual_id") != sub_id for item in subs["subscriptions"])
        await mail.mute_subscription(c, {"sub_key": sub_key, "unmute": True})
        again = await mail.subscriptions(c, DAY)
        row = next(item for item in again["subscriptions"] if item["sub_key"] == sub_key)
        assert row["monthly"] == pytest.approx(5.0)
