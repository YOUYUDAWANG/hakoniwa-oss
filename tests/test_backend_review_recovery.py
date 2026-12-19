"""跨读取、重启与异步回执边界的回归；所有写入只落 pytest 的隔离数据库。"""

import asyncio
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from test_atelier import _png
from test_butler import FakeLLM, make_brain

from hakoniwa import (
    atelier,
    db,
    events,
    jobs_registry,
    mail,
    mail_search,
    mail_threads,
    mailbox,
    music_song_art,
    music_song_art_v2,
    nijika_bridge,
)
from hakoniwa.brain import llm
from hakoniwa.seal import Sealer

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_recovery_closes_abandoned_claim_and_restores_waiter(
    pool, clean, settings
):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    waiting = []
    brain.spawn = lambda fn, *args: waiting.append(args)
    async with pool.acquire() as conn:
        runs = []
        tasks = []
        for _ in range(2):
            rid = await conn.fetchval(
                "INSERT INTO butler_runs(job,trigger,status) VALUES('ask','owner','running') RETURNING id"
            )
            tid = await nijika_bridge.enqueue_task(
                conn,
                brain.sealer,
                task_kind="user_chat",
                prompt="测试",
                run_id=rid,
                context={"chat_thread_id": 101},
            )
            runs.append(rid)
            tasks.append(tid)
        for tid in (
            tasks[0],
            await nijika_bridge.enqueue_task(
                conn, brain.sealer, task_kind="agent_note", prompt="测试"
            ),
        ):
            await conn.execute(
                """UPDATE nijika_inbox SET bridge_status='claimed', claimed_at=now()-interval '1 day',
                updated_at=now()-interval '1 day' WHERE id=$1""",
                tid,
            )
    await brain.recover()
    assert waiting == [(runs[1], tasks[1])]
    async with pool.acquire() as conn:
        assert (
            await conn.fetchval(
                "SELECT count(*) FROM nijika_inbox WHERE bridge_status='claimed'"
            )
            == 0
        )
        assert (
            await conn.fetchval("SELECT status FROM butler_runs WHERE id=$1", runs[0])
            == "failed"
        )
    next_task = await nijika_bridge.poll_and_claim(
        pool, brain.sealer, host="fixture", wait_sec=0, lane="chat"
    )
    assert next_task["task"]["task_id"] == tasks[1]


async def test_mail_search_past_preview_and_list_without_rewrites(
    pool, clean, settings
):
    sealer = Sealer(settings.seal_key.get_secret_value())
    word = "xylophonelabel"
    body = "abc " * 48 + word
    async with pool.acquire() as conn:
        await conn.execute("""INSERT INTO mail_accounts(email, refresh_token, scope, connected_by,last_error,last_sync)
            VALUES('audit@example.test','','','fixture','provider unavailable',now()-interval '2 hours')""")
        await db.heartbeat(conn, "mail")
        result = await jobs_registry.health(conn, {})
        assert "mail" in result["failed"]
        await conn.execute(
            """INSERT INTO mail_messages(id, account, received_at, subject, sealed_body, search_tokens)
            VALUES('searchable','audit@example.test',now(),$1,$2,$3)""",
            sealer.seal("receipt"),
            sealer.seal(body),
            mail_search.tokens_for_message(sealer, subject="receipt", body=body),
        )
        found = await mailbox.aggregate_inbox(conn, sealer, q=word)
        assert [row["id"] for row in found["messages"]] == ["searchable"]
        assert word not in found["messages"][0]["snippet"]
        await mail_threads.list_threads(conn, sealer, tab="all")
        first = await conn.fetchval(
            "SELECT xmin::text FROM mail_threads WHERE latest_msg_id='searchable'"
        )
        await mail_threads.list_threads(conn, sealer, tab="all")
        assert (
            await conn.fetchval(
                "SELECT xmin::text FROM mail_threads WHERE latest_msg_id='searchable'"
            )
            == first
        )


async def test_gmail_known_prefix_does_not_exhaust_fetch_budget(
    pool, clean, settings, monkeypatch
):
    sealer = Sealer(settings.seal_key.get_secret_value())
    monkeypatch.setattr(mail, "CAP", 1)
    monkeypatch.setattr(mail, "ALL_CAP", 1)
    monkeypatch.setattr(mail, "access_token", AsyncMock(return_value="fixture"))
    paths = []

    def gmail(req):
        paths.append(req.url.path.rsplit("/", 1)[-1])
        if paths[-1] == "history":
            return httpx.Response(
                200,
                json={
                    "historyId": "101",
                    "history": [
                        {
                            "messagesAdded": [
                                {"message": {"id": key, "labelIds": ["INBOX"]}}
                                for key in ["k1", "k2", "new"]
                            ]
                        }
                    ],
                },
            )
        return httpx.Response(
            200, json={"id": "new", "payload": {}, "labelIds": ["INBOX"]}
        )

    async with (
        pool.acquire() as c,
        httpx.AsyncClient(transport=httpx.MockTransport(gmail)) as http,
    ):
        acct = await c.fetchrow(
            """INSERT INTO mail_accounts(email,refresh_token,scope,connected_by,history_id)
            VALUES('audit@example.test',$1,'','fixture','100') RETURNING *""",
            sealer.seal("fixture"),
        )
        await c.execute(
            "INSERT INTO mail_messages(id,account,received_at) SELECT k,$1,now() FROM unnest($2::text[]) k",
            acct["email"],
            ["k1", "k2"],
        )
        assert await mail.sync_account(c, sealer, http, None, acct) == 1
        assert paths == ["history", "new"]
        assert (
            await c.fetchval(
                "SELECT history_id FROM mail_accounts WHERE email=$1", acct["email"]
            )
            == "101"
        )


async def test_watch_ignores_older_snapshot(pool, clean, settings):
    import json

    sealer = Sealer(settings.seal_key.get_secret_value())
    env = SimpleNamespace(settings=settings, sealer=sealer)
    stamp = datetime.now(UTC)
    async with pool.acquire() as conn:
        for when, heart in [(stamp, 90), (stamp - timedelta(minutes=45), 60)]:
            await events._iphone_watch_sensor(
                env,
                conn,
                {"payload": {"captured_at": when.isoformat(), "heart_rate": heart}},
            )
        snap = json.loads(
            sealer.open(
                await conn.fetchval(
                    "SELECT value FROM settings WHERE key='life.watch_sensor_latest'"
                )
            )
        )
        assert snap["heart_rate"] == 90


async def test_song_art_archives_and_incomplete_album(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        made = await atelier.create_work(
            conn, sealer, segments={"subject": "audit"}, actor=music_song_art.SONG_ART
        )
        await conn.execute(
            """INSERT INTO music_song_art(song_id,variant,status,atelier_work_id)
            VALUES('s1','song-auto','ready',$1)""",
            made["work_id"],
        )
        await conn.execute(
            """INSERT INTO atelier_images(version_id,content_type,image,archived_at)
            SELECT $1,'image/png',decode('00','hex'),CASE WHEN n=1 THEN now() END FROM generate_series(1,61) n""",
            made["version_id"],
        )
        images = await music_song_art.song_images(
            conn, sealer, "s1", include_archived=True
        )
        assert len(images) == 61 and sum(im["archived"] for im in images) == 1
        await conn.execute("UPDATE stage_cartridges SET is_locked=true WHERE is_active")
    result = await music_song_art_v2.fill_album_art(
        SimpleNamespace(pool=pool, sealer=sealer), album_id="a", songs=[{"id": "empty"}]
    )
    assert not result["ok"] and "锁定" in result["error"]


@pytest.mark.parametrize(
    "interruption",
    ["before_publish", "cancel", "cancel_and_restart", "cancel_and_error"],
)
async def test_saved_image_published_after_cancel_or_restart(
    pool, clean, settings, monkeypatch, tmp_path, interruption
):
    from hakoniwa import space_wallpaper

    settings = settings.model_copy(update={"blob_dir": str(tmp_path)})

    sealer = Sealer(settings.seal_key.get_secret_value())
    st = SimpleNamespace(pool=pool, sealer=sealer, settings=settings)
    async with pool.acquire() as conn:
        work = await atelier.create_work(
            conn, sealer, segments={"subject": "audit"}, actor=music_song_art.SONG_ART
        )
        await atelier.enqueue(
            conn, work["version_id"], actor="owner", purpose="image.song_art"
        )
        job = await conn.fetchrow(
            "UPDATE atelier_jobs SET state='running',started_at=now() WHERE version_id=$1 RETURNING *",
            work["version_id"],
        )
        await conn.execute(
            "INSERT INTO music_song_art(song_id,variant,status,atelier_work_id) VALUES('s1','song-auto','pending',$1)",
            work["work_id"],
        )
    raw = _png((32, 24))

    async def generate(**kwargs):
        if interruption != "before_publish":
            await music_song_art.cancel_song_art_queue_item(st, f"job-{job['id']}")
            if interruption == "cancel_and_restart":
                await atelier.startup(st)
                async with pool.acquire() as conn:
                    assert (
                        await conn.fetchval(
                            "SELECT status FROM music_song_art WHERE song_id='s1'"
                        )
                        == "failed"
                    )
            if interruption == "cancel_and_error":
                raise space_wallpaper.WallpaperError("fixture error")
        return space_wallpaper.ImageCall(
            raw=raw, sent_size="1536x1024", usage={}, elapsed_ms=1
        )

    monkeypatch.setattr(
        llm,
        "load_config",
        AsyncMock(
            return_value=SimpleNamespace(
                model_image="gpt-image-2.6",
                base_url="https://fixture.invalid",
                api_key="fixture",
            )
        ),
    )
    monkeypatch.setattr(music_song_art, "judge_lyric_side", AsyncMock(return_value=""))
    monkeypatch.setattr(
        music_song_art, "_upload_song_art_gphotos", AsyncMock(return_value=None)
    )
    gateway = AsyncMock(side_effect=generate)
    monkeypatch.setattr(space_wallpaper, "generate_image", gateway)
    if interruption != "before_publish":
        await atelier.run_job(st, job)
    else:
        with monkeypatch.context() as paused:
            paused.setattr(atelier, "_notify_song_art", AsyncMock())
            await atelier.run_job(st, job)
        # 同一作品后来手动作画，不能抢走还没发布到歌曲的成图。
        async with pool.acquire() as conn:
            manual = await atelier.save_version(
                conn, sealer, parent_id=work["version_id"], actor="owner"
            )
            manual_job = await atelier.enqueue(
                conn, manual["version_id"], actor="owner"
            )
            manual_image = await atelier.store_image(
                conn, raw, actor="owner", role="result", version_id=manual["version_id"]
            )
            await conn.execute(
                "UPDATE atelier_jobs SET state='done',done=1,last_image_id=$2 WHERE id=$1",
                manual_job["id"],
                manual_image["id"],
            )
        await atelier.startup(st)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT status,atelier_image_id FROM music_song_art WHERE song_id='s1'"
        )
        img = await conn.fetchval(
            "SELECT last_image_id FROM atelier_jobs WHERE id=$1", job["id"]
        )
        if interruption == "cancel_and_error":
            assert img is None
            assert row is None or row["status"] != "pending"
            assert gateway.await_count == 1
            return
        assert img and tuple(row) == ("ready", img)
        assert (
            await conn.fetchval(
                "SELECT count(*) FROM atelier_images WHERE version_id=$1",
                work["version_id"],
            )
            == 1
        )
    # A new storyboard may be pending on the same work before its job exists.
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE music_song_art SET status='pending', created_at=now() WHERE song_id='s1'"
        )
    await atelier.startup(st)
    async with pool.acquire() as conn:
        assert (
            await conn.fetchval("SELECT status FROM music_song_art WHERE song_id='s1'")
            == "pending"
        )
    assert gateway.await_count == 1


async def test_migration_protects_running_jobs_without_legacy_dispatch_receipts(pool):
    sql = (
        files("hakoniwa").joinpath("migrations/186_atelier_job_result.sql").read_text()
    )
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("""
            CREATE TEMP TABLE atelier_images(id bigint PRIMARY KEY, version_id bigint, role text, created_at timestamptz) ON COMMIT DROP;
            CREATE TEMP TABLE atelier_jobs(id bigint, version_id bigint, state text, done int, want int, purpose text,
                created_at timestamptz DEFAULT now(), started_at timestamptz, finished_at timestamptz) ON COMMIT DROP;
            INSERT INTO atelier_jobs(id,version_id,state,done,want,purpose) VALUES
                (1,10,'running',0,1,'image.song_art'), (2,20,'queued',0,1,'image.song_art'),
                (3,30,'running',1,1,'image.song_art');
            INSERT INTO atelier_images VALUES(13,30,'result',now());
        """)
        await conn.execute(sql)
        rows = await conn.fetch(
            "SELECT request_started_at IS NOT NULL, last_image_id FROM atelier_jobs ORDER BY id"
        )
        assert [tuple(r) for r in rows] == [(True, None), (False, None), (False, 13)]


async def test_cache_claim_uses_image_published_while_waiting_for_song_lock(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as writer, pool.acquire() as reader:
        await writer.execute(
            "INSERT INTO music_song_art(song_id,variant,status) VALUES('parallel','song-auto','pending')"
        )
        async with reader.transaction():
            async with writer.transaction():
                image_id = await writer.fetchval(
                    "INSERT INTO atelier_images(content_type,image) VALUES('image/png',$1) RETURNING id",
                    _png((16, 16)),
                )
                await writer.execute(
                    "UPDATE music_song_art SET status='ready', atelier_image_id=$1 WHERE song_id='parallel'",
                    image_id,
                )
                claim = asyncio.create_task(music_song_art._claim(
                    reader, sealer, song_id="parallel", variant="song-auto", title="parallel",
                    artist="", album="", album_id="", album_reuse=False, redraw=False,
                ))
                async with asyncio.timeout(5):
                    while not await writer.fetchval(
                        "SELECT pg_backend_pid() = ANY(pg_blocking_pids($1))", reader.get_server_pid()
                    ):
                        await asyncio.sleep(0.01)
            result = await claim
            assert result["action"] == "ready"
            assert result["atelier_image_id"] == image_id
