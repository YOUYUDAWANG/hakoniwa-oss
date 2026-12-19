"""Optional commerce mail-ledger extension hook (disabled in the open-source distribution)."""

from __future__ import annotations

from typing import Any


async def sync_yahoo_mail_ledger(conn: Any, sealer: Any = None, *args: Any, **kwargs: Any) -> dict[str, Any]:
    return {"ok": True, "skipped": True, "inserted": 0}
