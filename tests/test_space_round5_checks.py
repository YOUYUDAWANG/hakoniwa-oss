"""体验账本第 5 轮的回归（docs/ux-ledger.md U22–U26）：手机看图工具条、日历、邮箱、放映厅边距；搜索结果单击只排一首。"""

from __future__ import annotations

import subprocess
from pathlib import Path


def test_phone_layouts_and_search_click_queue():
    r = subprocess.run(["node", str(Path(__file__).parent / "space_round5_checks.mjs")], capture_output=True, text=True, timeout=170)
    assert r.returncode == 0, r.stdout + r.stderr
