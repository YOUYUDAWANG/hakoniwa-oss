"""阶段 1：家里 WSL 虹夏 Hermes 会话库加密备份的端到端与单元测试。"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import os
import sqlite3
import stat
import sys
import tarfile
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from hakoniwa import auth, jobs_registry, nijika_bridge, server

ROOT = Path(__file__).resolve().parents[1]


def _load_wsl_backup_module():
    wsl_dir = str(ROOT / "deploy" / "runtime")
    if wsl_dir not in sys.path:
        sys.path.insert(0, wsl_dir)
    spec = importlib.util.spec_from_file_location("hermes_backup_mod", ROOT / "deploy" / "runtime" / "hermes-backup.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_pack_hermes_uses_sqlite_backup_and_excludes_secrets(tmp_path: Path):
    mod = _load_wsl_backup_module()
    hdir = tmp_path / ".hermes"
    hdir.mkdir()

    # 造一个 WAL 模式的 state.db，写完不 checkpoint，验证 sqlite3.backup 能带走全部提交数据
    db_path = hdir / "state.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY)")
    conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, body TEXT)")
    conn.execute("INSERT INTO sessions VALUES ('s1')")
    conn.execute("INSERT INTO messages VALUES (1, 'hello')")
    conn.commit()
    conn.close()

    (hdir / "SOUL.md").write_text("soul content", encoding="utf-8")
    (hdir / "config.yaml").write_text("model: test\n", encoding="utf-8")
    (hdir / "nijika_main_session.json").write_text('{"id":"s1"}', encoding="utf-8")
    (hdir / "nijika_frozen_prefixes.json").write_text('{"s1":{"epoch":1}}', encoding="utf-8")
    (hdir / ".env").write_text("SECRET=never-leave-host\n", encoding="utf-8")
    (hdir / "auth.json").write_text('{"token":"secret"}', encoding="utf-8")
    (hdir / "SOUL.md.bak-20261113").write_text("old", encoding="utf-8")
    (hdir / "cache").mkdir()
    (hdir / "cache" / "x.bin").write_bytes(b"123")
    (hdir / "memories").mkdir()
    (hdir / "memories" / "m1.md").write_text("remember me", encoding="utf-8")
    (hdir / "plugins").mkdir()
    (hdir / "plugins" / "ok.py").write_text("x = 1\n", encoding="utf-8")
    (hdir / "plugins" / "ok.py.bak.20261122").write_text("old", encoding="utf-8")

    out = tmp_path / "hermes-20261122-044000.tar.gz"
    stats = mod.pack_hermes(hdir, out)
    assert stats["sqlite"] == 1
    assert out.is_file()

    with tarfile.open(out, "r:gz") as tf:
        names = set(tf.getnames())
    assert "state.db" in names
    assert "SOUL.md" in names
    assert "config.yaml" not in names
    assert "nijika_frozen_prefixes.json" in names
    assert "memories/m1.md" in names
    assert "plugins/ok.py" in names
    assert ".env" not in names
    assert "auth.json" not in names
    assert "SOUL.md.bak-20261113" not in names
    assert not any("cache" in n for n in names)
    assert not any(".bak" in n for n in names)

    extract_dir = tmp_path / "extracted"
    extract_dir.mkdir()
    with tarfile.open(out, "r:gz") as tf:
        tf.extractall(extract_dir, filter="data")
    rc = sqlite3.connect(f"file:{extract_dir / 'state.db'}?mode=ro", uri=True)
    try:
        assert rc.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert rc.execute("SELECT count(*) FROM sessions").fetchone()[0] == 1
        assert rc.execute("SELECT body FROM messages WHERE id = 1").fetchone()[0] == "hello"
    finally:
        rc.close()


def test_role_database_is_backed_up_and_restores_its_own_history(tmp_path):
    mod = _load_wsl_backup_module()
    home = tmp_path / "home"
    rel = Path("persona-state") / ("card_" + "a" * 24) / "state.db"
    (home / rel.parent).mkdir(parents=True)
    for file, word in [(Path("state.db"), "main"), (rel, "role")]:
        with sqlite3.connect(home / file) as conn:
            conn.execute("CREATE TABLE messages(body text)")
            conn.execute("INSERT INTO messages VALUES (?)", [word])
    archive = tmp_path / "snapshot.tar.gz"
    assert mod.pack_hermes(home, archive)["sqlite"] == 2
    with tarfile.open(archive) as tf:
        tf.extractall(tmp_path / "restored", filter="data")
    for file, word in [(Path("state.db"), "main"), (rel, "role")]:
        with sqlite3.connect(tmp_path / "restored" / file) as conn:
            assert conn.execute("SELECT body FROM messages").fetchone() == (word,)


def test_prune_hermes_backups_keeps_7_daily_and_4_sundays(tmp_path: Path):
    # 2026-11-22 是周日；构造连续 35 天每天 1 份（10-19 到 11-22）
    from datetime import datetime, timedelta

    base = datetime(2026, 11, 22, 4, 40, 0)
    for delta in range(35):
        dt = base - timedelta(days=delta)
        name = f"hermes-{dt.strftime('%Y%m%d-%H%M%S')}.tar.gz.enc"
        (tmp_path / name).write_bytes(b"enc")

    pruned = nijika_bridge._prune_hermes_backups(tmp_path, keep_daily=7, keep_sunday_weeks=4)
    remaining = sorted(p.name for p in tmp_path.glob("hermes-*.tar.gz.enc"))
    # 最近 7 天：11-16..11-22（其中 11-22 已是周日）；额外保留 28 天内的周日：11-15、11-08、11-01、10-25
    expected_kept = {
        "hermes-20261122-044000.tar.gz.enc",
        "hermes-20261121-044000.tar.gz.enc",
        "hermes-20261120-044000.tar.gz.enc",
        "hermes-20261119-044000.tar.gz.enc",
        "hermes-20261118-044000.tar.gz.enc",
        "hermes-20261117-044000.tar.gz.enc",
        "hermes-20261116-044000.tar.gz.enc",
        "hermes-20261115-044000.tar.gz.enc",
        "hermes-20261108-044000.tar.gz.enc",
        "hermes-20261101-044000.tar.gz.enc",
        "hermes-20261025-044000.tar.gz.enc",
    }
    assert set(remaining) == expected_kept
    assert len(pruned) == 35 - len(expected_kept)


def _make_sample_targz() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        data = b"hello hermes"
        ti = tarfile.TarInfo(name="SOUL.md")
        ti.size = len(data)
        tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


@pytest.mark.asyncio(loop_scope="session")
async def test_bridge_backup_endpoint_seals_writes_heartbeat_and_health(settings, pool, clean, tmp_path: Path):
    cfg = settings.model_copy(update={"hermes_backup_dir": str(tmp_path / "hermes-backups")})
    async with pool.acquire() as conn:
        await conn.execute("UPDATE nijika_bridge_state SET host = '', last_seen_at = 'epoch' WHERE id = 1")
        raw_key = await auth.create_key(conn, "bridge-backup-test", ["nijika"])
        # 1. 未连过桥时 hermes-backup 在 jobs_registry.health 里为 off
        h0 = await jobs_registry.health(conn, {})
    job0 = next(j for j in h0["jobs"] if j["name"] == "hermes-backup")
    assert job0["state"] == "off"

    payload = _make_sample_targz()
    sha = hashlib.sha256(payload).hexdigest()
    fname = "hermes-20261122-044000.tar.gz"

    with TestClient(server.build_app(cfg)) as client:
        # 2. sha256 不一致拒绝（400）
        bad = client.post(
            "/api/nijika/bridge/backup",
            content=payload,
            headers={
                "Authorization": f"Bearer {raw_key}",
                "X-Backup-Filename": fname,
                "X-Backup-Sha256": "0" * 64,
            },
        )
        assert bad.status_code == 400

        # 3. 正常上传：校验、加密落盘 0600、写心跳
        ok = client.post(
            "/api/nijika/bridge/backup",
            content=payload,
            headers={
                "Authorization": f"Bearer {raw_key}",
                "X-Backup-Filename": fname,
                "X-Backup-Sha256": sha,
            },
        )
        assert ok.status_code == 200, ok.text
        body = ok.json()
        assert body["ok"] is True
        assert body["file"] == f"{fname}.enc"
        assert body["sha256"] == sha

        enc_path = tmp_path / "hermes-backups" / f"{fname}.enc"
        assert enc_path.is_file()
        assert stat.S_IMODE(os.stat(enc_path).st_mode) == 0o600
        decrypted = server.state.sealer.open_bytes(enc_path.read_bytes())
        assert decrypted == payload

    # 4. 桥有记录后，/health/deep 的 jobs_registry.health 显示 hermes-backup 为 ok
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO nijika_bridge_state(id, host, last_seen_at) VALUES (1, 'wsl-nijika', now()) "
            "ON CONFLICT (id) DO UPDATE SET host = 'wsl-nijika', last_seen_at = now()"
        )
        h1 = await jobs_registry.health(conn, {})
        await conn.execute("UPDATE nijika_bridge_state SET host = '', last_seen_at = 'epoch' WHERE id = 1")
    job1 = next(j for j in h1["jobs"] if j["name"] == "hermes-backup")
    assert job1["state"] == "ok"
    assert "hermes-backup" in h1["expected"]
    assert "hermes-backup" not in h1["stale"]
