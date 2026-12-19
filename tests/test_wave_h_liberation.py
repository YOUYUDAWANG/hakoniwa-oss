"""Wave H 回归测试：守住回忆、录音、日页、账本、采集与诚实报错。"""
from __future__ import annotations

import importlib.util
import subprocess
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import (
    backfill,
    cellar,
    daytalk,
    finance,
    life_recall,
    mail,
    ops_health,
    quotas,
    review_day24,
    review_hub,
    screen_time,
    transcript_clean,
    wechat_archive,
)

TZ = ZoneInfo("Asia/Tokyo")


def test_review_hub_classify_and_dedupe_and_cut_digest():
    # 短句不再因 20 字或「帮我/测试」前缀被错杀成 noise
    short_turn = [{"idx": 0, "text": "帮我记下明天交论文", "raw_speaker": "我", "is_self": True, "has_explicit_speaker": True}]
    kind, _ = review_hub.classify_session_kind(short_turn, short_turn[0]["text"], flagged=False)
    assert kind == "monologue"

    # fanear 去重必须存在真实重叠（ov > 0），不能仅凭开始时间差 <= 120s 删掉非重叠录音
    t0 = datetime(2026, 11, 20, 10, 0, tzinfo=TZ)
    chunks = [
        {"client_id": "gdrive:1", "device": "watch", "started_at": t0, "ended_at": t0 + timedelta(seconds=30)},
        {"client_id": "fanear:2", "device": "饭耳", "started_at": t0 + timedelta(seconds=90), "ended_at": t0 + timedelta(seconds=150)},
    ]
    kept = review_hub._dedupe_overlapping_fanear_chunks(chunks)
    assert [c["client_id"] for c in kept] == ["gdrive:1", "fanear:2"]

    # _chunk_cut_digest 保留声纹误判为 nonspeech 但已有清晰长句转写的行
    ch = {
        "client_id": "c1",
        "sentences": [
            {"seq": 0, "speaker": "S01", "voice_label": "nonspeech", "text": "今天和及川老师讨论了论文第三章的实验设计方案"},
            {"seq": 1, "speaker": "S01", "voice_label": "nonspeech", "text": "嗯"},
        ],
    }
    digest_txt, _ = review_hub._chunk_cut_digest(ch)
    assert "论文第三章" in digest_txt


def test_review_hub_anchor_preserves_verbatim_and_ja_without_self_or_25pct_gate():
    turns = [
        {"idx": 0, "text": "我刚刚用日语说確認しますか感觉有点生硬", "speaker_label": "S01", "raw_speaker": "S01", "is_self": False, "person_id": None},
    ]
    llm_raw = {
        "conclusions": [{"text": "讨论了日语敬语表达", "turn_idx": 0, "quote_anchor": "模型改写的句子"}],
        "four_dimensions": {
            "my_expression": {
                "conclusion_first": {"verdict": "先给结论更好", "opening_rewrite": "先把问题说清楚", "turn_idx": 0, "quote_anchor": "模型改写"},
                "hedging_and_fillers": [],
                "ja_corrections": [{"hint": "更礼貌的委托说法", "natural_ja": "ご確認いただけますでしょうか", "why": "商务敬语", "turn_idx": 0, "quote_anchor": "確認しますか"}],
            }
        },
    }
    verified = review_hub.validate_and_anchor_analysis(
        llm_raw, turns=turns, full_text=turns[0]["text"], session_kind="monologue", ja_active=False, history_catalog={},
    )
    # 即使没有绑定本人声纹，也不抹掉 my_expression；即使 ja_active=False，也不抹掉 ja_corrections
    assert verified["four_dimensions"]["my_expression"]["conclusion_first"] is not None
    assert len(verified["four_dimensions"]["my_expression"]["ja_corrections"]) == 1
    assert verified["four_dimensions"]["my_expression"]["ja_corrections"][0]["original"] == "確認しますか"
    # turn_idx 回锚时 matched_quote 必须是原话逐字文本，不拿模型改写冒充原话
    assert verified["conclusions"][0]["quote_anchor"] == turns[0]["text"]


def test_transcript_clean_batch_size_no_fake_filler_no_fake_idx0():
    assert transcript_clean.DIALOGUE_BATCH_CHARS == 5000 and transcript_clean.DIALOGUE_BATCH_TURNS == 160
    assert not hasattr(transcript_clean, "_PURE_FILLER_RE")
    turns = [
        {"idx": 0, "text": "第一句讨论了方案细节", "time_label": "10:00", "speaker_label": "我"},
        {"idx": 1, "text": "明天三点见", "time_label": "10:01", "speaker_label": "对方"},
    ]
    clean = {
        "dialogue": {
            "version": 3,
            "sections": [{"title": "主题", "entries": [{"speaker": "我", "text": "没有锚点的整理句", "idxs": []}]}],
        }
    }
    lines = transcript_clean.script_lines_from_dialogue(clean, turns)
    assert lines is not None
    assert not any(ln.startswith("[0]") for ln in lines)


def test_daytalk_norm_and_trim_preserves_full_lines():
    assert daytalk._norm("今天，很开心！") == daytalk._norm("今天很开心")
    long_row = {"run_id": 1, "at": "10:00", "text": "甲" * (daytalk.MAX_LINE + 50)}
    kept, dropped = daytalk.trim([long_row])
    assert dropped == 0
    assert len(kept[0]["text"]) == daytalk.MAX_LINE
    assert kept[0]["text"].endswith("…")


def test_screen_time_phone_spans_in_matches_live_gap_before_synced_until():
    lo = datetime(2026, 11, 20, 0, 0, tzinfo=TZ)
    hi = lo + timedelta(days=1)
    h10 = lo + timedelta(hours=10)
    st = screen_time.ScreenTime(
        start=lo,
        end=hi,
        mac={},
        phone={h10: screen_time.Hour(start=h10, minutes=12.0, apps={"微信": 12.0}, source=screen_time.LIVE, devices=frozenset(), hosts=frozenset())},
        phone_synced_until=lo + timedelta(hours=20),
        phone_live_spans=(("微信", h10 + timedelta(minutes=5), h10 + timedelta(minutes=17)),),
    )
    spans = st.phone_spans_in(lo, hi, TZ)
    assert len(spans) == 1
    assert spans[0][0] == "微信"


def test_review_day24_reads_git_commits_and_marks_unsynced():
    win_lo = datetime(2026, 11, 20, 0, 0, tzinfo=TZ)
    win_hi = win_lo + timedelta(days=1)
    res = review_day24.build_day_24h_reconstruction(
        win_lo=win_lo, win_hi=win_hi, now_loc=win_hi,
        sleep_spans=[],
        mac_slot_min={10: 45.0}, mac_slot_apps={10: {"Cursor": 45.0}}, mac_synced=True,
        phone_slot_min={}, phone_slot_app={}, phone_slot_live={}, phone_live_spans=[],
        phone_horizon=win_lo + timedelta(hours=12),
        places=[], footprints=None, sessions=[], events=[], deliverables=[],
        talk_lines=[], tx_items=[],
        computer_detail={"git_commits": [{"repo": "hakoniwa", "sha": "abcdef1234", "at": (win_lo + timedelta(hours=10, minutes=15)).isoformat(), "subject": "wave h"}]},
    )
    # 15:00 超出 phone_horizon 且 Mac 无记录：诚实标 unsynced，不假装 rest
    seg_15 = next(s for s in res["segments"] if s["start_time"] == "15:00")
    assert seg_15["track"] == "unsynced"
    # git_commits 能被正确挂载进对应时间块
    blocks = res.get("day_blocks") or []
    all_comps = [c for blk in blocks for c in blk.get("companions") or []]
    assert any(c.get("kind") == "git" and "wave h" in c.get("title", "") for c in all_comps)


def test_recall_wechat_backfill_mail_finance_quotas_ops_collector():
    # life_recall 不再删掉「会议」「录音」
    terms = life_recall.recording_content_terms("上次会议录音里的方案")
    assert "会议录音里的方案" in terms or any("会议" in t for t in terms)

    # wechat_archive 保留事件占位符
    assert not wechat_archive._PLACEHOLDER_ONLY_RE.match("[语音通话]")
    assert not wechat_archive._PLACEHOLDER_ONLY_RE.match("[转账]")
    assert wechat_archive._PLACEHOLDER_ONLY_RE.match("[动画表情]")

    # backfill MIN_BODY 与单字别名保护
    assert backfill.MIN_BODY == 4
    known = backfill._Known([{"id": 1, "name": "张三", "aka": "三"}], [], [])
    assert known.person("王三五") is None
    assert known.person("张三") == 1

    # mail 查询不再排除 promotions/social，且保留附件信息
    assert "-category:promotions" not in mail.query(None)
    assert "-category:social" not in mail.query_all(None)
    gm = mail.gmail_content({
        "payload": {
            "mimeType": "multipart/mixed",
            "parts": [
                {"mimeType": "text/plain", "body": {"data": "SGVsbG8gd29ybGQh"}},
                {"mimeType": "application/pdf", "filename": "invoice.pdf", "body": {"size": 20480}},
            ],
        }
    })
    assert len(gm["attachments"]) == 1 and gm["attachments"][0]["name"] == "invoice.pdf"
    assert "[附件：invoice.pdf" in gm["text"]

    # finance 商家相容性校验
    assert not finance._merchants_compatible_for_dup("Lawson", "Starbucks", "manual")
    assert finance._merchants_compatible_for_dup("ローソン渋谷店", "ローソン", "manual")
    assert finance._merchants_compatible_for_dup("Apple Pay決済", "麦当劳", "manual")

    # quotas 反映 quota_runs 失败
    now_dt = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)
    q_row = {
        "service": "Grok", "name": "每周额度", "unit": "%", "remaining": Decimal("80"), "total": Decimal("100"),
        "warn_below": None, "resets_on": None, "resets_at": None, "reset_kind": "不重置",
        "auto_key": "grok:credits", "auto_error": "", "checked_at": now_dt, "archived": False,
    }
    judged = quotas.judge(q_row, date(2026, 11, 23), now_dt, run={"ok": False, "error": "grok 登录过期"})
    assert judged["status"] == "sync_error"
    assert "grok 登录过期" in (judged["stale"] or "")

    # collector 脱敏收窄：不再误杀包含 token/login/bank 的正常工作标题
    collector_path = Path(__file__).resolve().parent.parent / "deploy/mac/hakoniwa-collector.py"
    spec = importlib.util.spec_from_file_location("hk_collector_wave_h", collector_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    assert mod._clean_aw_label("Cursor", "Fix login flow & token counter") != ""
    assert mod._clean_aw_label("Safari", "Private Browsing - 隐私模式") == ""


@pytest.mark.anyio
async def test_cellar_decision_surfaces_nenrin_error_instead_of_404():
    class FailingNenrin:
        async def call_tool(self, *_a, **_kw):
            raise RuntimeError("connection refused")

        async def facts(self, **_kw):
            raise RuntimeError("connection refused")

    res = await cellar._sheet_decision(FailingNenrin(), "42")
    assert res is not None
    assert res.get("unavailable") is True
    assert "connection refused" in res.get("summary", "")


def test_ops_health_probe_s10_treats_runtime_error_as_fault(monkeypatch):
    monkeypatch.setattr(ops_health.shutil, "which", lambda _cmd: "/usr/bin/systemctl")
    monkeypatch.setattr(
        ops_health.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 1, "", "Failed to connect to bus"),
    )
    res = ops_health._probe_s10_local_sync()
    assert res["skipped"] == ""
    assert res["ok"] is False
    assert "exit 1" in res["error"]
