"""从年轮搬状态：JSON 里的时间是字符串。回归：2026-11-06 第一次导入时把字符串直接交给 timestamptz 参数，整批回滚。"""

import json

import asyncpg
import pytest

from hakoniwa.cli import load_state

DATA = {
    "cards": [{"id": 3, "version": 1, "kind": "notice", "state": "closed", "title": "年轮", "body": "ChatGPT Team 还有 10 天到期", "options": [],
               "recommend": None, "choice": None, "answer": None, "result": None,
               "received_at": "2026-11-05T18:44:00.24146+00:00", "updated_at": "2026-11-05T18:44:00.24146+00:00"}],
    "watch": [{"key": "host_8.example.com", "fails": 3, "since": "2026-11-05T18:43:59.1+00:00", "card_id": None}],
    "told": [{"key": "renew-718ee82b7c56-20261116-30"}],
}


@pytest.mark.asyncio(loop_scope="session")
async def test_load_state_takes_iso_strings_and_skips_duplicates(pool, clean, settings):
    for _ in range(2):  # 再导一遍不报错、不重复
        await load_state(await asyncpg.connect(settings.dsn), json.loads(json.dumps(DATA)))
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM loop_cards") == 1
        assert await c.fetchval("SELECT fails FROM watch_state WHERE key='host_8.example.com'") == 3
        assert await c.fetchval("SELECT count(*) FROM told") == 1


def test_cli_starts_in_a_fresh_process():
    """2026-11-07：新开进程跑 `hakoniwa invite`（登录页教的命令）直接报过 AttributeError（当时是旧名垫片包的别名加载器漏了导入）。
    垫片包 2026-11-17 退役，命令只剩 hakoniwa；新开的进程照样要能把命令行和服务都加载起来。"""
    import subprocess
    import sys
    r = subprocess.run([sys.executable, "-c", "import hakoniwa.cli, hakoniwa.server; assert hakoniwa.cli.main"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-500:]


@pytest.mark.asyncio(loop_scope="session")
async def test_alife_hands_check_outputs_clean_redacted_json_and_detects_dishonest_enable(pool, clean, settings, monkeypatch, capsys, tmp_path):
    import argparse
    import io
    import sys

    from hakoniwa import cli, hands
    from hakoniwa import confirm_cards as items
    from hakoniwa.db import _init_conn
    from hakoniwa.seal import Sealer

    async def fake_jconn():
        c = await asyncpg.connect(settings.dsn)
        await _init_conn(c)
        return c

    monkeypatch.setattr(cli, "_jconn", fake_jconn)
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    # agy、codex 的探测先看这台机器上有没有这两个命令。这条测试测的是诊断输出和「诚实」判定，不该取决于跑测试的机器：
    # 合并上线前的检查在 cloud_server 上跑，那边没装这两个（2026-11-13）。给它们各放一个假的可执行文件。
    real_which = hands.shutil.which
    for name in ("agy", "codex"):
        (tmp_path / name).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        (tmp_path / name).chmod(0o755)
    monkeypatch.setattr(hands.shutil, "which", lambda n, *a, **k: str(tmp_path / n) if n in ("agy", "codex") else real_which(n, *a, **k))
    agy_cfg = hands.os.path.expanduser("~/.gemini/antigravity")   # agy 的登录目录也只在 Mac 上有
    real_isdir = hands.os.path.isdir
    monkeypatch.setattr(hands.os.path, "isdir", lambda p: True if p == agy_cfg else real_isdir(p))

    async def fake_runner(argv, timeout=10.0):
        cmd_str = " ".join(argv)
        if "rules.json" in cmd_str:
            routes = {
                f"butler.dispatch.{h}": {"agent": h, "worker": "cloud_server"}
                for h in (
                    "grok-research", "grok-review", "cursor", "cursor-cloud_server-check", "cursor-cloud_server",
                    "agy-answer", "agy-review", "claude-review", "claude-edit", "codex-review",
                    "worktree-dev", "worktree-revise",
                    "codex-edit", "dsh-research", "dsh-edit", "workstation_4-shop-check", "workstation_4-shop-mutate",
                    "colab-check", "colab-compute", "mika-check", "mika-operate",
                    "t3-chief", "t3-coder", "t3-review", "t3-research", "t3-check", "t3-troubleshoot",
                )
            }
            return 0, json.dumps({"ok": True, "dispatch_types": routes, "workers": {"cloud_server": True}}), ""
        if "t3_wsl_ready" in cmd_str:
            return 0, "t3_wsl_ready\n", ""
        if "claude" in cmd_str and "auth" in cmd_str:
            return 0, '{"loggedIn": false, "authMethod": "none"}', ""
        if "adb" in cmd_str:
            return 0, "List of devices attached\n\n", ""
        if "dsh_macmini_ready" in cmd_str:
            return 0, "dsh_macmini_ready\n", ""
        if "dsh-executor-status" in cmd_str:
            return 0, "operator_mode=dsh_macmini claimed=0 Bearer sk-super-secret-token-99999\n", ""
        if "colab-cli" in cmd_str:
            return 0, "3\n", ""
        # 故意夹带完整邮箱与假密钥，验证诊断输出自动脱敏
        return 0, "Logged in as secretuser@example.com with sk-1234567890abcdef\n", ""

    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO quotas(service, name, unit, remaining, reset_kind, auto_key, created_by, source) "
            "VALUES ('Colab', 'acct3', 'CU', 300, '到期作废', 'colab:acct3', 'collector', 'auto:colab') "
            "ON CONFLICT (auto_key) DO UPDATE SET remaining = 300, auto_error = ''"
        )
        rep = await hands.check_all_hands(c, probe_runner=fake_runner)
        assert rep["ok"] is True
        assert rep["summary"]["total"] == 11
        assert rep["summary"]["modes_defined"] == 11
        assert rep["summary"]["third_gate_ok"] == 11
        assert rep["summary"]["honest_alignment"] is True
        dumped = json.dumps(rep, ensure_ascii=False)
        assert "sk-super-secret" not in dumped and "sk-1234567890abcdef" not in dumped
        assert "secretuser@example.com" not in dumped and "se…@example.com" in dumped

        # 若把未登录的 claude-code 强行置 enabled=true，check_all_hands 必须揪出不诚实配置（ok=False）
        await c.execute("UPDATE hands SET enabled = true WHERE id = 'claude-code'")
        try:
            bad = await hands.check_all_hands(c, probe_runner=fake_runner)
            assert bad["ok"] is False and bad["summary"]["honest_alignment"] is False
        finally:
            await c.execute("UPDATE hands SET enabled = false WHERE id = 'claude-code'")

    # CLI 子命令端到端验证：alife hands check --local-only --compact 与 alife hand-report 自动结案输出
    await cli.hands_check(argparse.Namespace(local_only=True, compact=True))
    cli_json = json.loads(capsys.readouterr().out.strip())
    assert cli_json["ok"] is True and cli_json["summary"]["modes_defined"] == 11

    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        iid = await items.create(
            c, sealer, run_id=None, key="dispatch:cli-prog", mode="done", kind="派活", title="CLI 自动验收",
            why="", action={"type": "dispatch", "project": "人生", "to": "agy", "mode": "answer", "task": "x"},
            status="accepted", exec_={"hand": "agy", "mode": "answer", "event_id": "dispatch-cli-1", "state": "sent",
                                      "verify_spec": [{"type": "sql_scalar", "sql": "SELECT 1", "op": "eq", "expected": 1}]},
        )
    monkeypatch.setattr(sys, "stdin", io.StringIO("结论：核对无误。"))
    await cli.hand_report(argparse.Namespace(event_id="dispatch-cli-1", hand="agy", mode="answer"))
    out = capsys.readouterr().out
    assert f"#{iid}" in out and "程序自动验收结案" in out
