"""Visible chat steps are tool names, not dispatch receipts."""
from __future__ import annotations

import re
from typing import Any

# The same operation label covers status, amend, stop and dispatch.
_OLD = "交后台查办"
_NEUTRAL = "调用后台工具"
# tool_summary joins labels (optionally counted) with a spaced middle dot.
_SUMMARY = re.compile(rf"(^| · ){_OLD}(?=(?: [0-9]+ 次)?(?: · |$))")


def step_label(tool: Any) -> str:
    label = str(tool.get("label") or "").split(" · ")[0].strip() if isinstance(tool, dict) else ""
    return _NEUTRAL if label == _OLD else label


def saved_tool(part: dict[str, Any]) -> dict[str, Any]:
    """Project old step labels on read. Keep counts, failures and verified receipts intact."""
    head, steps = part.get("label"), part.get("steps")
    if isinstance(head, str) and _OLD in head:
        part = {**part, "label": _SUMMARY.sub(r"\1" + _NEUTRAL, head)}
    if isinstance(steps, list) and any(isinstance(s, dict) and s.get("label") == _OLD for s in steps):
        part = {**part, "steps": [
            {**s, "label": _NEUTRAL} if isinstance(s, dict) and s.get("label") == _OLD else s for s in steps
        ]}
    return part
