"""聊天旁任务栏的刷新：答话时不冻结、工坊通知和网络恢复立即重取、断网带过时提示。"""

from __future__ import annotations

import subprocess
from pathlib import Path


def test_ask_side_refreshes_while_answering_and_after_reconnect():
    r = subprocess.run(["node", str(Path(__file__).parent / "ask_side_refresh.mjs")], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
