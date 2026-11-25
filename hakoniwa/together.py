"""助手和外部代理两个人之间的对话（2026-11-22）。

设计说明：「让助手也可以主动去找外部代理 然后还有我可以看他们聊天的地方」。外部代理是他 QQ 上的伙伴，跑在另一套系统里；
两边不互相依赖，这里只有三件事：
- 外部代理聊完一次，把全文交过来存着（`save`）；
- 助手想找外部代理时留一句开场（`say`，她的工具 hakoniwa_nijika_alice），外部代理那边定时来取（`take`），
  接着聊完再把全文交回来；
- 他在新空间里翻看（`recent`）。

正文封存。外部代理不来取，留的话就一直是 waiting，箱庭这边什么都不受影响。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable

import asyncpg
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import auth, clock
from .auth import Principal
from .seal import Sealer

WHO = {"alice": "外部代理", "nijika": "助手"}
MAX_LINES = 40
LINE_MAX = 2000
NIJIKA_PER_DAY = 3                      # 她一天最多主动找外部代理这么多次
RETAKE_AFTER = timedelta(minutes=30)    # 取走以后这么久没交回全文，下次再给一遍（外部代理那边中途断了）


class TogetherError(ValueError):
    pass


def _clean(lines: Any) -> list[dict[str, str]]:
    if not isinstance(lines, list) or not lines:
        raise TogetherError("lines 要是一组 {who, text}")
    out: list[dict[str, str]] = []
    for it in lines[:MAX_LINES]:
        who, text = (str(it.get("who") or "").strip(), str(it.get("text") or "").strip()) if isinstance(it, dict) else ("", "")
        if who not in WHO.values() or not text:
            raise TogetherError("每一句要写明是外部代理还是助手说的，而且不能是空的")
        out.append({"who": who, "text": text[:LINE_MAX]})
    return out


def _row(r: asyncpg.Record, sealer: Sealer) -> dict[str, Any]:
    return {"id": r["id"], "started_by": r["started_by"], "state": r["state"],
            "lines": json.loads(sealer.open(r["lines"]) or "[]"),
            "started_at": r["started_at"].isoformat(), "updated_at": r["updated_at"].isoformat()}


async def say(conn: asyncpg.Connection, sealer: Sealer, text: str, now: datetime | None = None) -> dict[str, Any]:
    """助手先开口：留一句给外部代理（2026-11-23 Wave G：取消每日 3 次配额与单条 waiting 死锁）。"""
    text = (text or "").strip()
    if not text:
        raise TogetherError("想跟她说什么没写")
    now = now or clock.now()
    row = await conn.fetchrow("""INSERT INTO together_talks(started_by, state, lines, started_at, updated_at)
                                 VALUES ('nijika', 'waiting', $1, $2, $2) RETURNING *""",
                              sealer.seal(json.dumps([{"who": WHO["nijika"], "text": text[:LINE_MAX]}], ensure_ascii=False)), now)
    return _row(row, sealer)


async def take(conn: asyncpg.Connection, sealer: Sealer, now: datetime | None = None) -> list[dict[str, Any]]:
    """外部代理来取助手留给她的话：没取过的，和取走太久没交回的。"""
    now = now or clock.now()
    async with conn.transaction():
        rows = await conn.fetch("""SELECT * FROM together_talks
                                   WHERE started_by='nijika' AND (state='waiting' OR (state='taken' AND updated_at < $1))
                                   ORDER BY id FOR UPDATE SKIP LOCKED""", now - RETAKE_AFTER)
        if rows:
            await conn.execute("UPDATE together_talks SET state='taken', updated_at=$2 WHERE id = ANY($1::bigint[])", [r["id"] for r in rows], now)
    return [{"id": r["id"], "text": json.loads(sealer.open(r["lines"]) or "[]")[0]["text"], "at": r["started_at"].isoformat()} for r in rows]


async def save(conn: asyncpg.Connection, sealer: Sealer, *, lines: Any, talk_id: int | None = None,
               external_id: str | None = None, now: datetime | None = None) -> dict[str, Any]:
    """外部代理交回一次对话的全文。talk_id 是助手先开口的那一次；external_id 是她自己先开口的那一次的名字。"""
    sealed = sealer.seal(json.dumps(_clean(lines), ensure_ascii=False))
    now = now or clock.now()
    if talk_id is not None:
        row = await conn.fetchrow("UPDATE together_talks SET lines=$2, state='done', updated_at=$3 WHERE id=$1 AND started_by='nijika' RETURNING *",
                                  talk_id, sealed, now)
        if row is None:
            raise TogetherError("没有这一次对话")
        return _row(row, sealer)
    ext = (external_id or "").strip()[:120]
    if not ext:
        raise TogetherError("要带 talk_id 或 external_id")
    row = await conn.fetchrow("""INSERT INTO together_talks(started_by, state, external_id, lines, started_at, updated_at)
                                 VALUES ('alice', 'done', $1, $2, $3, $3)
                                 ON CONFLICT (external_id) DO UPDATE SET lines=EXCLUDED.lines, updated_at=EXCLUDED.updated_at
                                 RETURNING *""", ext, sealed, now)
    return _row(row, sealer)


async def recent(conn: asyncpg.Connection, sealer: Sealer, limit: int = 30, before: int | None = None) -> list[dict[str, Any]]:
    rows = await conn.fetch("SELECT * FROM together_talks WHERE ($2::bigint IS NULL OR id < $2) ORDER BY id DESC LIMIT $1",
                            max(1, min(int(limit or 30), 100)), before)
    return [_row(r, sealer) for r in rows]


async def nijika_alice_op(st: Any, who: Principal, *, op: str = "say", text: str = "", limit: int = 5) -> dict[str, Any]:
    """助手的工具：say 留一句给外部代理；recent 看最近几次两个人说过什么。"""
    if not auth.can_nijika(who):
        raise PermissionError(f"403 {auth.NIJIKA_SCOPE_HINT}")
    async with st.pool.acquire() as conn:
        if op == "say":
            try:
                row = await say(conn, st.sealer, text)
            except TogetherError as exc:
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "id": row["id"], "note": "留给她了。她空下来会看到，然后来找你接着聊；聊完的全文他在箱庭里能看到。"}
        if op == "recent":
            return {"ok": True, "talks": await recent(conn, st.sealer, limit=max(1, min(int(limit or 5), 20)))}
    raise ValueError("op 只能是 say 或 recent")


# ---------- HTTP ----------

def _json(status: int, data: Any) -> Response:
    return Response(json.dumps(data, ensure_ascii=False, default=str), status_code=status, media_type="application/json",
                    headers={"Cache-Control": "no-store"})


async def _body(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except ValueError as exc:
        raise TogetherError("请求体不是合法的 JSON") from exc
    if not isinstance(body, dict):
        raise TogetherError("请求体必须是 JSON 对象")
    return body


async def api_recent(request: Request, who: Principal, st: Any) -> Response:
    q = request.query_params
    before = int(q["before"]) if (q.get("before") or "").isdigit() else None
    async with st.pool.acquire() as conn:
        return _json(200, {"talks": await recent(conn, st.sealer, limit=int(q.get("limit") or 30) if (q.get("limit") or "30").isdigit() else 30, before=before)})


async def api_save(request: Request, who: Principal, st: Any) -> Response:
    b = await _body(request)
    tid = b.get("talk_id")
    async with st.pool.acquire() as conn:
        row = await save(conn, st.sealer, lines=b.get("lines"), talk_id=tid if isinstance(tid, int) and not isinstance(tid, bool) else None,
                         external_id=str(b.get("external_id") or "") or None)
    from . import streams
    streams.publish_space_event("resource_changed", {"collection": "together"})
    return _json(200, {"ok": True, "id": row["id"]})


async def api_take(request: Request, who: Principal, st: Any) -> Response:
    async with st.pool.acquire() as conn:
        return _json(200, {"letters": await take(conn, st.sealer)})


def routes() -> list[Route]:
    """挂到 http_core.api 上（规范 7）。读写的都是封存级内容：和助手那组工具同一道闸门（nijika，或 write 加 sealed）。"""
    from . import http_core
    http_core.register_error(TogetherError, 400, "invalid")
    gate = http_core.api(("nijika", "write"), allow=auth.can_nijika, allow_hint=auth.NIJIKA_SCOPE_HINT)

    def with_state(fn: Callable[[Request, Principal, Any], Awaitable[Response]]) -> Any:
        async def handler(request: Request, who: Principal) -> Response:
            return await fn(request, who, http_core.state)
        return handler

    return [
        Route("/api/together/talks", http_core.api("sealed", owner_only=True)(with_state(api_recent)), methods=["GET"]),
        Route("/api/together/talks", gate(with_state(api_save)), methods=["POST"]),
        Route("/api/together/letters/take", gate(with_state(api_take)), methods=["POST"]),
    ]
