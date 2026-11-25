"""现役 CSS 结构完整性与旧桌面（#/os）僵尸规则退场守门。"""

from __future__ import annotations

import re
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "hakoniwa" / "static"
APP_CSS = STATIC / "app.css"


def _strip_comments_and_strings(css: str) -> str:
    cleaned = re.sub(r"/\*[\s\S]*?\*/", "", css)
    cleaned = re.sub(r'"[^"\\]*(?:\\.[^"\\]*)*"', '""', cleaned)
    return re.sub(r"'[^'\\]*(?:\\.[^'\\]*)*'", "''", cleaned)


def test_all_active_css_files_have_balanced_braces():
    targets = [
        APP_CSS,
        STATIC / "ui" / "tokens.css",
        STATIC / "ui" / "components.css",
        STATIC / "agent-ui" / "ask.css",
        *sorted((STATIC / "space").glob("*.css")),
    ]
    for path in targets:
        assert path.is_file(), f"缺少样式文件：{path}"
        cleaned = _strip_comments_and_strings(path.read_text(encoding="utf-8"))
        assert cleaned.count("{") == cleaned.count("}"), f"{path.name} 花括号不配对"


def test_legacy_os_zombie_selectors_stay_eradicated():
    text = APP_CSS.read_text(encoding="utf-8")
    assert ".os-ticket-stub" not in text, "已退场的 .os-ticket-stub 不应回到 app.css"
    assert not re.search(r"(?:^|\n)\.os-dock-squircle\s*\{", text), "已退场的 .os-dock-squircle 基础块不应回到 app.css"


def test_app_css_line_count_does_not_grow():
    lines = len(APP_CSS.read_text(encoding="utf-8").splitlines())
    assert lines <= 7813, f"app.css 行数只许降不许升：{lines} > 7813"
