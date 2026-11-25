"""hakoniwa_nijika_note(op='list', key=...) 按 key 精确返回一条。

未传 key 或 key='' 仍列出全部，避免旧调用被收窄。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from hakoniwa import nijika_mcp
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope="session")
async def test_note_list_returns_one_key_or_empty_and_keeps_full_list(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO butler_notes(key, body, by_user, updated_at) VALUES
               ('finance:yahoo-fleama-ledger', $1, false, '2026-11-13 01:00:00+00'),
               ('lesson:focused-retrieval', $2, true, '2026-11-12 01:00:00+00')""",
            sealer.seal("雅虎煤炉账已核对"),
            sealer.seal("先按 key 定向读，不要把别的笔记一起拉回来"),
        )
    who = SimpleNamespace(kind="key", can=lambda scope: True, can_any=lambda *scopes: True)
    st = SimpleNamespace(pool=pool, sealer=sealer)

    one = await nijika_mcp.nijika_note_op(st, who, op="list", key="lesson:focused-retrieval")
    assert one["ok"] is True
    assert [n["key"] for n in one["notes"]] == ["lesson:focused-retrieval"]
    assert one["notes"][0]["body"] == "先按 key 定向读，不要把别的笔记一起拉回来"
    assert one["notes"][0]["by_user"] is True
    assert "finance:yahoo-fleama-ledger" not in {n["key"] for n in one["notes"]}
    assert "雅虎煤炉账已核对" not in one["notes"][0]["body"]

    missing = await nijika_mcp.nijika_note_op(st, who, op="list", key="lesson:does-not-exist-check")
    assert missing == {"ok": True, "notes": []}

    prefix = await nijika_mcp.nijika_note_op(st, who, op="list", key="lesson")
    assert prefix == {"ok": True, "notes": []}

    blank = await nijika_mcp.nijika_note_op(st, who, op="list", key="   ")
    assert blank == {"ok": True, "notes": []}

    full = await nijika_mcp.nijika_note_op(st, who, op="list")
    empty_key = await nijika_mcp.nijika_note_op(st, who, op="list", key="")
    assert full["ok"] is True and empty_key["ok"] is True
    assert [n["key"] for n in full["notes"]] == ["lesson:focused-retrieval", "finance:yahoo-fleama-ledger"]
    assert [n["key"] for n in empty_key["notes"]] == [n["key"] for n in full["notes"]]
    assert [n["body"] for n in empty_key["notes"]] == [n["body"] for n in full["notes"]]
