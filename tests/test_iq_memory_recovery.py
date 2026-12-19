"""回归测试：HG slot 模型元数据透传、箱庭 chat 历史检索域、profile 常驻备忘与 lesson 列表减负。"""

from __future__ import annotations

import importlib.util
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from hakoniwa import nijika_mcp, sense_distill
from hakoniwa.seal import Sealer


def _load_daemon_module():
    path = Path(__file__).resolve().parents[1] / "deploy" / "runtime" / "nijika_turn_blocks.py"
    spec = importlib.util.spec_from_file_location("test_nijika_turn_blocks_slot", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_resolve_hg_slot_model_caches_and_falls_back_gracefully():
    mod = _load_daemon_module()
    mod._SLOT_MAP_CACHE.clear()
    calls = {"n": 0}

    def fake_fetch(base_url: str, api_key: str) -> dict[str, str]:
        calls["n"] += 1
        assert base_url == "https://hg.example/v1"
        assert api_key == "k-1"
        return {"slot/hakoniwa-chat": "claude-opus-5-5"}

    now = [100.0]
    r1 = mod.resolve_hg_slot_model(
        "slot/hakoniwa-chat",
        base_url="https://hg.example/v1/",
        api_key="k-1",
        ttl_sec=60.0,
        fetch_fn=fake_fetch,
        clock=lambda: now[0],
    )
    r2 = mod.resolve_hg_slot_model(
        "slot/hakoniwa-chat",
        base_url="https://hg.example/v1",
        api_key="k-1",
        ttl_sec=60.0,
        fetch_fn=fake_fetch,
        clock=lambda: now[0] + 10.0,
    )
    assert r1 == "claude-opus-5-5"
    assert r2 == "claude-opus-5-5"
    assert calls["n"] == 1

    # Non-slot models never call fetch
    assert mod.resolve_hg_slot_model("claude-opus-5-5", base_url="https://hg.example/v1", fetch_fn=fake_fetch) == "claude-opus-5-5"
    assert calls["n"] == 1

    # Stale cache survives transient fetch error
    now[0] += 120.0
    def failing_fetch(_b: str, _k: str) -> dict[str, str]:
        raise RuntimeError("network blip")

    r3 = mod.resolve_hg_slot_model(
        "slot/hakoniwa-chat",
        base_url="https://hg.example/v1",
        api_key="k-1",
        ttl_sec=60.0,
        fetch_fn=failing_fetch,
        clock=lambda: now[0],
    )
    assert r3 == "claude-opus-5-5"


def test_sync_slot_model_metadata_updates_compressor_and_cache_flags(monkeypatch):
    mod = _load_daemon_module()
    mod._SLOT_MAP_CACHE.clear()

    updated = {}

    class FakeCompressor:
        def __init__(self):
            self.context_length = 256000
            self.threshold_tokens = 192000

        def update_model(self, **kwargs):
            updated.update(kwargs)
            self.context_length = kwargs["context_length"]
            self.threshold_tokens = int(kwargs["context_length"] * 0.75)

    class FakeAgent:
        def __init__(self):
            self.model = "slot/hakoniwa-chat"
            self.provider = "custom"
            self.base_url = "https://hg.example/v1"
            self.api_key = "k-1"
            self.api_mode = "chat_completions"
            self.context_length = 256000
            self.context_compressor = FakeCompressor()
            self._use_prompt_caching = False
            self._use_native_cache_layout = False
            self._resolved_slot_model = ""

        def _anthropic_prompt_cache_policy(self, *, provider, base_url, api_mode, model):
            is_claude = "claude" in model.lower()
            return (is_claude, is_claude)

    fake_meta = SimpleNamespace(get_model_context_length=lambda model, **_kw: 1000000 if "claude" in model else 256000)
    monkeypatch.setitem(__import__("sys").modules, "agent.model_metadata", fake_meta)

    ag = FakeAgent()
    resolved = mod.sync_slot_model_metadata(
        ag,
        "slot/hakoniwa-chat",
        fetch_fn=lambda _b, _k: {"slot/hakoniwa-chat": "claude-opus-5-5"},
    )
    assert resolved == "claude-opus-5-5"
    assert ag._resolved_slot_model == "claude-opus-5-5"
    assert ag.context_length == 1000000
    assert ag.context_compressor.context_length == 1000000
    assert ag.context_compressor.threshold_tokens == 750000
    assert updated["model"] == "slot/hakoniwa-chat"
    assert ag._use_prompt_caching is True
    assert ag._use_native_cache_layout is True


def test_chat_domain_registered_and_profile_in_standing_prefixes():
    assert "chat" in sense_distill.ALL_DOMAINS
    assert "profile:" in nijika_mcp.STANDING_PREFIXES
    assert sense_distill._WITNESS_BY_DOMAIN["chat"] == "direct_chat"


@pytest.mark.asyncio
async def test_recall_chat_messages_scores_multiterm_and_filters_acceptance():
    sealer = Sealer("")

    class FakeConn:
        async def fetch(self, sql, *args):
            assert "FROM chat_messages" in sql
            assert "persona_cards" in sql
            return [
                {
                    "id": 10,
                    "thread_id": 64,
                    "role": "user",
                    "parts": '[{"type":"text","text":"【验收】リュウ チョウイツ 07085690642"}]',
                    "created_at": datetime(2026, 12, 18, 1, 0, tzinfo=timezone.utc),
                },
                {
                    "id": 20,
                    "thread_id": 64,
                    "role": "user",
                    "parts": '[{"type":"text","text":"リュウ チョウイツ 07085690642 我是藤神ハイツ102"}]',
                    "created_at": datetime(2026, 12, 8, 7, 41, tzinfo=timezone.utc),
                },
                {
                    "id": 30,
                    "thread_id": 64,
                    "role": "assistant",
                    "parts": '[{"type":"text","text":"好的，我先用邮箱查一下昨天的记录"}]',
                    "created_at": datetime(2026, 12, 18, 2, 10, tzinfo=timezone.utc),
                },
            ]

    hits = await sense_distill._recall_chat_messages(
        FakeConn(),
        sealer,
        "电话 邮箱 リュウ 藤神ハイツ",
        on=None,
        from_day=None,
        to_day=None,
        limit=5,
    )
    assert len(hits) == 2
    # Verification message excluded; multi-term specific match (リュウ + 藤神ハイツ + user role) ranks first
    assert hits[0]["ref"] == "chat:64:20"
    assert hits[0]["domain"] == "chat"
    assert hits[0]["witness"] == "direct_chat"
    assert hits[0]["trust"] == "user_confirmed"
    assert "藤神ハイツ102" in hits[0]["excerpt"]
    assert all("【验收】" not in h["excerpt"] for h in hits)
