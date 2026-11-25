"""Gmail 以外的邮箱也要能看、能收、能发（2026-11-11 用户要求）。
列信和读信走 IMAP，发信走同一个授权码的 SMTP；规矩和 Gmail 一样：agent 只能拟稿，本人点了才发，发信只发一次。IMAP 和 SMTP 服务器都是假的。"""

from __future__ import annotations

import email
import email.policy
import imaplib
import smtplib
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime

import httpx
import pytest

from hakoniwa import mail
from hakoniwa.auth import create_key
from hakoniwa import card_actions as actions
from hakoniwa.seal import Sealer

from test_mailbox import FakeGmail, app, connect_account, decode, msg  # noqa: F401

ME = "me@example.com"


def letter(subject: str, body: str, sender: str = "山田 <yamada@example.jp>", days_ago: float = 1, mid: str = "", refs: str = "", attach: bool = False) -> bytes:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = sender, ME, subject
    m["Date"] = format_datetime(datetime.now(timezone.utc) - timedelta(days=days_ago))
    m["Message-ID"] = mid or f"<{abs(hash(subject))}@example.jp>"
    if refs:
        m["References"] = refs
    m.set_content(body)
    if attach:
        m.add_attachment(b"%PDF-1.4 fake", maintype="application", subtype="pdf", filename="見積書.pdf")
    return m.as_bytes()


class FakeIMAP:
    """假 IMAP：收件箱里几封信（uid → (原文, 读过没有)）。FETCH 邮件头时把 UID 和 FLAGS 放在字面量后面，有的真服务器就这样。"""

    def __init__(self, msgs: dict[int, tuple[bytes, bool]], uidvalidity: str = "7", can_search: bool = True,
                 folders: tuple[bytes, ...] = (b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren \\Sent) "/" "Sent Messages"')):
        self.msgs, self.can_search, self.folders = dict(msgs), can_search, list(folders)
        self.untagged_responses = {"UIDVALIDITY": [uidvalidity.encode()]}
        self.literal: bytes | None = None
        self.appended: list[tuple[str, bytes]] = []
        self.logins: list[tuple[str, int, str, str]] = []
        self.searches: list[tuple] = []

    def login(self, host, port, user, password):
        self.logins.append((host, port, user, password))
        return self

    def select(self, box, readonly=False):
        assert readonly, "只读打开收件箱"
        return "OK", [str(len(self.msgs)).encode()]

    def _text(self, raw: bytes) -> str:
        m = email.message_from_bytes(raw, policy=email.policy.default)
        return f"{m['Subject']} {m['From']} {m.get_body(preferencelist=('plain',)).get_content()}"

    def uid(self, cmd, *args):
        args = [a for a in args if a is not None]
        if cmd.lower() == "search":
            self.searches.append(tuple(args))
            if args[0] in ("CHARSET", "TEXT"):
                if not self.can_search:
                    raise imaplib.IMAP4.error("BAD SEARCH not supported")
                needle = self.literal.decode() if args[0] == "CHARSET" else args[1].strip('"')
                self.literal = None
                hit = [u for u, (raw, _) in self.msgs.items() if needle in self._text(raw)]
            elif args[0].startswith("UID "):
                lo = int(args[0][4:].split(":")[0])
                hit = [u for u in self.msgs if u >= lo] or [max(self.msgs)]   # n:* 至少回最后一封，真服务器也这样
            else:   # ALL / SINCE
                hit = list(self.msgs)
            return "OK", [b" ".join(str(u).encode() for u in sorted(hit))]
        out: list = []
        for u in (int(x) for x in args[0].split(",")):
            if u not in self.msgs:
                continue
            raw, seen = self.msgs[u]
            if "HEADER.FIELDS" in args[1]:
                head = raw.split(b"\n\n", 1)[0] + b"\n\n"
                out += [(b"%d (BODY[HEADER.FIELDS (FROM TO SUBJECT DATE)] {%d}" % (u, len(head)), head), b" UID %d FLAGS (%s))" % (u, b"\\Seen" if seen else b"")]
            else:
                out += [(b"%d (UID %d BODY[] {%d}" % (u, u, len(raw)), raw), b")"]
        return "OK", out

    def list(self):
        return "OK", self.folders

    def append(self, folder, flags, when, raw):
        self.appended.append((folder, raw))
        return "OK", [b"APPEND completed"]

    def logout(self):
        return "BYE", []


class FakeSMTP:
    def __init__(self):
        self.sent: list[EmailMessage] = []
        self.logins: list[tuple[str, str]] = []
        self.servers: list[tuple[str, int]] = []
        self.fail = ""

    def connect(self, host, port):
        self.servers.append((host, port))
        return self

    def login(self, user, password):
        self.logins.append((user, password))
        if self.fail == "auth":
            raise smtplib.SMTPAuthenticationError(535, b"authentication failed")

    def send_message(self, m):
        if self.fail == "dropped":
            raise smtplib.SMTPServerDisconnected("connection lost")
        if self.fail == "refused":
            raise smtplib.SMTPRecipientsRefused({"nobody@example.jp": (550, b"no such user")})
        self.sent.append(m)
        return {}

    def quit(self):
        pass


@pytest.fixture
def servers(monkeypatch):
    def make(msgs, **kw):
        im, sm = FakeIMAP(msgs, **kw), FakeSMTP()
        monkeypatch.setattr(mail, "_imap_login", im.login)
        monkeypatch.setattr(mail, "_smtp_connect", sm.connect)
        return im, sm
    return make


async def connect_imap(pool, sealer, email_addr=ME, provider="icloud", host="imap.mail.me.com", scope="imap", cursor=""):
    async with pool.acquire() as c:
        await c.execute("""INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, kind, imap_host, imap_port, provider, cursor)
                           VALUES ($1, $2, $3, 'owner:test', 'imap', $4, 993, $5, $6)""", email_addr, sealer.seal("app-pass-1"), scope, host, provider, cursor)


INBOX = {
    3: (letter("来週の打ち合わせ", "来週の火曜 14 時でいかがでしょうか。", mid="<m3@example.jp>", refs="<root@example.jp>"), False),
    5: (letter("お見積りの件", "見積書を添付します。ご確認ください。", sender="示例联系人 <sato@example.co.jp>", attach=True), True),
    8: (letter("Your receipt from Apple", "Total 1,200 JPY", sender="no_reply@example.com"), True),
}


@pytest.mark.asyncio(loop_scope="session")
async def test_other_mailbox_lists_searches_and_reads_like_gmail(pool, clean, settings, app, servers):
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer)          # 主 Gmail
    await connect_imap(pool, sealer)             # 另一个 iCloud 邮箱
    im, _ = servers(INBOX)
    with app(FakeGmail([msg("g1abcdef", "Gmail 的信", "hello")])) as tc:
        H = {"Origin": settings.origin}
        box = tc.get("/api/mailbox", headers=H).json()          # 不指定：主 Gmail，同时告诉页面还连着哪些邮箱
        assert box["account"] == "me@example.com" and box["kind"] == "gmail"
        assert [(a["email"], a["kind"], a["label"], a["can_send"]) for a in box["accounts"]] == [("me@example.com", "gmail", "Gmail", True), (ME, "imap", "iCloud 邮件", True)]
        box = tc.get(f"/api/mailbox?account={ME}", headers=H).json()
        assert box["account"] == ME and box["kind"] == "imap" and box["can_send"] is True and box["next_page"] is None
        assert [m["subject"] for m in box["messages"]] == ["Your receipt from Apple", "お見積りの件", "来週の打ち合わせ"]   # 新的在前
        first = box["messages"][-1]
        assert first["id"] == f"imap:{ME}:7:3" and first["unread"] is True and first["from_name"] == "山田" and first["from_addr"] == "yamada@example.jp"
        assert box["messages"][0]["unread"] is False
        assert im.logins[-1] == ("imap.mail.me.com", 993, ME, "app-pass-1")
        # 翻页：一页一封，next_page 接着往旧的翻
        p1 = tc.get(f"/api/mailbox?account={ME}&limit=1", headers=H).json()
        p2 = tc.get(f"/api/mailbox?account={ME}&limit=1&page={p1['next_page']}", headers=H).json()
        assert [p1["messages"][0]["subject"], p2["messages"][0]["subject"]] == ["Your receipt from Apple", "お見積りの件"]
        # 搜：中文日文走 UTF-8 字面量，英文直接搜
        got = tc.get(f"/api/mailbox?account={ME}&q=見積", headers=H).json()
        assert [m["subject"] for m in got["messages"]] == ["お見積りの件"] and im.searches[-1] == ("CHARSET", "UTF-8", "TEXT")
        assert [m["subject"] for m in tc.get(f"/api/mailbox?account={ME}&q=receipt", headers=H).json()["messages"]] == ["Your receipt from Apple"]
        # 读一封没收进库的信：现取，带时间、附件名、能回信
        m = tc.get(f"/api/mailbox/messages/imap:{ME}:7:5", headers=H).json()
        assert "見積書を添付" in m["body"] and m["account"] == ME and m["can_reply"] is True and m["date"]
        assert [a["name"] for a in m["attachments"]] == ["見積書.pdf"] and "gmail_url" not in m
        assert tc.get("/api/mailbox?account=nobody@example.com", headers=H).status_code >= 400


@pytest.mark.asyncio(loop_scope="session")
async def test_search_falls_back_to_recent_headers_when_server_cannot_search(pool, clean, settings, app, servers):
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_imap(pool, sealer, "me@example.com", "qq", "imap.qq.com")    # 只连了 QQ，没有 Gmail：它就是主邮箱
    servers(INBOX, can_search=False)
    with app(FakeGmail()) as tc:
        H = {"Origin": settings.origin}
        box = tc.get("/api/mailbox", headers=H).json()
        assert box["account"] == "me@example.com" and len(box["messages"]) == 3
        got = tc.get("/api/mailbox?q=打ち合わせ", headers=H).json()
        assert [m["subject"] for m in got["messages"]] == ["来週の打ち合わせ"]
        assert tc.get("/api/mailbox?q=示例联系人", headers=H).json()["messages"][0]["subject"] == "お見積りの件"   # 发件人里找到的
        assert tc.get("/api/mailbox?q=没有这个词", headers=H).json()["messages"] == []


@pytest.mark.asyncio(loop_scope="session")
async def test_reply_goes_out_from_the_mailbox_that_received_it_over_smtp(pool, clean, settings, app, servers):
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer)
    await connect_imap(pool, sealer)
    im, sm = servers(INBOX)
    g = FakeGmail()
    async with pool.acquire() as c:
        agent = await create_key(c, "agent", ["read", "write", "mail"])
    A, H = {"Authorization": f"Bearer {agent}"}, {"Origin": settings.origin}
    with app(g) as tc:
        # agent 拟回信：只进发件箱，从收到那封信的 iCloud 邮箱发
        r = tc.post("/api/mailbox/outbox", json={"reply_to": f"imap:{ME}:7:3", "body": "火曜 14 時で大丈夫です。", "why": "对方问时间", "send": True}, headers=A)
        d = r.json()
        assert r.status_code == 201 and d["status"] == "pending" and d["account"] == ME
        assert d["to"] == ['"山田" <yamada@example.jp>'] and d["subject"] == "Re: 来週の打ち合わせ" and sm.sent == []
        assert tc.post(f"/api/mailbox/outbox/{d['id']}/send", json={}, headers=A).status_code == 403     # agent 发不了
        s = tc.post(f"/api/mailbox/outbox/{d['id']}/send", json={}, headers=H)
        assert s.status_code == 200 and s.json()["status"] == "sent" and g.sent == []                  # 没有走 Gmail
        assert sm.servers == [("smtp.mail.me.com", 587)] and sm.logins == [(ME, "app-pass-1")]
        sent = sm.sent[0]
        assert sent["From"] == ME and sent["To"] == "山田 <yamada@example.jp>" and sent["Subject"] == "Re: 来週の打ち合わせ"
        assert sent["In-Reply-To"] == "<m3@example.jp>" and sent["References"] == "<root@example.jp> <m3@example.jp>"
        assert sent["Message-ID"].endswith("@icloud.com>") and sent.get_content().strip() == "火曜 14 時で大丈夫です。"
        assert [f for f, _ in im.appended] == ['"Sent Messages"']          # iCloud 不会自己存已发送：存了一份（文件夹名照服务器给的原样传回去）
        assert email.message_from_bytes(im.appended[0][1])["Message-ID"] == sent["Message-ID"]
        assert tc.post(f"/api/mailbox/outbox/{d['id']}/send", json={}, headers=H).status_code == 409    # 不会发第二遍
        # 本人新写一封，选从 iCloud 发；不选就从主 Gmail 发
        o = tc.post("/api/mailbox/outbox", json={"account": ME, "to": "a@example.com", "subject": "こんにちは", "body": "hi", "send": True}, headers=H).json()
        assert o["status"] == "sent" and o["account"] == ME and len(sm.sent) == 2 and sm.sent[1]["To"] == "a@example.com"
        o = tc.post("/api/mailbox/outbox", json={"to": "a@example.com", "subject": "from gmail", "body": "hi", "send": True}, headers=H).json()
        assert o["account"] == "me@example.com" and len(g.sent) == 1 and len(sm.sent) == 2
        assert decode(g.sent[0]["raw"])["From"] == "me@example.com"


@pytest.mark.asyncio(loop_scope="session")
async def test_smtp_failures_refused_is_failed_dropped_is_unsure_and_never_resent(pool, clean, settings, app, servers):
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_imap(pool, sealer, "me@example.com", "qq", "imap.qq.com")
    im, sm = servers(INBOX)
    with app(FakeGmail()) as tc:
        H = {"Origin": settings.origin}
        new = lambda: tc.post("/api/mailbox/outbox", json={"to": "a@example.com", "subject": "s", "body": "b"}, headers=H).json()["id"]  # noqa: E731
        status = lambda oid: next(x for x in tc.get("/api/mailbox/outbox", headers=H).json()["recent"] if x["id"] == oid)  # noqa: E731
        sm.fail = "auth"            # 授权码不对：一定没发出去
        a = new()
        r = tc.post(f"/api/mailbox/outbox/{a}/send", json={}, headers=H)
        assert r.status_code >= 400 and status(a)["status"] == "failed" and "授权码" in status(a)["error"] and sm.sent == []
        sm.fail = "refused"         # 对方服务器明确拒收：没发出去
        b = new()
        assert tc.post(f"/api/mailbox/outbox/{b}/send", json={}, headers=H).status_code >= 400 and status(b)["status"] == "failed"
        sm.fail = "dropped"         # 信在路上时断了：说不准，不自动重发
        c = new()
        r = tc.post(f"/api/mailbox/outbox/{c}/send", json={}, headers=H)
        assert r.status_code >= 400 and status(c)["status"] == "unknown" and "说不准" in status(c)["error"]
        assert sm.sent == [] and len(sm.logins) == 3                      # 每封只试了一次
        sm.fail = ""                # 本人看过确认没发出去，点重发
        assert tc.post(f"/api/mailbox/outbox/{c}/send", json={}, headers=H).json()["status"] == "sent"
        assert sm.servers[-1] == ("smtp.qq.com", 465) and len(sm.sent) == 1
        assert im.appended == []                                          # QQ 自己会存已发送，不重复存


@pytest.mark.asyncio(loop_scope="session")
async def test_sync_takes_all_new_mail_not_only_receipts_and_backfills_old_accounts_once(pool, clean, settings, servers):
    sealer = Sealer(settings.seal_key.get_secret_value())
    old = {1: (letter("三个月前的通知", "很久以前", days_ago=100), True), 2: (letter("注文の確認", "ご注文ありがとうございます", days_ago=100), True)}
    # 新连的邮箱：像收据的往回收得久，别的信只收最近 30 天
    await connect_imap(pool, sealer)
    servers(INBOX | old)
    async with pool.acquire() as c:
        acct = await c.fetchrow("SELECT * FROM mail_accounts WHERE email=$1", ME)
        assert await mail.sync_imap_account(c, sealer, acct) == 4
        ids = {r["id"] for r in await c.fetch("SELECT id FROM mail_messages")}
        assert ids == {f"imap:{ME}:7:{u}" for u in (2, 3, 5, 8)}          # 1 太旧又不是收据；3 和 5 以前是不收的
        row = await c.fetchrow("SELECT * FROM mail_accounts WHERE email=$1", ME)
        assert row["cursor"] == "7:8" and row["scope"] == "imap"
        # 接着收：新来的信不管像不像收据都收
        servers(INBOX | old | {9: (letter("週末の予定", "土曜に会いませんか"), False)})
        assert await mail.sync_imap_account(c, sealer, row) == 1
        assert await c.fetchval("SELECT cursor FROM mail_accounts WHERE email=$1", ME) == "7:9"
    # 以前只收收据的老账号：游标已经在最后了，补收一次最近的其他信，然后不再补
    await connect_imap(pool, sealer, "old@example.com", "qq", "imap.qq.com", scope="imap-readonly", cursor="7:8")
    servers(INBOX | old)
    async with pool.acquire() as c:
        acct = await c.fetchrow("SELECT * FROM mail_accounts WHERE email='old@example.com'")
        assert await mail.sync_imap_account(c, sealer, acct) == 2
        got = {r["id"] for r in await c.fetch("SELECT id FROM mail_messages WHERE account='old@example.com'")}
        assert got == {"imap:old@example.com:7:3", "imap:old@example.com:7:5"}      # 8 是收据（早收过），1、2 太旧
        acct = await c.fetchrow("SELECT * FROM mail_accounts WHERE email='old@example.com'")
        assert acct["scope"] == "imap" and acct["cursor"] == "7:8"
        assert await mail.sync_imap_account(c, sealer, acct) == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_primary_mailbox_is_an_explicit_setting_and_survives_reconnect(pool, clean, settings, app, servers):
    """主邮箱是用户设的，不按连接先后算：2026-11-11 用户重连两个 Gmail 之后，主邮箱变成了刚连的学校邮箱。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer)                       # 个人 Gmail：me@example.com
    await connect_imap(pool, sealer)
    servers(INBOX)
    async with pool.acquire() as c:                            # 学校的 Google 邮箱，连接时间更早
        await c.execute("""INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, connected_at)
                           VALUES ('me@school.example.jp', $1, $2, 'owner:test', now() - interval '1 day')""", sealer.seal("rt2"), f"{mail.SCOPE} {mail.SEND_SCOPE}")
        agent = await create_key(c, "agent", ["read", "write", "sealed", "mail"])
    A, H = {"Authorization": f"Bearer {agent}"}, {"Origin": settings.origin}
    with app(FakeGmail([msg("g1abcdef", "hello", "hi")])) as tc:
        box = tc.get("/api/mailbox", headers=H).json()         # 没设过：退回「最早连的 Gmail」
        assert box["account"] == "me@school.example.jp" and [a["primary"] for a in box["accounts"]] == [True, False, False]
        assert tc.post("/api/mail/primary", json={"email": "me@example.com"}, headers=A).status_code == 403      # 只有本人能设
        assert tc.post("/api/mail/primary", json={"email": "nobody@example.com"}, headers=H).status_code >= 400
        st = tc.post("/api/mail/primary", json={"email": "me@example.com"}, headers=H).json()
        assert {a["email"] for a in st["accounts"] if a["primary"]} == {"me@example.com"}
        box = tc.get("/api/mailbox", headers=H).json()
        assert box["account"] == "me@example.com" and [a["email"] for a in box["accounts"]] == ["me@example.com", "me@school.example.jp", ME]
        # 新写的信不选发件邮箱：从主邮箱发（只存草稿，不真发）
        assert tc.post("/api/mailbox/outbox", json={"to": "a@example.com", "subject": "s", "body": "b"}, headers=H).json()["account"] == "me@example.com"
        # 到这里个人 Gmail 的连接时间比学校邮箱晚（重新连接之后就是这个样子），主邮箱照样是设的那个，不看连接先后
        # 主邮箱也可以是 Gmail 以外的邮箱
        tc.post("/api/mail/primary", json={"email": ME}, headers=H)
        assert tc.get("/api/mailbox", headers=H).json()["account"] == ME
        # 把主邮箱断开：设置清掉，退回按连接先后算
        assert tc.post(f"/api/mail/accounts/{ME}/delete", json={}, headers=H).status_code == 200
        box = tc.get("/api/mailbox", headers=H).json()
        assert box["account"] == "me@school.example.jp" and len(box["accounts"]) == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_viewer_can_open_a_mailbox_without_writing_the_list_cache(pool, clean, settings, servers):
    """2026-11-16 线上：只读旁观（助手看页面用的登录）打开邮箱 500——读列表时顺手写列表缓存，连接是只读的，
    ReadOnlySQLTransactionError。现在旁观时不写缓存，照常给列表。"""
    from hakoniwa import mailbox, viewer
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_imap(pool, sealer)
    servers(INBOX)
    tok = viewer.READ_ONLY.set(True)
    try:
        async with pool.acquire() as c, httpx.AsyncClient() as http:
            acct = await c.fetchrow("SELECT * FROM mail_accounts WHERE email = $1", ME)
            got = await mailbox.listing(http, c, sealer, acct, force=True)
    finally:
        viewer.READ_ONLY.reset(tok)
    assert len(got["messages"]) == 3 and got["cached"] is False
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM mailbox_list_cache") == 0
