"""感知五态（fresh / stale / partial / missing / unconfigured）与睡眠残片门禁（2026-11-11 ACT-401）。

回放线上实测的两段残片：旧 Apple Watch S6 夜里没电，近 7 天只录到 2026-11-08 的 3.494 小时和 2026-11-09 的 2.436 小时。
以前 pulse 拿这两个数当平均睡眠，发出 high 级「近 7 天平均睡眠仅 3.0 小时」，reach 也把「睡眠：2.436小时」原样喂给模型。
"""

from __future__ import annotations

from datetime import date, timedelta

import httpx
import pytest

from fakes import FakeNenrin
from hakoniwa import domains, pulse
from hakoniwa.nenrin import NenrinClient
from hakoniwa.seal import Sealer

TODAY = date(2026, 11, 10)


async def sleep_rows(pool, rows: list[tuple[date, float]], source: str = "apple_health", unit: str = "小时"):
    async with pool.acquire() as c:
        for d, v in rows:
            await c.execute("INSERT INTO health_metrics(on_date, kind, value, unit, created_by, source) VALUES ($1, '睡眠', $2, $3, 'test', $4)", d, v, unit, source)


async def build(pool, settings, sealed: bool = True) -> dict:
    n = NenrinClient(settings, transport=httpx.MockTransport(FakeNenrin().handler))
    try:
        return await pulse.build(pool, n, Sealer(settings.seal_key.get_secret_value()), TODAY, sealed)
    finally:
        await n.aclose()


def kinds(p: dict) -> list[str]:
    return [t["kind"] for t in p["tensions"]]


@pytest.mark.asyncio(loop_scope="session")
async def test_dispatch_count_uses_completion_not_acceptance(pool, clean, settings):
    from hakoniwa import confirm_cards as items
    async with pool.acquire() as c:
        iid = await items.create(c, Sealer(settings.seal_key.get_secret_value()), run_id=None,
                                 key="dispatch:receipt", mode="suggested", kind="派活", title="隔离验收",
                                 why="", action={"type": "dispatch", "project": "隔离", "task": "核对"}, status="accepted", exec_={})
    assert (await build(pool, settings))["momentum_7d"]["butler_done"] == 0
    async with pool.acquire() as c:
        await c.execute("""UPDATE butler_items SET created_at='2026-10-01',
            exec='{"state":"done","verified_by":"program","verified_at":"2026-11-09T12:00:00Z"}'
            WHERE id=$1""", iid)
    assert (await build(pool, settings))["momentum_7d"]["butler_done"] == 1


def test_five_states_in_order_of_what_you_can_trust():
    t = TODAY
    assert domains.SENSE_STATES == ("fresh", "stale", "partial", "missing", "unconfigured")
    assert domains.sense_state(t, t, 3) == "fresh"
    assert domains.sense_state(t - timedelta(days=3), t, 3) == "fresh"            # 刚好在期限内
    assert domains.sense_state(t - timedelta(days=4), t, 3) == "stale"
    assert domains.sense_state(t, t, 3, partial=True) == "partial"
    assert domains.sense_state(t - timedelta(days=9), t, 3, partial=True) == "stale"   # 太旧的残片只说它旧
    assert domains.sense_state(None, t, 3) == "missing"
    assert domains.sense_state(None, t, 3, configured=False) == "unconfigured"
    assert domains.sense_state(t, t, 3, configured=False) == "unconfigured"        # 没接就是没接，不管库里有没有旧数


def test_sleep_complete_threshold_is_3_5_hours():
    assert domains.SLEEP_COMPLETE_MIN_HOURS == 3.5
    assert not domains.sleep_complete(3.494) and not domains.sleep_complete(2.436) and domains.sleep_complete(3.5) and domains.sleep_complete(7.2)
    assert domains.sleep_complete(120, "分钟")   # 别的单位不判，免得把「120 分钟」之类当残片以外的东西误伤


@pytest.mark.asyncio(loop_scope="session")
async def test_replaying_the_two_watch_fragments_raises_no_insomnia_alarm(pool, clean, settings):
    await sleep_rows(pool, [(date(2026, 11, 8), 3.494), (date(2026, 11, 9), 2.436)])
    p = await build(pool, settings)
    assert "health_rhythm" not in kinds(p), f"残片不能拉出失眠警报：{p['tensions']}"
    assert "3.0 小时" not in str(p) and "平均睡眠" not in str(p)
    s = p["sensing"]["sleep"]
    assert s["state"] == "partial" and s["valid_nights"] == 0 and s["partial_nights"] == 2 and s["avg_7d"] is None
    assert s["partial_dates"] == ["2026-11-08", "2026-11-09"]
    async with pool.acquire() as c:
        d = await domains.health_digest(c, TODAY)
    assert d["states"]["睡眠"] == "partial"
    assert d["series"]["睡眠"] == [["2026-11-08", 3.494], ["2026-11-09", 2.436]]   # 原数不删，页面上照样看得到


@pytest.mark.asyncio(loop_scope="session")
async def test_real_short_sleep_still_raises_gentle_rhythm_signal(pool, clean, settings):
    """门禁只挡残片，真的睡不够仍给出中性节奏提示（不标 high 红警、不写「仅 X 小时」羞耻句）。"""
    await sleep_rows(pool, [(date(2026, 11, 8), 4.5), (date(2026, 11, 9), 5.0), (date(2026, 11, 7), 2.4)])   # 2.4 是残片，不进平均
    p = await build(pool, settings)
    t = next(x for x in p["tensions"] if x["kind"] == "health_rhythm")
    assert "近 7 天平均睡眠 4.8 小时（偏短）" in t["detail"] and t["severity"] == "warn"
    assert "仅" not in t["detail"]
    assert p["sensing"]["sleep"]["valid_nights"] == 2 and p["sensing"]["sleep"]["partial_nights"] == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_one_complete_night_is_not_enough_to_judge_and_good_sleep_stays_quiet(pool, clean, settings):
    await sleep_rows(pool, [(date(2026, 11, 9), 4.0)])
    assert "health_rhythm" not in kinds(await build(pool, settings))     # 只有一晚完整的：以前也要至少两个点才判断
    await sleep_rows(pool, [(date(2026, 11, 8), 9.0)])
    p = await build(pool, settings)
    assert "health_rhythm" not in kinds(p) and p["sensing"]["sleep"]["state"] == "fresh"


@pytest.mark.asyncio(loop_scope="session")
async def test_sensing_marks_unconfigured_missing_and_stale(pool, clean, settings):
    assert (await build(pool, settings))["sensing"]["sleep"]["state"] == "unconfigured"        # 从没接过身体数据
    assert (await build(pool, settings))["sensing"]["calendar"]["state"] == "unconfigured"     # 日历没授权，不是「今天没安排」
    async with pool.acquire() as c:
        await c.execute("INSERT INTO health_samples(source, sample_id, kind, mode, on_date, measured_at, value, unit, created_by) VALUES ('apple_health', 's1', '步数', 'delta', $1, now(), 100, '步', 'test')", TODAY)
        assert (await domains.health_digest(c, TODAY))["sleep"]["state"] == "missing"          # 接了，但睡眠这一项没来过
    await sleep_rows(pool, [(TODAY - timedelta(days=6), 7.0)])
    assert (await build(pool, settings))["sensing"]["sleep"]["state"] == "stale"               # 有，但 6 天前的了
    assert "sensing" in await build(pool, settings, sealed=False)                              # 非封存视角：没有睡眠这一项，日历还在
    assert "sleep" not in (await build(pool, settings, sealed=False))["sensing"]
