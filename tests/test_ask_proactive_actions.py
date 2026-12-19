"""虹夏主动消息就地挂拍板卡与跳转入口的前端行为测试（1280×800 与 390×844）。"""

from __future__ import annotations

import subprocess
from pathlib import Path


def test_proactive_message_decide_link_and_inline_approval_strip():
    r = subprocess.run(
        ["node", str(Path(__file__).parent / "ask_proactive_actions.mjs")],
        capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 0, r.stdout + r.stderr
