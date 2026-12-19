"""Regression tests for Xiaoxia's Digital-Twin Producer QA reject-rework loop."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import t3_chat_bridge, t3_workspace, workshop_delivery, workshop_state
from hakoniwa.seal import Sealer


def test_render_t3_watch_envelope_qa_rework_gate_and_cap():
    prompt_r0, _ = t3_chat_bridge.render_t3_watch_envelope(
        status="completed",
        env_id="kettu-studio",
        env_label="Mac Studio",
        thread_id="th-qa-1",
        project="箱庭",
        title="样式统一",
        detail_excerpt="已改完",
        qa_rework_round=0,
    )
    assert "分身总监工真机验收关 · 第 1 轮" in prompt_r0
    assert "browser_take_screenshot" in prompt_r0
    assert "按本次改动实际涉及的范围" in prompt_r0
    assert "硬凑范围外卡点" in prompt_r0
    assert "op='send'" in prompt_r0
    assert "（不打扰）" in prompt_r0

    prompt_r3, _ = t3_chat_bridge.render_t3_watch_envelope(
        status="completed",
        env_id="kettu-studio",
        env_label="Mac Studio",
        thread_id="th-qa-1",
        project="箱庭",
        title="样式统一",
        detail_excerpt="已改完",
        qa_rework_round=3,
    )
    assert "已完成 3 轮自动打回返工" in prompt_r3
    assert "分身总监工真机验收关" not in prompt_r3


def test_render_t3_watch_envelope_waiting_empowers_digital_twin_proxy():
    prompt_w, _ = t3_chat_bridge.render_t3_watch_envelope(
        status="waiting",
        env_id="kettu-studio",
        env_label="Mac Studio",
        thread_id="th-wait-1",
        project="学马仕",
        title="自动爬塔升级",
        q_lines=["要不要顺手把这两项改好并实测上线？"],
        has_widget=True,
    )
    assert "数据分身" in prompt_w
    assert "花真钱/开付费算力" in prompt_w
    assert "删真实存量数据" in prompt_w
    assert "op='respond' 或 'send'" in prompt_w


@pytest.mark.asyncio(loop_scope="session")
async def test_bg_guard_allows_watched_thread_and_blocks_unwatched_manual(monkeypatch):
    st = SimpleNamespace(pool=None)

    monkeypatch.setattr(
        workshop_state,
        "find_active_watch",
        AsyncMock(return_value={"env_id": "kettu-studio", "thread_id": "th-watched", "rev": 1}),
    )
    assert await t3_workspace._bg_guard_manual_thread(st, "th-watched", "kettu-studio") is None

    monkeypatch.setattr(workshop_state, "find_active_watch", AsyncMock(return_value=None))
    monkeypatch.setattr(
        t3_workspace,
        "_read_thread_unified",
        AsyncMock(return_value={"meta": {"title": "用户手动会话", "is_dispatch": False}}),
    )
    blocked = await t3_workspace._bg_guard_manual_thread(st, "th-manual", "kettu-studio")
    assert blocked is not None and blocked.get("blocked_by") == "bg_manual_thread_guard"


@pytest.mark.asyncio(loop_scope="session")
async def test_qa_rework_rearms_watch_and_survives_silent_completion(pool, settings, clean):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()))
    env_id = "kettu-studio"
    tid = "th-rework-loop-1"
    key = f"{env_id}:{tid}"

    # 1. Owner-chat dispatch creates watch (rev=1, qa_rework_round=0)
    res1 = await workshop_state.register_nijika_watch(
        st,
        env_id=env_id,
        env_label="Mac Studio",
        thread_id=tid,
        project="箱庭",
        title="打磨工坊页面",
        tell_thread=None,
        origin="chat",
        sent="started",
    )
    assert res1 == "registered"
    w1 = await workshop_state.find_active_watch(st, env_id=env_id, thread_id=tid)
    assert w1 is not None and w1["rev"] == 1 and int(w1.get("qa_rework_round") or 0) == 0

    # Simulate patrol stamping notified_sig on rev=1
    async with pool.acquire() as conn:
        ws = await workshop_state._load_nijika_watches(conn)
        ws[key]["notified_sig"] = "completed:h:round1sig"
        ws[key]["last_status"] = "completed"
        await workshop_state._save_nijika_watches(conn, ws)

    # 2. During bg QA turn, Xiaoxia rejects via op='send' -> register_nijika_watch(qa_rework=True)
    res2 = await workshop_state.register_nijika_watch(
        st,
        env_id=env_id,
        env_label="Mac Studio",
        thread_id=tid,
        project="箱庭",
        title="打磨工坊页面",
        tell_thread=w1.get("tell_thread"),
        origin=w1["origin"],
        keep_notified_sig=True,
        sent="queued",
        qa_rework=True,
    )
    assert res2 == "registered"
    w2 = await workshop_state.find_active_watch(st, env_id=env_id, thread_id=tid)
    assert w2 is not None and w2["rev"] == 2 and w2["qa_rework_round"] == 1 and w2["last_status"] == "running"

    # 3. Xiaoxia ends QA turn silently ('（不打扰）') -> old expected_rev=1 MUST NOT retire watch!
    await t3_chat_bridge.on_t3_watch_task_complete(
        pool,
        st.sealer,
        ctx_dict={
            "environment_id": env_id,
            "thread_id": tid,
            "watch_sig": "completed:h:round1sig",
            "watch_status": "completed",
            "watch_rev": 1,
            "retire_on_done": True,
            "tell": True,
        },
        raw_status="done",
        told=None,
        reply_text="",
        silent=True,
    )
    w_after_reject = await workshop_state.find_active_watch(st, env_id=env_id, thread_id=tid)
    assert w_after_reject is not None and w_after_reject["rev"] == 2 and w_after_reject["qa_rework_round"] == 1

    # 4. Round 2 completes and Xiaoxia approves & reports to user (rev stays 2) -> watch cleanly retires!
    async with pool.acquire() as conn:
        ws = await workshop_state._load_nijika_watches(conn)
        ws[key]["notified_sig"] = "completed:h:round2sig"
        ws[key]["last_status"] = "completed"
        await workshop_state._save_nijika_watches(conn, ws)

    await t3_chat_bridge.on_t3_watch_task_complete(
        pool,
        st.sealer,
        ctx_dict={
            "environment_id": env_id,
            "thread_id": tid,
            "watch_sig": "completed:h:round2sig",
            "watch_status": "completed",
            "watch_rev": 2,
            "retire_on_done": True,
            "tell": True,
        },
        raw_status="done",
        told={"message_id": 999},
        reply_text="改好了且验过截图。",
        silent=False,
    )
    w_final = await workshop_state.find_active_watch(st, env_id=env_id, thread_id=tid)
    assert w_final is None


def test_workshop_delivery_accept_blocked_routes_to_fix_before_stopping(settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    base = "a" * 40
    head = "b" * 40
    d = workshop_delivery.initial(sealer, 1, "打磨样式", "req-1", "箱庭")
    d.update(phase="accept", base=base, head=head, reviews=1, ui=False)
    detail = {
        "meta": {"latest_run_id": "run-acc-1", "thread_id": "th-acc-1", "model": "gemini-4-neon", "provider": "kettu"},
        "messages": [{
            "role": "assistant",
            "run_id": "run-acc-1",
            "text": f'{{"result":"blocked","base":"{base}","head":"{head}","evidence":"按钮对比度太暗，半成品打回"}}',
        }],
        "activities": [
            {"run_id": "run-acc-1", "type": "command_execution", "command": "git rev-parse HEAD", "status": "completed", "exit_code": 0, "detail": head},
        ],
    }
    workshop_delivery.consume(d, detail, sealer, "箱庭")
    assert d["phase"] == "fix"
    assert d["reviews"] == 2
    assert "半成品打回" in sealer.open(d["issue"])


def test_empty_dispatch_promise_nudge_catches_fake_promise_and_allows_real_dispatch():
    import importlib.util
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("tap_under_test", root / "deploy/runtime/task_agent_profile.py")
    assert spec and spec.loader
    tap = importlib.util.module_from_spec(spec)
    sys.modules["tap_under_test"] = tap
    spec.loader.exec_module(tap)

    fake_reply = "我现在就派工坊把 1、2、3、5 这四项修掉，修完我逐项复验再回你。"
    read_only_calls = [
        {"tool": "mcp__alife__hakoniwa_nijika_t3", "args": {"op": "read", "thread_id": "abc"}, "ok": True},
        {"tool": "terminal", "args": {"command": "curl https://service.example.com"}, "ok": True},
    ]
    nudge = tap.empty_dispatch_promise_nudge(fake_reply, read_only_calls, lane="chat")
    assert "禁止空头支票" in nudge

    real_dispatch_calls = [
        *read_only_calls,
        {"tool": "mcp__alife__hakoniwa_nijika_t3", "args": {"op": "send", "thread_id": "abc", "message": "修 1/2/3/5"}, "ok": True},
    ]
    assert tap.empty_dispatch_promise_nudge(fake_reply, real_dispatch_calls, lane="chat") == ""
    assert tap.empty_dispatch_promise_nudge("这几个硬伤已经核完。", read_only_calls, lane="chat") == ""


def test_exit_gate_allows_readonly_systemctl_and_blocks_restart():
    import importlib.util
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("exit_gate_under_test", root / "deploy/runtime/exit_gate/__init__.py")
    assert spec and spec.loader
    eg = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(eg)

    assert eg.check_tool_call("terminal", {"command": "ssh oci 'systemctl is-active mingzhang-ledger.service; systemctl status foo'"}) is None
    assert eg.check_tool_call("terminal", {"command": "launchctl kickstart -k gui/501/com.hakoniwa.core"}) is None
    blocked_restart = eg.check_tool_call("terminal", {"command": "systemctl restart foo"})
    assert blocked_restart and blocked_restart.get("action") == "block"
    blocked_bootout = eg.check_tool_call("terminal", {"command": "launchctl bootout gui/1/example"})
    assert blocked_bootout and blocked_bootout.get("action") == "block"


def test_kettu_resolve_ready_agent_falls_back_to_suffixed_antigravity():
    from hakoniwa import kettu_desktop

    agents = [
        {"id": "claude-code", "status": "ready"},
        {"id": "antigravity~midori", "status": "ready"},
        {"id": "antigravity~cat", "status": "ready"},
        {"id": "antigravity~agent", "status": "ready"},
    ]
    aid, info = kettu_desktop._resolve_ready_agent(agents, "")
    assert aid == "antigravity~agent" and info is not None
    aid2, _ = kettu_desktop._resolve_ready_agent(agents, "antigravity")
    assert aid2 == "antigravity~agent"
    aid3, _ = kettu_desktop._resolve_ready_agent([a for a in agents if a["id"] != "antigravity~agent"], "")
    assert aid3 == "antigravity~cat"
    aid4, _ = kettu_desktop._resolve_ready_agent(agents, "cat")
    assert aid4 == "antigravity~cat"


@pytest.mark.asyncio(loop_scope="session")
async def test_kettu_launch_interactive_uses_worktree_path_and_null_project_for_scratch(tmp_path):
    import subprocess
    from hakoniwa import kettu_desktop

    # Create a tiny git repo + linked worktree
    repo = tmp_path / "repo"
    wt = tmp_path / "wt-1"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "T"], check=True)
    (repo / "a.txt").write_text("hi")
    subprocess.run(["git", "-C", str(repo), "add", "a.txt"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "wt1", str(wt)], check=True)

    calls = []

    async def fake_call(name, args):
        calls.append((name, args))
        if name == "list_agents":
            return {"agents": [{"id": "antigravity~agent", "status": "ready", "modes": ["default", "dangerously-skip-permissions"], "models": [{"id": "gemini-4-neon", "efforts": ["high"]}]}]}
        if name == "start_session":
            if args.get("project") is None:
                return {"id": "sid-scratch", "status": "running", "agent": "antigravity~agent"}
            return {
                "id": "sid-wt",
                "status": "running",
                "agent": "antigravity~agent",
                "project": str(repo),
                "worktree_path": str(wt),
            }
        raise AssertionError(f"unexpected call {name}")

    res_wt = await kettu_desktop.launch_interactive(
        fake_call, project_path=repo, project_name="箱庭", prompt="修 bug", worktree=True
    )
    assert res_wt["ok"] is True and res_wt["thread_id"] == "sid-wt"
    assert calls[-1][1]["mode"] == "dangerously-skip-permissions"

    res_scratch = await kettu_desktop.launch_interactive(
        fake_call, project_path=None, project_name="随手对话", prompt="随手任务", worktree=False
    )
    assert res_scratch["ok"] is True and res_scratch["thread_id"] == "sid-scratch"
    assert "project" in calls[-1][1] and calls[-1][1]["project"] is None


def test_exit_gate_blocks_project_repo_code_writes_in_all_lanes_and_remote_prod_ssh_mutations():
    import importlib.util
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("exit_gate_repo_guard", root / "deploy/runtime/exit_gate/__init__.py")
    assert spec and spec.loader
    eg = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(eg)

    home = eg.ALLOWED_WRITE_ROOTS[0]
    for lane in ("chat", "task", "bg"):
        with eg.wake_guard_context({"trusted_input": True}, lane=lane, task_id=101, session_id=f"s-{lane}"):
            b1 = eg.check_tool_call("write_file", {"path": f"{home}/Developer/hakoniwa/hakoniwa/foo.py"})
            assert b1 and b1.get("action") == "block" and "绝不当第二个编码工坊" in b1["message"]
            b2 = eg.check_tool_call("write_file", {"path": f"{home}/Library/Application Support/Kettu/scratch/s1/app.py"})
            assert b2 and b2.get("action") == "block"
            assert eg.check_tool_call("write_file", {"path": "/tmp/qa_verify.py"}) is None

    # 远端 SSH 生产写配置/杀进程必须被拦，但只读核验放行
    with eg.wake_guard_context({"trusted_input": True}, lane="chat", task_id=102, session_id="s-ssh"):
        for bad_cmd in (
            "ssh -o ConnectTimeout=15 oci 'cd /path/to/user/services/mingzhang-ledger && printf \"AUTH_MODE=enforce\\n\" > .env'",
            "ssh oci 'cp /path/to/user/services/app/.env /path/to/user/services/app/.env.bak'",
            "ssh oci 'kill 2276048 || true'",
            "ssh oci 'pkill -f mingzhang-ledger'",
            "ssh oci 'sed -i s/observe/enforce/ /path/to/user/services/mingzhang-ledger/.env'",
        ):
            res = eg.check_tool_call("terminal", {"command": bad_cmd})
            assert res and res.get("action") == "block" and "SSH" in res["message"], (bad_cmd, res)
        for ok_cmd in (
            "ssh -o ConnectTimeout=15 oci 'curl -s -o /dev/null -w \"%{http_code}\" http://127.0.0.1:3456/api/invoices' 2>&1",
            "ssh oci 'systemctl status mingzhang-ledger; ps -eo pid,cmd | grep node'",
            "ssh oci 'cd /path/to/user/services/mingzhang-ledger && node -e \"console.log(1)\"'",
            "ssh oci 'curl -s -o /tmp/certs.json https://example.cloudflareaccess.com/cdn-cgi/access/certs'",
        ):
            assert eg.check_tool_call("terminal", {"command": ok_cmd}) is None, ok_cmd

    # 后台自动盯梢禁止翻 browser_vault，且主聊活跃时后台 Playwright 不得抢占共用 CDP 标签页
    with eg.wake_guard_context({"trusted_input": True}, lane="bg", task_id=103, session_id="s-bg-vault"):
        bv = eg.check_tool_call("browser_vault", {"action": "list"})
        assert bv and bv.get("action") == "block" and "browser_vault" in bv["message"]
        with eg.wake_guard_context({"trusted_input": True}, lane="chat", task_id=104, session_id="s-chat-active"):
            # chat 活跃期模拟：用一个单独任务 ID 触发 bg 视角
            pass
    # 独立测试 _chat_holds_desktop 置真时 bg Playwright 被防撞拦截
    with eg.wake_guard_context({"trusted_input": True}, lane="chat", task_id=201, session_id="chat-busy"):
        with eg.wake_guard_context({"trusted_input": True}, lane="bg", task_id=202, session_id="bg-pw"):
            pw_block = eg.check_tool_call("mcp__playwright__browser_navigate", {"url": "http://127.0.0.1:3456"}, task_id="202")
            assert pw_block and pw_block.get("action") == "block" and "双车道防撞" in pw_block["message"]


def test_t3_watch_update_build_wake_spec_is_trusted_by_default_but_respects_untrusted_override():
    from hakoniwa import nijika_bridge, t3_chat_bridge

    # 正常本机工坊盯梢回传默认可信（允许读只读终端、sealed 上下文和 op='send' 打回返工）
    w_upd = nijika_bridge.build_wake_spec(
        "agent_note", sender="t3_workshop", job="t3_watch_update", context={"wake": {"allow_silence": True}}
    )
    assert w_upd["trusted_input"] is True
    w_stall = nijika_bridge.build_wake_spec(
        "agent_note", sender="t3_workshop", job="t3_watch_stall", context={"wake": {"allow_silence": True}}
    )
    assert w_stall["trusted_input"] is True
    # 显式传入 trusted_input=False（巡检隔离场景）或 start_receipt 仍保持不可信
    w_explicit_false = nijika_bridge.build_wake_spec(
        "agent_note", sender="t3_workshop", job="t3_watch_update", context={"wake": {"trusted_input": False}}
    )
    assert w_explicit_false["trusted_input"] is False
    w_receipt = nijika_bridge.build_wake_spec(
        "agent_note", sender="t3_workshop", job="start_receipt", context={}
    )
    assert w_receipt["trusted_input"] is False

    # 信封明确要求遇登录墙绝不翻 browser_vault / 不放行 UI、且绝不 SSH 上生产手改 .env
    prompt, _ = t3_chat_bridge.render_t3_watch_envelope(
        status="completed",
        env_id="kettu-studio",
        env_label="Mac Studio · Kettu",
        thread_id="s-login-wall",
        project="报账系统",
        title="复验",
        summary="已完成",
        detail_excerpt="已完成",
        qa_rework_round=0,
    )
    assert "browser_vault" in prompt and "登录墙" in prompt and "绝不放行 UI 验收" in prompt
    assert "绝不 SSH 上生产改 .env" in prompt


@pytest.mark.asyncio(loop_scope="session")
async def test_find_active_watch_accepts_compound_env_id_and_kettu_send_card_not_expired_when_settled(pool, clean, settings, monkeypatch):
    from hakoniwa import t3_workspace, workshop_kettu, workshop_state
    from hakoniwa.seal import Sealer

    seal = Sealer(settings.seal_key.get_secret_value())
    st = SimpleNamespace(pool=pool, sealer=seal, settings=settings)
    env_id, bare_tid = workshop_kettu.ENV_ID, "426d033f-8590-47f5-b260-58b1eb9b65bb"
    await workshop_state.register_nijika_watch(
        st, env_id=env_id, env_label="Mac Studio · Kettu", thread_id=bare_tid,
        project="箱庭", title="Shopify 首投简报", tell_thread=64, origin="chat",
    )
    # Compound thread_id ("kettu-studio:<uuid>") WITH explicit env_id="kettu-studio" must still match active watch!
    found = await workshop_state.find_active_watch(st, env_id=env_id, thread_id=f"{env_id}:{bare_tid}")
    assert found is not None and found["thread_id"] == bare_tid
    assert await t3_workspace._bg_guard_manual_thread(st, f"{env_id}:{bare_tid}", env_id) is None

    # Kettu marks completed idle sessions as settled=True (archived=False); legitimate t3_send cards must stay open.
    cid = await t3_workspace.propose_thread_card(
        st, env_id=env_id, env_label="Mac Studio · Kettu", thread_id=bare_tid, project="箱庭",
        title="Shopify 首投简报补充", why="补齐投放口径",
        action={"type": "t3_send", "environment_id": env_id, "thread_id": bare_tid, "message": "补齐口径"},
    )
    assert cid is not None
    monkeypatch.setattr(workshop_kettu, "get_snapshot", lambda: {
        "online": True,
        "threads": [{"thread_id": bare_tid, "status": "idle", "settled": True, "archived": False}],
    })
    assert await t3_workspace._reconcile_open_t3_cards(st) == 0
    assert await pool.fetchval("SELECT status FROM butler_items WHERE id=$1", cid) == "open"


@pytest.mark.asyncio(loop_scope="session")
async def test_t3_workshop_silent_reply_not_overridden_by_open_card(pool, clean, settings):
    from hakoniwa import nijika_bridge as bridge
    from hakoniwa.seal import Sealer

    seal = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads(title) VALUES ('主对话') RETURNING id")
        task_id = await bridge.enqueue_task(
            c, seal, task_kind="agent_note", sender="t3_workshop", job="t3_watch_update",
            prompt="工坊完成通知", context={"tell": True, "tell_thread": tid, "wake": {"allow_silence": True}},
        )
        await c.execute("UPDATE nijika_inbox SET bridge_status='claimed' WHERE id=$1", task_id)
        await c.execute(
            """INSERT INTO butler_items(key, mode, kind, title, why, action, status, atype, bridge_task_id)
               VALUES ('t3:test:silent', 'suggested', '待办', $1, $2, $3, 'open', 't3_send', $4)""",
            seal.seal("测试卡"), seal.seal("后台建议"), seal.seal('{"type":"t3_send"}'), task_id,
        )
    await bridge.complete_task(pool, seal, None, {"task_id": task_id, "status": "done", "reply": "（不打扰）"})
    assert await pool.fetchval("SELECT count(*) FROM chat_messages WHERE thread_id=$1", tid) == 0


def test_mcp_breaker_403_exempt_patch_behavior(tmp_path):
    import json
    import re
    import subprocess
    import sys
    from pathlib import Path
    from types import SimpleNamespace

    patcher = Path(__file__).resolve().parents[1] / "deploy" / "runtime" / "patches" / "apply_mcp_breaker_403_exempt.py"
    sample = tmp_path / "tools" / "mcp_tool_handlers.py"
    sample.parent.mkdir(parents=True)
    sample.write_text(
        "import json\nimport time\n\n"
        'def _result_is_error(result) -> bool:\n'
        '    """True only for a JSON payload carrying an ``error`` key (non-JSON = success)."""\n'
        '    try:\n'
        '        return "error" in json.loads(result)\n'
        '    except (json.JSONDecodeError, TypeError):\n'
        '        return False\n\n\n'
        'def _record_call_outcome(server_name: str, result) -> Any:\n'
        '    """Breaker bookkeeping: an error payload from the tool itself still counts as a strike (ref),\n'
        '    flagged as an application error so the open-breaker message stays truthful."""\n'
        '    if _result_is_error(result):\n'
        '        _core._bump_server_error(server_name, application=True)\n'
        '    else:\n'
        '        _core._reset_server_error(server_name)\n'
        '    return result\n',
        encoding="utf-8",
    )
    assert subprocess.run([sys.executable, str(patcher), "--check", "--root", str(tmp_path)]).returncode == 1
    assert subprocess.run([sys.executable, str(patcher), "--apply", "--root", str(tmp_path)]).returncode == 0
    assert subprocess.run([sys.executable, str(patcher), "--check", "--root", str(tmp_path)]).returncode == 0

    bumps, resets = [], []
    ns = {"Any": object, "_core": SimpleNamespace(
        _bump_server_error=lambda s, application=False: bumps.append((s, application)),
        _reset_server_error=lambda s: resets.append(s),
    )}
    exec(compile(sample.read_text(encoding="utf-8"), str(sample), "exec"), ns)
    for err in (
        '{"error": "Error executing tool hakoniwa_nijika_brief: 403 封存内容要 sealed 权限"}',
        '{"error": "Error executing tool hakoniwa_nijika_t3: 403 当前回合未获工坊授权"}',
        '{"error": "Error executing tool hakoniwa_digest: 403 需要 read 作用域"}',
        '{"ok": false, "blocked_by": "bg_manual_thread_guard", "error": "blocked"}',
    ):
        assert ns["_result_is_auth_refusal"](err) is True
        ns["_record_call_outcome"]("alife", err)
    assert bumps == []
    # Genuine non-auth tool error still bumps breaker as before
    ns["_record_call_outcome"]("alife", '{"error": "connection reset by peer"}')
    assert bumps == [("alife", True)]
    ns["_record_call_outcome"]("alife", '{"ok": true}')
    assert resets == ["alife"]

