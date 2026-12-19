"""M3 加密盲索引检索测试：库内零明文、中日英全历史毫秒检索（突破 400 天）、存量回填。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from hakoniwa import mail, mail_search, mailbox
from hakoniwa.seal import Sealer

from test_mailbox import FakeGmail, _agent_mail_key, app, connect_account  # noqa: F401


@pytest.mark.asyncio(loop_scope="session")
async def test_blind_index_cjk_japanese_english_and_old_mail(pool, clean, settings, app):
    """盲索引支持中/日/英混合搜词、命中 2 年前归档旧信、且数据库 search_tokens 绝不落明文。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer)
    two_years_ago = datetime.now(timezone.utc) - timedelta(days=730)
    now = datetime.now(timezone.utc)

    async with pool.acquire() as c:
        await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
            "id": "m-old-blind-1",
            "received_at": two_years_ago,
            "sender_domain": "example.com",
            "subject": "【及川研】修論ゼミ発表・Invoice INV-2024-88",
            "body": "来週の発表資料と投影転接頭について確認します。",
            "full_body": "来週の発表資料と投影転接頭について確認します。",
            "sender": "佐藤 干事 <sato@example.com>",
            "thread_id": "th-old-blind",
            "list_id": "",
            "unread": False,
            "box": "archived",
            "html": "",
            "links": [],
            "attachments": [],
        })
        await mail._store(c, sealer, "me@example.com", {  # noqa: SLF001
            "id": "m-new-other",
            "received_at": now,
            "sender_domain": "apple.com",
            "subject": "Apple Receipt",
            "body": "iCloud+ 50GB",
            "full_body": "iCloud+ 50GB",
            "sender": "Apple <user@example.com>",
            "thread_id": "th-apple",
            "list_id": "",
            "unread": False,
            "box": "inbox",
            "html": "",
            "links": [],
            "attachments": [],
        })

        raw_tokens = await c.fetchval("SELECT search_tokens FROM mail_messages WHERE id='m-old-blind-1'")
        assert raw_tokens and len(raw_tokens) >= 6
        joined = " ".join(raw_tokens).lower()
        for secret_word in ("及川", "ゼミ", "invoice", "waseda", "sato", "2024"):
            assert secret_word not in joined, f"盲索引不能泄露明文 {secret_word}"

        # 命中 2 年前归档旧信（远超 400 天旧扫描窗口），且零 legacy 扫描
        for kw in ("及川研", "ゼミ発表", "INV-2024-88", "sato@example.com"):
            got = await mailbox.aggregate_inbox(c, sealer, filt="useful", q=kw)
            assert [m["id"] for m in got["messages"]] == ["m-old-blind-1"], kw
            assert got["search_indexed"] is True
            assert got["search_truncated"] is False
            assert got["search_scanned"] == 0

        miss = await mailbox.aggregate_inbox(c, sealer, filt="all", q="不存在的关键词XYZ")
        assert miss["messages"] == [] and miss["search_indexed"] is True and miss["search_scanned"] == 0

    with app(FakeGmail([])) as tc:
        A = {"Authorization": f"Bearer {(await _agent_mail_key(pool))}"}
        res = tc.get("/api/mailbox/threads?q=%E5%8F%8A%E5%B7%9D%E7%A0%94", headers=A).json()
        assert [t["thread_key"] for t in res["threads"]] == ["th-old-blind"]
        assert res["search_indexed"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_backfill_search_tokens_indexes_legacy_rows_and_summary(pool, clean, settings):
    """存量 search_tokens={} 的旧信经 backfill_search_tokens 回填后，按摘要关键词也可走盲索引命中。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer)
    old = datetime.now(timezone.utc) - timedelta(days=520)

    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, sender, sealed_body, status, box)
               VALUES ('m-legacy-1', 'me@example.com', $1, 'city.shinjuku.lg.jp', $2, $3, $4, 'done', 'archived')""",
            old, sealer.seal("区役所通知"), sealer.seal("新宿区 <tax@example.com>"), sealer.seal("納付書のご案内"),
        )
        await c.execute(
            """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, important)
               VALUES ('m-legacy-1', 'me@example.com', $1, $2, 'city.shinjuku.lg.jp', 'bill', $3, $4, true, true)""",
            old, sealer.seal("新宿区 <tax@example.com>"), sealer.seal("住民税纳付通知书"), sealer.seal("月底前便利店缴费"),
        )

    n = await mail_search.backfill_search_tokens(pool, sealer, batch=10)
    assert n == 1
    assert await mail_search.backfill_search_tokens(pool, sealer, batch=10) == 0  # 幂等

    async with pool.acquire() as c:
        got = await mailbox.aggregate_inbox(c, sealer, q="住民税")
        assert [m["id"] for m in got["messages"]] == ["m-legacy-1"]
        assert got["search_indexed"] is True and got["search_scanned"] == 0
