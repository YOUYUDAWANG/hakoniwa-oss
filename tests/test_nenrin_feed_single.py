"""年轮变更流只有一个消费者、一份游标（docs/backend-standard.md 规范 4，2026-11-15）。

回归：events（游标 cursor.nenrin_changes）和 follow（游标 nenrin.changes_cursor）各开一个循环拉同一条流，
遇到年轮要求重置游标时一边继续一边停住。现在 events.pull_nenrin 一个循环拉，每页先交给 follow.take_changes 再进事件表。
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone

import pytest

from hakoniwa import events
from hakoniwa.seal import Sealer


def v2(n: int) -> str:
    return base64.urlsafe_b64encode(f"v2|{n}".encode()).decode().rstrip("=")


def legacy(at: str, kind: int, fid: int) -> str:
    return base64.urlsafe_b64encode(f"{at}|{kind}|{fid}".encode()).decode().rstrip("=")


def test_earlier_cursor_prefers_the_one_that_replays_more():
    old_time = legacy("2026-11-10T00:00:00+00:00", 0, 5)
    assert events.earlier_cursor(v2(7), v2(3)) == v2(3)
    assert events.earlier_cursor(v2(3), v2(7)) == v2(3)
    assert events.earlier_cursor(v2(3), old_time) == old_time          # 旧的时间游标：年轮见到它会从头重放
    assert events.earlier_cursor("", v2(3)) == ""                      # 空串是「从头收」
    assert events.earlier_cursor(None, v2(3)) == v2(3) and events.earlier_cursor(v2(3), None) == v2(3)
    assert events.earlier_cursor("坏了", v2(3)) == v2(3)                # 认不出的不选，免得年轮拒收、整条流卡住
    assert events.earlier_cursor(legacy("2026-11-09T00:00:00+00:00", 1, 1), old_time) == legacy("2026-11-09T00:00:00+00:00", 1, 1)


class V2Feed:
    """按 v2 投递序号翻页的假年轮。"""

    def __init__(self, items):
        self.items = items

    async def changes(self, after=None, limit=200):   # 和 NenrinClient.changes 同签名
        pos = int(base64.urlsafe_b64decode(after + "=" * (-len(after) % 4)).decode().split("|")[1]) if after else 0
        page = self.items[pos:pos + limit]
        return {"changes": page, "next": v2(pos + len(page)), "more": pos + len(page) < len(self.items)}


def _change(kind, fid, at, superseded_by=None, **fact):
    return {"kind": kind, "at": at, "superseded_by": superseded_by, "closure_kind": "superseded" if superseded_by else None,
            "fact": {"id": fid, "version": 1, "project": "年轮", "category": "next", "text": f"事实 {fid}", "created_by": "external", **fact}}


@pytest.mark.asyncio(loop_scope="session")
async def test_one_loop_feeds_both_handlers_from_the_earlier_cursor(pool, clean, settings):
    at = datetime(2026, 11, 15, 1, 0, tzinfo=timezone.utc).isoformat()
    feed = V2Feed([_change("created", 1, at), _change("closed", 1306, at, 1400), _change("created", 1400, at)])
    env = events.Env(pool, Sealer(settings.seal_key.get_secret_value()), settings, feed)  # type: ignore[arg-type]
    async with pool.acquire() as c:
        # 上线时两份游标不一样：事件那份已经到末尾，follow 那份还落在第 1 条后面——取较早的，第 2、3 条两边都要处理
        await c.execute("INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'test'), ($3, $4, 'test')",
                        events.CURSOR_KEY, v2(3), events.FOLLOW_CURSOR_KEY, v2(1))
    out = await events.pull_nenrin(env)
    assert (out["closed"], out["ingested"]) == (1, 2)
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT superseded_by FROM nenrin_closed WHERE fact_id=1306") == 1400   # follow 那一侧没漏
        assert await c.fetchval("SELECT value FROM settings WHERE key=$1", events.CURSOR_KEY) == v2(3)
        assert await c.fetchval("SELECT value FROM settings WHERE key=$1", events.FOLLOW_CURSOR_KEY) is None   # 只剩一份游标
        assert await c.fetchval("SELECT value FROM settings WHERE key=$1", events.FOLLOW_CURSOR_KEY + ".merged") == v2(1)
        beats = {r["key"] for r in await c.fetch("SELECT key FROM settings WHERE key LIKE 'heartbeat.%'")}
        assert {"heartbeat.nenrin_feed", "heartbeat.follow"} <= beats   # 一轮拉完两个心跳都写
    # 重放同一段（比如游标回退）：事件按编号去重，跟进那一侧结果不变
    async with pool.acquire() as c:
        await c.execute("UPDATE settings SET value=$2 WHERE key=$1", events.CURSOR_KEY, v2(0))
    again = await events.pull_nenrin(env)
    assert (again["ingested"], again["skipped"]) == (1, 2)   # 第 1 条第一次是 follow 那份游标之前的，事件这边没收过
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM nenrin_closed") == 1
        assert await c.fetchval("SELECT count(*) FROM events WHERE source='nenrin'") == 3


def test_server_starts_one_feed_loop():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "hakoniwa" / "server.py").read_text(encoding="utf-8")
    assert "run_nenrin_feed" in src and "run_follow" not in src
