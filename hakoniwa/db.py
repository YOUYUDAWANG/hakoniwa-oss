"""asyncpg 连接池与迁移。迁移按文件名顺序执行一次，每个文件一个事务。"""

from __future__ import annotations

import json
import logging
from importlib import resources

import asyncpg

log = logging.getLogger(__name__)


async def _init_conn(conn: asyncpg.Connection) -> None:
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


async def create_pool(dsn: str, min_size: int = 1, max_size: int = 8, timezone: str = "Asia/Tokyo") -> asyncpg.Pool:
    """会话时区设成用户的时区：库里的 CURRENT_DATE 默认值才是用户那边的「今天」（回归：UTC 时东京早上九点前记的数会记到前一天）。"""
    from . import viewer   # 只读旁观请求借到的连接设成只读（viewer.py）
    return await asyncpg.create_pool(dsn, min_size=min_size, max_size=max_size, init=_init_conn, setup=viewer.on_acquire,
                                     server_settings={"timezone": timezone})


async def heartbeat(conn: asyncpg.Connection, name: str, note: str = "") -> None:
    """后台任务跑完记一下：/health/deep 看这些时间判断谁停了。存在 settings 表，key 是 heartbeat.<name>。"""
    await conn.execute("""INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'heartbeat')
                          ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()""", f"heartbeat.{name}", note[:200])


async def heartbeats(conn: asyncpg.Connection) -> dict[str, float]:
    """每个后台任务距上次心跳多少秒。"""
    rows = await conn.fetch("SELECT key, extract(epoch FROM now() - updated_at) AS age FROM settings WHERE key LIKE 'heartbeat.%'")
    return {r["key"][len("heartbeat."):]: float(r["age"]) for r in rows}


def _migration_files() -> list[tuple[str, str]]:
    root = resources.files("hakoniwa").joinpath("migrations")
    return [(e.name, e.read_text(encoding="utf-8")) for e in sorted(root.iterdir(), key=lambda e: e.name) if e.name.endswith(".sql")]


async def migrate(dsn: str) -> list[str]:
    conn = await asyncpg.connect(dsn)
    applied: list[str] = []
    try:
        await conn.execute("SELECT pg_advisory_lock(hashtext('hakoniwa:schema_migrate'))")
        await conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
        done = {r["version"] for r in await conn.fetch("SELECT version FROM schema_migrations")}
        for name, sql in _migration_files():
            if name in done:
                continue
            async with conn.transaction():
                await conn.execute(sql)
                await conn.execute("INSERT INTO schema_migrations(version) VALUES ($1)", name)
            applied.append(name)
            log.info("migration applied: %s", name)
    finally:
        try:
            await conn.execute("SELECT pg_advisory_unlock(hashtext('hakoniwa:schema_migrate'))")
        except Exception:  # noqa: BLE001
            pass
        await conn.close()
    return applied
