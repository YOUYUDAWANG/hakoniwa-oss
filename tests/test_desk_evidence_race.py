"""ref：同一台面、同一卷宗，换了到期原件时旧请求不得改掉新事项。"""

import asyncio
from datetime import date

import pytest
from starlette.testclient import TestClient

from hakoniwa import living_desk, server
from hakoniwa.seal import Sealer

DAY = date(2026, 12, 13)
DESK = "/api/space/desk"
MARK = DESK + "/mark"


def _body(view, verdict):
    card = view["manifest"]["lead_compass"]
    body = {
        "card_id": card["id"], "verdict": verdict, "expected_version": view["version"],
        "expected_updated_at": view["updated_at"],
    }
    if card.get("mark_token"):
        body["expected_mark_token"] = card["mark_token"]
    return body


def _client(settings, monkeypatch, events):
    monkeypatch.setattr(living_desk.streams, "publish_space_event", lambda name, data: events.append(name))
    monkeypatch.setattr(living_desk, "_renewal_cache", dict(day=None, at=0.0, items=[]))
    monkeypatch.setattr(server, "today", lambda: DAY)
    app = server.build_app(settings.model_copy(update={"dev_owner": True, "background_loops": False}))
    return TestClient(app, client=("127.0.0.1", 5000), headers={"Origin": settings.origin})


async def _waiting_for(conn, pending, blocker=None):
    # pg_locks 是当前等待图，不是事务第一次读到的会话清单。
    while not pending.done():
        pid = await conn.fetchval(
            """SELECT pid FROM pg_locks WHERE NOT granted AND $1::int = ANY(pg_blocking_pids(pid))
               LIMIT 1""", blocker or conn.get_server_pid()
        )
        if pid is not None:
            return pid
    return None


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("first", ["edit", "mark", "current"])
@pytest.mark.parametrize("verdict", ["hide", "done"])
async def test_switch_due_source_while_mark_in_flight(pool, clean, settings, monkeypatch, verdict, first):
    sealer = Sealer(settings.seal_key.get_secret_value())
    events = []
    api = _client(settings, monkeypatch, events)
    async with pool.acquire() as writer:
        await writer.execute(
            """INSERT INTO manual_subscriptions(service,plan,amount,currency,period,next_renewal)
               VALUES ('测试甲','',1,'JPY','month',$1), ('测试乙','',1,'JPY','month',$1)""", DAY,
        )

        async def due_keys():
            return [item["key"] for item in await living_desk.build_due_soon(writer, sealer, DAY)]

        async def point_to(key):
            title = "跟进乙" if key == b else "跟进甲"
            await living_desk.upsert_dossier(
                writer, sealer, slug="sample", title=title if first == "current" else "同名续费",
                evidence_refs=[{"kind": "due", "id": key, "label": "查看"}],
            )

        a, b = await due_keys()
        with api as client:
            await point_to(b if first == "current" else a)
            old = _body(client.get(DESK).json(), verdict)
            if first == "current":
                # 另一端此前见过乙；核对时事务外仍能读到甲，锁后才看到乙。
                await point_to(a)
            async with asyncio.timeout(10), asyncio.TaskGroup() as group:
                if first != "mark":
                    # 乙已写未提交，普通 SELECT 仍可见甲。旧请求须等乙提交后重新判断。
                    async with writer.transaction():
                        await point_to(b)
                        pending = group.create_task(asyncio.to_thread(client.post, MARK, json=old))
                        waited = await _waiting_for(writer, pending)
                else:
                    # 允许查台面，但先挡住写标记；切换原件必须排在持有卷宗锁的甲之后。
                    async with pool.acquire() as gate, gate.transaction():
                        await gate.execute("LOCK TABLE desk_card_marks IN SHARE MODE")
                        pending = group.create_task(asyncio.to_thread(client.post, MARK, json=old))
                        mark_pid = await _waiting_for(gate, pending)
                        assert mark_pid is not None
                        edit = group.create_task(point_to(b))
                        waited = await _waiting_for(gate, edit, blocker=mark_pid)
            history = await living_desk.recent_marks(writer, sealer)
            active = (await living_desk.get_dossier(writer, sealer, "sample"))["status"]
            assert waited is not None
            if first == "current":
                assert pending.result().status_code == 200
                assert [m["title"] for m in history] == ["跟进乙"]
                assert active == ("resolved" if verdict == "done" else "active")
                assert await due_keys() == [a]
                assert events == ["desk_patch"]
                return
            assert (pending.result().status_code, active) == (409 if first == "edit" else 200, "active")
            assert len(history) == (0 if first == "edit" else 1)
            assert events == ["desk_patch"] * len(history)
            assert await due_keys() == ([a, b] if first == "edit" else [b])
            events.clear()

            # 带版本但无原件凭据，或连版本都不带的旧端，都不能代替乙操作。
            current = _body(client.get(DESK).json(), verdict)
            unbound = {k: v for k, v in old.items() if k != "expected_mark_token"}
            assert {k: current[k] for k in unbound} == unbound
            assert old["expected_mark_token"] and current["expected_mark_token"] != old["expected_mark_token"]
            for legacy in (unbound, {"card_id": old["card_id"], "verdict": verdict}):
                assert client.post(MARK, json=legacy).status_code == 409
            assert await living_desk.recent_marks(writer, sealer) == history
            assert not events

            # 重读乙后可独立处理；旧甲再来以及乙自身重试都不能产生第二条记录或广播。
            assert client.post(MARK, json=current).status_code == 200
            marks = await living_desk.recent_marks(writer, sealer)
            assert marks[1:] == history
            assert marks[0]["he"] == ("做完了" if verdict == "done" else "收起了")
            assert client.post(MARK, json={**old, "verdict": "done"}).status_code == 409
            assert client.post(MARK, json=current).status_code == 200
            assert await living_desk.recent_marks(writer, sealer) == marks
            assert await due_keys() == ([a] if first == "edit" else [])
            assert (await living_desk.get_dossier(writer, sealer, "sample"))["status"] == ("resolved" if verdict == "done" else "active")
            assert events == ["desk_patch"]


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("remove", [False, True])
async def test_mark_crossing_the_first_or_last_due_evidence(pool, clean, settings, monkeypatch, remove):
    """防止无凭据变有、有凭据变无时，把旧请求降级为普通卡；原本无关联的卡仍可操作。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    api = _client(settings, monkeypatch, [])
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO manual_subscriptions(service,amount,currency,period,next_renewal)
               VALUES ('测试甲',1,'JPY','month',$1)""", DAY,
        )
        (due,) = await living_desk.build_due_soon(conn, sealer, DAY)

        async def set_link(linked):
            # 空列表原意是保留前一份引用，因此用一条非到期资料明确替换。
            refs = [{"kind": "due", "id": due["key"]}] if linked else [{"kind": "note", "id": "note-a"}]
            row = await living_desk.upsert_dossier(conn, sealer, slug="sample", title="同名续费", evidence_refs=refs)
            assert row["evidence_refs"][0]["kind"] == refs[0]["kind"]

        with api as client:
            await set_link(remove)
            old = _body(client.get(DESK).json(), "done")
            await set_link(not remove)
            assert client.post(MARK, json=old).status_code == 409
            assert await living_desk.recent_marks(conn, sealer) == []
            assert (await living_desk.get_dossier(conn, sealer, "sample"))["status"] == "active"
            fresh = _body(client.get(DESK).json(), "done")
            assert client.post(MARK, json=fresh).status_code == 200
            assert (await living_desk.get_dossier(conn, sealer, "sample"))["status"] == "resolved"
