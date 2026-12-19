"""项目总管（第三版第 2 块）：人话状态的黑话拦截、巡检自动销账和转开发、页面接口的固定形状。"""

from __future__ import annotations

import json
import time as _time
from datetime import date, datetime, time, timedelta

import httpx
import pytest
from pydantic import SecretStr
from starlette.testclient import TestClient

from hakoniwa import nenrin, pm, server
from hakoniwa.auth import create_key
from types import SimpleNamespace
from hakoniwa import card_actions as actions, chat_bridge_runtime as jobs, nijika_mcp
from hakoniwa.brain import schedule
from hakoniwa.brain.llm import save_config
from hakoniwa.seal import Sealer

from fakes import NEXTS, PROJECTS, FakeHub, FakeNenrin
from test_butler import TODAY, TZ, FakeLLM, make_brain

CLEAN = {"stage_summary": "域名续期已经办完，页面也上线了，剩下一件事等你拿主意。",
         "recent_progress": ["域名续期办完了", "新页面上线了"], "pending_decisions": ["要不要把老域名也一起续上"]}
VERIFIED = {"id": 20, "version": 1, "project": "年轮", "category": "verified", "text": "2026-11-06 域名已续期，线上验证通过（提交 3f9a2c1b）", "evidence_date": "2026-11-06",
            "source_kind": "agent_report", "created_by": "cursor", "created_at": "2026-11-06T00:00:00+00:00", "expires_at": None, "durability": "dated"}


def _fake(**kw) -> FakeNenrin:
    fake = FakeNenrin(projects=kw.get("projects"), nexts=[*NEXTS, VERIFIED])
    fake.known_projects.add("年轮")
    return fake


async def _clear(pool) -> None:
    async with pool.acquire() as c:
        await c.execute("TRUNCATE project_digests")
        await c.execute("DELETE FROM hands WHERE id LIKE 'dev-%'")


# ---------- W3-6：取消黑话/URL/文件名硬拒，只校验结构与宽上限（不要库） ----------

@pytest.mark.parametrize("text", [
    "这件事见 ref",
    "已合并，提交 3f9a2c1b 上线",
    "改了 server.py 和 app.js 里的判断",
    "跑一下 hk_pulse 看看",
    "线上服务探针在线率 93%",
    "看 https://example.com 就行",
    "用 `ls` 查一下，详见 https://nenrin.example.com",
])
def test_pm_problems_allows_factual_refs_urls_and_filenames(text):
    for args in ((text, [], []), ("现状一句话", [text], []), ("现状一句话", [], [text])):
        assert pm.pm_problems(*args) == [], args


def test_pm_problems_enforces_structure_and_relaxed_limits():
    assert pm.pm_problems(**CLEAN) == []
    assert pm.pm_problems("核心流程跑通了，下周起试运行。", [], []) == []             # 进展、待定可以都是空
    assert pm.pm_problems("字" * pm.STAGE_MAX, ["字" * pm.ITEM_MAX] * pm.PROGRESS_MAX, ["字" * pm.ITEM_MAX] * pm.PENDING_MAX) == []
    found = pm.pm_problems("字" * (pm.STAGE_MAX + 1), ["字" * (pm.ITEM_MAX + 1)] + ["好"] * pm.PROGRESS_MAX, ["字" * (pm.ITEM_MAX + 1)] + ["好"] * pm.PENDING_MAX)
    assert any(f"现状 {pm.STAGE_MAX + 1} 字" in f for f in found)
    assert any(f"第 1 件进展 {pm.ITEM_MAX + 1} 字" in f for f in found)
    assert any(f"第 1 件待定的事 {pm.ITEM_MAX + 1} 字" in f for f in found)
    assert any(f"最多 {pm.PROGRESS_MAX} 件" in f for f in found) and any(f"最多 {pm.PENDING_MAX} 件" in f for f in found)
    assert pm.pm_problems("", [], []) and pm.pm_problems("好", [""], [])
    assert pm.pm_problems("好", "不是列表", []) and pm.pm_problems("好", [1], [])
    assert pm.pm_problems("2026-11-11 上线了新版本 v1.2", [], []) == []
    assert "evidence" in pm.pm_advice(["x"])


def test_clean_evidence_shape():
    assert pm.clean_evidence(None) == [] and pm.clean_evidence([]) == []
    assert pm.clean_evidence([{"label": "年轮", "text": "#20 已验证"}]) == [{"label": "年轮", "text": "#20 已验证"}]
    assert pm.clean_evidence([{"label": "", "text": "x"}]) is None and pm.clean_evidence("x") is None and pm.clean_evidence(["x"]) is None


# ---------- 页面的形状（不要库） ----------

def _digest(**kw) -> dict:
    return {"project": "年轮", "status": "active", "private": False, "stage_summary": CLEAN["stage_summary"], "recent_progress": CLEAN["recent_progress"],
            "pending_decisions": CLEAN["pending_decisions"], "raw_evidence": [{"label": "年轮", "text": "#20"}], "source_hash": "x",
            "digested_at": datetime(2026, 11, 8, 6, 30, tzinfo=TZ), "updated_at": datetime(2026, 11, 8, 6, 30, tzinfo=TZ)} | kw


CARD_KEYS = {"name", "status", "private", "days_quiet", "stage_summary", "recent_progress", "pending_decisions", "digested_at", "raw_evidence_count"}


def test_list_groups_projects_and_never_leaks_raw_nexts_or_jargon():
    raw = [*PROJECTS, {"name": "停掉的副业", "status": "paused", "kind": "work", "private": False, "summary": "编号 #99 的旧账", "facts": 4, "latest": "2026-10-01"}]
    raw = [dict(p, latest=(TODAY - timedelta(days=3)).isoformat()) if p["name"] == "年轮" else p for p in raw]
    out = pm.build_list(raw, {"年轮": _digest()}, TODAY)
    assert set(out) == {"active", "paused", "archived_count"} and out["archived_count"] == 1
    assert [c["name"] for c in out["active"]] == ["年轮", "旧项目"]                  # 有要拿主意的事的排前面；画像和归档不在里面
    assert [c["name"] for c in out["paused"]] == ["停掉的副业"]
    for c in (*out["active"], *out["paused"]):
        assert set(c) == CARD_KEYS
    a, old, paused = out["active"][0], out["active"][1], out["paused"][0]
    assert a["stage_summary"] == CLEAN["stage_summary"] and a["recent_progress"] == CLEAN["recent_progress"] and a["raw_evidence_count"] == 1 and a["days_quiet"] == 3
    assert a["digested_at"] == "2026-11-08T06:30:00+09:00"
    assert old["stage_summary"] == pm.PENDING_COPY and old["recent_progress"] == [] and old["pending_decisions"] == [] and old["digested_at"] is None
    assert paused["stage_summary"] == "编号 #99 的旧账"                             # W3-6：读时不再按黑话规则抹掉项目简介
    blob = json.dumps(out, ensure_ascii=False)
    assert "待用户" not in blob and "确认域名到期" not in blob                      # 年轮待办原文仍只进后台材料，不直接拼进列表卡片


def test_view_preserves_stored_summary_and_private_still_needs_sealed():
    factual = _digest(stage_summary="已上线 https://example.com，见 ref 和 server.py")
    c = pm.view_of({"name": "年轮", "status": "active", "private": False, "summary": "", "days_quiet": 1}, "年轮", factual)
    assert c["stage_summary"] == factual["stage_summary"] and c["recent_progress"] == CLEAN["recent_progress"]
    p = {"name": "年轮", "status": "active", "private": True, "summary": "", "days_quiet": 1}
    assert pm.view_of(p, "年轮", _digest(), sealed_ok=False)["stage_summary"] == pm.PRIVATE_COPY
    assert pm.view_of(p, "年轮", _digest(), sealed_ok=True)["stage_summary"] == CLEAN["stage_summary"]


def test_list_falls_back_to_digests_when_nenrin_is_unreachable():
    out = pm.build_list([], {"年轮": _digest(), "老项目": _digest(project="老项目", status="paused"), "没了": _digest(project="没了", status="archived")}, TODAY)
    assert [c["name"] for c in out["active"]] == ["年轮"] and [c["name"] for c in out["paused"]] == ["老项目"] and out["archived_count"] == 0


def test_unreachable_nenrin_fallback_keeps_the_private_mask_from_the_stored_flag():
    old = {"年轮": _digest(), "私密项目": _digest(project="私密项目", private=True)}
    out = pm.build_list([], old, TODAY, sealed_ok=False)
    by = {c["name"]: c for c in out["active"]}
    assert by["私密项目"]["private"] is True and by["私密项目"]["stage_summary"] == pm.PRIVATE_COPY and by["私密项目"]["pending_decisions"] == []
    assert by["年轮"]["stage_summary"] == CLEAN["stage_summary"]
    assert pm.build_list([], old, TODAY, sealed_ok=True)["active"][1]["stage_summary"] == CLEAN["stage_summary"]


def test_pm_is_scheduled_once_a_day():
    assert "pm" in jobs.SCHEDULED and jobs.JOBS["pm"].label == "项目总管巡检"
    at = lambda h, m=0: datetime.combine(TODAY, time(h, m), TZ)  # noqa: E731
    assert [schedule.slot("pm", at(*x)) for x in ((6, 0), (6, 30), (7, 59), (8, 5), (12,), (14, 0), (14, 59), (15, 0), (21, 35), (22, 40))] == \
        [None, "2026-11-08", "2026-11-08", None, None, "2026-11-08", "2026-11-08", None, None, None]      # 早报、虹夏调度的时段里不跑


# ---------- 巡检的材料包 ----------

@pytest.mark.asyncio(loop_scope="session")
async def test_pack_overview_flags_stale_projects_and_reports_dev_hand(pool, clean, settings):
    await _clear(pool)
    brain, fake = await make_brain(pool, settings, FakeLLM(), fake=_fake())
    now = datetime.combine(TODAY, time(8, 5), TZ)
    async with pool.acquire() as c:
        o = await pm.pack(c, brain.env(), now)
    rows = {r["name"]: r for r in o["projects"]}
    assert set(rows) == {"年轮", "旧项目"} and all(r["needs_refresh"] for r in rows.values())    # 没整理过的都要做；画像和归档不进来
    assert rows["年轮"]["nexts"] == 2 and rows["年轮"]["waiting"] == 1 and rows["年轮"]["verified_recent"] == 1
    # t3-wsl 退役后，能力表里不再有接好的 worktree_dev；开发改走 Kettu。
    assert "没有接好的 worktree_dev" in o["dev_dispatch"] and "kettu-studio" in o["dev_dispatch"]
    nexts, verified = await pm.project_material(brain.nenrin, "年轮", TODAY)
    async with pool.acquire() as c:
        await pm.write_digest(c, "年轮", "active", CLEAN["stage_summary"], CLEAN["recent_progress"], CLEAN["pending_decisions"], [], pm.source_hash(nexts, verified))
        await c.execute("UPDATE project_digests SET digested_at=$1", now)           # 库里的时间是真实时钟，测试里钉成测试时钟
        o2 = await pm.pack(c, brain.env(), now)
        assert {r["name"]: r["needs_refresh"] for r in o2["projects"]} == {"年轮": False, "旧项目": True}      # 材料没变且刚整理过：不用重做
        o3 = await pm.pack(c, brain.env(), now + timedelta(days=4))
        assert all(r["needs_refresh"] for r in o3["projects"])                                           # 超过三天也要重做
        prev_enabled = [r["id"] for r in await c.fetch("SELECT id FROM hands WHERE enabled=true")]
        await c.execute("UPDATE hands SET enabled=false")
        try:
            o_no_dev = await pm.pack(c, brain.env(), now)
            assert "没有接好的 worktree_dev" in o_no_dev["dev_dispatch"]
        finally:
            if prev_enabled:
                await c.execute("UPDATE hands SET enabled=true WHERE id = ANY($1::text[])", prev_enabled)
        one = await pm.pack(c, brain.env(), now, "年轮")
        bad = await pm.pack(c, brain.env(), now, "不存在")
    assert one["ok"] and [n["id"] for n in one["nexts"]] == [11, 12] and [v["id"] for v in one["verified"]] == [20]
    assert one["digest_now"]["stage_summary"] == CLEAN["stage_summary"] and one["dispatches"] == []
    assert not bad["ok"]


@pytest.mark.asyncio(loop_scope="session")
async def test_pm_close_nexts_direct_record_allowed_after_unbind(pool, clean, settings):
    """Wave B 解绑后：close_nexts（含 done / drop）自带撤销回执，pm 可经 record 直接结案过期待办，不再硬拦截。"""
    await _clear(pool)
    brain, fake = await make_brain(pool, settings, FakeLLM(), fake=_fake())
    env = brain.env()
    st = SimpleNamespace(pool=pool, sealer=env.sealer, settings=settings, brain=SimpleNamespace(env=lambda: env))
    out = await nijika_mcp._mcp_record(
        st, key="pm:close:drop", kind="结案", title="把旧待办销账",
        action={"type": "close_nexts", "items": [{"id": 12, "version": 1, "outcome": "drop", "text": "不用做了"}]},
    )
    assert out["ok"] and len(fake.writes) == 1
    assert actions.direct_allowed(actions.parse({"type": "close_nexts", "items": [{"id": 11, "version": 1, "outcome": "done", "text": "做完了"}]}), False) is None


# ---------- 页面接口 ----------

@pytest.fixture
def wired(monkeypatch):
    fake, hub = _fake(projects=[*PROJECTS, {"name": "私密项目", "status": "active", "kind": "work", "private": True, "summary": "", "facts": 1, "latest": "2026-11-07"},
                                {"name": "停掉的副业", "status": "paused", "kind": "work", "private": False, "summary": "", "facts": 4, "latest": "2026-10-01"}]), FakeHub()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    return fake, hub


@pytest.mark.asyncio(loop_scope="session")
async def test_pm_api_contract_shape_auth_and_backstage(pool, clean, settings, wired):
    await _clear(pool)
    fake, _ = wired
    fake.known_projects.update({"私密项目", "停掉的副业"})
    async with pool.acquire() as c:
        reader = await create_key(c, "reader", ["read"])
        sealed = await create_key(c, "sealed-reader", ["read", "sealed"])
        writer = await create_key(c, "writer", ["read", "write", "sealed"])
        await pm.write_digest(c, "年轮", "active", CLEAN["stage_summary"], CLEAN["recent_progress"], CLEAN["pending_decisions"],
                              [{"label": "年轮", "text": "待办记录 → 事实记录"}], "h")
        await pm.write_digest(c, "私密项目", "active", "这个项目的私人进展在这里。", ["一件私人的事办完了"], [], [], "h")
    s = settings.model_copy(update={"dev_owner": True, "watch_interval_seconds": 3600})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        r = tc.get("/api/pm/projects")
        assert r.status_code == 200, r.text
        j = r.json()
        assert set(j) == {"active", "paused", "archived_count"} and j["archived_count"] == 1
        assert [c["name"] for c in j["active"]] == ["年轮", "私密项目", "旧项目"] and [c["name"] for c in j["paused"]] == ["停掉的副业"]
        for c in (*j["active"], *j["paused"]):
            assert set(c) == CARD_KEYS
        top = j["active"][0]
        assert top == {"name": "年轮", "status": "active", "private": False, "days_quiet": (server.today() - date.fromisoformat(next(p["latest"] for p in PROJECTS if p["name"] == "年轮"))).days, "stage_summary": CLEAN["stage_summary"],
                       "recent_progress": CLEAN["recent_progress"], "pending_decisions": CLEAN["pending_decisions"],
                       "digested_at": top["digested_at"], "raw_evidence_count": 1}
        assert j["active"][2]["stage_summary"] == pm.PENDING_COPY and j["active"][2]["digested_at"] is None   # 还没消化过：干净兜底
        blob = json.dumps(j, ensure_ascii=False)
        assert "确认域名到期" not in blob and "待用户" not in blob and "#" not in blob

        d = tc.get("/api/pm/projects/年轮").json()
        assert {k: d[k] for k in CARD_KEYS} == top and set(d) == CARD_KEYS | {"backstage"}
        assert set(d["backstage"]) == {"raw_evidence", "raw_nexts", "services"}
        assert d["backstage"]["raw_evidence"] == [{"label": "年轮", "text": "待办记录 → 事实记录"}]
        assert [n["id"] for n in d["backstage"]["raw_nexts"]] == [11, 12] and "确认域名到期" in d["backstage"]["raw_nexts"][0]["text"]     # 原文只在折叠区
        assert [x["name"] for x in d["backstage"]["services"]] == ["年轮"] and d["backstage"]["services"][0]["endpoints"] == ["nenrin.example.com"]
        assert tc.get("/api/pm/projects/没有这个项目").status_code == 404

        # 权限：读要登录；私有项目要 sealed；推进只有本人
        assert tc.get("/api/pm/projects", headers={"Authorization": "Bearer bad"}).status_code == 401
        masked = tc.get("/api/pm/projects", headers={"Authorization": f"Bearer {reader}"}).json()
        priv = next(c for c in masked["active"] if c["name"] == "私密项目")
        assert priv["stage_summary"] == pm.PRIVATE_COPY and priv["recent_progress"] == [] and priv["private"] is True
        det = tc.get("/api/pm/projects/私密项目", headers={"Authorization": f"Bearer {reader}"}).json()
        assert det["stage_summary"] == pm.PRIVATE_COPY and det["backstage"] == {"raw_evidence": [], "raw_nexts": [], "services": []}
        shown = tc.get("/api/pm/projects", headers={"Authorization": f"Bearer {sealed}"}).json()
        assert next(c for c in shown["active"] if c["name"] == "私密项目")["stage_summary"] == "这个项目的私人进展在这里。"
        h = {"Origin": settings.origin}
        assert tc.post("/api/pm/projects/年轮/advance", headers=h | {"Authorization": f"Bearer {writer}"}).status_code == 403   # key 再大也不行
        assert tc.get("/api/pm/projects/年轮/advance").status_code == 405


@pytest.mark.asyncio(loop_scope="session")
async def test_pm_api_advance_starts_a_pm_run_for_that_project_only(pool, clean, settings, wired, monkeypatch):
    await _clear(pool)
    async with pool.acquire() as c:
        await save_config(c, Sealer(settings.seal_key.get_secret_value()), {"api_key": "sk-test-1234", "model_deep": "m-deep", "model_fast": "m-fast", "enabled": True}, "owner:test")
    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "watch_interval_seconds": 3600})), client=("127.0.0.1", 5000)) as tc:
        assert tc.post("/api/pm/projects/不存在/advance", headers=h).status_code == 404
        assert tc.post("/api/pm/projects/归档·历史/advance", headers=h).status_code == 404            # 归档的不推进
        r = tc.post("/api/pm/projects/年轮/advance", headers=h)
        assert r.status_code == 200, r.text
        run_id = r.json()["run"]
        assert r.json()["project"] == "年轮"
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT job FROM butler_runs WHERE id=$1", run_id) == "pm"
        assert await c.fetchval("SELECT count(*) FROM audit_log WHERE action='pm_advance'") == 1
        raw = await c.fetchval("SELECT content FROM nijika_inbox WHERE run_id=$1", run_id)
        assert "年轮" in Sealer(settings.seal_key.get_secret_value()).open(raw or "")


@pytest.mark.asyncio(loop_scope="session")
async def test_pm_api_when_nenrin_is_down_degrades_cleanly(pool, clean, settings, monkeypatch):
    """年轮连不上：读接口退回已消化的几行（私有的照样遮蔽），推进回 502 和一句人话，不是 500。"""
    await _clear(pool)

    def down(req):
        raise httpx.ConnectError("refused", request=req)
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(down)))
    async with pool.acquire() as c:
        reader = await create_key(c, "reader", ["read"])
        await pm.write_digest(c, "年轮", "active", CLEAN["stage_summary"], [], [], [], "h")
        await pm.write_digest(c, "私密项目", "active", "私人的进展。", [], [], [], "h", private=True)
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "watch_interval_seconds": 3600})), client=("127.0.0.1", 5000)) as tc:
        r = tc.get("/api/pm/projects", headers={"Authorization": f"Bearer {reader}"})
        assert r.status_code == 200, r.text
        by = {c["name"]: c for c in r.json()["active"]}
        assert by["年轮"]["stage_summary"] == CLEAN["stage_summary"] and by["私密项目"]["stage_summary"] == pm.PRIVATE_COPY
        det = tc.get("/api/pm/projects/私密项目", headers={"Authorization": f"Bearer {reader}"})
        assert det.status_code == 200 and det.json()["stage_summary"] == pm.PRIVATE_COPY and det.json()["backstage"]["raw_evidence"] == []
        adv = tc.post("/api/pm/projects/年轮/advance", headers={"Origin": settings.origin})
        assert adv.status_code == 502 and "年轮" in adv.json()["detail"]


@pytest.mark.asyncio(loop_scope="session")
async def test_pm_hakoniwa_and_legacy_alife_project_rename_compatibility(pool, clean, settings, monkeypatch):
    """年轮项目从「人生」切到「箱庭」前后：双向兼容读取、优先展示「箱庭」、写入「箱庭」时原子清理旧「人生」行。"""
    await _clear(pool)
    fake = FakeNenrin(
        projects=[{"name": "人生", "status": "active", "active_facts": 8, "open_next": 1}],
        nexts=[
            {"id": 501, "version": 1, "project": "人生", "category": "next", "text": "旧项目名下的待办", "evidence_date": "2026-11-10",
             "source_kind": "user_decision", "created_by": "owner", "created_at": "2026-11-10T00:00:00+00:00", "expires_at": None, "durability": "dated"},
            {"id": 502, "version": 1, "project": "箱庭", "category": "verified", "text": "2026-11-11 箱庭侧新验证事实", "evidence_date": "2026-11-11",
             "source_kind": "agent_report", "created_by": "codex", "created_at": "2026-11-11T00:00:00+00:00", "expires_at": None, "durability": "dated"},
        ],
    )
    fake.known_projects.add("人生")
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))

    async with pool.acquire() as c:
        await pm.write_digest(c, "人生", "active", "旧名时期写下的阶段摘要。", [], [], [], "h-old")
        assert await c.fetchval("SELECT count(*) FROM project_digests WHERE project='人生'") == 1
        await pm.write_digest(c, "箱庭", "active", CLEAN["stage_summary"], [], [], [], "h-new")
        assert await c.fetchval("SELECT count(*) FROM project_digests WHERE project='人生'") == 0
        assert await c.fetchval("SELECT stage_summary FROM project_digests WHERE project='箱庭'") == CLEAN["stage_summary"]

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "watch_interval_seconds": 3600})), client=("127.0.0.1", 5000)) as tc:
        lst = tc.get("/api/pm/projects").json()["active"]
        names = [x["name"] for x in lst]
        assert "箱庭" in names and "人生" not in names
        d1 = tc.get("/api/pm/projects/箱庭")
        d2 = tc.get("/api/pm/projects/人生")
        assert d1.status_code == 200 and d2.status_code == 200
        assert d1.json()["name"] == "箱庭" and d2.json()["name"] == "箱庭"
        assert d1.json()["stage_summary"] == CLEAN["stage_summary"]


@pytest.mark.asyncio(loop_scope="session")
async def test_pack_includes_recent_decisions_and_invalidates_digest_hash(pool, clean, settings):
    """项目巡检应把近 14 天 decision 纳入材料和指纹：外部写入新决定后 needs_refresh 翻真且单项目包可见。"""
    await _clear(pool)
    decision = {
        "id": 30, "version": 1, "project": "年轮", "category": "decision",
        "text": "2026-11-08 用户决定域名先续一年", "evidence_date": "2026-11-08",
        "source_kind": "user_decision", "created_by": "antigravity",
        "created_at": "2026-11-08T00:00:00+00:00", "expires_at": None, "durability": "until_changed",
    }
    fake = _fake()
    brain, _ = await make_brain(pool, settings, FakeLLM(), fake=fake)
    now = datetime.combine(TODAY, time(8, 5), TZ)
    nexts, verified = await pm.project_material(brain.nenrin, "年轮", TODAY)
    async with pool.acquire() as c:
        await pm.write_digest(c, "年轮", "active", CLEAN["stage_summary"], CLEAN["recent_progress"], CLEAN["pending_decisions"], [], pm.source_hash(nexts, verified))
        await c.execute("UPDATE project_digests SET digested_at=$1", now)
        o_before = await pm.pack(c, brain.env(), now)
        assert {r["name"]: r["needs_refresh"] for r in o_before["projects"]}["年轮"] is False
        fake.nexts = [*fake.nexts, decision]
        o_after = await pm.pack(c, brain.env(), now)
        row = next(r for r in o_after["projects"] if r["name"] == "年轮")
        assert row["needs_refresh"] is True and row["decisions_recent"] == 1
        detail = await pm.pack(c, brain.env(), now, project="年轮")
        assert [d["id"] for d in detail["decisions"]] == [30]
