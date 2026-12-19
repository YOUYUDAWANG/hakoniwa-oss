"""听歌历史和口味摘要（2026-11-10，方案「虹夏音乐与选项」第 1 步）。

只记在箱庭网页里放的歌：浏览器在一次播放结束时（放完、换歌、关页面）报一条，这里按秒数判听完还是切掉。
音栖手机端和 Mac 端听的不经过这里，那部分只有曲库自己的播放次数（library_signal），摘要里分开放。
口味摘要是程序算的，给虹夏看的是摘要，不是流水。

判定（用户 2026-11-10 认可）：
- 听完：播到离结尾 10 秒以内，且实际听了至少一半（防止拖到结尾就算听完）。
- 切掉：用户换了歌，且听不到 30 秒或不到全长的一半。关页面、从中间接着放的不算切掉。
- 其余只记时长。"""

from __future__ import annotations

import sqlite3

import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from . import media_shadow_events, music_match, music_moment, music_recs
from .music import ID_RE, SONG_ID_RE
from .seal import Sealer

PLAY_ID_RE = re.compile(r"^[a-f0-9-]{36}$")
REASONS = ("ended", "changed", "closed")
SKIP_SECONDS = 30.0
END_WINDOW = 10.0
CLOCK_SKEW_SECONDS = 30
OFFLINE_PLAY_DAYS = 14           # 离线听歌记录补传窗口：允许上报 14 天内的真实播放时间戳
SESSION_ACTIVE_SECONDS = 30      # music_sessions 活跃超时单一常量（music_history / music_talk / music_song_art 共用）
FOOTPRINT_DEDUP_SECONDS = 90     # 跨设备去重窗口（±90s，避免 ±600s 误吞单曲循环）
BANDS = ((0, 5, "深夜"), (5, 11, "早上"), (11, 18, "下午"), (18, 24, "晚上"))
COVERAGE = "只含在箱庭网页里听的；音栖手机端和 Mac 端只有曲库的播放次数，没有听完和切掉"


def _split_artists(raw: str) -> list[tuple[str, str]]:
    """与 music_recs / music_match 对齐的合唱拆分与归一化，返回 [(key, 显示名), ...]。"""
    text = str(raw or "").strip()
    if not text:
        return [("__unknown__", "（未知歌手）")]
    cleaned = music_match._ARTIST_NOISE.sub("", text).strip()  # noqa: SLF001
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for part in music_match._ARTIST_SPLIT.split(cleaned):  # noqa: SLF001
        disp = re.sub(r"[（(].*?[)）]", "", part).strip()
        k = music_match.key(disp)
        if len(k) >= 2 and k not in seen:
            seen.add(k)
            out.append((k, disp))
    if out:
        return out
    k = music_match.key(cleaned) or music_match.key(text) or text.casefold()
    return [(k, cleaned or text)]


def classify(duration: float, listened: float, position: float, reason: str, resumed: bool = False) -> str:
    half = duration / 2 if duration > 0 else 0.0
    at_end = position >= duration - END_WINDOW if duration > 0 else reason == "ended"
    if at_end and listened >= half:
        return "finished"
    if reason == "changed" and not resumed and (listened < SKIP_SECONDS or listened < half):
        return "skipped"
    return "partial"


def _num(value: Any, top: float) -> float:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(top, n)) if n == n else 0.0


def _who(value: Any, allowed: tuple[str, ...]) -> str:
    return value if value in allowed else "user"


# 这一次播放是从哪儿来的。search 他自己搜的 / library 曲库里自己点的 / playlist 歌单 / album 专辑 / artist 歌手页 /
# radio 私人电台与主题台自动接的 / foryou_daily 今日精选 / foryou_fresh 新发现 / nijika 对话里让她排的 /
# online 在线音乐里自己点的 / external 箱庭以外的入口带进来的。认不出的一律留空（老版本网页、没带）。
PLAY_SOURCES = ("", "search", "library", "playlist", "album", "artist", "radio", "radio_feedback", "foryou_daily", "foryou_fresh", "nijika", "online", "external")
REC_BATCH_MAX = 64


def _play_source(value: Any) -> str:
    return value if isinstance(value, str) and value in PLAY_SOURCES else ""


def _rec_batch(value: Any) -> str:
    return value[:REC_BATCH_MAX] if isinstance(value, str) and value else ""


async def record(
    conn: asyncpg.Connection,
    owner: str,
    body: dict[str, Any],
    *,
    sealer: Sealer | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """记一次播放。同一个 play_id 重发不重记。"""
    play_id, song = body.get("play_id"), body.get("song")
    if not isinstance(play_id, str) or not PLAY_ID_RE.match(play_id):
        raise ValueError("播放编号不对")
    sid = str(song.get("id") or "") if isinstance(song, dict) else ""
    if not isinstance(song, dict) or not SONG_ID_RE.match(sid) or ".." in sid:
        raise ValueError("歌曲编号不对")
    reason = body.get("reason")
    if reason not in REASONS:
        raise ValueError("结束原因不对")
    duration = _num(body.get("duration") or song.get("duration"), 86400)
    listened = _num(body.get("listened"), 86400)
    position = _num(body.get("position"), 86400)
    resumed = body.get("resumed") is True
    now = datetime.now(timezone.utc)
    started = now - timedelta(seconds=listened)
    ms = body.get("started_ms")
    if isinstance(ms, (int, float)) and ms == ms:   # 浏览器的钟允许轻微时钟漂移（+30s），离线补传保留 14 天内真实时间戳
        claimed = datetime.fromtimestamp(max(0.0, min(ms / 1000, 4e9)), timezone.utc)
        if now - timedelta(days=OFFLINE_PLAY_DAYS) <= claimed <= now + timedelta(seconds=CLOCK_SKEW_SECONDS):
            started = min(claimed, now)
    ended = now
    end_ms = body.get("ended_ms")
    if isinstance(end_ms, (int, float)) and end_ms == end_ms:
        claimed_end = datetime.fromtimestamp(max(0.0, min(end_ms / 1000, 4e9)), timezone.utc)
        if started <= claimed_end <= now + timedelta(seconds=CLOCK_SKEW_SECONDS):
            ended = min(claimed_end, now)
    elif started < now - timedelta(seconds=max(listened, 0.0) + 120.0):
        # 离线补传未带 ended_ms：按真实开始时间 + 实际收听时长推算结束时刻，避免把几分钟播放拉成跨天区间吞掉其他设备足迹
        ended = min(now, started + timedelta(seconds=max(listened, 0.0)))
    outcome = classify(duration, listened, position, reason, resumed)
    text = {k: str(song.get(k) or "")[:300] for k in ("title", "artist", "album")}
    album_id = str(song.get("albumId") or "")
    queued_by = _who(body.get("queued_by"), ("user", "nijika"))
    started_by = _who(body.get("started_by"), ("user", "nijika", "auto"))
    play_source = _play_source(body.get("play_source"))
    rec_batch = _rec_batch(body.get("rec_batch"))
    clean_album_id = album_id if ID_RE.match(album_id) else ""
    row_id = await conn.fetchval(
        """INSERT INTO music_plays(owner, play_id, song_id, title, artist, album, album_id, duration, listened, position,
                                   reason, resumed, outcome, queued_by, started_by, started_at, ended_at, play_source, rec_batch)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19)
           ON CONFLICT (play_id) DO NOTHING RETURNING id""",
        owner, play_id, song["id"], text["title"], text["artist"], text["album"], clean_album_id,
        duration, listened, position, reason, resumed, outcome,
        queued_by, started_by, started, ended,
        play_source, rec_batch)
    if row_id is not None:
        await media_shadow_events.emit_music_play(
            conn,
            play_id=play_id,
            song_id=song["id"],
            title=text["title"],
            artist=text["artist"],
            album=text["album"],
            album_id=clean_album_id,
            duration=duration,
            listened=listened,
            position=position,
            reason=reason,
            resumed=resumed,
            outcome=outcome,
            queued_by=queued_by,
            started_by=started_by,
            play_source=play_source,
            rec_batch=rec_batch,
            started_at=started,
            ended_at=ended,
            owner=owner,
            sealer=sealer,
            actor=actor or owner or "music",
        )
    out: dict[str, Any] = {"ok": True, "recorded": row_id is not None, "outcome": outcome}
    if row_id is not None and outcome == "skipped" and await skipping(conn, owner):
        out["hint"] = "skips"          # 连着切了三首：网页可以去问她要不要说句话（说不说由她那边的节制规则和模型定）
    return out


SKIP_RUN = 3


async def skipping(conn: asyncpg.Connection, owner: str) -> bool:
    """最近三次播放是不是都被切掉了，而且是十分钟内连着切的。"""
    rows = await conn.fetch("SELECT outcome, ended_at FROM music_plays WHERE owner=$1 ORDER BY id DESC LIMIT $2", owner, SKIP_RUN)
    return len(rows) == SKIP_RUN and all(r["outcome"] == "skipped" for r in rows) and rows[0]["ended_at"] - rows[-1]["ended_at"] < timedelta(minutes=10)


async def song_counts(conn: asyncpg.Connection, owner: str, song_id: str) -> dict[str, int]:
    """这首歌在箱庭里放过几次、最近七天听完几次。"""
    r = await conn.fetchrow("""SELECT count(*) AS plays, count(*) FILTER (WHERE outcome='finished' AND started_at > now() - interval '7 days') AS finished_week
                               FROM music_plays WHERE owner=$1 AND song_id=$2""", owner, song_id)
    return {"plays": r["plays"], "finished_week": r["finished_week"]}


async def block(conn: asyncpg.Connection, tz: ZoneInfo) -> str:
    """放进她平时对话系统提示的一小段：用户正在放什么、她刚对音乐说过什么、最近在箱庭里听什么。没有记录就是空串。"""
    owner = (await conn.fetchval(f"SELECT owner FROM music_sessions WHERE updated_at > now() - interval '{SESSION_ACTIVE_SECONDS} seconds' ORDER BY (snapshot->>'status' = 'playing') DESC, updated_at DESC LIMIT 1")
             or await conn.fetchval("SELECT owner FROM music_plays ORDER BY id DESC LIMIT 1")
             or await conn.fetchval("SELECT owner FROM nijika_offers WHERE kind LIKE 'music.%' ORDER BY id DESC LIMIT 1"))
    if not owner:
        return ""
    lines: list[str] = []
    sess = await conn.fetchrow(f"SELECT snapshot FROM music_sessions WHERE owner=$1 AND updated_at > now() - interval '{SESSION_ACTIVE_SECONDS} seconds' ORDER BY (snapshot->>'status' = 'playing') DESC, updated_at DESC LIMIT 1", owner)
    snap = sess["snapshot"] if sess and isinstance(sess["snapshot"], dict) else {}
    cur = snap.get("song") if isinstance(snap.get("song"), dict) else None
    if cur and cur.get("title"):
        why = str(cur.get("why") or "").strip()
        brought = False
        if cur.get("id"):
            row_b = await conn.fetchrow("SELECT why FROM music_brought WHERE owner=$1 AND library_id=$2 AND status='in_library' LIMIT 1", owner, cur["id"])
            if row_b:
                brought = True
                why = why or str(row_b["why"] or "").strip()
        st_label = "正在放" if snap.get("status") == "playing" else "播放器停在"
        src_note = ("（你从库外带来的" if brought else "（你排进队列的") + (f"，当时理由：{why}）" if why else "）") if (brought or cur.get("by") == "nijika") else ""
        lines.append(f"{st_label}：《{cur['title']}》{cur.get('artist') or ''}{src_note}。")
    s = await summary(conn, owner, tz)
    if s["counts"]["plays"]:
        last = await recent(conn, owner, 5)
        label = {"finished": "听完", "skipped": "切掉", "partial": "听了一部分"}
        lines.append(f"共 {s['counts']['plays']} 次播放，听完 {s['counts']['finished']}，切掉 {s['counts']['skipped']}（{s['coverage']}，从 {s['since']} 开始记）。")
        if s["top_artists"]:
            lines.append("听得最久的：" + "、".join(f"{a['artist']}（{a['minutes']} 分钟）" for a in s["top_artists"][:6]))
        if s["on_repeat"]:
            lines.append("这周反复听：" + "、".join(f"《{x['title']}》{x['artist']}（听完 {x['finished']} 次）" for x in s["on_repeat"][:4]))
        if s["often_skipped"]["artists"] or s["often_skipped"]["songs"]:
            lines.append("常切掉：" + "、".join([a["artist"] for a in s["often_skipped"]["artists"][:4]] + [f"《{x['title']}》" for x in s["often_skipped"]["songs"][:4]]))
        if s["nijika_picks"]["plays"]:
            lines.append(f"你排的歌他放了 {s['nijika_picks']['plays']} 次，听完 {s['nijika_picks']['finished']}，切掉 {s['nijika_picks']['skipped']}。")
        lines.append("最近几首：" + "；".join(
            f"{datetime.fromisoformat(r['started_at']).astimezone(tz).strftime('%m-%d %H:%M')}《{r['title']}》{r['artist']} {label.get(r['outcome'], '')}" for r in last))
    said = await conn.fetch(
        """SELECT line, outcome, action, shown_at FROM nijika_offer_signals
           WHERE owner=$1 AND kind LIKE 'music.%' AND line <> '' AND shown_at > now() - interval '7 days'
           ORDER BY shown_at DESC, id DESC LIMIT 3""", owner)
    if said:
        out_label = {"adopted": "他采纳了", "rejected": "他撤掉了", "ignored": "没点按钮", "shown": "刚挂在音乐旁",
                     "unknown": "没留下明确态度", "muted": "关闭此类提议", "later": "晚点再说"}
        lines.append("你最近在音乐旁对他说的话：" + "；".join(
            f"{r['shown_at'].astimezone(tz).strftime('%m-%d %H:%M')}「{r['line']}」（{out_label.get(r['outcome'], r['outcome'])}）" for r in said))
    return "\n".join(lines)


async def recent(conn: asyncpg.Connection, owner: str, limit: int = 50) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """SELECT song_id, title, artist, album, album_id, duration, listened, position, reason, resumed, outcome, queued_by, started_by,
                  client, started_at, ended_at, play_source, rec_batch
           FROM music_plays WHERE owner=$1 ORDER BY started_at DESC, id DESC LIMIT $2""", owner, max(1, min(200, int(limit))))
    return [{**dict(r), "started_at": r["started_at"].isoformat(), "ended_at": r["ended_at"].isoformat()} for r in rows]


async def song_ids(conn: asyncpg.Connection, owner: str, hours: float | None = None) -> set[str]:
    """在箱庭里放过的歌的编号；给了 hours 就只要最近这么久的。"""
    if hours is None:
        rows = await conn.fetch("SELECT DISTINCT song_id FROM music_plays WHERE owner=$1", owner)
    else:
        rows = await conn.fetch("SELECT DISTINCT song_id FROM music_plays WHERE owner=$1 AND started_at >= now() - $2 * interval '1 hour'", owner, float(hours))
    return {r["song_id"] for r in rows}


def _band(hour: int) -> str:
    return next(name for lo, hi, name in BANDS if lo <= hour < hi)


async def summary(conn: asyncpg.Connection, owner: str, tz: ZoneInfo, days: int = 30, now: datetime | None = None) -> dict[str, Any]:
    """最近 days 天的口味摘要。没有记录时各项为空，since 为 None。"""
    now = now or datetime.now(timezone.utc)
    since = await conn.fetchval("SELECT min(started_at) FROM music_plays WHERE owner=$1", owner)
    rows = await conn.fetch(
        """SELECT song_id, title, artist, listened, outcome, queued_by, started_by, started_at, play_source
           FROM music_plays WHERE owner=$1 AND started_at >= $2 ORDER BY started_at DESC LIMIT 5000""",
        owner, now - timedelta(days=days))
    counts: Counter[str] = Counter(r["outcome"] for r in rows)
    started_by: Counter[str] = Counter(r["started_by"] for r in rows)
    # 按「从哪儿来的 × 怎么开始放的 × 谁排的」分开数：他自己搜出来点的、自动接着放的、她推荐的他点开听的，
    # 切歌率本来就不是一个意思，混在一起算谁也看不出来。
    by_origin: dict[tuple[str, str, str], Counter[str]] = defaultdict(Counter)
    artists: dict[str, dict[str, float]] = defaultdict(lambda: {"seconds": 0.0, "plays": 0, "finished": 0, "skipped": 0})
    artist_names: dict[str, str] = {}
    songs: dict[str, dict[str, Any]] = {}
    bands: dict[str, Counter[str]] = defaultdict(Counter)
    picks: Counter[str] = Counter()
    week = now - timedelta(days=7)
    for r in rows:
        by_origin[(r["play_source"], r["started_by"], r["queued_by"])][r["outcome"]] += 1
        split_list = _split_artists(r["artist"] or "")
        for ak, disp in split_list:
            artist_names.setdefault(ak, disp)
            a = artists[ak]
            a["seconds"] += r["listened"]
            a["plays"] += 1
            if r["outcome"] in ("finished", "skipped"):
                a[r["outcome"]] += 1
        s = songs.setdefault(r["song_id"], {"song_id": r["song_id"], "title": r["title"], "artist": r["artist"],
                                            "plays": 0, "finished": 0, "skipped": 0, "finished_week": 0})
        s["plays"] += 1
        if r["outcome"] in ("finished", "skipped"):
            s[r["outcome"]] += 1
        if r["outcome"] == "finished" and r["started_at"] >= week:
            s["finished_week"] += 1
        if r["outcome"] != "skipped":
            bname = _band(r["started_at"].astimezone(tz).hour)
            for ak, _ in split_list:
                bands[bname][artist_names[ak]] += 1
        if r["queued_by"] == "nijika":
            picks[r["outcome"]] += 1
    top = sorted(artists.items(), key=lambda kv: -kv[1]["seconds"])[:8]
    origins = [
        {"play_source": src, "started_by": starter, "queued_by": queuer,
         "plays": sum(c.values()), "finished": c["finished"], "skipped": c["skipped"], "partial": c["partial"],
         "skip_rate": round(c["skipped"] / sum(c.values()), 3)}
        for (src, starter, queuer), c in sorted(by_origin.items(), key=lambda kv: -sum(kv[1].values()))
    ]
    return {
        "days": days,
        "since": since.astimezone(tz).date().isoformat() if since else None,
        "coverage": COVERAGE,
        "counts": {"plays": len(rows), "finished": counts["finished"], "skipped": counts["skipped"], "partial": counts["partial"],
                   "started_by": {k: started_by[k] for k in ("user", "nijika", "auto")}},
        "top_artists": [{"artist": artist_names[k], "minutes": round(v["seconds"] / 60), "finished": int(v["finished"]), "skipped": int(v["skipped"])}
                        for k, v in top if v["seconds"] >= 60],
        "on_repeat": [{k: s[k] for k in ("song_id", "title", "artist")} | {"finished": s["finished_week"]}
                      for s in sorted(songs.values(), key=lambda s: -s["finished_week"]) if s["finished_week"] >= 3][:8],
        "often_skipped": {
            "artists": [{"artist": artist_names[k], "skipped": int(v["skipped"]), "plays": int(v["plays"])}
                        for k, v in sorted(artists.items(), key=lambda kv: -kv[1]["skipped"])
                        if v["plays"] >= 3 and v["skipped"] / v["plays"] >= 0.6][:8],
            "songs": [{k: s[k] for k in ("song_id", "title", "artist", "skipped")}
                      for s in sorted(songs.values(), key=lambda s: -s["skipped"]) if s["skipped"] >= 2 and not s["finished"]][:8],
        },
        "by_time": {name: [a for a, _ in bands[name].most_common(3)] for _, _, name in BANDS if bands[name]},
        "nijika_picks": {"plays": sum(picks.values()), "finished": picks["finished"], "skipped": picks["skipped"]},
        # 每种来路各放了几次、切掉多少。play_source 空串是没记下来路的（老版本网页，或者没说是从哪儿点开的）。
        "by_origin": origins,
    }


async def taste_with_reach(conn: asyncpg.Connection, owner: str, tz: ZoneInfo, *, days: int = 30, now: datetime | None = None) -> dict[str, Any]:
    """口味摘要，加上「各个入口推出去的歌他放了几首、听完几首、切掉几首」（按批次对的，只算记了批次的新记录）。
    给虹夏看口味时用：推了没放的不当作不爱听，所以 picked 和 played 分开列。"""
    return await summary(conn, owner, tz, days=days, now=now) | {"by_surface": await music_recs.surface_stats(conn, owner, days)}


def library_signal(frequent: list[dict[str, Any]], recent_albums: list[dict[str, Any]]) -> dict[str, Any]:
    """曲库自己的播放次数（各端都算在内，只有次数）：按歌手合计常听专辑的次数，外加最近听的几张。"""
    by_artist: Counter[str] = Counter()
    for a in frequent:
        if a.get("artist") and a.get("playCount"):
            by_artist[a["artist"]] += int(a["playCount"])
    return {"note": "曲库的播放次数，所有端合计，只用来看常听谁",
            "frequent_artists": [{"artist": k, "plays": v} for k, v in by_artist.most_common(10)],
            "recent_albums": [{"name": a.get("name") or "", "artist": a.get("artist") or ""} for a in recent_albums[:8]]}


# ---------- 以后少放这首（2026-11-12） ----------
async def avoid_list(conn: asyncpg.Connection, owner: str) -> list[dict[str, Any]]:
    rows = await conn.fetch("SELECT song_id, title, artist, created_at FROM music_avoid WHERE owner=$1 ORDER BY created_at DESC LIMIT 500", owner)
    return [{"id": r["song_id"], "title": r["title"], "artist": r["artist"], "since": r["created_at"].isoformat()} for r in rows]


async def avoid_set(conn: asyncpg.Connection, owner: str, song_id: str, title: str, artist: str, on: bool) -> None:
    if on:
        await conn.execute("""INSERT INTO music_avoid(owner, song_id, title, artist) VALUES ($1, $2, $3, $4)
                              ON CONFLICT (owner, song_id) DO UPDATE SET title=EXCLUDED.title, artist=EXCLUDED.artist""",
                           owner, song_id, title[:300], artist[:300])
    else:
        await conn.execute("DELETE FROM music_avoid WHERE owner=$1 AND song_id=$2", owner, song_id)


async def nijika_moment_op(
    conn: asyncpg.Connection,
    owner: str,
    *,
    action: str = "",
    kind: str = "",
    song_id: str = "",
    title: str = "",
    artist: str = "",
    now: datetime,
) -> dict[str, Any]:
    """虹夏读写短期听感（cool=暂时听腻 / more=还想继续听 / off=撤销 / list=列出当前生效）。"""
    mode = (action or kind or "list").strip().lower()
    if mode in ("", "list", "status"):
        return {"ok": True, "moments": await music_moment.active(conn, owner, now)}
    if mode not in ("cool", "more", "off"):
        raise ValueError("moment 的 action/kind 只能是 list、cool、more 或 off")
    sid = (song_id or "").strip()
    if not sid or not SONG_ID_RE.match(sid) or ".." in sid:
        raise ValueError("需要有效的 song_id")
    await music_moment.set_moment(conn, owner, sid, mode, title=title, artist=artist, now=now)
    return {"ok": True, "song_id": sid, "kind": mode, "moments": await music_moment.active(conn, owner, now)}


async def nijika_avoid_op(
    conn: asyncpg.Connection,
    owner: str,
    *,
    action: str = "",
    song_id: str = "",
    title: str = "",
    artist: str = "",
) -> dict[str, Any]:
    """虹夏读写以后少放列表（list / add / remove）。"""
    mode = (action or "list").strip().lower()
    if mode in ("", "list", "status"):
        return {"ok": True, "songs": await avoid_list(conn, owner)}
    if mode not in ("add", "remove", "on", "off"):
        raise ValueError("avoid 的 action 只能是 list、add 或 remove")
    sid = (song_id or "").strip()
    if not sid or not SONG_ID_RE.match(sid) or ".." in sid:
        raise ValueError("需要有效的 song_id")
    on = mode in ("add", "on")
    await avoid_set(conn, owner, sid, title or "", artist or "", on)
    return {"ok": True, "song_id": sid, "avoided": on, "songs": await avoid_list(conn, owner)}


# ---------- 听歌足迹：箱庭里放的 + 曲库记下的别的设备上放的（2026-11-12） ----------
SCROBBLE_CAP_SECONDS = 240.0     # 与网页端 music-engine.js 一致：listened > min(dur / 2, 240) 才向曲库报 scrobble
FOOTPRINT_DAYS = 14      # 足迹看最近这么多天。两处记录要取同一段时间，不然更早那段里箱庭自己放的会被当成别的设备的。


def reached_web_scrobble(play: dict[str, Any]) -> bool:
    """判断一条箱庭网页播放记录是否已达到 music-engine.js 的 Navidrome scrobble 上报阈值。
    仅达到阈值的网页播放才会在曲库 scrobbles 表产生同源记录；2 秒关页/续播/秒切未达阈值，绝不得建立去重窗口误吞手机完整记录。"""
    if "listened" not in play or play["listened"] is None:
        return play.get("outcome") == "finished"
    dur = float(play.get("duration") or 0.0)
    listened = float(play.get("listened") or 0.0)
    if dur > 0:
        return listened > min(dur / 2.0, SCROBBLE_CAP_SECONDS)
    return listened >= SKIP_SECONDS or play.get("outcome") == "finished"


async def day_effective_music(
    conn: asyncpg.Connection,
    lo: datetime,
    hi: datetime,
    *,
    top_limit: int = 15,
) -> dict[str, Any]:
    """统一的日度有效收听汇总（排除 outcome='skipped' 及未达有效收听时长的瞬时秒切/关页残片），供人生日页等共用。"""
    eff_where = """started_at >= $1 AND started_at < $2
                   AND outcome <> 'skipped'
                   AND (outcome = 'finished' OR listened >= $3 OR (duration > 0 AND listened >= duration / 2.0))"""
    total = await conn.fetchval(f"SELECT count(*) FROM music_plays WHERE {eff_where}", lo, hi, SKIP_SECONDS)
    rows = await conn.fetch(
        f"""SELECT title, artist, count(*) AS n
            FROM music_plays
            WHERE {eff_where} AND title <> ''
            GROUP BY title, artist
            ORDER BY n DESC, title COLLATE "C", artist COLLATE "C"
            LIMIT $4""",
        lo,
        hi,
        SKIP_SECONDS,
        max(1, int(top_limit)),
    )
    return {
        "plays": int(total or 0),
        "top": [{"title": r["title"], "artist": r["artist"] or "", "times": int(r["n"])} for r in rows],
    }


async def plays_since(conn: asyncpg.Connection, owner: str, since: datetime, limit: int = 3000) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """SELECT song_id, title, artist, album, album_id, duration, listened, outcome, queued_by, started_at, ended_at, play_source, rec_batch
           FROM music_plays WHERE owner=$1 AND started_at >= $2 ORDER BY started_at DESC, id DESC LIMIT $3""", owner, since, limit)
    return [{**dict(r), "started_at": r["started_at"].isoformat(), "ended_at": r["ended_at"].isoformat()} for r in rows]


def other_device_plays(db_path: str, user_name: str, since: datetime | None = None, limit: int = 3000) -> list[dict[str, Any]] | None:
    """只读打开 Navidrome 的库，取这个用户最近的播放明细（所有设备都往这里报）。读不到返回 None。
    曲库只在一首歌听了大半之后才记一条，所以这里没有「切掉」，也不知道是哪台设备。"""
    if not db_path:
        return None
    try:
        from . import music
        with music.open_navidrome_ro(db_path, timeout=2) as db:
            uid = db.execute("SELECT id FROM user WHERE user_name=?", (user_name,)).fetchone()
            if not uid:
                return None
            rows = db.execute(
                """SELECT s.media_file_id, s.submission_time, m.title, m.artist, m.album, m.album_id, m.duration
                   FROM scrobbles s JOIN media_file m ON m.id = s.media_file_id
                   WHERE s.user_id=? AND s.submission_time >= ? ORDER BY s.submission_time DESC LIMIT ?""",
                (uid[0], int(since.timestamp()) if since else 0, max(1, min(5000, int(limit))))).fetchall()
    except Exception:      # 本机开发没有这个库、表结构变了：当读不到
        return None
    return [{"song_id": r[0], "at": float(r[1] or 0), "title": r[2] or "", "artist": r[3] or "", "album": r[4] or "", "album_id": r[5] or "", "duration": float(r[6] or 0)}
            for r in rows]


def merge_footprints(here: list[dict[str, Any]], others: list[dict[str, Any]] | None, limit: int = 600) -> list[dict[str, Any]]:
    """把两处记录并成一条时间线（新的在前）。曲库那边的记录里也有箱庭自己报上去的：同一首歌、时间挨着的算箱庭的，不重复列。"""
    out: list[dict[str, Any]] = []
    spans: dict[str, list[tuple[float, float]]] = {}
    for p in here:
        start = datetime.fromisoformat(p["started_at"]).timestamp()
        raw_end = datetime.fromisoformat(p["ended_at"]).timestamp()
        max_span = max(float(p.get("duration") or 0), float(p.get("listened") or 0), 600.0) + 300.0
        end = min(raw_end, start + max_span)
        # 仅对真正达到网页端 scrobble 阈值（listened > min(dur/2, 240)）的播放建立 ±90s 去重窗口，避免关页/续播 2 秒残片抹掉手机记录
        if reached_web_scrobble(p):
            spans.setdefault(p["song_id"], []).append((start - FOOTPRINT_DEDUP_SECONDS, end + FOOTPRINT_DEDUP_SECONDS))
        out.append({"id": p["song_id"], "title": p["title"], "artist": p["artist"], "album": p["album"], "albumId": p.get("album_id") or "",
                    "duration": p["duration"], "at": p["started_at"], "where": "here", "outcome": p["outcome"], "queued_by": p["queued_by"]})
    for s in others or []:
        if any(lo <= s["at"] <= hi for lo, hi in spans.get(s["song_id"], [])):
            continue
        out.append({"id": s["song_id"], "title": s["title"], "artist": s["artist"], "album": s["album"], "albumId": s["album_id"],
                    "duration": s["duration"], "at": datetime.fromtimestamp(s["at"], timezone.utc).isoformat(), "where": "other", "outcome": "", "queued_by": ""})
    out.sort(key=lambda x: x["at"], reverse=True)
    return out[:limit]


def elsewhere_summary(here: list[dict[str, Any]], others: list[dict[str, Any]] | None, tz: ZoneInfo, days: int = 30) -> dict[str, Any] | None:
    """他在别的设备上最近听了什么（曲库的播放明细里扣掉箱庭自己报上去的）。读不到曲库返回 None。
    只有哪首、什么时候：给得出常听谁、反复听哪首、什么时段听谁；给不出切掉了什么。songs 是听得多的歌，带曲库编号，可以当候选。"""
    if others is None:
        return None
    rows = [e for e in merge_footprints(here, others, limit=100_000) if e["where"] == "other"]
    artists: Counter[str] = Counter()
    bands: dict[str, Counter[str]] = defaultdict(Counter)
    songs: dict[str, dict[str, Any]] = {}
    for e in rows:
        artist = e["artist"] or "（未知歌手）"
        artists[artist] += 1
        bands[_band(datetime.fromisoformat(e["at"]).astimezone(tz).hour)][artist] += 1
        s = songs.setdefault(e["id"], {"id": e["id"], "title": e["title"], "artist": e["artist"], "album": e["album"], "albumId": e["albumId"],
                                       "coverArt": f"al-{e['albumId']}" if e["albumId"] else f"mf-{e['id']}", "duration": e["duration"],
                                       "playCount": 0, "played": e["at"]})
        s["playCount"] += 1
    ranked = sorted(songs.values(), key=lambda s: -s["playCount"])
    return {
        "days": days, "plays": len(rows),
        "top_artists": [{"artist": a, "plays": n} for a, n in artists.most_common(8)],
        "often": [{"song_id": s["id"], "title": s["title"], "artist": s["artist"], "plays": s["playCount"]} for s in ranked if s["playCount"] >= 3][:8],
        "by_time": {name: [a for a, _ in bands[name].most_common(3)] for _, _, name in BANDS if bands[name]},
        "songs": [s for s in ranked if s["playCount"] >= 2][:40],
    }
