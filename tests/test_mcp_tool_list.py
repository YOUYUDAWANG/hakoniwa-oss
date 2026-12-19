"""计划阶段 3.5：给虹夏（带 nijika 作用域的 key）列工具时，不列 alife_* 别名和家里出口闸本来就拦着的工具。
别的 key 照旧全列；不列不等于不能调。隐藏的名单要和出口闸拦着的一致（家里的闸改了，这里跟着改）。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from hakoniwa import mcp_tools, server
from hakoniwa.auth import create_key

ROOT = Path(__file__).resolve().parents[1]


def _exit_gate():
    spec = importlib.util.spec_from_file_location("exit_gate_for_tool_list", ROOT / "deploy" / "runtime" / "exit_gate" / "__init__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _tools(tc, key):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    h = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "Authorization": f"Bearer {key}"}
    r = tc.post("/mcp", json=body, headers=h)
    assert r.status_code == 200, r.text
    return {t["name"]: t for t in r.json()["result"]["tools"]}


@pytest.mark.asyncio(loop_scope="session")
async def test_her_tool_list_drops_aliases_and_blocked_tools(pool, clean, settings):
    async with pool.acquire() as c:
        her = await create_key(c, "nijika-brain", ["read", "sealed", "mail", "nijika"])
        agent = await create_key(c, "agent", ["read", "write", "sealed", "mail"])
    with TestClient(server.build_app(settings)) as tc:
        hers, theirs = _tools(tc, her), _tools(tc, agent)
        cinema = hers["hakoniwa_nijika_cinema"]
        assert {"op", "title", "season", "episode"} <= cinema["inputSchema"]["properties"].keys()
        assert all(k in cinema["description"] for k in ("item", "season", "episode", "submitted", "in_library"))
        assert "status 核对进库并返回可直接点播" not in cinema["description"]
    assert not [n for n in hers if n.startswith("alife_")]
    assert not [n for n in theirs if n.startswith("alife_")]
    assert not set(hers) & mcp_tools.HIDDEN_FOR_HER
    # Wave A + Wave G 回归：默认直接暴露全部已放开 hakoniwa_* 工具，且未开动态折叠时不暴露冗余元工具
    for expected in ("hakoniwa_nijika_context", "hakoniwa_list", "mail_read", "hakoniwa_add", "hakoniwa_update", "hakoniwa_atelier", "hakoniwa_nijika_dispatch"):
        assert expected in hers, expected
    assert "hakoniwa_get_tools" not in hers and "hakoniwa_call_tool" not in hers
    assert "hakoniwa_add" in theirs and "hakoniwa_list" in theirs
    assert len(hers) < len(theirs), (len(hers), len(theirs))


def test_hidden_list_matches_the_exit_gate():
    eg = _exit_gate()
    assert eg._INTERNAL_ONLY_MCP & set(mcp_tools.HIDDEN_FOR_HER) == {"hakoniwa_nijika_making", "hakoniwa_note_to_nijika"}
    assert "hakoniwa_add" not in mcp_tools.HIDDEN_FOR_HER and "hakoniwa_update" not in mcp_tools.HIDDEN_FOR_HER
    # 动态元工具已彻底退役删除，注册表内不再残留
    reg = set(mcp_tools.mcp._tool_manager._tools.keys())
    assert "hakoniwa_get_tools" not in reg and "hakoniwa_call_tool" not in reg
