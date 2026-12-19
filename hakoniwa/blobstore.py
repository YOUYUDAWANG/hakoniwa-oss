"""加密大对象磁盘存储（2026-11-22 架构整改阶段 4.3）。

全仓库读写磁盘加密大对象（画作、壁纸、歌曲配图、对话附件等）的唯一出处：
- 按 sha256 内容寻址：`<blob_dir>/<kind>/<key[:2]>/<key>`；
- 写入前用 `Sealer.seal_bytes` 加密（AES-256-GCM），先写临时文件再 `os.replace`，权限 0600；
- 已存在时直接返回 key 不重复写入；
- 读取时解密并核对 sha256，不一致抛 `BlobCorruptError`。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import secrets
import stat
from pathlib import Path

from .config import get_settings
from .seal import SealError, Sealer, sealed_bytes_size

_KIND_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_KEY_RE = re.compile(r"^[0-9a-f]{64}$")


class BlobError(Exception):
    pass


class BlobCorruptError(BlobError):
    pass


def _validate_kind(kind: str) -> str:
    k = (kind or "").strip()
    if not _KIND_RE.fullmatch(k):
        raise ValueError(f"非法的 blob kind: {kind!r}")
    return k


def _validate_key(key: str) -> str:
    k = (key or "").strip().lower()
    if not _KEY_RE.fullmatch(k):
        raise ValueError(f"非法的 blob key: {key!r}")
    return k


def blob_root(blob_dir: str | Path | None = None) -> Path:
    raw = str(blob_dir) if blob_dir is not None else get_settings().blob_dir
    return Path(os.path.expanduser(raw))


def blob_path(key: str, kind: str, *, blob_dir: str | Path | None = None) -> Path:
    k = _validate_key(key)
    kd = _validate_kind(kind)
    return blob_root(blob_dir) / kd / k[:2] / k


def put(
    data: bytes,
    kind: str,
    *,
    sealer: Sealer,
    blob_dir: str | Path | None = None,
) -> str:
    """加密写入 data 并返回 sha256 key；同内容已存在时不重写。"""
    kd = _validate_kind(kind)
    raw = bytes(data)
    if not raw:
        raise ValueError("blob 数据不能为空")
    if sealer is None or not sealer.ready:
        raise BlobError("加密组件未就绪，无法写入 blob")
    key = hashlib.sha256(raw).hexdigest()
    dst = blob_root(blob_dir) / kd / key[:2] / key
    if dst.is_file():
        return key
    dst.parent.mkdir(parents=True, exist_ok=True)
    sealed = sealer.seal_bytes(raw)
    tmp = dst.parent / f".{key}.{secrets.token_hex(4)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(sealed)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, dst)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return key


def get(
    key: str,
    kind: str,
    *,
    sealer: Sealer,
    blob_dir: str | Path | None = None,
) -> bytes:
    """读取并解密 key，同时校验明文 sha256。"""
    k = _validate_key(key)
    kd = _validate_kind(kind)
    if sealer is None or not sealer.ready:
        raise BlobError("加密组件未就绪，无法读取 blob")
    path = blob_root(blob_dir) / kd / k[:2] / k
    sealed = path.read_bytes()
    plain = sealer.open_bytes(sealed)
    actual = hashlib.sha256(plain).hexdigest()
    if actual != k:
        raise BlobCorruptError(f"blob 校验失败 ({kd}/{k[:12]}): 实际 {actual[:12]}")
    return plain


def exists(key: str, kind: str, *, blob_dir: str | Path | None = None) -> bool:
    try:
        return blob_path(key, kind, blob_dir=blob_dir).is_file()
    except ValueError:
        return False


def size(key: str, kind: str, *, blob_dir: str | Path | None = None) -> int:
    return blob_path(key, kind, blob_dir=blob_dir).stat().st_size


async def put_async(
    data: bytes,
    kind: str,
    *,
    sealer: Sealer,
    blob_dir: str | Path | None = None,
) -> str:
    return await asyncio.to_thread(put, data, kind, sealer=sealer, blob_dir=blob_dir)


async def get_async(
    key: str,
    kind: str,
    *,
    sealer: Sealer,
    blob_dir: str | Path | None = None,
) -> bytes:
    return await asyncio.to_thread(get, key, kind, sealer=sealer, blob_dir=blob_dir)


async def read_or_fallback(
    blob_key: str | None,
    col_bytes: bytes | memoryview | None,
    kind: str,
    *,
    sealer: Sealer | None,
    blob_dir: str | Path | None = None,
    col_is_sealed: bool = False,
    verify_fallback: bool = False,
) -> bytes | None:
    """双读统一入口：优先按 blob_key 读加密文件；无 blob_key 或文件缺失且旧列有数据时回退旧列。"""
    if blob_key and sealer is not None and sealer.ready:
        try:
            return await get_async(str(blob_key), kind, sealer=sealer, blob_dir=blob_dir)
        except FileNotFoundError:
            pass
    if col_bytes is not None:
        raw = bytes(col_bytes)
        if col_is_sealed and sealer is not None and sealer.ready:
            raw = sealer.open_bytes(raw)
        if blob_key and verify_fallback:
            # 磁盘原件缺失时，旧列也必须是同一份；正常的磁盘读取已在 get 校验。
            digest = await asyncio.to_thread(hashlib.sha256, raw)
            if digest.hexdigest() != _validate_key(blob_key):
                raise BlobCorruptError("原件与旧列不符")
        return raw
    return None


def _could_open_chat_file(row, blob_dir) -> bool:
    """Rule out missing or impossible sizes, not same-length corruption: verify on open."""
    size = row["size"]
    if size <= 0:
        return False
    stored = row["inline_size"]
    if row["blob_key"]:
        try:
            info = blob_path(row["blob_key"], "chat_files", blob_dir=blob_dir).stat()
        except FileNotFoundError:
            pass  # Only a missing blob can fall back to the legacy column, as in read_or_fallback.
        except (OSError, ValueError):
            return False
        else:
            if not stat.S_ISREG(info.st_mode):
                return False
            stored = info.st_size
    # open_bytes also accepts legacy plaintext. Never load or decrypt a candidate to tell them apart.
    return stored in (size, sealed_bytes_size(size))


async def chat_file_candidates(conn, ids, *, blob_dir=None):
    """Metadata only. The caller supplies the authorized, already-published IDs."""
    if not ids:
        return []
    rows = await conn.fetch(
        "SELECT id,size,blob_key,octet_length(data) AS inline_size FROM chat_files WHERE id=ANY($1::text[]) ORDER BY id",
        sorted(ids))
    return [row for row in rows if _could_open_chat_file(row, blob_dir)]


async def verified_chat_file_name(conn, candidate, *, sealer, blob_dir=None) -> str | None:
    """Return the stored (still sealed) name only after checking this exact original."""
    row = await conn.fetchrow(
        """SELECT name,size,blob_key,CASE WHEN octet_length(data) IN (size,$4) THEN data END AS data
           FROM chat_files WHERE id=$1 AND size=$2 AND blob_key IS NOT DISTINCT FROM $3""",
        candidate["id"], candidate["size"], candidate["blob_key"], sealed_bytes_size(candidate["size"]))
    if row and await read_chat_file(row, sealer=sealer, blob_dir=blob_dir):
        return row["name"]
    return None


CHAT_FILE_UNAVAILABLE = "文件暂时无法读取，请稍后重试"


async def read_chat_file(row, *, sealer: Sealer, blob_dir: str | Path | None = None) -> bytes | None:
    """打开和追问共用的原件核验；不存在返回 None，损坏不能当空文件或切回旧列。"""
    if not sealer or not sealer.ready:
        raise BlobError(CHAT_FILE_UNAVAILABLE)
    try:
        data = await read_or_fallback(row["blob_key"], row["data"], "chat_files",
                                      sealer=sealer, blob_dir=blob_dir, col_is_sealed=True, verify_fallback=True)
    except (BlobError, SealError, OSError, ValueError) as exc:
        raise BlobError(CHAT_FILE_UNAVAILABLE) from exc
    if data is not None and (not data or len(data) != row["size"]):
        raise BlobCorruptError(CHAT_FILE_UNAVAILABLE)
    return data


# ---------- 阶段 4.3 逐行回填（绝不一次拉整表进内存，不清空原列，幂等可断点续跑） ----------

BACKFILL_SPECS: dict[str, list[dict[str, object]]] = {
    "nijika_drawings": [
        {"id_cols": ("id",), "data_col": "image", "key_col": "blob_key", "nbytes_col": "nbytes", "kind": "nijika_drawings", "col_is_sealed": False},
    ],
    "atelier_images": [
        {"id_cols": ("id",), "data_col": "image", "key_col": "blob_key", "nbytes_col": None, "kind": "atelier_images", "col_is_sealed": False},
        {"id_cols": ("id",), "data_col": "thumb", "key_col": "thumb_blob_key", "nbytes_col": None, "kind": "atelier_thumbs", "col_is_sealed": False},
    ],
    "music_song_art": [
        {"id_cols": ("song_id", "variant"), "data_col": "image", "key_col": "blob_key", "nbytes_col": None, "kind": "music_song_art", "col_is_sealed": False},
    ],
    "space_wallpaper": [
        {"id_cols": ("id",), "data_col": "image", "key_col": "blob_key", "nbytes_col": "nbytes", "kind": "space_wallpaper", "col_is_sealed": False},
        {"id_cols": ("id",), "data_col": "previous_image", "key_col": "previous_blob_key", "nbytes_col": "previous_nbytes", "kind": "space_wallpaper", "col_is_sealed": False},
    ],
    "chat_files": [
        {"id_cols": ("id",), "data_col": "data", "key_col": "blob_key", "nbytes_col": None, "kind": "chat_files", "col_is_sealed": True},
    ],
}


async def backfill_table(
    conn,
    sealer: Sealer,
    table: str,
    *,
    blob_dir: str | Path | None = None,
    verify: bool = True,
) -> dict[str, int]:
    """逐行把指定表的旧 bytea 列加密写入 blobstore 并更新 blob_key；不清空旧列，可重复跑。"""
    specs = BACKFILL_SPECS.get(table)
    if not specs:
        raise ValueError(f"不支持回填的表: {table}（可选：{sorted(BACKFILL_SPECS)}）")
    written = 0
    verified = 0
    skipped = 0
    for spec in specs:
        id_cols = tuple(spec["id_cols"])  # type: ignore[arg-type]
        data_col = str(spec["data_col"])
        key_col = str(spec["key_col"])
        nbytes_col = spec.get("nbytes_col")
        kind = str(spec["kind"])
        col_is_sealed = bool(spec["col_is_sealed"])

        id_select = ", ".join(id_cols)
        where_pk = " AND ".join(f"{c} = ${i + 1}" for i, c in enumerate(id_cols))

        # 先只取待回填的主键列表（轻量，不含 bytea），再逐行读取并落盘
        id_rows = await conn.fetch(
            f"SELECT {id_select} FROM {table} WHERE {data_col} IS NOT NULL AND ({key_col} IS NULL OR {key_col} = '') ORDER BY {id_select}"
        )
        for id_row in id_rows:
            pk_vals = [id_row[c] for c in id_cols]
            row = await conn.fetchrow(
                f"SELECT {data_col} AS raw, {key_col} AS bkey FROM {table} WHERE {where_pk}",
                *pk_vals,
            )
            if row is None or row["raw"] is None or row["bkey"]:
                skipped += 1
                continue
            raw_bytes = bytes(row["raw"])
            if not raw_bytes:
                skipped += 1
                continue
            plain = sealer.open_bytes(raw_bytes) if col_is_sealed else raw_bytes
            if not plain:
                skipped += 1
                continue
            bkey = await put_async(plain, kind, sealer=sealer, blob_dir=blob_dir)
            if verify:
                got = await get_async(bkey, kind, sealer=sealer, blob_dir=blob_dir)
                if hashlib.sha256(got).hexdigest() != bkey:
                    raise BlobCorruptError(f"回填复验失败 {table}.{data_col} pk={pk_vals}")
                verified += 1
            n = len(pk_vals)
            if nbytes_col:
                await conn.execute(
                    f"UPDATE {table} SET {key_col} = ${n + 1}, {nbytes_col} = COALESCE(NULLIF({nbytes_col}, 0), ${n + 2}) WHERE {where_pk}",
                    *pk_vals,
                    bkey,
                    len(plain),
                )
            else:
                await conn.execute(
                    f"UPDATE {table} SET {key_col} = ${n + 1} WHERE {where_pk}",
                    *pk_vals,
                    bkey,
                )
            written += 1
    return {"written": written, "verified": verified, "skipped": skipped}

