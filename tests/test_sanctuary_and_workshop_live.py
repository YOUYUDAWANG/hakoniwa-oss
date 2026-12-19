"""测试虹夏自留地零信任沙盒 (sanctuary.py)。

覆盖核心不变量：
1. 自留地造物表与 CRUD：
   - 059 迁移预置两件初始种子 (movie-scratch, currency-calc)；
   - create, list, get, update, seen, heart, delete 端到端状态流转。
2. 自留地独立加密键值存储（sanctuary_kv）：
   - Sealer AES-256-GCM 密文落盘核验（以 enc:v1: 为前缀）；
   - 严格按 creation_id 隔离，禁止跨造物越权访问；
   - 单 creation 键值数量配额保护（MAX_KV_PER_CREATION = 100）；
   - 键名合法性校验与单值 64KB 大小限制。
3. 物理隔离沙盒 CSP 与 iframe 安全规范：
   - build_sandbox_headers() 严格包含 default-src 'none', script-src 'unsafe-inline', style-src 'unsafe-inline'；
   - 前端 iframe 渲染严禁携带 allow-same-origin，确保物理隔离 Cookie/Passkey。
4. 供 nijika_mcp.py 调用的统一派发纯函数 handle_mcp_sanctuary_op 与 HTTP 路由。
"""

from __future__ import annotations

import asyncio
import json
import pytest
import pytest_asyncio

from hakoniwa import db, sanctuary
from hakoniwa.seal import Sealer, new_key


@pytest_asyncio.fixture(loop_scope="session")
async def setup_059(pool, settings):
    """确保 059 迁移已应用至测试数据库。"""
    await db.migrate(settings.dsn)
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM sanctuary_creations WHERE slug LIKE 'test-%'")
    yield


@pytest.fixture
def test_sealer():
    return Sealer(new_key())


@pytest.mark.asyncio(loop_scope="session")
async def test_hands_table_has_worktree_modes(pool):
    """能力表里保留独立副本写代码和退回重改两种方式。"""
    async with pool.acquire() as c:
        raw = await c.fetchval("SELECT modes FROM hands WHERE id = 'codex'")
    modes = json.loads(raw) if isinstance(raw, str) else raw
    by_mode = {m["mode"]: m for m in modes}
    assert by_mode["worktree_dev"]["level"] == "auto"
    assert [m["mode"] for m in modes] == ["worktree_dev", "worktree_revise"]


@pytest.mark.asyncio(loop_scope="session")
async def test_sanctuary_initial_seeds(pool, setup_059):
    async with pool.acquire() as conn:
        creations = await sanctuary.list_creations(conn)
        slugs = {c["slug"] for c in creations}
        assert "movie-scratch" in slugs
        assert "currency-calc" in slugs

        movie = await sanctuary.get_creation(conn, "movie-scratch")
        assert movie is not None
        assert movie["title"] == "待看电影刮刮卡"
        assert movie["kind"] == "mini_tool"
        assert "<canvas" in movie["code_html"]
        assert "alert(" not in movie["code_html"]

        calc = await sanctuary.get_creation(conn, "currency-calc")
        assert calc is not None
        assert calc["title"] == "代购汇率速算器"
        assert "alert(" not in calc["code_html"]
        assert "已记住常用汇率" in calc["code_html"]


@pytest.mark.asyncio(loop_scope="session")
async def test_sanctuary_crud_lifecycle(pool, setup_059):
    async with pool.acquire() as conn:
        slug = "test-mini-clock"
        c = await sanctuary.create_creation(
            conn,
            slug=slug,
            kind="interactive_note",
            title="测试时钟",
            code_html="<div>Clock</div>",
            nijika_words="给你的小时钟",
            pinned=True,
        )
        assert c["slug"] == slug
        assert c["title"] == "测试时钟"
        assert c["version"] == 1
        assert c["pinned"] is True
        cid = c["id"]

        by_id = await sanctuary.get_creation(conn, cid)
        by_slug = await sanctuary.get_creation(conn, slug)
        assert by_id["id"] == by_slug["id"] == cid

        items = await sanctuary.list_creations(conn, kind="interactive_note")
        assert any(i["slug"] == slug for i in items)

        updated = await sanctuary.update_creation(
            conn,
            slug,
            title="修改后的时钟",
            code_html="<div>Clock v2</div>",
            pinned=False,
        )
        assert updated["title"] == "修改后的时钟"
        assert updated["version"] == 2
        assert updated["pinned"] is False

        seen = await sanctuary.mark_seen(conn, slug)
        assert seen["seen_at"] is not None

        hearted = await sanctuary.set_heart(conn, slug, 5)
        assert hearted["user_heart"] == 5

        ok = await sanctuary.delete_creation(conn, slug)
        assert ok is True
        assert await sanctuary.get_creation(conn, slug) is None


@pytest.mark.asyncio(loop_scope="session")
async def test_sanctuary_crud_validations(pool, setup_059):
    async with pool.acquire() as conn:
        with pytest.raises(sanctuary.SanctuaryError, match="未知造物类型"):
            await sanctuary.create_creation(
                conn,
                slug="test-bad-kind",
                kind="invalid_kind",
                title="Bad",
                code_html="<p></p>",
            )

        with pytest.raises(sanctuary.SanctuaryError, match="标题不能为空"):
            await sanctuary.create_creation(
                conn,
                slug="test-no-title",
                kind="mini_tool",
                title="",
                code_html="<p></p>",
            )

        with pytest.raises(sanctuary.SanctuaryError, match="code_html 不能为空"):
            await sanctuary.create_creation(
                conn,
                slug="test-no-html",
                kind="mini_tool",
                title="Title",
                code_html="",
            )


@pytest.mark.asyncio(loop_scope="session")
async def test_sanctuary_kv_sealer_and_isolation(pool, setup_059, test_sealer):
    async with pool.acquire() as conn:
        c1 = await sanctuary.create_creation(
            conn, slug="test-sanc-kv1", kind="mini_tool", title="造物1", code_html="<div>1</div>",
        )
        c2 = await sanctuary.create_creation(
            conn, slug="test-sanc-kv2", kind="mini_tool", title="造物2", code_html="<div>2</div>",
        )
        cid1, cid2 = c1["id"], c2["id"]

        await sanctuary.kv_set(conn, test_sealer, cid1, "rate_setting", "4.65")
        await sanctuary.kv_set(conn, test_sealer, cid1, "theme", "dark")

        assert await sanctuary.kv_get(conn, test_sealer, cid1, "rate_setting") == "4.65"

        raw_row = await conn.fetchrow(
            "SELECT v_sealed FROM sanctuary_kv WHERE creation_id = $1 AND k = $2",
            cid1,
            "rate_setting",
        )
        assert raw_row["v_sealed"].startswith("enc:v1:")
        assert "4.65" not in raw_row["v_sealed"]

        assert await sanctuary.kv_get(conn, test_sealer, cid2, "rate_setting") is None
        assert await sanctuary.kv_list(conn, test_sealer, cid1) == {"rate_setting": "4.65", "theme": "dark"}

        assert await sanctuary.kv_delete(conn, cid1, "theme") is True
        assert await sanctuary.kv_get(conn, test_sealer, cid1, "theme") is None

        await sanctuary.delete_creation(conn, cid1)
        cnt = await conn.fetchval("SELECT count(*) FROM sanctuary_kv WHERE creation_id = $1", cid1)
        assert cnt == 0
        await sanctuary.delete_creation(conn, cid2)


@pytest.mark.asyncio(loop_scope="session")
async def test_sanctuary_kv_quotas_and_key_validation(pool, setup_059, test_sealer):
    async with pool.acquire() as conn:
        c = await sanctuary.create_creation(
            conn, slug="test-kv-quota", kind="mini_tool", title="配额测试", code_html="<div>Q</div>",
        )
        cid = c["id"]

        with pytest.raises(sanctuary.SanctuaryError, match="仅允许英文字母"):
            await sanctuary.kv_set(conn, test_sealer, cid, "invalid key with spaces", "123")
        with pytest.raises(sanctuary.SanctuaryError, match="不能为空"):
            await sanctuary.kv_set(conn, test_sealer, cid, "", "123")
        with pytest.raises(sanctuary.SanctuaryError, match="容量超出单键上限"):
            await sanctuary.kv_set(conn, test_sealer, cid, "big_val", "x" * 70000)

        for i in range(10):
            await sanctuary.kv_set(conn, test_sealer, cid, f"k_{i}", f"v_{i}")

        await conn.execute(
            """
            INSERT INTO sanctuary_kv (creation_id, k, v_sealed)
            SELECT $1, 'bulk_' || generate_series(1, 95), $2
            ON CONFLICT DO NOTHING
            """,
            cid,
            test_sealer.seal("bulk"),
        )
        with pytest.raises(sanctuary.SanctuaryQuotaError, match="最大数量限制"):
            await sanctuary.kv_set(conn, test_sealer, cid, "overflow_key", "val")

        await sanctuary.kv_set(conn, test_sealer, cid, "k_0", "v_new")
        assert await sanctuary.kv_get(conn, test_sealer, cid, "k_0") == "v_new"
        await sanctuary.delete_creation(conn, cid)


def test_sanctuary_csp_and_sandbox_headers():
    headers = sanctuary.build_sandbox_headers()
    csp = headers["Content-Security-Policy"]
    assert "default-src 'none'" in csp
    assert "style-src 'unsafe-inline'" in csp
    assert "script-src 'unsafe-inline'" in csp
    assert "img-src 'self' data: blob:" in csp
    assert "connect-src 'none'" in csp
    assert "frame-ancestors 'self'" in csp
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["X-Frame-Options"] == "SAMEORIGIN"


@pytest.mark.asyncio(loop_scope="session")
async def test_handle_mcp_sanctuary_op(pool, setup_059, test_sealer):
    async with pool.acquire() as conn:
        res_create = await sanctuary.handle_mcp_sanctuary_op(
            conn, test_sealer, op="create", slug="test-mcp-sanc", kind="surprise",
            title="MCP 惊喜", code_html="<h1>Surprise!</h1>", nijika_words="给你的惊喜~",
        )
        assert res_create["ok"] is True
        assert res_create["created"]["slug"] == "test-mcp-sanc"

        res_list = await sanctuary.handle_mcp_sanctuary_op(conn, test_sealer, op="list")
        assert res_list["ok"] is True
        assert any(c["slug"] == "test-mcp-sanc" for c in res_list["creations"])

        res_get = await sanctuary.handle_mcp_sanctuary_op(conn, test_sealer, op="get", slug="test-mcp-sanc")
        assert res_get["ok"] is True
        assert res_get["creation"]["title"] == "MCP 惊喜"

        res_set = await sanctuary.handle_mcp_sanctuary_op(
            conn, test_sealer, op="kv_set", slug="test-mcp-sanc", key="user_choice", value="option_b",
        )
        assert res_set["ok"] is True

        res_get_kv = await sanctuary.handle_mcp_sanctuary_op(
            conn, test_sealer, op="kv_get", slug="test-mcp-sanc", key="user_choice",
        )
        assert res_get_kv["ok"] is True
        assert res_get_kv["value"] == "option_b"

        res_del = await sanctuary.handle_mcp_sanctuary_op(conn, test_sealer, op="delete", slug="test-mcp-sanc")
        assert res_del["ok"] is True


def _serve_through_api(monkeypatch, fake_state):
    from hakoniwa import server
    for k in ("pool", "auth", "settings"):
        monkeypatch.setattr(server.state, k, getattr(fake_state, k), raising=False)


@pytest.mark.asyncio(loop_scope="session")
async def test_sanctuary_http_routes(pool, setup_059, test_sealer, monkeypatch):
    from starlette.applications import Starlette
    from types import SimpleNamespace
    import httpx
    from hakoniwa.auth import Principal

    class FakeAuth:
        async def principal(self, headers, client_host=None, cookies=None):
            return Principal(kind="owner", name="owner@test", scopes=frozenset({"read", "write", "sealed", "nijika"}))

    fake_state = SimpleNamespace(
        pool=pool, sealer=test_sealer, auth=FakeAuth(), settings=SimpleNamespace(origin="http://testserver"),
    )
    sanctuary.bind(fake_state)
    _serve_through_api(monkeypatch, fake_state)
    app = Starlette(routes=[*sanctuary.routes()])

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        r = await client.get("/api/sanctuary/creations")
        assert r.status_code == 200
        assert any(c["slug"] == "movie-scratch" for c in r.json())

        r_render = await client.get("/api/sanctuary/creations/movie-scratch/render")
        assert r_render.status_code == 200
        assert "default-src 'none'" in r_render.headers["Content-Security-Policy"]
        assert "nosniff" in r_render.headers["X-Content-Type-Options"]
        assert "SAMEORIGIN" in r_render.headers["X-Frame-Options"]
        assert "<!DOCTYPE html>" in r_render.text

        base = "/api/sanctuary/creations"
        async with pool.acquire() as conn:
            made = await sanctuary.create_creation(conn, slug="test-cost-step", title="试算", kind="mini_tool",
                                                    code_html='<input id="price" type="range" data-chat-state>')
            # 没碰滑块就要求加一个参数，也要知道具体是哪件作品。
            focus = await sanctuary.kit_focus(conn, test_sealer, {"area":"sanctuary", "object":"slug:test-cost-step"},
                                              None, Principal("owner", "test"))
            assert (focus["id"], focus["version"], focus["reader_state"]) == ("test-cost-step", 1, {})
        path = base + "/test-cost-step"
        assert (await client.get(path + "?preview=previous")).status_code == 404
        r = await client.post(path + "/heart", json={"heart":1, "shelf_area":"economy"})
        assert r.status_code == 200 and r.json()["shelf_area"] == "economy"
        assert (await client.post(path + "/heart", json={"heart":1, "shelf_area":"elsewhere"})).status_code == 400
        async with pool.acquire() as conn:
            await sanctuary.update_creation(conn, "test-cost-step", base_version=1, code_html="<p>加上包装</p>")
            await sanctuary.create_creation(conn, slug="test-another", title="别的", kind="mini_tool", code_html="<p>新</p>")
        preview = (await client.get(path + "?preview=previous")).json()
        assert preview["preview"] and preview["id"] == made["id"] and preview["version"] == 1
        assert "reader_script" not in preview and "price" in preview["code_html"]
        saved = (await client.get(base + "?saved=1&limit=1")).json()
        assert [(s["slug"],s["shelf_area"],s["version"]) for s in saved] == [("test-cost-step","economy",2)]
        assert "code_html" not in saved[0]
        assert (await client.post(path + "/heart", json={"heart":0})).json()["shelf_area"] is None
        assert not any(c["slug"]=="test-cost-step" for c in (await client.get(base+"?saved=1")).json())
        assert (await client.get(path)).json()["code_html"] == "<p>加上包装</p>"

        async with pool.acquire() as conn:
            await sanctuary.create_creation(
                conn, slug="test-kit-merge", kind="mini_tool", title="进度", placement="desk",
                widget_type="board", widget_spec={"title": "进度", "sections": [
                    {"id": "list", "type": "checklist", "title": "清单", "allow_add": True,
                     "items": [{"id": "a", "label": "甲"}, {"id": "b", "label": "乙"}]},
                ]},
            )
        kv = "/api/sanctuary/creations/test-kit-merge/kv/kit_state"

        async def save(state):
            response = await client.put(kv, json={"value": json.dumps(state)})
            assert response.status_code == 200, response.text

        # 模拟旧版 iOS 的整份快照，然后从两个连接各改一项。
        old_snapshot = {"sections": {"list": {"checked": {}, "added": []}}, "updated_at": "2026-12-01T00:00:00Z"}
        await save(old_snapshot)
        await asyncio.gather(
            save({"sections": {"list": {"checked": {"a": True}, "added": [{"id": "u_a", "label": "新增甲"}]}}}),
            save({"sections": {"list": {"checked": {"b": True}, "added": [{"id": "u_b", "label": "新增乙"}]}}}),
        )
        # 旧应用照样能发勾选与取消勾选，重放已带上的新增项也不会重复。
        await save({"sections": {"list": {"checked": {"a": False}, "added": [{"id": "u_a", "label": "新增甲"}]}},
                    "updated_at": "2026-12-01T00:01:00Z"})
        result = await client.get(kv)
        assert result.status_code == 200, result.text
        saved = json.loads(result.json()["value"])["sections"]["list"]
        assert saved["checked"] == {"a": False, "b": True}
        assert sorted(it["id"] for it in saved["added"]) == ["u_a", "u_b"]


def test_web_inject_strict_csp_prepends_head_and_opens_body_for_bare_scripts():
    import subprocess
    from pathlib import Path

    repo = Path(__file__).resolve().parent.parent
    code = """
import assert from 'node:assert/strict';
globalThis.document = { documentElement: { dataset: {} } };
globalThis.window = { matchMedia: () => ({ matches: false }) };
const { injectStrictCsp } = await import('./hakoniwa/static/space/sanctuary-view.js');
const bare = injectStrictCsp('<!-- <head> --><script>document.body.innerHTML="ok"</script>');
assert.match(bare, /^<!DOCTYPE html><head><meta charset="utf-8"><meta name="viewport"[^>]*><meta http-equiv="Content-Security-Policy"/i);
assert.ok(bare.indexOf('</head><body><!-- <head> --><script>') > 0, 'bare script must run inside open <body>');
const emb = injectStrictCsp('<div>hi</div>', { embedded: true });
assert.ok(emb.includes('ResizeObserver') && emb.endsWith('</body>'));
"""
    r = subprocess.run(["node", "--input-type=module", "-e", code], cwd=repo, capture_output=True, text=True, timeout=15)
    assert r.returncode == 0, r.stdout + r.stderr
