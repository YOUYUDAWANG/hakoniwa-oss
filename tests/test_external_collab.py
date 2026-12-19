import httpx
import pytest
from starlette.applications import Starlette

from hakoniwa import external_collab as collab
from hakoniwa.auth import Authenticator, ScopeError, create_key


def test_public_html_uses_only_allowlisted_anchors(monkeypatch):
    calls = []

    def fetch(url):
        calls.append(url)
        if "example.com" in url:
            return 200, "", b"""
              <a href="https://www.iana.org/help/example-domains">IANA</a>
              <a href="https://another.example/private">Not allowed</a>
              <form><a href="https://www.iana.org/domains/reserved">Don't follow</a></form>
              <script>not page text</script><p>Public sample</p>"""
        return 200, "", b"<p>Landing page</p>"

    monkeypatch.setattr(collab, "_one_page", fetch)
    doc = collab._read_page("https://example.com/")
    assert doc["links"] == ["https://www.iana.org/help/example-domains"]
    assert "not page text" not in doc["text"]
    assert collab._read_page(doc["links"][0])["text"] == "Landing page"
    assert calls == ["https://example.com/", "https://www.iana.org/help/example-domains"]


def test_redirect_and_unsupported_url_never_reach_second_hop(monkeypatch):
    def redirect(url):
        assert url == "https://example.com/"
        return 302, "https://other.example/submit", b""

    monkeypatch.setattr(collab, "_one_page", redirect)
    with pytest.raises(ScopeError):
        collab._read_page("https://example.com/")
    for url in ("http://example.com/", "https://example.com/?submit=yes", "https://www.iana.org/account/"):
        with pytest.raises(ScopeError):
            collab._page(url)


@pytest.mark.asyncio(loop_scope="session")
async def test_exact_keys_start_disabled_can_follow_and_write_audited(pool, clean, settings, monkeypatch):
    async with pool.acquire() as conn:
        grok, advisor, unrelated = [
            await create_key(conn, label, ["read"]) for label in ("grok-test", "advisor-test", "unrelated-test")
        ]
        ids = await conn.fetch("SELECT id FROM api_keys WHERE name IN ('grok-test','advisor-test') ORDER BY id")
    selected = tuple(row["id"] for row in ids)
    inactive_settings = settings.model_copy(update={"external_collab_key_ids": (), "dev_owner": True})
    active_settings = inactive_settings.model_copy(update={"external_collab_key_ids": selected})
    monkeypatch.setattr(collab.state, "settings", inactive_settings, raising=False)
    monkeypatch.setattr(collab.state, "pool", pool, raising=False)
    monkeypatch.setattr(collab.state, "auth", Authenticator(pool, inactive_settings), raising=False)
    opened = []

    def read(url):
        opened.append(url)
        return {"url": url, "text": "public", "links": ["https://www.iana.org/help/example-domains"] if "example.com" in url else []}

    monkeypatch.setattr(collab, "_read_page", read)
    transport = httpx.ASGITransport(app=Starlette(routes=collab.routes()))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        async def post(key, route, body):
            return await client.post(
                "/api/external-collab/" + route, json=body,
                headers={"Authorization": f"Bearer {key}"} if key else {},
            )

        source = "https://example.com/"
        landing = "https://www.iana.org/help/example-domains"
        assert (await post(grok, "browse", {"url": source})).status_code == 403
        assert not opened
        monkeypatch.setattr(collab.state, "settings", active_settings)
        assert (await post(unrelated, "browse", {"url": source})).status_code == 403
        assert (await post(None, "test-file", {"text": "owner not accepted here"})).status_code == 403
        assert (await post(unrelated, "test-file", {"text": "denied"})).status_code == 403
        assert (await post(grok, "browse", {"url": source, "follow": landing})).json()["url"] == landing
        assert opened == [source, landing]
        assert (await post(grok, "browse", {"url": source, "follow": "https://www.iana.org/domains/reserved"})).status_code == 403
        for route in ("send", "delete", "shell", "billing", "dispatch", "memory"):
            assert (await post(grok, route, {})).status_code == 404
        for fields in ({"delete": "yes"}, {"target": "override"}, {"tool": "shell"}):
            assert (await post(grok, "test-file", {"text": "denied", **fields})).status_code == 400
        response = await post(advisor, "test-file", {"text": "synthetic marker only"})
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["text"] == "synthetic marker only"
        async with pool.acquire() as conn:
            logs = await conn.fetch("SELECT actor, params, result, ok, at FROM audit_log WHERE action='external_collab.test_file'")
            assert len(logs) == 1
            row = logs[0]
            assert row["actor"] == "key:advisor-test"
            assert row["params"] == {"key_id": selected[1], "turn_id": result["turn_id"], "target": result["target"]}
            assert row["ok"] and row["result"] == {"status": "read_back"} and row["at"]
            await conn.execute("UPDATE api_keys SET revoked_at=now() WHERE name='advisor-test'")
        assert (await post(advisor, "test-file", {"text": "must not write"})).status_code == 401
        monkeypatch.setattr(collab.state, "settings", inactive_settings)
        assert (await post(grok, "test-file", {"text": "must not write"})).status_code == 403


def test_arxiv_research_pages_only():
    for path in ("/", "/abs/1706.03762", "/html/2401.00001v2", "/abs/cs/0301010", "/list/cs.AI/recent"):
        url = f"https://arxiv.org{path}"
        assert collab._page(url) == url
    for path in ("/login", "/submit", "/pdf/1706.03762", "/abs/1706.03762?x=1", "/abs/cs%2f0301010", "/abs/1706.03762#note"):
        with pytest.raises(ScopeError):
            collab._page(f"https://arxiv.org{path}")
    for url in ("http://arxiv.org/abs/1706.03762", "https://arxiv.org:443/abs/1706.03762",
                "https://arxiv.org.invalid/abs/1706.03762", "https://arxiv.org@invalid/abs/1706.03762"):
        with pytest.raises(ScopeError):
            collab._page(url)

    parsed = collab._TextPage("https://arxiv.org/list/cs.AI/recent")
    parsed.feed("<a href='/abs/1706.03762#abstract'>Abstract</a><a href='/login'>Login</a>")
    assert parsed.links == ["https://arxiv.org/abs/1706.03762"]
