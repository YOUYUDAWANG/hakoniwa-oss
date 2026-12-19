"""自留地：迁移里放进去的两件种子是样品，不是虹夏做的（2026-11-12）。

审查时线上自留地只有这两件，界面写的是「虹夏的手作」，台面上还亮着「2 新」。
用户要的是「一块她的自留地 能直接把惊喜给我」：样品照实标出来，台面只为她自己做的东西亮。"""

from __future__ import annotations

import pytest

from hakoniwa import living_desk, sanctuary
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope="session")
async def test_seed_creations_are_marked_as_samples_and_do_not_light_up_the_desk(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        listed = await sanctuary.list_creations(conn)
        assert {c["slug"] for c in listed} == set(sanctuary.SAMPLE_SLUGS)
        assert all(c["is_sample"] for c in listed)
        assert (await sanctuary.get_creation(conn, "movie-scratch"))["is_sample"] is True

        # 只有样品：台面上不出现「自留地有新东西」，也不编一个不存在的「窗台微风与八音盒」
        assert await living_desk._build_live_sanctuary_peek(conn, sealer) == {}

        # 台面清单里存着旧的提示（摆的那一刻亮着的是样品）：读台面时按现在的状态来，不显示
        await living_desk.update_desk_manifest(
            conn, sealer,
            manifest={"lead_compass": {"title": "先看发表稿"}, "curated_cards": [],
                      "sanctuary_peek": {"slug": "currency-calc", "title": "代购汇率速算器", "unseen_count": 2}},
            reason_note="只放一件", actor="nijika", today_d=__import__("datetime").date(2026, 11, 12),
        )
        snap = await living_desk.get_desk_snapshot(conn, sealer, today_d=__import__("datetime").date(2026, 11, 12))
        assert snap["manifest"]["sanctuary_peek"] == {}

        # 她自己做了一件：这时才亮，而且只数她做的
        made = await sanctuary.create_creation(
            conn, slug="rainy-day-list", kind="surprise", title="下雨天的三首歌",
            code_html="<p>给你留的</p>", nijika_words="昨晚听你说睡不着，挑了三首慢的。",
        )
        assert (await sanctuary.get_creation(conn, made["id"]))["is_sample"] is False
        peek = await living_desk._build_live_sanctuary_peek(conn, sealer)
        assert peek["slug"] == "rainy-day-list" and peek["title"] == "下雨天的三首歌"
        assert peek["nijika_words"] == "昨晚听你说睡不着，挑了三首慢的。"
        assert peek["unseen_count"] == 1

        # 他看过以后就不再提；她自由时间里写的东西（briefs）也不会被程序拿来顶上
        await sanctuary.mark_seen(conn, made["id"])
        await conn.execute(
            "INSERT INTO briefs(kind, title, body, on_date) VALUES ('自由时间制物', $1, $2, CURRENT_DATE)",
            sealer.seal("旧日记回填数据对账与瘦身底稿"), sealer.seal("内部底稿"),
        )
        assert await living_desk._build_live_sanctuary_peek(conn, sealer) == {}
