# tests/test_kettu_worker.py
from __future__ import annotations

import json
import shlex
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from hakoniwa import kettu_worker


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)
    return res.stdout.strip()


def _init_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / "README.md").write_text("init\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "initial")
    sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/remotes/github/main", sha)
    return sha


def _commit_file(ws: Path, name: str, content: str) -> str:
    _git(ws, "config", "user.email", "worker@example.com")
    _git(ws, "config", "user.name", "Worker")
    (ws / name).write_text(content, encoding="utf-8")
    _git(ws, "add", name)
    _git(ws, "commit", "-m", f"add {name}")
    return _git(ws, "rev-parse", "HEAD")


@pytest.mark.asyncio
async def test_develop_wait_complete_then_independent_accept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    root = tmp_path / "workshop-root"
    main_sha = _init_repo(repo)
    job_root = str(uuid.uuid4())
    dev_req = str(uuid.uuid4())
    acc_req = str(uuid.uuid4())

    claims = [
        {"ok": True, "job": {"root": job_root, "request": dev_req, "phase": "develop", "project": "箱庭", "model": "m-dev", "prompt": "do work", "base": main_sha, "head": None}},
    ]
    reports: list[dict] = []
    start_calls: list[dict] = []
    inspect_queue: list[dict] = []

    async def exchange(body: dict) -> dict:
        if body["op"] == "claim":
            return claims.pop(0) if claims else {"ok": True, "job": None}
        if body["op"] == "report":
            reports.append(body)
            return {"ok": True}
        raise AssertionError(body)

    async def fake_start(call, *, workspace: Path, request: str, phase: str, prompt: str) -> str:
        start_calls.append({"workspace": workspace, "request": request, "phase": phase})
        return f"sess-{phase}"

    async def fake_inspect(call, *, workspace: Path, session_id: str, phase: str) -> dict:
        item = inspect_queue.pop(0)
        if callable(item.get("action")):
            item["action"](workspace)
        return item["resp"]

    monkeypatch.setattr(kettu_worker, "desk", SimpleNamespace(
        PHASE_MODELS={"develop": "m-dev", "accept": "m-acc"},
        start=fake_start,
        inspect_session=fake_inspect,
    ))

    async def verify_blue() -> bool:
        return True

    verify_cmd = (sys.executable, "-c", "import pathlib; assert pathlib.Path('app.txt').read_text() == 'hello'")

    # 1. Claim + start develop
    assert await kettu_worker.run_once(exchange=exchange, call=object(), root=root, repo=repo, repos={"箱庭": repo}, verify=verify_cmd, verify_blue=verify_blue) is True
    assert len(start_calls) == 1
    dev_ws = start_calls[0]["workspace"]
    assert dev_ws == (root / "jobs" / job_root / dev_req).resolve()
    assert (root / "active.json").exists()

    # 2. Inspect waiting (awaiting_permission) - single session must not reopen
    inspect_queue.append({"resp": {"status": "awaiting_permission", "reply": "", "hint": f"need ok in {dev_ws} token=secret123"}})
    assert await kettu_worker.run_once(exchange=exchange, call=object(), root=root, repo=repo, repos={"箱庭": repo}, verify=verify_cmd, verify_blue=verify_blue) is True
    assert len(start_calls) == 1
    assert reports[-1]["status"] == "waiting"
    assert str(dev_ws) not in reports[-1]["detail"]["hint"]
    assert "secret123" not in reports[-1]["detail"]["hint"]
    assert (root / "active.json").exists()

    # 3. Inspect ready - commit in dev workspace and complete
    dev_sha_box = [_commit_file(dev_ws, "app.txt", "hello")]
    report = json.dumps({"base": main_sha, "head": dev_sha_box[0], "result": "ready"})
    inspect_queue.append({"resp": {"status": "ready", "reply": "progress...\n"+report, "hint": ""}})
    assert await kettu_worker.run_once(exchange=exchange, call=object(), root=root, repo=repo, repos={"箱庭": repo}, verify=verify_cmd, verify_blue=verify_blue) is True
    assert len(start_calls) == 1
    assert not (root / "active.json").exists()
    dev_report = reports[-1]
    assert dev_report["status"] == "completed"
    assert dev_report["detail"]["meta"]["thread_id"] == "sess-develop"
    assert dev_report["detail"]["messages"][0]["text"] == report
    assert dev_report["detail"]["activities"][0]["detail"] == dev_sha_box[0]
    assert dev_report["detail"]["git"]["files_changed"] == ["app.txt"]
    assert _git(repo, "rev-parse", "HEAD") == main_sha

    # 4. Claim + start independent accept session
    claims.append({"ok": True, "job": {"root": job_root, "request": acc_req, "phase": "accept", "project": "箱庭", "model": "m-acc", "prompt": "verify", "base": main_sha, "head": dev_sha_box[0]}})
    assert await kettu_worker.run_once(exchange=exchange, call=object(), root=root, repo=repo, repos={"箱庭": repo}, verify=verify_cmd, verify_blue=verify_blue) is True
    assert len(start_calls) == 2
    acc_ws = start_calls[1]["workspace"]
    assert acc_ws != dev_ws
    assert _git(acc_ws, "rev-parse", "HEAD") == dev_sha_box[0]

    # 5. Accept ready + local verify
    inspect_queue.append({"resp": {"status": "ready", "reply": json.dumps({"base": main_sha, "head": dev_sha_box[0], "result": "pass"}), "hint": ""}})
    assert await kettu_worker.run_once(exchange=exchange, call=object(), root=root, repo=repo, repos={"箱庭": repo}, verify=verify_cmd, verify_blue=verify_blue) is True
    assert len(start_calls) == 2
    assert not (root / "active.json").exists()
    acc_report = reports[-1]
    assert acc_report["status"] == "completed"
    assert acc_report["detail"]["meta"]["thread_id"] == "sess-accept"
    assert acc_report["detail"]["activities"][1]["command"] == shlex.join(verify_cmd)
    assert acc_report["detail"]["activities"][1]["exit_code"] == 0


@pytest.mark.asyncio
async def test_verify_blue_false_never_claims_or_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    called: list[str] = []

    async def exchange(body: dict) -> dict:
        called.append(body["op"])
        return {"ok": True, "job": None}

    async def fake_start(*args, **kwargs):
        called.append("start")
        return "s"

    monkeypatch.setattr(kettu_worker, "desk", SimpleNamespace(PHASE_MODELS={"develop": "m"}, start=fake_start))

    async def verify_blue() -> bool:
        return False

    assert await kettu_worker.run_once(exchange=exchange, call=object(), root=tmp_path / "root", repo=repo, verify=("true",), verify_blue=verify_blue) is False
    assert called == []


@pytest.mark.asyncio
async def test_empty_verify_refuses_claim(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    called: list[str] = []

    async def exchange(body: dict) -> dict:
        called.append(body["op"])
        return {"ok": True, "job": None}

    async def verify_blue() -> bool:
        return True

    assert await kettu_worker.run_once(exchange=exchange, call=object(), root=tmp_path / "root", repo=repo, verify=(), verify_blue=verify_blue) is False
    assert called == []


@pytest.mark.asyncio
async def test_start_failure_never_restarts_and_recovers_after_reconnect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    root = tmp_path / "root"
    main_sha = _init_repo(repo)
    job_root, req = str(uuid.uuid4()), str(uuid.uuid4())
    start_count, report_attempts = 0, 0
    reports: list[dict] = []

    async def exchange(body: dict) -> dict:
        nonlocal report_attempts
        if body["op"] == "claim":
            return {"ok": True, "job": {"root": job_root, "request": req, "phase": "develop", "project": "箱庭", "model": "m", "prompt": "p", "base": main_sha, "head": None}}
        report_attempts += 1
        if report_attempts == 1:
            return {"ok": False}
        reports.append(body)
        return {"ok": True}

    async def failing_start(*args, **kwargs) -> str:
        nonlocal start_count
        start_count += 1
        raise RuntimeError("mcp down")

    monkeypatch.setattr(kettu_worker, "desk", SimpleNamespace(PHASE_MODELS={"develop": "m"}, start=failing_start))

    async def verify_blue() -> bool:
        return True

    assert await kettu_worker.run_once(exchange=exchange, call=object(), root=root, repo=repo, repos={"箱庭": repo}, verify=("true",), verify_blue=verify_blue) is True
    assert start_count == 1
    assert (root / "active.json").exists()
    assert json.loads((root / "active.json").read_text())["session"] is None

    # Second run after reconnect: must not call desk.start again, must report start_unconfirmed and clear active.json
    assert await kettu_worker.run_once(exchange=exchange, call=object(), root=root, repo=repo, repos={"箱庭": repo}, verify=("true",), verify_blue=verify_blue) is True
    assert start_count == 1
    assert reports[0]["status"] == "failed" and reports[0]["detail"]["hint"] == "start_unconfirmed"
    assert not (root / "active.json").exists()
    assert (root / "jobs" / job_root / req).exists()


@pytest.mark.asyncio
async def test_accept_dirty_workspace_fails_and_keeps_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    root = tmp_path / "root"
    main_sha = _init_repo(repo)
    job_root, dev_req, acc_req = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    dev_ws = root / "jobs" / job_root / dev_req
    dev_ws.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "--local", "--no-hardlinks", str(repo), str(dev_ws)], check=True)
    dev_sha = _commit_file(dev_ws, "a.txt", "1")
    (root / "jobs" / job_root / "latest-dev").write_text(dev_req, encoding="utf-8")

    reports: list[dict] = []

    async def exchange(body: dict) -> dict:
        if body["op"] == "claim":
            return {"ok": True, "job": {"root": job_root, "request": acc_req, "phase": "accept", "project": "箱庭", "model": "m", "prompt": "v", "base": main_sha, "head": dev_sha}}
        reports.append(body)
        return {"ok": True}

    async def fake_start(*args, **kwargs) -> str:
        return "sess-acc"

    async def fake_inspect(call, *, workspace: Path, session_id: str, phase: str) -> dict:
        (workspace / "untracked.tmp").write_text("dirty", encoding="utf-8")
        return {"status": "ready", "reply": '{"ok": true}', "hint": ""}

    monkeypatch.setattr(kettu_worker, "desk", SimpleNamespace(PHASE_MODELS={"accept": "m"}, start=fake_start, inspect_session=fake_inspect))

    async def verify_blue() -> bool:
        return True

    assert await kettu_worker.run_once(exchange=exchange, call=object(), root=root, repo=repo, repos={"箱庭": repo}, verify=("true",), verify_blue=verify_blue) is True
    assert await kettu_worker.run_once(exchange=exchange, call=object(), root=root, repo=repo, repos={"箱庭": repo}, verify=("true",), verify_blue=verify_blue) is True
    assert reports[-1]["status"] == "failed"
    assert (root / "jobs" / job_root / acc_req).exists()
    assert not (root / "active.json").exists()


@pytest.mark.asyncio
async def test_rejects_path_traversal_uuid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    start_called = False

    async def exchange(body: dict) -> dict:
        if body["op"] == "claim":
            return {"ok": True, "job": {"root": str(uuid.uuid4()), "request": "../escape", "phase": "develop", "model": "m", "prompt": "x", "base": None, "head": None}}
        return {"ok": True}

    async def fake_start(*args, **kwargs) -> str:
        nonlocal start_called
        start_called = True
        return "s"

    monkeypatch.setattr(kettu_worker, "desk", SimpleNamespace(PHASE_MODELS={"develop": "m"}, start=fake_start))

    async def verify_blue() -> bool:
        return True

    assert await kettu_worker.run_once(exchange=exchange, call=object(), root=tmp_path / "root", repo=repo, verify=("true",), verify_blue=verify_blue) is True
    assert not start_called
    assert not (tmp_path / "escape").exists()


async def test_model_mismatch_stops_before_opening_desktop(tmp_path):
    reports = []
    job = dict(root=str(uuid.uuid4()), request=str(uuid.uuid4()), phase="develop",
               project="箱庭", model="gemini-4-carbon", prompt="test")

    async def exchange(body):
        if body["op"] == "claim":
            return {"ok": True, "job": job}
        reports.append(body)
        return {"ok": True}

    async def verify_blue():
        return True

    await kettu_worker.run_once(exchange=exchange, call=None, root=tmp_path, repo=tmp_path,
                                verify=("true",), verify_blue=verify_blue)
    assert reports[0]["status"] == "failed"
    assert reports[0]["detail"]["hint"] == "model_mismatch"
    assert not (tmp_path / "jobs").exists()


@pytest.mark.asyncio
async def test_worker_rejects_unmapped_or_missing_project_without_falling_back_to_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "hakoniwa"
    _init_repo(repo)
    for bad_project, expected_hint in (("年轮", "project_unmapped"), ("", "project_missing")):
        reports: list[dict] = []
        root = tmp_path / f"root-{expected_hint}"
        job = {
            "root": str(uuid.uuid4()), "request": str(uuid.uuid4()), "phase": "develop",
            "project": bad_project, "model": "m", "prompt": "p", "base": None, "head": None,
        }

        async def exchange(body):
            if body["op"] == "claim":
                return {"ok": True, "job": job}
            reports.append(body)
            return {"ok": True}

        monkeypatch.setattr(kettu_worker, "desk", SimpleNamespace(PHASE_MODELS={"develop": "m"}))
        async def verify_blue():
            return True

        await kettu_worker.run_once(
            exchange=exchange, call=None, root=root, repo=repo, repos={"箱庭": repo},
            verify=("true",), verify_blue=verify_blue,
        )
        assert reports[0]["status"] == "failed" and reports[0]["detail"]["hint"] == expected_hint
        assert not (root / "jobs").exists()


def test_accept_rejects_partial_pytest_and_excludes_shared_dsn(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    _init_repo(repo)
    monkeypatch.setenv("HAKONIWA_TEST_DATABASE_URL", "must-not-be-used")
    monkeypatch.setenv("TEST_DATABASE_URL", "must-not-be-used")
    head = _commit_file(repo, "test_sample.py", '''import os, pytest

def test_env():
    assert os.environ["HAKONIWA_TEST_DATABASE_URL"] == os.environ["TEST_DATABASE_URL"] == ""

def test_database():
    pytest.skip("missing isolated database")
''')
    cmd = (sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "-q")
    assert kettu_worker._run_verify(repo, (*cmd, "test_sample.py::test_env"), head)[0]
    assert not kettu_worker._run_verify(repo, cmd, head)[0]


def test_extract_reply_json_supports_fences_and_kettu_next() -> None:
    payload = {"result": "ready", "base": "a" * 40, "head": "b" * 40, "evidence": "ok"}
    raw = json.dumps(payload, ensure_ascii=False)

    fenced = f"完成开发。\n```json\n{raw}\n```\n<!--kettu-next: 继续审查-->"
    line, parsed = kettu_worker._extract_reply_json(fenced)
    assert parsed == payload and json.loads(line) == payload

    inline_fence = f"说明\n{raw}```\n"
    line2, parsed2 = kettu_worker._extract_reply_json(inline_fence)
    assert parsed2 == payload and json.loads(line2) == payload

    assert kettu_worker._extract_reply_json("纯文字无 JSON") is None
    assert kettu_worker._extract_reply_json("```json\n[1, 2, 3]\n```") is None


@pytest.mark.asyncio
async def test_non_hakoniwa_project_uses_own_verify_and_cleans_node_modules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source_repo = tmp_path / "rigu"
    root = tmp_path / "root"
    _init_repo(source_repo)
    (source_repo / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
    (source_repo / "package.json").write_text(
        json.dumps({"name": "demo-node", "scripts": {"test": "node -e \"require('fs').existsSync('node_modules/marker') || process.exit(1)\""}}),
        encoding="utf-8",
    )
    (source_repo / "node_modules").mkdir()
    (source_repo / "node_modules" / "marker").write_text("ok", encoding="utf-8")
    _git(source_repo, "add", ".gitignore", "package.json")
    _git(source_repo, "commit", "-m", "add package")
    main_sha = _git(source_repo, "rev-parse", "HEAD")
    _git(source_repo, "update-ref", "refs/remotes/github/main", main_sha)

    job_root, dev_req, acc_req = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    dev_ws = root / "jobs" / job_root / dev_req
    dev_ws.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "--local", "--no-hardlinks", str(source_repo), str(dev_ws)], check=True)
    dev_sha = _commit_file(dev_ws, "feature.js", "export const x = 1;\n")
    (root / "jobs" / job_root / "latest-dev").write_text(dev_req, encoding="utf-8")

    reports: list[dict] = []

    async def exchange(body: dict) -> dict:
        if body["op"] == "claim":
            return {"ok": True, "job": {"root": job_root, "request": acc_req, "phase": "accept", "project": "日谷自拼盒", "model": "m-acc", "prompt": "v", "base": main_sha, "head": dev_sha}}
        reports.append(body)
        return {"ok": True}

    async def fake_start(*args, **kwargs) -> str:
        return "sess-acc-node"

    async def fake_inspect(call, *, workspace: Path, session_id: str, phase: str) -> dict:
        reply = f"```json\n{json.dumps({'base': main_sha, 'head': dev_sha, 'result': 'pass', 'evidence': 'ok'})}\n```\n<!--kettu-next: 完成-->"
        return {"status": "ready", "reply": reply, "hint": "", "attachments": [{"id": "kettu-shot-1", "type": "image", "mime_type": "image/png"}]}

    monkeypatch.setattr(kettu_worker, "desk", SimpleNamespace(PHASE_MODELS={"accept": "m-acc"}, start=fake_start, inspect_session=fake_inspect))

    async def verify_blue() -> bool:
        return True

    hakoniwa_verify = (sys.executable, "-m", "pytest", "-q", "tests/test_backend_standard.py")
    assert await kettu_worker.run_once(exchange=exchange, call=object(), root=root, repo=tmp_path, repos={"日谷自拼盒": source_repo}, verify=hakoniwa_verify, verify_blue=verify_blue) is True
    assert await kettu_worker.run_once(exchange=exchange, call=object(), root=root, repo=tmp_path, repos={"日谷自拼盒": source_repo}, verify=hakoniwa_verify, verify_blue=verify_blue) is True
    assert reports[-1]["status"] == "completed"
    assert reports[-1]["detail"]["activities"][1]["command"] == "npm test"
    assert reports[-1]["detail"]["messages"][0]["attachments"] == [{"id": "kettu-shot-1", "type": "image", "mime_type": "image/png"}]
    acc_ws = root / "jobs" / job_root / acc_req
    assert not (acc_ws / "node_modules").exists()


def test_missing_verify_config_in_unknown_repo_returns_explicit_code(tmp_path: Path) -> None:
    repo = tmp_path / "bare-other"
    head = _init_repo(repo)
    ok, act, code = kettu_worker._run_verify(repo, (sys.executable, "-m", "pytest", "-q", "tests/test_backend_standard.py"), head)
    assert not ok and act["exit_code"] == -1 and code == "verify_config_missing"
