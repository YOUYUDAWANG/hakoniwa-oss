"""体验账本第 2 轮的回归（docs/ux-ledger.md U03 U04 U05 U07）：手机播放条和说话栏、看图 Esc、放映厅按 / 搜片。"""

from __future__ import annotations

import subprocess
from pathlib import Path


def test_phone_bars_gallery_escape_and_cinema_search():
    r = subprocess.run(["node", str(Path(__file__).parent / "space_round2_checks.mjs")], capture_output=True, text=True, timeout=150)
    assert r.returncode == 0, r.stdout + r.stderr
