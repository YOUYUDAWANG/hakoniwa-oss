"""人物别名只有一种拆法、一种写法（docs/backend-standard.md 规范 4，2026-11-15）。

回归：拆别名原来有 4 种写法，MCP 记往来和管家查重只认半角逗号，合并人物时却用全角逗号写回。
合并过、或用中文逗号填过别名的人，记往来和管家查重都认不出，会新建重复的人。
查人时 MCP 排除已归档的、管家不排除，两边口径不一。
"""

from __future__ import annotations

from datetime import date

import pytest

from hakoniwa import domains
from hakoniwa.auth import Principal
from hakoniwa import card_actions as actions
from hakoniwa.seal import Sealer


def test_split_and_join_aka():
    assert domains.split_aka("示例联系人，老华、Huawei/大华;小华；阿华  aw, 示例联系人") == ["示例联系人", "老华", "Huawei", "大华", "小华", "阿华", "aw"]
    assert domains.split_aka(None) == [] and domains.split_aka(" ,， ") == []
    assert domains.join_aka(["示例联系人", " 老华 ", "", "ＨＵＡＷＥＩ", "huawei"]) == "示例联系人，老华，ＨＵＡＷＥＩ"   # 忽略大小写和全半角去重
    assert domains.split_aka(domains.join_aka(["a", "b"])) == ["a", "b"]


def test_aka_has_ignores_width_and_case_and_keeps_names_with_spaces():
    assert domains.aka_has("示例联系人，老华", "老华")
    assert domains.aka_has("hua,Ｂｉｇ　Ｍｉｋｅ", "big mike")    # 别名里带空格的名字
    assert not domains.aka_has("示例联系人、太郎", "示例联系人 次郎")
    assert not domains.aka_has("", "老华") and not domains.aka_has("老华", "")


@pytest.mark.asyncio(loop_scope="session")
async def test_every_person_lookup_reads_aliases_the_same_way(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    pcol = domains.COLLECTIONS["people"]
    async with pool.acquire() as c:
        hw = await domains.create(c, pcol, {"name": "示例联系人", "aka": "示例联系人，老华、Huawei"}, sealer, "owner:me", "web")
        gone = await domains.create(c, pcol, {"name": "阿坤", "aka": "坤哥"}, sealer, "owner:me", "web")
        await c.execute("UPDATE people SET archived=true WHERE id=$1", gone["id"])
        for name in ("老华", "huawei", "示例联系人"):
            assert await domains.find_person(c, name) == hw["id"], name
            assert await actions._same_person(c, name) == hw["id"], name          # 管家加人前查重
        for name in ("阿坤", "坤哥"):   # 归档的人两边都不认
            assert await domains.find_person(c, name) is None
            assert await actions._same_person(c, name) is None
        # 经历里「一起的人」写别名也能挂上
        ev = await domains.create(c, domains.COLLECTIONS["life_events"], {"on_date": "2026-11-15", "title": "吃饭", "people": "老华"}, sealer, "owner:me", "web")
        assert await c.fetchval("SELECT person_id FROM event_people WHERE event_id=$1", ev["id"]) == hw["id"]


@pytest.mark.asyncio(loop_scope="session")
async def test_merged_person_is_found_by_the_merged_in_names(pool, clean, settings):
    """合并人物写回的别名，记往来和管家查重都认得出。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    env = actions.Env(sealer=sealer, nenrin=None, loop=None, today=date(2026, 11, 15))  # type: ignore[arg-type]
    owner = Principal("owner", "me", frozenset({"read", "write", "sealed"}), via="cookie")
    pcol = domains.COLLECTIONS["people"]
    async with pool.acquire() as c:
        keep = await domains.create(c, pcol, {"name": "示例联系人", "aka": "示例联系人"}, sealer, "owner:me", "web")
        drop = await domains.create(c, pcol, {"name": "老华", "aka": "Huawei、示例联系人"}, sealer, "owner:me", "web")
        await actions.execute(c, env, actions.parse({"type": "merge_people", "keep_id": keep["id"], "drop_id": drop["id"]}), owner, ref="merge:t")
        merged = await domains.get(c, pcol, keep["id"], sealer)
        assert merged["aka"] == "示例联系人，老华，Huawei"
        for name in ("老华", "Huawei", "示例联系人"):
            assert await domains.find_person(c, name) == keep["id"], name
            assert await actions._same_person(c, name) == keep["id"], name
