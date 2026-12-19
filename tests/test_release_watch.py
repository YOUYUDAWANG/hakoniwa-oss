"""上线管线的善后：丢了的回报重放、线上版本对账（hakoniwa/release_watch.py，2026-11-15）。

审查读代码确认的：OCI 上回报没送到时存进 pending-reports/，但只有 Mac 下一次派活时才重放，线上有一份 11-12 的回执一直没传上去；
GitHub 推送失败只打一句，没有任何地方对账线上版本、GitHub main、发布仓；dev-report 被拒收和连不上都是退出码 1，
拒收的单子每次派活都重传、永远失败。
"""

from __future__ import annotations

import argparse
import io
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from hakoniwa import cli, ops_health, release_watch

ROOT = Path(__file__).resolve().parents[1]
GIT = ["git", "-c", "user.name=T", "-c", "user.email=t@local"]


class Rejected(Exception):
    pass


# ---------- 回报重放 ----------

@pytest.mark.asyncio(loop_scope="session")
async def test_replay_sends_keeps_and_sets_aside_reports(tmp_path):
    pending = tmp_path / "pending-reports"
    pending.mkdir()
    for name, body in {"rel-1-1.json": {"deliverable_id": 1}, "rel-2-2.json": {"deliverable_id": 2},
                       "rel-3-3.json": {"deliverable_id": 3}}.items():
        (pending / name).write_text(json.dumps(body), encoding="utf-8")
    (pending / "rel-4-4.json").write_text("{坏的", encoding="utf-8")
    seen: list[int] = []

    async def apply(payload: dict) -> dict:
        seen.append(payload["deliverable_id"])
        if payload["deliverable_id"] == 2:
            raise Rejected("当前状态为「已上线」，不接受 failed 回执")
        if payload["deliverable_id"] == 3:
            raise ConnectionError("库一时连不上")
        return {"state": "deployed"}

    out = await release_watch.replay_pending_reports(apply, pending_dir=pending, rejections=(Rejected,))
    assert out["sent"] == ["rel-1-1.json"] and not (pending / "rel-1-1.json").exists()
    assert sorted(out["rejected"]) == ["rel-2-2.json", "rel-4-4.json"]
    assert (pending / "rejected" / "rel-2-2.json").is_file() and not (pending / "rel-2-2.json").exists()
    assert "不接受 failed 回执" in (pending / "rejected" / "rel-2-2.json.why.txt").read_text(encoding="utf-8")
    assert [k["file"] for k in out["kept"]] == ["rel-3-3.json"] and (pending / "rel-3-3.json").is_file()   # 下一轮再试
    # 下一轮：拒收过的不再重试
    seen.clear()
    await release_watch.replay_pending_reports(apply, pending_dir=pending, rejections=(Rejected,))
    assert seen == [3]


@pytest.mark.asyncio(loop_scope="session")
async def test_dev_report_rejection_has_its_own_exit_code(pool, clean, settings, monkeypatch, capsys):
    """拒收（内容不合格、状态冲突、找不到交付单、不是 JSON）退出码是 DEV_REPORT_REJECTED，调用方据此不存队列、不重试。"""
    import asyncpg

    from hakoniwa.db import _init_conn

    async def fake_jconn():
        c = await asyncpg.connect(settings.dsn)
        await _init_conn(c)
        return c

    monkeypatch.setattr(cli, "_jconn", fake_jconn)
    monkeypatch.setattr(cli, "get_settings", lambda: settings.model_copy(update={"loop_url": ""}))
    for raw in ("不是 JSON", json.dumps({"kind": "release_result", "deliverable_id": 987654, "outcome": "deployed",
                                         "deployed_sha": "aa11bb22cc33dd44ee55ff6677889900aabbccdd"})):
        monkeypatch.setattr("sys.stdin", io.StringIO(raw))
        with pytest.raises(SystemExit) as e:
            await cli.dev_report(argparse.Namespace(file=None, flush_queued=False))
        assert e.value.code == cli.DEV_REPORT_REJECTED
        assert "dev-report 拒绝入库" in capsys.readouterr().err


# ---------- 版本对账 ----------

def _git(repo: Path, *args: str) -> str:
    return subprocess.run([*GIT, "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _setup(tmp_path):
    """GitHub（裸仓）、发布仓、线上目录（带 release-lock.sh）、pending-reports。"""
    bare, seed, rel, app = tmp_path / "gh.git", tmp_path / "seed", tmp_path / "release", tmp_path / "app"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    subprocess.run(["git", "clone", "-q", str(bare), str(seed)], check=True, capture_output=True)
    (seed / "a.txt").write_text("1\n", encoding="utf-8")
    _git(seed, "add", "a.txt")
    _git(seed, "commit", "-qm", "one")
    _git(seed, "push", "-q", "origin", "HEAD:main")
    subprocess.run(["git", "clone", "-q", "-o", "github", str(bare), str(rel)], check=True, capture_output=True)
    (app / "deploy").mkdir(parents=True)
    shutil.copy(ROOT / "deploy" / "release-lock.sh", app / "deploy" / "release-lock.sh")
    one = _git(rel, "rev-parse", "HEAD")
    (app / ".deployed-revision").write_text(one[:7] + "\n", encoding="utf-8")
    pending = tmp_path / "pending-reports"
    pending.mkdir()
    return bare, seed, rel, app, pending, one


def _check(app, rel, pending):
    return release_watch.check_versions(app_dir=app, release_dir=rel, pending_dir=pending)


def test_versions_that_agree_have_no_problems(tmp_path):
    _bare, _seed, rel, app, pending, one = _setup(tmp_path)
    out = _check(app, rel, pending)
    assert out["problems"] == [] and out["github_main"] == one and not out["pushed"]


def test_live_version_missing_from_github_is_pushed_from_the_release_repo(tmp_path):
    """上线后推 GitHub 没成（发布仓的 _pending_github_main 留着那一版）：对账时补推，不强推。"""
    bare, _seed, rel, app, pending, one = _setup(tmp_path)
    (rel / "a.txt").write_text("2\n", encoding="utf-8")
    _git(rel, "commit", "-qam", "two")
    two = _git(rel, "rev-parse", "HEAD")
    _git(rel, "branch", "-f", "_pending_github_main", two)
    _git(rel, "reset", "-q", "--hard", one)              # 下一轮合并会把发布仓重置成 GitHub main
    (app / ".deployed-revision").write_text(two[:7] + "\n", encoding="utf-8")
    out = _check(app, rel, pending)
    assert out["problems"] == [] and out["pushed"] == two
    assert subprocess.check_output(["git", "--git-dir", str(bare), "rev-parse", "refs/heads/main"], text=True).strip() == two
    assert subprocess.run(["git", "-C", str(rel), "rev-parse", "-q", "--verify", "refs/heads/_pending_github_main"],
                          capture_output=True).returncode != 0          # 补推完把记号删了
    assert not (app / ".release.lock").exists()                         # 占过的锁放了


_PUSH_MAIN = re.compile(r"git push github \S+:main|push github [0-9a-f]+:main|[0-9a-f]{4,40}:main")


def _forbid_main_push(text: str) -> None:
    assert "git push" not in text
    assert _PUSH_MAIN.search(text) is None


def _watch_git(monkeypatch) -> list[tuple[str, ...]]:
    calls: list[tuple[str, ...]] = []
    real = release_watch._git

    def wrapped(repo, *args, timeout=release_watch.GIT_TIMEOUT):
        calls.append(args)
        return real(repo, *args, timeout=timeout)

    monkeypatch.setattr(release_watch, "_git", wrapped)
    return calls


def test_what_cannot_be_reconciled_is_said_plainly(tmp_path):
    bare, seed, rel, app, pending, one = _setup(tmp_path)
    # 发布仓里没有线上那个提交（push.sh 从 Mac 部署、推 GitHub 又没成）
    (app / ".deployed-revision").write_text("0badc0de\n", encoding="utf-8")
    out = _check(app, rel, pending)
    assert len(out["problems"]) == 1 and "补推不了" in out["problems"][0] and "0badc0de" in out["problems"][0]
    _forbid_main_push(out["problems"][0])
    # 线上提交已在 GitHub main 历史上、main 只是更新：仍是故障，文案带两个短哈希
    (app / ".deployed-revision").write_text(one[:7] + "\n", encoding="utf-8")
    (seed / "a.txt").write_text("3\n", encoding="utf-8")
    _git(seed, "commit", "-qam", "three")
    _git(seed, "push", "-q", "origin", "HEAD:main")
    three = _git(seed, "rev-parse", "HEAD")
    out = _check(app, rel, pending)
    assert out["skipped"] == "" and len(out["problems"]) == 1
    assert "仓库比线上新，还没部署" in out["problems"][0]
    assert one[:7] in out["problems"][0] and three[:7] in out["problems"][0]
    _forbid_main_push(out["problems"][0])
    # 取不到 GitHub main
    _git(rel, "remote", "set-url", "github", str(tmp_path / "nowhere.git"))
    out = _check(app, rel, pending)
    assert len(out["problems"]) == 1 and out["problems"][0].startswith("对不上账：取不到 GitHub main")
    # 上次部署回滚也没成、有回报被拒收：版本对得上也要报
    _git(rel, "remote", "set-url", "github", str(bare))
    (app / ".deployed-revision").write_text(_git(seed, "rev-parse", "HEAD")[:7] + "\n", encoding="utf-8")
    (app / ".deploy-incomplete").write_text("new1\nold1\n2026-11-15T10:00:00Z\n回滚也失败了：代码已放回 old1，但服务没起来\n", encoding="utf-8")
    (pending / "rejected").mkdir()
    (pending / "rejected" / "rel-8-1.json").write_text("{}", encoding="utf-8")
    out = _check(app, rel, pending)
    assert len(out["problems"]) == 2
    assert "回滚也失败了" in out["problems"][0] and "rel-8-1.json" in out["problems"][1]


def _ahead(seed: Path, *bodies: str) -> list[str]:
    shas: list[str] = []
    for i, body in enumerate(bodies, start=2):
        (seed / "a.txt").write_text(body, encoding="utf-8")
        _git(seed, "commit", "-qam", f"c{i}")
        shas.append(_git(seed, "rev-parse", "HEAD"))
    _git(seed, "push", "-q", "origin", "HEAD:main")
    return shas


def test_stale_release_repo_fetches_before_judging_the_live_commit(tmp_path, monkeypatch):
    """本地发布仓落后时，先 fetch 再判断线上提交在不在。

    线上提交已经在 GitHub main 的历史上、main 只是更新：仍记 deploy_drift，
    文案是「仓库比线上新，还没部署」，并带两个短哈希。只拉，不 push、不 reset。
    """
    bare, seed, rel, app, pending, one = _setup(tmp_path)
    two, three = _ahead(seed, "2\n", "3\n")
    assert subprocess.run(["git", "-C", str(rel), "cat-file", "-e", two], capture_output=True).returncode != 0
    (app / ".deployed-revision").write_text(two[:7] + "\n", encoding="utf-8")
    calls = _watch_git(monkeypatch)
    locked: list[str] = []
    real_lock = release_watch._lock

    def spy_lock(app_dir, cmd, who):
        locked.append(cmd)
        return real_lock(app_dir, cmd, who)

    monkeypatch.setattr(release_watch, "_lock", spy_lock)
    out = _check(app, rel, pending)
    fetch_at = next(i for i, args in enumerate(calls) if args and args[0] == "fetch")
    judge_at = next(i for i, args in enumerate(calls)
                    if args and args[0] == "rev-parse" and any(two[:7] in part for part in args))
    assert fetch_at < judge_at
    assert not any(args and args[0] in {"push", "reset"} for args in calls)
    fault = "；".join(out["problems"])
    assert out["skipped"] == "" and len(out["problems"]) == 1
    assert "仓库比线上新，还没部署" in fault
    assert two[:7] in fault and three[:7] in fault
    assert "没有这个提交" not in fault
    _forbid_main_push(fault)
    assert _git(rel, "rev-parse", "HEAD") == one
    assert _git(rel, "rev-parse", "refs/remotes/github/main") == three
    assert subprocess.check_output(["git", "--git-dir", str(bare), "rev-parse", "refs/heads/main"], text=True).strip() == three
    assert locked == []   # 仓库只是比线上新：只读结论，不占部署锁
    assert not (app / ".release.lock").exists()


def test_fetch_failure_does_not_claim_the_live_commit_is_missing(tmp_path, monkeypatch):
    """拉取失败要写明失败，不能假装发布仓里没有线上那个提交，也不给推主干的命令。"""
    _bare, seed, rel, app, pending, _one = _setup(tmp_path)
    two, _three = _ahead(seed, "2\n", "3\n")
    (app / ".deployed-revision").write_text(two[:7] + "\n", encoding="utf-8")
    real = release_watch._git

    def flaky(repo, *args, timeout=release_watch.GIT_TIMEOUT):
        if args and args[0] == "fetch":
            return subprocess.CompletedProcess(args, 1, "", "fatal: unable to access remote")
        return real(repo, *args, timeout=timeout)

    monkeypatch.setattr(release_watch, "_git", flaky)
    out = _check(app, rel, pending)
    fault = "；".join(out["problems"])
    assert out["skipped"] == "" and fault
    assert "拉取 GitHub 失败" in fault
    assert "没有这个提交" not in fault
    assert "补推不了" not in fault
    _forbid_main_push(fault)
    assert subprocess.run(["git", "-C", str(rel), "cat-file", "-e", two], capture_output=True).returncode != 0


def test_absent_live_commit_does_not_suggest_pushing_it_to_main(tmp_path, monkeypatch):
    """拉取成功后发布仓仍没有线上提交：只写查到的事实，不出现 push <短哈希>:main。"""
    bare, _seed, rel, app, pending, one = _setup(tmp_path)
    (app / ".deployed-revision").write_text("0badc0de\n", encoding="utf-8")
    calls = _watch_git(monkeypatch)
    out = _check(app, rel, pending)
    assert any(args and args[0] == "fetch" for args in calls)
    assert not any(args and args[0] in {"push", "reset"} for args in calls)
    fault = "；".join(out["problems"])
    assert out["skipped"] == "" and len(out["problems"]) == 1
    assert "0badc0de" in fault and "没有" in fault and "这个提交" in fault and "补推不了" in fault
    _forbid_main_push(fault)
    assert "到部署它的那台机器上" not in fault
    assert subprocess.check_output(["git", "--git-dir", str(bare), "rev-parse", "refs/heads/main"], text=True).strip() == one
    assert _git(rel, "rev-parse", "HEAD") == one


def test_diverged_live_and_github_main_reports_without_pushing(tmp_path, monkeypatch):
    """线上提交和 GitHub main 分叉时：报分叉、不误报成仓库比线上新、不推主干、锁正常释放。"""
    bare, seed, rel, app, pending, _one = _setup(tmp_path)
    (rel / "local.txt").write_text("live-side\n", encoding="utf-8")
    _git(rel, "add", "local.txt")
    _git(rel, "commit", "-qm", "live-only")
    live_sha = _git(rel, "rev-parse", "HEAD")
    gh_sha = _ahead(seed, "gh-side\n")[0]
    (app / ".deployed-revision").write_text(live_sha[:7] + "\n", encoding="utf-8")
    calls = _watch_git(monkeypatch)
    out = _check(app, rel, pending)
    fault = "；".join(out["problems"])
    assert out["skipped"] == "" and len(out["problems"]) == 1
    assert "分叉了" in fault and live_sha[:7] in fault and gh_sha[:7] in fault
    assert "仓库比线上新" not in fault
    assert not any(args and args[0] == "push" for args in calls)
    assert subprocess.check_output(["git", "--git-dir", str(bare), "rev-parse", "refs/heads/main"], text=True).strip() == gh_sha
    assert not (app / ".release.lock").exists()


def test_reconcile_skips_while_a_deploy_holds_the_lock(tmp_path):
    _bare, _seed, rel, app, pending, _one = _setup(tmp_path)
    (app / ".deployed-revision").write_text("0badc0de\n", encoding="utf-8")
    (app / ".release.lock").mkdir()
    out = _check(app, rel, pending)
    assert out["skipped"] and out["problems"] == []


@pytest.mark.asyncio(loop_scope="session")
async def test_reconcile_records_drift_in_the_fault_table(pool, clean, tmp_path):
    _bare, _seed, rel, app, pending, one = _setup(tmp_path)
    async with pool.acquire() as conn:
        (app / ".deployed-revision").write_text("0badc0de\n", encoding="utf-8")
        await release_watch.reconcile(conn, app_dir=app, release_dir=rel, pending_dir=pending)
        await release_watch.reconcile(conn, app_dir=app, release_dir=rel, pending_dir=pending)
        row = await ops_health.get(conn, "deploy_drift")
        assert row["open"] and row["label"] == "上线对账" and "补推不了" in row["last_error"]   # 连着两轮对不上：开着的故障
        (app / ".deployed-revision").write_text(one[:7] + "\n", encoding="utf-8")
        await release_watch.reconcile(conn, app_dir=app, release_dir=rel, pending_dir=pending)
        row = await ops_health.get(conn, "deploy_drift")
        assert row["ok"] and not row["open"]


@pytest.mark.asyncio(loop_scope="session")
async def test_run_once_does_nothing_outside_the_live_directory(tmp_path):
    async def apply(_p):   # pragma: no cover - 不该被调
        raise AssertionError

    out = await release_watch.run_once(None, apply, (Rejected,), app_dir=tmp_path)
    assert out == {"skipped": "这里不是线上目录"}


def _commit_files(seed: Path, files: dict[str, str], msg: str) -> str:
    for rel_path, body in files.items():
        target = seed / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
        _git(seed, "add", rel_path)
    _git(seed, "commit", "-qm", msg)
    _git(seed, "push", "-q", "origin", "HEAD:main")
    return _git(seed, "rev-parse", "HEAD")


def test_non_oci_only_commits_ahead_do_not_trigger_deploy_drift(tmp_path, monkeypatch):
    """GitHub main 仅多出非 OCI 路径改动（如 deploy/mac、clients、含中文名 docs）时不报 deploy_drift，也不占锁。"""
    _bare, seed, rel, app, pending, one = _setup(tmp_path)
    mac_sha = _commit_files(
        seed,
        {
            "deploy/mac/music-audio-sync.py": "print('mac-only')\n",
            "clients/ios/App.swift": "// swift\n",
            "docs/中文说明.md": "# 说明\n",
        },
        "mac-and-ios-only",
    )
    locked: list[str] = []
    real_lock = release_watch._lock

    def spy_lock(app_dir, cmd, who):
        locked.append(cmd)
        return real_lock(app_dir, cmd, who)

    monkeypatch.setattr(release_watch, "_lock", spy_lock)
    out = _check(app, rel, pending)
    assert out["skipped"] == ""
    assert out["problems"] == []
    assert out.get("non_oci_only") is True
    assert out["github_main"] == mac_sha
    assert out["live"] == one[:7]
    assert locked == []

    # 但若存在真实未收拾干净或拒收回执，仍必须正常报错
    (pending / "rejected").mkdir()
    (pending / "rejected" / "rel-9-1.json").write_text("{}", encoding="utf-8")
    out_with_rej = _check(app, rel, pending)
    assert len(out_with_rej["problems"]) == 1 and "rel-9-1.json" in out_with_rej["problems"][0]


def test_mixed_or_oci_commits_and_diff_error_still_trigger_deploy_drift(tmp_path, monkeypatch):
    """只要 live..main 中混入任意 OCI 路径（或 diff 失败），仍必须严格报「仓库比线上新，还没部署」。"""
    _bare, seed, rel, app, pending, one = _setup(tmp_path)
    _commit_files(seed, {"deploy/mac/music-audio-sync.py": "v1\n"}, "mac-only")
    # diff 失败时宁报不漏
    real_git = release_watch._git

    def fail_diff(repo, *args, timeout=release_watch.GIT_TIMEOUT):
        if args and args[0] == "diff":
            return subprocess.CompletedProcess(args, 1, "", "fatal: bad object")
        return real_git(repo, *args, timeout=timeout)

    monkeypatch.setattr(release_watch, "_git", fail_diff)
    out_err = _check(app, rel, pending)
    assert len(out_err["problems"]) == 1 and "仓库比线上新，还没部署" in out_err["problems"][0]

    # 恢复 git 后再叠一个改了 OCI 服务/systemd 文件的提交：必须报警
    monkeypatch.setattr(release_watch, "_git", real_git)
    srv_sha = _commit_files(seed, {"deploy/hakoniwa.service": "[Service]\n"}, "oci-service")
    out_srv = _check(app, rel, pending)
    assert len(out_srv["problems"]) == 1
    assert "仓库比线上新，还没部署" in out_srv["problems"][0]
    assert one[:7] in out_srv["problems"][0] and srv_sha[:7] in out_srv["problems"][0]
    assert not out_srv.get("non_oci_only")
