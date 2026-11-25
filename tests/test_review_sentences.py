"""复盘的数据处理三项修复（2026-11-15 需求说明：「先修这三项」）：
逐句转写拼成对话行；清洗整场分批、不再抽样；清洗和剖析的结果带指纹、留档、不被程序初筛盖掉。模型是假的。"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import re
from zoneinfo import ZoneInfo

import httpx
import pytest

from hakoniwa import fanear, review_hub, transcript_clean
from hakoniwa.brain import llm as brain_llm
from hakoniwa.seal import Sealer

from test_review_auto_analyze import DAY, PROMISE, _llm, _seed

JST = ZoneInfo("Asia/Tokyo")
T0 = datetime(2026, 11, 14, 15, 0, 0, tzinfo=JST)


def _sent(seq: int, at_s: float, text: str, *, me: bool = False, speaker: str = "", dur: float = 2.0) -> dict:
    return {"seq": seq, "started_at": T0 + timedelta(seconds=at_s), "ended_at": T0 + timedelta(seconds=at_s + dur),
            "is_me": me, "speaker": speaker, "text": text}


def test_turns_from_sentences_break_on_pause_and_length_and_keep_real_time():
    long_piece = "这段话很长" * 20            # 100 字
    chunk = {"client_id": "c1", "started_at": T0, "ended_at": T0 + timedelta(minutes=15), "flagged": False, "plain_transcript": "压扁的旧文字",
             "sentences": [
                 _sent(0, 0, "下周把合同发你，", speaker="示例联系人"),
                 _sent(1, 2, "你看一下。", speaker="示例联系人"),                # 接着说：并进上一行
                 _sent(2, 5, "好的。", me=True),
                 _sent(3, 8, "嗯。"),                                      # 没标说话人
                 _sent(4, 70, long_piece, speaker="示例联系人"),
                 _sent(5, 72, long_piece, speaker="示例联系人"),                 # 并上去就超过 180 字：另起一行
                 _sent(6, 74, "还有一件事。", speaker="示例联系人"),
                 _sent(7, 200, "隔了两分钟才说的。", speaker="示例联系人"),      # 停顿超过 5 秒：另起一行
             ]}
    turns, full = review_hub.parse_transcript_turns([chunk], JST)
    assert [(t["raw_speaker"], t["text"]) for t in turns] == [
        ("示例联系人", "下周把合同发你，你看一下。"), ("我", "好的。"), ("说话人", "嗯。"),
        ("示例联系人", long_piece), ("示例联系人", long_piece + "还有一件事。"), ("示例联系人", "隔了两分钟才说的。")]
    assert turns[1]["is_self"] is True
    assert [t["time_label"] for t in turns] == ["15:00", "15:00", "15:00", "15:01", "15:01", "15:03"]   # 每行是它自己的时刻，不是这一块的开头
    assert (turns[0]["sentence_from"], turns[0]["sentence_to"]) == (0, 1) and turns[4]["sentence_to"] == 6
    assert max(len(t["text"]) for t in turns) <= review_hub.TURN_MAX_CHARS
    assert "压扁的旧文字" not in full

    # 没有逐句转写的块（日々 Hibi 推的）：照旧从整段文字按「说话人：」拆行
    legacy, _ = review_hub.parse_transcript_turns(
        [{"client_id": "c2", "started_at": T0, "ended_at": T0, "flagged": False, "sentences": [], "plain_transcript": "示例联系人：你好\n没有说话人的一行"}], JST)
    assert [(t["raw_speaker"], t["has_explicit_speaker"], t["sentence_from"]) for t in legacy] == [("示例联系人", True, None), ("原声记录", False, None)]


def test_clean_result_stops_counting_when_lines_change():
    turns = [{"idx": 0, "raw_speaker": "我", "text": "周三交"}, {"idx": 1, "raw_speaker": "说话人", "text": "关注三连"}]
    clean = transcript_clean.validate_transcript_clean({"segments": [{"from": 0, "to": 0, "scene": "conversation"}, {"from": 1, "to": 1, "scene": "media"}]}, turns)
    clean["input_hash"] = review_hub.turns_hash(turns)
    assert review_hub._clean_for_turns(clean, turns) is clean
    moved = [{"idx": 0, "raw_speaker": "说话人", "text": "新插进来的一行"}, *({**t, "idx": t["idx"] + 1} for t in turns)]
    assert review_hub._clean_for_turns(clean, moved) == {}          # 行号挪了：旧标签不能再按行号套上去
    legacy = {k: v for k, v in clean.items() if k != "input_hash"}   # 086 之前存的没有指纹：行数不一样就不作数
    assert review_hub._clean_for_turns(legacy, turns) is legacy and review_hub._clean_for_turns(legacy, moved) == {}


def test_reanchor_finds_each_quote_on_its_new_line():
    turns = [{"idx": i, "text": txt} for i, txt in enumerate(["先寒暄两句没什么内容", PROMISE, "好的，那我周四给你回复"])]
    analysis = {"promises": [{"what": "发报价单", "quote_anchor": PROMISE, "turn_idx": 0}],
                "four_dimensions": {"info_analysis": {"facts": [{"text": "x", "quote_anchor": "转写里已经没有的一句原话内容", "turn_idx": 2}]}}}
    assert review_hub.reanchor_analysis(analysis, turns) == 1
    assert analysis["promises"][0]["turn_idx"] == 1
    assert analysis["four_dimensions"]["info_analysis"]["facts"][0]["turn_idx"] is None      # 找不到：条目留着，行号清空


def test_item_key_follows_the_quote_not_the_model_wording():
    turns = [{"idx": 0, "text": PROMISE, "is_self": False, "speaker_label": "示例联系人", "person_id": None}]
    def keys(what: str) -> list[str]:
        raw = {"promises": [{"direction": "对方答应的", "what": what, "quote_anchor": PROMISE},
                            {"direction": "对方答应的", "what": what + "（第二条）", "quote_anchor": PROMISE}]}
        out = review_hub.validate_and_anchor_analysis(raw, turns=turns, full_text=PROMISE, session_kind="substantive",
                                                      ja_active=False, history_catalog={})
        return [p["item_key"] for p in out["promises"]]
    first, again = keys("下周三前发报价单"), keys("示例联系人会在下周三之前把报价单发过来")
    assert first == again and len(set(first)) == 2       # 重新剖析、模型换了说法：键不变；同一句原话下的两条各有各的键


@pytest.mark.asyncio(loop_scope="session")
async def test_clean_shows_the_model_every_line_of_a_long_session(pool, clean, settings) -> None:
    """回归：V3 清洗把长场次的每一行都送进规划模型，不抽样漏行；且优先使用用户自选的 model_review，留空回退 model_deep。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    turns = [{"idx": i, "time_label": "15:00", "speaker_label": "说话人", "is_self": False, "text": f"第{i}行，电车广播下一站是三田"} for i in range(600)]
    seen_models: list[str] = []
    plan_idxs: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        payload = json.loads(req.content)
        seen_models.append(str(payload.get("model") or ""))
        prompt = str(payload["messages"][-1]["content"])
        idxs = [int(m.group(1)) for m in re.finditer(r"^\[(\d+)\]", prompt.split("【整场原始听写稿】")[1], re.M)]
        plan_idxs.extend(idxs)
        body = {
            "title": "通勤电车广播",
            "summary": "全是电车广播",
            "participants": [],
            "fixes": [],
            "sections": [{"from": idxs[0], "to": idxs[-1], "kind": "transit", "keep": False, "title": "电车广播"}],
        }
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(body, ensure_ascii=False)},
                                                      "finish_reason": "stop"}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    async with pool.acquire() as conn:
        await brain_llm.save_config(conn, sealer, {"kind": "openai", "base_url": "https://cpa.example.org/v1", "api_key": "sk-test",
                                                   "model_deep": "m-deep", "model_fast": "m-fast", "model_review": "m-review-custom", "enabled": True}, "owner")
        out, note = await transcript_clean.clean_session_v3(
            turns=turns, on_d="2026-11-14", conn=conn, sealer=sealer, llm_transport=httpx.MockTransport(handler))
    assert note == "" and out is not None
    assert sorted(plan_idxs) == list(range(600))                   # 每一行都给模型看过，且只看一次
    assert out["unlabeled_count"] == 0 and out["dropped_count"] == 600 and out["scenes_present"] == ["transit"]
    assert seen_models == ["m-review-custom"] and out["model"] == "m-review-custom"


@pytest.mark.asyncio(loop_scope="session")
async def test_session_lines_come_from_stored_sentences(pool, clean, settings) -> None:
    sealer = Sealer(settings.seal_key.get_secret_value())
    sentences = [{"id": f"S@{i}", "start": (T0 + timedelta(seconds=i * 400)).isoformat(), "end": (T0 + timedelta(seconds=i * 400 + 30)).isoformat(),
                  "isMe": i % 2 == 1, "speakerName": None if i % 2 else "示例联系人",
                  "text": f"第{i}句：下周三之前把报价单和合同的预算都确认一下，交付时间也要定下来。"} for i in range(4)]
    push = {"event": "transcript", "action": "created", "id": "p1", "day": "2026-11-14", "timeZone": "Asia/Tokyo", "schema_version": 1,
            "data": {"chunkID": "S", "start": T0.isoformat(), "end": (T0 + timedelta(minutes=30)).isoformat(), "sentences": sentences}}
    async with pool.acquire() as conn:
        assert (await fanear.store(conn, sealer, json.dumps(push, ensure_ascii=False).encode()))["mapped"] is True
        rows = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        detail = (await review_hub.get_session_detail(conn, sealer, settings, rows[0]["id"]))["session"]
    assert [t["time_label"] for t in detail["turns"]] == ["15:00", "15:06", "15:13", "15:20"]      # 一块录音里每行各有时刻
    assert [t["is_self"] for t in detail["turns"]] == [False, True, False, True]
    assert all(t["sentence_from"] is not None for t in detail["turns"])


@pytest.mark.asyncio(loop_scope="session")
async def test_llm_analysis_survives_a_transcript_change_and_every_run_is_archived(pool, clean, settings) -> None:
    """回归：转写一变，模型剖析就被程序初筛盖掉（11-14 第 1 场记下过 5 条，对不回出处）。现在留着、标成旧的、当晚重做，每一份都留档。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    calls: list[int] = []

    async def current(conn) -> tuple[dict, dict]:
        r = await conn.fetchrow("SELECT * FROM recording_sessions WHERE on_date = $1 AND session_kind <> 'noise'", DAY)
        return dict(r), json.loads(sealer.open(r["analysis_sealed"]))

    async with pool.acquire() as conn:
        await _seed(conn, sealer)
        out = await review_hub.auto_analyze(conn, sealer, settings, datetime(2026, 11, 14, 22, 10, tzinfo=JST), llm_transport=_llm(calls))
        assert len(out["analyzed"]) == 1
        row, first = await current(conn)
        assert first["source"] == "llm_verified" and first["version"] == review_hub.ANALYSIS_VERSION and first["model"] == "m-deep"
        assert first["input_hash"] and first["chunk_digest"] == row["chunk_digest"] and not first.get("stale_llm")
        key = first["promises"][0]["item_key"]
        assert [tuple(r) for r in await conn.fetch("SELECT kind, count(*) FROM review_runs GROUP BY 1 ORDER BY 1")] == [("analysis", 1), ("clean", 1)]

        # 这一场后来又录到一句：转写变了
        text = sealer.open(await conn.fetchval("SELECT transcript FROM day_recordings WHERE client_id = 'talk-1'"))
        await conn.execute("UPDATE day_recordings SET transcript = $1 WHERE client_id = 'talk-1'",
                           sealer.seal("我：先确认一下今天要谈的几件事，报价、合同和交付时间。\n" + text))
        n_before = len(calls)
        await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        row2, kept = await current(conn)
        assert len(calls) == n_before                                    # 同步不调模型
        assert kept["source"] == "llm_verified" and kept["stale_llm"] is True and kept["promises"][0]["item_key"] == key
        assert kept["promises"][0]["turn_idx"] == first["promises"][0]["turn_idx"] + 1     # 前面多了一行：原话重新对到新的行号
        assert kept["chunk_digest"] == first["chunk_digest"] != row2["chunk_digest"]
        detail = (await review_hub.get_session_detail(conn, sealer, settings, row2["id"]))["session"]
        assert detail["clean"]["ready"] is False                         # 清洗是照旧的行做的：不再套用，等重洗
        await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        assert (await current(conn))[1]["stale_llm"] is True             # 再同步一次也还记得它是旧的

        # 当晚的自动剖析把旧了的重做一遍；两份都在档里，记下过的条目键不变
        out = await review_hub.auto_analyze(conn, sealer, settings, datetime(2026, 11, 14, 22, 40, tzinfo=JST), llm_transport=_llm(calls))
        assert len(out["analyzed"]) == 1 and len(calls) == n_before + 3      # V3 规划 + 精洗对话 + 重新剖析
        row3, redone = await current(conn)
        assert redone["source"] == "llm_verified" and not redone.get("stale_llm") and redone["chunk_digest"] == row3["chunk_digest"]
        assert redone["promises"][0]["item_key"] == key
        assert [tuple(r) for r in await conn.fetch("SELECT kind, count(*) FROM review_runs GROUP BY 1 ORDER BY 1")] == [("analysis", 2), ("clean", 2)]
        out = await review_hub.auto_analyze(conn, sealer, settings, datetime(2026, 11, 14, 22, 50, tzinfo=JST), llm_transport=_llm(calls))
        assert out["analyzed"] == [] and len(calls) == n_before + 3      # 没再变：不重复剖析
        assert await review_hub.archive_current_runs(conn, sealer) == {"analysis": 1, "clean": 1}
        assert await conn.fetchval("SELECT count(*) FROM review_runs") == 4          # 补档可以重复跑，不会多存


@pytest.mark.asyncio(loop_scope="session")
async def test_llm_analysis_follows_when_sessions_merge(pool, clean, settings) -> None:
    """两场后来并成一场时，被并掉的那一行如果剖析过，剖析跟着并过来（原来随那一行一起删掉）。"""
    from test_review_auto_analyze import TALK
    sealer = Sealer(settings.seal_key.get_secret_value())
    other = "我：今天实验的进度先对一下，论文的截止是下个月，预算和接口方案这周要确认，合同的报价也要再看一遍。"

    async def add(cid: str, h: int, m: int, text: str) -> None:
        await conn.execute(
            """INSERT INTO day_recordings (client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
               VALUES ($1, 'watch', $2, $3, $4, 'zh', $5, false, 'owner')""",
            cid, datetime(2026, 11, 14, h, m, tzinfo=JST), datetime(2026, 11, 14, h, m, tzinfo=JST) + timedelta(minutes=15), DAY, sealer.seal(text))

    async with pool.acquire() as conn:
        await brain_llm.save_config(conn, sealer, {"kind": "openai", "base_url": "https://cpa.example.org/v1", "api_key": "sk-test",
                                                   "model_deep": "m-deep", "model_fast": "m-fast", "enabled": True}, "owner")
        await add("a", 15, 0, other)
        await add("c", 15, 45, TALK)                                    # 和上一块隔了 30 分钟：先是两场
        rows = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        assert len(rows) == 2
        await review_hub.analyze_recording_session(conn, sealer, settings, rows[1]["id"], llm_transport=_llm([]))
        await add("b", 15, 15, other)                                   # 中间补传一块：三块连成一场
        await add("b2", 15, 30, other)
        rows = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        assert len(rows) == 1 and rows[0]["chunk_count"] == 4
        merged = json.loads(sealer.open(await conn.fetchval("SELECT analysis_sealed FROM recording_sessions WHERE id = $1", rows[0]["id"])))
        assert merged["source"] == "llm_verified" and merged["stale_llm"] is True and merged["promises"][0]["quote_anchor"] in PROMISE
        assert rows[0]["title"] == "和示例联系人谈报价"
