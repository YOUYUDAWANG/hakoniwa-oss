import copy
import importlib.util
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from hakoniwa import clock, context_builder, persona_cards as pc
from hakoniwa.http_core import state
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope='session')
@pytest.mark.parametrize('change', ['unshare','drop','correct','expire','off','permission'])
async def test_claim_invalidates_only_this_threads_delivered_versions(pool, clean, settings, monkeypatch, change):
    sealer = Sealer(settings.seal_key.get_secret_value())
    monkeypatch.setattr(state, 'settings', settings.model_copy(update={'persona_preview_enabled':True}), raising=False)
    async with pool.acquire() as c:
        await context_builder.set_mode(c, 'inject')
        tid = await c.fetchval('INSERT INTO chat_threads(title) VALUES ($1) RETURNING id', sealer.seal('合成角色'))
        await c.execute("INSERT INTO persona_cards(id,card_sealed,status,thread_id) VALUES ($1,$2,'active',$3)", 'card_'+f'{tid:024x}',sealer.seal('{"name":"栞"}'),tid)
        item = await c.fetchval("INSERT INTO portrait_items(facet,text,quotes,status,share,seen_at,created_on) VALUES ('state',$1,$2,'confirmed',true,$3,$3) RETURNING id",sealer.seal('陶笛练习选白釉'),sealer.seal('[]'),clock.today())
        async def claim(allowed=True):
            qid = await c.fetchval("INSERT INTO nijika_inbox(task_kind,bridge_status,payload) VALUES ('user_chat','claimed',$1::jsonb) RETURNING id",{'context':{'chat_thread_id':tid}})
            task={'task_id':qid,'context':{'chat_thread_id':tid},'prompt':'陶笛','user_text_length':2,'user_source':'owner','kind':'user_chat'}
            return await pc.restore_claim(c,sealer,task,allow_private=True,allow_shared=allowed)
        first = await claim()
        ref = first['context']['portrait_refs'][0]
        await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1",first['task_id'])
        await c.execute("INSERT INTO nijika_inbox(task_kind,bridge_status,payload) VALUES ('user_chat','done',$1::jsonb)",{'context':{'chat_thread_id':tid+999},'portrait_refs':['portrait:999999:other']})
        if change=='unshare': await c.execute('UPDATE portrait_items SET share=false WHERE id=$1',item)
        elif change=='drop': await c.execute("UPDATE portrait_items SET status='dropped' WHERE id=$1",item)
        elif change=='correct': await c.execute('UPDATE portrait_items SET text=$2 WHERE id=$1',item,sealer.seal('陶笛练习选黑釉'))
        elif change=='expire': await c.execute('UPDATE portrait_items SET seen_at=$2 WHERE id=$1',item,clock.today()-timedelta(days=700))
        elif change=='off': await context_builder.set_mode(c,'off')
        second=await claim(change!='permission')
        assert second['context']['withdrawn_portrait_refs']==[ref]
        assert '白釉' not in str(second)
        if change=='correct':
            assert second['context']['portrait_refs'] and second['context']['portrait_refs'] != [ref]
            assert '黑釉' in str(second)
        else: assert not second['context'].get('portrait_refs')


def test_request_view_omits_bound_answer_but_preserves_visible_history():
    path=Path(__file__).resolve().parents[1]/'deploy/runtime/nijika_turn_blocks.py'
    spec=importlib.util.spec_from_file_location('persona_turn_blocks',path)
    blocks=importlib.util.module_from_spec(spec);spec.loader.exec_module(blocks)
    captured=[]
    class Engine:
        def select_context(self, messages, **kwargs):
            captured.append(kwargs['conversation_messages'])
            return messages
    agent=SimpleNamespace(context_compressor=Engine())
    history=[{'role':'user','content':'陶笛如何安排','display_metadata':{'portrait_refs':['portrait:1:old']}},
             {'role':'assistant','content':'按白釉安排。'},
             {'role':'user','content':'今天读书'}, {'role':'assistant','content':'读两页。'},
             {'role':'user','content':'再说一下安排'}]
    saved=copy.deepcopy(history)
    wire=[{k:v for k,v in m.items() if k!='display_metadata'} for m in history]
    with blocks.request_context(agent,'',withdrawn_portrait_refs=['portrait:1:old'],omit_withdrawn_replies=True):
        view=agent.context_compressor.select_context(wire,conversation_messages=history,incoming_message=history[-1],budget_tokens=10000)
    assert '白釉' not in str(view) and '白釉' not in str(captured)
    assert '陶笛如何安排' in str(view) and '读两页' in str(view)
    assert history == saved
