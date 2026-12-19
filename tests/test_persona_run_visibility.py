import pytest
from hakoniwa import http_core, plain_chat, mcp_tools
from hakoniwa.auth import Principal, SCOPES
from test_plain_chat import Gateway, chat_clean, running


@pytest.mark.asyncio(loop_scope='session')
async def test_generic_run_views_keep_persona_private(pool, chat_clean, settings, monkeypatch):
    async with running(settings, monkeypatch, Gateway()) as client:
        class Login:
            who = Principal('owner', 'test', frozenset(SCOPES), via='dev')
            async def principal(self, *_): return self.who
        login = Login()
        monkeypatch.setattr(http_core.state, 'auth', login)
        async with pool.acquire() as c:
            seal = http_core.state.sealer
            tid = await c.fetchval('INSERT INTO chat_threads(title) VALUES ($1) RETURNING id', seal.seal('角色'))
            pid = 'card_' + 'd' * 24
            await c.execute("INSERT INTO persona_cards(id,card_sealed,status,thread_id) VALUES ($1,$2,'paused',$3)", pid, seal.seal('{}'), tid)
            ids = []
            for text in ('角色私密书签', '虹夏正常回复'):
                ids.append(await c.fetchval("INSERT INTO butler_runs(job,trigger,model,input,summary,status,finished_at) VALUES ('ask','owner','hermes-nijika',$1,$1,'done',now()) RETURNING id", seal.seal(text)))
            await c.execute("INSERT INTO chat_messages(thread_id,role,speaker,parts,status,run_id) VALUES ($1,'assistant',$2,$3,'done',$4)", tid, pid, plain_chat._seal_parts(seal,[{'type':'text','text':'角色私密书签'}]), ids[0])
        for who in [Principal('owner','guest',frozenset(SCOPES),via='viewer'), Principal('key','owner',frozenset(SCOPES))]:
            login.who = who
            listing = await client.get('/api/butler')
            assert listing.status_code == 200
            assert '角色私密书签' not in listing.text
            assert '虹夏正常回复' in listing.text
            for suffix in ('', '/events'):
                assert (await client.get(f'/api/butler/runs/{ids[0]}{suffix}')).status_code == 404
                assert (await client.get(f'/api/butler/runs/{ids[1]}{suffix}')).status_code == (200 if who.kind == 'owner' else 404)
            assert (await client.post('/api/butler/run', json={'job': 'ask', 'thread': ids[0], 'text': '继续'})).status_code == 404
            with pytest.raises(mcp_tools.ToolError, match='没有这一轮'):
                await mcp_tools._butler(who, 'ask', '继续', ids[0])
            if who.kind == 'owner':
                assert '角色私密书签' not in (await client.get('/api/butler/ops')).text
        login.who = Principal('owner','test',frozenset(SCOPES),via='dev')
        for suffix in ('', '/events'):
            response = await client.get(f'/api/butler/runs/{ids[0]}{suffix}')
            assert response.status_code == 200 and '角色私密书签' in response.text
