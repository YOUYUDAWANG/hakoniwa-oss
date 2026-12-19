"""阶段 1 极简 WSL T3 直连派活与交付回归测试（年轮 ref）。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from hakoniwa import confirm_cards as butler_items, nijika_bridge, streams, t3_dispatch
from hakoniwa.seal import Sealer

ROOT = Path(__file__).resolve().parents[1]


class _FakeLoop:
    """模拟真实 LoopClient.event(...) 接口，确保不会再发生 .emit() 不存在被静默吞掉的事故。"""

    def __init__(self, routed: list[str] | None = None) -> None:
        self.events: list[tuple[str, str, dict[str, Any]]] = []
        self.routed = ["能力表 · 独立发布仓合并撤回清理"] if routed is None else routed

    async def event(self, *, id: str, type: str, subject: str, summary: str, detail: str) -> dict[str, Any]:
        payload = json.loads(detail)
        self.events.append((type, id, payload))
        return {"event": len(self.events), "routed": self.routed}


def test_t3_scripts_syntax_and_physical_safety_floor():
    for rel in ("deploy/hands/t3-run.sh", "deploy/hands/t3-release.sh", "deploy/hands/install.sh"):
        p = ROOT / rel
        assert p.is_file(), rel
        r = subprocess.run(["bash", "-n", str(p)], capture_output=True, text=True)
        assert r.returncode == 0, f"{rel}: {r.stderr}"
    rel_src = (ROOT / "deploy/hands/t3-release.sh").read_text(encoding="utf-8")
    assert 'gate apply hakoniwa' in rel_src   # 经 deploy-gate 跑上传的那一版 deploy/apply.sh
    assert "release-lock.sh" in rel_src

    # 物理红线判定：煤炉生产 / auth.py / DROP TABLE 必须拦截自动合入
    assert t3_dispatch.detect_sensitivity("煤炉管家", ["app.py"])[0] is True
    assert t3_dispatch.detect_sensitivity("箱庭", ["hakoniwa/auth.py"])[0] is True
    assert t3_dispatch.detect_sensitivity("箱庭", ["hakoniwa/music.py"], diff_stat="DROP TABLE users")[0] is True
    assert t3_dispatch.detect_sensitivity("箱庭", ["hakoniwa/music.py"])[0] is False


@pytest.mark.asyncio(loop_scope="session")
async def test_deliverable_lifecycle_auto_merge_redline_revise_revert_and_active_t3(pool, clean):
    lp = _FakeLoop()
    async with pool.acquire() as c:
        # 1) 非敏感自有项目纯界面低风险过零跳过测试 + 真页确认 → 自动触发 t3-release
        d1 = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "t3-ev-1",
                "project": "箱庭",
                "title": "调音乐切歌按钮间距",
                "summary": "已修复并过 12 项测试",
                "branch": "nijika/t3-ev-1",
                "head_sha": "11" * 20,
                "files_changed": ["hakoniwa/static/space/space-music.css"],
                "diff": "diff --git a/hakoniwa/static/space/space-music.css b/hakoniwa/static/space/space-music.css\n@@ -1,2 +1,2 @@\n .m-bar {\n-  gap: 6px;\n+  gap: 10px;\n }\n",
                "test_passed": 12,
                "test_skipped": 0,
                "test_failed": 0,
                "page_verified": True,
                "t3_thread_id": "thr-001",
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d1["state"] == "merging" and d1["t3_thread_id"] == "thr-001"
        assert lp.events[-1][0] == "butler.dev.merge" and lp.events[-1][2]["action"] == "merge"

        # 2) release_result 回来标记 deployed，再测试一键撤回 revert
        dep = await t3_dispatch.handle_dev_report_payload(
            c,
            {"kind": "release_result", "deliverable_id": d1["id"], "outcome": "deployed", "deployed_sha": "abc12345"},
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert dep["state"] == "deployed"
        # 2b) skip_auto_merge=True（自进化流水线同步掌控上线与终验）：登记交付单但不发重复自动合并事件
        ev_before = len(lp.events)
        d_se = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "evolve-sync-1",
                "origin": "self-evolve",
                "project": "箱庭",
                "title": "[自进化] 修按钮",
                "summary": "已修复",
                "branch": "evolve/hakoniwa-1",
                "files_changed": ["hakoniwa/music.py"],
                "test_passed": 3,
                "test_skipped": 0,
                "test_failed": 0,
                "skip_auto_merge": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_se["state"] == "ready_unreviewed" and d_se["awaiting"] is False and len(lp.events) == ev_before and dep["can_revert"] is True
        assert await t3_dispatch.count_awaiting(c) == 0
        d_se_disc = await t3_dispatch.handle_dev_report_payload(
            c,
            {"kind": "release_result", "deliverable_id": d_se["id"], "outcome": "discarded", "summary": "自进化第 2 轮止损自动收口"},
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d_se_disc["state"] == "discarded"
        rev = await t3_dispatch.revert_deliverable(c, d1["id"], actor="owner", reason="先退回", loop_client=lp)
        assert rev["state"] == "reverting" and lp.events[-1][0] == "butler.dev.revert" and lp.events[-1][2]["action"] == "revert"

        # 3) 生产红线（煤炉管家）绝不自动合并，留在 ready 等用户点头；用户退回重改透传原 t3_thread_id
        d2 = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "t3-ev-2",
                "project": "煤炉管家",
                "title": "改煤炉定价",
                "summary": "改了定价公式",
                "branch": "nijika/t3-ev-2",
                "files_changed": ["pricing.py"],
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
                "t3_thread_id": "thr-002",
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d2["state"] == "ready_unreviewed" and d2["is_sensitive"] is True and d2["awaiting"] is True
        assert (await t3_dispatch.awaiting_by_project(c)).get("煤炉管家") == 1
        rv = await t3_dispatch.revise_deliverable(c, d2["id"], feedback="把上限再调低一点", actor="owner", loop_client=lp)
        assert rv["state"] == "revising" and lp.events[-1][0] == "butler.dispatch.worktree-revise"
        assert lp.events[-1][2]["t3_thread_id"] == "thr-002"

        # 4) 丢弃收口
        disc = await t3_dispatch.discard_deliverable(c, d2["id"], actor="owner", reason="先不用")
        assert disc["state"] == "discarded"

        # 5) 活跃 T3 会话软提示（忽略自动派活会话，仅提醒人工活跃会话）
        await t3_dispatch.save_t3_active_threads(
            c,
            host="macbook",
            threads=[
                {"thread_id": "u1", "title": "修前端样式", "project": "hakoniwa", "branch": "feat/ui"},
                {"thread_id": "a1", "title": "虹夏派活 · 自动单", "project": "hakoniwa", "branch": "nijika/a1"},
            ],
            actor="probe",
        )
        conflicts = await t3_dispatch.find_conflicting_t3_threads(c, project="箱庭")
        assert [x["thread_id"] for x in conflicts] == ["u1"]


@pytest.mark.asyncio(loop_scope="session")
async def test_stall_sweep_retries_merge_then_wakes_nijika_and_links_item(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    lp = _FakeLoop()
    async with pool.acquire() as c:
        # 1) 派活与交付单按 event_id 自动关联，不再割裂成两条卡死项
        item_id = await butler_items.create(
            c, sealer, run_id=None, key="dispatch:drive-fix", mode="done", kind="派活",
            title="修云盘大文件续传", why="",
            action={"type": "dispatch", "project": "箱庭", "task": "修大文件", "to": "t3-wsl", "mode": "worktree_dev"},
            status="accepted", exec_={"state": "sent", "event_id": "ev-drive-fix", "hand": "t3-wsl", "project": "箱庭"},
        )
        d = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "ev-drive-fix",
                "project": "箱庭",
                "title": "修云盘大文件续传",
                "branch": "nijika/drive-fix",
                "head_sha": "22" * 20,
                "files_changed": ["hakoniwa/static/space/space.css"],
                "diff": "diff --git a/hakoniwa/static/space/space.css b/hakoniwa/static/space/space.css\n@@ -1,2 +1,2 @@\n .bar {\n-  gap: 6px;\n+  gap: 8px;\n }\n",
                "test_passed": 20,
                "test_skipped": 0,
                "test_failed": 0,
                "page_verified": True,
            },
            actor="cli:dev-report",
            loop_client=lp,
            sealer=sealer,
        )
        assert d["item_id"] == item_id and d["state"] == "merging"
        # 2) 模拟上线停滞超过 25 分钟：第一轮清扫自动重试合并一次
        await c.execute("UPDATE dev_deliverables SET updated_at = now() - interval '40 minutes' WHERE id=$1", d["id"])
        res1 = await t3_dispatch.sweep_stalled_dispatches(c, sealer=sealer, loop_client=lp, bridge=nijika_bridge)
        assert res1["retried"] == 1 and res1["failed"] == 0
        assert lp.events[-1][0] == "butler.dev.merge" and lp.events[-1][2]["attempt"] == 2
        # 3) 重试后仍停滞超过 25 分钟：标为 failed 并唤醒虹夏（入 nijika_inbox）去重做或向用户汇报
        await c.execute("UPDATE dev_deliverables SET updated_at = now() - interval '40 minutes' WHERE id=$1", d["id"])
        await c.execute("INSERT INTO nijika_bridge_state(id, host, last_seen_at) VALUES (1, 'wsl', now()) ON CONFLICT (id) DO UPDATE SET last_seen_at=now()")
        res2 = await t3_dispatch.sweep_stalled_dispatches(c, sealer=sealer, loop_client=lp, bridge=nijika_bridge)
        assert res2["failed"] == 1 and res2["notified"] >= 1
        st = await c.fetchval("SELECT state FROM dev_deliverables WHERE id=$1", d["id"])
        assert st == "failed"
        inbox_cnt = await c.fetchval("SELECT count(*) FROM nijika_inbox WHERE task_kind='hand_callback'")
        assert inbox_cnt >= 1

        # 4) 中台无规则接单（routed=[]）时绝不静默假装进入 merging，立刻回滚状态报错
        bad_lp = _FakeLoop(routed=[])
        d_bad = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "ev-no-route",
                "project": "箱庭",
                "title": "无路由测试",
                "branch": "nijika/no-route",
                "head_sha": "33" * 20,
                "files_changed": ["hakoniwa/static/space/space.css"],
                "diff": "diff --git a/hakoniwa/static/space/space.css b/hakoniwa/static/space/space.css\n@@ -1,2 +1,2 @@\n .bar {\n-  gap: 4px;\n+  gap: 8px;\n }\n",
                "test_passed": 5,
                "test_skipped": 0,
                "test_failed": 0,
                "page_verified": True,
            },
            actor="cli:dev-report",
            loop_client=bad_lp,
            sealer=sealer,
        )
        assert d_bad["state"] == "failed" and d_bad["awaiting"] is False and "没有规则接" in d_bad["status_reason"]


@pytest.mark.asyncio(loop_scope="session")
async def test_conflict_never_awaits_owner_and_auto_revises_with_sse(pool, clean):
    streams.clear_space_events()
    lp = _FakeLoop()
    async with pool.acquire() as c:
        d = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "ev-conflict-auto-1",
                "project": "箱庭",
                "title": "修台面小气泡定位",
                "branch": "nijika/conflict-auto-1",
                "head_sha": "44" * 20,
                "files_changed": ["hakoniwa/static/space/space.css"],
                "diff": "diff --git a/hakoniwa/static/space/space.css b/hakoniwa/static/space/space.css\n@@ -1,2 +1,2 @@\n .tip {\n-  margin-top: 4px;\n+  margin-top: 8px;\n }\n",
                "test_passed": 8,
                "test_skipped": 0,
                "test_failed": 0,
                "page_verified": True,
                "t3_thread_id": "thr-rebase-1",
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert d["state"] == "merging"
        # 第 1、2 次合并遇到冲突：自动退回原 T3 会话 rebase 重做，绝不进入等你定
        for expected_round in (1, 2):
            r_conf = await t3_dispatch.handle_dev_report_payload(
                c,
                {
                    "kind": "release_result",
                    "deliverable_id": d["id"],
                    "outcome": "conflict_blocked",
                    "summary": "与最新 main 存在改动冲突，已转后台自动对齐重做",
                },
                actor="cli:dev-report",
                loop_client=lp,
            )
            assert r_conf["state"] == "revising" and r_conf["awaiting"] is False
            assert await t3_dispatch.count_awaiting(c) == 0
            ev_type, _, ev_payload = lp.events[-1]
            assert ev_type == "butler.dispatch.worktree-revise"
            assert ev_payload["t3_thread_id"] == "thr-rebase-1" and ev_payload["revise_round"] == expected_round

        # 超过 2 轮自动对齐上限后：停在 conflict_blocked 交后台/虹夏排查，仍绝不塞进「等你定」弹窗，且不再死循环重派
        ev_cnt = len(lp.events)
        r_stop = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "release_result",
                "deliverable_id": d["id"],
                "outcome": "conflict_blocked",
                "summary": "与最新 main 仍冲突",
            },
            actor="cli:dev-report",
            loop_client=lp,
        )
        assert r_stop["state"] == "conflict_blocked" and r_stop["awaiting"] is False
        assert await t3_dispatch.count_awaiting(c) == 0
        assert len(lp.events) == ev_cnt

        # 实时 SSE 广播：交付状态流转必须发出 deliverables 集合变更事件，前端无需手动刷新即可撤下旧卡
        recent = streams.recent_space_events(limit=20)
        deliv_events = [e for e in recent if e["event"] == "resource_changed" and e["data"].get("collection") == "deliverables"]
        assert deliv_events and deliv_events[-1]["data"]["id"] == d["id"] and deliv_events[-1]["data"]["state"] == "conflict_blocked"

        # 非敏感自进化单停滞在 merging 时：清扫直接标为 discarded 收口，不唤醒虹夏、不上台面
        ev_id = await c.fetchval(
            """INSERT INTO dev_deliverables(event_id, origin, project, title, state, is_sensitive, updated_at)
               VALUES ('evolve-stalled-1', 'self-evolve', '箱庭', '[自进化] 卡住的后台单', 'merging', FALSE, now() - interval '40 minutes')
               RETURNING id"""
        )
        sw = await t3_dispatch.sweep_stalled_dispatches(c, sealer=None, loop_client=None, bridge=None)
        assert sw["failed"] >= 1 and sw["notified"] == 0
        assert await c.fetchval("SELECT state FROM dev_deliverables WHERE id=$1", ev_id) == "discarded"
