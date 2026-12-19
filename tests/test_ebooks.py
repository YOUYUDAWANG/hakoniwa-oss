"""电子书能力测试（Z-Library 下载与微信读书扫码/推送，2026-11-29）。"""

from __future__ import annotations

import asyncio
import json
import stat
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from starlette.testclient import TestClient

from hakoniwa import auth, books, nenrin, server, viewer
from fakes import FakeNenrin

ORIGIN = "http://testserver"

FAKE_ZLIB_SCRIPT = """#!/usr/bin/env python3
import json, os, sys, time, zipfile
from pathlib import Path

home = Path(os.environ["HOME"])
cfg = home / ".config" / "zlib"
cfg.mkdir(parents=True, exist_ok=True)
sess_file = cfg / "session.json"
wr_file = cfg / "weread.json"
args = sys.argv[1:]
if args and args[0] != "login":
    with (cfg / "commands.jsonl").open("a") as commands:
        commands.write(json.dumps(args) + "\\n")

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
    sys.stdout.flush()

if not args:
    sys.exit(2)

cmd = args[0]

if cmd == "doctor":
    emit([
        {"domain": "https://z-lib.gd", "status": "healthy", "http_status": 200},
        {"domain": "https://z-lib.by", "status": "healthy", "http_status": 200},
    ])
    sys.exit(0)

if cmd == "login":
    domain = "https://z-lib.gd"
    if "--domain" in args:
        domain = args[args.index("--domain") + 1]
    if "--cookies" in args:
        ck_path = Path(args[args.index("--cookies") + 1])
        text = ck_path.read_text(encoding="utf-8")
        if "remix_userid" not in text:
            sys.stderr.write("missing cookies\\n")
            sys.exit(1)
        sess_file.write_text(json.dumps({"domain": domain, "cookies": [{"name": "remix_userid", "value": "42"}]}))
        sys.stdout.write("Imported 2 cookies.\\n")
        sys.exit(0)
    email = args[args.index("--email") + 1] if "--email" in args else ""
    pwd = args[args.index("--password") + 1] if "--password" in args else ""
    if pwd == "authfail":
        sys.stderr.write(f"login failed: Authorization failed for {pwd}\\n")
        sys.exit(1)
    if pwd != "goodpass":
        sys.stderr.write(f"Incorrect email or password: {pwd}\\n")
        sys.exit(1)
    sess_file.write_text(json.dumps({"domain": domain, "email": email, "cookies": [{"name": "remix_userid", "value": "7"}]}))
    sys.stdout.write("Logged in successfully.\\n")
    sys.exit(0)

if cmd == "logout":
    if sess_file.exists():
        sess_file.unlink()
    sys.exit(0)

if cmd == "profile":
    if not sess_file.exists():
        sys.stderr.write("not logged in\\n")
        sys.exit(3)
    s = json.loads(sess_file.read_text())
    emit({
        "email": s.get("email", "reader@example.com"),
        "name": "Reader",
        "daily_amount": 2,
        "daily_allowed": 10,
        "daily_remaining": 8,
        "quota_known": True,
    })
    sys.exit(0)

if cmd == "search":
    if not sess_file.exists():
        sys.stderr.write("not logged in\\n")
        sys.exit(3)
    q = args[1]
    emit({
        "page": 1,
        "total_pages": 1,
        "books": [{
            "id": "115066162:e9f13b",
            "name": f"Dune ({q})",
            "authors": ["Frank Herbert"],
            "extension": "epub",
            "size": "1.2 MB",
            "year": "1965",
            "language": "english",
            "isbn_13": "9780441172719",
        }],
    })
    sys.exit(0)

if cmd == "download":
    if not sess_file.exists():
        sys.stderr.write("not logged in\\n")
        sys.exit(3)
    ref = args[1]
    out_dir = Path(args[args.index("--dir") + 1])
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{ref.replace(':', '_')}.epub"
    if os.environ.get("FAKE_ZLIB_HTML") == "1":
        target.write_bytes(b"<!doctype html><html>rate limited</html>")
    else:
        with zipfile.ZipFile(target, "w") as epub:
            epub.writestr("mimetype", "application/epub+zip")
            epub.writestr("META-INF/container.xml", "<container/>")
    payload = {
        "id": ref,
        "name": "Dune",
        "path": str(target),
        "size": target.stat().st_size,
        "isbn": {"scheme": "isbn", "value": "9780441172719"},
    }
    if "--send-to-weread" in args:
        if wr_file.exists():
            payload["weread"] = {"imported": True, "book_id": "wr_1001", "already_existed": False}
            emit(payload)
            sys.exit(0)
        else:
            payload["weread"] = {"imported": False, "error": "WeRead not logged in"}
            emit(payload)
            sys.exit(5)
    emit(payload)
    sys.exit(0)

if cmd == "weread":
    sub = args[1]
    if sub == "whoami":
        if not wr_file.exists():
            sys.stderr.write("not logged in to WeRead\\n")
            sys.exit(3)
        w = json.loads(wr_file.read_text())
        emit({"vid": w["vid"], "name": w["name"]})
        sys.exit(0)
    if sub == "logout":
        if wr_file.exists():
            wr_file.unlink()
        sys.exit(0)
    if sub == "login":
        qr_row = "\\x1b[30;47m" + ("█▀▄ " * 6) + "\\x1b[0m"
        for _ in range(10):
            sys.stdout.write(qr_row + "\\n")
        sys.stdout.write("Scan this code with WeChat and confirm the WeRead login on your phone.\\n")
        sys.stdout.flush()
        time.sleep(0.08)
        sys.stderr.write("Scanned. Confirm the login in WeChat…\\n")
        sys.stderr.flush()
        time.sleep(0.08)
        wr_file.write_text(json.dumps({"vid": "889900", "name": "虹夏读者", "access_token": "tok"}))
        sys.exit(0)
    if sub == "import":
        if not wr_file.exists():
            sys.stderr.write("not logged in to WeRead\\n")
            sys.exit(3)
        p = Path(args[2])
        emit({"path": str(p), "name": p.stem, "book_id": "wr_2002", "already_existed": False})
        sys.exit(0)

sys.exit(2)
"""


@pytest.fixture
def fake_zlib(tmp_path: Path) -> dict[str, Path]:
    script = tmp_path / "fake-zlib"
    script.write_text(FAKE_ZLIB_SCRIPT, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return {
        "bin": script,
        "home": tmp_path / "zhome",
        "books": tmp_path / "books",
    }


@pytest.fixture
def books_app(settings, monkeypatch, fake_zlib):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    s = settings.model_copy(update={
        "origin": ORIGIN,
        "rp_id": "testserver",
        "beszel_db": "",
        "dev_owner": False,
        "zlib_bin": str(fake_zlib["bin"]),
        "zlib_home_dir": str(fake_zlib["home"]),
        "books_dir": str(fake_zlib["books"]),
    })
    return server.build_app(s)


@pytest_asyncio.fixture(loop_scope="session")
async def ebook_library(pool, clean):
    async with pool.acquire() as conn:
        await conn.execute("TRUNCATE book_downloads RESTART IDENTITY CASCADE")


def test_parse_halfblock_qr_svg_strips_ansi_and_builds_rects():
    row = "\x1b[30;47m" + ("█▀▄ " * 5) + "\x1b[0m"
    svg = books.parse_halfblock_qr_svg([row] * 9)
    assert svg.startswith("<svg ") and 'fill="#ffffff"' in svg and "<rect " in svg


def test_normalize_cookies_accepts_pair_shorthand_and_netscape():
    out = books._normalize_cookies_to_netscape("remix_userid=100; remix_userkey=abc123", "https://z-lib.gd")
    assert "# Netscape HTTP Cookie File" in out
    assert "z-lib.gd\tFALSE\t/\tTRUE\t" in out
    assert "\tremix_userid\t100" in out
    assert "\tremix_userkey\tabc123" in out

    netscape = "# Netscape HTTP Cookie File\nz-lib.gd\tFALSE\t/\tTRUE\t1999999999\tremix_userid\t1\n"
    assert books._normalize_cookies_to_netscape(netscape, "https://z-lib.gd") == netscape


@pytest.mark.asyncio(loop_scope="session")
async def test_books_http_auth_gates_and_full_flow(pool, ebook_library, settings, fake_zlib, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    s = settings.model_copy(update={
        "origin": ORIGIN,
        "rp_id": "testserver",
        "beszel_db": "",
        "dev_owner": False,
        "zlib_bin": str(fake_zlib["bin"]),
        "zlib_home_dir": str(fake_zlib["home"]),
        "books_dir": str(fake_zlib["books"]),
    })
    app = server.build_app(s)

    async with pool.acquire() as c:
        read_key = await auth.create_key(c, "reader", ["read"])
        nijika_key = await auth.create_key(c, "nijika", ["read", "sealed", "nijika"])
        view_tok = await viewer.create(c, "looker", days=7)

    with TestClient(app) as tc:
        # 1) 账号绑定仅限本人：即使带 nijika+sealed 的 key 也不能操作登录
        r_forbid = tc.post(
            "/api/books/zlibrary/login",
            json={"email": "a@example.com", "password": "goodpass"},
            headers={"Authorization": f"Bearer {nijika_key}"},
        )
        assert r_forbid.status_code == 403

        # 2) 纯 read key 可以看状态，但不能搜书或下载
        assert tc.get("/api/books/status", headers={"Authorization": f"Bearer {read_key}"}).status_code == 200
        assert tc.get("/api/books/search?q=dune", headers={"Authorization": f"Bearer {read_key}"}).status_code == 403

        # 3) 只读旁观可以看状态与书库，但不能触发写动作
        assert tc.post(viewer.EXCHANGE_PATH, json={"token": view_tok}, headers={"Origin": ORIGIN}).status_code == 200
        assert tc.get("/api/books/status").status_code == 200
        assert tc.get("/api/books/library").status_code == 200
        assert tc.post("/api/books/zlibrary/login", json={}, headers={"Origin": ORIGIN}).status_code == 403

    # 4) 切回 dev_owner 模拟本人登录操作全链路
    owner_app = server.build_app(s.model_copy(update={"dev_owner": True}))
    h = {"Origin": ORIGIN}
    with TestClient(owner_app, client=("127.0.0.1", 50000)) as tc:
        # 密码风控 Authorization failed 返回清晰 Cookie 指引，且不泄漏密码原文
        r_af = tc.post("/api/books/zlibrary/login", json={"email": "a@example.com", "password": "authfail"}, headers=h)
        assert r_af.status_code == 401
        assert "Cookie" in r_af.json()["detail"]
        assert "authfail" not in r_af.json()["detail"]

        # Cookie 简化格式导入成功
        r_ck = tc.post(
            "/api/books/zlibrary/login",
            json={"cookies": "remix_userid=42; remix_userkey=xyz"},
            headers=h,
        )
        assert r_ck.status_code == 200
        assert r_ck.json()["daily_remaining"] == 8

        # 搜书成功（带 nijika key 也放行）
        r_search = tc.get("/api/books/search?q=dune&ext=epub", headers={"Authorization": f"Bearer {nijika_key}"})
        assert r_search.status_code == 200
        assert r_search.json()["books"][0]["ref"] == "115066162:e9f13b"

        # 下载先落书库，未登录的独立推送返回 partial=True
        r_dl = tc.post(
            "/api/books/download",
            json={"ref": "115066162:e9f13b", "send_to_weread": True, "title": "Dune", "authors": "Frank Herbert"},
            headers={"Authorization": f"Bearer {nijika_key}"},
        )
        assert r_dl.status_code == 200
        body = r_dl.json()
        assert body["partial"] is True
        assert body["book"]["weread_status"] == "failed"
        assert body["book"]["file_exists"] is True
        book_id = body["book"]["id"]

        # 箱庭文件直下接口可用
        r_file = tc.get(f"/api/books/{book_id}/file")
        assert r_file.status_code == 200
        assert r_file.content.startswith(b"PK\x03\x04")

        # 微信读书扫码登录全状态流转
        r_qr = tc.post("/api/books/weread/login", headers=h)
        assert r_qr.status_code == 200
        sid = r_qr.json()["session_id"]
        assert "<svg " in r_qr.json()["qr_svg"]

        final = {}
        for _ in range(30):
            p = tc.get(f"/api/books/weread/login/{sid}").json()
            final = p
            if p.get("status") == "done":
                break
            import time
            time.sleep(0.05)
        assert final.get("status") == "done"
        assert final.get("name") == "虹夏读者"

        # 同书再次下载：走本地复用（省 Z-Library 配额）并自动补推微信读书成功！
        r_reuse = tc.post(
            "/api/books/download",
            json={"ref": "115066162:e9f13b", "send_to_weread": True},
            headers={"Authorization": f"Bearer {nijika_key}"},
        )
        assert r_reuse.status_code == 200
        assert r_reuse.json()["reused"] is True
        assert r_reuse.json()["book"]["weread_status"] == "sent"
        assert r_reuse.json()["book"]["weread_book_id"] == "wr_2002"

        # 状态汇总同时显示 Z-Library 和微信读书已连
        st = tc.get("/api/books/status").json()
        assert st["zlibrary"]["connected"] is True
        assert st["weread"]["connected"] is True
        assert st["weread"]["name"] == "虹夏读者"


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_books_op_scope_and_download(pool, ebook_library, settings, fake_zlib):
    s = settings.model_copy(update={
        "zlib_bin": str(fake_zlib["bin"]),
        "zlib_home_dir": str(fake_zlib["home"]),
        "books_dir": str(fake_zlib["books"]),
    })

    class _FakeState:
        pass

    st = _FakeState()
    st.pool = pool
    st.settings = s

    read_only = auth.Principal("key", "r", frozenset({"read"}))
    with pytest.raises(auth.ScopeError):
        await books.nijika_books_op(st, read_only, op="status")

    nijika = auth.Principal("key", "nijika", frozenset({"read", "nijika"}))
    await books.login_zlibrary(s, email="u@example.com", password="goodpass", domain="https://z-lib.gd")
    res = await books.nijika_books_op(st, nijika, op="search", query="三体", ext="epub")
    assert res["ok"] is True and len(res["books"]) == 1

    # 启动并等待微信读书登录完成，再通过虹夏工具一步下载并推微信读书
    qr = await books.start_weread_login(s)
    for _ in range(30):
        p = await books.poll_weread_login(qr["session_id"])
        if p["status"] == "done":
            break
        await asyncio.sleep(0.05)

    dl = await books.nijika_books_op(st, nijika, op="download", book_ref="115066162:e9f13b", send_to_weread=True)
    assert dl["ok"] is True
    assert dl["book"]["weread_status"] == "sent"
    lib = await books.nijika_books_op(st, nijika, op="library")
    assert len(lib["books"]) == 1


@pytest.mark.asyncio
async def test_zlibrary_password_login_works_and_masks_cli_errors(settings, fake_zlib):
    configured = settings.model_copy(update={
        "zlib_bin": str(fake_zlib["bin"]),
        "zlib_home_dir": str(fake_zlib["home"]),
        "books_dir": str(fake_zlib["books"]),
    })
    result = await books.login_zlibrary(configured, email="u@example.com", password="goodpass", domain="https://z-lib.gd")
    assert result["ok"] is True and result["daily_remaining"] == 8

    with pytest.raises(books.BooksError, match=r"Incorrect email or password: \*\*\*") as error:
        await books.login_zlibrary(configured, email="u@example.com", password="wrong-pass", domain="https://z-lib.gd")
    assert "wrong-pass" not in str(error.value)


@pytest.mark.asyncio
async def test_weread_import_rejects_html_with_an_epub_suffix(tmp_path, settings, monkeypatch):
    path = tmp_path / "book.epub"
    path.write_bytes(b"<!doctype html><html>quota exceeded</html>")
    configured = settings.model_copy(update={"books_dir": str(tmp_path)})
    calls = []

    async def cli(args, **kwargs):
        calls.append(args)
        return 0, '{"book_id":"unexpected"}', ""

    monkeypatch.setattr(books, "_run_zlib", cli)
    with pytest.raises(books.BooksError, match="EPUB"):
        await books.import_file_to_weread(path, settings=configured)
    assert calls == []


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("outcome", ["sent", "not-linked", "invalid"])
async def test_web_and_nijika_share_concurrent_download_and_import(
    pool, ebook_library, books_app, fake_zlib, monkeypatch, outcome,
):
    if outcome == "invalid":
        monkeypatch.setenv("FAKE_ZLIB_HTML", "1")
    async with pool.acquire() as conn:
        key = await auth.create_key(conn, "owner-web", ["read", "write"])
    async with books_app.router.lifespan_context(books_app):
        state = server.state
        await books.login_zlibrary(state.settings, cookies_text="remix_userid=42; remix_userkey=xyz")
        if outcome != "not-linked":
            (fake_zlib["home"] / ".config/zlib/weread.json").write_text(
                json.dumps({"vid": "1", "name": "reader", "access_token": "fake"})
            )

        entered_download = asyncio.Event()
        entering_nijika = asyncio.Event()
        finish_download = asyncio.Event()
        original_run = books._run_zlib
        original_download = books.download_book

        async def cli(args, **kw):
            if args[0] == "download":
                entered_download.set()
                await finish_download.wait()
            return await original_run(args, **kw)

        async def download(conn, ref, **kw):
            if "nijika" in kw["actor"]:
                entering_nijika.set()
            return await original_download(conn, ref, **kw)

        monkeypatch.setattr(books, "_run_zlib", cli)
        monkeypatch.setattr(books, "download_book", download)
        nijika = auth.Principal("key", "nijika", frozenset({"nijika", "read"}))
        ref = "115066162:e9f13b"

        async def tool_download():
            try:
                return await books.nijika_books_op(state, nijika, op="download", book_ref=ref)
            except books.BooksError as exc:
                return exc

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=books_app), base_url=ORIGIN) as client:
            async with asyncio.TaskGroup() as tasks:
                web = tasks.create_task(client.post(
                    "/api/books/download", json={"ref": ref}, headers={"Authorization": f"Bearer {key}"},
                ))
                await asyncio.wait_for(entered_download.wait(), 5)
                tool = tasks.create_task(tool_download())
                await asyncio.wait_for(entering_nijika.wait(), 5)
                finish_download.set()
        if outcome == "invalid":
            assert web.result().status_code == 400 and "EPUB" in web.result().json()["detail"]
            assert isinstance(tool.result(), books.BooksError)
        else:
            assert web.result().status_code == 200, web.result().text
            web_result, tool_result = web.result().json(), tool.result()
            assert web_result["reused"] is False and tool_result["reused"] is True
            assert web_result["book"] == tool_result["book"]
            assert web_result.get("partial", False) == tool_result.get("partial", False) == (outcome == "not-linked")
    entries = [json.loads(line) for line in (fake_zlib["home"] / ".config/zlib/commands.jsonl").read_text().splitlines()]
    downloads = [args for args in entries if args[0] == "download"]
    assert len(downloads) == 1 and "--send-to-weread" not in downloads[0]
    assert sum(args[:2] == ["weread", "import"] for args in entries) == (0 if outcome == "invalid" else 1)
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM book_downloads") == (0 if outcome == "invalid" else 1)


@pytest.mark.asyncio(loop_scope="session")
async def test_html_download_is_neither_recorded_nor_imported(pool, ebook_library, settings, fake_zlib, monkeypatch):
    monkeypatch.setenv("FAKE_ZLIB_HTML", "1")
    configured = settings.model_copy(update={
        "zlib_bin": str(fake_zlib["bin"]),
        "zlib_home_dir": str(fake_zlib["home"]),
        "books_dir": str(fake_zlib["books"]),
    })
    await books.login_zlibrary(configured, cookies_text="remix_userid=42; remix_userkey=xyz")
    (fake_zlib["home"] / ".config/zlib/weread.json").write_text(
        json.dumps({"vid": "1", "name": "reader", "access_token": "fake"})
    )
    async with pool.acquire() as conn:
        with pytest.raises(books.BooksError, match="EPUB"):
            await books.download_book(conn, "115066162:e9f13b", actor="owner", settings=configured)
        assert await conn.fetchval("SELECT count(*) FROM book_downloads") == 0
    entries = [json.loads(line) for line in (fake_zlib["home"] / ".config/zlib/commands.jsonl").read_text().splitlines()]
    assert not any("--send-to-weread" in args or args[:2] == ["weread", "import"] for args in entries)
    assert not list(fake_zlib["books"].rglob("*.epub"))


# ---------------------------------------------------------------------------
# 箱庭阅读（2026-12-07）：封面提取、阅读进度与会话合并、划线 CRUD、日页 reading、小夏 op=reading
# ---------------------------------------------------------------------------

PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da63f8cfc0f01f0005000"
    "1ff8a6a4e510000000049454e44ae426082"
)


def _make_epub(path: Path, *, cover: str = "epub3", creators: tuple[str, ...] = ()) -> Path:
    """最小可用 EPUB：mimetype 首项不压缩；OPF 放在子目录里，封面 href 带百分号编码。"""
    import zipfile
    manifest = ['<item id="ch1" href="text/ch1.xhtml" media-type="application/xhtml+xml"/>']
    meta = ""
    if cover == "epub3":
        manifest.append('<item id="img" href="images/%E8%A1%A8%E7%B4%99.png" media-type="image/png" properties="cover-image"/>')
    elif cover == "epub2":
        manifest.append('<item id="cv" href="images/%E8%A1%A8%E7%B4%99.png" media-type="image/png"/>')
        meta = '<meta name="cover" content="cv"/>'
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>金閣寺</dc:title><dc:language>ja</dc:language>'
        f'{"".join(f"<dc:creator>{c}</dc:creator>" for c in creators)}{meta}</metadata><manifest>{"".join(manifest)}</manifest>'
        '<spine page-progression-direction="rtl"><itemref idref="ch1"/></spine></package>'
    )
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip")
        z.writestr("META-INF/container.xml",
                   '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                   '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        z.writestr("OEBPS/content.opf", opf)
        z.writestr("OEBPS/text/ch1.xhtml", '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>第一章</p></body></html>')
        if cover != "none":
            z.writestr("OEBPS/images/表紙.png", PNG_1PX)
    return path


def test_extract_epub_cover_reads_epub3_epub2_and_reports_missing(tmp_path):
    for kind in ("epub3", "epub2"):
        got = books.extract_epub_cover(_make_epub(tmp_path / f"{kind}.epub", cover=kind))
        assert got == (PNG_1PX, "image/png"), kind
    assert books.extract_epub_cover(_make_epub(tmp_path / "none.epub", cover="none")) is None
    (tmp_path / "broken.epub").write_bytes(b"not a zip")
    assert books.extract_epub_cover(tmp_path / "broken.epub") is None
    # 带实体声明的 OPF 一律不解析（防实体膨胀）
    import zipfile
    bomb = tmp_path / "bomb.epub"
    with zipfile.ZipFile(bomb, "w") as z:
        z.writestr("META-INF/container.xml", '<!DOCTYPE x [<!ENTITY a "aaaa">]><container><rootfiles>'
                   '<rootfile full-path="c.opf"/></rootfiles></container>')
        z.writestr("c.opf", "<package/>")
    assert books.extract_epub_cover(bomb) is None


async def _seed_book(pool, books_root: Path, title: str = "金閣寺", ext: str = "epub") -> int:
    books_root.mkdir(parents=True, exist_ok=True)
    fp = books_root / f"{title}.{ext}"
    if ext == "epub":
        _make_epub(fp)
    elif ext == "pdf":
        fp.write_bytes((Path(__file__).resolve().parent / "fixtures" / "reader.pdf").read_bytes())
    elif ext == "cbz":
        import zipfile
        with zipfile.ZipFile(fp, "w") as z:
            z.writestr("002.png", PNG_1PX)
            z.writestr("001.png", PNG_1PX)
    else:
        fp.write_bytes(b"plain text")
    async with pool.acquire() as c:
        return int(await c.fetchval(
            """INSERT INTO book_downloads (title, authors, extension, file_name, file_path, file_size, actor)
               VALUES ($1, '三島由紀夫', $2, $3, $4, $5, 'test') RETURNING id""",
            title, ext, fp.name, str(fp), fp.stat().st_size,
        ))


@pytest.mark.asyncio(loop_scope="session")
async def test_reading_cover_progress_and_highlights_over_http(pool, ebook_library, settings, fake_zlib, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    s = settings.model_copy(update={
        "origin": ORIGIN, "rp_id": "testserver", "beszel_db": "", "dev_owner": True,
        "zlib_bin": str(fake_zlib["bin"]), "zlib_home_dir": str(fake_zlib["home"]), "books_dir": str(fake_zlib["books"]),
    })
    bid = await _seed_book(pool, fake_zlib["books"])
    pdf_id = await _seed_book(pool, fake_zlib["books"], title="手册", ext="pdf")
    h = {"Origin": ORIGIN}
    with TestClient(server.build_app(s), client=("127.0.0.1", 50000)) as tc:
        lib = tc.get("/api/books/library?sort=recent").json()["books"]
        first = tc.get("/api/books/library?sort=recent&limit=1").json()
        assert first["next_offset"] == 1
        second = tc.get("/api/books/library?sort=recent&limit=1&offset=1").json()
        assert first["books"] + second["books"] == lib[:2]
        assert second["next_offset"] is None
        assert tc.get("/api/books/library?offset=bad").status_code == 400
        row = next(b for b in lib if b["id"] == bid)
        assert row["cover_url"] == f"/api/books/{bid}/cover" and row["readable"] is True
        assert row["reading"] == {"cfi": "", "fraction": 0.0, "chapter_title": "", "last_read_at": None,
                                  "total_seconds": 0, "highlights_count": 0}
        pdf_row = next(b for b in lib if b["id"] == pdf_id)
        assert pdf_row["cover_url"] == f"/api/books/{pdf_id}/cover" and pdf_row["readable"] is True

        r_cover = tc.get(f"/api/books/{bid}/cover")
        assert r_cover.status_code == 200 and r_cover.content == PNG_1PX
        assert r_cover.headers["content-type"] == "image/png"
        assert (fake_zlib["books"] / ".covers" / f"{bid}.png").is_file()      # 轻缓存
        r_pdf_cover = tc.get(f"/api/books/{pdf_id}/cover")
        assert r_pdf_cover.status_code == 200
        assert r_pdf_cover.headers["content-type"] == "image/jpeg"
        assert r_pdf_cover.content[:2] == b"\xff\xd8"
        r_pdf_range = tc.get(f"/api/books/{pdf_id}/file", headers={"Range": "bytes=0-3"})
        assert r_pdf_range.status_code == 206 and r_pdf_range.content == b"%PDF"
        assert tc.get("/api/books/999999/cover").status_code == 404

        r_file = tc.get(f"/api/books/{bid}/file")
        assert r_file.headers["content-type"] == "application/epub+zip"
        assert r_file.headers["cache-control"] == "private, max-age=86400"

        cfi = "epubcfi(/6/4!/4/2/1:0)"
        r_put = tc.put(f"/api/books/{bid}/reading", headers=h, json={
            "cfi": cfi, "fraction": 0.25, "chapter_title": "第一章", "session_seconds": 120, "client": "web",
            "prefs": {"theme": "paper", "font": 110, "flow": "paginated"},
        })
        assert r_put.status_code == 200 and r_put.json()["counted_seconds"] == 120
        assert tc.put(f"/api/books/{bid}/reading", headers=h, json={"fraction": 0.3, "session_seconds": 9000}).json()["counted_seconds"] == 0
        assert tc.put("/api/books/999999/reading", headers=h, json={"cfi": cfi}).status_code == 404

        bad = tc.post(f"/api/books/{bid}/highlights", headers=h, json={"cfi": cfi, "quote": "  "})
        assert bad.status_code == 400
        r_hl = tc.post(f"/api/books/{bid}/highlights", headers=h,
                       json={"cfi": cfi, "quote": "美が私を拒んでいる", "chapter_title": "第一章"})
        assert r_hl.status_code == 200
        hid = r_hl.json()["highlight"]["id"]
        assert r_hl.json()["highlight"]["color"] == "amber"
        assert tc.patch(f"/api/books/{bid}/highlights/{hid}", headers=h, json={"color": "neon"}).status_code == 400
        r_note = tc.patch(f"/api/books/{bid}/highlights/{hid}", headers=h, json={"note": "第一次读到这里", "color": "rose"})
        assert r_note.json()["highlight"]["note"] == "第一次读到这里" and r_note.json()["highlight"]["color"] == "rose"
        assert tc.patch(f"/api/books/{pdf_id}/highlights/{hid}", headers=h, json={"note": "x"}).status_code == 404

        got = tc.get(f"/api/books/{bid}/reading").json()
        assert got["state"]["cfi"] == cfi and got["state"]["fraction"] == 0.3
        assert got["state"]["chapter_title"] == "第一章" and got["state"]["total_seconds"] == 120
        assert got["state"]["prefs"] == {"flow": "paginated", "font": 110, "theme": "paper"}
        assert [x["quote"] for x in got["highlights"]] == ["美が私を拒んでいる"]

        lib2 = tc.get("/api/books/library?sort=recent").json()["books"]
        assert lib2[0]["id"] == bid                                   # 最近读过的排前面
        assert lib2[0]["reading"]["highlights_count"] == 1 and lib2[0]["reading"]["total_seconds"] == 120

        assert tc.delete(f"/api/books/{bid}/highlights/{hid}", headers=h).status_code == 200
        assert tc.delete(f"/api/books/{bid}/highlights/{hid}", headers=h).status_code == 404

    # 纯 read 钥匙：看得到书库与封面，读不到他写的划线与想法（要 sealed），也改不了进度；只读旁观看得到但一个字都改不了
    async with pool.acquire() as c:
        read_key = await auth.create_key(c, "reader", ["read"])
        view_tok = await viewer.create(c, "looker", days=7)
    with TestClient(server.build_app(s.model_copy(update={"dev_owner": False}))) as tc:
        rk = {"Authorization": f"Bearer {read_key}"}
        assert tc.get("/api/books/library", headers=rk).status_code == 200
        assert tc.get(f"/api/books/{bid}/cover", headers=rk).status_code == 200
        assert tc.get(f"/api/books/{bid}/reading", headers=rk).status_code == 403
        assert tc.put(f"/api/books/{bid}/reading", headers=rk, json={"cfi": "x"}).status_code == 403
        assert tc.post(viewer.EXCHANGE_PATH, json={"token": view_tok}, headers=h).status_code == 200
        assert tc.get(f"/api/books/{bid}/reading").status_code == 200
        assert tc.put(f"/api/books/{bid}/reading", headers=h, json={"cfi": "x"}).status_code == 403
        assert tc.post(f"/api/books/{bid}/highlights", headers=h, json={"cfi": "x", "quote": "y"}).status_code == 403


@pytest.mark.asyncio(loop_scope="session")
async def test_reading_sessions_merge_within_15_minutes_per_client(pool, ebook_library, fake_zlib):
    from datetime import datetime, timedelta, timezone
    bid = await _seed_book(pool, fake_zlib["books"])
    t0 = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    async with pool.acquire() as c:
        await books.save_reading(c, bid, cfi="a", fraction=0.1, session_seconds=60, client="web", now=t0)
        await books.save_reading(c, bid, cfi="b", fraction=0.2, session_seconds=60, client="web", now=t0 + timedelta(minutes=14))
        await books.save_reading(c, bid, cfi="c", fraction=0.3, session_seconds=60, client="ios", now=t0 + timedelta(minutes=15))
        await books.save_reading(c, bid, cfi="d", fraction=0.4, session_seconds=60, client="web", now=t0 + timedelta(minutes=40))
        await books.save_reading(c, bid, cfi="e", fraction=0.5, session_seconds=0, client="web", now=t0 + timedelta(minutes=41))
        rows = await c.fetch("SELECT client, duration_seconds, start_fraction, end_fraction, started_at, ended_at "
                             "FROM book_reading_sessions WHERE book_id=$1 ORDER BY started_at, id", bid)
        state = await c.fetchrow("SELECT * FROM book_reading_state WHERE book_id=$1", bid)
    assert [(r["client"], r["duration_seconds"]) for r in rows] == [("web", 120), ("ios", 60), ("web", 60)]
    first = rows[0]
    assert first["started_at"] == t0 - timedelta(seconds=60) and first["ended_at"] == t0 + timedelta(minutes=14)
    assert (first["start_fraction"], first["end_fraction"]) == (0.0, 0.2)
    assert state["total_seconds"] == 240 and state["cfi"] == "e" and state["fraction"] == 0.5


@pytest.mark.asyncio(loop_scope="session")
async def test_day_page_reading_block_and_nijika_reading_op(pool, ebook_library, settings, fake_zlib):
    from datetime import date, datetime, timedelta, timezone
    from zoneinfo import ZoneInfo

    from hakoniwa import day_page
    from hakoniwa.seal import Sealer

    bid = await _seed_book(pool, fake_zlib["books"])
    other = await _seed_book(pool, fake_zlib["books"], title="潮騒")
    tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
    day = date(2026, 12, 6)
    noon = datetime(2026, 12, 6, 13, 0, tzinfo=tz)
    async with pool.acquire() as c:
        await books.save_reading(c, bid, cfi="epubcfi(/6/8!/4/2)", fraction=0.42, chapter_title="第三章",
                                 session_seconds=1500, client="web", now=noon)
        await books.save_reading(c, other, cfi="epubcfi(/6/2!)", fraction=0.05, session_seconds=300, client="ios",
                                 now=noon - timedelta(days=1))                                   # 前一天读的不算
        hl = await books.add_highlight(c, bid, cfi="epubcfi(/6/8!/4/2,/1:0,/1:9)", quote="金閣はそこにあった",
                                       note="想起京都", chapter_title="第三章")
        await c.execute("UPDATE book_highlights SET created_at=$2 WHERE id=$1", hl["highlight"]["id"], noon)
        page = await day_page.collect(c, Sealer(settings.seal_key.get_secret_value()), settings, day,
                                      now=datetime(2026, 12, 7, 9, 0, tzinfo=tz))
    assert page["reading"] == {
        "books": [{"book_id": bid, "title": "金閣寺", "authors": "三島由紀夫", "minutes": 25, "percent": 42, "chapter": "第三章"}],
        "highlights": [{"book_id": bid, "title": "金閣寺", "quote": "金閣はそこにあった", "note": "想起京都", "chapter": "第三章"}],
    }
    assert day_page.counts(page)["reading"] == 1
    assert "reading" not in (page.get("unavailable") or {})

    class _St:
        pass

    st = _St()
    st.pool, st.settings = pool, settings
    nijika = auth.Principal("key", "nijika", frozenset({"read", "nijika", "sealed"}))
    out = await books.nijika_books_op(st, nijika, op="reading", count=5)
    assert [b["title"] for b in out["reading"]] == ["金閣寺", "潮騒"]
    assert out["reading"][0]["percent"] == 42 and out["reading"][0]["total_minutes"] == 25
    assert out["reading"][0]["open_url"] == f"#/space/books?id={bid}"
    assert out["highlights"][0]["quote"] == "金閣はそこにあった" and out["highlights"][0]["note"] == "想起京都"
    one = await books.nijika_books_op(st, nijika, op="reading", book_id=bid)
    assert one["state"]["chapter_title"] == "第三章" and len(one["highlights"]) == 1
    # 没有 sealed 的钥匙：照样知道在读什么，但拿不到他写的想法
    bare = auth.Principal("key", "nijika", frozenset({"read", "nijika"}))
    out2 = await books.nijika_books_op(st, bare, op="reading")
    assert "note" not in out2["highlights"][0]
    with pytest.raises(auth.ScopeError):
        await books.nijika_books_op(st, auth.Principal("key", "r", frozenset({"read"})), op="reading")


@pytest.mark.asyncio(loop_scope="session")
async def test_bookmarks_upload_and_delete_over_http(pool, ebook_library, settings, fake_zlib, monkeypatch, tmp_path):
    """书签增删且同位置幂等；本地导入（EPUB 自动取书名作者、拒收伪装成 EPUB 的网页、同文件不重复上架）；删书级联并清文件。"""
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    s = settings.model_copy(update={
        "origin": ORIGIN, "rp_id": "testserver", "beszel_db": "", "dev_owner": True,
        "zlib_bin": str(fake_zlib["bin"]), "zlib_home_dir": str(fake_zlib["home"]), "books_dir": str(fake_zlib["books"]),
    })
    bid = await _seed_book(pool, fake_zlib["books"])
    h = {"Origin": ORIGIN}
    epub = _make_epub(tmp_path / "kinkakuji.epub", creators=("三島由紀夫", "三島由紀夫", "訳者"))
    with TestClient(server.build_app(s), client=("127.0.0.1", 50000)) as tc:
        # —— 书签 ——
        cfi = "epubcfi(/6/4!/4/2/1:0)"
        assert tc.post(f"/api/books/{bid}/bookmarks", headers=h, json={"cfi": " "}).status_code == 400
        assert tc.post("/api/books/999999/bookmarks", headers=h, json={"cfi": cfi}).status_code == 404
        r1 = tc.post(f"/api/books/{bid}/bookmarks", headers=h,
                     json={"cfi": cfi, "fraction": 0.4, "chapter_title": "第一章", "excerpt": "  金閣は\nそこに  "})
        assert r1.status_code == 200 and r1.json()["created"] is True
        b1 = r1.json()["bookmark"]
        assert b1["excerpt"] == "金閣は そこに" and b1["fraction"] == 0.4
        r2 = tc.post(f"/api/books/{bid}/bookmarks", headers=h, json={"cfi": cfi, "fraction": 0.41})
        assert r2.json()["created"] is False and r2.json()["bookmark"]["id"] == b1["id"]
        assert r2.json()["bookmark"]["chapter_title"] == "第一章"           # 空字段不冲掉原来的
        other = tc.post(f"/api/books/{bid}/bookmarks", headers=h, json={"cfi": "epubcfi(/6/2!/4/2/1:0)", "fraction": 0.1}).json()
        got = tc.get(f"/api/books/{bid}/reading").json()
        assert [b["id"] for b in got["bookmarks"]] == [other["bookmark"]["id"], b1["id"]]   # 按书中位置排
        assert tc.delete(f"/api/books/{bid}/bookmarks/{other['bookmark']['id']}", headers=h).status_code == 200
        assert tc.delete(f"/api/books/{bid}/bookmarks/{other['bookmark']['id']}", headers=h).status_code == 404

        # —— 本地导入 ——
        up = tc.post("/api/books/upload", headers=h, files={"file": ("金閣寺 (新潮文庫).epub", epub.read_bytes(), "application/epub+zip")})
        assert up.status_code == 200, up.text
        book = up.json()["book"]
        assert up.json()["reused"] is False
        assert book["title"] == "金閣寺" and book["authors"] == "三島由紀夫、訳者" and book["language"] == "ja"
        assert book["readable"] is True and book["cover_url"] == f"/api/books/{book['id']}/cover"
        stored = next(fake_zlib["books"].glob("upload-*/*.epub"))
        assert stored.name == "金閣寺 (新潮文庫).epub"
        assert tc.get(f"/api/books/{book['id']}/file").content == epub.read_bytes()
        again = tc.post("/api/books/upload", headers=h, files={"file": ("copy.epub", epub.read_bytes(), "application/epub+zip")})
        assert again.json()["reused"] is True and again.json()["book"]["id"] == book["id"]
        assert len(list(fake_zlib["books"].glob("upload-*"))) == 1        # 重复的那份没留下目录
        named = tc.post("/api/books/upload", headers=h, data={"title": "自定义书名", "authors": "某人"},
                        files={"file": ("notes.txt", "第一行\n第二行".encode(), "text/plain")})
        assert named.status_code == 200 and named.json()["book"]["title"] == "自定义书名"
        assert named.json()["book"]["authors"] == "某人" and named.json()["book"]["readable"] is True
        txt_id = named.json()["book"]["id"]
        assert tc.get(f"/api/books/{txt_id}/file").content == "第一行\n第二行".encode()
        txt_epub = tc.get(f"/api/books/{txt_id}/ebook")
        assert txt_epub.status_code == 200 and txt_epub.content.startswith(b"PK\x03\x04")
        fake_html = b"<!DOCTYPE html><html><body>Please log in</body></html>"
        r_html = tc.post("/api/books/upload", headers=h, files={"file": ("trap.epub", fake_html, "application/epub+zip")})
        assert r_html.status_code == 400 and "网页" in r_html.json()["detail"]
        assert tc.post("/api/books/upload", headers=h, files={"file": ("x.exe", b"MZ", "application/octet-stream")}).status_code == 400
        assert tc.post("/api/books/upload", headers=h, files={"file": ("empty.epub", b"", "application/epub+zip")}).status_code == 400
        fb2 = b'<?xml version="1.0" encoding="utf-8"?><FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0"></FictionBook>'
        assert tc.post("/api/books/upload", headers=h, files={"file": ("a.fb2", fb2, "text/xml")}).status_code == 200
        assert len(list(fake_zlib["books"].glob("upload-*"))) == 3        # epub、txt、fb2；被拒的都没留下目录

        # —— 删书：书签 / 划线 / 进度级联，原文件与封面缓存清掉 ——
        new_id = book["id"]
        assert tc.get(f"/api/books/{new_id}/cover").status_code == 200
        tc.post(f"/api/books/{new_id}/bookmarks", headers=h, json={"cfi": cfi})
        tc.post(f"/api/books/{new_id}/highlights", headers=h, json={"cfi": cfi, "quote": "美"})
        tc.put(f"/api/books/{new_id}/reading", headers=h, json={"cfi": cfi, "fraction": 0.2})
        r_del = tc.delete(f"/api/books/{new_id}", headers=h)
        assert r_del.status_code == 200 and r_del.json()["removed_file"] is True
        assert not stored.exists() and not stored.parent.exists()
        assert not list((fake_zlib["books"] / ".covers").glob(f"{new_id}.*"))
        assert tc.delete(f"/api/books/{new_id}", headers=h).status_code == 404
        assert tc.get(f"/api/books/{new_id}/reading").status_code == 404
    async with pool.acquire() as c:
        for table in ("book_bookmarks", "book_highlights", "book_reading_state"):
            assert await c.fetchval(f"SELECT count(*) FROM {table} WHERE book_id=$1", new_id) == 0

    # 导入与删书只限本人：带 write + nijika 的钥匙也不行
    async with pool.acquire() as c:
        nijika_key = await auth.create_key(c, "nijika", ["read", "write", "sealed", "nijika"])
    with TestClient(server.build_app(s.model_copy(update={"dev_owner": False}))) as tc:
        nk = {"Authorization": f"Bearer {nijika_key}"}
        assert tc.post("/api/books/upload", headers=nk, files={"file": ("a.epub", epub.read_bytes())}).status_code == 403
        assert tc.delete(f"/api/books/{bid}", headers=nk).status_code == 403
        assert tc.post(f"/api/books/{bid}/bookmarks", headers=nk, json={"cfi": cfi}).status_code == 200


def test_delete_book_never_touches_files_outside_the_library(tmp_path):
    """记录里的路径指到书库外时，_safe_book_path 拒绝，删书只删记录不动文件。"""
    outside = tmp_path / "outside.epub"
    outside.write_bytes(b"x")
    with pytest.raises(books.BooksError):
        books._safe_book_path(str(outside), type("S", (), {"books_dir": str(tmp_path / "lib")})())


@pytest.mark.asyncio(loop_scope="session")
async def test_mcp_books_neutralizes_source_branding_without_breaking_flow(pool, ebook_library, settings, fake_zlib):
    """MCP 电子书出口与文档中性化：不向模型暴露 Z-Library / z-lib.gd / zlib_ref，搜书与入库流程保持完好。"""
    from hakoniwa import mcp_tools, reading_partner

    doc = (mcp_tools.hakoniwa_nijika_books.__doc__ or "").lower()
    assert "z-lib" not in doc and "zlib" not in doc

    s = settings.model_copy(update={
        "zlib_bin": str(fake_zlib["bin"]),
        "zlib_home_dir": str(fake_zlib["home"]),
        "books_dir": str(fake_zlib["books"]),
    })
    st = type("_S", (), {"pool": pool, "settings": s})()
    nijika = auth.Principal("key", "nijika", frozenset({"read", "nijika"}))
    await books.login_zlibrary(s, email="u@example.com", password="goodpass", domain="https://z-lib.gd")

    status = await reading_partner.nijika_books_extended_op(st, nijika, op="status")
    assert status["ok"] is True
    assert status["book_source"]["connected"] is True
    assert status["book_source"]["daily_remaining"] == 8
    assert "zlibrary" not in status and "bin" not in status
    assert "z-lib" not in json.dumps(status, ensure_ascii=False).lower()

    searched = await reading_partner.nijika_books_extended_op(st, nijika, op="search", query="三体", ext="epub")
    assert searched["ok"] is True and len(searched["books"]) == 1
    assert searched["books"][0]["ref"] == "115066162:e9f13b"
    assert "z-lib" not in json.dumps(searched, ensure_ascii=False).lower()
    assert "zlib" not in json.dumps(searched, ensure_ascii=False).lower()

    dl = await reading_partner.nijika_books_extended_op(
        st, nijika, op="download", book_ref="115066162:e9f13b", send_to_weread=False
    )
    assert dl["ok"] is True and dl["book"]["book_ref"] == "115066162:e9f13b"
    assert "zlib_ref" not in dl["book"]

    lib = await reading_partner.nijika_books_extended_op(st, nijika, op="library")
    assert lib["ok"] is True and lib["books"][0]["book_ref"] == "115066162:e9f13b"
    assert "zlib_ref" not in lib["books"][0]


def test_series_matches_volume_and_imprint_variants_without_merging_authors():
    rows = [books._series_hint("安達としまむら", "入間人間"),
            books._series_hint("安達としまむら9", "入間人間 , のん"),
            books._series_hint("安達としまむら １０ (電撃文庫)", "入間 人間 , raemz , のん")]
    assert len({r["key"] for r in rows}) == 1
    assert [r["volume"] for r in rows] == [1, 9, 10]
    assert all(r["title"] == "安達としまむら" for r in rows)
    for title in ("故事 第02卷", "故事2巻", "故事 (2)", "故事 Vol. 2"):
        assert books._series_hint(title, "张三")["volume"] == 2
    assert books._series_hint("故事 2", "张三")["key"] != books._series_hint("故事 1", "李四")["key"]
    assert books._series_hint("Home 2", "Doe, Ann")["key"] != books._series_hint("Home", "Doe, Bea")["key"]
    assert books._series_hint("故事 1984", "张三")["title"] == "故事 1984"
    assert books._series_hint("故事", "") is None
    dec = books._series_hint("安達としまむら 99.9", "入間人間")
    ss = books._series_hint("安達としまむら SS", "入間人間")
    ss2 = books._series_hint("安達としまむら SS2", "入間人間")
    assert dec["key"] == rows[0]["key"] and dec["label"] == "99.9" and dec["volume"] > 10
    assert ss["key"] == rows[0]["key"] and ss["label"] == "SS"
    assert ss2["key"] == rows[0]["key"] and ss2["label"] == "SS2" and ss2["volume"] > ss["volume"]
    mono = [books._series_hint("化物語（上）", "西尾維新"), books._series_hint("化物語（下）", "西尾維新")]
    assert mono[0]["key"] == mono[1]["key"]
    assert [m["label"] for m in mono] == ["上册", "下册"] and mono[0]["volume"] < mono[1]["volume"]
    no_auth = [books._series_hint("新映画理論集成 1", ""), books._series_hint("新映画理論集成 2", "")]
    assert no_auth[0] is not None and no_auth[0]["key"] == no_auth[1]["key"]
    assert [x["volume"] for x in no_auth] == [1, 2]


@pytest.mark.asyncio(loop_scope="session")
async def test_cbz_cover_and_pdf_page_extraction(pool, ebook_library, settings, fake_zlib, tmp_path):
    s = settings.model_copy(update={
        "origin": ORIGIN, "rp_id": "testserver", "beszel_db": "", "dev_owner": True,
        "zlib_bin": str(fake_zlib["bin"]), "zlib_home_dir": str(fake_zlib["home"]), "books_dir": str(fake_zlib["books"]),
    })
    cbz_id = await _seed_book(pool, fake_zlib["books"], title="漫画第一卷", ext="cbz")
    with TestClient(server.build_app(s), client=("127.0.0.1", 50000)) as tc:
        r_cbz = tc.get(f"/api/books/{cbz_id}/cover")
        assert r_cbz.status_code == 200 and r_cbz.headers["content-type"] == "image/jpeg"
        assert r_cbz.content[:2] == b"\xff\xd8"
    pdf_path = Path(__file__).resolve().parent / "fixtures" / "reader.pdf"
    extracted = books.extract_book_chapters(pdf_path, ext="pdf", title="样本")
    assert len(extracted["chapters"]) >= 1
    assert extracted["chapters"][0]["section_href"] == "pdf:1"
    assert "chapters" in extracted and isinstance(extracted["chapters"][0]["paragraphs"], list)


@pytest.mark.asyncio(loop_scope="session")
async def test_next_volume_resolution_decimal_and_cross_format(pool, ebook_library, settings, fake_zlib):
    s = settings.model_copy(update={
        "origin": ORIGIN, "rp_id": "testserver", "beszel_db": "", "dev_owner": True,
        "zlib_bin": str(fake_zlib["bin"]), "zlib_home_dir": str(fake_zlib["home"]), "books_dir": str(fake_zlib["books"]),
    })
    v1 = await _seed_book(pool, fake_zlib["books"], title="物語シリーズ 01", ext="cbz")
    v1_5 = await _seed_book(pool, fake_zlib["books"], title="物語シリーズ 1.5", ext="cbz")
    v2 = await _seed_book(pool, fake_zlib["books"], title="物語シリーズ 02", ext="epub")
    async with pool.acquire() as c:
        await c.execute("UPDATE book_downloads SET authors='西尾維新' WHERE id = ANY($1::int[])", [v1, v1_5, v2])
    with TestClient(server.build_app(s), client=("127.0.0.1", 50000)) as tc:
        r1 = tc.get(f"/api/books/{v1}/reading").json()
        assert r1["next_volume"]["id"] == v1_5 and r1["next_volume"]["series"]["label"] == "1.5"
        r1_5 = tc.get(f"/api/books/{v1_5}/reading").json()
        assert r1_5["next_volume"]["id"] == v2 and r1_5["next_volume"]["extension"] == "epub"
        r2 = tc.get(f"/api/books/{v2}/reading").json()
        assert r2["next_volume"] is None


@pytest.mark.asyncio(loop_scope="session")
async def test_cross_chapter_progress_without_cfi_writes_valid_format_cfi(pool, ebook_library, settings, fake_zlib):
    s = settings.model_copy(update={
        "origin": ORIGIN, "rp_id": "testserver", "beszel_db": "", "dev_owner": True,
        "zlib_bin": str(fake_zlib["bin"]), "zlib_home_dir": str(fake_zlib["home"]), "books_dir": str(fake_zlib["books"]),
    })
    epub_id = await _seed_book(pool, fake_zlib["books"], title="听书跨章EPUB", ext="epub")
    pdf_id = await _seed_book(pool, fake_zlib["books"], title="跨章PDF", ext="pdf")
    cbz_id = await _seed_book(pool, fake_zlib["books"], title="跨章CBZ", ext="cbz")
    with TestClient(server.build_app(s), client=("127.0.0.1", 50000)) as tc:
        assert tc.put(f"/api/books/{epub_id}/reading", json={"cfi": "", "fraction": 0.3, "chapter_index": 2, "chapter_title": "第3章"}).status_code == 200
        assert tc.put(f"/api/books/{pdf_id}/reading", json={"cfi": "", "fraction": 0.3, "chapter_index": 2}).status_code == 200
        assert tc.put(f"/api/books/{cbz_id}/reading", json={"cfi": "", "fraction": 0.3, "chapter_index": 2}).status_code == 200

        re = tc.get(f"/api/books/{epub_id}/reading").json()
        rp = tc.get(f"/api/books/{pdf_id}/reading").json()
        rc = tc.get(f"/api/books/{cbz_id}/reading").json()
        assert re["state"]["cfi"] == "epubcfi(/6/6)"
        assert rp["state"]["cfi"] == "pdf:3"
        assert rc["state"]["cfi"] == "cbz:3"

        # 历史上已落库的残缺 `epubcfi(/6/6!)` 经读取接口自动归一化为 `epubcfi(/6/6)`
        async with pool.acquire() as c:
            await c.execute("UPDATE book_reading_state SET cfi = 'epubcfi(/6/6!)' WHERE book_id = $1", epub_id)
        re_norm = tc.get(f"/api/books/{epub_id}/reading").json()
        assert re_norm["state"]["cfi"] == "epubcfi(/6/6)"
        shelf = tc.get("/api/books/library").json()["books"]
        shelf_hit = next(b for b in shelf if b["id"] == epub_id)
        assert shelf_hit["reading"]["cfi"] == "epubcfi(/6/6)"
