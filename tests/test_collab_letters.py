"""协作者留话：默认关闭，只给点名的 grokbot 钥匙收取，回执不可信，不进主对话。"""

from pathlib import Path

import asyncpg
import httpx
import pytest
from starlette.applications import Starlette

from hakoniwa import collab_letters as letters
from hakoniwa import nijika_bridge
from hakoniwa.auth import Authenticator, Principal, ScopeError, allows, can_nijika, create_key
from hakoniwa.seal import Sealer

PRIVATE = "不要出现的私人原话"
ROOT = Path(__file__).resolve().parents[1]


def _sealer(settings):
    return Sealer(settings.seal_key.get_secret_value())


def _bind(monkeypatch, pool, settings, sealer):
    monkeypatch.setattr(letters.state, "settings", settings, raising=False)
    monkeypatch.setattr(letters.state, "pool", pool, raising=False)
    monkeypatch.setattr(letters.state, "auth", Authenticator(pool, settings), raising=False)
    monkeypatch.setattr(letters.state, "sealer", sealer, raising=False)


async def _key(conn, name, scopes):
    raw = await create_key(conn, name, scopes)
    row = await conn.fetchrow("SELECT id, scopes FROM api_keys WHERE name=$1 ORDER BY id DESC LIMIT 1", name)
    return raw, int(row["id"]), list(row["scopes"])


@pytest.mark.asyncio(loop_scope="session")
async def test_disabled_length_and_rate(pool, clean, settings, monkeypatch):
    sealer = _sealer(settings)
    off = settings.model_copy(update={"collab_letter_key_ids": (), "dev_owner": False})
    _bind(monkeypatch, pool, off, sealer)
    her = Principal("key", "nijika", frozenset({"nijika"}))
    async with pool.acquire() as conn:
        with pytest.raises(ScopeError, match="未启用"):
            await letters.leave(conn, sealer, her, text="合成请求", collaborator="grokbot", origin="task-off")
        with pytest.raises(letters.CollabLetterError):
            await letters.leave(conn, sealer, her, text="x" * (letters.BODY_MAX + 1), collaborator="grokbot")
    on = off.model_copy(update={"collab_letter_key_ids": (1,)})
    monkeypatch.setattr(letters.state, "settings", on)
    async with pool.acquire() as conn:
        for n in range(letters.HOUR_LIMIT):
            made = await letters.leave(conn, sealer, her, text=f"合成 {n}", collaborator="grokbot", origin=f"task-{n}")
            assert made["from_untrusted"] is True
        with pytest.raises(letters.CollabLetterError, match="上限"):
            await letters.leave(conn, sealer, her, text="再一条", collaborator="grokbot", origin="task-extra")


@pytest.mark.asyncio(loop_scope="session")
async def test_allowlist_scope_and_revoke(pool, clean, settings, monkeypatch):
    sealer = _sealer(settings)
    async with pool.acquire() as conn:
        grok, gid, grok_scopes = await _key(conn, "grokbot", ["collab_letter"])
        other, oid, _ = await _key(conn, "other-bot", ["collab_letter"])
        broad, _, broad_scopes = await _key(conn, "broad-bot", ["read", "write", "sealed", "nijika", "together", "agent_chat"])
        plain, _, _ = await _key(conn, "plain-bot", ["read", "write", "sealed"])
    off = settings.model_copy(update={"collab_letter_key_ids": (), "dev_owner": False})
    on = off.model_copy(update={"collab_letter_key_ids": (gid,)})
    named_wrong = off.model_copy(update={"collab_letter_key_ids": (oid,)})
    _bind(monkeypatch, pool, on, sealer)
    her = Principal("key", "nijika", frozenset({"nijika"}))
    writer = Principal("key", "plain-bot", frozenset({"read", "write", "sealed"}))
    assert can_nijika(Principal("key", "grokbot", frozenset({"collab_letter"}))) is False
    assert allows(frozenset({"collab_letter"}), "sealed_data") is False
    assert allows(frozenset({"collab_letter"}), "butler_turn") is False
    assert allows(frozenset({"write", "sealed"}), "collab_letter") is False
    assert allows(frozenset({"nijika"}), "collab_letter") is False
    async with pool.acquire() as conn:
        with pytest.raises(PermissionError):
            await letters.leave(conn, sealer, writer, text="不该留下", collaborator="grokbot")
        made = await letters.leave(conn, sealer, her, text="合成请求", collaborator="grokbot", origin="task-revoke")
    transport = httpx.ASGITransport(app=Starlette(routes=letters.routes()))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        async def post(key, path, body):
            headers = {"Authorization": f"Bearer {key}"} if key else {}
            return await client.post(path, json=body, headers=headers)

        assert (await post(broad, "/api/collab-letters/take", {})).status_code == 403
        assert (await post(plain, "/api/collab-letters/take", {})).status_code == 403
        assert (await post(None, "/api/collab-letters/take", {})).status_code == 401
        monkeypatch.setattr(letters.state, "settings", named_wrong)
        assert (await post(other, "/api/collab-letters/take", {})).status_code == 403
        monkeypatch.setattr(letters.state, "settings", on)
        assert (await post(other, "/api/collab-letters/take", {})).status_code == 403
        monkeypatch.setattr(letters.state, "settings", off)
        revoked = await post(grok, "/api/collab-letters/take", {})
        assert revoked.status_code == 403
    async with pool.acquire() as conn:
        state = await conn.fetchval("SELECT state FROM collab_letters WHERE public_id=$1", made["public_id"])
        assert state == "cancelled"
        still = await conn.fetchval("SELECT scopes FROM api_keys WHERE id=$1", gid)
        assert list(still) == grok_scopes == ["collab_letter"]
        broad_now = await conn.fetchval("SELECT scopes FROM api_keys WHERE id=(SELECT id FROM api_keys WHERE name='broad-bot')")
        assert list(broad_now) == broad_scopes
        assert "collab_letter" not in broad_now


@pytest.mark.asyncio(loop_scope="session")
async def test_round_trip_untrusted_receipt_skips_main_and_together(pool, clean, settings, monkeypatch):
    sealer = _sealer(settings)
    async with pool.acquire() as conn:
        grok, gid, _ = await _key(conn, "grokbot", ["collab_letter"])
        main_id = await conn.fetchval(
            "INSERT INTO chat_threads(pin_key, created_by) VALUES ('main', '') RETURNING id"
        )
        await conn.execute(
            """INSERT INTO chat_messages(thread_id, role, speaker, parts, status)
               VALUES ($1, 'user', 'user', $2, 'done')""",
            main_id, sealer.seal(PRIVATE),
        )
        await conn.execute(
            """INSERT INTO together_talks(started_by, state, lines)
               VALUES ('nijika', 'waiting', 'together-marker')"""
        )
        origin_id = await conn.fetchval(
            """INSERT INTO nijika_inbox(sender, content, task_kind, bridge_status, job, payload)
               VALUES ('key:grokbot', 'synthetic-origin', 'user_chat', 'claimed', 'ask', $1::jsonb)
               RETURNING id""",
            {"context": {
                "actor": "key:grokbot", "agent_chat": True, "main_thread": False,
                "wake": {"trusted_input": False},
            }},
        )
        before_msgs = await conn.fetchval("SELECT count(*) FROM chat_messages WHERE thread_id=$1", main_id)
    on = settings.model_copy(update={"collab_letter_key_ids": (gid,), "dev_owner": False})
    _bind(monkeypatch, pool, on, sealer)
    her = Principal("key", "nijika", frozenset({"nijika"}))
    token = nijika_bridge.set_mcp_turn_meta({"task_id": origin_id, "lane": "chat"})
    try:
        async with pool.acquire() as conn:
            made = await letters.leave(
                conn, sealer, her, text="合成请求：请只回这一句", collaborator="grokbot", origin="task-opaque-1",
            )
    finally:
        nijika_bridge.reset_mcp_turn_meta(token)
    assert made["from_untrusted"] is True and made["origin_ref"] == "task-opaque-1"
    transport = httpx.ASGITransport(app=Starlette(routes=letters.routes()))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        taken = await client.post(
            "/api/collab-letters/take", json={}, headers={"Authorization": f"Bearer {grok}"},
        )
        assert taken.status_code == 200, taken.text
        body = taken.json()
        assert PRIVATE not in taken.text
        letter = body["letters"][0]
        assert letter == {
            "public_id": made["public_id"],
            "collaborator": "grokbot",
            "origin_ref": "task-opaque-1",
            "from_untrusted": True,
            "text": "合成请求：请只回这一句",
        }
        assert "origin_task_id" not in letter
        returned = await client.post(
            "/api/collab-letters/return",
            json={"public_id": made["public_id"], "text": "合成回执已完成"},
            headers={"Authorization": f"Bearer {grok}"},
        )
        assert returned.status_code == 200, returned.text
        assert returned.json()["held"] is False
        for text, expected in (("合成回执已完成", 200), ("另一份结果", 400)):
            retry = await client.post("/api/collab-letters/return",
                json={"public_id": made["public_id"], "text": text}, headers={"Authorization": f"Bearer {grok}"})
            assert retry.status_code == expected
            if expected == 200:
                assert retry.json()["duplicate"]
        extra = await client.post(
            "/api/collab-letters/return",
            json={"public_id": made["public_id"], "text": "合成回执已完成", "tell_thread": str(main_id)},
            headers={"Authorization": f"Bearer {grok}"},
        )
        assert extra.status_code == 400
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM chat_messages WHERE thread_id=$1", main_id) == before_msgs
        assert await conn.fetchval("SELECT lines FROM together_talks") == "together-marker"
        assert await conn.fetchval("SELECT count(*) FROM together_talks") == 1
        receipt = await conn.fetchrow(
            "SELECT job, payload, content FROM nijika_inbox WHERE job='collab_receipt' ORDER BY id DESC LIMIT 1"
        )
        ctx = receipt["payload"]["context"]
        assert receipt["job"] == "collab_receipt"
        assert ctx["wake"]["trusted_input"] is False
        assert ctx["origin_ref"] == "task-opaque-1"
        assert ctx["origin_task_id"] == origin_id
        assert "tell" not in ctx and "tell_thread" not in ctx and "_caller_scopes" not in ctx
        assert PRIVATE not in sealer.open(receipt["content"])
        assert "不可信" in sealer.open(receipt["content"])
        parsed = nijika_bridge._turn_ctx_from_dict(ctx, sender="collab_letter")
        assert parsed["trusted_input"] is False
        assert parsed["caller_scopes"] == frozenset()
        assert "nijika" not in (parsed["caller_scopes"] or ())
        read = await letters.read_letters(conn, sealer, her)
        assert read["letters"][0]["reply"] == "合成回执已完成"
        assert read["letters"][0]["state"] == "returned"
        assert await conn.fetchval("SELECT count(*) FROM nijika_inbox WHERE job='collab_receipt'") == 1
        await letters.leave(conn, sealer, her, text="同任务另一问", collaborator="grokbot", origin=made["origin_ref"])
        exact = await letters.read_letters(conn, sealer, her, public_id=made["public_id"])
        assert exact["untrusted_content"] and exact["letters"] == read["letters"]
        assert not (await letters.read_letters(conn, sealer, her, public_id="missing"))["letters"]


@pytest.mark.asyncio(loop_scope="session")
async def test_main_chat_origin_stays_on_the_letter(pool, clean, settings, monkeypatch):
    sealer = _sealer(settings)
    async with pool.acquire() as conn:
        grok, gid, _ = await _key(conn, "grokbot", ["collab_letter"])
        main_id = await conn.fetchval(
            "INSERT INTO chat_threads(pin_key, created_by) VALUES ('main', '') RETURNING id"
        )
        await conn.execute(
            """INSERT INTO chat_messages(thread_id, role, speaker, parts) VALUES ($1, 'user', 'user', $2)""",
            main_id, sealer.seal(PRIVATE),
        )
        origin_id = await conn.fetchval(
            """INSERT INTO nijika_inbox(sender, content, task_kind, bridge_status, job, payload)
               VALUES ('owner', 'synthetic-main', 'user_chat', 'claimed', 'ask', $1::jsonb)
               RETURNING id""",
            {"context": {
                "actor": "owner", "chat_thread_id": main_id,
                "wake": {"trusted_input": True},
            }},
        )
        inbox_before = await conn.fetchval("SELECT count(*) FROM nijika_inbox")
        msg_before = await conn.fetchval("SELECT count(*) FROM chat_messages")
    on = settings.model_copy(update={"collab_letter_key_ids": (gid,), "dev_owner": False})
    _bind(monkeypatch, pool, on, sealer)
    her = Principal("key", "nijika", frozenset({"nijika"}))
    token = nijika_bridge.set_mcp_turn_meta({"task_id": origin_id, "lane": "chat"})
    try:
        async with pool.acquire() as conn:
            made = await letters.leave(conn, sealer, her, text="主对话里的合成请求", collaborator="grokbot")
            assert made["from_untrusted"] is False
    finally:
        nijika_bridge.reset_mcp_turn_meta(token)
    transport = httpx.ASGITransport(app=Starlette(routes=letters.routes()))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        headers = {"Authorization": f"Bearer {grok}"}
        taken = await client.post("/api/collab-letters/take", json={}, headers=headers)
        assert taken.status_code == 200
        assert taken.json()["letters"][0]["from_untrusted"] is False
        assert PRIVATE not in taken.text
        returned = await client.post(
            "/api/collab-letters/return",
            json={"public_id": made["public_id"], "text": "只留在留话上"},
            headers=headers,
        )
        assert returned.status_code == 200, returned.text
        assert returned.json()["held"] is True
        assert returned.json()["receipt_task_id"] is None
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM nijika_inbox") == inbox_before
        assert await conn.fetchval("SELECT count(*) FROM chat_messages") == msg_before
        assert await conn.fetchval(
            "SELECT count(*) FROM nijika_inbox WHERE payload::text LIKE '%tell_thread%'"
        ) == 0
        seen = await letters.read_letters(conn, sealer, her)
        assert seen["letters"][0]["reply"] == "只留在留话上"
        assert seen["letters"][0]["hold_main"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_migration_rollback_is_reversible(pool, clean):
    path = ROOT / "hakoniwa" / "migrations" / "rollback" / "219_collab_letters.sql"
    statements = []
    for chunk in path.read_text(encoding="utf-8").split(";"):
        lines = [line for line in chunk.splitlines() if line.strip() and not line.strip().startswith("--")]
        stmt = "\n".join(lines).strip()
        if stmt:
            statements.append(stmt)
    async with pool.acquire() as conn:
        tr = conn.transaction()
        await tr.start()
        try:
            await conn.execute("UPDATE api_keys SET scopes = array_remove(scopes, 'collab_letter')")
            for stmt in statements:
                await conn.execute(stmt)
            assert await conn.fetchval("SELECT to_regclass('public.collab_letters')") is None
            sp = conn.transaction()
            await sp.start()
            try:
                await create_key(conn, "rollback-probe", ["collab_letter"])
            except asyncpg.exceptions.CheckViolationError:
                await sp.rollback()
            else:
                await sp.rollback()
                raise AssertionError("回滚后仍能写入 collab_letter")
        finally:
            await tr.rollback()
        assert await conn.fetchval("SELECT to_regclass('public.collab_letters')") == "collab_letters"
