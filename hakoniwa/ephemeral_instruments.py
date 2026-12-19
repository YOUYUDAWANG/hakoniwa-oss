"""一次性情境器物生命周期层（复用自留地沙盒 + 封存 KV + 日页折档，零新表）。

核心边界：
1. 不新建数据库表、不新建独立应用平台、不向沙盒 iframe 开放通用宿主权限；
2. 生命周期元数据统一存放在对应造物隔离的加密键值 `_ephemeral_lifecycle`（AES-256-GCM）；
3. 归档（fold）≠ 删除：原造物、全部版本历史与全部加密 KV 永久保留，自动退出活跃架/台面并进入当日日页折档；
4. 归档态在服务端拒绝非系统键写入，确保回看时保持真实历史只读现场；
5. 再次使用（reopen）以全新 slug 分叉出干净新章节，旧章节原件丝毫不动。
"""

from __future__ import annotations

import json
import re
import secrets
from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import clock, http_core, sanctuary
from .auth import Principal
from .seal import Sealer, open_if_sealed

LIFECYCLE_KV_KEY = "_ephemeral_lifecycle"
VALID_TEMPLATES = frozenset({"gravity", "ribbon", "tray", "custom"})
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SLUG_SAFE_RE = re.compile(r"[^a-z0-9-]+")


def _today_iso(st: Any) -> str:
    tz = getattr(getattr(st, "settings", None), "tz", None) or "Asia/Tokyo"
    return clock.today(tz).isoformat()


def _clean_date(raw: Any) -> str:
    s = str(raw or "").strip()[:10]
    if not _DATE_RE.match(s):
        return ""
    try:
        date.fromisoformat(s)
    except ValueError:
        return ""
    return s


def _clean_anchor(raw: Any) -> dict[str, str] | None:
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or "").strip()[:40]
    ident = str(raw.get("id") or "").strip()[:80]
    title = str(raw.get("title") or "").strip()[:120]
    if not (kind or title):
        return None
    return {"kind": kind, "id": ident, "title": title}


def parse_lifecycle(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        obj = json.loads(raw)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def normalize_lifecycle(
    raw: dict[str, Any] | None,
    *,
    created_at: Any = None,
    today_iso: str = "",
) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    status = "archived" if str(src.get("status") or "").strip().lower() == "archived" else "active"
    tpl = str(src.get("template_kind") or "custom").strip().lower()
    if tpl not in VALID_TEMPLATES:
        tpl = "custom"
    expires_on = _clean_date(src.get("expires_on"))
    folded_day = _clean_date(src.get("folded_day"))
    created_day = _clean_date(src.get("created_day"))
    if not created_day and created_at:
        if isinstance(created_at, datetime):
            created_day = created_at.astimezone(ZoneInfo("Asia/Tokyo")).date().isoformat()
        else:
            created_day = str(created_at)[:10] if _DATE_RE.match(str(created_at)[:10]) else ""
    is_expired = bool(status == "active" and expires_on and today_iso and expires_on < today_iso)
    return {
        "ephemeral": bool(src),
        "status": status,
        "template_kind": tpl,
        "situation": str(src.get("situation") or "").strip()[:240],
        "expires_on": expires_on,
        "expired_hint": is_expired,
        "matter_anchor": _clean_anchor(src.get("matter_anchor")),
        "created_day": created_day,
        "folded_at": str(src.get("folded_at") or "").strip()[:40],
        "folded_day": folded_day,
        "chapter_note": str(src.get("chapter_note") or "").strip()[:300],
        "state_summary": str(src.get("state_summary") or "").strip()[:240],
        "forked_from": str(src.get("forked_from") or "").strip()[:80],
    }


def _slugify(title: str, prefix: str = "ephem") -> str:
    base = _SLUG_SAFE_RE.sub("-", re.sub(r"\s+", "-", (title or "").lower())).strip("-")[:24]
    stamp = datetime.now(timezone.utc).strftime("%m%d%H%M%S")
    rand = secrets.token_hex(3)
    return f"{prefix}-{base}-{stamp}-{rand}" if base else f"{prefix}-{stamp}-{rand}"


async def read_lifecycle(conn: asyncpg.Connection, sealer: Sealer, creation_id: int) -> dict[str, Any] | None:
    raw = await sanctuary.kv_get(conn, sealer, creation_id, LIFECYCLE_KV_KEY)
    return parse_lifecycle(raw)


async def is_archived_creation(conn: asyncpg.Connection, sealer: Sealer, creation_id: int) -> bool:
    lc = await read_lifecycle(conn, sealer, creation_id)
    return bool(lc and str(lc.get("status") or "").lower() == "archived")


async def list_ephemeral(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    today_iso: str,
    limit: int = 80,
) -> dict[str, Any]:
    items = await sanctuary.list_creations(conn, limit=limit)
    ids = [int(it["id"]) for it in items if it.get("id") and not it.get("is_sample")]
    lc_map: dict[int, dict[str, Any]] = {}
    if ids:
        rows = await conn.fetch(
            "SELECT creation_id, v_sealed FROM sanctuary_kv WHERE creation_id = ANY($1::bigint[]) AND k = $2",
            ids,
            LIFECYCLE_KV_KEY,
        )
        for r in rows:
            parsed = parse_lifecycle(open_if_sealed(sealer, r["v_sealed"]))
            if parsed:
                lc_map[int(r["creation_id"])] = parsed

    active: list[dict[str, Any]] = []
    archived: list[dict[str, Any]] = []
    for it in items:
        if it.get("is_sample"):
            continue
        cid = int(it["id"])
        lc = normalize_lifecycle(lc_map.get(cid), created_at=it.get("created_at"), today_iso=today_iso)
        entry = {**it, "lifecycle": lc}
        if lc["status"] == "archived":
            archived.append(entry)
        else:
            active.append(entry)

    archived.sort(key=lambda x: str(x["lifecycle"].get("folded_at") or x.get("updated_at") or ""), reverse=True)
    return {
        "ok": True,
        "today": today_iso,
        "active": active,
        "archived": archived,
        "expired_active_count": sum(1 for x in active if x["lifecycle"].get("expired_hint")),
    }


async def spawn_ephemeral(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    title: str,
    code_html: str,
    template_kind: str = "custom",
    situation: str = "",
    expires_on: str = "",
    matter_anchor: dict[str, Any] | None = None,
    nijika_words: str = "",
    kind: str = "mini_tool",
    slug: str = "",
    initial_kv: dict[str, Any] | None = None,
    forked_from: str = "",
    today_iso: str = "",
) -> dict[str, Any]:
    clean_title = (title or "").strip()[:80]
    if not clean_title:
        raise sanctuary.SanctuaryError("请先给这件临时器物起个短名字")
    clean_slug = (slug or "").strip() or _slugify(clean_title)
    created = await sanctuary.create_creation(
        conn,
        slug=clean_slug,
        kind=kind if kind in sanctuary.VALID_KINDS else "mini_tool",
        title=clean_title,
        code_html=code_html,
        nijika_words=(nijika_words or "").strip()[:200],
        pinned=False,
        placement="library",
    )
    lc = normalize_lifecycle(
        {
            "status": "active",
            "template_kind": template_kind,
            "situation": situation,
            "expires_on": expires_on,
            "matter_anchor": matter_anchor,
            "created_day": today_iso,
            "forked_from": forked_from,
        },
        created_at=created.get("created_at"),
        today_iso=today_iso,
    )
    await sanctuary.kv_set(conn, sealer, int(created["id"]), LIFECYCLE_KV_KEY, json.dumps(lc, ensure_ascii=False))
    if isinstance(initial_kv, dict):
        for k, v in list(initial_kv.items())[:12]:
            ks = str(k or "").strip()
            if not ks or ks == LIFECYCLE_KV_KEY:
                continue
            val_str = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
            await sanctuary.kv_set(conn, sealer, int(created["id"]), ks, val_str)
    return {"ok": True, "creation": created, "lifecycle": lc}


async def fold_ephemeral(
    conn: asyncpg.Connection,
    sealer: Sealer,
    id_or_slug: int | str,
    *,
    chapter_note: str = "",
    state_summary: str = "",
    folded_day: str = "",
    today_iso: str = "",
) -> dict[str, Any]:
    """折档（归档）一次性情境器物：撤出活跃台面、写入封存章节摘要，绝不删原件与 KV。"""
    curr = await sanctuary.require_creation(conn, id_or_slug)
    cid = int(curr["id"])
    prev_lc = await read_lifecycle(conn, sealer, cid) or {}
    f_day = _clean_date(folded_day) or today_iso or clock.today("Asia/Tokyo").isoformat()
    next_lc = normalize_lifecycle(
        {
            **prev_lc,
            "status": "archived",
            "folded_at": datetime.now(timezone.utc).isoformat(),
            "folded_day": f_day,
            "chapter_note": (chapter_note or prev_lc.get("chapter_note") or "").strip()[:300],
            "state_summary": (state_summary or prev_lc.get("state_summary") or "").strip()[:240],
        },
        created_at=curr.get("created_at"),
        today_iso=today_iso or f_day,
    )
    if curr.get("placement") == "desk":
        await sanctuary.update_creation(conn, cid, placement="library")
    await sanctuary.kv_set(conn, sealer, cid, LIFECYCLE_KV_KEY, json.dumps(next_lc, ensure_ascii=False))
    return {
        "ok": True,
        "slug": curr["slug"],
        "lifecycle": next_lc,
        "folded_into_day_page": f_day,
        "data_preserved": True,
    }


async def reopen_ephemeral(
    conn: asyncpg.Connection,
    sealer: Sealer,
    id_or_slug: int | str,
    *,
    title: str = "",
    situation: str = "",
    expires_on: str = "",
    matter_anchor: dict[str, Any] | None = None,
    code_html: str = "",
    initial_kv: dict[str, Any] | None = None,
    today_iso: str = "",
) -> dict[str, Any]:
    """基于已归档器物的骨架分叉出全新一章，旧章节与历史 KV 原封不动保留只读回看。"""
    src = await sanctuary.require_creation(conn, id_or_slug)
    src_lc = await read_lifecycle(conn, sealer, int(src["id"])) or {}
    new_title = (title or "").strip() or f"{src['title']} · 新一章"
    spawned = await spawn_ephemeral(
        conn,
        sealer,
        title=new_title[:80],
        code_html=(code_html or "").strip() or str(src.get("code_html") or ""),
        template_kind=str(src_lc.get("template_kind") or "custom"),
        situation=(situation or "").strip() or str(src_lc.get("situation") or ""),
        expires_on=expires_on,
        matter_anchor=matter_anchor if matter_anchor is not None else src_lc.get("matter_anchor"),
        nijika_words=str(src.get("nijika_words") or ""),
        kind=str(src.get("kind") or "mini_tool"),
        initial_kv=initial_kv,
        forked_from=str(src["slug"]),
        today_iso=today_iso,
    )
    return {**spawned, "preserved_archive_slug": str(src["slug"])}


async def folded_for_day(conn: asyncpg.Connection, sealer: Sealer, day: date) -> list[dict[str, Any]]:
    """供 day_page.collect() 读取某一天折档进入日页的情境器物印记（零明文、静默容错）。"""
    iso = day.isoformat()
    rows = await conn.fetch(
        """SELECT c.slug, c.kind, c.title, kv.v_sealed
             FROM sanctuary_kv kv
             JOIN sanctuary_creations c ON c.id = kv.creation_id
            WHERE kv.k = $1
            ORDER BY kv.updated_at DESC
            LIMIT 40""",
        LIFECYCLE_KV_KEY,
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        lc = parse_lifecycle(open_if_sealed(sealer, r["v_sealed"]))
        if not lc or lc.get("status") != "archived" or lc.get("folded_day") != iso:
            continue
        item: dict[str, Any] = {
            "slug": str(r["slug"] or ""),
            "kind": str(r["kind"] or ""),
            "title": str(r["title"] or ""),
            "lifecycle": "folded",
        }
        if lc.get("chapter_note"):
            item["chapter_note"] = str(lc["chapter_note"])[:200]
        if lc.get("state_summary"):
            item["state_summary"] = str(lc["state_summary"])[:180]
        out.append(item)
    return out


async def api_list_ephemeral(request: Request, who: Principal, st: Any) -> Response:
    del who
    try:
        raw_lim = int(request.query_params.get("limit") or 80)
    except ValueError:
        raw_lim = 80
    lim = max(1, min(raw_lim, 120))
    async with st.pool.acquire() as conn:
        data = await list_ephemeral(conn, st.sealer, today_iso=_today_iso(st), limit=lim)
    return sanctuary._json_resp(200, data)


async def api_spawn_ephemeral(request: Request, who: Principal, st: Any) -> Response:
    del who
    body = await http_core._body(request)
    async with st.pool.acquire() as conn:
        out = await spawn_ephemeral(
            conn,
            st.sealer,
            title=str(body.get("title") or ""),
            code_html=str(body.get("code_html") or ""),
            template_kind=str(body.get("template_kind") or "custom"),
            situation=str(body.get("situation") or ""),
            expires_on=str(body.get("expires_on") or ""),
            matter_anchor=body.get("matter_anchor"),
            nijika_words=str(body.get("nijika_words") or ""),
            kind=str(body.get("kind") or "mini_tool"),
            slug=str(body.get("slug") or ""),
            initial_kv=body.get("initial_kv"),
            forked_from=str(body.get("forked_from") or ""),
            today_iso=_today_iso(st),
        )
    return sanctuary._json_resp(201, out)


async def api_fold_ephemeral(request: Request, who: Principal, st: Any) -> Response:
    del who
    target = request.path_params["id_or_slug"]
    body = await http_core._body(request)
    async with st.pool.acquire() as conn:
        out = await fold_ephemeral(
            conn,
            st.sealer,
            target,
            chapter_note=str(body.get("chapter_note") or ""),
            state_summary=str(body.get("state_summary") or ""),
            folded_day=str(body.get("folded_day") or ""),
            today_iso=_today_iso(st),
        )
    return sanctuary._json_resp(200, out)


async def api_reopen_ephemeral(request: Request, who: Principal, st: Any) -> Response:
    del who
    target = request.path_params["id_or_slug"]
    body = await http_core._body(request)
    async with st.pool.acquire() as conn:
        out = await reopen_ephemeral(
            conn,
            st.sealer,
            target,
            title=str(body.get("title") or ""),
            situation=str(body.get("situation") or ""),
            expires_on=str(body.get("expires_on") or ""),
            matter_anchor=body.get("matter_anchor"),
            code_html=str(body.get("code_html") or ""),
            initial_kv=body.get("initial_kv"),
            today_iso=_today_iso(st),
        )
    return sanctuary._json_resp(201, out)


def routes() -> list[Route]:
    def with_state(fn: Any) -> Any:
        async def handler(request: Request, who: Principal) -> Response:
            return await fn(request, who, sanctuary._get_state())
        return handler

    specs = [
        (["GET"], "/api/sanctuary/ephemeral", "read", api_list_ephemeral),
        (["POST"], "/api/sanctuary/ephemeral/spawn", "write", api_spawn_ephemeral),
        (["POST"], "/api/sanctuary/ephemeral/{id_or_slug}/fold", "write", api_fold_ephemeral),
        (["POST"], "/api/sanctuary/ephemeral/{id_or_slug}/reopen", "write", api_reopen_ephemeral),
    ]
    return [Route(path, http_core.api(scope)(with_state(fn)), methods=methods) for methods, path, scope, fn in specs]
