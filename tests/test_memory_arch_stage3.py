"""阶段 3 记忆与存储统一治理回归测试：
1. 观察记忆（context_builder）瘦身为纯近期热流：不再重复抄写 portrait_items、不生成伪反思区、排除 daytalk 聊天日记避免三重注入；
2. 随身笔记（butler_notes）拒绝 watch:/ops:/pm-digest:/issue:/nenrin:/t3: 等临时运维或已迁移前缀回流，正常长期规则与经验放行，已有旧条允许删除清理。
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from hakoniwa import context_builder as cb
from hakoniwa import daytalk, nijika_mcp
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope="session")
async def test_observational_memory_skips_portrait_and_daytalk_duplicates(pool, settings, clean):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await cb.set_mode(conn, "inject")
        # 1. 插入已确认画像（应由 portrait.block 单独权威注入，不应被热流重复抄写）
        await conn.execute(
            """INSERT INTO portrait_items(facet, text, quotes, status, created_on, seen_at)
               VALUES ('drive', $1, $2, 'confirmed', $3, $3)""",
            sealer.seal("喜欢大色块干净留白，讨厌发散乱菜单"),
            sealer.seal("[]"),
            date(2026, 11, 20),
        )
        # 2. 插入一条聊天生成日记（daytalk.SOURCE）与一条本人亲手日记
        await conn.execute(
            "INSERT INTO journal(on_date, body, created_by, source) VALUES ($1, $2, 'butler', $3)",
            date(2026, 11, 25),
            sealer.seal("今天聊到音乐播放器的整理版聊天日记"),
            daytalk.SOURCE,
        )
        await conn.execute(
            "INSERT INTO journal(on_date, body, created_by, source) VALUES ($1, $2, 'owner', 'manual')",
            date(2026, 11, 25),
            sealer.seal("傍晚在神田川边散步，思路突然通了"),
        )
        # 3. 模拟升级前残留的旧伪反思区，升级后应自动清空并递增 epoch
        await conn.execute(
            """INSERT INTO observational_memory(id, epoch, reflections_sealed, observations_sealed)
               VALUES (1, 1, $1, '')
               ON CONFLICT (id) DO UPDATE SET reflections_sealed = EXCLUDED.reflections_sealed""",
            sealer.seal('["旧伪反思尾巴"]'),
        )

        res = await cb.observe_incremental(conn, sealer, date(2026, 11, 26))
        assert res["ok"] is True and res["epoch"] >= 2
        built = await cb.build_for_user_chat(conn, sealer, user_text="今天怎么样", settings=settings, today_d=date(2026, 11, 26))
        joined = "\n".join(built.observations)
        assert "神田川边散步" in joined
        assert "整理版聊天日记" not in joined
        assert "大色块干净留白" not in joined
        assert built.reflections == []


@pytest.mark.asyncio(loop_scope="session")
async def test_butler_notes_blocks_transient_and_retired_prefixes_but_allows_valid_and_delete(pool, settings, clean):
    sealer = Sealer(settings.seal_key.get_secret_value())
    st = SimpleNamespace(pool=pool, sealer=sealer)

    for bad_key in ("watch:jihuanshe-20261126", "ops:daily-check", "pm-digest:2026-11-26", "issue:mail-err", "nenrin:42", "t3:peers"):
        out = await nijika_mcp._mcp_note_write(st, bad_key, "不应该塞进随身笔记的临时记录")
        assert out["ok"] is False, f"{bad_key} 应该被拒收"

    # 正常长期笔记继续放行
    ok_pref = await nijika_mcp._mcp_note_write(st, "pref:focus", "早上先处理一件主线再看琐事")
    ok_lesson = await nijika_mcp._mcp_note_write(st, "lesson:verify-live", "改完配置后先看实测结果再报喜")
    assert ok_pref["ok"] is True and ok_lesson["ok"] is True

    # 历史上已经落库的旧 watch: 笔记仍允许通过删除清理
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO butler_notes(key, body, by_user) VALUES ('watch:old-legacy', $1, false)",
            sealer.seal("历史旧盯梢"),
        )
    del_out = await nijika_mcp._mcp_note_write(st, "watch:old-legacy", "")
    assert del_out["ok"] is True and del_out["deleted"] is True
