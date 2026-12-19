"""Wave 0 回归：hermes.sock 内核 flock 防双活脑裂、原子 JSON 落盘与 free-time 无 CLI 回退。"""

from __future__ import annotations

import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_turn_blocks():
    wsl_dir = str(ROOT / "deploy" / "runtime")
    if wsl_dir not in sys.path:
        sys.path.insert(0, wsl_dir)
    spec = importlib.util.spec_from_file_location("nijika_turn_blocks_w0", ROOT / "deploy" / "runtime" / "nijika_turn_blocks.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_atomic_write_json_writes_0600_without_stray_tmp(tmp_path: Path):
    tb = _load_turn_blocks()
    target = tmp_path / "nested" / "frozen.json"
    tb.atomic_write_json(target, {"epoch": 3, "ok": True}, mode=0o600, indent=2, sort_keys=True)
    assert target.is_file()
    assert (target.stat().st_mode & 0o777) == 0o600
    assert json.loads(target.read_text(encoding="utf-8")) == {"epoch": 3, "ok": True}
    assert [p.name for p in target.parent.iterdir()] == ["frozen.json"]


def test_acquire_socket_lock_blocks_live_second_instance_and_recovers_after_sigkill(tmp_path: Path):
    tb = _load_turn_blocks()
    sock = tmp_path / "hermes.sock"
    tb_path = str(ROOT / "deploy" / "runtime" / "nijika_turn_blocks.py")
    holder_code = (
        "import importlib.util, sys, time; from pathlib import Path; "
        f"spec = importlib.util.spec_from_file_location('tb', {tb_path!r}); "
        "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
        f"h = mod.acquire_socket_lock(Path({str(sock)!r})); "
        "print('LOCKED', flush=True); time.sleep(30)"
    )
    proc = subprocess.Popen([sys.executable, "-c", holder_code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert proc.stdout is not None
        assert proc.stdout.readline().strip() == "LOCKED"
        with pytest.raises(RuntimeError, match="另一实例正在持有"):
            tb.acquire_socket_lock(sock)
        proc.send_signal(signal.SIGKILL)
        proc.wait(timeout=5)
        reacquired = tb.acquire_socket_lock(sock)
        lock_file = sock.with_name("hermes.sock.lock")
        inode_before = lock_file.stat().st_ino
        try:
            lock_meta = json.loads(lock_file.read_text(encoding="utf-8"))
            assert lock_meta["pid"] == os.getpid()
        finally:
            tb.release_socket_lock(reacquired)
        # B1 校验：释放锁后不 unlink .lock，同 inode 保持稳定
        assert lock_file.is_file() and lock_file.stat().st_ino == inode_before
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_daemon_close_without_lock_does_not_unlink_live_socket(tmp_path: Path):
    """B2 回归：抢锁失败进入 close() 的第二实例绝不能删掉主实例正在监听的 hermes.sock。"""
    import asyncio

    wsl_dir = str(ROOT / "deploy" / "runtime")
    if wsl_dir not in sys.path:
        sys.path.insert(0, wsl_dir)
    import nijika_hermes_daemon as nhd  # type: ignore[import-not-found]
    from types import SimpleNamespace

    sock = tmp_path / "hermes.sock"
    sock.write_text("live-sock-placeholder", encoding="utf-8")
    holder = _load_turn_blocks().acquire_socket_lock(sock)
    try:
        dummy_agent = SimpleNamespace(model="test", session_id="s1", system_prompt="sp")
        daemon = nhd.NijikaHermesDaemon(
            agent=dummy_agent,
            session_db=None,
            initial_session_id="s1",
            sock_path=sock,
            main_session_file=tmp_path / "main.json",
            thread_sessions_file=tmp_path / "threads.json",
        )
        with pytest.raises(RuntimeError, match="另一实例正在持有"):
            asyncio.run(daemon.start())
        asyncio.run(daemon.close())
        assert sock.is_file() and sock.read_text(encoding="utf-8") == "live-sock-placeholder"
    finally:
        _load_turn_blocks().release_socket_lock(holder)


def test_free_time_script_removes_cli_fallback_and_has_unit_files(tmp_path: Path):
    ft = ROOT / "deploy" / "runtime" / "free-time.sh"
    src = ft.read_text(encoding="utf-8")
    assert "hermes chat --yolo" not in src
    assert "wait_daemon_ready" in src
    assert (ROOT / "deploy" / "wsl" / "niji-free-time.timer").is_file()
    assert (ROOT / "deploy" / "wsl" / "niji-free-time.service").is_file()
    assert not (ROOT / "deploy" / "wsl" / "ensure_busy_steer.sh").exists()
    # 验证 socket 不可达时干净返回退出码 3 且不尝试拉起独立 CLI
    home = tmp_path / "home"
    home.mkdir()
    missing_sock = tmp_path / "missing.sock"
    patched = src.replace("delays: tuple[int, ...] = (3, 8, 15)", "delays: tuple[int, ...] = (0,)")
    tmp_script = tmp_path / "ft.sh"
    tmp_script.write_text(patched, encoding="utf-8")
    res = subprocess.run(
        ["bash", str(tmp_script), "07:00"],
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "NIJI_HOME": str(home), "NIJIKA_HERMES_SOCK": str(missing_sock), "LANG": "C.UTF-8"},
        capture_output=True, text=True, timeout=15,
    )
    assert res.returncode == 3
    log = next((home / "logs").glob("free-time-*.log")).read_text(encoding="utf-8")
    assert "禁用独立 hermes CLI 回退" in log
