"""收起只指向当时看到的那一版交付、那一个问题，不改动原始工坊状态。"""

import hashlib
import json

import pytest
from starlette.testclient import TestClient

from hakoniwa import living_desk, server, t3_dispatch
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("source,case", [
    *((source, case) for source in ("handoff", "thread")
      for case in ("supplement", "arrived", "pending", "stopped")),
    ("thread", "same_id"), ("thread", "same_prefix"),
])
async def test_hide_shown_workshop_only(pool, clean, settings, monkeypatch, source, case):
    sealer = Sealer(settings.seal_key.get_secret_value())
    app = server.build_app(settings.model_copy(update={"dev_owner": True, "background_loops": False}))
    path = "/api/space/desk"
    events = []
    monkeypatch.setattr(living_desk.streams, "publish_space_event", lambda key, value: events.append(key))
    with TestClient(app, client=("127.0.0.1", 5000), headers={"Origin": settings.origin}) as client:
        async with pool.acquire() as db:
            async def project(edition, text, env="12345678-env"):
                if source == "handoff":
                    out = await t3_dispatch.handle_dev_report_payload(db, {
                        "kind": "dev_deliverable", "event_id": "workshop-demo", "project": "箱庭",
                        "title": text, "summary": text, "branch": "demo", "head_sha": edition * 40,
                        "files_changed": ["hakoniwa/static/space/space-music.css"],
                        "diff": f"@@ -1 +1 @@\n-  gap: 1px;\n+  gap: {2 if edition == 'a' else 3}px;\n",
                        "test_passed": 2, "page_verified": True, "skip_auto_merge": True,
                    }, actor="cli:dev-report", loop_client=None)
                    return f"ws:{out['id']}"
                # 同线程、同一轮里，即使请求编号不变也可能需要他作出新决定。
                req_id = "req-a" if case == "same_id" else f"req-{edition}"
                questions = [{"id": "q", "question": "用哪款？", "options": ["一", edition]}]
                req_ver = hashlib.sha256(
                    json.dumps([env, "test1", "run1", req_id, "user_input", questions], ensure_ascii=False).encode()
                ).hexdigest()[:16]
                pending = {
                    "request_id": req_id,
                    "request_version": req_ver,
                    "kind": "user_input",
                    "questions": questions,
                }
                await db.execute(
                    """INSERT INTO t3_threads(environment_id, thread_id, project, title_sealed, status,
                       has_pending_request, pending_request_sealed, is_dispatch, archived, settled)
                       VALUES ($3, 'test1', '箱庭', $1, 'waiting', TRUE, $2, FALSE, FALSE, FALSE)
                       ON CONFLICT (environment_id,thread_id) DO UPDATE SET title_sealed=$1, pending_request_sealed=$2""",
                    sealer.seal(text), sealer.seal(json.dumps(pending, ensure_ascii=False)), env,
                )
                return "t3:12345678:test1"

            def view():
                r = client.get(path)
                assert r.status_code == 200
                return r.json()

            def cards():
                return view()["manifest"]["workshop_strip"]["items"]

            cid = await project("a", "第一版")
            old = view()
            (a,) = old["manifest"]["workshop_strip"]["items"]
            body = {"card_id": cid, "verdict": "hide", "expected_version": old["version"],
                    "expected_updated_at": old["updated_at"]}
            if a.get("mark_token"):
                body["expected_mark_token"] = a["mark_token"]
            if case == "arrived":
                assert client.post(path + "/mark", json=body).status_code == 200
                assert not cards()
            if case == "stopped":
                if source == "handoff":
                    await t3_dispatch.transition(db, a["deliverable_id"], "discarded", emit_event=False)
                else:
                    await db.execute("UPDATE t3_threads SET status='interrupted', has_pending_request=FALSE, pending_request_sealed=''")
                assert not cards()
            elif case == "same_prefix":
                await project("b", "第二版", "12345678-peer")
                # 短编号冲突时列表可能按 thread_id 合并；不管先列出哪张都不能猜。
                assert await db.fetchval("SELECT count(*) FROM t3_threads WHERE thread_id='test1'") == 2
            else:
                assert await project("a" if case == "supplement" else "b", "补充说明" if case == "supplement" else "第二版") == cid
                assert cards(), "收起旧版不应让新版消失"
                (current,) = cards()
                assert current["title"] == ("补充说明" if case == "supplement" else "第二版")
            events.clear()
            response = client.post(path + "/mark", json=body)
            actual = [c["title"] for c in cards()]
            marks = await living_desk.recent_marks(db, sealer)
            if case == "supplement":
                assert response.status_code == 200 and not actual and len(marks) == 1
            elif case == "stopped":
                assert not marks and not actual and not events
            else:
                assert response.status_code == 409 and actual and not events
                assert len(marks) == (1 if case == "arrived" else 0)
                if case != "same_prefix":
                    assert actual == ["第二版"]
                    # 旧版没有展示凭据不能代新卡操作；新一版读出后仍可独立收起。
                    body.pop("expected_mark_token", None)
                    assert client.post(path + "/mark", json=body).status_code == 409
                    body["expected_mark_token"] = current["mark_token"]
                    assert client.post(path + "/mark", json=body).status_code == 200
                    assert not cards() and events == ["desk_patch"]
                    assert (await living_desk.recent_marks(db, sealer))[1:] == marks
            if source == "thread" and case != "stopped":
                assert await db.fetchval("SELECT bool_and(status='waiting' AND has_pending_request) FROM t3_threads")
            if source == "handoff" and case != "stopped":
                assert await db.fetchval("SELECT state FROM dev_deliverables WHERE id=$1", a["deliverable_id"]) == a["state"]
            assert await db.fetchval("SELECT count(*) FROM push_deliveries") == 0
            assert await db.fetchval("SELECT count(*) FROM model_calls") == 0
