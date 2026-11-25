"""年轮 user_decision 必须带用户自己的字。

没有当轮逐字原话的目标同步、按钮结案、代办和转述，记成 agent_report，不把程序拼的句子或按钮名当成引文。
请求里已经有的原话原样进入 source_quote，并保持 user_decision。
已经写成用户决定的事实不被回填、不被改标成 user_decision 再写一次。年轮拒绝用 agent_report 取代它们时，旧条原样留下。
"""

from __future__ import annotations

import json
from datetime import date

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import connectors, goal_sync, nexts, portrait, server
from hakoniwa.auth import Principal
from hakoniwa import card_actions as actions
from hakoniwa.nenrin import NenrinClient, NenrinError
from hakoniwa.seal import Sealer

from fakes import FakeNenrin

TODAY = date(2026, 11, 13)
OWNER = Principal("owner", "test", frozenset({"read", "write", "sealed"}), via="dev")
SAID = "先把论文写完再看店铺"
GIST = "他大概是想先写论文"


def _client(settings, fake: FakeNenrin) -> NenrinClient:
    return NenrinClient(settings, transport=httpx.MockTransport(fake.handler))


def _env(settings, fake: FakeNenrin) -> actions.Env:
    return actions.Env(sealer=Sealer(settings.seal_key.get_secret_value()), nenrin=_client(settings, fake), loop=None, today=TODAY)


def _no_quote(w: dict) -> None:
    assert "source_quote" not in w or not str(w.get("source_quote") or "").strip()


class GuardNenrin:
    """和年轮一样：用户决定只能被另一条用户决定取代。"""

    def __init__(self):
        self.writes: list[dict] = []
        self.kinds: dict[int, str] = {}

    async def write_fact(self, **a):
        self.writes.append(a)
        sup = a.get("supersedes")
        if sup is not None and self.kinds.get(sup) == "user_decision" and a.get("source_kind") != "user_decision":
            raise RuntimeError("用户决定只能被用户决定取代")
        fid = 900 + len(self.writes)
        self.kinds[fid] = a.get("source_kind") or ""
        return {"fact": {"id": fid, "version": 1}}


@pytest.mark.asyncio(loop_scope="session")
async def test_goal_sync_without_quote_is_agent_report_and_leaves_old_decisions(pool, clean, settings):
    """网页上的目标没有当轮原话。新建记成 agent 报告；已经是用户决定的那条不被改标取代。"""
    fake = FakeNenrin()
    fake.known_projects.add("学习和目标")
    client = _client(settings, fake)
    async with pool.acquire() as c:
        gid = await c.fetchval(
            "INSERT INTO goals(title, created_by, sync_by, sync_state) VALUES ('跑完半马', 'owner:test', 'owner', 'pending') RETURNING id")
        assert await goal_sync.push(c, client, gid, TODAY.isoformat()) is True
        fresh = dict(fake.writes[-1])
        assert fresh["source_kind"] == "agent_report" and fresh["category"] == "decision"
        _no_quote(fresh)
        assert "用户的目标" in fresh["text"]

        fake.kinds[77] = "user_decision"
        old = await c.fetchval(
            """INSERT INTO goals(title, created_by, sync_by, sync_state, nenrin_fact, nenrin_version)
               VALUES ('旧的半马', 'owner:test', 'owner', 'pending', 77, 1) RETURNING id""")
        before = len(fake.writes)
        assert await goal_sync.push(c, client, old, TODAY.isoformat()) is False
        attempted = fake.writes[before:]
        assert attempted and all(w["source_kind"] == "agent_report" and w.get("supersedes") == 77 for w in attempted)
        assert all("source_quote" not in w for w in attempted)
        assert await c.fetchval("SELECT nenrin_fact FROM goals WHERE id=$1", old) == 77
        assert fake.kinds[77] == "user_decision"
        assert not any(w.get("source_kind") == "user_decision" for w in fake.writes)
    await client.aclose()


@pytest.mark.asyncio
async def test_nexts_close_program_text_is_not_a_user_decision(settings):
    """结案说明和按钮名是程序拼的，不能当原话；旧的用户决定结不掉时也不改标。"""
    fake = FakeNenrin()
    fake.known_projects.add("年轮")
    client = _client(settings, fake)
    fact = dict(fake.nexts[0])
    await nexts.close(client, fact, 1, TODAY, done="处理完了")
    w = fake.writes[-1]
    assert w["source_kind"] == "agent_report" and w["category"] == "verified"
    assert "source_quote" not in w
    assert w.get("source_quote") != "处理完了"
    assert "处理完了" in w["text"] and "用户在「人生」确认" in w["text"]

    other = dict(fake.nexts[1])
    await nexts.close(client, other, 1, TODAY, remaining="还剩：登记手机")
    rewritten = fake.writes[-1]
    assert rewritten["source_kind"] == "agent_report" and rewritten["text"] == "还剩：登记手机"
    assert "source_quote" not in rewritten

    fake.kinds[11] = "user_decision"
    with pytest.raises(nexts.NextError):
        await nexts.close(client, fact, 1, TODAY)
    assert fake.writes[-1]["source_kind"] == "agent_report" and fake.writes[-1]["supersedes"] == 11
    assert "source_quote" not in fake.writes[-1]
    assert fake.kinds[11] == "user_decision"
    assert not any(x.get("source_kind") == "user_decision" for x in fake.writes)
    await client.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_portrait_gist_is_not_user_decision_and_verbatim_quote_is_kept(pool, clean, settings):
    """理解始终是 agent_report；逐字原话作为证据保留，共享关闭可收回。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    nen = GuardNenrin()

    async def put(c, facet, quotes, text="最近心思在论文上"):
        return await c.fetchval(
            """INSERT INTO portrait_items(facet, text, quotes, status, share, seen_at, created_on)
               VALUES ($1,$2,$3,'confirmed',true,$4,$4) RETURNING id""",
            facet, sealer.seal(text), sealer.seal(json.dumps(quotes, ensure_ascii=False)), TODAY)

    async with pool.acquire() as c:
        gist_id = await put(c, "focus", [{"quote": GIST, "kind": "gist", "date": TODAY.isoformat()}])
        empty_id = await put(c, "state", [])
        mixed_id = await put(c, "drive", [
            {"quote": SAID, "kind": "said", "date": TODAY.isoformat()},
            {"quote": GIST, "kind": "gist", "date": TODAY.isoformat()},
        ])
        talk_id = await put(c, "want", [{"quote": "想亲手把播放器做完", "kind": "talk", "date": TODAY.isoformat()}])
        r = await portrait.sync_shared(c, sealer, nen, TODAY)
        assert r["errors"] == [] and set(r["written"]) == {gist_id, empty_id, mixed_id, talk_id}
        by_slot = {w["slot"]["slot"]: w for w in nen.writes}
        gist, empty = by_slot["user.current_focus"], by_slot["user.state"]
        assert gist["source_kind"] == "agent_report" and "source_quote" not in gist and gist.get("source_quote") != GIST
        assert empty["source_kind"] == "agent_report" and "source_quote" not in empty
        mixed = by_slot["user.drive"]
        assert mixed["source_kind"] == "agent_report" and mixed["source_quote"] == SAID
        assert mixed["source_quote"] != GIST
        assert by_slot["user.want"]["source_kind"] == "agent_report"
        assert by_slot["user.want"]["source_quote"] == "想亲手把播放器做完"

        await portrait.set_share(c, sealer, gist_id, False)
        gone = await portrait.sync_shared(c, sealer, nen, TODAY)
        assert gone["withdrawn"] == [gist_id] and gone["errors"] == []
        back = nen.writes[-1]
        assert back["source_kind"] == "agent_report" and "source_quote" not in back
        assert "用户已收回" in back["text"] and back.get("source_quote") != back["text"]

        await portrait.set_share(c, sealer, mixed_id, False)
        kept = await portrait.sync_shared(c, sealer, nen, TODAY)
        assert kept["withdrawn"] == [mixed_id] and kept["errors"] == []
        assert await c.fetchval("SELECT nenrin_fact FROM portrait_items WHERE id=$1", mixed_id) is None
        assert nen.writes[-1]["source_kind"] == "agent_report" and "source_quote" not in nen.writes[-1]
        assert talk_id in r["written"]


@pytest.mark.asyncio(loop_scope="session")
async def test_understanding_correct_passes_request_text_as_source_quote(pool, clean, settings, monkeypatch):
    """身份层纠正的 text 就是用户自己的字，原样进入引文；别的旧决定不动。"""
    fake = FakeNenrin()
    fake.enforce_quote = True
    words = "先用中文。\n代码留着。" + ("甲" * 300)
    assert 300 < len(words) <= 600
    fake.identity = [{"id": 971, "text": "回答语言：用户要求始终用中文回答。", "evidence_date": "2026-10-31", "version": 1}]
    fake.known_projects.add("用户画像与偏好")
    fake.profile = [{"id": 971, "version": 1, "project": "用户画像与偏好", "category": "decision",
                     "text": "回答语言：用户要求始终用中文回答。"}]
    fake.kinds[971] = "user_decision"
    fake.kinds[5000] = "user_decision"
    real = NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        r = tc.post("/api/understanding/identity/971", json={"text": words, "version": 1})
        assert r.status_code == 200, r.text
    mine = [w for w in fake.writes if w.get("supersedes") == 971]
    assert len(mine) == 1
    w = mine[0]
    assert w["source_kind"] == "user_decision" and w["source_quote"] == words[:300] and w["text"] == words
    assert w["source_quote"] != f"需求说明：{words}"
    assert all(x.get("supersedes") != 5000 for x in fake.writes)
    assert fake.kinds[5000] == "user_decision"


@pytest.mark.asyncio
async def test_nenrin_fact_owner_without_verified_quote_is_agent_report(settings):
    """回答路径对得上的原话保留；本人点采纳但没有可核对原话的，不标用户决定。"""
    fake = FakeNenrin()
    env = _env(settings, fake)
    answered = actions.parse({"type": "nenrin_fact", "project": "年轮", "category": "decision", "text": "决定采用方案甲",
                               "source_kind": "user_decision", "source_quote": "选方案甲"})
    await actions.execute(object(), env, answered, actions.BUTLER, ref="ans", said=True, answered_quote="选方案甲")
    assert fake.writes[-1]["source_kind"] == "user_decision" and fake.writes[-1]["source_quote"] == "选方案甲"

    owner = actions.parse({"type": "nenrin_fact", "project": "年轮", "category": "decision", "text": "决定采用方案甲",
                            "source_kind": "user_decision", "source_quote": "选方案甲"})
    await actions.execute(object(), env, owner, OWNER, ref="btn")
    button = fake.writes[-1]
    assert button["source_kind"] == "agent_report" and "source_quote" not in button
    assert button.get("source_quote") != "选方案甲"

    constraint = actions.parse({"type": "nenrin_fact", "project": "年轮", "category": "constraint", "text": "先不要做海外"})
    await actions.execute(object(), env, constraint, OWNER, ref="con")
    assert fake.writes[-1]["source_kind"] == "agent_report" and "source_quote" not in fake.writes[-1]
    await env.nenrin.aclose()


@pytest.mark.asyncio
async def test_write_facts_owner_accept_drops_model_quote(settings):
    """decision 只能走建议。本人点采纳时，模型填的引文对不上本轮原话，不标用户决定。"""
    parsed = actions.parse({"type": "write_facts", "facts": [
        {"project": "年轮", "category": "decision", "text": "先停海外市场", "source_quote": "海外这个先停"},
        {"project": "年轮", "category": "constraint", "text": "不要自动部署", "source_quote": "先别自动部署"},
        {"project": "年轮", "category": "constraint", "text": "空白引文", "source_quote": "   "},
        {"project": "年轮", "category": "decision", "text": "没有原话的决定"},
    ]})
    assert parsed["facts"][0]["source_quote"] == "海外这个先停"
    assert parsed["facts"][1]["source_quote"] == "先别自动部署"
    assert "source_quote" not in parsed["facts"][2] and "source_quote" not in parsed["facts"][3]

    fake = FakeNenrin()
    env = _env(settings, fake)
    await actions.execute(object(), env, parsed, OWNER, ref="facts")
    assert len(fake.writes) == 4
    for w in fake.writes:
        assert w["source_kind"] == "agent_report" and "source_quote" not in w
    assert all(w.get("source_quote") not in ("海外这个先停", "先别自动部署") for w in fake.writes)
    assert not any(w.get("source_kind") == "user_decision" for w in fake.writes)
    await env.nenrin.aclose()


@pytest.mark.asyncio
async def test_close_nexts_owner_confirmation_text_is_agent_report(settings):
    """「用户确认 / 用户决定」是程序拼的，本人点结案也不当成原话。"""
    fake = FakeNenrin()
    fake.known_projects.add("年轮")
    env = _env(settings, fake)
    text, skipped, _reopen = await actions.close_nexts(env, [
        {"id": 11, "version": 1, "outcome": "done", "text": "用户确认"},
        {"id": 12, "version": 1, "outcome": "drop", "text": "用户决定"},
    ], OWNER)
    assert skipped == [] and "做完了" in text
    assert len(fake.writes) == 2
    for w in fake.writes:
        assert w["source_kind"] == "agent_report" and "source_quote" not in w
    assert "用户确认" in fake.writes[0]["text"] and fake.writes[0].get("source_quote") != "用户确认"
    assert "用户决定" in fake.writes[1]["text"] and fake.writes[1].get("source_quote") != "用户决定"
    await env.nenrin.aclose()


@pytest.mark.asyncio
async def test_reopen_stays_agent_report_when_old_decision_cannot_be_superseded(settings):
    """撤结案不改标成 user_decision。旧结案若是用户决定，这次撤不回，留给以后有真实原话再处理。"""
    fake = FakeNenrin()
    fake.known_projects.add("年轮")
    fake.kinds[77] = "user_decision"
    env = _env(settings, fake)
    undo = {"type": "nenrin_reopen", "items": [
        {"closure": 77, "version": 1, "project": "年轮", "text": "待用户：确认域名到期", "orig": 11}]}
    with pytest.raises(actions.ActionError, match="年轮没收"):
        await actions.apply_undo(object(), env, undo)
    assert len(fake.writes) == 1
    assert fake.writes[0]["source_kind"] == "agent_report" and "source_quote" not in fake.writes[0]
    assert fake.writes[0]["supersedes"] == 77
    assert fake.kinds[77] == "user_decision"
    await env.nenrin.aclose()


@pytest.mark.asyncio
async def test_account_update_does_not_quote_the_synthesized_sentence(settings):
    """资源页拼接的「人生资源页更新…」不是原话。请求里另有逐字原话才标用户决定。"""
    fake = FakeNenrin()
    client = _client(settings, fake)
    fake.kinds[1] = "user_decision"
    forged = "「人生」资源页更新 ChatGPT Team 下次续费/到期日：2026-12-16"
    with pytest.raises(NenrinError, match="用户决定"):
        await connectors.update_nenrin_account(client, "ChatGPT Team", {"renews_on": "2026-12-16", "source_quote": forged}, TODAY)
    assert fake.writes[-1]["supersedes"] == 1 and fake.writes[-1]["source_kind"] == "agent_report"
    assert "source_quote" not in fake.writes[-1] and fake.writes[-1].get("source_quote") != forged
    assert fake.kinds[1] == "user_decision"
    assert not any(w.get("source_kind") == "user_decision" for w in fake.writes)

    fake.writes.clear()
    out = await connectors.update_nenrin_account(
        client, "ChatGPT Team", {"cost": "30 USD/月", "source_quote": "改成三十美元，别按二十五"}, TODAY)
    assert out["updated"][0]["field"] == "cost"
    w = fake.writes[-1]
    assert w["supersedes"] == 1 and w["source_kind"] == "user_decision" and w["source_quote"] == "改成三十美元，别按二十五"
    assert "资源页更新" not in w["source_quote"]
    await client.aclose()
