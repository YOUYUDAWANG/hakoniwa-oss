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
# 在 UTC 的 OCI 上（合并上线前的检查在那跑）每天 0 点到 9 点会差一天。
TODAY = datetime.now(ZoneInfo("Asia/Tokyo")).date()


def test_seal_roundtrip_and_refuses_without_key():
    s = Sealer(new_key())
    box = s.seal("和华维约了下周三")
    assert box.startswith("enc:v1:") and "华维" not in box and s.open(box) == "和华维约了下周三"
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
        p = await domains.create(c, domains.COLLECTIONS["people"], {"name": "华维", "relation": "合伙人", "contact": "微信 hw-01", "note": "公司代表"}, sealer, "owner:test", "web")
        raw = await c.fetchrow("SELECT name, contact, note FROM people WHERE id=$1", p["id"])
        assert raw["name"] == "华维" and raw["contact"].startswith("enc:v1:") and "hw-01" not in raw["contact"]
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
        p = tc.post("/api/c/people", json={"name": "华维", "contact": "微信 hw-01"}, headers=H(butler)).json()["item"]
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


# ---------- 约定的兑现时刻（迁移 209） ----------

async def _stored(c, pid: int):
    return await c.fetchrow("SELECT done, completed_at, updated_at FROM promises WHERE id=$1", pid)


@pytest.mark.asyncio(loop_scope="session")
async def test_promise_completed_at_follows_done_and_never_backfills(pool, clean, settings):
    """兑现时刻只在「做到了」从否变成是的那一刻记下；改回去就清掉；本来就是做到的不动。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    P = domains.COLLECTIONS["promises"]
    async with pool.acquire() as c:
        who = await domains.create(c, domains.COLLECTIONS["people"], {"name": "华维"}, sealer, "owner:test", "web")
        base = {"person_id": who["id"], "what": "把相机还给他"}

        # 新建时还没做到：没有兑现时刻
        p = await domains.create(c, P, base, sealer, "owner:test", "web")
        assert p["done"] is False and p["completed_at"] is None and (await _stored(c, p["id"]))["completed_at"] is None

        # 没做到 → 做到：记下现在
        done = await domains.update(c, P, p["id"], {"done": True}, sealer, actor="owner:test")
        row = await _stored(c, p["id"])
        assert done["done"] is True and done["completed_at"] is not None
        assert row["completed_at"] is not None and row["completed_at"] == datetime.fromisoformat(done["completed_at"])
        first = row["completed_at"]

        # 已经做到，再传一遍做到了：原样保留，不刷成现在
        again = await domains.update(c, P, p["id"], {"done": True}, sealer, actor="owner:test")
        assert datetime.fromisoformat(again["completed_at"]) == first

        # 已经做到，只改别的字段：兑现时刻不动
        edited = await domains.update(c, P, p["id"], {"what": "把相机和镜头都还给他"}, sealer, actor="owner:test")
        assert datetime.fromisoformat(edited["completed_at"]) == first

        # 做到 → 没做到（点错了要撤销）：兑现时刻清掉
        undone = await domains.update(c, P, p["id"], {"done": False}, sealer, actor="owner:test")
        assert undone["done"] is False and undone["completed_at"] is None and (await _stored(c, p["id"]))["completed_at"] is None

        # 再做到：记下新的时刻
        redone = await domains.update(c, P, p["id"], {"done": True}, sealer, actor="owner:test")
        assert datetime.fromisoformat(redone["completed_at"]) > first

        # 新建时就已经做到了：兑现时刻就是现在
        born_done = await domains.create(c, P, base | {"done": True}, sealer, "owner:test", "web")
        assert born_done["completed_at"] is not None and (await _stored(c, born_done["id"]))["completed_at"] is not None

        # 历史上就标成做到的旧行（兑现时刻是空的）：改别的字段、再传一遍做到了，都不许拿现在去补
        await c.execute("UPDATE promises SET completed_at=NULL, updated_at=now() - interval '30 days' WHERE id=$1", born_done["id"])
        kept = await domains.update(c, P, born_done["id"], {"done": True}, sealer, actor="owner:test")
        assert kept["done"] is True and kept["completed_at"] is None
        kept = await domains.update(c, P, born_done["id"], {"due": "2027-01-01"}, sealer, actor="owner:test")
        assert kept["completed_at"] is None and (await _stored(c, born_done["id"]))["completed_at"] is None

        # 各个读取入口都带得出兑现时刻
        one = await domains.get(c, P, p["id"], sealer)
        assert one["completed_at"] == redone["completed_at"]
        assert [x["completed_at"] for x in await domains.list_items(c, P, sealer, where={"person_id": who["id"]})].count(redone["completed_at"]) == 1
        dossier = await domains.person_dossier(c, None, sealer, who["id"])
        assert {x["id"]: x["completed_at"] for x in dossier["promises"]}[p["id"]] == redone["completed_at"]

        # 删了再恢复：兑现时刻跟着回来
        assert await domains.delete(c, P, p["id"], actor="owner:test")
        back = await domains.restore(c, P, p["id"], sealer)
        assert back["completed_at"] == redone["completed_at"]


@pytest.mark.asyncio(loop_scope="session")
async def test_promise_done_from_every_entry_point_records_completed_at(pool, clean, settings):
    """网页、MCP、卡片、提议这几个入口改「做到了」都经 domains.update，兑现时刻都记下。"""
    from hakoniwa.auth import Principal
    from hakoniwa.person_actions import ActionContext, PERSON_DONE_PROMISE
    sealer = Sealer(settings.seal_key.get_secret_value())
    P = domains.COLLECTIONS["promises"]
    async with pool.acquire() as c:
        who = await domains.create(c, domains.COLLECTIONS["people"], {"name": "佐藤"}, sealer, "owner:test", "web")
        ids = [(await domains.create(c, P, {"person_id": who["id"], "what": f"第 {i} 件事"}, sealer, "owner:test", "web"))["id"] for i in range(4)]
        for caller, pid in zip(("ui", "mcp", "card", "offer"), ids):
            res = await PERSON_DONE_PROMISE.run(c, ActionContext(caller=caller, principal=Principal(kind="owner", name="test"), today=TODAY, sealer=sealer),
                                                {"promise_id": pid, "done": True})
            assert res.data["promise"]["completed_at"] is not None, caller
        assert [r["completed_at"] is not None for r in await c.fetch("SELECT completed_at FROM promises WHERE id = ANY($1::bigint[]) ORDER BY id", ids)] == [True] * 4
