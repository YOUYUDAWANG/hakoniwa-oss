"""饭耳 FanEar 的 WebDAV 保存位置（见 050 迁移）：箱庭在 /dav/fanear 下扮一个最小的 WebDAV 服务器。

饭耳在手机上（设置 › 存储 › 添加保存位置 › NAS）把每天的文字和足迹直接传上来，不经过电脑。
用户名随便填，密码就是饭耳 Webhook 那把密钥（HAKONIWA_FANEAR_WEBHOOK_SECRET）：一把密钥管「饭耳 → 箱庭」的两条路。
文件内容加密存在 fanear_files 表里，不落磁盘。录音不收：超过 MAX_FILE 的文件回 507。

只做饭耳用得到的：OPTIONS、PROPFIND（Depth 0/1）、MKCOL、PUT、GET、HEAD、DELETE、MOVE。没有锁。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
from datetime import datetime, timezone
from email.utils import format_datetime
from typing import Any
from urllib.parse import quote, unquote, urlsplit
from xml.sax.saxutils import escape

import asyncpg

from .seal import Sealer

PREFIX = "/dav/fanear"
MAX_FILE = 8 * 1024 * 1024   # 文字和足迹远到不了。挡录音不能靠它：一块 15 分钟的录音约 7.3MB，比这个小
AUDIO = (".m4a", ".aac", ".mp3", ".wav", ".caf", ".opus", ".flac")


def is_audio(path: str, head: bytes = b"") -> bool:
    """是不是录音：看后缀，也看文件开头。只看后缀不够——饭耳先用临时名传完再改名，
    2026-11-11 上线当天 61 段录音就是这样绕过后缀检查存进来的。"""
    if path.lower().endswith(AUDIO):
        return True
    return (head[4:8] == b"ftyp"                                  # m4a / mp4
            or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xF6 == 0xF0)   # AAC（ADTS）
            or head[:4] in (b"RIFF", b"caff", b"OggS", b"fLaC") or head[:3] == b"ID3")
METHODS = ["OPTIONS", "PROPFIND", "MKCOL", "PUT", "GET", "HEAD", "DELETE", "MOVE"]


def check_basic(secret: str, header: str | None) -> bool:
    if not secret or not header or not header.lower().startswith("basic "):
        return False
    try:
        password = base64.b64decode(header[6:].strip(), validate=True).decode("utf-8").partition(":")[2]
    except (binascii.Error, UnicodeDecodeError):
        return False
    return hmac.compare_digest(password.encode(), secret.encode())


def clean(raw: str) -> str | None:
    """URL 里的路径 → 表里的 path。带 .. 的、空段的一律不认。"""
    path = unquote(raw)
    if path.startswith(PREFIX):
        path = path[len(PREFIX):]
    parts = [p for p in path.split("/") if p]
    if any(p in (".", "..") or "\x00" in p for p in parts) or len("/".join(parts)) > 900:
        return None
    return "/".join(parts)


def href(path: str, is_dir: bool) -> str:
    tail = quote(path, safe="/")
    return PREFIX + ("/" + tail if tail else "") + ("/" if is_dir else "")


def http_date(at: datetime) -> str:
    return format_datetime(at.astimezone(timezone.utc), usegmt=True)


def _prop(path: str, row: dict[str, Any]) -> str:
    name = escape(path.rsplit("/", 1)[-1])
    modified = http_date(row["updated_at"])
    if row["is_dir"]:
        body = "<D:resourcetype><D:collection/></D:resourcetype>"
    else:
        body = (f"<D:resourcetype/><D:getcontentlength>{row['bytes']}</D:getcontentlength>"
                f"<D:getetag>\"{row['etag']}\"</D:getetag><D:getcontenttype>application/octet-stream</D:getcontenttype>")
    return (f"<D:response><D:href>{escape(href(path, row['is_dir']))}</D:href><D:propstat><D:prop>"
            f"<D:displayname>{name}</D:displayname><D:getlastmodified>{modified}</D:getlastmodified>{body}"
            f"</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>")


async def _entry(conn: asyncpg.Connection, path: str) -> dict[str, Any] | None:
    """这个路径是什么：根目录和「下面有东西」的路径都算目录，哪怕没有显式建过。"""
    if path == "":
        at = await conn.fetchval("SELECT max(updated_at) FROM fanear_files")
        return {"is_dir": True, "bytes": 0, "etag": "", "updated_at": at or datetime.now(timezone.utc)}
    row = await conn.fetchrow("SELECT is_dir, bytes, etag, updated_at FROM fanear_files WHERE path = $1", path)
    if row:
        return dict(row)
    at = await conn.fetchval("SELECT max(updated_at) FROM fanear_files WHERE left(path, $2) = $1", path + "/", len(path) + 1)
    return {"is_dir": True, "bytes": 0, "etag": "", "updated_at": at} if at else None


async def propfind(conn: asyncpg.Connection, path: str, depth: str) -> str | None:
    me = await _entry(conn, path)
    if me is None:
        return None
    out = [_prop(path, me)]
    if me["is_dir"] and depth != "0":
        base = path + "/" if path else ""
        rows = await conn.fetch(
            "SELECT path, is_dir, bytes, etag, updated_at FROM fanear_files WHERE left(path, $2) = $1 ORDER BY path", base, len(base))
        seen: dict[str, dict[str, Any]] = {}
        for r in rows:
            first, _, rest = r["path"][len(base):].partition("/")
            child = base + first
            if rest:   # 更深处的文件：它的上一层算一个目录
                cur = seen.get(child)
                if cur is None or (cur["is_dir"] and r["updated_at"] > cur["updated_at"]):
                    seen[child] = {"is_dir": True, "bytes": 0, "etag": "", "updated_at": r["updated_at"]}
            else:
                seen[child] = dict(r)
        out += [_prop(p, row) for p, row in sorted(seen.items())]
    return '<?xml version="1.0" encoding="utf-8"?><D:multistatus xmlns:D="DAV:">' + "".join(out) + "</D:multistatus>"


async def put(conn: asyncpg.Connection, sealer: Sealer, path: str, body: bytes) -> bool:
    """存一个文件，返回是不是新建的。"""
    etag = hashlib.sha256(body).hexdigest()[:32]
    return bool(await conn.fetchval(
        """INSERT INTO fanear_files(path, is_dir, content, bytes, etag) VALUES ($1, false, $2, $3, $4)
           ON CONFLICT (path) DO UPDATE SET is_dir = false, content = EXCLUDED.content, bytes = EXCLUDED.bytes,
             etag = EXCLUDED.etag, updated_at = now(),
             read_at = CASE WHEN fanear_files.etag = EXCLUDED.etag THEN fanear_files.read_at ELSE NULL END
           RETURNING xmax = 0""",
        path, sealer.seal(base64.b64encode(body).decode()), len(body), etag))


async def get(conn: asyncpg.Connection, sealer: Sealer, path: str) -> tuple[bytes, str, datetime] | None:
    row = await conn.fetchrow("SELECT content, etag, updated_at FROM fanear_files WHERE path = $1 AND NOT is_dir", path)
    if row is None:
        return None
    return base64.b64decode(sealer.open(row["content"])), row["etag"], row["updated_at"]


async def mkcol(conn: asyncpg.Connection, path: str) -> bool:
    if await _entry(conn, path) is not None:
        return False
    await conn.execute("INSERT INTO fanear_files(path, is_dir) VALUES ($1, true) ON CONFLICT DO NOTHING", path)
    return True


async def delete(conn: asyncpg.Connection, path: str) -> bool:
    done = await conn.execute("DELETE FROM fanear_files WHERE path = $1 OR left(path, $3) = $2", path, path + "/", len(path) + 1)
    return not done.endswith(" 0")


async def move(conn: asyncpg.Connection, src: str, dst: str, overwrite: bool) -> int:
    """返回 HTTP 状态：201 新建、204 盖掉了原有的、404 源不存在、412 目标已有且不许覆盖、507 目标是录音。"""
    if await _entry(conn, src) is None:
        return 404
    if is_audio(dst):   # 临时名传上来的东西要改名成录音：不收，连临时文件一起丢掉
        await delete(conn, src)
        return 507
    existed = await _entry(conn, dst) is not None
    if existed and not overwrite:
        return 412
    async with conn.transaction():
        if existed:
            await delete(conn, dst)
        await conn.execute("UPDATE fanear_files SET path = $2, read_at = NULL, updated_at = now() WHERE path = $1", src, dst)
        await conn.execute("UPDATE fanear_files SET path = $2 || substr(path, $3), read_at = NULL WHERE left(path, $4) = $1",
                           src + "/", dst + "/", len(src) + 2, len(src) + 1)
    return 204 if existed else 201


def destination(header: str | None) -> str | None:
    return clean(urlsplit(header).path) if header else None
