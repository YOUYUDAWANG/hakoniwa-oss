"""活态空间的 SSE 广播总线（desk_patch / cartridge_patch / wallpaper_patch / space_action / resource_changed）。

2026-11-15 起这个模块只剩广播总线。原来同在这里的「信息流简报」（stream_briefings 表、/api/streams/briefings 两个接口、
旧大脑的 stream_pending / write_stream_briefing / mark_stream_done 三个工具）按用户当天的决定退役删除，表由迁移 096 删掉。
2026-11-16：wallpaper_patch（助手换壁纸立刻可见）、space_action（切页导航）。
"""

from __future__ import annotations

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
from typing import Any, AsyncIterator


# ---------- 活态空间 SSE 广播总线（desk_patch / cartridge_patch / wallpaper_patch / space_action） ----------

_SPACE_SUBSCRIBERS: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = set()
_SPACE_RECENT: deque[dict[str, Any]] = deque(maxlen=64)
_SPACE_SEQ = 0


def _push_space_queue(q: asyncio.Queue[dict[str, Any]], msg: dict[str, Any]) -> None:
    if q.full():
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            pass
    try:
        q.put_nowait(msg)
    except asyncio.QueueFull:
        pass


def publish_space_event(event_type: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """向所有在线 `#/space` SSE 客户端广播无感热更新事件（跨事件循环安全）。"""
    if event_type == "resource_changed":
        from .observatory import invalidate_cache
        invalidate_cache()
    global _SPACE_SEQ
    _SPACE_SEQ += 1
    envelope = {
        "id": _SPACE_SEQ,
        "event": str(event_type or "space_patch").strip(),
        "data": dict(payload or {}),
        "ts": datetime.now(timezone.utc).isoformat(),
    }
    _SPACE_RECENT.append(envelope)
    stale: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = []
    for loop, q in list(_SPACE_SUBSCRIBERS):
        if loop.is_closed():
            stale.append((loop, q))
            continue
        try:
            loop.call_soon_threadsafe(_push_space_queue, q, envelope)
        except RuntimeError:
            stale.append((loop, q))
    for item in stale:
        _SPACE_SUBSCRIBERS.discard(item)
    return envelope


@asynccontextmanager
async def subscribe_space_events(maxsize: int = 32) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
    """订阅空间 SSE 实时事件流，断开连接时自动退订。"""
    loop = asyncio.get_running_loop()
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=max(4, int(maxsize)))
    entry = (loop, q)
    _SPACE_SUBSCRIBERS.add(entry)
    try:
        yield q
    finally:
        _SPACE_SUBSCRIBERS.discard(entry)


def recent_space_events(since_id: int = 0, limit: int = 20) -> list[dict[str, Any]]:
    """读取最近广播的空间事件（用于断线补发与测试核验）。"""
    items = [e for e in _SPACE_RECENT if int(e["id"]) > int(since_id or 0)]
    return items[-max(1, min(int(limit or 20), 64)):]


def clear_space_events() -> None:
    """清空内存最近广播缓冲（仅供测试隔离使用）。"""
    _SPACE_RECENT.clear()


def format_sse(event_type: str, payload: dict[str, Any], event_id: int | None = None) -> str:
    """序列化标准 SSE 帧。"""
    lines: list[str] = []
    if event_id is not None:
        lines.append(f"id: {int(event_id)}")
    if event_type:
        lines.append(f"event: {event_type}")
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    for ln in raw.splitlines() or ["{}"]:
        lines.append(f"data: {ln}")
    return "\n".join(lines) + "\n\n"

