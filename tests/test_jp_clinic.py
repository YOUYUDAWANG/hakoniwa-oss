"""Wave 12 回归测试：日语「空座位表达诊所」+ 回忆分寸防机械报幕。"""

from __future__ import annotations

import asyncio
import json

import pytest

from hakoniwa import jp_clinic, sense_distill
from hakoniwa.brain.llm import Config, Reply


def test_jp_clinic_local_fallback_detects_empty_seat():
    out = asyncio.run(
        jp_clinic.analyze_jp_expression(
            None,
            situation="熟人约这周吃饭但排满了",
            user_draft="ごめん、今週ちょっと忙しいから行けません。",
            audience="平辈熟人",
            goal_title="日语自然口语",
        )
    )
    assert out["source"] == "local"
    assert "ちょっと忙しい" in out["empty_seat"]
    assert len(out["contrasts"]) == 2
    assert all(c["jp"] and c["nuance"] for c in out["contrasts"])
    assert out["retell_prompt"]
    assert out["transfer_scene"]


def test_jp_clinic_rejects_empty_draft():
    with pytest.raises(ValueError, match="草稿"):
        asyncio.run(jp_clinic.analyze_jp_expression(None, situation="日常", user_draft="   "))


def test_jp_clinic_parses_llm_json(monkeypatch):
    sample = {
        "empty_seat": "大丈夫です",
        "why": "万能词容易让对方搞不清是安心还是婉拒。",
        "contrasts": [
            {"scene": "跟熟人报平安", "audience": "朋友", "jp": "こっちは全然平気だよ。", "nuance": "清楚松弛"},
            {"scene": "婉拒店员加购", "audience": "店员", "jp": "今はけっこうです。", "nuance": "礼貌干脆"},
        ],
        "retell_prompt": "选一边加上你的细节复述。",
        "transfer_scene": "换个新场景：刚淋完雨回家，朋友问要不要改天再聊。",
    }

    closed = []

    async def fake_chat(self, model, system, messages, tools, max_tokens=900, **kwargs):
        return Reply(text=json.dumps(sample, ensure_ascii=False), tool_calls=[], tokens_in=50, tokens_out=80)

    async def fake_aclose(self):
        closed.append(True)

    monkeypatch.setattr(jp_clinic.LLM, "chat", fake_chat)
    monkeypatch.setattr(jp_clinic.LLM, "aclose", fake_aclose)
    cfg = Config(
        kind="openai",
        base_url="https://example.invalid/v1",
        api_key="test-key",
        model_deep="m-deep",
        model_fast="m-fast",
        enabled=True,
    )
    out = asyncio.run(
        jp_clinic.analyze_jp_expression(cfg, situation="店员问要不要袋子", user_draft="大丈夫です")
    )
    assert out["source"] == "llm"
    assert out["empty_seat"] == "大丈夫です"
    assert len(out["contrasts"]) == 2
    assert out["contrasts"][1]["jp"] == "今はけっこうです。"
    assert closed == [True]


def test_sense_distill_witness_note_guards_against_robotic_provenance():
    src = open(sense_distill.__file__, encoding="utf-8").read()
    assert "不要每次回忆都机械报幕" in src
    assert "hit.witness" in src
    assert "标签本身也可能出错" in src
