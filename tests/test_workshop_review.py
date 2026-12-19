"""工坊默认按风险分级审查策略 TDD 回归测试（2026-12-01 用户拍板）。

覆盖：
1. 按实际变更和影响面分级（不看标题/行数），无法确定不可按低风险放行，新增高风险证据单调升级；
2. 低风险（按钮文案/间距/不动业务状态）：测试通过 + 真页/客户端验收后不触发默认独立审查；缺测试或缺验收证据拦截；有明显疑点才加审；
3. 普通功能：触发一次独立审查，只把功能出错/明显回归判阻塞，小瑕疵记录不堵交付，修完只定向复核指定阻塞项（不重排全量审）；
4. 高风险（鉴权/数据迁移/重复执行/跨端状态同步/放行策略自身）：保留严格多轮审查且每轮验证目标可追溯，独立守住既有审批/上线红线；
5. 存量在审高风险单（含 ref 原定 Codex 终审与旧 watch）：无回填、无降级、不被新默认替换；
6. 覆盖真实入口：t3_workspace(op='start' + watch 回传)、t3_dispatch(交付/复查/放行)、card_actions(dev_merge)、self_evolve。
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hakoniwa import auth as auth_gate, card_actions, t3_dispatch, t3_workspace, workshop_review, workshop_state
from hakoniwa.seal import Sealer, new_key


class _FakeLoop:
    def __init__(self, routed: list[str] | None = None) -> None:
        self.events: list[tuple[str, str, dict[str, Any]]] = []
        self.routed = ["能力表 · 独立发布仓合并撤回清理"] if routed is None else routed

    async def event(self, *, id: str, type: str, subject: str, summary: str, detail: str) -> dict[str, Any]:
        payload = json.loads(detail)
        self.events.append((type, id, payload))
        return {"event": len(self.events), "routed": self.routed}


LOW_COPY_DIFF = """diff --git a/hakoniwa/static/space/desk-view.js b/hakoniwa/static/space/desk-view.js
--- a/hakoniwa/static/space/desk-view.js
+++ b/hakoniwa/static/space/desk-view.js
@@ -12,1 +12,1 @@
-  const saveBtn = el('button', { class: 'btn-primary' }, '确定');
+  const saveBtn = el('button', { class: 'btn-primary' }, '保存修改');
"""

LOW_CSS_DIFF = """diff --git a/hakoniwa/static/space/space.css b/hakoniwa/static/space/space.css
--- a/hakoniwa/static/space/space.css
+++ b/hakoniwa/static/space/space.css
@@ -40,2 +40,2 @@
 .btn-bar {
-  gap: 8px;
+  gap: 12px;
 }
"""

STATE_MUTATION_DIFF = """diff --git a/hakoniwa/static/space/desk-view.js b/hakoniwa/static/space/desk-view.js
--- a/hakoniwa/static/space/desk-view.js
+++ b/hakoniwa/static/space/desk-view.js
@@ -12,1 +12,1 @@
-  state.enabled = false;
+  state.enabled = true;
"""

MIGRATION_DIFF = """diff --git a/hakoniwa/migrations/999_isolated_test.sql b/hakoniwa/migrations/999_isolated_test.sql
--- /dev/null
+++ b/hakoniwa/migrations/999_isolated_test.sql
@@ -0,0 +1,2 @@
+ALTER TABLE dev_deliverables ADD COLUMN IF NOT EXISTS test_note TEXT DEFAULT '';
"""


def test_classify_by_actual_change_never_title_or_line_count():
    # 1) 纯按钮文案 / 纯 CSS 间距 -> low，不默认排独立审查
    c_copy = workshop_review.classify_change(
        project="箱庭",
        files_changed=["hakoniwa/static/space/desk-view.js"],
        diff=LOW_COPY_DIFF,
    )
    assert c_copy.tier == workshop_review.TIER_LOW
    assert c_copy.independent_review_required is False
    assert c_copy.min_review_rounds == 0
    assert c_copy.requires_page_verify is True

    c_css = workshop_review.classify_change(
        project="箱庭",
        files_changed=["hakoniwa/static/space/space.css"],
        diff=LOW_CSS_DIFF,
    )
    assert c_css.tier == workshop_review.TIER_LOW
    assert c_css.independent_review_required is False

    # 2) 低风险有明显疑点 -> 升级要求独立审查
    c_doubt = workshop_review.classify_change(
        project="箱庭",
        files_changed=["hakoniwa/static/space/desk-view.js"],
        diff=LOW_COPY_DIFF,
        has_obvious_doubt=True,
    )
    assert c_doubt.independent_review_required is True
    assert c_doubt.min_review_rounds >= 1

    # 3) 不看标题、不看行数：1 行业务状态改动或后端 Python 绝不可判 low
    c_state = workshop_review.classify_change(
        project="箱庭",
        files_changed=["hakoniwa/static/space/desk-view.js"],
        diff=STATE_MUTATION_DIFF,
    )
    assert c_state.tier == workshop_review.TIER_NORMAL
    assert c_state.independent_review_required is True

    c_backend = workshop_review.classify_change(
        project="箱庭",
        files_changed=["hakoniwa/music.py"],
        diff="-x = 1\n+x = 2\n",
    )
    assert c_backend.tier == workshop_review.TIER_NORMAL
    assert c_backend.independent_review_required is True

    # 4) 无法确定（缺 diff 或缺 files_changed）绝不可按低风险放行
    c_no_diff = workshop_review.classify_change(
        project="箱庭",
        files_changed=["hakoniwa/static/space/desk-view.js"],
        diff="",
    )
    assert c_no_diff.tier == workshop_review.TIER_NORMAL
    assert c_no_diff.independent_review_required is True

    c_empty = workshop_review.classify_change(project="箱庭", files_changed=[], diff="")
    assert c_empty.tier == workshop_review.TIER_NORMAL
    assert c_empty.independent_review_required is True

    # 5) 高风险四类 + 放行策略自身：auth / migration / repeatable / cross-end sync / gate self
    for files, diff_s, expected_reason in (
        (["hakoniwa/auth.py"], "+def check(): pass\n", "auth"),
        (["hakoniwa/migrations/999_test.sql"], MIGRATION_DIFF, "migration"),
        (["hakoniwa/backfill.py"], "+# replay batch retry\n", "repeatable"),
        (["hakoniwa/t3_native.py"], "+# sync_once cross device\n", "cross_end_sync"),
        (["hakoniwa/workshop_review.py"], "+# policy change\n", "review_gate"),
        (["hakoniwa/t3_dispatch.py"], "+# release gate\n", "review_gate"),
    ):
        ch = workshop_review.classify_change(project="箱庭", files_changed=files, diff=diff_s)
        assert ch.tier == workshop_review.TIER_HIGH, f"{files} should be high, got {ch}"
        assert ch.independent_review_required is True
        assert ch.min_review_rounds >= 2
        assert expected_reason in ch.triggers

    # 6) 单调升级：已有 high 不可因后续小改动静默降回 low
    c_sticky = workshop_review.classify_change(
        project="箱庭",
        files_changed=["hakoniwa/static/space/space.css"],
        diff=LOW_CSS_DIFF,
        previous_tier=workshop_review.TIER_HIGH,
    )
    assert c_sticky.tier == workshop_review.TIER_HIGH


@pytest.mark.asyncio(loop_scope="session")
async def test_isolated_e2e_low_risk_button_copy_and_missing_evidence_blocks(pool, clean):
    lp = _FakeLoop()
    async with pool.acquire() as c:
        # 1) 缺少真页/客户端验收证据 -> 禁止放行，不触发自动合并
        d_no_page = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "tdd-low-no-page",
                "project": "箱庭",
                "title": "调整保存按钮文案",
                "summary": "按钮文案从确定改为保存修改",
                "branch": "nijika/tdd-low-no-page",
                "head_sha": "a" * 40,
                "files_changed": ["hakoniwa/static/space/desk-view.js"],
                "diff": LOW_COPY_DIFF,
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
                "page_verified": False,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_no_page["risk_tier"] == "low"
        assert d_no_page["state"] == "ready_unreviewed"
        assert len(lp.events) == 0
        row_np = await c.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", d_no_page["id"])
        block_np = await t3_dispatch.direct_merge_block_reason(c, row_np)
        assert block_np and ("页面" in block_np or "验收" in block_np)

        # 2) 缺少测试证据（test_passed=0）即使给了真页确认 -> 禁止放行
        d_no_test = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "tdd-low-no-test",
                "project": "箱庭",
                "title": "调整保存按钮文案",
                "summary": "按钮文案改为保存修改",
                "branch": "nijika/tdd-low-no-test",
                "head_sha": "b" * 40,
                "files_changed": ["hakoniwa/static/space/desk-view.js"],
                "diff": LOW_COPY_DIFF,
                "test_passed": 0,
                "test_skipped": 0,
                "test_failed": 0,
                "page_verified": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_no_test["state"] == "ready_unreviewed"
        assert len(lp.events) == 0

        # 3) 低风险有明显疑点 -> 要求补独立审查，不自动放行
        d_doubt = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "tdd-low-doubt",
                "project": "箱庭",
                "title": "调整保存按钮文案",
                "summary": "文案改动但有明显疑点",
                "branch": "nijika/tdd-low-doubt",
                "head_sha": "c" * 40,
                "files_changed": ["hakoniwa/static/space/desk-view.js"],
                "diff": LOW_COPY_DIFF,
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
                "page_verified": True,
                "has_obvious_doubt": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_doubt["state"] == "ready_unreviewed"
        assert d_doubt["review_policy"]["independent_review_required"] is True
        assert len(lp.events) == 0

        # 4) 低风险按钮文案通过相关测试且实际页面确认、无明显疑点 -> 不触发默认独立审，直接进入 merging
        d_ok = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "tdd-low-pass",
                "project": "箱庭",
                "title": "调整保存按钮文案",
                "summary": "按钮文案改为保存修改，已打开页面核对",
                "branch": "nijika/tdd-low-pass",
                "head_sha": "d" * 40,
                "files_changed": ["hakoniwa/static/space/desk-view.js"],
                "diff": LOW_COPY_DIFF,
                "test_passed": 6,
                "test_skipped": 0,
                "test_failed": 0,
                "page_verified": True,
                "page_verify_note": "桌面 1280x800 与手机 390x844 打开台面确认按钮文案无换行截断",
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_ok["risk_tier"] == "low"
        assert d_ok["review_policy"]["independent_review_required"] is False
        assert d_ok["state"] == "merging"
        assert len(lp.events) == 1 and lp.events[-1][0] == "butler.dev.merge"


@pytest.mark.asyncio(loop_scope="session")
async def test_isolated_e2e_normal_feature_blocking_nonblocking_and_targeted_recheck(pool, clean):
    lp = _FakeLoop()
    async with pool.acquire() as c:
        # 1) 普通功能未独立审查 -> 拦截在 ready_unreviewed，不可自动合入
        d = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "tdd-norm-1",
                "project": "箱庭",
                "title": "支持歌曲收藏筛选",
                "summary": "新增收藏筛选逻辑",
                "branch": "nijika/tdd-norm-1",
                "head_sha": "1" * 40,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/music.py"],
                "diff": "diff --git a/hakoniwa/music.py b/hakoniwa/music.py\n@@ -1,1 +1,2 @@\n+def filter_fav(items): return [x for x in items if x.get('fav')]\n",
                "test_passed": 10,
                "test_skipped": 0,
                "test_failed": 0,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d["risk_tier"] == "normal"
        assert d["state"] == "ready_unreviewed"
        assert d["review_policy"]["independent_review_required"] is True
        assert len(lp.events) == 0

        # 2) 同手自审不能算独立审查
        with pytest.raises(t3_dispatch.DeliverableError):
            await t3_dispatch.record_deliverable_review(
                c,
                d["id"],
                reviewer_hand="antigravity_blue",
                verdict="pass",
                head_sha="1" * 40,
                actor="reviewer:self",
            )

        # 3) 独立审查发现 1 个明显回归阻塞项 + 1 个小瑕疵非阻塞意见 -> 拦在 needs_fix，非阻塞意见记账留存
        d_blk = await t3_dispatch.record_deliverable_review(
            c,
            d["id"],
            reviewer_hand="codex",
            verdict="block",
            head_sha="1" * 40,
            blocking_issues=[
                {"id": "B1", "kind": "obvious_regression", "summary": "空列表时触发 KeyError 导致切歌页崩溃"},
            ],
            non_blocking_notes=[
                {"id": "N1", "summary": "辅助函数命名可再清晰一点"},
            ],
            actor="reviewer:codex",
        )
        assert d_blk["state"] == "needs_fix"
        rp = d_blk["review_policy"]
        assert [b["id"] for b in rp["open_blocking_issues"]] == ["B1"]
        assert len(rp["non_blocking_notes"]) == 1 and rp["non_blocking_notes"][0]["id"] == "N1"
        row_blk = await c.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", d["id"])
        assert await t3_dispatch.direct_merge_block_reason(c, row_blk) is not None

        # 4) 编码手修完 B1 提交新 head_sha -> 进入 targeted_recheck（只复核 B1，不重排全量审），未复核前仍拦截
        d_fixed = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "tdd-norm-1",
                "project": "箱庭",
                "title": "支持歌曲收藏筛选",
                "summary": "已修复空列表 KeyError",
                "branch": "nijika/tdd-norm-1",
                "head_sha": "2" * 40,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/music.py"],
                "diff": "diff --git a/hakoniwa/music.py b/hakoniwa/music.py\n@@ -1,1 +1,2 @@\n+def filter_fav(items): return [x for x in (items or []) if x.get('fav')]\n",
                "test_passed": 12,
                "test_skipped": 0,
                "test_failed": 0,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_fixed["state"] == "ready_unreviewed"
        assert d_fixed["review_policy"]["review_stage"] == "targeted_recheck"
        assert d_fixed["review_policy"]["full_rereview_required"] is False
        assert d_fixed["review_policy"]["recheck_targets"] == ["B1"]
        assert len(lp.events) == 0

        # 5) 定向复核指定阻塞项 B1 通过 -> 不重排全量审，小瑕疵 N1 保留不堵交付，允许合并
        d_pass = await t3_dispatch.record_deliverable_review(
            c,
            d["id"],
            reviewer_hand="codex",
            verdict="pass",
            scope="targeted_recheck",
            verified_blocker_ids=["B1"],
            head_sha="2" * 40,
            actor="reviewer:codex",
        )
        assert d_pass["state"] == "ready"
        assert d_pass["review_policy"]["open_blocking_issues"] == []
        assert d_pass["review_policy"]["full_rereview_required"] is False
        assert len(d_pass["review_policy"]["non_blocking_notes"]) == 1
        row_ok = await c.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", d["id"])
        assert await t3_dispatch.direct_merge_block_reason(c, row_ok) is None

        # 6) 普通功能首轮审查只有小瑕疵（无阻塞项） -> 记录小瑕疵但不堵交付，直接放行
        d2 = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "tdd-norm-minor-only",
                "project": "箱庭",
                "title": "补充列表排序选项",
                "summary": "增加按时间倒序",
                "branch": "nijika/tdd-norm-minor",
                "head_sha": "3" * 40,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/music.py"],
                "diff": "diff --git a/hakoniwa/music.py b/hakoniwa/music.py\n@@ -1,1 +1,2 @@\n+def sort_items(items): return sorted(items, reverse=True)\n",
                "test_passed": 8,
                "test_skipped": 0,
                "test_failed": 0,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d2["state"] == "ready_unreviewed"
        d2_pass = await t3_dispatch.record_deliverable_review(
            c,
            d2["id"],
            reviewer_hand="codex",
            verdict="pass_with_notes",
            head_sha="3" * 40,
            non_blocking_notes=[{"id": "N2", "summary": "可以顺手补一行 docstring"}],
            actor="reviewer:codex",
        )
        assert d2_pass["state"] == "ready"
        assert len(d2_pass["review_policy"]["non_blocking_notes"]) == 1
        row_d2 = await c.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", d2["id"])
        assert await t3_dispatch.direct_merge_block_reason(c, row_d2) is None


@pytest.mark.asyncio(loop_scope="session")
async def test_isolated_e2e_high_risk_multi_round_redlines_and_escalation(pool, clean):
    lp = _FakeLoop()
    async with pool.acquire() as c:
        # 1) 隔离模拟高风险（迁移 + 跨端同步 + 重复执行）
        d_hi = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "tdd-high-multi",
                "project": "箱庭",
                "title": "同步队列幂等迁移",
                "summary": "迁移字段并调整跨端重试同步",
                "branch": "nijika/tdd-high-multi",
                "head_sha": "4" * 40,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/migrations/999_isolated_test.sql", "hakoniwa/t3_native.py"],
                "diff": MIGRATION_DIFF + "\n+# sync_once idempotent retry\n",
                "test_passed": 15,
                "test_skipped": 0,
                "test_failed": 0,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_hi["risk_tier"] == "high"
        assert d_hi["state"] == "ready_unreviewed"
        assert d_hi["review_policy"]["min_review_rounds"] >= 2
        assert len(lp.events) == 0

        # 高风险轮次缺少明确验证目标 -> 拒绝记账
        with pytest.raises(t3_dispatch.DeliverableError):
            await t3_dispatch.record_deliverable_review(
                c,
                d_hi["id"],
                reviewer_hand="codex",
                verdict="pass",
                objective="",
                head_sha="4" * 40,
                actor="reviewer:codex",
            )

        # 第 1 轮带明确验证目标通过 -> 仅 1 轮仍不够高风险多轮门禁
        r1 = await t3_dispatch.record_deliverable_review(
            c,
            d_hi["id"],
            reviewer_hand="codex",
            verdict="pass",
            objective="核对数据迁移兼容性与重复执行幂等边界",
            head_sha="4" * 40,
            actor="reviewer:codex",
        )
        assert r1["state"] == "ready_unreviewed"
        assert r1["review_policy"]["completed_rounds"] == 1
        row_r1 = await c.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", d_hi["id"])
        assert await t3_dispatch.direct_merge_block_reason(c, row_r1) is not None

        # 第 2 轮带明确验证目标通过 -> 多轮目标完整可追溯，门禁放行
        r2 = await t3_dispatch.record_deliverable_review(
            c,
            d_hi["id"],
            reviewer_hand="claude",
            verdict="pass",
            scope="final",
            objective="终审跨端状态同步一致性与故障回滚路径",
            head_sha="4" * 40,
            actor="reviewer:claude",
        )
        assert r2["state"] == "ready"
        assert r2["review_policy"]["completed_rounds"] == 2
        assert [rd["objective"] for rd in r2["review_policy"]["rounds"]] == [
            "核对数据迁移兼容性与重复执行幂等边界",
            "终审跨端状态同步一致性与故障回滚路径",
        ]
        row_r2 = await c.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", d_hi["id"])
        assert await t3_dispatch.direct_merge_block_reason(c, row_r2) is None

        # 2) 既有生产/鉴权审批红线独立生效：即使多轮审查都过，煤炉/auth.py 仍须本人审批，绝不自动合入
        d_red = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "tdd-high-redline",
                "project": "煤炉管家",
                "title": "调整订单重试",
                "summary": "隔离模拟煤炉单",
                "branch": "nijika/tdd-redline",
                "head_sha": "5" * 40,
                "coder_hand": "agy",
                "files_changed": ["pricing.py"],
                "diff": "+# retry order\n",
                "test_passed": 8,
                "test_skipped": 0,
                "test_failed": 0,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_red["is_sensitive"] is True and d_red["risk_tier"] == "high"
        await t3_dispatch.record_deliverable_review(
            c, d_red["id"], reviewer_hand="codex", verdict="pass",
            objective="核对定价逻辑", head_sha="5" * 40, actor="reviewer:codex",
        )
        await t3_dispatch.record_deliverable_review(
            c, d_red["id"], reviewer_hand="claude", verdict="pass", scope="final",
            objective="终审生产红线", head_sha="5" * 40, actor="reviewer:claude",
        )
        row_red = await c.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", d_red["id"])
        block_red = await t3_dispatch.direct_merge_block_reason(c, row_red)
        assert block_red is not None and ("煤炉" in block_red or "确认" in block_red)

        # 3) 后续变更发现高风险证据 -> 从 low 自动升级为 high 并撤销低风险放行
        d_esc = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "tdd-escalate-1",
                "project": "箱庭",
                "title": "调整按钮文案",
                "summary": "首版纯文案",
                "branch": "nijika/tdd-esc-1",
                "head_sha": "6" * 40,
                "files_changed": ["hakoniwa/static/space/desk-view.js"],
                "diff": LOW_COPY_DIFF,
                "test_passed": 4,
                "test_skipped": 0,
                "test_failed": 0,
                "page_verified": True,
                "skip_auto_merge": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_esc["risk_tier"] == "low" and d_esc["state"] == "ready"
        d_esc2 = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "tdd-escalate-1",
                "project": "箱庭",
                "title": "调整按钮文案",
                "summary": "第二版顺手加了数据库迁移",
                "branch": "nijika/tdd-esc-1",
                "head_sha": "7" * 40,
                "files_changed": ["hakoniwa/static/space/desk-view.js", "hakoniwa/migrations/998_esc.sql"],
                "diff": LOW_COPY_DIFF + "\n" + MIGRATION_DIFF,
                "test_passed": 6,
                "test_skipped": 0,
                "test_failed": 0,
                "page_verified": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_esc2["risk_tier"] == "high"
        assert d_esc2["state"] == "ready_unreviewed"
        assert d_esc2["review_policy"]["escalated_from"] == "low"
        assert len(lp.events) == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_existing_in_review_high_risk_and_5274_codex_final_review_preserved(pool, clean, settings, monkeypatch):
    sealer = Sealer(settings.seal_key.get_secret_value())
    lp = _FakeLoop()
    async with pool.acquire() as c:
        # 1) 隔离模拟已在审高风险交付单（如 ref 锁定原定 Codex 终审）：绝不被新默认降级或替换
        legacy_meta = {
            "_meta": True,
            "legacy_review_locked": True,
            "preserve_existing_review": True,
            "required_final_reviewer": "codex",
            "review_origin_ref": "nenrin:ref",
        }
        legacy_id = await c.fetchval(
            """INSERT INTO dev_deliverables(
                   event_id, project, title, summary, branch, head_sha,
                   files_changed, test_passed, test_skipped, test_failed,
                   coder_hand, state, is_sensitive, raw_evidence
               ) VALUES (
                   'isolated-legacy-5274', '箱庭', '打通 T3 Code 与虹夏的协作（隔离模拟）',
                   '保留原定 Codex 终审', 'feat/t3-collab-sim', $1,
                   $2::jsonb, 76, 0, 0,
                   'agy', 'ready_unreviewed', FALSE, $3::jsonb
               ) RETURNING id""",
            "8" * 40,
            ["hakoniwa/static/space/space.css"],
            [legacy_meta],
        )
        # 即使拿别的复查手过一轮，也不能绕过原定 Codex 终审
        await t3_dispatch.record_deliverable_review(
            c,
            legacy_id,
            reviewer_hand="claude",
            verdict="pass",
            objective="非 Codex 常规复查",
            head_sha="8" * 40,
            actor="reviewer:claude",
        )
        row_leg = await c.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", legacy_id)
        block_leg = await t3_dispatch.direct_merge_block_reason(c, row_leg)
        assert block_leg is not None and "codex" in block_leg.lower()
        fmt_leg = t3_dispatch.format_deliverable(row_leg)
        assert fmt_leg["review_policy"]["preserve_existing_review"] is True
        assert fmt_leg["review_policy"]["required_final_reviewer"] == "codex"

        # 2) 隔离模拟已在审 T3 watch（无 review_policy，对应 ref）：续盯不回填，完结回传不套用新低风险快道
        legacy_watch_key = "71660d1b-4708-4b80-9c26-619447e7eb38:08434436-1952-44d2-888e-cde165adce7f"
        legacy_watches = {
            legacy_watch_key: {
                "env_id": "71660d1b-4708-4b80-9c26-619447e7eb38",
                "env_label": "🐝",
                "thread_id": "08434436-1952-44d2-888e-cde165adce7f",
                "project": "箱庭",
                "title": "打通 T3 Code 与虹夏的协作",
                "tell_thread": 64,
                "origin": "chat",
                "created_at": "2026-12-01T10:05:54+00:00",
                "updated_at": "2026-12-01T14:17:27+00:00",
                "round": 1,
                "last_status": "completed",
                "last_summary": "已发起 Codex 终审放行复核",
                "notified_sig": "completed:2026-12-01T14:17:02",
            }
        }
        await c.execute(
            "INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'test') ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value",
            workshop_state.NIJIKA_WATCHES_KEY,
            json.dumps(legacy_watches, ensure_ascii=False),
        )

    st = SimpleNamespace(pool=pool, sealer=sealer, loop=lp)
    # 续盯已有旧单绝不回填 review_policy
    await workshop_state.register_nijika_watch(
        st,
        env_id="71660d1b-4708-4b80-9c26-619447e7eb38",
        env_label="🐝",
        thread_id="08434436-1952-44d2-888e-cde165adce7f",
        project="箱庭",
        title="打通 T3 Code 与虹夏的协作",
        keep_notified_sig=True,
    )
    async with pool.acquire() as c:
        after_watches = json.loads(await c.fetchval("SELECT value FROM settings WHERE key=$1", workshop_state.NIJIKA_WATCHES_KEY))
    assert "review_policy" not in after_watches[legacy_watch_key]

    # 3) 新 watch 写入 review_policy 时绝不影响存量旧 watch
    fake_ep = SimpleNamespace(env_id="kettu-studio", label="Mac Studio · Kettu")
    review_block = workshop_review.build_task_review_policy_block()
    assert "按风险分级审查" in review_block and "低风险" in review_block and "高风险" in review_block
    new_rp = workshop_review.new_watch_review_policy(project="箱庭", initial_prompt="把台面保存按钮文案从确定改为保存修改")
    assert new_rp["version"] == workshop_review.POLICY_VERSION
    await workshop_state.register_nijika_watch(
        st,
        env_id=fake_ep.env_id,
        env_label=fake_ep.label,
        thread_id="new-thr-001",
        project="箱庭",
        title="调整保存按钮文案",
        review_policy=new_rp,
    )

    async with pool.acquire() as c:
        watches_now = json.loads(await c.fetchval("SELECT value FROM settings WHERE key=$1", workshop_state.NIJIKA_WATCHES_KEY))
    # 旧 watch 依然原封不动，新 watch 带有 review_policy
    assert "review_policy" not in watches_now[legacy_watch_key]
    new_key_w = "kettu-studio:new-thr-001"
    assert watches_now[new_key_w]["review_policy"]["version"] == workshop_review.POLICY_VERSION

    # 4) 完结唤醒分流：旧 watch 保留原口径；新 watch 按实际 diff 判级并给出对应审查要求
    enqueued: list[dict[str, Any]] = []

    async def _fake_enqueue(conn, _sealer, **kwargs):
        enqueued.append(kwargs)
        return len(enqueued)

    monkeypatch.setattr(t3_workspace.nijika_bridge, "enqueue_task", _fake_enqueue)
    monkeypatch.setattr(t3_workspace.nijika_bridge, "notify_inbox_wakeup", lambda: None)

    await t3_workspace._wake_nijika_for_t3_watch(
        st,
        env_id="71660d1b-4708-4b80-9c26-619447e7eb38",
        env_label="🐝",
        thread_id="08434436-1952-44d2-888e-cde165adce7f",
        project="箱庭",
        title="打通 T3 Code 与虹夏的协作",
        status="completed",
        summary="已完成",
        watch=watches_now[legacy_watch_key],
        sig="completed:2026-12-01T15:00:00",
        detail_excerpt="已提交等待 Codex 终审",
        changed_files=["hakoniwa/t3_workspace.py"],
    )
    assert "不默认排独立审查" not in enqueued[-1]["prompt"]

    await t3_workspace._wake_nijika_for_t3_watch(
        st,
        env_id=fake_ep.env_id,
        env_label=fake_ep.label,
        thread_id="new-thr-001",
        project="箱庭",
        title="调整保存按钮文案",
        status="completed",
        summary="已完成",
        watch=watches_now[new_key_w],
        sig="completed:2026-12-01T15:05:00",
        detail_excerpt="已修改按钮文案，pytest 6 passed 0 failed，已在浏览器打开台面确认按钮文案显示正常。",
        changed_files=["hakoniwa/static/space/desk-view.js"],
        diff_text=LOW_COPY_DIFF,
    )
    assert "低风险" in enqueued[-1]["prompt"]
    assert "不默认排独立审查" in enqueued[-1]["prompt"]

    # 5) 同一新单后续轮次出现跨端同步/迁移高风险改动 -> 自动从低风险升级为高风险
    watches_after_low = dict(watches_now)
    _, upgraded_rp = workshop_review.build_watch_completion_guidance(
        project="箱庭",
        watch={**watches_after_low[new_key_w], "review_policy": {**watches_after_low[new_key_w]["review_policy"], "tier": "low"}},
        changed_files=["hakoniwa/static/space/desk-view.js", "hakoniwa/t3_native.py"],
        diff_text=LOW_COPY_DIFF + "\n+# sync_once cross_device\n",
        detail_excerpt="顺手修改了跨端同步逻辑",
    )
    assert upgraded_rp is not None
    assert upgraded_rp["tier"] == "high"
    assert upgraded_rp["escalated_from"] == "low"


@pytest.mark.asyncio(loop_scope="session")
async def test_non_owner_merge_cannot_bypass_gate_and_review_result_mcp_and_self_evolve(pool, clean):
    import importlib.util

    lp = _FakeLoop()
    async with pool.acquire() as c:
        d = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "tdd-non-owner-guard",
                "project": "箱庭",
                "title": "普通功能未审拦截",
                "branch": "nijika/tdd-non-owner",
                "head_sha": "9" * 40,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/music.py"],
                "diff": "+def helper(): return 1\n",
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        # 非本人（如 key:nijika / butler）不能绕过审查门禁直接调 merge_deliverable
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.merge_deliverable(c, d["id"], actor="key:nijika", loop_client=lp)

        # 通过 MCP dispatch_deliverable_action(action='review') 记账独立审查后即可正常放行（使用真实线上虹夏密钥名 + scope 授权）
        reviewed = await t3_dispatch.dispatch_deliverable_action(
            c,
            action="review",
            item_id=d["id"],
            actor="key:nijika-home-brain",
            trusted_coordinator=True,
            to="codex",
            outcome="pass_with_notes",
            verify_spec={
                "reviewer_hand": "codex",
                "verdict": "pass_with_notes",
                "head_sha": "9" * 40,
                "non_blocking_notes": [{"id": "N9", "summary": "日志措辞可微调"}],
            },
        )
        assert reviewed["state"] == "ready"
        merged = await t3_dispatch.merge_deliverable(c, d["id"], actor="key:nijika", loop_client=lp)
        assert merged["state"] == "merging"

        # 通过 handle_dev_report_payload(kind='review_result') 也能提交复查结果
        d_cli = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "tdd-cli-review-res",
                "project": "箱庭",
                "title": "CLI 复查回执入口",
                "branch": "nijika/tdd-cli-rev",
                "head_sha": "e" * 40,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/music.py"],
                "diff": "+def helper2(): return 2\n",
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_cli["state"] == "ready_unreviewed"
        # 同一未绑定写身份（cli:dev-report）不能先交开发报告再冒充异构复查手登记通过
        with pytest.raises(t3_dispatch.DeliverableError):
            await t3_dispatch.handle_dev_report_payload(
                c,
                {
                    "kind": "review_result",
                    "deliverable_id": d_cli["id"],
                    "reviewer_hand": "codex",
                    "verdict": "pass",
                    "head_sha": "e" * 40,
                    "note": "未绑定写身份自审",
                },
                actor="cli:dev-report",
                loop_client=lp,
            )
        d_cli_rev = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "review_result",
                "deliverable_id": d_cli["id"],
                "reviewer_hand": "codex",
                "verdict": "pass",
                "head_sha": "e" * 40,
                "note": "逻辑正常无回归",
            },
            actor="cli:review-report",
            trusted_coordinator=True,
            loop_client=lp,
        )
        assert d_cli_rev["state"] == "ready"

    # self_evolve 按实际变更判高，不被模型自报低风险骗过
    se_path = Path(__file__).resolve().parents[1] / "deploy" / "hands" / "self_evolve.py"
    spec = importlib.util.spec_from_file_location("self_evolve_check_mod", se_path)
    assert spec and spec.loader
    se_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(se_mod)
    tier_hi, reasons_hi = se_mod.classify_actual_risk("箱庭", ["hakoniwa/migrations/997_sim.sql"], MIGRATION_DIFF)
    assert tier_hi == "high" and reasons_hi
    tier_gate, _ = se_mod.classify_actual_risk("箱庭", ["hakoniwa/workshop_review.py"], "+# gate edit\n")
    assert tier_gate == "high"
    tier_low, _ = se_mod.classify_actual_risk("箱庭", ["hakoniwa/static/space/space.css"], LOW_CSS_DIFF)
    assert tier_low == "low"


@pytest.mark.asyncio(loop_scope="session")
async def test_round1_high_risk_audit_fixes_all_10_bypass_vectors(pool, clean, settings, monkeypatch):
    """覆盖高风险第 1 轮独立审查（gpt-6-2-astra-medium）指出的全部 10 项绕过/回归漏洞。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    lp = _FakeLoop()

    # R1-6 & R1-7: 截断 diff / 路由与事件字符串 / 多行 CSS 隐藏规则 / 样式混改守门测试均不可按低风险放行
    c_trunc = workshop_review.classify_change(
        project="箱庭", files_changed=["hakoniwa/static/space/desk-view.js"], diff=LOW_COPY_DIFF, diff_truncated=True,
    )
    assert c_trunc.tier == "high" and "truncated_diff" in c_trunc.triggers

    route_diff = (
        "diff --git a/hakoniwa/static/space/desk-view.js b/hakoniwa/static/space/desk-view.js\n"
        "@@ -1,1 +1,1 @@\n-  link.href = '#/space/old';\n+  link.href = '#/space/new';\n"
    )
    assert workshop_review.classify_change(
        project="箱庭", files_changed=["hakoniwa/static/space/desk-view.js"], diff=route_diff,
    ).tier == "normal"

    multiline_css_hide = (
        "diff --git a/hakoniwa/static/space/space.css b/hakoniwa/static/space/space.css\n"
        "@@ -1,3 +1,4 @@\n .approve-btn {\n+  display: none;\n   gap: 8px;\n }\n"
    )
    assert workshop_review.classify_change(
        project="箱庭", files_changed=["hakoniwa/static/space/space.css"], diff=multiline_css_hide,
    ).tier == "normal"

    # CSS + 守门测试混改 -> high（review_gate）；CSS + 普通测试混改 -> normal
    assert workshop_review.classify_change(
        project="箱庭",
        files_changed=["hakoniwa/static/space/space.css", "tests/test_backend_standard.py"],
        diff=LOW_CSS_DIFF + "\ndiff --git a/tests/test_backend_standard.py b/tests/test_backend_standard.py\n@@ -1,1 +1,1 @@\n-a=1\n+a=2\n",
    ).tier == "high"
    assert workshop_review.classify_change(
        project="箱庭",
        files_changed=["hakoniwa/static/space/space.css", "tests/test_desk_pack.py"],
        diff=LOW_CSS_DIFF + "\ndiff --git a/tests/test_desk_pack.py b/tests/test_desk_pack.py\n@@ -1,1 +1,1 @@\n-a=1\n+a=2\n",
    ).tier == "normal"

    async with pool.acquire() as c:
        # R1-3: 开发报告自填 reviewer_hand/review_verdict 绝不能自证独立审查通过
        d_spoof = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r1-spoof-1",
                "project": "箱庭",
                "title": "普通功能自填复查测试",
                "branch": "nijika/r1-spoof-1",
                "head_sha": "aa" * 20,
                "coder_hand": "agy",
                "reviewer_hand": "codex",
                "review_verdict": "pass",
                "review_note": "自填通过",
                "files_changed": ["hakoniwa/music.py"],
                "diff": "+def x(): return 1\n",
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_spoof["state"] == "ready_unreviewed"
        assert d_spoof["review_policy"]["completed_rounds"] == 0
        # 未知复查手或 actor 身份与 reviewer_hand 矛盾 -> 拒绝
        with pytest.raises(t3_dispatch.DeliverableError):
            await t3_dispatch.record_deliverable_review(
                c, d_spoof["id"], reviewer_hand="unknown", verdict="pass", head_sha="aa" * 20, actor="reviewer:unknown",
            )
        with pytest.raises(t3_dispatch.DeliverableError):
            await t3_dispatch.record_deliverable_review(
                c, d_spoof["id"], reviewer_hand="codex", verdict="pass", head_sha="aa" * 20, actor="reviewer:agy",
            )

        # R1-2: 本人审批不能替代技术门禁（未过审/缺验收/测试失败的单 owner 也不能合并）
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.merge_deliverable(c, d_spoof["id"], actor="owner", loop_client=lp)
        env = card_actions.Env(sealer=sealer, nenrin=None, loop=lp, today=date(2026, 12, 1))
        with pytest.raises(card_actions.ActionError):
            await card_actions.check(c, env, {"type": "dev_merge", "deliverable_id": d_spoof["id"]}, direct=False)

        # R1-4: 高风险同通过回执重放不双计轮 + 跨旧 SHA 不拼轮 + 指定终审须为终审轮
        d_hi = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r1-high-replay",
                "project": "箱庭",
                "title": "高风险回执重放与绑定 SHA 测试",
                "branch": "nijika/r1-high-replay",
                "head_sha": "bb" * 20,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/migrations/996_replay.sql"],
                "diff": MIGRATION_DIFF,
                "test_passed": 9,
                "test_skipped": 0,
                "test_failed": 0,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        r_once = await t3_dispatch.record_deliverable_review(
            c, d_hi["id"], reviewer_hand="codex", verdict="pass",
            objective="核对迁移幂等性", review_id="rev-r1-001", head_sha="bb" * 20, actor="reviewer:codex",
        )
        assert r_once["review_policy"]["completed_rounds"] == 1 and r_once["state"] == "ready_unreviewed"
        # 同 review_id 重放 + 不同 review_id 但同目标重放 -> 仍只有 1 轮，不能凑足 2 轮！
        r_dup1 = await t3_dispatch.record_deliverable_review(
            c, d_hi["id"], reviewer_hand="codex", verdict="pass",
            objective="核对迁移幂等性", review_id="rev-r1-001", head_sha="bb" * 20, actor="reviewer:codex",
        )
        r_dup2 = await t3_dispatch.record_deliverable_review(
            c, d_hi["id"], reviewer_hand="claude", verdict="pass",
            objective="核对迁移幂等性", review_id="rev-r1-002", head_sha="bb" * 20, actor="reviewer:claude",
        )
        assert r_dup1["review_policy"]["completed_rounds"] == 1
        assert r_dup2["review_policy"]["completed_rounds"] == 1 and r_dup2["state"] == "ready_unreviewed"
        # 提交新 SHA 后，旧 SHA 的第 1 轮不计入新 SHA，须在新 SHA 完成 2 轮不同目标
        await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r1-high-replay",
                "project": "箱庭",
                "title": "高风险回执重放与绑定 SHA 测试",
                "branch": "nijika/r1-high-replay",
                "head_sha": "cc" * 20,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/migrations/996_replay.sql"],
                "diff": MIGRATION_DIFF,
                "test_passed": 9,
                "test_skipped": 0,
                "test_failed": 0,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        r_new1 = await t3_dispatch.record_deliverable_review(
            c, d_hi["id"], reviewer_hand="codex", verdict="pass",
            objective="核对新提交迁移回滚", review_id="rev-r1-003", head_sha="cc" * 20, actor="reviewer:codex",
        )
        assert r_new1["review_policy"]["completed_rounds"] == 1 and r_new1["state"] == "ready_unreviewed"

        # R1-5: 曾经敏感的 event_id 重报时遗漏敏感文件也绝不清除 is_sensitive
        d_sens = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r1-sens-mono",
                "project": "箱庭",
                "title": "触及 auth.py",
                "branch": "nijika/r1-sens",
                "head_sha": "dd" * 20,
                "files_changed": ["hakoniwa/auth.py"],
                "diff": "+# touch auth\n",
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_sens["is_sensitive"] is True
        d_sens2 = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r1-sens-mono",
                "project": "箱庭",
                "title": "重报漏掉敏感文件",
                "branch": "nijika/r1-sens",
                "head_sha": "ee" * 20,
                "files_changed": ["hakoniwa/static/space/space.css"],
                "diff": LOW_CSS_DIFF,
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
                "page_verified": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_sens2["is_sensitive"] is True and d_sens2["risk_tier"] == "high"

        # R1-8: 真页验收绑定 SHA（新 SHA 不能复用旧 SHA 验收）+ 有疑点加审时仍须真页验收
        d_pv = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r1-pv-sha",
                "project": "箱庭",
                "title": "按钮文案",
                "branch": "nijika/r1-pv",
                "head_sha": "f1" * 20,
                "files_changed": ["hakoniwa/static/space/desk-view.js"],
                "diff": LOW_COPY_DIFF,
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
                "page_verified": True,
                "skip_auto_merge": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_pv["state"] == "ready"
        d_pv2 = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r1-pv-sha",
                "project": "箱庭",
                "title": "按钮文案新提交无验收",
                "branch": "nijika/r1-pv",
                "head_sha": "f2" * 20,
                "files_changed": ["hakoniwa/static/space/desk-view.js"],
                "diff": LOW_COPY_DIFF,
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_pv2["state"] == "ready_unreviewed"

        d_doubt_np = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r1-doubt-nopage",
                "project": "箱庭",
                "title": "按钮文案有疑点缺验收",
                "branch": "nijika/r1-doubt-np",
                "head_sha": "f3" * 20,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/static/space/desk-view.js"],
                "diff": LOW_COPY_DIFF,
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
                "has_obvious_doubt": True,
                "page_verified": False,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        d_doubt_rev = await t3_dispatch.record_deliverable_review(
            c, d_doubt_np["id"], reviewer_hand="codex", verdict="pass", head_sha="f3" * 20, actor="reviewer:codex",
        )
        # 即使补了独立审查，缺真页验收依然不能放行！
        assert d_doubt_rev["state"] == "ready_unreviewed"

        # R1-9: full/final 不能无 verified_blocker_ids 静默清空阻塞项；新增未命名阻塞项 ID 单调递增不覆盖
        d_blk = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r1-blocker-ids",
                "project": "箱庭",
                "title": "阻塞项不可静默清空测试",
                "branch": "nijika/r1-blk",
                "head_sha": "f4" * 20,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/music.py"],
                "diff": "+def f(): return 1\n",
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        b1 = await t3_dispatch.record_deliverable_review(
            c, d_blk["id"], reviewer_hand="codex", verdict="block", head_sha="f4" * 20,
            blocking_issues=[{"summary": "第一个回归阻塞"}], actor="reviewer:codex",
        )
        b2 = await t3_dispatch.record_deliverable_review(
            c, d_blk["id"], reviewer_hand="claude", verdict="block", head_sha="f4" * 20,
            blocking_issues=[{"summary": "第二个回归阻塞"}], actor="reviewer:claude",
        )
        open_ids = [b["id"] for b in b2["review_policy"]["open_blocking_issues"]]
        assert open_ids == ["B1", "B2"], open_ids
        with pytest.raises(t3_dispatch.DeliverableError):
            await t3_dispatch.record_deliverable_review(
                c, d_blk["id"], reviewer_hand="codex", verdict="pass", scope="full", head_sha="f4" * 20, actor="reviewer:codex",
            )
        # 只核实 B1 时 B2 仍继续阻塞
        partial = await t3_dispatch.record_deliverable_review(
            c, d_blk["id"], reviewer_hand="codex", verdict="pass", scope="targeted_recheck",
            verified_blocker_ids=["B1"], head_sha="f4" * 20, actor="reviewer:codex",
        )
        assert partial["state"] == "ready_unreviewed"
        assert [b["id"] for b in partial["review_policy"]["open_blocking_issues"]] == ["B2"]

    # R1-10: 多文件 & 超 4000 字符 diff 后半段高风险不能漏判
    many_files = [f"hakoniwa/static/space/style_{i}.css" for i in range(1, 14)] + ["hakoniwa/migrations/995_late.sql"]
    long_css_prefix = "diff --git a/hakoniwa/static/space/style_1.css b/hakoniwa/static/space/style_1.css\n@@ -1,1 +1,1 @@\n" + ("\n".join(f"+  /* pad {i:04d} */\n+  gap: 8px;" for i in range(180)))
    full_rpc_diff = long_css_prefix + "\n" + MIGRATION_DIFF
    cls_r10 = workshop_review.classify_change(project="箱庭", files_changed=many_files, diff=full_rpc_diff, diff_truncated=True)
    assert cls_r10.tier == "high" and "migration" in cls_r10.triggers
    guid, upd_rp = workshop_review.build_watch_completion_guidance(
        project="箱庭",
        watch={"review_policy": workshop_review.new_watch_review_policy(project="箱庭")},
        changed_files=many_files[:12],
        diff_text=full_rpc_diff[:4000],
        diff_truncated=True,
        precomputed_classification=cls_r10.to_dict(),
        detail_excerpt="已完成",
    )
    assert "高风险" in guid and upd_rp and upd_rp["tier"] == "high"


@pytest.mark.asyncio(loop_scope="session")
async def test_round2_concurrency_lock_order_inflight_legacy_and_bypass_hardening(pool, clean, settings, monkeypatch):
    """覆盖第 1 轮复核与第 2 轮独立终审的全部阻塞项（死锁锁序、在途状态保护、存量零回归、失败重试与边界防绕过）。"""
    import asyncio
    sealer = Sealer(settings.seal_key.get_secret_value())
    lp = _FakeLoop()

    # 1) 未知复查手家族一律返回空串，不能伪造异构身份
    assert workshop_review.hand_family("my-fake-bot") == ""
    assert workshop_review.hand_family("codex-5.3") == "codex"

    # 2) CSS 自定义变量与非展示位置字符串改动绝不降级为低风险
    css_var_diff = (
        "diff --git a/hakoniwa/static/space/space.css b/hakoniwa/static/space/space.css\n"
        "@@ -1,2 +1,2 @@\n-.card { --btn-visible: block; }\n+.card { --btn-visible: none; }\n"
    )
    assert workshop_review.classify_change(
        project="箱庭", files_changed=["hakoniwa/static/space/space.css"], diff=css_var_diff,
    ).tier == "normal"

    js_non_display_diff = (
        "diff --git a/hakoniwa/static/space/desk-view.js b/hakoniwa/static/space/desk-view.js\n"
        "@@ -1,1 +1,1 @@\n-  el.setAttribute('data-mode', 'draft'); btn.textContent = '保存';\n"
        "+  el.setAttribute('data-mode', 'live'); btn.textContent = '保存';\n"
    )
    assert workshop_review.classify_change(
        project="箱庭", files_changed=["hakoniwa/static/space/desk-view.js"], diff=js_non_display_diff,
    ).tier == "normal"

    async with pool.acquire() as c:
        # 3) 存量无 review_policy 的未审旧交付单：彻底取消绕过开关，本人与非本人一律拒绝合并，直到独立审查通过
        leg_id = await c.fetchval(
            """INSERT INTO dev_deliverables(
                   event_id, project, title, summary, branch, head_sha,
                   files_changed, test_passed, test_skipped, test_failed,
                   coder_hand, state, is_sensitive, raw_evidence
               ) VALUES (
                   'r2-legacy-old-row', '箱庭', '上线前存量交付单', '旧版无 review_policy',
                   'nijika/r2-legacy', $1, $2::jsonb, 12, 0, 0, 'agy',
                   'ready_unreviewed', FALSE, '[]'::jsonb
               ) RETURNING id""",
            "1" * 40,
            ["hakoniwa/music.py"],
        )
        leg_row = await c.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", leg_id)
        assert t3_dispatch.format_deliverable(leg_row)["can_merge"] is False
        assert await t3_dispatch.direct_merge_block_reason(c, leg_row) is not None
        assert await t3_dispatch.technical_merge_block_reason(c, leg_row, is_owner=True) is not None
        env = card_actions.Env(sealer=sealer, nenrin=None, loop=lp, today=date(2026, 12, 1))
        with pytest.raises(card_actions.ActionError):
            await card_actions.check(c, env, {"type": "dev_merge", "deliverable_id": leg_id}, direct=False)
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.merge_deliverable(c, leg_id, actor="owner", loop_client=lp)
        # 补齐当前提交的独立审查通过后，方允许本人审批与合并
        leg_reviewed = await t3_dispatch.record_deliverable_review(
            c, leg_id, reviewer_hand="codex", verdict="pass", head_sha="1" * 40, actor="reviewer:codex",
        )
        assert leg_reviewed["state"] == "ready" and leg_reviewed["can_merge"] is True
        await card_actions.check(c, env, {"type": "dev_merge", "deliverable_id": leg_id}, direct=False)
        leg_merged = await t3_dispatch.merge_deliverable(c, leg_id, actor="owner", loop_client=lp)
        assert leg_merged["state"] == "merging"

        # 4) 在途态（merging）拒绝迟到复查与新开发报告覆写
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.record_deliverable_review(
                c, leg_id, reviewer_hand="codex", verdict="pass", head_sha="1" * 40, actor="reviewer:codex",
            )
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.handle_dev_report_payload(
                c,
                {
                    "kind": "dev_deliverable",
                    "event_id": "r2-legacy-old-row",
                    "project": "箱庭",
                    "title": "迟到覆写",
                    "branch": "nijika/r2-legacy",
                    "head_sha": "2" * 40,
                    "files_changed": ["hakoniwa/music.py"],
                    "test_passed": 12,
                    "test_skipped": 0,
                    "test_failed": 0,
                },
                actor="cli:dev-report",
                loop_client=lp,
            )

        # 5) 新策略交付单上线失败（failed / conflict_blocked）后：只要测试与审查门禁已通过，本人可重试合并；未过审仍拦
        d_retry = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r2-owner-retry",
                "project": "箱庭",
                "title": "普通功能上线失败重试",
                "branch": "nijika/r2-retry",
                "head_sha": "3" * 40,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/music.py"],
                "diff": "+def retry_ok(): return 1\n",
                "test_passed": 6,
                "test_skipped": 0,
                "test_failed": 0,
                "skip_auto_merge": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        # 未过审即便退为 failed 也绝不能由 owner 合并
        await t3_dispatch.transition(c, d_retry["id"], "failed")
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.merge_deliverable(c, d_retry["id"], actor="owner", loop_client=lp)
        # 回到 ready_unreviewed 并通过独立审查 -> 模拟上线撞 failed / conflict_blocked -> owner 可重试合并
        await t3_dispatch.transition(c, d_retry["id"], "ready_unreviewed")
        d_rev_ok = await t3_dispatch.record_deliverable_review(
            c, d_retry["id"], reviewer_hand="codex", verdict="pass", head_sha="3" * 40, actor="reviewer:codex",
        )
        assert d_rev_ok["state"] == "ready"
        await t3_dispatch.transition(c, d_retry["id"], "failed", meta_patch={"status_reason": "SSH 瞬断"})
        retried = await t3_dispatch.merge_deliverable(c, d_retry["id"], actor="owner", loop_client=lp)
        assert retried["state"] == "merging"
        # 再测 conflict_blocked 重试
        await t3_dispatch.transition(c, d_retry["id"], "conflict_blocked")
        retried2 = await t3_dispatch.merge_deliverable(c, d_retry["id"], actor="owner", loop_client=lp)
        assert retried2["state"] == "merging"

        # 6) 缺显式 head_sha、未知复查手、同批重复显式 blocker ID、旧 evidence 跨 SHA 不重盖、低风险空 head_sha 均受控
        d_ev = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r2-ev-carry",
                "project": "箱庭",
                "title": "按钮文案 evidence 跨 SHA 测试",
                "branch": "nijika/r2-ev",
                "head_sha": "4" * 40,
                "files_changed": ["hakoniwa/static/space/desk-view.js"],
                "diff": LOW_COPY_DIFF,
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
                "evidence": [{"kind": "page_verify", "note": "真页已开"}],
                "skip_auto_merge": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_ev["state"] == "ready"
        # 换新 SHA 且不带 evidence：历史 existing_vis 中的 page_verify 绝不能自动盖章到新 SHA！
        d_ev2 = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r2-ev-carry",
                "project": "箱庭",
                "title": "按钮文案新提交无新验收",
                "branch": "nijika/r2-ev",
                "head_sha": "5" * 40,
                "files_changed": ["hakoniwa/static/space/desk-view.js"],
                "diff": LOW_COPY_DIFF,
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
                "skip_auto_merge": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_ev2["state"] == "ready_unreviewed"
        assert d_ev2["review_policy"]["page_verified"] is False

        # 空 head_sha 的低风险 UI 绝不能凭 page_verified=True 放行
        d_no_sha = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r2-empty-sha",
                "project": "箱庭",
                "title": "空提交号按钮文案",
                "branch": "nijika/r2-empty-sha",
                "head_sha": "",
                "files_changed": ["hakoniwa/static/space/desk-view.js"],
                "diff": LOW_COPY_DIFF,
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
                "page_verified": True,
                "skip_auto_merge": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_no_sha["state"] == "ready_unreviewed"

        # 缺显式 head_sha、未知复查手、同批重复 B1 编号
        with pytest.raises(t3_dispatch.DeliverableError):
            await t3_dispatch.record_deliverable_review(
                c, d_ev2["id"], reviewer_hand="codex", verdict="pass", head_sha="", actor="reviewer:codex",
            )
        with pytest.raises(t3_dispatch.DeliverableError):
            await t3_dispatch.record_deliverable_review(
                c, d_ev2["id"], reviewer_hand="my-fake-bot", verdict="pass", head_sha="5" * 40, actor="reviewer:my-fake-bot",
            )
        d_dup_bid = await t3_dispatch.record_deliverable_review(
            c,
            d_ev2["id"],
            reviewer_hand="codex",
            verdict="block",
            head_sha="5" * 40,
            blocking_issues=[{"id": "B1", "summary": "第一个"}, {"id": "B1", "summary": "第二个"}],
            actor="reviewer:codex",
        )
        assert [b["id"] for b in d_dup_bid["review_policy"]["open_blocking_issues"]] == ["B1", "B2"]

        # 7) required_final_reviewer 要求最后一轮通过必须是 scope=final
        leg_final_id = await c.fetchval(
            """INSERT INTO dev_deliverables(
                   event_id, project, title, summary, branch, head_sha,
                   files_changed, test_passed, test_skipped, test_failed,
                   coder_hand, state, is_sensitive, raw_evidence
               ) VALUES (
                   'r2-req-final-scope', '箱庭', '原定 Codex 终审 scope 校验', '隔离模拟',
                   'nijika/r2-final-scope', $1, $2::jsonb, 10, 0, 0, 'agy',
                   'ready_unreviewed', FALSE, $3::jsonb
               ) RETURNING id""",
            "6" * 40,
            ["hakoniwa/t3_workspace.py"],
            [{"_meta": True, "legacy_review_locked": True, "preserve_existing_review": True, "required_final_reviewer": "codex"}],
        )
        await t3_dispatch.record_deliverable_review(
            c, leg_final_id, reviewer_hand="claude", verdict="pass", scope="full",
            objective="首轮全量审查", head_sha="6" * 40, actor="reviewer:claude",
        )
        # codex 报 scope=full 不能顶替终审轮
        r_not_final = await t3_dispatch.record_deliverable_review(
            c, leg_final_id, reviewer_hand="codex", verdict="pass", scope="full",
            objective="常规非终审轮", head_sha="6" * 40, actor="reviewer:codex",
        )
        assert r_not_final["state"] == "ready_unreviewed"
        r_final = await t3_dispatch.record_deliverable_review(
            c, leg_final_id, reviewer_hand="codex", verdict="pass", scope="final",
            objective="Codex 正式终审", head_sha="6" * 40, actor="reviewer:codex",
        )
        assert r_final["state"] == "ready"

        # 8) 截断 diff 即便跑满 2 轮独立审查，也绝不自动直合（只能由本人卡片确认）
        d_trunc = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r2-trunc-no-auto",
                "project": "箱庭",
                "title": "超大截断 diff 禁自动合",
                "branch": "nijika/r2-trunc",
                "head_sha": "7" * 40,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/static/space/desk-view.js"],
                "diff": LOW_COPY_DIFF,
                "diff_truncated": True,
                "page_verified": True,
                "test_passed": 8,
                "test_skipped": 0,
                "test_failed": 0,
                "skip_auto_merge": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_trunc["risk_tier"] == "high"
        await t3_dispatch.record_deliverable_review(
            c, d_trunc["id"], reviewer_hand="codex", verdict="pass",
            objective="截断 diff 第 1 轮核查", head_sha="7" * 40, actor="reviewer:codex",
        )
        d_trunc2 = await t3_dispatch.record_deliverable_review(
            c, d_trunc["id"], reviewer_hand="claude", verdict="pass",
            objective="截断 diff 第 2 轮核查", head_sha="7" * 40, actor="reviewer:claude",
        )
        assert d_trunc2["state"] == "ready"
        trunc_row = await c.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", d_trunc["id"])
        assert await t3_dispatch.direct_merge_block_reason(c, trunc_row) is not None
        assert await t3_dispatch.technical_merge_block_reason(c, trunc_row, is_owner=True) is None

        # 9) 双连接并发回归测试：handle_dev_report_payload + record_deliverable_review 同 event_id 零死锁
        d_conc = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r2-concurrent-lock",
                "project": "箱庭",
                "title": "并发锁序回归",
                "branch": "nijika/r2-conc",
                "head_sha": "9" * 40,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/music.py"],
                "diff": "+def c(): return 1\n",
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
                "skip_auto_merge": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        conc_id = d_conc["id"]

    async def _worker_report(idx: int) -> str:
        async with pool.acquire() as c1:
            await t3_dispatch.handle_dev_report_payload(
                c1,
                {
                    "kind": "dev_deliverable",
                    "event_id": "r2-concurrent-lock",
                    "project": "箱庭",
                    "title": f"并发锁序回归 #{idx}",
                    "branch": "nijika/r2-conc",
                    "head_sha": "9" * 40,
                    "coder_hand": "agy",
                    "files_changed": ["hakoniwa/music.py"],
                    "diff": "+def c(): return 1\n",
                    "test_passed": 5,
                    "test_skipped": 0,
                    "test_failed": 0,
                    "skip_auto_merge": True,
                },
                actor="cli:dev-report",
                loop_client=lp,
            )
            return "report_ok"

    async def _worker_review(idx: int) -> str:
        async with pool.acquire() as c2:
            await t3_dispatch.record_deliverable_review(
                c2,
                conc_id,
                reviewer_hand="codex",
                verdict="pass",
                head_sha="9" * 40,
                review_id=f"conc-rev-{idx}",
                actor="reviewer:codex",
            )
            return "review_ok"

    for i in range(6):
        res_pair = await asyncio.gather(_worker_report(i), _worker_review(i))
        assert set(res_pair) == {"report_ok", "review_ok"}

    # 10) 超 120KB 大 diff 尾部高风险文件判级仍命高风险
    huge_prefix = "\n".join(
        f"diff --git a/hakoniwa/static/space/pad_{i:02d}.css b/hakoniwa/static/space/pad_{i:02d}.css\n"
        f"@@ -1,1 +1,1 @@\n-  gap: 4px;\n+  gap: 8px;\n" + ("+  /* " + ("x" * 180) + " */\n") * 12
        for i in range(65)
    )
    assert len(huge_prefix) > 130_000
    huge_diff = huge_prefix + "\ndiff --git a/hakoniwa/auth.py b/hakoniwa/auth.py\n@@ -1,1 +1,1 @@\n-x = 1\n+x = 2\n"
    huge_files = list(workshop_review._split_diff_by_file(huge_diff, []).keys())
    assert len(huge_files) >= 66
    huge_cls = workshop_review.classify_change(project="箱庭", files_changed=huge_files, diff=huge_diff, diff_truncated=False)
    assert huge_cls.tier == "high" and "auth" in huge_cls.triggers


@pytest.mark.asyncio(loop_scope="session")
async def test_round1_recheck_all_10_edge_bypass_fixes(pool, clean, settings, monkeypatch):
    """覆盖第 1 轮复核（gpt-6-2-astra-medium）指出的全部 10 项边界/绕过根治。"""
    lp = _FakeLoop()

    # #4: 子串误判修复（answer-bot 含 swe 不得认作 devin）
    assert workshop_review.hand_family("answer-bot") == ""
    assert workshop_review.hand_family("swe-1.5") == "devin"
    assert workshop_review.hand_family("acpRegistry_devin") == "devin"

    # #5: 空文件 + diff_truncated=True 必须判 high
    c_empty_trunc = workshop_review.classify_change(project="箱庭", files_changed=[], diff="", diff_truncated=True)
    assert c_empty_trunc.tier == "high" and "truncated_diff" in c_empty_trunc.triggers

    # #6: CSS 通配选择器 * { --x: none; } 不当注释跳过；JS 同行后续业务调用不搭 el(...) 便车
    css_wildcard = (
        "diff --git a/hakoniwa/static/space/space.css b/hakoniwa/static/space/space.css\n"
        "@@ -1,2 +1,2 @@\n-* { --btn-visible: block; }\n+* { --btn-visible: none; }\n"
        "-  gap: 8px;\n+  gap: 12px;\n"
    )
    assert workshop_review.classify_change(
        project="箱庭", files_changed=["hakoniwa/static/space/space.css"], diff=css_wildcard,
    ).tier == "normal"

    js_sibling_call = (
        "diff --git a/hakoniwa/static/space/desk-view.js b/hakoniwa/static/space/desk-view.js\n"
        "@@ -1,1 +1,1 @@\n-  el('span', {}, '保存'); apiCall('foo', 'Old action');\n"
        "+  el('span', {}, '保存'); apiCall('foo', 'New action');\n"
    )
    assert workshop_review.classify_change(
        project="箱庭", files_changed=["hakoniwa/static/space/desk-view.js"], diff=js_sibling_call,
    ).tier == "normal"

    async with pool.acquire() as c:
        # #3: 纯说明文档空 head_sha 也不得放行；普通功能空 head_sha 拒绝登记复查
        d_doc_empty = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r1x-doc-empty-sha",
                "project": "箱庭",
                "title": "纯文档无 SHA",
                "branch": "nijika/r1x-doc",
                "head_sha": "",
                "files_changed": ["docs/notes.md"],
                "diff": "+说明文案\n",
                "test_passed": 3,
                "test_skipped": 0,
                "test_failed": 0,
                "skip_auto_merge": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_doc_empty["state"] == "ready_unreviewed"

        d_norm_empty = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r1x-norm-empty-sha",
                "project": "箱庭",
                "title": "普通功能无 SHA",
                "branch": "nijika/r1x-norm",
                "head_sha": "",
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/music.py"],
                "diff": "+x = 1\n",
                "test_passed": 3,
                "test_skipped": 0,
                "test_failed": 0,
                "skip_auto_merge": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        with pytest.raises(t3_dispatch.DeliverableError):
            await t3_dispatch.record_deliverable_review(
                c, d_norm_empty["id"], reviewer_hand="codex", verdict="pass", head_sha="a" * 40, actor="reviewer:codex",
            )

        # #4: 未绑定写身份不能给交付单登记独立复查通过
        d_auth = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r1x-unbound-actor",
                "project": "箱庭",
                "title": "未绑定写身份防自审",
                "branch": "nijika/r1x-unbound",
                "head_sha": "a1" * 20,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/music.py"],
                "diff": "+y = 1\n",
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
                "skip_auto_merge": True,
            },
            actor="key:generic-writer",
            loop_client=lp,
        )
        with pytest.raises(t3_dispatch.DeliverableError):
            await t3_dispatch.record_deliverable_review(
                c, d_auth["id"], reviewer_hand="codex", verdict="pass", head_sha="a1" * 20, actor="key:generic-writer",
            )

        # #2: claim_merge 在 ready 时原子锁定 merging；在收到阻塞复查变 needs_fix 后被拦
        d_cl = await t3_dispatch.record_deliverable_review(
            c, d_auth["id"], reviewer_hand="codex", verdict="pass", head_sha="a1" * 20, actor="reviewer:codex",
        )
        assert d_cl["state"] == "ready"
        # 收到阻塞复查变为 needs_fix 后，claim_merge 必须失败
        d_blk = await t3_dispatch.record_deliverable_review(
            c, d_auth["id"], reviewer_hand="claude", verdict="block", head_sha="a1" * 20,
            blocking_issues=[{"summary": "晚到阻塞"}], actor="reviewer:claude",
        )
        assert d_blk["state"] == "needs_fix"
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.handle_dev_report_payload(
                c,
                {"kind": "claim_merge", "deliverable_id": d_auth["id"], "head_sha": "a1" * 20},
                actor="cli:dev-report",
            )
        # 关闭阻塞回到 ready -> claim_merge 带正确 SHA 成功锁定 merging
        d_fixed = await t3_dispatch.record_deliverable_review(
            c, d_auth["id"], reviewer_hand="claude", verdict="pass", scope="targeted_recheck",
            verified_blocker_ids=["B1"], head_sha="a1" * 20, actor="reviewer:claude",
        )
        assert d_fixed["state"] == "ready"
        claimed = await t3_dispatch.handle_dev_report_payload(
            c,
            {"kind": "claim_merge", "deliverable_id": d_auth["id"], "head_sha": "a1" * 20},
            actor="cli:dev-report",
        )
        assert claimed["state"] == "merging" and claimed["head_sha"] == "a1" * 20

        # #5: 同 SHA 重报省略 diff 和 diff_truncated 时，不清除历史 diff_truncated 保护
        d_tr1 = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r1x-trunc-sticky",
                "project": "箱庭",
                "title": "截断保护不可被同 SHA 重报清除",
                "branch": "nijika/r1x-trunc",
                "head_sha": "b2" * 20,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/static/space/desk-view.js"],
                "diff": LOW_COPY_DIFF,
                "diff_truncated": True,
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
                "skip_auto_merge": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_tr1["review_policy"]["diff_truncated"] is True
        d_tr2 = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r1x-trunc-sticky",
                "project": "箱庭",
                "title": "同 SHA 重报省略 diff",
                "branch": "nijika/r1x-trunc",
                "head_sha": "b2" * 20,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/static/space/desk-view.js"],
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
                "skip_auto_merge": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_tr2["review_policy"]["diff_truncated"] is True

        # #7: 指定终审人完成 final 后若出现新阻塞被他人用旧目标关闭，必须由指定终审人再次 final 签收
        fin_id = await c.fetchval(
            """INSERT INTO dev_deliverables(
                   event_id, project, title, summary, branch, head_sha,
                   files_changed, test_passed, test_skipped, test_failed,
                   coder_hand, state, is_sensitive, raw_evidence
               ) VALUES (
                   'r1x-final-after-block', '箱庭', '终审后新阻塞再签收', '隔离模拟',
                   'nijika/r1x-final', $1, $2::jsonb, 10, 0, 0, 'agy',
                   'ready_unreviewed', FALSE, $3::jsonb
               ) RETURNING id""",
            "c3" * 20,
            ["hakoniwa/t3_workspace.py"],
            [{"_meta": True, "legacy_review_locked": True, "preserve_existing_review": True, "required_final_reviewer": "codex"}],
        )
        await t3_dispatch.record_deliverable_review(
            c, fin_id, reviewer_hand="claude", verdict="pass", scope="full",
            objective="首轮核查", head_sha="c3" * 20, actor="reviewer:claude",
        )
        r_fin1 = await t3_dispatch.record_deliverable_review(
            c, fin_id, reviewer_hand="codex", verdict="pass", scope="final",
            objective="Codex 初次终审", head_sha="c3" * 20, actor="reviewer:codex",
        )
        assert r_fin1["state"] == "ready"
        await t3_dispatch.record_deliverable_review(
            c, fin_id, reviewer_hand="claude", verdict="block", scope="full",
            objective="发现遗漏阻塞", blocking_issues=[{"summary": "新阻塞"}], head_sha="c3" * 20, actor="reviewer:claude",
        )
        # 他人以旧目标做定向复核关闭阻塞 -> 实际最后一轮不是 codex final，仍须拦住
        r_other_close = await t3_dispatch.record_deliverable_review(
            c, fin_id, reviewer_hand="claude", verdict="pass", scope="targeted_recheck",
            objective="首轮核查", verified_blocker_ids=["B1"], head_sha="c3" * 20, actor="reviewer:claude",
        )
        assert r_other_close["state"] == "ready_unreviewed"
        r_fin2 = await t3_dispatch.record_deliverable_review(
            c, fin_id, reviewer_hand="codex", verdict="pass", scope="final",
            objective="Codex 复核新阻塞修复后终审", head_sha="c3" * 20, actor="reviewer:codex",
        )
        assert r_fin2["state"] == "ready"

    # #10: 大 diff 尾部包含 Git C 风格引号非 ASCII 路径（中文目录/auth.py）仍被全文扫描捕获
    c_quoted_path = '"a/\\344\\270\\255\\346\\226\\207\\347\\233\\256\\345\\275\\225/auth.py"'
    b_quoted_path = '"b/\\344\\270\\255\\346\\226\\207\\347\\233\\256\\345\\275\\225/auth.py"'
    assert workshop_review._unquote_git_path(b_quoted_path) == "中文目录/auth.py"
    pad_130k = "\n".join(
        f"diff --git a/hakoniwa/static/space/q_{i:02d}.css b/hakoniwa/static/space/q_{i:02d}.css\n"
        f"@@ -1,1 +1,1 @@\n-  gap: 4px;\n+  gap: 8px;\n" + ("+  /* " + ("z" * 180) + " */\n") * 12
        for i in range(65)
    )
    quoted_tail_diff = f"{pad_130k}\ndiff --git {c_quoted_path} {b_quoted_path}\n--- {c_quoted_path}\n+++ {b_quoted_path}\n@@ -1,1 +1,1 @@\n-v = 1\n+v = 2\n"
    q_cls = workshop_review.classify_change(
        project="箱庭",
        files_changed=list(workshop_review._split_diff_by_file(quoted_tail_diff, []).keys()),
        diff=quoted_tail_diff,
        diff_truncated=False,
    )
    assert q_cls.tier == "high" and "auth" in q_cls.triggers

    # 最终补全验证：真实虹夏 key 授权 / key 显示名不猜家族 / 陈旧 release_result 不清占位 / * .notice & ${expr} / files_changed 引号解码 / 混排纯重命名
    # 1) CSS 多行 * .notice 与 JS 模板插值 ${subtotal} -> ${total} 均非低风险
    css_star_sel = (
        "diff --git a/hakoniwa/static/space/space.css b/hakoniwa/static/space/space.css\n"
        "@@ -1,3 +1,3 @@\n-* .old-notice\n+* .notice\n {\n-  gap: 8px;\n+  gap: 12px;\n }\n"
    )
    assert workshop_review.classify_change(
        project="箱庭", files_changed=["hakoniwa/static/space/space.css"], diff=css_star_sel,
    ).tier == "normal"

    js_tpl_interp = (
        "diff --git a/hakoniwa/static/space/desk-view.js b/hakoniwa/static/space/desk-view.js\n"
        "@@ -1,1 +1,1 @@\n-  el('span', {}, `合计：${subtotal}`);\n"
        "+  el('span', {}, `合计：${total}`);\n"
    )
    assert workshop_review.classify_change(
        project="箱庭", files_changed=["hakoniwa/static/space/desk-view.js"], diff=js_tpl_interp,
    ).tier == "normal"

    # 2) files_changed 中的 Git C 风格引号路径正确解码并命中 auth 高风险
    c_quoted_fc = workshop_review.classify_change(
        project="箱庭",
        files_changed=['"\\344\\270\\255\\346\\226\\207/auth.py"'],
        diff="+X = 2\n",
    )
    assert c_quoted_fc.tier == "high" and "auth" in c_quoted_fc.triggers

    # 3) 混排空格 + 引号纯重命名（无 ---/+++）在 120KB 后仍被提取
    rename_tail = (
        f"{pad_130k}\n"
        'diff --git a/my folder/old.py "b/\\344\\270\\255\\346\\226\\207/auth.py"\n'
        "similarity index 100%\n"
        "rename from my folder/old.py\n"
        'rename to "\\344\\270\\255\\346\\226\\207/auth.py"\n'
    )
    ren_cls = workshop_review.classify_change(
        project="箱庭",
        files_changed=list(workshop_review._split_diff_by_file(rename_tail, []).keys()),
        diff=rename_tail,
        diff_truncated=False,
    )
    assert ren_cls.tier == "high" and "auth" in ren_cls.triggers

    async with pool.acquire() as c:
        # 4) 普通写权限 key:blue-monitor 不能借名字里的 blue 冒充 Antigravity 复查手；具备 nijika scope 的 key:nijika-home-brain 允许协调登记
        d_key = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r1f-key-trust",
                "project": "箱庭",
                "title": "按 scope 鉴权而非猜 key 名",
                "branch": "nijika/r1f-key",
                "head_sha": "d4" * 20,
                "coder_hand": "codex",
                "files_changed": ["hakoniwa/music.py"],
                "diff": "+k = 1\n",
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
                "skip_auto_merge": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        with pytest.raises(t3_dispatch.DeliverableError):
            await t3_dispatch.record_deliverable_review(
                c, d_key["id"], reviewer_hand="antigravity_blue", verdict="pass",
                head_sha="d4" * 20, actor="key:blue-monitor", trusted_coordinator=False,
            )
        d_key_ok = await t3_dispatch.record_deliverable_review(
            c, d_key["id"], reviewer_hand="antigravity_blue", verdict="pass",
            head_sha="d4" * 20, actor="key:nijika-home-brain", trusted_coordinator=True,
        )
        assert d_key_ok["state"] == "ready"

        # 5) 合并占位轮次/SHA 防陈旧 release_result 覆盖：
        #    - claim_merge（self_evolve + t3-release.sh）严格要求精确匹配 merge_attempt；
        #    - 本人 butler.dev.merge 重试仍拦显式旧轮次/旧 SHA，但兼容外部 worktree-release.sh 未带轮次的合法 deployed 回执不卡死在 merging
        cl1 = await t3_dispatch.handle_dev_report_payload(
            c, {"kind": "claim_merge", "deliverable_id": d_key["id"], "head_sha": "d4" * 20}, actor="cli:dev-report",
        )
        assert cl1["state"] == "merging" and cl1["merge_attempt"] == 1
        # 第 1 轮正常报 failed 结束占位
        f1 = await t3_dispatch.handle_dev_report_payload(
            c,
            {"kind": "release_result", "deliverable_id": d_key["id"], "outcome": "failed", "head_sha": "d4" * 20, "merge_attempt": 1, "summary": "首轮失败"},
            actor="cli:dev-report",
        )
        assert f1["state"] == "failed"
        # 本人发起第 2 轮合并（attempt=2，走 butler.dev.merge）
        cl2 = await t3_dispatch.merge_deliverable(c, d_key["id"], actor="owner", loop_client=None)
        assert cl2["state"] == "merging" and cl2["merge_attempt"] == 2
        # 第 1 轮延迟回执（显式 attempt=1 / 0 / "0"）或旧 SHA 回执仍被拒，无法破坏 attempt=2 占位！
        for stale_payload in (
            {"kind": "release_result", "deliverable_id": d_key["id"], "outcome": "failed", "merge_attempt": 1, "summary": "旧轮次晚到"},
            {"kind": "release_result", "deliverable_id": d_key["id"], "outcome": "deployed", "merge_attempt": 0, "summary": "显式 0 轮次"},
            {"kind": "release_result", "deliverable_id": d_key["id"], "outcome": "deployed", "merge_attempt": "0", "summary": "显式串 0 轮次"},
            {"kind": "release_result", "deliverable_id": d_key["id"], "outcome": "failed", "head_sha": "00" * 20, "summary": "旧 SHA 晚到"},
        ):
            with pytest.raises(t3_dispatch.DeliverableConflictError):
                await t3_dispatch.handle_dev_report_payload(c, stale_payload, actor="cli:dev-report")
        still_merging = await c.fetchrow("SELECT state FROM dev_deliverables WHERE id=$1", d_key["id"])
        assert still_merging["state"] == "merging"
        # 外部 worktree-release.sh 在本人重试成功后发出的无轮次 deployed 回执正常结案，不卡死在 merging
        ok2 = await t3_dispatch.handle_dev_report_payload(
            c,
            {"kind": "release_result", "deliverable_id": d_key["id"], "outcome": "deployed", "deployed_sha": "e5" * 20},
            actor="cli:dev-report",
        )
        assert ok2["state"] == "deployed"

        # 6) 真实 HTTP 鉴权链端到端验证：api_keys 中真实命名 nijika-home-brain(scope=nijika) 放行，blue-monitor(scope=write) 拒绝
        from starlette.testclient import TestClient
        from hakoniwa import auth, server

        k_nijika = "hk_nijika_brain_test_token_0001"
        k_blue = "hk_blue_monitor_test_token_0002"
        await c.execute(
            "INSERT INTO api_keys(name, key_hash, scopes) VALUES ($1, $2, $3), ($4, $5, $6)",
            "nijika-home-brain", auth.hash_key(k_nijika), ["nijika"],
            "blue-monitor", auth.hash_key(k_blue), ["write"],
        )
        d_http = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r1f-http-auth",
                "project": "箱庭",
                "title": "HTTP 真实鉴权测试",
                "branch": "nijika/r1f-http",
                "head_sha": "f6" * 20,
                "coder_hand": "codex",
                "files_changed": ["hakoniwa/music.py"],
                "diff": "+h = 1\n",
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
                "skip_auto_merge": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": False})), client=("127.0.0.1", 5000)) as tc:
        # 普通 write key blue-monitor 走 /review 被 403，走 /api/connectors/dev-deliverable 冒充 review_result 被 400
        r_blue_rev = tc.post(
            f"/api/dev/deliverables/{d_http['id']}/review",
            headers={"Authorization": f"Bearer {k_blue}"},
            json={"reviewer_hand": "antigravity_blue", "verdict": "pass", "head_sha": "f6" * 20},
        )
        assert r_blue_rev.status_code == 403
        r_blue_conn = tc.post(
            "/api/connectors/dev-deliverable",
            headers={"Authorization": f"Bearer {k_blue}"},
            json={"kind": "review_result", "deliverable_id": d_http["id"], "reviewer_hand": "antigravity_blue", "verdict": "pass", "head_sha": "f6" * 20},
        )
        assert r_blue_conn.status_code == 400
        # 持有 nijika scope 的真实虹夏密钥 nijika-home-brain 走 /review 返回 200 并转 ready
        r_nj_rev = tc.post(
            f"/api/dev/deliverables/{d_http['id']}/review",
            headers={"Authorization": f"Bearer {k_nijika}"},
            json={"reviewer_hand": "antigravity_blue", "verdict": "pass", "head_sha": "f6" * 20},
        )
        assert r_nj_rev.status_code == 200, r_nj_rev.text
        assert r_nj_rev.json()["item"]["state"] == "ready"

    # 7) 根目录 .env / a/ 前缀路径不被剥点或误剥目录 + 多行模板 ${subtotal} -> ${total} 拦阻 + 同 SHA 重试无轮次回执被拒
    assert t3_dispatch._norm_files([".env", "./.env", "a/foo.py"]) == [".env", ".env", "a/foo.py"]
    sens_env, _ = t3_dispatch.detect_sensitivity("箱庭", [".env"], diff="+API_KEY=1\n")
    assert sens_env is True
    assert workshop_review.classify_change(project="箱庭", files_changed=[".env"], diff="+X=1\n").tier == "high"

    multiline_tpl_diff = (
        "diff --git a/hakoniwa/static/space/desk-view.js b/hakoniwa/static/space/desk-view.js\n"
        "@@ -1,3 +1,3 @@\n const html = `\n-  <span>合计：${subtotal}</span>\n+  <span>合计：${total}</span>\n `;\n"
    )
    assert workshop_review.classify_change(
        project="箱庭", files_changed=["hakoniwa/static/space/desk-view.js"], diff=multiline_tpl_diff,
    ).tier == "normal"

    # hunk 正文中以 ++/--（含空格 +++ counter; / --- x）开头的变更行绝不能在 _split_diff_by_file 或 _extract_hunk_pairs 被误作文件头
    plusplus_in_hunk_diff = (
        "diff --git a/hakoniwa/static/space/desk-view.js b/hakoniwa/static/space/desk-view.js\n"
        "--- a/hakoniwa/static/space/desk-view.js\n"
        "+++ b/hakoniwa/static/space/desk-view.js\n"
        "@@ -1,3 +1,4 @@\n"
        "-  btn.textContent = '确定';\n"
        "+  btn.textContent = '保存修改';\n"
        "+++ counter;\n"
        "--- x;\n"
    )
    assert workshop_review.classify_change(
        project="箱庭", files_changed=["hakoniwa/static/space/desk-view.js"], diff=plusplus_in_hunk_diff,
    ).tier == "normal"

    async with pool.acquire() as c:
        d_att = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "r1f-same-sha-retry",
                "project": "箱庭",
                "title": "claim_merge 严格占位与非整数轮次校验",
                "branch": "nijika/r1f-att",
                "head_sha": "e7" * 20,
                "coder_hand": "codex",
                "files_changed": ["hakoniwa/music.py"],
                "diff": "+m = 1\n",
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
                "skip_auto_merge": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        await t3_dispatch.record_deliverable_review(
            c, d_att["id"], reviewer_hand="claude", verdict="pass", head_sha="e7" * 20, actor="reviewer:claude",
        )
        # claim_merge 第 1 轮占位 -> 带 merge_attempt=1 报 failed -> 重报同 SHA 过审后 claim_merge 第 2 轮占位
        cl_att1 = await t3_dispatch.handle_dev_report_payload(
            c, {"kind": "claim_merge", "deliverable_id": d_att["id"], "head_sha": "e7" * 20}, actor="cli:dev-report",
        )
        assert cl_att1["merge_attempt"] == 1
        await t3_dispatch.handle_dev_report_payload(
            c, {"kind": "release_result", "deliverable_id": d_att["id"], "outcome": "failed", "head_sha": "e7" * 20, "merge_attempt": 1}, actor="cli:dev-report",
        )
        await t3_dispatch.transition(c, d_att["id"], "ready")
        cl_att2 = await t3_dispatch.handle_dev_report_payload(
            c, {"kind": "claim_merge", "deliverable_id": d_att["id"], "head_sha": "e7" * 20}, actor="cli:dev-report",
        )
        assert cl_att2["merge_attempt"] == 2
        # claim_merge 严格占位下：同 SHA 但不带 merge_attempt 或旧 attempt=1 的 4 种结束态均被拒
        for bad_att_payload in (
            {"kind": "release_result", "deliverable_id": d_att["id"], "outcome": "failed", "head_sha": "e7" * 20},
            {"kind": "release_result", "deliverable_id": d_att["id"], "outcome": "deployed", "head_sha": "e7" * 20},
            {"kind": "release_result", "deliverable_id": d_att["id"], "outcome": "discarded", "head_sha": "e7" * 20},
            {"kind": "release_result", "deliverable_id": d_att["id"], "outcome": "failed", "head_sha": "e7" * 20, "merge_attempt": 1},
        ):
            with pytest.raises(t3_dispatch.DeliverableConflictError):
                await t3_dispatch.handle_dev_report_payload(c, bad_att_payload, actor="cli:dev-report")
        # 浮点数 2.5、布尔值 True、负数 -1、字符串 "abc"、Unicode 上标数字 "²" 均须被 DeliverableError(400) 拒绝
        for bad_type_att in (2.5, True, -1, "abc", "2.5", "²"):
            with pytest.raises(t3_dispatch.DeliverableError):
                await t3_dispatch.handle_dev_report_payload(
                    c, {"kind": "release_result", "deliverable_id": d_att["id"], "outcome": "failed", "merge_attempt": bad_type_att}, actor="cli:dev-report",
                )
        # 匹配 attempt=2 且同 SHA 的回执成功结案
        done_att2 = await t3_dispatch.handle_dev_report_payload(
            c, {"kind": "release_result", "deliverable_id": d_att["id"], "outcome": "deployed", "deployed_sha": "f8" * 20, "head_sha": "e7" * 20, "merge_attempt": 2}, actor="cli:dev-report",
        )
        assert done_att2["state"] == "deployed"


@pytest.mark.asyncio(loop_scope="session")
async def test_unreviewed_merge_gate_no_bypass_can_merge_auto_merge_and_request_review(pool, clean, settings):
    """堵死未审单放行口子：can_merge、merge、auto_merge、stall-retry、requires_page_verify 与排审全路径回归。"""
    from datetime import datetime, timedelta, timezone
    from starlette.testclient import TestClient
    from hakoniwa import server

    lp = _FakeLoop()
    sha_norm = "a1" * 20
    sha_ui = "b2" * 20
    sha_stall = "c3" * 20

    async with pool.acquire() as c:
        await t3_dispatch.set_auto_merge_enabled(c, True, "owner:test")

        # 1) 普通功能未审单（即使 auto_merge=True）：绝不自动合并，can_merge=False 且带明确原因，仍在待审队列中可见
        d_unrev = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "gate-block-normal-1",
                "project": "箱庭",
                "title": "未审普通功能禁止合并",
                "branch": "nijika/gate-block-normal-1",
                "head_sha": sha_norm,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/music.py"],
                "diff": "+def guard_only(): return 1\n",
                "test_passed": 10,
                "test_skipped": 0,
                "test_failed": 0,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_unrev["state"] == "ready_unreviewed"
        assert d_unrev["can_merge"] is False
        assert "独立审查" in d_unrev["merge_block_reason"]
        assert d_unrev["can_request_review"] is True
        assert d_unrev["awaiting"] is True
        assert len(lp.events) == 0

        listed = await t3_dispatch.list_deliverables(c)
        hit = next(it for it in listed["items"] if it["id"] == d_unrev["id"])
        assert hit["state"] == "ready_unreviewed"
        assert hit["can_merge"] is False
        assert "独立审查" in hit["merge_block_reason"]
        assert listed["awaiting_count"] >= 1

        # 任何角色（owner / key:nijika / auto:t3）与 claim_merge 均无法合并未审单
        for actor in ("owner", "owner:kumo", "key:nijika", "auto:t3"):
            with pytest.raises(t3_dispatch.DeliverableConflictError) as exc_info:
                await t3_dispatch.merge_deliverable(c, d_unrev["id"], actor=actor, loop_client=lp)
            assert "独立审查" in str(exc_info.value)
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.handle_dev_report_payload(
                c, {"kind": "claim_merge", "deliverable_id": d_unrev["id"], "head_sha": sha_norm}, actor="cli:dev-report",
            )

        # 2) 即使 DB 状态被人为改写成 ready，但 review_policy 仍未满足 completed_rounds >= min_review_rounds：照样拒绝
        await t3_dispatch.transition(c, d_unrev["id"], "ready")
        forged_row = await c.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", d_unrev["id"])
        forged_fmt = t3_dispatch.format_deliverable(forged_row)
        assert forged_fmt["can_merge"] is False
        assert "独立审查" in forged_fmt["merge_block_reason"]
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.merge_deliverable(c, d_unrev["id"], actor="owner", loop_client=lp)
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.merge_deliverable(c, d_unrev["id"], actor="auto:t3", loop_client=lp)
        await t3_dispatch.transition(c, d_unrev["id"], "ready_unreviewed")

        # 3) 触及 UI 的普通功能单：即使完成了 1 轮独立审查，若 requires_page_verify=True 且 page_verified=False，依然拒绝合并
        d_ui = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "gate-block-ui-pv-1",
                "project": "箱庭",
                "title": "UI 逻辑改动缺真页验收",
                "branch": "nijika/gate-block-ui-pv-1",
                "head_sha": sha_ui,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/static/space/desk-view.js"],
                "diff": STATE_MUTATION_DIFF,
                "test_passed": 8,
                "test_skipped": 0,
                "test_failed": 0,
                "page_verified": False,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_ui["state"] == "ready_unreviewed"
        assert d_ui["can_merge"] is False
        assert d_ui["review_policy"]["requires_page_verify"] is True
        assert d_ui["review_policy"]["page_verified"] is False

        d_ui_rev = await t3_dispatch.record_deliverable_review(
            c, d_ui["id"], reviewer_hand="codex", verdict="pass", head_sha=sha_ui, actor="reviewer:codex",
        )
        assert d_ui_rev["review_policy"]["completed_rounds"] == 1
        assert d_ui_rev["state"] == "ready_unreviewed"
        assert d_ui_rev["can_merge"] is False
        assert "验收证据" in d_ui_rev["merge_block_reason"]
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.merge_deliverable(c, d_ui["id"], actor="owner", loop_client=lp)
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.merge_deliverable(c, d_ui["id"], actor="auto:t3", loop_client=lp)

        # 补齐当前 head_sha 的真页验收后，正向放行：state=ready、can_merge=True、merge_block_reason=""
        d_ui_ok = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "gate-block-ui-pv-1",
                "project": "箱庭",
                "title": "UI 逻辑改动补真页验收",
                "branch": "nijika/gate-block-ui-pv-1",
                "head_sha": sha_ui,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/static/space/desk-view.js"],
                "diff": STATE_MUTATION_DIFF,
                "test_passed": 8,
                "test_skipped": 0,
                "test_failed": 0,
                "page_verified": True,
                "skip_auto_merge": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_ui_ok["state"] == "ready"
        assert d_ui_ok["can_merge"] is True
        assert d_ui_ok["merge_block_reason"] == ""

        # 4) 停滞合并巡检（auto:stall-retry）：未审单绝不会被偷偷推回 ready 或自动重合
        d_stall = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "gate-stall-unrev",
                "project": "箱庭",
                "title": "未审异常卡在 merging 不可自动重试",
                "branch": "nijika/gate-stall-unrev",
                "head_sha": sha_stall,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/music.py"],
                "diff": "+def stall_guard(): return 1\n",
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        await t3_dispatch.transition(c, d_stall["id"], "merging")
        await c.execute(
            "UPDATE dev_deliverables SET updated_at = $2 WHERE id = $1",
            d_stall["id"],
            datetime.now(timezone.utc) - timedelta(minutes=60),
        )
        ev_before = len(lp.events)
        sweep_res = await t3_dispatch.sweep_stalled_dispatches(c, loop_client=lp)
        assert sweep_res["retried"] == 0
        assert len(lp.events) == ev_before
        stalled_after = await c.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", d_stall["id"])
        assert stalled_after["state"] == "failed"
        assert t3_dispatch.format_deliverable(stalled_after)["can_merge"] is False

    # 5) 真实 HTTP 入口：未审单 /merge 返回 409，/request-review 登记排审且不改变未审状态；独立审查通过后 /merge 成功
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        r_list = tc.get("/api/dev/deliverables")
        assert r_list.status_code == 200
        item_u = next(it for it in r_list.json()["items"] if it["id"] == d_unrev["id"])
        assert item_u["can_merge"] is False
        assert "独立审查" in item_u["merge_block_reason"]
        assert item_u["can_request_review"] is True

        r_block = tc.post(f"/api/dev/deliverables/{d_unrev['id']}/merge", json={})
        assert r_block.status_code == 409
        assert "独立审查" in (r_block.json().get("detail") or "")

        r_req = tc.post(f"/api/dev/deliverables/{d_unrev['id']}/request-review", json={"note": "请安排异构复查"})
        assert r_req.status_code == 200
        req_item = r_req.json()["item"]
        assert req_item["state"] == "ready_unreviewed"
        assert req_item["can_merge"] is False
        assert req_item["review_requested_at"] != ""

        # 通过独立审查后，can_merge 变 True，HTTP /merge 正向成功
        r_rev = tc.post(
            f"/api/dev/deliverables/{d_unrev['id']}/review",
            json={"reviewer_hand": "codex", "verdict": "pass", "head_sha": sha_norm},
        )
        assert r_rev.status_code == 200
        rev_item = r_rev.json()["item"]
        assert rev_item["state"] == "ready"
        assert rev_item["can_merge"] is True
        assert rev_item["merge_block_reason"] == ""

        r_ok_merge = tc.post(f"/api/dev/deliverables/{d_unrev['id']}/merge", json={"expected_head_sha": sha_norm})
        assert r_ok_merge.status_code == 200
        assert r_ok_merge.json()["item"]["state"] == "merging"

    # 6) B1/B2/换头回归：
    #    - 无 review_policy 但旧列带 reviewer_hand='codex', review_verdict='pass' 绝不可绕过；
    #    - 高风险 + Swift 客户端 UI（不传 touches_ui）必须判 requires_page_verify=True，缺 page_verified 即使过 2 轮独立审查仍拒绝；
    #    - 已审通过单推送新 head_sha 后，can_merge 立即翻回 False 且旧顶层 review_verdict 被清空；
    #    - 空占位 screenshots（[""] / [{}]）绝不能伪造 page_verified=True。
    async with pool.acquire() as c:
        assert workshop_review.has_page_verification(screenshots=["", {}]) is False
        assert workshop_review.has_page_verification(screenshots=[{"url": "/static/shot.png"}]) is True

        # B1: 旧列 reviewer_hand/review_verdict 无 head_sha 绑定 rounds，禁止绕过
        legacy_cols_id = await c.fetchval(
            """INSERT INTO dev_deliverables(
                   event_id, project, title, summary, branch, head_sha,
                   files_changed, test_passed, test_skipped, test_failed,
                   coder_hand, reviewer_hand, review_verdict, state, is_sensitive, raw_evidence
               ) VALUES (
                   'gate-b1-legacy-cols', '箱庭', '旧列伪通过禁绕过', '无 review_policy',
                   'nijika/gate-b1', $1, $2::jsonb, 10, 0, 0,
                   'agy', 'codex', 'pass', 'ready', FALSE, '[]'::jsonb
               ) RETURNING id""",
            "d4" * 20,
            ["hakoniwa/music.py"],
        )
        legacy_cols_row = await c.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", legacy_cols_id)
        assert t3_dispatch.format_deliverable(legacy_cols_row)["can_merge"] is False
        assert await t3_dispatch.technical_merge_block_reason(c, legacy_cols_row, is_owner=True) is not None
        assert await t3_dispatch.direct_merge_block_reason(c, legacy_cols_row) is not None
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.merge_deliverable(c, legacy_cols_id, actor="owner", loop_client=lp)

        # B2: 高风险 + Swift 客户端 UI（不传 touches_ui），且同时测试 1/2 轮高风险 can_merge=False
        sha_swift = "e5" * 20
        d_swift = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "gate-b2-swift-high",
                "project": "箱庭",
                "title": "高风险改动带 Swift 界面且缺真机验收",
                "branch": "nijika/gate-b2-swift",
                "head_sha": sha_swift,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/t3_dispatch.py", "clients/mac/WorkshopView.swift"],
                "diff": "+let ok = true\n",
                "test_passed": 14,
                "test_skipped": 0,
                "test_failed": 0,
                "page_verified": False,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_swift["risk_tier"] == "high"
        assert d_swift["touches_ui"] is True
        assert d_swift["review_policy"]["requires_page_verify"] is True
        assert d_swift["can_merge"] is False
        r1 = await t3_dispatch.record_deliverable_review(
            c, d_swift["id"], reviewer_hand="codex", verdict="pass",
            objective="第 1 轮状态机与权限审计", head_sha=sha_swift, actor="reviewer:codex",
        )
        assert r1["review_policy"]["completed_rounds"] == 1
        assert r1["can_merge"] is False
        r2 = await t3_dispatch.record_deliverable_review(
            c, d_swift["id"], reviewer_hand="claude", verdict="pass",
            objective="第 2 轮 Swift 界面交互边界核查", head_sha=sha_swift, actor="reviewer:claude",
        )
        assert r2["review_policy"]["completed_rounds"] == 2
        assert r2["state"] == "ready_unreviewed"
        assert r2["can_merge"] is False
        assert "验收证据" in r2["merge_block_reason"]
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.merge_deliverable(c, d_swift["id"], actor="owner", loop_client=lp)

        # head_sha 换头：已审通过单提交新 SHA 后 can_merge 立刻翻回 False 且清空旧顶层 review_verdict
        sha_flip1, sha_flip2 = "f1" * 20, "f2" * 20
        d_flip = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "gate-head-flip",
                "project": "箱庭",
                "title": "换头失效回归",
                "branch": "nijika/gate-flip",
                "head_sha": sha_flip1,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/music.py"],
                "diff": "+def v1(): return 1\n",
                "test_passed": 6,
                "test_skipped": 0,
                "test_failed": 0,
                "skip_auto_merge": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        d_flip_ok = await t3_dispatch.record_deliverable_review(
            c, d_flip["id"], reviewer_hand="codex", verdict="pass", head_sha=sha_flip1, actor="reviewer:codex",
        )
        assert d_flip_ok["state"] == "ready" and d_flip_ok["can_merge"] is True
        d_flip_new = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "gate-head-flip",
                "project": "箱庭",
                "title": "换头失效回归",
                "branch": "nijika/gate-flip",
                "head_sha": sha_flip2,
                "coder_hand": "agy",
                "files_changed": ["hakoniwa/music.py"],
                "diff": "+def v2(): return 2\n",
                "test_passed": 6,
                "test_skipped": 0,
                "test_failed": 0,
                "skip_auto_merge": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_flip_new["state"] == "ready_unreviewed"
        assert d_flip_new["can_merge"] is False
        assert d_flip_new["review_verdict"] == ""
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.merge_deliverable(c, d_flip["id"], actor="owner", loop_client=lp)


async def _async_val(val: Any) -> Any:
    return val
