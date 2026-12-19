"""2026-12-07 本机主力工具白名单（trusted_local_key_ids）留话交接放宽回归测试。"""

from __future__ import annotations

import json

import httpx
import pytest
from starlette.testclient import TestClient

from fakes import FakeNenrin
from hakoniwa import nenrin, server
from hakoniwa.auth import create_key


def _mcp(tc: TestClient, key: str, tool: str, args: dict, extra_headers: dict | None = None):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
    h = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "Authorization": f"Bearer {key}", **(extra_headers or {})}
    r = tc.post("/mcp", json=body, headers=h)
    assert r.status_code == 200, r.text
    res = r.json().get("result", {})
    text = "".join(c.get("text", "") for c in res.get("content", []))
    return ("error", text) if res.get("isError") else ("ok", res.get("structuredContent") or json.loads(text))


@pytest.mark.asyncio(loop_scope="session")
async def test_trusted_local_handoff_whitelist_permissions_monotonicity_and_kill_switch(pool, clean, settings, monkeypatch) -> None:
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setenv("HAKONIWA_RESIDENT_BROWSER", "1")

    async with pool.acquire() as c:
        # 线上真实形态：虹夏主脑有 read/sealed/mail/nijika（不含裸 write）；本机主力钥匙有 read/write/sealed/mail（不含 nijika）
        brain_key = await create_key(c, "nijika-home-brain", ["read", "sealed", "mail", "nijika"])
        local_full_key = await create_key(c, "antigravity-mac", ["read", "write", "sealed", "mail"])
        local_nomail_key = await create_key(c, "local-nomail", ["read", "write", "sealed"])
        ext_key = await create_key(c, "grokbot", ["read", "write", "sealed", "agent_chat"])
        local_full_id = await c.fetchval("SELECT id FROM api_keys WHERE name='antigravity-mac'")
        local_nomail_id = await c.fetchval("SELECT id FROM api_keys WHERE name='local-nomail'")
        await c.execute("INSERT INTO chat_threads(pin_key, title) VALUES ('main', '主对话') ON CONFLICT DO NOTHING")

    # 1) 默认关闭（trusted_local_key_ids=()）：即使是 antigravity-mac 留话，桥接主脑仍按纯交集被拦 gdrive 与 subconscious
    off_settings = settings.model_copy(update={"trusted_local_key_ids": ()})
    with TestClient(server.build_app(off_settings)) as tc:
        st_n, out_n = _mcp(tc, local_full_key, "hakoniwa_note_to_nijika", {"sender": "antigravity", "content": "查一下网盘"})
        assert st_n == "ok"
        tid_off = int(out_n["task_id"])
        async with pool.acquire() as c:
            await c.execute("UPDATE nijika_inbox SET bridge_status='claimed', claimed_at=now() WHERE id=$1", tid_off)
        hdr_off = {"X-Hakoniwa-Bridge-Task": str(tid_off), "X-Hakoniwa-Bridge-Lane": "bg"}
        st_drv, err_drv = _mcp(tc, brain_key, "hakoniwa_nijika_drive", {"op": "accounts"}, hdr_off)
        assert st_drv == "error" and "403" in str(err_drv)
        st_sub, out_sub = _mcp(tc, brain_key, "hakoniwa_subconscious", {"task": "去浏览器查一下", "browser_profile": "google-1"}, hdr_off)
        assert st_sub == "error" or out_sub.get("ok") is False

    # 2) 开启本机白名单：antigravity-mac 与 local-nomail 在名单内，grokbot 不在名单内
    on_settings = settings.model_copy(update={"trusted_local_key_ids": (int(local_full_id), int(local_nomail_id))})
    with TestClient(server.build_app(on_settings)) as tc:
        # 2a) 白名单全权本机钥匙留话 → gdrive、note(set)、sanctuary、subconscious(browser_profile) 均放行
        st_n, out_n = _mcp(tc, local_full_key, "hakoniwa_note_to_nijika", {"sender": "antigravity", "content": "共享 ComfyUI-H3"})
        assert st_n == "ok"
        tid_ok = int(out_n["task_id"])
        async with pool.acquire() as c:
            await c.execute("UPDATE nijika_inbox SET bridge_status='claimed', claimed_at=now() WHERE id=$1", tid_ok)
        hdr_ok = {"X-Hakoniwa-Bridge-Task": str(tid_ok), "X-Hakoniwa-Bridge-Lane": "bg"}

        st_drv, out_drv = _mcp(tc, brain_key, "hakoniwa_nijika_drive", {"op": "accounts"}, hdr_ok)
        assert st_drv == "ok" and out_drv["ok"] is True, (st_drv, out_drv)

        st_note, out_note = _mcp(tc, brain_key, "hakoniwa_nijika_note", {"op": "set", "key": "handoff-ok", "body": "已接手"}, hdr_ok)
        assert st_note == "ok" and out_note["ok"] is True, (st_note, out_note)

        st_sanc, out_sanc = _mcp(tc, brain_key, "hakoniwa_nijika_sanctuary", {"op": "list"}, hdr_ok)
        assert st_sanc == "ok", (st_sanc, out_sanc)

        st_sub, out_sub = _mcp(tc, brain_key, "hakoniwa_subconscious", {"task": "打开档案查看", "browser_profile": "google-1"}, hdr_ok)
        assert st_sub == "ok" and out_sub["ok"] is True, (st_sub, out_sub)

        # 2b) 单调约束：白名单但无 mail 权限的钥匙 → 可用 gdrive，但 mail_search 仍 403
        st_nm, out_nm = _mcp(tc, local_nomail_key, "hakoniwa_note_to_nijika", {"sender": "local-nomail", "content": "查网盘和邮件"})
        assert st_nm == "ok"
        tid_nm = int(out_nm["task_id"])
        async with pool.acquire() as c:
            await c.execute("UPDATE nijika_inbox SET bridge_status='claimed', claimed_at=now() WHERE id=$1", tid_nm)
        hdr_nm = {"X-Hakoniwa-Bridge-Task": str(tid_nm), "X-Hakoniwa-Bridge-Lane": "bg"}

        st_drv2, out_drv2 = _mcp(tc, brain_key, "hakoniwa_nijika_drive", {"op": "accounts"}, hdr_nm)
        assert st_drv2 == "ok" and out_drv2["ok"] is True
        st_mail, err_mail = _mcp(tc, brain_key, "mail_search", {"query": "test"}, hdr_nm)
        assert st_mail == "error" and "403" in str(err_mail)

        # 2c) 非白名单外部钥匙（grokbot）：即便自带 write+sealed，仍被严格拦住
        st_ext, out_ext = _mcp(tc, ext_key, "hakoniwa_note_to_nijika", {"sender": "grokbot", "content": "尝试调用网盘"})
        assert st_ext == "ok"
        tid_ext = int(out_ext["task_id"])
        async with pool.acquire() as c:
            await c.execute("UPDATE nijika_inbox SET bridge_status='claimed', claimed_at=now() WHERE id=$1", tid_ext)
        hdr_ext = {"X-Hakoniwa-Bridge-Task": str(tid_ext), "X-Hakoniwa-Bridge-Lane": "bg"}

        st_edrv, err_edrv = _mcp(tc, brain_key, "hakoniwa_nijika_drive", {"op": "accounts"}, hdr_ext)
        assert st_edrv == "error" and "403" in str(err_edrv)
        st_esub, out_esub = _mcp(tc, brain_key, "hakoniwa_subconscious", {"task": "越权挂档案", "browser_profile": "google-1"}, hdr_ext)
        assert st_esub == "error" or out_esub.get("ok") is False

        # 2d) 即时熔断：数据库吊销白名单钥匙后，正在认领中的同一条任务立刻失去放宽权限
        async with pool.acquire() as c:
            await c.execute("UPDATE api_keys SET revoked_at = now() WHERE id = $1", int(local_full_id))
        st_revoked, err_revoked = _mcp(tc, brain_key, "hakoniwa_nijika_drive", {"op": "accounts"}, hdr_ok)
        assert st_revoked == "error" and "403" in str(err_revoked)
