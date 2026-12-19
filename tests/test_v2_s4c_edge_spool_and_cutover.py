"""Step 4C 自动化测试：OCI 离线收件缓冲（hakoniwa/edge_spool.py）与 1A 切主编排（scripts/cutover_to_studio.sh）。"""

from __future__ import annotations

import os
import re
import sqlite3
import stat
import subprocess
from pathlib import Path

import pytest

from hakoniwa.edge_spool import (
    NON_SPOOLABLE_KINDS,
    OFFLINE_ACTION_BLOCKED_RESPONSE,
    SPOOLABLE_KINDS,
    EdgeSpool,
)
from hakoniwa.seal import PREFIX, SealError, Sealer, new_key

ROOT = Path(__file__).resolve().parents[1]
CUTOVER_SCRIPT = ROOT / "scripts" / "cutover_to_studio.sh"


def _make_sealer() -> Sealer:
    return Sealer(new_key())


def test_edge_spool_requires_ready_sealer(tmp_path: Path):
    db_path = tmp_path / "spool.db"
    with pytest.raises(SealError):
        EdgeSpool(db_path, Sealer(""))
    with pytest.raises(SealError):
        EdgeSpool(db_path, None)  # type: ignore[arg-type]
    assert not db_path.exists()


def test_edge_spool_encrypted_storage_permissions_and_wal(tmp_path: Path):
    sealer = _make_sealer()
    db_path = tmp_path / "nested" / "edge_spool.db"
    spool = EdgeSpool(db_path, sealer)

    # 校验文件权限 0600 与 SQLite WAL 模式
    mode = stat.S_IMODE(db_path.stat().st_mode)
    assert mode == 0o600, f"expected 0600, got {oct(mode)}"

    conn = sqlite3.connect(str(db_path))
    try:
        jmode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(jmode).lower() == "wal"
    finally:
        conn.close()

    # 全部 5 类白名单事件均可加密入队，且保留 webhook 原始投递编号与校验状态
    secrets = {
        "quick_note": "机密随口记内容_SECRET_NOTE_901",
        "sensor_event": "私人足迹坐标_SECRET_SENSOR_902",
        "webhook_github": "仓库私钥讨论_SECRET_GH_903",
        "webhook_generic": "外部回调载荷_SECRET_WH_904",
        "app_event": "静默行为记录_SECRET_APP_905",
    }
    payloads = {
        "quick_note": {"text": secrets["quick_note"], "tags": ["voice"]},
        "sensor_event": {"steps": 8421, "note": secrets["sensor_event"]},
        "webhook_github": {
            "delivery_id": "gh-deliv-20261216-001",
            "signature_verified": True,
            "event": "push",
            "body": secrets["webhook_github"],
        },
        "webhook_generic": {
            "delivery_id": "gen-deliv-20261216-002",
            "verified": True,
            "body": secrets["webhook_generic"],
        },
        "app_event": {"app": "cinema", "action": "progress", "memo": secrets["app_event"]},
    }
    assert set(payloads) == SPOOLABLE_KINDS

    for idx, (kind, payload) in enumerate(payloads.items(), start=1):
        res = spool.enqueue(
            kind,
            f"idem-{idx}",
            payload,
            source=f"src-{kind}",
            occurred_at="2026-12-16T00:10:00Z",
        )
        assert res["ok"] is True
        assert res["queued"] is True
        assert res["deduped"] is False
        assert res["id"] == idx

    assert spool.pending_count() == len(SPOOLABLE_KINDS)

    # 磁盘零明文：直接扫描主库和 WAL/SHM 字节，不得出现任何明文片段
    raw_bytes = db_path.read_bytes()
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.exists():
            assert stat.S_IMODE(sidecar.stat().st_mode) == 0o600
            raw_bytes += sidecar.read_bytes()
    for secret in secrets.values():
        assert secret.encode("utf-8") not in raw_bytes, f"plaintext leaked to disk: {secret}"

    # 数据库内 payload_sealed 必须是 enc:v1: 密文
    conn = sqlite3.connect(str(db_path))
    try:
        sealed_vals = [r[0] for r in conn.execute("SELECT payload_sealed FROM edge_spool ORDER BY id ASC").fetchall()]
        assert len(sealed_vals) == len(SPOOLABLE_KINDS)
        assert all(str(v).startswith(PREFIX) for v in sealed_vals)
    finally:
        conn.close()

    # list_pending 返回按 id ASC 排序的明文对象，webhook 元信息完好保留
    pending = spool.list_pending(limit=10)
    assert [item["kind"] for item in pending] == list(payloads.keys())
    gh_item = next(item for item in pending if item["kind"] == "webhook_github")
    assert gh_item["payload"]["delivery_id"] == "gh-deliv-20261216-001"
    assert gh_item["payload"]["signature_verified"] is True
    assert gh_item["payload"]["body"] == secrets["webhook_github"]


def test_edge_spool_idempotency_dedup_and_content_conflict(tmp_path: Path):
    spool = EdgeSpool(tmp_path / "spool.db", _make_sealer())

    first = spool.enqueue("quick_note", "note-42", {"b": 2, "a": 1}, source="shortcut")
    assert first["ok"] is True and first["queued"] is True and first["deduped"] is False

    # 相同 (kind, idempotency_key) 且内容语义相同（键序不同）-> 幂等去重
    dup = spool.enqueue("quick_note", "note-42", {"a": 1, "b": 2}, source="shortcut")
    assert dup["ok"] is True
    assert dup["queued"] is True
    assert dup["deduped"] is True
    assert dup["id"] == first["id"]
    assert spool.pending_count() == 1

    # 同 key 异内容（content_hash 不同）-> 拒绝覆盖并返回冲突
    conflict = spool.enqueue("quick_note", "note-42", {"a": 1, "b": 999}, source="shortcut")
    assert conflict["ok"] is False
    assert conflict["queued"] is False
    assert conflict["conflict"] is True
    assert conflict["error"] == "idempotency_conflict"
    assert conflict["existing_content_hash"] != conflict["incoming_content_hash"]

    # 原记录保持不变
    items = spool.list_pending()
    assert len(items) == 1
    assert items[0]["payload"] == {"a": 1, "b": 2}

    # 不同 kind 使用同一 idempotency_key 互不冲突
    other_kind = spool.enqueue("app_event", "note-42", {"event": "opened"})
    assert other_kind["ok"] is True and other_kind["deduped"] is False
    assert spool.pending_count() == 2


def test_edge_spool_blocks_sensitive_and_unknown_actions(tmp_path: Path):
    spool = EdgeSpool(tmp_path / "spool.db", _make_sealer())

    expected_blocked = {
        "ok": False,
        "error": "studio_offline_action_blocked",
        "detail": "主节点离线，对外/不可逆动作不自动排队，请恢复在线后重新确认",
    }
    assert NON_SPOOLABLE_KINDS == {"mail_send", "deploy", "permission_change", "payment", "delete"}
    assert OFFLINE_ACTION_BLOCKED_RESPONSE == expected_blocked

    for kind in sorted(NON_SPOOLABLE_KINDS):
        res = spool.enqueue(kind, f"sensitive-{kind}", {"danger": True})
        assert res == expected_blocked

    # 未登记类型默认拒绝（fail-closed）
    unknown = spool.enqueue("arbitrary_mutation", "u-1", {"x": 1})
    assert unknown["ok"] is False
    assert unknown["error"] == "unsupported_spool_kind"
    assert spool.pending_count() == 0


async def test_edge_spool_offline_enqueue_and_resilient_idempotent_replay(tmp_path: Path):
    spool = EdgeSpool(tmp_path / "spool.db", _make_sealer())

    # 1. 模拟 Studio 断网期间连续入队 4 条事件
    spool.enqueue("quick_note", "k1", {"seq": 1, "text": "first"})
    spool.enqueue("sensor_event", "k2", {"seq": 2, "steps": 100})
    spool.enqueue("webhook_github", "k3", {"seq": 3, "delivery_id": "d-3", "signature_verified": True})
    spool.enqueue("app_event", "k4", {"seq": 4, "action": "played"})
    assert spool.pending_count() == 4

    # 2. 首次回放：第 2 条抛异常、第 3 条返回 ok=False，但不得阻塞第 1 条与第 4 条
    delivered: list[str] = []

    async def flaky_handler(item: dict) -> dict:
        key = item["idempotency_key"]
        if key == "k2":
            raise ConnectionError("studio temporary hiccup")
        if key == "k3":
            return {"ok": False, "error": "upstream_busy"}
        delivered.append(key)
        return {"ok": True}

    pass1 = await spool.replay(flaky_handler, batch_size=50)
    assert pass1["ok"] is False
    assert pass1["processed"] == 4
    assert pass1["replayed"] == 2
    assert pass1["failed"] == 2
    assert pass1["remaining"] == 2
    assert delivered == ["k1", "k4"]

    # 校验失败条目保留 attempts=1 与 last_error
    still_pending = spool.list_pending()
    assert [it["idempotency_key"] for it in still_pending] == ["k2", "k3"]
    assert still_pending[0]["attempts"] == 1
    assert "ConnectionError" in still_pending[0]["last_error"]
    assert still_pending[1]["attempts"] == 1
    assert "upstream_busy" in still_pending[1]["last_error"]

    # 3. Studio 恢复稳定后二次回放：仅补放失败的 k2、k3（按 id ASC），已成功的 k1/k4 绝不重复
    async def healthy_handler(item: dict) -> dict:
        delivered.append(item["idempotency_key"])
        return {"ok": True}

    pass2 = await spool.replay(healthy_handler, batch_size=50)
    assert pass2["ok"] is True
    assert pass2["processed"] == 2
    assert pass2["replayed"] == 2
    assert pass2["failed"] == 0
    assert pass2["remaining"] == 0
    assert delivered == ["k1", "k4", "k2", "k3"]
    assert spool.pending_count() == 0

    # 4. 再次回放幂等 0 重复
    pass3 = await spool.replay(healthy_handler, batch_size=50)
    assert pass3 == {
        "ok": True,
        "processed": 0,
        "replayed": 0,
        "failed": 0,
        "remaining": 0,
        "errors": [],
    }
    assert delivered == ["k1", "k4", "k2", "k3"]

    # 5. 已回放的 key 再次重复投递同内容，依然幂等去重且不会重新进入 pending
    redelivered = spool.enqueue("quick_note", "k1", {"seq": 1, "text": "first"})
    assert redelivered["ok"] is True
    assert redelivered["queued"] is True
    assert redelivered["deduped"] is True
    assert redelivered["replayed"] is True
    assert spool.pending_count() == 0


async def test_edge_spool_replay_respects_batch_size_order(tmp_path: Path):
    spool = EdgeSpool(tmp_path / "spool.db", _make_sealer())
    for i in range(1, 6):
        spool.enqueue("quick_note", f"b-{i}", {"n": i})

    seen: list[int] = []

    async def collector(item: dict) -> None:
        seen.append(item["payload"]["n"])

    r1 = await spool.replay(collector, batch_size=2)
    assert r1["replayed"] == 2 and r1["remaining"] == 3
    r2 = await spool.replay(collector, batch_size=2)
    assert r2["replayed"] == 2 and r2["remaining"] == 1
    r3 = await spool.replay(collector, batch_size=2)
    assert r3["replayed"] == 1 and r3["remaining"] == 0
    assert seen == [1, 2, 3, 4, 5]


def test_cutover_script_syntax_and_static_safety_invariants():
    assert CUTOVER_SCRIPT.is_file(), f"missing script: {CUTOVER_SCRIPT}"
    assert os.access(CUTOVER_SCRIPT, os.X_OK), f"script is not executable: {CUTOVER_SCRIPT}"

    syn = subprocess.run(["bash", "-n", str(CUTOVER_SCRIPT)], capture_output=True, text=True, timeout=15)
    assert syn.returncode == 0, f"bash -n failed: {syn.stderr}"

    src = CUTOVER_SCRIPT.read_text(encoding="utf-8")
    # 严禁出现停/重启 OCI postgresql-16 的命令（会打断共实例 nenrin）
    assert not re.search(r"systemctl\s+(?:stop|restart|disable)\s+[^\n]*postgresql-16", src)
    assert "nenrin" in src
    assert "--i-confirm-production-cutover" in src
    assert "--i-confirm-production-rollback" in src

    # 1. 远程 runuser 必须一律经 sudo -n 执行（oci-admin 非 root）
    bare_runuser = re.findall(r"(?<!sudo -n )runuser\s+-u", src)
    assert not bare_runuser, f"found runuser without sudo -n: {bare_runuser}"

    # 2. rsync 必须走 --rsync-path="sudo -n rsync" 且严禁开启 -z（密文 blobs 不可压缩）
    assert '--rsync-path="sudo -n rsync"' in src
    assert not re.search(r"\brsync\s+-[a-zA-Z]*z", src), "rsync must not use -z compression for encrypted blobs/dumps"

    # 3. OCI 10 个实测 timer 清单对齐（禁止旧名 hakoniwa-inventory.timer，必须包含 oci-inventory 与 insight-weekly）
    expected_timers = {
        "hakoniwa-mail.timer",
        "hakoniwa-watch.timer",
        "hakoniwa-review.timer",
        "hakoniwa-voice.timer",
        "hakoniwa-backup.timer",
        "hakoniwa-backup-light.timer",
        "hakoniwa-restore-drill.timer",
        "hakoniwa-insight.timer",
        "hakoniwa-insight-weekly.timer",
        "hakoniwa-oci-inventory.timer",
    }
    for timer in expected_timers:
        assert timer in src, f"missing real OCI timer: {timer}"
    assert "hakoniwa-inventory.timer" not in src

    # 4. 严禁在脚本中硬编码真实公网/Tailscale IPv4（只允许本机回环 127.0.0.1）
    ipv4_literals = set(re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", src))
    assert ipv4_literals <= {"127.0.0.1"}, f"hardcoded non-loopback IPv4 literals found: {ipv4_literals}"

    # 5. Step 7 / Rollback 对齐真实 cloudflared 配置校验与 reload/restart
    assert "/etc/cloudflared/config.yml" in src
    assert "ingress validate" in src
    assert 'sudo -n systemctl reload "$CF_SVC"' in src

    # 6. Step 6 首次 bootstrap + kickstart（严禁静默吞错）、Step 8 接管 Studio timers、Rollback bootout + disable timers
    assert 'launchctl print "$target"' in src
    assert 'launchctl bootstrap "$domain" "$STUDIO_LAUNCHD_PLIST"' in src
    assert 'launchctl kickstart -k "$target"' in src
    assert "kickstart for" not in src  # 不再静默 log_warn 吞掉 kickstart 失败
    assert 'launchctl bootout "$target"' in src
    assert '"$STUDIO_TIMERS_CTL" enable' in src
    assert '"$STUDIO_TIMERS_CTL" disable' in src

    # 7. Step 4 静默读取 studio-core.env 中的 HAKONIWA_SEAL_KEY；Step 5 双传 HAKONIWA_DATABASE_URL + DATABASE_URL
    assert "STUDIO_ENV_FILE" in src
    assert "def _load_seal_key(" in src
    assert re.search(
        r'HAKONIWA_DATABASE_URL="\$STUDIO_DATABASE_URL"\s+DATABASE_URL="\$STUDIO_DATABASE_URL"\s+\\\n\s+"\$py_bin"\s+-m\s+hakoniwa\.cli\s+epoch\s+advance',
        src,
    )


def _extract_bash_function(src: str, name: str) -> str:
    m = re.search(rf"^{name}\(\)\s*\{{\n.*?\n\}}$", src, flags=re.MULTILINE | re.DOTALL)
    assert m is not None, f"bash function not found: {name}"
    return m.group(0)


def test_cutover_launchd_bootstrap_bootout_and_timers_simulation(tmp_path: Path):
    src = CUTOVER_SCRIPT.read_text(encoding="utf-8")
    funcs = "\n\n".join(
        _extract_bash_function(src, fn)
        for fn in (
            "log_info",
            "log_warn",
            "log_err",
            "start_studio_core_service",
            "stop_studio_core_service",
            "enable_studio_timers_if_present",
        )
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    call_log = tmp_path / "calls.log"
    plist_file = tmp_path / "com.hakoniwa.core.plist"
    plist_file.write_text("<plist/>", encoding="utf-8")

    mock_launchctl = bin_dir / "launchctl"
    mock_launchctl.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
echo "launchctl $*" >> "${MOCK_CALL_LOG}"
case "${1:-}" in
  print)
    [[ "${MOCK_LOADED:-0}" == "1" ]]
    ;;
  bootstrap)
    [[ "${MOCK_FAIL_BOOTSTRAP:-0}" != "1" ]]
    ;;
  kickstart)
    [[ "${MOCK_FAIL_KICKSTART:-0}" != "1" ]]
    ;;
  bootout|stop)
    exit 0
    ;;
  *)
    exit 0
    ;;
esac
""",
        encoding="utf-8",
    )
    mock_launchctl.chmod(0o755)

    mock_timers = tmp_path / "studio-timers-ctl.sh"
    mock_timers.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
echo "timers $*" >> "${MOCK_CALL_LOG}"
""",
        encoding="utf-8",
    )
    mock_timers.chmod(0o755)

    base_env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        "MOCK_CALL_LOG": str(call_log),
        "STUDIO_LAUNCHD_LABEL": "com.hakoniwa.core",
        "STUDIO_LAUNCHD_PLIST": str(plist_file),
        "STUDIO_TIMERS_CTL": str(mock_timers),
    }

    def run_fn(snippet: str, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        call_log.write_text("", encoding="utf-8")
        env = {**base_env, **(extra_env or {})}
        return subprocess.run(
            ["bash", "-euo", "pipefail", "-c", f"{funcs}\n{snippet}"],
            capture_output=True,
            text=True,
            timeout=15,
            env=env,
        )

    uid = os.getuid()

    # 1. 未加载状态：必须先 bootstrap plist 再 kickstart -k
    r1 = run_fn("start_studio_core_service", {"MOCK_LOADED": "0"})
    assert r1.returncode == 0, r1.stderr
    lines1 = call_log.read_text(encoding="utf-8").splitlines()
    assert lines1 == [
        f"launchctl print gui/{uid}/com.hakoniwa.core",
        f"launchctl bootstrap gui/{uid} {plist_file}",
        f"launchctl kickstart -k gui/{uid}/com.hakoniwa.core",
    ]

    # 2. 已加载状态：跳过 bootstrap，直接 kickstart -k
    r2 = run_fn("start_studio_core_service", {"MOCK_LOADED": "1"})
    assert r2.returncode == 0, r2.stderr
    lines2 = call_log.read_text(encoding="utf-8").splitlines()
    assert lines2 == [
        f"launchctl print gui/{uid}/com.hakoniwa.core",
        f"launchctl kickstart -k gui/{uid}/com.hakoniwa.core",
    ]

    # 3. bootstrap 失败或 plist 缺失：必须明确报错退出非零，严禁静默吞掉
    r3 = run_fn("start_studio_core_service", {"MOCK_LOADED": "0", "MOCK_FAIL_BOOTSTRAP": "1"})
    assert r3.returncode != 0
    assert "launchctl bootstrap failed" in r3.stderr

    r4 = run_fn(
        "start_studio_core_service",
        {"MOCK_LOADED": "0", "STUDIO_LAUNCHD_PLIST": str(tmp_path / "missing.plist")},
    )
    assert r4.returncode != 0
    assert "plist not found" in r4.stderr

    # 4. kickstart 失败：必须报错退出非零
    r5 = run_fn("start_studio_core_service", {"MOCK_LOADED": "1", "MOCK_FAIL_KICKSTART": "1"})
    assert r5.returncode != 0
    assert "launchctl kickstart -k failed" in r5.stderr

    # 5. Step 8 启用定时任务
    r6 = run_fn("enable_studio_timers_if_present")
    assert r6.returncode == 0, r6.stderr
    assert call_log.read_text(encoding="utf-8").splitlines() == ["timers enable"]

    # 6. Rollback 彻底 bootout + disable timers（防止 KeepAlive 自动拉起）
    r7 = run_fn("stop_studio_core_service")
    assert r7.returncode == 0, r7.stderr
    lines7 = call_log.read_text(encoding="utf-8").splitlines()
    assert lines7[0] == f"launchctl bootout gui/{uid}/com.hakoniwa.core"
    assert "timers disable" in lines7


def test_cutover_step4_silent_seal_key_loading_from_studio_env(tmp_path: Path, monkeypatch):
    src = CUTOVER_SCRIPT.read_text(encoding="utf-8")
    m = re.search(r"def _load_seal_key\(env_file: str\) -> str:\n(?:    .*\n|\n)+?    return \"\"", src)
    assert m is not None, "_load_seal_key helper not found in cutover_to_studio.sh"

    ns: dict[str, object] = {"os": os, "shlex": __import__("shlex")}
    exec(m.group(0), ns)
    load_seal_key = ns["_load_seal_key"]
    assert callable(load_seal_key)

    key = new_key()
    monkeypatch.delenv("HAKONIWA_SEAL_KEY", raising=False)

    # 单引号 / 双引号 / 无引号三种 studio-core.env 写法均可静默解析且能解密
    for idx, line in enumerate(
        (
            f"HAKONIWA_SEAL_KEY='{key}'\n",
            f'HAKONIWA_SEAL_KEY="{key}"\n',
            f"HAKONIWA_SEAL_KEY={key}\n",
        ),
        start=1,
    ):
        env_file = tmp_path / f"studio-core-{idx}.env"
        env_file.write_text(f"# comment\nHAKONIWA_PORT=8890\n{line}", encoding="utf-8")
        env_file.chmod(0o600)
        loaded = load_seal_key(str(env_file))
        assert loaded == key
        sealer = Sealer(loaded)
        cipher = sealer.seal("verify-plaintext")
        assert sealer.open(cipher) == "verify-plaintext"

    # 环境变量优先于文件
    other_key = new_key()
    monkeypatch.setenv("HAKONIWA_SEAL_KEY", other_key)
    assert load_seal_key(str(tmp_path / "studio-core-1.env")) == other_key

    # 文件不存在且环境变量为空时返回空字符串
    monkeypatch.delenv("HAKONIWA_SEAL_KEY", raising=False)
    assert load_seal_key(str(tmp_path / "nonexistent.env")) == ""


def test_cutover_script_dry_run_prewarm_and_safety_locks():
    # 1. --dry-run（未设 HAKONIWA_STUDIO_TAILSCALE_IP 时输出占位符，不硬编码真实 IP）
    env_no_ip = {k: v for k, v in os.environ.items() if k != "HAKONIWA_STUDIO_TAILSCALE_IP"}
    dry_placeholder = subprocess.run(
        ["bash", str(CUTOVER_SCRIPT), "--dry-run", "--expected-epoch", "3"],
        capture_output=True,
        text=True,
        timeout=15,
        env=env_no_ip,
    )
    assert dry_placeholder.returncode == 0, f"--dry-run failed: stderr={dry_placeholder.stderr}"
    assert "http://<STUDIO_TAILSCALE_IP>:8890" in dry_placeholder.stdout

    # 2. --dry-run 传入环境变量 IP 时输出完整 8 步切主清单、10 timer、cloudflared 切流与双路径回退
    env_with_ip = {**env_no_ip, "HAKONIWA_STUDIO_TAILSCALE_IP": "127.0.0.1"}
    dry = subprocess.run(
        ["bash", str(CUTOVER_SCRIPT), "--dry-run", "--expected-epoch", "3"],
        capture_output=True,
        text=True,
        timeout=15,
        env=env_with_ip,
    )
    assert dry.returncode == 0, f"--dry-run failed: stderr={dry.stderr}"
    out = dry.stdout
    for step_idx in range(1, 9):
        assert f"[Step {step_idx}]" in out, f"missing [Step {step_idx}] in --dry-run output"
    assert "全部 10 个" in out
    assert "hakoniwa-oci-inventory.timer" in out
    assert "hakoniwa-insight-weekly.timer" in out
    assert "nenrin" in out
    assert "postgresql-16.service" in out
    assert "HAKONIWA_READ_ONLY_MODE=1" in out
    assert "pg_dump" in out and "rsync" in out and "blobs/" in out
    assert '--rsync-path="sudo -n rsync"' in out
    assert "books,dicts,voice-models,voice_spool" in out
    assert "db.migrate" in out and "16" in out
    assert "hakoniwa epoch advance --owner macstudio --expected 3" in out
    assert "hakoniwa-core" in out and "read_only: false" in out
    assert "/etc/cloudflared/config.yml" in out
    assert "http://127.0.0.1:8890" in out
    assert "http://127.0.0.1:8890" in out
    assert "edge_spool" in out
    assert "Path A" in out and "首笔新写入前" in out
    assert "Path B" in out and "首笔新写入后" in out and "禁止盲退" in out
    assert "DRY_RUN_RESULT: OK" in out

    # 3. --prewarm-blobs --dry-run 正常退出 0 且列出 blobs/ 与 4 个 .hakoniwa 业务子目录
    prewarm_dry = subprocess.run(
        ["bash", str(CUTOVER_SCRIPT), "--prewarm-blobs", "--dry-run"],
        capture_output=True,
        text=True,
        timeout=15,
        env=env_no_ip,
    )
    assert prewarm_dry.returncode == 0, f"--prewarm-blobs --dry-run failed: {prewarm_dry.stderr}"
    assert "PREWARM_DRY_RUN_RESULT: OK" in prewarm_dry.stdout
    assert '--rsync-path="sudo -n rsync"' in prewarm_dry.stdout
    assert "/var/lib/hakoniwa-svc/blobs/" in prewarm_dry.stdout
    for sub in ("books", "dicts", "voice-models", "voice_spool"):
        assert sub in prewarm_dry.stdout

    # 4. 未带确认旗标执行 --cutover 必须拒绝并退出非零
    no_confirm = subprocess.run(
        ["bash", str(CUTOVER_SCRIPT), "--cutover"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert no_confirm.returncode != 0
    assert "--i-confirm-production-cutover" in no_confirm.stderr

    # 5. 非法 HAKONIWA_STUDIO_TAILSCALE_IP 必须在触碰生产前直接拒绝
    bad_ip = subprocess.run(
        ["bash", str(CUTOVER_SCRIPT), "--cutover", "--i-confirm-production-cutover"],
        capture_output=True,
        text=True,
        timeout=15,
        env={**env_no_ip, "HAKONIWA_STUDIO_TAILSCALE_IP": "not-an-ip"},
    )
    assert bad_ip.returncode != 0
    assert "Invalid HAKONIWA_STUDIO_TAILSCALE_IP" in bad_ip.stderr

    # 6. 未带确认旗标执行 --rollback 必须拒绝并退出非零
    rb_no_confirm = subprocess.run(
        ["bash", str(CUTOVER_SCRIPT), "--rollback"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert rb_no_confirm.returncode != 0
    assert "--i-confirm-production-rollback" in rb_no_confirm.stderr

    # 7. --rollback --dry-run 正常退出 0 且输出双路径回退方案（含 cloudflared 切回 127.0.0.1:8890）
    rb_dry = subprocess.run(
        ["bash", str(CUTOVER_SCRIPT), "--rollback", "--dry-run"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert rb_dry.returncode == 0
    assert "Path A" in rb_dry.stdout and "Path B" in rb_dry.stdout
    assert "http://127.0.0.1:8890" in rb_dry.stdout
    assert "ROLLBACK_DRY_RUN_RESULT: OK" in rb_dry.stdout

    # 8. --preflight --local-only 只读检查本机必备文件（不触碰 OCI）
    pf_local = subprocess.run(
        ["bash", str(CUTOVER_SCRIPT), "--preflight", "--local-only"],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert "scripts/studio_dr_drill.sh" in pf_local.stdout
    assert "hakoniwa/edge_spool.py" in pf_local.stdout
    assert "ZERO PRODUCTION MUTATIONS" in pf_local.stdout
