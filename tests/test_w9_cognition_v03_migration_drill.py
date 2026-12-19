"""210/211 与已上线迁移号错开：空库能走到 211，模拟线上库只补跑这两支。"""

from __future__ import annotations

import os
from urllib.parse import urlsplit, urlunsplit

import asyncpg

from hakoniwa import db

_EMPTY = "hk_w9_b3_empty"
_PROD = "hk_w9_b3_prodsim"
_WISH = "204_wish_radar_check_state.sql"
_CAL = "206_calendar_gcal_recurring_identity.sql"
_ART = "207_song_art_deck_looks.sql"
_PERSONA = "211_persona_runtime.sql"
_EMBED = "212_portrait_embeddings.sql"
_BATCH2 = ("208_music_rec_exposure.sql", "209_promises_completed_at.sql", "210_agent_chat_scope.sql")


def _admin_dsn() -> str:
    dsn = os.environ.get("HAKONIWA_TEST_DATABASE_URL") or os.environ.get("TEST_DATABASE_URL") or ""
    assert dsn, "演练需要 HAKONIWA_TEST_DATABASE_URL 指向临时 PG16"
    return dsn


def _named(admin: str, name: str) -> str:
    parts = urlsplit(admin)
    return urlunsplit((parts.scheme, parts.netloc, f"/{name}", parts.query, ""))


async def _recreate(admin: str, name: str) -> None:
    conn = await asyncpg.connect(admin)
    try:
        await conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=$1 AND pid <> pg_backend_pid()",
            name,
        )
        await conn.execute(f'DROP DATABASE IF EXISTS "{name}"')
        await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()


async def _drop(admin: str, name: str) -> None:
    conn = await asyncpg.connect(admin)
    try:
        await conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=$1 AND pid <> pg_backend_pid()",
            name,
        )
        await conn.execute(f'DROP DATABASE IF EXISTS "{name}"')
    finally:
        await conn.close()


async def test_empty_database_migrates_from_001_through_211():
    admin = _admin_dsn()
    await _recreate(admin, _EMPTY)
    try:
        applied = await db.migrate(_named(admin, _EMPTY))
        names = [name for name, _sql in db._migration_files()]
        assert applied == names
        assert applied[0].startswith("001_")
        assert _WISH in applied and _CAL in applied and _ART in applied
        assert applied.index(_ART) < applied.index(_PERSONA) < applied.index(_EMBED)
        assert _PERSONA == applied[-2] and _EMBED == applied[-1]
        assert not any(name.startswith("204_persona") or name.startswith("206_portrait") for name in applied)
        assert await db.migrate(_named(admin, _EMPTY)) == []
        conn = await asyncpg.connect(_named(admin, _EMPTY))
        try:
            assert await conn.fetchval("SELECT to_regclass('public.persona_callback_receipts')") is not None
            assert await conn.fetchval("SELECT to_regclass('public.portrait_embeddings')") is not None
            assert await conn.fetchval("SELECT to_regclass('public.journal_rag_embeddings')") is not None
        finally:
            await conn.close()
    finally:
        await _drop(admin, _EMPTY)


async def test_prod_shape_only_applies_210_and_211():
    admin = _admin_dsn()
    await _recreate(admin, _PROD)
    dsn = _named(admin, _PROD)
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        for name, sql in db._migration_files():
            if name >= "211":
                continue
            async with conn.transaction():
                await conn.execute(sql)
                await conn.execute("INSERT INTO schema_migrations(version) VALUES ($1)", name)
        before = {
            row["version"]: row["applied_at"]
            for row in await conn.fetch(
                "SELECT version, applied_at FROM schema_migrations WHERE version = ANY($1::text[])",
                [_WISH, _CAL, _ART, *_BATCH2],
            )
        }
        assert set(before) == {_WISH, _CAL, _ART, *_BATCH2}
    finally:
        await conn.close()

    try:
        applied = await db.migrate(dsn)
        assert applied == [_PERSONA, _EMBED]
        conn = await asyncpg.connect(dsn)
        try:
            after = {
                row["version"]: row["applied_at"]
                for row in await conn.fetch(
                    "SELECT version, applied_at FROM schema_migrations WHERE version = ANY($1::text[])",
                    [_WISH, _CAL, _ART, *_BATCH2],
                )
            }
            assert after == before
            assert await conn.fetchval(
                "SELECT count(*) FROM schema_migrations WHERE version IN ('204_persona_runtime.sql', '206_portrait_embeddings.sql')"
            ) == 0
            assert await conn.fetchval(
                """SELECT 1 FROM information_schema.columns
                   WHERE table_name='wishes' AND column_name='last_check_status'"""
            ) == 1
            assert await conn.fetchval(
                """SELECT 1 FROM information_schema.columns
                   WHERE table_name='calendar_events' AND column_name='gcal_recurring_event_id'"""
            ) == 1
            assert await conn.fetchval("SELECT to_regclass('public.persona_callback_receipts')") is not None
            assert await conn.fetchval("SELECT to_regclass('public.portrait_embeddings')") is not None
            default = await conn.fetchval(
                """SELECT column_default FROM information_schema.columns
                   WHERE table_name='persona_cards' AND column_name='granted_capabilities'"""
            )
            assert default is not None and "{}" in default
        finally:
            await conn.close()
        assert await db.migrate(dsn) == []
    finally:
        await _drop(admin, _PROD)
