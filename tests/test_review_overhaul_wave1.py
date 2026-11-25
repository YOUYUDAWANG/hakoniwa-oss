"""录音复盘重构 Wave 1（R1-1 ~ R1-6）专项回归测试。"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import domains, fanear, recording_text, review_analysis, review_hub, server, transcript_clean as tc
from hakoniwa.brain import llm as brain_llm
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")
DAY = date(2026, 11, 23)


def test_r1_1_voice_nonspeech_soft_reference_never_drops_real_short_quotes():
    # R1-1：嘈杂餐馆里被声纹误标 nonspeech（即便 score=0.98）的 4~11 字有效报价绝不能被上游静默吞掉
    quote_4 = {"idx": 0, "voice_kind": "nonspeech", "voice_score": 0.98, "text": "三千五千"}
    quote_8 = {"idx": 1, "voice_kind": "nonspeech", "voice_score": 0.95, "text": "做美容，一个三千一个五千"}
    tiny = {"idx": 2, "voice_kind": "nonspeech", "voice_score": 0.50, "text": "嗯啊"}
    snore = {"idx": 3, "voice_kind": "nonspeech", "voice_score": 0.92, "text": "呼噜呼噜呼噜"}

    assert tc.is_hard_nonspeech(quote_4) is False
    assert tc.is_hard_nonspeech(quote_8) is False
    assert tc.is_hard_nonspeech(tiny) is True
    assert tc.is_hard_nonspeech(snore) is True

    # 校验阶段：只要模型明确 keep=True，就不会被声纹覆盖删掉
    clean = tc.validate_transcript_clean(
        {"segments": [{"from": 0, "to": 1, "scene": "conversation", "keep": True}]},
        [quote_4, quote_8, tiny, snore],
    )
    by_idx = {r["idx"]: r for r in clean["turns"]}
    assert by_idx[0]["keep"] is True and by_idx[1]["keep"] is True
    assert by_idx[2]["keep"] is False and by_idx[3]["keep"] is False


def test_r1_2_v3_dialogue_self_line_unblocks_self_review_without_voiceprint():
    # 声纹 0 句确认本人，原话都是「多人混着说」，但 V3 精洗已拆出「我」和「示例联系人」
    turns = [
        {"idx": 0, "time_label": "17:25", "speaker_label": "多人混着说", "raw_speaker": "多人混着说", "has_explicit_speaker": True,
         "is_self": False, "person_id": None, "text": "你上午见那个做GEO的靠谱吗我觉得报价虚高先不急着签"},
        {"idx": 1, "time_label": "17:26", "speaker_label": "说话人", "raw_speaker": "说话人", "has_explicit_speaker": True,
         "is_self": False, "person_id": None, "text": "做美容一个三千一个五千"},
    ]
    clean = {
        "dialogue": {
            "version": 3,
            "participants": [{"label": "我", "is_self": True}, {"label": "示例联系人", "is_self": False}],
            "sections": [{
                "title": "GEO与美容报价",
                "from": 0,
                "to": 1,
                "entries": [
                    {"speaker": "示例联系人", "is_self": False, "inferred": True, "time": "17:25", "idxs": [0], "text": "你上午见那个做 GEO 的靠谱吗？"},
                    {"speaker": "我", "is_self": True, "inferred": True, "time": "17:25", "idxs": [0], "text": "我觉得报价虚高，先不急着签。"},
                    {"speaker": "示例联系人", "is_self": False, "inferred": True, "time": "17:26", "idxs": [1], "text": "做美容，一个三千一个五千。"},
                ],
            }],
        }
    }
    script = tc.script_lines_from_dialogue(clean, turns)
    assert script and any("我 [语境推断本人]" in ln for ln in script)

    raw = {
        "self_speaker": "我",
        "conclusions": [{"text": "暂缓签约 GEO 报价方", "turn_idx": 0, "quote_anchor": "我觉得报价虚高先不急着签"}],
        "four_dimensions": {
            "my_expression": {
                "conclusion_first": {"verdict": "先说态度再补理由，干脆", "opening_rewrite": "先不签，报价虚高。", "turn_idx": 0, "quote_anchor": "我觉得报价虚高先不急着签"},
                "hedging_and_fillers": [],
                "ja_corrections": [],
            },
            "my_gaps": {"items": [{"category": "漏追问", "point": "未追问美容渠道成本结构", "remedy": "下次问清进货价", "turn_idx": 0, "quote_anchor": "先不急着签"}]},
            "counterparty_gaps": {"items": [{"category": "回避焦点", "speaker": "示例联系人", "point": "只报区间未给明细", "turn_idx": 1, "quote_anchor": "做美容一个三千一个五千"}]},
            "info_analysis": {"facts": [], "verify": [], "subtext": [], "delta": {"score": "high", "summary": "拿到了具体报价区间"}},
        },
        "promises": [],
        "people_increments": [],
    }
    verified = review_hub.validate_and_anchor_analysis(
        raw, turns=turns, full_text="", session_kind="substantive", ja_active=False, history_catalog={}, clean_obj=clean,
    )
    assert verified["self_unidentified"] is False
    assert verified["self_inferred"] is True
    assert verified["four_dimensions"]["my_expression"]["conclusion_first"] is not None
    assert len(verified["four_dimensions"]["my_gaps"]["items"]) == 1
    assert len(verified["four_dimensions"]["counterparty_gaps"]["items"]) == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_r1_3_cross_session_memory_and_streaming_analysis(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    captured_reqs: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        payload = json.loads(req.content)
        captured_reqs.append(payload)
        joined = "\n".join(str(m.get("content") or "") for m in (payload.get("messages") or []))
        if "【整场原始听写稿】" in joined:
            body = {
                "title": "西池袋聊GEO与花哥业务",
                "summary": "我和示例联系人聊起上午见的郭子豪做 GEO，以及花哥的代购渠道。",
                "participants": [{"label": "我", "is_self": True, "clues": "聊上午面谈"}, {"label": "示例联系人", "is_self": False, "clues": "聊代购"}],
                "fixes": [],
                "sections": [{"from": 0, "to": 1, "kind": "topic", "keep": True, "title": "GEO与花哥近况"}],
            }
        elif "（以下为需要精洗输出的原始行）" in joined:
            body = {
                "sections": [{
                    "title": "GEO与花哥近况",
                    "from": 0,
                    "to": 1,
                    "entries": [
                        {"speaker": "我", "is_self": True, "inferred": True, "time": "19:00", "idxs": [0], "text": "上午见了做 GEO 的郭子豪，另外花哥说下周给新货单。"},
                        {"speaker": "示例联系人", "is_self": False, "inferred": True, "time": "19:01", "idxs": [1], "text": "花哥之前答应你的样本发了吗？"},
                    ],
                }]
            }
        else:
            # 剖析阶段：引用通过名字自动命中的花哥历史承诺
            href_m = re.search(r"\[(promise:\d+)\]", joined)
            href = href_m.group(1) if href_m else ""
            body = {
                "title": "与示例联系人复盘GEO与花哥货单",
                "conclusions": [{"text": "跟进上午郭子豪 GEO 与花哥货单", "turn_idx": 0, "quote_anchor": "上午见了做GEO的郭子豪另外花哥说下周给新货单"}],
                "four_dimensions": {
                    "my_expression": {"conclusion_first": None, "hedging_and_fillers": [], "ja_corrections": []},
                    "my_gaps": {"items": []},
                    "counterparty_gaps": {"items": [{"category": "跨期前后矛盾", "speaker": "花哥", "point": "此前承诺发样本尚未兑现", "history_ref": href, "turn_idx": 1, "quote_anchor": "花哥之前答应你的样本发了吗"}]},
                    "info_analysis": {"facts": [], "verify": [], "subtext": [], "delta": {"score": "high", "summary": "串联了上午面谈与花哥未结承诺"}},
                },
                "promises": [],
                "people_increments": [],
                "self_speaker": "我",
            }
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(body, ensure_ascii=False)}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 10}})

    async with pool.acquire() as conn:
        await brain_llm.save_config(conn, sealer, {"kind": "openai", "base_url": "https://gw.example.org/v1", "api_key": "sk-test", "model_deep": "m-deep", "model_fast": "m-fast", "enabled": True}, "owner")
        hua = await domains.create(conn, domains.COLLECTIONS["people"], {"name": "花哥", "aka": "老花", "relation": "合伙人", "note": "负责代购货源"}, sealer, "owner", "test")
        await domains.create(conn, domains.COLLECTIONS["promises"], {"person_id": hua["id"], "direction": "对方答应的", "what": "周二前发首批代购样本清单"}, sealer, "owner", "test")
        # 昨日场次与当日上午场次（均已入库；上午场次在 day_recordings 中也有记录，sync 不会清掉）
        await conn.execute(
            """INSERT INTO recording_sessions (session_key, on_date, started_at, ended_at, session_kind, chunk_ids, title, analysis_sealed)
               VALUES ('2026-11-22:prev-1', $1, $2, $3, 'substantive', ARRAY['prev-1'], $4, $5)""",
            DAY - timedelta(days=1), datetime(2026, 11, 22, 11, 0, tzinfo=JST), datetime(2026, 11, 22, 12, 0, tzinfo=JST),
            sealer.seal("芝公园与郭子豪面谈GEO合作"),
            sealer.seal(json.dumps({"source": "llm_verified", "conclusions": [{"text": "郭子豪主推企业 GEO 优化服务，报价偏高"}]}, ensure_ascii=False)),
        )
        # 晚上场次（0 声纹绑定，仅在文本中提及 GEO / 花哥）
        await conn.execute(
            """INSERT INTO day_recordings (client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
               VALUES ('pm-1', 'watch', $1, $2, $3, 'zh', $4, false, 'owner')""",
            datetime(2026, 11, 23, 19, 0, tzinfo=JST), datetime(2026, 11, 23, 19, 30, tzinfo=JST), DAY,
            sealer.seal("说话人1：上午见了做GEO的郭子豪另外花哥说下周给新货单\n说话人2：花哥之前答应你的样本发了吗"),
        )
        sessions = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        pm = next(s for s in sessions if "pm-1" in s["chunk_ids"])
        out = await review_hub.organize_recording_session(
            conn, sealer, settings, pm["id"], llm_transport=httpx.MockTransport(handler),
        )

    assert len(captured_reqs) == 3
    # R1-2：V3 清洗与深度剖析全部启用流式传输，防止长场次网关超时
    assert all(req.get("stream") is True for req in captured_reqs)
    # R1-3：清洗与剖析都拿到了近 3 天场次摘要与自动命中的花哥档案
    plan_prompt = captured_reqs[0]["messages"][-1]["content"]
    an_prompt = captured_reqs[2]["messages"][-1]["content"]
    assert "芝公园与郭子豪面谈GEO合作" in plan_prompt and "花哥" in plan_prompt
    assert "芝公园与郭子豪面谈GEO合作" in an_prompt and "周二前发首批代购样本清单" in an_prompt
    cp_items = out["session"]["analysis"]["four_dimensions"]["counterparty_gaps"]["items"]
    assert cp_items and cp_items[0]["history_ref"].startswith("promise:")


@pytest.mark.asyncio(loop_scope="session")
async def test_r1_4_and_r1_5_bind_syncs_dialogue_and_noise_never_bounces_back(pool, clean, settings, monkeypatch):
    from test_review_module import OWNER_HEADERS, _setup_external_mocks
    _setup_external_mocks(monkeypatch)
    sealer = Sealer(settings.seal_key.get_secret_value())

    async with pool.acquire() as conn:
        await brain_llm.save_config(conn, sealer, {"kind": "openai", "base_url": "https://gw.example.org/v1", "api_key": "sk-test", "model_deep": "m-deep", "model_fast": "m-fast", "enabled": True}, "owner")
        # 1. R1-5：已被模型判成 noise 的场次，即便后续声纹新增标号改变了 turns_hash，同步后也绝不回弹主列表
        t0 = datetime(2026, 11, 23, 14, 0, tzinfo=JST)
        await fanear.store(conn, sealer, json.dumps({
            "event": "transcript", "day": DAY.isoformat(),
            "data": {"chunkID": "tv-1", "start": t0.isoformat(), "end": (t0 + timedelta(minutes=10)).isoformat(),
                     "sentences": [{"id": "tv-1-0", "start": t0.isoformat(), "end": (t0 + timedelta(seconds=5)).isoformat(),
                                    "isMe": False, "speakerName": "旁白", "text": "欢迎收看今天晚上的动漫频道重播节目请多多关注"}]},
        }, ensure_ascii=False).encode())
        s_list = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        tv_id = s_list[0]["id"]
        # 写入模型清洗判定为 noise
        noise_clean = {
            "source": "llm_clean", "version": 2, "input_hash": "oldhash",
            "turns": [{"idx": 0, "scene": "media", "keep": False, "reason": "电视旁音"}],
            "session_eval": {"evaluated": True, "recommended_kind": "noise", "show_in_day": False, "kept_turns": 0, "kept_chars": 0},
        }
        await conn.execute("UPDATE recording_sessions SET session_kind='noise', clean_sealed=$2 WHERE id=$1", tv_id, sealer.seal(json.dumps(noise_clean, ensure_ascii=False)))
        # 声纹后到改变 turns_hash（chunk_digest 未变）
        await conn.execute("INSERT INTO voice_marks(chunk_id, seq, kind) VALUES ('fanear:tv-1', 0, 'other')")
        after_sync = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        assert after_sync[0]["session_kind"] == "noise"

        # 2. R1-4：对 V3 精洗对话里的说话人名直接改名/绑人，V3 dialogue 同步更新
        await conn.execute(
            """INSERT INTO day_recordings (client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
               VALUES ('dlg-1', 'watch', $1, $2, $3, 'zh', $4, false, 'owner')""",
            datetime(2026, 11, 23, 16, 0, tzinfo=JST), datetime(2026, 11, 23, 16, 20, tzinfo=JST), DAY,
            sealer.seal("多人混着说：这次合作先试十件行吧可以下周发货"),
        )
        s_list2 = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        dlg_id = next(s["id"] for s in s_list2 if "dlg-1" in s["chunk_ids"])
        chunks = await recording_text.load_chunks(conn, sealer, ["dlg-1"])
        turns, _ = review_hub.parse_transcript_turns(chunks, JST)
        v3_clean = tc.build_v3_clean(
            turns,
            {"title": "合作试单", "summary": "和对方谈试单十件", "participants": [{"label": "我", "is_self": True}, {"label": "对方", "is_self": False}], "fixes": [], "sections": [{"from": 0, "to": 0, "kind": "topic", "keep": True, "title": "试单"}]},
            {"sections": [{"title": "试单", "from": 0, "to": 0, "entries": [
                {"speaker": "我", "is_self": True, "inferred": True, "time": "16:00", "idxs": [0], "text": "这次合作先试十件行吧？"},
                {"speaker": "对方", "is_self": False, "inferred": True, "time": "16:00", "idxs": [0], "text": "可以，下周发货。"},
            ]}]},
        )
        v3_clean["input_hash"] = review_hub.turns_hash(turns)
        await conn.execute("UPDATE recording_sessions SET clean_sealed=$2 WHERE id=$1", dlg_id, sealer.seal(json.dumps(v3_clean, ensure_ascii=False)))

        bound = await review_hub.bind_session_speaker(
            conn, sealer, settings, session_id=dlg_id, dialogue_speaker="对方", new_person_name="示例联系人",
        )
        entries = bound["session"]["clean"]["dialogue"]["sections"][0]["entries"]
        assert [e["speaker"] for e in entries] == ["我", "示例联系人"]
        assert entries[1]["inferred"] is False
        assert any(p["label"] == "示例联系人" for p in bound["session"]["clean"]["dialogue"]["participants"])
        assert review_hub.validate_and_anchor_analysis is review_analysis.validate_and_anchor_analysis
