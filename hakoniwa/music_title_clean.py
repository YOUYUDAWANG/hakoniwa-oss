"""歌名歌手清洗。

视频网站来的歌，标题常是「【歌ってみた】歌名 by 翻唱者」「歌名 - 原唱 / 翻唱者 (Cover)」这种视频标题，
拿去搜歌词什么都搜不到。

- 规则先拆（不花钱、当场就有）：去掉【歌ってみた】【MV】这类标记，认出「… covered by 谁」「… by 谁」
  「歌名 - 原唱 / 翻唱者 (Cover)」「歌名 / 翻唱者 COVER」「谁 #125「歌名」」。双语标题「光 / Hikari」「A / B」不误判为翻唱。
- 标题看着还是视频标题、又有模型可用时问一次模型，成功的结果按原始标题记进 music_title_clean，以后不再问；
  模型临时失败返回 None 时不永久写空缓存，允许下次重试。强模型允许规范化拼写或给出正式歌名。
- 全链路统一翻唱标注格式 format_cover_title / search_title：歌名 (原唱: 原唱) (Cover)，接进 music_media / music_bring / music_feedback。
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any

from . import viewer

PURPOSE = "music.lyrics_check"      # 和歌词核对算同一类后台用途、同一个每日上限
FIELD_MAX = 100

_COVER = r"歌ってみた|うたってみた|歌いました|歌わせて(?:いただき|頂き)ました|(?<![a-z])cover(?:e?d)?(?![a-z])|カバー|翻唱|翻自"
_NOISE = r"\bofficial\b|公式|\bmusic\s*video\b|(?<![a-z])mv(?![a-z])|オリジナル|\blyrics?\b|歌詞|字幕|\bfull\b|フル|歌枠|(?<![a-z])live(?![a-z])|ライブ|\baudio\b|\b4k\b|\bhd\b"
_BRACKET = re.compile(r"[【\[［〖](.*?)[】\]］〗]")
_QUOTED = re.compile(r"[「『](.+?)[」』]")
_COVER_RE = re.compile(_COVER, re.I)
_DIRTY_RE = re.compile(rf"[【】［］〖〗｜|]|{_COVER}|\s[-–—]\s|\sby\s|#\s*\d+|{_NOISE}", re.I)
_COVERED_BY = re.compile(r"^(.*?)[\s/／\-–—(（]*(?<![a-z])cover(?:e?d)?\s+by\s+(.+?)[)）]?$", re.I)
_PLAIN_BY = re.compile(r"^(.*\S)\s+by\s+(\S.*)$", re.I)
_TAIL_COVER = re.compile(r"[\s(（]*(?:cover(?:e?d)?|カバー|歌ってみた|歌いました|翻唱)(?:\s*ver(?:sion)?\.?)?[)）\s]*$", re.I)
_DASH = re.compile(r"\s+[-–—]\s+")
_LIVE_EVENT_RE = re.compile(r"(?i)(?<![a-z])live(?![a-z])|ライブ|ライヴ|concert|コンサート|歌枠|ワンマン|tour|ツアー")
_BAD_ORIGIN_RE = re.compile(r"(?i)(?<![a-z])(?:live|cover(?:e?d)?)(?![a-z])|ライブ|ライヴ|カバー|翻唱|歌ってみた|concert|コンサート|歌枠")
_AT_LIVE_RE = re.compile(r"(?i)\s+at\s+.+?(?:(?<![a-z])live(?![a-z])|ライブ|ライヴ|concert|virtual|fes|tour).*$")

SYSTEM = """你在替一个听歌页整理歌名。给你的是视频网站上一首歌的标题和上传者/歌手名，标题里常混着「歌ってみた」「cover」「MV」、
演唱会/现场活动名（如「サンライトLIVE 2」「I SCREAM LIVE」「CANDY LIVE」）、翻唱者、原唱、频道名。请拆出：
- title：这首歌的正式歌名。通常直接取标题里的歌名部分；演唱会/现场活动名绝不是歌名，直接去掉。如果标题用了缩写、错字或罗马音，可规范化为正式原曲歌名。
- performer：这个视频里唱的人（翻唱者）。看不出就用给你的歌手名。
- original_artist：原唱或原作者。标题里明确写了原唱就照写；演唱会/现场活动名绝不是原唱；标题没写时只有你有绝对把握才写，遇到重名歌或不确定时必须写空串，绝不猜测。
- cover：这是不是翻唱（true / false）。注意双语标题（如「光 / Hikari」）不是翻唱。
只回一个 JSON，不要别的字：{"title": "...", "performer": "...", "original_artist": "...", "cover": true}"""


def _nfkc(text: Any) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(text or "")).replace("　", " ")).strip()


def _key(text: Any) -> str:
    return "".join(ch for ch in _nfkc(text).casefold() if ch.isalnum())


def raw_key(title: str, artist: str) -> str:
    return f"{_key(title)}|{_key(artist)}"[:400]


# 歌名末尾括号里的 (Cover)、(Live Cover)、(Cover Live)、(Live)：曲库和正规音源本来就这么写，music_media 自己会剥，不算脏
_PLAIN_SUFFIX = re.compile(r"(?:\s*[（(](?:live\s+cover|cover\s+live|cover|live|カバー|ライブ|翻唱)(?:\s+ver(?:sion)?)?\.?[)）])+$", re.I)


def looks_dirty(title: str) -> bool:
    """像不像视频标题（带标记、斜杠、by、编号），值得清洗。只是末尾挂着 (Cover) / (Live) 的不算。"""
    return bool(_DIRTY_RE.search(_PLAIN_SUFFIX.sub("", _nfkc(title))))


def _strip(text: str) -> str:
    return text.strip(" \t/／-–—|｜:：・,，")


_MV_RE = re.compile(r"(?i)(?<![a-z])(?:mv|pv|music\s*video)(?![a-z])")
_NOT_MUSIC_RE = re.compile(r"(?i)(?<![a-z])(?:xfd|crossfade|trailer|teaser|shorts)(?![a-z])|クロスフェード|試聴動画|告知|お知らせ|予告")
FORMS = ("mv", "cover", "live", "song")


def work_form(title: Any, video_type: Any = "") -> str:
    """一首作品是哪种演绎：cover 翻唱、live 现场、mv 音乐视频（YouTube Music 上传的视频 OMV/UGC，或标题写着 MV）、song 普通发行。
    看原始标题判（清洗前），翻唱优先于现场和 MV。"""
    raw = _nfkc(title)
    if _COVER_RE.search(raw):
        return "cover"
    if _LIVE_EVENT_RE.search(raw):
        return "live"
    if str(video_type or "").upper().endswith(("_OMV", "_UGC")) or _MV_RE.search(raw):
        return "mv"
    return "song"


def is_music_video(title: Any, duration: Any = 0) -> bool:
    """歌手频道「视频」里混着的不是一首歌的：试听串烧（XFD）、预告、告知、Shorts，太短或长成直播回放的。"""
    try:
        sec = float(duration or 0)
    except (TypeError, ValueError):
        sec = 0.0
    if sec and not 60 <= sec <= 20 * 60:
        return False
    return not _NOT_MUSIC_RE.search(_nfkc(title))


def rule_clean(title: str, artist: str = "") -> dict[str, Any] | None:
    """按常见写法拆。认不出、或拆完和原来一样就返回 None。"""
    raw = _nfkc(title)
    if not raw or not looks_dirty(raw):
        return None
    cover = bool(_COVER_RE.search(raw))
    s = raw
    # 「歌名」写在引号里、外面是歌手和编号（花譜 #125「邂逅」【オリジナルMV】）
    quoted = _QUOTED.search(_BRACKET.sub(" ", s))
    if quoted and artist and _key(artist) and _key(artist) in _key(s.replace(quoted.group(0), " ")):
        return _result(quoted.group(1), artist, "", cover, raw)
    s = _BRACKET.sub(" ", s)                       # 【歌ってみた】【MV】这类整块去掉
    s = re.split(r"\s*[|｜]\s*", s)[0]              # ｜from 神椿 这类尾巴
    s = _nfkc(s)
    performer, origin = "", ""
    m = _COVERED_BY.match(s)
    if m and _strip(m.group(1)):
        s, performer, cover = _strip(m.group(1)), _strip(m.group(2)), True
    elif cover:
        m = _PLAIN_BY.match(s)
        if m:
            s, performer = _strip(m.group(1)), _strip(m.group(2))
    s = _strip(_TAIL_COVER.sub("", s))
    if " / " in s:                                  # 仅在明确含翻唱词，或右侧正好是上传者/歌手名时拆分；双语标题「光 / Hikari」不拆不标翻唱
        head, tail = s.split(" / ", 1)
        tail_clean = _strip(_TAIL_COVER.sub("", tail))
        if head.strip() and tail_clean:
            if cover:
                s, performer = _strip(head), performer or tail_clean
            elif artist and _key(tail_clean) and _key(tail_clean) == _key(clean_artist(artist)):
                s, performer = _strip(head), performer or tail_clean
    s = _strip(_TAIL_COVER.sub("", s))
    at_stripped = _strip(_AT_LIVE_RE.sub("", s))
    if at_stripped and len(_key(at_stripped)) >= 2:
        s = at_stripped
    parts = _DASH.split(s, maxsplit=1)
    if len(parts) == 2 and all(p.strip() for p in parts):
        right = _strip(_TAIL_COVER.sub("", parts[1]))
        if _LIVE_EVENT_RE.search(right):            # 歌名 - サンライトLIVE 2：右侧是演唱会/现场名，直接剥掉不当原唱
            s = _strip(parts[0])
        elif cover:                                 # 歌名 - 原唱
            s, origin = _strip(parts[0]), right
    return _result(s, performer or artist, origin, cover, raw)


def _result(song: str, performer: str, origin: str, cover: bool, raw: str, by: str = "rule") -> dict[str, Any] | None:
    song = _strip(_nfkc(song))[:FIELD_MAX]
    if not song:
        return None
    # 规则拆分要求是原标题子串防乱切；强模型允许规范化拼写/原曲正式名
    if by == "rule" and (_key(song) == _key(raw) or _key(song) not in _key(raw)):
        return None
    origin = _strip(_nfkc(origin))[:FIELD_MAX]
    performer = _strip(_nfkc(performer))[:FIELD_MAX]
    # 模型把演唱会/现场名当成歌名（如「Surges - サンライトLIVE (Cover)」洗成 title=サンライトLIVE）：拒绝该结果
    raw_head = _DASH.split(_AT_LIVE_RE.sub("", _nfkc(raw)), maxsplit=1)[0]
    if by == "model" and _LIVE_EVENT_RE.search(song) and not _LIVE_EVENT_RE.search(raw_head):
        return None
    if origin and _BAD_ORIGIN_RE.search(origin):
        origin = ""
    if origin and _key(origin) == _key(performer):
        origin = ""
    return {"title": song, "performer": performer, "origin": origin, "cover": bool(cover), "by": by}


_CHANNEL_TAIL = re.compile(r"\s*(?:[-–—]\s*topic|official(?:\s+youtube)?(?:\s+channel)?|公式(?:チャンネル|channel)?|\bch\.?|チャンネル|channel)\s*$", re.I)


def clean_artist(artist: str) -> str:
    """频道名当歌手名时去掉装饰：【所属】这类括号块、Official Channel / 公式 / - Topic 尾巴。洗空了就用原来的。"""
    raw = _nfkc(artist)
    s = _nfkc(_BRACKET.sub(" ", raw))
    for _ in range(2):
        s = _CHANNEL_TAIL.sub("", s).strip()
    return s or raw


def format_cover_title(title: str, *, origin: str = "", cover: bool = False) -> str:
    """全链路统一的翻唱标注格式：干净歌名 + 可选 (原唱: ...) + 可选 (Cover)。"""
    out = _strip(_nfkc(title))
    orig = _strip(_nfkc(origin))
    if orig and _key(orig) not in _key(out):
        out += f" (原唱: {orig})"
    if (cover or orig) and not re.search(r"(?<![a-z])cover(?![a-z])", out, re.I):
        out += " (Cover)"
    return out


def search_title(clean: dict[str, Any]) -> str:
    """给歌词查找和入库标签共用的清洗后歌名。"""
    return format_cover_title(clean["title"], origin=str(clean.get("origin") or ""), cover=bool(clean.get("cover")))


def parse_reply(text: str, raw_title: str, artist: str) -> dict[str, Any] | None:
    m = re.search(r"\{.*\}", str(text or ""), re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("title"), str):
        return None
    return _result(data["title"], str(data.get("performer") or artist), str(data.get("original_artist") or ""),
                   bool(data.get("cover")), _nfkc(raw_title), by="model")


async def ask_model(checker: Any, title: str, artist: str) -> dict[str, Any] | None:
    """问一次模型。没开、没接上、没按格式回：返回 None，照规则的来。"""
    from .brain.llm import LLM, LLMError

    if not getattr(checker, "ready", False):
        return None
    llm = LLM(checker.cfg, transport=checker.transport, timeout=40, purpose=PURPOSE, interactive=bool(getattr(checker, "interactive", False)))
    try:
        reply = await llm.chat(checker.cfg.model(deep=True), SYSTEM,
                               [{"role": "user", "content": f"标题：{_nfkc(title)[:300]}\n歌手名：{_nfkc(artist)[:100]}"}], [], max_tokens=2048)
    except LLMError:
        return None
    finally:
        await llm.aclose()
    return parse_reply(reply.text, title, artist)


async def load(conn: Any, title: str, artist: str) -> dict[str, Any] | None:
    row = await conn.fetchrow("SELECT result FROM music_title_clean WHERE raw_key=$1", raw_key(title, artist))
    if not row:
        return None
    res = row["result"] if not isinstance(row["result"], str) else json.loads(row["result"])
    return res if isinstance(res, dict) else None


async def save(conn: Any, title: str, artist: str, result: dict[str, Any] | None) -> None:
    """把模型成功拆出的结果写进缓存表。"""
    await conn.execute(
        """INSERT INTO music_title_clean(raw_key, raw_title, raw_artist, result, cleaned_at) VALUES ($1, $2, $3, $4, $5)
           ON CONFLICT (raw_key) DO UPDATE SET result=EXCLUDED.result, cleaned_at=EXCLUDED.cleaned_at""",
        raw_key(title, artist), _nfkc(title)[:400], _nfkc(artist)[:200], result or {}, datetime.now(timezone.utc))


async def resolve(pool: Any, title: str, artist: str, checker: Any = None) -> dict[str, Any] | None:
    """这首歌清洗后的歌名歌手；不用洗或洗不出来返回 None。
    已缓存的直接复用；没缓存且有模型时问一次，成功才缓存（临时失败不永久锁死，下次可重试）；没模型时走规则。"""
    if not looks_dirty(title):
        return None
    async with pool.acquire() as conn:
        stored = await load(conn, title, artist)
    if stored and stored.get("title"):
        return stored
    ruled = rule_clean(title, artist)
    if checker is None or not getattr(checker, "ready", False):
        return ruled
    asked = await ask_model(checker, title, artist)
    if asked and viewer.writes_allowed():
        async with pool.acquire() as conn:
            await save(conn, title, artist, asked)
    return asked or ruled
