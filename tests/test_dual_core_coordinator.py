"""Step 6 Phase 1：双核自治执行闭环（虹夏接意图 + Kettu 总控闭环执行）协议与工坊主链回归测试。

覆盖清单：
1. AutonomyPolicy 校验、三档位默认能力边界、readonly_audit 强约束、非法值拒止；
2. 4 条不可逾越硬红线（HARD_STOP_REDLINES）永不可被外部参数移除或绕过；
3. compile_coordinator_brief / parse_milestone_report / format_companion_handoff 正反例与噪音屏蔽；
4. workshop_kettu / workshop_delivery / t3_workspace 派单向后兼容 + autonomous_standard 协议注入 + 里程碑回执提炼；
5. 纯标准库 AST 守门、SOP 文档完备性校验，以及 t3_dispatch.py 零改动红线核验。
"""

from __future__ import annotations

import ast
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from hakoniwa import coordinator_protocol as cp
from hakoniwa import t3_workspace, workshop_delivery, workshop_kettu, workshop_state
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer

ROOT = Path(__file__).resolve().parents[1]


# ---------- 1. AutonomyPolicy 与硬红线守门 ----------


def test_autonomy_policy_validation_and_tier_capabilities():
    default_pol = cp.build_autonomy_policy()
    assert default_pol.level == "supervised"
    assert default_pol.allow_write is True
    assert default_pol.allow_worktree_split is False
    assert default_pol.allow_serial_deploy is False
    assert default_pol.is_autonomous is False
    assert default_pol.is_readonly is False

    auto_pol = cp.build_autonomy_policy(
        "autonomous_standard",
        redlines=["零 DB 迁移", "不碰 mail* 模块"],
        max_parallel_workers=12,
    )
    assert auto_pol.level == "autonomous_standard"
    assert auto_pol.allow_write is True
    assert auto_pol.allow_worktree_split is True
    assert auto_pol.allow_serial_deploy is True
    assert auto_pol.max_parallel_workers == 8  # 上限夹紧
    assert auto_pol.is_autonomous is True
    assert auto_pol.extra_redlines == ("零 DB 迁移", "不碰 mail* 模块")

    ro_pol = cp.AutonomyPolicy(
        level="readonly_audit",
        allow_write=True,
        allow_worktree_split=True,
        allow_serial_deploy=True,
    )
    assert ro_pol.is_readonly is True
    assert ro_pol.allow_write is False
    assert ro_pol.allow_worktree_split is False
    assert ro_pol.allow_serial_deploy is False

    # supervised 即使强传 allow_serial_deploy=True 也被强制关停
    sup_pol = cp.AutonomyPolicy(level="supervised", allow_serial_deploy=True)
    assert sup_pol.allow_serial_deploy is False

    # to_dict / from_dict 往返保真
    restored = cp.AutonomyPolicy.from_dict(auto_pol.to_dict())
    assert restored == auto_pol

    with pytest.raises(ValueError, match="autonomy_level"):
        cp.build_autonomy_policy("yolo_full_root")


def test_hard_stop_redlines_cannot_be_removed_or_bypassed():
    expected_codes = {
        "delete_production_data",
        "expand_external_permissions",
        "production_cutover_window",
        "deploy_failure_manual_rollback",
    }
    assert cp.HARD_STOP_REDLINE_CODES == expected_codes
    assert len(cp.HARD_STOP_REDLINES) == 4

    # 无论传空、传试图清空或仅传重复 code，4 条硬红线始终置顶且完整保留
    for extra in (None, [], "", ["delete_production_data"], ["只读不改主仓"]):
        merged = cp.enforce_hard_redlines(extra)
        assert merged[:4] == cp.HARD_STOP_REDLINE_TEXTS
        for code in expected_codes:
            assert any(f"[{code}]" in line for line in merged)

    for lvl in cp.AUTONOMY_LEVELS:
        pol = cp.build_autonomy_policy(lvl, redlines=[])
        assert pol.effective_redlines[:4] == cp.HARD_STOP_REDLINE_TEXTS


# ---------- 2. compile_coordinator_brief & parse_milestone_report ----------


def test_compile_coordinator_brief_positive_and_negative():
    with pytest.raises(ValueError, match="goal"):
        cp.GoalBrief(goal="   ")

    auto_prompt = cp.compile_coordinator_brief(
        goal="完成 Step 6 双核自治执行闭环 Phase 1 落地",
        project="箱庭",
        title="Step 6 双核编排",
        autonomy_level="autonomous_standard",
        acceptance_criteria=["lint-imports 3/3 kept", "新增双核测试全绿"],
        redlines="零 DB 迁移\n严禁改动 t3_dispatch.py",
        context_notes="Mail 正在另一 worktree 并行推进",
    )
    assert "【箱庭双核总控契约 · 箱庭】" in auto_prompt
    assert "autonomous_standard" in auto_prompt
    assert "独立 git worktree" in auto_prompt
    assert "deploy/push.sh --sync-oci" in auto_prompt
    assert "过滤吹毛求疵" in auto_prompt
    assert "lint-imports 3/3 kept" in auto_prompt
    assert "零 DB 迁移" in auto_prompt
    assert "严禁改动 t3_dispatch.py" in auto_prompt
    assert cp.REPORT_START_MARKER in auto_prompt
    assert cp.REPORT_END_MARKER in auto_prompt
    for code in cp.HARD_STOP_REDLINE_CODES:
        assert f"[{code}]" in auto_prompt

    sup_prompt = cp.compile_coordinator_brief(goal="修一个小文案", autonomy_level="supervised")
    assert "supervised（单步受控推进）" in sup_prompt
    assert "严禁擅自推送远端或执行 `deploy/push.sh`" in sup_prompt

    ro_prompt = cp.compile_coordinator_brief(goal="审计音乐模块耦合", autonomy_level="readonly_audit")
    assert "readonly_audit（纯只读调研与审计）" in ro_prompt
    assert "严禁修改任何文件" in ro_prompt


def test_parse_milestone_report_and_companion_handoff_filters_log_noise():
    noisy_logs = "\n".join(f"[DEBUG 12:00:{i:02d}] verbose gcc/pytest trace line {i} ..." for i in range(40))
    payload_wave = {
        "kind": "wave_completed",
        "summary": "Wave 29 Music PR 3 已上线并完成四端校验",
        "completed_waves": ["Wave 29: Music PR 3"],
        "commits": ["309b72b6", "not-a-sha"],
        "tests_passed": 268,
        "tests_failed": 0,
        "next_step": "启动 Step 6 Phase 1",
    }
    raw_text = (
        f"{noisy_logs}\n"
        f"{cp.REPORT_START_MARKER}\n```json\n{json.dumps(payload_wave, ensure_ascii=False)}\n```\n{cp.REPORT_END_MARKER}\n"
    )
    report = cp.parse_milestone_report(raw_text)
    assert report is not None
    assert report.kind == "wave_completed"
    assert report.commits == ("309b72b6",)
    assert report.tests_passed == 268 and report.tests_failed == 0
    assert report.needs_owner_decision is False

    handoff = cp.format_companion_handoff(report)
    assert "【波次完成】Wave 29 Music PR 3 已上线并完成四端校验" in handoff
    assert "268 通过 / 0 失败" in handoff
    assert "309b72b6" in handoff
    assert "[DEBUG 12:00:" not in handoff

    # 多块出现时取最后一个合法块（含红线拍板场景）
    redline_payload = {
        "kind": "redline_decision",
        "summary": "检测到需执行生产切主停写窗口，已停机等待本人拍板",
        "redline_code": "production_cutover_window",
        "decision_needed": "是否批准今晚 02:00 开启 3 分钟只读切主窗口？",
        "decision_options": ["批准今晚 02:00", "延后到周末"],
    }
    multi_text = (
        f"{cp.REPORT_START_MARKER}\n{{broken json\n{cp.REPORT_END_MARKER}\n"
        f"{cp.REPORT_START_MARKER}\n{json.dumps(payload_wave, ensure_ascii=False)}\n{cp.REPORT_END_MARKER}\n"
        f"{cp.REPORT_START_MARKER}\n{json.dumps(redline_payload, ensure_ascii=False)}\n{cp.REPORT_END_MARKER}\n"
    )
    rl_report = cp.parse_milestone_report(multi_text)
    assert rl_report is not None
    assert rl_report.needs_owner_decision is True
    assert rl_report.redline_code == "production_cutover_window"
    rl_handoff = rl_report.to_companion_summary()
    assert "【红线拍板】" in rl_handoff
    assert "禁止擅自触发生产切主停写窗口" in rl_handoff
    assert "批准今晚 02:00 / 延后到周末" in rl_handoff

    # 兼容末行裸 JSON 与 workshop_delivery 回执
    bare = 'lots of stdout\n{"result":"ready","base":"' + "a" * 40 + '","head":"' + "b" * 40 + '","evidence":"80 passed"}'
    bare_rep = cp.parse_milestone_report(bare)
    assert bare_rep is not None and bare_rep.kind == "completed" and bare_rep.summary == "80 passed"

    # 纯噪音 / 非法 JSON / 空文本安全返回 None
    assert cp.parse_milestone_report("") is None
    assert cp.parse_milestone_report(noisy_logs) is None
    assert cp.parse_milestone_report(f"{cp.REPORT_START_MARKER}\nnot json\n{cp.REPORT_END_MARKER}") is None
    assert cp.parse_milestone_report('{"kind":"unknown_kind","summary":"nope"}') is None


# ---------- 3. 工坊派单向后兼容 + autonomous_standard 注入 + 里程碑提炼 ----------


@pytest.mark.asyncio
async def test_workshop_kettu_start_backward_compat_and_autonomous_injection(monkeypatch):
    workshop_kettu.reset_bridge_state()
    workshop_kettu._sync_snapshot({"threads": [], "agents": [], "projects": []})

    rpc_calls: list[tuple[str, dict[str, Any]]] = []

    async def _fake_rpc(action: str, payload: dict[str, Any], *, timeout: float = 25.0, **_kw: Any) -> dict[str, Any]:
        del timeout, _kw
        rpc_calls.append((action, dict(payload)))
        return {"thread_id": f"kettu-t-{len(rpc_calls)}", "agent": "antigravity", "model": "gemini-4-hydrogen"}

    monkeypatch.setattr(workshop_kettu, "rpc_call", _fake_rpc)
    monkeypatch.setattr(workshop_kettu.http_core, "audit", AsyncMock())
    monkeypatch.setattr(workshop_kettu.streams, "publish_space_event", lambda *a, **kw: None)

    st = SimpleNamespace(
        settings=SimpleNamespace(workshop_kettu_enabled=True),
        pool=None,
        sealer=Sealer(""),
    )
    who = Principal("key", "nijika", frozenset({"nijika", "read", "write", "sealed"}))

    async def _capsule(_st, _proj, _goal, include_concerns=True):
        return ""

    async def _observe(_st):
        return {"suggestions": {}}

    # ① 默认调用（未传新参数）：100% 保持原 prompt 与原返回结构
    res_legacy = await workshop_kettu.try_nijika_op(
        st,
        who,
        act="start",
        thread_id="",
        environment="kettu-studio",
        project="箱庭",
        prompt="检查一下首页样式",
        message="",
        title="首页样式",
        worktree=True,
        provider="",
        model="",
        action="",
        value="",
        inject_capsule=False,
        relayed_consent_ctx=None,
        turn_meta={"task_id": 101},
        is_bg=False,
        canon_project_fn=lambda p: p,
        resolve_chat_fn=AsyncMock(return_value=None),
        capsule_fn=_capsule,
        notify_fn=lambda _tid: None,
        observe=_observe,
    )
    assert res_legacy is not None and res_legacy["ok"] is True
    assert "coordinator_protocol" not in res_legacy
    assert "autonomy_level" not in res_legacy
    assert rpc_calls[-1][1]["prompt"] == "检查一下首页样式"

    # ② 传入 autonomy_level="autonomous_standard"：自动编译注入总控契约、验收口径与硬红线
    res_auto = await workshop_kettu.try_nijika_op(
        st,
        who,
        act="start",
        thread_id="",
        environment="kettu-studio",
        project="箱庭",
        prompt="推进 Step 6 双核自治执行闭环",
        message="",
        title="Step 6 总控",
        worktree=True,
        provider="",
        model="",
        action="",
        value="",
        inject_capsule=False,
        relayed_consent_ctx=None,
        turn_meta={"task_id": 102},
        is_bg=False,
        canon_project_fn=lambda p: p,
        resolve_chat_fn=AsyncMock(return_value=None),
        capsule_fn=_capsule,
        notify_fn=lambda _tid: None,
        observe=_observe,
        autonomy_level="autonomous_standard",
        redlines=["零 DB 迁移"],
        acceptance_criteria=["lint-imports 3/3 kept", "单测全绿"],
    )
    assert res_auto is not None and res_auto["ok"] is True
    assert res_auto["autonomy_level"] == "autonomous_standard"
    assert res_auto["coordinator_protocol"] is True
    sent_prompt = rpc_calls[-1][1]["prompt"]
    assert "【箱庭双核总控契约 · 箱庭】" in sent_prompt
    assert "deploy/push.sh --sync-oci" in sent_prompt
    assert "零 DB 迁移" in sent_prompt
    assert "lint-imports 3/3 kept" in sent_prompt
    assert cp.REPORT_START_MARKER in sent_prompt

    # ③ 非法 autonomy_level 立即拒止，不触发 RPC
    calls_before = len(rpc_calls)
    res_bad = await workshop_kettu.try_nijika_op(
        st,
        who,
        act="start",
        thread_id="",
        environment="kettu-studio",
        project="箱庭",
        prompt="无效级别测试",
        message="",
        title="",
        worktree=True,
        provider="",
        model="",
        action="",
        value="",
        inject_capsule=False,
        relayed_consent_ctx=None,
        turn_meta={},
        is_bg=False,
        canon_project_fn=lambda p: p,
        resolve_chat_fn=AsyncMock(return_value=None),
        capsule_fn=_capsule,
        notify_fn=lambda _tid: None,
        observe=_observe,
        autonomy_level="unlimited_god_mode",
    )
    assert res_bad is not None and res_bad["ok"] is False
    assert "autonomy_level" in res_bad["error"]
    assert len(rpc_calls) == calls_before


@pytest.mark.asyncio
async def test_patrol_and_read_extract_structured_milestone_over_noisy_logs(monkeypatch):
    workshop_kettu.reset_bridge_state()
    now_iso = datetime.now(timezone.utc).isoformat()
    workshop_kettu._sync_snapshot({
        "threads": [{
            "thread_id": "coord-t1",
            "status": "completed",
            "title": "Step 6 总控",
            "project": "箱庭",
            "updated_at": now_iso,
        }],
        "agents": [],
        "projects": [],
    })

    noisy_reply = (
        "RAW_TERMINAL_NOISE_LINE_1\n"
        "RAW_TERMINAL_NOISE_LINE_2\n"
        f"{cp.REPORT_START_MARKER}\n"
        + json.dumps({
            "kind": "redline_decision",
            "summary": "发布阶段健康检查异常，已停机待人工确认回滚策略",
            "completed_waves": ["Wave 30: Step 6 Phase 1"],
            "commits": ["a1b2c3d4"],
            "tests_passed": 95,
            "tests_failed": 0,
            "redline_code": "deploy_failure_manual_rollback",
            "decision_needed": "确认是否执行回滚到 309b72b6",
            "decision_options": ["立即回滚", "保留现场排查"],
        }, ensure_ascii=False)
        + f"\n{cp.REPORT_END_MARKER}"
    )

    detail_payload = {
        "meta": {
            "thread_id": "coord-t1",
            "environment_id": workshop_kettu.ENV_ID,
            "status": "completed",
            "latest_run_id": "run-9",
            "title": "Step 6 总控",
            "project": "箱庭",
        },
        "messages": [{"role": "assistant", "text": noisy_reply}],
        "pending_requests": [],
        "git": {"files_changed": ["hakoniwa/coordinator_protocol.py"]},
    }

    async def _fake_read_detail(tid: str, *, include_diff: bool = True, max_messages: int = 60) -> dict[str, Any]:
        return detail_payload

    monkeypatch.setattr(workshop_kettu, "read_detail", _fake_read_detail)
    monkeypatch.setattr(workshop_kettu, "rpc_call", AsyncMock(return_value=detail_payload))

    class _DummyPool:
        class _Ctx:
            async def __aenter__(self):
                return SimpleNamespace()

            async def __aexit__(self, *args):
                return False

        def acquire(self):
            return self._Ctx()

    fake_watches = {
        f"{workshop_kettu.ENV_ID}:coord-t1": {
            "env_id": workshop_kettu.ENV_ID,
            "env_label": workshop_kettu.ENV_LABEL,
            "thread_id": "coord-t1",
            "project": "箱庭",
            "title": "Step 6 总控",
            "rev": 1,
        }
    }
    monkeypatch.setattr(workshop_state, "_load_nijika_watches", AsyncMock(return_value=fake_watches))

    captured_wake: list[dict[str, Any]] = []

    async def _fake_wake(st, **kwargs):
        captured_wake.append(kwargs)
        return True

    st = SimpleNamespace(settings=SimpleNamespace(workshop_kettu_enabled=True), pool=_DummyPool(), sealer=Sealer(""))
    woken = await workshop_kettu.patrol_direct_watches(st, wake=_fake_wake)
    assert woken == 1 and len(captured_wake) == 1
    assert "【红线拍板】" in captured_wake[0]["summary"]
    assert "RAW_TERMINAL_NOISE" not in captured_wake[0]["detail_excerpt"]
    assert "确认是否执行回滚到 309b72b6" in captured_wake[0]["detail_excerpt"]

    # status 同样返回结构化 milestone 与 milestone_summary
    who = Principal("key", "nijika", frozenset({"nijika", "read", "write", "sealed"}))
    st_res = await workshop_kettu.try_nijika_op(
        st,
        who,
        act="status",
        thread_id="coord-t1",
        environment=workshop_kettu.ENV_ID,
        project="箱庭",
        prompt="",
        message="",
        title="",
        worktree=True,
        provider="",
        model="",
        action="",
        value="",
        inject_capsule=False,
        relayed_consent_ctx=None,
        turn_meta={},
        is_bg=False,
        canon_project_fn=lambda p: p,
        resolve_chat_fn=AsyncMock(return_value=None),
        capsule_fn=AsyncMock(return_value=""),
        notify_fn=lambda _tid: None,
        observe=AsyncMock(return_value={}),
    )
    assert st_res is not None and st_res["ok"] is True
    assert st_res["milestone"]["redline_code"] == "deploy_failure_manual_rollback"
    assert "【红线拍板】" in st_res["milestone_summary"]

    # t3_workspace.nijika_t3_op(op="read") 同样提炼 milestone
    monkeypatch.setattr(t3_workspace, "_is_unattended_bg_turn", AsyncMock(return_value=False))
    monkeypatch.setattr(t3_workspace, "_focused_t3_thread", AsyncMock(return_value={}))
    monkeypatch.setattr(t3_workspace, "_read_thread_unified", AsyncMock(return_value=detail_payload))
    read_res = await t3_workspace.nijika_t3_op(
        st, who, op="read", thread_id="coord-t1", environment=workshop_kettu.ENV_ID,
    )
    assert read_res["ok"] is True
    assert read_res["milestone"]["needs_owner_decision"] is True
    assert "RAW_TERMINAL_NOISE" not in read_res["milestone_summary"]


def test_workshop_delivery_initial_and_instruction_compat_and_injection():
    from hakoniwa import seal

    sealer = Sealer(seal.new_key())
    legacy = workshop_delivery.initial(sealer, 101, "修复按钮间距", "req-1", "箱庭")
    assert "coordinator" not in legacy
    legacy_inst = workshop_delivery.instruction(legacy, sealer)
    assert legacy_inst.startswith("用户目标：修复按钮间距\n")
    assert "【箱庭双核总控契约" not in legacy_inst

    auto_d = workshop_delivery.initial(
        sealer,
        102,
        "推进音乐模块解耦",
        "req-2",
        "箱庭",
        autonomy_level="autonomous_standard",
        redlines=["零 DB 迁移"],
        acceptance_criteria=["lint-imports 3/3 kept"],
    )
    assert auto_d["coordinator"]["autonomy_level"] == "autonomous_standard"
    auto_inst = workshop_delivery.instruction(auto_d, sealer)
    assert "【箱庭双核总控契约 · 箱庭】" in auto_inst
    assert "零 DB 迁移" in auto_inst
    assert "lint-imports 3/3 kept" in auto_inst
    assert "git rev-parse HEAD" in auto_inst
    assert '"result":"ready"' in auto_inst


# ---------- 4. 架构纯洁性、文档与 t3_dispatch 零改动守门 ----------


def test_coordinator_protocol_is_stdlib_only_and_sop_and_t3_dispatch_intact():
    proto_path = ROOT / "hakoniwa" / "coordinator_protocol.py"
    tree = ast.parse(proto_path.read_text(encoding="utf-8"), filename=str(proto_path))
    stdlib = set(sys.stdlib_module_names)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                assert top in stdlib, f"coordinator_protocol.py 仅允许标准库导入，发现：{alias.name}"
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "coordinator_protocol.py 禁止相对导入内部模块"
            top = (node.module or "").split(".")[0]
            assert top in stdlib, f"coordinator_protocol.py 仅允许标准库导入，发现：{node.module}"

    sop_path = ROOT / "docs" / "skills" / "dual-core-coordinator-sop.md"
    assert sop_path.is_file(), "缺少 docs/skills/dual-core-coordinator-sop.md"
    sop_text = sop_path.read_text(encoding="utf-8")
    for token in (
        "supervised",
        "autonomous_standard",
        "readonly_audit",
        *cp.HARD_STOP_REDLINE_CODES,
        cp.REPORT_START_MARKER,
        "t3_dispatch.transition()",
    ):
        assert token in sop_text, f"dual-core-coordinator-sop.md 缺少关键规范条目：{token}"

    # 确认 t3_dispatch.py 未被本分支改动
    diff_out = subprocess.check_output(
        ["git", "-C", str(ROOT), "diff", "--name-only", "309b72b6", "--", "hakoniwa/t3_dispatch.py"],
        text=True,
    ).strip()
    assert diff_out == "", f"严禁修改 hakoniwa/t3_dispatch.py：{diff_out}"


# ---------- 5. Wave 40：虹夏运行时按需 Skill、Studio 同步清单与极简触发指针 ----------


def _load_runtime_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_nijika_runtime_dual_core_skill_sync_manifest_and_lean_prompt_pointer():
    skill_path = ROOT / "deploy" / "runtime" / "skills" / "dual-core-delegation" / "SKILL.md"
    assert skill_path.is_file(), "缺少按需技能文件 deploy/runtime/skills/dual-core-delegation/SKILL.md"

    skill_text = skill_path.read_text(encoding="utf-8")
    assert skill_text.startswith("---\n")
    assert "name: dual-core-delegation" in skill_text
    assert "description:" in skill_text
    # 体积精炼守门（≤ 3,500 字符），严禁把长篇 SOP 塞进运行时
    assert len(skill_text) <= 3500, f"dual-core-delegation/SKILL.md 过长（{len(skill_text)} 字符 > 3500）"

    # 必须覆盖三档 autonomy_level、派单参数、4 条硬红线 code 与陪伴层回执克制原则
    for required_token in (
        "hakoniwa_nijika_t3",
        "autonomous_standard",
        "supervised",
        "readonly_audit",
        "acceptance_criteria",
        "redlines",
        "milestone_summary",
        "【红线拍板】",
        *cp.HARD_STOP_REDLINE_CODES,
    ):
        assert required_token in skill_text, f"dual-core-delegation/SKILL.md 缺少关键条款：{required_token}"

    # 已被 deploy/studio/sync.py 纳入同步清单且可正常渲染
    sync_mod = _load_runtime_module("studio_sync_dual_core_check", ROOT / "deploy" / "studio" / "sync.py")
    matched = [
        item for item in sync_mod.ITEMS
        if item.src == "skills/dual-core-delegation/SKILL.md"
    ]
    assert len(matched) == 1, "deploy/studio/sync.py ITEMS 未登记 skills/dual-core-delegation/SKILL.md"
    assert matched[0].dest == ".hermes/skills/dual-core-delegation/SKILL.md"
    assert matched[0].mode == 0o644 and matched[0].kind == "text"
    rendered = sync_mod.load_rendered("/srv/xiaoxia-test")
    assert rendered[matched[0]] == skill_text.encode("utf-8")

    # 聊天态按需技能白名单与 ≤2 行极简触发指针（零常驻 Prompt 膨胀、兼容无工具裁剪）
    tb_mod = _load_runtime_module("nijika_turn_blocks_dual_core_check", ROOT / "deploy" / "runtime" / "nijika_turn_blocks.py")
    daemon_mod = _load_runtime_module("nijika_hermes_daemon_dual_core_check", ROOT / "deploy" / "runtime" / "nijika_hermes_daemon.py")

    assert "dual-core-delegation" in tb_mod._XIAOXIA_CHAT_SKILL_ALLOWLIST
    assert daemon_mod.USER_CHAT_AUTONOMY_RULE == tb_mod.USER_CHAT_AUTONOMY_RULE
    rule = daemon_mod.USER_CHAT_AUTONOMY_RULE
    assert "skill_view" not in rule

    pointer_lines = [ln for ln in rule.splitlines() if "dual-core-delegation" in ln]
    assert 1 <= len(pointer_lines) <= 2, f"触发指针必须精简为 1~2 行，当前 {len(pointer_lines)} 行"
    pointer_text = "\n".join(pointer_lines)
    assert len(pointer_text) <= 220, f"常驻触发指针过长（{len(pointer_text)} 字符），违反 Step 1C 低 Token 原则"
    for tok in ("hakoniwa_nijika_t3", "autonomy_level", "milestone_summary", "【红线拍板】"):
        assert tok in pointer_text, f"极简触发指针缺少关键词：{tok}"

    # 严禁把完整硬红线/长协议常驻塞进系统提示或自治规则
    for code in cp.HARD_STOP_REDLINE_CODES:
        assert code not in rule, f"硬红线明细 {code} 应留在按需 Skill 中，不可常驻塞入 USER_CHAT_AUTONOMY_RULE"
    assert cp.REPORT_START_MARKER not in rule
    assert "dual-core-delegation" not in tb_mod.compile_chat_autonomy_rule(has_tools=False)

