"""能力表：助手能调动的每一只「手」（各台机器上的 agent、算力、设备），以及它们交回来的报告。

2026-11-08 用户定的方向：助手是所有资源的统一入口，现在的和以后新加的都算，她可以主动去用，只有敏感的事要用户批准。
- 新资源接进来只要在 hands 表登记一行（再在中台里接上对应的接单方式），不用改助手的代码。
- 每种方式（mode）的敏感等级由这里的表决定、由程序卡：auto 可以直接派（每天有上限），ask 只能建议等用户采纳。
- 手做完把报告交回来（hand-report 命令），挂在那件派活上：
  - 若派活带有确定性验收契约 `verify_spec`（ACT-304），先跑白名单确定性探针，全部通过则在单事务内置 `status='done'`、
    `exec->>'verified_by'='program'` 并留存 `row_history`；任一未过则不伪装成功，置 `needs_review` 交回复核。
  - 若无 `verify_spec`，状态变成 `needs_review` 等核验。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import sys
from collections.abc import Awaitable, Callable, Sequence
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import asyncpg
import httpx

from . import clock, compute_outputs
from .domains import _snapshot
from .seal import Sealer

LEVELS = ("auto", "ask")
READONLY_MODES = frozenset({"check", "research", "review", "answer"})
async def set_dispatch_exec_state(
    conn: asyncpg.Connection,
    item_id: int,
    *,
    state: str | None = None,
    exec_patch: dict[str, Any] | None = None,
    drop_keys: tuple[str, ...] = (),
    only_if_unverified: bool = False,
    only_if_stalled_failure: bool = False,
    **_extra: Any,
) -> bool:
    """更新 butler_items.exec JSONB 状态字段。"""
    row = await conn.fetchrow("SELECT exec FROM butler_items WHERE id=$1", int(item_id))
    if row is None:
        return False
    raw = row["exec"]
    cur = json.loads(raw) if isinstance(raw, str) else (dict(raw) if isinstance(raw, dict) else {})
    if only_if_unverified and cur.get("verified_by"):
        return False
    if only_if_stalled_failure:
        if not cur.get("run_failure"):
            return False
        cur.pop("run_failure", None)
    for k in drop_keys:
        cur.pop(k, None)
    if state is not None:
        cur["state"] = state
    if exec_patch:
        cur.update(exec_patch)
    await conn.execute("UPDATE butler_items SET exec=$2::jsonb WHERE id=$1", int(item_id), cur)
    return True


ISOLATED_DEV_MODES = frozenset({"worktree_dev", "worktree_revise"})
TROUBLESHOOT_MODES = frozenset({"troubleshoot"})
AUTO_ALLOWED_MODES = READONLY_MODES | ISOLATED_DEV_MODES | TROUBLESHOOT_MODES
MUTATING_MODES = frozenset({"edit", "deploy", "mutate", "publish", "compute", "operate"})

# 已统一收口进 t3-agent_host_15 的旧 CLI 手兼容映射：保留旧 ID 原有模式边界，仅将合法历史调用透明路由至 t3-agent_host_15
LEGACY_HAND_ALIASES: dict[str, frozenset[str] | None] = {
    "t3": None,
    "codex": frozenset({"worktree_dev", "worktree_revise"}),
    "grok-build": frozenset({"research", "review"}),
    "agy": frozenset({"answer", "review"}),
    "cursor-cloud_server": frozenset({"check", "edit"}),
}
DIRECT_PER_DAY = None      # 用户取消派活日上限；None 在 API 中表示不限，计数仍保留
WORKTREE_DEV_PER_DAY = None
REPORT_MAX = 60_000         # 一份报告最多存多少字

REPO_ROOT = Path(__file__).resolve().parent.parent
PROGRAM_ACTOR = "program-verify"


def _modes(raw: Any) -> list[dict[str, str]]:
    data = json.loads(raw) if isinstance(raw, str) else (raw or [])
    out = []
    for m in data if isinstance(data, list) else []:
        if isinstance(m, dict) and m.get("mode") and m.get("hub"):
            mode_name = str(m["mode"]).strip()
            raw_level = m.get("level")
            # 第三道闸：任何直接写主工作区/部署/算力/端侧操作方式一律强制为 ask；仅只读方式与隔离副本开发允许 auto
            if mode_name in MUTATING_MODES or raw_level not in LEVELS:
                level = "ask"
            elif raw_level == "auto" and mode_name not in AUTO_ALLOWED_MODES:
                level = "ask"
            else:
                level = str(raw_level)
            out.append({"mode": mode_name, "hub": str(m["hub"]).strip(), "desc": str(m.get("desc") or ""), "level": level})
    return out


def validate_hand_modes(raw_modes: Any) -> tuple[bool, list[str]]:
    """校验一只手的 modes 是否非空且符合第三道闸分级规范（不静默吞错，检查原始定义）。"""
    data = json.loads(raw_modes) if isinstance(raw_modes, str) else (raw_modes or [])
    if not isinstance(data, list) or not data:
        return False, ["modes 为空"]
    errors: list[str] = []
    seen: set[str] = set()
    for idx, m in enumerate(data):
        if not isinstance(m, dict) or not m.get("mode") or not m.get("hub"):
            errors.append(f"modes[{idx}] 缺少 mode 或 hub")
            continue
        mode_name = str(m["mode"]).strip()
        level = m.get("level")
        if mode_name in seen:
            errors.append(f"mode '{mode_name}' 重复定义")
        seen.add(mode_name)
        if level not in LEVELS:
            errors.append(f"mode '{mode_name}' 的 level 必须是 auto 或 ask")
        elif level == "auto" and mode_name not in AUTO_ALLOWED_MODES:
            errors.append(f"mode '{mode_name}' 非只读或隔离副本方式，严禁设为 auto")
        elif mode_name in MUTATING_MODES and level != "ask":
            errors.append(f"mode '{mode_name}' 属于变更/部署/算力/操作方式，必须设为 ask")
    return not errors, errors


def _row(r: asyncpg.Record) -> dict[str, Any]:
    return {"id": r["id"], "name": r["name"], "kind": r["kind"], "host": r["host"], "good_at": r["good_at"], "modes": _modes(r["modes"]),
            "quota": r["quota"], "enabled": r["enabled"], "note": r["note"]}


async def all_hands(conn: asyncpg.Connection) -> list[dict[str, Any]]:
    return [_row(r) for r in await conn.fetch("SELECT * FROM hands ORDER BY enabled DESC, kind, id")]


async def mode_of(conn: asyncpg.Connection, hand_id: str, mode: str) -> tuple[dict[str, Any] | None, dict[str, str] | None, str]:
    """这只手的这种方式。已收口进 t3-agent_host_15 的旧 CLI 手按原模式边界透明转发至 t3-agent_host_15；找不到或没接好就返回原因。"""
    hid = (hand_id or "").strip()
    if hid == "t3":
        hid = "t3-agent_host_15"
    r = await conn.fetchrow("SELECT * FROM hands WHERE id=$1", hid)
    if r is None:
        return None, None, f"能力表里没有「{hand_id}」，先用 hands 看有哪些手"
    h = _row(r)
    allowed_legacy = LEGACY_HAND_ALIASES.get(hid)
    if not h["enabled"] and hid in LEGACY_HAND_ALIASES and hid != "t3":
        # 先按旧手自身支持的模式校验（例如 codex 不接 review、grok-build 不接 deploy），合法的透明转交 t3-agent_host_15
        if allowed_legacy is not None and mode not in allowed_legacy:
            legacy_m = next((x for x in h["modes"] if x["mode"] == mode), None)
            if legacy_m is None:
                return h, None, f"「{h['name']}」没有「{mode}」这种方式，有的是：{'、'.join(x['mode'] for x in h['modes']) or '（没有）'}"
        t3_row = await conn.fetchrow("SELECT * FROM hands WHERE id='t3-agent_host_15'")
        if t3_row is not None and t3_row["enabled"]:
            h = _row(t3_row)
    if not h["enabled"]:
        return h, None, f"「{h['name']}」还没接好，不能派：{h['note'] or '没写原因'}"
    m = next((x for x in h["modes"] if x["mode"] == mode), None)
    if m is None:
        return h, None, f"「{h['name']}」没有「{mode}」这种方式，有的是：{'、'.join(x['mode'] for x in h['modes']) or '（没有）'}"
    return h, m, ""


async def direct_today(conn: asyncpg.Connection) -> int:
    """今天（东京）助手已经直接派了几件普通活（隔离副本开发 worktree_dev/worktree_revise 单独计数）。"""
    return int(await conn.fetchval(
        """SELECT count(*) FROM butler_items WHERE mode='done' AND exec ? 'hand'
             AND coalesce(exec->>'mode', '') NOT IN ('worktree_dev', 'worktree_revise')
             AND (created_at AT TIME ZONE 'Asia/Tokyo')::date = (now() AT TIME ZONE 'Asia/Tokyo')::date"""))


async def worktree_dev_today(conn: asyncpg.Connection) -> int:
    """今天（东京）助手已经直接派了几件独立副本写代码活。"""
    return int(await conn.fetchval(
        """SELECT count(*) FROM butler_items WHERE mode='done' AND exec ? 'hand'
             AND coalesce(exec->>'mode', '') IN ('worktree_dev', 'worktree_revise')
             AND (created_at AT TIME ZONE 'Asia/Tokyo')::date = (now() AT TIME ZONE 'Asia/Tokyo')::date"""))


# ---------- ACT-304：verify_spec 确定性程序自动验收引擎 ----------

PROBE_TYPES = ("sql_scalar", "http_check", "file_sha256", "pytest")
SQL_OPS = ("eq", "ne", "gt", "gte", "lt", "lte", "in", "not_null")
LOCAL_HTTP_HOSTS = ("127.0.0.1", "localhost", "::1")


def default_http_hosts() -> tuple[str, ...]:
    """http_check 默认能访问的主机：本机，加上这个实例自己的域名和它的子域名（从 rp_id 推出：a.example.org → example.org）。"""
    from .config import get_settings
    rp = (get_settings().rp_id or "").strip().lower().rstrip(".")
    labels = rp.split(".")
    if rp in LOCAL_HTTP_HOSTS or len(labels) < 2:
        return LOCAL_HTTP_HOSTS
    parent = ".".join(labels[1:]) if len(labels) >= 3 else rp
    return (*LOCAL_HTTP_HOSTS, parent, f"*.{parent}")
_FORBIDDEN_SQL_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|GRANT|REVOKE|COPY|CALL|DO|EXECUTE|PERFORM|SET|LOCK|VACUUM|"
    r"COMMENT|PG_SLEEP|LO_IMPORT|LO_EXPORT|PG_READ_FILE|PG_READ_BINARY_FILE|PG_LS_DIR|PG_STAT_FILE|DBLINK)\b",
    re.IGNORECASE,
)
_PYTEST_TARGET_RE = re.compile(r"^tests/[A-Za-z0-9_./-]+(?:\.py)?(?:::[A-Za-z0-9_\[\]-]+)?$")
_STATUS_KEY_RE = re.compile(r"^hands\.status\.[a-z0-9_.-]{1,60}$")
_SENSITIVE_PATH_RE = re.compile(
    r"(?:^|/)(?:\.env(?:\..+)?|.*\.env|master\.key|.*\.(?:key|pem|p12|pfx)|.*(?:token|secret|credential)s?.*|"
    r"\.ssh|\.cloudflared|\.private-keys|id_(?:rsa|ed25519|ecdsa))(?:$|/)",
    re.IGNORECASE,
)
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class VerifySpecError(ValueError):
    """verify_spec 定义不合法或违反安全白名单。"""


def _default_allowed_roots(repo_root: Path | None = None) -> list[Path]:
    root = (repo_root or REPO_ROOT).resolve()
    candidates = [
        root,
        Path("~/services/hakoniwa").expanduser(),
        Path("~/.local/bin").expanduser(),
        Path("~/.agent-autoloop/hands").expanduser(),
        Path("/tmp/hakoniwa-verify"),
    ]
    out: list[Path] = []
    for p in candidates:
        try:
            out.append(p.resolve())
        except OSError:
            continue
    return out


def _host_allowed(host: str, allowed_hosts: Sequence[str]) -> bool:
    h = (host or "").strip().lower().rstrip(".")
    if not h or h.startswith("169.254."):
        return False
    for pat in allowed_hosts:
        p = pat.strip().lower().rstrip(".")
        if not p:
            continue
        if p.startswith("*."):
            suffix = p[2:]
            if h == suffix or h.endswith("." + suffix):
                return True
        elif h == p:
            return True
    return False


def _path_allowed(raw_path: str, allowed_roots: Sequence[Path]) -> Path:
    if not raw_path or "\x00" in raw_path:
        raise VerifySpecError("file_sha256 路径不能为空")
    expanded = Path(raw_path).expanduser()
    # 先对原始与解析后路径双重拦截敏感文件/目录
    for candidate_str in (str(expanded).replace("\\", "/"), str(expanded.resolve()).replace("\\", "/")):
        if _SENSITIVE_PATH_RE.search(candidate_str):
            raise VerifySpecError(f"file_sha256 严禁访问敏感或越界路径：{raw_path}")
    resolved = expanded.resolve()
    roots = [r.resolve() for r in allowed_roots]
    if not any(resolved == root or resolved.is_relative_to(root) for root in roots):
        raise VerifySpecError(f"file_sha256 路径不在受控白名单目录内：{raw_path}")
    return resolved


def validate_verify_spec(
    raw: Any,
    *,
    repo_root: Path | None = None,
    allowed_roots: Sequence[Path] | None = None,
    allowed_hosts: Sequence[str] | None = None,
) -> dict[str, Any]:
    """严格校验并规范化 verify_spec，只接受 4 类无注入白名单断言。"""
    if isinstance(raw, list):
        raw_obj: dict[str, Any] = {"checks": raw}
    elif isinstance(raw, dict):
        raw_obj = dict(raw)
    else:
        raise VerifySpecError("verify_spec 必须是断言列表或包含 checks 的对象")

    raw_checks = raw_obj.get("checks")
    if not isinstance(raw_checks, list) or not (1 <= len(raw_checks) <= 10):
        raise VerifySpecError("verify_spec.checks 必须包含 1..10 条断言")

    root = (repo_root or REPO_ROOT).resolve()
    roots = list(allowed_roots) if allowed_roots is not None else _default_allowed_roots(root)
    hosts = list(allowed_hosts) if allowed_hosts is not None else list(default_http_hosts())

    checks: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_checks, 1):
        if not isinstance(item, dict):
            raise VerifySpecError(f"checks[{idx}] 必须是对象")
        ptype = str(item.get("type") or "").strip()
        if ptype not in PROBE_TYPES:
            raise VerifySpecError(f"checks[{idx}] 类型不支持：{ptype!r}（仅允许 {', '.join(PROBE_TYPES)}）")
        if any(k in item for k in ("shell", "cmd", "command", "bash", "sh")):
            raise VerifySpecError(f"checks[{idx}] 严禁传入任意命令或 shell 参数")
        name = str(item.get("name") or f"{ptype}#{idx}").strip()[:120]

        if ptype == "sql_scalar":
            sql = str(item.get("sql") or "").strip()
            if not sql or ";" in sql or "--" in sql or "/*" in sql or "*/" in sql:
                raise VerifySpecError(f"checks[{idx}] sql_scalar 只允许单条无注释 SELECT 语句（严禁分号拼接）")
            if not re.match(r"^SELECT\b", sql, re.IGNORECASE) or _FORBIDDEN_SQL_RE.search(sql):
                raise VerifySpecError(f"checks[{idx}] sql_scalar 仅允许只读 SELECT 查询")
            op = str(item.get("op") or "eq").strip()
            if op not in SQL_OPS:
                raise VerifySpecError(f"checks[{idx}] sql_scalar op 必须是 {', '.join(SQL_OPS)}")
            if op != "not_null" and "expected" not in item:
                raise VerifySpecError(f"checks[{idx}] sql_scalar 缺少 expected")
            params = item.get("params") or []
            if not isinstance(params, list) or len(params) > 10 or any(isinstance(x, (dict, list)) for x in params):
                raise VerifySpecError(f"checks[{idx}] sql_scalar params 必须是最多 10 个标量参数")
            checks.append({"type": ptype, "name": name, "sql": sql, "op": op, "expected": item.get("expected"), "params": list(params)})

        elif ptype == "http_check":
            url = str(item.get("url") or "").strip()
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
                raise VerifySpecError(f"checks[{idx}] http_check URL 不合法")
            if not _host_allowed(parts.hostname, hosts):
                raise VerifySpecError(f"checks[{idx}] http_check 目标域名不在白名单内：{parts.hostname}")
            method = str(item.get("method") or "GET").upper()
            if method not in ("GET", "HEAD"):
                raise VerifySpecError(f"checks[{idx}] http_check 仅允许 GET 或 HEAD")
            raw_status = item.get("expect_status", item.get("status", 200))
            statuses = [int(raw_status)] if isinstance(raw_status, int) else [int(s) for s in raw_status] if isinstance(raw_status, list) and raw_status else []
            if not statuses or any(s < 100 or s > 599 for s in statuses):
                raise VerifySpecError(f"checks[{idx}] http_check 状态码断言不合法")
            json_expect = item.get("json_expect") or {}
            if not isinstance(json_expect, dict) or len(json_expect) > 20:
                raise VerifySpecError(f"checks[{idx}] http_check json_expect 必须是键值字典")
            body_contains = item.get("body_contains")
            if body_contains is not None and not isinstance(body_contains, (str, list)):
                raise VerifySpecError(f"checks[{idx}] http_check body_contains 必须是字符串或字符串列表")
            timeout = min(max(float(item.get("timeout") or 8.0), 0.5), 20.0)
            checks.append({"type": ptype, "name": name, "url": url, "method": method, "expect_status": statuses,
                           "json_expect": dict(json_expect), "body_contains": body_contains, "timeout": timeout})

        elif ptype == "file_sha256":
            resolved = _path_allowed(str(item.get("path") or "").strip(), roots)
            exists = bool(item.get("exists", True))
            sha256 = str(item.get("sha256") or "").strip().lower()
            if sha256 and not _SHA256_RE.fullmatch(sha256):
                raise VerifySpecError(f"checks[{idx}] file_sha256 的 sha256 必须是 64 位十六进制")
            non_empty = bool(item.get("non_empty", False))
            if exists and not sha256:
                raise VerifySpecError("文件交付须指定约定内容的 sha256，仅存在不能办结")
            checks.append({"type": ptype, "name": name, "path": str(resolved), "exists": exists, "sha256": sha256, "non_empty": non_empty})

        elif ptype == "pytest":
            raw_targets = item.get("targets") if "targets" in item else ([item["target"]] if "target" in item else None)
            if not isinstance(raw_targets, list) or not (1 <= len(raw_targets) <= 8):
                raise VerifySpecError(f"checks[{idx}] pytest 必须指定 1..8 个 tests/ 下的目标")
            tests_root = (root / "tests").resolve()
            clean_targets: list[str] = []
            for t in raw_targets:
                ts = str(t or "").strip()
                if not _PYTEST_TARGET_RE.fullmatch(ts) or ".." in ts.split("/"):
                    raise VerifySpecError(f"checks[{idx}] pytest 目标仅允许 tests/ 下相对路径：{ts!r}")
                file_part = ts.split("::", 1)[0]
                resolved_target = (root / file_part).resolve()
                if not (resolved_target == tests_root or resolved_target.is_relative_to(tests_root)):
                    raise VerifySpecError(f"checks[{idx}] pytest 目标越出 tests/ 目录：{ts!r}")
                clean_targets.append(ts)
            timeout = min(max(float(item.get("timeout") or 45.0), 1.0), 120.0)
            checks.append({"type": ptype, "name": name, "targets": clean_targets, "timeout": timeout})

    out: dict[str, Any] = {"checks": checks}
    if raw_obj.get("summary"):
        out["summary"] = str(raw_obj["summary"]).strip()[:80]
    if raw_obj.get("status_kv") is not None:
        skv = raw_obj["status_kv"]
        if not isinstance(skv, dict) or not _STATUS_KEY_RE.fullmatch(str(skv.get("key") or "")) or "value" not in skv:
            raise VerifySpecError("status_kv 必须为 {'key': 'hands.status.<name>', 'value': '...'}")
        out["status_kv"] = {"key": str(skv["key"]), "value": str(skv["value"])[:500]}
    if raw_obj.get("nenrin") is not None:
        nr = raw_obj["nenrin"]
        if not isinstance(nr, dict) or not str(nr.get("project") or "").strip() or not str(nr.get("text") or "").strip():
            raise VerifySpecError("nenrin 配置必须包含非空 project 与 text")
        nen_cfg: dict[str, Any] = {
            "project": str(nr["project"]).strip()[:80],
            "text": str(nr["text"]).strip()[:550],
        }
        if nr.get("evidence_date"):
            nen_cfg["evidence_date"] = str(nr["evidence_date"]).strip()[:10]
        if nr.get("supersedes") is not None:
            nen_cfg["supersedes"] = int(nr["supersedes"])
            nen_cfg["expected_version"] = int(nr.get("expected_version") or 1)
        out["nenrin"] = nen_cfg
    return out


def extract_verify_spec(action: dict[str, Any] | None, exec_: dict[str, Any] | None) -> Any | None:
    """支持在 butler_items.exec['verify_spec'] 或 action['verify_spec'] 上声明验收契约。"""
    if isinstance(exec_, dict) and exec_.get("verify_spec") is not None:
        return exec_["verify_spec"]
    if isinstance(action, dict) and action.get("verify_spec") is not None:
        return action["verify_spec"]
    return None


def _coerce_num(v: Any) -> Decimal | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, Decimal):
        return v
    if isinstance(v, (int, float)):
        return Decimal(str(v))
    if isinstance(v, str):
        try:
            d = Decimal(v.strip())
            return d if d.is_finite() else None
        except InvalidOperation:
            return None
    return None


def _compare_scalar(actual: Any, op: str, expected: Any) -> bool:
    if op == "not_null":
        return actual is not None
    if op == "in":
        if not isinstance(expected, list):
            return False
        return any(_compare_scalar(actual, "eq", x) for x in expected)
    da, de = _coerce_num(actual), _coerce_num(expected)
    if da is not None and de is not None:
        if op == "eq":
            return da == de
        if op == "ne":
            return da != de
        if op == "gt":
            return da > de
        if op == "gte":
            return da >= de
        if op == "lt":
            return da < de
        if op == "lte":
            return da <= de
    if op == "eq":
        return actual == expected or str(actual) == str(expected)
    if op == "ne":
        return actual != expected and str(actual) != str(expected)
    try:
        if op == "gt":
            return actual > expected
        if op == "gte":
            return actual >= expected
        if op == "lt":
            return actual < expected
        if op == "lte":
            return actual <= expected
    except TypeError:
        return False
    return False


def _dot_lookup(data: Any, path: str) -> tuple[bool, Any]:
    cur = data
    for seg in path.split("."):
        if isinstance(cur, dict) and seg in cur:
            cur = cur[seg]
        elif isinstance(cur, list) and seg.isdigit() and int(seg) < len(cur):
            cur = cur[int(seg)]
        else:
            return False, None
    return True, cur


def _hash_file_bounded(path: Path, max_bytes: int = 64 * 1024 * 1024) -> str:
    h = hashlib.sha256()
    read_total = 0
    with path.open("rb") as f:
        while chunk := f.read(65536):
            read_total += len(chunk)
            if read_total > max_bytes:
                raise ValueError(f"文件超过 {max_bytes // (1024 * 1024)}MB 校验上限")
            h.update(chunk)
    return h.hexdigest()


async def _run_single_external_probe(
    chk: dict[str, Any],
    *,
    repo_root: Path,
    http_transport: httpx.AsyncBaseTransport | None = None,
    python_exe: str | None = None,
) -> dict[str, Any]:
    ptype, name = chk["type"], chk["name"]
    if ptype == "http_check":
        try:
            async with httpx.AsyncClient(timeout=chk["timeout"], transport=http_transport, follow_redirects=False) as client:
                resp = await client.request(chk["method"], chk["url"])
        except httpx.HTTPError as exc:
            return {"name": name, "type": ptype, "ok": False, "detail": f"HTTP 请求失败：{type(exc).__name__}"}
        if resp.status_code not in chk["expect_status"]:
            return {"name": name, "type": ptype, "ok": False, "detail": f"状态码 {resp.status_code} 不在预期 {chk['expect_status']}"}
        if chk["json_expect"]:
            try:
                payload = resp.json()
            except ValueError:
                return {"name": name, "type": ptype, "ok": False, "detail": "响应不是合法 JSON"}
            for k, want in chk["json_expect"].items():
                found, got = _dot_lookup(payload, k)
                if not found or not _compare_scalar(got, "eq", want):
                    return {"name": name, "type": ptype, "ok": False, "detail": f"JSON 字段 {k}={got!r} != {want!r}"}
        if chk.get("body_contains") is not None:
            needles = [chk["body_contains"]] if isinstance(chk["body_contains"], str) else list(chk["body_contains"])
            body_txt = resp.text
            missing = [s for s in needles if str(s) not in body_txt]
            if missing:
                return {"name": name, "type": ptype, "ok": False, "detail": f"响应体缺少预期片段：{missing[0][:60]}"}
        return {"name": name, "type": ptype, "ok": True, "detail": f"HTTP {resp.status_code} 通过"}

    if ptype == "file_sha256":
        target = Path(chk["path"])
        exists = target.is_file()
        if exists != chk["exists"]:
            return {"name": name, "type": ptype, "ok": False, "detail": f"文件存在性={exists}，预期={chk['exists']}"}
        if not exists:
            return {"name": name, "type": ptype, "ok": True, "detail": "文件确认不存在"}
        try:
            size = target.stat().st_size
            if chk["non_empty"] and size <= 0:
                return {"name": name, "type": ptype, "ok": False, "detail": "文件为空（0 字节）"}
            if chk["sha256"]:
                digest = _hash_file_bounded(target)
                if digest != chk["sha256"]:
                    return {"name": name, "type": ptype, "ok": False, "detail": f"SHA256 不匹配：{digest[:12]}… != {chk['sha256'][:12]}…"}
                return {"name": name, "type": ptype, "ok": True, "detail": f"SHA256 {digest[:12]}… 匹配（{size}B）"}
            return {"name": name, "type": ptype, "ok": True, "detail": f"文件存在（{size}B）"}
        except (OSError, ValueError) as exc:
            return {"name": name, "type": ptype, "ok": False, "detail": f"读取文件失败：{exc}"}

    if ptype == "pytest":
        py = python_exe or sys.executable
        for t in chk["targets"]:
            fpart = t.split("::", 1)[0]
            if not (repo_root / fpart).exists():
                return {"name": name, "type": ptype, "ok": False, "detail": f"测试路径不存在：{fpart}"}
        argv = [py, "-m", "pytest", *chk["targets"], "-q", "--tb=short"]
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(repo_root),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=chk["timeout"])
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return {"name": name, "type": ptype, "ok": False, "detail": f"pytest 超时（>{chk['timeout']:.0f}s）"}
        out_lines = [ln.strip() for ln in (out or b"").decode("utf-8", "replace").splitlines() if ln.strip()]
        err_lines = [ln.strip() for ln in (err or b"").decode("utf-8", "replace").splitlines() if ln.strip()]
        summary_line = next(
            (ln for ln in reversed(out_lines) if re.search(r"\b\d+\s+(?:passed|failed|skipped|error|xfailed|xpassed)\b", ln, re.IGNORECASE)),
            (out_lines[-1] if out_lines else (err_lines[-1] if err_lines else f"rc={proc.returncode}")),
        )[:160]
        if proc.returncode != 0:
            return {"name": name, "type": ptype, "ok": False, "detail": f"pytest 退出码 {proc.returncode}：{summary_line}"}
        m_skip = re.search(r"\b(\d+)\s+skipped\b", summary_line, re.IGNORECASE)
        if m_skip and int(m_skip.group(1)) > 0:
            return {"name": name, "type": ptype, "ok": False, "detail": f"pytest 含 {m_skip.group(1)} 项跳过，不符合零跳过验收要求（{summary_line}）"}
        return {"name": name, "type": ptype, "ok": True, "detail": f"pytest 通过（{summary_line}）"}

    raise VerifySpecError(f"未知外部探针类型：{ptype}")


async def _run_sql_scalar_probe(conn: asyncpg.Connection, chk: dict[str, Any]) -> dict[str, Any]:
    name = chk["name"]
    try:
        async with conn.transaction(readonly=True):
            await conn.execute("SET LOCAL statement_timeout = '5000'")
            actual = await conn.fetchval(chk["sql"], *chk["params"])
    except Exception as exc:  # noqa: BLE001
        return {"name": name, "type": "sql_scalar", "ok": False, "detail": f"SQL 查询失败：{type(exc).__name__}: {str(exc)[:120]}"}
    ok = _compare_scalar(actual, chk["op"], chk["expected"])
    shown_actual = str(actual)[:80] if actual is not None else "NULL"
    return {
        "name": name,
        "type": "sql_scalar",
        "ok": ok,
        "detail": f"SELECT={shown_actual} ({chk['op']} {chk['expected']!r})",
    }


async def run_verify_probes(
    conn: asyncpg.Connection,
    spec: dict[str, Any],
    *,
    repo_root: Path | None = None,
    http_transport: httpx.AsyncBaseTransport | None = None,
    python_exe: str | None = None,
) -> tuple[bool, list[dict[str, Any]]]:
    """执行已通过白名单校验的 verify_spec 全部探针，返回 (是否全过, 每项结果)。"""
    root = (repo_root or REPO_ROOT).resolve()
    results: list[dict[str, Any]] = []
    for chk in spec["checks"]:
        if chk["type"] == "sql_scalar":
            results.append(await _run_sql_scalar_probe(conn, chk))
        else:
            results.append(await _run_single_external_probe(chk, repo_root=root, http_transport=http_transport, python_exe=python_exe))
    return all(r["ok"] for r in results), results


async def _settle_dispatch_verification(
    conn: asyncpg.Connection,
    sealer: Sealer,
    item_id: int,
    raw_spec: Any,
    *,
    report_payload: tuple[str, str, str] | None = None,
    nenrin: Any = None,
    repo_root: Path | None = None,
    allowed_roots: Sequence[Path] | None = None,
    allowed_hosts: Sequence[str] | None = None,
    http_transport: httpx.AsyncBaseTransport | None = None,
    python_exe: str | None = None,
    _tx_hook: Callable[[asyncpg.Connection], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    """对单条派活运行确定性探针并在同一个数据库事务中原子落盘（含 row_history、butler_items、hand_reports、settings）。"""
    root = (repo_root or REPO_ROOT).resolve()
    try:
        spec = validate_verify_spec(raw_spec, repo_root=root, allowed_roots=allowed_roots, allowed_hosts=allowed_hosts)
    except VerifySpecError as exc:
        # 契约本身非法：绝不伪装通过，记入 verify_detail 并退回 needs_review
        async with conn.transaction():
            locked = await conn.fetchrow("SELECT * FROM butler_items WHERE id=$1 FOR UPDATE", item_id)
            if locked is None:
                raise ValueError(f"没有派活 #{item_id}") from exc
            await conn.execute(
                "INSERT INTO row_history(tbl, row_id, op, actor, before) VALUES ('butler_items', $1, 'update', $2, $3)",
                item_id, PROGRAM_ACTOR, _snapshot(locked),
            )
            if report_payload is not None:
                r_hand, r_mode, r_text = report_payload
                await conn.execute(
                    "INSERT INTO hand_reports(item_id, hand, mode, body) VALUES ($1, $2, $3, $4)",
                    item_id, r_hand, r_mode, sealer.seal(r_text[:REPORT_MAX]),
                )
            detail = {"ok": False, "error": str(exc), "failed": ["verify_spec_invalid"], "checks": []}
            await set_dispatch_exec_state(
                conn,
                item_id,
                state="needs_review",
                exec_patch={"verify_detail": detail},
                set_reported_at_if_missing=True,
                only_if_unverified=True,
            )
            if _tx_hook is not None:
                await _tx_hook(conn)
        return {"item_id": item_id, "ok": False, "verified_by": None, "state": "needs_review", "detail": detail}

    # 第一阶段：在持行锁之前先跑完 HTTP / 文件 / pytest 外部探针，避免长事务占锁
    indexed_results: dict[int, dict[str, Any]] = {}
    for idx, chk in enumerate(spec["checks"]):
        if chk["type"] != "sql_scalar":
            indexed_results[idx] = await _run_single_external_probe(
                chk, repo_root=root, http_transport=http_transport, python_exe=python_exe
            )

    # 第二阶段：单事务内锁行、在只读子事务跑 SQL 标量探针、写 row_history、写 hand_reports、原子更新 butler_items 与状态键
    async with conn.transaction():
        locked = await conn.fetchrow("SELECT * FROM butler_items WHERE id=$1 FOR UPDATE", item_id)
        if locked is None:
            raise ValueError(f"没有派活 #{item_id}")
        ex = dict(locked["exec"] or {})
        action = json.loads(sealer.open(locked["action"]) or "{}")
        already_verified = str(ex.get("verified_by") or "")
        if already_verified:
            if report_payload is not None:
                r_hand, r_mode, r_text = report_payload
                await conn.execute(
                    "INSERT INTO hand_reports(item_id, hand, mode, body) VALUES ($1, $2, $3, $4)",
                    item_id, r_hand, r_mode, sealer.seal(r_text[:REPORT_MAX]),
                )
            return {"item_id": item_id, "ok": already_verified == "program", "verified_by": already_verified, "state": ex.get("state"), "already_verified": True}

        for idx, chk in enumerate(spec["checks"]):
            if chk["type"] == "sql_scalar":
                indexed_results[idx] = await _run_sql_scalar_probe(conn, chk)

        ordered = [indexed_results[i] for i in range(len(spec["checks"]))]
        all_ok = all(c["ok"] for c in ordered)
        failed = [c["name"] for c in ordered if not c["ok"]]
        detail = {
            "ok": all_ok,
            "checked_count": len(ordered),
            "passed_count": sum(1 for c in ordered if c["ok"]),
            "failed": failed,
            "checks": ordered,
        }

        await conn.execute(
            "INSERT INTO row_history(tbl, row_id, op, actor, before) VALUES ('butler_items', $1, 'update', $2, $3)",
            item_id, PROGRAM_ACTOR, _snapshot(locked),
        )
        if report_payload is not None:
            r_hand, r_mode, r_text = report_payload
            await conn.execute(
                "INSERT INTO hand_reports(item_id, hand, mode, body) VALUES ($1, $2, $3, $4)",
                item_id, r_hand, r_mode, sealer.seal(r_text[:REPORT_MAX]),
            )

        if all_ok:
            summary = spec.get("summary") or f"程序自动验收通过（{len(ordered)}/{len(ordered)} 项断言全过）"
            evidence = "；".join(f"{c['name']}：{c['detail']}" for c in ordered)[:1500]
            action["verification"] = {
                "outcome": "done",
                "by": "program",
                "summary": summary[:80],
                "evidence": evidence,
                "evidence_class": "external_state",
                "checks": ordered,
            }
            await conn.execute(
                """UPDATE butler_items
                   SET status = 'done',
                       result = $2,
                       decided_at = coalesce(decided_at, now()),
                       decided_by = coalesce(decided_by, 'program'),
                       action = $3,
                       exec = (exec - 'verify_error' - 'verify_attempt_id' - 'verify_inbox_id') || jsonb_build_object(
                           'state', 'done',
                           'reported_at', coalesce((exec->>'reported_at')::timestamptz, now()),
                           'verified_by', 'program',
                           'verified_at', now(),
                           'verify_phase', 'success',
                           'verify_started_at', null,
                           'verify_detail', $4::jsonb
                       )
                   WHERE id = $1""",
                item_id,
                summary[:500],
                sealer.seal(json.dumps(action, ensure_ascii=False, default=str)),
                detail,
            )
            if skv := spec.get("status_kv"):
                await conn.execute(
                    """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
                       ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now(), updated_by=EXCLUDED.updated_by""",
                    skv["key"], skv["value"], PROGRAM_ACTOR,
                )
        else:
            fail_summary = f"程序自动验收未通过（未过：{', '.join(failed)[:120]}），转交复核"
            await set_dispatch_exec_state(
                conn,
                item_id,
                state="needs_review",
                exec_patch={"verify_detail": detail | {"summary": fail_summary}},
                set_reported_at_if_missing=True,
            )

        from . import nijika_bridge
        fanin_tid = await nijika_bridge.on_hand_item_settled(
            conn,
            sealer,
            item_id,
            report_excerpt=(report_payload[2][:500] if report_payload else ""),
            source="hands",
        )
        if _tx_hook is not None:
            await _tx_hook(conn)

    if fanin_tid is not None:
        nijika_bridge.notify_inbox_wakeup()

    out_res: dict[str, Any] = {
        "item_id": item_id,
        "ok": all_ok,
        "verified_by": "program" if all_ok else None,
        "state": "done" if all_ok else "needs_review",
        "detail": detail,
    }

    # 第三阶段（本地事务提交后）：若配置了年轮写回客户端与摘要，写一条 verified 事实并记录 fact id；网络异常绝不回滚本地结案
    if all_ok and nenrin is not None and spec.get("nenrin"):
        nr_cfg = spec["nenrin"]
        ev_date = nr_cfg.get("evidence_date") or clock.today().isoformat()   # 年轮的证据日期按用户时区（规范 4）
        try:
            written = await nenrin.write_fact(
                project=nr_cfg["project"],
                category="verified",
                text=nr_cfg["text"],
                source_kind="verified_this_session",
                evidence_date=ev_date,
                supersedes=nr_cfg.get("supersedes"),
                expected_version=nr_cfg.get("expected_version"),
            )
            fid = ((written.get("fact") or {}).get("id") or written.get("id")) if isinstance(written, dict) else None
            if fid is not None:
                await conn.execute(
                    "UPDATE butler_items SET exec = exec || jsonb_build_object('nenrin_fact', $2::bigint) WHERE id=$1",
                    item_id, int(fid),
                )
                out_res["nenrin_fact"] = int(fid)
        except Exception as exc:  # noqa: BLE001
            err_msg = f"{type(exc).__name__}: {str(exc)[:160]}"
            await conn.execute(
                "UPDATE butler_items SET exec = exec || jsonb_build_object('nenrin_sync_error', $2::text) WHERE id=$1",
                item_id, err_msg,
            )
            out_res["nenrin_sync_error"] = err_msg

    return out_res


_FAILURE_REPORT_PREFIX_RE = re.compile(
    r"^(?:没跑成|失败[：:]|外层门禁拒收|门禁拒收|程序门禁拦截|程序硬门禁拦截|环境预检拦截)",
)


def is_failure_report(text: str) -> bool:
    """判断执行手交回的 hand-report 是否明确宣告未跑成/被门禁拦截，绝不可据此误判已完成。"""
    raw = (text or "").strip()
    if not raw:
        return True
    first_line = raw.splitlines()[0].strip()
    if _FAILURE_REPORT_PREFIX_RE.search(first_line):
        return True
    if "独立副本写代码已经试了" in first_line and "失败" in first_line:
        return True
    return False


def _is_dispatch_row(r: asyncpg.Record, action: dict[str, Any]) -> bool:
    return bool(r["kind"] == "派活" or str(r["key"] or "").startswith("dispatch") or action.get("type") == "dispatch")


async def save_report(
    conn: asyncpg.Connection,
    sealer: Sealer,
    event_id: str,
    text: str,
    hand: str = "",
    mode: str = "",
    *,
    nenrin: Any = None,
    repo_root: Path | None = None,
    allowed_roots: Sequence[Path] | None = None,
    allowed_hosts: Sequence[str] | None = None,
    http_transport: httpx.AsyncBaseTransport | None = None,
    python_exe: str | None = None,
    _tx_hook: Callable[[asyncpg.Connection], Awaitable[None]] | None = None,
) -> int | None:
    """手交回来的报告挂到那件派活上（按派活时的事件编号找）。
    若该派活带有 verify_spec 且并非失败报告/隔离副本失败回报，立即跑确定性探针并在单事务内结案（verified_by='program'）或退回 needs_review；
    否则保持待核验。找不到那件派活返回 None。"""
    text = (text or "").strip()
    if not text:
        raise ValueError("报告是空的")
    from . import action_lifecycle

    r = await conn.fetchrow(
        "SELECT id, kind, key, action, exec FROM butler_items WHERE exec->>'event_id' = $1 ORDER BY id DESC LIMIT 1",
        event_id,
    )
    if r is None:
        return None
    ex = r["exec"] or {}
    action = json.loads(sealer.open(r["action"]) or "{}") if r["action"] else {}
    actual_hand = hand or str(ex.get("hand") or "")
    actual_mode = mode or str(ex.get("mode") or "")
    failed_report = is_failure_report(text)
    receipt = action_lifecycle.report_receipt_key(event_id, actual_hand, actual_mode, text)
    if action_lifecycle.already_has_receipt(ex, receipt):
        # 4B：重复回执幂等吞掉，不追加、不反复推 needs_review
        return int(r["id"])
    # 定时清扫等过了期限记的「没跑成」（kind=stalled）：非失败结果交回来了，这个记号作废。电脑那边自己报的失败不在这里清。
    if not failed_report:
        await set_dispatch_exec_state(conn, int(r["id"]), only_if_stalled_failure=True)
    raw_spec = extract_verify_spec(action, ex) if _is_dispatch_row(r, action) else None
    # 明确失败的 hand-report 或隔离副本开发经 hand-report 报回的异常，绝不跑 verify_spec 伪装成已完成（回归 #454）
    can_auto_verify = (
        raw_spec is not None
        and not ex.get("verified_by")
        and not failed_report
        and actual_mode not in ISOLATED_DEV_MODES
    )
    if can_auto_verify:
        await _settle_dispatch_verification(
            conn,
            sealer,
            r["id"],
            raw_spec,
            report_payload=(actual_hand, actual_mode, text),
            nenrin=nenrin,
            repo_root=repo_root,
            allowed_roots=allowed_roots,
            allowed_hosts=allowed_hosts,
            http_transport=http_transport,
            python_exe=python_exe,
            _tx_hook=_tx_hook,
        )
        await set_dispatch_exec_state(
            conn, int(r["id"]), exec_patch=action_lifecycle.append_receipt_patch(ex, receipt)
        )
        return r["id"]

    async with conn.transaction():
        locked = await conn.fetchrow("SELECT * FROM butler_items WHERE id=$1 FOR UPDATE", r["id"])
        # 4B：持锁后再查一次回执，挡住并发重复写入
        locked_ex = (locked["exec"] if locked else None) or ex
        if action_lifecycle.already_has_receipt(locked_ex, receipt):
            return int(r["id"])
        await conn.execute("INSERT INTO hand_reports(item_id, hand, mode, body) VALUES ($1, $2, $3, $4)",
                           r["id"], actual_hand, actual_mode, sealer.seal(text[:REPORT_MAX]))
        receipt_patch = action_lifecycle.append_receipt_patch(locked_ex, receipt)
        if failed_report and not locked_ex.get("run_failure"):
            receipt_patch["run_failure"] = {
                "reason": text.splitlines()[0][:300],
                "source": "hand_report",
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        if locked is not None and not (locked_ex.get("verified_by")):
            await conn.execute(
                "INSERT INTO row_history(tbl, row_id, op, actor, before) VALUES ('butler_items', $1, 'update', $2, $3)",
                r["id"], f"hand:{actual_hand}" if actual_hand else PROGRAM_ACTOR, _snapshot(locked),
            )
            await set_dispatch_exec_state(
                conn,
                int(r["id"]),
                state="needs_review",
                exec_patch={**receipt_patch, "reported_at": datetime.now(timezone.utc).isoformat(timespec="seconds")},
                drop_keys=("review_overdue",),
                only_if_unverified=True,
            )
        else:
            await set_dispatch_exec_state(conn, int(r["id"]), exec_patch=receipt_patch)
        from . import nijika_bridge
        fanin_tid = await nijika_bridge.on_hand_item_settled(
            conn,
            sealer,
            int(r["id"]),
            report_excerpt=text[:500],
            source="hands",
        )
        if _tx_hook is not None:
            await _tx_hook(conn)

    if fanin_tid is not None:
        nijika_bridge.notify_inbox_wakeup()
    return r["id"]


async def reports(conn: asyncpg.Connection, sealer: Sealer, item_id: int | None = None, limit: int = 20, full: bool = False) -> list[dict[str, Any]]:
    """最近交回来的报告，新到旧。full=False 只给开头。"""
    if item_id is not None:
        rows = await conn.fetch("SELECT * FROM hand_reports WHERE item_id=$1 ORDER BY id DESC LIMIT $2", item_id, limit)
    else:
        rows = await conn.fetch("SELECT * FROM hand_reports ORDER BY id DESC LIMIT $1", limit)
    out = []
    for r in rows:
        body = sealer.open(r["body"])
        out.append({"id": r["id"], "item": r["item_id"], "hand": r["hand"], "mode": r["mode"], "at": r["created_at"].isoformat(),
                    "text": body if full else body[:400], "chars": len(body)})
    return out


# ---------- 第二期：全部暂停、报告预审 ----------

PAUSE_KEY = "hands.paused"
VERDICTS = {"done": "做到了", "partial": "部分做到", "failed": "没做到"}


async def paused(conn: asyncpg.Connection) -> bool:
    """用户按了「全部暂停」：助手不再直接派活，定时调度也不跑；建议照常能提。"""
    return (await conn.fetchval("SELECT value FROM settings WHERE key=$1", PAUSE_KEY)) == "true"


async def set_paused(conn: asyncpg.Connection, on: bool, who: str) -> None:
    await conn.execute("""INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
                          ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now(), updated_by=EXCLUDED.updated_by""",
                       PAUSE_KEY, "true" if on else "false", who)


async def precheck(conn: asyncpg.Connection, item_id: int, verdict: str, note: str) -> str | None:
    """助手对照「怎么算做完」预审一份交回来的报告。只是预判，最后由本人核验。返回不能预审的原因，能就返回 None。"""
    if verdict not in VERDICTS:
        return f"verdict 只能是 {'、'.join(VERDICTS)}"
    note = (note or "").strip()[:200]
    if not note:
        return "写一句依据：对照怎么算做完，做到了什么、缺什么"
    r = await conn.fetchrow("SELECT exec FROM butler_items WHERE id=$1", item_id)
    if r is None or not (r["exec"] or {}).get("reported_at"):
        return f"派活 #{item_id} 还没有交回报告"
    if (r["exec"] or {}).get("verified_by"):
        return f"派活 #{item_id} 用户已经核验过了"
    await conn.execute("""UPDATE butler_items SET exec = exec || jsonb_build_object('precheck', jsonb_build_object(
                            'verdict', $2::text, 'note', $3::text, 'at', now())) WHERE id=$1""", item_id, verdict, note)
    return None


async def unchecked(conn: asyncpg.Connection) -> list[int]:
    """交回了报告、助手还没预审、用户也还没核验的派活。"""
    return [r["id"] for r in await conn.fetch(
        """SELECT id FROM butler_items WHERE exec ? 'reported_at' AND NOT (exec ? 'precheck') AND NOT (exec ? 'verified_by')
           ORDER BY id DESC LIMIT 20""")]


# ---------- ACT-305：colab H3 重算力启动器（CU 熔断 + 最长 TTL 自动关停看门狗） ----------

COLAB_H3CTL = "~/services/colab-h3/h3ctl"
COLAB_MIN_CU_DEFAULT = Decimal("50")
COLAB_DEFAULT_TTL_SECONDS = 1800.0
COLAB_MAX_TTL_SECONDS = 7200.0
COLAB_GPUS = ("G4", "L4", "A100", "H100", "T4")
COLAB_PRESETS = ("minimal", "fast", "priority", "all")
_SAFE_ALIAS_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


class ColabBudgetError(RuntimeError):
    """Colab 剩余算力低于阈值熔断线，拒绝拉起 GPU。"""


class ColabLaunchError(RuntimeError):
    """Colab H3 启动器调用失败。"""


class ColabTeardownError(ColabLaunchError):
    """活出了错，而且关机没确认成功：机器可能还开着。"""


async def _default_proc_runner(argv: list[str], timeout: float = 60.0) -> tuple[int, str, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError:
        return 127, "", f"找不到命令：{argv[0] if argv else ''}"
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, "", f"命令超时（>{timeout:.1f}s）"
    return int(proc.returncode or 0), out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


async def check_colab_budget(conn: asyncpg.Connection, min_cu: Decimal | float | int = COLAB_MIN_CU_DEFAULT) -> dict[str, Any]:
    """核查 quotas 表里 Colab 各账号可用 CU 余额，低于阈值立即触发熔断。"""
    threshold = Decimal(str(min_cu))
    if threshold < 0:
        raise ValueError("min_cu 不能为负数")
    rows = await conn.fetch(
        """SELECT auto_key, name, remaining, checked_at, auto_error
           FROM quotas
           WHERE lower(service) = 'colab' AND NOT archived
           ORDER BY remaining DESC NULLS LAST, id ASC"""
    )
    healthy: list[dict[str, Any]] = []
    total_cu = Decimal("0")
    for r in rows:
        rem = r["remaining"]
        err = str(r["auto_error"] or "")
        alias = str(r["auto_key"] or "").removeprefix("colab:")
        if rem is not None and rem > 0 and not err:
            total_cu += rem
            healthy.append({"account": alias or r["name"], "remaining_cu": str(rem), "checked_at": r["checked_at"].isoformat()})
    best = healthy[0] if healthy else None
    best_cu = Decimal(best["remaining_cu"]) if best else Decimal("0")
    if not healthy:
        return {
            "ok": False,
            "total_cu": "0",
            "best_account": None,
            "best_cu": "0",
            "min_cu": str(threshold),
            "accounts": [],
            "reason": "quotas 表里没有可用且无报错的 Colab 算力账号，触发预算熔断",
        }
    if total_cu < threshold:
        return {
            "ok": False,
            "total_cu": str(total_cu),
            "best_account": best["account"],
            "best_cu": str(best_cu),
            "min_cu": str(threshold),
            "accounts": healthy,
            "reason": f"Colab 剩余总算力 {total_cu} CU 低于熔断阈值 {threshold} CU，拒绝启动 GPU",
        }
    return {
        "ok": True,
        "total_cu": str(total_cu),
        "best_account": best["account"],
        "best_cu": str(best_cu),
        "min_cu": str(threshold),
        "accounts": healthy,
        "reason": "",
    }


async def launch_colab_compute(
    conn: asyncpg.Connection,
    *,
    session: str = "h3",
    account: str = "auto",
    gpu: str = "G4",
    preset: str = "fast",
    min_cu: Decimal | float | int = COLAB_MIN_CU_DEFAULT,
    ttl_seconds: float = COLAB_DEFAULT_TTL_SECONDS,
    work: Callable[[], Awaitable[Any]] | None = None,
    runner: Callable[[list[str], float], Awaitable[tuple[int, str, str]]] | None = None,
    h3ctl_bin: str = COLAB_H3CTL,
    up_timeout: float = 300.0,
    down_timeout: float = 60.0,
) -> dict[str, Any]:
    """受控拉起 cloud_server H3 Colab GPU 运行时：
    1. 校验 hands 表 colab 已启用且带 compute 模式；
    2. 校验 quotas 剩余 CU >= min_cu（不满足抛 ColabBudgetError，绝不拉起实例）；
    3. 启动 `h3ctl up` 并在最长 `ttl_seconds` 看门狗下运行任务；
    4. 无论任务正常完成、抛错还是超过 TTL 超时，`finally` 必定调用 `h3ctl down --force` 释放实例止损。
    """
    if not _SAFE_ALIAS_RE.fullmatch(session):
        raise ValueError(f"非法的 Colab session 名称：{session!r}")
    if account != "auto" and not _SAFE_ALIAS_RE.fullmatch(account):
        raise ValueError(f"非法的 Colab account 名称：{account!r}")
    if gpu not in COLAB_GPUS:
        raise ValueError(f"不支持的 GPU 型号：{gpu!r}（可选 {', '.join(COLAB_GPUS)}）")
    if preset not in COLAB_PRESETS:
        raise ValueError(f"不支持的预置档位：{preset!r}")
    if ttl_seconds <= 0 or ttl_seconds > COLAB_MAX_TTL_SECONDS:
        raise ValueError(f"ttl_seconds 必须在 (0, {COLAB_MAX_TTL_SECONDS:.0f}] 秒范围内")

    _, m, why = await mode_of(conn, "colab", "compute")
    if m is None:
        raise ColabLaunchError(why)

    budget = await check_colab_budget(conn, min_cu=min_cu)
    if not budget["ok"]:
        raise ColabBudgetError(budget["reason"])

    target_acct = budget["best_account"] if account == "auto" and budget["best_account"] else account
    exe = os.path.expanduser(h3ctl_bin)
    run_cmd = runner or _default_proc_runner

    timed_out = False
    work_error: BaseException | None = None
    work_result: Any = None
    teardown_ok = False
    # 开机也放在 try 里：开到一半失败或被取消时机器可能已经分到了，同样要关，不然白烧算力。
    try:
        rc_up, out_up, err_up = await run_cmd([exe, "up", "-a", target_acct, "-g", gpu, "-s", session, "-p", preset], up_timeout)
        if rc_up != 0:
            msg = (err_up or out_up).strip().splitlines()[-1] if (err_up or out_up).strip() else f"rc={rc_up}"
            raise ColabLaunchError(f"h3ctl up 启动失败：{msg[:200]}")
        if work is not None:
            work_result = await asyncio.wait_for(work(), timeout=ttl_seconds)
    except asyncio.TimeoutError:
        timed_out = True
    except BaseException as exc:
        work_error = exc
    finally:
        # shield：这一轮被取消（中台叫停、进程收到 TERM）时关机命令也要跑完
        rc_down, _, _ = await asyncio.shield(run_cmd([exe, "down", "-a", target_acct, "-s", session, "--force"], down_timeout))
        teardown_ok = rc_down == 0

    if work_error is not None:
        if isinstance(work_error, Exception) and not teardown_ok:
            raise ColabTeardownError(f"{work_error}；而且关机没确认成功，要人去看一眼") from work_error
        raise work_error

    return {
        "ok": not timed_out and teardown_ok,
        "timed_out": timed_out,
        "teardown_ok": teardown_ok,
        "account": target_acct,
        "gpu": gpu,
        "session": session,
        "ttl_seconds": ttl_seconds,
        "budget": budget,
        "result": work_result,
    }


# ---------- colab 的 compute 派活：采纳过的一件活 → 一次受控的开机 ----------
# 中台规则接 butler.dispatch.colab-compute，脚本 deploy/hands/colab-compute.sh 调 `hakoniwa colab-compute`，落到这里。
# 两种用法，都从派活说明的「要做的事」里读：
#   开着等人用：写开多久（5–120 分钟，不写按 30），到点关机；
#   跑一条现成的工作流：写「工作流：文件名.json」，跑完把结果存回这台机器再关机。

COLAB_COMFY_URL = "http://127.0.0.1:18188"
COLAB_HOLD_DEFAULT_MINUTES = 30
COLAB_HOLD_MIN_MINUTES = 5
COLAB_HOLD_MAX_MINUTES = int(COLAB_MAX_TTL_SECONDS // 60)
COLAB_UP_TIMEOUT = 900.0
COLAB_STAGING_WAIT_SECONDS = 900.0     # 机器开起来以后，模型在后台拉齐最多等这么久
COLAB_STAGING_RETRY_SECONDS = 30.0
COLAB_GUARD_MARGIN_SECONDS = 900.0     # 兜底关机比正常流程最晚多等这么久
_COLAB_TASK_RE = re.compile(r"要做的事[:：]\s*(.*?)(?:\n\s*\n交给[:：]|\Z)", re.S)
_COLAB_GPU_RE = re.compile(r"(?<![A-Za-z0-9])(G4|L4|A100|H100|T4)(?![A-Za-z0-9])", re.I)
_COLAB_WORKFLOW_RE = re.compile(r"工作流\s*[:：]\s*([^\s/\\，。；,;]+\.json)")
_COLAB_OUTPUT_KEYS = ("images", "gifs", "videos", "audio")


def _colab_home(h3ctl_bin: str = COLAB_H3CTL) -> Path:
    return Path(os.path.expanduser(h3ctl_bin)).parent


def colab_outputs_dir(h3ctl_bin: str = COLAB_H3CTL) -> Path:
    """工作流的结果文件存在哪：一件派活一个子目录。compute_outputs 从这里把它们给到浏览器。"""
    return _colab_home(h3ctl_bin) / "outputs"


def parse_colab_task(detail: str) -> dict[str, Any]:
    """从派活说明里读出：开多久、哪种显卡、跑哪条工作流。只看「要做的事」那一段，读不出的用默认值。"""
    m = _COLAB_TASK_RE.search(detail or "")
    task = (m.group(1) if m else (detail or "")).strip()
    minutes = COLAB_HOLD_DEFAULT_MINUTES
    if hm := re.search(r"(\d+(?:\.\d+)?)\s*(?:个)?小时", task):
        minutes = int(float(hm.group(1)) * 60)
    elif mm := re.search(r"(\d{1,4})\s*分钟", task):
        minutes = int(mm.group(1))
    minutes = max(COLAB_HOLD_MIN_MINUTES, min(COLAB_HOLD_MAX_MINUTES, minutes))
    gm = _COLAB_GPU_RE.search(task)
    wm = _COLAB_WORKFLOW_RE.search(task)
    return {"task": task, "minutes": minutes, "gpu": gm.group(1).upper() if gm else "G4", "workflow": wm.group(1) if wm else None}


async def run_comfy_workflow(
    workflow: dict[str, Any],
    out_dir: Path,
    *,
    base_url: str = COLAB_COMFY_URL,
    transport: httpx.AsyncBaseTransport | None = None,
    poll_seconds: float = 5.0,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    inputs_dir: Path | None = None,
    staging_wait_seconds: float = COLAB_STAGING_WAIT_SECONDS,
) -> dict[str, Any]:
    """把一条工作流交给已经开起来的 ComfyUI，等它跑完，把结果文件存到 out_dir。跑多久由调用方的期限管。
    - 工作流里点名的输入图：inputs_dir 里有同名文件就先传过去（新开的机器上没有）。
    - 机器刚开起来时模型还在后台往下拉：它只因为「点名的文件还不在」拒收时，隔一会儿再交，最多等 staging_wait_seconds；
      别的原因拒收（节点不认识、连线不对）等也没用，直接报。"""
    async with httpx.AsyncClient(base_url=base_url, transport=transport, timeout=60.0) as c:
        uploaded: list[str] = []
        if inputs_dir is not None:
            for node in workflow.values():
                name = str((node.get("inputs") or {}).get("image") or "") if node.get("class_type") == "LoadImage" else ""
                src = inputs_dir / name if name and "/" not in name and "\\" not in name else None
                if src is None or name in uploaded or not src.is_file():
                    continue
                r = await c.post("/upload/image", files={"image": (name, src.read_bytes())}, data={"overwrite": "true"})
                if r.status_code != 200:
                    raise ColabLaunchError(f"输入图 {name} 没传上去：{r.text[:200]}")
                uploaded.append(name)
        waited = 0.0
        while True:
            r = await c.post("/prompt", json={"prompt": workflow, "client_id": "hakoniwa"})
            if r.status_code == 200:
                break
            why, only_missing = _comfy_reject_reason(r)
            if not only_missing or waited >= staging_wait_seconds:
                raise ColabLaunchError(f"ComfyUI 没收这条工作流：{why}")
            await sleep(COLAB_STAGING_RETRY_SECONDS)
            waited += COLAB_STAGING_RETRY_SECONDS
        pid = str(r.json().get("prompt_id") or "")
        if not pid:
            raise ColabLaunchError("ComfyUI 收了工作流但没给编号")
        while True:
            hist = (await c.get(f"/history/{pid}")).json().get(pid)
            if hist:
                st = hist.get("status") or {}
                if st.get("status_str") == "error":
                    why = next((str((m[1] or {}).get("exception_message") or "") for m in st.get("messages") or []
                                if isinstance(m, list) and len(m) > 1 and m[0] == "execution_error"), "")
                    raise ColabLaunchError(f"工作流跑到一半出错：{why[:300] or '没给原因'}")
                if st.get("completed") or hist.get("outputs"):
                    break
            await sleep(poll_seconds)
        files: list[dict[str, Any]] = []
        for node in (hist.get("outputs") or {}).values():
            for key in _COLAB_OUTPUT_KEYS:
                for f in (node.get(key) or []) if isinstance(node, dict) else []:
                    if not isinstance(f, dict) or f.get("type") == "temp" or not f.get("filename"):
                        continue
                    name = compute_outputs.safe_name(str(f["filename"]))
                    if any(x["name"] == name for x in files):      # 两个节点出了同名文件：后一个加序号，不盖掉前一个
                        name = f"{len(files)}_{name}"
                    out_dir.mkdir(parents=True, exist_ok=True)
                    size = 0
                    params = {"filename": f["filename"], "subfolder": f.get("subfolder") or "", "type": f.get("type") or "output"}
                    async with c.stream("GET", "/view", params=params) as resp:
                        resp.raise_for_status()
                        with open(out_dir / name, "wb") as fh:
                            async for chunk in resp.aiter_bytes():
                                fh.write(chunk)
                                size += len(chunk)
                    files.append({"name": name, "bytes": size, "url": compute_outputs.output_url(out_dir.name, name)})
    return {"kind": "workflow", "prompt_id": pid, "files": files, "dir": str(out_dir), "uploaded": uploaded}


def _comfy_reject_reason(r: httpx.Response) -> tuple[str, bool]:
    """ComfyUI 拒收工作流时的原因（给人看的一句），以及是不是只因为点名的文件还不在（这种等一会儿可能就好）。"""
    try:
        body = r.json()
    except ValueError:
        return r.text[:300], False
    errs = [(str(e.get("type") or ""), str(e.get("details") or e.get("message") or ""), str(node.get("class_type") or ""))
            for node in (body.get("node_errors") or {}).values() if isinstance(node, dict)
            for e in node.get("errors") or [] if isinstance(e, dict)]
    if not errs:
        top = body.get("error") if isinstance(body.get("error"), dict) else {}
        return (str(top.get("message") or "") + " " + str(top.get("details") or "")).strip()[:300] or r.text[:300], False
    # 详情里「not in [几十个文件名]」很长：只留到点名的那个文件
    why = "；".join(f"{cls}：{detail.split(' not in ')[0][:90]}" + ("（文件不在）" if kind == "value_not_in_list" else "") for kind, detail, cls in errs[:6])
    return why[:500], all(kind == "value_not_in_list" for kind, _, _ in errs)


def _spawn_colab_guard(exe: str, session: str, after_seconds: float) -> Callable[[], None]:
    """兜底关机：另起一个不跟着本进程死的小进程，到点无条件关机。正常收工时调返回的函数把它撤掉。
    本进程被强杀（来不及走 finally）时靠它，机器最多多开 COLAB_GUARD_MARGIN_SECONDS。"""
    import signal
    import subprocess

    proc = subprocess.Popen(
        ["/bin/sh", "-c", 'sleep "$1"; exec "$2" down -s "$3" --force', "colab-guard", str(int(after_seconds)), exe, session],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
    )

    def cancel() -> None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass

    return cancel


async def _colab_all_released(
    run_cmd: Callable[[list[str], float], Awaitable[tuple[int, str, str]]],
    exe: str,
    *,
    settle_seconds: float = 10.0,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
) -> bool:
    """账号上是不是都不占机器了。启动器的关机命令不看停机那一步成没成、总是返回成功，所以以这里为准。
    看每个读得到的账号：没有分到的机器、没有会话才算放掉。读不到就当没确认；第一次还占着的话等一会儿再看一次。
    （界面会在放掉以后再挂几分钟才断，2026-11-18 真机上是五分半，那段时间不计费，所以不看界面在不在线。）"""
    for attempt in range(2):
        rc, out, _ = await run_cmd([exe, "usage", "--json"], 60.0)
        try:
            accts = json.loads(out).get("accounts") if rc == 0 else None
        except (ValueError, AttributeError):
            accts = None
        readable = [a for a in accts or [] if isinstance(a, dict) and not a.get("error")]
        if readable and all(not a.get("assignments") and not a.get("sessions") for a in readable):
            return True
        if attempt == 0:
            await sleep(settle_seconds)
    return False


async def run_colab_dispatch(
    conn: asyncpg.Connection,
    detail: str,
    *,
    run_id: str,
    runner: Callable[[list[str], float], Awaitable[tuple[int, str, str]]] | None = None,
    guard: Callable[[str, str, float], Callable[[], None]] | None = None,
    h3ctl_bin: str = COLAB_H3CTL,
    transport: httpx.AsyncBaseTransport | None = None,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    dry_run: bool = False,
) -> dict[str, Any]:
    """一件 colab compute 派活的全过程。dry_run 只做开机前的那几项检查，不开机、不花算力。
    开机之前能判断出不该开的（工作流不存在、已经有一台在跑、余额不够）都在
    花算力之前拒掉；开了以后不管成没成都关机。"""
    spec = parse_colab_task(detail)
    home = _colab_home(h3ctl_bin)
    exe = os.path.expanduser(h3ctl_bin)
    run_cmd = runner or _default_proc_runner
    session = "h3"

    workflow: dict[str, Any] | None = None
    if spec["workflow"]:
        wf_dir = home / "workflows"
        wf_path = wf_dir / spec["workflow"]
        if not wf_path.is_file():
            have = "、".join(sorted(p.name for p in wf_dir.glob("*.json"))) or "一条也没有"
            raise ColabLaunchError(f"没有叫 {spec['workflow']} 的工作流（现有：{have}）")
        try:
            workflow = json.loads(wf_path.read_text())
        except ValueError as exc:
            raise ColabLaunchError(f"工作流 {spec['workflow']} 读不出来：{exc}") from exc
        if not isinstance(workflow, dict) or not all(isinstance(v, dict) and "class_type" in v for v in workflow.values()):
            raise ColabLaunchError(f"工作流 {spec['workflow']} 不是能直接提交的格式（要用 ComfyUI 导出的 API 格式）")

    # 已经有一台在跑（别人从面板或命令行开的）就不碰：再开一遍没意义，收工时的关机还会把别人的活掐掉。
    rc, out, _ = await run_cmd([exe, "status", "--json"], 30.0)
    try:
        st = json.loads(out) if rc == 0 else None
    except ValueError:
        st = None
    if st is None:
        raise ColabLaunchError("看不到 Colab 现在的状态，不敢开机")
    if st.get("active_runtime") or (st.get("comfy_tunnel") or {}).get("online"):
        raise ColabLaunchError("已经有一台 Colab 在跑，这次不重复开，也不去关别人开的那台")

    if dry_run:
        _, m, why = await mode_of(conn, "colab", "compute")
        return {"dry_run": True, "spec": spec, "mode_ok": m is not None, "mode_why": why, "budget": await check_colab_budget(conn)}

    if workflow is not None:
        out_dir = colab_outputs_dir(h3ctl_bin) / compute_outputs.run_dir_name(run_id)
        ttl = COLAB_MAX_TTL_SECONDS

        async def work() -> dict[str, Any]:
            return await run_comfy_workflow(workflow, out_dir, transport=transport, sleep=sleep, inputs_dir=home / "inputs")
    else:
        ttl = min(spec["minutes"] * 60.0 + 60.0, COLAB_MAX_TTL_SECONDS)

        async def work() -> dict[str, Any]:
            await sleep(min(spec["minutes"] * 60.0, ttl - 30.0))     # 留 30 秒，别和期限撞在同一刻被算成超时
            return {"kind": "hold", "minutes": spec["minutes"]}

    cancel_guard = (guard or _spawn_colab_guard)(exe, session, COLAB_UP_TIMEOUT + ttl + COLAB_GUARD_MARGIN_SECONDS)
    try:
        res = await launch_colab_compute(conn, session=session, gpu=spec["gpu"], ttl_seconds=ttl,
                                         work=work, runner=run_cmd, h3ctl_bin=h3ctl_bin, up_timeout=COLAB_UP_TIMEOUT)
    except ColabTeardownError:
        raise               # 机器可能还开着：兜底关机留着
    except (ColabBudgetError, ValueError):
        cancel_guard()      # 开机之前拒掉的
        raise
    except ColabLaunchError as exc:
        # 没接好（开机前拒掉）、开机失败、活出错都走这里，后两种已经发过关机命令：真放掉了才撤兜底
        if await _colab_all_released(run_cmd, exe, sleep=sleep):
            cancel_guard()
            raise
        raise ColabTeardownError(f"{exc}；而且账号上还占着机器，要人去看一眼") from exc
    # 关机命令返回成功不够：再看一眼账号上是不是真的不占机器了
    off = res["teardown_ok"] and await _colab_all_released(run_cmd, exe, sleep=sleep)
    if off:
        cancel_guard()
    return {**res, "teardown_ok": off, "ok": res["ok"] and off, "spec": spec}


def colab_report(res: dict[str, Any] | None, error: str = "", spec: dict[str, Any] | None = None) -> str:
    """交回去的报告：第一行结论，后面几行要点。给助手读，也会转给用户，不写命令和路径以外的行话。"""
    if res is None:
        lines = [f"结论：没跑成。{error}"]
        if spec:
            lines += ["", f"- 原本要做的：{'跑工作流 ' + spec['workflow'] if spec.get('workflow') else '开 ' + str(spec['minutes']) + ' 分钟'}，显卡 {spec['gpu']}"]
        return "\n".join(lines)
    spec = res.get("spec") or {}
    work = res.get("result") or {}
    off = "已经关机" if res["teardown_ok"] else "关机没确认成功，要人去看一眼（兜底的定时关机还留着）"
    if work.get("kind") == "workflow":
        n = len(work.get("files") or [])
        head = f"结论：工作流 {spec.get('workflow')} 跑完了，出了 {n} 个文件，{off}。"
    elif res["timed_out"]:
        head = f"结论：到了最长时限还没做完，{off}。"
    else:
        head = f"结论：Colab 开了 {spec.get('minutes')} 分钟，{off}。"
    lines = [head, "", f"- 账号：{res['account']}", f"- 显卡：{res['gpu']}",
             f"- 开机前三个账号一共剩：{res['budget']['total_cu']} CU（花了多少要等下一次余额更新，半小时内）"]
    for f in work.get("files") or []:
        lines.append(f"- 结果文件：[{f['name']}]({f['url']})（{f['bytes'] / 1e6:.1f} MB）")
    if work.get("files"):
        lines.append("- 上面的链接他本人在箱庭里点开就能直接看（图片、视频都行）。转给他时把链接原样带上，不要改写地址。")
    return "\n".join(lines)


# ---------- ACT-305：mika（S10 手机）受控派活与状态回报契约 ----------

MIKA_ADB_BINS = ("adb", "/opt/homebrew/bin/adb", "/usr/local/bin/adb", "~/Library/Android/sdk/platform-tools/adb")
MIKA_CHECK_PROBES: dict[str, list[str]] = {
    "devices": ["devices", "-l"],
    "battery": ["shell", "dumpsys", "battery"],
    "window": ["shell", "dumpsys", "window", "displays"],
}


def _mask_serial(serial: str) -> str:
    s = (serial or "").strip()
    if len(s) <= 4:
        return "***"
    return f"***{s[-4:]}"


def _find_adb(adb_bin: str | None = None) -> str | None:
    if adb_bin:
        expanded = os.path.expanduser(adb_bin)
        return expanded if os.access(expanded, os.X_OK) else shutil.which(expanded)
    for cand in MIKA_ADB_BINS:
        expanded = os.path.expanduser(cand)
        found = expanded if os.path.isabs(expanded) and os.access(expanded, os.X_OK) else shutil.which(expanded)
        if found:
            return found
    return None


async def probe_mika_adb(
    adb_bin: str | None = None,
    runner: Callable[[list[str], float], Awaitable[tuple[int, str, str]]] | None = None,
) -> dict[str, Any]:
    """探测本机 ADB 是否已连接并获用户授权的 S10 手机（只打掩码序列号，不泄硬件标识）。"""
    exe = _find_adb(adb_bin)
    if not exe and (runner is None or runner is _default_proc_runner):
        return {
            "ok": False,
            "adb_found": False,
            "authorized_count": 0,
            "devices": [],
            "reason": "未安装 adb（Android platform-tools），且未检测到已配对 S10 手机",
        }
    run_cmd = runner or _default_proc_runner
    rc, out, err = await run_cmd([exe or "adb", "devices", "-l"], 8.0)
    if rc != 0:
        return {
            "ok": False,
            "adb_found": True,
            "authorized_count": 0,
            "devices": [],
            "reason": f"adb devices 执行失败：{(err or out).strip()[:120]}",
        }
    devices: list[dict[str, str]] = []
    authorized = 0
    for line in out.splitlines():
        ln = line.strip()
        if not ln or ln.startswith("List of devices") or ln.startswith("*"):
            continue
        parts = ln.split()
        if len(parts) >= 2:
            serial, state = parts[0], parts[1]
            model = next((p.split(":", 1)[1] for p in parts[2:] if p.startswith("model:")), "")
            if state == "device":
                authorized += 1
            devices.append({"serial": _mask_serial(serial), "state": state, "model": model})
    if authorized == 0:
        why = "检测到手机但尚未在手机屏幕上点击允许 USB/无线调试授权" if devices else "当前没有通过 ADB 连接的 S10 手机（需解锁配对）"
        return {"ok": False, "adb_found": True, "authorized_count": 0, "devices": devices, "reason": why}
    return {"ok": True, "adb_found": True, "authorized_count": authorized, "devices": devices, "reason": ""}


def build_mika_contract(mode: str, task: str, *, probe: str = "battery", approved_by: str = "") -> dict[str, Any]:
    """生成 mika 手机端的标准化受控任务契约（check 只读自动、operate 强制本人批准）。"""
    mode = (mode or "").strip()
    task = (task or "").strip()
    if mode not in ("check", "operate"):
        raise ValueError("mika 的 mode 只能是 check（只读巡检）或 operate（受控操作）")
    if not task or len(task) > 1000:
        raise ValueError("mika 的 task 需在 1..1000 字之间")
    if mode == "check":
        if probe not in MIKA_CHECK_PROBES:
            raise ValueError(f"mika check 只允许白名单探针：{', '.join(MIKA_CHECK_PROBES)}")
        return {"hand": "mika", "mode": "check", "level": "auto", "probe": probe, "task": task, "requires_unlock": False}
    if not (approved_by or "").strip():
        raise ValueError("mika 的 operate 模式属于敏感端侧操作，必须传入本人批准标识 approved_by")
    return {
        "hand": "mika",
        "mode": "operate",
        "level": "ask",
        "task": task,
        "approved_by": approved_by.strip()[:80],
        "requires_unlock": True,
    }


async def mika_dispatch_and_report(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    event_id: str,
    task: str,
    mode: str = "check",
    probe: str = "battery",
    approved_by: str = "",
    adb_bin: str | None = None,
    runner: Callable[[list[str], float], Awaitable[tuple[int, str, str]]] | None = None,
) -> dict[str, Any]:
    """执行 mika 标准状态探查与回报：设备未连接时如实返回不可用原因，绝不伪造成功回报。"""
    contract = build_mika_contract(mode, task, probe=probe, approved_by=approved_by)
    status = await probe_mika_adb(adb_bin=adb_bin, runner=runner)
    if not status["ok"]:
        return {"ok": False, "state": "device_unavailable", "contract": contract, "probe": status, "item_id": None}

    run_cmd = runner or _default_proc_runner
    exe = _find_adb(adb_bin) or "adb"
    if mode == "check":
        rc, out, err = await run_cmd([exe, *MIKA_CHECK_PROBES[probe]], 10.0)
        if rc != 0:
            return {"ok": False, "state": "probe_failed", "reason": (err or out).strip()[:160], "item_id": None}
        snippet = "\n".join(ln.strip() for ln in out.splitlines() if ln.strip())[:1500]
        report_body = f"Mika（S10 手机）只读巡检（{probe}）完成。\n\n设备数：{status['authorized_count']}\n摘要：\n{snippet}"
    else:
        report_body = f"Mika（S10 手机）受控操作已由 {contract['approved_by']} 批准并登记：{contract['task']}"

    iid = await save_report(conn, sealer, event_id, report_body, hand="mika", mode=mode)
    return {"ok": iid is not None, "state": "reported" if iid is not None else "missing_item", "contract": contract, "item_id": iid}


# ---------- ACT-303 & ACT-305：hakoniwa hands check 全量诊断（零密钥泄漏） ----------

_SECRET_REDACT_PATTERNS = (
    (re.compile(r"\b(?:sk|nr|hk|rk|pk|ghp|gho|xoxb|xoxp|AIza)[-_A-Za-z0-9]{10,}\b"), "[REDACTED]"),
    (re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE), "Bearer [REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}\b"), "[REDACTED_JWT]"),
    (re.compile(r"([A-Za-z0-9._%+-]{2})[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})"), r"\1…@\2"),
)


def scrub_diagnostic_text(text: str) -> str:
    """对诊断输出做兜底脱敏，彻底杜绝任何 Token、密钥或完整邮箱进入 JSON 输出。"""
    s = str(text or "").strip()
    for pat, repl in _SECRET_REDACT_PATTERNS:
        s = pat.sub(repl, s)
    return s


def _scrub_obj(val: Any) -> Any:
    if isinstance(val, str):
        return scrub_diagnostic_text(val)
    if isinstance(val, list):
        return [_scrub_obj(x) for x in val]
    if isinstance(val, dict):
        return {k: _scrub_obj(v) for k, v in val.items()}
    return val


_SSH_BASE = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6"]


async def _fetch_hub_routing(
    local_only: bool,
    run_cmd: Callable[[list[str], float], Awaitable[tuple[int, str, str]]],
) -> dict[str, Any]:
    """读取中台 rules.json 里的派活事件路由及各 worker 在线心跳（不含任何密钥）。"""
    one_liner = (
        "import json,os,sqlite3;"
        "b=os.path.expanduser('~/.agent-autoloop');rp=b+'/rules.json';hp=b+'/hub.db';"
        "rules=json.load(open(rp)) if os.path.isfile(rp) else {};ag=rules.get('agents') or {};tm={};"
        "[tm.update({t:{'agent':r.get('to',''),'worker':(ag.get(r.get('to','')) or {}).get('worker','')}}) "
        "for r in (rules.get('rules') or []) for t in ((r.get('when') or {}).get('types') or [])];"
        "c=sqlite3.connect('file:'+hp+'?mode=ro',uri=True) if os.path.isfile(hp) else None;"
        "tbls={x[0] for x in c.execute('SELECT name FROM sqlite_master').fetchall()} if c else set();"
        "rows=[json.loads(x[0]) for x in c.execute('SELECT data FROM projections WHERE collection=? AND key LIKE ?',('seen','worker:%')).fetchall()] if 'projections' in tbls else [];"
        "seen={d.get('name',''):bool(d.get('seen_at')) for d in rows if d.get('name')};"
        "print(json.dumps({'ok':bool(rules),'dispatch_types':tm,'workers':seen}))"
    )
    argv = [sys.executable, "-c", one_liner] if local_only else [*_SSH_BASE, "cloud_server", f'python3 -c "{one_liner}"']
    rc, out, _ = await run_cmd(argv, 10.0)
    if rc == 0 and out.strip():
        try:
            return json.loads(out.strip().splitlines()[-1])
        except ValueError:
            pass
    return {"ok": False, "dispatch_types": {}, "workers": {}}


async def _probe_single_hand_auth(
    hand_id: str,
    conn: asyncpg.Connection,
    local_only: bool,
    run_cmd: Callable[[list[str], float], Awaitable[tuple[int, str, str]]],
) -> tuple[bool, bool, str]:
    """返回 (host_reachable, auth_ready, 诊断说明)。全程只读、不打印任何凭据。"""
    if hand_id == "cursor":
        local_cursor = os.path.expanduser("~/.local/bin/agent")
        exe = local_cursor if os.access(local_cursor, os.X_OK) else (shutil.which("cursor-agent") or shutil.which("agent") or local_cursor)
        if not os.access(exe, os.X_OK):
            return True, False, "MacBook 未安装 cursor agent CLI"
        rc, out, err = await run_cmd([exe, "status"], 8.0)
        txt = scrub_diagnostic_text(out or err)
        ok = rc == 0 and "Logged in" in txt
        return True, ok, txt.splitlines()[0][:120] if txt else "agent status 无输出"

    if hand_id == "agy":
        exe = shutil.which("agy") or os.path.expanduser("~/.local/bin/agy")
        if not os.access(exe, os.X_OK):
            return True, False, "MacBook 未找到 ~/.local/bin/agy"
        rc, out, _ = await run_cmd([exe, "--version"], 6.0)
        has_cfg = os.path.isdir(os.path.expanduser("~/.gemini/antigravity"))
        ok = rc == 0 and has_cfg
        ver = out.strip().splitlines()[0][:40] if out.strip() else "unknown"
        return True, ok, f"agy {ver} 已安装，本机认证目录{'就绪' if has_cfg else '缺失'}"

    if hand_id == "claude-code":
        exe = shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")
        if not os.access(exe, os.X_OK):
            return True, False, "MacBook 未安装 claude CLI"
        rc, out, err = await run_cmd([exe, "auth", "status"], 8.0)
        try:
            st = json.loads(out)
            logged = bool(st.get("loggedIn"))
        except ValueError:
            logged = rc == 0 and '"loggedIn": true' in out
        return True, logged, "MacBook claude 已登录" if logged else "MacBook claude 未登录（loggedIn=false，需用户在终端运行 claude login）"

    if hand_id == "codex":
        exe = shutil.which("codex") or os.path.expanduser("~/.local/bin/codex")
        if not os.access(exe, os.X_OK):
            return True, False, "MacBook 未安装 codex CLI"
        rc, out, err = await run_cmd([exe, "login", "status"], 8.0)
        txt = scrub_diagnostic_text((out or "") + "\n" + (err or ""))
        ok = rc == 0 and "Logged in" in txt
        return True, ok, "MacBook codex 已登录（ChatGPT 订阅有效）" if ok else f"codex 未登录：{txt[:80]}"

    if hand_id == "mika":
        st = await probe_mika_adb(runner=run_cmd)
        return st["ok"], st["ok"], st["reason"] or f"ADB 已授权设备 {st['authorized_count']} 台"

    if local_only:
        return False, False, f"local-only 模式跳过远端主机探测（{hand_id}）"

    if hand_id == "grok-build":
        rc, out, err = await run_cmd(
            [*_SSH_BASE, "home", "agent_host_15 -d nijika -- ~/.local/bin/grok --version"],
            12.0,
        )
        if rc != 0:
            return False, False, f"agent_host_15 nijika 探测失败：{scrub_diagnostic_text(err or out)[:100]}"
        ver = out.strip().splitlines()[-1][:50] if out.strip() else "ok"
        return True, True, f"agent_host_15 nijika grok.sh 与 grok ({ver}) 就绪"

    if hand_id == "t3-agent_host_15":
        rc, out, err = await run_cmd(
            [*_SSH_BASE, "home", "agent_host_15 -d nijika -u nijika -- bash -lc 'test -x ~/hands/t3-hand.sh && test -x ~/.local/bin/t3 && echo t3_wsl_ready'"],
            12.0,
        )
        if rc != 0:
            return False, False, f"agent_host_15 nijika T3 探测失败：{scrub_diagnostic_text(err or out)[:100]}"
        ok = "t3_wsl_ready" in (out or "")
        return True, ok, "agent_host_15 nijika 常驻 T3 服务与 t3-hand.sh 就绪" if ok else f"agent_host_15 T3 未就绪：{scrub_diagnostic_text(err or out)[:80]}"

    if hand_id == "cursor-cloud_server":
        rc, out, err = await run_cmd([*_SSH_BASE, "cloud_server", "~/.local/bin/agent status"], 10.0)
        if rc == 255:
            return False, False, "SSH 连不上 cloud_server"
        txt = scrub_diagnostic_text(out or err)
        ok = rc == 0 and "Logged in" in txt
        return True, ok, txt.splitlines()[-1][:120] if txt else "cloud_server agent status 无输出"

    if hand_id == "dsh":
        cmd = (
            "test -x ~/Services/deepseek-harness/node_modules/.bin/dsh && "
            "test -d ~/Services/deepseek-harness/home && echo dsh_macmini_ready"
        )
        rc, out, err = await run_cmd([*_SSH_BASE, "workstation_4", cmd], 10.0)
        if rc == 255:
            return False, False, "SSH 连不上 workstation_3"
        ok = rc == 0 and "dsh_macmini_ready" in out
        return True, ok, "workstation_3 deepseek-harness 已安装且凭据目录就绪" if ok else f"workstation_3 dsh 未就绪：{scrub_diagnostic_text(err or out)[:80]}"

    if hand_id == "workstation_4-shop":
        rc, out, err = await run_cmd(
            [*_SSH_BASE, "workstation_4", '"$HOME/Library/Application Support/MercariRestockManager/manage" dsh-executor-status'],
            10.0,
        )
        if rc == 255:
            return False, False, "SSH 连不上 workstation_3"
        txt = scrub_diagnostic_text(out or err)
        ok = rc == 0 and "operator_mode=" in txt
        line = next((ln for ln in txt.splitlines() if "operator_mode=" in ln), txt[:100])
        return True, ok, f"MercariRestockManager 在线（{line[:100]}）" if ok else f"煤炉服务异常：{txt[:100]}"

    if hand_id == "colab":
        budget = await check_colab_budget(conn)
        rc, out, err = await run_cmd(
            [*_SSH_BASE, "cloud_server", "test -x ~/services/colab-h3/h3ctl && test -x ~/.local/bin/colab && ls -1 ~/.config/colab-cli/accounts/*/token.json 2>/dev/null | wc -l"],
            10.0,
        )
        if rc == 255:
            return False, False, "SSH 连不上 cloud_server"
        try:
            acct_cnt = int(out.strip().splitlines()[-1].strip())
        except (ValueError, IndexError):
            acct_cnt = 0
        ok = rc == 0 and acct_cnt > 0 and budget["ok"]
        return True, ok, f"cloud_server h3ctl 就绪，已登录账号 {acct_cnt} 个，可用总余额 {budget['total_cu']} CU"

    return False, False, f"未定义 {hand_id} 的专用探针"


async def check_all_hands(
    conn: asyncpg.Connection,
    *,
    local_only: bool = False,
    probe_runner: Callable[[list[str], float], Awaitable[tuple[int, str, str]]] | None = None,
) -> dict[str, Any]:
    """对 hands 全表执行连通性、中台路由、modes 规范与真实登录态核查，返回脱敏 JSON 诊断结构。"""
    run_cmd = probe_runner or _default_proc_runner
    raw_rows = await conn.fetch("SELECT * FROM hands ORDER BY id")
    hub_info = await _fetch_hub_routing(local_only, run_cmd)
    dispatch_types: dict[str, dict[str, str]] = hub_info.get("dispatch_types") or {}
    live_workers: dict[str, bool] = hub_info.get("workers") or {}

    diagnostics: list[dict[str, Any]] = []
    for r in raw_rows:
        hid = r["id"]
        modes_valid, mode_errors = validate_hand_modes(r["modes"])
        parsed_modes = _modes(r["modes"])
        host_ok, auth_ok, detail = await _probe_single_hand_auth(hid, conn, local_only, run_cmd)

        routed_modes: list[str] = []
        missing_routes: list[str] = []
        worker_online = False
        for m in parsed_modes:
            ev_type = f"butler.dispatch.{m['hub']}" if m["hub"] != "cursor" else "butler.dispatch.cursor"
            route = dispatch_types.get(ev_type) or (dispatch_types.get("butler.dispatch") if m["hub"] == "cursor" else None)
            if route:
                routed_modes.append(m["mode"])
                if live_workers.get(route.get("worker", ""), False):
                    worker_online = True
            else:
                missing_routes.append(m["hub"])

        hub_routed = bool(parsed_modes) and not missing_routes
        ready = bool(modes_valid and host_ok and auth_ok and (hub_routed or local_only))
        diagnostics.append({
            "id": hid,
            "name": r["name"],
            "kind": r["kind"],
            "host": r["host"],
            "quota": r["quota"],
            "enabled": bool(r["enabled"]),
            "modes": [f"{m['mode']}:{m['level']}" for m in parsed_modes],
            "modes_ok": modes_valid,
            "mode_errors": mode_errors,
            "host_reachable": host_ok,
            "hub_routed": hub_routed,
            "missing_hub_routes": missing_routes,
            "worker_online": worker_online,
            "auth_ready": auth_ok,
            "ready": ready,
            "honest_enabled": (not r["enabled"]) or auth_ok or local_only,
            "note": r["note"],
            "detail": detail,
        })

    total = len(diagnostics)
    enabled_cnt = sum(1 for d in diagnostics if d["enabled"])
    modes_cnt = sum(1 for d in diagnostics if d["modes"])
    gate_cnt = sum(1 for d in diagnostics if d["modes_ok"])
    auth_cnt = sum(1 for d in diagnostics if d["auth_ready"])
    honest = all(d["honest_enabled"] for d in diagnostics)

    report = {
        "ok": modes_cnt == total and gate_cnt == total and honest,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "local_only": local_only,
        "hub": {"reachable": bool(hub_info.get("ok")), "workers": live_workers},
        "summary": {
            "total": total,
            "enabled": enabled_cnt,
            "modes_defined": modes_cnt,
            "third_gate_ok": gate_cnt,
            "auth_ready": auth_cnt,
            "honest_alignment": honest,
        },
        "hands": diagnostics,
    }
    return _scrub_obj(report)
