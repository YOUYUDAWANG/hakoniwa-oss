"""音乐库（2026-11-08）：桌面形态的内置音乐应用「音栖」接 OCI 上的 Navidrome。

走 navidrome-cloud-gateway（127.0.0.1:4535，和音栖 App 同一个入口）：列表、搜索、歌单、收藏、歌词走 Subsonic API；
播放时网关先向 Navidrome 核对这首歌，再 302 到和 User-Agent 绑定的 115 直链，所以这里带上浏览器的 UA 去要跳转，
把跳转交给浏览器，音频由浏览器直接从 CDN 拉（拖动进度用 HTTP Range）。
两种连法（2026-11-08 需求：「系统的内部打通，能不能就不要总是各种密钥」）：
- 内部直连（默认）：人生和 Navidrome 在同一台 OCI 上。只读打开 Navidrome 的库，取它自己签 JWT 用的密钥（库里用
  ND_PASSWORDENCRYPTIONKEY 加密，没配就是 Navidrome 的默认值），给本人签十几分钟有效的 JWT，Subsonic 带 u + jwt。
  用户的登录密码不读、不解、不碰；Navidrome 照常验签和权限。网关（4535）转发 jwt 参数。
- 账号密码：内部直连不可用时（本机开发、换了机器、连的不是本机网关），由本人在应用里填，密码加密存在 settings 表，
  浏览器拿不到。两者都有时内部直连优先，填过的密码只作兜底。"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import os
import random
import re
import secrets
import sqlite3
import stat
import time
import warnings
from collections import OrderedDict
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import asyncpg
import httpx
import jwt as pyjwt
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .music_remux import OGG_SUFFIXES, SAVER_THRESHOLD_KBPS
from . import music_providers, music_revision
from .seal import Sealer

KEYS = ("music.url", "music.user", "music.password")
DEFAULT_URL = "http://127.0.0.1:4535"
ID_RE = re.compile(r"^[A-Za-z0-9_\-.]{1,96}$")
ONLINE_ID_RE = re.compile(r"^online:([a-z0-9_-]{2,24}):([A-Za-z0-9_\-.|=]{1,120})$")
SONG_ID_RE = re.compile(r"^(?:[A-Za-z0-9_\-.]{1,96}|online:[a-z0-9_-]{2,24}:[A-Za-z0-9_\-.|=]{1,120})$")
COVER_ID_RE = re.compile(r"^[A-Za-z0-9_\-.:|=]{1,160}$")   # Navidrome 多碟与在线封面编号（如 dc-xxx:1_0、online:netease-album:123）
API_VERSION = "1.16.1"
CLIENT = "alife"


LRC_TAG_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
LRC_OFFSET_RE = re.compile(r"^\[offset\s*:\s*([+-]?\d+)\s*\]$", re.I)
LRC_META_RE = re.compile(r"^\[[a-zA-Z]{2,8}:.*\]$")
LRC_OFFSET_LIMIT_MS = 60_000
LYRIC_CALIBRATION_MS = 30_000


def parse_lrc_text(lines_in: list[str]) -> dict[str, Any]:
    """兜底解析内嵌在纯文本歌词里的 [mm:ss.xx] 标签（含文件头 [offset:±ms] 整体偏移声明）。"""
    timed: list[tuple[int, str]] = []
    plain: list[str] = []
    offset_ms = 0
    for raw in lines_in:
        for part in str(raw or "").splitlines():
            s = part.strip()
            if not s:
                continue
            off_m = LRC_OFFSET_RE.match(s)
            if off_m:
                raw_off = int(off_m.group(1))
                offset_ms = max(-LRC_OFFSET_LIMIT_MS, min(LRC_OFFSET_LIMIT_MS, raw_off))
                continue
            if LRC_META_RE.match(s):
                continue
            tags = list(LRC_TAG_RE.finditer(s))
            if tags:
                body = LRC_TAG_RE.sub("", s).strip()
                for m in tags:
                    frac = m.group(3) or "0"
                    ms = int(m.group(1)) * 60000 + int(m.group(2)) * 1000 + int(frac.ljust(3, "0")[:3])
                    timed.append((ms, body))
            else:
                plain.append(s)
    if len(timed) >= 2:
        timed.sort(key=lambda x: x[0])
        if offset_ms:
            # LRC 标准约定：正 offset 表示歌词提前显示，故先按原始时间排序再减去 offset_ms 并夹紧到 0
            timed = [(max(0, t - offset_ms), txt) for t, txt in timed]
        return {"synced": True, "lines": [{"t": t, "text": txt} for t, txt in timed]}
    return {"synced": False, "lines": [{"t": None, "text": txt} for txt in plain]}


class MusicError(Exception):
    http_status = 502
    http_error_code = "music"


class MusicNotFound(MusicError):
    pass


@dataclass
class Conf:
    url: str
    user: str
    password: str
    jwt_secret: bytes = b""
    user_id: str = ""

    @property
    def mode(self) -> str:
        return "internal" if self.jwt_secret else "password" if self.password else ""

    @property
    def ready(self) -> bool:
        return bool(self.url and self.user and (self.password or self.jwt_secret))


ND_DEFAULT_ENCRYPTION_KEY = "just for obfuscation"   # Navidrome consts.DefaultEncryptionKey（0.63）
_INTERNAL: dict[str, Any] = {"at": 0.0, "value": None}


@contextlib.contextmanager
def open_navidrome_ro(db_path: str, *, timeout: float = 2.0) -> Iterator[sqlite3.Connection]:
    """全仓库唯一的 Navidrome 只读 SQLite 连接入口（强制 mode=ro、query_only=ON、退出即 close 防止 FD 泄漏）。"""
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=timeout)
    try:
        db.execute("PRAGMA query_only = ON")
        db.execute(f"PRAGMA busy_timeout = {max(100, int(timeout * 1000))}")
        yield db
    finally:
        db.close()


def internal_identity(db_path: str, user: str = "", encryption_key: str = "") -> tuple[str, str, bytes] | None:
    """只读打开 Navidrome 的库：拿本人（或第一个管理员）的用户名、编号，和 Navidrome 签 JWT 的密钥。拿不到就 None。
    结果缓存 10 分钟；密钥只留在进程内存里，不写盘、不进日志。"""
    now = time.monotonic()
    key = f"{db_path}|{user}"
    if _INTERNAL.get("key") == key and now - _INTERNAL["at"] < (600 if _INTERNAL["value"] else 30):
        return _INTERNAL["value"]
    value = None
    try:
        with open_navidrome_ro(db_path, timeout=2) as db:
            row = db.execute("SELECT value FROM property WHERE id='JWTSecret'").fetchone()
            who = (db.execute("SELECT user_name, id FROM user WHERE user_name=?", (user,)).fetchone() if user
                   else db.execute("SELECT user_name, id FROM user WHERE is_admin ORDER BY created_at LIMIT 1").fetchone())
        if row and who:
            raw = base64.b64decode(row[0])
            aes = AESGCM(hashlib.sha256((encryption_key or ND_DEFAULT_ENCRYPTION_KEY).encode()).digest())
            value = (who[0], who[1], aes.decrypt(raw[:12], raw[12:], None))
    except Exception:   # 没有这个库（本机开发）、表结构变了、解不开（换了加密密钥）：当没有，回到填账号
        value = None
    _INTERNAL.update(key=key, at=now, value=value)
    return value


async def load(conn: asyncpg.Connection, sealer: Sealer, settings: Any = None) -> Conf:
    rows = {r["key"]: r["value"] for r in await conn.fetch("SELECT key, value FROM settings WHERE key = ANY($1::text[])", list(KEYS))}
    pw = rows.get("music.password") or ""
    conf = Conf(url=(rows.get("music.url") or DEFAULT_URL).rstrip("/"), user=rows.get("music.user") or "",
                password=sealer.open(pw) if pw else "")
    # 本机网关（同一台机器上的 Navidrome）优先内部直连；本人填过的密码只在内部直连不可用时兜底，改了密码也不受影响
    if settings is not None and getattr(settings, "navidrome_db", "") and conf.url.startswith(("http://127.0.0.1", "http://localhost")):
        nd_user = settings.navidrome_user or conf.user
        enc_key = settings.navidrome_encryption_key.get_secret_value() if getattr(settings, "navidrome_encryption_key", None) else ""
        key = f"{settings.navidrome_db}|{nd_user}"
        now = time.monotonic()
        if _INTERNAL.get("key") == key and now - _INTERNAL["at"] < (600 if _INTERNAL["value"] else 30):
            ident = _INTERNAL["value"]
        else:
            ident = await asyncio.to_thread(internal_identity, settings.navidrome_db, nd_user, enc_key)
        if ident:
            conf.user, conf.user_id, conf.jwt_secret = ident
    return conf


def check_url(url: str) -> str:
    url = str(url or "").strip().rstrip("/")
    if not url:
        return DEFAULT_URL
    if not url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
        raise MusicError("地址要是 https，或者本机地址（比如 http://127.0.0.1:4535）")
    return url


async def save(conn: asyncpg.Connection, sealer: Sealer, conf: Conf, who: str) -> None:
    vals = {"music.url": conf.url, "music.user": conf.user, "music.password": sealer.seal(conf.password)}
    for k, v in vals.items():
        await conn.execute("""INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
                              ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""", k, v, who)


async def forget(conn: asyncpg.Connection) -> None:
    await conn.execute("DELETE FROM settings WHERE key = ANY($1::text[])", ["music.password"])


def public(c: Conf) -> dict[str, Any]:
    return {"configured": c.ready, "url": c.url, "user": c.user, "mode": c.mode}


def playlist_order_hash(entries: list[dict[str, Any]]) -> str:
    """歌单完整顺序版本（含重复歌曲）。客户端重排前携带它，服务端提交前核对，避免拿旧屏幕位置改动新顺序。"""
    return hashlib.sha256("\x1f".join(str(e.get("id") or "") for e in entries).encode()).hexdigest()


def check_id(value: str) -> str:
    if not ID_RE.match(str(value or "")):
        raise MusicError("编号不对")
    return value


def is_online_id(value: Any) -> bool:
    s = str(value or "")
    return bool(ONLINE_ID_RE.match(s)) and ".." not in s


def check_song_id(value: str) -> str:
    s = str(value or "")
    if not SONG_ID_RE.match(s) or ".." in s:
        raise MusicError("编号不对")
    return s


def online_ref(value: str) -> str:
    sid = check_song_id(value)
    if not sid.startswith("online:"):
        raise MusicError("不是在线曲目编号")
    return sid.removeprefix("online:")


def check_cover_id(value: str) -> str:
    s = str(value or "")
    if not COVER_ID_RE.match(s) or ".." in s:
        raise MusicError("编号不对")
    return s


# ---------- 整形：只把网页要用的字段交出去 ----------

def _album(a: dict[str, Any]) -> dict[str, Any]:
    aid = a.get("id")
    return {"id": aid, "name": a.get("name") or a.get("title") or "", "artist": a.get("artist") or "", "artistId": a.get("artistId"),
            "year": a.get("year"), "songCount": a.get("songCount"), "duration": a.get("duration"),
            "coverArt": a.get("coverArt") or (f"al-{aid}" if aid else None),
            "starred": bool(a.get("starred"))}


def _song(s: dict[str, Any]) -> dict[str, Any]:
    sid, aid = s.get("id"), s.get("albumId")
    cover = s.get("coverArt") or (f"al-{aid}" if aid else (f"mf-{sid}" if sid else None))
    out: dict[str, Any] = {
        "id": sid, "title": s.get("title") or "", "artist": s.get("artist") or s.get("displayArtist") or "", "artistId": s.get("artistId"),
        "album": s.get("album") or "", "albumId": aid, "duration": s.get("duration"), "track": s.get("track"),
        "coverArt": cover, "suffix": s.get("suffix"), "bitRate": s.get("bitRate"), "year": s.get("year"),
        "starred": bool(s.get("starred")),
    }
    if s.get("size"):
        try:
            out["size"] = int(s["size"])
        except (TypeError, ValueError):
            pass
    rg = s.get("replayGain") if isinstance(s.get("replayGain"), dict) else {}
    gain = s.get("trackGain") if s.get("trackGain") is not None else rg.get("trackGain")
    peak = s.get("trackPeak") if s.get("trackPeak") is not None else rg.get("trackPeak")
    album_gain = s.get("albumGain") if s.get("albumGain") is not None else rg.get("albumGain")
    album_peak = s.get("albumPeak") if s.get("albumPeak") is not None else rg.get("albumPeak")
    for key, raw_val in (("trackGain", gain), ("trackPeak", peak), ("albumGain", album_gain), ("albumPeak", album_peak)):
        if raw_val is not None:
            try:
                out[key] = float(raw_val)
            except (TypeError, ValueError):
                pass
    return out


def _song_stat(s: dict[str, Any]) -> dict[str, Any]:
    return _song(s) | {"playCount": s.get("playCount") or 0, "played": s.get("played") or ""}


def _playlist(p: dict[str, Any]) -> dict[str, Any]:
    return {"id": p.get("id"), "name": p.get("name") or "", "songCount": p.get("songCount"), "duration": p.get("duration"),
            "coverArt": p.get("coverArt"), "comment": p.get("comment") or ""}


def _artist(a: dict[str, Any]) -> dict[str, Any]:
    aid = a.get("id")
    return {"id": aid, "name": a.get("name") or "", "albumCount": a.get("albumCount"),
            "coverArt": a.get("coverArt") or (f"ar-{aid}" if aid else None),
            "starred": bool(a.get("starred"))}


# 歌曲列表的四种排法。random 每次用种子洗一遍，能按 offset 接着翻同一遍；换种子就是换一批。
SONG_SORTS = ("random", "newest", "frequent", "name")
_SONG_INDEX: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_SONG_INDEX_TTL = 90.0
_LIBRARY_WALK_CAP = 20_000
_MF_FIELDS = ("title", "artist", "artist_id", "album", "album_id", "duration", "track_number", "year", "suffix", "bit_rate", "created_at", "size", "rg_track_gain", "rg_track_peak", "rg_album_gain", "rg_album_peak")


def _as_list(value: Any) -> list[Any]:
    if not value:
        return []
    if isinstance(value, dict):
        return [value]
    return list(value)


def _song_title(s: dict[str, Any]) -> str:
    return str(s.get("order_title") or s.get("sort_title") or s.get("title") or "")


def _song_created(s: dict[str, Any]) -> str:
    return str(s.get("created") or s.get("created_at") or "")


def _song_plays(s: dict[str, Any]) -> int:
    raw = s.get("playCount") if s.get("playCount") is not None else s.get("play_count")
    try:
        return int(raw or 0)
    except (TypeError, ValueError):
        return 0


def order_songs(rows: list[dict[str, Any]], sort: str, seed: int = 0) -> list[dict[str, Any]]:
    """稳定地排一页要用的顺序。随机用种子，同一粒种子翻页不会打乱已经看过的。"""
    sort = sort if sort in SONG_SORTS else "name"
    if sort == "random":
        out = list(rows)
        random.Random(int(seed or 0) & 0x7FFFFFFF).shuffle(out)
        return out
    if sort == "newest":
        # 没有入库时间的排到最后（"0" 比任何 ISO 日期都小，倒序就在末尾）
        return sorted(rows, key=lambda s: (_song_created(s) or "0", str(s.get("id") or "")), reverse=True)
    if sort == "frequent":
        return sorted(rows, key=lambda s: (-_song_plays(s), _song_title(s).casefold(), str(s.get("id") or "")))
    return sorted(rows, key=lambda s: (_song_title(s).casefold(), str(s.get("id") or "")))


def _table_cols(db: sqlite3.Connection, name: str) -> set[str]:
    if name not in ("media_file", "annotation", "user", "album", "artist", "playlist", "playlist_tracks"):
        return set()
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone():
        return set()
    return {str(r[1]) for r in db.execute(f"PRAGMA table_info({name})")}


def _nd_user_id(db: sqlite3.Connection, user: str) -> str | None:
    cols = _table_cols(db, "user")
    if not user or "id" not in cols or "user_name" not in cols:
        return None
    row = db.execute("SELECT id FROM user WHERE user_name=?", (user,)).fetchone()
    return str(row[0]) if row else None


def _read_library_rows(db: sqlite3.Connection, user: str) -> list[dict[str, Any]] | None:
    """只读 Navidrome 的 media_file。表不像曲库就返回 None，让调用方改走 Subsonic。不选 path。"""
    mf = _table_cols(db, "media_file")
    if "id" not in mf or "title" not in mf:
        return None
    ann = _table_cols(db, "annotation")
    uid = _nd_user_id(db, user)
    fields = ["m.id AS id"]
    for col in _MF_FIELDS:
        if col in mf:
            fields.append(f"m.{col} AS {col}")
    params: list[Any] = []
    join = ""
    if uid and {"item_id", "item_type", "user_id", "play_count"} <= ann:
        fields.append("COALESCE(a.play_count, 0) AS play_count")
        fields.append("COALESCE(a.starred, 0) AS starred" if "starred" in ann else "0 AS starred")
        join = "LEFT JOIN annotation a ON a.item_id = m.id AND a.item_type = 'media_file' AND a.user_id = ?"
        params.append(uid)
    else:
        fields.append("COALESCE(m.play_count, 0) AS play_count" if "play_count" in mf else "0 AS play_count")
        fields.append("COALESCE(m.starred, 0) AS starred" if "starred" in mf else "0 AS starred")
    where = "WHERE COALESCE(m.missing, 0) = 0" if "missing" in mf else ""
    db.row_factory = sqlite3.Row
    rows = [dict(r) for r in db.execute(f"SELECT {', '.join(fields)} FROM media_file m {join} {where}", params)]
    return [r for r in rows if r.get("id")]


def _public_library_song(row: dict[str, Any]) -> dict[str, Any]:
    year = row.get("year")
    try:
        year_n = int(year) if year not in (None, "") else None
    except (TypeError, ValueError):
        year_n = None
    dur = row.get("duration")
    try:
        dur_n: float | None = float(dur) if dur not in (None, "") else None
    except (TypeError, ValueError):
        dur_n = None
    if dur_n is not None and dur_n == int(dur_n):
        dur_n = int(dur_n)
    return _song({
        "id": row.get("id"), "title": row.get("title") or "", "artist": row.get("artist") or "",
        "artistId": row.get("artist_id") or None, "album": row.get("album") or "", "albumId": row.get("album_id") or None,
        "duration": dur_n, "track": row.get("track_number") or None, "year": year_n or None,
        "suffix": row.get("suffix") or None, "bitRate": row.get("bit_rate") or None, "starred": bool(row.get("starred")),
        "size": row.get("size") or None, "trackGain": row.get("rg_track_gain"), "trackPeak": row.get("rg_track_peak"),
        "albumGain": row.get("rg_album_gain"), "albumPeak": row.get("rg_album_peak"),
    })


_LIBRARY_PAGE_CACHE: OrderedDict[tuple[str, int, int, int, str, str, int], tuple[float, list[dict[str, Any]]]] = OrderedDict()
_LIBRARY_PAGE_TTL = 30.0
_LIBRARY_PAGE_CAP = 8

@dataclass(frozen=True)
class SongFile:
    id: str
    suffix: str
    size: int
    bit_rate: int
    duration: float
    title: str
    plays: int = 0
    starred: bool = False
    source_path: str = ""


_FILE_INFO_CACHE: OrderedDict[tuple[str, int, int, int, str], tuple[float, SongFile]] = OrderedDict()
_FILE_INFO_TTL = 60.0
_FILE_INFO_CAP = 512

_SHARED_HTTP: OrderedDict[tuple[int, str, float, bool], httpx.AsyncClient] = OrderedDict()
_SHARED_HTTP_CAP = 16


def scrub_http_pool(client: httpx.AsyncClient) -> int:
    """回收 httpcore 连接池里因请求在排队/建连中途被取消而遗留的半开僵尸连接（_connection is None 且无在途请求引用）。"""
    pool = getattr(getattr(client, "_transport", None), "_pool", None)
    conns = getattr(pool, "_connections", None)
    reqs = getattr(pool, "_requests", None)
    if not isinstance(conns, list) or not isinstance(reqs, list):
        return 0
    assigned = {getattr(r, "connection", None) for r in reqs}
    removed = 0
    for c in list(conns):
        if getattr(c, "_connection", None) is None and not getattr(c, "_connect_failed", False) and c not in assigned:
            c._connect_failed = True
            with contextlib.suppress(ValueError):
                conns.remove(c)
            removed += 1
    return removed


def _db_stamp(db_path: str) -> tuple[int, int, int] | None:
    try:
        st = os.stat(db_path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    try:
        wal_ns = os.stat(db_path + "-wal").st_mtime_ns
    except OSError:
        wal_ns = 0
    return (st.st_mtime_ns, st.st_size, wal_ns)


def _loop_key() -> int:
    try:
        return id(asyncio.get_running_loop())
    except RuntimeError:
        return 0


def _shared_http(url: str, timeout: float, *, stream: bool = False, reset: bool = False) -> httpx.AsyncClient:
    key = (_loop_key(), url, float(timeout), bool(stream))
    if reset:
        _SHARED_HTTP.pop(key, None)
    hit = _SHARED_HTTP.get(key)
    if hit is not None and not hit.is_closed:
        scrub_http_pool(hit)
        _SHARED_HTTP.move_to_end(key)
        return hit
    client = httpx.AsyncClient(
        base_url=url,
        timeout=timeout,
        limits=httpx.Limits(max_connections=80, max_keepalive_connections=30, keepalive_expiry=25.0),
    )
    _SHARED_HTTP[key] = client
    while len(_SHARED_HTTP) > _SHARED_HTTP_CAP:
        _SHARED_HTTP.popitem(last=False)
    return client


def _file_columns(db: sqlite3.Connection) -> tuple[set[str], str, str]:
    cols = _table_cols(db, "media_file")
    fields = ", ".join(f"m.{col}" if col in cols else "NULL"
                       for col in ("id", "suffix", "size", "bit_rate", "duration", "title", "path"))
    present = "COALESCE(m.missing, 0) = 0" if "missing" in cols else "1"
    return cols, fields, present


def _song_file(row: tuple) -> SongFile:
    sid, suffix, size, bit_rate, duration, title, source_path = row
    return SongFile(sid, str(suffix or "").lower().lstrip("."), int(size or 0),
                    int(bit_rate or 0), float(duration or 0), title or "", source_path=source_path or "")


def gateway_source_path(song_id: str, size: int) -> str:
    """Read only the existing gateway's public file mapping, without identity data."""
    try:
        with open_navidrome_ro(music_revision.LOCAL_CATALOG, timeout=0.2) as db:
            row = db.execute("SELECT path, size FROM media_file WHERE id=?", (check_id(song_id),)).fetchone()
            return str(row[0]) if row and row[1] == size else ""
    except (OSError, ValueError, sqlite3.Error):
        return ""


def song_file_info(db_path: str, song_id: str, *, fresh: bool = False) -> SongFile | None:
    """只读本地曲库元数据。播放可复用短缓存，上传验收直接核对当前曲库。"""
    if not db_path or not song_id:
        return None
    stamp = _db_stamp(db_path)
    if stamp is None:
        return None
    now = time.monotonic()
    ck = (db_path, stamp[0], stamp[1], stamp[2], song_id)
    hit = None if fresh else _FILE_INFO_CACHE.get(ck)
    if hit is not None and now - hit[0] < _FILE_INFO_TTL:
        _FILE_INFO_CACHE.move_to_end(ck)
        return hit[1]
    try:
        with open_navidrome_ro(db_path, timeout=2) as db:
            cols, fields, present = _file_columns(db)
            if not {"id", "suffix"} <= cols:
                return None
            row = db.execute(f"SELECT {fields} FROM media_file m WHERE m.id=? AND {present}", (song_id,)).fetchone()
            val = _song_file(row) if row else None
    except (sqlite3.Error, ValueError, TypeError):
        return None
    if val is None or fresh:
        return val
    _FILE_INFO_CACHE[ck] = (now, val)
    _FILE_INFO_CACHE.move_to_end(ck)
    while len(_FILE_INFO_CACHE) > _FILE_INFO_CAP:
        _FILE_INFO_CACHE.popitem(last=False)
    return val


def library_songs(
    db_path: str,
    user: str,
    offset: int = 0,
    size: int = 100,
    sort: str = "name",
    seed: int = 0,
    *,
    exclude: Callable[[dict[str, Any]], bool] | None = None,
) -> dict[str, Any] | None:
    """同一台机器上的 Navidrome 库：按排序翻页，总数是库里实际能放的歌。读不到（没有这个文件、表不像）返回 None。"""
    if not db_path:
        return None
    sort = sort if sort in SONG_SORTS else "name"
    try:
        offset_n, size_n = max(0, int(offset)), max(1, min(200, int(size)))
        seed_n = int(seed or 0) & 0x7FFFFFFF
    except (TypeError, ValueError):
        return None
    stamp = _db_stamp(db_path)
    if stamp is None:
        return None
    now = time.monotonic()
    eff_seed = seed_n if sort == "random" else 0
    ck = (db_path, stamp[0], stamp[1], stamp[2], user or "", sort, eff_seed, bool(exclude))
    hit = _LIBRARY_PAGE_CACHE.get(ck)
    if hit is not None and now - hit[0] < _LIBRARY_PAGE_TTL:
        _LIBRARY_PAGE_CACHE.move_to_end(ck)
        ordered = hit[1]
    else:
        try:
            with open_navidrome_ro(db_path, timeout=2) as db:
                rows = _read_library_rows(db, user)
        except sqlite3.Error:
            return None
        if rows is None:
            return None
        if exclude is not None:
            rows = [r for r in rows if not exclude(r)]
        ordered = order_songs(rows, sort, eff_seed)
        _LIBRARY_PAGE_CACHE[ck] = (now, ordered)
        _LIBRARY_PAGE_CACHE.move_to_end(ck)
        while len(_LIBRARY_PAGE_CACHE) > _LIBRARY_PAGE_CAP:
            _LIBRARY_PAGE_CACHE.popitem(last=False)
    total = len(ordered)
    page = ordered[offset_n:offset_n + size_n]
    nxt = offset_n + len(page) if offset_n + len(page) < total else None
    return {"songs": [_public_library_song(r) for r in page], "next": nxt, "total": total, "sort": sort}


def catalog_snapshot(db_path: str, user: str) -> tuple[str, dict[str, Any]] | None:
    """一次性读出全库歌曲、专辑、歌手与歌单曲目，带 Navidrome 库文件版本 ETag，供移动端本地索引与飞行模式浏览秒同步。"""
    if not db_path:
        return None
    stamp = _db_stamp(db_path)
    if stamp is None:
        return None
    etag = f'W/"nd-{stamp[0]}-{stamp[1]}-{stamp[2]}"'
    try:
        with open_navidrome_ro(db_path, timeout=2) as db:
            rows = _read_library_rows(db, user)
            if rows is None:
                return None
            uid = _nd_user_id(db, user)
            ann = _table_cols(db, "annotation")
            album_meta: dict[str, dict[str, Any]] = {}
            if uid and {"item_id", "item_type", "user_id"} <= ann:
                cols_a = ["item_id"]
                cols_a.append("COALESCE(starred, 0)" if "starred" in ann else "0")
                cols_a.append("COALESCE(play_count, 0)" if "play_count" in ann else "0")
                cols_a.append("COALESCE(play_date, '')" if "play_date" in ann else "''")
                for aid, st, pc, pd in db.execute(
                    f"SELECT {', '.join(cols_a)} FROM annotation WHERE item_type = 'album' AND user_id = ?", (uid,)
                ):
                    album_meta[str(aid)] = {"starred": bool(st), "playCount": int(pc or 0), "played": str(pd or "")}

            songs: list[dict[str, Any]] = []
            albums: dict[str, dict[str, Any]] = {}
            artists: dict[str, dict[str, Any]] = {}
            for r in rows:
                s = _public_library_song(r)
                s["playCount"] = _song_plays(r)
                created = _song_created(r)
                if created:
                    s["created"] = created
                songs.append(s)
                aid = s.get("albumId")
                if aid:
                    al = albums.get(aid)
                    if al is None:
                        am = album_meta.get(aid, {})
                        al = albums[aid] = {
                            "id": aid, "name": s["album"] or "未知专辑", "artist": s["artist"], "artistId": s.get("artistId"),
                            "year": s.get("year"), "songCount": 0, "duration": 0.0,
                            "coverArt": f"al-{aid}", "starred": am.get("starred", False),
                            "playCount": am.get("playCount", 0), "played": am.get("played", ""),
                            "created": created,
                        }
                    al["songCount"] += 1
                    al["duration"] = round(al["duration"] + float(s.get("duration") or 0), 2)
                    if created and (not al["created"] or created > al["created"]):
                        al["created"] = created
                arid = s.get("artistId")
                if arid:
                    ar = artists.get(arid)
                    if ar is None:
                        ar = artists[arid] = {
                            "id": arid, "name": s["artist"] or "未知歌手", "albumCount": 0,
                            "coverArt": f"ar-{arid}", "starred": False, "_albums": set(),
                        }
                    if aid:
                        ar["_albums"].add(aid)

            artist_list = []
            for ar in artists.values():
                albs = ar.pop("_albums")
                ar["albumCount"] = len(albs)
                artist_list.append(ar)
            artist_list.sort(key=lambda x: x["name"].casefold())
            album_list = sorted(albums.values(), key=lambda x: (x.get("played") or "", x.get("created") or "", x["name"].casefold()), reverse=True)

            playlists: list[dict[str, Any]] = []
            pl_cols = _table_cols(db, "playlist")
            pt_cols = _table_cols(db, "playlist_tracks")
            if {"id", "name"} <= pl_cols and {"playlist_id", "media_file_id"} <= pt_cols:
                where_pl: str | None
                params_pl: list[Any]
                if uid and "owner_id" in pl_cols and "public" in pl_cols:
                    where_pl, params_pl = "WHERE owner_id = ? OR COALESCE(public, 0) = 1", [uid]
                elif "public" in pl_cols:
                    where_pl, params_pl = "WHERE COALESCE(public, 0) = 1", []
                else:
                    where_pl, params_pl = None, []
                c_comment = "comment" if "comment" in pl_cols else "''"
                c_dur = "duration" if "duration" in pl_cols else "0"
                c_cnt = "song_count" if "song_count" in pl_cols else "0"
                pl_rows = (
                    db.execute(
                        f"SELECT id, name, {c_comment}, {c_dur}, {c_cnt} FROM playlist {where_pl} ORDER BY name",
                        params_pl,
                    ).fetchall()
                    if where_pl is not None
                    else []
                )
                track_map: dict[str, list[str]] = {}
                order_col = "id" if "id" in pt_cols else "rowid"
                for pid, mfid in db.execute(f"SELECT playlist_id, media_file_id FROM playlist_tracks ORDER BY playlist_id, {order_col}"):
                    track_map.setdefault(str(pid), []).append(str(mfid))
                for pid, name, comment, dur, cnt in pl_rows:
                    tids = track_map.get(str(pid), [])
                    playlists.append({
                        "id": str(pid), "name": str(name or ""), "comment": str(comment or ""),
                        "duration": float(dur or 0), "songCount": int(cnt or len(tids)),
                        "coverArt": f"pl-{pid}", "songIds": tids,
                    })
    except sqlite3.Error:
        return None
    return etag, {"version": etag, "songs": songs, "albums": album_list, "artists": artist_list, "playlists": playlists}


def conversion_files(db_path: str, *, include_saver: bool = False) -> list[SongFile]:
    """转换候选按喜欢优先、各端播放次数排序。包含 Ogg，可加上适用省流版的高码率歌曲。"""
    if not db_path:
        return []
    try:
        with open_navidrome_ro(db_path, timeout=2) as db:
            cols, fields, present = _file_columns(db)
            if not {"id", "size", "suffix"} <= cols:
                return []
            ann_cols = _table_cols(db, "annotation")
            has_starred = "starred" in ann_cols
            star_expr = "MAX(COALESCE(starred, 0))" if has_starred else "0"
            eligible = "ltrim(lower(m.suffix), '.') IN (?, ?, ?)"
            params: tuple[Any, ...] = OGG_SUFFIXES
            if include_saver and "bit_rate" in cols:
                eligible += " OR m.bit_rate > ?"
                params += (SAVER_THRESHOLD_KBPS,)
            rows = db.execute(
                f"""SELECT {fields}, COALESCE(a.plays, 0), COALESCE(a.starred, 0) FROM media_file m
                    LEFT JOIN (
                        SELECT item_id, SUM(play_count) AS plays, {star_expr} AS starred
                        FROM annotation WHERE item_type = 'media_file' GROUP BY item_id
                    ) a ON a.item_id = m.id
                    WHERE ({eligible}) AND {present}
                    ORDER BY COALESCE(a.plays, 0) DESC, m.id""", params).fetchall()
    except sqlite3.Error:
        return []
    return [
        SongFile(r[0], str(r[1] or "").lower().lstrip("."), int(r[2] or 0), int(r[3] or 0),
                 float(r[4] or 0), r[5] or "", int(r[7] or 0), bool(r[8]), str(r[6] or ""))
        for r in rows
    ]



def _remote_song_file(raw: dict[str, Any]) -> SongFile | None:
    """Read only music metadata from the same authenticated Subsonic connection."""
    sid = str(raw.get("id") or "")
    suffix = str(raw.get("suffix") or "").lower().lstrip(".")
    if not ID_RE.fullmatch(sid) or not suffix:
        return None
    try:
        size = int(raw.get("size") or 0)
        bit_rate = int(raw.get("bitRate") or 0)
        duration = float(raw.get("duration") or 0)
        plays = int(raw.get("playCount") or 0)
    except (TypeError, ValueError, OverflowError):
        return None
    if size <= 0 or not (0 <= duration <= 86400):
        return None
    return SongFile(sid, suffix, size, bit_rate, duration, str(raw.get("title") or ""), plays, bool(raw.get("starred")))


class Client:
    def __init__(self, conf: Conf, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 15.0):
        if not conf.ready:
            raise MusicError("还没连上音乐库")
        self.conf = conf
        self.given_transport = transport
        self._timeout = timeout
        self._owns_http = transport is not None
        self.http = (
            httpx.AsyncClient(base_url=conf.url, transport=transport, timeout=timeout)
            if transport is not None
            else _shared_http(conf.url, timeout, stream=False)
        )

    async def aclose(self) -> None:
        if self._owns_http:
            await self.http.aclose()
        else:
            scrub_http_pool(self.http)

    async def __aenter__(self) -> "Client":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()

    def auth(self) -> dict[str, str]:
        if self.conf.jwt_secret:
            now = int(time.time())
            if not getattr(self, "_jwt", None) or self._jwt_exp - now < 60:
                self._jwt_exp = now + 900
                with warnings.catch_warnings():   # Navidrome 自己的密钥只有 22 字节，PyJWT 会提醒长度，这里照它的来
                    warnings.simplefilter("ignore")
                    self._jwt = pyjwt.encode({"iss": "ND", "sub": self.conf.user, "uid": self.conf.user_id, "iat": now, "exp": self._jwt_exp},
                                             self.conf.jwt_secret, algorithm="HS256")
            return {"u": self.conf.user, "jwt": self._jwt, "v": API_VERSION, "c": CLIENT}
        salt = secrets.token_hex(6)
        token = hashlib.md5((self.conf.password + salt).encode()).hexdigest()
        return {"u": self.conf.user, "t": token, "s": salt, "v": API_VERSION, "c": CLIENT}

    async def call(self, method: str, **params: Any) -> dict[str, Any]:
        query = {**self.auth(), "f": "json", **{k: v for k, v in params.items() if v is not None}}
        try:
            r = await self.http.get(f"/rest/{method}", params=query)
        except (httpx.PoolTimeout, httpx.RemoteProtocolError, httpx.ConnectError, httpx.ReadError) as exc:
            if not self._owns_http:
                self.http = _shared_http(self.conf.url, self._timeout, stream=False, reset=True)
                try:
                    r = await self.http.get(f"/rest/{method}", params=query)
                except httpx.HTTPError as retry_exc:
                    raise MusicError(f"音乐库连不上：{type(retry_exc).__name__}") from retry_exc
            else:
                raise MusicError(f"音乐库连不上：{type(exc).__name__}") from exc
        except httpx.HTTPError as exc:
            raise MusicError(f"音乐库连不上：{type(exc).__name__}") from exc
        finally:
            if not self._owns_http:
                scrub_http_pool(self.http)
        try:
            body = r.json().get("subsonic-response") or {}
        except ValueError as exc:
            raise MusicError(f"音乐库返回了看不懂的内容（HTTP {r.status_code}）") from exc
        if body.get("status") != "ok":
            err = body.get("error") or {}
            if err.get("code") in (40, 41):
                raise MusicError("音乐库的用户名或密码不对")
            if err.get("code") == 70:
                raise MusicNotFound(err.get("message") or "曲库里没有这个条目")
            raise MusicError(err.get("message") or f"音乐库出错（HTTP {r.status_code}）")
        return body

    async def ping(self) -> dict[str, Any]:
        b = await self.call("ping")
        return {"server": b.get("serverVersion") or b.get("version"), "type": b.get("type")}

    async def home(self, *, library: bool = False) -> dict[str, Any]:
        async def lst(kind: str, size: int = 14) -> list[dict[str, Any]]:
            b = await self.call("getAlbumList2", type=kind, size=size)
            return [_album(a) for a in (b.get("albumList2") or {}).get("album") or []]
        if library:
            recent, newest, frequent, pls = await asyncio.gather(
                lst("recent"), lst("newest"), lst("frequent"), self.call("getPlaylists"))
            return {"recent": recent, "newest": newest, "frequent": frequent,
                    "playlists": [_playlist(p) for p in (pls.get("playlists") or {}).get("playlist") or []]}
        recent, newest, frequent, random_, pls, starred = await asyncio.gather(
            lst("recent"), lst("newest"), lst("frequent"), lst("random", 12), self.call("getPlaylists"), self.call("getStarred2"))
        st = starred.get("starred2") or {}
        return {"recent": recent, "newest": newest, "frequent": frequent, "random": random_,
                "playlists": [_playlist(p) for p in (pls.get("playlists") or {}).get("playlist") or []],
                "starred_songs": [_song(s) for s in _as_list(st.get("song")) if isinstance(s, dict)],
                "starred_albums": [_album(a) for a in _as_list(st.get("album")) if isinstance(a, dict)]}

    async def play_counts(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """曲库自己记的常听和最近听（各端合计）：只交出专辑名、歌手、次数。"""
        async def lst(kind: str, size: int) -> list[dict[str, Any]]:
            b = await self.call("getAlbumList2", type=kind, size=size)
            return [{"name": a.get("name") or a.get("title") or "", "artist": a.get("artist") or "", "playCount": a.get("playCount") or 0}
                    for a in (b.get("albumList2") or {}).get("album") or []]
        frequent, recent = await asyncio.gather(lst("frequent", 50), lst("recent", 8))
        return frequent, recent

    async def song(self, song_id: str) -> dict[str, Any]:
        """一首歌的资料和曲库的播放次数。"""
        s = (await self.call("getSong", id=check_id(song_id))).get("song") or {}
        return _song_stat(s) | {"genre": s.get("genre") or ""}

    async def artist_songs(self, name: str) -> list[dict[str, Any]]:
        """某位歌手的歌（按名字搜，只留歌手名完全一致的），带曲库的播放次数。"""
        b = (await self.call("search3", query=name, artistCount=0, albumCount=0, songCount=60)).get("searchResult3") or {}
        return [_song_stat(s) for s in b.get("song") or [] if (s.get("artist") or s.get("displayArtist")) == name]

    async def random_songs(self, size: int = 60) -> list[dict[str, Any]]:
        b = (await self.call("getRandomSongs", size=max(1, min(200, size)))).get("randomSongs") or {}
        return [_song_stat(s) for s in b.get("song") or []]

    async def starred_songs(self) -> list[dict[str, Any]]:
        b = (await self.call("getStarred2")).get("starred2") or {}
        return [_song_stat(s) for s in _as_list(b.get("song")) if isinstance(s, dict)]

    async def search(self, q: str) -> dict[str, Any]:
        b = (await self.call("search3", query=q, artistCount=6, albumCount=12, songCount=30)).get("searchResult3") or {}
        return {"artists": [_artist(a) for a in b.get("artist") or []], "albums": [_album(a) for a in b.get("album") or []],
                "songs": [_song(s) for s in b.get("song") or []]}

    async def album(self, album_id: str) -> dict[str, Any]:
        a = (await self.call("getAlbum", id=check_id(album_id))).get("album") or {}
        return {"album": _album(a), "songs": [_song(s) for s in a.get("song") or []]}

    async def artist(self, artist_id: str) -> dict[str, Any]:
        a = (await self.call("getArtist", id=check_id(artist_id))).get("artist") or {}
        return {"artist": _artist(a), "albums": [_album(x) for x in a.get("album") or []]}

    async def playlist(self, playlist_id: str) -> dict[str, Any]:
        p = (await self.call("getPlaylist", id=check_id(playlist_id))).get("playlist") or {}
        return {"playlist": _playlist(p), "songs": [_song(s) for s in p.get("entry") or []]}

    async def lyrics(self, song_id: str) -> dict[str, Any]:
        """OpenSubsonic songLyrics：优先有时间轴的那份；标成纯文本但行里带 [mm:ss.xx] 的也兜底解析成时间轴。"""
        b = await self.call("getLyricsBySongId", id=check_id(song_id))
        items = (b.get("lyricsList") or {}).get("structuredLyrics") or []
        if not items:
            return {"synced": False, "lines": []}
        best = next((x for x in items if x.get("synced")), items[0])
        raw_lines = best.get("line") or []
        if best.get("synced") and any(ln.get("start") is not None for ln in raw_lines):
            offset = int(best.get("offset") or 0)
            lines = []
            for ln in raw_lines:
                start = ln.get("start")
                t = max(0, int(start) - offset) if start is not None else None
                item = {"t": t, "text": ln.get("value") or ""}
                if t is not None and ln.get("end") is not None:
                    item["d"] = max(0, int(ln["end"]) - offset - t)
                lines.append(item)
            return {"synced": True, "lines": lines}
        parsed = parse_lrc_text([ln.get("value") or "" for ln in raw_lines])
        if parsed["synced"]:
            return parsed
        return {"synced": False, "lines": [{"t": None, "text": ln.get("value") or ""} for ln in raw_lines]}

    # ---------- 整个曲库的列表（2026-11-12：新空间听歌页要能翻到每一张专辑、每一位歌手、每一首歌） ----------
    ALBUM_SORTS = {"recent": "recent", "newest": "newest", "frequent": "frequent", "name": "alphabeticalByName",
                   "artist": "alphabeticalByArtist", "year": "byYear"}
    SONG_SORTS = SONG_SORTS

    async def albums(self, sort: str = "recent", offset: int = 0, size: int = 48) -> dict[str, Any]:
        """一页专辑。next 是下一页从哪开始，没有下一页是 None。"""
        kind = self.ALBUM_SORTS.get(sort, "recent")
        extra = {"fromYear": 2100, "toYear": 1900} if kind == "byYear" else {}      # 新的在前
        b = await self.call("getAlbumList2", type=kind, size=size, offset=offset, **extra)
        albums = [_album(a) for a in (b.get("albumList2") or {}).get("album") or []]
        return {"albums": albums, "next": offset + len(albums) if len(albums) >= size else None}

    async def artists(self) -> dict[str, Any]:
        b = await self.call("getArtists")
        return {"artists": [_artist(a) for idx in (b.get("artists") or {}).get("index") or [] for a in idx.get("artist") or []]}

    def _index_key(self) -> str:
        # 测试里每次换一个假网关（transport 对象），缓存跟着换；真连曲库时按地址和用户记一小会儿
        if self.given_transport is not None:
            return f"tr:{id(self.given_transport)}|{self.conf.user}"
        return f"live:{self.conf.url}|{self.conf.user}"

    async def library_song_count(self) -> int | None:
        """曲库扫过多少首。接口没有这个数就 None，不拿失败当 0。"""
        try:
            n = ((await self.call("getScanStatus")).get("scanStatus") or {}).get("count")
            return int(n) if n is not None and int(n) >= 0 else None
        except (MusicError, TypeError, ValueError):
            return None

    async def _search_song_page(self, offset: int, size: int) -> list[dict[str, Any]]:
        b = (await self.call("search3", query="", artistCount=0, albumCount=0, songCount=size, songOffset=offset)).get("searchResult3") or {}
        return [s for s in _as_list(b.get("song")) if isinstance(s, dict)]

    async def _all_songs(self) -> list[dict[str, Any]]:
        """把曲库里的歌拉全，供按名称 / 最近加入 / 常听排序后切片。
        有的服务端把单次条数封在 100，或者根本不理 offset、每次都交同一页：条数不够就改按它实际给的步长继续，
        交回来的全是已经见过的就停，避免把同一百首无限接下去。"""
        key = self._index_key()
        hit = _SONG_INDEX.get(key)
        if hit and time.monotonic() - hit[0] < _SONG_INDEX_TTL:
            return hit[1]
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        offset, ask = 0, 500
        while offset < _LIBRARY_WALK_CAP:
            batch = await self._search_song_page(offset, ask)
            fresh: list[dict[str, Any]] = []
            for s in batch:
                sid = str(s.get("id") or "")
                if not sid or sid in seen:
                    continue
                seen.add(sid)
                fresh.append(s)
            if not fresh:
                break
            rows.extend(fresh)
            got = len(batch)
            offset += got if got else ask
            if got < ask:
                ask = max(1, got)
        if len(_SONG_INDEX) > 8:
            _SONG_INDEX.clear()
        _SONG_INDEX[key] = (time.monotonic(), rows)
        return rows

    async def songs(
        self,
        offset: int = 0,
        size: int = 100,
        sort: str = "name",
        seed: int = 0,
        *,
        exclude: Callable[[dict[str, Any]], bool] | None = None,
    ) -> dict[str, Any]:
        """一页歌曲。sort：random 洗一批（种子只对本地库翻页有用，走 Subsonic 时每次都是新的一批）/ newest / frequent / name。"""
        sort = sort if sort in SONG_SORTS else "name"
        offset_n, size_n = max(0, int(offset)), max(1, min(200, int(size)))
        seed_n = int(seed or 0) & 0x7FFFFFFF
        if sort == "random":
            params: dict[str, Any] = {"size": size_n}
            if seed_n:
                params["seed"] = seed_n          # Navidrome 会忽略不认识的参数；测试用它区分两次换一批
            raw = (await self.call("getRandomSongs", **params)).get("randomSongs") or {}
            songs = [
                _song(s) for s in _as_list(raw.get("song"))
                if isinstance(s, dict) and (exclude is None or not exclude(s))
            ]
            return {"songs": songs, "next": None, "total": await self.library_song_count(), "sort": "random"}
        ordered = order_songs(await self._all_songs(), sort, seed_n)
        page = ordered[offset_n:offset_n + size_n]
        indexed = len(ordered)
        nxt = offset_n + len(page) if offset_n + len(page) < indexed else None
        scan = await self.library_song_count()
        total = scan if isinstance(scan, int) and scan >= indexed else indexed
        return {"songs": [_song(s) for s in page], "next": nxt, "total": total, "sort": sort}

    # ---------- 歌单：新建、改名、删除、加歌、移出（按歌单编号） ----------
    async def create_playlist(self, name: str) -> dict[str, Any]:
        b = await self.call("createPlaylist", name=name)
        return _playlist(b.get("playlist") or {})

    async def rename_playlist(self, playlist_id: str, name: str) -> None:
        await self.call("updatePlaylist", playlistId=check_id(playlist_id), name=name)

    async def delete_playlist(self, playlist_id: str) -> None:
        await self.call("deletePlaylist", id=check_id(playlist_id))

    async def playlist_add(self, playlist_id: str, song_ids: list[str]) -> int:
        """把歌加进歌单，已经在里面的不重复加；大批量分批提交避免单次 query 超长。返回新加了几首。"""
        pid, ids = check_id(playlist_id), [check_id(i) for i in song_ids]
        have = {s.get("id") for s in ((await self.call("getPlaylist", id=pid)).get("playlist") or {}).get("entry") or []}
        new = [i for i in dict.fromkeys(ids) if i not in have]
        for start in range(0, len(new), 100):
            chunk = new[start:start + 100]
            r = await self.http.get("/rest/updatePlaylist", params=[*{**self.auth(), "f": "json", "playlistId": pid}.items(), *[("songIdToAdd", i) for i in chunk]])
            if ((r.json().get("subsonic-response") or {}).get("status")) != "ok":
                raise MusicError("没加进歌单")
        return len(new)

    async def playlist_remove(self, playlist_id: str, index: int, song_id: str) -> bool:
        """把歌单里第 index 首移出。那个位置上不是这首歌（歌单在别处被改过）就不动，返回 False。"""
        pid = check_id(playlist_id)
        entries = ((await self.call("getPlaylist", id=pid)).get("playlist") or {}).get("entry") or []
        if not (0 <= index < len(entries)) or entries[index].get("id") != song_id:
            return False
        await self.call("updatePlaylist", playlistId=pid, songIndexToRemove=index)
        return True

    async def _native_token(self) -> str:
        """Navidrome 原生网页 API 的短期令牌。内部直连已有签名密钥时直接签；否则用服务端保存的账号走 /auth/login。
        令牌只留在这一次客户端对象里，不落盘、不进日志。"""
        if self.conf.jwt_secret:
            return str(self.auth()["jwt"])
        if not self.conf.password:
            raise MusicError("曲库缺少网页接口登录方式，暂时不能调整歌单顺序")
        try:
            r = await self.http.post("/auth/login", json={"username": self.conf.user, "password": self.conf.password})
        except httpx.HTTPError as exc:
            raise MusicError(f"音乐库连不上：{type(exc).__name__}") from exc
        finally:
            if not self._owns_http:
                scrub_http_pool(self.http)
        if r.status_code != 200:
            raise MusicError("音乐库网页接口登录失败，暂时不能调整歌单顺序")
        try:
            token = str(r.json().get("token") or "")
        except ValueError as exc:
            raise MusicError("音乐库网页接口返回了看不懂的内容") from exc
        if not token:
            raise MusicError("音乐库网页接口登录失败，暂时不能调整歌单顺序")
        return token

    async def playlist_move(self, playlist_id: str, from_index: int, to_index: int) -> None:
        """用 Navidrome 原生网页 API 做一次持久重排（原生 UI 同源能力；Subsonic 没有重排）。
        只负责按位置提交一次；调用方负责提交前后校验顺序版本，结果不明不重发。"""
        pid = check_id(playlist_id)
        token = await self._native_token()
        try:
            # 原生接口的位置是 1 起始，insert_before 在 Go 结构里也是字符串数字；
            # 对外这个方法的 from/to 仍是箱庭 API 和客户端使用的 0 起始最终位置。
            r = await self.http.put(f"/api/playlist/{pid}/tracks/{from_index + 1}", json={"insert_before": str(to_index + 1)},
                                    headers={"X-ND-Authorization": f"Bearer {token}"})
        except httpx.HTTPError as exc:
            raise MusicError(f"音乐库连不上：{type(exc).__name__}") from exc
        finally:
            if not self._owns_http:
                scrub_http_pool(self.http)
        if r.status_code in (401, 403):
            raise MusicError("音乐库不允许调整这张歌单顺序")
        if r.status_code == 404:
            raise MusicNotFound("曲库里没有这张歌单")
        if r.status_code != 200:
            raise MusicError(f"音乐库没能调整歌单顺序（HTTP {r.status_code}）")

    async def add_to_playlist(self, name: str, song_ids: list[str], comment: str = "") -> str:
        """把歌加进一张歌单，没有就建。返回歌单编号。"""
        ids = [check_id(i) for i in song_ids]
        lists = (await self.call("getPlaylists")).get("playlists", {}).get("playlist") or []
        found = next((p for p in lists if p.get("name") == name), None)
        if not found:
            r = await self.http.get("/rest/createPlaylist", params=[*{**self.auth(), "f": "json", "name": name}.items(), *[("songId", i) for i in ids]])
            sub = (r.json().get("subsonic-response") or {})
            if sub.get("status") != "ok":
                err = (sub.get("error") or {}).get("message") or "没能建好歌单"
                raise MusicError(str(err))
            pid = str((sub.get("playlist") or {}).get("id") or "")
            if not pid:
                raise MusicError("建歌单成功但缺少歌单编号")
            return pid
        have = {s.get("id") for s in ((await self.call("getPlaylist", id=found["id"])).get("playlist") or {}).get("entry") or []}
        new = [i for i in ids if i not in have]
        if new:
            r = await self.http.get("/rest/updatePlaylist", params=[*{**self.auth(), "f": "json", "playlistId": found["id"]}.items(), *[("songIdToAdd", i) for i in new]])
            sub = (r.json().get("subsonic-response") or {})
            if sub.get("status") != "ok":
                err = (sub.get("error") or {}).get("message") or "没加进歌单"
                raise MusicError(str(err))
        return str(found["id"])

    async def remove_from_playlist(self, name: str, song_id: str) -> None:
        lists = (await self.call("getPlaylists")).get("playlists", {}).get("playlist") or []
        found = next((p for p in lists if p.get("name") == name), None)
        if not found:
            return
        entries = ((await self.call("getPlaylist", id=found["id"])).get("playlist") or {}).get("entry") or []
        for i, s in enumerate(entries):
            if s.get("id") == song_id:
                await self.call("updatePlaylist", playlistId=found["id"], songIndexToRemove=i)
                return

    async def star(self, song_id: str, on: bool, kind: str = "id") -> None:
        field = {"album": "albumId", "artist": "artistId"}.get(kind, "id")
        await self.call("star" if on else "unstar", **{field: check_id(song_id)})

    async def scrobble(self, song_id: str) -> None:
        await self.call("scrobble", id=check_id(song_id), submission="true")

    async def stream(self, song_id: str, user_agent: str, range_header: str | None = None) -> httpx.Response:
        """网关回 302（115 直链）就原样交出跳转；直连 Navidrome 时回音频本身（调用方负责流式转发和关闭）。"""
        query = {**self.auth(), "id": check_id(song_id)}
        # Prefer byte-addressable identity audio; a proxy still preserves any
        # encoding returned by an upstream that ignores this preference.
        headers = {"User-Agent": user_agent or "Mozilla/5.0", "Accept-Encoding": "identity"}
        if range_header:
            headers["Range"] = range_header
        stream_http = self.http if self._owns_http else _shared_http(self.conf.url, self._timeout, stream=True)
        try:
            req = stream_http.build_request("GET", "/rest/stream", params=query, headers=headers)
            return await stream_http.send(req, stream=True, follow_redirects=False)
        except (httpx.PoolTimeout, httpx.RemoteProtocolError, httpx.ConnectError, httpx.ReadError) as exc:
            if not self._owns_http:
                stream_http = _shared_http(self.conf.url, self._timeout, stream=True, reset=True)
                try:
                    req = stream_http.build_request("GET", "/rest/stream", params=query, headers=headers)
                    return await stream_http.send(req, stream=True, follow_redirects=False)
                except httpx.HTTPError as retry_exc:
                    raise MusicError(f"音乐库连不上：{type(retry_exc).__name__}") from retry_exc
            raise MusicError(f"音乐库连不上：{type(exc).__name__}") from exc
        except httpx.HTTPError as exc:
            raise MusicError(f"音乐库连不上：{type(exc).__name__}") from exc
        finally:
            if not self._owns_http:
                scrub_http_pool(stream_http)

    async def source_revision(self, info: SongFile) -> str | None:
        if not music_revision.supported(self.conf.url):
            return None
        source_path = info.source_path or await asyncio.to_thread(gateway_source_path, info.id, info.size)
        return await music_revision.read(self.http, self.conf.url, source_path, info.size)

    async def song_file(self, song_id: str) -> SongFile | None:
        try:
            raw = (await self.call("getSong", id=check_id(song_id))).get("song") or {}
        except MusicNotFound:
            return None
        item = _remote_song_file(raw)
        return item if item is not None and item.id == song_id else None

    async def conversion_files(self, *, include_saver: bool = False) -> list[SongFile]:
        files = [
            item for raw in await self._all_songs()
            if (item := _remote_song_file(raw)) is not None
            and (item.suffix in OGG_SUFFIXES or (include_saver and item.bit_rate > SAVER_THRESHOLD_KBPS))
        ]
        return sorted(files, key=lambda item: (not item.starred, -item.plays, item.id))

    async def file_info(self, song_id: str) -> tuple[str, int]:
        """这首歌文件的格式（后缀）和大小，判断要不要给 Safari 内核换封装用。"""
        s = (await self.call("getSong", id=check_id(song_id))).get("song") or {}
        try:
            size = int(s.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        return str(s.get("suffix") or "").lower(), size

    async def cover(self, cover_id: str, size: int) -> tuple[bytes, str]:
        cid = check_cover_id(cover_id)
        bounded_size = max(48, min(1200, int(size)))
        try:
            r = await self.http.get("/rest/getCoverArt", params={**self.auth(), "id": cid, "size": bounded_size}, follow_redirects=True)
            if r.status_code == 503 or (r.status_code == 404 and r.headers.get("x-music-artwork") == "pending"):
                await asyncio.sleep(1.1)
                r = await self.http.get("/rest/getCoverArt", params={**self.auth(), "id": cid, "size": bounded_size}, follow_redirects=True)
        except httpx.HTTPError as exc:
            raise MusicError(f"封面取不到：{type(exc).__name__}") from exc
        ctype = r.headers.get("content-type", "")
        if r.status_code != 200 or not ctype.startswith("image/"):
            raise MusicError("没有封面")
        if len(r.content) > 6 * 1024 * 1024:
            raise MusicError("封面太大")
        return r.content, ctype
