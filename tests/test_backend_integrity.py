"""Read-only review reproductions; writes go ONLY to a dedicated disposable test DB."""
import asyncio
import io
import json
from dataclasses import replace
from datetime import datetime, timezone

import httpx
import pytest
from PIL import Image
from starlette.testclient import TestClient

from hakoniwa import domains, goal_sync, nenrin, server, mailbox, attachments
from hakoniwa.auth import create_key
from hakoniwa import card_actions as actions, confirm_cards as items
from hakoniwa.brain import schedule
from hakoniwa.brain.llm import Config, LLM, LLMError, save_config
from test_butler import FakeLLM, make_brain, OWNER, TODAY
from fakes import FakeNenrin

@pytest.mark.asyncio(loop_scope='session')
async def test_goal_update_remains_pending_during_remote_request(pool,clean,settings):
    brain,_=await make_brain(pool,settings,FakeLLM())
    async with pool.acquire() as c:
        g=await domains.create(c,domains.COLLECTIONS['goals'],{'title':'版本A','area':'学习'},brain.sealer,'owner','web')
        await goal_sync.mark(c,g['id'],OWNER)
        sent=[]
        class Remote:
            async def write_fact(self,**kw):
                sent.append(kw['text'])
                async with pool.acquire() as c2:
                    await domains.update(c2,domains.COLLECTIONS['goals'],g['id'],{'title':'版本B'},brain.sealer, actor="test")
                    await goal_sync.mark(c2,g['id'],OWNER)
                return {'fact':{'id':999,'version':1}}
        await goal_sync.push(c,Remote(),g['id'],TODAY.isoformat())
        now=dict(await c.fetchrow('SELECT title,sync_state,nenrin_fact FROM goals WHERE id=$1',g['id']))
        assert '版本A' in sent[0] and now['title']=='版本B' and now['sync_state']=='pending'
    await brain.nenrin.aclose()

@pytest.mark.asyncio(loop_scope='session')
async def test_undo_preserves_later_added_fields(pool,clean,settings):
    brain,_=await make_brain(pool,settings,FakeLLM())
    async with pool.acquire() as c:
        _,undo,_=await actions.execute(c,brain.env(),{'type':'add','collection':'people','data':{'name':'测试人物'}},OWNER,'review')
        await domains.update(c,domains.COLLECTIONS['people'],undo['id'],{'note':'后来补充的重要资料'},brain.sealer, actor="test")
        with pytest.raises(actions.ActionError):
            await actions.undo(c,brain.env(),undo)
        assert (await domains.get(c,domains.COLLECTIONS['people'],undo['id'],brain.sealer))['note']=='后来补充的重要资料'
    await brain.nenrin.aclose()

@pytest.mark.asyncio(loop_scope='session')
async def test_schedule_claim_is_atomic(pool,clean):
    async with pool.acquire() as c1,pool.acquire() as c2:
        results=await asyncio.gather(*[schedule._claim(c,'evening','2026-11-08',datetime(2026,11,8,23,tzinfo=timezone.utc)) for c in (c1,c2)])
        assert sorted(results)==[False,True]
        assert await c1.fetchval("SELECT attempts FROM butler_schedule WHERE job='evening'")==1

@pytest.mark.asyncio
async def test_stream_503_retries_before_data():
    calls=[]
    def handler(req):
        calls.append(1)
        if len(calls)==1:return httpx.Response(503,text='temporary')
        return httpx.Response(200,json={'choices':[{'message':{'content':'恢复成功'},'finish_reason':'stop'}]})
    cfg=Config('openai','https://test','fake','m','m',True)
    client=LLM(cfg,transport=httpx.MockTransport(handler))
    async def emit(t):pass
    r=await client.chat('m','sys',[],[],on_text=emit)
    assert len(calls)==2 and r.text=='恢复成功'
    await client.aclose()
    calls.clear();client=LLM(cfg,transport=httpx.MockTransport(handler))
    r=await client.chat('m','sys',[],[])
    assert r.text=='恢复成功' and len(calls)==2
    await client.aclose()

@pytest.mark.asyncio(loop_scope='session')
async def test_failed_second_page_is_accounted(pool,clean,settings,monkeypatch):
    # 第二页空+length 会触发 llm.chat 加大额度再要一次；剧本里再放一条空回复，避免重试落到默认「完了」把附件误存进去
    model=FakeLLM(['第一张识别成功',{'empty':'length'},{'empty':'length'}]);brain,_=await make_brain(pool,settings,model)
    from hakoniwa import ops_health
    ops_health.bind_pool(pool)   # 用量读 model_calls（规范 8）：LLM.chat 用这个池记账
    monkeypatch.setattr(attachments,'extract',lambda *a:[('image','fake'),('image','fake')])
    try:
        with pytest.raises(ValueError,match='识别未完成'):
            await attachments.ingest(pool,brain.sealer,brain,'owner','scan.pdf',b'fake')
        async with pool.acquire() as c:
            count=await c.fetchval('SELECT count(*) FROM chat_attachments')
            usage=await brain.usage(c)
    finally:
        ops_health.bind_pool(None)
    assert len(model.requests)==3 and count==0 and usage['today']['tokens']==360
    assert usage['today']['by_purpose']['attachments.read']['tokens']==360
    await brain.nenrin.aclose()

@pytest.mark.asyncio(loop_scope='session')
async def test_local_write_rolls_back_if_receipt_fails(pool,clean,settings):
    brain,_=await make_brain(pool,settings,FakeLLM())
    async with pool.acquire() as c:
        iid=await items.create(c,brain.sealer,run_id=None,key='review:commit',mode='suggested',kind='目标',title='建立目标',why='',action={'type':'add','collection':'goals','data':{'title':'崩溃窗口目标','area':'学习'}},status='open')
        class BrokenReceipt:
            def __getattr__(self,k):return getattr(c,k)
            async def execute(self,sql,*args):
                if sql.startswith('UPDATE butler_items SET status=$2, result=$3'):raise RuntimeError('synthetic process failure before receipt')
                return await c.execute(sql,*args)
        with pytest.raises(RuntimeError):await items.decide(BrokenReceipt(),brain.env(),iid,'accept',OWNER)
        assert await c.fetchval('SELECT count(*) FROM goals')==0
        assert await c.fetchval('SELECT status FROM butler_items WHERE id=$1',iid)=='running'
    await brain.nenrin.aclose()

@pytest.mark.asyncio(loop_scope='session')
async def test_key_cannot_inherit_another_principals_thread(pool,clean,settings):
    model=FakeLLM(['知道了']);brain,_=await make_brain(pool,settings,model)
    async with pool.acquire() as c:
        rid=await c.fetchval("INSERT INTO butler_runs(job,trigger,status,input) VALUES('ask','owner','done',$1) RETURNING id",brain.sealer.seal('PRIVATE_OWNER_CHAT_742'))
    with pytest.raises(ValueError,match='无权'):
        await brain.run('ask','key:other-agent','接着上面的话解释',thread_id=rid)
    assert not model.requests
    await brain.nenrin.aclose()

@pytest.mark.asyncio(loop_scope='session')
async def test_goal_pending_new_revision_is_sent_on_next_push(pool,clean,settings):
    brain,_=await make_brain(pool,settings,FakeLLM())
    sent=[]
    async with pool.acquire() as c:
        g=await domains.create(c,domains.COLLECTIONS['goals'],{'title':'原目标','area':'学习'},brain.sealer,'owner','web')
        class Remote:
            async def write_fact(self,**kw):
                sent.append(kw)
                if len(sent)==1:
                    async with pool.acquire() as c2:
                        await domains.update(c2,domains.COLLECTIONS['goals'],g['id'],{'title':'新目标'},brain.sealer, actor="test")
                return {'fact':{'id':900+len(sent),'version':1}}
        remote=Remote()
        await goal_sync.push(c,remote,g['id'],TODAY.isoformat())
        await goal_sync.push(c,remote,g['id'],TODAY.isoformat())
        assert '新目标' in sent[1]['text'] and sent[1]['supersedes']==901
        assert await c.fetchval('SELECT sync_state FROM goals WHERE id=$1',g['id'])=='ok'
    await brain.nenrin.aclose()

@pytest.mark.asyncio(loop_scope='session')
async def test_live_schedule_lock_prevents_expired_retry_overlap(pool,clean,settings,monkeypatch):
    brain,_=await make_brain(pool,settings,FakeLLM())
    async with pool.acquire() as c:
        await c.execute("SELECT pg_advisory_lock(hashtext('alife.schedule'))")
        try:
            assert await schedule.tick(brain,datetime(2026,11,8,23,tzinfo=timezone.utc))==[]
        finally:
            await c.execute("SELECT pg_advisory_unlock(hashtext('alife.schedule'))")
    await brain.nenrin.aclose()

@pytest.mark.asyncio(loop_scope='session')
async def test_mixed_ancestry_thread_rejected(pool,clean,settings):
    brain,_=await make_brain(pool,settings,FakeLLM())
    async with pool.acquire() as c:
        first=await c.fetchval("INSERT INTO butler_runs(job,trigger,status) VALUES('ask','owner','done') RETURNING id")
        second=await c.fetchval("INSERT INTO butler_runs(job,trigger,status,thread_id) VALUES('ask','key:test','done',$1) RETURNING id",first)
    with pytest.raises(ValueError,match='无权'):
        await brain.run('ask','key:test','继续',thread_id=second)
    await brain.nenrin.aclose()
