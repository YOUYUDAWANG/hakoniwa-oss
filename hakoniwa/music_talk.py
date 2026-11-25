"""听歌时聊这首歌：她手里的这首歌的全貌，和记住他说过的话（2026-11-11，高智能重塑第三版第 5 块）。

- 全貌（context / render）：专辑年份风格、听歌记录（总次数、这周次数、第一次是哪天、常在什么时候听、有没有收藏）、
  他以前说过的原话、她以前对这首说过的话、查到的背景资料（music_lore 的缓存）、曲库里缓存的歌词和翻译。
- 随时带歌进对话（chat_block）：只要播放器在报告歌（music_sessions 里 30 秒内有心跳），他在对话里说的每句话都带上这首，
  不看 music_sessions.enabled。那个开关只管她能不能动播放器队列，不管她知不知道在放什么。
- 记住他说的（remember_note / notes）：music_song_notes 存原话，Sealer 加密；按 song_key 归一，同名同歌手的不同版本算同一首。
  逐字记，不改写、不概括；同一句话同一首歌不重复记。
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Any

from . import music_history, music_lore
from .music_lore import song_key
from .seal import Sealer, SealError

NOTE_MAX = 400
FRESH_SECONDS = music_history.SESSION_ACTIVE_SECONDS


async def now_playing(conn: Any, owner: str | None = None) -> dict[str, Any] | None:
    """播放器最近 30 秒内报告的当前歌（放着或停着都算）。不看「助手配合」开关。"""
    row = await conn.fetchrow(
        f"""SELECT owner, snapshot FROM music_sessions WHERE updated_at > now() - interval '{FRESH_SECONDS} seconds'
            AND ($1::text IS NULL OR owner=$1) ORDER BY updated_at DESC LIMIT 1""", owner)
    snap = row["snapshot"] if row and isinstance(row["snapshot"], dict) else {}
    song = snap.get("song") if isinstance(snap.get("song"), dict) else None
    if not song or not song.get("title"):
        return None
    return {"owner": row["owner"], "id": str(song.get("id") or ""), "title": str(song["title"]), "artist": str(song.get("artist") or ""),
            "album": str(song.get("album") or ""), "playing": snap.get("status") == "playing", "by": song.get("by") or "", "why": str(song.get("why") or "")}


# ---------- 他说过的话 ----------

async def notes(conn: Any, sealer: Sealer, owner: str, title: str, artist: str, limit: int = 8) -> list[dict[str, Any]]:
    rows = await conn.fetch("SELECT id, song_id, title, artist, quote, created_at FROM music_song_notes WHERE owner=$1 AND song_key=$2 ORDER BY created_at DESC, id DESC LIMIT $3",
                            owner, song_key(title, artist), max(1, min(50, limit)))
    return [{"id": r["id"], "song_id": r["song_id"], "title": r["title"], "artist": r["artist"], "quote": sealer.open(r["quote"]), "created_at": r["created_at"].isoformat()} for r in rows]


async def remember_note(conn: Any, sealer: Sealer, owner: str, song: dict[str, Any], quote: str) -> dict[str, Any]:
    """逐字记下他对这首歌说的话。返回 {id, duplicate}。没配加密密钥时抛 SealError（不存明文）。"""
    title, artist = str(song.get("title") or "").strip()[:300], str(song.get("artist") or "").strip()[:300]
    quote = (quote or "").strip()
    if not title:
        raise ValueError("不知道是哪首歌")
    if not quote:
        raise ValueError("没有可记的原话")
    quote = quote[:NOTE_MAX]
    if not sealer.ready:
        raise SealError("没配加密密钥，不能记")
    for n in await notes(conn, sealer, owner, title, artist, 50):
        if n["quote"] == quote:
            return {"id": n["id"], "duplicate": True}
    nid = await conn.fetchval("INSERT INTO music_song_notes(owner, song_key, song_id, title, artist, quote) VALUES ($1,$2,$3,$4,$5,$6) RETURNING id",
                              owner, song_key(title, artist), str(song.get("id") or "")[:150], title, artist, sealer.seal(quote))
    return {"id": nid, "duplicate": False}


async def recent_notes(conn: Any, sealer: Sealer, owner: str, limit: int = 12) -> list[dict[str, Any]]:
    rows = await conn.fetch("SELECT title, artist, quote, created_at FROM music_song_notes WHERE owner=$1 ORDER BY created_at DESC, id DESC LIMIT $2", owner, max(1, min(50, limit)))
    return [{"title": r["title"], "artist": r["artist"], "quote": sealer.open(r["quote"]), "created_at": r["created_at"].isoformat()} for r in rows]


async def notes_block(conn: Any, sealer: Sealer, owner: str, tz: Any, limit: int = 12) -> str:
    """挑歌时参考：他对哪些歌说过什么（原话）。没有就是空串。"""
    got = await recent_notes(conn, sealer, owner, limit)
    if not got:
        return ""
    return "他对一些歌说过的话（原话，挑歌时可以参考他喜欢哪里）：\n" + "\n".join(
        f"- {datetime.fromisoformat(n['created_at']).astimezone(tz).strftime('%m-%d')}《{n['title']}》{n['artist']}：「{n['quote']}」" for n in got)


# ---------- 听歌记录 ----------

async def listen_stats(conn: Any, owner: str, song: dict[str, Any], tz: Any, library_song: dict[str, Any] | None = None) -> dict[str, Any]:
    """这首歌（同名同歌手的各版本合计）他在箱庭里的听歌记录。"""
    title, artist, sid = str(song.get("title") or ""), str(song.get("artist") or ""), str(song.get("id") or "")
    key = song_key(title, artist)
    rows = await conn.fetch(
        """SELECT song_id, title, artist, outcome, started_at FROM music_plays
           WHERE owner=$1 AND (song_id=$2 OR ($3 <> '' AND starts_with(lower(artist), lower($3)))) ORDER BY started_at LIMIT 5000""", owner, sid, music_lore.artist_core(artist))
    mine = [r for r in rows if r["song_id"] == sid or song_key(r["title"], r["artist"]) == key]
    now = datetime.now(timezone.utc)
    week = [r for r in mine if (now - r["started_at"]).total_seconds() <= 7 * 86400]
    bands: Counter[str] = Counter()
    for r in mine:
        if r["outcome"] != "skipped":
            h = r["started_at"].astimezone(tz).hour
            bands[next(name for lo, hi, name in music_history.BANDS if lo <= h < hi)] += 1
    out: dict[str, Any] = {
        "plays": len(mine), "finished": sum(r["outcome"] == "finished" for r in mine), "skipped": sum(r["outcome"] == "skipped" for r in mine),
        "plays_week": len(week), "finished_week": sum(r["outcome"] == "finished" for r in week),
        "first_heard": mine[0]["started_at"].astimezone(tz).date().isoformat() if mine else "",
        "usual_time": bands.most_common(1)[0][0] if bands else "",
        "ids": sorted({r["song_id"] for r in mine} | ({sid} if sid else set())),
    }
    if library_song is not None:
        out["library_plays"] = int(library_song.get("playCount") or 0)
        out["starred"] = bool(library_song.get("starred"))
    return out


async def her_lines(conn: Any, owner: str, ids: list[str], limit: int = 6) -> list[dict[str, Any]]:
    if not ids:
        return []
    rows = await conn.fetch("""SELECT kind, line, outcome, shown_at FROM nijika_offer_signals WHERE owner=$1 AND kind LIKE 'music.%' AND line <> '' AND song_id = ANY($2::text[])
                               ORDER BY shown_at DESC, id DESC LIMIT $3""", owner, ids, limit)
    return [{"kind": r["kind"], "line": r["line"], "outcome": r["outcome"], "shown_at": r["shown_at"].isoformat()} for r in rows]


async def cached_lyrics(conn: Any, song_id: str) -> list[dict[str, Any]]:
    if not song_id:
        return []
    lines = await conn.fetchval("SELECT lines FROM music_lyrics_cache WHERE song_id=$1", song_id)
    return [ln for ln in (lines or []) if isinstance(ln, dict) and str(ln.get("text") or "").strip()]


# ---------- 全貌 ----------

async def context(conn: Any, sealer: Sealer, owner: str, song: dict[str, Any], tz: Any, *, library_song: dict[str, Any] | None = None,
                  lyrics: list[dict[str, Any]] | None = None, lore: dict[str, Any] | None = None) -> dict[str, Any]:
    """她聊这首歌手里有的东西。lore 不给就只看缓存（不联网）；lyrics 不给就用缓存里的。"""
    title, artist = str(song.get("title") or ""), str(song.get("artist") or "")
    stats = await listen_stats(conn, owner, song, tz, library_song)
    if lore is None:
        lore = await music_lore.cached(conn, title, artist)
    if lyrics is None:
        lyrics = await cached_lyrics(conn, str(song.get("id") or ""))
    return {
        "song": {"id": str(song.get("id") or ""), "title": title, "artist": artist, "album": str((library_song or song).get("album") or song.get("album") or ""),
                 "year": (library_song or song).get("year") or "", "genre": (library_song or {}).get("genre") or "",
                 "playing": bool(song.get("playing")), "by": song.get("by") or "", "why": song.get("why") or ""},
        "stats": stats,
        "notes": await notes(conn, sealer, owner, title, artist, 8),
        "said": await her_lines(conn, owner, stats["ids"]),
        "lore": lore,
        "lyrics": lyrics,
    }


def render(ctx: dict[str, Any], tz: Any, lyric_lines: int = 40) -> str:
    s, st = ctx["song"], ctx["stats"]
    head = f"{'正在放' if s.get('playing') else '播放器停在'}：《{s['title']}》{s['artist']}"
    meta = [f"专辑《{s['album']}》" if s.get("album") else "", str(s.get("year") or ""), str(s.get("genre") or "")]
    head += "（" + " · ".join(m for m in meta if m) + "）" if any(meta) else ""
    if s.get("by") == "nijika":
        head += "（你排进队列的" + (f"，当时理由：{s['why']}" if s.get("why") else "") + "）"
    lines = [head]
    heard = f"他在箱庭里放过这首 {st['plays']} 次（听完 {st['finished']}、切掉 {st['skipped']}），这周 {st['plays_week']} 次"
    if st["plays"]:
        heard += f"；第一次是 {st['first_heard']}" + (f"，常在{st['usual_time']}听" if st["usual_time"] else "")
    else:
        heard = "他在箱庭里还没放过这首"
    extra = []
    if "library_plays" in st:
        extra.append(f"曲库里所有设备合计播放 {st['library_plays']} 次")
        extra.append("已收藏" if st["starred"] else "没收藏")
    lines.append("听歌记录（程序统计，只含在箱庭网页里听的）：" + heard + ("；" + "，".join(extra) if extra else "") + "。")
    if ctx["notes"]:
        lines.append("他以前说过的关于这首的原话（可以逐字呼应，不要改写成别的意思）：\n" + "\n".join(
            f"- {datetime.fromisoformat(n['created_at']).astimezone(tz).strftime('%Y-%m-%d')}：「{n['quote']}」" for n in ctx["notes"]))
    if ctx["said"]:
        lines.append("你以前对这首说过的话（已经讲过的点不要再讲一遍）：\n" + "\n".join(
            f"- {datetime.fromisoformat(x['shown_at']).astimezone(tz).strftime('%Y-%m-%d')}：{x['line']}" for x in ctx["said"]))
    lore = ctx.get("lore")
    if lore and lore.get("facts"):
        lines.append("查到的背景资料（查证过标题和歌手对得上的，可以当事实讲，讲的时候说出出处；资料里没有的，你自己记得的只能说是印象）：\n" + music_lore.render(lore))
    else:
        lines.append("背景资料：没有查到可核对的（或还没查）。想讲背景可以调 music 工具 operation=lore 去查；查不到时你记得的只能说是印象，不要说得像查证过。")
    if ctx["lyrics"]:
        body = []
        for ln in ctx["lyrics"][:lyric_lines]:
            body.append(str(ln["text"]).strip() + (f" / {ln['sub']}" if ln.get("sub") else ""))
        lines.append("歌词（曲库缓存，只供你理解这首歌，不要大段引用）：\n" + "\n".join(body))
    return "\n".join(lines)


async def chat_block(conn: Any, sealer: Sealer, tz: Any, *, owner: str | None = None, song: dict[str, Any] | None = None) -> str:
    """放进对话系统提示的一段：正在放的这首歌的全貌。没在放歌就是空串。只读缓存，不联网。"""
    song = song or await now_playing(conn, owner)
    if not song:
        return ""
    who = owner or song.get("owner") or ""
    ctx = await context(conn, sealer, who, song, tz)
    return render(ctx, tz)
