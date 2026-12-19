"""听歌时聊这首歌：她手里的这首歌的全貌，和记住他说过的话（2026-11-11，高智能重塑第三版第 5 块）。

- 全貌（context / render）：专辑年份风格、听歌记录（总次数、这周次数、第一次是哪天、常在什么时候听、有没有收藏）、
  他以前说过的原话、她以前对这首说过的话、查到的背景资料（music_lore 的缓存）、曲库里缓存的歌词和翻译。
- 随时带歌进对话（chat_block）：只要播放器在报告歌（music_sessions 里 30 秒内有心跳），他在对话里说的每句话都带上这首，
  不看 music_sessions.enabled。那个开关只管她能不能动播放器队列，不管她知不知道在放什么。
- 记住他说的（remember_note / notes）：music_song_notes 存原话，Sealer 加密；按 song_key 归一，同名同歌手的不同版本算同一首。
  逐字记，不改写、不概括；同一句话同一首歌不重复记。
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from . import domain_registry, music_history, music_lore
from .music_art_catalog import get_album_art_prefs, subject_label, variant_label
from .music_lore import song_key
from .seal import Sealer, SealError

NOTE_MAX = 400
FRESH_SECONDS = music_history.SESSION_ACTIVE_SECONDS


async def song_art_context_for_talk(
    conn: Any,
    sealer: Sealer,
    *,
    song_id: str,
    album_id: str = "",
    artist: str = "",
) -> dict[str, Any] | None:
    """读取当前歌曲的曲绘共赏状态，SAVEPOINT 隔离不污染外层事务。"""
    if not song_id or not hasattr(conn, "fetchrow"):
        return None

    async def _query() -> dict[str, Any] | None:
        img_rows = await conn.fetch(
            """SELECT DISTINCT ON (i.id) i.id, i.created_at, i.starred_at, a.variant, a.board
                 FROM music_song_art a
                 JOIN atelier_images i ON i.role = 'result' AND i.archived_at IS NULL
                 JOIN atelier_versions v ON v.id = i.version_id
                WHERE a.song_id = $1 AND (v.work_id = a.atelier_work_id OR i.id = a.atelier_image_id)
                ORDER BY i.id, a.created_at DESC""",
            song_id,
        )
        sp = await conn.fetchrow(
            """SELECT p.cover_image_id, p.character_name,
                      (ci.id IS NOT NULL AND ci.archived_at IS NULL) AS cover_ok
                 FROM music_song_art_song_prefs p
                 LEFT JOIN atelier_images ci ON ci.id = p.cover_image_id
                WHERE p.song_id = $1""",
            song_id,
        )
        cover_id = int(sp["cover_image_id"]) if sp and sp["cover_image_id"] and sp["cover_ok"] else 0
        locked_char = " ".join(str(sp["character_name"] or "").split())[:120] if sp else ""
        if not locked_char and artist:
            hints: list[str] = []
            core = music_lore.norm(music_lore.artist_core(artist))
            if len(core) >= 2:
                hints.append(core[:120])
            for tok in music_lore._artist_tokens(artist):  # noqa: SLF001
                if len(tok) >= 2 and tok[:120] not in hints:
                    hints.append(tok[:120])
            if hints:
                cname = await conn.fetchval(
                    """SELECT character_name FROM music_song_art_artist_prefs
                        WHERE artist_key = ANY($1::text[]) AND character_name <> ''
                        ORDER BY updated_at DESC LIMIT 1""",
                    hints[:6],
                )
                locked_char = " ".join(str(cname or "").split())[:120]
        alb_style_label = alb_subject_label = ""
        if album_id:
            pref = await get_album_art_prefs(conn, album_id)
            alb_style_label = pref["style_label"]
            alb_subject_label = subject_label(pref["subject"]) or pref["subject"]

        if not img_rows and not locked_char and not alb_style_label and not alb_subject_label:
            return None

        ordered = sorted(
            img_rows,
            key=lambda r: (1 if (cover_id and int(r["id"]) == cover_id) else 0, r["created_at"].isoformat() if r["created_at"] else "", int(r["id"])),
            reverse=True,
        )
        top = ordered[0] if ordered else None
        summary = ""
        if top and top["board"] and sealer.ready:
            try:
                summary = " ".join(str(json.loads(sealer.open(top["board"])).get("summary") or "").split())[:60]
            except Exception:  # noqa: BLE001
                summary = ""
        return {
            "count": len(ordered),
            "starred_count": sum(1 for r in ordered if r["starred_at"] is not None),
            "has_cover": bool(cover_id and any(int(r["id"]) == cover_id for r in ordered)),
            "active_label": variant_label(str(top["variant"] or "")) if top else "",
            "summary": summary,
            "locked_character": locked_char,
            "album_style_label": alb_style_label,
            "album_subject_label": alb_subject_label,
        }

    try:
        in_tx = bool(callable(getattr(conn, "is_in_transaction", None)) and conn.is_in_transaction())
        if in_tx and hasattr(conn, "transaction"):
            async with conn.transaction():
                return await _query()
        return await _query()
    except Exception:  # noqa: BLE001
        return None


async def now_playing(conn: Any, owner: str | None = None) -> dict[str, Any] | None:
    """播放器最近 30 秒内报告的当前歌（放着或停着都算）。不看「虹夏配合」开关。"""
    row = await conn.fetchrow(
        f"""SELECT owner, snapshot FROM music_sessions WHERE updated_at > now() - interval '{FRESH_SECONDS} seconds'
            AND ($1::text IS NULL OR owner=$1 OR ($1='owner' AND owner LIKE 'owner:%'))
            ORDER BY (snapshot->>'status' = 'playing') DESC, updated_at DESC LIMIT 1""", owner)
    snap = row["snapshot"] if row and isinstance(row["snapshot"], dict) else {}
    song = snap.get("song") if isinstance(snap.get("song"), dict) else None
    if not song or not song.get("title"):
        return None
    return {"owner": row["owner"], "id": str(song.get("id") or ""), "title": str(song["title"]), "artist": str(song.get("artist") or ""),
            "album": str(song.get("album") or ""), "playing": snap.get("status") == "playing", "by": song.get("by") or "", "why": str(song.get("why") or "")}


# ---------- 他说过的话 ----------

async def notes(conn: Any, sealer: Sealer, owner: str, title: str, artist: str, limit: int = 8, *,
                version_id: str | None = None) -> list[dict[str, Any]]:
    # 歌评簿默认跨版本；页面话题指定版本时先选对象，再取最近原话。
    rows = await conn.fetch(
        """SELECT id, song_id, title, artist, quote, created_at FROM music_song_notes
           WHERE owner=$1 AND song_key=$2 AND ($4::text IS NULL OR song_id=$4)
           ORDER BY created_at DESC, id DESC LIMIT $3""",
        owner, song_key(title, artist), max(1, min(50, limit)), version_id,
    )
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


def _clip_line(text: Any, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 1)] + "…"


def _extract_day_page_echo(page: dict[str, Any]) -> tuple[str, str]:
    place = ""
    for item in page.get("places") or []:
        if isinstance(item, dict):
            cand = _clip_line(item.get("name"), 24)
            if cand:
                place = cand
                break
        elif isinstance(item, str) and item.strip():
            place = _clip_line(item, 24)
            break
    summary = ""
    for item in page.get("journal") or []:
        if not isinstance(item, dict):
            continue
        mood = _clip_line(item.get("mood"), 18)
        body = _clip_line(item.get("body"), 44)
        summary = body or mood
        if summary:
            break
    if not summary:
        techo = page.get("techo") if isinstance(page.get("techo"), dict) else {}
        for ch in techo.get("chapters") or []:
            if isinstance(ch, dict):
                cand = _clip_line(ch.get("title") or ch.get("summary"), 36)
                if cand:
                    summary = cand
                    break
    return place, summary


async def song_memory(conn: Any, sealer: Sealer, owner: str, song: dict[str, Any], tz: Any) -> dict[str, Any]:
    """聚合单曲时光铭牌：收听次数/常听时段、本人加密短评、相关日页地点记忆、已缓存背景资料（零外网阻塞）。"""
    eff_tz = tz or timezone.utc
    title, artist = str(song.get("title") or ""), str(song.get("artist") or "")
    stats = await listen_stats(conn, owner, song, eff_tz)
    formatted_notes = []
    if sealer and sealer.ready and title:
        for n in await notes(conn, sealer, owner, title, artist, limit=12):
            formatted_notes.append({
                "id": int(n["id"]),
                "quote": str(n["quote"]),
                "created_at": str(n["created_at"]),
            })
    lore = await music_lore.cached(conn, title, artist) if (title or artist) else None
    lore_facts = [str(x) for x in (lore.get("facts") or [])[:6] if str(x or "").strip()] if lore else []

    ids = stats.get("ids") or ([str(song.get("id") or "")] if song.get("id") else [])
    day_counts: Counter[Any] = Counter()
    last_played = ""
    if ids:
        play_rows = await conn.fetch(
            """SELECT started_at FROM music_plays
                WHERE owner=$1 AND song_id = ANY($2::text[]) AND started_at IS NOT NULL
                ORDER BY started_at DESC LIMIT 300""",
            owner, ids,
        )
        if play_rows:
            last_played = play_rows[0]["started_at"].astimezone(eff_tz).date().isoformat()
        for r in play_rows:
            d = r["started_at"].astimezone(eff_tz).date()
            day_counts[d] += 1

    day_echoes: list[dict[str, Any]] = []
    if sealer and sealer.ready and day_counts:
        top_days = sorted(day_counts.items(), key=lambda kv: (kv[1], kv[0].toordinal()), reverse=True)[:5]
        day_reader = domain_registry.get_day_page_reader()
        for d, cnt in top_days:
            if day_reader is None:
                break
            try:
                dp = await day_reader(conn, sealer, d)
            except Exception:  # noqa: BLE001
                continue
            page = dp.get("page") if isinstance(dp, dict) else None
            if not isinstance(page, dict):
                continue
            place, summary = _extract_day_page_echo(page)
            if not place and not summary:
                continue
            day_echoes.append({
                "date": d.isoformat(),
                "plays": int(cnt),
                "place": place,
                "summary": summary,
            })
            if len(day_echoes) >= 3:
                break

    plays = int(stats.get("plays") or 0)
    band = str(stats.get("usual_time") or "")
    whisper = ""
    if formatted_notes:
        whisper = f"「{_clip_line(formatted_notes[0]['quote'], 26)}」"
    elif day_echoes:
        first_echo = day_echoes[0]
        tail = first_echo["place"] or first_echo["summary"]
        whisper = _clip_line(f"{first_echo['date']} · {tail}", 32)
    elif plays >= 3 and band:
        whisper = f"听过 {plays} 次 · 常在{band}"
    elif plays >= 2:
        whisper = f"听过 {plays} 次"

    return {
        "song_id": str(song.get("id") or ""),
        "plays": plays,
        "finished": int(stats.get("finished") or 0),
        "first_played": str(stats.get("first_heard") or ""),
        "last_played": last_played,
        "band": band,
        "whisper": whisper,
        "notes": formatted_notes,
        "day_echoes": day_echoes,
        "lore_facts": lore_facts,
    }


async def her_lines(conn: Any, owner: str, ids: list[str], limit: int = 6) -> list[dict[str, Any]]:
    if not ids:
        return []
    rows = await conn.fetch("""SELECT kind, line, outcome, shown_at FROM nijika_offer_signals
                               WHERE (owner=$1 OR ($1='owner' AND owner LIKE 'owner:%'))
                                 AND kind LIKE 'music.%' AND line <> '' AND song_id = ANY($2::text[])
                               ORDER BY shown_at DESC, id DESC LIMIT $3""", owner, ids, limit)
    return [{"kind": r["kind"], "line": r["line"], "outcome": r["outcome"], "shown_at": r["shown_at"].isoformat()} for r in rows]


async def cached_lyrics(conn: Any, song_id: str) -> list[dict[str, Any]]:
    if not song_id:
        return []
    lines = await conn.fetchval("SELECT lines FROM music_lyrics_cache WHERE song_id=$1", song_id)
    return [ln for ln in (lines or []) if isinstance(ln, dict) and str(ln.get("text") or "").strip()]


async def lyrics_status_summary(conn: Any, song_id: str) -> str:
    """一句话概括这首歌当前在听歌页的歌词状态（同步跟唱 / 无时间轴不跟唱 / 已隐藏 / 暂无缓存）。"""
    sid = str(song_id or "").strip()
    if not sid:
        return ""
    if await conn.fetchval("SELECT 1 FROM music_lyrics_hidden WHERE song_id=$1", sid):
        return "已隐藏（用户暂不显示歌词）"
    row = await conn.fetchrow("SELECT synced, lines, source, note FROM music_lyrics_cache WHERE song_id=$1", sid)
    if row is None:
        return "暂无缓存记录"
    lines = [ln for ln in (row["lines"] or []) if isinstance(ln, dict) and str(ln.get("text") or "").strip()]
    note = " ".join(str(row["note"] or "").split()).strip()[:120]
    src = str(row["source"] or "").strip()
    if not lines:
        return f"暂无可用歌词（{note}）" if note else "暂无可用歌词"
    sync_txt = "带时间轴（可跟唱滚动）" if row["synced"] else "无时间轴（不跟唱）"
    bits = [f"{sync_txt}，共 {len(lines)} 行"]
    if src:
        bits.append(f"来源 {src}")
    if note:
        bits.append(f"页面提示：「{note}」")
    return "；".join(bits)


async def song_focus_line(conn: Any, focus_ctx: dict[str, Any] | None) -> str:
    """聚焦对象是听歌歌曲时，返回含 song_id 与当前歌词状态的一行摘要；非歌曲对象返回空串。"""
    if not isinstance(focus_ctx, dict) or str(focus_ctx.get("kind") or "").strip() != "song":
        return ""
    sid = str(focus_ctx.get("id") or "").strip()
    if not sid:
        return ""
    title = str(focus_ctx.get("title") or "").strip()[:120]
    artist = str(focus_ctx.get("subtitle") or "").strip()[:80]
    lyr = await lyrics_status_summary(conn, sid)
    return (
        f"当前聚焦歌曲：《{title}》" + (f" · {artist}" if artist else "") + f"（song_id={sid}"
        + (f"；歌词状态：{lyr}" if lyr else "")
        + "）"
    )


# ---------- 全貌 ----------

async def context(conn: Any, sealer: Sealer, owner: str, song: dict[str, Any], tz: Any, *, library_song: dict[str, Any] | None = None,
                  lyrics: list[dict[str, Any]] | None = None, lore: dict[str, Any] | None = None,
                  exact_version: bool = False) -> dict[str, Any]:
    """她聊这首歌手里有的东西。lore 不给就只看缓存（不联网）；lyrics 不给就用缓存里的。"""
    title, artist = str(song.get("title") or ""), str(song.get("artist") or "")
    stats = await listen_stats(conn, owner, song, tz, library_song)
    if lore is None:
        lore = await music_lore.cached(conn, title, artist)
    sid_str = str(song.get("id") or "")
    alb_id_str = str((library_song or song).get("albumId") or song.get("album_id") or "")
    if lyrics is None:
        lyrics = await cached_lyrics(conn, sid_str)
    song_notes = await notes(conn, sealer, owner, title, artist, 8, version_id=sid_str if exact_version else None)
    said = await her_lines(conn, owner, stats["ids"])
    song_art_ctx = await song_art_context_for_talk(
        conn, sealer, song_id=sid_str, album_id=alb_id_str, artist=artist,
    )
    return {
        "song": {"id": sid_str, "title": title, "artist": artist, "album": str((library_song or song).get("album") or song.get("album") or ""),
                 "year": (library_song or song).get("year") or "", "genre": (library_song or {}).get("genre") or "",
                 "playing": bool(song.get("playing")), "by": song.get("by") or "", "why": song.get("why") or ""},
        "stats": stats,
        "notes": song_notes,
        "said": said,
        "lore": lore,
        "lyrics": lyrics,
        "song_art": song_art_ctx,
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
    art_ctx = ctx.get("song_art")
    if isinstance(art_ctx, dict):
        art_bits: list[str] = []
        if art_ctx.get("count"):
            bit = f"已画 {art_ctx['count']} 张曲绘"
            if art_ctx.get("starred_count"):
                bit += f"（收藏 {art_ctx['starred_count']} 张）"
            if art_ctx.get("has_cover"):
                bit += "、已钦定主封面"
            if art_ctx.get("active_label") or art_ctx.get("summary"):
                desc = " · ".join(x for x in (art_ctx.get("active_label"), art_ctx.get("summary")) if x)
                bit += f"，当前主图：{desc}"
            art_bits.append(bit)
        if art_ctx.get("locked_character"):
            art_bits.append(f"角色底牌已锁定为「{art_ctx['locked_character']}」")
        if art_ctx.get("album_style_label"):
            art_bits.append(f"所在专辑已定「{art_ctx['album_style_label']}」连载画风")
        if art_ctx.get("album_subject_label"):
            art_bits.append(f"所在专辑已定画「{art_ctx['album_subject_label']}」")
        if art_bits:
            lines.append("曲绘共赏状态（仅供聊到画面或品味时自然接话，不主动刷屏参数）：" + "；".join(art_bits) + "。")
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
