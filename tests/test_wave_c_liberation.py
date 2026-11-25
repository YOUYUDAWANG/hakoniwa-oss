"""Wave C 回归测试：录音复盘解绑、声纹不误杀长句、own_voice 不毁词、self_speaker 不清空分析、24h 时间轴去强压与模块外拆。"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from hakoniwa import (
    observatory,
    review_actions,
    review_day24,
    review_footprints,
    review_hub,
    review_rhythm,
    transcript_clean,
)

JST = ZoneInfo("Asia/Tokyo")


def test_own_voice_does_not_corrupt_user_compound_words():
    assert transcript_clean.own_voice("用户本人和同事讨论用户体验与新用户留存。") == "我和同事讨论用户体验与新用户留存。"
    assert transcript_clean.own_voice("提升用户转化和老用户回访。") == "提升用户转化和老用户回访。"


def test_voice_nonspeech_does_not_physically_delete_clear_long_speech():
    # R1-1：声纹降级为软参考，仅 <4 有效字或纯单双字拟声重复物理收起；有真实句子的无论声纹得分多高都送强模型裁决
    short_noise = {"idx": 0, "voice_kind": "nonspeech", "voice_score": 0.65, "text": "嗯嗯"}
    clear_quote = {"idx": 1, "voice_kind": "nonspeech", "voice_score": 0.98, "text": "做美容，一个三千一个五千"}
    snore_noise = {"idx": 2, "voice_kind": "nonspeech", "voice_score": 0.99, "text": "呼噜呼噜呼噜"}
    assert transcript_clean.is_hard_nonspeech(short_noise) is True
    assert transcript_clean.is_hard_nonspeech(clear_quote) is False
    assert transcript_clean.is_hard_nonspeech(snore_noise) is True

    pre = transcript_clean.voice_preclean([short_noise, clear_quote, snore_noise])
    by_idx = {r["idx"]: r for r in pre["turns"]}
    assert by_idx[0]["keep"] is False
    assert by_idx[1]["keep"] is True
    assert by_idx[2]["keep"] is False
    line = transcript_clean._script_line(clear_quote)
    assert "声纹提示:疑似非人声" in line and "三千" in line


def test_validate_and_anchor_analysis_keeps_my_expression_when_model_identifies_self_speaker():
    turns = [
        {"idx": 0, "speaker_label": "声音 29", "has_explicit_speaker": True, "is_self": False, "text": "我觉得我们下周先把原型跑通，然后再谈分成。"},
        {"idx": 1, "speaker_label": "声音 31", "has_explicit_speaker": True, "is_self": False, "text": "可以，那我们下周三再对一次进度。"},
    ]
    raw = {
        "self_speaker": "声音 29",
        "conclusions": [{"text": "先跑通原型再谈分成", "turn_idx": 0, "quote_anchor": "下周先把原型跑通"}],
        "four_dimensions": {
            "my_expression": {
                "conclusion_first": {"verdict": "先给前提再给结论，节奏清晰", "opening_rewrite": "下周先跑通原型，分成放到原型之后谈。", "turn_idx": 0, "quote_anchor": "下周先把原型跑通"},
                "hedging_and_fillers": [],
                "ja_corrections": [],
            },
            "my_gaps": {
                "items": [{"category": "漏追问", "point": "没明确周三交付验收标准", "remedy": "补发一条确认周三要看什么", "followup_draft": "周三我们重点验收哪两项？", "turn_idx": 0, "quote_anchor": "下周先把原型跑通"}],
            },
            "counterparty_gaps": {"items": []},
            "info_analysis": {"facts": [], "verify": [], "subtext": [], "delta": {"score": "high", "summary": "定下推进顺序"}},
        },
        "promises": [],
        "people_increments": [],
    }
    out = review_hub.validate_and_anchor_analysis(
        raw, turns=turns, full_text="", session_kind="substantive", ja_active=False, history_catalog={},
    )
    assert out["self_unidentified"] is False
    assert out["four_dimensions"]["my_expression"]["conclusion_first"] is not None
    assert len(out["four_dimensions"]["my_gaps"]["items"]) == 1


def test_deterministic_fallbacks_do_not_fabricate_hedging_or_preachy_mentor():
    turns = [
        {"idx": 0, "is_self": True, "speaker_label": "我", "text": "可能吧，我觉得这个方案大概吧可以试试看。"},
    ]
    det = review_hub._build_deterministic_session_analysis(
        session_kind="monologue", turns=turns, full_text=turns[0]["text"],
        ja_ratio=0.0, lang_hint="zh", on_d=date(2026, 11, 23), history_catalog={},
    )
    assert det["conclusions"] == []
    assert det["four_dimensions"]["my_expression"]["hedging_and_fillers"] == []

    mentor = review_hub._build_deterministic_mentor_critique(
        on_d=date(2026, 11, 23), is_today=True, events=[], carryovers=[{"title": "写论文", "overdue_days": 4}],
        mac_synced=True, mac_total_min=120, mac_deep_min=30, phone_synced=True, phone_min=100,
        sleep_hours=5.5, sessions=[], unapplied_promise_count=1, expense_jpy=0,
    )
    assert "虚假推进感" not in mentor["headline"]
    assert mentor["calibration"] == ""


def test_review_day24_no_forced_collapse_and_no_morning_buffer_label():
    assert observatory.classify_app("Cursor") == "deep_code"
    win_lo = datetime(2026, 11, 23, 0, 0, tzinfo=JST)
    # 模拟真实睡眠后 07:30 玩手机 30 分钟：不再臆测贴上「醒来缓冲」
    past_segs = []
    for q in range(32):
        if q < 30:
            past_segs.append({"idx": q, "track": "sleep", "mac_minutes": 0.0, "mac_kind": "rest", "phone_minutes": 0.0, "phone_app": "", "place": ""})
        else:
            past_segs.append({"idx": q, "track": "phone", "mac_minutes": 0.0, "mac_kind": "rest", "phone_minutes": 12.0, "phone_app": "微信", "place": ""})
    blocks = review_day24._synthesize_day_blocks(
        win_lo=win_lo,
        past_segs=past_segs,
        sleep_spans=[{"start": win_lo, "end": win_lo + timedelta(hours=7, minutes=30), "label": "睡眠"}],
        mac_slot_apps={},
        sessions=[],
        events=[],
        deliverables=[],
        talk_lines=[],
        resting_hr=60,
    )
    phone_blocks = [b for b in blocks if b["kind"] == "phone"]
    assert phone_blocks and all("醒来缓冲" not in b["badge"] and "醒来缓冲" not in b["title"] for b in phone_blocks)


def test_review_hub_split_modules_reexport_cleanly():
    assert review_hub.build_rhythm_review is review_rhythm.build_rhythm_review
    assert review_hub.build_footprints_review is review_footprints.build_footprints_review
    assert review_hub._load_gps_days_bundle is review_footprints._load_gps_days_bundle
    assert callable(review_actions.build_routes) and callable(review_actions.apply_review_item)


def test_classify_session_kind_recomputes_speech_text_and_keeps_unlabeled_multi_turn():
    # 硬非人声（<4 字或纯拟声重复）被过滤后，无实质话语的匿名短句不会误抬成 substantive
    turns_ns = [
        {"idx": 0, "voice_kind": "nonspeech", "voice_score": 0.98, "raw_speaker": "S01", "has_explicit_speaker": True, "is_self": False, "text": "呼噜呼噜呼噜"},
        {"idx": 1, "voice_kind": "other", "voice_score": 0.7, "raw_speaker": "S01", "has_explicit_speaker": True, "is_self": False, "text": "天气真不错啊"},
    ]
    kind_ns, _ = review_hub.classify_session_kind(turns_ns, "\n".join(t["text"] for t in turns_ns), flagged=False)
    assert kind_ns == "noise"

    # 没有说话人前缀的多行长录音不被误归为 monologue
    unlabeled_multi = [
        {"idx": i, "raw_speaker": "原声记录", "has_explicit_speaker": False, "is_self": False, "text": f"第{i}句，我们讨论一下下周实验和方案分工。"}
        for i in range(4)
    ]
    kind_multi, _ = review_hub.classify_session_kind(unlabeled_multi, "\n".join(t["text"] for t in unlabeled_multi), flagged=False)
    assert kind_multi == "substantive"
