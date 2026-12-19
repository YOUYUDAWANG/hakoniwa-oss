"""External-key utilities. Never enter a companion session or delegate a privileged tool."""
from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import ssl
import tempfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urldefrag, urljoin, urlsplit
from uuid import uuid4

import anyio
from starlette.requests import Request
from starlette.routing import Route

from .auth import Principal, ScopeError
from .http_core import _json, api, register_error, state
from .wish_radar import validate_public_url

# Audited read-only page families, not a general outbound proxy. No query, auth, files, JS or subresources.
PUBLIC_PAGES = frozenset({
    "https://example.com/",
    "https://www.iana.org/help/example-domains",
    "https://www.iana.org/domains/reserved",
})
_ARXIV_ID = r"(?:[0-9]{4}\.[0-9]{4,5}|[a-z][a-z0-9.-]{0,34}/[0-9]{7})(?:v[1-9][0-9]{0,3})?"
_ARXIV_PAGES = re.compile(rf"/(?:abs|html)/{_ARXIV_ID}|/list/[a-zA-Z0-9.-]{{1,50}}/(?:recent|new|current)")
MAX_HTML = 128 * 1024
_BROWSE_LIMIT = anyio.CapacityLimiter(2)


class BrowseFailed(Exception):
    pass


def _page(value: str) -> str:
    if value in ("https://example.com", "https://arxiv.org"):
        value += "/"
    if value in PUBLIC_PAGES or value == "https://arxiv.org/":
        return value
    # Validate the original string: parser normalization must not hide userinfo,
    # queries, encoded path separators, whitespace or non-default ports.
    prefix = "https://arxiv.org"
    if value.startswith(prefix) and _ARXIV_PAGES.fullmatch(value[len(prefix):]):
        return value
    raise ScopeError("仅允许已列入清单的公开网页")


async def _body(request: Request, required: set[str], optional: set[str]) -> dict:
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 4096:
            raise ValueError("协作请求太长")
        raw.extend(chunk)
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise ValueError("需要 JSON 对象") from exc
    if (not isinstance(data, dict) or not required <= data.keys()
            or not data.keys() <= required | optional or not all(isinstance(v, str) for v in data.values())):
        raise ValueError("协作请求字段不支持")
    return data


def _binding(who: Principal) -> int:
    ids = state.settings.external_collab_key_ids
    if (not 1 <= len(ids) <= 2 or len(set(ids)) != len(ids) or min(ids) <= 0
            or who.kind != "key" or who.via != "key" or who.key_id not in ids):
        raise ScopeError("此 key 未获外部协作权限")
    assert who.key_id is not None
    return who.key_id


async def _active(conn, key_id: int) -> None:
    if not await conn.fetchval("SELECT id FROM api_keys WHERE id=$1 AND revoked_at IS NULL FOR SHARE", key_id):
        raise ScopeError("此 key 未获外部协作权限")


def _one_page(url: str) -> tuple[int, str, bytes]:
    _page(url)
    _, addresses = validate_public_url(url)
    ip = next((a for a in addresses if ipaddress.ip_address(a).version == 4), None)
    if ip is None:
        raise BrowseFailed("公开网页暂不可读")
    target = urlsplit(url)
    host = target.netloc

    class PinnedHTTPS(http.client.HTTPSConnection):
        def connect(self):
            raw = socket.create_connection((ip, 443), timeout=4)
            try:
                if raw.getpeername()[0] != ip:
                    raise OSError("unexpected peer")
                self.sock = self._context.wrap_socket(raw, server_hostname=host)
            except BaseException:
                raw.close()
                raise

    conn = PinnedHTTPS(host, timeout=4, context=ssl.create_default_context())
    try:
        conn.request("GET", target.path or "/", headers={"Accept": "text/html", "Accept-Encoding": "identity"})
        res = conn.getresponse()
        if res.status in (301, 302, 303, 307, 308):
            return res.status, res.getheader("Location", ""), b""
        if (res.status != 200 or res.getheader("Content-Type", "").split(";")[0].strip().lower() != "text/html"
                or res.getheader("Content-Encoding", "identity").lower() != "identity"):
            raise BrowseFailed("公开网页未返回可读 HTML")
        data = res.read(MAX_HTML + 1)
        if len(data) > MAX_HTML:
            raise BrowseFailed("公开网页超过读取上限")
        return res.status, "", data
    finally:
        conn.close()


class _TextPage(HTMLParser):
    def __init__(self, url: str):
        super().__init__(convert_charrefs=True)
        self.url = url
        self.hidden: list[str] = []
        self.text: list[str] = []
        self.links: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "template", "form", "noscript"}:
            self.hidden.append(tag)
        if tag == "a" and not self.hidden:
            href = dict(attrs).get("href")
            try:
                link = _page(urldefrag(urljoin(self.url, href))[0]) if href else ""
            except (ValueError, ScopeError):
                return
            if link and link not in self.links and len(self.links) < 32:
                self.links.append(link)

    def handle_endtag(self, tag):
        if self.hidden and tag == self.hidden[-1]:
            self.hidden.pop()

    def handle_data(self, data):
        if not self.hidden and (chunk := data.strip()):
            self.text.append(chunk)


def _read_page(url: str) -> dict:
    for _ in range(3):
        try:
            status, redirect, raw = _one_page(_page(url))
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise BrowseFailed("公开网页暂不可读") from exc
        if status == 200:
            page = _TextPage(url)
            page.feed(raw.decode("utf-8", errors="replace"))
            return {"url": url, "text": " ".join(" ".join(page.text).split())[:6000], "links": page.links}
        if not redirect:
            break
        url = _page(urljoin(url, redirect))
    raise BrowseFailed("公开网页重定向未完成")


def _write_readback(data: bytes) -> str:
    # Private per-operation directory; the caller cannot select a path, persist it, or overwrite a file.
    with tempfile.TemporaryDirectory(prefix="hk-collab-") as directory:
        path = Path(directory) / "test.txt"
        with path.open("xb") as output:
            output.write(data)
        return path.read_bytes().decode("utf-8")


@api(("read", "write", "sealed"), audit_writes=False)
async def browse(request: Request, who: Principal):
    key_id = _binding(who)
    body = await _body(request, {"url"}, {"follow"})
    url = _page(body["url"])
    link = _page(body["follow"]) if "follow" in body else None
    async with state.pool.acquire() as conn, conn.transaction():
        await _active(conn, key_id)
    result = await anyio.to_thread.run_sync(_read_page, url, limiter=_BROWSE_LIMIT)
    if link:
        if link not in result["links"]:
            raise ScopeError("此链接不在当前页面的可跟随链接中")
        async with state.pool.acquire() as conn, conn.transaction():
            await _active(conn, key_id)
        result = await anyio.to_thread.run_sync(_read_page, link, limiter=_BROWSE_LIMIT)
    return _json(200, result)


@api(("read", "write", "sealed"), audit_writes=False)
async def test_file(request: Request, who: Principal):
    key_id = _binding(who)
    body = await _body(request, {"text"}, set())
    data = body["text"].encode("utf-8")
    if not 1 <= len(data) <= 1024:
        raise ValueError("临时测试文件需为 1 至 1024 字节")
    operation = str(uuid4())
    action = "external_collab.test_file"
    target = f"sandbox:{operation}/test.txt"
    # Durable intent audit before writing. No test text or key material in the audit.
    async with state.pool.acquire() as conn, conn.transaction():
        await _active(conn, key_id)
        record = await conn.fetchval(
            "INSERT INTO audit_log(actor, action, params, result, ok) VALUES ($1,$2,$3,$4,false) RETURNING id",
            who.actor, action, {"key_id": key_id, "turn_id": operation, "target": target}, {"status": "started"},
        )
    async with state.pool.acquire() as conn, conn.transaction():
        await _active(conn, key_id)
        text = await anyio.to_thread.run_sync(_write_readback, data)
        await conn.execute("UPDATE audit_log SET result=$1, ok=true WHERE id=$2", {"status": "read_back"}, record)
    return _json(200, {"turn_id": operation, "target": target, "text": text})


def routes():
    register_error(BrowseFailed, 502, "public_browse_failed")
    return [
        Route("/api/external-collab/browse", browse, methods=["POST"]),
        Route("/api/external-collab/test-file", test_file, methods=["POST"]),
    ]
