"""虹夏本机借算力工具（deploy/runtime/borrow-brain）单元测试。"""

from __future__ import annotations

import importlib.machinery
import importlib.util
from pathlib import Path

import pytest


def _load_mod():
    p = Path(__file__).resolve().parents[1] / "deploy" / "runtime" / "borrow-brain"
    loader = importlib.machinery.SourceFileLoader("borrow_brain_mod", str(p))
    spec = importlib.util.spec_from_loader("borrow_brain_mod", loader)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_unattended_pools_exclude_personal_agy():
    bb = _load_mod()
    assert "agy" not in bb.POOLS
    with pytest.raises(ValueError, match="不支持的算力池"):
        bb.build_command("agy", "check")


def test_build_command_defaults_and_readonly(tmp_path, monkeypatch):
    bb = _load_mod()
    monkeypatch.setattr(bb, "REAL_HOME", tmp_path)

    # Cursor 默认显式走 grok-4.7-xhigh，绝不裸跑 auto 误耗第三方 Claude
    cmd_c, env_c = bb.build_command("cursor", "hello")
    assert env_c["HOME"] == str(tmp_path)
    assert "--model" in cmd_c and cmd_c[cmd_c.index("--model") + 1] == "grok-4.7-xhigh"
    assert "--trust" in cmd_c and "--force" in cmd_c

    cmd_c_ro, _ = bb.build_command("cursor", "hello", readonly=True, json_out=True, session="s1")
    assert "--force" not in cmd_c_ro and "--mode" in cmd_c_ro and "ask" in cmd_c_ro
    assert "--resume" in cmd_c_ro and "s1" in cmd_c_ro and "json" in cmd_c_ro

    # Grok 无头模式与续聊
    cmd_g, _ = bb.build_command("grok", "fix", effort="high", session="g1")
    assert cmd_g[:3] == ["grok", "-p", "fix"] and "--always-approve" in cmd_g and "-r" in cmd_g

    # Devin cloud 模式不传本地 workspace trust 参数
    cmd_dc, _ = bb.build_command("devin-cloud", "big task")
    assert "--cloud" in cmd_dc and "--respect-workspace-trust" not in cmd_dc

    # Devin local 只读模式走 auto 权限
    cmd_dl, _ = bb.build_command("devin", "inspect", readonly=True)
    assert "--respect-workspace-trust" in cmd_dl and "auto" in cmd_dl

    # 输出防爆截断：超长输出截断并指引日志路径，--full 原样返回
    lp = tmp_path / "run.log"
    big = "A" * 2000 + "M" * 5000 + "Z" * 3000
    trimmed = bb.format_output(big, log_path=lp, max_chars=4000, full=False)
    assert len(trimmed) < len(big) and str(lp) in trimmed and trimmed.startswith("A" * 1000) and trimmed.endswith("Z" * 3000)
    assert bb.format_output(big, log_path=lp, max_chars=4000, full=True) == big
