"""阶段 2 录音主源、声纹闭环、清洗防线与跨场剖析趋势回归测试。"""

from __future__ import annotations

import base64
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import recording_text, review_hub, transcript_clean as tc
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")
SEALER = Sealer(base64.b64encode(b"2" * 32).decode())


def test_accept_tidy_blocks_substantive_short_delete_and_runaway_expansion():
    # 实质短句（<=12字）绝不允许被清空成 filler
    assert tc.accept_tidy("明天三点开会我来付钱", "") is None
    # 纯语气词/应声仍可收起
    assert tc.accept_tidy("嗯嗯好的", "") == ("", True)
    assert tc.accept_tidy("对对对", "") == ("", True)
    # W2-2：允许跨语种谐音纠错（字符重合度低也放行），同时拦截凭空大幅扩写（>3x + 20）
    assert tc.accept_tidy("卡拉OK", "唐揚げ") == ("唐揚げ", False)
    assert tc.accept_tidy("好的", "好的" + "凭空编造的话" * 20) is None
    # 正常同音纠错+加标点放行
    assert tc.accept_tidy("我们下周把实验数据整理好发给导师看", "我们下周把实验数据整理好，发给导师看。") == (
        "我们下周把实验数据整理好，发给导师看。",
        False,
    )
    # 〔听不清〕标记允许放行
    assert tc.accept_tidy("啊啊那个西里巴拉咕噜", "〔听不清〕") == ("〔听不清〕", False)


def test_v3_dialogue_clean_splits_mixed_speakers_and_folds_chitchat():
    turns = [
        {"idx": 0, "time_label": "17:18", "speaker_label": "多人混着说", "is_self": False, "text": "没有碟子给隔壁偷几个"},
        {"idx": 1, "time_label": "17:25", "speaker_label": "多人混着说", "is_self": False, "text": "店是亚马逊的店什么店EBAY哦美国那个"},
        {"idx": 2, "time_label": "17:26", "speaker_label": "说话人", "is_self": False, "text": "一个三千块钱一个五千块钱"},
    ]
    plan = {
        "title": "eBay合作与外包报价",
        "summary": "我和示例联系人边吃烤串边聊 eBay 合作和小程序外包报价。",
        "participants": [
            {"label": "我（推断）", "is_self": True, "clues": "聊 eBay"},
            {"label": "示例联系人", "is_self": False, "clues": "聊外包"},
        ],
        "fixes": [{"heard": "EBAY", "should": "eBay", "certain": True}],
        "sections": [
            {"from": 0, "to": 0, "kind": "chitchat", "keep": False, "title": "饭桌拿碟子"},
            {"from": 1, "to": 2, "kind": "topic", "keep": True, "title": "eBay与报价"},
        ],
        "_model": "m-deep",
    }
    dialogue_raw = {
        "sections": [{
            "title": "eBay与报价",
            "from": 1,
            "to": 2,
            "entries": [
                {"speaker": "示例联系人（推断）", "is_self": False, "inferred": True, "time": "17:25", "idxs": [1], "text": "是亚马逊的店？什么店？"},
                {"speaker": "我", "is_self": True, "inferred": True, "time": "17:25", "idxs": [1], "text": "eBay，美国那个。"},
                {"speaker": "示例联系人", "is_self": False, "inferred": True, "time": "17:26", "idxs": [2], "text": "一个三千块钱，一个五千块钱。"},
            ],
        }],
        "_model": "m-deep",
        "batches": 1,
        "failed_batches": 0,
    }
    clean = tc.build_v3_clean(turns, plan, dialogue_raw, user_note="我和示例联系人在西池袋吃烤串")
    assert tc.dialogue_ready(clean) is True and tc.tidy_complete(clean) is True
    assert tc.derive_clean_title(clean) == "eBay合作与外包报价"
    dlg = clean["dialogue"]
    assert dlg["participants"][0]["label"] == "我"             # 去掉括号后缀
    assert dlg["sections"][0]["entries"][0]["speaker"] == "示例联系人"
    assert len(dlg["dropped"]) == 1 and dlg["dropped"][0]["scene"] == "chitchat"
    assert clean["turns"][0]["keep"] is False and clean["turns"][1]["keep"] is True
    assert "示例联系人：是亚马逊的店？什么店？\n我：eBay，美国那个。" == clean["turns"][1]["tidy"]
    lines = tc.script_lines_from_dialogue(clean, turns)
    assert lines and any("[1] (17:25) 示例联系人 [推断]：是亚马逊的店？什么店？" in ln for ln in lines)


def test_tidy_complete_requires_brief_for_long_session_and_preserves_existing():
    turns = [{"idx": i, "text": f"第{i}句测试对话内容很长", "speaker_label": "我"} for i in range(10)]
    clean = tc.empty_clean(turns)
    clean["source"] = "llm_clean"
    for r in clean["turns"]:
        r["scene"] = "conversation"
        r["keep"] = True
    tc.apply_tidy(clean, turns, {i: f"第{i}句测试对话内容很长。" for i in range(10)}, model="m", batches=1, failed_batches=0)
    # 长场次没有通读摘要（brief）不能算 v2 完成
    assert tc.tidy_complete(clean) is False
    clean["brief"] = {"summary": "我和朋友讨论实验方案和下周安排。", "fixes": []}
    assert tc.tidy_complete(clean) is True

    # 增量补齐模式保留已有成功行
    partial = tc.empty_clean(turns)
    partial["source"] = "llm_clean"
    for r in partial["turns"]:
        r["scene"] = "conversation"
        r["keep"] = True
    tc.apply_tidy(partial, turns, {0: "第0句测试对话内容很长。"}, model="m", batches=2, failed_batches=1)
    tc.apply_tidy(partial, turns, {1: "第1句测试对话内容很长。"}, model="m", batches=1, failed_batches=0, preserve_existing=True)
    by_idx = {r["idx"]: r for r in partial["turns"]}
    assert by_idx[0].get("tidy") == "第0句测试对话内容很长。"
    assert by_idx[1].get("tidy") == "第1句测试对话内容很长。"


def test_voiceprint_priority_beats_stale_fanear_speaker_map():
    names = {"people": {7: "林小姐", 9: "陈先生"}, "aliases": {}}
    smap = {"旧饭耳标签": {"person_id": 9, "name": "陈先生", "is_self": False}}
    line = {
        "who": "声纹 15",
        "unit": {"voice_id": 15, "voice_person": 7, "voice_name": "林小姐", "fanear_who": "旧饭耳标签"},
    }
    label, is_self = recording_text._name(line, smap, names)
    assert label == "林小姐" and is_self is False


def test_validate_analysis_blocks_self_expression_when_zero_self_turns():
    turns = [
        {"idx": 0, "speaker_label": "对方A", "is_self": False, "text": "下周三之前我们把接口文档发给你确认一下。"},
        {"idx": 1, "speaker_label": "对方B", "is_self": False, "text": "好的，到时候我们再对一遍上线排期。"},
    ]
    full_text = "\n".join(f"{t['speaker_label']}：{t['text']}" for t in turns)
    raw = {
        "conclusions": [{"text": "下周三前发接口文档", "quote_anchor": "下周三之前我们把接口文档发给你确认一下"}],
        "four_dimensions": {
            "my_expression": {
                "conclusion_first": {"verdict": "没先说结论", "opening_rewrite": "直接说", "quote_anchor": "下周三之前我们把接口文档发给你确认一下"},
                "hedging_and_fillers": [{"issue": "口头禅", "better": "去掉", "quote_anchor": "下周三之前我们把接口文档发给你确认一下"}],
                "ja_corrections": [],
            },
            "my_gaps": {"items": [{"category": "漏追问", "point": "没问截止时间", "quote_anchor": "好的，到时候我们再对一遍上线排期"}]},
            "counterparty_gaps": {"items": [{"category": "回避焦点", "speaker": "对方A", "point": "未给明确负责人", "quote_anchor": "下周三之前我们把接口文档发给你确认一下"}]},
            "info_analysis": {"facts": [], "verify": [], "subtext": [], "delta": {"score": "high", "summary": "明确了节点"}},
        },
        "promises": [],
        "people_increments": [],
    }
    out = review_hub.validate_and_anchor_analysis(
        raw,
        turns=turns,
        full_text=full_text,
        session_kind="substantive",
        ja_active=False,
        history_catalog={},
    )
    assert out["self_unidentified"] is True
    # Wave H：声纹未绑定本人（person_id 为空）时不再整块抹掉 my_expression/my_gaps；仅当锚点明确是已绑定他人（person_id 存在）时才拦截
    assert out["four_dimensions"]["my_expression"]["conclusion_first"] is not None
    assert len(out["four_dimensions"]["my_expression"]["hedging_and_fillers"]) == 1
    assert len(out["four_dimensions"]["my_gaps"]["items"]) == 1
    assert len(out["four_dimensions"]["counterparty_gaps"]["items"]) == 1

    bound_other_turns = [{**t, "person_id": 99} for t in turns]
    out_bound = review_hub.validate_and_anchor_analysis(
        raw,
        turns=bound_other_turns,
        full_text=full_text,
        session_kind="substantive",
        ja_active=False,
        history_catalog={},
    )
    assert out_bound["four_dimensions"]["my_expression"]["conclusion_first"] is None
    assert out_bound["four_dimensions"]["my_expression"]["hedging_and_fillers"] == []
    assert out_bound["four_dimensions"]["my_gaps"]["items"] == []


@pytest.mark.asyncio(loop_scope="session")
async def test_phase2_db_cuts_trends_and_voice_stale_flow(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    today_d = date(2026, 11, 19)
    async with pool.acquire() as c:
        # 1. review_day_cuts 独立表读写与并发合并
        await c.execute(
            """INSERT INTO review_day_cuts(on_date, cuts_json, updated_by)
               VALUES ($1, '{"c2":{"after":"c1","same":true}}'::jsonb, 'test')""",
            today_d,
        )
        cuts = await review_hub._load_cuts(c, today_d)
        assert cuts["c2"]["same"] is True

        # 2. 写入一条场次并同步分析条目，验证跨场趋势接口聚合
        sid = await c.fetchval(
            """INSERT INTO recording_sessions
               (session_key, on_date, started_at, ended_at, session_kind, chunk_ids, title, analysis_sealed)
               VALUES ('sk-trend-1', $1, $2, $3, 'substantive', ARRAY['gdrive:f1'], $4, $5)
               RETURNING id""",
            today_d,
            datetime(2026, 11, 19, 10, 0, tzinfo=JST),
            datetime(2026, 11, 19, 10, 30, tzinfo=JST),
            sealer.seal("测试场次"),
            "",
        )
        sample_analysis = {
            "source": "llm_verified",
            "four_dimensions": {
                "my_expression": {
                    "hedging_and_fillers": [{"issue": "反复说那个", "better": "直接陈述", "quote_anchor": "那个我先说一下"}],
                    "ja_corrections": [{"original": "確認しますか", "hint": "用更柔和的委托句", "natural_ja": "ご確認いただけますでしょうか", "why": "商务敬语更自然"}],
                },
                "my_gaps": {"items": [{"category": "漏追问", "point": "未确认交付日期", "remedy": "追问具体日期", "quote_anchor": "好的我知道了"}]},
                "counterparty_gaps": {"items": [{"category": "回避焦点", "speaker": "张三", "point": "绕开了预算问题", "quote_anchor": "之后再看吧"}]},
            },
        }
        await review_hub._sync_analysis_items(c, sealer, sid, today_d, sample_analysis)
        trends = await review_hub.build_audio_trends(c, sealer, today_d=today_d, days=30)
        assert trends["sessions_covered"] == 1
        assert trends["my_gaps_top"] == [{"category": "漏追问", "count": 1}]
        assert len(trends["ja_corrections"]) == 1
        assert trends["counterparty_patterns"][0]["speaker"] == "张三"
