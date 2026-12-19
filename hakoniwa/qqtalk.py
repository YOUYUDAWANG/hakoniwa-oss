"""Optional external chat-archive collector hook (disabled in the open-source distribution)."""

from __future__ import annotations

from typing import Any


def enabled(settings: Any) -> bool:
    return False


async def collect(pool: Any, sealer: Any, settings: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
    return {"ok": True, "skipped": True, "collected": 0}
