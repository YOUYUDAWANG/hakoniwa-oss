from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from deploy.mac import kettu_pickup as pickup


@pytest.mark.parametrize('match', [False, True])
async def test_pickup_checks_identity_before_claim(tmp_path, monkeypatch, match):
    calls = []
    @asynccontextmanager
    async def connect():
        async def call(name, args):
            assert name == 'list_agents'
            return {'agents': [{'id': 'antigravity', 'status': 'ready', 'models': [
                {'id': m, 'efforts': ['high']} for m in pickup.desktop.PHASE_MODELS.values()]}]}
        yield call

    async def post(self, url, *, json, headers):
        calls.append((url, json))
        assert headers['Authorization'] == 'Bearer test-only'
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'ok': True, 'job': None, 'available': True})

    monkeypatch.setattr(pickup.worker, '_git', lambda *a: None)
    monkeypatch.setattr(pickup.desktop, 'connect', connect)
    monkeypatch.setattr(pickup, 'check_account', lambda *args: match)
    monkeypatch.setattr(pickup.httpx.AsyncClient, 'post', post)
    key = tmp_path / 'test-key'
    key.write_text('test-only')
    args = SimpleNamespace(check=False, server='https://workshop.test', account='blue', agy=None,
        tests=['tests/test_demo.py'], root=tmp_path, repo=tmp_path, key_file=key)
    if match:
        await pickup.tick(args)
        assert calls[1:] == [('https://workshop.test/api/workshop/kettu/exchange', {'op': 'claim'})]
    else:
        with pytest.raises(RuntimeError, match='无法核实'):
            await pickup.tick(args)
        assert [body for _, body in calls] == [{"op": "peek"}]


def _make_git_repo_and_worktree(tmp_path, name: str):
    import subprocess
    repo = tmp_path / name
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Tester"], check=True)
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    wt = tmp_path / f"{name}-wt"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b", f"wt-{name}", str(wt)], check=True)
    return repo, wt


async def test_handle_rpc_start_send_interrupt_organize(tmp_path):
    repo, wt = _make_git_repo_and_worktree(tmp_path, "nenrin")
    seen = []

    async def fake_call(name, args):
        seen.append((name, args))
        if name == "list_agents":
            return {"agents": [{"id": "antigravity", "name": "Google Antigravity", "status": "ready", "models": [{"id": "gemini-4-neon", "name": "Gemini 4 Neon", "efforts": ["high"]}]}]}
        if name == "start_session":
            return {"id": "sess-9", "title": args.get("title", "t"), "status": "running", "project": str(wt), "model": {"id": "gemini-4-neon"}}
        if name == "send_message":
            return {"ok": True}
        if name in ("stop_session", "archive_session", "rename_session"):
            return {"ok": True}
        if name == "get_session":
            return {"id": args["id"], "title": "演示", "status": "idle", "project": str(repo), "agent": "antigravity", "model": {"id": "gemini-4-neon"}}
        if name == "read_session_history":
            assert 1 <= int(args["limit"]) <= 20
            return {"total_turns": 1, "turns": [{"number": 1, "agent": "Google Antigravity", "text": "The user:\nhello\n\nGoogle Antigravity:\nhi"}]}
        if name == "list_sessions":
            assert args.get("include_archived") is True
            return {"sessions": [{"id": "sess-old", "title": "归档", "archived": True, "project": str(repo)}]}
        raise AssertionError(f"unexpected {name}")

    pmap = {"年轮": repo}
    started = await pickup.handle_rpc(fake_call, "start", {"project": "年轮", "prompt": "同步检查", "worktree": True}, pmap)
    assert started["ok"] and started["thread_id"] == "sess-9" and started["project"] == "年轮"
    detail = await pickup.handle_rpc(fake_call, "detail", {"thread_id": "sess-9", "max_messages": 60, "include_diff": False}, pmap)
    assert detail["ok"] and len(detail["messages"]) == 2
    archived = await pickup.handle_rpc(fake_call, "archived", {}, pmap)
    assert archived["ok"] and len(archived["threads"]) == 1
    sent = await pickup.handle_rpc(fake_call, "send", {"thread_id": "sess-9", "message": "加个测试", "mode": "steer"}, pmap)
    assert sent["ok"] and sent["status"] == "steered"
    stopped = await pickup.handle_rpc(fake_call, "interrupt", {"thread_id": "sess-9"}, pmap)
    assert stopped["ok"] and stopped["status"] == "interrupted"
    org = await pickup.handle_rpc(fake_call, "organize", {"thread_id": "sess-9", "action": "rename", "value": "新标题"}, pmap)
    assert org["ok"] and org["action"] == "rename"


async def test_bridge_session_breaks_out_on_connection_closed_in_sync(tmp_path):
    import asyncio
    calls = 0

    async def flaky_call(name, args):
        nonlocal calls
        calls += 1
        if calls > 2:
            raise RuntimeError("Connection closed")
        if name == "list_agents":
            return {"agents": []}
        return {"sessions": []}

    async def fake_exchange(body, timeout=25.0):
        if body.get("op") == "rpc_poll":
            await asyncio.sleep(10)
            return {"ok": True, "rpc": None}
        return {"ok": True, "available": False}

    args = SimpleNamespace(agy=None, account="blue", repo=tmp_path, tests=["tests/test_demo.py"])
    with pytest.raises(ExceptionGroup) as eg:
        await asyncio.wait_for(
            pickup._run_bridge_session(
                args,
                exchange=fake_exchange,
                call=flaky_call,
                root=tmp_path,
                project_map={"箱庭": tmp_path},
                delivery_repos={"箱庭": tmp_path},
                sync_interval_idle=0.01,
                sync_interval_live=0.01,
                delivery_interval=10.0,
            ),
            timeout=2.0,
        )
    assert any("Connection closed" in str(e) for e in eg.value.exceptions)


async def test_bridge_session_reports_rpc_error_then_reconnects_on_connection_closed(tmp_path):
    import asyncio
    import subprocess
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    sent_results = []
    rpc_sent = False

    async def flaky_call(name, args):
        if name == "list_agents" and not rpc_sent:
            return {"agents": []}
        if name == "list_sessions" and not rpc_sent:
            return {"sessions": []}
        raise RuntimeError("Connection closed")

    async def fake_exchange(body, timeout=25.0):
        nonlocal rpc_sent
        op = body.get("op")
        if op == "rpc_poll":
            if not rpc_sent:
                rpc_sent = True
                return {"ok": True, "rpc": {"id": "req-1", "action": "start", "payload": {"project": "箱庭", "prompt": "hi"}}}
            await asyncio.sleep(10)
            return {"ok": True, "rpc": None}
        if op == "rpc_result":
            sent_results.append(body)
            return {"ok": True}
        return {"ok": True, "available": False}

    args = SimpleNamespace(agy=None, account="blue", repo=tmp_path, tests=["tests/test_demo.py"])
    with pytest.raises(ExceptionGroup) as eg:
        await asyncio.wait_for(
            pickup._run_bridge_session(
                args,
                exchange=fake_exchange,
                call=flaky_call,
                root=tmp_path,
                project_map={"箱庭": tmp_path},
                delivery_repos={"箱庭": tmp_path},
                sync_interval_idle=10.0,
                sync_interval_live=10.0,
                delivery_interval=10.0,
            ),
            timeout=2.0,
        )
    assert any("Connection closed" in str(e) for e in eg.value.exceptions)
    assert len(sent_results) == 1
    assert sent_results[0]["id"] == "req-1" and sent_results[0]["ok"] is False and "Connection closed" in sent_results[0]["error"]


@pytest.mark.parametrize(
    "server",
    [
        "https://workshop.test",
        "https://workshop.test:8443/",
        "http://127.0.0.1:8890",
        "http://127.0.0.1",
        "http://127.0.0.1:8890/",
        "http://localhost:8890",
        "http://LOCALHOST:8890/",
    ],
)
def test_validate_args_accepts_https_and_pure_loopback_http(tmp_path, server):
    args = SimpleNamespace(
        server=server,
        tests=["tests/test_demo.py"],
        root=tmp_path / "jobs",
        repo=tmp_path,
    )
    root, pmap = pickup._validate_args(args)
    assert root == (tmp_path / "jobs").resolve()
    assert isinstance(pmap, dict)


@pytest.mark.parametrize(
    "bad_server",
    [
        "http://workshop.test",
        "http://workshop.test:8890",
        "http://127.0.0.1:8890",
        "http://192.168.1.50:8890",
        "http://10.0.0.1:8890",
        "http://0.0.0.0:8890",
        "http://localhost.evil.test:8890",
        "http://127.0.0.1.evil.test:8890",
        "http://user@127.0.0.1:8890",
        "http://user:pass@127.0.0.1:8890",
        "http://127.0.0.1:8890/api",
        "http://127.0.0.1:8890?a=1",
        "http://127.0.0.1:8890#frag",
        "ftp://127.0.0.1:8890",
        "http://127.0.0.1:notaport",
        "",
    ],
)
def test_validate_args_rejects_non_loopback_http_and_malformed_urls(tmp_path, bad_server):
    args = SimpleNamespace(
        server=bad_server,
        tests=["tests/test_demo.py"],
        root=tmp_path / "jobs",
        repo=tmp_path,
    )
    with pytest.raises(ValueError, match="HTTPS"):
        pickup._validate_args(args)


async def test_handle_rpc_start_rejects_unknown_or_empty_project_without_falling_back_to_hakoniwa(tmp_path):
    pickup.reset_start_idempotency()
    hk = tmp_path / "hakoniwa"
    (hk / ".git").mkdir(parents=True)
    called = []

    async def fake_call(name, args):
        called.append((name, args))
        raise AssertionError("unknown project must fail before calling Kettu MCP")

    pmap = {"箱庭": hk}
    for bad_project in ("未知仓库", "", "   "):
        with pytest.raises(ValueError):
            await pickup.handle_rpc(fake_call, "start", {"project": bad_project, "prompt": "改代码"}, pmap)
    assert called == []


async def test_handle_rpc_start_rejects_mismatched_returned_project_path(tmp_path):
    import subprocess
    pickup.reset_start_idempotency()
    nenrin = tmp_path / "nenrin"
    other = tmp_path / "hakoniwa"
    nested = nenrin / "nested_foreign"
    for p in (nenrin, other, nested):
        p.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(p)], check=True)
    subprocess.run(["git", "-C", str(nenrin), "config", "user.email", "t@t.test"], check=True)
    subprocess.run(["git", "-C", str(nenrin), "config", "user.name", "t"], check=True)
    (nenrin / "README.md").write_text("hi\n")
    subprocess.run(["git", "-C", str(nenrin), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(nenrin), "commit", "-q", "-m", "init"], check=True)
    sibling_wt = tmp_path / "nenrin-wt-1"
    subprocess.run(["git", "-C", str(nenrin), "worktree", "add", "-q", "-b", "wt-1", str(sibling_wt)], check=True)

    # 1. Valid sibling worktree sharing git-common-dir MUST be accepted
    async def wt_call(name, args):
        if name == "list_agents":
            return {"agents": [{"id": "antigravity", "status": "ready", "models": [{"id": "gemini-4-neon", "efforts": ["high"]}]}]}
        if name == "start_session":
            return {"id": "sess-wt", "project": str(sibling_wt), "status": "running", "model": {"id": "gemini-4-neon"}}
        raise AssertionError(name)

    ok_wt = await pickup.handle_rpc(
        wt_call, "start", {"project": "年轮", "prompt": "检查", "initial_message_id": "wt-ok-1"}, {"年轮": nenrin}
    )
    assert ok_wt["ok"] and ok_wt["thread_id"] == "sess-wt"

    # 2. Nested foreign git repo / nonexistent subdir / wrong repo MUST quarantine and block duplicate launch
    for idx, bad_ret in enumerate((str(other), str(nested), str(nenrin / "does-not-exist"), "")):
        start_count = 0

        async def wrong_path_call(name, args):
            nonlocal start_count
            if name == "list_agents":
                return {"agents": [{"id": "antigravity", "status": "ready", "models": [{"id": "gemini-4-neon", "efforts": ["high"]}]}]}
            if name == "start_session":
                start_count += 1
                return {"id": f"sess-bad-{idx}", "project": bad_ret, "status": "running", "model": {"id": "gemini-4-neon"}}
            if name == "get_session":
                return {"id": f"sess-bad-{idx}", "project": bad_ret}
            raise AssertionError(name)

        req_id = f"quarantine-case-{idx}"
        with pytest.raises(pickup.desktop.UncertainLaunchError) as ei:
            await pickup.handle_rpc(
                wrong_path_call, "start", {"project": "年轮", "prompt": "检查", "initial_message_id": req_id}, {"年轮": nenrin, "箱庭": other}
            )
        assert ei.value.quarantined is True and ei.value.thread_id == f"sess-bad-{idx}"
        # Second call with same req_id MUST NOT invoke start_session again
        with pytest.raises(pickup.desktop.UncertainLaunchError) as ei2:
            await pickup.handle_rpc(
                wrong_path_call, "start", {"project": "年轮", "prompt": "检查", "initial_message_id": req_id}, {"年轮": nenrin, "箱庭": other}
            )
        assert ei2.value.quarantined is True and start_count == 1

    # 3. Empty override path "年轮=" MUST NOT map to current working directory
    pmap_override = pickup.discover_project_map(other, ["年轮=", "自定义=   "])
    assert "自定义" not in pmap_override
    if "年轮" in pmap_override:
        assert pmap_override["年轮"] != pickup.Path("").resolve()
    pickup.reset_start_idempotency()


async def test_handle_rpc_start_idempotency_and_uncertain_blocks_duplicate_launch(tmp_path):
    import asyncio
    pickup.reset_start_idempotency()
    repo, wt = _make_git_repo_and_worktree(tmp_path, "nenrin")
    start_calls = 0

    async def slow_call(name, args):
        nonlocal start_calls
        if name == "list_agents":
            return {"agents": [{"id": "antigravity", "status": "ready", "models": [{"id": "gemini-4-neon", "efforts": ["high"]}]}]}
        if name == "start_session":
            start_calls += 1
            await asyncio.sleep(0.05)
            return {"id": f"sess-{start_calls}", "project": str(wt), "status": "running", "model": {"id": "gemini-4-neon"}}
        raise AssertionError(name)

    payload = {"project": "年轮", "prompt": "同步", "initial_message_id": "req-idem-1"}
    r1, r2 = await asyncio.gather(
        pickup.handle_rpc(slow_call, "start", payload, {"年轮": repo}),
        pickup.handle_rpc(slow_call, "start", payload, {"年轮": repo}),
    )
    r3 = await pickup.handle_rpc(slow_call, "start", payload, {"年轮": repo})
    assert start_calls == 1
    assert r1["thread_id"] == r2["thread_id"] == r3["thread_id"] == "sess-1"
    assert r3.get("deduplicated") is True

    # Same request ID with different parameters MUST raise ValueError conflict
    with pytest.raises(ValueError, match="开单编号冲突"):
        await pickup.handle_rpc(
            slow_call, "start", {"project": "年轮", "prompt": "改了参数", "initial_message_id": "req-idem-1"}, {"年轮": repo}
        )

    # Transport error during start_session marks uncertain and blocks automatic second launch
    uncertain_calls = 0

    async def drop_on_start(name, args):
        nonlocal uncertain_calls
        if name == "list_agents":
            return {"agents": [{"id": "antigravity", "status": "ready", "models": [{"id": "gemini-4-neon", "efforts": ["high"]}]}]}
        if name == "start_session":
            uncertain_calls += 1
            raise RuntimeError("Connection closed")
        raise AssertionError(name)

    bad_payload = {"project": "年轮", "prompt": "同步", "initial_message_id": "req-uncertain-1"}
    with pytest.raises(pickup.desktop.UncertainLaunchError):
        await pickup.handle_rpc(drop_on_start, "start", bad_payload, {"年轮": repo})
    with pytest.raises(pickup.desktop.UncertainLaunchError):
        await pickup.handle_rpc(drop_on_start, "start", bad_payload, {"年轮": repo})
    assert uncertain_calls == 1

    # Decoupled delivery: if rpc_result exchange fails after handle_rpc succeeds, NEVER send ok=False!
    delivered_bodies = []
    rpc_polled = False
    ack_attempts = 0

    async def ok_call(name, args):
        if name == "list_agents":
            return {"agents": [{"id": "antigravity", "status": "ready", "models": [{"id": "gemini-4-neon", "efforts": ["high"]}]}]}
        if name == "list_sessions":
            return {"sessions": []}
        if name == "start_session":
            return {"id": "sess-real-ok", "project": str(wt), "status": "running", "model": {"id": "gemini-4-neon"}}
        raise AssertionError(name)

    async def flaky_ack_exchange(body, timeout=25.0):
        nonlocal rpc_polled, ack_attempts
        op = body.get("op")
        if op == "rpc_poll":
            if not rpc_polled:
                rpc_polled = True
                return {"ok": True, "rpc": {"id": "rpc-ack-1", "action": "start",
                                            "payload": {"project": "年轮", "prompt": "hi", "initial_message_id": "m-ack-1"}}}
            await asyncio.sleep(10)
            return {"ok": True, "rpc": None}
        if op == "rpc_result":
            delivered_bodies.append(dict(body))
            ack_attempts += 1
            if ack_attempts == 1:
                raise RuntimeError("ack timeout")
            return {"ok": True}
        return {"ok": True, "available": False}

    args = SimpleNamespace(agy=None, account="blue", repo=repo, tests=["tests/test_demo.py"])
    task = asyncio.create_task(
        pickup._run_bridge_session(
            args, exchange=flaky_ack_exchange, call=ok_call, root=tmp_path,
            project_map={"年轮": repo}, delivery_repos={"年轮": repo},
            sync_interval_idle=10.0, sync_interval_live=10.0, delivery_interval=10.0,
        )
    )
    for _ in range(40):
        if ack_attempts >= 2:
            break
        await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(delivered_bodies) == 2
    assert all(b["ok"] is True and b["result"]["thread_id"] == "sess-real-ok" for b in delivered_bodies)
    pickup.reset_start_idempotency()


async def test_round2_worktree_isolation_post_sid_quarantine_and_shielded_waiter(tmp_path):
    import asyncio
    pickup.reset_start_idempotency()
    repo, wt = _make_git_repo_and_worktree(tmp_path, "nenrin")

    # 1. worktree=True returning original base repo path (not isolated worktree) MUST quarantine!
    async def same_repo_call(name, args):
        if name == "list_agents":
            return {"agents": [{"id": "antigravity", "status": "ready", "models": [{"id": "gemini-4-neon", "efforts": ["high"]}]}]}
        if name == "start_session":
            return {"id": "sess-not-isolated", "project": str(repo), "status": "running", "model": {"id": "gemini-4-neon"}}
        raise AssertionError(name)

    with pytest.raises(pickup.desktop.LaunchQuarantineError) as ei:
        await pickup.handle_rpc(
            same_repo_call, "start", {"project": "年轮", "prompt": "必须隔离", "worktree": True, "initial_message_id": "m-iso-1"}, {"年轮": repo}
        )
    assert ei.value.thread_id == "sess-not-isolated" and ei.value.quarantined is True

    # 2. held / worktree_gone / worktree=False MUST quarantine!
    for idx, extra in enumerate([{"held": True}, {"worktree_gone": True}, {"worktree": False}]):
        async def degraded_call(name, args, _extra=extra, _i=idx):
            if name == "list_agents":
                return {"agents": [{"id": "antigravity", "status": "ready", "models": [{"id": "gemini-4-neon", "efforts": ["high"]}]}]}
            if name == "start_session":
                return {"id": f"sess-deg-{_i}", "project": str(wt), "status": "running", **_extra}
            raise AssertionError(name)

        with pytest.raises(pickup.desktop.LaunchQuarantineError) as deg_err:
            await pickup.handle_rpc(
                degraded_call, "start", {"project": "年轮", "prompt": "退化检查", "worktree": True, "initial_message_id": f"m-deg-{idx}"}, {"年轮": repo}
            )
        assert deg_err.value.thread_id == f"sess-deg-{idx}"

    # 3. Post-SID ordinary exception (e.g. Path("~no_such_user_xyz_999").expanduser() -> RuntimeError)
    # MUST be wrapped as LaunchQuarantineError and NEVER allow clean retry!
    bad_expand_calls = 0

    async def bad_expand_call(name, args):
        nonlocal bad_expand_calls
        if name == "list_agents":
            return {"agents": [{"id": "antigravity", "status": "ready", "models": [{"id": "gemini-4-neon", "efforts": ["high"]}]}]}
        if name == "start_session":
            bad_expand_calls += 1
            return {"id": "sess-tilde", "project": "~nonexistent_user_xyz_999/repo", "status": "running"}
        raise AssertionError(name)

    with pytest.raises(pickup.desktop.LaunchQuarantineError) as tilde_err:
        await pickup.handle_rpc(
            bad_expand_call, "start", {"project": "年轮", "prompt": "展开异常", "worktree": True, "initial_message_id": "m-tilde-1"}, {"年轮": repo}
        )
    assert tilde_err.value.thread_id == "sess-tilde"
    with pytest.raises(pickup.desktop.LaunchQuarantineError) as tilde_retry:
        await pickup.handle_rpc(
            bad_expand_call, "start", {"project": "年轮", "prompt": "展开异常", "worktree": True, "initial_message_id": "m-tilde-1"}, {"年轮": repo}
        )
    assert tilde_retry.value.thread_id == "sess-tilde" and bad_expand_calls == 1

    # 4. Canceling a duplicate waiter MUST NOT cancel the shared launch task
    gate = asyncio.Event()
    shield_starts = 0

    async def gated_call(name, args):
        nonlocal shield_starts
        if name == "list_agents":
            return {"agents": [{"id": "antigravity", "status": "ready", "models": [{"id": "gemini-4-neon", "efforts": ["high"]}]}]}
        if name == "start_session":
            shield_starts += 1
            await gate.wait()
            return {"id": "sess-shielded-1", "project": str(wt), "status": "running", "model": {"id": "gemini-4-neon"}}
        raise AssertionError(name)

    req_shield = {"project": "年轮", "prompt": "护盾测试", "worktree": True, "initial_message_id": "m-shield-1"}
    t1 = asyncio.create_task(pickup.handle_rpc(gated_call, "start", req_shield, {"年轮": repo}))
    await asyncio.sleep(0.01)
    t2 = asyncio.create_task(pickup.handle_rpc(gated_call, "start", req_shield, {"年轮": repo}))
    await asyncio.sleep(0.01)
    t2.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t2
    gate.set()
    res1 = await t1
    assert res1["thread_id"] == "sess-shielded-1" and shield_starts == 1

    # 5. Finding #4: fallback get_session returning worktree=False or mismatched id MUST quarantine!
    async def fb_worktree_false(name, args):
        if name == "list_agents":
            return {"agents": [{"id": "antigravity", "status": "ready", "models": [{"id": "gemini-4-neon", "efforts": ["high"]}]}]}
        if name == "start_session":
            return {"id": "sess-fb-false"}
        if name == "get_session":
            return {"id": "sess-fb-false", "project": str(wt), "worktree": False}
        raise AssertionError(name)

    with pytest.raises(pickup.desktop.LaunchQuarantineError) as fb_err:
        await pickup.handle_rpc(
            fb_worktree_false, "start", {"project": "年轮", "prompt": "补查降级", "worktree": True, "initial_message_id": "m-fb-1"}, {"年轮": repo}
        )
    assert fb_err.value.thread_id == "sess-fb-false"

    async def fb_wrong_id(name, args):
        if name == "list_agents":
            return {"agents": [{"id": "antigravity", "status": "ready", "models": [{"id": "gemini-4-neon", "efforts": ["high"]}]}]}
        if name == "start_session":
            return {"id": "sess-fb-id"}
        if name == "get_session":
            return {"id": "sess-OTHER", "project": str(wt), "worktree": True}
        raise AssertionError(name)

    with pytest.raises(pickup.desktop.LaunchQuarantineError) as fb_id_err:
        await pickup.handle_rpc(
            fb_wrong_id, "start", {"project": "年轮", "prompt": "补查错号", "worktree": True, "initial_message_id": "m-fb-2"}, {"年轮": repo}
        )
    assert fb_id_err.value.thread_id == "sess-fb-id"

    # 6. Finding #7: Even after >3 consecutive rpc_result failures AND a full bridge restart,
    # the durable spool persists the confirmed SID and redelivers it until ACKed!
    spool_root = tmp_path / "spool-root"
    spool_deliveries = []
    polled_once = False
    fail_budget = {"left": 4}  # fail all 3 inline attempts + 1 extra attempt

    async def ok_spool_call(name, args):
        if name == "list_agents":
            return {"agents": [{"id": "antigravity", "status": "ready", "models": [{"id": "gemini-4-neon", "efforts": ["high"]}]}]}
        if name == "list_sessions":
            return {"sessions": []}
        if name == "start_session":
            return {"id": "sess-spool-1", "project": str(wt), "status": "running", "model": {"id": "gemini-4-neon"}}
        raise AssertionError(name)

    async def flaky_spool_exchange(body, timeout=25.0):
        nonlocal polled_once
        op = body.get("op")
        if op == "rpc_poll":
            if not polled_once:
                polled_once = True
                return {"ok": True, "rpc": {"id": "rpc-spool-1", "action": "start",
                                            "payload": {"project": "年轮", "prompt": "断网保单", "worktree": True, "initial_message_id": "m-spool-1"}}}
            await asyncio.sleep(10)
            return {"ok": True, "rpc": None}
        if op == "rpc_result":
            spool_deliveries.append(dict(body))
            if fail_budget["left"] > 0:
                fail_budget["left"] -= 1
                raise RuntimeError("server unreachable")
            return {"ok": True}
        return {"ok": True, "available": False}

    args_s = SimpleNamespace(agy=None, account="blue", repo=repo, tests=["tests/test_demo.py"])
    s1 = asyncio.create_task(
        pickup._run_bridge_session(
            args_s, exchange=flaky_spool_exchange, call=ok_spool_call, root=spool_root,
            project_map={"年轮": repo}, delivery_repos={"年轮": repo},
            sync_interval_idle=10.0, sync_interval_live=10.0, delivery_interval=10.0,
        )
    )
    for _ in range(40):
        if len(spool_deliveries) >= 3:
            break
        await asyncio.sleep(0.05)
    s1.cancel()
    with pytest.raises(asyncio.CancelledError):
        await s1
    # All 3 inline attempts failed -> receipt MUST still be durably spooled on disk!
    assert "rpc-spool-1" in pickup._load_pending_rpc_results(spool_root)

    # Simulate fresh daemon restart: wipe in-memory idempotency and start session #2
    pickup.reset_start_idempotency()
    s2 = asyncio.create_task(
        pickup._run_bridge_session(
            args_s, exchange=flaky_spool_exchange, call=ok_spool_call, root=spool_root,
            project_map={"年轮": repo}, delivery_repos={"年轮": repo},
            sync_interval_idle=10.0, sync_interval_live=10.0, delivery_interval=10.0,
        )
    )
    for _ in range(40):
        if len(spool_deliveries) >= 4 and not pickup._load_pending_rpc_results(spool_root):
            break
        await asyncio.sleep(0.05)
    # 4th attempt failed, so force one more flush tick
    if pickup._load_pending_rpc_results(spool_root):
        await pickup._flush_pending_rpc_results(spool_root, flaky_spool_exchange)
    s2.cancel()
    with pytest.raises(asyncio.CancelledError):
        await s2
    assert len(spool_deliveries) == 5
    assert all(b["ok"] is True and b["result"]["thread_id"] == "sess-spool-1" for b in spool_deliveries)
    assert pickup._load_pending_rpc_results(spool_root) == {}

    # 7. P1-2: sync_loop crashes with MCP disconnect right as start_session returns (TaskGroup cancels rpc_loop
    # before rpc_loop resumes from handle_rpc) -> shielded _run_shared MUST still have spooled sess-tg-1 to disk!
    pickup.reset_start_idempotency()
    tg_root = tmp_path / "tg-cancel-root"
    start_returned = asyncio.Event()
    tg_polled = False
    list_sessions_calls = 0

    async def tg_mcp_call(name, args):
        nonlocal list_sessions_calls
        if name == "list_agents":
            return {"agents": [{"id": "antigravity", "status": "ready", "models": [{"id": "gemini-4-neon", "efforts": ["high"]}]}]}
        if name == "list_sessions":
            list_sessions_calls += 1
            if start_returned.is_set():
                raise RuntimeError("Connection closed")
            return {"sessions": []}
        if name == "start_session":
            start_returned.set()
            return {"id": "sess-tg-1", "project": str(wt), "status": "running", "model": {"id": "gemini-4-neon"}}
        raise AssertionError(name)

    async def tg_exchange(body, timeout=25.0):
        nonlocal tg_polled
        op = body.get("op")
        if op == "rpc_poll":
            if not tg_polled:
                tg_polled = True
                return {"ok": True, "rpc": {"id": "rpc-tg-1", "action": "start",
                                            "payload": {"project": "年轮", "prompt": "断连保单", "worktree": True, "initial_message_id": "m-tg-1"}}}
            await asyncio.sleep(10)
            return {"ok": True, "rpc": None}
        if op == "rpc_result":
            # Force disconnect before ACK if reached
            raise RuntimeError("Connection closed")
        return {"ok": True, "available": False}

    args_tg = SimpleNamespace(agy=None, account="blue", repo=repo, tests=["tests/test_demo.py"])
    with pytest.raises(ExceptionGroup):
        await pickup._run_bridge_session(
            args_tg, exchange=tg_exchange, call=tg_mcp_call, root=tg_root,
            project_map={"年轮": repo}, delivery_repos={"年轮": repo},
            sync_interval_idle=0.02, sync_interval_live=0.02, delivery_interval=10.0,
        )
    # Give shielded _run_shared a tick if still finishing
    await asyncio.sleep(0.05)
    spooled_tg = pickup._load_pending_rpc_results(tg_root)
    assert "rpc-tg-1" in spooled_tg and spooled_tg["rpc-tg-1"]["result"]["thread_id"] == "sess-tg-1"

    # 8. P0-1: Transient disk I/O error during spooling MUST NEVER turn a confirmed SID or LaunchQuarantineError
    # into an ordinary exception / clean reject!
    pickup.reset_start_idempotency()
    io_root = tmp_path / "io-err-root"
    orig_replace = pickup.os.replace
    fail_io = {"left": 1}

    def flaky_replace(src, dst):
        if fail_io["left"] > 0:
            fail_io["left"] -= 1
            raise OSError("transient disk glitch")
        return orig_replace(src, dst)

    pickup.os.replace = flaky_replace
    try:
        async def ok_io_call(name, args):
            if name == "list_agents":
                return {"agents": [{"id": "antigravity", "status": "ready", "models": [{"id": "gemini-4-neon", "efforts": ["high"]}]}]}
            if name == "start_session":
                return {"id": "sess-io-1", "project": str(wt), "status": "running", "model": {"id": "gemini-4-neon"}}
            raise AssertionError(name)

        res_io = await pickup.handle_rpc(
            ok_io_call, "start",
            {"project": "年轮", "prompt": "落盘闪断", "worktree": True, "initial_message_id": "m-io-1"},
            {"年轮": repo}, spool_root=io_root, rpc_id="rpc-io-1",
        )
        assert res_io["ok"] is True and res_io["thread_id"] == "sess-io-1"

        fail_io["left"] = 1
        with pytest.raises(pickup.desktop.LaunchQuarantineError) as q_io_err:
            await pickup.handle_rpc(
                same_repo_call, "start",
                {"project": "年轮", "prompt": "隔离落盘闪断", "worktree": True, "initial_message_id": "m-io-q1"},
                {"年轮": repo}, spool_root=io_root, rpc_id="rpc-io-q1",
            )
        assert q_io_err.value.thread_id == "sess-not-isolated"
    finally:
        pickup.os.replace = orig_replace

    # 9. P1-1: Per-RPC spool files mean writing receipt B NEVER reads or clobbers receipt A!
    sib_root = tmp_path / "sibling-spool-root"
    pickup._spool_rpc_result(sib_root, "rpc-A", {"op": "rpc_result", "id": "rpc-A", "action": "start", "ok": True, "result": {"thread_id": "sid-A"}})
    pickup._spool_rpc_result(sib_root, "rpc-B", {"op": "rpc_result", "id": "rpc-B", "action": "start", "ok": True, "result": {"thread_id": "sid-B"}})
    loaded_sib = pickup._load_pending_rpc_results(sib_root)
    assert set(loaded_sib.keys()) == {"rpc-A", "rpc-B"}
    assert loaded_sib["rpc-A"]["result"]["thread_id"] == "sid-A"
    assert loaded_sib["rpc-B"]["result"]["thread_id"] == "sid-B"
    pickup.reset_start_idempotency()


