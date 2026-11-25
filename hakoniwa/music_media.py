"""音栖歌词与封面多源补齐（2026-11-11，对齐音栖 Android 客户端）。

云端 115 挂载曲库里的音频本身不嵌歌词标签（Navidrome 本地歌词命中为 0），另有部分新入库或 Apple Music 元数据专辑
在网关本地目录没有 sidecar 封面。这里对齐音栖 Android 的做法：
1. 歌词：助手手写的日文（source=nijika，各行正文经 NFKC 后有假名或汉字，含半角假名和扩展 A，而且还有内容）一直优先，不参与自动择优，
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
from . import music_title_clean as title_clean
from .config import get_settings

USER_AGENT = f"Hakoniwa-Yinqi/1.0 ({get_settings().origin})"
NETEASE_HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://music.163.com/"}
MAX_IMAGE_BYTES = 6 * 1024 * 1024

HIT_SYNCED_TTL = timedelta(days=30)
HIT_PLAIN_TTL = timedelta(days=3)
COVER_HIT_TTL = timedelta(days=30)
MISS_TTL = timedelta(hours=6)
LOCAL_MISS_TTL = timedelta(days=7)
ERROR_TTL = timedelta(minutes=2)
MANUAL_TTL = timedelta(days=365)
MANUAL_SOURCES = ("nijika", "user")   # 手写的词：助手写的、用户自己从候选里选的
LYRICS_FMT = 5          # 2 = 行里可能带逐字时间（d、w）；3 = 2026-11-12 接上了自家的逐字歌词网关；4 = 2026-11-13 几个来源聚合择优（多了 LDDC）；
                        # 5 = 同日按线上 60 首实测调过择优和「自带词换不换」的规则。每升一次，之前查过的重查一次。
                        # 缓存里格式更旧的会重查一次，好把逐字时间补上；重查没拿到更好的就原样留着
_CHECK_RETRY_AT: dict[str, datetime] = {}         # 模型核对没成（没接上、额度用完）：过一会儿再试，不每次放都去问
CHECK_RETRY = timedelta(minutes=30)
CHECK_NONE_NOTE = "AI 核对：找到的几份词都不像这首歌的，可以点「歌词选项 → 换一份歌词」自己挑"
_UPGRADE_RETRY_AT: dict[str, datetime] = {}      # 重查时外面的服务出错：过两分钟再试，不每次打开都去撞

PURE_MUSIC_TEXTS = {"纯音乐请欣赏", "純音樂請欣賞", "instrumental", "纯音乐", "純音樂"}

# 与音栖 Android RecordingMatch.kt 一致的已核实歌手别名组
ARTIST_ALIASES: tuple[tuple[str, ...], ...] = (
    ("藤井風", "Fujii Kaze"),
    ("山本彩", "Sayaka Yamamoto"),
    ("初音ミク", "Hatsune Miku", "初音未来"),
    ("しぐれうい", "Ui Shigure"),
    ("ナナヲアカリ", "NANAOAKARI"),
    ("ヰ世界情緒", "Isekaijoucho"),
    ("花鋏キョウ", "Kyo Hanabasami"),
    ("東雪蓮", "Seren Azuma"),
    ("高橋李依", "Rie Takahashi", "Takahashi Rie"),
)

FEATURED_RE = re.compile(r"(?i)\s*[（(]?\b(?:feat\.?|ft\.?|featuring)\s+([^)）]+)[)）]?\s*$")
COVER_ORIGIN_RE = re.compile(r"[（(【\[]\s*(?:原唱|original(?:\s+by)?)\s*[：:]\s*([^)）】\]]+)[)）】\]]", re.I)
# 括号里的 Cover / Cover Live / Live 等是翻唱或现场标记，不是歌名的一部分。
# 「Cover Live」以前对不上：旧表达式只认 live cover，不认 cover live。
_PERF_TAG = (
    r"live\s+cover|cover\s+live|covered(?:\s+by\s+[^)）】\]]+)?|cover|live"
    r"|歌ってみた|翻唱|ライブカバー|カバーライブ|カバー|ライブ"
    r"|主题歌|主題歌|片尾曲|片头曲|挿入歌|插入曲"
)
SUFFIX_TAG_RE = re.compile(
    rf"\s*(?:[（(【\[]\s*(?:{_PERF_TAG})(?:\s+ver(?:sion)?)?\.?\s*[)）】\]]\s*)+$",
    re.I,
)
YRC_LINE_RE = re.compile(r"^\[(\d+),(\d+)\](.*)$")
YRC_WORD_RE = re.compile(r"\((\d+),(\d+),\d+\)")
COVER_REF_RE = re.compile(r"^(?:(mf|al|dc|ar|pl)-)?([A-Za-z0-9.\-]+?)(?::(\d+))?(?:_[0-9a-fA-F]+)?$")

IMAGE_HOST_SUFFIXES = (".mzstatic.com", ".music.126.net", ".archive.org", ".kuwo.cn", ".ytimg.com", ".gtimg.cn")
IMAGE_HOSTS = {"y.gtimg.cn", "coverartarchive.org", "archive.org", "i.scdn.co", "i.ytimg.com"}
MAX_WORDS_PER_LINE = 240

_LYRIC_FLIGHTS: dict[str, asyncio.Future[dict[str, Any]]] = {}
_COVER_FLIGHTS: dict[str, asyncio.Future[tuple[bytes, str]]] = {}
LYRIC_RACE_GRACE = 1.2          # 任一高优源快速返回带时间轴的严格命中后，给其余在飞慢源的宽限期（秒）
_LYRIC_BG_TASKS: set[asyncio.Task[Any]] = set()


def norm(text: Any) -> str:
    s = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return "".join(ch for ch in s if ch.isalnum())


def split_artists(raw: str) -> list[str]:
    protected = re.sub(r"(?i)Wake Up,\s*Girls!", "Wake Up\u0001Girls!", str(raw or ""))
    parts = re.split(r"\s+/\s+|[;；、，]|,\s+|\s+[&＆×]\s+|\s+(?i:feat\.?|ft\.?|featuring)\s+", protected)
    out: list[str] = []
    seen: set[str] = set()
    for p in parts:
        cleaned = p.strip().strip("()（）").replace("\u0001", ",")
        k = norm(cleaned)
        if cleaned and k and k not in seen:
            seen.add(k)
            out.append(cleaned)
    return out


def canonical_artist(name: str) -> str:
    k = norm(name)
    for group in ARTIST_ALIASES:
        if any(norm(x) == k for x in group):
            return norm(group[0])
    return k


def artist_aliases_for(name: str) -> list[str]:
    k = norm(name)
    for group in ARTIST_ALIASES:
        if any(norm(x) == k for x in group):
            return [x for x in group if norm(x) != k]
    return []


def _clean_title(title: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(title or "")).replace("\u3000", " ")).strip()


def extract_title_info(title: str) -> tuple[str, list[str], list[str]]:
    """返回 (剥去翻唱/feat/现场后缀的核心歌名, feat歌手列表, 原唱歌手列表)。"""
    s = _clean_title(title)
    origins = [a for m in COVER_ORIGIN_RE.finditer(s) for a in split_artists(m.group(1))]
    s_no_origin = COVER_ORIGIN_RE.sub("", s).strip()
    feats: list[str] = []
    m_feat = FEATURED_RE.search(s_no_origin)
    if m_feat:
        feats = split_artists(m_feat.group(1))
        s_no_origin = s_no_origin[: m_feat.start()].strip()
    base = SUFFIX_TAG_RE.sub("", s_no_origin).strip()
    return (base or s.strip()), feats, origins


def title_has_performance_suffix(title: str) -> bool:
    """歌名末尾是标明的翻唱或现场（(Cover)、(Cover Live)、(Live) 等），剥掉才是纯歌名。"""
    s = _clean_title(title)
    s = COVER_ORIGIN_RE.sub("", s).strip()
    m_feat = FEATURED_RE.search(s)
    if m_feat:
        s = s[: m_feat.start()].strip()
    stripped = SUFFIX_TAG_RE.sub("", s).strip()
    return bool(stripped) and norm(stripped) != norm(s)


# 只有写明翻唱才让开演唱者自己的条目、去优先原曲。纯 (Live) / ライブ不算：
# 那是本人的现场版，录音室版仍走严格命中。
EXPLICIT_COVER_RE = re.compile(r"(?i)\bcover(?:ed|s)?\b|カバー|歌ってみた|翻唱")


def _explicit_cover(track: dict[str, Any]) -> bool:
    """歌名或专辑里写了 cover / カバー / 翻唱 / 歌ってみた。括号里的纯 (Live) 不算。"""
    blob = unicodedata.normalize("NFKC", f"{track.get('title') or ''} {track.get('album') or ''}")
    return bool(EXPLICIT_COVER_RE.search(blob))


def artists_match(track_artist: str, track_title: str, cand_artist: str, cand_title: str = "", include_origin: bool = False) -> bool:
    _, t_feats, t_origins = extract_title_info(track_title)
    _, c_feats, _ = extract_title_info(cand_title)
    left = {canonical_artist(a) for a in split_artists(track_artist) + t_feats + (t_origins if include_origin else []) if norm(a)}
    right = {canonical_artist(a) for a in split_artists(cand_artist) + c_feats if norm(a)}
    return bool(left and right and (left & right))


def title_matches(track_title: str, cand_title: str) -> tuple[bool, bool]:
    """返回 (是否同歌名, 是否连完整原始歌名都一致)。"""
    raw_t = norm(FEATURED_RE.sub("", str(track_title or "")))
    raw_c = norm(FEATURED_RE.sub("", str(cand_title or "")))
    if not raw_c:
        return False, False
    if raw_t and raw_t == raw_c:
        return True, True
    base_t, _, _ = extract_title_info(track_title)
    base_c, _, _ = extract_title_info(cand_title)
    if norm(base_t) and norm(base_t) == norm(base_c):
        return True, False
    return False, False


def _is_self_performance(track: dict[str, Any], cand_title: str, cand_artist: str) -> bool:
    """候选就是这首翻唱自己（同一位演唱者的同名条目），不是要去对的原曲。
    纯 (Live) 不让开：演唱者自己的现场版仍优先对上本人录音室版。"""
    if not _explicit_cover(track):
        return False
    if not artists_match(track.get("artist") or "", track.get("title") or "", cand_artist, cand_title, include_origin=False):
        return False
    return title_matches(track.get("title") or "", cand_title)[0]


def version_conflict(track_title: str, cand_title: str) -> bool:
    """原曲不能误配成伴奏、TV Size 或 Remix（原曲标题自己就带该词的除外）。"""
    t = unicodedata.normalize("NFKC", str(track_title or "")).casefold()
    c = unicodedata.normalize("NFKC", str(cand_title or "")).casefold()
    for pat in (
        r"\b(?:instrumental|karaoke|off[ -]?vocal)\b|カラオケ|伴奏",
        r"\b(?:tv[ -]?(?:size|ver|edit)|short\s*ver|radio[ -]?edit)\b|ショート",
        r"\bremix\b|リミックス",
    ):
        if re.search(pat, c) and not re.search(pat, t):
            return True
    return False


def compatible_lyric_candidate(track: dict[str, Any], cand_title: str, cand_artist: str, cand_duration_s: float, synced: bool = True) -> tuple[bool, tuple[int, int, int, float]]:
    """核对候选是否可用于当前歌曲，并返回排序权重（越大越优）。"""
    same_title, exact_title = title_matches(track.get("title") or "", cand_title)
    if not same_title or version_conflict(track.get("title") or "", cand_title):
        return False, (0, 0, 0, -9999.0)
    direct_artist = artists_match(track.get("artist") or "", track.get("title") or "", cand_artist, cand_title, include_origin=False)
    origin_artist = artists_match(track.get("artist") or "", track.get("title") or "", cand_artist, cand_title, include_origin=True)
    dur_track = float(track.get("duration") or 0)
    dur_cand = float(cand_duration_s or 0)
    diff = abs(dur_track - dur_cand) if (dur_track > 0 and dur_cand > 0) else 0.0
    if dur_track > 0 and dur_cand > 0:
        limit = 3.5 if (direct_artist or origin_artist) else 2.0
        if not synced and (direct_artist or origin_artist):
            limit = 8.0
        if diff > limit:
            return False, (0, 0, 0, -diff)
    elif not (direct_artist or origin_artist):
        return False, (0, 0, 0, -9999.0)
    score = (
        2 if direct_artist else (1 if origin_artist else 0),
        1 if exact_title else 0,
        1 if synced else 0,
        -diff,
    )
    return True, score


# 严格核对没过时的第二道（2026-11-12）。线上实测 19 首里 14 首没找到词，原因是三类：同一位歌手的同名歌只是版本时长差了几秒到十几秒；
# 翻唱、现场没在歌名里写原唱；歌名里的长音符号被写成了汉字「一」。前两类歌词文字是对的，只是时间轴不能全信。
LOOSE_TITLE_MIN = 4            # 只凭歌名认原曲时，歌名至少这么多个字（太短的歌名重名多）
LOOSE_TITLE_DURATION = 0.12    # 只凭歌名认原曲、又看不出是标明的翻唱/现场时，时长最多差这么多
LOOSE_COVER_DURATION = 0.50    # 歌名或专辑写明 cover / カバー / 翻唱 / 歌ってみた：现场翻唱常常比原曲长一截，仍按纯歌名认
LOOSE_ARTIST_DURATION = 0.35   # 同一位歌手的另一个版本，时长最多差这么多（再多就是 TV Size 之类的短版）
LOOSE_MIN_LINES = 6            # 退一档拿到的歌词至少这么多行（线上实测配到过一首只有两行词的重名歌）
LOOSE_SAME_LYRICS = 0.4        # 两份歌词有这么大比例的行相同，才算同一首歌
COVERISH_RE = re.compile(r"(?i)cover|カバー|歌ってみた|翻唱|原唱|\blive\b|ライブ")
KATAKANA_ICHI_RE = re.compile(r"(?<=[ァ-ヶー])一(?=[ァ-ヶー])")


def fix_title(title: str) -> str:
    """片假名中间的汉字「一」多半是长音符号「ー」打错了（曲库里有「サ一カスナイト」），按「ー」去找。"""
    return KATAKANA_ICHI_RE.sub("ー", str(title or ""))


def loose_lyric_candidate(track: dict[str, Any], cand_title: str, cand_artist: str, cand_duration_s: float) -> tuple[str, float]:
    """返回 (依据, 时长差)。依据：
    'artist' = 同一位歌手（或歌名里写明的原唱）的同名歌，只是版本不同、时长对不上：歌词带时间轴用，但要告诉用户可能差几秒；
    'title'  = 按纯歌名对上的另一位歌手。写明了翻唱时时长放宽，当原曲歌词用、不跟唱；只写了 (Live) 时仍要时长接近；
    ''       = 不能用。"""
    same_title, _ = title_matches(track.get("title") or "", cand_title)
    if not same_title or version_conflict(track.get("title") or "", cand_title):
        return "", 0.0
    dt, dc = float(track.get("duration") or 0), float(cand_duration_s or 0)
    diff = abs(dt - dc) if (dt > 0 and dc > 0) else 0.0
    if artists_match(track.get("artist") or "", track.get("title") or "", cand_artist, cand_title, include_origin=True):
        return ("artist", diff) if (dt <= 0 or dc <= 0 or diff <= max(dt, dc) * LOOSE_ARTIST_DURATION) else ("", diff)
    base, _, _ = extract_title_info(track.get("title") or "")
    coverish = COVERISH_RE.search(f"{track.get('title') or ''} {track.get('album') or ''}")
    if coverish and len(norm(base)) >= LOOSE_TITLE_MIN and dt > 0 and dc > 0:
        # 写明翻唱的才放宽时长（Cover Live 经常比录音室版长一截）。纯 (Live) 仍用较紧的阈值。
        if _explicit_cover(track):
            if diff <= max(dt, dc) * LOOSE_COVER_DURATION:
                return "title", diff
        elif diff <= dt * LOOSE_TITLE_DURATION:
            return "title", diff
    return "", diff


def _text_overlap(a: list[dict[str, Any]], b: list[dict[str, Any]]) -> float:
    """两份歌词的文字有多像，不管怎么断行：把每份的字连成一串，看较短那份的三字组有多大比例也在另一份里。
    线上实测（2026-11-13，60 首）：同一份词只是断行不同的在 0.79 以上，不相干的两份在 0.1 以下。"""
    def grams(lines: list[dict[str, Any]]) -> set[str]:
        s = "".join(norm(ln.get("text")) for ln in lines)
        return {s[i:i + 3] for i in range(len(s) - 2)}
    ga, gb = grams(a), grams(b)
    return len(ga & gb) / min(len(ga), len(gb)) if min(len(ga), len(gb)) >= 30 else 0.0


SAME_TEXT = 0.6                # 三字组有这么大比例相同，就算同一份词（不管断行）


def _same_lyrics(a: list[dict[str, Any]], b: list[dict[str, Any]], ratio: float | None = None) -> bool:
    """两份歌词是不是同一首歌的（翻唱和原曲的词基本一样；重名的不同歌不一样）。
    先看一字不差的行占多少；各家断行常常不一样（一边一行、另一边拆成两行），行对不上时再看连成一串的文字像不像。"""
    sa = {norm(ln.get("text")) for ln in a if len(norm(ln.get("text"))) >= 4}
    sb = {norm(ln.get("text")) for ln in b if len(norm(ln.get("text"))) >= 4}
    if sa and sb and len(sa & sb) / min(len(sa), len(sb)) >= (LOOSE_SAME_LYRICS if ratio is None else ratio):
        return True
    return _text_overlap(a, b) >= SAME_TEXT


def _line_deltas(ref_lines: list[dict[str, Any]], other_lines: list[dict[str, Any]]) -> list[int]:
    """两份带时间轴的词里一字不差的行，开始时间各差多少毫秒（ref 减 other），从小到大排好。"""
    by_text: dict[str, list[int]] = {}
    for ln in ref_lines:
        if ln.get("t") is not None and len(norm(ln.get("text"))) >= 2:
            by_text.setdefault(norm(ln.get("text")), []).append(int(ln["t"]))
    deltas: list[int] = []
    for ln in other_lines:
        ts = by_text.get(norm(ln.get("text"))) if ln.get("t") is not None else None
        if ts:
            deltas.append(min((x - int(ln["t"]) for x in ts), key=abs))
    deltas.sort()
    return deltas


def _time_shift(ref_lines: list[dict[str, Any]], other_lines: list[dict[str, Any]], *, tol: int = 300, frac: float = 0.8, need: int = 6) -> int | None:
    """两份带时间轴的词整体差多少毫秒（other 加上它就对上 ref）。拿两边一字不差的行比开始时间：
    至少 need 行、其中 frac 以上的差落在中位数前后 tol 毫秒内才算数；差得乱（不是同一个版本）返回 None。"""
    deltas = _line_deltas(ref_lines, other_lines)
    if len(deltas) < need:
        return None
    shift = deltas[len(deltas) // 2]
    close = sum(1 for d in deltas if abs(d - shift) <= tol)
    if abs(shift) > 5000 or close / len(deltas) < frac:
        return None
    return shift


def _time_relation(a_lines: list[dict[str, Any]], b_lines: list[dict[str, Any]]) -> str:
    """两份同样文字的词是不是同一个版本的时间：same（整体对得上）、differ（能比的行够多，但差得乱或整体差 5 秒以上）、
    unknown（一字不差的行不到 4 行，没法比）。"""
    if len(_line_deltas(a_lines, b_lines)) < 4:
        return "unknown"
    return "same" if _time_shift(a_lines, b_lines, tol=1500, frac=0.6, need=4) is not None else "differ"


def _align_to_local(local_lines: list[dict[str, Any]], ext_lines: list[dict[str, Any]], *, tol: int = 300, frac: float = 0.8, need: int = 6) -> list[dict[str, Any]] | None:
    """曲库自带的词有时间轴时，外面那份的时间要和它对得上才用：差得一致就按中位数把外面那份整体挪过去；对不上返回 None。"""
    shift = _time_shift(local_lines, ext_lines, tol=tol, frac=frac, need=need)
    if shift is None:
        return None
    return [ln | {"t": max(0, int(ln["t"]) + shift)} if ln.get("t") is not None else ln for ln in ext_lines]


def _borrow_subs(base_lines: list[dict[str, Any]], sub_lines: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """把另一份词里的译文贴到这一份（带逐字的）上。两份的断行常常不一样（一边一行，另一边拆成两行），
    所以不要求每行都对上：先按一字不差的行算出两份整体差多少（放宽到 1.5 秒内、六成的行一致），
    再把每句译文贴给同样文字的那一行；没有同样文字的，贴给开始时间最近（1.5 秒内）的那一行。算不出整体差多少就返回 None。"""
    shift = _time_shift(base_lines, sub_lines, tol=1500, frac=0.6, need=4)
    if shift is None:
        return None
    out = [dict(ln) for ln in base_lines]
    timed = [(i, int(ln["t"])) for i, ln in enumerate(out) if ln.get("t") is not None]
    for s in sub_lines:
        sub = str(s.get("sub") or "").strip()
        if not sub or s.get("t") is None:
            continue
        at = int(s["t"]) + shift
        key = norm(s.get("text"))
        same = [(abs(t0 - at), i) for i, t0 in timed if not out[i].get("sub") and norm(out[i].get("text")) == key and abs(t0 - at) <= 3000]
        near = same or [(abs(t0 - at), i) for i, t0 in timed if not out[i].get("sub") and abs(t0 - at) <= 1500]
        if near:
            i = min(near)[1]
            if norm(sub) != norm(out[i].get("text")):
                out[i]["sub"] = sub
    return out


def _subs_by_text(base_lines: list[dict[str, Any]], sub_lines: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """两份词的时间对不上（多半是另一个版本）时，只把译文借过来：文字一字不差的行才贴，时间用 base 自己的。
    贴上的不到三成就算了，返回 None。"""
    by: dict[str, str] = {}
    for s in sub_lines:
        sub, key = str(s.get("sub") or "").strip(), norm(s.get("text"))
        if sub and key and key not in by:
            by[key] = sub
    out: list[dict[str, Any]] = []
    got = 0
    for ln in base_lines:
        sub = by.get(norm(ln.get("text")))
        if sub and not ln.get("sub") and norm(sub) != norm(ln.get("text")):
            out.append(ln | {"sub": sub})
            got += 1
        else:
            out.append(ln)
    texty = sum(1 for ln in base_lines if norm(ln.get("text")))
    return out if texty and got / texty >= 0.3 else None


LOCAL_JUNK_LINES = 6            # 曲库自带的词不到这么多行（像样的行），又远比外面那份短：当成标签里的垃圾，不拿它把关


def _script_mix(lines: list[dict[str, Any]], key: str = "text") -> tuple[float, float]:
    """这份词里假名占多少、汉字占多少（只数字母和文字）。"""
    s = "".join(norm(ln.get(key)) for ln in lines)
    if not s:
        return 0.0, 0.0
    kana = sum(1 for ch in s if "\u3040" <= ch <= "\u30ff")
    han = sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff")
    return kana / len(s), han / len(s)


def _local_is_translation(local_lines: list[dict[str, Any]], ext_lines: list[dict[str, Any]]) -> bool:
    """曲库自带的「歌词」其实是中文译文（线上 150 首里见到 5 首）：自带的几乎全是汉字、一个假名都没有，
    而外面严格核对过的那份原文不是中文（日文有假名，英文几乎没有汉字）。"""
    l_kana, l_han = _script_mix(local_lines)
    _, e_han = _script_mix(ext_lines)
    return l_kana < 0.02 and l_han >= 0.6 and e_han < 0.5 and sum(1 for ln in local_lines if len(norm(ln.get("text"))) >= 2) >= LOCAL_JUNK_LINES


def _pair_translation(local_lines: list[dict[str, Any]], ext_lines: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """自带的是带时间轴的译文、外面的是带时间轴的原文：把两份按行配起来，显示成「原文 + 译文」。时间以自带的为准。
    1. 先按时间配：找一个整体时间差，让七成以上的译文行都能在原文里找到开始时间差不到半秒的行（译文的时间轴多半是照着原文打的）。
       配上了就用原文那份（逐字时间也带着）整体挪到自带的时间上，译文用自带的。
    2. 按时间配不上（多半是另一个版本、现场）：看自带的译文和外面那份自己带的译文是不是同一份，一字不差的行就把原文配上去，
       时间仍用自带的，这时不带逐字。配上的不到一半就算了，返回 None。"""
    loc = [(int(ln["t"]), ln) for ln in local_lines if ln.get("t") is not None and norm(ln.get("text"))]
    ext = [(int(ln["t"]), ln) for ln in ext_lines if ln.get("t") is not None]
    if len(loc) < LOCAL_JUNK_LINES or len(ext) < LOCAL_JUNK_LINES:
        return None
    # 所有「原文行 − 译文行」里 5 秒以内的差，按 0.1 秒分桶，最多的那一桶就是整体时间差
    buckets: dict[int, list[int]] = {}
    for lt, _ in loc:
        for et, _ in ext:
            d = et - lt
            if abs(d) <= 5000:
                buckets.setdefault(round(d / 100), []).append(d)
    if buckets:
        top = max(buckets, key=lambda k: sum(len(buckets.get(k + j, [])) for j in (-2, -1, 0, 1, 2)))
        near = sorted(d for j in (-2, -1, 0, 1, 2) for d in buckets.get(top + j, []))
        shift = near[len(near) // 2]                      # 原文比自带的晚这么多毫秒
        used: set[int] = set()
        pairs: dict[int, dict[str, Any]] = {}           # 原文第几行 → 自带的哪一行
        for lt, lln in loc:
            best = min(((abs(et - shift - lt), i) for i, (et, _) in enumerate(ext) if i not in used), default=None)
            if best and best[0] <= 500:
                used.add(best[1])
                pairs[best[1]] = lln
        if len(pairs) / len(loc) >= 0.7:
            out: list[dict[str, Any]] = []
            for i, (et, eln) in enumerate(ext):
                item = eln | {"t": max(0, et - shift)}
                if i in pairs:
                    item["sub"] = str(pairs[i].get("text") or "").strip()
                out.append(item)
            rest = [ln for ln in ext_lines if ln.get("t") is None]
            return out + rest
    by_sub: dict[str, str] = {}
    for _, eln in ext:
        key = norm(eln.get("sub"))
        if key and key not in by_sub and str(eln.get("text") or "").strip():
            by_sub[key] = str(eln["text"]).strip()
    mapped = [({"t": lt, "text": by_sub[norm(lln.get("text"))], "sub": str(lln.get("text") or "").strip()} if norm(lln.get("text")) in by_sub else lln) for lt, lln in loc]
    hit = sum(1 for m in mapped if m.get("sub"))
    return mapped if hit / len(loc) >= 0.5 else None


def upgrade_local_lyrics(local: dict[str, Any], ext: dict[str, Any] | None) -> dict[str, Any] | None:
    """曲库自带了词，外面又聚合出一份：外面那份确实更好、又确实是同一份词时才换，否则返回 None（用自带的）。
    外面那份必须是严格核对过的（没有说明），退一档拿到的不换。分几种情况（阈值按 2026-11-13 线上 60 首实测定）：
    - 自带的只有零星几行（见过只有 1 行的）：当垃圾，用外面的；
    - 不是同一份词：用自带的。例外：自带的其实是中文译文、外面的是原文，就配成「原文 + 译文」（_pair_translation）；
    - 自带的没有时间轴：用外面的；
    - 自带的有时间轴、外面的带逐字或译文：两边同样的行开始时间差得一致，就把外面那份整体挪到自带的时间上用；
      差得乱（多半是另一个版本、另一次录音）：时间还用自带的，只把译文按同样的文字借过来。"""
    if not ext or not ext.get("lines") or not ext.get("synced") or ext.get("note"):
        return None
    l_lines, e_lines = local.get("lines") or [], ext["lines"]
    src = ext.get("source") or "external"
    solid = sum(1 for ln in l_lines if len(norm(ln.get("text"))) >= 4)
    if solid < LOCAL_JUNK_LINES and len(e_lines) >= max(8, 3 * solid):
        return {"synced": True, "lines": e_lines, "source": src}
    if not _same_lyrics(l_lines, e_lines):
        # 文字完全不一样，但自带的其实是中文译文：换成「原文 + 译文」（用户 2026-11-13：「换成原文加译文」）
        if _local_is_translation(l_lines, e_lines):
            if not local.get("synced") or not any(ln.get("t") is not None for ln in l_lines):
                return {"synced": True, "lines": e_lines, "source": src}        # 自带的译文没有时间轴：直接用外面的（它自己带译文就带着）
            paired = _pair_translation(l_lines, e_lines)
            if paired:
                return {"synced": True, "lines": paired, "source": src if any(ln.get("w") for ln in paired) else (local.get("source") or "navidrome")}
        return None
    if not local.get("synced") or not any(ln.get("t") is not None for ln in l_lines):
        return {"synced": True, "lines": e_lines, "source": src}
    if not any(ln.get("w") or ln.get("sub") for ln in e_lines):
        return None
    aligned = _align_to_local(l_lines, e_lines, tol=600, frac=0.7, need=4)      # 行时间是人手打的，本来就有几百毫秒出入
    if aligned:
        return {"synced": True, "lines": aligned, "source": src}
    with_subs = _subs_by_text(l_lines, e_lines)
    return {"synced": True, "lines": with_subs, "source": local.get("source") or "navidrome"} if with_subs else None


def _artist_set(raw: str) -> set[str]:
    return {canonical_artist(a) for a in split_artists(raw) if norm(a)}


def lyric_queries(track: dict[str, Any]) -> list[str]:
    title = re.sub(r"\s+", " ", str(track.get("title") or "").strip())
    if not title:
        return []
    base, feats, origins = extract_title_info(title)
    artists = split_artists(track.get("artist") or "") + feats
    queries: list[str] = []
    # 翻唱先按剥掉 Cover / Live 的纯歌名去找原曲，再回退去搜带后缀的完整标题
    for sp in dict.fromkeys([base, title] if base else [title]):
        if not sp:
            continue
        for a in artists[:2]:
            queries.append(f"{sp} {a}")
            for alias in artist_aliases_for(a)[:1]:
                queries.append(f"{sp} {alias}")
        for orig in origins[:2]:
            queries.append(f"{sp} {orig}")
        queries.append(sp)
    return list(dict.fromkeys(q.strip() for q in queries if q.strip()))[:6]


def _merge_translations(lines: list[dict[str, Any]], trans_lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    timed_trans = [x for x in trans_lines if x.get("t") is not None and (x.get("text") or "").strip()]
    if not timed_trans:
        return lines
    out: list[dict[str, Any]] = []
    for ln in lines:
        t = ln.get("t")
        item = {"t": t, "text": ln.get("text") or ""} | {k: ln[k] for k in ("d", "w") if k in ln}
        if t is not None:
            nearest = min(timed_trans, key=lambda x: abs(int(x["t"]) - int(t)))
            if abs(int(nearest["t"]) - int(t)) <= 500:
                sub = str(nearest["text"]).strip()
                if sub and norm(sub) != norm(item["text"]) and sub not in ("//", "/"):
                    item["sub"] = sub
        out.append(item)
    return out


def _is_meaningful_lyrics(lines: list[dict[str, Any]]) -> bool:
    texts = [str(ln.get("text") or "").strip() for ln in lines if str(ln.get("text") or "").strip()]
    return bool(texts) and any(norm(t) not in PURE_MUSIC_TEXTS for t in texts)


def parse_yrc_text(raw: str) -> dict[str, Any] | None:
    """解析网易云 YRC 逐字时间轴（绝对毫秒）。每行除了开始时间，还留下这一行唱多久（d）和逐字时间
    （w：[[相对这一行开头的毫秒, 这个字唱多久, 字], ...]），界面按真实的逐字时间跟唱。"""
    if not raw or len(raw) > 200_000:
        return None
    lines: list[dict[str, Any]] = []
    for row in raw.splitlines():
        s = row.strip()
        if not s or s.startswith("{"):
            continue
        m = YRC_LINE_RE.match(s)
        if not m:
            continue
        start = int(m.group(1))
        body = m.group(3)
        markers = list(YRC_WORD_RE.finditer(body))
        words: list[list[Any]] = []
        if markers:
            parts: list[str] = []
            for idx, mk in enumerate(markers):
                end_pos = markers[idx + 1].start() if idx + 1 < len(markers) else len(body)
                piece = body[mk.end() : end_pos]
                parts.append(piece)
                if piece:
                    words.append([max(0, int(mk.group(1)) - start), max(0, int(mk.group(2))), piece])
            text = "".join(parts).strip()
        else:
            text = YRC_WORD_RE.sub("", body).strip()
        if text and not music.LRC_META_RE.match(f"[{text}]"):
            item: dict[str, Any] = {"t": start, "text": text}
            # 逐字时间只在拼回去和整行一字不差时才留（否则界面上字和时间对不上）
            if 1 < len(words) <= MAX_WORDS_PER_LINE and "".join(w[2] for w in words).strip() == text:
                words[0][2] = words[0][2].lstrip()
                words[-1][2] = words[-1][2].rstrip()
                item["d"] = max(0, int(m.group(2)))
                item["w"] = words
            lines.append(item)
    if len(lines) < 2:
        return None
    lines.sort(key=lambda x: int(x["t"]))
    return {"synced": True, "lines": lines}


def parse_netease_lyrics(payload: dict[str, Any]) -> dict[str, Any] | None:
    """解析网易云 /api/song/lyric 或同机 /cloud-lyrics 返回的 JSON（支持 YRC、LRC 与对照译文）。"""
    if not isinstance(payload, dict) or payload.get("nolyric") or payload.get("pureMusic"):
        return None
    raw_lyric = lambda k: str((payload.get(k) or {}).get("lyric") or "") if isinstance(payload.get(k), dict) else ""
    parsed = parse_yrc_text(raw_lyric("yrc"))
    used_yrc = parsed is not None
    if parsed is None:
        lrc_txt = raw_lyric("lrc")
        if not lrc_txt.strip():
            return None
        parsed = music.parse_lrc_text([lrc_txt])
    if not _is_meaningful_lyrics(parsed["lines"]):
        return None
    if parsed["synced"]:
        for tkey in (("ytlrc", "tlyric") if used_yrc else ("tlyric", "ytlrc")):
            tr_raw = raw_lyric(tkey)
            if tr_raw.strip():
                tr_parsed = music.parse_lrc_text([tr_raw])
                if tr_parsed["synced"] and tr_parsed["lines"]:
                    parsed = {"synced": True, "lines": _merge_translations(parsed["lines"], tr_parsed["lines"])}
                    break
    return parsed


def _lyric_quality(doc: dict[str, Any] | None, artist_rank: int = 0) -> tuple[int, int, int, int, int]:
    if not doc or not doc.get("lines"):
        return (-1, 0, 0, 0)
    has_sub = 1 if any(ln.get("sub") for ln in doc["lines"]) else 0
    has_words = 1 if any(ln.get("w") for ln in doc["lines"]) else 0
    return (1 if doc.get("synced") else 0, artist_rank, has_sub, has_words, min(len(doc["lines"]), 200))


def _line_words(text: str, start: int, raw_words: Any) -> list[list[Any]] | None:
    """歌词网关给的逐字时间（每个字有绝对的起止毫秒）转成行里的 w：[[相对行首的毫秒, 唱多久, 字], ...]。
    网关的字里常常不带词与词之间的空格（「夕立 あぁ」给的是「夕立」「あぁ」）：按整行的文字把空格补到前一个字后面。
    字和整行对不上（多了、少了、顺序不对）就不要，返回 None。"""
    if not isinstance(raw_words, list) or len(raw_words) > 400:
        return None
    out: list[list[Any]] = []
    pos = 0
    for w in raw_words:
        if not isinstance(w, dict):
            return None
        core = str(w.get("text") or "").strip()
        if not core:
            continue
        i = text.find(core, pos)
        if i < 0 or text[pos:i].strip():
            return None
        if i > pos and out:
            out[-1][2] += text[pos:i]
        try:
            ws, we = int(w["startMilliseconds"]), int(w["endMilliseconds"])
        except (KeyError, TypeError, ValueError):
            return None
        out.append([max(0, ws - start), max(0, we - ws), core])
        pos = i + len(core)
    if text[pos:].strip() or not 1 < len(out) <= MAX_WORDS_PER_LINE:
        return None
    return out


def _nd_line(ln: dict[str, Any], timed: bool) -> dict[str, Any]:
    text = str(ln.get("text") or "").strip()
    if not timed or ln.get("startMilliseconds") is None:
        return {"t": None, "text": text}
    start = int(ln["startMilliseconds"])
    item: dict[str, Any] = {"t": start, "text": text}
    words = _line_words(text, start, ln.get("words")) if ln.get("words") else None
    if words:
        end = ln.get("endMilliseconds")
        item["d"] = max(0, int(end) - start) if end is not None else words[-1][0] + words[-1][1]
        item["w"] = words
    return item


def _has_words(doc: dict[str, Any] | None) -> bool:
    return bool(doc) and any(ln.get("w") for ln in doc.get("lines") or [])


# 手写（助手或用户）且至少一行 text 有正文。译文、逐字不算；删成空白的手写行不算非空。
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


def _handwritten_doc(docs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """候选里的非空手写词（助手或用户写入，任意语言均优先保护）。"""
    for doc in docs:
        if not isinstance(doc, dict) or doc.get("source") not in ("nijika", "user"):
            continue
        lines = doc.get("lines") or []
        if any(isinstance(ln, dict) and str(ln.get("text") or "").strip() for ln in lines):
            return doc
    return None


def _coverage(doc: dict[str, Any], key: str) -> float:
    """这份词里多大比例的行带逐字时间（key="w"）或译文（key="sub"）。"""
    lines = [ln for ln in doc.get("lines") or [] if str(ln.get("text") or "").strip()]
    return sum(1 for ln in lines if ln.get(key)) / len(lines) if lines else 0.0


def combine_words_and_subs(best: dict[str, Any], docs: list[dict[str, Any]]) -> dict[str, Any]:
    """聚合择优。手写词（source in nijika/user 且非空）一律优先保留，不被自动来源盖掉。"""
    chosen = _handwritten_doc([best, *docs])
    if chosen is not None:
        return chosen
    if not best.get("synced") or best.get("basis"):
        return best
    pool = [best] + [d for d in docs if d is not best and d.get("source") != "nijika" and d.get("synced") and not d.get("basis")
                     and _same_lyrics(best["lines"], d["lines"])
                     and _time_relation(best["lines"], d["lines"]) != "differ"]       # 时间和 best 明显对不上的是另一个版本：不拿来做底，也不借它的译文
    base = max(pool, key=lambda d: (round(_coverage(d, "w"), 2), d is best))
    if _coverage(base, "w") < 0.3:
        base = best                                   # 零星几行有逐字不算数，还是用最靠得住的那份
    lines = base["lines"]
    if _coverage(base, "sub") < 0.3:
        donors = sorted((d for d in pool if d is not base and _coverage(d, "sub") >= 0.3), key=lambda d: _coverage(d, "sub"), reverse=True)
        for donor in donors:
            borrowed = _borrow_subs(base["lines"], donor["lines"])
            if borrowed is not None:
                lines = borrowed
                break
    if base is best and lines is best["lines"]:
        return best
    return {"synced": True, "lines": lines, "source": base.get("source") or "external"}


async def _fetch_nd_lyrics(http: httpx.AsyncClient, url: str, token: str, track: dict[str, Any], *, source: str = "nd-lyrics", timeout: float = 12.0) -> tuple[dict[str, Any] | None, int, bool]:
    """自家的歌词网关（协议 bilimusic-lddc-lyrics-v1）：cloud_server 同机的 Apple Music 网关（source="nd-lyrics"）和
    workstation_3 上的 LDDC 聚合服务（source="lddc"，一次给 QQ、酷狗、网易几家的候选）都说这个协议。
    过了门禁的候选都交出去：最好的一份是返回值，其余的挂在它的 "alts" 上，由 resolve_lyrics 放在一起择优。"""
    endpoint = url.rstrip("/") + "/v1/lyrics/resolve"
    base, feats, origins = extract_title_info(track.get("title") or "")
    names = split_artists(track.get("artist") or "") + feats
    all_names = list(dict.fromkeys(names + [al for n in names for al in artist_aliases_for(n)] + origins))[:8]
    dur_ms = int(round(float(track.get("duration") or 0) * 1000))
    raw_title = str(track.get("title") or "")
    body: dict[str, Any] = {
        "schema": "bilimusic-lddc-lyrics-v1",
        "requestID": f"nd:{track.get('id') or ''}",
        "title": base or raw_title,
        "artists": all_names,
        "aliases": [raw_title] if raw_title and raw_title != (base or raw_title) else [],
        "album": track.get("album") or "",
        "requireDurationMatch": False,
        "maxCandidates": 8,
        "manualSelection": False,
    }
    if 1000 <= dur_ms <= 7_200_000:
        body["durationMilliseconds"] = dur_ms
        body["requireDurationMatch"] = True         # 不知道时长还要求核对时长，网关会直接拒掉（422）
    try:
        r = await http.post(endpoint, json=body, headers={"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT}, timeout=timeout)
        if r.status_code != 200:
            return None, 0, True
        env = r.json()
    except (httpx.HTTPError, ValueError):
        return None, 0, True
    if env.get("schema") != "bilimusic-lddc-lyrics-v1":
        return None, 0, False
    scored: list[tuple[tuple[int, int, int, float], dict[str, Any]]] = []
    spares: list[dict[str, Any]] = []
    # 标明翻唱、且就是演唱者自己的那条：严格核对通过的留在主池，和别的严格命中同一档。
    # 严格核对没过的才标 basis=self；没有更合适的结果时才用，不压过只凭歌名对上的原曲。
    self_rows: list[tuple[tuple[int, int, int, float], dict[str, Any]]] = []
    for c in env.get("candidates") or []:
        if not isinstance(c, dict):
            continue
        cand_title = str(c.get("title") or "")
        cand_artist = str(c.get("artist") or "")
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
        if _is_self_performance(track, cand_title, cand_artist):
            ok_self, score_self = compatible_lyric_candidate(track, cand_title, cand_artist, cand_dur, synced=timed)
            if ok_self:
                scored.append((score_self, {
                    "synced": timed, "lines": lines, "source": source, "rank": score_self[0],
                    "match_title": cand_title, "match_artist": cand_artist,
                }))
                continue
            basis, diff = loose_lyric_candidate(track, cand_title, cand_artist, cand_dur)
            if basis and len(lines) >= LOOSE_MIN_LINES:
                self_rows.append(((-1, 0, 0, -abs(diff)), {
                    "synced": timed, "lines": lines, "source": source, "rank": 0,
                    "basis": "self", "match_title": cand_title, "match_artist": cand_artist,
                }))
            continue
        ok, score = compatible_lyric_candidate(track, cand_title, cand_artist, cand_dur, synced=timed)
        if not ok:
            # 歌名、歌手没对上（Apple Music 常给罗马字歌名：「満ちてゆく」写成 Michi Teyu Ku），但时长一致、带逐字时间：
            # 先留着（标成待核对），回头拿它的歌词和别的来源严格核对过的那份比，是同一份词才用（resolve_lyrics 里）
            track_dur = float(track.get("duration") or 0)
            if len(spares) < 3 and c.get("timingKind") == "word" and track_dur > 0 and abs(cand_dur - track_dur) <= 2.5 and any(ln.get("w") for ln in lines):
                spares.append({"synced": True, "lines": lines, "source": source, "unverified": True, "rank": 0})
            continue
        scored.append((score, {
            "synced": timed, "lines": lines, "source": source, "rank": score[0],
            "match_title": cand_title, "match_artist": cand_artist,
        }))
    # 聚合服务后面是三家，常有一家出错（2026-11-13 实测 tencent 每次都报错）：三家都坏了才算这次出错。
    # 不然「没找到」会被当成「出错」，每两分钟就重查一次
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


def _loose_result(parsed: dict[str, Any], basis: str, artist: str, name: str, source: str) -> dict[str, Any]:
    """退一档的歌词。artist：同一位歌手的另一个版本，保留时间轴。title：按纯歌名找到的原曲，不跟唱。"""
    if basis == "artist":
        return parsed | {
            "source": source,
            "basis": "artist",
            "match_title": name,
            "match_artist": artist,
            "note": "这是同一首歌另一个版本的歌词，时间可能差几秒，可以用提前、延后对一下",
        }
    lines = [{"t": None, "text": ln.get("text") or ""} | ({"sub": ln["sub"]} if ln.get("sub") else {}) for ln in parsed["lines"]]
    return {
        "synced": False,
        "lines": lines,
        "source": source,
        "basis": "title",
        "match_title": name,
        "match_artist": artist,
        "note": f"按歌名找到的歌词（来自 {artist}《{name}》），这一版是翻唱或现场，不跟唱",
    }


def _rank_key(_track: dict[str, Any], doc: dict[str, Any] | None, rank: int) -> tuple[int, ...]:
    """主干（origin/main）：没有 basis 的严格命中永远排在退一档前面。
    翻唱也不把只凭歌名的结果抬到严格命中同一档。演唱者自己的兜底（basis=self）再低一档，
    只有没有更合适的结果时才用。纯 (Live) 不在这里特殊处理。"""
    if not doc or not doc.get("lines"):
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


async def _fetch_netease_lyrics(http: httpx.AsyncClient, track: dict[str, Any], online: Any = None) -> tuple[dict[str, Any] | None, int, bool]:
    failed = False
    tried_ids: set[str] = set()
    best_doc: dict[str, Any] | None = None
    best_rank = 0
    raw_tid = str(track.get("id") or "")
    if raw_tid.startswith("online:netease:"):
        ne_direct = raw_tid.split(":", 2)[-1]
        if ne_direct.isdigit():
            tried_ids.add(ne_direct)
            payload, err = await _netease_payload(http, ne_direct, online)
            failed = failed or err
            parsed = parse_netease_lyrics(payload) if payload else None
            if parsed:
                doc = parsed | {"source": "netease", "match_title": str(track.get("title") or ""), "match_artist": str(track.get("artist") or "")}
                if doc.get("synced"):
                    return doc, 2, failed
                best_doc, best_rank = doc, 2
    loose: dict[str, tuple[int, int, str, str]] = {}        # 歌曲编号 → (依据的优先级, 搜索结果里的名次, 歌名, 歌手)
    titled: dict[str, str] = {}                             # 歌名对得上的全部候选 → 歌手（判断是不是重名的不同歌用）
    self_loose: dict[str, tuple[int, str, str]] = {}        # 严格核对没过的翻唱自己 → (名次, 歌名, 歌手)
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
        eligible: list[tuple[tuple[int, int, int, float], str, str, str]] = []
        for s in songs:
            if not isinstance(s, dict):
                continue
            sid = str(s.get("id") or "")
            if not sid.isdigit() or sid in tried_ids:
                continue
            ar = s.get("ar") or s.get("artists") or []
            artist = " / ".join(str(a.get("name") or "") for a in ar if isinstance(a, dict) and a.get("name"))
            name = str(s.get("name") or "")
            dur_s = float(s.get("dt") or s.get("duration") or 0) / 1000.0
            # 标明翻唱且是演唱者自己：严格核对通过的进主池。没通过的先记下，
            # 别的结果都没有时才当兜底，不拿来压过只凭歌名对上的原曲。
            if _is_self_performance(track, name, artist):
                ok_self, score_self = compatible_lyric_candidate(track, name, artist, dur_s, synced=True)
                if ok_self:
                    eligible.append((score_self, sid, name, artist))
                elif sid not in self_loose:
                    basis, _diff = loose_lyric_candidate(track, name, artist, dur_s)
                    if basis:
                        self_loose[sid] = (len(self_loose), name, artist)
                continue
            ok, score = compatible_lyric_candidate(track, name, artist, dur_s, synced=True)
            if ok:
                eligible.append((score, sid, name, artist))
            elif sid not in titled:
                if title_matches(track.get("title") or "", name)[0] and not version_conflict(track.get("title") or "", name):
                    titled[sid] = artist
                basis, _diff = loose_lyric_candidate(track, name, artist, dur_s)
                if basis:
                    loose[sid] = (0 if basis == "artist" else 1, len(loose), name, artist)   # 搜索里排前面的多半是原曲
        eligible.sort(key=lambda x: x[0], reverse=True)
        for score, sid, name, artist in eligible[:4]:
            tried_ids.add(sid)
            payload, err = await _netease_payload(http, sid, online)
            failed = failed or err
            if not payload:
                continue
            parsed = parse_netease_lyrics(payload)
            if not parsed:
                continue
            doc = parsed | {"source": "netease", "match_title": name, "match_artist": artist}
            if _lyric_quality(doc, score[0]) > _lyric_quality(best_doc, best_rank):
                best_doc, best_rank = doc, score[0]
            if best_doc and best_doc.get("synced") and best_rank >= 2:
                return best_doc, best_rank, failed
    if best_doc is None:
        # 严格核对一首都没过：退一档。同一位歌手的另一个版本优先，其次是只凭歌名认的（主干顺序）。
        got: dict[str, dict[str, Any] | None] = {}

        async def lyrics_of(sid: str) -> dict[str, Any] | None:
            nonlocal failed
            if sid not in got:
                payload, err = await _netease_payload(http, sid, online)
                failed = failed or err
                got[sid] = parse_netease_lyrics(payload) if payload else None
            return got[sid]

        for sid, (prio, _n, name, artist) in sorted(loose.items(), key=lambda kv: kv[1][:2])[:3]:
            parsed = await lyrics_of(sid)
            if not parsed or len(parsed["lines"]) < LOOSE_MIN_LINES:
                continue
            if prio == 0:
                return _loose_result(parsed, "artist", artist, name, "netease"), 0, failed
            # 只凭歌名：别的歌手也有同名歌时，两边的词得基本一样（同一首歌的不同翻唱）；不一样就是重名的不同歌，不敢用。
            mine = _artist_set(artist)
            others = [s for s, a in titled.items() if s != sid and not (_artist_set(a) & mine)][:2]
            verdicts = [_same_lyrics(parsed["lines"], o["lines"]) for o in [await lyrics_of(s) for s in others] if o]
            if verdicts and not all(verdicts):
                break
            return _loose_result(parsed, "title", artist, name, "netease"), 0, failed
        for sid, (_n, name, artist) in sorted(self_loose.items(), key=lambda kv: kv[1][0])[:2]:
            parsed = await lyrics_of(sid)
            if parsed and len(parsed["lines"]) >= LOOSE_MIN_LINES:
                return parsed | {"source": "netease", "basis": "self", "match_title": name, "match_artist": artist}, 0, failed
    return best_doc, best_rank, failed


async def _fetch_lrclib_lyrics(http: httpx.AsyncClient, track: dict[str, Any]) -> tuple[dict[str, Any] | None, int, bool]:
    failed = False
    best_doc: dict[str, Any] | None = None
    best_rank = 0
    best_score: tuple[int, int, int, float] = (-1, 0, 0, -9999.0)
    loose_rows: list[tuple[int, int, str, dict[str, Any], str, str]] = []
    titled: list[tuple[str, dict[str, Any]]] = []
    self_rows: list[tuple[float, dict[str, Any], str, str]] = []   # 严格核对没过的翻唱自己 → (时长差, 歌词, 歌名, 歌手)
    for q in lyric_queries(track)[:3]:
        try:
            r = await http.get("https://lrclib.net/api/search", params={"q": q}, headers={"User-Agent": USER_AGENT}, timeout=8.0)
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
            dur = float(c.get("duration") or 0)
            if _is_self_performance(track, name, artist):
                ok_self, score_self = compatible_lyric_candidate(track, name, artist, dur, synced=bool(parsed["synced"]))
                if ok_self:
                    doc = parsed | {"source": "lrclib", "match_title": name, "match_artist": artist}
                    if _lyric_quality(doc, score_self[0]) > _lyric_quality(best_doc, best_rank) or (
                        _lyric_quality(doc, score_self[0]) == _lyric_quality(best_doc, best_rank) and score_self > best_score
                    ):
                        best_doc, best_rank, best_score = doc, score_self[0], score_self
                    continue
                basis, diff = loose_lyric_candidate(track, name, artist, dur)
                if basis and len(parsed["lines"]) >= LOOSE_MIN_LINES:
                    self_rows.append((abs(diff), parsed, name, artist))
                continue
            ok, score = compatible_lyric_candidate(track, name, artist, dur, synced=bool(parsed["synced"]))
            if ok:
                doc = parsed | {"source": "lrclib", "match_title": name, "match_artist": artist}
                if _lyric_quality(doc, score[0]) > _lyric_quality(best_doc, best_rank) or (
                    _lyric_quality(doc, score[0]) == _lyric_quality(best_doc, best_rank) and score > best_score
                ):
                    best_doc, best_rank, best_score = doc, score[0], score
                continue
            if title_matches(track.get("title") or "", name)[0] and not version_conflict(track.get("title") or "", name):
                titled.append((artist, parsed))
            basis, _diff = loose_lyric_candidate(track, name, artist, dur)
            if basis and len(parsed["lines"]) >= LOOSE_MIN_LINES:
                loose_rows.append((0 if basis == "artist" else 1, len(loose_rows), basis, parsed, name, artist))
        if best_doc and best_doc.get("synced") and best_rank >= 2:
            break
    if best_doc:
        return best_doc, best_rank, failed
    ordered = sorted(loose_rows, key=lambda row: (row[0], row[1]))
    for _prio, _n, basis, parsed, name, artist in ordered[:3]:
        if basis == "artist":
            return _loose_result(parsed, "artist", artist, name, "lrclib"), 0, failed
        mine = _artist_set(artist)
        others = [p for a, p in titled if p is not parsed and not (_artist_set(a) & mine)][:2]
        verdicts = [_same_lyrics(parsed["lines"], o["lines"]) for o in others]
        if verdicts and not all(verdicts):
            break
        return _loose_result(parsed, "title", artist, name, "lrclib"), 0, failed
    if self_rows:
        _diff, parsed, name, artist = min(self_rows, key=lambda row: row[0])
        return parsed | {"source": "lrclib", "basis": "self", "match_title": name, "match_artist": artist}, 0, failed
    return None, 0, failed


def _cached_lyric_payload(cached: Any) -> dict[str, Any]:
    lines = cached["lines"] if isinstance(cached["lines"], list) else []
    out = {"synced": bool(cached["synced"]), "lines": lines, "source": cached["source"] or "cache"}
    if cached["note"]:
        out["note"] = cached["note"]
    return out


def _nijika_lines(cached: Any) -> list[dict[str, Any]] | None:
    """手写词的行：助手写的（nijika）和用户自己从候选里选的（user）。"""
    if not cached or cached["source"] not in MANUAL_SOURCES:
        return None
    lines = cached["lines"] if isinstance(cached["lines"], list) else []
    return lines or None


def _present_untimed(payload: dict[str, Any]) -> dict[str, Any]:
    """不到两行有开始时间：按纯文本交出去，去掉逐字和行时长，不补一条假时间轴。"""
    lines = payload.get("lines") or []
    timed = 0
    for ln in lines:
        t = ln.get("t") if isinstance(ln, dict) else None
        if isinstance(t, (int, float)) and not isinstance(t, bool):
            timed += 1
    if timed >= 2:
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
    """助手或用户手写/选定的非空歌词（不限语言）。有内容就用，过期也不交回自动择优。"""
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


# 自动写回不能盖掉还有内容的日文手写词。有内容的自动结果可以换掉罗马音手写词，以及已经删空的手写行。
# 日文与否用 _lyric_body_is_japanese 同一组码位，写进这条 UPDATE 的 WHERE，避免查完再写的空档把日文盖掉。
# 空结果另算：非空的手写词（含罗马音）也在同一条 WHERE 里，不在写入前先读。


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
    用户自己挑的、助手写的词不经核对（2026-11-16 用户选「自动换」：没亲自挑过的歌，AI 判出显示的是别的歌的词就自动换掉）。"""
    return await _resolve_lyrics_impl(
        pool, client, song_id, settings=settings, online=online, media_transport=media_transport,
        external_enabled=external_enabled, force=force, recheck=recheck, trace=trace, checker=checker, want_check=want_check,
    )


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
        if await conn.fetchval("SELECT 1 FROM music_lyrics_hidden WHERE song_id=$1", sid):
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
    # 曲库那份判成译文（真是这首的中文翻译）不算错：照 「换成原文加译文」去配，配不上就用外面的原文。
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

    def check_due(res: dict[str, Any], cands_key: str | None = None) -> dict[str, Any]:
        """这首还没核对过（或这次的候选和核对过的不一样）：返回里标 checking，调用方在后台带模型再查一遍。"""
        if not want_check or checker is not None or collect is not None or not viewer.writes_allowed() or _CHECK_RETRY_AT.get(sid, now_utc) > now_utc:
            return res
        if stored_check is not None and (cands_key is None or stored_check.get("cands_key") == cands_key):
            return res
        return dict(res) | {"checking": True}

    upgrade_from: dict[str, Any] | None = None       # 旧格式的同步歌词：重查一次补逐字时间；查不到更好的就原样留着
    # 手写行即使是空的（刚删掉）也不当自动缓存用，好让下一次立刻重选，不用等过期。
    if cached and cached["source"] not in MANUAL_SOURCES and cached["expires_at"] > now_utc and not recheck:
        lines = cached["lines"] if isinstance(cached["lines"], list) else []
        hit = {"synced": bool(cached["synced"]), "lines": lines, "source": cached["source"] or "cache"} | ({"note": cached["note"]} if cached["note"] else {})
        stale_fmt = external_enabled and int(cached["fmt"] or 1) < LYRICS_FMT and _UPGRADE_RETRY_AT.get(sid, now_utc) <= now_utc
        if stale_fmt:
            upgrade_from = hit
        # force（再找一次）只重查没找到的和退一档拿到的（带说明的）；严格对上的不动
        elif not force or (lines and not cached["note"]):
            if trace is not None:
                trace["cached"] = True
            return check_due(final(hit))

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
        song = song | {"title": fix_title(song.get("title") or "")}
        if song_override:
            song = song | {k: v for k, v in song_override.items() if v}
        else:
            # 视频标题（「【歌ってみた】… by 花譜」）先洗成干净的歌名再去找词；洗不出来就照原样（music_title_clean.py）
            try:
                cleaned = await title_clean.resolve(pool, song.get("title") or "", song.get("artist") or "", checker)
            except Exception:
                cleaned = title_clean.rule_clean(song.get("title") or "", song.get("artist") or "")
            if cleaned:
                song = song | {"title": title_clean.search_title(cleaned)}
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
                if not doc or doc.get("unverified") or doc.get("basis"):
                    continue
                if doc.get("synced") and len(doc.get("lines") or []) >= 2 and rank >= 1:
                    return True
            return False

        async def fetch_round(
            s: dict[str, Any], *, race: bool = False,
        ) -> tuple[list[tuple[dict[str, Any], int]], bool, list[asyncio.Task[Any]], httpx.AsyncClient | None]:
            """按这首歌（或模型建议的歌名歌手）去各来源查一轮：返回 (找到的每一份词和它的歌手对得多准, 有没有来源出错, 仍在飞的慢源任务, 未关闭的 http)。"""
            http = httpx.AsyncClient(transport=media_transport, follow_redirects=False, trust_env=False)
            tasks: list[asyncio.Task[tuple[dict[str, Any] | None, int, bool]]] = []
            lyr_url = str(getattr(settings, "music_lyrics_url", "") or "").strip()
            lyr_tok_obj = getattr(settings, "music_lyrics_token", None)
            lyr_tok = lyr_tok_obj.get_secret_value().strip() if lyr_tok_obj else ""
            if lyr_url and lyr_tok:
                tasks.append(asyncio.create_task(timed("nd-lyrics", _fetch_nd_lyrics(http, lyr_url, lyr_tok, s))))
            lddc_url = str(getattr(settings, "music_lddc_url", "") or "").strip()
            lddc_tok_obj = getattr(settings, "music_lddc_token", None)
            lddc_tok = lddc_tok_obj.get_secret_value().strip() if lddc_tok_obj else ""
            if lddc_url and lddc_tok:        # 它自己要去问三家，慢一些：多等一会儿
                tasks.append(asyncio.create_task(timed("lddc", _fetch_nd_lyrics(http, lddc_url, lddc_tok, s, source="lddc", timeout=20.0))))
            tasks.append(asyncio.create_task(timed("netease", _fetch_netease_lyrics(http, s, online=online))))
            tasks.append(asyncio.create_task(timed("lrclib", _fetch_lrclib_lyrics(http, s))))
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
            和原来那批文字一样的不重复放进来。时长仍按这首歌的。"""
            out: list[tuple[dict[str, Any], int]] = []
            for q in queries[: lyrics_check.SEARCH_MAX]:
                rows, _failed, _tail, _http = await fetch_round(song | {k: v for k, v in q.items() if k in ("title", "artist") and v}, race=False)
                for doc, rank in verified(rows, []):
                    doc["searched"] = f"{q.get('title') or ''} {q.get('artist') or ''}".strip()
                    out.append((doc, rank))
            return out

        def verified(rows: list[tuple[dict[str, Any], int]], strict_extra: list[dict[str, Any]]) -> list[tuple[dict[str, Any], int]]:
            """「待核对」的（歌名没对上、只凭时长留下的网关候选）：和某一份严格核对过的词有一半以上的行相同才算数，否则丢掉。"""
            strict = [d for d, _ in rows if not d.get("unverified") and not d.get("basis")] + strict_extra
            out: list[tuple[dict[str, Any], int]] = []
            for doc, rank in rows:
                if doc.get("unverified"):
                    if not any(_same_lyrics(x["lines"], doc["lines"], 0.5) for x in strict):
                        continue
                    doc.pop("unverified", None)
                out.append((doc, rank))
            return out

        local_list = [local_doc] if local_doc is not None else []
        should_race = collect is None and checker is None and trace is None
        ranked, any_failed, tail_tasks, tail_http = await fetch_round(song, race=should_race)
        usable = verified(ranked, local_list)

        # ---- 模型核对（music_lyrics_check.py）：判每一份是不是这首歌的原文，一份都不对时按它给的歌名歌手再查一轮 ----
        groups = lyrics_check.group_docs([d for d, _ in usable] + local_list, _same_lyrics)
        cands_key = lyrics_check.candidates_key(groups) if groups else ""
        verdict = stored_check if (stored_check is not None and stored_check.get("cands_key") == cands_key) else None
        verdict_reused = verdict is not None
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
                if viewer.writes_allowed():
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
                if _same_lyrics(a["lines"], b["lines"]) and _time_relation(a["lines"], b["lines"]) == "same":
                    backed[id(a)] = backed.get(id(a), 0) + 1
                    backed[id(b)] = backed.get(id(b), 0) + 1

        def key(d: dict[str, Any] | None, r: int) -> tuple[int, ...]:
            # 模型推荐的那组排最前（判断出自模型）；其余照原来的：严格核对过的排在退一档（带 basis）前面，然后是时间轴、歌手、被几家印证。
            # 翻唱自己的兜底（basis=self）再靠后，没有更合适的结果时才用。
            q = _lyric_quality(d, r)
            tier = _rank_key(song, d, r)[0]
            picked = 1 if (d is not None and verdict is not None and _judged(verdict, d)[1]) else 0
            return (picked, tier) + q[:2] + (min(backed.get(id(d), 0), 3),) + q[2:]

        best_doc: dict[str, Any] | None = None
        best_rank = 0
        for doc, rank in usable:
            if doc and doc.get("lines") and key(doc, rank) > key(best_doc, best_rank):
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
                            if _same_lyrics(a["lines"], b["lines"]) and _time_relation(a["lines"], b["lines"]) == "same":
                                t_backed[id(a)] = t_backed.get(id(a), 0) + 1
                                t_backed[id(b)] = t_backed.get(id(b), 0) + 1

                    def t_key(d: dict[str, Any] | None, r: int) -> tuple[int, ...]:
                        q = _lyric_quality(d, r)
                        tier = _rank_key(song, d, r)[0]
                        picked = 1 if (d is not None and seed_verdict is not None and _judged(seed_verdict, d)[1]) else 0
                        return (picked, tier) + q[:2] + (min(t_backed.get(id(d), 0), 3),) + q[2:]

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
                except Exception:  # noqa: BLE001 — 后台补优失败不影响已返回给前端的歌词
                    return

            bg = asyncio.create_task(_finish_tail())
            _LYRIC_BG_TASKS.add(bg)
            bg.add_done_callback(_LYRIC_BG_TASKS.discard)

        if upgrade_from is not None and not (best_doc and best_doc.get("lines") and best_doc.get("synced") and not best_doc.get("basis")):
            # 重查没拿到同样靠得住的同步歌词：原来的不动。外面出错就过会儿再试，否则记成新格式不再查。
            # 查询期间写上的手写词不动它的 fmt，也不把旧的自动词交回去。
            manual_now = await _read_manual_lyrics(pool, sid)
            if manual_now is None and not any_failed and viewer.writes_allowed():
                async with pool.acquire() as conn:
                    await conn.execute(
                        "UPDATE music_lyrics_cache SET fmt=$2 WHERE song_id=$1 AND COALESCE(source, '') NOT IN ('nijika', 'user')",
                        sid, LYRICS_FMT,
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
            if removed:
                out["note"] = CHECK_NONE_NOTE          # 找到过词，但模型判它们都不是这首歌的
            source_tag = "error" if any_failed else "miss"
            # 空结果不写掉非空手写词。先读再写的话，中间新写入的罗马音只会被日文条件放过。
            await _save_auto_lyrics(pool, sid, out, source_tag, now_write, ttl)
            _spawn_tail_finish(None, 0)
            return check_due(await finish(out), cands_key)

        await _save_auto_lyrics(pool, sid, out, source_tag, now_write, ttl)
        _spawn_tail_finish(best_doc, best_rank)
        return check_due(await finish(out), cands_key)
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


async def set_lyrics_hidden(pool: asyncpg.Pool, song_id: str, hidden: bool) -> dict[str, Any]:
    """可恢复地移除这首的歌词显示；保留原词，也不让自动搜索重新填回。"""
    sid = music.check_song_id(song_id)
    async with pool.acquire() as conn:
        if hidden:
            await conn.execute("INSERT INTO music_lyrics_hidden(song_id) VALUES($1) ON CONFLICT DO NOTHING", sid)
        else:
            await conn.execute("DELETE FROM music_lyrics_hidden WHERE song_id=$1", sid)
    return {"song_id": sid, "hidden": hidden}


def parse_supplied_lyrics(lyrics: Any) -> dict[str, Any] | None:
    """把助手交来的歌词收成缓存用的行。纯文本、LRC，或 [{t, text, sub}] 都可以。"""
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


async def set_cached_lyrics(pool: asyncpg.Pool, song_id: str, lyrics: Any, note: str = "") -> dict[str, Any]:
    """把指定歌曲的歌词直接写入 music_lyrics_cache，盖掉以前缓存的自动词或旧的手写词。
    下一次取词立刻读到这份；正在进行的自动查询写回时也不会再盖回来。"""
    sid = music.check_song_id(str(song_id or "").strip())
    parsed = parse_supplied_lyrics(lyrics)
    if not parsed:
        raise ValueError("歌词是空的")
    note_s = str(note or "").replace("\x00", "").strip()[:200]
    now = datetime.now(timezone.utc)
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, checked_at, expires_at, fmt)
                   VALUES ($1, $2, $3, 'nijika', $4, $5, $6, $7)
                   ON CONFLICT (song_id) DO UPDATE
                   SET synced=EXCLUDED.synced, lines=EXCLUDED.lines, source=EXCLUDED.source, note=EXCLUDED.note,
                       checked_at=EXCLUDED.checked_at, expires_at=EXCLUDED.expires_at, fmt=EXCLUDED.fmt""",
                sid,
                parsed["synced"],
                parsed["lines"],
                note_s,
                now,
                now + MANUAL_TTL,
                LYRICS_FMT,
            )
    return {"song_id": sid, "synced": parsed["synced"], "lines": parsed["lines"], "source": "nijika", "note": note_s}


SYNCED_COVERS_MANUAL = 0.8   # 手写纯文本里八成以上的句子在带时间轴的那份里都找得到，才算同一份词（数值是 agent 定的）
_CREDIT_LINE = re.compile(
    r"^\s*(作?词|作?曲|编曲|作詞|編曲|唄|歌|演唱|原唱|制作人?|監製|监制|出品|混音|母带|录音|和声|吉他|贝斯|鼓|键盘|弦乐|"
    r"vocals?|lyrics?|music|arrange[a-z]*|produc[a-z]*|mix[a-z]*|master[a-z]*|op|sp)\s*[:：]", re.I)


def _manual_line_key(text: Any) -> str:
    """手写纯文本常写成「原文 / 译文」一行：比对时只看斜杠前的原文。"""
    return norm(re.split(r"\s+/\s+", str(text or ""), maxsplit=1)[0])


def synced_covers_manual(manual_lines: list[dict[str, Any]], doc: dict[str, Any] | None) -> bool:
    """带时间轴的这份词是不是把手写纯文本的句子都包含了（各家断行不同，按连成一串的文字找）。没有时间轴的不算。
    退一档拿到的（basis，比如翻唱按原曲找到的词）也算：文字和她写的对得上就是同一首，时间差几秒用户在网页上微调。
    2026-11-16 设计说明：「翻唱有原唱的歌词的话也是让我 可以让它来自动滚动 然后我来给它手动调整一下时间轴就可以」。"""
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
    client: music.Client,
    song_id: str,
    manual_lines: list[dict[str, Any]],
    *,
    settings: Any = None,
    online: Any = None,
    media_transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any] | None:
    """助手写上的是没有时间轴的纯文本时，再全部查一遍各个来源：有一份带时间轴、又把她这份的句子都包含了，
    就换成那一份（网页才能跟着唱滚动）。她写的文字是对的，那份和她的对得上，说明是同一份词。
    换上的仍记成她写的（source=nijika）：她动手多半是因为曲库自带的词是错的，记成自动来源就压不过曲库那份了。
    只在库里还是她刚写的那一份时才换；查询期间她又改了就不动。找不到就留着她的纯文本，返回 None。
    2026-11-16：鹿乃《DAYBREAK FRONTLINE》她补全的纯文本盖住了 LDDC 带时间轴和译文的完整版，网页歌词不滚动。"""
    sid = music.check_song_id(song_id)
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
    return out if done else None


# ---------- 用户自己挑歌词 ----------
# 「换一份歌词」：把各来源这次找到的每一份都列出来让用户挑，挑中的记成 source=user，和助手的日文手写词一样压过曲库和自动择优。
# 候选只在内存里留一会儿：挑的时候按编号取回服务端自己查到的那一份，不收网页传来的歌词。
CANDIDATE_TTL = 1800.0
_CANDIDATES: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_LISTINGS: dict[str, tuple[float, list[str]]] = {}      # 每首歌最近一次列出来的候选编号（按列出的先后），给 AI 核对用
SOURCE_NAMES = {"navidrome": "曲库自带", "lddc": "LDDC", "nd-lyrics": "歌词网关", "netease": "网易云", "lrclib": "LRCLIB",
                "nijika": "助手写的", "user": "你选的"}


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
    # 现在用的在最前；其余带时间轴的在前，再是带逐字的（同档里保持自动择优给的先后）
    out.sort(key=lambda c: (not c["current"], not c["synced"], not c["words"]))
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
    synced = bool(doc.get("synced")) and sum(1 for ln in lines if isinstance(ln.get("t"), (int, float))) >= 2
    note = str(doc.get("note") or "")[:200]
    now = datetime.now(timezone.utc)
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, checked_at, expires_at, fmt)
                   VALUES ($1, $2, $3, 'user', $4, $5, $6, $7)
                   ON CONFLICT (song_id) DO UPDATE
                   SET synced=EXCLUDED.synced, lines=EXCLUDED.lines, source=EXCLUDED.source, note=EXCLUDED.note,
                       checked_at=EXCLUDED.checked_at, expires_at=EXCLUDED.expires_at, fmt=EXCLUDED.fmt""",
                sid, synced, lines, note, now, now + MANUAL_TTL, LYRICS_FMT,
            )
            await conn.execute("DELETE FROM music_lyrics_hidden WHERE song_id=$1", sid)
    # 交回去的和歌词接口之后交的是同一份（不到两行有时间的按纯文本），网页不用再取一次
    out = _present_untimed({"synced": synced, "lines": lines, "source": "user"} | ({"note": note} if note else {}))
    return out | {"song_id": sid, "from": doc.get("source") or ""}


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
        headers = {"User-Agent": USER_AGENT}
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
            headers={"User-Agent": USER_AGENT},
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
