"""清表前丢掉别的会话留下的锁。只给测试用。

前面的测试若留下未提交的事务，或把连接池里的连接借走不还，
下一条测试的 TRUNCATE 要排它锁，会一直等；池子满了再借连接也会一直等。
单独重跑时没有这些会话，所以表现为重跑就过。
"""

from __future__ import annotations

import asyncio

import asyncpg


def pool_backend_pids(pool: asyncpg.Pool) -> set[int]:
    """这个池子里还连着的服务端进程号。清别的会话时要留下它们。"""
    pids: set[int] = set()
    for holder in getattr(pool, "_holders", ()):
        con = getattr(holder, "_con", None)
        if con is None:
            continue
        try:
            if con.is_closed():
                continue
            pids.add(con.get_server_pid())
        except (OSError, AttributeError, asyncpg.PostgresError, asyncpg.InterfaceError, asyncpg.InternalClientError):
            continue
    return pids


def reclaim_checked_out(pool: asyncpg.Pool) -> int:
    """掐掉借出去还没还的池内连接，把名额还回来。

    不还的话，下一次 acquire 会一直等到池子满员，close() 也会一直等这些连接回来。
    terminate 会把持有者放回队列；连接已经断了、terminate 没把名额还回来时，再放一次。
    """
    n = 0
    for holder in list(getattr(pool, "_holders", ())):
        if getattr(holder, "_in_use", None) is None:
            continue
        n += 1
        try:
            holder.terminate()
        except (OSError, AttributeError, asyncpg.PostgresError, asyncpg.InterfaceError, asyncpg.InternalClientError):
            pass
        if getattr(holder, "_in_use", None) is not None:
            release = getattr(holder, "_release", None)
            if release is not None:
                try:
                    release()
                except (OSError, AttributeError, asyncpg.PostgresError, asyncpg.InterfaceError, asyncpg.InternalClientError):
                    pass
    return n


async def release_other_backends(conn: asyncpg.Connection, keep_pids: set[int] | None = None) -> int:
    """关掉当前库上、不在 keep_pids 里的客户端连接，并返回关掉的条数。

    清表要 AccessExclusive。别的会话只要还停在事务里，清表就会一直等。
    只用于这个进程独占的测试库。正在执行这条语句的连接一定留下。
    """
    keep = set(keep_pids or ())
    try:
        keep.add(conn.get_server_pid())
    except (OSError, AttributeError, asyncpg.PostgresError, asyncpg.InterfaceError, asyncpg.InternalClientError):
        pass
    if not keep:
        return 0
    rows = await conn.fetch(
        """
        SELECT pid FROM pg_stat_activity
        WHERE datname = current_database()
          AND pid <> ALL($1::int[])
          AND backend_type = 'client backend'
        """,
        list(keep),
    )
    killed: list[int] = []
    for row in rows:
        if await conn.fetchval("SELECT pg_terminate_backend($1)", row["pid"]):
            killed.append(row["pid"])
    for _ in range(20):
        if not killed:
            break
        still = await conn.fetchval("SELECT count(*) FROM pg_stat_activity WHERE pid = ANY($1::int[])", killed)
        if not still:
            break
        await asyncio.sleep(0.05)
    return len(killed)
