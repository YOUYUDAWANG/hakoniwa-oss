"""第 1 轮连接感知与跨端对话收敛端到端回归测试（Stream 1，2026-12-04）。"""

from __future__ import annotations

import subprocess
from pathlib import Path


def test_conn_sense_talk_entry_drawer_and_bubble_steer_streaming():
    script = Path(__file__).with_name("ux_r1_conn_talk_regressions.mjs")
    res = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stdout + "\n" + res.stderr


def test_talk_chrome_music_scroll_and_nav_links():
    script = Path(__file__).with_name("talk_chrome_scroll_nav_browser.mjs")
    res = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=90)
    assert res.returncode == 0, res.stdout + "\n" + res.stderr
