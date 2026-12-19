"""The persona migration must release locks and leave no partial catalog on a busy chat DB."""
import asyncio
import json
import time

import asyncpg
import pytest

from hakoniwa import db
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope='session')
async def test_persona_migration_writer_timeout_is_atomic_and_retryable(pool, clean, settings):
    dsn = settings.database_url.get_secret_value()
    async with pool.acquire() as c:
        # Reconstruct migration 198's speaker constraint & pre-204 state in the dedicated test schema.
        async with c.transaction():
            await c.execute('DROP TABLE IF EXISTS persona_callback_receipts')
            await c.execute('DROP TABLE persona_cards')
            await c.execute('ALTER TABLE chat_messages DROP CONSTRAINT chat_messages_speaker_check')
            await c.execute("ALTER TABLE chat_messages ADD CONSTRAINT chat_messages_speaker_check CHECK (speaker IN ('user','model','nijika'))")
            await c.execute("DELETE FROM schema_migrations WHERE version IN ('199_persona_cards.sql', '211_persona_runtime.sql')")
        tid = await c.fetchval('INSERT INTO chat_threads DEFAULT VALUES RETURNING id')
        payload = Sealer(settings.seal_key.get_secret_value()).seal(json.dumps([{'type':'text','text':'合成聊天消息，用于迁移规模验证。'*40}],ensure_ascii=False))
        await c.execute("INSERT INTO chat_messages(thread_id,role,speaker,status,parts) SELECT $1,'assistant','nijika','done',$2 FROM generate_series(1,2000)",tid,payload)
        print(f'synthetic messages: 2000; sealed bytes per message: {len(payload.encode())}; table bytes: {await c.fetchval("SELECT pg_total_relation_size(\'chat_messages\')")}')
        original = await c.fetchval("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid='chat_messages'::regclass AND conname='chat_messages_speaker_check'")
        try:
            async with c.transaction():
                await c.execute("UPDATE chat_messages SET status='done' WHERE id=(SELECT min(id) FROM chat_messages)")
                start = time.monotonic()
                with pytest.raises(asyncpg.LockNotAvailableError):
                    await asyncio.wait_for(db.migrate(dsn),timeout=10)
                elapsed = time.monotonic()-start
                assert 2.5 <= elapsed < 8
                assert await c.fetchval("SELECT to_regclass('persona_cards')") is None
                assert await c.fetchval("SELECT to_regclass('persona_callback_receipts')") is None
                assert not await c.fetchval("SELECT 1 FROM schema_migrations WHERE version IN ('199_persona_cards.sql', '211_persona_runtime.sql')")
                assert await c.fetchval("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid='chat_messages'::regclass AND conname='chat_messages_speaker_check'")==original
                print(f'busy writer: migration timed out after {elapsed:.3f}s; catalog/constraint/version fully rolled back')
        finally:
            start = time.monotonic()
            assert await db.migrate(dsn)==['199_persona_cards.sql', '211_persona_runtime.sql']
            print(f'unlocked retry: {(time.monotonic()-start)*1000:.2f}ms; 2000 messages')
        assert await c.fetchval('SELECT count(*) FROM chat_messages')==2000
        assert await c.fetchval("SELECT count(*) FROM schema_migrations WHERE version IN ('199_persona_cards.sql', '211_persona_runtime.sql')")==2
        assert await c.fetchval("SELECT to_regclass('persona_cards')") is not None
        assert await c.fetchval("SELECT to_regclass('persona_callback_receipts')") is not None
        assert 'card_' in await c.fetchval("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid='chat_messages'::regclass AND conname='chat_messages_speaker_check'")
