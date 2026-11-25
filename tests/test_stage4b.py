"""阶段 4-2 到 4-4（2026-11-08）：行历史与删除可恢复、乐观锁、事务；经历关联人、流水关联人；搜索不再只看最近 300 条。"""

from __future__ import annotations

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import domains, nenrin, server
from hakoniwa.auth import create_key
from hakoniwa.nenrin import NenrinClient
from hakoniwa.seal import Sealer

from fakes import FakeNenrin


@pytest.mark.asyncio(loop_scope="session")
async def test_history_conflict_and_restore(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    J = domains.COLLECTIONS["journal"]
    async with pool.acquire() as c:
        j = await domains.create(c, J, {"on_date": "2026-11-01", "body": "第一版", "tags": "a"}, sealer, "owner:test", "web")
        seen = j["updated_at"]
        j2 = await domains.update(c, J, j["id"], {"body": "第二版"}, sealer, actor="owner:test", if_updated_at=seen)
        assert j2["body"] == "第二版"
        with pytest.raises(domains.Conflict):   # 拿着旧的 updated_at 再改：中间已经被改过
            await domains.update(c, J, j["id"], {"body": "第三版"}, sealer, actor="owner:test", if_updated_at=seen)
        await domains.update(c, J, j["id"], {"tags": "b"}, sealer, actor="butler")   # 不带就不校验
        h = await domains.history(c, J, j["id"], sealer)
        assert [x["op"] for x in h] == ["update", "update"] and h[-1]["before"]["body"] == "第一版" and h[0]["before"]["tags"] == "a" and h[0]["actor"] == "butler"
        assert (await c.fetchval("SELECT before->>'body' FROM row_history ORDER BY id LIMIT 1")).startswith("enc:v1:")   # 历史里封存列照密文存
        # 删掉再原样找回，编号不变、封存内容不变
        assert await domains.delete(c, J, j["id"], actor="owner:test")
        assert await domains.get(c, J, j["id"], sealer) is None
        back = await domains.restore(c, J, j["id"], sealer)
        assert back["id"] == j["id"] and back["body"] == "第二版" and back["tags"] == "b" and back["on_date"] == "2026-11-01"
        with pytest.raises(domains.Invalid):
            await domains.restore(c, J, j["id"], sealer)   # 还在，不用恢复
        with pytest.raises(domains.Invalid):
            await domains.restore(c, J, 999, sealer)
        # 恢复后新建不会撞编号
        j3 = await domains.create(c, J, {"on_date": "2026-11-02", "body": "又一篇"}, sealer, "owner:test", "web")
        assert j3["id"] > j["id"]


@pytest.mark.asyncio(loop_scope="session")
async def test_api_history_restore_and_conflict(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as c:
        key = await create_key(c, "reader-k", ["read", "write"])
    H = {"Authorization": f"Bearer {key}"}
    with TestClient(server.build_app(settings)) as tc:
        g = tc.post("/api/c/goals", json={"title": "学日语", "area": "学习"}, headers=H).json()["item"]
        assert tc.post(f"/api/c/goals/{g['id']}", json={"title": "学日语 N2", "_if_updated_at": g["updated_at"]}, headers=H).status_code == 200
        r = tc.post(f"/api/c/goals/{g['id']}", json={"title": "学日语 N1", "_if_updated_at": g["updated_at"]}, headers=H)
        assert r.status_code == 409 and "又被改过" in r.json()["detail"]
        h = tc.get(f"/api/c/goals/{g['id']}/history", headers=H).json()["history"]
        assert len(h) == 1 and h[0]["before"]["title"] == "学日语"
        assert tc.post(f"/api/c/goals/{g['id']}/delete", headers=H).json()["restore"] == f"/api/c/goals/{g['id']}/restore"
        assert tc.get(f"/api/c/goals/{g['id']}", headers=H).status_code == 404
        back = tc.post(f"/api/c/goals/{g['id']}/restore", headers=H)
        assert back.status_code == 200 and back.json()["item"]["title"] == "学日语 N2"


@pytest.mark.asyncio(loop_scope="session")
async def test_event_people_links_and_dossier_uses_them(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    fake = FakeNenrin()
    nen = NenrinClient(settings, transport=httpx.MockTransport(fake.handler))
    async with pool.acquire() as c:
        hw = await domains.create(c, domains.COLLECTIONS["people"], {"name": "刘示例联系人", "aka": "示例联系人，老刘", "relation": "合伙人"}, sealer, "owner:test", "web")
        xc = await domains.create(c, domains.COLLECTIONS["people"], {"name": "示例联系人", "relation": "朋友"}, sealer, "owner:test", "web")
        e = await domains.create(c, domains.COLLECTIONS["life_events"], {"on_date": "2026-05-01", "title": "去露营", "people": "示例联系人、示例联系人、不认识的人", "detail": "没写名字"}, sealer, "owner:test", "web")
        assert sorted(r["person_id"] for r in await c.fetch("SELECT person_id FROM event_people WHERE event_id=$1", e["id"])) == sorted([hw["id"], xc["id"]])
        d = await domains.person_dossier(c, nen, sealer, hw["id"])
        titles = {x["title"] for v in d.values() if isinstance(v, list) for x in v if isinstance(x, dict) and "title" in x}
        assert "去露营" in titles   # 细节和标题都没提「刘示例联系人」，靠关系表找到
        await domains.update(c, domains.COLLECTIONS["life_events"], e["id"], {"people": "示例联系人"}, sealer, actor="test")
        assert [r["person_id"] for r in await c.fetch("SELECT person_id FROM event_people WHERE event_id=$1", e["id"])] == [xc["id"]]
        # 流水可以关联人
        t = await domains.create(c, domains.COLLECTIONS["transactions"], {"amount": 4500, "direction": "支出", "on_date": "2026-05-01", "person_id": hw["id"], "merchant": "居酒屋"}, sealer, "owner:test", "web")
        assert t["person_id"] == hw["id"]
        # 补关联：删掉关系后 relink 能重建
        await c.execute("DELETE FROM event_people")
        assert await domains.relink_all_events(c) == 1
    await nen.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_search_finds_old_sealed_rows_and_uses_plain_columns(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    J, G = domains.COLLECTIONS["journal"], domains.COLLECTIONS["goals"]
    async with pool.acquire() as c:
        await domains.create(c, J, {"on_date": "2020-01-01", "body": "那年冬天在京都看到了初雪"}, sealer, "owner:test", "web")
        for i in range(350):
            await c.execute("INSERT INTO journal(on_date, body, created_by) VALUES ($1, $2, 'owner:test')", __import__("datetime").date(2021, 1, 1) + __import__("datetime").timedelta(days=i), sealer.seal(f"普通的一天 {i}"))
        await domains.create(c, G, {"title": "去京都旅行", "area": "生活"}, sealer, "owner:test", "web")
        hits = await domains.search(c, J, sealer, "京都", can_sealed=True)
        assert len(hits) == 1 and hits[0]["on_date"] == "2020-01-01"   # 第 351 新的那条也能搜到（原来只看最近 300 条）
        assert await domains.search(c, J, sealer, "京都", can_sealed=False) == []   # 没封存权限不扫密文
        g_hits = await domains.search(c, G, sealer, "京都", can_sealed=False)
        assert [g["title"] for g in g_hits] == ["去京都旅行"]   # 明文列在库里筛
        assert len(await domains.search(c, J, sealer, "普通的一天", can_sealed=True, limit=10)) == 10


@pytest.mark.asyncio(loop_scope="session")
async def test_butler_notes_flow_into_insight_layer(pool, clean, settings):
    """三层记忆收敛的第一步：管家自己的观察笔记也同步进思考层，和人生记录、年轮事实放在一起检索（不自动写年轮：写年轮只能走建议）。"""
    from hakoniwa import insight
    sealer = Sealer(settings.seal_key.get_secret_value())
    fake = FakeNenrin()
    nen = NenrinClient(settings, transport=httpx.MockTransport(fake.handler))
    async with pool.acquire() as c:
        await c.execute("INSERT INTO butler_notes(key, body, by_user) VALUES ('pref:早报长度', $1, false), ('user:1', $2, true)", sealer.seal("早报控制在 250 字以内"), sealer.seal("周末不排工作提醒"))
    docs = await insight.collect(pool, nen, sealer)
    notes = {d["document_id"]: d for d in docs if d["document_id"].startswith("note:")}
    assert set(notes) == {"note:pref:早报长度", "note:user:1"}
    assert "250 字" in notes["note:pref:早报长度"]["content"] and "用户亲自写" in notes["note:user:1"]["content"]
    assert all("enc:v1:" not in d["content"] for d in notes.values())
    await nen.aclose()
