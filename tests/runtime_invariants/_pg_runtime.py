"""Agent Runtime 属性测试与状态机公共底座（真实 PostgreSQL 物理隔离库 + 专用异步驱动器）。

设计目标：
1. 读取 HAKONIWA_TEST_DATABASE_URL / TEST_DATABASE_URL / ~/.agent-autoloop/env，
   在同一真实 PG 实例上按进程建立临时库 hakoniwa_test_inv_<pid>，跑全量真实 hakoniwa/migrations/*.sql，
   会话结束自动 DROP DATABASE WITH (FORCE)，与同机/同进程常规测试 100% 零锁冲突、零残留。
2. 提供 PgRuntime 同步桥接器，使 Hypothesis RuleBasedStateMachine 的同步 @rule/@invariant
   能够直接驱动真实 asyncpg.Pool、真实事务锁（FOR UPDATE SKIP LOCKED）与真实 Starlette HTTP 路由。
3. 不篡改全局 Hypothesis 默认 profile；仅通过 STATE_MACHINE_SETTINGS 显式约束状态机测试用例。
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import threading
import urllib.parse
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Coroutine, TypeVar

import asyncpg
import pytest
from hypothesis import HealthCheck, settings as hyp_settings
from pydantic import SecretStr

from hakoniwa import db, domain_hooks  # noqa: E402
from hakoniwa.auth import create_key  # noqa: E402
from hakoniwa.brain import llm  # noqa: E402
from hakoniwa.config import Settings  # noqa: E402
from hakoniwa.seal import Sealer, new_key  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
WT_ROOT = REPO_ROOT

domain_hooks.install_domain_hooks()
llm.DEFAULTS["llm.base_url"] = "https://llm.test/v1"

os.environ.setdefault(
    "HAKONIWA_MACHINES",
    json.dumps([
        {"id": "oci", "platform": "linux", "ssh": "oci", "label": "OCI"},
        {"id": "macmini", "platform": "macos", "ssh": "macmini", "label": "Mac mini"},
        {"id": "macbook", "platform": "macos", "ssh": None, "label": "MacBook"},
        {"id": "home", "platform": "windows", "ssh": "home", "label": "Windows（home）"},
    ]),
)
_TMP_RUNTIME_DIR = tempfile.mkdtemp(prefix="hk-inv-rt-")
os.environ.setdefault("HAKONIWA_BLOB_DIR", f"{_TMP_RUNTIME_DIR}/blobs")
os.environ.setdefault("HAKONIWA_COVER_CACHE_DIR", f"{_TMP_RUNTIME_DIR}/cover-cache")

STATE_MACHINE_SETTINGS = hyp_settings(
    max_examples=int(os.environ.get("HYPOTHESIS_MAX_EXAMPLES", "20")),
    stateful_step_count=int(os.environ.get("HYPOTHESIS_STEPS", "18")),
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)

T = TypeVar("T")

RUNTIME_RESET_SQL = """
DELETE FROM butler_chat_items;
DELETE FROM her_reach_log;
DELETE FROM told;
DELETE FROM model_calls;
DELETE FROM chat_secret_deliveries;
DELETE FROM chat_attachments;
DELETE FROM chat_messages;
DELETE FROM chat_files;
DELETE FROM chat_threads;
DELETE FROM nijika_inbox;
DELETE FROM butler_items;
DELETE FROM butler_schedule;
DELETE FROM butler_runs;
DELETE FROM api_keys;
DELETE FROM audit_log;
DELETE FROM events;
DELETE FROM settings;
INSERT INTO nijika_bridge_state (id, host, session_id, busy_task_id, busy_run_id, last_seen_at, meta, updated_at)
VALUES (1, '', '', NULL, NULL, 'epoch', '{}'::jsonb, now())
ON CONFLICT (id) DO UPDATE
SET host='', session_id='', busy_task_id=NULL, busy_run_id=NULL,
    last_seen_at='epoch', meta='{}'::jsonb, updated_at=now();
"""


def _resolve_base_dsn() -> str:
    dsn = os.environ.get("HAKONIWA_TEST_DATABASE_URL") or os.environ.get("TEST_DATABASE_URL")
    if not dsn:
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
                        dsn = val
                        break
    if not dsn:
        pytest.skip("需要设置 HAKONIWA_TEST_DATABASE_URL 指向真实 PostgreSQL")
    return dsn


def _replace_db_name(dsn: str, new_db: str) -> str:
    parsed = urllib.parse.urlsplit(dsn)
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, f"/{new_db}", parsed.query, parsed.fragment))


class PgRuntime:
    """后台专用事件循环驱动真实 asyncpg 连接池与 ASGI 应用，供同步/状态机测试直接调用。"""

    def __init__(self, base_dsn: str) -> None:
        self.db_name = f"hakoniwa_test_inv_{os.getpid()}"
        self.admin_dsn = _replace_db_name(base_dsn, "postgres")
        self.dsn = _replace_db_name(base_dsn, self.db_name)
        self.settings = Settings(
            database_url=SecretStr(self.dsn),
            nenrin_url="http://nenrin.test",
            nenrin_key=SecretStr("nr_test"),
            access_team_domain="",
            access_aud="",
            owner_emails="owner@example.com",
            seal_key=SecretStr(new_key()),
            allowed_hosts="testserver,127.0.0.1:8890",
            gallery_cache_dir=f"{_TMP_RUNTIME_DIR}/gallery",
            voice_model_dir=f"{_TMP_RUNTIME_DIR}/voice-models",
            blob_dir=f"{_TMP_RUNTIME_DIR}/blobs",
            cover_cache_dir=f"{_TMP_RUNTIME_DIR}/cover-cache",
            hermes_backup_dir=f"{_TMP_RUNTIME_DIR}/hermes-backups",
            zlib_bin="/nonexistent/zlib",
            zlib_home_dir=f"{_TMP_RUNTIME_DIR}/zlib-home",
            books_dir=f"{_TMP_RUNTIME_DIR}/books",
            beszel_db="/nonexistent/beszel.db",
            navidrome_db="/nonexistent/navidrome.db",
            music_online_url="http://127.0.0.1:1",
            music_online_key_file="/nonexistent/online-gateway.key",
            emby_key_file="/nonexistent/emby.key",
        )
        self.sealer = Sealer(self.settings.seal_key.get_secret_value())
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="hk-inv-pg-loop", daemon=True)
        self._thread.start()
        self.pool: asyncpg.Pool = None  # type: ignore[assignment]
        self.run(self._setup(), timeout=120.0)

    async def _setup(self) -> None:
        adm = await asyncpg.connect(self.admin_dsn)
        try:
            await adm.execute(f'DROP DATABASE IF EXISTS "{self.db_name}" WITH (FORCE)')
            await adm.execute(f'CREATE DATABASE "{self.db_name}"')
        finally:
            await adm.close()
        await db.migrate(self.dsn)
        self.pool = await db.create_pool(self.dsn, 2, 10)

    def run(self, coro: Coroutine[Any, Any, T], *, timeout: float = 30.0) -> T:
        fut: Future[T] = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return fut.result(timeout=timeout)

    def reset(self) -> None:
        async def _do_reset() -> None:
            async with self.pool.acquire() as c:
                await c.execute(RUNTIME_RESET_SQL)

        self.run(_do_reset())

    async def create_bridge_key(self, name: str = "nijika-bridge", scopes: list[str] | None = None) -> str:
        async with self.pool.acquire() as c:
            return await create_key(c, name, scopes or ["read", "write", "sealed", "nijika"])

    def close(self) -> None:
        async def _teardown() -> None:
            if self.pool is not None:
                try:
                    await asyncio.wait_for(self.pool.close(), timeout=1.0)
                except Exception:  # noqa: BLE001
                    self.pool.terminate()
            adm = await asyncpg.connect(self.admin_dsn)
            try:
                await adm.execute(f'DROP DATABASE IF EXISTS "{self.db_name}" WITH (FORCE)')
            finally:
                await adm.close()

        try:
            self.run(_teardown())
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=5.0)
            self._loop.close()


_SHARED_PG_RUNTIME: PgRuntime | None = None


def get_pg_runtime() -> PgRuntime:
    """供 Hypothesis RuleBasedStateMachine.TestCase 直接获取共享真实 PG 运行时。"""
    global _SHARED_PG_RUNTIME
    if _SHARED_PG_RUNTIME is None:
        _SHARED_PG_RUNTIME = PgRuntime(_resolve_base_dsn())
    return _SHARED_PG_RUNTIME


def close_shared_pg_runtime() -> None:
    """会话结束安全释放隔离连接池与临时测试库。"""
    global _SHARED_PG_RUNTIME
    if _SHARED_PG_RUNTIME is not None:
        _SHARED_PG_RUNTIME.close()
        _SHARED_PG_RUNTIME = None
