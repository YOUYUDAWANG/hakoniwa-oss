"""场景 C：设置页纠正，次日用旧话题追问。隔离输入证据，不是模型回答。"""

import hashlib
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

from hakoniwa import (
    butler_http, chat_main, clock, context_builder, feedback, insight, native_memory, nijika_bridge, server,
)
from hakoniwa.seal import Sealer
from test_butler import FakeLLM, make_brain
from test_context_builder import _daemon
from test_insight import nenrin_client

OLD = (
    "水彩练习先铺普鲁士蓝冷底，每天一张，再逐步补天空、河面、街灯和行人。"
    "他打算把所有写生都整理成单页练习，在街角和车站观察天色，回家再用画笔还原当时的场景。"
    "每周末从其中挑出最满意的两张，按光线和颜色记下复盘，用以指导下一次练习。"
    "他想把新买的画具都试一遍，比较不同纸张、毛笔和水量的表现，按季节整理成册。"
    "遇到天气不好也会留出固定时间，找一张上回的画换个角度再画一次。"
    "希望完成这一年四季的练习后再开展其他项目。"
)
NOW = "水彩只是雨天偶尔画着玩，先用铅笔勾线，不想设每日任务。"
DAY = date(2026, 12, 12)
SHORT = "水彩练习先铺普鲁士蓝冷底"


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize(("old", "question", "drop", "recalled"), [
    pytest.param(OLD, "普鲁士蓝还照旧吗？", False, True, id="long-prior"),
    pytest.param(SHORT, "普鲁士蓝还照旧吗？", False, True, id="short-prior"),
    pytest.param(OLD, "中午公交票去哪里报销？", False, False, id="unrelated"),
    pytest.param(SHORT, "普鲁士蓝还照旧吗？", True, False, id="withdrawn"),
])
async def test_owner_revises_yesterday_then_rephrases(pool, clean, settings, monkeypatch, old, question, drop, recalled):
    sealer = Sealer(settings.seal_key.get_secret_value())
    monkeypatch.setattr(butler_http, "now", lambda: datetime(2026, 12, 12, 20, tzinfo=ZoneInfo("Asia/Tokyo")))
    async with pool.acquire() as c:
        await context_builder.set_mode(c, "inject")
        tid = await chat_main.ensure_main_thread(c, sealer)
        pid = await c.fetchval(
            """INSERT INTO portrait_items(facet,text,quotes,status,seen_at,created_on)
               VALUES ('want',$1,$2,'confirmed',$3,$3) RETURNING id""", sealer.seal(old), sealer.seal("[]"), DAY,
        )
    app = server.build_app(settings.model_copy(update={"dev_owner": True, "background_loops": False}))
    with TestClient(app, client=("127.0.0.1", 5000), headers={"Origin": settings.origin}) as tc:
        assert tc.post(f"/api/portrait/{pid}", json={"verdict": "correct", "words": NOW}).status_code == 200
        child, = tc.get("/api/portrait").json()["items"]
        assert child["text"] == NOW
        if drop:
            assert tc.post(f"/api/portrait/{child['id']}", json={"verdict": "drop"}).status_code == 200
            assert not tc.get("/api/portrait").json()["items"]

    next_day = DAY + timedelta(days=1)
    monkeypatch.setattr(clock, "today", lambda: next_day)
    gw = FakeLLM()
    brain, _ = await make_brain(pool, settings, gw, today=next_day)
    _, _, queued = await brain._begin_full(
        "ask", "owner", question, None, "fast",
        {"chat_thread_id": tid, "main_thread": True, "_caller_scopes": ["sealed"]},
    )
    task = (await nijika_bridge.poll_and_claim(pool, sealer, host="test", wait_sec=0, lane="chat"))["task"]
    assert task["task_id"] == queued and not gw.requests
    ctx = task["context"]
    prompt = _daemon().format_turn_prompt(kind="user_chat", job="ask", prompt=task["prompt"], context=ctx)
    if recalled:
        assert NOW in prompt and "不要沿用旧判断" in prompt
        assert ctx["portrait_refs"] == [f"portrait:{child['id']}"]
        item, = [i for i in ctx["memory_pack"]["items"] if i["domain"] == "portrait"]
        assert len(item["excerpt"]) <= 240
        if old == SHORT:
            assert f"旧判断「{SHORT}」" in item["excerpt"]
    else:
        assert NOW not in prompt and old not in prompt and not ctx.get("portrait_refs")
    async with pool.acquire() as c:
        pack, _ = await native_memory._build_synthesis_pack(c, sealer, None, next_day)
        responses = await feedback.portrait_corrections(c, sealer)
    docs = await insight.collect(pool, nenrin_client(settings), sealer)
    if drop:
        assert any("用户拒记" in line and NOW in line for line in pack.splitlines())
    positive = [line for line in pack.splitlines() if "用户拒记" not in line and NOW in line]
    assert {
        "synthesis": bool(positive),
        "feedback": any(r.get("his_correction") == NOW for r in responses),
        "compat": any(NOW in d["content"] for d in docs),
    } == dict.fromkeys(("synthesis", "feedback", "compat"), not drop)


@pytest.mark.asyncio(loop_scope="session")
async def test_later_change_does_not_revive_older_correction(pool, clean, settings):
    from hakoniwa import portrait

    sealer = Sealer(settings.seal_key.get_secret_value())
    latest = "换成速写，每周一次就好。"
    async with pool.acquire() as c:
        pid = await c.fetchval(
            """INSERT INTO portrait_items(facet,text,quotes,status,seen_at,created_on)
               VALUES ('want',$1,$2,'confirmed',$3,$3) RETURNING id""", sealer.seal(SHORT), sealer.seal("[]"), DAY,
        )
        first = await portrait.decide(c, sealer, pid, "correct", NOW, DAY, "owner")
        with pytest.raises(portrait.PortraitError):
            await portrait.decide(c, sealer, pid, "correct", "迟到操作", DAY, "owner")
        child = first["replaced_by"]
        await portrait.decide(c, sealer, child, "correct", latest, DAY, "owner")
        responses = await feedback.portrait_corrections(c, sealer)
        assert [r["his_correction"] for r in responses if "his_correction" in r] == [latest]
        # 旧版在两次纠正后生成的综合，否决指纹只有 id，可能仍把前一句列为本人说法。
        old_veto = hashlib.sha256(f"{pid},{child}".encode()).hexdigest()
        await c.execute(
            """INSERT INTO native_insights(id,kind,name,content_sealed,source_fingerprint)
               VALUES ('brief','brief','合成速写',$1,$2)""", sealer.seal(NOW), "legacy:" + old_veto,
        )
    assert await native_memory.read_brief(pool, sealer) == ""

    async def check_prompt(*args):
        assert "上一版正文" not in args[-1] and latest in args[-1]
        assert "本人说法：" + NOW not in args[-1]
        return latest

    result = await native_memory.synthesize(pool, sealer, None, check_prompt, "brief", today_d=DAY, force=True)
    assert result["ok"] and await native_memory.read_brief(pool, sealer) == latest
