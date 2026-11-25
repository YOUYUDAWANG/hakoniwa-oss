"""采集器写的小时段标题用本机时间（2026-11-15 回归：东京凌晨 1 点那一格写成「16:00-17:00」，那是 UTC）。"""

from __future__ import annotations

import importlib.util
import os
import time
from datetime import datetime, timezone
from pathlib import Path

DEPLOY_MAC = Path(__file__).resolve().parent.parent / "deploy" / "mac"


def test_activitywatch_title_uses_local_hours(monkeypatch) -> None:
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    try:
        spec = importlib.util.spec_from_file_location("alife_collector_tz", str(DEPLOY_MAC / "alife-collector.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        w0 = datetime(2026, 11, 14, 16, 0, tzinfo=timezone.utc)
        w1 = datetime(2026, 11, 14, 17, 0, tzinfo=timezone.utc)
        evt = mod.aggregate_aw_events([{"timestamp": w0.isoformat(), "duration": 600, "data": {"app": "Cursor"}}], [], w0, w1, host="macbook")
        assert evt["title"].endswith("01:00-02:00"), evt["title"]
    finally:
        monkeypatch.delenv("TZ", raising=False)
        time.tzset()
