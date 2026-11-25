"""助手自留地零信任热挂载沙盒（Sanctuary Creations & Sealed KV）。

设计边界（造物主的惊喜花园）：
1. 助手可随时为用户制作微应用、交互手记、品味板与小惊喜（sanctuary_creations），单文件自包含 HTML/CSS/JS。
2. 零信任浏览器沙盒：
   - 物理隔离：渲染时前端 iframe 严禁配置 `allow-same-origin`，确保浏览器底层为不透明 `null` 源；
   - 物理防越权：无法读取箱庭主站 Cookie、Passkey、WebAuthn、LocalStorage 或直调敏感 API；
   - 严格 CSP 门禁：default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'none'。
3. 受控持久化桥（Sealer 保护）：
   - 提供 `sanctuary_kv` 独立键值存储；
   - 严格限定在当前 `creation_id` 作用域内，通过 AES-256-GCM (Sealer) 加密落盘；
   - 单 creation 限额保护（最多 100 个键，单值不超过 64KB）。
4. 供 `nijika_mcp.py` 调用的纯函数接口 `handle_mcp_sanctuary_op`。
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

import asyncpg
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from .auth import Principal
from .creation_style import CREATION_STYLE_GUIDE
from .desk_kit import (
    DeskKitError,
    enforce_desk_placement,
    is_kit_creation,
    kit_placeholder_html,
    normalize_widget_type,
    validate_widget_spec,
)
from .seal import Sealer, SealError

log = logging.getLogger("hakoniwa.sanctuary")

VALID_KINDS = frozenset({"mini_tool", "interactive_note", "taste_board", "surprise"})
# 迁移 059 放进去的两件种子（电影刮刮卡、汇率速算器）是搭自留地时的样品，不是助手做的。
# 2026-11-12 审查：界面把它们写成「助手的手作」，用户要的是她自己做的东西。不删数据，只照实标出来。
SAMPLE_SLUGS = frozenset({"movie-scratch", "currency-calc"})
MAX_KV_PER_CREATION = 100
MAX_KEY_LEN = 64
MAX_VAL_BYTES = 65536
KEY_PAT = re.compile(r"^[a-zA-Z0-9_.-]+$")
LIST_COLS = (
    "id, slug, kind, title, nijika_words, version, pinned, placement, "
    "widget_type, widget_spec, seen_at, user_heart, created_at, updated_at"
)

SANCTUARY_CSP = (
    "default-src 'none'; "
    "style-src 'unsafe-inline'; "
    "script-src 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "connect-src 'none'; "
    "frame-ancestors 'self';"
)


class SanctuaryError(ValueError):
    """自留地参数非法或校验失败（400）。"""


def _validate_placement(value: str) -> str:
    if value not in {"library", "desk"}:
        raise SanctuaryError("placement 只支持 library 或 desk")
    return value


def _row_out(row: Any) -> dict[str, Any]:
    data = dict(row)
    spec = data.get("widget_spec")
    if isinstance(spec, str):
        try:
            data["widget_spec"] = json.loads(spec)
        except json.JSONDecodeError:
            data["widget_spec"] = None
    data["is_sample"] = data.get("slug") in SAMPLE_SLUGS
    data["is_kit"] = is_kit_creation(data)
    return data


def _resolve_widget_fields(
    *,
    widget_type: str | None,
    widget_spec: Any,
    code_html: str,
    require_kit: bool,
) -> tuple[str | None, dict[str, Any] | None, str]:
    try:
        wtype = normalize_widget_type(widget_type)
    except DeskKitError as exc:
        raise SanctuaryError(str(exc)) from exc
    if require_kit and not wtype:
        raise SanctuaryError(
            "主页只接受组件库类型（checklist / countdown）。请传 widget_type 与 widget_spec。"
        )
    if wtype:
        try:
            cleaned = validate_widget_spec(wtype, widget_spec)
        except DeskKitError as exc:
            raise SanctuaryError(str(exc)) from exc
        html = (code_html or "").strip() or kit_placeholder_html(wtype)
        return wtype, cleaned, html
    html = (code_html or "").strip()
    if not html:
        raise SanctuaryError("code_html 不能为空（非组件库造物）")
    return None, None, html


class SanctuaryNotFoundError(LookupError):
    """找不到指定自留地造物（404）。"""


class SanctuaryQuotaError(RuntimeError):
    """自留地单造物键值容量已达上限（409）。"""


_bound_state: Any = None


def bind(app_state: Any) -> None:
    global _bound_state
    _bound_state = app_state


def _get_state() -> Any:
    if _bound_state is not None:
        return _bound_state
    from . import http_core
    return http_core.state


def _json_resp(status_code: int, data: Any) -> Response:
    body = json.dumps(data, ensure_ascii=False, default=str)
    return Response(body, status_code=status_code, media_type="application/json", headers={"Cache-Control": "no-store"})


def build_sandbox_headers() -> dict[str, str]:
    """生成自留地沙盒必须的严格响应头。"""
    return {
        "Content-Security-Policy": SANCTUARY_CSP,
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "SAMEORIGIN",
        "Cache-Control": "no-cache, no-store, must-revalidate",
    }


def _validate_key(key: str) -> str:
    k = (key or "").strip()
    if not k:
        raise SanctuaryError("键名不能为空")
    if len(k) > MAX_KEY_LEN:
        raise SanctuaryError(f"键名长度不能超过 {MAX_KEY_LEN} 个字符")
    if not KEY_PAT.match(k):
        raise SanctuaryError("键名仅允许英文字母、数字、下划线、短横线与点")
    return k


def _validate_kind(kind: str) -> str:
    k = (kind or "").strip().lower()
    if k not in VALID_KINDS:
        raise SanctuaryError(f"未知造物类型 '{kind}'，合法值为: {', '.join(sorted(VALID_KINDS))}")
    return k


# ==============================================================================
# 自留地造物 CRUD 纯函数
# ==============================================================================


async def list_creations(
    conn: asyncpg.Connection,
    *,
    kind: str | None = None,
    limit: int = 50,
    include_probe: bool = False,
) -> list[dict[str, Any]]:
    """查询自留地造物列表（不含大段 code_html，轻量摘要）。
    默认不列 agent 验收作品（标题带【验收】或验收话术），避免混进「她做过的」。"""
    from . import daytalk
    lim = max(1, min(limit, 200))
    fetch = lim if include_probe else min(200, lim * 3)
    if kind:
        k = _validate_kind(kind)
        rows = await conn.fetch(
            f"""
            SELECT {LIST_COLS}
            FROM sanctuary_creations
            WHERE kind = $1
            ORDER BY pinned DESC, updated_at DESC
            LIMIT $2
            """,
            k,
            fetch,
        )
    else:
        rows = await conn.fetch(
            f"""
            SELECT {LIST_COLS}
            FROM sanctuary_creations
            ORDER BY pinned DESC, updated_at DESC
            LIMIT $1
            """,
            fetch,
        )
    out = []
    for r in rows:
        item = _row_out(r)
        if not include_probe and daytalk.is_probe_label(str(item.get("title") or "")):
            continue
        out.append(item)
        if len(out) >= lim:
            break
    return out


async def get_creation(
    conn: asyncpg.Connection,
    id_or_slug: int | str,
) -> dict[str, Any] | None:
    """按 ID 或 slug 查询单个自留地造物完整详情（含 code_html）。"""
    if isinstance(id_or_slug, int) or (isinstance(id_or_slug, str) and id_or_slug.isdigit()):
        row = await conn.fetchrow(
            "SELECT * FROM sanctuary_creations WHERE id = $1",
            int(id_or_slug),
        )
    else:
        row = await conn.fetchrow(
            "SELECT * FROM sanctuary_creations WHERE slug = $1",
            str(id_or_slug).strip(),
        )
    return _row_out(row) if row else None


async def require_creation(
    conn: asyncpg.Connection,
    id_or_slug: int | str,
) -> dict[str, Any]:
    """查询造物，找不到则抛出 SanctuaryNotFoundError。"""
    c = await get_creation(conn, id_or_slug)
    if not c:
        raise SanctuaryNotFoundError(f"找不到自留地造物 '{id_or_slug}'")
    return c


KEEP_VERSIONS = 10   # 每件作品留最近几版（计划阶段 6.3）
_CONTENT_FIELDS = ("kind", "title", "nijika_words", "code_html", "placement", "widget_type", "widget_spec")


def _norm_spec(v: Any) -> Any:
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


async def _keep_version(conn: asyncpg.Connection, row: Any) -> None:
    """内容要被盖掉之前，把这一版存一份；同一版存过就不再存。只留最近 KEEP_VERSIONS 版。"""
    spec = _norm_spec(row["widget_spec"])
    await conn.execute(
        """INSERT INTO sanctuary_versions(creation_id, version, kind, title, nijika_words, code_html, placement, widget_type, widget_spec)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::jsonb) ON CONFLICT (creation_id, version) DO NOTHING""",
        row["id"], row["version"], row["kind"], row["title"], row["nijika_words"], row["code_html"] or "",
        row["placement"], row["widget_type"], json.dumps(spec, ensure_ascii=False) if spec is not None else None)
    await conn.execute(
        """DELETE FROM sanctuary_versions WHERE creation_id = $1 AND id NOT IN (
             SELECT id FROM sanctuary_versions WHERE creation_id = $1 ORDER BY version DESC LIMIT $2)""", row["id"], KEEP_VERSIONS)


def _changed(row: Any, new: dict[str, Any]) -> bool:
    return any((_norm_spec(row[k]) if k == "widget_spec" else row[k]) != new[k] for k in _CONTENT_FIELDS if k in new)


async def list_versions(conn: asyncpg.Connection, id_or_slug: int | str) -> list[dict[str, Any]]:
    curr = await require_creation(conn, id_or_slug)
    rows = await conn.fetch("SELECT version, title, saved_at FROM sanctuary_versions WHERE creation_id=$1 ORDER BY version DESC", curr["id"])
    return [{"version": r["version"], "title": r["title"], "saved_at": r["saved_at"].isoformat()} for r in rows]


async def revert_creation(conn: asyncpg.Connection, id_or_slug: int | str) -> dict[str, Any]:
    """退回上一版：把存着的、比现在早的最近一版放回去，记成新的一版（现在这版先存起来，退回本身也能再退）。"""
    async with conn.transaction():
        curr = await require_creation(conn, id_or_slug)
        row = await conn.fetchrow("SELECT * FROM sanctuary_creations WHERE id=$1 FOR UPDATE", curr["id"])
        prev = await conn.fetchrow(
            "SELECT * FROM sanctuary_versions WHERE creation_id=$1 AND version < $2 ORDER BY version DESC LIMIT 1", row["id"], row["version"])
        if prev is None:
            raise SanctuaryError("没有更早的版本可以退回")
        if prev["placement"] == "desk" and row["placement"] != "desk":
            try:
                await enforce_desk_placement(conn, placement="desk", widget_type=prev["widget_type"], exclude_id=row["id"])
            except DeskKitError as exc:
                raise SanctuaryError(str(exc)) from exc
        await _keep_version(conn, row)
        spec = _norm_spec(prev["widget_spec"])
        out = await conn.fetchrow(
            """UPDATE sanctuary_creations SET kind=$2, title=$3, nijika_words=$4, code_html=$5, placement=$6, widget_type=$7,
                      widget_spec=$8::jsonb, version=version + 1, updated_at=now() WHERE id=$1 RETURNING *""",
            row["id"], prev["kind"], prev["title"], prev["nijika_words"], prev["code_html"], prev["placement"], prev["widget_type"],
            json.dumps(spec, ensure_ascii=False) if spec is not None else None)
    result = _row_out(out) | {"reverted_to": prev["version"]}
    _notify_sanctuary_changed(result.get("slug") or curr.get("slug") or "", action="revert")
    return result


def _notify_sanctuary_changed(slug: str = "", *, action: str = "") -> None:
    """MCP 与 HTTP 共用：造物改动后让开着的 #/space 立刻刷新列表/台面礼物条。"""
    from .streams import publish_space_event

    payload: dict[str, Any] = {"collection": "sanctuary"}
    if slug:
        payload["slug"] = str(slug)[:120]
    if action:
        payload["action"] = str(action)[:40]
    publish_space_event("resource_changed", payload)


async def create_creation(
    conn: asyncpg.Connection,
    *,
    slug: str,
    kind: str,
    title: str,
    code_html: str = "",
    nijika_words: str = "",
    pinned: bool = False,
    placement: str = "library",
    widget_type: str | None = None,
    widget_spec: Any = None,
) -> dict[str, Any]:
    """创建新的自留地造物（主页 desk 必须走组件库）。"""
    placement = _validate_placement(placement)
    s = (slug or "").strip().lower()
    if not s or not KEY_PAT.match(s):
        raise SanctuaryError("slug 仅允许英文字母、数字、下划线、短横线与点")
    k = _validate_kind(kind)
    t = (title or "").strip()
    if not t:
        raise SanctuaryError("标题不能为空")
    wtype, wspec, html = _resolve_widget_fields(
        widget_type=widget_type,
        widget_spec=widget_spec,
        code_html=code_html,
        require_kit=(placement == "desk"),
    )
    # upsert：同 slug 已在主页时允许覆盖自己，不算第二块
    existing = await conn.fetchrow("SELECT * FROM sanctuary_creations WHERE slug = $1", s)
    if existing is not None and _changed(existing, {"kind": k, "title": t, "nijika_words": nijika_words.strip(), "code_html": html,
                                                     "placement": placement, "widget_type": wtype, "widget_spec": wspec}):
        await _keep_version(conn, existing)   # 计划阶段 6.3
    exclude_id = int(existing["id"]) if existing else None
    try:
        await enforce_desk_placement(
            conn, placement=placement, widget_type=wtype, exclude_id=exclude_id
        )
    except DeskKitError as exc:
        raise SanctuaryError(str(exc)) from exc

    row = await conn.fetchrow(
        """
        INSERT INTO sanctuary_creations (
            slug, kind, title, nijika_words, code_html, version, pinned, placement,
            widget_type, widget_spec, created_at, updated_at
        ) VALUES ($1, $2, $3, $4, $5, 1, $6, $7, $8, $9::jsonb, now(), now())
        ON CONFLICT (slug) DO UPDATE SET
            kind = EXCLUDED.kind,
            title = EXCLUDED.title,
            nijika_words = EXCLUDED.nijika_words,
            code_html = EXCLUDED.code_html,
            version = sanctuary_creations.version + 1,
            pinned = EXCLUDED.pinned,
            placement = EXCLUDED.placement,
            widget_type = EXCLUDED.widget_type,
            widget_spec = EXCLUDED.widget_spec,
            updated_at = now()
        RETURNING *
        """,
        s,
        k,
        t,
        nijika_words.strip(),
        html,
        bool(pinned),
        placement,
        wtype,
        json.dumps(wspec, ensure_ascii=False) if wspec is not None else None,
    )
    out = _row_out(row)
    _notify_sanctuary_changed(out.get("slug") or s, action="create")
    return out


async def update_creation(
    conn: asyncpg.Connection,
    id_or_slug: int | str,
    *,
    title: str | None = None,
    code_html: str | None = None,
    nijika_words: str | None = None,
    kind: str | None = None,
    pinned: bool | None = None,
    placement: str | None = None,
    widget_type: Any = ...,
    widget_spec: Any = ...,
) -> dict[str, Any]:
    """更新自留地造物内容或状态。"""
    curr = await require_creation(conn, id_or_slug)
    cid = curr["id"]

    new_title = curr["title"] if title is None else title.strip()
    new_words = curr["nijika_words"] if nijika_words is None else nijika_words.strip()
    new_kind = curr["kind"] if kind is None else _validate_kind(kind)
    new_pinned = curr["pinned"] if pinned is None else bool(pinned)
    new_placement = curr["placement"] if placement is None else _validate_placement(placement)

    if widget_type is ...:
        next_wtype = curr.get("widget_type")
    else:
        next_wtype = widget_type
    if widget_spec is ...:
        next_wspec = curr.get("widget_spec")
    else:
        next_wspec = widget_spec
    html_in = curr["code_html"] if code_html is None else code_html
    wtype, wspec, new_html = _resolve_widget_fields(
        widget_type=next_wtype,
        widget_spec=next_wspec,
        code_html=html_in or "",
        require_kit=(new_placement == "desk"),
    )

    if not new_title:
        raise SanctuaryError("标题不能为空")
    raw_curr = await conn.fetchrow("SELECT * FROM sanctuary_creations WHERE id = $1", cid)
    if raw_curr is not None and _changed(raw_curr, {"kind": new_kind, "title": new_title, "nijika_words": new_words, "code_html": new_html,
                                                    "placement": new_placement, "widget_type": wtype, "widget_spec": wspec}):
        await _keep_version(conn, raw_curr)   # 计划阶段 6.3：内容要被盖掉之前存一份
    try:
        await enforce_desk_placement(
            conn, placement=new_placement, widget_type=wtype, exclude_id=cid
        )
    except DeskKitError as exc:
        raise SanctuaryError(str(exc)) from exc

    row = await conn.fetchrow(
        """
        UPDATE sanctuary_creations
        SET title = $1,
            code_html = $2,
            nijika_words = $3,
            kind = $4,
            pinned = $5,
            placement = $7,
            widget_type = $8,
            widget_spec = $9::jsonb,
            version = version + 1,
            updated_at = now()
        WHERE id = $6
        RETURNING *
        """,
        new_title,
        new_html,
        new_words,
        new_kind,
        new_pinned,
        cid,
        new_placement,
        wtype,
        json.dumps(wspec, ensure_ascii=False) if wspec is not None else None,
    )
    out = _row_out(row)
    _notify_sanctuary_changed(out.get("slug") or curr.get("slug") or "", action="update")
    return out


async def mark_seen(
    conn: asyncpg.Connection,
    id_or_slug: int | str,
) -> dict[str, Any]:
    """标记用户已查阅该造物。"""
    curr = await require_creation(conn, id_or_slug)
    row = await conn.fetchrow(
        """
        UPDATE sanctuary_creations
        SET seen_at = now()
        WHERE id = $1
        RETURNING *
        """,
        curr["id"],
    )
    return dict(row)


async def set_heart(
    conn: asyncpg.Connection,
    id_or_slug: int | str,
    heart: int,
) -> dict[str, Any]:
    """设置用户的喜欢或评分。"""
    curr = await require_creation(conn, id_or_slug)
    h = max(0, min(int(heart), 999))
    row = await conn.fetchrow(
        """
        UPDATE sanctuary_creations
        SET user_heart = $1
        WHERE id = $2
        RETURNING *
        """,
        h,
        curr["id"],
    )
    return dict(row)


async def delete_creation(
    conn: asyncpg.Connection,
    id_or_slug: int | str,
) -> bool:
    """删除自留地造物（级联清理关联的 sanctuary_kv）。"""
    curr = await get_creation(conn, id_or_slug)
    if not curr:
        return False
    await conn.execute("DELETE FROM sanctuary_creations WHERE id = $1", curr["id"])
    _notify_sanctuary_changed(curr.get("slug") or "", action="delete")
    return True


# ==============================================================================
# 自留地独立加密键值存储（Sealer 保护 + 作用域防越权）
# ==============================================================================


async def kv_get(
    conn: asyncpg.Connection,
    sealer: Sealer,
    creation_id: int,
    key: str,
) -> str | None:
    """读取指定造物作用域内的持久化键值（自动解密）。"""
    k = _validate_key(key)
    row = await conn.fetchrow(
        "SELECT v_sealed FROM sanctuary_kv WHERE creation_id = $1 AND k = $2",
        creation_id,
        k,
    )
    if not row or not row["v_sealed"]:
        return None
    try:
        return sealer.open(row["v_sealed"])
    except SealError as exc:
        log.warning("sanctuary kv_get 解密失败 (cid=%s, k=%s): %s", creation_id, k, exc)
        return None


async def kv_set(
    conn: asyncpg.Connection,
    sealer: Sealer,
    creation_id: int,
    key: str,
    value: str,
) -> None:
    """写入指定造物作用域内的持久化键值（原子事务行锁校验限额 + AES-256-GCM 加密）。"""
    k = _validate_key(key)
    v_raw = str(value or "")
    if len(v_raw.encode("utf-8")) > MAX_VAL_BYTES:
        raise SanctuaryError(f"值容量超出单键上限 ({MAX_VAL_BYTES} 字节)")

    sealed = sealer.seal(v_raw)

    async with conn.transaction():
        # 验证造物存在并加行级排他锁，防止并发写突破单造物键值容量配额
        exists = await conn.fetchval(
            "SELECT 1 FROM sanctuary_creations WHERE id = $1 FOR UPDATE",
            creation_id,
        )
        if not exists:
            raise SanctuaryNotFoundError(f"找不到 ID 为 {creation_id} 的自留地造物")

        # 限额门禁：单 creation 最多 MAX_KV_PER_CREATION 个键
        curr_exists = await conn.fetchval(
            "SELECT 1 FROM sanctuary_kv WHERE creation_id = $1 AND k = $2",
            creation_id,
            k,
        )
        if not curr_exists:
            total = await conn.fetchval(
                "SELECT count(*) FROM sanctuary_kv WHERE creation_id = $1",
                creation_id,
            )
            if total >= MAX_KV_PER_CREATION:
                raise SanctuaryQuotaError(f"该造物的键值存储已达最大数量限制 ({MAX_KV_PER_CREATION})")

        await conn.execute(
            """
            INSERT INTO sanctuary_kv (creation_id, k, v_sealed, updated_at)
            VALUES ($1, $2, $3, now())
            ON CONFLICT (creation_id, k) DO UPDATE SET
                v_sealed = EXCLUDED.v_sealed,
                updated_at = now()
            """,
            creation_id,
            k,
            sealed,
        )


async def kv_list(
    conn: asyncpg.Connection,
    sealer: Sealer,
    creation_id: int,
) -> dict[str, str]:
    """列出指定造物作用域内的全部解密键值对。"""
    rows = await conn.fetch(
        "SELECT k, v_sealed FROM sanctuary_kv WHERE creation_id = $1 ORDER BY k",
        creation_id,
    )
    out: dict[str, str] = {}
    for r in rows:
        try:
            out[r["k"]] = sealer.open(r["v_sealed"])
        except SealError:
            out[r["k"]] = ""
    return out


async def kv_delete(
    conn: asyncpg.Connection,
    creation_id: int,
    key: str,
) -> bool:
    """删除指定造物作用域内的键。"""
    k = _validate_key(key)
    res = await conn.execute(
        "DELETE FROM sanctuary_kv WHERE creation_id = $1 AND k = $2",
        creation_id,
        k,
    )
    return res != "DELETE 0"


# ==============================================================================
# 供 nijika_mcp.py 统一调用的纯函数派发接口
# ==============================================================================


async def handle_mcp_sanctuary_op(
    conn: asyncpg.Connection,
    sealer: Sealer,
    op: str,
    **kwargs: Any,
) -> dict[str, Any]:
    """统一处理助手主脑受控 MCP 工具 `hakoniwa_nijika_sanctuary`。"""
    action = (op or "list").strip().lower()

    if action == "design":
        return {"ok": True, "design_guide": CREATION_STYLE_GUIDE}

    if action == "list":
        kind = kwargs.get("kind")
        limit = int(kwargs.get("limit") or 20)
        items = await list_creations(conn, kind=kind, limit=limit)
        return {"ok": True, "count": len(items), "creations": items}

    elif action == "get":
        target = kwargs.get("slug") or kwargs.get("creation_id") or kwargs.get("id")
        if not target:
            raise SanctuaryError("请传 slug 或 creation_id")
        c = await require_creation(conn, target)
        return {"ok": True, "creation": c}

    elif action == "create":
        slug = kwargs.get("slug") or ""
        kind = kwargs.get("kind") or "mini_tool"
        title = kwargs.get("title") or ""
        code_html = kwargs.get("code_html") or ""
        nijika_words = kwargs.get("nijika_words") or ""
        pinned = bool(kwargs.get("pinned", False))
        created = await create_creation(
            conn,
            slug=slug,
            kind=kind,
            title=title,
            code_html=code_html,
            nijika_words=nijika_words,
            pinned=pinned,
            placement=kwargs.get("placement") or "library",
            widget_type=kwargs.get("widget_type"),
            widget_spec=kwargs.get("widget_spec"),
        )
        return {"ok": True, "created": created}

    elif action == "update":
        target = kwargs.get("slug") or kwargs.get("creation_id") or kwargs.get("id")
        if not target:
            raise SanctuaryError("请传 slug 或 creation_id")
        upd_kwargs: dict[str, Any] = {
            "title": kwargs.get("title"),
            "code_html": kwargs.get("code_html"),
            "nijika_words": kwargs.get("nijika_words"),
            "kind": kwargs.get("kind"),
            "pinned": kwargs.get("pinned"),
            "placement": kwargs.get("placement"),
        }
        if "widget_type" in kwargs:
            upd_kwargs["widget_type"] = kwargs.get("widget_type")
        if "widget_spec" in kwargs:
            upd_kwargs["widget_spec"] = kwargs.get("widget_spec")
        updated = await update_creation(conn, target, **upd_kwargs)
        return {"ok": True, "updated": updated}

    elif action == "revert":   # 计划阶段 6.3：他说「退回上一版」
        target = kwargs.get("slug") or kwargs.get("creation_id") or kwargs.get("id")
        if not target:
            raise SanctuaryError("请传 slug 或 creation_id")
        reverted = await revert_creation(conn, target)
        return {"ok": True, "reverted": reverted}

    elif action == "versions":
        target = kwargs.get("slug") or kwargs.get("creation_id") or kwargs.get("id")
        if not target:
            raise SanctuaryError("请传 slug 或 creation_id")
        return {"ok": True, "versions": await list_versions(conn, target)}

    elif action == "delete":
        target = kwargs.get("slug") or kwargs.get("creation_id") or kwargs.get("id")
        if not target:
            raise SanctuaryError("请传 slug 或 creation_id")
        ok = await delete_creation(conn, target)
        return {"ok": ok, "deleted": target}

    elif action == "kv_get":
        target = kwargs.get("slug") or kwargs.get("creation_id") or kwargs.get("id")
        key = kwargs.get("key") or ""
        if not target or not key:
            raise SanctuaryError("请传 slug/creation_id 以及 key")
        c = await require_creation(conn, target)
        val = await kv_get(conn, sealer, c["id"], key)
        return {"ok": True, "key": key, "value": val}

    elif action == "kv_set":
        target = kwargs.get("slug") or kwargs.get("creation_id") or kwargs.get("id")
        key = kwargs.get("key") or ""
        val = kwargs.get("value")
        if not target or not key or val is None:
            raise SanctuaryError("请传 slug/creation_id、key 以及 value")
        c = await require_creation(conn, target)
        await kv_set(conn, sealer, c["id"], key, str(val))
        return {"ok": True, "key": key}

    elif action == "kv_list":
        target = kwargs.get("slug") or kwargs.get("creation_id") or kwargs.get("id")
        if not target:
            raise SanctuaryError("请传 slug 或 creation_id")
        c = await require_creation(conn, target)
        kvs = await kv_list(conn, sealer, c["id"])
        return {"ok": True, "data": kvs}

    elif action == "kv_delete":
        target = kwargs.get("slug") or kwargs.get("creation_id") or kwargs.get("id")
        key = kwargs.get("key") or ""
        if not target or not key:
            raise SanctuaryError("请传 slug/creation_id 以及 key")
        c = await require_creation(conn, target)
        ok = await kv_delete(conn, c["id"], key)
        return {"ok": ok, "deleted": key}

    else:
        raise SanctuaryError(
            f"未知的 sanctuary 操作 '{action}'，合法操作为: design, list, get, create, update, revert, versions, delete, kv_get, kv_set, kv_list, kv_delete"
        )


# ==============================================================================
# Starlette HTTP 路由与安全门禁
# ==============================================================================


async def _read_json(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except ValueError as exc:
        raise SanctuaryError("请求体不是合法的 JSON") from exc
    if not isinstance(body, dict):
        raise SanctuaryError("请求体必须是 JSON 对象")
    return body


# 路由登记：(方法, 路径, 作用域, 处理函数)。认证、作用域、跨站检查、异常翻译和审计都交给 server.api（规范 7），
# 这里只登记，routes() 在 server.build_app 里调。
_ROUTES: list[tuple[list[str], str, str, Callable[[Request, Principal, Any], Awaitable[Response]]]] = []


def _route(method: str, path: str, scope: str) -> Callable[[Any], Any]:
    def deco(fn: Any) -> Any:
        _ROUTES.append(([method], path, scope, fn))
        return fn
    return deco


def routes() -> list[Route]:
    """自留地的 HTTP 路由，挂到 http_core.api 上；模块自己的异常在这里注册映射。"""
    from . import http_core
    http_core.register_error(SanctuaryNotFoundError, 404, "not_found")
    http_core.register_error(SanctuaryQuotaError, 409, "quota_exceeded")

    def with_state(fn: Any) -> Any:
        async def handler(request: Request, who: Principal) -> Response:
            return await fn(request, who, _get_state())
        return handler

    return [Route(path, http_core.api(scope)(with_state(fn)), methods=methods) for methods, path, scope, fn in _ROUTES]




@_route("GET", "/api/sanctuary/creations", "read")
async def api_list_creations(request: Request, who: Principal, st: Any) -> Response:
    q = request.query_params
    kind = q.get("kind")
    limit = int(q.get("limit") or 50)
    async with st.pool.acquire() as conn:
        items = await list_creations(conn, kind=kind, limit=limit)
    return _json_resp(200, items)


@_route("POST", "/api/sanctuary/creations", "write")
async def api_create_creation(request: Request, who: Principal, st: Any) -> Response:
    body = await _read_json(request)
    slug = str(body.get("slug") or "")
    kind = str(body.get("kind") or "mini_tool")
    title = str(body.get("title") or "")
    code_html = str(body.get("code_html") or "")
    nijika_words = str(body.get("nijika_words") or "")
    pinned = bool(body.get("pinned", False))

    async with st.pool.acquire() as conn:
        created = await create_creation(
            conn,
            slug=slug,
            kind=kind,
            title=title,
            code_html=code_html,
            nijika_words=nijika_words,
            pinned=pinned,
            placement=body.get("placement") or "library",
            widget_type=body.get("widget_type"),
            widget_spec=body.get("widget_spec"),
        )
    return _json_resp(201, created)


@_route("GET", "/api/sanctuary/creations/{id_or_slug}", "read")
async def api_get_creation(request: Request, who: Principal, st: Any) -> Response:
    target = request.path_params["id_or_slug"]
    async with st.pool.acquire() as conn:
        c = await require_creation(conn, target)
    return _json_resp(200, c)


@_route("PATCH", "/api/sanctuary/creations/{id_or_slug}", "write")
async def api_update_creation(request: Request, who: Principal, st: Any) -> Response:
    target = request.path_params["id_or_slug"]
    body = await _read_json(request)
    upd_kwargs: dict[str, Any] = {
        "title": body.get("title"),
        "code_html": body.get("code_html"),
        "nijika_words": body.get("nijika_words"),
        "kind": body.get("kind"),
        "pinned": body.get("pinned"),
        "placement": body.get("placement"),
    }
    if "widget_type" in body:
        upd_kwargs["widget_type"] = body.get("widget_type")
    if "widget_spec" in body:
        upd_kwargs["widget_spec"] = body.get("widget_spec")
    async with st.pool.acquire() as conn:
        updated = await update_creation(conn, target, **upd_kwargs)
    return _json_resp(200, updated)


@_route("GET", "/api/sanctuary/creations/{id_or_slug}/versions", "read")
async def api_versions(request: Request, who: Principal, st: Any) -> Response:
    async with st.pool.acquire() as conn:
        return _json_resp(200, {"versions": await list_versions(conn, request.path_params["id_or_slug"])})


@_route("POST", "/api/sanctuary/creations/{id_or_slug}/revert", "write")
async def api_revert(request: Request, who: Principal, st: Any) -> Response:
    async with st.pool.acquire() as conn:
        out = await revert_creation(conn, request.path_params["id_or_slug"])
    return _json_resp(200, out)


@_route("POST", "/api/sanctuary/creations/{id_or_slug}/seen", "write")
async def api_mark_seen(request: Request, who: Principal, st: Any) -> Response:
    target = request.path_params["id_or_slug"]
    async with st.pool.acquire() as conn:
        c = await mark_seen(conn, target)
    return _json_resp(200, c)


@_route("POST", "/api/sanctuary/creations/{id_or_slug}/heart", "write")
async def api_set_heart(request: Request, who: Principal, st: Any) -> Response:
    target = request.path_params["id_or_slug"]
    body = await _read_json(request)
    heart = int(body.get("heart", 1))
    async with st.pool.acquire() as conn:
        c = await set_heart(conn, target, heart)
    return _json_resp(200, c)


@_route("DELETE", "/api/sanctuary/creations/{id_or_slug}", "write")
async def api_delete_creation(request: Request, who: Principal, st: Any) -> Response:
    target = request.path_params["id_or_slug"]
    async with st.pool.acquire() as conn:
        ok = await delete_creation(conn, target)
    if not ok:
        return _json_resp(404, {"error": "not_found"})
    return _json_resp(200, {"ok": True, "deleted": target})


@_route("GET", "/api/sanctuary/creations/{id_or_slug}/render", "read")
async def api_render_creation(request: Request, who: Principal, st: Any) -> Response:
    """渲染带物理隔离 CSP 响应头的独立造物页面，确保 iframe 即使被嵌入也处于零信任沙盒保护之下。"""
    target = request.path_params["id_or_slug"]
    async with st.pool.acquire() as conn:
        c = await require_creation(conn, target)
    headers = build_sandbox_headers()
    return HTMLResponse(content=c["code_html"], status_code=200, headers=headers)


@_route("GET", "/api/sanctuary/creations/{id_or_slug}/kv/{key}", "read")
async def api_kv_get(request: Request, who: Principal, st: Any) -> Response:
    target = request.path_params["id_or_slug"]
    key = request.path_params["key"]
    async with st.pool.acquire() as conn:
        c = await require_creation(conn, target)
        val = await kv_get(conn, st.sealer, c["id"], key)
    if val is None:
        return _json_resp(404, {"error": "not_found", "key": key})
    return _json_resp(200, {"key": key, "value": val})


@_route("PUT", "/api/sanctuary/creations/{id_or_slug}/kv/{key}", "write")
async def api_kv_set(request: Request, who: Principal, st: Any) -> Response:
    target = request.path_params["id_or_slug"]
    key = request.path_params["key"]
    body = await _read_json(request)
    val = str(body.get("value", ""))
    async with st.pool.acquire() as conn:
        c = await require_creation(conn, target)
        await kv_set(conn, st.sealer, c["id"], key, val)
    return _json_resp(200, {"ok": True, "key": key})


@_route("GET", "/api/sanctuary/creations/{id_or_slug}/kv", "read")
async def api_kv_list(request: Request, who: Principal, st: Any) -> Response:
    target = request.path_params["id_or_slug"]
    async with st.pool.acquire() as conn:
        c = await require_creation(conn, target)
        kvs = await kv_list(conn, st.sealer, c["id"])
    return _json_resp(200, {"data": kvs})


@_route("DELETE", "/api/sanctuary/creations/{id_or_slug}/kv/{key}", "write")
async def api_kv_delete(request: Request, who: Principal, st: Any) -> Response:
    target = request.path_params["id_or_slug"]
    key = request.path_params["key"]
    async with st.pool.acquire() as conn:
        c = await require_creation(conn, target)
        ok = await kv_delete(conn, c["id"], key)
    return _json_resp(200, {"ok": ok, "key": key})
