"""v2.1 Step 1C 回归测试：MCP 工具定义静态瘦身、4 个 0 调用工具对 nijika 隐藏、零参数/类型漂移与长 SOP 下沉。"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from hakoniwa import mcp_tools, server
from hakoniwa.auth import create_key

ROOT = Path(__file__).resolve().parents[1]

ZOMBIE_HIDDEN_FOR_HER = frozenset({
    "log_interaction",
    "log_goal",
    "mail_site_message",
    "mail_outbox",
})

BASELINE_NIJIKA_CHARS = 67_130
BASELINE_NIJIKA_TOKENS = 29_656

# 源自 b327219c（Step 1C 改造前）全部 59 个 MCP 工具的语义 inputSchema（移除 Pydantic 装饰性 title 后）
# SHA-256 前 16 位与参数个数，用于确保 100% 零参数丢失、零类型/默认值/必填项变更。
BASELINE_SCHEMA_FINGERPRINTS: dict[str, tuple[str, int]] = {
    "butler_ask": ("c77ce45f348a0154", 4),
    "butler_intake": ("71f4fe30239c68ab", 3),
    "butler_mentor": ("efddc7bd8bbcef73", 0),
    "butler_organize": ("efddc7bd8bbcef73", 0),
    "hakoniwa_add": ("588dff269e9c5f54", 2),
    "hakoniwa_atelier": ("030a9a0949753a92", 14),
    "hakoniwa_chat_interact": ("b018048775abf07a", 27),
    "hakoniwa_digest": ("e70fe81fadf82175", 4),
    "hakoniwa_goal_steps": ("75a39b1d767547bb", 7),
    "hakoniwa_letters": ("aee20a79a90af8dd", 3),
    "hakoniwa_list": ("a0abf0e1064157d8", 5),
    "hakoniwa_nijika_action": ("f0259e29b44379dd", 27),
    "hakoniwa_nijika_alice": ("9968137992c2414a", 3),
    "hakoniwa_nijika_books": ("3753046a50b61306", 22),
    "hakoniwa_nijika_brief": ("fc8d625eaf417e7b", 15),
    "hakoniwa_nijika_cinema": ("eb64ee2c974edfc1", 29),
    "hakoniwa_nijika_collab_letter": ("8284762171a69fa3", 5),
    "hakoniwa_nijika_concern": ("c66d9b47a569011d", 22),
    "hakoniwa_nijika_context": ("44beb9fc7e77df7a", 3),
    "hakoniwa_nijika_desk": ("8fbd008cb3ba51a6", 18),
    "hakoniwa_nijika_dispatch": ("f2079b18f4be819d", 25),
    "hakoniwa_nijika_drive": ("157c810595a91236", 19),
    "hakoniwa_nijika_growth": ("39ac53196b157c04", 7),
    "hakoniwa_nijika_inbox": ("f4dcf8d0df776187", 7),
    "hakoniwa_nijika_inner": ("9b2f02c20c61e740", 6),
    "hakoniwa_nijika_insight": ("15efa50ef9ec9e77", 9),
    "hakoniwa_nijika_making": ("da74773a802d9c5d", 5),
    "hakoniwa_nijika_music": ("df31ca1176ee7584", 36),
    "hakoniwa_nijika_note": ("18cc0561951551de", 4),
    "hakoniwa_nijika_portrait": ("23eb20abc364a051", 6),
    "hakoniwa_nijika_recall": ("6a1b24cc461ed42c", 12),
    "hakoniwa_nijika_sanctuary": ("91cf8bad38bc3a28", 16),
    "hakoniwa_nijika_space": ("58e1cf3e444e7d0b", 8),
    "hakoniwa_nijika_stage": ("60131b8dc56cbfee", 15),
    "hakoniwa_nijika_t3": ("f95fcbb71e2fa1d5", 28),  # Step 6 Phase 1: +autonomy_level/redlines/acceptance_criteria 可选参数
    "hakoniwa_nijika_wish": ("cd09b3041ac6eb76", 11),
    "hakoniwa_note_to_nijika": ("d3961b8249e6d1b7", 7),
    "hakoniwa_person_dossier": ("2f8ade8ecffb9851", 1),
    "hakoniwa_pulse": ("efddc7bd8bbcef73", 0),
    "hakoniwa_recall": ("0d7b6d3bad7025db", 4),
    "hakoniwa_relayed_consent": ("0b325427e435e72a", 14),
    "hakoniwa_schema": ("efddc7bd8bbcef73", 0),
    "hakoniwa_secrets": ("e3b6a69f7a71f3a7", 2),
    "hakoniwa_send": ("d058903778a286af", 4),
    "hakoniwa_source": ("ed1148bb3332e128", 5),
    "hakoniwa_subconscious": ("00bd02cae542b73a", 11),
    "hakoniwa_tool_artifact": ("1d139c6db4ac8d77", 5),
    "hakoniwa_trajectory": ("efddc7bd8bbcef73", 0),
    "hakoniwa_update": ("526ae28a4fa70eae", 3),
    "log_goal": ("349ce824910c5cc9", 5),
    "log_interaction": ("8eba2ffa430c90bd", 4),
    "mail_draft": ("c370064ae93e8aae", 7),
    "mail_info": ("90d60fb36af59b78", 6),
    "mail_info_done": ("1237b5a16e540f6e", 2),
    "mail_outbox": ("efddc7bd8bbcef73", 0),
    "mail_read": ("3797626bd17e346d", 1),
    "mail_routes": ("60a0cc51eaba3ff2", 12),
    "mail_search": ("309853bec565d625", 4),
    "mail_site_message": ("a535bbdd09624636", 12),
}


def _list_tools_http(tc: TestClient, key: str) -> list[dict]:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {key}",
    }
    r = tc.post("/mcp", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["result"]["tools"]


def _est_bpe_tokens(text: str) -> int:
    """保守 BPE token 估算（对中文按 cl100k 约 1.5 tok/字、ASCII 按 0.25 tok/字）。"""
    cjk = len(re.findall(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]", text))
    other = len(text) - cjk
    return int(cjk * 1.5 + other / 4.0)


def _schema_fingerprint(schema: dict) -> tuple[str, int]:
    sem = mcp_tools._slim_schema(schema)
    canon = json.dumps(sem, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]
    return digest, len(sem.get("properties") or {})


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_hides_four_zero_call_tools_and_cuts_schema_budget(pool, clean, settings):
    async with pool.acquire() as c:
        her = await create_key(c, "nijika-brain", ["read", "sealed", "mail", "nijika"])
        ext_rw = await create_key(c, "ext-agent", ["read", "write", "sealed", "mail"])
        ext_ro = await create_key(c, "ext-ro", ["read", "mail"])

    with TestClient(server.build_app(settings)) as tc:
        her_tools = _list_tools_http(tc, her)
        rw_tools = _list_tools_http(tc, ext_rw)
        ro_tools = _list_tools_http(tc, ext_ro)

    her_names = {t["name"] for t in her_tools}
    rw_names = {t["name"] for t in rw_tools}
    ro_names = {t["name"] for t in ro_tools}

    # 1) nijika 可见工具从 49 降至 45，隐藏 4 个 0 调用僵尸工具
    assert len(her_tools) == 45, sorted(her_names)
    assert not (her_names & ZOMBIE_HIDDEN_FOR_HER)

    # 2) 外部 read / write 身份仍完全可见上述 4 个工具，且函数注册表零删减
    assert ZOMBIE_HIDDEN_FOR_HER <= rw_names
    assert ZOMBIE_HIDDEN_FOR_HER <= ro_names
    assert len(rw_tools) == 55
    assert ZOMBIE_HIDDEN_FOR_HER <= set(mcp_tools.mcp._tool_manager._tools.keys())

    # 3) 完整 JSON Schema 体积与估算 BPE token 显著下降（总字符 < 42,000，降幅 >= 35%）
    compact_payload = json.dumps(
        [{"name": t["name"], "description": t["description"], "inputSchema": t["inputSchema"]} for t in her_tools],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    spaced_payload = json.dumps(
        [{"name": t["name"], "description": t["description"], "inputSchema": t["inputSchema"]} for t in her_tools],
        ensure_ascii=False,
    )
    assert len(compact_payload) < 42_000, len(compact_payload)
    assert len(spaced_payload) < 42_000, len(spaced_payload)
    char_drop = 1.0 - (len(compact_payload) / BASELINE_NIJIKA_CHARS)
    assert char_drop >= 0.35, f"char_drop={char_drop:.3f} ({len(compact_payload)} vs {BASELINE_NIJIKA_CHARS})"

    est_tok = _est_bpe_tokens(compact_payload)
    tok_drop = 1.0 - (est_tok / BASELINE_NIJIKA_TOKENS)
    assert tok_drop >= 0.35, f"tok_drop={tok_drop:.3f} ({est_tok} vs {BASELINE_NIJIKA_TOKENS})"
    assert len(mcp_tools.INSTRUCTIONS) < 850

    # 4) _slim_schema 移除冗余 title 元数据但绝不误删名为 title 的真实参数
    by_name = {t["name"]: t for t in her_tools}
    for name in ("hakoniwa_nijika_cinema", "hakoniwa_nijika_t3", "hakoniwa_nijika_action", "hakoniwa_nijika_sanctuary"):
        sc = by_name[name]["inputSchema"]
        assert "title" not in sc
        assert "title" in sc["properties"], f"{name} 丢失了真实参数 title"
        assert "title" not in sc["properties"]["title"]


@pytest.mark.asyncio(loop_scope="session")
async def test_all_tool_input_schemas_match_b327219c_zero_param_or_type_drift():
    tools = await mcp_tools.mcp.list_tools()
    actual = {t.name: _schema_fingerprint(t.input_schema) for t in tools}
    assert set(actual.keys()) == set(BASELINE_SCHEMA_FINGERPRINTS.keys())
    mismatches = {
        name: (actual[name], BASELINE_SCHEMA_FINGERPRINTS[name])
        for name in BASELINE_SCHEMA_FINGERPRINTS
        if actual[name] != BASELINE_SCHEMA_FINGERPRINTS[name]
    }
    assert not mismatches, f"检测到 inputSchema 参数或类型漂移：{mismatches}"


def test_slimmed_docstrings_preserve_all_legal_ops_and_sop_skill_doc():
    required_ops: dict[str, tuple[str, ...]] = {
        "hakoniwa_nijika_t3": ("overview", "routing", "status", "read", "search", "send", "interrupt", "respond", "organize", "propose", "deliver", "start", "focus"),
        "hakoniwa_nijika_music": ("recent", "taste", "moment", "avoid", "bring", "search", "ingest", "sync", "pick", "control", "set_lyrics", "lore", "song_art"),
        "hakoniwa_nijika_cinema": ("panorama", "audit", "recommend", "resolve", "sync_ingest", "maintain", "catalog", "home", "item", "manage", "schedule", "search", "library", "save", "status", "subscribe", "subscriptions", "popular", "ops", "routine"),
        "hakoniwa_subconscious": ("dispatch", "record", "amend", "stop", "status", "mercari", "ebay", "finance", "mail", "engineering", "research", "ops", "previous_message"),
        "hakoniwa_chat_interact": ("choice", "secret", "suggestions", "confirm", "place_map"),
        "hakoniwa_nijika_action": ("record", "suggest", "inquire", "resolve_item", "write_techo", "keep_day"),
        "hakoniwa_nijika_books": ("status", "doctor", "search", "download", "send_weread", "library", "reading", "context", "passage", "cognition", "tts_config", "tts_prepare", "tts_prepare_status", "favorites", "history", "recommended", "popular"),
        "hakoniwa_nijika_space": ("state", "control", "gallery", "cinema"),
        "hakoniwa_nijika_drive": ("accounts", "auth_url", "list", "share", "shortcut", "transfer", "transfer_status", "cancel"),
        "hakoniwa_nijika_desk": ("pack", "read", "curate", "rollback", "history", "upsert_dossier", "list_dossiers", "resolve_dossier"),
        "hakoniwa_nijika_recall": ("journal", "briefs", "portrait", "recording", "mail", "wechat", "qq", "health", "ledger", "calendar", "people", "music", "cinema", "projects", "files", "nenrin"),
        "hakoniwa_nijika_portrait": ("read", "propose", "seen", "confirm", "correct"),
        "hakoniwa_nijika_concern": ("list", "get", "upsert", "pause", "resume", "resolve", "check"),
        "hakoniwa_nijika_context": ("waiting", "notes", "concerns", "portrait", "projects", "life", "mail", "qq", "dispatches", "insight", "economy", "fleet"),
        "hakoniwa_atelier": ("list", "get", "draw"),
        "hakoniwa_nijika_sanctuary": ("design", "inline", "show", "list", "get", "create", "update", "revert", "versions", "delete", "kv_get", "kv_set", "kv_list", "kv_delete"),
        "hakoniwa_nijika_inner": ("feel", "diary", "view", "read", "drop", "lookback", "answer_mark"),
        "hakoniwa_nijika_growth": ("status", "propose_improvement", "resolve_improvement"),
        "hakoniwa_nijika_stage": ("list", "mount", "lock", "unlock", "rollback", "register", "goto", "say", "widget", "secret_request", "generate_wallpaper", "set_wallpaper", "rollback_wallpaper", "draw", "drawings", "mount_drawing"),
    }
    tools_map = mcp_tools.mcp._tool_manager._tools
    for name, tokens in required_ops.items():
        doc = tools_map[name].description or ""
        missing = [tok for tok in tokens if tok not in doc]
        assert not missing, f"{name} docstring 遗漏合法 op/枚举：{missing}"

    sop_path = ROOT / "docs" / "skills" / "mcp-domain-sop.md"
    assert sop_path.is_file(), "缺少 docs/skills/mcp-domain-sop.md"
    sop_text = sop_path.read_text(encoding="utf-8")
    for heading_token in (
        "hakoniwa_nijika_t3",
        "hakoniwa_nijika_cinema",
        "hakoniwa_nijika_music",
        "hakoniwa_subconscious",
        "hakoniwa_chat_interact",
        "hakoniwa_nijika_sanctuary",
        "hakoniwa_nijika_action",
        "hakoniwa_nijika_books",
        "hakoniwa_nijika_drive",
    ):
        assert heading_token in sop_text, heading_token

    companion_skill = ROOT / "deploy" / "runtime" / "hakoniwa-companion-SKILL.md"
    skill_text = companion_skill.read_text(encoding="utf-8")
    assert "docs/skills/mcp-domain-sop.md" in skill_text
    assert len(skill_text.encode("utf-8")) < 17_000
