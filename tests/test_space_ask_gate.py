"""没叫她做的改动不抢页面（docs/ux-ledger.md 第 1 条）：后台改动只浮「去看看」，他刚开过口、她这一轮做的才换页。"""

from __future__ import annotations

import subprocess
from pathlib import Path


def test_background_changes_do_not_take_over_the_page():
    r = subprocess.run(["node", str(Path(__file__).parent / "space_ask_gate.mjs")], capture_output=True, text=True, timeout=90)
    assert r.returncode == 0, r.stdout + r.stderr
