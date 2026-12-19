"""带长链接的回复不能卡住整页对话或台面气泡。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("entry", ["ask", "bubble"])
def test_chat_markdown_performance(entry):
    script = Path(__file__).with_name("chat_markdown_performance.mjs")
    result = subprocess.run(["node", str(script), entry], capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stdout + result.stderr
