"""独立感知同步：调度、锁、失败不结案、恢复、暂停/静音、重启状态与 W3-3（仅保留结构化邮件待办，不再硬阈值造伪心事）。"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import heart, mail, sense_distill, sense_sync
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer


@pytest.fixture
def sealer(settings) -> Sealer:
    return Sealer(settings.seal_key.get_secret_value())


async def _insert_mail_todo(
    conn,
    sealer: Sealer,
    msg_id: str,
    domain: str,
    kind: str,
    summary: str,
    now: datetime,
) -> str:
    await conn.execute(
        """INSERT INTO mail_accounts(email, refresh_token, scope, connected_by)
           VALUES ('me@example.com', $1, 'gmail.readonly', 'test')
           ON CONFLICT (email) DO NOTHING""",
        sealer.seal("tok"),
    )
    await conn.execute(
        """INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, sender, status)
           VALUES ($1, 'me@example.com', $2, $3, $4, $5, 'done')
           ON CONFLICT (id) DO NOTHING""",
        msg_id, now, domain, sealer.seal(summary), sealer.seal(f"sender@{domain}"),
    )
    await conn.execute(
        """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, action_kind, can_agent_act)
           VALUES ($1, 'me@example.com', $2, $3, $4, $5, $6, $7, true, 'draft_reply', true)
           ON CONFLICT (message_id) DO UPDATE SET needs_action=true, done_at=NULL, received_at=EXCLUDED.received_at""",
        msg_id, now, sealer.seal(f"sender@{domain}"), domain, kind, sealer.seal(summary), sealer.seal("回复处理"),
    )
    return f"mail:todo:{mail.todo_key(domain, kind)}"


async def _clear_mail_todo(conn, msg_id: str) -> None:
    await conn.execute("DELETE FROM mail_info WHERE message_id=$1", msg_id)
    await conn.execute("DELETE FROM mail_messages WHERE id=$1", msg_id)


@pytest.mark.asyncio(loop_scope="session")
async def test_sync_creates_mail_concern_and_no_synthetic_sleep_concern(pool, sealer):
    today = date(2026, 11, 14)
    now = datetime(2026, 11, 14, 10, 0, tzinfo=timezone.utc)
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO health_metrics(kind, value, unit, on_date, created_by, source) VALUES ('睡眠', 4.1, '小时', $1, 'test', 'test')",
            today,
        )
        key = await _insert_mail_todo(conn, sealer, "ss-m1", "lab-sync1.example.jp", "school", "中期发表资料周五前提交", now)

    out = await sense_sync.sync_once(pool, sealer, today, now)
    assert out.get("ok") is True
    assert out.get("llm") is False
    assert out["added"] >= 1
    assert out["sources"]["mail"]["ok"] is True
    assert out["sources"]["mail"]["n"] >= 1
    # Stage 1：不再对未计算的 health 伪造 ok=True，只保留真实工作的 mail 源
    assert "health" not in out["sources"]

    async with pool.acquire() as conn:
        assert await conn.fetchrow("SELECT key FROM concerns WHERE key=$1", f"life:sleep:{today.isoformat()}") is None
        row = await conn.fetchrow("SELECT key, status, origin FROM concerns WHERE key=$1", key)
        assert row is not None and row["origin"] == "mail" and row["status"] == "open"
        st = await sense_sync.status(conn)
        assert st["enabled"] is True and st["depends_on_heart"] is False and st["last_ok_at"]
        assert st["last_run"].get("added", 0) >= 1
        blob = await conn.fetchval("SELECT value FROM settings WHERE key=$1", sense_sync.LAST_RUN_KEY)
        assert "中期发表资料" not in (blob or "")  # 观测 JSON 不泄私人正文
        await _clear_mail_todo(conn, "ss-m1")


@pytest.mark.asyncio(loop_scope="session")
async def test_idempotent_no_duplicate(pool, sealer):
    today = date(2026, 11, 15)
    now = datetime(2026, 11, 15, 11, 0, tzinfo=timezone.utc)
    async with pool.acquire() as conn:
        key = await _insert_mail_todo(conn, sealer, "ss-m2", "lab-sync2.example.jp", "school", "幂等测试邮件", now)
    a = await sense_sync.sync_once(pool, sealer, today, now)
    b = await sense_sync.sync_once(pool, sealer, today, now)
    assert a["added"] >= 1
    assert b["added"] == 0
    async with pool.acquire() as conn:
        n = await conn.fetchval("SELECT count(*) FROM concerns WHERE key=$1", key)
        assert int(n) == 1
        await _clear_mail_todo(conn, "ss-m2")


@pytest.mark.asyncio(loop_scope="session")
async def test_concurrent_lock_busy(pool, sealer):
    today = date(2026, 11, 16)
    now = datetime(2026, 11, 16, 9, 0, tzinfo=timezone.utc)

    async def holder():
        async with pool.acquire() as conn:
            assert await conn.fetchval("SELECT pg_try_advisory_lock(hashtext($1))", sense_sync.LOCK_KEY)
            await asyncio.sleep(0.4)
            await conn.execute("SELECT pg_advisory_unlock(hashtext($1))", sense_sync.LOCK_KEY)

    task = asyncio.create_task(holder())
    await asyncio.sleep(0.05)
    out = await sense_sync.sync_once(pool, sealer, today, now)
    await task
    assert out.get("busy") is True


@pytest.mark.asyncio(loop_scope="session")
async def test_source_failure_does_not_auto_close(pool, sealer, monkeypatch):
    today = date(2026, 11, 17)
    now = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)
    async with pool.acquire() as conn:
        key = await _insert_mail_todo(conn, sealer, "ss-m3", "lab-sync3.example.jp", "work", "来源失败测试", now)
    await sense_sync.sync_once(pool, sealer, today, now)
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT status FROM concerns WHERE key=$1", key) == "open"
        await _clear_mail_todo(conn, "ss-m3")

    async def boom(*_a, **_k):
        raise RuntimeError("mail_down")

    monkeypatch.setattr(sense_distill, "_from_mail", boom)
    out = await sense_sync.sync_once(pool, sealer, today, now)
    assert out["sources"]["mail"]["ok"] is False
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT status FROM concerns WHERE key=$1", key) == "open"


@pytest.mark.asyncio(loop_scope="session")
async def test_source_ok_empty_closes_then_reopens(pool, sealer):
    today = date(2026, 11, 18)
    now = datetime(2026, 11, 18, 13, 0, tzinfo=timezone.utc)
    async with pool.acquire() as conn:
        key = await _insert_mail_todo(conn, sealer, "ss-m4", "lab-sync4.example.jp", "work", "自动结案再重开", now)
    await sense_sync.sync_once(pool, sealer, today, now)

    async with pool.acquire() as conn:
        await _clear_mail_todo(conn, "ss-m4")
    out = await sense_sync.sync_once(pool, sealer, today, now)
    assert out["sources"]["mail"]["ok"] is True
    assert out["closed"] >= 1
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT status FROM concerns WHERE key=$1", key) == "closed"

    async with pool.acquire() as conn:
        await _insert_mail_todo(conn, sealer, "ss-m4", "lab-sync4.example.jp", "work", "自动结案再重开", now)
    out2 = await sense_sync.sync_once(pool, sealer, today, now)
    assert out2["reopened"] >= 1
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT status FROM concerns WHERE key=$1", key) == "open"
        await _clear_mail_todo(conn, "ss-m4")


@pytest.mark.asyncio(loop_scope="session")
async def test_paused_and_muted_not_auto_restored(pool, sealer):
    today = date(2026, 11, 19)
    now = datetime(2026, 11, 19, 10, 0, tzinfo=timezone.utc)
    async with pool.acquire() as conn:
        key = await _insert_mail_todo(conn, sealer, "ss-m5", "lab-sync5.example.jp", "work", "暂停静音测试", now)
    await sense_sync.sync_once(pool, sealer, today, now)
    async with pool.acquire() as conn:
        cid = await conn.fetchval("SELECT id FROM concerns WHERE key=$1", key)
        await heart.set_paused(conn, sealer, cid, "", True, now, note="先停")
    out = await sense_sync.sync_once(pool, sealer, today, now)
    assert out.get("reopened", 0) == 0
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT status FROM concerns WHERE key=$1", key) == "paused"
        await heart.set_paused(conn, sealer, cid, "", False, now)
        await heart.user_mark(conn, sealer, cid, "mute", "", now)
    await sense_sync.sync_once(pool, sealer, today, now)
    async with pool.acquire() as conn:
        r = await conn.fetchrow("SELECT status, user_mark FROM concerns WHERE key=$1", key)
        assert r["status"] == "dropped" and r["user_mark"] == "mute"
        await _clear_mail_todo(conn, "ss-m5")


@pytest.mark.asyncio(loop_scope="session")
async def test_disabled_skips_until_force(pool, sealer):
    today = date(2026, 11, 20)
    now = datetime(2026, 11, 20, 8, 0, tzinfo=timezone.utc)
    async with pool.acquire() as conn:
        await sense_sync.set_enabled(conn, False)
        await _insert_mail_todo(conn, sealer, "ss-m6", "lab-sync6.example.jp", "work", "禁用测试", now)
    out = await sense_sync.sync_once(pool, sealer, today, now)
    assert out.get("skipped") == "disabled"
    out2 = await sense_sync.sync_once(pool, sealer, today, now, force=True)
    assert out2.get("ok") is True
    async with pool.acquire() as conn:
        await sense_sync.set_enabled(conn, True)
        await _clear_mail_todo(conn, "ss-m6")


@pytest.mark.asyncio(loop_scope="session")
async def test_trust_labels_not_user_confirmed_for_extracted_mail(pool, sealer):
    today = date(2026, 11, 23)
    now = datetime(2026, 11, 23, 10, 0, tzinfo=timezone.utc)
    async with pool.acquire() as conn:
        key = await _insert_mail_todo(conn, sealer, "ss-m7", "lab-sync7.example.jp", "school", "可信度标签测试", now)
        pack = await sense_distill.collect_life_mail(conn, sealer, today, now)
        await _clear_mail_todo(conn, "ss-m7")
    item = next(c for c in pack["mail"] if c["key"] == key)
    assert item["evidence"][0]["trust"] == "source_extracted"
    assert "user_confirmed" not in item["why"]
    assert pack["life"] == []


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_context_reads_pursuing_after_sync(pool, sealer, monkeypatch):
    from hakoniwa import nijika_mcp

    today = date(2026, 11, 24)
    now = datetime(2026, 11, 24, 10, 0, tzinfo=timezone.utc)
    async with pool.acquire() as conn:
        key = await _insert_mail_todo(conn, sealer, "ss-m8", "lab-sync8.example.jp", "school", "上下文读取测试", now)
    await sense_sync.sync_once(pool, sealer, today, now)

    st = SimpleNamespace(
        pool=pool,
        sealer=sealer,
        brain=SimpleNamespace(today_fn=lambda: today, now_fn=lambda: now, settings=None),
        settings=None,
        nenrin=SimpleNamespace(facts=AsyncMock(return_value=[])),
    )
    who = Principal(
        kind="key", name="nijika-home",
        scopes=frozenset({"read", "write", "sealed", "mail", "nijika"}), via="test",
    )
    monkeypatch.setattr("hakoniwa.nijika_mcp.insight.brief", AsyncMock(return_value=""))
    out = await nijika_mcp.nijika_context_op(st, who, day="")
    assert out["ok"]
    assert out.get("sense_sync", {}).get("llm") is False
    purs = out.get("pursuing") or []
    assert any(str(c.get("key") or "") == key for c in purs)
    async with pool.acquire() as conn:
        await _clear_mail_todo(conn, "ss-m8")


@pytest.mark.asyncio(loop_scope="session")
async def test_independent_of_heart_enabled(pool, sealer):
    today = date(2026, 11, 25)
    now = datetime(2026, 11, 25, 7, 0, tzinfo=timezone.utc)
    async with pool.acquire() as conn:
        await heart.set_enabled(conn, False, "test")
        key = await _insert_mail_todo(conn, sealer, "ss-m9", "lab-sync9.example.jp", "school", "独立开关测试", now)
        assert await sense_sync.enabled(conn) is True
    out = await sense_sync.sync_once(pool, sealer, today, now)
    assert out.get("ok") is True and out.get("added", 0) >= 1
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT 1 FROM concerns WHERE key=$1 AND status='open'", key)
        await _clear_mail_todo(conn, "ss-m9")


@pytest.mark.asyncio(loop_scope="session")
async def test_manual_close_not_reopened_and_pack_helpers(pool, sealer):
    from hakoniwa import domains, feedback, pack_fit

    today = date(2026, 11, 26)
    now = datetime(2026, 11, 26, 10, 0, tzinfo=timezone.utc)
    # 1) 虹夏 think 手动结案的挂念，下一轮 sense_sync 不得捞回
    async with pool.acquire() as conn:
        key = await _insert_mail_todo(conn, sealer, "ss-m10", "lab-sync10.example.jp", "work", "手动结案测试", now)
    await sense_sync.sync_once(pool, sealer, today, now)
    async with pool.acquire() as conn:
        cid = await conn.fetchval("SELECT id FROM concerns WHERE key=$1", key)
        old_log = await conn.fetchval("SELECT log FROM concerns WHERE id=$1", cid)
        new_log = heart._log_add(sealer, old_log, "think", "已知悉，收掉不再重复提", now)  # noqa: SLF001
        await conn.execute("UPDATE concerns SET status='closed', log=$2 WHERE id=$1", cid, new_log)
    out = await sense_sync.sync_once(pool, sealer, today, now)
    assert out["reopened"] == 0
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT status FROM concerns WHERE id=$1", cid) == "closed"
        await _clear_mail_todo(conn, "ss-m10")

    # 2) 足迹瘦身滤空地名并合并相邻同名停留
    pack = {"rhythm": {"footprints": {"today": [
        {"place_name": "家", "at": "08:00", "departed_at": "09:00"},
        {"place_name": "", "at": "08:30", "departed_at": "09:05"},
        {"place_name": "家", "at": "09:05", "departed_at": "10:00"},
    ], "yesterday": []}}}
    pack_fit.slim_footprints(pack)
    assert pack["rhythm"]["footprints"]["today"] == [{"place_name": "家", "at": "08:00", "departed_at": "10:00"}]

    # 3) 纯旁白 music.first 超时 10 分钟不计入 ignored；代词人名拦截；逾期子步骤统计
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO nijika_offers (owner, kind, line, options, outcome, shown_at) VALUES ('owner:x','music.first','这首是翻唱','[]','shown',$1)",
            now - timedelta(hours=2),
        )
        rows = await feedback.offer_stats(conn)
        mf = next(r for r in rows if r["kind"] == "music.first")
        assert mf["shown"] >= 1 and mf["ignored"] == 0

        with pytest.raises(domains.Invalid):
            await domains.create(conn, domains.COLLECTIONS["people"], {"name": "女朋友", "relation": "伴侣"}, sealer, "test", "mcp")
        g = await domains.create(conn, domains.COLLECTIONS["goals"], {"title": "测试目标", "area": "学习", "status": "进行中"}, sealer, "test", "mcp")
        await domains.add_goal_steps(conn, g["id"], [{"title": "逾期步骤", "due": "2026-11-10"}], "test", "mcp")
        dig = next(x for x in await domains.goals_digest(conn, today) if x["id"] == g["id"])
        assert dig["overdue_steps"] == 1 and dig["earliest_overdue_due"] == "2026-11-10"
