"""Optional external cinema media ingestion adapter (disabled in the open-source distribution)."""

from __future__ import annotations

from contextlib import asynccontextmanager
import re
from typing import Any, AsyncIterator


class CinemaMediaError(RuntimeError):
    """Base error for optional external cinema media ingestion."""


class CinemaMediaOff(CinemaMediaError):
    """Raised when external cinema media ingestion is not configured."""


class Client:
    """Stub client for optional external cinema media ingestion."""

    def __init__(self, settings: Any = None, *args: Any, **kwargs: Any) -> None:
        self.settings = settings

    async def call(self, action: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise CinemaMediaOff("External cinema media adapter is not configured.")


class StatusClient(Client):
    """Stub status client for optional external cinema media ingestion."""


def scrub_sensitive_text(text: Any, fallback: str = "", max_len: int = 160) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if not s:
        return fallback
    return s[:max_len]


def explain_alice_error(payload: Any) -> str:
    if isinstance(payload, dict):
        return str(payload.get("error") or payload.get("message") or "")
    return str(payload or "")


def episode_job_target(title: str) -> dict[str, Any] | None:
    return None


def catalog_link_allowed(url: str) -> bool:
    return False


def confirmed_save_receipt(payload: Any) -> bool:
    return False


def unconfirmed_save_receipt(payload: Any) -> bool:
    return False


def ingest_receipt(payload: Any) -> dict[str, Any]:
    return {"ok": False, "confirmed": False, "error": "External cinema media adapter is not configured."}


async def status_library_check(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return {"ok": False, "enabled": False}


async def list_subscriptions(conn: Any, owner: str = "", limit: int = 20, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
    return []


async def list_jobs(conn: Any, owner: str = "", limit: int = 20, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
    return []


async def record_subscription(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return {"ok": False, "disabled": True}


async def record_job(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return {"ok": False, "disabled": True}


async def refresh_jobs(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
    return []


async def refresh_subscriptions(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
    return []


async def load_popular_snapshot(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
    return None


async def save_popular_snapshot(*args: Any, **kwargs: Any) -> None:
    return None


async def save_title_job(*args: Any, **kwargs: Any) -> dict[str, Any]:
    raise CinemaMediaOff("External cinema media adapter is not configured.")


async def save_with_receipt(*args: Any, **kwargs: Any) -> dict[str, Any]:
    raise CinemaMediaOff("External cinema media adapter is not configured.")


@asynccontextmanager
async def claim_fill_targets(*args: Any, **kwargs: Any) -> AsyncIterator[set[str]]:
    yield set()
