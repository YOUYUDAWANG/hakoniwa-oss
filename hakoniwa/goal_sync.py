"""目标同步到年轮：新建目标时在年轮的「学习和目标」项目写一条决定，改标题、截止、状态时取代它，这样所有 agent 都知道你在追什么。
正文由程序拼接，网页上建目标和点采纳都没有当轮逐字原话，所以记成 agent 报告，不再标成用户决定。
以前已经标成用户决定的旧事实，这次用 agent 报告去取代会被年轮拒绝；不回填、不改标。有真实原话时再处理。

同步状态记在目标上（sync_state）：先标 pending，写成了改 ok，没写成改 failed 并记下原因。后台每分钟把没同步的重试一遍（retry），
页面和总览能看到哪些目标没进年轮，不再只是悄悄写一行日志。管家的动作在事务里只标 pending（mark），提交以后再写年轮，
免得年轮写成了、「人生」这边却回滚。
"""

from __future__ import annotations

import logging
from typing import Any

import asyncpg

from .auth import Principal
from .nenrin import NenrinClient, NenrinError

log = logging.getLogger("hakoniwa.goals")
PROJECT = "学习和目标"
WATCHED = {"title", "area", "measure", "target_date", "status", "why"}
MAX_TRIES = 10


def goal_text(g: dict[str, Any]) -> str:
    parts = [f"用户的目标（{g['area']}）：{g['title']}，状态{g['status']}。"]
    if g.get("measure"):
        parts.append(f"怎么算做到：{g['measure']}。")
    if g.get("target_date"):
        parts.append(f"截止 {g['target_date']}。")
    if g.get("why"):
        parts.append(f"为什么：{g['why'][:200]}。")
    parts.append(f"记在「人生」目标 #{g['id']}，进度在「人生」里看。")
    return "".join(parts)


async def mark(conn: asyncpg.Connection, goal_id: int, who: Principal, changed: set[str] | None = None) -> bool:
    """只标「要同步」，不调年轮。返回是否需要同步。"""
    if changed is not None and not (changed & WATCHED):
        return False
    await conn.execute(
        "UPDATE goals SET sync_state='pending', sync_tries=0, sync_error='', sync_by=$2 WHERE id=$1",
        goal_id, "owner" if who.kind == "owner" else "agent",
    )
    return True


async def push(conn: asyncpg.Connection, nenrin: NenrinClient, goal_id: int, today: str) -> bool:
    # Session lock covers remote I/O without blocking edits to the goal row.
    lock = f"alife.goal.sync:{goal_id}"
    if not await conn.fetchval("SELECT pg_try_advisory_lock(hashtext($1))", lock):
        return False
    try:
        return await _push_locked(conn, nenrin, goal_id, today)
    finally:
        await conn.execute("SELECT pg_advisory_unlock(hashtext($1))", lock)


async def _push_locked(conn: asyncpg.Connection, nenrin: NenrinClient, goal_id: int, today: str) -> bool:
    """把一个目标的现状写进年轮（新建或取代上一条）。成没成都记在目标上。"""
    row = await conn.fetchrow("SELECT * FROM goals WHERE id=$1", goal_id)
    if row is None:
        return False
    g = dict(row)
    g["target_date"] = g["target_date"].isoformat() if g.get("target_date") else None
    # sync_by 只记是谁改的目标，不是设计说明。没有当轮逐字原话就记成 agent 报告。
    # 旧的 user_decision 不能被这份报告取代：年轮会拒绝，nenrin_fact 留着。不改标，也不回填。
    args: dict[str, Any] = {
        "project": PROJECT, "category": "decision", "text": goal_text(g),
        "evidence_date": today, "source_kind": "agent_report",
    }
    if row["nenrin_fact"]:
        args |= {"supersedes": row["nenrin_fact"], "expected_version": row["nenrin_version"]}
    try:
        try:
            res = await nenrin.write_fact(**args)
        except NenrinError as exc:
            if "项目" in str(exc) and "new_project" in str(exc):
                res = await nenrin.write_fact(**args, new_project=True)
            else:
                raise
    except NenrinError as exc:
        log.warning("goal %s sync to nenrin failed: %s", goal_id, str(exc)[:200])
        await conn.execute(
            "UPDATE goals SET sync_state='failed', sync_error=$2, sync_tries=sync_tries+1 WHERE id=$1 AND sync_revision=$3",
            goal_id, str(exc)[:300], row["sync_revision"],
        )
        return False
    fact = res.get("fact") or {}
    if not fact.get("id") or not fact.get("version"):
        await conn.execute(
            "UPDATE goals SET sync_state='failed',sync_error='年轮未返回事实回执',sync_tries=sync_tries+1 WHERE id=$1 AND sync_revision=$2",
            goal_id, row["sync_revision"],
        )
        return False
    await conn.execute(
        "UPDATE goals SET nenrin_fact=coalesce($2, nenrin_fact), nenrin_version=coalesce($3, nenrin_version), sync_state=CASE WHEN sync_revision=$4 THEN 'ok' ELSE 'pending' END, sync_error='' WHERE id=$1",
        goal_id, fact.get("id"), fact.get("version"), row["sync_revision"],
    )
    return True


async def sync(conn: asyncpg.Connection, nenrin: NenrinClient, g: dict[str, Any], who: Principal, today: str, changed: set[str] | None = None) -> None:
    """新建（changed 为 None）或改了要紧字段时写年轮。网页和 MCP 改完（已经提交）后调；没写成的留给 retry。"""
    if await mark(conn, g["id"], who, changed):
        await push(conn, nenrin, g["id"], today)


async def retry(pool: asyncpg.Pool, nenrin: NenrinClient, today: str, limit: int = 20) -> dict[str, int]:
    """把还没同步成的目标再写一遍。年轮那边明确拒绝的（比如 agent 想取代用户决定）试满 MAX_TRIES 次就不再试，留在页面上给人看。"""
    ok = bad = 0
    async with pool.acquire() as conn:
        ids = [r["id"] for r in await conn.fetch(
            "SELECT id FROM goals WHERE sync_state IN ('pending', 'failed') AND sync_tries < $1 ORDER BY id LIMIT $2", MAX_TRIES, limit)]
        for gid in ids:
            if await push(conn, nenrin, gid, today):
                ok += 1
            else:
                bad += 1
    return {"ok": ok, "failed": bad}
