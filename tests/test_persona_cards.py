"""安装目录真实 HTTP/PG 验收；不向真实 Hermes 发送卡片。"""
import json
import asyncio

import httpx
import pytest
from starlette.applications import Starlette

from hakoniwa import persona_cards as pc
from hakoniwa.auth import Authenticator, Principal, SCOPES
from hakoniwa.http_core import state
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope="session")
async def test_card_install_pause_restart_and_owner_boundary(pool, clean, settings, monkeypatch):
    sealer = Sealer(settings.seal_key.get_secret_value())
    monkeypatch.setattr(state, "pool", pool, raising=False)
    monkeypatch.setattr(state, "sealer", sealer, raising=False)
    monkeypatch.setattr(state, "settings", settings, raising=False)
    class Login:
        who = Principal("owner", "accept", frozenset(SCOPES), via="dev")
        async def principal(self, *_args):
            return self.who
    login = Login()
    monkeypatch.setattr(state, "auth", login, raising=False)
    app = Starlette(routes=pc.routes())
    transport = httpx.ASGITransport(app=app)
    card = {"spec": "chara_card_v3", "data": {"name": "栞", "description": "喜欢散步与读书。", "id": "nijika", "scopes": ["sealed"]}}
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        login.who = Principal("key", "reader", frozenset(SCOPES))
        assert (await client.get("/api/persona-cards")).status_code == 403
        assert (await client.post("/api/persona-cards", json=card)).status_code == 403
        login.who = Principal("owner", "accept", frozenset(SCOPES), via="cookie")
        assert (await client.post("/api/persona-cards", json=card, headers={"Origin": "https://elsewhere.invalid"})).status_code == 403
        login.who = Principal("owner", "accept", frozenset(SCOPES), via="dev")
        response = await client.post("/api/persona-cards", json=card)
        assert response.status_code == 200, response.text
        installed = response.json()
        assert installed["id"] != "nijika" and not installed["runnable"]
        assert "scopes" not in installed["card"] and "id" not in installed["card"]
        assert (await client.post("/api/persona-cards", json=card)).json()["id"] == installed["id"]
        async with pool.acquire() as conn:
            sealed = await conn.fetchval("SELECT card_sealed FROM persona_cards WHERE id=$1", installed["id"])
            assert "散步" not in sealed
            assert json.loads(Sealer(settings.seal_key.get_secret_value()).open(sealed))["name"] == "栞"
            assert await conn.fetchval("SELECT count(*) FROM persona_cards WHERE id=$1", installed["id"]) == 1
            before = await conn.fetchval("SELECT count(*) FROM chat_threads")
        paused = await client.post(f"/api/persona-cards/{installed['id']}/pause")
        assert paused.json()["status"] == "paused"
        # Fresh ASGI app and fresh Sealer read durable state, not a process cache.
        monkeypatch.setattr(state, "sealer", Sealer(settings.seal_key.get_secret_value()))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=Starlette(routes=pc.routes())), base_url="http://testserver") as restarted:
            found = (await restarted.get("/api/persona-cards")).json()
            assert found["cards"][0]["status"] == "paused" and not found["runtime_available"]
        assert (await client.post("/api/persona-cards", content=b"x" * 65537)).status_code == 400
        assert (await client.post("/api/persona-cards", json=[])).status_code == 400
        assert (await client.delete(f"/api/persona-cards/{installed['id']}")).status_code == 200
        assert (await client.post("/api/persona-cards", json=card)).json()["status"] == "installed"
        async with pool.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM chat_threads") == before
            assert await conn.fetchval("SELECT count(*) FROM persona_cards WHERE id=$1", installed["id"]) == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_selected_card_uses_real_claim_and_cannot_receive_nijika_callback(pool, clean, settings, monkeypatch):
    from hakoniwa import nijika_bridge, plain_chat
    from test_butler import FakeLLM, make_brain
    monkeypatch.setattr(plain_chat, "_stopping", False)
    preview = settings.model_copy(update={"persona_preview_enabled": True})
    sealer = Sealer(settings.seal_key.get_secret_value())
    monkeypatch.setattr(state, "pool", pool, raising=False)
    monkeypatch.setattr(state, "sealer", sealer, raising=False)
    monkeypatch.setattr(state, "settings", preview, raising=False)
    class Login:
        async def principal(self, *_):
            return Principal("owner", "accept", frozenset(SCOPES), via="dev")
    monkeypatch.setattr(state, "auth", Login(), raising=False)
    brain, _ = await make_brain(pool, preview, FakeLLM())
    monkeypatch.setattr(state, "brain", brain, raising=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=Starlette(routes=pc.routes() + plain_chat.routes())), base_url="http://testserver") as client:
        card = (await client.post('/api/persona-cards', json={"name":"玲", "description":"喜欢音乐"})).json()
        selected = (await client.post(f"/api/persona-cards/{card['id']}/select")).json()
        tid = selected['thread_id']
        assert (await client.post('/api/persona-cards', json={'name':'玲','description':'喜欢音乐'})).json()['status'] == 'active'
        assert (await client.post(f"/api/persona-cards/{card['id']}/select")).json()['thread_id'] == tid
        _, _, qid = await brain._begin_full('ask', 'owner', '记住我们的蓝色书签', None, 'fast', {'chat_thread_id':tid, 'main_thread':False, '_caller_scopes':['sealed']})
        task = await nijika_bridge.claim_task(pool,sealer,host='test',lane='chat')
        assert task['task_id'] == qid
        assert task['prompt'] == '记住我们的蓝色书签'
        assert set(task['context']) == {'persona_card','chat_thread_id','main_thread','persona_history_exists'}
        assert task['context']['persona_history_exists'] is False
        assert task['context'].get('portrait_refs', []) == []
        assert task['context'].get('withdrawn_portrait_refs', []) == []
        assert task['context']['persona_card']['id'] == card['id']
        async with pool.acquire() as conn:
            assert await plain_chat.post_from_her(conn,sealer,text='虹夏的工坊回执',thread_id=tid) is None
            view = await plain_chat._thread_full(conn,sealer,tid)
            assert view['persona_id'] == card['id'] and view['persona_name'] == '玲'
        await nijika_bridge.complete_task(pool,sealer,brain,{'task_id':qid,'status':'done','reply':'收到','served_model':'actual-persona-model'})
        # Real HTTP endpoints reject unsupported combinations before touching a vault or file.
        async with pool.acquire() as conn:
            uid = await conn.fetchval("INSERT INTO chat_messages(thread_id,role,speaker,status) VALUES ($1,'user','user','done') RETURNING id", tid)
            mid = await conn.fetchval("INSERT INTO chat_messages(thread_id,parent_id,role,speaker,status) VALUES ($1,$2,'assistant',$3,'done') RETURNING id", tid, uid, card['id'])
        for endpoint, payload in [
            (f'/api/chat/messages/{mid}/secret', {'secret_id':'none','use_vault':True,'name':'nonexistent'}),
            (f'/api/chat/messages/{mid}/widget', {'widget_id':'none','value':'yes'}),
            (f'/api/chat/messages/{mid}/regenerate', {}),
            (f'/api/chat/threads/{tid}/secret', {'use_vault':True,'name':'nonexistent'}),
        ]:
            response = await client.post(endpoint, json=payload)
            assert response.status_code == 400, response.text
            assert '角色隔离体验' in response.text
        job = plain_chat.Job(message_id=mid, thread_id=tid, user_id=uid, model='wrong-default-slot', actor='owner', pool=pool, sealer=sealer, run_id=task['run_id'])
        await plain_chat._finalize(job, 'done', '', [])
        async with pool.acquire() as conn:
            assert await conn.fetchval('SELECT model FROM chat_messages WHERE id=$1', mid) == 'actual-persona-model'
            assert await pc.message_model(conn,sealer,tid,None,'wrong-default-slot') == ''
        job.close()
        who = await Login().principal()
        for files, context in [(['not-a-real-file'], {}), ([], {'focus_context':{'type':'page'}}), ([], {'music':{'session':'x'}})]:
            with pytest.raises(ValueError, match='仅支持文字'):
                await plain_chat.start_turn(who, tid, mid, '你好', files, 'nijika', context)
        with pytest.raises(ValueError, match='旧分支'):
            await plain_chat.start_turn(who, tid, None, '从头改写', [], 'nijika', {})

        _, _, low = await brain._begin_full('ask','owner','低权认领不能读角色',None,'fast',{'chat_thread_id':tid,'main_thread':False,'_caller_scopes':['sealed']})
        assert await nijika_bridge.claim_task(pool,sealer,host='test',lane='chat',who=Principal('key','low',frozenset({'read'}))) is None
        async with pool.acquire() as conn:
            assert await conn.fetchval('SELECT bridge_status FROM nijika_inbox WHERE id=$1',low) == 'cancelled'
            assert await pc.restore_claim(conn,None,{'task_id':low,'context':{'chat_thread_id':tid}},allow_private=True,allow_shared=False) is None
        later_run, _, later = await brain._begin_full('ask','owner','排队后暂停',None,'fast',{'chat_thread_id':tid,'main_thread':False})
        async with pool.acquire() as conn:
            pending = await conn.fetchrow("INSERT INTO chat_messages(thread_id,parent_id,role,speaker,status,run_id) VALUES ($1,$2,'assistant',$3,'streaming',$4) RETURNING *",tid,uid,card['id'],later_run)
            thread = await plain_chat._thread_full(conn,sealer,tid)
        waiting = plain_chat._launch(thread=thread,user=None,assistant=plain_chat._message(sealer,pending),user_id=uid,model='nijika',who=who,run_id=later_run)
        await client.post(f"/api/persona-cards/{card['id']}/pause")
        assert (await client.post('/api/persona-cards', json={'name':'玲','description':'喜欢音乐'})).json()['status'] == 'paused'
        assert await nijika_bridge.claim_task(pool,sealer,host='test',lane='chat',env=brain) is None
        await asyncio.wait_for(waiting.settled.wait(), 5)
        async with pool.acquire() as conn:
            assert await conn.fetchval('SELECT bridge_status FROM nijika_inbox WHERE id=$1',later) == 'cancelled'
            assert await conn.fetchval('SELECT status FROM butler_runs WHERE id=$1',later_run) == 'cancelled'
            assert await conn.fetchval('SELECT status FROM chat_messages WHERE id=$1',pending['id']) == 'stopped'
            assert not await conn.fetchval('SELECT busy_run_id=$1 OR busy_task_id=$2 FROM nijika_bridge_state WHERE id=1',later_run,later)
            assert later_run not in brain.live_runs

            with pytest.raises(ValueError):
                await pc.thread_card(conn,sealer,tid)
            other_tid = await conn.fetchval('INSERT INTO chat_threads DEFAULT VALUES RETURNING id')
        _, _, next_task = await brain._begin_full('ask','owner','其他线程正常继续',None,'fast',{'chat_thread_id':other_tid,'main_thread':False})
        next_claim = await nijika_bridge.claim_task(pool,sealer,host='test',lane='chat',env=brain)
        assert next_claim['task_id'] == next_task
        await nijika_bridge.complete_task(pool,sealer,brain,{'task_id':next_task,'status':'done','reply':'继续'})


@pytest.mark.asyncio(loop_scope="session")
async def test_persona_relationship_does_not_become_nijika_diary_or_quote(pool, clean, settings):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from hakoniwa import daytalk, portrait
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime.now(ZoneInfo('Asia/Tokyo'))
    async with pool.acquire() as c:
        tid = await c.fetchval('INSERT INTO chat_threads DEFAULT VALUES RETURNING id')
        await c.execute("INSERT INTO persona_cards(id,card_sealed,thread_id) VALUES ($1,$2,$3)", 'card_'+'b'*24,sealer.seal('{}'),tid)
        role_run = await c.fetchval("INSERT INTO butler_runs(job,trigger,model,input,summary,status,started_at) VALUES ('ask','owner','hermes-nijika',$1,$2,'done',$3) RETURNING id",sealer.seal('角色私密书签蓝17'),sealer.seal('角色自己的书签回答'),now)
        normal_run = await c.fetchval("INSERT INTO butler_runs(job,trigger,model,input,summary,status,started_at) VALUES ('ask','owner','hermes-nijika',$1,$2,'done',$3) RETURNING id",sealer.seal('虹夏正常散步记录'),sealer.seal('虹夏正常散步回答'),now)
        await c.execute("INSERT INTO chat_messages(thread_id,role,speaker,status,run_id) VALUES ($1,'assistant',$2,'done',$3)",tid,'card_'+'b'*24,role_run)
        lines = await daytalk.lines(c,sealer,now.date(),now.tzinfo)
        assert [r['run_id'] for r in lines] == [normal_run]
        assert '角色' not in str(await daytalk.wsl_context(c,sealer,now.date(),now.tzinfo))
        found,bad = await portrait.find_quotes(c,sealer,['角色私密书签蓝17','虹夏正常散步记录'],now.date(),now.tzinfo)
        assert bad == ['角色私密书签蓝17']
        assert len(found) == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_shared_facts_use_current_ranker_and_live_permission(pool, clean, settings):
    from hakoniwa import clock, context_builder
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await conn.execute('DELETE FROM portrait_items')
        await context_builder.set_mode(conn, 'inject')
        item = await conn.fetchval(
            "INSERT INTO portrait_items(facet,text,quotes,status,share,seen_at,created_on) "
            "VALUES ('want',$1,$2,'confirmed',true,$3,$3) RETURNING id",
            sealer.seal('我想练习陶笛。'), sealer.seal('["旧证据：我喜欢攀岩"]'), clock.today())
        assert await pc._shared_facts(conn, sealer, '陶笛') == [
            {'ref': f'portrait:{item}', 'text': '我想练习陶笛。'}]
        assert not await pc._shared_facts(conn, sealer, '攀岩')
        assert not await pc._shared_facts(conn, sealer, '今天时间怎么样')
        assert sealer._portrait_term_cache
        for mode in ('off', 'shadow'):
            await context_builder.set_mode(conn, mode)
            assert not await pc._shared_facts(conn, sealer, '陶笛')
        await context_builder.set_mode(conn, 'inject')
        await conn.execute('UPDATE portrait_items SET share=false WHERE id=$1', item)
        assert not await pc._shared_facts(conn, sealer, '陶笛')
        await conn.execute("UPDATE portrait_items SET share=true,text=$2 WHERE id=$1", item, sealer.seal('我想练习口琴。'))
        assert not await pc._shared_facts(conn, sealer, '陶笛')
        assert (await pc._shared_facts(conn, sealer, '口琴'))[0]['text'] == '我想练习口琴。'
        await conn.execute("UPDATE portrait_items SET status='dropped' WHERE id=$1", item)
        assert not await pc._shared_facts(conn, sealer, '口琴')


def test_shared_ranker_reuses_ciphertext_cache_and_bounds_hot_decryption(settings, monkeypatch):
    from hakoniwa import clock, context_builder
    sealer = Sealer(settings.seal_key.get_secret_value())
    rows = [dict(id=i, facet='want', status='confirmed', seen_at=clock.today(),
                 text=sealer.seal(f'陶笛练习计划第{i}项')) for i in range(100)]
    tokens = context_builder.portrait_query_terms('陶笛')
    assert len(context_builder.select_portrait_rows(rows, sealer, tokens)) == 2
    opened = []
    original = Sealer.open
    def track(self, sealed):
        opened.append(sealed)
        return original(self, sealed)
    monkeypatch.setattr(Sealer, 'open', track)
    assert len(context_builder.select_portrait_rows(rows, sealer, tokens)) == 2
    assert len(opened) == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_role_chat_turn_preserves_thread_model_and_private_feedback(pool, clean, settings, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from hakoniwa import plain_chat

    sealer = Sealer(settings.seal_key.get_secret_value())
    monkeypatch.setattr(state, "settings", settings.model_copy(update={"persona_preview_enabled": True}), raising=False)
    monkeypatch.setattr(state, "pool", pool, raising=False)
    monkeypatch.setattr(state, "sealer", sealer, raising=False)
    monkeypatch.setattr(plain_chat, "_launch", lambda **kw: SimpleNamespace(message_id=kw["assistant"]["id"]))
    friction = AsyncMock()
    monkeypatch.setattr(plain_chat.growth, "record_friction_signal", friction)
    who = Principal("owner", "accept", frozenset(SCOPES), via="dev")
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        await c.execute("INSERT INTO persona_cards(id,card_sealed,thread_id,status) VALUES ($1,$2,$3,'active')",
                        'card_'+'4'*24, sealer.seal('{"name":"栞"}'), tid)
        original_model = (await plain_chat.load_config(c, sealer)).model_chat
    first = await plain_chat.start_turn(who, tid, None, '【验收】请记住书签', [], "other-model", {})
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT archived FROM chat_threads WHERE id=$1", tid) is False
        assert (await plain_chat.load_config(c, sealer)).model_chat == original_model
        await c.execute("UPDATE chat_messages SET status='stopped',finished_at=now() WHERE id=$1", first.message_id)
    await plain_chat.start_turn(who, tid, first.message_id, '重新说一下我们的私密书签', [], "", {})
    friction.assert_not_awaited()


@pytest.mark.asyncio(loop_scope="session")
async def test_clock_permission_is_bound_to_role_and_checked_at_claim(pool, clean, settings, monkeypatch):
    from hakoniwa import nijika_bridge
    from test_butler import FakeLLM, make_brain

    sealer = Sealer(settings.seal_key.get_secret_value())
    approved = "card_" + "6" * 24
    other = "card_" + "7" * 24
    config = settings.model_copy(update={"persona_preview_enabled": True, "persona_clock_card_id": approved})
    monkeypatch.setattr(state, "settings", config, raising=False)
    brain, _ = await make_brain(pool, config, FakeLLM())
    async with pool.acquire() as c:
        threads = {}
        for card_id in (approved, other):
            tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
            await c.execute("INSERT INTO persona_cards(id,card_sealed,thread_id,status) VALUES ($1,$2,$3,'active')",
                            card_id, sealer.seal('{"name":"玲"}'), tid)
            threads[card_id] = tid

    async def enqueue(card_id):
        ctx = {"chat_thread_id": threads[card_id], "_caller_scopes": ["sealed"], "persona_read_clock": True}
        return (await brain._begin_full("ask", "owner", "東京の時刻は？", None, "fast", ctx))[2]

    async def assert_claim(qid, granted):
        task = await nijika_bridge.claim_task(pool, sealer, host="test", lane="chat")
        assert task["task_id"] == qid
        assert task["context"].get("persona_read_clock", False) is granted
        await nijika_bridge.complete_task(pool, sealer, brain, {"task_id": qid, "status": "done", "reply": "回答"})

    await assert_claim(await enqueue(other), False)
    await assert_claim(await enqueue(approved), True)
    queued_before_revocation = await enqueue(approved)
    config.persona_clock_card_id = ""
    await assert_claim(queued_before_revocation, False)
