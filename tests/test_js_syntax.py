"""前端脚本语法检查（2026-11-09 回归）。

前端文件都是 ES 模块。Node 22 的 `node --check x.js` 对带 import 的文件一律返回通过，连 `const = ;` 都放过；
部署门禁和日常自检一直在用它，等于没查。一次重复声明的变量（`const down` 重名）让今天页整页加载失败，
是浏览器巡检才拦下的。这里按模块逐个检查，跑测试就能拦住。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "hakoniwa" / "static"


@pytest.mark.skipif(shutil.which("node") is None, reason="要本机的 node")
def test_all_frontend_scripts_parse_as_modules():
    bad = []
    for f in sorted(STATIC.rglob("*.js")):
        r = subprocess.run(["node", "--input-type=module", "--check"], stdin=f.open("rb"), capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            err = next((l for l in r.stderr.splitlines() if "Error" in l), r.stderr.strip()[:200])
            bad.append(f"{f.relative_to(STATIC)}: {err}")
    assert not bad, "前端语法错误：\n" + "\n".join(bad)


@pytest.mark.skipif(shutil.which("node") is None, reason="要本机的 node")
def test_module_check_really_catches_errors(tmp_path):
    """防止检查方式又退化成放行一切：故意写错的模块必须被拦下。"""
    f = tmp_path / "bad.js"
    f.write_text("import { a } from './x.js';\nconst x = 1;\nconst x = 2;\n", encoding="utf-8")
    r = subprocess.run(["node", "--input-type=module", "--check"], stdin=f.open("rb"), capture_output=True, text=True, timeout=30)
    assert r.returncode != 0 and "already been declared" in r.stderr
