"""Optional external music ingestion adapter (disabled in the open-source distribution)."""

from __future__ import annotations

import re
from typing import Any

DAILY = 0
LAST_RUN = "music_bring.last_run"
SWITCH = "music_bring.enabled"


def norm(value: Any) -> str:
    return re.sub(
        r"[\s/、,，・·\-_~〜()（）\[\]【】「」『』!！?？.。:：'\"]+",
        "",
        str(value or "").strip().lower(),
    )


class Library:
    """Stub music library index for optional external ingestion."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.items: list[dict[str, Any]] = []


class Online:
    """Stub online adapter for optional external music ingestion."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    @classmethod
    def from_settings(cls, *args: Any, **kwargs: Any) -> "Online | None":
        return None

    async def call(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"ok": False, "error": "External music ingestion adapter is not configured."}


async def enabled(conn: Any, *args: Any, **kwargs: Any) -> bool:
    return False


async def left_today(conn: Any, owner: str = "", day: Any = None, *args: Any, **kwargs: Any) -> int:
    return 0


async def set_setting(conn: Any, key: str, value: Any) -> None:
    return None


async def search_candidates(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
    return []


async def request_ingest(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return {"ok": False, "error": "External music ingestion adapter is not configured."}


async def submit(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return {"ok": False, "error": "External music ingestion adapter is not configured."}


async def sync(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
    return []


async def withdraw(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return {"ok": False, "error": "External music ingestion adapter is not configured."}


def choose(*args: Any, **kwargs: Any) -> Any:
    return None


async def _insert(*args: Any, **kwargs: Any) -> None:
    return None
