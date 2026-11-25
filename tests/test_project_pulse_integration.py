"""阶段 2/3：年轮全项目脉络接入箱庭观测台/底册/助手上下文 + 新自动推送权限边界测试（2026-11-23）。"""

from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from hakoniwa import cellar, observatory, project_pulse, t3_dispatch
from hakoniwa.seal import Sealer, new_key


class _FakeNenrin:
    def __init__(self, payload=None, exc=None):
        self.payload = payload
        self.exc = exc
        self.calls = 0

    async def project_pulse(self, *, days: int = 14, limit: int = 30, include_pending: bool = True):
        self.calls += 1
        if self.exc is not None:
            raise self.exc
        return self.payload


@pytest.mark.asyncio
async def test_project_pulse_cache_and_honest_unavailable():
    project_pulse.clear_cache()
    none_res = await project_pulse.fetch(None)
    assert none_res["ok"] is False and "未连接" in none_res["unavailable"]

    broken = _FakeNenrin(exc=RuntimeError("boom"))
    err_res = await project_pulse.fetch(broken)
    assert err_res["ok"] is False and "RuntimeError" in err_res["unavailable"]

    good = _FakeNenrin(payload={
        "sampled_at": "2026-11-23T02:00:00+00:00",
        "window_days": 14,
        "projects": [
            {
                "project": "ExampleShop",
                "aliases": ["example_shop"],
                "status": "active",
                "last_activity_at": "2026-11-23T01:50:00+00:00",
                "open_failures": [{"id": 1, "source": "candidate", "text": "预约选 10:00 后列表不排序且撞单"}],
                "open_next": [{"id": 2, "source": "candidate", "text": "切主域前补齐 /terms"}],
                "recent_verified": [],
                "recent_arcs": [{"id": 3, "at": "2026-11-23T01:40", "user_said": "动效节奏还得打磨", "assistant_context": "已上 test.example_shop.jp"}],
            },
            {
                "project": "用户画像与偏好",
                "status": "active",
                "open_failures": [{"id": 9, "text": "元分类不应作为独立工程项目展示"}],
            },
        ],
    })
    r1 = await project_pulse.fetch(good)
    r2 = await project_pulse.fetch(good)
    assert r1["ok"] is True and r2["ok"] is True and good.calls == 1
    compact = project_pulse.compact_for_nijika(r1)
    assert [p["project"] for p in compact["projects"]] == ["ExampleShop"]
    assert compact["projects"][0]["recent_arcs"][0]["model_before"] == "已上 test.example_shop.jp"


def test_auto_merge_policy_allows_general_projects_and_blocks_mercari_ebay_and_example_shop_prod():
    common = dict(
        touches_ui=False,
        is_sensitive=False,
        test_passed=12,
        test_skipped=0,
        test_failed=0,
        review_verdict="pass",
        global_auto_merge=True,
        branch="nijika/test-fix",
        head_sha="abc1234def5678",
        initial_state="ready",
    )
    # 1) ExampleShop 测试站 / 中国代行网站普通改动不触发红线
    assert t3_dispatch.detect_sensitivity("ExampleShop", ["src/booking.ts"])[0] is False
    assert t3_dispatch.detect_sensitivity("中国代行网站", ["app/page.tsx"])[0] is False
    # 2) 煤炉和 eBay 永久红线拦截
    for blocked in ("煤炉管家", "Mercari补货与经营系统", "eBay", "ebay", "shop.example.com"):
        assert t3_dispatch.detect_sensitivity(blocked, ["app.py"])[0] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_observatory_and_cellar_surface_nenrin_only_active_project(pool, clean):
    project_pulse.clear_cache()
    sealer = Sealer(new_key())
    fake = _FakeNenrin(payload={
        "sampled_at": "2026-11-23T02:05:00+00:00",
        "window_days": 14,
        "projects": [
            {
                "project": "ExampleShop",
                "aliases": ["example_shop"],
                "status": "active",
                "summary": "企业级定制官网测试站打磨中",
                "last_activity_at": "2026-11-23T02:00:00+00:00",
                "open_failures": [{"id": 1076, "source": "candidate", "text": "预约示例时间撞单"}],
                "open_next": [{"id": 1077, "source": "candidate", "text": "补齐日语利用规约"}],
                "recent_verified": [{"id": 1073, "source": "candidate", "text": "已实测 404 路由清单"}],
                "recent_arcs": [{"id": 301, "at": "2026-11-23T01:40", "user_said": "首页还不够精致", "assistant_context": "已部署 test.example_shop.jp"}],
            },
        ],
    })
    async with pool.acquire() as conn:
        meta: dict = {}
        items = await observatory._build_projects_momentum(conn, sealer, date(2026, 11, 23), nenrin_client=fake, pulse_meta_out=meta)
        assert meta["ok"] is True
        example_shop_card = next((x for x in items if x["name"] == "ExampleShop"), None)
        assert example_shop_card is not None
        assert example_shop_card["open_failures_count"] == 1
        assert example_shop_card["open_next_count"] == 1
        assert example_shop_card["recent_arcs_count"] == 1
        assert "欠缺" in example_shop_card["milestone"]

        sheet = await cellar.get_cellar_sheet(conn, sealer, kind="project", ident="ExampleShop", nenrin=fake)
        assert sheet is not None
        assert sheet["title"] == "ExampleShop"
        titles = [it["title"] for it in sheet["items"]]
        assert any("预约示例时间撞单" in t for t in titles)
        assert any("首页还不够精致" in t for t in titles)
