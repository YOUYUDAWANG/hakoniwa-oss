"""上线管线的两件善后：丢了的回报重放、线上版本对账（docs/backend-standard.md 规范 9）。

挂在盯梢那一轮里（hakoniwa watch once，hakoniwa-watch.timer 每 10 分钟），只在线上目录（有 .deployed-revision 的那份代码）跑。

回报重放：OCI 上「采纳上线」回报结果没送到时存在 ~/.agent-autoloop/hands/pending-reports/。2026-11-15 以前重放只在 Mac 下一次派活的
开头做，线上 OCI 这个目录里有一份 11-12 的回执一直没传上去。现在这里每轮重放：在本进程里调 cli.apply_dev_report（和
dev-report 命令同一个函数，不再起一个进程用可能刚被部署弄坏的代码），收下了就删文件；被拒收的移到 rejected/、写明原因，不再每次重试；
别的错（库一时连不上）留着下一轮再试。

版本对账：比较线上的 .deployed-revision、GitHub main（发布仓里 git ls-remote）、发布仓的 main。
用本地对象库判断「线上这个提交在不在」之前，先 git fetch（只拉不推、不 reset）。拉取失败就写明失败，不当成「仓里没有这个提交」。
- 线上版本就是 GitHub main：对得上，记 record_ok。
- 线上版本比 GitHub main 新、发布仓里有这个提交（上线后推 GitHub 没成，发布仓 _pending_github_main 或 main 上留着）：占部署锁，补推（不强推）。
- 线上提交已在 GitHub main 的历史上、main 只是更新：先用只读 `git diff --name-only -z` 核对差异路径；若全部改动都在
  非 OCI 运行路径内（如 `clients/`、`deploy/mac/`、`deploy/wsl/`、`deploy/hands/`、`docs/`、`tests/` 等），不算线上代码落后，
  记 `record_ok`（`detail.non_oci_only = true`）；若包含任何 OCI 运行/部署文件或 diff 失败，仍算 `deploy_drift`，文案是
  「仓库比线上新，还没部署」，带两个短哈希。这一步只读，不占部署锁。
- 补不了的（取不到 GitHub main、拉取失败、发布仓里没有线上那个提交、两边分叉、上次部署回滚也没成、有回报被拒收）：
  记进故障表 deploy_drift（ops_health.record_fail），连着两轮都这样就成了开着的故障，观测台和虹夏能看到。
  仓里没有线上那个提交时只写查到的事实，不给出会把已更新的 main 推回去的命令。
正在部署（部署锁占着）时这一轮不对账：那几十秒里线上和 GitHub main 本来就会差一步。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

import asyncpg

from . import ops_health

log = logging.getLogger("hakoniwa.release_watch")

DRIFT_KEY = "deploy_drift"
APP_DIR = Path(__file__).resolve().parents[1]   # 线上是 ~/services/hakoniwa；.deployed-revision、deploy/release-lock.sh 都在这里
GIT_TIMEOUT = 40

# 不在 OCI 线上目录执行的路径前缀与顶层文件：GitHub main 只比线上多出这些改动时，
# 线上运行中的服务与定时任务代码完全一致，不应把客户端/Mac/WSL/文档改动误报成「线上未部署」。
NON_OCI_PREFIXES: tuple[str, ...] = (
    "clients/",
    "deploy/mac/",
    "deploy/wsl/",
    "deploy/hands/",
    "docs/",
    "tests/",
    "evalbench/",
    "open-source/",
    "reports/",
    "scripts/",
    "frontend/",
    ".cursor/",
)
NON_OCI_FILES: frozenset[str] = frozenset({
    "AGENTS.md",
    "CLAUDE.md",
    ".gitignore",
})


def autoloop_root() -> Path:
    return Path(os.environ.get("AUTOLOOP_ROOT") or (Path.home() / ".agent-autoloop"))


# ---------- 回报重放 ----------

def _reject(path: Path, why: str) -> None:
    rejected = path.parent / "rejected"
    rejected.mkdir(parents=True, exist_ok=True)
    target = rejected / path.name
    shutil.move(str(path), str(target))
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (rejected / f"{path.name}.why.txt").write_text(f"{stamp} 箱庭拒收：{why}\n", encoding="utf-8")
    log.warning("上线回报被拒收，挪到 %s：%s", target, why)


async def replay_pending_reports(
    apply: Callable[[dict], Awaitable[Any]],
    *,
    pending_dir: Path,
    rejections: tuple[type[BaseException], ...],
    limit: int = 20,
) -> dict[str, list]:
    """重放 pending_dir 里存着的回报。apply 收一份回报；它抛 rejections 里的错算拒收，抛别的错算一时送不到。"""
    out: dict[str, list] = {"sent": [], "rejected": [], "kept": []}
    if not pending_dir.is_dir():
        return out
    for f in sorted(pending_dir.glob("*.json"))[:limit]:
        try:
            payload = json.loads(f.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("不是 JSON 对象")
        except (OSError, ValueError) as exc:
            _reject(f, f"读不出来：{exc}")
            out["rejected"].append(f.name)
            continue
        try:
            await apply(payload)
        except rejections as exc:
            _reject(f, str(exc)[:300])
            out["rejected"].append(f.name)
            continue
        except Exception as exc:  # noqa: BLE001 —— 一时送不到：留着下一轮再试
            out["kept"].append({"file": f.name, "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
            continue
        f.unlink(missing_ok=True)
        out["sent"].append(f.name)
    return out


# ---------- 版本对账 ----------

def _git(repo: Path, *args: str, timeout: int = GIT_TIMEOUT) -> subprocess.CompletedProcess:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_SSH_COMMAND": os.environ.get("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")}
    try:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, "", f"git {args[0]} 超过 {timeout} 秒没回应")


def _ok(cp: subprocess.CompletedProcess) -> bool:
    return cp.returncode == 0


def _last_line(cp: subprocess.CompletedProcess) -> str:
    lines = [ln for ln in (cp.stderr or cp.stdout or "").splitlines() if ln.strip()]
    return lines[-1][:200] if lines else f"退出码 {cp.returncode}"


def _lock(app_dir: Path, cmd: str, who: str) -> int:
    script = app_dir / "deploy" / "release-lock.sh"
    if not script.is_file():
        return 2
    env = {**os.environ, "HAKONIWA_RELEASE_LOCK_DIR": str(app_dir / ".release.lock")}
    try:
        return subprocess.run(["bash", str(script), cmd, who, "0"], capture_output=True, text=True, timeout=30, env=env).returncode
    except subprocess.TimeoutExpired:
        return 124


def _remote(release_dir: Path) -> str | None:
    for name in ("github", "origin"):
        if _ok(_git(release_dir, "remote", "get-url", name, timeout=10)):
            return name
    return None


def _fetch_github_readonly(release_dir: Path, remote: str) -> subprocess.CompletedProcess:
    """只拉远端 main 的对象和远程跟踪分支。不 push、不 reset、不改本地分支。"""
    return _git(release_dir, "fetch", "-q", remote, "main")


def _remote_main_sha(release_dir: Path, remote: str, fallback: str) -> str:
    cp = _git(release_dir, "rev-parse", "-q", "--verify", f"refs/remotes/{remote}/main")
    return cp.stdout.strip() if _ok(cp) and cp.stdout.strip() else fallback


def _short(sha: str) -> str:
    return sha.strip()[:7]


def _is_non_oci_path(path: str) -> bool:
    clean = path.strip().lstrip("./")
    return bool(clean) and (clean in NON_OCI_FILES or clean.startswith(NON_OCI_PREFIXES))


def _only_non_oci_changes(release_dir: Path, live_full: str, gh_ref: str) -> bool:
    """判断 live_full..gh_ref 的差异是否全部落在非 OCI 运行路径内。diff 失败时按有 OCI 改动处理（宁报不漏）。"""
    cp = _git(release_dir, "diff", "--name-only", "-z", f"{live_full}..{gh_ref}")
    if not _ok(cp):
        return False
    files = [p for p in cp.stdout.split("\0") if p]
    return all(_is_non_oci_path(p) for p in files)


def _rejected_reports(pending_dir: Path) -> list[str]:
    rejected = pending_dir / "rejected"
    return sorted(p.name for p in rejected.glob("*.json")) if rejected.is_dir() else []


def check_versions(*, app_dir: Path, release_dir: Path, pending_dir: Path) -> dict[str, Any]:
    """对一次账。返回 {"problems": [...], "pushed": 提交号或空, "live", "github_main", "release_main", "skipped"}，不写库。"""
    out: dict[str, Any] = {"problems": [], "pushed": "", "live": "", "github_main": "", "release_main": "", "skipped": ""}
    problems: list[str] = out["problems"]
    if (app_dir / ".release.lock").exists():
        out["skipped"] = "正在部署（部署锁占着），这一轮不对账"
        return out

    incomplete = app_dir / ".deploy-incomplete"
    if incomplete.is_file():
        lines = incomplete.read_text(encoding="utf-8", errors="replace").splitlines()
        when = lines[2] if len(lines) > 2 else ""
        said = lines[3] if len(lines) > 3 else "上次部署没走完"
        problems.append(f"上次部署（{when}）没收拾干净：{said}")
    rejected = _rejected_reports(pending_dir)
    if rejected:
        problems.append(f"有 {len(rejected)} 份上线回报被箱庭拒收，交付卡可能没跟着更新：{pending_dir / 'rejected'}（{'、'.join(rejected[:3])}）")

    live = (app_dir / ".deployed-revision").read_text(encoding="utf-8").strip() if (app_dir / ".deployed-revision").is_file() else ""
    out["live"] = live
    if not live:
        problems.append("对不上账：读不到线上版本（.deployed-revision）")
        return out
    if not (release_dir / ".git").exists():
        problems.append(f"对不上账：找不到发布仓 {release_dir}")
        return out
    remote = _remote(release_dir)
    if remote is None:
        problems.append("对不上账：发布仓里没有 GitHub 的远端")
        return out
    cp = _git(release_dir, "rev-parse", "-q", "--verify", "refs/heads/main")
    out["release_main"] = cp.stdout.strip() if _ok(cp) else ""
    ls = _git(release_dir, "ls-remote", remote, "refs/heads/main")
    gh = ls.stdout.split()[0] if _ok(ls) and ls.stdout.split() else ""
    out["github_main"] = gh
    if not gh:
        problems.append(f"对不上账：取不到 GitHub main（{_last_line(ls)}）")
        return out
    if gh.startswith(live):
        return out   # 对得上

    # 先只读拉取，再拿本地对象库判断线上提交在不在。发布仓停在旧提交时，不拉会把「还没拉到」
    # 说成「仓里没有」，接着建议把短哈希推上 main；主干已经更新时这是非快进，加强制才会推回去。
    fetched = _fetch_github_readonly(release_dir, remote)
    if not _ok(fetched):
        problems.append(f"对不上账：拉取 GitHub 失败（{_last_line(fetched)}），这一轮不能判断线上提交在不在")
        return out
    gh_ref = f"refs/remotes/{remote}/main"
    gh_full = _remote_main_sha(release_dir, remote, gh)
    if gh_full:
        out["github_main"] = gh_full
    found = _git(release_dir, "rev-parse", "-q", "--verify", f"{live}^{{commit}}")
    live_full = found.stdout.strip() if _ok(found) else ""
    if not live_full:
        problems.append(f"线上是 {live}，GitHub main 是 {_short(gh_full)}；发布仓里没有 {live} 这个提交，补推不了")
        return out

    # 只读就能下的结论不占部署锁。发布仓落后时，线上提交往往已经在刚拉下来的 main 历史上。
    if gh_full == live_full:
        return out
    if _ok(_git(release_dir, "merge-base", "--is-ancestor", live_full, gh_ref)):
        if _only_non_oci_changes(release_dir, live_full, gh_ref):
            out["non_oci_only"] = True
            return out
        problems.append(f"仓库比线上新，还没部署：GitHub main {_short(gh_full)}，线上 {_short(live)}")
        return out

    # 要动 GitHub main：占部署锁（等不到就下一轮），占着锁再看一眼
    who = f"reconcile@{socket.gethostname().split('.')[0]}:{os.getpid()}"
    if _lock(app_dir, "acquire", who) != 0:
        out["skipped"] = "部署锁被占着，这一轮不补推"
        problems.clear()
        return out
    try:
        fetched = _fetch_github_readonly(release_dir, remote)
        if not _ok(fetched):
            problems.append(f"对不上账：拉不到 GitHub main（{_last_line(fetched)}）")
            return out
        gh_full = _remote_main_sha(release_dir, remote, gh_full)
        if gh_full:
            out["github_main"] = gh_full
        if gh_full == live_full:
            return out
        if _ok(_git(release_dir, "merge-base", "--is-ancestor", live_full, gh_ref)):
            if _only_non_oci_changes(release_dir, live_full, gh_ref):
                out["non_oci_only"] = True
                return out
            problems.append(f"仓库比线上新，还没部署：GitHub main {_short(gh_full)}，线上 {_short(live)}")
            return out
        if not _ok(_git(release_dir, "merge-base", "--is-ancestor", gh_ref, live_full)):
            problems.append(f"线上（{live}）和 GitHub main（{_short(gh_full)}）分叉了，补推不了，要人看")
            return out
        pushed = _git(release_dir, "push", "-q", remote, f"{live_full}:refs/heads/main")
        if not _ok(pushed):
            problems.append(f"线上 {live} 还没到 GitHub main 上，补推没成：{_last_line(pushed)}")
            return out
        out["pushed"] = live_full
        out["github_main"] = live_full
        pend = _git(release_dir, "rev-parse", "-q", "--verify", "refs/heads/_pending_github_main")
        if _ok(pend) and _ok(_git(release_dir, "merge-base", "--is-ancestor", pend.stdout.strip(), live_full)):
            _git(release_dir, "branch", "-D", "_pending_github_main")
        log.warning("补推：线上 %s 推到了 GitHub main", live_full)
        return out
    finally:
        _lock(app_dir, "release", who)


async def reconcile(conn: asyncpg.Connection, *, app_dir: Path, release_dir: Path, pending_dir: Path) -> dict[str, Any]:
    """对一次账并记进故障表 deploy_drift。正在部署时跳过、不记。"""
    out = check_versions(app_dir=app_dir, release_dir=release_dir, pending_dir=pending_dir)
    if out["skipped"]:
        return out
    detail = {k: out[k] for k in ("live", "github_main", "release_main", "pushed") if out[k]}
    if out.get("non_oci_only"):
        detail["non_oci_only"] = True
    if out["problems"]:
        await ops_health.record_fail(conn, DRIFT_KEY, "；".join(out["problems"]), detail=detail)
    else:
        await ops_health.record_ok(conn, DRIFT_KEY, detail=detail)
    return out


async def reconcile_deliverables_by_ancestry(
    conn: asyncpg.Connection,
    apply: Callable[[dict], Awaitable[Any]],
    *,
    release_dir: Path,
    live: str,
    github_main: str,
) -> list[int]:
    """以 Git 祖先拓扑为单一事实源（git merge-base --is-ancestor）：
    若某笔卡在 merging/failed/conflict_blocked/revising/queued_mac 的箱庭交付，其 head_sha 已经同时是
    线上 .deployed-revision 与 GitHub main 的祖先（且后续未被 revert），直接幂等收敛为 deployed，消除回调丢失漂移。"""
    if not live or not github_main or not (release_dir / ".git").exists():
        return []
    live_cp = _git(release_dir, "rev-parse", "-q", "--verify", f"{live}^{{commit}}")
    if not _ok(live_cp):
        return []
    live_full = live_cp.stdout.strip()
    if github_main.startswith(live) or live_full.startswith(github_main):
        gh_full = live_full
    else:
        gh_cp = _git(release_dir, "rev-parse", "-q", "--verify", f"{github_main}^{{commit}}")
        if not _ok(gh_cp):
            return []
        gh_full = gh_cp.stdout.strip()

    rows = await conn.fetch(
        """SELECT id, event_id, head_sha FROM dev_deliverables
           WHERE project = '箱庭'
             AND state IN ('merging', 'failed', 'conflict_blocked', 'queued_mac', 'revising')
             AND head_sha <> ''
           ORDER BY id ASC LIMIT 25"""
    )
    converged: list[int] = []
    for r in rows:
        h_raw = str(r["head_sha"] or "").strip()
        h_cp = _git(release_dir, "rev-parse", "-q", "--verify", f"{h_raw}^{{commit}}")
        if not _ok(h_cp):
            continue
        head_full = h_cp.stdout.strip()
        if not _ok(_git(release_dir, "merge-base", "--is-ancestor", head_full, live_full)):
            continue
        if gh_full != live_full and not _ok(_git(release_dir, "merge-base", "--is-ancestor", head_full, gh_full)):
            continue
        m_cp = _git(release_dir, "log", "--ancestry-path", "--merges", "--reverse", "--format=%H", f"{head_full}..{live_full}")
        dep_sha = (m_cp.stdout.splitlines()[0].strip() if _ok(m_cp) and m_cp.stdout.strip() else head_full)
        # 若该合并提交已被后续提交正向 revert，绝不误标回 deployed
        rev_cp = _git(release_dir, "log", "--grep", f"This reverts commit {dep_sha[:12]}", "-n", "1", f"{dep_sha}..{live_full}")
        if _ok(rev_cp) and rev_cp.stdout.strip():
            continue
        try:
            await apply({
                "kind": "release_result",
                "deliverable_id": int(r["id"]),
                "event_id": str(r["event_id"] or ""),
                "outcome": "deployed",
                "deployed_sha": dep_sha,
                "detail": "reconciled via git merge-base --is-ancestor against live & github/main",
            })
            converged.append(int(r["id"]))
        except Exception as exc:  # noqa: BLE001
            log.warning("git 祖先收敛交付单 #%s 未成功：%s", r["id"], exc)
    return converged


async def run_once(conn: asyncpg.Connection, apply: Callable[[dict], Awaitable[Any]],
                   rejections: tuple[type[BaseException], ...], *, app_dir: Path = APP_DIR) -> dict[str, Any]:
    """watch 那一轮里调：先重放回报，再对账，再按 Git 祖先真相收敛卡住的交付单。不在线上目录就什么都不做。"""
    if not (app_dir / ".deployed-revision").is_file():
        return {"skipped": "这里不是线上目录"}
    root = autoloop_root()
    pending = root / "hands" / "pending-reports"
    rel_dir = root / "release" / "hakoniwa"
    out: dict[str, Any] = {"replay": await replay_pending_reports(apply, pending_dir=pending, rejections=rejections)}
    rec = await reconcile(conn, app_dir=app_dir, release_dir=rel_dir, pending_dir=pending)
    out["reconcile"] = rec
    if conn is not None and not rec.get("skipped") and rec.get("live") and rec.get("github_main"):
        out["ancestry_converged"] = await reconcile_deliverables_by_ancestry(
            conn, apply, release_dir=rel_dir, live=str(rec["live"]), github_main=str(rec["github_main"]),
        )
    return out
