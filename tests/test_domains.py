"""各领域：封存列加密落库、校验、作用域、汇总、目标同步到年轮。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import SecretStr
from starlette.testclient import TestClient

from hakoniwa import domains, nenrin, server
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer, SealError, new_key

from fakes import FakeNenrin

# 库连接按东京时间（db.create_pool），记录默认日期 CURRENT_DATE 是东京的今天。用机器本地的 date.today() 的话，
# 在 UTC 的 cloud_server 上（合并上线前的检查在那跑）每天 0 点到 9 点会差一天。
TODAY = datetime.now(ZoneInfo("Asia/Tokyo")).date()


def test_seal_roundtrip_and_refuses_without_key():
    s = Sealer(new_key())
    box = s.seal("和示例联系人约了下周三")
    assert box.startswith("enc:v1:") and "示例联系人" not in box and s.open(box) == "和示例联系人约了下周三"
    assert s.seal("") == "" and s.open("明文旧数据") == "明文旧数据"
    with pytest.raises(SealError):
        Sealer("").seal("x")
    with pytest.raises(Exception):
        Sealer(new_key()).open(box)  # 换了密钥读不出来


def test_coerce_rejects_bad_values():
    g = domains.COLLECTIONS["goals"]
    with pytest.raises(domains.Invalid):
        domains.coerce(g.field("status"), "差不多")
    with pytest.raises(domains.Invalid):
        domains.coerce(g.field("target_date"), "2026/12/01")
    with pytest.raises(domains.Invalid):
        domains.coerce(g.field("progress"), 120)
    assert domains.coerce(g.field("target_date"), "2027-07-05") == date(2027, 7, 5)


@pytest.mark.asyncio(loop_scope="session")
async def test_sealed_columns_are_ciphertext_in_the_database(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        p = await domains.create(c, domains.COLLECTIONS["people"], {"name": "示例联系人", "relation": "合伙人", "contact": "微信 hw-01", "note": "公司代表"}, sealer, "owner:test", "web")
        raw = await c.fetchrow("SELECT name, contact, note FROM people WHERE id=$1", p["id"])
        assert raw["name"] == "示例联系人" and raw["contact"].startswith("enc:v1:") and "hw-01" not in raw["contact"]
        assert p["contact"] == "微信 hw-01"
        with pytest.raises(domains.Invalid):
            await domains.create(c, domains.COLLECTIONS["people"], {"name": "x", "address": "某某路 1 号"}, sealer, "owner:test", "web")  # 没有住址字段
        with pytest.raises(domains.Invalid):
            await domains.list_items(c, domains.COLLECTIONS["people"], sealer, where={"contact": "微信 hw-01"})  # 封存字段不能筛


@pytest.mark.asyncio(loop_scope="session")
async def test_digests(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    P = domains.COLLECTIONS
    async with pool.acquire() as c:
        a = await domains.create(c, P["people"], {"name": "肥", "every_days": 14, "birthday": (TODAY + timedelta(days=3)).strftime("%m-%d")}, sealer, "t", "web")
        b = await domains.create(c, P["people"], {"name": "阿明的老师", "every_days": 30}, sealer, "t", "web")
        await domains.create(c, P["interactions"], {"person_id": b["id"], "on_date": (TODAY - timedelta(days=5)).isoformat(), "summary": "聊了论文"}, sealer, "t", "web")
        await domains.create(c, P["promises"], {"person_id": a["id"], "what": "借他相机", "due": (TODAY + timedelta(days=1)).isoformat()}, sealer, "t", "web")
        g = await domains.create(c, P["goals"], {"title": "日语 N1", "target_date": (TODAY + timedelta(days=10)).isoformat(), "progress": 40}, sealer, "t", "web")
        await domains.create(c, P["health_records"], {"title": "年度体检", "next_due": (TODAY + timedelta(days=9)).isoformat()}, sealer, "t", "web")
        await domains.create(c, P["health_metrics"], {"kind": "体重", "value": "61.5", "unit": "kg"}, sealer, "t", "web")
        people = await domains.people_digest(c, sealer, TODAY)
        goals = await domains.goals_digest(c, TODAY)
        health = await domains.health_digest(c, TODAY)
    assert [p["name"] for p in people["due"]] == ["肥"]  # 老师 5 天前聊过，没到 30 天
    assert people["birthdays"][0]["name"] == "肥" and people["birthdays"][0]["in_days"] == 3
    assert people["birthday_unknown"] == 1   # 老师没记生日：页面要能说出「1 人没记生日」，不是干巴巴的 0
    assert people["promises"][0]["what"] == "借他相机" and people["promises"][0]["in_days"] == 1
    assert goals[0]["title"] == "日语 N1" and not goals[0]["stuck"] and goals[0]["record_missing"] and goals[0]["days_left"] == 10 and goals[0]["id"] == g["id"]
    assert health["due"][0]["title"] == "年度体检" and health["latest"][0] == {"kind": "体重", "value": 61.5, "unit": "kg", "on_date": TODAY.isoformat()}


@pytest.fixture
def app(settings, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    return server.build_app(settings), fake


@pytest.mark.asyncio(loop_scope="session")
async def test_api_scopes_and_goal_sync(pool, clean, settings, app):
    app_, fake = app
    async with pool.acquire() as c:
        reader = await create_key(c, "reader", ["read"])
        writer = await create_key(c, "agent", ["read", "write"])
        butler = await create_key(c, "butler", ["read", "write", "sealed"])
    H = lambda k: {"Authorization": f"Bearer {k}"}  # noqa: E731
    with TestClient(app_) as tc:
        assert tc.get("/api/c/people", headers=H(reader)).status_code == 403  # 封存
        assert tc.post("/api/c/goals", json={"title": "x"}, headers=H(reader)).status_code == 403  # 只读
        assert {c["name"] for c in tc.get("/api/schema", headers=H(reader)).json()["collections"]} == {"goals", "goal_logs", "life_events", "quotas", "excerpts"}
        assert tc.post("/api/c/goals", json={"title": "日语 N1", "status": "随便"}, headers=H(writer)).status_code == 400
        assert tc.get("/api/c/nope", headers=H(reader)).status_code == 400
        r = tc.post("/api/c/goals", json={"title": "日语 N1", "measure": "N1 合格", "target_date": "2027-07-05"}, headers=H(writer))
        assert r.status_code == 200, r.text
        gid = r.json()["item"]["id"]
        first, second = fake.writes[0], fake.writes[1]
        assert first["project"] == "学习和目标" and "new_project" not in first and second.get("new_project") is True  # 项目不存在时补建
        assert second["source_kind"] == "agent_report" and "N1 合格" in second["text"] and "2027-07-05" in second["text"]
        r = tc.post(f"/api/c/goals/{gid}", json={"progress": 30}, headers=H(writer))
        assert r.status_code == 200 and len(fake.writes) == 2  # 只改进度不写年轮
        tc.post(f"/api/c/goals/{gid}", json={"status": "完成"}, headers=H(writer))
        assert fake.writes[-1]["supersedes"] == 102 and fake.writes[-1]["expected_version"] == 1  # agent 取代的是它自己写的那条，年轮放行
        assert tc.get("/api/c/people", headers=H(butler)).status_code == 200
        p = tc.post("/api/c/people", json={"name": "示例联系人", "contact": "微信 hw-01"}, headers=H(butler)).json()["item"]
        assert tc.post(f"/api/c/people/{p['id']}/delete", json={}, headers=H(writer)).status_code == 403
        assert tc.post(f"/api/c/people/{p['id']}/delete", json={}, headers=H(butler)).json()["ok"]
        today = tc.get("/api/today", headers=H(butler)).json()
        assert "people_due" in today and "goals" in today
        assert "people_due" not in tc.get("/api/today", headers=H(writer)).json()  # 没 sealed 看不到人
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT nenrin_fact FROM goals WHERE id=$1", gid) == 103


@pytest.mark.asyncio(loop_scope="session")
async def test_owner_goal_without_quote_syncs_as_agent_report(pool, clean, settings, app):
    """本人在网页上建的目标没有当轮原话，年轮里记成 agent 报告；之后改状态取代的也是这份报告。"""
    app_, fake = app
    async with pool.acquire() as c:
        agent = await create_key(c, "agent2", ["read", "write"])
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        gid = tc.post("/api/c/goals", json={"title": "跑完半马"}, headers={"Origin": settings.origin}).json()["item"]["id"]
        assert fake.writes[-1]["source_kind"] == "agent_report" and "source_quote" not in fake.writes[-1]
        before = len(fake.writes)
        r = tc.post(f"/api/c/goals/{gid}", json={"status": "放弃"}, headers={"Authorization": f"Bearer {agent}"})
        assert r.status_code == 200 and r.json()["item"]["status"] == "放弃"
        assert fake.writes[-1]["source_kind"] == "agent_report" and fake.writes[-1]["supersedes"] == 100 + before
        assert "source_quote" not in fake.writes[-1]
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT nenrin_fact FROM goals WHERE id=$1", gid) == 100 + before + 1


@pytest.mark.asyncio(loop_scope="session")
async def test_without_seal_key_sealed_writes_are_refused(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as c:
        butler = await create_key(c, "butler2", ["read", "write", "sealed"])
    with TestClient(server.build_app(settings.model_copy(update={"seal_key": SecretStr("")}))) as tc:
        r = tc.post("/api/c/people", json={"name": "某人", "note": "要加密的"}, headers={"Authorization": f"Bearer {butler}"})
    assert r.status_code == 503
