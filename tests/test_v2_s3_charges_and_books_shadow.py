"""v2.1 Step 3 前半段回归测试：
1. 拆除 mail_messages → charges 级联删除外键（迁移 241），断连邮箱/删邮件后 charges 100% 保留且财务查询正常；
2. Books 静默影子事件投递（events.source='books' 强制 quiet + books_shadow:* 归档，绝不进收件箱或 shield_events）
   与日页逐字段对账（含连续合并会话增量不重算、划线增改删与差异定位）。
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import httpx
import pytest

from hakoniwa import books, books_events, domains, events, finance, mail
from hakoniwa.seal import Sealer


def _sealer(settings) -> Sealer:
    return Sealer(settings.seal_key.get_secret_value())


async def _seed_book(conn, *, title: str, authors: str = "三島由紀夫") -> int:
    return int(
        await conn.fetchval(
            """INSERT INTO book_downloads
                   (zlib_ref, title, authors, extension, file_name, file_path, file_size, sha256, actor)
               VALUES ('', $1, $2, 'epub', $3, $4, 1234, $5, 'test')
               RETURNING id""",
            title,
            authors,
            f"{title}.epub",
            f"/tmp/{title}.epub",
            f"sha-{title}",
        )
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_charges_survive_mail_disconnect_and_message_delete(pool, clean, settings):
    """迁移 241：charges_message_id_fkey 改为 ON DELETE SET NULL，删邮件与 mail.disconnect 均 100% 保留 charges。"""
    sealer = _sealer(settings)
    today = date(2026, 12, 10)
    now = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)

    async with pool.acquire() as c:
        fk = await c.fetchrow(
            """SELECT confdeltype::text AS confdeltype, convalidated
               FROM pg_constraint
               WHERE conrelid = 'charges'::regclass AND conname = 'charges_message_id_fkey'"""
        )
        assert fk is not None
        assert fk["confdeltype"] == "n"  # SET NULL
        assert fk["convalidated"] is True
        is_nullable = await c.fetchval(
            """SELECT is_nullable FROM information_schema.columns
               WHERE table_schema = 'public' AND table_name = 'charges' AND column_name = 'message_id'"""
        )
        assert is_nullable == "YES"

        await c.execute(
            """INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, kind)
               VALUES ('gmail@example.com', $1, $2, 'owner:test', 'gmail'),
                      ('imap@example.com', $3, 'imap', 'owner:test', 'imap')""",
            sealer.seal("rt-gmail"),
            mail.SCOPE,
            sealer.seal("pw-imap"),
        )
        await c.execute(
            """INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, body, status)
               VALUES ('m-del', 'gmail@example.com', $1, 'anthropic.com', $2, '', 'done'),
                      ('m-gmail', 'gmail@example.com', $1, 'amazon.co.jp', $3, '', 'done'),
                      ('m-imap', 'imap@example.com', $1, 'openai.com', $4, '', 'done')""",
            now,
            sealer.seal("Receipt 1"),
            sealer.seal("Receipt 2"),
            sealer.seal("Receipt 3"),
        )

        c1 = await c.fetchval(
            """INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, order_ref, note)
               VALUES ('m-del', 'gmail@example.com', 'Anthropic', 'Claude Max', 'subscription', 200, 'USD', 'month', $1, 'ORD-1', 'direct delete')
               RETURNING id""",
            today,
        )
        c2 = await c.fetchval(
            """INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, order_ref, note)
               VALUES ('m-gmail', 'gmail@example.com', 'Amazon', 'Kindle Book', 'one_time', 15000, 'JPY', 'none', $1, 'ORD-2', 'gmail disconnect')
               RETURNING id""",
            today,
        )
        c3 = await c.fetchval(
            """INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, order_ref, note)
               VALUES ('m-imap', 'imap@example.com', 'OpenAI', 'API Credit', 'one_time', 3200, 'JPY', 'none', $1, 'ORD-3', 'imap disconnect')
               RETURNING id""",
            today,
        )

        # 1) 直接删除单封 mail_messages：charges 保留，仅 message_id 置空
        await c.execute("DELETE FROM mail_messages WHERE id = 'm-del'")
        row1 = await c.fetchrow("SELECT * FROM charges WHERE id = $1", c1)
        assert row1 is not None
        assert row1["message_id"] is None
        assert row1["account"] == "gmail@example.com"
        assert row1["merchant"] == "Anthropic"
        assert row1["amount"] == Decimal("200")
        assert row1["currency"] == "USD"
        assert row1["order_ref"] == "ORD-1"

        # 2) 调用 mail.disconnect()（Gmail + IMAP）：账户和暂存邮件被删，但全部 charges 100% 保留
        revoked: list[str] = []

        def _fake_revoke(req: httpx.Request) -> httpx.Response:
            revoked.append(req.url.path)
            return httpx.Response(200)

        async with httpx.AsyncClient(transport=httpx.MockTransport(_fake_revoke)) as http:
            assert await mail.disconnect(c, sealer, http, "gmail@example.com") is True
            assert await mail.disconnect(c, sealer, http, "imap@example.com") is True
        assert revoked == ["/revoke"]
        assert await c.fetchval("SELECT count(*) FROM mail_accounts") == 0
        assert await c.fetchval("SELECT count(*) FROM mail_messages") == 0

        kept = await c.fetch("SELECT id, message_id, account, merchant, amount, currency, order_ref FROM charges ORDER BY id")
        assert len(kept) == 3
        assert [r["id"] for r in kept] == [c1, c2, c3]
        assert all(r["message_id"] is None for r in kept)
        assert [(r["account"], r["merchant"], r["amount"], r["currency"]) for r in kept] == [
            ("gmail@example.com", "Anthropic", Decimal("200"), "USD"),
            ("gmail@example.com", "Amazon", Decimal("15000"), "JPY"),
            ("imap@example.com", "OpenAI", Decimal("3200"), "JPY"),
        ]

        # 3) 对脱离邮件的 charges 执行核心财务查询与同步，全部无报错且正确入账
        await c.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES ('finance.mail_since', '2026-12-01', 'test')
               ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"""
        )
        sync_res = await finance.sync_charges(c, sealer, "mail", since=date(2026, 12, 1), today=today)
        assert sync_res["imported"] == 3
        big = await finance.eligible_big_charges(c, today)
        assert any(r["merchant"] == "Amazon" for r in big)
        await finance.mark_dups(c)
        subs = await mail.subscriptions(c, today)
        assert any(s["merchant"] == "Anthropic" for s in subs["subscriptions"])
        assert any(r["merchant"] == "Amazon" for r in subs["recent"])
        digest = await domains.finance_digest(c, sealer, today)
        assert digest["period"]["expense_by_owner"]

        # 4) 验证 finance.sync_charges 对 message_id IS NULL 的同 order_ref 预授权→正式清算排重不依赖 INNER JOIN mail_messages
        preauth_id = await c.fetchval(
            """INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, order_ref, auth_stage, note)
               VALUES (NULL, 'gmail@example.com', 'Soda', 'Preauth Item', 'one_time', 44800, 'JPY', 'none', $1, 'ORD-DETACHED', 'preauth', 'detached preauth')
               RETURNING id""",
            today,
        )
        final_id = await c.fetchval(
            """INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, order_ref, auth_stage, note)
               VALUES (NULL, 'gmail@example.com', 'Soda', 'Final Item', 'one_time', 42300, 'JPY', 'none', $1, 'ORD-DETACHED', 'final', 'detached final')
               RETURNING id""",
            today,
        )
        await finance.sync_charges(c, sealer, "mail", since=date(2026, 12, 1), today=today)
        assert await c.fetchval("SELECT voided_by FROM charges WHERE id = $1", preauth_id) != ""
        assert await c.fetchval("SELECT voided_by FROM charges WHERE id = $1", final_id) == ""


@pytest.mark.asyncio(loop_scope="session")
async def test_books_events_forced_quiet_and_routed_without_inbox_or_shield(pool, clean, settings):
    """events.ingest 对 source='books' 强制 urgency='quiet'；路由后静默归档为 books_shadow:*，不进 inbox 与 shield_events。"""
    sealer = _sealer(settings)
    env = events.Env(pool=pool, sealer=sealer, settings=settings, today_fn=lambda: date(2026, 12, 10))
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

    async with pool.acquire() as c:
        r1 = await events.ingest(
            c,
            sealer,
            source="books",
            kind="reading.session",
            payload={"book_id": 1, "session_id": 10, "delta_seconds": 120},
            actor="books",
            external_id="session:10:1765368000:120",
            occurred_at=now,
            title="阅读 · 金閣寺",
            urgency="urgent",  # 即使调用方误传 urgent，也必须强制降为 quiet
        )
        r2 = await events.ingest(
            c,
            sealer,
            source="books",
            kind="reading.highlight",
            payload={"highlight_id": 99, "book_id": 1, "action": "create", "quote": "金閣は美しかった"},
            actor="books",
            external_id="highlight:99:v1765368000000000:create",
            occurred_at=now,
            title="划线 · 金閣寺",
            urgency="normal",
        )
        assert r1["created"] is True and r2["created"] is True
        urgencies = await c.fetch("SELECT id, urgency FROM events WHERE id = ANY($1::bigint[]) ORDER BY id", [r1["id"], r2["id"]])
        assert [u["urgency"] for u in urgencies] == ["quiet", "quiet"]

    stats = await events.route_pending(env, limit=20)
    assert stats["routed"] == 2
    assert stats["inbox"] == 0
    assert stats["notified"] == 0
    assert stats["failed"] == 0

    async with pool.acquire() as c:
        rows = await c.fetch(
            "SELECT kind, status, urgency, routed_to FROM events WHERE source = 'books' ORDER BY id"
        )
        assert [(r["kind"], r["status"], r["urgency"]) for r in rows] == [
            ("reading.session", "routed", "quiet"),
            ("reading.highlight", "routed", "quiet"),
        ]
        assert rows[0]["routed_to"] == "books_shadow:session:10"
        assert rows[1]["routed_to"] == "books_shadow:highlight:99:create"
        assert await events.inbox(c, sealer) == []
        assert await c.fetchval("SELECT count(*) FROM shield_events") == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_books_shadow_merged_sessions_and_highlights_reconcile_exact(pool, clean, settings):
    """连续合并阅读会话增量 + 划线创建/更新/删除 → 全部静默 routed 且 reconcile_day_reading 与 books.day_reading 100% 一致。"""
    sealer = _sealer(settings)
    tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
    now_local = datetime.now(tz)
    lo = datetime.combine(now_local.date(), datetime.min.time(), tzinfo=tz)
    hi = lo + timedelta(days=1)
    # 选取当日中段构造会话时间（确保落在 [lo, hi) 内且跨会话间隔清晰）
    t0 = lo + timedelta(hours=10)

    async with pool.acquire() as c:
        b1 = await _seed_book(c, title="金閣寺", authors="三島由紀夫")
        b2 = await _seed_book(c, title="潮騒", authors="三島由紀夫")

        # 1) Book 1 在 SESSION_MERGE_GAP(15m) 内连续 3 次上报增量（合并为 1 条 session，总计 180+240+300=720s）
        await books.save_reading(
            c, b1, cfi="epubcfi(/6/4!/4/2)", fraction=0.10, chapter_title="第一章",
            session_seconds=180, client="web", now=t0, sealer=sealer, actor="owner:test",
        )
        await books.save_reading(
            c, b1, cfi="epubcfi(/6/4!/4/6)", fraction=0.22, chapter_title="",
            session_seconds=240, client="web", now=t0 + timedelta(minutes=5), sealer=sealer, actor="owner:test",
        )
        await books.save_reading(
            c, b1, cfi="epubcfi(/6/6!/4/2)", fraction=0.35, chapter_title="第二章",
            session_seconds=300, client="web", now=t0 + timedelta(minutes=10), sealer=sealer, actor="owner:test",
        )
        # 2) Book 1 另一客户端（ios）在 45 分钟后新开会话（180s → Book 1 当日总计 900s = 15 分钟，最新进度 48% 第三章）
        await books.save_reading(
            c, b1, cfi="epubcfi(/6/8!/4/2)", fraction=0.48, chapter_title="第三章",
            session_seconds=180, client="ios", now=t0 + timedelta(minutes=45), sealer=sealer, actor="owner:test",
        )
        # 3) session_seconds=0（counted=False）：只改进度不产生影子阅读时长事件
        await books.save_reading(
            c, b1, cfi="epubcfi(/6/8!/4/4)", fraction=0.49, chapter_title="第三章",
            session_seconds=0, client="ios", now=t0 + timedelta(minutes=46), sealer=sealer, actor="owner:test",
        )
        # 4) Book 2 前一天读 10 分钟（不应计入今日窗口），再当日读 5 分钟
        await books.save_reading(
            c, b2, cfi="epubcfi(/6/2!/4/1)", fraction=0.05, chapter_title="楔子",
            session_seconds=600, client="web", now=t0 - timedelta(days=1), sealer=sealer, actor="owner:test",
        )
        await books.save_reading(
            c, b2, cfi="epubcfi(/6/2!/4/2)", fraction=0.15, chapter_title="序章",
            session_seconds=300, client="web", now=t0 + timedelta(hours=2), sealer=sealer, actor="owner:test",
        )

        # 验证主表确实把前 3 次 web 上报合并成了 1 条 720s 会话，且 events 存了 3 条独立增量 delta_seconds
        web_sessions = await c.fetch(
            "SELECT id, duration_seconds FROM book_reading_sessions WHERE book_id = $1 AND client = 'web'",
            b1,
        )
        assert len(web_sessions) == 1
        merged_sid = int(web_sessions[0]["id"])
        assert web_sessions[0]["duration_seconds"] == 720

        ev_sess = await c.fetch(
            "SELECT external_id, payload, urgency FROM events WHERE source = 'books' AND kind = 'reading.session' ORDER BY id"
        )
        # 3(b1 web) + 1(b1 ios) + 1(b2 today) + 1(b2 yesterday) = 6 条
        assert len(ev_sess) == 6
        assert all(r["urgency"] == "quiet" for r in ev_sess)
        merged_evs = [
            (r["external_id"], json.loads(sealer.open(r["payload"])))
            for r in ev_sess
            if json.loads(sealer.open(r["payload"]))["session_id"] == merged_sid
        ]
        assert [p["delta_seconds"] for _, p in merged_evs] == [180, 240, 300]
        assert all(ext.startswith(f"session:{merged_sid}:") for ext, _ in merged_evs)

        # 5) 划线生命周期：H1 创建→更新、H2 创建→删除、H3 创建(空想法)→幂等补想法、H4 第二本书创建
        h1 = await books.add_highlight(
            c, b1, cfi="epubcfi(/6/4!/4/2,/1:0,/1:8)", quote="金閣はそこにあった",
            note="初读", chapter_title="第一章", color="amber", sealer=sealer, actor="owner:test",
        )
        await books.update_highlight(
            c, b1, h1["highlight"]["id"], note="重读后改了想法", color="rose", sealer=sealer, actor="owner:test",
        )
        h2 = await books.add_highlight(
            c, b1, cfi="epubcfi(/6/6!/4/2,/1:0,/1:6)", quote="将被删除的划线",
            note="临时记一下", chapter_title="第二章", color="sky", sealer=sealer, actor="owner:test",
        )
        await books.delete_highlight(c, b1, h2["highlight"]["id"], sealer=sealer, actor="owner:test")
        h3 = await books.add_highlight(
            c, b1, cfi="epubcfi(/6/8!/4/2,/1:0,/1:9)", quote="幂等补想法原文",
            note="", chapter_title="第三章", color="mint", sealer=sealer, actor="owner:test",
        )
        h3_retry = await books.add_highlight(
            c, b1, cfi="epubcfi(/6/8!/4/2,/1:0,/1:9)", quote="幂等补想法原文",
            note="补上的想法", chapter_title="第三章", color="mint", sealer=sealer, actor="owner:test",
        )
        assert h3["highlight"]["id"] == h3_retry["highlight"]["id"] and h3_retry["created"] is False
        await books.add_highlight(
            c, b2, cfi="epubcfi(/6/2!/4/2,/1:0,/1:5)", quote="海風が吹く",
            note="岛上的风", chapter_title="序章", color="violet", sealer=sealer, actor="owner:test",
        )

    # 6) 路由所有待处理事件：全部静默 routed，不进 inbox、不产 shield_events、不通知
    env = events.Env(pool=pool, sealer=sealer, settings=settings, today_fn=lambda: now_local.date())
    stats = await events.route_pending(env, limit=50)
    assert stats["routed"] == 13  # 6 sessions + 7 highlight events (h1 create+update, h2 create+delete, h3 create+update, h4 create)
    assert stats["inbox"] == 0
    assert stats["ignored"] == 0
    assert stats["failed"] == 0
    assert stats["notified"] == 0

    async with pool.acquire() as c:
        all_evs = await c.fetch("SELECT status, urgency, routed_to FROM events WHERE source = 'books'")
        assert len(all_evs) == 13
        assert all(r["status"] == "routed" and r["urgency"] == "quiet" and r["routed_to"].startswith("books_shadow:") for r in all_evs)
        assert await events.inbox(c, sealer) == []
        assert await c.fetchval("SELECT count(*) FROM shield_events") == 0

        # 7) 逐字段对账：reconcile_day_reading 与 books.day_reading 100% 一致
        primary = await books.day_reading(c, lo, hi)
        shadow = await books_events.shadow_day_reading(c, sealer, lo, hi)
        rec = await books_events.reconcile_day_reading(c, sealer, lo, hi)
        assert rec["matched"] is True, f"reconcile diffs: {rec['diffs']}"
        assert rec["diffs"] == []
        assert shadow == primary
        assert primary["books"] == [
            {"book_id": b1, "title": "金閣寺", "authors": "三島由紀夫", "minutes": 15, "percent": 48, "chapter": "第三章"},
            {"book_id": b2, "title": "潮騒", "authors": "三島由紀夫", "minutes": 5, "percent": 15, "chapter": "序章"},
        ]
        assert primary["highlights"] == [
            {"book_id": b1, "title": "金閣寺", "quote": "金閣はそこにあった", "note": "重读后改了想法", "chapter": "第一章"},
            {"book_id": b1, "title": "金閣寺", "quote": "幂等补想法原文", "note": "补上的想法", "chapter": "第三章"},
            {"book_id": b2, "title": "潮騒", "quote": "海風が吹く", "note": "岛上的风", "chapter": "序章"},
        ]

        # 8) 若主表被绕过直改导致漂移，reconcile_day_reading 必须逐字段检出差异
        await c.execute("UPDATE book_highlights SET note = '漂移后的想法' WHERE id = $1", h1["highlight"]["id"])
        drift = await books_events.reconcile_day_reading(c, sealer, lo, hi)
        assert drift["matched"] is False
        assert any(
            d["section"] == "highlights" and d["index"] == 0 and d["field"] == "note"
            and d["primary"] == "漂移后的想法" and d["shadow"] == "重读后改了想法"
            for d in drift["diffs"]
        )


@pytest.mark.asyncio(loop_scope="session")
async def test_books_shadow_failure_does_not_block_primary_writes(pool, clean, monkeypatch):
    """影子投递异常或密钥未配时绝不阻断 books 主表写入。"""
    now = datetime(2026, 12, 10, 11, 0, tzinfo=timezone.utc)
    bad_sealer = Sealer("")  # ready == False

    class _ExplodingSealer(Sealer):
        def __init__(self) -> None:
            super().__init__("")

        @property
        def ready(self) -> bool:
            return True

        def seal(self, text: str) -> str:
            raise RuntimeError("simulated seal crash")

    async with pool.acquire() as c:
        bid = await _seed_book(c, title="雪国", authors="川端康成")
        # 1) 未配置密钥（ready=False）：主写入正常成功
        res1 = await books.save_reading(
            c, bid, cfi="epubcfi(/6/2!/4/2)", fraction=0.2, chapter_title="第一章",
            session_seconds=120, client="web", now=now, sealer=bad_sealer,
        )
        assert res1["ok"] is True and res1["counted_seconds"] == 120

        # 2) 加密器抛异常：SAVEPOINT 回滚影子写入，主写入照常提交
        res2 = await books.add_highlight(
            c, bid, cfi="epubcfi(/6/2!/4/2,/1:0,/1:5)", quote="国境の長いトンネル",
            note="名句", chapter_title="第一章", sealer=_ExplodingSealer(),
        )
        assert res2["ok"] is True and res2["created"] is True
        assert await c.fetchval("SELECT count(*) FROM book_reading_sessions WHERE book_id = $1", bid) == 1
        assert await c.fetchval("SELECT count(*) FROM book_highlights WHERE book_id = $1", bid) == 1
