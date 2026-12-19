"""多账号谷歌网盘受控操作与跨账号只读复制转存（2026-11-23）。

统一走 auth.require(who, "gdrive") 权限闸门（规范 5），复用 gdrive.py 的 OAuth 令牌管理：
- accounts / auth_url / list / transfer / transfer_status；
- 复用 Google Drive v3 原生分页与流式 Resumable Upload，无 2,000 节点与 256MB 单文件上限；
- 任务与清单原子持久化到 Postgres（gdrive_transfer_items 为计数器唯一真源），支持服务重启自动恢复、
  单文件 308 断点续传、5xx 偏移对账重齐与按清单/现有目标文件夹续传；
- 全类型（普通文件、0 字节文件、Google 原生导出文档）严格字节与 MD5/SHA-256 校验，基于 hk_src_id
  区分同名不同文件/目录，复用旧目标半成品零重复。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
import tempfile
import time
from collections import deque
from typing import Any
from urllib.parse import urlencode

import asyncpg
import httpx

from . import auth, clock, gdrive, google_oauth

log = logging.getLogger(__name__)

RESUMABLE_CHUNK_BYTES = 8 * 1024 * 1024          # 256KiB 整数倍，流式 O(1) 内存
STREAM_READ_BYTES = 256 * 1024
SYNC_MAX_FILES = 40                              # 仅决定同步或后台运行，不作截断或跳过上限
SYNC_MAX_BYTES = 80 * 1024 * 1024
TRANSFER_CONCURRENCY = 4
TOKEN_REFRESH_SECONDS = 45 * 60
RETRY_ATTEMPTS = 3
RETRY_BACKOFF_BASE = 0.25

_CACHE_NOISE_DIRS = frozenset({"uv-cache", "venv", ".venv", "__pycache__", "node_modules"})
_JOB_EXCLUDES: dict[str, frozenset[str]] = {}

APP_PROP_SRC_ID = "hk_src_id"
APP_PROP_SRC_EMAIL = "hk_src_email"
APP_PROP_SRC_MTIME = "hk_src_mtime"
EMPTY_MD5 = hashlib.md5(b"").hexdigest()
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
_RANGE_FULL_RE = re.compile(r"^bytes=0-(\d+)$")
_CONTENT_RANGE_RE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$")

LIST_FIELDS = (
    "nextPageToken,files(id,name,mimeType,size,md5Checksum,sha256Checksum,"
    "modifiedTime,capabilities(canDownload),shortcutDetails,appProperties)"
)
UPLOAD_FIELDS = "id,name,mimeType,size,md5Checksum,sha256Checksum,appProperties"

GOOGLE_EXPORT_MAP: dict[str, tuple[str, str]] = {
    "application/vnd.google-apps.document": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document", ".docx",
    ),
    "application/vnd.google-apps.spreadsheet": (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx",
    ),
    "application/vnd.google-apps.presentation": (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation", ".pptx",
    ),
    "application/vnd.google-apps.drawing": ("image/png", ".png"),
}

_TRANSFER_TASKS: dict[str, asyncio.Task[Any]] = {}
_SHARE_ROLES = frozenset({"reader", "commenter", "writer"})
_DRIVE_URL_RE = re.compile(r"(?:/folders/|/file/d/|[?&]id=)([A-Za-z0-9_-]{8,})")
_DRIVE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _extract_drive_id(raw: str, *, default: str = "") -> str:
    """接受裸 file/folder ID 或 Google Drive 网页链接，统一抽出合法 ID。"""
    s = str(raw or "").strip()
    if not s:
        return default
    m = _DRIVE_URL_RE.search(s)
    if m:
        return m.group(1)
    if not _DRIVE_ID_RE.fullmatch(s):
        raise ValueError(f"网盘文件/文件夹 ID 格式不对：{s[:80]}")
    return s


def _auth_url_for(st: Any, email: str = "") -> str:
    qs: dict[str, str] = {"mode": "account"}
    if email:
        qs["login_hint"] = email
    origin = str(st.settings.origin or "").rstrip("/")
    return f"{origin}/api/connect/gdrive/start?{urlencode(qs)}"


def _google_http(st: Any) -> httpx.AsyncClient:
    transport = getattr(st, "google_transport", None)
    return httpx.AsyncClient(transport=transport, timeout=180.0) if transport is not None else httpx.AsyncClient(timeout=180.0)


def _norm_email(raw: str) -> str:
    return str(raw or "").strip().lower()


def _parse_int(raw: Any, default: int = 0) -> int:
    s = str(raw if raw is not None else "").strip()
    return int(s) if s.isdigit() else default


def _norm_hash(raw: Any) -> str:
    return str(raw or "").strip().lower()


def _app_props(item: dict[str, Any]) -> dict[str, str]:
    raw = item.get("appProperties")
    return {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}


def _target_name_for(name: str, mime_type: str, item_type: str) -> str:
    if item_type == "google_native" and mime_type in GOOGLE_EXPORT_MAP:
        _, ext = GOOGLE_EXPORT_MAP[mime_type]
        return name if name.lower().endswith(ext) else f"{name}{ext}"
    return name


def _src_props(src_id: str, src_email: str, src_mtime: str = "") -> dict[str, str]:
    props = {APP_PROP_SRC_ID: src_id, APP_PROP_SRC_EMAIL: src_email}
    if src_mtime:
        props[APP_PROP_SRC_MTIME] = src_mtime
    return props


def _parse_range_committed(rng: str, *, allow_empty_zero: bool) -> int | None:
    """解析 Google Drive 308 响应的 Range 头，返回已确认字节数；格式非法直接报错。"""
    text = str(rng or "").strip()
    if not text:
        return 0 if allow_empty_zero else None
    m = _RANGE_FULL_RE.match(text)
    if not m:
        raise gdrive.DriveError(f"断点上传响应 Range 格式异常：{text}")
    return int(m.group(1)) + 1


def _verify_download_206_range(resp: httpx.Response, expected_start: int) -> None:
    """校验源下载 206 Partial Content 响应的 Content-Range 起始偏移与请求一致。"""
    cr = str(resp.headers.get("content-range") or resp.headers.get("Content-Range") or "").strip()
    m = _CONTENT_RANGE_RE.match(cr)
    if not m or int(m.group(1)) != expected_start:
        raise gdrive.DriveError(f"源下载 206 响应 Content-Range 起始偏移异常：期望 {expected_start}，实际 {cr or '<空>'}")


class _TokenBox:
    def __init__(self, st: Any, http: httpx.AsyncClient, email: str) -> None:
        self._st, self._http, self._email = st, http, email
        self._token, self._fetched_at = "", 0.0

    async def get(self, *, force_refresh: bool = False) -> str:
        now = time.monotonic()
        if not force_refresh and self._token and (now - self._fetched_at) < TOKEN_REFRESH_SECONDS:
            return self._token
        async with self._st.pool.acquire() as conn:
            self._token = await gdrive.access_token(conn, self._st.sealer, self._http, email=self._email)
        self._fetched_at = now
        return self._token


class _ChecksumMismatchError(gdrive.DriveError):
    """上传已结束但内容校验不符：携带 dst_id，清空已终结的 upload_url 以便续传原地 PATCH 修复。"""

    def __init__(self, message: str, dst_id: str = "") -> None:
        super().__init__(message)
        self.dst_id = dst_id


async def _drive_request(
    http: httpx.AsyncClient,
    tok_box: _TokenBox,
    method: str,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    content: bytes | None = None,
    timeout: float = 180.0,
    ok_statuses: tuple[int, ...] = (200, 201),
    allow_404_410: bool = False,
    retry_transient: bool = True,
) -> httpx.Response:
    refreshed = False
    max_attempts = RETRY_ATTEMPTS if retry_transient else 2
    for attempt in range(max_attempts):
        tok = await tok_box.get(force_refresh=refreshed)
        r = await http.request(
            method, url, params=params, headers={**(headers or {}), "Authorization": f"Bearer {tok}"},
            json=json_body, content=content, timeout=timeout,
        )
        if r.status_code == 401 and not refreshed:
            refreshed = True
            continue
        if r.status_code in ok_statuses or (allow_404_410 and r.status_code in (404, 410)):
            return r
        if retry_transient and r.status_code in (429, 500, 502, 503, 504) and attempt + 1 < max_attempts:
            await asyncio.sleep(RETRY_BACKOFF_BASE * (2 ** attempt))
            continue
        raise gdrive._api_error(r)  # noqa: SLF001
    raise gdrive.DriveError("谷歌网盘请求重试后仍失败")


async def _list_children_all(
    http: httpx.AsyncClient, tok_box: _TokenBox, parent: str, *, folders_only: bool | None = None,
) -> list[dict[str, Any]]:
    q = f"'{parent}' in parents and trashed = false"
    if folders_only is True:
        q += f" and mimeType = '{gdrive.FOLDER}'"
    elif folders_only is False:
        q += f" and mimeType != '{gdrive.FOLDER}'"
    out: list[dict[str, Any]] = []
    page = ""
    while True:
        params: dict[str, Any] = {"q": q, "fields": LIST_FIELDS, "pageSize": "1000", "spaces": "drive"}
        if page:
            params["pageToken"] = page
        j = (await _drive_request(http, tok_box, "GET", f"{gdrive.API}/files", params=params)).json()
        out.extend(j.get("files") or [])
        page = str(j.get("nextPageToken") or "")
        if not page:
            return out


def _norm_exclude_names(raw: list[str] | tuple[str, ...] | set[str] | frozenset[str] | None) -> frozenset[str]:
    if not raw:
        return frozenset()
    return frozenset(str(x or "").strip().lower() for x in raw if str(x or "").strip())


def _is_cache_noise_path(rel_path: str) -> bool:
    parts = [p.strip().lower() for p in str(rel_path or "").split("/") if p.strip()]
    return any(p in _CACHE_NOISE_DIRS for p in parts)


def _summarize_tree_top_folders(folders: list[dict[str, Any]], files: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    agg: dict[str, dict[str, Any]] = {}
    cache_files = 0
    for f in folders:
        top = str(f.get("path") or f.get("name") or "").split("/", 1)[0]
        if not top:
            continue
        ent = agg.setdefault(top, {"name": top, "folders": 0, "files": 0, "bytes": 0})
        ent["folders"] += 1
    for f in files:
        rel = str(f.get("path") or f.get("name") or "")
        if _is_cache_noise_path(rel):
            cache_files += 1
        top = rel.split("/", 1)[0] if "/" in rel else "(root)"
        ent = agg.setdefault(top, {"name": top, "folders": 0, "files": 0, "bytes": 0})
        ent["files"] += 1
        ent["bytes"] += int(f.get("size") or 0)
    top_list = sorted(agg.values(), key=lambda x: (x["bytes"], x["files"], x["folders"]), reverse=True)[:10]
    return top_list, cache_files


async def _walk_tree(
    http: httpx.AsyncClient,
    tok_box: _TokenBox,
    root_id: str = "root",
    *,
    recursive: bool = True,
    max_nodes: int | None = None,
    exclude_names: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """全量分页 BFS 遍历目录树（默认无节点上限），父目录恒在子节点之前；支持按名称跳过缓存目录。"""
    folders: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    excluded_count = 0
    truncated = False
    queue: deque[tuple[str, tuple[str, ...]]] = deque([(root_id, ())])
    visited: set[str] = set()
    while queue and not truncated:
        fid, rel_path = queue.popleft()
        if fid in visited:
            continue
        visited.add(fid)
        for item in await _list_children_all(http, tok_box, fid):
            if max_nodes is not None and (len(folders) + len(files)) >= max_nodes:
                truncated = True
                break
            iid = str(item.get("id") or "")
            if not iid:
                continue
            mime = str(item.get("mimeType") or "")
            name = str(item.get("name") or iid)
            if exclude_names and name.strip().lower() in exclude_names:
                excluded_count += 1
                continue
            mtime = str(item.get("modifiedTime") or "")
            if mime == gdrive.FOLDER:
                fpath = (*rel_path, name)
                folders.append({
                    "id": iid, "parent_id": fid, "name": name, "target_name": name, "mimeType": mime,
                    "path": "/".join(fpath), "dir_path": "/".join(rel_path), "modifiedTime": mtime,
                })
                if recursive:
                    queue.append((iid, fpath))
            else:
                caps = item.get("capabilities") if isinstance(item.get("capabilities"), dict) else {}
                kind = (
                    "shortcut" if mime == "application/vnd.google-apps.shortcut"
                    else "google_native" if mime in GOOGLE_EXPORT_MAP
                    else "google_unsupported" if mime.startswith("application/vnd.google-apps.")
                    else "file"
                )
                files.append({
                    "id": iid, "parent_id": fid, "name": name, "target_name": _target_name_for(name, mime, kind),
                    "mimeType": mime, "size": _parse_int(item.get("size"), 0),
                    "md5": _norm_hash(item.get("md5Checksum")), "sha256": _norm_hash(item.get("sha256Checksum")),
                    "kind": kind, "can_download": caps.get("canDownload", True) is not False,
                    "path": "/".join((*rel_path, name)), "dir_path": "/".join(rel_path), "modifiedTime": mtime,
                })
    top_summary, cache_noise_files = _summarize_tree_top_folders(folders, files)
    return {
        "folders": folders,
        "files": files,
        "folder_count": len(folders),
        "file_count": len(files),
        "total_bytes": sum(int(f["size"]) for f in files),
        "google_native_count": sum(1 for f in files if f["kind"] == "google_native"),
        "shortcut_count": sum(1 for f in files if f["kind"] == "shortcut"),
        "unsupported_count": sum(1 for f in files if f["kind"] == "google_unsupported" or not f["can_download"]),
        "excluded_count": excluded_count,
        "top_folders_summary": top_summary,
        "cache_noise_files": cache_noise_files,
        "truncated": truncated,
    }


# ---------- Postgres 持久化：gdrive_transfer_items 为唯一真源，单次汇总无漂移 ----------

async def _insert_manifest_rows(conn: asyncpg.Connection, job_id: str, tree: dict[str, Any]) -> None:
    """共用清单行构建与幂等批量插入（调用方持有事务）。"""
    rows = [
        (job_id, seq, f["id"], f["parent_id"], "folder", f["name"], f["target_name"],
         f["path"], f["dir_path"], gdrive.FOLDER, 0, "", "", f["modifiedTime"], True)
        for seq, f in enumerate(tree["folders"], start=1)
    ]
    base = len(rows)
    rows.extend(
        (job_id, base + idx, f["id"], f["parent_id"], f["kind"], f["name"], f["target_name"],
         f["path"], f["dir_path"], f["mimeType"], int(f["size"]), f["md5"], f["sha256"],
         f["modifiedTime"], bool(f["can_download"]))
        for idx, f in enumerate(tree["files"], start=1)
    )
    if rows:
        await conn.executemany(
            """INSERT INTO gdrive_transfer_items(
                   job_id, seq, src_id, parent_src_id, item_type, name, target_name,
                   rel_path, dir_path, mime_type, src_size, src_md5, src_sha256, src_modified_time, can_download
               ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15)
               ON CONFLICT (job_id, src_id) DO NOTHING""",
            rows,
        )


def _children_to_rows(
    job_id: str,
    parent_id: str,
    parent_rel: str,
    children: list[dict[str, Any]],
    start_seq: int,
    exclude_names: frozenset[str] = frozenset(),
) -> list[tuple[Any, ...]]:
    """将单层目录直属子项转为清单行（文件夹在前、文件在后，保证 BFS 父先子后）。"""
    folder_rows: list[tuple[Any, ...]] = []
    file_rows: list[tuple[Any, ...]] = []
    for item in children:
        iid = str(item.get("id") or "")
        if not iid:
            continue
        mime = str(item.get("mimeType") or "")
        name = str(item.get("name") or iid)
        if exclude_names and name.strip().lower() in exclude_names:
            continue
        mtime = str(item.get("modifiedTime") or "")
        rel = f"{parent_rel}/{name}" if parent_rel else name
        if mime == gdrive.FOLDER:
            folder_rows.append(
                (job_id, 0, iid, parent_id, "folder", name, name, rel, parent_rel, gdrive.FOLDER, 0, "", "", mtime, True),
            )
        else:
            caps = item.get("capabilities") if isinstance(item.get("capabilities"), dict) else {}
            kind = (
                "shortcut" if mime == "application/vnd.google-apps.shortcut"
                else "google_native" if mime in GOOGLE_EXPORT_MAP
                else "google_unsupported" if mime.startswith("application/vnd.google-apps.")
                else "file"
            )
            file_rows.append((
                job_id, 0, iid, parent_id, kind, name, _target_name_for(name, mime, kind),
                rel, parent_rel, mime, _parse_int(item.get("size"), 0),
                _norm_hash(item.get("md5Checksum")), _norm_hash(item.get("sha256Checksum")),
                mtime, caps.get("canDownload", True) is not False,
            ))
    combined = folder_rows + file_rows
    return [(r[0], start_seq + idx, *r[2:]) for idx, r in enumerate(combined)]


async def _scan_tree_incremental(
    pool: asyncpg.Pool,
    http: httpx.AsyncClient,
    src_tok: _TokenBox,
    *,
    job_id: str,
    src_folder_id: str,
    exclude_names: frozenset[str] = frozenset(),
) -> None:
    """逐目录 BFS 边扫边落库：每扫完一个目录单事务写入子项并推进断点，服务重启直接续扫不归零。"""
    async with pool.acquire() as conn:
        existing_cnt = int(await conn.fetchval("SELECT count(*) FROM gdrive_transfer_items WHERE job_id=$1", job_id) or 0)
        next_seq = int(await conn.fetchval("SELECT COALESCE(MAX(seq), 0) FROM gdrive_transfer_items WHERE job_id=$1", job_id) or 0) + 1

    visited: set[str] = set()
    if existing_cnt == 0:
        visited.add(src_folder_id)
        root_children = await _list_children_all(http, src_tok, src_folder_id)
        rows = _children_to_rows(job_id, src_folder_id, "", root_children, next_seq, exclude_names=exclude_names)
        next_seq += len(rows)
        async with pool.acquire() as conn, conn.transaction():
            if rows:
                await conn.executemany(
                    """INSERT INTO gdrive_transfer_items(
                           job_id, seq, src_id, parent_src_id, item_type, name, target_name,
                           rel_path, dir_path, mime_type, src_size, src_md5, src_sha256, src_modified_time, can_download
                       ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15)
                       ON CONFLICT (job_id, src_id) DO NOTHING""",
                    rows,
                )
            await conn.execute("UPDATE gdrive_transfer_jobs SET updated_at=now() WHERE job_id=$1", job_id)

    while True:
        async with pool.acquire() as conn:
            nxt = await conn.fetchrow(
                """SELECT src_id, rel_path FROM gdrive_transfer_items
                   WHERE job_id=$1 AND item_type='folder' AND note=''
                   ORDER BY seq ASC LIMIT 1""",
                job_id,
            )
        if nxt is None:
            break
        fid = str(nxt["src_id"])
        rel = str(nxt["rel_path"] or "")
        if fid in visited:
            async with pool.acquire() as conn, conn.transaction():
                await conn.execute(
                    "UPDATE gdrive_transfer_items SET note='scanned', updated_at=now() WHERE job_id=$1 AND src_id=$2",
                    job_id, fid,
                )
            continue
        visited.add(fid)
        children = await _list_children_all(http, src_tok, fid)
        rows = _children_to_rows(job_id, fid, rel, children, next_seq, exclude_names=exclude_names)
        next_seq += len(rows)
        async with pool.acquire() as conn, conn.transaction():
            if rows:
                await conn.executemany(
                    """INSERT INTO gdrive_transfer_items(
                           job_id, seq, src_id, parent_src_id, item_type, name, target_name,
                           rel_path, dir_path, mime_type, src_size, src_md5, src_sha256, src_modified_time, can_download
                       ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15)
                       ON CONFLICT (job_id, src_id) DO NOTHING""",
                    rows,
                )
            await conn.execute(
                "UPDATE gdrive_transfer_items SET note='scanned', updated_at=now() WHERE job_id=$1 AND src_id=$2",
                job_id, fid,
            )
            await conn.execute("UPDATE gdrive_transfer_jobs SET updated_at=now() WHERE job_id=$1", job_id)

    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(
            "UPDATE gdrive_transfer_items SET note='' WHERE job_id=$1 AND item_type='folder' AND note='scanned'",
            job_id,
        )
        await conn.execute(
            "UPDATE gdrive_transfer_jobs SET scan_complete=TRUE, status='running', updated_at=now() WHERE job_id=$1",
            job_id,
        )


async def _create_job_atomic(
    pool: asyncpg.Pool,
    *,
    job_id: str,
    src_email: str,
    dst_email: str,
    src_folder_id: str,
    dest_folder: str,
    dest_folder_id: str,
    tree: dict[str, Any] | None,
) -> None:
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(
            """INSERT INTO gdrive_transfer_jobs(
                   job_id, status, src_email, dst_email, src_folder_id, dest_folder, dest_folder_id, scan_complete
               ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8)""",
            job_id, "queued" if tree is not None else "scanning",
            src_email, dst_email, src_folder_id, dest_folder, dest_folder_id, tree is not None,
        )
        if tree is not None:
            await _insert_manifest_rows(conn, job_id, tree)


async def _update_item_atomic(
    pool: asyncpg.Pool,
    job_id: str,
    src_id: str,
    *,
    status: str,
    dst_id: str | None = None,
    dst_parent_id: str | None = None,
    dst_size: int | None = None,
    dst_md5: str | None = None,
    dst_sha256: str | None = None,
    upload_url: str | None = None,
    uploaded_bytes: int | None = None,
    verified: bool | None = None,
    note: str | None = None,
) -> None:
    """同事务更新单条清单并刷新任务 updated_at；清单行丢失时显式报错（不用 assert）。"""
    async with pool.acquire() as conn, conn.transaction():
        updated = await conn.fetchrow(
            """UPDATE gdrive_transfer_items SET
                   status=$3, dst_id=COALESCE($4, dst_id), dst_parent_id=COALESCE($5, dst_parent_id),
                   dst_size=COALESCE($6, dst_size), dst_md5=COALESCE($7, dst_md5), dst_sha256=COALESCE($8, dst_sha256),
                   upload_url=COALESCE($9, upload_url), uploaded_bytes=COALESCE($10, uploaded_bytes),
                   verified=COALESCE($11, verified), note=COALESCE($12, note), updated_at=now()
               WHERE job_id=$1 AND src_id=$2 RETURNING job_id""",
            job_id, src_id, status, dst_id, dst_parent_id, dst_size, dst_md5, dst_sha256,
            upload_url, uploaded_bytes, verified, note,
        )
        if updated is None:
            raise RuntimeError(f"gdrive_transfer_items row missing during update: {job_id}/{src_id}")
        await conn.execute("UPDATE gdrive_transfer_jobs SET updated_at = now() WHERE job_id = $1", job_id)


def _is_job_alive(job_id: str) -> bool:
    task = _TRANSFER_TASKS.get(job_id)
    return bool(task is not None and not task.done())


_ZERO_JOB_COUNTS: dict[str, int] = {
    "total_folders": 0,
    "total_files": 0,
    "total_bytes": 0,
    "processed": 0,
    "copied": 0,
    "copied_bytes": 0,
    "already_exists": 0,
    "folders_created": 0,
    "folders_reused": 0,
    "verified": 0,
    "exported_native_count": 0,
    "skipped_count": 0,
    "failed_count": 0,
}


async def _format_public_job(conn: asyncpg.Connection, row: asyncpg.Record, *, detailed: bool = True) -> dict[str, Any]:
    job_id = str(row["job_id"])
    status = str(row["status"] or "")
    # 列表摘要场景（如对话侧栏）对已取消历史任务直接跳过全表扫描，避免重复扫数万行明细拖慢首屏
    if not detailed and status == "cancelled":
        counts = dict(_ZERO_JOB_COUNTS)
    else:
        agg = await conn.fetchrow(
            """SELECT
                   COUNT(*) FILTER (WHERE item_type = 'folder')::int AS total_folders,
                   COUNT(*) FILTER (WHERE item_type <> 'folder')::int AS total_files,
                   COALESCE(SUM(src_size) FILTER (WHERE item_type <> 'folder'), 0)::bigint AS total_bytes,
                   COUNT(*) FILTER (WHERE item_type <> 'folder' AND status IN ('done','already_exists','skipped','failed'))::int AS processed,
                   COUNT(*) FILTER (WHERE item_type <> 'folder' AND status = 'done')::int AS copied,
                   COALESCE(SUM(dst_size) FILTER (WHERE item_type <> 'folder' AND status = 'done'), 0)::bigint AS copied_bytes,
                   COUNT(*) FILTER (WHERE item_type <> 'folder' AND status = 'already_exists')::int AS already_exists,
                   COUNT(*) FILTER (WHERE item_type = 'folder' AND status = 'done')::int AS folders_created,
                   COUNT(*) FILTER (WHERE item_type = 'folder' AND status = 'already_exists')::int AS folders_reused,
                   COUNT(*) FILTER (WHERE item_type <> 'folder' AND verified)::int AS verified,
                   COUNT(*) FILTER (WHERE item_type = 'google_native' AND status = 'done')::int AS exported_native_count,
                   COUNT(*) FILTER (WHERE item_type <> 'folder' AND status = 'skipped')::int AS skipped_count,
                   COUNT(*) FILTER (WHERE item_type <> 'folder' AND status = 'failed')::int AS failed_count
               FROM gdrive_transfer_items WHERE job_id = $1""",
            job_id,
        )
        counts = {k: int(agg[k] or 0) for k in agg.keys()} if agg else dict(_ZERO_JOB_COUNTS)
    exported_rows: list[Any] = []
    skipped_rows: list[Any] = []
    failed_rows: list[Any] = []
    top_summary: list[dict[str, Any]] = []
    cache_noise_files = 0
    if detailed:
        exported_rows = await conn.fetch(
            "SELECT rel_path, target_name FROM gdrive_transfer_items WHERE job_id=$1 AND item_type='google_native' AND status='done' ORDER BY seq ASC LIMIT 20",
            job_id,
        ) if counts.get("exported_native_count", 0) else []
        skipped_rows = await conn.fetch(
            "SELECT rel_path, note FROM gdrive_transfer_items WHERE job_id=$1 AND item_type<>'folder' AND status='skipped' ORDER BY seq ASC LIMIT 30",
            job_id,
        ) if counts.get("skipped_count", 0) else []
        failed_rows = await conn.fetch(
            "SELECT rel_path, note FROM gdrive_transfer_items WHERE job_id=$1 AND status='failed' ORDER BY seq ASC LIMIT 20",
            job_id,
        ) if counts.get("failed_count", 0) else []
        top_rows = await conn.fetch(
            """SELECT CASE WHEN position('/' IN rel_path) > 0 THEN split_part(rel_path, '/', 1)
                           WHEN item_type = 'folder' THEN rel_path
                           ELSE '(root)' END AS name,
                      COUNT(*) FILTER (WHERE item_type = 'folder')::int AS folders,
                      COUNT(*) FILTER (WHERE item_type <> 'folder')::int AS files,
                      COALESCE(SUM(src_size) FILTER (WHERE item_type <> 'folder'), 0)::bigint AS bytes,
                      COUNT(*) FILTER (WHERE item_type <> 'folder' AND status IN ('done','already_exists'))::int AS files_done
               FROM gdrive_transfer_items WHERE job_id=$1
               GROUP BY 1 ORDER BY bytes DESC, files DESC LIMIT 10""",
            job_id,
        )
        cache_noise_files = int(await conn.fetchval(
            """SELECT COUNT(*)::int FROM gdrive_transfer_items
               WHERE job_id=$1 AND item_type <> 'folder'
                 AND (rel_path ILIKE '%/uv-cache/%' OR rel_path ILIKE 'uv-cache/%'
                      OR rel_path ILIKE '%/venv/%' OR rel_path ILIKE 'venv/%'
                      OR rel_path ILIKE '%/.venv/%' OR rel_path ILIKE '.venv/%'
                      OR rel_path ILIKE '%/__pycache__/%' OR rel_path ILIKE '__pycache__/%'
                      OR rel_path ILIKE '%/node_modules/%' OR rel_path ILIKE 'node_modules/%')""",
            job_id,
        ) or 0)
        top_summary = [
            {"name": str(r["name"]), "folders": int(r["folders"]), "files": int(r["files"]), "bytes": int(r["bytes"]), "files_done": int(r["files_done"])}
            for r in top_rows
        ]
    out: dict[str, Any] = {
        "ok": row["status"] != "error",
        "job_id": job_id,
        "status": row["status"],
        "alive": _is_job_alive(job_id),
        "src_email": row["src_email"],
        "dst_email": row["dst_email"],
        "src_folder_id": row["src_folder_id"],
        "dest_folder": row["dest_folder"],
        "dest_folder_id": row["dest_folder_id"],
        "scan_complete": bool(row["scan_complete"]),
        **counts,
        "top_folders_summary": top_summary,
        "cache_noise_files": cache_noise_files,
        "exported_native_sample": [{"path": r["rel_path"], "exported_as": r["target_name"]} for r in exported_rows],
        "skipped": [{"path": r["rel_path"], "reason": r["note"]} for r in skipped_rows],
        "failed": [{"path": r["rel_path"], "error": r["note"]} for r in failed_rows],
        "error": row["error"] or "",
        "started_at": row["started_at"].isoformat() if row["started_at"] else "",
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] else "",
        "finished_at": row["finished_at"].isoformat() if row["finished_at"] else "",
        "source_untouched": True,
    }
    if cache_noise_files >= 100:
        out["cache_noise_hint"] = f"检测到 {cache_noise_files} 个缓存垃圾文件（uv-cache/venv/__pycache__/node_modules），建议用 op='cancel' 停掉并传 exclude_names 或按子目录迁移。"
    return out


async def _load_public_job(conn: asyncpg.Connection, job_id: str) -> dict[str, Any] | None:
    row = await conn.fetchrow("SELECT * FROM gdrive_transfer_jobs WHERE job_id = $1", job_id)
    return await _format_public_job(conn, row, detailed=True) if row is not None else None


async def list_transfer_jobs(conn: asyncpg.Connection, limit: int = 10) -> list[dict[str, Any]]:
    """从 Postgres 实时汇总最近的谷歌云盘转存任务（带实时协程存活标记 alive；列表仅算轻量计数，详细样例走 transfer_status）。"""
    rows = await conn.fetch(
        "SELECT * FROM gdrive_transfer_jobs ORDER BY updated_at DESC, started_at DESC LIMIT $1",
        max(1, int(limit)),
    )
    return [await _format_public_job(conn, r, detailed=False) for r in rows]


# ---------- 内容匹配、流式 Resumable Upload 与严格三方校验 ----------

def _content_matches(*, expected_size: int, expected_md5: str, expected_sha256: str, dst_file: dict[str, Any]) -> bool:
    dst_size = _parse_int(dst_file.get("size"), -1)
    if dst_size != expected_size:
        return False
    dst_md5, dst_sha256 = _norm_hash(dst_file.get("md5Checksum")), _norm_hash(dst_file.get("sha256Checksum"))
    if expected_size == 0:
        return (not (expected_md5 and dst_md5 and dst_md5 != expected_md5)) and (
            not (expected_sha256 and dst_sha256 and dst_sha256 != expected_sha256)
        )
    checked = False
    if expected_sha256 and dst_sha256:
        if dst_sha256 != expected_sha256:
            return False
        checked = True
    if expected_md5 and dst_md5:
        if dst_md5 != expected_md5:
            return False
        checked = True
    return checked or (not expected_md5 and not expected_sha256)


async def _resolve_dest_root(
    http: httpx.AsyncClient,
    dst_tok: _TokenBox,
    *,
    dest_folder: str,
    dest_folder_id: str,
    create_if_missing: bool = True,
) -> tuple[str, str]:
    """统一解析目标根目录：支持按 dest_folder_id 或根目录名复用现有目录，create_if_missing=False 时只读不新建。"""
    if dest_folder_id:
        r = await _drive_request(
            http, dst_tok, "GET", f"{gdrive.API}/files/{dest_folder_id}",
            params={"fields": "id,name,mimeType,trashed"}, allow_404_410=not create_if_missing,
        )
        if r.status_code in (404, 410):
            return "", ""
        meta = r.json()
        if meta.get("trashed") is True or meta.get("mimeType") != gdrive.FOLDER:
            if create_if_missing:
                raise gdrive.DriveError(f"目标文件夹 {dest_folder_id} 不存在或不是文件夹")
            return "", ""
        return str(meta["id"]), str(meta.get("name") or dest_folder or dest_folder_id)
    for existing in await _list_children_all(http, dst_tok, "root", folders_only=True):
        if str(existing.get("name") or "") == dest_folder:
            return str(existing["id"]), dest_folder
    if not create_if_missing:
        return "", ""
    j = (await _drive_request(
        http, dst_tok, "POST", f"{gdrive.API}/files", params={"fields": "id,name,mimeType"},
        json_body={"name": dest_folder, "mimeType": gdrive.FOLDER, "parents": ["root"]},
    )).json()
    return str(j["id"]), str(j.get("name") or dest_folder)


async def _query_resumable_session(
    http: httpx.AsyncClient, dst_tok: _TokenBox, upload_url: str, *, expected_total: int,
) -> tuple[str, int, dict[str, Any] | None]:
    r = await _drive_request(
        http, dst_tok, "PUT", upload_url,
        headers={"Content-Range": f"bytes */{expected_total if expected_total > 0 else '*'}", "Content-Length": "0"},
        content=b"", ok_statuses=(200, 201, 308), allow_404_410=True,
    )
    if r.status_code in (200, 201):
        return "done", expected_total, r.json()
    if r.status_code in (404, 410):
        return "expired", 0, None
    rng = r.headers.get("range") or r.headers.get("Range") or ""
    committed = _parse_range_committed(rng, allow_empty_zero=True)
    return "resume", int(committed or 0), None


async def _init_resumable_session(
    http: httpx.AsyncClient,
    dst_tok: _TokenBox,
    *,
    parent_id: str,
    existing_dst_id: str,
    name: str,
    mime_type: str,
    expected_total: int,
    props: dict[str, str],
) -> str:
    safe_mime = mime_type or "application/octet-stream"
    headers = {"Content-Type": "application/json; charset=UTF-8", "X-Upload-Content-Type": safe_mime}
    if expected_total > 0:
        headers["X-Upload-Content-Length"] = str(expected_total)
    method, url = (
        ("PATCH", f"{gdrive.UPLOAD_API}/files/{existing_dst_id}")
        if existing_dst_id else ("POST", f"{gdrive.UPLOAD_API}/files")
    )
    body: dict[str, Any] = {"name": name, "mimeType": safe_mime, "appProperties": props}
    if not existing_dst_id:
        body["parents"] = [parent_id]
    r = await _drive_request(
        http, dst_tok, method, url, params={"uploadType": "resumable", "fields": UPLOAD_FIELDS},
        headers=headers, json_body=body, timeout=60.0,
    )
    upload_url = r.headers.get("location") or r.headers.get("Location") or ""
    if not upload_url:
        raise gdrive.DriveError("Google 没返回断点上传地址")
    return upload_url


async def _write_empty_file(
    http: httpx.AsyncClient,
    dst_tok: _TokenBox,
    *,
    parent_id: str,
    existing_dst_id: str,
    name: str,
    mime_type: str,
    props: dict[str, str],
) -> dict[str, Any]:
    """创建或重写 0 字节文件：无论新建还是 PATCH 重写，均写入 appProperties 源身份标记。"""
    safe_mime = mime_type or "application/octet-stream"
    if existing_dst_id:
        boundary = f"hkdrv_{secrets.token_hex(12)}"
        meta_b = json.dumps({"name": name, "mimeType": safe_mime, "appProperties": props}, ensure_ascii=False).encode("utf-8")
        body = (
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode("ascii")
            + meta_b + f"\r\n--{boundary}\r\nContent-Type: {safe_mime}\r\n\r\n\r\n--{boundary}--\r\n".encode("ascii")
        )
        return (await _drive_request(
            http, dst_tok, "PATCH", f"{gdrive.UPLOAD_API}/files/{existing_dst_id}",
            params={"uploadType": "multipart", "fields": UPLOAD_FIELDS},
            headers={"Content-Type": f"multipart/related; boundary={boundary}"}, content=body,
        )).json()
    return (await _drive_request(
        http, dst_tok, "POST", f"{gdrive.API}/files", params={"fields": UPLOAD_FIELDS},
        json_body={"name": name, "parents": [parent_id], "mimeType": safe_mime, "appProperties": props},
    )).json()


def _verify_upload_result(
    *,
    item: dict[str, Any],
    dst_meta: dict[str, Any],
    transferred_total: int,
    stream_md5: str | None,
    stream_sha256: str | None,
) -> tuple[int, str, str]:
    dst_id = str(dst_meta.get("id") or item.get("dst_id") or "")
    src_size = int(item["src_size"] or 0)
    src_md5, src_sha = _norm_hash(item.get("src_md5")), _norm_hash(item.get("src_sha256"))
    dst_size = _parse_int(dst_meta.get("size"), -1)
    dst_md5, dst_sha = _norm_hash(dst_meta.get("md5Checksum")), _norm_hash(dst_meta.get("sha256Checksum"))
    if item["item_type"] == "file" and src_size > 0 and transferred_total != src_size:
        raise _ChecksumMismatchError(f"内容校验失败：字节数不匹配（源 {src_size}B != 传输 {transferred_total}B）", dst_id)
    if dst_size >= 0 and dst_size != transferred_total:
        raise _ChecksumMismatchError(f"内容校验失败：目标字节数不匹配（传输 {transferred_total}B != 目标 {dst_size}B）", dst_id)
    if stream_md5 is not None and stream_sha256 is not None:
        if item["item_type"] == "file":
            if src_md5 and stream_md5 != src_md5:
                raise _ChecksumMismatchError("内容校验失败：源下载流 MD5 与源元数据不一致", dst_id)
            if src_sha and stream_sha256 != src_sha:
                raise _ChecksumMismatchError("内容校验失败：源下载流 SHA-256 与源元数据不一致", dst_id)
        if dst_md5 and dst_md5 != stream_md5:
            raise _ChecksumMismatchError("内容校验失败：目标返回 MD5 与上传流不一致", dst_id)
        if dst_sha and dst_sha != stream_sha256:
            raise _ChecksumMismatchError("内容校验失败：目标返回 SHA-256 与上传流不一致", dst_id)
        return (dst_size if dst_size >= 0 else transferred_total), (dst_md5 or stream_md5), (dst_sha or stream_sha256)
    hash_ok = False
    if src_sha and dst_sha:
        if dst_sha != src_sha:
            raise _ChecksumMismatchError("内容校验失败：断点续传后目标 SHA-256 与源不一致", dst_id)
        hash_ok = True
    if src_md5 and dst_md5:
        if dst_md5 != src_md5:
            raise _ChecksumMismatchError("内容校验失败：断点续传后目标 MD5 与源不一致", dst_id)
        hash_ok = True
    if not hash_ok and transferred_total > 0:
        raise _ChecksumMismatchError("内容校验失败：断点续传缺少可比对的源/目标内容哈希", dst_id)
    return (dst_size if dst_size >= 0 else transferred_total), (dst_md5 or src_md5), (dst_sha or src_sha)


async def _upload_resumable_chunks(
    pool: asyncpg.Pool,
    http: httpx.AsyncClient,
    dst_tok: _TokenBox,
    *,
    job_id: str,
    src_id: str,
    dst_parent_id: str,
    upload_url: str,
    safe_mime: str,
    expected_total: int,
    start_offset: int,
    chunks_iter: Any,
    md5_h: Any,
    sha256_h: Any,
) -> tuple[dict[str, Any], int]:
    """流式分块 PUT 引擎（O(chunk_size) 内存；308 部分确认留尾；5xx/中断先查服务端已确认偏移再对齐续发）。"""
    chunk_size = int(RESUMABLE_CHUNK_BYTES)
    offset, buf, stalls = start_offset, bytearray(), 0

    async def _realign_after_transient(block_len: int, cause: str) -> tuple[dict[str, Any] | None, int]:
        q_state, q_offset, q_meta = await _query_resumable_session(
            http, dst_tok, upload_url, expected_total=expected_total,
        )
        if q_state == "done" and q_meta is not None:
            return q_meta, block_len
        if q_state == "expired":
            raise gdrive.DriveError(f"断点上传会话在 {cause} 后已失效")
        accepted = q_offset - offset
        if accepted < 0 or accepted > block_len:
            raise gdrive.DriveError(
                f"断点上传 {cause} 查询偏移异常：期望 [{offset}, {offset + block_len}]，服务端返回 {q_offset}"
            )
        return None, accepted

    async def _send_part(block: bytes, total_hint: str) -> tuple[dict[str, Any] | None, int]:
        last_exc: Exception | None = None
        for attempt in range(RETRY_ATTEMPTS):
            try:
                up_r = await _drive_request(
                    http, dst_tok, "PUT", upload_url,
                    headers={
                        "Content-Type": safe_mime,
                        "Content-Length": str(len(block)),
                        "Content-Range": f"bytes {offset}-{offset + len(block) - 1}/{total_hint}",
                    },
                    content=block, timeout=180.0,
                    ok_statuses=(200, 201, 308, 429, 500, 502, 503, 504),
                    retry_transient=False,
                )
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt + 1 >= RETRY_ATTEMPTS:
                    raise gdrive.DriveError(f"断点上传网络中断：{type(exc).__name__}") from exc
                await asyncio.sleep(RETRY_BACKOFF_BASE * (2 ** attempt))
                done_meta, accepted = await _realign_after_transient(len(block), type(exc).__name__)
                if done_meta is not None or accepted > 0:
                    return done_meta, accepted
                continue

            if up_r.status_code in (200, 201):
                return up_r.json(), len(block)

            if up_r.status_code in (429, 500, 502, 503, 504):
                if attempt + 1 >= RETRY_ATTEMPTS:
                    raise gdrive._api_error(up_r)  # noqa: SLF001
                await asyncio.sleep(RETRY_BACKOFF_BASE * (2 ** attempt))
                done_meta, accepted = await _realign_after_transient(len(block), f"HTTP {up_r.status_code}")
                if done_meta is not None or accepted > 0:
                    return done_meta, accepted
                continue

            rng = up_r.headers.get("range") or up_r.headers.get("Range") or ""
            committed = _parse_range_committed(rng, allow_empty_zero=(offset == 0))
            if committed is None:
                raise gdrive.DriveError(f"断点上传 308 响应缺少 Range 头（当前偏移 {offset}）")
            accepted = committed - offset
            if accepted < 0 or accepted > len(block):
                raise gdrive.DriveError(
                    f"断点上传偏移异常：期望 [{offset}, {offset + len(block)}]，服务端返回 {committed}"
                )
            return None, accepted
        raise gdrive.DriveError("断点上传重试后仍失败") from last_exc

    async def _step(block: bytes, total_hint: str) -> dict[str, Any] | None:
        nonlocal offset, stalls
        done_meta, accepted = await _send_part(block, total_hint)
        if done_meta is not None:
            del buf[:len(block)]
            offset += len(block)
            return done_meta
        if accepted == 0:
            stalls += 1
            if stalls >= RETRY_ATTEMPTS:
                raise gdrive.DriveError("断点上传连续未确认任何字节")
            return None
        stalls = 0
        del buf[:accepted]
        offset += accepted
        await _update_item_atomic(
            pool, job_id, src_id, status="uploading", dst_parent_id=dst_parent_id,
            upload_url=upload_url, uploaded_bytes=offset,
        )
        return None

    async for piece in chunks_iter:
        if not piece:
            continue
        if md5_h is not None and sha256_h is not None:
            md5_h.update(piece)
            sha256_h.update(piece)
        buf.extend(piece)
        while len(buf) > chunk_size:
            done_meta = await _step(bytes(buf[:chunk_size]), str(expected_total) if expected_total > 0 else "*")
            if done_meta is not None:
                return done_meta, offset

    while buf:
        block = bytes(buf[:chunk_size])
        total_hint = str(offset + len(buf)) if len(buf) <= chunk_size else (str(expected_total) if expected_total > 0 else "*")
        done_meta = await _step(block, total_hint)
        if done_meta is not None:
            return done_meta, offset
    return {}, offset


async def _stream_copy_binary(
    pool: asyncpg.Pool,
    http: httpx.AsyncClient,
    src_tok: _TokenBox,
    dst_tok: _TokenBox,
    *,
    job_id: str,
    src_email: str,
    item: dict[str, Any],
    dst_parent_id: str,
    existing_dst_id: str,
) -> dict[str, Any]:
    src_id, target_name = item["src_id"], item["target_name"]
    safe_mime, expected_total = item["mime_type"] or "application/octet-stream", int(item["src_size"] or 0)
    props = _src_props(src_id, src_email)
    if expected_total == 0:
        dst_meta = await _write_empty_file(
            http, dst_tok, parent_id=dst_parent_id, existing_dst_id=existing_dst_id,
            name=target_name, mime_type=safe_mime, props=props,
        )
        sz, md5_s, sha_s = _verify_upload_result(
            item=item, dst_meta=dst_meta, transferred_total=0, stream_md5=EMPTY_MD5, stream_sha256=EMPTY_SHA256,
        )
        return {"id": str(dst_meta.get("id") or existing_dst_id), "size": sz, "md5": md5_s, "sha256": sha_s}

    upload_url, resume_offset = str(item.get("upload_url") or ""), 0
    if upload_url:
        q_state, q_offset, q_meta = await _query_resumable_session(http, dst_tok, upload_url, expected_total=expected_total)
        if q_state == "done" and q_meta is not None:
            sz, md5_s, sha_s = _verify_upload_result(
                item=item, dst_meta=q_meta, transferred_total=_parse_int(q_meta.get("size"), expected_total),
                stream_md5=None, stream_sha256=None,
            )
            return {"id": str(q_meta.get("id") or existing_dst_id), "size": sz, "md5": md5_s, "sha256": sha_s}
        if q_state == "resume" and (q_offset == 0 or item.get("src_md5") or item.get("src_sha256")):
            resume_offset = q_offset
        else:
            upload_url = ""

    if not upload_url:
        upload_url = await _init_resumable_session(
            http, dst_tok, parent_id=dst_parent_id, existing_dst_id=existing_dst_id,
            name=target_name, mime_type=safe_mime, expected_total=expected_total, props=props,
        )
        await _update_item_atomic(
            pool, job_id, src_id, status="uploading", dst_parent_id=dst_parent_id,
            upload_url=upload_url, uploaded_bytes=0,
        )

    read_step = min(STREAM_READ_BYTES, int(RESUMABLE_CHUNK_BYTES))
    md5_h = hashlib.md5() if resume_offset == 0 else None
    sha256_h = hashlib.sha256() if resume_offset == 0 else None
    refreshed, attempt = False, 0
    dst_meta: dict[str, Any] = {}
    total_sent = 0
    while True:
        tok_s = await src_tok.get(force_refresh=refreshed)
        hdrs = {"Authorization": f"Bearer {tok_s}", **({"Range": f"bytes={resume_offset}-"} if resume_offset > 0 else {})}
        try:
            async with http.stream("GET", f"{gdrive.API}/files/{src_id}", params={"alt": "media"}, headers=hdrs, timeout=180.0) as resp:
                if resp.status_code == 401 and not refreshed:
                    refreshed = True
                    continue
                if resp.status_code in (429, 500, 502, 503, 504):
                    await resp.aread()
                    if attempt + 1 < RETRY_ATTEMPTS:
                        await asyncio.sleep(RETRY_BACKOFF_BASE * (2 ** attempt))
                        attempt += 1
                        continue
                    raise gdrive._api_error(resp)  # noqa: SLF001
                if resp.status_code >= 400:
                    await resp.aread()
                    raise gdrive._api_error(resp)  # noqa: SLF001
                if resume_offset > 0 and resp.status_code == 206:
                    _verify_download_206_range(resp, resume_offset)

                async def _sliced():
                    skip = resume_offset if (resume_offset > 0 and resp.status_code == 200) else 0
                    async for piece in resp.aiter_bytes(chunk_size=read_step):
                        if skip > 0:
                            if len(piece) <= skip:
                                skip -= len(piece)
                                continue
                            piece, skip = piece[skip:], 0
                        yield piece

                dst_meta, total_sent = await _upload_resumable_chunks(
                    pool, http, dst_tok, job_id=job_id, src_id=src_id, dst_parent_id=dst_parent_id,
                    upload_url=upload_url, safe_mime=safe_mime, expected_total=expected_total,
                    start_offset=resume_offset, chunks_iter=_sliced(), md5_h=md5_h, sha256_h=sha256_h,
                )
                if not dst_meta:
                    raise gdrive.DriveError("源流提前结束，未收到剩余字节")
            break
        except httpx.HTTPError as exc:
            if attempt + 1 >= RETRY_ATTEMPTS:
                raise gdrive.DriveError(f"源下载网络中断：{type(exc).__name__}") from exc
            await asyncio.sleep(RETRY_BACKOFF_BASE * (2 ** attempt))
            attempt += 1
            q_state, q_offset, q_meta = await _query_resumable_session(
                http, dst_tok, upload_url, expected_total=expected_total,
            )
            if q_state == "done" and q_meta is not None:
                dst_meta, total_sent = q_meta, _parse_int(q_meta.get("size"), expected_total)
                break
            if q_state == "expired":
                raise gdrive.DriveError("源下载中断后上传会话已失效") from exc
            resume_offset = q_offset
            md5_h = hashlib.md5() if resume_offset == 0 else None
            sha256_h = hashlib.sha256() if resume_offset == 0 else None

    sz, md5_s, sha_s = _verify_upload_result(
        item=item, dst_meta=dst_meta, transferred_total=total_sent,
        stream_md5=md5_h.hexdigest() if md5_h is not None else None,
        stream_sha256=sha256_h.hexdigest() if sha256_h is not None else None,
    )
    return {"id": str(dst_meta.get("id") or existing_dst_id), "size": sz, "md5": md5_s, "sha256": sha_s}


async def _export_and_sync_google_native(
    pool: asyncpg.Pool,
    http: httpx.AsyncClient,
    src_tok: _TokenBox,
    dst_tok: _TokenBox,
    *,
    job_id: str,
    src_email: str,
    item: dict[str, Any],
    dst_parent_id: str,
    bound_exact: dict[str, Any] | None,
    legacy_candidates: list[dict[str, Any]],
    claimed_files: set[str],
) -> tuple[str, dict[str, Any]]:
    """Google 原生文档导出与严格内容校验：绝不凭同名非空跳过，必须比对真实导出字节与 MD5/SHA-256。"""
    src_id, target_name = item["src_id"], item["target_name"]
    exp_mime, _ = GOOGLE_EXPORT_MAP[item["mime_type"]]
    src_mtime = str(item.get("src_modified_time") or "")
    if bound_exact is not None:
        prev_md5, prev_sha, prev_sz = _norm_hash(item.get("dst_md5")), _norm_hash(item.get("dst_sha256")), int(item.get("dst_size") or 0)
        mtime_ok = (not src_mtime) or (_app_props(bound_exact).get(APP_PROP_SRC_MTIME, "") == src_mtime)
        if mtime_ok and (prev_md5 or prev_sha) and _content_matches(
            expected_size=prev_sz, expected_md5=prev_md5, expected_sha256=prev_sha, dst_file=bound_exact,
        ):
            keep = item["status"] == "done" and item["dst_id"] == str(bound_exact["id"])
            return ("done" if keep else "already_exists"), {
                "id": str(bound_exact["id"]),
                "size": _parse_int(bound_exact.get("size"), prev_sz),
                "md5": _norm_hash(bound_exact.get("md5Checksum")) or prev_md5,
                "sha256": _norm_hash(bound_exact.get("sha256Checksum")) or prev_sha,
            }

    md5_h, sha256_h, exp_size = hashlib.md5(), hashlib.sha256(), 0
    step = min(STREAM_READ_BYTES, int(RESUMABLE_CHUNK_BYTES))
    with tempfile.SpooledTemporaryFile(max_size=RESUMABLE_CHUNK_BYTES) as spool:
        refreshed, attempt = False, 0
        while True:
            md5_h, sha256_h, exp_size = hashlib.md5(), hashlib.sha256(), 0
            spool.seek(0)
            spool.truncate(0)
            tok_s = await src_tok.get(force_refresh=refreshed)
            try:
                async with http.stream(
                    "GET", f"{gdrive.API}/files/{src_id}/export",
                    params={"mimeType": exp_mime}, headers={"Authorization": f"Bearer {tok_s}"}, timeout=180.0,
                ) as resp:
                    if resp.status_code == 401 and not refreshed:
                        refreshed = True
                        continue
                    if resp.status_code in (429, 500, 502, 503, 504):
                        await resp.aread()
                        if attempt + 1 < RETRY_ATTEMPTS:
                            await asyncio.sleep(RETRY_BACKOFF_BASE * (2 ** attempt))
                            attempt += 1
                            continue
                        raise gdrive._api_error(resp)  # noqa: SLF001
                    if resp.status_code >= 400:
                        await resp.aread()
                        raise gdrive._api_error(resp)  # noqa: SLF001
                    async for piece in resp.aiter_bytes(chunk_size=step):
                        if piece:
                            md5_h.update(piece)
                            sha256_h.update(piece)
                            spool.write(piece)
                            exp_size += len(piece)
                break
            except httpx.HTTPError as exc:
                if attempt + 1 >= RETRY_ATTEMPTS:
                    raise gdrive.DriveError(f"源导出网络中断：{type(exc).__name__}") from exc
                await asyncio.sleep(RETRY_BACKOFF_BASE * (2 ** attempt))
                attempt += 1

        exp_md5, exp_sha256 = md5_h.hexdigest(), sha256_h.hexdigest()
        if bound_exact is not None and _content_matches(
            expected_size=exp_size, expected_md5=exp_md5, expected_sha256=exp_sha256, dst_file=bound_exact,
        ):
            keep = item["status"] == "done" and item["dst_id"] == str(bound_exact["id"])
            return ("done" if keep else "already_exists"), {
                "id": str(bound_exact["id"]), "size": exp_size, "md5": exp_md5, "sha256": exp_sha256,
            }
        if bound_exact is None:
            for cand in legacy_candidates:
                cid = str(cand["id"])
                if cid not in claimed_files and _content_matches(
                    expected_size=exp_size, expected_md5=exp_md5, expected_sha256=exp_sha256, dst_file=cand,
                ):
                    claimed_files.add(cid)
                    return "already_exists", {"id": cid, "size": exp_size, "md5": exp_md5, "sha256": exp_sha256}

        existing_dst_id = str(bound_exact["id"]) if bound_exact is not None else str(item.get("dst_id") or "")
        props = _src_props(src_id, src_email, src_mtime)
        if exp_size == 0:
            dst_meta = await _write_empty_file(
                http, dst_tok, parent_id=dst_parent_id, existing_dst_id=existing_dst_id,
                name=target_name, mime_type=exp_mime, props=props,
            )
            total_sent = 0
        else:
            upload_url = await _init_resumable_session(
                http, dst_tok, parent_id=dst_parent_id, existing_dst_id=existing_dst_id,
                name=target_name, mime_type=exp_mime, expected_total=exp_size, props=props,
            )
            spool.seek(0)

            async def _spool_iter():
                while (blk := spool.read(step)):
                    yield blk

            dst_meta, total_sent = await _upload_resumable_chunks(
                pool, http, dst_tok, job_id=job_id, src_id=src_id, dst_parent_id=dst_parent_id,
                upload_url=upload_url, safe_mime=exp_mime, expected_total=exp_size,
                start_offset=0, chunks_iter=_spool_iter(), md5_h=None, sha256_h=None,
            )

    sz, md5_s, sha_s = _verify_upload_result(
        item=item, dst_meta=dst_meta, transferred_total=total_sent, stream_md5=exp_md5, stream_sha256=exp_sha256,
    )
    return "done", {"id": str(dst_meta.get("id") or existing_dst_id), "size": sz, "md5": md5_s, "sha256": sha_s}


# ---------- 核心执行器与生命周期恢复 ----------

def _bind_exact_by_parent(
    group: list[dict[str, Any]], dst_kids: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], set[str]]:
    by_id = {str(k["id"]): k for k in dst_kids if k.get("id")}
    by_prop = {_app_props(k)[APP_PROP_SRC_ID]: k for k in dst_kids if APP_PROP_SRC_ID in _app_props(k)}
    exact: dict[str, dict[str, Any]] = {}
    claimed: set[str] = set()
    for it in group:
        sid = str(it["src_id"])
        rec_id = str(it.get("dst_id") or "")
        hit = (by_id.get(rec_id) if rec_id else None) or by_prop.get(sid)
        if hit is not None and str(hit["id"]) not in claimed:
            exact[sid] = hit
            claimed.add(str(hit["id"]))
    return exact, claimed


async def _run_job(st: Any, job_id: str) -> None:
    pool: asyncpg.Pool = st.pool
    async with pool.acquire() as conn:
        job = await conn.fetchrow("SELECT * FROM gdrive_transfer_jobs WHERE job_id = $1", job_id)
    if job is None:
        return
    src_email, dst_email = str(job["src_email"]), str(job["dst_email"])
    src_folder_id = str(job["src_folder_id"] or "root")
    dest_folder = str(job["dest_folder"])
    dest_folder_id = str(job["dest_folder_id"] or "")
    scan_complete = bool(job["scan_complete"])

    try:
        async with pool.acquire() as conn, conn.transaction():
            await conn.execute(
                "UPDATE gdrive_transfer_jobs SET status=$2, error='', finished_at=NULL, updated_at=now() WHERE job_id=$1",
                job_id, "running" if scan_complete else "scanning",
            )

        async with _google_http(st) as http:
            src_tok, dst_tok = _TokenBox(st, http, src_email), _TokenBox(st, http, dst_email)
            dest_root_id, dest_root_name = await _resolve_dest_root(
                http, dst_tok, dest_folder=dest_folder, dest_folder_id=dest_folder_id,
            )
            async with pool.acquire() as conn, conn.transaction():
                await conn.execute(
                    "UPDATE gdrive_transfer_jobs SET dest_folder_id=$2, dest_folder=$3, updated_at=now() WHERE job_id=$1",
                    job_id, dest_root_id, dest_root_name,
                )

            if not scan_complete:
                await _scan_tree_incremental(
                    pool, http, src_tok, job_id=job_id, src_folder_id=src_folder_id,
                    exclude_names=_JOB_EXCLUDES.get(job_id, frozenset()),
                )

            async with pool.acquire() as conn:
                rows = [
                    dict(r) for r in await conn.fetch(
                        "SELECT * FROM gdrive_transfer_items WHERE job_id=$1 ORDER BY seq ASC", job_id,
                    )
                ]

            folder_items = [r for r in rows if r["item_type"] == "folder"]
            file_items = [r for r in rows if r["item_type"] != "folder"]
            dir_map: dict[str, str] = {src_folder_id: dest_root_id}
            dst_folders_cache: dict[str, list[dict[str, Any]]] = {}
            dst_files_cache: dict[str, list[dict[str, Any]]] = {}

            # 重启恢复优化：先把库里已经 done / already_exists 且有 dst_id 的目录直接载入 dir_map，
            # 绝不对已建好的目录重复发 GET 请求重扫（彻底消除重启重扫 8,500 目录死循环）。
            claimed_by_parent: dict[str, set[str]] = {}
            pending_folder_items: list[dict[str, Any]] = []
            for it in folder_items:
                sid, did = str(it["src_id"]), str(it.get("dst_id") or "")
                pid = str(it["parent_src_id"])
                if it["status"] in ("done", "already_exists") and did:
                    dir_map[sid] = did
                    claimed_by_parent.setdefault(pid, set()).add(did)
                else:
                    pending_folder_items.append(it)

            # Pass 1：仅同步尚未完成的文件夹（BFS 序保证父目录先于子目录）
            folder_groups: list[tuple[str, list[dict[str, Any]]]] = []
            for it in pending_folder_items:
                pid = str(it["parent_src_id"])
                if folder_groups and folder_groups[-1][0] == pid:
                    folder_groups[-1][1].append(it)
                else:
                    folder_groups.append((pid, [it]))

            for parent_src_id, group in folder_groups:
                dst_parent_id = dir_map.get(parent_src_id)
                if not dst_parent_id:
                    for it in group:
                        await _update_item_atomic(pool, job_id, it["src_id"], status="failed", note="父目录未就绪")
                    continue
                if dst_parent_id not in dst_folders_cache:
                    dst_folders_cache[dst_parent_id] = await _list_children_all(
                        http, dst_tok, dst_parent_id, folders_only=True,
                    )
                dst_kids = dst_folders_cache[dst_parent_id]
                exact_map, claimed_dirs = _bind_exact_by_parent(group, dst_kids)
                claimed_dirs.update(claimed_by_parent.get(parent_src_id, set()))

                for it in group:
                    sid = str(it["src_id"])
                    try:
                        matched = exact_map.get(sid)
                        if matched is None:
                            for cand in dst_kids:
                                cid = str(cand["id"])
                                if (
                                    cid not in claimed_dirs
                                    and APP_PROP_SRC_ID not in _app_props(cand)
                                    and str(cand.get("name") or "") == it["target_name"]
                                ):
                                    matched = cand
                                    claimed_dirs.add(cid)
                                    break
                        if matched is not None:
                            did = str(matched["id"])
                            dir_map[sid] = did
                            keep_done = it["status"] == "done" and it["dst_id"] == did
                            await _update_item_atomic(
                                pool, job_id, sid, status=("done" if keep_done else "already_exists"),
                                dst_id=did, dst_parent_id=dst_parent_id, note="",
                            )
                        else:
                            created = (await _drive_request(
                                http, dst_tok, "POST", f"{gdrive.API}/files",
                                params={"fields": "id,name,mimeType,appProperties"},
                                json_body={
                                    "name": it["target_name"],
                                    "mimeType": gdrive.FOLDER,
                                    "parents": [dst_parent_id],
                                    "appProperties": _src_props(sid, src_email),
                                },
                            )).json()
                            did = str(created["id"])
                            dst_kids.append(created)
                            claimed_dirs.add(did)
                            dir_map[sid] = did
                            await _update_item_atomic(
                                pool, job_id, sid, status="done", dst_id=did, dst_parent_id=dst_parent_id, note="",
                            )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        await _update_item_atomic(
                            pool, job_id, sid, status="failed", dst_parent_id=dst_parent_id, note=str(exc)[:240],
                        )

            # Pass 2：按父目录分组同步全部文件（跳过已全部完成的目录；待传普通文件有界并发）
            file_groups: dict[str, list[dict[str, Any]]] = {}
            for it in file_items:
                file_groups.setdefault(str(it["parent_src_id"]), []).append(it)
            sem = asyncio.Semaphore(max(1, int(TRANSFER_CONCURRENCY)))

            async def _upload_one_binary(it: dict[str, Any], dst_parent_id: str, existing_dst_id: str) -> None:
                sid = str(it["src_id"])
                async with sem:
                    try:
                        meta = await _stream_copy_binary(
                            pool, http, src_tok, dst_tok, job_id=job_id, src_email=src_email,
                            item=it, dst_parent_id=dst_parent_id, existing_dst_id=existing_dst_id,
                        )
                        await _update_item_atomic(
                            pool, job_id, sid, status="done", dst_id=meta["id"],
                            dst_parent_id=dst_parent_id, dst_size=meta["size"],
                            dst_md5=meta["md5"], dst_sha256=meta["sha256"],
                            upload_url="", uploaded_bytes=meta["size"], verified=True, note="",
                        )
                    except asyncio.CancelledError:
                        raise
                    except _ChecksumMismatchError as exc:
                        await _update_item_atomic(
                            pool, job_id, sid, status="failed", dst_id=exc.dst_id or None,
                            dst_parent_id=dst_parent_id, upload_url="", uploaded_bytes=0,
                            verified=False, note=str(exc)[:240],
                        )
                    except Exception as exc:  # noqa: BLE001
                        await _update_item_atomic(
                            pool, job_id, sid, status="failed", dst_parent_id=dst_parent_id,
                            verified=False, note=str(exc)[:240],
                        )

            for parent_src_id, group in file_groups.items():
                if all(
                    it["status"] == "skipped" or (it["status"] in ("done", "already_exists") and bool(it["verified"]))
                    for it in group
                ):
                    continue
                dst_parent_id = dir_map.get(parent_src_id)
                if not dst_parent_id:
                    for it in group:
                        if it["status"] not in ("done", "already_exists", "skipped"):
                            await _update_item_atomic(pool, job_id, it["src_id"], status="failed", verified=False, note="父目录未就绪")
                    continue
                if dst_parent_id not in dst_files_cache:
                    dst_files_cache[dst_parent_id] = await _list_children_all(
                        http, dst_tok, dst_parent_id, folders_only=False,
                    )
                dst_kids = dst_files_cache[dst_parent_id]
                exact_map, claimed_files = _bind_exact_by_parent(group, dst_kids)
                pending_binary_uploads: list[tuple[dict[str, Any], str]] = []

                for it in group:
                    sid = str(it["src_id"])
                    if it["status"] == "skipped" or (it["status"] in ("done", "already_exists") and bool(it["verified"])):
                        continue
                    item_type = str(it["item_type"])
                    if item_type == "shortcut":
                        await _update_item_atomic(
                            pool, job_id, sid, status="skipped", dst_parent_id=dst_parent_id,
                            verified=False, note="Google Drive 快捷方式无法直接复制内容",
                        )
                        continue
                    if item_type == "google_unsupported" or not bool(it["can_download"]):
                        await _update_item_atomic(
                            pool, job_id, sid, status="skipped", dst_parent_id=dst_parent_id,
                            verified=False, note=f"不支持下载或导出（{it['mime_type']}）",
                        )
                        continue

                    try:
                        bound_exact = exact_map.get(sid)
                        legacy_cands = [
                            k for k in dst_kids
                            if str(k["id"]) not in claimed_files
                            and APP_PROP_SRC_ID not in _app_props(k)
                            and str(k.get("name") or "") == it["target_name"]
                        ]

                        if item_type == "google_native":
                            final_status, meta = await _export_and_sync_google_native(
                                pool, http, src_tok, dst_tok, job_id=job_id, src_email=src_email,
                                item=it, dst_parent_id=dst_parent_id, bound_exact=bound_exact,
                                legacy_candidates=legacy_cands, claimed_files=claimed_files,
                            )
                            await _update_item_atomic(
                                pool, job_id, sid, status=final_status, dst_id=meta["id"],
                                dst_parent_id=dst_parent_id, dst_size=meta["size"],
                                dst_md5=meta["md5"], dst_sha256=meta["sha256"],
                                upload_url="", uploaded_bytes=meta["size"], verified=True, note="",
                            )
                            continue

                        src_size = int(it["src_size"] or 0)
                        src_md5, src_sha = _norm_hash(it["src_md5"]), _norm_hash(it["src_sha256"])

                        if bound_exact is not None and _content_matches(
                            expected_size=src_size, expected_md5=src_md5, expected_sha256=src_sha, dst_file=bound_exact,
                        ):
                            did = str(bound_exact["id"])
                            keep = it["status"] == "done" and it["dst_id"] == did
                            await _update_item_atomic(
                                pool, job_id, sid, status=("done" if keep else "already_exists"),
                                dst_id=did, dst_parent_id=dst_parent_id, dst_size=src_size,
                                dst_md5=_norm_hash(bound_exact.get("md5Checksum")) or src_md5,
                                dst_sha256=_norm_hash(bound_exact.get("sha256Checksum")) or src_sha,
                                upload_url="", uploaded_bytes=src_size, verified=True, note="",
                            )
                            continue

                        reused_legacy: dict[str, Any] | None = None
                        if bound_exact is None:
                            for cand in legacy_cands:
                                if _content_matches(
                                    expected_size=src_size, expected_md5=src_md5, expected_sha256=src_sha, dst_file=cand,
                                ):
                                    reused_legacy = cand
                                    claimed_files.add(str(cand["id"]))
                                    break
                        if reused_legacy is not None:
                            await _update_item_atomic(
                                pool, job_id, sid, status="already_exists",
                                dst_id=str(reused_legacy["id"]), dst_parent_id=dst_parent_id, dst_size=src_size,
                                dst_md5=_norm_hash(reused_legacy.get("md5Checksum")) or src_md5,
                                dst_sha256=_norm_hash(reused_legacy.get("sha256Checksum")) or src_sha,
                                upload_url="", uploaded_bytes=src_size, verified=True, note="",
                            )
                            continue

                        existing_dst_id = str(bound_exact["id"]) if bound_exact is not None else str(it.get("dst_id") or "")
                        pending_binary_uploads.append((it, existing_dst_id))
                    except asyncio.CancelledError:
                        raise
                    except _ChecksumMismatchError as exc:
                        await _update_item_atomic(
                            pool, job_id, sid, status="failed", dst_id=exc.dst_id or None,
                            dst_parent_id=dst_parent_id, upload_url="", uploaded_bytes=0,
                            verified=False, note=str(exc)[:240],
                        )
                    except Exception as exc:  # noqa: BLE001
                        await _update_item_atomic(
                            pool, job_id, sid, status="failed", dst_parent_id=dst_parent_id,
                            verified=False, note=str(exc)[:240],
                        )

                if pending_binary_uploads:
                    await asyncio.gather(
                        *(_upload_one_binary(it, dst_parent_id, ex_id) for it, ex_id in pending_binary_uploads),
                    )

        async with pool.acquire() as conn, conn.transaction():
            failed_n = int(await conn.fetchval(
                "SELECT COUNT(*) FROM gdrive_transfer_items WHERE job_id=$1 AND status='failed'", job_id,
            ) or 0)
            final_status = "done" if failed_n == 0 else "done_with_errors"
            await conn.execute(
                "UPDATE gdrive_transfer_jobs SET status=$2, finished_at=now(), updated_at=now() WHERE job_id=$1",
                job_id, final_status,
            )
        _JOB_EXCLUDES.pop(job_id, None)
    except asyncio.CancelledError:
        log.info("gdrive_ops: 任务 %s 已被取消（断点保留于数据库，重启可续传）", job_id)
        raise
    except Exception as exc:  # noqa: BLE001
        log.exception("gdrive_ops: 任务 %s 执行失败", job_id)
        _JOB_EXCLUDES.pop(job_id, None)
        async with pool.acquire() as conn, conn.transaction():
            await conn.execute(
                "UPDATE gdrive_transfer_jobs SET status='error', error=$2, finished_at=now(), updated_at=now() WHERE job_id=$1",
                job_id, str(exc)[:300],
            )


def _spawn_job(st: Any, job_id: str) -> asyncio.Task[Any]:
    existing = _TRANSFER_TASKS.get(job_id)
    if existing is not None and not existing.done():
        return existing
    task = asyncio.create_task(_run_job(st, job_id), name=f"gdrive-transfer-{job_id}")
    _TRANSFER_TASKS[job_id] = task
    task.add_done_callback(lambda _t, k=job_id: _TRANSFER_TASKS.pop(k, None))
    return task


async def startup(st: Any) -> list[str]:
    """服务启动后自动恢复 Postgres 中未完结（queued / scanning / running）的转存任务。"""
    async with st.pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT job_id FROM gdrive_transfer_jobs WHERE status IN ('queued', 'scanning', 'running') ORDER BY started_at ASC",
        )
    resumed: list[str] = []
    for r in rows:
        jid = str(r["job_id"])
        _spawn_job(st, jid)
        resumed.append(jid)
    return resumed


async def shutdown() -> None:
    """服务关闭前优雅取消进行中的转存协程（数据库断点保持完整，下次启动自动续传）。"""
    tasks = list(_TRANSFER_TASKS.values())
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    _TRANSFER_TASKS.clear()


async def nijika_drive_op(
    st: Any,
    who: auth.Principal,
    *,
    op: str,
    email: str = "",
    src_email: str = "",
    dst_email: str = "",
    folder_id: str = "root",
    file_id: str = "",
    target_id: str = "",
    target_email: str = "",
    role: str = "reader",
    name: str = "",
    send_notification: bool = False,
    recursive: bool = True,
    limit: int = 50,
    dest_folder: str = "",
    dest_folder_id: str = "",
    dry_run: bool = False,
    background: bool = False,
    job_id: str = "",
    exclude_names: list[str] | None = None,
) -> dict[str, Any]:
    """虹夏受控谷歌云盘工具统一入口（规范 5 走 auth.require(who, 'gdrive')）。"""
    auth.require(who, "gdrive")
    act = str(op or "").strip().lower()
    excludes = _norm_exclude_names(exclude_names)

    if act == "accounts":
        async with st.pool.acquire() as conn:
            accs = await gdrive.list_accounts(conn)
            has_client = (await google_oauth.load_client(conn, st.sealer)) is not None
            known_emails = await google_oauth.list_google_account_emails(conn)
        return {
            "ok": True,
            "oauth_client_ready": has_client,
            "accounts": accs,
            "known_google_emails": known_emails,
            "note": "未连接的账号请用 op='auth_url' 生成远程 OAuth 链接发给用户在自己的 Chrome 点击授权，不要用 VNC 桌面登录 Google。",
        }

    if act == "auth_url":
        target = _norm_email(email)
        async with st.pool.acquire() as conn:
            client = await google_oauth.load_client(conn, st.sealer)
            accs = await gdrive.list_accounts(conn)
        if client is None:
            return {"ok": False, "error": "箱庭设置页还没填 Google OAuth 客户端，请先在设置页配置"}
        qs = {"mode": "account"}
        if target:
            qs["login_hint"] = target
        origin = str(st.settings.origin or "").rstrip("/")
        url = f"{origin}/api/connect/gdrive/start?{urlencode(qs)}"
        already = any(a["email"] == target for a in accs) if target else False
        return {
            "ok": True,
            "email": target,
            "already_connected": already,
            "auth_url": url,
            "note": "把这个链接直接发给用户在自己的 MacBook / 手机 Chrome 打开即可完成 Google 官方 OAuth 授权（不走桌面浏览器，密码不经手箱庭）。",
        }

    if act == "list":
        target = _norm_email(email)
        if not target:
            return {"ok": False, "error": "list 需要指定 email（先调 op='accounts' 查看已连账号）"}
        root_fid = _extract_drive_id(folder_id, default="root")
        lim = max(1, min(int(limit or 50), 200))
        async with _google_http(st) as http:
            tok = _TokenBox(st, http, target)
            tree = await _walk_tree(
                http, tok, root_id=root_fid, recursive=bool(recursive),
                max_nodes=None, exclude_names=excludes,
            )
        out_list: dict[str, Any] = {
            "ok": True,
            "email": target,
            "folder_id": root_fid,
            "recursive": bool(recursive),
            "folder_count": tree["folder_count"],
            "file_count": tree["file_count"],
            "total_bytes": tree["total_bytes"],
            "google_native_count": tree["google_native_count"],
            "shortcut_count": tree["shortcut_count"],
            "unsupported_count": tree["unsupported_count"],
            "excluded_count": tree["excluded_count"],
            "top_folders_summary": tree["top_folders_summary"],
            "cache_noise_files": tree["cache_noise_files"],
            "truncated": tree["truncated"],
            "folders_sample": [{"id": f["id"], "path": f["path"]} for f in tree["folders"][:lim]],
            "files_sample": [
                {"id": f["id"], "path": f["path"], "size": f["size"], "kind": f["kind"]}
                for f in tree["files"][:lim]
            ],
        }
        if tree["cache_noise_files"] >= 100:
            out_list["cache_noise_hint"] = (
                f"检测到 {tree['cache_noise_files']} 个缓存垃圾文件（uv-cache/venv/__pycache__/node_modules），"
                "转存时建议传 exclude_names 或按子目录搬运。"
            )
        return out_list

    if act == "cancel":
        jid = str(job_id or "").strip()
        async with st.pool.acquire() as conn, conn.transaction():
            if jid:
                row = await conn.fetchrow("SELECT job_id, status FROM gdrive_transfer_jobs WHERE job_id=$1 FOR UPDATE", jid)
                if row is None:
                    return {"ok": False, "error": f"找不到转存任务 {jid}"}
                target_ids = [jid]
            else:
                rows = await conn.fetch(
                    "SELECT job_id FROM gdrive_transfer_jobs WHERE status IN ('queued', 'scanning', 'running') FOR UPDATE",
                )
                target_ids = [str(r["job_id"]) for r in rows]
            if target_ids:
                await conn.execute(
                    """UPDATE gdrive_transfer_jobs
                       SET status='cancelled', error='已手动中止', finished_at=now(), updated_at=now()
                       WHERE job_id = ANY($1::text[]) AND status IN ('queued', 'scanning', 'running')""",
                    target_ids,
                )
        to_await: list[asyncio.Task[Any]] = []
        for tid in target_ids:
            _JOB_EXCLUDES.pop(tid, None)
            t = _TRANSFER_TASKS.get(tid)
            if t is not None and not t.done():
                t.cancel()
                to_await.append(t)
        if to_await:
            await asyncio.gather(*to_await, return_exceptions=True)
        async with st.pool.acquire() as conn:
            if jid:
                pub = await _load_public_job(conn, jid)
                return {**(pub or {}), "ok": True, "cancelled": True}
            return {"ok": True, "cancelled_job_ids": target_ids, "count": len(target_ids)}

    if act == "transfer_status":
        jid = str(job_id or "").strip()
        async with st.pool.acquire() as conn:
            if not jid:
                return {"ok": True, "jobs": await list_transfer_jobs(conn, limit=10)}
            pub = await _load_public_job(conn, jid)
        if pub is None:
            return {"ok": False, "error": f"找不到转存任务 {jid}"}
        return pub

    if act == "transfer":
        jid_in = str(job_id or "").strip()
        if jid_in:
            # 按持久化清单续传已有任务（重试失败项与未完成项）
            async with st.pool.acquire() as conn, conn.transaction():
                row = await conn.fetchrow("SELECT * FROM gdrive_transfer_jobs WHERE job_id=$1 FOR UPDATE", jid_in)
                if row is None:
                    return {"ok": False, "error": f"找不到转存任务 {jid_in}"}
                if _is_job_alive(jid_in):
                    pub = await _load_public_job(conn, jid_in)
                    return {**(pub or {}), "already_running": True}
                await conn.execute(
                    "UPDATE gdrive_transfer_items SET status='pending', note='', updated_at=now() WHERE job_id=$1 AND status='failed'",
                    jid_in,
                )
                await conn.execute(
                    "UPDATE gdrive_transfer_jobs SET status='queued', error='', finished_at=NULL, updated_at=now() WHERE job_id=$1",
                    jid_in,
                )
                rem = await conn.fetchrow(
                    """SELECT COUNT(*) FILTER (WHERE item_type<>'folder' AND status IN ('pending','uploading'))::int AS n,
                              COALESCE(SUM(src_size) FILTER (WHERE item_type<>'folder' AND status IN ('pending','uploading')), 0)::bigint AS b
                       FROM gdrive_transfer_items WHERE job_id=$1""",
                    jid_in,
                )
            run_bg = bool(background) or int(rem["n"] or 0) > SYNC_MAX_FILES or int(rem["b"] or 0) > SYNC_MAX_BYTES
            if run_bg:
                _spawn_job(st, jid_in)
                async with st.pool.acquire() as conn:
                    pub = await _load_public_job(conn, jid_in)
                return {**(pub or {}), "background": True, "resumed": True}
            await _run_job(st, jid_in)
            async with st.pool.acquire() as conn:
                pub = await _load_public_job(conn, jid_in)
            return {**(pub or {}), "resumed": True}

        src = _norm_email(src_email)
        dst = _norm_email(dst_email)
        if not src or not dst:
            return {"ok": False, "error": "transfer 需要同时指定 src_email 和 dst_email"}
        if src == dst:
            return {"ok": False, "error": "源账号和目标账号不能是同一个邮箱"}
        async with st.pool.acquire() as conn:
            accs = {a["email"]: a for a in await gdrive.list_accounts(conn)}
        missing = [e for e in (src, dst) if e not in accs]
        if missing:
            origin = str(st.settings.origin or "").rstrip("/")
            links = {
                e: f"{origin}/api/connect/gdrive/start?{urlencode({'mode': 'account', 'login_hint': e})}"
                for e in missing
            }
            return {
                "ok": False,
                "error": f"以下账号尚未完成 Google Drive 远程授权：{', '.join(missing)}",
                "missing_accounts": missing,
                "auth_urls": links,
            }
        if not accs[dst].get("writable"):
            origin = str(st.settings.origin or "").rstrip("/")
            return {
                "ok": False,
                "error": f"目标账号 {dst} 目前只有只读权限，无法写入副本，请重新授权一次并勾选两项权限",
                "auth_urls": {dst: f"{origin}/api/connect/gdrive/start?{urlencode({'mode': 'account', 'login_hint': dst})}"},
            }

        day_s = clock.today(getattr(st.settings, "timezone", "") or "Asia/Tokyo").isoformat()
        target_root_id = str(dest_folder_id or "").strip()
        target_root = str(dest_folder or "").strip() or ("" if target_root_id else f"从 {src} 转存 ({day_s})")

        if dry_run:
            async with _google_http(st) as http:
                src_tok, dst_tok = _TokenBox(st, http, src), _TokenBox(st, http, dst)
                tree = await _walk_tree(
                    http, src_tok, root_id=folder_id or "root", recursive=True,
                    max_nodes=None, exclude_names=excludes,
                )
                ex_id, ex_name = await _resolve_dest_root(
                    http, dst_tok, dest_folder=target_root, dest_folder_id=target_root_id, create_if_missing=False,
                )
            out_dry: dict[str, Any] = {
                "ok": True,
                "dry_run": True,
                "src_email": src,
                "dst_email": dst,
                "dest_folder": ex_name or target_root,
                "existing_dest_folder_id": ex_id,
                "can_continue_existing_folder": bool(ex_id),
                "folder_count": tree["folder_count"],
                "file_count": tree["file_count"],
                "total_bytes": tree["total_bytes"],
                "google_native_count": tree["google_native_count"],
                "shortcut_count": tree["shortcut_count"],
                "unsupported_count": tree["unsupported_count"],
                "excluded_count": tree["excluded_count"],
                "top_folders_summary": tree["top_folders_summary"],
                "cache_noise_files": tree["cache_noise_files"],
                "truncated": tree["truncated"],
                "source_untouched": True,
            }
            if tree["cache_noise_files"] >= 100:
                out_dry["cache_noise_hint"] = (
                    f"检测到 {tree['cache_noise_files']} 个缓存垃圾文件（uv-cache/venv/__pycache__/node_modules），"
                    "建议传 exclude_names 或按子目录迁移。"
                )
            return out_dry

        jid = f"drv-{secrets.token_hex(6)}"
        if excludes:
            _JOB_EXCLUDES[jid] = excludes
        if background:
            await _create_job_atomic(
                st.pool, job_id=jid, src_email=src, dst_email=dst,
                src_folder_id=folder_id or "root", dest_folder=target_root or target_root_id,
                dest_folder_id=target_root_id, tree=None,
            )
            _spawn_job(st, jid)
            async with st.pool.acquire() as conn:
                pub = await _load_public_job(conn, jid)
            return {
                **(pub or {}),
                "background": True,
                "note": "任务已持久化并转入后台全量扫描与流式转存，随时可用 op='transfer_status' 查最新进度或 op='cancel' 中止。",
            }

        async with _google_http(st) as http:
            src_tok = _TokenBox(st, http, src)
            tree = await _walk_tree(
                http, src_tok, root_id=folder_id or "root", recursive=True,
                max_nodes=None, exclude_names=excludes,
            )

        await _create_job_atomic(
            st.pool, job_id=jid, src_email=src, dst_email=dst,
            src_folder_id=folder_id or "root", dest_folder=target_root or target_root_id,
            dest_folder_id=target_root_id, tree=tree,
        )

        if tree["file_count"] > SYNC_MAX_FILES or tree["total_bytes"] > SYNC_MAX_BYTES:
            _spawn_job(st, jid)
            async with st.pool.acquire() as conn:
                pub = await _load_public_job(conn, jid)
            return {
                **(pub or {}),
                "background": True,
                "note": "文件较多或体积较大，已持久化并转入后台持续转存，随时可用 op='transfer_status' 查最新进度或 op='cancel' 中止。",
            }

        await _run_job(st, jid)
        async with st.pool.acquire() as conn:
            pub = await _load_public_job(conn, jid)
        return pub or {"ok": False, "error": f"转存任务 {jid} 结果读取失败"}

    if act == "share":
        src = _norm_email(email or src_email)
        dst = _norm_email(target_email or dst_email)
        raw_fid = file_id or (folder_id if folder_id and folder_id != "root" else "")
        clean_role = str(role or "reader").strip().lower()
        if not src or not dst:
            return {"ok": False, "error": "share 需要指定源账号 email（或 src_email）和接收方 target_email（或 dst_email）"}
        if "@" not in dst or "." not in dst.split("@", 1)[1]:
            return {"ok": False, "error": f"接收方邮箱格式不对：{dst}"}
        if src == dst:
            return {"ok": False, "error": "源账号和接收方不能是同一个邮箱"}
        if clean_role not in _SHARE_ROLES:
            return {"ok": False, "error": f"role 只能是 reader、commenter 或 writer（不支持 {clean_role}）"}
        if not raw_fid:
            return {"ok": False, "error": "share 需要指定要共享的 file_id（或 folder_id / Google Drive 链接）"}
        fid = _extract_drive_id(raw_fid)
        if fid == "root":
            return {"ok": False, "error": "不能直接共享整个网盘根目录 root，请指定具体文件或文件夹 ID"}
        async with st.pool.acquire() as conn:
            accs = {a["email"]: a for a in await gdrive.list_accounts(conn)}
        if src not in accs:
            return {
                "ok": False,
                "error": f"账号 {src} 尚未完成 Google Drive 授权",
                "needs_reauth": True,
                "auth_url": _auth_url_for(st, src),
            }
        if not accs[src].get("can_share"):
            return {
                "ok": False,
                "error": f"账号 {src} 当前仍是旧授权（无权修改已有文件夹共享），请先打开链接重新授权升权一次",
                "needs_reauth": True,
                "auth_url": _auth_url_for(st, src),
            }
        async with _google_http(st) as http:
            tok = _TokenBox(st, http, src)
            meta_r = await _drive_request(
                http, tok, "GET", f"{gdrive.API}/files/{fid}",
                params={"fields": "id,name,mimeType,trashed,webViewLink"}, allow_404_410=True,
            )
            if meta_r.status_code in (404, 410):
                return {"ok": False, "error": f"账号 {src} 找不到目标 {fid}"}
            meta = meta_r.json()
            if meta.get("trashed") is True:
                return {"ok": False, "error": f"目标 {fid}（{meta.get('name') or ''}）已在回收站中，未执行共享"}
            perms_r = await _drive_request(
                http, tok, "GET", f"{gdrive.API}/files/{fid}/permissions",
                params={"fields": "permissions(id,type,role,emailAddress)"},
            )
            existing = None
            for p in (perms_r.json().get("permissions") or []):
                if str(p.get("type") or "").lower() == "user" and _norm_email(p.get("emailAddress") or "") == dst:
                    existing = p
                    break
            already_shared = False
            if existing is not None and str(existing.get("role") or "").lower() == clean_role:
                perm = existing
                already_shared = True
            elif existing is not None and existing.get("id"):
                perm = (await _drive_request(
                    http, tok, "PATCH", f"{gdrive.API}/files/{fid}/permissions/{existing['id']}",
                    params={"fields": "id,type,role,emailAddress"},
                    json_body={"role": clean_role},
                )).json()
            else:
                perm = (await _drive_request(
                    http, tok, "POST", f"{gdrive.API}/files/{fid}/permissions",
                    params={
                        "sendNotificationEmail": "true" if send_notification else "false",
                        "fields": "id,type,role,emailAddress",
                    },
                    json_body={"type": "user", "role": clean_role, "emailAddress": dst},
                )).json()
        return {
            "ok": True,
            "op": "share",
            "email": src,
            "file_id": str(meta.get("id") or fid),
            "file_name": str(meta.get("name") or ""),
            "mime_type": str(meta.get("mimeType") or ""),
            "target_email": dst,
            "role": str(perm.get("role") or clean_role),
            "permission_id": str(perm.get("id") or ""),
            "already_shared": already_shared,
            "web_url": str(meta.get("webViewLink") or ""),
        }

    if act == "shortcut":
        acc = _norm_email(email or dst_email)
        raw_tid = target_id or file_id or (folder_id if folder_id and folder_id != "root" else "")
        parent_id = _extract_drive_id(dest_folder_id, default="root")
        if not acc:
            return {"ok": False, "error": "shortcut 需要指定目标网盘账号 email（如 user@example.com）"}
        if not raw_tid:
            return {"ok": False, "error": "shortcut 需要指定 target_id（被指向的文件/文件夹 ID 或 Google Drive 链接）"}
        tid = _extract_drive_id(raw_tid)
        if tid == "root":
            return {"ok": False, "error": "target_id 不能是 root，请指定具体文件或文件夹 ID"}
        async with st.pool.acquire() as conn:
            accs = {a["email"]: a for a in await gdrive.list_accounts(conn)}
        if acc not in accs:
            return {
                "ok": False,
                "error": f"账号 {acc} 尚未完成 Google Drive 授权",
                "needs_reauth": True,
                "auth_url": _auth_url_for(st, acc),
            }
        if not accs[acc].get("writable"):
            return {
                "ok": False,
                "error": f"账号 {acc} 目前只有只读权限，无法添加快捷方式，请重新授权一次",
                "needs_reauth": True,
                "auth_url": _auth_url_for(st, acc),
            }
        async with _google_http(st) as http:
            tok = _TokenBox(st, http, acc)
            meta_r = await _drive_request(
                http, tok, "GET", f"{gdrive.API}/files/{tid}",
                params={"fields": "id,name,mimeType,trashed"}, allow_404_410=True,
            )
            if meta_r.status_code in (404, 410):
                return {"ok": False, "error": f"账号 {acc} 找不到目标 {tid}（请先确认源账号已共享给 {acc}）"}
            meta = meta_r.json()
            if meta.get("trashed") is True:
                return {"ok": False, "error": f"目标 {tid} 已在回收站中，未创建快捷方式"}
            target_name = str(meta.get("name") or tid)
            shortcut_name = str(name or "").strip() or target_name
            q = f"'{parent_id}' in parents and trashed = false and mimeType = '{gdrive.SHORTCUT}'"
            page = ""
            existing_sc: dict[str, Any] | None = None
            while existing_sc is None:
                params: dict[str, Any] = {
                    "q": q,
                    "fields": "nextPageToken,files(id,name,mimeType,shortcutDetails)",
                    "pageSize": "1000",
                    "spaces": "drive",
                }
                if page:
                    params["pageToken"] = page
                j = (await _drive_request(http, tok, "GET", f"{gdrive.API}/files", params=params)).json()
                for item in (j.get("files") or []):
                    sd = item.get("shortcutDetails") or {}
                    if str(sd.get("targetId") or "") == tid:
                        existing_sc = item
                        break
                page = str(j.get("nextPageToken") or "")
                if not page:
                    break
            if existing_sc is not None:
                return {
                    "ok": True,
                    "op": "shortcut",
                    "email": acc,
                    "shortcut_id": str(existing_sc.get("id") or ""),
                    "name": str(existing_sc.get("name") or shortcut_name),
                    "parent_id": parent_id,
                    "target_id": tid,
                    "target_name": target_name,
                    "already_exists": True,
                }
            created = (await _drive_request(
                http, tok, "POST", f"{gdrive.API}/files",
                params={"fields": "id,name,mimeType,parents,shortcutDetails"},
                json_body={
                    "name": shortcut_name,
                    "mimeType": gdrive.SHORTCUT,
                    "parents": [parent_id],
                    "shortcutDetails": {"targetId": tid},
                },
            )).json()
        return {
            "ok": True,
            "op": "shortcut",
            "email": acc,
            "shortcut_id": str(created.get("id") or ""),
            "name": str(created.get("name") or shortcut_name),
            "parent_id": parent_id,
            "target_id": tid,
            "target_name": target_name,
            "already_exists": False,
        }

    return {"ok": False, "error": "op 只能是 accounts、auth_url、list、share、shortcut、transfer、transfer_status 或 cancel"}
