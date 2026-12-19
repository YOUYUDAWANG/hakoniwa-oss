"""Optional automated media routine executor (disabled in the open-source distribution)."""

from __future__ import annotations

from typing import Any


class MediaRoutineError(ValueError):
    """Raised when an external media routine action is invalid or unavailable."""


def clean_action(action: Any) -> dict[str, Any] | None:
    if action is None or action == "":
        return None
    if isinstance(action, dict):
        return dict(action)
    raise MediaRoutineError("External media routines are not enabled in this deployment.")


async def execute(*args: Any, **kwargs: Any) -> dict[str, Any]:
    raise MediaRoutineError("External media routines are not enabled in this deployment.")


def summarize(result: dict[str, Any] | None) -> str:
    if not isinstance(result, dict):
        return ""
    return str(result.get("summary") or result.get("error") or "")
