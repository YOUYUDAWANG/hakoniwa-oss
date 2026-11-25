"""说话栏撤下已完成的后台单：全是已上线 / 转存完成时不渲染 .ask-tasks，混有一条进行中时只显示这一条。"""

from __future__ import annotations

import subprocess
from pathlib import Path


def test_composer_hides_finished_background_tasks():
    r = subprocess.run(
        ["node", str(Path(__file__).parent / "ask_composer_tasks.mjs")],
        capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 0, r.stdout + r.stderr
