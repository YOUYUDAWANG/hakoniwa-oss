"""第三阶段隐式不变量回归测试（真实 PostgreSQL）：
- E1：健康记录手记与样本统一经 normalize_health_unit 换算后再汇总（combine_day / combine_samples / life_state）
- C-01：auto_verify 单事务生成并同步写入 verify_attempt_id，核验签收闭环可真实跑通
- FIN-01 / FIN-03：煤炉经营看板严格按 owner='公司'、currency='JPY' 聚合，跨日已结算订单按订单身份去重不双算
- C-19：日页空源保护覆盖真实 schedule/screens 字段、年轮空日期不绕过 Uncovered、T3 失败可观测、并发定稿不丢版本
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import confirm_cards, day_page, domains, life_state, nijika_bridge, observatory
from hakoniwa.brain import schedule as brain_schedule
from hakoniwa.seal import Sealer, new_key


def test_e1_combine_day_and_samples_normalize_manual_units():
    # 手记 132 lb 必须折算为 kg（~59.87 kg），绝不能原样标成 132 kg
    val_lb, unit_lb = domains.combine_day("体重", [{"source": "manual", "value": Decimal("132"), "unit": "lb"}])
    assert unit_lb == "kg"
    assert abs(val_lb - Decimal("59.87")) <= Decimal("0.02")

    # 混合单位手记累加：500 m + 2 km = 2.5 km（绝不能算出 502 km）
    val_dist, unit_dist = domains.combine_day(
        "步行跑步距离",
        [
            {"source": "manual", "value": Decimal("500"), "unit": "m"},
            {"source": "manual", "value": Decimal("2"), "unit": "km"},
        ],
    )
    assert unit_dist == "km"
    assert val_dist == Decimal("2.5")

    # 混合单位导入样本：同源 delta 500 m + 1.5 km = 2.0 km
    sample_total = domains.combine_samples(
        "步行跑步距离",
        [
            {"source": "watch", "mode": "delta", "value": Decimal("500"), "unit": "m"},
            {"source": "watch", "mode": "delta", "value": Decimal("1.5"), "unit": "km"},
        ],
    )
    assert sample_total == Decimal("2.0")


@pytest.mark.asyncio(loop_scope="session")
async def test_e1_life_state_loads_health_samples_with_unit_normalization_and_aliases(pool, clean):
    day = date(2026, 12, 1)
    tz = ZoneInfo("Asia/Tokyo")
    ts = datetime(2026, 12, 1, 9, 0, tzinfo=tz)
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO health_samples(source, sample_id, kind, on_date, measured_at, value, unit, mode, note, created_by)
               VALUES ('apple_health/watch', 's-ws-mps', 'walking_speed', $1, $2, 1.5, 'm/s', 'point', '', 'test'),
                      ('apple_health/watch', 's-wt-f', '睡眠手腕温度', $1, $2, 98.6, '°F', 'point', '', 'test')""",
            day,
            ts,
        )
        metrics, _, _ = await life_state._load_day_metrics(conn, day, tz)
    assert metrics["walking_speed_kmh"]["value"] == 5.4
    assert metrics["wrist_temp_c"]["value"] == 37.0


@pytest.mark.asyncio(loop_scope="session")
async def test_c01_auto_verify_shares_attempt_id_in_same_tx_and_completes_dispatch_verification(pool, clean):
    sealer = Sealer(new_key())
    today = date(2026, 12, 5)
    now = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)

    async with pool.acquire() as conn:
        action = {"type": "dispatch", "project": "hakoniwa", "task": "验证 C-01 核验闭环"}
        item_id = await conn.fetchval(
            """INSERT INTO butler_items(mode, kind, key, title, detail, action, status, exec, targets, decided_at)
               VALUES ('suggested', 'dispatch', 'test-c01', $1, '', $2, 'accepted', $3::jsonb, ARRAY[]::text[], now() - interval '1 hour')
               RETURNING id""",
            sealer.seal("C-01 核验测试"),
            sealer.seal(json.dumps(action, ensure_ascii=False)),
            {"state": "needs_review", "verify_phase": "pending_verify"},
        )

    env = SimpleNamespace(sealer=sealer, today=today, nenrin=None)
    brain = SimpleNamespace(
        pool=pool,
        sealer=sealer,
        env=lambda: env,
        now_fn=lambda: now,
        live_runs={},
    )

    with patch.object(nijika_bridge, "notify_inbox_wakeup") as mock_wake:
        ran = await brain_schedule.auto_verify(brain, per_tick=2, wsl_grace=True)
    assert len(ran) == 1
    assert mock_wake.call_count == 1

    async with pool.acquire() as conn:
        item_row = await conn.fetchrow("SELECT exec FROM butler_items WHERE id=$1", item_id)
        ex = item_row["exec"]
        inbox_id = ex["verify_inbox_id"]
        attempt_id = ex["verify_attempt_id"]
        assert ex["verify_phase"] == "verifying"
        assert isinstance(attempt_id, str) and len(attempt_id) >= 8

        inbox_row = await conn.fetchrow("SELECT id, run_id, payload FROM nijika_inbox WHERE id=$1", inbox_id)
        assert inbox_row is not None
        ctx = inbox_row["payload"]["context"]
        assert ctx["verify_attempt_id"] == attempt_id
        assert ctx["slot"] == f"item-{item_id}"

        # 模拟 WSL Hermes 领取并执行 verify_dispatch：必须能够一次签收成功！
        await conn.execute(
            "UPDATE nijika_inbox SET bridge_status='claimed', session_id='hermes-sess-c01' WHERE id=$1",
            inbox_id,
        )
        verified = await confirm_cards.butler_verify_dispatch(
            conn,
            env,
            item_id,
            "done",
            "已实地核验完成",
            "检查回执确认已完成",
            model_origin={
                "task_id": int(inbox_id),
                "run_id": int(inbox_row["run_id"]),
                "session_id": "hermes-sess-c01",
            },
        )
        assert verified["exec"]["state"] == "done"
        assert verified["exec"]["verified_by"] == "butler"
        assert verified["exec"]["verify_phase"] == "success"


@pytest.mark.asyncio(loop_scope="session")
async def test_fin01_fin03_mercari_studio_currency_isolation_owner_filter_and_cross_day_dedup(pool, clean):
    today = date(2026, 12, 5)
    day1 = today - timedelta(days=4)
    day3 = today - timedelta(days=2)

    async with pool.acquire() as conn:
        # 1) 个人在途单与非日元在途单：绝不能混进公司 JPY 在途额
        await conn.execute(
            """INSERT INTO escrow_orders(source, ext_id, marketplace, item_id, title, ordered_on, gross_amount, est_net_amount, currency, owner, stage)
               VALUES
                 ('mercari_system', 'mrm:sale:comp-jpy-transit', 'Mercari', 'item1', '公司日元在途', $1, 5000, 4500, 'JPY', '公司', 'awaiting_settlement'),
                 ('mercari_system', 'mrm:sale:personal-leak', 'Mercari', 'item2', '个人订单', $1, 9000, 8000, 'JPY', '个人', 'awaiting_settlement'),
                 ('mercari_system', 'ebay:usd-transit', 'eBay', 'item3', '美元在途', $1, 100, 88, 'USD', '公司', 'awaiting_settlement'),
                 ('mercari_system', 'mrm:sale:crossday-999', 'Mercari', 'item999', '跨日结算单', $1, 12000, 10000, 'JPY', '公司', 'settled'),
                 ('mercari_system', 'yahoo:unmatched-day3', 'Yahoo!フリマ', 'item888', '未入流水已结单', $2, 3500, 3000, 'JPY', '公司', 'settled')""",
            day1,
            day3,
        )
        # 2) 跨日结算单在 Day 3 落入公司 JPY 收入流水；另有一笔 USD 公司收入不能 1:1 混入 JPY
        await conn.execute(
            """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, ext_id, note, created_by, source)
               VALUES
                 ($1, '收入', 10000, 'JPY', '收入', 'Mercari', '公司', 'mrm:sale:crossday-999', '', 'test', 'mercari_system'),
                 ($1, '收入', 200, 'USD', '收入', 'eBay', '公司', 'ebay:usd-settled', '', 'test', 'ebay')""",
            day3,
        )
        studio = await observatory._build_mercari_studio(conn, today)

    # 在途仅含公司 JPY（4500），个人 8000 与 USD 88 均未混入
    assert studio["currency"] == "JPY"
    assert studio["in_transit_total"] == 4500.0
    assert studio["non_jpy"]["in_transit"] == {"USD": 88.0}
    assert studio["non_jpy"]["received_30d"] == {"USD": 200.0}
    # 实收 = 跨日结算单 10000（计一次而非两倍 20000！）+ 未入流水的已结单 3000 = 13000（USD 200 未混加）
    assert studio["received_30d"] == 13000.0
    assert studio["settled_count"] == 2
    by_date = {d["date"]: d for d in studio["daily_series"]}
    assert by_date[day1.isoformat()]["revenue"] == 0.0
    assert by_date[day3.isoformat()]["revenue"] == 13000.0


@pytest.mark.asyncio(loop_scope="session")
async def test_c19_day_page_empty_source_guard_uncovered_and_concurrent_freeze(pool, clean):
    sealer = Sealer(new_key())
    day = date(2026, 12, 1)
    now = datetime(2026, 12, 5, 12, 0, tzinfo=ZoneInfo("Asia/Tokyo"))
    settings = SimpleNamespace(timezone="Asia/Tokyo")

    # 1) 年轮带空 evidence_date 时，不能绕过 Uncovered
    fake_nenrin = SimpleNamespace(
        facts=AsyncMock(
            return_value=[{"id": 1, "evidence_date": ""}]
            + [{"id": i + 2, "evidence_date": "2026-12-04"} for i in range(day_page.NENRIN_LIMIT - 1)]
        )
    )
    async with pool.acquire() as conn:
        with patch("hakoniwa.workshop_state.build_day_activity", side_effect=RuntimeError("t3 down")):
            p = await day_page.collect(conn, sealer, settings, day, now=now, nenrin=fake_nenrin)
    assert "decided" in (p.get("unavailable") or {})
    assert "made_t3" in (p.get("unavailable") or {})

    # 2) 空源保护：schedule 与 screens 原先非空，再次定稿返回空源时必须保留原块
    v1_page = {
        "date": day.isoformat(),
        "schedule": [{"title": "重要日程"}],
        "screens": {"computer_minutes": 120, "phone_minutes": 45, "top_apps": ["Cursor"]},
        "words": ["hello"],
        "journal": [],
    }
    v2_empty_page = {
        "date": day.isoformat(),
        "schedule": [],
        "screens": {"computer_minutes": 0, "phone_minutes": 0, "top_apps": []},
        "words": ["hello", "world"],
        "journal": [],
    }
    async with pool.acquire() as conn:
        with patch.object(day_page, "collect", new=AsyncMock(return_value=v1_page)):
            r1 = await day_page.freeze(conn, sealer, settings, day, now=now)
        assert r1 == {"date": day.isoformat(), "version": 1, "changed": True}
        with patch.object(day_page, "collect", new=AsyncMock(return_value=v2_empty_page)):
            r2 = await day_page.freeze(conn, sealer, settings, day, now=now)
        assert r2 == {"date": day.isoformat(), "version": 2, "changed": True}
        got = await day_page.latest(conn, sealer, day)
        assert got is not None
        assert got["page"]["schedule"] == [{"title": "重要日程"}]
        assert got["page"]["screens"]["computer_minutes"] == 120
        assert got["page"]["screens"]["phone_minutes"] == 45

    # 3) 并发定稿：两个不同内容同时 freeze 同一天，串行化后均落盘，绝不静默丢版本
    day2 = date(2026, 12, 2)
    gate = asyncio.Event()
    tags = iter(["alpha", "beta"])
    ready = 0

    async def _slow_collect(*_a, **_kw):
        nonlocal ready
        tag = next(tags)
        ready += 1
        if ready >= 2:
            gate.set()
        await asyncio.wait_for(gate.wait(), timeout=5)
        return {"date": day2.isoformat(), "words": [tag], "journal": []}

    async def _run_freeze():
        async with pool.acquire() as c:
            return await day_page.freeze(c, sealer, settings, day2, now=now)

    with patch.object(day_page, "collect", new=_slow_collect):
        res_a, res_b = await asyncio.gather(_run_freeze(), _run_freeze())
    assert res_a["changed"] is True and res_b["changed"] is True
    assert sorted([res_a["version"], res_b["version"]]) == [1, 2]
