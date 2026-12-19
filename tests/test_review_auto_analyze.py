"""每晚自动剖析当天的正事录音（2026-11-15 需求：「要，每晚剖析」）。模型是假的。"""

from __future__ import annotations

from datetime import date, datetime
import json
import re
from zoneinfo import ZoneInfo

import httpx
import pytest

from hakoniwa import review_hub, transcript_clean
from hakoniwa.brain import llm as brain_llm
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")
DAY = date(2026, 11, 14)
TALK = ("陈老师：下周三之前我把报价单发给你，你看完再定要不要合作，这个项目预算大概在两百万日元左右。\n"
        "我：好的，那我周四给你回复，顺便把我们这边的方案也整理一份发过去，确认一下交付的时间安排。\n"
        "陈老师：可以，另外合同的部分我这边需要法务再确认一下，大概要一周左右，到时候我们再开一次会。")
PROMISE = "下周三之前我把报价单发给你，你看完再定要不要合作，这个项目预算大概在两百万日元左右。"


def _llm(calls: list[int], *, fail: bool = False) -> httpx.MockTransport:
    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        if fail:
            return httpx.Response(503, json={"error": "down"})
        msgs = json.loads(req.content).get("messages") or []
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "【整场原始听写稿】" in joined:
            # V3 第 1 步：整场精读规划（标题 + 概览 + 纠错词典 + 话题分节）
            script = joined.split("【整场原始听写稿】", 1)[1]
            idxs = [int(m.group(1)) for m in re.finditer(r"^\[(\d+)\]", script, re.M)]
            lo, hi = (min(idxs), max(idxs)) if idxs else (0, 0)
            body = {
                "title": "和陈老师谈报价",
                "summary": "谈报价、合同和交付时间的安排",
                "participants": [
                    {"label": "我", "is_self": True, "clues": "本人"},
                    {"label": "陈老师", "is_self": False, "clues": "报价方"},
                ],
                "fixes": [{"heard": "报价单", "should": "報價單", "certain": True}, {"heard": "没出现过的词", "should": "x", "certain": True}],
                "sections": [{"from": lo, "to": hi, "kind": "topic", "keep": True, "title": "报价与合同安排"}],
            }
        elif "正式对话实录" in joined and "（以下为需要精洗输出的原始行）" in joined:
            # V3 第 2 步：分话题、拆好说话人的正式对话实录
            todo = joined.split("（以下为需要精洗输出的原始行）", 1)[1]
            entries = []
            for m in re.finditer(r"^\[(\d+)\] \(([^)]*)\) ([^：]+)：(.*)$", todo, re.M):
                idx = int(m.group(1))
                tm = m.group(2).strip()
                raw_spk = m.group(3).replace("[本人]", "").strip()
                txt = m.group(4).strip()
                entries.append({
                    "speaker": raw_spk or "说话人",
                    "is_self": "[本人]" in m.group(3) or raw_spk == "我",
                    "inferred": False,
                    "time": tm,
                    "idxs": [idx],
                    "text": txt + "。",
                })
            lo = entries[0]["idxs"][0] if entries else 0
            hi = entries[-1]["idxs"][-1] if entries else 0
            body = {"sections": [{"title": "报价与合同安排", "from": lo, "to": hi, "entries": entries}]}
        elif "【这一场的听写稿】" in joined:
            body = {"summary": "谈报价、合同和交付时间的安排", "fixes": [{"heard": "报价单", "should": "報價單"}, {"heard": "没出现过的词", "should": "x"}]}
        elif "【要整理的】" in joined:
            todo = joined.split("【要整理的】", 1)[1]
            text = "\n".join(f"[{m.group(1)}] {m.group(2).strip()}。" for m in re.finditer(r"^\[(\d+)\] [^：]*：(.*)$", todo, re.M))
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
                                             "usage": {"prompt_tokens": 10, "completion_tokens": 10}})
        elif "清洗" in joined or "usable_summary" in joined:
            idxs = sorted({int(m.group(1)) for m in re.finditer(r"\[(\d+)\]", joined)})
            body = {"usable_summary": "和陈老师谈报价与合同", "turns": [{"idx": i, "scene": "conversation", "keep": True, "reason": ""} for i in idxs]}
        else:
            body = {"title": "和陈老师谈报价", "conclusions": [{"text": "报价下周三前发来", "turn_idx": 0, "quote_anchor": PROMISE}],
                    "four_dimensions": {}, "promises": [{"direction": "对方答应的", "what": "下周三前发报价单", "due": "",
                                                        "speaker": "陈老师", "turn_idx": 0, "quote_anchor": PROMISE}],
                    "people_increments": []}
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(body, ensure_ascii=False)},
                                                      "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 10}})
    return httpx.MockTransport(handler)


async def _seed(conn, sealer: Sealer) -> None:
    await brain_llm.save_config(conn, sealer, {"kind": "openai", "base_url": "https://cpa.example.org/v1", "api_key": "sk-test",
                                               "model_deep": "m-deep", "model_fast": "m-fast", "enabled": True}, "owner")
    for cid, h, text in (("talk-1", 15, TALK), ("noise-1", 18, "嗯。")):
        await conn.execute(
            """INSERT INTO day_recordings (client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
               VALUES ($1, 'watch', $2, $3, $4, 'zh', $5, false, 'owner')""",
            cid, datetime(2026, 11, 14, h, 0, tzinfo=JST), datetime(2026, 11, 14, h, 20, tzinfo=JST), DAY, sealer.seal(text))


def test_only_runs_in_the_evening_and_early_morning() -> None:
    t = review_hub.auto_analyze_target
    assert t(datetime(2026, 11, 14, 15, 0, tzinfo=JST), JST) is None
    assert t(datetime(2026, 11, 14, 22, 30, tzinfo=JST), JST) == DAY
    assert t(datetime(2026, 11, 15, 2, 0, tzinfo=JST), JST) is None           # 凌晨还在用，不打扰
    assert t(datetime(2026, 11, 15, 4, 30, tzinfo=JST), JST) == DAY           # 一天结束后补前一天新录的


@pytest.mark.asyncio(loop_scope="session")
async def test_evening_run_analyzes_the_talk_once_and_skips_noise(pool, clean, settings) -> None:
    sealer = Sealer(settings.seal_key.get_secret_value())
    calls: list[int] = []
    async with pool.acquire() as conn:
        await _seed(conn, sealer)
        out = await review_hub.auto_analyze(conn, sealer, settings, datetime(2026, 11, 14, 22, 10, tzinfo=JST), llm_transport=_llm(calls))
        # V3 一场：整场精读规划 1 次 + 正式对话精洗 1 次 + 剖析 1 次 = 3 次（比旧版省 1 次调用）
        assert len(out["analyzed"]) == 1 and out["failed"] == [] and len(calls) == 3
        sessions = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        talk = next(s for s in sessions if s["session_kind"] != "noise")
        assert talk["analysis_source"] == "llm_verified" and talk["promise_count"] == 1
        # 剖析出的约定出现在一日复盘的收口里，等他点「记下」才入库
        snap = await review_hub.build_daily_review(conn, sealer, settings, on_d=DAY, today_d=DAY,
                                                   now_dt=datetime(2026, 11, 14, 22, 20, tzinfo=JST))
        assert any(a["payload"]["kind"] == "batch_promises" for a in snap["wrapup_actions"])
        assert await conn.fetchval("SELECT count(*) FROM promises") == 0
        again = await review_hub.auto_analyze(conn, sealer, settings, datetime(2026, 11, 14, 22, 20, tzinfo=JST), llm_transport=_llm(calls))
        assert again["analyzed"] == [] and len(calls) == 3                  # 剖析过的不再调模型


@pytest.mark.asyncio(loop_scope="session")
async def test_gives_up_after_three_failed_tries(pool, clean, settings) -> None:
    sealer = Sealer(settings.seal_key.get_secret_value())
    calls: list[int] = []
    async with pool.acquire() as conn:
        await _seed(conn, sealer)
        for minute in range(0, 50, 10):
            await review_hub.auto_analyze(conn, sealer, settings, datetime(2026, 11, 14, 22, minute, tzinfo=JST),
                                          llm_transport=_llm(calls, fail=True))
    assert 1 <= len(calls) <= 3 * 3 * 2  # 最多 3 次尝试 ×（清洗+剖析）× 客户端重试
    async with pool.acquire() as conn:
        tries = json.loads(await conn.fetchval("SELECT value FROM settings WHERE key = 'review.auto_analyze:2026-11-14'"))
    assert list(tries.values()) == [3]


@pytest.mark.asyncio(loop_scope="session")
async def test_whole_long_conversation_reaches_the_model(pool, clean, settings) -> None:
    """11-14 两场 567 句、868 句的对话，原来只发开头 75、中间 60、结尾 55 句（全文的 29% 和 15%）。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    lines = [f"{'陈老师' if i % 2 else '我'}：第{i}句，关于合同和报价我们再确认一下第{i}个细节。" for i in range(600)]
    sent: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        joined = "\n".join(str(m.get("content")) for m in json.loads(req.content)["messages"])
        sent.append(joined)
        if "【这一场的听写稿】" in joined:
            # 整理前先通读全场：一段摘要 + 听错词对照
            brief = {"summary": "谈报价、合同和交付时间的安排", "fixes": [{"heard": "报价单", "should": "報價單"}, {"heard": "没出现过的词", "should": "x"}]}
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(brief, ensure_ascii=False)},
                                                          "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 10}})
        if "【要整理的】" in joined:
            # 清洗后的整理稿：每行原样加个句号回去（格式是「[行号] 文字」，不是 JSON）
            todo = joined.split("【要整理的】", 1)[1]
            text = "\n".join(f"[{m.group(1)}] {m.group(2).strip()}。" for m in re.finditer(r"^\[(\d+)\] [^：]*：(.*)$", todo, re.M))
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
                                             "usage": {"prompt_tokens": 10, "completion_tokens": 10}})
        if "清洗" in joined or "usable_summary" in joined:
            body = {"usable_summary": "长对话", "turns": []}
        else:
            body = {}
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(body, ensure_ascii=False)},
                                                      "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    async with pool.acquire() as conn:
        await _seed(conn, sealer)
        await conn.execute(
            """INSERT INTO day_recordings (client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
               VALUES ('long-1', 'watch', $1, $2, $3, 'zh', $4, false, 'owner')""",
            datetime(2026, 11, 14, 19, 0, tzinfo=JST), datetime(2026, 11, 14, 20, 0, tzinfo=JST), DAY, sealer.seal("\n".join(lines)))
        sessions = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        long_id = next(s["id"] for s in sessions if s["start_time"] == "19:00")
        await review_hub.analyze_recording_session(conn, sealer, settings, long_id, llm_transport=httpx.MockTransport(handler))
    body = sent[-1]
    for i in (100, 200, 400, 520):          # 原来抽样会丢掉的位置
        assert f"第{i}句" in body, i


@pytest.mark.asyncio(loop_scope="session")
async def test_slow_analysis_answers_still_analyzing_then_finishes_in_background(pool, clean, settings, monkeypatch) -> None:
    """整场剖析一两分钟，经 Cloudflare 的请求 100 秒就断：接口先回「还在剖析」，后台跑完照常存下（2026-11-15）。"""
    import asyncio
    import time

    from starlette.testclient import TestClient

    from hakoniwa import server
    from test_review_module import OWNER_HEADERS, _setup_external_mocks

    _setup_external_mocks(monkeypatch)
    sealer = Sealer(settings.seal_key.get_secret_value())

    async def slow(req: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1.0)
        msgs = json.loads(req.content).get("messages") or []
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "【这一场的听写稿】" in joined:
            # 整理前先通读全场：一段摘要 + 听错词对照
            brief = {"summary": "谈报价、合同和交付时间的安排", "fixes": [{"heard": "报价单", "should": "報價單"}, {"heard": "没出现过的词", "should": "x"}]}
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(brief, ensure_ascii=False)},
                                                          "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 10}})
        if "【要整理的】" in joined:
            # 清洗后的整理稿：每行原样加个句号回去（格式是「[行号] 文字」，不是 JSON）
            todo = joined.split("【要整理的】", 1)[1]
            text = "\n".join(f"[{m.group(1)}] {m.group(2).strip()}。" for m in re.finditer(r"^\[(\d+)\] [^：]*：(.*)$", todo, re.M))
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
                                             "usage": {"prompt_tokens": 10, "completion_tokens": 10}})
        if "清洗" in joined or "usable_summary" in joined:
            body = {"usable_summary": "和陈老师谈报价", "turns": [{"idx": 0, "scene": "conversation", "keep": True, "reason": ""}]}
        else:
            body = {"title": "和陈老师谈报价", "conclusions": [{"text": "报价下周三前发来", "quote_anchor": PROMISE}],
                    "four_dimensions": {}, "promises": [], "people_increments": []}
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(body, ensure_ascii=False)},
                                                      "finish_reason": "stop"}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    async with pool.acquire() as conn:
        await _seed(conn, sealer)
        sessions = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        sid = next(x["id"] for x in sessions if x["session_kind"] != "noise")

    monkeypatch.setattr(review_hub, "ANALYZE_WAIT_S", 0.05)
    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(slow), raising=False)
    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        hdrs = {**OWNER_HEADERS, "Origin": s.origin}
        r = tc.post(f"/api/space/review/sessions/{sid}/analyze", headers=hdrs, json={})
        assert r.status_code == 202 and r.json()["status"] == "analyzing"
        assert tc.get(f"/api/space/review/sessions/{sid}?date=2026-11-14", headers=OWNER_HEADERS).json()["analyzing"] is True
        for _ in range(60):
            d = tc.get(f"/api/space/review/sessions/{sid}?date=2026-11-14", headers=OWNER_HEADERS).json()
            if not d["analyzing"]:
                break
            time.sleep(0.1)
        assert d["analyzing"] is False and d["session"]["analysis"]["source"] == "llm_verified"
        assert d["session"]["title"] == "和陈老师谈报价"


@pytest.mark.asyncio(loop_scope="session")
async def test_people_the_analysis_named_can_be_recorded_without_a_speaker_binding(pool, clean, settings, monkeypatch) -> None:
    """11-14 整场剖析认出了赵薇、周怡来等 5 个新认识的人，每个都写「先在右边认出是谁」，一个都记不进去（2026-11-15）。"""
    from starlette.testclient import TestClient

    from hakoniwa import domains, server
    from test_review_module import OWNER_HEADERS, _setup_external_mocks

    _setup_external_mocks(monkeypatch)
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await _seed(conn, sealer)
        sessions = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        sid = next(x["id"] for x in sessions if x["session_kind"] != "noise")
        known = await domains.create(conn, domains.COLLECTIONS["people"], {"name": "唐岩", "aka": "小唐"}, sealer, "owner", "test")
        known_id = int(known["id"])

    def item(key: str, name: str) -> dict:
        return {"scope": "session", "session_id": sid, "on_date": "2026-11-14", "item_key": key, "kind": "interaction",
                "person_id": None, "person_name": name, "interaction_kind": "见面", "summary": f"{name}：在乔迁聚会上认识", "quote_anchor": PROMISE}

    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        hdrs = {**OWNER_HEADERS, "Origin": s.origin}
        r_new = tc.post("/api/space/review/apply-item", headers=hdrs, json=item("inter:new", "赵薇（薇姐）"))
        assert r_new.status_code == 200, r_new.text
        r_known = tc.post("/api/space/review/apply-item", headers=hdrs, json=item("inter:known", "小唐"))
        assert r_known.status_code == 200, r_known.text
        r_code = tc.post("/api/space/review/apply-item", headers=hdrs, json=item("inter:code", "声音 28"))
        assert r_code.status_code == 400

    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT id, name, aka FROM people ORDER BY id")
        assert [(r["name"], r["aka"]) for r in rows] == [("唐岩", "小唐"), ("赵薇", "薇姐")]
        assert await conn.fetchval("SELECT count(*) FROM interactions WHERE person_id=$1", known_id) == 1   # 小唐记到唐岩名下
        new_id = next(r["id"] for r in rows if r["name"] == "赵薇")
        how_met = (await domains.get(conn, domains.COLLECTIONS["people"], new_id, sealer))["how_met"]
        assert "2026-11-14" in how_met and "乔迁聚会" in how_met

    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        r_undo = tc.post("/api/space/review/undo-item", headers={**OWNER_HEADERS, "Origin": s.origin},
                         json={"butler_item_id": r_new.json()["butler_item_id"]})
        assert r_undo.status_code == 200, r_undo.text
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM people WHERE name='赵薇'") == 0
        # 还剩「小唐」那条有效，场次是「已记下」；它也撤销以后，再同步不能还是「已记下」
        assert await conn.fetchval("SELECT review_state FROM recording_sessions WHERE id=$1", sid) == "reviewed"
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        assert tc.post("/api/space/review/undo-item", headers={**OWNER_HEADERS, "Origin": s.origin},
                       json={"butler_item_id": r_known.json()["butler_item_id"]}).status_code == 200
    async with pool.acquire() as conn:
        listed = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        assert next(x for x in listed if x["id"] == sid)["review_state"] != "reviewed"


@pytest.mark.asyncio(loop_scope="session")
async def test_voice_n_bound_as_me_is_only_for_this_session(pool, clean, settings) -> None:
    """饭耳的「声音 29」是按录音分配的编号：认成本人只在这一场生效，不能记成全局别名（2026-11-15）。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO day_recordings (client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
               VALUES ('voice-1', 'watch', $1, $2, $3, 'zh', $4, false, 'owner')""",
            datetime(2026, 11, 14, 15, 0, tzinfo=JST), datetime(2026, 11, 14, 15, 20, tzinfo=JST), DAY,
            sealer.seal("声音 29：我现在是找到一个老板，想把卡牌业务挂到他那边，确认一下合同和报价的安排。\n"
                        "陈老师：可以，下周三之前我把报价单发给你，你看完再定要不要合作，预算大概两百万日元。"))
        sessions = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        sid = sessions[0]["id"]
        out = await review_hub.bind_session_speaker(conn, sealer, settings, session_id=sid, raw_speaker="声音 29", is_self=True)
        assert out["session"]["turns"][0]["is_self"] is True
        assert await conn.fetchval("SELECT count(*) FROM speaker_aliases") == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_recorded_sessions_get_tidied_without_waiting_for_the_nightly_analysis(pool, clean, settings) -> None:
    """R1-5：白天录完沉淀超过 20 分钟后，重要对话（substantive/flagged）自动同时产出精洗对话 + 复盘要点，不再干等到 22:30；原话保留。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    calls: list[int] = []
    noon = datetime(2026, 11, 14, 16, 0, tzinfo=JST)
    async with pool.acquire() as conn:
        await _seed(conn, sealer)
        early = await review_hub.tidy_pending_sessions(conn, sealer, settings, datetime(2026, 11, 14, 15, 25, tzinfo=JST), llm_transport=_llm(calls))
        assert early == {"done": [], "failed": [], "analyzed": [], "analyze_failed": []} and calls == []   # 刚录完 5 分钟：先不动
        out = await review_hub.tidy_pending_sessions(conn, sealer, settings, noon, llm_transport=_llm(calls))
        # V3 规划 1 次 + 精洗对话 1 次 + 白天重要场次自动剖析 1 次 = 3 次
        assert len(out["done"]) == 1 and out["failed"] == [] and out["analyzed"] == out["done"] and len(calls) == 3
        stored = json.loads(sealer.open(await conn.fetchval("SELECT clean_sealed FROM recording_sessions WHERE id = $1", out["done"][0])))
        assert stored["brief"] == {"summary": "谈报价、合同和交付时间的安排", "fixes": [{"heard": "报价单", "should": "報價單"}]}
        sess = (await review_hub.get_session_detail(conn, sealer, settings, out["done"][0]))["session"]
        assert sess["clean"]["tidy_ready"] is True and sess["clean"]["dialogue_ready"] is True and sess["analysis_source"] == "llm_verified"
        assert sess["clean"]["usable_summary"] == "谈报价、合同和交付时间的安排"
        first = sess["turns"][0]
        assert first["clean_tidy"] == first["text"] + "。" and first["text"] in TALK       # 整理稿另带，原话不动
        again = await review_hub.tidy_pending_sessions(conn, sealer, settings, noon, llm_transport=_llm(calls))
        assert again == {"done": [], "failed": [], "analyzed": [], "analyze_failed": []} and len(calls) == 3   # 已整理+剖析过的不再调模型

        # 只有 Step 1 规划、缺 Step 2 精洗对话时：复用规划只跑 Step 2（已有新鲜剖析不重复剖析）
        row = await conn.fetchrow("SELECT id, clean_sealed FROM recording_sessions WHERE id = $1", out["done"][0])
        old = json.loads(sealer.open(row["clean_sealed"]))
        old.pop("tidy")
        old.pop("dialogue", None)
        for t in old["turns"]:
            t.pop("tidy", None)
        await conn.execute("UPDATE recording_sessions SET clean_sealed = $2 WHERE id = $1", row["id"], sealer.seal(json.dumps(old, ensure_ascii=False)))
        await conn.execute("DELETE FROM settings WHERE key LIKE 'review.tidy:%'")
        redo = await review_hub.tidy_pending_sessions(conn, sealer, settings, noon, llm_transport=_llm(calls))
        assert redo["done"] == [row["id"]] and redo["analyzed"] == [] and len(calls) == 4    # 规划底稿还在，只重新精洗对话


@pytest.mark.asyncio(loop_scope="session")
async def test_tidy_that_keeps_failing_is_tried_three_times_and_scene_labels_survive(pool, clean, settings) -> None:
    sealer = Sealer(settings.seal_key.get_secret_value())
    calls: list[int] = []

    def no_tidy(req: httpx.Request) -> httpx.Response:        # 规划照常，精洗对话这一步回的不是合法 JSON
        if "（以下为需要精洗输出的原始行）" in req.content.decode():
            calls.append(1)
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "抱歉，我无法处理。"}, "finish_reason": "stop"}],
                                             "usage": {"prompt_tokens": 1, "completion_tokens": 1}})
        return _llm([]).handler(req)

    async with pool.acquire() as conn:
        await _seed(conn, sealer)
        for _ in range(5):
            out = await review_hub.tidy_pending_sessions(conn, sealer, settings, datetime(2026, 11, 14, 16, 0, tzinfo=JST),
                                                         llm_transport=httpx.MockTransport(no_tidy))
        assert len(calls) == 3 * 2 and out == {"done": [], "failed": [], "analyzed": [], "analyze_failed": []}
        sid = await conn.fetchval("SELECT id FROM recording_sessions WHERE session_kind <> 'noise'")
        sess = (await review_hub.get_session_detail(conn, sealer, settings, sid))["session"]
        assert sess["clean"]["ready"] is True and sess["clean"]["tidy_ready"] is False     # 旁音照样标好了，文字显示原话
        assert "clean_tidy" not in sess["turns"][0]


@pytest.mark.asyncio(loop_scope="session")
async def test_a_tidy_batch_that_comes_back_garbled_is_asked_again_on_the_spot(pool, clean, settings) -> None:
    """精洗某批偶尔返回乱码时当场重问一次即可恢复。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    tidy_calls: list[int] = []

    def flaky(req: httpx.Request) -> httpx.Response:
        if "（以下为需要精洗输出的原始行）" in req.content.decode():
            tidy_calls.append(1)
            if len(tidy_calls) == 1:
                return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "整理如下。"}, "finish_reason": "stop"}],
                                                 "usage": {"prompt_tokens": 1, "completion_tokens": 1}})
        return _llm([]).handler(req)

    async with pool.acquire() as conn:
        await _seed(conn, sealer)
        out = await review_hub.tidy_pending_sessions(conn, sealer, settings, datetime(2026, 11, 14, 16, 0, tzinfo=JST),
                                                     llm_transport=httpx.MockTransport(flaky))
        assert len(out["done"]) == 1 and out["failed"] == [] and len(tidy_calls) == 2
        row = await conn.fetchrow("SELECT clean_sealed FROM recording_sessions WHERE id = $1", out["done"][0])
        meta = json.loads(sealer.open(row["clean_sealed"]))["tidy"]
        assert meta["failed_batches"] == 0 and meta["missed"] == 0

        # 上次有几批没成的：页面照常显示已有的整理稿，自动整理下一轮再补（复用规划）
        obj = json.loads(sealer.open(row["clean_sealed"]))
        obj["tidy"]["failed_batches"] = 1
        await conn.execute("UPDATE recording_sessions SET clean_sealed = $2 WHERE id = $1", out["done"][0], sealer.seal(json.dumps(obj, ensure_ascii=False)))
        sess = (await review_hub.get_session_detail(conn, sealer, settings, out["done"][0]))["session"]
        assert sess["clean"]["tidy_ready"] is True
        await conn.execute("DELETE FROM settings WHERE key LIKE 'review.tidy:%'")
        again = await review_hub.tidy_pending_sessions(conn, sealer, settings, datetime(2026, 11, 14, 16, 0, tzinfo=JST),
                                                       llm_transport=httpx.MockTransport(flaky))
        assert again["done"] == out["done"] and len(tidy_calls) == 3


@pytest.mark.asyncio(loop_scope="session")
async def test_older_tidy_is_still_shown_and_backlog_gaps_are_filled_one_session_a_round(pool, clean, settings) -> None:
    """2026-11-18 整理的做法升了一版，一口气重跑 32 场把网关上这个模型的速率额度打满了；没重跑到的旧场次页面上还退回了原话。
    旧做法整理的照常显示、不重做；更早的场次里缺批的一轮只补一场。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    calls: list[int] = []
    async with pool.acquire() as conn:
        await _seed(conn, sealer)
        await conn.execute(      # 同一天再来一场正事
            """INSERT INTO day_recordings (client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
               VALUES ('talk-2', 'watch', $1, $2, $3, 'zh', $4, false, 'owner')""",
            datetime(2026, 11, 14, 20, 0, tzinfo=JST), datetime(2026, 11, 14, 20, 20, tzinfo=JST), DAY, sealer.seal(TALK))
        first = await review_hub.tidy_pending_sessions(conn, sealer, settings, datetime(2026, 11, 14, 21, 0, tzinfo=JST), llm_transport=_llm(calls))
        assert len(first["done"]) == 2
        async def restamp(**meta) -> None:
            for sid in first["done"]:
                obj = json.loads(sealer.open(await conn.fetchval("SELECT clean_sealed FROM recording_sessions WHERE id = $1", sid)))
                obj["tidy"].update(meta)
                await conn.execute("UPDATE recording_sessions SET clean_sealed = $2 WHERE id = $1", sid, sealer.seal(json.dumps(obj, ensure_ascii=False)))

        await restamp(version=1)        # 存成旧做法整理的样子
        sess = (await review_hub.get_session_detail(conn, sealer, settings, first["done"][0]))["session"]
        assert sess["clean"]["tidy_ready"] is True and sess["turns"][0]["clean_tidy"]       # 旧做法的整理稿照常给页面

        n = len(calls)
        week_later = datetime(2026, 11, 20, 10, 0, tzinfo=JST)        # 这两场已经不在「最近两天」里
        assert (await review_hub.tidy_pending_sessions(conn, sealer, settings, week_later, llm_transport=_llm(calls))) == {"done": [], "failed": [], "analyzed": [], "analyze_failed": []}
        assert len(calls) == n                                        # 默认只看近 2 天，不自动重洗旧场次
        await restamp(failed_batches=1)                               # 缺批的：默认自动轮次仍不碰历史积压
        assert (await review_hub.tidy_pending_sessions(conn, sealer, settings, week_later, llm_transport=_llm(calls))) == {"done": [], "failed": [], "analyzed": [], "analyze_failed": []}
        assert len(calls) == n
        # 显式传 backlog_days=14 时才补更早的缺批场次
        filled = await review_hub.tidy_pending_sessions(conn, sealer, settings, week_later, backlog_days=14, llm_transport=_llm(calls))
        assert len(filled["done"]) == 2 and len(calls) == n + 2       # 两场缺批均复用规划底稿各补 1 次精洗对话
        assert (await review_hub.tidy_pending_sessions(conn, sealer, settings, week_later, backlog_days=14, llm_transport=_llm(calls))) == {"done": [], "failed": [], "analyzed": [], "analyze_failed": []}


@pytest.mark.asyncio(loop_scope="session")
async def test_a_rate_limited_gateway_stops_the_round_and_costs_no_try(pool, clean, settings, monkeypatch) -> None:
    sealer = Sealer(settings.seal_key.get_secret_value())
    monkeypatch.setattr(brain_llm, "backoff", lambda _attempt: 0.0)
    tidy_calls: list[int] = []

    def limited(req: httpx.Request) -> httpx.Response:        # 规划照常，精洗对话这一步撞上限流
        if "（以下为需要精洗输出的原始行）" in req.content.decode():
            tidy_calls.append(1)
            return httpx.Response(429, json={"error": {"code": "model_cooldown", "message": "All credentials are cooling down"}})
        return _llm([]).handler(req)

    async with pool.acquire() as conn:
        await _seed(conn, sealer)
        await conn.execute(
            """INSERT INTO day_recordings (client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
               VALUES ('talk-2', 'watch', $1, $2, $3, 'zh', $4, false, 'owner')""",
            datetime(2026, 11, 14, 20, 0, tzinfo=JST), datetime(2026, 11, 14, 20, 20, tzinfo=JST), DAY, sealer.seal(TALK))
        now = datetime(2026, 11, 14, 21, 0, tzinfo=JST)
        for _ in range(5):
            out = await review_hub.tidy_pending_sessions(conn, sealer, settings, now, llm_transport=httpx.MockTransport(limited))
            assert out["done"] == [] and len(out["failed"]) == 1          # 第一场撞上限流就停，不再去问第二场
        tries = json.loads(await conn.fetchval("SELECT value FROM settings WHERE key = 'review.tidy:2026-11-14'"))
        assert set(tries.values()) == {0}                                  # 限流不算这一场的错
        # 额度恢复以后照常整理
        ok = await review_hub.tidy_pending_sessions(conn, sealer, settings, now, llm_transport=_llm([]))
        assert len(ok["done"]) == 2 and ok["failed"] == []


@pytest.mark.asyncio(loop_scope="session")
async def test_auto_review_cycle_lock_window_and_review_model_override(pool, clean, settings) -> None:
    """统一自动整理主循环（2026-11-25 重构）：
    1) 用户配置的 model_review 优先于 model_deep，留空自动回退 model_deep；
    2) 会话级 advisory lock 防重入（另一连接占锁时返回 skipped=busy）；
    3) 每次至多处理 limit=1 场，不自动碰 >2 天旧历史；
    4) 晚间刷新导师短评后，后续 5 分钟 tick 命中缓存不再重复调 LLM；
    5) 完整 V3 清洗且 chunk_digest 未变时，不因行聚合微调反复重洗。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    seen_models: list[str] = []
    mentor_calls: list[int] = []

    def tracking_handler(req: httpx.Request) -> httpx.Response:
        payload = json.loads(req.content)
        seen_models.append(str(payload.get("model") or ""))
        joined = "\n".join(str(m.get("content") or "") for m in payload.get("messages") or [])
        if ("清醒导师" in joined or "calibration" in joined) and "four_dimensions" not in joined:
            mentor_calls.append(1)
            body = {"headline": "今天谈完了报价", "body": "推进顺利。", "calibration": "周四记得回复。"}
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(body, ensure_ascii=False)},
                                                          "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 10}})
        return _llm([]).handler(req)

    transport = httpx.MockTransport(tracking_handler)
    async with pool.acquire() as conn, pool.acquire() as locker:
        await _seed(conn, sealer)
        await brain_llm.save_config(conn, sealer, {"model_review": "m-user-review"}, "owner")
        # 再塞一场同日对话 + 一场 10 天前的旧对话
        await conn.execute(
            """INSERT INTO day_recordings (client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
               VALUES ('talk-2', 'watch', $1, $2, $3, 'zh', $4, false, 'owner'),
                      ('old-1', 'watch', $5, $6, $7, 'zh', $4, false, 'owner')""",
            datetime(2026, 11, 14, 19, 0, tzinfo=JST), datetime(2026, 11, 14, 19, 20, tzinfo=JST), DAY, sealer.seal(TALK),
            datetime(2026, 11, 4, 15, 0, tzinfo=JST), datetime(2026, 11, 4, 15, 20, tzinfo=JST), date(2026, 11, 4),
        )
        await review_hub.sync_recording_sessions(conn, sealer, settings, date(2026, 11, 4))

        # 1) 防重入锁
        assert await locker.fetchval("SELECT pg_try_advisory_lock(hashtext($1))", review_hub.AUTO_REVIEW_LOCK) is True
        try:
            busy = await review_hub.auto_review_cycle(conn, sealer, settings, datetime(2026, 11, 14, 20, 0, tzinfo=JST), llm_transport=transport)
            assert busy == {"skipped": "busy"} and seen_models == []
        finally:
            await locker.execute("SELECT pg_advisory_unlock(hashtext($1))", review_hub.AUTO_REVIEW_LOCK)

        # 2) 白天第 1 轮（limit=1）：只整理最新的 1 场（talk-2），全程使用用户自选的 m-user-review
        r1 = await review_hub.auto_review_cycle(conn, sealer, settings, datetime(2026, 11, 14, 20, 0, tzinfo=JST), limit=1, llm_transport=transport)
        assert len(r1["done"]) == 1 and len(r1["analyzed"]) == 1 and r1["mentor_refreshed"] is False
        assert seen_models == ["m-user-review", "m-user-review", "m-user-review"]

        # 3) 清空 model_review 后自动回退到 model_deep；第 2 轮整理剩下那场（talk-1）
        seen_models.clear()
        await brain_llm.save_config(conn, sealer, {"model_review": ""}, "owner")
        r2 = await review_hub.auto_review_cycle(conn, sealer, settings, datetime(2026, 11, 14, 20, 5, tzinfo=JST), limit=1, llm_transport=transport)
        assert len(r2["done"]) == 1 and len(r2["analyzed"]) == 1
        assert seen_models == ["m-deep", "m-deep", "m-deep"]

        # 4) 10 天前的旧场次未被自动碰触
        old_clean = await conn.fetchval("SELECT clean_sealed FROM recording_sessions WHERE on_date = $1", date(2026, 11, 4))
        assert not old_clean

        # 5) 2026-11-26：取消晚间 22:00 自动出导师短评（不撞睡前降落跑道），仅显式 force_mentor=True 时刷新且命中缓存不重复调模型
        seen_models.clear()
        ev_auto = await review_hub.auto_review_cycle(conn, sealer, settings, datetime(2026, 11, 14, 22, 30, tzinfo=JST), limit=1, llm_transport=transport)
        assert ev_auto["done"] == [] and ev_auto["analyzed"] == [] and ev_auto["mentor_refreshed"] is False and len(mentor_calls) == 0
        ev1 = await review_hub.auto_review_cycle(conn, sealer, settings, datetime(2026, 11, 14, 22, 30, tzinfo=JST), limit=1, force_mentor=True, llm_transport=transport)
        assert ev1["done"] == [] and ev1["analyzed"] == [] and ev1["mentor_refreshed"] is True and len(mentor_calls) == 1
        ev2 = await review_hub.auto_review_cycle(conn, sealer, settings, datetime(2026, 11, 14, 22, 35, tzinfo=JST), limit=1, force_mentor=True, llm_transport=transport)
        assert ev2["done"] == [] and ev2["analyzed"] == [] and len(mentor_calls) == 1
        assert ev2["mentor_refreshed"] is False
        await conn.execute("UPDATE daily_reviews SET updated_at=$1 WHERE on_date=$2", datetime(2026, 11, 14, 21, 55, tzinfo=JST), DAY)
        ev3 = await review_hub.auto_review_cycle(conn, sealer, settings, datetime(2026, 11, 14, 22, 40, tzinfo=JST), limit=1, force_mentor=True, llm_transport=transport)
        assert ev3["mentor_refreshed"] is True and len(mentor_calls) == 2

        # 6) _session_needs_clean：chunk_digest 未变且完整 V3 对话就绪时，即使 turns_hash 变化也不触发重洗
        sample_clean = json.loads(sealer.open(await conn.fetchval("SELECT clean_sealed FROM recording_sessions WHERE id = $1", r1["done"][0])))
        cd = str(sample_clean.get("chunk_digest") or "")
        assert cd and review_hub._session_needs_clean(sample_clean, [{"idx": 0, "text": "声纹提示微调后的不同哈希"}], cd) is False
        assert review_hub._session_needs_clean(sample_clean, [{"idx": 0, "text": "新切片来了"}], "different-digest") is True


@pytest.mark.asyncio(loop_scope="session")
async def test_failed_reclean_on_updated_chunks_is_not_marked_done_and_checkpoints_v3_plan(pool, clean, settings, monkeypatch) -> None:
    """回归：已清洗过的场次新增录音切片后：
    1) 若重洗 Step 1 报错未写入新结果，review-auto 必须如实记入 failed 且不拿旧 clean 跑剖析（原代码误判 done）；
    2) 若 Step 1 规划成功但 Step 2 中途中断（模拟超时/断流），v3_plan 断点已落盘，下轮直接复用规划不再重复跑 Step 1。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    monkeypatch.setattr(brain_llm, "backoff", lambda _attempt: 0.0)
    async with pool.acquire() as conn:
        await _seed(conn, sealer)
        now1 = datetime(2026, 11, 14, 16, 0, tzinfo=JST)
        first = await review_hub.tidy_pending_sessions(conn, sealer, settings, now1, llm_transport=_llm([]))
        assert len(first["done"]) == 1
        sid = first["done"][0]

        # 同一场次追加紧邻新录音切片（15:20–15:35），使同一 session 的 chunk_digest 变化、旧 clean 过期
        await conn.execute(
            """INSERT INTO day_recordings (client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
               VALUES ('talk-1-part2', 'watch', $1, $2, $3, 'zh', $4, false, 'owner')""",
            datetime(2026, 11, 14, 15, 20, tzinfo=JST), datetime(2026, 11, 14, 15, 35, tzinfo=JST), DAY,
            sealer.seal("[15:22] 我：补充确认周五前把样机也一并寄过去。\n[15:24] 陈老师：好的，我收到后立刻复核。"),
        )
        await conn.execute("DELETE FROM settings WHERE key LIKE 'review.tidy:%' OR key LIKE 'review.auto_analyze:%'")

        # 场景 1：Step 1 失败（网关 500）→ 必须记入 failed，不能把旧 clean 误报为 done，也不能拿旧 clean 跑剖析
        def fail_plan(req: httpx.Request) -> httpx.Response:
            return httpx.Response(500, json={"error": {"message": "upstream boom"}})

        r_fail = await review_hub.tidy_pending_sessions(
            conn, sealer, settings, datetime(2026, 11, 14, 17, 0, tzinfo=JST),
            llm_transport=httpx.MockTransport(fail_plan),
        )
        assert r_fail["done"] == [] and r_fail["failed"] == [sid] and r_fail["analyzed"] == []

        # 场景 2：Step 1 成功但 Step 2 抛出中断异常（模拟 20 分钟超时强杀）→ v3_plan 断点应已落盘
        plan_calls: list[int] = []
        step2_calls: list[int] = []
        abort_step2 = [True]

        def checkpoint_then_abort(req: httpx.Request) -> httpx.Response:
            txt = req.content.decode()
            if "【整场原始听写稿】" in txt:
                plan_calls.append(1)
                return _llm([]).handler(req)
            if "（以下为需要精洗输出的原始行）" in txt:
                step2_calls.append(1)
                if abort_step2[0]:
                    raise RuntimeError("simulated SIGTERM mid-step2")
            return _llm([]).handler(req)

        r_abort = await review_hub.tidy_pending_sessions(
            conn, sealer, settings, datetime(2026, 11, 14, 17, 5, tzinfo=JST),
            llm_transport=httpx.MockTransport(checkpoint_then_abort),
        )
        assert r_abort["done"] == [] and r_abort["failed"] == [sid] and len(plan_calls) == 1
        saved_partial = json.loads(sealer.open(await conn.fetchval("SELECT clean_sealed FROM recording_sessions WHERE id = $1", sid)))
        assert isinstance(saved_partial.get("v3_plan"), dict) and saved_partial["v3_plan"].get("sections")
        assert not transcript_clean.tidy_complete(saved_partial)

        # 下一轮恢复正常：直接复用已落盘的 v3_plan，不再重跑 Step 1（plan_calls 仍为 1），顺利完成精洗与剖析
        abort_step2[0] = False
        r_ok = await review_hub.tidy_pending_sessions(
            conn, sealer, settings, datetime(2026, 11, 14, 17, 10, tzinfo=JST),
            llm_transport=httpx.MockTransport(checkpoint_then_abort),
        )
        assert r_ok["done"] == [sid] and r_ok["failed"] == [] and len(plan_calls) == 1 and len(step2_calls) >= 2

@pytest.mark.asyncio(loop_scope="session")
async def test_clean_owner_hint_matches_live_portraits_before_expiry_sweep(pool, clean, settings, monkeypatch):
    from datetime import timedelta
    from hakoniwa import clock, portrait

    sealer = Sealer(settings.seal_key.get_secret_value())
    monkeypatch.setattr(clock, "now", lambda *a, **kw: datetime(2026, 11, 14, 22, 10, tzinfo=JST))
    hints = []
    model = _llm([])

    def capture(req):
        for msg in json.loads(req.content)["messages"]:
            hints.extend(re.findall(r"【录音主人背景线索】([^\n]+)", msg["content"]))
        return model.handle_request(req)

    async with pool.acquire() as conn:
        await _seed(conn, sealer)
        for age, kind, marker in [(14, "focus", "正好十四天"), (15, "state", "已经失效"),
                                  (16, "focus", "旧焦点"), (60, "want", "长期想法"), (0, "health", "不可作线索")]:
            await conn.execute("""INSERT INTO portrait_items(facet,text,quotes,status,seen_at,created_on)
                                  VALUES ($1,$2,$3,'confirmed',$4,$4)""",
                               kind, sealer.seal(marker), sealer.seal("[]"), DAY - timedelta(days=age))
        items = await portrait.listing(conn, sealer, DAY)
        assert {r["text"] for r in items} == {"正好十四天", "长期想法", "不可作线索"}
        sessions = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        sid = next(s["id"] for s in sessions if s["session_kind"] != "noise")
        await review_hub.clean_recording_session(conn, sealer, settings, sid, llm_transport=httpx.MockTransport(capture))
        assert hints and set(hints) == {"正好十四天；长期想法"}
