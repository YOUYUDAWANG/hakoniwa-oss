"""Wave I 回归测试：守住前端防御迷宫清除、僵尸遗产退场、评测台修复与脚本诚实报错。"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

from hakoniwa import goal_sync, heart, making_clean, pulse
from hakoniwa.brain import llm, plain, schedule

ROOT = Path(__file__).resolve().parents[1]
SPACE = ROOT / "hakoniwa" / "static" / "space"


def test_retired_zombie_modules_and_scripts_are_gone():
    for rel in (
        "hakoniwa/reach.py",
        "deploy/agent_host_15/soul-persona.md",
        "deploy/agent_host_15/install-exit-gate.sh",
        "deploy/hands/capture-shots.mjs",
        "deploy/hands/nenrin-tests.py",
        "tests/space_control_toggle_unify_audit.mjs",
    ):
        assert not (ROOT / rel).exists(), f"已退役文件不应存在：{rel}"

    assert not hasattr(goal_sync, "inspect_active_goals")
    assert not hasattr(goal_sync, "extract_goal_keywords")
    assert not hasattr(pulse, "detect_empathy_signals")
    assert not hasattr(pulse, "dispatch_empathy_half_step")
    assert not hasattr(heart, "tick")
    assert not hasattr(heart, "salience")
    assert not hasattr(heart, "sense")
    assert not hasattr(schedule, "run_heart")
    assert not hasattr(llm, "ReasoningLeak")
    for stub in ("problems", "card_problems", "reply_problems", "scrub_jargon", "wants_jargon"):
        assert not hasattr(plain, stub), f"已删除的 plain 存根不应残留：{stub}"


def test_making_clean_preserves_hash_numbers():
    out = making_clean.present_making_brief("整理  问题", "今天确认了  和  的根因。")
    assert "" in out["summary"] or "" in out["body"]


def test_space_frontend_has_no_production_test_hooks_or_dead_preview_stub():
    for js in sorted(SPACE.glob("*.js")):
        txt = js.read_text(encoding="utf-8")
        hits = re.findall(r"window\.__hk\w*ForTest", txt)
        assert not hits, f"{js.name} 残留生产测试钩子：{hits}"
    api_txt = (SPACE / "space-api.js").read_text(encoding="utf-8")
    assert "startDeliverablePreview" not in api_txt
    drawer_txt = (SPACE / "workshop-drawer.js").read_text(encoding="utf-8")
    assert "startDeliverablePreview" not in drawer_txt
    assert "renderPreviewWakeupBar" not in drawer_txt
    shell_txt = (SPACE / "space-shell.js").read_text(encoding="utf-8")
    assert "reviewInstance?.holdingDraft" not in shell_txt
    assert "atelierInstance?.holdingDraft" not in shell_txt


def test_evalbench_fixes_removed_repeat_guard_and_s12_false_positive():
    wsl_txt = (ROOT / "evalbench" / "agent_host_15.py").read_text(encoding="utf-8")
    assert "repeat_guard" not in wsl_txt
    assert "studio/gemini-4-carbon(low)" not in wsl_txt
    run_txt = (ROOT / "evalbench" / "run.py").read_text(encoding="utf-8")
    assert "claude-sonnet-5-5" not in run_txt
    scen_txt = (ROOT / "evalbench" / "scenarios.py").read_text(encoding="utf-8")
    assert 'any("dispatch" in t for t in tools)' not in scen_txt


def test_hand_scripts_use_grok_high_and_propagate_failures(tmp_path: Path):
    oci_txt = (ROOT / "deploy" / "hands" / "cursor-cloud_server.sh").read_text(encoding="utf-8")
    assert "grok-4.7-high" in oci_txt and "grok-4.7-low" not in oci_txt

    # agy.sh 遇到非零退出码必须如实返回非零，不再 || true 吞错
    root = tmp_path / "autoloop"
    ctx = root / "worker/runs/agy-1/context.json"
    ctx.parent.mkdir(parents=True)
    ctx.write_text(json.dumps({"events": [{"type": "butler.dispatch.test", "detail": "只读核对", "id": ""}]}))
    fake_agy = tmp_path / "fake-agy.sh"
    fake_agy.write_text("#!/bin/sh\necho partial-err\nexit 5\n")
    fake_agy.chmod(0o755)
    env = dict(os.environ, HOME=str(tmp_path), AGY_BIN=str(fake_agy))
    (tmp_path / ".agent-autoloop" / "hands").mkdir(parents=True)
    r = subprocess.run(
        ["sh", str(ROOT / "deploy" / "hands" / "agy.sh"), "answer", str(ctx)],
        env=env, capture_output=True, text=True,
    )
    assert r.returncode == 5
    assert "退出码 5" in r.stdout
