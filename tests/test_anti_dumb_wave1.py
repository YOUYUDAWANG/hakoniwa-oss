"""第一波止血 + 永久防呆回归测试（2026-11-24）。"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import fanear, life_recall, loop, mail, review_hub, sense_distill
from hakoniwa.seal import Sealer

ROOT = Path(__file__).resolve().parents[1]
JST = ZoneInfo("Asia/Tokyo")


def test_review_quiet_chunk_and_auto_analyze_window():
    # 18-39 字无说话人的短语音不再触发 _SUBSTANTIVE_HINT_RE NameError
    ch = {"plain_transcript": "明天下午三点记得去研究室把实验数据发给导师。", "speakers": [], "flagged": False}
    assert review_hub._is_quiet_chunk(ch) is False
    assert review_hub._is_quiet_chunk({"plain_transcript": "嗯嗯", "speakers": [], "flagged": False}) is True

    # 与 hakoniwa-review.timer（22:30/23:30/00:30/01:30）完全对齐
    d = date(2026, 11, 23)
    assert review_hub.auto_analyze_target(datetime(2026, 11, 23, 22, 30, tzinfo=JST), JST) == d
    assert review_hub.auto_analyze_target(datetime(2026, 11, 24, 0, 30, tzinfo=JST), JST) == d
    assert review_hub.auto_analyze_target(datetime(2026, 11, 24, 1, 30, tzinfo=JST), JST) == d
    assert review_hub.auto_analyze_target(datetime(2026, 11, 24, 2, 0, tzinfo=JST), JST) is None
    assert review_hub.auto_analyze_target(datetime(2026, 11, 24, 4, 30, tzinfo=JST), JST) == d


@pytest.mark.asyncio(loop_scope="session")
async def test_recall_default_domains_with_mail_and_qq_json_never_crashes(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('u@example.com', 'tok', 's', 'owner') ON CONFLICT DO NOTHING")
        await c.execute(
            """INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, body, status)
               VALUES ('m-rec-1', 'u@example.com', now(), 'example.edu', $1, '', 'done')""",
            sealer.seal("毕业论文进度通知"),
        )
        await c.execute(
            """INSERT INTO mail_info(message_id, account, received_at, sender_domain, sender, kind, summary, action, needs_action)
               VALUES ('m-rec-1', 'u@example.com', now(), 'example.edu', $1, 'school', $2, $3, true)""",
            sealer.seal("seminar@example.com"),
            sealer.seal("毕业论文第三章草稿提交时间确认"),
            sealer.seal("周五前提交"),
        )
        await c.execute(
            """INSERT INTO events(source, kind, external_id, hash, occurred_at, actor, title, payload, urgency, status)
               VALUES ('qq', 'said', 'qq-said-1', 'h-qq-1', now(), 'qq', 'qq', $1, 'quiet', 'done')""",
            sealer.seal(json.dumps({"text": "明天在示例大学图书馆讨论毕业论文"}, ensure_ascii=False)),
        )
        out = await sense_distill.recall(
            c, sealer, query="毕业论文", domains=None, day="", from_day="", to_day="", settings=settings, use_semantic=False,
        )
        domains_hit = {h["domain"] for h in out["hits"]}
        assert "mail" in domains_hit
        assert "qq" in domains_hit
        assert not out.get("unavailable")


@pytest.mark.asyncio(loop_scope="session")
async def test_mail_todo_groups_uses_real_subject_for_yahoo_flea_mute(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('u@example.com', 'tok', 's', 'owner') ON CONFLICT DO NOTHING")
        await c.execute(
            """INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, list_id, body, status)
               VALUES ('m-yf-1', 'u@example.com', now(), 'mail.yahoo.co.jp', $1, '', '', 'done')""",
            sealer.seal("Yahoo!フリマ 取引メッセージが届きました"),
        )
        await c.execute(
            """INSERT INTO mail_info(message_id, account, received_at, sender_domain, sender, kind, summary, action, needs_action)
               VALUES ('m-yf-1', 'u@example.com', now(), 'mail.yahoo.co.jp', $1, 'other', $2, $3, true)""",
            sealer.seal("notice@example.com"),
            sealer.seal("买家发来消息询问发货"),
            sealer.seal("回复买家"),
        )
        groups = await mail.todo_groups(c, sealer, date.today())
        assert not any(g["id"] == "m-yf-1" for g in groups)


@pytest.mark.asyncio(loop_scope="session")
async def test_watch_flapping_and_staging_suppressed_to_quiet(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime.now(timezone.utc)
    url = "https://api-staging.jihuanshe.com/api/market/packs"
    await loop._hand_watch_to_her(pool, sealer, kind="down", value=url, since=now, title="集换社 连不上", text="fail 1")
    await loop._hand_watch_to_her(pool, sealer, kind="down", value=url, since=now.replace(minute=(now.minute + 1) % 60), title="集换社 连不上", text="fail 2")
    await loop._hand_watch_to_her(pool, sealer, kind="up", value=url, since=now, title="集换社 恢复了", text="recovered")
    async with pool.acquire() as c:
        rows = await c.fetch("SELECT kind, urgency FROM events WHERE source = 'watch' ORDER BY id")
    assert [(r["kind"], r["urgency"]) for r in rows] == [
        ("down", "normal"),
        ("down", "quiet"),
        ("up", "quiet"),
    ]


def test_static_contracts_for_wave1_fixes():
    rel_sh = (ROOT / "deploy/hands/t3-release.sh").read_text(encoding="utf-8")
    run_sh = (ROOT / "deploy/hands/t3-run.sh").read_text(encoding="utf-8")
    ios_chat = (ROOT / "clients/ios/iOS/Views/SpaceChatView.swift").read_text(encoding="utf-8")
    shell_js = (ROOT / "hakoniwa/static/space/space-shell.js").read_text(encoding="utf-8")
    assert "node --input-type=module --check <" in rel_sh
    assert "branch -f _pending_github_main" in rel_sh
    assert "/hands/pending-reports" in rel_sh and "/hands/pending-reports" in run_sh
    assert "DIRTY_FILES" in run_sh
    assert 'mark == "got"' in ios_chat and 'mark == "missed"' in ios_chat
    assert 'mark == "good"' not in ios_chat
    note_fn = shell_js[shell_js.index("function noteUnreadBump"):shell_js.index("async function refreshUnread")]
    assert "summonChat(true)" not in note_fn
    assert hasattr(fanear, "timedelta")
    assert life_recall._body_match("上周跟导师聊了毕业论文第三章，确认了进度安排", "关于毕业论文的进度安排", ["关于毕业论文的进度安排"], require_all=True) is True
