import asyncio
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from hakoniwa import server, private_ai
from hakoniwa.auth import Principal, create_key
from hakoniwa.oauth import OAuthServer
from hakoniwa.seal import Sealer
from test_mcp import call
from test_mcp_tool_list import _tools


def test_oauth_identity():
    key = {"name": "chatgpt", "scopes": ["private_ai"]}
    url = "https://example.com/connector/oauth/test_id"
    assert OAuthServer._key_allowed(key, url)
    assert not OAuthServer._key_allowed(key, url.replace("example.com", "example.org"))
    assert not OAuthServer._key_allowed({**key, "name": "muse"}, url)
    assert not OAuthServer._key_allowed({**key, "scopes": ["write"]}, url)
    muse = "https://agent.meta.ai/api/hatch/oauth/callback"
    assert OAuthServer._key_allowed({**key, "name": "muse"}, muse)
    assert not OAuthServer._key_allowed(key, muse)
    assert not OAuthServer._key_allowed({**key, "name": "muse"}, muse + "/other")
    assert private_ai.safe("验证码 123456") == private_ai.BLOCKED


@pytest.mark.asyncio(loop_scope="session")
async def test_private_ai(pool, clean, settings):
    async with pool.acquire() as c:
        gpt = await create_key(c, "chatgpt", ["private_ai"])
        muse = await create_key(c, "muse", ["private_ai"])
        other = await create_key(c, "ordinary", ["read", "sealed", "write"])
    with TestClient(server.build_app(settings)) as tc:
        assert set(_tools(tc, gpt)) == private_ai.TOOLS
        assert not private_ai.TOOLS.intersection(_tools(tc, other))
        for name in ("hakoniwa_add", "mail_draft", "hakoniwa_secrets", "hakoniwa_note_to_nijika"):
            assert call(tc, gpt, name, {})[0] == "error"
        args = dict(recipient="muse", body="合成的私人留言", request_id="test-1")
        assert call(tc, other, "hakoniwa_send", args)[0] == "error"
        status, first = call(tc, gpt, "hakoniwa_send", args)
        assert status == "ok", first
        assert call(tc, gpt, "hakoniwa_send", args)[1]["duplicate"]
        assert call(tc, gpt, "hakoniwa_send", dict(args, body="冲突"))[0] == "error"
        assert not call(tc, gpt, "hakoniwa_letters", {})[1]["letters"]
        inbox = call(tc, muse, "hakoniwa_letters", {})[1]["letters"]
        assert len(inbox) == 1 and inbox[0]["sender"] == "chatgpt" and inbox[0]["body"] == args["body"]
        assert args["body"] not in await pool.fetchval("SELECT body FROM private_ai_letters WHERE id=$1", first["id"])
        assert call(tc, muse, "hakoniwa_send", dict(args, recipient="nijika"))[1]["status"] == "queued"
        assert call(tc, muse, "hakoniwa_send", dict(args, recipient="nijika"))[1]["duplicate"]
        assert await pool.fetchval("SELECT count(*) FROM nijika_inbox WHERE sender='muse'") == 1
        reply = Sealer(settings.seal_key.get_secret_value()).seal("小夏的合成回信")
        await pool.execute("UPDATE nijika_inbox SET bridge_status='done',reply=$1 WHERE sender='muse'", reply)
        assert call(tc, muse, "hakoniwa_letters", {"sent": True})[1]["letters"][0]["reply"] == "小夏的合成回信"
        assert call(tc, gpt, "hakoniwa_letters", {"sent": True})[1]["letters"][0]["reply"] is None
        assert call(tc, muse, "hakoniwa_source", {"kind":"journal"})[0] == "ok"
        assert call(tc, muse, "hakoniwa_source", {"kind":"secrets"})[0] == "error"
        assert call(tc, muse, "hakoniwa_recall", {"query":"合成", "sources":["journal"]})[0] == "ok"
        await pool.execute("UPDATE api_keys SET revoked_at=now() WHERE name='muse'")
        assert call(tc, muse, "hakoniwa_letters", {})[0] == 401
        assert call(tc, gpt, "hakoniwa_send", dict(args, request_id="test-2"))[0] == "error"


@pytest.mark.asyncio(loop_scope="session")
async def test_muse_concurrent_return_binds_only_the_addressed_letter(pool, clean, settings):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()))
    async with pool.acquire() as c:
        await create_key(c, "muse", ["private_ai"])
        key = await c.fetchval("SELECT id FROM api_keys WHERE name='muse'")
        first, other = await c.fetch("""
            INSERT INTO private_ai_letters(recipient_id,request_id,body)
            VALUES ($1,'one',$2),($1,'two',$2) RETURNING id
        """, key, st.sealer.seal("同文不同单"))
    assistant = Principal("key", "muse", frozenset({"private_ai"}), key_id=key)
    replies = await asyncio.gather(*(private_ai.send(st, assistant, "nijika", "合成回执", f"attempt-{i}",
                                                    reply_to=first["id"]) for i in range(4)))
    assert len({r["id"] for r in replies}) == 1 and sum(bool(r.get("duplicate")) for r in replies) == 3
    assert await pool.fetchval("SELECT count(*) FROM nijika_inbox WHERE sender='muse'") == 1
    owner = Principal("owner", "owner")
    assert (await private_ai.owner_receipt(st, owner, first["id"]))["reply"] == "合成回执"
    assert (await private_ai.owner_receipt(st, owner, other["id"]))["status"] == "stored"


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("name,url", [
    ("chatgpt", "https://example.com/connector/oauth/test_id"),
    ("muse", "https://agent.meta.ai/api/hatch/oauth/callback"),
])
async def test_private_oauth_sources(pool, clean, settings, monkeypatch, name, url):
    import test_oauth as oauth
    sealer = Sealer(settings.seal_key.get_secret_value())
    monkeypatch.setattr(oauth, "REDIRECT", url)
    # 公共 clean 不含 gps_points，上一轮定位密文不能用本轮的密钥解开。
    await pool.execute("TRUNCATE gps_points")
    session = await oauth._owner_session(pool, settings)
    async with pool.acquire() as conn:
        await create_key(conn, name, ["private_ai"])
        await create_key(conn, "other-brain", ["nijika"])
        key_id = await conn.fetchval("SELECT id FROM api_keys WHERE name=$1", name)
        await conn.execute("""INSERT INTO journal(on_date, mood, body, created_by, source)
                              VALUES ('2026-01-03', 3, $1, 'test', 'test')""", sealer.seal("合成日记小船"))
        await conn.execute("""INSERT INTO gps_points(recorded_at,payload_sealed)
                              VALUES ('2026-01-02 16:00:00+00',$1)""", sealer.seal('{"lat":1.25,"lon":2.75}'))
        await conn.execute("""INSERT INTO mail_accounts(email,refresh_token,scope,connected_by)
                              VALUES ('test@example.org','test','read','test')""")
        await conn.execute("""INSERT INTO mail_messages(id,account,received_at,subject,sealed_body)
                              VALUES ('demo','test@example.org',now(),$1,$2)""",
                           sealer.seal("合成信件"), sealer.seal("纸船的正文"))
    with TestClient(oauth._app(settings, "example.com,agent.meta.ai"), base_url=oauth.ORIGIN) as tc:
        client = oauth._register(tc, client_name="other-brain", redirect_uris=[url])
        verifier = "v" * 50
        code, page = oauth._authorize(tc, client["client_id"], session, key_id, verifier)
        assert "私人助手" in page and "required checked" not in page
        token = tc.post("/oauth/token", data={"grant_type":"authorization_code","code":code,
                        "client_id":client["client_id"],"redirect_uri":url,"code_verifier":verifier}).json()["access_token"]
        assert set(_tools(tc, token)) == private_ai.TOOLS
        def source(**args):
            status, out = call(tc, token, "hakoniwa_source", args)
            assert status == "ok", out
            return out["data"]
        assert source(kind="journal", day="2026-01-03")[0]["body"] == "合成日记小船"
        assert source(kind="gps", day="2026-01-03")[0]["lon"] == 2.75
        assert source(kind="mail", ident="demo")["body_text"] == "纸船的正文"
        await pool.execute("UPDATE mail_messages SET subject=$1 WHERE id='demo'", sealer.seal("验证码"))
        assert source(kind="mail", ident="demo") == private_ai.BLOCKED
        for kind in ("book_daigou","book_partner","book_own","personal_finance"):
            assert source(kind=kind)
        assert call(tc, token, "hakoniwa_recall", {"query":"小船","sources":["journal"]})[1]["data"]["hits"]

    await pool.execute("TRUNCATE gps_points")
