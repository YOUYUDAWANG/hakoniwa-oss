from __future__ import annotations

from types import SimpleNamespace
import pytest

from hakoniwa import native_memory, nenrin, sense_distill, t3_workspace


class _FakeNenrin:
    def __init__(self, *, search_hits=None, context_pack=None, pool=None, fail_pool=False):
        self._search_hits = list(search_hits or [])
        self._context_pack = dict(context_pack or {})
        self._pool = list(pool or [])
        self._fail_pool = fail_pool

    async def facts(self, categories=None, project=None, limit=500):
        if self._fail_pool:
            raise nenrin.NenrinError("offline")
        return list(self._pool)

    async def call_tool(self, tool, /, **arguments):
        if tool == "search_facts":
            return {"facts": list(self._search_hits)}
        if tool == "context_for_task":
            return dict(self._context_pack)
        return {}

    async def decision_reference_pool(self, *, ttl_seconds: float = 300.0):
        return await self.facts(categories=["decision", "constraint"], limit=400)

    async def annotate_with_crossrefs(self, facts, *, inject_cross_project=True, max_injected=4, exclude_injected_projects=nenrin.DEFAULT_EXCLUDED_PROJECTS):
        try:
            pool = await self.decision_reference_pool()
            return nenrin.resolve_fact_crossrefs(
                facts,
                reference_pool=pool,
                inject_cross_project=inject_cross_project,
                max_injected=max_injected,
                exclude_injected_projects=exclude_injected_projects,
            )
        except Exception:
            return list(facts)


def test_cross_project_override_injects_newer_fact_and_demotes_superseded():
    """真案 1：箱庭 ref 被同日跨项目媒体库 ref 点名推翻，必须带出 ref 置前并给 ref 标红线。"""
    old_hit = {"id": 5257, "project": "箱庭", "category": "decision", "evidence_date": "2026-12-01", "text": "曲绘歌词提供两种展示模式"}
    normal = {"id": 5100, "project": "箱庭", "category": "decision", "evidence_date": "2026-11-28", "text": "首页留白不堆边框"}
    pool = [
        old_hit,
        {"id": 5314, "project": "媒体库", "category": "decision", "evidence_date": "2026-12-01", "text": "取代 ref：曲绘歌词改为四种模式、默认字幕"},
    ]
    res = nenrin.resolve_fact_crossrefs([old_hit, normal], reference_pool=pool, inject_cross_project=True)
    ids = [f["id"] for f in res]
    assert ids == [5314, 5100, 5257]
    assert res[0]["crossref_injected"] is True
    assert res[0]["overrides_ids"] == [5257]
    assert res[-1]["overridden_by"][0]["id"] == 5314
    assert "后写 ref" in res[-1]["crossref_note"]
    assert "媒体库" in res[-1]["crossref_note"]
    assert native_memory.extract_explicit_crossrefs is nenrin.extract_explicit_crossrefs


def test_narrower_scope_boundary_marks_and_reorders():
    """真案 2 & 3：更窄口径 ref 收窄 ref，同项目 ref 取消 ref，均置前并提示以较新窄边界为准。"""
    facts = [
        {"id": 3739, "project": "全局规范", "category": "decision", "evidence_date": "2026-11-21", "text": "测试过了就直接推送上线"},
        {"id": 5579, "project": "箱庭", "category": "decision", "evidence_date": "2026-12-02", "text": "计划每周自动切换听歌推荐风格"},
        {"id": 5605, "project": "箱庭", "category": "decision", "evidence_date": "2026-12-04", "text": "取消 ref，不再强制按周切换听歌风格"},
    ]
    pool = [
        *facts,
        {"id": 4266, "project": "全局规范", "category": "constraint", "evidence_date": "2026-11-23", "text": "收窄 ref：仅允许自有项目过测直推，Buyna 仅限测试站、年轮 main 除外"},
    ]
    res = nenrin.resolve_fact_crossrefs(facts, reference_pool=pool, inject_cross_project=True)
    assert [f["id"] for f in res] == [4266, 5605, 3739, 5579]
    assert res[0]["scope_narrowed"] is True
    assert "收窄边界" in res[2]["crossref_note"]
    assert "覆写点名" in res[3]["crossref_note"]
    # 不会把旧事实当作较新去反向覆写新事实
    rev = nenrin.resolve_fact_crossrefs(
        [{"id": 100, "project": "A", "evidence_date": "2026-11-01", "text": "取代 #200"},
         {"id": 200, "project": "A", "evidence_date": "2026-11-10", "text": "最终口径"}],
        inject_cross_project=False,
    )
    assert all("overridden_by" not in x for x in rev)


@pytest.mark.asyncio
async def test_live_recall_and_agent_capsule_wire_crossrefs_and_respect_privacy_boundary():
    old_5257 = {"id": 5257, "project": "箱庭", "category": "decision", "evidence_date": "2026-12-01", "text": "曲绘歌词两种模式"}
    new_5314 = {"id": 5314, "project": "媒体库", "category": "decision", "evidence_date": "2026-12-01", "text": "取代 ref，曲绘歌词改为四种默认字幕"}
    private_ref = {"id": 5999, "project": "用户画像与偏好", "category": "decision", "evidence_date": "2026-12-05", "text": "收窄 ref 个人敏感备注"}

    fake = _FakeNenrin(
        search_hits=[old_5257],
        context_pack={"decisions": [old_5257]},
        pool=[old_5257, new_5314, private_ref],
    )
    # 1. 虹夏实时 recall(domains=["nenrin"])：注入媒体库 ref，且默认绝不把「用户画像与偏好」ref 混入工作/搜索路径
    recalled = await sense_distill._more_nenrin(None, None, "曲绘歌词", on=None, nenrin=fake)  # type: ignore[arg-type]
    assert recalled[0]["ref"] == "nenrin:5314" and recalled[0].get("crossref_injected") is True
    assert all(r["ref"] != "nenrin:5999" and "个人敏感备注" not in r["excerpt"] for r in recalled)
    old_entry = next(r for r in recalled if r["ref"] == "nenrin:5257")
    assert "注意：后写 ref" in old_entry["excerpt"]
    assert old_entry["overridden_by"][0]["id"] == 5314

    # 2. Agent 项目胶囊：注入媒体库 ref，且严禁注入个人画像项目 ref
    st = SimpleNamespace(nenrin=fake, pool=None, sealer=None)
    capsule = await t3_workspace.build_project_capsule(st, "箱庭", "修改曲绘歌词")
    assert "ref" in capsule and "四种默认字幕" in capsule
    assert "ref" not in capsule and "个人敏感备注" not in capsule
    assert capsule.index("ref") < capsule.index("ref")

    # 3. 参照池离线时静默降级不抛异常
    offline = _FakeNenrin(search_hits=[old_5257], context_pack={"decisions": [old_5257]}, fail_pool=True)
    recalled_off = await sense_distill._more_nenrin(None, None, "曲绘歌词", on=None, nenrin=offline)  # type: ignore[arg-type]
    assert len(recalled_off) == 1 and recalled_off[0]["ref"] == "nenrin:5257"


def test_background_reference_and_legacy_extract_compat():
    """不误伤「讨论见 ref」等背景参照，并保持 native_memory.extract_explicit_crossrefs 原词表兼容。"""
    f_old = {"id": 5100, "project": "箱庭", "evidence_date": "2026-12-01", "text": "播放页顶部保持极简无边框"}
    f_bg = {"id": 5120, "project": "箱庭", "evidence_date": "2026-12-02", "text": "进度条改为细线（讨论见 ref）"}
    f_far = {"id": 5130, "project": "箱庭", "evidence_date": "2026-12-03", "text": "设置页按钮不再使用单字准。另外细节参考 ref。"}
    res = nenrin.resolve_fact_crossrefs([f_old, f_bg, f_far], inject_cross_project=False)
    assert all("overridden_by" not in x for x in res)

    # 同项目仅含「仅限」新词时，extract_explicit_crossrefs 不应改变旧行为
    legacy_out = native_memory.extract_explicit_crossrefs([
        f_old,
        {"id": 5140, "project": "箱庭", "evidence_date": "2026-12-04", "text": "仅限桌面端引用 ref"},
    ])
    assert legacy_out == []


@pytest.mark.asyncio
async def test_decision_pool_singleflight_and_negative_cache(settings):
    import asyncio
    cli = nenrin.NenrinClient(settings)
    calls = 0

    async def slow_facts(categories=None, project=None, limit=500):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return [
            {"id": 6001, "project": "箱庭", "category": "decision", "evidence_date": "2026-12-06", "text": "ok"},
            {"id": 6002, "project": "用户画像与偏好", "category": "decision", "evidence_date": "2026-12-06", "text": "private"},
        ]

    cli.facts = slow_facts  # type: ignore[method-assign]
    r1, r2, r3 = await asyncio.gather(
        cli.decision_reference_pool(),
        cli.decision_reference_pool(),
        cli.decision_reference_pool(),
    )
    assert calls == 1
    assert [x["id"] for x in r1] == [6001] and r1 == r2 == r3

    # 失败负缓存：短冷却内不再反复打上游
    cli._decision_pool_cache = None
    fail_calls = 0

    async def boom_facts(categories=None, project=None, limit=500):
        nonlocal fail_calls
        fail_calls += 1
        raise nenrin.NenrinError("boom")

    cli.facts = boom_facts  # type: ignore[method-assign]
    assert await cli.decision_reference_pool(fail_cooldown_seconds=10.0) == []
    assert await cli.decision_reference_pool(fail_cooldown_seconds=10.0) == []
    assert fail_calls == 1
    await cli.aclose()


def test_recall_witness_perspective_preserves_order_and_tags_sources():
    """RoleWorld #186 视角轻标尺：不改变条数与顺序，精准标注非当面亲历来源。"""
    hits = [
        {"domain": "journal", "excerpt": "日记里写的事"},
        {"domain": "nenrin", "excerpt": "年轮决定"},
        {"domain": "wechat", "excerpt": "微信聊天摘录"},
        {"domain": "music", "excerpt": "听歌记录"},
        {"domain": "portrait", "excerpt": "画像条目"},
    ]
    out = sense_distill.attach_recall_witness(hits)
    assert len(out) == 5
    assert [h["witness"] for h in out] == [
        "user_diary",
        "shared_archive",
        "external_record",
        "system_record",
        "user_profile",
    ]
    # 已有显式 witness 不被覆盖
    custom = [{"domain": "journal", "witness": "direct_with_user"}]
    assert sense_distill.attach_recall_witness(custom)[0]["witness"] == "direct_with_user"
