"""复盘模块局部无闪更新与 8 项交互不变量回归测试（Wave 4 单页试点）。"""
from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPACE = ROOT / "hakoniwa" / "static" / "space"


def test_review_dom_sync_modules_syntax() -> None:
    """确保复盘视图与原生局部同步辅助模块 ESM 语法合法且静态目录无 idiomorph 残留。"""
    assert not list((ROOT / "hakoniwa" / "static").rglob("*idiomorph*")), "static/ 下不得残留 idiomorph 文件"
    for name in ("review-dom-sync.js", "review-view.js"):
        src = (SPACE / name).read_bytes()
        r = subprocess.run(
            ["node", "--input-type=module", "--check"],
            input=src,
            capture_output=True,
            timeout=20,
        )
        assert r.returncode == 0, f"{name} 语法检查未通过: {r.stderr.decode('utf-8', 'ignore')}"


def test_review_dom_sync_browser_8_matrix_invariants() -> None:
    """真实 Chromium/Chrome 校验复盘模块 8 项局部刷新不变量（输入选区/IME/滚动折叠/媒体保活/闭包新鲜/并发防乱序/窄屏保焦/回退）。"""
    script = Path(__file__).resolve().parent / "space_review_dom_sync_behavior.mjs"
    r = subprocess.run(
        ["node", str(script)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]
