"""录音复盘重构 Wave 2（R2-1 ~ R2-3）专项回归测试。"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import recording_text, review_actions, review_analysis, review_day24, review_hub, review_rhythm, server, transcript_clean as tc
from hakoniwa.brain import llm as brain_llm
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")
DAY = date(2026, 11, 23)


def test_r2_1_scene_adaptive_review_social_and_monologue():
    # 1. 思路独白：产出 monologue_outline 与 open_questions，不强塞对方漏洞与结论先行说教
    mono_turns = [
        {"idx": 0, "time_label": "10:05", "speaker_label": "我", "raw_speaker": "我", "has_explicit_speaker": True,
         "is_self": True, "person_id": None, "text": "下周录音复盘打算先统一精洗和剖析，然后再处理手机端排版。"},
        {"idx": 1, "time_label": "10:06", "speaker_label": "我", "raw_speaker": "我", "has_explicit_speaker": True,
         "is_self": True, "person_id": None, "text": "不过声纹识别在烤肉店太吵的时候到底该怎么处理还没想透。"},
    ]
    raw_mono = {
        "scene_profile": "monologue",
        "scene_label": "思路独白",
        "title": "梳理录音复盘重构次序",
        "conclusions": [{"text": "先打通后端精洗与剖析，再做前端收口", "turn_idx": 0, "quote_anchor": "先统一精洗和剖析"}],
        "monologue_outline": [
            {"topic": "重构推进顺序", "points": ["后端先统一通道", "再优化手机端排版"], "turn_idx": 0, "quote_anchor": "先统一精洗和剖析，然后再处理手机端排版"},
        ],
        "open_questions": [
            {"question": "嘈杂餐馆里声纹误判怎么兜底", "why": "直接硬删会吞掉报价", "turn_idx": 1, "quote_anchor": "声纹识别在烤肉店太吵的时候到底该怎么处理"},
        ],
        "four_dimensions": {
            "my_expression": {"conclusion_first": None, "hedging_and_fillers": [], "ja_corrections": []},
            "my_gaps": {"items": [{"category": "逻辑断层", "point": "未定好验证基线场次", "remedy": "挑 4 场历史录音实测", "turn_idx": 0, "quote_anchor": "先统一精洗和剖析"}]},
            "counterparty_gaps": {"items": [{"category": "回避焦点", "speaker": "对方", "point": "不应出现", "turn_idx": 1, "quote_anchor": "声纹识别"}]},
            "info_analysis": {"facts": [], "verify": [], "subtext": [], "delta": {"score": "high", "summary": "理清了三批重构的先后顺序"}},
        },
        "promises": [{"direction": "我答应的", "what": "挑 4 场历史录音跑端到端验证", "due": "", "speaker": "我", "turn_idx": 1, "quote_anchor": "声纹识别在烤肉店太吵的时候到底该怎么处理"}],
        "people_increments": [],
    }
    v_mono = review_analysis.validate_and_anchor_analysis(
        raw_mono, turns=mono_turns, full_text="", session_kind="monologue", ja_active=False, history_catalog={},
    )
    assert v_mono["scene_profile"] == "monologue"
    assert v_mono["scene_label"] == "思路独白"
    assert len(v_mono["monologue_outline"]) == 1 and v_mono["monologue_outline"][0]["turn_idx"] == 0
    assert len(v_mono["open_questions"]) == 1 and v_mono["open_questions"][0]["turn_idx"] == 1
    assert v_mono["four_dimensions"]["counterparty_gaps"]["items"] == []
    assert v_mono["four_dimensions"]["my_expression"]["conclusion_first"] is None

    # 2. 朋友叙旧：scene_profile=social，保留情报增量与人物增量，空维度留空
    soc_turns = [
        {"idx": 0, "time_label": "19:10", "speaker_label": "我", "raw_speaker": "我", "has_explicit_speaker": True,
         "is_self": True, "person_id": None, "text": "最近你那边做美容项目价格怎么样？"},
        {"idx": 1, "time_label": "19:11", "speaker_label": "示例联系人", "raw_speaker": "示例联系人", "has_explicit_speaker": True,
         "is_self": False, "person_id": 2, "text": "做美容一个三千一个五千，客单还可以。"},
    ]
    raw_soc = {
        "scene_profile": "social",
        "title": "西池袋烤肉叙旧聊美容行情",
        "conclusions": [{"text": "示例联系人分享美容项目报价区间在三千到五千", "turn_idx": 1, "quote_anchor": "做美容一个三千一个五千"}],
        "four_dimensions": {
            "my_expression": {"conclusion_first": None, "hedging_and_fillers": [], "ja_corrections": []},
            "my_gaps": {"items": []},
            "counterparty_gaps": {"items": []},
            "info_analysis": {
                "facts": [{"text": "美容项目两个档位报价分别为三千与五千", "domain": "钱", "turn_idx": 1, "quote_anchor": "做美容一个三千一个五千"}],
                "verify": [], "subtext": [],
                "delta": {"score": "high", "summary": "摸清了朋友所在行业真实客单区间"},
            },
        },
        "promises": [],
        "people_increments": [{"person_name": "示例联系人", "kind": "见面", "summary": "西池袋聚餐聊起美容项目报价", "note_append": "熟悉三千/五千档位美容项目", "turn_idx": 1, "quote_anchor": "做美容一个三千一个五千"}],
    }
    v_soc = review_analysis.validate_and_anchor_analysis(
        raw_soc, turns=soc_turns, full_text="", session_kind="substantive", ja_active=False, history_catalog={},
    )
    assert v_soc["scene_profile"] == "social" and v_soc["scene_label"] == "叙旧交流"
    assert len(v_soc["four_dimensions"]["info_analysis"]["facts"]) == 1
    assert v_soc["four_dimensions"]["my_expression"]["conclusion_first"] is None
    assert v_soc["four_dimensions"]["counterparty_gaps"]["items"] == []


@pytest.mark.asyncio(loop_scope="session")
async def test_r2_2_manual_merge_and_split_persist_across_sync_and_cuts(pool, clean, settings, monkeypatch):
    from test_review_module import OWNER_HEADERS, _setup_external_mocks
    _setup_external_mocks(monkeypatch)
    sealer = Sealer(settings.seal_key.get_secret_value())
    t0 = datetime(2026, 11, 23, 18, 0, tzinfo=JST)

    async with pool.acquire() as conn:
        # 3 段：c0（18:00-18:15）、c1（18:16-18:20 静音夹片）、c2（19:10-19:25 间隔 50 分钟的续场）
        rows = [
            ("c0", t0, t0 + timedelta(minutes=15), "我：今天西池袋先聊项目合作大框架和预算上限。\n对方：没问题先对一下报价。"),
            ("c1", t0 + timedelta(minutes=16), t0 + timedelta(minutes=20), "嗯"),
            ("c2", t0 + timedelta(minutes=70), t0 + timedelta(minutes=85), "我：接着刚才那个预算方案，下周三前你把细目发给我。\n对方：好我回去整理。"),
        ]
        for cid, st, et, txt in rows:
            await conn.execute(
                """INSERT INTO day_recordings (client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
                   VALUES ($1, 'watch', $2, $3, $4, 'zh', $5, false, 'owner')""",
                cid, st, et, DAY, sealer.seal(txt),
            )
        before = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        active_before = [s for s in before if s["session_kind"] != "noise"]
        assert len(active_before) == 2

        # 给第 1 场绑定一个说话人，验证合并与拆分均不丢 speaker_map
        await review_hub.bind_session_speaker(
            conn, sealer, settings, session_id=active_before[0]["id"], raw_speaker="对方", new_person_name="示例联系人",
        )

    # 通过真实 HTTP 路由手动合并跨静音+跨 50 分钟间隔的两场
    s_app = settings.model_copy(update={"dev_owner": True})
    hdrs = {**OWNER_HEADERS, "Origin": s_app.origin}
    with TestClient(server.build_app(s_app), client=("127.0.0.1", 5000)) as client:
        r_merge = client.post(
            "/api/space/review/sessions/merge",
            json={"session_ids": [active_before[0]["id"], active_before[1]["id"]]},
            headers=hdrs,
        )
        assert r_merge.status_code == 200, r_merge.text
        merged_body = r_merge.json()
        assert len(merged_body["sessions"]) == 1
        merged_id = merged_body["merged_session_id"]
        assert merged_body["session"]["chunk_ids"] == ["c0", "c1", "c2"]
        assert merged_body["session"]["speaker_map"].get("对方", {}).get("name") == "示例联系人"

        # 再次同步场次与跑切点判断：手工合并永久生效，不会被重新拆开
        async with pool.acquire() as conn:
            resynced = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
            assert len(resynced) == 1 and resynced[0]["chunk_ids"] == ["c0", "c1", "c2"]

        # 通过 HTTP 路由按 c2 边界拆分回两场，验证后半场继承 speaker_map 且再次同步不会重新粘连
        r_split = client.post(
            f"/api/space/review/sessions/{merged_id}/split",
            json={"split_chunk_id": "c2"},
            headers=hdrs,
        )
        assert r_split.status_code == 200, r_split.text
        split_body = r_split.json()
        assert len(split_body["sessions"]) == 2
        assert split_body["sessions"][0]["chunk_ids"] == ["c0", "c1"]
        assert split_body["sessions"][1]["chunk_ids"] == ["c2"]
        assert split_body["sessions"][1]["speaker_map"].get("对方", {}).get("name") == "示例联系人"


@pytest.mark.asyncio(loop_scope="session")
async def test_r2_3_unified_title_and_summary_single_source_and_manual_lock(pool, clean, settings, monkeypatch):
    from test_review_module import OWNER_HEADERS, _setup_external_mocks
    _setup_external_mocks(monkeypatch)
    sealer = Sealer(settings.seal_key.get_secret_value())
    t0 = datetime(2026, 11, 23, 15, 0, tzinfo=JST)

    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO day_recordings (client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
               VALUES ('u-1', 'watch', $1, $2, $3, 'zh', $4, false, 'owner')""",
            t0, t0 + timedelta(minutes=20), DAY,
            sealer.seal("我：下周二把 GEO 报价方案和交付排期发过去。\n对方：好，收到就安排评审。"),
        )
        sessions = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        sid = sessions[0]["id"]

        # 写入 V3 精洗结果（尚未剖析）：标题应取 V3 精洗标题，摘要取 V3 摘要，并同步到一日总览/时间线
        chunks = await recording_text.load_chunks(conn, sealer, ["u-1"])
        turns, _ = review_hub.parse_transcript_turns(chunks, JST)
        v3 = tc.build_v3_clean(
            turns,
            {"title": "对GEO报价与排期", "summary": "确认下周二发 GEO 报价方案并安排评审。",
             "participants": [{"label": "我", "is_self": True}], "fixes": [],
             "sections": [{"from": 0, "to": 1, "kind": "topic", "keep": True, "title": "GEO排期"}]},
            {"sections": [{"title": "GEO排期", "from": 0, "to": 1, "entries": [
                {"speaker": "我", "is_self": True, "inferred": False, "time": "15:00", "idxs": [0], "text": "下周二把 GEO 报价方案和交付排期发过去。"},
            ]}]},
        )
        v3["input_hash"] = review_hub.turns_hash(turns)
        await conn.execute("UPDATE recording_sessions SET clean_sealed=$2 WHERE id=$1", sid, sealer.seal(json.dumps(v3, ensure_ascii=False)))

        synced_v3 = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        assert synced_v3[0]["title"] == "对GEO报价与排期"
        assert "确认下周二发 GEO 报价方案" in synced_v3[0]["summary"]

        # 一日总览时间线与 24h 时间账本同步展示同一标题与摘要
        tl = review_rhythm._build_day_timeline(events=[], places=[], sessions=synced_v3, day_notes=[], deliverables=[], talk_lines=[], journals=[])
        assert tl[0]["title"] == "对GEO报价与排期" and "确认下周二发 GEO 报价方案" in tl[0]["sub"]

    # 用户手动重命名后：title_manual=True，后续同步与剖析都不得覆盖手动标题；传空串可恢复自动标题
    s_app = settings.model_copy(update={"dev_owner": True})
    hdrs = {**OWNER_HEADERS, "Origin": s_app.origin}
    with TestClient(server.build_app(s_app), client=("127.0.0.1", 5000)) as client:
        r_ren = client.post(f"/api/space/review/sessions/{sid}/rename", json={"title": "我手动定的标题"}, headers=hdrs)
        assert r_ren.status_code == 200 and r_ren.json()["session"]["title"] == "我手动定的标题"
        assert r_ren.json()["session"]["title_manual"] is True

        async with pool.acquire() as conn:
            after_sync = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
            assert after_sync[0]["title"] == "我手动定的标题" and after_sync[0]["title_manual"] is True

        r_reset = client.post(f"/api/space/review/sessions/{sid}/rename", json={"title": ""}, headers=hdrs)
        assert r_reset.status_code == 200
        assert r_reset.json()["session"]["title"] == "对GEO报价与排期"
        assert r_reset.json()["session"]["title_manual"] is False
