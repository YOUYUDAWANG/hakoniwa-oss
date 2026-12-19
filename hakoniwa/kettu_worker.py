# hakoniwa/kettu_worker.py
from __future__ import annotations

import asyncio
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from . import affected_tests
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from . import kettu_desktop as desk

PHASES = frozenset({"develop", "fix", "review", "second", "recheck", "accept"})
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_ACTIVE_KEYS = frozenset({"root", "request", "phase", "session", "base", "head"})
_ACTIVE_OPTIONAL_KEYS = frozenset({
    "receipt",
    "project",
    "unconfirmed_attempts",
    "unconfirmed_since",
    "reject_attempts",
    "inspect_error_attempts",
    "inspect_last_error",
    "candidate_session",
    "q_reconcile_attempts",
    "q_observe_polls",
    "q_last_attempt_at",
    "released_by_server",
    "manual_verification_required",
    "quarantined_reason",
    "quarantined_at",
})
_MAX_UNCONFIRMED_ATTEMPTS = 12
_MAX_REJECT_ATTEMPTS = 5
_MAX_INSPECT_ERROR_ATTEMPTS = 5
_MAX_QUARANTINE_RECONCILE_ATTEMPTS = 12
_MAX_RELEASED_OBSERVE_POLLS = 360
_MAX_DIFF, _VERIFY_TIMEOUT = 4000, 900
_KETTU_NEXT_RE = re.compile(r"^<!--\s*kettu-next:.*-->$")
_FENCE_OPEN_RE = re.compile(r"^```(?:json)?\s*$", re.I)


def _is_uuid(val: Any) -> bool:
    return isinstance(val, str) and bool(_UUID_RE.fullmatch(val))


def _is_sha(val: Any) -> bool:
    return isinstance(val, str) and bool(_SHA_RE.fullmatch(val))


def _safe_path(base: Path, *parts: str) -> Path:
    root = base.resolve()
    target = root.joinpath(*parts).resolve()
    if not target.is_relative_to(root) or target == root:
        raise ValueError("path traversal")
    return target


def _safe_hint(hint: Any, *paths: Path) -> str:
    text = str(hint or "").strip()
    for p in paths:
        text = text.replace(str(p), "<path>").replace(str(p.resolve()), "<path>")
    text = re.sub(r"(?i)(token|secret|key|password|bearer)\s*[:= ]\s*\S+", r"\1=<redacted>", text)
    return " ".join(text.split())[:200]


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with os.fdopen(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as stream:
        stream.write(text)
    os.replace(tmp, path)


def _read_active(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or set(data) - _ACTIVE_OPTIONAL_KEYS != _ACTIVE_KEYS:
        raise ValueError("invalid active schema")
    if not (_is_uuid(data["root"]) and _is_uuid(data["request"]) and data["phase"] in PHASES):
        raise ValueError("invalid active ids")
    if "project" in data and (not isinstance(data["project"], str) or not data["project"].strip()):
        raise ValueError("invalid project")
    if "receipt" in data:
        receipt = data["receipt"]
        if (not isinstance(receipt, dict) or set(receipt) != {"status", "detail"}
                or receipt["status"] not in ("failed", "completed") or not isinstance(receipt["detail"], dict)):
            raise ValueError("invalid pending receipt")
    sess = data["session"]
    if sess is not None and (not isinstance(sess, str) or not sess or "\n" in sess):
        raise ValueError("invalid session")
    for k in ("base", "head"):
        if data[k] is not None and not _is_sha(data[k]):
            raise ValueError(f"invalid {k}")
    return data


def _git_env() -> dict[str, str]:
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "TMPDIR") if k in os.environ}
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _git(cwd: Path | None, *args: str) -> str:
    cmd = ["git", *(["-C", str(cwd)] if cwd else []), *args]
    res = subprocess.run(cmd, check=True, capture_output=True, text=True, env=_git_env(), stdin=subprocess.DEVNULL)
    return res.stdout.strip()


def _git_ok(cwd: Path, *args: str) -> bool:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, env=_git_env(), stdin=subprocess.DEVNULL).returncode == 0


def _latest_dev_file(root: Path, job_root: str) -> Path:
    return _safe_path(root, "jobs", job_root, "latest-dev")


def _prepare_workspace(root: Path, repo: Path, job: dict[str, Any]) -> tuple[Path, str, str | None]:
    job_root, req, phase = job["root"], job["request"], job["phase"]
    if not (_is_uuid(job_root) and _is_uuid(req) and phase in PHASES):
        raise ValueError("invalid job identifiers")
    ws = _safe_path(root, "jobs", job_root, req)
    if ws.exists():
        raise FileExistsError("workspace exists")
    main_sha = ""
    for ref in ("github/main^{commit}", "origin/main^{commit}", "main^{commit}", "HEAD^{commit}"):
        if _git_ok(repo, "rev-parse", "--verify", ref):
            main_sha = _git(repo, "rev-parse", "--verify", ref)
            break
    if not main_sha:
        raise ValueError("missing main ref")
    base_sha = job.get("base") or main_sha
    if not _is_sha(base_sha) or (phase == "develop" and base_sha != main_sha):
        raise ValueError("invalid base sha")
    if phase == "develop":
        src, checkout_sha, expected_head = repo, base_sha, None
    else:
        dev_req = _latest_dev_file(root, job_root).read_text(encoding="utf-8").strip()
        if not _is_uuid(dev_req):
            raise ValueError("invalid latest-dev")
        src = _safe_path(root, "jobs", job_root, dev_req)
        head_sha = job.get("head")
        if not _is_sha(head_sha):
            raise ValueError("missing head sha")
        checkout_sha = head_sha
        expected_head = None if phase == "fix" else head_sha
    ws.parent.mkdir(parents=True, exist_ok=True)
    _git(None, "clone", "--local", "--no-hardlinks", "--no-checkout", str(src), str(ws))
    for field in ("user.name", "user.email"):
        if _git_ok(repo, "config", "--get", field):
            _git(ws, "config", field, _git(repo, "config", "--get", field))
    _git(ws, "switch", "-c", f"workshop-{req[:8]}", checkout_sha)
    # R10 P0-01：在托管工作树 .git/hakoniwa-job.json 持久化真实项目归属（不污染 git status），四项目统一可还原
    proj_meta = {
        "project": str(job.get("project") or "").strip(),
        "root": job_root,
        "request": req,
        "phase": phase,
    }
    _atomic_write(ws / ".git" / "hakoniwa-job.json", json.dumps(proj_meta, ensure_ascii=False))
    return ws, base_sha, expected_head


def _collect_git(ws: Path, base_sha: str | None, expected_head: str | None) -> tuple[str, list[str], str, bool]:
    if _git(ws, "status", "--porcelain"):
        raise ValueError("dirty workspace")
    actual = _git(ws, "rev-parse", "--verify", "HEAD^{commit}")
    if expected_head and actual != expected_head:
        raise ValueError("head mismatch")
    if base_sha and not _git_ok(ws, "merge-base", "--is-ancestor", base_sha, actual):
        raise ValueError("base not ancestor")
    diff_range = f"{base_sha}..{actual}" if base_sha else f"{actual}~1..{actual}"
    files = [f for f in _git(ws, "diff", "--name-only", diff_range).splitlines() if f]
    raw_diff = _git(ws, "diff", diff_range)
    return actual, files, raw_diff[:_MAX_DIFF], len(raw_diff) > _MAX_DIFF


@contextmanager
def _test_database():
    # A private socket and fresh data directory for each Studio acceptance run.
    with tempfile.TemporaryDirectory(prefix="hk-pg-", dir="/tmp") as tmp:
        def run(*args):
            subprocess.run(args, check=True, env=_git_env(), stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60)
        db = str(Path(tmp) / "db")
        run("initdb", "-D", db, "--locale=C", "-E", "UTF8")
        run("pg_ctl", "-D", db, "-l", str(Path(tmp) / "log"), "-o", f"-k {tmp} -c listen_addresses='' -F", "start")
        try:
            run("createdb", "-h", tmp, "kettu_test")
            yield f"postgresql:///kettu_test?host={tmp}"
        finally:
            run("pg_ctl", "-D", db, "-m", "fast", "stop")


def _extract_reply_json(reply: Any) -> tuple[str, dict[str, Any]] | None:
    """Parse a trailing JSON receipt object, tolerating markdown code fences and trailing kettu-next hints."""
    lines = [ln.strip() for ln in str(reply or "").splitlines() if ln.strip()]
    while lines and _KETTU_NEXT_RE.match(lines[-1]):
        lines.pop()
    if not lines:
        return None
    tail = lines[-1]
    if tail == "```":
        start = None
        for idx in range(len(lines) - 2, -1, -1):
            if _FENCE_OPEN_RE.match(lines[idx]):
                start = idx
                break
        if start is None:
            return None
        block = "\n".join(lines[start + 1 : -1]).strip()
        if not block:
            return None
        try:
            parsed = json.loads(block)
        except ValueError:
            return None
        if not isinstance(parsed, dict):
            return None
        return json.dumps(parsed, ensure_ascii=False, separators=(",", ":")), parsed
    candidate = tail.removesuffix("```").strip()
    try:
        parsed = json.loads(candidate)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    return candidate, parsed


def _has_missing_verify_target(ws: Path, verify: tuple[str, ...]) -> bool:
    for tok in verify:
        clean = tok.split("::", 1)[0]
        if (clean.startswith("tests/") or clean.endswith((".py", ".mjs", ".js", ".ts"))) and not clean.startswith("-"):
            if not (ws / clean).exists():
                return True
    return False


def _resolve_verify_command(
    ws: Path,
    verify: tuple[str, ...],
    files: tuple[str, ...] | list[str] = (),
    source_repo: Path | None = None,
) -> tuple[tuple[str, ...] | None, bool, Path | None]:
    studio = (ws / "hakoniwa/affected_tests.py").is_file() and (ws / "tests/conftest.py").is_file()
    if studio:
        selected = affected_tests.select_necessary(ws, list(files))
        return tuple(dict.fromkeys((*verify, *selected))), True, None
    if not _has_missing_verify_target(ws, verify):
        return verify, False, None
    pkg_json = ws / "package.json"
    if pkg_json.is_file():
        try:
            pkg = json.loads(pkg_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pkg = {}
        test_script = str((pkg.get("scripts") or {}).get("test") or "").strip() if isinstance(pkg, dict) else ""
        if test_script and "no test specified" not in test_script.lower():
            link_src = None
            if source_repo is not None:
                cand = source_repo / "node_modules"
                if cand.is_dir() and not (ws / "node_modules").exists():
                    link_src = cand
            return ("npm", "test"), False, link_src
    if (ws / "pyproject.toml").is_file() and (ws / "tests").is_dir():
        py = sys.executable
        if source_repo is not None:
            venv_py = source_repo / ".venv/bin/python"
            if venv_py.is_file():
                py = str(venv_py)
        return (py, "-m", "pytest", "-q"), False, None
    return None, False, None


def _run_verify(
    ws: Path,
    verify: tuple[str, ...],
    expected_head: str,
    files=(),
    source_repo: Path | None = None,
) -> tuple[bool, dict[str, Any], str]:
    resolved_cmd, use_studio_pg, link_node_modules = _resolve_verify_command(ws, verify, files, source_repo)
    if resolved_cmd is None:
        act = {"type": "command_execution", "command": shlex.join(verify), "status": "failed", "exit_code": -1}
        return False, act, "verify_config_missing"
    # Never let the test fixture discover a shared DSN in ~/.agent-autoloop/env.
    # Database-backed checks need an explicitly provisioned disposable database.
    env = {**_git_env(), "HAKONIWA_TEST_DATABASE_URL": "", "TEST_DATABASE_URL": ""}
    pytest = Path(resolved_cmd[0]).name in {"pytest", "py.test"} or any(pair == ("-m", "pytest") for pair in zip(resolved_cmd, resolved_cmd[1:]))
    linked_nm: Path | None = None
    try:
        if link_node_modules is not None:
            nm_target = ws / "node_modules"
            nm_target.symlink_to(link_node_modules)
            linked_nm = nm_target
        database = _test_database() if use_studio_pg and pytest else nullcontext("")
        with database as dsn, tempfile.TemporaryDirectory(prefix="kettu-check-") as directory:
            env["HAKONIWA_TEST_DATABASE_URL"] = dsn
            report = Path(directory) / "results.xml"
            command = [*resolved_cmd, f"--junitxml={report}"] if pytest else list(resolved_cmd)
            rc = subprocess.run(command, cwd=ws, shell=False, env=env, capture_output=True,
                                timeout=_VERIFY_TIMEOUT, stdin=subprocess.DEVNULL).returncode
            if pytest and rc == 0:
                cases = ET.parse(report).findall(".//testcase")
                if not cases or any(case.find("skipped") is not None for case in cases):
                    rc = -1
    except (subprocess.SubprocessError, OSError, ET.ParseError):
        rc = -1
    finally:
        if linked_nm is not None and linked_nm.is_symlink():
            linked_nm.unlink(missing_ok=True)
    clean_after = not _git(ws, "status", "--porcelain") and _git(ws, "rev-parse", "--verify", "HEAD^{commit}") == expected_head
    act = {"type": "command_execution", "command": shlex.join(resolved_cmd), "status": "completed" if rc == 0 else "failed", "exit_code": rc}
    return rc == 0 and clean_after, act, "" if (rc == 0 and clean_after) else "verify_failed"


def _meta(active: dict[str, Any]) -> dict[str, Any]:
    return {"environment_id": "kettu-studio", "thread_id": active["session"] or "", "latest_run_id": active["request"], "latest_user_message_id": active["request"], "model": desk.PHASE_MODELS[active["phase"]]}


async def _report_ack(exchange: Any, active: dict[str, Any], status: str, detail: dict[str, Any]) -> dict[str, Any]:
    ack = await exchange({"op": "report", "root": active["root"], "request": active["request"], "session": active["session"] or "", "status": status, "detail": detail})
    return ack if isinstance(ack, dict) else {}


async def _report(exchange: Any, active: dict[str, Any], status: str, detail: dict[str, Any]) -> bool:
    ack = await _report_ack(exchange, active, status, detail)
    return ack.get("ok") is True


def _quarantine_active(root: Path, path: Path, active: dict[str, Any], reason: str) -> None:
    """R10 P0-02 / R11 P1-03：单步原子 rename 将活动记录迁入 quarantine/（先原地原子写新内容，再 os.replace(path, q_path)，杜绝双份残留）。"""
    q_dir = root / "quarantine"
    q_dir.mkdir(parents=True, exist_ok=True)
    q_path = q_dir / f"{active.get('root', 'unknown')}_{active.get('request', 'unknown')}.json"
    record = {**active, "quarantined_reason": reason, "quarantined_at": datetime.now(timezone.utc).isoformat()}
    _atomic_write(path, json.dumps(record, ensure_ascii=False))
    os.replace(path, q_path)


async def _strict_verify_recovered_session(call: Any, ws: Path, session_id: str, phase: str) -> bool:
    """R11 P1-04：恢复绑定 session 前执行严格核验（即使 status=='starting' 也必须有且匹配实际阶段模型）。"""
    inspect_fn = getattr(desk, "inspect_session", None)
    if not callable(inspect_fn) or call is None or not ws.is_dir():
        return False
    try:
        await inspect_fn(call, workspace=ws, session_id=session_id, phase=phase, require_model_strict=True)
        return True
    except TypeError:
        return False
    except Exception:  # noqa: BLE001
        return False


async def _finish(
    exchange,
    path: Path,
    active: dict,
    status: str,
    detail: dict,
    *,
    call: Any = None,
    ws: Path | None = None,
    root: Path | None = None,
) -> bool:
    # Persist exactly what was observed before sending. Reconnecting must never
    # run an acceptance command again or read a later turn as this one's reply.
    is_unconfirmed = status == "failed" and isinstance(detail, dict) and detail.get("hint") == "start_unconfirmed"
    is_quarantined_file = root is not None and path.parent == (root / "quarantine")
    if "receipt" not in active and not is_unconfirmed:
        active["receipt"] = {"status": status, "detail": detail}
        _atomic_write(path, json.dumps(active, ensure_ascii=False))
    ack = await _report_ack(exchange, active, status, detail)
    if ack.get("ok") is True:
        # R10 P1-02 / R11 P0-01：服务端明确指示释放本地活动/隔离记录
        if ack.get("release_active") is True:
            path.unlink(missing_ok=True)
            return True
        # R10 P1-02 / R11 P1-04：服务端已找回 session -> 必须通过 require_model_strict=True 严格核验后才能正式绑定！
        # 若仍在 starting 且模型缺失，仅记为 candidate_session，绝不提前清空未知计数或退出对账！
        rec_sid = str(ack.get("recovered_session") or "").strip()
        if is_unconfirmed and rec_sid and call is not None and ws is not None:
            if await _strict_verify_recovered_session(call, ws, rec_sid, active["phase"]):
                active["session"] = rec_sid
                active.pop("candidate_session", None)
                active.pop("receipt", None)
                active.pop("unconfirmed_attempts", None)
                active.pop("unconfirmed_since", None)
                _atomic_write(path, json.dumps(active, ensure_ascii=False))
                return True
            active["candidate_session"] = rec_sid
        # R8 P0-02 / R10 P0-02：服务端指示 keep_active 时保留；达到阈值原子隔离释放唯一 Worker 槽位！
        if is_unconfirmed and ack.get("keep_active") is True:
            if not is_quarantined_file:
                attempts = int(active.get("unconfirmed_attempts") or 0) + 1
                active["unconfirmed_attempts"] = attempts
                active.setdefault("unconfirmed_since", datetime.now(timezone.utc).isoformat())
                if root is not None and attempts >= _MAX_UNCONFIRMED_ATTEMPTS:
                    _quarantine_active(root, path, active, "max_unconfirmed_attempts_exceeded")
                    return True
            _atomic_write(path, json.dumps(active, ensure_ascii=False))
            return True
        path.unlink(missing_ok=True)
    elif isinstance(ack, dict) and ack.get("ok") is False and ack.get("error"):
        # R11/R12 P0-01 + P1-03：服务端明确拒收（非网络断线异常）的持久化回执做有界重试：
        # 活动槽位达 _MAX_REJECT_ATTEMPTS 原子隔离释放唯一 Worker；隔离队列内达 _MAX_QUARANTINE_RECONCILE_ATTEMPTS 标人工核实并轮转防队首饥饿！
        if not is_quarantined_file and root is not None:
            r_att = int(active.get("reject_attempts") or 0) + 1
            active["reject_attempts"] = r_att
            if r_att >= _MAX_REJECT_ATTEMPTS:
                active["q_last_attempt_at"] = datetime.now(timezone.utc).isoformat()
                _quarantine_active(root, path, active, f"server_rejected:{str(ack.get('error'))[:80]}")
                return True
            _atomic_write(path, json.dumps(active, ensure_ascii=False))
        elif is_quarantined_file:
            q_att = int(active.get("q_reconcile_attempts") or 0) + 1
            active["q_reconcile_attempts"] = q_att
            active["q_last_attempt_at"] = datetime.now(timezone.utc).isoformat()
            if q_att >= _MAX_QUARANTINE_RECONCILE_ATTEMPTS:
                active["manual_verification_required"] = True
            _atomic_write(path, json.dumps(active, ensure_ascii=False))
    elif is_unconfirmed and not callable(getattr(desk, "find_session_for_request", None)):
        # 兼容无 find_session_for_request 的极简 stub：保持原断线重报行为
        if "receipt" not in active:
            active["receipt"] = {"status": status, "detail": detail}
            _atomic_write(path, json.dumps(active, ensure_ascii=False))
    return True


async def _fail_active(
    exchange: Any,
    active_path: Path,
    active: dict[str, Any],
    hint: str,
    activities: list[dict[str, Any]] | None = None,
    *,
    call: Any = None,
    ws: Path | None = None,
    root: Path | None = None,
) -> bool:
    detail: dict[str, Any] = {"meta": _meta(active), "hint": hint}
    if activities:
        detail["activities"] = activities
    return await _finish(exchange, active_path, active, "failed", detail, call=call, ws=ws, root=root)


async def _recover_unconfirmed_session(
    exchange: Any,
    call: Any,
    ws: Path,
    active_path: Path,
    active: dict[str, Any],
    *,
    root: Path | None = None,
) -> tuple[bool, bool]:
    """R9 P0-01 / R10 P1-02：对 session 未知的活跃记录尝试按原 workspace+request+phase 反查真实 Kettu 会话。
    仅当返回 status=='found' 且唯一核验通过时绑定 session；其余一律上报 start_unconfirmed 并接受服务端已找回 session 的核验收敛！"""
    find_fn = getattr(desk, "find_session_for_request", None)
    if callable(find_fn) and ws.is_dir():
        cand_sid = str(active.get("candidate_session") or "").strip()
        if cand_sid and await _strict_verify_recovered_session(call, ws, cand_sid, active["phase"]):
            active["session"] = cand_sid
            active.pop("candidate_session", None)
            active.pop("receipt", None)
            active.pop("unconfirmed_attempts", None)
            active.pop("unconfirmed_since", None)
            _atomic_write(active_path, json.dumps(active, ensure_ascii=False))
            return True, False
        try:
            lookup = await find_fn(call, workspace=ws, request=active["request"], phase=active["phase"])
        except Exception:  # noqa: BLE001
            lookup = {"status": "not_found_unconfirmed", "found": False, "confirmed_absent": False}
        if (
            isinstance(lookup, dict)
            and lookup.get("status") == "found"
            and lookup.get("found") is True
            and isinstance(lookup.get("session_id"), str)
            and lookup["session_id"]
        ):
            active["session"] = lookup["session_id"]
            active.pop("receipt", None)
            active.pop("unconfirmed_attempts", None)
            active.pop("unconfirmed_since", None)
            _atomic_write(active_path, json.dumps(active, ensure_ascii=False))
            return True, False
    await _fail_active(exchange, active_path, active, "start_unconfirmed", call=call, ws=ws, root=root)
    return False, True


async def _handle_active(
    exchange: Any,
    call: Any,
    root: Path,
    repo: Path,
    verify: tuple[str, ...],
    active_path: Path,
    active: dict[str, Any],
    repos: dict[str, Path] | None = None,
) -> bool:
    ws = _safe_path(root, "jobs", active["root"], active["request"])
    if active["session"] is None:
        recovered, done = await _recover_unconfirmed_session(exchange, call, ws, active_path, active, root=root)
        if done or not recovered:
            return True
    is_quarantined_file = active_path.parent == (root / "quarantine")
    try:
        info = await desk.inspect_session(call, workspace=ws, session_id=active["session"], phase=active["phase"])
    except Exception as exc:  # noqa: BLE001
        # R13 P0-01：设备检查持续异常（归档/工作树消失/身份核验失败等）有界移交隔离释放唯一槽位，
        # 完整保留原证据与错误信息，绝不误判为 stopped，也绝不重调 desk.start()！
        safe_err = _safe_hint(str(exc), root, repo)[:120] or exc.__class__.__name__
        now_ts = datetime.now(timezone.utc).isoformat()
        active["inspect_last_error"] = safe_err
        active["q_last_attempt_at"] = now_ts
        if not is_quarantined_file:
            i_att = int(active.get("inspect_error_attempts") or 0) + 1
            active["inspect_error_attempts"] = i_att
            if i_att >= _MAX_INSPECT_ERROR_ATTEMPTS:
                _quarantine_active(root, active_path, active, f"inspect_error:{safe_err[:80]}")
                return True
            _atomic_write(active_path, json.dumps(active, ensure_ascii=False))
        else:
            q_att = int(active.get("q_reconcile_attempts") or 0) + 1
            active["q_reconcile_attempts"] = q_att
            if q_att >= _MAX_QUARANTINE_RECONCILE_ATTEMPTS:
                active["manual_verification_required"] = True
            _atomic_write(active_path, json.dumps(active, ensure_ascii=False))
        return True
    if "inspect_error_attempts" in active or "inspect_last_error" in active:
        active.pop("inspect_error_attempts", None)
        active.pop("inspect_last_error", None)
        if is_quarantined_file:
            active["q_reconcile_attempts"] = 0
        _atomic_write(active_path, json.dumps(active, ensure_ascii=False))
    status, hint = info.get("status"), _safe_hint(info.get("hint"), root, repo)
    if status in {"starting", "running", "awaiting_permission"}:
        rep_status = "waiting" if status == "awaiting_permission" else "running"
        ack = await _report_ack(exchange, active, rep_status, {"meta": _meta(active), "hint": hint})
        if ack.get("ok") is True and ack.get("release_active") is True:
            # R12/R14 P0-01 + P1：服务端明确释放领取槽位是成功响应而非失败！
            # 活动槽位单步原子移交 quarantine/ 释放 active.json；若已在隔离队列，清零连续失败计数并计入正常观察计数 q_observe_polls！
            active["released_by_server"] = True
            active["q_last_attempt_at"] = datetime.now(timezone.utc).isoformat()
            if not is_quarantined_file:
                _quarantine_active(root, active_path, active, "server_released_active_session")
            else:
                active["q_reconcile_attempts"] = 0
                active.pop("inspect_last_error", None)
                obs = int(active.get("q_observe_polls") or 0) + 1
                active["q_observe_polls"] = obs
                if obs >= _MAX_RELEASED_OBSERVE_POLLS:
                    active["manual_verification_required"] = True
                _atomic_write(active_path, json.dumps(active, ensure_ascii=False))
            return True
        if ack.get("ok") is True:
            # R15 P1：普通 running/waiting 成功回执同样清零连续拒收/失败计数并刷新轮转时间！
            dirty_ok = False
            if not is_quarantined_file:
                if active.pop("reject_attempts", None) is not None:
                    dirty_ok = True
            else:
                if int(active.get("q_reconcile_attempts") or 0) != 0 or "inspect_last_error" in active:
                    active["q_reconcile_attempts"] = 0
                    active.pop("inspect_last_error", None)
                    dirty_ok = True
                active["q_last_attempt_at"] = datetime.now(timezone.utc).isoformat()
                dirty_ok = True
            if dirty_ok:
                _atomic_write(active_path, json.dumps(active, ensure_ascii=False))
            return True
        if isinstance(ack, dict) and ack.get("ok") is False and ack.get("error"):
            if not is_quarantined_file:
                r_att = int(active.get("reject_attempts") or 0) + 1
                active["reject_attempts"] = r_att
                if r_att >= _MAX_REJECT_ATTEMPTS:
                    active["q_last_attempt_at"] = datetime.now(timezone.utc).isoformat()
                    _quarantine_active(root, active_path, active, f"server_rejected:{str(ack.get('error'))[:80]}")
                    return True
                _atomic_write(active_path, json.dumps(active, ensure_ascii=False))
            else:
                q_att = int(active.get("q_reconcile_attempts") or 0) + 1
                active["q_reconcile_attempts"] = q_att
                active["q_last_attempt_at"] = datetime.now(timezone.utc).isoformat()
                if q_att >= _MAX_QUARANTINE_RECONCILE_ATTEMPTS:
                    active["manual_verification_required"] = True
                _atomic_write(active_path, json.dumps(active, ensure_ascii=False))
        return True
    if status != "ready":
        return await _fail_active(exchange, active_path, active, hint or f"session_{status}", call=call, ws=ws, root=root)
    try:
        extracted = _extract_reply_json(info.get("reply"))
        if extracted is None:
            raise ValueError("invalid reply json")
        report_line, report = extracted
        actual, files, excerpt, trunc = await asyncio.to_thread(_collect_git, ws, active["base"], active["head"])
    except Exception:
        return await _fail_active(exchange, active_path, active, "git_or_reply_invalid", call=call, ws=ws, root=root)
    if report.get("base") != active["base"] or report.get("head") != actual:
        return await _fail_active(exchange, active_path, active, "revision_mismatch", call=call, ws=ws, root=root)
    activities: list[dict[str, Any]] = [{"type": "command_execution", "run_id": active["request"], "command": "git rev-parse HEAD", "status": "completed", "exit_code": 0, "detail": actual}]
    if active["phase"] == "accept":
        proj_key = str(active.get("project") or "").strip()
        source_repo = (repos or {}).get(proj_key)
        if source_repo is None or not source_repo.is_dir():
            return await _fail_active(exchange, active_path, active, "project_unmapped", call=call, ws=ws, root=root)
        ok, act, fail_code = await asyncio.to_thread(_run_verify, ws, verify, actual, files, source_repo)
        activities.append({"run_id": active["request"], **act})
        if not ok:
            return await _fail_active(exchange, active_path, active, fail_code or "verify_failed", activities, call=call, ws=ws, root=root)
    if active["phase"] in {"develop", "fix"}:
        _atomic_write(_latest_dev_file(root, active["root"]), active["request"])
    msg: dict[str, Any] = {"role": "assistant", "run_id": active["request"], "text": report_line}
    if isinstance(info.get("attachments"), list) and info["attachments"]:
        msg["attachments"] = info["attachments"]
    detail = {"meta": {**_meta(active), "status": "completed"}, "messages": [msg], "activities": activities, "git": {"files_changed": files, "diff_excerpt": excerpt, "diff_truncated": trunc}}
    return await _finish(exchange, active_path, active, "completed", detail, call=call, ws=ws, root=root)


async def _reconcile_quarantine_once(
    exchange: Any,
    call: Any,
    root: Path,
    repo: Path,
    verify: tuple[str, ...],
    *,
    repos: dict[str, Path] | None = None,
    active_identity: tuple[str, str] | None = None,
) -> bool:
    """R11/R12 P1-03：公平轮转的有界隔离对账队列——按 (q_last_attempt_at, mtime, name) 公平轮询，
    每次最多消费 1 条未进入人工核实的隔离记录并更新轮转时间戳，彻底消除队首饥饿！
    一旦原会话迟到出现或被服务端找回，继续按原 workspace/request/session 收集回复、Git 差异与验收结果并完成交付，严禁重调 desk.start()！"""
    q_dir = root / "quarantine"
    if not q_dir.is_dir():
        return False
    candidates: list[tuple[tuple[str, float, str], Path, dict[str, Any]]] = []
    for q_path in q_dir.glob("*.json"):
        try:
            q = _read_active(q_path)
            st_mtime = q_path.stat().st_mtime
        except Exception:  # noqa: BLE001
            continue
        q_ident = (str(q.get("root") or ""), str(q.get("request") or ""))
        if active_identity is not None and q_ident == active_identity:
            continue
        if q.get("manual_verification_required") is True:
            continue
        sort_key = (str(q.get("q_last_attempt_at") or ""), st_mtime, q_path.name)
        candidates.append((sort_key, q_path, q))
    if not candidates:
        return False
    candidates.sort(key=lambda item: item[0])
    _, q_path, q = candidates[0]
    attempt_ts = datetime.now(timezone.utc).isoformat()

    def _rotate_quarantine_on_error(err_text: str) -> None:
        if not q_path.exists():
            return
        try:
            q_cur = _read_active(q_path)
        except Exception:  # noqa: BLE001
            q_cur = dict(q)
        q_att = int(q_cur.get("q_reconcile_attempts") or 0) + 1
        q_cur["q_reconcile_attempts"] = q_att
        q_cur["q_last_attempt_at"] = attempt_ts
        q_cur["inspect_last_error"] = _safe_hint(err_text, root, repo)[:120]
        if q_att >= _MAX_QUARANTINE_RECONCILE_ATTEMPTS:
            q_cur["manual_verification_required"] = True
        _atomic_write(q_path, json.dumps(q_cur, ensure_ascii=False))

    try:
        if "receipt" in q:
            await _finish(exchange, q_path, q, **q["receipt"], call=call, root=root)
            if q_path.exists():
                q_now = _read_active(q_path)
                if str(q_now.get("q_last_attempt_at") or "") < attempt_ts:
                    q_now["q_last_attempt_at"] = attempt_ts
                    _atomic_write(q_path, json.dumps(q_now, ensure_ascii=False))
            return True
        ws = _safe_path(root, "jobs", q["root"], q["request"])
        if q.get("released_by_server") is True and q.get("session"):
            # R13 P1：将正常持续观察计数 (q_observe_polls) 与连续失败计数 (q_reconcile_attempts) 彻底分离！
            # 正常运行的已释放会话每次成功检查清零连续失败并公平轮转，绝不因正常观察 12 次提前中止！
            try:
                info = await desk.inspect_session(call, workspace=ws, session_id=q["session"], phase=q["phase"])
            except Exception as exc:  # noqa: BLE001
                _rotate_quarantine_on_error(str(exc) or exc.__class__.__name__)
                return True
            st_rel = info.get("status")
            q["q_reconcile_attempts"] = 0
            q.pop("inspect_last_error", None)
            if st_rel in {"starting", "running", "awaiting_permission"}:
                obs = int(q.get("q_observe_polls") or 0) + 1
                q["q_observe_polls"] = obs
                q["q_last_attempt_at"] = attempt_ts
                if obs >= _MAX_RELEASED_OBSERVE_POLLS:
                    q["manual_verification_required"] = True
                _atomic_write(q_path, json.dumps(q, ensure_ascii=False))
                return True
            final_status = "completed" if st_rel == "ready" else "failed"
            final_hint = "released_session_completed" if st_rel == "ready" else (str(info.get("hint") or "") or f"session_{st_rel}")
            await _finish(exchange, q_path, q, final_status, {"meta": _meta(q), "hint": final_hint}, call=call, ws=ws, root=root)
            if q_path.exists():
                q_now = _read_active(q_path)
                if str(q_now.get("q_last_attempt_at") or "") < attempt_ts:
                    q_now["q_last_attempt_at"] = attempt_ts
                    _atomic_write(q_path, json.dumps(q_now, ensure_ascii=False))
            return True
        if q.get("session") is None:
            prev_q_att = int(q.get("q_reconcile_attempts") or 0)
            recovered, _done = await _recover_unconfirmed_session(exchange, call, ws, q_path, q, root=root)
            if not q_path.exists():
                return True
            q = _read_active(q_path)
            if not recovered and q.get("session") is None:
                # R14 P1：若本轮 _finish() 已因显式拒收累加过 q_reconcile_attempts，绝不重复双计！
                cur_q_att = int(q.get("q_reconcile_attempts") or 0)
                if cur_q_att == prev_q_att:
                    cur_q_att = prev_q_att + 1
                    q["q_reconcile_attempts"] = cur_q_att
                q["q_last_attempt_at"] = attempt_ts
                if cur_q_att >= _MAX_QUARANTINE_RECONCILE_ATTEMPTS:
                    q["manual_verification_required"] = True
                _atomic_write(q_path, json.dumps(q, ensure_ascii=False))
                return True
        if q.get("session"):
            await _handle_active(exchange, call, root, repo, verify, q_path, q, repos=repos)
            if q_path.exists():
                q_now = _read_active(q_path)
                if str(q_now.get("q_last_attempt_at") or "") < attempt_ts:
                    q_now["q_last_attempt_at"] = attempt_ts
                    _atomic_write(q_path, json.dumps(q_now, ensure_ascii=False))
            return True
    except Exception as exc:  # noqa: BLE001
        _rotate_quarantine_on_error(str(exc) or exc.__class__.__name__)
        return True
    return False


async def run_once(
    *,
    exchange,
    call,
    root: Path,
    repo: Path,
    verify: tuple[str, ...],
    verify_blue,
    repos: dict[str, Path] | None = None,
    available_models: Any = None,
    reconcile_quarantine: bool = True,
) -> bool:
    if not verify or not all(isinstance(v, str) and v for v in verify) or not await verify_blue():
        return False
    active_path = root / "active.json"
    if active_path.exists():
        active = _read_active(active_path)
        act_id = (str(active.get("root") or ""), str(active.get("request") or ""))
        if "receipt" in active:
            res_act = await _finish(exchange, active_path, active, **active["receipt"], call=call, root=root)
        else:
            res_act = await _handle_active(exchange, call, root, repo, verify, active_path, active, repos=repos)
        if reconcile_quarantine:
            await _reconcile_quarantine_once(exchange, call, root, repo, verify, repos=repos, active_identity=act_id)
        return res_act
    claim_body: dict[str, Any] = {"op": "claim"}
    avail_list = list(available_models()) if callable(available_models) else (list(available_models) if isinstance(available_models, (list, tuple, set)) else [])
    if avail_list and not (set(desk.PHASE_MODELS.values()) <= set(avail_list)):
        claim_body["available_models"] = avail_list
    claimed = await exchange(claim_body)
    if not (isinstance(claimed, dict) and claimed.get("ok") is True and isinstance(claimed.get("job"), dict)):
        return await _reconcile_quarantine_once(exchange, call, root, repo, verify, repos=repos)
    job = claimed["job"]
    job_project = str(job.get("project") or "").strip()
    active = {"root": job.get("root"), "request": job.get("request"), "phase": job.get("phase"), "session": None, "base": None, "head": None, "project": job_project}
    if not (_is_uuid(active["root"]) and _is_uuid(active["request"]) and active["phase"] in PHASES):
        return True
    if not job_project:
        return await _fail_active(exchange, active_path, active, "project_missing", call=call, root=root)
    if job.get("model") != desk.PHASE_MODELS[active["phase"]]:
        return await _fail_active(exchange, active_path, active, "model_mismatch", call=call, root=root)
    target_repo = (repos or {}).get(job_project)
    if target_repo is None or not target_repo.is_dir():
        return await _fail_active(exchange, active_path, active, "project_unmapped", call=call, root=root)
    try:
        ws, base_sha, expected_head = await asyncio.to_thread(_prepare_workspace, root, target_repo, job)
        active.update(base=base_sha, head=expected_head)
    except Exception:
        return await _fail_active(exchange, active_path, active, "prepare_failed", call=call, root=root)
    _atomic_write(active_path, json.dumps(active, ensure_ascii=False))
    try:
        session_id = await desk.start(call, workspace=ws, request=job["request"], phase=job["phase"], prompt=job.get("prompt", ""))
        if not isinstance(session_id, str) or not session_id:
            raise ValueError("empty session")
    except Exception as exc:
        pre_err_cls = getattr(desk, "PreStartError", None)
        if isinstance(pre_err_cls, type) and isinstance(exc, pre_err_cls):
            # R10 P0-02：明确在发出 start_session 前失败（零外部启动）-> 立即回报明确启动前失败码并释放 Worker！
            await _fail_active(exchange, active_path, active, getattr(exc, "code", "") or "pre_start_check_failed", call=call, ws=ws, root=root)
            return True
        recovered, _ = await _recover_unconfirmed_session(exchange, call, ws, active_path, active, root=root)
        if recovered and active.get("session"):
            ack_rec = await _report_ack(exchange, active, "running", {"meta": _meta(active), "hint": "recovered_after_start_error"})
            if ack_rec.get("ok") is True and ack_rec.get("release_active") is True:
                active["released_by_server"] = True
                active["q_last_attempt_at"] = datetime.now(timezone.utc).isoformat()
                _quarantine_active(root, active_path, active, "server_released_active_session")
        return True
    active["session"] = session_id
    _atomic_write(active_path, json.dumps(active, ensure_ascii=False))
    return True
