"""学习向维度不跟高频表达习惯抢同一条 LIMIT 400；窗口没盖全时如实标 truncated。"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest

from hakoniwa import review_trends
from hakoniwa.seal import Sealer

TODAY = date(2026, 12, 5)


async def _session(conn, on_d: date) -> int:
    row = await conn.fetchrow(
        """INSERT INTO recording_sessions(session_key, on_date, started_at, ended_at)
           VALUES ($1, $2, $3, $3::timestamptz + interval '30 minutes') RETURNING id""",
        f"sk-floor-{on_d.isoformat()}",
        on_d,
        datetime.combine(on_d, datetime.min.time(), tzinfo=timezone.utc),
    )
    return int(row["id"])


@pytest.mark.asyncio(loop_scope="session")
async def test_ja_corrections_survive_habit_flood_and_mark_truncation(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        habit_rows = []
        for back in range(6):
            d = TODAY - timedelta(days=back)
            sid = await _session(conn, d)
            for k in range(70):
                habit_rows.append((
                    sid, d, f"口头禅{k}",
                    sealer.seal(json.dumps({"issue": f"嗯{k}次", "better": "停顿"}, ensure_ascii=False)),
                    f"h{back}-{k}",
                ))
        await conn.executemany(
            """INSERT INTO review_analysis_items
               (session_id, on_date, dimension, category, person_id, speaker_label,
                pattern_tag, summary_sealed, quote_hash)
               VALUES ($1,$2,'expression_habit','表达与口头禅',NULL,'我',$3,$4,$5)""",
            habit_rows,
        )
        old_d = TODAY - timedelta(days=10)
        old_sid = await _session(conn, old_d)
        ja_rows = []
        for k in range(12):
            ja_rows.append((
                old_sid, old_d, f"订正{k}",
                sealer.seal(json.dumps({"original": f"誤{k}", "natural_ja": f"正{k}"}, ensure_ascii=False)),
                f"j{k}",
            ))
        await conn.executemany(
            """INSERT INTO review_analysis_items
               (session_id, on_date, dimension, category, person_id, speaker_label,
                pattern_tag, summary_sealed, quote_hash)
               VALUES ($1,$2,'ja_correction','日语订正',NULL,'我',$3,$4,$5)""",
            ja_rows,
        )

        trends = await review_trends.build_audio_trends(conn, sealer, today_d=TODAY, days=30)
        assert trends["total_items"] == 432
        assert trends["sampled_items"] == 400
        assert trends["truncated"] is True
        assert "expression_habit" in trends["truncated_dimensions"]
        assert "ja_correction" not in trends["truncated_dimensions"]
        assert len(trends["ja_corrections"]) == 12
        assert {item["original"] for item in trends["ja_corrections"]} == {f"誤{k}" for k in range(12)}
        assert {item["natural_ja"] for item in trends["ja_corrections"]} == {f"正{k}" for k in range(12)}
        assert len(trends["expression_habits"]) == 12


@pytest.mark.asyncio(loop_scope="session")
async def test_small_window_is_not_marked_truncated(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        sid = await _session(conn, TODAY)
        await conn.execute(
            """INSERT INTO review_analysis_items
               (session_id, on_date, dimension, category, speaker_label, pattern_tag, summary_sealed, quote_hash)
               VALUES ($1,$2,'ja_correction','日语订正','我','订正',
                       $3,'jq1')""",
            sid, TODAY,
            sealer.seal(json.dumps({"original": "誤", "natural_ja": "正"}, ensure_ascii=False)),
        )
        trends = await review_trends.build_audio_trends(conn, sealer, today_d=TODAY, days=30)
        assert trends["total_items"] == 1
        assert trends["sampled_items"] == 1
        assert trends["truncated"] is False
        assert trends["truncated_dimensions"] == []
        assert len(trends["ja_corrections"]) == 1
        assert trends["ja_corrections"][0]["original"] == "誤"
