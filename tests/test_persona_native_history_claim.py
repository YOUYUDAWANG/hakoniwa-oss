import pytest
import httpx
from starlette.applications import Starlette
from hakoniwa import persona_cards as pc
from hakoniwa.auth import Principal, SCOPES
from hakoniwa.http_core import state
from hakoniwa.seal import Sealer

@pytest.mark.asyncio(loop_scope='session')
async def test_native_history_flag_is_pg_authoritative(pool, clean, settings, monkeypatch):
    sealer=Sealer(settings.seal_key.get_secret_value())
    monkeypatch.setattr(state,'pool',pool,raising=False); monkeypatch.setattr(state,'sealer',sealer,raising=False)
    monkeypatch.setattr(state,'settings',settings.model_copy(update={'persona_preview_enabled':True}),raising=False)
    class Login:
        async def principal(self,*args):return Principal('owner','audit',frozenset(SCOPES),via='dev')
    monkeypatch.setattr(state,'auth',Login(),raising=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=Starlette(routes=pc.routes())),base_url='http://testserver') as client:
        card=(await client.post('/api/persona-cards',json={'name':'合成关系范围','description':'合成'})).json()
        tid=(await client.post(f"/api/persona-cards/{card['id']}/select")).json()['thread_id']
    async with pool.acquire() as c:
        def task():return {'task_id':-1,'kind':'user_chat','prompt':'合成','user_text_length':2,'user_source':'owner','context':{'chat_thread_id':tid,'persona_history_exists':True}}
        async def claim():return await pc.restore_claim(c,sealer,task(),allow_private=True,allow_shared=False)
        assert (await claim())['context']['persona_history_exists'] is False
        await c.execute("INSERT INTO chat_messages(thread_id,role,status,parts) VALUES($1,'assistant','failed',$2)",tid,sealer.seal('[]'))
        assert (await claim())['context']['persona_history_exists'] is False
        await c.execute("INSERT INTO chat_messages(thread_id,role,status,parts) VALUES($1,'assistant','done',$2)",tid,sealer.seal('[{"type":"text","text":"合成关系"}]'))
        assert (await claim())['context']['persona_history_exists'] is True
        await c.execute('UPDATE chat_threads SET archived=true WHERE id=$1',tid)
        assert await claim() is None
