import json
import pytest
from hakoniwa.chat_scope import scope_key, scoped_parent
class Seal:
    def open(self,raw): return raw
class Conn:
    def __init__(self,scope): self.scope=scope
    async def fetchval(self,*args): return json.dumps({'chat_scope':self.scope})
@pytest.mark.asyncio
async def test_page_and_song_boundaries():
    music={'area':'music','object':'song-1'}
    assert await scoped_parent(Conn(None),Seal(),289,music) is None
    assert await scoped_parent(Conn({'area':'calendar','object':''}),Seal(),289,music) is None
    assert await scoped_parent(Conn(music),Seal(),294,music)==294
    assert await scoped_parent(Conn(music),Seal(),294,{'area':'music','object':'song-2'}) is None
    assert await scoped_parent(Conn(None),Seal(),289,None)==289

def test_scope_is_bounded():
    assert scope_key({'area':'music','object':'x'*200})=={'area':'music','object':'x'*160}
    assert scope_key('music') is None

@pytest.mark.asyncio(loop_scope='session')
async def test_real_bridge_prompt_does_not_carry_wrong_thread(pool, clean, settings, monkeypatch):
    import httpx
    from hakoniwa import server, nenrin
    from hakoniwa.auth import create_key
    from fakes import FakeNenrin
    fake=FakeNenrin();real=nenrin.NenrinClient
    monkeypatch.setattr(server,'NenrinClient',lambda s:real(s,transport=httpx.MockTransport(fake.handler)))
    app=server.build_app(settings.model_copy(update={'dev_owner':True}))
    async with pool.acquire() as c:
        key=await create_key(c,'scope-bridge',['nijika'])
    headers={'Authorization':'Bearer '+key}
    async with app.router.lifespan_context(app):
      async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app,client=('127.0.0.1',5000)),base_url='http://testserver') as client:
        await client.post('/api/nijika/bridge/poll',json={'host':'test','wait_sec':0},headers=headers)
        async with server.state.pool.acquire() as c:
            previous=await c.fetchval("INSERT INTO butler_runs(job,trigger,status,input,summary) VALUES('ask','owner','done',$1,$2) RETURNING id",server.state.sealer.seal('私密日记旧话题'),server.state.sealer.seal('旧日历回答'))
        r=await client.post('/api/butler/run',json={'job':'ask','text':'歌词错了','thread':previous,'reply_form':'bubble','chat_scope':{'area':'music','object':'song-a'},'focus_context':{'kind':'song','id':'song-a','title':'测试歌A','subtitle':'测试歌手'}})
        assert r.status_code==200,r.text
        rid=r.json()['run']
        task=(await client.post('/api/nijika/bridge/poll',json={'host':'test','wait_sec':0,'lane':'chat'},headers=headers)).json()['task']
        assert task['context']['conversation_root']==rid
        assert task['context']['thread_id'] is None
        assert 'space_presence' not in task['context']
        assert '测试歌A' in task['prompt']
        assert '私密日记旧话题' not in task['prompt']
        assert '旧日历回答' not in task['prompt']
