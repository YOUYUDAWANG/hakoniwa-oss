"""打开桌面后等到根节点出现再读。固定等两秒半时，机器忙会读到空。"""

from __future__ import annotations

import subprocess
from pathlib import Path

BEHAVIOR = Path(__file__).parent / "desktop_ready_behavior.mjs"


def test_desktop_root_is_read_after_it_appears():
    result = subprocess.run(["node", "--test", str(BEHAVIOR)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
