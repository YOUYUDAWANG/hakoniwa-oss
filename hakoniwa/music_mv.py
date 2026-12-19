"""听歌页的 MV（2026-11-16）：按曲库里的歌去 YouTube 找它的 MV，网页用 YouTube 嵌入放。

用户 2026-11-16 定的：「mv 可以youtube嵌入 我有会员 声音用你说的做法」。声音的做法是那天 agent 提的：
切到 MV 时暂停曲库的音频、改放 MV 自带的声音，切回来接着放，播放记录照常记这首歌（这一半在网页的播放内核里）。

怎么找、怎么挑是 agent 定的，可以改：
- 搜索走 Mac mini 上的入库服务的 /youtube-search（带歌用的同一个，music_bring.Online），不另申请 YouTube 的密钥。
- 不调模型，按标题打分：标题里要有歌名；有演唱者、Official / MV 字样加分；翻唱、歌ってみた、现场、歌词版、伴奏这类扣分
  （曲库里这首本身就是翻唱、现场时不扣对应的那项）；时长和曲库里的差太多扣分；搜索结果排得越前越加一点。
  过了门槛的第一名就是这首的 MV，其余留作「换一个」的候选。
- 结果按 (owner, 歌曲) 存在 music_mv 里。没找到的 14 天后再找一次；用户自己选过的不再自动改。
- 放不了的（视频不让嵌入、被删了）网页会报回来，记进 bad，自动换下一个候选。
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any

import asyncpg

from . import viewer
from .music_bring import Online, norm

VIDEO_RE = re.compile(r"^[\w-]{11}$")
RETRY_NONE = timedelta(days=14)
# 找 MV 的规则第几版（迁移 103 的 rules 列）：旧版本找的歌，下次查时按新规则重新搜一次（用户自己说「这首没有 MV」的除外）。
# 第 2 版（2026-11-16）：带版本字样再搜一次、认英文/罗马字标题、排掉直播切片和长出一大截的视频
# （需求：「アイネクライネ … 这首明明有mv 但是找到的只有切片」「点开MV 进度条也很异常 会跳到一百多分钟」）。
RULES = 2
MIN_SCORE = 4.0
KEEP = 6

# 标题里出现就扣分的：(扣分, 正则, 曲库这首自己是这类时不扣)
_PENALTIES = (
    (6.0, r"cover|カバー|歌ってみた|うたってみた|翻唱|翻自|弾いてみた|叩いてみた|踊ってみた|演奏してみた", "cover"),
    (4.0, r"\blive\b|ライブ|現場|现场|live ver|弾き語り", "live"),
    (5.0, r"karaoke|カラオケ|off ?vocal|instrumental|伴奏|inst\.?\b|オフボーカル", ""),
    (1.5, r"\blyric\b|歌词|歌詞|\blyrics\b", ""),
    (6.0, r"\baudio\b|\bmp3\b|音源|visualizer|ビジュアライザー|full album|フルアルバム", ""),      # 只有声音的上传（Official Audio、MP3 Audio）不是 MV（用户 2026-11-16「好，排掉」）
    (4.0, r"reaction|リアクション|反应|tutorial|教学|解説|nightcore|\b8d\b|1 ?hour|耐久|作業用|メドレー|medley|#shorts|\bshorts?\b", ""),
    (2.0, r"teaser|trailer|予告|short ver|tv ?size|tv ?ver|full ver.*予告|xfd|クロスフェード", ""),
)
_BONUS = re.compile(r"official|music ?video|\bmv\b|\bpv\b|公式|オフィシャル|官方|ミュージックビデオ")
# 直播的切片、歌回录像、带日期的直播存档：不是 MV
_CLIP = re.compile(r"切り抜|切抜|歌枠|アーカイブ|archive|生配信|生放送|singing stream|karaoke stream|\bclip\b|"
                   r"(?<!\d)(?:19|20)\d{2}[./-]\d{1,2}[./-]\d{1,2}(?!\d)|(?<!\d)20\d{6}(?!\d)")
# 曲库里这首是哪个版本（标题、专辑名里的字样），找视频时带上、对得上加分
_VERSION = re.compile(r"acoustic|arrange|piano|orchestra|remix|live|cover|弾き語り|アコースティック|アレンジ|ピアノ|オーケストラ|リミックス")


def _plain(value: Any) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).casefold()


def _core_title(title: str) -> str:
    """曲库里的歌名常带括号里的版本说明（「光るとき (Cover)」）：找视频时先拿括号外面那段。"""
    core = re.sub(r"[\(（\[【].*?[\)）\]】]", "", title)
    return norm(core) or norm(title)


def _kind(title: str, album: str) -> set[str]:
    """曲库这首自己是不是翻唱、现场：是的话，视频标题里带这类字不扣分。"""
    text = _plain(f"{title} {album}")
    out = set()
    if re.search(_PENALTIES[0][1], text):
        out.add("cover")
    if re.search(_PENALTIES[1][1], text):
        out.add("live")
    return out


def _artists(artist: str) -> list[str]:
    parts = re.split(r"[、,，/&×]|\sx\s| feat\.? | ft\.? ", _plain(artist))
    return [norm(p) for p in parts if len(norm(p)) >= 2] or ([norm(artist)] if norm(artist) else [])


def _versions(song: dict[str, Any]) -> list[str]:
    return sorted(set(_VERSION.findall(_plain(f"{song.get('title') or ''} {song.get('album') or ''}"))))


def score(song: dict[str, Any], video: dict[str, Any], rank: int) -> float | None:
    """这条视频像不像这首歌的 MV。标题里没有歌名的，只有时长对得上（4 秒内）、版本字样也对得上、又排在搜索前三的才算
    （翻唱的 MV 常写成英文或罗马字：「"Eine Kleine" - Kanade Otonose (Acoustic Arrange cover)」）；其余返回 None。"""
    raw = _plain(video.get("title"))
    text = norm(raw)
    core = _core_title(str(song.get("title") or ""))
    mine = _kind(str(song.get("title") or ""), str(song.get("album") or ""))
    words = _versions(song)
    matched = sum(1 for w in words if w in raw)
    want, got = float(song.get("duration") or 0), float(video.get("duration") or 0)
    s = 3.0 - min(rank, 9) * 0.25
    if core and core in text:
        if any(a and a in text for a in _artists(str(song.get("artist") or ""))):
            s += 3.0
        else:
            s -= 4.0 if "cover" in mine else 1.0       # 翻唱的 MV 一定写着翻唱的人；别人唱的同名歌不算
        s += min(matched, 2)
    elif words and want > 0 and got > 0 and abs(got - want) <= 4 and rank <= 2 and matched >= min(2, len(words)):
        s += 3.0 + min(matched, 2)
    else:
        return None
    if _BONUS.search(raw):
        s += 2.0
    if _CLIP.search(raw):
        s -= 6.0
    for cut, pattern, own in _PENALTIES:
        if re.search(pattern, raw) and own not in mine:
            s -= cut
    if want > 0 and got > 0:
        if got > max(want * 2, want + 300):           # 长出一大截：整场直播、合集，不是这首的 MV
            return None
        if got < want * 0.6:                        # 短一大截：预告、TV 版、剪辑版
            s -= 6.0
        elif got < want - 25 or got > want + 180:   # MV 常比音轨长一点（前奏、片尾）；差太多多半不是同一版
            s -= 3.0
    return s


def rank(song: dict[str, Any], videos: list[dict[str, Any]], bad: set[str] = frozenset()) -> list[dict[str, Any]]:
    """打完分按分数排好，过了门槛的才留下。videos 里带 rank 的用它（在自己那条搜索里排第几），没有就按先后。"""
    seen, out = set(), []
    for i, v in enumerate(videos):
        vid = str(v.get("id") or "")
        if not VIDEO_RE.match(vid) or vid in seen or vid in bad:
            continue
        seen.add(vid)
        s = score(song, v, int(v.get("rank", i)))
        if s is not None and s >= MIN_SCORE:
            out.append({"id": vid, "title": str(v.get("title") or "")[:200], "duration": round(float(v.get("duration") or 0)), "score": round(s, 2)})
    out.sort(key=lambda r: -r["score"])
    return out[:KEEP]


def query(song: dict[str, Any]) -> str:
    return queries(song)[-1]


def queries(song: dict[str, Any]) -> list[str]:
    """要搜的几条。曲库这首带版本字样（标题、专辑里的 Acoustic、Cover…）时，先搜带版本的，再搜「MV」。"""
    title = re.sub(r"[\(（\[【].*?[\)）\]】]", " ", str(song.get("title") or "")).strip() or str(song.get("title") or "")
    base = f"{song.get('artist') or ''} {title}".strip()
    out = [f"{base} MV"[:120]]
    words = _versions(song)
    if words:
        out.insert(0, f"{base} {' '.join(words)}"[:120])
    return out


async def search(online: Online, song: dict[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for q in queries(song):
        rows = await online.search("youtube", q)
        found += [{"id": str(r.get("ref") or "").removeprefix("youtube:"), "title": r.get("title") or "", "duration": r.get("duration") or 0, "rank": i}
                  for i, r in enumerate(rows)]
    return found


def _row(r: asyncpg.Record | None) -> dict[str, Any] | None:
    if not r:
        return None
    raw = r["candidates"]
    # 连接池给 jsonb 装了 json.dumps / json.loads 的编解码（db.py）。11-16 第一版又自己 dumps 了一遍，存成了 JSON 字符串：读的时候认，重筛时改写回数组
    cands = json.loads(raw) if isinstance(raw, str) else (raw or [])
    return {"video_id": r["video_id"], "candidates": cands, "picked_by": r["picked_by"], "bad": list(r["bad"] or []), "checked_at": r["checked_at"],
            "legacy": isinstance(raw, str), "rules": r["rules"]}


def public(row: dict[str, Any] | None) -> dict[str, Any]:
    if not row:
        return {"video": None, "candidates": [], "picked_by": ""}
    cands = [c for c in row["candidates"] if c["id"] not in row["bad"]]
    video = next((c for c in cands if c["id"] == row["video_id"]), None)
    return {"video": video, "candidates": cands, "picked_by": row["picked_by"]}


async def get(conn: asyncpg.Connection, owner: str, song_id: str) -> dict[str, Any] | None:
    return _row(await conn.fetchrow("SELECT * FROM music_mv WHERE owner=$1 AND song_id=$2", owner, song_id))


async def _find_prepare(
    conn: asyncpg.Connection,
    owner: str,
    song: dict[str, Any],
    now: datetime,
    force: bool,
) -> tuple[dict[str, Any] | None, bool]:
    row = await get(conn, owner, song["id"])
    said_none = row and row["picked_by"] == "user" and not row["video_id"]
    stale = row and row["rules"] < RULES and not said_none
    fresh = not force and not stale and row and (row["video_id"] or row["picked_by"] == "user" or now - row["checked_at"] < RETRY_NONE)
    if fresh and row["picked_by"] == "auto" and row["candidates"]:
        row = await _rerank(conn, owner, song, row)        # 规则改过：存着的候选按现在的规则再筛一遍
    return row, bool(fresh)


async def _find_save(
    conn: asyncpg.Connection,
    owner: str,
    song: dict[str, Any],
    row: dict[str, Any] | None,
    cands: list[dict[str, Any]],
    bad: set[str],
    now: datetime,
) -> dict[str, Any]:
    keep = row and row["picked_by"] == "user" and row["video_id"] in {c["id"] for c in cands}
    video = row["video_id"] if keep else (cands[0]["id"] if cands else None)
    await conn.execute(
        """INSERT INTO music_mv(owner, song_id, video_id, candidates, picked_by, bad, checked_at, rules)
           VALUES ($1, $2, $3, $4, $7, $5, $6, $8)
           ON CONFLICT (owner, song_id) DO UPDATE SET video_id=EXCLUDED.video_id, candidates=EXCLUDED.candidates,
                 picked_by=EXCLUDED.picked_by, checked_at=EXCLUDED.checked_at, rules=EXCLUDED.rules""",
        owner, song["id"], video, cands, sorted(bad), now, "user" if keep else "auto", RULES)
    return public(await get(conn, owner, song["id"])) | {"searched": True}


def _unsaved_result(row: dict[str, Any] | None, cands: list[dict[str, Any]]) -> dict[str, Any]:
    keep = bool(row and row["picked_by"] == "user" and row["video_id"] in {c["id"] for c in cands})
    vid = row["video_id"] if keep else (cands[0]["id"] if cands else None)
    video = next((c for c in cands if c["id"] == vid), None)
    return {"video": video, "candidates": cands, "picked_by": "user" if keep else "auto", "searched": True}


async def find(conn: asyncpg.Connection, online: Online | None, owner: str, song: dict[str, Any], now: datetime | None = None,
               force: bool = False) -> dict[str, Any]:
    """这首的 MV：存过的直接用；没存过、上次没找到且过了 14 天、规则改过以后还没按新规则找过、或用户点了「重新找」的，去搜一次。
    入库服务连不上时只回存着的。重新搜时，用户以前选的那个还在新候选里就留着。"""
    now = now or datetime.now(timezone.utc)
    row, fresh = await _find_prepare(conn, owner, song, now, force)
    if fresh or online is None:
        return public(row) | {"searched": False}
    bad = set(row["bad"]) if row else set()
    cands = rank(song, await search(online, song), bad)
    if not viewer.writes_allowed():
        return _unsaved_result(row, cands)
    return await _find_save(conn, owner, song, row, cands, bad, now)


async def find_with_pool(pool: asyncpg.Pool, online: Online | None, owner: str, song: dict[str, Any], now: datetime | None = None,
                         force: bool = False) -> dict[str, Any]:
    """与 find 语义一致，但先读库释放 PG 连接，发完外网搜索再短借连接落库，绝不持 PG 连接等外网。"""
    now = now or datetime.now(timezone.utc)
    async with pool.acquire() as conn:
        row, fresh = await _find_prepare(conn, owner, song, now, force)
    if fresh or online is None:
        return public(row) | {"searched": False}
    bad = set(row["bad"]) if row else set()
    cands = rank(song, await search(online, song), bad)
    if not viewer.writes_allowed():
        return _unsaved_result(row, cands)
    async with pool.acquire() as conn:
        return await _find_save(conn, owner, song, row, cands, bad, now)


async def _rerank(conn: asyncpg.Connection, owner: str, song: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    kept = rank(song, row["candidates"], set(row["bad"]))
    if not row["legacy"] and [c["id"] for c in kept] == [c["id"] for c in row["candidates"] if c["id"] not in row["bad"]]:
        return row
    video = row["video_id"] if row["video_id"] in {c["id"] for c in kept} else (kept[0]["id"] if kept else None)
    if not viewer.writes_allowed():
        return row | {"candidates": kept, "video_id": video}
    await conn.execute("UPDATE music_mv SET candidates=$3, video_id=$4 WHERE owner=$1 AND song_id=$2", owner, song["id"], kept, video)
    return await get(conn, owner, song["id"])


async def choose(conn: asyncpg.Connection, owner: str, song_id: str, video_id: str | None) -> dict[str, Any]:
    """用户选了候选里的另一个、手动指定一个合法 11 位 YouTube 视频 ID，或说「这首没有 MV」（video_id 为 None）。"""
    row = await get(conn, owner, song_id)
    now = datetime.now(timezone.utc)
    if video_id is None:
        if not row:
            await conn.execute(
                """INSERT INTO music_mv(owner, song_id, video_id, candidates, picked_by, bad, checked_at, rules)
                   VALUES ($1, $2, NULL, '[]'::jsonb, 'user', '{}', $3, $4)
                   ON CONFLICT (owner, song_id) DO UPDATE SET video_id=NULL, picked_by='user'""",
                owner, song_id, now, RULES,
            )
            return public(await get(conn, owner, song_id))
        await conn.execute("UPDATE music_mv SET video_id=NULL, picked_by='user' WHERE owner=$1 AND song_id=$2", owner, song_id)
        return public(await get(conn, owner, song_id))
    vid = str(video_id).strip()
    if not VIDEO_RE.match(vid):
        raise ValueError("视频编号不对（需要 11 位 YouTube 视频 ID）")
    cands = list(row["candidates"]) if row else []
    bad = [b for b in (row["bad"] if row else []) if b != vid]
    if vid not in {c["id"] for c in cands}:
        cands.insert(0, {"id": vid, "title": f"手动指定 ({vid})", "duration": 0, "score": 99.0})
    if not row:
        await conn.execute(
            """INSERT INTO music_mv(owner, song_id, video_id, candidates, picked_by, bad, checked_at, rules)
               VALUES ($1, $2, $3, $4, 'user', $5, $6, $7)""",
            owner, song_id, vid, cands, bad, now, RULES,
        )
    else:
        await conn.execute(
            "UPDATE music_mv SET video_id=$3, candidates=$4, bad=$5, picked_by='user' WHERE owner=$1 AND song_id=$2",
            owner, song_id, vid, cands, bad,
        )
    return public(await get(conn, owner, song_id))


async def broken(conn: asyncpg.Connection, owner: str, song_id: str, video_id: str) -> dict[str, Any]:
    """网页报这个视频放不了（不让嵌入、已删除）：记下来，换成下一个候选；没有了就当这首没有 MV。"""
    row = await get(conn, owner, song_id)
    if not row or not VIDEO_RE.match(video_id):
        raise ValueError("这首还没找过 MV")
    bad = sorted(set(row["bad"]) | {video_id})
    rest = [c for c in row["candidates"] if c["id"] not in bad]
    nxt = row["video_id"] if row["video_id"] and row["video_id"] not in bad else (rest[0]["id"] if rest else None)
    await conn.execute("UPDATE music_mv SET bad=$3, video_id=$4 WHERE owner=$1 AND song_id=$2", owner, song_id, bad, nxt)
    return public(await get(conn, owner, song_id))


# ---------- MV 的字幕当歌词（2026-11-16，需求：「直接把这个mv的字幕 当做歌词来加载 这样就不怕没对齐了」） ----------
# 只用上传者自己做的字幕；YouTube 自动识别的对唱歌很差（满是 [音楽]、听错），不用（agent 实测后定的）。
# 原文挑视频本身的语言，没有就按 日、韩、英 的顺序；另有中文字幕时作译文放在下面（和平时的歌词一样）。
# 用 yt-dlp 读字幕列表，经反向 SOCKS 从家里的网络出去（OCI 的机房地址常被 YouTube 拦）；每支视频取一次存 music_mv_subs，
# 没有字幕的 7 天后再看一次。一次最多取两种语言：连着取多种会被 YouTube 限流（429）。
SUBS_RETRY = timedelta(days=7)
_ZH = ("zh-Hans", "zh-CN", "zh", "zh-SG", "zh-Hant", "zh-TW", "zh-HK")
_ORIG_ORDER = ("ja", "ko", "en")
_NOISE = re.compile(r"^[\[\(（【♪♫\s]*(音楽|music|歌声|拍手|applause|笑)?[\]\)）】♪♫\s]*$", re.I)


def _pick(langs: list[str], want: str) -> str | None:
    want = (want or "").lower()
    return next((l for l in langs if l.lower() == want), None) or next((l for l in langs if l.lower().split("-")[0] == want.split("-")[0] and want), None)


def guess_lang(text: str) -> str | None:
    """按文字看是哪种语言：有谚文是韩语，有假名是日语，只有汉字是中文，拉丁字母为主是英语。"""
    text = str(text or "")
    hangul = len(re.findall(r"[\uac00-\ud7af]", text))
    kana = len(re.findall(r"[\u3040-\u30ff]", text))
    han = len(re.findall(r"[\u4e00-\u9fff]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    total = hangul + kana + han + latin
    if not total:
        return None
    if hangul / total > 0.08:
        return "ko"
    if kana / total > 0.05:
        return "ja"
    if han / total > 0.3:
        return "zh"
    return "en" if latin / total > 0.6 else None


def pick_langs(langs: list[str], video_lang: str | None, hint: str | None = None) -> tuple[str | None, str | None]:
    """从上传者的字幕里挑原文和中文译文。原文先看 hint（按曲库歌词或歌名猜的语言：MV 的语言标注常不对，
    《How Sweet》标的是英语，歌词其实大半是韩语），再看视频标的语言，再按 日、韩、英。"""
    langs = [l for l in langs if l != "live_chat"]
    if not langs:
        return None, None
    orig = (_pick(langs, hint) if hint else None) or (_pick(langs, video_lang) if video_lang else None) \
        or next((p for w in _ORIG_ORDER if (p := _pick(langs, w))), None) or langs[0]
    zh = None if orig.lower().startswith("zh") else next((l for z in _ZH for l in langs if l.lower() == z.lower()), None)
    return orig, zh


def parse_json3(data: dict[str, Any]) -> list[dict[str, Any]]:
    """YouTube 的 json3 字幕 → 歌词行 [{t 毫秒, d 毫秒, text}]。空行、只有 [音楽] 这类标注的行丢掉。"""
    out = []
    for e in data.get("events") or []:
        text = "".join(s.get("utf8", "") for s in e.get("segs") or []).replace("\n", " ").strip()
        if not text or _NOISE.match(text):
            continue
        out.append({"t": int(e.get("tStartMs") or 0), "d": int(e.get("dDurationMs") or 0), "text": text[:300]})
    return out


def merge(orig: list[dict[str, Any]], zh: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把中文那一行按时间对到原文那一行下面（同一时刻起，或相差不到 0.4 秒）。"""
    out, j = [], 0
    for ln in orig:
        while j < len(zh) and zh[j]["t"] < ln["t"] - 400:
            j += 1
        row = dict(ln)
        if j < len(zh) and abs(zh[j]["t"] - ln["t"]) <= 400 and zh[j]["text"] != ln["text"]:
            row["sub"] = zh[j]["text"]
        out.append(row)
    return out


def _ytdlp_subs(video_id: str, proxy: str) -> dict[str, Any]:
    import yt_dlp  # 只有取字幕时才用，免得拖慢启动
    opts = {"skip_download": True, "quiet": True, "no_warnings": True, "socket_timeout": 20, "noplaylist": True}
    if proxy:
        opts["proxy"] = proxy
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
    subs = info.get("subtitles") or {}
    return {"language": info.get("language"),
            "tracks": {lang: next((f["url"] for f in fmts if f.get("ext") == "json3"), None) for lang, fmts in subs.items()}}


async def fetch_subs(video_id: str, proxy: str, hint: str | None = None, transport: Any = None) -> dict[str, Any]:
    """去 YouTube 取这支视频的字幕。返回 {lang, sub_lang, lines}；没有上传者字幕时 lines 为空。hint 是猜的原文语言。"""
    import asyncio

    import httpx
    meta = await asyncio.to_thread(_ytdlp_subs, video_id, proxy)
    orig, zh = pick_langs([l for l, u in meta["tracks"].items() if u], meta.get("language"), hint)
    if not orig:
        return {"lang": None, "sub_lang": None, "lines": []}
    kw: dict[str, Any] = {"transport": transport} if transport is not None else ({"proxy": proxy} if proxy else {})
    async with httpx.AsyncClient(timeout=20, trust_env=False, **kw) as http:
        got = {}
        for lang in [l for l in (orig, zh) if l]:
            r = await http.get(meta["tracks"][lang])
            r.raise_for_status()
            got[lang] = parse_json3(r.json())
    lines = merge(got[orig], got.get(zh) or []) if zh else got[orig]
    return {"lang": orig, "sub_lang": zh if zh and any("sub" in ln for ln in lines) else None, "lines": lines}


def _subs_cached(row: Any, now: datetime) -> dict[str, Any] | None:
    if row and (row["lines"] or now - row["checked_at"] < SUBS_RETRY):
        lines = json.loads(row["lines"]) if isinstance(row["lines"], str) else row["lines"]
        return {"lang": row["lang"], "sub_lang": row["sub_lang"], "lines": lines, "synced": bool(lines)}
    return None


async def subtitles(conn: asyncpg.Connection, video_id: str, fetch: Any, now: datetime | None = None) -> dict[str, Any]:
    """这支视频的字幕歌词：存过的直接用；没取过、或上次没有且过了 7 天的去取。取不到（网络、YouTube 出错）时如实说。"""
    if not VIDEO_RE.match(video_id):
        raise ValueError("视频编号不对")
    now = now or datetime.now(timezone.utc)
    row = await conn.fetchrow("SELECT lang, sub_lang, lines, checked_at FROM music_mv_subs WHERE video_id=$1", video_id)
    cached = _subs_cached(row, now)
    if cached is not None:
        return cached
    try:
        got = await fetch(video_id)
    except Exception as exc:  # noqa: BLE001  YouTube 那边什么错都有可能：不存，下次再试
        return {"lang": None, "sub_lang": None, "lines": [], "synced": False, "error": f"取字幕没成：{type(exc).__name__}"}
    await conn.execute("""INSERT INTO music_mv_subs(video_id, lang, sub_lang, lines, checked_at) VALUES ($1, $2, $3, $4, $5)
                          ON CONFLICT (video_id) DO UPDATE SET lang=EXCLUDED.lang, sub_lang=EXCLUDED.sub_lang, lines=EXCLUDED.lines,
                                checked_at=EXCLUDED.checked_at""", video_id, got["lang"], got["sub_lang"], got["lines"], now)
    return got | {"synced": bool(got["lines"])}


async def subtitles_with_pool(pool: asyncpg.Pool, video_id: str, fetch: Any, now: datetime | None = None) -> dict[str, Any]:
    """与 subtitles 语义一致，但先释放 PG 连接再调 yt-dlp 抓字幕，拿到后再短借连接落库。"""
    if not VIDEO_RE.match(video_id):
        raise ValueError("视频编号不对")
    now = now or datetime.now(timezone.utc)
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT lang, sub_lang, lines, checked_at FROM music_mv_subs WHERE video_id=$1", video_id)
    cached = _subs_cached(row, now)
    if cached is not None:
        return cached
    try:
        got = await fetch(video_id)
    except Exception as exc:  # noqa: BLE001  YouTube 那边什么错都有可能：不存，下次再试
        return {"lang": None, "sub_lang": None, "lines": [], "synced": False, "error": f"取字幕没成：{type(exc).__name__}"}
    async with pool.acquire() as conn:
        await conn.execute("""INSERT INTO music_mv_subs(video_id, lang, sub_lang, lines, checked_at) VALUES ($1, $2, $3, $4, $5)
                              ON CONFLICT (video_id) DO UPDATE SET lang=EXCLUDED.lang, sub_lang=EXCLUDED.sub_lang, lines=EXCLUDED.lines,
                                    checked_at=EXCLUDED.checked_at""", video_id, got["lang"], got["sub_lang"], got["lines"], now)
    return got | {"synced": bool(got["lines"])}
