"""Only the desktop MCP boundary is simulated. Use real git, pytest and the owner inbox."""
import json
import shlex
import sys
from pathlib import Path

import pytest

from hakoniwa import kettu_desktop, kettu_worker, workshop_delivery as flow, workshop_kettu, workshop_state
from test_workshop_kettu import KEY, delegated_setup
from test_kettu_worker import _commit_file, _git, _init_repo


@pytest.mark.asyncio(loop_scope="session")
async def test_workshop_kettu_end_to_end(pool, settings, clean, monkeypatch, tmp_path):
    t = await delegated_setup(pool, settings, monkeypatch)
    monkeypatch.setattr(t.st.settings, "trusted_local_key_ids", (KEY.key_id,))
    repo = tmp_path / "repo"
    worker_root = tmp_path / "worker"
    _init_repo(repo)
    base_sha = _commit_file(repo, ".gitignore", ".pytest_cache/\n__pycache__/\n*.pyc\n")
    _git(repo, "update-ref", "refs/remotes/github/main", base_sha)
    verify = (sys.executable, "-m", "pytest", "-q", "test_accept.py")

    started = await workshop_kettu.start(
        t.st,
        task=t.task,
        chat=t.chat,
        project="箱庭",
        title="箱庭",
        goal="修复空白再审查验收",
    )
    assert started["ok"] is True
    assert started["environment_id"] == workshop_kettu.ENV_ID
    assert started["delivery"] == "develop"
    root_id = started["root"]
    assert started["thread_id"] == root_id
    assert started["request"] == root_id
    watch_key = f"{workshop_kettu.ENV_ID}:{root_id}"

    mcp_calls: list[str] = []
    sessions: dict[str, dict] = {}
    session_order: list[str] = []
    reports: list[dict] = []
    dev_ready = False

    async def fake_call(name: str, args: dict):
        mcp_calls.append(name)
        if name == "list_agents":
            known_models = [
                {"id": m} for m in dict.fromkeys(kettu_desktop.PHASE_MODELS.values())
            ]
            return {
                "agents": [
                    {
                        "id": kettu_desktop.AGENT,
                        "status": "ready",
                        "models": known_models,
                    }
                ]
            }
        if name == "start_session":
            title = args["title"]
            phase = next(key for key, label in flow.LABELS.items() if title.startswith(f"工坊 · {label} · "))
            expected_model = flow.MODELS.get(phase, workshop_kettu.MODEL)
            assert args["model"] == kettu_desktop.PHASE_MODELS[phase] == expected_model
            assert args["agent"] == kettu_desktop.AGENT
            assert args["worktree"] is False
            ws_path = Path(args["project"]).resolve()
            assert (ws_path / ".git").exists()
            sid = f"kettu-sess-{len(session_order) + 1}-{phase}"
            sessions[sid] = {
                "id": sid,
                "phase": phase,
                "project": ws_path,
                "model": args["model"],
            }
            session_order.append(sid)
            return {
                "id": sid,
                "started_by_you": True,
                "archived": False,
                "agent": kettu_desktop.AGENT,
                "project": str(ws_path),
                "status": "running",
                "model": {"id": args["model"]},
            }
        if name == "get_session":
            sid = args["id"]
            sess = sessions[sid]
            base_payload = {
                "id": sid,
                "started_by_you": True,
                "archived": False,
                "agent": kettu_desktop.AGENT,
                "project": str(sess["project"]),
                "model": {"id": sess["model"]},
                "worktree_gone": False,
            }
            if sess["phase"] == "develop" and not dev_ready:
                return {**base_payload, "status": "awaiting_permission"}
            real_head = _git(sess["project"], "rev-parse", "HEAD")
            result = "ready" if sess["phase"] in {"develop", "fix"} else "pass"
            reply = json.dumps(
                {
                    "result": result,
                    "base": base_sha,
                    "head": real_head,
                    "evidence": f"{sess['phase']}已完成",
                },
                ensure_ascii=False,
            )
            return {
                **base_payload,
                "status": "ready",
                "last_reply": reply,
            }
        if name == "read_session_history":
            return {
                "turns": [
                    {
                        "text": (
                            "[tool: pytest -q tests/test_accept.py (pending)]\n"
                            "[tool: bash -c 'cat /etc/passwd' (pending)]\n"
                            "[tool: rm -rf /tmp/x && echo nope (pending)]"
                        )
                    }
                ]
            }
        raise AssertionError(f"unexpected MCP call: {name}")

    async def exchange(body: dict) -> dict:
        res = await workshop_kettu.exchange(t.st, KEY, body)
        if body.get("op") == "report":
            reports.append({"body": body, "res": res})
        return res

    async def verify_blue() -> bool:
        return True

    # 1) 认领 develop 并启动首个会话
    async def tick():
        return await kettu_worker.run_once(exchange=exchange, call=fake_call, root=worker_root,
            repo=repo, verify=verify, verify_blue=verify_blue)

    assert await tick()
    dev_ws = sessions[session_order[0]]["project"]
    assert await tick()
    assert reports[-1]["body"]["status"] == "waiting"
    assert "pytest -q tests/test_accept.py" in reports[-1]["body"]["detail"]["hint"]
    await t.tick()
    assert await tick()
    assert len(session_order) == 1
    overview, = await flow.overview(t.st)
    assert overview["waiting"] and overview["engine"] == "kettu"
    assert overview["session_title"] == f"工坊 · 开发 · {root_id[:8]}"
    assert "rm -rf" not in json.dumps(overview)
    assert (await workshop_kettu.exchange(t.st, KEY, {"op": "claim"}))["job"] is None
    _commit_file(
        dev_ws,
        "core.py",
        "def clean_text(val: str | None) -> str:\n    return val.strip() if val else ''\n",
    )
    dev_head = _commit_file(
        dev_ws,
        "test_accept.py",
        (
            "from core import clean_text\n\n\n"
            "def test_clean_text():\n"
            "    assert clean_text(None) == ''\n"
            "    assert clean_text('  ok  ') == 'ok'\n"
        ),
    )
    dev_ready = True
    # The server commits the stage but the transport loses the acknowledgement.
    async def lose_ack(body):
        ack = await exchange(body)
        assert ack["ok"] and body["status"] == "completed"
        raise ConnectionError("ack lost")

    async def recover_ack():
        with pytest.raises(ConnectionError, match="ack lost"):
            await kettu_worker.run_once(exchange=lose_ack, call=fake_call, root=worker_root,
                repo=repo, verify=verify, verify_blue=verify_blue)
        before = list(mcp_calls)
        original = reports[-1]["body"]
        assert not (await exchange({**original, "session": "other"}))["ok"]
        assert not (await exchange({**original, "detail": {}}))["ok"]
        assert await tick()
        assert reports[-1]["res"]["ok"] and reports[-1]["body"] == original
        assert mcp_calls == before
        assert not (worker_root / "active.json").exists()

    await recover_ack()
    for _ in range(8):
        if sessions[session_order[-1]]["phase"] == "accept":
            await recover_ack()
            assert not await tick()
            break
        if not await tick():
            break
    phases = [sessions[sid]["phase"] for sid in session_order]
    assert phases in (["develop", "review", "accept"], ["develop", "review", "second", "accept"])
    workspaces = [sessions[sid]["project"] for sid in session_order]
    assert len(workspaces) == len(set(workspaces))
    assert all(_git(ws_path, "rev-parse", "HEAD") == dev_head for ws_path in workspaces)
    assert set(mcp_calls) == {
        "list_agents",
        "start_session",
        "get_session",
        "read_session_history",
    }

    async with pool.acquire() as conn:
        watch = (await workshop_state._load_nijika_watches(conn))[watch_key]
        final_state = flow.state(watch)
    assert final_state["phase"] == "done", final_state.get("reason")
    assert final_state["base"] == base_sha
    assert final_state["head"] == dev_head

    accept_report = next(
        r for r in reversed(reports) if r["body"]["status"] == "completed"
    )
    assert accept_report["body"]["detail"]["meta"]["status"] == "completed"
    accept_activities = accept_report["body"]["detail"]["activities"]
    verify_act = next(
        a for a in accept_activities if a.get("command") == shlex.join(verify)
    )
    assert verify_act["status"] == "completed"
    assert verify_act["exit_code"] == 0

    await t.tick()
    await t.tick()
    assert t.launched == [] and t.sent == []
    async with pool.acquire() as c:
        rows = await c.fetch("SELECT * FROM nijika_inbox WHERE sender='t3_workshop'")
    assert [(r["origin_message_id"], r["origin_run_id"]) for r in rows] == [(t.mid, t.rid)]


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("with_screenshot", [False, True])
async def test_workshop_kettu_ui_accept_requires_verified_screenshot(
    pool, settings, clean, monkeypatch, tmp_path, with_screenshot: bool
):
    t = await delegated_setup(pool, settings, monkeypatch)
    monkeypatch.setattr(t.st.settings, "trusted_local_key_ids", (KEY.key_id,))
    repo = tmp_path / "repo-ui"
    worker_root = tmp_path / "worker-ui"
    _init_repo(repo)
    base_sha = _commit_file(repo, ".gitignore", ".pytest_cache/\n__pycache__/\n*.pyc\n")
    _git(repo, "update-ref", "refs/remotes/github/main", base_sha)
    verify = (sys.executable, "-m", "pytest", "-q", "test_ui_ok.py")

    started = await workshop_kettu.start(
        t.st, task=t.task, chat=t.chat, project="箱庭", title="页面验收", goal="调整页面样式"
    )
    root_id = started["root"]
    watch_key = f"{workshop_kettu.ENV_ID}:{root_id}"
    sessions: dict[str, dict] = {}

    async def fake_call(name: str, args: dict):
        if name == "list_agents":
            return {"agents": [{"id": kettu_desktop.AGENT, "status": "ready", "models": [{"id": m} for m in dict.fromkeys(kettu_desktop.PHASE_MODELS.values())]}]}
        if name == "start_session":
            title = args["title"]
            phase = next(k for k, lbl in flow.LABELS.items() if title.startswith(f"工坊 · {lbl} · "))
            sid = f"ui-sess-{len(sessions) + 1}-{phase}"
            ws_path = Path(args["project"]).resolve()
            sessions[sid] = {"phase": phase, "project": ws_path, "model": args["model"]}
            return {"id": sid, "started_by_you": True, "archived": False, "agent": kettu_desktop.AGENT, "project": str(ws_path), "status": "running", "model": {"id": args["model"]}}
        if name == "get_session":
            sess = sessions[args["id"]]
            real_head = _git(sess["project"], "rev-parse", "HEAD")
            result = "ready" if sess["phase"] in {"develop", "fix"} else "pass"
            reply = f"```json\n{json.dumps({'result': result, 'base': base_sha, 'head': real_head, 'evidence': '已核验'})}\n```"
            return {"id": args["id"], "started_by_you": True, "archived": False, "agent": kettu_desktop.AGENT, "project": str(sess["project"]), "model": {"id": sess["model"]}, "status": "ready", "last_reply": reply, "worktree_gone": False}
        if name == "read_session_history":
            tool_line = "[tool: Called browser_take_screenshot from kettu (completed)]\n" if with_screenshot else ""
            return {"turns": [{"number": 1, "agent": "antigravity", "text": f"The user:\naccept\n\nantigravity:\n{tool_line}done"}]}
        raise AssertionError(name)

    async def exchange(body: dict) -> dict:
        return await workshop_kettu.exchange(t.st, KEY, body)

    async def verify_blue() -> bool:
        return True

    async def tick():
        return await kettu_worker.run_once(exchange=exchange, call=fake_call, root=worker_root, repo=repo, verify=verify, verify_blue=verify_blue)

    assert await tick()
    dev_ws = next(iter(sessions.values()))["project"]
    (dev_ws / "hakoniwa/static/space").mkdir(parents=True, exist_ok=True)
    _commit_file(dev_ws, "hakoniwa/static/space/demo.css", ".demo { color: red; }\n")
    _commit_file(dev_ws, "test_ui_ok.py", "def test_ok():\n    assert True\n")

    for _ in range(10):
        if not await tick():
            break

    async with pool.acquire() as conn:
        watch = (await workshop_state._load_nijika_watches(conn))[watch_key]
        final_state = flow.state(watch)
    if with_screenshot:
        assert final_state["phase"] == "done", final_state.get("reason")
    else:
        assert final_state["phase"] == "blocked"
        assert "缺少本轮实操截图" in final_state.get("reason", "")
