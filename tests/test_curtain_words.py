"""派活进度的说法只照事件说话：没回音说没回音，失败说失败在哪，没人复查不报名字（2026-11-12）。"""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_curtain_words_say_only_what_happened():
    r = subprocess.run(["node", str(ROOT / "tests" / "curtain_words_check.mjs")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr


def test_progress_strip_no_longer_makes_up_a_step():
    src = (ROOT / "hakoniwa" / "static" / "views" / "os-preview-win.js").read_text(encoding="utf-8")
    assert "正在拉起编码环境" not in src          # 原来在没有任何进度时自己补的那句
    assert "initialCurtainState(item)" in src and "describeCurtainEvent(ev, coderName)" in src
    assert "没有人复查过" in src and "review_words" in src
    space_api = (ROOT / "hakoniwa" / "static" / "space" / "space-api.js").read_text(encoding="utf-8")
    assert "review_words" in space_api
