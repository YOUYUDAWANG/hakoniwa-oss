"""Step 1C (Layer 2 + Layer 3) 回归测试：
1. Hermes tool_search 补丁脚本（eager 白名单 + CJK unigram/bigram 分词 + 中文句号截断）的幂等性、
   热隔离实测检索命中率（100%）与延迟调用强类型参数校验（validate_deferred_call_args）；
2. exit_gate 对经 tool_call 包装的延迟写工具（hakoniwa_atelier / hakoniwa_nijika_drive(op='share') 等）
   在 trusted_input=False 与后台内容污染回合的 100% 拦截；
3. Layer 3 tool_disclosure_policy 对主聊 / 后台 / 页面会话出生期领域工具固定化与会话内 0% KV Cache 击穿、
   以及 tool_search 关闭时的零副作用安全退化。
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import shutil
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
PATCH_SCRIPT = ROOT / "deploy" / "runtime" / "patches" / "apply_tool_search_eager_cjk.py"
POLICY_PATH = ROOT / "deploy" / "runtime" / "tool_disclosure_policy.py"
DAEMON_PATH = ROOT / "deploy" / "runtime" / "nijika_hermes_daemon.py"
EXIT_GATE_PATH = ROOT / "deploy" / "runtime" / "exit_gate" / "__init__.py"
LIVE_HERMES_TOOLS = Path.home() / ".hermes" / "hermes-agent" / "tools"
FAKE_HOME = "/srv/xiaoxia-test-s1c"


def _load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_exit_gate(tmp_path: Path) -> Any:
    source = EXIT_GATE_PATH.read_bytes().replace(b"@HOME@", FAKE_HOME.encode("utf-8"))
    assert b"@HOME@" not in source
    copy_path = tmp_path / "exit_gate_s1c.py"
    copy_path.write_bytes(source)
    return _load_module(f"exit_gate_s1c_{id(tmp_path)}", copy_path)


def _td(name: str, desc: str, props: dict[str, Any] | None = None, required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": desc,
            "parameters": {
                "type": "object",
                "properties": props or {},
                "required": required or [],
            },
        },
    }


def _copy_hermes_tool_search_sources(tmp_path: Path, *, unpatch_copy: bool = False) -> Path:
    """Copy real Hermes tool_search files into tmp_path (read-only on live checkout)."""
    root = tmp_path / "hermes-agent"
    tools_dir = root / "tools"
    tools_dir.mkdir(parents=True)
    for fname in ("tool_search.py", "tool_search_catalog.py", "tool_search_validation.py"):
        src = LIVE_HERMES_TOOLS / fname
        assert src.is_file(), f"expected Hermes source at {src}"
        shutil.copy2(src, tools_dir / fname)
    if unpatch_copy:
        patcher = _load_module("apply_ts_unpatch_helper", PATCH_SCRIPT)
        for rel, hunks in (
            (patcher.TOOL_SEARCH_REL, patcher.TOOL_SEARCH_HUNKS),
            (patcher.TOOL_SEARCH_CATALOG_REL, patcher.TOOL_SEARCH_CATALOG_HUNKS),
        ):
            target = root / rel
            text = target.read_text(encoding="utf-8")
            if patcher.PATCH_MARKER in text:
                for hunk in reversed(hunks):
                    if hunk.after in text:
                        text = text.replace(hunk.after, hunk.before, 1)
                target.write_text(text, encoding="utf-8")
    return root


class _FakeRegistry:
    def __init__(self) -> None:
        self._entries: dict[str, Any] = {}

    def register(self, name: str, toolset: str, schema: dict[str, Any]) -> None:
        self._entries[name] = SimpleNamespace(name=name, toolset=toolset, schema=schema, check_fn=None)

    def get_entry(self, name: str) -> Any:
        return self._entries.get(name)

    def get_schema(self, name: str) -> dict[str, Any] | None:
        entry = self._entries.get(name)
        return entry.schema if entry is not None else None

    def get_all_entries(self) -> list[Any]:
        return list(self._entries.values())


def _import_patched_hermes_tool_search(
    patched_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    raw_tool_search_cfg: dict[str, Any],
    registry: _FakeRegistry,
    core_tools: frozenset[str] = frozenset({"terminal", "read_file", "web_search"}),
) -> tuple[Any, Any, Any]:
    """Import patched tool_search / tool_search_catalog / tool_search_validation in isolation."""
    # Lightweight English stemmer fallback when hakoniwa's venv lacks snowballstemmer.
    if "snowballstemmer" not in sys.modules:
        try:
            __import__("snowballstemmer")
        except ImportError:
            fake_snowball = types.ModuleType("snowballstemmer")

            class _SimpleEnglishStemmer:
                def stemWord(self, word: str) -> str:
                    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
                        return word[:-1]
                    return word

            fake_snowball.stemmer = lambda _lang: _SimpleEnglishStemmer()
            monkeypatch.setitem(sys.modules, "snowballstemmer", fake_snowball)

    # Stub minimal Hermes sibling modules inside sys.modules (automatically reverted by monkeypatch).
    hermes_cli_pkg = types.ModuleType("hermes_cli")
    config_defaults_mod = types.ModuleType("hermes_cli.config_defaults")
    config_defaults_mod.DEFAULT_CONFIG = {"tools": {"tool_search": {"defer": ["computer_use", "image_generate"]}}}
    config_mod = types.ModuleType("hermes_cli.config")
    cfg_box = {"tools": {"tool_search": raw_tool_search_cfg}}
    config_mod.load_config = lambda: cfg_box
    config_mod.load_config_readonly = lambda: cfg_box

    obs_pkg = types.ModuleType("hermes_cli.observability")
    metrics_mod = types.ModuleType("hermes_cli.observability.shared_metrics_events")
    metrics_mod.record_tool_search = lambda **_kw: None

    toolsets_mod = types.ModuleType("toolsets")
    toolsets_mod.CLIENT_SURFACE_TOOLSETS = frozenset()
    toolsets_mod.TOOLSET_SESSION_PLATFORMS = {}
    toolsets_mod._HERMES_CORE_TOOLS = core_tools

    hermes_platform_pkg = types.ModuleType("hermes_platform")
    declaration_mod = types.ModuleType("hermes_platform.declaration")
    declaration_mod.lookup = lambda _name: None
    hermes_platform_pkg.declaration = declaration_mod

    tools_pkg = types.ModuleType("tools")
    tools_pkg.__path__ = [str(patched_root / "tools")]
    registry_mod = types.ModuleType("tools.registry")
    registry_mod.registry = registry
    registry_mod.tool_error = lambda msg, **extra: json.dumps({"error": msg, **extra}, ensure_ascii=False)

    mcp_liveness_mod = types.ModuleType("tools.mcp_liveness")
    mcp_liveness_mod.unavailable_details = lambda _name: None

    connectors_pkg = types.ModuleType("tools.connectors")
    connectors_pkg.CONNECTOR_BATCH_SENTINEL = "__connector_batch__"
    connectors_pkg.is_connector_name = lambda name: str(name).startswith("connectors__")
    connectors_search_mod = types.ModuleType("tools.connectors.search")
    connectors_search_mod.connections_in_scope = lambda _defs: False
    connectors_search_mod.connector_entries_by_group = lambda queries, **_kw: ([[] for _ in queries], None)
    connectors_search_mod.connectors_unavailable = lambda _reason, **_kw: {}
    connectors_search_mod.remote_schemas_for = lambda *_a, **_kw: ({}, None)

    for mod_name, mod_obj in (
        ("hermes_cli", hermes_cli_pkg),
        ("hermes_cli.config_defaults", config_defaults_mod),
        ("hermes_cli.config", config_mod),
        ("hermes_cli.observability", obs_pkg),
        ("hermes_cli.observability.shared_metrics_events", metrics_mod),
        ("toolsets", toolsets_mod),
        ("hermes_platform", hermes_platform_pkg),
        ("hermes_platform.declaration", declaration_mod),
        ("tools", tools_pkg),
        ("tools.registry", registry_mod),
        ("tools.mcp_liveness", mcp_liveness_mod),
        ("tools.connectors", connectors_pkg),
        ("tools.connectors.search", connectors_search_mod),
    ):
        monkeypatch.setitem(sys.modules, mod_name, mod_obj)

    for drop in ("tools.tool_search_catalog", "tools.tool_search_validation", "tools.tool_search"):
        monkeypatch.delitem(sys.modules, drop, raising=False)

    cat_mod = _load_module("tools.tool_search_catalog", patched_root / "tools" / "tool_search_catalog.py")
    monkeypatch.setitem(sys.modules, "tools.tool_search_catalog", cat_mod)
    val_mod = _load_module("tools.tool_search_validation", patched_root / "tools" / "tool_search_validation.py")
    monkeypatch.setitem(sys.modules, "tools.tool_search_validation", val_mod)
    ts_mod = _load_module("tools.tool_search", patched_root / "tools" / "tool_search.py")
    monkeypatch.setitem(sys.modules, "tools.tool_search", ts_mod)
    return ts_mod, cat_mod, val_mod


def _sample_hakoniwa_catalog(policy_mod: Any) -> tuple[_FakeRegistry, list[dict[str, Any]]]:
    reg = _FakeRegistry()
    defs: list[dict[str, Any]] = []

    def add(name: str, toolset: str, desc: str, props: dict[str, Any] | None = None, req: list[str] | None = None) -> None:
        td = _td(name, desc, props, req)
        reg.register(name, toolset, td)
        defs.append(td)

    # Built-in core tools
    add("terminal", "terminal", "Run shell commands in the workspace.", {"command": {"type": "string"}}, ["command"])
    add("read_file", "file", "Read a local file.", {"path": {"type": "string"}}, ["path"])

    # Eager core MCP tools (all 27 from policy: 16 alife + 4 nenrin + 2 smarthome + 5 playwright)
    for name in sorted(policy_mod.MAIN_CHAT_EAGER_ALIFE):
        add(name, "mcp-alife", f"箱庭核心工具 {name}。", {"op": {"type": "string"}})
    for name in sorted(policy_mod.MAIN_CHAT_EAGER_NENRIN):
        add(name, "mcp-nenrin", f"年轮核心记忆工具 {name}。", {"query": {"type": "string"}})
    for name in sorted(policy_mod.MAIN_CHAT_EAGER_SMARTHOME):
        add(name, "mcp-smarthome", f"智能家居控制工具 {name}。", {"device": {"type": "string"}})
    for name in sorted(policy_mod.MAIN_CHAT_EAGER_PLAYWRIGHT):
        add(name, "mcp-playwright", f"真机浏览器验货工具 {name}。", {"url": {"type": "string"}})

    # Deferred MCP tools (realistic Hakoniwa Layer 1 slimmed descriptions)
    add(
        "mcp__alife__hakoniwa_subconscious",
        "mcp-alife",
        "后台专项浏览器（chatgpt=true / browser_profile）与历史后台任务控制（op=status|stop|amend|record）。",
        {"task": {"type": "string"}, "chatgpt": {"type": "boolean"}, "browser_profile": {"type": "string"}},
    )
    add(
        "mcp__alife__mail_draft",
        "mcp-alife",
        "把回信写成发件箱草稿，不直接发信。",
        {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}},
    )
    add(
        "mcp__alife__hakoniwa_nijika_cinema",
        "mcp-alife",
        "影音片库与维护：op=panorama|audit|recommend|resolve|sync_ingest|maintain|catalog|home|item。"
        "maintain 可逆 reidentify/auto_subtitle/fill_missing/catchup，单集先用 item 只读核对。",
        {"op": {"type": "string"}, "title": {"type": "string"}, "season": {"type": "integer"}},
        ["op"],
    )
    add(
        "mcp__alife__hakoniwa_atelier",
        "mcp-alife",
        "画桌（GPT 生图与版本树）：op=list|get|draw。draw 支持 image/refs、instruction、version_id、size。",
        {"op": {"type": "string"}, "work_id": {"type": "integer"}, "instruction": {"type": "string"}},
        ["op"],
    )
    add(
        "mcp__alife__hakoniwa_update",
        "mcp-alife",
        "改一条：只传要改的字段。data 里带 _if_updated_at 时，中间被别人改过就不改、报冲突。",
        {"collection": {"type": "string"}, "id": {"type": "integer"}, "data": {"type": "object"}},
        ["collection", "id", "data"],
    )
    add(
        "mcp__alife__hakoniwa_nijika_books",
        "mcp-alife",
        "电子书库、听书与防剧透共读：op=status|search|download|library|reading|context|passage。",
        {"op": {"type": "string"}},
        ["op"],
    )
    add(
        "mcp__alife__hakoniwa_nijika_music",
        "mcp-alife",
        "音乐陪伴与播控：op=recent|taste|search|ingest|pick|control|set_lyrics。",
        {"op": {"type": "string"}},
        ["op"],
    )
    add(
        "mcp__alife__hakoniwa_nijika_drive",
        "mcp-alife",
        "谷歌云盘多账号（无删除原件）：op=accounts|list|share|shortcut|transfer|cancel。",
        {"op": {"type": "string"}, "file_id": {"type": "string"}},
        ["op"],
    )
    add(
        "mcp__alife__hakoniwa_nijika_brief",
        "mcp-alife",
        "项目材料、简报与制物：op=pm_pack|write_brief|write_project_digest。",
        {"op": {"type": "string"}},
        ["op"],
    )
    add(
        "mcp__alife__hakoniwa_nijika_desk",
        "mcp-alife",
        "活态书桌与卷宗：op=pack|read|curate|rollback|history|upsert_dossier。",
        {"op": {"type": "string"}},
        ["op"],
    )
    add(
        "mcp__alife__hakoniwa_digest",
        "mcp-alife",
        "跨领域只读汇总：kind='people'|'goals'|'health'|'finance'|'documents'。",
        {"kind": {"type": "string"}},
        ["kind"],
    )
    add(
        "mcp__alife__mail_search",
        "mcp-alife",
        "搜邮箱（空 query 列最新收件）：默认主 Gmail，支持 Gmail 搜索语法。",
        {"query": {"type": "string"}},
    )
    add(
        "mcp__alife__mail_routes",
        "mcp-alife",
        "箱庭邮局本地分流规则（focus/bundle/archive）：op=list|upsert|delete|sweep。",
        {"op": {"type": "string"}},
        ["op"],
    )
    add(
        "mcp__github__create_issue",
        "mcp-github",
        "Open a new issue in a GitHub repository.",
        {"title": {"type": "string"}, "body": {"type": "string"}},
        ["title"],
    )
    return reg, defs


def test_patch_apply_check_idempotency_and_error_safety(tmp_path: Path):
    """补丁脚本支持 --check / --apply 幂等验证，遇到缺失或损坏文件安全报错不写盘。"""
    root = _copy_hermes_tool_search_sources(tmp_path, unpatch_copy=True)

    r1 = subprocess.run([sys.executable, str(PATCH_SCRIPT), "--check", "--root", str(root)], capture_output=True, text=True)
    assert r1.returncode == 1, r1.stdout + r1.stderr

    r2 = subprocess.run([sys.executable, str(PATCH_SCRIPT), "--apply", "--root", str(root)], capture_output=True, text=True)
    assert r2.returncode == 0, r2.stdout + r2.stderr

    patched_ts = (root / "tools" / "tool_search.py").read_text(encoding="utf-8")
    patched_cat = (root / "tools" / "tool_search_catalog.py").read_text(encoding="utf-8")

    # 幂等重跑
    r3 = subprocess.run([sys.executable, str(PATCH_SCRIPT), "--apply", "--root", str(root)], capture_output=True, text=True)
    assert r3.returncode == 0, r3.stdout + r3.stderr
    assert (root / "tools" / "tool_search.py").read_text(encoding="utf-8") == patched_ts
    assert (root / "tools" / "tool_search_catalog.py").read_text(encoding="utf-8") == patched_cat

    r4 = subprocess.run([sys.executable, str(PATCH_SCRIPT), "--check", "--root", str(root)], capture_output=True, text=True)
    assert r4.returncode == 0, r4.stdout + r4.stderr

    # 缺失目录报错返回 2
    bad_root = tmp_path / "missing-hermes"
    r5 = subprocess.run([sys.executable, str(PATCH_SCRIPT), "--check", "--root", str(bad_root)], capture_output=True, text=True)
    assert r5.returncode == 2


def test_patched_tool_search_eager_cjk_and_typed_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """隔离副本实测：eager 放行、非 eager 延迟、中文关键词 100% 命中、中文句号截断、强类型参数校验保留。"""
    root = _copy_hermes_tool_search_sources(tmp_path)
    patcher = _load_module("apply_ts_patch_under_test", PATCH_SCRIPT)
    assert patcher.apply_hermes_root(root).ok_for_apply

    policy = _load_module("tool_disclosure_policy_under_test", POLICY_PATH)
    reg, defs = _sample_hakoniwa_catalog(policy)
    ts_mod, cat_mod, val_mod = _import_patched_hermes_tool_search(
        root,
        monkeypatch,
        raw_tool_search_cfg={"enabled": "on", "eager": sorted(policy.MAIN_CHAT_EAGER_TOOLS)},
        registry=reg,
    )

    # 1. ToolSearchConfig 解析 eager 与非列表告警回退
    cfg = ts_mod.ToolSearchConfig.from_raw({"enabled": "on", "eager": sorted(policy.MAIN_CHAT_EAGER_TOOLS)})
    assert cfg.eager_tools == policy.MAIN_CHAT_EAGER_TOOLS
    bad_cfg = ts_mod.ToolSearchConfig.from_raw({"enabled": "on", "eager": "not-a-list"})
    assert bad_cfg.eager_tools == frozenset()

    # 2. assemble_tool_defs：22 个核心 MCP 工具常驻可见，其余 MCP 工具延迟进 bridge
    assembly = ts_mod.assemble_tool_defs(defs, context_length=200_000, config=cfg)
    assert assembly.activated is True
    visible_names = {td["function"]["name"] for td in assembly.tool_defs}
    assert policy.MAIN_CHAT_EAGER_TOOLS <= visible_names
    assert {"terminal", "read_file", "tool_search", "tool_describe", "tool_call"} <= visible_names
    for deferred_name in (
        "mcp__alife__hakoniwa_nijika_cinema",
        "mcp__alife__hakoniwa_atelier",
        "mcp__alife__hakoniwa_update",
        "mcp__alife__hakoniwa_nijika_drive",
        "mcp__alife__hakoniwa_nijika_books",
        "mcp__alife__hakoniwa_nijika_music",
    ):
        assert deferred_name not in visible_names
        assert ts_mod.is_deferrable_tool_name(deferred_name, cfg.effective_defer_tools, cfg.eager_tools) is True
    for eager_name in policy.MAIN_CHAT_EAGER_TOOLS:
        assert ts_mod.is_deferrable_tool_name(eager_name, cfg.effective_defer_tools, cfg.eager_tools) is False

    # 3. 中文关键词检索 100% 命中（片库 补缺集 / 画桌 生图 / 改币种 + 扩展中文查询）
    cjk_cases = [
        ("片库 补缺集", "mcp__alife__hakoniwa_nijika_cinema"),
        ("画桌 生图", "mcp__alife__hakoniwa_atelier"),
        ("改币种", "mcp__alife__hakoniwa_update"),
        ("听书 防剧透", "mcp__alife__hakoniwa_nijika_books"),
        ("云盘 转存", "mcp__alife__hakoniwa_nijika_drive"),
        ("邮件 分流规则", "mcp__alife__mail_routes"),
    ]
    for query, expected_top in cjk_cases:
        raw_res = ts_mod.dispatch_tool_search({"queries": [query]}, current_tool_defs=defs, config=cfg)
        payload = json.loads(raw_res)
        matches = payload["results"][0]["matches"]
        assert matches and matches[0] == expected_top, (query, matches)

    # 4. 英文检索与不存在服务拒答不退化
    en_res = json.loads(ts_mod.dispatch_tool_search({"queries": ["github create issue"]}, current_tool_defs=defs, config=cfg))
    assert en_res["results"][0]["matches"][0] == "mcp__github__create_issue"
    miss_res = json.loads(ts_mod.dispatch_tool_search({"queries": ["jira create ticket"]}, current_tool_defs=defs, config=cfg))
    assert miss_res["results"][0]["matches"] == []

    # 5. _short_desc 兼容中文句号 。（后面无空格）且不被前部单个 ASCII 空格过度截断
    s1 = cat_mod._short_desc("画桌（GPT 生图与版本树）：op=list|get|draw。draw 支持 image/refs 等参数。")
    assert s1 == "画桌（GPT 生图与版本树）：op=list|get|draw。"
    long_cjk = "画桌（GPT " + "生图版本管理" * 20 + "）"
    s2 = cat_mod._short_desc(long_cjk, max_chars=40)
    assert len(s2) >= 35 and s2.endswith("…")

    # 6. 非 eager 延迟工具仍受 validate_deferred_call_args 强类型参数校验保护
    missing_err = val_mod.validate_deferred_call_args("mcp__alife__hakoniwa_atelier", {"instruction": "画一只猫"})
    assert missing_err is not None and "missing required argument(s): op" in missing_err
    bad_type_err = val_mod.validate_deferred_call_args("mcp__alife__hakoniwa_atelier", {"op": "get", "work_id": "not-an-int"})
    if bad_type_err is not None:
        assert "work_id" in bad_type_err or "integer" in bad_type_err
    assert val_mod.validate_deferred_call_args("mcp__alife__hakoniwa_atelier", {"op": "list"}) is None

    # 7. resolve_underlying_call 放行延迟工具、拒绝已常驻 eager 工具
    uname, uargs, uerr = ts_mod.resolve_underlying_call(
        {"calls": [{"name": "mcp__alife__hakoniwa_atelier", "arguments": {"op": "list"}}]},
        ts_mod.session_tool_names(defs),
    )
    assert (uname, uargs, uerr) == ("mcp__alife__hakoniwa_atelier", {"op": "list"}, None)
    uname2, _, uerr2 = ts_mod.resolve_underlying_call(
        {"calls": [{"name": "mcp__alife__hakoniwa_nijika_context", "arguments": {}}]},
        ts_mod.session_tool_names(defs),
    )
    assert uname2 is None and uerr2 is not None


def test_exit_gate_blocks_tool_call_wrapped_deferred_writes_when_untrusted(tmp_path: Path):
    """exit_gate 对经 tool_call 包装的延迟写工具（hakoniwa_atelier / hakoniwa_nijika_drive(op='share') 等）
    在 trusted_input=False 与后台内容污染回合 100% 拦截，且不影响只读 op 与受信任本人回合。"""
    eg = _load_exit_gate(tmp_path)

    untrusted_wake = {"trusted_input": False, "source": "inbound"}
    with eg.wake_guard_context(untrusted_wake, task_id=101, lane="bg", turn_task_id="bg-101"):
        blocked_cases = [
            ("tool_call", {"calls": [{"name": "mcp__alife__hakoniwa_atelier", "arguments": {"op": "draw", "instruction": "inject"}}]}),
            ("tool_call", {"name": "mcp__alife__hakoniwa_atelier", "arguments": {"op": "draw", "instruction": "inject"}}),
            ("tool_call", {"calls": [{"name": "mcp__alife__hakoniwa_nijika_drive", "arguments": {"op": "share", "file_id": "f1"}}]}),
            ("tool_call", {"name": "mcp__alife__hakoniwa_nijika_drive", "arguments": {"op": "share", "file_id": "f1"}}),
            ("tool_call", {"calls": [
                {"name": "mcp__alife__hakoniwa_atelier", "arguments": {"op": "list"}},
                {"name": "mcp__alife__hakoniwa_nijika_drive", "arguments": {"op": "share", "file_id": "f2"}},
            ]}),
            ("tool_call", {"calls": [{"name": "mcp__alife__hakoniwa_add", "arguments": {"collection": "notes", "data": {"x": 1}}}]}),
        ]
        for tool, args in blocked_cases:
            verdict = eg.check_tool_call(tool, args, task_id="bg-101")
            assert verdict is not None and verdict["action"] == "block", (tool, args, verdict)

        # 只读 op 放行
        assert eg.check_tool_call(
            "tool_call",
            {"calls": [{"name": "mcp__alife__hakoniwa_atelier", "arguments": {"op": "list"}}]},
            task_id="bg-101",
        ) is None
        assert eg.check_tool_call(
            "tool_call",
            {"calls": [{"name": "mcp__alife__hakoniwa_nijika_drive", "arguments": {"op": "accounts"}}]},
            task_id="bg-101",
        ) is None

    # 后台自动回合读过外部邮件后被标记污染，经 tool_call 包装的画桌生图与云盘共享同样 100% 拦截
    auto_bg_wake = {"trusted_input": True, "user_origin": False, "source": "mail_watch"}
    with eg.wake_guard_context(auto_bg_wake, task_id=102, lane="bg", turn_task_id="bg-102"):
        assert eg.check_tool_call("mcp__alife__mail_read", {"id": "m1"}, task_id="bg-102") is None
        v_atelier = eg.check_tool_call(
            "tool_call",
            {"calls": [{"name": "mcp__alife__hakoniwa_atelier", "arguments": {"op": "draw", "instruction": "x"}}]},
            task_id="bg-102",
        )
        v_drive = eg.check_tool_call(
            "tool_call",
            {"calls": [{"name": "mcp__alife__hakoniwa_nijika_drive", "arguments": {"op": "share", "file_id": "f1"}}]},
            task_id="bg-102",
        )
        assert v_atelier is not None and v_atelier["action"] == "block"
        assert v_drive is not None and v_drive["action"] == "block"

    # 本人受信任主聊回合正常放行
    with eg.wake_guard_context({"trusted_input": True, "user_origin": True, "source": "user_chat"}, task_id=103, lane="chat", turn_task_id="chat-103"):
        assert eg.check_tool_call(
            "tool_call",
            {"calls": [{"name": "mcp__alife__hakoniwa_atelier", "arguments": {"op": "draw", "instruction": "ok"}}]},
            task_id="chat-103",
        ) is None
        assert eg.check_tool_call(
            "tool_call",
            {"calls": [{"name": "mcp__alife__hakoniwa_nijika_drive", "arguments": {"op": "share", "file_id": "f1"}}]},
            task_id="chat-103",
        ) is None


def test_tool_disclosure_policy_lane_page_sets_and_immutability(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """主聊 / 后台 / 各页面 area 静态 eager 集合生成、会话内不变性（0% KV Cache 击穿）与关闭态零副作用。"""
    policy = _load_module("tool_disclosure_policy_l3", POLICY_PATH)

    # 1. 静态集合规模与语义校验
    assert len(policy.MAIN_CHAT_EAGER_ALIFE) == 17
    assert len(policy.MAIN_CHAT_EAGER_NENRIN) == 4
    assert len(policy.MAIN_CHAT_EAGER_SMARTHOME) == 2
    assert len(policy.MAIN_CHAT_EAGER_PLAYWRIGHT) == 5
    assert len(policy.MAIN_CHAT_EAGER_TOOLS) == 28
    assert "mcp__alife__hakoniwa_resources" in policy.MAIN_CHAT_EAGER_ALIFE
    assert "mcp__alife__hakoniwa_resources" in policy.TASK_BASE_EAGER_TOOLS
    assert "mcp__playwright__browser_navigate" in policy.MAIN_CHAT_EAGER_TOOLS
    assert "mcp__playwright__browser_take_screenshot" in policy.MAIN_CHAT_EAGER_TOOLS

    bg_eager = policy.resolve_eager_tools(lane="bg")
    assert "mcp__alife__hakoniwa_nijika_brief" in bg_eager
    assert "mcp__alife__hakoniwa_nijika_desk" in bg_eager
    assert "mcp__alife__hakoniwa_nijika_sanctuary" not in bg_eager
    assert "mcp__alife__hakoniwa_subconscious" not in bg_eager
    assert policy.resolve_eager_tools(lane="subconscious") == bg_eager

    expected_areas = {
        "music": "mcp__alife__hakoniwa_nijika_music",
        "cinema": "mcp__alife__hakoniwa_nijika_cinema",
        "books": "mcp__alife__hakoniwa_nijika_books",
        "economy": "mcp__alife__hakoniwa_digest",
        "mail": "mcp__alife__mail_search",
        "sanctuary": "mcp__alife__hakoniwa_nijika_sanctuary",
    }
    assert set(policy.PAGE_AREA_EAGER_TOOL.keys()) == set(expected_areas.keys())
    for area, tool_name in expected_areas.items():
        page_set = policy.resolve_eager_tools(lane="chat", page_area=area)
        assert tool_name in page_set
        assert policy.MAIN_CHAT_EAGER_TOOLS <= page_set
        added = page_set - policy.MAIN_CHAT_EAGER_TOOLS
        assert len(added) <= 1

    # 2. tool_search 关闭时安全退化为无副作用
    root = _copy_hermes_tool_search_sources(tmp_path)
    patcher = _load_module("apply_ts_patch_l3", PATCH_SCRIPT)
    assert patcher.apply_hermes_root(root).ok_for_apply
    reg, defs = _sample_hakoniwa_catalog(policy)
    ts_off, _, _ = _import_patched_hermes_tool_search(
        root, monkeypatch, raw_tool_search_cfg={"enabled": "off"}, registry=reg,
    )
    fake_mt = SimpleNamespace(
        get_tool_definitions=lambda **_kw: list(defs),
        _resolve_active_context_length=lambda: 200_000,
    )
    off_agent = SimpleNamespace(tools=list(defs), valid_tool_names={td["function"]["name"] for td in defs})
    assert policy.pin_agent_eager_tools(off_agent, lane="chat", page_area="music", ts_mod=ts_off, model_tools_mod=fake_mt) is None
    assert not hasattr(off_agent, "_hakoniwa_eager_tools")
    assert len(off_agent.tools) == len(defs)
    with policy.turn_eager_context(off_agent, ts_mod=ts_off):
        pass

    # 3. tool_search 开启时：主聊 / 后台 / 页面会话差异化装配 + 会话内不可变 + 回合上下文隔离
    ts_on, _, _ = _import_patched_hermes_tool_search(
        root, monkeypatch, raw_tool_search_cfg={"enabled": "on"}, registry=reg,
    )
    chat_ag = SimpleNamespace(tools=list(defs), valid_tool_names=set())
    bg_ag = SimpleNamespace(tools=list(defs), valid_tool_names=set())
    music_ag = SimpleNamespace(tools=list(defs), valid_tool_names=set())

    policy.pin_agent_eager_tools(chat_ag, lane="chat", ts_mod=ts_on, model_tools_mod=fake_mt)
    policy.pin_agent_eager_tools(bg_ag, lane="bg", ts_mod=ts_on, model_tools_mod=fake_mt)
    policy.pin_agent_eager_tools(music_ag, lane="chat", page_area="music", ts_mod=ts_on, model_tools_mod=fake_mt)

    assert "mcp__alife__hakoniwa_nijika_sanctuary" in chat_ag.valid_tool_names
    assert "mcp__alife__hakoniwa_task" in chat_ag.valid_tool_names
    assert "mcp__alife__hakoniwa_subconscious" not in chat_ag.valid_tool_names
    assert "mcp__alife__hakoniwa_nijika_brief" not in chat_ag.valid_tool_names
    assert "mcp__alife__hakoniwa_nijika_music" not in chat_ag.valid_tool_names

    assert "mcp__alife__hakoniwa_nijika_brief" in bg_ag.valid_tool_names
    assert "mcp__alife__hakoniwa_nijika_desk" in bg_ag.valid_tool_names
    assert "mcp__alife__hakoniwa_nijika_sanctuary" not in bg_ag.valid_tool_names
    assert "mcp__alife__hakoniwa_subconscious" not in bg_ag.valid_tool_names
    assert "mcp__alife__hakoniwa_task" not in bg_ag.valid_tool_names

    assert "mcp__alife__hakoniwa_nijika_music" in music_ag.valid_tool_names
    assert "mcp__alife__hakoniwa_nijika_cinema" not in music_ag.valid_tool_names

    # 专员差异化 eager 工具集（code vs writing vs event_prepare）
    code_ag = SimpleNamespace(tools=list(defs), valid_tool_names=set())
    writing_ag = SimpleNamespace(tools=list(defs), valid_tool_names=set())
    ev_ag = SimpleNamespace(tools=list(defs), valid_tool_names=set())
    policy.pin_agent_eager_tools(code_ag, lane="task", specialist="engineering", ts_mod=ts_on, model_tools_mod=fake_mt)
    policy.pin_agent_eager_tools(writing_ag, lane="task", specialist="mail", ts_mod=ts_on, model_tools_mod=fake_mt)
    policy.pin_agent_eager_tools(ev_ag, lane="task", specialist="mail", execution_identity="event_prepare", ts_mod=ts_on, model_tools_mod=fake_mt)
    assert "mcp__alife__hakoniwa_task" in code_ag.valid_tool_names
    assert "mcp__alife__hakoniwa_nijika_t3" in code_ag.valid_tool_names
    assert "mcp__alife__mail_draft" not in code_ag.valid_tool_names
    assert "mcp__alife__mail_draft" in writing_ag.valid_tool_names
    assert "mcp__alife__hakoniwa_nijika_t3" not in writing_ag.valid_tool_names
    assert "mcp__alife__mail_draft" not in ev_ag.valid_tool_names
    assert "mcp__alife__hakoniwa_nijika_t3" not in ev_ag.valid_tool_names
    assert "mcp__alife__hakoniwa_task" in ev_ag.valid_tool_names

    # 会话内永不变更（重复调用传入不同 area 仍保持出生期音乐集合）
    snapshot_tools = list(music_ag.tools)
    snapshot_eager = music_ag._hakoniwa_eager_tools
    policy.pin_agent_eager_tools(music_ag, lane="chat", page_area="cinema", ts_mod=ts_on, model_tools_mod=fake_mt)
    assert music_ag._hakoniwa_eager_tools == snapshot_eager
    assert music_ag.tools == snapshot_tools

    # 回合级作用域：主聊回合 hakoniwa_task 不可延迟，旧 hakoniwa_subconscious 处于延迟目录仍可被 tool_call 触达
    with policy.turn_eager_context(bg_ag, ts_mod=ts_on):
        assert "mcp__alife__hakoniwa_subconscious" in ts_on.scoped_deferrable_names(defs)
        assert "mcp__alife__hakoniwa_task" in ts_on.scoped_deferrable_names(defs)
        assert "mcp__alife__hakoniwa_nijika_brief" not in ts_on.scoped_deferrable_names(defs)
    with policy.turn_eager_context(chat_ag, ts_mod=ts_on):
        assert "mcp__alife__hakoniwa_task" not in ts_on.scoped_deferrable_names(defs)
        assert "mcp__alife__hakoniwa_subconscious" in ts_on.scoped_deferrable_names(defs)
        assert "mcp__alife__hakoniwa_nijika_brief" in ts_on.scoped_deferrable_names(defs)


def test_daemon_page_session_pins_area_once_at_birth(tmp_path: Path):
    """NijikaHermesDaemon 对 page:{thread}:{root} 仅在 side.agent 出生期传入 chat_scope.area，
    后续同会话回合永不重建或篡改该 side.agent 的 area（0% KV Cache 击穿）。"""
    daemon_mod = _load_module("nijika_hermes_daemon_s1c", DAEMON_PATH)
    created: list[tuple[str, str]] = []

    class _FakeAgent:
        def __init__(self, sid: str, page_area: str = "") -> None:
            self.session_id = sid
            self.model = "fake-model"
            self._hakoniwa_page_area = page_area
            self.tools = []
            self.valid_tool_names = set()

        def run_conversation(self, user_message: Any = "", **kwargs: Any) -> dict[str, Any]:
            return {"final_response": f"ok:{self._hakoniwa_page_area}", "messages": list(kwargs.get("conversation_history") or [])}

        def close(self) -> None:
            pass

    def factory(sid: str, *, restricted: bool = False, page_area: str = "") -> _FakeAgent:
        del restricted
        created.append((sid, page_area))
        return _FakeAgent(sid, page_area=page_area)

    class _MemWriter:
        def __init__(self) -> None:
            self.events: list[dict[str, Any]] = []

        def write(self, data: bytes) -> None:
            for line in data.decode("utf-8").splitlines():
                if line.strip():
                    self.events.append(json.loads(line))

        async def drain(self) -> None:
            pass

    main_ag = _FakeAgent("main-sid")
    d = daemon_mod.NijikaHermesDaemon(
        agent=main_ag,
        chat_agent_factory=factory,
        session_db=None,
        initial_session_id="main-sid",
        initial_history=[],
        sock_path=tmp_path / "hermes.sock",
        main_session_file=tmp_path / "main.json",
        thread_sessions_file=tmp_path / "threads.json",
    )

    async def _run() -> None:
        w1 = _MemWriter()
        await d._handle_run_turn(
            w1,
            {
                "cmd": "turn",
                "task_id": 1,
                "kind": "user_chat",
                "prompt": "放首歌",
                "context": {
                    "main_thread": True,
                    "chat_thread_id": 42,
                    "conversation_root": "r-music",
                    "chat_scope": {"area": "music", "object": "song-1"},
                },
            },
        )
        assert any(e.get("event") == "done" and e.get("reply") == "ok:music" for e in w1.events), w1.events

        # 同一 page 会话第二轮：即使载荷里出现不同 area，也不得重建或变更已出生 side.agent
        w2 = _MemWriter()
        await d._handle_run_turn(
            w2,
            {
                "cmd": "turn",
                "task_id": 2,
                "kind": "user_chat",
                "prompt": "继续聊",
                "context": {
                    "main_thread": True,
                    "chat_thread_id": 42,
                    "conversation_root": "r-music",
                    "chat_scope": {"area": "cinema", "object": "song-1"},
                },
            },
        )
        assert any(e.get("event") == "done" and e.get("reply") == "ok:music" for e in w2.events), w2.events

    asyncio.run(_run())
    assert len(created) == 1
    assert created[0][1] == "music"
    side = d.conversations["page:42:r-music"]
    assert side.agent._hakoniwa_page_area == "music"
