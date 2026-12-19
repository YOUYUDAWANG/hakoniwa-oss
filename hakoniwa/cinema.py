"""放映厅（2026-11-16）：箱庭里看自己的影视库，接同一台 OCI 上的 Emby。

用户 2026-11-16：「开始做吧  主要在mac浏览器」（之前问的是「往箱庭里面加入播放器 可以播放我的影视库资源」）。
下面的做法是 agent 定的，用户没逐条定：
- 片库、海报、进度都以 Emby 为准，箱庭不另存一份。进度写回 Emby 的用户数据，电视、Infuse 上接着看是同一份。
- 播放：Emby 的片子是 115 STRM。服务端带上浏览器自己的 User-Agent 去要跳转（Emby → P115StrmHelper → 115 CDN），
  把 CDN 地址 302 交给浏览器的 <video>，视频不经过 OCI、也不经过 Cloudflare。CDN 地址和 UA 绑定、不给跨域，
  所以只能用原生 <video src>，不能用 MSE / hls.js。
- 浏览器放不了的（音轨只有 DTS / TrueHD / AC3 / EAC3、MPEG-2 视频、原盘）不在 OCI 上转码（ARM 没显卡，转出来还要走
  Cloudflare），交给 Mac 上的 IINA / Infuse：给它们 STRM 里那条公开的跳转地址（只带 pickcode，不带任何密钥）。
- 2026-11-16 在 Mac 的 Chrome 156 上实测：10-bit HEVC + FLAC、HEVC + AAC、H.264 + AAC 的 MKV 都能直接放；AC3/EAC3 不行。
- 字幕：文字字幕（SRT、ASS、内嵌 subrip）由 Emby 转成 WebVTT，经箱庭同源给 <track>；图片字幕（PGS、DVD）浏览器画不了。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import tempfile
import time
import urllib.parse
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from . import cinema_discovery, cinema_extras, cinema_imdb, cinema_media, cinema_providers, cinema_ratings, clock, domain_registry, media_shadow_events
from .seal import Sealer

TICKS = 10_000_000                     # Emby 的时间单位：100 纳秒
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")   # Emby 的条目编号是数字，版本编号形如 mediasource_22113 或一串十六进制
VIDEO_OK = {"h264", "hevc", "h265", "av1", "vp9", "vp8"}
AUDIO_OK = {"aac", "mp3", "opus", "flac", "vorbis", "alac", "pcm_s16le", "pcm_s24le", "pcm_f32le"}
CONTAINER_OK = {"mkv", "matroska", "mp4", "m4v", "mov", "webm"}
TEXT_SUBS = {"srt", "subrip", "ass", "ssa", "webvtt", "vtt", "mov_text", "text", "sub"}
AUDIO_NAMES = {"dts": "DTS", "truehd": "TrueHD", "ac3": "AC3", "eac3": "EAC3", "pcm_bluray": "蓝光 PCM", "dca": "DTS"}
SORTS = {
    "added": ("DateCreated,SortName", "Descending"),
    "added_asc": ("DateCreated,SortName", "Ascending"),
    "name": ("SortName", "Ascending"),
    "name_desc": ("SortName", "Descending"),
    "year": ("PremiereDate,ProductionYear,SortName", "Descending"),
    "year_asc": ("PremiereDate,ProductionYear,SortName", "Ascending"),
    "rating": ("CommunityRating,SortName", "Descending"),
    "rating_asc": ("CommunityRating,SortName", "Ascending"),
    "random": ("Random", "Ascending"),
}
_LIBRARY_SORT_CACHE: OrderedDict[tuple[Any, ...], tuple[float, list[tuple[dict[str, Any], str, str]]]] = OrderedDict()
_LIBRARY_SORT_TTL = 45.0
_LIBRARY_SORT_MAX = 24
_SCORE_TOKEN_RE = re.compile(r"\b(Bangumi|IMDb|豆瓣)\s+([0-9]+(?:\.[0-9]+)?)\b", re.I)


def _card_sort_score(c: dict[str, Any]) -> float | None:
    """Return the primary displayed score used to sort library cards consistently with UI pills."""
    tokens: dict[str, float] = {}
    raw_score = str(c.get("score") or "")
    for m in _SCORE_TOKEN_RE.finditer(raw_score):
        try:
            v = float(m.group(2))
        except ValueError:
            continue
        if 0 < v <= 10:
            tokens[m.group(1).lower()] = v
    db = c.get("douban")
    db_score = None
    if isinstance(db, dict):
        try:
            v = float(db.get("score") or 0)
            if 0 < v <= 10:
                db_score = v
        except (TypeError, ValueError):
            db_score = None
    emby_rating = None
    try:
        v = float(c.get("rating") or 0)
        if 0 < v <= 10:
            emby_rating = v
    except (TypeError, ValueError):
        emby_rating = None
    if c.get("is_anime"):
        for cand in (tokens.get("bangumi"), db_score, tokens.get("豆瓣"), tokens.get("imdb"), emby_rating):
            if cand is not None:
                return cand
        return None
    for cand in (tokens.get("imdb"), db_score, tokens.get("豆瓣"), emby_rating):
        if cand is not None:
            return cand
    return None


def _item_sort_date(it: dict[str, Any]) -> str:
    """Extract comparable YYYY-MM-DD release date string (empty when undated)."""
    prem = str(it.get("PremiereDate") or "").strip()[:10]
    if len(prem) == 10 and prem[:4].isdigit() and prem[4] == "-" and prem[7] == "-":
        return prem
    yr = it.get("ProductionYear")
    if isinstance(yr, int) and 1800 <= yr <= 2100:
        return f"{yr:04d}-00-00"
    return ""
HIDDEN_VIEWS = {"music", "boxsets", "playlists", "livetv"}
IMAGE_KINDS = {"Primary", "Backdrop", "Thumb", "Logo"}
SUB_FORMATS = {"vtt": "text/vtt", "ass": "text/x-ssa", "srt": "application/x-subrip"}
SUB_LANGS = {"chi": "chi", "zh": "chi", "zho": "chi", "jpn": "jpn", "ja": "jpn", "eng": "eng", "en": "eng"}
_LANG_BADGES = {
    "chi": "中文", "zho": "中文", "zh": "中文", "chs": "简中", "cht": "繁中", "zh-cn": "简中", "zh-tw": "繁中",
    "jpn": "日语", "ja": "日语", "eng": "英语", "en": "英语", "kor": "韩语", "ko": "韩语",
}


class CinemaError(Exception):
    pass


class CinemaOff(CinemaError):
    pass


@dataclass
class Conf:
    url: str
    key: str
    user: str
    public_hosts: tuple[str, ...]
    staging_dir: str = ""
    cinema_media_ssh: str = ""
    cinema_media_timeout: float = 8.0

    @property
    def ready(self) -> bool:
        return bool(self.url and self.key)


def load(settings: Any) -> Conf:
    """读同机的 key 文件；读不到（本机开发、换了机器）就是没接上，接口回 409，页面说没接上。"""
    key = ""
    path = getattr(settings, "emby_key_file", "") or ""
    if path:
        try:
            key = Path(path).read_text().strip()
        except OSError:
            key = ""
    hosts = tuple(h.strip().lower() for h in str(getattr(settings, "emby_public_hosts", "") or "").split(",") if h.strip())
    staging = str(getattr(settings, "emby_staging_dir", "") or "").strip()
    return Conf(url=str(getattr(settings, "emby_url", "") or "").rstrip("/"), key=key,
                user=str(getattr(settings, "emby_user", "") or ""), public_hosts=hosts, staging_dir=staging,
                cinema_media_ssh=str(getattr(settings, "cinema_media_ssh", "") or ""))


def check_id(value: str) -> str:
    v = str(value or "")
    if not ID_RE.match(v):
        raise CinemaError("编号不对")
    return v


_STAGING_CACHE: dict[str, Any] = {"dir": "", "at": 0.0, "map": {}}
_PICKCODE_RX = re.compile(r"pickcode=([A-Za-z0-9]+)", re.I)
_CUT_WEB_RX = re.compile(
    r"(?:\b(?:web-?dl|webrip|netflix|nf|abema|baha|bilibili|crunchyroll|cr|amzn|dsnp|hidive|adn|anipass)\b"
    r"|\[(?:ANi|SubsPlease|Erai-raws|Nekomoe[^\]]*|TSDM[^\]]*|Sakurato|UHA-WINGS)\])",
    re.I,
)
_CUT_BD_RX = re.compile(r"\b(?:bdrip|blu-?ray|bdremux|remux|vcb-studio|moozzi2|reinforce|bd\s*1080)\b", re.I)
_CUT_TV_RX = re.compile(r"(?:\b(?:at-x|bs11|tokyo\s*mx|tvrip|hdtv)\b|\btv\s*1080|tv放送|【tv)", re.I)
_OVA_MARKER_RX = re.compile(r"(?:\bs00e\d+\b|\b(?:ova|oad|sp|specials?|extra)\d*\b|特典|番外|总集篇|総集編)", re.I)
_OVA_ABS_EP_RX = re.compile(r"\[\s*0*(\d{2,3})\s*\((?:OVA|OAD|SP|Special)\)\s*\]", re.I)
_SUB_STRIP_TAIL_RX = re.compile(r"\s*\|\s*(?:简体|繁体|双语|未知|[A-Za-z]+)\s*\|\s*迅雷\s*$")
_SUB_GENERIC_CJK = {
    "简中", "繁中", "简体", "繁体", "双语", "中字", "日字", "英字", "字幕",
    "简体中文", "繁体中文", "简日双语", "繁日双语", "繁日雙語", "中文字幕", "日语字幕", "未命名字幕",
}


def resolve_staging_release(source: dict[str, Any] | None, staging_dir: str) -> str:
    """用 STRM 里的 pickcode 反查 catalog-staging 原始发布文件名（恢复压制组与 TV/WEB/BD 制式标签）。"""
    if not source or not staging_dir:
        return ""
    m = _PICKCODE_RX.search(str(source.get("Path") or ""))
    if not m:
        return ""
    pc = m.group(1).lower()
    now = time.monotonic()
    if _STAGING_CACHE["dir"] != staging_dir or now - _STAGING_CACHE["at"] > 300:
        mapping: dict[str, str] = {}
        try:
            root = Path(staging_dir)
            if root.is_dir():
                for sp in root.rglob("*.strm"):
                    try:
                        mp = _PICKCODE_RX.search(sp.read_text(encoding="utf-8", errors="ignore"))
                        if mp:
                            mapping[mp.group(1).lower()] = str(sp.relative_to(root))
                    except OSError:
                        continue
        except OSError:
            mapping = {}
        _STAGING_CACHE.update(dir=staging_dir, at=now, map=mapping)
    return str(_STAGING_CACHE["map"].get(pc) or "")


class ReleaseIndex:
    """Refresh outside the playback path. Keep the last good snapshot if the organizer is down."""

    def __init__(self) -> None:
        self.entries: dict[str, str] = {}
        self.revision = ""
        self.next_check = 0.0
        self.task: asyncio.Task | None = None

    async def _refresh(self, settings: Conf) -> None:
        self.next_check = time.monotonic() + 30
        try:
            result = await cinema_media.Client(settings).call("release_index", revision=self.revision)
        except (cinema_media.CinemaMediaError, OSError):
            return
        if not isinstance(result, dict) or not result.get("ok"):
            return
        if isinstance(result.get("entries"), dict):
            self.entries = result["entries"]
            self.revision = str(result.get("revision") or "")
        self.next_check = time.monotonic() + 300

    def warm(self, settings: Conf) -> None:
        if not settings.cinema_media_ssh or time.monotonic() < self.next_check:
            return
        if not self.task or self.task.done():
            self.task = asyncio.create_task(self._refresh(settings))

    async def lookup(self, settings: Conf, source: dict[str, Any] | None, wait: float) -> str:
        if not settings.cinema_media_ssh:
            return await asyncio.to_thread(resolve_staging_release, source, settings.staging_dir)
        match = _PICKCODE_RX.search(str((source or {}).get("Path") or ""))
        if not match:
            return ""
        self.warm(settings)
        if not self.entries and self.task:
            await asyncio.wait([self.task], timeout=wait)
        key = hashlib.sha256(match.group(1).lower().encode()).hexdigest()
        return self.entries.get(key, "")


_RELEASES = ReleaseIndex()


# Verified title variants belong to a specific work. Never infer an edition from the release group.
# https://aniplexusa.com/pdf/PR_021415_The_Anthem_of_the_Heart.pdf
_MOVIE_ALIASES = {
    "364111": ("The Anthem of the Heart", "Kokoro ga Sakebitagatterunda"),
}


def _movie_alias(query: str) -> str:
    normalized = query.strip().rstrip(".。").casefold()
    return next((tid for tid, labels in _MOVIE_ALIASES.items()
                 if any(label.casefold() == normalized for label in labels)), "")


def _library_label(row: dict[str, Any]) -> str:
    folders = str(row.get("Path") or "").split("/")
    return next((part for part in folders if part in ("动画电影", "真人电影", "动画剧集", "真人剧集")), "")


def _is_anime_view(name: str | None) -> bool:
    s = str(name or "").lower()
    return any(tok in s for tok in ("动画", "动漫", "番", "anime"))


def _is_anime_item(it: dict[str, Any], *, view_name: str = "", overview_score: str = "") -> bool:
    if _is_anime_view(view_name):
        return True
    if _library_label(it) in ("动画电影", "动画剧集"):
        return True
    genres = [str(g).strip().lower() for g in (it.get("Genres") or []) if g]
    if any(g in ("动画", "animation", "anime", "动漫") for g in genres):
        return True
    sc = overview_score.lower()
    return "bangumi" in sc or "anilist" in sc


def _with_cached_bangumi(it: dict[str, Any], score: str, *, is_anime: bool) -> str:
    if not is_anime or "bangumi" in score.lower():
        return score
    hit = cinema_discovery.bgm_subject_cached(it.get("Name"), it.get("OriginalTitle"), it.get("ProductionYear"))
    val = float(hit.get("score") or 0)
    if 0 < val <= 10:
        parts = [f"Bangumi {val:.1f}", *[s.strip() for s in score.split("·") if s.strip()]]
        return " · ".join(parts)
    return score


_COUNTRY_LANG: dict[str, str] = {
    "united states": "en", "united states of america": "en", "usa": "en", "us": "en", "美国": "en",
    "united kingdom": "en", "uk": "en", "gb": "en", "great britain": "en", "英国": "en",
    "canada": "en", "ca": "en", "加拿大": "en",
    "australia": "en", "au": "en", "澳大利亚": "en",
    "new zealand": "en", "nz": "en", "新西兰": "en",
    "ireland": "en", "ie": "en", "爱尔兰": "en",
    "japan": "ja", "jp": "ja", "日本": "ja",
    "south korea": "ko", "korea": "ko", "republic of korea": "ko", "kr": "ko", "韩国": "ko",
    "hong kong": "yue", "hk": "yue", "香港": "yue", "中国香港": "yue",
    "china": "zh", "cn": "zh", "中国": "zh", "中国大陆": "zh", "people's republic of china": "zh",
    "taiwan": "zh", "tw": "zh", "台湾": "zh", "中国台湾": "zh",
    "singapore": "zh", "sg": "zh", "新加坡": "zh",
    "france": "fr", "fr": "fr", "法国": "fr",
    "germany": "de", "de": "de", "德国": "de", "austria": "de", "at": "de", "奥地利": "de",
    "italy": "it", "it": "it", "意大利": "it",
    "spain": "es", "es": "es", "西班牙": "es",
    "mexico": "es", "mx": "es", "墨西哥": "es",
    "argentina": "es", "ar": "es", "阿根廷": "es",
    "colombia": "es", "co": "es", "哥伦比亚": "es",
    "sweden": "sv", "se": "sv", "瑞典": "sv",
    "denmark": "da", "dk": "da", "丹麦": "da",
    "norway": "no", "no": "no", "挪威": "no",
    "russia": "ru", "ru": "ru", "俄罗斯": "ru", "soviet union": "ru", "苏联": "ru",
    "poland": "pl", "pl": "pl", "波兰": "pl",
    "iran": "fa", "ir": "fa", "伊朗": "fa",
    "india": "hi", "in": "hi", "印度": "hi",
    "thailand": "th", "th": "th", "泰国": "th",
    "brazil": "pt", "br": "pt", "巴西": "pt", "portugal": "pt", "pt": "pt", "葡萄牙": "pt",
    "netherlands": "nl", "nl": "nl", "荷兰": "nl",
    "belgium": "fr", "be": "fr", "比利时": "fr",
    "turkey": "tr", "tr": "tr", "土耳其": "tr",
}

_ISO2_TO_ISO1: dict[str, str] = {
    "eng": "en", "en": "en",
    "jpn": "ja", "ja": "ja",
    "kor": "ko", "ko": "ko",
    "yue": "yue", "cantonese": "yue",
    "chi": "zh", "zho": "zh", "zh": "zh", "cmn": "zh", "chs": "zh", "cht": "zh",
    "fre": "fr", "fra": "fr", "fr": "fr",
    "ger": "de", "deu": "de", "de": "de",
    "ita": "it", "it": "it",
    "spa": "es", "es": "es",
    "swe": "sv", "sv": "sv",
    "dan": "da", "da": "da",
    "nor": "no", "nob": "no", "nno": "no", "no": "no",
    "rus": "ru", "ru": "ru",
    "pol": "pl", "pl": "pl",
    "per": "fa", "fas": "fa", "fa": "fa",
    "hin": "hi", "hi": "hi",
    "tha": "th", "th": "th",
    "por": "pt", "pt": "pt",
    "dut": "nl", "nld": "nl", "nl": "nl",
    "tur": "tr", "tr": "tr",
    "ara": "ar", "ar": "ar",
}


def _stream_audio_langs(src: dict[str, Any] | None) -> set[str]:
    langs: set[str] = set()
    for s in (src or {}).get("MediaStreams") or []:
        if s.get("Type") != "Audio":
            continue
        raw_lang = str(s.get("Language") or "").strip().lower().split("-")[0]
        title = f"{s.get('DisplayTitle') or ''} {s.get('Title') or ''}".lower()
        if raw_lang in _ISO2_TO_ISO1:
            langs.add(_ISO2_TO_ISO1[raw_lang])
        if any(tok in title for tok in ("cantonese", "yue", "粤语", "粵語", "粤配")):
            langs.add("yue")
    return langs


def resolve_original_language(
    it: dict[str, Any],
    *,
    series_item: dict[str, Any] | None = None,
    src: dict[str, Any] | None = None,
) -> str:
    """推导作品原始语言（ISO-639-1，粤语为 yue），供播放器默认锁定原声音轨、避免漂移到俄配/国配/导评。"""
    meta = series_item or it
    orig = str(meta.get("OriginalTitle") or it.get("OriginalTitle") or "").strip()
    raw_locs = meta.get("ProductionLocations") or it.get("ProductionLocations") or []
    locs = [str(x).strip().lower() for x in raw_locs if str(x or "").strip()]
    loc_langs: list[str] = []
    for loc in locs:
        code = _COUNTRY_LANG.get(loc)
        if code and code not in loc_langs:
            loc_langs.append(code)
    stream_langs = _stream_audio_langs(src)

    # 1. 原片名含唯一脚本文字（假名/谚文/西里尔/泰文/天城文/阿拉伯文）直接判定
    if orig:
        if re.search(r"[\u3040-\u30ff]", orig):
            return "ja"
        if re.search(r"[\uac00-\ud7af]", orig):
            return "ko"
        if re.search(r"[\u0400-\u04ff]", orig):
            return "ru"
        if re.search(r"[\u0e00-\u0e7f]", orig):
            return "th"
        if re.search(r"[\u0900-\u097f]", orig):
            return "hi"
        if re.search(r"[\u0600-\u06ff]", orig):
            return "ar"
        if re.search(r"[\u4e00-\u9fff]", orig):
            if "ja" in loc_langs:
                return "ja"
            if "yue" in loc_langs:
                return "yue"
            if "zh" in loc_langs:
                return "zh"
            if _is_anime_item(meta) or _is_anime_item(it):
                return "ja"
            return "zh"

    # 2. 产地列表（兼顾英法合拍英语片如 The Substance：英文原名 + 片源含 eng 而无 fre）
    if loc_langs:
        if (
            "en" in loc_langs
            and loc_langs[0] != "en"
            and orig
            and orig.isascii()
            and re.search(r"[A-Za-z]", orig)
            and stream_langs
            and "en" in stream_langs
            and loc_langs[0] not in stream_langs
        ):
            return "en"
        if stream_langs:
            for code in loc_langs:
                if code in stream_langs or (code == "yue" and "zh" in stream_langs):
                    return code
        return loc_langs[0]

    # 3. 无产地时的轻量兜底：已知 Bangumi 番剧优先日语，其余拉丁原名默认英语
    if (_is_anime_item(meta) or _is_anime_item(it)) and cinema_discovery.bgm_subject_cached(
        meta.get("Name") or it.get("Name"),
        orig,
        meta.get("ProductionYear") or it.get("ProductionYear"),
    ):
        return "ja"
    if orig and re.search(r"[A-Za-z]", orig):
        return "en"
    return ""


def detect_timing_cut(release_name: str, duration: float | None = None, sibling_durations: list[float] | None = None) -> tuple[str, str, float]:
    """识别片源时间轴制式：('tv'|'web'|'bd'|'', 中文标签, 与同季标准流媒体版的秒数差)。"""
    s = str(release_name or "")
    gap = 0.0
    if duration and sibling_durations:
        valid = sorted(d for d in sibling_durations if 900 <= d <= 3600)
        if len(valid) >= 2:
            base = valid[len(valid) // 2]
            if duration - base >= 12.0:
                gap = round(duration - base, 1)
    if _CUT_TV_RX.search(s):
        return "tv", "TV放送版", gap
    if _CUT_BD_RX.search(s):
        return "bd", "蓝光BD版", gap
    if _CUT_WEB_RX.search(s):
        return "web", "流媒体版", gap
    if gap >= 14.0:
        return "tv", "TV放送版", gap
    return "", "", gap


def _extract_sub_ep(clean_name: str) -> tuple[int | None, int | None, bool]:
    s = re.sub(r"\.(?:srt|ass|ssa|vtt|sub|sc|tc|chs|cht|jpn|ja|zh|eng|en)\b", "", clean_name, flags=re.I)
    s = re.sub(r"\[(?:cc|[0-9A-Fa-f]{8})\]", "", s, flags=re.I)
    s = re.sub(r"\b(?:19\d\d|20\d\d|2160p|1080p|1089p|720p|480p|1920x1080|1280x720|x264|x265|h\.?264|h\.?265|hevc|av1|10bit|8bit|aac(?:2\.0)?)\b", " ", s, flags=re.I)
    is_ova = bool(_OVA_MARKER_RX.search(clean_name))
    if m := re.search(r"\bS0*(\d{1,2})\s*(?:E|EP|-)\s*0*(\d{1,3})(?:v\d+)?\b", s, re.I):
        return int(m.group(1)), int(m.group(2)), is_ova or int(m.group(1)) == 0
    if m := re.search(r"\b0*(\d{1,2})x0*(\d{2,3})\b", s, re.I):
        return int(m.group(1)), int(m.group(2)), is_ova
    if m := re.search(r"第\s*0*(\d{1,3})\s*[话集話回]", s):
        return None, int(m.group(1)), is_ova
    if m := re.search(r"\bEP?\s*0*(\d{1,3})(?:v\d+)?\b", s, re.I):
        return None, int(m.group(1)), is_ova
    if m := re.search(r"\[\s*0*(\d{1,3})(?:v\d+)?(?:\s*\((?:OVA|OAD|SP|Special)\))?\s*\]", s, re.I):
        return None, int(m.group(1)), is_ova
    if m := re.search(r"(?:-\s*|\s+)0*(\d{1,3})(?:v\d+)?(?:\s*$|[\s\.\[\(\-_])", s):
        ep = int(m.group(1))
        if ep <= 300:
            return None, ep, is_ova
    if m := re.search(r"[\u4e00-\u9fff\u3040-\u30ff]0*(\d{2})(?:\s*$|\.)", s):
        return None, int(m.group(1)), is_ova
    return None, None, is_ova


def _cjk_core(text: str) -> str:
    return "".join(re.findall(r"[\u4e00-\u9fff\u3040-\u30ff]+", text))


def _has_kana(text: str) -> bool:
    return bool(re.search(r"[\u3040-\u30ff]", text))


def _cjk_title_matches(cand_cjk: str, target_cjks: list[str]) -> bool:
    if len(cand_cjk) < 3 or not target_cjks:
        return True
    cand_kana = _has_kana(cand_cjk)
    same_script = [t for t in target_cjks if _has_kana(t) == cand_kana]
    # 当 Emby 未填日文 OriginalTitle（只有中文剧名）时，不拿纯中文剧名误杀 Jimaku 的日文假名原名字幕
    if not same_script:
        return True
    for t in same_script:
        if cand_cjk in t or t in cand_cjk:
            return True
        if len(cand_cjk) == len(t):
            same_pos = sum(1 for a, b in zip(cand_cjk, t) if a == b)
            if same_pos / len(t) >= 0.65:
                return True
        sa, sb = set(cand_cjk), set(t)
        if sa and sb and len(sa & sb) / len(sa | sb) >= 0.5:
            return True
    return False


def filter_and_rank_subtitles(
    rows: list[dict[str, Any]],
    *,
    emby_lang: str = "chi",
    item_type: str = "",
    titles: list[str] | None = None,
    ep_name: str = "",
    season: int | None = None,
    episode: int | None = None,
    staging_release: str = "",
    video_cut: str = "",
    gap_sec: float = 0.0,
) -> tuple[list[dict[str, Any]], str]:
    """剔除错番/错集/OVA误配正片第1集的脏字幕，并按片源时间轴制式（WEB/BD/TV）匹配度排序。"""
    target_cjks = []
    for t in (titles or []):
        ct = _cjk_core(t)
        if len(ct) >= 3 and ct not in _SUB_GENERIC_CJK and ct not in target_cjks:
            target_cjks.append(ct)
    ova_abs_ep: int | None = None
    if m_ova := _OVA_ABS_EP_RX.search(staging_release):
        ova_abs_ep = int(m_ova.group(1))
    ep_name_cjk = _cjk_core(ep_name) if len(_cjk_core(ep_name)) >= 3 else ""

    kept: list[tuple[tuple[Any, ...], dict[str, Any], bool]] = []
    dropped_mismatch = 0
    for s in rows[:35]:
        sid = str(s.get("Id") or "").strip()
        if not sid:
            continue
        raw_name = str(s.get("Name") or "未命名字幕")[:160]
        clean = _SUB_STRIP_TAIL_RX.sub("", re.sub(r"^\[MEIAMSUB\]\s*", "", raw_name, flags=re.I)).strip()
        stem = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", clean).strip()
        is_hex_hash = bool(re.fullmatch(r"[0-9a-fA-F]{32,40}", stem))
        hash_match = bool(s.get("IsHashMatch"))

        if not hash_match and not is_hex_hash:
            # 1) 提取标题前缀核对是否串到了同名局部词的别的番（如《学生会也有洞》混入《妄想学生会》）
            head = re.sub(r"^(\[[^\]]+\]|【[^】]+】)\s*", "", clean)
            head = re.split(r"(?:\bS0*\d+|\bEP?\s*\d+|第\s*\d+\s*[话集話回]|\[\d+|\s-\s|\s0*\d{2}\b)", head, maxsplit=1, flags=re.I)[0]
            head_cjk = _cjk_core(head)
            for g in _SUB_GENERIC_CJK:
                head_cjk = head_cjk.replace(g, "")
            if len(head_cjk) >= 3 and target_cjks and not _cjk_title_matches(head_cjk, target_cjks):
                dropped_mismatch += 1
                continue

            # 2) 季集与 OVA/特典严格核对
            cand_s, cand_ep, cand_ova = _extract_sub_ep(clean)
            if item_type == "Episode":
                if season == 0:
                    ep_title_hit = bool(ep_name_cjk and ep_name_cjk[:4] in _cjk_core(clean))
                    ova_ep_hit = bool(ova_abs_ep and cand_ep == ova_abs_ep)
                    if not (cand_ova or ova_ep_hit or ep_title_hit):
                        dropped_mismatch += 1
                        continue
                elif episode is not None:
                    if cand_ova and cand_ep != episode:
                        dropped_mismatch += 1
                        continue
                    if cand_ep is not None and cand_ep != episode:
                        dropped_mismatch += 1
                        continue
                    if cand_s is not None and season is not None and cand_s != season and cand_s == 0:
                        dropped_mismatch += 1
                        continue

        sub_cut, sub_cut_label, _ = detect_timing_cut(clean)
        cut_score = 0
        notes: list[str] = []
        if sub_cut_label:
            notes.append(sub_cut_label.replace("版", "轴"))
        if video_cut and sub_cut:
            if video_cut == sub_cut:
                cut_score = 3
                notes.append("同源匹配")
            elif video_cut == "tv" and sub_cut == "web":
                cut_score = -1
                notes.append(f"与TV片源约差{int(round(gap_sec))}s" if gap_sec >= 8 else "与TV片源可能有赞助/过场差")
            else:
                cut_score = -1
                notes.append("片源制式不同")
        elif video_cut == "tv" and not sub_cut and not hash_match:
            notes.append("片源为TV放送版")
        if is_hex_hash and not hash_match:
            notes.append("未标集号")

        cand_s2, cand_ep2, cand_ova2 = _extract_sub_ep(clean)
        exact_ep = (
            (item_type == "Episode" and season == 0 and (cand_ova2 or (ova_abs_ep is not None and cand_ep2 == ova_abs_ep)))
            or (item_type == "Episode" and season != 0 and episode is not None and cand_ep2 == episode)
        )
        fmt = str(s.get("Format") or "").lower()
        bilingual = any(k in raw_name for k in ("双语", "雙語", "简日", "繁日", "JPSC", "JPTC"))
        rank_key = (
            1 if hash_match else 0,
            0 if (is_hex_hash and item_type == "Episode") else 1,
            1 if exact_ep else 0,
            cut_score,
            1 if bilingual else 0,
            1 if fmt in ("ass", "ssa", "srt") else 0,
            float(s.get("CommunityRating") or 0.0),
            int(s.get("DownloadCount") or 0),
        )
        entry = {
            "id": sid,
            "name": raw_name,
            "provider": str(s.get("ProviderName") or ""),
            "format": fmt,
            "lang": str(s.get("ThreeLetterISOLanguageName") or emby_lang),
            "downloads": s.get("DownloadCount"),
            "rating": s.get("CommunityRating"),
            "hash_match": hash_match,
            "cut": sub_cut,
            "match_note": " · ".join(notes),
        }
        kept.append((rank_key, entry, is_hex_hash and not hash_match))

    if item_type == "Episode" and any(not is_hex for _, _, is_hex in kept):
        kept = [row for row in kept if not row[2]]
    kept.sort(key=lambda x: x[0], reverse=True)
    items = [entry for _, entry, _ in kept[:20]]

    hint = ""
    if not items and dropped_mismatch > 0:
        if season == 0:
            hint = "已自动过滤正片第 1 集等错配字幕；OVA 特典可切日语字幕搜索，或换带内封字幕片源"
        else:
            hint = "已自动过滤其他集数或同名错番字幕，可切换语种再试"
    elif video_cut == "tv":
        diff_txt = f"（比流媒体版长约 {int(round(gap_sec))} 秒）" if gap_sec >= 8 else ""
        hint = f"当前片源为 TV 放送版{diff_txt}，若挂载流媒体字幕偏快，点上方「+5s」即可推迟对齐"
    return items, hint


# ---------- 浏览器能不能直接放 ----------

def _streams(source: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    return [s for s in (source.get("MediaStreams") or []) if s.get("Type") == kind]


def compat(source: dict[str, Any] | None) -> dict[str, Any]:
    """Mac 上的 Chrome 能不能直接放这个版本。ok=None 是不知道（Emby 还没探测过格式）：先在浏览器里试，放不了再交给外部播放器。"""
    if not source:
        return {"ok": None, "why": "Emby 还没读过这个文件的格式", "audio": None}
    container = str(source.get("Container") or "").lower()
    videos, audios = _streams(source, "Video"), _streams(source, "Audio")
    if not videos and not audios:
        return {"ok": None, "why": "Emby 还没读过这个文件的格式", "audio": None}
    if container in ("iso", "bluray", "dvd", "bdmv", "m2ts", "ts", "mpegts"):
        return {"ok": False, "why": "原盘或 TS 格式，浏览器放不了", "audio": None}
    if container and container not in CONTAINER_OK and container != "strm":
        return {"ok": False, "why": f"{container.upper()} 格式浏览器放不了", "audio": None}
    vcodec = str(videos[0].get("Codec") or "").lower() if videos else ""
    if videos and vcodec not in VIDEO_OK:
        return {"ok": False, "why": f"视频是 {vcodec.upper() or '未知编码'}，浏览器放不了", "audio": None}
    playable = [a for a in audios if str(a.get("Codec") or "").lower() in AUDIO_OK]
    if audios and not playable:
        names = sorted({AUDIO_NAMES.get(str(a.get("Codec") or "").lower(), str(a.get("Codec") or "").upper()) for a in audios})
        return {"ok": False, "why": f"音轨是 {' / '.join(names)}，浏览器放不了", "audio": None}
    # Chrome 只放第一条它认得的音轨（切不了音轨）。默认音轨放不了、换成了别的，要说一声
    default = next((a for a in audios if a.get("IsDefault")), audios[0] if audios else None)
    chosen = playable[0] if playable else None
    note = ""
    if chosen and default and chosen is not default:
        note = f"浏览器只能放「{track_label(chosen)}」这条音轨"
    return {"ok": True, "why": note, "audio": track_label(chosen) if chosen else None}


def track_label(stream: dict[str, Any] | None) -> str:
    if not stream:
        return ""
    return str(stream.get("DisplayTitle") or stream.get("Title") or stream.get("Language") or stream.get("Codec") or "")


def subtitles(source: dict[str, Any] | None) -> list[dict[str, Any]]:
    """能给浏览器的文字字幕（Emby 转成 WebVTT）。中文排前面，默认那条标出来。"""
    out = []
    for s in _streams(source or {}, "Subtitle"):
        codec = str(s.get("Codec") or "").lower()
        if codec not in TEXT_SUBS:
            continue
        lang = str(s.get("Language") or "").lower()
        title = str(s.get("Title") or "")
        label = title or str(s.get("DisplayTitle") or lang or "字幕")
        zh = lang in ("chi", "zho", "chs", "cht", "zh", "zh-cn", "zh-tw") or any(k in (title + label) for k in ("中", "简", "繁", "chs", "cht", "CHS", "SC", "TC"))
        out.append({"index": int(s.get("Index") or 0), "label": label, "lang": lang, "zh": zh,
                    "default": bool(s.get("IsDefault")), "forced": bool(s.get("IsForced")), "codec": codec,
                    "external": bool(s.get("IsExternal"))})
    out.sort(key=lambda x: (not x["zh"], not x["default"], x["index"]))
    return out


def dv_profile(source: dict[str, Any] | None) -> int | None:
    """杜比视界的 Profile（Emby 写在 ExtendedVideoSubType，比如 DoviProfile50 → 5）。不是杜比视界就 None。
    Profile 5 没有 HDR10 兼容层，Mac 应用里的 mpv（libmpv 渲染接口只有旧渲染器）处理不了，颜色会偏。"""
    v = next(iter(_streams(source or {}, "Video")), None) or {}
    m = re.match(r"DoviProfile(\d)", str(v.get("ExtendedVideoSubType") or ""))
    return int(m.group(1)) if m else None


def image_subs_only(source: dict[str, Any] | None) -> bool:
    subs = _streams(source or {}, "Subtitle")
    return bool(subs) and not any(str(s.get("Codec") or "").lower() in TEXT_SUBS for s in subs)


def media_specs(source: dict[str, Any] | None) -> dict[str, Any]:
    """提炼清晰可读的规格徽标（分辨率、HDR/杜比视界、视频/音轨编码、字幕语种、大小）。"""
    if not source:
        return {"resolution": "", "video": "", "hdr": "", "audio": "", "subs": [], "size_gb": None, "badges": []}
    videos, audios, subs = _streams(source, "Video"), _streams(source, "Audio"), _streams(source, "Subtitle")
    v = videos[0] if videos else {}
    h, w = int(v.get("Height") or 0), int(v.get("Width") or 0)
    res = "4K" if (h >= 2000 or w >= 3600) else ("1080p" if h >= 1000 else ("720p" if h >= 680 else (f"{h}p" if h else "")))
    vcodec = str(v.get("Codec") or "").upper()
    if vcodec == "H264":
        vcodec = "H.264"
    dv = dv_profile(source)
    vrange = f"{v.get('VideoRange') or ''} {v.get('VideoRangeType') or ''} {v.get('ColorTransfer') or ''}".lower()
    if dv is not None:
        hdr = f"杜比视界 P{dv}" if dv == 5 else "杜比视界"
    elif "hlg" in vrange:
        hdr = "HLG"
    elif "hdr" in vrange or "smpte2084" in vrange or "pq" in vrange:
        hdr = "HDR10"
    else:
        hdr = ""
    default_a = next((a for a in audios if a.get("IsDefault")), audios[0] if audios else None)
    audio_str = ""
    if default_a:
        ac = str(default_a.get("Codec") or "").lower()
        aname = AUDIO_NAMES.get(ac, ac.upper())
        ch = int(default_a.get("Channels") or 0)
        ch_str = "7.1" if ch >= 8 else ("5.1" if ch == 6 else ("2.0" if ch == 2 else ""))
        audio_str = " ".join(x for x in (aname, ch_str) if x)
    sub_langs: list[str] = []
    for s in subs:
        lang = str(s.get("Language") or "").lower()
        title = f"{s.get('Title') or ''} {s.get('DisplayTitle') or ''}"
        badge = _LANG_BADGES.get(lang, "")
        if not badge:
            low_t = title.lower()
            if any(k in title for k in ("简", "CHS", "SC")) or "chinese simplified" in low_t:
                badge = "简中"
            elif any(k in title for k in ("繁", "CHT", "TC")) or "chinese traditional" in low_t:
                badge = "繁中"
            elif "中" in title or "chinese" in low_t or "chi" in low_t or "zho" in low_t:
                badge = "中文"
            elif any(k in title for k in ("日", "JP", "JPN")) or "japanese" in low_t:
                badge = "日语"
            elif "english" in low_t or lang in ("eng", "en"):
                badge = "英语"
            else:
                badge = str(s.get("DisplayLanguage") or s.get("Language") or s.get("Codec") or "").strip()[:16]
        if badge and badge not in sub_langs:
            sub_langs.append(badge)
    raw_size = int(source.get("Size") or 0)
    size_gb = round(raw_size / (1024 ** 3), 2) if raw_size > 0 else None
    badges = [x for x in (res, hdr, vcodec, audio_str) if x]
    return {"resolution": res, "video": vcodec, "hdr": hdr, "audio": audio_str,
            "subs": sub_langs[:4], "size_gb": size_gb, "badges": badges}


def media_versions(item: dict[str, Any], chosen_id: str = "") -> list[dict[str, Any]]:
    """多版本列表（1080p / 4K / 不同压制组）：方便详情页和播放器手动切换。"""
    out = []
    for s in item.get("MediaSources") or []:
        sid = str(s.get("Id") or "")
        sp = media_specs(s)
        c = compat(s)
        parts = list(sp["badges"])
        if sp["size_gb"]:
            parts.append(f"{sp['size_gb']} GB")
        label = " · ".join(parts) or str(s.get("Name") or sid or "默认版本")
        out.append({"id": sid, "name": str(s.get("Name") or ""), "label": label,
                    "size_gb": sp["size_gb"], "playable": c["ok"], "selected": sid == chosen_id, "specs": sp})
    return out


def chapters(item: dict[str, Any] | None) -> list[dict[str, Any]]:
    """片源自带章节与 Emby 片头/片尾标记（用于进度条刻度与一键跳过 OP/ED）。"""
    out = []
    for ch in (item or {}).get("Chapters") or []:
        ticks = int(ch.get("StartPositionTicks") or 0)
        start = round(max(0, ticks) / TICKS, 2)
        name = str(ch.get("Name") or "").strip()
        marker = str(ch.get("MarkerType") or "").strip()
        out.append({"name": name, "start": start, "marker": marker})
    out.sort(key=lambda x: x["start"])
    return out


def pick_source(item: dict[str, Any], preferred_id: str = "") -> dict[str, Any] | None:
    """多版本的片子（同一部电影 1080p 和 4K）：指定版本优先，否则先挑浏览器能放的。"""
    sources = item.get("MediaSources") or []
    if not sources:
        return None
    if preferred_id:
        for s in sources:
            if str(s.get("Id") or "") == preferred_id:
                return s
    for s in sources:
        if compat(s)["ok"]:
            return s
    return sources[0]


def external_url(source: dict[str, Any] | None) -> str:
    """交给 IINA / Infuse 的地址：STRM 里那条公开的跳转地址（P115StrmHelper，只带 pickcode）。不是 http 地址就不给。"""
    path = str((source or {}).get("Path") or "")
    if not path.startswith("https://"):
        return ""
    q = urllib.parse.parse_qs(urllib.parse.urlparse(path).query)
    if any(k.lower() in ("api_key", "apikey", "token", "x-emby-token") for k in q):
        return ""        # 带密钥的地址不交给浏览器
    return path


# ---------- 给页面的样子 ----------

def _img(item_id: str, kind: str, tag: str | None, width: int) -> str | None:
    if not tag:
        return None
    return f"/api/cinema/img/{item_id}/{kind}?w={width}&tag={urllib.parse.quote(tag)}"


def progress(user_data: dict[str, Any] | None, runtime_ticks: int | None) -> dict[str, Any]:
    ud = user_data or {}
    pos = int(ud.get("PlaybackPositionTicks") or 0)
    run = int(runtime_ticks or 0)
    return {"position": round(pos / TICKS, 1), "duration": round(run / TICKS, 1) if run else None,
            "percent": round(float(ud.get("PlayedPercentage") or (pos * 100 / run if run else 0)), 1) if pos else 0,
            "played": bool(ud.get("Played")), "unplayed": ud.get("UnplayedItemCount")}


SCORE_RE = re.compile(r"^\s*【作品评分】\s*(.+?)\s*$", re.M)


def split_overview(text: str | None) -> tuple[str, str]:
    """刮削时塞进简介开头的「【作品评分】Bangumi 7.7 · AniList 73%」拆出来：(干净的简介, 评分那一句)。"""
    raw = str(text or "")
    m = SCORE_RE.search(raw)
    score = m.group(1).strip() if m else ""
    body = SCORE_RE.sub("", raw).strip()
    return re.sub(r"\n{3,}", "\n\n", body), score


def _backdrop(it: dict[str, Any], width: int = 1600) -> str | None:
    own = (it.get("BackdropImageTags") or [None])[0]
    if own:
        return _img(str(it.get("Id") or ""), "Backdrop", own, width)
    if it.get("ParentBackdropItemId") and it.get("ParentBackdropImageTags"):
        return _img(str(it["ParentBackdropItemId"]), "Backdrop", it["ParentBackdropImageTags"][0], width)
    return None


def _logo(it: dict[str, Any]) -> str | None:
    tag = (it.get("ImageTags") or {}).get("Logo")
    if tag:
        return _img(str(it.get("Id") or ""), "Logo", tag, 600)
    if it.get("ParentLogoItemId") and it.get("ParentLogoImageTag"):
        return _img(str(it["ParentLogoItemId"]), "Logo", it["ParentLogoImageTag"], 600)
    return None


def card(it: dict[str, Any], *, wide: bool = False, is_anime: bool | None = None) -> dict[str, Any]:
    """一张卡：海报（竖）或者剧照（横，继续观看用）。"""
    iid = str(it.get("Id") or "")
    tags = it.get("ImageTags") or {}
    kind = it.get("Type")
    poster = _img(iid, "Primary", tags.get("Primary"), 360)
    if kind == "Episode" and it.get("SeriesId") and it.get("SeriesPrimaryImageTag"):
        poster = _img(str(it["SeriesId"]), "Primary", it.get("SeriesPrimaryImageTag"), 360)
    still = None
    if wide:
        if kind == "Episode" and tags.get("Primary"):
            still = _img(iid, "Primary", tags.get("Primary"), 640)
        elif tags.get("Thumb"):
            still = _img(iid, "Thumb", tags.get("Thumb"), 640)
        elif it.get("BackdropImageTags"):
            still = _img(iid, "Backdrop", it["BackdropImageTags"][0], 640)
        elif it.get("ParentBackdropItemId") and it.get("ParentBackdropImageTags"):
            still = _img(str(it["ParentBackdropItemId"]), "Backdrop", it["ParentBackdropImageTags"][0], 640)
        elif it.get("ParentThumbItemId") and it.get("ParentThumbImageTag"):
            still = _img(str(it["ParentThumbItemId"]), "Thumb", it["ParentThumbImageTag"], 640)
    overview, score = split_overview(it.get("Overview"))
    anime_flag = _is_anime_item(it, overview_score=score) if is_anime is None else bool(is_anime)
    score = _with_cached_bangumi(it, score, is_anime=anime_flag)
    out = {
        "id": iid, "type": kind, "name": it.get("Name") or "", "year": it.get("ProductionYear"),
        "poster": poster, "still": still,
        # 影院布局（2026-11-16 用户选的 B）：焦点停在哪张卡上，背景就换成它的剧照、左边换成它的 Logo 和简介
        "backdrop": _backdrop(it), "logo": _logo(it), "overview": overview[:280], "score": cinema_imdb.library_score(it, score),
        "imdb_id": (it.get("ProviderIds") or {}).get("Imdb"),
        "douban": cinema_ratings.read((it.get("ProviderIds") or {}).get("Imdb") or "", stale=True).get("douban"),
        "is_anime": anime_flag,
        "genres": (it.get("Genres") or [])[:3], "rating": it.get("CommunityRating"),
        "progress": progress(it.get("UserData"), it.get("RunTimeTicks")),
    }
    if orig := str(it.get("OriginalTitle") or "").strip():
        out["original"] = orig
    if kind == "Episode":
        out |= {"series": it.get("SeriesName") or "", "series_id": it.get("SeriesId"),
                "season": it.get("ParentIndexNumber"), "episode": it.get("IndexNumber")}
    if kind == "Series":
        out["unplayed"] = (it.get("UserData") or {}).get("UnplayedItemCount")
    return out


def episode_row(
    it: dict[str, Any],
    *,
    series_imdb_id: str | None = None,
    buzz_map: dict[int, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    src = pick_source(it)
    c = compat(src)
    row = card(it, wide=True) | {
        "overview": split_overview(it.get("Overview"))[0][:400],
        "runtime": round(int(it.get("RunTimeTicks") or 0) / TICKS) or None,
        "playable": c["ok"], "why": c["why"],
    }
    ep_imdb = (it.get("ProviderIds") or {}).get("Imdb")
    ep_rating = cinema_imdb.lookup_episode(
        series_imdb_id,
        it.get("ParentIndexNumber"),
        it.get("IndexNumber"),
        ep_imdb_id=ep_imdb,
    )
    if ep_rating:
        row["ep_rating"] = ep_rating
    elif buzz_map and isinstance(it.get("IndexNumber"), int) and it["IndexNumber"] in buzz_map:
        row["ep_buzz"] = buzz_map[it["IndexNumber"]]
    return row


def item_label(it: dict[str, Any]) -> str:
    if it.get("Type") == "Episode":
        s, e = it.get("ParentIndexNumber"), it.get("IndexNumber")
        num = f"S{s:02d}E{e:02d}" if isinstance(s, int) and isinstance(e, int) else ""
        return " ".join(x for x in (it.get("SeriesName") or "", num, it.get("Name") or "") if x)
    return str(it.get("Name") or "")


def compact_item(it: dict[str, Any]) -> dict[str, Any]:
    """轻量片库条目（给虹夏浏览完整片库与追番比对，去掉海报地址与长简介以节省上下文）。"""
    iid = str(it.get("Id") or "")
    kind = str(it.get("Type") or "")
    name = str(it.get("Name") or "")
    orig = str(it.get("OriginalTitle") or "").strip()
    ud = it.get("UserData") or {}
    _, score = split_overview(it.get("Overview"))
    out: dict[str, Any] = {"id": iid, "type": kind, "name": name, "played": bool(ud.get("Played"))}
    if orig and orig != name:
        out["original"] = orig
    if it.get("ProductionYear"):
        out["year"] = it["ProductionYear"]
    if ud.get("IsFavorite"):
        out["favorite"] = True
    if kind == "Series" and ud.get("UnplayedItemCount") is not None:
        out["unplayed"] = int(ud["UnplayedItemCount"])
    if it.get("CommunityRating") is not None:
        try:
            out["rating"] = round(float(it["CommunityRating"]), 1)
        except (TypeError, ValueError):
            pass
    score = cinema_imdb.library_score(it, score)
    if imdb_id := (it.get("ProviderIds") or {}).get("Imdb"):
        out["imdb_id"] = imdb_id
        out["douban"] = cinema_ratings.read(imdb_id, stale=True).get("douban")
    if score:
        out["score"] = score
    genres = [str(g) for g in (it.get("Genres") or []) if g][:4]
    if genres:
        out["genres"] = genres
    if kind == "Episode":
        out["series"] = str(it.get("SeriesName") or "")
        if it.get("SeriesId"):
            out["series_id"] = str(it["SeriesId"])
        if it.get("ParentIndexNumber") is not None:
            out["season"] = it["ParentIndexNumber"]
        if it.get("IndexNumber") is not None:
            out["episode"] = it["IndexNumber"]
        prog = progress(ud, it.get("RunTimeTicks"))
        if prog["position"]:
            out["position"] = prog["position"]
            out["percent"] = prog["percent"]
        if prog["duration"]:
            out["duration"] = prog["duration"]
    return out


CATALOG_FIELDS = "ProviderIds,ProductionYear,PremiereDate,OriginalTitle,Genres,CommunityRating,UserData,Overview,RunTimeTicks"
CATALOG_TYPES = {
    "movie": "Movie", "movies": "Movie", "film": "Movie", "电影": "Movie",
    "series": "Series", "tv": "Series", "tvshows": "Series", "anime": "Series", "剧集": "Series", "动画": "Series", "番剧": "Series",
    "episode": "Episode", "episodes": "Episode", "单集": "Episode",
}


def _normalize_years(raw: str) -> str:
    years = [y.strip() for y in re.split(r"[,，\s]+", str(raw or "").strip()) if y.strip().isdigit() and len(y.strip()) == 4]
    return ",".join(dict.fromkeys(years[:20]))


# ---------- 客户端 ----------

_USER: dict[str, Any] = {"key": "", "at": 0.0, "id": "", "name": ""}
_VIEW_VISIBILITY_TTL = 30.0
_VIEW_VISIBILITY_MAX = 32
_VIEW_VISIBILITY: OrderedDict[tuple[str, str], tuple[float, frozenset[str]]] = OrderedDict()
_VIEW_NAMES: dict[tuple[str, str], dict[str, str]] = {}
_IMAGE_VISIBILITY_TTL = 60.0
_IMAGE_VISIBILITY_MAX = 2048
_IMAGE_VISIBILITY: OrderedDict[tuple[str, str, str], float] = OrderedDict()

FIELDS_LIST = ("ProviderIds,ProductionYear,PremiereDate,OriginalTitle,ImageTags,BackdropImageTags,UserData,RunTimeTicks,ParentBackdropImageTags,SeriesPrimaryImageTag,"
               "Overview,Genres,CommunityRating,ParentLogoItemId,ParentLogoImageTag,ParentThumbItemId,ParentThumbImageTag")


_SHARED_EMBY_CLIENTS: dict[tuple[int, str, str, float], httpx.AsyncClient] = {}
_IMG_CACHE_ROOT = cinema_imdb.INDEX.parent / "img-v1"
_IMG_CACHE_MAX_FILES = 2400


def _shared_emby_client(base_url: str, key: str, timeout: float) -> httpx.AsyncClient:
    try:
        loop_id = id(asyncio.get_running_loop())
    except RuntimeError:
        loop_id = 0
    cache_key = (loop_id, base_url, key, timeout)
    existing = _SHARED_EMBY_CLIENTS.get(cache_key)
    if existing is not None and not existing.is_closed:
        return existing
    if len(_SHARED_EMBY_CLIENTS) > 8:
        _SHARED_EMBY_CLIENTS.clear()
    client = httpx.AsyncClient(
        base_url=base_url,
        timeout=timeout,
        headers={"X-Emby-Token": key},
        limits=httpx.Limits(max_connections=40, max_keepalive_connections=20, keepalive_expiry=60.0),
    )
    _SHARED_EMBY_CLIENTS[cache_key] = client
    return client


def _img_cache_path(url: str, iid: str, kind: str, width: int, tag: str) -> Path:
    digest = hashlib.sha256(f"{url}|{iid}|{kind}|{width}|{tag}".encode()).hexdigest()
    return _IMG_CACHE_ROOT / digest[:2] / digest


def _read_img_cache(path: Path) -> tuple[bytes, str] | None:
    try:
        raw = path.read_bytes()
        sep = raw.find(b"\n")
        if sep <= 0 or sep > 80:
            return None
        ctype = raw[:sep].decode("ascii")
        if not ctype.startswith("image/"):
            return None
        return raw[sep + 1:], ctype
    except (OSError, UnicodeDecodeError):
        return None


def _write_img_cache(path: Path, data: bytes, ctype: str) -> None:
    if not data or len(data) > 6 * 1024 * 1024 or not ctype.startswith("image/"):
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            f.write(ctype.encode("ascii") + b"\n" + data)
            tmp = f.name
        os.replace(tmp, path)
    except OSError:
        pass


class Client:
    def __init__(self, conf: Conf, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 20.0):
        if not conf.ready:
            raise CinemaOff("还没接上影视库")
        self.conf = conf
        self.transport = transport
        base_url = conf.url + "/emby"
        if transport is None:
            self._owns_http = False
            self.http = _shared_emby_client(base_url, conf.key, timeout)
        else:
            self._owns_http = True
            self.http = httpx.AsyncClient(base_url=base_url, transport=transport, timeout=timeout,
                                          headers={"X-Emby-Token": conf.key})

    async def __aenter__(self) -> "Client":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if self._owns_http:
            await self.http.aclose()

    async def _req(self, method: str, path: str, *, params: dict[str, Any] | None = None, json: Any = None) -> httpx.Response:
        try:
            r = await self.http.request(method, path, params={k: v for k, v in (params or {}).items() if v is not None}, json=json)
        except httpx.HTTPError as exc:
            raise CinemaError(f"影视库连不上：{type(exc).__name__}") from exc
        if r.status_code in (401, 403):
            raise CinemaError("影视库不认箱庭的 key 了（Emby 里应用名 hakoniwa 的那把）")
        if r.status_code == 404:
            raise CinemaError("影视库里没有这一项")
        if r.status_code >= 400:
            raise CinemaError(f"影视库出错（HTTP {r.status_code}）")
        return r

    async def get(self, path: str, **params: Any) -> Any:
        r = await self._req("GET", path, params=params)
        try:
            return r.json()
        except ValueError as exc:
            raise CinemaError("影视库返回了看不懂的内容") from exc

    async def user_id(self) -> str:
        """片库可见性和进度共用的用户：配了名字就用它，没配就用最近活跃的那个。缓存 10 分钟。"""
        now = time.monotonic()
        cache_key = f"{self.conf.url}|{self.conf.user}"
        if _USER["key"] == cache_key and _USER["id"] and now - _USER["at"] < 600:
            return _USER["id"]
        users = await self.get("/Users")
        if not users:
            raise CinemaError("影视库里没有用户")
        if self.conf.user:
            pick = next((u for u in users if u.get("Name") == self.conf.user), None)
            if not pick:
                raise CinemaError(f"影视库里没有用户 {self.conf.user}")
        else:
            pick = max(users, key=lambda u: str(u.get("LastActivityDate") or ""))
        _USER.update(key=cache_key, at=now, id=str(pick["Id"]), name=str(pick.get("Name") or ""))
        return _USER["id"]

    async def visible_item(self, uid: str, item_id: str, *, fields: str = "") -> dict[str, Any]:
        """条目必须出现在用户列表中，且归属于用户可见的媒体库。"""
        iid = check_id(item_id)
        r = await self.get(f"/Users/{uid}/Items", Ids=iid, Recursive="true", Limit=1, Fields=fields or None)
        matched = next((x for x in (r.get("Items") or []) if str(x.get("Id") or "") == iid), None)
        if matched is None:
            raise CinemaError("影视库里没有这一项")
        ancestors = await self.get(f"/Items/{iid}/Ancestors", UserId=uid)
        allowed = await self._visible_view_ids(uid)
        if not isinstance(ancestors, list) or not any(str(a.get("Id") or "") in allowed for a in ancestors):
            raise CinemaError("影视库里没有这一项")
        return matched

    async def _playback_source(self, uid: str, iid: str, sid: str, *, fields: str = "MediaSources") -> tuple[dict[str, Any], dict[str, Any] | None]:
        await self.visible_item(uid, iid)
        # Emby 的列表只返回主版本，条目详情才包含合并的备用版本。
        item = await self.get(f"/Users/{uid}/Items/{iid}", Fields=fields)
        source = pick_source(item, sid)
        if sid and str((source or {}).get("Id") or "") != sid:
            raise CinemaError("影视库里没有这一项")
        source_item = str((source or {}).get("ItemId") or iid)
        if source_item != iid:
            await self.visible_item(uid, source_item)
        return item, source

    async def views(self, uid: str) -> list[dict[str, Any]]:
        items = (await self.get(f"/Users/{uid}/Views")).get("Items") or []
        return [{"id": str(v["Id"]), "name": v.get("Name") or "", "kind": v.get("CollectionType") or ""}
                for v in items if (v.get("CollectionType") or "") not in HIDDEN_VIEWS]

    async def _visible_view_ids(self, uid: str) -> frozenset[str]:
        key = (self.conf.url, uid)
        now = time.monotonic()
        cached = _VIEW_VISIBILITY.get(key)
        if cached and now < cached[0]:
            _VIEW_VISIBILITY.move_to_end(key)
            return cached[1]
        _VIEW_VISIBILITY.pop(key, None)
        views = await self.views(uid)
        ids = frozenset(v["id"] for v in views)
        if ids:
            _VIEW_VISIBILITY[key] = (now + _VIEW_VISIBILITY_TTL, ids)
            _VIEW_NAMES[key] = {v["id"]: str(v.get("name") or "") for v in views}
            _VIEW_VISIBILITY.move_to_end(key)
            if len(_VIEW_VISIBILITY) > _VIEW_VISIBILITY_MAX:
                old_key, _ = _VIEW_VISIBILITY.popitem(last=False)
                _VIEW_NAMES.pop(old_key, None)
        return ids

    async def _assert_visible_view(self, uid: str, view_id: str) -> str:
        vid = check_id(view_id)
        if vid not in await self._visible_view_ids(uid):
            raise CinemaError("影视库里没有这一项")
        return vid

    async def home(self, *, wall: bool = False) -> dict[str, Any]:
        _RELEASES.warm(self.conf)
        uid = await self.user_id()
        views, resume, nextup = await asyncio.gather(
            self.views(uid),
            self.get(f"/Users/{uid}/Items/Resume", MediaTypes="Video", Limit=16, Fields=FIELDS_LIST,
                     EnableImageTypes="Primary,Backdrop,Thumb,Logo"),
            self.get("/Shows/NextUp", UserId=uid, Limit=16, Fields=FIELDS_LIST, EnableImageTypes="Primary,Backdrop,Thumb,Logo"))
        # The wall loads the chosen library itself. Legacy clients still consume the latest rows.
        shelves = list(views) if wall else []
        for v in ([] if wall else views):
            latest = await self.get(f"/Users/{uid}/Items/Latest", ParentId=v["id"], Limit=18, Fields=FIELDS_LIST, GroupItems="true")
            if latest:
                v_anime = _is_anime_view(v.get("name"))
                shelves.append(v | {"items": [card(x, is_anime=True if v_anime else None) for x in latest]})
        seen = {x["Id"] for x in resume.get("Items") or []}
        nxt = [card(x, wide=True) for x in nextup.get("Items") or [] if x.get("Id") not in seen]
        return {"user": _USER["name"], "views": views,
                "continue": [card(x, wide=True) for x in resume.get("Items") or []] + nxt[:8],
                "shelves": shelves}

    async def library(self, view_id: str, sort: str, offset: int, size: int, *,
                      watched: str = "", genre: str = "", year: str = "") -> dict[str, Any]:
        uid = await self.user_id()
        vid = await self._assert_visible_view(uid, view_id)
        view_name = (_VIEW_NAMES.get((self.conf.url, uid)) or {}).get(vid, "")
        v_anime = _is_anime_view(view_name)
        by, order = SORTS.get(sort, SORTS["added"])
        if sort in ("rating", "rating_asc", "year", "year_asc"):
            cache_key = (self.conf.url, uid, vid, watched, genre[:40], year if (year and year.isdigit() and len(year) == 4) else "")
            now = time.monotonic()
            cached_rows = None
            if self.transport is None:
                hit = _LIBRARY_SORT_CACHE.get(cache_key)
                if hit and now < hit[0]:
                    _LIBRARY_SORT_CACHE.move_to_end(cache_key)
                    cached_rows = hit[1]
            if cached_rows is None:
                params: dict[str, Any] = {
                    "ParentId": vid, "Recursive": "true", "IncludeItemTypes": "Movie,Series,Video",
                    "SortBy": by, "SortOrder": order, "StartIndex": 0, "Limit": 2000,
                    "Fields": FIELDS_LIST + ",PremiereDate,SortName", "EnableImageTypes": "Primary,Backdrop,Logo",
                }
                if watched == "unplayed":
                    params["Filters"] = "IsUnplayed"
                elif watched == "played":
                    params["Filters"] = "IsPlayed"
                if genre:
                    params["Genres"] = genre[:40]
                if year and year.isdigit() and len(year) == 4:
                    params["Years"] = year
                r = await self.get(f"/Users/{uid}/Items", **params)
                raw_items = r.get("Items") or []
                cached_rows = [
                    (
                        card(x, is_anime=True if v_anime else None),
                        _item_sort_date(x),
                        str(x.get("SortName") or x.get("Name") or "").casefold(),
                    )
                    for x in raw_items
                ]
                if self.transport is None and cached_rows:
                    _LIBRARY_SORT_CACHE[cache_key] = (now + _LIBRARY_SORT_TTL, cached_rows)
                    _LIBRARY_SORT_CACHE.move_to_end(cache_key)
                    while len(_LIBRARY_SORT_CACHE) > _LIBRARY_SORT_MAX:
                        _LIBRARY_SORT_CACHE.popitem(last=False)
            if sort == "rating":
                ordered = sorted(
                    cached_rows,
                    key=lambda row: (
                        _card_sort_score(row[0]) is None,
                        -(_card_sort_score(row[0]) or 0.0),
                        row[2],
                    ),
                )
            elif sort == "rating_asc":
                ordered = sorted(
                    cached_rows,
                    key=lambda row: (
                        _card_sort_score(row[0]) is None,
                        (_card_sort_score(row[0]) or 0.0),
                        row[2],
                    ),
                )
            elif sort == "year":
                ordered = sorted(
                    cached_rows,
                    key=lambda row: (
                        not row[1],
                        -int(row[1].replace("-", "")) if row[1] else 0,
                        row[2],
                    ),
                )
            else:  # year_asc
                ordered = sorted(
                    cached_rows,
                    key=lambda row: (
                        not row[1],
                        row[1] or "9999-99-99",
                        row[2],
                    ),
                )
            page_cards = [row[0] for row in ordered[offset : offset + size]]
            return {"items": page_cards, "total": len(ordered), "offset": offset}
        params = {
            "ParentId": vid, "Recursive": "true", "IncludeItemTypes": "Movie,Series,Video",
            "SortBy": by, "SortOrder": order, "StartIndex": offset, "Limit": size,
            "Fields": FIELDS_LIST, "EnableImageTypes": "Primary,Backdrop,Logo",
        }
        if watched == "unplayed":
            params["Filters"] = "IsUnplayed"
        elif watched == "played":
            params["Filters"] = "IsPlayed"
        if genre:
            params["Genres"] = genre[:40]
        if year and year.isdigit() and len(year) == 4:
            params["Years"] = year
        r = await self.get(f"/Users/{uid}/Items", **params)
        return {"items": [card(x, is_anime=True if v_anime else None) for x in r.get("Items") or []], "total": r.get("TotalRecordCount") or 0, "offset": offset}

    async def genres(self, view_id: str) -> list[str]:
        uid = await self.user_id()
        vid = await self._assert_visible_view(uid, view_id)
        r = await self.get("/Genres", UserId=uid, ParentId=vid, Recursive="true", Limit=40)
        return [str(g.get("Name") or "") for g in (r.get("Items") or []) if g.get("Name")]

    async def search(self, q: str) -> dict[str, Any]:
        uid = await self.user_id()
        async def find(term: str, year: str = "") -> list[dict[str, Any]]:
            extra = {"Years": year} if year else {}
            r = await self.get(f"/Users/{uid}/Items", SearchTerm=term[:80], Recursive="true",
                               IncludeItemTypes="Movie,Series,Episode", Limit=40, Fields=FIELDS_LIST + ",Path",
                               EnableImageTypes="Primary,Backdrop,Thumb,Logo", **extra)
            alias = _movie_alias(term) if not r.get("Items") else ""
            if alias:
                r = await self.get(f"/Users/{uid}/Items", Recursive="true", IncludeItemTypes="Movie",
                                   AnyProviderIdEquals=f"tmdb.{alias}", Fields=FIELDS_LIST + ",Path", **extra)
            results = []
            for row in r.get("Items") or []:
                if alias and (row.get("Type") != "Movie" or str((row.get("ProviderIds") or {}).get("Tmdb")) != alias):
                    continue
                if year and str(row.get("ProductionYear")) != year:
                    continue
                result = card(row, wide=row.get("Type") == "Episode")
                # Only expose a known library label. Never return the file path.
                kind = _library_label(row)
                if kind:
                    result["kind_label"] = kind
                results.append(result)
            return results

        # Full titles (including numeric ones) have priority over interpreting a trailing year.
        term = q.strip()
        rows = await find(term)
        if rows:
            return {"items": rows}
        match = re.fullmatch(r"(.+?)(?:\s+|\s*[(（])((?:19|20)\d{2})[)）]?", term)
        if match:
            title, year = match.groups()
            rows = await find(title.strip(), year)
            if not rows:
                return {"items": await find(title.strip()), "related": True}
        return {"items": rows}

    async def link_jobs(self, jobs: list[dict[str, Any]]) -> None:
        """Resolve verified jobs by provider ID. Ambiguous remakes and episode labels cannot pick a first hit."""
        targets = [j for j in jobs if j.get("status") == "in_library" and j.get("tmdb_id")]
        if not targets:
            return
        uid = await self.user_id()
        ids = sorted({str(j["tmdb_id"]) for j in targets if str(j["tmdb_id"]).isdigit()})
        if not ids:
            return
        matches = await self.get(f"/Users/{uid}/Items", Recursive="true", IncludeItemTypes="Movie,Series",
                                 AnyProviderIdEquals=",".join(f"tmdb.{tid}" for tid in ids), Fields="ProviderIds")
        for job in targets:
            hits = [row for row in matches.get("Items") or []
                    if str((row.get("ProviderIds") or {}).get("Tmdb")) == str(job["tmdb_id"])
                    and row.get("Id") and row.get("Type") in ("Movie", "Series")]
            target = cinema_media.episode_job_target(str(job.get("title") or ""))
            if len(hits) != 1 or (target and hits[0]["Type"] != "Series"):
                continue
            hit = hits[0]
            if target:
                _, season, episode = target
                rows = await self.get(f"/Shows/{check_id(str(hit['Id']))}/Episodes", UserId=uid,
                                      Season=season, Fields="ParentIndexNumber,IndexNumber")
                exact = [ep for ep in rows.get("Items") or [] if ep.get("Id")
                         and ep.get("Type") == "Episode" and str(ep.get("SeriesId")) == str(hit["Id"])
                         and ep.get("ParentIndexNumber") == season and ep.get("IndexNumber") == episode]
                if len(exact) == 1:
                    hit = exact[0]
                    job["episode"] = episode
            job.update(emby_id=str(hit["Id"]), emby_type=hit["Type"])

    async def resolve_view(self, uid: str, view: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """按 Emby 媒体库 ID 或名字解析对应库；空字符串返回全部可见库。"""
        all_views = await self.views(uid)
        key = str(view or "").strip()
        if not key:
            return None, all_views
        for v in all_views:
            if v["id"] == key:
                return v, all_views
        low = key.lower()
        for v in all_views:
            if str(v.get("name") or "").strip().lower() == low:
                return v, all_views
        for v in all_views:
            if low in str(v.get("name") or "").lower() or low == str(v.get("kind") or "").lower():
                return v, all_views
        names = "、".join(f"{v['name']}({v['id']})" for v in all_views) or "无"
        raise CinemaError(f"找不到媒体库「{key}」，当前可选：{names}")

    async def catalog(
        self,
        *,
        view: str = "",
        sort: str = "added",
        offset: int = 0,
        size: int = 200,
        watched: str = "",
        genre: str = "",
        year: str = "",
        kind: str = "",
        favorite: bool = False,
        q: str = "",
    ) -> dict[str, Any]:
        """面向虹夏的紧凑完整片库浏览/筛选：支持跨库或指定库、已看/未看/收藏、年份（可多选）、类型、排序与大页翻页。"""
        uid = await self.user_id()
        matched_view, all_views = await self.resolve_view(uid, view)
        by, order = SORTS.get((sort or "added").strip().lower(), SORTS["added"])
        lim = max(1, min(int(size or 200), 500))
        off = max(0, int(offset or 0))
        inc_types = CATALOG_TYPES.get((kind or "").strip().lower(), "Movie,Series")
        params: dict[str, Any] = {
            "Recursive": "true",
            "IncludeItemTypes": inc_types,
            "SortBy": by,
            "SortOrder": order,
            "StartIndex": off,
            "Limit": lim,
            "Fields": CATALOG_FIELDS,
        }
        if matched_view:
            params["ParentId"] = check_id(matched_view["id"])
        w = (watched or "").strip().lower()
        filters: list[str] = []
        if w in ("unplayed", "unwatched", "未看"):
            filters.append("IsUnplayed")
        elif w in ("played", "watched", "已看"):
            filters.append("IsPlayed")
        if favorite or w in ("favorite", "fav", "收藏"):
            filters.append("IsFavorite")
        if filters:
            params["Filters"] = ",".join(filters)
        if genre:
            params["Genres"] = str(genre).strip()[:40]
        yrs = _normalize_years(year)
        if yrs:
            params["Years"] = yrs
        if q:
            params["SearchTerm"] = str(q).strip()[:80]
        r = await self.get(f"/Users/{uid}/Items", **params)
        raw_items = r.get("Items") or []
        total = int(r.get("TotalRecordCount") or len(raw_items))
        items = [compact_item(x) for x in raw_items]
        return {
            "user": _USER["name"],
            "view": matched_view,
            "views": all_views,
            "total": total,
            "offset": off,
            "returned": len(items),
            "has_more": off + len(items) < total,
            "items": items,
        }

    async def library_overview(self, *, hidden_ids: set[str] | None = None, latest_per_view: int = 8) -> dict[str, Any]:
        """片库全景总览：每个媒体库的数量/未看数、继续观看/下一集、各库最近入库（紧凑格式）。"""
        uid = await self.user_id()
        all_views = await self.views(uid)

        async def _view_stats(v: dict[str, Any]) -> dict[str, Any]:
            vid = check_id(v["id"])
            tot_r, unp_r, lat_r = await asyncio.gather(
                self.get(f"/Users/{uid}/Items", ParentId=vid, Recursive="true", IncludeItemTypes="Movie,Series,Video", Limit=0),
                self.get(f"/Users/{uid}/Items", ParentId=vid, Recursive="true", IncludeItemTypes="Movie,Series,Video", Filters="IsUnplayed", Limit=0),
                self.get(f"/Users/{uid}/Items/Latest", ParentId=vid, Limit=max(1, min(latest_per_view, 20)), Fields=CATALOG_FIELDS, GroupItems="true"),
            )
            return {
                **v,
                "count": int((tot_r or {}).get("TotalRecordCount") or 0),
                "unplayed": int((unp_r or {}).get("TotalRecordCount") or 0),
                "latest": [compact_item(x) for x in (lat_r if isinstance(lat_r, list) else [])],
            }

        resume_t = self.get(f"/Users/{uid}/Items/Resume", MediaTypes="Video", Limit=12, Fields=CATALOG_FIELDS)
        nextup_t = self.get("/Shows/NextUp", UserId=uid, Limit=12, Fields=CATALOG_FIELDS)
        results = await asyncio.gather(resume_t, nextup_t, *(_view_stats(v) for v in all_views))
        resume_r, nextup_r = results[0], results[1]
        view_stats = list(results[2:])
        seen = {str(x.get("Id") or "") for x in (resume_r.get("Items") or [])}
        cont_raw = list(resume_r.get("Items") or []) + [x for x in (nextup_r.get("Items") or []) if str(x.get("Id") or "") not in seen][:8]
        hidden = hidden_ids or set()
        cont = [compact_item(x) for x in cont_raw if str(x.get("Id") or "") not in hidden]
        return {
            "user": _USER["name"],
            "total_items": sum(v["count"] for v in view_stats),
            "views": [{k: v[k] for k in ("id", "name", "kind", "count", "unplayed")} for v in view_stats],
            "continue": cont,
            "latest": [{"view_id": v["id"], "view": v["name"], "items": v["latest"]} for v in view_stats if v["latest"]],
        }

    async def emby_series_index(self, *, limit: int = 600) -> list[dict[str, Any]]:
        """列出 Emby 中全部剧集（供追番放送表与片库比对复用）。"""
        uid = await self.user_id()
        r = await self.get(
            f"/Users/{uid}/Items", Recursive="true", IncludeItemTypes="Series",
            Fields="OriginalTitle,UserData", Limit=max(1, min(int(limit or 600), 2000)),
        )
        return [
            {
                "id": str(x.get("Id") or ""),
                "name": str(x.get("Name") or ""),
                "original": str(x.get("OriginalTitle") or ""),
                "unplayed": (x.get("UserData") or {}).get("UnplayedItemCount"),
            }
            for x in (r.get("Items") or [])
        ]

    async def item(self, item_id: str) -> dict[str, Any]:
        _RELEASES.warm(self.conf)
        uid = await self.user_id()
        iid = check_id(item_id)
        await self.visible_item(uid, iid)
        it = await self.get(f"/Users/{uid}/Items/{iid}", Fields="MediaSources,Overview,Genres,People,Studios,Taglines,Path,ChildCount,Chapters,ProviderIds,OriginalTitle")
        kind = it.get("Type")
        overview, score = split_overview(it.get("Overview"))
        anime_flag = _is_anime_item(it, overview_score=score)
        score = _with_cached_bangumi(it, score, is_anime=anime_flag)
        out = card(it, is_anime=anime_flag) | {
            "kind_label": _library_label(it), "tmdb_id": (it.get("ProviderIds") or {}).get("Tmdb"),
            "overview": overview, "score": cinema_imdb.library_score(it, score), "original": it.get("OriginalTitle") or "",
            "genres": (it.get("Genres") or [])[:4], "rating": it.get("CommunityRating"),
            "official": it.get("OfficialRating"), "tagline": (it.get("Taglines") or [None])[0],
            "child_count": it.get("ChildCount"),
            "runtime": round(int(it.get("RunTimeTicks") or 0) / TICKS) or None,
            "people": [p.get("Name") for p in (it.get("People") or []) if p.get("Type") in ("Actor", "Director")][:8],
        }
        if kind == "Series":
            season_data, next_data = await asyncio.gather(
                self.get(f"/Shows/{iid}/Seasons", UserId=uid, Fields="UserData"),
                self.get("/Shows/NextUp", UserId=uid, SeriesId=iid, Limit=1, Fields=FIELDS_LIST))
            seasons = season_data.get("Items") or []
            out["seasons"] = [{"id": str(s["Id"]), "name": s.get("Name") or "", "index": s.get("IndexNumber"),
                               "unplayed": (s.get("UserData") or {}).get("UnplayedItemCount")} for s in seasons]
            nxt = next_data.get("Items") or []
            out["next"] = card(nxt[0], wide=True) | {"label": item_label(nxt[0])} if nxt else None
            want = (nxt[0].get("SeasonId") if nxt else None) or (out["seasons"][0]["id"] if out["seasons"] else None)
            out["season_id"] = str(want) if want else None
            out["episodes"] = await self._season_episodes(uid, iid, check_id(str(want)), series_item=it) if want else []
            # 剧集页从第一集或下一集提炼一份参考规格徽标（方便进剧就看到清晰度与字幕）
            ref_ep = out["episodes"][0] if out["episodes"] else None
            if ref_ep and ref_ep.get("specs"):
                out["specs"] = ref_ep["specs"]
        else:
            src = pick_source(it)
            c = compat(src)
            sid = str((src or {}).get("Id") or "")
            out |= {"playable": c["ok"], "why": c["why"], "image_subs_only": image_subs_only(src),
                    "subtitles": subtitles(src), "versions": media_versions(it, sid), "specs": media_specs(src)}
        if anime_flag and "bangumi" not in str(out.get("score") or "").lower() and self.transport is None:
            try:
                bgm = await asyncio.wait_for(
                    cinema_discovery.bgm_subject_lookup(it.get("Name"), it.get("OriginalTitle"), it.get("ProductionYear")),
                    timeout=2.5,
                )
                val = float(bgm.get("score") or 0)
                if 0 < val <= 10:
                    existing_parts = [s.strip() for s in str(out.get("score") or "").split("·") if s.strip()]
                    out["score"] = " · ".join([f"Bangumi {val:.1f}", *existing_parts])
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                pass
        return out

    async def episodes(self, series_id: str, season_id: str) -> list[dict[str, Any]]:
        uid = await self.user_id()
        iid, sid = check_id(series_id), check_id(season_id)
        series_item = await self.visible_item(uid, iid, fields="ProviderIds,OriginalTitle,ProductionYear,Genres,Path,Overview")
        return await self._season_episodes(uid, iid, sid, series_item=series_item)

    async def _season_episodes(
        self,
        uid: str,
        iid: str,
        sid: str,
        *,
        series_item: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        season = await self.visible_item(uid, sid)
        if str(season.get("SeriesId") or "") != iid:
            raise CinemaError("影视库里没有这一项")
        r = await self.get(f"/Shows/{iid}/Episodes", UserId=uid, SeasonId=sid,
                           Fields="MediaSources,Overview," + FIELDS_LIST)
        raw_eps = r.get("Items") or []
        series_imdb_id = ((series_item or {}).get("ProviderIds") or {}).get("Imdb")
        rows = [episode_row(x, series_imdb_id=series_imdb_id) | {"specs": media_specs(pick_source(x))} for x in raw_eps]
        season_num = season.get("IndexNumber")
        if (
            series_item is not None
            and self.transport is None
            and _is_anime_item(series_item)
            and any("ep_rating" not in row for row in rows)
            and season_num in (None, 1)
        ):
            try:
                bgm = await asyncio.wait_for(
                    cinema_discovery.bgm_subject_lookup(
                        series_item.get("Name"),
                        series_item.get("OriginalTitle"),
                        series_item.get("ProductionYear"),
                    ),
                    timeout=3.5,
                )
                bgm_sid = int(bgm.get("id") or 0)
                if bgm_sid > 0:
                    buzz_map = await asyncio.wait_for(cinema_discovery.bgm_episode_buzz(bgm_sid), timeout=3.5)
                    if buzz_map:
                        for row in rows:
                            ep_num = row.get("episode")
                            if "ep_rating" not in row and isinstance(ep_num, int) and ep_num in buzz_map:
                                row["ep_buzz"] = buzz_map[ep_num]
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                pass
        return rows

    async def play_info(self, item_id: str, *, source_id: str = "") -> dict[str, Any]:
        """开播要的：用哪个版本、浏览器能不能放、从哪接着看、有哪些字幕/章节/版本、外部播放器地址、上下集与本季选集。"""
        uid = await self.user_id()
        iid = check_id(item_id)
        pref_sid = check_id(source_id) if source_id else ""
        it, src = await self._playback_source(uid, iid, pref_sid, fields="MediaSources,Path,Chapters,OriginalTitle,ProductionLocations,Genres,ProviderIds")
        if it.get("Type") not in ("Movie", "Episode", "Video", "MusicVideo"):
            raise CinemaError("这一项不是能放的片子")
        if not src:
            raise CinemaError("这一项没有可放的文件")
        c = compat(src)
        prog = progress(it.get("UserData"), it.get("RunTimeTicks"))
        start = prog["position"] if not prog["played"] and prog["position"] > 0 else 0
        sid = str(src.get("Id") or "")
        series_item: dict[str, Any] | None = None
        out = {
            "id": iid, "label": item_label(it), "name": it.get("Name") or "", "type": it.get("Type"),
            "series_id": str(it.get("SeriesId") or ""), "series_name": str(it.get("SeriesName") or ""),
            "season": it.get("ParentIndexNumber"), "episode": it.get("IndexNumber"),
            "season_id": str(it.get("SeasonId") or ""),
            "source": sid, "container": str(src.get("Container") or "mkv").lower(),
            "playable": c["ok"], "why": c["why"], "audio": c["audio"],
            "original_language": "",
            "image_subs_only": image_subs_only(src), "dv_profile": dv_profile(src),
            "subtitles": subtitles(src), "chapters": chapters(it),
            "specs": media_specs(src), "versions": media_versions(it, sid),
            "start": start, "duration": prog["duration"], "external": external_url(src),
            "backdrop": _img(str(it.get("ParentBackdropItemId") or iid), "Backdrop",
                             (it.get("BackdropImageTags") or it.get("ParentBackdropImageTags") or [None])[0], 1600),
            "prev": None, "next": None, "episodes": [],
        }
        if it.get("Type") == "Episode" and it.get("SeriesId"):
            series_id = check_id(it["SeriesId"])
            series_item = await self.visible_item(uid, series_id, fields="ProviderIds,OriginalTitle,ProductionLocations,Genres,Path")
            series_imdb_id = (series_item.get("ProviderIds") or {}).get("Imdb")
            eps = (await self.get(f"/Shows/{series_id}/Episodes", UserId=uid, Fields="UserData,RunTimeTicks,ImageTags,ProviderIds")).get("Items") or []
            ids = [str(e.get("Id")) for e in eps]
            if iid in ids:
                idx = ids.index(iid)
                if idx > 0:
                    p = eps[idx - 1]
                    out["prev"] = {"id": str(p["Id"]), "label": item_label(p)}
                if idx + 1 < len(ids):
                    n = eps[idx + 1]
                    out["next"] = {"id": str(n["Id"]), "label": item_label(n)}
            # 本季选集（没 SeasonId 时给整剧，上限 200 集）
            cur_season = it.get("SeasonId")
            season_eps = [e for e in eps if not cur_season or e.get("SeasonId") == cur_season][:200]
            play_eps = []
            for e in season_eps:
                ep_row: dict[str, Any] = {
                    "id": str(e.get("Id") or ""),
                    "season": e.get("ParentIndexNumber"),
                    "episode": e.get("IndexNumber"),
                    "name": str(e.get("Name") or ""),
                    "label": item_label(e),
                    "still": _img(str(e.get("Id") or ""), "Primary", (e.get("ImageTags") or {}).get("Primary"), 360),
                    "runtime": round(int(e.get("RunTimeTicks") or 0) / TICKS) or None,
                    "progress": progress(e.get("UserData"), e.get("RunTimeTicks")),
                }
                ep_r = cinema_imdb.lookup_episode(
                    series_imdb_id,
                    e.get("ParentIndexNumber"),
                    e.get("IndexNumber"),
                    ep_imdb_id=(e.get("ProviderIds") or {}).get("Imdb"),
                )
                if ep_r:
                    ep_row["ep_rating"] = ep_r
                play_eps.append(ep_row)
            out["episodes"] = play_eps
        out["original_language"] = resolve_original_language(it, series_item=series_item, src=src)
        sib_durs = [float(ep["runtime"]) for ep in out["episodes"] if ep.get("runtime")]
        stg_rel = await _RELEASES.lookup(self.conf, src, 0.08)
        v_cut, v_cut_label, gap_sec = detect_timing_cut(stg_rel, out.get("duration"), sib_durs)
        if v_cut:
            out["video_cut"] = v_cut
            out["video_cut_label"] = v_cut_label
        if gap_sec >= 8.0:
            out["cut_gap_sec"] = gap_sec
        return out

    async def search_subtitles_with_context(self, item_id: str, lang: str = "chi") -> dict[str, Any]:
        """在线搜字幕并结合真实片源（季集/OVA/原名/TV或WEB时长制式）剔除错集与标注时间轴差异。"""
        iid = check_id(item_id)
        uid = await self.user_id()
        it = await self.visible_item(uid, iid, fields="OriginalTitle,RunTimeTicks,MediaSources,Path")
        emby_lang = SUB_LANGS.get(str(lang or "chi").strip().lower(), "chi")
        rows = await self.get(f"/Items/{iid}/RemoteSearch/Subtitles/{emby_lang}")
        if not isinstance(rows, list):
            return {"items": [], "lang": lang, "context_hint": "", "video_cut": ""}

        titles: list[str] = []
        sib_durs: list[float] = []
        if it.get("Type") == "Episode":
            if it.get("SeriesName"):
                titles.append(str(it["SeriesName"]))
            if it.get("SeriesId"):
                try:
                    series_id = check_id(it["SeriesId"])
                    ser = await self.visible_item(uid, series_id, fields="OriginalTitle")
                    for cand in (ser.get("Name"), ser.get("OriginalTitle")):
                        if cand and str(cand) not in titles:
                            titles.append(str(cand))
                    eps = (await self.get(f"/Shows/{series_id}/Episodes", UserId=uid, Fields="RunTimeTicks")).get("Items") or []
                    cur_season = it.get("SeasonId")
                    sib_durs = [
                        round(int(e.get("RunTimeTicks") or 0) / TICKS, 1)
                        for e in eps
                        if (not cur_season or e.get("SeasonId") == cur_season) and int(e.get("RunTimeTicks") or 0) > 0
                    ]
                except CinemaError:
                    pass
        else:
            for cand in (it.get("Name"), it.get("OriginalTitle")):
                if cand and str(cand) not in titles:
                    titles.append(str(cand))

        # 若内存已有该番 Bangumi 译名缓存（繁简/原名），直接并入做同番核验，零额外网络等待
        seed = titles[0] if titles else ""
        if seed and seed in cinema_extras._ALIAS_CACHE:  # noqa: SLF001
            for al in cinema_extras._ALIAS_CACHE[seed]:  # noqa: SLF001
                if al and al not in titles:
                    titles.append(al)

        src = pick_source(it)
        stg_rel = await _RELEASES.lookup(self.conf, src, 2.0)
        dur = round(int(it.get("RunTimeTicks") or 0) / TICKS, 1) if int(it.get("RunTimeTicks") or 0) > 0 else None
        v_cut, _, gap_sec = detect_timing_cut(stg_rel, dur, sib_durs)
        items, hint = filter_and_rank_subtitles(
            rows,
            emby_lang=emby_lang,
            item_type=str(it.get("Type") or ""),
            titles=titles,
            ep_name=str(it.get("Name") or ""),
            season=it.get("ParentIndexNumber") if isinstance(it.get("ParentIndexNumber"), int) else None,
            episode=it.get("IndexNumber") if isinstance(it.get("IndexNumber"), int) else None,
            staging_release=stg_rel,
            video_cut=v_cut,
            gap_sec=gap_sec,
        )
        return {"items": items, "lang": lang, "context_hint": hint, "video_cut": v_cut}

    async def search_subtitles(self, item_id: str, lang: str = "chi") -> list[dict[str, Any]]:
        """复用 Emby 已装的字幕插件在线搜字幕（已过滤错集/错番并按片源制式排序）。"""
        res = await self.search_subtitles_with_context(item_id, lang=lang)
        return res["items"]

    async def download_subtitle(self, item_id: str, subtitle_id: str) -> dict[str, Any]:
        """让 Emby 把选中的在线字幕直接下到媒体库，全端共享，并刷新返回最新字幕列表。"""
        iid = check_id(item_id)
        sid = str(subtitle_id or "").strip()
        if not sid or len(sid) > 2048 or any(ch in sid for ch in ("/", "\\", "\r", "\n")) or ".." in sid:
            raise CinemaError("字幕编号不对")
        uid = await self.user_id()
        await self.visible_item(uid, iid)
        before = len((await self.play_info(iid)).get("subtitles") or [])
        enc = urllib.parse.quote(sid, safe="")
        await self._req("POST", f"/Items/{iid}/RemoteSearch/Subtitles/{enc}")
        try:
            await self._req("POST", f"/Items/{iid}/Refresh", params={"Recursive": "false", "MetadataRefreshMode": "Default"})
        except CinemaError:
            pass
        info = await self.play_info(iid)
        # Emby 写入旁挂字幕后偶发延迟半秒才进 MediaStreams：最多轻等两轮
        for _ in range(2):
            if len(info.get("subtitles") or []) > before:
                break
            await asyncio.sleep(0.45)
            info = await self.play_info(iid)
        return {"ok": True, "id": iid, "source": info["source"], "subtitles": info["subtitles"]}

    async def resolve(self, item_id: str, source_id: str, container: str, user_agent: str) -> str:
        """带浏览器的 UA 沿着跳转走（Emby → P115StrmHelper），拿到第一个不是自己家的地址（115 CDN）就停，交给浏览器。"""
        iid = check_id(item_id)
        sid = check_id(source_id)
        uid = await self.user_id()
        await self._playback_source(uid, iid, sid)
        cont = container if container.isalnum() and len(container) <= 8 else "mkv"
        url = f"{self.conf.url}/emby/videos/{iid}/stream.{cont}"
        params: dict[str, Any] | None = {"Static": "true", "MediaSourceId": sid}
        own = {"127.0.0.1", "localhost", *(urllib.parse.urlparse(self.conf.url).hostname or "",), *self.conf.public_hosts}
        headers = {"User-Agent": user_agent or "Mozilla/5.0"}
        async with httpx.AsyncClient(transport=self.transport, timeout=20.0) as raw:
            for _ in range(6):
                host = urllib.parse.urlparse(url).hostname or ""
                hdrs = headers | ({"X-Emby-Token": self.conf.key} if host == urllib.parse.urlparse(self.conf.url).hostname else {})
                try:
                    req = raw.build_request("GET", url, params=params, headers=hdrs)
                    r = await raw.send(req, stream=True, follow_redirects=False)
                    await r.aclose()
                except httpx.HTTPError as exc:
                    raise CinemaError(f"片子的地址要不到：{type(exc).__name__}") from exc
                params = None
                if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                    nxt = urllib.parse.urljoin(str(r.request.url), r.headers["location"])
                    nhost = (urllib.parse.urlparse(nxt).hostname or "").lower()
                    if nhost in own:
                        url = nxt
                        continue
                    if not nxt.startswith("https://"):
                        raise CinemaError("片子跳到了不认识的地址")
                    return nxt
                if r.status_code in (200, 206):
                    raise CinemaError("这个片子不在 115 上，浏览器直连放不了")
                raise CinemaError(f"片子的地址要不到（HTTP {r.status_code}）")
        raise CinemaError("片子的地址跳转太多次")

    async def subtitle(self, item_id: str, source_id: str, index: int, fmt: str = "vtt") -> bytes:
        """vtt 给网页的 <track>；ass / srt 原样给 Mac 应用里的 mpv（保留 ASS 特效）。"""
        if fmt not in SUB_FORMATS:
            raise CinemaError("字幕格式不对")
        iid, sid = check_id(item_id), check_id(source_id)
        uid = await self.user_id()
        await self._playback_source(uid, iid, sid)
        r = await self._req("GET", f"/Videos/{iid}/{sid}/Subtitles/{int(index)}/Stream.{fmt}")
        body = r.content
        if fmt == "vtt" and not body.lstrip().startswith(b"WEBVTT"):
            raise CinemaError("字幕转不成浏览器认得的格式")
        return body

    async def image(self, item_id: str, kind: str, width: int, tag: str) -> tuple[bytes, str]:
        if kind not in IMAGE_KINDS:
            raise CinemaError("图片类型不对")
        iid = check_id(item_id)
        uid = await self.user_id()
        cache_key = (self.conf.url, uid, iid)
        now = time.monotonic()
        if _IMAGE_VISIBILITY.get(cache_key, 0.0) <= now:
            await self.visible_item(uid, iid)
            _IMAGE_VISIBILITY[cache_key] = now + _IMAGE_VISIBILITY_TTL
            _IMAGE_VISIBILITY.move_to_end(cache_key)
            if len(_IMAGE_VISIBILITY) > _IMAGE_VISIBILITY_MAX:
                _IMAGE_VISIBILITY.popitem(last=False)
        w = max(80, min(1920, int(width)))
        disk_path = _img_cache_path(self.conf.url, iid, kind, w, tag) if (tag and self.transport is None) else None
        if disk_path is not None:
            hit = _read_img_cache(disk_path)
            if hit is not None:
                return hit
        r = await self._req("GET", f"/Items/{iid}/Images/{kind}",
                            params={"maxWidth": w, "quality": 88, "tag": tag or None})
        ctype = r.headers.get("content-type", "")
        if not ctype.startswith("image/"):
            raise CinemaError("没有这张图")
        if disk_path is not None:
            _write_img_cache(disk_path, r.content, ctype)
        return r.content, ctype

    async def save_progress(self, item_id: str, seconds: float, *, finished: bool = False) -> dict[str, Any]:
        """把看到哪儿写进 Emby 的用户数据。看完了记成已看、位置清零。"""
        uid = await self.user_id()
        iid = check_id(item_id)
        await self.visible_item(uid, iid)
        if finished:
            await self._req("POST", f"/Users/{uid}/PlayedItems/{iid}")
            body: dict[str, Any] = {"PlaybackPositionTicks": 0}
        else:
            body = {"PlaybackPositionTicks": max(0, int(float(seconds) * TICKS))}
        body["LastPlayedDate"] = time.strftime("%Y-%m-%dT%H:%M:%S.0000000Z", time.gmtime())
        await self._req("POST", f"/Users/{uid}/Items/{iid}/UserData", json=body)
        return {"ok": True, "position": 0 if finished else round(float(seconds), 1), "played": finished}

    async def set_played(self, item_id: str, played: bool) -> dict[str, Any]:
        """标成看过 / 没看过（Emby 的 PlayedItems；整部剧标的话 Emby 会把每一集一起标）。"""
        uid = await self.user_id()
        iid = check_id(item_id)
        await self.visible_item(uid, iid)
        await self._req("POST" if played else "DELETE", f"/Users/{uid}/PlayedItems/{iid}")
        return {"ok": True, "id": iid, "played": bool(played)}

    async def set_favorite(self, item_id: str, favorite: bool) -> dict[str, Any]:
        """收藏 / 取消收藏（Emby 的 FavoriteItems）。"""
        uid = await self.user_id()
        iid = check_id(item_id)
        await self.visible_item(uid, iid)
        await self._req("POST" if favorite else "DELETE", f"/Users/{uid}/FavoriteItems/{iid}")
        return {"ok": True, "id": iid, "favorite": bool(favorite)}

    async def refresh_library(self, item_id: str = "") -> dict[str, Any]:
        """触发 Emby 刷库（空 item_id 扫全库，带 item_id 刷新该条目元数据与分集）。"""
        if str(item_id or "").strip():
            iid = check_id(item_id)
            uid = await self.user_id()
            await self.visible_item(uid, iid)
            await self._req("POST", f"/Items/{iid}/Refresh", params={
                "Recursive": "true", "MetadataRefreshMode": "Default", "ImageRefreshMode": "Default",
            })
            return {"ok": True, "scope": "item", "id": iid}
        await self._req("POST", "/Library/Refresh")
        return {"ok": True, "scope": "library", "id": ""}

    async def brief(self, item_id: str) -> dict[str, Any]:
        """记观看用的片名、集数、片长：从 Emby 取，不信浏览器传的。"""
        uid = await self.user_id()
        iid = check_id(item_id)
        await self.visible_item(uid, iid)
        it = await self.get(f"/Users/{uid}/Items/{iid}")
        ep = ""
        if it.get("Type") == "Episode":
            s, e = it.get("ParentIndexNumber"), it.get("IndexNumber")
            num = f"S{s:02d}E{e:02d}" if isinstance(s, int) and isinstance(e, int) else ""
            ep = " ".join(x for x in (num, str(it.get("Name") or "")) if x)
        return {"kind": str(it.get("Type") or ""),
                "title": str((it.get("SeriesName") if it.get("Type") == "Episode" else it.get("Name")) or "")[:200],
                "episode_label": ep[:200], "series_id": str(it.get("SeriesId") or ""),
                "year": it.get("ProductionYear") if isinstance(it.get("ProductionYear"), int) else None,
                "duration": round(int(it.get("RunTimeTicks") or 0) / TICKS, 1)}


# ---------- 观看记录（2026-11-16 需求：「做吧」——看过的片子记进箱庭，虹夏知道在看什么） ----------
# 只有这里读写 cinema_watches（规范 4：一种数据一个出处）。虹夏的脉搏、「这天」、回忆都调下面这几个函数。

WATCH_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
PLAYERS = {"browser", "iina", "infuse"}
COUNT_AFTER = 60          # 看了不到 1 分钟、又没看完的，不算看过（点开就关、试一下格式）


async def _emit_cinema_watch_row(
    conn: Any,
    row: Any,
    *,
    owner: str,
    sealer: Sealer | None,
    actor: str | None,
) -> None:
    if row is None:
        return
    await media_shadow_events.emit_cinema_watch(
        conn,
        watch_id=str(row["watch_id"]),
        item_id=str(row["item_id"]),
        series_id=str(row["series_id"] or ""),
        kind=str(row["kind"] or ""),
        title=str(row["title"] or ""),
        episode_label=str(row["episode_label"] or ""),
        year=row["year"],
        duration=float(row["duration"] or 0.0),
        watched=float(row["watched"] or 0.0),
        position=float(row["position"] or 0.0),
        finished=bool(row["finished"]),
        player=str(row["player"] or "browser"),
        started_at=row["started_at"],
        updated_at=row["updated_at"],
        owner=owner,
        sealer=sealer,
        actor=actor or owner or "cinema",
    )


async def record_watch(conn: Any, owner: str, watch_id: str, item_id: str, brief_fn: Any, *,
                       watched: float = 0, position: float = 0, finished: bool = False, player: str = "browser",
                       sealer: Sealer | None = None, actor: str | None = None) -> dict[str, Any]:
    """记一次观看。同一个 watch_id 重发只更新看了多久、停在哪、看完没（只增不减）。
    brief_fn 是 async () -> 片名信息，只在第一次记这一行时调（去 Emby 取一次）。"""
    if not WATCH_ID_RE.match(str(watch_id or "")):
        raise CinemaError("观看编号不对")
    iid = check_id(item_id)
    if player not in PLAYERS:
        raise CinemaError("播放器不对")
    watched = max(0.0, min(float(watched or 0), 86400.0))
    position = max(0.0, min(float(position or 0), 86400.0))
    existing = await conn.fetchrow("SELECT id, item_id FROM cinema_watches WHERE watch_id = $1", watch_id)
    if existing:
        if existing["item_id"] != iid:
            raise CinemaError("观看编号和片子对不上")
        row = await conn.fetchrow(
            """UPDATE cinema_watches SET watched = GREATEST(watched, $2),
                      position = CASE WHEN $4 OR $2 >= watched THEN $3 ELSE position END,
                      finished = finished OR $4, updated_at = now()
               WHERE watch_id = $1
               RETURNING watch_id, item_id, series_id, kind, title, episode_label, year,
                         duration, watched, position, finished, player, started_at, updated_at""",
            watch_id, watched, position, finished,
        )
        await _emit_cinema_watch_row(conn, row, owner=owner, sealer=sealer, actor=actor)
        return {"recorded": True, "new": False}
    b = await brief_fn()
    row = await conn.fetchrow(
        """INSERT INTO cinema_watches(owner, watch_id, item_id, series_id, kind, title, episode_label, year,
                                      duration, watched, position, finished, player)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)
           ON CONFLICT (watch_id) DO UPDATE SET
             watched = GREATEST(cinema_watches.watched, EXCLUDED.watched),
             position = CASE WHEN EXCLUDED.finished OR EXCLUDED.watched >= cinema_watches.watched
                             THEN EXCLUDED.position ELSE cinema_watches.position END,
             finished = cinema_watches.finished OR EXCLUDED.finished,
             updated_at = now()
           WHERE cinema_watches.item_id = EXCLUDED.item_id
           RETURNING watch_id, item_id, series_id, kind, title, episode_label, year,
                     duration, watched, position, finished, player, started_at, updated_at""",
        owner, watch_id, iid, b["series_id"], b["kind"], b["title"], b["episode_label"], b["year"],
        float(b["duration"] or 0), watched, position, finished, player,
    )
    await _emit_cinema_watch_row(conn, row, owner=owner, sealer=sealer, actor=actor)
    return {"recorded": True, "new": True}


def watch_label(r: Any) -> str:
    """「《学生会也有洞！》S01E05 梅与老师」这样一句。"""
    return f"《{r['title']}》" + (f"{r['episode_label']}" if r["episode_label"] else "")


def _counts(r: Any) -> bool:
    return bool(r["finished"]) or float(r["watched"] or 0) >= COUNT_AFTER or r["player"] != "browser"


def watch_line(r: Any) -> str:
    if r["player"] != "browser":
        return f"{watch_label(r)}（交给 {'IINA' if r['player'] == 'iina' else 'Infuse'} 放的，看了多久不知道）"
    mins = round(float(r["watched"] or 0) / 60)
    return f"{watch_label(r)}（{'看完了' if r['finished'] else f'看了 {mins} 分钟'}）"


async def watching_now(
    conn: Any,
    now: Any,
    *,
    hours: float = 2,
    live_item_ids: set[str] | frozenset[str] | dict[str, set[str]] | None = None,
) -> str:
    """暂停、关闭、迟到的包也会保存进度；只有同一人的同一条目还有有效播放心跳才说在看。"""
    from datetime import timedelta
    r = await conn.fetchrow(
        """SELECT owner, item_id, title, episode_label, watched, finished, player, updated_at
           FROM cinema_watches WHERE updated_at >= $1 AND title <> ''
           ORDER BY updated_at DESC, id DESC LIMIT 1""",
        now - timedelta(hours=hours),
    )
    if not r:
        return ""
    iid = str(r["item_id"] or "")
    owner = str(r["owner"] or "")
    if isinstance(live_item_ids, dict):
        playing = iid in live_item_ids.get(owner, set())
    elif live_item_ids is not None:
        playing = iid in live_item_ids
    else:
        probe = domain_registry.get_live_session_probe("cinema")
        playing = (iid in await probe(conn, owner)) if probe is not None else False
    live = (r["player"] == "browser" and not r["finished"] and playing
            and (now - r["updated_at"]).total_seconds() <= 120)
    if not live and not _counts(r):
        return ""
    return (f"正在看：{watch_label(r)}" if live else f"近{int(hours)}h看过：{watch_line(r)}")[:120]


async def day_watches(conn: Any, start: Any, end: Any, *, limit: int = 10) -> list[str]:
    """那天看了什么，一行一部（同一集看了几次并成一行）。"""
    rows = await conn.fetch("""SELECT title, episode_label, player, max(watched) AS watched, bool_or(finished) AS finished, max(started_at) AS last
                               FROM cinema_watches WHERE started_at >= $1 AND started_at < $2 AND title <> ''
                               GROUP BY title, episode_label, player ORDER BY last""", start, end)
    return [watch_line(r) for r in rows if _counts(r)][:limit]


async def recall_hits(conn: Any, hit: Any, q: str, *, on: Any = None, cap: int = 6) -> list[dict[str, Any]]:
    """回忆里的「看过的片子」：复用 cinema_providers 唯一实现。"""
    return await cinema_providers.recall_cinema_hits(conn, hit, q, on=on, cap=cap)


async def recent_watches(conn: Any, *, limit: int = 20) -> list[dict[str, Any]]:
    """最近在箱庭放映厅看过的记录（过滤掉点开即关的试播行）。"""
    rows = await conn.fetch(
        """SELECT item_id, series_id, kind, title, episode_label, watched, position, duration, finished, player, updated_at
           FROM cinema_watches WHERE title <> '' ORDER BY updated_at DESC, id DESC LIMIT $1""",
        max(1, min(int(limit or 20) * 2, 100)),
    )
    out = []
    for r in rows:
        if not _counts(r):
            continue
        out.append({
            "item_id": r["item_id"],
            "series_id": r["series_id"] or "",
            "kind": r["kind"],
            "title": r["title"],
            "episode": r["episode_label"] or "",
            "watched_min": round(float(r["watched"] or 0) / 60, 1),
            "finished": bool(r["finished"]),
            "player": r["player"],
            "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
        })
        if len(out) >= max(1, min(int(limit or 20), 50)):
            break
    return out


async def load_continue_hidden(conn: Any, owner: str) -> set[str]:
    """读取用户从「继续观看」隐藏的片子（本人多通行密钥与虹夏工具共享同一份）。"""
    rows = await conn.fetch(
        """SELECT item_id FROM cinema_continue_hidden
           WHERE owner=$1 OR ($1 LIKE 'owner%' AND (owner = 'owner' OR owner LIKE 'owner:%'))""",
        owner,
    )
    return {r["item_id"] for r in rows}


async def set_continue_hidden(conn: Any, owner: str, item_id: str, hide: bool) -> dict[str, Any]:
    """从「继续观看」隐藏或恢复（Emby 进度不动）。"""
    iid = check_id(item_id)
    if hide:
        await conn.execute(
            "INSERT INTO cinema_continue_hidden (owner, item_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
            owner, iid,
        )
    else:
        await conn.execute(
            """DELETE FROM cinema_continue_hidden
               WHERE item_id=$2 AND (owner=$1 OR ($1 LIKE 'owner%' AND (owner = 'owner' OR owner LIKE 'owner:%')))""",
            owner, iid,
        )
    return {"ok": True, "id": iid, "hidden": bool(hide)}


# ---------- 路由（规范 7：认证、作用域、异常翻译、审计都交给 server.api） ----------

def routes() -> list[Any]:
    from starlette.requests import Request
    from starlette.responses import JSONResponse, RedirectResponse, Response
    from starlette.routing import Route

    from . import http_core as _hc

    _hc.register_error(CinemaOff, 409, "cinema_off")
    _hc.register_error(CinemaError, 502, "cinema")

    def client() -> Client:
        transport = getattr(_hc.state, "cinema_transport", None)
        if transport is None:
            cinema_imdb.warm()
        return Client(load(_hc.state.settings), transport=transport)

    def num(request: Request, key: str, default: int, top: int) -> int:
        try:
            return max(0, min(top, int(request.query_params.get(key) or default)))
        except ValueError:
            return default

    async def home(request: Request, who: Any) -> Response:
        conf = load(_hc.state.settings)
        if not conf.ready:
            return JSONResponse({"connected": False, "detail": "还没接上影视库"})
        async with client() as c:
            out = await c.home(wall=True) if request.headers.get("x-cinema-layout") == "wall" else await c.home()
        # 他从「继续观看」里拿掉的不列（只在箱庭里藏，Emby 的进度不动）
        async with _hc.state.pool.acquire() as conn:
            hidden = await load_continue_hidden(conn, who.actor)
        if hidden:
            out["continue"] = [x for x in out.get("continue") or [] if x.get("id") not in hidden]
        if getattr(_hc.state, "cinema_transport", None) is None:
            cat = catalogue()
            if cat.media.transport is None:
                all_items = list(out.get("continue") or [])
                for sh in out.get("shelves") or []:
                    all_items.extend(sh.get("items") or [])
                cinema_ratings.refresh_library_douban(cat, all_items)
                cinema_discovery.warm_bgm_subjects(all_items)
        return JSONResponse({"connected": True} | out)

    async def played(request: Request, who: Any) -> Response:
        """标成看过 / 没看过：{id, played}。"""
        b = await _hc._body(request)
        async with client() as c:
            out = await c.set_played(str(b.get("id") or ""), bool(b.get("played", True)))
        return JSONResponse(out)

    async def continue_hide(request: Request, who: Any) -> Response:
        """从「继续观看」里拿掉 / 放回来：{id, hide}。只在箱庭里藏，Emby 的进度不动；他再放这一部就自动回来。"""
        b = await _hc._body(request)
        async with _hc.state.pool.acquire() as conn:
            out = await set_continue_hidden(conn, who.actor, str(b.get("id") or ""), bool(b.get("hide", True)))
        return JSONResponse(out)

    async def library(request: Request, who: Any) -> Response:
        async with client() as c:
            page = await c.library(
                request.path_params["view_id"],
                request.query_params.get("sort") or "added",
                num(request, "offset", 0, 100_000),
                max(1, num(request, "size", 60, 120)),
                watched=(request.query_params.get("watched") or "").strip().lower(),
                genre=(request.query_params.get("genre") or "").strip(),
                year=(request.query_params.get("year") or "").strip(),
            )
        if getattr(_hc.state, "cinema_transport", None) is None:
            cat = catalogue()
            if cat.media.transport is None:
                items = page.get("items") or []
                cinema_ratings.refresh_library_douban(cat, items)
                cinema_discovery.warm_bgm_subjects(items)
        return JSONResponse(page)

    async def library_genres(request: Request, who: Any) -> Response:
        async with client() as c:
            return JSONResponse({"genres": await c.genres(request.path_params["view_id"])})

    async def search(request: Request, who: Any) -> Response:
        q = (request.query_params.get("q") or "").strip()
        if not q:
            return JSONResponse({"items": []})
        async with client() as c:
            return JSONResponse(await c.search(q))

    async def item(request: Request, who: Any) -> Response:
        async with client() as c:
            return JSONResponse(await c.item(request.path_params["item_id"]))

    async def episodes(request: Request, who: Any) -> Response:
        async with client() as c:
            return JSONResponse({"episodes": await c.episodes(request.path_params["series_id"], request.path_params["season_id"])})

    async def play(request: Request, who: Any) -> Response:
        async with client() as c:
            info = await c.play_info(
                request.path_params["item_id"],
                source_id=(request.query_params.get("source") or "").strip(),
            )
        ch_intro = cinema_extras.infer_intro_from_chapters(info.get("chapters") or [], info.get("duration"))
        learned = None
        series_prefs: dict[str, Any] = {}
        if info.get("series_id"):
            async with _hc.state.pool.acquire() as conn:
                learned = await cinema_extras.load_series_intro(conn, info["series_id"])
                series_prefs = await cinema_extras.load_series_prefs(conn, info["series_id"])
        info["intro"] = cinema_extras.merge_intro(ch_intro, learned)
        info["series_prefs"] = series_prefs
        return JSONResponse(info)

    async def save_prefs(request: Request, who: Any) -> Response:
        sid = check_id(request.path_params["series_id"])
        b = await _hc._body(request)
        if not isinstance(b, dict):
            return JSONResponse({"error": "bad_prefs", "detail": "偏好格式不对"}, status_code=400)
        async with _hc.state.pool.acquire() as conn:
            saved = await cinema_extras.save_series_prefs(conn, sid, b, actor=who.actor)
        return JSONResponse({"ok": True, "series_id": sid, "prefs": saved})

    async def save_intro(request: Request, who: Any) -> Response:
        sid = check_id(request.path_params["series_id"])
        b = await _hc._body(request)
        def _opt_float(k: str) -> float | None:
            v = b.get(k)
            if v in (None, ""):
                return None
            return float(v)
        try:
            start, end, outro = _opt_float("start"), _opt_float("end"), _opt_float("outro")
        except (TypeError, ValueError):
            return JSONResponse({"error": "bad_intro", "detail": "片头时间不对"}, status_code=400)
        async with _hc.state.pool.acquire() as conn:
            saved = await cinema_extras.save_series_intro(conn, sid, start=start, end=end, outro=outro, actor=who.actor)
        return JSONResponse({"ok": True, "series_id": sid, "intro": saved})

    async def danmaku_search(request: Request, who: Any) -> Response:
        q = (request.query_params.get("q") or "").strip()[:100]
        if not q:
            return JSONResponse({"items": []})
        ep_raw = request.query_params.get("ep")
        ep_num = int(ep_raw) if (ep_raw and ep_raw.isdigit()) else None
        tr = getattr(_hc.state, "cinema_extras_transport", None)
        return JSONResponse({"items": await cinema_extras.search_danmaku_sources(q, episode_num=ep_num, transport=tr)})

    async def danmaku(request: Request, who: Any) -> Response:
        iid = check_id(request.path_params["item_id"])
        q = (request.query_params.get("q") or "").strip()[:100]
        src_key = (request.query_params.get("source_key") or "").strip()[:80]
        mid = (request.query_params.get("mid") or "").strip()[:32]
        sid = (request.query_params.get("sid") or "").strip()[:32]
        ep_id = (request.query_params.get("ep_id") or "").strip()[:32]
        bvid = (request.query_params.get("bvid") or "").strip()[:24]
        ep_param = request.query_params.get("ep")
        ep_num: int | None = int(ep_param) if (ep_param and ep_param.isdigit()) else None
        season_num: int | None = None
        duration: float | None = None
        series_id = ""
        queries: list[str] = [q] if q else []

        async with client() as c:
            uid = await c.user_id()
            it = await c.visible_item(uid, iid, fields="OriginalTitle,RunTimeTicks")
            series_id = str(it.get("SeriesId") or "")
            if ep_num is None and isinstance(it.get("IndexNumber"), int):
                ep_num = int(it["IndexNumber"])
            if isinstance(it.get("ParentIndexNumber"), int):
                season_num = int(it["ParentIndexNumber"])
            ticks = int(it.get("RunTimeTicks") or 0)
            if ticks > 0:
                duration = round(ticks / TICKS, 1)
            if not queries:
                # 剧集只拿剧名与原名搜作品，绝不混入单集小标题制造噪声
                if it.get("Type") == "Episode":
                    if it.get("SeriesName"):
                        queries.append(str(it["SeriesName"]))
                    if series_id:
                        try:
                            ser = await c.visible_item(uid, series_id, fields="OriginalTitle")
                            for cand in (ser.get("Name"), ser.get("OriginalTitle")):
                                if cand and str(cand) not in queries:
                                    queries.append(str(cand))
                        except CinemaError:
                            pass
                else:
                    for cand in (it.get("Name"), it.get("OriginalTitle")):
                        if cand and str(cand) not in queries:
                            queries.append(str(cand))

        # 若未显式指定源且无自定义 q，优先使用本剧已记住的弹幕源
        if not (src_key or q or mid or sid or ep_id or bvid) and series_id:
            async with _hc.state.pool.acquire() as conn:
                prefs = await cinema_extras.load_series_prefs(conn, series_id)
                if prefs.get("dm_source"):
                    src_key = str(prefs["dm_source"])

        tr = getattr(_hc.state, "cinema_extras_transport", None)
        out = await cinema_extras.fetch_danmaku(
            queries=queries,
            season_num=season_num,
            episode_num=ep_num,
            duration=duration,
            source_key=src_key,
            media_id=mid,
            season_id=sid,
            ep_id=ep_id,
            bvid=bvid,
            transport=tr,
        )
        # 若是用户显式切换 source_key 成功，顺手记入本剧偏好，下一集自动直连
        if out.get("ok") and series_id and (request.query_params.get("source_key") or q):
            if out.get("source_key"):
                async with _hc.state.pool.acquire() as conn:
                    await cinema_extras.save_series_prefs(conn, series_id, {"dm_source": out["source_key"]}, actor=who.actor)
        return JSONResponse(out)

    _schedule_cache: dict[str, Any] = {"at": 0.0, "payload": None, "task": None}

    async def _build_schedule(tr: Any) -> dict[str, Any]:
        conf = load(_hc.state.settings)

        async def _load_emby() -> tuple[list[dict[str, Any]], bool]:
            if not conf.ready:
                return [], False
            try:
                async with client() as c:
                    return await c.emby_series_index(limit=2000), True
            except CinemaError:
                return [], False

        async def _load_subs() -> tuple[list[dict[str, Any]], bool]:
            try:
                sres = await media_client().subscribe_list(limit=60)
                ok = not sres.get("error") and sres.get("ok") is not False and isinstance(sres.get("subscriptions"), list)
                rows = [s for s in (sres.get("subscriptions") or []) if isinstance(s, dict)]
                return rows, ok
            except Exception:  # noqa: BLE001
                return [], False

        cal_res, emby_res, subs_res = await asyncio.gather(
            cinema_extras.fetch_bangumi_calendar(transport=tr),
            _load_emby(),
            _load_subs(),
            return_exceptions=True,
        )
        if isinstance(cal_res, BaseException):
            return {"ok": False, "error": f"放送表拉不到：{type(cal_res).__name__}", "days": [], "following": [], "subscriptions": []}
        emby_series, emby_ok = emby_res if not isinstance(emby_res, BaseException) else ([], False)
        subs, subs_ok = subs_res if not isinstance(subs_res, BaseException) else ([], False)
        payload = {"ok": True, "emby_synced": emby_ok, "subs_synced": subs_ok} | cinema_extras.enrich_schedule(
            cal_res, emby_series=emby_series, subscriptions=subs
        )
        if tr is None and emby_ok and subs_ok:
            _schedule_cache.update(at=time.monotonic(), payload=payload)
        return payload

    async def schedule(request: Request, who: Any) -> Response:
        force_refresh = request.query_params.get("refresh") == "1"
        tr = getattr(_hc.state, "cinema_extras_transport", None)
        now_m = time.monotonic()
        if not force_refresh and tr is None and _schedule_cache["payload"]:
            if now_m - _schedule_cache["at"] < 600:
                return JSONResponse(_schedule_cache["payload"])
            # SWR：过期先秒回旧放送表，同时在后台单飞刷新
            if _schedule_cache["task"] is None or _schedule_cache["task"].done():
                _schedule_cache["task"] = asyncio.create_task(_build_schedule(None))
            return JSONResponse(_schedule_cache["payload"])
        return JSONResponse(await _build_schedule(tr))

    async def media_subscribe(request: Request, who: Any) -> Response:
        b = await _hc._body(request)
        title = " ".join(str(b.get("title") or "").split())[:100]
        if not title:
            return JSONResponse({"ok": False, "error": "需要番剧名"}, status_code=400)
        season = b.get("season")
        season_n = int(season) if str(season or "").isdigit() else None
        out = await media_client().subscribe(title, season=season_n)
        ok = not bool(out.get("error")) and bool(out.get("ok", True))
        if ok:
            _schedule_cache.update(at=0.0, payload=None)
            async with _hc.state.pool.acquire() as conn:
                await cinema_media.record_subscription(
                    conn,
                    getattr(who, "actor", "owner"),
                    clock.today(),
                    result={"ok": True, "title": title, "season": season_n, **out},
                )
        return JSONResponse({"ok": ok, **out})

    async def sub_search(request: Request, who: Any) -> Response:
        lang = (request.query_params.get("lang") or "chi").strip().lower()
        async with client() as c:
            return JSONResponse(await c.search_subtitles_with_context(request.path_params["item_id"], lang=lang))

    async def sub_download(request: Request, who: Any) -> Response:
        b = await _hc._body(request)
        async with client() as c:
            return JSONResponse(await c.download_subtitle(request.path_params["item_id"], str(b.get("subtitle_id") or "")))

    async def stream(request: Request, who: Any) -> Response:
        """<video src> 指到这里：带上浏览器自己的 UA 去要 115 直链，302 交给浏览器。之后拖进度是浏览器直接对 CDN 发 Range。"""
        async with client() as c:
            loc = await c.resolve(request.path_params["item_id"], request.path_params["source_id"],
                                  (request.query_params.get("c") or "mkv").lower(), request.headers.get("user-agent", ""))
        return RedirectResponse(loc, status_code=302, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

    async def subtitle(request: Request, who: Any) -> Response:
        async with client() as c:
            fmt = request.path_params.get("fmt", "vtt")
            body = await c.subtitle(request.path_params["item_id"], request.path_params["source_id"], int(request.path_params["index"]), fmt)
        return Response(body, media_type=f"{SUB_FORMATS[fmt]}; charset=utf-8", headers={"Cache-Control": "private, max-age=86400"})

    async def image(request: Request, who: Any) -> Response:
        async with client() as c:
            data, ctype = await c.image(request.path_params["item_id"], request.path_params["kind"],
                                        num(request, "w", 360, 1920), request.query_params.get("tag") or "")
        # 地址里带着 Emby 的图片版本号（tag），换了海报地址就变，可以放心长缓存
        return Response(data, media_type=ctype, headers={"Cache-Control": "private, max-age=604800, immutable"})

    async def save(request: Request, who: Any) -> Response:
        b = await _hc._body(request)
        try:
            seconds = float(b.get("seconds") or 0)
        except (TypeError, ValueError):
            return JSONResponse({"error": "bad_seconds", "detail": "进度不对"}, status_code=400)
        try:
            watched = float(b.get("watched") or 0)
        except (TypeError, ValueError):
            watched = 0.0
        iid, finished = str(b.get("id") or ""), bool(b.get("finished"))
        async with client() as c:
            out = await c.save_progress(iid, seconds, finished=finished)
            # 又放了这一部：之前从「继续观看」里拿掉的，回到那一排
            async with _hc.state.pool.acquire() as conn:
                await set_continue_hidden(conn, who.actor, iid, False)
            # 这一次看了多久记进箱庭（浏览器满 30 秒才带 watch 编号来；Emby 进度先写，记录没记上不影响进度）
            if b.get("watch"):
                async with _hc.state.pool.acquire() as conn:
                    out["watch"] = await record_watch(conn, who.actor, str(b["watch"]), iid, lambda: c.brief(iid),
                                                      watched=watched, position=seconds, finished=finished,
                                                      sealer=_hc.state.sealer, actor=who.actor)
        return JSONResponse(out)

    async def opened(request: Request, who: Any) -> Response:
        """交给 IINA / Infuse 放的：只知道打开了，记一行。"""
        b = await _hc._body(request)
        iid = str(b.get("id") or "")
        async with client() as c, _hc.state.pool.acquire() as conn:
            out = await record_watch(conn, who.actor, str(b.get("watch") or ""), iid, lambda: c.brief(iid),
                                     player=str(b.get("player") or ""),
                                     sealer=_hc.state.sealer, actor=who.actor)
        return JSONResponse(out)

    # —— 库外点播（2026-11-16）：页面「一键去下」走 cinema_media，与虹夏 MCP 同一条 Alice 链 ——

    _hc.register_error(cinema_media.CinemaMediaOff, 409, "cinema_media_off")
    _hc.register_error(cinema_media.CinemaMediaError, 502, "cinema_media")

    def media_client() -> cinema_media.Client:
        return cinema_media.Client(
            _hc.state.settings,
            transport=getattr(_hc.state, "cinema_media_transport", None),
        )

    _hc.register_error(cinema_discovery.DiscoveryError, 502, "discovery")

    def catalogue():
        return cinema_discovery.Catalogue(media_client(), getattr(_hc.state, "cinema_extras_transport", None))

    rating_slots = asyncio.Semaphore(2)

    async def douban_rating(request: Request, who: Any) -> Response:
        imdb = request.path_params["imdb"]
        if not re.fullmatch(r"tt[0-9]{7,9}", imdb):
            raise ValueError("作品编号无效")
        cat = catalogue()
        if hit := cinema_ratings.read(imdb).get("douban"):
            return JSONResponse(hit)

        async def fetch():
            async with rating_slots:
                data = await cat.call("douban_rating", imdb=imdb)
            if data.get("imdb_id") != imdb or not (0 < float(data.get("score") or 0) <= 10 and int(data.get("votes") or 0) > 0):
                return {}
            if cat.media.transport is None:
                cinema_ratings.save(imdb, {"imdb_id": imdb, "douban": data})
            return {key: data.get(key) for key in ("imdb_id", "score", "votes", "season")}

        return JSONResponse(await cinema_discovery.cached((*cat.scope, "douban", imdb), 86400, fetch))

    async def ratings(request: Request, who: Any) -> Response:
        cat = catalogue()
        if cat.media.transport is None:
            cinema_imdb.warm()
        keys = request.query_params.get("keys", "").split(",")
        return JSONResponse(await cinema_ratings.batch(cat, keys))

    async def discover(request: Request, who: Any) -> Response:
        p = request.query_params
        cat = catalogue()
        if cat.media.transport is None:
            cinema_imdb.warm()
        page = await cat.browse(
            p.get("kind", "movie"), p.get("sort", "hot"), int(p.get("page", 1)), int(p.get("year", 0)),
            int(p.get("quarter", 0)), p.get("q", ""), p.get("refresh") == "1", p.get("genre", ""),
            p.get("country", ""), int(p.get("decade", 0)), p.get("language", ""), p.get("animation") == "1")
        items = [cinema_ratings.enrich(r) for r in page["items"]]
        if p.get("kind", "movie") in ("movie", "tv") and p.get("sort", "hot") == "rated" and not p.get("q", "").strip():
            # Rank movie/TV high-score pages by real IMDb/Douban scores rather than raw TMDB vote_average.
            def _discover_rated_key(entry: tuple[int, dict[str, Any]]) -> tuple[bool, float, int, int]:
                idx, r = entry
                score = r.get("imdb_score")
                votes = int(r.get("imdb_votes") or 0)
                if not score:
                    db = r.get("douban")
                    if isinstance(db, dict) and db.get("score"):
                        score = float(db["score"])
                        votes = int(db.get("votes") or 0)
                if score is None or score <= 0:
                    return (True, 0.0, 0, idx)
                return (False, -float(score), -votes, idx)

            items = [r for _, r in sorted(enumerate(items), key=_discover_rated_key)]
        if cat.media.transport is None:
            cinema_ratings.refresh_page(cat, items)
        return JSONResponse(page | {"items": items})

    async def discover_detail(request: Request, who: Any) -> Response:
        kind, sid = request.path_params["kind"], request.path_params["sid"]
        if kind in ("movie", "tv") and request.query_params.get("info") == "1":
            if not 0 < sid < 2**31:
                raise ValueError("作品编号无效")
            cat = catalogue()

            async def fetch_info():
                data = await cat.call("discover_title", kind=kind, tid=sid, extended=True)
                if data.get("kind") != kind or data.get("id") != sid:
                    raise cinema_discovery.DiscoveryError("作品编号不匹配")
                return {"id": sid, "kind": kind, "supplement": data.get("supplement")}

            return JSONResponse(await cinema_discovery.cached(
                (*cat.scope, "info", kind, sid),
                3600,
                fetch_info,
                disk_key=cat._disk_key("info", kind, sid),
                stale_ttl=14 * 86400,
            ))
        if kind in ("person", "voice"):
            data = await catalogue().person(kind, sid)
            return JSONResponse(data | {"works": [cinema_ratings.enrich(x) for x in data["works"]]})
        if kind == "anime" and request.query_params.get("profile") == "1":
            return JSONResponse(await catalogue().profile(sid))
        row = await catalogue().detail(kind, sid, fresh=request.query_params.get("refresh") == "1")
        if row.get("tmdb_id") and load(_hc.state.settings).ready:
            try:
                async with client() as c:
                    uid = await c.user_id()
                    item_type = "Movie" if row["target_kind"] == "movie" else "Series"
                    hits = await c.get(f"/Users/{uid}/Items", Recursive="true", IncludeItemTypes=item_type,
                                       AnyProviderIdEquals=f"tmdb.{row['tmdb_id']}", Fields="ProviderIds")
                    ids = [str(h["Id"]) for h in hits.get("Items") or [] if h.get("Type") == item_type
                           and str((h.get("ProviderIds") or {}).get("Tmdb")) == str(row["tmdb_id"])]
                    if len(ids) == 1:
                        row = row | {"emby_id": ids[0]}
            except CinemaError:
                pass
        return JSONResponse(cinema_ratings.enrich(row))

    async def discover_action(request: Request, who: Any) -> Response:
        b = await _hc._body(request)
        cat = catalogue()
        row = await cat.detail(request.path_params["kind"], request.path_params["sid"])
        if b.get("tmdb_id") != row.get("tmdb_id") or b.get("target_kind") != row.get("target_kind"):
            return JSONResponse({"ok": False, "status": "unavailable", "message": "作品信息已变化，请刷新详情"})
        if type(b.get("season")) is not int:
            raise ValueError("季号无效")
        result = await cat.act(row, b["season"], b.get("action"), _hc.state.pool, who.actor)
        if result.get("job_id") and _hc.state.settings.cinema_media_ssh:
            cinema_discovery.dispatch(_hc.state.brain)
        if result.get("status") == "following":
            _schedule_cache.update(at=0.0, payload=None)
        return JSONResponse(result)

    def _public_candidate(row: dict[str, Any]) -> dict[str, Any]:
        """页面只看摘要与结构化规格：不带 url / magnet / 分享链 / 提取码。"""
        out: dict[str, Any] = {}
        for k in ("pick", "recommended", "kind", "title", "episode", "size", "date", "channel"):
            if row.get(k) not in (None, ""):
                out[k] = row[k]
        if "title" in out:
            out["title"] = cinema_media.scrub_sensitive_text(out["title"], fallback="资源条目", max_len=140)
        if "channel" in out:
            out["channel"] = cinema_media.scrub_sensitive_text(out["channel"], fallback="资源源", max_len=50)
        sp = row.get("specs") if isinstance(row.get("specs"), dict) else row
        if "specs" in row or "resolution" in sp or "has_zh_sub" in sp:
            out["specs"] = {
                k: sp[k]
                for k in ("resolution", "source_type", "hdr", "subs", "has_zh_sub", "pack", "seeders", "dead_seed", "browser_ok", "compat_note", "badges")
                if k in sp and sp[k] not in (None, "", [])
            }
        return out

    def _public_offline(row: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k in ("name", "status", "percent", "size", "added_jst"):
            if row.get(k) not in (None, ""):
                out[k] = row[k]
        return out

    async def media_sources(request: Request, who: Any) -> Response:
        q = (request.query_params.get("q") or "").strip()[:100]
        if not q:
            return JSONResponse({"ok": False, "error": "需要片名", "candidates": []}, status_code=400)
        out = await media_client().search_sources(q, limit=max(1, num(request, "limit", 8, 20)))
        if out.get("error"):
            return JSONResponse({"ok": False, "error": out["error"], "candidates": []}, status_code=502)
        cands = [_public_candidate(c) for c in (out.get("candidates") or []) if isinstance(c, dict)]
        return JSONResponse({
            "ok": True,
            "query": out.get("query") or q,
            "found": out.get("found") if out.get("found") is not None else len(cands),
            "candidates": cands,
            "tradeoff_hint": out.get("tradeoff_hint") or "",
            "hint": out.get("hint") or "挑一份点「下这份」；会转到 /云下载 并自动触发增量整理。",
        })

    async def media_resolve(request: Request, who: Any) -> Response:
        """支持用户在放映厅直接粘贴磁力 / 115 分享链(含提取码) / Bangumi / TMDB / 豆瓣链接一键解析或投递。"""
        b = await _hc._body(request)
        raw_in = str(b.get("input") or b.get("q") or "").strip()[:600]
        if not raw_in:
            return JSONResponse({"ok": False, "error": "需要输入片名或链接"}, status_code=400)
        auto_act = str(b.get("auto_action") or "").strip().lower()
        pick = max(1, int(b.get("pick") or 1)) if str(b.get("pick") or "1").isdigit() else 1
        out = await media_client().resolve_input(raw_in, auto_action=auto_act, pick=pick)
        if out.get("error") and not out.get("ok"):
            return JSONResponse({"ok": False, "error": cinema_media.explain_alice_error(out) or out["error"]}, status_code=502)
        now = _hc.state.brain.now_fn()
        if out.get("input_kind") == "direct_link" and out.get("ok"):
            async with _hc.state.pool.acquire() as conn:
                out["job"] = await cinema_media.record_job(
                    conn, who.actor, now.date(),
                    title=cinema_media.scrub_sensitive_text(out.get("title") or out.get("link_type") or "链接直投", fallback="链接直投"),
                    pick=1,
                    result={"ok": True, "kind": out.get("link_type") or "直投", "path": "/云下载", "message": out.get("message") or "已投递", "duplicate": out.get("duplicate")},
                )
        elif auto_act == "save" and isinstance(out.get("action_result"), dict):
            async with _hc.state.pool.acquire() as conn:
                out["job"] = await cinema_media.record_job(
                    conn, who.actor, now.date(),
                    title=cinema_media.scrub_sensitive_text(out.get("title") or out.get("query") or "点播任务", fallback="点播任务"),
                    pick=pick,
                    result=out["action_result"],
                )
        elif isinstance(out.get("sources_preview"), dict):
            sp = out["sources_preview"]
            sp["candidates"] = [_public_candidate(c) for c in (sp.get("candidates") or []) if isinstance(c, dict)]
        return JSONResponse(out)

    async def media_ingest(request: Request, who: Any) -> Response:
        """在放映厅手动唤醒一次快速增量 STRM + 整理刮削 + Emby 刷库。"""
        b = await _hc._body(request)
        title = " ".join(str(b.get("title") or "").split())[:100]
        if b.get("refresh_only") is True:
            try:
                async with client() as c:
                    await c.refresh_library()
            except CinemaError:
                return JSONResponse({"state": "failed", "retry": "refresh", "message": "片库刷新失败"})
            return JSONResponse({"state": "waiting", "message": "已请求刷新，等待片库确认"})
        client_m = media_client()
        retry_id = str(b.get("retry_id") or "")
        if retry_id and not re.fullmatch("[0-9a-f]{24}", retry_id):
            return JSONResponse({"error": "bad_retry", "detail": "重试记录不可用"}, status_code=400)
        out = await client_m.sync_ingest(retry_id=retry_id) if retry_id else await client_m.sync_ingest(title=title)
        if out.get("error") and not out.get("ok"):
            if retry_id:
                return JSONResponse({"state": "waiting", "message": "整理记录已变化，请先核对最新结果"})
            return JSONResponse({"ok": False, "error": cinema_media.explain_alice_error(out) or out["error"]}, status_code=502)
        async with _hc.state.pool.acquire() as conn:
            ref = await cinema_media.refresh_jobs(conn, client_m, who.actor, limit=10)
        receipt = cinema_media.ingest_receipt(out)
        if receipt["state"] == "indexed" and load(_hc.state.settings).ready:
            try:
                async with client() as c:
                    await c.refresh_library()
            except CinemaError:
                receipt = {"state": "failed", "retry": "refresh", "message": "整理已完成，片库刷新失败"}
        return JSONResponse({**receipt, "refresh": ref, "busy": bool(out.get("busy"))})

    async def media_save(request: Request, who: Any) -> Response:
        b = await _hc._body(request)
        title = " ".join(str(b.get("title") or b.get("q") or "").split())[:100]
        if not title:
            return JSONResponse({"error": "bad_title", "detail": "需要片名"}, status_code=400)
        try:
            pick = max(1, int(b.get("pick") or 1))
        except (TypeError, ValueError):
            return JSONResponse({"error": "bad_pick", "detail": "选源序号不对"}, status_code=400)
        client_m = media_client()
        out = await cinema_media.save_with_receipt(client_m, title, pick)
        if out is None:
            return JSONResponse(cinema_media.unconfirmed_save_receipt())
        if out.get("error") and not out.get("ok"):
            dep = cinema_media.explain_alice_error(out)
            return JSONResponse({"ok": False, "error": dep or out["error"]}, status_code=502)
        now = _hc.state.brain.now_fn()
        async with _hc.state.pool.acquire() as conn:
            recorded = await cinema_media.record_job(
                conn, who.actor, now.date(), title=title, pick=pick, result=out,
            )
        return JSONResponse({
            "ok": bool(recorded.get("ok")),
            **recorded,
            "hint": recorded.get("hint") or out.get("hint") or "已提交；进度看下方任务。",
        })

    async def cancel_discovery(request: Request, who: Any) -> Response:
        cancelled = await _hc.state.pool.fetchval(
            """UPDATE cinema_media_jobs SET status='cancelled', check_after=NULL,
                      updated_at=now(), message='已停止查找'
               WHERE id=$1 AND target_kind IS NOT NULL AND status IN ('queued','waiting')
               AND (owner=$2 OR owner='owner' OR owner LIKE 'owner:%') RETURNING id""",
            request.path_params["jid"], who.actor)
        return JSONResponse({"ok": bool(cancelled)})

    async def media_jobs(request: Request, who: Any) -> Response:
        """点播任务 + 可选刷新（走 Alice offline / library_check，与虹夏 status 同源）。"""
        do_refresh = (request.query_params.get("refresh") or "").strip().lower() in ("1", "true", "yes", "on")
        limit = max(1, num(request, "limit", 12, 30))
        if request.query_params.get("fast") == "1":
            async with _hc.state.pool.acquire() as conn:
                jobs = await cinema_media.list_jobs(conn, who.actor, limit=limit)
            return JSONResponse({"ok": True, "jobs": jobs, "offline_tasks": [], "offline_error": ""})
        client_m = media_client()
        refresh: dict[str, Any] = {"refreshed": 0, "updated": 0, "details": []}
        offline: dict[str, Any] = {"tasks": [], "error": ""}
        async with _hc.state.pool.acquire() as conn:
            if do_refresh:
                try:
                    refresh = await cinema_media.refresh_jobs(conn, client_m, who.actor, limit=limit)
                except cinema_media.CinemaMediaError as exc:
                    refresh = {"refreshed": 0, "updated": 0, "details": [], "error": str(exc)}
            jobs = await cinema_media.list_jobs(conn, who.actor, limit=limit)
        try:
            offline = await client_m.offline_status(limit=min(limit, 12))
        except cinema_media.CinemaMediaError as exc:
            offline = {"tasks": [], "error": str(exc)}
        if load(_hc.state.settings).ready:
            try:
                async with client() as c:
                    await c.link_jobs(jobs[:8])
            except CinemaError:
                pass
        return JSONResponse({
            "ok": True,
            "jobs": jobs,
            "refresh": refresh,
            "offline_tasks": [_public_offline(t) for t in (offline.get("tasks") or []) if isinstance(t, dict)],
            "offline_error": offline.get("error") or "",
        })

    api = _hc.api
    return [
        Route("/api/cinema", api("read")(home)),
        Route("/api/cinema/library/{view_id}", api("read")(library)),
        Route("/api/cinema/library/{view_id}/genres", api("read")(library_genres)),
        Route("/api/cinema/search", api("read")(search)),
        Route("/api/cinema/item/{item_id}", api("read")(item)),
        Route("/api/cinema/episodes/{series_id}/{season_id}", api("read")(episodes)),
        Route("/api/cinema/play/{item_id}", api("read")(play)),
        Route("/api/cinema/prefs/{series_id}", api("write", owner_only=True)(save_prefs), methods=["POST"]),
        Route("/api/cinema/intro/{series_id}", api("write", owner_only=True)(save_intro), methods=["POST"]),
        Route("/api/cinema/danmaku/search", api("read")(danmaku_search)),
        Route("/api/cinema/danmaku/{item_id}", api("read")(danmaku)),
        Route("/api/cinema/discover/cancel/{jid:int}", api("write", owner_only=True)(cancel_discovery), methods=["POST"]),
        Route("/api/cinema/ratings", api("read")(ratings)),
        Route("/api/cinema/douban/{imdb}", api("read")(douban_rating)),
        Route("/api/cinema/discover", api("read")(discover)),
        Route("/api/cinema/discover/{kind}/{sid:int}", api("read")(discover_detail)),
        Route("/api/cinema/discover/{kind}/{sid:int}", api("write", owner_only=True)(discover_action), methods=["POST"]),
        Route("/api/cinema/schedule", api("read")(schedule)),
        Route("/api/cinema/stream/{item_id}/{source_id}", api("read")(stream)),
        Route("/api/cinema/sub/search/{item_id}", api("read", owner_only=True)(sub_search)),
        Route("/api/cinema/sub/download/{item_id}", api("write", owner_only=True)(sub_download), methods=["POST"]),
        Route("/api/cinema/sub/{item_id}/{source_id}/{index:int}.{fmt}", api("read")(subtitle)),
        Route("/api/cinema/img/{item_id}/{kind}", api("read")(image)),
        # 播放时每 15 秒记一次进度：高频、只动 Emby 里的观看位置，不留审计（会把审计页刷满）
        Route("/api/cinema/progress", api("write", owner_only=True, audit_writes=False)(save), methods=["POST"]),
        Route("/api/cinema/opened", api("write", owner_only=True)(opened), methods=["POST"]),
        Route("/api/cinema/played", api("write", owner_only=True)(played), methods=["POST"]),
        Route("/api/cinema/continue/hide", api("write", owner_only=True)(continue_hide), methods=["POST"]),
        # 库外点播：本人登录；复用 cinema_media，不另开下载链
        Route("/api/cinema/media/sources", api("read", owner_only=True)(media_sources)),
        Route("/api/cinema/media/resolve", api("write", owner_only=True)(media_resolve), methods=["POST"]),
        Route("/api/cinema/media/ingest", api("write", owner_only=True)(media_ingest), methods=["POST"]),
        Route("/api/cinema/media/save", api("write", owner_only=True)(media_save), methods=["POST"]),
        Route("/api/cinema/media/subscribe", api("write", owner_only=True)(media_subscribe), methods=["POST"]),
        Route("/api/cinema/media/jobs", api("read", owner_only=True)(media_jobs)),
    ]
