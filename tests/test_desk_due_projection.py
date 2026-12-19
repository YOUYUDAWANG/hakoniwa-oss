"""同一卡换了到期依据，迟到的点击不应改变首页、小夏材料包或当轮脉搏。"""

from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse

from hakoniwa import living_desk, nijika_bridge, nijika_mcp, space_bootstrap
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer
from test_context_builder import _daemon


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("verdict", ["hide", "done"])
async def test_mark_from_old_due_does_not_change_chat_or_home(pool, clean, settings, monkeypatch, verdict):
    now = datetime.now(ZoneInfo("Asia/Tokyo"))
    sealer = Sealer(settings.seal_key.get_secret_value())
    who = Principal(kind="owner", name="test", scopes=frozenset({"sealed"}))
    brain = SimpleNamespace(now_fn=lambda: now, today_fn=lambda: now.date(), sealer=sealer)
    st = SimpleNamespace(pool=pool, brain=brain, sealer=sealer, settings=settings)
    monkeypatch.setattr(space_bootstrap, "state", st)
    monkeypatch.setattr(living_desk.streams, "publish_space_event", lambda *_: None)
    monkeypatch.setattr(living_desk, "_renewal_cache", {"day": None, "at": 0.0, "items": []})
    daemon = _daemon()

    def wrap(_mode):
        def decorator(fn):
            async def view(req):
                return await fn(req, who)
            return view
        return decorator

    app = Starlette(routes=living_desk.build_routes(
        api_wrap=wrap, state=st, today_fn=brain.today_fn,
        json_fn=lambda code, data: JSONResponse(data, status_code=code), body_fn=lambda req: req.json(),
    ))
    async with pool.acquire() as conn, httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver/api/space/",
    ) as client:
        await nijika_bridge.ensure_state_row(conn)
        await conn.execute("UPDATE nijika_bridge_state SET host='wsl-nijika',last_seen_at=now() WHERE id=1")
        await conn.execute(
            """INSERT INTO manual_subscriptions(service,plan,amount,currency,period,next_renewal)
               VALUES ('同牌','甲',1,'JPY','month',$1), ('同牌','乙',1,'JPY','month',$1)""", now.date(),
        )

        async def due():
            return {r["title"]: r["key"] for r in (await client.get("companion_pulse")).json()["due_soon"]}

        async def change(key):
            r = await client.post("dossiers", json={
                "slug": "switch", "title": "核对续费", "priority": 90, "due_date": now.date().isoformat(),
                "evidence_refs": [{"kind": "due", "id": key, "label": "原件"}],
            })
            assert r.status_code == 200
            view = (await client.get("desk")).json()
            card = view["manifest"]["lead_compass"]
            assert card["evidence_refs"][0]["id"] == key
            return {
                "card_id": card["id"], "verdict": verdict,
                "expected_version": view["version"], "expected_updated_at": view["updated_at"],
                "expected_mark_token": card["mark_token"],
            }

        async def check(marked):
            prompt = "今天台面先看什么？"
            tid = await nijika_bridge.enqueue_chat(conn, sealer, prompt=prompt, run_id=None, context={"job": "ask"})
            task = (await nijika_bridge.poll_and_claim(
                pool, sealer, host="wsl-nijika", wait_sec=0, lane="chat", env=brain,
            ))["task"]
            assert task["task_id"] == tid
            ctx = task["context"]
            assembled = daemon.format_turn_prompt(kind="user_chat", job="ask", prompt=prompt, context=ctx)
            await conn.execute("UPDATE nijika_inbox SET bridge_status='cancelled' WHERE id=$1", tid)
            home = (await client.get("desk")).json()
            pack = await nijika_mcp.nijika_desk_op(st, who, op="pack")
            (dossier,) = (await client.get("dossiers?status=all")).json()["dossiers"]
            assert dossier["evidence_refs"][0]["id"] == keys["同牌 · 乙"]
            marks = await living_desk.recent_marks(conn, sealer)
            expected = [("核对续费", "做完了" if verdict == "done" else "收起了")] if marked else []
            resolved = marked and verdict == "done"
            assert dossier["status"] == ("resolved" if resolved else "active")
            assert any(d.get("dossier_slug") == "switch" for d in pack["deadlines"]) == (not resolved)
            for rows in (marks, pack["he_marked"]):
                assert [(m["title"], m["he"]) for m in rows] == expected
            assert (pack["desk_now"]["lead"] == "核对续费") == (not marked)
            assert ((home["manifest"]["lead_compass"] or {}).get("title") == "核对续费") == (not marked)
            assert await due() == ({"同牌 · 甲": keys["同牌 · 甲"]} if marked else keys)
            assert ctx["pulse_header"] in assembled and "同牌 · 甲" in assembled
            assert ("同牌 · 乙" in assembled) == ("主位卡「核对续费」" in assembled) == (not marked)
            assert all(req["expected_mark_token"] not in assembled for req in (a, b))

        keys = await due()
        a = await change(keys["同牌 · 甲"])
        b = await change(keys["同牌 · 乙"])
        assert all(a[k] == b[k] for k in ("card_id", "expected_version", "expected_updated_at"))
        assert a["expected_mark_token"] != b["expected_mark_token"]
        assert (await client.post("desk/mark", json=a)).status_code == 409
        await check(False)
        assert (await client.post("desk/mark", json=b)).status_code == 200
        await check(True)
        assert await conn.fetchval(
            "SELECT count(*) FROM manual_subscriptions WHERE active AND next_renewal=$1", now.date(),
        ) == 2
        assert await conn.fetchval("SELECT count(*) FROM model_calls") == 0
        assert await conn.fetchval("SELECT count(*) FROM push_deliveries") == 0


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("same", [False, True])
@pytest.mark.parametrize("secondary", [False, True])
@pytest.mark.parametrize("origin", ["shown", "hidden", "previous"])
async def test_handmade_due_card_does_not_close_a_rebound_dossier(
    pool, clean, settings, monkeypatch, same, secondary, origin,
):
    today = datetime.now(ZoneInfo("Asia/Tokyo")).date()
    sealer = Sealer(settings.seal_key.get_secret_value())
    monkeypatch.setattr(living_desk.streams, "publish_space_event", lambda *_: None)
    monkeypatch.setattr(living_desk, "_renewal_cache", {"day": None, "at": 0.0, "items": []})

    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO manual_subscriptions(service,plan,amount,currency,period,next_renewal)
               VALUES ('甲','',1,'JPY','month',$1), ('乙','',1,'JPY','month',$1)""", today,
        )
        a, b = [[{"kind": "due", "id": r["key"]}] for r in await living_desk.build_due_soon(conn, sealer, today)]
        await living_desk.upsert_dossier(conn, sealer, slug="same", title="卷甲", evidence_refs=a)
        card = {"id": "curated", "title": "办理甲", "evidence_refs": a}
        if secondary:
            card["action_payload"] = {"kind": "open_dossier", "slug": "same"}
            manifest = {"lead_compass": {"title": "无关主卡"}, "curated_cards": [card]}
        else:
            manifest = {"lead_compass": {**card, "dossier_slug": "same"}}
        shown = await living_desk.update_desk_manifest(conn, sealer, today_d=today, manifest=manifest)
        args = dict(today_d=today, card_id=card["id"], expected=(shown["version"], shown["updated_at"]))
        if origin == "hidden":
            await living_desk.mark_card(conn, sealer, verdict="hide", **args)
        # 手摆原件仍是甲，点击有效；关联卷宗若已换期，不可一并结案。
        await living_desk.upsert_dossier(conn, sealer, slug="same", title="改名", evidence_refs=a if same else b)
        if origin == "previous":
            # 无版本的旧端会从最近的手摆台面找回原卡，不应按无关的新台面判断甲。
            await living_desk.update_desk_manifest(
                conn, sealer, today_d=today, manifest={"lead_compass": {"title": "另一件事"}},
            )
            del args["expected"]
        await living_desk.mark_card(conn, sealer, verdict="done", **args)
        dossier = await living_desk.get_dossier(conn, sealer, "same")
        assert dossier["status"] == ("resolved" if same else "active")
        assert [(r["title"], r["he"]) for r in await living_desk.recent_marks(conn, sealer)] == [("办理甲", "做完了")]
        visible = [r["title"] for r in await living_desk.build_due_soon(conn, sealer, today)]
        assert visible == (["甲", "乙"] if origin == "previous" else ["乙"])
