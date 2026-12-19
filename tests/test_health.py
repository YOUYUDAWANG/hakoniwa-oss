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
    assert first == {"total": 2, "inserted": 2, "updated": 0, "unchanged": 0, "ignored": 0}
    assert again == {"total": 2, "inserted": 0, "updated": 0, "unchanged": 2, "ignored": 0}
    assert grown == {"total": 2, "inserted": 0, "updated": 1, "unchanged": 1, "ignored": 0}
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


@pytest.mark.asyncio(loop_scope="session")
async def test_health_auto_export_honors_units_and_canonical_synonyms(pool, clean, sealer):
    """回归（ref）：Health Auto Export 携带 lb/mi/min/kJ/°F/fl_oz_us 时必须换算为规范单位，
    且 count/count/min/dBASPL/km/hr 等 HealthKit 同义单位统一归口到箱庭规范单位。"""
    payload = {
        "data": {
            "metrics": [
                {"name": "weight_body_mass", "units": "lb", "data": [{"date": "2026-11-06 07:00:00 +0900", "qty": 150}]},
                {"name": "walking_running_distance", "units": "mi", "data": [{"date": "2026-11-06 08:00:00 +0900", "qty": 2}]},
                {"name": "sleep_analysis", "units": "min", "data": [{"date": "2026-11-06 00:00:00 +0900", "totalSleep": 450}]},
                {"name": "active_energy", "units": "kJ", "data": [{"date": "2026-11-06 10:00:00 +0900", "qty": 418.4}]},
                {"name": "body_temperature", "units": "°F", "data": [{"date": "2026-11-06 07:30:00 +0900", "qty": 98.6}]},
                {"name": "dietary_water", "units": "fl_oz_us", "data": [{"date": "2026-11-06 12:00:00 +0900", "qty": 10}]},
                {"name": "step_count", "units": "count", "data": [{"date": "2026-11-06 09:00:00 +0900", "qty": 1200}]},
                {"name": "heart_rate", "units": "count/min", "data": [{"date": "2026-11-06 09:05:00 +0900", "qty": 68}]},
                {"name": "environmental_audio_exposure", "units": "dBASPL", "data": [{"date": "2026-11-06 09:10:00 +0900", "qty": 55}]},
                {"name": "walking_speed", "units": "m/s", "data": [{"date": "2026-11-06 09:15:00 +0900", "qty": 1.5}]},
                # 单点自带 units 覆盖外层单位（同一次导出混带不同单位时以单点为准）
                {"name": "lean_body_mass", "units": "kg", "data": [{"date": "2026-11-06 07:00:00 +0900", "qty": 120, "units": "lb"}]},
            ]
        }
    }
    async with pool.acquire() as c:
        res = await _ingest(c, sealer, payload)
        assert res["inserted"] == 11
        rows = {r["kind"]: (r["value"], r["unit"]) for r in await c.fetch("SELECT kind, value, unit FROM health_metrics WHERE on_date = '2026-11-06'")}
    assert rows["体重"] == (Decimal("68.04"), "kg")
    assert rows["步行跑步距离"] == (Decimal("3.2187"), "km")
    assert rows["睡眠"] == (Decimal("7.5"), "小时")
    assert rows["活动能量"] == (Decimal("100"), "kcal")
    assert rows["体温"] == (Decimal("37"), "°C")
    assert rows["饮水量"] == (Decimal("295.7"), "mL")
    assert rows["步数"] == (Decimal("1200"), "步")
    assert rows["心率"] == (Decimal("68"), "bpm")
    assert rows["环境音量"] == (Decimal("55"), "dB")
    assert rows["步行速度"] == (Decimal("5.4"), "km/h")
    assert rows["去脂体重"] == (Decimal("54.43"), "kg")


@pytest.mark.asyncio(loop_scope="session")
async def test_daily_health_metrics_consistent_across_review_day_page_techo_and_life_state(
    pool, clean, sealer, settings,
):
    """回归（ref + 规范 4）：健康页、一日复盘、日页定稿、那一天手账、统一生活态与身心节律
    必须共用 domains.combine_day / health_day_metrics 口径——多条手记步数累加、多条测量值取平均，
    且手记不被后续同步的 apple_health 导入行覆盖。"""
    from zoneinfo import ZoneInfo

    from hakoniwa import day_page, day_techo, life_state, review_hub, review_rhythm

    day = date(2026, 11, 6)
    tz = ZoneInfo("Asia/Tokyo")
    now_dt = datetime(2026, 11, 6, 21, 0, tzinfo=tz)
    async with pool.acquire() as c:
        # 1) 用户手记两笔步数（3200 + 4800 = 8000）、两条静息心率（58 & 62 -> 均值 60）、
        #    两条体重（68.0 & 69.0 -> 均值 68.5）、两段睡眠（1.0 + 6.5 = 7.5）
        await domains.create(c, P, {"on_date": day.isoformat(), "kind": "步数", "value": "3200", "unit": "步"}, sealer, "t", "web")
        await domains.create(c, P, {"on_date": day.isoformat(), "kind": "步数", "value": "4800", "unit": "步"}, sealer, "t", "web")
        await domains.create(c, P, {"on_date": day.isoformat(), "kind": "静息心率", "value": "58", "unit": "bpm"}, sealer, "t", "web")
        await domains.create(c, P, {"on_date": day.isoformat(), "kind": "静息心率", "value": "62", "unit": "bpm"}, sealer, "t", "web")
        await domains.create(c, P, {"on_date": day.isoformat(), "kind": "体重", "value": "68.0", "unit": "kg"}, sealer, "t", "web")
        await domains.create(c, P, {"on_date": day.isoformat(), "kind": "体重", "value": "69.0", "unit": "kg"}, sealer, "t", "web")
        await domains.create(c, P, {"on_date": day.isoformat(), "kind": "睡眠", "value": "1.0", "unit": "小时"}, sealer, "t", "web")
        await domains.create(c, P, {"on_date": day.isoformat(), "kind": "睡眠", "value": "6.5", "unit": "小时"}, sealer, "t", "web")

        # 2) 之后 Apple Health 同步写进 id 更大的导入行（若按 ORDER BY id DESC 截取单条会静默覆盖手记）
        await _ingest(c, sealer, {"date": day.isoformat(), "steps": 2500, "weight": 72.0, "sleep_hours": 4.0})
        await _ingest(c, sealer, {
            "metrics": [{"date": day.isoformat(), "kind": "静息心率", "value": 75, "unit": "bpm", "mode": "point"}],
        })

        # 权威健康汇总与单日读函数
        digest_latest = await _latest(c)
        day_m = await domains.health_day_metrics(c, day)
        assert digest_latest["步数"] == 8000 and float(day_m["步数"]["value"]) == 8000
        assert digest_latest["静息心率"] == 60 and float(day_m["静息心率"]["value"]) == 60
        assert digest_latest["体重"] == 68.5 and float(day_m["体重"]["value"]) == 68.5
        assert digest_latest["睡眠"] == 7.5 and float(day_m["睡眠"]["value"]) == 7.5

        # 一日复盘
        rev = await review_hub.build_daily_review(
            c, sealer, settings, on_d=day, today_d=day, now_dt=now_dt, refresh_mentor=False,
        )
        assert rev["kpis"]["sleep"]["steps"] == 8000
        assert rev["kpis"]["sleep"]["resting_hr"] == 60
        assert rev["kpis"]["sleep"]["hours"] == 7.5

        # 日页视图
        dp = await day_page.view(c, sealer, settings, day, now=now_dt)
        body = dp["page"]["body"]
        assert body["步数"]["value"] == 8000
        assert body["静息心率"]["value"] == 60
        assert body["体重"]["value"] == 68.5
        assert body["睡眠"]["value"] == 7.5

        # 那一天手账底片
        film = await day_techo.build_day_film(c, sealer, settings, day, now=now_dt)
        assert film["body_metrics"]["步数"] == "8000.0步"
        assert film["body_metrics"]["静息心率"] == "60.0bpm"
        assert film["body_metrics"]["体重"] == "68.5kg"

        # 统一生活态投影 & 睡眠回落
        ls = await life_state.recompute_day(c, sealer, day, tz_id="Asia/Tokyo", now_dt=now_dt)
        assert ls["features"]["metrics"]["steps"]["value"] == 8000
        assert ls["features"]["metrics"]["resting_hr_bpm"]["value"] == 60
        assert ls["features"]["sleep"]["hours"] == 7.5
        sl_ro = await life_state.get_day_sleep(c, sealer, day, tz_id="Asia/Tokyo", allow_write=False)
        assert sl_ro["hours"] == 7.5

        # 身心节律窗口外最新读数 fallback（20 天后查询，7 天窗外仍应按 combine_day 聚合 2026-11-06）
        later_d = date(2026, 11, 26)
        rhy = await review_rhythm.build_rhythm_review(
            c, sealer, settings, on_d=later_d, today_d=later_d, now_dt=datetime(2026, 11, 26, 21, 0, tzinfo=tz),
        )
        cards = {
            item["metric"]: item
            for grp in (rhy.get("history", {}).get("health_groups") or [])
            for item in (grp.get("items") or [])
        }
        assert cards["steps"]["latest_display"] == "8,000 步"
        assert cards["resting_heart_rate"]["latest_display"] == "60 bpm"
        assert cards["weight"]["latest_display"] == "68.5 kg"


@pytest.mark.asyncio(loop_scope="session")
async def test_apple_health_http_write_scope_sleep_asleep_and_ignored_count(pool, clean, settings, monkeypatch):
    """回归（#13-2 / #15-S2）：
    1. 按 docs/shortcuts.md 官方教程仅勾选 write 作用域的 key 调用 POST /api/connectors/apple-health 必须放行 200（仅 read 拒 403）；
    2. Health Auto Export 的 sleep_analysis 同时支持 asleep 字段与仅传 sleepStart..sleepEnd 时长推算，英文指标统一入库为标准中文名；
    3. 同批中无法解析的坏数据点返回 ignored 计数，杜绝静默吞数据。"""
    import httpx
    from starlette.testclient import TestClient

    from fakes import FakeNenrin
    from hakoniwa import nenrin, server
    from hakoniwa.auth import create_key

    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))

    async with pool.acquire() as c:
        write_only_key = await create_key(c, "iphone-hae", ["write"])
        read_only_key = await create_key(c, "ro", ["read"])

    payload = {
        "data": {
            "metrics": [
                {
                    "name": "step_count",
                    "units": "count",
                    "data": [
                        {"date": "2026-12-03 09:00:00 +0900", "qty": 3200, "source": "iPhone"},
                        {"date": "2026-12-03 18:00:00 +0900", "qty": 2800, "source": "iPhone"},
                        {"date": "2026-12-03 18:00:00 +0900", "qty": 4500, "source": "Apple Watch"},
                        {"date": "2026-12-03 19:00:00 +0900"},  # 缺值坏点 -> 计入 ignored
                    ],
                },
                {
                    "name": "sleep_analysis",
                    "units": "hr",
                    "data": [
                        {
                            "date": "2026-12-03 00:00:00 +0900",
                            "sleepStart": "2026-12-02 23:30:00 +0900",
                            "sleepEnd": "2026-12-03 06:18:00 +0900",
                            "asleep": 6.8,
                        },
                        {
                            # 无 asleep/totalSleep/qty，仅靠跨午夜 sleepStart..sleepEnd 推算时长（7.5 小时）
                            "sleepStart": "2026-12-01 23:45:00 +0900",
                            "sleepEnd": "2026-12-02 07:15:00 +0900",
                        },
                    ],
                },
            ]
        }
    }

    with TestClient(server.build_app(settings)) as tc:
        r_ro = tc.post("/api/connectors/apple-health", json=payload, headers={"Authorization": f"Bearer {read_only_key}"})
        assert r_ro.status_code == 403

        r_ok = tc.post("/api/connectors/apple-health", json=payload, headers={"Authorization": f"Bearer {write_only_key}"})
        assert r_ok.status_code == 200, r_ok.text
        out = r_ok.json()
        assert out == {"total": 5, "inserted": 5, "updated": 0, "unchanged": 0, "ignored": 1}

    async with pool.acquire() as c:
        m_1203 = await domains.health_day_metrics(c, date(2026, 12, 3))
        m_1202 = await domains.health_day_metrics(c, date(2026, 12, 2))
        kinds_in_db = {r["kind"] for r in await c.fetch("SELECT DISTINCT kind FROM health_samples")}
    assert float(m_1203["步数"]["value"]) == 6000.0
    assert float(m_1203["睡眠"]["value"]) == pytest.approx(6.8, abs=0.01)
    assert float(m_1202["睡眠"]["value"]) == pytest.approx(7.5, abs=0.01)
    assert kinds_in_db == {"步数", "睡眠"}


@pytest.mark.asyncio(loop_scope="session")
async def test_legacy_english_metric_aliases_normalized_and_rings_honest(pool, clean, sealer, settings):
    """回归（#13-2 / #14-D4 / #15-S2，零历史表改写）：
    1. 历史遗留英文 steps / sleep_hours 与中文「步数」同存时，domains 单一读口先归一再去重合并，消除 12,920 vs 4,500 同屏互搏；
    2. 全景与复盘节律三环步数目标统一为 8,000 步；
    3. 当日无屏幕采集样本时，全景 focus 环诚实标记 measured=False / current=None / '未同步'，严禁谎报 '0.0 小时'。"""
    from zoneinfo import ZoneInfo

    from hakoniwa import observatory, review_hub, review_rhythm

    tz = ZoneInfo("Asia/Tokyo")
    d_yday = date(2026, 12, 3)
    d_today = date(2026, 12, 4)
    now_today = datetime(2026, 12, 4, 15, 0, tzinfo=tz)

    async with pool.acquire() as c:
        # 植入昨日历史英文行 + 中文导入行（原 bug：14 天条相加翻倍成 12,920，一日总览只读中文得 4,500 且漏读 sleep_hours）
        await c.execute(
            """INSERT INTO health_metrics(on_date, kind, value, unit, note, created_by, source)
               VALUES ($1, 'steps', 8420, 'count', '', 'legacy', 'apple_health'),
                      ($1, '步数', 4500, '步', '', 'sync', 'apple_health'),
                      ($1, 'sleep_hours', 7.2, 'hr', '', 'legacy', 'apple_health'),
                      ($2, '步数', 6000, '步', '', 'sync', 'apple_health')""",
            d_yday,
            d_today,
        )

        m_yday = await domains.health_day_metrics(c, d_yday, kinds=["步数", "睡眠"])
        assert float(m_yday["步数"]["value"]) == 8420.0 and m_yday["步数"]["unit"] == "步"
        assert float(m_yday["睡眠"]["value"]) == pytest.approx(7.2) and m_yday["睡眠"]["unit"] == "小时"

        rev_yday = await review_hub.build_daily_review(
            c, sealer, settings, on_d=d_yday, today_d=d_today, now_dt=now_today, refresh_mentor=False,
        )
        rhy_yday = await review_rhythm.build_rhythm_review(
            c, sealer, settings, on_d=d_yday, today_d=d_today, now_dt=now_today,
        )
        rib_yday = next(x for x in rhy_yday["ribbon_14d"] if x["date"] == d_yday.isoformat())
        ser_yday = next(x for x in rhy_yday["history"]["series"] if x["date"] == d_yday.isoformat())
        assert rev_yday["kpis"]["sleep"]["steps"] == 8420
        assert rev_yday["kpis"]["sleep"]["hours"] == pytest.approx(7.2)
        assert rib_yday["steps"] == 8420 and rib_yday["sleep_hours"] == pytest.approx(7.2)
        assert ser_yday["steps"] == 8420 and ser_yday["sleep_hours"] == pytest.approx(7.2)

        # 今日 6,000 步且无任何屏幕采集样本：全景与复盘节律步数目标均为 8,000（75%），全景 focus 环绝不谎报 0.0 小时
        obs_rt = await observatory._build_rhythm_telemetry(c, sealer, d_today, now_today)
        rhy_today = await review_rhythm.build_rhythm_review(
            c, sealer, settings, on_d=d_today, today_d=d_today, now_dt=now_today,
        )
        assert obs_rt["rings"]["walk"]["target"] == 8000.0
        assert obs_rt["rings"]["walk"]["pct"] == 75
        assert rhy_today["selected_day"]["rings"]["walk"]["pct"] == 75
        assert obs_rt["rings"]["focus"]["measured"] is False
        assert obs_rt["rings"]["focus"]["current"] is None
        assert obs_rt["rings"]["focus"]["label"] == "未同步"
        assert obs_rt["rings"]["focus"]["display"] == "未同步"
        assert "0.0 小时" not in str(obs_rt["rings"]["focus"])
