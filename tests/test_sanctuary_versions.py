"""计划阶段 6.3：她的作品留版本，能退回上一版。

以前改一次作品 version 加一，但旧代码直接被盖掉。现在内容要被盖掉之前存一份（每件留最近 10 版），
「退回上一版」把上一版放回去、记成新的一版（退回本身还能再退）。只改「看过」「喜欢」这类不算新版本。
"""

from __future__ import annotations

import pytest

from hakoniwa import sanctuary


@pytest.mark.asyncio(loop_scope="session")
async def test_update_keeps_old_version_and_revert_brings_it_back(pool, clean):
    async with pool.acquire() as c:
        v1 = await sanctuary.create_creation(c, slug="calc", kind="mini_tool", title="汇率小算盘", code_html="<p>v1</p>")
        assert v1["version"] == 1
        v2 = await sanctuary.update_creation(c, "calc", code_html="<p>v2</p>")
        assert v2["version"] == 2
        await sanctuary.mark_seen(c, "calc")                                      # 看过不算新版本
        await sanctuary.update_creation(c, "calc", pinned=True)                    # 只改钉不钉也不存一版
        assert [v["version"] for v in await sanctuary.list_versions(c, "calc")] == [1]

        back = await sanctuary.revert_creation(c, "calc")
        assert back["reverted_to"] == 1 and back["version"] == 4          # 改钉不钉时版本号照旧会加一（原有行为），但没存一份
        assert (await sanctuary.require_creation(c, "calc"))["code_html"] == "<p>v1</p>"
        assert [v["version"] for v in await sanctuary.list_versions(c, "calc")] == [3, 1]

        again = await sanctuary.revert_creation(c, "calc")                         # 退回也能再退：回到 v2 的内容
        assert again["reverted_to"] == 3
        assert (await sanctuary.require_creation(c, "calc"))["code_html"] == "<p>v2</p>"

        # 用 create 同一个 slug 覆盖（她常这样改）也先存旧的
        await sanctuary.create_creation(c, slug="calc", kind="mini_tool", title="汇率小算盘", code_html="<p>v5</p>")
        assert (await sanctuary.list_versions(c, "calc"))[0]["version"] == 5


@pytest.mark.asyncio(loop_scope="session")
async def test_nothing_to_revert_and_only_ten_kept(pool, clean):
    async with pool.acquire() as c:
        await sanctuary.create_creation(c, slug="note", kind="interactive_note", title="便签", code_html="<p>0</p>")
        with pytest.raises(sanctuary.SanctuaryError, match="没有更早的版本"):
            await sanctuary.revert_creation(c, "note")
        for i in range(1, 14):
            await sanctuary.update_creation(c, "note", code_html=f"<p>{i}</p>")
        kept = [v["version"] for v in await sanctuary.list_versions(c, "note")]
        assert len(kept) == sanctuary.KEEP_VERSIONS and kept[0] == 13 and kept[-1] == 4


@pytest.mark.asyncio(loop_scope="session")
async def test_her_tool_can_revert(pool, clean, settings):
    from hakoniwa.seal import Sealer
    seal = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await sanctuary.create_creation(c, slug="todo", kind="mini_tool", title="清单", code_html="<p>a</p>")
        await sanctuary.update_creation(c, "todo", code_html="<p>b</p>")
        out = await sanctuary.handle_mcp_sanctuary_op(c, seal, "revert", slug="todo")
        assert out["ok"] and out["reverted"]["reverted_to"] == 1
        vs = await sanctuary.handle_mcp_sanctuary_op(c, seal, "versions", slug="todo")
        assert [v["version"] for v in vs["versions"]] == [2, 1]
