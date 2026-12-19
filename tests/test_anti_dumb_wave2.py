"""第二波虹夏提智、提速、治失忆与模型/工具自相矛盾回归测试（2026-11-24）。"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from hakoniwa import chat_bridge_runtime, event_coalescer, nijika_bridge, nijika_mcp
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer

ROOT = Path(__file__).resolve().parents[1]


def _load_mod(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_quota_recovery_handles_active_models_cooldown_and_retry_after():
    qr = _load_mod("quota_recovery_w2", "deploy/runtime/quota_recovery/__init__.py")
    # 现役非 antigravity 主力模型（gpt-6.2-sol / grok-4.7）遇到 CPA model_cooldown > 300s 立刻切替补
    res = qr.classify_quota(
        status_code=429,
        error_body={"error": {"code": "model_cooldown", "provider": "cpa-openai", "reset_seconds": 900}},
    )
    assert res is not None and res["retryable"] is False and res["should_fallback"] is True

    # OpenAI 风格 insufficient_quota 直接切替补
    res2 = qr.classify_quota(
        status_code=429,
        error_body={"error": {"type": "insufficient_quota", "message": "You exceeded your current quota"}},
    )
    assert res2 is not None and res2["retryable"] is False and res2["should_fallback"] is True

    # 响应头 Retry-After > 300s 直接切替补；<= 300s 的短限流留给 Hermes 正常重试
    err_long = SimpleNamespace(response=SimpleNamespace(headers={"retry-after": "600"}))
    res3 = qr.classify_quota(status_code=429, error_body={"error": {"message": "rate limit"}}, error=err_long)
    assert res3 is not None and res3["should_fallback"] is True

    err_short = SimpleNamespace(response=SimpleNamespace(headers={"retry-after": "30"}))
    assert qr.classify_quota(status_code=429, error_body={"error": {"message": "rate limit"}}, error=err_short) is None


def test_daemon_select_turn_model_frozen_inner_and_free_time_coalescing(tmp_path):
    mod = _load_mod("nijika_daemon_w2", "deploy/runtime/nijika_hermes_daemon.py")
    # 用户显式选了 chat_model 时，哪怕开了 depth="deep" 也不悄悄覆盖成 deep_model
    assert mod.select_turn_model(
        kind="user_chat", job="ask", prompt="分析一下",
        context={"chat_model": "gpt-6-sol", "depth": "deep"},
        fast_model="fast", deep_model="deep",
    ) == "gpt-6-sol"

    # FrozenSessionPrefix 落盘与 inner_hash 去重：首轮注入 inner，同会话未变化时第二轮不再复读 9KB inner
    fp = mod.FrozenSessionPrefix("sess-1", 0)
    inner = {"feel": {"text": "今天很开心"}, "views": [{"about": "他", "text": "很认真"}]}
    p1 = mod.format_turn_prompt(
        kind="user_chat", job="ask", prompt="早安",
        context={"memory_pack": {"items": [], "inner": inner}},
        frozen_prefix=fp, session_has_history=False,
    )
    assert "今天很开心" in p1 and fp.inner_hash
    p2 = mod.format_turn_prompt(
        kind="user_chat", job="ask", prompt="嗯",
        context={"memory_pack": {"items": [], "inner": inner}},
        frozen_prefix=fp, session_has_history=True,
    )
    # 看法/日记已在冻结前缀去重，运行态 feel 拆出冻结前缀动态保留以便即时更新或清空
    assert "很认真" not in p2 and p2.count("今天很开心") == 1
    p3 = mod.format_turn_prompt(
        kind="user_chat", job="ask", prompt="好",
        context={"memory_pack": {"items": [], "inner": {"views": inner["views"]}}},
        frozen_prefix=fp, session_has_history=True,
    )
    assert "今天很开心" not in p3 and "很认真" not in p3

    # 重启序列化恢复后 inner_hash 与 standing_map 完整保留
    restored = mod.FrozenSessionPrefix.from_dict(fp.to_dict())
    assert restored is not None and restored.inner_hash == fp.inner_hash and restored.rules_injected is True

    # scheduled_job 不再塞脆弱的 run_id=0 提示词补丁
    sched_p = mod.format_turn_prompt(kind="scheduled_job", job="morning", prompt="写早报", context={})
    assert "请传 run_id=0" not in sched_p


@pytest.mark.asyncio(loop_scope="session")
async def test_note_list_normalizes_key_and_bg_lane_isolates_concern_and_brief(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    who = Principal("nijika", "key:nijika", frozenset({"read", "write", "sealed", "nijika"}))
    st = SimpleNamespace(pool=pool, sealer=sealer, brain=SimpleNamespace(today_fn=lambda: __import__("datetime").date(2026, 11, 24)), loop=None)

    # 存入大写带空格的 key，用同样的大写带空格去 list 必须查得到
    w = await nijika_mcp.nijika_note_op(st, who, op="set", key="Pref: Coffee Style", body="拿铁不加糖")
    assert w["ok"] is True
    got = await nijika_mcp.nijika_note_op(st, who, op="list", key="Pref: Coffee Style")
    assert got["ok"] is True and len(got["notes"]) == 1 and got["notes"][0]["body"] == "拿铁不加糖"

    # 后台车道（lane='bg'）下，_chat_thread_of_current_turn 即使存在全局 busy_run_id 也绝不串台绑定前台对话
    async with pool.acquire() as c:
        run_id = await c.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, status, input) VALUES ('ask', 'owner', 'hermes-nijika', 'running', '') RETURNING id"
        )
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        await c.execute("INSERT INTO chat_messages(thread_id, role, speaker, run_id, status) VALUES ($1, 'assistant', 'nijika', $2, 'streaming')", tid, run_id)
        await nijika_bridge.ensure_state_row(c)
        await c.execute("UPDATE nijika_bridge_state SET busy_run_id = $1 WHERE id = 1", run_id)

        tok = nijika_bridge.set_mcp_turn_meta({"lane": "bg", "task_id": 999, "run_id": None})
        try:
            assert await nijika_mcp._chat_thread_of_current_turn(c) is None
        finally:
            nijika_bridge.reset_mcp_turn_meta(tok)


@pytest.mark.asyncio(loop_scope="session")
async def test_resolve_conversation_root_and_history_recursive_cte_capped(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    rt = chat_bridge_runtime.ChatBridgeRuntime(
        pool, sealer, None, None, settings,
        today_fn=lambda: __import__("datetime").date(2026, 11, 24),
        now_fn=lambda: __import__("datetime").datetime.now(),
    )
    async with pool.acquire() as c:
        prev = None
        ids = []
        for i in range(25):
            rid = await c.fetchval(
                "INSERT INTO butler_runs(job, trigger, model, status, input, summary, thread_id) VALUES ('ask', 'owner', 'hermes-nijika', 'done', $1, $2, $3) RETURNING id",
                sealer.seal(f"问题 {i}"),
                sealer.seal(f"回答 {i}"),
                prev,
            )
            ids.append(rid)
            prev = rid
        assert await chat_bridge_runtime.resolve_conversation_root(c, ids[-1], ids[-1]) == ids[0]
        hist = await rt._history(c, ids[-1], max_turns=16)
        assert len(hist) == 32  # 16 turns * (user + assistant)
        assert "问题 9" in hist[0]["content"] and "问题 24" in hist[-2]["content"]


def test_free_time_model_contract():
    ft_src = (ROOT / "deploy/runtime/free-time.sh").read_text(encoding="utf-8")
    assert "gemini-4-carbon-high" not in ft_src
