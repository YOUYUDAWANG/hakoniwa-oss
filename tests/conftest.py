"""要库的测试需要一个 Postgres：HAKONIWA_TEST_DATABASE_URL（每次整库重建 public schema）。没有就跳过它们。"""

from __future__ import annotations

import os
import hashlib
import importlib.abc
import importlib.util
from pathlib import Path

# deploy/runtime（及历史 deploy/wsl）里的小夏文件用 @HOME@ 占位。测试仍按 /path/to/user 加载，
# 但 module.__file__ 保持仓库路径，嵌套加载 chatgpt_browser.py 才找得到。
_spec_from_file_location = importlib.util.spec_from_file_location


class _RenderedWslLoader(importlib.abc.Loader):
    def __init__(self, source_path: str, source: bytes):
        self.source_path = source_path
        self.source = source

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        module.__file__ = self.source_path
        exec(compile(self.source, self.source_path, "exec"), module.__dict__)


def _spec_from_file_location_rendering_home(name, location=None, **kwargs):
    if kwargs.get("loader") is not None or not location:
        return _spec_from_file_location(name, location, **kwargs)
    try:
        path = Path(location).resolve()
    except (TypeError, ValueError):
        return _spec_from_file_location(name, location, **kwargs)
    parts = path.parts
    if path.is_file() and "deploy" in parts and ("runtime" in parts or "wsl" in parts):
        raw = path.read_bytes()
        if b"@HOME@" in raw:
            kwargs["loader"] = _RenderedWslLoader(str(path), raw.replace(b"@HOME@", b"/path/to/user"))
            return _spec_from_file_location(name, str(path), **kwargs)
    return _spec_from_file_location(name, location, **kwargs)


importlib.util.spec_from_file_location = _spec_from_file_location_rendering_home

import asyncpg
import pytest
import pytest_asyncio
from pydantic import SecretStr

from hakoniwa import db, domain_hooks, mail as _mail_provider, mailbox as _mailbox_provider  # noqa: F401
from hakoniwa.config import Settings
from hakoniwa.seal import new_key

domain_hooks.install_domain_hooks()

try:
    from hypothesis import HealthCheck as _HealthCheck, settings as _hypothesis_settings

    _hypothesis_settings.register_profile(
        "ci",
        max_examples=50,
        derandomize=True,
        deadline=None,
        suppress_health_check=[_HealthCheck.too_slow],
    )
    _hypothesis_settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))
except ImportError:
    pass

import json as _json
# 机器清单是配置项（settings.machines），代码里不再写死。测试沿用原来那四台的标识，清点和占用的测试按它们写的
os.environ.setdefault("HAKONIWA_MACHINES", _json.dumps([
    {"id": "oci", "platform": "linux", "ssh": "oci", "label": "OCI"},
    {"id": "macmini", "platform": "macos", "ssh": "macmini", "label": "Mac mini"},
    {"id": "macbook", "platform": "macos", "ssh": None, "label": "MacBook"},
    {"id": "home", "platform": "windows", "ssh": "home", "label": "Windows（home）"},
]))

import tempfile as _tempfile
_GALLERY_CACHE = _tempfile.mkdtemp(prefix="hk-gallery-cache-")   # 别写进本机 ~/.hakoniwa
_VOICE_DIR = _tempfile.mkdtemp(prefix="hk-voice-")
os.environ.setdefault("HAKONIWA_BLOB_DIR", f"{_VOICE_DIR}/blobs")
os.environ.setdefault("HAKONIWA_COVER_CACHE_DIR", f"{_VOICE_DIR}/cover-cache")
def _load_test_dsn() -> str | None:
    if "HAKONIWA_TEST_DATABASE_URL" in os.environ or "TEST_DATABASE_URL" in os.environ:
        return os.environ.get("HAKONIWA_TEST_DATABASE_URL") or os.environ.get("TEST_DATABASE_URL") or None
    env_file = Path.home() / ".agent-autoloop" / "env"
    if env_file.is_file():
        for raw in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() in ("HAKONIWA_TEST_DATABASE_URL", "TEST_DATABASE_URL"):
                val = v.strip().strip('"').strip("'")
                if val:
                    return val
    return None


TEST_DSN = _load_test_dsn()
DB_FIXTURES = {"pool", "clean"}


@pytest.fixture
def file_receipt(tmp_path, monkeypatch):
    from hakoniwa import hands
    monkeypatch.setattr(hands, "REPO_ROOT", tmp_path)
    artifact = tmp_path / "receipt.txt"
    artifact.write_bytes(b"contract result\n")
    return {"verify_spec": [{"type": "file_sha256", "path": str(artifact),
                             "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest()}]}


def pytest_collection_modifyitems(config, items):
    if TEST_DSN:
        return
    skip = pytest.mark.skip(reason="未设置 HAKONIWA_TEST_DATABASE_URL")
    for it in items:
        if DB_FIXTURES & set(getattr(it, "fixturenames", ())):
            it.add_marker(skip)


@pytest.fixture(autouse=True)
def _llm_gateway_default(monkeypatch):
    """模型网关的默认地址 2026-11-17 起是空的（不再指向个人网关）。测试里的模型都是 MockTransport 的假网关，
    很多测试存模型配置时没写 base_url，靠的是原来的默认值；这里给一个保留域名的假地址，行为和原来一样。"""
    from hakoniwa.brain import llm
    monkeypatch.setitem(llm.DEFAULTS, "llm.base_url", "https://llm.test/v1")


@pytest.fixture(scope="session")
def settings() -> Settings:
    return Settings(database_url=SecretStr(TEST_DSN or "postgresql://x@127.0.0.1:1/x"), nenrin_url="http://nenrin.test", nenrin_key=SecretStr("nr_test"),
                    access_team_domain="team.cloudflareaccess.com", access_aud="aud-test", owner_emails="owner@example.com",
                    seal_key=SecretStr(new_key()), allowed_hosts="testserver,127.0.0.1:8890",
                    # 这几项的默认值是 OCI 上真实的文件和服务。合并上线前的检查就在 OCI 上跑：不指到别处的话，
                    # 测试会读到线上的音乐库和监控库（2026-11-13 界面巡检在 OCI 上列出了真实的专辑）。Mac 上这些本来就不存在。
                    gallery_cache_dir=_GALLERY_CACHE, voice_model_dir=f"{_VOICE_DIR}/voice-models",
                    blob_dir=f"{_VOICE_DIR}/blobs", cover_cache_dir=f"{_VOICE_DIR}/cover-cache",
                    hermes_backup_dir=f"{_VOICE_DIR}/hermes-backups",
                    zlib_bin="/nonexistent/zlib", zlib_home_dir=f"{_VOICE_DIR}/zlib-home", books_dir=f"{_VOICE_DIR}/books",
                    beszel_db="/nonexistent/beszel.db", navidrome_db="/nonexistent/navidrome.db",
                    music_online_url="http://127.0.0.1:1", music_online_key_file="/nonexistent/online-gateway.key",
                    emby_key_file="/nonexistent/emby.key",
                    # 测试库的主权归测试进程自己：_wipe 把 cluster_epoch 写成 owner_node='oci'，
                    # 本机环境带着 HAKONIWA_NODE_ID=macstudio 时会撞 StaleEpochError。
                    node_id="")


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def fresh_schema(settings):
    conn = await asyncpg.connect(settings.dsn)
    try:
        await conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    finally:
        await conn.close()
    await db.migrate(settings.dsn)


@pytest_asyncio.fixture(loop_scope="session")
async def pool(settings, fresh_schema):
    from tests.db_cleanup import reclaim_checked_out

    p = await db.create_pool(settings.dsn, 1, 4)
    try:
        yield p
    finally:
        # 借走没还的连接会让 close() 一直等，整批停在这一则的收尾。
        reclaim_checked_out(p)
        await p.close()


_SEED_PROJECT_REPOS: str | None = None   # 迁移种下的项目配置（哪个项目能自动上线、怎么部署），第一次清库前记下来


@pytest_asyncio.fixture(loop_scope="session")
async def clean(pool):
    from pathlib import Path
    import shutil
    from hakoniwa import context_builder, fx, gdrive, gdrive_ops, living_desk, observatory, streams
    observatory.invalidate_cache()
    context_builder._WITHDRAWN_DIGEST_CACHE.clear()
    gdrive._FOLDER_CACHE.clear()
    from hakoniwa import native_memory
    native_memory.clear_embed_cache()
    await gdrive_ops.shutdown()
    shutil.rmtree(Path(_VOICE_DIR) / "voice_spool", ignore_errors=True)
    await fx.settle_refresh()
    streams.clear_space_events()
    # 前面的测试留下的连接（没关的会话、借走没还的池连接）会拿着表锁。
    # 下面的 TRUNCATE 要 AccessExclusive，会被这些锁一直堵住；池子被占满时 acquire 也会一直等。
    # 单独跑时没有这些会话，所以表现为重跑就过。先把它们清掉，清表才不会一直卡。
    from tests.db_cleanup import pool_backend_pids, reclaim_checked_out, release_other_backends

    reclaim_checked_out(pool)

    async def _wipe(c: asyncpg.Connection) -> None:
        global _SEED_PROJECT_REPOS
        # 清表和把种子放回去是一次状态变更：锁没拿到就整段回滚，不要清到一半。
        # lock_timeout 只在这个事务里生效。还清不掉时这一则失败，不再把整批停住。
        async with c.transaction():
            await c.execute("SELECT set_config('lock_timeout', '15s', true)")
            if _SEED_PROJECT_REPOS is None:
                _SEED_PROJECT_REPOS = await c.fetchval("SELECT coalesce(jsonb_agg(to_jsonb(p)), '[]'::jsonb)::text FROM project_repos p")
            # ops_health 以前不在这份清单里。汇率失败会留下未关闭的故障行，排在后面的测试读到它就挂；
            # 单独重跑时库是干净的，所以表现为重跑就过。2026-11-14 预算那次检查就是这样，这里和别的表一起清掉。
            # 复盘模块的场次、一日底片和说话人别名同样要清，否则下一场测试会读到上一场的聚块和绑定。
            await c.execute("TRUNCATE workshop_start_receipts, workshop_artifact_versions, workshop_artifacts, relayed_consent_uses, relayed_consents, gdrive_transfer_items, gdrive_transfer_jobs, gdrive_accounts, missions, mission_slices, nijika_inner, together_talks, collab_letters, model_calls, watch_fingerprints, chat_secret_deliveries, chat_threads, chat_files, document_recognition_attempts, chat_attachments, api_keys, audit_log, loop_cards, watch_state, probe_history, told, passkeys, invites, auth_challenges, sessions, goals, goal_logs, goal_steps, people, interactions, promises, life_events, journal, health_metrics, health_samples, health_records, conclusions, accounts, balance_snapshots, transactions, documents, devices, budgets, settings, butler_runs, butler_items, briefs, butler_notes, butler_schedule, nenrin_closed, inventory, inventory_runs, mail_accounts, oauth_states, mail_messages, mail_info, mailbox_list_cache, mail_image_trust, mail_threads, charges, mail_outbox, excerpts, backfill_docs, row_history, event_people, events, site_message_states, push_subscriptions, push_endpoints, push_deliveries, her_reach_log, place_visits, day_recordings, fanear_deliveries, fanear_files, fanear_notes, calendar_events, calendar_sync, photo_assets, portrait_items, music_sessions, music_commands, music_plays, music_rec_picks, music_foryou, music_avoid, music_moment, music_playlist_waits, space_sessions, space_commands, cinema_watches, cinema_media_jobs, cinema_subscriptions, cinema_continue_hidden, routines, nijika_offers, music_brought, music_mv, music_mv_subs, music_lyrics_cache, music_lyrics_hidden, music_lyrics_check, music_title_clean, music_cover_cache, music_song_art, music_song_notes, music_lore_cache, concerns, heart_senses, heart_beats, lesson_outcomes, project_digests, project_repos, dev_deliverables, app_insights, escrow_orders, shop_orders, manual_subscriptions, subscription_mutes, subscription_mail_links, nijika_inbox, desk_state, dossiers, wishes, shield_events, hand_run_events, sanctuary_kv, desk_card_marks, quotas, quota_runs, machine_samples, space_wallpaper, nijika_drawings, gallery_media, atelier_jobs, atelier_images, atelier_versions, atelier_works, atelier_materials, gallery_trash, gallery_sources, ops_health, recording_sessions, daily_reviews, day_pages, speaker_aliases, recording_sentences, review_runs, voiceprints, voice_chunks, review_day_cuts, voice_asr_failures, voice_asr_jobs, review_analysis_items, transit_taps, life_days, life_episodes, life_dirty, t3_threads, t3_activity_events, observational_memory, journal_embeddings, narrative_embeddings, native_insights, screen_hourly_cache, screen_hourly_watermark, search_tokens_index, search_index_watermark, book_downloads, cognitive_lexicon_items, cognitive_grammar_items, cognitive_concepts, cognitive_observations RESTART IDENTITY CASCADE")
            # project_repos 清掉以后把迁移种下的那几行放回去：测试会往里加自己的项目，也会改种子行；
            # 只清不放回的话（2026-11-13 00:33 起有过一阵），派活流水线的测试全都拿不到项目配置，没有一份改动能自动上线。
            await c.execute("INSERT INTO project_repos SELECT * FROM jsonb_populate_recordset(null::project_repos, $1::text::jsonb)", _SEED_PROJECT_REPOS)
            await c.execute("""INSERT INTO nijika_bridge_state (id, host, session_id, busy_task_id, busy_run_id, worker_boot_id, boot_seen_at, last_seen_at, meta, updated_at)
                               VALUES (1, '', '', NULL, NULL, '', NULL, 'epoch', '{}'::jsonb, now())
                               ON CONFLICT (id) DO UPDATE SET host='', session_id='', busy_task_id=NULL, busy_run_id=NULL, worker_boot_id='', boot_seen_at=NULL, last_seen_at='epoch', meta='{}'::jsonb, updated_at=now()""")
            await c.execute("DELETE FROM stage_cartridges")
            await living_desk.ensure_builtin_cartridges(c)
            await c.execute("DELETE FROM sanctuary_creations WHERE slug NOT IN ('movie-scratch', 'currency-calc')")
            await c.execute("UPDATE sanctuary_creations SET seen_at = NULL, user_heart = 0 WHERE slug IN ('movie-scratch', 'currency-calc')")
            await c.execute("""INSERT INTO space_presence (id, posture, lens, finance_track, cartridge, song, focus_card, updated_at)
                               VALUES (1, 'desk', 'overview', 'personal', 'sunlit', '{}'::jsonb, '{}'::jsonb, 'epoch')
                               ON CONFLICT (id) DO UPDATE SET posture='desk', lens='overview', finance_track='personal', cartridge='sunlit', song='{}'::jsonb, focus_card='{}'::jsonb, updated_at='epoch'""")
            await c.execute("""INSERT INTO cluster_epoch (id, epoch, owner_node, updated_at)
                               VALUES (1, 1, 'oci', now())
                               ON CONFLICT (id) DO UPDATE SET epoch=1, owner_node='oci', updated_at=now()""")
            await c.execute("DELETE FROM attention_rules WHERE rule_key NOT LIKE 'seed:%'")
            await c.execute("UPDATE attention_rules SET active=true WHERE rule_key LIKE 'seed:%'")

    async with pool.acquire() as c:
        await release_other_backends(c, pool_backend_pids(pool))
        try:
            await _wipe(c)
        except asyncpg.exceptions.LockNotAvailableError:
            # 刚才关掉的会话可能还没把锁放开。再关一次；还拿不到就让这一则失败，不要干等。
            await release_other_backends(c, pool_backend_pids(pool))
            await _wipe(c)
    yield


def pytest_sessionfinish(session, exitstatus):
    # 截图服务接着用这一轮的库。把验收流水留在库里，改前改后读同一笔账，各自算余量。
    del session, exitstatus
    if not TEST_DSN:
        return
    import asyncio

    from ledger_acceptance import is_gate_database, seed_gate_database

    if not is_gate_database(TEST_DSN):
        return
    asyncio.run(seed_gate_database(TEST_DSN))
