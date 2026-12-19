"""Step 4B · Mac Studio 空白隔离恢复演练脚本（scripts/studio_dr_drill.sh）回归测试。

验证：
1. 脚本语法（bash -n）、可执行权限、trap cleanup 清理护栏与参数校验；
2. `--synthetic` 端到端实跑：临时 PG 迁移造数 → pg_dump -Fc → 全新空白临时 PG 还原
   → 校验 schema_migrations / 业务表行数 / 抽样解密（零明文泄露）
   → 启动真实只读模式 uvicorn（HAKONIWA_READ_ONLY_MODE=1 HAKONIWA_NODE_ROLE=standby）
   → 验证 /health read_only=true、只读 API 可读出还原数据、写接口全部 503 read_only_mode、
     CLI 写命令退出码 3、全过程 0 迁移写入、退出后临时目录彻底清空。
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "studio_dr_drill.sh"


def test_studio_dr_drill_script_syntax_and_guardrails(tmp_path: Path):
    assert SCRIPT.is_file(), f"missing script: {SCRIPT}"
    assert os.access(SCRIPT, os.X_OK), f"script is not executable: {SCRIPT}"

    text = SCRIPT.read_text(encoding="utf-8")
    assert "trap cleanup EXIT" in text, "script must register trap cleanup EXIT to prevent residue"
    assert "HAKONIWA_READ_ONLY_MODE" in text
    assert "HAKONIWA_NODE_ROLE" in text

    syn = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True, timeout=15)
    assert syn.returncode == 0, f"bash -n failed: {syn.stderr}"

    hlp = subprocess.run(["bash", str(SCRIPT), "--help"], capture_output=True, text=True, timeout=15)
    assert hlp.returncode == 0
    assert "--synthetic" in hlp.stdout and "--from-dump" in hlp.stdout

    bad_dump = subprocess.run(
        ["bash", str(SCRIPT), "--from-dump", str(tmp_path / "does-not-exist.dump")],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert bad_dump.returncode == 2

    bad_jobs = subprocess.run(
        ["bash", str(SCRIPT), "--synthetic", "--jobs", "0"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert bad_jobs.returncode == 2

    dummy_dump = tmp_path / "dummy.dump"
    dummy_dump.write_bytes(b"PGDMP")
    env_no_key = {k: v for k, v in os.environ.items() if k != "HAKONIWA_SEAL_KEY"}
    req_key = subprocess.run(
        ["bash", str(SCRIPT), "--from-dump", str(dummy_dump), "--require-seal-key"],
        env=env_no_key,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert req_key.returncode == 2
    assert "HAKONIWA_SEAL_KEY" in req_key.stderr


def test_studio_dr_drill_synthetic_end_to_end(tmp_path: Path):
    report_path = tmp_path / "drill-report.json"
    before_dirs = set(Path("/tmp").glob("hkdr.*"))

    proc = subprocess.run(
        ["bash", str(SCRIPT), "--synthetic", "--json-out", str(report_path)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, f"synthetic DR drill failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "RESULT: PASS" in proc.stdout

    # 严禁泄露任何合成业务明文到 stdout 或 JSON 报告
    report_raw = report_path.read_text(encoding="utf-8")
    for sensitive in ("合成演练日记", "只读隔离验真备注", "日页合成原件", "通过恢复演练认识"):
        assert sensitive not in proc.stdout, f"plaintext leaked into stdout: {sensitive}"
        assert sensitive not in report_raw, f"plaintext leaked into JSON report: {sensitive}"

    summary = json.loads(report_raw)
    assert summary["ok"] is True
    assert summary["mode"] == "synthetic"
    assert summary["dump_size_bytes"] > 0
    assert summary["schema_migrations"]["count"] >= 200
    assert summary["schema_migrations"]["latest"].endswith(".sql")

    tc = summary["table_counts"]
    assert tc["journal"] == 1
    assert tc["people"] == 1
    assert tc["charges"] == 1
    assert tc["day_pages"] == 1
    assert tc["goals"] == 1
    assert tc["cluster_epoch"] == 1
    assert summary["cluster_epoch_info"] == {"epoch": 1, "owner_node": "oci"}

    dec = summary["decrypt_sample"]
    assert dec["status"] == "passed"
    assert dec["ok"] >= 3
    assert dec["bad"] == 0

    assert summary["health"]["ok"] is True
    assert summary["health"]["read_only"] is True
    assert summary["health"]["loop"] is False
    assert summary["write_probes_blocked_count"] >= 6
    assert "GET /api/day-page?date=2026-12-15&only=frozen" in summary["read_apis_checked"]

    cli_cmds = {item["cmd"]: item for item in summary["cli_guards"]}
    assert cli_cmds["hakoniwa mail sync"]["exit_code"] == 3
    assert cli_cmds["hakoniwa mail sync"]["error"] == "read_only_mode"
    assert any(
        cmd.startswith("hakoniwa heartbeat ") and item["exit_code"] == 3 and item["error"] == "read_only_mode"
        for cmd, item in cli_cmds.items()
    )

    assert summary["zero_write"] == {
        "migrations_added": 0,
        "audit_log_added": 0,
        "heartbeats_changed": False,
    }
    assert summary["timings_ms"]["pg_restore_ms"] >= 0
    assert summary["timings_ms"]["uvicorn_startup_ms"] >= 0
    assert summary["timings_ms"]["total_ms"] > 0

    # 确认演练结束后无残留临时目录
    after_dirs = set(Path("/tmp").glob("hkdr.*"))
    assert after_dirs - before_dirs == set(), f"leftover drill temp dirs: {after_dirs - before_dirs}"
