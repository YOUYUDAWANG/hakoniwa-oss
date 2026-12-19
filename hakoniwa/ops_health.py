"""箱庭自身外部能力的故障信号。

调用方在成功 / 失败时记一笔。连续失败达到阈值后 open_since 有值，算「开着的故障」；
成功则清掉。界面和虹夏读 list_open，不再把长期坏着的东西叫「暂时」。

阈值：连续失败 ≥ OPEN_AFTER_FAILS，或首次失败后超过 OPEN_AFTER 仍没成功。

KNOWN 里只列真的接了信号的（2026-11-15 审查：原来列了六项，只有汇率在记，虹夏的工具说明却写着曲库、邮件、模型网关也有）。
要加一项：先让调用方记成功和失败，再加进 KNOWN。
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

import asyncpg

from . import viewer

log = logging.getLogger("hakoniwa.ops_health")

OPEN_AFTER_FAILS = 2
OPEN_AFTER = timedelta(minutes=30)
KNOWN: dict[str, str] = {
    "fx": "公开汇率",              # fx.py
    "mail": "邮件",                # mail.sync_and_extract：有账号没收成
    "calendar": "日历",            # cli.mail_sync -> gcal.sync：日历同步异常
    "model": "模型网关",           # brain/llm.py 的 LLM.chat
    "image": "生图模型",           # space_wallpaper.py 的生图/图生图调用
    "insight": "思考层",           # cli.insight_sync：Hindsight 同步、抽取与常驻洞察上游健康
    "deploy_drift": "上线对账",    # release_watch.reconcile：线上版本、GitHub main、发布仓对不上，或上线回报被拒收、部署没收拾干净
    "watch_sub": "盯梢巡检",       # cli.watch_once：停滞清扫、上线对账或探针异常
    "voice": "声纹",               # cli.voice_sync：每小时声纹同步与坏块检测
    "s10_phone_guard": "手机守护", # cli.watch_once -> probe_s10_phone_guard：无模型探测 S10 隧道与守护单元
}
OK_EVERY = 600.0   # note()：一直成功时最多隔这么久写一次库，不是每次调用都写

_pool: asyncpg.Pool | None = None
_noted: dict[str, tuple[bool, float]] = {}   # 这个进程里每个信号上次记的是成功还是失败、什么时候记的（time.monotonic）


def bind_pool(pool: asyncpg.Pool | None) -> None:
    """服务进程和定时命令起来时绑一次：调用方手里没有连接（比如模型客户端）时，note() 用这个池写。"""
    global _pool
    _pool = pool
    _noted.clear()


def get_pool() -> asyncpg.Pool | None:
    """读取当前进程绑定的连接池（供 brain/llm.py 记账复用，不跨模块摸私有变量 _pool）。"""
    return _pool


async def note(key: str, ok: bool, error: str = "", *, pool: asyncpg.Pool | None = None) -> None:
    """记一次成功或失败，不拖慢调用方：失败每次都记；成功只在上一次是失败、或者距上次记录超过 OK_EVERY 秒时才写库。
    没绑池（测试、一次性脚本）就什么都不做；写库出错只记日志，不影响调用方。"""
    use = pool or _pool
    if use is None or not viewer.writes_allowed():
        return
    last = _noted.get(key)
    now = time.monotonic()
    if ok and last is not None and last[0] and now - last[1] < OK_EVERY:
        return
    try:
        async with use.acquire() as conn:
            if not ok:
                await record_fail(conn, key, error)
            else:
                if last is None:   # 这个进程第一次成功：库里已经是成功、而且刚记过，就不再写
                    fresh = await conn.fetchval(
                        "SELECT ok AND updated_at > now() - make_interval(secs => $2) FROM ops_health WHERE key=$1", key, OK_EVERY)
                    if fresh:
                        _noted[key] = (True, now)
                        return
                await record_ok(conn, key)
        _noted[key] = (ok, now)
    except Exception:  # noqa: BLE001 — 故障信号写不进去，不能让收信或模型调用跟着失败
        log.warning("故障信号写入失败：%s", key, exc_info=True)


def _aware(now: datetime | None) -> datetime:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current


def _label(key: str, label: str | None) -> str:
    return (label or "").strip() or KNOWN.get(key, key)


async def record_ok(
    conn: asyncpg.Connection,
    key: str,
    *,
    label: str | None = None,
    detail: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """记一次成功。清掉失败计数和开着的故障。"""
    moment = _aware(now)
    name = _label(key, label)
    blob = json.dumps(detail or {}, ensure_ascii=False)
    row = await conn.fetchrow(
        """INSERT INTO ops_health(key, label, ok, fails, last_ok_at, last_error, detail, open_since, updated_at)
           VALUES ($1, $2, true, 0, $3, '', $4::jsonb, NULL, $3)
           ON CONFLICT (key) DO UPDATE SET
             label = EXCLUDED.label,
             ok = true,
             fails = 0,
             last_ok_at = EXCLUDED.last_ok_at,
             last_error = '',
             detail = EXCLUDED.detail,
             open_since = NULL,
             updated_at = EXCLUDED.updated_at
           RETURNING key, label, ok, fails, last_ok_at, last_fail_at, last_error, open_since""",
        key,
        name,
        moment,
        blob,
    )
    return _public(row)


async def record_fail(
    conn: asyncpg.Connection,
    key: str,
    error: str,
    *,
    label: str | None = None,
    detail: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """记一次失败。达到阈值就打开故障。"""
    moment = _aware(now)
    name = _label(key, label)
    err = (error or "").strip()[:400] or "失败"
    blob = json.dumps(detail or {}, ensure_ascii=False)
    existing = await conn.fetchrow(
        "SELECT fails, open_since, last_fail_at FROM ops_health WHERE key=$1",
        key,
    )
    fails = int(existing["fails"] if existing else 0) + 1
    open_since = existing["open_since"] if existing else None
    first_fail = existing["last_fail_at"] if existing and existing["fails"] else None
    if open_since is None:
        if fails >= OPEN_AFTER_FAILS:
            open_since = moment
        elif first_fail is not None and moment - _aware(first_fail) >= OPEN_AFTER:
            open_since = moment
        elif fails == 1 and OPEN_AFTER_FAILS <= 1:
            open_since = moment
    row = await conn.fetchrow(
        """INSERT INTO ops_health(key, label, ok, fails, last_fail_at, last_error, detail, open_since, updated_at)
           VALUES ($1, $2, false, $3, $4, $5, $6::jsonb, $7, $4)
           ON CONFLICT (key) DO UPDATE SET
             label = EXCLUDED.label,
             ok = false,
             fails = EXCLUDED.fails,
             last_fail_at = EXCLUDED.last_fail_at,
             last_error = EXCLUDED.last_error,
             detail = EXCLUDED.detail,
             open_since = COALESCE(ops_health.open_since, EXCLUDED.open_since),
             updated_at = EXCLUDED.updated_at
           RETURNING key, label, ok, fails, last_ok_at, last_fail_at, last_error, open_since""",
        key,
        name,
        fails,
        moment,
        err,
        blob,
        open_since,
    )
    if row and row["open_since"] is not None and (existing is None or existing["open_since"] is None):
        log.warning("ops_health open: %s (%s) fails=%s error=%s", key, name, fails, err)
    return _public(row)


async def list_open(conn: asyncpg.Connection, *, limit: int = 20) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """SELECT key, label, ok, fails, last_ok_at, last_fail_at, last_error, open_since, updated_at
           FROM ops_health
           WHERE open_since IS NOT NULL
           ORDER BY open_since ASC
           LIMIT $1""",
        max(1, min(int(limit), 50)),
    )
    return [_public(r) for r in rows]


async def list_all(conn: asyncpg.Connection, *, limit: int = 40) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """SELECT key, label, ok, fails, last_ok_at, last_fail_at, last_error, open_since, updated_at
           FROM ops_health
           ORDER BY (open_since IS NULL), open_since ASC NULLS LAST, key
           LIMIT $1""",
        max(1, min(int(limit), 100)),
    )
    return [_public(r) for r in rows]


async def get(conn: asyncpg.Connection, key: str) -> dict[str, Any] | None:
    row = await conn.fetchrow(
        """SELECT key, label, ok, fails, last_ok_at, last_fail_at, last_error, open_since, updated_at
           FROM ops_health WHERE key=$1""",
        key,
    )
    return _public(row) if row else None


def _public(row: asyncpg.Record | None) -> dict[str, Any]:
    if row is None:
        return {}
    def _iso(v: Any) -> str | None:
        if v is None:
            return None
        if isinstance(v, datetime):
            return _aware(v).isoformat()
        return str(v)
    return {
        "key": row["key"],
        "label": row["label"],
        "ok": bool(row["ok"]),
        "fails": int(row["fails"] or 0),
        "last_ok_at": _iso(row["last_ok_at"]),
        "last_fail_at": _iso(row["last_fail_at"]),
        "last_error": row["last_error"] or "",
        "open_since": _iso(row["open_since"]),
        "open": row["open_since"] is not None,
        "updated_at": _iso(row["updated_at"]) if "updated_at" in row.keys() else None,
    }


def _probe_s10_local_sync(tunnel_url: str = "http://127.0.0.1:19080/") -> dict[str, Any]:
    """只读探测本机 s10-phone-guard systemd 单元与 19080 隧道（零模型调用）。"""
    if not shutil.which("systemctl"):
        return {"skipped": "no_systemctl"}
    try:
        cp = subprocess.run(
            [
                "systemctl", "--user", "show", "s10-phone-guard.service",
                "-p", "LoadState", "-p", "Result", "-p", "ExecMainStatus", "-p", "ActiveState",
            ],
            capture_output=True, text=True, timeout=5,
        )
    except Exception as exc:  # noqa: BLE001 — systemctl 存在但调用异常是真实故障，不再伪装 skipped
        return {"skipped": "", "ok": False, "error": f"探测 s10-phone-guard 时 systemctl 异常：{type(exc).__name__}: {str(exc)[:120]}"}
    if cp.returncode != 0:
        err_out = (cp.stderr or cp.stdout or "").strip()[:120]
        return {"skipped": "", "ok": False, "error": f"systemctl --user show 失败（exit {cp.returncode}）：{err_out or '无输出'}"}
    props: dict[str, str] = {}
    for ln in (cp.stdout or "").splitlines():
        if "=" in ln:
            k, v = ln.split("=", 1)
            props[k.strip()] = v.strip()
    if props.get("LoadState") != "loaded":
        return {"skipped": "unit_not_loaded"}

    http_code = 0
    http_err = ""
    try:
        req = urllib.request.Request(tunnel_url, method="HEAD")
        with urllib.request.urlopen(req, timeout=3) as resp:
            http_code = int(getattr(resp, "status", 200) or 200)
    except urllib.error.HTTPError as exc:
        # 401/403/405 等说明 19080 WebDAV 隧道本身是通的
        http_code = int(exc.code or 200)
    except Exception as exc:  # noqa: BLE001
        http_err = f"{type(exc).__name__}: {str(exc)[:120]}"

    tunnel_ok = http_code > 0
    unit_result = props.get("Result", "")
    exit_code = props.get("ExecMainStatus", "")
    ok = tunnel_ok and unit_result in ("success", "")
    err = ""
    if not tunnel_ok:
        err = f"19080 手机隧道不通（{http_err or 'no_response'}），单元最近结果={unit_result or 'unknown'}"
    elif unit_result not in ("success", ""):
        err = f"s10-phone-guard 最近一次运行异常（Result={unit_result}, ExecMainStatus={exit_code}）"
    return {
        "skipped": "",
        "ok": ok,
        "tunnel_ok": tunnel_ok,
        "http_code": http_code,
        "unit_result": unit_result,
        "exit_code": exit_code,
        "error": err,
    }


async def probe_s10_phone_guard(
    conn: asyncpg.Connection,
    *,
    probe_fn: Any = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """把 S10 手机守护巡检下沉为无模型健康探针，挂在 watch_once 每 10 分钟写入 ops_health。"""
    res = probe_fn() if probe_fn is not None else await asyncio.to_thread(_probe_s10_local_sync)
    if res.get("skipped"):
        return {"skipped": res["skipped"]}
    prev = await get(conn, "s10_phone_guard")
    was_open = bool(prev and prev.get("open"))
    detail = {
        "tunnel_ok": bool(res.get("tunnel_ok")),
        "http_code": int(res.get("http_code") or 0),
        "unit_result": str(res.get("unit_result") or ""),
        "exit_code": str(res.get("exit_code") or ""),
    }
    if res.get("ok"):
        cur = await record_ok(conn, "s10_phone_guard", detail=detail, now=now)
        transition = "recovered" if was_open else "steady_ok"
    else:
        cur = await record_fail(conn, "s10_phone_guard", str(res.get("error") or "手机守护异常"), detail=detail, now=now)
        transition = "opened" if (not was_open and cur.get("open")) else "steady_fail"
    return {"ok": bool(cur.get("ok")), "open": bool(cur.get("open")), "transition": transition, "detail": detail}
