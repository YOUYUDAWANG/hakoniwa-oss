"""活态空间的 SSE 广播总线（desk_patch / cartridge_patch / wallpaper_patch / space_action / resource_changed）。

2026-11-15 起这个模块只剩广播总线。原来同在这里的「信息流简报」（stream_briefings 表、/api/streams/briefings 两个接口、
旧大脑的 stream_pending / write_stream_briefing / mark_stream_done 三个工具）按用户当天的决定退役删除，表由迁移 096 删掉。
2026-11-16：wallpaper_patch（虹夏换壁纸立刻可见）、space_action（切页导航）。
"""

from __future__ import annotations

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import secrets
from typing import Any, AsyncIterator


# ---------- 活态空间 SSE 广播总线（desk_patch / cartridge_patch / wallpaper_patch / space_action） ----------

_SPACE_RECENT_MAX = 256
_SPACE_SUBSCRIBERS: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = set()
_SPACE_RECENT: deque[dict[str, Any]] = deque(maxlen=_SPACE_RECENT_MAX)
_SPACE_GEN = secrets.token_hex(4)
_SPACE_SEQ = 0


def space_generation() -> str:
    """当前进程的 8 位十六进制事件流代际号（重启即变，用于识别跨重启断号）。"""
    return _SPACE_GEN


def space_seq() -> int:
    """当前已广播的最大事件序号。"""
    return _SPACE_SEQ


def space_cursor(seq: int | None = None) -> str:
    """返回标准 SSE 游标 `{gen}:{seq}`。"""
    return f"{_SPACE_GEN}:{_SPACE_SEQ if seq is None else int(seq)}"


def parse_space_cursor(raw: str | int | None) -> tuple[str | None, int]:
    """解析客户端传来的 Last-Event-ID / since 游标。

    兼容两种合法格式：
    - 新格式 `{gen}:{seq}` → `(gen, seq)`
    - 旧格式纯非负整数 `42` → `(None, 42)`
    空值返回 `(None, 0)`；非法格式返回 `("__invalid__", -1)`。
    """
    if raw is None:
        return None, 0
    if isinstance(raw, int):
        return (None, raw) if raw >= 0 else ("__invalid__", -1)
    text = str(raw).strip()
    if not text:
        return None, 0
    if ":" in text:
        gen_part, sep, seq_part = text.rpartition(":")
        gen_part = gen_part.strip()
        seq_part = seq_part.strip()
        if sep and gen_part and seq_part.isascii() and seq_part.isdigit():
            return gen_part, int(seq_part)
        return "__invalid__", -1
    if text.isascii() and text.isdigit():
        return None, int(text)
    return "__invalid__", -1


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
        "gen": _SPACE_GEN,
        "cursor": f"{_SPACE_GEN}:{_SPACE_SEQ}",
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


def active_subscriber_count() -> int:
    """当前在线订阅 `/api/space/stream` SSE 的客户端数（用于按需加快实时收信脉搏）。"""
    return sum(1 for loop, _ in list(_SPACE_SUBSCRIBERS) if not loop.is_closed())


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
    return items[-max(1, min(int(limit or 20), _SPACE_RECENT_MAX)):]


def recent_space_events_checked(
    last_event_id: str | int | None = None,
    *,
    limit: int | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """按游标校验连续性并读取待回放事件，返回 `(events, needs_resync)`。

    以下任一情况返回 `([], True)` 触发客户端全量快照自愈：
    1. 游标格式非法；
    2. 代际号不匹配（服务端已重启）；
    3. 序号超前于当前 `_SPACE_SEQ`（含旧纯数字 Last-Event-ID 跨重启回绕）；
    4. 中间事件已滑出环形缓冲窗口（最老留存事件序号 > client_seq + 1）。
    """
    if last_event_id is None or (isinstance(last_event_id, str) and not last_event_id.strip()):
        return [], False
    if isinstance(last_event_id, int) and last_event_id == 0:
        return [], False
    if isinstance(last_event_id, str) and last_event_id.strip() == "0":
        return [], False

    client_gen, client_seq = parse_space_cursor(last_event_id)
    if client_seq < 0:
        return [], True
    if client_gen is not None and client_gen != _SPACE_GEN:
        return [], True
    if client_seq > _SPACE_SEQ:
        return [], True
    if client_seq == _SPACE_SEQ:
        return [], False

    if not _SPACE_RECENT:
        return [], True
    oldest_seq = int(_SPACE_RECENT[0]["id"])
    if oldest_seq > client_seq + 1:
        return [], True

    items = [e for e in _SPACE_RECENT if int(e["id"]) > client_seq]
    if limit is not None:
        max_n = max(1, min(int(limit), _SPACE_RECENT_MAX))
        if len(items) > max_n:
            return [], True
    return items, False


def clear_space_events() -> None:
    """清空内存最近广播缓冲（仅供测试隔离使用）。"""
    _SPACE_RECENT.clear()


def reset_space_generation(new_gen: str | None = None) -> str:
    """重置代际与序号并清空缓冲（模拟服务端重启，仅供测试使用）。"""
    global _SPACE_GEN, _SPACE_SEQ
    _SPACE_GEN = (new_gen or secrets.token_hex(4)).strip()
    _SPACE_SEQ = 0
    _SPACE_RECENT.clear()
    return _SPACE_GEN


def format_sse(event_type: str, payload: dict[str, Any], event_id: int | str | None = None) -> str:
    """序列化标准 SSE 帧（兼容 int 与 `{gen}:{seq}` 字符串游标）。"""
    lines: list[str] = []
    if event_id is not None and str(event_id).strip() != "":
        lines.append(f"id: {event_id}")
    if event_type:
        lines.append(f"event: {event_type}")
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    for ln in raw.splitlines() or ["{}"]:
        lines.append(f"data: {ln}")
    return "\n".join(lines) + "\n\n"


async def iter_space_sse(
    *,
    snapshot_fn: Any,
    since_raw: str = "",
    once: bool = False,
    is_disconnected: Any = None,
    server_stopping: Any = None,
    stop_poll: float = 0.5,
    ping_interval: float = 25.0,
) -> AsyncIterator[str]:
    """统一的空间 SSE 流生成器：先订阅再取快照 + 代际/超窗断号触发 `space_resync` + 按 seq 去重。"""
    since_clean = str(since_raw or "").strip()

    async def _initial_frames(sub_seq: int) -> tuple[list[str], int]:
        desk_payload = await snapshot_fn()
        anchor_cursor = space_cursor(sub_seq)
        frames = [format_sse("desk_patch", desk_payload, event_id=anchor_cursor)]
        sent_seq = sub_seq
        if since_clean and since_clean != "0":
            backlog, needs_resync = recent_space_events_checked(since_clean)
            if needs_resync:
                frames.append(
                    format_sse(
                        "space_resync",
                        {"cursor": anchor_cursor, "generation": space_generation(), "seq": sub_seq},
                        event_id=anchor_cursor,
                    )
                )
            else:
                for ev in backlog:
                    ev_seq = int(ev["id"])
                    sent_seq = max(sent_seq, ev_seq)
                    frames.append(format_sse(ev["event"], ev["data"], event_id=ev.get("cursor") or space_cursor(ev_seq)))
        return frames, sent_seq

    if once:
        frames, _ = await _initial_frames(space_seq())
        for frame in frames:
            yield frame
        return

    loop = asyncio.get_running_loop()
    async with subscribe_space_events(maxsize=64) as q:
        sub_seq = space_seq()
        frames, sent_seq = await _initial_frames(sub_seq)
        for frame in frames:
            yield frame
        last_sent = loop.time()
        while not (server_stopping and server_stopping()):
            if is_disconnected and await is_disconnected():
                break
            try:
                ev = await asyncio.wait_for(q.get(), timeout=stop_poll)
            except asyncio.TimeoutError:
                if loop.time() - last_sent >= ping_interval:
                    last_sent = loop.time()
                    yield ": keepalive\n\n"
                continue
            ev_seq = int(ev["id"])
            if ev_seq <= sent_seq:
                continue
            sent_seq = ev_seq
            last_sent = loop.time()
            yield format_sse(ev["event"], ev["data"], event_id=ev.get("cursor") or space_cursor(ev_seq))

