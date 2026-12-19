import pytest
from hakoniwa import http_core, nijika_bridge, nijika_mcp, plain_chat
from hakoniwa.auth import Principal, SCOPES
from test_plain_chat import Gateway, chat_clean, running


@pytest.mark.asyncio(loop_scope='session')
async def test_nijika_actions_and_subconscious_do_not_adopt_persona_run(pool, chat_clean, settings, monkeypatch):
    async with running(settings, monkeypatch, Gateway()):
        st=http_core.state;seal=st.sealer
        async with pool.acquire() as c:
            tid=await c.fetchval('INSERT INTO chat_threads(title) VALUES ($1) RETURNING id',seal.seal('角色'))
            pid='card_'+'e'*24
            await c.execute("INSERT INTO persona_cards(id,card_sealed,status,thread_id) VALUES ($1,$2,'active',$3)",pid,seal.seal('{}'),tid)
            rid=await c.fetchval("INSERT INTO butler_runs(job,trigger,model,input,status) VALUES ('ask','owner','hermes-nijika',$1,'running') RETURNING id",seal.seal('角色私聊的决定原话'))
            await c.execute("INSERT INTO chat_messages(thread_id,role,speaker,parts,status,run_id) VALUES ($1,'assistant',$2,$3,'streaming',$4)",tid,pid,plain_chat._seal_parts(seal,[]),rid)
            qid=await c.fetchval("INSERT INTO nijika_inbox(sender,task_kind,bridge_status,run_id,payload) VALUES ('owner','user_chat','claimed',$1,$2::jsonb) RETURNING id",rid,{'context':{'chat_thread_id':tid}})
            await c.execute('UPDATE nijika_bridge_state SET busy_run_id=$1,busy_task_id=$2 WHERE id=1',rid,qid)
            monkeypatch.setattr(nijika_bridge,'current_mcp_turn_meta',lambda: {})
            assert await nijika_mcp._resolve_effective_run(c,st,None)==(None,'','',{})
            assert await nijika_mcp._resolve_effective_run(c,st,rid)==(None,'','',{})
        monkeypatch.setattr(nijika_bridge,'current_mcp_turn_meta',lambda: {'run_id':rid,'task_id':qid,'lane':'chat'})
        her=Principal('key','nijika',frozenset(SCOPES))
        portrait_result=await nijika_mcp.nijika_portrait_op(st,her,op='confirm',item_id=999999)
        assert not portrait_result['ok']
        result=await nijika_mcp.nijika_subconscious_op(st,her,task='查一下当前决定')
        assert not result['ok']
        async with pool.acquire() as c:
            assert not await c.fetchval("SELECT 1 FROM nijika_inbox WHERE sender='subconscious'")
