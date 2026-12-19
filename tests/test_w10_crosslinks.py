"""Wave 10 Batch 6 回归测试：跨项覆写与断链检视（crosslinks）+ 单一真源 MODEL_SPECS + 互引线索。"""
from __future__ import annotations

import base64
import os
from datetime import date

import pytest

from hakoniwa import db, insight, native_memory
from hakoniwa.seal import Sealer

PG_DSN = os.environ.get("HAKONIWA_TEST_DATABASE_URL") or os.environ.get("TEST_PG_DSN") or ""


def test_insight_models_uses_native_memory_single_source():
    assert insight.MODELS is native_memory.MODEL_SPECS
    ids = [m[0] for m in insight.MODELS]
    assert "crosslinks" in ids
    assert "brief" in ids


def test_extract_explicit_crossrefs_surfaces_cross_project_override():
    facts = [
        {
            "id": 5257,
            "project": "箱庭",
            "category": "decision",
            "evidence_date": "2026-12-01",
            "text": "曲绘歌词保留 6+1 套模式，默认留白随画。",
        },
        {
            "id": 5314,
            "project": "115、Emby 与网易爆米花个人媒体库",
            "category": "decision",
            "evidence_date": "2026-12-01",
            "text": "推翻当天稍早 ref 的决定，曲绘歌词最终收为四种模式、默认字幕。",
        },
        {
            "id": 5999,
            "project": "箱庭",
            "category": "decision",
            "evidence_date": "2026-12-05",
            "text": "自引 ref 与不存在的 #999999 不应产生误报。",
        },
    ]
    refs = native_memory.extract_explicit_crossrefs(facts)
    assert len(refs) == 1
    assert "覆写/收窄点名" in refs[0]
    assert "ref" in refs[0] and "ref" in refs[0]
    assert refs[0].index("ref") < refs[0].index("ref")


@pytest.mark.skipif(not PG_DSN, reason="需要真实 PG16")
@pytest.mark.asyncio
async def test_crosslinks_synthesis_pack_and_encrypted_roundtrip():
    await db.migrate(PG_DSN)
    pool = await db.create_pool(PG_DSN, 1, 2)
    sealer = Sealer(base64.b64encode(os.urandom(32)).decode("ascii"))

    long_tail = "边界补充：超过三百字以后的关键条款必须完整保留给检视模型查看。"
    long_fact_text = ("测试决定正文" * 60) + long_tail

    class FakeNenrin:
        async def facts(self, *, categories=None, limit=60):
            if categories == ["next"]:
                return [{
                    "id": 5579,
                    "project": "箱庭",
                    "category": "next",
                    "evidence_date": "2026-12-03",
                    "text": "验收外网入口落到 WSL 并完成登录。",
                }]
            return [
                {
                    "id": 5314,
                    "project": "媒体库",
                    "category": "decision",
                    "evidence_date": "2026-12-01",
                    "text": "推翻 ref，改为四种模式默认字幕。",
                },
                {
                    "id": 5257,
                    "project": "箱庭",
                    "category": "decision",
                    "evidence_date": "2026-12-01",
                    "text": long_fact_text,
                },
            ]

    captured: dict[str, str] = {}

    async def fake_ask(purpose: str, sys_p: str, usr_p: str) -> str:
        captured["purpose"] = purpose
        captured["usr_p"] = usr_p
        return "1. ref（12-01，媒体库）点名推翻 ref（12-01，箱庭）。最强反例：可能分别作用于不同端。"

    try:
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM native_insights WHERE id='crosslinks'")
        res = await native_memory.synthesize(
            pool, sealer, FakeNenrin(), fake_ask, "crosslinks",
            today_d=date(2026, 12, 6), force=True,
        )
        assert res["ok"] is True and res["id"] == "crosslinks"
        assert long_tail in captured["usr_p"]
        assert "ref" in captured["usr_p"]
        assert "显式点名互引线索" in captured["usr_p"]

        read_out = await native_memory.read_models(pool, sealer, model_id="crosslinks")
        assert read_out["id"] == "crosslinks"
        assert "ref" in read_out["content"]
    finally:
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM native_insights WHERE id='crosslinks'")
        await pool.close()
