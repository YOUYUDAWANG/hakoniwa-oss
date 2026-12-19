"""WSL T3 统一多账号顺位调度与记忆冷却池回归测试（2026-11-25）。"""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
HANDS = ROOT / "deploy" / "hands"


def _load_pool():
    spec = importlib.util.spec_from_file_location("t3_pool", HANDS / "t3_pool.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["t3_pool"] = mod
    spec.loader.exec_module(mod)
    return mod


pool_mod = _load_pool()


def test_default_priority_order_matches_user_decision():
    # 2026-12-14 用户决定覆盖 ref：虹夏新派默认且仅路由至已核实的 blue（antigravity_blue），不再溢出其他账号
    cands = pool_mod.resolve_profile_candidates("default", cfg={}, t3_instances={})
    provs = [c.provider for c in cands]
    assert provs == ["antigravity_blue"]
    assert cands[0].model == "gemini-4-neon" and cands[0].options == ("thought_level=high",)

    filtered = pool_mod.resolve_profile_candidates(
        "default",
        cfg={},
        t3_instances={"antigravity_blue": True, "antigravity_hifumi": False, "antigravity": True, "devin": True, "grok": True},
    )
    assert [c.provider for c in filtered] == ["antigravity_blue"]

    disabled_blue = pool_mod.resolve_profile_candidates(
        "default",
        cfg={},
        t3_instances={"antigravity_blue": False, "antigravity_hifumi": True, "antigravity": True, "grok": True},
    )
    assert disabled_blue == []


def test_review_profile_routes_only_to_blue_by_default():
    for prof in ("review", "agy-review", "agy"):
        cands = pool_mod.resolve_profile_candidates(prof, cfg={}, t3_instances={})
        assert [c.provider for c in cands] == ["antigravity_blue"]
        assert cands[0].model == "gemini-4-neon"


def test_parse_reset_seconds_and_classify_real_antigravity_and_codex_errors():
    # 2026-11-25 线上真实 Antigravity 限额文本
    kind, cd, _ = pool_mod.classify_failure(
        "⚠ Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 48m24s."
    )
    assert kind == "quota"
    assert 48 * 60 + 24 <= cd <= 50 * 60

    kind2, cd2, _ = pool_mod.classify_failure("Your workspace is out of credits. Ask your workspace owner to refill.")
    assert kind2 == "quota" and cd2 == 1800

    kind3, cd3, _ = pool_mod.classify_failure("403 TOS_VIOLATION: This service has been disabled in this account.")
    assert kind3 == "auth_blocked" and cd3 == 21600

    now = 1_795_600_000.0
    iso_s = pool_mod.parse_reset_seconds("cooling down until 2026-11-25T10:30:00Z", now_ts=now)
    assert iso_s is None or iso_s >= 120


def test_quota_failover_inspects_thread_show_persists_cooldown_and_recovers(tmp_path: Path):
    sp = tmp_path / "t3-pool.json"
    cp = tmp_path / "t3-pool-config.json"
    clock = {"t": 1_795_600_000.0}
    starts: list[str] = []

    def fake_runner(cmd: list[str], *, input_text: str | None = None, timeout: int = 1080):
        if cmd[1:3] == ["thread", "start"]:
            prov = cmd[cmd.index("--provider") + 1]
            starts.append(prov)
            if prov == "antigravity_blue":
                return subprocess.CompletedProcess(
                    cmd, 1, "", "Thread mcp:fail-blue stopped with status failed: Antigravity stopped this turn because of an error."
                )
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"threadId": f"thr-{prov}", "status": "completed", "reply": f"done by {prov}"}), "")
        if cmd[1:3] == ["thread", "show"] and cmd[3] == "mcp:fail-blue":
            body = {
                "thread": {"threadId": "mcp:fail-blue", "status": "failed", "providerInstanceId": "antigravity_blue"},
                "messages": [{"role": "assistant", "text": "⚠ Individual quota reached. Resets in 48m24s."}],
            }
            return subprocess.CompletedProcess(cmd, 0, json.dumps(body), "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    # 默认策略（2026-12-14）：blue 撞限额后记下精确冷却并直接失败，绝不溢出到 hifumi/hiro；冷却到期自动恢复
    r1 = pool_mod.run_turn(
        tmp_path, "do work", title="任务1", runner=fake_runner, sp=sp, cp=cp, t3_instances={}, now_fn=lambda: clock["t"],
    )
    assert r1["ok"] is False and r1["provider"] == "antigravity_blue"
    assert starts == ["antigravity_blue"]

    # 第 2 次（10 分钟后）：共享冷却生效，直接快速拦截不重复撞墙也不换号
    clock["t"] += 600
    r2 = pool_mod.run_turn(
        tmp_path, "do work 2", title="任务2", runner=fake_runner, sp=sp, cp=cp, t3_instances={}, now_fn=lambda: clock["t"],
    )
    assert r2["ok"] is False and r2.get("error_kind") == "provider_cooling"
    assert starts == ["antigravity_blue"]

    # 第 3 次（55 分钟后冷却到期）：blue 自动恢复执行
    clock["t"] += 3300

    def ok_runner(cmd: list[str], *, input_text: str | None = None, timeout: int = 1080):
        if cmd[1:3] == ["thread", "start"]:
            prov = cmd[cmd.index("--provider") + 1]
            starts.append(prov)
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"threadId": "thr-back", "status": "completed", "reply": "back"}), "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    r3 = pool_mod.run_turn(
        tmp_path, "do work 3", title="任务3", runner=ok_runner, sp=sp, cp=cp, t3_instances={}, now_fn=lambda: clock["t"],
    )
    assert r3["ok"] is True and r3["provider"] == "antigravity_blue"
    assert starts[-1] == "antigravity_blue"


def test_outdated_config_cannot_expand_nijika_while_manual_multi_candidate_failover_still_works(tmp_path: Path):
    sp = tmp_path / "t3-pool.json"
    cp = tmp_path / "t3-pool-config.json"
    cp.write_text(json.dumps({
        "allowed_providers": ["antigravity_hifumi", "acpRegistry_devin"],
        "profiles": {
            "default": [
                {"provider": "antigravity_hifumi", "model": "gemini-4-neon", "options": ["thought_level=high"]},
                {"provider": "acpRegistry_devin", "model": "swe-2-high", "options": ["thought_level=high"]},
            ],
            "manual": [
                {"provider": "antigravity_blue", "model": "gemini-4-neon", "options": ["thought_level=high"]},
                {"provider": "acpRegistry_devin", "model": "swe-2-high", "options": ["thought_level=high"]},
            ],
        },
    }), encoding="utf-8")
    now = 1_795_600_000.0
    pool_mod.record_failure("antigravity_blue", "Individual quota reached. Resets in 30m.", now_ts=now, sp=sp)

    prompts_seen: list[str] = []

    def runner(cmd: list[str], *, input_text: str | None = None, timeout: int = 1080):
        if cmd[1:3] == ["thread", "send"]:
            return subprocess.CompletedProcess(cmd, 1, "", "Thread thr-old stopped with status failed: error")
        if cmd[1:3] == ["thread", "show"] and cmd[3] == "thr-old":
            return subprocess.CompletedProcess(
                cmd, 0, json.dumps({
                    "thread": {"providerInstanceId": "antigravity_blue", "status": "failed"},
                    "messages": [{"role": "assistant", "text": "Individual quota reached. Resets in 40m."}],
                }), "",
            )
        if cmd[1:3] == ["thread", "start"]:
            prov = cmd[cmd.index("--provider") + 1]
            prompts_seen.append(input_text or "")
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"threadId": "thr-devin", "status": "completed", "reply": f"rescued by {prov}"}), "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    # 1) 虹夏模式即使配置文件仍写着 allowed_providers=[hifumi, devin]，也绝不能把旧号或 devin 加入授权
    assert pool_mod.resolve_allowed_providers(pool_mod.load_config(cp)) == ("antigravity_blue",)
    res_nijika = pool_mod.run_turn(
        tmp_path, "继续修完测试", title="续修", thread_id="thr-old",
        allow_new_thread_on_failover=True, runner=runner, sp=sp, cp=cp, t3_instances={}, now_fn=lambda: now + 5,
    )
    assert res_nijika["ok"] is False
    assert res_nijika.get("error_kind") == "provider_cooling"
    assert not prompts_seen

    # 2) 显式手动模式（initiator="manual", profile="manual"）仍保留多候选接力语义
    res_manual = pool_mod.run_turn(
        tmp_path, "继续修完测试", title="手动续修", profile="manual", thread_id="thr-old",
        allow_new_thread_on_failover=True, runner=runner, sp=sp, cp=cp, t3_instances={}, now_fn=lambda: now + 5,
        initiator="manual",
    )
    assert res_manual["ok"] is True
    assert res_manual["provider"] == "acpRegistry_devin"
    assert res_manual["threadId"] == "thr-devin"
    assert prompts_seen and "自动换号接力" in prompts_seen[0]


def test_all_candidates_cooling_fails_fast_without_spamming_t3(tmp_path: Path):
    sp = tmp_path / "t3-pool.json"
    cp = tmp_path / "t3-pool-config.json"
    now = 1_795_600_000.0
    for c in pool_mod.DEFAULT_PROFILES["default"]:
        pool_mod.record_failure(c.provider, "Individual quota reached. Resets in 20m.", now_ts=now, sp=sp)

    called = {"n": 0}

    def should_not_run(cmd: list[str], **_kw: Any):
        called["n"] += 1
        return subprocess.CompletedProcess(cmd, 0, "", "")

    res = pool_mod.run_turn(
        tmp_path, "hi", title="全冷却", runner=should_not_run, sp=sp, cp=cp, t3_instances={}, now_fn=lambda: now + 10,
    )
    assert res["ok"] is False and called["n"] == 0
    assert "冷却" in res["error"]


def test_t3_hand_sh_uses_shared_pool_and_fails_over(tmp_path: Path):
    fake_t3 = tmp_path / "fake-t3"
    fake_t3.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "args = sys.argv[1:]\n"
        "if args[:2] == ['project', 'add']: sys.exit(0)\n"
        "if args[:2] == ['thread', 'start']:\n"
        "    prov = args[args.index('--provider') + 1]\n"
        "    if prov == 'antigravity_blue':\n"
        "        sys.stderr.write('Thread mcp:hand-fail stopped with status failed: error\\n')\n"
        "        sys.exit(1)\n"
        "    print(json.dumps({'threadId': 'thr-other-ok', 'status': 'completed', 'reply': '巡检结论：全部正常'}))\n"
        "    sys.exit(0)\n"
        "if args[:2] == ['thread', 'show']:\n"
        "    print(json.dumps({'thread': {'providerInstanceId': 'antigravity_blue'}, 'messages': [{'role': 'assistant', 'text': 'Individual quota reached. Resets in 15m.'}]}))\n"
        "    sys.exit(0)\n",
        encoding="utf-8",
    )
    fake_t3.chmod(fake_t3.stat().st_mode | stat.S_IXUSR)
    env = dict(os.environ)
    env.update({
        "T3_BIN": str(fake_t3),
        "T3_POOL_PY": str(HANDS / "t3_pool.py"),
        "T3_POOL_STATE": str(tmp_path / "t3-pool.json"),
        "T3_POOL_CONFIG": str(tmp_path / "t3-pool-config.json"),
        "T3_SETTINGS_JSON": str(tmp_path / "no-settings.json"),
        "T3_HANDS_HOME": str(tmp_path / "hands"),
        "T3_SCRATCH_DIR": str(tmp_path / "scratch"),
    })
    r = subprocess.run(["bash", str(HANDS / "t3-hand.sh"), "t3-check", "检查服务健康"], env=env, capture_output=True, text=True)
    assert r.returncode == 1
    assert "没跑成" in r.stdout and "t3-check" in r.stdout
    assert "antigravity_hifumi" not in r.stdout
    st = json.loads((tmp_path / "t3-pool.json").read_text(encoding="utf-8"))
    assert st["providers"]["antigravity_blue"]["cooldown_kind"] == "quota"
    assert "antigravity_hifumi" not in st["providers"]


def test_worktree_failover_detaches_existing_branch_preserving_commit_sha(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@local"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    (repo / "a.txt").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)

    wt1 = tmp_path / "wt1"
    branch = "evolve/hakoniwa-retry"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-b", branch, str(wt1), "main"], check=True, capture_output=True)
    (wt1 / "a.txt").write_text("round1-commit\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(wt1), "commit", "-am", "r1"], check=True, capture_output=True)
    r1_sha = subprocess.check_output(["git", "-C", str(wt1), "rev-parse", "HEAD"], text=True).strip()

    sp = tmp_path / "t3-pool.json"
    cp = tmp_path / "t3-pool-config.json"
    cp.write_text(json.dumps({
        "profiles": {
            "manual": [
                {"provider": "antigravity_blue", "model": "gemini-4-neon", "options": ["thought_level=high"]},
                {"provider": "acpRegistry_devin", "model": "swe-2-high", "options": ["thought_level=high"]},
            ]
        },
    }), encoding="utf-8")
    seen_start: list[list[str]] = []

    def runner(cmd: list[str], *, input_text: str | None = None, timeout: int = 1080):
        if cmd[0] == "git":
            return subprocess.run(cmd, input=input_text, text=True, capture_output=True, timeout=timeout, check=False)
        if cmd[1:3] == ["thread", "send"]:
            return subprocess.CompletedProcess(cmd, 1, "", "Thread thr-1 stopped with status failed: error")
        if cmd[1:3] == ["thread", "show"]:
            return subprocess.CompletedProcess(
                cmd, 0, json.dumps({"thread": {"providerInstanceId": "antigravity_blue"}, "messages": [{"role": "assistant", "text": "Individual quota reached. Resets in 30m."}]}), ""
            )
        if cmd[1:3] == ["thread", "start"]:
            seen_start.append(cmd)
            wt_base = cmd[cmd.index("--worktree") + 1]
            wt_branch = cmd[cmd.index("--branch") + 1]
            wt2 = tmp_path / "wt2"
            r = subprocess.run(["git", "-C", str(repo), "worktree", "add", "-b", wt_branch, str(wt2), wt_base], capture_output=True, text=True)
            assert r.returncode == 0, r.stderr
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"threadId": "thr-2", "status": "completed", "reply": "ok"}), "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    res = pool_mod.run_turn(
        repo, "修测试", title="自进化", project_title="箱庭", profile="manual", thread_id="thr-1",
        worktree_base="main", worktree_branch=branch, allow_new_thread_on_failover=True,
        runner=runner, sp=sp, cp=cp, t3_instances={}, now_fn=lambda: 1_795_600_000.0, initiator="manual",
    )
    assert res["ok"] is True and res["provider"] == "acpRegistry_devin"
    assert seen_start and seen_start[0][seen_start[0].index("--worktree") + 1] == r1_sha
    assert (tmp_path / "wt2" / "a.txt").read_text(encoding="utf-8") == "round1-commit\n"
