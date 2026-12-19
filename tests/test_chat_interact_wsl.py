"""WSL 侧一次性密钥零知识落地、0600 权限、日志脱敏与回合结束覆写销毁单测。"""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WSL_DIR = ROOT / "deploy" / "runtime"


def _load_wsl_module(mod_name: str, filename: str):
    if str(WSL_DIR) not in sys.path:
        sys.path.insert(0, str(WSL_DIR))
    spec = importlib.util.spec_from_file_location(mod_name, WSL_DIR / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_generated_ui_uses_hermes_result_and_keeps_source_out_of_chat():
    from hakoniwa.chat_bridge_runtime import extract_tool_log
    from hakoniwa.nijika_bridge import _build_bridge_transcript
    from hakoniwa.plain_chat import nijika_ops

    daemon = _load_wsl_module("_test_daemon_inline", "nijika_hermes_daemon.py")
    tb = daemon._tb
    tool = "mcp_alife_hakoniwa_nijika_sanctuary"
    args = {"op": "inline", "title": "视角", "code_html": "<script>private()</script>"}
    receipt = {"ok": True, "slug": "ui-abc", "inline_markdown": "[视角](hakoniwa://creation/ui-abc)"}
    assert "code_html" not in daemon.sanitize_args_preview(args)
    for envelope in ({"result": json.dumps(receipt)}, {"result": receipt}, {"structuredContent": receipt}):
        raw = json.dumps(envelope)
        ref = daemon.sanitize_args_preview(tb.chat_tool_args(tool, args, raw))
        assert ref == {"op": "inline", "slug": "ui-abc"}
        calls = [{"tool": tool, "args": ref, "ok": True}]
        log = extract_tool_log(_build_bridge_transcript("", "看这里", calls, []))
        assert nijika_ops({"tool_log": log}) == [{"type": "page", "slug": "ui-abc"}]
        assert not tb.is_awaiting_user_selection_result(tool, raw)
    for envelope in ({"result": {**receipt, "ok": False}}, {"error": "denied", "result": receipt}, None):
        assert "slug" not in tb.chat_tool_args(tool, {**args, "slug": "unbound"}, envelope)
    assert tb.chat_tool_args("terminal", {}, receipt) == {}
    assert tb.is_awaiting_user_selection_result("mcp_alife_hakoniwa_chat_interact", {
        "result": json.dumps({"ok": True, "end_turn_reason": "awaiting_user_selection"}),
    })


def test_wsl_ephemeral_secret_materialize_prompt_and_shred(tmp_path):
    daemon = _load_wsl_module("_test_nijika_daemon_sec", "nijika_hermes_daemon.py")
    secret_val = "ghp_SUPER_SECRET_WSL_ONE_TIME_9911"
    sec_dir = tmp_path / "secrets"

    # 预置一个超过 30 分钟的陈旧残留文件，验证会被自动清理
    sec_dir.mkdir(mode=0o700)
    stale = sec_dir / "t0_old.secret"
    stale.write_text("old-stale", encoding="utf-8")
    old_ts = time.time() - 3600
    os.utime(stale, (old_ts, old_ts))

    items = daemon.materialize_ephemeral_secrets(
        42,
        [{"name": "GITHUB_TOKEN", "label": "GitHub 令牌", "value": secret_val}],
        secret_dir=sec_dir,
    )
    assert not stale.exists(), "超过 30 分钟的残留密钥文件应被清扫"
    assert len(items) == 1
    meta = items[0]
    assert "value" not in meta, "元数据中严禁保留明文"
    fpath = Path(meta["path"])
    assert fpath.exists()
    assert fpath.read_text(encoding="utf-8") == secret_val
    assert stat.S_IMODE(fpath.stat().st_mode) == 0o600
    assert stat.S_IMODE(sec_dir.stat().st_mode) == 0o700

    # 拼给模型的说明里只有文件路径和名称，严禁包含任何明文
    note = daemon._format_ephemeral_secrets_note(items)
    assert str(fpath) in note
    assert "GITHUB_TOKEN" in note
    assert secret_val not in note

    # 回合结束销毁：先覆写零字节再删除
    daemon.shred_ephemeral_secrets(items)
    assert not fpath.exists()


def test_wsl_bridge_client_redacts_ephemeral_secrets():
    client = _load_wsl_module("_test_bridge_client_sec", "nijika_bridge_client.py")
    secret_val = "sk-never-write-to-jsonl-log-5566"
    ctx = {
        "thread_id": 9,
        "ephemeral_secrets": [
            {"name": "API_KEY", "label": "测试密钥", "value": secret_val},
        ],
    }
    redacted = client.redact_context_for_log(ctx)
    assert secret_val not in str(redacted)
    assert redacted["ephemeral_secrets"] == [{"name": "API_KEY", "redacted": True}]
    assert ctx["ephemeral_secrets"][0]["value"] == secret_val, "脱敏不应原地破坏内存态入参"


import pytest


@pytest.mark.asyncio(loop_scope="session")
async def test_web_secret_reaches_wsl_consumer_and_is_erased(pool, clean, settings, monkeypatch, tmp_path):
    import asyncio
    import hmac
    import secrets

    from hakoniwa import nijika_bridge, plain_chat, server
    from test_plain_chat import Gateway, new_thread, newest_job, running, until

    service = _load_wsl_module("_acceptance_secret_receiver", "nijika_hermes_daemon.py")
    client = _load_wsl_module("_acceptance_secret_bridge", "nijika_bridge_client.py")
    value = secrets.token_hex(32)
    expected = hmac.digest(value.encode(), b"delivery challenge", "sha256")
    monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 0.01)
    async with running(settings, monkeypatch, Gateway()) as ac:
        await pool.execute("UPDATE nijika_bridge_state SET host='wsl-nijika', last_seen_at=now() WHERE id=1")
        tid = await new_thread(ac)
        send = asyncio.create_task(ac.post(f"/api/chat/threads/{tid}/secret", json={
            "secret_name": "DELIVERY_TEST", "label": "隔离验收", "value": value,
        }))
        try:
            await until(lambda: plain_chat._jobs and newest_job().run_id is not None)
            task = (await nijika_bridge.poll_and_claim(pool, server.state.sealer, host="wsl-nijika",
                                                        wait_sec=0, lane="chat"))["task"]
            assert task and task["run_id"] == newest_job().run_id
            ctx = task["context"]
            assert value not in str(client.redact_context_for_log(ctx))
            items = service.materialize_ephemeral_secrets(task["task_id"], ctx.pop("ephemeral_secrets"), secret_dir=tmp_path)
            try:
                assert len(items) == 1
                assert hmac.digest(Path(items[0]["path"]).read_bytes(), b"delivery challenge", "sha256") == expected
            finally:
                service.shred_ephemeral_secrets(items)
            assert not list(tmp_path.iterdir())
            assert await pool.fetchval("SELECT count(*) FROM chat_secret_deliveries WHERE name='DELIVERY_TEST' AND consumed_at IS NOT NULL AND value_sealed=''") == 1
            await nijika_bridge.complete_task(pool, server.state.sealer, server.state.brain, {
                "task_id": task["task_id"], "run_id": task["run_id"], "reply": "隔离验收完成", "status": "done",
            })
            response = await send
            assert response.status_code == 200 and value not in response.text
            assert value not in (await ac.get(f"/api/chat/threads/{tid}")).text
        finally:
            if not send.done():
                send.cancel()
                await asyncio.gather(send, return_exceptions=True)
