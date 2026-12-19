"""资源闸门（docs/backend-standard.md 规范 5，2026-11-15 阶段 4）：同一份数据，各入口要的作用域一样。

以前：/api/inventory 只要 read 就给密钥位置，MCP 的 hakoniwa_secrets 要 sealed；
MCP 的 butler_ask 只要 sealed，HTTP 的 /api/butler/run 对 key 要 sealed 加 write；
虹夏上下文里的邮件待办不查 mail，同文件的 recall 查。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import auth, inventory, nenrin, server
from hakoniwa.auth import Principal, create_key

from fakes import FakeNenrin


def _key(*scopes: str) -> Principal:
    return Principal("key", "k", frozenset(scopes))


def test_resource_table():
    assert auth.allows(_key("read", "sealed"), "secrets")
    assert not auth.allows(_key("read", "write"), "secrets")
    assert not auth.allows(_key("read", "sealed", "nijika"), "mail")
    assert auth.allows(frozenset({"mail"}), "mail")          # 虹夏工具层传的是一组作用域
    assert not auth.allows(_key("sealed"), "butler_turn")
    assert auth.allows(_key("sealed", "write"), "butler_turn")
    assert auth.allows(Principal("owner", "passkey:mac", frozenset()), "butler_turn")   # 本人全有
    with pytest.raises(auth.ScopeError, match="封存"):
        auth.require(_key("read"), "secrets")
    with pytest.raises(KeyError):
        auth.allows(_key("read"), "no_such_resource")   # 写错资源名不默默放行


def test_without_secrets_drops_locations_but_keeps_the_rest():
    snap = {"runs": {"oci": {"counts": {"secret": 2}}},
            "items": {"oci": {"secret": [{"name": "nenrin/.env"}], "service": [{"name": "hakoniwa"}]}},
            "missing": [{"kind": "secret", "name": "a"}, {"kind": "service", "name": "b"}],
            "gone": [{"kind": "secret", "name": "c"}]}
    out = inventory.without_secrets(snap, "密钥位置要封存权限（sealed）")
    assert out["items"] == {"oci": {"service": [{"name": "hakoniwa"}]}}
    assert [m["name"] for m in out["missing"]] == ["b"] and out["gone"] == []
    assert out["withheld"]["secret"].startswith("密钥位置要封存权限")
    assert out["runs"] == snap["runs"]


def _mcp(tc, key, tool, args):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
    h = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "Authorization": f"Bearer {key}"}
    r = tc.post("/mcp", json=body, headers=h)
    assert r.status_code == 200, r.text
    res = r.json().get("result", {})
    text = "".join(c.get("text", "") for c in res.get("content", []))
    return ("error", text) if res.get("isError") else ("ok", res.get("structuredContent") or json.loads(text))


@pytest.mark.asyncio(loop_scope="session")
async def test_inventory_secrets_need_sealed_like_mcp(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as c:
        from datetime import datetime, timezone
        await inventory.ingest(c, {"source": "oci", "collected_at": datetime.now(timezone.utc).isoformat(), "via": "test",
                                   "items": inventory.parse_secrets(["~/services/nenrin/.env|600|1731600000|NENRIN_KEY"])})
        reader = await create_key(c, "reader", ["read"])
        sealed = await create_key(c, "sealed-reader", ["read", "sealed"])
    with TestClient(server.build_app(settings)) as tc:
        r = tc.get("/api/inventory", headers={"Authorization": f"Bearer {reader}"})
        assert r.status_code == 200, r.text
        body = r.text
        assert "NENRIN_KEY" not in body and ".env" not in body
        assert r.json()["withheld"]["secret"].startswith("密钥位置要封存权限")
        st, err = _mcp(tc, reader, "hakoniwa_secrets", {})
        assert st == "error" and "密钥位置要封存权限" in err

        r = tc.get("/api/inventory", headers={"Authorization": f"Bearer {sealed}"})
        assert r.status_code == 200 and "NENRIN_KEY" in r.text and "withheld" not in r.json()
        st, out = _mcp(tc, sealed, "hakoniwa_secrets", {})
        assert st == "ok" and out["total"] == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_butler_ask_needs_the_same_scopes_as_http_run(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as c:
        sealed_only = await create_key(c, "sealed-only", ["read", "sealed"])
    with TestClient(server.build_app(settings)) as tc:
        st, err = _mcp(tc, sealed_only, "butler_ask", {"question": "今天怎么样"})
        assert st == "error" and "sealed 和 write" in err
        r = tc.post("/api/butler/run", json={"job": "ask", "text": "今天怎么样"}, headers={"Authorization": f"Bearer {sealed_only}"})
        assert r.status_code == 403 and "sealed 和 write" in r.json()["detail"]


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_context_mail_todos_need_mail(pool, clean, monkeypatch):
    from datetime import date, datetime
    from zoneinfo import ZoneInfo

    from hakoniwa import nijika_mcp, sense_distill
    from hakoniwa.seal import Sealer, new_key

    called = []

    async def fake_block(conn, sealer, today):
        called.append(today)
        return {"items": ["交房租"]}

    monkeypatch.setattr(sense_distill, "mail_todo_block", fake_block)
    tz = ZoneInfo("Asia/Tokyo")
    brain = SimpleNamespace(now_fn=lambda: datetime(2026, 11, 15, 12, tzinfo=tz), today_fn=lambda: date(2026, 11, 15),
                            settings=SimpleNamespace(timezone="Asia/Tokyo"))
    st = SimpleNamespace(pool=pool, sealer=Sealer(new_key()), brain=brain, settings=brain.settings)

    no_mail = await nijika_mcp.nijika_context_op(st, _key("read", "sealed", "nijika"))
    assert no_mail["mail_todos"] == {"unavailable": auth.RESOURCE_HINTS["mail"]} and not called
    with_mail = await nijika_mcp.nijika_context_op(st, _key("read", "sealed", "nijika", "mail"))
    assert with_mail["mail_todos"] == {"items": ["交房租"]} and called


@pytest.mark.asyncio(loop_scope="session")
async def test_bridge_narrows_her_scopes_to_external_caller_key(pool, clean, settings, monkeypatch):
    """规范 5 桥接作用域收窄：没有 mail 权限的外部 key 触发管家回合时，即便桥接主脑自身有 mail 权限，这一轮读信也被服务端挡住。"""
    from hakoniwa import nijika_bridge, nijika_mcp, sense_distill

    monkeypatch.setattr(sense_distill, "mail_todo_block", lambda *_a, **_kw: _async_val({"items": ["secret-mail"]}))
    sealer = server.Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        her_key = await create_key(c, "nijika-full", ["read", "sealed", "mail", "nijika"])
        rc_no_mail = sealer.seal(json.dumps({"_caller_scopes": ["read", "write", "sealed"]}, ensure_ascii=False))
        rid = await c.fetchval(
            """INSERT INTO butler_runs(job, trigger, input, status, request_context)
               VALUES ('ask', 'key:ext-agent', $1, 'running', $2) RETURNING id""",
            sealer.seal("看看最新邮件"),
            rc_no_mail,
        )
        task = await nijika_bridge.enqueue_task(c, sealer, task_kind="user_chat", sender="key:ext-agent",
            job="ask", prompt="", run_id=rid, context={"_caller_scopes":["read", "write", "sealed"]})
        await c.execute("UPDATE nijika_inbox SET bridge_status='claimed', claimed_at=now() WHERE id=$1", task)
        await c.execute("UPDATE nijika_bridge_state SET busy_task_id=$2,busy_run_id=$1,last_seen_at=now() WHERE id=1", rid, task)

    with TestClient(server.build_app(settings)) as tc:
        # 1) 经 MCP 调 context：mail_todos 因外部调用方无 mail 权限被收窄为 unavailable
        st_ctx, out_ctx = _mcp(tc, her_key, "hakoniwa_nijika_context", {})
        assert st_ctx == "ok" and out_ctx["mail_todos"] == {"unavailable": auth.RESOURCE_HINTS["mail"]}
        # 2) 经 MCP 直调 mail_info / mail_search：同样因外部调用方缺 mail 被拒 403
        st_mail, err_mail = _mcp(tc, her_key, "mail_info", {})
        assert st_mail == "error" and "邮件要 mail 权限" in err_mail
        # 3) 经 MCP 专门检索邮件域 recall：被拒
        st_rec, err_rec = _mcp(tc, her_key, "hakoniwa_nijika_recall", {"query": "账单", "domains": ["mail"]})
        assert st_rec == "error" and "mail" in err_rec
        # 4) 并发后台车道（携带 X-Hakoniwa-Bridge-Lane: bg）绝不被前台外部 key 的 busy_run_id 误收窄
        r_bg = tc.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {her_key}",
                "Accept": "application/json, text/event-stream",
                "X-Hakoniwa-Bridge-Lane": "bg",
            },
            json={"jsonrpc": "2.0", "id": 99, "method": "tools/call", "params": {"name": "mail_info", "arguments": {}}},
        )
        assert r_bg.status_code == 200 and not r_bg.json()["result"].get("isError")
        # 5) 桥接回执传入非法非整数 tokens_in（list）应返回 400 invalid 而非未捕获 500
        r_bad_complete = tc.post(
            "/api/nijika/bridge/complete",
            headers={"Authorization": f"Bearer {her_key}"},
            json={"task_id": 999999, "status": "done", "reply": "ok", "usage": {"tokens_in": [1, 2]}},
        )
        assert r_bad_complete.status_code == 400 and r_bad_complete.json()["error"] == "invalid"

    async with pool.acquire() as c:
        await c.execute("UPDATE nijika_bridge_state SET busy_run_id = NULL WHERE id = 1")
    assert isinstance(nijika_mcp, object)


async def _async_val(v):
    return v


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_brain_key_can_use_stage2_write_tools_with_narrowing_and_untrusted_mail_scope(pool, clean, settings, monkeypatch):
    """回归（2026-11-30 线上实测）：虹夏主脑钥匙（read/sealed/mail/nijika，无 write）应可调用阶段 2 已放开的常规写入与 mail_info_done；
    代理无 write 的外部 key 时仍严守收窄拒 403；不可信邮件唤醒下 mail_info_done 仅放行本批白名单 message_id。"""
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    sealer = server.Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        her_key = await create_key(c, "nijika-home-brain", ["read", "sealed", "mail", "nijika"])
        ro_mail = await create_key(c, "ro-mail", ["read", "mail"])
        await c.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('u@example.com', $1, 'readonly', 'owner:test')",
            sealer.seal("rt"),
        )
        for mid, subj in (("m_batch_1", "重复实习通知"), ("m_other_2", "重要账单提醒")):
            await c.execute(
                "INSERT INTO mail_messages(id, account, received_at, sender_domain, status) VALUES ($1, 'u@example.com', now(), 'example.com', 'done')",
                mid,
            )
            await c.execute(
                """INSERT INTO mail_info(message_id, account, sender, sender_domain, kind, summary, action, needs_action, received_at)
                   VALUES ($1, 'u@example.com', 's@example.com', 'example.com', 'school', $2, $3, true, now())""",
                mid,
                sealer.seal(subj),
                sealer.seal("查看通知"),
            )

    with TestClient(server.build_app(settings)) as tc:
        # 1) 只读 key 仍被 403 挡住
        st_ro, err_ro = _mcp(tc, ro_mail, "mail_info_done", {"id": "m_batch_1"})
        assert st_ro == "error" and "write" in err_ro
        st_ro_add, err_ro_add = _mcp(tc, ro_mail, "hakoniwa_add", {"collection": "goals", "data": {"title": "不该写入"}})
        assert st_ro_add == "error" and "write" in err_ro_add

        # 2) 虹夏主脑钥匙（无 write，仅 nijika + mail + sealed + read）正常回合可写入与结办邮件待办
        st_g, out_g = _mcp(tc, her_key, "hakoniwa_add", {"collection": "goals", "data": {"title": "测试虹夏直写"}})
        assert st_g == "ok", out_g
        gid = out_g["item"]["id"]
        st_u, out_u = _mcp(tc, her_key, "hakoniwa_update", {"collection": "goals", "id": gid, "data": {"title": "测试虹夏直写（已更新）"}})
        assert st_u == "ok", out_u
        st_lg, out_lg = _mcp(tc, her_key, "log_goal", {"goal": str(gid), "note": "推进一步"})
        assert st_lg == "ok", out_lg
        st_gs, out_gs = _mcp(tc, her_key, "hakoniwa_goal_steps", {"goal": str(gid), "action": "add", "title": "第一步"})
        assert st_gs == "ok" and len(out_gs["created"]) == 1
        st_li, out_li = _mcp(tc, her_key, "log_interaction", {"person": "虹夏测试朋友", "summary": "聊了一会儿"})
        assert st_li == "ok", out_li

        # 3) 不可信邮件唤醒下：禁止跨信结办 m_other_2，仅放行本批 m_batch_1
        async with pool.acquire() as c:
            tid = await c.fetchval(
                """INSERT INTO nijika_inbox(task_kind, sender, content, payload, bridge_status)
                   VALUES ('agent_note', 'event_coalescer', $1, $2::jsonb, 'claimed') RETURNING id""",
                sealer.seal("邮件待办"),
                json.dumps({
                    "context": {
                        "items": [{"source": "mail", "kind": "school", "message_id": "m_batch_1"}],
                        "wake": {"source": "inbound", "hidden": True, "allow_silence": True, "trusted_input": False, "allowed_mail_done_ids": ["m_batch_1"]},
                    }
                }, ensure_ascii=False),
            )
            await c.execute("UPDATE nijika_bridge_state SET busy_task_id = $1, busy_run_id = NULL, last_seen_at = now() WHERE id = 1", tid)

        r_cross = tc.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {her_key}",
                "Accept": "application/json, text/event-stream",
                "X-Hakoniwa-Bridge-Task": str(tid),
                "X-Hakoniwa-Bridge-Lane": "bg",
            },
            json={"jsonrpc": "2.0", "id": 101, "method": "tools/call", "params": {"name": "mail_info_done", "arguments": {"id": "m_other_2"}}},
        )
        assert r_cross.status_code == 200 and r_cross.json()["result"].get("isError") is True
        assert "本批对应邮件" in "".join(x.get("text", "") for x in r_cross.json()["result"].get("content", []))

        r_self = tc.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {her_key}",
                "Accept": "application/json, text/event-stream",
                "X-Hakoniwa-Bridge-Task": str(tid),
                "X-Hakoniwa-Bridge-Lane": "bg",
            },
            json={"jsonrpc": "2.0", "id": 102, "method": "tools/call", "params": {"name": "mail_info_done", "arguments": {"id": "m_batch_1"}}},
        )
        assert r_self.status_code == 200 and not r_self.json()["result"].get("isError")
        assert (r_self.json()["result"].get("structuredContent") or {}).get("marked") == 1

        # 4) 桥接代理无 write 作用域的外部 key 时，绝不借 nijika 放大写权限
        async with pool.acquire() as c:
            rc_ro = sealer.seal(json.dumps({"_caller_scopes": ["read", "sealed", "mail"]}, ensure_ascii=False))
            rid = await c.fetchval(
                """INSERT INTO butler_runs(job, trigger, input, status, request_context)
                   VALUES ('ask', 'key:ext-ro', $1, 'running', $2) RETURNING id""",
                sealer.seal("帮我写一条目标并结办邮件"),
                rc_ro,
            )
            await c.execute("UPDATE nijika_bridge_state SET busy_run_id = $1, busy_task_id = NULL, last_seen_at = now() WHERE id = 1", rid)

        for tool, args in (
            ("mail_info_done", {"id": "m_other_2"}),
            ("hakoniwa_add", {"collection": "goals", "data": {"title": "越权目标"}}),
            ("log_goal", {"goal": str(gid), "note": "越权进展"}),
            ("log_interaction", {"person": "虹夏测试朋友", "summary": "越权往来"}),
            ("hakoniwa_goal_steps", {"goal": str(gid), "action": "add", "title": "越权步骤"}),
        ):
            st_x, err_x = _mcp(tc, her_key, tool, args)
            assert st_x == "error" and "write" in err_x, (tool, st_x, err_x)

    async with pool.acquire() as c:
        await c.execute("UPDATE nijika_bridge_state SET busy_run_id = NULL, busy_task_id = NULL WHERE id = 1")
        done_1 = await c.fetchval("SELECT done_at FROM mail_info WHERE message_id = 'm_batch_1'")
        done_2 = await c.fetchval("SELECT done_at FROM mail_info WHERE message_id = 'm_other_2'")
    assert done_1 is not None and done_2 is None


@pytest.mark.asyncio(loop_scope="session")
async def test_mail_routes_mcp_allows_nijika_reversible_prefs_and_enforces_scopes_narrowing_and_untrusted_wake(
    pool, clean, settings, monkeypatch,
):
    """mail_routes MCP：受信任回合下虹夏主脑钥匙可直接读写/撤回邮箱分流偏好且不额外生成待拍板卡；
    只读 key、无 mail key、桥接代理无写权限外部 key、不可信外部唤醒与原 HTTP owner_only 鉴权全部保持拦截。"""
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    sealer = server.Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        her_key = await create_key(c, "nijika-home-brain", ["read", "sealed", "mail", "nijika"])
        ro_mail = await create_key(c, "ro-mail", ["read", "mail"])
        no_mail = await create_key(c, "no-mail-write", ["read", "write", "sealed"])
        await c.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('u@example.com', $1, 'readonly', 'owner:test')",
            sealer.seal("rt"),
        )
        await c.execute(
            """INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, sender, box, status)
               VALUES ('m-eb-1', 'u@example.com', now(), 'ebay.com', $1, $2, 'inbox', 'done')""",
            sealer.seal("eBay promo"), sealer.seal("eBay <ebay@example.com>"),
        )

    with TestClient(server.build_app(settings)) as tc:
        # 1) 受信任回合：虹夏可直接批量保存分流偏好、回读验证、再撤销，不生成待拍板卡
        st_set, out_set = _mcp(tc, her_key, "mail_routes", {
            "op": "upsert",
            "rules": [
                {"match_type": "domain", "match_value": "mercari.jp", "route": "bundle", "allow_urgent": True},
                {"match_type": "domain", "match_value": "ebay.com", "route": "bundle", "allow_urgent": True},
            ],
        })
        assert st_set == "ok" and out_set["ok"] is True and len(out_set["saved"]) == 2, (st_set, out_set)

        st_ls, out_ls = _mcp(tc, her_key, "mail_routes", {"op": "list"})
        assert st_ls == "ok" and out_ls["ok"] is True
        saved_domains = {r["match_value"]: r for r in out_ls["routes"]}
        assert saved_domains["mercari.jp"]["route"] == "bundle" and saved_domains["mercari.jp"]["allow_urgent"] is True
        assert saved_domains["ebay.com"]["route"] == "bundle"

        st_del, out_del = _mcp(tc, her_key, "mail_routes", {"op": "delete", "match_value": "ebay.com"})
        assert st_del == "ok" and out_del["ok"] is True

        # 2) 只读 mail key：只能 list，不能 upsert / delete / sweep
        st_ro_ls, _ = _mcp(tc, ro_mail, "mail_routes", {"op": "list"})
        assert st_ro_ls == "ok"
        for bad_op in (
            {"op": "upsert", "match_value": "ebay.com", "route": "bundle"},
            {"op": "delete", "match_value": "mercari.jp"},
            {"op": "sweep", "mode": "read_noise", "dry_run": False},
        ):
            st_b, err_b = _mcp(tc, ro_mail, "mail_routes", bad_op)
            assert st_b == "error" and "write" in err_b, (bad_op, st_b, err_b)

        # 3) 无 mail 作用域的 write key：读和写都 403
        for op_args in ({"op": "list"}, {"op": "upsert", "match_value": "ebay.com", "route": "bundle"}):
            st_nm, err_nm = _mcp(tc, no_mail, "mail_routes", op_args)
            assert st_nm == "error" and "mail" in err_nm, (op_args, st_nm, err_nm)

        # 4) 原 HTTP owner_only 端点鉴权原样保留：Bearer key 仍被 403 挡住
        r_http = tc.post(
            "/api/mailbox/sender-routes",
            headers={"Authorization": f"Bearer {her_key}"},
            json={"match_type": "domain", "match_value": "ebay.com", "route": "bundle"},
        )
        assert r_http.status_code == 403

        # 5) 不可信外部唤醒（trusted_input=False）：允许 list，拦截 upsert/delete/sweep
        async with pool.acquire() as c:
            tid = await c.fetchval(
                """INSERT INTO nijika_inbox(task_kind, sender, content, payload, bridge_status)
                   VALUES ('agent_note', 'event_coalescer', $1, $2::jsonb, 'claimed') RETURNING id""",
                sealer.seal("外部来信唤醒"),
                json.dumps({"context": {"wake": {"source": "inbound", "trusted_input": False}}}, ensure_ascii=False),
            )
            await c.execute("UPDATE nijika_bridge_state SET busy_task_id = $1, busy_run_id = NULL, last_seen_at = now() WHERE id = 1", tid)

        hdrs_untrusted = {
            "Authorization": f"Bearer {her_key}",
            "Accept": "application/json, text/event-stream",
            "X-Hakoniwa-Bridge-Task": str(tid),
            "X-Hakoniwa-Bridge-Lane": "bg",
        }
        r_ls = tc.post("/mcp", headers=hdrs_untrusted, json={"jsonrpc": "2.0", "id": 201, "method": "tools/call", "params": {"name": "mail_routes", "arguments": {"op": "list"}}})
        assert r_ls.status_code == 200 and not r_ls.json()["result"].get("isError")
        r_up = tc.post("/mcp", headers=hdrs_untrusted, json={"jsonrpc": "2.0", "id": 202, "method": "tools/call", "params": {"name": "mail_routes", "arguments": {"op": "upsert", "match_value": "ebay.com", "route": "archive"}}})
        assert r_up.status_code == 200 and r_up.json()["result"].get("isError") is True
        assert "不可信外部唤醒" in "".join(x.get("text", "") for x in r_up.json()["result"].get("content", []))

        # 6) 桥接代理无 write 外部 key：收窄拒绝 upsert
        async with pool.acquire() as c:
            rc_ro = sealer.seal(json.dumps({"_caller_scopes": ["read", "sealed", "mail"]}, ensure_ascii=False))
            rid = await c.fetchval(
                """INSERT INTO butler_runs(job, trigger, input, status, request_context)
                   VALUES ('ask', 'key:ext-ro', $1, 'running', $2) RETURNING id""",
                sealer.seal("改邮箱筛选"),
                rc_ro,
            )
            await c.execute("UPDATE nijika_bridge_state SET busy_run_id = $1, busy_task_id = NULL, last_seen_at = now() WHERE id = 1", rid)
        st_nar, err_nar = _mcp(tc, her_key, "mail_routes", {"op": "upsert", "match_value": "ebay.com", "route": "bundle"})
        assert st_nar == "error" and "write" in err_nar

    async with pool.acquire() as c:
        await c.execute("UPDATE nijika_bridge_state SET busy_run_id = NULL, busy_task_id = NULL WHERE id = 1")
        # 确认全程未生成任何待拍板卡片
        assert int(await c.fetchval("SELECT count(*) FROM butler_items") or 0) == 0
        # 确认未改动邮件箱状态
        assert await c.fetchval("SELECT box FROM mail_messages WHERE id = 'm-eb-1'") == "inbox"



@pytest.mark.asyncio(loop_scope="session")
async def test_terminal_pointer_recovery_and_pending_cancellation_preserve_other_active_run(pool, clean, settings):
    from datetime import datetime, date
    from hakoniwa import nijika_bridge as bridge
    from hakoniwa.chat_bridge_runtime import ChatBridgeRuntime
    seal = server.Sealer(settings.seal_key.get_secret_value())
    rt = ChatBridgeRuntime(pool, seal, None, None, settings, date.today, datetime.now)
    async with pool.acquire() as c:
        async def run():
            return await c.fetchval("INSERT INTO butler_runs(job,trigger,status) VALUES('ask','owner','running') RETURNING id")
        stale, live = await run(), await run()
        claimed = await bridge.enqueue_task(c, seal, task_kind="user_chat", prompt="", run_id=live)
        await c.execute("UPDATE nijika_inbox SET bridge_status='claimed',claimed_at=now() WHERE id=$1", claimed)
        await bridge.ensure_state_row(c)
        await c.execute("UPDATE nijika_bridge_state SET busy_run_id=$1,busy_task_id=$2,last_seen_at=now() WHERE id=1",stale,claimed)
    await rt.recover()
    async with pool.acquire() as c:
        assert tuple(await c.fetchrow("SELECT busy_run_id,busy_task_id FROM nijika_bridge_state WHERE id=1")) == (None, claimed)
        assert await c.fetchval("SELECT status FROM butler_runs WHERE id=$1",stale) == "failed"
        assert (await bridge.active_turn_context(c, seal, explicit_run_id=stale))["_invalid_turn"]
        pending = await run()
        task = await bridge.enqueue_task(c, seal, task_kind="user_chat", prompt="", run_id=pending)
        await c.execute("UPDATE nijika_bridge_state SET busy_run_id=$1,busy_task_id=$2 WHERE id=1",live,task)
    assert await rt.cancel(pending)
    async with pool.acquire() as c:
        assert tuple(await c.fetchrow("SELECT busy_run_id,busy_task_id FROM nijika_bridge_state WHERE id=1")) == (live, None)
        assert await bridge.get_busy_run_id(c) == live
        assert (await bridge.active_turn_context(c, seal, explicit_task_id=task))["_invalid_turn"]
