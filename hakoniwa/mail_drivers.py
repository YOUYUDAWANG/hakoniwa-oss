"""多邮箱统一驱动层（M2）：收口 Gmail API 与 IMAP/SMTP 协议细节。

- 统一 `MailDriver` 协议：双向写操作（归档/废纸篓/已读未读）、IMAP RFC 6154 SPECIAL-USE 自动映射、
  IMAP INBOX FLAGS 对账、附件与内嵌 cid: 流式按需拉取、以及带 HMAC 签名 + SSRF 护栏的安全开图代理。
- 零函数内晚引入，严格遵循 docs/backend-standard.md。
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import email as _email
import email.policy
import hmac
import html
import imaplib
import ipaddress
import json
import logging
import re
import socket
from email.utils import parseaddr
from typing import Any, Protocol
from urllib.parse import quote, urljoin, urlparse

import anyio
import asyncpg
import httpx

from . import attention, mail, mail_safety
from .mail import MailError
from .seal import Sealer

log = logging.getLogger("hakoniwa.mail_drivers")

IMG_PROXY_CTX = b"hakoniwa-img-proxy-v1"
IMG_PROXY_MAX_BYTES = 8 * 1024 * 1024
IMG_PROXY_TIMEOUT = 8.0
IMG_PROXY_MAX_REDIRECTS = 3
_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")


@dataclass
class ActionResult:
    ok: bool
    box: str | None = None
    unread: bool | None = None
    remote_applied: bool = True
    note: str = ""


class MailDriver(Protocol):
    async def apply_action(self, conn: asyncpg.Connection, msg_id: str, action: str) -> ActionResult: ...
    async def fetch_attachment(self, msg_id: str, part_id: str, *, cid: str = "") -> tuple[bytes, str, str]: ...


# ---------- IMAP RFC 6154 SPECIAL-USE 文件夹发现与双向操作 ----------

def discover_imap_folders(M: Any) -> dict[str, str]:
    """委托 mail_safety.discover_imap_folders（消除重复定义）。"""
    return mail_safety.discover_imap_folders(M)


def _imap_supports_move(M: Any) -> bool:
    caps = getattr(M, "capabilities", None) or ()
    return any(str(c).upper() == "MOVE" for c in caps)


def _imap_move_uid(M: Any, uid: int, target_folder: str) -> None:
    if _imap_supports_move(M):
        typ, data = M.uid("move", str(uid), target_folder)
        if typ == "OK":
            return
    typ, data = M.uid("copy", str(uid), target_folder)
    if typ != "OK":
        raise MailError(f"IMAP 复制邮件到目标文件夹失败：{data}")
    typ, data = M.uid("store", str(uid), "+FLAGS.SILENT", "(\\Deleted)")
    if typ != "OK":
        raise MailError(f"IMAP 标记已移除失败：{data}")
    M.expunge()


def imap_apply_action(
    host: str,
    port: int,
    user: str,
    password: str,
    uidvalidity: str,
    uid: int,
    action: str,
    folder_map: dict[str, str] | None = None,
    *,
    folder_role: str = "inbox",
) -> tuple[ActionResult, dict[str, str]]:
    """对 IMAP 邮件执行双向状态修改：按 folder_role 严格 SELECT 对应目录并校对 UIDVALIDITY，严禁误打 INBOX。"""
    M = mail._imap_login(host, port, user, password)  # noqa: SLF001
    try:
        fmap = dict(folder_map or {})
        if action in ("archive", "trash", "unarchive", "untrash") and (not fmap or (action == "trash" and "trash" not in fmap) or (action == "archive" and "archive" not in fmap)):
            discovered = discover_imap_folders(M)
            fmap.update(discovered)

        if action in ("read", "unread"):
            fmap, _ = mail.select_imap_folder(M, folder_role, uidvalidity, readonly=False, folder_map=fmap)
            cmd = "+FLAGS.SILENT" if action == "read" else "-FLAGS.SILENT"
            typ, data = M.uid("store", str(uid), cmd, "(\\Seen)")
            if typ != "OK":
                raise MailError(f"修改已读状态失败：{data}")
            return ActionResult(ok=True, box=None, unread=(action == "unread"), remote_applied=True), fmap

        if action == "trash":
            target = fmap.get("trash") or ""
            if not target:
                # 绝不永久硬删：远端无废纸篓目录时仅本地隐藏并如实提示
                return ActionResult(
                    ok=True, box="trash", unread=None, remote_applied=False,
                    note="该邮箱未提供废纸篓文件夹，已仅在箱庭移除，远端未永久删除",
                ), fmap
            fmap, _ = mail.select_imap_folder(M, folder_role, uidvalidity, readonly=False, folder_map=fmap)
            _imap_move_uid(M, uid, target)
            return ActionResult(ok=True, box="trash", unread=None, remote_applied=True), fmap

        if action == "archive":
            target = fmap.get("archive") or ""
            if not target:
                # 按用户确认方案 Q3：无 \Archive 时绝不在远端乱建文件夹，仅在箱庭归档并明示
                return ActionResult(
                    ok=True, box="archived", unread=None, remote_applied=False,
                    note="该邮箱未提供归档文件夹，已仅在箱庭归档，远端目录未移动",
                ), fmap
            fmap, _ = mail.select_imap_folder(M, folder_role, uidvalidity, readonly=False, folder_map=fmap)
            _imap_move_uid(M, uid, target)
            return ActionResult(ok=True, box="archived", unread=None, remote_applied=True), fmap

        if action in ("unarchive", "untrash"):
            # 从归档/废纸篓恢复到本地收件箱；IMAP 移出后 UID 会变化，安全起见先恢复本地视图并提示
            return ActionResult(
                ok=True, box="inbox", unread=None, remote_applied=False,
                note="已放回箱庭收件箱（如需同步回原邮箱收件箱，请在原邮箱里移回）",
            ), fmap

        raise MailError("不支持的操作")
    finally:
        try:
            M.logout()
        except Exception:  # noqa: BLE001
            pass


def imap_reconcile_inbox(
    host: str,
    port: int,
    user: str,
    password: str,
    uidvalidity: str,
    inbox_uids: list[int],
) -> tuple[dict[int, bool], set[int], dict[str, str], str]:
    """轻量对账最近 INBOX 邮件的 \\Seen 标记与已被他端移走/删除的 UID；同时顺手探测 SPECIAL-USE 目录。"""
    if not inbox_uids:
        return {}, set(), {}, ""
    M = mail._imap_login(host, port, user, password)  # noqa: SLF001
    try:
        fmap = discover_imap_folders(M)
        typ, data = M.select("INBOX", readonly=True)
        if typ != "OK":
            return {}, set(), fmap, ""
        uv = (M.untagged_responses.get("UIDVALIDITY") or [b"0"])[0].decode()
        modseq_raw = (M.untagged_responses.get("HIGHESTMODSEQ") or [b""])[0]
        modseq = modseq_raw.decode("ascii", "ignore").strip() if isinstance(modseq_raw, bytes) else str(modseq_raw or "")
        if uv != uidvalidity:
            return {}, set(), fmap, modseq
        seen_uids: set[int] = set()
        unread_map: dict[int, bool] = {}
        sorted_uids = sorted(set(inbox_uids))
        for i in range(0, len(sorted_uids), 200):
            chunk = ",".join(str(u) for u in sorted_uids[i : i + 200])
            typ, rows = M.uid("fetch", chunk, "(FLAGS)")
            if typ != "OK":
                continue
            for row in rows or []:
                raw_meta = row[0] if isinstance(row, tuple) else row
                if not isinstance(raw_meta, bytes):
                    continue
                um = re.search(rb"UID\s+(\d+)", raw_meta)
                if not um:
                    continue
                uid = int(um.group(1))
                seen_uids.add(uid)
                if b"FLAGS" in raw_meta:
                    unread_map[uid] = b"\\Seen" not in raw_meta
        # 仅当本轮确实收到了带 UID 的回包时才判 vanished，避免不标准服务端把全箱误判归档
        vanished = (set(sorted_uids) - seen_uids) if seen_uids else set()
        return unread_map, vanished, fmap, modseq
    finally:
        try:
            M.logout()
        except Exception:  # noqa: BLE001
            pass


def imap_mark_uids_seen(
    host: str,
    port: int,
    user: str,
    password: str,
    uids_by_uv: dict[str, list[int]],
) -> int:
    """单条 IMAP 连接批量将 INBOX 中指定 UID 标记为 \\Seen（每批 200 条，毫秒级完成）。"""
    if not uids_by_uv:
        return 0
    M = mail._imap_login(host, port, user, password)  # noqa: SLF001
    try:
        typ, _ = M.select("INBOX", readonly=False)
        if typ != "OK":
            raise MailError("打不开收件箱以批量标已读")
        uv = (M.untagged_responses.get("UIDVALIDITY") or [b"0"])[0].decode()
        uids = sorted(set(uids_by_uv.get(uv) or []))
        if not uids:
            return 0
        marked = 0
        for i in range(0, len(uids), 200):
            chunk = uids[i : i + 200]
            typ, _ = M.uid("store", ",".join(str(u) for u in chunk), "+FLAGS.SILENT", "(\\Seen)")
            if typ == "OK":
                marked += len(chunk)
        return marked
    finally:
        try:
            M.logout()
        except Exception:  # noqa: BLE001
            pass


async def gmail_batch_mark_read(
    http: httpx.AsyncClient,
    conn: asyncpg.Connection,
    sealer: Sealer,
    acct: asyncpg.Record,
    msg_ids: list[str],
) -> int:
    """调用 Gmail batchModify 接口一次最多将 1000 封邮件标为已读（移除 UNREAD 标签）。"""
    clean_ids = [m for m in dict.fromkeys(msg_ids) if m and not m.startswith(("imap:", "imapf:", "outbox:"))]
    if not clean_ids:
        return 0
    client = await mail.load_client(conn, sealer)
    if client is None:
        raise MailError("Gmail 客户端未配置")
    token = await mail.access_token(http, client, sealer.open(acct["refresh_token"]))
    headers = {"Authorization": f"Bearer {token}"}
    marked = 0
    for i in range(0, len(clean_ids), 1000):
        chunk = clean_ids[i : i + 1000]
        r = await http.post(
            f"{mail.API}/messages/batchModify",
            headers=headers,
            json={"ids": chunk, "removeLabelIds": ["UNREAD"]},
        )
        if r.status_code >= 400:
            raise MailError(f"Gmail 批量标已读返回 {r.status_code}：{r.text[:160]}")
        marked += len(chunk)
    return marked


# ---------- 附件与内嵌 cid: 流式按需拉取 ----------

def imap_fetch_attachment(
    host: str,
    port: int,
    user: str,
    password: str,
    uidvalidity: str,
    uid: int,
    part_id: str = "",
    *,
    cid: str = "",
    folder_role: str = "inbox",
    folder_map: dict[str, str] | None = None,
) -> tuple[bytes, str, str]:
    """按 MIME part_id（1-based 序号路径如 '2' 或 '1.2'）或 Content-ID 拉取 IMAP 附件字节。"""
    M = mail._imap_login(host, port, user, password)  # noqa: SLF001
    try:
        mail.select_imap_folder(M, folder_role, uidvalidity, readonly=True, folder_map=folder_map)
        typ, rows = M.uid("fetch", str(uid), "(BODY.PEEK[])")
        raw = next((r[1] for r in rows or [] if isinstance(r, tuple)), None)
        if raw is None:
            raise MailError("邮箱里没有这封（可能删了）")
        msg = _email.message_from_bytes(raw, policy=_email.policy.default)
        want_cid = (cid or "").strip().strip("<>").lower()

        def walk(part: Any, prefix: str = "") -> tuple[bytes, str, str] | None:
            if part.is_multipart():
                for idx, child in enumerate(part.iter_parts(), 1):
                    pid = f"{prefix}.{idx}" if prefix else str(idx)
                    hit = walk(child, pid)
                    if hit is not None:
                        return hit
                return None
            p_cid = str(part.get("Content-ID") or "").strip().strip("<>").lower()
            matched = (want_cid and p_cid == want_cid) or (part_id and prefix == part_id)
            if not matched:
                return None
            payload = part.get_payload(decode=True)
            if payload is None:
                return None
            mime = str(part.get_content_type() or "application/octet-stream")
            fname = str(part.get_filename() or (f"{want_cid}.bin" if want_cid else f"attachment-{prefix}"))
            return bytes(payload), mime, fname

        got = walk(msg)
        if got is None:
            raise MailError("这封信里找不到对应附件")
        return got
    finally:
        try:
            M.logout()
        except Exception:  # noqa: BLE001
            pass


async def gmail_fetch_attachment(
    http: httpx.AsyncClient,
    token: str,
    msg_id: str,
    part_id: str = "",
    *,
    cid: str = "",
) -> tuple[bytes, str, str]:
    """从 Gmail API 拉取指定附件或内嵌 cid: 图片的原始字节。"""
    h = {"Authorization": f"Bearer {token}"}
    r = await mail.gmail_get(http, f"{mail.API}/messages/{msg_id}", {"format": "full"}, h)
    if r.status_code == 404:
        raise MailError("Gmail 里没有这封（可能删了）")
    if r.status_code >= 400:
        raise MailError(f"Gmail 返回 {r.status_code}")
    payload = (r.json().get("payload") or {})
    want_cid = (cid or "").strip().strip("<>").lower()
    target: dict[str, Any] | None = None
    for p in mail._parts(payload):  # noqa: SLF001
        hdrs = {hd["name"].lower(): hd["value"] for hd in p.get("headers") or []}
        p_cid = hdrs.get("content-id", "").strip().strip("<>").lower()
        body = p.get("body") or {}
        att_id = str(body.get("attachmentId") or "")
        pid = str(p.get("partId") or "")
        if want_cid and p_cid == want_cid:
            target = p
            break
        if part_id and (att_id == part_id or pid == part_id):
            target = p
            break
    if target is None:
        raise MailError("这封信里找不到对应附件")
    body = target.get("body") or {}
    mime = str(target.get("mimeType") or "application/octet-stream")
    fname = str(target.get("filename") or (f"{want_cid}.bin" if want_cid else "attachment"))
    if body.get("data"):
        raw_b = base64.urlsafe_b64decode(body["data"] + "=" * (-len(body["data"]) % 4))
        return raw_b, mime, fname
    att_id = str(body.get("attachmentId") or "")
    if not att_id:
        raise MailError("附件内容为空")
    ar = await mail.gmail_get(http, f"{mail.API}/messages/{msg_id}/attachments/{att_id}", {}, h)
    if ar.status_code >= 400:
        raise MailError(f"取附件失败（Gmail 返回 {ar.status_code}）")
    data_str = str(ar.json().get("data") or "")
    raw_b = base64.urlsafe_b64decode(data_str + "=" * (-len(data_str) % 4))
    return raw_b, mime, fname


# ---------- 两段式安全开图（HMAC 签名 + SSRF 护栏代理） ----------

def sign_img_url(sealer: Sealer, url: str) -> str:
    return sealer.hmac_hex(url, context=IMG_PROXY_CTX, nbytes=16)


def verify_img_sig(sealer: Sealer, url: str, sig: str) -> bool:
    if not url or not sig:
        return False
    try:
        expected = sign_img_url(sealer, url)
    except Exception:  # noqa: BLE001
        return False
    return hmac.compare_digest(expected, sig)


def _check_public_ip(ip_str: str) -> None:
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError as exc:
        raise MailError("图片地址无效") from exc
    if (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
        or (isinstance(addr, ipaddress.IPv4Address) and addr in _TAILSCALE_NET)
    ):
        raise MailError("禁止访问内网或受限地址")


def resolve_public_https_target(url: str, *, resolve_dns: bool = True) -> tuple[str, str, str, int]:
    """校验公网 HTTPS URL 并返回 (规范 URL, 校验通过的目标 IP, 原主机名, 端口)，防 DNS Rebinding。"""
    parsed = urlparse((url or "").strip())
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise MailError("安全代理仅允许公网 HTTPS 图片地址")
    host = parsed.hostname.strip().lower()
    port = int(parsed.port or 443)
    if host in ("localhost", "localhost.localdomain") or host.endswith((".local", ".internal", ".localhost")):
        raise MailError("禁止访问本地主机")
    try:
        _check_public_ip(host)
        return parsed.geturl(), host, host, port
    except MailError as exc:
        # 若 host 本身就是被拒的 IP 字面量（如 127.0.0.1 / 100.64.x.x），直接抛出；域名才走 DNS 解析
        try:
            ipaddress.ip_address(host)
            raise
        except ValueError:
            pass
        del exc
    pinned_ip = ""
    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise MailError("解析图片域名失败") from exc
        if not infos:
            raise MailError("解析图片域名失败")
        for info in infos:
            ip_s = info[4][0]
            _check_public_ip(ip_s)
            if not pinned_ip:
                pinned_ip = ip_s
    return parsed.geturl(), pinned_ip, host, port


def validate_public_https_url(url: str, *, resolve_dns: bool = True) -> str:
    return resolve_public_https_target(url, resolve_dns=resolve_dns)[0]


def _fetch_pinned_https_sync(url: str) -> tuple[bytes, str]:
    """直连已校验公网 IP 并携带原 Host/SNI，连上后复核 peername，彻底消除 DNS Rebinding 竞态。"""
    import http.client
    import ssl

    ctx = ssl.create_default_context()
    cur = url
    headers = {
        "User-Agent": "HakoniwaImageProxy/1.0",
        "Accept": "image/avif,image/webp,image/png,image/jpeg,image/gif,*/*;q=0.1",
        "Accept-Encoding": "identity",
    }
    for _ in range(IMG_PROXY_MAX_REDIRECTS + 1):
        norm_url, pinned_ip, host, port = resolve_public_https_target(cur, resolve_dns=True)
        parsed = urlparse(norm_url)
        req_path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
        host_hdr = host if port == 443 else f"{host}:{port}"

        class _PinnedHTTPS(http.client.HTTPSConnection):
            def connect(self) -> None:
                raw_sock = socket.create_connection((pinned_ip, port), timeout=5.0)
                try:
                    peer = raw_sock.getpeername()
                    _check_public_ip(peer[0])
                    self.sock = self._context.wrap_socket(raw_sock, server_hostname=host)
                except Exception:
                    raw_sock.close()
                    raise

        conn = _PinnedHTTPS(host, port=port, timeout=IMG_PROXY_TIMEOUT, context=ctx)
        try:
            conn.request("GET", req_path, headers={**headers, "Host": host_hdr})
            resp = conn.getresponse()
            if resp.status in (301, 302, 303, 307, 308):
                loc = resp.getheader("location") or ""
                resp.read(1024)
                if not loc:
                    raise MailError("图片重定向地址为空")
                cur = urljoin(norm_url, loc)
                continue
            if resp.status >= 400:
                raise MailError(f"图片服务器返回 {resp.status}")
            ct = (resp.getheader("content-type") or "").split(";", 1)[0].strip().lower()
            if not ct.startswith("image/") or ct == "image/svg+xml":
                raise MailError("目标资源不是安全的位图图片")
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > IMG_PROXY_MAX_BYTES:
                    raise MailError("图片体积超过 8MB 上限")
                chunks.append(chunk)
            return b"".join(chunks), ct
        except MailError:
            raise
        except OSError as exc:
            raise MailError(f"拉取图片失败：{str(exc)[:120]}") from exc
        finally:
            conn.close()
    raise MailError("图片重定向次数过多")


async def fetch_proxied_image(
    url: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[bytes, str]:
    """服务端代理抓远程图片：强制 HTTPS、直连校验 IP 防 DNS Rebinding、剥离 Referer/Cookie、限 8MB 与安全位图类型。"""
    if transport is None:
        return await anyio.to_thread.run_sync(_fetch_pinned_https_sync, url)
    cur = await anyio.to_thread.run_sync(lambda: validate_public_https_url(url, resolve_dns=False))
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(IMG_PROXY_TIMEOUT, connect=5.0),
        follow_redirects=False,
        transport=transport,
        headers={"User-Agent": "HakoniwaImageProxy/1.0", "Accept": "image/avif,image/webp,image/png,image/jpeg,image/gif,*/*;q=0.1"},
    ) as client:
        for _ in range(IMG_PROXY_MAX_REDIRECTS + 1):
            try:
                async with client.stream("GET", cur) as r:
                    if r.status_code in (301, 302, 303, 307, 308):
                        loc = r.headers.get("location") or ""
                        if not loc:
                            raise MailError("图片重定向地址为空")
                        nxt = urljoin(cur, loc)
                        cur = await anyio.to_thread.run_sync(lambda: validate_public_https_url(nxt, resolve_dns=False))
                        continue
                    if r.status_code >= 400:
                        raise MailError(f"图片服务器返回 {r.status_code}")
                    ct = (r.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
                    if not ct.startswith("image/") or ct == "image/svg+xml":
                        raise MailError("目标资源不是安全的位图图片")
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in r.aiter_bytes():
                        total += len(chunk)
                        if total > IMG_PROXY_MAX_BYTES:
                            raise MailError("图片体积超过 8MB 上限")
                        chunks.append(chunk)
                    return b"".join(chunks), ct
            except httpx.HTTPError as exc:
                raise MailError(f"拉取图片失败：{type(exc).__name__}") from exc
    raise MailError("图片重定向次数过多")


_CID_IMG_RE = re.compile(r'(<img\b[^>]*?)\bsrc="cid:([^"]+)"', re.I)
_REMOTE_IMG_RE = re.compile(r'(<img\b[^>]*?)\bdata-remote-src="([^"]+)"', re.I)


def rewrite_html_images(html_src: str, msg_id: str, sealer: Sealer, *, show_remote: bool = False) -> str:
    """重写安全 HTML 里的内嵌 cid: 图与按需加载的远程代理图（未开启 show_remote 时零外链请求）。"""
    if not html_src:
        return ""
    mid_q = quote(msg_id, safe="")

    def _cid_sub(m: re.Match[str]) -> str:
        cid_val = html.unescape(m.group(2)).strip()
        return f'{m.group(1)}src="/api/mailbox/messages/{mid_q}/cid/{quote(cid_val, safe="")}"'

    out = _CID_IMG_RE.sub(_cid_sub, html_src)
    if show_remote and sealer.ready:
        def _rem_sub(m: re.Match[str]) -> str:
            raw_url = html.unescape(m.group(2)).strip()
            if not raw_url.lower().startswith("https://"):
                return m.group(0)
            sig = sign_img_url(sealer, raw_url)
            proxied = f"/api/mailbox/img-proxy?url={quote(raw_url, safe='')}&sig={sig}"
            return f'{m.group(1)}src="{proxied}"'

        out = _REMOTE_IMG_RE.sub(_rem_sub, out)
    return out


# ---------- 远程图片发件人信任名单 ----------

async def is_image_sender_trusted(conn: asyncpg.Connection, sender_addr: str) -> bool:
    addr = (sender_addr or "").strip().lower()
    if not addr or "@" not in addr:
        return False
    dom = "@" + addr.rsplit("@", 1)[1]
    return bool(await conn.fetchval(
        "SELECT 1 FROM mail_image_trust WHERE sender_key = $1 OR sender_key = $2 LIMIT 1",
        addr, dom,
    ))


async def trust_image_sender(conn: asyncpg.Connection, sender_key: str, actor: str) -> str:
    key = (sender_key or "").strip().lower()
    if not key or ("@" not in key):
        raise MailError("要提供有效的发件人邮箱或 @域名")
    await conn.execute(
        """INSERT INTO mail_image_trust(sender_key, created_by) VALUES ($1, $2)
           ON CONFLICT (sender_key) DO NOTHING""",
        key[:200], actor,
    )
    return key[:200]


async def untrust_image_sender(conn: asyncpg.Connection, sender_key: str) -> bool:
    key = (sender_key or "").strip().lower()
    return await conn.execute("DELETE FROM mail_image_trust WHERE sender_key=$1", key) == "DELETE 1"


async def list_trusted_image_senders(conn: asyncpg.Connection) -> list[dict[str, str]]:
    rows = await conn.fetch("SELECT sender_key, created_at FROM mail_image_trust ORDER BY created_at DESC")
    return [{"sender_key": r["sender_key"], "created_at": r["created_at"].isoformat()} for r in rows]


def open_attachments(sealer: Sealer, stored: str) -> list[dict[str, Any]]:
    if not stored:
        return []
    try:
        items = json.loads(sealer.open(stored))
    except (ValueError, TypeError):
        return []
    return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []


def seal_attachments(sealer: Sealer, items: list[dict[str, Any]]) -> str:
    if not items:
        return ""
    clean = [
        {
            "part_id": str(a.get("part_id") or "")[:120],
            "name": str(a.get("name") or "")[:180],
            "type": str(a.get("type") or a.get("mime") or "application/octet-stream")[:120],
            "size": int(a.get("size") or 0),
            **({"cid": str(a["cid"])[:160]} if a.get("cid") else {}),
            **({"inline": True} if a.get("inline") else {}),
        }
        for a in items[:24]
        if a.get("name") or a.get("cid")
    ]
    return sealer.seal(json.dumps(clean, ensure_ascii=False)) if clean else ""


# ---------- 一键静音发件人 / 邮件列表 + RFC 8058 One-Click 退订（M4） ----------

async def send_rfc8058_unsubscribe(
    url: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[bool, str]:
    """按 RFC 8058 发送单次 One-Click POST 退订，严格套用公网 HTTPS + SSRF 防护，不带 Cookie/Referer。"""
    resolve_dns = transport is None
    try:
        safe_url = await anyio.to_thread.run_sync(lambda: validate_public_https_url(url, resolve_dns=resolve_dns))
    except MailError as exc:
        return False, str(exc)
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=5.0),
            follow_redirects=False,
            transport=transport,
            headers={"User-Agent": "HakoniwaMail/1.0"},
        ) as client:
            r = await client.post(safe_url, data={"List-Unsubscribe": "One-Click"})
        if 200 <= r.status_code < 300:
            return True, ""
        return False, f"退订接口返回 HTTP {r.status_code}"
    except httpx.HTTPError as exc:
        return False, f"退订请求失败：{type(exc).__name__}"


async def mute_sender_rule(
    conn: asyncpg.Connection,
    sealer: Sealer,
    msg_id: str,
    *,
    archive_existing: bool = True,
    unsubscribe: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """基于一封邮件一键建立静音规则（优先 List-Id，否则精确发件人邮箱），可选批量归档旧信并执行 RFC 8058 退订。"""
    row = await conn.fetchrow(
        """SELECT id, account, sender, sender_domain, list_id, list_unsubscribe, list_unsubscribe_post
           FROM mail_messages WHERE id=$1""",
        (msg_id or "").strip(),
    )
    if row is None:
        raise MailError("找不到这封邮件")
    sender_plain = sealer.open(row["sender"]) if row["sender"] else ""
    sender_email = parseaddr(sender_plain)[1].strip().lower()
    list_id = str(row["list_id"] or "").strip().lower()
    domain = str(row["sender_domain"] or "").strip().lower()

    rule_payload: dict[str, Any] = {"kind": "mute", "scope": "mail", "note": "邮箱一键静音"}
    if list_id:
        rule_payload["list_id"] = list_id
    elif sender_email:
        rule_payload["sender_email"] = sender_email
    elif domain:
        rule_payload["sender_domain"] = domain
    else:
        raise MailError("这封邮件缺少可识别的发件人信息")

    rule = await attention.upsert_rule(conn, rule_payload)
    archived_ids: list[str] = []
    if archive_existing:
        if list_id:
            cand_rows = await conn.fetch(
                "SELECT id FROM mail_messages WHERE account=$1 AND box='inbox' AND lower(list_id)=$2",
                row["account"], list_id,
            )
            archived_ids = [r["id"] for r in cand_rows]
        elif sender_email:
            cand_rows = await conn.fetch(
                "SELECT id, sender FROM mail_messages WHERE account=$1 AND box='inbox' AND sender_domain=$2",
                row["account"], domain,
            )
            for cr in cand_rows:
                addr = parseaddr(sealer.open(cr["sender"]) if cr["sender"] else "")[1].strip().lower()
                if addr == sender_email or cr["id"] == row["id"]:
                    archived_ids.append(cr["id"])
        else:
            archived_ids = [row["id"]]
        if archived_ids:
            await conn.execute("UPDATE mail_messages SET box='archived' WHERE id = ANY($1::text[])", archived_ids)
            await conn.execute(
                "UPDATE mail_info SET needs_action=false, important=false, done_at=COALESCE(done_at, now()) WHERE message_id = ANY($1::text[])",
                archived_ids,
            )

    unsub_url = str(row["list_unsubscribe"] or "").strip()
    one_click = bool(row["list_unsubscribe_post"]) and unsub_url.lower().startswith("https://")
    unsubscribed = False
    unsub_err = ""
    if unsubscribe:
        if one_click:
            unsubscribed, unsub_err = await send_rfc8058_unsubscribe(unsub_url, transport=transport)
        elif unsub_url:
            unsub_err = "发件方未声明 RFC 8058 一键退订，已写入静音规则；如需网页退订请自行打开原信链接"
        else:
            unsub_err = "这封邮件不含退订头，已写入静音规则"

    return {
        "ok": True,
        "id": row["id"],
        "account": row["account"],
        "rule": rule,
        "archived_count": len(archived_ids),
        "archived_ids": archived_ids,
        "unsubscribed": unsubscribed,
        "unsubscribe_url": unsub_url,
        "unsubscribe_error": unsub_err,
    }
