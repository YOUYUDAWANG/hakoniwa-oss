"""Small durable admission receipts; bounded background checks for older M4A.

No song content or credentials enter a receipt. Playback only checks metadata;
full decoding is done during admission or a coalesced background inspection.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
import time
from pathlib import Path
from weakref import WeakValueDictionary

from . import music_integrity, music_remux

MAX_AGE_SECONDS = 24 * 3600
MAX_QUEUED = 16
_jobs: dict[tuple, asyncio.Task] = {}
_audit_locks: WeakValueDictionary = WeakValueDictionary()


def _signature(path: Path) -> list[int] | None:
    try:
        return list(music_remux.VariantCache._signature(path.stat()))
    except OSError:
        return None


def _receipt(path: Path) -> Path:
    return path.with_suffix(path.suffix + music_remux.INTEGRITY_RECEIPT_SUFFIX)


def _read(path: Path) -> dict:
    try:
        with _receipt(path).open("rb") as source:
            data = source.read(4097)
        if len(data) > 4096:
            return {}
        record = json.loads(data)
        if not isinstance(record, dict) or record.get("version") != 1:
            return {}
        return record
    except (OSError, ValueError):
        return {}


def state(path: Path, *, signature: list[int] | None = None) -> str:
    record = _read(path)
    signature = _signature(path) if signature is None else signature
    if signature is None or record.get("signature") != signature:
        return "missing"
    if record.get("valid") is False:
        return "invalid" if record.get("repairable", True) else "unrecoverable"
    if record.get("valid") is not True or not re.fullmatch(r"[a-f0-9]{64}", str(record.get("sha256", ""))):
        return "missing"
    checked = record.get("checked_at")
    if not isinstance(checked, (int, float)) or not -300 <= time.time() - checked <= MAX_AGE_SECONDS:
        return "stale"
    return "ready"


def ready(path: Path, source=None) -> bool:
    signature = list(music_remux.VariantCache._signature(os.fstat(source.fileno()))) if source else None
    return state(path, signature=signature) == "ready"


def _write(path: Path, record: dict) -> bool:
    # A replacement during the check must never inherit the previous admission.
    if _signature(path) != record["signature"]:
        return False
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=".integrity-", delete=False) as out:
            temporary = Path(out.name)
            json.dump({**record, "version": 1, "checked_at": time.time()}, out)
        temporary.replace(_receipt(path))
        return _signature(path) == record["signature"]
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


async def admit(path: Path, validated: dict) -> bool:
    # Verify the actual published inode, not the caller's former upload buffer.
    observed = await music_integrity.validate(path, hash_only=True)
    if observed["sha256"] != validated["sha256"]:
        return False
    return await asyncio.to_thread(_write, path, {**observed, "valid": True})


async def reject(path: Path, signature: list[int], *, repairable: bool = True) -> None:
    await asyncio.to_thread(_write, path, {"signature": signature, "valid": False, "repairable": repairable})


async def _inspect(path: Path) -> None:
    loop = asyncio.get_running_loop()
    lock = _audit_locks.setdefault(loop, asyncio.Lock())
    async with lock:
        status = await asyncio.to_thread(state, path)
        if status in ("ready", "invalid", "unrecoverable"):
            return
        signature = await asyncio.to_thread(_signature, path)
        if signature is None:
            return
        previous = await asyncio.to_thread(_read, path)
        expected = (
            previous.get("sha256")
            if previous.get("valid") is True and previous.get("signature") == signature
            else None
        )
        try:
            observed = await music_integrity.validate(path, hash_only=bool(expected))
            if expected and observed["sha256"] != expected:
                await reject(path, observed["signature"])
                return
            await asyncio.to_thread(_write, path, {**observed, "valid": True})
        except music_integrity.IntegrityBusy:
            pass  # Busy/timeout is not evidence of corruption; retry next pass.
        except music_remux.RemuxError:
            await reject(path, signature)
        except OSError:
            pass


def schedule(path: Path) -> None:
    """At most sixteen pending files and one background check per process loop."""
    loop = asyncio.get_running_loop()
    key = (loop, path)
    if key in _jobs or len(_jobs) >= MAX_QUEUED:
        return
    task = asyncio.create_task(_inspect(path))
    _jobs[key] = task

    def finished(done):
        _jobs.pop(key, None)
        if not done.cancelled():
            done.exception()
    task.add_done_callback(finished)
