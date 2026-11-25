"""「刚改了什么」浮条：认得各页、撤销覆盖面、鼠标停在上面时不自己收起（交互账本 U20）。"""

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("space_recent_change_pages.mjs")


@pytest.mark.skipif(shutil.which("node") is None, reason="要本机的 node")
def test_recent_change_bar_pages_and_hover_keeps_it():
    r = subprocess.run(["node", str(SCRIPT)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-1500:]
