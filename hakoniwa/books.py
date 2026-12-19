"""箱庭电子书能力（Z-Library 下载与微信读书推送，2026-11-29）。

薄封装 heartleo/zlib 单文件 CLI（移动端 EAPI + 微信读书书架导入）：
- 复用箱庭统一权限闸门（auth.require(who, "books")，账号绑定/解绑仅限本人）；
- 不自造 Z-Library 协议、镜像探测、ISBN 写入与微信读书上传轮子；
- 不落明文密码到日志、库或代码仓；Cookie 导入经 0600 临时文件完成后立即销毁；
- 微信读书网页扫码实时将 CLI 半块字符二维码还原为清晰 SVG，轮询完成认证；
- 所有下载与推送历史写入 Postgres `book_downloads`，同书支持本地复用省日配额。
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import hashlib
from html import escape as html_escape
from html.parser import HTMLParser
import io
import json
import logging
import os
import posixpath
import re
import shutil
import struct
import tempfile
import time
import unicodedata
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse
from xml.etree import ElementTree

import asyncpg

from . import auth, books_events, books_providers, clock
from .book_media import extract_pdf_pages, extract_pdf_single_page_text, first_cbz_cover, first_pdf_page_cover, parse_series_hint, series_sort_key
from .config import Settings, get_settings
from .seal import Sealer

log = logging.getLogger("hakoniwa.books")

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_BOOK_REF_RE = re.compile(r"^[0-9]{1,20}:[A-Za-z0-9_-]{3,32}$")
_PREFERRED_DOMAINS = (
    "https://z-lib.gd",
    "https://z-lib.by",
    "https://z-library.ec",
    "https://z-lib.gl",
    "https://z-library.qa",
)
_QR_CHARS = frozenset({"█", "▀", "▄", " "})
_WEREAD_EXTS = frozenset({"epub", "pdf", "mobi", "azw3", "txt"})
UPLOAD_EXTS = _WEREAD_EXTS | {"fb2", "cbz"}   # 本地导入收的格式：微信读书能收的 + foliate-js 能读的 FB2 / CBZ
UPLOAD_MAX_BYTES = 200 * 1024 * 1024
_CBZ_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".bmp")
READABLE_EXTS = frozenset({"epub", "pdf", "mobi", "azw3", "fb2", "cbz", "txt"})   # 原生/流式直读格式（含 PDF.js/PDFKit 与 CBZ）
MEDIA_TYPES = {
    "epub": "application/epub+zip", "pdf": "application/pdf", "mobi": "application/x-mobipocket-ebook",
    "azw3": "application/vnd.amazon.ebook", "txt": "text/plain; charset=utf-8", "fb2": "application/x-fictionbook+xml",
    "cbz": "application/vnd.comicbook+zip",
}


class BooksError(Exception):
    pass


class BooksUnavailable(BooksError):
    pass


class BooksAuthRequired(BooksError):
    pass


class BooksNotFound(BooksError):
    pass


def _mask_secret(text: str, secret: str) -> str:
    if not secret:
        return text
    return text.replace(secret, "***")


def books_dir(settings: Settings | None = None) -> Path:
    s = settings or get_settings()
    raw = str(getattr(s, "books_dir", "") or "~/.hakoniwa/books")
    p = Path(os.path.expanduser(raw))
    p.mkdir(parents=True, exist_ok=True)
    return p


def resolve_bin(settings: Settings | None = None) -> str:
    s = settings or get_settings()
    explicit = str(getattr(s, "zlib_bin", "") or "").strip()
    if explicit:
        ep = Path(os.path.expanduser(explicit))
        if ep.is_file() and os.access(ep, os.X_OK):
            return str(ep)
        raise BooksUnavailable(f"指定的 zlib 客户端不存在或不可执行：{explicit}")
    local_bin = Path.home() / ".local" / "bin" / "zlib"
    if local_bin.is_file() and os.access(local_bin, os.X_OK):
        return str(local_bin)
    found = shutil.which("zlib")
    if found:
        return found
    raise BooksUnavailable("服务器尚未安装 zlib 客户端（请将 heartleo/zlib 放到 ~/.local/bin/zlib）")


def _config_home(settings: Settings | None = None) -> Path:
    s = settings or get_settings()
    raw = str(getattr(s, "zlib_home_dir", "") or "").strip()
    if raw:
        p = Path(os.path.expanduser(raw))
        p.mkdir(parents=True, exist_ok=True)
        return p
    return Path.home()


def _zlib_config_dir(settings: Settings | None = None) -> Path:
    return _config_home(settings) / ".config" / "zlib"


def _cmd_env(settings: Settings | None = None) -> dict[str, str]:
    s = settings or get_settings()
    env = dict(os.environ)
    env["NO_COLOR"] = "1"
    env["CLICOLOR"] = "0"
    env["TERM"] = "dumb"
    env["ZLIB_DOWNLOAD_DIR"] = str(books_dir(s))
    raw_home = str(getattr(s, "zlib_home_dir", "") or "").strip()
    if raw_home:
        env["HOME"] = str(_config_home(s))
    return env


def _clean_text(raw: str) -> str:
    return _ANSI_RE.sub("", raw or "").strip()


async def _run_zlib(
    args: list[str],
    *,
    settings: Settings | None = None,
    timeout: float = 45.0,
    secret_mask: str = "",
) -> tuple[int, str, str]:
    binary = resolve_bin(settings)
    env = _cmd_env(settings)
    try:
        proc = await asyncio.create_subprocess_exec(
            binary,
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
    except FileNotFoundError as exc:
        raise BooksUnavailable("服务器尚未安装 zlib 客户端") from exc
    except OSError as exc:
        raise BooksUnavailable(f"无法启动 zlib 客户端：{exc}") from exc

    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except (TimeoutError, asyncio.CancelledError) as exc:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.communicate()
        if isinstance(exc, TimeoutError):
            raise BooksUnavailable(f"zlib 命令执行超时（>{int(timeout)} 秒）") from exc
        raise

    stdout = _mask_secret(out_b.decode("utf-8", errors="replace"), secret_mask)
    stderr = _mask_secret(err_b.decode("utf-8", errors="replace"), secret_mask)
    return int(proc.returncode or 0), stdout, stderr


def _parse_json_stdout(stdout: str, stderr: str, *, context: str) -> Any:
    text = _clean_text(stdout)
    if not text:
        err = _clean_text(stderr)
        raise BooksError(err or f"{context}没有返回数据")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        for line in reversed(text.splitlines()):
            s = line.strip()
            if s.startswith(("{", "[")):
                try:
                    return json.loads(s)
                except json.JSONDecodeError:
                    continue
        err = _clean_text(stderr)
        raise BooksError(err or f"{context}返回格式异常")


def _raise_for_rc(rc: int, stderr: str, stdout: str = "", *, action: str = "操作") -> None:
    if rc == 0:
        return
    msg = _clean_text(stderr) or _clean_text(stdout) or f"{action}失败（退出码 {rc}）"
    if rc == 3:
        raise BooksAuthRequired(msg)
    if rc == 4:
        raise BooksUnavailable(msg)
    raise BooksError(msg)


def parse_halfblock_qr_svg(raw_lines: list[str]) -> str:
    """将 zlib weread login 输出的 UTF-8 半块字符（█▀▄ ）还原为高清矢量 SVG。"""
    cleaned: list[str] = []
    for line in raw_lines:
        plain = _ANSI_RE.sub("", line).rstrip("\r\n")
        if not plain:
            continue
        if any(ch in ("█", "▀", "▄") for ch in plain) and all(ch in _QR_CHARS for ch in plain):
            cleaned.append(plain)
    if len(cleaned) < 8:
        raise BooksError("未能解析到完整的微信读书登录二维码")

    width = max(len(r) for r in cleaned)
    pixels: list[list[bool]] = []
    for line in cleaned:
        padded = line.ljust(width)
        top_row: list[bool] = []
        bot_row: list[bool] = []
        for ch in padded:
            top_row.append(ch in ("█", "▀"))
            bot_row.append(ch in ("█", "▄"))
        pixels.append(top_row)
        pixels.append(bot_row)

    xs = [x for row in pixels for x, v in enumerate(row) if v]
    ys = [y for y, row in enumerate(pixels) if any(row)]
    if not xs or not ys:
        raise BooksError("二维码内容为空")
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    quiet = 3
    w = (max_x - min_x + 1) + quiet * 2
    h = (max_y - min_y + 1) + quiet * 2

    rects: list[str] = []
    for y in range(min_y, max_y + 1):
        row = pixels[y]
        x = min_x
        while x <= max_x:
            if not row[x]:
                x += 1
                continue
            start = x
            while x <= max_x and row[x]:
                x += 1
            rects.append(f'<rect x="{start - min_x + quiet}" y="{y - min_y + quiet}" width="{x - start}" height="1"/>')

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
        f'width="240" height="240" shape-rendering="crispEdges">'
        f'<rect width="{w}" height="{h}" fill="#ffffff"/>'
        f'<g fill="#111111">{"".join(rects)}</g></svg>'
    )


def _normalize_cookies_to_netscape(raw: str, domain: str) -> str:
    """支持标准 Netscape cookies.txt，也兼容直接粘贴 `remix_userid=..; remix_userkey=..` 简写。"""
    text = (raw or "").strip()
    if not text:
        raise BooksError("Cookie 内容不能为空")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if any("\t" in ln and not ln.lstrip().startswith("#") for ln in lines):
        return text if text.endswith("\n") else text + "\n"

    host = (urlparse(domain).hostname or "").strip().lower()
    if not host:
        raise BooksError("请先提供有效的 Z-Library 域名")

    pairs: list[tuple[str, str]] = []
    for chunk in re.split(r"[;\r\n]+", text):
        part = chunk.strip()
        if not part or part.startswith("#") or "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip()
        v = v.strip()
        if k and v:
            pairs.append((k, v))
    if not pairs:
        raise BooksError("没认出有效 Cookie（可粘贴浏览器导出的 cookies.txt，或 remix_userid=...; remix_userkey=...）")

    expiry = int(time.time()) + 365 * 86400
    out = ["# Netscape HTTP Cookie File"]
    for k, v in pairs:
        out.append(f"{host}\tFALSE\t/\tTRUE\t{expiry}\t{k}\t{v}")
    return "\n".join(out) + "\n"


def _read_session_meta(settings: Settings | None = None) -> dict[str, Any]:
    cfg_dir = _zlib_config_dir(settings)
    sess_file = cfg_dir / "session.json"
    weread_file = cfg_dir / "weread.json"
    zlib_domain = ""
    zlib_has_session = False
    if sess_file.is_file():
        try:
            data = json.loads(sess_file.read_text(encoding="utf-8"))
            zlib_domain = str(data.get("domain") or "").strip()
            cookies = data.get("cookies")
            zlib_has_session = bool(cookies)
        except (OSError, json.JSONDecodeError):
            zlib_has_session = False
    weread_has_session = False
    weread_name = ""
    weread_vid = ""
    if weread_file.is_file():
        try:
            wdata = json.loads(weread_file.read_text(encoding="utf-8"))
            weread_vid = str(wdata.get("vid") or "").strip()
            weread_name = str(wdata.get("name") or "").strip()
            weread_has_session = bool(weread_vid and wdata.get("access_token"))
        except (OSError, json.JSONDecodeError):
            weread_has_session = False
    return {
        "zlib_has_session": zlib_has_session,
        "zlib_domain": zlib_domain,
        "weread_has_session": weread_has_session,
        "weread_vid": weread_vid,
        "weread_name": weread_name,
    }


async def doctor(settings: Settings | None = None) -> list[dict[str, Any]]:
    rc, stdout, stderr = await _run_zlib(["doctor", "--json"], settings=settings, timeout=25.0)
    if rc == 0:
        data = _parse_json_stdout(stdout, stderr, context="检测可用域名")
        return data if isinstance(data, list) else []
    if rc == 4:
        return []
    _raise_for_rc(rc, stderr, stdout, action="检测可用域名")
    return []


async def pick_domain(settings: Settings | None = None, preferred: str = "") -> str:
    raw = (preferred or "").strip().rstrip("/")
    if raw:
        if not raw.startswith(("http://", "https://")):
            raw = "https://" + raw
        return raw
    meta = _read_session_meta(settings)
    if meta["zlib_domain"]:
        return meta["zlib_domain"]
    domains = await doctor(settings)
    healthy = [str(d.get("domain") or "").rstrip("/") for d in domains if isinstance(d, dict) and d.get("domain")]
    for cand in _PREFERRED_DOMAINS:
        if cand in healthy:
            return cand
    if healthy:
        return healthy[0]
    raise BooksUnavailable("当前没有探测到可用的 Z-Library 镜像域名，请稍后重试或手动填写镜像地址")


async def zlib_profile(settings: Settings | None = None) -> dict[str, Any]:
    rc, stdout, stderr = await _run_zlib(["profile", "--json"], settings=settings, timeout=20.0)
    _raise_for_rc(rc, stderr, stdout, action="读取 Z-Library 账号信息")
    data = _parse_json_stdout(stdout, stderr, context="读取 Z-Library 账号信息")
    return data if isinstance(data, dict) else {}


async def weread_whoami(settings: Settings | None = None) -> dict[str, Any]:
    rc, stdout, stderr = await _run_zlib(["weread", "whoami", "--json"], settings=settings, timeout=20.0)
    _raise_for_rc(rc, stderr, stdout, action="读取微信读书账号")
    data = _parse_json_stdout(stdout, stderr, context="读取微信读书账号")
    return data if isinstance(data, dict) else {}


async def status_snapshot(settings: Settings | None = None, *, live: bool = True) -> dict[str, Any]:
    """返回 Z-Library 与微信读书的真实连接与配额状态；读不到就标明，不编造正常。"""
    sampled_at = clock.now(settings.timezone if settings else None).isoformat()
    try:
        bin_path = resolve_bin(settings)
    except BooksUnavailable as exc:
        return {
            "ok": True,
            "installed": False,
            "error": str(exc),
            "sampled_at": sampled_at,
            "zlibrary": {"connected": False, "error": str(exc)},
            "weread": {"connected": False, "error": str(exc)},
        }

    meta = _read_session_meta(settings)
    z_info: dict[str, Any] = {
        "connected": False,
        "domain": meta["zlib_domain"],
        "email": "",
        "name": "",
        "daily_remaining": None,
        "daily_allowed": None,
        "daily_amount": None,
        "quota_known": False,
        "error": "",
    }
    w_info: dict[str, Any] = {
        "connected": meta["weread_has_session"],
        "vid": meta["weread_vid"],
        "name": meta["weread_name"],
        "error": "",
    }

    if meta["zlib_has_session"]:
        if live:
            try:
                prof = await zlib_profile(settings)
                z_info.update({
                    "connected": True,
                    "email": str(prof.get("email") or ""),
                    "name": str(prof.get("name") or ""),
                    "daily_remaining": prof.get("daily_remaining"),
                    "daily_allowed": prof.get("daily_allowed"),
                    "daily_amount": prof.get("daily_amount"),
                    "quota_known": bool(prof.get("quota_known")),
                })
            except BooksAuthRequired as exc:
                z_info["connected"] = False
                z_info["error"] = f"登录态已失效，请重新登录：{exc}"
            except BooksError as exc:
                z_info["connected"] = True
                z_info["error"] = f"暂时读不到实时配额：{exc}"
        else:
            z_info["connected"] = True

    if meta["weread_has_session"] and live:
        try:
            who = await weread_whoami(settings)
            w_info["connected"] = True
            w_info["vid"] = str(who.get("vid") or meta["weread_vid"])
            w_info["name"] = str(who.get("name") or meta["weread_name"])
        except BooksAuthRequired as exc:
            w_info["connected"] = False
            w_info["error"] = f"微信读书登录已失效，请重新扫码：{exc}"
        except BooksError as exc:
            w_info["error"] = f"暂时读不到微信读书实时状态：{exc}"

    return {
        "ok": True,
        "installed": True,
        "bin": Path(bin_path).name,
        "sampled_at": sampled_at,
        "zlibrary": z_info,
        "weread": w_info,
    }


async def login_zlibrary(
    settings: Settings | None = None,
    *,
    email: str = "",
    password: str = "",
    cookies_text: str = "",
    domain: str = "",
) -> dict[str, Any]:
    if cookies_text.strip():
        target_domain = await pick_domain(settings, domain)
        netscape = _normalize_cookies_to_netscape(cookies_text, target_domain)
        fd, tmp_path = tempfile.mkstemp(prefix="hk-zlib-ck-", suffix=".txt")
        try:
            os.chmod(tmp_path, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(netscape)
            rc, stdout, stderr = await _run_zlib(
                ["login", "--cookies", tmp_path, "--domain", target_domain],
                settings=settings,
                timeout=30.0,
            )
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        _raise_for_rc(rc, stderr, stdout, action="导入 Z-Library Cookie")
    else:
        em = (email or "").strip()
        pw = password or ""
        if not em or not pw:
            raise BooksError("请填写 Z-Library 邮箱和密码，或改用 Cookie 导入")
        target_domain = await pick_domain(settings, domain)
        # zlib v0.0.16 的密码登录目前只支持 --password 传参。
        rc, stdout, stderr = await _run_zlib(
            ["login", "--domain", target_domain, "--email", em, "--password", pw],
            settings=settings,
            timeout=30.0,
            secret_mask=pw,
        )
        if rc != 0:
            raw_err = _clean_text(stderr) or _clean_text(stdout)
            if "authorization failed" in raw_err.lower():
                raise BooksAuthRequired(
                    "Z-Library 登录接口返回 Authorization failed（该站点目前对部分账号限制密码直登）；"
                    "请在浏览器登录后，把 cookies.txt 或 remix_userid=...; remix_userkey=... 粘贴到下方「Cookie 导入」即可长期使用。"
                )
            _raise_for_rc(rc, stderr, stdout, action="登录 Z-Library")

    prof = await zlib_profile(settings)
    return {
        "ok": True,
        "domain": _read_session_meta(settings)["zlib_domain"] or target_domain,
        "email": str(prof.get("email") or email.strip()),
        "name": str(prof.get("name") or ""),
        "daily_remaining": prof.get("daily_remaining"),
        "daily_allowed": prof.get("daily_allowed"),
        "quota_known": bool(prof.get("quota_known")),
    }


async def logout_zlibrary(settings: Settings | None = None) -> dict[str, Any]:
    rc, stdout, stderr = await _run_zlib(["logout"], settings=settings, timeout=15.0)
    if rc not in (0, 3):
        _raise_for_rc(rc, stderr, stdout, action="退出 Z-Library")
    return {"ok": True}


async def logout_weread(settings: Settings | None = None) -> dict[str, Any]:
    await cancel_weread_login()
    rc, stdout, stderr = await _run_zlib(["weread", "logout"], settings=settings, timeout=15.0)
    if rc not in (0, 3):
        _raise_for_rc(rc, stderr, stdout, action="退出微信读书")
    return {"ok": True}


@dataclass
class _WeReadLoginSession:
    session_id: str
    status: str = "starting"      # starting | waiting | scanned | done | expired | failed
    qr_svg: str = ""
    name: str = ""
    vid: str = ""
    error: str = ""
    created_at: float = field(default_factory=time.monotonic)
    proc: asyncio.subprocess.Process | None = None
    watcher: asyncio.Task[Any] | None = None


_WEREAD_LOGIN_LOCK = asyncio.Lock()
_WEREAD_LOGIN_SESSIONS: dict[str, _WeReadLoginSession] = {}


def _terminate_proc(proc: asyncio.subprocess.Process | None) -> None:
    if proc is not None and proc.returncode is None:
        try:
            proc.terminate()
        except ProcessLookupError:
            pass


async def cancel_weread_login(session_id: str = "") -> None:
    async with _WEREAD_LOGIN_LOCK:
        targets = (
            [_WEREAD_LOGIN_SESSIONS.pop(session_id)]
            if session_id and session_id in _WEREAD_LOGIN_SESSIONS
            else list(_WEREAD_LOGIN_SESSIONS.values())
        )
        if not session_id:
            _WEREAD_LOGIN_SESSIONS.clear()
    for sess in targets:
        _terminate_proc(sess.proc)
        if sess.watcher and not sess.watcher.done():
            sess.watcher.cancel()


async def start_weread_login(settings: Settings | None = None) -> dict[str, Any]:
    """启动非交互 `zlib weread login`，提取二维码 SVG 并后台跟踪扫码确认。"""
    await cancel_weread_login()
    binary = resolve_bin(settings)
    env = _cmd_env(settings)
    try:
        proc = await asyncio.create_subprocess_exec(
            binary,
            "weread",
            "login",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
    except OSError as exc:
        raise BooksUnavailable(f"无法启动微信读书扫码登录：{exc}") from exc

    sid = uuid.uuid4().hex[:16]
    sess = _WeReadLoginSession(session_id=sid, proc=proc)

    qr_lines: list[str] = []
    other_lines: list[str] = []
    assert proc.stdout is not None and proc.stderr is not None

    async def _read_until_qr() -> None:
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace")
            plain = _ANSI_RE.sub("", line).strip()
            if "scan this code" in plain.lower():
                break
            if any(ch in ("█", "▀", "▄") for ch in plain):
                qr_lines.append(line)
            elif plain:
                other_lines.append(plain)

    try:
        await asyncio.wait_for(_read_until_qr(), timeout=20.0)
    except TimeoutError as exc:
        _terminate_proc(proc)
        raise BooksUnavailable("获取微信读书登录二维码超时，请稍后重试") from exc

    if not qr_lines:
        err_bytes = await proc.stderr.read()
        await proc.wait()
        err_msg = _clean_text(err_bytes.decode("utf-8", errors="replace")) or " ".join(other_lines)
        raise BooksError(err_msg or "未能获取微信读书登录二维码")

    sess.qr_svg = parse_halfblock_qr_svg(qr_lines)
    sess.status = "waiting"

    async def _watch() -> None:
        stderr_chunks: list[str] = []
        stdout_tail: list[str] = []

        async def _pump_stderr() -> None:
            assert proc.stderr is not None
            while True:
                raw = await proc.stderr.readline()
                if not raw:
                    break
                txt = _clean_text(raw.decode("utf-8", errors="replace"))
                if txt:
                    stderr_chunks.append(txt)
                    if "scanned" in txt.lower() and sess.status == "waiting":
                        sess.status = "scanned"

        async def _pump_stdout() -> None:
            assert proc.stdout is not None
            while True:
                raw = await proc.stdout.readline()
                if not raw:
                    break
                txt = _clean_text(raw.decode("utf-8", errors="replace"))
                if txt:
                    stdout_tail.append(txt)

        try:
            await asyncio.wait_for(asyncio.gather(_pump_stderr(), _pump_stdout(), proc.wait()), timeout=330.0)
        except TimeoutError:
            _terminate_proc(proc)
            sess.status = "expired"
            sess.error = "二维码已超时，请重新获取"
            return
        except asyncio.CancelledError:
            _terminate_proc(proc)
            raise

        if proc.returncode == 0:
            try:
                who = await weread_whoami(settings)
                sess.name = str(who.get("name") or "")
                sess.vid = str(who.get("vid") or "")
            except BooksError:
                meta = _read_session_meta(settings)
                sess.name = meta["weread_name"]
                sess.vid = meta["weread_vid"]
            sess.status = "done"
        else:
            err = " ".join(stderr_chunks + stdout_tail).strip()
            low = err.lower()
            if "expired" in low or "timeout" in low:
                sess.status = "expired"
                sess.error = "二维码已过期，请重新获取"
            elif "declined" in low or "cancel" in low:
                sess.status = "failed"
                sess.error = "已在手机取消登录"
            else:
                sess.status = "failed"
                sess.error = err or f"微信读书登录未完成（退出码 {proc.returncode}）"

    sess.watcher = asyncio.create_task(_watch())
    async with _WEREAD_LOGIN_LOCK:
        _WEREAD_LOGIN_SESSIONS[sid] = sess
    return {
        "ok": True,
        "session_id": sid,
        "status": sess.status,
        "qr_svg": sess.qr_svg,
    }


async def poll_weread_login(session_id: str) -> dict[str, Any]:
    async with _WEREAD_LOGIN_LOCK:
        sess = _WEREAD_LOGIN_SESSIONS.get(session_id)
    if sess is None:
        return {"ok": False, "status": "gone", "error": "扫码会话已结束，请重新发起"}
    return {
        "ok": True,
        "session_id": sess.session_id,
        "status": sess.status,
        "name": sess.name,
        "vid": sess.vid,
        "error": sess.error,
    }


def _normalize_book_item(b: dict[str, Any]) -> dict[str, Any]:
    raw_id = str(b.get("id") or "").strip()
    raw_hash = str(b.get("hash") or "").strip()
    ref = raw_id if ":" in raw_id else (f"{raw_id}:{raw_hash}" if raw_id and raw_hash else raw_id)
    authors_raw = b.get("authors")
    if isinstance(authors_raw, list):
        authors = [str(a).strip() for a in authors_raw if str(a).strip()]
    elif isinstance(authors_raw, str) and authors_raw.strip():
        authors = [authors_raw.strip()]
    else:
        authors = []
    ext = str(b.get("extension") or "").strip().lower()
    isbn = str(b.get("isbn_13") or b.get("isbn") or b.get("isbn_10") or "").strip()
    return {
        "ref": ref,
        "title": str(b.get("name") or b.get("title") or "").strip(),
        "authors": authors,
        "authors_text": ", ".join(authors),
        "extension": ext,
        "weread_supported": ext in _WEREAD_EXTS if ext else True,
        "size": str(b.get("size") or "").strip(),
        "year": str(b.get("year") or "").strip(),
        "language": str(b.get("language") or "").strip(),
        "publisher": str(b.get("publisher") or "").strip(),
        "rating": str(b.get("rating") or "").strip(),
        "isbn": isbn,
        "cover": str(b.get("cover") or "").strip(),
    }


async def search_books(
    query: str,
    *,
    settings: Settings | None = None,
    count: int = 12,
    page: int = 1,
    ext: str = "",
    language: str = "",
    from_year: int = 0,
    to_year: int = 0,
    order: str = "",
    exact: bool = False,
) -> dict[str, Any]:
    q = (query or "").strip()
    if not q:
        raise BooksError("请输入书名、作者或 ISBN")
    args = ["search", q, "--json", "--count", str(max(1, min(int(count or 12), 50))), "--page", str(max(1, int(page or 1)))]
    for item in [x.strip().lower() for x in str(ext or "").split(",") if x.strip()]:
        args.extend(["--ext", item])
    for lang in [x.strip() for x in str(language or "").split(",") if x.strip()]:
        args.extend(["--language", lang])
    if from_year and int(from_year) > 0:
        args.extend(["--from-year", str(int(from_year))])
    if to_year and int(to_year) > 0:
        args.extend(["--to-year", str(int(to_year))])
    if order and order.strip():
        args.extend(["--order", order.strip()])
    if exact:
        args.append("--exact")

    rc, stdout, stderr = await _run_zlib(args, settings=settings, timeout=35.0)
    _raise_for_rc(rc, stderr, stdout, action="搜索电子书")
    data = _parse_json_stdout(stdout, stderr, context="搜索电子书")
    raw_books = data.get("books") if isinstance(data, dict) else (data if isinstance(data, list) else [])
    items = [_normalize_book_item(b) for b in (raw_books or []) if isinstance(b, dict)]
    return {
        "ok": True,
        "query": q,
        "page": int(data.get("page") or page) if isinstance(data, dict) else page,
        "total_pages": int(data.get("total_pages") or 1) if isinstance(data, dict) else 1,
        "books": items,
    }


async def list_remote_feed(
    kind: str,
    *,
    settings: Settings | None = None,
    page: int = 1,
    ext: str = "",
) -> dict[str, Any]:
    k = (kind or "").strip().lower()
    if k == "favorites":
        args = ["favorites", "--page", str(max(1, int(page or 1))), "--json"]
    elif k == "history":
        args = ["history", "--page", str(max(1, int(page or 1))), "--json"]
        if ext.strip():
            args.extend(["--format", ext.strip().lower()])
    elif k == "recommended":
        args = ["recommended", "--json"]
    elif k == "popular":
        args = ["most-popular", "--json"]
    else:
        raise BooksError(f"不支持的列表类型：{kind}")

    rc, stdout, stderr = await _run_zlib(args, settings=settings, timeout=35.0)
    _raise_for_rc(rc, stderr, stdout, action=f"读取 Z-Library {k}")
    data = _parse_json_stdout(stdout, stderr, context=f"读取 Z-Library {k}")
    if isinstance(data, list):
        raw_items = data
        cur_page, total_pages = 1, 1
    elif isinstance(data, dict):
        raw_items = data.get("books") or data.get("items") or []
        cur_page = int(data.get("page") or page)
        total_pages = int(data.get("total_pages") or 1)
    else:
        raw_items, cur_page, total_pages = [], 1, 1
    return {
        "ok": True,
        "kind": k,
        "page": cur_page,
        "total_pages": total_pages,
        "books": [_normalize_book_item(b) for b in raw_items if isinstance(b, dict)],
    }


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(256 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _safe_book_path(raw_path: str, settings: Settings | None = None) -> Path:
    base = books_dir(settings).resolve()
    target = Path(os.path.expanduser(raw_path)).resolve()
    if not target.is_relative_to(base):
        raise BooksError("电子书路径超出箱庭书库目录")
    return target


def _parse_shelf_tags(raw: Any) -> list[str]:
    if not raw:
        return []
    try:
        arr = json.loads(str(raw))
        if isinstance(arr, list):
            return [str(x).strip() for x in arr if str(x or "").strip()][:12]
    except ValueError:
        pass
    return []


# Books from different editions may omit the first volume number, vary the
# imprint, or credit different illustrators. A hint only becomes a collection
# when the client sees two distinct volume numbers for the same work.
def _series_hint(title: str, authors: str) -> dict[str, Any] | None:
    return parse_series_hint(title, authors)


def _row_to_dict(row: Any) -> dict[str, Any]:
    fp = str(row["file_path"] or "")
    exists = bool(fp and Path(fp).is_file())
    sent_at = row["weread_sent_at"]
    created = row["created_at"]
    updated = row["updated_at"]
    cover_updated = row.get("cover_updated_at")
    has_cover = bool(cover_updated is not None) or (exists and str(row["extension"] or "").lower() in ("epub", "pdf", "cbz"))
    cover_v = f"?v={int(cover_updated.timestamp())}" if isinstance(cover_updated, datetime) else ""
    return {
        "id": int(row["id"]),
        "zlib_ref": str(row["zlib_ref"] or ""),
        "title": str(row["title"] or ""),
        "authors": str(row["authors"] or ""),
        "extension": str(row["extension"] or ""),
        "year": str(row["year"] or ""),
        "language": str(row["language"] or ""),
        "isbn": str(row["isbn"] or ""),
        "file_name": str(row["file_name"] or ""),
        "file_size": int(row["file_size"] or 0),
        "sha256": str(row["sha256"] or ""),
        "file_exists": exists,
        "download_url": f"/api/books/{int(row['id'])}/file" if exists else "",
        "weread_status": str(row["weread_status"] or "none"),
        "weread_book_id": str(row["weread_book_id"] or ""),
        "weread_error": str(row["weread_error"] or ""),
        "weread_sent_at": sent_at.isoformat() if isinstance(sent_at, datetime) else None,
        "actor": str(row["actor"] or ""),
        "created_at": created.isoformat() if isinstance(created, datetime) else None,
        "updated_at": updated.isoformat() if isinstance(updated, datetime) else None,
        "cover_url": f"/api/books/{int(row['id'])}/cover{cover_v}" if has_cover else "",
        "readable": exists and str(row["extension"] or "").lower() in READABLE_EXTS,
        "reading_status": str(row.get("reading_status") or ""),
        "shelf_tags": _parse_shelf_tags(row.get("shelf_tags_json")),
        "series": _series_hint(str(row["title"] or ""), str(row["authors"] or "")),
        "reading": _reading_summary(row),
    }


def _normalize_stored_cfi(raw: Any) -> str:
    """将历史后台听书跨章误写的残缺 ``epubcfi(/6/N!)`` 归一化为有效章节锚点 ``epubcfi(/6/N)``。"""
    s = str(raw or "").strip()
    if s.startswith("epubcfi(") and s.endswith("!)"):
        return s[:-2] + ")"
    return s


def _reading_summary(row: Any) -> dict[str, Any]:
    """书目上附带的阅读摘要。list_library 联表时才有 r_* 这几列；单查 book_downloads 的行（asyncpg Record.get 缺列给 None）全是默认值。"""
    last = row.get("r_last_read_at")
    return {
        "cfi": _normalize_stored_cfi(row.get("r_cfi")),
        "fraction": float(row.get("r_fraction") or 0),
        "chapter_title": str(row.get("r_chapter_title") or ""),
        "last_read_at": last.isoformat() if isinstance(last, datetime) else None,
        "total_seconds": int(row.get("r_total_seconds") or 0),
        "highlights_count": int(row.get("r_highlights") or 0),
    }


_LIBRARY_COLUMNS = """b.id, b.zlib_ref, b.title, b.authors, b.extension, b.year, b.language, b.isbn,
                  b.file_name, b.file_path, b.file_size, b.sha256,
                  b.weread_status, b.weread_book_id, b.weread_error, b.weread_sent_at,
                  b.actor, b.created_at, b.updated_at,
                  b.reading_status, b.shelf_tags_json, b.cover_updated_at,
                  s.cfi AS r_cfi, s.fraction AS r_fraction, s.chapter_title AS r_chapter_title,
                  s.last_read_at AS r_last_read_at, s.total_seconds AS r_total_seconds,
                  (SELECT count(*) FROM book_highlights h WHERE h.book_id = b.id) AS r_highlights"""


async def list_library(conn: asyncpg.Connection, *, limit: int = 30, sort: str = "added", offset: int = 0) -> list[dict[str, Any]]:
    """书库，每本附阅读摘要与封面地址。sort 支持 recent / added / title / progress。"""
    lim = max(1, min(int(limit or 30), 201))  # HTTP 多取一条判断还有没有下一页
    order_map = {
        "recent": "s.last_read_at DESC NULLS LAST, b.created_at DESC, b.id DESC",
        "title": "lower(b.title) ASC, b.id DESC",
        "progress": "COALESCE(s.fraction, 0) DESC, s.last_read_at DESC NULLS LAST, b.id DESC",
        "added": "b.created_at DESC, b.id DESC",
    }
    order = order_map.get(sort, order_map["added"])
    rows = await conn.fetch(
        f"""SELECT {_LIBRARY_COLUMNS}
            FROM book_downloads b LEFT JOIN book_reading_state s ON s.book_id = b.id
            ORDER BY {order}
            LIMIT $1 OFFSET $2""",
        lim, max(0, offset),
    )
    return [_row_to_dict(r) for r in rows]


async def get_library_record(conn: asyncpg.Connection, book_id: int) -> dict[str, Any] | None:
    row = await conn.fetchrow(
        f"""SELECT {_LIBRARY_COLUMNS}
            FROM book_downloads b LEFT JOIN book_reading_state s ON s.book_id = b.id
            WHERE b.id = $1""",
        int(book_id),
    )
    if row is None:
        return None
    out = _row_to_dict(row)
    out["_file_path"] = str(row["file_path"] or "")
    return out


def pick_next_volume(candidates: list[dict[str, Any]], current_book: dict[str, Any]) -> dict[str, Any] | None:
    """从同系列候选书籍中选出当前卷之后的下一可直读分卷，兼容跨格式（CBZ -> EPUB）及小数卷排序。"""
    cur_series = current_book.get("series")
    if not isinstance(cur_series, dict) or not cur_series.get("key"):
        return None
    cur_key = cur_series["key"]
    cur_sort = series_sort_key(cur_series)
    cur_id = int(current_book.get("id") or 0)
    matches = [
        b for b in candidates
        if b.get("readable") and (b.get("series") or {}).get("key") == cur_key
    ]
    matches.sort(key=lambda b: (series_sort_key(b.get("series")), int(b.get("id") or 0)))
    for b in matches:
        bid = int(b.get("id") or 0)
        if bid == cur_id:
            continue
        if series_sort_key(b.get("series")) > cur_sort:
            return {
                "id": bid,
                "title": str(b.get("title") or ""),
                "authors": str(b.get("authors") or ""),
                "extension": str(b.get("extension") or ""),
                "readable": True,
                "cover_url": str(b.get("cover_url") or ""),
                "series": b.get("series"),
            }
    return None


async def get_next_volume(conn: asyncpg.Connection, current_book: dict[str, Any]) -> dict[str, Any] | None:
    """读取同系列下一可直读卷摘要；非系列书或已到末卷返回 None。"""
    if not isinstance(current_book.get("series"), dict):
        return None
    rows = await conn.fetch(
        f"""SELECT {_LIBRARY_COLUMNS}
            FROM book_downloads b LEFT JOIN book_reading_state s ON s.book_id = b.id
            ORDER BY b.id ASC LIMIT 500"""
    )
    return pick_next_volume([_row_to_dict(r) for r in rows], current_book)


def _validate_book_file(path: Path, allowed: frozenset[str] = _WEREAD_EXTS) -> str:
    ext = path.suffix.lstrip(".").lower()
    if ext not in allowed:
        raise BooksError(f"目前可验证的电子书格式为 {' / '.join(sorted(e.upper() for e in allowed))}")
    valid = False
    try:
        with path.open("rb") as src:
            head = src.read(4096)
            if re.match(rb"\s*(?:<!doctype\s+html|<(?:html|head|body)\b)", head.removeprefix(codecs.BOM_UTF8), re.I):
                raise BooksError(f"下载返回了网页，无法作为 {ext.upper()} 使用")
            if ext == "epub":
                with zipfile.ZipFile(src) as book:
                    mime = book.getinfo("mimetype")
                    valid = (
                        mime.file_size == len(b"application/epub+zip")
                        and book.read(mime) == b"application/epub+zip"
                        and "META-INF/container.xml" in book.namelist()
                    )
            elif ext == "pdf":
                src.seek(-min(4096, path.stat().st_size), os.SEEK_END)
                valid = head.startswith(b"%PDF-") and src.read().rstrip().endswith(b"%%EOF")
            elif ext in ("mobi", "azw3"):
                valid = len(head) > 78 and head[60:68] == b"BOOKMOBI"
            elif ext == "fb2":
                valid = b"<FictionBook" in head.removeprefix(codecs.BOM_UTF8)
            elif ext == "cbz":
                with zipfile.ZipFile(src) as comic:
                    valid = any(n.lower().endswith(_CBZ_IMAGE_EXTS) for n in comic.namelist())
            else:
                encodings = ("utf-16",) if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else ("utf-8-sig", "gb18030")
                for encoding in encodings:
                    try:
                        sample = codecs.getincrementaldecoder(encoding)().decode(head)
                    except UnicodeError:
                        continue
                    if sample.strip() and all(ch.isprintable() or ch in "\r\n\t" for ch in sample):
                        valid = not re.match(r"\s*(?:<!doctype\s+html|<(?:html|head|body)\b)", sample, re.I)
                        break
    except (OSError, KeyError, RuntimeError, ValueError, zipfile.BadZipFile) as exc:
        raise BooksError(f"本地文件无法读取为有效的 {ext.upper()}") from exc
    if not valid:
        raise BooksError(f"本地文件不是有效的 {ext.upper()}")
    return ext


async def import_file_to_weread(path: Path, *, settings: Settings | None = None) -> dict[str, Any]:
    safe = _safe_book_path(str(path), settings)
    await asyncio.to_thread(_validate_book_file, safe)
    rc, stdout, stderr = await _run_zlib(
        ["weread", "import", str(safe), "--json"],
        settings=settings,
        timeout=120.0,
    )
    _raise_for_rc(rc, stderr, stdout, action="推送到微信读书")
    data = _parse_json_stdout(stdout, stderr, context="推送到微信读书")
    return data if isinstance(data, dict) else {}


async def send_library_book_to_weread(
    conn: asyncpg.Connection,
    book_id: int,
    *,
    settings: Settings | None = None,
    requested_at: datetime | None = None,
    force: bool = False,
) -> dict[str, Any]:
    error: BooksError
    async with conn.transaction():
        row = await conn.fetchrow("SELECT * FROM book_downloads WHERE id=$1 FOR UPDATE", int(book_id))
        if row is None:
            raise BooksError(f"找不到编号为 {book_id} 的已下载电子书")
        status = row["weread_status"]
        if not force and status in ("sent", "already_existed"):
            return {"ok": True, "book": _row_to_dict(row), "weread": {
                "book_id": row["weread_book_id"], "already_existed": status == "already_existed",
            }}
        if status == "failed" and row["updated_at"] >= (requested_at or await conn.fetchval("SELECT transaction_timestamp()")):
            raise BooksError(row["weread_error"])
        try:
            wr = await import_file_to_weread(Path(row["file_path"]), settings=settings)
        except BooksError as exc:
            error = exc
            await conn.execute(
                """UPDATE book_downloads SET weread_status='failed', weread_error=$2, updated_at=clock_timestamp()
                   WHERE id=$1""",
                int(book_id), str(exc)[:400],
            )
        else:
            row = await conn.fetchrow(
                """UPDATE book_downloads SET weread_status=$2, weread_book_id=$3, weread_error='',
                          weread_sent_at=clock_timestamp(), updated_at=clock_timestamp()
                   WHERE id=$1 RETURNING *""",
                int(book_id), "already_existed" if wr.get("already_existed") else "sent",
                str(wr.get("book_id") or ""),
            )
            return {"ok": True, "book": _row_to_dict(row), "weread": wr}
    raise error


async def download_book(
    conn: asyncpg.Connection,
    book_ref: str,
    *,
    actor: str,
    settings: Settings | None = None,
    send_to_weread: bool = True,
    force: bool = False,
    title_hint: str = "",
    authors_hint: str = "",
    extension_hint: str = "",
    year_hint: str = "",
    language_hint: str = "",
) -> dict[str, Any]:
    ref = (book_ref or "").strip()
    if not _BOOK_REF_RE.fullmatch(ref):
        raise BooksError("无效的书籍编号格式，请传搜索结果里的 id:hash")

    lock = await conn.fetchrow(
        """SELECT clock_timestamp() AS requested_at, key, pg_try_advisory_lock(key) AS claimed
           FROM (SELECT hashtextextended('hakoniwa:book:' || $1, 0) AS key) book_lock""", ref,
    )
    lock_key, claimed = lock["key"], lock["claimed"]
    if not claimed:
        await conn.execute("SELECT pg_advisory_lock($1)", lock_key)
    try:
        row = await conn.fetchrow(
            "SELECT * FROM book_downloads WHERE zlib_ref=$1 ORDER BY id DESC LIMIT 1", ref,
        )
        if force and claimed and row and row["created_at"] < lock["requested_at"]:
            row = None
        if row:
            try:
                path = _safe_book_path(row["file_path"], settings)
                await asyncio.to_thread(_validate_book_file, path)
            except BooksError:
                row = None
        reused = row is not None
        if row is None:
            if not claimed:
                raise BooksError("同一本书刚才的下载未完成，请再试一次")
            row = await _download_book_file(
                conn, ref, actor=actor, settings=settings, title_hint=title_hint, authors_hint=authors_hint,
                extension_hint=extension_hint, year_hint=year_hint, language_hint=language_hint,
            )
        out: dict[str, Any] = {"ok": True, "reused": reused, "book": _row_to_dict(row)}
        if send_to_weread and row["weread_status"] not in ("sent", "already_existed"):
            try:
                sent = await send_library_book_to_weread(conn, row["id"], settings=settings, requested_at=lock["requested_at"])
            except BooksError as exc:
                refreshed = await get_library_record(conn, row["id"])
                if refreshed:
                    refreshed.pop("_file_path", None)
                out.update(partial=True, book=refreshed or out["book"], warning=f"书已保存在箱庭，但推送微信读书失败：{exc}")
            else:
                out["book"] = sent["book"]
        return out
    finally:
        await conn.execute("SELECT pg_advisory_unlock($1)", lock_key)


async def _download_book_file(
    conn: asyncpg.Connection, ref: str, *, actor: str, settings: Settings | None,
    title_hint: str, authors_hint: str, extension_hint: str, year_hint: str, language_hint: str,
) -> Any:
    dest = Path(tempfile.mkdtemp(prefix="zlib-", dir=books_dir(settings).resolve()))
    try:
        rc, stdout, stderr = await _run_zlib(["download", ref, "--dir", str(dest), "--json"], settings=settings, timeout=120.0)
        _raise_for_rc(rc, stderr, stdout, action="下载电子书")
        payload = _parse_json_stdout(stdout, stderr, context="下载电子书")
        if not isinstance(payload, dict) or not payload.get("path"):
            raise BooksError("下载完成但未返回文件路径")
        saved = (dest / str(payload["path"])).resolve()
        if not saved.is_relative_to(dest) or not saved.is_file():
            raise BooksError("下载未在指定目录生成电子书文件")
        if not saved.suffix and extension_hint.lower() in _WEREAD_EXTS:
            target = saved.with_suffix("." + extension_hint.lower())
            saved.rename(target)
            saved = target
        ext = await asyncio.to_thread(_validate_book_file, saved)
        sha256 = await asyncio.to_thread(_sha256_file, saved)
        isbn_obj = payload.get("isbn")
        isbn = str((isbn_obj.get("value") if isinstance(isbn_obj, dict) else isbn_obj) or "").strip()
        size = saved.stat().st_size
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        raise

    return await conn.fetchrow(
        """INSERT INTO book_downloads(zlib_ref,title,authors,extension,year,language,isbn,
                  file_name,file_path,file_size,sha256,actor)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12) RETURNING *""",
        ref, str(payload.get("name") or title_hint or saved.stem).strip(), authors_hint.strip(),
        ext, year_hint.strip(), language_hint.strip(), isbn, saved.name, str(saved), size, sha256, actor,
    )


# ---------------------------------------------------------------------------
# 箱庭阅读（2026-12-07）：封面、阅读进度与会话、划线与想法。
# 定位一律用 foliate-js 产出的 EPUB CFI（Web 与 iOS 共用同一份 static/vendor/foliate-js），后端只存不解析。
# ---------------------------------------------------------------------------

SESSION_MERGE_GAP = timedelta(minutes=15)   # 同一本书、同一客户端 15 分钟内的连续上报并成一次阅读
SESSION_MAX_REPORT = 7200                   # 单次上报最多算 2 小时；超出视为脏数据只更新进度不记时长
HIGHLIGHT_COLORS = ("amber", "rose", "mint", "sky", "violet")
_COVER_MAX_BYTES = 12 * 1024 * 1024
_IMAGE_TYPES = {
    "image/jpeg": "jpg", "image/jpg": "jpg", "image/png": "png", "image/gif": "gif",
    "image/webp": "webp", "image/avif": "avif",
}   # 不收 SVG 封面：同源直开 SVG 能跑脚本
_EXT_MEDIA = {"jpg": "image/jpeg", "png": "image/png", "gif": "image/gif", "webp": "image/webp", "avif": "image/avif"}


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _xml(raw: bytes) -> ElementTree.Element:
    if b"<!ENTITY" in raw[:4096].upper():   # 不展开 DTD 实体（防实体膨胀）；正常 EPUB 的 OPF 不需要
        raise BooksError("EPUB 元数据含实体声明，拒绝解析")
    return ElementTree.fromstring(raw)


def _epub_opf(z: zipfile.ZipFile) -> tuple[str, ElementTree.Element] | None:
    """container.xml → OPF 的路径与解析结果；找不到返回 None（解析错误照常抛出，由调用方兜）。"""
    container = _xml(z.read("META-INF/container.xml"))
    opf_path = next((el.get("full-path") or "" for el in container.iter() if _local(el.tag) == "rootfile"), "")
    if not opf_path or opf_path not in set(z.namelist()):
        return None
    return opf_path, _xml(z.read(opf_path))


def extract_epub_meta(path: Path) -> dict[str, str]:
    """EPUB 的 dc:title / dc:creator（多位作者用「、」连）/ dc:language；取不到的项给空串。"""
    out = {"title": "", "authors": "", "language": ""}
    try:
        with zipfile.ZipFile(path) as z:
            got = _epub_opf(z)
            if got is None:
                return out
            meta = next((el for el in got[1].iter() if _local(el.tag) == "metadata"), None)
            if meta is None:
                return out

            def texts(tag: str) -> list[str]:
                return [" ".join((el.text or "").split()) for el in meta if _local(el.tag) == tag and (el.text or "").strip()]

            out["title"] = next(iter(texts("title")), "")[:300]
            out["authors"] = "、".join(dict.fromkeys(texts("creator")))[:300]
            out["language"] = next(iter(texts("language")), "")[:32]
    except (OSError, KeyError, ValueError, zipfile.BadZipFile, ElementTree.ParseError, BooksError):
        pass
    return out


def extract_epub_cover(path: Path) -> tuple[bytes, str] | None:
    """从 EPUB 里取封面图：container.xml → OPF；先认 EPUB3 properties="cover-image"，再认 EPUB2 <meta name="cover">，
    最后退到 id/href 带 cover 字样的图片条目。取不到返回 None。"""
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            got = _epub_opf(z)
            if got is None:
                return None
            opf_path, opf = got
            items = [el for el in opf.iter() if _local(el.tag) == "item"]
            by_id = {el.get("id") or "": el for el in items}

            def is_image(el: ElementTree.Element) -> bool:
                return (el.get("media-type") or "").lower() in _IMAGE_TYPES

            chosen = next((el for el in items if "cover-image" in (el.get("properties") or "").split() and is_image(el)), None)
            if chosen is None:
                meta_id = next((el.get("content") or "" for el in opf.iter()
                                if _local(el.tag) == "meta" and (el.get("name") or "").lower() == "cover"), "")
                cand = by_id.get(meta_id)
                chosen = cand if cand is not None and is_image(cand) else None
            if chosen is None:
                chosen = next((el for el in items if is_image(el)
                               and "cover" in f"{el.get('id') or ''} {el.get('href') or ''}".lower()), None)
            if chosen is None:
                return None
            base = posixpath.dirname(opf_path)
            target = posixpath.normpath(posixpath.join(base, unquote(chosen.get("href") or "")))
            if target not in names:
                return None
            info = z.getinfo(target)
            if info.file_size > _COVER_MAX_BYTES:
                return None
            return z.read(target), (chosen.get("media-type") or "").lower()
    except (OSError, KeyError, ValueError, zipfile.BadZipFile, ElementTree.ParseError, BooksError):
        return None


async def book_cover(conn: asyncpg.Connection, book_id: int, *, settings: Settings | None = None) -> tuple[Path, str]:
    """封面图的本地路径与类型。第一次从 EPUB/PDF/CBZ 抽出来存到书库的 .covers/ 下，之后直接读缓存。"""
    rec = await get_library_record(conn, book_id)
    if rec is None:
        raise BooksNotFound("找不到这本书的记录")
    cache_dir = books_dir(settings) / ".covers"
    for ext, media in _EXT_MEDIA.items():
        hit = cache_dir / f"{int(book_id)}.{ext}"
        if hit.is_file():
            return hit, media
    ext_lower = (rec.get("extension") or "").lower()
    if ext_lower not in ("epub", "pdf", "cbz"):
        raise BooksNotFound("这种格式没有可提取的封面")
    src = _safe_book_path(rec.get("_file_path") or "", settings)
    if not src.is_file():
        raise BooksNotFound("本地文件已不在磁盘上")
    extractor = extract_epub_cover if ext_lower == "epub" else (
        first_pdf_page_cover if ext_lower == "pdf" else first_cbz_cover
    )
    got = await asyncio.to_thread(extractor, src)
    if got is None:
        raise BooksNotFound("这本书里没有封面图")
    data, media = got
    ext = _IMAGE_TYPES.get(media, "jpg")
    cache_dir.mkdir(parents=True, exist_ok=True)
    out = cache_dir / f"{int(book_id)}.{ext}"
    tmp = out.with_suffix(f".{ext}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_bytes(data)
    tmp.replace(out)
    return out, _EXT_MEDIA[ext]


def _iso(v: Any) -> str | None:
    return v.isoformat() if isinstance(v, datetime) else None


_DEVICE_PREF_KEYS = frozenset({
    "font", "margin", "lineHeight", "flow", "pageTransition", "turnMode",
    "keepAwake", "letterSpacing", "paraSpacing", "customFont", "tapLookup",
    "ttsModel", "ttsVoice", "ttsRate", "ttsDualVoice", "ttsMultiVoice", "ttsDialogueVoice",
    "ttsEmotionTags", "ttsNarration", "ttsDialogue", "ttsPauseMs",
})


def _merge_client_prefs(shared_raw: Any, client_raw: Any, client: str) -> dict[str, Any]:
    try:
        shared = json.loads(shared_raw or "{}")
        if not isinstance(shared, dict):
            shared = {}
    except ValueError:
        shared = {}
    out = dict(shared)
    norm_client = str(client or "").strip().lower()[:40]
    if client_raw:
        try:
            by_client = json.loads(client_raw or "{}")
            if isinstance(by_client, dict):
                if norm_client:
                    if isinstance(by_client.get(norm_client), dict):
                        out.update(by_client[norm_client])
                else:
                    fallback = by_client.get("web") if isinstance(by_client.get("web"), dict) else next(
                        (v for v in by_client.values() if isinstance(v, dict)), None
                    )
                    if fallback:
                        out.update(fallback)
        except ValueError:
            pass
    return out


def _state_dict(row: Any, book_id: int, *, client: str = "") -> dict[str, Any]:
    if row is None:
        return {"book_id": int(book_id), "cfi": "", "fraction": 0.0, "chapter_title": "", "last_read_at": None,
                "total_seconds": 0, "prefs": {}, "updated_at": None,
                "spoiler_mode": "protect", "current_chapter_index": 0}
    prefs = _merge_client_prefs(row["prefs_json"], row.get("client_prefs_json"), client)
    spoiler = str(row.get("spoiler_mode") or "protect").strip().lower()
    if spoiler not in ("protect", "reread_open", "unlocked"):
        spoiler = "protect"
    return {"book_id": int(row["book_id"]), "cfi": _normalize_stored_cfi(row["cfi"]), "fraction": float(row["fraction"] or 0),
            "chapter_title": str(row["chapter_title"] or ""), "last_read_at": _iso(row["last_read_at"]),
            "total_seconds": int(row["total_seconds"] or 0), "prefs": prefs,
            "updated_at": _iso(row["updated_at"]),
            "spoiler_mode": spoiler,
            "current_chapter_index": max(0, int(row.get("current_chapter_index") or 0))}


def _highlight_dict(row: Any) -> dict[str, Any]:
    out = {"id": int(row["id"]), "book_id": int(row["book_id"]), "cfi": str(row["cfi"]), "quote": str(row["quote"]),
           "note": str(row["note"] or ""), "chapter_title": str(row["chapter_title"] or ""),
           "color": str(row["color"] or "amber"), "created_at": _iso(row["created_at"]), "updated_at": _iso(row["updated_at"])}
    if "title" in row.keys():
        out["book_title"] = str(row["title"] or "")
    return out


def _fraction(v: Any) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    return 0.0 if f != f else max(0.0, min(1.0, f))   # NaN → 0


async def _require_book(conn: asyncpg.Connection, book_id: int) -> dict[str, Any]:
    rec = await get_library_record(conn, book_id)
    if rec is None:
        raise BooksNotFound("找不到这本书的记录")
    rec.pop("_file_path", None)
    return rec


async def get_reading(conn: asyncpg.Connection, book_id: int, *, client: str = "") -> dict[str, Any]:
    book = await _require_book(conn, book_id)
    row = await conn.fetchrow("SELECT * FROM book_reading_state WHERE book_id=$1", int(book_id))
    hl = await conn.fetch("SELECT * FROM book_highlights WHERE book_id=$1 ORDER BY created_at DESC, id DESC", int(book_id))
    bm = await conn.fetch("SELECT * FROM book_bookmarks WHERE book_id=$1 ORDER BY fraction, id", int(book_id))
    next_vol = await get_next_volume(conn, book)
    return {"ok": True, "book": book, "state": _state_dict(row, book_id, client=client), "highlights": [_highlight_dict(r) for r in hl],
            "bookmarks": [_bookmark_dict(r) for r in bm], "next_volume": next_vol}


def _parse_client_ts(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s)
    except ValueError:
        return None


async def save_reading(
    conn: asyncpg.Connection,
    book_id: int,
    *,
    cfi: str = "",
    fraction: Any = None,
    chapter_title: str = "",
    session_seconds: Any = 0,
    client: str = "",
    prefs: Any = None,
    chapter_index: int | None = None,
    spoiler_mode: str | None = None,
    client_updated_at: Any = None,
    base_cfi: str | None = None,
    force_position: bool = False,
    now: datetime | None = None,
    sealer: Sealer | None = None,
    actor: str = "books",
) -> dict[str, Any]:
    """记进度、分端偏好、防剧透态与章节已读覆盖；支持跨端时间戳与基线 CFI 防旧离线覆盖。"""
    book = await _require_book(conn, book_id)
    at = now or clock.now()
    bid = int(book_id)
    cfi = _normalize_stored_cfi(str(cfi or "").strip()[:2000])
    norm_base_cfi = _normalize_stored_cfi(str(base_cfi).strip()[:2000]) if base_cfi is not None else None
    chapter = str(chapter_title or "").strip()[:300]
    client = str(client or "").strip().lower()[:40]
    client_ts = _parse_client_ts(client_updated_at)
    try:
        secs = int(float(session_seconds or 0))
    except (TypeError, ValueError):
        secs = 0
    counted = 1 <= secs <= SESSION_MAX_REPORT
    prefs_dict = prefs if isinstance(prefs, dict) else None
    clean_spoiler: str | None = None
    if spoiler_mode is not None:
        cand = str(spoiler_mode).strip().lower()
        if cand not in ("protect", "reread_open", "unlocked"):
            raise BooksError("spoiler_mode 只能是 protect / reread_open / unlocked")
        clean_spoiler = cand
    eff_ch: int | None = None
    if chapter_index is not None:
        try:
            parsed_ch = int(chapter_index)
            if parsed_ch >= 0:
                eff_ch = parsed_ch
        except (TypeError, ValueError):
            eff_ch = None
    elif cfi:
        m_cfi = re.match(r"epubcfi\(/6/(\d+)", cfi)
        if m_cfi:
            step = int(m_cfi.group(1))
            if step >= 2 and step % 2 == 0:
                eff_ch = max(0, (step // 2) - 1)
    position_conflict = False
    remote_state: dict[str, Any] | None = None
    async with conn.transaction():
        await conn.execute("INSERT INTO book_reading_state (book_id) VALUES ($1) ON CONFLICT DO NOTHING", bid)
        prev = await conn.fetchrow("SELECT * FROM book_reading_state WHERE book_id=$1 FOR UPDATE", bid)
        prev_ch = max(0, int(prev.get("current_chapter_index") or 0))
        prev_cfi = str(prev.get("cfi") or "")
        prev_last_read = prev.get("last_read_at")
        reported_fraction = _fraction(fraction) if fraction is not None else float(prev["fraction"] or 0)
        changes_position = (
            bool(cfi and cfi != prev_cfi)
            or (eff_ch is not None and eff_ch != prev_ch)
            or (fraction is not None and reported_fraction != float(prev["fraction"] or 0))
            or bool(chapter and chapter != (prev.get("chapter_title") or ""))
        )
        # Lock-screen listening writes a chapter/fraction without a page CFI,
        # but can still move the shared reading position.
        if changes_position and not force_position:
            if client_ts is not None and isinstance(prev_last_read, datetime):
                cmp_client = client_ts if client_ts.tzinfo else client_ts.replace(tzinfo=prev_last_read.tzinfo)
                if (prev_last_read - cmp_client).total_seconds() > 30:
                    position_conflict = True
                    remote_state = _state_dict(prev, bid, client=client)
            # 短间隔双端并读或设备时钟偏差下，仅靠 30 秒时间差会漏判；
            # 若客户端显式携带上次确认的 base_cfi，且服务端已被另一端移到别处，则判位置冲突（仍累加本次阅读时长）。
            if (
                not position_conflict
                and norm_base_cfi is not None
                and prev_cfi
                and prev_cfi != norm_base_cfi
                and cfi != prev_cfi
            ):
                position_conflict = True
                remote_state = _state_dict(prev, bid, client=client)

        prefs_json: str | None = None
        client_prefs_json: str | None = None
        if prefs_dict is not None:
            try:
                old_shared = json.loads(prev.get("prefs_json") or "{}")
                if not isinstance(old_shared, dict):
                    old_shared = {}
            except ValueError:
                old_shared = {}
            try:
                old_by_client = json.loads(prev.get("client_prefs_json") or "{}")
                if not isinstance(old_by_client, dict):
                    old_by_client = {}
            except ValueError:
                old_by_client = {}
            if client:
                shared_part = dict(old_shared)
                dev_part = dict(old_by_client.get(client) or {}) if isinstance(old_by_client.get(client), dict) else {}
                for pk, pv in prefs_dict.items():
                    if pk in _DEVICE_PREF_KEYS:
                        dev_part[pk] = pv
                    else:
                        shared_part[pk] = pv
                        dev_part.pop(pk, None)
                old_by_client[client] = dev_part
                prefs_json = json.dumps(shared_part, ensure_ascii=False, sort_keys=True)
                client_prefs_json = json.dumps(old_by_client, ensure_ascii=False, sort_keys=True)
            else:
                prefs_json = json.dumps(prefs_dict, ensure_ascii=False, sort_keys=True)
            if len(prefs_json) > 4000 or (client_prefs_json and len(client_prefs_json) > 8000):
                raise BooksError("阅读偏好太长")

        write_cfi = "" if position_conflict else cfi
        # 后台/锁屏听书跨章上报时未携带页内 CFI：按书格式推进到目标章节有效锚点，避免残缺 `!` 或退回旧章
        if not position_conflict and not write_cfi and eff_ch is not None and eff_ch != prev_ch:
            ext = str(book.get("extension") or "").lower()
            if ext == "pdf":
                write_cfi = f"pdf:{eff_ch + 1}"
            elif ext == "cbz":
                write_cfi = f"cbz:{eff_ch + 1}"
            else:
                write_cfi = f"epubcfi(/6/{(eff_ch + 1) * 2})"
        write_chapter = "" if position_conflict else chapter
        frac = float(prev["fraction"] or 0) if position_conflict else reported_fraction
        write_ch = None if position_conflict else eff_ch
        write_last_read = prev_last_read if position_conflict else at
        row = await conn.fetchrow(
            """UPDATE book_reading_state SET
                   cfi = CASE WHEN $2 <> '' THEN $2 ELSE cfi END,
                   fraction = $3,
                   chapter_title = CASE WHEN $4 <> '' OR $2 <> '' THEN $4 ELSE chapter_title END,
                   last_read_at = CASE WHEN $2 <> '' OR $5 > 0 THEN $6 ELSE last_read_at END,
                   total_seconds = total_seconds + $5,
                   prefs_json = COALESCE($7, prefs_json),
                   client_prefs_json = COALESCE($8, client_prefs_json),
                   current_chapter_index = COALESCE($9, current_chapter_index),
                   spoiler_mode = COALESCE($10, spoiler_mode),
                   client_updated_at = COALESCE($11, client_updated_at),
                   updated_at = $12
               WHERE book_id = $1 RETURNING *""",
            bid, write_cfi, frac, write_chapter, secs if counted else 0, write_last_read,
            prefs_json, client_prefs_json, write_ch, clean_spoiler, None if position_conflict else client_ts, at,
        )
        if eff_ch is not None and (cfi or counted or eff_ch == 0):
            has_cov = bool(await conn.fetchval("SELECT to_regclass('public.book_read_coverage') IS NOT NULL"))
            if has_cov:
                # 识别本书第一个正文内容章（跳过封面/扉页/版权/目录等非正文 spine 项）
                first_content_ch = 0
                has_art = bool(await conn.fetchval("SELECT to_regclass('public.book_chapter_artifacts') IS NOT NULL"))
                if has_art:
                    fc = await conn.fetchval(
                        """SELECT min(chapter_index) FROM book_chapter_artifacts
                           WHERE book_id=$1 AND COALESCE(is_content, TRUE) = TRUE""",
                        bid,
                    )
                    if fc is not None:
                        first_content_ch = int(fc)
                prev_cov = await conn.fetchrow(
                    "SELECT dwell_seconds, verified_read FROM book_read_coverage WHERE book_id=$1 AND chapter_index=$2 FOR UPDATE",
                    bid, eff_ch,
                )
                prev_dwell = int(prev_cov["dwell_seconds"] or 0) if prev_cov else 0
                new_dwell = prev_dwell + (secs if counted else 0)
                is_entry_chapter = (eff_ch == 0) or (eff_ch == first_content_ch)
                sequential_step = is_entry_chapter or (
                    eff_ch == prev_ch + 1 and bool(await conn.fetchval(
                        "SELECT COALESCE(verified_read, FALSE) FROM book_read_coverage WHERE book_id=$1 AND chapter_index=$2",
                        bid, prev_ch,
                    ))
                )
                verified = bool(prev_cov and prev_cov["verified_read"]) or new_dwell >= 20 or (sequential_step and (not prev_cov or new_dwell >= 0))
                # 跳章一瞥（跨章 >= 2 且非正文首章且停留 < 20s）绝不标 verified_read，防剧透围栏按未读跳过处理
                if not is_entry_chapter and eff_ch > prev_ch + 1 and new_dwell < 20:
                    verified = bool(prev_cov and prev_cov["verified_read"])
                await conn.execute(
                    """INSERT INTO book_read_coverage (book_id, chapter_index, max_fraction, dwell_seconds, verified_read, first_read_at, last_read_at)
                       VALUES ($1, $2, $3, $4, $5, $6, $6)
                       ON CONFLICT (book_id, chapter_index) DO UPDATE SET
                           max_fraction = GREATEST(book_read_coverage.max_fraction, EXCLUDED.max_fraction),
                           dwell_seconds = book_read_coverage.dwell_seconds + $7,
                           verified_read = book_read_coverage.verified_read OR EXCLUDED.verified_read,
                           last_read_at = EXCLUDED.last_read_at""",
                    bid, eff_ch, reported_fraction, secs if counted else 0, verified, at, secs if counted else 0,
                )
        if counted:
            open_session = await conn.fetchrow(
                """SELECT id FROM book_reading_sessions
                   WHERE book_id=$1 AND client=$2 AND ended_at >= $3
                   ORDER BY ended_at DESC LIMIT 1 FOR UPDATE""",
                bid, client, at - SESSION_MERGE_GAP,
            )
            if open_session:
                session_row = await conn.fetchrow(
                    """UPDATE book_reading_sessions SET ended_at=GREATEST(ended_at, $2), duration_seconds=duration_seconds+$3,
                              end_fraction=$4, chapter_title=CASE WHEN $5 <> '' THEN $5 ELSE chapter_title END
                       WHERE id=$1 RETURNING id, started_at, ended_at, end_fraction, chapter_title, client""",
                    open_session["id"], at, secs, reported_fraction, chapter,
                )
            else:
                session_row = await conn.fetchrow(
                    """INSERT INTO book_reading_sessions
                         (book_id, started_at, ended_at, duration_seconds, start_fraction, end_fraction, chapter_title, client)
                       VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                       RETURNING id, started_at, ended_at, end_fraction, chapter_title, client""",
                    bid, at - timedelta(seconds=secs), at, secs, float(prev["fraction"] or 0), reported_fraction, chapter, client,
                )
            if session_row is not None:
                await books_events.emit_reading_session(
                    conn,
                    book_id=bid,
                    title=str(book.get("title") or ""),
                    authors=str(book.get("authors") or ""),
                    session_id=int(session_row["id"]),
                    started_at=session_row["started_at"],
                    ended_at=session_row["ended_at"],
                    reported_at=at,
                    delta_seconds=secs,
                    end_fraction=float(session_row["end_fraction"] or 0.0),
                    chapter_title=str(session_row["chapter_title"] or ""),
                    client=str(session_row["client"] or client),
                    sealer=sealer,
                    actor=actor,
                )
    out_res: dict[str, Any] = {
        "ok": True,
        "state": _state_dict(row, bid, client=client),
        "counted_seconds": secs if counted else 0,
        "position_conflict": position_conflict,
    }
    if remote_state is not None:
        out_res["remote_state"] = remote_state
    return out_res


def _color(v: Any) -> str:
    c = str(v or "").strip().lower()
    if c and c not in HIGHLIGHT_COLORS:
        raise BooksError(f"划线颜色只能是 {' / '.join(HIGHLIGHT_COLORS)}")
    return c or "amber"


async def add_highlight(conn: asyncpg.Connection, book_id: int, *, cfi: str, quote: str, note: str = "",
                        chapter_title: str = "", color: str = "amber",
                        sealer: Sealer | None = None, actor: str = "books") -> dict[str, Any]:
    """新增划线；同一本书同一位置与原文的重复补传幂等返回原条目，避免离线重试造重复笔记。"""
    book = await _require_book(conn, book_id)
    bid = int(book_id)
    cfi, quote = str(cfi or "").strip(), str(quote or "").strip()[:4000]
    clean_note = str(note or "").strip()[:4000]
    clean_chapter = str(chapter_title or "").strip()[:300]
    clean_color = _color(color)
    if not cfi or not quote:
        raise BooksError("划线要有位置（cfi）和原文（quote）")
    if len(cfi) > 2000:
        raise BooksError("划线位置太长")
    async with conn.transaction():
        await conn.execute("SELECT id FROM book_downloads WHERE id=$1 FOR UPDATE", bid)
        existing = await conn.fetchrow(
            "SELECT * FROM book_highlights WHERE book_id=$1 AND cfi=$2 AND quote=$3 ORDER BY id ASC LIMIT 1",
            bid, cfi, quote,
        )
        if existing is not None:
            if clean_note and not str(existing.get("note") or "").strip():
                existing = await conn.fetchrow(
                    "UPDATE book_highlights SET note=$3, updated_at=now() WHERE id=$1 AND book_id=$2 RETURNING *",
                    int(existing["id"]), bid, clean_note,
                )
                await books_events.emit_reading_highlight(
                    conn,
                    highlight_id=int(existing["id"]),
                    book_id=bid,
                    title=str(book.get("title") or ""),
                    authors=str(book.get("authors") or ""),
                    quote=str(existing["quote"]),
                    note=str(existing["note"] or ""),
                    chapter_title=str(existing["chapter_title"] or ""),
                    cfi=str(existing["cfi"]),
                    color=str(existing["color"] or "amber"),
                    action="update",
                    created_at=existing["created_at"],
                    updated_at=existing["updated_at"],
                    sealer=sealer,
                    actor=actor,
                )
            return {"ok": True, "created": False, "highlight": _highlight_dict(existing)}
        row = await conn.fetchrow(
            """INSERT INTO book_highlights (book_id, cfi, quote, note, chapter_title, color)
               VALUES ($1, $2, $3, $4, $5, $6) RETURNING *""",
            bid, cfi, quote, clean_note, clean_chapter, clean_color,
        )
        await books_events.emit_reading_highlight(
            conn,
            highlight_id=int(row["id"]),
            book_id=bid,
            title=str(book.get("title") or ""),
            authors=str(book.get("authors") or ""),
            quote=str(row["quote"]),
            note=str(row["note"] or ""),
            chapter_title=str(row["chapter_title"] or ""),
            cfi=str(row["cfi"]),
            color=str(row["color"] or "amber"),
            action="create",
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            sealer=sealer,
            actor=actor,
        )
    return {"ok": True, "created": True, "highlight": _highlight_dict(row)}


async def update_highlight(conn: asyncpg.Connection, book_id: int, highlight_id: int, *,
                           note: str | None = None, color: str | None = None,
                           sealer: Sealer | None = None, actor: str = "books") -> dict[str, Any]:
    if note is None and color is None:
        raise BooksError("要改想法（note）或颜色（color）")
    row = await conn.fetchrow(
        """UPDATE book_highlights h
           SET note = COALESCE($3, h.note), color = COALESCE($4, h.color), updated_at = now()
           FROM book_downloads b
           WHERE h.id=$1 AND h.book_id=$2 AND b.id=h.book_id
           RETURNING h.*, b.title AS _book_title, b.authors AS _book_authors""",
        int(highlight_id), int(book_id), None if note is None else str(note).strip()[:4000],
        None if color is None else _color(color),
    )
    if row is None:
        raise BooksNotFound("找不到这条划线")
    await books_events.emit_reading_highlight(
        conn,
        highlight_id=int(row["id"]),
        book_id=int(row["book_id"]),
        title=str(row["_book_title"] or ""),
        authors=str(row["_book_authors"] or ""),
        quote=str(row["quote"]),
        note=str(row["note"] or ""),
        chapter_title=str(row["chapter_title"] or ""),
        cfi=str(row["cfi"]),
        color=str(row["color"] or "amber"),
        action="update",
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        sealer=sealer,
        actor=actor,
    )
    return {"ok": True, "highlight": _highlight_dict(row)}


async def delete_highlight(conn: asyncpg.Connection, book_id: int, highlight_id: int, *,
                           sealer: Sealer | None = None, actor: str = "books") -> dict[str, Any]:
    row = await conn.fetchrow(
        """DELETE FROM book_highlights h
           USING book_downloads b
           WHERE h.id=$1 AND h.book_id=$2 AND b.id=h.book_id
           RETURNING h.*, b.title AS _book_title, b.authors AS _book_authors""",
        int(highlight_id), int(book_id),
    )
    if row is None:
        raise BooksNotFound("找不到这条划线")
    await books_events.emit_reading_highlight(
        conn,
        highlight_id=int(row["id"]),
        book_id=int(row["book_id"]),
        title=str(row["_book_title"] or ""),
        authors=str(row["_book_authors"] or ""),
        quote=str(row["quote"]),
        note=str(row["note"] or ""),
        chapter_title=str(row["chapter_title"] or ""),
        cfi=str(row["cfi"]),
        color=str(row["color"] or "amber"),
        action="delete",
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        sealer=sealer,
        actor=actor,
    )
    return {"ok": True}


def _bookmark_dict(row: Any) -> dict[str, Any]:
    return {"id": int(row["id"]), "book_id": int(row["book_id"]), "cfi": str(row["cfi"]), "fraction": float(row["fraction"] or 0),
            "chapter_title": str(row["chapter_title"] or ""), "excerpt": str(row["excerpt"] or ""),
            "created_at": _iso(row["created_at"])}


async def add_bookmark(conn: asyncpg.Connection, book_id: int, *, cfi: str, fraction: Any = 0,
                       chapter_title: str = "", excerpt: str = "") -> dict[str, Any]:
    """折一枚书签。同一本书同一 CFI 已有书签时不再新增，刷新章节与摘录后返回那一枚（created=false）。"""
    await _require_book(conn, book_id)
    cfi = str(cfi or "").strip()
    if not cfi:
        raise BooksError("书签要有位置（cfi）")
    if len(cfi) > 2000:
        raise BooksError("书签位置太长")
    row = await conn.fetchrow(
        """INSERT INTO book_bookmarks (book_id, cfi, fraction, chapter_title, excerpt)
           VALUES ($1, $2, $3, $4, $5)
           ON CONFLICT (book_id, cfi) DO UPDATE
              SET fraction = EXCLUDED.fraction,
                  chapter_title = COALESCE(NULLIF(EXCLUDED.chapter_title, ''), book_bookmarks.chapter_title),
                  excerpt = COALESCE(NULLIF(EXCLUDED.excerpt, ''), book_bookmarks.excerpt)
           RETURNING *, (xmax = 0) AS created""",
        int(book_id), cfi, _fraction(fraction), str(chapter_title or "").strip()[:300],
        " ".join(str(excerpt or "").split())[:200],
    )
    return {"ok": True, "created": bool(row["created"]), "bookmark": _bookmark_dict(row)}


async def delete_bookmark(conn: asyncpg.Connection, book_id: int, bookmark_id: int) -> dict[str, Any]:
    done = await conn.execute("DELETE FROM book_bookmarks WHERE id=$1 AND book_id=$2", int(bookmark_id), int(book_id))
    if not done.endswith(" 1"):
        raise BooksNotFound("找不到这枚书签")
    return {"ok": True}


# ---------------------------------------------------------------------------
# 本地导入与删书（2026-12-07）：文件落在书库目录下 upload-<随机>/，校验与 Z-Library 下载同一套。
# ---------------------------------------------------------------------------

def _clean_upload_name(name: str, ext: str) -> str:
    base = Path(str(name or "").replace("\\", "/")).name
    stem = re.sub(r"[\x00-\x1f/\\:*?\"<>|]+", " ", Path(base).stem).strip(" .")[:120]
    return f"{stem or 'book'}.{ext}"


async def import_upload(
    conn: asyncpg.Connection, src: Any, filename: str, *, actor: str, settings: Settings | None = None,
    title: str = "", authors: str = "",
) -> dict[str, Any]:
    """把用户导入的一本电子书收进书库。src 是可读的二进制文件对象（同步 read）。
    同一份文件（sha256 相同）已在书库里就不重复上架，返回那一本（reused=true）。"""
    ext = Path(str(filename or "")).suffix.lstrip(".").lower()
    if ext not in UPLOAD_EXTS:
        raise BooksError(f"只收 {' / '.join(sorted(e.upper() for e in UPLOAD_EXTS))} 格式的电子书")
    dest = Path(tempfile.mkdtemp(prefix="upload-", dir=books_dir(settings).resolve()))
    saved = dest / _clean_upload_name(filename, ext)

    def write() -> int:
        size = 0
        with saved.open("wb") as out:
            while True:
                chunk = src.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > UPLOAD_MAX_BYTES:
                    raise BooksError(f"文件超过 {UPLOAD_MAX_BYTES // (1024 * 1024)} MB")
                out.write(chunk)
        if size == 0:
            raise BooksError("文件是空的")
        return size

    try:
        size = await asyncio.to_thread(write)
        await asyncio.to_thread(_validate_book_file, saved, UPLOAD_EXTS)
        sha256 = await asyncio.to_thread(_sha256_file, saved)
        meta = await asyncio.to_thread(extract_epub_meta, saved) if ext == "epub" else {"title": "", "authors": "", "language": ""}
        dup = await conn.fetchrow(
            "SELECT * FROM book_downloads WHERE sha256=$1 AND file_path <> '' ORDER BY id DESC LIMIT 1", sha256)
        if dup is not None and Path(dup["file_path"]).is_file():
            shutil.rmtree(dest, ignore_errors=True)
            rec = await get_library_record(conn, int(dup["id"]))
            if rec:
                rec.pop("_file_path", None)
            return {"ok": True, "reused": True, "book": rec}
        row = await conn.fetchrow(
            """INSERT INTO book_downloads(zlib_ref, title, authors, extension, language,
                      file_name, file_path, file_size, sha256, actor)
               VALUES ('', $1, $2, $3, $4, $5, $6, $7, $8, $9) RETURNING id""",
            (str(title or "").strip() or meta["title"] or saved.stem)[:300],
            (str(authors or "").strip() or meta["authors"])[:300],
            ext, meta["language"], saved.name, str(saved), size, sha256, actor,
        )
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    rec = await get_library_record(conn, int(row["id"]))
    if rec:
        rec.pop("_file_path", None)
    return {"ok": True, "reused": False, "book": rec}


async def delete_book(conn: asyncpg.Connection, book_id: int, *, settings: Settings | None = None) -> dict[str, Any]:
    """从书库删掉一本：进度、阅读时段、划线、书签随外键一起删；再清掉书库目录里的原文件与封面缓存。
    只动书库目录里的文件；别的记录还指着同一个文件时不删文件。"""
    row = await conn.fetchrow("DELETE FROM book_downloads WHERE id=$1 RETURNING id, title, file_path", int(book_id))
    if row is None:
        raise BooksNotFound("找不到这本书的记录")
    removed_file = False
    raw = str(row["file_path"] or "")
    if raw and not await conn.fetchval("SELECT 1 FROM book_downloads WHERE file_path=$1 LIMIT 1", raw):
        try:
            fp = _safe_book_path(raw, settings)
        except BooksError:
            fp = None
        base = books_dir(settings).resolve()
        if fp is not None and fp.is_file():
            fp.unlink(missing_ok=True)
            removed_file = True
            parent = fp.parent
            if parent != base and parent.parent == base and re.match(r"^(?:zlib|upload)-", parent.name):
                with contextlib.suppress(OSError):
                    parent.rmdir()   # 只在空了时成功
    for ext in _EXT_MEDIA:
        (books_dir(settings) / ".covers" / f"{int(book_id)}.{ext}").unlink(missing_ok=True)
    for vp in (books_dir(settings) / ".covers").glob(f"virtual-{int(book_id)}-*.epub"):
        vp.unlink(missing_ok=True)
    return {"ok": True, "id": int(row["id"]), "title": str(row["title"] or ""), "removed_file": removed_file}


async def day_reading(conn: asyncpg.Connection, lo: datetime, hi: datetime) -> dict[str, Any]:
    """日页「读了」：这一天读过的书（时长、最新进度、读到的章节）和新划下的原文与想法。"""
    return await books_events.primary_day_reading(conn, lo, hi)


async def reading_overview(conn: asyncpg.Connection, *, book_id: int = 0, count: int = 5,
                           with_notes: bool = True) -> dict[str, Any]:
    """小夏读：最近在读的书、进度、累计时长、最近划线与想法。传 book_id 只看那一本。"""
    n = max(1, min(int(count or 5), 20))

    def strip(h: dict[str, Any]) -> dict[str, Any]:
        if not with_notes:
            h.pop("note", None)
        return h

    if book_id:
        got = await get_reading(conn, int(book_id))
        got["highlights"] = [strip(h) for h in got["highlights"][: n * 4]]
        return got
    rows = await conn.fetch(
        f"""SELECT {_LIBRARY_COLUMNS}
            FROM book_downloads b JOIN book_reading_state s ON s.book_id = b.id
            WHERE s.last_read_at IS NOT NULL
            ORDER BY s.last_read_at DESC LIMIT $1""",
        n,
    )
    hl = await conn.fetch(
        """SELECT h.*, b.title FROM book_highlights h JOIN book_downloads b ON b.id = h.book_id
           ORDER BY h.created_at DESC, h.id DESC LIMIT $1""",
        n * 2,
    )
    reading = []
    for r in rows:
        d = _row_to_dict(r)
        reading.append({"id": d["id"], "title": d["title"], "authors": d["authors"],
                        "percent": round(d["reading"]["fraction"] * 100), "chapter": d["reading"]["chapter_title"],
                        "total_minutes": round(d["reading"]["total_seconds"] / 60), "last_read_at": d["reading"]["last_read_at"],
                        "highlights_count": d["reading"]["highlights_count"], "open_url": f"#/space/books?id={d['id']}"})
    return {"ok": True, "reading": reading, "highlights": [strip(_highlight_dict(r)) for r in hl]}


async def nijika_books_op(
    st: Any,
    who: auth.Principal,
    *,
    op: str,
    query: str = "",
    book_ref: str = "",
    book_id: int = 0,
    ext: str = "",
    language: str = "",
    from_year: int = 0,
    to_year: int = 0,
    order: str = "",
    page: int = 1,
    count: int = 10,
    send_to_weread: bool = True,
    force: bool = False,
    title: str = "",
    authors: str = "",
    year: str = "",
) -> dict[str, Any]:
    """虹夏与 MCP 统一的电子书入口，与 HTTP 共用 auth.require(who, 'books') 闸门。"""
    auth.require(who, "books")
    action = (op or "").strip().lower()
    settings = getattr(st, "settings", None) or get_settings()

    if action == "status":
        return await status_snapshot(settings, live=True)
    if action == "doctor":
        domains = await doctor(settings)
        return {"ok": True, "domains": domains}
    if action == "search":
        return await search_books(
            query,
            settings=settings,
            count=count,
            page=page,
            ext=ext,
            language=language,
            from_year=from_year,
            to_year=to_year,
            order=order,
        )
    if action in ("favorites", "history", "recommended", "popular"):
        return await list_remote_feed(action, settings=settings, page=page, ext=ext)
    if action == "library":
        async with st.pool.acquire() as conn:
            items = await list_library(conn, limit=count or 20)
        return {"ok": True, "books": items}
    if action == "download":
        async with st.pool.acquire() as conn:
            return await download_book(
                conn,
                book_ref,
                actor=who.actor,
                settings=settings,
                send_to_weread=send_to_weread,
                force=force,
                title_hint=title,
                authors_hint=authors,
                extension_hint=ext,
                year_hint=year,
                language_hint=language,
            )
    if action == "reading":
        async with st.pool.acquire() as conn:
            return await reading_overview(conn, book_id=int(book_id or 0), count=count or 5,
                                          with_notes=auth.allows(who, "sealed_data"))
    if action == "send_weread":
        if not book_id:
            raise BooksError("请提供已下载记录的 book_id")
        async with st.pool.acquire() as conn:
            return await send_library_book_to_weread(conn, int(book_id), settings=settings)
    raise BooksError(
        f"不支持的操作：{op}（可用 status / doctor / search / download / send_weread / library / reading / context / passage / cognition / favorites / history / recommended / popular）"
    )


# ---------------------------------------------------------------------------
# 无损 TXT → 虚拟 EPUB 与通用书籍章节/注音/结构提取（2026-12-08）
# 原文件一字节不改；剥离 <rt>/<rp> 拼装基座句段，并记录原书已自带的 <ruby> 词面以免重复注音。
# ---------------------------------------------------------------------------

_TXT_HEADING_RE = re.compile(
    r"^\s*(?:"
    r"第[零一二三四五六七八九十百千万〇0-9]+[章回节節篇卷話部]"
    r"|(?:Chapter|CHAPTER|Part|PART|Section|SECTION)\s+[0-9IVXLCDM]+"
    r"|(?:序章?|楔子|尾声|后记|あとがき|プロローグ|エピローグ)"
    r")(?:\s*[:：.\-—·].*|\s+.*)?$"
)
_KANA_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")
_HAN_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z]{2,}")


def detect_text_language(sample: str, hinted: str = "") -> str:
    h = (hinted or "").strip().lower()
    if h.startswith("ja") or h in ("japanese", "jpn"):
        return "ja"
    if h.startswith("zh") or h in ("chinese", "chi", "zho"):
        return "zh"
    if h.startswith("en") or h in ("english", "eng"):
        return "en"
    txt = (sample or "")[:6000]
    kana = len(_KANA_RE.findall(txt))
    han = len(_HAN_RE.findall(txt))
    latin = len(_LATIN_WORD_RE.findall(txt))
    if kana >= 8 or (kana >= 2 and kana * 4 >= max(1, han)):
        return "ja"
    if han >= 12 and han >= latin:
        return "zh"
    if latin >= 8:
        return "en"
    return "ja" if kana else ("zh" if han else "en")


_FRONTMATTER_HREF_RE = re.compile(
    r"(?:^|/|_|-)(?:cover|title|titlepage|tobira|toc|nav|contents|colophon|okuduke|copyright|copy|imprint|front|halftitle|dedication|epigraph|blank|p-cover|p-toc|p-colophon|p-fmatter)(?:[._/-]|\d|$)",
    re.I,
)
_FRONTMATTER_TITLE_RE = re.compile(
    r"^(?:封面|表紙|扉|扉页|扉頁|目录|目錄|目次|版权|版權|奥付|奧付|cover|title\s*page|table\s+of\s+contents|contents|copyright|colophon)$",
    re.I,
)


_CHAPTER_TITLE_RE = re.compile(
    r"^(?:第\s*[一二三四五六七八九十百千0-9０-９]+\s*[章話话節节講讲回部編编]|chapter\s*\d+|part\s*\d+|section\s*\d+|序章|終章|プロローグ|エピローグ|prologue|epilogue)",
    re.I,
)


def _is_frontmatter_section(href: str, title: str, char_count: int, idx: int, *, total_sections: int) -> bool:
    """区分商业 EPUB 的封面/扉页/版权/目录等非正文 spine 项与真实正文内容章。"""
    if total_sections <= 1:
        return False
    h_low = (href or "").lower()
    t_clean = " ".join((title or "").split()).strip()
    if char_count <= 20:
        return True
    if _FRONTMATTER_TITLE_RE.match(t_clean) and char_count < 1200:
        return True
    if _FRONTMATTER_HREF_RE.search(h_low) and char_count < 1200:
        return True
    if _CHAPTER_TITLE_RE.match(t_clean):
        return False
    # 书首 6 节以内、且字数极短（< 120 字）又非明确章节标题的通常为题词、扉页或版权页
    if idx < 6 and char_count < 120:
        return True
    return False


def detect_book_genre(sample: str, *, title: str = "", lang: str = "") -> str:
    """按多词频密度打分识别书籍体裁（不靠单次关键词命中，也不对任何单书硬编码）。"""
    blob = f"{title}\n{title}\n{(sample or '')[:8000]}".lower()
    scores: dict[str, int] = {
        "stem_academic": 0,
        "philosophy": 0,
        "history_socsci": 0,
        "literature": 0,
    }
    signals: dict[str, tuple[str, ...]] = {
        "stem_academic": (
            "algorithm", "theorem", "equation", "arxiv", "gradient", "latency", "complexity",
            "eigenspectrum", "convergence", "hessian", "optimization", "matrix", "neural",
            "算法", "定理", "方程", "收敛", "复杂度", "矩阵", "架构设计", "系统实现",
        ),
        "philosophy": (
            "先验", "认识论", "物自体", "存在先于本质", "形而上", "本体论", "辩证法", "自然法",
            "道德哲学", "伦理学", "理性批判", "缘起性空", "哲学",
            "epistemolog", "ontology", "dialectic", "metaphysic", "phenomenolog", "a priori",
            "実存", "認識論", "形而上", "哲学",
        ),
        "history_socsci": (
            "制度史", "史料", "年表", "朝代", "社会结构", "政治经济", "田野调查", "人口统计",
            "historiography", "sociolog", "anthropolog", "institution", "economic history",
            "社会構造", "歴史学", "制度史",
        ),
        "literature": (
            "小说", "长篇小说", "短篇小说", "文学", "散文", "诗集", "物語", "小説", "小説家",
            "novel", "fiction", "story", "narrator", "「", "」", "“", "”",
        ),
    }
    for genre, kws in signals.items():
        for kw in kws:
            cnt = blob.count(kw)
            if cnt > 0:
                weight = 1 if kw in ("「", "」", "“", "”") else 3
                scores[genre] += min(cnt, 5) * weight
    # 对话引号在小说里极其密集，但不要压过纯论文/哲学引文
    if blob.count("「") >= 8 or blob.count("“") >= 8:
        scores["literature"] += 6
    best_genre, best_score = max(scores.items(), key=lambda kv: kv[1])
    return best_genre if best_score >= 3 else "general"


def _decode_txt_bytes(raw: bytes) -> str:
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16", errors="replace")
    if raw.startswith(codecs.BOM_UTF8):
        return raw.decode("utf-8-sig", errors="replace")
    for enc in ("utf-8", "cp932", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def split_txt_chapters(text: str, *, title: str = "") -> list[tuple[str, list[str]]]:
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    chapters: list[tuple[str, list[str]]] = []
    cur_title = title.strip() or "正文"
    cur_paras: list[str] = []
    buf: list[str] = []

    def flush_para() -> None:
        if buf:
            p = "\n".join(buf).strip()
            if p:
                cur_paras.append(p)
            buf.clear()

    def split_long_section(sec_title: str, paras: list[str]) -> list[tuple[str, list[str]]]:
        total = sum(len(x) for x in paras)
        if total <= 7500 or len(paras) <= 1:
            return [(sec_title, paras)] if paras else []
        out: list[tuple[str, list[str]]] = []
        chunk: list[str] = []
        acc = 0
        part = 1
        for p in paras:
            if chunk and acc + len(p) > 6000:
                lbl = sec_title if part == 1 else f"{sec_title}（{part}）"
                out.append((lbl, chunk))
                part += 1
                chunk = []
                acc = 0
            chunk.append(p)
            acc += len(p)
        if chunk:
            lbl = sec_title if part == 1 else f"{sec_title}（{part}）"
            out.append((lbl, chunk))
        return out

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            flush_para()
            continue
        if len(line) <= 64 and _TXT_HEADING_RE.match(line):
            flush_para()
            if cur_paras:
                chapters.extend(split_long_section(cur_title, cur_paras))
                cur_paras = []
            cur_title = line
        else:
            buf.append(line)
    flush_para()
    if cur_paras:
        chapters.extend(split_long_section(cur_title, cur_paras))
    if not chapters:
        chapters.append((title.strip() or "正文", ["（空文本）"]))
    return chapters


def build_virtual_epub_from_txt(raw_or_path: Path | bytes, *, title: str = "", authors: str = "", language: str = "") -> bytes:
    raw = raw_or_path.read_bytes() if isinstance(raw_or_path, Path) else bytes(raw_or_path)
    text = _decode_txt_bytes(raw)
    lang = detect_text_language(text, hinted=language)
    chapters = split_txt_chapters(text, title=title)
    safe_title = html_escape((title or "未命名文本").strip() or "未命名文本")
    safe_author = html_escape((authors or "").strip())
    is_vert = lang == "ja"
    css = (
        "html { writing-mode: vertical-rl; -webkit-writing-mode: vertical-rl; line-break: strict; }\n"
        "body { font-family: serif; line-height: 1.85; }\n"
        if is_vert
        else "body { line-height: 1.8; }\np { margin: 0 0 0.85em; text-indent: 0; }\n"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0" encoding="utf-8"?>'
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>'
            "</container>",
        )
        manifest_items = [
            '<item id="css" href="style.css" media-type="text/css"/>',
            '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        ]
        spine_items: list[str] = []
        nav_links: list[str] = []
        for idx, (ch_title, paras) in enumerate(chapters):
            href = f"ch_{idx:04d}.xhtml"
            manifest_items.append(f'<item id="c{idx}" href="{href}" media-type="application/xhtml+xml"/>')
            spine_items.append(f'<itemref idref="c{idx}"/>')
            nav_links.append(f'<li><a href="{href}">{html_escape(ch_title)}</a></li>')
            p_xml = "\n".join(f"<p>{html_escape(p).replace(chr(10), '<br/>')}</p>" for p in paras)
            z.writestr(
                f"OEBPS/{href}",
                f'<?xml version="1.0" encoding="utf-8"?>'
                f'<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="{html_escape(lang)}">'
                f'<head><title>{html_escape(ch_title)}</title><link rel="stylesheet" href="style.css"/></head>'
                f"<body><h2>{html_escape(ch_title)}</h2>\n{p_xml}\n</body></html>",
            )
        z.writestr("OEBPS/style.css", css)
        z.writestr(
            "OEBPS/nav.xhtml",
            '<?xml version="1.0" encoding="utf-8"?>'
            '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
            '<head><title>目录</title></head><body><nav epub:type="toc"><ol>'
            + "".join(nav_links)
            + "</ol></nav></body></html>",
        )
        dir_attr = ' page-progression-direction="rtl"' if is_vert else ""
        author_xml = f"<dc:creator>{safe_author}</dc:creator>" if safe_author else ""
        z.writestr(
            "OEBPS/content.opf",
            '<?xml version="1.0" encoding="utf-8"?>'
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f'<dc:identifier id="uid">urn:hakoniwa:txt:{hashlib.sha1(raw).hexdigest()[:16]}</dc:identifier>'
            f"<dc:title>{safe_title}</dc:title>{author_xml}"
            f"<dc:language>{html_escape(lang)}</dc:language>"
            "</metadata>"
            f'<manifest>{"".join(manifest_items)}</manifest>'
            f'<spine{dir_attr}>{"".join(spine_items)}</spine>'
            "</package>",
        )
    return buf.getvalue()


def ensure_cached_virtual_epub(
    book_id: int,
    txt_path: Path,
    *,
    title: str = "",
    authors: str = "",
    language: str = "",
    sha256: str = "",
    settings: Settings | None = None,
) -> Path:
    cache_dir = books_dir(settings) / ".covers"
    cache_dir.mkdir(parents=True, exist_ok=True)
    tag = (sha256 or hashlib.sha256(txt_path.read_bytes()).hexdigest())[:12]
    target = cache_dir / f"virtual-{int(book_id)}-{tag}.epub"
    if target.is_file() and target.stat().st_size > 0:
        return target
    data = build_virtual_epub_from_txt(txt_path, title=title, authors=authors, language=language)
    tmp = target.with_suffix(f".{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_bytes(data)
    tmp.replace(target)
    return target


_KANA_ONLY_RT_RE = re.compile(r"^[\u3041-\u3096\u30A1-\u30FA\u30FC]+$")
_SMALL_KANA_RT_RE = re.compile(r"[っゃゅょぁぃぅぇぉッャュョァィゥェォ]")
_BIG_KANA_RUBY_SUSPECT_RE = re.compile(
    r"(?:[きしちにひみりぎじぢびぴ][やゆよ]|つ[かきくけこさしすせそたちつてとはひふへほぱぴぷぺぽ]"
    r"|[キシチニヒミリギジヂビピ][ヤユヨ]|ツ[カキクケコサシスセソタチツテトハヒフヘホパピプペポ]"
    r"|[フテデウヴ][アイウエオ])"
)


class _SpineHTMLParser(HTMLParser):
    """把章节 XHTML 解析为基座段落、原书自带 <ruby> 基座词面及保留原书振假名的朗读文本（自动防护文库本並字大假名）。"""

    _BLOCK_TAGS = frozenset({"p", "div", "li", "blockquote", "pre", "h1", "h2", "h3", "h4", "h5", "h6", "dt", "dd"})
    _SKIP_TAGS = frozenset({"rp", "script", "style", "head", "title"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.in_ruby = 0
        self.in_rt = 0
        self.in_aside = 0
        self.paragraphs: list[dict[str, Any]] = []
        self.footnotes: list[dict[str, str]] = []
        self._buf: list[str] = []
        # 每段保存 (raw_base, rt_or_none) 片段，待整章扫完判定是否采用並字大假名后再拼装 spoken_text
        self._spoken_parts: list[tuple[str, str | None]] = []
        self._raw_para_spoken: list[list[tuple[str, str | None]]] = []
        self._ruby_buf: list[str] = []
        self._rt_buf: list[str] = []
        self._para_rubies: list[str] = []
        self._aside_id = ""
        self._aside_buf: list[str] = []

    def _flush_para(self) -> None:
        text = " ".join("".join(self._buf).split()).strip()
        self._buf.clear()
        parts = list(self._spoken_parts)
        self._spoken_parts.clear()
        rubies = [r for r in self._para_rubies if r]
        self._para_rubies.clear()
        if text:
            self.paragraphs.append({
                "p_idx": len(self.paragraphs),
                "text": text,
                "ruby_surfaces": rubies,
            })
            self._raw_para_spoken.append(parts)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t in self._SKIP_TAGS:
            self.skip_depth += 1
            return
        if t == "rt":
            self.in_rt += 1
            return
        if t == "aside":
            epub_type = attr_map.get("epub:type", "")
            if any(k in epub_type for k in ("footnote", "endnote", "note", "rearnote")):
                self.in_aside += 1
                self._aside_id = attr_map.get("id", "")
                self._aside_buf.clear()
                return
        if t == "ruby":
            self.in_ruby += 1
            if self.in_ruby == 1:
                self._ruby_buf.clear()
                self._rt_buf.clear()
        elif t in self._BLOCK_TAGS and not self.in_aside:
            self._flush_para()

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if t == "rt":
            self.in_rt = max(0, self.in_rt - 1)
            return
        if t == "aside" and self.in_aside:
            self.in_aside = max(0, self.in_aside - 1)
            body = " ".join("".join(self._aside_buf).split()).strip()
            self._aside_buf.clear()
            if self._aside_id and body:
                self.footnotes.append({"id": self._aside_id, "text": body})
            self._aside_id = ""
            return
        if t == "ruby" and self.in_ruby:
            self.in_ruby = max(0, self.in_ruby - 1)
            if self.in_ruby == 0:
                raw_base = "".join(self._ruby_buf)
                base_word = raw_base.strip()
                rt_text = "".join(self._rt_buf).replace(" ", "").replace("\u3000", "").strip()
                self._ruby_buf.clear()
                self._rt_buf.clear()
                if base_word:
                    self._para_rubies.append(base_word)
                has_kanji = any("\u4e00" <= ch <= "\u9fff" for ch in base_word)
                if has_kanji and rt_text and _KANA_ONLY_RT_RE.fullmatch(rt_text):
                    self._spoken_parts.append((raw_base, rt_text))
                else:
                    self._spoken_parts.append((raw_base, None))
        elif t in self._BLOCK_TAGS and not self.in_aside:
            self._flush_para()

    def handle_data(self, data: str) -> None:
        if self.skip_depth:
            return
        if self.in_aside:
            self._aside_buf.append(data)
            return
        if self.in_rt:
            if self.in_ruby:
                self._rt_buf.append(data)
            return
        self._buf.append(data)
        if self.in_ruby:
            self._ruby_buf.append(data)
        else:
            self._spoken_parts.append((data, None))

    def finalize(self) -> list[dict[str, Any]]:
        self._flush_para()
        small_cnt = 0
        big_suspect_cnt = 0
        for parts in self._raw_para_spoken:
            for _, rt in parts:
                if not rt:
                    continue
                if _SMALL_KANA_RT_RE.search(rt):
                    small_cnt += 1
                if _BIG_KANA_RUBY_SUSPECT_RE.search(rt):
                    big_suspect_cnt += 1
        uses_big_kana_ruby = (small_cnt == 0 and big_suspect_cnt >= 1)
        for para, parts in zip(self.paragraphs, self._raw_para_spoken):
            buf: list[str] = []
            for raw_base, rt in parts:
                if rt and not (uses_big_kana_ruby and _BIG_KANA_RUBY_SUSPECT_RE.search(rt)):
                    buf.append(rt)
                else:
                    buf.append(raw_base)
            spoken = " ".join("".join(buf).split()).strip()
            if spoken and spoken != para["text"]:
                para["spoken_text"] = spoken
        return self.paragraphs


def extract_epub_section_paragraphs(epub_path: Path, section_href: str) -> list[dict[str, Any]]:
    """按章节路径从 EPUB 单文件快速提取段落（含原书 <ruby> 的 spoken_text），供旧缓存按需补全。"""
    if not section_href or not epub_path.is_file():
        return []
    try:
        with zipfile.ZipFile(epub_path, "r") as z:
            names = set(z.namelist())
            target = section_href.lstrip("/")
            if target not in names:
                suffix = "/" + target
                target = next((n for n in names if n.endswith(suffix) or n == target), "")
            if not target:
                return []
            raw = z.read(target).decode("utf-8", errors="replace")
    except (OSError, zipfile.BadZipFile, KeyError):
        return []
    parser = _SpineHTMLParser()
    parser.feed(raw)
    parser.close()
    return parser.finalize()


def _nav_toc_titles(z: zipfile.ZipFile, opf_path: str, opf: ElementTree.Element, manifest_by_id: dict[str, dict[str, str]]) -> dict[str, str]:
    base = posixpath.dirname(opf_path)
    names = set(z.namelist())
    titles: dict[str, str] = {}
    nav_item = next((m for m in manifest_by_id.values() if "nav" in (m.get("properties") or "").split()), None)
    if nav_item:
        nav_path = posixpath.normpath(posixpath.join(base, unquote(nav_item["href"])))
        nav_dir = posixpath.dirname(nav_path)
        if nav_path in names:
            try:
                doc = _xml(z.read(nav_path))
                for a in doc.iter():
                    if _local(a.tag) == "a" and a.get("href"):
                        target = posixpath.normpath(posixpath.join(nav_dir, unquote(a.get("href", "").split("#")[0])))
                        lbl = " ".join("".join(a.itertext()).split()).strip()
                        if lbl and target not in titles:
                            titles[target] = lbl
            except (ElementTree.ParseError, KeyError, BooksError):
                pass
    if not titles:
        ncx_item = next((m for m in manifest_by_id.values() if "ncx" in (m.get("media-type") or "").lower()), None)
        if ncx_item:
            ncx_path = posixpath.normpath(posixpath.join(base, unquote(ncx_item["href"])))
            ncx_dir = posixpath.dirname(ncx_path)
            if ncx_path in names:
                try:
                    ncx = _xml(z.read(ncx_path))
                    for np_el in ncx.iter():
                        if _local(np_el.tag) != "navPoint":
                            continue
                        lbl = next((" ".join("".join(t.itertext()).split()).strip() for t in np_el.iter() if _local(t.tag) == "text"), "")
                        src = next((c.get("src") or "" for c in np_el.iter() if _local(c.tag) == "content"), "")
                        if lbl and src:
                            target = posixpath.normpath(posixpath.join(ncx_dir, unquote(src.split("#")[0])))
                            if target not in titles:
                                titles[target] = lbl
                except (ElementTree.ParseError, KeyError, BooksError):
                    pass
    return titles


_HTML_STRIP_RE = re.compile(r"<[^>]+>")


def _decompress_palmdoc(data: bytes) -> bytes:
    out = bytearray()
    i, n = 0, len(data)
    while i < n:
        c = data[i]
        i += 1
        if c == 0:
            out.append(0)
        elif 1 <= c <= 8:
            out.extend(data[i : i + c])
            i += c
        elif c <= 0x7F:
            out.append(c)
        elif c >= 0xC0:
            out.append(0x20)
            out.append(c ^ 0x80)
        else:
            if i >= n:
                break
            pair = (c << 8) | data[i]
            i += 1
            dist = (pair >> 3) & 0x7FF
            length = (pair & 0x07) + 3
            if dist == 0 or dist > len(out):
                continue
            for _ in range(length):
                out.append(out[-dist])
    return bytes(out)


def _extract_non_epub_chapters(path: Path, *, ext: str, title: str = "", language: str = "") -> dict[str, Any]:
    grouped: list[tuple[str, list[str]]] = []
    if ext == "fb2":
        try:
            root = ElementTree.fromstring(path.read_bytes())
        except (OSError, ElementTree.ParseError):
            root = None
        if root is not None:
            for sec in root.iter():
                if not sec.tag.lower().endswith("section"):
                    continue
                stitle, paras = "", []
                for child in sec:
                    tag = child.tag.split("}")[-1].lower()
                    if tag == "title" and not stitle:
                        stitle = " ".join("".join(child.itertext()).split()).strip()
                    elif tag == "p":
                        txt = " ".join("".join(child.itertext()).split()).strip()
                        if txt:
                            paras.append(txt)
                if paras:
                    grouped.append((stitle or f"第 {len(grouped) + 1} 节", paras))
    elif ext in ("mobi", "azw3", "azw"):
        try:
            raw = path.read_bytes()
        except OSError:
            raw = b""
        if len(raw) >= 96:
            num_records = struct.unpack(">H", raw[76:78])[0]
            if num_records >= 2 and 78 + num_records * 8 <= len(raw):
                offsets = [struct.unpack(">I", raw[78 + idx * 8 : 82 + idx * 8])[0] for idx in range(num_records)]
                rec0 = raw[offsets[0] : (offsets[1] if num_records > 1 else len(raw))]
                if len(rec0) >= 16:
                    comp, _, _, rec_cnt = struct.unpack(">HHII", rec0[:12])
                    if comp in (1, 2):
                        enc = struct.unpack(">I", rec0[28:32])[0] if len(rec0) >= 32 else 65001
                        codec = "cp1252" if enc == 1252 else "utf-8"
                        chunks = []
                        for idx in range(1, min(num_records - 1, max(1, rec_cnt)) + 1):
                            st, ed = offsets[idx], (offsets[idx + 1] if idx + 1 < num_records else len(raw))
                            if ed > st and st < len(raw):
                                rec = raw[st:ed]
                                chunks.append(rec if comp == 1 else _decompress_palmdoc(rec))
                        decoded = b"".join(chunks).decode(codec, errors="replace")
                        plain = _HTML_STRIP_RE.sub("", re.sub(r"(?i)</(p|div|h[1-6]|br|li)\s*>", "\n", decoded))
                        if plain.strip():
                            grouped = split_txt_chapters(plain, title=title)
    chapters: list[dict[str, Any]] = []
    samples: list[str] = []
    for idx, (ch_title, raw_paras) in enumerate(grouped):
        paras = [{"p_idx": pi, "text": p, "ruby_surfaces": []} for pi, p in enumerate(raw_paras) if p.strip()]
        if not paras:
            continue
        full_text = "\n".join(p["text"] for p in paras)
        if len("".join(samples)) < 6000:
            samples.append(full_text[:2000])
        chapters.append({
            "chapter_index": idx,
            "section_href": f"section-{idx}.xhtml",
            "chapter_title": ch_title[:160],
            "content_hash": hashlib.sha256(full_text.encode("utf-8")).hexdigest()[:24],
            "char_count": len(full_text),
            "is_content": True,
            "paragraphs": paras,
            "footnotes": [],
        })
    joined = "\n".join(samples)
    det_lang = detect_text_language(joined, hinted=language)
    return {"language": det_lang, "genre": detect_book_genre(joined, title=title, lang=det_lang), "chapters": chapters}


def extract_book_chapters(
    path: Path,
    *,
    ext: str = "",
    title: str = "",
    authors: str = "",
    language: str = "",
) -> dict[str, Any]:
    """从 EPUB（或 TXT/FB2/MOBI/AZW3）提取与 foliate-js 0-based spine index 对齐的章节结构。"""
    eff_ext = (ext or path.suffix.lstrip(".")).lower()
    if eff_ext == "txt":
        epub_bytes = build_virtual_epub_from_txt(path, title=title, authors=authors, language=language)
        src_obj: Any = io.BytesIO(epub_bytes)
    elif eff_ext in ("fb2", "mobi", "azw3", "azw"):
        return _extract_non_epub_chapters(path, ext=eff_ext, title=title, language=language)
    elif eff_ext == "pdf":
        chapters, sample = extract_pdf_pages(path)
        joined = sample[:6000]
        lang = detect_text_language(joined, hinted=language)
        return {
            "language": lang,
            "genre": detect_book_genre(joined, title=title, lang=lang) if joined else "general",
            "chapters": chapters,
        }
    else:
        if eff_ext != "epub":
            return {"language": detect_text_language("", hinted=language), "genre": "general", "chapters": []}
        src_obj = path

    chapters: list[dict[str, Any]] = []
    sample_chunks: list[str] = []
    opf_lang = language
    try:
        with zipfile.ZipFile(src_obj) as z:
            got = _epub_opf(z)
            if got is None:
                return {"language": detect_text_language("", hinted=language), "genre": "general", "chapters": []}
            opf_path, opf = got
            base = posixpath.dirname(opf_path)
            names = set(z.namelist())
            meta = next((el for el in opf.iter() if _local(el.tag) == "metadata"), None)
            if meta is not None and not opf_lang:
                opf_lang = next((" ".join((el.text or "").split()) for el in meta if _local(el.tag) == "language" and (el.text or "").strip()), "")
            manifest_by_id: dict[str, dict[str, str]] = {}
            for el in opf.iter():
                if _local(el.tag) == "item":
                    iid = el.get("id") or ""
                    if iid:
                        manifest_by_id[iid] = {
                            "id": iid,
                            "href": el.get("href") or "",
                            "media-type": el.get("media-type") or "",
                            "properties": el.get("properties") or "",
                        }
            toc_titles = _nav_toc_titles(z, opf_path, opf, manifest_by_id)
            spine_els = [el for el in opf.iter() if _local(el.tag) == "itemref"]
            total_spine = len(spine_els)
            for idx, itemref in enumerate(spine_els):
                idref = itemref.get("idref") or ""
                item = manifest_by_id.get(idref)
                if not item:
                    continue
                target = posixpath.normpath(posixpath.join(base, unquote(item["href"])))
                if target not in names:
                    continue
                raw_html = z.read(target).decode("utf-8", errors="replace")
                parser = _SpineHTMLParser()
                parser.feed(raw_html)
                parser.close()
                paras = parser.finalize()
                full_text = "\n".join(p["text"] for p in paras)
                ch_hash = hashlib.sha256(full_text.encode("utf-8")).hexdigest()[:24]
                ch_title = toc_titles.get(target) or (paras[0]["text"][:40] if paras else f"第 {idx + 1} 节")
                is_content = not _is_frontmatter_section(
                    item["href"], ch_title, len(full_text), idx, total_sections=total_spine
                )
                if is_content and len("".join(sample_chunks)) < 8000 and full_text:
                    sample_chunks.append(full_text[:2800])
                chapters.append({
                    "chapter_index": idx,
                    "section_href": item["href"],
                    "chapter_title": ch_title[:160],
                    "content_hash": ch_hash,
                    "char_count": len(full_text),
                    "is_content": is_content,
                    "paragraphs": paras,
                    "footnotes": parser.footnotes,
                })
            if chapters and not any(c["is_content"] for c in chapters):
                for c in chapters:
                    c["is_content"] = True
            if not sample_chunks:
                for c in chapters:
                    txt = "\n".join(p["text"] for p in c["paragraphs"])
                    if txt:
                        sample_chunks.append(txt[:2800])
                    if len("".join(sample_chunks)) >= 6000:
                        break
    except (OSError, KeyError, ValueError, zipfile.BadZipFile, ElementTree.ParseError, BooksError):
        return {"language": detect_text_language("", hinted=language), "genre": "general", "chapters": []}

    joined_sample = "\n".join(sample_chunks)
    det_lang = detect_text_language(joined_sample, hinted=opf_lang)
    det_genre = detect_book_genre(joined_sample, title=title, lang=det_lang)
    return {"language": det_lang, "genre": det_genre, "chapters": chapters}
