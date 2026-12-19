"""虹夏自留地零信任热挂载沙盒（Sanctuary Creations & Sealed KV）。

设计边界（造物主的惊喜花园）：
1. 虹夏可随时为用户制作微应用、交互手记、品味板与小惊喜（sanctuary_creations），单文件自包含 HTML/CSS/JS。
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
import html as html_escape
from pathlib import Path
import logging
import re
import secrets
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

import asyncpg
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from . import http_core
from .auth import Principal
from .creation_style import CREATION_STYLE_GUIDE
from .desk_kit import (
    DeskKitError,
    WIDGET_TYPES,
    enforce_desk_placement,
    is_kit_creation,
    kit_placeholder_html,
    merge_widget_spec,
    normalize_widget_type,
    validate_widget_spec,
)
from .seal import Sealer, SealError

log = logging.getLogger("hakoniwa.sanctuary")

VALID_KINDS = frozenset({"mini_tool", "interactive_note", "taste_board", "surprise"})
# 迁移 059 放进去的两件种子（电影刮刮卡、汇率速算器）是搭自留地时的样品，不是虹夏做的。
# 2026-11-12 审查：界面把它们写成「虹夏的手作」，用户要的是她自己做的东西。不删数据，只照实标出来。
SAMPLE_SLUGS = frozenset({"movie-scratch", "currency-calc"})
MAX_KV_PER_CREATION = 100
MAX_KEY_LEN = 64
MAX_VAL_BYTES = 65536
CONTROL_SCRIPT = (Path(__file__).parent / "static/space/sandbox-controls.js").read_text(encoding="utf-8")
KEY_PAT = re.compile(r"^[a-zA-Z0-9_.-]+$")
LIST_COLS = (
    "id, slug, kind, title, nijika_words, version, pinned, placement, "
    "widget_type, widget_spec, seen_at, user_heart, shelf_area, created_at, updated_at"
)

SANCTUARY_CSP = (
    "default-src 'none'; "
    "sandbox allow-scripts; "
    "style-src 'unsafe-inline'; "
    "script-src 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "connect-src 'none'; "
    "form-action 'none'; "
    "base-uri 'none'; "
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
        allowed = " / ".join(sorted(WIDGET_TYPES))
        raise SanctuaryError(
            f"主页只接受组件库类型（{allowed}）。请传 widget_type 与 widget_spec。"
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


class SanctuaryVersionConflict(SanctuaryError):
    """提交的基准版本已经过期。"""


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
    saved_only: bool = False,
) -> list[dict[str, Any]]:
    """查询自留地造物列表（不含大段 code_html，轻量摘要）。
    默认不列 agent 验收作品（标题带【验收】或验收话术），避免混进「她做过的」。"""
    from . import daytalk
    lim = max(1, min(limit, 200))
    fetch = lim if include_probe else min(200, lim * 3)
    rows = await conn.fetch(
        f"""SELECT {LIST_COLS} FROM sanctuary_creations
            WHERE ($1::text IS NULL OR kind=$1)
              AND (NOT $2::boolean OR user_heart > 0)
            ORDER BY pinned DESC, updated_at DESC, id DESC LIMIT $3""",
        _validate_kind(kind) if kind else None, saved_only, fetch,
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
    insert_only: bool = False,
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
    if existing is not None and not insert_only and _changed(existing, {"kind": k, "title": t, "nijika_words": nijika_words.strip(), "code_html": html,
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
        WHERE NOT $10::boolean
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
        insert_only,
    )
    if row is None:
        raise SanctuaryError("这个 slug 已被使用，请换一个新的。重放已有演示用 show。")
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
    patch: bool = False,
    base_version: int | None = None,
) -> dict[str, Any]:
    """更新自留地造物内容或状态。patch=True 时对 widget_spec 做局部合并（保留未改块与用户交互状态）。"""
    async with conn.transaction():
        column = "id" if str(id_or_slug).isdigit() else "slug"
        target = int(id_or_slug) if column == "id" else str(id_or_slug).strip()
        raw_curr = await conn.fetchrow(f"SELECT * FROM sanctuary_creations WHERE {column}=$1 FOR UPDATE", target)
        if raw_curr is None:
            raise SanctuaryNotFoundError(f"找不到自留地造物 '{id_or_slug}'")
        curr = _row_out(raw_curr)
        if base_version is not None and (type(base_version) is not int or curr["version"] != base_version):
            raise SanctuaryVersionConflict(f"作品已更新至第 {curr['version']} 版，请读取后再改")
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
        elif patch and curr.get("widget_spec") is not None:
            try:
                next_wspec = merge_widget_spec(curr.get("widget_spec"), widget_spec)
            except DeskKitError as exc:
                raise SanctuaryError(str(exc)) from exc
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
        if _changed(raw_curr, {"kind": new_kind, "title": new_title, "nijika_words": new_words, "code_html": new_html,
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


SHELF_AREAS = ("economy", "books", "music", "calendar")


async def set_heart(
    conn: asyncpg.Connection,
    id_or_slug: int | str,
    heart: int,
    *,
    shelf_area: str | None = None,
) -> dict[str, Any]:
    """设置用户的喜欢或评分。"""
    curr = await require_creation(conn, id_or_slug)
    h = max(0, min(int(heart), 999))
    if shelf_area not in (None, "", *SHELF_AREAS):
        raise SanctuaryError("找不到这个作品入口")
    row = await conn.fetchrow(
        """
        UPDATE sanctuary_creations
        SET user_heart = $1,
            shelf_area = CASE WHEN $1 = 0 THEN NULL
                              WHEN $3::text IS NULL THEN shelf_area
                              ELSE NULLIF($3, '') END
        WHERE id = $2
        RETURNING *
        """,
        h,
        curr["id"],
        shelf_area,
    )
    if not row:
        raise SanctuaryNotFoundError("作品已不存在")
    _notify_sanctuary_changed(row["slug"], action="heart")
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
    *,
    merge_kit_state: bool = False,
) -> None:
    """写入指定造物作用域内的持久化键值（原子事务行锁校验限额 + AES-256-GCM 加密）。"""
    k = _validate_key(key)
    v_raw = str(value or "")
    if len(v_raw.encode("utf-8")) > MAX_VAL_BYTES:
        raise SanctuaryError(f"值容量超出单键上限 ({MAX_VAL_BYTES} 字节)")

    async with conn.transaction():
        # 验证造物存在并加行级排他锁，防止并发写突破单造物键值容量配额
        exists = await conn.fetchrow(
            "SELECT slug, version FROM sanctuary_creations WHERE id = $1 FOR UPDATE",
            creation_id,
        )
        if not exists:
            raise SanctuaryNotFoundError(f"找不到 ID 为 {creation_id} 的自留地造物")

        if k == "chat_controls":
            data = _parse_kit_state(v_raw) or {}
            if type(data.get("version")) is not int or type(data.get("id")) is not int or (data.get("id"), data.get("slug"), data.get("version")) != (creation_id, exists["slug"], exists["version"]) or not valid_controls(data.get("controls")):
                raise SanctuaryError("交互状态与当前作品或版本不符")
            previous = _parse_kit_state(await kv_get(conn, sealer, creation_id, k)) or {}
            values = {**previous.get("controls", {}), **data["controls"]}
            if not valid_controls(values):
                raise SanctuaryError("控件状态无效")
            v_raw = json.dumps(dict(id=creation_id, slug=exists["slug"], version=exists["version"], controls=values))

        if merge_kit_state:
            incoming = _parse_kit_state(v_raw)
            if incoming is None:
                raise SanctuaryError("小组件状态须为 JSON 对象")
            current = await _read_kit_reader_state(conn, sealer, creation_id)
            merged = _merge_kit_state(current or {}, incoming)
            merged["updated_at"] = datetime.now(timezone.utc).isoformat()
            v_raw = json.dumps(merged, ensure_ascii=False, separators=(",", ":"))
            if len(v_raw.encode("utf-8")) > MAX_VAL_BYTES:
                raise SanctuaryError(f"值容量超出单键上限 ({MAX_VAL_BYTES} 字节)")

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
            sealer.seal(v_raw),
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


def _parse_kit_state(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else None
    except json.JSONDecodeError:
        return None


def _merge_kit_state(current: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    merged = dict(current)
    for key, value in incoming.items():
        previous = current.get(key)
        if isinstance(value, dict):
            merged[key] = _merge_kit_state(previous if isinstance(previous, dict) else {}, value)
        elif key == "added" and isinstance(value, list):
            items = previous if isinstance(previous, list) else []
            by_id = {item["id"]: item for item in [*items, *value]
                     if isinstance(item, dict) and isinstance(item.get("id"), str)}
            merged[key] = list(by_id.values())
        else:
            merged[key] = value
    return merged


async def _read_kit_reader_state(conn: asyncpg.Connection, sealer: Sealer, creation_id: int) -> dict[str, Any] | None:
    return _parse_kit_state(await kv_get(conn, sealer, creation_id, "kit_state"))


def valid_controls(value):
    return isinstance(value, dict) and len(value) <= 64 and all(
        re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,39}", k) and k not in ("constructor", "prototype")
        and type(v) in (int, float, bool) and -1e15 <= v <= 1e15 for k, v in value.items())


async def kit_focus(conn: asyncpg.Connection, sealer: Sealer, scope, snapshot, who: Principal):
    """绑定发送者当时看到的对象。旧客户端从同一事务内的持久状态取值。"""
    if who.kind != "owner":
        return None
    obj = (scope or {}).get("object") or ""
    app = (scope or {}).get("area") == "sanctuary" and obj.startswith("slug:")
    if not app and not (scope and scope["area"] == "desk" and obj.startswith("kit:")):
        if snapshot is not None:
            raise ValueError("组件状态需要对应的台面对象")
        return None
    slug = obj.split(":", 1)[1]
    row = await conn.fetchrow(
        """SELECT id, slug, title, version FROM sanctuary_creations
           WHERE slug=$1 AND (widget_type IS NULL)=$2 FOR SHARE""", slug, app,
    )
    if not row:
        if snapshot is not None:
            raise ValueError("找不到对应的组件")
        return None
    if snapshot is None:
        if app:
            data = _parse_kit_state(await kv_get(conn, sealer, row["id"], "chat_controls")) or {}
            # 刚展开、尚未碰过控件的作品也有明确身份。不能让“给它加一项”变成另起一件。
            state = data["controls"] if valid_controls(data.get("controls")) else {}
        else:
            state = await _read_kit_reader_state(conn, sealer, row["id"]) or {}
        version = row["version"]
    else:
        if not isinstance(snapshot, dict):
            raise ValueError("组件状态格式无效")
        version, state = snapshot.get("version"), snapshot.get("state")
        if (
            snapshot.get("id") != row["id"] or snapshot.get("slug") != slug
            or type(version) is not int or not 1 <= version <= row["version"]
            or (app and not valid_controls(state))
            or not isinstance(state, dict) or len(json.dumps(state, ensure_ascii=False).encode()) > MAX_VAL_BYTES
        ):
            raise ValueError("组件状态与当前对象或版本不符")
    return {
        "kind": "desk_kit", "app_label": "作品" if app else "台面", "id": slug, "creation_id": row["id"],
        "title": row["title"], "version": version, "reader_state": state,
    }


def _inline_link(item: dict[str, Any]) -> str:
    # 单段、纯文字标题。不能让标题里的 Markdown 改掉目标或插入另一个链接。
    label = re.sub(r"[^\w\u3400-\u9fff ·，、。！？—-]", " ", item["title"]).strip()[:48] or "打开演示"
    return f'[{label}](hakoniwa://creation/{item["slug"]})'


async def handle_mcp_sanctuary_op(
    conn: asyncpg.Connection,
    sealer: Sealer,
    op: str,
    **kwargs: Any,
) -> dict[str, Any]:
    """统一处理虹夏主脑受控 MCP 工具 `hakoniwa_nijika_sanctuary`。"""
    action = (op or "list").strip().lower()

    if action == "design":
        return {"ok": True, "design_guide": CREATION_STYLE_GUIDE}

    if action in ("inline", "show"):
        slug = (kwargs.get("slug") or "").strip()
        if action == "inline" and not slug:
            slug = "ui-" + secrets.token_hex(8)
        if not re.fullmatch(r"[a-z][a-z0-9_.-]{0,99}", slug):
            raise SanctuaryError("请传小写字母开头的 slug，限 100 字符")
        if action == "inline":
            if kwargs.get("placement") not in (None, "library") or kwargs.get("pinned") or kwargs.get("widget_type"):
                raise SanctuaryError("聊天演示只用 code_html，主页小组件用 create")
            item = await create_creation(conn, slug=slug, kind="mini_tool", title=kwargs.get("title") or "",
                                         code_html=kwargs.get("code_html") or "", insert_only=True)
        else:
            item = await require_creation(conn, slug)
        receipt = {k: item[k] for k in ("id", "slug", "title", "version")}
        if action == "show":
            if is_kit_creation(item):
                receipt["reader_state"] = await _read_kit_reader_state(conn, sealer, item["id"])
            else:
                data = _parse_kit_state(await kv_get(conn, sealer, item["id"], "chat_controls")) or {}
                if valid_controls(data.get("controls")):
                    receipt["reader_state"] = data["controls"]
        return {"ok": True, "inline_markdown": _inline_link(item), **receipt}

    if action == "list":
        kind = kwargs.get("kind")
        limit = int(kwargs.get("limit") or 20)
        items = await list_creations(conn, kind=kind, limit=limit)
        for it in items:
            if it.get("placement") == "desk" and is_kit_creation(it) and it.get("id"):
                rs = await _read_kit_reader_state(conn, sealer, int(it["id"]))
                if rs is not None:
                    it["reader_state"] = rs
        return {"ok": True, "count": len(items), "creations": items}

    elif action == "get":
        target = kwargs.get("slug") or kwargs.get("creation_id") or kwargs.get("id")
        if not target:
            raise SanctuaryError("请传 slug 或 creation_id")
        c = await require_creation(conn, target)
        if is_kit_creation(c) and c.get("id"):
            rs = await _read_kit_reader_state(conn, sealer, int(c["id"]))
            if rs is not None:
                c["reader_state"] = rs
        elif "data-chat-state" in (c.get("code_html") or ""):
            data = _parse_kit_state(await kv_get(conn, sealer, c["id"], "chat_controls")) or {}
            if valid_controls(data.get("controls")):
                c["reader_state"] = data["controls"]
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
            "base_version": kwargs.get("base_version"),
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
        if kwargs.get("patch"):
            upd_kwargs["patch"] = True
        updated = await update_creation(conn, target, **upd_kwargs)
        result = {"ok": True, "updated": updated}
        if kwargs.get("slug") and updated.get("placement") == "library":
            return {"inline_markdown": _inline_link(updated), **result}
        return result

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
            f"未知的 sanctuary 操作 '{action}'，合法操作为: design, inline, show, list, get, create, update, revert, versions, delete, kv_get, kv_set, kv_list, kv_delete"
        )


# ==============================================================================
# Starlette HTTP 路由与安全门禁
# ==============================================================================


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
    http_core.register_error(SanctuaryNotFoundError, 404, "not_found")
    http_core.register_error(SanctuaryVersionConflict, 409, "version_conflict")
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
        items = await list_creations(conn, kind=kind, limit=limit, saved_only=q.get("saved") == "1")
    return _json_resp(200, items)


@_route("POST", "/api/sanctuary/creations", "write")
async def api_create_creation(request: Request, who: Principal, st: Any) -> Response:
    body = await http_core._body(request)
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
        if request.query_params.get("preview") == "previous":
            # 旧版仅供查看，不注入读写控件脚本。版本按实体 id 取，重名新建时不能串件。
            prev = await conn.fetchrow(
                """SELECT creation_id AS id, version, title, kind, code_html
                   FROM sanctuary_versions WHERE creation_id=$1 AND version < $2
                   ORDER BY version DESC LIMIT 1""", c["id"], c["version"])
            if not prev or not prev["code_html"]:
                raise SanctuaryNotFoundError("没有可预览的上一版")
            return _json_resp(200, {**dict(prev), "slug": c["slug"], "preview": True})
    if not c["is_kit"] and "data-chat-state" in (c.get("code_html") or ""):
        tag = html_escape.escape(json.dumps({k: c[k] for k in ("id", "slug", "version")}), quote=True)
        c["reader_script"] = f'<script data-object="{tag}">{CONTROL_SCRIPT}</script>'
    return _json_resp(200, c)


@_route("PATCH", "/api/sanctuary/creations/{id_or_slug}", "write")
async def api_update_creation(request: Request, who: Principal, st: Any) -> Response:
    target = request.path_params["id_or_slug"]
    body = await http_core._body(request)
    upd_kwargs: dict[str, Any] = {
        "title": body.get("title"),
        "patch": bool(body.get("patch")),
        "base_version": body.get("base_version"),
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
        curr = await require_creation(conn, target)
        lc = _parse_kit_state(await kv_get(conn, st.sealer, curr["id"], "_ephemeral_lifecycle"))
        if lc and str(lc.get("status") or "").lower() == "archived":
            return _json_resp(409, {"error": "archived_readonly", "detail": "这件情境器物已折档封存为只读历史，若要继续用请开启新的一章"})
        updated = await update_creation(conn, target, **upd_kwargs)
    return _json_resp(200, updated)


@_route("GET", "/api/sanctuary/creations/{id_or_slug}/versions", "read")
async def api_versions(request: Request, who: Principal, st: Any) -> Response:
    async with st.pool.acquire() as conn:
        return _json_resp(200, {"versions": await list_versions(conn, request.path_params["id_or_slug"])})


@_route("POST", "/api/sanctuary/creations/{id_or_slug}/revert", "write")
async def api_revert(request: Request, who: Principal, st: Any) -> Response:
    target = request.path_params["id_or_slug"]
    async with st.pool.acquire() as conn:
        curr = await require_creation(conn, target)
        lc = _parse_kit_state(await kv_get(conn, st.sealer, curr["id"], "_ephemeral_lifecycle"))
        if lc and str(lc.get("status") or "").lower() == "archived":
            return _json_resp(409, {"error": "archived_readonly", "detail": "已折档封存的历史章节不可退回改写"})
        out = await revert_creation(conn, target)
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
    body = await http_core._body(request)
    heart = int(body.get("heart", 1))
    if "shelf_area" in body and who.kind != "owner":
        return _json_resp(403, {"error": "forbidden", "detail": "仅本人可调整作品入口"})
    async with st.pool.acquire() as conn:
        c = await set_heart(conn, target, heart, shelf_area=body.get("shelf_area"))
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
    if key == "_ephemeral_lifecycle":
        return _json_resp(403, {"error": "reserved_lifecycle_key", "detail": "生命周期状态须通过折档/再开接口变更"})
    body = await http_core._body(request)
    val = str(body.get("value", ""))
    async with st.pool.acquire() as conn:
        c = await require_creation(conn, target)
        lc = _parse_kit_state(await kv_get(conn, st.sealer, c["id"], "_ephemeral_lifecycle"))
        if lc and str(lc.get("status") or "").lower() == "archived":
            return _json_resp(409, {"error": "archived_readonly", "detail": "这件情境器物已折档封存为只读历史，若要继续用请开启新的一章"})
        # 新版只发改动字段。旧版 iOS 的完整快照走同一条合并路径。
        await kv_set(conn, st.sealer, c["id"], key, val, merge_kit_state=key == "kit_state" and c["is_kit"])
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
    if key == "_ephemeral_lifecycle":
        return _json_resp(403, {"error": "reserved_lifecycle_key", "detail": "生命周期状态不可直接删除"})
    async with st.pool.acquire() as conn:
        c = await require_creation(conn, target)
        lc = _parse_kit_state(await kv_get(conn, st.sealer, c["id"], "_ephemeral_lifecycle"))
        if lc and str(lc.get("status") or "").lower() == "archived":
            return _json_resp(409, {"error": "archived_readonly", "detail": "已折档封存的历史数据不可删除"})
        ok = await kv_delete(conn, c["id"], key)
    return _json_resp(200, {"ok": ok, "key": key})
