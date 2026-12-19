"""Minimal real-DB regression tests for workshop_kettu handoff."""
import copy
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from hakoniwa import auth, http_core, quota_unified, t3_chat_bridge, t3_workspace, workshop_delivery as flow, workshop_kettu as kettu, workshop_state
from test_workshop_delivery import BASE, FIRST, FIXED, setup as owner_setup, turn, _attach_inbox_extra
from test_workshop_review import LOW_CSS_DIFF

pytestmark = pytest.mark.asyncio(loop_scope="session")
KEY = auth.Principal("key", "local", frozenset({"kettu_studio"}), key_id=1)


async def delegated_setup(pool, settings, monkeypatch, project="箱庭"):
    t = await owner_setup(pool, settings, monkeypatch)
    async with pool.acquire() as conn:
        await _attach_inbox_extra(conn, t.task, {
            "chat_scope": {"area": "workshop", "object": ""},
            "focus_context": {"domain": "workshop_delegate", "project": project},
        })
    return t


def kettu_turn(tid, request, run, result, head, *, tests=True, path="core.py", model="gemini-4-hydrogen"):
    detail = turn(tid, request, run, result, head, tests=tests, path=path, model=model)
    detail["meta"]["environment_id"] = kettu.ENV_ID
    return detail


async def test_kettu_auth_requires_trusted_non_viewer_key(pool, settings, clean, monkeypatch):
    t = await delegated_setup(pool, settings, monkeypatch)
    monkeypatch.setattr(t.st.settings, "trusted_local_key_ids", (1, 2), raising=False)
    bad = [
        auth.Principal("key", "local", frozenset({"write", "sealed"}), key_id=1),
        None,
        t.who,
        auth.Principal("viewer", "local", frozenset({"write", "sealed"}), key_id=1),
        auth.Principal("key", "local", frozenset({"write", "sealed", "viewer"}), key_id=1),
        auth.Principal("key", "local", frozenset({"write"}), key_id=1),
        auth.Principal("key", "local", frozenset({"write", "sealed"}), key_id=99),
    ]
    for principal in bad:
        with pytest.raises(PermissionError):
            await kettu.exchange(t.st, principal, {"op": "claim"})
    assert await kettu.exchange(t.st, KEY, {"op": "claim"}) == {"ok": True, "job": None}


async def test_kettu_dedup_and_t3_mutex(pool, settings, clean, monkeypatch):
    t = await delegated_setup(pool, settings, monkeypatch)
    monkeypatch.setattr(t.st.settings, "trusted_local_key_ids", (1,), raising=False)
    bad_proj = await kettu.start(t.st, task=t.task, chat=t.chat, project="随手对话", title="t", goal="g")
    assert not bad_proj["ok"]

    opened = await kettu.start(t.st, task=t.task, chat=t.chat, project="箱庭", title="修空值", goal="修复空白")
    assert opened["ok"] and opened["status"] == "queued"
    dup = await kettu.start(t.st, task=t.task, chat=t.chat, project="箱庭", title="修空值", goal="修复空白")
    assert not dup["ok"] and dup["deduplicated"]
    monkeypatch.setattr(settings, "workshop_kettu_enabled", True)
    t3_res = await t.start()
    assert t3_res.get("environment_id") == kettu.ENV_ID and t3_res.get("deduplicated") is True and len(t.launched) == 0


async def test_kettu_start_requires_qualified_and_delegate_project(pool, settings, clean, monkeypatch):
    # When coming from a workshop delegate form, project MUST match the bound delegate_project.
    # When coming from owner main chat (context is None), any supported project is allowed if owner is qualified.
    for context in (None, "年轮", "箱庭"):
        t = await delegated_setup(pool, settings, monkeypatch, context) if context else await owner_setup(pool, settings, monkeypatch)
        for task, chat in ((t.task+1234, t.chat), (t.task, t.chat+1234), (t.task, t.chat)):
            res = await kettu.start(t.st, task=task, chat=chat, project="箱庭", title="t", goal="g")
            expected = (context in (None, "箱庭")) and task == t.task and chat == t.chat
            assert res["ok"] is expected
    async with pool.acquire() as conn:
        assert len(await workshop_state._load_nijika_watches(conn)) == 2


async def test_kettu_bridge_sync_and_rpc_relay(pool, settings, clean, monkeypatch):
    import asyncio
    kettu.reset_bridge_state()
    t = await owner_setup(pool, settings, monkeypatch)
    monkeypatch.setattr(settings, "workshop_kettu_enabled", True)
    assert not kettu.is_online()

    synced = await kettu.exchange(t.st, KEY, {
        "op": "sync",
        "sampled_at": "2026-12-14T09:10:00Z",
        "agents": [{"id": "antigravity", "name": "Google Antigravity", "status": "ready", "models": [{"id": "gemini-4-neon", "name": "Gemini 4 Neon", "efforts": ["high"]}]}],
        "projects": [{"id": "kettu:箱庭", "title": "箱庭", "project": "箱庭", "workspace": "/path/to/user/Developer/hakoniwa"}],
        "threads": [{"thread_id": "ks-1", "title": "重做工坊", "project": "箱庭", "agent": "antigravity", "model": "gemini-4-neon", "status": "running", "updated_at": "2026-12-14T09:10:00Z"}],
    })
    assert synced["ok"] and synced["synced"] == 1
    assert kettu.is_online() and kettu.has_thread("ks-1")

    async def studio_responder():
        polled = await kettu.exchange(t.st, KEY, {"op": "rpc_poll", "wait": 5})
        assert polled["ok"] and polled["rpc"]["action"] == "start"
        req_id = polled["rpc"]["id"]
        await kettu.exchange(t.st, KEY, {
            "op": "rpc_result",
            "id": req_id,
            "ok": True,
            "result": {"ok": True, "thread_id": "ks-new", "environment_id": kettu.ENV_ID, "project": "年轮",
                       "agent": "antigravity", "model": "gemini-4-neon", "status": "running"},
        })

    responder_task = asyncio.create_task(studio_responder())
    await asyncio.sleep(0.02)
    started = await t3_workspace.nijika_t3_op(t.st, t.who, op="start", project="年轮", environment="wsl", prompt="检查年轮同步")
    await responder_task
    assert started["ok"] and started["environment_id"] == kettu.ENV_ID and started["thread_id"] == "ks-new"
    _, action, params, result = http_core.audit.await_args.args
    assert action == "nijika_t3_start" and result["shadow"].startswith("enc:")
    await pool.execute("INSERT INTO audit_log(actor, action, params, result, ok) VALUES('system',$1,$2,$3,true)",
                       action, params, result)
    direct, = await flow.commissions(t.st, kettu.get_snapshot(), kettu.ENV_ID)
    obs = direct["observation"]
    assert obs["launch_model"] == "gemini-4-neon" and obs["shadow"]["work"] is None
    assert "actual_model" not in obs and "owner_review" not in obs
    report = await t3_workspace.nijika_t3_op(t.st, t.who, op="routing")
    assert report["direct_launches"] == 1 and not report["deliveries"]
    kettu.reset_bridge_state()


async def test_kettu_claim_once_session_validation_and_timeout(pool, settings, clean, monkeypatch):
    t = await delegated_setup(pool, settings, monkeypatch)
    monkeypatch.setattr(t.st.settings, "trusted_local_key_ids", (1, 2), raising=False)
    opened = await kettu.start(t.st, task=t.task, chat=t.chat, project="箱庭", title="修空值", goal="修复空白")
    root = opened["root"]

    claimed = await kettu.exchange(t.st, KEY, {"op": "claim"})
    job = claimed["job"]
    assert job["root"] == root and job["phase"] == "develop" and job["model"] == "gemini-4-hydrogen"
    assert (await kettu.exchange(t.st, KEY, {"op": "claim"})) == {"ok": True, "job": None}

    other_key = auth.Principal("key", "local", frozenset({"kettu_studio"}), key_id=2)
    assert not (await kettu.exchange(t.st, other_key, {
        "op": "report", "root": root, "request": job["request"], "session": "s1", "status": "running",
    }))["ok"]
    assert not (await kettu.exchange(t.st, KEY, {
        "op": "report", "root": root, "request": "wrong-req", "session": "s1", "status": "running",
    }))["ok"]
    assert not (await kettu.exchange(t.st, KEY, {
        "op": "report", "root": root, "request": job["request"], "session": root, "status": "running",
    }))["ok"]

    wait = await kettu.exchange(t.st, KEY, {
        "op": "report", "root": root, "request": job["request"], "session": "s1",
        "status": "waiting", "detail": {"secret": "token=abc"},
    })
    assert wait["ok"]
    async with pool.acquire() as conn:
        w = (await workshop_state._load_nijika_watches(conn))[f"{kettu.ENV_ID}:{root}"]
        d = flow.state(w)
        assert d["waiting"] and d["reason"] == kettu.WAIT_REASON and "token=abc" not in json.dumps(w, ensure_ascii=False)

    assert not (await kettu.exchange(t.st, KEY, {
        "op": "report", "root": root, "request": job["request"], "session": "s2", "status": "running",
    }))["ok"]
    wrong_model = kettu_turn("s1", job["request"], job["request"], "ready", FIRST, model="gemini-4-carbon")
    assert not (await kettu.exchange(t.st, KEY, {
        "op": "report", "root": root, "request": job["request"], "session": "s1",
        "status": "completed", "detail": wrong_model,
    }))["ok"]

    wrong_run = kettu_turn("s1", job["request"], "r1", "ready", FIRST)
    assert not (await kettu.exchange(t.st, KEY, {
        "op": "report", "root": root, "request": job["request"], "session": "s1",
        "status": "completed", "detail": wrong_run,
    }))["ok"]

    missing_msg = copy.deepcopy(kettu_turn("s1", job["request"], job["request"], "ready", FIRST))
    missing_msg["meta"].pop("latest_user_message_id", None)
    assert not (await kettu.exchange(t.st, KEY, {
        "op": "report", "root": root, "request": job["request"], "session": "s1",
        "status": "completed", "detail": missing_msg,
    }))["ok"]

    wrong_msg = copy.deepcopy(kettu_turn("s1", job["request"], job["request"], "ready", FIRST))
    wrong_msg["meta"]["latest_user_message_id"] = "other-req"
    assert not (await kettu.exchange(t.st, KEY, {
        "op": "report", "root": root, "request": job["request"], "session": "s1",
        "status": "completed", "detail": wrong_msg,
    }))["ok"]

    forged = copy.deepcopy(kettu_turn("s1", job["request"], job["request"], "ready", FIRST))
    forged["activities"][-1]["detail"] = "9" * 40
    spoof = await kettu.exchange(t.st, KEY, {
        "op": "report", "root": root, "request": job["request"], "session": "s1",
        "status": "completed", "detail": forged,
    })
    assert spoof["ok"] and spoof["phase"] == "blocked"

    t2 = await delegated_setup(pool, settings, monkeypatch)
    monkeypatch.setattr(t2.st.settings, "trusted_local_key_ids", (1,), raising=False)
    op2 = await kettu.start(t2.st, task=t2.task, chat=t2.chat, project="箱庭", title="超时单", goal="修复空白")
    async with pool.acquire() as conn:
        watches = await workshop_state._load_nijika_watches(conn)
        k2 = f"{kettu.ENV_ID}:{op2['root']}"
        watches[k2]["review_policy"]["delivery"]["started"] = (
            datetime.now(timezone.utc) - timedelta(hours=2)
        ).isoformat()
        await workshop_state._save_nijika_watches(conn, watches)
    assert await kettu.exchange(t2.st, KEY, {"op": "claim"}) == {"ok": True, "job": None}


async def test_kettu_full_flow_and_patrol_notify(pool, settings, clean, monkeypatch):
    t = await delegated_setup(pool, settings, monkeypatch)
    monkeypatch.setattr(t.st.settings, "trusted_local_key_ids", (1,), raising=False)
    monkeypatch.setattr(settings, "workshop_kettu_enabled", True)
    now = datetime.now(timezone.utc)
    snapshot = dict(online=True, sampled_at=now.isoformat(), threads=[], agents=[
        dict(id="grok", status="ready", models=[{"id": "grok-4.7"}])])
    monkeypatch.setattr(kettu, "get_snapshot", lambda: snapshot)
    reading = dict(provider="grok", account="sample", account_fp="222222222222",
                   window="weekly", remaining=83, unit="%", observed_at=now.isoformat())
    await pool.execute("""INSERT INTO quota_runs(source,collected_at,ok,snapshot)
                          VALUES('hg',$1,true,$2) ON CONFLICT(source) DO UPDATE
                          SET collected_at=$1,ok=true,snapshot=$2""", now, {"items": [reading]})
    opened = await t.start()
    root = opened["thread_id"]
    queued, = await flow.commissions(t.st, snapshot, kettu.ENV_ID)
    shadow = queued["observation"]["shadow"]
    assert shadow["suggestions"]["开发"]["model"] == "grok-4.7"
    assert shadow["suggestions"]["开发"]["remaining"] == 83
    assert queued["observation"]["actual_model"] is None
    assert "222222222222" not in json.dumps(shadow) and '"sample"' not in json.dumps(shadow)
    snapshot["online"] = False
    assert (await t.start())["deduplicated"] and not t.launched

    j_dev = (await kettu.exchange(t.st, KEY, {"op": "claim"}))["job"]
    assert j_dev["phase"] == "develop" and j_dev["model"] == "gemini-4-hydrogen"
    r_dev = await kettu.exchange(t.st, KEY, {
        "op": "report", "root": root, "request": j_dev["request"], "session": "k-dev",
        "status": "completed", "detail": kettu_turn("k-dev", j_dev["request"], j_dev["request"], "ready", FIRST),
    })
    assert r_dev["ok"] and r_dev["phase"] == "review" and r_dev["request"] != j_dev["request"]

    j_rev = (await kettu.exchange(t.st, KEY, {"op": "claim"}))["job"]
    assert j_rev["phase"] == "review" and j_rev["model"] == "gemini-4-carbon" and j_rev["head"] == FIRST
    assert not (await kettu.exchange(t.st, KEY, {
        "op": "report", "root": root, "request": j_rev["request"], "session": "k-dev", "status": "running",
    }))["ok"]
    stale_rev_run = kettu_turn("k-rev", j_rev["request"], j_dev["request"], "pass", FIRST, model="gemini-4-carbon")
    assert not (await kettu.exchange(t.st, KEY, {
        "op": "report", "root": root, "request": j_rev["request"], "session": "k-rev",
        "status": "completed", "detail": stale_rev_run,
    }))["ok"]
    stale_rev_msg = copy.deepcopy(kettu_turn("k-rev", j_rev["request"], j_rev["request"], "pass", FIRST, model="gemini-4-carbon"))
    stale_rev_msg["meta"]["latest_user_message_id"] = j_dev["request"]
    assert not (await kettu.exchange(t.st, KEY, {
        "op": "report", "root": root, "request": j_rev["request"], "session": "k-rev",
        "status": "completed", "detail": stale_rev_msg,
    }))["ok"]
    r_rev = await kettu.exchange(t.st, KEY, {
        "op": "report", "root": root, "request": j_rev["request"], "session": "k-rev", "status": "completed",
        "detail": kettu_turn("k-rev", j_rev["request"], j_rev["request"], "blocked", FIRST, model="gemini-4-carbon"),
    })
    assert r_rev["ok"] and r_rev["phase"] == "fix"

    j_fix = (await kettu.exchange(t.st, KEY, {"op": "claim"}))["job"]
    assert j_fix["phase"] == "fix" and j_fix["model"] == "gemini-4-hydrogen" and j_fix["head"] == FIRST
    r_fix = await kettu.exchange(t.st, KEY, {
        "op": "report", "root": root, "request": j_fix["request"], "session": "k-fix",
        "status": "completed", "detail": kettu_turn("k-fix", j_fix["request"], j_fix["request"], "ready", FIXED),
    })
    assert r_fix["ok"] and r_fix["phase"] == "recheck" and r_fix["head"] == FIXED

    j_rec = (await kettu.exchange(t.st, KEY, {"op": "claim"}))["job"]
    assert j_rec["phase"] == "recheck" and j_rec["model"] == "gemini-4-carbon" and j_rec["head"] == FIXED
    r_rec = await kettu.exchange(t.st, KEY, {
        "op": "report", "root": root, "request": j_rec["request"], "session": "k-rec", "status": "completed",
        "detail": kettu_turn("k-rec", j_rec["request"], j_rec["request"], "pass", FIXED, model="gemini-4-carbon"),
    })
    assert r_rec["ok"] and r_rec["phase"] == "accept"

    j_acc = (await kettu.exchange(t.st, KEY, {"op": "claim"}))["job"]
    assert j_acc["phase"] == "accept" and j_acc["model"] == "gemini-4-neon" and j_acc["head"] == FIXED
    r_acc = await kettu.exchange(t.st, KEY, {
        "op": "report", "root": root, "request": j_acc["request"], "session": "k-acc", "status": "completed",
        "detail": kettu_turn("k-acc", j_acc["request"], j_acc["request"], "pass", FIXED, tests=True, model="gemini-4-neon"),
    })
    assert r_acc["ok"] and r_acc["phase"] == "done" and r_acc["head"] == FIXED
    assert await kettu.exchange(t.st, KEY, {"op": "claim"}) == {"ok": True, "job": None}
    completed, = await flow.commissions(t.st, snapshot, kettu.ENV_ID)
    observed = completed["observation"]
    assert observed["shadow"] == shadow and observed["model_agrees"] is False
    assert observed["actual_model"] == j_dev["model"] and observed["fixes"] == 1
    assert [s["model"] for s in observed["steps"]] == [
        job["model"] for job in (j_dev, j_rev, j_fix, j_rec, j_acc)]
    assert "owner_review" not in json.dumps(observed)
    await pool.execute("""INSERT INTO ai_resource_reviews(session_id,agent,model,work,accepted,updated_by)
                          VALUES ('k-dev','antigravity',$1,'开发',false,'owner'),
                                 ('k-fix','antigravity','wrong','开发',true,'owner')""", j_dev["model"])
    rated, = await flow.commissions(t.st, snapshot, kettu.ENV_ID)
    steps = rated["observation"]["steps"]
    assert steps[0]["owner_review"]["accepted"] is False and "owner_review" not in steps[2]
    report = await t3_workspace.nijika_t3_op(t.st, t.who, op="routing")
    assert report["passed"] == report["deliveries"] == 1 and not report["low_risk_reviews"]
    sample, = report["samples"]
    comp, = sample["comparisons"]
    assert comp["match"] == "different_agent" and comp["owner_review"]["accepted"] is False
    assert comp["suggested"]["source"] == "hg" and comp["suggested"]["observed_at"]
    assert sample["fixes"] == 1 and report["spare"] == [dict(agent="grok", work="开发", available=1, used=0)]
    assert "k-dev" not in json.dumps(report) and root not in json.dumps(report)

    wake = AsyncMock()
    await flow.patrol(t.st, launch=AsyncMock(), send=AsyncMock(), read=AsyncMock(),
                      reconcile=AsyncMock(), wake=wake)
    wake.assert_awaited_once()
    await workshop_state.unregister_nijika_watch(t.st, env_id=kettu.ENV_ID, thread_id=root)
    assert await t3_workspace.nijika_t3_op(t.st, t.who, op="routing") == report
    await pool.execute("UPDATE nijika_inbox SET bridge_status='cancelled' WHERE id=$1", t.task)
    assert not (await t3_workspace.nijika_t3_op(t.st, t.who, op="routing"))["samples"]


@pytest.mark.parametrize("truncated", [False, True])
async def test_review_shadow_requires_real_low_risk_diff(pool, settings, clean, monkeypatch, truncated):
    t = await delegated_setup(pool, settings, monkeypatch)
    monkeypatch.setattr(settings, "workshop_kettu_enabled", True)
    opened = await t.start()
    dev = (await kettu.exchange(t.st, KEY, {"op": "claim"}))["job"]
    detail = kettu_turn("dev", dev["request"], dev["request"], "ready", FIRST)
    detail["git"] = dict(files_changed=["hakoniwa/static/space/space.css"], diff_excerpt=LOW_CSS_DIFF,
                         diff_truncated=truncated)
    result = await kettu.exchange(t.st, KEY, dict(op="report", status="completed", session="dev",
        root=opened["root"], request=dev["request"], detail=detail))
    assert result["phase"] == "review"
    observe = AsyncMock(wraps=quota_unified.shadow_advice)
    assert (await kettu.exchange(t.st, KEY, {"op": "peek"}, observe=observe))["available"]
    observe.assert_not_awaited()
    review = (await kettu.exchange(t.st, KEY, {"op": "claim"}, observe=observe))["job"]
    assert review["model"] == "gemini-4-carbon" and "review_shadow" not in review
    assert not (await kettu.exchange(t.st, KEY, {"op": "claim"}, observe=observe))["job"]
    report = await t3_workspace.nijika_t3_op(t.st, t.who, op="routing")
    assert report["low_risk_review_claims"] == observe.await_count == int(not truncated)
    assert report["passed"] == report["low_risk_reviews"] == 0
    if not truncated:
        observe.assert_awaited_once_with(t.st, work="复核")
        assert report["samples"][0]["comparisons"][1]["actual_model"] is None
        detail = kettu_turn("rev", review["request"], review["request"], "pass", FIRST, model=review["model"])
        await kettu.exchange(t.st, KEY, dict(op="report", status="completed", session="rev",
            root=opened["root"], request=review["request"], detail=detail))
        after = await t3_workspace.nijika_t3_op(t.st, t.who, op="routing")
        assert after["low_risk_reviews"] == 1 and after["passed"] == 0
        assert after["samples"][0]["comparisons"][1]["actual_model"] == "gemini-4-carbon"


@pytest.mark.parametrize("failure,status", [(TimeoutError(), "timeout"), (ValueError("private"), "unavailable")])
async def test_shadow_failure_does_not_change_or_repeat_dispatch(pool, settings, clean, monkeypatch, failure, status):
    t = await delegated_setup(pool, settings, monkeypatch)
    monkeypatch.setattr(settings, "workshop_kettu_enabled", True)
    monkeypatch.setattr(quota_unified, "build_unified_quota_view", AsyncMock(side_effect=failure))
    assert (await t.start())["ok"]
    item, = await flow.commissions(t.st, {"online": True}, kettu.ENV_ID)
    assert item["observation"]["shadow"]["status"] == status
    assert "private" not in json.dumps(item["observation"])
    job = (await kettu.exchange(t.st, KEY, {"op": "claim"}))["job"]
    assert job["model"] == "gemini-4-hydrogen" and "shadow" not in job
    assert not (await kettu.exchange(t.st, KEY, {"op": "claim"}))["job"]


async def test_api_exchange_gate_and_status(pool, settings, clean, monkeypatch):
    t = await delegated_setup(pool, settings, monkeypatch)
    monkeypatch.setattr(t.st.settings, "trusted_local_key_ids", (1,), raising=False)
    monkeypatch.setattr(http_core, "state", t.st)
    body_mock = AsyncMock(return_value={"op": "claim"})
    ex_mock = AsyncMock(side_effect=[{"ok": True, "kind": "idle"}, {"ok": False, "error": "busy"}])
    monkeypatch.setattr(http_core, "_body", body_mock)
    monkeypatch.setattr(kettu, "exchange", ex_mock)

    def _unpack(resp):
        return resp.status_code, json.loads(resp.body)

    req = object()
    status, payload = _unpack(await kettu.api_exchange(req, KEY, observe=quota_unified.shadow_advice))
    assert status == 404
    assert payload["ok"] is False
    assert body_mock.await_count == 0
    assert ex_mock.await_count == 0

    monkeypatch.setattr(t.st.settings, "workshop_kettu_enabled", True, raising=False)

    status, payload = _unpack(await kettu.api_exchange(req, t.who, observe=quota_unified.shadow_advice))
    assert status == 403
    assert payload["ok"] is False
    assert body_mock.await_count == 0
    assert ex_mock.await_count == 0

    status, payload = _unpack(await kettu.api_exchange(req, KEY, observe=quota_unified.shadow_advice))
    assert status == 200
    assert payload == {"ok": True, "kind": "idle"}

    status, payload = _unpack(await kettu.api_exchange(req, KEY, observe=quota_unified.shadow_advice))
    assert status == 409
    assert payload == {"ok": False, "error": "busy"}

    assert body_mock.await_count == 2
    ex_mock.assert_awaited_with(t.st, KEY, {"op": "claim"}, observe=quota_unified.shadow_advice)


async def test_explicit_kettu_targets_never_fall_back_to_t3(pool, settings, clean, monkeypatch):
    t = await delegated_setup(pool, settings, monkeypatch)
    async def call(**args):
        return await t3_workspace.nijika_t3_op(t.st, t.who, op="deliver", environment=kettu.ENV_ID, prompt="修空值", **args)
    assert not (await call())["ok"]
    monkeypatch.setattr(settings, "workshop_kettu_enabled", True)
    for kwargs in ({"worktree": False}, {"thread_id": "unrelated"}, {"model": "other"}, {"provider": "midori"}, {"project": "随手对话"}):
        assert not (await call(**kwargs))["ok"]
    # Delegate form bound to 箱庭 still rejects mismatched project 年轮
    assert not (await call(project="年轮"))["ok"]
    opened = await call(project="hakoniwa")
    assert opened["ok"] and opened["status"] == "queued" and not t.launched
    assert (await flow.overview(t.st))[0]["engine"] == "kettu"
    assert not (await call())["ok"] and not t.launched


async def test_studio_owner_default_without_t3(pool, settings, clean, monkeypatch):
    t = await delegated_setup(pool, settings, monkeypatch)
    monkeypatch.setattr(settings, "workshop_kettu_enabled", True)
    assert not (await t.start(environment="macbook"))["ok"]
    assert not (await kettu.exchange(t.st, KEY, {"op": "peek"}))["available"]
    opened = await t.start()
    assert opened["environment_id"] == "kettu-studio" and not t.launched
    assert (await kettu.exchange(t.st, KEY, {"op": "peek"}))["available"]
    assert (await kettu.exchange(t.st, KEY, {"op": "claim"}))["job"]["root"] == opened["root"]
    assert not (await kettu.exchange(t.st, KEY, {"op": "peek"}))["available"]


async def test_studio_key_is_exclusive(pool, clean):
    async with pool.acquire() as conn:
        await auth.create_key(conn, "kettu-studio", ["kettu_studio"])
        assert not KEY.can_any("read", "write", "sealed", "nijika")
        with pytest.raises(Exception, match="api_keys_scopes_check"):
            await auth.create_key(conn, "unrelated", ["kettu_studio"])
        with pytest.raises(Exception, match="api_keys_scopes_check"):
            await auth.create_key(conn, "kettu-studio", ["kettu_studio", "write"])


async def test_commissions_include_queue_and_direct_receipts(pool, settings, clean, monkeypatch):
    t = await delegated_setup(pool, settings, monkeypatch)
    opened = await kettu.start(t.st, task=t.task, chat=t.chat, project="箱庭",
                               title="工坊联测", goal="核对委托")
    assert opened["ok"]
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO audit_log(actor, action, params, result, ok) VALUES ($1,$2,$3,$4,true)",
            "system", "nijika_t3_start", {"env": kettu.ENV_ID, "project": "箱庭"}, {"thread_id": "direct-test"})
    snapshot = {"online": True, "threads": [
        {"thread_id": "direct-test", "status": "completed", "latest_message": "已回交"},
        {"thread_id": "unrelated", "status": "running"}]}
    rows = {r["thread_id"]: r for r in await flow.commissions(t.st, snapshot, kettu.ENV_ID)}
    assert rows[opened["root"]]["group"] == "queue"
    assert rows[opened["root"]]["goal"] == "核对委托"
    assert rows["direct-test"]["result"] == "已回交"
    assert "unrelated" not in rows


@pytest.mark.parametrize(
    ("hint", "expected_substr"),
    [
        ("verify_failed", "验收测试未通过"),
        ("revision_mismatch", "提交号与实际工作区不一致"),
        ("verify_config_missing", "缺少可执行的本地验收配置"),
        ("secret=token123", "Kettu 未交回可核验的结果"),
    ],
)
async def test_kettu_failed_report_maps_allowlisted_hints_without_leaking(
    pool, settings, clean, monkeypatch, hint, expected_substr
):
    t = await delegated_setup(pool, settings, monkeypatch)
    monkeypatch.setattr(t.st.settings, "trusted_local_key_ids", (1,), raising=False)
    opened = await kettu.start(t.st, task=t.task, chat=t.chat, project="箱庭", title="失败码测试", goal="核对失败原因")
    root = opened["root"]
    job = (await kettu.exchange(t.st, KEY, {"op": "claim"}))["job"]
    res = await kettu.exchange(t.st, KEY, {
        "op": "report", "root": root, "request": job["request"], "session": "s-fail",
        "status": "failed", "detail": {"hint": hint, "secret": "token123"},
    })
    assert res["ok"] and res["phase"] == "blocked"
    async with pool.acquire() as conn:
        w = (await workshop_state._load_nijika_watches(conn))[f"{kettu.ENV_ID}:{root}"]
    d = flow.state(w)
    assert expected_substr in d["reason"]
    assert "token123" not in json.dumps(w, ensure_ascii=False)


async def test_kettu_direct_start_registers_watch_and_patrol_wakes_on_closed_and_waiting(
    pool, settings, clean, monkeypatch
):
    import asyncio
    kettu.reset_bridge_state()
    t = await owner_setup(pool, settings, monkeypatch)
    monkeypatch.setattr(settings, "workshop_kettu_enabled", True)
    # Seed initial online snapshot
    await kettu.exchange(t.st, KEY, {
        "op": "sync",
        "sampled_at": "2026-12-15T00:00:00Z",
        "agents": [{"id": "antigravity", "name": "Antigravity", "status": "ready", "models": []}],
        "projects": [{"id": "kettu:箱庭", "title": "箱庭", "project": "箱庭", "workspace": "/tmp/h"}],
        "threads": [],
    })

    async def responder():
        polled = await kettu.exchange(t.st, KEY, {"op": "rpc_poll", "wait": 5})
        assert polled["ok"] and polled["rpc"]["action"] == "start"
        await kettu.exchange(t.st, KEY, {
            "op": "rpc_result",
            "id": polled["rpc"]["id"],
            "ok": True,
            "result": {"ok": True, "thread_id": "ks-m1", "environment_id": kettu.ENV_ID,
                       "project": "箱庭", "agent": "antigravity", "model": "gemini-4-neon", "status": "running"},
        })

    task = asyncio.create_task(responder())
    await asyncio.sleep(0.02)
    started = await t3_workspace.nijika_t3_op(
        t.st, t.who, op="start", project="箱庭", environment="kettu-studio",
        title="看图 App M1", prompt="完成看图 App M1", worktree=False,
    )
    await task
    assert started["ok"] and started["thread_id"] == "ks-m1" and started["watch_registered"] is True

    async with pool.acquire() as conn:
        watches = await workshop_state._load_nijika_watches(conn)
    assert f"{kettu.ENV_ID}:ks-m1" in watches
    assert not flow.state(watches[f"{kettu.ENV_ID}:ks-m1"])

    # Also register an op='deliver' watch to ensure patrol_direct_watches never touches it
    opened = await kettu.start(t.st, task=t.task, chat=t.chat, project="箱庭", title="自动单", goal="自动交付")
    assert opened["ok"]

    # 1) Session transitions to waiting -> patrol wakes once with pending request & keeps watch alive
    t_wait = (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat()
    detail_calls: list[str] = []
    detail_payload: dict[str, dict] = {
        "ks-m1": {
            "ok": True,
            "meta": {"thread_id": "ks-m1", "project": "箱庭", "title": "看图 App M1", "status": "waiting",
                     "settled": False, "archived": False, "latest_run_id": "turn-1", "updated_at": t_wait},
            "messages": [{"role": "assistant", "text": "等待确认权限"}],
            "pending_requests": [{"request_id": "req-perm-1", "kind": "approval", "title": "等待桌面确认", "prompt": "命令：xcodebuild", "options": [], "native_only": True}],
            "git": {},
        }
    }

    async def fake_read_detail(tid, *, include_diff=True, max_messages=60):
        detail_calls.append(tid)
        return copy.deepcopy(detail_payload[tid])

    monkeypatch.setattr(kettu, "read_detail", fake_read_detail)
    await kettu.exchange(t.st, KEY, {
        "op": "sync",
        "sampled_at": t_wait,
        "threads": [
            {"thread_id": "ks-m1", "title": "看图 App M1", "project": "箱庭", "status": "waiting",
             "settled": False, "archived": False, "updated_at": t_wait},
            {"thread_id": opened["root"], "title": "自动单", "project": "箱庭", "status": "idle",
             "settled": True, "archived": False, "updated_at": t_wait},
        ],
    })
    assert await kettu.patrol_direct_watches(t.st, wake=t3_chat_bridge.wake_nijika_for_t3_watch) == 1
    assert detail_calls == ["ks-m1"]
    # Second patrol while still waiting at same updated_at does not even call read_detail or wake again
    assert await kettu.patrol_direct_watches(t.st, wake=t3_chat_bridge.wake_nijika_for_t3_watch) == 0
    assert detail_calls == ["ks-m1"]

    # 2) Session finishes as Kettu `closed` -> normalized to status="idle", settled=True -> wakes once as completed
    t_done = datetime.now(timezone.utc).isoformat()
    detail_payload["ks-m1"] = {
        "ok": True,
        "meta": {"thread_id": "ks-m1", "project": "箱庭", "title": "看图 App M1", "status": "idle",
                 "settled": True, "archived": False, "latest_run_id": "turn-1", "updated_at": t_done},
        "messages": [{"role": "assistant", "text": "M1 已完成，提交 dbdad086，5 passed"}],
        "pending_requests": [],
        "git": {"branch": "feat/gallery-m1", "files_changed": ["clients/gallery-mac/project.yml"], "diff_excerpt": "+name: GalleryMac", "diff_truncated": False},
    }
    await kettu.exchange(t.st, KEY, {
        "op": "sync",
        "sampled_at": t_done,
        "threads": [
            {"thread_id": "ks-m1", "title": "看图 App M1", "project": "箱庭", "status": "idle",
             "settled": True, "archived": False, "updated_at": t_done},
        ],
    })
    assert await kettu.patrol_direct_watches(t.st, wake=t3_chat_bridge.wake_nijika_for_t3_watch) == 1
    # Third patrol is strictly idempotent
    assert await kettu.patrol_direct_watches(t.st, wake=t3_chat_bridge.wake_nijika_for_t3_watch) == 0

    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT payload->'context'->>'watch_status' AS st, payload->'context'->>'retire_on_done' AS retire, "
            "payload->'context'->>'effort' AS effort "
            "FROM nijika_inbox WHERE sender='t3_workshop' AND payload->'context'->>'thread_id'='ks-m1' ORDER BY id ASC"
        )
    assert [(r["st"], r["retire"]) for r in rows] == [("waiting", "false"), ("completed", "true")]

    # Background origin completion with actual code changes must NOT downgrade to effort='low'
    await workshop_state.register_nijika_watch(
        t.st, env_id=kettu.ENV_ID, env_label=kettu.ENV_LABEL, thread_id="ks-bg-m2",
        project="箱庭", title="看图 App M2", tell_thread=None, origin="bg",
    )
    t_bg = datetime.now(timezone.utc).isoformat()
    detail_payload["ks-bg-m2"] = {
        "ok": True,
        "meta": {"thread_id": "ks-bg-m2", "project": "箱庭", "title": "看图 App M2", "status": "idle",
                 "settled": True, "archived": False, "latest_run_id": "turn-1", "updated_at": t_bg},
        "messages": [{"role": "assistant", "text": "M2 已完成，10/10 passed"}],
        "pending_requests": [],
        "git": {"branch": "feat/gallery-m2", "files_changed": ["clients/gallery-mac/Sources/Core/GalleryAuthManager.swift"],
                "diff_excerpt": "+final class GalleryAuthManager", "diff_truncated": False},
    }
    await kettu.exchange(t.st, KEY, {
        "op": "sync",
        "sampled_at": t_bg,
        "threads": [
            {"thread_id": "ks-m1", "title": "看图 App M1", "project": "箱庭", "status": "idle",
             "settled": True, "archived": False, "updated_at": t_done},
            {"thread_id": "ks-bg-m2", "title": "看图 App M2", "project": "箱庭", "status": "idle",
             "settled": True, "archived": False, "updated_at": t_bg},
        ],
    })
    assert await kettu.patrol_direct_watches(t.st, wake=t3_chat_bridge.wake_nijika_for_t3_watch) == 1
    async with pool.acquire() as conn:
        bg_row = await conn.fetchrow(
            "SELECT payload->'context'->>'effort' AS effort FROM nijika_inbox "
            "WHERE sender='t3_workshop' AND payload->'context'->>'thread_id'='ks-bg-m2' ORDER BY id DESC LIMIT 1"
        )
    assert bg_row is not None and bg_row["effort"] is None

    # Verify commissions also classifies idle+settled Kettu threads as results
    await pool.execute(
        "INSERT INTO audit_log(actor, action, params, result, ok) VALUES('system','nijika_t3_start',$1,$2,true)",
        {"env": kettu.ENV_ID, "project": "箱庭"}, {"thread_id": "ks-m1"},
    )
    comm = {r["thread_id"]: r for r in await flow.commissions(t.st, kettu.get_snapshot(), kettu.ENV_ID)}
    assert comm["ks-m1"]["group"] == "results"
    kettu.reset_bridge_state()


async def test_kettu_direct_watch_respects_interrupt_and_send_grace(pool, settings, clean, monkeypatch):
    kettu.reset_bridge_state()
    t = await owner_setup(pool, settings, monkeypatch)
    monkeypatch.setattr(settings, "workshop_kettu_enabled", True)
    now_iso = datetime.now(timezone.utc).isoformat()
    await workshop_state.register_nijika_watch(
        t.st, env_id=kettu.ENV_ID, env_label=kettu.ENV_LABEL, thread_id="ks-send",
        project="箱庭", title="续派测试", tell_thread=t.chat, origin="chat",
        sent="queued", owner_task_id=t.task,
    )
    # Mark last_run_id='turn-1' on watch to simulate follow-up right after turn-1 completed
    async with pool.acquire() as conn:
        ws = await workshop_state._load_nijika_watches(conn)
        ws[f"{kettu.ENV_ID}:ks-send"]["last_run_id"] = "turn-1"
        await workshop_state._save_nijika_watches(conn, ws)

    future_iso = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat()
    await kettu.exchange(t.st, KEY, {
        "op": "sync",
        "sampled_at": future_iso,
        "threads": [{"thread_id": "ks-send", "title": "续派测试", "project": "箱庭", "status": "idle",
                     "settled": True, "archived": False, "updated_at": future_iso}],
    })
    monkeypatch.setattr(kettu, "read_detail", AsyncMock(return_value={
        "ok": True,
        "meta": {"thread_id": "ks-send", "project": "箱庭", "title": "续派测试", "status": "idle",
                 "settled": True, "archived": False, "latest_run_id": "turn-1", "updated_at": future_iso},
        "messages": [{"role": "assistant", "text": "旧轮次回复"}],
        "pending_requests": [],
        "git": {},
    }))
    # Same latest_run_id='turn-1' within send grace must NOT falsely wake
    assert await kettu.patrol_direct_watches(t.st, wake=t3_chat_bridge.wake_nijika_for_t3_watch) == 0

    # Once interrupted, stop_requested blocks any future wakeup even on turn-2
    await workshop_state.sync_after_t3_interrupt(t.st, env_id=kettu.ENV_ID, thread_id="ks-send")
    monkeypatch.setattr(kettu, "read_detail", AsyncMock(return_value={
        "ok": True,
        "meta": {"thread_id": "ks-send", "project": "箱庭", "title": "续派测试", "status": "idle",
                 "settled": True, "archived": False, "latest_run_id": "turn-2", "updated_at": future_iso},
        "messages": [{"role": "assistant", "text": "新轮次回复"}],
        "pending_requests": [],
        "git": {},
    }))
    assert await kettu.patrol_direct_watches(t.st, wake=t3_chat_bridge.wake_nijika_for_t3_watch) == 0
    kettu.reset_bridge_state()


async def test_kettu_and_core_modules_decoupled_from_legacy_t3_transport():
    """Step 2D P3 断链守门：全仓严禁回流已退役旧 T3 传输/协议/网关模块，现役 Kettu 与核心模块保持零依赖。"""
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    pkg = root / "hakoniwa"
    zero_t3_modules = (
        "workshop_kettu.py",
        "kettu_desktop.py",
        "kettu_worker.py",
        "workshop_rules.py",
        "workshop_state.py",
        "workshop_delivery.py",
        "workshop_focus.py",
        "workshop_recall.py",
        "day_page.py",
        "day_techo.py",
        "life_state.py",
        "nijika_bridge.py",
        "bridge_lease.py",
    )
    retired_t3_modules = {
        "t3_rpc",
        "t3_peers",
        "t3_detail_codec",
        "t3_turns",
        "t3_routing",
        "t3_stuck_detector",
        "t3_native",
    }
    retired_files = (
        "hakoniwa/t3_rpc.py",
        "hakoniwa/t3_detail_codec.py",
        "hakoniwa/t3_routing.py",
        "hakoniwa/t3_stuck_detector.py",
        "hakoniwa/t3_native.py",
        "hakoniwa/t3_peers.py",
        "hakoniwa/t3_turns.py",
        "deploy/wsl/t3_gateway.py",
        "deploy/wsl/t3_mcp_bridge.py",
    )
    for rel in retired_files:
        assert not (root / rel).exists(), f"已退役旧 T3 文件不应重新出现：{rel}"

    legacy_t3_transport = retired_t3_modules | {"t3_chat_bridge", "t3_workspace"}
    no_legacy_transport_modules = ("observatory.py", "living_desk.py", "t3_dispatch.py")

    def imported_internal_modules(path: Path) -> set[str]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        out: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                if node.module:
                    out.add(node.module.split(".")[-1])
                for a in node.names:
                    out.add(a.name)
            elif isinstance(node, ast.Import):
                for a in node.names:
                    out.add(a.name.split(".")[-1])
        return out

    for fname in zero_t3_modules:
        imps = {m for m in imported_internal_modules(pkg / fname) if m.startswith("t3_")}
        assert not imps, f"{fname} 不应再直接导入任何 t3_* 模块，实际发现：{sorted(imps)}"

    for fname in no_legacy_transport_modules:
        imps = imported_internal_modules(pkg / fname) & legacy_t3_transport
        assert not imps, f"{fname} 不应再直接导入旧 T3 传输层模块，实际发现：{sorted(imps)}"

    for py_path in sorted(pkg.rglob("*.py")):
        imps = imported_internal_modules(py_path) & retired_t3_modules
        assert not imps, f"{py_path.relative_to(root)} 禁止导入已退役旧 T3 模块：{sorted(imps)}"


async def test_kettu_rpc_timeout_unclaimed_removes_from_queue_and_claimed_timeout_reconciles_late_receipt(
    pool, settings, clean, monkeypatch, tmp_path
):
    import asyncio
    import subprocess
    from starlette.requests import Request
    from deploy.mac import kettu_pickup as pickup

    kettu.reset_bridge_state()
    pickup.reset_start_idempotency()
    t = await owner_setup(pool, settings, monkeypatch)
    monkeypatch.setattr(settings, "workshop_kettu_enabled", True)
    monkeypatch.setattr(http_core, "state", t.st)
    await kettu.exchange(t.st, KEY, {"op": "sync", "threads": [], "agents": [], "projects": []})

    # Case 1a: Timeout while queued (unclaimed) -> atomically removed from queue, poll gets None
    with pytest.raises(kettu.RpcNotDispatchedError):
        await kettu.rpc_call("start", {"project": "年轮", "prompt": "不会执行"}, timeout=0.05)
    assert (await kettu.exchange(t.st, KEY, {"op": "rpc_poll", "wait": 0})) == {"ok": True, "rpc": None}

    # Case 1b: Coroutine CancelledError while queued (unclaimed) -> removes queue, waiters, callbacks
    cancel_task = asyncio.create_task(kettu.rpc_call("start", {"project": "年轮", "prompt": "取消测试"}, timeout=5.0))
    await asyncio.sleep(0.01)
    cancel_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancel_task
    assert len(kettu._HUB.queue) == 0 and len(kettu._HUB.waiters) == 0 and len(kettu._HUB.persist_callbacks) == 0
    assert (await kettu.exchange(t.st, KEY, {"op": "rpc_poll", "wait": 0})) == {"ok": True, "rpc": None}

    # Case 2: Real HTTP api_thread_start -> _rpc_poll -> pickup.handle_rpc -> _rpc_result end-to-end!
    def _make_req(body_dict: dict) -> Request:
        raw = json.dumps(body_dict, ensure_ascii=False).encode("utf-8")
        sent = False

        async def _recv():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": raw, "more_body": False}
            return {"type": "http.request", "body": b"", "more_body": False}

        return Request({"type": "http", "method": "POST", "path": "/api/t3/threads/start", "headers": []}, _recv)

    # Reject blank project or missing initial_message_id at real HTTP entry
    r_blank_proj = await t3_workspace.api_thread_start(_make_req({"project": "   ", "prompt": "hi", "initial_message_id": "m-0"}), t.who)
    assert r_blank_proj.status_code == 400 and json.loads(r_blank_proj.body)["accepted"] is False
    r_no_id = await t3_workspace.api_thread_start(_make_req({"project": "年轮", "prompt": "hi"}), t.who)
    assert r_no_id.status_code == 400 and json.loads(r_no_id.body)["accepted"] is False

    # Real HTTP duplicate initial_message_id + simulated full server/pickup restart + conflict on different params
    repo_nr = tmp_path / "nenrin"
    repo_hk = tmp_path / "hakoniwa"
    wt_nr = tmp_path / "nenrin-wt"
    for rp in (repo_nr, repo_hk):
        rp.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(rp)], check=True)
        subprocess.run(["git", "-C", str(rp), "config", "user.email", "t@example.com"], check=True)
        subprocess.run(["git", "-C", str(rp), "config", "user.name", "T"], check=True)
        (rp / "f.txt").write_text("x\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(rp), "add", "f.txt"], check=True)
        subprocess.run(["git", "-C", str(rp), "commit", "-q", "-m", "init"], check=True)
    subprocess.run(["git", "-C", str(repo_nr), "worktree", "add", "-q", "-b", "wt-nr", str(wt_nr)], check=True)
    pmap = {"年轮": repo_nr, "箱庭": repo_hk}
    mcp_starts = 0

    async def real_mcp_call(name, args):
        nonlocal mcp_starts
        if name == "list_agents":
            return {"agents": [{"id": "antigravity", "status": "ready", "models": [{"id": "gemini-4-neon", "efforts": ["high"]}]}]}
        if name == "start_session":
            mcp_starts += 1
            return {"id": f"ks-real-{mcp_starts}", "project": str(repo_nr), "worktree_path": str(wt_nr), "status": "running", "model": {"id": "gemini-4-neon"}}
        if name == "get_session":
            return {"id": args["id"], "project": str(repo_nr), "worktree_path": str(wt_nr), "status": "running", "model": {"id": "gemini-4-neon"}}
        raise AssertionError(name)

    async def drive_one_rpc():
        polled = await kettu.exchange(t.st, KEY, {"op": "rpc_poll", "wait": 2})
        rpc = polled["rpc"]
        assert rpc["payload"]["initial_message_id"] == "http-e2e-m1"
        res = await pickup.handle_rpc(real_mcp_call, rpc["action"], rpc["payload"], pmap)
        ack = await kettu.exchange(t.st, KEY, {"op": "rpc_result", "id": rpc["id"], "ok": True, "result": res})
        assert ack == {"ok": True}

    driver = asyncio.create_task(drive_one_rpc())
    await asyncio.sleep(0.01)
    http_ok1 = await t3_workspace.api_thread_start(
        _make_req({"project": "年轮", "prompt": "真实HTTP开单", "inject_capsule": False, "initial_message_id": "http-e2e-m1"}), t.who
    )
    await driver
    assert http_ok1.status_code == 200 and json.loads(http_ok1.body)["thread_id"] == "ks-real-1" and mcp_starts == 1

    # Simulate FULL server + pickup restart (wipe all in-memory state; PG must remain authoritative)
    kettu.reset_bridge_state()
    pickup.reset_start_idempotency()
    await kettu.exchange(t.st, KEY, {"op": "sync", "threads": [], "agents": [], "projects": []})
    http_ok2 = await t3_workspace.api_thread_start(
        _make_req({"project": "年轮", "prompt": "真实HTTP开单", "inject_capsule": False, "initial_message_id": "http-e2e-m1"}), t.who
    )
    assert http_ok2.status_code == 200
    body2 = json.loads(http_ok2.body)
    assert body2["deduplicated"] is True and body2["thread_id"] == "ks-real-1" and mcp_starts == 1

    # Same initial_message_id with DIFFERENT project/params -> 409 idempotency_conflict
    http_conflict = await t3_workspace.api_thread_start(
        _make_req({"project": "箱庭", "prompt": "真实HTTP开单", "inject_capsule": False, "initial_message_id": "http-e2e-m1"}), t.who
    )
    assert http_conflict.status_code == 409 and json.loads(http_conflict.body)["error"] == "idempotency_conflict"

    # Case 3: Claimed timeout -> uncertain (WITHOUT accepted=false), retry blocked, persist failure returns retryable,
    # late retry succeeds and reconciles, late unknown CANNOT overwrite started!
    orig_rpc_call = kettu.rpc_call

    async def fast_timeout_rpc_call(
        action,
        payload,
        *,
        timeout=25.0,
        req_id=None,
        on_result_persist=None,
        on_cancelled_in_flight=None,
        on_retracted_before_claim=None,
    ):
        return await orig_rpc_call(
            action,
            payload,
            timeout=0.08,
            req_id=req_id,
            on_result_persist=on_result_persist,
            on_cancelled_in_flight=on_cancelled_in_flight,
            on_retracted_before_claim=on_retracted_before_claim,
        )

    monkeypatch.setattr(kettu, "rpc_call", fast_timeout_rpc_call)
    claimed_http: dict = {}

    async def claim_http_without_reply():
        polled = await kettu.exchange(t.st, KEY, {"op": "rpc_poll", "wait": 2})
        claimed_http.update(polled["rpc"])

    poller = asyncio.create_task(claim_http_without_reply())
    await asyncio.sleep(0.01)
    http_to = await t3_workspace.api_thread_start(
        _make_req({"project": "年轮", "prompt": "超时待核", "inject_capsule": False, "initial_message_id": "http-to-1"}), t.who
    )
    await poller
    to_body = json.loads(http_to.body)
    assert http_to.status_code == 504 and to_body["uncertain_delivery"] is True and "accepted" not in to_body

    # Retry while unknown -> 409 uncertain_delivery (WITHOUT accepted=false)
    dup_http = await t3_workspace.api_thread_start(
        _make_req({"project": "年轮", "prompt": "超时待核", "inject_capsule": False, "initial_message_id": "http-to-1"}), t.who
    )
    dup_body = json.loads(dup_http.body)
    assert dup_http.status_code == 409 and dup_body["uncertain_delivery"] is True and "accepted" not in dup_body

    # Simulate PG write failure on first late rpc_result -> MUST return retryable=True and keep callback
    orig_update = workshop_state.update_http_start_receipt
    fail_once = {"flag": True}

    async def flaky_update(*a, **kw):
        if fail_once["flag"]:
            fail_once["flag"] = False
            raise RuntimeError("pg temporary blip")
        return await orig_update(*a, **kw)

    monkeypatch.setattr(workshop_state, "update_http_start_receipt", flaky_update)
    late_payload = {
        "op": "rpc_result",
        "id": claimed_http["id"],
        "ok": True,
        "result": {"ok": True, "thread_id": "ks-late-99", "environment_id": kettu.ENV_ID, "project": "年轮", "status": "running"},
    }
    ack_fail = await kettu.exchange(t.st, KEY, late_payload)
    assert ack_fail["ok"] is False and ack_fail.get("retryable") is True
    # Retry same late rpc_result succeeds and persists
    ack_ok = await kettu.exchange(t.st, KEY, late_payload)
    assert ack_ok == {"ok": True}
    # Late unknown MUST NOT overwrite confirmed started
    overwritten = await workshop_state.update_http_start_receipt(t.st, "http-to-1", state="unknown", error="late stale")
    assert overwritten == "ignored_terminal"

    # Subsequent retry deduplicates directly to ks-late-99
    after_late = await t3_workspace.api_thread_start(
        _make_req({"project": "年轮", "prompt": "超时待核", "inject_capsule": False, "initial_message_id": "http-to-1"}), t.who
    )
    assert after_late.status_code == 200
    assert json.loads(after_late.body)["deduplicated"] is True and json.loads(after_late.body)["thread_id"] == "ks-late-99"

    # Case 4: Nijika start rejects empty project instead of silently defaulting to 箱庭
    blank_nijika = await t3_workspace.nijika_t3_op(t.st, t.who, op="start", project="  ", environment="kettu-studio", prompt="测试空项目")
    assert blank_nijika["ok"] is False and "目标项目" in blank_nijika["error"]
    kettu.reset_bridge_state()
    pickup.reset_start_idempotency()


async def test_round2_claim_guard_table_no_eviction_dynamic_capsule_restart_reconcile_and_preclaim_cancel(
    pool, settings, clean, monkeypatch
):
    import asyncio
    from starlette.requests import Request

    kettu.reset_bridge_state()
    t = await owner_setup(pool, settings, monkeypatch)
    monkeypatch.setattr(settings, "workshop_kettu_enabled", True)
    monkeypatch.setattr(http_core, "state", t.st)
    await kettu.exchange(t.st, KEY, {"op": "sync", "threads": [], "agents": [], "projects": []})

    def _make_req(body_dict: dict) -> Request:
        raw = json.dumps(body_dict, ensure_ascii=False).encode("utf-8")
        sent = False

        async def _recv():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": raw, "more_body": False}
            return {"type": "http.request", "body": b"", "more_body": False}

        return Request({"type": "http", "method": "POST", "path": "/api/t3/threads/start", "headers": []}, _recv)

    # 1. B2: _claim() MUST NOT default empty or mismatched watch.project to 箱庭
    res_start = await kettu.start(
        t.st, task=t.task, chat=t.chat, project="年轮", title="项目核验", goal="核验不回落箱庭"
    )
    assert res_start["ok"] is True
    root_id = res_start["root"]
    async with pool.acquire() as conn:
        watches = await workshop_state._load_nijika_watches(conn)
        wkey = f"{kettu.ENV_ID}:{root_id}"
        watches[wkey]["project"] = ""
        await workshop_state._save_nijika_watches(conn, watches)
    assert (await kettu.exchange(t.st, KEY, {"op": "peek"})) == {"ok": True, "available": False}
    assert (await kettu.exchange(t.st, KEY, {"op": "claim"})) == {"ok": True, "job": None}
    async with pool.acquire() as conn:
        watches = await workshop_state._load_nijika_watches(conn)
        watches[wkey]["project"] = "箱庭"  # disagrees with delivery.project_id == "年轮"
        await workshop_state._save_nijika_watches(conn, watches)
    assert (await kettu.exchange(t.st, KEY, {"op": "claim"})) == {"ok": True, "job": None}

    # 2. B5: Durable PG table NEVER evicts receipt #1 even after >500 newer receipts
    assert await workshop_state.reserve_http_start_receipt(
        t.st, "req-oldest-0", "fp-oldest-0", environment=kettu.ENV_ID, project="年轮", title="最早"
    ) is None
    assert await workshop_state.update_http_start_receipt(
        t.st, "req-oldest-0", state="started", result={"ok": True, "thread_id": "ks-oldest-0", "project": "年轮"}
    ) == "updated"
    async with pool.acquire() as conn:
        await conn.executemany(
            "INSERT INTO workshop_start_receipts(request_id, fingerprint, state, environment, project, title, thread_id) VALUES ($1,$2,'started',$3,'年轮','bulk',$4)",
            [(f"req-bulk-{i}", f"fp-{i}", kettu.ENV_ID, f"ks-bulk-{i}") for i in range(520)],
        )
    dedup_old = await workshop_state.reserve_http_start_receipt(
        t.st, "req-oldest-0", "fp-oldest-0", environment=kettu.ENV_ID, project="年轮", title="最早"
    )
    assert dedup_old is not None and dedup_old["ok"] is True and dedup_old["deduplicated"] is True
    assert dedup_old["result"]["thread_id"] == "ks-oldest-0"

    # 2b. Concurrent brand-new first inserts with same request_id MUST NOT throw UniqueViolation (one wins, one blocks)
    c1, c2 = await asyncio.gather(
        workshop_state.reserve_http_start_receipt(
            t.st, "req-race-1", "fp-race-1", environment=kettu.ENV_ID, project="年轮", title="并发"
        ),
        workshop_state.reserve_http_start_receipt(
            t.st, "req-race-1", "fp-race-1", environment=kettu.ENV_ID, project="年轮", title="并发"
        ),
    )
    winners = [x for x in (c1, c2) if x is None]
    blocked = [x for x in (c1, c2) if isinstance(x, dict) and x.get("uncertain_delivery") is True]
    assert len(winners) == 1 and len(blocked) == 1

    # 3. B5: Dynamic capsule content changing between retries MUST STILL deduplicate (no false 409 conflict)
    cap_calls = {"n": 0}

    async def dynamic_capsule(st, proj, prompt, *, include_concerns=True):
        cap_calls["n"] += 1
        return f"【动态胶囊 v{cap_calls['n']}】"

    monkeypatch.setattr(t3_workspace, "build_project_capsule", dynamic_capsule)

    async def answer_cap_rpc():
        polled = await kettu.exchange(t.st, KEY, {"op": "rpc_poll", "wait": 2})
        rpc = polled["rpc"]
        assert "【动态胶囊 v1】" in rpc["payload"]["prompt"]
        assert rpc["payload"]["raw_prompt"] == "带胶囊开单"
        await kettu.exchange(
            t.st, KEY,
            {"op": "rpc_result", "id": rpc["id"], "action": "start", "ok": True,
             "result": {"ok": True, "thread_id": "ks-cap-1", "environment_id": kettu.ENV_ID, "project": "年轮", "status": "running"}},
        )

    drv = asyncio.create_task(answer_cap_rpc())
    await asyncio.sleep(0.01)
    r_cap1 = await t3_workspace.api_thread_start(
        _make_req({"project": "年轮", "prompt": "带胶囊开单", "inject_capsule": True, "initial_message_id": "http-cap-1"}), t.who
    )
    await drv
    assert r_cap1.status_code == 200 and json.loads(r_cap1.body)["thread_id"] == "ks-cap-1"
    r_cap2 = await t3_workspace.api_thread_start(
        _make_req({"project": "年轮", "prompt": "带胶囊开单", "inject_capsule": True, "initial_message_id": "http-cap-1"}), t.who
    )
    assert r_cap2.status_code == 200 and json.loads(r_cap2.body)["deduplicated"] is True
    assert json.loads(r_cap2.body)["thread_id"] == "ks-cap-1" and cap_calls["n"] == 1

    # 4. B6: Full server restart (reset_bridge_state) while RPC is in flight -> late rpc_result reconciles via PG rpc_id,
    # AND unknown start rpc_id MUST NOT get fake ok=True!
    claimed_restart: dict = {}

    async def claim_only():
        polled = await kettu.exchange(t.st, KEY, {"op": "rpc_poll", "wait": 2})
        claimed_restart.update(polled["rpc"])

    poller_r = asyncio.create_task(claim_only())
    await asyncio.sleep(0.01)
    inflight_task = asyncio.create_task(
        t3_workspace.api_thread_start(
            _make_req({"project": "年轮", "prompt": "重启对账", "inject_capsule": False, "initial_message_id": "http-restart-1"}), t.who
        )
    )
    await poller_r
    assert claimed_restart.get("id")
    inflight_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await inflight_task

    # Wipe ALL in-memory hub state (simulating server process restart)
    kettu.reset_bridge_state()
    await kettu.exchange(t.st, KEY, {"op": "sync", "threads": [], "agents": [], "projects": []})
    ack_late = await kettu.exchange(
        t.st, KEY,
        {"op": "rpc_result", "id": claimed_restart["id"], "action": "start", "ok": True,
         "result": {"ok": True, "thread_id": "ks-after-restart", "environment_id": kettu.ENV_ID, "project": "年轮", "status": "running"}},
    )
    assert ack_late == {"ok": True}
    r_after_restart = await t3_workspace.api_thread_start(
        _make_req({"project": "年轮", "prompt": "重启对账", "inject_capsule": False, "initial_message_id": "http-restart-1"}), t.who
    )
    assert r_after_restart.status_code == 200
    assert json.loads(r_after_restart.body)["deduplicated"] is True and json.loads(r_after_restart.body)["thread_id"] == "ks-after-restart"

    # Untracked start rpc_id MUST NOT get fake ok=True
    unknown_ack = await kettu.exchange(
        t.st, KEY,
        {"op": "rpc_result", "id": "rpc-nonexistent-999", "action": "start", "ok": True,
         "result": {"ok": True, "thread_id": "ks-ghost"}},
    )
    assert unknown_ack["ok"] is False and unknown_ack["error"] == "unknown_rpc_id"

    # 5. B6: Pre-claim CancelledError on HTTP start releases PG in_flight -> rejected so retry succeeds cleanly
    pre_cancel_task = asyncio.create_task(
        t3_workspace.api_thread_start(
            _make_req({"project": "年轮", "prompt": "未领取取消", "inject_capsule": False, "initial_message_id": "http-pre-cancel-1"}), t.who
        )
    )
    await asyncio.sleep(0.02)
    pre_cancel_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pre_cancel_task

    async def answer_retry_after_pre_cancel():
        polled = await kettu.exchange(t.st, KEY, {"op": "rpc_poll", "wait": 2})
        rpc = polled["rpc"]
        await kettu.exchange(
            t.st, KEY,
            {"op": "rpc_result", "id": rpc["id"], "action": "start", "ok": True,
             "result": {"ok": True, "thread_id": "ks-retry-ok", "environment_id": kettu.ENV_ID, "project": "年轮", "status": "running"}},
        )

    drv2 = asyncio.create_task(answer_retry_after_pre_cancel())
    await asyncio.sleep(0.01)
    r_retry = await t3_workspace.api_thread_start(
        _make_req({"project": "年轮", "prompt": "未领取取消", "inject_capsule": False, "initial_message_id": "http-pre-cancel-1"}), t.who
    )
    await drv2
    assert r_retry.status_code == 200 and json.loads(r_retry.body)["thread_id"] == "ks-retry-ok"

    # 6. Finding #5: _claim() MUST reject empty OR missing delivery.project_id, and instruction() MUST NOT default to 箱庭
    async with pool.acquire() as conn:
        watches = await workshop_state._load_nijika_watches(conn)
        watches[wkey]["project"] = "年轮"
        watches[wkey]["review_policy"]["delivery"]["project_id"] = ""
        await workshop_state._save_nijika_watches(conn, watches)
    assert (await kettu.exchange(t.st, KEY, {"op": "peek"})) == {"ok": True, "available": False}
    assert (await kettu.exchange(t.st, KEY, {"op": "claim"})) == {"ok": True, "job": None}
    async with pool.acquire() as conn:
        watches = await workshop_state._load_nijika_watches(conn)
        watches[wkey]["review_policy"]["delivery"].pop("project_id", None)
        await workshop_state._save_nijika_watches(conn, watches)
    assert (await kettu.exchange(t.st, KEY, {"op": "claim"})) == {"ok": True, "job": None}
    from hakoniwa import workshop_delivery
    bad_d = {
        "phase": "develop",
        "goal": t.st.sealer.seal("测试无项目"),
        "coordinator": {"autonomy_level": "autonomous_standard", "extra_redlines": ["禁止删表"], "max_parallel_workers": 2},
    }
    with pytest.raises(ValueError, match="目标项目"):
        workshop_delivery.instruction(bad_d, t.st.sealer)

    # 7. Finding #2: Old rejected attempt's stale write MUST NOT overwrite a newer retry's in_flight generation
    assert await workshop_state.reserve_http_start_receipt(
        t.st, "req-gen-1", "fp-gen-1", environment=kettu.ENV_ID, project="年轮", title="代次保护", rpc_id="rpc-A"
    ) is None
    assert await workshop_state.update_http_start_receipt(
        t.st, "req-gen-1", state="rejected", error="bad", expected_rpc_id="rpc-A"
    ) == "updated"
    assert await workshop_state.reserve_http_start_receipt(
        t.st, "req-gen-1", "fp-gen-1", environment=kettu.ENV_ID, project="年轮", title="代次保护", rpc_id="rpc-B"
    ) is None
    # Stale write from rpc-A MUST be rejected as stale_rpc and leave rpc-B untouched in_flight!
    assert await workshop_state.update_http_start_receipt(
        t.st, "req-gen-1", state="rejected", error="late A", expected_rpc_id="rpc-A"
    ) == "stale_rpc"
    blocked_c = await workshop_state.reserve_http_start_receipt(
        t.st, "req-gen-1", "fp-gen-1", environment=kettu.ENV_ID, project="年轮", title="代次保护", rpc_id="rpc-C"
    )
    assert blocked_c is not None and blocked_c["uncertain_delivery"] is True and blocked_c["state"] == "in_flight"
    ack_b = await kettu.exchange(
        t.st, KEY,
        {"op": "rpc_result", "id": "rpc-B", "action": "start", "ok": True,
         "result": {"ok": True, "thread_id": "ks-gen-B", "environment_id": kettu.ENV_ID, "project": "年轮", "status": "running"}},
    )
    assert ack_b == {"ok": True}

    # 8. Finding #3: Quarantined receipt MUST NEVER be overwritten by late started,
    # and confirmed started MUST NEVER be overwritten by a different SID!
    assert await workshop_state.reserve_http_start_receipt(
        t.st, "req-quar-1", "fp-quar-1", environment=kettu.ENV_ID, project="年轮", title="隔离终态", rpc_id="rpc-Q1"
    ) is None
    ack_q1 = await kettu.exchange(
        t.st, KEY,
        {"op": "rpc_result", "id": "rpc-Q1", "action": "start", "ok": False,
         "uncertain": True, "quarantined": True, "thread_id": "ks-wrong-repo", "returned_project": "/wrong", "error": "错仓隔离"},
    )
    assert ack_q1 == {"ok": True}
    # Inject conflicting started on same rpc-Q1 -> MUST be rejected with conflict_terminal!
    ack_q_lift = await kettu.exchange(
        t.st, KEY,
        {"op": "rpc_result", "id": "rpc-Q1", "action": "start", "ok": True,
         "result": {"ok": True, "thread_id": "ks-wrong-repo", "environment_id": kettu.ENV_ID, "project": "年轮"}},
    )
    assert ack_q_lift == {"ok": False, "error": "conflict_terminal"}
    still_q = await workshop_state.reserve_http_start_receipt(
        t.st, "req-quar-1", "fp-quar-1", environment=kettu.ENV_ID, project="年轮", title="隔离终态", rpc_id="rpc-Q2"
    )
    assert still_q is not None and still_q.get("quarantined") is True and still_q.get("state") == "quarantined"
    # Conflicting different SID against confirmed started (rpc-B / ks-gen-B) -> MUST reject!
    ack_b_conflict = await kettu.exchange(
        t.st, KEY,
        {"op": "rpc_result", "id": "rpc-B", "action": "start", "ok": True,
         "result": {"ok": True, "thread_id": "ks-HIJACK", "environment_id": kettu.ENV_ID, "project": "年轮"}},
    )
    assert ack_b_conflict == {"ok": False, "error": "conflict_terminal"}

    # 9. Finding #6: Nijika restart late receipt watch registration failure MUST return retryable=True
    # and subsequent retry MUST re-attempt and complete watch registration!
    assert await workshop_state.reserve_start_receipt(
        t.st, t.task, "nijika-late-watch-1", kettu.ENV_ID, "年轮", "补登测试",
        watch={"tell_thread": t.chat, "origin": "chat"}, fingerprint="fp-nj-1",
    ) is None
    assert await workshop_state.record_start_receipt(
        t.st, t.task, "nijika-late-watch-1", {"rpc_id": "rpc-nj-watch-1"}
    ) is True
    orig_reg_watch = workshop_state.register_start_watch
    reg_calls = {"n": 0}

    async def flaky_reg_watch(*a, **kw):
        reg_calls["n"] += 1
        if reg_calls["n"] == 1:
            raise RuntimeError("watch table busy")
        return await orig_reg_watch(*a, **kw)

    monkeypatch.setattr(workshop_state, "register_start_watch", flaky_reg_watch)
    nj_late_body = {
        "op": "rpc_result", "id": "rpc-nj-watch-1", "action": "start", "ok": True,
        "result": {"ok": True, "thread_id": "ks-nj-late-1", "environment_id": kettu.ENV_ID, "project": "年轮"},
    }
    ack_nj_fail = await kettu.exchange(t.st, KEY, nj_late_body)
    assert ack_nj_fail["ok"] is False and ack_nj_fail.get("retryable") is True
    ack_nj_ok = await kettu.exchange(t.st, KEY, nj_late_body)
    assert ack_nj_ok == {"ok": True} and reg_calls["n"] == 2
    async with pool.acquire() as conn:
        row_nj = await conn.fetchrow("SELECT timing FROM nijika_inbox WHERE id=$1", t.task)
        entry_nj = workshop_state._json_dict(row_nj["timing"])["t3_starts"]["nijika-late-watch-1"]
        assert entry_nj["thread_id"] == "ks-nj-late-1" and entry_nj.get("registered") is True

    # 10. P1-3: When 40 higher-priority waiting watches saturate NIJIKA_WATCH_CAP, registering a new running watch
    # MUST NOT fake ok=True or set registered=True; once capacity opens (39), replay succeeds and persists watch!
    assert await workshop_state.reserve_start_receipt(
        t.st, t.task, "nijika-cap-watch-1", kettu.ENV_ID, "年轮", "满容补登",
        watch={"tell_thread": t.chat, "origin": "chat"}, fingerprint="fp-nj-cap",
    ) is None
    assert await workshop_state.record_start_receipt(
        t.st, t.task, "nijika-cap-watch-1", {"rpc_id": "rpc-nj-cap-1"}
    ) is True
    now_iso = datetime.now(timezone.utc).isoformat()
    full_watches = {
        f"{kettu.ENV_ID}:wait-{i}": {
            "env_id": kettu.ENV_ID, "env_label": kettu.ENV_LABEL, "thread_id": f"wait-{i}",
            "project": "年轮", "title": f"待确认-{i}", "tell_thread": t.chat, "origin": "chat",
            "created_at": now_iso, "updated_at": now_iso, "rev": 1, "last_status": "waiting",
        }
        for i in range(workshop_state.NIJIKA_WATCH_CAP)
    }
    async with pool.acquire() as conn:
        await workshop_state._save_nijika_watches(conn, full_watches)
    cap_body = {
        "op": "rpc_result", "id": "rpc-nj-cap-1", "action": "start", "ok": True,
        "result": {"ok": True, "thread_id": "ks-nj-cap-1", "environment_id": kettu.ENV_ID, "project": "年轮"},
    }
    ack_cap_full = await kettu.exchange(t.st, KEY, cap_body)
    assert ack_cap_full["ok"] is False and ack_cap_full.get("retryable") is True
    async with pool.acquire() as conn:
        row_cap = await conn.fetchrow("SELECT timing FROM nijika_inbox WHERE id=$1", t.task)
        entry_cap = workshop_state._json_dict(row_cap["timing"])["t3_starts"]["nijika-cap-watch-1"]
        assert not entry_cap.get("registered")
        # Free one slot (39 waiting watches)
        full_watches.pop(f"{kettu.ENV_ID}:wait-0")
        await workshop_state._save_nijika_watches(conn, full_watches)
    ack_cap_ok = await kettu.exchange(t.st, KEY, cap_body)
    assert ack_cap_ok == {"ok": True}
    async with pool.acquire() as conn:
        row_cap2 = await conn.fetchrow("SELECT timing FROM nijika_inbox WHERE id=$1", t.task)
        entry_cap2 = workshop_state._json_dict(row_cap2["timing"])["t3_starts"]["nijika-cap-watch-1"]
        assert entry_cap2.get("registered") is True
        watches_after = await workshop_state._load_nijika_watches(conn)
        assert f"{kettu.ENV_ID}:ks-nj-cap-1" in watches_after

    # 11. P1-2: 39 waiting watches + 1 active running watch A (total 40 active) -> registering new running watch B
    # MUST NOT evict active watch A! Must return retryable=True and keep watch A intact.
    assert await workshop_state.reserve_start_receipt(
        t.st, t.task, "nijika-cap-watch-B", kettu.ENV_ID, "年轮", "保护既有活跃任务",
        watch={"tell_thread": t.chat, "origin": "chat"}, fingerprint="fp-nj-cap-B",
    ) is None
    assert await workshop_state.record_start_receipt(
        t.st, t.task, "nijika-cap-watch-B", {"rpc_id": "rpc-nj-cap-B"}
    ) is True
    cap_b_body = {
        "op": "rpc_result", "id": "rpc-nj-cap-B", "action": "start", "ok": True,
        "result": {"ok": True, "thread_id": "ks-nj-cap-B", "environment_id": kettu.ENV_ID, "project": "年轮"},
    }
    ack_b_blocked = await kettu.exchange(t.st, KEY, cap_b_body)
    assert ack_b_blocked["ok"] is False and ack_b_blocked.get("retryable") is True
    async with pool.acquire() as conn:
        watches_protected = await workshop_state._load_nijika_watches(conn)
        assert f"{kettu.ENV_ID}:ks-nj-cap-1" in watches_protected, "active watch A must NOT be evicted"
        assert f"{kettu.ENV_ID}:ks-nj-cap-B" not in watches_protected
        row_b = await conn.fetchrow("SELECT timing FROM nijika_inbox WHERE id=$1", t.task)
        assert not workshop_state._json_dict(row_b["timing"])["t3_starts"]["nijika-cap-watch-B"].get("registered")
    kettu.reset_bridge_state()


