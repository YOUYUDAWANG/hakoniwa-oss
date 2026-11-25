"""整页对话里她回复的单个换行按换行显示，清单不再挤成一行（2026-11-16 线上）。"""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_soft_breaks_plugin_splits_lines_but_not_code():
    script = Path(__file__).parent / "test_chat_soft_breaks.mjs"
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


def test_ask_markdown_uses_soft_breaks():
    md = (ROOT / "frontend" / "src" / "ask-markdown.tsx").read_text(encoding="utf-8")
    assert "remarkSoftBreaks" in md and "[remarkGfm, remarkSoftBreaks]" in md
