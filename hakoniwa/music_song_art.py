"""听歌时的曲绘背景（v2：解绑自由创作与构图 + 工具联网查歌 + 角色立绘参考图 + 画桌队列 + 胶片暗房后处理）。

用户在播放页点「曲绘」才画（2026-11-16 需求：「曲绘感觉还是手动点击触发吧 不设上限」），收藏的歌可自动画，不设每日上限。
曲绘只盖在背景上、不往壁纸表里写，用户自己挂的壁纸也照样盖（同日：「听歌时盖过壁纸」）。壁纸卡带被锁时不换背景。

设置（2026-11-16 / 2026-11-17 用户拍板）：
- 画什么 subject：song / character / scenery / nijika_cast / cast（从选中的角色里挑）。
  曲库对得上的角色曲、团体曲（song / character / nijika_cast），程序写作品和角色的日文原名；
  每个人都有官方立绘时把立绘当参考图（一次最多 16 张），有人没有或图下不来就只写日文名。
  nijika、kessoku、scenery 绝不挂载外部动漫角色立绘。
- 参考图边界（2026-11-17 用户决定）：停用专辑封面原图参考（避免封面大字、边框与商业赛璐珞污染胶片画风），配色只用文字写；
  参考图仅留给角色官方立绘与人设图。
- 跟着此刻走 moment（2026-11-17 用户决定）：默认关闭；手动开启时才严格按此刻的东京季节、时段与天气绘制。
- 画风 style：auto / preset / rotate / limited。选到「胶片水彩」（film）时，生成后自动执行三步 PIL 暗房胶片纸纹后处理，
  其余画师风格保留生图原图（2026-11-17 用户决定）。
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import random
import re
import time
import unicodedata
from typing import Any, NamedTuple
from urllib.parse import quote, urlparse

import asyncpg
import httpx
from PIL import Image
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import atelier, blobstore, clock, domain_registry, http_core, music, music_art_story, music_cast_catalog as mcc, music_lore, music_media, music_mv, nijika_drawings, space_wallpaper
from .auth import Principal
from .seal import Sealer
from .streams import publish_space_event
from . import music_art_ideas as ideas, music_art_presets as art_presets, music_art_refs as refs, music_art_taste as art_taste, music_bring
from . import music_art_forms as forms, music_art_selection as selection
from .music_art_forms import resolve as _resolve_form, material_for as _form_material
from .music_art_ideas import (
    _BOARD_TOOLS,
    ART_FORMS, DIRECTION_FIELDS, board_notes, BOARD_SYSTEM as BOARD_SYSTEM, BoardError, clean_refs as _clean_refs, form_system as _form_system,
    recent_song_art_error,
)
from .music_art_refs import (
    TOKYO, WEATHER_TTL, _WMO, _artist_cache_hints, _cache_ref_image, _cached_artist_refs,
    _cached_ref_image_id, _cached_song_refs, _cast_has_all_official_refs, _cast_official_entries,
    _daypart, _deck_payload, _dedupe_extra_refs, _live_deck_images, _resolve_refs, _resolve_refs_detailed, _season, _temp_feel,
    _weather_cache, _weather_word, current_weather, is_usable_auto_ref_image, moment_now, resolve_locked_deck,
)
from .brain.llm import LLM, LLMError
from .brain.llm import load_config
from .music_art_collections import lineup_routes
from .music_song_art_view import _display_label_for_variant_and_style, _format_song_art_image_row
from .music_art_catalog import (
    ALL_STYLE_CATALOG, ANIME_PROPORTION_ZH, AUTO_PRIMARY_RATIO, AUTO_PRIMARY_STYLES, AUTO_SECONDARY_STYLES, AUTO_STYLE_HISTORY,
    BAN_CHAR_ZH, BAN_SCENERY_ZH, BAN_ZH, BOUND_PREFIX, CAST_KEY, COUNT_KEY, DIRECTOR_CHIPS,
    DEFAULT_FAVORITE_STYLES, DEFAULT_FIXED, DEFAULT_OUTFIT, DEFAULT_OUTFITS, DEFAULT_POOL, DEFAULT_STYLE, DEFAULT_SUBJECT,
    FAVORITES_KEY, FILM_COOL_ZH, FILM_LOOK_CLASSIC, FILM_NIGHT_ZH, FILM_ZH, FIXED_KEY,
    LEGACY_STYLE_CATALOG, OUTFIT_KEY, POOL_KEY, PORTRAIT_POSTER_SIZE, PORTRAIT_SIZE,
    REF_CAST_ONLY_SENTENCE as _REF_CAST_ONLY_SENTENCE, REF_SENTENCE as _REF_SENTENCE, REF_USE_ZH, SIZE,
    SLENDER_ZH, STORY_DEFAULT_MODES, STORY_DEFAULT_SCENES, STORY_MODE_KEY, STORY_SCENES_KEY,
    STYLES, STYLE_CATALOG, STYLE_KEY, STYLE_NAMES, SUBJECT_KEY, SUBJECT_MODES, WHO_TEXT,
    _LEGACY_DEFAULT_POOL_SET, _PREV_11_DEFAULT_POOL_SET, _PREV_14_DEFAULT_POOL_SET, _PREV_19_DEFAULT_POOL_SET, _PREV_20_DEFAULT_POOL_SET, _PREV_22_DEFAULT_POOL_SET,
    annotate_or_filter_pin as _annotate_or_filter_pin, apply_batch_draw_intent, apply_outfit_to_note, apply_single_draw_intent,
    art_orientation, auto_style_slot_choices, bound_variant, canvas_direction as _canvas_direction,
    cast_drawings, clean_pool, draw_plan_context, extract_version_style_key, favorite_styles_from_scores,
    film_postprocess_mode, format_audio_profile, get_album_art_prefs, infer_style_key_from_text,
    is_classic_film, is_draw_variant, is_valid_variant, look_text, merge_director_note, mix_ref_sentence,
    normalize_orientation, orient_art_row_sql as _orient_art_row_sql, orient_img_sql as _orient_img_sql,
    queue_label as _queue_label, recent_result_styles, restore_draw_snapshot,
    preference_subject, prefs_with_subject, promote_repaired_cover, resolve_art_size,
    resolve_film_stock, sanitize_camera_orientation as _sanitize_camera_orientation, should_apply_film_postprocess, size_orientation,
    style_key_from_variant_or_board, subject_keys, subject_label, variant_label, variant_of,
)
from . import gallery_runtime_adapter
from . import music_history

log = logging.getLogger(__name__)

ALBUM_KEY = "music.song_art.album_reuse"
MOMENT_KEY = "music.song_art.moment"
AUTO_FAV_KEY = "music.song_art.auto_favorites"
# 「自动曲绘」：开着时每首歌都自动画（画过的直接盖上），不只收藏的歌。默认关；放满多久才画沿用收藏自动画。
AUTO_ALL_KEY = "music.song_art.auto_all"
# 自动画要先听满多少秒（0 是一放就画）。默认 10 秒，设置面板里可调；用来挡住快速切歌时白画。
ART_FORM_KEY = "music.song_art.art_form"
AUTO_AFTER_KEY = "music.song_art.auto_after"
DRAW_COUNT_KEY = "music.song_art.draw_count"   # 画图面板一次画几张，记住上次选的（2026-11-28 用户点选）；自动画仍是 1 张
DEFAULT_AUTO_AFTER = 10
AUTO_AFTER_MAX = 600
# 「曲绘也盖住其他页面」：开着（默认）时去别的页也盖着；关了只在听歌页盖，离开回到原壁纸、回来再盖上。
EVERYWHERE_KEY = "music.song_art.everywhere"
# 「曲绘留作桌面」：开着时曲绘盖上后换歌、放完都不变回去，一直当桌面，直到下一张曲绘盖上或用户自己换壁纸。默认关。
# 现在留着的是哪张记在 PINNED_KEY（歌、设置、图片地址），刷新页面或换设备打开还是它。
KEEP_KEY = "music.song_art.keep"
PINNED_KEY = "music.song_art.pinned"
_PIN_URL_RE = re.compile(r"^/api/(?:music/song-art/[^/?#]{1,300}/image\?v=[a-z0-9_\-.]{3,40}(?:&t=\d{1,12})?|atelier/images/\d{1,12}/image)$")
_LOCK_KEY = 8726410516
_ID_RE = re.compile(r"^(?:[A-Za-z0-9_\-.]{1,96}|online:[a-z0-9_-]{2,24}:[A-Za-z0-9_\-.|=:]{1,140})$")

# 曲绘提示词主要用中文（2026-11-16 用户 ref：「那提示词主要让他用中文吧 我比较容易看懂」）。作品名、角色名用日文原文
# （用户实测日文原名画得更像），胶片型号、画师名保留原文。正向提示词不再塞歌名与歌词原句，免得诱发画面出字。
# 虹夏采用 V2 灵动母版（年轮 ref / 产物记录）：锁纯 2D 骨相与标志特征，允许随场景变换丸子头、散发或帽饰。
NIJIKA_LOOK = mcc.NIJIKA_LOOK
# 画风设成「固定一种」（preset）时用哪一种，记在 FIXED_KEY，默认胶片水彩。每首歌按「画什么-画风」各存一张：
# 固定的是胶片时还叫 xxx-preset（和以前画的接得上），固定成别的画风时叫 xxx-preset.画风编号，换一种固定画风不会拿到另一种的旧图。
SONG_ART = "song_art"

BOARD_PURPOSE = "music.song_art"
SIDE_PURPOSE = "music.song_art.side"
IMAGE_PURPOSE = "image.song_art"
SONG_ART_QUALITY = "medium"
RECENT_BOARDS = 8
LYRICS_MAX = 3000
BOARD_FIELD_MAX = 1000
USER_NOTE_MAX = 1000
# 写分镜一次回答的输出上限。有的模型把思考也算进输出，4096 会被思考占满、分镜正文写不出来。
BOARD_MAX_TOKENS = 12000
MAX_TOOL_ROUNDS = 3
MAX_REFS = atelier.MAX_INPUT_IMAGES
BATCH_MAX_TOTAL = 9
BATCH_MODES = ("diff", "same")
_TASKS: dict[tuple[str, str], asyncio.Task[Any]] = {}
_EXTRA_TASKS: dict[tuple[str, str], set[asyncio.Task[Any]]] = {}
_STORYBOARDING_COUNT: dict[tuple[str, str], int] = {}
_SB_SEQ = 0
_SB_TICKETS: dict[str, dict[str, Any]] = {}
_CANCELED_CLIENT_TOKENS: list[str] = []
_USER_CANCEL = "用户取消曲绘"


def _mark_client_token_canceled(tok: str) -> None:
    clean = str(tok or "").strip()[:64]
    if not clean or clean in _CANCELED_CLIENT_TOKENS:
        return
    _CANCELED_CLIENT_TOKENS.append(clean)
    if len(_CANCELED_CLIENT_TOKENS) > 128:
        del _CANCELED_CLIENT_TOKENS[:-64]


def _register_sb_ticket(
    *,
    song_id: str,
    variant: str,
    count: int,
    note: str,
    task: asyncio.Task[Any] | None,
    client_token: str = "",
    size: str = SIZE,
) -> str:
    global _SB_SEQ
    _SB_SEQ += 1
    tid = f"sb-{_SB_SEQ}"
    draw_size = resolve_art_size(size)
    _SB_TICKETS[tid] = {
        "id": tid,
        "client_token": str(client_token or "").strip()[:64],
        "song_id": song_id,
        "variant": variant,
        "label": variant_label(variant) or variant,
        "count": max(1, int(count or 1)),
        "note": _clip(note, 60),
        "size": draw_size,
        "orientation": size_orientation(draw_size),
        "task": task,
    }
    return tid


def _add_storyboarding(song_id: str, variant: str, delta: int) -> None:
    if not song_id or not variant or not delta:
        return
    key = (song_id, variant)
    nxt = _STORYBOARDING_COUNT.get(key, 0) + int(delta)
    if nxt <= 0:
        _STORYBOARDING_COUNT.pop(key, None)
    else:
        _STORYBOARDING_COUNT[key] = nxt


def _clip(value: Any, n: int) -> str:
    return " ".join(str(value or "").split())[:n]


def _clip_sentence(value: Any, n: int) -> str:
    """太长时截在最后一个完整句子处，不留半个词；整段没有句号才按词边界截断。"""
    text = " ".join(str(value or "").split())
    if len(text) <= n:
        return text
    head = text[:n]
    cut = max(head.rfind(c) for c in (". ", "。", "! ", "? ", "; ", "！", "？", "；"))
    return head[: cut + 1].strip() if cut >= n // 2 else head.rsplit(" ", 1)[0].rstrip(",;:")


def _check_id(value: Any, *, allow_empty: bool = False) -> str | None:
    text = str(value or "").strip()
    if not text and allow_empty:
        return ""
    if not _ID_RE.match(text) or ".." in text:
        return None
    return text


# 曲库里的歌手、专辑对得上才认出作品角色，写日文原名。对不上、或对上的只有虹夏，就返回 None。
# 拉丁别名要全名，避免「Saki」「Hiro」这类短词误伤。
# 曲库角色与常听虚拟歌手内置人设表（定义在 music_cast_catalog.py，这里保留同名导出）
_OFFICIAL_ART = mcc.OFFICIAL_ART
SongCast = mcc.SongCast
library_cast = mcc.library_cast


def _urls_for_cast(cast: SongCast, *, board_subject: str = "", skip_self_known: bool = False) -> list[str]:
    return mcc.urls_for_cast(
        cast, max_images=atelier.MAX_INPUT_IMAGES, board_subject=board_subject, skip_self_known=skip_self_known,
    )


def official_art_urls(artist: str, album: str) -> list[str]:
    cast = library_cast(artist, album)
    return _urls_for_cast(cast) if cast is not None else []


async def _official_images(artist: str, album: str) -> list[tuple[str, bytes, str]]:
    urls = official_art_urls(artist, album)
    if not urls:
        return []
    sem = asyncio.Semaphore(4)

    async def _fetch_one(url: str) -> tuple[str, bytes, str] | None:
        async with sem:
            try:
                raw = await atelier.fetch_web_image(url)
            except atelier.AtelierError:
                return None
        mime = space_wallpaper.sniff_image(raw)
        return (url, raw, mime) if mime is not None else None

    return [r for r in await asyncio.gather(*(_fetch_one(u) for u in urls)) if r is not None]


def _active_variant(prefs: dict[str, Any], variants: list[str]) -> str:
    if prefs["subject"] != "cast":
        return variant_of(prefs["subject"], prefs["style"], prefs["style_fixed"])
    candidates = [variant_of(key, prefs["style"], prefs["style_fixed"]) for key in cast_drawings(prefs["cast"])]
    if len(candidates) == 1:
        return candidates[0]
    return next((variant for variant in variants if variant in candidates), "")


def image_url(song_id: str, variant: str, *, stamp: str = "") -> str:
    base = f"/api/music/song-art/{quote(song_id, safe='')}/image?v={quote(variant, safe='')}"
    return f"{base}&t={quote(stamp, safe='')}" if stamp else base


def atelier_title(title: str, variant: str) -> str:
    label = variant_label(variant)
    name = _clip(title, 40) or "未命名"
    return f"曲绘 · {name}" + (f"（{label}）" if label else "")


def _publish_song_art(song_id: str, variant: str, **details: Any) -> None:
    publish_space_event("resource_changed", {"collection": "song_art", "song_id": song_id, "variant": variant, **details})


# ---------- 分镜导演与联网工具 ----------

def _format_lyrics_lines(lines: Any) -> str:
    if isinstance(lines, str):
        try:
            lines = json.loads(lines)
        except json.JSONDecodeError:
            lines = []
    texts: list[str] = []
    for ln in lines if isinstance(lines, list) else []:
        text = str(ln.get("text") or "") if isinstance(ln, dict) else str(ln)
        sub = str(ln.get("sub") or "") if isinstance(ln, dict) else ""
        if text.strip():
            texts.append(text.strip() + (f" / {sub.strip()}" if sub.strip() else ""))
    return "\n".join(texts)[:LYRICS_MAX]


async def _fetch_live_lyrics(st: Any, song_id: str) -> str:
    """当本地没有歌词缓存时，按 music_media 链路现场拉一次（最多 15 秒）。"""
    async with st.pool.acquire() as conn:
        conf = await music.load(conn, st.sealer, st.settings)
    if not conf.ready:
        return ""
    media_tr = getattr(st, "music_media_transport", None)
    ext_on = media_tr is not None or getattr(st, "music_transport", None) is None
    online = music_bring_online(st, conf) if ext_on else None
    client = music.Client(conf, transport=getattr(st, "music_transport", None))
    try:
        doc = await asyncio.wait_for(
            music_media.resolve_lyrics(
                st.pool, client, song_id,
                settings=st.settings, online=online, media_transport=media_tr, external_enabled=ext_on,
            ),
            timeout=15.0,
        )
        return _format_lyrics_lines(doc.get("lines") if isinstance(doc, dict) else [])
    except Exception:  # noqa: BLE001 — 拉歌词失败不阻断分镜
        log.warning("song_art: 现场拉取 %s 歌词失败", song_id, exc_info=True)
        return ""
    finally:
        await client.aclose()
        if online is not None:
            await online.aclose()


def music_bring_online(st: Any, conf: music.Conf) -> Any:

    return music_bring.Online.from_settings(st.settings, conf.user, getattr(st, "online_transport", None))


async def _song_audio_profile(conn: Any, song_id: str) -> str:
    if not song_id or not hasattr(conn, "fetchrow"):
        return ""
    try:
        row = await conn.fetchrow(
            """SELECT bpm, energy, calm, brightness, genres, moods, related_work
                 FROM music_audio_features WHERE song_id = $1""",
            song_id,
        )
        return format_audio_profile(row)
    except Exception:  # noqa: BLE001 — 未建特征表、异常数据或离线测试桩时静默降级
        return ""


async def _lyrics_hidden(conn: asyncpg.Connection, song_id: str) -> bool:
    """用户明确点过「暂不显示」的错歌词，分镜取材与歌词工具不再读取。"""
    if not song_id:
        return False
    try:
        return bool(await conn.fetchval("SELECT 1 FROM music_lyrics_hidden WHERE song_id = $1", song_id))
    except Exception:  # noqa: BLE001 — 兼容未建该表的轻量测试桩
        return False


async def song_material(
    conn: asyncpg.Connection,
    *,
    song_id: str,
    title: str,
    artist: str,
    album: str,
    sealer: Sealer | None = None,
) -> dict[str, str]:
    """读取已缓存的歌词、资料、音频听感特征、角色立绘与 MV 信息（快路径先给模型）。"""
    hidden = await _lyrics_hidden(conn, song_id)
    if hidden:
        lyrics = ""
    else:
        row = await conn.fetchrow("SELECT lines FROM music_lyrics_cache WHERE song_id = $1", song_id)
        lyrics = _format_lyrics_lines(row["lines"] if row else [])
    lore = ""
    try:
        got = await music_lore.cached(conn, title, artist)
        lore = music_lore.render(got, limit=6) if got else ""
    except Exception:  # noqa: BLE001
        log.exception("song_art: 读歌曲资料缓存失败")
    audio_profile = await _song_audio_profile(conn, song_id)
    song_refs = await _cached_song_refs(conn, sealer, song_id)
    artist_refs_raw = await _cached_artist_refs(conn, artist)
    ref_lines: list[str] = []
    seen_urls: set[str] = set()
    for u, lbl in song_refs:
        seen_urls.add(u)
        ref_lines.append(f"- {u}（本曲已核实：{lbl}）" if lbl else f"- {u}（本曲已核实）")
    for line in artist_refs_raw.splitlines():
        if not line.strip():
            continue
        url_part = line.lstrip("- ").split("（", 1)[0].strip()
        if url_part and url_part in seen_urls:
            continue
        ref_lines.append(line)
    cached_refs = "\n".join(ref_lines)
    mv_row = await conn.fetchrow(
        "SELECT video_id, candidates FROM music_mv WHERE song_id = $1 ORDER BY checked_at DESC LIMIT 1", song_id,
    )
    mv_info = ""
    if mv_row and mv_row["video_id"]:
        vid = str(mv_row["video_id"])
        cands = mv_row["candidates"]
        if isinstance(cands, str):
            try:
                cands = json.loads(cands)
            except ValueError:
                cands = []
        mv_title = next((str(c.get("title") or "") for c in (cands or []) if isinstance(c, dict) and c.get("id") == vid), "")
        mv_info = f"MV：{mv_title}（YouTube {vid}）"
    return {
        "lyrics": lyrics, "lore": lore, "audio": audio_profile, "mv": mv_info, "cached_refs": cached_refs,
        **({"lyrics_hidden": "1"} if hidden else {}),
    }


async def recent_boards(conn: asyncpg.Connection, sealer: Sealer, limit: int = RECENT_BOARDS) -> list[str]:
    """近期分镜概要（新的在前），附加极短画风与面料避重线索，绝不回喂 scene/camera 原话。"""
    rows = await conn.fetch(
        "SELECT title, board FROM music_song_art WHERE board <> '' ORDER BY created_at DESC LIMIT $1", limit,
    )
    out: list[str] = []
    for r in rows:
        try:
            b = json.loads(sealer.open(r["board"]))
        except Exception:  # noqa: BLE001
            continue
        title = _clip(r["title"], 40)
        summary = _clip(b.get("summary"), 40)
        if title or summary:
            base = f"《{title}》{summary}" if title else summary
            cues = ideas.recent_board_cues(b) if isinstance(b, dict) else ""
            out.append(base + cues)
    return out


async def _drawing_material(
    st: Any, *, song_id: str, title: str, artist: str, album: str, allow_refs: bool, auto_style: bool,
    look_snapshot: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str], list[str], dict[str, Any] | None, list[str]]:
    async with st.pool.acquire() as conn:
        material: dict[str, Any] = await song_material(conn, song_id=song_id, title=title, artist=artist, album=album, sealer=st.sealer)
        recent = await recent_boards(conn, st.sealer)
        drafting = [
            (ticket["ideas_at"], idea)
            for ticket in _SB_TICKETS.values() if ticket["song_id"] == song_id
            for idea in reversed(ticket.get("ideas", ()))
        ]
        deck = await resolve_locked_deck(conn, song_id=song_id, artist=artist) if allow_refs else None
        recent_styles = await recent_result_styles(conn) if auto_style else []
        if auto_style:
            scores = await style_affinity(conn, st.sealer)
            material["preferred_styles"] = "、".join(k for k in favorite_styles_from_scores(scores) if scores.get(k, 0) > 0)
        dna = await art_taste.load_taste_dna(conn)
        material["taste_prompt"] = await art_taste.build_taste_prompt(conn, dna=dna)
        memory = await selection.history(conn, st.sealer, personalize=dna["enabled"], song_id=song_id)
        own_ideas = await ideas.song_history(conn, st.sealer, song_id, drafting, memory=memory)
        material.update(recent_layouts=memory.layouts, selection=memory)
        if look_snapshot is None:
            preset_params, look_note = await art_presets.active_look(conn)
        else:
            preset_params, look_note = look_snapshot["params"], look_snapshot["note"]
        material["preset_prompt"] = _join_sentences([
            art_presets.build_shot_directive(preset_params), art_presets.build_preset_prompt(preset_params, look_note),
        ])
        material.update(look_record=art_presets.compact_look_record(preset_params, look_note), framing=preset_params.get("framing", "auto"), proportion_key=preset_params.get("proportion", "auto"), outfit_key=preset_params.get("outfit", "auto"), ref_mode=preset_params.get("ref_mode", "auto"))
    if not material.get("lyrics") and not material.get("lyrics_hidden") and getattr(st, "settings", None) is not None:
        material["lyrics"] = await _fetch_live_lyrics(st, song_id)
        material["lyrics_checked"] = "1"
    return material, recent, own_ideas, deck, recent_styles


def _deck_direction(deck: dict[str, Any], artist: str) -> str:
    name = deck.get("character_name") or artist or "指定人物"
    hint = f"【用户已锁定角色底牌】画面固定画：{name}。"
    if deck.get("image_ids"):
        return hint + "程序会附上锁定的参考立绘，无需搜角色立绘，refs 留空；她的长相、发型发色和本身的头部特征以立绘为准，分镜里不要另写。"
    return hint + "若缺少角色外貌资料，可查该人物的官方设定与立绘。"


def _extract_board_dict(text: str) -> dict[str, Any]:
    raw = str(text or "").strip()
    if not raw:
        raise BoardError("模型没按格式回")
    candidates: list[str] = [m.group(1) for m in re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.S | re.I)]
    candidates.append(raw)
    decoder = json.JSONDecoder()
    fallback: dict[str, Any] | None = None
    for chunk in candidates:
        pos = 0
        while True:
            idx = chunk.find("{", pos)
            if idx < 0:
                break
            try:
                obj, end = decoder.raw_decode(chunk, idx)
            except json.JSONDecodeError:
                pos = idx + 1
                continue
            if isinstance(obj, dict):
                if any(key in obj for key in ("subject", "scene", "summary", "ideas")):
                    return obj
                fallback = obj
            pos = max(idx + 1, end)
    if fallback is not None:
        return fallback
    raise BoardError("模型没按格式回")


def parse_board(
    text: str,
    *,
    style: str,
    allow_refs: bool = True,
    allow_cover: bool | None = None,   # 兼容旧调用签名；封面传图已全局停用
    pool: tuple[str, ...] = DEFAULT_POOL,
    memory: selection.History | None = None,
    cast_names: list[str] | None = None,
    scene: str = "", summary: str = "",
) -> dict[str, Any]:
    del allow_cover
    d = _extract_board_dict(text)
    if scene:
        d = ideas.finish_scene(d, scene, summary, cast_names)
    elif memory is not None:
        d = selection.choose([d], memory, full=True, casts=[cast_names or []])[0]
    raw_key = str(d.get("style_key") or "").strip().lower()
    raw_style = _clip_sentence(d.get("style"), BOARD_FIELD_MAX) if style == "auto" else ""
    picked_style = raw_style
    auto_catalog_hit = bool(
        style == "auto"
        and raw_key in ALL_STYLE_CATALOG
        and (not raw_style or raw_style in (raw_key, ALL_STYLE_CATALOG[raw_key][0]))
    )
    if auto_catalog_hit:
        picked_style = ALL_STYLE_CATALOG[raw_key][1]
    board: dict[str, Any] = {
        "summary": _clip(d.get("summary"), 40),
        "subject": _clip_sentence(d.get("subject"), BOARD_FIELD_MAX),
        "scene": _clip_sentence(d.get("scene"), BOARD_FIELD_MAX),
        "camera": _clip_sentence(d.get("camera"), BOARD_FIELD_MAX),
        "style": picked_style,
        "refs": _clean_refs(d.get("refs"), allow_refs=allow_refs),
    }
    board.update({k: _clip(d[k], 120) for k in ("form", *DIRECTION_FIELDS, *selection.FIELDS) if isinstance(d.get(k), str)})
    if auto_catalog_hit:
        board["style_key"] = raw_key
    need = ["summary", "subject", "scene", "camera"] + (["style"] if style == "auto" else [])
    if any(not board[k] for k in need):
        raise BoardError("分镜缺了几项")
    if style == "limited":
        if raw_key not in pool:
            raise BoardError("没从圈定的画风里挑")
        board["style_key"] = raw_key
    return board


async def _run_board_tool(
    st: Any, name: str, args: dict[str, Any], *, song_id: str, title: str, artist: str, album: str, lyrics_checked: bool = False,
) -> dict[str, Any]:
    lore_tr = getattr(st, "lore_transport", None)
    try:
        if name == "get_lyrics":
            async with st.pool.acquire() as conn:
                if await _lyrics_hidden(conn, song_id):
                    return {"lyrics": "", "source": "hidden"}
                row = await conn.fetchrow("SELECT lines FROM music_lyrics_cache WHERE song_id = $1", song_id)
            cached_text = _format_lyrics_lines(row["lines"] if row else [])
            if cached_text or lyrics_checked:
                return {"lyrics": cached_text, "source": "cache" if cached_text else "none"}
            live = await _fetch_live_lyrics(st, song_id)
            return {"lyrics": live, "source": "fetched" if live else "none"}

        if name == "search_music_lore":
            kind = str(args.get("kind") or "song").strip().lower()
            if kind not in ("song", "work", "character", "artist"):
                kind = "song"
            query = str(args.get("query") or "").strip()
            res = await music_lore.search_media_and_refs(
                query, kind=kind, title=title, artist=artist, album=album, db=st.pool, transport=lore_tr,
            )
            return res

        if name == "search_web":
            query = str(args.get("query") or "").strip()
            return await music_lore.search_public_web(query, db=st.pool, transport=lore_tr)

        if name == "get_mv_context":
            async with st.pool.acquire() as conn:
                mv_row = await conn.fetchrow(
                    "SELECT video_id, candidates FROM music_mv WHERE song_id = $1 ORDER BY checked_at DESC LIMIT 1", song_id,
                )
            vid = str(mv_row["video_id"]) if mv_row and mv_row["video_id"] else ""
            mv_title = ""
            if mv_row and mv_row["candidates"]:
                cands = mv_row["candidates"]
                if isinstance(cands, str):
                    try:
                        cands = json.loads(cands)
                    except ValueError:
                        cands = []
                mv_title = next((str(c.get("title") or "") for c in (cands or []) if isinstance(c, dict) and c.get("id") == vid), "")
            if not vid:
                # 若入库服务可用，尝试现场搜一下 MV
                async with st.pool.acquire() as conn:
                    conf = await music.load(conn, st.sealer, st.settings)
                online = music_bring_online(st, conf) if conf.ready else None
                if online is not None:
                    try:
                        async with st.pool.acquire() as conn:
                            found = await asyncio.wait_for(
                                music_mv.find(conn, online, "owner", {"id": song_id, "title": title, "artist": artist, "album": album}),
                                timeout=12.0,
                            )
                        v = found.get("video") or {}
                        vid = str(v.get("id") or "")
                        mv_title = str(v.get("title") or "")
                    except Exception:  # noqa: BLE001
                        vid = ""
                    finally:
                        await online.aclose()
            if not vid:
                return {"found": False}
            sub_excerpt = ""
            async with st.pool.acquire() as conn:
                sub_row = await conn.fetchrow("SELECT lines FROM music_mv_subs WHERE video_id = $1", vid)
            if sub_row and sub_row["lines"]:
                sub_excerpt = _format_lyrics_lines(sub_row["lines"])[:1200]
            return {
                "found": True,
                "video_id": vid,
                "title": mv_title,
                "subtitles": sub_excerpt,
            }

        if name == "read_public_page":
            url = str(args.get("url") or "").strip()
            return await music_lore.read_public_page(url, db=st.pool, transport=lore_tr)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"工具执行失败：{type(exc).__name__}"}
    return {"ok": False, "error": f"未知工具：{name}"}


_REF_SUBJECTS = ("song", "character", "nijika_cast")


def _subject_direction(
    subject: str, artist: str, album: str, cast: SongCast | None,
    member_names: list[str] | None, cast_count: str,
    *, cast_selection: mcc.CastSelection | None = None, mix_seed: str = "", batch_slot: int | None = None,
) -> tuple[str, bool]:
    if subject == "open":
        return "按歌曲决定是否有人。没有指定演员，近处留给这首歌的物象、场所与光色变化，人物只作远景或局部点缀。不创作新角色当主角。", False
    official_urls = _urls_for_cast(cast, skip_self_known=True) if cast else []
    allow_refs = subject in _REF_SUBJECTS
    # 认得出内置角色/虚拟歌手人设卡时直接提供外貌锚点，省去联网反复搜人设消耗 Token；大团（>5人）限制每张挑 1～3 人登场
    persona_ready = False
    if subject == "mix":
        persona_ready = True
        who = mcc.mix_who_text(cast_selection or {}, count=cast_count, seed_text=mix_seed, batch_slot=batch_slot)
    elif cast is not None and subject in ("song", "character"):
        persona_ready = bool(cast.persona_text)
        ref_hint = f"（程序已备好 {len(official_urls)} 张官方立绘快捷参考，缺图角色才需在 refs 补充）" if official_urls else "（外貌人设已内置核实，无需联网搜人设；refs 留空即可）"
        crowd_rule = (
            "注意：该团体人数较多，严禁把全员挤进一张图！请只挑最贴合这首歌的 1～3 位成员登场，写出这 1～3 人的日文全名，其余成员不要提。"
            if cast.is_large_group else
            "写清本次登场成员的日文原名（4～5 人团可按歌选全员或 1～2 人）。"
        )
        p_card = f"\n内置核实外貌人设（直接采用，勿调搜索工具重复查外貌）：{cast.persona_text}" if cast.persona_text else ""
        o_rule = mcc.cast_outfit_rules(cast.roles_ja)
        who = f"这首歌是角色/虚拟歌手唱的：{cast.line}{ref_hint}。{crowd_rule}{p_card}" + (f"\n{o_rule}" if o_rule else "")
    elif cast is not None and subject == "nijika_cast":
        persona_ready = bool(cast.persona_text)
        ref_hint = f"（同框角色已有 {len(official_urls)} 张快捷官方立绘）" if official_urls else "（同框角色外貌已内置核实，refs 留空即可）"
        crowd_rule = "（若对方是多人大团，只挑 1～2 位代表成员与虹夏同框，不要全团挤在一起）" if cast.is_large_group else ""
        p_card = f"\n同框角色外貌人设（无需联网再查）：{cast.persona_text}" if cast.persona_text else ""
        who = f"伊地知虹夏（外观已由程序写在开头）与 {cast.line} 同框互动{ref_hint}{crowd_rule}。{p_card}"
        if rules := mcc.cast_outfit_rules(cast.roles_ja):
            who += "\n" + rules
    elif subject in mcc.CAST_CATALOG:
        persona_ready = True
        who = mcc.band_who_text(mcc.CAST_CATALOG[subject], names=member_names, count=cast_count)
    elif subject == "nijika":
        who = f"同一画面只画 {mcc.NIJIKA.ja} 一人；外貌由程序补齐，refs 写 []。"
    elif subject in ("song", "character") and mcc.is_known_real_artist(artist, album):
        persona_ready = True
        who = f"{WHO_TEXT.get(subject, WHO_TEXT['song'])}（注：「{artist}」是已知三次元音乐人而非二次元角色，无需调工具核查歌手身份。）"
    else:
        who = WHO_TEXT.get(subject, WHO_TEXT["song"])
    return who, persona_ready


def _song_prompt_parts(
    title: str, artist: str, album: str, material: dict[str, Any], *, allow_refs: bool,
) -> list[str]:
    info = {"歌名": title, "歌手": artist, "专辑": album}
    parts = ["这首歌：" + json.dumps({k: v for k, v in info.items() if v}, ensure_ascii=False)]
    for key, label in (
        ("lyrics", "歌词"), ("audio", "音频听感（实测声学特征）"),
        ("lore", "歌曲背景"), ("mv", "MV 信息"), ("research", "构思阶段核实的歌曲资料"),
    ):
        if material.get(key):
            parts.append(f"{label}：\n" + material[key])
    if allow_refs and material.get("cached_refs"):
        parts.append("本地已核实的角色立绘，可直接复用：\n" + material["cached_refs"])
    return parts


def _drawing_direction(user_note: str, moment_text: str, taste_prompt: str = "", preset_prompt: str = "") -> list[str]:
    parts = []
    if moment_text:
        w_note = refs.moment_wardrobe_note(moment_text)
        extra = f"\n自动换装建议：{w_note}。" if w_note else ""
        parts.append("此刻（用户开了「跟着此刻走」）：" + moment_text
                     + "\n按此刻的季节、时段天色与天气定场景与衣物，再与这首歌结合。" + extra)
    parts.extend(p for p in (taste_prompt, preset_prompt) if p)
    if user_note:
        parts.append("用户的画面想法和镜头倾向（优先采纳）：\n" + user_note)
    return parts


async def batch_ideas(
    st: Any, cfg: Any, *, song_id: str, title: str, artist: str, album: str,
    slots: list[dict[str, Any]], material: dict[str, Any], recent: list[str],
    own_ideas: list[str], user_note: str, moment_text: str, auto: bool,
    size: str = SIZE,
) -> dict[str, Any]:
    allow_refs = any(slot["allow_refs"] for slot in slots)
    parts = [
        *_song_prompt_parts(title, artist, album, material, allow_refs=allow_refs),
        _canvas_direction(size),
        *ideas.history_parts(title, own_ideas, recent),
        *_drawing_direction(user_note, moment_text, material.get("taste_prompt", ""), material.get("preset_prompt", "")),
    ]
    batch_sys = _form_system(material, batch=True)
    return await _ask_board_json(
        st, cfg, batch_sys,
        ideas.batch_prompt(slots, parts, material),
        song_id=song_id, title=title, artist=artist, album=album, transport=getattr(st, "llm_transport", None),
        interactive=not auto, enable_tools=True, label="整批画面构思",
        parse=lambda raw: ideas.parse_batch(_extract_board_dict(raw), slots, memory=material.get("selection")), material=material,
    )


async def storyboard(
    st: Any,
    cfg: Any,
    *,
    song_id: str,
    title: str,
    artist: str,
    album: str,
    subject: str,
    style: str,
    cast: SongCast | None = None,
    member_names: list[str] | None = None,
    cast_count: str = "auto",
    cast_selection: mcc.CastSelection | None = None,
    mix_seed: str = "",
    has_cover: bool = False,
    material: dict[str, Any],
    recent: list[str],
    user_note: str = "",
    transport: Any = None,
    style_key: str = "",
    pool: tuple[str, ...] = DEFAULT_POOL,
    moment_text: str = "",
    interactive: bool = True,
    idea: str = "",
    appearance: str = "",
    own_ideas: list[str] | None = None,
    preferred_styles: tuple[str, ...] | list[str] = (),
    auto_choices: tuple[str, ...] = (),
    size: str = SIZE,
) -> dict[str, Any]:
    """单张分镜可查资料，已分配设想的分镜直接用批量构思给出的资料。"""
    del has_cover   # 2026-11-17 用户决定停用专辑封面原图参考
    allow_refs = subject in _REF_SUBJECTS and material.get("ref_mode") != "none"
    who, persona_ready = _subject_direction(
        subject, artist, album, cast, member_names, cast_count,
        cast_selection=cast_selection, mix_seed=mix_seed or f"{song_id}:{title}",
    )
    look = ideas.medium(material, style, style_key=style_key, pool=pool, preferred_styles=preferred_styles, auto_choices=auto_choices)
    material = dict(material, choose_style=style in ("limited", "auto"), allow_refs=allow_refs, scenery=subject == "scenery")
    scene = material.get("committed_scene", "")
    parts = [] if scene else _song_prompt_parts(title, artist, album, material, allow_refs=allow_refs and not idea)
    parts.extend((_canvas_direction(size), "主体自由度：" + who, "画风要求：" + look))
    if idea:
        parts.append("已定色稿：\n" + scene if scene else "本张分到的画面设想（请照这条写成完整分镜）：\n" + idea)
        if appearance:
            parts.append("已核实的出场角色外貌，请在 subject 沿用这些特征：\n" + appearance)
        if not scene:
            parts.append("refs 写 []，程序会附上已核实的参考图。")
    elif not material.get("lore") and not persona_ready:
        parts.append("若不熟这首歌或不确定是否为角色曲，请调 search_music_lore 查证。")
    parts += _drawing_direction(user_note, moment_text, material.get("taste_prompt", ""), material.get("preset_prompt", ""))
    if not idea:
        parts.extend(ideas.history_parts(title, own_ideas or [], recent))

    names = selection.cast_names(subject, member_names, cast, cast_selection)
    board = await _ask_board_json(
        st, cfg, _form_system(material, expanding=bool(idea), cast_names=names), parts,
        song_id=song_id, title=title, artist=artist, album=album,
        transport=transport, interactive=interactive, enable_tools=not idea,
        label="分镜", parse=lambda raw: parse_board(
            raw, style=style, allow_refs=allow_refs and not idea, pool=pool,
            cast_names=names, scene=scene, summary=idea,
            memory=material.get("selection") if not idea and material.get("art_form", "classic") != "classic" else None,
        ), material=material,
    )
    if style == "rotate":
        board["style_key"] = style_key if style_key in ALL_STYLE_CATALOG else pool[0]
    elif style == "preset":
        board["style_key"] = style_key if style_key in ALL_STYLE_CATALOG else "film"
    elif style == "auto" and auto_choices:
        picked = str(board.get("style_key") or "").strip().lower()
        if picked in auto_choices:
            board["style_key"] = picked
            board["style"] = ALL_STYLE_CATALOG[picked][1]
        elif picked or not board.get("style"):
            fallback = auto_choices[0]
            board["style_key"] = fallback
            board["style"] = ALL_STYLE_CATALOG[fallback][1]
    return board


async def _ask_board_json(
    st: Any, cfg: Any, system: str, parts: list[str], *,
    song_id: str, title: str, artist: str, album: str,
    transport: Any, interactive: bool, enable_tools: bool, label: str, parse: Any,
    material: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not getattr(cfg, "ready", False):
        raise BoardError("文字模型还没开")
    model = cfg.song_art_model()
    llm = LLM(cfg, transport=transport, timeout=120, purpose=BOARD_PURPOSE, interactive=interactive, reasoning_effort="low")
    messages: list[dict[str, Any]] = [{"role": "user", "content": "\n\n".join(parts)}]
    reply = None
    try:
        if enable_tools:
            parse = forms.check_rotation(parse, material)
            for _ in range(MAX_TOOL_ROUNDS):
                reply = await llm.chat(model, system, messages, _BOARD_TOOLS, max_tokens=BOARD_MAX_TOKENS)
                if not reply.tool_calls:
                    break
                messages.append(reply.raw_assistant)
                results = await asyncio.gather(*(
                    _run_board_tool(
                        st, tc.name, tc.args if isinstance(tc.args, dict) else {},
                        song_id=song_id, title=title, artist=artist, album=album,
                        lyrics_checked=bool(material and material.get("lyrics_checked")),
                    )
                    for tc in reply.tool_calls
                ))
                for tc, res in zip(reply.tool_calls, results):
                    if material is not None and tc.name == "get_lyrics" and res.get("lyrics"):
                        material["lyrics"] = str(res["lyrics"])
                    if material is not None and tc.name == "get_mv_context" and res.get("found"):
                        material["mv"] = _clip(f"{res.get('title') or ''}（YouTube {res.get('video_id') or ''}）", 300)
                        if res.get("subtitles"):
                            material["mv"] += "\n" + str(res["subtitles"])
                    content = json.dumps(res, ensure_ascii=False)[:12000]
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": content})
            if reply is not None and reply.tool_calls:
                messages.append({"role": "user", "content": f"不要再调用工具，请直接根据已有材料输出最终{label} JSON。"})
                reply = await llm.chat(model, system, messages, [], max_tokens=BOARD_MAX_TOKENS)
        else:
            reply = await llm.chat(model, system, messages, [], max_tokens=BOARD_MAX_TOKENS)
        raw_text = reply.text if reply else ""
        try:
            return await selection.parse_pending(st, material if enable_tools else None, _SB_TICKETS, parse, raw_text)
        except BoardError as exc:
            if raw_text.strip():
                messages.append(reply.raw_assistant)
            messages.append({
                "role": "user",
                "content": f"上一条{label}有问题（{exc}）。请按要求补齐，只输出一个合法 JSON 对象。"
                           "字符串内部请用「」而不要用未转义的英文双引号。",
            })
            fixed = await llm.chat(model, system, messages, [], max_tokens=BOARD_MAX_TOKENS)
            return await selection.parse_pending(st, material if enable_tools else None, _SB_TICKETS, parse, fixed.text if fixed else "")
    except LLMError as exc:
        raise BoardError(f"文字模型没接上（{_clip(str(exc), 120)}）") from exc
    finally:
        await llm.aclose()


def _join_sentences(parts: list[str]) -> str:
    out: list[str] = []
    for raw in parts:
        s = str(raw or "").strip()
        if not s:
            continue
        if s[-1] not in "。！？.!?":
            s += "。"
        if out and out[-1][-1] in ".!?":
            out.append(" " + s)
        else:
            out.append(s)
    return "".join(out)


_FULL_FIGURE_CUE_RE = re.compile(r"全身|半身|膝上|中景|中全景|远景|少女|少年|女孩|男孩|人物|角色|身影|侧脸|正脸|回望|站|坐|走|奔跑|靠|抱|蹲|蹲姿|身穿|校服|裙|大衣")
_DETAIL_ONLY_CUE_RE = re.compile(r"极近景|特写|只见|只有.{0,6}(手|掌|指|脚|鞋|物|影)|两只手|掌心|指尖|无人物|没有人|空无一人|静物")


def _needs_proportion_hint(subject: str, board: dict[str, Any], *, has_cast_or_ref: bool) -> bool:
    if subject in ("nijika", "nijika_cast", "scenery", "open"):
        return False
    if has_cast_or_ref or subject != "song":
        return True
    txt = f"{board.get('subject') or ''} {board.get('camera') or ''}"
    if _DETAIL_ONLY_CUE_RE.search(txt) and not _FULL_FIGURE_CUE_RE.search(txt):
        return False
    return True


def build_segments(
    *,
    title: str = "",
    artist: str = "",
    album: str = "",
    subject: str,
    style: str,
    board: dict[str, Any],
    ref_notes: list[str] | None = None,
    attach_official: bool = False,
    official_count: int | None = None,
    film_seed: str = "",
    member_names: list[str] | None = None,
    cast_count: str = "auto",
    shot_members: tuple[mcc.Role, ...] | None = None,
    cast_selection: mcc.CastSelection | None = None,
    mix_members: tuple[tuple[mcc.Work, mcc.Role], ...] | None = None,
    official_names: list[str] | tuple[str, ...] | None = None,
    locked_deck: bool = False,
    size: str = SIZE,
    proportion_key: str = "",
) -> dict[str, str]:
    """把分镜 JSON 组装成画桌 5 段提示词。程序只补角色锚点、参考图用法和画面铺满；构图与色调全听分镜的。"""
    del title   # 歌名只用于画桌作品标题，不再写进生图正向提示词
    cast = library_cast(artist, album) if subject in _REF_SUBJECTS and not locked_deck else None
    picked_mix: tuple[tuple[mcc.Work, mcc.Role], ...] = ()

    work = mcc.CAST_CATALOG.get("kessoku" if subject == "nijika" else subject)
    if subject == "mix":
        sel = cast_selection or {}
        picked_mix = mix_members if mix_members is not None else mcc.pick_mix_members(
            sel, str(board.get("subject") or ""), seed_text=film_seed or artist, count=cast_count,
        )
        anchors, partners = mcc.mix_groups(sel)
        allowed_mix = {role for _w, role in picked_mix}
        checked_works = [w for _, w, _ in (anchors + partners)]
        board = {
            key: value for key, value in board.items()
            if key not in ("subject", "scene", "camera", "style")
            or not any(mcc.mentioned_members(w, str(value)) - allowed_mix for w in checked_works)
        }
    elif work is not None:
        picked = (mcc.NIJIKA,) if subject == "nijika" else (
            shot_members if shot_members is not None else mcc.pick_band_members(
                subject, str(board.get("subject") or ""), seed_text=film_seed or artist,
                names=member_names, count=cast_count,
            )
        )
        # 文生图收到的是裁定后的演员表。若分镜仍写进其他人，舍弃含额外人物的那一段。
        allowed = set(picked)
        board = {
            key: value for key, value in board.items()
            if key not in ("subject", "scene", "camera", "style")
            or not (mcc.mentioned_members(work, str(value)) - allowed)
        }
    subj_parts: list[str] = []
    slender_zh = art_presets.proportion_anchor_zh(proportion_key, slender=True)
    if subject == "nijika":
        subj_parts.append(f"{NIJIKA_LOOK}{slender_zh}")
    elif subject == "nijika_cast":
        subj_parts.append(f"{NIJIKA_LOOK}{slender_zh}")
        if cast is not None:
            subj_parts.append(f"同框角色：{cast.segment_look(str(board.get('subject') or ''))}")
            if attach_official:
                subj_parts.append(_REF_CAST_ONLY_SENTENCE)
    elif subject == "mix":
        subj_parts.append(mcc.mix_look(picked_mix))
        if attach_official:
            subj_parts.append(mix_ref_sentence(official_names or [r.ja for w, r in picked_mix if mcc.OFFICIAL_ART.get((w.ja, r.ja))]))
    elif work is not None:
        subj_parts.append(mcc.band_look(work, picked))
        if attach_official:
            subj_parts.append(mix_ref_sentence(official_names or [r.ja for r in picked if mcc.OFFICIAL_ART.get((work.ja, r.ja))]))
    elif cast is not None and subject in ("song", "character"):
        subj_parts.append(cast.segment_look(str(board.get("subject") or "")))
        if attach_official:
            use_named = len(official_names or ()) >= 2 or any(n in mcc.OFFICIAL_ART_REF_HINTS for n in (official_names or ()))
            subj_parts.append(mix_ref_sentence(official_names) if use_named else _REF_SENTENCE)
    if ref_notes:
        if official_count is not None:
            start = (int(official_count) + 1) if attach_official else 1
        else:
            start = (len(_urls_for_cast(cast)) + 1) if (attach_official and cast is not None) else 1
        lines = "；".join(f"第 {start + i} 张：{note}" for i, note in enumerate(ref_notes))
        subj_parts.append(
            f"参考图说明（{lines}）。" + ("" if attach_official else REF_USE_ZH)
        )
    prop_roles = (
        [r.ja for _w, r in picked_mix] if subject == "mix"
        else [r.ja for r in picked] if (work is not None and subject != "nijika")
        else list(official_names or (cast.roles_ja if cast is not None else ()))
    )
    if _needs_proportion_hint(subject, board, has_cast_or_ref=bool(cast is not None or work is not None or attach_official or ref_notes)):
        subj_parts.append(art_presets.proportion_anchor_zh(proportion_key, role_names=prop_roles))
    elif subject == "nijika_cast":
        subj_parts.append(art_presets.nijika_cast_proportion_zh(prop_roles))
    subj_parts.append(board.get("subject", ""))

    draw_size = resolve_art_size(size)
    if draw_size == PORTRAIT_SIZE:
        canvas_lead = "9:19.5 手机全屏竖屏画幅（高约为宽 2.17 倍），完全铺满无边框；顶部留天光呼吸、底部留前景余地，主体落在中轴安全区"
    elif draw_size == PORTRAIT_POSTER_SIZE:
        canvas_lead = "2:3 竖幅手机海报插画，完全铺满无边框"
    elif draw_size == "1024x1024":
        canvas_lead = "1:1 方幅插画，完全铺满无边框"
    else:
        canvas_lead = "16:10 横幅插画，完全铺满无边框"
    direction = ART_FORMS.get(board.get("form"), "")
    lighting = "" if subject == "scenery" else ideas.FIGURE_LIGHT
    scene_text = _join_sentences([canvas_lead, direction, board.get("scene", ""), lighting])
    if direction and (legacy := ideas.visual_direction(board)):
        subj_parts.insert(0, _join_sentences([legacy, subj_parts.pop()]))
    picked_key = str(board.get("style_key") or ("film" if style != "auto" else "")).strip().lower()
    if style == "auto" and board.get("style") and not board.get("style_key"):
        style_text = str(board.get("style") or "")
    elif picked_key == "film":
        style_text, _ = resolve_film_stock(
            scene=str(board.get("scene") or ""), camera=str(board.get("camera") or ""),
            film_seed=film_seed, auto_vary=bool(film_seed),
        )
    elif style == "auto":
        style_text = str(board.get("style") or ALL_STYLE_CATALOG.get(picked_key, ("", ""))[1])
    else:
        style_text = ALL_STYLE_CATALOG.get(picked_key or "film", STYLE_CATALOG["film"])[1]

    avoid_parts = [BAN_ZH, BAN_SCENERY_ZH if subject == "scenery" else BAN_CHAR_ZH]
    if subject == "open":
        avoid_parts.append("无指定角色时凭空添加的前景人物、人物摆拍和主角肖像")

    return atelier.normalize_segments({
        "subject": _join_sentences(subj_parts),
        "scene": scene_text,
        "style": style_text,
        "light": _sanitize_camera_orientation(board.get("camera", ""), draw_size),
        "avoid": "、".join(p for p in avoid_parts if p),
    })


def prompt_segments(prompt: str) -> dict[str, str]:
    """兼容旧图回填：将旧纯文本提示词拆进画桌分段；认不出标记就整段放进主体。"""
    mark_re = re.compile(r"\b(SUBJECT|SCENE|LIGHT|STYLE|Mood|AVOID):\s*")
    text = " ".join(str(prompt or "").split())
    marks = list(mark_re.finditer(text))
    if not marks or not any(m.group(1) == "SUBJECT" for m in marks):
        return atelier.normalize_segments({"subject": text})
    bag: dict[str, list[str]] = {"subject": [], "scene": [], "style": [], "light": [], "avoid": []}
    head = text[: marks[0].start()].strip()
    if head:
        bag["scene"].append(head)
    for i, m in enumerate(marks):
        body = text[m.end(): marks[i + 1].start() if i + 1 < len(marks) else len(text)].strip()
        if not body:
            continue
        key = {"SUBJECT": "subject", "STYLE": "style", "AVOID": "avoid", "LIGHT": "light"}.get(m.group(1), "scene")
        bag[key].append(("Mood: " + body) if m.group(1) == "Mood" else body)
    return atelier.normalize_segments({k: " ".join(v) for k, v in bag.items()})


# ---------- 参考图、天气与画风轮换（参考图与东京天气实现在 music_art_refs.py） ----------

async def backfill_song_art_style_keys(conn: asyncpg.Connection, sealer: Sealer | None) -> int:
    """启动时幂等回填历史曲绘版本的真实成片 style_key（存入 atelier_versions.params）。
    解决存量 auto/rotate 曲绘在画册和速览窗只显示「按歌挑 / 轮换」而无法按真实画风展示与筛选的问题。
    """
    if sealer is None:
        return 0
    rows = await conn.fetch(
        """SELECT v.id AS version_id, v.segments, v.params,
                  m.variant
             FROM atelier_versions v
             JOIN atelier_works w ON w.id = v.work_id
             LEFT JOIN LATERAL (
                  SELECT variant
                    FROM music_song_art
                   WHERE atelier_work_id = w.id
                   ORDER BY (COALESCE(source, '') <> 'album') DESC, created_at DESC
                   LIMIT 1
             ) m ON true
            WHERE w.author = $1""",
        SONG_ART,
    )
    if not rows:
        return 0
    updates: list[tuple[int, str]] = []
    for r in rows:
        if extract_version_style_key(r["params"]):
            continue
        var = str(r["variant"] or "")
        _, _, rest = var.partition("-")
        mode, _, fixed = rest.partition(".")
        sk = (fixed or DEFAULT_FIXED) if mode == "preset" else ""
        if sk not in ALL_STYLE_CATALOG and r["segments"]:
            try:
                segs = json.loads(sealer.open(r["segments"]))
                sk = infer_style_key_from_text(str(segs.get("style") or ""))
            except Exception:  # noqa: BLE001
                sk = ""
        if sk in ALL_STYLE_CATALOG:
            try:
                base_prm = r["params"] if isinstance(r["params"], dict) else json.loads(r["params"] or "{}")
                if not isinstance(base_prm, dict):
                    base_prm = {}
            except Exception:  # noqa: BLE001
                base_prm = {}
            next_prm = dict(base_prm, style_key=sk)
            updates.append((int(r["version_id"]), json.dumps(next_prm)))
    if updates:
        await conn.executemany(
            "UPDATE atelier_versions SET params = $2::jsonb WHERE id = $1",
            updates,
        )
    return len(updates)


async def purge_orphan_song_art_works(conn: asyncpg.Connection) -> int:
    """回收历史取消或报错遗留在画桌里的「还没画」空壳曲绘作品（0 结果图、0 运行任务、非构思中）。"""
    in_flight_keys = {f"{sid}:{var}" for (sid, var), cnt in _STORYBOARDING_COUNT.items() if cnt > 0}
    rows = await conn.fetch(
        """SELECT w.id
             FROM atelier_works w
            WHERE w.author = $1
              AND NOT EXISTS (
                    SELECT 1 FROM atelier_images i
                      JOIN atelier_versions v ON v.id = i.version_id
                     WHERE v.work_id = w.id AND i.role = 'result'
              )
              AND NOT EXISTS (
                    SELECT 1 FROM atelier_jobs j
                      JOIN atelier_versions v ON v.id = j.version_id
                     WHERE v.work_id = w.id
                       AND (j.state IN ('queued', 'running', 'awaiting') OR j.request_started_at IS NOT NULL)
              )
              AND NOT EXISTS (
                    SELECT 1 FROM music_song_art a
                     WHERE a.atelier_work_id = w.id
                       AND (a.status = 'pending' OR (a.song_id || ':' || a.variant) = ANY($2::text[]))
              )
              AND NOT EXISTS (
                    SELECT 1 FROM music_art_stories st
                     WHERE st.atelier_work_id = w.id
              )""",
        SONG_ART, list(in_flight_keys),
    )
    if not rows:
        return 0
    wids = [int(r["id"]) for r in rows]
    async with conn.transaction():
        await conn.execute("UPDATE music_song_art SET atelier_work_id = NULL WHERE atelier_work_id = ANY($1::bigint[])", wids)
        await conn.execute("DELETE FROM atelier_works WHERE id = ANY($1::bigint[])", wids)
    return len(wids)


async def style_affinity(conn: Any, sealer: Sealer | None = None) -> dict[str, int]:
    """根据用户真实的五档打分（3=普通即不喜欢记负分）、红心收藏、主封面钦定与归档隐藏记录计算各画风净偏好分。"""
    if not hasattr(conn, "fetch"):
        return {}
    try:
        rows = await conn.fetch(
            """SELECT i.id AS image_id, i.starred_at, i.archived_at, i.rating,
                      v.params, v.segments,
                      m.variant, m.board, sp.cover_image_id
                 FROM atelier_images i
                 JOIN atelier_versions v ON v.id = i.version_id
                 JOIN atelier_works w ON w.id = v.work_id
                 LEFT JOIN LATERAL (
                      SELECT song_id, variant, board
                        FROM music_song_art
                       WHERE atelier_work_id = w.id OR atelier_image_id = i.id
                       ORDER BY (atelier_image_id = i.id) DESC, created_at DESC
                       LIMIT 1
                 ) m ON true
                 LEFT JOIN music_song_art_song_prefs sp ON sp.song_id = m.song_id
                WHERE w.author = $1 AND w.archived_at IS NULL AND i.role = 'result'
                  AND (i.starred_at IS NOT NULL OR i.archived_at IS NOT NULL OR COALESCE(i.rating, 0) > 0 OR sp.cover_image_id = i.id)
                LIMIT 1000""",
            SONG_ART,
        )
    except Exception:  # noqa: BLE001
        return {}
    scores: dict[str, int] = {}
    # 2026-11-29 用户明确语义：1=很差、2=不好、3=普通（也是不喜欢），4=好、5=很好（喜欢）
    rating_weights = {1: -5, 2: -3, 3: -2, 4: 2, 5: 4}
    for r in rows or []:
        if not isinstance(r, (dict, asyncpg.Record)) or "variant" not in r:
            return {}
        sk = extract_version_style_key(r["params"]) if "params" in r and r["params"] else ""
        if (not sk or sk not in ALL_STYLE_CATALOG) and "segments" in r and r["segments"] and sealer is not None:
            try:
                segs = json.loads(sealer.open(r["segments"]))
                sk = infer_style_key_from_text(str(segs.get("style") or ""))
            except Exception:  # noqa: BLE001
                sk = ""
        if not sk or sk not in ALL_STYLE_CATALOG:
            sk = style_key_from_variant_or_board(str(r["variant"] or ""), str(r["board"] or ""), sealer)
        if not sk or sk not in ALL_STYLE_CATALOG:
            continue
        rt = int(r["rating"] or 0) if "rating" in r else 0
        delta = -1 if r["archived_at"] is not None else (
            (2 if r["starred_at"] is not None else 0)
            + (3 if r["cover_image_id"] and int(r["cover_image_id"]) == int(r["image_id"]) else 0)
            + rating_weights.get(rt, 0)
        )
        if delta:
            scores[sk] = scores.get(sk, 0) + delta
    return scores


async def pick_rotation(conn: asyncpg.Connection, sealer: Sealer, pool: tuple[str, ...]) -> str:
    """「随心轮换」：结合最近 30 张的新近度与用户的红心/隐藏净偏好，既保证常换常新，又让高赞画风更常返场、被隐藏的少刷脸。"""
    rows = await conn.fetch("SELECT board FROM music_song_art WHERE board <> '' ORDER BY created_at DESC LIMIT 30")
    seen: list[str] = []
    for r in rows:
        try:
            k = json.loads(sealer.open(r["board"])).get("style_key") or ""
        except Exception:  # noqa: BLE001
            continue
        if k:
            seen.append(k)
    scores = await style_affinity(conn, sealer)

    def _rank_key(k: str) -> tuple[float, int]:
        dist = float(len(seen) if k not in seen else seen.index(k))
        aff = scores.get(k, 0)
        # 刚在最近 3 张内画过的保持强冷却防连撞；其余按红心加权缩短冷却、按多次隐藏拉长冷却
        if dist >= 3 and aff != 0:
            bonus = min(8.0, aff * 2.0) if aff > 0 else max(-10.0, aff * 3.0)
            dist += bonus
        return (dist, -pool.index(k))

    return max(pool, key=_rank_key)


async def pick_subject_rotation(conn: asyncpg.Connection, pool: tuple[str, ...], *, count: int = 1) -> list[str]:
    """按最近 40 张曲绘的实际变体做「最少近期出场」轮换；连抽多张时一次挑出多支不同乐队/企划并行画。"""
    rows = await conn.fetch("SELECT variant FROM music_song_art ORDER BY created_at DESC LIMIT 40")
    seen: list[str] = [str(r["variant"] or "").partition("-")[0] for r in rows if r["variant"]]
    ranked = sorted(
        pool,
        key=lambda k: -(len(seen) if k not in seen else seen.index(k)),
    )
    want = max(1, int(count or 1))
    return [ranked[i % len(ranked)] for i in range(want)]


# ---------- 设置读写与状态 ----------

async def read_prefs(
    conn: asyncpg.Connection,
    sealer: Sealer | None = None,
    *,
    include_affinity: bool = True,
    orientation: str = "",
) -> dict[str, Any]:
    rows = await conn.fetch(
        "SELECT key, value FROM settings WHERE key = ANY($1::text[])",
        [ALBUM_KEY, SUBJECT_KEY, CAST_KEY, COUNT_KEY, FAVORITES_KEY, STYLE_KEY, POOL_KEY, MOMENT_KEY, AUTO_FAV_KEY, AUTO_ALL_KEY, EVERYWHERE_KEY, KEEP_KEY, PINNED_KEY, FIXED_KEY, ART_FORM_KEY, forms.KEY, AUTO_AFTER_KEY, DRAW_COUNT_KEY, OUTFIT_KEY, STORY_MODE_KEY, STORY_SCENES_KEY],
    )
    bag = {r["key"]: r["value"] for r in rows}
    raw_after = str(bag.get(AUTO_AFTER_KEY) or "")
    auto_after = int(raw_after) if raw_after.isdigit() and int(raw_after) <= AUTO_AFTER_MAX else DEFAULT_AUTO_AFTER
    subject = bag.get(SUBJECT_KEY, DEFAULT_SUBJECT)
    cast = mcc.normalize_cast(bag.get(CAST_KEY)) if subject in ("cast", "mix") else {}
    if subject not in SUBJECT_MODES and not cast:
        subject = DEFAULT_SUBJECT
    style = bag.get(STYLE_KEY) if bag.get(STYLE_KEY) in STYLES else DEFAULT_STYLE
    pool = clean_pool(bag.get(POOL_KEY))
    default_outfit = bag.get(OUTFIT_KEY) if bag.get(OUTFIT_KEY) in DEFAULT_OUTFITS else DEFAULT_OUTFIT
    story_mode = bag.get(STORY_MODE_KEY) if bag.get(STORY_MODE_KEY) in STORY_DEFAULT_MODES else "auto"
    raw_story_scenes = str(bag.get(STORY_SCENES_KEY) or "")
    story_scenes = int(raw_story_scenes) if raw_story_scenes.isdigit() and 2 <= int(raw_story_scenes) <= 8 else STORY_DEFAULT_SCENES
    scores = await style_affinity(conn, sealer) if include_affinity else {}
    pin = _read_pin(bag.get(PINNED_KEY)) if bag.get(KEEP_KEY, "0") == "1" else None
    if pin is not None:
        pin = await _annotate_or_filter_pin(conn, pin, orientation=orientation)
    out: dict[str, Any] = {
        "ok": True, "album_reuse": bag.get(ALBUM_KEY) == "1", "subject": subject, "style": style,
        "cast": cast,
        "count": bag.get(COUNT_KEY) if bag.get(COUNT_KEY) in mcc.CAST_COUNTS else "auto",
        "favorites": mcc.normalize_favorites(bag.get(FAVORITES_KEY)),
        "style_pool": list(pool),
        "style_fixed": bag.get(FIXED_KEY) if bag.get(FIXED_KEY) in ALL_STYLE_CATALOG else DEFAULT_FIXED,
        "default_outfit": default_outfit,
        "story_mode": story_mode,
        "story_scenes": story_scenes,
        # 2026-11-17 用户决定：「跟着此刻走」默认关掉，手动打开才严格按此刻季节和钟点画；收藏自动画默认开
        "moment": bag.get(MOMENT_KEY, "0") == "1",
        "auto_favorites": bag.get(AUTO_FAV_KEY, "1") != "0",
        "auto_all": bag.get(AUTO_ALL_KEY, "0") == "1",
        "form_rotation": forms.read(bag.get(forms.KEY)),
        "art_form": bag.get(ART_FORM_KEY) if bag.get(ART_FORM_KEY) in ART_FORMS else "classic",
        "auto_after": auto_after,
        "draw_count": min(max(int(bag[DRAW_COUNT_KEY]), 1), BATCH_MAX_TOTAL) if str(bag.get(DRAW_COUNT_KEY) or "").isdigit() else 1,
        "everywhere": bag.get(EVERYWHERE_KEY, "1") != "0",
        "keep": bag.get(KEEP_KEY, "0") == "1",
        "pinned": pin,
        "styles": [[k, STYLE_NAMES[k]] for k in STYLES],
        "style_catalog": [[k, v[0]] for k, v in STYLE_CATALOG.items()],
    }
    if include_affinity:
        out["favorite_styles"] = favorite_styles_from_scores(scores)
    return out


def _read_pin(raw: Any) -> dict[str, str] | None:
    try:
        d = json.loads(raw) if raw else None
    except ValueError:
        return None
    if not isinstance(d, dict) or not _PIN_URL_RE.match(str(d.get("url") or "")):
        return None
    return {"song_id": str(d.get("song_id") or ""), "variant": str(d.get("variant") or ""), "url": str(d["url"])}


async def write_pin(conn: asyncpg.Connection, *, song_id: str, variant: str, url: str, actor: str) -> dict[str, str] | None:
    """记下（或清掉）留作桌面的那张曲绘。url 为空就是清掉；只认曲绘和画桌自己的图片地址。"""
    pin = _read_pin(json.dumps({"song_id": song_id, "variant": variant, "url": url})) if url else None
    if url and pin is None:
        raise ValueError("图片地址不对")
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
           ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
        PINNED_KEY, json.dumps(pin, ensure_ascii=False) if pin else "", actor[:200],
    )
    return pin


async def write_prefs(
    conn: asyncpg.Connection,
    *,
    album_reuse: bool | None = None,
    subject: str | None = None,
    cast: mcc.CastSelection | list[str] | None = None,
    count: str | None = None,
    favorites: list[str] | None = None,
    style: str | None = None,
    style_pool: list[str] | None = None,
    moment: bool | None = None,
    auto_favorites: bool | None = None,
    auto_all: bool | None = None,
    everywhere: bool | None = None,
    keep: bool | None = None,
    style_fixed: str | None = None,
    art_form: str | None = None, form_rotation: Any = None,
    auto_after: int | None = None,
    draw_count: int | None = None,
    default_outfit: str | None = None,
    story_mode: str | None = None,
    story_scenes: int | None = None,
    actor: str,
    sealer: Sealer | None = None,
) -> dict[str, Any]:
    """几项设置写在同一个事务里，没传的保持原样。"""
    switches = ((KEEP_KEY, keep), (EVERYWHERE_KEY, everywhere), (AUTO_ALL_KEY, auto_all), (MOMENT_KEY, moment),
                (AUTO_FAV_KEY, auto_favorites), (ALBUM_KEY, album_reuse))
    pairs = [(key, "1" if on else "0") for key, on in switches if on is not None]
    pairs += [(key, str(int(n))) for key, n in ((AUTO_AFTER_KEY, auto_after), (DRAW_COUNT_KEY, draw_count), (STORY_SCENES_KEY, story_scenes)) if n is not None]
    if form_rotation is not None:
        pairs.append((forms.KEY, json.dumps(forms.normalize(form_rotation))))
    if art_form is not None:
        if not isinstance(art_form, str) or art_form not in ART_FORMS:
            raise ValueError("不认识的曲绘模式")
        pairs.append((ART_FORM_KEY, art_form))
    if default_outfit is not None:
        if default_outfit not in DEFAULT_OUTFITS:
            raise ValueError("不认识的默认服装选项")
        pairs.append((OUTFIT_KEY, default_outfit))
    if story_mode is not None:
        if story_mode not in STORY_DEFAULT_MODES:
            raise ValueError("不认识的默认故事形态")
        pairs.append((STORY_MODE_KEY, story_mode))
    if keep is False:
        pairs.append((PINNED_KEY, ""))   # 关掉就不再留着哪张
    if style_fixed is not None:
        pairs.append((FIXED_KEY, style_fixed))
    if style_pool is not None:
        pairs.append((POOL_KEY, ",".join(clean_pool(style_pool))))
    if subject is not None and not isinstance(subject, str):
        raise ValueError("不认识的画面主体")
    if subject is not None and subject not in (*SUBJECT_MODES, "cast"):
        if not mcc.resolve_cast_name(subject):
            raise ValueError("不认识的画面主体")
        subject, cast = "cast", [subject]
    if subject is not None or cast is not None:
        if subject == "mix":
            pairs.append((SUBJECT_KEY, "mix"))
            if cast is not None:
                pairs.append((CAST_KEY, json.dumps(mcc.normalize_cast(cast, strict=True), ensure_ascii=False)))
        else:
            selected = mcc.normalize_cast(cast, strict=True)
            if subject in SUBJECT_MODES:
                selected = {}
            else:
                subject = "cast" if selected else DEFAULT_SUBJECT
            pairs.extend(((SUBJECT_KEY, subject), (CAST_KEY, json.dumps(selected, ensure_ascii=False))))
    if count is not None:
        if count not in mcc.CAST_COUNTS:
            raise ValueError("人数只能选看团大小、全员、按歌挑或一两人")
        pairs.append((COUNT_KEY, count))
    if favorites is not None:
        pairs.append((FAVORITES_KEY, json.dumps(mcc.normalize_favorites(favorites, strict=True), ensure_ascii=False)))
    if style is not None:
        pairs.append((STYLE_KEY, style))
    async with conn.transaction():
        for key, value in pairs:
            await conn.execute(
                """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
                   ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
                key, value, actor[:200],
            )
        return await read_prefs(conn, sealer, include_affinity=False)


async def _locked(conn: asyncpg.Connection) -> bool:
    locked = await conn.fetchval("SELECT is_locked FROM stage_cartridges WHERE is_active = true LIMIT 1")
    return bool(locked)


def _art_body(
    *,
    song_id: str,
    variant: str,
    reason: str,
    generated: bool,
    prefs: dict[str, Any],
    atelier_work_id: int | None = None,
    atelier_image_id: int | None = None,
    starred: bool | None = None,
    stamp: str = "",
    orientation: str = "",
) -> dict[str, Any]:
    canonical_url = atelier.image_url(int(atelier_image_id)) if atelier_image_id else image_url(song_id, variant, stamp=stamp)
    out: dict[str, Any] = {
        "ok": True,
        "mode": "art",
        "reason": reason,
        "url": canonical_url,
        "generated": generated,
        "song_id": song_id,
        "variant": variant,
        "subject": prefs["subject"],
        "style": prefs["style"],
        "album_reuse": bool(prefs["album_reuse"]),
    }
    if orientation:
        out["orientation"] = orientation
    if atelier_work_id:
        out["atelier_work_id"] = int(atelier_work_id)
    if atelier_image_id:
        out["image_id"] = int(atelier_image_id)
    if starred is not None:
        out["starred"] = bool(starred)
    return out


async def _resolve_image_star(
    conn: asyncpg.Connection,
    *,
    image_id: int | None,
    origin_song_id: str = "",
    variant: str = "",
) -> tuple[int | None, int | None, bool]:
    """解析曲绘对应的画桌图编号、作品编号与收藏状态（同专辑复用时回溯原曲）。"""
    iid = int(image_id) if image_id else None
    wid: int | None = None
    if iid is None and origin_song_id and variant:
        orig = await conn.fetchrow(
            "SELECT atelier_image_id, atelier_work_id FROM music_song_art WHERE song_id = $1 AND variant = $2",
            origin_song_id, variant,
        )
        if orig:
            iid = int(orig["atelier_image_id"]) if orig["atelier_image_id"] else None
            wid = int(orig["atelier_work_id"]) if orig["atelier_work_id"] else None
    if iid is None:
        return None, wid, False
    row = await conn.fetchrow(
        """SELECT i.starred_at, v.work_id
             FROM atelier_images i
             LEFT JOIN atelier_versions v ON v.id = i.version_id
            WHERE i.id = $1""",
        iid,
    )
    if row is None:
        return iid, wid, False
    return iid, int(row["work_id"]) if row["work_id"] else wid, row["starred_at"] is not None


# ---------- 占位、异步队列与画桌联动 ----------

async def _pending_variants(conn: asyncpg.Connection, song_id: str, variants: list[str]) -> list[str]:
    rows = await conn.fetch(
        """SELECT variant FROM music_song_art
            WHERE song_id = $1 AND variant = ANY($2::text[]) AND status = 'pending'
              AND created_at >= now() - interval '15 minutes'
            ORDER BY created_at DESC""",
        song_id, variants,
    )
    return [row["variant"] for row in rows]


async def _claim(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    song_id: str,
    variant: str,
    title: str,
    artist: str,
    album: str,
    album_id: str,
    album_reuse: bool,
    redraw: bool,
    moment_bucket: str = "",
    member_names: list[str] | None = None,
    cast_count: str = "auto",
    cast_selection: mcc.CastSelection | None = None,
    batch_planning: bool = False,
    auto: bool = False,
    size: str = SIZE,
    user_note: str = "",
    draw_count: int = 1,
    batch_mode: str = "diff",
    idea: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """在调用方持有占位事务锁时占位或复用缓存。按请求画幅的横竖朝向严格隔离缓存与主封面。"""

    want_orient = size_orientation(size)
    await conn.execute(
        """UPDATE music_song_art SET status = 'failed', error = '生成超时，请再点一次'
            WHERE status = 'pending' AND created_at < now() - interval '15 minutes'"""
    )
    row = await conn.fetchrow(
        """SELECT status, source, origin_song_id, atelier_work_id, atelier_image_id, created_at, board, error,
                  (image IS NOT NULL OR blob_key IS NOT NULL OR gallery_media_id IS NOT NULL) AS has_image
             FROM music_song_art WHERE song_id = $1 AND variant = $2 FOR UPDATE""",
        song_id, variant,
    )
    has_image = bool(row and row["has_image"])
    row_orient = "landscape"
    if row and row["status"] == "ready" and row["atelier_image_id"] is not None:
        # 等行锁期间另一事务可能刚发布新图。拿到曲绘行后用新快照读取该图及其真实宽高。
        img_meta = await conn.fetchrow(
            "SELECT archived_at, width, height FROM atelier_images WHERE id = $1", row["atelier_image_id"],
        )
        has_image = bool(img_meta is not None and img_meta["archived_at"] is None)
        if img_meta is not None:
            row_orient = art_orientation(img_meta["width"], img_meta["height"])
    if has_image and row_orient != want_orient:
        has_image = False
    if moment_bucket and row is not None and row["status"] == "ready" and row["source"] == "generated" and has_image:
        try:
            drawn_at = json.loads(sealer.open(row["board"])).get("moment") if row["board"] else ""
        except Exception:  # noqa: BLE001
            drawn_at = ""
        if drawn_at != moment_bucket:
            redraw = True   # 不是这个此刻画的：再画一张（加在同一个画桌作品下，旧的还能切回去）
    if row is not None and row["status"] == "pending" and not redraw:
        return {"action": "pending"}
    if not redraw and row is not None and row["status"] == "ready":
        orig_ok = False
        if row["source"] == "album" and album_reuse and row["origin_song_id"]:
            orig_row = await conn.fetchrow(
                """SELECT o.atelier_image_id, ai.width, ai.height, ai.archived_at,
                          (o.image IS NOT NULL OR o.blob_key IS NOT NULL OR o.gallery_media_id IS NOT NULL) AS has_raw
                     FROM music_song_art o
                     LEFT JOIN atelier_images ai ON ai.id = o.atelier_image_id
                    WHERE o.song_id = $1 AND o.variant = $2 AND o.status = 'ready'""",
                str(row["origin_song_id"]), variant,
            )
            if orig_row is not None:
                if orig_row["atelier_image_id"] is not None:
                    orig_ok = orig_row["archived_at"] is None and art_orientation(orig_row["width"], orig_row["height"]) == want_orient
                else:
                    orig_ok = bool(orig_row["has_raw"]) and want_orient == "landscape"
        # 关掉同专辑共用、或原曲曲绘已被归档/删除/画幅朝向不符后，允许按目标朝向重新画或查同朝向成图
        if has_image or orig_ok:
            reason = "album" if row["source"] == "album" else "cached"
            stamp = str(int(row["created_at"].timestamp())) if row["created_at"] else ""
            iid, wid, starred = await _resolve_image_star(
                conn,
                image_id=row["atelier_image_id"],
                origin_song_id=str(row["origin_song_id"] or "") if row["source"] == "album" else "",
                variant=variant,
            )
            return {
                "action": "ready",
                "reason": reason,
                "atelier_work_id": int(row["atelier_work_id"]) if row["atelier_work_id"] else wid,
                "atelier_image_id": iid,
                "starred": starred,
                "stamp": stamp,
            }
        # 行上挂的最新图是另一朝向（例如手机刚画过竖图但桌面想要横图）：先查该作品下有没有同朝向成图
        if row["atelier_work_id"] is not None and not moment_bucket:
            alt = await conn.fetchrow(
                f"""SELECT i.id, v.work_id, i.starred_at, i.created_at
                      FROM atelier_images i
                      JOIN atelier_versions v ON v.id = i.version_id
                     WHERE v.work_id = $1 AND i.role = 'result' AND i.archived_at IS NULL AND {_orient_img_sql(want_orient)}
                     ORDER BY i.created_at DESC, i.id DESC LIMIT 1""",
                int(row["atelier_work_id"]),
            )
            if alt is not None:
                stamp = str(int(alt["created_at"].timestamp())) if alt["created_at"] else ""
                return {
                    "action": "ready",
                    "reason": "cached",
                    "atelier_work_id": int(alt["work_id"]),
                    "atelier_image_id": int(alt["id"]),
                    "starred": alt["starred_at"] is not None,
                    "stamp": stamp,
                }
    if not redraw and album_reuse and album_id:
        origin = await conn.fetchrow(
            f"""SELECT o.song_id, o.atelier_work_id, o.atelier_image_id, o.created_at
                  FROM music_song_art o
                  LEFT JOIN atelier_images ai ON ai.id = o.atelier_image_id
                 WHERE o.album_id = $1 AND o.variant = $2 AND o.song_id <> $3 AND o.status = 'ready'
                   AND {_orient_art_row_sql(want_orient, "o", "ai")}
                 ORDER BY o.created_at ASC, o.song_id ASC LIMIT 1""",
            album_id, variant, song_id,
        )
        if origin:
            await conn.execute(
                """INSERT INTO music_song_art
                   (song_id, variant, album_id, title, artist, album, content_type, prompt, source, origin_song_id, status, error, atelier_work_id)
                   VALUES ($1, $2, $3, $4, $5, $6, '', '', 'album', $7, 'ready', '', NULL)
                   ON CONFLICT (song_id, variant) DO UPDATE SET
                     album_id = EXCLUDED.album_id,
                     source = 'album',
                     origin_song_id = EXCLUDED.origin_song_id,
                     status = 'ready',
                     error = '',
                     image = NULL,
                     blob_key = NULL,
                     content_type = '',
                     atelier_work_id = NULL,
                     atelier_image_id = NULL,
                     gallery_media_id = NULL""",
                song_id, variant, album_id, title, artist, album, origin["song_id"],
            )
            iid, wid, starred = await _resolve_image_star(conn, image_id=origin["atelier_image_id"])
            return {
                "action": "ready", "reason": "album",
                "atelier_work_id": int(origin["atelier_work_id"]) if origin["atelier_work_id"] else wid,
                "atelier_image_id": iid, "starred": starred, "stamp": "",
            }

    if not redraw:
        cover_id = await get_song_cover_id(conn, song_id, orientation=want_orient)
        if cover_id:
            iid, wid, starred = await _resolve_image_star(conn, image_id=cover_id)
            bound_var = await conn.fetchval(
                "SELECT variant FROM music_song_art WHERE song_id = $1 AND atelier_image_id = $2 ORDER BY created_at DESC LIMIT 1",
                song_id, cover_id,
            )
            return {
                "action": "ready",
                "reason": "cached",
                "variant": str(bound_var or bound_variant(cover_id)),
                "atelier_work_id": wid,
                "atelier_image_id": iid,
                "starred": starred,
                "stamp": "",
            }

    if auto and row and row["status"] == "failed" and await conn.fetchval(
        """SELECT EXISTS (SELECT 1 FROM atelier_jobs j JOIN atelier_versions v ON v.id=j.version_id
                           WHERE v.work_id=$1 AND j.created_at >= $2 AND j.request_started_at IS NOT NULL)""",
        row["atelier_work_id"], row["created_at"],
    ):
        return {"action": "unresolved", "error": row["error"]}

    cfg = await load_config(conn, sealer)
    model = space_wallpaper.resolve_image_model(cfg.model_image, None)
    if not model:
        return {"action": "unconfigured", "error": "请先在设置里选生图模型"}
    if not cfg.base_url or not cfg.api_key:
        return {"action": "unconfigured", "error": "请先在设置里保存模型网关"}
    if not cfg.ready:
        return {"action": "unconfigured", "error": "文字模型还没开"}

    existing_work_id = int(row["atelier_work_id"]) if row and row["atelier_work_id"] else None
    head = variant.partition("-")[0]
    cast_plan: dict[str, Any] = (
        {"members": member_names, "count": cast_count} if head in mcc.CAST_CATALOG else
        {"cast": cast_selection or {}, "count": cast_count} if head == "mix" else {}
    )
    cast_plan.update(idea or {})
    if batch_planning:
        cast_plan["batch_ideas"] = True
        if draw_count > 1 or cast_plan.get("form_plan") or cast_plan.get("draw_snapshot"):
            cast_plan["recover_batch"] = True
    cast_plan["size"] = resolve_art_size(size)
    cast_plan["auto"] = bool(auto)
    cast_plan["draw_count"] = max(1, int(draw_count or 1))
    cast_plan["batch_mode"] = batch_mode if batch_mode in ("diff", "same") else "diff"
    if user_note:
        cast_plan["user_note"] = _clip(user_note, USER_NOTE_MAX)
    await conn.execute(
        """INSERT INTO music_song_art
           (song_id, variant, album_id, title, artist, album, content_type, prompt, source, origin_song_id, status, error, cast_plan)
           VALUES ($1, $2, $3, $4, $5, $6, '', '', 'generated', '', 'pending', '', $7)
           ON CONFLICT (song_id, variant) DO UPDATE SET
             album_id = EXCLUDED.album_id,
             title = EXCLUDED.title,
             artist = EXCLUDED.artist,
             album = EXCLUDED.album,
             source = 'generated',
             origin_song_id = '',
             status = 'pending',
             error = '',
             cast_plan = EXCLUDED.cast_plan,
             created_at = now()""",
        song_id, variant, album_id, title, artist, album, cast_plan,
    )
    return {
        "action": "generate",
        "cfg": cfg,
        "existing_work_id": existing_work_id,
    }


async def _mark_failed(st: Any, song_id: str, variant: str, error: str, *, emit_error: bool = True) -> None:
    msg = _clip(error, 300) or "没画成"
    err_kw = {"error": msg} if emit_error else {}
    if _STORYBOARDING_COUNT.get((song_id, variant), 0) > 0:
        _publish_song_art(song_id, variant, **err_kw)
        return
    purged_wid: int | None = None
    async with st.pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            """UPDATE music_song_art a SET status='failed', error=$3
               WHERE a.song_id=$1 AND a.variant=$2 AND a.status='pending'
                 AND NOT EXISTS (
                     SELECT 1 FROM atelier_jobs j JOIN atelier_versions v ON v.id=j.version_id
                       WHERE v.work_id=a.atelier_work_id AND j.state IN ('queued','running','awaiting')
                 )
               RETURNING a.atelier_work_id""",
            song_id, variant, msg,
        )
        wid = row["atelier_work_id"] if row else None
        if wid and not await conn.fetchval(
            """SELECT EXISTS (SELECT 1 FROM atelier_versions v JOIN atelier_images i ON i.version_id=v.id
                               WHERE v.work_id=$1 AND i.role='result')
                   OR EXISTS (SELECT 1 FROM atelier_versions v JOIN atelier_jobs j ON j.version_id=v.id
                               WHERE v.work_id=$1 AND j.request_started_at IS NOT NULL)""",
            wid,
        ):
            await conn.execute("UPDATE music_song_art SET atelier_work_id=NULL WHERE atelier_work_id=$1", wid)
            await conn.execute("DELETE FROM atelier_works WHERE id=$1 AND author=$2", wid, SONG_ART)
            purged_wid = int(wid)
    if purged_wid:
        atelier._changed(purged_wid)
    _publish_song_art(song_id, variant, **err_kw)


async def _cleanup_canceled_pending(st: Any, song_id: str, variant: str) -> None:
    if _STORYBOARDING_COUNT.get((song_id, variant), 0) > 0:
        _publish_song_art(song_id, variant)
        return
    pool = getattr(st, "pool", None)
    if pool is None or not hasattr(pool, "acquire"):
        return
    purged_wid: int | None = None
    async with pool.acquire() as conn:
        open_jobs = await conn.fetchval(
            """SELECT count(*) FROM atelier_jobs j
                 JOIN atelier_versions v ON v.id = j.version_id
                 JOIN music_song_art a ON a.atelier_work_id = v.work_id
                WHERE a.song_id = $1 AND a.variant = $2 AND (j.state IN ('queued','running') OR (j.state='canceled' AND j.request_started_at IS NOT NULL))""",
            song_id, variant,
        )
        if open_jobs:
            return
        row = await conn.fetchrow(
            "SELECT status, atelier_work_id, atelier_image_id, image, blob_key, gallery_media_id FROM music_song_art WHERE song_id = $1 AND variant = $2",
            song_id, variant,
        )
        wid = int(row["atelier_work_id"]) if row and row["atelier_work_id"] else 0
        if row and row["status"] == "pending":
            has_img = bool(row["atelier_image_id"] or row["image"] or row["blob_key"] or row["gallery_media_id"])
            if has_img:
                await conn.execute(
                    "UPDATE music_song_art SET status = 'ready', error = '' WHERE song_id = $1 AND variant = $2 AND status = 'pending'",
                    song_id, variant,
                )
            else:
                await conn.execute(
                    "DELETE FROM music_song_art WHERE song_id = $1 AND variant = $2 AND status = 'pending'",
                    song_id, variant,
                )
        if wid:
            async with conn.transaction():
                await conn.execute(
                    """DELETE FROM atelier_versions v
                        WHERE v.work_id = $1
                          AND NOT EXISTS (SELECT 1 FROM atelier_images i WHERE i.version_id = v.id)
                          AND NOT EXISTS (SELECT 1 FROM atelier_jobs j WHERE j.version_id = v.id AND (j.state IN ('queued', 'running') OR j.request_started_at IS NOT NULL))""",
                    wid,
                )
                await reconcile_work_song_art(conn, wid, purge_if_empty=True)
                purged_wid = wid
    if purged_wid:
        atelier._changed(purged_wid)
    _publish_song_art(song_id, variant)


async def _prepare_and_enqueue(
    st: Any, *, song_id: str, variant: str, _sb_hold: int = 0, client_token: str = "",
    ticket: str = "", **kw: Any,
) -> None:
    """后台任务的外壳：里面任何一步意外出错都记成失败、告诉页面，不让这一行一直卡在「画着」。
    （2026-11-16 线上：取专辑封面时抛了 AttributeError，任务死掉，行停在 pending 也没有报错。）"""
    released = [False]
    tid = ticket or _register_sb_ticket(
        song_id=song_id,
        variant=variant,
        count=int(kw.get("count") or 1),
        note=str(kw.get("user_note") or ""),
        task=asyncio.current_task(),
        client_token=client_token,
        size=str(kw.get("size") or SIZE),
    )
    if ticket and tid not in _SB_TICKETS:
        return  # 共享分镜完成与启动本画风之间已经取消
    _SB_TICKETS[tid]["task"] = asyncio.current_task()
    if not ticket and client_token and client_token in _CANCELED_CLIENT_TOKENS:
        _SB_TICKETS.pop(tid, None)
        if _sb_hold > 0:
            _add_storyboarding(song_id, variant, -_sb_hold)
        await _cleanup_canceled_pending(st, song_id, variant)
        return

    def _release_sb() -> None:
        _SB_TICKETS.pop(tid, None)
        if _sb_hold > 0 and not released[0]:
            released[0] = True
            _add_storyboarding(song_id, variant, -_sb_hold)

    try:
        await _prepare_and_enqueue_inner(st, song_id=song_id, variant=variant, _on_enqueued=_release_sb, ticket=tid, client_token=_SB_TICKETS[tid]["client_token"], **kw)
    except asyncio.CancelledError as exc:
        _release_sb()
        if exc.args == (_USER_CANCEL,):
            try:
                await _cleanup_canceled_pending(st, song_id, variant)
            except Exception:  # noqa: BLE001
                log.debug("song_art: 取消构思清理忽略异常", exc_info=True)
        raise
    except Exception as exc:  # noqa: BLE001
        _release_sb()
        log.exception("song_art: 准备画图意外失败 %s/%s", song_id, variant)
        try:
            await _mark_failed(st, song_id, variant, f"准备画图时出错（{type(exc).__name__}），再点一次试试")
        except Exception:  # noqa: BLE001 — 连标记失败都做不了，只能留给 15 分钟的过期清理
            log.exception("song_art: 标记失败也失败了 %s/%s", song_id, variant)
    finally:
        _release_sb()


async def _prepare_distinct_batch(
    st: Any, *, song_id: str, title: str, artist: str, album: str,
    targets: list[dict[str, Any]], user_note: str, actor: str, moment_text: str,
    moment_bucket: str, auto: bool, client_token: str, size: str = SIZE,
    tickets: list[str] | None = None,
) -> None:
    cur_task = asyncio.current_task()
    if tickets is None:
        tickets = [
            _register_sb_ticket(
                song_id=song_id, variant=item["variant"], count=item["count"], note=user_note,
                task=cur_task, client_token=client_token, size=size,
            )
            for item in targets
        ]
    else:
        for tid in tickets:
            if tid in _SB_TICKETS:
                _SB_TICKETS[tid]["task"] = cur_task

    def release() -> list[str]:
        variants = []
        for item, ticket in zip(targets, tickets):
            if _SB_TICKETS.pop(ticket, None) is not None:
                _add_storyboarding(song_id, item["variant"], -item["count"])
                variants.append(item["variant"])
        return variants

    try:
        if client_token in _CANCELED_CLIENT_TOKENS:
            raise asyncio.CancelledError(_USER_CANCEL)
        material, recent, own_ideas, deck, recent_styles = await _drawing_material(
            st, song_id=song_id, title=title, artist=artist, album=album,
            allow_refs=any(item["prefs"]["subject"] in _REF_SUBJECTS for item in targets),
            auto_style=any(item["prefs"]["style"] == "auto" for item in targets),
            look_snapshot=targets[0]["prefs"].get("look_snapshot"),
        )
        # 一批可能显式混合多个阵容，自动选角只对「按歌」的槽位生效。
        turns = [forms.fit(forms.slot(t["prefs"], i), material, t["prefs"]["subject"])
                 for t in targets for i in range(t["count"])]
        material["draft_slots"] = {tid: t["count"] for tid, t in zip(tickets, targets, strict=True)}
        keys = forms.batch_material(material, turns)
        material["scenery"] = all(t["prefs"]["subject"] == "scenery" for t in targets)
        if not deck and "classic" not in keys and all(t["prefs"]["subject"] == "song" for t in targets):
            material["open_subject"] = "1"
        auto_total = sum(item["count"] for item in targets if item["prefs"]["style"] == "auto")
        pref_keys = [k for k in str(material.get("preferred_styles") or "").split("、") if k]
        auto_slots_iter = iter(
            auto_style_slot_choices(
                auto_total,
                recent_style_keys=recent_styles,
                seed_text=f"{song_id}:{title}:{len(own_ideas)}",
                preferred_styles=pref_keys,
            )
            if auto_total > 0 else ()
        )
        slots = []
        for item in targets:
            prefs = item["prefs"]
            subject, style = prefs["subject"], prefs["style"]
            pool = tuple(prefs["style_pool"]) if prefs.get("draw_snapshot") else clean_pool(prefs.get("style_pool"))
            key = ""
            if style == "preset":
                key = prefs.get("style_fixed") or DEFAULT_FIXED
            elif style == "rotate":
                async with st.pool.acquire() as conn:
                    key = await pick_rotation(conn, st.sealer, pool)
            for slot_i in range(item["count"]):
                turn = turns[len(slots)]
                subject = forms.subject_for(prefs["subject"], deck, turn["key"])
                allow_refs = subject in _REF_SUBJECTS
                cast = library_cast(artist, album) if allow_refs and not deck else None
                who, _ = _subject_direction(
                    subject, artist, album, cast, prefs.get("member_names"), prefs["count"],
                    cast_selection=prefs.get("cast"), mix_seed=f"{song_id}:{item['variant']}:{slot_i}",
                    batch_slot=slot_i if item["count"] > 1 else None,
                )
                slot_choices = pool if style == "limited" else (
                    next(auto_slots_iter, AUTO_PRIMARY_STYLES) if style == "auto" else tuple(STYLE_CATALOG)
                )
                slots.append({
                    "cast_names": selection.cast_names(subject, prefs.get("member_names"), cast, prefs.get("cast")),
                    "form_options": forms.options(turn, describe=False), "who": who, "deck_hint": _deck_direction(deck, artist) if deck and allow_refs else "",
                    "allow_refs": allow_refs and material.get("ref_mode") != "none" and not (deck and deck.get("image_ids")),
                    "style_key": key, "choices": slot_choices, "auto_slot": style == "auto",
                })

        plan = await batch_ideas(
            st, targets[0]["cfg"], song_id=song_id, title=title, artist=artist, album=album,
            slots=slots, material=material, recent=recent, own_ideas=own_ideas,
            user_note=user_note, moment_text=moment_text, auto=auto, size=size,
        )
        for shot, turn in zip(plan["ideas"], turns, strict=True):
            shot["composition"] = forms.finish(turn, shot, song_id)
        offset = 0
        slots_by_target = []
        ideas_at = time.time()
        for item, ticket in zip(targets, tickets):
            shots = plan["ideas"][offset:offset + item["count"]]
            slots_by_target.append(shots)
            if ticket in _SB_TICKETS:
                _SB_TICKETS[ticket].update(ideas=[shot["idea"] for shot in shots], ideas_at=ideas_at)
            offset += item["count"]

        # 只下载这批实际要用的核实立绘。刻意留空（无合格官网图）的目录角色全程用内置文字，绝不下载外部二传/婚纱图。
        no_art_roles = {name: r for name in plan["characters"] if (r := mcc.curated_no_art_role(name)) is not None}
        specs = {
            ref["url"]: ref for shot in plan["ideas"] for name in shot["characters"]
            if name not in no_art_roles
            for ref in plan["characters"].get(name, {}).get("refs", [])
        }
        items, _, verified = await _resolve_refs_detailed(st, list(specs.values()), actor=actor, artist=artist)
        ref_images = {spec["url"]: image for spec, image in zip(verified, items)}
        material["research"] = plan["song_notes"]
        for shot in plan["ideas"]:
            roles = plan["characters"]
            shot["appearance"] = "；".join(
                f"{name}（{no_art_roles[name].look if name in no_art_roles else roles[name]['appearance']}）"
                for name in shot["characters"]
                if (name in no_art_roles and no_art_roles[name].look) or (name in roles and roles[name]["appearance"])
            )
            shot["refs"] = [
                {**ref, "character": name} for name in shot["characters"]
                if name not in no_art_roles
                for ref in roles.get(name, {}).get("refs", []) if ref["url"] in ref_images
            ]
        await asyncio.gather(*(
            _prepare_and_enqueue(
                st, song_id=song_id, title=title, artist=artist, album=album,
                user_note=user_note, actor=actor, moment_text=moment_text, moment_bucket=moment_bucket, auto=auto,
                planned=(shots, material, deck, ref_images), ticket=ticket, _sb_hold=item["count"], size=size, **item,
            )
            for item, ticket, shots in zip(targets, tickets, slots_by_target)
        ), return_exceptions=True)
    except asyncio.CancelledError as exc:
        remaining = release()
        # 正常关机也会取消进程内任务，给下次启动留着 pending 行。
        if exc.args == (_USER_CANCEL,):
            for variant in remaining:
                await _cleanup_canceled_pending(st, song_id, variant)
        raise
    except Exception as exc:  # noqa: BLE001 — 构思失败不能退回各自盲写
        remaining = release()
        if not isinstance(exc, BoardError):
            log.exception("song_art: 整批构思出错 %s", song_id)
        reason = str(exc) if isinstance(exc, BoardError) else "准备歌曲或角色资料时出了问题"
        error = f"整批构思没完成：{reason}"
        for variant in remaining:
            await _mark_failed(st, song_id, variant, error, emit_error=False)
        if not auto:
            _publish_song_art(song_id, targets[0]["variant"], error=error, client_token=client_token)


async def _prepare_and_enqueue_inner(
    st: Any,
    *,
    song_id: str,
    variant: str,
    prefs: dict[str, Any],
    cfg: Any,
    title: str,
    artist: str,
    album: str,
    existing_work_id: int | None,
    user_note: str,
    actor: str,
    moment_text: str = "",
    moment_bucket: str = "",
    auto: bool = False,
    count: int = 1,
    batch_mode: str = "diff",
    planned: tuple[list[dict[str, Any]], dict[str, str], dict[str, Any] | None, dict[str, Any]] | None = None,
    _on_enqueued: Any = None,
    ticket: str = "",
    client_token: str = "",
    size: str = SIZE,
) -> None:
    """写分镜并进画桌队列。同画面只写一份，批量构思已为各张分配设想。"""
    pool = tuple(prefs["style_pool"]) if prefs.get("draw_snapshot") else clean_pool(prefs.get("style_pool"))
    subject = prefs["subject"]
    work = mcc.CAST_CATALOG.get(subject)
    names = prefs.get("member_names")
    cast_count = prefs.get("count", "auto")
    allow_refs = subject in _REF_SUBJECTS
    cast = library_cast(artist, album) if allow_refs else None

    async def _fetch_official_items(entries: list[tuple[str, str]], label: str) -> tuple[list[dict[str, Any]], list[str], set[str]]:
        items: list[dict[str, Any]] = []
        names_ok: list[str] = []
        used: set[str] = set()
        for url, rname in entries:
            async with st.pool.acquire() as conn:
                cached_id = await _cached_ref_image_id(conn, url)
            if cached_id is not None:
                items.append({"image_id": cached_id, "role": "ref"})
                if rname:
                    names_ok.append(rname)
                used.add(url)
                continue
            try:
                raw = await atelier.fetch_web_image(url)
            except atelier.AtelierError as exc:
                log.info("曲绘官方立绘下不来，跳过该张：%s", exc)
                continue
            if space_wallpaper.sniff_image(raw) is None:
                log.info("曲绘官方立绘不是 jpg、png 或 webp，跳过该张")
                continue
            try:
                async with st.pool.acquire() as conn:
                    stored = await atelier.store_image(
                        conn, raw, actor=actor, role="ref", sealer=st.sealer,
                        blob_dir=getattr(getattr(st, "settings", None), "blob_dir", None),
                    )
                    await _cache_ref_image(conn, url=url, image_id=int(stored["id"]), label=rname or label, artist=artist)
                items.append({"image_id": int(stored["id"]), "role": "ref"})
                if rname:
                    names_ok.append(rname)
                used.add(url)
            except Exception:  # noqa: BLE001 — 单张存不进去跳过，不再整组连坐
                log.warning("song_art: 保存官方立绘失败，跳过该张", exc_info=True)
        return items, names_ok, used

    try:
        if planned:
            ideas, material, deck, ref_images = planned
            recent, own_ideas = [], []
            style_key = ""
        else:
            material, recent, own_ideas, deck, recent_styles = await _drawing_material(
                st, song_id=song_id, title=title, artist=artist, album=album,
                allow_refs=allow_refs, auto_style=prefs["style"] == "auto",
                look_snapshot=prefs.get("look_snapshot"),
            )
            ideas, ref_images = [{}], {}
            style_key = (prefs.get("style_fixed") or DEFAULT_FIXED) if prefs["style"] == "preset" else ""
            if prefs["style"] == "rotate":
                async with st.pool.acquire() as conn:
                    style_key = await pick_rotation(conn, st.sealer, pool)

        if not planned:
            single_turn = forms.fit(forms.slot(prefs), material, prefs["subject"])
            _form_material(material, prefs, deck)
            if ticket:
                material["draft_slots"] = {ticket: 1}
            if material.get("open_subject"):
                subject, cast, allow_refs = "open", None, False
        locked_deck = deck if allow_refs else None
        # 锁了几套形象时打乱后每张轮一套：一批几张各用不同造型，单张重画也不会总落在同一套上。
        looks = list(locked_deck.get("image_ids") or []) if locked_deck else []
        locked_looks = random.sample(looks, len(looks))
        locked_cname = str(locked_deck.get("character_name") or "").strip() if locked_deck else ""
        effective_note = "\n".join(x for x in (
            _deck_direction(locked_deck, artist) if locked_deck else "", user_note,
        ) if x)

        single_pref_keys = [k for k in str(material.get("preferred_styles") or "").split("、") if k]
        single_auto_choices: tuple[str, ...] = (
            auto_style_slot_choices(
                1,
                recent_style_keys=recent_styles,
                seed_text=f"{song_id}:{variant}:{len(own_ideas)}",
                preferred_styles=single_pref_keys,
            )[0]
            if (not planned and prefs["style"] == "auto") else ()
        )

        async def _make_board(shot: dict[str, Any]) -> dict[str, Any]:
            # 整批构思已一步直出完整分镜时，零二次大模型调用直接使用；旧格式仅给了一句话设想时再回退扩写。
            if isinstance(shot.get("board"), dict):
                b = dict(shot["board"])
                sk = str(shot.get("style_key") or b.get("style_key") or style_key or "").strip().lower()
                if sk in ALL_STYLE_CATALOG:
                    b["style_key"] = sk
                    b["style"] = ALL_STYLE_CATALOG[sk][1]
                if shot.get("appearance") and shot["appearance"] not in str(b.get("subject") or ""):
                    b["subject"] = _join_sentences([shot["appearance"], str(b.get("subject") or "")])
                if moment_bucket:
                    b["moment"] = moment_bucket
                return b
            shot_form = shot.get("composition", {}).get("form", "classic")
            shot_subject = forms.subject_for(subject, deck, shot_form)
            shot_material = forms.expand(material, shot_form, shot_subject, shot) if planned else material
            b = await storyboard(
                st, cfg,
                song_id=song_id, title=title, artist=artist, album=album,
                subject=shot_subject, style=("preset" if shot else prefs["style"]),
                cast=None if locked_deck or shot_subject == "open" else cast, member_names=names, cast_count=cast_count,
                cast_selection=prefs.get("cast"), mix_seed=f"{song_id}:{variant}",
                material=shot_material, recent=recent, own_ideas=own_ideas,
                user_note=effective_note, transport=getattr(st, "llm_transport", None),
                style_key=shot.get("style_key", style_key), pool=pool, moment_text=moment_text, interactive=not auto,
                idea=shot.get("idea", ""), appearance=shot.get("appearance", ""),
                preferred_styles=material.get("preferred_styles", "").split("、"),
                auto_choices=single_auto_choices if not shot else (),
                size=size,
            )
            if moment_bucket:
                b["moment"] = moment_bucket
            return b

        results = await asyncio.gather(*(_make_board(shot) for shot in ideas), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
        boards = list(zip(results, ideas))
        for board, shot in boards:
            composition = shot.get("composition") or forms.finish(single_turn, board, song_id)
            board.update({k: shot[k] for k in (*DIRECTION_FIELDS, *selection.FIELDS) if shot.get(k)})
            board.update(form=composition["form"], composition=composition)
    except BoardError as exc:
            if _on_enqueued is not None:
                _on_enqueued()
            await _mark_failed(st, song_id, variant, f"没读成这首歌：{exc}")
            return
    except Exception as exc:  # noqa: BLE001
        if _on_enqueued is not None:
            _on_enqueued()
        log.exception("song_art: 分镜意外失败 %s/%s", song_id, variant)
        await _mark_failed(st, song_id, variant, f"分镜出错：{type(exc).__name__}")
        return

    prepared: list[tuple[dict[str, Any], dict[str, str], str, dict[str, Any], list[dict[str, Any]], str]] = []
    for slot_i, (board, shot) in enumerate(boards):
        subject = forms.subject_for(prefs["subject"], deck, board["form"])
        allow_refs = subject in _REF_SUBJECTS
        seed = f"{song_id}:{variant}:{slot_i}"
        locked_iid = locked_looks[slot_i % len(locked_looks)] if locked_looks else 0
        picked = None
        picked_mix = None
        slot_official, official_names, official_urls_used = [], [], set()
        all_official_ok = False
        curated_covered_names: list[str] = []
        failed_official_names: list[str] | None = None
        no_refs = subject == "open" or material.get("ref_mode") == "none"
        if locked_iid and not no_refs:
            slot_official = [{"image_id": locked_iid, "role": "ref"}]
        elif subject == "mix":
            picked_mix = mcc.pick_mix_members(
                prefs.get("cast") or {}, str(board.get("subject") or ""), seed_text=seed, count=cast_count,
            )
            if not no_refs:
                slot_official, official_names, official_urls_used = await _fetch_official_items(
                    mcc.mix_official_refs(picked_mix, max_images=min(5, MAX_REFS), skip_self_known=True), "角色混搭",
                )
            all_official_ok = True
        elif work is not None:
            picked = mcc.pick_band_members(
                subject, str(board.get("subject") or ""), seed_text=seed, names=names, count=cast_count,
            )
            if not no_refs:
                slot_official, official_names, official_urls_used = await _fetch_official_items(
                    mcc.band_official_refs(work, picked, max_images=min(5, MAX_REFS), skip_self_known=True), work.label,
                )
            all_official_ok = True
        elif cast is not None and not locked_deck and not no_refs:
            entries = _cast_official_entries(cast, board_subject=str(board.get("subject") or ""), skip_self_known=True)
            slot_official, official_names, official_urls_used = await _fetch_official_items(entries, cast.line)
            # 目录内刻意留空（按角色自身所属作品也无合格官网图）的角色走纯文字人设，绝不被外部二传/婚纱图覆盖
            no_art_jas = [ja for ja in cast.roles_ja if not mcc.role_official_url(cast.work_ja, ja)]
            for ja in no_art_jas:
                curated_covered_names.extend(mcc.role_all_names(ja))
            if no_art_jas:
                ok_set = set(official_names)
                failed_official_names = [
                    alias
                    for _u, ja in entries if ja not in ok_set
                    for alias in mcc.role_all_names(ja)
                ]
            all_official_ok = (
                mcc.is_self_known_work(cast.work_ja)
                or (len(slot_official) >= len(entries) and (bool(entries) or bool(no_art_jas)))
            )
        room = 0 if (locked_iid or all_official_ok or no_refs) else max(0, MAX_REFS - len(slot_official))
        raw_specs = (shot.get("refs", []) if shot else board.get("refs", [])) if (allow_refs and not no_refs) else []
        expanded_official = [alias for n in official_names for alias in mcc.role_all_names(n)]
        specs = _dedupe_extra_refs(
            raw_specs,
            official_urls=official_urls_used,
            official_names=[*expanded_official, *curated_covered_names],
            limit=room,
            required_names=failed_official_names,
        )
        if shot:
            ref_items = [ref_images[ref["url"]] for ref in specs]
            ref_notes = [ref["role_note"] for ref in specs]
            board["refs"] = specs
        else:
            ref_items, ref_notes, board["refs"] = await _resolve_refs_detailed(st, specs, actor=actor, artist=artist)
        full_refs = slot_official + ref_items
        if locked_iid:
            who_tag = locked_cname or artist or "指定人物"
            ref_notes = [f"严格参考用户锁定的「{who_tag}」长相与角色本身的特征（姿态、神情与穿搭服从本次场景与镜头）"]
        if locked_cname and locked_cname not in str(board.get("subject") or ""):
            board = dict(board, subject=f"画面人物：{locked_cname}。{board['subject']}")
        only_dynamic_web_refs = bool(ref_items) and not slot_official and "原版服装" not in str(board.get("subject") or "")
        keep_refs, ref_exec_prm = art_presets.resolve_ref_execution(
            material.get("ref_mode", "auto"), outfit_key=material.get("outfit_key", "auto"),
            board_subject=str(board.get("subject") or ""), has_refs=bool(full_refs), only_dynamic_web_refs=only_dynamic_web_refs,
        )
        if not keep_refs:
            full_refs, slot_official, ref_notes = [], [], []
        draw_size = resolve_art_size(size)
        segments = build_segments(
            title=title, artist=artist, album=album,
            subject=subject, style=prefs["style"],
            board=board, ref_notes=ref_notes, attach_official=bool(slot_official and not locked_iid),
            official_count=len(slot_official) if not locked_iid else 0,
            film_seed=seed, member_names=names, cast_count=cast_count, shot_members=picked,
            cast_selection=prefs.get("cast"), mix_members=picked_mix, official_names=official_names,
            locked_deck=bool(locked_deck and keep_refs), size=draw_size, proportion_key=material.get("proportion_key", ""),
        )
        board["composition"]["reprise"] = forms.reprise(subject, picked, picked_mix)
        composed = atelier.compose_prompt(segments)
        post_mode = film_postprocess_mode(style=prefs["style"], style_key=str(board.get("style_key") or ""), variant=variant, style_text=segments.get("style") or "")
        eff_sk = str(board.get("style_key") or style_key or "").strip().lower()
        if eff_sk not in ALL_STYLE_CATALOG:
            eff_sk = infer_style_key_from_text(segments.get("style") or "")
        extra_prm = {**ref_exec_prm, **({"style_key": eff_sk} if eff_sk in ALL_STYLE_CATALOG else {}), **({"idea_cast": prefs["idea_cast"]} if prefs.get("idea_cast") else {})}
        params = dict(atelier.DEFAULT_PARAMS, size=draw_size, quality=SONG_ART_QUALITY, n=1, postprocess=post_mode, **extra_prm)
        prepared.append((board, segments, composed, params, full_refs, shot.get("idea") or board["summary"]))

    # 同画面抽卡：1 份分镜拆成 n 个独立入队任务，交给画桌并行画手同时绘制
    jobs_to_enqueue = prepared * count if batch_mode == "same" else prepared
    work_title = atelier_title(title, variant)
    base_note = user_note or "听歌时画的曲绘"
    total_jobs = len(jobs_to_enqueue)

    try:
        async with st.pool.acquire() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock($1)", _LOCK_KEY)
            live_wid = await conn.fetchval(
                "SELECT atelier_work_id FROM music_song_art WHERE song_id = $1 AND variant = $2 FOR UPDATE",
                song_id, variant,
            )
            work_id = int(live_wid) if live_wid else existing_work_id
            for idx, (_b, segs, _comp, params, full_refs, idea) in enumerate(jobs_to_enqueue):
                if total_jobs > 1:
                    tag = "同画面抽卡" if batch_mode == "same" else "不同脑洞"
                    job_note = f"{base_note}（{tag} {idx + 1}/{total_jobs}）"
                else:
                    job_note = base_note
                work_id, version_id = await atelier.enqueue_work_version(
                    conn, st.sealer, existing_work_id=work_id, title=work_title, author=SONG_ART,
                    segments=segs, params=params, refs=full_refs, actor=actor,
                    purpose=IMAGE_PURPOSE, awaiting=False, note=job_note,
                )
                if client_token:
                    await conn.execute("UPDATE atelier_jobs SET client_token=$2 WHERE version_id=$1", version_id, client_token)
                if evidence := board_notes(_b):
                    _b["composition"]["notes"] = st.sealer.seal(json.dumps(evidence, ensure_ascii=False))
                await conn.execute(
                    """UPDATE atelier_versions SET song_art_idea = $2, params = $3::jsonb WHERE id = $1""",
                    version_id, st.sealer.seal(idea), dict(atelier.normalize_params(params), composition=_b["composition"], look=material.get("look_record") or {}),
                )
            first_board, _, first_composed, *_ = jobs_to_enqueue[0]
            await conn.execute(
                """UPDATE music_song_art
                      SET prompt = CASE WHEN $6::boolean AND status <> 'pending' THEN prompt ELSE $3 END,
                          board = CASE WHEN $6::boolean AND status <> 'pending' THEN board ELSE $4 END,
                          atelier_work_id = COALESCE(atelier_work_id, $5)
                    WHERE song_id = $1 AND variant = $2""",
                song_id, variant, st.sealer.seal(first_composed),
                st.sealer.seal(json.dumps(first_board, ensure_ascii=False)), work_id, bool(auto),
            )
        if _on_enqueued is not None:
            _on_enqueued()
    except Exception as exc:  # noqa: BLE001
        if _on_enqueued is not None:
            _on_enqueued()
        log.exception("song_art: 入画桌队列失败 %s/%s", song_id, variant)
        await _mark_failed(st, song_id, variant, f"排不上画桌：{type(exc).__name__}")
        return

    atelier._changed(work_id)
    atelier.kick(st)


def _spawn_task(st: Any, key: tuple[str, str], coro: Any, *, allow_parallel: bool = False, ticket: str = "") -> bool:
    old = _TASKS.get(key)
    if old is not None and not old.done():
        if not allow_parallel:
            coro.close()
            return False
        task = asyncio.create_task(coro)
        bag = _EXTRA_TASKS.setdefault(key, set())
        bag.add(task)
        task.add_done_callback(lambda t: bag.discard(t))
        if ticket and ticket in _SB_TICKETS:
            _SB_TICKETS[ticket]["task"] = task
        return True
    task = asyncio.create_task(coro)
    _TASKS[key] = task
    task.add_done_callback(lambda t: _TASKS.pop(key, None) if _TASKS.get(key) is t else None)
    if ticket and ticket in _SB_TICKETS:
        _SB_TICKETS[ticket]["task"] = task
    return True


def _spawn_group(keys: list[tuple[str, str]], coro: Any) -> asyncio.Task[Any]:
    task = asyncio.create_task(coro)
    for key in keys:
        old = _TASKS.get(key)
        if old is not None and not old.done():
            _EXTRA_TASKS.setdefault(key, set()).add(task)
        else:
            _TASKS[key] = task

    def _cleanup(t: asyncio.Task[Any]) -> None:
        for key in keys:
            if _TASKS.get(key) is t:
                _TASKS.pop(key, None)
            if key in _EXTRA_TASKS:
                _EXTRA_TASKS[key].discard(t)

    task.add_done_callback(_cleanup)
    return task


RESUME_MAX = BATCH_MAX_TOTAL   # 按变体恢复，一次满批也可接续


def _prefs_for_variant(prefs: dict[str, Any], variant: str) -> dict[str, Any] | None:
    """按这一行存下的设置组合（如 character-preset.tv）还原当时的「画什么」「画风」；认不出返回 None。"""
    subject, _, rest = str(variant).partition("-")
    mode, _, fixed = rest.partition(".")
    if subject not in (*SUBJECT_MODES, *mcc.CAST_CATALOG, "nijika") or mode not in STYLES or (fixed and fixed not in ALL_STYLE_CATALOG):
        return None
    out = dict(prefs, subject=subject, style=mode, member_names=None, count="pick")
    if mode == "preset":
        out["style_fixed"] = fixed or DEFAULT_FIXED
    return out


async def resume_pending(st: Any) -> int:
    """服务启动时调：上次进程退出时还停在写分镜这一步的曲绘，接着做。

    写分镜是进程里的后台任务，服务一重启就没了，那一行却还标着「画着」，页面会一直显示构思，直到 15 分钟后才判超时。
    已经排进画桌队列的不归这里管（画桌自己会接着画）；太久以前的和超出 RESUME_MAX 的记成失败。返回接着做的张数。
    """

    async with st.pool.acquire() as conn:
        try:
            filled = await backfill_song_art_style_keys(conn, getattr(st, "sealer", None))
            if filled:
                log.info("song_art: 已为 %s 版存量曲绘补齐真实画风索引", filled)
            purged = await purge_orphan_song_art_works(conn)
            if purged:
                log.info("song_art: 已清理 %s 件无成图空壳画桌作品", purged)
        except Exception:  # noqa: BLE001 — 维护步骤失败不挡启动
            log.warning("song_art: 启动回填画风或清理空作品跳过", exc_info=True)
        rows = await conn.fetch(
            """SELECT m.song_id, m.variant, m.title, m.artist, m.album, m.atelier_work_id, m.cast_plan,
                      m.created_at > now() - interval '15 minutes' AS fresh
                 FROM music_song_art m
                WHERE m.status = 'pending'
                  AND NOT EXISTS (
                        SELECT 1 FROM atelier_jobs j JOIN atelier_versions v ON v.id = j.version_id
                         WHERE v.work_id = m.atelier_work_id AND j.purpose = 'image.song_art'
                           AND (j.state IN ('queued', 'running', 'awaiting') OR j.created_at >= m.created_at))
                ORDER BY m.created_at DESC"""
        )
        story_recovered = await music_art_story.resume_pending_stories(st)
        if not rows:
            return story_recovered
        prefs = await read_prefs(conn)
        cfg = await load_config(conn, st.sealer)
    moment_text, moment_bucket = ("", "")
    if prefs["moment"] or any((r["cast_plan"] or {}).get("draw_snapshot", {}).get("moment") is True for r in rows):
        try:
            moment_text, moment_bucket = await moment_now(getattr(st, "weather_transport", None))
        except Exception:  # noqa: BLE001 — 取不到此刻就不带
            pass
    resumed = 0
    for r in rows:
        song_id, variant = str(r["song_id"]), str(r["variant"])
        row_prefs = _prefs_for_variant(prefs, variant)
        if (song_id, variant) in _TASKS and not _TASKS[(song_id, variant)].done():
            continue
        if row_prefs is None or not r["fresh"] or resumed >= RESUME_MAX or not getattr(cfg, "ready", False):
            await _mark_failed(st, song_id, variant, "服务重启时打断了，再点一次")
            continue
        cast_plan = r["cast_plan"] or {}
        if cast_plan.get("form_plan"):
            row_prefs["form_plan"] = cast_plan["form_plan"]
        if cast_plan.get("batch_ideas") and not cast_plan.get("recover_batch"):
            await _mark_failed(st, song_id, variant, "服务重启打断了整批曲绘，请按原张数重新下单")
            continue
        restore_draw_snapshot(row_prefs, cast_plan)
        row_prefs["art_form"] = cast_plan.get("art_form", "classic")
        if "look_snapshot" in cast_plan:
            try:
                row_prefs["look_snapshot"] = art_presets.normalize_look_snapshot(cast_plan["look_snapshot"])
            except ValueError:
                await _mark_failed(st, song_id, variant, "这次造型已无法恢复，请重新确认后再画")
                continue
        try:
            if cast_plan.get("idea_cast"):
                row_prefs["idea_cast"] = mcc.normalize_idea_cast(cast_plan["idea_cast"])
            if "cast" in cast_plan:
                saved_cast = mcc.normalize_draw_cast(cast_plan["cast"]) if row_prefs.get("draw_snapshot") else mcc.normalize_cast(cast_plan["cast"], strict=True)
                row_prefs.update(cast=row_prefs.get("idea_cast") or saved_cast, count=cast_plan["count"])
            elif "members" in cast_plan:
                saved = mcc.normalize_draw_cast({row_prefs["subject"]: cast_plan["members"]})
                row_prefs.update(member_names=saved[row_prefs["subject"]], count=cast_plan["count"])
        except ValueError:
            await _mark_failed(st, song_id, variant, "角色名单已更新，请确认后再画")
            continue
        async with st.pool.acquire() as conn:
            await conn.execute(
                "UPDATE music_song_art SET created_at = now() WHERE song_id = $1 AND variant = $2 AND status = 'pending'",
                song_id, variant,
            )
        resumed_size = resolve_art_size(cast_plan.get("size")) if cast_plan.get("size") else SIZE
        resumed_note = _clip(str(cast_plan.get("user_note") or ""), USER_NOTE_MAX)
        resumed_count = max(1, min(BATCH_MAX_TOTAL, int(cast_plan.get("draw_count") or 1)))
        resumed_mode = str(cast_plan.get("batch_mode") or "diff")
        if resumed_mode not in ("diff", "same"):
            resumed_mode = "diff"
        resumed_auto = bool(cast_plan["auto"]) if "auto" in cast_plan else True
        _start_draws(
            st, song_id=song_id, mode=resumed_mode, allow_parallel=False,
            targets=[dict(variant=variant, prefs=row_prefs, cfg=cfg, count=resumed_count,
                          existing_work_id=int(r["atelier_work_id"]) if r["atelier_work_id"] else None)],
            title=str(r["title"] or ""), artist=str(r["artist"] or ""), album=str(r["album"] or ""),
            user_note=resumed_note, actor="owner", moment_text=moment_text if row_prefs["moment"] else "",
            moment_bucket=moment_bucket if row_prefs["moment"] else "", auto=resumed_auto, size=resumed_size,
            client_token=str(cast_plan.get("idea_token") or cast_plan.get("draw_token") or ""),
        )
        resumed += 1
    if resumed:
        log.info("song_art: 重启后接着画 %s 张", resumed)
    return resumed + story_recovered


async def wait_for(song_id: str, variant: str, timeout: float = 30.0) -> None:
    """给测试用：等这一首当前正在跑的后台任务结束。"""
    key = (song_id, variant)
    pending_tasks = [t for t in ([_TASKS.get(key)] + list(_EXTRA_TASKS.get(key, ()))) if t is not None and not t.done()]
    if pending_tasks:
        await asyncio.wait_for(asyncio.gather(*(asyncio.shield(t) for t in pending_tasks)), timeout=timeout)


async def _upload_song_art_gphotos(
    st: Any,
    *,
    image_id: int,
    raw: bytes,
    mime: str,
    title: str,
) -> int | None:
    """尽量把曲绘存进 Google Photos（经 gallery_runtime_adapter 双模调用）；没连或失败返回 None，由调用方兜底存本地。"""
    mirrored = await gallery_runtime_adapter.mirror_song_art_pooled(
        st,
        image_id=int(image_id),
        raw=raw,
        mime=mime,
        title=title,
        who=SONG_ART,
    )
    return int(mirrored["id"]) if mirrored and mirrored.get("id") else None


LYRIC_SIDE_SYSTEM = (
    "这张插画会铺满听歌界面当背景，要在左边或右边贴边放一竖栏歌词，约占画面四成宽、从上到下。"
    "看图：放哪一边压到人物（尤其是脸）和画面主体最少？两边都有人时选人少、脸少的一边；都没有人时选更空的一边。"
    "只回一个英文单词：left 或 right。"
)
_SIDE_GATE: asyncio.Semaphore | None = None


def _vision_jpeg(raw: bytes) -> bytes:
    with Image.open(io.BytesIO(raw)) as im:
        work = im.convert("RGB")
    work.thumbnail((640, 640))
    out = io.BytesIO()
    work.save(out, format="JPEG", quality=82)
    return out.getvalue()


_POST_FINISH_TASKS: set[asyncio.Task[Any]] = set()


async def wait_post_finish(timeout: float = 15.0) -> None:
    """等待后台异步收尾任务（判歌词侧边 + 传 Google Photos）跑完，主要供测试按需同步校验。"""
    pending = [t for t in list(_POST_FINISH_TASKS) if not t.done()]
    if pending:
        await asyncio.wait(pending, timeout=timeout)


async def locate_lyric_side(st: Any, raw: bytes) -> str:
    """看成图决定歌词一栏贴哪边（2026-11-28 用户选「全部侧边一栏式」）。
    2026-12-01 实测：gpt-6.2-sol 均 2.24s、仅吐 5 token 且 4/4 全对，远快于带思考链的 model_fast（7.69s/365 token），
    故沿用 song_art_model() + max_tokens=256 + 独立 purpose 后台异步执行。"""
    try:
        async with st.pool.acquire() as conn:
            cfg = await load_config(conn, st.sealer)
        if not cfg.ready:
            return ""
        data = base64.b64encode(await asyncio.to_thread(_vision_jpeg, raw)).decode()
        block = (
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}}
            if cfg.kind == "anthropic"
            else {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + data}}
        )
        side_model = cfg.song_art_model()
        llm = LLM(cfg, transport=getattr(st, "llm_transport", None), timeout=60, purpose=SIDE_PURPOSE, interactive=False)
        try:
            reply = await llm.chat(side_model, LYRIC_SIDE_SYSTEM,
                                   [{"role": "user", "content": [{"type": "text", "text": "歌词放哪边？"}, block]}],
                                   [], max_tokens=256)
        finally:
            await llm.aclose()
    except Exception:  # noqa: BLE001 — 判不出不挡出图，界面退回像素估计
        log.warning("song_art: 判断歌词贴哪边失败", exc_info=True)
        return ""
    found = re.fullmatch(r"\W*(left|right)\W*", reply.text.strip(), re.I)
    return found.group(1).lower() if found else ""


_SIDE_FAIL_UNTIL: dict[int, float] = {}
_SIDE_FAIL_COOLDOWN_SEC = 600.0


async def judge_lyric_side(st: Any, image_id: int, raw: bytes | None = None) -> str:
    """判一张曲绘的歌词贴哪边，记进 atelier_images.lyric_side。不给 raw 就读缩略图（640 边，够看）。"""
    global _SIDE_GATE
    _SIDE_GATE = _SIDE_GATE or asyncio.Semaphore(4)
    iid = int(image_id)
    async with _SIDE_GATE:
        if raw is None:
            async with st.pool.acquire() as conn:
                got = await atelier.image_bytes(conn, iid, thumb=True, state=st)
            if not got:
                return ""
            raw = got[0]
        side = await locate_lyric_side(st, raw)
    if side:
        _SIDE_FAIL_UNTIL.pop(iid, None)
        async with st.pool.acquire() as conn:
            await conn.execute("UPDATE atelier_images SET lyric_side = $2 WHERE id = $1", iid, side)
    else:
        now_m = time.monotonic()
        if len(_SIDE_FAIL_UNTIL) >= 512:
            for k in [k for k, exp in _SIDE_FAIL_UNTIL.items() if exp <= now_m]:
                _SIDE_FAIL_UNTIL.pop(k, None)
        _SIDE_FAIL_UNTIL[iid] = now_m + _SIDE_FAIL_COOLDOWN_SEC
    return side


def backfill_lyric_sides(st: Any, images: list[dict[str, Any]]) -> None:
    """列图时顺手补判还没判过的旧图（每次最多 4 张；失败过的图冷却 10 分钟避免轮询轰炸网关）。"""
    now_m = time.monotonic()
    todo = [
        int(im["image_id"]) for im in images
        if im.get("image_id") and not im.get("lyric_side")
        and now_m >= _SIDE_FAIL_UNTIL.get(int(im["image_id"]), 0.0)
    ][:4]
    for iid in todo:
        _spawn_task(st, ("lyric_side", str(iid)), judge_lyric_side(st, iid))


async def _post_finish_song_art(
    st: Any, *, song_id: str, variant: str, image_id: int, song_title: str, raw: bytes, mime: str,
) -> None:
    """成图已经先亮给前端并释放画桌并发槽之后，在后台并发完成「轻模型判歌词侧边」与「同步 Google Photos 并回收本地字节」。"""
    async def _do_side() -> None:
        try:
            side = await judge_lyric_side(st, image_id, raw)
            if side:
                _publish_song_art(song_id, variant)
        except Exception:  # noqa: BLE001
            log.warning("song_art: 后台判歌词侧边出错 image_id=%s", image_id, exc_info=True)

    async def _do_gphotos() -> None:
        try:
            gallery_media_id = await _upload_song_art_gphotos(
                st, image_id=image_id, raw=raw, mime=mime, title=atelier_title(song_title, variant),
            )
            if gallery_media_id is None:
                return
            async with st.pool.acquire() as conn:
                await conn.execute(
                    "UPDATE atelier_images SET image = NULL, blob_key = NULL, gallery_media_id = $2 WHERE id = $1",
                    image_id, gallery_media_id,
                )
                await conn.execute(
                    """UPDATE music_song_art
                          SET image = NULL, blob_key = NULL, gallery_media_id = $3
                        WHERE song_id = $1 AND variant = $2 AND atelier_image_id = $4""",
                    song_id, variant, gallery_media_id, image_id,
                )
        except Exception:  # noqa: BLE001
            log.warning("song_art: 后台同步 Google Photos 出错 image_id=%s", image_id, exc_info=True)

    await asyncio.gather(_do_side(), _do_gphotos(), return_exceptions=True)


async def on_atelier_job_finished(st: Any, *, version_id: int, image_id: int | None, error: str = "") -> None:
    """画桌队列画完一张 `image.song_art` 时回调：先立刻标记 ready 推 SSE 亮图并释放画手槽，
    判歌词侧边与上传 Google Photos 改为后台异步并发执行。"""
    if await music_art_story.on_atelier_job_finished(st, version_id=version_id, image_id=image_id, error=error):
        return
    async with st.pool.acquire() as conn:
        target = await conn.fetchrow(
            """SELECT song_id, variant, title, status FROM music_song_art
                WHERE atelier_work_id = (SELECT work_id FROM atelier_versions WHERE id=$1)
                ORDER BY created_at DESC LIMIT 1""",
            int(version_id),
        )
    if target is None:
        return
    song_id, variant = str(target["song_id"]), str(target["variant"])
    song_title = str(target["title"] or song_id)
    if error or not image_id:
        err_msg = _clip(error, 300) or "没画成"
        if target["status"] == "pending":
            await _mark_failed(st, song_id, variant, err_msg)
        else:
            _publish_song_art(song_id, variant, error=err_msg)
        return
    async with st.pool.acquire() as conn:
        img_row = await conn.fetchrow("SELECT image, blob_key, content_type FROM atelier_images WHERE id = $1", int(image_id))
        img_bytes = (
            await blobstore.read_or_fallback(
                img_row["blob_key"], img_row["image"], "atelier_images",
                sealer=getattr(st, "sealer", None),
                blob_dir=getattr(getattr(st, "settings", None), "blob_dir", None),
            )
            if img_row is not None else None
        )
        if img_row is None or img_bytes is None:
            if target["status"] == "pending" and _STORYBOARDING_COUNT.get((song_id, variant), 0) <= 0:
                await conn.execute(
                    """UPDATE music_song_art SET status = 'failed', error = '画桌里找不到生成的图'
                        WHERE song_id = $1 AND variant = $2 AND status IN ('pending', 'failed')""",
                    song_id, variant,
                )
            _publish_song_art(song_id, variant)
            return
        raw = nijika_drawings.shrink_if_needed(img_bytes)
        mime = str(img_row["content_type"] or "image/png")

        # 立刻标记 ready（零拷贝引用 atelier_images.id）并通知前端显示，不等判歌词与上传相册阻塞画手槽位
        async with conn.transaction():  # 标记完成与修图接管封面、隐藏原图一起生效
            await conn.execute(
                """UPDATE music_song_art
                      SET image = NULL, blob_key = NULL, content_type = $3, gallery_media_id = NULL,
                          status = 'ready', error = '', source = 'generated',
                          origin_song_id = '', atelier_image_id = $4, created_at = now()
                    WHERE song_id = $1 AND variant = $2
                      AND NOT (
                          status = 'ready' AND atelier_image_id IS NOT NULL
                          AND COALESCE((SELECT version_id FROM atelier_images WHERE id = music_song_art.atelier_image_id), 0) > $5
                      )""",
                song_id, variant, mime, int(image_id), int(version_id),
            )
            await promote_repaired_cover(conn, song_id=song_id, version_id=int(version_id), image_id=int(image_id))
    _publish_song_art(song_id, variant)
    try:
        task = asyncio.get_running_loop().create_task(
            _post_finish_song_art(
                st, song_id=song_id, variant=variant, image_id=int(image_id),
                song_title=song_title, raw=raw, mime=mime,
            )
        )
        _POST_FINISH_TASKS.add(task)
        task.add_done_callback(_POST_FINISH_TASKS.discard)
    except RuntimeError:
        await _post_finish_song_art(
            st, song_id=song_id, variant=variant, image_id=int(image_id),
            song_title=song_title, raw=raw, mime=mime,
        )


def _start_draws(
    st: Any, *, song_id: str, targets: list[dict[str, Any]], mode: str,
    allow_parallel: bool, client_token: str = "", **context: Any,
) -> None:
    draw_size = str(context.get("size") or SIZE)
    user_note = str(context.get("user_note") or "")
    for item in targets:
        _add_storyboarding(song_id, item["variant"], item["count"])
    if mode == "diff" and sum(item["count"] for item in targets) > 1:
        tickets = [
            _register_sb_ticket(
                song_id=song_id, variant=item["variant"], count=item["count"], note=user_note,
                task=None, client_token=client_token, size=draw_size,
            )
            for item in targets
        ]
        for tid, item in zip(tickets, targets):
            _SB_TICKETS[tid]["plan"] = item["prefs"].get("form_plan")
        task = _spawn_group(
            [(song_id, item["variant"]) for item in targets],
            _prepare_distinct_batch(
                st, song_id=song_id, targets=targets, client_token=client_token, tickets=tickets, **context,
            ),
        )
        for tid in tickets:
            if tid in _SB_TICKETS:
                _SB_TICKETS[tid]["task"] = task
        return
    for item in targets:
        variant, count = item["variant"], item["count"]
        tid = _register_sb_ticket(
            song_id=song_id, variant=variant, count=count, note=user_note,
            task=None, client_token=client_token, size=draw_size,
        )
        _SB_TICKETS[tid]["plan"] = item["prefs"].get("form_plan")
        spawned = _spawn_task(
            st, (song_id, variant),
            _prepare_and_enqueue(
                st, song_id=song_id, batch_mode=mode, _sb_hold=count, client_token=client_token,
                ticket=tid, **item, **context,
            ),
            allow_parallel=allow_parallel,
            ticket=tid,
        )
        if not spawned:
            _SB_TICKETS.pop(tid, None)
            _add_storyboarding(song_id, variant, -count)


async def consider(
    st: Any,
    *,
    song_id: str,
    title: str,
    artist: str,
    album: str,
    album_id: str,
    cover_id: str = "",
    redraw: bool = False,
    note: str = "",
    actor: str = "owner",
    auto: bool | str = False,
    subject_override: str | None = None,
    intent: object = None,
    style_override: str | None = None,
    style_fixed_override: str | None = None,
    album_reuse_override: bool | None = None,
    count: int = 1,
    batch_mode: str = "diff",
    size: str = SIZE,
) -> dict[str, Any]:
    """用户点了「曲绘」或「重画这一张」，或放到收藏的歌（auto）：命中缓存立刻返回，需要新画时立刻入队列并返回 wait。"""
    draw_size = resolve_art_size(size)
    n = max(1, min(int(count or 1), BATCH_MAX_TOTAL))
    mode = batch_mode if batch_mode in BATCH_MODES else "diff"
    redraw = not auto and (redraw or n > 1)
    async with st.pool.acquire() as conn:
        prefs = await read_prefs(conn, include_affinity=False)
        alb_pref = await get_album_art_prefs(conn, album_id) if album_id else {"style_key": "", "subject": ""}
        try:
            prefs = apply_single_draw_intent(prefs, alb_pref, None if auto else intent,
                                             subject_override, style_override, style_fixed_override, album_reuse_override)
            _resolve_form(prefs, None if auto else intent, specific=bool(subject_override))
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        # 自动请求：auto="all" 是「自动曲绘」开着时每首都画；auto=True / "favorite" 是收藏的歌自动画（自动曲绘开着也算）
        if auto == "all" and not prefs["auto_all"]:
            return {"ok": True, "mode": "off", "reason": "auto_off"}
        if auto and auto != "all" and not (prefs["auto_favorites"] or prefs["auto_all"]):
            return {"ok": True, "mode": "off", "reason": "auto_off"}
        if await _locked(conn):
            return {"ok": True, "mode": "hold", "reason": "locked", **{k: prefs[k] for k in ("subject", "style", "album_reuse")}}
    moment_text, moment_bucket = ("", "")
    if prefs["moment"]:
        # 先释放 PG 连接再发 Open-Meteo 天气外网请求，拿到后再短借连接占位
        moment_text, moment_bucket = await moment_now(getattr(st, "weather_transport", None))
    async with st.pool.acquire() as conn, conn.transaction():
        if await _locked(conn):
            return {"ok": True, "mode": "hold", "reason": "locked", **{k: prefs[k] for k in ("subject", "style", "album_reuse")}}
        await conn.execute("SELECT pg_advisory_xact_lock($1)", _LOCK_KEY)
        want_orient = size_orientation(draw_size)
        if prefs["subject"] == "cast":
            drawings = prefs["cast"] if prefs.get("draw_snapshot") else cast_drawings(prefs["cast"])
            cast = tuple(drawings)
            if len(cast) > 1 and not redraw:
                variants = [variant_of(key, prefs["style"], prefs["style_fixed"]) for key in cast]
                pending = await _pending_variants(conn, song_id, variants)
                if pending:
                    return {"ok": True, "mode": "wait", "reason": "pending", "variant": pending[0],
                            "song_id": song_id, "count": n, "batch_mode": mode}
                existing = await conn.fetchval(
                    f"""SELECT split_part(a.variant, '-', 1)
                          FROM music_song_art a
                          LEFT JOIN atelier_images ai ON ai.id = a.atelier_image_id
                         WHERE a.song_id = $1 AND a.status = 'ready'
                           AND split_part(a.variant, '-', 1) = ANY($2::text[])
                           AND {_orient_art_row_sql(want_orient, "a", "ai")}
                         ORDER BY a.created_at DESC LIMIT 1""",
                    song_id, list(cast),
                )
            else:
                existing = None
            picked = existing or (cast[0] if len(cast) == 1 else (await pick_subject_rotation(conn, cast))[0])
            prefs = dict(prefs, subject=picked, member_names=drawings[picked])
        variant = variant_of(prefs["subject"], prefs["style"], prefs["style_fixed"])
        effective_note = apply_outfit_to_note(note, default_outfit=prefs.get("default_outfit") or DEFAULT_OUTFIT, max_len=USER_NOTE_MAX)
        await forms.reserve(conn, prefs, song_id, n, mode, tickets=_SB_TICKETS.values())
        claim = await _claim(
            conn, st.sealer,
            song_id=song_id, variant=variant,
            title=title, artist=artist, album=album, album_id=album_id,
            album_reuse=bool(prefs["album_reuse"]), redraw=redraw, moment_bucket=moment_bucket,
            member_names=prefs.get("member_names"), cast_count=prefs["count"], cast_selection=prefs["cast"],
            batch_planning=mode == "diff" and n > 1, auto=bool(auto), size=draw_size,
            user_note=effective_note, draw_count=n, batch_mode=mode, idea=draw_plan_context(prefs, ""),
        )
    action = claim["action"]
    if action == "ready":
        return _art_body(
            song_id=song_id, variant=str(claim.get("variant") or variant), reason=claim["reason"], generated=False, prefs=prefs,
            atelier_work_id=claim.get("atelier_work_id"),
            atelier_image_id=claim.get("atelier_image_id"),
            starred=claim.get("starred"),
            stamp=claim.get("stamp") or "",
            orientation=want_orient,
        )
    if action in ("unconfigured", "unresolved"):
        return {"ok": False, "error": claim["error"]}
    if action == "generate":
        _start_draws(
            st, song_id=song_id, mode=mode, allow_parallel=bool(redraw),
            targets=[dict(variant=variant, prefs=prefs, cfg=claim["cfg"], count=n,
                          existing_work_id=claim.get("existing_work_id"))],
            title=title, artist=artist, album=album, user_note=effective_note, actor=actor,
            moment_text=moment_text, moment_bucket=moment_bucket, auto=bool(auto), size=draw_size,
        )
    return {"ok": True, "mode": "wait", "reason": "pending", "variant": variant, "song_id": song_id, "count": n, "batch_mode": mode}


async def consider_batch(
    st: Any,
    *,
    song_id: str,
    title: str,
    artist: str,
    album: str,
    album_id: str,
    cover_id: str = "",
    subjects: mcc.CastSelection | list[str] | None = None,
    idea_cast: object = None,
    intent: object = None,
    look_snapshot: object = None,
    styles: list[str] | None = None,
    style_pool: list[str] | None = None,
    outfit: str = "",
    count: int = 1,
    batch_mode: str = "diff",
    note: str = "",
    actor: str = "owner",
    auto: bool | str = False,
    client_token: str = "",
    size: str = SIZE,
) -> dict[str, Any]:
    """一次并行绘制多个版本组合（主体 × 画风）或同画风连抽多张（不同脑洞 / 同画面抽卡）。"""
    draw_size = resolve_art_size(size)
    clean_tok = str(client_token or "").strip()[:64]
    if clean_tok and clean_tok in _CANCELED_CLIENT_TOKENS:
        return {"ok": True, "mode": "canceled", "canceled": clean_tok, "song_id": song_id}
    try:
        n = int(count)
    except (TypeError, ValueError, OverflowError):
        return {"ok": False, "error": f"连抽张数要是 1 到 {BATCH_MAX_TOTAL} 的整数"}
    if isinstance(count, bool) or (isinstance(count, float) and n != count) or not 1 <= n <= BATCH_MAX_TOTAL:
        return {"ok": False, "error": f"连抽张数要是 1 到 {BATCH_MAX_TOTAL} 的整数"}
    mode = str(batch_mode or "diff").strip().lower()
    if mode not in BATCH_MODES:
        return {"ok": False, "error": "抽卡方式只能是 diff 或 same"}
    try:
        look = art_presets.normalize_look_snapshot(look_snapshot) if look_snapshot is not None else None
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if look is not None and auto:
        return {"ok": False, "error": "本次造型只用于手动创作"}

    async with st.pool.acquire() as conn:
        prefs = await read_prefs(conn, include_affinity=False)
        alb_pref = await get_album_art_prefs(conn, album_id) if album_id else {"style_key": "", "subject": ""}
        if await _locked(conn):
            return {"ok": True, "mode": "hold", "reason": "locked"}
    try:
        prefs, subjects, styles = apply_batch_draw_intent(prefs, alb_pref, subjects, styles, intent)
        _resolve_form(prefs, None if auto else intent, specific=idea_cast is not None or look is not None)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if look is not None:
        prefs["look_snapshot"] = look
    if intent is None and isinstance(style_pool, list):
        clean_sp = list(dict.fromkeys(str(x).strip() for x in style_pool if str(x).strip() in ALL_STYLE_CATALOG))
        if clean_sp:
            prefs = dict(prefs, style_pool=clean_sp, cast=cast_drawings(prefs["cast"]), draw_snapshot=True)

    if idea_cast is not None:
        try:
            cast_override = mcc.normalize_idea_cast(idea_cast)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if n != 1 or auto or len(styles or []) != 1:
            return {"ok": False, "error": "灵感玩法每次只画一张"}
        prefs = {**prefs, "cast": cast_override, "count": "all", "member_names": None, "idea_cast": cast_override}
        subjects = ["mix"] if len(cast_override) > 1 else cast_override
    explicit = [item.strip() for item in subjects if isinstance(item, str) and item.strip()] if isinstance(subjects, list) else []
    if isinstance(subjects, list) and len(explicit) != len(subjects):
        return {"ok": False, "error": "subjects 要填团键或角色名"}
    pick_subjs = list(dict.fromkeys(key for key in explicit if key in (*SUBJECT_MODES, "cast")))
    if not subjects:
        pick_subjs = [prefs["subject"]]
    try:
        raw_cast = subjects if isinstance(subjects, dict) else [key for key in explicit if key not in pick_subjs]
        fixed_cast = cast_override if idea_cast is not None and isinstance(subjects, dict) else cast_drawings(mcc.normalize_cast(raw_cast, strict=True))
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if not pick_subjs and not fixed_cast:
        return {"ok": False, "error": "至少选一个团、角色或模式"}

    raw_styles = [str(x).strip() for x in (styles or []) if str(x).strip()]
    style_specs: list[tuple[str, str]] = []
    if not raw_styles:
        style_specs.append((prefs["style"], prefs["style_fixed"]))
    else:
        for st_key in raw_styles:
            if st_key in ALL_STYLE_CATALOG:
                spec = ("preset", st_key)
            elif st_key in STYLES:
                spec = (st_key, prefs["style_fixed"])
            else:
                return {"ok": False, "error": f"不认识的画风：{st_key}"}
            if spec not in style_specs:
                style_specs.append(spec)

    moment_text, moment_bucket = ("", "")
    if prefs["moment"]:
        moment_text, moment_bucket = await moment_now(getattr(st, "weather_transport", None))

    started_variants: list[str] = []
    started_images = 0
    pending_variants: list[str] = []
    claimed: list[dict[str, Any]] = []
    unresolved_error = ""
    clean_note = apply_outfit_to_note(note, outfit=outfit, default_outfit=prefs.get("default_outfit") or DEFAULT_OUTFIT, max_len=USER_NOTE_MAX)
    async with st.pool.acquire() as conn, conn.transaction():
        if await _locked(conn):
            return {"ok": True, "mode": "hold", "reason": "locked"}
        await conn.execute("SELECT pg_advisory_xact_lock($1)", _LOCK_KEY)
        if clean_tok and await forms.duplicate(conn, song_id, clean_tok, _SB_TICKETS):
            return {"ok": True, "mode": "wait", "reason": "pending", "song_id": song_id,
                    "total": n, "started": 0, "count": n, "variants": [], "batch_mode": mode}
        drawings = prefs["cast"] if prefs.get("draw_snapshot") else cast_drawings(prefs["cast"])
        cast = tuple(drawings)
        spread = min(n if mode == "diff" else 1, len(cast))
        subject_counts: dict[str, int] = {}
        names_by_subject = {prefs["subject"]: prefs.get("member_names")}
        for subject in pick_subjs:
            if subject == "cast" and spread:
                rolled = await pick_subject_rotation(conn, cast, count=spread) if len(cast) > 1 else list(cast)
                for i, key in enumerate(rolled):
                    subject_counts.setdefault(key, n // spread + (i < n % spread))
                    names_by_subject[key] = drawings[key]
            else:
                subject_counts[DEFAULT_SUBJECT if subject == "cast" else subject] = n
        for key, names in fixed_cast.items():
            subject_counts[key] = n
            names_by_subject[key] = names

        targets = {
            variant_of(subj, sty, fixed): (subj, sty, fixed, num)
            for subj, num in subject_counts.items() for sty, fixed in style_specs
        }
        total = sum(num for _, _, _, num in targets.values())
        if total > BATCH_MAX_TOTAL:
            return {"ok": False, "error": f"一次最多同时画 {BATCH_MAX_TOTAL} 张（当前选中 {total} 张），先少勾几个组合或张数"}

        if auto:
            # 同一画风只要已有一组选角在画，就等它。检查和占位共用同一把锁。
            cast_by_style = [
                {variant_of(key, sty, fixed) for key in cast} for sty, fixed in style_specs
            ] if "cast" in pick_subjs else []
            pending_variants = await _pending_variants(conn, song_id, list(set(targets).union(*cast_by_style)))
            blocked = set(pending_variants)
            for variants in cast_by_style:
                if not blocked.isdisjoint(variants):
                    blocked.update(variants)
            for v in blocked:
                targets.pop(v, None)

        drawing_distinct_batch = mode == "diff" and sum(target[3] for target in targets.values()) > 1
        for v, (subj, sty, fixed, num) in targets.items():
            await forms.reserve(conn, prefs, song_id, num, mode, len(claimed) if mode == "same" else started_images,
                                tickets=_SB_TICKETS.values())
            claim = await _claim(
                conn, st.sealer,
                song_id=song_id, variant=v,
                title=title, artist=artist, album=album, album_id=album_id,
                album_reuse=False, redraw=True, moment_bucket=moment_bucket,
                member_names=names_by_subject.get(subj), cast_count=prefs["count"], cast_selection=prefs["cast"],
                batch_planning=drawing_distinct_batch, auto=bool(auto), size=draw_size,
                user_note=clean_note, draw_count=num, batch_mode=mode,
                idea=draw_plan_context(prefs, clean_tok),
            )
            if claim["action"] == "unresolved":
                unresolved_error = claim["error"]
                continue
            if claim["action"] == "unconfigured":
                return {"ok": False, "error": claim["error"]}
            claimed.append({
                "variant": v,
                "prefs": dict(prefs, subject=subj, member_names=names_by_subject.get(subj), style=sty, style_fixed=fixed),
                "cfg": claim["cfg"],
                "count": num,
                "existing_work_id": claim.get("existing_work_id"),
            })
            started_variants.append(v)
            started_images += num

    if unresolved_error and not claimed and not pending_variants:
        return {"ok": False, "error": unresolved_error}
    _start_draws(
        st, song_id=song_id, mode=mode, allow_parallel=True, client_token=clean_tok, targets=claimed,
        title=title, artist=artist, album=album, user_note=clean_note, actor=actor,
        moment_text=moment_text, moment_bucket=moment_bucket, auto=bool(auto), size=draw_size,
    )
    return {
        "ok": True, "mode": "wait", "reason": "pending",
        "song_id": song_id, "variants": started_variants + pending_variants,
        "total": total, "started": started_images, "count": n, "batch_mode": mode,
    }


async def active_job_count(conn: asyncpg.Connection, song_id: str, *, orientation: str = "") -> int:
    """这首歌当前还在构思或排队/生图中的曲绘张数（可选按 orientation 隔离横竖屏在途数）。"""
    orient = normalize_orientation(orientation)
    if not orient:
        queued_running = await conn.fetchval(
            """SELECT count(*)
                 FROM atelier_jobs j
                 JOIN atelier_versions v ON v.id = j.version_id
                 JOIN music_song_art a ON a.atelier_work_id = v.work_id
                WHERE a.song_id = $1 AND j.state IN ('queued', 'running')""",
            song_id,
        )
        mem_variants = [var for (sid, var), cnt in _STORYBOARDING_COUNT.items() if sid == song_id and cnt > 0]
        mem_total = sum(cnt for (sid, _), cnt in _STORYBOARDING_COUNT.items() if sid == song_id and cnt > 0)
        storyboarding = await conn.fetchval(
            """SELECT count(*)
                 FROM music_song_art a
                WHERE a.song_id = $1 AND a.status = 'pending'
                  AND a.created_at > now() - interval '15 minutes'
                  AND NOT (a.variant = ANY($2::text[]))
                  AND NOT EXISTS (
                      SELECT 1 FROM atelier_jobs j
                        JOIN atelier_versions v ON v.id = j.version_id
                       WHERE v.work_id = a.atelier_work_id AND j.state IN ('queued', 'running')
                  )""",
            song_id, mem_variants,
        )
        return int(queued_running or 0) + mem_total + int(storyboarding or 0)
    rows = await conn.fetch(
        """SELECT v.params AS version_params
             FROM atelier_jobs j
             JOIN atelier_versions v ON v.id = j.version_id
             JOIN music_song_art a ON a.atelier_work_id = v.work_id
            WHERE a.song_id = $1 AND j.state IN ('queued', 'running')""",
        song_id,
    )
    queued_match = sum(
        1 for r in rows
        if size_orientation((r["version_params"] if isinstance(r["version_params"], dict) else {}).get("size")) == orient
    )
    sb_tickets = [
        tk for tk in list(_SB_TICKETS.values())
        if tk.get("song_id") == song_id
        and not (tk.get("task") is not None and tk["task"].done())
        and (tk.get("orientation") or size_orientation(tk.get("size"))) == orient
    ]
    sb_match = sum(int(tk.get("count") or 1) for tk in sb_tickets)
    sb_variants = list({str(tk.get("variant") or "") for tk in sb_tickets if tk.get("variant")})
    pending_rows = await conn.fetch(
        """SELECT a.cast_plan
             FROM music_song_art a
            WHERE a.song_id = $1 AND a.status = 'pending'
              AND a.created_at > now() - interval '15 minutes'
              AND NOT (a.variant = ANY($2::text[]))
              AND NOT EXISTS (
                  SELECT 1 FROM atelier_jobs j
                    JOIN atelier_versions v ON v.id = j.version_id
                   WHERE v.work_id = a.atelier_work_id AND j.state IN ('queued', 'running')
              )""",
        song_id, sb_variants,
    )
    pending_match = sum(
        max(1, int((r["cast_plan"] if isinstance(r["cast_plan"], dict) else {}).get("draw_count") or 1))
        for r in pending_rows
        if size_orientation((r["cast_plan"] if isinstance(r["cast_plan"], dict) else {}).get("size")) == orient
    )
    return queued_match + sb_match + pending_match


def _clean_queue_note(raw: str) -> str:
    txt = str(raw or "").strip()
    if not txt or txt == "听歌时画的曲绘" or (txt.startswith("听歌时画的曲绘（") and txt.endswith("）")):
        return ""
    return _clip(txt, 60)


async def song_queue(
    conn: asyncpg.Connection,
    song_id: str,
    sealer: Sealer | None = None,
    *,
    orientation: str = "",
) -> list[dict[str, Any]]:
    """返回这首歌当前正在构思分镜或画桌排队/生图中的实时队列条目（支持按 orientation 隔离横竖屏队列）。"""
    orient = normalize_orientation(orientation)
    items: list[dict[str, Any]] = []
    for tid, tk in list(_SB_TICKETS.items()):
        if tk.get("song_id") != song_id:
            continue
        t = tk.get("task")
        if t is not None and t.done():
            _SB_TICKETS.pop(tid, None)
            continue
        tk_orient = tk.get("orientation") or size_orientation(tk.get("size"))
        if orient and tk_orient != orient:
            continue
        items.append({
            "id": tid,
            "client_token": tk.get("client_token") or "",
            "kind": "storyboarding",
            "song_id": song_id,
            "variant": tk["variant"],
            "label": _queue_label(tk["label"], tk.get("client_token") or ""),
            "count": tk["count"],
            "note": "" if str(tk.get("client_token") or "").startswith("opt-blind-idea-") else _clean_queue_note(tk.get("note") or ""),
            "state": "storyboarding",
            "orientation": tk_orient,
        })

    rows = await conn.fetch(
        """SELECT j.id AS job_id, j.state, j.note, j.client_token,
                  v.params AS version_params,
                  (SELECT a.variant FROM music_song_art a
                    WHERE a.song_id = $1 AND a.atelier_work_id = v.work_id
                    ORDER BY a.created_at DESC LIMIT 1) AS variant
             FROM atelier_jobs j
             JOIN atelier_versions v ON v.id = j.version_id
            WHERE j.state IN ('queued', 'running')
              AND EXISTS (
                  SELECT 1 FROM music_song_art a
                   WHERE a.song_id = $1 AND a.atelier_work_id = v.work_id
              )
            ORDER BY j.created_at ASC, j.id ASC""",
        song_id,
    )
    for r in rows:
        vparams = r["version_params"] if isinstance(r["version_params"], dict) else {}
        job_orient = size_orientation(vparams.get("size"))
        if orient and job_orient != orient:
            continue
        var = str(r["variant"] or "")
        raw_note = str(r["note"] or "").strip()
        if raw_note and sealer is not None:
            raw_note = sealer.open(raw_note).strip()
        elif raw_note.startswith("enc:"):
            raw_note = ""
        clean_note = _clean_queue_note(raw_note)
        items.append({
            "id": f"job-{int(r['job_id'])}",
            "job_id": int(r["job_id"]),
            "kind": "atelier",
            "song_id": song_id,
            "variant": var,
            "form_label": forms.label(vparams),
            "label": _queue_label(_display_label_for_variant_and_style(var, extract_version_style_key(r["version_params"])), r["client_token"]),
            "count": 1,
            "note": "" if str(r["client_token"] or "").startswith("opt-blind-idea-") else clean_note,
            "state": str(r["state"]),
            "orientation": job_orient,
        })
    return items


async def cancel_song_art_queue_item(st: Any, item_id: str) -> dict[str, Any]:
    """按队列条目编号（opt-<n> 乐观令牌、sb-<n> 分镜任务，或 job-<n> 画桌队列任务）取消单条曲绘任务并清理空壳作品。"""
    raw = str(item_id or "").strip()
    if raw.startswith("opt-"):
        _mark_client_token_canceled(raw)
        matched = [tk for tk in _SB_TICKETS.values() if tk["client_token"] == raw]
        tasks = {tk["task"] for tk in matched}
        for task in tasks:
            if task is not None and not task.done():
                task.cancel(_USER_CANCEL)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        async with st.pool.acquire() as conn:
            jobs = await conn.fetch("SELECT id FROM atelier_jobs WHERE client_token=$1 AND state IN ('queued','running')", raw)
        for job in jobs:
            await cancel_song_art_queue_item(st, f"job-{job['id']}")
        return {"ok": True, "canceled": raw, "song_id": matched[0]["song_id"] if matched else ""}

    if raw.startswith("sb-"):
        tk = _SB_TICKETS.get(raw)
        if tk is None:
            return {"ok": True, "canceled": raw, "already_done": True}
        task = tk["task"]
        if any(key != raw and other["task"] is task for key, other in _SB_TICKETS.items()):
            _SB_TICKETS.pop(raw)
            _add_storyboarding(tk["song_id"], tk["variant"], -tk["count"])
            await _cleanup_canceled_pending(st, tk["song_id"], tk["variant"])
            return {"ok": True, "canceled": raw, "song_id": tk["song_id"]}
        if task is not None and not task.done():
            task.cancel(_USER_CANCEL)
            await asyncio.sleep(0)
        return {"ok": True, "canceled": raw, "song_id": tk["song_id"]}

    jid_str = raw[4:] if raw.startswith("job-") else raw
    if not jid_str.isdigit():
        return {"ok": False, "error": "队列编号不对"}
    jid = int(jid_str)
    async with st.pool.acquire() as conn:
        meta = await conn.fetchrow(
            """SELECT a.song_id, a.variant, v.work_id
                 FROM atelier_jobs j
                 JOIN atelier_versions v ON v.id = j.version_id
                 JOIN music_song_art a ON a.atelier_work_id = v.work_id
                WHERE j.id = $1
                ORDER BY a.created_at DESC LIMIT 1""",
            jid,
        )
        if meta is None:
            return {"ok": False, "error": "找不到这条曲绘任务"}
        sid, var = str(meta["song_id"]), str(meta["variant"])
        try:
            canceled = await atelier.cancel(conn, jid, sealer=getattr(st, "sealer", None))
        except atelier.AtelierError:
            return {"ok": True, "canceled": f"job-{jid}", "song_id": sid, "already_done": True}
    if canceled["in_flight"]:
        return {"ok": True, "canceled": f"job-{jid}", "song_id": sid}
    await _cleanup_canceled_pending(st, sid, var)
    return {"ok": True, "canceled": f"job-{jid}", "song_id": sid}


async def get_song_cover_id(
    conn: asyncpg.Connection,
    song_id: str,
    *,
    orientation: str = "landscape",
) -> int | None:
    """读取用户为这首歌钦定锁定的默认主封面 image_id（横竖屏各自独立；被归档或朝向不符视作未锁定）。"""
    orient = normalize_orientation(orientation) or "landscape"
    if orient == "portrait":
        row = await conn.fetchrow(
            """SELECT p.portrait_cover_image_id AS cid, i.width, i.height
                 FROM music_song_art_song_prefs p
                 JOIN atelier_images i ON i.id = p.portrait_cover_image_id
                WHERE p.song_id = $1 AND i.archived_at IS NULL""",
            song_id,
        )
        if row and row["cid"] and art_orientation(row["width"], row["height"]) == "portrait":
            return int(row["cid"])
        return None
    row = await conn.fetchrow(
        """SELECT p.cover_image_id AS cid, i.width, i.height
             FROM music_song_art_song_prefs p
             JOIN atelier_images i ON i.id = p.cover_image_id
            WHERE p.song_id = $1 AND i.archived_at IS NULL""",
        song_id,
    )
    if row and row["cid"] and art_orientation(row["width"], row["height"]) == "landscape":
        return int(row["cid"])
    return None


async def count_archived_images(conn: asyncpg.Connection, song_id: str, *, orientation: str = "") -> int:
    """这首歌被归档隐藏的曲绘张数（支持按 orientation 隔离横竖屏计数）。"""
    orient = normalize_orientation(orientation)
    orient_cond = (
        " AND i.height > i.width" if orient == "portrait"
        else (" AND COALESCE(i.height, 1024) <= COALESCE(i.width, 1536)" if orient == "landscape" else "")
    )
    val = await conn.fetchval(
        f"""SELECT count(DISTINCT i.id)
              FROM music_song_art a
              JOIN atelier_versions v ON v.work_id = a.atelier_work_id
              JOIN atelier_images i ON i.version_id = v.id AND i.role = 'result'
             WHERE a.song_id = $1 AND a.atelier_work_id IS NOT NULL AND i.archived_at IS NOT NULL{orient_cond}""",
        song_id,
    )
    return int(val or 0)


async def reconcile_work_song_art(
    conn: asyncpg.Connection,
    work_id: int,
    *,
    purge_if_empty: bool = False,
) -> list[tuple[str, str]]:
    """统一对齐一个曲绘作品的活跃封面与 music_song_art 状态（归档、恢复与彻底删除共用同一真源）。"""
    await conn.execute("SELECT id FROM atelier_works WHERE id = $1 FOR UPDATE", int(work_id))
    art_rows = await conn.fetch(
        "SELECT song_id, variant, status FROM music_song_art WHERE atelier_work_id = $1 FOR UPDATE",
        int(work_id),
    )
    affected = [(str(r["song_id"]), str(r["variant"])) for r in art_rows]
    in_flight_sb = any(
        r["status"] == "pending" or _STORYBOARDING_COUNT.get((str(r["song_id"]), str(r["variant"])), 0) > 0
        for r in art_rows
    )
    latest = await conn.fetchrow(
        """SELECT i.id, i.content_type, i.gallery_media_id
             FROM atelier_images i
             JOIN atelier_versions v ON v.id = i.version_id
            WHERE v.work_id = $1 AND i.role = 'result' AND i.archived_at IS NULL
            ORDER BY i.created_at DESC, i.id DESC
            LIMIT 1""",
        int(work_id),
    )
    open_jobs = await conn.fetchval(
        """SELECT count(*) FROM atelier_jobs j
             JOIN atelier_versions v ON v.id = j.version_id
            WHERE v.work_id = $1 AND j.state IN ('queued', 'running')""",
        int(work_id),
    )
    if latest is not None:
        new_iid = int(latest["id"])
        await conn.execute("UPDATE atelier_works SET cover_id = $2, updated_at = now() WHERE id = $1", int(work_id), new_iid)
        await conn.execute(
            """UPDATE music_song_art
                  SET status = 'ready', error = '', image = NULL, blob_key = NULL,
                      atelier_image_id = $2, content_type = $3, gallery_media_id = $4
                WHERE atelier_work_id = $1""",
            int(work_id), new_iid, str(latest["content_type"] or "image/png"), latest["gallery_media_id"],
        )
        return affected

    if open_jobs or in_flight_sb:
        await conn.execute("UPDATE atelier_works SET cover_id = NULL, updated_at = now() WHERE id = $1", int(work_id))
        await conn.execute(
            """UPDATE music_song_art
                  SET status = 'pending', error = '', image = NULL, blob_key = NULL,
                      atelier_image_id = NULL, gallery_media_id = NULL
                WHERE atelier_work_id = $1""",
            int(work_id),
        )
        return affected

    total_results = await conn.fetchval(
        """SELECT count(*) FROM atelier_images i
             JOIN atelier_versions v ON v.id = i.version_id
            WHERE v.work_id = $1 AND i.role = 'result'""",
        int(work_id),
    )
    if purge_if_empty and not total_results and not await conn.fetchval(
        """SELECT EXISTS (SELECT 1 FROM atelier_jobs j JOIN atelier_versions v ON v.id=j.version_id
                           WHERE v.work_id=$1 AND j.request_started_at IS NOT NULL)""", work_id,
    ):
        for sid, var in affected:
            await conn.execute(
                "DELETE FROM music_song_art WHERE source = 'album' AND origin_song_id = $1 AND variant = $2",
                sid, var,
            )
        await conn.execute("DELETE FROM music_song_art WHERE atelier_work_id = $1", int(work_id))
        await conn.execute("DELETE FROM atelier_works WHERE id = $1", int(work_id))
    else:
        await conn.execute("UPDATE atelier_works SET cover_id = NULL, updated_at = now() WHERE id = $1", int(work_id))
        await conn.execute(
            """UPDATE music_song_art
                  SET image = NULL, blob_key = NULL, atelier_image_id = NULL, gallery_media_id = NULL
                WHERE atelier_work_id = $1""",
            int(work_id),
        )
    return affected


async def set_song_cover(
    conn: asyncpg.Connection,
    song_id: str,
    image_id: int | None,
    *,
    allow_bind: bool = False,
    title: str = "",
    artist: str = "",
    album: str = "",
    album_id: str = "",
    orientation: str = "",
) -> int | None:
    """钦定或清除这首歌的默认主封面（按图片真实横竖朝向分别写入 cover_image_id 或 portrait_cover_image_id，互不覆盖）。"""
    if not image_id:
        orient = normalize_orientation(orientation) or "landscape"
        col = "portrait_cover_image_id" if orient == "portrait" else "cover_image_id"
        await conn.execute(
            f"""INSERT INTO music_song_art_song_prefs (song_id, {col}, updated_at)
                VALUES ($1, NULL, now())
                ON CONFLICT (song_id) DO UPDATE SET {col} = NULL, updated_at = now()""",
            song_id,
        )
        _publish_song_art(song_id, "")
        return None
    iid = int(image_id)
    t, a, al, al_id = _clip(title, 120), _clip(artist, 120), _clip(album, 120), _clip(album_id, 96)
    owned = await conn.fetchrow(
        """SELECT i.id, i.width, i.height, i.archived_at, v.work_id, w.author, a.variant
             FROM music_song_art a
             JOIN atelier_versions v ON (v.work_id = a.atelier_work_id OR v.id = (SELECT version_id FROM atelier_images WHERE id = $2))
             JOIN atelier_works w ON w.id = v.work_id
             JOIN atelier_images i ON i.version_id = v.id AND i.role = 'result'
            WHERE a.song_id = $1 AND i.id = $2
              AND (v.work_id = a.atelier_work_id OR i.id = a.atelier_image_id)
            LIMIT 1""",
        song_id, iid,
    )
    if owned:
        col = "portrait_cover_image_id" if art_orientation(owned["width"], owned["height"]) == "portrait" else "cover_image_id"
        async with conn.transaction():
            if owned["archived_at"] is not None:
                await conn.execute("UPDATE atelier_images SET archived_at = NULL WHERE id = $1", iid)
                if owned["author"] == SONG_ART:
                    await reconcile_work_song_art(conn, int(owned["work_id"]), purge_if_empty=False)
            if t or a or al or al_id:
                await conn.execute(
                    """UPDATE music_song_art
                          SET title = CASE WHEN $3 <> '' AND title = '' THEN $3 ELSE title END,
                              artist = CASE WHEN $4 <> '' AND artist = '' THEN $4 ELSE artist END,
                              album = CASE WHEN $5 <> '' AND album = '' THEN $5 ELSE album END,
                              album_id = CASE WHEN $6 <> '' AND album_id = '' THEN $6 ELSE album_id END
                        WHERE song_id = $1 AND atelier_image_id = $2""",
                    song_id, iid, t, a, al, al_id,
                )
            await conn.execute(
                f"""INSERT INTO music_song_art_song_prefs (song_id, {col}, updated_at)
                    VALUES ($1, $2, now())
                    ON CONFLICT (song_id) DO UPDATE SET {col} = EXCLUDED.{col}, updated_at = now()""",
                song_id, iid,
            )
        _publish_song_art(song_id, str(owned["variant"] or ""))
        return iid

    if not allow_bind:
        raise ValueError("这张图不属于这首歌的曲绘")

    target = await conn.fetchrow(
        """SELECT i.id, i.width, i.height, i.archived_at, i.content_type, i.gallery_media_id, v.work_id, w.author,
                  (i.image IS NOT NULL OR i.blob_key IS NOT NULL OR i.gallery_media_id IS NOT NULL) AS has_bytes
             FROM atelier_images i
             JOIN atelier_versions v ON v.id = i.version_id
             JOIN atelier_works w ON w.id = v.work_id
            WHERE i.id = $1 AND i.role = 'result'""",
        iid,
    )
    if target is None or not target["has_bytes"]:
        raise ValueError("画桌里找不到这张成图")
    col = "portrait_cover_image_id" if art_orientation(target["width"], target["height"]) == "portrait" else "cover_image_id"
    if not (t and a and al):
        prev = await conn.fetchrow(
            "SELECT title, artist, album, album_id FROM music_song_art WHERE song_id = $1 ORDER BY created_at DESC LIMIT 1",
            song_id,
        )
        if prev:
            t = t or _clip(prev["title"], 120)
            a = a or _clip(prev["artist"], 120)
            al = al or _clip(prev["album"], 120)
            al_id = al_id or _clip(prev["album_id"], 96)
    bvar = bound_variant(iid)
    async with conn.transaction():
        if target["archived_at"] is not None:
            await conn.execute("UPDATE atelier_images SET archived_at = NULL WHERE id = $1", iid)
            if target["author"] == SONG_ART:
                await reconcile_work_song_art(conn, int(target["work_id"]), purge_if_empty=False)
        await conn.execute(
            """INSERT INTO music_song_art
               (song_id, variant, album_id, title, artist, album, content_type, prompt, source, origin_song_id,
                status, error, atelier_work_id, atelier_image_id, gallery_media_id)
               VALUES ($1, $2, $3, $4, $5, $6, $7, '', 'generated', '', 'ready', '', NULL, $8, $9)
               ON CONFLICT (song_id, variant) DO UPDATE SET
                 album_id = CASE WHEN EXCLUDED.album_id <> '' THEN EXCLUDED.album_id ELSE music_song_art.album_id END,
                 title = CASE WHEN EXCLUDED.title <> '' THEN EXCLUDED.title ELSE music_song_art.title END,
                 artist = CASE WHEN EXCLUDED.artist <> '' THEN EXCLUDED.artist ELSE music_song_art.artist END,
                 album = CASE WHEN EXCLUDED.album <> '' THEN EXCLUDED.album ELSE music_song_art.album END,
                 content_type = EXCLUDED.content_type,
                 source = 'generated',
                 origin_song_id = '',
                 status = 'ready',
                 error = '',
                 image = NULL,
                 blob_key = NULL,
                 atelier_work_id = NULL,
                 atelier_image_id = EXCLUDED.atelier_image_id,
                 gallery_media_id = EXCLUDED.gallery_media_id,
                 created_at = now()""",
            song_id, bvar, al_id, t, a, al, str(target["content_type"] or "image/png"), iid, target["gallery_media_id"],
        )
        await conn.execute(
            f"""INSERT INTO music_song_art_song_prefs (song_id, {col}, updated_at)
                VALUES ($1, $2, now())
                ON CONFLICT (song_id) DO UPDATE SET {col} = EXCLUDED.{col}, updated_at = now()""",
            song_id, iid,
        )
    _publish_song_art(song_id, bvar)
    return iid


async def song_images(
    conn: asyncpg.Connection,
    sealer: Sealer,
    song_id: str,
    limit: int | None = None,
    *,
    include_archived: bool = False,
    orientation: str = "",
) -> list[dict[str, Any]]:
    """一首歌画过的曲绘（按朝向各自对齐主封面置顶，其余新的在前；传 orientation 时严格隔离横屏/竖屏）。"""
    del sealer
    orient = normalize_orientation(orientation)
    land_cover_id = await get_song_cover_id(conn, song_id, orientation="landscape")
    port_cover_id = await get_song_cover_id(conn, song_id, orientation="portrait")
    rows = await conn.fetch(
        """SELECT DISTINCT ON (i.id)
                  i.id, i.width, i.height, i.created_at, i.starred_at, i.archived_at, i.rating, i.defect_tags, i.taste_tags, i.lyric_side,
                  v.work_id, v.params AS version_params,
                  a.variant, a.title AS song_title, a.artist AS song_artist
             FROM music_song_art a
             JOIN atelier_images i ON i.role = 'result'
             JOIN atelier_versions v ON v.id = i.version_id
            WHERE a.song_id = $1
              AND (v.work_id = a.atelier_work_id OR i.id = a.atelier_image_id)
              AND ($2::boolean OR i.archived_at IS NULL)
            ORDER BY i.id, a.created_at DESC""",
        song_id, bool(include_archived),
    )
    out = []
    for r in rows:
        w = int(r["width"] or 1536)
        h = int(r["height"] or 1024)
        img_orient = art_orientation(w, h)
        if orient and img_orient != orient:
            continue
        target_cov = port_cover_id if img_orient == "portrait" else land_cover_id
        out.append(_format_song_art_image_row(r, target_cov=target_cov))
    out.sort(key=lambda x: (1 if x["is_cover"] else 0, x["created_at"], x["image_id"]), reverse=True)
    return out if limit is None else out[:max(1, int(limit))]


async def album_ambient_art(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    song_id: str,
    album_id: str,
    orientation: str | None = None,
) -> dict[str, dict[str, Any] | None]:
    """当某首歌暂无对应朝向的自有曲绘时，零延迟回退同专辑其他歌曲最高优先级曲绘作氛围背景。"""
    del sealer
    out: dict[str, dict[str, Any] | None] = {"portrait": None, "landscape": None}
    if not album_id:
        return out
    targets = [orientation] if orientation in ("portrait", "landscape") else ["portrait", "landscape"]
    for want in targets:
        r = await conn.fetchrow(
            f"""SELECT i.id, i.width, i.height, i.created_at, i.starred_at, i.archived_at, i.rating, i.lyric_side,
                       v.work_id, v.params AS version_params,
                       a.variant, a.title AS song_title, a.artist AS song_artist, a.song_id AS source_song_id
                  FROM music_song_art a
                  JOIN atelier_images i ON i.role = 'result'
                  JOIN atelier_versions v ON v.id = i.version_id
                 WHERE a.album_id = $1
                   AND a.song_id <> $2
                   AND a.status = 'ready'
                   AND (v.work_id = a.atelier_work_id OR i.id = a.atelier_image_id)
                   AND i.archived_at IS NULL
                   AND {_orient_img_sql(want)}
                 ORDER BY (i.starred_at IS NOT NULL) DESC, COALESCE(i.rating, 0) DESC, i.created_at DESC, i.id DESC
                 LIMIT 1""",
            album_id, song_id,
        )
        if r is not None:
            formatted = _format_song_art_image_row(r, target_cov=None)
            formatted["source_song_id"] = str(r["source_song_id"])
            formatted["source_song_title"] = str(r["song_title"] or "")
            formatted["is_album_ambient"] = True
            out[want] = formatted
    return out


async def starred_song_arts(conn: asyncpg.Connection, sealer: Sealer, *, limit: int = 60) -> dict[str, Any]:
    """所有已点赞收藏的曲绘（含歌曲信息、画风变体与完整五段提示词），供用户与虹夏复盘审美偏好。"""
    n = max(1, min(int(limit or 60), 200))
    rows = await conn.fetch(
        """SELECT i.id AS image_id, i.version_id, i.model, i.starred_at, i.created_at,
                  v.work_id, v.segments,
                  w.title AS work_title,
                  m.song_id, m.variant, m.title AS song_title, m.artist, m.album, m.board
             FROM atelier_images i
             JOIN atelier_versions v ON v.id = i.version_id
             JOIN atelier_works w ON w.id = v.work_id
             LEFT JOIN LATERAL (
                  SELECT song_id, variant, title, artist, album, board
                    FROM music_song_art
                   WHERE atelier_work_id = w.id OR atelier_image_id = i.id
                   ORDER BY (COALESCE(source, '') <> 'album') DESC, (atelier_image_id = i.id) DESC, created_at ASC
                   LIMIT 1
             ) m ON true
            WHERE (w.author = $1 OR m.song_id IS NOT NULL) AND w.archived_at IS NULL
              AND i.role = 'result' AND i.starred_at IS NOT NULL AND i.archived_at IS NULL
            ORDER BY i.starred_at DESC, i.id DESC
            LIMIT $2""",
        SONG_ART, n,
    )
    items: list[dict[str, Any]] = []
    by_subject: dict[str, int] = {}
    by_style: dict[str, int] = {}
    by_variant: dict[str, int] = {}
    for r in rows:
        segs: dict[str, str] = {}
        if r["segments"]:
            try:
                segs = atelier.normalize_segments(json.loads(sealer.open(r["segments"])))
            except Exception:  # noqa: BLE001
                segs = {}
        summary = ""
        if r["board"]:
            try:
                summary = str(json.loads(sealer.open(r["board"])).get("summary") or "")
            except Exception:  # noqa: BLE001
                summary = ""
        variant = str(r["variant"] or "")
        label = variant_label(variant) if variant else ""
        if variant:
            by_variant[label or variant] = by_variant.get(label or variant, 0) + 1
            subj, _, rest = variant.partition("-")
            mode, _, fixed = rest.partition(".")
            if sk := subject_label(subj):
                by_subject[sk] = by_subject.get(sk, 0) + 1
            if mode in STYLE_NAMES:
                st_label = ALL_STYLE_CATALOG.get(fixed or "film", ("",))[0] if mode == "preset" else STYLE_NAMES[mode]
                if st_label:
                    by_style[st_label] = by_style.get(st_label, 0) + 1
        work_title = sealer.open(r["work_title"]) if r["work_title"] else ""
        items.append({
            "image_id": int(r["image_id"]),
            "work_id": int(r["work_id"]),
            "version_id": int(r["version_id"]),
            "url": atelier.image_url(int(r["image_id"])),
            "thumb_url": atelier.image_url(int(r["image_id"]), thumb=True),
            "starred_at": r["starred_at"].isoformat() if r["starred_at"] else "",
            "created_at": r["created_at"].isoformat() if r["created_at"] else "",
            "song_id": str(r["song_id"] or ""),
            "title": str(r["song_title"] or work_title),
            "artist": str(r["artist"] or ""),
            "album": str(r["album"] or ""),
            "variant": variant,
            "label": label,
            "model": str(r["model"] or ""),
            "summary": summary,
            "segments": segs,
        })
    cover_cnt = await conn.fetchval(
        """SELECT count(*) FROM music_song_art_song_prefs p
             JOIN atelier_images i ON i.id = p.cover_image_id
            WHERE i.archived_at IS NULL"""
    )
    artist_decks = await conn.fetch(
        """SELECT artist_name, character_name, locked_ref_image_ids
             FROM music_song_art_artist_prefs
            WHERE character_name <> '' OR locked_ref_image_ids <> '{}'
            ORDER BY updated_at DESC LIMIT 20"""
    )
    album_series = await conn.fetch(
        """SELECT album_id, album_name, artist_name, style_key, subject
             FROM music_song_art_album_prefs
            WHERE style_key <> '' OR subject <> ''
            ORDER BY updated_at DESC LIMIT 20"""
    )
    return {
        "ok": True,
        "total": len(items),
        "items": items,
        "breakdown": {
            "by_subject": by_subject,
            "by_style": by_style,
            "by_variant": by_variant,
        },
        "pinned_covers_count": int(cover_cnt or 0),
        "style_stats": await art_taste.all_style_stats(conn, sealer),
        "locked_artist_decks": [
            {
                "artist": str(r["artist_name"] or ""),
                "character_name": str(r["character_name"] or ""),
                "has_ref_image": bool(r["locked_ref_image_ids"]),
            }
            for r in artist_decks
        ],
        "album_series": [
            {
                "album_id": str(r["album_id"]),
                "album": str(r["album_name"] or ""),
                "artist": str(r["artist_name"] or ""),
                "style_key": str(r["style_key"] or ""),
                "style_label": ALL_STYLE_CATALOG.get(str(r["style_key"] or ""), ("",))[0],
                "subject": str(r["subject"] or ""),
            }
            for r in album_series
        ],
    }


async def status_of(
    conn: asyncpg.Connection,
    song_id: str,
    variant: str,
    *,
    orientation: str = "",
) -> dict[str, Any]:
    """查询某一首某个设置的生成进度或结果（供前端轮询，只读；传 orientation 时严格隔离横竖屏成图）。"""
    orient = normalize_orientation(orientation)
    prefs = await read_prefs(conn, include_affinity=False, orientation=orient)
    row = await conn.fetchrow(
        """SELECT m.status, m.source, m.origin_song_id, m.error, m.atelier_work_id, m.atelier_image_id, m.created_at,
                  ai.width AS img_width, ai.height AS img_height,
                  (CASE WHEN m.atelier_image_id IS NOT NULL THEN (ai.id IS NOT NULL AND ai.archived_at IS NULL)
                        ELSE (m.image IS NOT NULL OR m.blob_key IS NOT NULL OR m.gallery_media_id IS NOT NULL) END) AS has_image
             FROM music_song_art m
             LEFT JOIN atelier_images ai ON ai.id = m.atelier_image_id
            WHERE m.song_id = $1 AND m.variant = $2""",
        song_id, variant,
    )
    if row is None:
        return {"ok": True, "mode": "none", "variant": variant}
    if row["status"] == "pending":
        stage = "queued" if row["atelier_work_id"] else "storyboarding"
        return {"ok": True, "mode": "wait", "reason": "pending", "stage": stage, "variant": variant, "song_id": song_id}
    if row["status"] == "failed":
        return {"ok": False, "mode": "failed", "error": row["error"] or "没画成，再点一次试试", "variant": variant}
    has_image = bool(row["has_image"])
    row_orient = art_orientation(row["img_width"], row["img_height"]) if (row["atelier_image_id"] is not None and row["img_width"] and row["img_height"]) else "landscape"
    if has_image and orient and row_orient != orient:
        has_image = False
    orig_ok = False
    orig_orient = "landscape"
    if row["status"] == "ready" and row["source"] == "album" and row["origin_song_id"]:
        orig_row = await conn.fetchrow(
            """SELECT o.atelier_image_id, ai.width, ai.height, ai.archived_at,
                      (o.image IS NOT NULL OR o.blob_key IS NOT NULL OR o.gallery_media_id IS NOT NULL) AS has_raw
                 FROM music_song_art o
                 LEFT JOIN atelier_images ai ON ai.id = o.atelier_image_id
                WHERE o.song_id = $1 AND o.variant = $2 AND o.status = 'ready'""",
            str(row["origin_song_id"]), variant,
        )
        if orig_row is not None:
            if orig_row["atelier_image_id"] is not None:
                orig_orient = art_orientation(orig_row["width"], orig_row["height"])
                orig_ok = orig_row["archived_at"] is None and (not orient or orig_orient == orient)
            else:
                orig_orient = "landscape"
                orig_ok = bool(orig_row["has_raw"]) and (not orient or orient == "landscape")
    if row["status"] == "ready" and (has_image or orig_ok):
        stamp = str(int(row["created_at"].timestamp())) if row["created_at"] else ""
        iid, wid, starred = await _resolve_image_star(
            conn,
            image_id=row["atelier_image_id"],
            origin_song_id=str(row["origin_song_id"] or "") if row["source"] == "album" else "",
            variant=variant,
        )
        return _art_body(
            song_id=song_id, variant=variant,
            reason="album" if row["source"] == "album" else "cached",
            generated=row["source"] == "generated", prefs=prefs,
            atelier_work_id=int(row["atelier_work_id"]) if row["atelier_work_id"] else wid,
            atelier_image_id=iid,
            starred=starred,
            stamp=stamp,
            orientation=orig_orient if row["source"] == "album" else row_orient,
        )
    if row["status"] == "ready" and orient and row["atelier_work_id"] is not None:
        alt = await conn.fetchrow(
            f"""SELECT i.id, v.work_id, i.starred_at, i.created_at
                  FROM atelier_images i
                  JOIN atelier_versions v ON v.id = i.version_id
                 WHERE v.work_id = $1 AND i.role = 'result' AND i.archived_at IS NULL AND {_orient_img_sql(orient)}
                 ORDER BY i.created_at DESC, i.id DESC LIMIT 1""",
            int(row["atelier_work_id"]),
        )
        if alt is not None:
            stamp = str(int(alt["created_at"].timestamp())) if alt["created_at"] else ""
            return _art_body(
                song_id=song_id, variant=variant,
                reason="cached", generated=True, prefs=prefs,
                atelier_work_id=int(alt["work_id"]),
                atelier_image_id=int(alt["id"]),
                starred=alt["starred_at"] is not None,
                stamp=stamp,
                orientation=orient,
            )
    return {"ok": True, "mode": "none", "variant": variant}


# ---------- 旧图回填进画桌（兼容升级） ----------

async def link_to_atelier(conn: asyncpg.Connection, sealer: Sealer, song_id: str, variant: str, *, actor: str = SONG_ART) -> int | None:
    """把以前画过、还没并进画桌的曲绘并进画桌。已经并过、同专辑共用的、还没画好的都不动。"""
    row = await conn.fetchrow(
        """SELECT song_id, variant, title, prompt, image, blob_key, created_at, atelier_image_id, atelier_work_id FROM music_song_art
            WHERE song_id = $1 AND variant = $2 AND status = 'ready' AND source = 'generated'
              AND (image IS NOT NULL OR blob_key IS NOT NULL)""",
        song_id, variant,
    )
    if row is None:
        return None
    if row["atelier_image_id"]:
        if not row["atelier_work_id"] and not str(variant).startswith(BOUND_PREFIX):
            await conn.execute(
                """UPDATE music_song_art m
                      SET atelier_work_id = v.work_id
                     FROM atelier_images i JOIN atelier_versions v ON v.id = i.version_id
                    WHERE i.id = $3 AND m.song_id = $1 AND m.variant = $2""",
                song_id, variant, int(row["atelier_image_id"]),
            )
        return int(row["atelier_image_id"])
    prompt = sealer.open(row["prompt"]) if row["prompt"] else ""
    segs = prompt_segments(prompt)
    params = dict(atelier.DEFAULT_PARAMS, size=SIZE)
    title = atelier_title(row["title"], variant)
    async with conn.transaction():
        locked = await conn.fetchval(
            "SELECT atelier_image_id FROM music_song_art WHERE song_id = $1 AND variant = $2 FOR UPDATE", song_id, variant,
        )
        if locked:
            return int(locked)
        work_id = await conn.fetchval(
            "INSERT INTO atelier_works (title, author, created_at, updated_at) VALUES ($1, $2, $3, $3) RETURNING id",
            sealer.seal(title), SONG_ART, row["created_at"],
        )
        version_id = await conn.fetchval(
            """INSERT INTO atelier_versions (work_id, parent_id, segments, params, refs, change, created_by, created_at)
               VALUES ($1, NULL, $2, $3::jsonb, '[]'::jsonb, $4, $5, $6) RETURNING id""",
            work_id, sealer.seal(json.dumps(segs, ensure_ascii=False)), json.dumps(params), sealer.seal("听歌时画的曲绘"),
            actor[:200], row["created_at"],
        )
        raw_art = await blobstore.read_or_fallback(row["blob_key"], row["image"], "music_song_art", sealer=sealer)
        if not raw_art:
            return None
        img = await atelier.store_image(
            conn, raw_art, actor=actor, role="result", version_id=version_id,
            sent_size=SIZE, prompt=prompt, sealer=sealer,
        )
        await conn.execute("UPDATE atelier_images SET created_at = $2 WHERE id = $1", img["id"], row["created_at"])
        await conn.execute("UPDATE atelier_works SET cover_id = $2 WHERE id = $1", work_id, img["id"])
        await conn.execute(
            "UPDATE music_song_art SET atelier_image_id = $3, atelier_work_id = $4 WHERE song_id = $1 AND variant = $2",
            song_id, variant, img["id"], work_id,
        )
    atelier._changed(int(work_id))
    return int(img["id"])


async def backfill_atelier(conn: asyncpg.Connection, sealer: Sealer) -> int:
    """以前画的、还没并进画桌的曲绘，一张张并进去。启动时跑一次。"""
    if not sealer.ready:
        return 0
    n = 0
    rows = await conn.fetch(
        """SELECT song_id, variant FROM music_song_art
            WHERE (atelier_image_id IS NULL OR atelier_work_id IS NULL)
              AND status = 'ready' AND source = 'generated'
              AND (image IS NOT NULL OR blob_key IS NOT NULL)
            ORDER BY created_at""",
    )
    for r in rows:
        try:
            if await link_to_atelier(conn, sealer, r["song_id"], r["variant"]):
                n += 1
        except Exception:  # noqa: BLE001
            log.exception("song_art: %s/%s 回填画桌失败", r["song_id"], r["variant"])
    return n


async def image_bytes(conn: asyncpg.Connection, song_id: str, variant: str, *, state: Any = None) -> tuple[bytes, str] | None:
    row = await conn.fetchrow(
        """SELECT COALESCE(a.blob_key, o.blob_key) AS blob_key,
                  COALESCE(a.image, o.image) AS image,
                  COALESCE(a.atelier_image_id, o.atelier_image_id) AS atelier_image_id,
                  COALESCE(a.gallery_media_id, o.gallery_media_id) AS gallery_media_id,
                  COALESCE(NULLIF(a.content_type, ''), o.content_type) AS content_type
             FROM music_song_art a
             LEFT JOIN music_song_art o
               ON o.song_id = a.origin_song_id AND o.variant = a.variant AND o.status = 'ready'
            WHERE a.song_id = $1 AND a.variant = $2 AND a.status = 'ready'""",
        song_id, variant,
    )
    if row is None:
        return None
    if row["atelier_image_id"]:
        archived = await conn.fetchval("SELECT archived_at IS NOT NULL FROM atelier_images WHERE id = $1", int(row["atelier_image_id"]))
        if archived is not False:
            return None
    sealer = getattr(state, "sealer", None)
    blob_dir = getattr(getattr(state, "settings", None), "blob_dir", None)
    raw = await blobstore.read_or_fallback(row["blob_key"], row["image"], "music_song_art", sealer=sealer, blob_dir=blob_dir)
    if raw is not None:
        return raw, str(row["content_type"] or "image/png")
    if row["atelier_image_id"]:
        ar = await atelier.image_bytes(conn, int(row["atelier_image_id"]), state=state, sealer=sealer, blob_dir=blob_dir)
        if ar is not None:
            return ar
    if row["gallery_media_id"] and state is not None:
        return await atelier._fetch_gphotos_bytes(conn, int(row["gallery_media_id"]), state)
    return None


async def migrate_to_gphotos(st: Any, *, limit: int = 20) -> dict[str, Any]:
    """把已存在本地数据库里的曲绘迁进 Google Photos，并清空本地 bytea 释放空间。"""
    n = max(1, min(int(limit or 20), 50))
    async with st.pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT m.song_id, m.variant, m.title, m.image, m.blob_key, m.content_type, m.atelier_image_id
                 FROM music_song_art m
                WHERE m.status = 'ready' AND m.source = 'generated'
                  AND (m.image IS NOT NULL OR m.blob_key IS NOT NULL)
                  AND m.gallery_media_id IS NULL
                ORDER BY m.created_at ASC LIMIT $1""",
            n,
        )
    migrated = 0
    failed = 0
    for r in rows:
        img_id = int(r["atelier_image_id"] or 0)
        if img_id <= 0:
            async with st.pool.acquire() as conn:
                linked = await link_to_atelier(conn, st.sealer, str(r["song_id"]), str(r["variant"]))
            img_id = int(linked or 0)
        if img_id <= 0:
            failed += 1
            continue
        raw = await blobstore.read_or_fallback(
            r["blob_key"], r["image"], "music_song_art",
            sealer=st.sealer,
            blob_dir=getattr(getattr(st, "settings", None), "blob_dir", None),
        )
        if raw is None:
            failed += 1
            continue
        mime = str(r["content_type"] or "image/png")
        media_id = await _upload_song_art_gphotos(
            st, image_id=img_id, raw=raw, mime=mime, title=atelier_title(str(r["title"] or r["song_id"]), str(r["variant"])),
        )
        if media_id is None:
            failed += 1
            continue
        async with st.pool.acquire() as conn:
            await conn.execute(
                "UPDATE music_song_art SET image = NULL, blob_key = NULL, gallery_media_id = $3 WHERE song_id = $1 AND variant = $2",
                r["song_id"], r["variant"], media_id,
            )
            await conn.execute(
                "UPDATE atelier_images SET image = NULL, blob_key = NULL, gallery_media_id = $2 WHERE id = $1",
                img_id, media_id,
            )
        migrated += 1
    return {"ok": True, "migrated": migrated, "failed": failed, "scanned": len(rows)}


async def _resolve_song_target(
    st: Any,
    *,
    song_id: str,
    title: str,
    artist: str,
    album: str,
    music_owner: str,
) -> dict[str, str]:
    """解析目标歌曲信息：优先参数 -> 当前在放 -> 最近播放，并尽量从已有记录/曲库补全。"""

    sid = _check_id(song_id, allow_empty=True)
    if sid is None:
        raise ValueError("song_id 格式不对")
    t, a, al, al_id = _clip(title, 120), _clip(artist, 120), _clip(album, 120), ""
    async with st.pool.acquire() as conn:
        if not sid:
            sess_row = await conn.fetchrow(
                f"SELECT snapshot FROM music_sessions WHERE updated_at > now() - interval '{music_history.SESSION_ACTIVE_SECONDS} seconds' ORDER BY (snapshot->>'status' = 'playing') DESC, updated_at DESC LIMIT 1"
            )
            raw_snap = sess_row["snapshot"] if sess_row else None
            if isinstance(raw_snap, str) and raw_snap.strip():
                try:
                    raw_snap = json.loads(raw_snap)
                except Exception:  # noqa: BLE001
                    raw_snap = None
            snap = raw_snap if isinstance(raw_snap, dict) else {}
            playing = snap.get("song") if isinstance(snap.get("song"), dict) else {}
            if playing.get("id"):
                sid = str(playing["id"])
                t = t or _clip(playing.get("title"), 120)
                a = a or _clip(playing.get("artist"), 120)
                al = al or _clip(playing.get("album"), 120)
        if not sid and music_owner:
            rec = await music_history.recent(conn, music_owner, limit=1)
            if rec:
                sid = str(rec[0].get("song_id") or "")
                t = t or _clip(rec[0].get("title"), 120)
                a = a or _clip(rec[0].get("artist"), 120)
                al = al or _clip(rec[0].get("album"), 120)
                al_id = _clip(rec[0].get("album_id"), 96)
        if sid and not (t and a and al):
            prev = await conn.fetchrow(
                "SELECT title, artist, album, album_id FROM music_song_art WHERE song_id = $1 ORDER BY created_at DESC LIMIT 1",
                sid,
            )
            if prev:
                t = t or _clip(prev["title"], 120)
                a = a or _clip(prev["artist"], 120)
                al = al or _clip(prev["album"], 120)
                al_id = al_id or _clip(prev["album_id"], 96)
    if sid and not (t and a and al_id):
        try:
            async with st.pool.acquire() as conn:
                conf = await music.load(conn, st.sealer, st.settings)
            if conf.ready:
                async with music.Client(conf, transport=getattr(st, "music_transport", None)) as client:
                    raw = (await client.call("getSong", id=sid)).get("song")
                if isinstance(raw, dict):
                    s = music._song(raw)  # noqa: SLF001
                    t = t or _clip(s.get("title"), 120)
                    a = a or _clip(s.get("artist"), 120)
                    al = al or _clip(s.get("album"), 120)
                    al_id = al_id or _clip(s.get("albumId"), 96)
        except Exception:  # noqa: BLE001
            pass
    return {"song_id": sid, "title": t, "artist": a, "album": al, "album_id": al_id}


def _normalize_direct_refs(raw_refs: Any) -> tuple[list[Any], list[dict[str, str]]]:
    if not raw_refs:
        return [], []
    if isinstance(raw_refs, (str, int)):
        items = [raw_refs]
    elif isinstance(raw_refs, (list, tuple)):
        items = list(raw_refs)
    else:
        raise ValueError("refs 必须是图片地址/编号列表")
    sources: list[Any] = []
    meta_list: list[dict[str, str]] = []
    for item in items[: atelier.MAX_INPUT_IMAGES]:
        if isinstance(item, dict):
            src = item.get("url") or item.get("image") or item.get("image_id") or ""
            note = _clip(item.get("role_note") or item.get("note") or "", 200)
        else:
            src, note = item, ""
        if src in ("", None):
            continue
        sources.append(src)
        meta_list.append({"source": str(src), "role_note": note})
    return sources, meta_list


async def _nijika_direct_draw(
    st: Any,
    who: Principal,
    *,
    song: dict[str, str],
    prefs: dict[str, Any],
    target_variant: str,
    segments: dict[str, Any] | None,
    prompt: str,
    refs: Any,
    note: str,
) -> dict[str, Any]:

    seg_in = dict(segments) if isinstance(segments, dict) else {}
    if "camera" in seg_in and "light" not in seg_in:
        seg_in["light"] = seg_in.pop("camera")
    if not seg_in and prompt.strip():
        seg_in = {"subject": prompt.strip()}
    segs = atelier.normalize_segments(seg_in)
    if not any(segs.values()):
        raise ValueError("action='draw' 时请提供 segments 或 prompt 描述画面")
    if not segs["avoid"] and "avoid" not in seg_in:
        segs["avoid"] = "文字、字母、符号、logo、水印、说明文字、写实人脸、照搬参考图的构图与边框"
    ref_srcs, ref_meta = _normalize_direct_refs(refs)
    async with st.pool.acquire() as conn:
        cfg = await load_config(conn, st.sealer)
        if not space_wallpaper.resolve_image_model(cfg.model_image, None):
            return {"ok": False, "error": "请先在设置里选生图模型"}
        if not cfg.base_url or not cfg.api_key:
            return {"ok": False, "error": "请先在设置里保存模型网关"}
        try:
            prepared_refs = [await atelier.prepare_image(conn, st.sealer, src) for src in ref_srcs]
        except atelier.AtelierError as exc:
            return {"ok": False, "error": str(exc)}
        composed = atelier.compose_prompt(segs)
        board_doc = {"summary": _clip(note or segs["subject"], 40), "subject": segs["subject"],
                     "scene": segs["scene"], "camera": segs["light"], "style": segs["style"],
                     "avoid": segs["avoid"], "refs": ref_meta, "by": "nijika"}
        post_mode = film_postprocess_mode(variant=target_variant, style_text=segs["style"])
        eff_sk = infer_style_key_from_text(segs["style"]) or style_key_from_variant_or_board(target_variant)
        params = dict(atelier.DEFAULT_PARAMS, size=SIZE, quality=SONG_ART_QUALITY, n=1, postprocess=post_mode, **({"style_key": eff_sk} if eff_sk in ALL_STYLE_CATALOG else {}))
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock($1)", _LOCK_KEY)
            row = await conn.fetchrow(
                "SELECT status, atelier_work_id FROM music_song_art WHERE song_id = $1 AND variant = $2 FOR UPDATE",
                song["song_id"], target_variant,
            )
            if row is not None and row["status"] == "pending":
                return {"ok": True, "mode": "wait", "reason": "pending", "song_id": song["song_id"], "variant": target_variant}
            ref_items = [
                {"image_id": await atelier.materialize_image(conn, st.sealer, p, actor=who.actor), "role": "ref"}
                for p in prepared_refs
            ]
            existing_work_id = int(row["atelier_work_id"]) if row and row["atelier_work_id"] else 0
            work_id, version_id = await atelier.enqueue_work_version(
                conn, st.sealer, existing_work_id=existing_work_id or None,
                title=atelier_title(song["title"], target_variant), author=SONG_ART,
                segments=segs, params=params, refs=ref_items, actor=who.actor,
                purpose=IMAGE_PURPOSE, awaiting=False, note=_clip(note, USER_NOTE_MAX) or "虹夏亲手画的曲绘",
            )
            await conn.execute(
                """INSERT INTO music_song_art
                   (song_id, variant, album_id, title, artist, album, content_type, prompt, board, source, origin_song_id, status, error, atelier_work_id)
                   VALUES ($1, $2, $3, $4, $5, $6, '', $7, $8, 'generated', '', 'pending', '', $9)
                   ON CONFLICT (song_id, variant) DO UPDATE SET
                     album_id = EXCLUDED.album_id, title = EXCLUDED.title, artist = EXCLUDED.artist, album = EXCLUDED.album,
                     prompt = EXCLUDED.prompt, board = EXCLUDED.board, source = 'generated', origin_song_id = '',
                     status = 'pending', error = '', atelier_work_id = EXCLUDED.atelier_work_id, created_at = now()""",
                song["song_id"], target_variant, song["album_id"], song["title"], song["artist"], song["album"],
                st.sealer.seal(composed), st.sealer.seal(json.dumps(board_doc, ensure_ascii=False)), work_id,
            )
    atelier._changed(work_id)
    atelier.kick(st)
    return {
        "ok": True, "mode": "wait", "reason": "pending", "action": "draw",
        "song_id": song["song_id"], "title": song["title"], "artist": song["artist"],
        "variant": target_variant, "work_id": work_id, "version_id": version_id,
        "ref_count": len(ref_items), "atelier_url": f"#/space/atelier?work={work_id}&v={version_id}",
    }


def _extract_bind_image_id(image_id: int | None, refs: Any) -> int | None:
    if isinstance(image_id, int) and not isinstance(image_id, bool) and image_id > 0:
        return image_id
    items = refs if isinstance(refs, (list, tuple)) else ([refs] if refs is not None else [])
    for item in items:
        if isinstance(item, int) and not isinstance(item, bool) and item > 0:
            return item
        raw = ""
        if isinstance(item, str):
            raw = item.strip()
        elif isinstance(item, dict):
            if isinstance(item.get("image_id"), int) and not isinstance(item.get("image_id"), bool) and item["image_id"] > 0:
                return int(item["image_id"])
            raw = str(item.get("url") or item.get("image_id") or "").strip()
        if raw.isdigit() and int(raw) > 0:
            return int(raw)
        m = re.search(r"/api/atelier/images/(\d{1,12})/image", raw)
        if m:
            return int(m.group(1))
    return None


async def bind_song_art(
    st: Any,
    who: Principal,
    *,
    image_id: int,
    song_id: str = "",
    title: str = "",
    artist: str = "",
    album: str = "",
    album_id: str = "",
    music_owner: str = "",
) -> dict[str, Any]:
    """把画桌已有成图直接绑给指定歌曲（未传 song_id 时自动对齐当前在放或最近一首）并设为主封面。"""
    del who
    if isinstance(image_id, bool) or not isinstance(image_id, int) or image_id <= 0:
        return {"ok": False, "error": "图片编号不对"}
    song = await _resolve_song_target(
        st, song_id=song_id, title=title, artist=artist, album=album, music_owner=music_owner or "owner",
    )
    if not song["song_id"]:
        return {"ok": False, "error": "先放一首歌再来设曲绘"}
    eff_album_id = _clip(album_id, 96) or song["album_id"]
    try:
        async with st.pool.acquire() as conn:
            saved = await set_song_cover(
                conn,
                song["song_id"],
                image_id,
                allow_bind=True,
                title=song["title"],
                artist=song["artist"],
                album=song["album"],
                album_id=eff_album_id,
            )
            meta = await conn.fetchrow(
                "SELECT v.work_id, i.width, i.height FROM atelier_images i JOIN atelier_versions v ON v.id = i.version_id WHERE i.id = $1",
                int(image_id),
            )
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    wid = int(meta["work_id"]) if (meta and meta["work_id"]) else 0
    img_orient = art_orientation(meta["width"], meta["height"]) if meta else "landscape"
    return {
        "ok": True,
        "song_id": song["song_id"],
        "title": song["title"],
        "artist": song["artist"],
        "album": song["album"],
        "album_id": eff_album_id,
        "cover_image_id": saved,
        "work_id": wid,
        "variant": bound_variant(int(image_id)),
        "orientation": img_orient,
        "url": atelier.image_url(int(image_id)),
    }


async def nijika_song_art(
    st: Any,
    who: Principal,
    *,
    action: str = "status",
    song_id: str = "",
    title: str = "",
    artist: str = "",
    album: str = "",
    note: str = "",
    variant: str = "",
    subject: str | None = None,
    cast: mcc.CastSelection | list[str] | None = None,
    count: str | None = None,
    favorites: list[str] | None = None,
    style: str | None = None,
    style_pool: list[str] | None = None,
    moment: bool | None = None,
    auto_favorites: bool | None = None,
    auto_all: bool | None = None,
    album_reuse: bool | None = None,
    segments: dict[str, Any] | None = None,
    prompt: str = "",
    refs: Any = None,
    image_id: int | None = None,
    music_owner: str = "",
) -> dict[str, Any]:
    """虹夏 MCP 专属曲绘操作：settings / status / starred / generate / redraw / draw / set_cover / bind。"""
    act = (action or "status").strip().lower()
    if act not in ("settings", "status", "starred", "generate", "redraw", "draw", "set_cover", "bind"):
        return {"ok": False, "error": "action 只能是 status、starred、generate、redraw、draw、set_cover、bind 或 settings"}
    subj = subject.strip() if isinstance(subject, str) and subject.strip() else None
    sty = style.strip() if isinstance(style, str) and style.strip() else None
    if subj is not None and not preference_subject(subj) and not (act == "settings" and subj == "cast"):
        return {"ok": False, "error": "不认识的画面主体"}
    if sty is not None and sty not in STYLES:
        return {"ok": False, "error": "style 只能是 " + " / ".join(STYLES)}
    if act == "starred":
        async with st.pool.acquire() as conn:
            return await starred_song_arts(conn, st.sealer, limit=40)
    if act == "settings":
        async with st.pool.acquire() as conn:
            if any(v is not None for v in (subj, cast, count, favorites, sty, style_pool, moment, auto_favorites, auto_all, album_reuse)):
                try:
                    out = await write_prefs(
                        conn, album_reuse=album_reuse, subject=subj, cast=cast, count=count, favorites=favorites, style=sty, style_pool=style_pool,
                        moment=moment, auto_favorites=auto_favorites, auto_all=auto_all, actor=who.actor, sealer=st.sealer,
                    )
                except ValueError as exc:
                    return {"ok": False, "error": str(exc)}
            else:
                out = await read_prefs(conn, st.sealer)
            return dict(out, cast_catalog=mcc.cast_catalog())

    if act in ("set_cover", "bind"):
        iid = _extract_bind_image_id(image_id, refs)
        if iid is None:
            if act == "bind" or image_id not in (0, None) or refs is not None:
                return {"ok": False, "error": "需要传画桌成图的 image_id"}
            song = await _resolve_song_target(st, song_id=song_id, title=title, artist=artist, album=album, music_owner=music_owner)
            if not song["song_id"]:
                return {"ok": False, "error": "需要 song_id（当前没有正在播放或最近播放的歌）"}
            async with st.pool.acquire() as conn:
                await set_song_cover(conn, song["song_id"], None)
            return {"ok": True, "song_id": song["song_id"], "title": song["title"], "cover_image_id": None}
        return await bind_song_art(
            st, who, image_id=iid, song_id=song_id, title=title, artist=artist, album=album, music_owner=music_owner,
        )

    song = await _resolve_song_target(st, song_id=song_id, title=title, artist=artist, album=album, music_owner=music_owner)
    if not song["song_id"]:
        return {"ok": False, "error": "需要 song_id（当前没有正在播放或最近播放的歌）"}
    if act in ("generate", "redraw"):
        return await consider(
            st, song_id=song["song_id"], title=song["title"], artist=song["artist"],
            album=song["album"], album_id=song["album_id"], redraw=(act == "redraw"),
            note=_clip(note, USER_NOTE_MAX), actor=who.actor, subject_override=subj, style_override=sty,
        )

    async with st.pool.acquire() as conn:
        prefs = await read_prefs(conn, st.sealer, include_affinity=(act != "status"))
        if act == "status":
            rows = await conn.fetch(
                "SELECT variant, status, source, error, atelier_work_id, atelier_image_id, board, created_at FROM music_song_art WHERE song_id = $1 ORDER BY created_at DESC",
                song["song_id"],
            )
            items = []
            for r in rows:
                b: dict[str, Any] = {}
                if r["board"]:
                    try:
                        b = json.loads(st.sealer.open(r["board"]))
                    except Exception:  # noqa: BLE001
                        b = {}
                items.append({
                    "variant": r["variant"], "status": r["status"], "source": r["source"], "error": r["error"],
                    "work_id": r["atelier_work_id"], "image_id": r["atelier_image_id"],
                    "summary": b.get("summary") or "", "refs": b.get("refs") or [],
                    "created_at": r["created_at"].isoformat() if r["created_at"] else "",
                })
            return {
                "ok": True, "song": song, "prefs": prefs,
                "active_variant": _active_variant(prefs, [item["variant"] for item in items]),
                "variants": items, "images": await song_images(conn, st.sealer, song["song_id"]),
            }

        target_var = variant.strip() if isinstance(variant, str) and is_draw_variant(variant.strip()) else ""
        if not target_var:
            target_subject = prefs_with_subject(prefs, subj or "")["subject"]
            if target_subject == "cast":
                target_subject = (await pick_subject_rotation(conn, tuple(cast_drawings(prefs["cast"]))))[0]
            target_var = variant_of(target_subject, sty or prefs["style"], prefs["style_fixed"])

    return await _nijika_direct_draw(
        st, who, song=song, prefs=prefs, target_variant=target_var,
        segments=segments, prompt=prompt, refs=refs, note=note,
    )


def build_routes(*, api_wrap: Any, state: Any, json_fn: Any, body_fn: Any) -> list[Route]:
    @api_wrap("read", owner_only=True)
    async def api_settings(request: Request, who: Principal) -> Response:
        orient = normalize_orientation(request.query_params.get("orientation"))
        async with state.pool.acquire() as conn:
            prefs = await read_prefs(conn, state.sealer, orientation=orient)
        return json_fn(200, dict(
            prefs,
            cast_catalog=mcc.cast_catalog(),
            style_catalog=[[k, v[0]] for k, v in STYLE_CATALOG.items()],
            legacy_style_labels={k: v[0] for k, v in LEGACY_STYLE_CATALOG.items()},
        ))

    @api_wrap("write", owner_only=True)
    async def api_settings_set(request: Request, who: Principal) -> Response:
        body = await body_fn(request)
        album = body.get("album_reuse") if "album_reuse" in body else None
        subject = body.get("subject") if "subject" in body else None
        cast = body.get("cast")
        count = body.get("count")
        favorites = body.get("favorites")
        style = body.get("style") if "style" in body else None
        pool = body.get("style_pool") if "style_pool" in body else None
        moment = body.get("moment") if "moment" in body else None
        auto_fav = body.get("auto_favorites") if "auto_favorites" in body else None
        auto_all = body.get("auto_all") if "auto_all" in body else None
        everywhere = body.get("everywhere") if "everywhere" in body else None
        keep = body.get("keep") if "keep" in body else None
        fixed = body.get("style_fixed") if "style_fixed" in body else None
        after = body.get("auto_after") if "auto_after" in body else None
        art_form, form_rotation = body.get("art_form"), body.get("form_rotation")
        draws = body.get("draw_count")
        default_outfit = body.get("default_outfit") if "default_outfit" in body else None
        story_mode = body.get("story_mode") if "story_mode" in body else None
        story_scenes = body.get("story_scenes") if "story_scenes" in body else None
        if draws is not None and (type(draws) is not int or not 1 <= draws <= BATCH_MAX_TOTAL):
            return json_fn(400, {"ok": False, "error": f"一次画几张要是 1 到 {BATCH_MAX_TOTAL} 的整数"})
        if after is not None and (isinstance(after, bool) or not isinstance(after, int) or not 0 <= after <= AUTO_AFTER_MAX):
            return json_fn(400, {"ok": False, "error": f"听满几秒再画要是 0 到 {AUTO_AFTER_MAX} 的整数"})
        if default_outfit is not None and default_outfit not in DEFAULT_OUTFITS:
            return json_fn(400, {"ok": False, "error": "默认服装选项不对"})
        if story_mode is not None and story_mode not in STORY_DEFAULT_MODES:
            return json_fn(400, {"ok": False, "error": "默认故事形态不对"})
        if story_scenes is not None and (isinstance(story_scenes, bool) or not isinstance(story_scenes, int) or not 2 <= story_scenes <= 8):
            return json_fn(400, {"ok": False, "error": "默认故事幕数要是 2 到 8 的整数"})
        if fixed is not None and fixed not in ALL_STYLE_CATALOG:
            return json_fn(400, {"ok": False, "error": "没有这种画风"})
        for name, val in (("album_reuse", album), ("moment", moment), ("auto_favorites", auto_fav), ("auto_all", auto_all),
                          ("everywhere", everywhere), ("keep", keep)):
            if val is not None and not isinstance(val, bool):
                return json_fn(400, {"ok": False, "error": f"{name} 要是开或关"})
        if style is not None and style not in STYLES:
            return json_fn(400, {"ok": False, "error": "画风只能是 " + " / ".join(STYLES)})
        if pool is not None and (not isinstance(pool, list) or not any(x in ALL_STYLE_CATALOG for x in pool)):
            return json_fn(400, {"ok": False, "error": "画风范围至少要选一种"})
        if all(v is None for v in (album, subject, cast, count, favorites, style, pool, moment, auto_fav, auto_all, everywhere, keep, fixed, after, draws, art_form, form_rotation, default_outfit, story_mode, story_scenes)):
            return json_fn(400, {"ok": False, "error": "没有要改的设置"})
        async with state.pool.acquire() as conn:
            try:
                out = await write_prefs(conn, album_reuse=album, subject=subject, cast=cast, count=count, favorites=favorites, style=style, style_pool=pool,
                                        moment=moment, auto_favorites=auto_fav, auto_all=auto_all, everywhere=everywhere, keep=keep,
                                        style_fixed=fixed, auto_after=after, draw_count=draws, art_form=art_form, form_rotation=form_rotation,
                                        default_outfit=default_outfit, story_mode=story_mode, story_scenes=story_scenes,
                                        actor=who.actor, sealer=state.sealer)
            except ValueError as exc:
                return json_fn(400, {"ok": False, "error": str(exc)})
        out["ok"] = True
        return json_fn(200, out)

    @api_wrap("write", owner_only=True)
    async def api_consider(request: Request, who: Principal) -> Response:
        body = await body_fn(request)
        song_id = _check_id(body.get("song_id"))
        if song_id is None:
            return json_fn(400, {"ok": False, "error": "编号不对"})
        album_id = _check_id(body.get("album_id"), allow_empty=True)
        if album_id is None:
            return json_fn(400, {"ok": False, "error": "专辑编号不对"})
        cover_id = _check_id(body.get("cover_id"), allow_empty=True) or ""
        out = await consider(
            state,
            song_id=song_id,
            title=_clip(body.get("title"), 120),
            artist=_clip(body.get("artist"), 120),
            album=_clip(body.get("album"), 120),
            album_id=album_id,
            cover_id=cover_id,
            redraw=bool(body.get("redraw")), intent=body.get("intent"),
            note=merge_director_note(body.get("note"), body.get("chips")),
            actor=who.actor,
            auto="all" if body.get("auto") == "all" else body.get("auto") is True,
            count=int(body.get("count") or 1) if not isinstance(body.get("count"), bool) else 1,
            batch_mode=str(body.get("mode") or body.get("batch_mode") or "diff"),
            size=resolve_art_size(body.get("size")),
        )
        return json_fn(200, out)

    @api_wrap("write", owner_only=True)
    async def api_batch(request: Request, who: Principal) -> Response:
        """一次并行绘制多个版本组合（画什么 × 画风）或同画风连抽多张。"""
        body = await body_fn(request)
        song_id = _check_id(body.get("song_id"))
        if song_id is None:
            return json_fn(400, {"ok": False, "error": "编号不对"})
        album_id = _check_id(body.get("album_id"), allow_empty=True)
        if album_id is None:
            return json_fn(400, {"ok": False, "error": "专辑编号不对"})
        cover_id = _check_id(body.get("cover_id"), allow_empty=True) or ""
        raw_subjs = body.get("subjects")
        raw_styles = body.get("styles")
        raw_pool = body.get("style_pool")
        if raw_subjs is not None and not isinstance(raw_subjs, (dict, list)):
            return json_fn(400, {"ok": False, "error": "subjects 要填名单对象或团键、角色名列表"})
        if raw_styles is not None and not isinstance(raw_styles, list):
            return json_fn(400, {"ok": False, "error": "styles 要是列表"})
        out = await consider_batch(
            state,
            song_id=song_id,
            title=_clip(body.get("title"), 120),
            artist=_clip(body.get("artist"), 120),
            album=_clip(body.get("album"), 120),
            album_id=album_id,
            cover_id=cover_id,
            subjects=raw_subjs, idea_cast=body.get("idea_cast"), intent=body.get("intent"),
            look_snapshot=body.get("look_snapshot"),
            styles=raw_styles,
            style_pool=raw_pool if isinstance(raw_pool, list) else None,
            outfit=str(body.get("outfit") or ""),
            count=body.get("count", 1),
            batch_mode=str(body.get("mode") or body.get("batch_mode") or "diff"),
            note=merge_director_note(body.get("note"), body.get("chips")),
            actor=who.actor,
            auto="all" if body.get("auto") == "all" else body.get("auto") is True,
            client_token=_clip(body.get("client_token"), 64),
            size=resolve_art_size(body.get("size")),
        )
        return json_fn(200 if out.get("ok") else 400, out)

    @api_wrap("write", owner_only=True)
    async def api_pin(request: Request, who: Principal) -> Response:
        """「曲绘留作桌面」开着时，页面盖上一张就记下是哪张；用户自己换壁纸或收起时清掉（url 传空）。"""
        body = await body_fn(request)
        url = str(body.get("url") or "")
        song_id = _check_id(body.get("song_id"), allow_empty=True)
        variant = str(body.get("variant") or "")
        if song_id is None or (variant and not is_valid_variant(variant)):
            return json_fn(400, {"ok": False, "error": "编号不对"})
        try:
            async with state.pool.acquire() as conn:
                pin = await write_pin(conn, song_id=song_id, variant=variant, url=url, actor=who.actor)
        except ValueError as exc:
            return json_fn(400, {"ok": False, "error": str(exc)})
        return json_fn(200, {"ok": True, "pinned": pin})

    @api_wrap("write", owner_only=True)
    async def api_bind(request: Request, who: Principal) -> Response:
        """把画桌已有成图直接绑为当前在放（或指定）歌曲的曲绘并设为主封面。"""
        body = await body_fn(request)
        raw_id = body.get("image_id") if isinstance(body, dict) else None
        if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id <= 0:
            return json_fn(400, {"ok": False, "error": "图片编号不对"})
        raw_sid = body.get("song_id") if isinstance(body, dict) else ""
        song_id = _check_id(raw_sid, allow_empty=True)
        if song_id is None:
            return json_fn(400, {"ok": False, "error": "编号不对"})
        album_id = _check_id(body.get("album_id"), allow_empty=True) if isinstance(body, dict) else ""
        if album_id is None:
            return json_fn(400, {"ok": False, "error": "专辑编号不对"})
        out = await bind_song_art(
            state,
            who,
            image_id=raw_id,
            song_id=song_id,
            title=_clip(body.get("title"), 120) if isinstance(body, dict) else "",
            artist=_clip(body.get("artist"), 120) if isinstance(body, dict) else "",
            album=_clip(body.get("album"), 120) if isinstance(body, dict) else "",
            album_id=album_id,
            music_owner=who.actor,
        )
        return json_fn(200 if out.get("ok") else 400, out)

    @api_wrap("read", owner_only=True)
    async def api_images(request: Request, who: Principal) -> Response:
        """这首歌画过的曲绘（支持 ?orientation=landscape|portrait 严格隔离横竖屏；?include_archived=1 含已归档）。"""
        song_id = _check_id(request.path_params.get("song_id"))
        if song_id is None:
            return json_fn(404, {"ok": False, "error": "not_found"})
        include_archived = str(request.query_params.get("include_archived") or "").strip().lower() in ("1", "true", "yes")
        orient = normalize_orientation(request.query_params.get("orientation"))
        album_id = _check_id(request.query_params.get("album_id"), allow_empty=True) or ""
        async with state.pool.acquire() as conn:
            imgs = await song_images(conn, state.sealer, song_id, include_archived=include_archived, orientation=orient)
            backfill_lyric_sides(state, imgs)
            amb_port = None
            amb_land = None
            if album_id:
                need_port = orient in ("", "portrait") and not any(img.get("orientation") == "portrait" for img in imgs)
                need_land = orient in ("", "landscape") and not any(img.get("orientation") == "landscape" for img in imgs)
                if need_port or need_land:
                    amb_orient = "portrait" if (need_port and not need_land) else ("landscape" if (need_land and not need_port) else None)
                    amb = await album_ambient_art(conn, state.sealer, song_id=song_id, album_id=album_id, orientation=amb_orient)
                    if need_port:
                        amb_port = amb.get("portrait")
                    if need_land:
                        amb_land = amb.get("landscape")
            land_cover_id = await get_song_cover_id(conn, song_id, orientation="landscape")
            port_cover_id = await get_song_cover_id(conn, song_id, orientation="portrait")
            active_cover_id = port_cover_id if orient == "portrait" else land_cover_id
            archived_count = await count_archived_images(conn, song_id, orientation=orient)
            queue = await song_queue(conn, song_id, sealer=state.sealer, orientation=orient)
            active = max(await active_job_count(conn, song_id, orientation=orient), sum(int(q.get("count") or 1) for q in queue))
            return json_fn(200, {
                "ok": True,
                "orientation": orient or "all",
                "images": imgs,
                "album_ambient_portrait": amb_port,
                "album_ambient_landscape": amb_land,
                "cover_image_id": active_cover_id,
                "landscape_cover_image_id": land_cover_id,
                "portrait_cover_image_id": port_cover_id,
                "archived_count": archived_count,
                "queue": queue,
                "active_jobs": active,
                "recent_error": "" if active > 0 else await recent_song_art_error(conn, song_id, orientation=orient),
            })

    @api_wrap("write", owner_only=True)
    async def api_cover_set(request: Request, who: Principal) -> Response:
        """钦定或清除这首歌的默认主封面（按图片宽高自动写入横屏或竖屏主封面，互不覆盖）。"""
        song_id = _check_id(request.path_params.get("song_id"))
        if song_id is None:
            return json_fn(404, {"ok": False, "error": "not_found"})
        body = await body_fn(request)
        raw_id = body.get("image_id") if isinstance(body, dict) else None
        if raw_id in (None, "", 0):
            img_id: int | None = None
        elif isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id < 0:
            return json_fn(400, {"ok": False, "error": "图片编号不对"})
        else:
            img_id = raw_id
        orient = normalize_orientation(body.get("orientation") if isinstance(body, dict) else "")
        try:
            async with state.pool.acquire() as conn:
                saved = await set_song_cover(
                    conn,
                    song_id,
                    img_id,
                    title=_clip(body.get("title"), 120) if isinstance(body, dict) else "",
                    artist=_clip(body.get("artist"), 120) if isinstance(body, dict) else "",
                    album=_clip(body.get("album"), 120) if isinstance(body, dict) else "",
                    album_id=_clip(body.get("album_id"), 96) if isinstance(body, dict) else "",
                    orientation=orient,
                )
        except ValueError as exc:
            return json_fn(400, {"ok": False, "error": str(exc)})
        return json_fn(200, {"ok": True, "song_id": song_id, "cover_image_id": saved})

    @api_wrap("write", owner_only=True)
    async def api_image_rate(request: Request, who: Principal) -> Response:
        """给一张曲绘打分：1 很差、2 不好、3 普通、4 好、5 很好，0 撤掉。只认曲绘画出来的成图。
        曲绘不再单独点红心（2026-11-28 用户「红心去掉」）：「好」以上就是收藏，画风偏好和画册筛选接着用。"""
        raw_id = str(request.path_params.get("image_id") or "")
        body = await body_fn(request)
        rating = body.get("rating") if isinstance(body, dict) else None
        if type(rating) is not int or not 0 <= rating <= 5:
            return json_fn(400, {"ok": False, "error": "分数只能是 0 到 5"})
        if not raw_id.isdigit():
            return json_fn(404, {"ok": False, "error": "not_found"})
        async with state.pool.acquire() as conn:
            hit = await conn.fetchval(
                """UPDATE atelier_images i SET rating = $2::int, rated_at = CASE WHEN $2::int = 0 THEN NULL ELSE now() END,
                          starred_at = CASE WHEN $2::int >= 4 THEN coalesce(i.starred_at, now())
                                            WHEN $2::int IN (1, 2) OR i.rating >= 4 THEN NULL ELSE i.starred_at END
                     FROM atelier_versions v JOIN atelier_works w ON w.id = v.work_id
                    WHERE i.id = $1 AND i.version_id = v.id AND w.author = $3 AND i.role = 'result'
                RETURNING i.id""",
                int(raw_id), rating, SONG_ART,
            )
        if hit is None:
            return json_fn(404, {"ok": False, "error": "没有这张曲绘"})
        if rating > 0:
            art_taste.schedule_auto_evolve(state)
        return json_fn(200, {"ok": True, "image_id": int(hit), "rating": rating})

    @api_wrap("read", owner_only=True)
    async def api_status(request: Request, who: Principal) -> Response:
        song_id = _check_id(request.path_params.get("song_id"))
        variant = request.query_params.get("v") or variant_of(DEFAULT_SUBJECT, DEFAULT_STYLE)
        orient = normalize_orientation(request.query_params.get("orientation"))
        if song_id is None or not is_valid_variant(variant):
            return json_fn(404, {"ok": False, "error": "not_found"})
        async with state.pool.acquire() as conn:
            return json_fn(200, await status_of(conn, song_id, variant, orientation=orient))

    @api_wrap("read", owner_only=True)
    async def api_image(request: Request, who: Principal) -> Response:
        song_id = _check_id(request.path_params.get("song_id"))
        variant = request.query_params.get("v") or variant_of(DEFAULT_SUBJECT, DEFAULT_STYLE)
        orient = normalize_orientation(request.query_params.get("orientation"))
        if song_id is None or not is_valid_variant(variant):
            return json_fn(404, {"error": "not_found"})
        async with state.pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT COALESCE(a.blob_key, o.blob_key) AS blob_key,
                          COALESCE(a.image, o.image) AS image,
                          COALESCE(a.atelier_image_id, o.atelier_image_id) AS atelier_image_id,
                          COALESCE(a.atelier_work_id, o.atelier_work_id) AS atelier_work_id,
                          COALESCE(a.gallery_media_id, o.gallery_media_id) AS gallery_media_id,
                          COALESCE(NULLIF(a.content_type, ''), o.content_type) AS content_type
                     FROM music_song_art a
                     LEFT JOIN music_song_art o
                       ON o.song_id = a.origin_song_id AND o.variant = a.variant AND o.status = 'ready'
                    WHERE a.song_id = $1 AND a.variant = $2 AND a.status = 'ready'""",
                song_id, variant,
            )
            at_row = None
            if row is not None and row["atelier_image_id"]:
                at_row = await conn.fetchrow(
                    "SELECT image, blob_key, content_type, gallery_media_id, archived_at, width, height FROM atelier_images WHERE id = $1",
                    int(row["atelier_image_id"]),
                )
            fallback_at_row = False
            if orient and row is not None:
                cur_orient = art_orientation(at_row["width"], at_row["height"]) if at_row is not None else "landscape"
                if at_row is None or at_row["archived_at"] is not None or cur_orient != orient:
                    orient_cond = "i.height > i.width" if orient == "portrait" else "COALESCE(i.height, 1024) <= COALESCE(i.width, 1536)"
                    at_row = await conn.fetchrow(
                        f"""SELECT i.image, i.blob_key, i.content_type, i.gallery_media_id, i.archived_at, i.width, i.height
                              FROM music_song_art a
                              JOIN atelier_images i ON i.role = 'result'
                              JOIN atelier_versions v ON v.id = i.version_id
                             WHERE a.song_id = $1
                               AND (v.work_id = a.atelier_work_id OR i.id = a.atelier_image_id)
                               AND i.archived_at IS NULL AND {orient_cond}
                             ORDER BY (a.variant = $2) DESC, i.created_at DESC, i.id DESC LIMIT 1""",
                        song_id, variant,
                    )
                    if at_row is None:
                        return json_fn(404, {"error": "not_found", "detail": "还没有这个画幅方向的曲绘"})
                    fallback_at_row = True
        if row is None or (row["atelier_image_id"] and (at_row is None or at_row["archived_at"] is not None)):
            return json_fn(404, {"error": "not_found", "detail": "还没有这首的曲绘"})
        sealer = getattr(state, "sealer", None)
        blob_dir = getattr(getattr(state, "settings", None), "blob_dir", None)
        got: tuple[bytes, str] | None = None
        if not fallback_at_row:
            raw = await blobstore.read_or_fallback(row["blob_key"], row["image"], "music_song_art", sealer=sealer, blob_dir=blob_dir)
            if raw is not None:
                got = (raw, str(row["content_type"] or "image/png"))
        if got is None and at_row is not None:
            araw = await blobstore.read_or_fallback(at_row["blob_key"], at_row["image"], "atelier_images", sealer=sealer, blob_dir=blob_dir)
            if araw is not None:
                got = (araw, str(at_row["content_type"] or "image/png"))
            elif at_row["gallery_media_id"]:
                got = await atelier._fetch_gphotos_bytes(None, int(at_row["gallery_media_id"]), state)
        if got is None and not fallback_at_row and row["gallery_media_id"]:
            got = await atelier._fetch_gphotos_bytes(None, int(row["gallery_media_id"]), state)
        if got is None:
            return json_fn(404, {"error": "not_found", "detail": "还没有这首的曲绘"})
        return await http_core.private_media(request, got[0], got[1])

    @api_wrap("read", owner_only=True)
    async def api_starred(request: Request, who: Principal) -> Response:
        """列出全部已点赞收藏的曲绘及审美汇总，便于复盘审美偏好。"""
        raw_lim = request.query_params.get("limit") or "60"
        limit = int(raw_lim) if raw_lim.isdigit() else 60
        async with state.pool.acquire() as conn:
            return json_fn(200, await starred_song_arts(conn, state.sealer, limit=limit))

    @api_wrap("write", owner_only=True)
    async def api_migrate_gphotos(request: Request, who: Principal) -> Response:
        body = await body_fn(request)
        limit = int(body.get("limit") or 20) if isinstance(body, dict) else 20
        return json_fn(200, await migrate_to_gphotos(state, limit=limit))

    @api_wrap("write", owner_only=True)
    async def api_queue_cancel(request: Request, who: Principal) -> Response:
        del who
        body = await body_fn(request)
        item_id = str(body.get("id") or "") if isinstance(body, dict) else ""
        if not item_id:
            return json_fn(400, {"ok": False, "error": "缺少队列编号"})
        out = await cancel_song_art_queue_item(state, item_id)
        return json_fn(200 if out.get("ok") else 400, out)

    return [
        *lineup_routes(state=state, api_wrap=api_wrap, json_fn=json_fn, body_fn=body_fn),
        Route("/api/music/song-art/settings", api_settings, methods=["GET"]),
        Route("/api/music/song-art/settings", api_settings_set, methods=["POST"]),
        Route("/api/music/song-art/starred", api_starred, methods=["GET"]),
        Route("/api/music/song-art/migrate-gphotos", api_migrate_gphotos, methods=["POST"]),
        Route("/api/music/song-art/queue/cancel", api_queue_cancel, methods=["POST"]),
        Route("/api/music/song-art/batch", api_batch, methods=["POST"]),
        Route("/api/music/song-art/bind", api_bind, methods=["POST"]),
        Route("/api/music/song-art", api_consider, methods=["POST"]),
        Route("/api/music/song-art/pin", api_pin, methods=["POST"]),
        Route("/api/music/song-art/images/{image_id}/rate", api_image_rate, methods=["POST"]),
        Route("/api/music/song-art/{song_id}/cover", api_cover_set, methods=["POST"]),
        Route("/api/music/song-art/{song_id}/status", api_status, methods=["GET"]),
        Route("/api/music/song-art/{song_id}/images", api_images, methods=["GET"]),
        Route("/api/music/song-art/{song_id}/image", api_image, methods=["GET"]),
    ]

domain_registry.register_atelier_song_art_hooks(on_job_finished_fn=on_atelier_job_finished)
