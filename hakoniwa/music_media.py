"""音栖歌词与封面多源补齐（2026-11-11，对齐音栖 Android 客户端）。

云端 115 挂载曲库里的音频本身不嵌歌词标签（Navidrome 本地歌词命中为 0），另有部分新入库或 Apple Music 元数据专辑
在网关本地目录没有 sidecar 封面。这里对齐音栖 Android 的做法：
1. 歌词：虹夏手写的日文（source=nijika，各行正文经 NFKC 后有假名或汉字，含半角假名和扩展 A，而且还有内容）一直优先，不参与自动择优，
   也不因过期、刷新或逐字时间更密的自动来源被换掉。没有逐句时间就按纯文本返回，不补时间轴、不逐字。
   手写的若是罗马音，不在这里短路：自动来源有同一首歌的日文逐字词时仍按原来的择优，罗马音不压过日文。
   没有手写词的歌，择优规则不变。
   写上、改掉或删掉日文手写词之后，下一次取词立刻按最新内容来；删掉这行才回到原来的择优，不用等缓存过期。
   正在跑的自动查询写回时也不会盖掉日文手写词。
   没有手写词时：曲库自带词是底，缓存或外面那份核对得上且更好（有时间轴、逐字时间或译文）才换；曲库没词时用未过期缓存，
   否则按标题、歌手、专辑、时长向自家歌词网关、网易云与 LRCLIB 核对后缓存。
2. 封面：先走网关 getCoverArt（支持多碟 dc-xxx:1_0 与 pending 短重试，单曲 mf-xxx 自动回退其专辑 al-xxx）；
   仍 404 时读同机 navidrome.db 已有的官方封面地址（mzstatic / music.126.net 等），再兜底网易云与 iTunes 官方封面并缓存。"""

from __future__ import annotations

import asyncio
import hashlib
import math
import os
import secrets
import time
import json
import re
import sqlite3
import unicodedata
import urllib.parse as U
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import asyncpg
import httpx

from . import music, viewer
from . import music_lyrics_check as lyrics_check
from . import music_lyrics_extra as lyrics_extra
from . import music_title_clean as title_clean
from .music_lyrics_match import (
    ARTIST_ALIASES,
    COVER_ORIGIN_RE,
    COVERISH_RE,
    EXPLICIT_COVER_RE,
    FEATURED_RE,
    KATAKANA_ICHI_RE,
    LOOSE_ARTIST_DURATION,
    LOOSE_COVER_DURATION,
    LOOSE_MIN_LINES,
    LOOSE_SAME_LYRICS,
    LOOSE_TITLE_DURATION,
    LOOSE_TITLE_MIN,
    SUFFIX_TAG_RE,
    _artist_match_keys,
    _artist_set,
    _clean_title,
    _explicit_cover,
    _has_distinctive_title,
    _is_self_performance,
    _live_event_matches,
    _recording_profile,
    _recording_profile_for_track,
    _track_title_matches,
    _track_version_conflict,
    artist_aliases_for,
    artists_match,
    canonical_artist,
    compatible_lyric_candidate,
    extract_title_info,
    fix_title,
    loose_lyric_candidate,
    lyric_queries,
    manual_lyric_candidate,
    norm,
    split_artists,
    title_has_performance_suffix,
    title_matches,
    version_conflict,
)
from .music_lyrics_timeline import (
    LOCAL_JUNK_LINES,
    MAX_WORDS_PER_LINE,
    PURE_MUSIC_TEXTS,
    SAME_TEXT,
    YRC_LINE_RE,
    YRC_WORD_RE,
    _CREDIT_LINE,
    _PURE_MUSIC_LINE,
    _align_to_local,
    _aligned_line_deltas,
    _aligned_line_pairs,
    _borrow_subs,
    _coverage,
    _doc_anchor,
    _dur_fit,
    _handwritten_doc,
    _has_words,
    _is_meaningful_lyrics,
    _is_pure_music_line,
    _line_deltas,
    _line_words,
    _local_is_translation,
    _lyric_quality,
    _meaningful_timed_lines,
    _merge_translations,
    _nd_line,
    _pair_translation,
    _reconcile_netease_yrc_with_lrc,
    _same_lyrics,
    _script_mix,
    _shift_lines,
    _subs_by_text,
    _text_overlap,
    _tight_time_agree,
    _time_relation,
    _time_shift,
    _verified_word_shift,
    combine_words_and_subs,
    parse_netease_lyrics,
    parse_yrc_text,
    upgrade_local_lyrics,
)
from .config import get_settings
from .streams import publish_space_event

def _user_agent() -> str:
    return f"Hakoniwa-Yinqi/1.0 ({get_settings().origin})"
NETEASE_HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://music.163.com/"}
MAX_IMAGE_BYTES = 6 * 1024 * 1024

HIT_SYNCED_TTL = timedelta(days=30)
HIT_PLAIN_TTL = timedelta(days=3)
COVER_HIT_TTL = timedelta(days=30)
MISS_TTL = timedelta(hours=6)
LOCAL_MISS_TTL = timedelta(days=7)
ERROR_TTL = timedelta(minutes=2)
MANUAL_TTL = timedelta(days=365)
MANUAL_SOURCES = ("nijika", "user")   # 手写的词：虹夏写的、用户自己从候选里选的
LYRICS_FMT = 8          # 2 = 行里可能带逐字时间（d、w）；3 = 2026-11-12 接上了自家的逐字歌词网关；4 = 2026-11-13 几个来源聚合择优（多了 LDDC）；
                        # 5 = 同日按线上 60 首实测调过择优和「自带词换不换」的规则；6 = 2026-11-28 修复 QQ 音乐逐字/中译，并接入 AMLL 逐字库与 PetitLyrics；
                        # 7 = 2026-11-28 AMLL TTML 保留双人对唱（duet）与背景和声逐字（bg）；
                        # 8 = 2026-12-13 网易云 YRC/LRC 同源对账纠偏与多源逐字轴严格同版对齐校验。
                        # 缓存里格式更旧的会重查一次，好把逐字时间、对唱与和声补上；重查没拿到更好的就原样留着
_CHECK_RETRY_AT: dict[str, datetime] = {}         # 模型核对没成（没接上、额度用完）：过一会儿再试，不每次放都去问
CHECK_RETRY = timedelta(minutes=30)
CHECK_NONE_NOTE = "AI 核对：找到的几份词都不像这首歌的，可以点「歌词选项 → 换一份歌词」自己挑"
PURE_INSTRUMENTAL_NOTE = "纯音乐，无歌词"
OLD_UNSYNCED_COVER_NOTE = "这一版是翻唱或现场，不跟唱"
_INST_NOTE_RE = re.compile(r"(?i)纯音乐|純音樂|伴奏|器乐|器樂|\binstrumental\b|off[\s-]?vocal")
INSTRUMENTAL_TITLE_RE = re.compile(
    r"(?i)(?:[（(【\[]\s*|\b|[-–—]\s*)(?:instrumental(?:\s+ver(?:sion)?\.?)?|off[\s-]?vocal(?:\s+ver(?:sion)?\.?)?"
    r"|original\s+karaoke|karaoke|オリジナル[・･\s]*カラオケ|カラオケ|伴奏)(?:\s*[)）】\]]|\b|$)"
)
_UPGRADE_RETRY_AT: dict[str, datetime] = {}      # 重查时外面的服务出错：过两分钟再试，不每次打开都去撞

COVER_REF_RE = re.compile(r"^(?:(mf|al|dc|ar|pl)-)?([A-Za-z0-9.\-]+?)(?::(\d+))?(?:_[0-9a-fA-F]+)?$")

IMAGE_HOST_SUFFIXES = (".mzstatic.com", ".music.126.net", ".archive.org", ".kuwo.cn", ".ytimg.com", ".gtimg.cn")
IMAGE_HOSTS = {"y.gtimg.cn", "coverartarchive.org", "archive.org", "i.scdn.co", "i.ytimg.com"}

_LYRIC_FLIGHTS: dict[str, asyncio.Future[dict[str, Any]]] = {}
_COVER_FLIGHTS: dict[str, asyncio.Future[tuple[bytes, str]]] = {}
LYRIC_RACE_GRACE = 1.2          # 任一高优源快速返回带时间轴的严格命中后，给其余在飞慢源的宽限期（秒）
_LYRIC_BG_TASKS: set[asyncio.Task[Any]] = set()



# 手写（虹夏或用户）且至少一行 text 有正文。译文、逐字不算；删成空白的手写行不算非空。
# 2026-11-23 Wave G：废除百行日文码位 SQL 围墙，所有非空手写歌词（无论日文、英文、中文、罗马音）一律受保护不被自动覆盖。
_NONEMPTY_HANDWRITTEN_SQL = """(
    music_lyrics_cache.source IN ('nijika', 'user')
    AND EXISTS (
        SELECT 1
        FROM jsonb_array_elements(
            CASE WHEN jsonb_typeof(music_lyrics_cache.lines) = 'array'
                 THEN music_lyrics_cache.lines ELSE '[]'::jsonb END
        ) AS elem
        WHERE jsonb_typeof(elem) = 'object'
          AND btrim(COALESCE(elem->>'text', '')) <> ''
    )
)"""

_AUTO_LYRICS_MAY_REPLACE = f"NOT {_NONEMPTY_HANDWRITTEN_SQL}"
_EMPTY_RESULT_MAY_REPLACE = f"NOT {_NONEMPTY_HANDWRITTEN_SQL}"


async def _fetch_nd_lyrics(
    http: httpx.AsyncClient,
    url: str,
    token: str,
    track: dict[str, Any],
    *,
    source: str = "nd-lyrics",
    timeout: float = 12.0,
    include_manual: bool = False,
) -> tuple[dict[str, Any] | None, int, bool]:
    """自家的歌词网关（协议 bilimusic-lddc-lyrics-v1）：OCI 同机的 Apple Music 网关（source="nd-lyrics"）和
    Mac mini 上的 LDDC 聚合服务（source="lddc"，一次给 QQ、酷狗、网易几家的候选）都说这个协议。
    过了门禁的候选都交出去：最好的一份是返回值，其余的挂在它的 "alts" 上，由 resolve_lyrics 放在一起择优。"""
    endpoint = url.rstrip("/") + "/v1/lyrics/resolve"
    base, feats, origins = extract_title_info(track.get("title") or "")
    names = split_artists(track.get("artist") or "") + feats
    all_names = list(dict.fromkeys(names + [al for n in names for al in artist_aliases_for(n)] + origins))[:8]
    dur_ms = int(round(float(track.get("duration") or 0) * 1000))
    raw_title = str(track.get("title") or "")
    orig_raw_title = str(track.get("raw_title") or "")
    raw_no_cover = SUFFIX_TAG_RE.sub("", _clean_title(orig_raw_title or raw_title)).strip()
    primary_title = base or raw_title
    aliases = [x for x in dict.fromkeys((orig_raw_title, raw_no_cover, raw_title)) if x and x != primary_title]
    body: dict[str, Any] = {
        "schema": "bilimusic-lddc-lyrics-v1",
        "requestID": f"nd:{track.get('id') or ''}",
        "title": primary_title,
        "artists": all_names,
        "aliases": aliases,
        "album": track.get("album") or "",
        "requireDurationMatch": False,
        "maxCandidates": 8,
        "manualSelection": bool(include_manual),
    }
    if 1000 <= dur_ms <= 7_200_000:
        body["durationMilliseconds"] = dur_ms
        body["requireDurationMatch"] = not include_manual
    try:
        r = await http.post(endpoint, json=body, headers={"Authorization": f"Bearer {token}", "User-Agent": _user_agent()}, timeout=timeout)
        if r.status_code != 200:
            return None, 0, True
        env = r.json()
    except (httpx.HTTPError, ValueError):
        return None, 0, True
    if env.get("schema") != "bilimusic-lddc-lyrics-v1":
        return None, 0, False
    scored: list[tuple[tuple[int, int, int, float], dict[str, Any]]] = []
    spares: list[dict[str, Any]] = []
    self_rows: list[tuple[tuple[int, int, int, float], dict[str, Any]]] = []
    manual_docs: list[dict[str, Any]] = []
    for c in env.get("candidates") or []:
        if not isinstance(c, dict):
            continue
        cand_title = str(c.get("title") or "")
        cand_artist = str(c.get("artist") or "")
        cand_album = str(c.get("album") or "")
        cand_id = str(c.get("id") or c.get("trackId") or c.get("songId") or "")
        timed = c.get("timingKind") != "none"
        cand_dur = float(c.get("durationSeconds") or 0)
        raw_lines = c.get("lyricLines") or []
        trans_raw = [{"t": tr.get("startMilliseconds"), "text": tr.get("text") or ""} for tr in (c.get("translationLines") or []) if isinstance(tr, dict)]
        lines = [_nd_line(ln, timed) for ln in raw_lines if isinstance(ln, dict) and str(ln.get("text") or "").strip()]
        if not _is_meaningful_lyrics(lines):
            continue
        if timed:
            lines.sort(key=lambda x: int(x["t"] or 0))
            lines = _merge_translations(lines, trans_raw)
        track_dur = float(track.get("duration") or 0)
        cand_dur_diff = round(abs(cand_dur - track_dur), 3) if (track_dur > 0 and cand_dur > 0) else None
        meta = {"match_title": cand_title, "match_artist": cand_artist, "match_album": cand_album, "match_id": cand_id}
        if _is_self_performance(track, cand_title, cand_artist):
            ok_self, score_self = compatible_lyric_candidate(
                track, cand_title, cand_artist, cand_dur, synced=timed, cand_album=cand_album, cand_source_id=cand_id,
            )
            if ok_self:
                item_self: dict[str, Any] = {"synced": timed, "lines": lines, "source": source, "rank": score_self[0], "version_match": "same_version"} | meta
                if cand_dur_diff is not None:
                    item_self["dur_diff"] = cand_dur_diff
                scored.append((score_self, item_self))
                continue
            basis, diff = loose_lyric_candidate(track, cand_title, cand_artist, cand_dur, cand_album=cand_album)
            if basis and len(lines) >= LOOSE_MIN_LINES:
                self_rows.append(((-1, 0, 0, -abs(diff)), {"synced": timed, "lines": lines, "source": source, "rank": 0, "basis": "self"} | meta))
                continue
            if include_manual and len(manual_docs) < 4 and len(lines) >= LOOSE_MIN_LINES:
                vm, note, _mdiff = manual_lyric_candidate(track, cand_title, cand_artist, cand_dur, cand_album=cand_album)
                if vm:
                    manual_docs.append({"synced": timed, "lines": lines, "source": source, "rank": 0, "manual_only": True, "version_match": vm, "note": note} | meta)
            continue
        ok, score = compatible_lyric_candidate(
            track, cand_title, cand_artist, cand_dur, synced=timed, cand_album=cand_album, cand_source_id=cand_id,
        )
        if not ok:
            if include_manual and len(manual_docs) < 4 and len(lines) >= LOOSE_MIN_LINES:
                vm, note, _mdiff = manual_lyric_candidate(track, cand_title, cand_artist, cand_dur, cand_album=cand_album)
                if vm:
                    manual_docs.append({"synced": timed, "lines": lines, "source": source, "rank": 0, "manual_only": True, "version_match": vm, "note": note} | meta)
                    continue
            # 歌名、歌手没对上（Apple Music 常给罗马字歌名：「満ちてゆく」写成 Michi Teyu Ku），但时长一致、带逐字时间：
            # 先留着（标成待核对），回头拿它的歌词和别的来源严格核对过的那份比，是同一份词才用（resolve_lyrics 里）
            if len(spares) < 3 and c.get("timingKind") == "word" and track_dur > 0 and abs(cand_dur - track_dur) <= 2.5 and any(ln.get("w") for ln in lines):
                spare_item: dict[str, Any] = {"synced": True, "lines": lines, "source": source, "unverified": True, "rank": 0}
                if cand_dur_diff is not None:
                    spare_item["dur_diff"] = cand_dur_diff
                spares.append(spare_item)
            continue
        item_ok: dict[str, Any] = {"synced": timed, "lines": lines, "source": source, "rank": score[0], "version_match": "same_version"} | meta
        if cand_dur_diff is not None:
            item_ok["dur_diff"] = cand_dur_diff
        scored.append((score, item_ok))
    src_errors = env.get("sourceErrors") or []
    had_err = len(src_errors) >= 3
    scored.sort(key=lambda x: x[0], reverse=True)
    self_rows.sort(key=lambda x: x[0], reverse=True)
    docs = [d for _, d in scored] + spares
    self_docs = [d for _, d in self_rows]
    if not docs:
        docs = self_docs
    elif self_docs:
        docs = docs + self_docs
    if manual_docs:
        docs = docs + manual_docs
    if not docs:
        return None, 0, had_err
    head, rest = docs[0], docs[1:]
    if rest:
        head["alts"] = rest
    return head, int(head.pop("rank", 0)), had_err


async def _netease_payload(http: httpx.AsyncClient, sid: str, online: Any = None) -> tuple[dict[str, Any] | None, bool]:
    """取一首网易云歌曲的歌词原文。返回 (内容, 是否出错)。"""
    payload: dict[str, Any] | None = None
    if online is not None:
        try:
            payload = await online._call("GET", "/cloud-lyrics", params={"id": sid})
        except Exception:
            payload = None
    if payload is not None:
        return payload, False
    try:
        lr = await http.get("https://music.163.com/api/song/lyric", params={"id": sid, "lv": "-1", "kv": "-1", "tv": "-1"},
                            headers=NETEASE_HEADERS, timeout=8.0)
        if lr.status_code == 200:
            return lr.json(), False
        return None, True
    except (httpx.HTTPError, ValueError):
        return None, True


def _loose_result(
    parsed: dict[str, Any],
    basis: str,
    artist: str,
    name: str,
    source: str,
    *,
    album: str = "",
    match_id: str = "",
) -> dict[str, Any]:
    """退一档的歌词。artist：同一位歌手的另一个版本，保留时间轴。
    title：非现场翻唱按纯歌名找到的原曲，原曲带时间轴时保留跟唱（2026-11-16 用户决议 ref：时间差由用户点「校准」手动微调）。"""
    extra = {"match_title": name, "match_artist": artist, "match_album": album, "match_id": match_id}
    if basis == "artist":
        return parsed | extra | {
            "source": source,
            "basis": "artist",
            "version_match": "other_version",
            "note": "这是同一首歌另一个版本的歌词，时间可能差几秒，可以用提前、延后对一下",
        }
    if parsed.get("synced"):
        return parsed | extra | {
            "source": source,
            "basis": "title",
            "version_match": "original",
            "note": f"按歌名找到的原曲歌词（来自 {artist}《{name}》），时间可能差几秒，点「校准」可提前或延后",
        }
    lines = [{"t": None, "text": ln.get("text") or ""} | ({"sub": ln["sub"]} if ln.get("sub") else {}) for ln in parsed["lines"]]
    return {
        "synced": False,
        "lines": lines,
        "source": source,
        "basis": "title",
        "version_match": "original",
        "note": f"按歌名找到的原曲歌词（来自 {artist}《{name}》），这一份没有时间轴，不跟唱",
    } | extra


def _rank_key(_track: dict[str, Any], doc: dict[str, Any] | None, rank: int) -> tuple[int, ...]:
    """主干（origin/main）：没有 basis 的严格命中永远排在退一档前面。
    翻唱也不把只凭歌名的结果抬到严格命中同一档。演唱者自己的兜底（basis=self）再低一档，
    只有没有更合适的结果时才用。"""
    if not doc or not doc.get("lines") or doc.get("manual_only"):
        return (-1, -1, 0, 0, 0)
    basis = str(doc.get("basis") or "")
    if basis == "self":
        tier = 0
    elif basis:
        tier = 1
    else:
        tier = 2
    return (tier,) + _lyric_quality(doc, rank)


async def _online_song_meta(sid: str, online: Any) -> dict[str, Any]:
    if online is None:
        raise music.MusicError("在线音乐服务未连接，取不到歌曲信息")
    ref = music.online_ref(sid)
    try:
        meta = await online.candidate_meta(ref)
    except Exception as exc:
        raise music.MusicError(f"取不到在线歌曲信息：{exc}") from exc
    return {
        "id": sid,
        "title": str(meta.get("title") or meta.get("name") or ""),
        "artist": str(meta.get("artist") or ""),
        "album": str(meta.get("album") or ""),
        "duration": float(meta.get("duration") or 0),
    }


async def _fetch_netease_lyrics(
    http: httpx.AsyncClient,
    track: dict[str, Any],
    online: Any = None,
    *,
    include_manual: bool = False,
) -> tuple[dict[str, Any] | None, int, bool]:
    failed = False
    tried_ids: set[str] = set()
    best_doc: dict[str, Any] | None = None
    best_rank = 0
    extra_alts: list[dict[str, Any]] = []
    raw_tid = str(track.get("id") or "")
    if raw_tid.startswith("online:netease:"):
        ne_direct = raw_tid.split(":", 2)[-1]
        if ne_direct.isdigit():
            tried_ids.add(ne_direct)
            payload, err = await _netease_payload(http, ne_direct, online)
            failed = failed or err
            parsed = parse_netease_lyrics(payload) if payload else None
            if parsed:
                doc = parsed | {
                    "source": "netease",
                    "same_provider": True,
                    "dur_diff": 0.0,
                    "version_match": "same_version",
                    "match_title": str(track.get("title") or ""),
                    "match_artist": str(track.get("artist") or ""),
                    "match_album": str(track.get("album") or ""),
                    "match_id": f"netease:{ne_direct}",
                }
                if doc.get("synced") and not include_manual:
                    return doc, 2, failed
                best_doc, best_rank = doc, 2
    loose: dict[str, tuple[int, int, str, str, str]] = {}           # sid → (优先级, 名次, 歌名, 歌手, 专辑)
    titled: dict[str, str] = {}                                     # 歌名对得上的全部候选 → 歌手（判重名不同歌用）
    self_loose: dict[str, tuple[int, str, str, str]] = {}           # 严格核对没过的翻唱自己 → (名次, 歌名, 歌手, 专辑)
    manual_pool: dict[str, tuple[int, int, str, str, str, str, str]] = {}  # sid → (优先级, 名次, vm, note, 歌名, 歌手, 专辑)
    for q in lyric_queries(track):
        try:
            r = await http.get(
                "https://music.163.com/api/cloudsearch/pc",
                params={"s": q, "type": "1", "limit": "30", "offset": "0"},
                headers=NETEASE_HEADERS,
                timeout=8.0,
            )
            if r.status_code != 200:
                failed = True
                continue
            songs = ((r.json().get("result") or {}).get("songs")) or []
        except (httpx.HTTPError, ValueError):
            failed = True
            continue
        eligible: list[tuple[tuple[int, int, int, float], str, str, str, str]] = []
        for s in songs:
            if not isinstance(s, dict):
                continue
            sid = str(s.get("id") or "")
            if not sid.isdigit() or sid in tried_ids:
                continue
            ar = s.get("ar") or s.get("artists") or []
            artist = " / ".join(str(a.get("name") or "") for a in ar if isinstance(a, dict) and a.get("name"))
            name = str(s.get("name") or "")
            al_obj = s.get("al") or s.get("album") or {}
            album = str(al_obj.get("name") or "") if isinstance(al_obj, dict) else ""
            aliases = [str(x) for x in (s.get("alia") or s.get("alias") or []) if str(x or "").strip()]
            dur_s = float(s.get("dt") or s.get("duration") or 0) / 1000.0
            if _is_self_performance(track, name, artist, aliases):
                ok_self, score_self = compatible_lyric_candidate(
                    track, name, artist, dur_s, synced=True, cand_album=album, cand_aliases=aliases, cand_source_id=sid,
                )
                if ok_self:
                    eligible.append((score_self, sid, name, artist, album))
                    continue
                if sid not in self_loose:
                    basis, _diff = loose_lyric_candidate(track, name, artist, dur_s, cand_album=album, cand_aliases=aliases)
                    if basis:
                        self_loose[sid] = (len(self_loose), name, artist, album)
                        continue
                if include_manual and sid not in manual_pool:
                    vm, note, _mdiff = manual_lyric_candidate(track, name, artist, dur_s, cand_album=album, cand_aliases=aliases)
                    if vm:
                        manual_pool[sid] = (0 if vm == "other_version" else 1, len(manual_pool), vm, note, name, artist, album)
                continue
            ok, score = compatible_lyric_candidate(
                track, name, artist, dur_s, synced=True, cand_album=album, cand_aliases=aliases, cand_source_id=sid,
            )
            if ok:
                eligible.append((score, sid, name, artist, album))
                continue
            if sid not in titled and _track_title_matches(track, name, aliases)[0] and not _track_version_conflict(track, name, album):
                titled[sid] = artist
            basis, _diff = loose_lyric_candidate(track, name, artist, dur_s, cand_album=album, cand_aliases=aliases)
            if basis and sid not in loose:
                loose[sid] = (0 if basis == "artist" else 1, len(loose), name, artist, album)
            elif include_manual and sid not in manual_pool:
                vm, note, _mdiff = manual_lyric_candidate(track, name, artist, dur_s, cand_album=album, cand_aliases=aliases)
                if vm:
                    prio = 0 if vm == "other_version" else (1 if vm == "suspected" else 2)
                    manual_pool[sid] = (prio, len(manual_pool), vm, note, name, artist, album)
        eligible.sort(key=lambda x: x[0], reverse=True)
        for score, sid, name, artist, album in eligible[:4]:
            tried_ids.add(sid)
            payload, err = await _netease_payload(http, sid, online)
            failed = failed or err
            if not payload:
                continue
            parsed = parse_netease_lyrics(payload)
            if not parsed:
                continue
            doc = parsed | {
                "source": "netease",
                "version_match": "same_version",
                "match_title": name,
                "match_artist": artist,
                "match_album": album,
                "match_id": f"netease:{sid}",
            }
            if score[3] <= 0 and float(track.get("duration") or 0) > 0:
                doc["dur_diff"] = round(abs(score[3]), 3)
            if best_doc and best_doc.get("same_provider") and best_doc.get("synced"):
                if include_manual:
                    extra_alts.append(doc | {"rank": score[0]})
            elif _lyric_quality(doc, score[0]) > _lyric_quality(best_doc, best_rank):
                if include_manual and best_doc is not None:
                    extra_alts.append(best_doc | {"rank": best_rank})
                best_doc, best_rank = doc, score[0]
            elif include_manual:
                extra_alts.append(doc | {"rank": score[0]})
            if best_doc and best_doc.get("synced") and best_rank >= 2 and not include_manual:
                return best_doc, best_rank, failed
        if best_doc and best_doc.get("synced") and best_rank >= 2 and not include_manual:
            return best_doc, best_rank, failed

    got: dict[str, dict[str, Any] | None] = {}

    async def lyrics_of(sid: str) -> dict[str, Any] | None:
        nonlocal failed
        if sid not in got:
            payload, err = await _netease_payload(http, sid, online)
            failed = failed or err
            got[sid] = parse_netease_lyrics(payload) if payload else None
        return got[sid]

    auto_doc: dict[str, Any] | None = best_doc
    auto_rank = best_rank
    if auto_doc is None:
        plain_artist: tuple[dict[str, Any], str, str, str, str] | None = None
        plain_title: tuple[dict[str, Any], str, str, str, str] | None = None
        for sid, (prio, _n, name, artist, album) in sorted(loose.items(), key=lambda kv: kv[1][:2])[:3]:
            if prio > 0 and plain_artist is not None:
                auto_doc = _loose_result(plain_artist[0], "artist", plain_artist[1], plain_artist[2], "netease", album=plain_artist[3], match_id=f"netease:{plain_artist[4]}")
                auto_rank = 0
                break
            parsed = await lyrics_of(sid)
            if not parsed or len(parsed["lines"]) < LOOSE_MIN_LINES:
                continue
            if prio == 0:
                if parsed.get("synced"):
                    auto_doc = _loose_result(parsed, "artist", artist, name, "netease", album=album, match_id=f"netease:{sid}")
                    auto_rank = 0
                    break
                if plain_artist is None:
                    plain_artist = (parsed, artist, name, album, sid)
                continue
            mine = _artist_set(artist)
            others = [s for s, a in titled.items() if s != sid and not (_artist_set(a) & mine)][:2]
            verdicts = [_same_lyrics(parsed["lines"], o["lines"]) for o in [await lyrics_of(s) for s in others] if o]
            if verdicts and not all(verdicts):
                break
            if parsed.get("synced"):
                auto_doc = _loose_result(parsed, "title", artist, name, "netease", album=album, match_id=f"netease:{sid}")
                auto_rank = 0
                break
            if plain_title is None:
                plain_title = (parsed, artist, name, album, sid)
        if auto_doc is None and plain_artist is not None:
            auto_doc = _loose_result(plain_artist[0], "artist", plain_artist[1], plain_artist[2], "netease", album=plain_artist[3], match_id=f"netease:{plain_artist[4]}")
            auto_rank = 0
        if auto_doc is None and plain_title is not None:
            auto_doc = _loose_result(plain_title[0], "title", plain_title[1], plain_title[2], "netease", album=plain_title[3], match_id=f"netease:{plain_title[4]}")
            auto_rank = 0
        if auto_doc is None:
            for sid, (_n, name, artist, album) in sorted(self_loose.items(), key=lambda kv: kv[1][0])[:2]:
                parsed = await lyrics_of(sid)
                if parsed and len(parsed["lines"]) >= LOOSE_MIN_LINES:
                    auto_doc = parsed | {
                        "source": "netease", "basis": "self", "version_match": "other_version",
                        "match_title": name, "match_artist": artist, "match_album": album, "match_id": f"netease:{sid}",
                    }
                    auto_rank = 0
                    break

    manual_docs: list[dict[str, Any]] = []
    if include_manual and manual_pool:
        # 手选候选按「同歌手其他版本 / 疑似同曲 / 原唱候选」各取代表，最多拉 4 份
        ordered_manual = sorted(manual_pool.items(), key=lambda kv: kv[1][:2])
        picked_manual: list[tuple[str, tuple[int, int, str, str, str, str, str]]] = []
        seen_vm: dict[str, int] = {}
        for sid, info in ordered_manual:
            if sid in tried_ids:
                continue
            vm = info[2]
            if seen_vm.get(vm, 0) >= 2:
                continue
            seen_vm[vm] = seen_vm.get(vm, 0) + 1
            picked_manual.append((sid, info))
            if len(picked_manual) >= 4:
                break
        for sid, (_prio, _n, vm, note, name, artist, album) in picked_manual:
            parsed = await lyrics_of(sid)
            if not parsed or len(parsed["lines"]) < LOOSE_MIN_LINES:
                continue
            manual_docs.append(parsed | {
                "source": "netease",
                "rank": 0,
                "manual_only": True,
                "version_match": vm,
                "note": note,
                "match_title": name,
                "match_artist": artist,
                "match_album": album,
                "match_id": f"netease:{sid}",
            })
    all_alts = extra_alts + manual_docs
    if auto_doc is not None:
        if all_alts:
            auto_doc = dict(auto_doc)
            auto_doc["alts"] = list(auto_doc.get("alts") or []) + all_alts
        return auto_doc, auto_rank, failed
    if all_alts:
        head, rest = all_alts[0], all_alts[1:]
        if rest:
            head["alts"] = rest
        return head, int(head.pop("rank", 0)), failed
    return None, 0, failed


async def _fetch_lrclib_lyrics(
    http: httpx.AsyncClient,
    track: dict[str, Any],
    *,
    include_manual: bool = False,
) -> tuple[dict[str, Any] | None, int, bool]:
    failed = False
    best_doc: dict[str, Any] | None = None
    best_rank = 0
    best_score: tuple[int, int, int, float] = (-1, 0, 0, -9999.0)
    loose_rows: list[tuple[int, int, int, str, dict[str, Any], str, str, str, str]] = []
    titled: list[tuple[str, dict[str, Any]]] = []
    self_rows: list[tuple[float, dict[str, Any], str, str, str, str]] = []
    manual_docs: list[dict[str, Any]] = []
    seen_manual_keys: set[tuple[str, str, str]] = set()
    for q in lyric_queries(track)[:4]:
        try:
            r = await http.get("https://lrclib.net/api/search", params={"q": q}, headers={"User-Agent": _user_agent()}, timeout=8.0)
            if r.status_code != 200:
                failed = True
                continue
            rows = r.json()
        except (httpx.HTTPError, ValueError):
            failed = True
            continue
        if not isinstance(rows, list):
            continue
        for c in rows[:40]:
            if not isinstance(c, dict) or c.get("instrumental"):
                continue
            synced_raw = str(c.get("syncedLyrics") or "").strip()
            plain_raw = str(c.get("plainLyrics") or "").strip()
            if not synced_raw and not plain_raw:
                continue
            parsed = music.parse_lrc_text([synced_raw or plain_raw])
            if not _is_meaningful_lyrics(parsed["lines"]):
                continue
            name = str(c.get("trackName") or "")
            artist = str(c.get("artistName") or "")
            album = str(c.get("albumName") or "")
            cid_str = f"lrclib:{c['id']}" if c.get("id") else ""
            dur = float(c.get("duration") or 0)
            meta = {"match_title": name, "match_artist": artist, "match_album": album, "match_id": cid_str}
            if _is_self_performance(track, name, artist):
                ok_self, score_self = compatible_lyric_candidate(
                    track, name, artist, dur, synced=bool(parsed["synced"]), cand_album=album, cand_source_id=cid_str,
                )
                if ok_self:
                    doc = parsed | {"source": "lrclib", "version_match": "same_version"} | meta
                    if float(track.get("duration") or 0) > 0 and dur > 0:
                        doc["dur_diff"] = round(abs(dur - float(track["duration"])), 3)
                    if _lyric_quality(doc, score_self[0]) > _lyric_quality(best_doc, best_rank) or (
                        _lyric_quality(doc, score_self[0]) == _lyric_quality(best_doc, best_rank) and score_self > best_score
                    ):
                        best_doc, best_rank, best_score = doc, score_self[0], score_self
                    continue
                basis, diff = loose_lyric_candidate(track, name, artist, dur, cand_album=album)
                if basis and len(parsed["lines"]) >= LOOSE_MIN_LINES:
                    self_rows.append((abs(diff), parsed, name, artist, album, cid_str))
                    continue
                if include_manual and len(manual_docs) < 4 and len(parsed["lines"]) >= LOOSE_MIN_LINES:
                    vm, note, _mdiff = manual_lyric_candidate(track, name, artist, dur, cand_album=album)
                    mkey = (name, artist, album)
                    if vm and mkey not in seen_manual_keys:
                        seen_manual_keys.add(mkey)
                        manual_docs.append(parsed | {"source": "lrclib", "rank": 0, "manual_only": True, "version_match": vm, "note": note} | meta)
                continue
            ok, score = compatible_lyric_candidate(
                track, name, artist, dur, synced=bool(parsed["synced"]), cand_album=album, cand_source_id=cid_str,
            )
            if ok:
                doc = parsed | {"source": "lrclib", "version_match": "same_version"} | meta
                if float(track.get("duration") or 0) > 0 and dur > 0:
                    doc["dur_diff"] = round(abs(dur - float(track["duration"])), 3)
                if _lyric_quality(doc, score[0]) > _lyric_quality(best_doc, best_rank) or (
                    _lyric_quality(doc, score[0]) == _lyric_quality(best_doc, best_rank) and score > best_score
                ):
                    best_doc, best_rank, best_score = doc, score[0], score
                continue
            if _track_title_matches(track, name)[0] and not _track_version_conflict(track, name, album):
                titled.append((artist, parsed))
            basis, _diff = loose_lyric_candidate(track, name, artist, dur, cand_album=album)
            if basis and len(parsed["lines"]) >= LOOSE_MIN_LINES:
                loose_rows.append((0 if basis == "artist" else 1, 0 if parsed.get("synced") else 1, len(loose_rows), basis, parsed, name, artist, album, cid_str))
            elif include_manual and len(manual_docs) < 4 and len(parsed["lines"]) >= LOOSE_MIN_LINES:
                vm, note, _mdiff = manual_lyric_candidate(track, name, artist, dur, cand_album=album)
                mkey = (name, artist, album)
                if vm and mkey not in seen_manual_keys:
                    seen_manual_keys.add(mkey)
                    manual_docs.append(parsed | {"source": "lrclib", "rank": 0, "manual_only": True, "version_match": vm, "note": note} | meta)
        if best_doc and best_doc.get("synced") and best_rank >= 2 and not include_manual:
            break

    auto_doc: dict[str, Any] | None = best_doc
    auto_rank = best_rank
    if auto_doc is None:
        ordered = sorted(loose_rows, key=lambda row: (row[0], row[1], row[2]))
        for _prio, _sync_ord, _n, basis, parsed, name, artist, album, cid_str in ordered[:3]:
            if basis == "artist":
                auto_doc = _loose_result(parsed, "artist", artist, name, "lrclib", album=album, match_id=cid_str)
                auto_rank = 0
                break
            mine = _artist_set(artist)
            others = [p for a, p in titled if p is not parsed and not (_artist_set(a) & mine)][:2]
            verdicts = [_same_lyrics(parsed["lines"], o["lines"]) for o in others]
            if verdicts and not all(verdicts):
                break
            auto_doc = _loose_result(parsed, "title", artist, name, "lrclib", album=album, match_id=cid_str)
            auto_rank = 0
            break
    if auto_doc is None and self_rows:
        _diff, parsed, name, artist, album, cid_str = min(self_rows, key=lambda row: row[0])
        auto_doc = parsed | {
            "source": "lrclib", "basis": "self", "version_match": "other_version",
            "match_title": name, "match_artist": artist, "match_album": album, "match_id": cid_str,
        }
        auto_rank = 0
    if auto_doc is not None:
        if manual_docs:
            auto_doc = dict(auto_doc)
            auto_doc["alts"] = list(auto_doc.get("alts") or []) + manual_docs
        return auto_doc, auto_rank, failed
    if manual_docs:
        head, rest = manual_docs[0], manual_docs[1:]
        if rest:
            head["alts"] = rest
        return head, 0, failed
    return None, 0, failed


def _cached_lyric_payload(cached: Any) -> dict[str, Any]:
    lines = cached["lines"] if isinstance(cached["lines"], list) else []
    out = {"synced": bool(cached["synced"]), "lines": lines, "source": cached["source"] or "cache"}
    if cached["note"]:
        out["note"] = cached["note"]
    return out


def _nijika_lines(cached: Any) -> list[dict[str, Any]] | None:
    """手写词的行：虹夏写的（nijika）和用户自己从候选里选的（user）。"""
    if not cached or cached["source"] not in MANUAL_SOURCES:
        return None
    lines = cached["lines"] if isinstance(cached["lines"], list) else []
    return lines or None


def _present_untimed(payload: dict[str, Any], *, duration: float = 0) -> dict[str, Any]:
    """不到两行有开始时间：按纯文本交出去，去掉逐字和行时长，不补一条假时间轴。"""
    lines = payload.get("lines") or []
    timed = beyond = 0
    limit = duration * 1000 + music.LYRIC_CALIBRATION_MS
    for ln in lines:
        t = ln.get("t") if isinstance(ln, dict) else None
        if isinstance(t, (int, float)) and not isinstance(t, bool):
            timed += 1
            # 连续多句超过音频末尾，单曲校准到极限也唱不到。忽略空行和署名。
            if duration > 0 and t > limit:
                text = str(ln.get("text") or "").strip()
                if text and not _CREDIT_LINE.match(text) and not _is_pure_music_line(text) and norm(text) != "end":
                    beyond += 1
    if beyond >= 2:
        payload = payload | {"note": "歌词比当前音频长，暂按纯文本显示"}
    elif timed >= 2:
        return payload
    clean: list[dict[str, Any]] = []
    for ln in lines:
        if not isinstance(ln, dict):
            continue
        item: dict[str, Any] = {"t": None, "text": str(ln.get("text") or "")}
        sub = str(ln.get("sub") or "").strip()
        if sub:
            item["sub"] = sub
        clean.append(item)
    return payload | {"synced": False, "lines": clean}


def manual_lyric_payload(cached: Any) -> dict[str, Any] | None:
    """虹夏或用户手写/选定的非空歌词（不限语言）。有内容就用，过期也不交回自动择优。"""
    lines = _nijika_lines(cached)
    if lines is None:
        return None
    return _present_untimed(_cached_lyric_payload(cached))


async def _read_manual_lyrics(pool: asyncpg.Pool, song_id: str) -> dict[str, Any] | None:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT synced, lines, source, note FROM music_lyrics_cache WHERE song_id=$1",
            song_id,
        )
    return manual_lyric_payload(row)


async def _save_auto_lyrics(
    pool: asyncpg.Pool,
    song_id: str,
    out: dict[str, Any],
    source_tag: str,
    now: datetime,
    ttl: timedelta,
) -> None:
    """把自动择优写进缓存。这首若已有日文手写词，这一次写回整段取消，手写的行、来源、说明都留着。
    没有行的空结果还不能盖掉任何非空的手写词；这个判断和写入是同一条语句。"""
    if not viewer.writes_allowed():
        return
    guard = _EMPTY_RESULT_MAY_REPLACE if not out.get("lines") else _AUTO_LYRICS_MAY_REPLACE
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                f"""INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, checked_at, expires_at, fmt)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                    ON CONFLICT (song_id) DO UPDATE
                    SET synced=EXCLUDED.synced, lines=EXCLUDED.lines, source=EXCLUDED.source, note=EXCLUDED.note,
                        checked_at=EXCLUDED.checked_at, expires_at=EXCLUDED.expires_at, fmt=EXCLUDED.fmt
                    WHERE {guard}""",
                song_id,
                out["synced"],
                out["lines"],
                source_tag,
                out.get("note") or "",
                now,
                now + ttl,
                LYRICS_FMT,
            )


def _judged(verdict: dict[str, Any] | None, doc: dict[str, Any]) -> tuple[str, bool]:
    """一份词在模型的核对里判成了什么、是不是它推荐的那组。按模型给的歌名歌手再查过一轮的，以第二次的判断为准。"""
    if not verdict:
        return "", False
    for v in (verdict.get("after_search"), verdict):
        if not v:
            continue
        label, what, _why = lyrics_check.verdict_of(v, doc)
        if label:
            return what, bool(v.get("pick")) and label == v.get("pick")
    return "", False


def _has_pick(verdict: dict[str, Any] | None) -> bool:
    return bool(verdict and ((verdict.get("after_search") or {}).get("pick") or verdict.get("pick")))


async def _lore_text(pool: asyncpg.Pool, song: dict[str, Any]) -> str:
    """这首歌已经缓存着的资料（不联网）：给模型核对歌词时参考。没有就空着。"""
    from . import music_lore
    try:
        hit = await music_lore.cached(pool, str(song.get("title") or ""), str(song.get("artist") or ""))
    except Exception:  # noqa: BLE001 — 资料读不出来不影响核对
        return ""
    return music_lore.render(hit, limit=6) if hit else ""


async def resolve_lyrics(
    pool: asyncpg.Pool,
    client: music.Client,
    song_id: str,
    *,
    settings: Any = None,
    online: Any = None,
    media_transport: httpx.AsyncBaseTransport | None = None,
    external_enabled: bool = True,
    force: bool = False,
    recheck: bool = False,
    trace: dict[str, Any] | None = None,
    checker: lyrics_check.Checker | None = None,
    want_check: bool = False,
) -> dict[str, Any]:
    """没有日文手写词时：曲库自带的词是底；另外查缓存或走多源自动解析。曲库没词时用外面找到的；曲库有词时，外面那份确实更好
    （有时间轴、有逐字时间或译文）又核对得上才换（upgrade_local_lyrics）。
    日文手写词直接返回，不参与择优，也不因过期、刷新或逐字更密的自动来源被换掉；没有逐句时间就按纯文本，不补时间轴。
    罗马音手写词不短路：自动来源按原来的择优，有日文逐字词就用那份；自动来源没有可用的词时才退回罗马音，空结果不写掉它。
    查询进行中她又写上、改掉或删掉的，这一次收尾和下一次取词都看库里的最新内容。
    force：上次没找到（或出错）的、以及退一档拿到的（带说明的）不等缓存过期，现在就重查。严格对上的不动。日文手写词不重查。
    recheck：不看自动缓存，全部重查（调试用，接口不开放）。日文手写词仍留着。
    trace：传一个空字典进来，会填上这次是怎么选出来的（每个来源查没查到、耗时、池子里有哪些、最后用了谁），只有数量没有歌词。
    checker：带上就让模型核对这一次找到的每一份词（music_lyrics_check.py）：判成别的歌、译文、罗马音的不用，曲库自带的被判错就不当底，
    模型推荐的那份优先；一份都不对时按模型给的歌名歌手再查一轮。候选和上次核对过的一样就沿用上次的判断，不再问。
    want_check：这首还没核对过（或这次找到的候选和核对过的不一样）时，在返回里带 checking=True，由调用方在后台带 checker 再查一遍。
    用户自己挑的、虹夏写的词不经核对（2026-11-16 用户选「自动换」：没亲自挑过的歌，AI 判出显示的是别的歌的词就自动换掉）。"""
    result = await _resolve_lyrics_impl(
        pool, client, song_id, settings=settings, online=online, media_transport=media_transport,
        external_enabled=external_enabled, force=force, recheck=recheck, trace=trace, checker=checker, want_check=want_check,
    )

    # 旧缓存和曲库自带歌词也用同一时长判断，不改动用户选定的版本。
    db = getattr(settings, "navidrome_db", "")
    if db and result.get("synced") and result.get("source") not in MANUAL_SOURCES and not music.is_online_id(song_id):
        info = await asyncio.to_thread(music.song_file_info, db, song_id)
        if info:
            return _present_untimed(result, duration=info.duration)
    return result


async def _resolve_lyrics_impl(
    pool: asyncpg.Pool,
    client: music.Client,
    song_id: str,
    *,
    settings: Any = None,
    online: Any = None,
    media_transport: httpx.AsyncBaseTransport | None = None,
    external_enabled: bool = True,
    force: bool = False,
    recheck: bool = False,
    trace: dict[str, Any] | None = None,
    ignore_manual: bool = False,
    collect: list[dict[str, Any]] | None = None,
    song_override: dict[str, str] | None = None,
    checker: lyrics_check.Checker | None = None,
    want_check: bool = False,
) -> dict[str, Any]:
    """collect：只查不写——把各来源找到的、能用的每一份（含曲库自带的）放进这个列表，不写缓存，也不和别的查询合并。
    song_override：按这里给的歌名、歌手去找（用户在候选面板里改了搜索词）。"""
    sid = music.check_song_id(song_id)
    now_utc = datetime.now(timezone.utc)

    def deliver_manual(payload: dict[str, Any]) -> dict[str, Any]:
        if trace is not None:
            trace["cached"] = True
            trace["picked"] = "nijika"
        return payload

    async with pool.acquire() as conn:
        if not ignore_manual and await conn.fetchval("SELECT 1 FROM music_lyrics_hidden WHERE song_id=$1", sid):
            return {"synced": False, "lines": [], "hidden": True}
        cached = await conn.fetchrow(
            "SELECT synced, lines, source, note, expires_at, fmt FROM music_lyrics_cache WHERE song_id=$1",
            sid,
        )
        stored_check = await lyrics_check.load(conn, sid)
    # 日文手写词盖过曲库和自动来源。外部搜索关着也一样；不参加「再找一次」、旧格式重查，过期也不放回择优。
    manual = None if ignore_manual else manual_lyric_payload(cached)
    if manual is not None:
        return deliver_manual(manual)

    local = {"synced": False, "lines": []} if music.is_online_id(sid) else await client.lyrics(sid)
    # 曲库那一跳的空档里她可能刚写上。手写词不跟曲库的词掺在一起（final 会在对不上时退回曲库）。
    manual = None if ignore_manual else await _read_manual_lyrics(pool, sid)
    if manual is not None:
        return deliver_manual(manual)
    local_doc = (local | {"source": "navidrome"}) if local.get("lines") else None
    if trace is not None:
        trace["local"] = ("有轴" if local.get("synced") else "无轴") if local_doc else ""
    if local_doc is not None and not external_enabled:
        return local_doc

    # 模型核对的结论里，曲库自带的那份是不是被判错了、模型推荐的是不是外面的某一份（判过才有；这一次核对完会更新）
    # 曲库那份判成译文（真是这首的中文翻译）不算错：照 ref「换成原文加译文」去配，配不上就用外面的原文。
    judge = {"local_bad": False, "local_translation": False, "prefer_ext": False}

    def judge_local(v: dict[str, Any] | None) -> None:
        if v is None or local_doc is None or collect is not None:
            return
        what, picked = _judged(v, local_doc)
        judge["local_bad"] = what in lyrics_check.BAD_VERDICTS and what != "translation"
        judge["local_translation"] = what == "translation"
        judge["prefer_ext"] = _has_pick(v) and not picked

    judge_local(stored_check)

    def final(ext: dict[str, Any]) -> dict[str, Any]:
        if local_doc is None:
            return ext
        if judge["local_bad"]:
            # 曲库自带的是别的歌的词：不再拿它兜底。外面也没有对的，就不显示，说一句为什么。
            return ext if ext.get("lines") else ext | {"note": CHECK_NONE_NOTE}
        if judge["local_translation"] and ext.get("lines"):
            return upgrade_local_lyrics(local_doc, ext) or ext
        if judge["prefer_ext"] and ext.get("lines"):
            return ext
        return upgrade_local_lyrics(local_doc, ext) or local_doc

    def check_due(res: dict[str, Any], cands_key: str | None = None, *, skip: bool = False) -> dict[str, Any]:
        """这首还没核对过（或这次的候选和核对过的不一样）：返回里标 checking，调用方在后台带模型再查一遍。"""
        if skip or not want_check or checker is not None or collect is not None or not viewer.writes_allowed() or _CHECK_RETRY_AT.get(sid, now_utc) > now_utc:
            return res
        if res.get("note") == PURE_INSTRUMENTAL_NOTE and not res.get("lines"):
            return res
        if stored_check is not None and (cands_key is None or stored_check.get("cands_key") == cands_key):
            return res
        return dict(res) | {"checking": True}

    cached_doc: dict[str, Any] | None = None
    if cached and cached["source"] not in MANUAL_SOURCES and isinstance(cached["lines"], list) and cached["lines"]:
        cached_doc = _cached_lyric_payload(cached)
    upgrade_from: dict[str, Any] | None = None       # 旧格式的同步歌词或旧版被抹掉时间轴的翻唱缓存：重查一次补时间轴；查不到更好的就原样留着
    stale_cover = False
    # 手写行即使是空的（刚删掉）也不当自动缓存用，好让下一次立刻重选，不用等过期。
    if cached and cached["source"] not in MANUAL_SOURCES and cached["expires_at"] > now_utc and not recheck:
        lines = cached["lines"] if isinstance(cached["lines"], list) else []
        hit = {"synced": bool(cached["synced"]), "lines": lines, "source": cached["source"] or "cache"} | ({"note": cached["note"]} if cached["note"] else {})
        stale_fmt = external_enabled and int(cached["fmt"] or 1) < LYRICS_FMT and _UPGRADE_RETRY_AT.get(sid, now_utc) <= now_utc
        stale_cover = (
            external_enabled
            and not bool(cached["synced"])
            and OLD_UNSYNCED_COVER_NOTE in str(cached["note"] or "")
            and _UPGRADE_RETRY_AT.get(sid, now_utc) <= now_utc
        )
        if stale_fmt or stale_cover:
            upgrade_from = hit
        # force（再找一次）只重查没找到的和退一档拿到的（带说明的）；严格对上的不动
        elif not force or (lines and not cached["note"]):
            if trace is not None:
                trace["cached"] = True
            return check_due(final(hit))
    elif (
        cached_doc is not None
        and cached is not None
        and bool(cached["synced"])
        and not cached["note"]
        and not recheck
        and collect is None
        and not song_override
    ):
        # 已验证严格命中的同步缓存过期重查时：若上游查不到新同版，保留原已验证好词，不覆盖成空或错版
        upgrade_from = cached_doc

    if not external_enabled:
        return local

    existing = None if collect is not None else _LYRIC_FLIGHTS.get(sid)
    if existing is not None:
        auto = await asyncio.shield(existing)
        if ignore_manual:
            return auto
        manual = await _read_manual_lyrics(pool, sid)
        if manual is not None:
            return deliver_manual(manual)
        return final(auto)

    loop = asyncio.get_running_loop()
    fut: asyncio.Future[dict[str, Any]] = loop.create_future()
    if collect is None:
        _LYRIC_FLIGHTS[sid] = fut
    try:
        song = (await _online_song_meta(sid, online)) if music.is_online_id(sid) else (await client.song(sid))
        raw_title = fix_title(song.get("title") or "")
        song = song | {"title": raw_title}
        # 曲目明确标明为伴奏 / Instrumental / カラオケ，且无曲库内嵌词：直接判纯音乐，不抓人声词、不问 AI。
        # 用户手写词已在前面优先返回；手动打开「换一份歌词」(collect) 或改搜词 (song_override) 照常允许搜索。
        if collect is None and not song_override and local_doc is None and INSTRUMENTAL_TITLE_RE.search(raw_title):
            out = {"synced": False, "lines": [], "note": PURE_INSTRUMENTAL_NOTE}
            await _save_auto_lyrics(pool, sid, out, "miss", datetime.now(timezone.utc), HIT_SYNCED_TTL)
            manual_now = await _read_manual_lyrics(pool, sid)
            fut.set_result(out)
            if not ignore_manual and manual_now is not None:
                return deliver_manual(manual_now)
            return out
        if song_override:
            song = song | {k: v for k, v in song_override.items() if v}
        else:
            # 视频标题（「【歌ってみた】… by 花譜」）先洗成干净的歌名再去找词；洗不出来就照原样（music_title_clean.py）
            # 同时保留 raw_title，避免清洗去掉「at I SCREAM LIVE」等现场后缀后匹配不到曲库原样收录的条目。
            try:
                cleaned = await title_clean.resolve(pool, raw_title, song.get("artist") or "", checker)
            except Exception:
                cleaned = title_clean.rule_clean(raw_title, song.get("artist") or "")
            if cleaned:
                cleaned_title = title_clean.search_title(cleaned)
                song = song | {"title": cleaned_title}
                if norm(raw_title) and norm(raw_title) != norm(cleaned_title):
                    song["raw_title"] = raw_title
                if trace is not None:
                    trace["title_clean"] = {"title": song["title"], "by": cleaned.get("by")}
        if trace is not None:
            trace["duration"] = float(song.get("duration") or 0)
            trace["sources"] = []

        async def timed(name: str, coro: Any) -> tuple[dict[str, Any] | None, int, bool]:
            """跑一个来源，顺便记下它这次有没有结果、出没出错、花了多久。"""
            t0 = time.monotonic()
            row = {"name": name, "docs": 0, "error": False, "ms": 0}
            try:
                out = await coro
                row["docs"] = (1 + len((out[0] or {}).get("alts") or [])) if out[0] else 0
                row["error"] = bool(out[2])
                return out
            except BaseException as exc:
                row["error"] = True
                row["exception"] = type(exc).__name__
                raise
            finally:
                row["ms"] = int((time.monotonic() - t0) * 1000)
                if trace is not None:
                    trace["sources"].append(row)

        def _collect_task_results(items: list[Any]) -> tuple[list[tuple[dict[str, Any], int]], bool]:
            failed = False
            rows: list[tuple[dict[str, Any], int]] = []
            for item in items:
                if isinstance(item, BaseException):
                    failed = True
                    continue
                doc, rank, err = item
                failed = failed or err
                if doc and doc.get("lines"):
                    rows.append((doc, rank))
                    for alt in doc.pop("alts", None) or []:        # 网关一次给的其余候选：一起进池子
                        if alt.get("lines"):
                            rows.append((alt, int(alt.pop("rank", 0))))
            return rows, failed

        def _has_fast_good(rows: list[tuple[dict[str, Any], int]]) -> bool:
            for doc, rank in rows:
                if not doc or doc.get("unverified") or doc.get("basis") or doc.get("manual_only"):
                    continue
                if doc.get("synced") and len(doc.get("lines") or []) >= 2 and rank >= 1:
                    return True
            return False

        async def fetch_round(
            s: dict[str, Any], *, race: bool = False, include_manual: bool = False,
        ) -> tuple[list[tuple[dict[str, Any], int]], bool, list[asyncio.Task[Any]], httpx.AsyncClient | None]:
            """按这首歌（或模型建议的歌名歌手）去各来源查一轮：返回 (找到的每一份词和它的歌手对得多准, 有没有来源出错, 仍在飞的慢源任务, 未关闭的 http)。"""
            http = httpx.AsyncClient(transport=media_transport, follow_redirects=False, trust_env=False)
            tasks: list[asyncio.Task[tuple[dict[str, Any] | None, int, bool]]] = []
            lyr_url = str(getattr(settings, "music_lyrics_url", "") or "").strip()
            lyr_tok_obj = getattr(settings, "music_lyrics_token", None)
            lyr_tok = lyr_tok_obj.get_secret_value().strip() if lyr_tok_obj else ""
            if lyr_url and lyr_tok:
                tasks.append(asyncio.create_task(timed("nd-lyrics", _fetch_nd_lyrics(http, lyr_url, lyr_tok, s, include_manual=include_manual))))
            lddc_url = str(getattr(settings, "music_lddc_url", "") or "").strip()
            lddc_tok_obj = getattr(settings, "music_lddc_token", None)
            lddc_tok = lddc_tok_obj.get_secret_value().strip() if lddc_tok_obj else ""
            if lddc_url and lddc_tok:        # 它自己要去问三家，慢一些：多等一会儿
                tasks.append(asyncio.create_task(timed("lddc", _fetch_nd_lyrics(http, lddc_url, lddc_tok, s, source="lddc", timeout=20.0, include_manual=include_manual))))
            tasks.append(asyncio.create_task(timed("netease", _fetch_netease_lyrics(http, s, online=online, include_manual=include_manual))))
            tasks.append(asyncio.create_task(timed("lrclib", _fetch_lrclib_lyrics(http, s, include_manual=include_manual))))
            tasks.append(asyncio.create_task(timed("amll", lyrics_extra.fetch_amll_lyrics(
                http,
                s,
                user_agent=_user_agent(),
                use_cache=(media_transport is None),
                norm_fn=norm,
                extract_title_fn=extract_title_info,
                title_matches_fn=_track_title_matches,
                version_conflict_fn=_track_version_conflict,
                artists_match_fn=artists_match,
                compatible_fn=compatible_lyric_candidate,
                meaningful_fn=_is_meaningful_lyrics,
                quality_fn=_lyric_quality,
            ))))
            tasks.append(asyncio.create_task(timed("petitlyrics", lyrics_extra.fetch_petitlyrics(
                http,
                s,
                extract_title_fn=extract_title_info,
                split_artists_fn=split_artists,
                artist_aliases_fn=artist_aliases_for,
                compatible_fn=compatible_lyric_candidate,
                meaningful_fn=_is_meaningful_lyrics,
                quality_fn=_lyric_quality,
            ))))
            if not race:
                try:
                    results = await asyncio.gather(*tasks, return_exceptions=True)
                finally:
                    await http.aclose()
                rows, failed = _collect_task_results(list(results))
                return rows, failed, [], None

            pending: set[asyncio.Task[Any]] = set(tasks)
            rows_all: list[tuple[dict[str, Any], int]] = []
            failed_all = False
            deadline: float | None = None
            try:
                while pending:
                    wait_s = None if deadline is None else max(0.0, deadline - time.monotonic())
                    if wait_s is not None and wait_s <= 0.0:
                        break
                    done, pending = await asyncio.wait(pending, timeout=wait_s, return_when=asyncio.FIRST_COMPLETED)
                    if not done:
                        break
                    batch: list[Any] = []
                    for t in done:
                        try:
                            batch.append(t.result())
                        except BaseException as exc:
                            batch.append(exc)
                    part_rows, part_failed = _collect_task_results(batch)
                    rows_all.extend(part_rows)
                    failed_all = failed_all or part_failed
                    if deadline is None and _has_fast_good(rows_all):
                        deadline = time.monotonic() + max(0.0, float(LYRIC_RACE_GRACE))
            except BaseException:
                for t in pending:
                    t.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                await http.aclose()
                raise
            if not pending:
                await http.aclose()
                return rows_all, failed_all, [], None
            return rows_all, failed_all, list(pending), http

        async def search_round(queries: list[dict[str, str]]) -> list[tuple[dict[str, Any], int]]:
            """按模型给的歌名歌手（最多两组）再查一轮。找到的词照常核对歌名歌手（对的是模型给的那组），
            和原来那批文字一样的不重复放进来。时长仍按这首歌的。
            现场曲目严禁借 AI 二次短名搜索把原唱/录音室/不同现场/缺证据候选绕过门禁自动挂上。"""
            out: list[tuple[dict[str, Any], int]] = []
            song_is_live = _recording_profile_for_track(song)["is_live"]
            base_song = dict(song) if song_is_live else {k: v for k, v in song.items() if k != "raw_title"}
            for q in queries[: lyrics_check.SEARCH_MAX]:
                q_song = base_song | {k: v for k, v in q.items() if k in ("title", "artist") and v}
                rows, _failed, _tail, _http = await fetch_round(q_song, race=False, include_manual=False)
                for doc, rank in verified(rows, []):
                    if song_is_live:
                        track_dur = float(song.get("duration") or 0)
                        cand_dur = (track_dur - float(doc["dur_diff"])) if (track_dur > 0 and isinstance(doc.get("dur_diff"), (int, float))) else 0.0
                        ok_live, _ = compatible_lyric_candidate(
                            song,
                            str(doc.get("match_title") or ""),
                            str(doc.get("match_artist") or ""),
                            cand_dur,
                            synced=bool(doc.get("synced")),
                            cand_album=str(doc.get("match_album") or ""),
                            same_provider=bool(doc.get("same_provider")),
                        )
                        if not ok_live:
                            continue
                    doc["searched"] = f"{q.get('title') or ''} {q.get('artist') or ''}".strip()
                    out.append((doc, rank))
            return out

        def verified(rows: list[tuple[dict[str, Any], int]], strict_extra: list[dict[str, Any]]) -> list[tuple[dict[str, Any], int]]:
            """「待核对」的（歌名没对上、只凭时长留下的网关候选）：只允许被带歌手严格命中的外部候选印证，
            不再用无来源校验的曲库自带词或无歌手匹配的候选给它盖章转正。
            manual_only 候选只在「换一份歌词」手选列表（collect）保留，绝不进入自动挂词。"""
            del strict_extra
            strict = [d for d, r in rows if not d.get("unverified") and not d.get("basis") and not d.get("manual_only") and r >= 1]
            out: list[tuple[dict[str, Any], int]] = []
            for doc, rank in rows:
                if doc.get("manual_only") and collect is None:
                    continue
                if doc.get("unverified"):
                    if not any(_same_lyrics(x["lines"], doc["lines"], 0.5) for x in strict):
                        continue
                    doc.pop("unverified", None)
                if collect is None and doc.get("synced"):
                    doc = _present_untimed(doc, duration=float(song.get("duration") or 0))
                out.append((doc, rank))
            return out

        local_list = [local_doc] if local_doc is not None else []
        should_race = collect is None and checker is None and trace is None
        ranked, any_failed, tail_tasks, tail_http = await fetch_round(song, race=should_race, include_manual=(collect is not None))
        usable = verified(ranked, local_list)
        # 后台 AI 核对重查时，若本轮抓取因上游抖动或标题清洗未再拉回当前正在展示的自动缓存词，
        # 把它纳入候选池交给模型核对：判错照常移除；判对、拿不准或模型失败则保留，不把对的词清空。
        if (
            recheck
            and checker is not None
            and collect is None
            and not song_override
            and cached_doc is not None
            and (not usable or any_failed)
            and not any(_same_lyrics(d["lines"], cached_doc["lines"]) for d, _ in usable)
        ):
            usable.append((cached_doc, 0))

        # ---- 模型核对（music_lyrics_check.py）：判每一份是不是这首歌的原文，一份都不对时按它给的歌名歌手再查一轮 ----
        groups = lyrics_check.group_docs([d for d, _ in usable] + local_list, _same_lyrics)
        cands_key = lyrics_check.candidates_key(groups) if groups else ""
        strict_sources = {
            str(d.get("source") or "")
            for d, r in usable
            if r >= 1 and not d.get("basis") and d.get("synced") and len(d.get("lines") or []) >= 6 and d.get("source")
        }
        multi_consensus = local_doc is None and len(groups) == 1 and len(strict_sources) >= 2
        verdict = stored_check if (stored_check is not None and stored_check.get("cands_key") == cands_key) else None
        verdict_reused = verdict is not None
        if multi_consensus and verdict is None and collect is None and not song_override:
            # 两个以上独立来源均歌名+歌手+时长严格命中且歌词一致、无任何冲突组：直接采信共识，不交 AI 盲猜
            verdict = {
                "groups": {"A": {"verdict": "this_song", "why": "多个独立来源严格匹配且歌词一致"}},
                "pick": "A",
                "search": [],
                "note": "",
                "model": "consensus",
                "docs": {"A": [lyrics_check.doc_key(d) for d in groups[0]]},
            }
            if viewer.writes_allowed():
                async with pool.acquire() as conn:
                    await lyrics_check.save(conn, sid, cands_key, verdict)
        # 一份都没找到也问一次：让模型说该换什么歌名歌手去搜（纯音乐它会说没有词）
        if verdict is None and collect is None and checker is not None and checker.ready and _CHECK_RETRY_AT.get(sid, now_utc) <= now_utc:
            try:
                verdict = await lyrics_check.ask_model(checker, song, groups, await _lore_text(pool, song), SOURCE_NAMES)
            except lyrics_check.CheckError as exc:
                _CHECK_RETRY_AT[sid] = datetime.now(timezone.utc) + CHECK_RETRY
                if trace is not None:
                    trace["check_error"] = str(exc)[:200]
            else:
                if verdict.get("search") and not song_override:
                    extra = await search_round(verdict["search"])
                    if extra:
                        usable = usable + extra
                        groups2 = lyrics_check.group_docs([d for d, _ in usable] + local_list, _same_lyrics)
                        try:
                            verdict["after_search"] = await lyrics_check.ask_model(checker, song, groups2, await _lore_text(pool, song), SOURCE_NAMES)
                        except lyrics_check.CheckError as exc:
                            if trace is not None:
                                trace["check_error"] = str(exc)[:200]
                if viewer.writes_allowed() and not (not groups and any_failed and not verdict.get("after_search")):
                    async with pool.acquire() as conn:
                        await lyrics_check.save(conn, sid, cands_key, verdict)
        elif verdict is not None and collect is None and verdict.get("after_search") and verdict.get("search") and not song_override:
            # 上次按模型给的歌名歌手找到过：照样再查一轮（不再问模型），好用上它判过的那几份
            usable = usable + await search_round(verdict["search"])
        removed = 0
        if verdict is not None and collect is None:
            keep = [(d, r) for d, r in usable if _judged(verdict, d)[0] not in lyrics_check.BAD_VERDICTS]
            removed = len(usable) - len(keep) + (1 if local_doc is not None and _judged(verdict, local_doc)[0] in lyrics_check.BAD_VERDICTS else 0)
            usable = keep
            judge_local(verdict)
        if trace is not None and verdict is not None:
            trace["check"] = {"reused": verdict_reused, "pick": (verdict.get("after_search") or verdict).get("pick"),
                              "groups": {k: v.get("verdict") for k, v in ((verdict.get("after_search") or verdict).get("groups") or {}).items()},
                              "search": len(verdict.get("search") or []), "removed": removed}
        found = [d for d, _ in usable]
        # 多数印证：几个来源给的是同一份词、时间也整体对得上，说明它们是同一个版本；时间和谁都对不上的那份多半是别的版本。
        # 歌手对得同样准的几份里，被别家印证得多的优先（线上 60 首实测：54 首里有 4 首几家文字相同但时间互相对不上）。
        timed_strict = [d for d, _ in usable if d.get("synced") and not d.get("basis")]
        backed: dict[int, int] = {}
        for i, a in enumerate(timed_strict):
            for b in timed_strict[i + 1:]:
                if _same_lyrics(a["lines"], b["lines"]) and _tight_time_agree(a["lines"], b["lines"]):
                    backed[id(a)] = backed.get(id(a), 0) + 1
                    backed[id(b)] = backed.get(id(b), 0) + 1

        def _doc_sort_key(d: dict[str, Any] | None, r: int, v: dict[str, Any] | None, b: dict[int, int]) -> tuple[int, ...]:
            # 模型推荐的那组排最前（判断出自模型）；其余照严格命中、时间轴、歌手、同平台直中、时长贴合、被几家贴近印证、
            # 译文与逐字排序；同等条件下 AMLL 社区手工精校逐字库优先于自动抓取源。翻唱自己的兜底（basis=self）靠后。
            q = _lyric_quality(d, r)
            tier = _rank_key(song, d, r)[0]
            picked = 1 if (d is not None and v is not None and _judged(v, d)[1]) else 0
            same_prov = 1 if (d is not None and d.get("same_provider")) else 0
            fit = _dur_fit(d)
            curated = 1 if (d is not None and d.get("source") == "amll") else 0
            return (picked, tier) + q[:2] + (same_prov, fit, min(b.get(id(d), 0), 3)) + q[2:4] + (curated,) + q[4:]

        def key(d: dict[str, Any] | None, r: int) -> tuple[int, ...]:
            return _doc_sort_key(d, r, verdict, backed)

        best_doc: dict[str, Any] | None = None
        best_rank = 0
        for doc, rank in usable:
            if doc and doc.get("lines") and not doc.get("manual_only") and key(doc, rank) > key(best_doc, best_rank):
                best_doc, best_rank = doc, rank

        if trace is not None:
            kept = {id(d) for d in found}
            trace["docs"] = [{"source": d.get("source"), "synced": bool(d.get("synced")), "lines": len(d.get("lines") or []), "w": round(_coverage(d, "w"), 2),
                              "sub": round(_coverage(d, "sub"), 2), "rank": r, "basis": bool(d.get("basis")),
                              "unverified": id(d) not in kept} for d, r in ranked]
            trace["picked"] = (best_doc or {}).get("source")
            if best_doc and best_doc.get("synced"):
                # 别的来源印不印证选中的这份：文字是不是同一份、时间是不是整体对得上
                others = [d for d in found if d is not best_doc and d.get("synced") and not d.get("basis")]
                same = [d for d in others if _same_lyrics(best_doc["lines"], d["lines"])]
                trace["agree"] = {"others": len(others), "same_text": len(same),
                                  "same_time": sum(1 for d in same if _time_relation(best_doc["lines"], d["lines"]) == "same"),
                                  "differ": sum(1 for d in same if _time_relation(best_doc["lines"], d["lines"]) == "differ")}
        if best_doc:
            best_doc = combine_words_and_subs(best_doc, found)
        if collect is not None:
            collect.extend(found)
            if best_doc and best_doc.get("lines") and not any(best_doc is d for d in found):
                collect.insert(0, best_doc)          # 自动择优合并出来的那一份（逐字、译文拼在一起）
            if local_doc is not None:
                collect.append(local_doc)
            fut.set_result({})
            return best_doc or {"synced": False, "lines": []}

        now_write = datetime.now(timezone.utc)

        async def finish(auto: dict[str, Any]) -> dict[str, Any]:
            """自动结果交给在等的请求。这时库里若有手写词，优先返回手写词。"""
            manual_now = await _read_manual_lyrics(pool, sid)
            fut.set_result(auto)
            if ignore_manual:
                return auto
            if manual_now is not None:
                return deliver_manual(manual_now)
            return final(auto)

        tail_handed_off = False

        def _spawn_tail_finish(initial_doc: dict[str, Any] | None, initial_rank: int) -> None:
            nonlocal tail_handed_off
            if not tail_tasks or tail_handed_off:
                return
            tail_handed_off = True
            seed_rows = list(ranked)
            seed_verdict = verdict
            seed_local = list(local_list)

            async def _finish_tail() -> None:
                try:
                    results = await asyncio.gather(*tail_tasks, return_exceptions=True)
                finally:
                    if tail_http is not None:
                        await tail_http.aclose()
                try:
                    extra_rows, _ = _collect_task_results(list(results))
                    if not extra_rows:
                        return
                    merged_rows = seed_rows + extra_rows
                    all_usable = verified(merged_rows, seed_local)
                    if seed_verdict is not None:
                        all_usable = [(d, r) for d, r in all_usable if _judged(seed_verdict, d)[0] not in lyrics_check.BAD_VERDICTS]
                    all_found = [d for d, _ in all_usable]
                    t_strict = [d for d, _ in all_usable if d.get("synced") and not d.get("basis")]
                    t_backed: dict[int, int] = {}
                    for i, a in enumerate(t_strict):
                        for b in t_strict[i + 1:]:
                            if _same_lyrics(a["lines"], b["lines"]) and _tight_time_agree(a["lines"], b["lines"]):
                                t_backed[id(a)] = t_backed.get(id(a), 0) + 1
                                t_backed[id(b)] = t_backed.get(id(b), 0) + 1

                    def t_key(d: dict[str, Any] | None, r: int) -> tuple[int, ...]:
                        return _doc_sort_key(d, r, seed_verdict, t_backed)

                    fin_doc: dict[str, Any] | None = None
                    fin_rank = 0
                    for d, r in all_usable:
                        if d and d.get("lines") and t_key(d, r) > t_key(fin_doc, fin_rank):
                            fin_doc, fin_rank = d, r
                    if fin_doc:
                        fin_doc = combine_words_and_subs(fin_doc, all_found)
                    if not fin_doc or not fin_doc.get("lines"):
                        return
                    better = (
                        initial_doc is None
                        or not initial_doc.get("lines")
                        or _coverage(fin_doc, "w") > _coverage(initial_doc, "w") + 0.05
                        or _coverage(fin_doc, "sub") > _coverage(initial_doc, "sub") + 0.05
                        or _rank_key(song, fin_doc, fin_rank) > _rank_key(song, initial_doc, initial_rank)
                        or (
                            fin_doc.get("source") == "amll"
                            and initial_doc.get("source") != "amll"
                            and _coverage(fin_doc, "w") >= _coverage(initial_doc, "w")
                            and _coverage(fin_doc, "sub") >= _coverage(initial_doc, "sub")
                        )
                        or (
                            any(ln.get("duet") or ln.get("bg") for ln in fin_doc.get("lines") or [])
                            and not any(ln.get("duet") or ln.get("bg") for ln in initial_doc.get("lines") or [])
                            and _coverage(fin_doc, "w") >= _coverage(initial_doc, "w")
                            and _coverage(fin_doc, "sub") >= _coverage(initial_doc, "sub")
                        )
                    )
                    if not better:
                        return
                    ttl2 = HIT_SYNCED_TTL if fin_doc.get("synced") else HIT_PLAIN_TTL
                    if fin_doc.get("basis") in ("artist", "title"):
                        ttl2 = HIT_PLAIN_TTL
                    out2 = {"synced": bool(fin_doc["synced"]), "lines": fin_doc["lines"], "source": fin_doc.get("source") or "external"}
                    if fin_doc.get("note"):
                        out2["note"] = str(fin_doc["note"])[:200]
                    await _save_auto_lyrics(pool, sid, out2, out2["source"], datetime.now(timezone.utc), ttl2)
                    new_cid = lyric_id(out2)
                    if viewer.writes_allowed() and new_cid and new_cid != lyric_id(initial_doc) and await _read_manual_lyrics(pool, sid) is None:
                        _notify_lyrics_changed(sid, source=out2["source"], cid=new_cid, hidden=False)
                except Exception:  # noqa: BLE001 — 后台补优失败不影响已返回给前端的歌词
                    return

            bg = asyncio.create_task(_finish_tail())
            _LYRIC_BG_TASKS.add(bg)
            bg.add_done_callback(_LYRIC_BG_TASKS.discard)

        upgraded_ok = bool(best_doc and best_doc.get("lines")) and (
            (bool(best_doc.get("synced")) and (not best_doc.get("basis") or stale_cover))
            or (stale_cover and OLD_UNSYNCED_COVER_NOTE not in str(best_doc.get("note") or ""))
        )
        if upgrade_from is not None and not upgraded_ok:
            # 重查没拿到同样靠得住的同步歌词：原来的不动。外面出错就过会儿再试，否则记成新格式不再查。
            # 查询期间写上的手写词不动它的 fmt，也不把旧的自动词交回去。
            manual_now = await _read_manual_lyrics(pool, sid)
            if manual_now is None and not any_failed and viewer.writes_allowed():
                async with pool.acquire() as conn:
                    await conn.execute(
                        "UPDATE music_lyrics_cache SET fmt=$2, expires_at=GREATEST(expires_at, $3) WHERE song_id=$1 AND COALESCE(source, '') NOT IN ('nijika', 'user')",
                        sid, LYRICS_FMT, now_write + MISS_TTL,
                    )
            elif any_failed and manual_now is None:
                _UPGRADE_RETRY_AT[sid] = now_write + ERROR_TTL
            _spawn_tail_finish(upgrade_from, 0)
            return await finish(upgrade_from)
        if best_doc and best_doc.get("lines"):
            ttl = HIT_SYNCED_TTL if best_doc.get("synced") else HIT_PLAIN_TTL
            if best_doc.get("basis") in ("artist", "title"):
                ttl = HIT_PLAIN_TTL
            out = {"synced": bool(best_doc["synced"]), "lines": best_doc["lines"], "source": best_doc.get("source") or "external"}
            if best_doc.get("note"):
                out["note"] = str(best_doc["note"])[:200]
            source_tag = out["source"]
        else:
            # 曲库自带了词的歌，外面没找到就隔久一点再查（反正有词可看）
            ttl = ERROR_TTL if any_failed else (LOCAL_MISS_TTL if local_doc is not None else MISS_TTL)
            out = {"synced": False, "lines": []}
            v_eff = (verdict or {}).get("after_search") or verdict or {}
            v_note = str(v_eff.get("note") or "")
            has_search = bool((verdict or {}).get("search"))
            is_inst = bool(
                _INST_NOTE_RE.search(f"{song.get('title') or ''} {song.get('raw_title') or ''} {song.get('album') or ''}")
                or (not has_search and _INST_NOTE_RE.search(v_note))
            )
            if is_inst:
                out["note"] = PURE_INSTRUMENTAL_NOTE
            elif removed:
                out["note"] = CHECK_NONE_NOTE          # 找到过词，但模型判它们都不是这首歌的
            source_tag = "error" if any_failed else "miss"
            # 空结果不写掉非空手写词。先读再写的话，中间新写入的罗马音只会被日文条件放过。
            await _save_auto_lyrics(pool, sid, out, source_tag, now_write, ttl)
            _spawn_tail_finish(None, 0)
            return check_due(await finish(out), cands_key)

        await _save_auto_lyrics(pool, sid, out, source_tag, now_write, ttl)
        _spawn_tail_finish(best_doc, best_rank)
        return check_due(await finish(out), cands_key, skip=multi_consensus)
    except BaseException as exc:
        if not locals().get("tail_handed_off"):
            if "tail_tasks" in locals() and tail_tasks:
                for t in tail_tasks:
                    t.cancel()
                await asyncio.gather(*tail_tasks, return_exceptions=True)
            if "tail_http" in locals() and tail_http is not None:
                await tail_http.aclose()
        if not fut.done():
            fut.set_exception(exc)
            # 同时在等这首歌词的请求照样拿到这个异常；没人等时也算「取过了」，免得垃圾回收报 Future exception was never retrieved
            fut.exception()
        raise
    finally:
        if _LYRIC_FLIGHTS.get(sid) is fut:
            _LYRIC_FLIGHTS.pop(sid, None)


def _notify_lyrics_changed(song_id: str, *, source: str = "", cid: str = "", hidden: bool | None = None) -> None:
    """通知在线空间立即失效前端歌词缓存并热更新当前歌词视图。"""
    payload: dict[str, Any] = {"collection": "music_lyrics", "song_id": song_id}
    if source:
        payload["source"] = source
    if cid:
        payload["cid"] = cid
    if hidden is not None:
        payload["hidden"] = hidden
    publish_space_event("resource_changed", payload)


async def set_lyrics_hidden(pool: asyncpg.Pool, song_id: str, hidden: bool) -> dict[str, Any]:
    """可恢复地移除这首的歌词显示；保留原词，也不让自动搜索重新填回。"""
    sid = music.check_song_id(song_id)
    async with pool.acquire() as conn:
        if hidden:
            await conn.execute("INSERT INTO music_lyrics_hidden(song_id) VALUES($1) ON CONFLICT DO NOTHING", sid)
        else:
            await conn.execute("DELETE FROM music_lyrics_hidden WHERE song_id=$1", sid)
    _notify_lyrics_changed(sid, source="user", hidden=hidden)
    return {"song_id": sid, "hidden": hidden}


def order_timed_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Presentation order only; consumers should keep digesting the original rows."""
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return rows
    def stamped(row: dict[str, Any]) -> bool:
        value = row.get("t")
        return type(value) is int or (type(value) is float and float("-inf") < value < float("inf"))
    timed = [row for row in rows if stamped(row)]
    if not any(a["t"] > b["t"] for a, b in zip(timed, timed[1:])):
        return rows
    ordered = iter(sorted(timed, key=lambda row: row["t"]))
    return [next(ordered) if stamped(row) else row for row in rows]


def parse_supplied_lyrics(lyrics: Any) -> dict[str, Any] | None:
    """把虹夏交来的歌词收成缓存用的行。纯文本、LRC，或 [{t, text, sub}] 都可以。"""
    if isinstance(lyrics, str):
        if len(lyrics) > 200_000:
            raise ValueError("歌词太长")
        parsed = music.parse_lrc_text([lyrics])
    elif isinstance(lyrics, list):
        if len(lyrics) > 4000:
            raise ValueError("歌词太长")
        if lyrics and all(isinstance(row, dict) for row in lyrics):
            lines: list[dict[str, Any]] = []
            timed = 0
            for row in lyrics:
                text = str(row.get("text") or "").strip()
                if not text:
                    continue
                item: dict[str, Any] = {"text": text[:2000]}
                t = row.get("t")
                if isinstance(t, bool) or t is None or not isinstance(t, (int, float)):
                    item["t"] = None
                else:
                    if not math.isfinite(float(t)) or float(t) < 0:
                        raise ValueError("歌词时间戳非法")
                    item["t"] = int(t)
                    timed += 1
                sub = str(row.get("sub") or "").strip()
                if sub:
                    item["sub"] = sub[:500]
                lines.append(item)
            if timed < 2:
                for item in lines:
                    item["t"] = None
            parsed = {"synced": timed >= 2, "lines": lines}
        else:
            blob = "\n".join(str(row) for row in lyrics)
            if len(blob) > 200_000:
                raise ValueError("歌词太长")
            parsed = music.parse_lrc_text([blob])
    else:
        return None
    if not parsed or not _is_meaningful_lyrics(parsed["lines"]):
        return None
    return parsed


async def _write_manual_lyrics(
    pool: asyncpg.Pool,
    sid: str,
    *,
    synced: bool,
    lines: list[dict[str, Any]],
    source: str,
    note: str = "",
    keep_empty_note: bool = True,
) -> dict[str, Any]:
    """写入人工/虹夏/用户选定歌词到 music_lyrics_cache，自动解除隐藏并广播 SSE 热更新。"""
    note_s = str(note or "").replace("\x00", "").strip()[:200]
    synced_ok = bool(synced) and sum(
        1 for ln in lines if isinstance(ln, dict) and isinstance(ln.get("t"), (int, float)) and not isinstance(ln.get("t"), bool)
    ) >= 2
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {"song_id": sid, "synced": synced_ok, "lines": lines, "source": source}
    if keep_empty_note or note_s:
        payload["note"] = note_s
    out = _present_untimed(payload)
    new_cid = lyric_id(out)
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, checked_at, expires_at, fmt)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                   ON CONFLICT (song_id) DO UPDATE
                   SET synced=EXCLUDED.synced, lines=EXCLUDED.lines, source=EXCLUDED.source, note=EXCLUDED.note,
                       checked_at=EXCLUDED.checked_at, expires_at=EXCLUDED.expires_at, fmt=EXCLUDED.fmt""",
                sid, synced_ok, lines, source, note_s, now, now + MANUAL_TTL, LYRICS_FMT,
            )
            await conn.execute("DELETE FROM music_lyrics_hidden WHERE song_id=$1", sid)
            await conn.execute("DELETE FROM music_lyrics_offset WHERE song_id=$1 AND lyrics_cid <> $2", sid, new_cid)
            await conn.execute("DELETE FROM music_lyrics_playback WHERE song_id=$1 AND lyrics_cid <> $2", sid, new_cid)
    _notify_lyrics_changed(sid, source=source, cid=new_cid, hidden=False)
    return out


async def set_cached_lyrics(pool: asyncpg.Pool, song_id: str, lyrics: Any, note: str = "") -> dict[str, Any]:
    """把指定歌曲的歌词直接写入 music_lyrics_cache，盖掉以前缓存的自动词或旧的手写词。
    这首原来被隐藏的话一并恢复显示；落库后通过 SSE 通知前端立即失效缓存并刷新歌词。"""
    sid = music.check_song_id(str(song_id or "").strip())
    parsed = parse_supplied_lyrics(lyrics)
    if not parsed:
        raise ValueError("歌词是空的")
    return await _write_manual_lyrics(pool, sid, synced=parsed["synced"], lines=parsed["lines"], source="nijika", note=note)


async def search_and_set_lyrics(
    pool: asyncpg.Pool,
    client: music.Client | None,
    song_id: str,
    *,
    title: str = "",
    artist: str = "",
    note: str = "",
    settings: Any = None,
    online: Any = None,
    media_transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any] | None:
    """按指定的歌名/歌手（如翻唱的原曲名与原唱）向各歌词源查找最佳歌词并直接写入缓存（source=nijika）。
    优先带时间轴与译文的同步词，保留逐字时间与译文，自动解除隐藏并广播 SSE 热更新。找不到返回 None。"""
    sid = music.check_song_id(str(song_id or "").strip())
    override = {k: v for k, v in (("title", str(title or "").strip()[:200]), ("artist", str(artist or "").strip()[:200])) if v}
    if not override:
        return None
    found: list[dict[str, Any]] = []
    best = await _resolve_lyrics_impl(
        pool, client, sid, settings=settings, online=online, media_transport=media_transport,
        recheck=True, ignore_manual=True, collect=found, song_override=override,
    )
    if not best or not best.get("lines"):
        return None
    lines = [ln for ln in best["lines"] if isinstance(ln, dict)]
    if not _is_meaningful_lyrics(lines):
        return None
    final_note = str(note or "").strip() or str(best.get("note") or "").strip()
    saved = await _write_manual_lyrics(pool, sid, synced=bool(best.get("synced")), lines=lines, source="nijika", note=final_note)
    return saved | {"from": str(best.get("source") or "external")}


SYNCED_COVERS_MANUAL = 0.8   # 手写纯文本里八成以上的句子在带时间轴的那份里都找得到，才算同一份词（数值是 agent 定的）


def _manual_line_key(text: Any) -> str:
    """手写纯文本常写成「原文 / 译文」一行：比对时只看斜杠前的原文。"""
    return norm(re.split(r"\s+/\s+", str(text or ""), maxsplit=1)[0])


def synced_covers_manual(manual_lines: list[dict[str, Any]], doc: dict[str, Any] | None) -> bool:
    """带时间轴的这份词是不是把手写纯文本的句子都包含了（各家断行不同，按连成一串的文字找）。没有时间轴的不算。
    退一档拿到的（basis，比如翻唱按原曲找到的词）也算：文字和她写的对得上就是同一首，时间差几秒用户在网页上微调。
    2026-11-16 设计约定：「翻唱有原唱的歌词的话也是让我 可以让它来自动滚动 然后我来给它手动调整一下时间轴就可以」。"""
    if not doc or not doc.get("synced"):
        return False
    lines = doc.get("lines") or []
    if sum(1 for ln in lines if ln.get("t") is not None and str(ln.get("text") or "").strip()) < 2:
        return False
    keys = {k for k in (_manual_line_key(ln.get("text")) for ln in manual_lines if not _CREDIT_LINE.match(str(ln.get("text") or ""))) if len(k) >= 4}
    if len(keys) < 3:
        return False
    blob = "\n".join(norm(ln.get("text")) for ln in lines)
    return sum(1 for k in keys if k in blob) / len(keys) >= SYNCED_COVERS_MANUAL


async def upgrade_manual_to_synced(
    pool: asyncpg.Pool,
    client: music.Client | None,
    song_id: str,
    manual_lines: list[dict[str, Any]],
    *,
    settings: Any = None,
    online: Any = None,
    media_transport: httpx.AsyncBaseTransport | None = None,
    song_override: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """虹夏写上的是没有时间轴的纯文本时，再全部查一遍各个来源：有一份带时间轴、又把她这份的句子都包含了，
    就换成那一份（网页才能跟着唱滚动）。她写的文字是对的，那份和她的对得上，说明是同一份词。
    换上的仍记成她写的（source=nijika）：她动手多半是因为曲库自带的词是错的，记成自动来源就压不过曲库那份了。
    只在库里还是她刚写的那一份时才换；查询期间她又改了就不动。找不到就留着她的纯文本，返回 None。
    2026-11-16：鹿乃《DAYBREAK FRONTLINE》她补全的纯文本盖住了 LDDC 带时间轴和译文的完整版，网页歌词不滚动。"""
    sid = music.check_song_id(song_id)
    auto: dict[str, Any] | None = None
    if song_override and any(song_override.values()):
        auto = await _resolve_lyrics_impl(
            pool, client, sid, settings=settings, online=online, media_transport=media_transport,
            recheck=True, ignore_manual=True, collect=[], song_override=song_override,
        )
    if not synced_covers_manual(manual_lines, auto):
        auto = await _resolve_lyrics_impl(
            pool, client, sid, settings=settings, online=online, media_transport=media_transport,
            recheck=True, ignore_manual=True,
        )
    if not synced_covers_manual(manual_lines, auto):
        return None
    now = datetime.now(timezone.utc)
    out = {"synced": True, "lines": auto["lines"], "source": "nijika", "from": auto.get("source") or "external"}
    note = str(auto.get("note") or "")[:200]
    if note:
        out["note"] = note
    async with pool.acquire() as conn:
        done = await conn.fetchval(
            """UPDATE music_lyrics_cache SET synced=true, lines=$2, note=$7, checked_at=$3, expires_at=$4, fmt=$5
               WHERE song_id=$1 AND source='nijika' AND synced=false AND lines=$6::jsonb RETURNING 1""",
            sid, out["lines"], now, now + MANUAL_TTL, LYRICS_FMT, manual_lines, note,
        )
    if not done:
        return None
    _notify_lyrics_changed(sid, source="nijika", cid=lyric_id(out), hidden=False)
    return out


# ---------- 用户自己挑歌词 ----------
# 「换一份歌词」：把各来源这次找到的每一份都列出来让用户挑，挑中的记成 source=user，和虹夏的日文手写词一样压过曲库和自动择优。
# 候选只在内存里留一会儿：挑的时候按编号取回服务端自己查到的那一份，不收网页传来的歌词。
CANDIDATE_TTL = 1800.0
_CANDIDATES: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_LISTINGS: dict[str, tuple[float, list[str]]] = {}      # 每首歌最近一次列出来的候选编号（按列出的先后），给 AI 核对用
SOURCE_NAMES = {"navidrome": "曲库自带", "amll": "AMLL 逐字库", "lddc": "LDDC", "nd-lyrics": "歌词网关", "netease": "网易云", "petitlyrics": "PetitLyrics", "lrclib": "LRCLIB",
                "nijika": "虹夏写的", "user": "你选的"}


def _candidate_id(doc: dict[str, Any]) -> str:
    blob = json.dumps(doc.get("lines") or [], ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12]


def lyric_id(doc: dict[str, Any] | None) -> str:
    """一份词的编号（按行的内容算）。歌词接口交出去的那份带着它（cid），和「换一份歌词」里同一份候选是同一个编号：
    网页靠它认出自己正显示的是哪一份。没有行就是空的。"""
    return _candidate_id(doc) if doc and doc.get("lines") else ""


def _same_but_time(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """两份词除了每行的开始时间以外一模一样：外面那份整体挪到曲库的时间上（_align_to_local）以后和原件就是这个关系。"""
    def body(doc: dict[str, Any]) -> list[dict[str, Any]]:
        return [{k: v for k, v in ln.items() if k != "t"} for ln in (doc.get("lines") or []) if isinstance(ln, dict)]
    return body(a) == body(b)


def _preview_lines(sung: list[dict[str, Any]], n: int = 3) -> list[str]:
    """预览给真正的歌词：跳过开头的「歌名 - 歌手」和作词、作曲这类署名行，好让几份放在一起比得出来。"""
    out: list[str] = []
    for i, ln in enumerate(sung):
        text = str(ln.get("text") or "").strip()
        if _CREDIT_LINE.match(text) or (i < 3 and " - " in text):
            continue
        out.append(text)
        if len(out) >= n:
            break
    return out or [str(ln.get("text") or "").strip() for ln in sung[:n]]


def _candidate_view(doc: dict[str, Any], cid: str, current_id: str) -> dict[str, Any]:
    lines = [ln for ln in (doc.get("lines") or []) if isinstance(ln, dict)]
    sung = [ln for ln in lines if str(ln.get("text") or "").strip()]
    last = max((int(ln["t"]) for ln in sung if isinstance(ln.get("t"), (int, float))), default=None)
    src = str(doc.get("source") or "")
    vm = str(doc.get("version_match") or "")
    if not vm:
        if doc.get("basis") == "title":
            vm = "original"
        elif doc.get("basis"):
            vm = "other_version"
        else:
            vm = "same_version"
    return {
        "id": cid,
        "source": src,
        "source_name": SOURCE_NAMES.get(src, src or "其他"),
        "synced": bool(doc.get("synced")),
        "words": any(ln.get("w") for ln in sung),
        "sub": any(ln.get("sub") for ln in sung),
        "lines": len(sung),
        "last_ms": last,
        "title": str(doc.get("match_title") or ""),
        "artist": str(doc.get("match_artist") or ""),
        "album": str(doc.get("match_album") or ""),
        "source_id": str(doc.get("match_id") or ""),
        "version_match": vm,
        "manual_only": bool(doc.get("manual_only")),
        "note": str(doc.get("note") or "")[:200],
        "preview": _preview_lines(sung),
        "current": cid == current_id,
    }


async def lyric_candidates(
    pool: asyncpg.Pool,
    client: music.Client,
    song_id: str,
    *,
    settings: Any = None,
    online: Any = None,
    media_transport: httpx.AsyncBaseTransport | None = None,
    title: str = "",
    artist: str = "",
    external_enabled: bool = True,
) -> dict[str, Any]:
    """现在就按这首歌（或用户改过的歌名、歌手）去各来源全部查一遍，列出每一份能用的词；现在显示的那份排第一并标出来。
    列候选只查不写。「现在显示的那份」和歌词接口走同一条路取（resolve_lyrics），不看缓存那一行：缓存里存的是外面找到的那份，
    曲库自带了词时网页显示的常常是曲库那份，或两份合出来的（2026-11-17 线上出过：曲库文件里带的是别的歌的词、
    网页显示着它，「正在用」却标在缓存里那份上）。"""
    sid = music.check_song_id(song_id)
    shown = await resolve_lyrics(pool, client, sid, settings=settings, online=online, media_transport=media_transport,
                                 external_enabled=external_enabled)
    found: list[dict[str, Any]] = []
    override = {"title": str(title or "").strip()[:200], "artist": str(artist or "").strip()[:200]}
    await _resolve_lyrics_impl(
        pool, client, sid, settings=settings, online=online, media_transport=media_transport,
        recheck=True, ignore_manual=True, collect=found, song_override=override if any(override.values()) else None,
    )
    current_id = lyric_id(shown)
    docs: list[dict[str, Any]] = list(found)
    if current_id and not any(_candidate_id(d) == current_id for d in docs if d.get("lines")):
        # 显示的是手写的，或合出来的一份（挪过时间、借了译文）：单独列在最前；只差时间的那份原件不再重复列
        docs = [shown] + [d for d in docs if not _same_but_time(d, shown)]
    now = time.monotonic()
    for key in [k for k, (exp, _) in _CANDIDATES.items() if exp < now]:
        _CANDIDATES.pop(key, None)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for doc in docs:
        if not doc.get("lines"):
            continue
        cid = _candidate_id(doc)
        if cid in seen:
            continue
        seen.add(cid)
        _CANDIDATES[(sid, cid)] = (now + CANDIDATE_TTL, doc)
        out.append(_candidate_view(doc, cid, current_id))
    # 现在用的在最前；可信同版排在仅手选的原唱/疑似/其他版本之前；同档里带时间轴、带逐字优先
    out.sort(key=lambda c: (not c["current"], bool(c.get("manual_only")), not c["synced"], not c["words"]))
    _LISTINGS[sid] = (now + CANDIDATE_TTL, [c["id"] for c in out])
    return {"song_id": sid, "candidates": out}


async def check_candidates(pool: asyncpg.Pool, client: music.Client, song_id: str, checker: lyrics_check.Checker, *, online: Any = None,
                           title: str = "", artist: str = "") -> dict[str, Any]:
    """「换一份歌词」里刚列出的那几份：模型逐份判断是不是这首歌的原文，推荐一份（只是建议，挑哪份由用户点）。
    用户手动改了搜索词（title / artist）时按修改后的词判断。上次自动核对已经判过的就照用，不再问。"""
    sid = music.check_song_id(song_id)
    now = time.monotonic()
    listing = _LISTINGS.get(sid)
    if not listing or listing[0] < now:
        raise ValueError("候选已经过期了，再找一次")
    docs: list[tuple[str, dict[str, Any]]] = []
    for cid in listing[1]:
        hit = _CANDIDATES.get((sid, cid))
        if hit and hit[0] >= now:
            docs.append((cid, hit[1]))
    groups = lyrics_check.group_docs([d for _, d in docs], _same_lyrics)
    custom_query = bool((title or "").strip() or (artist or "").strip())
    async with pool.acquire() as conn:
        stored = None if custom_query else await lyrics_check.load(conn, sid)
    verdict: dict[str, Any] | None = None
    if stored is not None and all(_judged(stored, d)[0] for _, d in docs):
        verdict = stored
    elif groups:
        song = (await _online_song_meta(sid, online)) if music.is_online_id(sid) else (await client.song(sid))
        song = song | {"title": fix_title(song.get("title") or "")}
        if (title or "").strip():
            song["title"] = (title or "").strip()
        if (artist or "").strip():
            song["artist"] = (artist or "").strip()
        try:
            verdict = await lyrics_check.ask_model(checker, song, groups, await _lore_text(pool, song), SOURCE_NAMES)
        except lyrics_check.CheckError as exc:
            return {"song_id": sid, "checked": False, "reason": str(exc)[:200], "verdicts": {}}
    out: dict[str, dict[str, str]] = {}
    pick_id = ""
    for cid, doc in docs:
        what, picked = _judged(verdict, doc)
        why = ""
        for v in ((verdict or {}).get("after_search"), verdict):
            if v and lyrics_check.verdict_of(v, doc)[0]:
                why = lyrics_check.verdict_of(v, doc)[2]
                break
        out[cid] = {"verdict": what or "unsure", "name": lyrics_check.VERDICT_NAMES.get(what or "unsure", ""), "why": why}
        if picked and not pick_id:
            pick_id = cid
    return {"song_id": sid, "checked": True, "verdicts": out, "pick": pick_id, "note": str((verdict or {}).get("note") or "")}


async def choose_lyrics(pool: asyncpg.Pool, song_id: str, candidate_id: str) -> dict[str, Any]:
    """用户挑中一份：记成 source=user，一年有效，压过曲库和自动择优；这首原来被隐藏的话一并恢复显示。"""
    sid = music.check_song_id(song_id)
    hit = _CANDIDATES.get((sid, str(candidate_id or "")))
    if not hit or hit[0] < time.monotonic():
        raise ValueError("这份候选已经过期了，再找一次")
    doc = hit[1]
    lines = [ln for ln in (doc.get("lines") or []) if isinstance(ln, dict)]
    out = await _write_manual_lyrics(
        pool, sid, synced=bool(doc.get("synced")), lines=lines, source="user",
        note=str(doc.get("note") or ""), keep_empty_note=False,
    )
    return out | {"from": doc.get("source") or ""}


# ---------- 封面多源补齐 ----------

def allowed_image_url(url: str) -> bool:
    p = U.urlsplit(str(url or "").strip())
    host = (p.hostname or "").lower()
    if p.scheme != "https" or p.username or p.password or p.port not in (None, 443) or not host:
        return False
    return host in IMAGE_HOSTS or any(host.endswith(suf) for suf in IMAGE_HOST_SUFFIXES)


def sniff_image(data: bytes) -> str | None:
    if not data or len(data) > MAX_IMAGE_BYTES:
        return None
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


async def fetch_safe_image(http: httpx.AsyncClient, url: str) -> tuple[bytes, str] | None:
    """只从白名单音乐图源拉取封面，手动校验每一跳重定向与图片文件头。"""
    current = str(url or "").strip()
    for _ in range(4):
        if not allowed_image_url(current):
            return None
        host = (U.urlsplit(current).hostname or "").lower()
        headers = {"User-Agent": _user_agent()}
        if host.endswith(".music.126.net"):
            headers = dict(NETEASE_HEADERS)
        elif host == "y.gtimg.cn":
            headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://y.qq.com/"}
        try:
            r = await http.get(current, headers=headers, timeout=10.0)
        except httpx.HTTPError:
            return None
        if r.status_code in (301, 302, 303, 307, 308):
            loc = r.headers.get("location") or ""
            current = U.urljoin(current, loc)
            continue
        if r.status_code != 200:
            return None
        ctype = sniff_image(r.content)
        return (r.content, ctype) if ctype else None
    return None


def _parse_cover_ref(cover_id: str) -> tuple[str, str]:
    m = COVER_REF_RE.match(cover_id)
    if not m:
        return ("raw", cover_id)
    kind, ident, _ = m.groups()
    return (kind or "al", ident)


def _navidrome_db_cover_meta(db_path: str, kind: str, ident: str) -> dict[str, str]:
    """只读查同机 navidrome.db 里的专辑/歌手图片 URL 与名称（不碰音频，不改库）。"""
    if not db_path or not Path(db_path).is_file():
        return {}
    try:
        with music.open_navidrome_ro(db_path, timeout=2) as db:
            if kind == "mf":
                row = db.execute(
                    "SELECT m.album_id, m.title, m.artist, a.name, a.album_artist, a.large_image_url, a.medium_image_url "
                    "FROM media_file m LEFT JOIN album a ON a.id = m.album_id WHERE m.id=? AND m.missing=0",
                    (ident,),
                ).fetchone()
                if not row:
                    return {}
                return {
                    "album_id": row[0] or "",
                    "title": row[1] or "",
                    "artist": row[2] or row[4] or "",
                    "album": row[3] or "",
                    "image_url": row[5] or row[6] or "",
                }
            if kind == "ar":
                row = db.execute(
                    "SELECT name, large_image_url, medium_image_url FROM artist WHERE id=?",
                    (ident,),
                ).fetchone()
                if not row:
                    return {}
                return {"artist": row[0] or "", "image_url": row[1] or row[2] or ""}
            row = db.execute(
                "SELECT name, album_artist, large_image_url, medium_image_url FROM album WHERE id=? AND missing=0",
                (ident,),
            ).fetchone()
            if not row:
                return {}
            return {"album_id": ident, "album": row[0] or "", "artist": row[1] or "", "image_url": row[2] or row[3] or ""}
    except sqlite3.Error:
        return {}


def _size_provider_image(url: str, size: int) -> str:
    u = str(url or "").strip()
    target = 300 if size <= 300 else 600
    if ".mzstatic.com/" in u:
        return re.sub(r"/\d+x\d+bb\.(jpg|png)$", f"/{target}x{target}bb.jpg", u)
    if ".music.126.net/" in u and "?" not in u:
        return f"{u}?param={target}y{target}"
    return u


async def _search_netease_cover_url(http: httpx.AsyncClient, album: str, artist: str, title: str = "") -> tuple[str, bool]:
    base_album, _, origins_a = extract_title_info(album)
    base_title, _, origins_t = extract_title_info(title)
    target_name = base_album or base_title
    if not target_name:
        return "", False
    search_artist = (split_artists(artist) + origins_a + origins_t or [""])[0]
    q = f"{target_name} {search_artist}".strip()
    # 先按专辑搜（type=10），没命中再按单曲搜（type=1）
    for stype, list_key in (("10", "albums"), ("1", "songs")):
        try:
            r = await http.get(
                "https://music.163.com/api/cloudsearch/pc",
                params={"s": q, "type": stype, "limit": "20", "offset": "0"},
                headers=NETEASE_HEADERS,
                timeout=8.0,
            )
            if r.status_code != 200:
                return "", True
            rows = ((r.json().get("result") or {}).get(list_key)) or []
        except (httpx.HTTPError, ValueError):
            return "", True
        for row in rows:
            if not isinstance(row, dict):
                continue
            if stype == "10":
                cand_name = row.get("name") or ""
                ar_list = row.get("artists") or ([row["artist"]] if isinstance(row.get("artist"), dict) else [])
                cand_artist = " / ".join(str(a.get("name") or "") for a in ar_list if isinstance(a, dict) and a.get("name"))
                pic = str(row.get("picUrl") or "")
            else:
                cand_name = row.get("name") or ""
                ar_list = row.get("ar") or row.get("artists") or []
                cand_artist = " / ".join(str(a.get("name") or "") for a in ar_list if isinstance(a, dict) and a.get("name"))
                pic = str(((row.get("al") or row.get("album") or {}).get("picUrl")) or "")
            same_name, _ = title_matches(album if stype == "10" and album else (title or album), cand_name)
            if same_name and (not artist or artists_match(artist, title or album, cand_artist, cand_name, include_origin=True)) and allowed_image_url(pic):
                return pic, False
    return "", False


async def _search_itunes_cover_url(http: httpx.AsyncClient, album: str, artist: str, title: str = "") -> tuple[str, bool]:
    base_album, _, origins_a = extract_title_info(album)
    base_title, _, origins_t = extract_title_info(title)
    target_name = base_album or base_title
    if not target_name:
        return "", False
    search_artist = (split_artists(artist) + origins_a + origins_t or [""])[0]
    term = f"{target_name} {search_artist}".strip()
    entity = "album" if base_album else "song"
    try:
        r = await http.get(
            "https://itunes.apple.com/search",
            params={"term": term, "media": "music", "entity": entity, "country": "JP", "limit": "15"},
            headers={"User-Agent": _user_agent()},
            timeout=8.0,
        )
        if r.status_code != 200:
            return "", True
        rows = r.json().get("results") or []
    except (httpx.HTTPError, ValueError):
        return "", True
    for row in rows:
        if not isinstance(row, dict):
            continue
        cand_name = (row.get("collectionName") if entity == "album" else row.get("trackName")) or row.get("collectionName") or ""
        cand_artist = row.get("artistName") or ""
        art = str(row.get("artworkUrl100") or "")
        same_name, _ = title_matches(album if entity == "album" and album else (title or album), cand_name)
        if same_name and (not artist or artists_match(artist, title or album, cand_artist, cand_name, include_origin=True)) and allowed_image_url(art):
            return art, False
    return "", False


ONLINE_COVER_SMALL = 160      # 列表缩略图这一档（请求尺寸不超过它）
ONLINE_COVER_LARGE = 600      # 卡片、专辑页这一档
_ONLINE_COVER_KEEP_BYTES = 200 * 1024


def shrink_cover(data: bytes, ctype: str, target: int) -> tuple[bytes, str]:
    """把在线封面缩到 target 像素以内再给浏览器。远端网关给的是原图（几十 KB 到一两 MB），
    列表里一屏几十张小图不该每张都传原图。本来就够小的、认不出格式的，原样返回。"""
    try:
        import io

        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            if max(im.size) <= target and len(data) <= _ONLINE_COVER_KEEP_BYTES:
                return data, ctype
            im.thumbnail((target, target), Image.LANCZOS)
            out = io.BytesIO()
            im.convert("RGB").save(out, "JPEG", quality=84, optimize=True)
        small = out.getvalue()
        return (small, "image/jpeg") if 0 < len(small) < len(data) else (data, ctype)
    except Exception:
        return data, ctype


_COVER_HOT: OrderedDict[str, tuple[int, int, str, str]] = OrderedDict()
_COVER_HOT_CAP = 4096


def cover_cache_key(cover_id: str, size: int) -> tuple[str, bool, int]:
    """返回 (disk_cache_key, is_online, online_target)。
    在线封面按小图/大图分两档；曲库封面按小图(<=160:#s)/中图(161..300:默认)/大图(>300:#l)分三档，防缩略图污染高清图。"""
    cid = music.check_cover_id(cover_id)
    is_online = cid.startswith("online:")
    sz = int(size)
    if is_online:
        target = ONLINE_COVER_SMALL if sz <= ONLINE_COVER_SMALL else ONLINE_COVER_LARGE
        return cid + ("#s" if target == ONLINE_COVER_SMALL else ""), True, target
    kind, ident = _parse_cover_ref(cid)
    suffix = "#s" if sz <= ONLINE_COVER_SMALL else ("#l" if sz > 300 else "")
    return f"{kind}:{ident}{suffix}", False, 0


def cover_etag(data: bytes) -> str:
    return f'"{hashlib.sha1(data).hexdigest()[:20]}"'


def etag_matches(if_none_match: str | None, etag: str) -> bool:
    raw = str(if_none_match or "").strip()
    if not raw or not etag:
        return False
    if raw == "*":
        return True
    target = etag.removeprefix("W/").strip()
    for part in raw.split(","):
        tok = part.strip().removeprefix("W/").strip()
        if tok == "*" or tok == target:
            return True
    return False


def _cover_cache_path(cache_key: str, settings: Any = None) -> Path:
    raw_dir = getattr(settings, "cover_cache_dir", None) or get_settings().cover_cache_dir
    digest = hashlib.sha256(cache_key.encode("utf-8")).hexdigest()
    return Path(os.path.expanduser(str(raw_dir))) / digest[:2] / digest


def _read_cover_cache(cache_key: str, settings: Any = None) -> bytes | None:
    p = _cover_cache_path(cache_key, settings)
    try:
        return p.read_bytes()
    except FileNotFoundError:
        return None


def _read_cover_hot_sync(
    cache_key: str,
    is_online: bool,
    online_target: int,
    settings: Any = None,
    if_none_match: str = "",
) -> tuple[bytes | None, str, str] | None:
    """热封面零 PG 直出：检查本地磁盘缓存与内存 ETag 索引。命中且未过期返回 (bytes|None, ctype, etag)；bytes 为 None 表示 304。"""
    p = _cover_cache_path(cache_key, settings)
    key_str = str(p)
    try:
        st = p.stat()
    except OSError:
        _COVER_HOT.pop(key_str, None)
        return None
    if st.st_size <= 0 or (time.time() - st.st_mtime) > COVER_HIT_TTL.total_seconds():
        _COVER_HOT.pop(key_str, None)
        return None
    hot = _COVER_HOT.get(key_str)
    if hot is not None and hot[0] == st.st_mtime_ns and hot[1] == st.st_size:
        _COVER_HOT.move_to_end(key_str)
        if if_none_match and etag_matches(if_none_match, hot[2]):
            return (None, hot[3], hot[2])
    try:
        data = p.read_bytes()
    except OSError:
        _COVER_HOT.pop(key_str, None)
        return None
    ctype = sniff_image(data)
    if not ctype:
        _COVER_HOT.pop(key_str, None)
        return None
    if is_online and len(data) > _ONLINE_COVER_KEEP_BYTES:
        data, ctype = shrink_cover(data, ctype, online_target)
        try:
            _write_cover_cache(cache_key, data, settings)
            st = p.stat()
        except OSError:
            pass
    etag = cover_etag(data)
    _COVER_HOT[key_str] = (st.st_mtime_ns, st.st_size, etag, ctype)
    _COVER_HOT.move_to_end(key_str)
    while len(_COVER_HOT) > _COVER_HOT_CAP:
        _COVER_HOT.popitem(last=False)
    if if_none_match and etag_matches(if_none_match, etag):
        return (None, ctype, etag)
    return (data, ctype, etag)


async def read_hot_cover(
    cover_id: str,
    size: int,
    *,
    settings: Any = None,
    if_none_match: str = "",
) -> tuple[bytes | None, str, str] | None:
    """热封面零 PG 零新建客户端快路径：命中本地磁盘缓存直接返回 (bytes|None, ctype, etag)，未命中返回 None。"""
    cache_key, is_online, online_target = cover_cache_key(cover_id, size)
    return await asyncio.to_thread(_read_cover_hot_sync, cache_key, is_online, online_target, settings, if_none_match)


def _write_cover_cache(cache_key: str, data: bytes, settings: Any = None) -> None:
    p = _cover_cache_path(cache_key, settings)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.parent / f".{p.name}.{secrets.token_hex(6)}.tmp"
    try:
        tmp.write_bytes(data)
        os.replace(tmp, p)
        ctype = sniff_image(data)
        if ctype:
            st = p.stat()
            key_str = str(p)
            _COVER_HOT[key_str] = (st.st_mtime_ns, st.st_size, cover_etag(data), ctype)
            _COVER_HOT.move_to_end(key_str)
            while len(_COVER_HOT) > _COVER_HOT_CAP:
                _COVER_HOT.popitem(last=False)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _remove_cover_cache(cache_key: str, settings: Any = None) -> None:
    p = _cover_cache_path(cache_key, settings)
    _COVER_HOT.pop(str(p), None)
    try:
        p.unlink(missing_ok=True)
    except OSError:
        pass


async def resolve_cover(
    pool: asyncpg.Pool,
    client: music.Client,
    cover_id: str,
    size: int,
    *,
    settings: Any = None,
    online: Any = None,
    media_transport: httpx.AsyncBaseTransport | None = None,
    external_enabled: bool = True,
) -> tuple[bytes, str]:
    """优先命中本地磁盘封面缓存；缺失时调网关/专辑回退/同机 Navidrome 元数据图片 URL 与网易云/iTunes 官方封面并落盘缓存。"""
    cid = music.check_cover_id(cover_id)
    cache_key, is_online, online_target = cover_cache_key(cid, size)
    existing = _COVER_FLIGHTS.get(cache_key)
    if existing is not None:
        return await asyncio.shield(existing)
    kind, ident = ("online", cid.removeprefix("online:")) if is_online else _parse_cover_ref(cid)

    hot = await asyncio.to_thread(_read_cover_hot_sync, cache_key, is_online, online_target, settings)
    if hot is not None and hot[0] is not None:
        return hot[0], hot[1]

    song_meta: dict[str, Any] = {}
    if not is_online:
        try:
            data, ctype = await client.cover(cid, size)
            if sniff_image(data):
                await asyncio.to_thread(_write_cover_cache, cache_key, data, settings)
            return data, ctype
        except music.MusicError:
            pass
        if kind == "mf":
            try:
                song_meta = await client.song(ident)
            except music.MusicError:
                song_meta = {}
            aid = song_meta.get("albumId")
            if aid:
                al_key = cover_cache_key(f"al-{aid}", size)[0]
                al_hot = await asyncio.to_thread(_read_cover_hot_sync, al_key, False, 0, settings)
                if al_hot is not None and al_hot[0] is not None:
                    return al_hot[0], al_hot[1]
                try:
                    data, ctype = await client.cover(f"al-{aid}", size)
                    if sniff_image(data):
                        await asyncio.to_thread(_write_cover_cache, al_key, data, settings)
                    return data, ctype
                except music.MusicError:
                    kind, ident = "al", str(aid)
                    cache_key = al_key

    now_utc = datetime.now(timezone.utc)
    async with pool.acquire() as conn:
        cached = await conn.fetchrow(
            "SELECT content_type, image, expires_at FROM music_cover_cache WHERE cache_key=$1",
            cache_key,
        )
    if cached and cached["expires_at"] > now_utc:
        ctype_cached = str(cached["content_type"] or "")
        if not ctype_cached:
            raise music.MusicError("没有封面")
        raw_cached = await asyncio.to_thread(_read_cover_cache, cache_key, settings)
        if raw_cached is None and cached["image"]:
            raw_cached = bytes(cached["image"])
        if raw_cached:
            hit = raw_cached, ctype_cached
            if is_online and len(hit[0]) > _ONLINE_COVER_KEEP_BYTES:      # 缩图上线前存下的原图：给之前先缩
                hit = await asyncio.to_thread(shrink_cover, hit[0], hit[1], online_target)
            return hit

    existing = _COVER_FLIGHTS.get(cache_key)
    if existing is not None:
        return await asyncio.shield(existing)

    loop = asyncio.get_running_loop()
    fut: asyncio.Future[tuple[bytes, str]] = loop.create_future()
    _COVER_FLIGHTS[cache_key] = fut
    try:
        meta: dict[str, str] = {}
        found: tuple[bytes, str] | None = None
        source_tag = "miss"
        any_failed = False

        if is_online:
            from . import music_online
            if cid.startswith("online:cover:"):
                raw_url = music_online.lookup_cover_url(cid) or ""
                if raw_url:
                    meta["image_url"] = raw_url
            else:
                if online is not None:
                    found = await online.cover_bytes(ident, size)
                    if found:
                        source_tag = "online"
                    elif ":" in ident and not any(ident.startswith(p) for p in ("netease-", "qq-")):
                        try:
                            cmeta = await online.candidate_meta(ident)
                            meta = {
                                "title": str(cmeta.get("title") or ""),
                                "artist": str(cmeta.get("artist") or ""),
                                "album": str(cmeta.get("album") or ""),
                                "image_url": str(cmeta.get("cover") or ""),
                            }
                        except Exception:
                            meta = {}
            if found is None and not meta.get("image_url") and not meta.get("album") and not meta.get("title"):
                raise music.MusicError("没有封面")
        else:
            nd_db = str(getattr(settings, "navidrome_db", "") or "")
            meta = await asyncio.to_thread(_navidrome_db_cover_meta, nd_db, kind, ident)
            if not meta and kind in ("al", "dc"):
                try:
                    al = (await client.album(ident)).get("album") or {}
                    if al.get("name"):
                        meta = {"album_id": ident, "album": al.get("name") or "", "artist": al.get("artist") or "", "image_url": ""}
                except music.MusicError:
                    pass
            if song_meta and not meta.get("title"):
                meta.setdefault("title", song_meta.get("title") or "")
                meta.setdefault("artist", song_meta.get("artist") or "")
                meta.setdefault("album", song_meta.get("album") or "")

            # 库里根本查不到这张专辑/歌曲（比如假编号 al-nocover）：直接报没有封面，不瞎搜外部
            if not meta.get("image_url") and not meta.get("album") and not meta.get("title"):
                raise music.MusicError("没有封面")

        if found is None and (external_enabled or media_transport is not None):
            async with httpx.AsyncClient(transport=media_transport, follow_redirects=False, trust_env=False) as http:
                db_img = meta.get("image_url") or ""
                if db_img:
                    found = await fetch_safe_image(http, _size_provider_image(db_img, size))
                    if found:
                        source_tag = "navidrome-meta"
                    else:
                        any_failed = True
                if found is None and (meta.get("album") or meta.get("title")):
                    ne_url, ne_err = await _search_netease_cover_url(http, meta.get("album") or "", meta.get("artist") or "", meta.get("title") or "")
                    any_failed = any_failed or ne_err
                    if ne_url:
                        found = await fetch_safe_image(http, _size_provider_image(ne_url, size))
                        if found:
                            source_tag = "netease"
                if found is None and (meta.get("album") or meta.get("title")):
                    it_url, it_err = await _search_itunes_cover_url(http, meta.get("album") or "", meta.get("artist") or "", meta.get("title") or "")
                    any_failed = any_failed or it_err
                    if it_url:
                        found = await fetch_safe_image(http, _size_provider_image(it_url, size))
                        if found:
                            source_tag = "itunes"

        now_write = datetime.now(timezone.utc)
        if found is not None:
            data, ctype = found
            if is_online:
                data, ctype = await asyncio.to_thread(shrink_cover, data, ctype, online_target)
            await asyncio.to_thread(_write_cover_cache, cache_key, data, settings)
            if viewer.writes_allowed():
                async with pool.acquire() as conn:
                    await conn.execute(
                        """INSERT INTO music_cover_cache(cache_key, content_type, image, source, checked_at, expires_at)
                           VALUES ($1, $2, NULL, $3, $4, $5)
                           ON CONFLICT (cache_key) DO UPDATE
                           SET content_type=EXCLUDED.content_type, image=NULL, source=EXCLUDED.source,
                               checked_at=EXCLUDED.checked_at, expires_at=EXCLUDED.expires_at""",
                        cache_key,
                        ctype,
                        source_tag,
                        now_write,
                        now_write + COVER_HIT_TTL,
                    )
            fut.set_result((data, ctype))
            return data, ctype

        if (external_enabled or media_transport is not None) and viewer.writes_allowed():
            ttl = ERROR_TTL if any_failed else MISS_TTL
            await asyncio.to_thread(_remove_cover_cache, cache_key, settings)
            async with pool.acquire() as conn:
                await conn.execute(
                    """INSERT INTO music_cover_cache(cache_key, content_type, image, source, checked_at, expires_at)
                       VALUES ($1, '', NULL, $2, $3, $4)
                       ON CONFLICT (cache_key) DO UPDATE
                       SET content_type='', image=NULL, source=EXCLUDED.source,
                           checked_at=EXCLUDED.checked_at, expires_at=EXCLUDED.expires_at""",
                    cache_key,
                    "error" if any_failed else "miss",
                    now_write,
                    now_write + ttl,
                )
        raise music.MusicError("没有封面")
    except BaseException as exc:
        if not fut.done():
            fut.set_exception(exc)
            # 同时在等这张封面的请求照样拿到这个异常；没人等时也算「取过了」，不然垃圾回收时
            # asyncio 会记一条 Future exception was never retrieved（2026-11-16 线上一晚 90 条，全是「没有封面」）
            fut.exception()
        raise
    finally:
        if _COVER_FLIGHTS.get(cache_key) is fut:
            _COVER_FLIGHTS.pop(cache_key, None)
