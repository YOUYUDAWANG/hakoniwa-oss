"""按内容切场（2026-11-18）。原来挨着的录音块满 75 分钟就硬切一场：一顿两小时的饭被切成两场、各起一个标题。
现在让模型判每一块是接着同一件事还是换了一件事，判定存下来，聚块成场时照着切；没判过的照老规矩。模型是假的。"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest

from hakoniwa import review_hub
from hakoniwa.brain import llm as brain_llm
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")
DAY = date(2026, 11, 14)
T0 = datetime(2026, 11, 14, 18, 0, tzinfo=JST)
LINE = "甲：这个方案的预算和交付时间我们再对一遍，下周三之前把报价单发过来，合同那边还要法务确认。"


def _chunk(i: int, *, quiet: bool = False, gap_min: int = 0) -> dict:
    st = T0 + timedelta(minutes=15 * i + gap_min)
    return {"client_id": f"c{i}", "started_at": st, "ended_at": st + timedelta(minutes=15), "is_quiet": quiet,
            "speakers": {"甲"}, "visit": None}


def _spans(groups: list[list[dict]]) -> list[list[str]]:
    return [[c["client_id"] for c in g] for g in groups]


def _cuts(*rows: tuple[int, bool]) -> dict:
    return {f"c{i}": {"after": f"c{i - 1}", "same": same} for i, same in rows}


def test_undecided_chunks_keep_the_old_75_minute_rule():
    chunks = [_chunk(i) for i in range(8)]
    assert _spans(review_hub._group_chunks(chunks, {})) == [["c0", "c1", "c2", "c3", "c4"], ["c5", "c6", "c7"]]


def test_decided_chunks_follow_the_content_not_the_clock():
    chunks = [_chunk(i) for i in range(8)]
    # 两小时都是同一顿饭：并成一场
    assert _spans(review_hub._group_chunks(chunks, _cuts(*[(i, True) for i in range(1, 8)]))) == [[f"c{i}" for i in range(8)]]
    # 半小时后换了一件事：不到 75 分钟也另起一场
    cuts = _cuts((1, True), (2, False), *[(i, True) for i in range(3, 8)])
    assert _spans(review_hub._group_chunks(chunks, cuts)) == [["c0", "c1"], ["c2", "c3", "c4", "c5", "c6", "c7"]]
    # 判定是对着「它前面那块」记的：前面那块换了（中间补传了一块），这条判定就不作数
    stale = {"c1": {"after": "别的块", "same": False}}
    assert _spans(review_hub._group_chunks(chunks[:3], stale)) == [["c0", "c1", "c2"]]


def test_same_thing_still_ends_at_four_hours_and_never_bridges_silence_or_a_long_gap():
    long = [_chunk(i) for i in range(20)]                      # 5 小时都判成同一件事
    groups = review_hub._group_chunks(long, _cuts(*[(i, True) for i in range(1, 20)]))
    assert [len(g) for g in groups] == [16, 4]
    quiet = [_chunk(0), _chunk(1, quiet=True), _chunk(2)]      # 中间一块没人说话：不拿它当桥
    assert _spans(review_hub._group_chunks(quiet, _cuts((1, True), (2, True)))) == [["c0"], ["c1"], ["c2"]]
    far = [_chunk(0), _chunk(1, gap_min=40)]                   # 隔了 40 分钟：判成同一件事也不并
    assert _spans(review_hub._group_chunks(far, _cuts((1, True)))) == [["c0"], ["c1"]]


def _llm(calls: list[str], *, split_at: int | None = None) -> httpx.MockTransport:
    def handler(req: httpx.Request) -> httpx.Response:
        joined = "\n".join(str(m.get("content") or "") for m in json.loads(req.content).get("messages") or [])
        calls.append(joined)
        asked = [int(n) for n in re.findall(r"第 (\d+) 块【待判断】", joined)]
        body = {"cuts": [{"n": n, "same": n != split_at} for n in asked] + [{"n": 99, "same": False}]}
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(body)}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 5, "completion_tokens": 5}})
    return httpx.MockTransport(handler)


async def _seed(conn, sealer: Sealer, n: int) -> None:
    await brain_llm.save_config(conn, sealer, {"kind": "openai", "base_url": "https://gw.example.org/v1", "api_key": "sk-test",
                                               "model_deep": "m", "model_fast": "m", "enabled": True}, "owner")
    for i in range(n):
        st = T0 + timedelta(minutes=15 * i)
        await conn.execute(
            """INSERT INTO day_recordings (client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
               VALUES ($1, 'watch', $2, $3, $4, 'zh', $5, false, 'owner')""",
            f"c{i}", st, st + timedelta(minutes=15), DAY, sealer.seal(LINE + f"（第{i}段）"))


@pytest.mark.asyncio(loop_scope="session")
async def test_a_two_hour_dinner_becomes_one_session_and_the_decision_sticks(pool, clean, settings) -> None:
    sealer = Sealer(settings.seal_key.get_secret_value())
    calls: list[str] = []
    async with pool.acquire() as conn:
        await _seed(conn, sealer, 8)
        before = [s for s in await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)]
        assert [s["chunk_count"] for s in before] == [5, 3]                    # 老规矩：75 分钟一刀

        # 最后一块刚录完 5 分钟：先不判它（多半还有新的块要进来）
        out = await review_hub.decide_session_cuts(conn, sealer, settings, DAY, T0 + timedelta(minutes=125), llm_transport=_llm(calls))
        assert out["asked"] == 6 and out["decided"] == 6 and len(calls) == 1
        assert "第 1 块 18:00–18:15" in calls[0] and "第 2 块【待判断】" in calls[0] and "第 8 块" not in calls[0]
        out = await review_hub.decide_session_cuts(conn, sealer, settings, DAY, T0 + timedelta(hours=3), llm_transport=_llm(calls))
        assert out["asked"] == 1 and len(calls) == 2
        assert "第 6 块 " in calls[1] and "第 8 块【待判断】" in calls[1] and "第 5 块" not in calls[1]     # 只带两块上文
        again = await review_hub.decide_session_cuts(conn, sealer, settings, DAY, T0 + timedelta(hours=4), llm_transport=_llm(calls))
        assert again["asked"] == 0 and len(calls) == 2                         # 判过的不再问、不再改

        after = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        assert [s["chunk_count"] for s in after] == [8]
        assert await conn.fetchval("SELECT count(*) FROM recording_sessions WHERE on_date = $1", DAY) == 1     # 被并掉的那行不留


@pytest.mark.asyncio(loop_scope="session")
async def test_hourly_tidy_decides_cuts_first_and_leaves_days_before_the_switch_alone(pool, clean, settings) -> None:
    sealer = Sealer(settings.seal_key.get_secret_value())
    calls: list[str] = []

    def router(req: httpx.Request) -> httpx.Response:        # 切点由这里的假模型答，清洗和整理借用另一份测试里的
        from test_review_auto_analyze import _llm as _clean_llm
        if "【待判断】" in req.content.decode():
            return _llm(calls, split_at=3).handler(req)
        return _clean_llm([]).handler(req)

    async with pool.acquire() as conn:
        await _seed(conn, sealer, 6)
        # 开关是三天后才打开的：这一天不按内容切，照老规矩
        await conn.execute("INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'test')", review_hub.CUT_SINCE_KEY, "2026-11-17")
        await review_hub.tidy_pending_sessions(conn, sealer, settings, T0 + timedelta(hours=3), llm_transport=httpx.MockTransport(router))
        assert calls == [] and [r["n"] for r in await conn.fetch(
            "SELECT array_length(chunk_ids, 1) AS n FROM recording_sessions WHERE on_date = $1 ORDER BY started_at", DAY)] == [5, 1]

        await conn.execute("UPDATE settings SET value = '2026-11-14' WHERE key = $1", review_hub.CUT_SINCE_KEY)
        out = await review_hub.tidy_pending_sessions(conn, sealer, settings, T0 + timedelta(hours=3), llm_transport=httpx.MockTransport(router))
        rows = await conn.fetch("SELECT id, array_length(chunk_ids, 1) AS n FROM recording_sessions WHERE on_date = $1 ORDER BY started_at", DAY)
        assert len(calls) == 1 and [r["n"] for r in rows] == [2, 4]            # 第 3 块起换了一件事
        assert sorted(out["done"]) == sorted(r["id"] for r in rows)            # 整理落在切对了的场次上


@pytest.mark.asyncio(loop_scope="session")
async def test_first_run_starts_content_cuts_from_yesterday(pool, clean, settings) -> None:
    async with pool.acquire() as conn:
        assert await review_hub.cut_since(conn, date(2026, 11, 18)) == date(2026, 11, 17)
        assert await review_hub.cut_since(conn, date(2026, 11, 25)) == date(2026, 11, 17)     # 定了就不再跟着日期走
