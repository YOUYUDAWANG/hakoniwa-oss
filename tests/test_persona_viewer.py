import json
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
from starlette.testclient import TestClient

from hakoniwa import apns, interrupt_bandit, nijika_inner, plain_chat, viewer
from hakoniwa.seal import Sealer
from test_viewer import app, ORIGIN


@pytest.mark.asyncio(loop_scope='session')
async def test_real_viewer_cannot_read_persona_catalog_threads_messages_or_search(pool, clean, settings, app, monkeypatch):
    sealer=Sealer(settings.seal_key.get_secret_value())
    rows=[]
    async with pool.acquire() as c:
        for role in (False,True):
            marker='角色私密蓝书签' if role else '虹夏公开蓝书签'
            tid=await c.fetchval('INSERT INTO chat_threads(title,unread_at) VALUES ($1,now()) RETURNING id',sealer.seal(marker))
            rid=await c.fetchval("INSERT INTO butler_runs(job,trigger,model,input,status) VALUES ('ask','owner','hermes-nijika',$1,'done') RETURNING id",sealer.seal(marker))
            uid=await c.fetchval("INSERT INTO chat_messages(thread_id,role,speaker,status,parts) VALUES ($1,'user','user','done',$2) RETURNING id",tid,sealer.seal(json.dumps([{'type':'text','text':marker}])))
            mid=await c.fetchval("INSERT INTO chat_messages(thread_id,parent_id,role,speaker,status,parts,run_id) VALUES ($1,$2,'assistant',$3,'done',$4,$5) RETURNING id",tid,uid,'card_'+'7'*24 if role else 'nijika',sealer.seal(json.dumps([{'type':'text','text':marker}])),rid)
            if role:await c.execute('INSERT INTO persona_cards(id,card_sealed,thread_id) VALUES ($1,$2,$3)','card_'+'7'*24,sealer.seal(json.dumps({'name':'蓝书签角色','description':'私密角色'})),tid)
            task_id=await c.fetchval("INSERT INTO nijika_inbox(sender,priority,content,task_kind,bridge_status,run_id) VALUES ('owner','normal','','user_chat','claimed',$1) RETURNING id",rid)
            rows.append((tid,mid,rid,task_id))
        reflection = str(await nijika_inner.lookback(c,sealer))
        assert '角色私密' not in reflection and '虹夏公开' in reflection
        token=await viewer.create(c,'persona-boundary')
        assert len(await plain_chat.search_threads(c,sealer,'蓝书签',include_personas=True))==2
        assert len(await plain_chat.search_threads(c,sealer,'蓝书签'))==1
    normal,private=rows
    sync,enqueue=AsyncMock(return_value=0),AsyncMock(return_value=0)
    prog={'bridge_status':'claimed','task_kind':'user_chat','created_at':datetime.now(timezone.utc)-timedelta(minutes=5)}
    with monkeypatch.context() as m:
        m.setattr(apns,'sync_live_lane',sync);m.setattr(apns,'enqueue_for_active_endpoints',enqueue)
        m.setattr(apns,'is_user_active_in_space',AsyncMock(return_value=False))
        async with pool.acquire() as c:
            await apns.notify_nijika_progress(c,task_id=private[3],prog_row=prog,body={})
        await apns.notify_nijika_complete(pool,task_id=private[3],inbox_row=prog,raw_status='done',reply_text='角色私密',told=None,ctx_dict={},resolved_run_id=private[2])
        sync.assert_not_awaited();enqueue.assert_not_awaited()
        async with pool.acquire() as c:
            await apns.notify_nijika_progress(c,task_id=normal[3],prog_row=prog,body={})
        await apns.notify_nijika_complete(pool,task_id=normal[3],inbox_row=prog,raw_status='done',reply_text='虹夏公开',told=None,ctx_dict={},resolved_run_id=normal[2])
        # 2026-12-07：notify_nijika_progress 不再发「小夏在整理」远程灵动岛横幅，仅 complete 触发 1 次收岛对账
        assert sync.await_count==1
        enqueue.assert_awaited_once()

    with TestClient(app,raise_server_exceptions=False) as tc:
        assert tc.post(viewer.EXCHANGE_PATH,json={'token':token},headers={'Origin':ORIGIN}).status_code==200
        assert tc.get('/api/persona-cards').status_code==403
        for suffix in ('','?q=蓝书签','?pins=1&include_probe=1'):
            r=tc.get('/api/chat/threads'+suffix)
            assert r.status_code==200,r.text
            assert '角色私密' not in r.text
            assert normal[0] in [t['id'] for t in r.json()['threads']]
        assert tc.get('/api/chat/unread').json()['threads']==1
        assert tc.get('/api/chat/current').json()['thread']['id']==normal[0]
        for path in (f'/api/chat/threads/{private[0]}',f'/api/chat/threads/by-root/{private[2]}',f'/api/chat/side?thread={private[0]}',f'/api/chat/messages/{private[1]}/events',f'/api/chat/watch-reply/{private[1]}'):
            r=tc.get(path)
            assert r.status_code==404,(path,r.text)
            assert '角色私密' not in r.text
        # A live cached job must not bypass the database ownership check.
        with monkeypatch.context() as m:
            m.setitem(plain_chat._jobs,private[1],SimpleNamespace(closed=False,finished=False))
            assert tc.get(f'/api/chat/messages/{private[1]}/events').status_code==404
        for path in (f'/api/chat/threads/{normal[0]}',f'/api/chat/messages/{normal[1]}/events',f'/api/chat/watch-reply/{normal[1]}'):
            r=tc.get(path);assert r.status_code==200,(path,r.text)
            assert '虹夏公开' in r.text
        r=tc.get('/api/cellar/search',params={'q':'蓝书签','kind':'chat'})
        assert r.status_code==200,r.text
        assert '角色私密' not in r.text and '虹夏公开' in r.text


@pytest.mark.asyncio(loop_scope='session')
async def test_persona_chat_does_not_change_nijika_interrupt_context(pool, clean, settings):
    sealer=Sealer(settings.seal_key.get_secret_value())
    now=datetime.now(timezone.utc)
    async with pool.acquire() as c:
        tid=await c.fetchval('INSERT INTO chat_threads DEFAULT VALUES RETURNING id')
        await c.execute('INSERT INTO persona_cards(id,card_sealed,thread_id) VALUES ($1,$2,$3)','card_'+'6'*24,sealer.seal('{}'),tid)
        await c.execute("INSERT INTO chat_messages(thread_id,role,speaker,parts,status,created_at) VALUES ($1,'user','user',$2,'done',$3)",tid,sealer.seal(json.dumps([{'type':'text','text':'角色私密'}])),now)
        with_role=await interrupt_bandit.extract_context(c,sealer,now=now)
        await c.execute('DELETE FROM chat_messages WHERE thread_id=$1',tid)
        without_role=await interrupt_bandit.extract_context(c,sealer,now=now)
        assert with_role==without_role
