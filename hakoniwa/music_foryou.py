"""听歌页的「为你」（2026-11-18）：推荐管线（music_recs）给人看的两个入口。

- 今日一批：她（模型）每天从各家候选里挑一张歌单、写一句题记。一天一份存在 music_foryou，按日期认，
  不按登录设备的名字拆开（Mac 上挑好的，Android 或只读旁观打开还是这一份）。打开页面直接给；
  当天还没有时由页面来要一次（要等模型十几二十秒，所以不在读接口里顺手生成）。「换一批」重挑并盖掉当天那份。
- 新发现：各家推荐和曲库里他没听过的歌，按和他口味的贴近程度排。这一份是程序合出来的，不算她挑的，页面上也不这么写。"""

from __future__ import annotations

import json
import time
from datetime import date
from typing import Any

from . import music_picks, music_recs

DAILY_COUNT = 20           # 今日一批几首
DAILY_POOL = 90            # 给她挑的候选数
FRESH_COUNT = 30           # 新发现几首
FRESH_POOL = 72
FRESH_TTL = 1200.0         # 新发现多久重合一次（秒）
LINE_MAX = music_picks.LINE_MAX   # 与 music_picks 对齐，不再上游下游各自截断
_FRESH: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_KEEP = ("id", "title", "artist", "album", "albumId", "coverArt", "duration", "starred", "provider", "sourceLabel", "online", "why", "novel", "new_artist")


def song_view(song: dict[str, Any]) -> dict[str, Any]:
    """页面和播放器要的那几项，加一句来源（note）：是哪几路推的。"""
    out = {k: song[k] for k in _KEEP if song.get(k) not in (None, "")}
    routes = [music_recs.ROUTES[r][0] for r in song.get("routes") or [] if r in music_recs.ROUTES]
    if routes:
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


def fresh_cached(owner: str, style: str = "") -> list[dict[str, Any]] | None:
    hit = _FRESH.get(f"{owner}|{style}")
    return hit[1] if hit and time.monotonic() - hit[0] < FRESH_TTL else None


def fresh_from(owner: str, pool: list[dict[str, Any]], style: str = "") -> list[dict[str, Any]]:
    """从一批候选里留下没听过的，记住这一份（每种推荐风格各一份）。pool 是 music_picks.pool_for(novel_share=1.0) 的结果，已经按分数排好。"""
    songs = [song_view(s) for s in pool if s.get("novel")][:FRESH_COUNT]
    _FRESH[f"{owner}|{style}"] = (time.monotonic(), songs)
    return songs
