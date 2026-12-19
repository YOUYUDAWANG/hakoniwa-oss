"""歌词检索词构造、歌手/标题归一化与同版录音消歧（纯函数模块，无数据库与网络副作用）。

从 music_media.py 拆出，集中维护：
1. 规范化文本与歌手匹配（别名、括号内声优名、feat/原唱标注）；
2. 标题清洗与现场/版本画像提取（剥去 Cover/Live/at <场次> 得到短歌名，同时保留具体现场场次与专辑证据）；
3. 检索词构造（精确原标题 + 规范化短歌名+歌手召回补充）；
4. 同版严格门禁（compatible_lyric_candidate）、非现场退档（loose_lyric_candidate）与手选区分（manual_lyric_candidate）。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

# 与音栖 Android RecordingMatch.kt 一致的已核实歌手别名组
ARTIST_ALIASES: tuple[tuple[str, ...], ...] = (
    ("藤井風", "Fujii Kaze"),
    ("山本彩", "Sayaka Yamamoto"),
    ("初音ミク", "Hatsune Miku", "初音未来"),
    ("結束バンド", "kessoku band"),
    ("しぐれうい", "Ui Shigure"),
    ("ナナヲアカリ", "NANAOAKARI"),
    ("ヰ世界情緒", "Isekaijoucho"),
    ("花鋏キョウ", "Kyo Hanabasami"),
    ("東雪蓮", "Seren Azuma"),
    ("高橋李依", "Rie Takahashi", "Takahashi Rie"),
    ("ずっと真夜中でいいのに。", "ずっと真夜中でいいのに", "ZUTOMAYO"),
    ("花譜", "KAF"),
    ("理芽", "RIM"),
    ("春猿火", "Harusaruhi"),
    ("明透", "ASU"),
    ("幸祜", "KOKO"),
    ("存流", "ARU"),
    ("柴咲コウ", "Ko Shibasaki"),
    ("米津玄師", "Kenshi Yonezu"),
    ("宇多田ヒカル", "Hikaru Utada"),
)

FEATURED_RE = re.compile(
    r"(?i)\s*(?:[（(]\s*\b(?:(?:feat|ft)\.\s*|(?:feat|ft|featuring)\s+)([^)）]+)[)）]|\b(?:(?:feat|ft)\.\s*|(?:feat|ft|featuring)\s+)(.+?))\s*$"
)
COVER_ORIGIN_RE = re.compile(r"[（(【\[]\s*(?:原唱|original(?:\s+by)?)\s*[：:]\s*([^)）】\]]+)[)）】\]]", re.I)
_PERF_TAG = (
    r"live\s+cover|cover\s+live|covered(?:\s+by\s+[^)）】\]]+)?|cover|live"
    r"|歌ってみた|翻唱|ライブカバー|カバーライブ|カバー|ライブ"
    r"|主题歌|主題歌|片尾曲|片头曲|挿入歌|插入曲"
)
SUFFIX_TAG_RE = re.compile(
    rf"\s*(?:[（(【\[]\s*(?:{_PERF_TAG})(?:\s+ver(?:sion)?)?\.?\s*[)）】\]]\s*)+$",
    re.I,
)
_LIVE_WORD_RE = re.compile(
    r"(?i)(?<![a-z])(?:live|concert|tour|fes(?:tival)?|unplugged|stage|budokan)(?![a-z])"
    r"|ライブ|ライヴ|コンサート|ワンマン|ツアー|歌枠|公演|武道館"
)
_AT_LIVE_EVENT_RE = re.compile(r"(?i)\s+(?:at|in|from|@)\s+([^()（）\[\]【】]+)$")
_DASH_LIVE_EVENT_RE = re.compile(r"(?i)\s+[-–—]\s+([^()（）\[\]【】]+)$")
_PAREN_TAIL_RE = re.compile(r"\s*[（(【\[]([^)）】\]]+)[)）】\]]\s*$")
_GENERIC_LIVE_INNER_RE = re.compile(
    r"(?i)^(?:live\s+cover|cover\s+live|cover|live|カバー|ライブ|ライヴ|翻唱|歌ってみた)(?:\s+ver(?:sion)?\.?)?$"
)
_ALBUM_EVENT_NOISE_RE = re.compile(
    r"(?i)(?:\s*[-–—]\s*)?(?:\bcover\s+live\s+album\b|\blive\s+cover\s+album\b|\blive\s+album\b|\bcover\s+album\b|\bbonus\s+disc\b|\bdisc\s*\d+\b|\bver(?:sion)?\.?(?=\s|[)）】\]]|$))(?:\s*[-–—])?"
)
_EVENT_LEAD_RE = re.compile(r"(?i)^(?:live\s+)?(?:at|in|from|@)\s+")
_EVENT_TAIL_LIVE_RE = re.compile(r"(?i)(?:live|ライブ|ライヴ|concert|tour|ツアー)$")
_GENERIC_EVENTS = frozenset({"live", "ライブ", "ライヴ", "cover", "coverlive", "livecover", "concert", "コンサート", "album", "tour", "ツアー", "stage", "歌枠"})
_CONFLICT_INST_RE = re.compile(
    r"(?i)(?:\b(?:instrumental|karaoke|off[\s-]?vocal|minus[\s-]?one|vocal[\s-]?less|bgm)\b"
    r"|\binst\.?(?=\s|[)）】\]]|$)|カラオケ|伴奏|纯音乐|純音樂|インスト)"
)
_CONFLICT_SHORT_RE = re.compile(r"(?i)(?:\b(?:tv[\s-]?(?:size|ver(?:sion)?|edit)|short[\s-]?ver(?:sion)?|radio[\s-]?edit)\b|ショート)")
_CONFLICT_REMIX_RE = re.compile(r"(?i)(?:\bremix\b|リミックス)")
_CONFLICT_ARRANGE_RE = re.compile(r"(?i)(?:\b(?:acoustic|piano|orchestra(?:l)?|unplugged|nightcore|sped[\s-]?up|slowed)\b|ピアノ|アコースティック)")

EXPLICIT_COVER_RE = re.compile(r"(?i)\bcover(?:ed|s)?\b|カバー|歌ってみた|翻唱")
_ARTIST_PAREN_RE = re.compile(r"[（(]([^)）]+)[)）]")
_CV_PREFIX_RE = re.compile(r"(?i)^(?:cv|vo)\.?\s*[:：.]?\s*")

LOOSE_TITLE_MIN = 4
LOOSE_TITLE_DURATION = 0.12
LOOSE_COVER_DURATION = 0.50
LOOSE_ARTIST_DURATION = 0.35
LOOSE_MIN_LINES = 6
LOOSE_SAME_LYRICS = 0.4
COVERISH_RE = re.compile(r"(?i)\bcover(?:ed|s)?\b|カバー|歌ってみた|翻唱|原唱|\blive\b|ライブ")
KATAKANA_ICHI_RE = re.compile(r"(?<=[ァ-ヶー])一(?=[ァ-ヶー])")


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


def _has_arrangement_or_inst_tag(text: str) -> bool:
    return bool(
        _CONFLICT_INST_RE.search(text)
        or _CONFLICT_SHORT_RE.search(text)
        or _CONFLICT_REMIX_RE.search(text)
        or _CONFLICT_ARRANGE_RE.search(text)
    )


def _strip_live_event_suffix(title: str) -> str:
    """剥去标题末尾的现场场次/括号现场后缀（如 at I SCREAM LIVE、- サンライトLIVE、(Live at 武道館)），
    保留 Piano Ver./Instrumental/Remix 等版本差异标识以便冲突检测。"""
    s = title
    for _ in range(3):
        prev = s
        s = SUFFIX_TAG_RE.sub("", s).strip()
        m_paren = _PAREN_TAIL_RE.search(s)
        if m_paren:
            inner = m_paren.group(1).strip()
            if _LIVE_WORD_RE.search(inner) and not _has_arrangement_or_inst_tag(inner):
                cand = s[: m_paren.start()].strip()
                if cand:
                    s = cand
        for pat in (_AT_LIVE_EVENT_RE, _DASH_LIVE_EVENT_RE):
            m = pat.search(s)
            if m and _LIVE_WORD_RE.search(m.group(1)) and not _has_arrangement_or_inst_tag(m.group(1)):
                cand = s[: m.start()].strip()
                if cand:
                    s = cand
        if s == prev:
            break
    return s


def extract_title_info(title: str) -> tuple[str, list[str], list[str]]:
    """返回 (剥去翻唱/feat/现场及场次后缀的规范化短歌名, feat歌手列表, 原唱歌手列表)。"""
    s = _clean_title(title)
    origins = [a for m in COVER_ORIGIN_RE.finditer(s) for a in split_artists(m.group(1))]
    s_no_origin = COVER_ORIGIN_RE.sub("", s).strip()
    feats: list[str] = []
    m_feat = FEATURED_RE.search(s_no_origin)
    if m_feat:
        feats = split_artists(m_feat.group(1) or m_feat.group(2) or "")
        s_no_origin = s_no_origin[: m_feat.start()].strip()
    base = _strip_live_event_suffix(s_no_origin)
    return (base or s.strip()), feats, origins


def _normalize_live_event(raw: str, base_title: str = "") -> tuple[str, str]:
    """把现场活动/巡演名规范化为 (比较键, 保留可读短标)。剥掉 Cover Live Album 等泛称，保留场次编号（如 LIVE2 / LIVE4）。"""
    s = _clean_title(raw)
    s = COVER_ORIGIN_RE.sub("", s)
    s = _ALBUM_EVENT_NOISE_RE.sub(" ", s)
    s = SUFFIX_TAG_RE.sub("", s)
    s = _EVENT_LEAD_RE.sub("", s).strip(" \t-–—/／|｜:：()（）[]【】")
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return "", ""
    k = norm(s)
    if not k or k in _GENERIC_EVENTS or (base_title and k == norm(base_title)):
        return "", ""
    return k, s


def _live_event_matches(track_events: set[str], cand_events: set[str]) -> bool:
    """判断两组现场活动键是否指向同一场次（严格区分 I SCREAM LIVE 与 I SCREAM LIVE 2 / 4 等不同场次）。"""
    if not track_events or not cand_events:
        return False
    for a in track_events:
        da = "".join(ch for ch in a if ch.isdigit())
        sa = _EVENT_TAIL_LIVE_RE.sub("", a)
        for b in cand_events:
            if a == b:
                return True
            db = "".join(ch for ch in b if ch.isdigit())
            if da != db:
                continue
            sb = _EVENT_TAIL_LIVE_RE.sub("", b)
            if len(sa) >= 2 and len(sb) >= 2 and (a == sb or b == sa or sa == sb):
                return True
    return False


def _recording_profile(
    title: str,
    album: str = "",
    *,
    raw_title: str = "",
    aliases: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """抽取曲目或候选的可验证录音/版本画像：短歌名、是否现场、具体现场场次、规范化专辑键、是否翻唱。"""
    primary = str(title or raw_title or "")
    base_title = extract_title_info(primary)[0] if primary else ""
    base_k = norm(base_title)
    texts = [t for t in (raw_title, title, *(aliases or ())) if str(t or "").strip()]
    events: set[str] = set()
    raw_live_label = ""
    suffix_live = False
    for txt in texts:
        s = _clean_title(txt)
        s = COVER_ORIGIN_RE.sub("", s).strip()
        m_feat = FEATURED_RE.search(s)
        if m_feat:
            s = s[: m_feat.start()].strip()
        suffix_only = s[len(base_title):] if (base_title and s.casefold().startswith(base_title.casefold())) else s
        if _LIVE_WORD_RE.search(suffix_only):
            suffix_live = True
        cur = s
        for _ in range(3):
            prev = cur
            cur = SUFFIX_TAG_RE.sub("", cur).strip()
            m_paren = _PAREN_TAIL_RE.search(cur)
            if m_paren:
                inner = m_paren.group(1).strip()
                if _LIVE_WORD_RE.search(inner) and not _GENERIC_LIVE_INNER_RE.match(inner):
                    ek, lbl = _normalize_live_event(inner, base_title)
                    if ek:
                        events.add(ek)
                        raw_live_label = raw_live_label or lbl
                if _LIVE_WORD_RE.search(inner) and not _has_arrangement_or_inst_tag(inner):
                    cand = cur[: m_paren.start()].strip()
                    if cand:
                        cur = cand
            for pat in (_AT_LIVE_EVENT_RE, _DASH_LIVE_EVENT_RE):
                m = pat.search(cur)
                if m and _LIVE_WORD_RE.search(m.group(1)):
                    ek, lbl = _normalize_live_event(m.group(1), base_title)
                    if ek:
                        events.add(ek)
                        raw_live_label = raw_live_label or lbl
                    cand = cur[: m.start()].strip()
                    if cand:
                        cur = cand
            if cur == prev:
                break
    album_clean = _clean_title(album)
    album_live = bool(_LIVE_WORD_RE.search(album_clean))
    if album_live:
        ek, lbl = _normalize_live_event(album_clean, base_title)
        if ek:
            events.add(ek)
            raw_live_label = raw_live_label or lbl
    album_norm_text = _ALBUM_EVENT_NOISE_RE.sub(" ", album_clean)
    album_norm_text = SUFFIX_TAG_RE.sub("", album_norm_text).strip(" \t-–—/／|｜:：()（）[]【】")
    album_key = norm(album_norm_text)
    if album_key in _GENERIC_EVENTS:
        album_key = ""
    blob = unicodedata.normalize("NFKC", " ".join([*texts, album_clean]))
    return {
        "base_title": base_title,
        "base_key": base_k,
        "is_live": bool(events or suffix_live or album_live),
        "live_events": events,
        "raw_live_label": raw_live_label,
        "album_key": album_key,
        "is_cover": bool(EXPLICIT_COVER_RE.search(blob)),
    }


def _recording_profile_for_track(track: dict[str, Any]) -> dict[str, Any]:
    return _recording_profile(
        str(track.get("title") or ""),
        str(track.get("album") or ""),
        raw_title=str(track.get("raw_title") or ""),
    )


def title_has_performance_suffix(title: str) -> bool:
    """歌名末尾是标明的翻唱或现场（(Cover)、(Cover Live)、(Live) 等），剥掉才是纯歌名。"""
    s = _clean_title(title)
    s = COVER_ORIGIN_RE.sub("", s).strip()
    m_feat = FEATURED_RE.search(s)
    if m_feat:
        s = s[: m_feat.start()].strip()
    stripped = _strip_live_event_suffix(s)
    return bool(stripped) and norm(stripped) != norm(s)


def _explicit_cover(track: dict[str, Any]) -> bool:
    """歌名、原标题或专辑里写了 cover / カバー / 翻唱 / 歌ってみた。括号里的纯 (Live) 不算。"""
    blob = unicodedata.normalize("NFKC", f"{track.get('title') or ''} {track.get('raw_title') or ''} {track.get('album') or ''}")
    return bool(EXPLICIT_COVER_RE.search(blob))


def _artist_match_keys(raw: str) -> set[str]:
    """抽取歌手规范化键：兼容「滝本ひふみ (CV:山口愛)」「最上静香( CV.田所あずさ)」这类括号内声优名。"""
    s = unicodedata.normalize("NFKC", str(raw or ""))
    names = list(split_artists(s))
    for m in _ARTIST_PAREN_RE.finditer(s):
        inner = _CV_PREFIX_RE.sub("", m.group(1).strip())
        names.extend(split_artists(inner))
    outer = _ARTIST_PAREN_RE.sub(" ", s)
    names.extend(split_artists(outer))
    return {canonical_artist(a) for a in names if norm(a)}


def artists_match(track_artist: str, track_title: str, cand_artist: str, cand_title: str = "", include_origin: bool = False) -> bool:
    _, t_feats, t_origins = extract_title_info(track_title)
    _, c_feats, _ = extract_title_info(cand_title)
    left = _artist_match_keys(track_artist) | {canonical_artist(a) for a in t_feats + (t_origins if include_origin else []) if norm(a)}
    right = _artist_match_keys(cand_artist) | {canonical_artist(a) for a in c_feats if norm(a)}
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


def _track_title_matches(
    track: dict[str, Any],
    cand_title: str,
    cand_aliases: list[str] | tuple[str, ...] = (),
) -> tuple[bool, bool]:
    """同时对照清洗后的歌名和清洗前原标题（raw_title）及候选别名，避免去掉现场/副标后匹配不到原样收录的条目。"""
    raw = str(track.get("raw_title") or "")
    track_titles = [t for t in (str(track.get("title") or ""), raw) if t]
    cand_titles = [c for c in (cand_title, *(cand_aliases or ())) if str(c or "").strip()]
    same_any = False
    for tt in track_titles:
        for ct in cand_titles:
            same, exact = title_matches(tt, ct)
            if same and exact:
                return True, True
            if same:
                same_any = True
    return same_any, False


def version_conflict(track_title: str, cand_title: str, *, track_album: str = "", cand_album: str = "") -> bool:
    """原曲与伴奏、TV Size、Remix 或钢琴/不插电等不同编曲版之间双向互斥（两边都带同类标记的除外）。"""
    t = unicodedata.normalize("NFKC", str(track_title or "")).casefold()
    c = unicodedata.normalize("NFKC", str(cand_title or "")).casefold()
    t_full = unicodedata.normalize("NFKC", f"{track_title or ''} {track_album or ''}").casefold()
    c_full = unicodedata.normalize("NFKC", f"{cand_title or ''} {cand_album or ''}").casefold()
    if bool(_CONFLICT_INST_RE.search(c_full)) != bool(_CONFLICT_INST_RE.search(t_full)):
        return True
    for pat in (_CONFLICT_SHORT_RE, _CONFLICT_REMIX_RE, _CONFLICT_ARRANGE_RE):
        if bool(pat.search(c)) != bool(pat.search(t)):
            return True
    return False


def _track_version_conflict(track: dict[str, Any], cand_title: str, cand_album: str = "") -> bool:
    t = str(track.get("title") or "")
    raw = str(track.get("raw_title") or "")
    return version_conflict(
        f"{t} {raw}".strip() if raw else t,
        cand_title,
        track_album=str(track.get("album") or ""),
        cand_album=cand_album,
    )


def _is_self_performance(
    track: dict[str, Any],
    cand_title: str,
    cand_artist: str,
    cand_aliases: list[str] | tuple[str, ...] = (),
) -> bool:
    """候选就是这首翻唱自己（同一位演唱者的同名条目），不是要去对的原曲。"""
    if not _explicit_cover(track):
        return False
    if not artists_match(track.get("artist") or "", track.get("title") or "", cand_artist, cand_title, include_origin=False):
        return False
    return _track_title_matches(track, cand_title, cand_aliases)[0]


def _has_distinctive_title(title: str) -> bool:
    """无歌手命中时，避免 2-3 字极短重名歌单凭时长接近误中。"""
    base, _, _ = extract_title_info(title)
    k = norm(base)
    if len(k) >= 4:
        return True
    return len(k) >= 3 and any(ord(ch) > 127 for ch in k)


def _same_live_recording(
    t_prof: dict[str, Any],
    c_prof: dict[str, Any],
    *,
    same_provider: bool = False,
) -> tuple[bool, bool]:
    """核验候选是否为同一场现场录音，返回 (是否可信同现场录音, 是否命中具体同场次)。
    绝不把短歌名命中或相近时长本身当作同版：必须有可验证的来源录音 ID、同现场场次或同专场专辑证据。"""
    if same_provider:
        return True, True
    if t_prof["live_events"]:
        if _live_event_matches(t_prof["live_events"], c_prof["live_events"]):
            return True, True
        return False, False
    t_al, c_al, base_k = t_prof["album_key"], c_prof["album_key"], t_prof["base_key"]
    same_nontrivial_album = bool(t_al and c_al and t_al == c_al and t_al != base_k)
    if c_prof["live_events"]:
        return same_nontrivial_album, same_nontrivial_album
    if c_prof["is_live"]:
        if t_al and c_al and t_al != base_k and c_al != base_k and t_al != c_al:
            return False, False
        return True, same_nontrivial_album
    if same_nontrivial_album:
        return True, True
    return False, False


def compatible_lyric_candidate(
    track: dict[str, Any],
    cand_title: str,
    cand_artist: str,
    cand_duration_s: float,
    synced: bool = True,
    *,
    cand_album: str = "",
    cand_aliases: list[str] | tuple[str, ...] = (),
    cand_source_id: str = "",
    same_provider: bool = False,
) -> tuple[bool, tuple[int, int, int, float]]:
    """核对候选是否可自动挂为当前歌曲同版歌词，并返回排序权重（越大越优）。"""
    del cand_source_id
    same_title, exact_title = _track_title_matches(track, cand_title, cand_aliases)
    if not same_title or _track_version_conflict(track, cand_title, cand_album):
        return False, (0, 0, 0, -9999.0)
    t_prof = _recording_profile_for_track(track)
    c_prof = _recording_profile(cand_title, cand_album, aliases=cand_aliases)
    direct_artist = artists_match(track.get("artist") or "", track.get("title") or "", cand_artist, cand_title, include_origin=False)
    origin_artist = artists_match(track.get("artist") or "", track.get("title") or "", cand_artist, cand_title, include_origin=True)
    dur_track = float(track.get("duration") or 0)
    dur_cand = float(cand_duration_s or 0)
    diff = abs(dur_track - dur_cand) if (dur_track > 0 and dur_cand > 0) else 0.0

    if t_prof["is_live"]:
        if not direct_artist and not same_provider:
            return False, (0, 0, 0, -9999.0)
        live_ok, event_exact = _same_live_recording(t_prof, c_prof, same_provider=same_provider)
        if not live_ok:
            return False, (0, 0, 0, -9999.0)
        if dur_track > 0 and dur_cand > 0:
            limit = 8.0 if not synced else 3.5
            if diff > limit:
                return False, (0, 0, 0, -diff)
        elif dur_track > 0 and not (same_provider or event_exact):
            return False, (0, 0, 0, -9999.0)
        exact_title = bool(exact_title or event_exact)
    else:
        if c_prof["is_live"] and not same_provider:
            return False, (0, 0, 0, -9999.0)
        if dur_track > 0 and dur_cand > 0:
            if direct_artist or origin_artist:
                limit = 8.0 if not synced else 3.5
            else:
                if not _has_distinctive_title(track.get("title") or ""):
                    return False, (0, 0, 0, -9999.0)
                limit = 2.0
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


def fix_title(title: str) -> str:
    """片假名中间的汉字「一」多半是长音符号「ー」打错了（曲库里有「サ一カスナイト」），按「ー」去找。"""
    return KATAKANA_ICHI_RE.sub("ー", str(title or ""))


def loose_lyric_candidate(
    track: dict[str, Any],
    cand_title: str,
    cand_artist: str,
    cand_duration_s: float,
    *,
    cand_album: str = "",
    cand_aliases: list[str] | tuple[str, ...] = (),
) -> tuple[str, float]:
    """返回 (自动退档依据, 时长差)。现场曲目不自动退档挂录音室/其他现场/原唱。"""
    same_title, _ = _track_title_matches(track, cand_title, cand_aliases)
    if not same_title or _track_version_conflict(track, cand_title, cand_album):
        return "", 0.0
    t_prof = _recording_profile_for_track(track)
    c_prof = _recording_profile(cand_title, cand_album, aliases=cand_aliases)
    dt, dc = float(track.get("duration") or 0), float(cand_duration_s or 0)
    diff = abs(dt - dc) if (dt > 0 and dc > 0) else 0.0
    if t_prof["is_live"] or c_prof["is_live"]:
        return "", diff
    if artists_match(track.get("artist") or "", track.get("title") or "", cand_artist, cand_title, include_origin=True):
        return ("artist", diff) if (dt <= 0 or dc <= 0 or diff <= max(dt, dc) * LOOSE_ARTIST_DURATION) else ("", diff)
    base, _, _ = extract_title_info(track.get("title") or "")
    coverish = COVERISH_RE.search(f"{track.get('title') or ''} {track.get('album') or ''}")
    if coverish and len(norm(base)) >= LOOSE_TITLE_MIN and dt > 0 and dc > 0:
        if _explicit_cover(track):
            if diff <= max(dt, dc) * LOOSE_COVER_DURATION:
                return "title", diff
        elif diff <= dt * LOOSE_TITLE_DURATION:
            return "title", diff
    return "", diff


def manual_lyric_candidate(
    track: dict[str, Any],
    cand_title: str,
    cand_artist: str,
    cand_duration_s: float,
    *,
    cand_album: str = "",
    cand_aliases: list[str] | tuple[str, ...] = (),
) -> tuple[str, str, float]:
    """仅用于「换一份歌词」手选列表的候选分类，绝不参与自动挂词。"""
    same_title, _ = _track_title_matches(track, cand_title, cand_aliases)
    if not same_title or _track_version_conflict(track, cand_title, cand_album):
        return "", "", 0.0
    t_prof = _recording_profile_for_track(track)
    c_prof = _recording_profile(cand_title, cand_album, aliases=cand_aliases)
    dt, dc = float(track.get("duration") or 0), float(cand_duration_s or 0)
    diff = abs(dt - dc) if (dt > 0 and dc > 0) else 0.0
    if dt > 0 and dc > 0 and diff > max(dt, dc) * LOOSE_COVER_DURATION:
        return "", "", diff
    direct_artist = artists_match(track.get("artist") or "", track.get("title") or "", cand_artist, cand_title, include_origin=False)
    origin_artist = artists_match(track.get("artist") or "", track.get("title") or "", cand_artist, cand_title, include_origin=True)
    if direct_artist:
        if t_prof["is_live"]:
            if c_prof["is_live"] and c_prof["live_events"] and not _live_event_matches(t_prof["live_events"], c_prof["live_events"]):
                label = cand_album or cand_title
                return "other_version", f"同歌手其他现场版本（{label}，非本现场录音，时间轴未必对齐，选用后可手动校准）", diff
            if not c_prof["is_live"] and c_prof["album_key"]:
                return "other_version", f"同歌手录音室/专辑版本（专辑《{cand_album}》，非本现场录音，时间轴未必对齐，选用后可手动校准）", diff
            return "suspected", "同歌手同名候选（缺少同现场证据，非本现场录音或版本未确认，时间轴未必对齐，选用后可手动校准）", diff
        if c_prof["is_live"]:
            return "other_version", f"同歌手现场版本（{cand_album or cand_title}，非录音室原版，时间轴未必对齐，选用后可手动校准）", diff
        return "other_version", "同歌手其他版本（时间轴可能不同，选用后可手动校准）", diff
    if origin_artist or t_prof["is_cover"] or t_prof["is_live"]:
        who = f"{cand_artist}《{cand_title}》" if cand_artist else f"《{cand_title}》"
        if t_prof["is_live"]:
            return "original", f"原唱或其他歌手同名候选（来自 {who}，非本现场录音，时间轴未必对齐，选用后可手动校准）", diff
        return "original", f"原唱或其他歌手同名候选（来自 {who}，时间轴可能不同，选用后可手动校准）", diff
    return "", "", diff


def _artist_set(raw: str) -> set[str]:
    return {canonical_artist(a) for a in split_artists(raw) if norm(a)}


def lyric_queries(track: dict[str, Any]) -> list[str]:
    title = re.sub(r"\s+", " ", str(track.get("title") or "").strip())
    raw = re.sub(r"\s+", " ", str(track.get("raw_title") or "").strip())
    if not title and not raw:
        return []
    base, feats, origins = extract_title_info(title or raw)
    raw_no_cover = SUFFIX_TAG_RE.sub("", _clean_title(raw)).strip() if raw else ""
    title_no_cover = SUFFIX_TAG_RE.sub("", _clean_title(title)).strip() if title else ""
    artists = split_artists(track.get("artist") or "") + feats
    primary_artist = artists[0] if artists else ""
    aliases = [al for a in artists[:2] for al in artist_aliases_for(a)[:1]]
    prof = _recording_profile_for_track(track)
    live_label = str(prof.get("raw_live_label") or "").strip()

    queries: list[str] = []

    def add(q: str) -> None:
        q = re.sub(r"\s+", " ", q).strip()
        if q and q not in queries:
            queries.append(q)

    exact_forms = [x for x in dict.fromkeys((raw, raw_no_cover, title, title_no_cover)) if x and norm(x) != norm(base)]
    if prof["is_live"] and exact_forms and primary_artist:
        if prof["live_events"] or raw:
            add(f"{exact_forms[0]} {primary_artist}")
            add(f"{base} {primary_artist}")
            for ef in exact_forms[1:2]:
                add(f"{ef} {primary_artist}")
        else:
            add(f"{base} {primary_artist}")
            add(f"{exact_forms[0]} {primary_artist}")
    elif prof["is_live"] and live_label and primary_artist and norm(live_label) not in norm(base):
        add(f"{base} {live_label} {primary_artist}")
        add(f"{base} {primary_artist}")
    else:
        for a in artists[:2]:
            add(f"{base} {a}")
        for ef in exact_forms[:1]:
            if primary_artist:
                add(f"{ef} {primary_artist}")

    for a in artists[:2]:
        add(f"{base} {a}")
    for al in aliases[:2]:
        add(f"{base} {al}")
    for orig in origins[:2]:
        add(f"{base} {orig}")
    add(base)
    for ef in exact_forms[:2]:
        if primary_artist:
            add(f"{ef} {primary_artist}")
        add(ef)
    return queries[:8]
