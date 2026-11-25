"""细粒度电脑活动（窗口主题、网页域名、Git 提交）采集与脱敏过滤测试。"""

from __future__ import annotations

import importlib.util
from datetime import datetime, timezone
from pathlib import Path

from hakoniwa import events

_COL_PATH = Path(__file__).resolve().parent.parent / "deploy" / "mac" / "alife-collector.py"


def _load_collector():
    spec = importlib.util.spec_from_file_location("alife_collector_detail_test", _COL_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_aggregate_aw_detail_keeps_work_titles_and_filters_sensitive():
    mod = _load_collector()
    w0 = datetime(2026, 11, 18, 10, 0, tzinfo=timezone.utc)
    w1 = datetime(2026, 11, 18, 11, 0, tzinfo=timezone.utc)
    win_evts = [
        {"timestamp": w0.isoformat(), "duration": 600, "data": {"app": "Cursor", "title": "hakoniwa/review_hub.py - Cursor"}},
        {"timestamp": w0.isoformat(), "duration": 300, "data": {"app": "1Password", "title": "Vault Unlock"}},
        {"timestamp": w0.isoformat(), "duration": 200, "data": {"app": "Google Chrome", "title": "My Bank Password Login - Google Chrome"}},
    ]
    web_evts = [
        {"timestamp": w0.isoformat(), "duration": 420, "data": {"url": "https://arxiv.org/abs/2501.00001?token=abc", "title": "Attention Paper"}},
    ]
    evt = mod.aggregate_aw_detail(win_evts, [], web_evts, w0, w1, host="macbook")
    assert evt is not None
    assert evt["kind"] == "activity.detail"
    wins = evt["payload"]["windows"]
    assert len(wins) == 1
    assert wins[0]["app"] == "Cursor"
    assert wins[0]["label"] == "hakoniwa/review_hub.py"
    doms = evt["payload"]["web_domains"]
    assert doms == [{"domain": "arxiv.org", "label": "Attention Paper", "seconds": 420}]


def test_events_sanitize_activity_detail_and_git_commits():
    cleaned = events._sanitize_activity_detail({
        "host": "macbook",
        "windows": [
            {"app": "Terminal", "label": "pytest tests", "seconds": 120},
            {"app": "Chrome", "label": "bank password page", "seconds": 90},
        ],
        "web_domains": [
            {"domain": "github.com", "label": "Pull Requests", "seconds": 300},
        ],
    })
    assert len(cleaned["windows"]) == 1
    assert cleaned["windows"][0]["label"] == "pytest tests"
    assert cleaned["web_domains"][0]["domain"] == "github.com"

    git_clean = events._sanitize_git_commits({
        "host": "macbook",
        "commits": [{"repo": "hakoniwa", "sha": "abc1234567", "at": "2026-11-19T06:00:00+09:00", "subject": "feat: add map match"}],
    })
    assert len(git_clean["commits"]) == 1
    assert git_clean["commits"][0]["repo"] == "hakoniwa"
