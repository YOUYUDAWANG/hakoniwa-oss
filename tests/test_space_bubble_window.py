"""气泡是这段对话的小窗（2026-11-22，需求：「气泡和这个对话界面还是有点割裂」）：真浏览器里走一遍，见 space_bubble_window.mjs。"""

from __future__ import annotations

import subprocess
from pathlib import Path


def test_bubble_is_a_small_window_onto_the_same_conversation():
    r = subprocess.run(["node", str(Path(__file__).parent / "space_bubble_window.mjs")], capture_output=True, text=True, timeout=150)
    assert r.returncode == 0, r.stdout + r.stderr


def test_bubble_streaming_no_flicker_no_stage_hide_and_seamless_handoff():
    r = subprocess.run(["node", str(Path(__file__).parent / "space_bubble_streaming_and_handoff.mjs")], capture_output=True, text=True, timeout=150)
    assert r.returncode == 0, r.stdout + r.stderr
