import uuid
import pytest
from hakoniwa import music_control

@pytest.mark.asyncio(loop_scope='session')
async def test_music_command_lease_user_takeover_and_owner(pool, clean):
    sid=str(uuid.uuid4())
    async with pool.acquire() as c:
        rid=await c.fetchval("INSERT INTO butler_runs(job,trigger,status) VALUES('ask','owner','running') RETURNING id")
        assert await music_control.heartbeat(c,sid,'owner:test',{'revision':3,'status':'paused'},True)==[]
        cid=await music_control.enqueue(c,sid,rid,'resume',{},3)
        with pytest.raises(ValueError,match='已提交'):
            await music_control.enqueue(c,sid,rid,'resume',{},3)
        rows=await music_control.heartbeat(c,sid,'owner:test',{'revision':3},True)
        assert rows[0]['id']==cid
        assert await music_control.heartbeat(c,sid,'owner:test',{'revision':4},True)==[]
        assert await c.fetchval('SELECT status FROM music_commands WHERE id=$1',cid)=='superseded'
        with pytest.raises(ValueError,match='不属于'):
            await music_control.heartbeat(c,sid,'owner:other',{'revision':4},True)
        with pytest.raises(ValueError,match='已改变'):
            await music_control.enqueue(c,sid,rid,'resume',{},3)
        await music_control.heartbeat(c,sid,'owner:test',{'revision':4},False)
        with pytest.raises(ValueError,match='停止'):
            await music_control.enqueue(c,sid,rid,'resume',{},4)

@pytest.mark.asyncio(loop_scope='session')
async def test_music_receipt_not_success_until_browser_confirms(pool, clean):
    sid=str(uuid.uuid4())
    async with pool.acquire() as c:
        rid=await c.fetchval("INSERT INTO butler_runs(job,trigger,status) VALUES('ask','owner','running') RETURNING id")
        await music_control.heartbeat(c,sid,'owner:test',{'revision':0},True)
        cid=await music_control.enqueue(c,sid,rid,'resume',{},0)
        assert await c.fetchval('SELECT status FROM music_commands WHERE id=$1',cid)=='pending'
        assert not await music_control.acknowledge(c,sid,'owner:other',cid,{'status':'applied'})
        assert await music_control.acknowledge(c,sid,'owner:test',cid,{'status':'failed','playback_status':'blocked'})
        assert not await music_control.acknowledge(c,sid,'owner:test',cid,{'status':'applied'})
        assert await c.fetchval('SELECT status FROM music_commands WHERE id=$1',cid)=='failed'

@pytest.mark.asyncio(loop_scope='session')
async def test_music_old_heartbeat_cannot_rewind_revision(pool, clean):
    sid=str(uuid.uuid4())
    async with pool.acquire() as c:
        await music_control.heartbeat(c,sid,'owner:test',{'revision':8},True)
        await music_control.heartbeat(c,sid,'owner:test',{'revision':2},True)
        assert await c.fetchval('SELECT revision FROM music_sessions WHERE id=$1',sid)==8

@pytest.mark.asyncio(loop_scope='session')
async def test_cancelled_and_expired_music_commands_do_not_execute(pool, clean):
    sid=str(uuid.uuid4())
    async with pool.acquire() as c:
        rid=await c.fetchval("INSERT INTO butler_runs(job,trigger,status) VALUES('ask','owner','running') RETURNING id")
        await music_control.heartbeat(c,sid,'owner:test',{'revision':0},True)
        cid=await music_control.enqueue(c,sid,rid,'pause',{},0)
        await c.execute('UPDATE butler_runs SET cancel_requested=true WHERE id=$1',rid)
        assert await music_control.heartbeat(c,sid,'owner:test',{'revision':0},True)==[]
        assert await c.fetchval('SELECT status FROM music_commands WHERE id=$1',cid)=='superseded'
        await c.execute("UPDATE music_sessions SET updated_at=now()-interval '30 seconds' WHERE id=$1",sid)
        with pytest.raises(ValueError,match='未连接'):
            await music_control.enqueue(c,sid,rid,'pause',{},0)


def test_handoff_preserves_unlimited_queue_and_merge_pending_picks():
    """跨端接力不再截断 200 首；连续未送达的 push_picks 合并去重不静默覆盖。"""
    songs = [{'id': f's{i}', 'title': f'歌{i}', 'duration': 200} for i in range(350)]
    doc = music_control._clean_handoff({'queue': songs, 'queue_index': 260, 'song': songs[260], 'status': 'playing'})
    assert len(doc['queue']) == 350 and doc['queue_index'] == 260 and doc['song']['id'] == 's260'

    a = [{'id': 's1'}, {'id': 's2'}]
    b = [{'id': 's2'}, {'id': 's3'}]
    assert [x['id'] for x in music_control._merge_pending_picks(a, b, position='next')] == ['s2', 's3', 's1']
    assert [x['id'] for x in music_control._merge_pending_picks(a, b, position='tail')] == ['s1', 's2', 's3']


@pytest.mark.asyncio(loop_scope='session')
async def test_readonly_ios_heartbeat_never_hijacks_enabled_desktop_session(pool, clean):
    desktop_sid = str(uuid.uuid4())
    ios_sid = str(uuid.uuid4())
    async with pool.acquire() as c:
        await music_control.heartbeat(
            c, desktop_sid, 'owner',
            {'revision': 1, 'status': 'paused', 'song': {'id': 's1', 'title': '歌A', 'artist': '歌手'}},
            True,
        )
        # Newer iOS read-only foreground heartbeat must not steal enabled=True control routing
        await music_control.heartbeat(
            c, ios_sid, 'owner',
            {'revision': 9, 'status': 'playing', 'song': {'id': 's2', 'title': '歌B', 'artist': '歌手'}},
            False,
        )
        picked = await music_control.push_picks(
            c, [{'id': 's3', 'title': '歌C', 'artist': '歌手'}], owner='owner', position='next',
        )
        ctrl = await music_control.push_control(c, 'resume', owner='owner')
        assert picked['queued'] is True and picked['session'] == desktop_sid
        assert ctrl['queued'] is True and ctrl['session'] == desktop_sid
