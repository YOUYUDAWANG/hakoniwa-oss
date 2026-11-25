"""健康导入：原始样本单独留、累加量和测量值分开聚合、按来源分开、手记不被导入覆盖（设计审查 2026-11-07 第 7 节的回归）。"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from hakoniwa import connectors, domains
from hakoniwa.seal import Sealer

TODAY = date(2026, 11, 7)
P = domains.COLLECTIONS["health_metrics"]


def _hae(name: str, units: str, points: list[dict]) -> dict:
    """Health Auto Export 的格式"""
    return {"data": {"metrics": [{"name": name, "units": units, "data": points}]}}


async def _ingest(c, sealer, payload):
    return await connectors.ingest_apple_health(c, sealer, payload, "t", TODAY)


async def _latest(c) -> dict:
    return {m["kind"]: m["value"] for m in (await domains.health_digest(c, TODAY))["latest"]}


async def _daily(c, kind: str) -> dict:
    """digest 趋势里这一项的每日汇总 {日期: 值}"""
    return dict((await domains.health_digest(c, TODAY))["series"].get(kind, []))


@pytest.fixture
def sealer(settings):
    return Sealer(settings.seal_key.get_secret_value())


@pytest.mark.asyncio(loop_scope="session")
async def test_step_segments_add_up(pool, clean, sealer):
    async with pool.acquire() as c:
        # 回归：同一天两段步数 1000、2000 依次导入，以前后一段覆盖前一段，只剩 2000
        await _ingest(c, sealer, _hae("step_count", "count", [{"date": "2026-11-06 08:00:00 +0900", "qty": 1000}]))
        await _ingest(c, sealer, _hae("step_count", "count", [{"date": "2026-11-06 12:00:00 +0900", "qty": 2000}]))
        # 同一份里的两段也相加
        await _ingest(c, sealer, _hae("step_count", "count", [{"date": "2026-11-05 08:00:00 +0900", "qty": 300},
                                                              {"date": "2026-11-05 09:00:00 +0900", "qty": 400}]))
        assert await _daily(c, "步数") == {"2026-11-05": 700, "2026-11-06": 3000}
        # 集合 API 读到的也是每日汇总，一天一条
        items = await domains.list_items(c, P, sealer, where={"kind": "步数"})
        assert [(i["on_date"], i["value"], i["source"]) for i in items] == [("2026-11-06", 3000, "apple_health"), ("2026-11-05", 700, "apple_health")]
        # 当日累计取最大：快捷指令一天报两次 6000、5800（晚的那次反而少了），按 6000 算
        await _ingest(c, sealer, {"date": "2026-11-04", "steps": 6000})
        await _ingest(c, sealer, {"date": "2026-11-04", "steps": 5800})
        # 写明是增量的，只有日期也相加
        await _ingest(c, sealer, {"mode": "delta", "metrics": [{"date": "2026-11-03", "kind": "步数", "value": 1000},
                                                               {"date": "2026-11-03", "kind": "步数", "value": 2000}]})
        daily = await _daily(c, "步数")
    assert daily["2026-11-04"] == 6000 and daily["2026-11-03"] == 3000


@pytest.mark.asyncio(loop_scope="session")
async def test_reimport_same_sample_not_duplicated(pool, clean, sealer):
    payload = _hae("step_count", "count", [{"date": "2026-11-06 08:00:00 +0900", "qty": 1000}, {"date": "2026-11-06 12:00:00 +0900", "qty": 2000}])
    by_id = {"source": "Withings", "metrics": [{"id": "w-1", "measured_at": "2026-11-06T07:30:00+09:00", "kind": "体重", "value": 68.2, "unit": "kg"}]}
    async with pool.acquire() as c:
        first = await _ingest(c, sealer, payload)
        again = await _ingest(c, sealer, payload)
        # 按小时导出的那段后来变多了：同一时刻的样本只更新数值，不会再加一遍
        payload["data"]["metrics"][0]["data"][1]["qty"] = 2500
        grown = await _ingest(c, sealer, payload)
        # 来源给了样本 ID 的按 ID 认；只有日期的快捷指令同样的数再发一次也不重复存
        await _ingest(c, sealer, by_id)
        await _ingest(c, sealer, by_id)
        await _ingest(c, sealer, {"date": "2026-11-05", "weight": 68.4})
        flat_again = await _ingest(c, sealer, {"date": "2026-11-05", "weight": 68.4})
        n = await c.fetchval("SELECT count(*) FROM health_samples")
        steps = await _daily(c, "步数")
    assert first == {"total": 2, "inserted": 2, "updated": 0, "unchanged": 0}
    assert again == {"total": 2, "inserted": 0, "updated": 0, "unchanged": 2}
    assert grown == {"total": 2, "inserted": 0, "updated": 1, "unchanged": 1}
    assert flat_again["unchanged"] == 1
    assert n == 4 and steps == {"2026-11-06": 3500}


@pytest.mark.asyncio(loop_scope="session")
async def test_multiple_measurements_all_kept(pool, clean, sealer):
    async with pool.acquire() as c:
        await _ingest(c, sealer, _hae("weight_body_mass", "kg", [{"date": "2026-11-06 07:00:00 +0900", "qty": 68.0},
                                                                 {"date": "2026-11-06 22:00:00 +0900", "qty": 68.7}]))
        await _ingest(c, sealer, {"metrics": [{"date": "2026-11-06", "kind": "体重", "value": 68.2, "unit": "kg"}]})  # 只有日期的另一次也留着
        # 测量值的每日汇总取当天平均：体重 (68.2 + 68.0 + 68.7) / 3
        assert (await _latest(c))["体重"] == 68.3
        weights = await c.fetch("SELECT value, measured_at, unit, mode FROM health_samples WHERE kind = '体重' ORDER BY measured_at NULLS FIRST, id")
        assert [(float(r["value"]), r["unit"], r["mode"]) for r in weights] == [(68.2, "kg", "point"), (68.0, "kg", "point"), (68.7, "kg", "point")]
        assert weights[0]["measured_at"] is None and weights[1]["measured_at"] == datetime(2026, 11, 5, 22, 0, tzinfo=timezone.utc)
        # Health Auto Export 的血压一个点里有收缩压和舒张压，拆成两项，两次读数取平均
        await _ingest(c, sealer, _hae("blood_pressure", "mmHg", [{"date": "2026-11-06 07:05:00 +0900", "systolic": 124, "diastolic": 82},
                                                                 {"date": "2026-11-06 21:00:00 +0900", "systolic": 118, "diastolic": 78}]))
        latest = await _latest(c)
    assert latest["血压收缩"] == 121 and latest["血压舒张"] == 80


@pytest.mark.asyncio(loop_scope="session")
async def test_manual_entry_not_overwritten(pool, clean, sealer):
    async with pool.acquire() as c:
        steps = await domains.create(c, P, {"on_date": "2026-11-06", "kind": "步数", "value": "8000", "unit": "步", "note": "手表没戴，估的"}, sealer, "t", "web")
        weight = await domains.create(c, P, {"on_date": "2026-11-06", "kind": "体重", "value": "67.9", "unit": "kg"}, sealer, "t", "web")
        await _ingest(c, sealer, {"date": "2026-11-06", "steps": 3000, "weight": 68.5})
        kept = await domains.get(c, P, steps["id"], sealer)
        kept_w = await domains.get(c, P, weight["id"], sealer)
        n = await c.fetchval("SELECT count(*) FROM health_metrics")
        latest = await _latest(c)
    assert (kept["value"], kept["note"], kept["source"]) == (8000, "手表没戴，估的", "web")
    assert kept_w["value"] == 67.9 and n == 4  # 两条手记 + 两条导入汇总
    # 当天有手记的，每日汇总以手记为准
    assert latest["步数"] == 8000 and latest["体重"] == 67.9


@pytest.mark.asyncio(loop_scope="session")
async def test_two_sources_same_day_kept_apart(pool, clean, sealer):
    async with pool.acquire() as c:
        await _ingest(c, sealer, {"source": "iPhone", **_hae("step_count", "count", [{"date": "2026-11-06 08:00:00 +0900", "qty": 1000},
                                                                                    {"date": "2026-11-06 12:00:00 +0900", "qty": 2000}])})
        # 手表同一时刻也报了一段：来源不同，各存各的
        await _ingest(c, sealer, _hae("step_count", "count", [{"date": "2026-11-06 08:00:00 +0900", "qty": 2500, "source": "Apple Watch"}]))
        await _ingest(c, sealer, {"source": "Omron", "date": "2026-11-06", "systolic": 120})
        await _ingest(c, sealer, {"source": "手机血压计", "date": "2026-11-06", "systolic": 130})
        per_source = {(r["source"], r["kind"]): r["v"] for r in await c.fetch("SELECT source, kind, sum(value) AS v FROM health_samples GROUP BY source, kind")}
        latest = await _latest(c)
    assert per_source == {("apple_health/iPhone", "步数"): 3000, ("apple_health/Apple Watch", "步数"): 2500,
                          ("apple_health/Omron", "血压收缩"): 120, ("apple_health/手机血压计", "血压收缩"): 130}
    # 步数各来源先各算（手机 3000、手表 2500）再取大的，不相加也不互相顶掉；血压两次读数取平均
    assert latest["步数"] == 3000 and latest["血压收缩"] == 125


@pytest.mark.asyncio(loop_scope="session")
async def test_sample_note_stays_sealed(pool, clean, sealer):
    async with pool.acquire() as c:
        await _ingest(c, sealer, {"date": "2026-11-06", "weight": 68.4, "note": "早上空腹"})
        raw = await c.fetchval("SELECT note FROM health_samples")
        summary = await c.fetchval("SELECT note FROM health_metrics WHERE source = 'apple_health'")
    assert raw.startswith("enc:v1:") and "空腹" not in raw and sealer.open(raw) == "早上空腹"
    assert summary.startswith("enc:v1:") and sealer.open(summary) == "早上空腹"


@pytest.mark.asyncio(loop_scope="session")
async def test_wider_apple_health_kinds_from_phone_app(pool, clean, sealer):
    """2026-11-11 箱庭手机应用扩到苹果「健康」里的其余项目：英文种类名翻成中文，测量值取平均，距离、训练、提醒按段相加。"""
    def m(kind, value, at, sid, **extra):
        return {"kind": kind, "value": value, "on_date": "2026-11-10", "measured_at": at, "id": sid, "source": "Apple Watch", **extra}
    payload = {"metrics": [
        m("heart_rate_variability", 42, "2026-11-10T03:00:00+09:00", "h1", unit="ms", mode="point"),
        m("heart_rate_variability", 58, "2026-11-10T05:00:00+09:00", "h2", unit="ms", mode="point"),
        m("oxygen_saturation", 97, "2026-11-10T03:10:00+09:00", "o1", unit="%", mode="point"),
        m("walking_running_distance", 1.2, "2026-11-10T09:00:00+09:00", "d1", unit="km", mode="delta"),
        m("walking_running_distance", 0.8, "2026-11-10T18:00:00+09:00", "d2", unit="km", mode="delta"),
        m("workout", 32, "2026-11-10T19:00:00+09:00", "w1", unit="分钟", mode="delta", note="跑步 · 280 kcal · 4.8 km"),
        m("workout", 20, "2026-11-10T21:00:00+09:00", "w2", unit="分钟", mode="delta", note="力量训练 · 110 kcal"),
        m("alert_high_heart_rate", 1, "2026-11-10T15:00:00+09:00", "a1", unit="次", mode="delta"),
        m("state_of_mind", 0.4, "2026-11-10T22:00:00+09:00", "s1", unit="愉悦度", mode="point", note="全天心情 · 略愉快"),
    ]}
    async with pool.acquire() as c:
        out = await _ingest(c, sealer, payload)
        assert out["inserted"] == 9
        rows = {r["kind"]: (r["value"], r["unit"]) for r in await c.fetch("SELECT kind, value, unit FROM health_metrics WHERE on_date = '2026-11-10'")}
        assert await c.fetchval("SELECT note FROM health_samples WHERE kind = '体能训练' LIMIT 1") != "跑步 · 280 kcal · 4.8 km"   # 备注是密文
    assert rows["心率变异性"] == (Decimal("50"), "ms") and rows["血氧"] == (Decimal("97"), "%")
    assert rows["步行跑步距离"] == (Decimal("2.0"), "km") and rows["体能训练"] == (Decimal("52"), "分钟")
    assert rows["心率过高提醒"] == (Decimal("1"), "次") and rows["心情"] == (Decimal("0.4"), "愉悦度")
