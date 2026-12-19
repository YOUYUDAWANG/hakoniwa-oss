"""ref：台面标记不是替本人拍板，改指另一待定事项也不能沿用旧卡操作。"""

import asyncio

import pytest

from hakoniwa import living_desk as desk
from hakoniwa.seal import Sealer
from tests.test_desk_evidence_race import DAY, DESK, MARK, _body, _client, _waiting_for


async def _during_edit(writer, change, client, request):
    # 在另一端真实持有卷宗行锁时提交；确认等待后才允许编辑事务提交。
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        async with writer.transaction():
            await change()
            pending = group.create_task(asyncio.to_thread(client.post, MARK, json=request))
            blocked = await _waiting_for(writer, pending)
    assert blocked is not None
    return pending.result()


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("verdict", ["hide", "done"])
@pytest.mark.parametrize("first", ["edit", "mark", "current"])
async def test_item_target_replaced_within_same_dossier(pool, clean, settings, monkeypatch, verdict, first):
    sealer = Sealer(settings.seal_key.get_secret_value())
    events = []
    async with pool.acquire() as writer:
        a, b = [await writer.fetchval(
            """INSERT INTO butler_items(key, kind, mode, title, status)
               VALUES ($1, '叩问', 'suggested', $2, 'open') RETURNING id""",
            name, sealer.seal(name),
        ) for name in ("甲校对", "乙选图")]

        async def point(item):
            # 换目标但同名；另用不同标题验证锁后取得的究竟是哪份内容。
            title = "甲校对" if item == a else "乙选图"
            await desk.upsert_dossier(
                writer, sealer, slug="review", title=title if first == "current" else "请看一眼",
                action_payload={"kind": "butler_item", "item_id": item},
                evidence_refs=[{"kind": "butler_item", "id": str(item)}],
            )

        with _client(settings, monkeypatch, events) as client:
            await point(b if first == "current" else a)
            old = _body(client.get(DESK).json(), verdict)
            if first == "current":
                await point(a)
            if first == "mark":
                # 标记先拿到行锁，拦住 INSERT，乙的编辑须排在该标记之后。
                async with asyncio.timeout(10), asyncio.TaskGroup() as group:
                    async with pool.acquire() as gate, gate.transaction():
                        await gate.execute("LOCK TABLE desk_card_marks IN SHARE MODE")
                        mark = group.create_task(asyncio.to_thread(client.post, MARK, json=old))
                        pid = await _waiting_for(gate, mark)
                        assert pid is not None
                        change = group.create_task(point(b))
                        assert await _waiting_for(gate, change, blocker=pid) == writer.get_server_pid()
                response = mark.result()
            else:
                response = await _during_edit(writer, lambda: point(b), client, old)
            assert response.status_code == (409 if first == "edit" else 200)
            history = await desk.recent_marks(writer, sealer)
            assert len(history) == (0 if first == "edit" else 1)
            if first == "current":
                assert history[0]["title"] == "乙选图"
            else:
                assert (await desk.get_dossier(writer, sealer, "review"))["status"] == "active"
                view = client.get(DESK).json()
                lead = view["manifest"]["lead_compass"]
                assert lead and lead["action_payload"]["item_id"] == b
                fresh = _body(view, verdict)
                legacy = {k: v for k, v in old.items() if k != "expected_mark_token"}
                assert legacy == {k: fresh[k] for k in legacy}
                for stale in (old, legacy, {"card_id": old["card_id"], "verdict": verdict}):
                    assert client.post(MARK, json=stale).status_code == 409
                assert await desk.recent_marks(writer, sealer) == history
                assert client.post(MARK, json=fresh).status_code == 200
                accepted = await desk.recent_marks(writer, sealer)
                assert accepted[1:] == history
                assert client.post(MARK, json=old).status_code == 409
                assert client.post(MARK, json=fresh).status_code == 200
                assert await desk.recent_marks(writer, sealer) == accepted
            current = await desk.get_dossier(writer, sealer, "review")
            assert current["status"] == ("resolved" if verdict == "done" else "active")
            assert current["action_payload"]["item_id"] == b
            assert events == ["desk_patch"] * (2 if first == "mark" else 1)
            assert await writer.fetchval("SELECT count(*) FROM butler_items WHERE status='open'") == 2


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("remove", [False, True])
async def test_curated_mark_keeps_only_the_sealed_source_during_relink(pool, clean, settings, monkeypatch, remove):
    sealer = Sealer(settings.seal_key.get_secret_value())
    events = []
    api = _client(settings, monkeypatch, events)
    async with pool.acquire() as writer:
        await writer.execute(
            """INSERT INTO manual_subscriptions(service,amount,currency,period,next_renewal)
               VALUES ('合成订阅',1,'JPY','month',$1)""", DAY,
        )
        (due,) = await desk.build_due_soon(writer, sealer, DAY)
        note_ref = [{"kind": "note", "id": "n"}]
        due_ref = [{"kind": "due", "id": due["key"]}]
        original, new = (due_ref, note_ref) if remove else (note_ref, due_ref)

        async def point(refs):
            return await desk.upsert_dossier(writer, sealer, slug="review", title="同名事项", evidence_refs=refs)

        await point(original)
        card = {"title": "手摆卡", "dossier_slug": "review", "evidence_refs": original}
        await desk.update_desk_manifest(writer, sealer, manifest={"lead_compass": card}, today_d=DAY)
        events.clear()
        with api as client:
            old = _body(client.get(DESK).json(), "done")
            response = await _during_edit(writer, lambda: point(new), client, old)
            assert response.status_code == 200 and response.json()["manifest"]["lead_compass"] is None
            assert client.post(MARK, json=old).status_code == 200
        row = await desk.get_dossier(writer, sealer, "review")
        assert row["status"] == "active" and row["evidence_refs"][0]["id"] == new[0]["id"]
        assert await desk.build_due_soon(writer, sealer, DAY) == ([] if remove else [due])
        assert [(m["title"], m["he"]) for m in await desk.recent_marks(writer, sealer)] == [("手摆卡", "做完了")]
        assert events == ["desk_patch"]
