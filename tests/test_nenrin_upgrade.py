"""Real two-database change-feed upgrade; no production state or credentials."""
from datetime import date, datetime, timezone
import os

import asyncpg
import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from hakoniwa import events, follow
from hakoniwa.nenrin import NenrinClient


# 双服务验收：要另备一个年轮测试库（NENRIN_TEST_DATABASE_URL）和装着年轮的环境，平常的全量跑不了。
# 没备库时这条不收集，不写成 pytest.skip：上线门禁要求零跳过，skip 会让全量永远不是全绿（2026-11-22）。
if not os.environ.get("NENRIN_TEST_DATABASE_URL"):
    __test__ = False


@pytest.mark.asyncio(loop_scope="session")
async def test_legacy_replay_preserves_newer_goal_and_logs_once(pool, clean, settings):
    pytest.importorskip("nenrin")
    from nenrin import db as ndb, repo, feeds
    dsn = os.environ["NENRIN_TEST_DATABASE_URL"]
    # Both DSNs must point to the explicitly provisioned, separate test databases.
    assert dsn.endswith('/nenrin_closeout') and settings.dsn.endswith('/hakoniwa_follow')
    c = await asyncpg.connect(dsn)
    await c.execute('DROP SCHEMA public CASCADE; CREATE SCHEMA public')
    await c.close()
    await ndb.migrate(dsn)
    np = await ndb.create_pool(dsn)
    async def endpoint(request):
        async with np.acquire() as nc:
            return JSONResponse(await feeds.changes(nc, None, request.query_params.get('after'), int(request.query_params.get('limit',500))))
    client = NenrinClient(settings, transport=httpx.ASGITransport(app=Starlette(routes=[Route('/v1/changes',endpoint)])))
    try:
        async with np.acquire() as nc:
            p=await repo.upsert_project(nc,'升级测试')
            old,_=await repo.insert_fact(nc,project=p,category='decision',text='迁移验证目标 状态完成',source_kind='agent_report',evidence_date=date(2026,11,13),created_by='external',source_client_id=None)
            progress,_=await repo.insert_fact(nc,project=p,category='verified',text='迁移验证目标 已完成一次验证',source_kind='agent_report',evidence_date=date(2026,11,13),created_by='external',source_client_id=None)
            legacy=feeds.encode_cursor(datetime.now(timezone.utc),'created',progress.id)
        async with pool.acquire() as hc:
            gid=await hc.fetchval("INSERT INTO goals(title,nenrin_fact,nenrin_version,created_by) VALUES ('迁移验证目标',$1,1,'owner') RETURNING id",old.id)
            # follow 以前那份游标也在：第一次拉时并进事件那一份（两份一样，取较早的）
            await hc.execute("INSERT INTO settings(key,value,updated_by) VALUES ($1,$2,'test')",events.FOLLOW_CURSOR_KEY,legacy)
        from test_flow import _env
        event_env=_env(pool,settings); event_env.nenrin=client
        async with pool.acquire() as hc:
            await hc.execute("INSERT INTO settings(key,value,updated_by) VALUES ($1,$2,'test')",events.CURSOR_KEY,legacy)
        await events.pull_nenrin(event_env)
        async with pool.acquire() as hc:
            assert await hc.fetchval("SELECT count(*) FROM events WHERE source='nenrin' AND status='ignored'")==2
            assert await hc.fetchval("SELECT count(*) FROM events WHERE source='nenrin' AND status='new'")==0
            assert await hc.fetchval("SELECT count(*) FROM events WHERE source='hakoniwa' AND kind='nenrin.reset'")==1
            assert await hc.fetchval("SELECT value FROM settings WHERE key=$1",events.FOLLOW_CURSOR_KEY+'.merged')==legacy
        # Repeat from legacy to model a retry/replay: neither state nor logs may regress/duplicate.
        async with pool.acquire() as hc:
            assert await hc.fetchval('SELECT status FROM goals WHERE id=$1',gid)=='进行中'
            assert await hc.fetchval('SELECT count(*) FROM goal_logs WHERE goal_id=$1',gid)==1
            await hc.execute('UPDATE settings SET value=$2 WHERE key=$1',events.CURSOR_KEY,legacy)
        await events.pull_nenrin(event_env)
        async with pool.acquire() as hc:
            assert await hc.fetchval('SELECT status FROM goals WHERE id=$1',gid)=='进行中'
            assert await hc.fetchval('SELECT count(*) FROM goal_logs WHERE goal_id=$1',gid)==1
        # Late commit after the consumer advanced must arrive and produce one more log.
        async with np.acquire() as a, np.acquire() as b:
            tx=a.transaction(); await tx.start()
            late,_=await repo.insert_fact(a,project=p,category='verified',text='迁移验证目标 晚提交结果',source_kind='agent_report',evidence_date=date(2026,11,13),created_by='external',source_client_id=None)
            await repo.insert_fact(b,project=p,category='background',text='不相关先提交',source_kind='agent_report',evidence_date=date(2026,11,13),created_by='external',source_client_id=None)
            await events.pull_nenrin(event_env)
            await tx.commit()
        await events.pull_nenrin(event_env)
        await events.pull_nenrin(event_env)
        await events.pull_nenrin(event_env)
        await events.pull_nenrin(event_env)
        async with pool.acquire() as hc:
            assert await hc.fetchval("SELECT count(*) FROM events WHERE source='nenrin'")==4
            assert await hc.fetchval("SELECT count(*) FROM events WHERE source='nenrin' AND status='new'")==2
            assert await hc.fetchval("SELECT count(*) FROM events WHERE source='hakoniwa' AND kind='nenrin.reset'")==1   # 同一个旧游标只记一笔
            assert await hc.fetchval('SELECT count(*) FROM goal_logs WHERE goal_id=$1',gid)==2
            assert await hc.fetchval('SELECT status FROM goals WHERE id=$1',gid)=='进行中'
    finally:
        await client.aclose()
        await np.close()

@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize('relation',['newer','same','missing'])
async def test_current_or_legacy_goal_status_applies(pool,clean,relation):
    from datetime import timedelta
    async with pool.acquire() as c:
        gid=await c.fetchval("INSERT INTO goals(title,nenrin_fact,nenrin_version,created_by) VALUES ('合法状态变更',123,1,'owner') RETURNING id")
        updated=await c.fetchval('SELECT updated_at FROM goals WHERE id=$1',gid)
        f={'id':123,'text':'合法状态变更 状态完成','category':'decision','created_by':'external'}
        if relation!='missing': f['created_at']=(updated+timedelta(seconds=1) if relation=='newer' else updated).isoformat()
        await follow.sync_goal_facts(c,[],[f])
        assert await c.fetchval('SELECT status FROM goals WHERE id=$1',gid)=='完成'


@pytest.mark.asyncio(loop_scope="session")
async def test_upgrade_without_replay_policy_backs_up_continues_and_tells(pool,clean,settings):
    """年轮要求重置游标却没说哪些是历史：备份旧游标、照常往下收（原来事件这边抛错停收、follow 那边继续，一边停一边走），
    这一轮拉到的不发通知，收件箱里记一笔让人看得见。"""
    from test_flow import _env
    class Upgrade:
        async def changes(self, after=None, **kwargs):
            return {"reset_required":True,"next":"v2-position","more":False,
                    "changes":[{"kind":"created","at":"2026-11-13T01:00:00+00:00","fact":{"id":123,"project":"年轮","category":"next","text":"待用户：历史提醒","created_by":"external"}}]}
    env=_env(pool,settings); env.nenrin=Upgrade()
    async with pool.acquire() as c:
        await c.execute("INSERT INTO settings(key,value,updated_by) VALUES ($1,'legacy-position','test')",events.CURSOR_KEY)
    await events.pull_nenrin(env)
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT value FROM settings WHERE key=$1",events.CURSOR_KEY+'.legacy_backup')=="legacy-position"
        assert await c.fetchval("SELECT value FROM settings WHERE key=$1",events.CURSOR_KEY)=="v2-position"
        assert await c.fetchval("SELECT status FROM events WHERE source='nenrin'")=="ignored"
    await events.route_pending(env)
    async with pool.acquire() as c:
        r = await c.fetchrow("SELECT status, urgency FROM events WHERE source='hakoniwa' AND kind='nenrin.reset'")
        assert (r["status"], r["urgency"]) == ("inbox", "quiet")

@pytest.mark.asyncio(loop_scope="session")
async def test_event_upgrade_archives_history_and_keeps_fresh_notifications(pool,clean,settings):
    from hakoniwa import events
    from test_flow import _env
    class Replay:
        async def changes(self,after=None,**kwargs):
            historic = after == 'legacy-position'
            if after == 'end': return {'changes':[],'next':'end','more':False}
            return {'reset_required':historic,'replay_policy':'archive_before_legacy_cursor',
                    'next':'middle' if historic else 'end','more':historic,
                    'changes':[{'kind':'created','at':'2026-11-13T01:00:00+00:00','historical_replay':historic,
                                'fact':{'id':1 if historic else 2,'project':'年轮','category':'next','text':'待用户：提醒','created_by':'external'}}]}
    env=_env(pool,settings); env.nenrin=Replay()
    async with pool.acquire() as c:
        await c.execute("INSERT INTO settings(key,value,updated_by) VALUES ($1,'legacy-position','test')",events.CURSOR_KEY)
    await events.pull_nenrin(env)
    await events.pull_nenrin(env)
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT value FROM settings WHERE key=$1",events.CURSOR_KEY+'.legacy_backup')=='legacy-position'
        assert await c.fetchval("SELECT value FROM settings WHERE key=$1",events.CURSOR_KEY)=='end'
        assert await c.fetchval("SELECT count(*) FROM events WHERE source='nenrin' AND status='ignored'")==1
        assert await c.fetchval("SELECT count(*) FROM events WHERE source='nenrin' AND status='new'")==1
        assert await c.fetchval("SELECT count(*) FROM events WHERE source='hakoniwa' AND kind='nenrin.reset'")==1
