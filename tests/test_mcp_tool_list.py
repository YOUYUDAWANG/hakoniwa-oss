"""计划阶段 3.5：给助手（带 nijika 作用域的 key）列工具时，不列 alife_* 别名和家里出口闸本来就拦着的工具。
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
    spec = importlib.util.spec_from_file_location("exit_gate_for_tool_list", ROOT / "deploy" / "agent_host_15" / "exit_gate" / "__init__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _names(tc, key):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    h = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "Authorization": f"Bearer {key}"}
    r = tc.post("/mcp", json=body, headers=h)
    assert r.status_code == 200, r.text
    return [t["name"] for t in r.json()["result"]["tools"]]


@pytest.mark.asyncio(loop_scope="session")
async def test_her_tool_list_drops_aliases_and_blocked_tools(pool, clean, settings):
    async with pool.acquire() as c:
        her = await create_key(c, "nijika-brain", ["read", "sealed", "mail", "nijika"])
        agent = await create_key(c, "agent", ["read", "write", "sealed", "mail"])
    with TestClient(server.build_app(settings)) as tc:
        hers, theirs = _names(tc, her), _names(tc, agent)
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


def _mcp_call(tc, key: str, name: str, arguments: dict | None = None):
    body = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": name, "arguments": arguments or {}}}
    h = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "Authorization": f"Bearer {key}"}
    r = tc.post("/mcp", json=body, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.asyncio(loop_scope="session")
async def test_dynamic_meta_tools_shrink_initial_list_without_losing_any_capability(pool, clean, settings, monkeypatch):
    import json
    async with pool.acquire() as c:
        her = await create_key(c, "nijika-dyn", ["read", "sealed", "mail", "nijika"])
    with TestClient(server.build_app(settings)) as tc:
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        h = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "Authorization": f"Bearer {her}"}
        monkeypatch.delenv("HAKONIWA_ENABLE_DYNAMIC_TOOLS", raising=False)
        monkeypatch.delenv("HAKONIWA_DISABLE_DYNAMIC_TOOLS", raising=False)
        full_payload = tc.post("/mcp", json=body, headers=h).json()["result"]["tools"]
        full_names = {t["name"] for t in full_payload}
        assert "hakoniwa_add" in full_names and "hakoniwa_atelier" in full_names
        full_chars = len(json.dumps(full_payload, ensure_ascii=False))

        monkeypatch.setenv("HAKONIWA_ENABLE_DYNAMIC_TOOLS", "1")
        tools_payload = tc.post("/mcp", json=body, headers=h).json()["result"]["tools"]
        names = [t["name"] for t in tools_payload]
        assert set(names) == set(mcp_tools.CORE_FOR_HER)
        total_chars = len(json.dumps(tools_payload, ensure_ascii=False))
        assert total_chars < 21_000 and total_chars < full_chars * 0.65, (total_chars, full_chars)
        # hakoniwa_get_tools 的说明由注册表自动生成，必然包含已放开的 hakoniwa_add 等工具
        get_tools_desc = next(t["description"] for t in tools_payload if t["name"] == "hakoniwa_get_tools")
        assert "hakoniwa_add" in get_tools_desc and "hakoniwa_atelier" in get_tools_desc

        # 1) 不传参数拿到全部按需折叠工具索引（不含被禁工具）
        cat = _mcp_call(tc, her, "hakoniwa_get_tools")["result"]
        assert not cat.get("isError"), cat
        cat_data = json.loads(cat["content"][0]["text"])
        deferred_names = {x["name"] for x in cat_data["tools"]}
        assert "hakoniwa_digest" in deferred_names and "mail_draft" in deferred_names
        assert not (deferred_names & mcp_tools.HIDDEN_FOR_HER)

        # 2) 按需拉取指定工具完整 JSON Schema（阶段 2 解绑后 hakoniwa_add 对助手可见，hakoniwa_nijika_making 仍隐藏）
        schema_res = _mcp_call(tc, her, "hakoniwa_get_tools", {"names": ["hakoniwa_schema", "hakoniwa_nijika_making"]})["result"]
        schema_data = json.loads(schema_res["content"][0]["text"])
        assert [x["name"] for x in schema_data["tools"]] == ["hakoniwa_schema"]
        assert "parameters" in schema_data["tools"][0]
        assert schema_data["not_found"] == ["hakoniwa_nijika_making"]

        # 3) 通过 hakoniwa_call_tool 正常调用按需工具
        call_ok = _mcp_call(tc, her, "hakoniwa_call_tool", {"name": "hakoniwa_schema", "arguments": {}})["result"]
        assert not call_ok.get("isError"), call_ok
        schema_out = json.loads(call_ok["content"][0]["text"])
        assert "goals" in {c["name"] for c in schema_out["collections"]}

        # 4) 防递归内部工具经 hakoniwa_call_tool 调用仍被拦，但常规写工具在受信任回合放行
        call_bad = _mcp_call(tc, her, "hakoniwa_call_tool", {"name": "hakoniwa_nijika_making", "arguments": {}})["result"]
        assert call_bad.get("isError") is True

    eg = _exit_gate()
    assert eg.check_tool_call("mcp__alife__hakoniwa_get_tools", {}) is None
    assert eg.check_tool_call("mcp__alife__hakoniwa_call_tool", {"name": "hakoniwa_digest", "arguments": {"kind": "goals"}}) is None
    assert eg.check_tool_call("mcp__alife__hakoniwa_call_tool", {"name": "hakoniwa_update", "arguments": {"collection": "goals"}}) is None
    blocked_verdict = eg.check_tool_call("mcp__alife__hakoniwa_call_tool", {"name": "hakoniwa_nijika_making", "arguments": {}})
    assert blocked_verdict is not None and blocked_verdict["action"] == "block"
