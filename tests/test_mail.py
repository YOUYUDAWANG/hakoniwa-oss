"""邮箱（Gmail 只读）：授权只认只读、state 用一次、正文抽完就清、订阅按周期推算续费、久没扣的标可能已取消。Google 和模型都是假的。"""

from __future__ import annotations

import asyncio
import base64
import json
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from hakoniwa import mail
from hakoniwa.brain.llm import Config
from hakoniwa.seal import Sealer

from test_butler import FakeLLM


def b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


def gmail_msg(mid: str, subject: str, body: str, when: datetime, sender="Anthropic <invoice@example.com>", html=False):
    part = {"mimeType": "text/html" if html else "text/plain", "body": {"data": b64(body)}}
    return {"id": mid, "internalDate": str(int(when.timestamp() * 1000)), "snippet": body[:40],
            "payload": {"mimeType": "multipart/alternative", "headers": [{"name": "From", "value": sender}, {"name": "Subject", "value": subject}], "parts": [part]}}


class FakeGoogle:
    def __init__(self, scope=mail.SCOPE, msgs=()):
        self.scope, self.msgs, self.calls = scope, {m["id"]: m for m in msgs}, []

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.calls.append((req.method, req.url.path, dict(req.url.params)))
        if req.url.path == "/token":
            form = parse_qs(req.content.decode())
            if form["grant_type"] == ["authorization_code"]:
                return httpx.Response(200, json={"access_token": "at-1", "refresh_token": "rt-secret-1", "scope": self.scope, "expires_in": 3600})
            return httpx.Response(200, json={"access_token": "at-2", "expires_in": 3600})
        if req.url.path.endswith("/profile"):
            return httpx.Response(200, json={"emailAddress": "me@example.com"})
        if req.url.path.endswith("/messages"):
            return httpx.Response(200, json={"messages": [{"id": i} for i in self.msgs]})
        if "/messages/" in req.url.path:
            return httpx.Response(200, json=self.msgs[req.url.path.rsplit("/", 1)[-1]])
        if req.url.path == "/revoke":
            return httpx.Response(200)
        return httpx.Response(404)


def test_parse_message_prefers_plain_and_scrubs_long_links():
    m = mail.parse_message(gmail_msg("a", "Your receipt", "Claude Max 20x  $200.00 paid on Oct 15, 2026. View: https://pay.example.com/r/" + "x" * 80, datetime(2026, 10, 15, tzinfo=timezone.utc)))
    assert m["sender_domain"] == "mail.anthropic.com" and m["subject"] == "Your receipt" and "[链接]" in m["body"] and "xxxx" not in m["body"]
    h = mail.parse_message(gmail_msg("b", "領収書", "<html><style>p{}</style><p>合計&nbsp;¥3,300</p><br>ありがとう</html>", datetime(2026, 10, 1, tzinfo=timezone.utc), html=True))
    assert h["body"] == "合計 ¥3,300\nありがとう"


@pytest.mark.asyncio(loop_scope="session")
async def test_oauth_only_accepts_readonly_and_state_is_single_use(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    g = FakeGoogle()
    async with pool.acquire() as c, httpx.AsyncClient(transport=httpx.MockTransport(g.handler), base_url="https://oauth2.googleapis.com") as http:
        with pytest.raises(mail.MailError):
            await mail.start(c, sealer, settings, "owner:test")  # 还没填客户端
        with pytest.raises(mail.MailError):
            await mail.save_client(c, sealer, "not-a-client-id", "s", "owner:test")
        await mail.save_client(c, sealer, "123-abc.apps.googleusercontent.com", "gocspx-secret", "owner:test")
        assert (await c.fetchval("SELECT value FROM settings WHERE key='mail.google_client_secret'")).startswith("enc:v1:")
        url = await mail.start(c, sealer, settings, "owner:test")
        q = parse_qs(urlparse(url).query)
        assert q["scope"] == [f"{mail.SCOPE} {mail.SEND_SCOPE} {mail.MODIFY_SCOPE} {mail.CAL_SCOPE}"] and q["redirect_uri"] == [settings.origin + "/api/connect/gmail/callback"] and q["access_type"] == ["offline"]
        email = await mail.finish(c, sealer, settings, http, "code-1", q["state"][0], "owner:test")
        assert email == "me@example.com"
        rt = await c.fetchval("SELECT refresh_token FROM mail_accounts")
        assert rt.startswith("enc:v1:") and "rt-secret" not in rt
        with pytest.raises(mail.MailError, match="过期"):
            await mail.finish(c, sealer, settings, http, "code-1", q["state"][0], "owner:test")  # 同一个 state 不能用两次
        g.scope = mail.SCOPE + " https://mail.google.com/"
        q2 = parse_qs(urlparse(await mail.start(c, sealer, settings, "owner:test")).query)
        with pytest.raises(mail.MailError, match="比要的多"):
            await mail.finish(c, sealer, settings, http, "code-2", q2["state"][0], "owner:test")


@pytest.mark.asyncio(loop_scope="session")
async def test_sync_extract_and_subscriptions(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date(2026, 11, 6)
    t = lambda d: datetime(d.year, d.month, d.day, 9, tzinfo=timezone.utc)  # noqa: E731
    msgs = [gmail_msg("m1", "Your Claude receipt", "Claude Max 20x $200.00 USD, monthly, paid 2026-10-15", t(date(2026, 10, 15))),
            gmail_msg("m2", "さくらのレンタルサーバ 更新", "年額 ¥5,238 2026-03-01 お支払い", t(date(2026, 3, 1)), sender="さくら <info@example.com>"),
            gmail_msg("m3", "Weekly newsletter", "Hello", t(date(2026, 11, 1)), sender="news@example.com"),
            gmail_msg("m4", "Netflix payment", "¥1,490 monthly 2026-07-02", t(date(2026, 7, 2)), sender="info@example.com"),
            gmail_msg("m5", "Promo offer", "Save $20 on your next order", t(date(2026, 11, 2)), sender="promo@example.com")]
    now = datetime.now(timezone.utc)
    msgs.append(gmail_msg("m6", "修士論文提出のお知らせ", "修士論文の提出締切は来週です。期限までに提出してください。", now - timedelta(days=1), sender="大学院事務所 <office@example.ac.jp>"))
    g = FakeGoogle(msgs=msgs)
    # 收全部信：6 封都进模型（W3-1 batch=3，按 received_at 升序分两批：m2(0),m4(1),m1(2) 和 m3(0),m5(1),m6(2)）
    assert "example.com" not in mail.FREE_MAIL
    due = (now + timedelta(days=10)).date().isoformat()
    llm = FakeLLM([
        json.dumps({"items": [
            {"i": 0, "kind": "receipt", "summary": "さくら 年額 ¥5,238 已扣", "action": "", "due": None, "important": True, "charges": [
                {"kind": "subscription", "merchant": "さくらインターネット", "product": "レンタルサーバ", "amount": "5238", "currency": "JPY", "period": "year", "charged_on": "2026-03-01"}]},
            {"i": 1, "kind": "receipt", "summary": "Netflix ¥1,490", "action": "", "important": False, "charges": [
                {"kind": "subscription", "merchant": "Netflix", "product": "", "amount": 1490, "currency": "JPY", "period": "month", "charged_on": "2026-07-02"}]},
            {"i": 2, "kind": "receipt", "summary": "Claude Max 20x $200", "action": "", "important": True, "charges": [
                {"kind": "subscription", "merchant": "Anthropic", "product": "Claude Max 20x", "amount": 200, "currency": "usd", "period": "month", "charged_on": "2026-10-15"}]}]}, ensure_ascii=False),
        json.dumps({"items": [
            {"i": 0, "kind": "newsletter", "summary": "每周资讯", "action": "", "important": False, "charges": []},
            {"i": 1, "kind": "bogus-kind", "summary": "促销", "action": "", "important": "false", "charges": []},
            {"i": 2, "kind": "school", "summary": "事务所：修士论文下周截止", "action": "提交修士论文", "due": due, "important": True, "charges": []}]}, ensure_ascii=False),
    ])
    async with pool.acquire() as c:
        await mail.save_client(c, sealer, "123-abc.apps.googleusercontent.com", "s", "owner:test")
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', $1, $2, 'owner:test')", sealer.seal("rt"), mail.SCOPE)
    async with httpx.AsyncClient(transport=httpx.MockTransport(g.handler)) as http:
        out = await mail.sync(pool, sealer, http)
    assert out == {"me@example.com": 6}
    qs = [p.get("q", "") for _, _, p in g.calls]
    assert any(q.startswith("newer_than:400d") for q in qs) and any(q.startswith("newer_than:90d") and "-in:spam" in q for q in qs)  # 收据 400 天 + 全部信 90 天
    cfg = Config("openai", "https://gw.test/v1", "sk", "m", "", True)
    got = await mail.extract(pool, sealer, cfg, transport=httpx.MockTransport(llm.handler))
    assert got == {"done": 6, "skip": 0, "failed": 0, "charges": 3, "info": 6, "todo": 1, "voided": 0, "resolved": 0}
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM mail_messages WHERE body <> ''") == 0  # 正文抽完就清
        assert (await c.fetchval("SELECT subject FROM mail_messages WHERE id='m1'")).startswith("enc:v1:")
        assert (await c.fetchval("SELECT summary FROM mail_info WHERE message_id='m6'")).startswith("enc:v1:")
        kinds = {r["message_id"]: (r["kind"], r["important"]) for r in await c.fetch("SELECT message_id, kind, important FROM mail_info")}
        assert kinds["m5"] == ("other", False) and kinds["m3"] == ("newsletter", False)   # 不认识的种类记 other，"false" 字符串不算要紧
        t = await mail.info_today(c, sealer, now.date())
        assert [x["id"] for x in t["todo"]] == ["m6"] and t["todo"][0]["action"] == "提交修士论文" and t["todo"][0]["due"] == due
        assert "大学院事務所" in t["todo"][0]["from"]
        assert await mail.info_done(c, "m6") and (await mail.info_today(c, sealer, now.date()))["todo"] == []   # 点了「处理了」就离开首页
        # 同一家、同样金额和周期，只是模型写的套餐名不一样：并成一个订阅
        for d, prod in ((date(2026, 9, 3), "Google One 30 GB"), (date(2026, 10, 3), "Google 30 GB (Monthly)")):
            await c.execute("INSERT INTO charges(account, merchant, product, kind, amount, currency, period, charged_on) VALUES ('me@example.com', 'Google', $1, 'subscription', 9.9, 'TRY', 'month', $2)", prod, d)
        s = await mail.subscriptions(c, today)
    by = {x["merchant"]: x for x in s["subscriptions"]}
    assert by["Google"]["charges"] == 2 and by["Google"]["next_renewal"] == "2026-11-03" and sum(1 for x in s["subscriptions"] if x["merchant"] == "Google") == 1
    assert by["Anthropic"]["next_renewal"] == "2026-11-15" and by["Anthropic"]["estimated"] and by["Anthropic"]["days_left"] == 9 and by["Anthropic"]["currency"] == "USD"
    assert by["さくらインターネット"]["next_renewal"] == "2027-03-01" and by["さくらインターネット"]["monthly"] == 436.5
    assert by["Netflix"]["lapsed"] is True  # 8 月该续费没再扣：可能已取消
    assert s["monthly_total"] == {"USD": 200.0, "JPY": 436.5, "TRY": 9.9}
    g2 = FakeGoogle(msgs=msgs)
    async with httpx.AsyncClient(transport=httpx.MockTransport(g2.handler)) as http:
        assert (await mail.sync(pool, sealer, http)) == {"me@example.com": 0}  # 看过的不再收
    assert any(p.get("q", "").startswith("after:") for _, _, p in g2.calls)


@pytest.mark.asyncio(loop_scope="session")
async def test_gmail_connect_endpoints_are_owner_only(pool, clean, settings, monkeypatch):
    from starlette.testclient import TestClient
    from hakoniwa import nenrin, server
    from hakoniwa.auth import create_key
    from fakes import FakeNenrin
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as c:
        aris = await create_key(c, "aris", ["read", "write", "sealed"])
    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        assert tc.get("/api/mail", headers={"Authorization": f"Bearer {aris}"}).status_code == 403
        assert tc.post("/api/mail/config", json={"client_id": "123-abc.apps.googleusercontent.com", "client_secret": "s"}, headers=h).status_code == 200
        r = tc.get("/api/connect/gmail/start", follow_redirects=False)
        assert r.status_code == 302 and r.headers["location"].startswith(mail.AUTH_URL) and "gmail.readonly" in r.headers["location"]
        r = tc.get("/api/connect/gmail/callback?code=x&state=forged", follow_redirects=False)
        assert r.status_code == 302 and "mail_error=" in r.headers["location"]  # 不是「人生」发起的 state：不收
        assert tc.get("/api/subscriptions").json()["subscriptions"] == []


@pytest.mark.asyncio(loop_scope="session")
async def test_sync_backs_off_on_rate_limit_and_keeps_cursor_until_all_fetched(pool, clean, settings, monkeypatch):
    """2026-11-07 第一次连真 Gmail：一分钟连取近 400 封被限流（403 rateLimitExceeded），被拒的那些因为同步进度已经往前挪了、再也补不回来。
    现在：被限流先等再试；还是没取到就不挪进度，下一轮补上。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    waits = []

    async def fake_sleep(s):
        waits.append(s)
    monkeypatch.setattr(mail, "_sleep", fake_sleep)
    t = datetime(2026, 10, 1, 9, tzinfo=timezone.utc)
    msgs = [gmail_msg(f"r{i}", "Your receipt", f"Total $1{i}.00 paid", t) for i in range(4)]
    g = FakeGoogle(msgs=msgs)
    limited = {"r1": 1, "r2": 99}   # r1 被限流一次后放行；r2 一直被限流

    def handler(req):
        mid = req.url.path.rsplit("/", 1)[-1]
        if limited.get(mid, 0) > 0:
            limited[mid] -= 1
            return httpx.Response(403, json={"error": {"code": 403, "status": "PERMISSION_DENIED", "errors": [{"reason": "rateLimitExceeded"}]}})
        return g.handler(req)
    async with pool.acquire() as c:
        await mail.save_client(c, sealer, "123-abc.apps.googleusercontent.com", "s", "owner:test")
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', $1, $2, 'owner:test')", sealer.seal("rt"), mail.SCOPE)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        assert (await mail.sync(pool, sealer, http)) == {"me@example.com": 2}   # r0、r1 取到；r2 一直限流，这一轮停下，r3 留到下次
        async with pool.acquire() as c:
            a = await c.fetchrow("SELECT last_sync, last_error FROM mail_accounts")
            assert a["last_sync"] is None and "2 封没取到" in a["last_error"]   # 进度没挪
        assert 2 in waits and max(waits) <= mail.MAX_WAIT                      # 被限流先等了再试
        limited["r2"] = 0
        assert (await mail.sync(pool, sealer, http)) == {"me@example.com": 2}   # 下一轮同样的范围再找，补上 r2、r3
    async with pool.acquire() as c:
        a = await c.fetchrow("SELECT last_sync, last_error FROM mail_accounts")
        assert a["last_sync"] is not None and a["last_error"] == ""
        assert await c.fetchval("SELECT count(*) FROM mail_messages") == 4


@pytest.mark.asyncio(loop_scope="session")
async def test_sync_skips_deleted_message_instead_of_stalling(pool, clean, settings, monkeypatch):
    """2026-11-16 线上：user.example.com 的 history 里有一封后来被删的信，取它 Gmail 一直回 404。
    原来当成「没取到」，进度和 historyId 都不挪，11 个多小时每轮都写「还有 1 封没取到」，邮箱页一直显示上次收信 11 小时前。
    现在：404 是信没了，跳过它，其余照常收，进度往前挪。"""
    sealer = Sealer(settings.seal_key.get_secret_value())

    async def fake_sleep(s):
        return None
    monkeypatch.setattr(mail, "_sleep", fake_sleep)
    t = datetime(2026, 10, 1, 9, tzinfo=timezone.utc)
    msgs = [gmail_msg(f"d{i}", "Your receipt", f"Total $2{i}.00 paid", t) for i in range(3)]
    g = FakeGoogle(msgs=msgs)

    def handler(req):
        if req.url.path.rsplit("/", 1)[-1] == "d1":
            return httpx.Response(404, json={"error": {"code": 404, "message": "Requested entity was not found."}})
        return g.handler(req)
    async with pool.acquire() as c:
        await mail.save_client(c, sealer, "123-abc.apps.googleusercontent.com", "s", "owner:test")
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', $1, $2, 'owner:test')", sealer.seal("rt"), mail.SCOPE)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        assert (await mail.sync(pool, sealer, http)) == {"me@example.com": 2}
    async with pool.acquire() as c:
        a = await c.fetchrow("SELECT last_sync, last_error FROM mail_accounts")
        assert a["last_sync"] is not None and a["last_error"] == ""   # 进度挪了，不再挂着「没取到」
        assert await c.fetchval("SELECT count(*) FROM mail_messages") == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_home_todo_groups_same_sender_and_hides_old(pool, clean, settings):
    """2026-11-07 收全部信后首页冒出 48 条邮件待办（多是 Google 安全提醒）：同一发件方的同类信并成一组、一次标完；没截止的只看最近 7 天。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime.now(timezone.utc)
    rows = [("a1", "accounts.google.com", "security", now - timedelta(days=1), None), ("a2", "accounts.google.com", "security", now - timedelta(days=2), None),
            ("a3", "accounts.google.com", "security", now - timedelta(days=20), None),       # 太旧，没截止：不上首页
            ("b1", "ebay.com", "deadline", now - timedelta(days=30), (now + timedelta(days=5)).date()),   # 旧信但截止快到了：上
            ("n1", "google.com", "notice", now - timedelta(hours=5), (now + timedelta(days=1)).date())]   # 明天截止但不要紧：排在要紧的后面
    async with pool.acquire() as c:
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', $1, $2, 'owner:test')", sealer.seal("rt"), mail.SCOPE)
        for mid, dom, kind, when, due in rows:
            await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, status) VALUES ($1, 'me@example.com', $2, $3, 'done')", mid, when, dom)
            await c.execute("""INSERT INTO mail_info(message_id, account, received_at, sender_domain, kind, summary, action, needs_action, due, important)
                               VALUES ($1, 'me@example.com', $2, $3, $4, $5, $6, true, $7, $8)""", mid, when, dom, kind, sealer.seal(f"{mid} 摘要"), sealer.seal(f"{mid} 要做"), due,
                            mid != "n1")
        t = await mail.info_today(c, sealer, now.date())
        # 要紧的在前，同样要紧的有截止的在前；不要紧的哪怕明天截止也排在后面（2026-11-07：Gmail 快停、eBay 账号被限制被杂事淹没）
        assert [(g["domain"], g["count"]) for g in t["todo"]] == [("ebay.com", 1), ("accounts.google.com", 2), ("google.com", 1)]
        g = t["todo"][1]
        assert g["id"] == "a1" and g["ids"] == ["a1", "a2"] and t["todo_total"] == 4 and t["todo_more"] == 0
        # 管家从这组信生成的提醒：组里都处理了就跟着关（2026-11-07 eBay 的信点了处理，提醒还挂在「要你定」）
        await c.execute("INSERT INTO butler_items(key, mode, kind, title, why, action, undo, status) VALUES ($1, 'suggested', '提醒', 't', 'w', $2, $2, 'open')",
                        mail.todo_key("accounts.google.com", "security"), sealer.seal("{}"))
        assert await mail.info_done(c, ["a1"]) == 1
        assert await c.fetchval("SELECT status FROM butler_items") == "open"      # 组里还剩 a2 没处理
        assert await mail.info_done(c, g["ids"]) == 1
        assert await c.fetchval("SELECT status FROM butler_items") == "accepted"
        assert [x["domain"] for x in (await mail.info_today(c, sealer, now.date()))["todo"]] == ["ebay.com", "google.com"]


@pytest.mark.asyncio(loop_scope="session")
async def test_concurrent_extract_inserts_each_charge_once(pool, clean, settings):
    """2026-11-07 刚连上那次、点「立即同步」、手动补收和定时收信同时在抽：两边拿到同一批没抽过的信，各抽一遍，
    39 封信的扣费和流水都进了两遍（多算一百多万日元）。现在写库前锁住这批信再看一眼，别人抽完的就跳过；整轮收信也只许一轮在跑。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', $1, $2, 'owner:test')", sealer.seal("rt"), mail.SCOPE)
        for i in range(3):
            await c.execute("""INSERT INTO mail_messages(id, account, received_at, sender_domain, sender, subject, body, status)
                               VALUES ($1, 'me@example.com', $2, 'apple.com', $3, $4, $5, 'new')""",
                            f"c{i}", now - timedelta(hours=3 - i), sealer.seal("Apple <user@example.com>"), sealer.seal("ご注文の確認"), sealer.seal(f"合計 ¥{1000 * (i + 1)}"))
    reply = json.dumps({"items": [{"i": i, "kind": "receipt", "summary": f"Apple ¥{1000 * (i + 1)}", "action": "", "important": False, "charges": [
        {"kind": "one_time", "merchant": "Apple", "product": "", "amount": 1000 * (i + 1), "currency": "JPY", "charged_on": now.date().isoformat()}]} for i in range(3)]})
    asked, both = [], asyncio.Event()

    async def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "m"}]})
        asked.append(1)
        if len(asked) >= 2:
            both.set()
        await asyncio.wait_for(both.wait(), 5)   # 两轮都拿到同一批信、都问完模型，才一起往库里写
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": reply}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 100, "completion_tokens": 20}})

    cfg = Config("openai", "https://gw.test/v1", "sk", "m", "", True)
    a, b = await asyncio.gather(*(mail.extract(pool, sealer, cfg, transport=httpx.MockTransport(handler)) for _ in range(2)))
    assert len(asked) == 2 and a["done"] + b["done"] == 3 and a["skip"] + b["skip"] == 3 and a["charges"] + b["charges"] == 3
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM charges") == 3
        assert await c.fetchval("SELECT count(*) FROM transactions WHERE source='mail'") == 3
        assert await c.fetchval("SELECT count(*) FROM mail_info") == 3
        # 已经有一轮在收（别的进程拿着锁）：这一轮直接返回，不去碰 Gmail 和模型
        assert await c.fetchval("SELECT pg_try_advisory_lock($1)", mail.MAIL_LOCK)
        try:
            assert await mail.sync_and_extract(pool, sealer, brain=None) == {"busy": True}
        finally:
            await c.execute("SELECT pg_advisory_unlock($1)", mail.MAIL_LOCK)


@pytest.mark.asyncio(loop_scope="session")
async def test_cancelled_order_voids_the_charge_and_same_order_counts_once(pool, clean, settings):
    """2026-11-07 Apple Watch 下单 145,800 日元，当天取消（信里说不会扣款），系统没认出来：扣费、流水和「大额扣费」提醒都还挂着。
    现在取消信按订单号（老数据没订单号就按同店同金额）找回原来那笔撤掉；同一个订单的第二封信不再记一笔；退款信没写金额就按订单补上。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime.now(timezone.utc)
    today = now.date().isoformat()

    async def add(mid: str, hours_ago: float) -> None:
        async with pool.acquire() as c:
            await c.execute("""INSERT INTO mail_messages(id, account, received_at, sender_domain, sender, subject, body, status)
                               VALUES ($1, 'me@example.com', $2, 'apple.com', $3, $4, $5, 'new')""",
                            mid, now - timedelta(hours=hours_ago), sealer.seal("Apple Store <user@example.com>"), sealer.seal(mid), sealer.seal(f"{mid} 正文"))

    def reply(*charges):
        return json.dumps({"items": [{"i": i, "kind": "order", "summary": "Apple 订单", "action": "", "important": False, "charges": [ch]} for i, ch in enumerate(charges)]})

    watch = {"merchant": "Apple", "product": "Apple Watch Ultra 4", "amount": 145800, "currency": "JPY", "charged_on": today}
    ipad = {"merchant": "Apple", "product": "iPad", "amount": 59800, "currency": "JPY", "charged_on": today}
    llm = FakeLLM([reply({**watch, "kind": "one_time", "order": "W1550315397"}, {**watch, "kind": "one_time", "order": "W 1550315397"},
                         {**ipad, "kind": "one_time", "order": "W2"}),
                   reply({**watch, "kind": "cancel", "order": "W1550315397"}, {**ipad, "kind": "refund", "amount": None, "order": "W2"})])
    cfg = Config("openai", "https://gw.test/v1", "sk", "m", "", True)
    async with pool.acquire() as c:
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', $1, $2, 'owner:test')", sealer.seal("rt"), mail.SCOPE)
    for mid, h in (("order", 5), ("paid", 4), ("ipad", 3)):   # 受理、付款完成（同一订单）、另一单
        await add(mid, h)
    got = await mail.extract(pool, sealer, cfg, transport=httpx.MockTransport(llm.handler))
    assert got["charges"] == 2                                                  # 同一个订单的两封信只记一笔
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM transactions WHERE source='mail'") == 2
        big = await c.fetchval("SELECT count(*) FROM butler_items WHERE key LIKE 'charge-big:%' AND status='open'")
        assert big == 2                                                         # 两笔都过了大额提醒线
    for mid, h in (("cancel", 2), ("refund", 1)):
        await add(mid, h)
    got = await mail.extract(pool, sealer, cfg, transport=httpx.MockTransport(llm.handler))
    assert got["voided"] == 1
    async with pool.acquire() as c:
        w = await c.fetchrow("SELECT * FROM charges WHERE message_id='order'")
        assert w["voided_by"] == "cancel" and w["order_ref"] == "W1550315397"   # 撤掉，不删
        assert await c.fetchval("SELECT count(*) FROM transactions WHERE source='mail' AND ext_id=$1", f"charge:{w['id']}") == 0
        assert await c.fetchval("SELECT status FROM butler_items WHERE key=$1", f"charge-big:{w['id']}") == "accepted"
        r = await c.fetchrow("SELECT * FROM charges WHERE message_id='refund'")
        assert r["kind"] == "refund" and r["amount"] == 59800 and "对上原来那笔" in r["note"]   # 退款信没写金额，按订单补上
        ip = await c.fetchval("SELECT id FROM charges WHERE message_id='ipad'")
        assert await c.fetchval("SELECT status FROM butler_items WHERE key=$1", f"charge-big:{ip}") == "accepted"   # 全额退了，提醒也关
        s = await mail.subscriptions(c, now.date())
        assert all(x["product"] != "Apple Watch Ultra 4" for x in s["recent"])


@pytest.mark.asyncio(loop_scope="session")
async def test_model_links_new_mail_to_earlier_todo_and_charge(pool, clean, settings):
    """模型读每封信时看得到同一发件方之前还开着的待办和扣费：它说这封信把哪件旧事办完了（Payoneer 先要补资料、后来通知审核通过），
    或在取消哪笔旧扣费（取消信没写订单号也没写金额），就照它说的关待办、撤扣费。编号只认附在这封信后面的。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', $1, $2, 'owner:test')", sealer.seal("rt"), mail.SCOPE)
        await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, status) VALUES ('ask', 'me@example.com', $1, 'alerts.payoneer.com', 'done')", now - timedelta(days=2))
        await c.execute("""INSERT INTO mail_info(message_id, account, received_at, sender_domain, kind, summary, action, needs_action, important)
                           VALUES ('ask', 'me@example.com', $1, 'alerts.payoneer.com', 'account', $2, $3, true, true)""",
                        now - timedelta(days=2), sealer.seal("Payoneer 要补充身份资料"), sealer.seal("登录 Payoneer 补充身份资料"))
        await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, status) VALUES ('buy', 'me@example.com', $1, 'orders.apple.com', 'done')", now - timedelta(days=1))
        cid = await c.fetchval("""INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, charged_on)
                                  VALUES ('buy', 'me@example.com', 'Apple', 'Apple Watch', 'one_time', 145800, 'JPY', $1) RETURNING id""", (now - timedelta(days=1)).date())
        await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, status) VALUES ('yt0', 'me@example.com', $1, 'youtube.com', 'done')", now - timedelta(days=30))
        yid = await c.fetchval("""INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on)
                                  VALUES ('yt0', 'me@example.com', 'YouTube', 'Premium', 'subscription', 780, 'JPY', 'month', $1) RETURNING id""", (now - timedelta(days=30)).date())
        for mid, dom in (("ok", "payoneer.com"), ("cancel", "email.apple.com"), ("other", "example.com"), ("ship", "shipping.apple.com"), ("yt", "youtube.com")):
            await c.execute("""INSERT INTO mail_messages(id, account, received_at, sender_domain, sender, subject, body, status)
                               VALUES ($1, 'me@example.com', $2, $3, $4, $5, $6, 'new')""", mid, now - timedelta(hours=1), dom, sealer.seal(dom), sealer.seal(mid), sealer.seal(f"{mid} 正文"))
    llm = FakeLLM([json.dumps({"items": [
        {"i": 0, "kind": "account", "summary": "Payoneer 审核通过", "action": "", "important": False, "resolves": ["T1"], "charges": []},
        {"i": 1, "kind": "order", "summary": "Apple 订单已取消", "action": "", "important": False, "resolves": [],
         "charges": [{"kind": "cancel", "merchant": "Apple", "product": "", "amount": None, "currency": "JPY", "order": "", "of": "C1"}]},
        {"i": 2, "kind": "notice", "summary": "别家来信", "action": "", "important": False, "resolves": ["T1"], "charges": []},
        {"i": 3, "kind": "shipping", "summary": "Apple 已发货", "action": "", "important": False, "resolves": [],   # 同一笔的另一封信：不再记一笔
         "charges": [{"kind": "one_time", "merchant": "Apple", "product": "Apple Watch", "amount": 145800, "currency": "JPY", "order": "", "of": "C1"}]},
        {"i": 4, "kind": "account", "summary": "YouTube 学生会员到期取消", "action": "", "important": False, "resolves": [],   # 订阅退订不撤以前的扣费
         "charges": [{"kind": "cancel", "merchant": "YouTube", "product": "Premium", "amount": 780, "currency": "JPY", "order": "", "of": "C1"}]}]}, ensure_ascii=False)])
    cfg = Config("openai", "https://gw.test/v1", "sk", "m", "", True)
    got = await mail.extract(pool, sealer, cfg, transport=httpx.MockTransport(llm.handler))
    prompt = llm.requests[0]["messages"][-1]["content"]
    assert "[T1]" in prompt and "登录 Payoneer 补充身份资料" in prompt and "[C1]" in prompt and "Apple Watch 145800 JPY" in prompt   # 旧事附在信后
    assert got["resolved"] == 1 and got["voided"] == 1 and got["charges"] == 0
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT done_at IS NOT NULL FROM mail_info WHERE message_id='ask'")
        assert await c.fetchval("SELECT voided_by FROM charges WHERE id=$1", cid) == "cancel"
        assert await c.fetchval("SELECT voided_by FROM charges WHERE id=$1", yid) == ""        # 订阅到期取消：以前那笔照算
        assert await c.fetchval("SELECT count(*) FROM charges WHERE message_id IN ('ship', 'yt')") == 0
    assert mail.base_domain("mail.example.co.jp") == "example.co.jp" and mail.base_domain("orders.apple.com") == "apple.com"


@pytest.mark.asyncio(loop_scope="session")
async def test_refetch_brings_back_skipped_mail_for_reextract(pool, clean, settings):
    """旧版只抽扣费时，没扣费的信标成跳过、正文清掉了（Apple 取消信就是这样漏的）：从 Gmail 重新取正文、改回 new 重抽；已经抽出扣费的不动。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    when = datetime.now(timezone.utc) - timedelta(hours=3)
    g = FakeGoogle(msgs=[gmail_msg("s1", "注文番号W1の商品がキャンセルされました。", "これらの商品に対する請求は行われません。145,800円", when, sender="Apple <user@example.com>")])
    async with pool.acquire() as c:
        await mail.save_client(c, sealer, "123-abc.apps.googleusercontent.com", "s", "owner:test")
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', $1, $2, 'owner:test')", sealer.seal("rt"), mail.SCOPE)
        for mid, st in (("s1", "skip"), ("s2", "done")):
            await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, status, extracted_at) VALUES ($1, 'me@example.com', $2, 'apple.com', $3, now())", mid, when, st)
        await c.execute("INSERT INTO charges(message_id, account, merchant, kind, amount, currency, charged_on) VALUES ('s2', 'me@example.com', 'Apple', 'one_time', 1, 'JPY', $1)", when.date())
    async with httpx.AsyncClient(transport=httpx.MockTransport(g.handler)) as http:
        out = await mail.refetch(pool, sealer, http, ["s1", "s2"])
    assert out == {"refetched": 1, "kept": 1, "failed": 0}
    async with pool.acquire() as c:
        r = await c.fetchrow("SELECT status, body, extracted_at FROM mail_messages WHERE id='s1'")
        assert r["status"] == "new" and r["extracted_at"] is None and "請求は行われません" in sealer.open(r["body"])
        assert await c.fetchval("SELECT status FROM mail_messages WHERE id='s2'") == "done"


@pytest.mark.asyncio(loop_scope="session")
async def test_a_batch_with_broken_json_is_retried_one_mail_at_a_time(pool, clean, settings):
    """一批 8 封里模型偶尔把 JSON 写坏，整批都算失败，3 次后永远不再抽（2026-11-15：8 封收据就这样卡死）。
    现在当场拆开逐封重抽，只有单封也坏的才记一次失败。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    t = lambda d: datetime(2026, 11, d, 9, tzinfo=timezone.utc)  # noqa: E731
    g = FakeGoogle(msgs=[gmail_msg("b1", "Apple からの領収書です", "¥1,500", t(1)),
                         gmail_msg("b2", "返金リクエストの結果", "返金 ¥300", t(2)),
                         gmail_msg("b3", "Google One", "¥250 monthly", t(3))])
    one = lambda summary: json.dumps({"items": [{"i": 0, "kind": "receipt", "summary": summary, "action": "", "important": False, "charges": []}]}, ensure_ascii=False)  # noqa: E731
    llm = FakeLLM(['{"items": [{"i": 0, "summary": "坏', one("Apple 领收书"), '{"items": [ 坏', one("Google One")])
    async with pool.acquire() as c:
        await mail.save_client(c, sealer, "123-abc.apps.googleusercontent.com", "s", "owner:test")
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', $1, $2, 'owner:test')", sealer.seal("rt"), mail.SCOPE)
    async with httpx.AsyncClient(transport=httpx.MockTransport(g.handler)) as http:
        await mail.sync(pool, sealer, http)
    cfg = Config("openai", "https://gw.test/v1", "sk", "m", "", True)
    got = await mail.extract(pool, sealer, cfg, transport=httpx.MockTransport(llm.handler))
    assert (got["done"], got["failed"]) == (2, 1), got
    async with pool.acquire() as c:
        st = {r["id"]: (r["status"], r["attempts"]) for r in await c.fetch("SELECT id, status, attempts FROM mail_messages")}
        assert st["b1"][0] == "done" and st["b3"][0] == "done" and st["b2"] == ("failed", 1)
        assert sealer.open(await c.fetchval("SELECT summary FROM mail_info WHERE message_id='b3'")) == "Google One"


@pytest.mark.asyncio(loop_scope="session")
async def test_gmail_history_delta_syncs_read_archive_and_trash_bidirectionally(pool, clean, settings):
    """M1：Gmail 增量同步不再只听 messageAdded；远端标已读、归档、删进废纸篓都会双向同步到本地 mail_messages。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime.now(timezone.utc)
    m_new = gmail_msg("m-new-1", "新通知", "请确认明天会议时间", now, sender="老师 <prof@example.com>")
    m_new["labelIds"] = ["INBOX", "UNREAD"]
    m_new["payload"]["headers"].extend([
        {"name": "List-Unsubscribe", "value": "<https://lists.example.com/unsub?id=1>"},
        {"name": "List-Unsubscribe-Post", "value": "List-Unsubscribe=One-Click"},
    ])
    history_calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/token":
            return httpx.Response(200, json={"access_token": "at-1", "expires_in": 3600})
        if req.url.path.endswith("/history"):
            history_calls.append(req.url.params.get_list("historyTypes"))
            return httpx.Response(200, json={
                "historyId": "200",
                "history": [
                    {"messagesAdded": [{"message": {"id": "m-new-1", "labelIds": ["INBOX", "UNREAD"]}}]},
                    {"labelsRemoved": [
                        {"message": {"id": "m-old-read", "labelIds": ["INBOX"]}, "labelIds": ["UNREAD"]},
                        {"message": {"id": "m-old-arch", "labelIds": []}, "labelIds": ["INBOX"]},
                    ]},
                    {"labelsAdded": [
                        {"message": {"id": "m-old-trash", "labelIds": ["TRASH"]}, "labelIds": ["TRASH"]},
                    ]},
                ],
            })
        if req.url.path.endswith("/messages/m-new-1"):
            return httpx.Response(200, json=m_new)
        return httpx.Response(404)

    async with pool.acquire() as c:
        await mail.save_client(c, sealer, "123-abc.apps.googleusercontent.com", "s", "owner:test")
        await c.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, history_id) VALUES ('me@example.com', $1, $2, 'owner:test', '100')",
            sealer.seal("rt"), mail.SCOPE,
        )
        for mid in ("m-old-read", "m-old-arch", "m-old-trash"):
            await c.execute(
                "INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, status, unread, box) VALUES ($1, 'me@example.com', $2, 'example.com', $3, 'done', true, 'inbox')",
                mid, now - timedelta(hours=2), sealer.seal(mid),
            )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        out = await mail.sync(pool, sealer, http)
    assert out == {"me@example.com": 1}
    assert set(history_calls[0]) == {"messageAdded", "messageDeleted", "labelAdded", "labelRemoved"}
    async with pool.acquire() as c:
        rows = {r["id"]: (r["unread"], r["box"], r["list_unsubscribe"], r["list_unsubscribe_post"])
                for r in await c.fetch("SELECT id, unread, box, list_unsubscribe, list_unsubscribe_post FROM mail_messages")}
    assert rows["m-new-1"] == (True, "inbox", "https://lists.example.com/unsub?id=1", True)
    assert rows["m-old-read"][:2] == (False, "inbox")
    assert rows["m-old-arch"][:2] == (True, "archived")
    assert rows["m-old-trash"][:2] == (True, "trash")


@pytest.mark.asyncio(loop_scope="session")
async def test_l0_muted_noise_skips_llm_while_flea_and_money_still_extract(pool, clean, settings):
    """M1：L0 前置拦截把已静音无金额噪音（含 CI 失败信）零 Token 直接结单；煤炉账单和含金额收据照常进模型。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', $1, $2, 'owner:test')",
            sealer.seal("rt"), mail.SCOPE,
        )
        await c.execute(
            "INSERT INTO attention_rules(rule_key, kind, scope, sender_domain, note) VALUES ('test:mute-promo', 'mute', 'mail', 'promo.noise', '静音推广')",
        )
        # 1) CI 噪音：应 L0 直接跳过 LLM
        await c.execute(
            """INSERT INTO mail_messages(id, account, received_at, sender_domain, sender, subject, body, status)
               VALUES ('l0-ci', 'me@example.com', $1, 'github.com', $2, $3, $4, 'new')""",
            now - timedelta(minutes=10), sealer.seal("GitHub <user@example.com>"),
            sealer.seal("[repo] Run failed: tests"), sealer.seal("Some jobs were not successful."),
        )
        # 2) 用户静音域且无金额：应 L0 直接跳过 LLM
        await c.execute(
            """INSERT INTO mail_messages(id, account, received_at, sender_domain, sender, subject, body, status)
               VALUES ('l0-promo', 'me@example.com', $1, 'promo.noise', $2, $3, $4, 'new')""",
            now - timedelta(minutes=8), sealer.seal("Promo <news@example.com>"),
            sealer.seal("本周精选文章"), sealer.seal("随便看看"),
        )
        # 3) 煤炉含金额：虽然不提醒，但必须送模型记账
        await c.execute(
            """INSERT INTO mail_messages(id, account, received_at, sender_domain, sender, subject, body, status)
               VALUES ('l0-mercari', 'me@example.com', $1, 'mercari.jp', $2, $3, $4, 'new')""",
            now - timedelta(minutes=5), sealer.seal("メルカリ <user@example.com>"),
            sealer.seal("【メルカリ】ご購入ありがとうございます"), sealer.seal("合計 ¥2,800 お支払い完了"),
        )
    llm = FakeLLM([json.dumps({"items": [
        {"i": 0, "kind": "receipt", "summary": "メルカリ 购入 ¥2,800", "action": "", "important": False, "charges": [
            {"kind": "one_time", "merchant": "メルカリ", "product": "中古グッズ", "amount": 2800, "currency": "JPY", "charged_on": now.date().isoformat()}]},
    ]}, ensure_ascii=False)])
    cfg = Config("openai", "https://gw.test/v1", "sk", "m", "", True)
    got = await mail.extract(pool, sealer, cfg, transport=httpx.MockTransport(llm.handler))
    assert len(llm.requests) == 1
    assert "l0-ci" not in llm.requests[0]["messages"][-1]["content"]
    assert "本周精选文章" not in llm.requests[0]["messages"][-1]["content"]
    assert "¥2,800" in llm.requests[0]["messages"][-1]["content"]
    assert got["done"] == 3 and got["charges"] == 1
    async with pool.acquire() as c:
        st = {r["id"]: r["status"] for r in await c.fetch("SELECT id, status FROM mail_messages")}
        assert st == {"l0-ci": "done", "l0-promo": "done", "l0-mercari": "done"}
        assert await c.fetchval("SELECT count(*) FROM shield_events WHERE dedupe_key IN ('mail:l0-ci', 'mail:l0-promo')") == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_reextract_does_not_reopen_done_mail(pool, clean, settings, monkeypatch):
    """已点「处理了」的邮件若后续被重抽，不得重新变成 needs_action=true、不得再进 info_today，也不得再次 ingest_mail_signal。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime.now(timezone.utc)
    due_str = (now + timedelta(days=7)).date().isoformat()
    msg_id = "1a230d878960a472"
    signals: list[str] = []

    async def spy_ingest(*args, **kwargs):
        signals.append(str(kwargs.get("message_id") or ""))
        return {"ok": True}

    from hakoniwa import event_coalescer
    monkeypatch.setattr(event_coalescer, "ingest_mail_signal", spy_ingest)

    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', $1, $2, 'owner:test')",
            sealer.seal("rt"), mail.SCOPE,
        )
        await c.execute(
            """INSERT INTO mail_messages(id, account, received_at, sender_domain, sender, subject, body, status)
               VALUES ($1, 'me@example.com', $2, 'mail.kylon.io', $3, $4, $5, 'new')""",
            msg_id,
            now - timedelta(hours=2),
            sealer.seal("Faye Liu <invite@example.com>"),
            sealer.seal("吕刻昂工作区邀请"),
            sealer.seal("请于 7 天内接受 Kylon 团队邀请"),
        )

    extract_payload = json.dumps({
        "items": [{
            "i": 0,
            "kind": "account",
            "summary": "Faye Liu 邀请你加入 Kylon / 吕刻昂工作区",
            "action": "接受 Kylon 邀请",
            "due": due_str,
            "important": True,
        }],
    }, ensure_ascii=False)
    cfg = Config("openai", "https://gw.test/v1", "sk", "m", "", True)

    llm1 = FakeLLM([extract_payload])
    got1 = await mail.extract(pool, sealer, cfg, transport=httpx.MockTransport(llm1.handler))
    assert got1["done"] == 1 and got1["todo"] == 1
    assert signals == [msg_id]

    async with pool.acquire() as c:
        before_done = await mail.info_today(c, sealer, now.date())
        assert any(msg_id in g["ids"] for g in before_done["todo"])
        assert await mail.info_done(c, [msg_id]) == 1
        after_done = await mail.info_today(c, sealer, now.date())
        assert not any(msg_id in g["ids"] for g in after_done["todo"])

        # 模拟消息被重抽（例如 status 回到 new）
        await c.execute(
            "UPDATE mail_messages SET status='new', body=$2, extracted_at=NULL WHERE id=$1",
            msg_id,
            sealer.seal("请于 7 天内接受 Kylon 团队邀请"),
        )

    llm2 = FakeLLM([extract_payload])
    got2 = await mail.extract(pool, sealer, cfg, transport=httpx.MockTransport(llm2.handler))
    assert got2["done"] == 1 and got2["todo"] == 0
    assert signals == [msg_id]

    async with pool.acquire() as c:
        row = await c.fetchrow("SELECT needs_action, done_at FROM mail_info WHERE message_id=$1", msg_id)
        assert row is not None
        assert row["done_at"] is not None
        assert row["needs_action"] is False
        after_reextract = await mail.info_today(c, sealer, now.date())
        assert not any(msg_id in g["ids"] for g in after_reextract["todo"])


def test_part_text_and_imap_content_japanese_and_mismatched_charsets():
    import base64
    from email.message import EmailMessage

    jp = "LIU demo_user 様\nお問い合わせ番号：02004048\n■E-Mailアドレス：user@example.com"

    # 1) Gmail API 常见场景：body.data 已转码为 UTF-8，但 Content-Type 头仍写 ISO-2022-JP（曾把正文全解成 U+FFFD）
    b64_utf8 = base64.urlsafe_b64encode(jp.encode("utf-8")).decode("ascii")
    gmail_part_mismatched = {
        "mimeType": "text/plain",
        "headers": [{"name": "Content-Type", "value": 'text/plain; charset="ISO-2022-JP"'}],
        "body": {"data": b64_utf8},
    }
    decoded_gmail = mail.part_text(gmail_part_mismatched)
    assert decoded_gmail == jp
    assert "\ufffd" not in decoded_gmail

    # 2) 真正的原始 ISO-2022-JP 字节（含 ESC $ B）依然正确解码
    b64_iso = base64.urlsafe_b64encode(jp.encode("iso-2022-jp")).decode("ascii")
    gmail_part_iso = {
        "mimeType": "text/plain",
        "headers": [{"name": "Content-Type", "value": "text/plain; charset=iso-2022-jp"}],
        "body": {"data": b64_iso},
    }
    assert mail.part_text(gmail_part_iso) == jp

    # 3) 真正的 Shift_JIS / CP932（含 Windows 扩展字符 ① ㈱）与 GBK 字节
    cp932_txt = "①㈱テスト支払金額￥12,800"
    b64_sjis = base64.urlsafe_b64encode(cp932_txt.encode("cp932")).decode("ascii")
    gmail_part_sjis = {
        "mimeType": "text/plain",
        "headers": [{"name": "Content-Type", "value": "text/plain; charset=shift_jis"}],
        "body": {"data": b64_sjis},
    }
    assert mail.part_text(gmail_part_sjis) == cp932_txt

    gbk_txt = "中文账单明细：合计人民币 256 元"
    b64_gbk = base64.urlsafe_b64encode(gbk_txt.encode("gb18030")).decode("ascii")
    gmail_part_gbk = {
        "mimeType": "text/plain",
        "headers": [{"name": "Content-Type", "value": "text/plain; charset=gb2312"}],
        "body": {"data": b64_gbk},
    }
    assert mail.part_text(gmail_part_gbk) == gbk_txt

    # 4) IMAP 邮件：无 charset 声明却塞入 UTF-8 日文 / shift_jis 声明却含 CP932 / 未知别名 x-sjis
    raw_no_charset = (
        b"From: test@example.com\r\n"
        b"Subject: =?ISO-2022-JP?B?GyRCJCo5fCRiJC8kPyQ1JF4kNyQ/GyhC?=\r\n"
        b"Content-Type: text/plain\r\n"
        b"Content-Transfer-Encoding: base64\r\n\r\n"
        + base64.b64encode(jp.encode("utf-8"))
    )
    import email as _email
    import email.policy

    msg1 = _email.message_from_bytes(raw_no_charset, policy=email.policy.default)
    c1 = mail.imap_content(msg1)
    assert c1["text"] == jp

    raw_xsjis = (
        b"From: shop@example.jp\r\n"
        b"Content-Type: text/plain; charset=x-sjis\r\n"
        b"Content-Transfer-Encoding: base64\r\n\r\n"
        + base64.b64encode(cp932_txt.encode("cp932"))
    )
    msg2 = _email.message_from_bytes(raw_xsjis, policy=email.policy.default)
    c2 = mail.imap_content(msg2)
    assert c2["text"] == cp932_txt

    # 5) RFC 2047 头部含 CP932 扩展字符也能无损解码
    hdr_b64 = base64.b64encode(cp932_txt.encode("cp932")).decode("ascii")
    assert mail._hdr(f"=?shift_jis?B?{hdr_b64}?=") == cp932_txt


@pytest.mark.asyncio(loop_scope="session")
async def test_billing_summary_undated_items_blocked_and_rerun_idempotent(pool, clean, settings):
    """回归 2026-12-11：月度账单结清汇总（正文无逐笔日期、到达在东京凌晨 04:33 / UTC 前一天 19:33）
    不得生成当日消费（个人或公司）、不得生成已扣订阅、不得推进固定订阅下次扣款日，且同一结清重跑完全幂等。"""
    from hakoniwa import calendar_hub, finance

    sealer = Sealer(settings.seal_key.get_secret_value())
    # 模拟 2026-12-11 04:33:53 JST (= 2026-12-10 19:33:53 UTC) 到达的脱敏月结还款完成通知
    arrived_utc = datetime(2026, 12, 10, 19, 33, 53, tzinfo=timezone.utc)
    summary_body = (
        "デモペイをご利用いただきありがとうございます。\n\n"
        "デモペイの11月分のお支払いが完了しました。\n\n"
        "■ご利用合計額 : 88,800円\n"
        "■清算時手数料 : 0円\n"
        "■ご請求金額 : 88,800円\n"
        "■利用履歴\n"
        "デモAI SUBSCR : 2,500円\n"
        "デモモバイルご利用料金 : 500円\n"
        "デモ光ネット : 4,800円\n"
        "デモでんき 10月分 : 5,000円\n"
        "サンプルスーパー : 1,000円\n"
        "サンプルカード プリシク 2枚 : 75,000円\n"
    )
    msg = gmail_msg(
        "stmt-dec-01",
        "【デモペイ】12月請求の支払いが完了しました",
        summary_body,
        arrived_utc,
        sender="デモペイ <no-reply@demopay.example>",
    )
    assert mail.is_billing_summary_mail(msg["payload"]["headers"][1]["value"], summary_body) is True

    # 即使模型不听提示、强行把整笔还款和全部无日期历史明细（含个人、公司、订阅、伪造日期）都吐进 charges，程序层仍必须全部拦住
    llm_reply = json.dumps({"items": [{
        "i": 0, "kind": "receipt", "summary": "11月分月结账单 ¥88,800 已结清", "action": "",
        "important": False, "is_statement_summary": True,
        "charges": [
            {"kind": "one_time", "merchant": "デモペイ", "product": "11月分請求支払い", "amount": 88800, "currency": "JPY", "charged_on": "2026-12-10"},
            {"kind": "subscription", "merchant": "デモAI", "product": "月度订阅", "amount": 2500, "currency": "JPY", "period": "month", "charged_on": None, "sub": "S1"},
            {"kind": "subscription", "merchant": "デモモバイル", "product": "ご利用料金", "amount": 500, "currency": "JPY", "period": "month", "charged_on": "2026-12-10"},
            {"kind": "subscription", "merchant": "デモ光ネット", "product": "网费", "amount": 4800, "currency": "JPY", "period": "month", "charged_on": "2026-12-11"},
            {"kind": "one_time", "merchant": "デモでんき", "product": "10月电费", "amount": 5000, "currency": "JPY", "charged_on": "2026-11-15", "sub": "S2"},
            {"kind": "one_time", "merchant": "サンプルスーパー", "product": "超市", "amount": 1000, "currency": "JPY", "book": "个人收支", "charged_on": None},
            {"kind": "one_time", "merchant": "サンプルカード プリシク 2枚", "product": "进货", "amount": 75000, "currency": "JPY", "book": "合伙卡牌", "charged_on": "2026-12-10"},
        ],
    }]}, ensure_ascii=False)

    async with pool.acquire() as conn:
        await conn.execute("INSERT INTO settings(key, value, updated_by) VALUES ('finance.mail_since', '2026-11-07', 'test')")
        await mail.save_manual_subscription(conn, {
            "service": "デモAI", "plan": "月度订阅", "amount": 2500, "currency": "JPY",
            "period": "month", "next_renewal": "2026-12-23", "owner": "个人", "mail_billed": True,
        })
        await mail.save_manual_subscription(conn, {
            "service": "デモでんき", "plan": "11月电费", "kind": "variable", "amount": 1800, "currency": "JPY",
            "period": "month", "next_renewal": "2026-12-28", "owner": "个人", "mail_billed": True,
        })
        await mail.save_client(conn, sealer, "123-abc.apps.googleusercontent.com", "s", "owner:test")
        await conn.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('demo@example.com', $1, $2, 'owner:test')", sealer.seal("rt"), mail.SCOPE)
        await mail._store(conn, sealer, "demo@example.com", mail.parse_message(msg))

    llm = FakeLLM([llm_reply, llm_reply])
    cfg = Config(kind="openai", base_url="https://llm.test/v1", api_key="k", model_fast="m", model_deep="m", enabled=True)
    got1 = await mail.extract(pool, sealer, cfg, transport=httpx.MockTransport(llm.handler))
    assert got1["done"] == 1 and got1["charges"] == 0
    # 传给模型的收信日应为东京自然日 2026-12-11（而非 UTC 2026-12-10）
    assert "收信日 2026-12-11（东京时间）" in llm.requests[0]["messages"][-1]["content"]

    async with pool.acquire() as conn:
        sync1 = await finance.sync_charges(conn, sealer, "mail", today=date(2026, 12, 11))
        assert sync1["imported"] == 0
        assert await conn.fetchval("SELECT COUNT(*) FROM charges") == 0
        assert await conn.fetchval("SELECT COUNT(*) FROM transactions") == 0
        subs = {r["service"]: r for r in await conn.fetch("SELECT service, amount, next_renewal, last_settled_on FROM manual_subscriptions")}
        assert subs["デモAI"]["next_renewal"] == date(2026, 12, 23) and subs["デモAI"]["last_settled_on"] is None
        assert int(subs["デモでんき"]["amount"]) == 1800 and subs["デモでんき"]["next_renewal"] == date(2026, 12, 28)

        cal = await calendar_hub.build_panoramic_calendar(conn, sealer, settings, today_d=date(2026, 12, 11), month_param="2026-12", selected_param="2026-12-10")
        assert cal["selected_detail"]["finance"]["items"] == []
        assert not any(m["kind"] == "subscription_paid" for m in cal["selected_detail"]["markers"])

        # 同一结清通知重跑抽取与同步：依然 0 扣费、0 流水、0 订阅变更
        await conn.execute("UPDATE mail_messages SET status='new', body=$1 WHERE id='stmt-dec-01'", sealer.seal(summary_body))

    got2 = await mail.extract(pool, sealer, cfg, transport=httpx.MockTransport(llm.handler))
    assert got2["done"] == 1 and got2["charges"] == 0
    async with pool.acquire() as conn:
        await finance.sync_charges(conn, sealer, "mail", today=date(2026, 12, 11))
        assert await conn.fetchval("SELECT COUNT(*) FROM charges") == 0
        assert await conn.fetchval("SELECT COUNT(*) FROM transactions") == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_billing_summary_with_explicit_item_dates_and_tokyo_month_end_single_tx(pool, clean, settings):
    """回归：1) 带逐笔可核对原始交易日期的账单只按原交易日归日（个人/公司分轨），整笔还款与无日期行不落结清日；
    2) 月末东京跨日单笔刷卡通知按东京自然日归日（2026-11-30 16:30 UTC -> 2026-12-01 JST）；
    3) 单笔水电月度刷卡通知（含「11月分」）不被误判为汇总账单。"""
    from hakoniwa import finance

    sealer = Sealer(settings.seal_key.get_secret_value())
    dated_stmt_body = (
        "12月ご請求金額が確定しました。\n"
        "お支払日：2026/12/10\n"
        "■ご請求金額 : 30,500円\n"
        "■ご利用明細\n"
        "2026/11/14 サンプルスーパー 1,500円\n"
        "2026/11/15 トレカ仕入ショップ 28,500円\n"
        "日付不明店舗 500円\n"
    )
    m_stmt = gmail_msg("stmt-dated", "【デモカード】12月ご請求金額確定のお知らせ", dated_stmt_body, datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc), sender="card@example.jp")
    # 月末东京跨日单笔通知：2026-11-30 16:30 UTC = 2026-12-01 01:30 JST（正文故意不写日期，靠收信东京日归日）
    m_cross = gmail_msg("tx-cross", "デモカードのご利用がありました", "店舗名 深夜カフェ\n決済金額 ￥680\n決済方法 デモカード\n", datetime(2026, 11, 30, 16, 30, tzinfo=timezone.utc), sender="card@example.jp")
    # 单笔月度水电刷卡通知（含「11月分」，不应被汇总过滤器误杀）
    m_util = gmail_msg("tx-util", "メルカードのご利用がありました", "店舗名 デモでんき １１月分\n決済金額 ￥1,783\n決済日時 2026/11/28 23:38\n取引番号 019009729822\n", datetime(2026, 11, 28, 14, 38, tzinfo=timezone.utc), sender="user@example.com")

    assert mail.is_billing_summary_mail("【デモカード】12月ご請求金額確定のお知らせ", dated_stmt_body) is True
    assert mail.is_billing_summary_mail("メルカードのご利用がありました", "店舗名 デモでんき １１月分\n決済金額 ￥1,783\n") is False

    # 按 received_at 升序：m_util(0), m_cross(1), m_stmt(2)
    llm = FakeLLM([json.dumps({"items": [
        {"i": 0, "kind": "receipt", "summary": "11月电费 ¥1,783", "action": "", "important": False, "charges": [
            {"kind": "one_time", "merchant": "デモでんき", "product": "11月电费", "category": "住房", "book": "个人收支", "amount": 1783, "currency": "JPY", "charged_on": "2026-11-28"},
        ]},
        {"i": 1, "kind": "receipt", "summary": "深夜咖啡 ¥680", "action": "", "important": False, "charges": [
            {"kind": "one_time", "merchant": "深夜カフェ", "product": "咖啡", "category": "餐饮", "book": "个人收支", "amount": 680, "currency": "JPY", "charged_on": None},
        ]},
        {"i": 2, "kind": "bill", "summary": "12月账单确定 ¥30,500", "action": "", "important": True, "is_statement_summary": True, "charges": [
            {"kind": "one_time", "merchant": "デモカード", "product": "12月ご請求金額", "amount": 30500, "currency": "JPY", "charged_on": "2026-12-10"},
            {"kind": "one_time", "merchant": "サンプルスーパー", "product": "超市", "category": "日用", "book": "个人收支", "amount": 1500, "currency": "JPY", "charged_on": "2026-11-14"},
            {"kind": "one_time", "merchant": "トレカ仕入ショップ", "product": "卡牌进货", "category": "公司经营", "book": "合伙卡牌", "amount": 28500, "currency": "JPY", "charged_on": "2026-11-15"},
            {"kind": "one_time", "merchant": "日付不明店舗", "product": "杂项", "category": "其他", "book": "个人收支", "amount": 500, "currency": "JPY", "charged_on": "2026-12-10"},
        ]},
    ]}, ensure_ascii=False)])

    async with pool.acquire() as conn:
        await conn.execute("INSERT INTO settings(key, value, updated_by) VALUES ('finance.mail_since', '2026-11-07', 'test')")
        await conn.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('demo@example.com', $1, $2, 'owner:test')", sealer.seal("rt"), mail.SCOPE)
        for m in (m_util, m_cross, m_stmt):
            await mail._store(conn, sealer, "demo@example.com", mail.parse_message(m))

    cfg = Config(kind="openai", base_url="https://llm.test/v1", api_key="k", model_fast="m", model_deep="m", enabled=True)
    got = await mail.extract(pool, sealer, cfg, transport=httpx.MockTransport(llm.handler))
    assert got["done"] == 3 and got["charges"] == 4
    async with pool.acquire() as conn:
        await finance.sync_charges(conn, sealer, "mail", today=date(2026, 12, 11))
        rows = await conn.fetch("SELECT on_date, merchant, amount, owner, book FROM transactions WHERE source='mail' ORDER BY on_date, amount")
    got_tuples = [(r["on_date"], r["merchant"], int(r["amount"]), r["owner"], r["book"]) for r in rows]
    assert got_tuples == [
        (date(2026, 11, 14), "サンプルスーパー", 1500, "个人", "个人收支"),
        (date(2026, 11, 15), "トレカ仕入ショップ", 28500, "公司", "合伙卡牌"),
        (date(2026, 11, 28), "デモでんき", 1783, "个人", "个人收支"),
        (date(2026, 12, 1), "深夜カフェ", 680, "个人", "个人收支"),
    ]
