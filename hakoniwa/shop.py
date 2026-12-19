"""Optional commerce ledger extension hook (disabled in the open-source distribution)."""

from __future__ import annotations

from datetime import date
from typing import Any


async def digest(conn: Any, start: date, end: date, *args: Any, **kwargs: Any) -> dict[str, Any]:
    return {"enabled": False, "orders": 0, "revenue_jpy": 0, "profit_jpy": 0, "items": []}


async def receipts_by_day(conn: Any, membership: str, start: date, end: date, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
    return []
