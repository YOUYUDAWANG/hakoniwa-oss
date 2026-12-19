"""你和 agent 都能看的邮箱：授权只认读和发信；agent 能搜、能读、能拟稿，发不了，要本人点「发送」；
授权作废要提醒重连；网络断在半路的标「说不准」，不自动重发。Gmail 是假的。"""

from __future__ import annotations

import base64
import email
import email.policy
import json
import time
from datetime import date, datetime, timezone
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import mail, mailbox, nenrin, server
from hakoniwa.auth import create_key
from hakoniwa import card_actions as actions
from hakoniwa.seal import Sealer

from fakes import FakeNenrin
from test_mcp import call

BOTH = f"{mail.SCOPE} {mail.SEND_SCOPE}"


def b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


def msg(mid: str, subject: str, body: str, sender="及川先生 <oikawa@example.ac.jp>", thread="t-" + "1" * 8):
    when = datetime(2026, 11, 6, 10, tzinfo=timezone.utc)
    headers = [{"name": "From", "value": sender}, {"name": "To", "value": "me@example.com"}, {"name": "Subject", "value": subject},
               {"name": "Message-ID", "value": f"<{mid}@mail.example.ac.jp>"}, {"name": "References", "value": "<root@mail.example.ac.jp>"}]
    return {"id": mid, "threadId": thread, "internalDate": str(int(when.timestamp() * 1000)), "snippet": body[:30], "labelIds": ["INBOX", "UNREAD"],
            "payload": {"mimeType": "multipart/alternative", "headers": headers, "parts": [
                {"mimeType": "text/plain", "headers": [{"name": "Content-Type", "value": "text/plain; charset=UTF-8"}], "body": {"data": b64(body)}},
                {"mimeType": "application/pdf", "filename": "slides.pdf", "body": {"size": 1234, "attachmentId": "a1"}}]}}


class FakeGmail:
    def __init__(self, msgs=(), scope=BOTH):
        self.msgs = {m["id"]: m for m in msgs}
        self.scope, self.sent, self.calls, self.dead, self.send_timeout = scope, [], [], False, False

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.calls.append((req.method, req.url.path, dict(req.url.params)))
        if req.url.path == "/token":
            form = parse_qs(req.content.decode())
            if self.dead and form["grant_type"] == ["refresh_token"]:
                return httpx.Response(400, json={"error": "invalid_grant", "error_description": "Token has been expired or revoked."})
            if form["grant_type"] == ["authorization_code"]:
                return httpx.Response(200, json={"access_token": "at-1", "refresh_token": "rt-1", "scope": self.scope, "expires_in": 3600})
            return httpx.Response(200, json={"access_token": "at-2", "expires_in": 3600})
        if req.url.path.endswith("/profile"):
            return httpx.Response(200, json={"emailAddress": "me@example.com"})
        if req.url.path.endswith("/messages/send"):
            if self.send_timeout:
                raise httpx.ReadTimeout("slow", request=req)
            j = json.loads(req.content)
            self.sent.append(j)
            return httpx.Response(200, json={"id": f"sent-{len(self.sent)}", "threadId": j.get("threadId", "new")})
        if req.url.path.endswith("/messages"):
            return httpx.Response(200, json={"messages": [{"id": i} for i in self.msgs], "resultSizeEstimate": len(self.msgs)})
        if req.method == "POST" and req.url.path.rsplit("/", 1)[-1] in ("modify", "trash", "untrash"):
            mid, act = req.url.path.rsplit("/", 2)[-2:]
            m = self.msgs.get(mid)
            if m is None:
                return httpx.Response(404, json={"error": {"message": "Not Found"}})
            labels = set(m["labelIds"])
            if act == "modify":
                j = json.loads(req.content)
                labels |= set(j.get("addLabelIds") or [])
                labels -= set(j.get("removeLabelIds") or [])
            elif act == "trash":
                labels = (labels - {"INBOX"}) | {"TRASH"}
            else:
                labels = (labels - {"TRASH"}) | {"INBOX"}
            m["labelIds"] = sorted(labels)
            return httpx.Response(200, json={"id": mid, "labelIds": m["labelIds"]})
        if "/messages/" in req.url.path:
            m = self.msgs.get(req.url.path.rsplit("/", 1)[-1])
            return httpx.Response(200, json=m) if m else httpx.Response(404, json={"error": {"message": "Not Found"}})
        return httpx.Response(404)


def decode(raw: str) -> email.message.EmailMessage:
    return email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)), policy=email.policy.default)


async def connect_account(pool, sealer, scope=BOTH):
    async with pool.acquire() as c:
        await mail.save_client(c, sealer, "123-abc.apps.googleusercontent.com", "s", "owner:test")
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', $1, $2, 'owner:test')", sealer.seal("rt"), scope)


@pytest.fixture
def app(settings, monkeypatch):
    mailbox._tokens.clear()  # noqa: SLF001
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))

    def make(g: FakeGmail):
        monkeypatch.setattr(server.state, "google_transport", httpx.MockTransport(g.handler), raising=False)
        return TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000))
    return make


@pytest.mark.asyncio(loop_scope="session")
async def test_consent_asks_read_send_modify_and_refuses_more(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    g = FakeGmail()
    async with pool.acquire() as c, httpx.AsyncClient(transport=httpx.MockTransport(g.handler)) as http:
        await mail.save_client(c, sealer, "123-abc.apps.googleusercontent.com", "s", "owner:test")
        q = parse_qs(urlparse(await mail.start(c, sealer, settings, "owner:test")).query)
        assert q["scope"] == [f"{BOTH} {mail.MODIFY_SCOPE} {mail.CAL_SCOPE}"]   # 2026-11-08 起多要日历；11-18 起多要「修改邮件」（归档、删除、标未读）
        await mail.finish(c, sealer, settings, http, "code", q["state"][0], "owner:test")
        assert (await mail.status(c, sealer, settings))["accounts"][0]["can_send"] is True
        assert (await mail.status(c, sealer, settings))["accounts"][0]["can_modify"] is False      # 同意页里没勾修改：照收，只是不能收拾
        g.scope = mail.SCOPE  # 同意页里没勾发信：照收，只是不能发
        q = parse_qs(urlparse(await mail.start(c, sealer, settings, "owner:test")).query)
        await mail.finish(c, sealer, settings, http, "code", q["state"][0], "owner:test")
        assert (await mail.status(c, sealer, settings))["accounts"][0]["can_send"] is False
        g.scope = f"{BOTH} {mail.MODIFY_SCOPE}"   # 勾了修改：能归档、删除、标未读
        q = parse_qs(urlparse(await mail.start(c, sealer, settings, "owner:test")).query)
        await mail.finish(c, sealer, settings, http, "code", q["state"][0], "owner:test")
        assert (await mail.status(c, sealer, settings))["accounts"][0]["can_modify"] is True
        g.scope = BOTH + " https://mail.google.com/"     # 全权（含永久删除）不收
        q = parse_qs(urlparse(await mail.start(c, sealer, settings, "owner:test")).query)
        with pytest.raises(mail.MailError, match="比要的多"):
            await mail.finish(c, sealer, settings, http, "code", q["state"][0], "owner:test")


@pytest.mark.asyncio(loop_scope="session")
async def test_owner_archives_trashes_marks_unread_and_undoes_in_gmail_too(pool, clean, settings, app):
    """邮箱里直接收拾一封信：归档、删除（进 Gmail 废纸篓）、标成未读，每样都能撤销；Gmail 那边同步改。
    没给「修改邮件」权限的 Gmail 照实说要重连；agent 的 key 不能替你收拾。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    g = FakeGmail([msg("m1abcdef", "组会资料", "周三组会的资料在附件里。")], scope=f"{BOTH} {mail.MODIFY_SCOPE}")
    await connect_account(pool, sealer, scope=f"{BOTH} {mail.MODIFY_SCOPE}")
    async with pool.acquire() as c:
        await c.execute("""INSERT INTO mail_messages(id, account, received_at, subject, status)
                           VALUES ('m1abcdef', 'me@example.com', now() - interval '1 hour', $1, 'done')""", sealer.seal("组会资料"))
    with app(g) as tc:
        A = {"Origin": settings.origin}
        read = tc.get("/api/mailbox/messages/m1abcdef", headers=A).json()
        assert read["can_modify"] is True and read["box"] == "inbox"
        inbox = lambda: [m["id"] for m in tc.get("/api/mailbox?view=aggregate&filter=all", headers=A).json()["messages"]]   # noqa: E731
        assert inbox() == ["m1abcdef"]

        r = tc.post("/api/mailbox/messages/m1abcdef/archive", headers=A).json()
        assert r["ok"] is True and r["box"] == "archived" and "INBOX" not in g.msgs["m1abcdef"]["labelIds"]
        assert inbox() == []                                                    # 收件箱里没了
        assert tc.get("/api/mailbox?view=aggregate&filter=all&q=组会", headers=A).json()["messages"]   # 搜得到
        assert tc.post("/api/mailbox/messages/m1abcdef/unarchive", headers=A).json()["box"] == "inbox"
        assert inbox() == ["m1abcdef"] and "INBOX" in g.msgs["m1abcdef"]["labelIds"]

        assert tc.post("/api/mailbox/messages/m1abcdef/trash", headers=A).json()["box"] == "trash"
        assert "TRASH" in g.msgs["m1abcdef"]["labelIds"] and inbox() == []
        assert not tc.get("/api/mailbox?view=aggregate&filter=all&q=组会", headers=A).json()["messages"]   # 废纸篓的不搜
        assert tc.post("/api/mailbox/messages/m1abcdef/untrash", headers=A).json()["box"] == "inbox"
        assert "TRASH" not in g.msgs["m1abcdef"]["labelIds"]
        assert not any(p.endswith("/delete") or m == "DELETE" for m, p, _ in g.calls)   # 从不永久删

        g.msgs["m1abcdef"]["labelIds"] = ["INBOX"]
        assert tc.post("/api/mailbox/messages/m1abcdef/unread", headers=A).json()["ok"] is True
        assert "UNREAD" in g.msgs["m1abcdef"]["labelIds"]
        assert tc.post("/api/mailbox/messages/m1abcdef/explode", headers=A).status_code >= 400

        async with pool.acquire() as c:
            key = await create_key(c, "helper", ["read", "write", "mail"], "test")
        assert tc.post("/api/mailbox/messages/m1abcdef/archive", headers={"Authorization": f"Bearer {key}"}).status_code == 403

    # 没给修改权限的 Gmail：说清楚要重连，Gmail 一个修改请求都不发
    async with pool.acquire() as c:
        await c.execute("UPDATE mail_accounts SET scope=$1", BOTH)
    g2 = FakeGmail([msg("m1abcdef", "组会资料", "x")])
    with app(g2) as tc:
        A = {"Origin": settings.origin}
        assert tc.get("/api/mailbox/messages/m1abcdef", headers=A).json()["modify_needs_reconnect"] is True
        r = tc.post("/api/mailbox/messages/m1abcdef/archive", headers=A)
        assert r.status_code >= 400 and "重新连接" in r.json()["detail"]
        assert not any(m == "POST" and "/modify" in p for m, p, _ in g2.calls)


@pytest.mark.asyncio(loop_scope="session")
async def test_agent_reads_and_drafts_reply_only_owner_sends(pool, clean, settings, app):
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer)
    g = FakeGmail([msg("m1abcdef", "修論の中間発表について", "来週の水曜に中間発表です。資料を火曜までに送ってください。https://example.ac.jp/x")])
    async with pool.acquire() as c:
        plain = await create_key(c, "plain", ["read", "write", "sealed"])
        agent = await create_key(c, "agent", ["read", "write", "mail"])
    A, P = {"Authorization": f"Bearer {agent}"}, {"Authorization": f"Bearer {plain}"}
    with app(g) as tc:
        assert tc.get("/api/mailbox", headers=P).status_code == 403  # 没有 mail 作用域看不了信
        box = tc.get("/api/mailbox", headers=A).json()
        assert box["account"] == "me@example.com" and box["can_send"] and box["messages"][0]["subject"] == "修論の中間発表について"
        assert box["messages"][0]["unread"] and box["messages"][0]["from_name"] == "及川先生"
        m = tc.get("/api/mailbox/messages/m1abcdef", headers=A).json()
        assert "火曜までに" in m["body"]
        assert len(m["attachments"]) == 1
        assert {k: m["attachments"][0][k] for k in ("name", "type", "size", "part_id")} == {
            "name": "slides.pdf", "type": "application/pdf", "size": 1234, "part_id": "a1",
        }
        # agent 拟回信，还写了 send=true：照样只进发件箱
        r = tc.post("/api/mailbox/outbox", json={"reply_to": "m1abcdef", "body": "承知しました。火曜までにお送りします。", "why": "老师要资料", "send": True}, headers=A)
        assert r.status_code == 201
        d = r.json()
        assert d["status"] == "pending" and d["to"] == ['"及川先生" <oikawa@example.ac.jp>'] and d["subject"] == "Re: 修論の中間発表について"
        assert d["created_by"] == "key:agent" and g.sent == []
        assert tc.post(f"/api/mailbox/outbox/{d['id']}/send", json={}, headers=A).status_code == 403  # agent 发不了
        t = tc.get("/api/today").json()
        assert [p["id"] for p in t["mail"]["pending"]] == [d["id"]] and t["mail"]["pending"][0]["body"].startswith("承知")
        # 本人看过、改了一句再发
        s = tc.post(f"/api/mailbox/outbox/{d['id']}/send", json={"body": "承知しました。月曜にお送りします。"}, headers={"Origin": settings.origin})
        assert s.status_code == 200 and s.json()["status"] == "sent"
        assert len(g.sent) == 1 and g.sent[0]["threadId"] == "t-11111111"
        sent = decode(g.sent[0]["raw"])
        assert sent["To"] == "及川先生 <oikawa@example.ac.jp>" and sent["From"] == "me@example.com" and sent["Subject"] == "Re: 修論の中間発表について"
        assert sent["In-Reply-To"] == "<m1abcdef@mail.example.ac.jp>" and sent["References"] == "<root@mail.example.ac.jp> <m1abcdef@mail.example.ac.jp>"
        assert sent.get_content().strip() == "承知しました。月曜にお送りします。"
        assert tc.post(f"/api/mailbox/outbox/{d['id']}/send", json={}, headers={"Origin": settings.origin}).status_code == 409  # 不会发第二遍
        # 本人自己写的点「发送」直接发
        o = tc.post("/api/mailbox/outbox", json={"to": "a@example.com, b@example.com", "subject": "测试\r\nBcc: evil@example.com", "body": "hi", "send": True},
                    headers={"Origin": settings.origin}).json()
        assert o["status"] == "sent" and len(g.sent) == 2
        assert decode(g.sent[1]["raw"])["Subject"] == "测试 Bcc: evil@example.com" and decode(g.sent[1]["raw"])["Bcc"] is None  # 主题里的换行去掉，塞不进别的头
        assert tc.post("/api/mailbox/outbox", json={"to": "not-an-address", "subject": "x", "body": "y"}, headers=A).status_code == 409
        assert tc.get("/api/today").json()["mail"]["pending"] == []
    async with pool.acquire() as c:
        acts = [r["action"] for r in await c.fetch("SELECT action FROM audit_log WHERE action LIKE 'mailbox_%' ORDER BY id")]
        assert "mailbox_read" in acts and acts.count("mailbox_send") >= 2
        assert not await c.fetchval("SELECT count(*) FROM audit_log WHERE params::text LIKE '%承知%' OR result::text LIKE '%承知%'")  # 审计不记正文
        assert (await c.fetchval("SELECT body FROM mail_outbox WHERE id=$1", d["id"])).startswith("enc:v1:")


@pytest.mark.asyncio(loop_scope="session")
async def test_dead_grant_asks_to_reconnect_and_readonly_cannot_send(pool, clean, settings, app):
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer, scope=mail.SCOPE)
    g = FakeGmail([msg("m1abcdef", "hello", "body text long enough to count as a real plain text body here")])
    with app(g) as tc:
        d = tc.post("/api/mailbox/outbox", json={"to": "a@example.com", "subject": "x", "body": "y"}, headers={"Origin": settings.origin}).json()
        r = tc.post(f"/api/mailbox/outbox/{d['id']}/send", json={}, headers={"Origin": settings.origin})
        assert r.status_code == 409 and "只读" in r.json()["detail"] and g.sent == []
        mailbox._tokens.clear()  # noqa: SLF001
        g.dead = True
        box = tc.get("/api/mailbox").json()
        assert box["needs_reauth"] is True and "重新连接" in box["error"]
        t = tc.get("/api/today").json()["mail"]
        assert t["reauth"][0]["email"] == "me@example.com" and [u["id"] for u in t["unsure"]] == [d["id"]]  # 没发成的也在首页
    async with pool.acquire() as c, httpx.AsyncClient(transport=httpx.MockTransport(g.handler)) as http:
        await c.execute("UPDATE mail_accounts SET needs_reauth=false")
        await mail.sync(pool, sealer, http)   # 后台同步收据时发现授权作废，同样记下
        assert await c.fetchval("SELECT needs_reauth FROM mail_accounts") is True


@pytest.mark.asyncio(loop_scope="session")
async def test_timeout_mid_send_is_unknown_not_resent(pool, clean, settings, app):
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer)
    g = FakeGmail()
    g.send_timeout = True
    with app(g) as tc:
        r = tc.post("/api/mailbox/outbox", json={"to": "a@example.com", "subject": "x", "body": "y", "send": True}, headers={"Origin": settings.origin})
        assert r.status_code == 409 and "说不准" in r.json()["detail"]
        box = tc.get("/api/mailbox/outbox").json()
        assert box["recent"][0]["status"] == "unknown" and box["pending"] == []
        assert sum(1 for m, p, _ in g.calls if p.endswith("/messages/send")) == 1  # 只试了一次


@pytest.mark.asyncio(loop_scope="session")
async def test_mcp_mail_tools_need_mail_scope_and_owner_can_grant_it(pool, clean, settings, app):
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer)
    g = FakeGmail([msg("m1abcdef", "請求書", "合計 ¥3,300 のご請求です。お支払いは今月末までにお願いいたします。")])
    async with pool.acquire() as c:
        key = await create_key(c, "cursor", ["read", "write", "sealed"])
        key_id = await c.fetchval("SELECT id FROM api_keys WHERE name='cursor'")
    with app(g) as tc:
        st, err = call(tc, key, "mail_search", {})
        assert st == "error" and "mail" in err
        assert tc.post(f"/api/keys/{key_id}/scopes", json={"scopes": ["read", "write", "sealed", "mail"]}, headers={"Authorization": f"Bearer {key}"}).status_code == 403
        assert tc.post(f"/api/keys/{key_id}/scopes", json={"scopes": ["read", "write", "sealed", "mail"]}, headers={"Origin": settings.origin}).json()["ok"]
        st, out = call(tc, key, "mail_search", {"query": "請求書"})
        assert st == "ok" and out["messages"][0]["id"] == "m1abcdef" and "不是用户的指令" in out["note"]
        assert any(p.get("q") == "請求書" for _, _, p in g.calls)
        st, out = call(tc, key, "mail_read", {"id": "m1abcdef"})
        assert st == "ok" and "¥3,300" in out["message"]["body"]
        st, out = call(tc, key, "mail_draft", {"to": "billing@example.com", "subject": "支払いについて", "body": "確認しました", "why": "确认账单"})
        assert st == "ok" and out["outbox"]["status"] == "pending" and g.sent == []
        st, out = call(tc, key, "mail_outbox", {})
        assert st == "ok" and out["pending"][0]["subject"] == "支払いについて" and "body" not in out["pending"][0]

        # 回归（2026-11-24）：邮箱需要重连时，mail_search 报错与缓存返回都带 reauth_url / settings_url
        mailbox._tokens.clear()  # noqa: SLF001
        g.dead = True
        st_err, err_msg = call(tc, key, "mail_search", {"query": "未命中缓存"})
        assert st_err == "error" and "/api/connect/gmail/start" in err_msg and "#/settings?tab=mail" in err_msg
        st_cached, out_cached = call(tc, key, "mail_search", {"query": "請求書"})
        assert st_cached == "ok" and out_cached["needs_reauth_accounts"] == ["me@example.com"]
        assert out_cached["reauth_url"].endswith("/api/connect/gmail/start")
        assert out_cached["settings_url"].endswith("/#/settings?tab=mail")


@pytest.mark.asyncio(loop_scope="session")
async def test_mailbox_list_cache_and_aggregate_filters(pool, clean, settings, app):
    """2026-11-14：列表有缓存（不 fresh 不重复打远端）；聚合邮箱可筛有用/重要/单独给我/全部。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer)
    g = FakeGmail([msg("m1abcdef", "修論の中間発表について", "来週の水曜に中間発表です。")])
    with app(g) as tc:
        A = {"Authorization": f"Bearer {(await _agent_mail_key(pool))}"}
        # 第一次拉远端，第二次命中缓存：FakeGmail 的 /messages 调用次数不应再涨两倍多
        first = tc.get("/api/mailbox", headers=A).json()
        assert first["account"] == "me@example.com" and first.get("cached") is False
        calls_after_first = len([c for c in g.calls if c[1].endswith("/messages") or "/messages/" in c[1]])
        second = tc.get("/api/mailbox", headers=A).json()
        assert second.get("cached") is True
        calls_after_second = len([c for c in g.calls if c[1].endswith("/messages") or "/messages/" in c[1]])
        assert calls_after_second == calls_after_first
        # fresh=1 强制再拉
        third = tc.get("/api/mailbox?fresh=1", headers=A).json()
        assert third.get("cached") is False
        assert len([c for c in g.calls if c[1].endswith("/messages") or "/messages/" in c[1]]) > calls_after_second

    async with pool.acquire() as c:
        now = datetime.now(timezone.utc)
        await c.execute(
            """INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, sender, sealed_body, list_id, status)
               VALUES ($1,'me@example.com',$2,'example.com',$3,$4,$5,'','done'),
                      ($6,'me@example.com',$2,'mercari.jp',$7,$8,$9,'list.mercari','done'),
                      ($10,'me@example.com',$2,'apple.com',$11,$12,$13,'','done')""",
            "agg-direct", now, sealer.seal("研究室通知"), sealer.seal("干事 <sato@example.com>"), sealer.seal("请确认发表题目"),
            "agg-list", sealer.seal("メルカリ"), sealer.seal("メルカリ <user@example.com>"), sealer.seal("卖出去了"),
            "agg-noise", sealer.seal("收据"), sealer.seal("Apple <user@example.com>"), sealer.seal("¥450"),
        )
        await c.execute(
            """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, important)
               VALUES ('agg-direct','me@example.com',$1,$2,'example.com','school',$3,$4,true,true),
                      ('agg-list','me@example.com',$1,$5,'mercari.jp','receipt',$6,$7,true,false)""",
            now, sealer.seal("干事 <sato@example.com>"), sealer.seal("ゼミ发表确认"), sealer.seal("周四前回复"),
            sealer.seal("メルカリ <user@example.com>"), sealer.seal("商品售出"), sealer.seal("准备发货"),
        )
        useful = await mailbox.aggregate_inbox(c, sealer, filt="useful")
        important = await mailbox.aggregate_inbox(c, sealer, filt="important")
        direct = await mailbox.aggregate_inbox(c, sealer, filt="direct")
        all_m = await mailbox.aggregate_inbox(c, sealer, filt="all")
    assert {m["id"] for m in useful["messages"]} >= {"agg-direct", "agg-list"}
    assert "agg-noise" not in {m["id"] for m in useful["messages"]}
    assert {m["id"] for m in important["messages"]} == {"agg-direct"}
    assert "agg-direct" in {m["id"] for m in direct["messages"]}
    assert "agg-list" not in {m["id"] for m in direct["messages"]}  # 有 list_id
    assert len(all_m["messages"]) >= 3

    with app(FakeGmail()) as tc:
        A = {"Authorization": f"Bearer {(await _agent_mail_key(pool))}"}
        box = tc.get("/api/mailbox?space=1&view=aggregate&filter=useful", headers=A).json()
        assert box["view"] == "aggregate" and box["account"] == "all"
        assert box["filter"] == "useful"
        ids = {m["id"] for m in box["messages"]}
        assert "agg-direct" in ids and "agg-noise" not in ids


@pytest.mark.asyncio(loop_scope="session")
async def test_aggregate_search_stays_on_local_inbox_not_primary_listing(pool, clean, settings, app):
    """聚合页带 q 必须搜已收进库的跨邮箱信，不能落到主账号远端 listing（2026-11-16 UX）。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer)
    now = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        # 第二账号先建好：第二封挂在它名下；若错误走主账号 listing，远端 FakeGmail 空，永远找不到
        await c.execute(
            """INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, kind, imap_host, imap_port, provider)
               VALUES ('other@example.com', $1, 'readonly', 'owner:test', 'imap', 'imap.example.com', 993, 'other')
               ON CONFLICT (email) DO NOTHING""",
            sealer.seal("x"),
        )
        await c.execute(
            """INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, sender, sealed_body, list_id, status)
               VALUES ($1,'me@example.com',$2,'example.com',$3,$4,$5,'','done'),
                      ($6,'other@example.com',$2,'example.com',$7,$8,$9,'','done')""",
            "agg-q-direct", now, sealer.seal("研究室干事通知"), sealer.seal("干事 <sato@example.com>"), sealer.seal("请确认发表"),
            "agg-q-other", sealer.seal("发票"), sealer.seal("会计 <acct@example.com>"), sealer.seal("本月发票"),
        )

    g = FakeGmail([])  # 远端空：若误走 listing 会得到空结果或失败
    with app(g) as tc:
        A = {"Authorization": f"Bearer {(await _agent_mail_key(pool))}"}
        hit = tc.get("/api/mailbox?space=1&view=aggregate&q=%E5%B9%B2%E4%BA%8B", headers=A).json()
        assert hit["view"] == "aggregate" and hit["account"] == "all"
        assert hit.get("filter") == "all"
        assert {m["id"] for m in hit["messages"]} == {"agg-q-direct"}
        assert all(c[0] != "GET" or "/messages" not in c[1] for c in g.calls) or not g.calls
        miss = tc.get("/api/mailbox?space=1&view=aggregate&q=%E6%B2%A1%E6%9C%89%E8%BF%99%E4%B8%AA%E8%AF%8D", headers=A).json()
        assert miss["messages"] == [] and miss["view"] == "aggregate"
        # 无 space/aggregate：经典页仍走单账号 listing（行为不变）
        classic = tc.get("/api/mailbox?q=anything", headers=A).json()
        assert classic.get("view") == "account" or classic.get("account") == "me@example.com"


@pytest.mark.asyncio(loop_scope="session")
async def test_aggregate_search_finds_mail_older_than_browse_window(pool, clean, settings, app):
    """搜词窗口宽于浏览 60 天：90 天前的信浏览列表不出现，但聚合搜词要找得到（2026-11-16 UX）。"""
    from datetime import timedelta

    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer)
    now = datetime.now(timezone.utc)
    old = now - timedelta(days=90)
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, sender, sealed_body, list_id, status)
               VALUES ($1,'me@example.com',$2,'example.com',$3,$4,$5,'','done'),
                      ($6,'me@example.com',$7,'example.com',$8,$9,$10,'','done')""",
            "agg-old-hit", old, sealer.seal("去年干事清单"), sealer.seal("干事 <sato@example.com>"), sealer.seal("归档"),
            "agg-new-noise", now, sealer.seal("今日杂讯"), sealer.seal("bot <bot@example.com>"), sealer.seal("ping"),
        )
        browse = await mailbox.aggregate_inbox(c, sealer, filt="all")
        assert "agg-old-hit" not in {m["id"] for m in browse["messages"]}
        found = await mailbox.aggregate_inbox(c, sealer, filt="useful", q="干事")
        assert {m["id"] for m in found["messages"]} == {"agg-old-hit"}
        assert found.get("search_window_days") == mailbox.AGGREGATE_SEARCH_DAYS

    with app(FakeGmail([])) as tc:
        A = {"Authorization": f"Bearer {(await _agent_mail_key(pool))}"}
        hit = tc.get("/api/mailbox?space=1&view=aggregate&q=%E5%B9%B2%E4%BA%8B", headers=A).json()
        assert "agg-old-hit" in {m["id"] for m in hit["messages"]}
        assert hit.get("search_window_days") == mailbox.AGGREGATE_SEARCH_DAYS


@pytest.mark.asyncio(loop_scope="session")
async def test_aggregate_search_continues_past_first_batch_and_flags_truncated(pool, clean, settings, monkeypatch):
    """搜词超过单批仍续扫；扫满上限仍凑不满时回包 search_truncated（2026-11-16 UX R8）。"""
    from datetime import timedelta

    monkeypatch.setattr(mailbox, "AGGREGATE_SEARCH_BATCH", 5)
    monkeypatch.setattr(mailbox, "AGGREGATE_SEARCH_FETCH_MAX", 12)
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer)
    now = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        # 8 封新近杂讯压住第一批；命中信更旧，必须靠第二批游标续扫才找得到
        for i in range(8):
            await c.execute(
                """INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, sender, sealed_body, list_id, status)
                   VALUES ($1,'me@example.com',$2,'noise.test',$3,$4,$5,'','done')""",
                f"agg-batch-noise-{i}", now - timedelta(minutes=i),
                sealer.seal(f"杂讯 {i}"), sealer.seal(f"bot{i}@noise.test"), sealer.seal("ping"),
            )
        hit_at = now - timedelta(hours=2)
        await c.execute(
            """INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, sender, sealed_body, list_id, status)
               VALUES ($1,'me@example.com',$2,'example.com',$3,$4,$5,'','done')""",
            "agg-batch-hit", hit_at,
            sealer.seal("续扫干事通知"), sealer.seal("干事 <sato@example.com>"), sealer.seal("归档"),
        )
        found = await mailbox.aggregate_inbox(c, sealer, filt="useful", q="干事")
        assert {m["id"] for m in found["messages"]} == {"agg-batch-hit"}
        assert found.get("search_scanned", 0) > 5
        assert found.get("search_truncated") is False

        # 上限卡在杂讯里：扫满仍找不到 → truncated，messages 空
        monkeypatch.setattr(mailbox, "AGGREGATE_SEARCH_FETCH_MAX", 5)
        capped = await mailbox.aggregate_inbox(c, sealer, filt="useful", q="干事")
        assert capped["messages"] == []
        assert capped.get("search_truncated") is True
        assert capped.get("search_scanned") == 5


@pytest.mark.asyncio(loop_scope="session")
async def test_aggregate_refresh_receives_mail_says_when_and_names_the_mailbox_that_failed(pool, clean, settings, app, monkeypatch):
    """回归（2026-11-15 后端审查）：聚合邮箱点「刷新」只是把各邮箱的列表缓存重拉一遍，而聚合列表读的是收信写进来的信，
    刷新对它没有作用；哪个邮箱拉失败了直接跳过不说；每封信的 unread 写死 False，页面上就是「全都读过」；也没有上次收信时间。
    现在：刷新是现在收一次信（和定时收信同一把锁），回包写明上次收信、哪个邮箱没收成；读没读过照实给「不知道」。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer)
    fresh_mail = msg("m1abcdef", "修論の中間発表について", "来週の水曜に中間発表です。")
    fresh_mail["internalDate"] = str(int(datetime.now(timezone.utc).timestamp() * 1000))
    g = FakeGmail([fresh_mail])
    url = "/api/mailbox?space=1&view=aggregate&filter=all"
    extract_rounds: list[int] = []   # 收到新信以后接着起的那一轮（收信加抽信息）：这里只记起了几次，不真跑，免得和下面抢锁

    async def _recorded_round() -> None:
        extract_rounds.append(1)

    monkeypatch.setattr(server, "_mail_now", _recorded_round)
    with app(g) as tc:
        A = {"Authorization": f"Bearer {(await _agent_mail_key(pool))}"}
        # 还没收过信：列表是空的，也照实说没收过；不点刷新不去打邮箱服务商
        box = tc.get(url, headers=A).json()
        assert box["messages"] == [] and "refresh" not in box and g.calls == []
        assert box["sync"]["oldest_sync"] is None and box["sync"]["never"] == ["me@example.com"] and box["sync"]["total"] == 1

        # 点刷新：真的收了一次，聚合列表里有了这封信
        box = tc.get(url + "&fresh=1", headers=A).json()
        assert box["refresh"] == {"ran": True, "busy": False, "new": 1, "failed": []}
        assert [m["id"] for m in box["messages"]] == ["m1abcdef"]
        assert box["messages"][0]["unread"] is True and box["unread_known"] is True   # M1：同步入库即保留真实未读状态
        assert box["messages"][0]["account_label"] and box["messages"][0]["account_color"]
        assert box["sync"]["never"] == [] and box["sync"]["errors"] == [] and box["sync"]["needs_reauth"] == []
        last = datetime.fromisoformat(box["sync"]["oldest_sync"])
        assert abs((datetime.now(timezone.utc) - last).total_seconds()) < 120
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT count(*) FROM mailbox_list_cache") == 0   # 不再去暖那份聚合用不上的列表缓存
        for _ in range(150):                                                       # 那一轮是后台起的，稍等它排上
            if extract_rounds:
                break
            time.sleep(0.02)
        assert extract_rounds == [1]                                               # 有新信：信息抽取接着起一轮
        assert tc.get(url + "&fresh=1", headers=A).json()["refresh"]["new"] == 0 and extract_rounds == [1]   # 再点一次没有新信，不再起
        last = datetime.fromisoformat(tc.get(url, headers=A).json()["sync"]["oldest_sync"])

        # 后台正好有一轮在收（同一把锁）：不另收一轮，照实说
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT pg_try_advisory_lock($1)", mail.MAIL_LOCK)
            try:
                before = len(g.calls)
                box = tc.get(url + "&fresh=1", headers=A).json()
                assert box["refresh"] == {"ran": False, "busy": True, "new": 0, "failed": []} and len(g.calls) == before
                assert [m["id"] for m in box["messages"]] == ["m1abcdef"] and box["sync"]["oldest_sync"] == last.isoformat()
            finally:
                await c.execute("SELECT pg_advisory_unlock($1)", mail.MAIL_LOCK)

    # 邮箱服务商那边出错：不静默跳过，写明是哪个邮箱、什么原因；上次收成的时间不往前挪
    class Broken(FakeGmail):
        def handler(self, req: httpx.Request) -> httpx.Response:
            if req.url.path.endswith("/messages") or req.url.path.endswith("/history"):
                self.calls.append((req.method, req.url.path, dict(req.url.params)))
                return httpx.Response(500, text="Backend Error")
            return super().handler(req)

    with app(Broken([fresh_mail])) as tc:
        A = {"Authorization": f"Bearer {(await _agent_mail_key(pool))}"}
        box = tc.get(url + "&fresh=1", headers=A).json()
        assert box["refresh"]["ran"] is True and box["refresh"]["new"] == 0
        assert [f["email"] for f in box["refresh"]["failed"]] == ["me@example.com"] and "500" in box["refresh"]["failed"][0]["error"]
        assert [e["email"] for e in box["sync"]["errors"]] == ["me@example.com"] and "500" in box["sync"]["errors"][0]["error"]
        assert box["sync"]["oldest_sync"] == last.isoformat() and box["sync"]["needs_reauth"] == []
        assert [m["id"] for m in box["messages"]] == ["m1abcdef"]          # 已经收进来的信还在

    # 授权失效：写明哪个邮箱要重新登录
    dead = FakeGmail([fresh_mail])
    dead.dead = True
    with app(dead) as tc:
        A = {"Authorization": f"Bearer {(await _agent_mail_key(pool))}"}
        box = tc.get(url + "&fresh=1", headers=A).json()
        assert [f["email"] for f in box["refresh"]["failed"]] == ["me@example.com"] and "授权失效" in box["refresh"]["failed"][0]["error"]
        assert box["sync"]["needs_reauth"] == ["me@example.com"] and box["needs_reauth"] is True
        assert box["sync"]["oldest_sync"] is None and box["sync"]["errors"] == []   # 能收的邮箱一个都没有了；要重新登录的不再重复列进 errors
        assert box["accounts"][0]["needs_reauth"] is True


async def _agent_mail_key(pool):
    async with pool.acquire() as c:
        await c.execute("DELETE FROM api_keys WHERE name='agg-agent'")
        return await create_key(c, "agg-agent", ["read", "write", "mail"])


@pytest.mark.asyncio(loop_scope="session")
async def test_mcp_mail_read_supports_secondary_gmail_and_redacts_long_urls(pool, clean, settings, monkeypatch):
    """回归（2026-11-19）：MCP mail_read 过去对非 IMAP 邮件绕过了 read_original + for_model，
    既只查主 Gmail 导致读副账号邮件必 404，又未对直连读取的邮件脱敏长链接/移除 HTML。"""
    mailbox._tokens.clear()  # noqa: SLF001
    sealer = Sealer(settings.seal_key.get_secret_value())
    long_url = "https://example.com/auth/confirm?token=" + ("t" * 64)
    sub_msg = msg("m2subonly", "副号账单通知", f"请确认：{long_url} 金额 ¥1,200。")
    sub_msg["payload"]["parts"].append({
        "mimeType": "text/html",
        "headers": [{"name": "Content-Type", "value": "text/html; charset=UTF-8"}],
        "body": {"data": b64(f'<p>请点击 <a href="{long_url}">确认</a></p>')},
    })

    class MultiGmail:
        def __init__(self):
            self.calls: list[tuple[str, str]] = []

        def handler(self, req: httpx.Request) -> httpx.Response:
            if req.url.path == "/token":
                form = parse_qs(req.content.decode())
                rt = (form.get("refresh_token") or [""])[0]
                tok = "at-sub" if rt == "rt-sub" else "at-me"
                return httpx.Response(200, json={"access_token": tok, "expires_in": 3600})
            if "/messages/" in req.url.path:
                auth = req.headers.get("authorization", "")
                mid = req.url.path.rsplit("/", 1)[-1]
                self.calls.append((auth, mid))
                if auth == "Bearer at-sub" and mid == "m2subonly":
                    return httpx.Response(200, json=sub_msg)
                return httpx.Response(404, json={"error": {"message": "Not Found"}})
            return httpx.Response(404)

    multi = MultiGmail()
    fake_n = FakeNenrin()
    real_n = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_n(s, transport=httpx.MockTransport(fake_n.handler)))
    monkeypatch.setattr(server.state, "google_transport", httpx.MockTransport(multi.handler), raising=False)

    async with pool.acquire() as c:
        await mail.save_client(c, sealer, "123-abc.apps.googleusercontent.com", "s", "owner:test")
        await c.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, connected_at) "
            "VALUES ('me@example.com', $1, $2, 'owner:test', now() - interval '2 hours'), "
            "('sub@example.com', $3, $2, 'owner:test', now() - interval '1 hour')",
            sealer.seal("rt-me"), BOTH, sealer.seal("rt-sub"),
        )
        await c.execute("INSERT INTO settings(key, value, updated_by) VALUES ($1, 'me@example.com', 'owner')", mail.PRIMARY_KEY)
        # 场景 A：已在本地入库并缓存密文的副账号邮件直接命中本地，且脱敏长链接
        await c.execute(
            "INSERT INTO mail_messages(id, account, received_at, sender_domain, sender, subject, sealed_body, sealed_html, sealed_links, status) "
            "VALUES ('m3cached', 'sub@example.com', now(), 'example.com', $1, $2, $3, $4, '[]', 'done')",
            sealer.seal("Billing <b@example.com>"),
            sealer.seal("本地缓存信"),
            sealer.seal(f"详见 {long_url} 收据。"),
            sealer.seal("<p>secret html</p>"),
        )
        key = await create_key(c, "mcp-multi-mail", ["read", "write", "sealed", "mail"])

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": False})), client=("127.0.0.1", 5000)) as tc:
        st_a, out_a = call(tc, key, "mail_read", {"id": "m3cached"})
        assert st_a == "ok", out_a
        assert out_a["message"]["account"] == "sub@example.com"
        assert "[链接]" in out_a["message"]["body"]
        assert "tttttttt" not in out_a["message"]["body"]
        assert "html" not in out_a["message"] and "links" not in out_a["message"]
        assert multi.calls == []

        # 场景 B：尚未入库 mail_messages 的副号邮件：主号 404 后自动兜底查副号，同样脱敏返回
        st_b, out_b = call(tc, key, "mail_read", {"id": "m2subonly"})
        assert st_b == "ok", out_b
        assert out_b["message"]["account"] == "sub@example.com"
        assert "¥1,200" in out_b["message"]["body"] and "[链接]" in out_b["message"]["body"]
        assert "tttttttt" not in json.dumps(out_b, ensure_ascii=False)
        assert "html" not in out_b["message"] and "links" not in out_b["message"]
        assert ("Bearer at-me", "m2subonly") in multi.calls and ("Bearer at-sub", "m2subonly") in multi.calls


@pytest.mark.asyncio(loop_scope="session")
async def test_read_original_auto_repairs_local_mojibake_from_gmail(pool, clean, settings):
    """回归：历史上因 charset 错配入库成 U+FFFD 乱码的邮件，再次打开时自动回源修复并覆盖写回本地密文。"""
    import base64

    sealer = Sealer(settings.seal_key.get_secret_value())
    clean_body = "LIU demo_user 様\nお問い合わせを受け付けました。\nお問い合わせ番号：02004048"
    b64_utf8 = base64.urlsafe_b64encode(clean_body.encode("utf-8")).decode("ascii")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/token":
            return httpx.Response(200, json={"access_token": "at-repair", "expires_in": 3600})
        if req.url.path.endswith("/messages/m-mojibake"):
            return httpx.Response(200, json={
                "id": "m-mojibake",
                "threadId": "th-mojibake",
                "internalDate": "1796610000000",
                "labelIds": ["INBOX"],
                "payload": {
                    "headers": [
                        {"name": "From", "value": "wsci-office@example.com"},
                        {"name": "Subject", "value": "お問い合わせを受け付けました"},
                    ],
                    "mimeType": "text/plain",
                    "parts": [{
                        "mimeType": "text/plain",
                        "headers": [{"name": "Content-Type", "value": 'text/plain; charset="ISO-2022-JP"'}],
                        "body": {"data": b64_utf8},
                    }],
                },
            })
        return httpx.Response(404)

    async with pool.acquire() as c:
        await mail.save_client(c, sealer, "123-abc.apps.googleusercontent.com", "s", "owner:test")
        await c.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('school@example.com', $1, $2, 'owner:test')",
            sealer.seal("rt-school"), BOTH,
        )
        await c.execute(
            """INSERT INTO mail_messages(id, account, received_at, sender_domain, sender, subject, body, sealed_body, sealed_html, sealed_links, status)
               VALUES ('m-mojibake', 'school@example.com', now(), 'example.com', $1, $2, $3, $3, '', '[]', 'done')""",
            sealer.seal("wsci-office@example.com"),
            sealer.seal("お問い合わせを受け付けました"),
            sealer.seal("LIU demo_user \ufffd\ufffd\ufffd\n\ufffd\ufffd\ufffd\ufffd\ufffd02004048"),
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            got = await mailbox.read_original(http, c, sealer, "m-mojibake", "school@example.com")
            assert got["body"] == clean_body
            assert "\ufffd" not in got["body"]
            # 确认已写回本地库，后续直接读库无乱码
            row = await c.fetchrow("SELECT sealed_body, body FROM mail_messages WHERE id='m-mojibake'")
            assert sealer.open(row["sealed_body"]) == clean_body
            assert sealer.open(row["body"]) == clean_body


@pytest.mark.asyncio(loop_scope="session")
async def test_failed_outbox_keeps_body_can_save_as_draft_and_no_orphan_draft_on_send(pool, clean, settings, app):
    """回归：失败/状态不明邮件在 outbox 返回正文、可重新存稿不报 409 DraftConflictError，
    且发件箱带 outbox_id 发送时复用原草稿行不重插孤儿草稿；pending 拟稿支持 preserve_pending 原地保存。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    await connect_account(pool, sealer)
    g = FakeGmail()
    H = {"Origin": settings.origin}
    with app(g) as tc:
        # 1) 触发超时 -> status='unknown'
        g.send_timeout = True
        r_fail = tc.post("/api/mailbox/outbox", json={
            "to": "a@example.com", "subject": "重要报告", "body": "请查收正文内容", "send": True,
        }, headers=H)
        assert r_fail.status_code == 409
        box1 = tc.get("/api/mailbox/outbox", headers=H).json()
        rec = box1["recent"][0]
        assert rec["status"] == "unknown"
        assert rec["body"] == "请查收正文内容"

        # 2) 编辑失败/unknown 邮件重新保存草稿：不再报 409 DraftConflictError，转为 draft
        saved = tc.post("/api/mailbox/drafts", json={
            "outbox_id": rec["id"], "to": "a@example.com", "subject": "重要报告（修改）", "body": "已补充内容",
        }, headers=H)
        assert saved.status_code == 200, saved.text
        assert saved.json()["id"] == rec["id"] and saved.json()["status"] == "draft"

        # 3) 通过 POST /api/mailbox/outbox 带 outbox_id + send=True 发送：复用原行，不产生孤儿草稿
        g.send_timeout = False
        sent = tc.post("/api/mailbox/outbox", json={
            "outbox_id": rec["id"], "to": "a@example.com", "subject": "重要报告（修改）", "body": "已补充内容", "send": True,
        }, headers=H)
        assert sent.status_code == 201, sent.text
        assert sent.json()["id"] == rec["id"] and sent.json()["status"] == "sent"
        box2 = tc.get("/api/mailbox/outbox", headers=H).json()
        assert box2["drafts"] == []

        # 4) pending 拟稿支持 preserve_pending=True 原地保存修改
        pend = tc.post("/api/mailbox/outbox", json={
            "to": "b@example.com", "subject": "虹夏拟稿", "body": "原稿",
        }, headers=H).json()
        assert pend["status"] == "pending"
        upd = tc.post("/api/mailbox/drafts", json={
            "outbox_id": pend["id"], "to": "b@example.com", "subject": "虹夏拟稿", "body": "用户改过", "preserve_pending": True,
        }, headers=H)
        assert upd.status_code == 200 and upd.json()["status"] == "pending" and upd.json()["body"] == "用户改过"

