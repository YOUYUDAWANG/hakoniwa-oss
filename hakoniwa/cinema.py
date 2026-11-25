"""放映厅（2026-11-16）：箱庭里看自己的影视库，接同一台 cloud_server 上的 Emby。

用户 2026-11-16：「开始做吧  主要在mac浏览器」（之前问的是「往箱庭里面加入播放器 可以播放我的影视库资源」）。
下面的做法是 agent 定的，用户没逐条定：
- 片库、海报、进度都以 Emby 为准，箱庭不另存一份。进度写回 Emby 的用户数据，电视、Infuse 上接着看是同一份。
- 播放：Emby 的片子是 115 STRM。服务端带上浏览器自己的 User-Agent 去要跳转（Emby → P115StrmHelper → 115 CDN），
  把 CDN 地址 302 交给浏览器的 <video>，视频不经过 cloud_server、也不经过 Cloudflare。CDN 地址和 UA 绑定、不给跨域，
  所以只能用原生 <video src>，不能用 MSE / hls.js。
- 浏览器放不了的（音轨只有 DTS / TrueHD / AC3 / EAC3、MPEG-2 视频、原盘）不在 cloud_server 上转码（ARM 没显卡，转出来还要走
  Cloudflare），交给 Mac 上的 IINA / Infuse：给它们 STRM 里那条公开的跳转地址（只带 pickcode，不带任何密钥）。
- 2026-11-16 在 Mac 的 Chrome 156 上实测：10-bit HEVC + FLAC、HEVC + AAC、H.264 + AAC 的 MKV 都能直接放；AC3/EAC3 不行。
- 字幕：文字字幕（SRT、ASS、内嵌 subrip）由 Emby 转成 WebVTT，经箱庭同源给 <track>；图片字幕（PGS、DVD）浏览器画不了。
"""

from __future__ import annotations

import re
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

TICKS = 10_000_000                     # Emby 的时间单位：100 纳秒
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")   # Emby 的条目编号是数字，版本编号形如 mediasource_22113 或一串十六进制
VIDEO_OK = {"h264", "hevc", "h265", "av1", "vp9", "vp8"}
AUDIO_OK = {"aac", "mp3", "opus", "flac", "vorbis", "alac", "pcm_s16le", "pcm_s24le", "pcm_f32le"}
CONTAINER_OK = {"mkv", "matroska", "mp4", "m4v", "mov", "webm"}
TEXT_SUBS = {"srt", "subrip", "ass", "ssa", "webvtt", "vtt", "mov_text", "text", "sub"}
AUDIO_NAMES = {"dts": "DTS", "truehd": "TrueHD", "ac3": "AC3", "eac3": "EAC3", "pcm_bluray": "蓝光 PCM", "dca": "DTS"}
SORTS = {
    "added": ("DateCreated,SortName", "Descending"),
    "name": ("SortName", "Ascending"),
    "year": ("ProductionYear,PremiereDate,SortName", "Descending"),
    "rating": ("CommunityRating,SortName", "Descending"),
}
HIDDEN_VIEWS = {"music", "boxsets", "playlists", "livetv"}
IMAGE_KINDS = {"Primary", "Backdrop", "Thumb", "Logo"}
SUB_FORMATS = {"vtt": "text/vtt", "ass": "text/x-ssa", "srt": "application/x-subrip"}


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
    return Conf(url=str(getattr(settings, "emby_url", "") or "").rstrip("/"), key=key,
                user=str(getattr(settings, "emby_user", "") or ""), public_hosts=hosts)


def check_id(value: str) -> str:
    v = str(value or "")
    if not ID_RE.match(v):
        raise CinemaError("编号不对")
    return v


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


def pick_source(item: dict[str, Any]) -> dict[str, Any] | None:
    """多版本的片子（同一部电影 1080p 和 4K）：先挑浏览器能放的。"""
    sources = item.get("MediaSources") or []
    if not sources:
        return None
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


def card(it: dict[str, Any], *, wide: bool = False) -> dict[str, Any]:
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
    out = {
        "id": iid, "type": kind, "name": it.get("Name") or "", "year": it.get("ProductionYear"),
        "poster": poster, "still": still,
        # 影院布局（2026-11-16 用户选的 B）：焦点停在哪张卡上，背景就换成它的剧照、左边换成它的 Logo 和简介
        "backdrop": _backdrop(it), "logo": _logo(it), "overview": overview[:280], "score": score,
        "genres": (it.get("Genres") or [])[:3], "rating": it.get("CommunityRating"),
        "progress": progress(it.get("UserData"), it.get("RunTimeTicks")),
    }
    if kind == "Episode":
        out |= {"series": it.get("SeriesName") or "", "series_id": it.get("SeriesId"),
                "season": it.get("ParentIndexNumber"), "episode": it.get("IndexNumber")}
    if kind == "Series":
        out["unplayed"] = (it.get("UserData") or {}).get("UnplayedItemCount")
    return out


def episode_row(it: dict[str, Any]) -> dict[str, Any]:
    src = pick_source(it)
    c = compat(src)
    return card(it, wide=True) | {
        "overview": split_overview(it.get("Overview"))[0][:400],
        "runtime": round(int(it.get("RunTimeTicks") or 0) / TICKS) or None,
        "playable": c["ok"], "why": c["why"],
    }


def item_label(it: dict[str, Any]) -> str:
    if it.get("Type") == "Episode":
        s, e = it.get("ParentIndexNumber"), it.get("IndexNumber")
        num = f"S{s:02d}E{e:02d}" if isinstance(s, int) and isinstance(e, int) else ""
        return " ".join(x for x in (it.get("SeriesName") or "", num, it.get("Name") or "") if x)
    return str(it.get("Name") or "")


# ---------- 客户端 ----------

_USER: dict[str, Any] = {"key": "", "at": 0.0, "id": "", "name": ""}

FIELDS_LIST = ("ProductionYear,PremiereDate,ImageTags,BackdropImageTags,UserData,RunTimeTicks,ParentBackdropImageTags,SeriesPrimaryImageTag,"
               "Overview,Genres,CommunityRating,ParentLogoItemId,ParentLogoImageTag,ParentThumbItemId,ParentThumbImageTag")


class Client:
    def __init__(self, conf: Conf, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 20.0):
        if not conf.ready:
            raise CinemaOff("还没接上影视库")
        self.conf = conf
        self.transport = transport
        self.http = httpx.AsyncClient(base_url=conf.url + "/emby", transport=transport, timeout=timeout,
                                      headers={"X-Emby-Token": conf.key})

    async def __aenter__(self) -> "Client":
        return self

    async def __aexit__(self, *exc: Any) -> None:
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
        """记进度用哪个 Emby 用户：配了名字就用它，没配就用最近活跃的那个。缓存 10 分钟。"""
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

    async def views(self, uid: str) -> list[dict[str, Any]]:
        items = (await self.get(f"/Users/{uid}/Views")).get("Items") or []
        return [{"id": str(v["Id"]), "name": v.get("Name") or "", "kind": v.get("CollectionType") or ""}
                for v in items if (v.get("CollectionType") or "") not in HIDDEN_VIEWS]

    async def home(self) -> dict[str, Any]:
        uid = await self.user_id()
        views = await self.views(uid)
        resume = await self.get(f"/Users/{uid}/Items/Resume", MediaTypes="Video", Limit=16, Fields=FIELDS_LIST,
                                EnableImageTypes="Primary,Backdrop,Thumb,Logo")
        nextup = await self.get("/Shows/NextUp", UserId=uid, Limit=16, Fields=FIELDS_LIST, EnableImageTypes="Primary,Backdrop,Thumb,Logo")
        shelves = []
        for v in views:
            latest = await self.get(f"/Users/{uid}/Items/Latest", ParentId=v["id"], Limit=18, Fields=FIELDS_LIST, GroupItems="true")
            if latest:
                shelves.append(v | {"items": [card(x) for x in latest]})
        seen = {x["Id"] for x in resume.get("Items") or []}
        nxt = [card(x, wide=True) for x in nextup.get("Items") or [] if x.get("Id") not in seen]
        return {"user": _USER["name"], "views": views,
                "continue": [card(x, wide=True) for x in resume.get("Items") or []] + nxt[:8],
                "shelves": shelves}

    async def library(self, view_id: str, sort: str, offset: int, size: int) -> dict[str, Any]:
        uid = await self.user_id()
        by, order = SORTS.get(sort, SORTS["added"])
        r = await self.get(f"/Users/{uid}/Items", ParentId=check_id(view_id), Recursive="true", IncludeItemTypes="Movie,Series,Video",
                           SortBy=by, SortOrder=order, StartIndex=offset, Limit=size, Fields=FIELDS_LIST, EnableImageTypes="Primary,Backdrop,Logo")
        return {"items": [card(x) for x in r.get("Items") or []], "total": r.get("TotalRecordCount") or 0, "offset": offset}

    async def search(self, q: str) -> dict[str, Any]:
        uid = await self.user_id()
        r = await self.get(f"/Users/{uid}/Items", SearchTerm=q[:80], Recursive="true", IncludeItemTypes="Movie,Series,Episode",
                           Limit=40, Fields=FIELDS_LIST, EnableImageTypes="Primary,Backdrop,Thumb,Logo")
        return {"items": [card(x, wide=x.get("Type") == "Episode") for x in r.get("Items") or []]}

    async def item(self, item_id: str) -> dict[str, Any]:
        uid = await self.user_id()
        iid = check_id(item_id)
        it = await self.get(f"/Users/{uid}/Items/{iid}", Fields="MediaSources,Overview,Genres,People,Studios,Taglines,Path,ChildCount")
        kind = it.get("Type")
        overview, score = split_overview(it.get("Overview"))
        out = card(it) | {
            "overview": overview, "score": score, "original": it.get("OriginalTitle") or "",
            "genres": (it.get("Genres") or [])[:4], "rating": it.get("CommunityRating"),
            "official": it.get("OfficialRating"), "tagline": (it.get("Taglines") or [None])[0],
            "child_count": it.get("ChildCount"),
            "runtime": round(int(it.get("RunTimeTicks") or 0) / TICKS) or None,
            "people": [p.get("Name") for p in (it.get("People") or []) if p.get("Type") in ("Actor", "Director")][:8],
        }
        if kind == "Series":
            seasons = (await self.get(f"/Shows/{iid}/Seasons", UserId=uid, Fields="UserData")).get("Items") or []
            out["seasons"] = [{"id": str(s["Id"]), "name": s.get("Name") or "", "index": s.get("IndexNumber"),
                               "unplayed": (s.get("UserData") or {}).get("UnplayedItemCount")} for s in seasons]
            nxt = (await self.get("/Shows/NextUp", UserId=uid, SeriesId=iid, Limit=1, Fields=FIELDS_LIST)).get("Items") or []
            out["next"] = card(nxt[0], wide=True) | {"label": item_label(nxt[0])} if nxt else None
            want = (nxt[0].get("SeasonId") if nxt else None) or (out["seasons"][0]["id"] if out["seasons"] else None)
            out["season_id"] = str(want) if want else None
            out["episodes"] = await self.episodes(iid, str(want)) if want else []
        else:
            src = pick_source(it)
            c = compat(src)
            out |= {"playable": c["ok"], "why": c["why"], "image_subs_only": image_subs_only(src),
                    "versions": len(it.get("MediaSources") or [])}
        return out

    async def episodes(self, series_id: str, season_id: str) -> list[dict[str, Any]]:
        uid = await self.user_id()
        r = await self.get(f"/Shows/{check_id(series_id)}/Episodes", UserId=uid, SeasonId=check_id(season_id),
                           Fields="MediaSources,Overview," + FIELDS_LIST)
        return [episode_row(x) for x in r.get("Items") or []]

    async def play_info(self, item_id: str) -> dict[str, Any]:
        """开播要的：用哪个版本、浏览器能不能放、从哪接着看、有哪些字幕、外部播放器的地址、下一集。"""
        uid = await self.user_id()
        iid = check_id(item_id)
        it = await self.get(f"/Users/{uid}/Items/{iid}", Fields="MediaSources,Path")
        if it.get("Type") not in ("Movie", "Episode", "Video", "MusicVideo"):
            raise CinemaError("这一项不是能放的片子")
        src = pick_source(it)
        if not src:
            raise CinemaError("这一项没有可放的文件")
        c = compat(src)
        prog = progress(it.get("UserData"), it.get("RunTimeTicks"))
        start = prog["position"] if not prog["played"] and prog["position"] > 0 else 0
        out = {
            "id": iid, "label": item_label(it), "name": it.get("Name") or "", "type": it.get("Type"),
            "source": str(src.get("Id") or ""), "container": str(src.get("Container") or "mkv").lower(),
            "playable": c["ok"], "why": c["why"], "audio": c["audio"],
            "image_subs_only": image_subs_only(src), "dv_profile": dv_profile(src),
            "subtitles": subtitles(src), "start": start,
            "duration": prog["duration"], "external": external_url(src),
            "backdrop": _img(str(it.get("ParentBackdropItemId") or iid), "Backdrop",
                             (it.get("BackdropImageTags") or it.get("ParentBackdropImageTags") or [None])[0], 1600),
            "next": None,
        }
        if it.get("Type") == "Episode" and it.get("SeriesId"):
            eps = (await self.get(f"/Shows/{it['SeriesId']}/Episodes", UserId=uid, Fields="UserData")).get("Items") or []
            ids = [str(e.get("Id")) for e in eps]
            if iid in ids and ids.index(iid) + 1 < len(ids):
                n = eps[ids.index(iid) + 1]
                out["next"] = {"id": str(n["Id"]), "label": item_label(n)}
        return out

    async def resolve(self, item_id: str, source_id: str, container: str, user_agent: str) -> str:
        """带浏览器的 UA 沿着跳转走（Emby → P115StrmHelper），拿到第一个不是自己家的地址（115 CDN）就停，交给浏览器。"""
        iid = check_id(item_id)
        cont = container if container.isalnum() and len(container) <= 8 else "mkv"
        url = f"{self.conf.url}/emby/videos/{iid}/stream.{cont}"
        params: dict[str, Any] | None = {"Static": "true", "MediaSourceId": check_id(source_id)}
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
        r = await self._req("GET", f"/Videos/{check_id(item_id)}/{check_id(source_id)}/Subtitles/{int(index)}/Stream.{fmt}")
        body = r.content
        if fmt == "vtt" and not body.lstrip().startswith(b"WEBVTT"):
            raise CinemaError("字幕转不成浏览器认得的格式")
        return body

    async def image(self, item_id: str, kind: str, width: int, tag: str) -> tuple[bytes, str]:
        if kind not in IMAGE_KINDS:
            raise CinemaError("图片类型不对")
        r = await self._req("GET", f"/Items/{check_id(item_id)}/Images/{kind}",
                            params={"maxWidth": max(80, min(1920, int(width))), "quality": 88, "tag": tag or None})
        ctype = r.headers.get("content-type", "")
        if not ctype.startswith("image/"):
            raise CinemaError("没有这张图")
        return r.content, ctype

    async def save_progress(self, item_id: str, seconds: float, *, finished: bool = False) -> dict[str, Any]:
        """把看到哪儿写进 Emby 的用户数据。看完了记成已看、位置清零。"""
        uid = await self.user_id()
        iid = check_id(item_id)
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
        await self._req("POST" if played else "DELETE", f"/Users/{uid}/PlayedItems/{iid}")
        return {"ok": True, "id": iid, "played": bool(played)}

    async def brief(self, item_id: str) -> dict[str, Any]:
        """记观看用的片名、集数、片长：从 Emby 取，不信浏览器传的。"""
        uid = await self.user_id()
        it = await self.get(f"/Users/{uid}/Items/{check_id(item_id)}")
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


# ---------- 观看记录（2026-11-16 需求说明：「做吧」——看过的片子记进箱庭，助手知道在看什么） ----------
# 只有这里读写 cinema_watches（规范 4：一种数据一个出处）。助手的脉搏、「这天」、回忆都调下面这几个函数。

WATCH_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
PLAYERS = {"browser", "iina", "infuse"}
COUNT_AFTER = 60          # 看了不到 1 分钟、又没看完的，不算看过（点开就关、试一下格式）


async def record_watch(conn: Any, owner: str, watch_id: str, item_id: str, brief_fn: Any, *,
                       watched: float = 0, position: float = 0, finished: bool = False, player: str = "browser") -> dict[str, Any]:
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
        await conn.execute("""UPDATE cinema_watches SET watched = GREATEST(watched, $2), position = $3,
                              finished = finished OR $4, updated_at = now() WHERE watch_id = $1""",
                           watch_id, watched, position, finished)
        return {"recorded": True, "new": False}
    b = await brief_fn()
    await conn.execute("""INSERT INTO cinema_watches(owner, watch_id, item_id, series_id, kind, title, episode_label, year,
                                                     duration, watched, position, finished, player)
                          VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13) ON CONFLICT (watch_id) DO NOTHING""",
                       owner, watch_id, iid, b["series_id"], b["kind"], b["title"], b["episode_label"], b["year"],
                       float(b["duration"] or 0), watched, position, finished, player)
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


async def watching_now(conn: Any, now: Any, *, hours: float = 2) -> str:
    """脉搏里的一句：正在看（2 分钟内还在记进度）或者近 2 小时看过的那一部。没有就空。"""
    from datetime import timedelta
    r = await conn.fetchrow("""SELECT title, episode_label, watched, finished, player, updated_at FROM cinema_watches
                               WHERE updated_at >= $1 AND title <> '' ORDER BY updated_at DESC, id DESC LIMIT 1""",
                            now - timedelta(hours=hours))
    if not r or not _counts(r) and (now - r["updated_at"]).total_seconds() > 120:
        return ""
    live = r["player"] == "browser" and not r["finished"] and (now - r["updated_at"]).total_seconds() <= 120
    return (f"正在看：{watch_label(r)}" if live else f"近{int(hours)}h看过：{watch_line(r)}")[:120]


async def day_watches(conn: Any, start: Any, end: Any, *, limit: int = 10) -> list[str]:
    """那天看了什么，一行一部（同一集看了几次并成一行）。"""
    rows = await conn.fetch("""SELECT title, episode_label, player, max(watched) AS watched, bool_or(finished) AS finished, max(started_at) AS last
                               FROM cinema_watches WHERE started_at >= $1 AND started_at < $2 AND title <> ''
                               GROUP BY title, episode_label, player ORDER BY last""", start, end)
    return [watch_line(r) for r in rows if _counts(r)][:limit]


async def recall_hits(conn: Any, hit: Any, q: str, *, on: Any = None, cap: int = 6) -> list[dict[str, Any]]:
    """回忆里的「看过的片子」：按片名、集名找；on 只看那一天。hit 是回忆那边的匹配函数。"""
    rows = await conn.fetch("""SELECT title, episode_label, player, watched, finished, started_at FROM cinema_watches
                               WHERE title <> '' ORDER BY started_at DESC LIMIT 3000""")
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
        if not _counts(r) or (on and r["started_at"] and r["started_at"].date() != on):
            continue
        key = (r["title"], r["episode_label"])
        if key in seen:
            seen[key]["times"] += 1
            continue
        if hit(f"{r['title']} {r['episode_label']}", q):
            seen[key] = {"row": r, "times": 1}
    out = []
    for (title, ep), v in list(seen.items())[:cap]:
        r = v["row"]
        day = r["started_at"].date().isoformat() if r["started_at"] else None
        out.append({"domain": "cinema", "ref": f"cinema:{title}|{ep}", "on_date": day,
                    "excerpt": f"{watch_line(r)}，最近 {day or '?'}" + (f"，看过 {v['times']} 次" if v["times"] > 1 else ""),
                    "trust": "sensor_observed"})
    return out


# ---------- 路由（规范 7：认证、作用域、异常翻译、审计都交给 server.api） ----------

def routes() -> list[Any]:
    from starlette.requests import Request
    from starlette.responses import JSONResponse, RedirectResponse, Response
    from starlette.routing import Route

    from . import http_core as _hc

    _hc.register_error(CinemaOff, 409, "cinema_off")
    _hc.register_error(CinemaError, 502, "cinema")

    def client() -> Client:
        return Client(load(_hc.state.settings), transport=getattr(_hc.state, "cinema_transport", None))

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
            out = await c.home()
        # 他从「继续观看」里拿掉的不列（只在箱庭里藏，Emby 的进度不动）
        async with _hc.state.pool.acquire() as conn:
            hidden = {r["item_id"] for r in await conn.fetch("SELECT item_id FROM cinema_continue_hidden WHERE owner=$1", who.actor)}
        if hidden:
            out["continue"] = [x for x in out.get("continue") or [] if x.get("id") not in hidden]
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
        iid = check_id(str(b.get("id") or ""))
        async with _hc.state.pool.acquire() as conn:
            if bool(b.get("hide", True)):
                await conn.execute("INSERT INTO cinema_continue_hidden (owner, item_id) VALUES ($1, $2) ON CONFLICT DO NOTHING", who.actor, iid)
            else:
                await conn.execute("DELETE FROM cinema_continue_hidden WHERE owner=$1 AND item_id=$2", who.actor, iid)
        return JSONResponse({"ok": True, "id": iid, "hidden": bool(b.get("hide", True))})

    async def library(request: Request, who: Any) -> Response:
        async with client() as c:
            return JSONResponse(await c.library(request.path_params["view_id"], request.query_params.get("sort") or "added",
                                                num(request, "offset", 0, 100_000), max(1, num(request, "size", 60, 120))))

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
            return JSONResponse(await c.play_info(request.path_params["item_id"]))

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
                await conn.execute("DELETE FROM cinema_continue_hidden WHERE owner=$1 AND item_id=$2", who.actor, iid)
            # 这一次看了多久记进箱庭（浏览器满 30 秒才带 watch 编号来；Emby 进度先写，记录没记上不影响进度）
            if b.get("watch"):
                async with _hc.state.pool.acquire() as conn:
                    out["watch"] = await record_watch(conn, who.actor, str(b["watch"]), iid, lambda: c.brief(iid),
                                                      watched=watched, position=seconds, finished=finished)
        return JSONResponse(out)

    async def opened(request: Request, who: Any) -> Response:
        """交给 IINA / Infuse 放的：只知道打开了，记一行。"""
        b = await _hc._body(request)
        iid = str(b.get("id") or "")
        async with client() as c, _hc.state.pool.acquire() as conn:
            out = await record_watch(conn, who.actor, str(b.get("watch") or ""), iid, lambda: c.brief(iid),
                                     player=str(b.get("player") or ""))
        return JSONResponse(out)

    api = _hc.api
    return [
        Route("/api/cinema", api("read")(home)),
        Route("/api/cinema/library/{view_id}", api("read")(library)),
        Route("/api/cinema/search", api("read")(search)),
        Route("/api/cinema/item/{item_id}", api("read")(item)),
        Route("/api/cinema/episodes/{series_id}/{season_id}", api("read")(episodes)),
        Route("/api/cinema/play/{item_id}", api("read")(play)),
        Route("/api/cinema/stream/{item_id}/{source_id}", api("read")(stream)),
        Route("/api/cinema/sub/{item_id}/{source_id}/{index:int}.{fmt}", api("read")(subtitle)),
        Route("/api/cinema/img/{item_id}/{kind}", api("read")(image)),
        Route("/api/cinema/progress", api("write", owner_only=True, audit_writes=False)(save), methods=["POST"]),
        Route("/api/cinema/opened", api("write", owner_only=True)(opened), methods=["POST"]),
        Route("/api/cinema/played", api("write", owner_only=True)(played), methods=["POST"]),
        Route("/api/cinema/continue/hide", api("write", owner_only=True)(continue_hide), methods=["POST"]),
    ]
