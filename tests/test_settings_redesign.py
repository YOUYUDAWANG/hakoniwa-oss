"""箱庭设置重写（2026-11-23）：轻量配置/运维接口 + 原生六分页浏览器回归。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from hakoniwa import db, server

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.asyncio(loop_scope="session")
async def test_lightweight_butler_config_and_ops_endpoints(pool, clean, settings):
    """GET /api/butler/config 与 GET /api/butler/ops 不带 500KB 对话历史，返回采样时间、周期任务健康与运维字段。"""
    async with pool.acquire() as conn:
        await db.heartbeat(conn, "voice")
        await conn.execute("UPDATE settings SET updated_at = now() - interval '5 hours' WHERE key = 'heartbeat.voice'")
    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        cfg_resp = tc.get("/api/butler/config", headers=h)
        assert cfg_resp.status_code == 200
        cfg = cfg_resp.json()
        assert {"config", "prefs", "loop", "schedule_plan"} <= set(cfg)
        assert "chat_turns" not in cfg and "runs" not in cfg

        ops_resp = tc.get("/api/butler/ops", headers=h)
        assert ops_resp.status_code == 200
        ops = ops_resp.json()
        assert {"ready", "sampled_at", "jobs", "usage", "runs", "missed"} <= set(ops)
        assert "chat_turns" not in ops and "briefs" not in ops
        assert ops["sampled_at"]
        jobs = ops["jobs"]
        assert jobs["ok"] is False and jobs["stale"] == ["voice"]
        voice_row = next(j for j in jobs["jobs"] if j["name"] == "voice")
        assert voice_row["state"] == "stale" and "小时前" in voice_row["age_label"]
        scope_note = ops["usage"].get("scope_note") or ""
        assert scope_note.startswith("含箱庭云端") and "与小夏" in scope_note


def test_settings_redesign_browser_regression():
    """真浏览器回归：6 分页懒加载、真实数据量排版、开关尺寸、键帽右对齐、手机无横滑与机器页运维区。"""
    r = subprocess.run(
        ["node", str(ROOT / "tests" / "space_settings_redesign_behavior.mjs")],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
