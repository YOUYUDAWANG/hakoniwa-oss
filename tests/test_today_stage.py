"""今天页舞台（2026-11-09 回归）：问候语按钟点、手机上插画不被挤没、深色跟随系统。"""

from __future__ import annotations

import re
from pathlib import Path

from hakoniwa import server

STATIC = Path(server.__file__).parent / "static"


def test_greeting_period_depends_on_clock_not_dark_mode():
    js = (STATIC / "spatial.js").read_text(encoding="utf-8")
    body = js[js.index("export function getActiveMoodPeriod"):]
    body = body[: body.index("\n}\n")]
    assert "prefers-color-scheme" not in body and "dataset.theme" not in body, "深色模式不能决定是早上还是晚上"
    assert "getHours()" in body


def test_stage_art_is_not_squeezed_on_narrow_screens():
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    assert "calc(100% - 210px)" not in css, "插画宽度不能减去固定 210px，手机上会变成负数"
    frame = re.search(r"\.nijika-stage-art-frame \{([^}]*)\}", css).group(1)
    assert "118px" not in frame
