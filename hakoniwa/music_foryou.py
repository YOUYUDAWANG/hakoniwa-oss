"""听歌页的「为你」（2026-11-18）：推荐管线（music_recs）给人看的两个入口。

- 今日一批：她（模型）每天从各家候选里挑一张歌单、写一句题记。一天一份存在 music_foryou，按日期认，
  不按登录设备的名字拆开（Mac 上挑好的，Android 或只读旁观打开还是这一份）。打开页面直接给；
  当天还没有时由页面来要一次（要等模型十几二十秒，所以不在读接口里顺手生成）。「换一批」重挑并盖掉当天那份。
- 新发现：各家推荐和曲库里他没听过的歌，按和他口味的贴近程度排。这一份是程序合出来的，不算她挑的，页面上也不这么写。

2026-12-06 起两样都先用 YouTube Music 原生的（需求：「今日精选和新发现也换成ytm的」）：今日精选 = 首页「毎日のおすすめ」那张 mix，
新发现 = 「ニューリリースミックス」。YTM 没连上、取不到时才退回上面箱庭自己挑的做法。"""

from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta
from typing import Any

from . import clock, music_picks, music_recs, music_title_clean

DAILY_COUNT = 20           # 今日一批几首
DAILY_POOL = 90            # 给她挑的候选数
FRESH_COUNT = 30           # 新发现几首
FRESH_POOL = 72
FRESH_TTL = 600.0          # 新发现多久重合一次（秒）
LINE_MAX = music_picks.LINE_MAX   # 与 music_picks 对齐，不再上游下游各自截断
_FRESH: dict[str, tuple[float, str, list[dict[str, Any]]]] = {}
_KEEP = ("id", "title", "artist", "artistId", "album", "albumId", "onlineAlbumId", "coverArt", "duration",
         "suffix", "bitRate", "size", "trackGain", "trackPeak", "albumGain", "albumPeak",
         "starred", "provider", "sourceLabel", "online", "why", "novel", "new_artist", "reasonTag",
         "recBatch", "recSurface")   # 后两项：这一首是哪一批、从哪个入口推给他的（网页报播放时带回来）


def song_view(song: dict[str, Any]) -> dict[str, Any]:
    """页面和播放器要的那几项，加一句来源（note）和极简短标（reasonTag）。"""
    out = {k: song[k] for k in _KEEP if song.get(k) not in (None, "")}
    routes = [music_recs.ROUTES[r][0] for r in song.get("routes") or [] if r in music_recs.ROUTES]
    if routes:
        if not out.get("reasonTag"):
            out["reasonTag"] = music_recs.reason_tag(song)
        out["note"] = ("没听过的歌手 · " if song.get("new_artist") and song.get("novel") else "") + "、".join(routes)
    return out


async def daily(conn: Any, day: date) -> dict[str, Any] | None:
    """这一天已经挑好的那一份。身份字符串不参与查找。旧数据若同一天有多行，读最早写下的那行。"""
    row = await conn.fetchrow(
        """SELECT songs, line, created_at FROM music_foryou
           WHERE day=$1 ORDER BY created_at ASC, owner ASC LIMIT 1""",
        day)
    if not row:
        return None
    songs = row["songs"] if isinstance(row["songs"], list) else json.loads(row["songs"] or "[]")
    return {"day": day.isoformat(), "songs": songs, "line": row["line"], "created_at": row["created_at"].isoformat()}


async def save_daily(conn: Any, owner: str, day: date, songs: list[dict[str, Any]], line: str, usage: dict[str, Any]) -> dict[str, Any]:
    """写下或盖掉这一天的那一份。这一天已经有行（也许记在另一台设备名下）就改那些行，不另插一行。"""
    views = [song_view(s) for s in songs]
    clipped = str(line or "").strip()[:LINE_MAX]
    payload, used = json.dumps(views, ensure_ascii=False), json.dumps(usage, ensure_ascii=False)
    updated = await conn.execute(
        "UPDATE music_foryou SET songs=$2::jsonb, line=$3, usage=$4::jsonb, created_at=now() WHERE day=$1",
        day, payload, clipped, used)
    if updated == "UPDATE 0":
        await conn.execute(
            """INSERT INTO music_foryou(owner, day, songs, line, usage) VALUES ($1, $2, $3::jsonb, $4, $5::jsonb)
               ON CONFLICT (owner, day) DO UPDATE SET songs=EXCLUDED.songs, line=EXCLUDED.line, usage=EXCLUDED.usage, created_at=now()""",
            owner, day, payload, clipped, used)
    return {"day": day.isoformat(), "songs": views, "line": clipped}


def fresh_cached(owner: str, style: str = "", day: date | None = None) -> list[dict[str, Any]] | None:
    hit = _FRESH.get(f"{owner}|{style}")
    if not hit:
        return None
    day_iso = (day or clock.today()).isoformat()
    return hit[2] if hit[1] == day_iso and time.monotonic() - hit[0] < FRESH_TTL else None


def clear_fresh(owner: str, style: str = "") -> None:
    if style:
        _FRESH.pop(f"{owner}|{style}", None)
    else:
        for k in [k for k in _FRESH if k.startswith(f"{owner}|")]:
            _FRESH.pop(k, None)


def keep_fresh(owner: str, songs: list[dict[str, Any]], style: str = "", day: date | None = None) -> list[dict[str, Any]]:
    """把一份已经整理好的新发现记作当前这一份（比如调用方给它每首标上批次之后）。"""
    _FRESH[f"{owner}|{style}"] = (time.monotonic(), (day or clock.today()).isoformat(), songs)
    return songs


async def shown_recent(conn: Any, owner: str, surface: str, local_now: datetime, *, days: int = 7) -> list[dict[str, Any]]:
    """按入口读取近 days 天（含今天）已发出的曲目，最近一批的最后一首在最前，跨天和重启后也能续接且不重推。"""
    span = max(1, int(days))
    since = (local_now - timedelta(days=span - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    rows = await conn.fetch(
        """SELECT song_id AS id, title, artist FROM music_rec_picks p
           WHERE owner=$1 AND surface=$2 AND created_at >= $3 ORDER BY p.id DESC""",
        owner, surface, since)
    return [dict(row) for row in rows]


async def shown_today(conn: Any, owner: str, surface: str, local_now: datetime) -> list[dict[str, Any]]:
    """按入口读取当天已发出的曲目，最近一批的最后一首在最前，重启或换设备后也能接上。"""
    return await shown_recent(conn, owner, surface, local_now, days=1)


async def recent_daily_songs(conn: Any, day: date, *, days: int = 7, ytm_only: bool = False) -> list[dict[str, Any]]:
    """读取过去 days 天（不含今天）已保存的今日精选曲目，最近一天最后一首在最前，防止周更歌单跨天原样重推。
    ytm_only=True 时仅返回来自 YTM mix（usage.mode=='ytm'）的天数，用于安全续接 after 游标，避免回退天数污染游标。"""
    span = max(1, int(days))
    since = day - timedelta(days=span)
    rows = await conn.fetch(
        """SELECT songs, usage FROM music_foryou
           WHERE day >= $1 AND day < $2 ORDER BY day DESC, created_at DESC""",
        since, day)
    out: list[dict[str, Any]] = []
    for row in rows:
        if ytm_only:
            raw_u = row["usage"]
            usage = raw_u if isinstance(raw_u, dict) else json.loads(raw_u or "{}")
            mode = str(usage.get("mode") or "") if isinstance(usage, dict) else ""
            if mode and mode != "ytm":
                continue
        songs = row["songs"] if isinstance(row["songs"], list) else json.loads(row["songs"] or "[]")
        if isinstance(songs, list):
            for s in reversed(songs):
                if isinstance(s, dict) and (s.get("id") or s.get("title")):
                    out.append(s)
    return out


def last_video(shown: list[dict[str, Any]]) -> str:
    return next((s["id"].split(":", 2)[2] for s in shown if str(s.get("id") or "").startswith("online:youtube:")), "")


async def ytm_mix(online: Any, which: str, *, avoid: set[str], after: str = "", limit: int = 50, refresh: bool = False,
                  exclude_songs: list[dict[str, Any]] | None = None) -> tuple[list[dict[str, Any]], str]:
    """YouTube Music 首页上账号自己的 mix：which = daily（毎日のおすすめ）或 new（ニューリリースミックス）。
    去掉 avoid 里的（不喜欢的、近几天给过的）、不是一首歌的、同一首换了编号的。
    传 after（上一批最后一首的 YouTube 编号）或首页大量命中 avoid 时，顺着 mix 往下接新歌。
    返回（歌，栏目名）；没连上 YTM、账号没有这张 mix 时是空列表。"""
    out: list[dict[str, Any]] = []
    keys = {music_recs.loose_key(s) for s in exclude_songs or [] if s.get("title")}
    seen = set(avoid)
    title = ""
    # 优先从上次实际发出的末首接，游标失效或平台只给半页时才回首页捡漏。
    cursors: set[str] = set()
    cont = after
    for _ in range(5):
        if cont in cursors:
            break
        cursors.add(cont)
        params: dict[str, str] = {}
        if cont:
            params["after"] = cont
        if refresh:
            params["refresh"] = "1"
        try:
            page = await online.browse(f"ytm-{which}-mix", params)
        except Exception:  # 已拿到的可用歌曲仍然返回
            if out:
                break
            if cont and "" not in cursors:
                cont = ""
                continue
            raise
        title = title or str(page.get("title") or "")
        tracks = page.get("tracks") or []
        filtered_out = 0
        for t in tracks:
            sid = str(t.get("id") or "")
            if not sid.startswith("online:youtube:") or sid in seen:
                filtered_out += 1
                continue
            if not music_title_clean.is_music_video(str(t.get("title") or ""), t.get("duration") or 0):
                filtered_out += 1
                continue
            k = music_recs.loose_key(t)
            if k[0] and k in keys:
                filtered_out += 1
                continue
            keys.add(k)
            seen.add(sid)
            out.append(song_view(t))
            if len(out) == limit:
                return out, title
        tail = last_video(list(reversed(tracks)))
        # 当首页或续页被近期已推过滤掉较多、或平台给出了整页且未凑满时，继续沿尾游标向后翻页
        can_advance = bool(
            tail and tail not in cursors
            and (len(tracks) >= limit or (len(tracks) >= 10 and filtered_out > 0 and len(out) < min(limit, 10)))
        )
        if can_advance:
            cont = tail
        elif after and "" not in cursors:
            cont = ""
        else:
            break
    return out[:limit], title
