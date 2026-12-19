"""管家对你的理解（2026-11-07 自主开发）：看得见、改得了。
你写的、改过的管家笔记以你的为准，管家不能覆盖也不能删，给管家看时标明；年轮身份层的事实可以在「人生」里直接改（写一条用户决定取代它）。"""

from __future__ import annotations

import httpx
import pytest

from fakes import FakeNenrin
from test_butler import FakeLLM, make_brain


@pytest.mark.asyncio(loop_scope="session")
async def test_user_written_notes_win_over_the_butler(pool, clean, settings):
    from types import SimpleNamespace
    from hakoniwa import nijika_mcp
    brain, _ = await make_brain(pool, settings, FakeLLM())
    async with pool.acquire() as c:
        await c.execute("INSERT INTO butler_notes(key, body, by_user) VALUES ('pref:brief', $1, true)", brain.sealer.seal("早报不超过 300 字"))
    st = SimpleNamespace(pool=pool, sealer=brain.sealer, settings=settings, brain=brain)
    r1 = await nijika_mcp._mcp_note_write(st, "pref:brief", "用户喜欢长早报")
    r2 = await nijika_mcp._mcp_note_write(st, "pref:brief", "")
    assert not r1["ok"] and "以用户的为准" in r1["error"]
    assert not r2["ok"] and "以用户的为准" in r2["error"]
    async with pool.acquire() as c:
        assert brain.sealer.open(await c.fetchval("SELECT body FROM butler_notes WHERE key='pref:brief'")) == "早报不超过 300 字"


@pytest.mark.asyncio(loop_scope="session")
async def test_understanding_endpoints(pool, clean, settings, monkeypatch):
    from starlette.testclient import TestClient
    from hakoniwa import nenrin, server
    fake = FakeNenrin()
    fake.identity = [{"id": 971, "text": "回答语言：用户要求始终用中文回答。", "evidence_date": "2026-10-31", "version": 1},
                     {"id": 980, "text": "别处的一条", "evidence_date": "2026-10-30", "version": 1}]
    fake.known_projects.add("用户画像与偏好")
    fake.profile = [{"id": 971, "version": 1, "project": "用户画像与偏好", "category": "decision", "text": "回答语言：用户要求始终用中文回答。"}]
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        u = tc.get("/api/understanding").json()
        assert [(f["id"], f["correctable"], f["category"]) for f in u["identity"]] == [(971, True, "decision"), (980, False, None)]
        assert "feedback" in u and u["identity_error"] == ""
        # 2026-11-10：三处理解一次给全（虹夏的理解、思考层、年轮身份层），网页放同一页
        assert u["portrait"]["items"] == [] and u["portrait"]["facets"]["drive"]["can_share"] is True and u["portrait"]["facets"]["puzzle"]["can_share"] is False
        assert u["insight"] == {"enabled": False, "sketch": "", "models": []}
        r = tc.post("/api/understanding/identity/971", json={"text": "回答语言：中文为主，代码和报错原文保留。", "version": 1})
        assert r.status_code == 200 and r.json()["fact"]
        w = fake.writes[-1]
        assert w["supersedes"] == 971 and w["source_kind"] == "user_decision" and w["source_quote"] == "回答语言：中文为主，代码和报错原文保留。" and w["project"] == "用户画像与偏好" and w["category"] == "decision"
        assert tc.post("/api/understanding/identity/980", json={"text": "x", "version": 1}).status_code == 404   # 不在画像项目里：不让在这儿改
        assert tc.post("/api/butler/notes/user:202611072300", json={"body": "我晚上 11 点后不看消息"}).status_code == 200
        assert tc.post("/api/butler/notes/Bad Key", json={"body": "x"}).status_code == 400
        notes = tc.get("/api/butler/notes").json()["notes"]
        assert notes[0]["key"] == "user:202611072300" and notes[0]["by_user"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_repeated_portrait_correction_edits_only_the_current_words(pool, clean, settings, monkeypatch):
    from starlette.testclient import TestClient
    from hakoniwa import nenrin, portrait, server
    from hakoniwa.seal import Sealer
    from zoneinfo import ZoneInfo
    from datetime import datetime

    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    sealer = Sealer(settings.seal_key.get_secret_value())
    old = "合成偏好：雨天只听钢琴"
    first = "合成偏好：雨天我选木吉他"
    latest = "合成偏好：下雨时我选木吉他，晴天不限"
    async with pool.acquire() as c:
        original = await c.fetchval("INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on) VALUES ('want', $1, $2, 'confirmed', CURRENT_DATE, CURRENT_DATE) RETURNING id",
                                    sealer.seal(old), sealer.seal("[]"))
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        assert tc.post(f"/api/portrait/{original}", json={"verdict": "correct", "words": first}).status_code == 200
        edited, = tc.get("/api/understanding").json()["portrait"]["items"]
        assert edited["text"] == first and not edited["share"] and not edited["in_nenrin"]
        assert tc.get("/api/portrait").json()["items"] == [edited]
        assert tc.post(f"/api/portrait/{edited['id']}", json={"verdict": "correct", "words": latest}).status_code == 200
        viewed, = tc.get("/api/understanding").json()["portrait"]["items"]
        assert viewed["id"] != edited["id"] and viewed["text"] == latest and not viewed["share"]
        assert tc.post(f"/api/portrait/{edited['id']}", json={"verdict": "correct", "words": "迟到的错误版本"}).status_code == 400
    async with pool.acquire() as c:
        rows = await c.fetch("SELECT id, status, text, corrects_id FROM portrait_items ORDER BY id")
        assert [(r["status"], sealer.open(r["text"]), r["corrects_id"]) for r in rows] == [
            ("corrected", old, None), ("corrected", first, original), ("confirmed", latest, edited["id"]),
        ]
        # 不把模型侧的「不要沿用旧判断」保护从下一轮上下文删掉；只更换本人编辑面的展示值。
        block = await portrait.block(c, sealer, datetime.now(ZoneInfo("Asia/Tokyo")).date())
        assert f"纠正了旧判断「{first}」" in block and f"当时他说：「{latest}」" in block


@pytest.mark.asyncio(loop_scope="session")
async def test_insight_full_text_is_readable_by_the_owner_only(pool, clean, settings, monkeypatch):
    """合并页面点开一份洞察看全文（2026-11-10）：只有本人登录能读，key 再大也不行；不认识的编号、思考层没开、读不到各有说法。"""
    from starlette.testclient import TestClient
    from hakoniwa import insight, server
    from hakoniwa.auth import create_key
    from test_insight import FakeHindsight
    hs = FakeHindsight()
    hs.models = {"mainline": {"id": "mainline", "name": "人生主线", "source_query": "主线是什么", "content": "## 主线\n人生系统本身成了隐形主线",
                              "last_refreshed_at": "2026-11-08T00:00:00+00:00", "is_stale": True}}
    real = insight.client
    monkeypatch.setattr(insight, "client", lambda s, transport=None, timeout=60.0: real(s, httpx.MockTransport(hs.handler), timeout))
    async with pool.acquire() as c:
        key = await create_key(c, "agent-k", ["read", "write", "sealed"])
    on = settings.model_copy(update={"dev_owner": True, "insight_url": "http://hs.test"})
    with TestClient(server.build_app(on), client=("127.0.0.1", 5000)) as tc:
        assert tc.get("/api/understanding/insight/mainline", headers={"Authorization": f"Bearer {key}"}).status_code == 403
        m = tc.get("/api/understanding/insight/mainline").json()
        assert m == {"id": "mainline", "name": "人生主线", "question": "主线是什么", "content": "## 主线\n人生系统本身成了隐形主线",
                     "refreshed_at": "2026-11-08T00:00:00+00:00", "stale": True}
        assert tc.get("/api/understanding/insight/nope").status_code == 404          # 不在六份加速写里的不转给思考层
        assert tc.get("/api/understanding/insight/people").status_code == 502        # 认识但思考层那边读不到：不当成空白
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        assert tc.get("/api/understanding/insight/mainline").status_code == 409       # 思考层没开


def test_understanding_is_wired_into_settings():
    """「理解与规则」原生收口在设置页（space/settings-understanding.js）：查 /api/understanding、支持就地修改身份层事实与观察笔记。"""
    from pathlib import Path
    from hakoniwa import server
    static = Path(server.__file__).parent / "static"
    settings_js = (static / "space" / "settings-understanding.js").read_text(encoding="utf-8")
    for path in ("'/api/understanding'", "`/api/understanding/identity/${f.id}`", "'/api/butler/notes'"):
        assert path in settings_js, path
