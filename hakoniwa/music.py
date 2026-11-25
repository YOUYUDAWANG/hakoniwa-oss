"""音乐库（2026-11-08）：桌面形态的内置音乐应用「音栖」接 cloud_server 上的 Navidrome。

走 navidrome-cloud-gateway（127.0.0.1:4535，和音栖 App 同一个入口）：列表、搜索、歌单、收藏、歌词走 Subsonic API；
播放时网关先向 Navidrome 核对这首歌，再 302 到和 User-Agent 绑定的 115 直链，所以这里带上浏览器的 UA 去要跳转，
把跳转交给浏览器，音频由浏览器直接从 CDN 拉（拖动进度用 HTTP Range）。
两种连法（2026-11-08 需求说明：「系统的内部打通，能不能就不要总是各种密钥」）：
- 内部直连（默认）：人生和 Navidrome 在同一台 cloud_server 上。只读打开 Navidrome 的库，取它自己签 JWT 用的密钥（库里用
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
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import asyncpg
import httpx
import jwt as pyjwt
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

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
LRC_META_RE = re.compile(r"^\[[a-zA-Z]{2,8}:.*\]$")


def parse_lrc_text(lines_in: list[str]) -> dict[str, Any]:
    """兜底解析内嵌在纯文本歌词里的 [mm:ss.xx] 标签（新入库翻唱/网易云歌词常被存成 unsynced 纯文本）。"""
    timed: list[tuple[int, str]] = []
    plain: list[str] = []
    for raw in lines_in:
        for part in str(raw or "").splitlines():
            s = part.strip()
            if not s or LRC_META_RE.match(s):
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
        return {"synced": True, "lines": [{"t": t, "text": txt} for t, txt in timed]}
    return {"synced": False, "lines": [{"t": None, "text": txt} for txt in plain]}


class MusicError(Exception):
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
    return {"id": sid, "title": s.get("title") or "", "artist": s.get("artist") or s.get("displayArtist") or "", "artistId": s.get("artistId"),
            "album": s.get("album") or "", "albumId": aid, "duration": s.get("duration"), "track": s.get("track"),
            "coverArt": cover, "suffix": s.get("suffix"), "bitRate": s.get("bitRate"), "year": s.get("year"),
            "starred": bool(s.get("starred"))}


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
_MF_FIELDS = ("title", "artist", "artist_id", "album", "album_id", "duration", "track_number", "year", "suffix", "bit_rate", "created_at")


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
    if name not in ("media_file", "annotation", "user"):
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
    })


_LIBRARY_PAGE_CACHE: OrderedDict[tuple[str, int, int, int, str, str, int], tuple[float, list[dict[str, Any]]]] = OrderedDict()
_LIBRARY_PAGE_TTL = 30.0
_LIBRARY_PAGE_CAP = 8

_FILE_INFO_CACHE: OrderedDict[tuple[str, int, int, int, str], tuple[float, tuple[str, int]]] = OrderedDict()
_FILE_INFO_TTL = 60.0
_FILE_INFO_CAP = 512

_SHARED_HTTP: OrderedDict[tuple[int, str, float], httpx.AsyncClient] = OrderedDict()
_SHARED_HTTP_CAP = 16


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


def _shared_http(url: str, timeout: float) -> httpx.AsyncClient:
    key = (_loop_key(), url, float(timeout))
    hit = _SHARED_HTTP.get(key)
    if hit is not None and not hit.is_closed:
        _SHARED_HTTP.move_to_end(key)
        return hit
    client = httpx.AsyncClient(
        base_url=url,
        timeout=timeout,
        limits=httpx.Limits(max_connections=40, max_keepalive_connections=20, keepalive_expiry=60.0),
    )
    _SHARED_HTTP[key] = client
    while len(_SHARED_HTTP) > _SHARED_HTTP_CAP:
        _SHARED_HTTP.popitem(last=False)
    return client


def song_file_info(db_path: str, song_id: str) -> tuple[str, int] | None:
    """只读查本地 navidrome.db 里单首歌的文件后缀与大小（Safari 播曲库歌免打一次 Subsonic getSong）。读不到返回 None。"""
    if not db_path or not song_id:
        return None
    stamp = _db_stamp(db_path)
    if stamp is None:
        return None
    now = time.monotonic()
    ck = (db_path, stamp[0], stamp[1], stamp[2], song_id)
    hit = _FILE_INFO_CACHE.get(ck)
    if hit is not None and now - hit[0] < _FILE_INFO_TTL:
        _FILE_INFO_CACHE.move_to_end(ck)
        return hit[1]
    try:
        with open_navidrome_ro(db_path, timeout=2) as db:
            mf = _table_cols(db, "media_file")
            if "id" not in mf or "suffix" not in mf:
                return None
            size_col = "size" if "size" in mf else "0"
            where_missing = " AND COALESCE(missing, 0) = 0" if "missing" in mf else ""
            row = db.execute(f"SELECT suffix, {size_col} FROM media_file WHERE id=?{where_missing}", (song_id,)).fetchone()
    except sqlite3.Error:
        return None
    if not row:
        return None
    try:
        size = int(row[1] or 0)
    except (TypeError, ValueError):
        size = 0
    val = (str(row[0] or "").lower(), size)
    _FILE_INFO_CACHE[ck] = (now, val)
    _FILE_INFO_CACHE.move_to_end(ck)
    while len(_FILE_INFO_CACHE) > _FILE_INFO_CAP:
        _FILE_INFO_CACHE.popitem(last=False)
    return val


def library_songs(db_path: str, user: str, offset: int = 0, size: int = 100, sort: str = "name", seed: int = 0) -> dict[str, Any] | None:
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
    ck = (db_path, stamp[0], stamp[1], stamp[2], user or "", sort, eff_seed)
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
        ordered = order_songs(rows, sort, eff_seed)
        _LIBRARY_PAGE_CACHE[ck] = (now, ordered)
        _LIBRARY_PAGE_CACHE.move_to_end(ck)
        while len(_LIBRARY_PAGE_CACHE) > _LIBRARY_PAGE_CAP:
            _LIBRARY_PAGE_CACHE.popitem(last=False)
    total = len(ordered)
    page = ordered[offset_n:offset_n + size_n]
    nxt = offset_n + len(page) if offset_n + len(page) < total else None
    return {"songs": [_public_library_song(r) for r in page], "next": nxt, "total": total, "sort": sort}


def ogg_files(db_path: str) -> list[dict[str, Any]]:
    """曲库里所有 Ogg（Opus / Vorbis）的歌：编号、文件大小、歌名、时长（秒，带小数），各端播放次数多的在前。只读打开 Navidrome 的库。
    给 Safari 内核换 WebM 用（见 music_remux）：workstation_3 按这个顺序一首首换。读不到就是空的。"""
    if not db_path:
        return []
    try:
        with open_navidrome_ro(db_path, timeout=2) as db:
            rows = db.execute(
                """SELECT m.id, m.size, m.title, m.duration FROM media_file m
                   LEFT JOIN (SELECT item_id, SUM(play_count) AS plays FROM annotation WHERE item_type = 'media_file' GROUP BY item_id) a
                     ON a.item_id = m.id
                   WHERE lower(m.suffix) IN ('ogg', 'opus', 'oga') AND (m.missing = 0 OR m.missing IS NULL)
                   ORDER BY COALESCE(a.plays, 0) DESC, m.id""").fetchall()
    except sqlite3.Error:
        return []
    return [{"id": r[0], "size": int(r[1] or 0), "title": r[2] or "", "duration": float(r[3] or 0)} for r in rows]


class Client:
    def __init__(self, conf: Conf, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 15.0):
        if not conf.ready:
            raise MusicError("还没连上音乐库")
        self.conf = conf
        self.given_transport = transport
        self._owns_http = transport is not None
        self.http = (
            httpx.AsyncClient(base_url=conf.url, transport=transport, timeout=timeout)
            if transport is not None
            else _shared_http(conf.url, timeout)
        )

    async def aclose(self) -> None:
        if self._owns_http:
            await self.http.aclose()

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
        except httpx.HTTPError as exc:
            raise MusicError(f"音乐库连不上：{type(exc).__name__}") from exc
        try:
            body = r.json().get("subsonic-response") or {}
        except ValueError as exc:
            raise MusicError(f"音乐库返回了看不懂的内容（HTTP {r.status_code}）") from exc
        if body.get("status") != "ok":
            err = body.get("error") or {}
            if err.get("code") in (40, 41):
                raise MusicError("音乐库的用户名或密码不对")
            raise MusicError(err.get("message") or f"音乐库出错（HTTP {r.status_code}）")
        return body

    async def ping(self) -> dict[str, Any]:
        b = await self.call("ping")
        return {"server": b.get("serverVersion") or b.get("version"), "type": b.get("type")}

    async def home(self) -> dict[str, Any]:
        async def lst(kind: str, size: int = 14) -> list[dict[str, Any]]:
            b = await self.call("getAlbumList2", type=kind, size=size)
            return [_album(a) for a in (b.get("albumList2") or {}).get("album") or []]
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
            return {"synced": True, "lines": [{"t": ln.get("start"), "text": ln.get("value") or ""} for ln in raw_lines]}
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

    async def songs(self, offset: int = 0, size: int = 100, sort: str = "name", seed: int = 0) -> dict[str, Any]:
        """一页歌曲。sort：random 洗一批（种子只对本地库翻页有用，走 Subsonic 时每次都是新的一批）/ newest / frequent / name。"""
        sort = sort if sort in SONG_SORTS else "name"
        offset_n, size_n = max(0, int(offset)), max(1, min(200, int(size)))
        seed_n = int(seed or 0) & 0x7FFFFFFF
        if sort == "random":
            params: dict[str, Any] = {"size": size_n}
            if seed_n:
                params["seed"] = seed_n          # Navidrome 会忽略不认识的参数；测试用它区分两次换一批
            raw = (await self.call("getRandomSongs", **params)).get("randomSongs") or {}
            songs = [_song(s) for s in _as_list(raw.get("song")) if isinstance(s, dict)]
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

    async def add_to_playlist(self, name: str, song_ids: list[str], comment: str = "") -> str:
        """把歌加进一张歌单，没有就建。返回歌单编号。"""
        ids = [check_id(i) for i in song_ids]
        lists = (await self.call("getPlaylists")).get("playlists", {}).get("playlist") or []
        found = next((p for p in lists if p.get("name") == name), None)
        if not found:
            created = (await self.http.get("/rest/createPlaylist", params=[*{**self.auth(), "f": "json", "name": name}.items(), *[("songId", i) for i in ids]])).json()
            return str(((created.get("subsonic-response") or {}).get("playlist") or {}).get("id") or "")
        have = {s.get("id") for s in ((await self.call("getPlaylist", id=found["id"])).get("playlist") or {}).get("entry") or []}
        new = [i for i in ids if i not in have]
        if new:
            await self.http.get("/rest/updatePlaylist", params=[*{**self.auth(), "f": "json", "playlistId": found["id"]}.items(), *[("songIdToAdd", i) for i in new]])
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
        headers = {"User-Agent": user_agent or "Mozilla/5.0"}
        if range_header:
            headers["Range"] = range_header
        try:
            req = self.http.build_request("GET", "/rest/stream", params=query, headers=headers)
            return await self.http.send(req, stream=True, follow_redirects=False)
        except httpx.HTTPError as exc:
            raise MusicError(f"音乐库连不上：{type(exc).__name__}") from exc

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
