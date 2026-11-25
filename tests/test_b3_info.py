"""第 3 块（信息处理）：邮件原文加密留存、看原信（用户）和读信（模型）的人机分流、历史空正文按所属邮箱回源补存（多 Gmail、QQ、雅虎 IMAP）、
诚实的动作分类（还款、实名、发货只能本人办）、饭耳快照和笔记解析、organize 拟草稿。Google、IMAP 和模型都是假的。"""

from __future__ import annotations

import email.message
import json
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import fanear, mail, mailbox, nenrin, server
from hakoniwa import card_actions as actions
from hakoniwa.brain.llm import Config
from hakoniwa.mail import MailError
from hakoniwa.seal import Sealer

from fakes import FakeNenrin
from test_butler import FakeLLM, make_brain
from test_mail import b64
from test_mailbox import FakeGmail, connect_account, msg as gm_msg

TOKEN_URL = "https://login.example.com/auth/confirm?token=" + "T0k3n" * 20   # 登录态令牌：模型绝不能看到
SHORT_URL = "https://shop.example.com/help"


def gmail_html_msg(mid: str, subject: str, when: datetime, sender: str = "Shop <info@shop.example.com>") -> dict:
    text = f"ご注文ありがとうございます。確認はこちら {TOKEN_URL} ヘルプ {SHORT_URL} ご不明点はお問い合わせください。"
    rich = (f'<html><head><style>p{{}}</style></head><body><p onclick="steal()">ご注文ありがとうございます。<a href="{TOKEN_URL}" onclick="x()">確認する</a></p>'
            f'<script>alert(1)</script><a href="javascript:alert(2)">bad</a><img src="http://track.example.com/p.gif"><a href="{SHORT_URL}">ヘルプ</a></body></html>')
    return {"id": mid, "internalDate": str(int(when.timestamp() * 1000)), "snippet": "ご注文",
            "payload": {"mimeType": "multipart/alternative", "headers": [{"name": "From", "value": sender}, {"name": "Subject", "value": subject}],
                        "parts": [{"mimeType": "text/plain", "body": {"data": b64(text)}}, {"mimeType": "text/html", "body": {"data": b64(rich)}}]}}


# ---------- 纯函数 ----------

def test_sanitizer_drops_scripts_tracking_and_unsafe_links_but_keeps_text_and_links():
    h = mail.safe_html(f'<p onclick="x()">本文<a href="{TOKEN_URL}">確認</a></p><script>alert(1)</script><iframe src="//e.com">z</iframe>'
                       f'<a href="javascript:alert(2)">bad</a><img src="http://t.example/p.gif" alt="logo"><style>a{{}}</style>')
    assert "<script" not in h and "alert" not in h and "onclick" not in h and "iframe" not in h and "javascript:" not in h and "<img" not in h and "<style" not in h
    assert "本文" in h and "[图：logo]" in h
    assert f'href="{TOKEN_URL}"' in h and 'rel="noopener noreferrer nofollow"' in h   # 完整链接留给用户
    links = mail.extract_links(f'<a href="{TOKEN_URL}">確認する</a> <a href="javascript:x">bad</a>', f"裸链接 {SHORT_URL}，。")
    assert links == [{"label": "確認する", "url": TOKEN_URL}, {"label": "shop.example.com", "url": SHORT_URL}]


def test_redact_links_only_replaces_long_ones():
    assert mail.redact_links(f"a {TOKEN_URL} b {SHORT_URL}") == f"a [链接] b {SHORT_URL}"


@pytest.mark.parametrize("kind,summary,action,domain,model,expected", [
    # W3-2：模型已明确判断的 action_kind 不再被硬编码关键词/域名推翻
    ("bill", "三井住友カード 11 月分", "还款 52,300 円", "smbc-card.com", "draft_reply", ("draft_reply", True)),
    ("account", "PayPay 本人確認のお願い", "実名情報を更新する", "paypay.ne.jp", "draft_reply", ("draft_reply", True)),
    ("shipping", "ヤマト 集荷のご案内", "ファミリーマートで発送する", "kuronekoyamato.co.jp", "briefing", ("briefing", True)),
    # 煤炉的信一律不算要做的事（用户 11-15「上面那几类也都不要提醒」）
    ("shipping", "メルカリ 商品が売れました", "ファミリーマートで発送する", "mercari.jp", "briefing", ("none", False)),
    ("personal", "导师：中間発表の資料", "资料发给先生", "example.ac.jp", "draft_reply", ("draft_reply", True)),
    ("work", "客户问报价", "回复报价", "client.example.com", None, ("draft_reply", True)),                                    # 模型没说：真人来信默认能拟草稿
    ("notice", "某服务续期通知", "确认续期设置", "service.example.com", None, ("human_only", False)),                          # 模型没说且拿不准：兜底本人
    ("newsletter", "长篇周报", "", "news.example.com", "briefing", ("briefing", True)),
    ("notice", "例行通知", "", "news.example.com", "human_only", ("none", False)),
])
def test_classify_action_is_honest(kind, summary, action, domain, model, expected):
    assert mail.classify_action(kind, summary, action, domain, "", model) == expected


# ---------- 抽取、留存、人机分流 ----------

def cfg() -> Config:
    return Config("openai", "https://gw.test/v1", "sk", "m", "", True)


class Google:
    """多个 Gmail：按 refresh_token 发不同的 access token，记下每次读信用的是谁的 token。"""

    def __init__(self, msgs):
        self.msgs = {m["id"]: m for m in msgs}
        self.reads: list[tuple[str, str]] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        if req.url.path == "/token":
            from urllib.parse import parse_qs
            form = parse_qs(req.content.decode())
            return httpx.Response(200, json={"access_token": "at-" + form["refresh_token"][0], "expires_in": 3600})
        if req.url.path.endswith("/profile"):
            return httpx.Response(200, json={"emailAddress": "a@example.com", "historyId": "1"})
        if req.url.path.endswith("/messages"):
            return httpx.Response(200, json={"messages": [{"id": i} for i in self.msgs]})
        if "/messages/" in req.url.path:
            mid = req.url.path.rsplit("/", 1)[-1]
            self.reads.append((mid, req.headers["authorization"]))
            return httpx.Response(200, json=self.msgs[mid]) if mid in self.msgs else httpx.Response(404, json={"error": {"message": "nf"}})
        return httpx.Response(404)


async def add_gmail(pool, sealer, addr: str, refresh: str) -> None:
    async with pool.acquire() as c:
        await mail.save_client(c, sealer, "123-abc.apps.googleusercontent.com", "s", "owner:test")
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ($1, $2, $3, 'owner:test')", addr, sealer.seal(refresh),
                        "https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.send")


@pytest.mark.asyncio(loop_scope="session")
async def test_sync_keeps_sealed_original_model_copy_stays_redacted(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    when = datetime.now(timezone.utc) - timedelta(hours=3)
    g = Google([gmail_html_msg("g1abcdef", "ご注文の確認", when)])
    await add_gmail(pool, sealer, "a@example.com", "rt-a")
    async with httpx.AsyncClient(transport=httpx.MockTransport(g.handler)) as http:
        assert await mail.sync(pool, sealer, http) == {"a@example.com": 1}
    llm = FakeLLM([json.dumps({"items": [{"i": 0, "kind": "order", "summary": "ご注文の確認", "action": "", "important": False, "charges": []}]})])
    got = await mail.extract(pool, sealer, cfg(), transport=httpx.MockTransport(llm.handler))
    assert got["done"] == 1
    sent_to_model = json.dumps(llm.requests, ensure_ascii=False)
    assert "ご注文ありがとうございます" in sent_to_model and "T0k3n" not in sent_to_model   # 模型看不到带令牌的长链接
    async with pool.acquire() as c:
        r = await c.fetchrow("SELECT * FROM mail_messages WHERE id='g1abcdef'")
        assert r["body"] == ""                                                            # 给模型读的那份用完就清
        assert r["sealed_body"].startswith("enc:v1:") and r["sealed_html"].startswith("enc:v1:")
        assert all(x.startswith("enc:v1:") for x in r["sealed_links"]) and "T0k3n" not in json.dumps(r["sealed_links"]) + r["sealed_body"] + r["sealed_html"]
        assert sealer.open(r["sealed_body"]).count(TOKEN_URL) == 1                           # 原文里是完整的
        assert [x["url"] for x in mail.open_links(sealer, r["sealed_links"])] == [TOKEN_URL, SHORT_URL]
        before = len(g.reads)
        async with httpx.AsyncClient(transport=httpx.MockTransport(g.handler)) as http:
            user = await mailbox.read_for_user(http, c, sealer, "g1abcdef")
        n_reads = len(g.reads) - before
    assert n_reads == 0 and user["source"] == "local"                                       # 本地有原文，不打 Gmail
    assert [x["url"] for x in user["links"]] == [TOKEN_URL, SHORT_URL] and TOKEN_URL in user["body"]
    assert f'href="{TOKEN_URL}"' in user["html"] and "<script" not in user["html"] and "onclick" not in user["html"] and "javascript:" not in user["html"]
    m = mailbox.for_model(user)
    assert "T0k3n" not in json.dumps(m, ensure_ascii=False) and "[链接]" in m["body"] and SHORT_URL in m["body"] and "html" not in m and "links" not in m


@pytest.mark.asyncio(loop_scope="session")
async def test_history_gmail_empty_body_reads_back_from_the_owning_account(pool, clean, settings):
    """多 Gmail：历史上清空的信，要用它所属那个 Gmail 的授权去取，不能总用第一个（第一个会 404）。取回后补存，之后读本地。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    await add_gmail(pool, sealer, "a@example.com", "rt-a")
    await add_gmail(pool, sealer, "b@example.com", "rt-b")
    g = Google([gmail_html_msg("g2second", "二つ目のGmail宛", datetime.now(timezone.utc))])
    async with pool.acquire() as c:
        await c.execute("""INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, sender, status)
                           VALUES ('g2second', 'b@example.com', now(), 'shop.example.com', $1, $2, 'done')""", sealer.seal("二つ目のGmail宛"), sealer.seal("Shop <info@shop.example.com>"))
        async with httpx.AsyncClient(transport=httpx.MockTransport(g.handler)) as http:
            first = await mailbox.read_for_user(http, c, sealer, "g2second")
            assert first["source"] == "live" and first["account"] == "b@example.com" and TOKEN_URL in first["body"]
            assert g.reads == [("g2second", "Bearer at-rt-b")]                                 # 用的是 b 的授权
            again = await mailbox.read_for_user(http, c, sealer, "g2second")
        assert again["source"] == "local" and len(g.reads) == 1
        row = await c.fetchrow("SELECT sealed_body, sealed_links FROM mail_messages WHERE id='g2second'")
        assert TOKEN_URL in sealer.open(row["sealed_body"]) and len(row["sealed_links"]) == 2


class FakeIMAP:
    def __init__(self, uidvalidity: str, raws: dict[int, bytes]):
        self.untagged_responses = {"UIDVALIDITY": [uidvalidity.encode()]}
        self.raws = raws

    def select(self, box, readonly=True):
        return "OK", [b"3"]

    def uid(self, cmd, *args):
        uid = int(args[0])
        raw = self.raws.get(uid)
        return ("OK", [(f"{uid} (UID {uid} BODY[] {{{len(raw)}}}".encode(), raw), b")"]) if raw else ("OK", [None])

    def logout(self):
        return "BYE", []


def raw_mail(subject: str, plain: str, rich: str, sender: str) -> bytes:
    m = email.message.EmailMessage()
    m["From"], m["To"], m["Subject"], m["Message-ID"] = sender, "me@example.com", subject, "<x@y>"
    m.set_content(plain)
    m.add_alternative(rich, subtype="html")
    return m.as_bytes()


@pytest.mark.asyncio(loop_scope="session")
async def test_history_qq_and_yahoo_imap_mail_read_back_by_uid_and_refilled(pool, clean, settings, monkeypatch):
    sealer = Sealer(settings.seal_key.get_secret_value())
    qq_raw = raw_mail("【QQ】账号提醒", f"请点这里确认 {TOKEN_URL} 谢谢，这是一封足够长的纯文字正文用来超过四十个字符。", f'<p>请点<a href="{TOKEN_URL}">确认</a><script>x()</script></p>', "QQ <noreply@example.com>")
    yh_raw = raw_mail("ヤフオク 取引のご連絡", f"お取引の詳細は {TOKEN_URL} をご覧ください。これは四十文字を超える十分に長いテキスト本文です。", "<p>詳細</p>", "Yahoo <auction@example.com>")
    fakes = {"imap.qq.com": FakeIMAP("777", {45: qq_raw}), "imap.mail.yahoo.co.jp": FakeIMAP("888", {9: yh_raw})}
    monkeypatch.setattr(mail, "_imap_login", lambda host, port, user, password: fakes[host])
    async with pool.acquire() as c:
        for addr, host, prov in (("me@example.com", "imap.qq.com", "qq"), ("me@example.com", "imap.mail.yahoo.co.jp", "yahoojp")):
            await c.execute("""INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, kind, imap_host, imap_port, provider)
                               VALUES ($1, $2, 'imap-readonly', 'owner:test', 'imap', $3, 993, $4)""", addr, sealer.seal("authcode"), host, prov)
        for mid, acct, subj in (("imap:me@example.com:777:45", "me@example.com", "【QQ】账号提醒"), ("imap:me@example.com:888:9", "me@example.com", "ヤフオク 取引のご連絡")):
            await c.execute("""INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, status) VALUES ($1, $2, now(), 'x', $3, 'done')""", mid, acct, sealer.seal(subj))
        async with httpx.AsyncClient() as http:   # IMAP 不走 Gmail
            qq = await mailbox.read_for_user(http, c, sealer, "imap:me@example.com:777:45")
            yh = await mailbox.read_for_user(http, c, sealer, "imap:me@example.com:888:9")
            assert qq["source"] == "imap" and yh["source"] == "imap" and qq["can_reply"] is True   # 2026-11-11 起 Gmail 以外的邮箱也能回信（走 SMTP）
            assert TOKEN_URL in qq["body"] and [x["url"] for x in qq["links"]][0] == TOKEN_URL and "<script" not in qq["html"]
            assert TOKEN_URL in yh["body"] and "お取引の詳細" in yh["body"] and qq["account"] == "me@example.com" and yh["account"] == "me@example.com"
            fakes.clear()                                                                       # 之后再读不该连 IMAP：已经补存
            assert (await mailbox.read_for_user(http, c, sealer, "imap:me@example.com:777:45"))["source"] == "local"
        stored = await c.fetchrow("SELECT sealed_body, sealed_links FROM mail_messages WHERE id='imap:me@example.com:888:9'")
        assert "お取引の詳細" in sealer.open(stored["sealed_body"])
        assert [x["url"] for x in mail.open_links(sealer, stored["sealed_links"])] == [TOKEN_URL]
    # 邮箱重建过（UIDVALIDITY 变了）：不拿别的信冒充；邮箱断开了：说清楚
    fakes["imap.qq.com"] = FakeIMAP("999", {45: qq_raw})
    monkeypatch.setattr(mail, "_imap_login", lambda host, port, user, password: fakes[host])
    async with pool.acquire() as c:
        await c.execute("UPDATE mail_messages SET sealed_body='' WHERE id='imap:me@example.com:777:45'")
        async with httpx.AsyncClient() as http:
            with pytest.raises(MailError, match="重建"):
                await mailbox.read_original(http, c, sealer, "imap:me@example.com:777:45")
            await c.execute("DELETE FROM mail_accounts WHERE email='me@example.com'")   # 连带删了暂存的邮件行，所以这条是「没有行、编号里带着邮箱」的情形
            with pytest.raises(MailError, match="断开"):
                await mailbox.read_original(http, c, sealer, "imap:me@example.com:777:45")


@pytest.fixture
def app(settings, monkeypatch):
    mailbox._tokens.clear()  # noqa: SLF001
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))

    def make(g=None):
        monkeypatch.setattr(server.state, "google_transport", httpx.MockTransport((g or Google([])).handler), raising=False)
        return TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000))
    return make


@pytest.mark.asyncio(loop_scope="session")
async def test_read_original_route_gives_user_full_links(pool, clean, settings, app):
    sealer = Sealer(settings.seal_key.get_secret_value())
    await add_gmail(pool, sealer, "a@example.com", "rt-a")
    g = Google([gmail_html_msg("g4routex", "ご注文の確認", datetime.now(timezone.utc))])
    async with pool.acquire() as c:
        await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, status) VALUES ('g4routex', 'a@example.com', now(), 'x', $1, 'done')", sealer.seal("ご注文の確認"))
    with app(g) as tc:
        r = tc.get("/api/mailbox/messages/g4routex")
        assert r.status_code == 200, r.text
        j = r.json()
        assert TOKEN_URL in j["body"] and [x["url"] for x in j["links"]] == [TOKEN_URL, SHORT_URL] and "<script" not in j["html"] and j["account"] == "a@example.com"
        assert j["can_reply"] is True
        j2 = tc.get("/api/mailbox/messages/g4routex").json()
        assert j2["source"] == "local" and len(g.reads) == 1


# ---------- 诚实的动作分类 ----------

@pytest.mark.asyncio(loop_scope="session")
async def test_extract_marks_repayment_kyc_and_shipping_human_only_even_if_model_says_otherwise(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime.now(timezone.utc)
    mails = [("c1", "三井住友カード ご利用代金のお知らせ", "11月分 52,300円 引き落とし日は11/27です。", "SMBC <mail@example.com>"),
             ("c2", "【PayPay】本人確認のお願い", "PayPayマネーを使い続けるには実名情報の更新が必要です。", "PayPay <no-reply@example.com>"),
             ("c3", "【メルカリ】商品が売れました", "ファミリーマートで発送してください。", "Mercari <no-reply@example.com>"),
             ("c4", "中間発表の資料について", "来週の水曜に中間発表です。資料を火曜までにお送りください。", "示例实验室 <seminar@example.ac.jp>")]
    async with pool.acquire() as c:
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('a@example.com', $1, 'x', 'o')", sealer.seal("rt"))
        for i, (mid, subj, body, sender) in enumerate(mails):
            m = mail.parse_message({"id": mid, "internalDate": str(int((now - timedelta(hours=i)).timestamp() * 1000)), "snippet": "", "payload": {
                "headers": [{"name": "From", "value": sender}, {"name": "Subject", "value": subj}], "mimeType": "text/plain", "body": {"data": b64(body + "。" * 40)}}})
            await mail._store(c, sealer, "a@example.com", m)  # noqa: SLF001
    # W3-1/W3-2：batch=3，按 received_at 升序分两批进模型：第 1 批 c4(0) c3(1) c2(2)，第 2 批 c1(0)
    # 模型明确判定的 action_kind 不再被硬编码覆盖，只有煤炉等用户明令静音规则仍生效
    llm = FakeLLM([
        json.dumps({"items": [
            {"i": 0, "kind": "school", "summary": "导师：资料周二前发", "action": "把资料发给先生", "action_kind": "draft_reply", "important": True, "charges": []},
            {"i": 1, "kind": "shipping", "summary": "メルカリ商品已售出", "action": "去便利店发货", "action_kind": "draft_reply", "important": True, "charges": []},
            {"i": 2, "kind": "account", "summary": "PayPay 要更新实名信息", "action": "更新实名信息", "action_kind": "human_only", "important": True, "charges": []},
        ]}),
        json.dumps({"items": [
            {"i": 0, "kind": "bill", "summary": "信用卡 11 月分 52300 日元", "action": "11/27 前存够还款", "action_kind": "human_only", "important": True, "charges": []},
        ]}),
    ])
    await mail.extract(pool, sealer, cfg(), transport=httpx.MockTransport(llm.handler))
    async with pool.acquire() as c:
        got = {r["message_id"]: (r["action_kind"], r["can_agent_act"]) for r in await c.fetch("SELECT message_id, action_kind, can_agent_act FROM mail_info")}
        # 煤炉的信一律不算要做的事（用户 11-15「上面那几类也都不要提醒」），信照收；模型自己标 human_only 的照样落库
        assert got == {"c1": ("human_only", False), "c2": ("human_only", False), "c3": ("none", False), "c4": ("draft_reply", True)}
        todo = {x["id"]: x for x in await mail.info(c, sealer, days=3, todo=True)}
        assert "c3" not in todo
        assert todo["c1"]["action_kind"] == "human_only" and todo["c1"]["can_agent_act"] is False and todo["c4"]["can_agent_act"] is True
        groups = {g["id"]: g for g in await mail.todo_groups(c, sealer, now.date())}
        assert "c3" not in groups
        assert all(not groups[i]["can_agent_act"] for i in ("c1", "c2")) and groups["c4"]["can_agent_act"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_legacy_open_todos_are_reclassified_not_left_claiming_agent_can_act(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('a@example.com', $1, 'x', 'o')", sealer.seal("rt"))
        for mid, kind, dom, summ, act in (("l1", "bill", "smbc-card.com", "信用卡账单", "还款"), ("l2", "personal", "friend.example.com", "朋友问周末", "回复朋友"),
                                          ("l3", "account", "paypay.ne.jp", "PayPay 实名", "更新実名情報")):
            await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, status) VALUES ($1, 'a@example.com', now(), $2, '', 'done')", mid, dom)
            await c.execute("""INSERT INTO mail_info(message_id, account, received_at, sender_domain, kind, summary, action, needs_action)
                               VALUES ($1, 'a@example.com', now(), $2, $3, $4, $5, true)""", mid, dom, kind, sealer.seal(summ), sealer.seal(act))
        live = {x["id"]: (x["action_kind"], x["can_agent_act"]) for x in await mail.info(c, sealer, days=3, todo=True)}   # 读的时候就不乱说
        assert live == {"l1": ("human_only", False), "l2": ("draft_reply", True), "l3": ("human_only", False)}
        assert await mail.backfill_action_kinds(c, sealer) == 3 and await mail.backfill_action_kinds(c, sealer) == 0   # 回填一次落库，幂等
        stored = {r["message_id"]: (r["action_kind"], r["can_agent_act"]) for r in await c.fetch("SELECT message_id, action_kind, can_agent_act FROM mail_info")}
        assert stored == live


@pytest.mark.asyncio(loop_scope="session")
async def test_migration_053_baseline_marks_open_money_todos_human_only(pool, clean):
    """迁移里存量待办的基线：未完结的账单类、金融、支付、便利店、物流发件方待办先归本人事项；已完结的、别的发件方的不动。"""
    import pathlib
    sql = (pathlib.Path(server.__file__).parent / "migrations" / "053_mail_fullbody_and_streams.sql").read_text()
    baseline = next(st for st in sql.split(";") if "UPDATE mail_info SET action_kind = 'human_only'" in st)
    async with pool.acquire() as c:
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('a@example.com', 'x', 'x', 'o')")
        rows = (("b1", "bill", "example.com", True, False), ("b2", "account", "paypay.ne.jp", True, False), ("b3", "shipping", "lawson.co.jp", True, False),
                ("b4", "personal", "friend.example.org", True, False), ("b5", "bill", "example.com", True, True), ("b6", "bill", "example.com", False, False))
        for mid, kind, dom, needs, done in rows:
            await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, status) VALUES ($1, 'a@example.com', now(), $2, 'done')", mid, dom)
            await c.execute("""INSERT INTO mail_info(message_id, account, received_at, sender_domain, kind, needs_action, done_at, can_agent_act)
                               VALUES ($1, 'a@example.com', now(), $2, $3, $4, CASE WHEN $5 THEN now() END, true)""", mid, dom, kind, needs, done)
        await c.execute(baseline)
        got = {r["message_id"]: (r["action_kind"], r["can_agent_act"]) for r in await c.fetch("SELECT message_id, action_kind, can_agent_act FROM mail_info")}
        assert got == {"b1": ("human_only", False), "b2": ("human_only", False), "b3": ("human_only", False),
                       "b4": ("none", True), "b5": ("none", True), "b6": ("none", True)}
        with pytest.raises(Exception):
            await c.execute("UPDATE mail_info SET action_kind='bogus'")


# ---------- 饭耳：快照、总结、笔记、待办 ----------

def test_fanear_note_parsing_recognises_snapshots_summaries_todos_and_period_notes():
    snap = fanear.as_note({"event": "snapshot", "action": "updated", "id": "memory#1", "schema_version": 1,
                           "data": {"name": "memory", "title": "饭耳眼中的你", "part": 1, "content": {"me.md": "最近在准备中间发表", "work.md": ["先做图表", "再写摘要"]}}})
    assert snap["kind"] == "snapshot" and snap["note_key"] == "snapshot:memory#1" and snap["title"] == "饭耳眼中的你"
    assert "me.md：最近在准备中间发表" in snap["body"] and "- 先做图表" in snap["body"] and "schema_version" not in snap["body"]
    todo = fanear.as_note({"event": "todo.created", "id": "t-1", "day": "2026-11-11", "data": {"title": "回复导师", "items": [{"text": "周二前发资料", "done": False}]}})
    assert todo["kind"] == "todo" and todo["on_date"] == date(2026, 11, 11) and "周二前发资料" in todo["body"]
    summary = fanear.as_note({"event": "conversation.summary", "id": "s-1", "data": {"summary": "和示例联系人聊了合同", "keyPoints": ["下周发合同"]}})
    assert summary["kind"] == "summary" and "下周发合同" in summary["body"]
    period = fanear.as_note({"event": "period.note", "id": "p-1", "data": {"title": "下午", "note": "在图书馆"}})
    assert period["kind"] == "period_note"
    assert fanear.as_note({"event": "test", "data": {"x": 1}}) is None and fanear.as_note({"event": "weird", "data": {"a": "b"}}) is None
    assert fanear.as_note({"event": "snapshot", "id": "e", "data": {"name": "e", "content": {}}}) is None   # 没有可读文字



