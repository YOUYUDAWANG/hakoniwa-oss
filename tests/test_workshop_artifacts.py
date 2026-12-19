"""工坊产物页：校验、沙箱头、分组筛选，以及（有库时）按版本保存。"""

from __future__ import annotations

import base64
import io
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image

from hakoniwa import auth, data_sources, workshop_artifacts as wa
from hakoniwa.seal import Sealer


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), (200, 100, 50)).save(buf, format="PNG")
    return buf.getvalue()


def test_slug_rules():
    assert wa.normalize_slug(" Xiaoxia-Reading.v2 ") == "xiaoxia-reading.v2"
    for bad in ("", "-a", "a b", "中文", "a" * 81, "../x"):
        with pytest.raises(ValueError):
            wa.normalize_slug(bad)


def test_sniff_mime_trusts_bytes_not_declared_type():
    assert wa.sniff_mime("image", _png(), "image/jpeg") == "image/png"
    with pytest.raises(ValueError):
        wa.sniff_mime("image", b"<svg/>")
    with pytest.raises(ValueError):
        wa.sniff_mime("pdf", b"not a pdf")
    assert wa.sniff_mime("html", "<p>你好</p>".encode()) == "text/html"
    with pytest.raises(ValueError):
        wa.sniff_mime("html", b"\xff\xfe\x00")
    with pytest.raises(ValueError):
        wa.sniff_mime("exe", b"x")


def test_decode_content_needs_exactly_one_and_caps_size(monkeypatch):
    assert wa.decode_content({"content": "hi"}) == b"hi"
    assert wa.decode_content({"content_base64": base64.b64encode(b"\x00\x01").decode()}) == b"\x00\x01"
    for body in ({}, {"content": "a", "content_base64": "YQ=="}, {"content": ""}, {"content_base64": "%%%"}):
        with pytest.raises(ValueError):
            wa.decode_content(body)
    monkeypatch.setattr(wa, "MAX_BYTES", 3)
    with pytest.raises(ValueError):
        wa.decode_content({"content": "abcd"})


def test_active_content_is_sandboxed_and_text_is_plain():
    h = wa.raw_headers("html", "text/html", "ab")
    assert h["Content-Security-Policy"].startswith("sandbox allow-scripts;")
    assert "allow-same-origin" not in h["Content-Security-Policy"]
    assert "default-src 'none'" in h["Content-Security-Policy"]
    assert h["X-Content-Type-Options"] == "nosniff"
    assert "Content-Security-Policy" in wa.raw_headers("svg", "image/svg+xml", "ab")
    assert "Content-Security-Policy" not in wa.raw_headers("image", "image/png", "ab")
    assert wa.raw_headers("markdown", "text/markdown", "ab")["Content-Type"] == "text/plain; charset=utf-8"


def _it(i, project, thread, minutes, kind="html", title="t"):
    return {"id": i, "slug": f"s{i}", "title": title, "kind": kind, "project": project, "thread_id": thread,
            "updated_at": (datetime(2026, 12, 13, tzinfo=timezone.utc) + timedelta(minutes=minutes)).isoformat()}


def test_group_and_filter():
    items = [_it(1, "箱庭", "t1", 1), _it(2, "箱庭", "t2", 5), _it(3, "", "t1", 3, kind="image", title="曲绘")]
    groups = wa.group_items(items, "project")
    assert [g["key"] for g in groups] == ["箱庭", ""]
    assert [r["id"] for r in groups[0]["items"]] == [2, 1]
    assert groups[1]["label"] == "没写项目"
    by_thread = wa.group_items(items, "thread")
    assert [g["key"] for g in by_thread] == ["t2", "t1"]
    assert [r["id"] for r in wa.filter_items(items, q="曲绘")] == [3]
    assert [r["id"] for r in wa.filter_items(items, kind="html", thread_id="t1")] == [1]


def test_publish_gate_is_write_or_nijika():
    assert auth.allows(frozenset({"write"}), "artifact_publish")
    assert auth.allows(frozenset({"nijika"}), "artifact_publish")
    assert not auth.allows(frozenset({"read", "sealed"}), "artifact_publish")
    paths = {(r.path, tuple(sorted(r.methods or ()))) for r in wa.routes()}
    assert ("/api/workshop/artifacts", ("POST",)) in paths
    assert any(p.endswith("/raw") for p, _ in paths)


@pytest.mark.asyncio(loop_scope="session")
async def test_publish_versions_dedupes_and_rejects_kind_change(pool, clean, settings, tmp_path: Path):
    sealer = Sealer(settings.seal_key.get_secret_value())
    bdir = str(tmp_path / "blobs")
    async with pool.acquire() as conn:
        a = await wa.publish(conn, sealer, slug="reading-plan", title="阅读计划", kind="html", data=b"<p>v1</p>",
                             actor="key:grokbot", project="箱庭", thread_id="t1", blob_dir=bdir)
        assert (a["version"], a["created"]) == (1, True)
        same = await wa.publish(conn, sealer, slug="reading-plan", title="阅读计划", kind="html", data=b"<p>v1</p>",
                                actor="key:grokbot", blob_dir=bdir)
        assert (same["version"], same["created"]) == (1, False)
        b = await wa.publish(conn, sealer, slug="reading-plan", title="阅读计划（改）", kind="html", data=b"<p>v2</p>",
                             actor="nijika", note="改了字号", blob_dir=bdir)
        assert b["version"] == 2
        source = data_sources.BY_KEY["workshop_artifacts"]
        assert source.not_for_her and not source.her
        assert await conn.fetchval(source.latest_sql) == await conn.fetchval(
            "SELECT created_at FROM workshop_artifact_versions WHERE artifact_id=$1 AND version=2", a["id"])
        with pytest.raises(ValueError):
            await wa.publish(conn, sealer, slug="reading-plan", title="x", kind="image", data=_png(), actor="x", blob_dir=bdir)

        stored = await conn.fetchval("SELECT title_sealed FROM workshop_artifacts WHERE id=$1", a["id"])
        assert "阅读计划" not in stored   # 标题加密存

        detail = await wa.get_item(conn, sealer, a["id"])
        assert detail["title"] == "阅读计划（改）" and detail["project"] == "箱庭" and detail["thread_id"] == "t1"
        assert [v["version"] for v in detail["versions"]] == [2, 1]
        assert detail["versions"][0]["note"] == "改了字号"

        kind, mime, _sha, data = await wa.read_version(conn, sealer, a["id"], 1, blob_dir=bdir)
        assert (kind, mime, data) == ("html", "text/html", b"<p>v1</p>")
        with pytest.raises(wa.ArtifactNotFound):
            await wa.read_version(conn, sealer, a["id"], 9, blob_dir=bdir)

        await wa.set_archived(conn, a["id"], True)
        assert await wa.list_items(conn, sealer) == []
        assert len(await wa.list_items(conn, sealer, include_archived=True)) == 1
        again = await wa.publish(conn, sealer, slug="reading-plan", title="阅读计划", kind="html", data=b"<p>v3</p>",
                                 actor="x", blob_dir=bdir)
        assert again["version"] == 3
        assert len(await wa.list_items(conn, sealer)) == 1   # 交了新版就回到列表
        with pytest.raises(wa.ArtifactNotFound):
            await wa.set_archived(conn, 999999, True)


class _Auth:
    def __init__(self, who):
        self.who = who

    async def principal(self, headers, client_host=None, cookies=None):
        return self.who


@pytest.mark.asyncio(loop_scope="session")
async def test_http_publish_then_owner_views_sandboxed(pool, clean, settings, monkeypatch, tmp_path: Path):
    from types import SimpleNamespace

    import httpx
    from starlette.applications import Starlette

    from hakoniwa import http_core
    from hakoniwa.auth import Principal

    sealer = Sealer(settings.seal_key.get_secret_value())
    fake_settings = SimpleNamespace(origin="http://testserver", blob_dir=str(tmp_path / "blobs"))
    for k, v in (("pool", pool), ("sealer", sealer), ("settings", fake_settings)):
        monkeypatch.setattr(http_core.state, k, v, raising=False)
    app = Starlette(routes=wa.routes())

    async def as_(who):
        monkeypatch.setattr(http_core.state, "auth", _Auth(who), raising=False)
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")

    async with await as_(Principal("key", "nijika", frozenset({"nijika"}))) as c:
        r = await c.post("/api/workshop/artifacts", json={"slug": "demo", "title": "演示页", "kind": "html",
                                                          "content": "<script>1</script>", "project": "箱庭"})
        assert r.status_code == 201, r.text
        aid = r.json()["id"]
        assert r.json()["view_path"] == f"/api/workshop/artifacts/{aid}/versions/1/raw"
        assert (await c.get("/api/workshop/artifacts")).status_code == 403          # 交得进，看不了
    async with await as_(Principal("key", "reader", frozenset({"read", "sealed"}))) as c:
        r = await c.post("/api/workshop/artifacts", json={"slug": "x", "title": "x", "kind": "text", "content": "x"})
        assert r.status_code == 403
    async with await as_(Principal("owner", "owner", frozenset(auth.SCOPES))) as c:
        lst = (await c.get("/api/workshop/artifacts?group=project")).json()
        assert lst["count"] == 1 and lst["groups"][0]["label"] == "箱庭" and lst["sampled_at"]
        raw = await c.get(f"/api/workshop/artifacts/{aid}/versions/1/raw")
        assert raw.status_code == 200 and raw.content == b"<script>1</script>"
        assert raw.headers["content-security-policy"].startswith("sandbox allow-scripts;")
        assert raw.headers["x-content-type-options"] == "nosniff"
        assert (await c.get(f"/api/workshop/artifacts/{aid}/versions/5/raw")).status_code == 404
