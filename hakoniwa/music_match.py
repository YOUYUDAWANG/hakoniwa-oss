"""同一首歌的判定与推荐过滤单一真源（2026-11-18，2026-11-23 重构）。

一首网上的歌曲库里有没有、曲库里几份是不是同一首、音乐人页合并、推荐与虹夏带歌查重和非歌曲过滤，全部用这里。

判法：
- 歌名去掉 (Cover)、feat.、【MV】这类尾巴后要相同；视频标题先拆成歌名和演唱者。
- 歌手必须对得上：拆开合唱后任一位重合，或一位的名字包含另一位（「ryo (supercell)」「supercell」）。只比歌手栏，不看歌名：
  翻唱标题里常写着原唱名（「創聖のアクエリオン（AKINO） - 鹿乃 cover」）。
- 歌手写法不同（罗马字 Hatsuboshi Gakuen / 初星学園）只在「同一张专辑、时长差不到 8 秒」时算同一个录音；专辑名就是歌名的单曲不算，
  翻唱单曲常这样叫（《水星記 (Cover)》）。2026-12-06 起不再「时长接近就不管歌手」：真实曲库里这条认出的 68 对几乎全是
  不同人唱的同名歌（鹿乃/花譜《イヤホンと蝉時雨》、東雪蓮/鹿乃《水星記》），翻唱和原唱长度本来就接近。
- Live、伴奏、Remix、Acoustic、TV size 这类版本两边不一样的，不算同一首。歌名里写明的版本必须一样（伴奏和原唱时长一样，不能靠时长认）；
  只从专辑名看出来的（曲库里现场专辑的歌常常歌名不写 Live），时长几乎一样时算标注不统一，仍是同一首。
- 一边是伴奏、卡拉 OK、歌枠、MC 等「不是一首歌」的音轨，另一边不是：不算同一首。
- 两边时长都知道、差 25 秒以上的不算同一首（另一个剪辑或另一首同名歌）。
- 自动推荐过滤（is_non_song）：只挡纯伴奏、一小时直播/超长合集、MC/谈话音轨；放行 TV Size 和正规长曲。
"""

from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

from . import music, music_title_clean

SOURCES: tuple[str, ...] = ("netease", "qq", "kuwo", "youtube")
SAME_RECORDING_SEC = 8.0     # 时长差在这以内（跨母带容差）：当成同一个录音
DIFFERENT_CUT_SEC = 25.0     # 时长差超过这个：另一个剪辑，不并
_INDEX_TTL = 120.0           # 曲库索引留两分钟：刚入库的歌很快就能认出来
_STREAM_HARD_SEC = 3600.0    # 超过 1 小时一律视为直播/长合集
_STREAM_SOFT_SEC = 2700.0    # 超过 45 分钟且非正规乐章/交响曲视为长合集

_TAIL_GROUP = re.compile(r"\s*(?:[（(\[［【〖][^（()）\[\]［］【】〖〗]*[)）\]］】〗]|[-–—~〜][^-–—~〜]+[-–—~〜])\s*$")
_FEAT = re.compile(r"\s+(?:feat\.?|ft\.?|with)\s+.*$", re.I)
_ARTIST_NOISE = re.compile(r"\s*-\s*topic$|official|channel|チャンネル|公式|\bch\b\.?", re.I)
_ARTIST_SPLIT = re.compile(r"\s*(?:,|、|，|&|＆|/|／|×|;|\bfeat\.?|\bft\.?|\bwith\b|\bx\b)\s*", re.I)

_STRONG = {
    "live": re.compile(r"\blive\b|ライブ|现场|現場|演唱会|演唱會", re.I),
    "inst": re.compile(
        r"(?<![a-z0-9])inst\.?(?![a-z0-9])|\binstrumental\b"
        r"|off[\s._-]*vocal|less[\s._-]*vocal|without[\s._-]*vocal|no[\s._-]*vocal|w/o[\s._-]*vocal"
        r"|vocal[\s._-]*(?:less|off|out|cut)|オフボ(?:ーカル)?|インスト(?:ゥルメンタル)?"
        r"|(?<!無)(?<!无)伴奏(?!者)|\bkaraoke\b|カラオケ|\bktv\b"
        r"|backing\s*track|minus\s*one|ガイドなし|歌なし|ボーカル(?:なし|抜き)|无人声|無人声|消音版?|[（(\[]\s*(?:纯音乐|純音楽)\s*[）)\]]|纯音乐版|純音楽版?",
        re.I,
    ),
    "remix": re.compile(r"remix|リミックス", re.I),
    "acoustic": re.compile(r"acoustic|アコースティック|弾き語り", re.I),
    "short": re.compile(r"tv\s*(?:size|ver)|short\s*ver|game\s*size|movie\s*size", re.I),
}

# 自动推荐非歌曲过滤：只挡纯伴奏/卡拉OK/无人声、一小时直播/超长合集、MC/谈话/广播剧/过场音轨；绝不挡 TV Size 与正规长曲
_NON_SONG_INST = _STRONG["inst"]
_NON_SONG_STREAM_TITLE = re.compile(
    r"歌枠|うたわく|直播|(?<!先行)(?<!デジタル)配信(?!限定|シングル|版|曲|楽曲|リリース)|作業用|作业用|\bmedley\b|メドレー|全曲集|歌单合集|ノンストップ|non[\s-]?stop\s*mix|\bplaylist\b|\bfull\s*album\b|アルバム全曲|\b\d+\s*(?:hours?|hrs?)\b|\d+\s*(?:時間|小时)",
    re.I,
)
_NON_SONG_STREAM_ALBUM = re.compile(
    r"歌枠|うたわく|作業用|作业用|全曲集|ノンストップ|non[\s-]?stop\s*mix",
    re.I,
)
_NON_SONG_TALK_TITLE = re.compile(
    r"^\s*m\.?c\.?(?:\s*[\d①-⑩]+)?(?:\s*[-–—:：].*)?$"
    r"|^\s*m\.?c\.?\s*[\d①-⑩]+"
    r"|[(\[（【]\s*mc(?:\s*\d+)?\s*[)\]）】]"
    r"|\bmc(?:\s*\d+)?\s*(?:トーク|タイム|コーナー)"
    r"|(?:^|\s)mc\s*\d+\b"
    r"|(?:op|ed|mc|オープニング|エンディング|フリー|アフター|ボーナス|スペシャル|キャスト|メンバー|ラジオ|ライブ|interlude)\s*(?:トーク|talk)"
    r"|トーク(?:パート|コーナー|トラック|タイム)"
    r"|チャレンジのコーナー"
    r"|^\s*(?:トーク|talk|おしゃべり|おまけ|閑話休題)(?:\s*\d+)?\s*$"
    r"|[(\[（【]\s*(?:トーク|talk)(?:\s*\d+)?\s*[)\]）】]"
    r"|\btalk\s*(?:track|part|session|corner|time)\b"
    r"|(?:ボイス|ミニ|オーディオ|ボーナスス?|スペシャル|特典)ドラマ|ドラマパート|ドラマトラック|ドラマ\s*cd"
    r"|(?<![ァ-ヶー])ドラマ(?![ァ-ヶー])"
    r"|\b(?:audio|voice|mini|bonus)\s*drama\b|\bdrama\s*(?:track|part|cd)\b|[(\[（【]\s*drama\s*[)\]）】]"
    r"|广播剧|廣播劇|voice\s*message|ボイスメッセージ|(?<![ァ-ヶー])ラジオ(?![ァ-ヶー])|雑談|杂谈|朗読|朗读|コメント(?:動画|トラック|ボイス)?|\bskit\b|语音|語音|座談会|オーディオコメンタリー|audio\s*commentary"
    r"|^\s*(?:opening|ending|overture|interlude|encore|アンコール[!!！]*)(?:\s*[\d①-⑩]+)?(?:\s*[（(\[][^）)\]]*live[^）)\]]*[）)\]])?\s*$"
    r"|[（(\[]\s*(?:\d+\s*秒)?片段\s*[）)\]]",
    re.I,
)
_NON_SONG_QA = re.compile(
    r"(?:^|\b)(?:cloudmusic-qa|queue\s+verification|fixture\s*\d+|pipeline-qa|system-qa|nd\s+workflow\s+qa)(?:\b|$)",
    re.I,
)
_NON_SONG_TALK_ALBUM = re.compile(
    r"ドラマ\s*cd|\bdrama\s*cd\b|\baudio\s*drama\b|ボイスドラマ|广播剧|廣播劇",
    re.I,
)
_FORMAL_LONG_RE = re.compile(
    r"交響曲|交响曲|協奏曲|协奏曲|組曲|组曲|ソナタ|\bsymphony\b|\bconcerto\b|\bsonata\b|\bsuite\b|\bmovement\b|乐章|樂章|\bop\.?\s*\d+|\bmov\.?\s*\d+",
    re.I,
)


def key(text: Any) -> str:
    return music_title_clean._key(text)  # noqa: SLF001 同一套归一：NFKC、小写、只留字母数字


def split_title(title: str, artist: str = "") -> tuple[str, str]:
    """视频标题拆成（歌名，演唱者）。拆不出就原样。"""
    clean = music_title_clean.rule_clean(title, artist)
    if clean:
        return clean["title"], clean.get("performer") or artist
    return str(title or ""), str(artist or "")


def loose_title(title: str) -> str:
    """并歌用的歌名：去掉末尾的 (Cover)、(Live)、[MV]、feat. 这类尾巴。同一首歌的不同版本算一首，一批里只出一个。"""
    s = _FEAT.sub("", str(title or "").strip())
    for _ in range(4):
        cut = _TAIL_GROUP.sub("", s)
        if cut == s or not key(cut):
            break
        s = cut
    return key(_FEAT.sub("", s)) or key(title)


def artist_keys(artist: str) -> list[str]:
    """歌手栏拆成各位的归一名字（合唱、feat. 都拆开），去掉频道名里的 Official、Topic。"""
    out = []
    for part in _ARTIST_SPLIT.split(_ARTIST_NOISE.sub("", str(artist or ""))):
        part = re.sub(r"[（(].*?[)）]", "", part)          # 歌手名后面括号里的声优、读音
        k = key(part)
        if len(k) >= 2 and k not in out:
            out.append(k)
    return out or ([key(artist)] if key(artist) else [])


def song_key(title: str, artist: str) -> tuple[str, str]:
    t, performer = split_title(title, artist)
    ak = artist_keys(performer)
    return loose_title(t), (ak[0] if ak else "")


def is_karaoke_or_inst(title: Any, artist: Any = "", album: Any = "") -> bool:
    """卡拉OK / 纯伴奏 / 无人声版本判定（同时看歌名、歌手与专辑，拦住标题伪装成原唱的卡拉OK翻录如 karaoke SESH）。"""
    t = music_title_clean._nfkc(title)  # noqa: SLF001
    ar = music_title_clean._nfkc(artist)  # noqa: SLF001
    al = music_title_clean._nfkc(album)  # noqa: SLF001
    all_text = f"{t} {ar} {al}".strip()
    return bool(all_text and _NON_SONG_INST.search(all_text))


def is_non_song(title: Any, artist: Any = "", album: Any = "", duration: Any = 0) -> bool:
    """自动推荐与随机播放非歌曲过滤单一真源：只挡纯伴奏/卡拉OK/无人声、一小时直播/超长合集、MC/广播剧/谈话/过场/试听片段/QA 夹具；放行 TV Size 与正规长曲。"""
    t = music_title_clean._nfkc(title)  # noqa: SLF001
    ar = music_title_clean._nfkc(artist)  # noqa: SLF001
    al = music_title_clean._nfkc(album)  # noqa: SLF001
    both = f"{t} {al}".strip()
    if is_karaoke_or_inst(t, ar, al):
        return True
    if (t and _NON_SONG_STREAM_TITLE.search(t)) or (al and _NON_SONG_STREAM_ALBUM.search(al)):
        return True
    if (t and _NON_SONG_TALK_TITLE.search(t)) or (al and _NON_SONG_TALK_ALBUM.search(al)):
        return True
    if _NON_SONG_QA.search(f"{t} {ar} {al}"):
        return True
    dur = _dur(duration)
    if dur is not None:
        if dur >= _STREAM_HARD_SEC:
            return True
        if dur >= _STREAM_SOFT_SEC and not _FORMAL_LONG_RE.search(both):
            return True
    return False


def version_tags(title: str, album: str = "", artist: str = "") -> frozenset[str]:
    """歌名和专辑名里写着的版本：live、inst、remix、acoustic、short。inst 同时检查歌手栏（如 karaoke SESH）。Cover 不算。"""
    text = f"{title or ''} {album or ''}"
    inst_text = f"{text} {artist or ''}"
    return frozenset(k for k, rx in _STRONG.items() if rx.search(inst_text if k == "inst" else text))


def _dur(value: Any) -> float | None:
    try:
        d = float(value)
    except (TypeError, ValueError):
        return None
    return d if d > 0 else None


@dataclass
class Item:
    """参与比较的一首：网上的或曲库的。title_key 是去掉尾巴的歌名，artists 是拆开的歌手。"""
    title: str
    artist: str
    duration: float | None
    album: str = ""
    title_key: str = ""
    exact_key: str = ""
    artists: tuple[str, ...] = ()
    hay: str = ""
    tags: frozenset[str] = frozenset()          # 歌名和专辑名里看出来的版本
    title_tags: frozenset[str] = frozenset()    # 只看歌名
    junk: bool = False
    row: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def of(cls, title: Any, artist: Any, duration: Any = None, album: Any = "", *, video: bool = False, row: dict[str, Any] | None = None) -> "Item":
        t, a = str(title or ""), str(artist or "")
        if video:          # 视频标题：【歌ってみた】歌名 / 演唱者 这类先拆开
            t, a = split_title(t, a)
        al = str(album or "")
        d = _dur(duration)
        return cls(title=t, artist=a, duration=d, album=al,
                   title_key=loose_title(t), exact_key=key(t),
                   artists=tuple(artist_keys(a)), hay=key(a) + "|" + key(t),
                   tags=version_tags(t, al, a), title_tags=version_tags(t), junk=is_non_song(t, a, al, d or 0), row=row or {})


def _artists_meet(a: Item, b: Item) -> bool:
    """两首的歌手栏里有没有同一个人：拆开合唱后任一位重合，或一位的名字包含另一位。"""
    if set(a.artists) & set(b.artists):
        return True
    return any(len(x) >= 2 and len(y) >= 2 and (x in y or y in x) for x in a.artists for y in b.artists)


def same_singer(a: Any, b: Any) -> bool:
    """两个歌手栏里有没有同一个人。"""
    return _artists_meet(Item.of("", a), Item.of("", b))


def same(a: Item, b: Item) -> bool:
    """a、b 是不是同一首歌（同一个录音或者只是标注不同的同一版）。"""
    if not a.title_key or a.title_key != b.title_key:
        return False
    gap = abs(a.duration - b.duration) if a.duration and b.duration else None
    if gap is not None and gap > DIFFERENT_CUT_SEC:
        return False
    close = gap is not None and gap <= SAME_RECORDING_SEC
    if a.junk != b.junk or a.title_tags != b.title_tags or ("inst" in a.tags) != ("inst" in b.tags):
        return False
    if a.tags != b.tags and not close:
        return False
    return _artists_meet(a, b) or (close and _same_release(a, b))


def _same_release(a: Item, b: Item) -> bool:
    """同一张专辑（不是拿歌名当专辑名的单曲）里的这首：歌手写法不同也是同一个录音。"""
    al = loose_title(a.album)
    return bool(al) and al == loose_title(b.album) and al != a.title_key


def _rank(want: Item, cand: Item) -> tuple:
    gap = abs(want.duration - cand.duration) if want.duration and cand.duration else 99.0
    row = cand.row
    return (cand.exact_key == want.exact_key, -gap, bool(row.get("starred")), int(row.get("play_count") or 0))


class Index:
    """曲库的索引：去尾巴的歌名 → 曲库里这些歌。rows 可以是 Navidrome media_file 字典行，也可以是 (id, title, artist) 或 (title, artist) 元组。"""

    def __init__(self, rows: Iterable[Any]):
        self.by_title: dict[str, list[Item]] = {}
        self.by_id: dict[str, dict[str, Any]] = {}
        for i, r in enumerate(rows):
            if isinstance(r, dict):
                row = r
                sid = str(row.get("id") or "")
                if not sid:
                    continue
            elif isinstance(r, (tuple, list)) and len(r) >= 3:
                sid = str(r[0] or "")
                if not sid:
                    continue
                row = {"id": sid, "title": str(r[1] or ""), "artist": str(r[2] or ""),
                       "duration": r[3] if len(r) > 3 else None, "album": str(r[4] or "") if len(r) > 4 else ""}
            elif isinstance(r, (tuple, list)) and len(r) == 2:
                sid = f"row:{i}"
                row = {"id": sid, "title": str(r[0] or ""), "artist": str(r[1] or "")}
            else:
                continue
            self.by_id[sid] = row
            it = Item.of(row.get("title"), row.get("artist"), row.get("duration"), row.get("album"), row=row)
            if it.title_key:
                self.by_title.setdefault(it.title_key, []).append(it)

    @classmethod
    def from_lookup(cls, lookup: Any) -> "Index | None":
        """兼容旧格式 {title_key: [(sid, title, artist), ...]}，统一转成 Index。"""
        if lookup is None:
            return None
        if isinstance(lookup, cls):
            return lookup
        if isinstance(lookup, dict):
            rows = [entry for bucket in lookup.values() for entry in (bucket or [])]
            return cls(rows)
        return None

    def __len__(self) -> int:
        return len(self.by_id)

    def find(self, title: Any, artist: Any, duration: Any = None, album: Any = "", *, video: bool = False) -> dict[str, Any] | None:
        """曲库里和这首是同一首的那一行，最像的那份（歌名一字不差、时长最近、点过红心、听得多的优先）。没有返回 None。"""
        want = Item.of(title, artist, duration, album, video=video)
        hits = [c for c in self.by_title.get(want.title_key, ()) if same(want, c)]
        if not hits:
            return None
        return max(hits, key=lambda c: _rank(want, c)).row

    def has(self, title: Any, artist: Any, duration: Any = None, album: Any = "", *, video: bool = False) -> bool:
        """曲库里有没有这首歌（统一查重入口，供 music_bring / music_recs 等复用）。"""
        return self.find(title, artist, duration, album, video=video) is not None

    def find_track(self, tr: dict[str, Any]) -> dict[str, Any] | None:
        """网上的一首（normalize_track 的格式）。YouTube 的标题是视频标题，先拆。"""
        return self.find(tr.get("title"), tr.get("artist"), tr.get("duration"), tr.get("album"),
                         video=str(tr.get("provider") or tr.get("source") or "") == "youtube")


def public(row: dict[str, Any]) -> dict[str, Any]:
    """曲库一行交给网页的样子：和曲库别的列表一样，再带上播放次数。"""
    return music._public_library_song(row) | {"playCount": int(row.get("play_count") or 0)}  # noqa: SLF001


def mark(tracks: list[dict[str, Any]], index: Index | None) -> int:
    """网上的歌曲库里已经有的：带上 libraryId 和曲库那一首（library）。返回标上的首数。搜索页用：它自己把同曲并成一条。"""
    if not index:
        return 0
    n = 0
    for tr in tracks or []:
        if not isinstance(tr, dict) or not str(tr.get("id") or "").startswith("online:"):
            continue
        row = index.find_track(tr)
        if row:
            tr["libraryId"] = str(row["id"])
            tr["library"] = public(row)
            n += 1
    return n


def prefer_library(tracks: list[dict[str, Any]], index: Index | None) -> list[dict[str, Any]]:
    """网上列表（歌单、日推、专辑、歌手热门）里曲库已经有的，换成曲库那一首：放的是曲库那份，红心点在曲库那首上，不再入库一份。
    换过的带 onlineId、onlineProvider，记着是从哪来的。"""
    if not index:
        return tracks
    out = []
    for tr in tracks or []:
        row = index.find_track(tr) if isinstance(tr, dict) and str(tr.get("id") or "").startswith("online:") else None
        if row:
            extra: dict[str, Any] = {
                "onlineId": tr["id"],
                "onlineProvider": str(tr.get("provider") or ""),
                "releaseDate": str(tr.get("releaseDate") or ""),
            }
            if tr.get("coverArt"):
                extra["onlineCover"] = str(tr["coverArt"])
            if tr.get("onlineAlbumId"):
                extra["onlineAlbumId"] = str(tr["onlineAlbumId"])
            out.append(public(row) | extra)
        else:
            out.append(tr)
    return out


# ---------- 读曲库 ----------

_CACHE: dict[tuple[str, str], tuple[float, Index]] = {}


def read_rows(db_path: str, user: str) -> list[dict[str, Any]] | None:
    if not db_path:
        return None
    try:
        with music.open_navidrome_ro(db_path, timeout=2) as db:
            return music._read_library_rows(db, user)  # noqa: SLF001
    except sqlite3.Error:
        return None


def load(db_path: str, user: str = "", ttl: float = _INDEX_TTL) -> Index | None:
    """同机 Navidrome 库的索引，两分钟内用同一份。读不到返回 None（调用方当作不知道曲库里有什么，照原样走）。"""
    if not db_path:
        return None
    k = (db_path, user or "")
    hit = _CACHE.get(k)
    if hit and time.monotonic() - hit[0] < ttl:
        return hit[1]
    rows = read_rows(db_path, user)
    if not rows:
        return None
    idx = Index(rows)
    _CACHE[k] = (time.monotonic(), idx)
    return idx


def forget() -> None:
    """刚入完库、刚点了红心：下次重读。"""
    _CACHE.clear()


# ---------- 合成一份：同一首的几份归在一起 ----------

def group(items: list[Item]) -> list[list[Item]]:
    """把一串歌按「是不是同一首」归组，保持第一次出现的顺序。"""
    groups: list[list[Item]] = []
    by_title: dict[str, list[list[Item]]] = {}
    for it in items:
        bucket = by_title.setdefault(it.title_key or f"#{len(groups)}", [])
        for g in bucket:
            if any(same(it, x) for x in g):
                g.append(it)
                break
        else:
            g = [it]
            bucket.append(g)
            groups.append(g)
    return groups
