"""主页主位说明按句换行，代买勾选不回主页。"""

from __future__ import annotations

import subprocess
from pathlib import Path


def test_compass_why_is_plain_sentences_and_checklist_stays_off_the_desk():
    script = Path(__file__).parent / "test_compass_why_format.mjs"
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
