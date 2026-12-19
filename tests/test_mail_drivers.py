"""M2 统一驱动层测试：IMAP SPECIAL-USE 归档/废纸篓/未读、状态对账、附件与 cid 下载、两段式安全开图与 SSRF 护栏。"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime
from urllib.parse import parse_qs, quote, urlparse

import httpx
import pytest

from hakoniwa import mail, mail_drivers, mailbox, server
from hakoniwa.seal import Sealer

from test_mailbox import BOTH, FakeGmail, app, connect_account, msg  # noqa: F401


def _rich_imap_letter(subject: str, *, include_cid: bool = True, include_remote: bool = True, include_pdf: bool = True) -> bytes:
    m = EmailMessage()
    m["From"] = "配送通知 <ship@carrier.example.jp>"
    m["To"] = "me@example.com"
    m["Subject"] = subject
    m["Date"] = format_datetime(datetime.now(timezone.utc) - timedelta(hours=1))
    m["Message-ID"] = "<rich-1@carrier.example.jp>"
    m.set_content("请查看取件码和附件。")
    imgs = ""
    if include_cid:
        imgs += '<img src="cid:qr123@carrier" alt="QR">'
    if include_remote:
        imgs += '<img src="https://cdn.example.com/banner.png" alt="Banner">'
    m.add_alternative(f"<html><body><p>取件码 8888</p>{imgs}</body></html>", subtype="html")
    if include_cid:
        m.get_body(preferencelist=("html",)).add_related(b"\x89PNG\r\n\x1a\nCIDPNG", maintype="image", subtype="png", cid="<qr123@carrier>", filename="qr.png")
    if include_pdf:
        m.add_attachment(b"%PDF-1.4 receipt", maintype="application", subtype="pdf", filename="receipt.pdf")
    return m.as_bytes()


class MutableFakeIMAP:
    """支持读写选箱、SPECIAL-USE、UID MOVE / COPY+EXPUNGE、FLAGS 读写与附件提取的假 IMAP。"""

    def __init__(self, msgs: dict[int, tuple[bytes, bool]], *, folders: list[bytes], supports_move: bool = True, uidvalidity: str = "42"):
        self.msgs = dict(msgs)
        self.folders = list(folders)
        self.capabilities = (b"IMAP4rev1", b"MOVE") if supports_move else (b"IMAP4rev1",)
        self.untagged_responses = {"UIDVALIDITY": [uidvalidity.encode()], "HIGHESTMODSEQ": [b"999"]}
        self.moved: list[tuple[int, str]] = []
        self.copied: list[tuple[int, str]] = []
        self.expunged = 0
        self.readonly_calls: list[bool] = []

    def login(self, host, port, user, password):
        return self

    def list(self):
        return "OK", self.folders

    def select(self, box, readonly=False):
        self.readonly_calls.append(bool(readonly))
        return "OK", [str(len(self.msgs)).encode()]

    def uid(self, cmd, *args):
        c = cmd.lower()
        args = [a for a in args if a is not None]
        if c == "search":
            return "OK", [b" ".join(str(u).encode() for u in sorted(self.msgs))]
        if c == "fetch":
            uids = [int(x) for x in args[0].split(",") if x]
            spec = args[1]
            out: list = []
            for u in uids:
                if u not in self.msgs:
                    continue
                raw, seen = self.msgs[u]
                fl = b"\\Seen" if seen else b""
                if spec == "(FLAGS)":
                    out.append(b"%d (UID %d FLAGS (%s))" % (u, u, fl))
                elif "HEADER.FIELDS" in spec:
                    head = raw.split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n"
                    out += [(b"%d (UID %d FLAGS (%s) BODY[HEADER] {%d}" % (u, u, fl, len(head)), head), b")"]
                else:
                    out += [(b"%d (UID %d BODY[] {%d}" % (u, u, len(raw)), raw), b")"]
            return "OK", out
        if c == "store":
            u = int(args[0])
            op, flags = args[1].upper(), args[2]
            raw, seen = self.msgs[u]
            if "\\Seen" in flags:
                seen = op.startswith("+")
                self.msgs[u] = (raw, seen)
            elif "\\Deleted" in flags and op.startswith("+"):
                self._pending_delete = getattr(self, "_pending_delete", set()) | {u}
            return "OK", [b"STORE ok"]
        if c == "move":
            u, target = int(args[0]), args[1]
            self.moved.append((u, target))
            self.msgs.pop(u, None)
            return "OK", [b"MOVE ok"]
        if c == "copy":
            u, target = int(args[0]), args[1]
            self.copied.append((u, target))
            return "OK", [b"COPY ok"]
        return "NO", [b"unsupported"]

    def expunge(self):
        self.expunged += 1
        for u in getattr(self, "_pending_delete", set()):
            self.msgs.pop(u, None)
        self._pending_delete = set()
        return "OK", [b"EXPUNGE ok"]

    def logout(self):
        return "BYE", []


@pytest.mark.asyncio(loop_scope="session")
async def test_imap_archive_trash_unread_and_local_fallback_without_archive_folder(pool, clean, settings, app, monkeypatch):
    """M2：IMAP 账号支持标已读/未读、移入废纸篓、归档（支持 MOVE 与 COPY+EXPUNGE）；无 \\Archive 时仅本地归档并明示，绝不私建目录。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    raw1 = _rich_imap_letter("包裹待取")
    raw2 = _rich_imap_letter("账单提醒")
    # 1) 有 \Archive 和 \Trash 的 iCloud
    im = MutableFakeIMAP(
        {10: (raw1, False), 11: (raw2, True)},
        folders=[
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\HasNoChildren \\Archive) "/" "Archive"',
            b'(\\HasNoChildren \\Trash) "/" "Deleted Messages"',
        ],
        supports_move=False,  # 验证 COPY + \Deleted + EXPUNGE 兼容回退
    )
    monkeypatch.setattr(mail, "_imap_login", im.login)
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, kind, imap_host, imap_port, provider, cursor)
               VALUES ('me@example.com', $1, 'imap', 'owner:test', 'imap', 'imap.mail.me.com', 993, 'icloud', '')""",
            sealer.seal("app-pass"),
        )
        acct = await c.fetchrow("SELECT * FROM mail_accounts WHERE email='me@example.com'")
        assert await mail.sync_imap_account(c, sealer, acct) == 2

    with app(FakeGmail()) as tc:
        H = {"Origin": settings.origin}
        mid10 = "imap:me@example.com:42:10"
        mid11 = "imap:me@example.com:42:11"
        # 标已读 -> 标未读
        r = tc.post(f"/api/mailbox/messages/{mid10}/read", headers=H).json()
        assert r["ok"] is True and r["remote_applied"] is True and im.msgs[10][1] is True
        r = tc.post(f"/api/mailbox/messages/{mid10}/unread", headers=H).json()
        assert r["ok"] is True and im.msgs[10][1] is False
        # 归档（COPY + EXPUNGE 回退）
        r = tc.post(f"/api/mailbox/messages/{mid10}/archive", headers=H).json()
        assert r["ok"] is True and r["box"] == "archived" and r["remote_applied"] is True
        assert im.copied == [(10, '"Archive"')] and im.expunged == 1 and 10 not in im.msgs
        # 移入废纸篓
        r = tc.post(f"/api/mailbox/messages/{mid11}/trash", headers=H).json()
        assert r["ok"] is True and r["box"] == "trash" and r["remote_applied"] is True
        assert (11, '"Deleted Messages"') in im.copied

    # 2) 无 \Archive 目录的 QQ 邮箱：归档仅本地生效并明示，不创建远端目录
    im_qq = MutableFakeIMAP(
        {20: (raw1, False)},
        folders=[b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren \\Trash) "/" "&XfJT0ZAB-"'],
        supports_move=True,
    )
    monkeypatch.setattr(mail, "_imap_login", im_qq.login)
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, kind, imap_host, imap_port, provider, cursor)
               VALUES ('me@example.com', $1, 'imap', 'owner:test', 'imap', 'imap.qq.com', 993, 'qq', '')""",
            sealer.seal("qq-pass"),
        )
        acct_qq = await c.fetchrow("SELECT * FROM mail_accounts WHERE email='me@example.com'")
        assert await mail.sync_imap_account(c, sealer, acct_qq) == 1

    with app(FakeGmail()) as tc:
        H = {"Origin": settings.origin}
        mid20 = "imap:me@example.com:42:20"
        r = tc.post(f"/api/mailbox/messages/{mid20}/archive", headers=H).json()
        assert r["ok"] is True and r["box"] == "archived" and r["remote_applied"] is False
        assert "未提供归档文件夹" in r["note"]
        assert 20 in im_qq.msgs  # 远端未动


@pytest.mark.asyncio(loop_scope="session")
async def test_imap_sync_reconciles_remote_seen_and_vanished_inbox_messages(pool, clean, settings, monkeypatch):
    """M2：IMAP 增量收信与既有 INBOX 对账复用同一条连接（零额外登录握手），并同步 \\Seen 与他端移出状态。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    im = MutableFakeIMAP(
        {1: (_rich_imap_letter("信 1"), False), 2: (_rich_imap_letter("信 2"), False)},
        folders=[b'(\\HasNoChildren) "/" "INBOX"'],
    )
    login_calls = 0

    def counting_login(host, port, user, password):
        nonlocal login_calls
        login_calls += 1
        return im.login(host, port, user, password)

    monkeypatch.setattr(mail, "_imap_login", counting_login)
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, kind, imap_host, imap_port, provider, cursor)
               VALUES ('me@example.com', $1, 'imap', 'owner:test', 'imap', 'imap.mail.me.com', 993, 'icloud', '')""",
            sealer.seal("pass"),
        )
        acct = await c.fetchrow("SELECT * FROM mail_accounts WHERE email='me@example.com'")
        assert await mail.sync_imap_account(c, sealer, acct) == 2
        assert login_calls == 1
        # 模拟用户在手机上把 UID 1 标了已读、把 UID 2 归档移出了 INBOX
        im.msgs[1] = (im.msgs[1][0], True)
        im.msgs.pop(2)
        acct = await c.fetchrow("SELECT * FROM mail_accounts WHERE email='me@example.com'")
        assert await mail.sync_imap_account(c, sealer, acct) == 0
        assert login_calls == 2  # 每轮同步只建 1 次 IMAP 登录，拉信与对账复用同一条连接
        rows = {r["id"]: (r["unread"], r["box"]) for r in await c.fetch("SELECT id, unread, box FROM mail_messages")}
    assert rows["imap:me@example.com:42:1"] == (False, "inbox")
    assert rows["imap:me@example.com:42:2"][1] == "archived"


@pytest.mark.asyncio(loop_scope="session")
async def test_imap_sync_retries_once_on_transient_timeout_without_retrying_auth_error(pool, clean, settings, monkeypatch):
    """跨境 IMAP 偶发单次 TimeoutError 自动重试 1 次自愈；认证类 IMAP4.error 不重试直接报错。"""
    import imaplib

    sealer = Sealer(settings.seal_key.get_secret_value())
    im = MutableFakeIMAP({1: (_rich_imap_letter("重连后收到的信"), False)}, folders=[b'(\\HasNoChildren) "/" "INBOX"'])
    monkeypatch.setattr(mail, "IMAP_RETRY_DELAY", 0.0)
    attempts = 0

    def flaky_login(host, port, user, password):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TimeoutError("The read operation timed out")
        return im.login(host, port, user, password)

    monkeypatch.setattr(mail, "_imap_login", flaky_login)
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, kind, imap_host, imap_port, provider, cursor)
               VALUES ('flaky@163.com', $1, 'imap', 'owner:test', 'imap', 'imap.163.com', 993, '163', '')""",
            sealer.seal("auth-code"),
        )
        acct = await c.fetchrow("SELECT * FROM mail_accounts WHERE email='flaky@163.com'")
        assert await mail.sync_imap_account(c, sealer, acct) == 1
        assert attempts == 2
        row = await c.fetchrow("SELECT last_error FROM mail_accounts WHERE email='flaky@163.com'")
        assert row["last_error"] == ""

        # 认证类错误（非瞬时 abort）不应重试
        auth_attempts = 0

        def bad_auth(host, port, user, password):
            nonlocal auth_attempts
            auth_attempts += 1
            raise imaplib.IMAP4.error("LOGIN failed")

        monkeypatch.setattr(mail, "_imap_login", bad_auth)
        acct = await c.fetchrow("SELECT * FROM mail_accounts WHERE email='flaky@163.com'")
        with pytest.raises(mail.MailError, match="LOGIN failed"):
            await mail.sync_imap_account(c, sealer, acct)
        assert auth_attempts == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_attachments_cid_and_signed_ssrf_safe_image_proxy(pool, clean, settings, app, monkeypatch):
    """M2：本地读信保留附件元数据并流式下载；cid 内嵌图直出；远程图默认阻断、点开走签名代理并拦截 SSRF / 伪造签名 / SVG。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    raw = _rich_imap_letter("电子票与账单")
    im = MutableFakeIMAP({5: (raw, False)}, folders=[b'(\\HasNoChildren) "/" "INBOX"'])
    monkeypatch.setattr(mail, "_imap_login", im.login)

    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, kind, imap_host, imap_port, provider, cursor)
               VALUES ('me@example.com', $1, 'imap', 'owner:test', 'imap', 'imap.mail.me.com', 993, 'icloud', '')""",
            sealer.seal("pass"),
        )
        acct = await c.fetchrow("SELECT * FROM mail_accounts WHERE email='me@example.com'")
        assert await mail.sync_imap_account(c, sealer, acct) == 1

    # 假远程图片服务器
    def img_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/banner.png":
            return httpx.Response(200, content=b"\x89PNG\r\n\x1a\nREMOTE", headers={"content-type": "image/png"})
        if req.url.path == "/bad.svg":
            return httpx.Response(200, content=b"<svg/>", headers={"content-type": "image/svg+xml"})
        if req.url.path == "/redir-private":
            return httpx.Response(302, headers={"location": "https://127.0.0.1/secret.png"})
        return httpx.Response(404)

    monkeypatch.setattr(server.state, "img_proxy_transport", httpx.MockTransport(img_handler), raising=False)
    mid = "imap:me@example.com:42:5"

    with app(FakeGmail()) as tc:
        H = {"Origin": settings.origin}
        # 1) 默认读信：附件元数据在本地可读、cid 重写为同源接口、远程图未加载（data-remote-src）
        m = tc.get(f"/api/mailbox/messages/{mid}", headers=H).json()
        assert m["has_remote_images"] is True and m["images_loaded"] is False
        assert f"/api/mailbox/messages/{quote(mid, safe='')}/cid/" in m["html"]
        assert "data-remote-src=\"https://cdn.example.com/banner.png\"" in m["html"]
        assert "/api/mailbox/img-proxy" not in m["html"]
        pdf_att = next(a for a in m["attachments"] if a["name"] == "receipt.pdf")
        assert pdf_att["part_id"]

        # 2) 下载 PDF 附件 + 内嵌 cid 二维码图
        dl = tc.get(f"/api/mailbox/messages/{mid}/attachments/{pdf_att['part_id']}", headers=H)
        assert dl.status_code == 200 and dl.content == b"%PDF-1.4 receipt"
        assert dl.headers.get("x-content-type-options") == "nosniff"
        cid_r = tc.get(f"/api/mailbox/messages/{mid}/cid/qr123@carrier", headers=H)
        assert cid_r.status_code == 200 and cid_r.content.startswith(b"\x89PNG")

        # 3) 按需开图 ?show_images=1 -> 生成带签名代理 URL 并正常拉图
        m2 = tc.get(f"/api/mailbox/messages/{mid}?show_images=1", headers=H).json()
        assert m2["images_loaded"] is True and "/api/mailbox/img-proxy?" in m2["html"]
        sig = mail_drivers.sign_img_url(sealer, "https://cdn.example.com/banner.png")
        pr = tc.get(f"/api/mailbox/img-proxy?url=https://cdn.example.com/banner.png&sig={sig}", headers=H)
        assert pr.status_code == 200 and pr.content == b"\x89PNG\r\n\x1a\nREMOTE"

        # 4) 伪造签名 / SSRF / SVG 全部拦截
        assert tc.get("/api/mailbox/img-proxy?url=https://cdn.example.com/banner.png&sig=deadbeef", headers=H).status_code == 403
        for bad_url in (
            "http://cdn.example.com/banner.png",
            "https://127.0.0.1/a.png",
            "https://127.0.0.1/a.png",
            "https://10.0.0.1/a.png",
            "https://cdn.example.com/bad.svg",
            "https://cdn.example.com/redir-private",
        ):
            bad_sig = mail_drivers.sign_img_url(sealer, bad_url)
            assert tc.get(f"/api/mailbox/img-proxy?url={bad_url}&sig={bad_sig}", headers=H).status_code >= 400, bad_url

        # 5) 信任发件人后默认自动开图，撤销后恢复拦截
        assert tc.post("/api/mailbox/image-trust", json={"sender": "ship@carrier.example.jp"}, headers=H).json()["ok"] is True
        m3 = tc.get(f"/api/mailbox/messages/{mid}", headers=H).json()
        assert m3["images_loaded"] is True and m3["image_sender_trusted"] is True
        assert tc.delete("/api/mailbox/image-trust?sender=ship@carrier.example.jp", headers=H).json()["ok"] is True
        m4 = tc.get(f"/api/mailbox/messages/{mid}", headers=H).json()
        assert m4["images_loaded"] is False


@pytest.mark.asyncio(loop_scope="session")
async def test_space_single_account_uses_unified_local_truth_without_list_cache(pool, clean, settings, app):
    """M2：新空间 space=1 切到单邮箱时与聚合共用本地 mail_messages 单一真源，不写 mailbox_list_cache。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer, scope=f"{BOTH} {mail.MODIFY_SCOPE}")
    now = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO mail_messages(id, account, received_at, sender_domain, sender, subject, sealed_body, status, unread, box)
               VALUES ('m-unified-1', 'me@example.com', $1, 'example.com', $2, $3, $4, 'done', true, 'inbox')""",
            now, sealer.seal("老师 <prof@example.com>"), sealer.seal("单邮箱本地直读"), sealer.seal("正文"),
        )
    g = FakeGmail([])  # 远端空，若误走远端 listing 会空列表并写缓存
    with app(g) as tc:
        H = {"Origin": settings.origin}
        box = tc.get("/api/mailbox?space=1&view=account&account=me@example.com", headers=H).json()
        assert box["view"] == "account" and box["account"] == "me@example.com"
        assert [m["id"] for m in box["messages"]] == ["m-unified-1"]
        assert box["messages"][0]["unread"] is True
        assert box["sync"]["total"] == 1
        assert g.calls == []
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM mailbox_list_cache") == 0
