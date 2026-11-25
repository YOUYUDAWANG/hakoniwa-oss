"""docs/acceptance.md 里列的每个验收检查都要真实存在（2026-11-09）：文档和测试脱节时这里先报。"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_every_listed_acceptance_check_exists():
    doc = (ROOT / "docs" / "acceptance.md").read_text(encoding="utf-8")
    refs = re.findall(r"(tests/[a-z_0-9]+\.py)::([a-z_0-9]+)", doc)
    assert len(refs) >= 25, "对照表里的检查少得不对劲"
    missing = [f"{f}::{t}" for f, t in refs
               if not (ROOT / f).exists() or not re.search(rf"^(async )?def {t}\(", (ROOT / f).read_text(encoding="utf-8"), re.M)]
    assert not missing, "docs/acceptance.md 列了不存在的检查：\n" + "\n".join(missing)
    for n in range(1, 8):   # 7 个场景都在
        assert re.search(rf"^## {n}\. ", doc, re.M), n
