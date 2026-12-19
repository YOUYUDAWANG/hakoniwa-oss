from datetime import datetime, timedelta, timezone

import pytest
from starlette.testclient import TestClient

import test_oauth as oauth
from hakoniwa import ai_resources, quota_unified, workshop_kettu
from hakoniwa.auth import create_key
from test_mcp import call


def test_resource_profiles_in_unfiltered_digest():
    view = quota_unified.reconcile_quota_view(quota_rows=[], runs={})
    compact = quota_unified.compact_unified_view(view)
    profiles = {row["id"]: row for row in compact["ai_resources"]}
    assert profiles["chatgpt-web"]["provider"] == profiles["duet"]["provider"] == ""
    assert profiles["grokbot"]["windows"] == ["grok_bot"]
    assert "grok_bot" not in profiles["cursor"]["windows"]
    assert profiles["codex"]["provider"] == "codex"
    assert "ai_resources" not in quota_unified.reconcile_quota_view(quota_rows=[], runs={}, provider_filter="grok")


def test_quota_windows_and_account_separation():
    now = datetime.now(timezone.utc)
    profile = next(p for p in ai_resources.profiles() if p["id"] == "codex")
    def row(n, status="ok", reset=None):
        return dict(provider="codex", account="demo", windows=[
            dict(window="weekly", remaining=n, unit="%", status=status, resets_at=reset),
            dict(window="five_hour", remaining=100, unit="%", status="ok")])
    accounts = [row(0, "exhausted"), row(23), row(90, "stale"), row(100, reset=now.isoformat()), row(86)]
    accounts[-1]["windows"].pop()
    result = ai_resources.capacity(profile, accounts, now)
    assert [a["remaining"] for a in result["accounts"]] == [0, 23, None, None, None]
    assert result["remaining"] is None and result["ambiguous"]
    accounts[0]["account"] = "blue"
    accounts[1]["account"] = "midori"
    assert ai_resources.capacity(profile, accounts, now, ["blue"])["remaining"] == 0
    assert ai_resources.capacity(profile, accounts, now, ["midori"])["remaining"] == 23
    assert ai_resources.capacity(profile, [accounts[3]], now)["accounts"][0]["windows"][0]["status"] == "past_reset"


def test_hg_personal_plus_and_gemini_aliases_do_not_mix_seats(monkeypatch):
    now = datetime.now(timezone.utc)
    fp, blue = "111111111111", "222222222222"
    monkeypatch.setattr(quota_unified, "_load_t3_quota_links", lambda: {
        "antigravity_blue": dict(provider="antigravity", alias="Blue", account_fp=blue)})

    def readings(provider, fingerprint, short, week, **extra):
        prefix = "gemini_" if provider == "antigravity" else ""
        return [dict(provider=provider, account="xx...@example.org", account_fp=fingerprint,
                     window=prefix + key, remaining=value, unit="%", observed_at=now.isoformat(), **extra)
                for key, value in [("5h" if prefix else "five_hour", short), ("weekly", week)]]

    def run(**snapshot):
        return dict(ok=True, collected_at=now.isoformat(), snapshot=snapshot)

    runs = {
        "hg": run(items=readings("codex", fp, 100, 0, workspace="personal")),
        "cockpit": run(upstream_quotas=readings("codex", fp, 100, 0, plan="plus")
                       + readings("antigravity", blue, 85, 68)
                       + readings("antigravity", "333333333333", 100, 100)),
    }
    view = quota_unified.reconcile_quota_view(quota_rows=[], runs=runs, now_dt=now)
    accounts = quota_unified.resource_accounts(view, quota_unified.compact_unified_view(view))
    profiles = {p["id"]: p for p in ai_resources.profiles()}
    codex = ai_resources.capacity(profiles["codex"], accounts, now)
    assert codex["remaining"] == 0 and len(codex["accounts"]) == 1
    assert {w["remaining"] for w in codex["accounts"][0]["windows"]} == {0, 100}
    matched = ai_resources.capacity(profiles["antigravity"], accounts, now, ["blue"])
    assert matched["remaining"] == 68 and len(matched["accounts"]) == 1
    assert ai_resources.capacity(profiles["antigravity"], accounts, now, ["midori"])["ambiguous"]
    runs["hg"]["snapshot"]["items"] += readings("codex", fp, 99, 99, workspace="team")
    view = quota_unified.reconcile_quota_view(quota_rows=[], runs=runs, now_dt=now)
    accounts = quota_unified.resource_accounts(view, quota_unified.compact_unified_view(view))
    assert ai_resources.capacity(profiles["codex"], accounts, now)["ambiguous"]


def test_batch_reserve_and_independent_review():
    now = datetime.now(timezone.utc)
    def agent(name, pct, hours):
        return dict(id=name, ready=True, models=[dict(id="m")], remaining=pct, reviews=[],
                    resets_at=(now + timedelta(hours=hours)).isoformat(), suggested_work="候选")
    rows = [agent("grok", 81, 1), agent("cursor", 92, 60), agent("claude-code", 11, 8)]
    assert ai_resources.recommend(rows, "开发", now, effort="批量")["id"] == "grok"
    assert ai_resources.recommend(rows, "开发", now, effort="关键")["id"] == "claude-code"
    assert ai_resources.recommend(rows, "复核", now, exclude="grok") is None
    assert ai_resources.recommend(rows[2:], "开发", now) is None


def test_rework_demotes_but_does_not_disqualify_or_grant_a_new_role():
    now = datetime.now(timezone.utc)
    def candidate(key):
        return dict(id=key, ready=True, models=[dict(id="m")], remaining=77, resets_at=None,
                    reviews=[], suggested_work="候选")
    first, second = candidate("antigravity"), candidate("grok")
    first["models"] = [dict(id="gemini-4-hydrogen")]
    rows = [first, second]
    assert ai_resources.recommend(rows, "开发", now)["id"] == first["id"]
    first["reviews"].append(dict(work="开发", model="gemini-4-hydrogen", accepted=False))
    assert ai_resources.recommend(rows, "开发", now)["id"] == second["id"]
    second["remaining"] = 0
    only = ai_resources.recommend(rows, "开发", now)
    assert (only["id"], only["samples"], only["accepted"]) == ("antigravity", 1, 0)
    assert ai_resources.recommend(rows, "排障", now)["samples"] == 0
    other = candidate("cursor")
    other["reviews"].append(dict(work="调研", model="m", accepted=False))
    assert ai_resources.recommend([other], "调研", now) is None


@pytest.mark.asyncio(loop_scope="session")
async def test_owner_letter_and_personal_routing(pool, clean, settings, monkeypatch):
    monkeypatch.setattr(oauth, "REDIRECT", "https://example.com/connector/oauth/example")
    session = await oauth._owner_session(pool, settings)
    async with pool.acquire() as conn:
        gpt = await create_key(conn, "chatgpt", ["private_ai"])
        muse = await create_key(conn, "muse", ["private_ai"])
        other = await create_key(conn, "test", ["read", "sealed", "write"])
        key_id = await conn.fetchval("SELECT id FROM api_keys WHERE name='chatgpt'")
    opts = dict(cookies={"hk_session": session}, headers={"origin": oauth.ORIGIN})
    url = "/api/ai-resources"
    settings = settings.model_copy(update={"workshop_kettu_enabled": True})
    with TestClient(oauth._app(settings, "example.com"), base_url=oauth.ORIGIN) as tc:
        assert tc.get(url, headers={"Authorization": f"Bearer {other}"}).status_code == 403
        data = dict(id="chatgpt-web", text="核对两个方案", request_id="letter-1")
        assert tc.post(url + "/letter", json=data, **opts).status_code == 400
        client = oauth._register(tc)
        verifier = "v" * 50
        code, _ = oauth._authorize(tc, client["client_id"], session, key_id, verifier)
        assert tc.post("/oauth/token", data={"grant_type": "authorization_code", "code": code,
                       "client_id": client["client_id"], "redirect_uri": oauth.REDIRECT,
                       "code_verifier": verifier}).status_code == 200
        for _ in range(2):
            assert tc.post(url + "/letter", json=data, **opts).json()["status"] == "stored"
        assert tc.post(url + "/letter", json=dict(data, text="第二封"), **opts).status_code == 400
        inbox = call(tc, gpt, "hakoniwa_letters", {})[1]["letters"]
        assert len(inbox) == 1 and inbox[0]["sender"] == "owner" and inbox[0]["body"] == data["text"]
        assert not call(tc, muse, "hakoniwa_letters", {})[1]["letters"]
        original = inbox[0]["id"]
        receipt = f"{url}/letter?id={original}"
        assert tc.get(receipt, **opts).json()["status"] == "stored"
        assert tc.get(receipt, headers={"Authorization": f"Bearer {other}"}).status_code == 403
        reply = dict(recipient="nijika", body="合成回执：第二个方案缺证据", request_id="r1", reply_to=original)
        assert call(tc, muse, "hakoniwa_send", reply)[0] == "error"
        assert call(tc, gpt, "hakoniwa_send", dict(reply, recipient="muse"))[0] == "error"
        assert call(tc, gpt, "hakoniwa_send", reply)[1]["status"] == "queued"
        assert call(tc, gpt, "hakoniwa_send", reply)[1]["duplicate"]
        assert call(tc, gpt, "hakoniwa_send", dict(reply, request_id="r2"))[1]["duplicate"]
        assert call(tc, gpt, "hakoniwa_send", dict(reply, request_id="r3", body="改写结果"))[0] == "error"
        assert call(tc, gpt, "hakoniwa_send", dict(reply, reply_to=None))[0] == "error"
        result = tc.get(receipt, **opts).json()
        assert result["untrusted_content"] and result["status"] == "returned" and result["reply"] == reply["body"]
        assert call(tc, gpt, "hakoniwa_letters", {})[1]["letters"][0]["status"] == "returned"
        assert call(tc, gpt, "hakoniwa_letters", {"sent": True})[1]["letters"][0]["reply_to"] == original
        ctx, = await pool.fetch("SELECT payload->'context' AS c FROM nijika_inbox WHERE sender='chatgpt'")
        assert ctx["c"]["private_reply_to"] == original and ctx["c"]["wake"]["trusted_input"] is False
        assert reply["body"] not in await pool.fetchval("SELECT body FROM private_ai_letters WHERE reply_to=$1", original)
        now = datetime.now(timezone.utc)
        snap = dict(online=True, sampled_at=now.isoformat(), agents=[
            dict(id=a, status="ready", models=[dict(id="m")]) for a in ("grok", "cursor", "grok~second")],
            threads=[dict(thread_id="demo", agent="grok", model="m", status="idle", title="sample")])
        monkeypatch.setattr(workshop_kettu, "get_snapshot", lambda: snap)
        accounts = [dict(account="demo", provider=p, windows=[
            dict(window=w, remaining=80, status="ok", unit="%")]) for p, w in (("grok", "weekly"), ("cursor", "total"))]
        view = tc.get(url, **opts).json()
        public = view["public_benchmarks"]["results"]
        assert "m" not in public and "grok" not in public
        assert len({r["condition"] for r in public["gemini-4-neon"] if r["benchmark"] == "SWE-sweep"}) == 2
        assert next(r for r in view["rows"] if r["id"] == "chatgpt-web")["last_sent"]
        assert (await ai_resources.board(pool, accounts))["suggestions"]["开发"]["id"] == "cursor"
        stale = dict(provider="cursor", account="demo", windows=[
            dict(window="total", remaining=97, status="stale", unit="%")])
        summary = await ai_resources.board(pool, [accounts[0], stale], summary=True)
        assert summary["quota_gaps"]["cursor"] == ["stale"]
        assert summary["available"]["开发"] == {"grok": 80}
        rating = dict(agent="grok", model="m", session_id="demo", accepted=True, work="开发")
        assert tc.post(url + "/review", json=dict(rating, model="wrong"), **opts).status_code == 400
        assert tc.post(url + "/review", json=rating, **opts).status_code == 200
        assert (await ai_resources.board(pool, accounts))["suggestions"]["开发"]["id"] == "grok"
        assert tc.post(url + "/review", json=dict(rating, accepted=False), **opts).status_code == 200
        assert (await ai_resources.board(pool, accounts))["suggestions"]["开发"]["id"] == "cursor"
        snap["sampled_at"] = (now - timedelta(minutes=3)).isoformat()
        assert not any((await ai_resources.board(pool, accounts))["suggestions"].values())
        assert tc.post(url + "/review", json=rating, **opts).status_code == 400
