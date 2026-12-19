"""页面上不该出现字面的「null」（docs/ux-ledger.md U02、U21）。

原生的 append / replaceChildren / prepend / before / after 会把 null 当成文字「null」插进页面
（lib.js 的 el() 会跳过 null，原生方法不会）。线上见过两处：「刚改了什么」浮条、记一笔表单底下。
这里扫前端脚本：原生这几个方法的直接参数里，不许出现「条件 ? 东西 : null」、字面 null，
也不许是「const x = 条件 ? 东西 : null」这样可能为空的变量。要留空就写 ''，或者先 filter(Boolean)。"""

from __future__ import annotations

import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "hakoniwa" / "static"
CALL = re.compile(r"\.(append|replaceChildren|prepend|before|after)\(")


def _top_args(s: str, i: int) -> list[str]:
    """s[i] 是左括号：返回这次调用的顶层参数原文。"""
    depth, start, j, quote, out = 0, i + 1, i, None, []
    while j < len(s):
        c = s[j]
        if quote:
            if c == "\\":
                j += 2
                continue
            if c == quote:
                quote = None
        elif c in "'\"`":
            quote = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth == 0:
                out.append(s[start:j])
                return out
        elif c == "," and depth == 1:
            out.append(s[start:j])
            start = j + 1
        j += 1
    return out


def _null_args(path: Path) -> list[str]:
    s = path.read_text(encoding="utf-8")
    hits = []
    for m in CALL.finditer(s):
        for arg in _top_args(s, m.end() - 1):
            a = arg.strip()
            # Names repeat across unrelated functions. Check the closest declaration before this use.
            declarations = list(re.finditer(rf"\b(?:const|let)\s+{re.escape(a)}\s*=\s*([^;]*)", s[:m.start()])) if a.isidentifier() else []
            nullable = declarations and re.search(r"\?[^;]*:\s*null\s*$", declarations[-1][1])
            if a == "null" or nullable or (not a.startswith("el(") and re.search(r"\?[^?]*:\s*null\s*$", a, re.S)):
                hits.append(f"{path.relative_to(STATIC)}:{s.count(chr(10), 0, m.start()) + 1} .{m.group(1)}(… {a[:60]} …)")
    return hits


def test_native_dom_inserts_never_get_null():
    hits = [h for p in sorted(STATIC.rglob("*.js")) if "vendor" not in p.parts and "agent-ui" not in p.parts for h in _null_args(p)]
    assert not hits, "这些地方可能把 null 当成文字「null」显示出来，改成 '' 或先 filter(Boolean)：\n" + "\n".join(hits)
