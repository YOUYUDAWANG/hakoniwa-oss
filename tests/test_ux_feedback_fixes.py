"""Regression for UX & intelligence fixes (choose_deep, focus prefetch, watch, mail CI mute, making_clean)."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from hakoniwa import loop, mail, views
from hakoniwa import chat_bridge_runtime as jobs
from hakoniwa.chat_bridge_runtime import _prefetch_focus_snippet
from hakoniwa.making_clean import present_making_brief

TODAY = date(2026, 11, 11)


def test_choose_deep_focus_wrapper_short_vs_deep():
    short = (
        "【意图】他是我的大学室友 叫示例联系人\n"
        "【当前专注上下文】桌面应用「人」；正查看对象：「Alex」（集合 people #3）。\n"
        "设计说明：他是我的大学室友 叫示例联系人"
    )
    deep = "盘点一下我最近在各项目和目标上的进展，有什么矛盾？"
    # Wave A 回归：默认全功率走 deep，仅显式传 fast 时降档
    assert jobs.choose_deep("ask", short, "auto") is True
    assert jobs.choose_deep("ask", deep, "auto") is True
    assert jobs.choose_deep("ask", short, "fast") is False


@pytest.mark.asyncio(loop_scope="session")
async def test_prefetch_focus_people_and_mail_snippet(pool, clean, settings):
    from hakoniwa import domains
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        person = await domains.create(conn, domains.COLLECTIONS["people"], {"name": "示例联系人", "relation": "朋友", "note": "大学室友"}, sealer, "owner", "web")
        snippet = await _prefetch_focus_snippet(conn, sealer, {"collection": "people", "id": str(person["id"])})
        await conn.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('u@example.org', $1, 'readonly', 'owner')",
            sealer.seal("tok"),
        )
        await conn.execute(
            "INSERT INTO mail_messages(id, account, received_at, sender, sender_domain, subject, sealed_body)"
            " VALUES ('19a4f38b12c', 'u@example.org', now(), $1, 'example.org', $2, $3)",
            sealer.seal("Alice <alice@example.org>"),
            sealer.seal("研究室发表时间确认"),
            sealer.seal("想确认下周二的发表顺序"),
        )
        mail_snip = await _prefetch_focus_snippet(conn, sealer, {"collection": "mail", "id": "19a4f38b12c"})
    assert "已预取当前专注对象" in snippet and "示例联系人" in snippet and "大学室友" in snippet
    assert "研究室发表时间确认" in mail_snip and "发表顺序" in mail_snip


@pytest.mark.asyncio(loop_scope="session")
async def test_watch_once_skips_alert_false(pool, clean, settings):
    import httpx
    from pydantic import SecretStr

    from fakes import FakeNenrin
    from hakoniwa.nenrin import NenrinClient

    hub_s = settings.model_copy(update={"loop_url": "", "loop_source_key": SecretStr(""), "loop_channel_key": SecretStr("")})
    client = loop.LoopClient(hub_s)
    nen = NenrinClient(settings, transport=httpx.MockTransport(FakeNenrin().handler))

    async def probe(values, **_kw):
        return {v: {"state": "down", "status": 503} for v in values}

    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO watch_state(key, fails, since) VALUES ('host_8.example.com', 5, now())"
            " ON CONFLICT (key) DO UPDATE SET fails=5",
        )

    await loop.watch_once(pool, client, nen, settings, TODAY, probe=probe)
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT fails FROM watch_state WHERE key='host_8.example.com'")
        assert row is None
    await client.aclose()
    await nen.aclose()


def test_mail_ci_mute_and_noreply_draft():
    sender = "notifications@github.com"
    domain = "github.com"
    subj = "[example_org/alife] Run failed: tests (main)"
    assert mail.is_muted_ci_notification(sender, domain, subj, "Some jobs were not successful", "")
    ak, can = mail.classify_action("work", "CI failed", "请回复", domain, subj, sender=sender)
    assert ak == "none" and can is False
    ak2, can2 = mail.classify_action("work", "需要确认", "请回信确认细节", domain, "工作邮件", sender="no-reply@example.com")
    assert ak2 == "human_only" and can2 is False
    assert mail.is_noreply_sender("no-reply@example.com", "example.com")


def test_present_making_brief_titles():
    pres = present_making_brief("抽卡工坊全池体检", "先说结论：M4 文案很稳。", kind="自由时间制物")
    assert "抽卡工坊" in pres["title"] and "先说结论" in pres["clean_body"]
