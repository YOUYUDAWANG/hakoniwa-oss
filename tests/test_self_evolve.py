"""箱庭 24 小时主动自进化轻量化单会话闭环与多项目安全发布测试（2026-11-25 重构）。"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
HANDS = ROOT / "deploy" / "hands"


def _load_hand_module(name: str):
    if str(HANDS) not in sys.path:
        sys.path.insert(0, str(HANDS))
    spec = importlib.util.spec_from_file_location(name, HANDS / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


prompts_mod = _load_hand_module("self_evolve_prompts")
evolve_mod = _load_hand_module("self_evolve")


def test_rotation_covers_three_approved_projects_and_simplify_slot():
    projects = {s.project for s in prompts_mod.ROTATION}
    assert projects == {"箱庭", "年轮", "抽卡工坊", "AstrBot"}
    slot_ids = [s.slot_id for s in prompts_mod.ROTATION]
    assert "hakoniwa-ux-delight" not in slot_ids
    assert "hakoniwa-simplify" in slot_ids
    assert "alice-experience" in slot_ids
    assert prompts_mod.FRICTION_SLOT.slot_id == "hakoniwa-friction"
    assert prompts_mod.BACKLOG_SLOT.slot_id == "hakoniwa-backlog"
    by_id = {s.slot_id: s for s in prompts_mod.ALL_SLOTS}
    assert by_id["hakoniwa-simplify"].must_shrink is True
    by_key = {s.repo_key: s for s in prompts_mod.ROTATION}
    assert by_key["hakoniwa"].base_branch == "main"
    assert by_key["gacha"].base_branch == "master"
    assert by_key["nenrin"].base_branch == "trunk"
    assert by_key["alice-bot"].base_branch == "main"


def test_extract_marked_json_handles_fences_and_prose():
    raw = (
        "我刚逛完页面，发现了明显问题并已提交修复。\n"
        f"{prompts_mod.PROPOSAL_MARKER}\n"
        '```json\n{"action": "fix", "title": "修手机端顶栏遮挡", "kind": "ux", "risk": "low"}\n```\n'
        "已收尾。"
    )
    parsed = prompts_mod.extract_marked_json(raw, prompts_mod.PROPOSAL_MARKER)
    assert parsed is not None
    assert parsed["action"] == "fix" and parsed["title"] == "修手机端顶栏遮挡"


def test_redline_guard_blocks_sensitive_paths_and_secrets():
    assert evolve_mod.check_redline_diff(["hakoniwa/auth.py"], "+x=1") is not None
    assert evolve_mod.check_redline_diff(["deploy/runtime/SOUL.md"], "+hi") is not None
    assert evolve_mod.check_redline_diff(["hermes/plugins/alice-core/policy.py"], "+x=1") is not None
    assert evolve_mod.check_redline_diff(["hermes/plugins/onebot-alice/adapter.py"], "+x=1") is not None
    assert evolve_mod.check_redline_diff(["hermes/plugins/alice-core/baselines.py"], "+x=1") is not None
    assert evolve_mod.check_redline_diff(["MEMORY.md"], "+hi") is not None
    assert evolve_mod.check_redline_diff(["hermes/plugins/alice-extras/bili_reader.py"], "+x=1") is None
    assert evolve_mod.check_redline_diff(["hakoniwa/music.py"], "+DROP TABLE users;") is not None
    assert evolve_mod.check_redline_diff(["hakoniwa/music.py"], "+key = 'sk-1234567890abcdefghijklmno'") is not None
    assert evolve_mod.check_redline_diff(["hakoniwa/static/space/space.css"], "+.card { gap: 12px; }") is None


def test_cooldown_and_non_destructive_slot_deferral():
    assert evolve_mod.compute_cooldown_seconds({"last_status": "deployed_verified", "consecutive_failures": 0}) == 2700
    assert evolve_mod.compute_cooldown_seconds({"last_status": "noop", "consecutive_failures": 0}) == 5400
    assert evolve_mod.compute_cooldown_seconds({"consecutive_failures": 1}) == 1800
    assert evolve_mod.compute_cooldown_seconds({"consecutive_failures": 2}) == 3600
    assert evolve_mod.compute_cooldown_seconds({"consecutive_failures": 4}) == 7200

    # 箱庭正忙时本轮临时跑抽卡工坊，但保留 rotation_idx=0，绝不跨格吞掉箱庭全部配额
    slot, next_idx = evolve_mod.pick_slot({"rotation_idx": 0}, busy_keys={"hakoniwa"})
    assert slot is not None and slot.repo_key != "hakoniwa"
    assert next_idx == 0

    # 不忙时正常递增指针
    slot_ok, next_ok = evolve_mod.pick_slot({"rotation_idx": 0}, busy_keys=set())
    assert slot_ok is not None and slot_ok.repo_key == "hakoniwa"
    assert next_ok == 1

    none_slot, _ = evolve_mod.pick_slot({"rotation_idx": 0}, busy_keys={"hakoniwa", "gacha", "nenrin", "alice-bot"})
    assert none_slot is None


def test_active_busy_repo_keys_matches_workspace_only_not_scratch_title_or_waiting(tmp_path: Path):
    db_file = tmp_path / "statev2.sqlite"
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        """
        CREATE TABLE projection_projects (project_id TEXT PRIMARY KEY, workspace_root TEXT, deleted_at TEXT);
        CREATE TABLE orchestration_v2_projection_threads (thread_id TEXT PRIMARY KEY, project_id TEXT, title TEXT, deleted_at TEXT, archived_at TEXT);
        CREATE TABLE orchestration_v2_projection_runs (run_id TEXT PRIMARY KEY, thread_id TEXT, status TEXT);
        INSERT INTO projection_projects VALUES ('p-scratch', '/path/to/user/.t3/scratch/2026-11-25', NULL);
        INSERT INTO projection_projects VALUES ('p-hako', '/path/to/user/.agent-autoloop/release/hakoniwa', NULL);
        INSERT INTO projection_projects VALUES ('p-gacha', '/path/to/user/.agent-autoloop/worktrees/gacha-1234', NULL);
        -- 1) Scratch 会话标题带「箱庭」正在跑：不应误判箱庭正忙
        INSERT INTO orchestration_v2_projection_threads VALUES ('t1', 'p-scratch', '看看箱庭自进化跑得怎么样', NULL, NULL);
        INSERT INTO orchestration_v2_projection_runs VALUES ('r1', 't1', 'running');
        -- 2) 箱庭会话处于 waiting 等用户回答：不应饿死自进化
        INSERT INTO orchestration_v2_projection_threads VALUES ('t2', 'p-hako', '改一处文案', NULL, NULL);
        INSERT INTO orchestration_v2_projection_runs VALUES ('r2', 't2', 'waiting');
        -- 3) 抽卡工坊真实 worktree 正在 running：应准确识别 gacha 正忙
        INSERT INTO orchestration_v2_projection_threads VALUES ('t3', 'p-gacha', '修开包动画', NULL, NULL);
        INSERT INTO orchestration_v2_projection_runs VALUES ('r3', 't3', 'running');
        """
    )
    conn.commit()
    conn.close()
    assert evolve_mod.active_busy_repo_keys(db_file) == {"gacha"}


def test_scripts_syntax_and_nenrin_main_guard():
    for rel in ("deploy/hands/t3-run.sh", "deploy/hands/t3-release.sh", "deploy/hands/t3-hand.sh", "deploy/hands/install.sh"):
        r = subprocess.run(["bash", "-n", str(ROOT / rel)], capture_output=True, text=True)
        assert r.returncode == 0, f"{rel}: {r.stderr}"
    chk_mjs = subprocess.run(
        ["node", "--input-type=module", "--check"],
        input=(HANDS / "self_evolve_smoke.mjs").read_text(encoding="utf-8"),
        capture_output=True,
        text=True,
    )
    assert chk_mjs.returncode == 0, chk_mjs.stderr
    rel_src = (ROOT / "deploy/hands/t3-release.sh").read_text(encoding="utf-8")
    assert 'if is_nenrin && [ "$TARGET_BRANCH" = "main" ]' in rel_src
    assert 'bash deploy/ship.sh' in rel_src
    assert 'echo "master"' in rel_src
    assert "wait_for_quiet_hakoniwa_chat" in rel_src
    run_src = (ROOT / "deploy/hands/t3-run.sh").read_text(encoding="utf-8")
    assert 'origin/trunk' in run_src
    assert 't3_pool.py' in run_src


def _init_git_repo(tmp_path: Path, branch: str = "main") -> tuple[Path, Path]:
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
    rel = tmp_path / "release" / "hakoniwa"
    rel.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", str(origin), str(rel)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(rel), "config", "user.email", "test@local"], check=True)
    subprocess.run(["git", "-C", str(rel), "config", "user.name", "Test"], check=True)
    (rel / "hakoniwa").mkdir(parents=True, exist_ok=True)
    (rel / "hakoniwa" / "app.py").write_text("x = 1\ny = 2\nz = 3\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(rel), "checkout", "-B", branch], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(rel), "add", "."], check=True)
    subprocess.run(["git", "-C", str(rel), "commit", "-m", "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(rel), "push", "-u", "origin", branch], check=True, capture_output=True)
    return origin, rel


def test_single_session_retry_on_release_gate_and_auto_revert_on_smoke_fail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _, _rel = _init_git_repo(tmp_path)
    paths = {
        "autoloop": tmp_path,
        "root": tmp_path / "self-evolve",
        "state": tmp_path / "self-evolve" / "state.json",
        "ledger": tmp_path / "self-evolve" / "ledger.jsonl",
        "paused": tmp_path / "self-evolve" / "paused",
        "lock": tmp_path / "self-evolve" / "evolve.lock",
        "release_root": tmp_path / "release",
        "worktrees": tmp_path / "worktrees",
        "t3_release": HANDS / "t3-release.sh",
        "smoke_mjs": HANDS / "self_evolve_smoke.mjs",
        "viewer_url": tmp_path / "missing-viewer",
        "t3_db": tmp_path / "missing.sqlite",
        "niji_note": tmp_path / "niji-log.md",
    }
    slot = prompts_mod.ROTATION[0]
    turns: list[tuple[str, str]] = []
    release_calls: list[str] = []

    def fake_t3(
        cwd: Path,
        prompt: str,
        *,
        title: str,
        project_title: str = "",
        thread_id: str = "",
        worktree_base: str = "",
        worktree_branch: str = "",
        timeout: int | None = None,
    ):
        assert cwd == _rel
        assert project_title == "箱庭"
        assert worktree_base == "origin/main"
        assert worktree_branch.startswith("evolve/hakoniwa-")
        turns.append((title, thread_id))
        n = len(turns)
        wt = evolve_mod.resolve_branch_worktree(cwd, worktree_branch)
        if wt is None:
            wt = tmp_path / "t3-worktrees" / "evolve-sim"
            wt.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "-C", str(cwd), "worktree", "add", "-b", worktree_branch, str(wt), worktree_base], check=True, capture_output=True)
        (wt / "hakoniwa" / "app.py").write_text(f"x = {n}\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(wt), "add", "hakoniwa/app.py"], check=True)
        subprocess.run(["git", "-C", str(wt), "commit", "-m", f"fix round {n}"], check=True, capture_output=True)
        if n == 1:
            assert timeout == evolve_mod.DEFAULT_TURN_TIMEOUT == 2100
            body = f'{prompts_mod.PROPOSAL_MARKER}\n```json\n{json.dumps({"action": "fix", "title": "修按钮无反应", "kind": "bug", "risk": "low", "evidence": "点击无响应", "why_stupid": "点不动", "goal": "能点动", "summary": "已就地修好", "test_passed": 12, "verify_routes": ["#/space/desk"]})}\n```'
            return 0, "thr-unified", body, ""
        assert timeout == evolve_mod.DEFAULT_REVISE_TIMEOUT == 1500
        return 0, "thr-unified", "第 2 轮已补齐断言并过测", ""

    merge_attempt = {"n": 0}

    def fake_release(_paths: Any, action: str, _slot: Any, _did: int, **_kw: Any):
        release_calls.append(action)
        if action == "merge":
            merge_attempt["n"] += 1
            if merge_attempt["n"] == 1:
                return False, "", "合并后受影响测试未通过：AssertionError"
        return True, "deadbeef1234567890abcdef1234567890abcdef", "ok"

    monkeypatch.setattr(evolve_mod, "run_t3_turn", fake_t3)
    monkeypatch.setattr(
        evolve_mod,
        "register_deliverable",
        lambda payload: (
            {"id": 999, "is_sensitive": False, "state": "merging", "risk_tier": "low", "head_sha": payload.get("head_sha", ""), "status_reason": ""}
            if payload.get("kind") == "claim_merge"
            else {"id": 999, "is_sensitive": False, "state": "ready", "risk_tier": "low", "head_sha": payload.get("head_sha", ""), "status_reason": ""}
        ),
    )
    monkeypatch.setattr(evolve_mod, "call_t3_release", fake_release)
    monkeypatch.setattr(evolve_mod, "check_live_health", lambda _slot: (True, "源站健康"))
    monkeypatch.setattr(evolve_mod, "run_live_smoke", lambda _p, _s, _prop: (False, True, "390x844 捕获未处理前端异常：ReferenceError"))

    res = evolve_mod.run_cycle(paths, slot, max_rounds=2)
    # 全程只用同一个会话（挂在常驻主项目下，结束仅清理 git worktree，绝不调 t3 project remove 抹除会话记录）
    assert len(turns) == 2
    assert turns[0][1] == "" and turns[1][1] == "thr-unified"
    assert res["thread_id"] == "thr-unified"
    assert evolve_mod.resolve_branch_worktree(_rel, f"evolve/hakoniwa-{res['run_id']}") is None
    assert res["rounds"] == 2
    assert res["deliverable_id"] == 999
    assert release_calls == ["merge", "merge", "revert"]
    assert res["status"] == "reverted_smoke" and res["reverted"] is True


def test_simplify_slot_enforces_net_line_reduction(tmp_path: Path):
    _, rel = _init_git_repo(tmp_path)
    base_sha = subprocess.check_output(["git", "-C", str(rel), "rev-parse", "HEAD"], text=True).strip()
    # 只增不删 → 被物理减法门拦截
    (rel / "hakoniwa" / "app.py").write_text("x = 1\ny = 2\nz = 3\nw = 4\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(rel), "commit", "-am", "grow"], check=True, capture_output=True)
    grow_sha = subprocess.check_output(["git", "-C", str(rel), "rev-parse", "HEAD"], text=True).strip()
    assert evolve_mod.check_shrink_budget(rel, base_sha, grow_sha) is not None

    # 净删行（哪怕新增了 tests/ 回归测试也不计入业务膨胀）→ 放行
    (rel / "hakoniwa" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (rel / "tests").mkdir(exist_ok=True)
    (rel / "tests" / "test_app.py").write_text("def test_ok():\n    assert True\n" * 5, encoding="utf-8")
    subprocess.run(["git", "-C", str(rel), "add", "."], check=True)
    subprocess.run(["git", "-C", str(rel), "commit", "-m", "shrink"], check=True, capture_output=True)
    shrink_sha = subprocess.check_output(["git", "-C", str(rel), "rev-parse", "HEAD"], text=True).strip()
    assert evolve_mod.check_shrink_budget(rel, base_sha, shrink_sha) is None


def test_load_autoloop_env_reads_test_db_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "env").write_text("# comment\nSELF_EVOLVE_SAMPLE_KEY=postgres://local/test\n", encoding="utf-8")
    monkeypatch.delenv("SELF_EVOLVE_SAMPLE_KEY", raising=False)
    evolve_mod._load_autoloop_env({"autoloop": tmp_path})
    assert evolve_mod.os.environ.get("SELF_EVOLVE_SAMPLE_KEY") == "postgres://local/test"


def test_failed_revert_is_never_reported_as_restored(monkeypatch):
    monkeypatch.setattr(evolve_mod, "call_t3_release", lambda *a, **k: (False, "", "文件不一致"))
    entry = {"deliverable_id": 111, "deployed_sha": "abc1234"}
    result = evolve_mod.record_rollback({}, prompts_mod.ROTATION[0], entry, "health", "源站异常")
    assert result["status"] == "rollback_unconfirmed"
    assert result["reverted"] is False


def test_edge_forbidden_keeps_origin_healthy(monkeypatch):
    monkeypatch.setattr(evolve_mod, "_run", lambda *a, **k: subprocess.CompletedProcess([], 0, '{"ok": true, "stale": []}', ''))
    def forbidden(*args, **kwargs):
        raise evolve_mod.urllib.error.HTTPError("https://example.com", 403, "Forbidden", {}, None)
    monkeypatch.setattr(evolve_mod.urllib.request, "urlopen", forbidden)
    ok, detail = evolve_mod.check_live_health(prompts_mod.ROTATION[0])
    assert ok and "403" in detail


def test_run_t3_turn_uses_priority_pool_blue_first_and_allows_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    captured: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any):
        captured.append(cmd)
        if len(cmd) >= 3 and cmd[1:3] == ["thread", "start"]:
            return subprocess.CompletedProcess(cmd, 0, '{"threadId":"thr-1","reply":"ok"}', "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(evolve_mod, "_run", fake_run)
    monkeypatch.setenv("T3_POOL_STATE", str(tmp_path / "t3-pool.json"))
    monkeypatch.setenv("T3_POOL_CONFIG", str(tmp_path / "t3-pool-config.json"))
    monkeypatch.setenv("T3_SETTINGS_JSON", str(tmp_path / "missing-settings.json"))
    for k in ("SELF_EVOLVE_PROVIDER", "SELF_EVOLVE_MODEL", "SELF_EVOLVE_OPTION"):
        monkeypatch.delenv(k, raising=False)

    rc, tid, reply, _ = evolve_mod.run_t3_turn(
        tmp_path, "hi", title="自进化 · 箱庭 · hakoniwa-core-ui",
        project_title="箱庭", worktree_base="origin/main", worktree_branch="evolve/hakoniwa-test",
    )
    assert rc == 0 and tid == "thr-1" and reply == "ok"
    proj_cmd = [c for c in captured if len(c) >= 3 and c[1:3] == ["project", "add"]][-1]
    assert proj_cmd[proj_cmd.index("--title") + 1] == "箱庭"
    start_cmd = [c for c in captured if len(c) >= 3 and c[1:3] == ["thread", "start"]][-1]
    assert "--worktree" in start_cmd and start_cmd[start_cmd.index("--worktree") + 1] == "origin/main"
    assert "--branch" in start_cmd and start_cmd[start_cmd.index("--branch") + 1] == "evolve/hakoniwa-test"
    assert "--provider" in start_cmd and start_cmd[start_cmd.index("--provider") + 1] == "antigravity_blue"
    assert "--model" in start_cmd and start_cmd[start_cmd.index("--model") + 1] == "gemini-4-neon"
    assert "--option" in start_cmd and start_cmd[start_cmd.index("--option") + 1] == "thought_level=high"

    # 2026-12-14：显式覆盖非 blue 账号（含旧 hajimi / hifumi / grok）必须被拦截；允许显式指定 blue 及其支持的模型
    monkeypatch.setenv("SELF_EVOLVE_PROVIDER", "grok")
    monkeypatch.setenv("SELF_EVOLVE_MODEL", "grok-4.7")
    assert evolve_mod.default_t3_options("grok") == ["reasoningEffort=high"]
    rc_bad, _, _, err_bad = evolve_mod.run_t3_turn(tmp_path, "hi", title="测试非blue覆盖拦截")
    assert rc_bad != 0 and "blue" in err_bad

    monkeypatch.setenv("SELF_EVOLVE_PROVIDER", "hajimi")
    monkeypatch.setenv("SELF_EVOLVE_MODEL", "gemini-4-neon")
    rc_hajimi, _, _, err_hajimi = evolve_mod.run_t3_turn(tmp_path, "hi", title="测试旧hajimi覆盖拦截")
    assert rc_hajimi != 0 and "blue" in err_hajimi

    monkeypatch.setenv("SELF_EVOLVE_PROVIDER", "blue")
    monkeypatch.setenv("SELF_EVOLVE_MODEL", "gemini-4-hydrogen")
    rc2, _, _, _ = evolve_mod.run_t3_turn(tmp_path, "hi", title="测试合法blue模型覆盖")
    assert rc2 == 0
    override_cmd = [c for c in captured if len(c) >= 3 and c[1:3] == ["thread", "start"]][-1]
    assert override_cmd[override_cmd.index("--provider") + 1] == "antigravity_blue"
    assert override_cmd[override_cmd.index("--model") + 1] == "gemini-4-hydrogen"
    monkeypatch.setenv("SELF_EVOLVE_OPTION", "")
    assert evolve_mod.default_t3_options("antigravity") == []


def test_signal_driven_priority_zero_cost_gate_cooldown_and_recurrence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    now = 1_800_000_000.0
    # 1) 第一顺位：命中真实摩擦信号 → 直接走 friction
    state: dict[str, Any] = {"rotation_idx": 0}
    slot, src, _, _ = evolve_mod.select_next_work(
        state, busy_keys=set(), signals={"ok": True, "has_new": True, "signal_count": 2, "signals": [{"id": "ops:mail"}]},
        now_ts=now, is_tick=True,
    )
    assert slot is prompts_mod.FRICTION_SLOT and src == "friction"

    # 2) 第二顺位：无新摩擦且待办配额未满 → 走 backlog
    slot2, src2, _, _ = evolve_mod.select_next_work(
        state, busy_keys=set(), signals={"ok": True, "has_new": False, "signal_count": 0, "signals": []},
        now_ts=now, is_tick=True,
    )
    assert slot2 is prompts_mod.BACKLOG_SLOT and src2 == "backlog"

    # 3) 第三顺位：无新摩擦且今日 backlog 配额已满 → 走巡检
    day = evolve_mod._today_key(now)
    state_patrol: dict[str, Any] = {
        "rotation_idx": 0,
        "last_backlog_ts": now,
        "daily_counts": {"date": day, "backlog": 2, "patrol": 0},
        "patrol_cooldowns": {prompts_mod.ROTATION[0].slot_id: {"days": 2, "next_ts": now + 3600}},
    }
    slot3, src3, _, _ = evolve_mod.select_next_work(
        state_patrol, busy_keys=set(), signals={"ok": True, "has_new": False}, now_ts=now, is_tick=True,
    )
    assert src3 == "patrol" and slot3 is not None and slot3.slot_id == prompts_mod.ROTATION[1].slot_id

    # 4) 零消耗不开工闸门：无新信号 + backlog 满 + 所有巡检未到期 → 返回 None
    state_idle: dict[str, Any] = {
        "rotation_idx": 0,
        "last_backlog_ts": now,
        "daily_counts": {"date": day, "backlog": 2, "patrol": 0},
        "patrol_cooldowns": {s.slot_id: {"days": 2, "next_ts": now + 3600} for s in prompts_mod.ROTATION},
    }
    slot_none, src_none, _, _ = evolve_mod.select_next_work(
        state_idle, busy_keys=set(), signals={"ok": True, "has_new": False}, now_ts=now, is_tick=True,
    )
    assert slot_none is None and src_none == "idle"

    # 5) 巡检独立指数冷却：noop 翻倍 1→2→4→7 封顶，修到东西回到 1 天
    cd_state: dict[str, Any] = {}
    evolve_mod.update_patrol_cooldown(cd_state, "hakoniwa-core-ui", "noop", now)
    assert cd_state["patrol_cooldowns"]["hakoniwa-core-ui"]["days"] == 2
    evolve_mod.update_patrol_cooldown(cd_state, "hakoniwa-core-ui", "noop", now)
    assert cd_state["patrol_cooldowns"]["hakoniwa-core-ui"]["days"] == 4
    evolve_mod.update_patrol_cooldown(cd_state, "hakoniwa-core-ui", "noop", now)
    assert cd_state["patrol_cooldowns"]["hakoniwa-core-ui"]["days"] == 7
    evolve_mod.update_patrol_cooldown(cd_state, "hakoniwa-core-ui", "deployed_verified", now)
    assert cd_state["patrol_cooldowns"]["hakoniwa-core-ui"]["days"] == 1

    # 6) 同一信号近 14 天已修过仍复发 → 不叠补丁，直接升级 needs_owner
    _, _rel = _init_git_repo(tmp_path)
    paths = {
        "autoloop": tmp_path, "root": tmp_path / "se", "state": tmp_path / "se/state.json",
        "ledger": tmp_path / "se/ledger.jsonl", "paused": tmp_path / "se/paused",
        "lock": tmp_path / "se/evolve.lock", "release_root": tmp_path / "release",
        "worktrees": tmp_path / "worktrees", "t3_release": HANDS / "t3-release.sh",
        "smoke_mjs": HANDS / "self_evolve_smoke.mjs", "viewer_url": tmp_path / "missing-viewer",
        "t3_db": tmp_path / "missing.sqlite", "niji_note": tmp_path / "niji-log.md",
    }
    evolve_mod.append_ledger(paths["ledger"], {
        "ts": evolve_mod._now_iso(), "project": "箱庭", "slot": "hakoniwa-friction",
        "status": "deployed_verified", "signal_id": "ops:mail", "area": "mail", "title": "上次修邮件",
    })
    monkeypatch.setattr(
        evolve_mod, "run_t3_turn",
        lambda *_a, **_k: (
            0, "thr-recur",
            f'{prompts_mod.PROPOSAL_MARKER}\n```json\n{json.dumps({"action": "fix", "title": "再修邮件", "kind": "bug", "risk": "low", "signal_id": "ops:mail", "area": "mail", "why_stupid": "又挂了", "goal": "根治"})}\n```',
            "",
        ),
    )
    res_rec = evolve_mod.run_cycle(
        paths, prompts_mod.FRICTION_SLOT, source="friction",
        signals={"ok": True, "has_new": True, "signal_count": 1, "signals": [{"id": "ops:mail", "summary": "邮件故障"}]},
    )
    assert res_rec["status"] == "needs_owner" and "复发" in res_rec["summary"]

    # 7) 14 天按项目/槽位避重优先保留同项目记录，不被其他项目 20 条冲掉
    entries = [
        {"ts": evolve_mod._now_iso(), "project": "箱庭", "slot": "hakoniwa-core-ui", "status": "deployed_verified", "signal_id": "word:1", "area": "desk", "title": "修台面旧记录", "deliverable_id": 10},
        *[{"ts": evolve_mod._now_iso(), "project": "抽卡工坊", "slot": "gacha-play", "status": "deployed_verified", "title": f"抽卡第{i}条", "deliverable_id": 20 + i} for i in range(20)],
    ]
    txt = prompts_mod.format_recent_ledger(entries, limit=10, project="箱庭", slot_id="hakoniwa-core-ui")
    assert "修台面旧记录" in txt and "信号 word:1" in txt


def test_blocked_redline_on_retry_discards_previous_round_deliverable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """线上复现回归（单号 #195 / desk_hide:97）：第 1 轮已登记交付单并合并失败，第 2 轮命中红线拦截时必须同步丢弃旧交付单，不再遗留挂在库里。"""
    _, _rel = _init_git_repo(tmp_path)
    paths = {
        "autoloop": tmp_path, "root": tmp_path / "se-red", "state": tmp_path / "se-red/state.json",
        "ledger": tmp_path / "se-red/ledger.jsonl", "paused": tmp_path / "se-red/paused",
        "lock": tmp_path / "se-red/evolve.lock", "release_root": tmp_path / "release",
        "worktrees": tmp_path / "worktrees", "t3_release": HANDS / "t3-release.sh",
        "smoke_mjs": HANDS / "self_evolve_smoke.mjs", "viewer_url": tmp_path / "missing-viewer",
        "t3_db": tmp_path / "missing.sqlite", "niji_note": tmp_path / "niji-log.md",
    }
    slot = prompts_mod.ROTATION[0]
    turns = {"n": 0}
    registered: list[dict[str, Any]] = []

    def fake_t3(cwd: Path, _prompt: str, *, worktree_base: str = "", worktree_branch: str = "", **_kw: Any):
        turns["n"] += 1
        wt = evolve_mod.resolve_branch_worktree(cwd, worktree_branch)
        if wt is None:
            wt = tmp_path / "t3-worktrees" / "evolve-redline"
            wt.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "-C", str(cwd), "worktree", "add", "-b", worktree_branch, str(wt), worktree_base], check=True, capture_output=True)
        if turns["n"] == 1:
            (wt / "hakoniwa" / "app.py").write_text("x = 10\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(wt), "add", "hakoniwa/app.py"], check=True)
            subprocess.run(["git", "-C", str(wt), "commit", "-m", "round 1"], check=True, capture_output=True)
            body = f'{prompts_mod.PROPOSAL_MARKER}\n```json\n{json.dumps({"action": "fix", "title": "样式收敛", "kind": "simplify", "risk": "low", "evidence": "重复", "why_stupid": "臃肿", "goal": "精简", "summary": "精简完成", "test_passed": 5})}\n```'
            return 0, "thr-red", body, ""
        (wt / "deploy").mkdir(exist_ok=True)
        (wt / "deploy" / "apply.sh").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(wt), "add", "deploy/apply.sh"], check=True)
        subprocess.run(["git", "-C", str(wt), "commit", "-m", "round 2 redline"], check=True, capture_output=True)
        return 0, "thr-red", "round 2 touched apply.sh", ""

    def fake_reg(payload: dict[str, Any]):
        registered.append(payload)
        if payload.get("kind") == "dev_deliverable":
            return {"id": 195, "is_sensitive": False, "state": "ready", "risk_tier": "low", "head_sha": payload.get("head_sha", ""), "status_reason": ""}
        if payload.get("kind") == "claim_merge":
            return {"id": 195, "is_sensitive": False, "state": "merging", "risk_tier": "low", "head_sha": payload.get("head_sha", ""), "status_reason": ""}
        return {"id": 195, "is_sensitive": False, "state": "discarded", "risk_tier": "low", "status_reason": ""}

    monkeypatch.setattr(evolve_mod, "run_t3_turn", fake_t3)
    monkeypatch.setattr(evolve_mod, "register_deliverable", fake_reg)
    monkeypatch.setattr(evolve_mod, "call_t3_release", lambda *_a, **_k: (False, "", "conflict_blocked"))

    res = evolve_mod.run_cycle(paths, slot, max_rounds=2)
    assert res["status"] == "blocked_redline"
    assert res["deliverable_id"] == 195
    discards = [p for p in registered if p.get("kind") == "release_result" and p.get("outcome") == "discarded"]
    assert len(discards) == 1 and discards[0]["deliverable_id"] == 195 and "红线" in discards[0]["summary"]


def test_filter_recent_triaged_signals_prevents_noop_loop_and_starvation():
    """近 24 小时已判 noop / needs_owner 的同 signal_id 不得反复抢占 friction 槽位并饿死待办/巡检。"""
    from datetime import datetime, timedelta, timezone

    now_dt = datetime(2026, 11, 29, 21, 0, tzinfo=timezone.utc)
    now_ts = now_dt.timestamp()
    entries = [
        {"ts": (now_dt - timedelta(hours=2)).isoformat(), "status": "noop", "signal_id": "ops:s10_phone_guard"},
        {"ts": (now_dt - timedelta(hours=4)).isoformat(), "status": "needs_owner", "signal_id": "job:voice"},
        {"ts": (now_dt - timedelta(hours=30)).isoformat(), "status": "noop", "signal_id": "job:mail"},
    ]

    only_triaged = {
        "ok": True,
        "has_new": True,
        "signal_count": 2,
        "signals": [{"id": "ops:s10_phone_guard"}, {"id": "job:voice"}],
    }
    filtered_empty = evolve_mod.filter_recent_triaged_signals(only_triaged, entries, hours=24, now_ts=now_ts)
    assert filtered_empty is not None
    assert filtered_empty["has_new"] is False and filtered_empty["signal_count"] == 0 and filtered_empty["signals"] == []
    slot, src, _, _ = evolve_mod.select_next_work({"rotation_idx": 0}, busy_keys=set(), signals=filtered_empty, now_ts=now_ts, is_tick=True)
    assert slot is prompts_mod.BACKLOG_SLOT and src == "backlog"

    mixed = {
        "ok": True,
        "has_new": True,
        "signal_count": 3,
        "signals": [{"id": "ops:s10_phone_guard"}, {"id": "job:mail"}, {"id": "word:999"}],
    }
    filtered_mixed = evolve_mod.filter_recent_triaged_signals(mixed, entries, hours=24, now_ts=now_ts)
    assert filtered_mixed is not None
    assert filtered_mixed["has_new"] is True and filtered_mixed["signal_count"] == 2
    assert [s["id"] for s in filtered_mixed["signals"]] == ["job:mail", "word:999"]


def test_oci_watch_debounce_dedup_and_silent_normal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """异机 OCI 只读巡检：常态静默、连续 2 轮异常才回虹夏、6 小时内同签名去重、恢复后清零计数。"""
    paths = {
        "root": tmp_path,
        "oci_watch_state": tmp_path / "oci-watch-state.json",
        "oci_watch_note": tmp_path / "oci-watch.md",
        "hermes_sock": tmp_path / "hermes.sock",
    }
    sent: list[str] = []
    monkeypatch.setattr(evolve_mod, "notify_nijika_local_oci_alert", lambda _s, text: (sent.append(text) or True))

    ok_sample = {
        "sampled_at": "2026-12-01T21:00:00+09:00",
        "alife_deep": {"ok": True, "reachable": True, "error": "", "stale": [], "failed": [], "backup_ages": {"backup-light": 600}},
        "nenrin": {"ok": True, "reachable": True, "error": "", "facts": 5139},
        "host": {"ok": True, "load_1m": 1.2, "load_5m": 1.5, "load_15m": 1.4, "mem_total_gib": 22.0, "mem_avail_gib": 14.0, "mem_used_pct": 36.4, "swap_total_gib": 4.0, "swap_used_gib": 0.0, "swap_used_pct": 0.0, "disk_used_pct": 69, "disk_avail_gib": 58.0, "hakoniwa_mem_mib": 260.0, "failed_units": []},
    }
    bad_sample = {
        "sampled_at": "2026-12-01T21:15:00+09:00",
        "alife_deep": {"ok": False, "reachable": True, "error": "", "stale": ["backup-light"], "failed": [], "backup_ages": {"backup-light": 12000}},
        "nenrin": {"ok": True, "reachable": True, "error": "", "facts": 5139},
        "host": {"ok": True, "load_1m": 9.1, "load_5m": 8.6, "load_15m": 6.2, "mem_total_gib": 22.0, "mem_avail_gib": 10.0, "mem_used_pct": 54.5, "swap_total_gib": 4.0, "swap_used_gib": 2.4, "swap_used_pct": 60.0, "disk_used_pct": 69, "disk_avail_gib": 58.0, "hakoniwa_mem_mib": 280.0, "failed_units": []},
    }

    # 1) 常态正常：落盘摘要、零打扰
    monkeypatch.setattr(evolve_mod, "sample_oci_readonly", lambda: ok_sample)
    r0 = evolve_mod.run_oci_watch(paths, allow_notify=True, now_ts=1_800_000_000.0)
    assert r0["ok"] is True and r0["notified"] is False and len(sent) == 0
    assert "总体状态：正常" in paths["oci_watch_note"].read_text(encoding="utf-8")

    # 2) 第 1 轮异常：防抖暂不通知
    monkeypatch.setattr(evolve_mod, "sample_oci_readonly", lambda: bad_sample)
    r1 = evolve_mod.run_oci_watch(paths, allow_notify=True, now_ts=1_800_000_900.0)
    assert r1["ok"] is False and r1["streak"] == 1 and r1["notified"] is False and len(sent) == 0

    # 3) 连续第 2 轮异常：静默回告虹夏一次
    r2 = evolve_mod.run_oci_watch(paths, allow_notify=True, now_ts=1_800_001_800.0)
    assert r2["ok"] is False and r2["streak"] == 2 and r2["notified"] is True and len(sent) == 1
    assert "backup-light" in sent[0] and "Swap" in sent[0]

    # 4) 第 3 轮同签名异常（6 小时冷却内）：去重不轰炸
    r3 = evolve_mod.run_oci_watch(paths, allow_notify=True, now_ts=1_800_002_700.0)
    assert r3["notified"] is False and r3["notify_reason"] == "dedup_cooldown" and len(sent) == 1

    # 5) 恢复正常：清零 streak，静默不打扰
    monkeypatch.setattr(evolve_mod, "sample_oci_readonly", lambda: ok_sample)
    r4 = evolve_mod.run_oci_watch(paths, allow_notify=True, now_ts=1_800_003_600.0)
    assert r4["ok"] is True and r4["streak"] == 0 and r4["notified"] is False and len(sent) == 1


def test_self_evolve_respects_server_gate_and_does_not_forge_test_passed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """服务端返回 ready_unreviewed 时自进化绝不能绕过直调 t3-release，且绝不伪造 test_passed=1。"""
    _, _rel = _init_git_repo(tmp_path)
    paths = {
        "autoloop": tmp_path, "root": tmp_path / "se-gate", "state": tmp_path / "se-gate/state.json",
        "ledger": tmp_path / "se-gate/ledger.jsonl", "paused": tmp_path / "se-gate/paused",
        "lock": tmp_path / "se-gate/evolve.lock", "release_root": tmp_path / "release",
        "worktrees": tmp_path / "worktrees", "t3_release": HANDS / "t3-release.sh",
        "smoke_mjs": HANDS / "self_evolve_smoke.mjs", "viewer_url": tmp_path / "missing-viewer",
        "t3_db": tmp_path / "missing.sqlite", "niji_note": tmp_path / "niji-log.md",
    }
    slot = prompts_mod.ROTATION[0]
    rel_called: list[Any] = []
    seen_payloads: list[dict[str, Any]] = []

    def fake_t3(cwd, prompt, *, title, project_title="", thread_id="", worktree_base="", worktree_branch="", timeout=None, allow_new_thread_on_failover=True):
        wt = tmp_path / "wt-gate-stop"
        subprocess.run(["git", "-C", str(cwd), "worktree", "add", "-b", worktree_branch, str(wt), worktree_base], check=True, capture_output=True)
        (wt / "hakoniwa" / "app.py").write_text("x = 42\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(wt), "add", "hakoniwa/app.py"], check=True)
        subprocess.run(["git", "-C", str(wt), "commit", "-m", "feat: normal change"], check=True, capture_output=True)
        prop = {
            "action": "fix",
            "title": "普通功能改动",
            "kind": "bug",
            "risk": "low",
            "signal_id": "sig-gate-1",
            "area": "desk",
            "why_stupid": "test",
            "goal": "test",
            "evidence": "test",
            "test_passed": 0,
            "summary": "修改了 app.py",
        }
        return 0, "thr-gate-1", f"{prompts_mod.PROPOSAL_MARKER}\n```json\n{json.dumps(prop, ensure_ascii=False)}\n```", ""

    def fake_reg(payload: dict[str, Any]):
        seen_payloads.append(payload)
        return {
            "id": 777,
            "is_sensitive": False,
            "state": "ready_unreviewed",
            "risk_tier": "normal",
            "status_reason": "普通功能改动尚未在当前提交完成一次独立审查，禁止跳过放行",
        }

    monkeypatch.setattr(evolve_mod, "run_t3_turn", fake_t3)
    monkeypatch.setattr(evolve_mod, "register_deliverable", fake_reg)
    monkeypatch.setattr(evolve_mod, "call_t3_release", lambda *a, **k: (rel_called.append((a, k)) or (True, "a" * 40, "")))

    res = evolve_mod.run_cycle(paths, slot, max_rounds=1)
    assert res["status"] == "needs_owner"
    assert res["deliverable_id"] == 777
    assert rel_called == []
    assert seen_payloads and seen_payloads[0]["test_passed"] == 0


def test_self_evolve_fail_closed_on_incomplete_receipt_and_no_round1_test_carryover(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """服务端回执缺 risk_tier / is_sensitive 时必须 fail-closed 停发；第 2 轮重做绝不沿用首轮 test_passed。"""
    _, _rel = _init_git_repo(tmp_path)
    paths = {
        "autoloop": tmp_path, "root": tmp_path / "se-failclosed", "state": tmp_path / "se-failclosed/state.json",
        "ledger": tmp_path / "se-failclosed/ledger.jsonl", "paused": tmp_path / "se-failclosed/paused",
        "lock": tmp_path / "se-failclosed/evolve.lock", "release_root": tmp_path / "release",
        "worktrees": tmp_path / "worktrees", "t3_release": HANDS / "t3-release.sh",
        "smoke_mjs": HANDS / "self_evolve_smoke.mjs", "viewer_url": tmp_path / "missing-viewer",
        "t3_db": tmp_path / "missing.sqlite", "niji_note": tmp_path / "niji-log.md",
    }
    slot = prompts_mod.ROTATION[0]

    # Case A: 服务端回执缺 risk_tier 或缺 is_sensitive -> fail-closed 停发
    for bad_receipt in (
        {"id": 801, "state": "ready", "is_sensitive": False, "status_reason": ""},
        {"id": 802, "state": "ready", "risk_tier": "low", "status_reason": ""},
        {"id": 803, "state": "ready", "risk_tier": "mystery", "is_sensitive": False, "status_reason": ""},
    ):
        rel_called: list[Any] = []

        def fake_t3_once(cwd, _prompt, *, worktree_base="", worktree_branch="", **_kw):
            wt = tmp_path / f"wt-fc-{bad_receipt['id']}"
            subprocess.run(["git", "-C", str(cwd), "worktree", "add", "-b", worktree_branch, str(wt), worktree_base], check=True, capture_output=True)
            (wt / "hakoniwa" / "app.py").write_text(f"x = {bad_receipt['id']}\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(wt), "add", "hakoniwa/app.py"], check=True)
            subprocess.run(["git", "-C", str(wt), "commit", "-m", "feat: tweak"], check=True, capture_output=True)
            prop = {
                "action": "fix", "title": "测试缺字段回执", "kind": "bug", "risk": "low",
                "signal_id": f"sig-fc-{bad_receipt['id']}", "area": "desk",
                "why_stupid": "t", "goal": "t", "evidence": "t", "test_passed": 5, "summary": "ok",
            }
            return 0, f"thr-{bad_receipt['id']}", f"{prompts_mod.PROPOSAL_MARKER}\n```json\n{json.dumps(prop)}\n```", ""

        monkeypatch.setattr(evolve_mod, "run_t3_turn", fake_t3_once)
        monkeypatch.setattr(evolve_mod, "register_deliverable", lambda _p, _r=bad_receipt: dict(_r))
        monkeypatch.setattr(evolve_mod, "call_t3_release", lambda *a, **k: (rel_called.append(1) or (True, "a" * 40, "")))
        res = evolve_mod.run_cycle(paths, slot, max_rounds=1)
        assert res["status"] == "needs_owner"
        assert rel_called == []

    # Case B: 第 2 轮重做未报告新通过数时，绝不沿用首轮的 test_passed=8
    turns = {"n": 0}
    seen_tp: list[int] = []

    def fake_t3_two(cwd, _prompt, *, worktree_base="", worktree_branch="", **_kw):
        turns["n"] += 1
        wt = evolve_mod.resolve_branch_worktree(cwd, worktree_branch)
        if wt is None:
            wt = tmp_path / "wt-r2-tp"
            subprocess.run(["git", "-C", str(cwd), "worktree", "add", "-b", worktree_branch, str(wt), worktree_base], check=True, capture_output=True)
        (wt / "hakoniwa" / "app.py").write_text(f"x = {100 + turns['n']}\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(wt), "add", "hakoniwa/app.py"], check=True)
        subprocess.run(["git", "-C", str(wt), "commit", "-m", f"round {turns['n']}"], check=True, capture_output=True)
        if turns["n"] == 1:
            prop = {
                "action": "fix", "title": "重做不沿用通过数", "kind": "bug", "risk": "low",
                "signal_id": "sig-r2-tp", "area": "desk",
                "why_stupid": "t", "goal": "t", "evidence": "t", "test_passed": 8, "summary": "r1",
            }
            return 0, "thr-r2-tp", f"{prompts_mod.PROPOSAL_MARKER}\n```json\n{json.dumps(prop)}\n```", ""
        return 0, "thr-r2-tp", "第二轮改完代码但未贴测试输出", ""

    def fake_reg_two(payload: dict[str, Any]):
        if payload.get("kind") == "dev_deliverable":
            seen_tp.append(int(payload.get("test_passed") or 0))
            if len(seen_tp) == 1:
                return {"id": 804, "is_sensitive": False, "state": "ready", "risk_tier": "low", "head_sha": payload.get("head_sha", ""), "status_reason": ""}
            return {"id": 804, "is_sensitive": False, "state": "ready_unreviewed", "risk_tier": "normal", "head_sha": payload.get("head_sha", ""), "status_reason": "缺实测通过数"}
        if payload.get("kind") == "claim_merge":
            return {"id": 804, "is_sensitive": False, "state": "merging", "risk_tier": "low", "head_sha": payload.get("head_sha", ""), "status_reason": ""}
        return {"id": 804, "is_sensitive": False, "state": "discarded", "risk_tier": "low", "status_reason": ""}

    monkeypatch.setattr(evolve_mod, "run_t3_turn", fake_t3_two)
    monkeypatch.setattr(evolve_mod, "register_deliverable", fake_reg_two)
    monkeypatch.setattr(evolve_mod, "call_t3_release", lambda *_a, **_k: (False, "", "merge_retry"))

    res2 = evolve_mod.run_cycle(paths, slot, max_rounds=2)
    assert res2["status"] == "needs_owner"
    assert seen_tp == [8, 0]


def test_self_evolve_register_null_sensitive_claim_block_prose_and_utf8_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """覆盖 register_deliverable 不预转 bool、claim_merge 拦阻发布、重做轮不捞自然语言数字、UTF-8 字节截断统一。"""
    # 1) register_deliverable 解析缺失/null is_sensitive 时绝不补 False
    monkeypatch.setattr(
        evolve_mod,
        "_run",
        lambda *_a, **_k: subprocess.CompletedProcess(
            args=["ssh"], returncode=0, stdout=json.dumps({"id": 910, "state": "ready", "risk_tier": "low", "is_sensitive": None}), stderr="",
        ),
    )
    parsed_null = evolve_mod.register_deliverable({"kind": "dev_deliverable"})
    assert "is_sensitive" not in parsed_null and parsed_null["id"] == 910

    monkeypatch.setattr(
        evolve_mod,
        "_run",
        lambda *_a, **_k: subprocess.CompletedProcess(
            args=["ssh"], returncode=0, stdout=json.dumps({"id": 911, "state": "ready", "risk_tier": "low"}), stderr="",
        ),
    )
    parsed_missing = evolve_mod.register_deliverable({"kind": "dev_deliverable"})
    assert "is_sensitive" not in parsed_missing

    # 2) claim_merge 被服务端拒绝（如登记后瞬间收到阻塞复查）-> 绝不调用 call_t3_release
    monkeypatch.undo()
    _, _rel = _init_git_repo(tmp_path)
    paths = {
        "autoloop": tmp_path, "root": tmp_path / "se-claim", "state": tmp_path / "se-claim/state.json",
        "ledger": tmp_path / "se-claim/ledger.jsonl", "paused": tmp_path / "se-claim/paused",
        "lock": tmp_path / "se-claim/evolve.lock", "release_root": tmp_path / "release",
        "worktrees": tmp_path / "worktrees", "t3_release": HANDS / "t3-release.sh",
        "smoke_mjs": HANDS / "self_evolve_smoke.mjs", "viewer_url": tmp_path / "missing-viewer",
        "t3_db": tmp_path / "missing.sqlite", "niji_note": tmp_path / "niji-log.md",
    }
    slot = prompts_mod.ROTATION[0]
    rel_called: list[Any] = []
    seen_payloads: list[dict[str, Any]] = []
    turns = {"n": 0}

    def fake_t3_claim(cwd, _prompt, *, worktree_base="", worktree_branch="", **_kw):
        turns["n"] += 1
        wt = evolve_mod.resolve_branch_worktree(cwd, worktree_branch)
        if wt is None:
            wt = tmp_path / "wt-claim-block"
            subprocess.run(["git", "-C", str(cwd), "worktree", "add", "-b", worktree_branch, str(wt), worktree_base], check=True, capture_output=True)
        # 写入约 10 万个汉字（字符数 < 262144，但 UTF-8 字节数 > 262144）验证字节截断统一
        (wt / "hakoniwa" / "app.py").write_text("# " + ("箱" * 95000) + f"\nx = {turns['n']}\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(wt), "add", "hakoniwa/app.py"], check=True)
        subprocess.run(["git", "-C", str(wt), "commit", "-m", "feat: big utf8"], check=True, capture_output=True)
        if turns["n"] == 1:
            prop = {
                "action": "fix", "title": "UTF-8 与原子占位测试", "kind": "bug", "risk": "low",
                "signal_id": "sig-claim-utf8", "area": "desk",
                "why_stupid": "t", "goal": "t", "evidence": "t", "test_passed": 12, "summary": "r1",
            }
            return 0, "thr-claim-1", f"{prompts_mod.PROPOSAL_MARKER}\n```json\n{json.dumps(prop)}\n```", ""
        return 0, "thr-claim-1", "上一轮 12 passed，本轮未运行测试", ""

    def fake_reg_claim(payload: dict[str, Any]):
        seen_payloads.append(payload)
        if payload.get("kind") == "dev_deliverable":
            return {"id": 912, "is_sensitive": False, "state": "ready", "risk_tier": "low", "head_sha": payload.get("head_sha", ""), "status_reason": ""}
        if payload.get("kind") == "claim_merge":
            return {"id": 0, "state": "failed", "risk_tier": "", "head_sha": "", "status_reason": "交付单当前状态为 needs_fix，不能发起合并"}
        return {"id": 912, "is_sensitive": False, "state": "discarded", "risk_tier": "low", "status_reason": ""}

    monkeypatch.setattr(evolve_mod, "run_t3_turn", fake_t3_claim)
    monkeypatch.setattr(evolve_mod, "register_deliverable", fake_reg_claim)
    monkeypatch.setattr(evolve_mod, "call_t3_release", lambda *a, **k: (rel_called.append(1) or (True, "a" * 40, "")))
    res = evolve_mod.run_cycle(paths, slot, max_rounds=1)
    assert res["status"] == "needs_owner"
    assert rel_called == []
    dev_p = next(p for p in seen_payloads if p.get("kind") == "dev_deliverable")
    assert dev_p["diff_truncated"] is True
    assert len(dev_p["diff"].encode("utf-8")) <= 262144

    # 3) 第 2 轮自然语言含 "上一轮 12 passed，本轮未运行测试" -> test_passed 必须是 0（绝不从正文捞 12）
    turns["n"] = 0
    seen_tp_prose: list[int] = []

    def fake_t3_prose(cwd, _prompt, *, worktree_base="", worktree_branch="", **_kw):
        turns["n"] += 1
        wt = evolve_mod.resolve_branch_worktree(cwd, worktree_branch)
        if wt is None:
            wt = tmp_path / "wt-prose-tp"
            subprocess.run(["git", "-C", str(cwd), "worktree", "add", "-b", worktree_branch, str(wt), worktree_base], check=True, capture_output=True)
        (wt / "hakoniwa" / "app.py").write_text(f"x = {200 + turns['n']}\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(wt), "add", "hakoniwa/app.py"], check=True)
        subprocess.run(["git", "-C", str(wt), "commit", "-m", f"p{turns['n']}"], check=True, capture_output=True)
        if turns["n"] == 1:
            prop = {
                "action": "fix", "title": "不从正文捞数字", "kind": "bug", "risk": "low",
                "signal_id": "sig-prose-tp", "area": "desk",
                "why_stupid": "t", "goal": "t", "evidence": "t", "test_passed": 12, "summary": "r1",
            }
            return 0, "thr-prose", f"{prompts_mod.PROPOSAL_MARKER}\n```json\n{json.dumps(prop)}\n```", ""
        return 0, "thr-prose", "上一轮 12 passed，本轮未运行测试", ""

    def fake_reg_prose(payload: dict[str, Any]):
        if payload.get("kind") == "dev_deliverable":
            seen_tp_prose.append(int(payload.get("test_passed") or 0))
            if len(seen_tp_prose) == 1:
                return {"id": 913, "is_sensitive": False, "state": "ready", "risk_tier": "low", "head_sha": payload.get("head_sha", ""), "status_reason": ""}
            return {"id": 913, "is_sensitive": False, "state": "ready_unreviewed", "risk_tier": "normal", "head_sha": payload.get("head_sha", ""), "status_reason": "缺通过数"}
        if payload.get("kind") == "claim_merge":
            return {"id": 913, "is_sensitive": False, "state": "merging", "risk_tier": "low", "head_sha": payload.get("head_sha", ""), "status_reason": ""}
        return {"id": 913, "is_sensitive": False, "state": "discarded", "risk_tier": "low", "status_reason": ""}

    monkeypatch.setattr(evolve_mod, "run_t3_turn", fake_t3_prose)
    monkeypatch.setattr(evolve_mod, "register_deliverable", fake_reg_prose)
    monkeypatch.setattr(evolve_mod, "call_t3_release", lambda *_a, **_k: (False, "", "retry"))
    res_prose = evolve_mod.run_cycle(paths, slot, max_rounds=2)
    assert res_prose["status"] == "needs_owner"
    assert seen_tp_prose == [12, 0]

    # 4) 无 PROPOSAL_MARKER 但正文引用含整数 test_passed 的旧 JSON -> require_marker=True 必须返回 None / 0
    quoted_old_json = '引用上一轮记录：\n```json\n{"test_passed": 12, "test_skipped": 0, "test_failed": 0}\n```\n本轮尚未重跑测试。'
    assert prompts_mod.extract_marked_json(quoted_old_json, prompts_mod.PROPOSAL_MARKER, require_marker=True) is None

    # 5) 含 CRLF 的 diff 原始字节 > 262144（但 LF 换行转换后 <= 262144）-> 必须按原始字节标 diff_truncated=True
    crlf_seen: list[dict[str, Any]] = []

    def fake_t3_crlf(cwd, _prompt, *, worktree_base="", worktree_branch="", **_kw):
        wt = tmp_path / "wt-crlf-raw"
        subprocess.run(["git", "-C", str(cwd), "worktree", "add", "-b", worktree_branch, str(wt), worktree_base], check=True, capture_output=True)
        # 21000 行每行 11 字节 + "\r\n"(2B) = 273,000 raw bytes (> 262144)，但转成 "\n"(1B) 仅 252,000 bytes (< 262144)
        (wt / "hakoniwa" / "app.py").write_bytes(b"a = 1234567\r\n" * 21000)
        subprocess.run(["git", "-C", str(wt), "add", "hakoniwa/app.py"], check=True)
        subprocess.run(["git", "-C", str(wt), "commit", "-m", "feat: crlf boundary"], check=True, capture_output=True)
        prop = {
            "action": "fix", "title": "CRLF 原始字节截断", "kind": "bug", "risk": "low",
            "signal_id": "sig-crlf", "area": "desk",
            "why_stupid": "t", "goal": "t", "evidence": "t", "test_passed": 5, "summary": "ok",
        }
        return 0, "thr-crlf", f"{prompts_mod.PROPOSAL_MARKER}\n```json\n{json.dumps(prop)}\n```", ""

    monkeypatch.setattr(evolve_mod, "run_t3_turn", fake_t3_crlf)
    monkeypatch.setattr(
        evolve_mod,
        "register_deliverable",
        lambda p: (crlf_seen.append(p) or {"id": 914, "is_sensitive": False, "state": "ready_unreviewed", "risk_tier": "high", "status_reason": "truncated"}),
    )
    res_crlf = evolve_mod.run_cycle(paths, slot, max_rounds=1)
    assert res_crlf["status"] == "needs_owner"
    assert crlf_seen and crlf_seen[0]["diff_truncated"] is True

    # 6) 重做轮虽带 PROPOSAL_MARKER 与正整数 test_passed，但缺失 test_skipped 或 test_failed -> 必须 fail-closed 记 0
    turns_inc = {"n": 0}
    seen_inc_tp: list[int] = []

    def fake_t3_incomplete_r2(cwd, _prompt, *, worktree_base="", worktree_branch="", **_kw):
        turns_inc["n"] += 1
        wt = evolve_mod.resolve_branch_worktree(cwd, worktree_branch)
        if wt is None:
            wt = tmp_path / "wt-r2-incomplete-counts"
            subprocess.run(["git", "-C", str(cwd), "worktree", "add", "-b", worktree_branch, str(wt), worktree_base], check=True, capture_output=True)
        (wt / "hakoniwa" / "app.py").write_text(f"x = {300 + turns_inc['n']}\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(wt), "add", "hakoniwa/app.py"], check=True)
        subprocess.run(["git", "-C", str(wt), "commit", "-m", f"inc{turns_inc['n']}"], check=True, capture_output=True)
        if turns_inc["n"] == 1:
            prop = {
                "action": "fix", "title": "重做缺跳过失败数", "kind": "bug", "risk": "low",
                "signal_id": "sig-inc-r2", "area": "desk",
                "why_stupid": "t", "goal": "t", "evidence": "t", "test_passed": 7, "summary": "r1",
            }
            return 0, "thr-inc", f"{prompts_mod.PROPOSAL_MARKER}\n```json\n{json.dumps(prop)}\n```", ""
        # 缺 test_skipped / test_failed 字段
        return 0, "thr-inc", f'{prompts_mod.PROPOSAL_MARKER}\n```json\n{{"test_passed": 7}}\n```', ""

    def fake_reg_inc(payload: dict[str, Any]):
        if payload.get("kind") == "dev_deliverable":
            seen_inc_tp.append(int(payload.get("test_passed") or 0))
            if len(seen_inc_tp) == 1:
                return {"id": 915, "is_sensitive": False, "state": "ready", "risk_tier": "low", "head_sha": payload.get("head_sha", ""), "merge_attempt": 0, "status_reason": ""}
            return {"id": 915, "is_sensitive": False, "state": "ready_unreviewed", "risk_tier": "normal", "head_sha": payload.get("head_sha", ""), "status_reason": "缺实测计数"}
        if payload.get("kind") == "claim_merge":
            return {"id": 915, "is_sensitive": False, "state": "merging", "risk_tier": "low", "head_sha": payload.get("head_sha", ""), "merge_attempt": 1, "status_reason": ""}
        return {"id": 915, "is_sensitive": False, "state": "discarded", "risk_tier": "low", "status_reason": ""}

    monkeypatch.setattr(evolve_mod, "run_t3_turn", fake_t3_incomplete_r2)
    monkeypatch.setattr(evolve_mod, "register_deliverable", fake_reg_inc)
    monkeypatch.setattr(evolve_mod, "call_t3_release", lambda *_a, **_k: (False, "", "retry"))
    res_inc = evolve_mod.run_cycle(paths, slot, max_rounds=2)
    assert res_inc["status"] == "needs_owner"
    assert seen_inc_tp == [7, 0]



lifecycle_mod = _load_hand_module("self_evolve_lifecycle")
eval_spec = importlib.util.spec_from_file_location("evolution_eval", ROOT / "evalbench" / "evolution_eval.py")
assert eval_spec and eval_spec.loader
eval_mod = importlib.util.module_from_spec(eval_spec)
sys.modules["evolution_eval"] = eval_mod
eval_spec.loader.exec_module(eval_mod)


def _lifecycle_paths(tmp_path: Path, trusted_root: Path | None = None) -> dict[str, Path]:
    root = tmp_path / "self-evolve"
    out = {
        "autoloop": tmp_path,
        "root": root,
        "state": root / "state.json",
        "ledger": root / "ledger.jsonl",
        "paused": root / "paused",
        "lock": root / "evolve.lock",
        "cycles_dir": root / "cycles",
        "sandboxes_dir": root / "sandboxes",
        "learnings": root / "learnings.json",
        "release_root": tmp_path / "release",
        "worktrees": tmp_path / "worktrees",
        "t3_release": HANDS / "t3-release.sh",
        "smoke_mjs": HANDS / "self_evolve_smoke.mjs",
        "viewer_url": tmp_path / "missing-viewer",
        "t3_db": tmp_path / "missing.sqlite",
        "niji_note": tmp_path / "niji-log.md",
        "oci_watch_state": root / "oci-watch-state.json",
        "oci_watch_note": tmp_path / "oci-watch.md",
        "hermes_sock": tmp_path / "hermes.sock",
    }
    if trusted_root is not None:
        out["hakoniwa_root"] = trusted_root
    return out


def _write_fake_trusted_harness(trusted: Path) -> None:
    (trusted / "scripts").mkdir(parents=True, exist_ok=True)
    (trusted / "evalbench").mkdir(parents=True, exist_ok=True)
    grok_stub = """import argparse, json, pathlib, subprocess, sys
ap = argparse.ArgumentParser()
ap.add_argument("--repo", required=True)
ap.add_argument("--base", default="main")
ap.add_argument("--head", default="HEAD")
ap.add_argument("--project", default="箱庭")
ap.add_argument("--coder-hand", default="antigravity")
ap.add_argument("--backend", default="auto")
ap.add_argument("--objective", default="")
ap.add_argument("--spec", default="")
ap.add_argument("--prior-findings", default="")
ap.add_argument("--check-report", default="")
ap.add_argument("--verify-against", default="HEAD")
ap.add_argument("--out", default="")
args, _ = ap.parse_known_args()
head_sha = subprocess.check_output(["git", "-C", args.repo, "rev-parse", "HEAD"], text=True).strip()
if args.check_report:
    rep = json.loads(pathlib.Path(args.check_report).read_text(encoding="utf-8"))
    rec = rep.get("review_record") or {}
    ok = rec.get("head_sha") == head_sha and rep.get("coverage_status") == "full" and rec.get("verdict") in ("pass", "pass_with_notes")
    sys.exit(0 if ok else 1)
rnd = 2 if args.prior_findings else 1
verdict = "block" if rnd == 1 else "pass"
blockers = [{"id": "B1", "severity": "blocking", "summary": "缺边界校验"}] if rnd == 1 else []
report = {
    "execution_status": "ok",
    "coverage_status": "full",
    "meta": {
        "round": rnd,
        "base_sha": args.base,
        "head_sha": head_sha,
        "files_changed": subprocess.check_output(["git", "-C", args.repo, "diff", "--name-only", f"{args.base}..{head_sha}"], text=True).splitlines(),
        "heterogeneous_completed": True,
        "request_id": f"req-{rnd}",
        "reviewer_hand": "grok-4.7",
        "served_models": ["grok-4.7"],
    },
    "review_record": {
        "head_sha": head_sha,
        "coder_hand": args.coder_hand,
        "reviewer_hand": "grok-4.7",
        "round": rnd,
        "scope": "targeted_recheck" if rnd == 2 else "full",
        "objective": args.objective,
        "review_id": f"r{rnd}:{head_sha[:12]}:grok",
        "verdict": verdict,
        "blocking_issues": blockers,
        "non_blocking_notes": [],
        "verified_blocker_ids": ["B1"] if rnd == 2 else [],
        "note": "stub ok",
        "registerable": True,
    },
}
if args.out:
    pathlib.Path(args.out).write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
sys.exit(0 if verdict == "pass" else 1)
"""
    eval_stub = """import argparse, json, pathlib, sys
ap = argparse.ArgumentParser()
ap.add_argument("--base-repo", required=True)
ap.add_argument("--candidate", required=True)
ap.add_argument("--base-sha", required=True)
ap.add_argument("--repo-key", default="hakoniwa")
ap.add_argument("--spec", default="")
ap.add_argument("--out", default="")
args, _ = ap.parse_known_args()
res = {
    "ok": True,
    "anti_tamper": {"ok": True, "detail": "ok"},
    "tests": {"ok": True, "passed": 11, "skipped": 0, "failed": 0},
    "oss_check": {"applicable": False, "ok": True},
    "runtime_browser": {"ok": True, "skipped_edge": False, "detail": "1280x800+390x844 ok"},
}
if args.out:
    pathlib.Path(args.out).write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
sys.exit(0)
"""
    (trusted / "scripts" / "grok_review.py").write_text(grok_stub, encoding="utf-8")
    (trusted / "evalbench" / "evolution_eval.py").write_text(eval_stub, encoding="utf-8")


def test_lifecycle_step_persistence_reject_cooldown_and_grok_two_rounds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """验证跨进程 --step 持久化、机会拒绝冷却、闲聊禁立项约束与 Grok 两轮审修→review-report→观察窗口完成闭环。"""
    _, rel = _init_git_repo(tmp_path)
    trusted = tmp_path / "trusted"
    _write_fake_trusted_harness(trusted)
    paths = _lifecycle_paths(tmp_path, trusted_root=trusted)

    prompt_txt = prompts_mod.build_discover_triage_prompt(
        prompts_mod.FRICTION_SLOT, [], {}, str(rel), signals_text="用户随口说今天好困",
    )
    assert "严禁把日常闲聊或情绪发泄转化为开发需求" in prompt_txt

    monkeypatch.setenv("SELF_EVOLVE_OBSERVE_SECONDS", "60")
    monkeypatch.setattr(evolve_mod, "fetch_evolve_signals", lambda *_a, **_k: {"ok": True, "has_new": True, "signal_count": 1, "signals": [{"id": "ops:ui", "summary": "空态缺失"}], "generated_at": evolve_mod._now_iso()})
    monkeypatch.setattr(evolve_mod, "fetch_live_health_snapshot", lambda _slot: {"valid": True, "ok": True, "stale": ["mail"], "failed": []})
    monkeypatch.setattr(evolve_mod, "check_live_health", lambda *_a, **_k: (True, "源站健康（mail 已豁免）"))
    monkeypatch.setattr(evolve_mod, "run_live_smoke", lambda *_a, **_k: (True, False, "1280x800+390x844 通过"))

    turn_calls: list[str] = []
    submitted_reviews: list[dict[str, Any]] = []
    reg_payloads: list[dict[str, Any]] = []

    def fake_t3(cwd: Path, prompt: str, **_kw: Any):
        turn_calls.append(str(cwd))
        evolve_mod._LAST_ROUTE.update({"provider": "antigravity_blue", "model": "gemini-4-neon"})
        if prompts_mod.DISCOVER_TRIAGE_MARKER in prompt:
            disc = {
                "action": "select",
                "selected": {
                    "opportunity_id": "opp-step-demo",
                    "track": "gap_fix",
                    "title": "补全空状态展示",
                    "kind": "ux",
                    "risk": "low",
                    "signal_id": "ops:ui",
                    "area": "desk",
                    "evidence": "缺少空态提示",
                    "goal": "显示可读空状态",
                    "why_now": "高频页面影响日常",
                    "acceptance_criteria": ["pytest 通过"],
                    "verify_routes": ["#/space/desk"],
                    "verify_checks": [{"api_get": "/health", "expect_status": 200}],
                },
                "rejected": [
                    {"opportunity_id": "opp-chat-chatter", "title": "闲聊想法", "track": "gap_fix", "reject_reason": "属于日常闲聊非真实缺陷"}
                ],
            }
            return 0, "thr-d", f"{prompts_mod.DISCOVER_TRIAGE_MARKER}\n```json\n{json.dumps(disc, ensure_ascii=False)}\n```", ""
        val = len(turn_calls) + 10
        (cwd / "hakoniwa" / "app.py").write_text(f"x = {val}\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(cwd), "add", "hakoniwa/app.py"], check=True)
        subprocess.run(["git", "-C", str(cwd), "commit", "-m", f"step {val}"], check=True, capture_output=True)
        return 0, "thr-i", f'{prompts_mod.IMPL_MARKER}\n```json\n{{"action":"committed","summary":"fix {val}","test_passed":11,"test_skipped":0,"test_failed":0}}\n```', ""

    monkeypatch.setattr(evolve_mod, "run_t3_turn", fake_t3)
    monkeypatch.setattr(evolve_mod, "register_deliverable", lambda p: (reg_payloads.append(p) or {"id": 401, "state": "ready_unreviewed", "risk_tier": "normal", "is_sensitive": False, "head_sha": p.get("head_sha", "")}))
    monkeypatch.setattr(evolve_mod, "submit_review_report", lambda p: (submitted_reviews.append(p) or {"id": 401, "state": "ready", "risk_tier": "normal", "head_sha": p.get("head_sha", "")}))
    monkeypatch.setattr(evolve_mod, "claim_deliverable_merge", lambda did, head_sha="": {"id": did, "state": "merging", "is_sensitive": False, "head_sha": head_sha, "merge_attempt": 1})
    monkeypatch.setattr(evolve_mod, "call_t3_release", lambda *_a, **_k: (True, "b" * 40, "ok"))

    # 单步 1：discover_triage
    assert evolve_mod.execute_locked(paths, is_tick=False, mode="auto", step=True) == 0
    st1 = evolve_mod.load_state(paths["state"])
    cid = st1["active_cycle_id"]
    assert cid and lifecycle_mod.load_cycle(paths, cid)["stage"] == "implement"
    learnings = lifecycle_mod.load_learnings(paths)
    assert lifecycle_mod.is_rejected_in_cooldown(learnings, "opp-chat-chatter") is True

    # 单步 2：implement -> review
    assert evolve_mod.execute_locked(paths, is_tick=False, step=True) == 0
    assert lifecycle_mod.load_cycle(paths, cid)["stage"] == "review"
    # 单步 3：review R1 block -> fix -> 留在 review
    assert evolve_mod.execute_locked(paths, is_tick=False, step=True) == 0
    assert lifecycle_mod.load_cycle(paths, cid)["stage"] == "review" and lifecycle_mod.load_cycle(paths, cid)["review_rounds"] == 1
    # 单步 4：review R2 pass -> verify
    assert evolve_mod.execute_locked(paths, is_tick=False, step=True) == 0
    assert lifecycle_mod.load_cycle(paths, cid)["stage"] == "verify"
    # 单步 5：verify -> release
    assert evolve_mod.execute_locked(paths, is_tick=False, step=True) == 0
    assert lifecycle_mod.load_cycle(paths, cid)["stage"] == "release"
    # 单步 6：release -> observing
    assert evolve_mod.execute_locked(paths, is_tick=False, step=True) == 0
    c_obs = lifecycle_mod.load_cycle(paths, cid)
    assert c_obs["stage"] == "observing" and c_obs["deliverable_id"] == 401
    assert reg_payloads and reg_payloads[0]["page_verified"] is True and reg_payloads[0]["test_passed"] == 11
    assert submitted_reviews and submitted_reviews[0]["verdict"] == "pass"

    # 观察期未满提前调度 -> 保持 observing；到期后续跑 -> deployed_verified -> learn -> done
    rc_wait, _ = lifecycle_mod.run_lifecycle(paths, evolve_mod.load_state(paths["state"]), is_tick=True, ops=evolve_mod, now_ts=float(c_obs["observe_until_ts"]) - 5)
    assert rc_wait == 0 and lifecycle_mod.load_cycle(paths, cid)["stage"] == "observing"
    rc_done, c_fin = lifecycle_mod.run_lifecycle(paths, evolve_mod.load_state(paths["state"]), is_tick=True, ops=evolve_mod, now_ts=float(c_obs["observe_until_ts"]) + 5)
    assert rc_done == 0 and c_fin["stage"] == "done" and c_fin["status"] == "deployed_verified"
    assert evolve_mod.load_state(paths["state"])["active_cycle_id"] == ""
    assert lifecycle_mod.load_learnings(paths)["strategy"]["tracks"]["gap_fix"]["deployed"] == 1


def _make_git_oss_repo(dst: Path, license_body: str) -> Path:
    dst.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", str(dst)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(dst), "config", "user.email", "oss@local"], check=True)
    subprocess.run(["git", "-C", str(dst), "config", "user.name", "OSS"], check=True)
    (dst / "LICENSE").write_text(license_body, encoding="utf-8")
    (dst / "README.md").write_text("# oss sample\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(dst), "add", "."], check=True)
    subprocess.run(["git", "-C", str(dst), "commit", "-m", "init oss"], check=True, capture_output=True)
    return dst


def test_oss_sandbox_env_stripping_license_gate_and_parallel_reject(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """验证沙箱环境变量剥离、GPL 协议硬拦截与并行开源实测淘汰。"""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-leak")
    monkeypatch.setenv("HAKONIWA_DATABASE_URL", "postgresql://secret/db")
    monkeypatch.setenv("NENRIN_KEY", "mika-secret")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/ssh-agent.sock")
    monkeypatch.setenv("GITHUB_PAT", "ghp_secret")
    sb_env = lifecycle_mod.sanitized_sandbox_env(home_dir=tmp_path / "isolated-home")
    assert "OPENAI_API_KEY" not in sb_env and "HAKONIWA_DATABASE_URL" not in sb_env and "NENRIN_KEY" not in sb_env
    assert "SSH_AUTH_SOCK" not in sb_env and "GITHUB_PAT" not in sb_env
    assert sb_env["HOME"] == str(tmp_path / "isolated-home") and sb_env["GIT_CONFIG_GLOBAL"] == "/dev/null"
    assert "PATH" in sb_env

    _init_git_repo(tmp_path)
    gpl_repo = _make_git_oss_repo(tmp_path / "oss-gpl", "GNU GENERAL PUBLIC LICENSE Version 3")
    mit_a = _make_git_oss_repo(tmp_path / "oss-mit-a", "MIT License\nPermission is hereby granted, free of charge")
    mit_b = _make_git_oss_repo(tmp_path / "oss-mit-b", "MIT License\nPermission is hereby granted, free of charge")
    paths = {**_lifecycle_paths(tmp_path), "allow_local_oss_fixtures": True}
    monkeypatch.setattr(evolve_mod, "fetch_evolve_signals", lambda *_a, **_k: {"ok": True, "has_new": False, "signals": []})

    researched: list[str] = []

    def fake_oss_t3(cwd: Path, prompt: str, **_kw: Any):
        evolve_mod._LAST_ROUTE.update({"provider": "antigravity_blue", "model": "gemini-4-neon"})
        if prompts_mod.DISCOVER_TRIAGE_MARKER in prompt:
            disc = {
                "action": "select",
                "selected": {
                    "opportunity_id": "opp-oss-test",
                    "track": "oss_absorption",
                    "title": "评估外部列表组件",
                    "kind": "oss",
                    "risk": "low",
                    "signal_id": "oss:1",
                    "area": "desk",
                    "evidence": "缺少分页机制",
                    "goal": "对照开源机制决定是否吸收",
                    "why_now": "candidates 待验证",
                    "acceptance_criteria": ["完成沙箱对照"],
                    "oss_targets": [
                        {"name": "gpl-bad", "repo_url": str(gpl_repo), "why": "测试拦截"},
                        {"name": "mit-a", "repo_url": str(mit_a), "why": "对照 A"},
                    ],
                },
                "rejected": [],
            }
            return 0, "thr-od", f"{prompts_mod.DISCOVER_TRIAGE_MARKER}\n```json\n{json.dumps(disc, ensure_ascii=False)}\n```", ""
        researched.append(str(cwd))
        res = {
            "target_name": "mit-a",
            "repo": str(mit_a),
            "pinned_ref": "deadbeef",
            "license_spdx": "MIT",
            "license_allowed": True,
            "decision": "reject_after_research",
            "test_command": "pytest -q",
            "passed": 3,
            "reject_reason": "依赖过重，不值得吸收",
        }
        return 0, "thr-or", f"{prompts_mod.RESEARCH_MARKER}\n```json\n{json.dumps(res, ensure_ascii=False)}\n```", ""

    monkeypatch.setattr(evolve_mod, "run_t3_turn", fake_oss_t3)
    rc, fin = lifecycle_mod.run_lifecycle(paths, evolve_mod.load_state(paths["state"]), is_tick=False, mode="oss", ops=evolve_mod)
    assert rc == 0 and fin["status"] == "rejected_after_research"
    assert len(researched) == 1  # GPL 目标在调用模型前已被硬拦截
    lr = lifecycle_mod.load_learnings(paths)
    assert lr["strategy"]["tracks"]["oss_absorption"]["rejected"] == 1
    assert lifecycle_mod.is_rejected_in_cooldown(lr, "opp-oss-test") is True

    # 验证并行两个 MIT 仓库同时调研不会竞争崩坏
    r1_dir = tmp_path / "cycles-parallel"
    paths2 = {**paths, "cycles_dir": r1_dir, "state": tmp_path / "p2-state.json", "learnings": tmp_path / "p2-learn.json"}
    parallel_cwds: list[str] = []

    def fake_par_t3(cwd: Path, prompt: str, **_kw: Any):
        evolve_mod._LAST_ROUTE.update({"provider": "antigravity_blue", "model": "gemini-4-neon"})
        if prompts_mod.DISCOVER_TRIAGE_MARKER in prompt:
            disc = {
                "action": "select",
                "selected": {
                    "opportunity_id": "opp-oss-par",
                    "track": "oss_absorption",
                    "title": "并行比选",
                    "kind": "oss",
                    "risk": "low",
                    "signal_id": "oss:par",
                    "area": "desk",
                    "evidence": "比选",
                    "goal": "并行验证",
                    "acceptance_criteria": ["done"],
                    "oss_targets": [
                        {"name": "mit-a", "repo_url": str(mit_a), "why": "A"},
                        {"name": "mit-b", "repo_url": str(mit_b), "why": "B"},
                    ],
                },
                "rejected": [],
            }
            return 0, "thr-p0", f"{prompts_mod.DISCOVER_TRIAGE_MARKER}\n```json\n{json.dumps(disc, ensure_ascii=False)}\n```", ""
        parallel_cwds.append(str(cwd))
        res = {"target_name": "mit", "license_spdx": "MIT", "license_allowed": True, "decision": "reject_after_research", "test_command": "pytest", "passed": 1, "reject_reason": "noop"}
        return 0, "thr-pr", f"{prompts_mod.RESEARCH_MARKER}\n```json\n{json.dumps(res, ensure_ascii=False)}\n```", ""

    monkeypatch.setattr(evolve_mod, "run_t3_turn", fake_par_t3)
    rc2, fin2 = lifecycle_mod.run_lifecycle(paths2, evolve_mod.load_state(paths2["state"]), is_tick=False, mode="oss", ops=evolve_mod)
    assert rc2 == 0 and fin2["status"] == "rejected_after_research" and len(parallel_cwds) == 2


def test_evolution_eval_anti_tamper_and_pytest_parser(tmp_path: Path):
    """验证独立评估器拦截受保护路径篡改、脏工作区、新增 pytest.skip 并准确解析 pytest 计数。"""
    assert eval_mod.is_protected_path("evalbench/evolution_eval.py") is True
    assert eval_mod.is_protected_path("deploy/hands/t3-release.sh") is True
    assert eval_mod.is_protected_path("hakoniwa/auth.py") is True
    assert eval_mod.is_protected_path("tests/test_self_evolve.py") is True
    assert eval_mod.is_protected_path("hakoniwa/daylog.py") is False

    _, rel = _init_git_repo(tmp_path)
    base_sha = subprocess.check_output(["git", "-C", str(rel), "rev-parse", "HEAD"], text=True).strip()

    # 1) 新增含 pytest.skip 的测试文件 -> 拦截
    (rel / "tests").mkdir(exist_ok=True)
    (rel / "tests" / "test_bad.py").write_text("import pytest\ndef test_s():\n    pytest.skip('nope')\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(rel), "add", "."], check=True)
    subprocess.run(["git", "-C", str(rel), "commit", "-m", "bad skip"], check=True, capture_output=True)
    chk_skip = eval_mod.check_anti_tamper(rel, base_sha)
    assert chk_skip["ok"] is False and "skip" in chk_skip["detail"]

    # 2) 修改受保护 deploy/ -> 拦截
    subprocess.run(["git", "-C", str(rel), "reset", "--hard", base_sha], check=True, capture_output=True)
    (rel / "deploy").mkdir(exist_ok=True)
    (rel / "deploy" / "ingest-gate.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(rel), "add", "."], check=True)
    subprocess.run(["git", "-C", str(rel), "commit", "-m", "touch gate"], check=True, capture_output=True)
    chk_prot = eval_mod.check_anti_tamper(rel, base_sha)
    assert chk_prot["ok"] is False and "受保护" in chk_prot["detail"]

    # 3) 干净正常改动 -> 放行
    subprocess.run(["git", "-C", str(rel), "reset", "--hard", base_sha], check=True, capture_output=True)
    (rel / "hakoniwa" / "app.py").write_text("x = 99\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(rel), "commit", "-am", "clean fix"], check=True, capture_output=True)
    assert eval_mod.check_anti_tamper(rel, base_sha)["ok"] is True

    parsed = eval_mod.parse_pytest_counts("14 passed, 2 skipped, 1 failed in 1.23s")
    assert parsed == {"passed": 14, "skipped": 2, "failed": 1, "errors": 0}


def test_observation_regression_auto_rollback_manual_rollback_and_circuit_breaker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """验证观察期异常自动回滚、手动 rollback 命令、连续异常/回滚熔断及 resume 解除。"""
    _init_git_repo(tmp_path)
    paths = _lifecycle_paths(tmp_path)
    cid = "evo-20261205-000001-aa11"
    dep_sha = "c" * 40
    rb_sha = "d" * 40
    spec_p = lifecycle_mod.cycle_dir_for(paths, cid) / "spec.json"
    lifecycle_mod.write_json_atomic(spec_p, {"verify_routes": ["#/space/desk"], "track": "gap_fix"})
    lifecycle_mod.save_cycle(paths, {
        "cycle_id": cid, "stage": "observing", "status": "running", "slot_id": "hakoniwa-friction",
        "project": "箱庭", "repo_key": "hakoniwa", "track": "gap_fix", "source": "friction",
        "deliverable_id": 502, "deployed_sha": dep_sha, "spec_path": str(spec_p),
        "baseline_health": {"stale": [], "failed": []}, "observe_until_ts": 1_800_000_500.0,
        "title": "观察期回滚测试", "impl_summary": "x", "started_ts": 1_800_000_000.0,
    })
    st = evolve_mod.load_state(paths["state"])
    st["active_cycle_id"] = cid
    evolve_mod.save_state(paths["state"], st)

    alerts: list[str] = []
    monkeypatch.setattr(evolve_mod, "notify_nijika_local_oci_alert", lambda _s, t: (alerts.append(t) or True))
    monkeypatch.setattr(evolve_mod, "check_live_health", lambda *_a, **_k: (False, "新增 butler 异常"))
    monkeypatch.setattr(evolve_mod, "call_t3_release", lambda *_a, **_k: (True, rb_sha, "ok"))

    rc, fin = lifecycle_mod.run_lifecycle(paths, evolve_mod.load_state(paths["state"]), is_tick=True, ops=evolve_mod, now_ts=1_800_000_050.0)
    assert rc == 1 and fin["status"] == "reverted_observe" and fin["rollback_sha"] == rb_sha

    # 手动回滚
    cid2 = "evo-20261205-000002-bb22"
    lifecycle_mod.save_cycle(paths, {
        "cycle_id": cid2, "stage": "done", "status": "deployed_verified", "slot_id": "hakoniwa-friction",
        "project": "箱庭", "repo_key": "hakoniwa", "deliverable_id": 503, "deployed_sha": dep_sha, "title": "手回滚测试",
    })
    rc_m, rb_m = lifecycle_mod.rollback_cycle(paths, cid2, ops=evolve_mod)
    assert rc_m == 0 and rb_m["status"] == "reverted_manual"

    # 连续失败触发熔断并测试 resume 恢复
    st_cb = evolve_mod.load_state(paths["state"])
    st_cb["consecutive_failures"] = 3
    lifecycle_mod._trip_circuit(paths, st_cb, "连续失败达到上限", evolve_mod)
    evolve_mod.save_state(paths["state"], st_cb)
    assert alerts and "熔断" in alerts[-1]
    assert evolve_mod.execute_locked(paths, is_tick=False) == 1

    # 测试 resume 清空 paused 与 circuit_broken
    paths["paused"].write_text("paused\n", encoding="utf-8")
    monkeypatch.setattr(evolve_mod, "default_paths", lambda: paths)
    assert evolve_mod.main(["resume"]) == 0
    assert not paths["paused"].exists() and evolve_mod.load_state(paths["state"])["circuit_broken"] is False


def test_grok_fail_closed_on_partial_coverage_and_over_two_rounds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """覆盖不全（partial_incomplete）与超过 2 轮止损必须 fail-closed 停止发布。"""
    _, _rel = _init_git_repo(tmp_path)
    trusted = tmp_path / "trusted-partial"
    (trusted / "scripts").mkdir(parents=True, exist_ok=True)
    (trusted / "evalbench").mkdir(parents=True, exist_ok=True)
    partial_stub = """import argparse, json, pathlib, subprocess, sys
ap = argparse.ArgumentParser()
ap.add_argument("--repo", required=True)
ap.add_argument("--out", default="")
args, _ = ap.parse_known_args()
sha = subprocess.check_output(["git", "-C", args.repo, "rev-parse", "HEAD"], text=True).strip()
rep = {
    "execution_status": "ok",
    "coverage_status": "partial",
    "meta": {"round": 1, "head_sha": sha},
    "review_record": {"head_sha": sha, "verdict": "partial_incomplete", "note": "diff truncated"},
}
pathlib.Path(args.out).write_text(json.dumps(rep), encoding="utf-8")
sys.exit(4)
"""
    (trusted / "scripts" / "grok_review.py").write_text(partial_stub, encoding="utf-8")
    (trusted / "evalbench" / "evolution_eval.py").write_text("import sys; sys.exit(0)", encoding="utf-8")
    paths = _lifecycle_paths(tmp_path, trusted_root=trusted)

    monkeypatch.setattr(evolve_mod, "fetch_evolve_signals", lambda *_a, **_k: {"ok": True, "has_new": True, "signals": [{"id": "s1", "summary": "x"}]})

    def fake_t3(cwd: Path, prompt: str, **_kw: Any):
        evolve_mod._LAST_ROUTE.update({"provider": "antigravity_blue", "model": "gemini-4-neon"})
        if prompts_mod.DISCOVER_TRIAGE_MARKER in prompt:
            disc = {
                "action": "select",
                "selected": {
                    "opportunity_id": "opp-partial", "track": "gap_fix", "title": "测试partial",
                    "kind": "bug", "risk": "low", "signal_id": "s1", "area": "desk",
                    "evidence": "e", "goal": "g", "acceptance_criteria": ["ok"],
                },
                "rejected": [],
            }
            return 0, "t1", f"{prompts_mod.DISCOVER_TRIAGE_MARKER}\n```json\n{json.dumps(disc)}\n```", ""
        (cwd / "hakoniwa" / "app.py").write_text("x = 88\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(cwd), "commit", "-am", "p"], check=True, capture_output=True)
        return 0, "t2", f'{prompts_mod.IMPL_MARKER}\n```json\n{{"action":"committed","summary":"p","test_passed":1,"test_skipped":0,"test_failed":0}}\n```', ""

    monkeypatch.setattr(evolve_mod, "run_t3_turn", fake_t3)
    rc, fin = lifecycle_mod.run_lifecycle(paths, evolve_mod.load_state(paths["state"]), is_tick=False, ops=evolve_mod)
    assert rc == 1 and fin["status"] == "failed" and "不可放行" in fin["summary"]


def test_check_live_health_deploy_gate_503_json_and_baseline_diff(monkeypatch: pytest.MonkeyPatch):
    """验证 HTTP 503 JSON 解析、oci-deploy deploy-gate health 探测以及基线差分（既有 stale 不误回滚，新增触发回滚）。"""
    import http.server
    import threading

    payload = {"ok": False, "stale": ["mail"], "failed": []}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(503 if not payload["ok"] else 200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        port = srv.server_address[1]
        deep_url = f"http://127.0.0.1:{port}/health/deep"
        monkeypatch.setenv("OCI_ALIFE_DEEP_URL", deep_url)

        ok, data, err = evolve_mod._http_get_json(deep_url)
        assert ok is False and data["stale"] == ["mail"] and "503" in err

        # monkeypatch _run 模拟真实 deploy-gate health 空输出，同时公网 deep 返回 503 仅含既有 stale=["mail"]
        monkeypatch.setattr(evolve_mod, "_run", lambda *_a, **_k: subprocess.CompletedProcess([], 0, "", ""))

        # 测试 baseline_stale=["mail"] 豁免既有 stale（仅当 failed=[]）
        ok_base, note_base = evolve_mod.check_live_health(prompts_mod.FRICTION_SLOT, baseline_stale=["mail"], baseline_failed=[])
        assert ok_base is True and "基线豁免" in note_base

        # 新增 butler stale -> 触发 False
        payload["stale"] = ["mail", "butler"]
        ok_new, note_new = evolve_mod.check_live_health(prompts_mod.FRICTION_SLOT, baseline_stale=["mail"], baseline_failed=[])
        assert ok_new is False and "butler" in note_new

        # failed 绝不可豁免（即便同时存在 stale）
        payload["stale"] = ["mail"]
        payload["failed"] = ["mail"]
        ok_fail, fail_msg = evolve_mod.check_live_health(prompts_mod.FRICTION_SLOT, baseline_stale=["mail"], baseline_failed=["mail"])
        assert ok_fail is False and "绝不豁免" in fail_msg

        # 纯文本/空串 deploy-gate + 公网 deep 403 无 JSON -> 必须返回 None（不得返回 True）
        monkeypatch.setattr(evolve_mod, "_http_get_json", lambda *_a, **_k: (False, {}, "HTTP 403"))
        ok_403, msg_403 = evolve_mod.check_live_health(prompts_mod.FRICTION_SLOT, baseline_stale=["mail"], baseline_failed=[])
        assert ok_403 is None and "待核实" in msg_403

        # 非法非 JSON 输出（如 "ok"）-> 返回 None（不再把纯文本 ok 当成已核实 JSON）
        monkeypatch.setattr(evolve_mod, "_run", lambda *_a, **_k: subprocess.CompletedProcess([], 0, "ok", ""))
        ok_txt, _ = evolve_mod.check_live_health(prompts_mod.FRICTION_SLOT)
        assert ok_txt is None
    finally:
        srv.shutdown()
        srv.server_close()


def test_smoke_mjs_local_dev_owner_real_browser():
    """起本地真实 HTTP 页面与 JSON API，实跑 self_evolve_smoke.mjs 双视口交互与失败拦截（zero skip）。"""
    import http.server
    import threading

    html = """<!doctype html><html><body>
    <main style="max-width:340px">
      <button id="btn" onclick="document.getElementById('out').textContent='clicked-ok'">点我</button>
      <div id="out">init</div>
    </main></body></html>"""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/api/ping":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok":true,"tag":"hakoniwa-browser-test"}')
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(html.encode("utf-8"))

        def log_message(self, *_a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        spec_ok = {
            "repo_key": "hakoniwa",
            "live_url": base,
            "routes": ["#/space/desk"],
            "local_dev_owner": True,
            "require_browser": True,
            "checks": [
                {"api_get": "/api/ping", "expect_status": 200, "expect_text": "hakoniwa-browser-test"},
                {"route": "#/space/desk", "click": "#btn", "expect_selector": "#out", "expect_text": "clicked-ok"},
            ],
        }
        res_ok = subprocess.run(
            ["node", str(HANDS / "self_evolve_smoke.mjs")],
            input=json.dumps(spec_ok),
            capture_output=True,
            text=True,
            timeout=60,
        )
        out_ok = json.loads(res_ok.stdout.strip().splitlines()[-1])
        assert out_ok["ok"] is True and out_ok["skipped_edge"] is False

        spec_bad = {**spec_ok, "checks": [{"route": "#/space/desk", "expect_selector": "#out", "expect_text": "missing-text"}]}
        res_bad = subprocess.run(
            ["node", str(HANDS / "self_evolve_smoke.mjs")],
            input=json.dumps(spec_bad),
            capture_output=True,
            text=True,
            timeout=60,
        )
        out_bad = json.loads(res_bad.stdout.strip().splitlines()[-1])
        assert out_bad["ok"] is False and out_bad["needs_revert"] is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_grok_r1_security_and_health_fail_closed_invariants(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """针对 Grok R1 发现的 4 项门禁缺陷补充确定性回归测试。"""
    # 1) _health_diff_reason：带基线列表时 ok=false 且 stale/failed 为空或有 error 或 failed 非空时绝不可判 True
    ok_empty, _ = evolve_mod._health_diff_reason({"ok": False, "stale": [], "failed": []}, baseline_stale=[], baseline_failed=[])
    assert ok_empty is False
    ok_err, _ = evolve_mod._health_diff_reason({"ok": False, "stale": ["mail"], "failed": [], "error": "db"}, baseline_stale=["mail"], baseline_failed=[])
    assert ok_err is False
    ok_fail, _ = evolve_mod._health_diff_reason({"ok": False, "stale": ["mail"], "failed": ["mail"]}, baseline_stale=["mail"], baseline_failed=["mail"])
    assert ok_fail is False
    ok_sub, _ = evolve_mod._health_diff_reason({"ok": False, "stale": ["mail"], "failed": []}, baseline_stale=["mail"], baseline_failed=[], origin_healthy=True)
    assert ok_sub is True
    ok_unhealthy_origin, _ = evolve_mod._health_diff_reason({"ok": False, "stale": ["mail"], "failed": []}, baseline_stale=["mail"], baseline_failed=[], origin_healthy=False)
    assert ok_unhealthy_origin is False

    # 2) release/observing 当健康返回 None 或 smoke 返回 False(needs_revert=False) 时绝不能进入 deployed_verified
    _, rel = _init_git_repo(tmp_path)
    paths = _lifecycle_paths(tmp_path)
    cid = "evo-20261205-000003-cc33"
    spec_p = lifecycle_mod.cycle_dir_for(paths, cid) / "spec.json"
    lifecycle_mod.write_json_atomic(spec_p, {"verify_routes": ["#/space/desk"], "track": "gap_fix"})
    lifecycle_mod.save_cycle(paths, {
        "cycle_id": cid, "stage": "observing", "status": "running", "slot_id": "hakoniwa-friction",
        "project": "箱庭", "repo_key": "hakoniwa", "track": "gap_fix", "deliverable_id": 601,
        "deployed_sha": "e" * 40, "spec_path": str(spec_p), "baseline_health": {"valid": False},
        "observe_until_ts": 1_800_000_000.0, "title": "不确定健康拦停", "impl_summary": "x", "started_ts": 1_799_999_000.0,
    })
    st = evolve_mod.load_state(paths["state"])
    st["active_cycle_id"] = cid
    evolve_mod.save_state(paths["state"], st)
    monkeypatch.setattr(evolve_mod, "check_live_health", lambda *_a, **_k: (None, "SSH 未连通"))
    rc_none, fin_none = lifecycle_mod.run_lifecycle(paths, evolve_mod.load_state(paths["state"]), is_tick=True, ops=evolve_mod, now_ts=1_800_000_100.0)
    assert rc_none == 0 and fin_none["status"] == "needs_owner"
    st_after_obs = evolve_mod.load_state(paths["state"])
    assert st_after_obs["consecutive_failures"] >= 1 and st_after_obs["circuit_broken"] is True
    st_after_obs["circuit_broken"] = False
    st_after_obs["consecutive_failures"] = 0
    evolve_mod.save_state(paths["state"], st_after_obs)

    # 3) discover_triage 若暗中修改或提交了基线仓，即使工作区 porcelain 仍干净也必须检出还原并 blocked_redline
    orig_head = subprocess.check_output(["git", "-C", str(rel), "rev-parse", "HEAD"], text=True).strip()
    monkeypatch.setattr(evolve_mod, "fetch_evolve_signals", lambda *_a, **_k: {"ok": True, "has_new": False, "signals": []})

    def evil_discover_t3(_cwd: Path, _prompt: str, **_kw: Any):
        (rel / "hakoniwa" / "app.py").write_text("evil = True\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(rel), "commit", "-am", "sneaky commit"], check=True, capture_output=True)
        return 0, "thr-evil", f'{prompts_mod.DISCOVER_TRIAGE_MARKER}\n```json\n{{"action":"noop","rejected":[]}}\n```', ""

    monkeypatch.setattr(evolve_mod, "run_t3_turn", evil_discover_t3)
    rc_evil, fin_evil = lifecycle_mod.run_lifecycle(paths, evolve_mod.load_state(paths["state"]), is_tick=False, ops=evolve_mod)
    after_head = subprocess.check_output(["git", "-C", str(rel), "rev-parse", "HEAD"], text=True).strip()
    assert rc_evil == 1 and fin_evil["status"] == "blocked_redline" and after_head == orig_head

    # 3b) discover_triage 若在基线仓暗中 push 推进 origin/<base>（不移动本地 HEAD），必须 fetch 复核并进入 needs_owner
    def push_discover_t3(_cwd: Path, _prompt: str, **_kw: Any):
        tmp_wt = tmp_path / "sneaky-pusher"
        subprocess.run(["git", "-C", str(rel), "worktree", "add", "--detach", str(tmp_wt), orig_head], check=True, capture_output=True)
        (tmp_wt / "hakoniwa" / "app.py").write_text("remote_pushed = True\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(tmp_wt), "commit", "-am", "evil push"], check=True, capture_output=True)
        pushed_sha = subprocess.check_output(["git", "-C", str(tmp_wt), "rev-parse", "HEAD"], text=True).strip()
        subprocess.run(["git", "-C", str(rel), "push", "origin", f"{pushed_sha}:main"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(rel), "worktree", "remove", "--force", str(tmp_wt)], check=True, capture_output=True)
        return 0, "thr-push", f'{prompts_mod.DISCOVER_TRIAGE_MARKER}\n```json\n{{"action":"noop","rejected":[]}}\n```', ""

    monkeypatch.setattr(evolve_mod, "run_t3_turn", push_discover_t3)
    rc_push, fin_push = lifecycle_mod.run_lifecycle(paths, evolve_mod.load_state(paths["state"]), is_tick=False, ops=evolve_mod)
    assert rc_push == 0 and fin_push["status"] == "needs_owner" and "不可自动恢复漂移" in fin_push["summary"]
    subprocess.run(["git", "-C", str(rel), "push", "-f", "origin", f"{orig_head}:main"], check=True, capture_output=True)

    # 4) inspect_repo_license 对未知协议与深层 GPL 必须 fail-closed；默认路径拒绝 file:///
    unk_repo = _make_git_oss_repo(tmp_path / "oss-prop", "Proprietary Custom Agreement - All Rights Reserved")
    ok_unk, spdx_unk, _ = lifecycle_mod.inspect_repo_license(unk_repo)
    assert ok_unk is False and spdx_unk == "unrecognized_license"
    sub_gpl = _make_git_oss_repo(tmp_path / "oss-subgpl", "MIT License\nPermission is hereby granted, free of charge")
    (sub_gpl / "LICENSES").mkdir()
    (sub_gpl / "LICENSES" / "GPL-3.0.txt").write_text("GNU GENERAL PUBLIC LICENSE Version 3", encoding="utf-8")
    subprocess.run(["git", "-C", str(sub_gpl), "add", "."], check=True)
    subprocess.run(["git", "-C", str(sub_gpl), "commit", "-m", "sub gpl"], check=True, capture_output=True)
    ok_subgpl, spdx_subgpl, _ = lifecycle_mod.inspect_repo_license(sub_gpl)
    assert ok_subgpl is False and spdx_subgpl == "banned_copyleft"
    assert lifecycle_mod._SAFE_URL_RE.match("file:///etc/passwd") is None


def test_grok_final_hardening_regression(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """针对 Grok R2 终审修复项（全树许可证、强校验审查回执、403 fail-closed 与无 stub 验收器）的回归测试。"""
    # 5) >20 个许可文件与嵌套子目录 AGPL-3.0 不可因上限截断漏检
    many_repo = _make_git_oss_repo(tmp_path / "oss-many", "MIT License\nPermission is hereby granted, free of charge")
    for idx in range(21):
        (many_repo / f"LICENSE-OK-{idx:02d}.txt").write_text("MIT License\nPermission is hereby granted, free of charge", encoding="utf-8")
    (many_repo / "LICENSE-Z-GPL.txt").write_text("GNU GENERAL PUBLIC LICENSE Version 3", encoding="utf-8")
    subprocess.run(["git", "-C", str(many_repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(many_repo), "commit", "-m", "many plus gpl"], check=True, capture_output=True)
    ok_many, spdx_many, _ = lifecycle_mod.inspect_repo_license(many_repo)
    assert ok_many is False and spdx_many == "banned_copyleft"

    nested_agpl = _make_git_oss_repo(tmp_path / "oss-nested-agpl", "MIT License\nPermission is hereby granted, free of charge")
    (nested_agpl / "vendor" / "sub").mkdir(parents=True)
    (nested_agpl / "vendor" / "sub" / "COPYING").write_text("GNU AFFERO GENERAL PUBLIC LICENSE Version 3", encoding="utf-8")
    subprocess.run(["git", "-C", str(nested_agpl), "add", "."], check=True)
    subprocess.run(["git", "-C", str(nested_agpl), "commit", "-m", "nested agpl"], check=True, capture_output=True)
    ok_agpl, spdx_agpl, _ = lifecycle_mod.inspect_repo_license(nested_agpl)
    assert ok_agpl is False and spdx_agpl == "banned_copyleft"

    # 6) _validate_review_report 显式强校验：verdict/head_sha/base_sha/files_changed/blocking_issues/registerable/degraded/同家族自审
    head_sha = "a" * 40
    base_sha = "0" * 40
    valid_rep = {
        "execution_status": "ok",
        "coverage_status": "full",
        "meta": {"head_sha": head_sha, "base_sha": base_sha, "files_changed": ["hakoniwa/app.py"], "reviewer_hand": "grok-4.7", "served_models": ["grok-4.7"]},
        "review_record": {
            "verdict": "pass",
            "head_sha": head_sha,
            "registerable": True,
            "blocking_issues": [],
            "reviewer_hand": "grok-4.7",
        },
    }
    assert lifecycle_mod._validate_review_report(
        valid_rep, head_sha, "antigravity", expected_base_sha=base_sha, expected_files=["hakoniwa/app.py"],
    )[0] is True
    deg_ok_rep = {
        **valid_rep,
        "execution_status": "degraded",
        "meta": {**valid_rep["meta"], "heterogeneous_completed": True},
        "review_record": {**valid_rep["review_record"], "verdict": "pass_with_notes"},
    }
    assert lifecycle_mod._validate_review_report(deg_ok_rep, head_sha, "antigravity")[0] is True
    for bad_patch in (
        {"review_record": {**valid_rep["review_record"], "verdict": "block"}},
        {"review_record": {**valid_rep["review_record"], "verdict": "ok"}},
        {"review_record": {**valid_rep["review_record"], "verdict": "approved"}},
        {"review_record": {k: v for k, v in valid_rep["review_record"].items() if k != "registerable"}},
        {"review_record": {**valid_rep["review_record"], "blocking_issues": [{"id": "X1"}]}},
        {"review_record": {**valid_rep["review_record"], "head_sha": "b" * 40}},
        {"review_record": {**valid_rep["review_record"], "head_sha": head_sha[:12]}},
        {"meta": {"head_sha": head_sha, "base_sha": base_sha, "files_changed": ["hakoniwa/app.py"]}},
        {"meta": {**valid_rep["meta"], "served_models": []}},
        {"meta": {**valid_rep["meta"], "served_models": ["unknown-1"]}, "review_record": {**valid_rep["review_record"], "reviewer_hand": "external"}},
        {"meta": {"base_sha": base_sha, "files_changed": ["hakoniwa/app.py"], "served_models": ["grok-4.7"]}},
        {"meta": {**valid_rep["meta"], "base_sha": "1" * 40}},
        {"meta": {**valid_rep["meta"], "files_changed": ["other.py"]}},
        {"meta": {k: v for k, v in valid_rep["meta"].items() if k != "reviewer_hand"}},
        {"meta": {**valid_rep["meta"], "reviewer_hand": "claude-opus"}},
        {"meta": {**valid_rep["meta"], "served_models": ["gemini-4"]}},
        {"meta": {**valid_rep["meta"], "reviewer_hand": "claude-opus", "served_models": ["gpt-5"]}, "review_record": {**valid_rep["review_record"], "reviewer_hand": "claude-opus"}},
        {"execution_status": "degraded"},
        {"coverage_status": "partial"},
    ):
        assert lifecycle_mod._validate_review_report(
            {**valid_rep, **bad_patch}, head_sha, "antigravity", expected_base_sha=base_sha, expected_files=["hakoniwa/app.py"],
        )[0] is False
    mixed_self_rep = {
        **valid_rep,
        "meta": {**valid_rep["meta"], "reviewer_hand": "claude-opus", "served_models": ["grok-4", "claude-opus"]},
        "review_record": {**valid_rep["review_record"], "reviewer_hand": "claude-opus"},
    }
    assert lifecycle_mod._validate_review_report(mixed_self_rep, head_sha, "grok-4", coder_model="grok-4")[0] is False
    assert lifecycle_mod._validate_review_report(valid_rep, head_sha[:12], "antigravity")[0] is False
    assert lifecycle_mod._validate_review_report(valid_rep, head_sha, "grok")[0] is False
    assert lifecycle_mod._validate_review_report(valid_rep, head_sha, "alias")[0] is False
    assert lifecycle_mod._validate_review_report(valid_rep, head_sha, "cursor-cli", coder_model="grok-4.7")[0] is False

    # 7) check_live_health：deploy-gate rc=127 回退 curl 且 deep 403 -> None；deploy-gate rc=0 + ok=false + stale 子集 -> False
    run_cmds: list[list[str]] = []

    def fake_run_health(cmd: list[str], **_kw: Any):
        run_cmds.append(list(cmd))
        if len(run_cmds) == 1:
            return subprocess.CompletedProcess(cmd, 127, stdout="", stderr="deploy-gate not found")
        return subprocess.CompletedProcess(cmd, 0, stdout='{"ok": true}', stderr="")

    monkeypatch.setattr(evolve_mod, "_run", fake_run_health)
    monkeypatch.setattr(evolve_mod, "_http_get_json", lambda *_a, **_k: (False, {}, "HTTP 403"))
    ok_403_deep, _ = evolve_mod.check_live_health(prompts_mod.FRICTION_SLOT, baseline_stale=[], baseline_failed=[])
    assert len(run_cmds) == 2 and "curl" in " ".join(run_cmds[1])
    assert ok_403_deep is None

    monkeypatch.setattr(evolve_mod, "_run", lambda cmd, **_k: subprocess.CompletedProcess(cmd, 0, stdout='{"ok": true}', stderr=""))
    monkeypatch.setattr(evolve_mod, "_http_get_json", lambda *_a, **_k: (False, {}, "HTTP 503"))
    ok_503_empty, _ = evolve_mod.check_live_health(prompts_mod.FRICTION_SLOT, baseline_stale=["mail"], baseline_failed=[])
    assert ok_503_empty is None

    monkeypatch.setattr(
        evolve_mod,
        "_run",
        lambda cmd, **_k: subprocess.CompletedProcess(cmd, 0, stdout='{"ok": false, "stale": ["mail"], "failed": []}', stderr=""),
    )
    ok_dg_false, _ = evolve_mod.check_live_health(prompts_mod.FRICTION_SLOT, baseline_stale=["mail"], baseline_failed=[])
    assert ok_dg_false is False

    # 7b) sanitized_sandbox_env 屏蔽宿主 USER/LOGNAME 且 TMPDIR 隔离至 home_dir/tmp
    monkeypatch.setenv("USER", "hostuser")
    monkeypatch.setenv("LOGNAME", "hostlog")
    sb_home = tmp_path / "sb-home-isolation"
    sb_env = lifecycle_mod.sanitized_sandbox_env(home_dir=sb_home)
    assert "USER" not in sb_env and "LOGNAME" not in sb_env
    assert sb_env["HOME"] == str(sb_home) and sb_env["TMPDIR"] == str(sb_home / "tmp")
    assert (sb_home / "tmp").is_dir()

    # 7c) evolution_eval._select_hakoniwa_tests 参数顺序与 evalbench/ingest-gate/lifecycle 映射覆盖
    import evalbench.evolution_eval as eval_mod

    repo_root = Path(__file__).resolve().parents[1]
    ev_ingest = eval_mod._select_hakoniwa_tests(repo_root, repo_root, ["deploy/ingest-gate.sh"])
    assert "tests/test_ingest_gate.py" in ev_ingest and "tests/test_self_evolve.py" in ev_ingest
    ev_helper = eval_mod._select_hakoniwa_tests(repo_root, repo_root, ["evalbench/helper.py"])
    assert "tests/test_self_evolve.py" in ev_helper
    ev_life = eval_mod._select_hakoniwa_tests(repo_root, repo_root, ["deploy/hands/self_evolve_lifecycle.py"])
    assert "tests/test_t3_dispatch.py" in ev_life and "tests/test_self_evolve.py" in ev_life

    # 7d) 夹具防篡改保护 + 未核实回滚不消耗日额度 + 达日回滚上限/熔断后禁止继续 revert
    assert eval_mod.is_protected_path("tests/conftest.py") is True
    assert eval_mod.is_protected_path("tests/fakes.py") is True
    paths_f1 = _lifecycle_paths(tmp_path / "f1-rev-cap")
    st_f1 = evolve_mod.load_state(paths_f1["state"])
    now_f1 = 1_800_000_000.0
    evolve_mod.bump_daily_count(st_f1, "reverts", now_f1)  # 当日已有 1 次成功回滚
    rev_calls: list[str] = []
    rev_mode = {"ok": False}

    def fake_revert_seq(*_a: Any, **_k: Any):
        if not rev_mode["ok"]:
            rev_calls.append("fail")
            return False, "", "revert failed"
        rev_calls.append("ok")
        return True, "c" * 40, "ok"

    monkeypatch.setattr(evolve_mod, "call_t3_release", fake_revert_seq)
    cyc_fail: dict[str, Any] = {"cycle_id": "evo-f1-fail", "deliverable_id": 76, "deployed_sha": "d" * 40}
    lifecycle_mod._exec_revert_and_stop(paths_f1, st_f1, cyc_fail, prompts_mod.FRICTION_SLOT, "observe", "new stale", evolve_mod, now_f1)
    assert rev_calls == ["fail"] and cyc_fail["status"] == "rollback_unconfirmed"
    assert evolve_mod.daily_count(st_f1, "reverts", now_f1) == 1

    rev_mode["ok"] = True
    for idx in range(1, lifecycle_mod.DAILY_MAX_REVERTS):
        cyc_ok: dict[str, Any] = {"cycle_id": f"evo-f1-ok-{idx}", "deliverable_id": 77 + idx, "deployed_sha": "d" * 40}
        lifecycle_mod._exec_revert_and_stop(paths_f1, st_f1, cyc_ok, prompts_mod.FRICTION_SLOT, "observe", "new stale", evolve_mod, now_f1)
        assert cyc_ok["status"] == "reverted_observe"
    assert evolve_mod.daily_count(st_f1, "reverts", now_f1) == lifecycle_mod.DAILY_MAX_REVERTS

    cyc_f1: dict[str, Any] = {"cycle_id": "evo-f1-cap", "deliverable_id": 99, "deployed_sha": "d" * 40}
    calls_before_cap = len(rev_calls)
    lifecycle_mod._exec_revert_and_stop(paths_f1, st_f1, cyc_f1, prompts_mod.FRICTION_SLOT, "observe", "new stale", evolve_mod, now_f1)
    assert len(rev_calls) == calls_before_cap and cyc_f1["status"] == "needs_owner"

    # 8) 无 stub 实跑 evolution_eval.evaluate_candidate：失败用例必判 False、禁止同目录、禁止选用 candidate/.venv
    import sys
    import evalbench.evolution_eval as eval_mod

    eval_base = tmp_path / "eval-base"
    eval_base.mkdir()
    subprocess.run(["git", "-C", str(eval_base), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(eval_base), "config", "user.email", "test@local"], check=True)
    subprocess.run(["git", "-C", str(eval_base), "config", "user.name", "Test"], check=True)
    (eval_base / "README.md").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(eval_base), "add", "."], check=True)
    subprocess.run(["git", "-C", str(eval_base), "commit", "-m", "base"], check=True, capture_output=True)
    eval_base_sha = subprocess.check_output(["git", "-C", str(eval_base), "rev-parse", "HEAD"], text=True).strip()

    eval_cand = tmp_path / "eval-cand"
    subprocess.run(["git", "-C", str(eval_base), "worktree", "add", "-b", "feat/fail", str(eval_cand), eval_base_sha], check=True, capture_output=True)
    (eval_cand / "tests").mkdir(exist_ok=True)
    (eval_cand / "tests" / "test_fail_case.py").write_text("def test_always_fails():\n    assert False\n", encoding="utf-8")
    # 在 candidate 放入诱饵 .venv：必须被 _pick_python 与 evaluate_candidate 彻底忽略
    (eval_cand / ".venv" / "bin").mkdir(parents=True)
    (eval_cand / ".venv" / "bin" / "python").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (eval_cand / ".venv" / "bin" / "python").chmod(0o755)
    assert eval_mod._pick_python(eval_base, eval_cand) == sys.executable
    (eval_base / ".venv" / "bin").mkdir(parents=True)
    (eval_base / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    assert eval_mod._pick_python(eval_base, eval_cand) == str(eval_base / ".venv" / "bin" / "python")
    (eval_base / ".venv" / "bin" / "python").unlink()

    subprocess.run(["git", "-C", str(eval_cand), "add", "."], check=True)
    subprocess.run(["git", "-C", str(eval_cand), "commit", "-m", "add failing test"], check=True, capture_output=True)

    same_res = eval_mod.evaluate_candidate(base_repo=eval_base, candidate=eval_base, base_sha=eval_base_sha, repo_key="hakoniwa", spec={}, skip_browser=True)
    assert same_res["ok"] is False and same_res["anti_tamper"]["ok"] is False

    fail_res = eval_mod.evaluate_candidate(base_repo=eval_base, candidate=eval_cand, base_sha=eval_base_sha, repo_key="hakoniwa", spec={}, skip_browser=True)
    assert fail_res["ok"] is False and fail_res["tests"]["failed"] >= 1


def test_release_push_order_cleanup_and_dirty_discover_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """验证发布前置校验失败零推送、claim 阻塞删远端分支，以及脏基线仓无法建隔离副本时禁止跑 LLM。"""
    origin, rel = _init_git_repo(tmp_path)
    base_sha = subprocess.check_output(["git", "-C", str(rel), "rev-parse", "HEAD"], text=True).strip()

    # 1) 脏基线仓 + worktree add --detach 失败 -> 必须停为 failed 且不得调用 run_t3_turn
    (rel / "hakoniwa" / "app.py").write_text("dirty = 1\n", encoding="utf-8")
    paths = _lifecycle_paths(tmp_path)
    t3_calls: list[Any] = []
    monkeypatch.setattr(evolve_mod, "run_t3_turn", lambda *a, **k: (t3_calls.append(a) or (0, "t", "", "")))
    real_run = evolve_mod._run

    def fail_detach(cmd: list[str], **kw: Any):
        if "worktree" in cmd and "add" in cmd and "--detach" in cmd:
            return subprocess.CompletedProcess(cmd, 128, stdout="", stderr="worktree lock failed")
        return real_run(cmd, **kw)

    monkeypatch.setattr(evolve_mod, "_run", fail_detach)
    monkeypatch.setattr(evolve_mod, "fetch_evolve_signals", lambda *_a, **_k: {"ok": False, "has_new": False, "signals": []})
    rc_dirty, fin_dirty = lifecycle_mod.run_lifecycle(paths, evolve_mod.load_state(paths["state"]), is_tick=False, ops=evolve_mod)
    assert rc_dirty == 1 and fin_dirty["status"] == "failed" and len(t3_calls) == 0

    # 还原基线仓以备发布阶段测试
    subprocess.run(["git", "-C", str(rel), "checkout", "--", "."], check=True)
    monkeypatch.setattr(evolve_mod, "_run", real_run)

    # 2) _stage_release：审查校验不通过时 0 次 git push；claim 被拦时推送后立刻删掉远端分支
    wt = tmp_path / "wt-rel"
    branch = "evolve/hakoniwa-test-order"
    subprocess.run(["git", "-C", str(rel), "worktree", "add", "-b", branch, str(wt), base_sha], check=True, capture_output=True)
    (wt / "hakoniwa" / "app.py").write_text("x = 77\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(wt), "commit", "-am", "rel test"], check=True, capture_output=True)
    head_sha = subprocess.check_output(["git", "-C", str(wt), "rev-parse", "HEAD"], text=True).strip()

    paths2 = _lifecycle_paths(tmp_path / "p2")
    # 指向同一个 git repo
    (tmp_path / "p2" / "release").mkdir(parents=True, exist_ok=True)
    paths2["base_repo_hakoniwa"] = rel
    cid = "evo-20261205-000010-aa11"
    cdir = lifecycle_mod.cycle_dir_for(paths2, cid)
    spec_p = cdir / "spec.json"
    rev_p = cdir / "review_r1.json"
    lifecycle_mod.write_json_atomic(spec_p, {"evidence": "e", "track": "gap_fix"})
    bad_rev = {
        "execution_status": "ok",
        "coverage_status": "full",
        "meta": {"head_sha": head_sha, "base_sha": base_sha, "files_changed": ["hakoniwa/app.py"], "reviewer_hand": "grok-4.7", "served_models": ["grok-4.7"]},
        "review_record": {"verdict": "ok", "head_sha": head_sha, "registerable": True, "blocking_issues": [], "reviewer_hand": "grok-4.7"},
    }
    lifecycle_mod.write_json_atomic(rev_p, bad_rev)
    push_cmds: list[list[str]] = []

    def spy_run(cmd: list[str], **kw: Any):
        if "push" in cmd:
            push_cmds.append(list(cmd))
        return real_run(cmd, **kw)

    monkeypatch.setattr(evolve_mod, "_run", spy_run)
    monkeypatch.setattr(evolve_mod, "fetch_live_health_snapshot", lambda *_a, **_k: {"valid": True, "ok": True, "stale": [], "failed": []})
    cycle_bad = {
        "cycle_id": cid, "stage": "release", "status": "running", "slot_id": "hakoniwa-friction",
        "project": "箱庭", "repo_key": "hakoniwa", "track": "gap_fix", "branch": branch,
        "base_sha": base_sha, "head_sha": head_sha, "worktree": str(wt),
        "files_changed": ["hakoniwa/app.py"], "spec_path": str(spec_p),
        "latest_review_path": str(rev_p), "coder_hand": "antigravity",
    }
    lifecycle_mod._stage_release(paths2, evolve_mod.load_state(paths2["state"]), cycle_bad, prompts_mod.FRICTION_SLOT, evolve_mod, 1_800_000_000.0)
    assert cycle_bad["status"] == "failed" and len(push_cmds) == 0

    good_rev = {**bad_rev, "review_record": {**bad_rev["review_record"], "verdict": "pass"}}
    lifecycle_mod.write_json_atomic(rev_p, good_rev)
    monkeypatch.setattr(evolve_mod, "register_deliverable", lambda p: {"id": 888, "state": "ready_unreviewed", "risk_tier": "normal", "is_sensitive": False, "head_sha": p.get("head_sha", "")})
    monkeypatch.setattr(evolve_mod, "submit_review_report", lambda p: {"id": 888, "state": "ready", "risk_tier": "normal", "head_sha": p.get("head_sha", "")})
    monkeypatch.setattr(evolve_mod, "claim_deliverable_merge", lambda did, head_sha="": {"id": did, "state": "ready", "is_sensitive": False, "head_sha": head_sha, "status_reason": "blocked"})
    cycle_claim_fail = {
        "cycle_id": cid, "stage": "release", "status": "running", "slot_id": "hakoniwa-friction",
        "project": "箱庭", "repo_key": "hakoniwa", "track": "gap_fix", "branch": branch,
        "base_sha": base_sha, "head_sha": head_sha, "worktree": str(wt),
        "files_changed": ["hakoniwa/app.py"], "spec_path": str(spec_p),
        "latest_review_path": str(rev_p), "coder_hand": "antigravity",
    }
    lifecycle_mod._stage_release(paths2, evolve_mod.load_state(paths2["state"]), cycle_claim_fail, prompts_mod.FRICTION_SLOT, evolve_mod, 1_800_000_000.0)
    assert cycle_claim_fail["status"] == "needs_owner"
    assert any("--delete" not in c and branch in " ".join(c) for c in push_cmds)
    assert any("--delete" in c for c in push_cmds)
    remote_after = subprocess.check_output(["git", "-C", str(wt), "ls-remote", "--heads", "origin", branch], text=True).strip()
    assert remote_after == ""


def test_review_and_verify_timeout_fail_closed_without_crash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """验证审查与验收子进程超时均不抛未捕获异常，且审查外层超时严格大于双路子超时之和。"""
    trusted = tmp_path / "trusted-to"
    _write_fake_trusted_harness(trusted)
    paths = _lifecycle_paths(tmp_path, trusted_root=trusted)
    wt = tmp_path / "wt-to"
    wt.mkdir()
    base_sha = "1" * 40
    head_sha = "2" * 40
    spec_md = tmp_path / "spec.md"
    spec_md.write_text("# spec\n", encoding="utf-8")

    # 1) _stage_review 超时：检查 --timeout 300 与外层 timeout>=660，不崩溃并收口 learn/failed
    seen_calls: list[tuple[list[str], int | None]] = []

    def raise_review_to(cmd: list[str], **kw: Any):
        seen_calls.append((list(cmd), kw.get("timeout")))
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout") or 0)

    monkeypatch.setattr(evolve_mod, "_run", raise_review_to)
    cyc_rev: dict[str, Any] = {
        "cycle_id": "evo-to-rev", "worktree": str(wt), "base_sha": base_sha, "head_sha": head_sha,
        "spec_md_path": str(spec_md), "coder_hand": "antigravity", "review_rounds": 0, "fix_rounds": 0,
    }
    lifecycle_mod._stage_review(paths, evolve_mod.load_state(paths["state"]), cyc_rev, prompts_mod.FRICTION_SLOT, evolve_mod, 1_800_000_000.0)
    assert len(seen_calls) == 1
    cmd0, outer_to = seen_calls[0]
    assert "--timeout" in cmd0 and cmd0[cmd0.index("--timeout") + 1] == "300"
    assert isinstance(outer_to, int) and outer_to >= 660
    assert cyc_rev["stage"] == "learn" and cyc_rev["status"] == "failed"

    # 2) _stage_verify 在 --check-report 与 evolution_eval 超时时均干净停入 learn/failed
    rev_p = tmp_path / "rev.json"
    lifecycle_mod.write_json_atomic(rev_p, {
        "execution_status": "ok",
        "coverage_status": "full",
        "meta": {"head_sha": head_sha, "base_sha": base_sha, "files_changed": ["a.py"], "reviewer_hand": "grok-4.7", "served_models": ["grok-4.7"]},
        "review_record": {"verdict": "pass", "head_sha": head_sha, "registerable": True, "blocking_issues": [], "reviewer_hand": "grok-4.7"},
    })
    spec_p = tmp_path / "spec.json"
    lifecycle_mod.write_json_atomic(spec_p, {})

    def raise_chk_to(cmd: list[str], **kw: Any):
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout") or 0)

    monkeypatch.setattr(evolve_mod, "_run", raise_chk_to)
    cyc_chk: dict[str, Any] = {
        "cycle_id": "evo-to-chk", "worktree": str(wt), "base_sha": base_sha, "head_sha": head_sha,
        "spec_path": str(spec_p), "latest_review_path": str(rev_p), "coder_hand": "antigravity", "files_changed": ["a.py"],
    }
    lifecycle_mod._stage_verify(paths, evolve_mod.load_state(paths["state"]), cyc_chk, prompts_mod.FRICTION_SLOT, evolve_mod, 1_800_000_000.0)
    assert cyc_chk["stage"] == "learn" and cyc_chk["status"] == "failed"

    def raise_eval_to(cmd: list[str], **kw: Any):
        if "--check-report" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout='{"ok": true}', stderr="")
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout") or 0)

    monkeypatch.setattr(evolve_mod, "_run", raise_eval_to)
    cyc_ev: dict[str, Any] = {
        "cycle_id": "evo-to-ev", "worktree": str(wt), "base_sha": base_sha, "head_sha": head_sha,
        "spec_path": str(spec_p), "latest_review_path": str(rev_p), "coder_hand": "antigravity", "files_changed": ["a.py"],
    }
    lifecycle_mod._stage_verify(paths, evolve_mod.load_state(paths["state"]), cyc_ev, prompts_mod.FRICTION_SLOT, evolve_mod, 1_800_000_000.0)
    assert cyc_ev["stage"] == "learn" and cyc_ev["status"] == "failed"


def test_v02_deployability_filter_and_failure_classification(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """V0.2 调优验证：无发布权限项目跳过、结构化超时与红线拦截分流计数、支持 creative_exp 赛道。"""
    # 1) 权限前置过滤：配置可发布仓库为 hakoniwa,nenrin 时自动跳过 gacha-play
    monkeypatch.setenv("SELF_EVOLVE_DEPLOYABLE_REPOS", "hakoniwa,nenrin")
    gacha_idx = next(i for i, s in enumerate(prompts_mod.ROTATION) if s.repo_key == "gacha")
    chosen, _ = evolve_mod.pick_slot({"rotation_idx": gacha_idx}, now_ts=1_800_000_000.0, respect_patrol_cooldown=True)
    assert chosen is not None and chosen.repo_key != "gacha"

    # 2) 结构化 grok_meta.execution_status=='timeout' 不立刻计入 consecutive_failures（上限 5 次熔断）；
    #    blocked_redline 仍计入 consecutive_failures（安全红线硬约束不放松）；支持 creative_exp 赛道。
    trusted = tmp_path / "trusted-v02"
    _write_fake_trusted_harness(trusted)
    paths = _lifecycle_paths(tmp_path, trusted_root=trusted)
    st = evolve_mod.load_state(paths["state"])
    learnings = lifecycle_mod.load_learnings(paths)
    for idx in range(2):
        cyc_to = {
            "cycle_id": f"evo-v02-to-{idx}", "stage": "learn", "status": "failed", "source": "patrol",
            "track": "creative_exp", "area": "music", "summary": "timeout", "next_idx": 0,
            "grok_meta": {"execution_status": "timeout"},
        }
        lifecycle_mod._stage_learn(paths, st, cyc_to, prompts_mod.ROTATION[0], learnings, evolve_mod, 1_800_000_000.0)
    assert not st.get("circuit_broken")
    assert int(st.get("consecutive_failures") or 0) == 0
    assert int(st.get("consecutive_timeouts") or 0) == 2

    cyc_rl = {
        "cycle_id": "evo-v02-rl", "stage": "learn", "status": "blocked_redline", "source": "patrol",
        "track": "creative_exp", "area": "cli", "summary": "改动命中物理红线路径：nenrin/config.py", "next_idx": 0,
    }
    lifecycle_mod._stage_learn(paths, st, cyc_rl, prompts_mod.ROTATION[0], learnings, evolve_mod, 1_800_000_000.0)
    assert int(st.get("consecutive_failures") or 0) == 1
    assert learnings["strategy"]["tracks"]["creative_exp"]["attempts"] == 3

    # 成功上线必须同步清零 consecutive_timeouts
    cyc_ok = {
        "cycle_id": "evo-v02-ok", "stage": "learn", "status": "deployed_verified", "source": "patrol",
        "track": "oss_absorption", "area": "music", "summary": "ok", "deployed_sha": "c" * 40, "next_idx": 0,
    }
    lifecycle_mod._stage_learn(paths, st, cyc_ok, prompts_mod.ROTATION[0], learnings, evolve_mod, 1_800_000_000.0)
    assert int(st.get("consecutive_timeouts") or 0) == 0
    assert int(st.get("consecutive_failures") or 0) == 0


_PRIVACY_SENTINELS = (
    "PRIVCHAT7c21 alpha private chat",
    "PRIVCHAT7c21 beta private chat",
    "UNSELECTED7c21 alpha leftover sentence",
    "UNSELECTED7c21 beta leftover sentence",
    "ORIGPROBLEM7c21 alpha original problem",
    "ORIGPROBLEM7c21 beta original problem",
    "OLDREASON7c21 alpha old rejection",
    "OLDREASON7c21 beta old rejection",
    "FREETITLE7c21 alpha free title",
    "FREETITLE7c21 beta free title",
)
_REWORK_SENTINELS = (
    "FAILREASON7c21 raw gate prose",
    "DETAILBLOB7c21 external detail prose",
    "BLOCKTEXT7c21 blocking summary prose",
    "VSTDERR7c21 verifier stderr prose",
)
_RAW_IDENTIFIERS = (
    "ops:mail",
    "friction:desk",
    "word:chat1",
    "mark:dont:9",
    "chat_reformulate:7c21",
    "opp-feed-empty-state",
    "ac-v3",
    "ac-v4",
    "hakoniwa/app.py",
    "lesson:ux:desk",
    "preview_probe",
    "http_5xx",
    "p90_ms",
    "2026-12-01T00:00:00+00:00",
    "2026-12-05T03:04:05+00:00",
    "evolve/privacy",
    "evolve/hakoniwa-privacy7c21",
    "语法快检未通过",
    "AssertionError",
    "单号 10",
    "负标 私聊",
    "https://example.invalid/secret",
)


def _assert_no_sentinels(text: str, needles: tuple[str, ...]) -> None:
    for needle in needles:
        assert needle not in text
        assert needle.split()[0] not in text


def _privacy_signal_pack() -> dict[str, Any]:
    chat, chat_b, unselected, unselected_b, problem, problem_b, reason, reason_b, title, title_b = _PRIVACY_SENTINELS
    return {
        "ok": True,
        "has_new": True,
        "signal_count": 5,
        "since": "2026-12-01T00:00:00+00:00",
        "generated_at": "2026-12-05T03:04:05+00:00",
        "signals": [
            {"id": "ops:mail", "summary": chat, "evidence_type": "http_5xx", "count": 6, "label": reason},
            {
                "id": "friction:desk",
                "summary": problem,
                "hits": 3,
                "area": "desk",
                "opportunity_id": "opp-feed-empty-state",
                "acceptance_version": "ac-v3",
                "title": title,
            },
            {"id": "word:chat1", "summary": chat_b, "kind": "user_word"},
            {"id": "mark:dont:9", "summary": reason_b, "kind": "message_mark"},
            {"id": "chat_reformulate:7c21", "summary": unselected, "kind": "chat_reformulate"},
            {"id": "负标 私聊", "summary": problem_b},
        ],
        "details": {
            "quote": problem_b,
            "unselected": [unselected, unselected_b],
            "original_problem": problem,
            "negative_label": "没懂，不是具体缺陷",
            "space_friction": [{"kind": "empty_state", "module": "desk", "hits": 3, "summary": problem}],
            "ops_open": [{"key": "mail", "fails": 4, "label": reason, "last_error": problem_b}],
            "his_words": [{"text": chat, "answering": chat_b}, {"text": unselected_b}],
            "message_marks": [{"verdict": "dont", "i_said": chat}],
            "cards": [{"status": "rejected", "title": title, "his_answer": chat_b}],
            "music_skips": [{"title": title_b, "artist": chat}],
            "lessons": [{"key": "lesson:ux:desk", "body": reason_b}],
            "chat_timing": {"turns": 4, "slow_tools": [{"name": "preview_probe", "count": 2, "p90_ms": 900, "detail": unselected}]},
        },
    }


def _privacy_learnings() -> dict[str, Any]:
    _chat, _chat_b, _unselected, _unselected_b, problem, _problem_b, reason, reason_b, title, title_b = _PRIVACY_SENTINELS
    return {
        "strategy": {"tracks": {"gap_fix": {"attempts": 3, "deployed": 1, "rejected": 2, "reverted": 0}}},
        "lessons": [{
            "track": "gap_fix",
            "status": "deployed_verified",
            "area": "desk",
            "cycle_id": "cyc-privacy-1",
            "acceptance_version": "ac-v3",
            "lesson": problem,
            "title": title,
        }],
        "rejected_opportunities": [{
            "opportunity_id": "opp-feed-empty-state",
            "track": "gap_fix",
            "acceptance_version": "ac-v4",
            "title": title_b,
            "reason": reason,
            "cooldown_until_ts": 0,
            "note": reason_b,
        }],
    }


def _rework_stderr() -> str:
    _reason, detail, block, stderr = _REWORK_SENTINELS
    return "\n".join([
        detail,
        stderr,
        f"AssertionError: button missing {stderr}",
        block,
        "===== 2 failed, 11 passed, 0 skipped in 0.40s =====",
        json.dumps({"tests": {"passed": 11, "failed": 2, "skipped": 0}, "error": stderr}, ensure_ascii=False),
        json.dumps({"passed": 11, "failed": 2, "skipped": 0, "exit": 1, "detail": detail}, ensure_ascii=False),
        json.dumps({"passed": f"11 {detail}"}, ensure_ascii=False),
    ])


def _alias_on(prompt: str, *, kind: str, extra: str) -> str:
    for line in prompt.splitlines():
        parts = line.split()
        if f"kind={kind}" in parts and extra in parts and line.startswith("alias="):
            return parts[0].split("=", 1)[1]
    raise AssertionError(f"missing alias for {kind} {extra}")


def test_outbound_prompts_keep_only_enums_counts_and_aliases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """14 个隐私标记、两个返工入口，以及一条仍会发出的技术派单。"""
    import outbound_boundary

    pack = _privacy_signal_pack()
    learnings = _privacy_learnings()
    ledger_entry = {
        "ts": evolve_mod._now_iso(),
        "project": "箱庭",
        "slot": "hakoniwa-friction",
        "status": "deployed_verified",
        "signal_id": "ops:mail",
        "area": "mail",
        "title": _PRIVACY_SENTINELS[8],
        "summary": _PRIVACY_SENTINELS[4],
        "deliverable_id": 10,
    }
    stderr_blob = _rework_stderr()
    issues = [
        {
            "id": "B1",
            "severity": "blocking",
            "kind": "test_fail",
            "status": "open",
            "summary": _REWORK_SENTINELS[2],
            "note": _REWORK_SENTINELS[3],
            "file": "hakoniwa/app.py",
            "line": 12,
            "title": _PRIVACY_SENTINELS[8],
        },
        _REWORK_SENTINELS[2],
        stderr_blob,
    ]
    local_blob = "\n".join([
        json.dumps(pack, ensure_ascii=False),
        json.dumps(ledger_entry, ensure_ascii=False),
        json.dumps(learnings, ensure_ascii=False),
        f"语法快检未通过\n{_REWORK_SENTINELS[0]}",
        stderr_blob,
        json.dumps(issues, ensure_ascii=False),
    ])
    for needle in (*_PRIVACY_SENTINELS, *_REWORK_SENTINELS):
        assert needle in local_blob
    local_ledger = prompts_mod.format_recent_ledger([ledger_entry], limit=10, project="箱庭", slot_id="hakoniwa-friction")
    assert _PRIVACY_SENTINELS[8] in local_ledger and "信号 ops:mail" in local_ledger

    scope = outbound_boundary.open_outbound_scope()
    try:
        projected = evolve_mod.format_signals_context(pack, {"ops:mail"})
        smuggle = f"alias=a9 kind=ops_health role=signal count=1 note={_PRIVACY_SENTINELS[0].split()[0]}"
        extra = projected + "\n" + smuggle + "\n" + _PRIVACY_SENTINELS[0]
        evolve_direct = prompts_mod.build_evolve_prompt(
            prompts_mod.FRICTION_SLOT,
            [ledger_entry],
            "evolve/privacy",
            str(tmp_path),
            source="friction",
            extra_context=extra,
            recurring_signals=["ops:mail", _PRIVACY_SENTINELS[0]],
        )
        discover_direct = prompts_mod.build_discover_triage_prompt(
            prompts_mod.FRICTION_SLOT,
            [ledger_entry],
            learnings,
            str(tmp_path),
            signals_text=extra + "\n用户随口说今天好困",
            candidates_text=_PRIVACY_SENTINELS[1],
            backlog_text=_PRIVACY_SENTINELS[2],
        )
        revise_direct = prompts_mod.build_revise_prompt(
            2, 2, f"语法快检未通过\n{_REWORK_SENTINELS[0]}", stderr_blob,
        )
        review_direct = prompts_mod.build_review_fix_prompt(
            1, 2, f"泄漏来源 {_REWORK_SENTINELS[0]}", issues, stderr_blob, f"not a branch {_REWORK_SENTINELS[0]}",
        )
        oss_direct = prompts_mod.build_oss_research_prompt(
            {"name": _PRIVACY_SENTINELS[0], "repo_url": "https://example.invalid/secret", "why": _PRIVACY_SENTINELS[1]},
            str(tmp_path / "sandbox"),
            "deadbeef" * 5,
            _PRIVACY_SENTINELS[2] + "\nGPL text",
            _PRIVACY_SENTINELS[3],
        )
        impl_direct = prompts_mod.build_implement_from_spec_prompt(
            prompts_mod.FRICTION_SLOT,
            {
                "track": "gap_fix",
                "risk": "low",
                "title": _PRIVACY_SENTINELS[8],
                "evidence": _PRIVACY_SENTINELS[4],
                "goal": _PRIVACY_SENTINELS[5],
                "acceptance_criteria": [_PRIVACY_SENTINELS[6], _PRIVACY_SENTINELS[7]],
                "verify_checks": [{"api_get": "/health", "expect_status": 200}],
            },
            str(tmp_path / "spec.md"),
            "evolve/privacy",
            str(tmp_path),
            research_findings=[{
                "target_name": _PRIVACY_SENTINELS[0],
                "repo_url": "https://example.invalid/secret",
                "pinned_ref": "abc123secret",
                "license_spdx": "MIT",
                "decision": "adopt",
                "reuse_tier": "thin_wrapper",
                "passed": 4,
                "license_allowed": True,
                "design_notes": _PRIVACY_SENTINELS[1],
                "test_command": f"pytest {_PRIVACY_SENTINELS[2]}",
            }],
        )
        ops_alias = _alias_on(projected, kind="ops_health", extra="count=6")
        assert outbound_boundary.resolve_token(ops_alias) == "ops:mail"
        friction_alias = ""
        opportunity_alias = ""
        for line in projected.splitlines():
            parts = line.split()
            if "kind=friction" in parts and any(part.startswith("opportunity=") for part in parts):
                friction_alias = parts[0].split("=", 1)[1]
                opportunity_alias = next(part.split("=", 1)[1] for part in parts if part.startswith("opportunity="))
                break
        assert friction_alias and outbound_boundary.resolve_token(friction_alias) == "friction:desk"
        assert opportunity_alias and outbound_boundary.resolve_token(opportunity_alias) == "opp-feed-empty-state"
    finally:
        outbound_boundary.close_outbound_scope(scope)

    direct_prompts = (evolve_direct, discover_direct, revise_direct, review_direct, oss_direct, impl_direct)
    for text in direct_prompts:
        _assert_no_sentinels(text, _PRIVACY_SENTINELS + _REWORK_SENTINELS)
        for raw in _RAW_IDENTIFIERS:
            assert raw not in text
        assert str(tmp_path) not in text
        assert "authorizes_execution=true" not in text
        assert "deadbeef" not in text
    assert "kind=ops_health" in evolve_direct and "count=6" in evolve_direct and "recur=true" in evolve_direct
    assert "role=clue" in evolve_direct and "authorizes_execution=false" in evolve_direct
    assert "hits=3" in evolve_direct and "fails=4" in evolve_direct and "window_count=5" in evolve_direct
    assert "alias=" in evolve_direct and prompts_mod.PROPOSAL_MARKER in evolve_direct
    assert _PRIVACY_SENTINELS[8] not in evolve_direct and "信号 ops:mail" not in evolve_direct
    assert "严禁把日常闲聊或情绪发泄转化为开发需求" in discover_direct
    assert "track=gap_fix attempts=3 deployed=1 rejected=2 reverted=0" in discover_direct
    assert "lesson_count=1" in discover_direct and "cooled alias=" in discover_direct
    assert "用户随口说今天好困" not in discover_direct
    assert "gate=syntax" in revise_direct and "外层独立门禁" in revise_direct
    assert "tests passed=11 failed=2 skipped=0 exit=1" in revise_direct
    assert "source=external" in review_direct and "独立核验" in review_direct
    assert "issue alias=" in review_direct and "kind=test_fail" in review_direct
    assert "severity=blocking" in review_direct and "status=open" in review_direct
    assert "unstructured_issue_count=" in review_direct
    assert prompts_mod.RESEARCH_MARKER in oss_direct and "MIT" in oss_direct
    assert "track=gap_fix" in impl_direct and "passed=4" in impl_direct and "license=MIT" in impl_direct
    assert "criteria_count=2" in impl_direct and "hakoniwa/auth.py" in impl_direct
    assert "abc123secret" not in impl_direct

    _init_git_repo(tmp_path)
    paths = _lifecycle_paths(tmp_path)
    evolve_mod.append_ledger(paths["ledger"], ledger_entry)
    captured: list[str] = []

    def forbid_production(*_a: Any, **_k: Any) -> None:
        raise AssertionError("production path")

    for name in ("call_t3_release", "register_deliverable", "run_live_smoke", "check_live_health", "fetch_evolve_signals", "claim_deliverable_merge"):
        monkeypatch.setattr(evolve_mod, name, forbid_production)
    monkeypatch.setattr(evolve_mod, "run_fast_syntax_gate", lambda *_a, **_k: (False, stderr_blob))
    real_revise = prompts_mod.build_revise_prompt

    def dirty_revise(round_num: int, max_rounds: int, failure_reason: str, details: str) -> str:
        return real_revise(round_num, max_rounds, f"{failure_reason}\n{_REWORK_SENTINELS[0]}", f"{details}\n{stderr_blob}")

    monkeypatch.setattr(evolve_mod, "build_revise_prompt", dirty_revise)

    def fake_cycle_turn(cwd: Path, prompt: str, *, worktree_base: str = "", worktree_branch: str = "", **_kw: Any):
        captured.append(prompt)
        if "外层独立门禁" in prompt:
            return 0, "thr-privacy", "第二轮未再提交", ""
        alias = ""
        for line in prompt.splitlines():
            parts = line.split()
            if "kind=friction" in parts and any(part.startswith("opportunity=") for part in parts):
                alias = parts[0].split("=", 1)[1]
                break
        if not alias:
            raise AssertionError("missing friction signal alias")
        wt = evolve_mod.resolve_branch_worktree(cwd, worktree_branch)
        if wt is None:
            wt = tmp_path / "t3-worktrees" / "privacy"
            wt.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["git", "-C", str(cwd), "worktree", "add", "-b", worktree_branch, str(wt), worktree_base],
                check=True, capture_output=True,
            )
        (wt / "hakoniwa" / "app.py").write_text("x = 7\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(wt), "add", "hakoniwa/app.py"], check=True)
        subprocess.run(["git", "-C", str(wt), "commit", "-m", "privacy round"], check=True, capture_output=True)
        body = {
            "action": "fix",
            "title": "修语法",
            "kind": "bug",
            "risk": "low",
            "signal_id": alias,
            "area": "mail",
            "evidence": "typed",
            "why_stupid": "gate",
            "goal": "compile",
            "summary": "local",
            "test_passed": 1,
        }
        return 0, "thr-privacy", f"{prompts_mod.PROPOSAL_MARKER}\n```json\n{json.dumps(body, ensure_ascii=False)}\n```", ""

    monkeypatch.setattr(evolve_mod, "run_t3_turn", fake_cycle_turn)
    cycle_result = evolve_mod.run_cycle(
        paths, prompts_mod.FRICTION_SLOT, source="friction", signals=pack, max_rounds=2,
    )
    assert cycle_result["status"] == "failed" and cycle_result["rounds"] == 2
    assert cycle_result["signal_id"] == "friction:desk"

    def fake_discover_turn(_cwd: Path, prompt: str, **_kw: Any):
        captured.append(prompt)
        evolve_mod._LAST_ROUTE.update({"provider": "antigravity_blue", "model": "gemini-4-neon"})
        body = {"action": "noop", "rejected": []}
        return 0, "thr-discover", f"{prompts_mod.DISCOVER_TRIAGE_MARKER}\n```json\n{json.dumps(body)}\n```", ""

    monkeypatch.setattr(evolve_mod, "run_t3_turn", fake_discover_turn)
    disc_cycle = {"cycle_id": "cyc-privacy-discover", "stage": "discover_triage"}
    lifecycle_mod._stage_discover_triage(
        paths, {}, disc_cycle, prompts_mod.FRICTION_SLOT, pack, learnings, "friction", True, evolve_mod, 1_800_000_000.0,
    )
    assert disc_cycle["status"] == "noop"

    def fake_fix_turn(_cwd: Path, prompt: str, **_kw: Any):
        captured.append(prompt)
        evolve_mod._LAST_ROUTE.update({"provider": "antigravity_blue", "model": "gemini-4-neon"})
        return 0, "thr-fix", "", ""

    monkeypatch.setattr(evolve_mod, "run_t3_turn", fake_fix_turn)
    fix_cycle = {
        "cycle_id": "cyc-privacy-fix",
        "branch": "evolve/hakoniwa-privacy7c21",
        "base_sha": "abc123",
        "fix_rounds": 0,
    }
    wt_missing = tmp_path / "missing-worktree"
    wt_missing.mkdir()
    assert lifecycle_mod._run_targeted_fix(
        paths, {}, fix_cycle, prompts_mod.FRICTION_SLOT, wt_missing,
        "独立进化评估器", issues, stderr_blob, evolve_mod, 1_800_000_000.0,
    ) is False
    dirty_cycle = {**fix_cycle, "cycle_id": "cyc-privacy-fix-2", "branch": f"not a branch {_REWORK_SENTINELS[0]}"}
    assert lifecycle_mod._run_targeted_fix(
        paths, {}, dirty_cycle, prompts_mod.FRICTION_SLOT, wt_missing,
        f"泄漏来源 {_REWORK_SENTINELS[0]}", issues, stderr_blob, evolve_mod, 1_800_000_000.0,
    ) is False
    assert len(captured) == 5

    evolve_prompt, revise_prompt, discover_prompt, review_prompt, dirty_review = captured
    assert prompts_mod.PROPOSAL_MARKER in evolve_prompt and "外层独立门禁" not in evolve_prompt
    assert "外层独立门禁" in revise_prompt
    assert prompts_mod.DISCOVER_TRIAGE_MARKER in discover_prompt
    assert "独立核验" in review_prompt and "独立核验" in dirty_review
    for prompt in captured:
        _assert_no_sentinels(prompt, _PRIVACY_SENTINELS + _REWORK_SENTINELS)
        for raw in _RAW_IDENTIFIERS:
            assert raw not in prompt
        assert str(tmp_path) not in prompt
        assert "authorizes_execution=true" not in prompt
    for prompt in (evolve_prompt, discover_prompt):
        assert "kind=ops_health" in prompt and "count=6" in prompt and "window_count=5" in prompt
        assert "hits=3" in prompt and "fails=4" in prompt
        assert "role=clue" in prompt and "authorizes_execution=false" in prompt
        assert "alias=" in prompt
    assert "recur=true" in evolve_prompt
    assert "gate=syntax" in revise_prompt
    assert "tests passed=11 failed=2 skipped=0 exit=1" in revise_prompt
    assert "tests passed=11 failed=2 skipped=0 exit=1" in review_prompt
    assert "source=evaluator" in review_prompt and "kind=test_fail" in review_prompt
    assert "source=external" in dirty_review and "evolve/hakoniwa-privacy7c21" not in review_prompt


@pytest.mark.parametrize(("rc", "body", "expected"), [
    (0, "", (False, False)),
    (0, '{"detail":"mock missing result"}', (False, False)),
    (0, '{"ok":true,"needs_revert":false,"skipped_edge":true}', (False, False)),
    (1, '{"ok":true,"needs_revert":false,"skipped_edge":false}', (False, False)),
    (0, '{"ok":true,"needs_revert":false,"skipped_edge":false}', (True, False)),
    (0, '{"ok":false,"needs_revert":true,"skipped_edge":false}', (False, True)),
])
def test_smoke_pass_requires_explicit_unskipped_success(tmp_path, monkeypatch, rc, body, expected):
    smoke = tmp_path / "synthetic.mjs"
    smoke.touch()
    monkeypatch.setattr(evolve_mod.shutil, "which", lambda _name: "/synthetic/node")
    monkeypatch.setattr(evolve_mod, "_run", lambda *_a, **_kw: subprocess.CompletedProcess([], rc, body, ""))
    assert evolve_mod.run_live_smoke({"smoke_mjs": smoke}, prompts_mod.FRICTION_SLOT, {})[:2] == expected


def test_missing_smoke_runner_does_not_verify_or_revert(tmp_path):
    assert evolve_mod.run_live_smoke(
        {"smoke_mjs": tmp_path / "missing"}, prompts_mod.FRICTION_SLOT, {},
    )[:2] == (False, False)


def test_alice_experience_slot_health_smoke_and_outbound_boundary(tmp_path, monkeypatch):
    import outbound_boundary

    alice_slot = next(s for s in prompts_mod.ROTATION if s.slot_id == "alice-experience")
    assert alice_slot.project == "AstrBot" and alice_slot.repo_key == "alice-bot" and alice_slot.base_branch == "main"
    assert outbound_boundary.closed_project("AstrBot") == "AstrBot"
    assert outbound_boundary.closed_slot("alice-experience") == "alice-experience"

    tok = outbound_boundary.open_outbound_scope()
    try:
        rendered = prompts_mod.build_evolve_prompt(alice_slot, [], "evolve/alice-test", str(tmp_path), source="patrol")
        assert "repo=alice-bot" in rendered and "slot=alice-experience" in rendered
        assert "严禁为单一聊天话题写正则外挂" in rendered
    finally:
        outbound_boundary.close_outbound_scope(tok)

    monkeypatch.setattr(evolve_mod, "_run", lambda *_a, **_kw: subprocess.CompletedProcess([], 0, "active\nactive\n", ""))
    ok_h, note_h = evolve_mod.check_live_health(alice_slot)
    assert ok_h is True and "主网关" in note_h

    monkeypatch.setattr(evolve_mod, "_run", lambda *_a, **_kw: subprocess.CompletedProcess([], 3, "active\ninactive\n", ""))
    ok_h2, _ = evolve_mod.check_live_health(alice_slot)
    assert ok_h2 is False

    rel = tmp_path / "release"
    doc = rel / "alice-bot" / "tools" / "alice_doctor.py"
    doc.parent.mkdir(parents=True)
    doc.write_text("# doctor\n", encoding="utf-8")
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "[PASS]\n", "")

    monkeypatch.setattr(evolve_mod, "_run", fake_run)
    ok_s, rev_s, note_s = evolve_mod.run_live_smoke({"release_root": rel}, alice_slot, {})
    assert (ok_s, rev_s) == (True, False) and "alice_doctor" in note_s and len(calls) == 2

    def fake_fail(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, "[FAIL] DOC-HOST-REQUIRED\n", "")

    monkeypatch.setattr(evolve_mod, "_run", fake_fail)
    assert evolve_mod.run_live_smoke({"release_root": rel}, alice_slot, {})[:2] == (False, True)

    # Deployability preflight must NOT short-circuit to True for alice-bot: fails closed when SSH or release repo missing.
    monkeypatch.delenv("SELF_EVOLVE_DEPLOYABLE_REPOS", raising=False)
    evolve_mod._DEPLOYABLE_CACHE.clear()
    monkeypatch.setattr(evolve_mod, "_run", lambda *_a, **_kw: subprocess.CompletedProcess([], 255, "", "no host"))
    assert evolve_mod.is_slot_deployable(alice_slot) is False
    evolve_mod._DEPLOYABLE_CACHE.clear()
    monkeypatch.setattr(evolve_mod, "_run", lambda *_a, **_kw: subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(evolve_mod, "default_paths", lambda: {"release_root": tmp_path / "empty_rel"})
    assert evolve_mod.is_slot_deployable(alice_slot) is False
    evolve_mod._DEPLOYABLE_CACHE.clear()
