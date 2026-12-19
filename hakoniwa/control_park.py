"""短时寄存：页面还没连上时她下的操纵，等下一次心跳自动送出。

不入库：只活十几秒（与指令 20 秒作废同量级），进程重启即丢；
用来补「打开页面后再发一次」的缺口（ref）。
"""
from __future__ import annotations

import threading
import time
from typing import Any

from . import domain_registry

_LOCK = threading.Lock()
# (owner, surface) -> 最多一条（同页连点只留最新）
_PARK: dict[tuple[str, str], dict[str, Any]] = {}
_TTL_S = 20.0


def park(*, owner: str, surface: str, action: str, args: dict[str, Any] | None = None) -> None:
    who = str(owner or "").strip()
    surf = str(surface or "").strip()
    act = str(action or "").strip()
    if not who or not surf or not act:
        return
    with _LOCK:
        _PARK[(who, surf)] = {
            "action": act,
            "args": dict(args or {}),
            "until": time.monotonic() + _TTL_S,
        }


def claim(*, owner: str, surface: str) -> dict[str, Any] | None:
    """取出未过期的一条；没有或过期则 None。"""
    who = str(owner or "").strip()
    surf = str(surface or "").strip()
    if not who or not surf:
        return None
    now = time.monotonic()
    with _LOCK:
        item = _PARK.pop((who, surf), None)
    if not item or float(item.get("until") or 0) <= now:
        return None
    return {"action": item["action"], "args": dict(item.get("args") or {})}


def peek(*, owner: str, surface: str) -> dict[str, Any] | None:
    """测试用：看是否还寄存着（不取出）。"""
    who = str(owner or "").strip()
    surf = str(surface or "").strip()
    now = time.monotonic()
    with _LOCK:
        item = _PARK.get((who, surf))
    if not item or float(item.get("until") or 0) <= now:
        return None
    return {"action": item["action"], "args": dict(item.get("args") or {})}


def clear_all() -> None:
    """测试用。"""
    with _LOCK:
        _PARK.clear()


domain_registry.register_control_park(park_fn=park, claim_fn=claim)
