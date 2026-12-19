"""阶段 2.1：对话耗时埋点（first_progress_ms / first_visible_ms / api_calls / tools）与统计命令测试。"""

from __future__ import annotations

import json
import pytest

from hakoniwa import chat_timing, nijika_bridge


@pytest.mark.asyncio(loop_scope="session")
async def test_progress_and_complete_record_timing_and_summarize(pool, clean, settings):
    async with pool.acquire() as conn:
        run_id = await conn.fetchval(
            "INSERT INTO butler_runs(job, trigger, status, model) VALUES ('ask', 'owner', 'running', 'hermes-nijika') RETURNING id"
        )
        task_id = await conn.fetchval(
            """INSERT INTO nijika_inbox(task_kind, sender, content, bridge_status, run_id, claimed_at, created_at)
               VALUES ('user_chat', 'owner', '测试耗时', 'claimed', $1, now() - interval '1 second', now() - interval '4 seconds')
               RETURNING id""",
            run_id,
        )

    # 1. 心跳不算进度，不写 first_progress_ms
    await nijika_bridge.apply_progress(pool, None, {"task_id": task_id, "run_id": run_id, "execution_started": True})
    async with pool.acquire() as conn:
        t0 = json.loads(await conn.fetchval("SELECT timing::text FROM nijika_inbox WHERE id = $1", task_id))
    assert "last_heartbeat_at" in t0
    assert "first_progress_ms" not in t0 and "execution_started_at" not in t0

    # 2. 首次 tool_start 记 first_progress_ms，但不记 first_visible_ms
    await nijika_bridge.apply_progress(
        pool,
        None,
        {"task_id": task_id, "run_id": run_id, "tool_start": {"id": "c1", "tool": "hakoniwa_pulse"}},
    )
    async with pool.acquire() as conn:
        t1 = json.loads(await conn.fetchval("SELECT timing::text FROM nijika_inbox WHERE id = $1", task_id))
    assert "first_progress_ms" in t1 and t1["first_progress_ms"] >= 2000
    assert "first_visible_ms" not in t1

    # 3. 首次文字 delta 记 first_visible_ms，不覆盖已有的 first_progress_ms
    await nijika_bridge.apply_progress(
        pool,
        None,
        {"task_id": task_id, "run_id": run_id, "text_delta": "好呀，我刚看完了。"},
    )
    async with pool.acquire() as conn:
        t2 = json.loads(await conn.fetchval("SELECT timing::text FROM nijika_inbox WHERE id = $1", task_id))
    assert t2["first_progress_ms"] == t1["first_progress_ms"]
    assert "first_visible_ms" in t2 and t2["first_visible_ms"] >= t1["first_progress_ms"]

    # 4. complete_task 写入 api_calls / served_model / tools（保留已有 first_*）
    res = await nijika_bridge.complete_task(
        pool,
        None,
        None,
        {
            "task_id": task_id,
            "run_id": run_id,
            "status": "done",
            "reply": "好呀，我刚看完了。",
            "served_model": "claude-opus-5-5",
            "api_calls": 2,
            "tool_calls": [
                {"id": "c1", "tool": "hakoniwa_pulse", "ok": True, "ms": 420, "summary": "ok"},
            ],
        },
    )
    assert res["ok"] is True

    async with pool.acquire() as conn:
        t3 = json.loads(await conn.fetchval("SELECT timing::text FROM nijika_inbox WHERE id = $1", task_id))
        assert t3["first_progress_ms"] == t1["first_progress_ms"]
        assert t3["first_visible_ms"] == t2["first_visible_ms"]
        assert t3["api_calls"] == 2
        assert t3["served_model"] == "claude-opus-5-5"
        assert t3["tools"] == [{"name": "hakoniwa_pulse", "ok": True, "ms": 420}]

        report = await chat_timing.summarize_chat_timing(conn, days=7)

    assert report["n"] == 1
    assert report["timed_n"] == 1
    assert report["waited_gt_2s"] == 1
    assert report["api_calls_p50"] == 2.0
    b12 = next(b for b in report["buckets"] if b["bucket"] == "1-2")
    assert b12["n"] == 1
    assert b12["first_progress_p50_ms"] == t1["first_progress_ms"]
    assert report["tools"][0]["name"] == "hakoniwa_pulse"
    assert report["tools"][0]["p50_ms"] == 420
    assert report["tools"][0]["first_in_1_2"] == 1
    assert report["models"][0]["model"] == "claude-opus-5-5"

    rendered = chat_timing.format_chat_timing(report)
    assert "对话耗时统计" in rendered
    assert "hakoniwa_pulse" in rendered
    assert "claude-opus-5-5" in rendered


@pytest.mark.asyncio(loop_scope="session")
async def test_cli_chat_timing_cmd_runs(pool, clean, settings, monkeypatch, capsys):
    import argparse
    import asyncpg
    from hakoniwa import cli

    monkeypatch.setattr(cli, "_conn", lambda: asyncpg.connect(settings.dsn))
    await cli.chat_timing_cmd(argparse.Namespace(days=7, json=True))
    out = json.loads(capsys.readouterr().out)
    assert out["days"] == 7 and out["n"] == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_context_sections_returns_only_requested(pool, clean, settings):
    from datetime import date, datetime
    from types import SimpleNamespace
    from zoneinfo import ZoneInfo
    from hakoniwa import auth, nijika_mcp
    from hakoniwa.seal import Sealer

    tz = ZoneInfo("Asia/Tokyo")
    st = SimpleNamespace(
        pool=pool,
        sealer=Sealer(settings.seal_key.get_secret_value()),
        settings=settings,
        brain=SimpleNamespace(
            today_fn=lambda: date(2026, 11, 22),
            now_fn=lambda: datetime(2026, 11, 22, 9, 0, tzinfo=tz),
            settings=settings,
        ),
    )
    who = auth.Principal(kind="owner", name="owner", scopes=frozenset(auth.SCOPES))
    out = await nijika_mcp.nijika_context_op(st, who, sections="waiting,mail")
    assert out["ok"] is True
    assert out["sections"] == ["mail", "waiting"]
    assert "waiting_today" in out and "mail_todos" in out
    assert "butler_notes" not in out and "recordings" not in out and "projects" not in out

    with pytest.raises(ValueError):
        await nijika_mcp.nijika_context_op(st, who, sections="nonexistent_section")
