"""2026-11-19 Batch 0 体检止血回归测试。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import living_desk, map_match, nijika_bridge, t3_dispatch

ROOT = Path(__file__).resolve().parent.parent


def test_detect_sensitivity_blocks_hard_floor_paths_and_destructive_sql():
    for fp in ("hakoniwa/auth.py", "hakoniwa/seal.py", "deploy/push.sh", "deploy/apply.sh"):
        assert t3_dispatch.detect_sensitivity("箱庭", [fp])[0] is True, fp
    assert t3_dispatch.detect_sensitivity("箱庭", ["hakoniwa/migrations/128_drop.sql"])[0] is True
    assert t3_dispatch.detect_sensitivity("煤炉管家", ["app.py"])[0] is True
    assert t3_dispatch.detect_sensitivity("箱庭", ["hakoniwa/pulse.py"])[0] is False


def test_map_match_defaults_off(monkeypatch):
    monkeypatch.delenv("HAKONIWA_MAP_MATCH_URL", raising=False)
    assert map_match.DEFAULT_MAP_MATCH_URL == ""
    assert map_match._match_url() == ""
    monkeypatch.setenv("HAKONIWA_MAP_MATCH_URL", "http://127.0.0.1:5000/")
    assert map_match._match_url() == "http://127.0.0.1:5000"


@pytest.mark.asyncio
async def test_active_caller_scopes_bg_lane_queries_claimed_status():
    conn = AsyncMock()
    conn.fetch.return_value = []
    res = await nijika_bridge.active_caller_scopes(conn, None, lane="bg")
    assert res is None
    sql = conn.fetch.call_args.args[0]
    assert "bridge_status='claimed'" in sql.replace(" ", "")
    assert "'running'" not in sql


def test_complete_task_idempotent_branch_includes_status_key():
    src = (ROOT / "hakoniwa/nijika_bridge.py").read_text(encoding="utf-8")
    idx = src.index('"already_complete": True')
    snippet = src[idx : idx + 220]
    assert '"status": prior' in snippet
    assert '"bridge_status": prior' in snippet


def test_living_desk_midnight_cut_and_dawn_reset():
    tz = ZoneInfo("Asia/Tokyo")
    assert living_desk.day_start_before(datetime(2026, 11, 19, 0, 1, tzinfo=tz)) == datetime(2026, 11, 19, 0, 0, tzinfo=tz)
    assert living_desk.day_start_before(datetime(2026, 11, 19, 3, 59, tzinfo=tz)) == datetime(2026, 11, 19, 0, 0, tzinfo=tz)


def test_space_wallpaper_picker_decoupled_from_legacy_os_view():
    picker = (ROOT / "hakoniwa/static/space/wallpaper-picker.js").read_text(encoding="utf-8")
    assert "../views/os.js" not in picker
    assert "./wallpaper-data.js" in picker


def test_install_sh_enables_all_core_timers():
    install_sh = (ROOT / "deploy/install.sh").read_text(encoding="utf-8")
    for unit in ("hakoniwa-review.timer", "hakoniwa-voice.timer", "hakoniwa-insight.timer"):
        assert unit in install_sh, unit
