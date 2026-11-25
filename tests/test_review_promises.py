"""复盘里的约定只认模型剖析、原话核对过的（2026-11-15 回归）。

11-14 三段录音，程序按「我来/我会/我给你」抓约定，抓到 8 条全是闲聊：「我来日本之前就知道了」「我给你拿红酒杯」……
一日复盘的收口胶囊又一键把其中 4 条写进了约定表，「待兑现挂账」里挂着「今日到期」。
没对上人的「说话人 0」「声音 29」也各生成了一条「记入往来」，点了就会多出一个叫「说话人 0」的人。
"""

from __future__ import annotations

from datetime import date, datetime
import json
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import life_recall, review_hub
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")
DAY = date(2026, 11, 14)

# 11-14 实际被当成约定的原话（人名换掉了）
JUNK_LINES = [
    "老周：太好了，太好了，这个特别好，这个而且就是我来日本之前就知道了，啊，而且我跟她也有个渊源。",
    "老周：也是小学同学，幼儿园到小学啊，这也是我来了之后才知道的，啊，所以这个",
    "声音 29：对。我东西就是。我东西就是，就只要只需要我来发货就好了，",
    "说话人 1：那我就拿，我来吧",
    "说话人 0：我给你拿红酒来，我给你拿红酒杯",
]


def _turns(lines: list[str]) -> list[dict]:
    chunk = {
        "id": 1, "client_id": "c1", "plain_transcript": "\n".join(lines), "lang": "zh", "flagged": False,
        "started_at": datetime(2026, 11, 14, 15, 9, tzinfo=JST), "ended_at": datetime(2026, 11, 14, 15, 40, tzinfo=JST),
    }
    turns, _ = review_hub.parse_transcript_turns([chunk], JST)
    return turns


def test_first_pass_does_not_guess_promises_from_chitchat() -> None:
    turns = _turns(JUNK_LINES)
    assert len(turns) == len(JUNK_LINES) and any(t["has_explicit_speaker"] for t in turns)
    out = review_hub._build_deterministic_session_analysis(
        session_kind="substantive", turns=turns, full_text="\n".join(JUNK_LINES), ja_ratio=0.0, lang_hint="zh",
        on_d=DAY, history_catalog={}, fanear_bodies=[],
    )
    assert out["promises"] == []
    # 没对上人物的说话人不生成「记入往来」
    assert out["people_increments"] == []


def test_stored_old_guesses_are_hidden_but_model_checked_ones_stay() -> None:
    old = {
        "source": "deterministic",
        "promises": [{"direction": "对方答应的", "what": JUNK_LINES[0], "item_key": "prom_other:x"}],
        "people_increments": [
            {"person_name": "说话人 0", "person_id": None, "summary": "与说话人 0对话：我给你拿红酒杯"},
            {"person_name": "示例联系人", "person_id": 7, "summary": "与示例联系人对话"},
        ],
    }
    shown = review_hub.trusted_analysis(old)
    assert shown["promises"] == []
    assert [p["person_name"] for p in shown["people_increments"]] == ["示例联系人"]
    assert old["promises"], "不改库里原来的对象"

    checked = {"source": "llm_verified", "promises": [{"direction": "我答应的", "what": "周三前把报价发给他"}],
               "people_increments": [{"person_name": "说话人 0", "person_id": None}]}
    assert review_hub.trusted_analysis(checked) is checked


@pytest.mark.asyncio(loop_scope="session")
async def test_daily_wrapup_never_offers_old_guessed_promises(pool, clean, settings) -> None:
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO day_recordings (client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
               VALUES ('junk-1', 'watch', $1, $2, $3, 'zh', $4, false, 'owner')""",
            datetime(2026, 11, 14, 15, 9, tzinfo=JST), datetime(2026, 11, 14, 15, 40, tzinfo=JST), DAY,
            sealer.seal("\n".join(JUNK_LINES)),
        )
        sessions = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        sid = next(s["id"] for s in sessions if s["session_kind"] != "noise")
        # 模拟 11-15 之前存下的初筛结果：库里还带着猜出来的约定
        old = {"source": "deterministic", "conclusions": [], "promises": [
            {"item_key": f"prom_other:{i}", "direction": "对方答应的", "what": ln, "quote_anchor": ln, "turn_idx": i}
            for i, ln in enumerate(JUNK_LINES)
        ], "people_increments": []}
        await conn.execute("UPDATE recording_sessions SET analysis_sealed=$2 WHERE id=$1", sid, sealer.seal(json.dumps(old, ensure_ascii=False)))

        snap = await review_hub.build_daily_review(
            conn, sealer, settings, on_d=DAY, today_d=DAY, now_dt=datetime(2026, 11, 14, 23, 0, tzinfo=JST),
        )
        kinds = [a["payload"]["kind"] for a in snap["wrapup_actions"]]
        assert "batch_promises" not in kinds
        assert "约定待记下" not in json.dumps(snap, ensure_ascii=False)

        listed = await review_hub.sync_recording_sessions(conn, sealer, settings, DAY)
        assert next(s for s in listed if s["id"] == sid)["promise_count"] == 0

        recall = await life_recall.search_recordings(conn, sealer, "红酒杯", limit=10)
        assert not any("对方答应的" in json.dumps(h, ensure_ascii=False) for h in recall["hits"])
