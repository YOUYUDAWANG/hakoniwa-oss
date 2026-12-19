"""工坊产物（2026-12-13，kettu 移植清单第 3 项）：agent 交出的网页、图片、文档按版本保存，在独立查看器里打开。

- 同一个 slug 再交一次就是新版本；字节和最新版一样时不加版本，直接返回已有的那一版。
- 字节只经 blobstore（kind=workshop_artifact，按 sha256 寻址、加密落盘），表里只记元数据；标题、版本说明经 Sealer 加密。
- 交产物：write 或 nijika 作用域（auth.RESOURCES 的 artifact_publish）。看、改名、归档：只有本人。
- 原件接口给网页和 SVG 加 `Content-Security-Policy: sandbox`，不带 allow-same-origin：页面跑在不透明源里，
  不能带着登录态调箱庭接口，也不能连外网。查看器的 iframe 另外再加 sandbox 属性。
- 不是记忆层（规范 11）：只存交出来的原件，不写进记忆、不外推年轮。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from datetime import datetime, timezone
from typing import Any

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import auth, blobstore, status
from .http_core import _body, _json, api, audit, register_error, state

BLOB_KIND = "workshop_artifact"
MAX_BYTES = 20 * 1024 * 1024
LIST_LIMIT = 300
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,79}$")

# 每种产物认哪些 MIME；交上来没写 mime 时取第一个。
KINDS: dict[str, tuple[str, ...]] = {
    "html": ("text/html",),
    "svg": ("image/svg+xml",),
    "image": ("image/png", "image/jpeg", "image/webp", "image/gif"),
    "markdown": ("text/markdown",),
    "text": ("text/plain",),
    "pdf": ("application/pdf",),
}
KIND_LABELS = {"html": "网页", "svg": "矢量图", "image": "图片", "markdown": "文档", "text": "文本", "pdf": "PDF"}
_TEXT_KINDS = {"html", "svg", "markdown", "text"}
_ACTIVE_KINDS = {"html", "svg"}     # 能跑脚本的，原件接口要关进沙箱
# 不透明源、不能联网、不能弹窗；页面内的内联样式、脚本、data: 图片照常。
SANDBOX_CSP = (
    "sandbox allow-scripts; default-src 'none'; img-src data: blob:; media-src data: blob:; font-src data:; "
    "style-src 'unsafe-inline'; script-src 'unsafe-inline'; form-action 'none'; base-uri 'none'; frame-ancestors 'self'"
)


class ArtifactNotFound(LookupError):
    pass


register_error(ArtifactNotFound, 404, "not_found")


# ---------- 纯函数：校验与整理 ----------


def normalize_slug(raw: str) -> str:
    slug = (raw or "").strip().lower()
    if not _SLUG_RE.fullmatch(slug):
        raise ValueError("slug 只能用小写字母、数字和 . _ -，以字母或数字开头，最长 80 个字符")
    return slug


def sniff_mime(kind: str, data: bytes, declared: str = "") -> str:
    """按产物种类认 MIME；图片看文件头，不信交上来的写法。"""
    if kind not in KINDS:
        raise ValueError(f"不认识的产物种类：{kind}（可选 {'、'.join(KINDS)}）")
    if kind == "image":
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png"
        if data.startswith(b"\xff\xd8\xff"):
            return "image/jpeg"
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return "image/webp"
        if data[:6] in (b"GIF87a", b"GIF89a"):
            return "image/gif"
        raise ValueError("图片只收 PNG、JPEG、WebP、GIF")
    if kind == "pdf" and not data.startswith(b"%PDF-"):
        raise ValueError("这不是 PDF 文件")
    if kind in _TEXT_KINDS:
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("文本类产物要是 UTF-8") from exc
    declared = (declared or "").split(";")[0].strip().lower()
    return declared if declared in KINDS[kind] else KINDS[kind][0]


def decode_content(body: dict[str, Any]) -> bytes:
    """`content`（文本）和 `content_base64`（二进制）二选一。"""
    text, b64 = body.get("content"), body.get("content_base64")
    if (text is None) == (b64 is None):
        raise ValueError("content 和 content_base64 要给且只给一个")
    if text is not None:
        if not isinstance(text, str):
            raise ValueError("content 要是字符串")
        data = text.encode("utf-8")
    else:
        try:
            data = base64.b64decode(str(b64), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("content_base64 不是合法的 base64") from exc
    if not data:
        raise ValueError("产物是空的")
    if len(data) > MAX_BYTES:
        raise ValueError(f"产物太大：{len(data)} 字节，上限 {MAX_BYTES}")
    return data


def _clip(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


def raw_headers(kind: str, mime: str, sha256: str) -> dict[str, str]:
    headers = {
        "Content-Type": f"{mime}; charset=utf-8" if kind in _TEXT_KINDS else mime,
        "X-Content-Type-Options": "nosniff",
        "Cross-Origin-Resource-Policy": "same-origin",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "private, max-age=31536000, immutable",
        "ETag": f'"{sha256}"',
    }
    if kind in _ACTIVE_KINDS:
        headers["Content-Security-Policy"] = SANDBOX_CSP
    if kind in ("markdown", "text"):
        headers["Content-Type"] = "text/plain; charset=utf-8"   # 不让浏览器猜成别的
    return headers


def group_items(items: list[dict[str, Any]], by: str) -> list[dict[str, Any]]:
    """按项目或会话分组；组内按更新时间倒序，组按最近一份的时间倒序。"""
    key = "project" if by == "project" else "thread_id"
    groups: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        groups.setdefault(it.get(key) or "", []).append(it)
    out = []
    for name, rows in groups.items():
        rows.sort(key=lambda r: r["updated_at"], reverse=True)
        out.append({"key": name, "label": name or ("没写项目" if key == "project" else "不属于某个会话"), "items": rows})
    out.sort(key=lambda g: g["items"][0]["updated_at"], reverse=True)
    return out


def filter_items(items: list[dict[str, Any]], *, q: str = "", kind: str = "", project: str = "", thread_id: str = "") -> list[dict[str, Any]]:
    q = q.strip().lower()
    out = []
    for it in items:
        if kind and it["kind"] != kind:
            continue
        if project and it["project"] != project:
            continue
        if thread_id and it["thread_id"] != thread_id:
            continue
        if q and q not in f"{it['title']} {it['slug']} {it['project']}".lower():
            continue
        out.append(it)
    return out


# ---------- 读写 ----------


def _item(row: Any, sealer: Any, now: datetime) -> dict[str, Any]:
    updated = row["updated_at"]
    return {
        "id": row["id"], "slug": row["slug"], "title": sealer.open(row["title_sealed"]), "kind": row["kind"],
        "kind_label": KIND_LABELS.get(row["kind"], row["kind"]), "project": row["project"], "thread_id": row["thread_id"],
        "environment_id": row["environment_id"], "created_by": row["created_by"], "latest_version": row["latest_version"],
        "archived": row["archived_at"] is not None, "created_at": row["created_at"].isoformat(),
        "updated_at": updated.isoformat(), "updated_ago": status.ago(now - updated),
    }


def _version(row: Any, sealer: Any) -> dict[str, Any]:
    return {
        "version": row["version"], "mime": row["mime"], "size": row["size"], "sha256": row["sha256"],
        "note": sealer.open(row["note_sealed"]), "created_by": row["created_by"], "created_at": row["created_at"].isoformat(),
    }


async def publish(conn: Any, sealer: Any, *, slug: str, title: str, kind: str, data: bytes, actor: str,
                  mime: str = "", project: str = "", thread_id: str = "", environment_id: str = "", note: str = "",
                  blob_dir: str | None = None) -> dict[str, Any]:
    """交一份产物。同 slug 已有且种类不同就拒绝；字节和最新版相同不加版本。"""
    slug = normalize_slug(slug)
    title = _clip(title, 200) or slug
    mime = sniff_mime(kind, data, mime)
    digest = hashlib.sha256(data).hexdigest()
    key = await blobstore.put_async(data, BLOB_KIND, sealer=sealer, blob_dir=blob_dir)
    async with conn.transaction():
        row = await conn.fetchrow("SELECT * FROM workshop_artifacts WHERE slug=$1 FOR UPDATE", slug)
        if row is None:
            row = await conn.fetchrow(
                """INSERT INTO workshop_artifacts (slug, title_sealed, kind, project, thread_id, environment_id, created_by)
                   VALUES ($1,$2,$3,$4,$5,$6,$7)
                   ON CONFLICT (slug) DO UPDATE SET slug=EXCLUDED.slug RETURNING *""",
                slug, sealer.seal(title), kind, _clip(project, 120), _clip(thread_id, 200), _clip(environment_id, 120), actor)
            row = await conn.fetchrow("SELECT * FROM workshop_artifacts WHERE id=$1 FOR UPDATE", row["id"])
        if row["kind"] != kind:
            raise ValueError(f"「{slug}」已经是{KIND_LABELS[row['kind']]}，不能换成{KIND_LABELS[kind]}；换一个 slug")
        latest = None
        if row["latest_version"]:
            latest = await conn.fetchrow(
                "SELECT * FROM workshop_artifact_versions WHERE artifact_id=$1 AND version=$2", row["id"], row["latest_version"])
        if latest is not None and latest["sha256"] == digest:
            return {"id": row["id"], "slug": slug, "version": latest["version"], "created": False, "sha256": digest}
        version = row["latest_version"] + 1
        await conn.execute(
            """INSERT INTO workshop_artifact_versions (artifact_id, version, blob_key, mime, size, sha256, note_sealed, created_by)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8)""",
            row["id"], version, key, mime, len(data), digest, sealer.seal(_clip(note, 500)), actor)
        await conn.execute(
            """UPDATE workshop_artifacts SET latest_version=$2, title_sealed=$3, updated_at=now(), archived_at=NULL,
                      project=COALESCE(NULLIF($4,''), project), thread_id=COALESCE(NULLIF($5,''), thread_id),
                      environment_id=COALESCE(NULLIF($6,''), environment_id)
                WHERE id=$1""",
            row["id"], version, sealer.seal(title), _clip(project, 120), _clip(thread_id, 200), _clip(environment_id, 120))
    return {"id": row["id"], "slug": slug, "version": version, "created": True, "sha256": digest}


async def list_items(conn: Any, sealer: Any, *, include_archived: bool = False, now: datetime | None = None) -> list[dict[str, Any]]:
    now = now or datetime.now(timezone.utc)
    rows = await conn.fetch(
        """SELECT * FROM workshop_artifacts WHERE latest_version > 0 AND ($1 OR archived_at IS NULL)
            ORDER BY updated_at DESC LIMIT $2""",
        include_archived, LIST_LIMIT)
    return [_item(r, sealer, now) for r in rows]


async def get_item(conn: Any, sealer: Any, artifact_id: int, *, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    row = await conn.fetchrow("SELECT * FROM workshop_artifacts WHERE id=$1", artifact_id)
    if row is None or not row["latest_version"]:
        raise ArtifactNotFound("没有这份产物")
    out = _item(row, sealer, now)
    vrows = await conn.fetch("SELECT * FROM workshop_artifact_versions WHERE artifact_id=$1 ORDER BY version DESC", artifact_id)
    out["versions"] = [_version(v, sealer) for v in vrows]
    return out


async def read_version(conn: Any, sealer: Any, artifact_id: int, version: int, *, blob_dir: str | None = None) -> tuple[str, str, str, bytes]:
    row = await conn.fetchrow(
        """SELECT a.kind, v.mime, v.sha256, v.blob_key FROM workshop_artifact_versions v
             JOIN workshop_artifacts a ON a.id = v.artifact_id
            WHERE v.artifact_id=$1 AND v.version=$2""",
        artifact_id, version)
    if row is None:
        raise ArtifactNotFound("没有这一版")
    data = await blobstore.get_async(row["blob_key"], BLOB_KIND, sealer=sealer, blob_dir=blob_dir)
    return row["kind"], row["mime"], row["sha256"], data


async def set_archived(conn: Any, artifact_id: int, archived: bool) -> None:
    done = await conn.execute(
        "UPDATE workshop_artifacts SET archived_at = CASE WHEN $2 THEN now() ELSE NULL END WHERE id=$1", artifact_id, archived)
    if done.endswith(" 0"):
        raise ArtifactNotFound("没有这份产物")


# ---------- 接口 ----------


def _blob_dir() -> str | None:
    return getattr(state.settings, "blob_dir", None)


def _int_param(request: Request, name: str) -> int:
    try:
        return int(request.path_params.get(name) or "")
    except ValueError as exc:
        raise ValueError(f"{name} 要是整数") from exc


async def api_publish(request: Request, who: auth.Principal) -> Response:
    auth.require(who, "artifact_publish")
    body = await _body(request)
    data = decode_content(body)
    async with state.pool.acquire() as conn:
        out = await publish(
            conn, state.sealer, slug=str(body.get("slug") or ""), title=str(body.get("title") or ""),
            kind=str(body.get("kind") or "").strip().lower(), data=data, actor=who.actor, mime=str(body.get("mime") or ""),
            project=str(body.get("project") or ""), thread_id=str(body.get("thread_id") or ""),
            environment_id=str(body.get("environment_id") or ""), note=str(body.get("note") or ""), blob_dir=_blob_dir())
    await audit(who, "workshop_artifact_publish", {"slug": out["slug"]}, {"version": out["version"], "created": out["created"]})
    out["view_path"] = f"/api/workshop/artifacts/{out['id']}/versions/{out['version']}/raw"
    return _json(201 if out["created"] else 200, out)


async def api_list(request: Request, who: auth.Principal) -> Response:
    qp = request.query_params
    async with state.pool.acquire() as conn:
        items = await list_items(conn, state.sealer, include_archived=qp.get("archived") == "1")
    items = filter_items(items, q=qp.get("q", ""), kind=qp.get("kind", ""), project=qp.get("project", ""),
                         thread_id=qp.get("thread_id", ""))
    by = qp.get("group", "project")
    return _json(200, {
        "ok": True, "sampled_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "count": len(items),
        "truncated_at": LIST_LIMIT, "group": by, "groups": group_items(items, by),
        "kinds": [{"kind": k, "label": v} for k, v in KIND_LABELS.items()],
    })


async def api_detail(request: Request, who: auth.Principal) -> Response:
    async with state.pool.acquire() as conn:
        return _json(200, await get_item(conn, state.sealer, _int_param(request, "artifact_id")))


async def api_raw(request: Request, who: auth.Principal) -> Response:
    aid, ver = _int_param(request, "artifact_id"), _int_param(request, "version")
    async with state.pool.acquire() as conn:
        kind, mime, digest, data = await read_version(conn, state.sealer, aid, ver, blob_dir=_blob_dir())
    if request.headers.get("if-none-match") == f'"{digest}"':
        return Response(status_code=304, headers={"ETag": f'"{digest}"'})
    return Response(data, headers=raw_headers(kind, mime, digest))


async def api_archive(request: Request, who: auth.Principal) -> Response:
    body = await _body(request)
    aid = _int_param(request, "artifact_id")
    async with state.pool.acquire() as conn:
        await set_archived(conn, aid, bool(body.get("archived", True)))
    await audit(who, "workshop_artifact_archive", {"id": aid}, {"archived": bool(body.get("archived", True))})
    return _json(200, {"ok": True})


def routes() -> list[Route]:
    publish_wrap = api(("write", "nijika"))     # 有其一就进得来；里面再按 RESOURCES 判一次（规范 5）
    owner_read = api("sealed", owner_only=True)
    owner_write = api(("sealed", "write"), owner_only=True)
    return [
        Route("/api/workshop/artifacts", publish_wrap(api_publish), methods=["POST"]),
        Route("/api/workshop/artifacts", owner_read(api_list), methods=["GET"]),
        Route("/api/workshop/artifacts/{artifact_id:int}", owner_read(api_detail), methods=["GET"]),
        Route("/api/workshop/artifacts/{artifact_id:int}/versions/{version:int}/raw", owner_read(api_raw), methods=["GET"]),
        Route("/api/workshop/artifacts/{artifact_id:int}/archive", owner_write(api_archive), methods=["POST"]),
    ]
