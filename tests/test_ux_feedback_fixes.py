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
        "【意图】他是我的大学室友 叫陈刚\n"
        "【当前专注上下文】桌面应用「人」；正查看对象：「suis」（集合 people #3）。\n"
        "设计约定：他是我的大学室友 叫陈刚"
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
        person = await domains.create(conn, domains.COLLECTIONS["people"], {"name": "陈刚", "relation": "朋友", "note": "大学室友"}, sealer, "owner", "web")
        snippet = await _prefetch_focus_snippet(conn, sealer, {"collection": "people", "id": str(person["id"])})
        await conn.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('u@example.org', $1, 'readonly', 'owner')",
            sealer.seal("tok"),
        )
        long_mail_body = "想确认下周二的发表顺序。" + ("请准备护照或驾照及近三个月账单。" * 35) + "关键截止日2026-12-31。"
        await conn.execute(
            "INSERT INTO mail_messages(id, account, received_at, sender, sender_domain, subject, sealed_body)"
            " VALUES ('19a4f38b12c', 'u@example.org', now(), $1, 'example.org', $2, $3)",
            sealer.seal("Alice <alice@example.org>"),
            sealer.seal("研究室发表时间确认"),
            sealer.seal(long_mail_body),
        )
        mail_snip = await _prefetch_focus_snippet(conn, sealer, {"collection": "mail", "id": "19a4f38b12c"})
        await conn.execute(
            """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, checked_at, expires_at, fmt)
               VALUES ('so-focus-sirius', false, $1::jsonb, 'netease', '按歌名找到的原曲歌词（来自 ヰ世界情緒《シリウスの心臓》），这一份没有时间轴，不跟唱', now(), now() + interval '3 days', 5)""",
            [{"t": None, "text": "歌を歌うのは寂しいから"}],
        )
        song_snip = await _prefetch_focus_snippet(
            conn, sealer, {"app_label": "听歌", "kind": "song", "title": "シリウスの心臓", "subtitle": "理芽", "id": "so-focus-sirius"},
        )
    assert "已预取当前专注对象" in snippet and "陈刚" in snippet and "大学室友" in snippet
    assert "mail_id：19a4f38b12c" in mail_snip and "account：u@example.org" in mail_snip
    assert "研究室发表时间确认" in mail_snip and "发表顺序" in mail_snip and "关键截止日2026-12-31" in mail_snip
    assert "シリウスの心臓" in song_snip and "理芽" in song_snip and "so-focus-sirius" in song_snip
    assert "无时间轴（不跟唱）" in song_snip and "不是卡拉 OK 伴奏视频" in song_snip


@pytest.mark.asyncio(loop_scope="session")
async def test_watch_once_skips_alert_false(pool, clean, settings):
    import httpx
    from pydantic import SecretStr

    from fakes import FakeNenrin
    from hakoniwa.nenrin import NenrinClient

    hub_s = settings.model_copy(update={"loop_url": "", "loop_source_key": SecretStr(""), "loop_channel_key": SecretStr("")})
    client = loop.LoopClient(hub_s)
    nen = NenrinClient(settings, transport=httpx.MockTransport(FakeNenrin().handler))

    probed_values: list[str] = []

    async def probe(values, **_kw):
        probed_values.extend(values)
        return {v: {"state": "down", "status": 503} for v in values}

    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO watch_state(key, fails, since) VALUES ('comfy.example.com', 5, now()), ('retired.example.com', 9, now())"
            " ON CONFLICT (key) DO UPDATE SET fails=EXCLUDED.fails",
        )

    await loop.watch_once(pool, client, nen, settings, TODAY, probe=probe)
    assert "comfy.example.com" not in probed_values
    async with pool.acquire() as conn:
        assert await conn.fetchrow("SELECT fails FROM watch_state WHERE key='comfy.example.com'") is None
        assert await conn.fetchrow("SELECT fails FROM watch_state WHERE key='retired.example.com'") is None
    await client.aclose()
    await nen.aclose()


def test_probe_url_rejects_template_placeholders():
    from hakoniwa import probe as probing

    assert probing.probe_url("https://service.example.com/s/<密钥>/") is None
    assert probing.probe_url("infinite-api.tcgplayer.com/price/history/{id}/detailed?range=month") is None
    assert probing.probe_url("hakoniwa.example.com") == "https://hakoniwa.example.com"


@pytest.mark.asyncio(loop_scope="session")
async def test_dispatch_missing_done_when_returns_error_not_broken_suggest_card(pool, clean, settings):
    from types import SimpleNamespace
    from hakoniwa import nijika_mcp
    from hakoniwa.auth import Principal

    st = SimpleNamespace(
        pool=pool,
        settings=settings,
        sealer=None,
        brain=SimpleNamespace(today_fn=lambda: TODAY, now_fn=lambda: datetime(2026, 11, 6, 12, 0, tzinfo=timezone.utc)),
    )
    who = Principal("key", "nijika-home-brain", frozenset({"read", "write", "sealed", "nijika"}), via="key")
    res = await nijika_mcp.nijika_dispatch_op(
        st, who, op="dispatch", project="箱庭", task="修个小问题", to="t3-wsl", mode="worktree_dev", done_when="",
    )
    assert res["ok"] is False and "kettu-studio" in res["error"]
    res_s = await nijika_mcp._mcp_suggest(
        st, key="dispatch:broken-card", kind="派活", title="缺验收条件",
        action={"type": "dispatch", "project": "箱庭", "task": "修个小问题", "to": "t3-wsl", "mode": "worktree_dev"},
    )
    assert res_s["ok"] is False and "kettu-studio" in res_s["error"]
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO hands(id, name, kind, modes, enabled)
               VALUES ('lab-dev', '实验室', 'agent',
                       '[{"mode": "worktree_dev", "hub": "lab-dev", "level": "auto"}]', true)"""
        )
    try:
        missing = await nijika_mcp.nijika_dispatch_op(
            st, who, op="dispatch", project="箱庭", task="修个小问题", to="lab-dev", mode="worktree_dev", done_when="",
        )
        assert missing["ok"] is False and "done_when" in missing["error"]
        suggested = await nijika_mcp._mcp_suggest(
            st, key="dispatch:lab-missing", kind="派活", title="缺验收条件",
            action={"type": "dispatch", "project": "箱庭", "task": "修个小问题", "to": "lab-dev", "mode": "worktree_dev"},
        )
        assert suggested["ok"] is False and "done_when" in suggested["error"]
    finally:
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM hands WHERE id='lab-dev'")
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM butler_items") == 0


def test_mail_ci_mute_and_noreply_draft():
    sender = "user@example.com"
    domain = "github.com"
    subj = "[example-owner/alife] Run failed: tests (main)"
    assert mail.is_muted_ci_notification(sender, domain, subj, "Some jobs were not successful", "")
    ak, can = mail.classify_action("work", "CI failed", "请回复", domain, subj, sender=sender)
    assert ak == "none" and can is False
    ak2, can2 = mail.classify_action("work", "需要确认", "请回信确认细节", domain, "工作邮件", sender="user@example.com")
    assert ak2 == "human_only" and can2 is False
    assert mail.is_noreply_sender("no-reply@example.com", "example.com")


def test_present_making_brief_titles():
    pres = present_making_brief("抽卡工坊全池体检", "先说结论：M4 文案很稳。", kind="自由时间制物")
    assert "抽卡工坊" in pres["title"] and "先说结论" in pres["clean_body"]
