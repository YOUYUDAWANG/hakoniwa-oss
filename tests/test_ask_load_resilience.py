"""回归：对话页加载抗挂死、4 秒露出重试、本地缓存秒开与 401 清缓存。"""

from __future__ import annotations

import subprocess
from pathlib import Path


def _run_browser_case(name: str):
    r = subprocess.run(
        ["node", str(Path(__file__).parent / name)],
        capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 0, r.stdout + r.stderr


def test_ask_load_resilience():
    _run_browser_case("ask_load_resilience.mjs")


def test_ask_rejected_steer_keeps_draft_without_new_turn():
    _run_browser_case("ask_steer_conflict.mjs")
