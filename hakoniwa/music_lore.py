"""听歌时她能查到出处的背景资料（2026-11-11，高智能重塑第三版第 5 块）。

只对接对机房 IP 开放、返回结构化 JSON 的公开接口，不抓萌娘百科的 HTML（萌娘对机房 IP 有 Cloudflare 403）：
1. 维基百科 MediaWiki API（日、中、英）：歌曲页（摘要加「制作背景」之类章节）、收录专辑页、歌手页摘要；
2. Bangumi 番组计划公开 API：动画歌、角色歌、乐队专辑条目；
3. VocaDB 公开 API：V 家歌曲的作者、演唱、发布日期、收录专辑。
每个来源都要带合规 User-Agent。取到的页面必须核对标题和歌手确实对得上这首歌才采用，对不上的丢掉；
每条资料带出处名称和网址；没给歌手时只采用维基上确实是歌曲页的条目，并标 title_only（只对上歌名，可能是同名的另一首），结果缓存在 music_lore_cache（有资料 30 天、没查到 3 天；所有来源都连不上时不缓存）。
没查到就是没查到：这里不会补任何程序自己编的话，她没有出处的东西只能说是印象。
song_key 把同名同歌手的不同版本（Live、Remaster、TV size、feat. 之类）归成同一首，也给听歌笔记（music_talk.py）用。
"""

from __future__ import annotations

import asyncio
import html
from html.parser import HTMLParser
import ipaddress
import json
import os
import re
import socket
import unicodedata
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator
from urllib.parse import urljoin, urlparse, urlsplit

import httpx

from . import domain_registry, music_match, viewer
from .config import get_settings

_FALLBACK_BLOCKED_HOSTS = frozenset({"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback", "metadata", "metadata.google.internal", "instance-data"})
_FALLBACK_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa", ".lan")
_FALLBACK_TEST_SUFFIXES = (".example", ".example.com", ".example.org", ".example.net", ".test", ".invalid")
_FALLBACK_GATE_RE = re.compile(r"cf-turnstile|challenges\.cloudflare\.com/turnstile|Attention Required!\s*\|\s*Cloudflare|<title>\s*Just a moment\.\.\.\s*</title>|\bg-recaptcha\b|\bh-captcha\b|verify\s+you\s+are\s+(?:a\s+)?human|请完成人机验证", re.I)


def _fallback_validate_public_url(url: str, *, allow_offline_test_host: bool = False) -> tuple[str, list[str]]:
    s = (url or "").strip()
    parts = urlsplit(s)
    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not s or len(s) > 2000 or scheme not in ("http", "https") or not host or parts.username or parts.password:
        raise ValueError("URL 不符合公开外网安全边界")
    if host in _FALLBACK_BLOCKED_HOSTS or any(host.endswith(suf) for suf in _FALLBACK_BLOCKED_SUFFIXES):
        raise ValueError(f"禁止访问内网或本机主机名：{host}")
    try:
        ip_obj = ipaddress.ip_address(host.strip("[]"))
        if not ip_obj.is_global:
            raise ValueError(f"禁止访问非公网地址：{ip_obj}")
        return s, [str(ip_obj)]
    except ValueError as exc:
        if "禁止访问" in str(exc):
            raise
    try:
        infos = socket.getaddrinfo(host, parts.port or (443 if scheme == "https" else 80), type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        if allow_offline_test_host and any(host.endswith(suf) for suf in _FALLBACK_TEST_SUFFIXES):
            return s, []
        raise ValueError(f"无法解析目标域名：{host}") from exc
    ips = []
    for info in infos:
        ip_str = str(info[4][0])
        if not ipaddress.ip_address(ip_str).is_global:
            raise ValueError(f"域名解析到非公网地址：{ip_str}")
        if ip_str not in ips:
            ips.append(ip_str)
    if not ips:
        raise ValueError(f"域名未解析出有效公网地址：{host}")
    return s, ips


def _fallback_is_gated_response(status_code: int, body: str = "", headers: Any = None) -> bool:
    if status_code in (401, 403, 429) or status_code >= 500:
        return True
    if headers and "challenge" in str({str(k).lower(): str(v) for k, v in headers.items()}.get("cf-mitigated", "")).lower():
        return True
    return bool(_FALLBACK_GATE_RE.search(body or ""))


def _active_web_guard() -> tuple[Any, Any, type[Exception], int]:
    guard = domain_registry.get_web_guard()
    if guard is not None:
        return guard.validate_public_url_fn, guard.is_gated_response_fn, guard.blocked_error_cls, guard.max_redirect_hops
    return _fallback_validate_public_url, _fallback_is_gated_response, ValueError, 3

TTL_FOUND = timedelta(days=30)
TTL_EMPTY = timedelta(hours=6)
TTL_WEB = timedelta(days=7)
TIMEOUT = 8.0
MAX_FACTS = 14
SNIP = 210
WIKI = (("ja", "日语维基百科"), ("zh", "中文维基百科"), ("en", "英语维基百科"))
default_transport: httpx.AsyncBaseTransport | None = None   # 测试用：整个模块的联网都走这个


def _user_agent() -> str:
    # 只在发出资料请求时取联系方式，避免导入模块就固定整套进程配置。
    contact = os.environ.get("HAKONIWA_LORE_CONTACT") or get_settings().origin
    return f"HakoniwaNijika/1.0 ({contact}; personal music companion; httpx)"


# ---------- 归一化：同名同歌手的不同版本算同一首 ----------

_VER = re.compile(
    r"(?i)\b(?:live|ver|version|remaster(?:ed)?|mix|edit|size|instrumental|inst|off\s*vocal|acoustic|demo|remix|cover|karaoke|tv|full|short|"
    r"reprise|mono|stereo|bonus|deluxe|edition|session|unplugged|radio|original)\b|重制|重製|版|现场|現場|ライブ|リマスター|アニメ|カラオケ|伴奏|纯音乐|ミックス|バージョン|ヴァージョン|アレンジ")
_FEAT = re.compile(r"(?i)^\s*(?:feat|ft|featuring|with)\b\.?")
_FEAT_TAIL = re.compile(r"(?i)\s+(?:feat|ft|featuring)\.?\s.*$")
_TAIL_BRACKET = re.compile(r"\s*[\(\[【〔<]([^\)\]】〕>]*)[\)\]】〕>]\s*$")
_TAIL_DASH = re.compile(r"\s+[-–—~]\s*([^-–—~]*)$")


def strip_version(title: str) -> str:
    """去掉标题末尾的版本说明（括号里或「 - 」后面的 Live、Remaster、TV size、feat. 之类）。"""
    t = unicodedata.normalize("NFKC", title or "").strip()
    for _ in range(4):
        m = _TAIL_BRACKET.search(t)
        if m and t[:m.start()].strip() and (_VER.search(m.group(1)) or _FEAT.search(m.group(1)) or re.fullmatch(r"\s*\d{4}\s*", m.group(1))):
            t = t[:m.start()].strip()
            continue
        m = _TAIL_DASH.search(t)
        if m and t[:m.start()].strip() and _VER.search(m.group(1)):
            t = t[:m.start()].strip()
            continue
        break
    return _FEAT_TAIL.sub("", t).strip()


def artist_core(artist: str) -> str:
    t = unicodedata.normalize("NFKC", artist or "").strip()
    t = re.sub(r"(?i)\s*[\(\[【〔<]\s*(?:feat|ft|featuring)\b.*?[\)\]】〕>]", "", t)
    return _FEAT_TAIL.sub("", t).strip()


def norm(text: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text or "").casefold())


def song_key(title: str, artist: str) -> str:
    return f"{norm(strip_version(title))}|{norm(artist_core(artist))}"


domain_registry.register_music_analytics_providers(song_key_fn=song_key)


def _has(blob: str, needle: str) -> bool:
    return len(needle) >= 2 and needle in blob


def _either(a: str, b: str) -> bool:
    return bool(a and b) and (a == b or (min(len(a), len(b)) >= 2 and (a in b or b in a)))


def _title_match(page_core: str, target: str) -> bool:
    """放宽标题匹配：全等，或规范化包含/副标题容错（避免过严全等漏掉带副标题的条目）。"""
    if not page_core or not target:
        return False
    if page_core == target:
        return True
    shorter, longer = (page_core, target) if len(page_core) <= len(target) else (target, page_core)
    return len(shorter) >= 3 and len(shorter) * 2 >= len(longer) and shorter in longer


def _artist_tokens(artist: str) -> list[str]:
    """拆分合唱、斜杠、feat 等多歌手，任意一位对上即可。"""
    toks = [t for t in music_match.artist_keys(artist) if len(t) >= 2]
    core = norm(artist_core(artist))
    if core and len(core) >= 2 and core not in toks:
        toks.insert(0, core)
    return toks


def _artist_in_blob(blob: str, artist: str) -> bool:
    toks = _artist_tokens(artist)
    return any(_has(blob, t) for t in toks)


def _core_title(page_title: str) -> str:
    """页面标题去掉末尾的消歧括号，如「Lemon (米津玄師の曲)」。"""
    t = unicodedata.normalize("NFKC", page_title or "")
    t = re.sub(r"\s*[\(\[（【][^\)\]）】]*[\)\]）】]\s*$", "", t)
    return norm(strip_version(t))


def _snip(text: str, n: int = SNIP) -> str:
    t = re.sub(r"\s+", " ", text or "").strip()
    if len(t) <= n:
        return t
    cut = max(t.rfind(c, 0, n) for c in "。！？!?")
    if cut >= n // 2:
        return t[:cut + 1]
    cut = t.rfind(". ", 0, n)
    if cut >= n // 2:
        return t[:cut + 1]
    return t[:n].rstrip("，、；：, ") + "…"


def _fact(text: str, source: str, url: str, about: str, **extra: Any) -> dict[str, Any]:
    return {"text": text, "source": source, "url": url, "about": about, **extra}


# ---------- 维基百科 ----------

_ARTIST_KW = re.compile(r"(?i)歌手|バンド|ミュージシャン|アーティスト|シンガー|singer|band\b|musician|group|乐队|樂團|组合|組合|作曲家|rapper|音乐人|声優|声优|ユニット|duo|vocalist|artist|プロデューサー|composer|ボカロ|歌い手")
_SONG_KW = re.compile(r"(?i)シングル|\bsingle\b|曲|\bsong\b|单曲|單曲|歌|楽曲|ソング|ballad|\btrack\b")
_ALBUM_KW = re.compile(r"(?i)アルバム|\balbum\b|专辑|專輯|\bEP\b|サウンドトラック|soundtrack")
_SECTION_OK = re.compile(r"(?i)背景|制作|製作|创作|創作|由来|経緯|概要|收录|収録|录制|録音|歌詞|歌词|评价|評価|反响|反響|影响|影響|タイアップ|background|production|composition|recording|release|reception|legacy|writing|music video|lyrics|themes?")


def _kind(extract: str) -> str:
    head = re.sub(r"歌手|作曲家|歌詞|歌词", "", extract[:140])
    if _SONG_KW.search(head):
        return "song"
    if _ALBUM_KW.search(head):
        return "album"
    return "work"


async def _get(http: httpx.AsyncClient, url: str, **kw: Any) -> Any:
    r = await http.get(url, **kw)
    if r.status_code != 200:
        raise httpx.HTTPStatusError(f"HTTP {r.status_code}", request=r.request, response=r)
    return r.json()


async def _wiki_search(http: httpx.AsyncClient, lang: str, query: str) -> list[dict[str, Any]]:
    d = await _get(http, f"https://{lang}.wikipedia.org/w/api.php", params={
        "action": "query", "format": "json", "formatversion": "2", "generator": "search", "gsrsearch": query, "gsrlimit": "6",
        "gsrnamespace": "0", "prop": "extracts|info", "exintro": "1", "explaintext": "1", "exlimit": "max", "exchars": "900",
        "inprop": "url", "redirects": "1"})
    pages = (d.get("query") or {}).get("pages") or []
    return sorted([p for p in pages if isinstance(p, dict) and p.get("title")], key=lambda p: p.get("index") or 99)


async def _wiki_sections(http: httpx.AsyncClient, lang: str, pageid: int) -> list[tuple[str, str]]:
    d = await _get(http, f"https://{lang}.wikipedia.org/w/api.php", params={
        "action": "query", "format": "json", "formatversion": "2", "prop": "extracts", "explaintext": "1", "exsectionformat": "wiki",
        "exchars": "4000", "pageids": str(pageid)})
    pages = (d.get("query") or {}).get("pages") or []
    text = str(pages[0].get("extract") or "") if pages else ""
    parts = re.split(r"\n+=+\s*(.+?)\s*=+\s*\n", "\n" + text)
    out = []
    for i in range(1, len(parts) - 1, 2):
        body = parts[i + 1].strip()
        if body and _SECTION_OK.search(parts[i]):
            out.append((parts[i].strip(), body))
    return out


async def _wikipedia(http: httpx.AsyncClient, lang: str, label: str, title: str, artist: str, album: str) -> list[dict[str, Any]]:
    tn, an = norm(strip_version(title)), norm(artist_core(artist))
    bn = norm(strip_version(album))
    facts: list[dict[str, Any]] = []
    seen: set[int] = set()

    async def search(q: str) -> list[dict[str, Any]]:
        return await _wiki_search(http, lang, q)

    async def one(q: str, role: str) -> None:
        for p in await search(q):
            if p.get("pageid") in seen:
                continue
            extract, core = str(p.get("extract") or ""), _core_title(p["title"])
            blob = norm(extract)
            url, src = str(p.get("fullurl") or f"https://{lang}.wikipedia.org/?curid={p.get('pageid')}"), f"{label}《{p['title']}》"
            if role == "song":
                kind = _kind(extract)
                if not _title_match(core, tn) or not extract.strip():
                    continue
                if an and not _artist_in_blob(blob, artist):
                    continue
                if not an and kind != "song":
                    continue
                seen.add(p.get("pageid"))
                facts.append(_fact(_snip(extract), src, url, kind if kind != "work" else "song"))
                try:
                    for head, body in (await _wiki_sections(http, lang, int(p["pageid"])))[:3]:
                        facts.append(_fact(f"〔{head}〕" + _snip(body, 190), src, url, "song", section=head))
                except (httpx.HTTPError, ValueError, KeyError):
                    pass   # 章节拿不到不影响摘要
                return
            if role == "album":
                if not _title_match(core, bn) or not extract.strip() or (an and not _artist_in_blob(blob, artist)) or not _ALBUM_KW.search(extract[:200]):
                    continue
                seen.add(p.get("pageid"))
                facts.append(_fact("所在专辑：" + _snip(extract), src, url, "album"))
                return
            if not _title_match(core, an) or not extract.strip() or not _ARTIST_KW.search(extract[:200]) or _ALBUM_KW.search(extract[:60]):
                continue
            seen.add(p.get("pageid"))
            facts.append(_fact("关于歌手：" + _snip(extract), src, url, "artist"))
            return

    jobs = [one(f"{strip_version(title)} {artist_core(artist)}".strip(), "song")]
    if an and bn and bn != tn:
        jobs.append(one(f"{strip_version(album)} {artist_core(artist)}", "album"))
    if an:
        jobs.append(one(artist_core(artist), "artist"))
    res = await asyncio.gather(*jobs, return_exceptions=True)
    errs = [r for r in res if isinstance(r, Exception)]
    if errs and not facts:
        raise errs[0]
    return facts


# ---------- Bangumi 番组计划 ----------

_BGM_KEYS = ("发售日期", "发售日", "发行日期", "发行", "厂牌", "作词", "作曲", "编曲", "艺术家", "演唱", "歌手", "版本特点", "播放时长", "碟片数量")
_BGM_ARTIST_KEYS = ("艺术家", "歌手", "演唱", "主唱", "演出", "艺人", "作曲", "作词", "编曲")


def _bgm_text(v: Any) -> str:
    if isinstance(v, list):
        return "、".join(x for x in (_bgm_text(i.get("v") if isinstance(i, dict) else i) for i in v) if x)
    return str(v or "").strip()


async def _bangumi(http: httpx.AsyncClient, title: str, artist: str, album: str) -> list[dict[str, Any]]:
    tn, an, bn = norm(strip_version(title)), norm(artist_core(artist)), norm(strip_version(album))
    keywords = [strip_version(title)] + ([strip_version(album)] if bn and bn != tn and bn != an else [])
    facts: list[dict[str, Any]] = []
    seen: set[int] = set()
    for kw in keywords[:2]:
        r = await http.post("https://api.bgm.tv/v0/search/subjects", params={"limit": "8"}, json={"keyword": kw, "sort": "match", "filter": {"type": [3]}})
        if r.status_code != 200:
            raise httpx.HTTPStatusError(f"HTTP {r.status_code}", request=r.request, response=r)
        for s in (r.json().get("data") or []):
            sid = s.get("id")
            if not isinstance(sid, int) or sid in seen:
                continue
            info = {i.get("key"): _bgm_text(i.get("value")) for i in s.get("infobox") or [] if isinstance(i, dict)}
            names = [s.get("name"), s.get("name_cn")] + [x.strip() for x in re.split(r"[、,，/]", info.get("别名", "")) if x.strip()]
            cores = {norm(strip_version(str(n))) for n in names if n}
            about = "song" if any(_title_match(c, tn) for c in cores) else ("album" if bn and any(_title_match(c, bn) for c in cores) else "")
            if not about:
                continue
            blob = norm(" ".join(info.get(k, "") for k in _BGM_ARTIST_KEYS) + " " + str(s.get("summary") or "") + " " + str(s.get("name") or ""))
            if an and not _artist_in_blob(blob, artist):
                continue
            seen.add(sid)
            url, src = f"https://bgm.tv/subject/{sid}", f"Bangumi 番组计划《{s.get('name_cn') or s.get('name')}》"
            meta = "；".join(f"{k} {info[k]}" for k in _BGM_KEYS if info.get(k))
            if s.get("date") and not any(k in meta for k in ("发售日", "发行日期")):
                meta = (f"发售日期 {s['date']}；" + meta).rstrip("；")
            lead = "收录专辑条目：" if about == "album" else "条目："
            if meta:
                facts.append(_fact(lead + _snip(meta, 180), src, url, about))
            if str(s.get("summary") or "").strip():
                facts.append(_fact(_snip(str(s["summary"])), src, url, about))
    return facts


# ---------- VocaDB ----------

async def _vocadb(http: httpx.AsyncClient, title: str, artist: str, album: str) -> list[dict[str, Any]]:
    tn, an = norm(strip_version(title)), norm(artist_core(artist))
    d = await _get(http, "https://vocadb.net/api/songs", params={
        "query": strip_version(title), "maxResults": "6", "fields": "Artists,Names,Albums", "nameMatchMode": "Auto", "lang": "Japanese", "sort": "RatingScore"})
    facts: list[dict[str, Any]] = []
    for s in (d.get("items") or []):
        sid = s.get("id")
        if not isinstance(sid, int):
            continue
        names = [s.get("name"), s.get("defaultName")] + [n.get("value") for n in s.get("names") or [] if isinstance(n, dict)]
        cores = {norm(strip_version(str(n))) for n in names if n}
        if not any(_title_match(c, tn) for c in cores):
            continue
        who: list[str] = [str(s.get("artistString") or "")]
        producers, vocals = [], []
        for a in s.get("artists") or []:
            inner = a.get("artist") if isinstance(a.get("artist"), dict) else {}
            nm = str(a.get("name") or inner.get("name") or "")
            who += [nm] + [x for x in str(inner.get("additionalNames") or "").split(",") if x.strip()]
            cats = str(a.get("categories") or "") + " " + str(inner.get("artistType") or "")
            if not nm or a.get("isSupport"):
                continue
            if "Producer" in cats:
                producers.append(nm)
            elif "Vocalist" in cats or "Vocaloid" in cats or "UTAU" in cats or "Voice" in cats:
                vocals.append(nm)
        if an:
            toks = _artist_tokens(artist)
            if not any(_either(norm(w), tok) for w in who if w for tok in toks):
                continue
        bits = [f"《{s.get('name') or s.get('defaultName')}》", str(s.get("songType") or "")]
        if str(s.get("publishDate") or "")[:10]:
            bits.append(f"发布日期 {str(s['publishDate'])[:10]}")
        if producers:
            bits.append("制作 " + "、".join(producers[:3]))
        if vocals:
            bits.append("演唱 " + "、".join(vocals[:3]))
        albums = [str(a.get("name")) for a in s.get("albums") or [] if isinstance(a, dict) and a.get("name")]
        if albums:
            bits.append("收录于 " + "、".join(f"《{x}》" for x in albums[:3]))
        if isinstance(s.get("favoritedTimes"), int) and s["favoritedTimes"] > 0:
            bits.append(f"VocaDB 上 {s['favoritedTimes']} 人收藏")
        facts.append(_fact("；".join(b for b in bits if b), f"VocaDB《{s.get('name') or s.get('defaultName')}》", f"https://vocadb.net/S/{sid}", "song"))
        break                                                                       # 取最相关的一条就够
    return facts


# ---------- 汇总、缓存 ----------

async def fetch(title: str, artist: str = "", album: str = "", *, transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
    """不碰库，直接去各来源查一遍。返回 {facts, sources, errors}；各来源互不影响。"""
    jobs: list[tuple[str, Any]] = []
    async with httpx.AsyncClient(headers={"User-Agent": _user_agent(), "Accept": "application/json"}, timeout=httpx.Timeout(TIMEOUT), follow_redirects=True,
                                 transport=transport or default_transport) as http:
        for lang, label in WIKI:
            jobs.append((label, _wikipedia(http, lang, label, title, artist, album)))
        jobs.append(("VocaDB", _vocadb(http, title, artist, album)))
        jobs.append(("Bangumi 番组计划", _bangumi(http, title, artist, album)))
        results = await asyncio.gather(*(j for _, j in jobs), return_exceptions=True)
    facts: list[dict[str, Any]] = []
    errors: list[str] = []
    for (name, _), res in zip(jobs, results):
        if isinstance(res, BaseException):
            errors.append(f"{name}：{type(res).__name__}")
        else:
            facts += res[:5]
    seen_text: set[str] = set()
    uniq = []
    for f in facts:
        k = norm(f["text"])[:60]
        if k not in seen_text:
            seen_text.add(k)
            uniq.append(f)
    uniq = uniq[:MAX_FACTS]
    sources: list[dict[str, str]] = []
    for f in uniq:
        if f["url"] not in {s["url"] for s in sources}:
            sources.append({"name": f["source"], "url": f["url"]})
    return {"facts": uniq, "sources": sources, "errors": errors, "title_only": not norm(artist_core(artist))}


@asynccontextmanager
async def _use(db: Any) -> AsyncIterator[Any]:
    """db 可以是连接，也可以是连接池（联网那几秒不占着连接）。"""
    if hasattr(db, "acquire"):
        async with db.acquire() as conn:
            yield conn
    else:
        yield db


def _fresh(facts: list[Any], fetched_at: datetime, now: datetime) -> bool:
    return now - fetched_at < (TTL_FOUND if facts else TTL_EMPTY)


async def cached(db: Any, title: str, artist: str, *, now: datetime | None = None) -> dict[str, Any] | None:
    """只看缓存，不联网。没有或过期返回 None。"""
    key = song_key(title, artist)
    async with _use(db) as conn:
        r = await conn.fetchrow("SELECT title, artist, facts, sources, fetched_at FROM music_lore_cache WHERE song_key=$1", key)
    if not r:
        return None
    facts = r["facts"] if not isinstance(r["facts"], str) else json.loads(r["facts"])
    sources = r["sources"] if not isinstance(r["sources"], str) else json.loads(r["sources"])
    if not _fresh(facts, r["fetched_at"], now or datetime.now(timezone.utc)):
        return None
    return {"key": key, "title": r["title"], "artist": r["artist"], "facts": facts, "sources": sources, "errors": [], "cached": True,
            "title_only": not norm(artist_core(r["artist"])), "found": bool(facts), "fetched_at": r["fetched_at"].isoformat()}


async def lookup(db: Any | None, title: str, artist: str = "", album: str = "", *, transport: httpx.AsyncBaseTransport | None = None,
                 force: bool = False, now: datetime | None = None) -> dict[str, Any]:
    """查一首歌的背景资料：先看缓存，没有再联网；每条资料带出处。db 是连接或连接池，给 None 就不用缓存。"""
    title, artist, album = (title or "").strip()[:200], (artist or "").strip()[:200], (album or "").strip()[:200]
    if not title:
        raise ValueError("没有歌名")
    now = now or datetime.now(timezone.utc)
    if db is not None and not force:
        hit = await cached(db, title, artist, now=now)
        if hit:
            return hit
    got = await fetch(title, artist, album, transport=transport)
    out = {"key": song_key(title, artist), "title": title, "artist": artist, "facts": got["facts"], "sources": got["sources"], "errors": got["errors"],
           "title_only": got["title_only"], "cached": False, "found": bool(got["facts"]), "fetched_at": now.isoformat()}
    if db is not None and viewer.writes_allowed() and (got["facts"] or not got["errors"]):    # 全都连不上时不缓存，免得把「没查到」当成结论
        async with _use(db) as conn:
            await conn.execute(
                """INSERT INTO music_lore_cache(song_key, title, artist, facts, sources, fetched_at) VALUES ($1,$2,$3,$4,$5,$6)
                   ON CONFLICT (song_key) DO UPDATE SET title=EXCLUDED.title, artist=EXCLUDED.artist, facts=EXCLUDED.facts, sources=EXCLUDED.sources, fetched_at=EXCLUDED.fetched_at""",
                out["key"], title, artist, out["facts"], out["sources"], now)
    return out


def render(result: dict[str, Any], limit: int = 8) -> str:
    """给她看的一段：每条资料后面带出处和网址。没有资料返回空串。"""
    body = "\n".join(f"- {f['text']}（出处：{f['source']} {f['url']}）" for f in (result.get("facts") or [])[:limit])
    if body and result.get("title_only"):
        body = "（注意：没给歌手，只对上了歌名，可能是同名的另一首，先别当事实讲，问他是哪位唱的）\n" + body
    return body


# ---------- 曲绘等扩展检索：顺带取条目图与角色/作品资料、读公开网页正文 ----------

_HTML_STRIP_RE = re.compile(r"<(?:script|style|noscript|svg)[^>]*>.*?</(?:script|style|noscript|svg)>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_NEXT_DATA_RE = re.compile(r"<script[^>]*\bid=[\"']__NEXT_DATA__[\"'][^>]*>(.*?)</script>", re.I | re.S)
_OG_IMAGE_RE = re.compile(
    r"""<meta\b[^>]*\b(?:property|name)\s*=\s*["'](?:og:image|twitter:image)["'][^>]*\bcontent\s*=\s*["']([^"']+)["']""",
    re.I,
)
_OG_IMAGE_REV_RE = re.compile(
    r"""<meta\b[^>]*\bcontent\s*=\s*["']([^"']+)["'][^>]*\b(?:property|name)\s*=\s*["'](?:og:image|twitter:image)["']""",
    re.I,
)
_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0 Safari/537.36"
)
_YTIMG_HOSTS = ("i.ytimg.com", "img.youtube.com", "ytimg.com")
_NON_AUTHORITATIVE_REF_HOSTS = (
    "safebooru.org",
    "danbooru.donmai.us",
    "gelbooru.com",
    "yande.re",
    "zerochan.net",
    "moegirl.org.cn",
    "moegirl.uk",
    "vocadb.net",
    "wikia.nocookie.net",
    "fandom.com",
)
_BAD_REF_URL_TOKENS = (
    "gthumb",
    "no_image",
    "replace_this_image",
    "disambig",
    "question_book",
    "1x1",
    "pixel",
    "/favicon",
    "footer_logo",
    "header_logo",
    "/common/icon",
    "sprite",
    "/img/artist/main",
    "/icon_u/",
    "/profile_images/",
    "_thumb.",
    "/thumb/",
)


def _is_usable_ref_image_url(url: str) -> bool:
    u = str(url or "").strip()
    if not u.startswith(("http://", "https://")) or len(u) > 1000:
        return False
    parsed = urlparse(u)
    host = (parsed.hostname or "").lower()
    if not host or any(host == h or host.endswith("." + h) for h in (*_YTIMG_HOSTS, *_NON_AUTHORITATIVE_REF_HOSTS)):
        return False
    path_low = (parsed.path or "").lower()
    if path_low.endswith((".svg", ".ico")):
        return False
    combined = (path_low + "?" + (parsed.query or "").lower()).rstrip("?")
    return not any(tok in combined for tok in _BAD_REF_URL_TOKENS)


def _bgm_image(bag: Any) -> str:
    if not isinstance(bag, dict):
        return ""
    for k in ("large", "common", "medium", "grid", "small"):
        v = str(bag.get(k) or "").strip()
        if _is_usable_ref_image_url(v):
            return v
    return ""


def _wiki_image(page: dict[str, Any]) -> str:
    for key in ("original", "thumbnail"):
        node = page.get(key)
        if isinstance(node, dict):
            src = str(node.get("source") or "").strip()
            if _is_usable_ref_image_url(src):
                return src
    return ""


async def _wiki_search_with_images(http: httpx.AsyncClient, lang: str, query: str, limit: int = 5) -> list[dict[str, Any]]:
    d = await _get(http, f"https://{lang}.wikipedia.org/w/api.php", params={
        "action": "query", "format": "json", "formatversion": "2", "generator": "search",
        "gsrsearch": query, "gsrlimit": str(limit), "gsrnamespace": "0",
        "prop": "extracts|info|pageimages", "exintro": "1", "explaintext": "1", "exlimit": "max", "exchars": "500",
        "piprop": "original|thumbnail", "pithumbsize": "1000", "inprop": "url", "redirects": "1",
    })
    pages = (d.get("query") or {}).get("pages") or []
    return sorted([p for p in pages if isinstance(p, dict) and p.get("title")], key=lambda p: p.get("index") or 99)


def _item_match_rank(qn: str, item: dict[str, Any]) -> int:
    if not qn:
        return 2
    names_raw = [item.get("name"), item.get("name_cn")]
    aliases = str(item.get("aliases") or "")
    if aliases:
        names_raw.extend(aliases.split(","))
    names_norm = {norm(str(n)) for n in names_raw if n and str(n).strip()}
    if qn in names_norm:
        return 0
    if len(qn) >= 2 and any(qn in n for n in names_norm):
        return 1
    return 2


def _ext_cache_key(kind: str, query: str) -> str:
    k = (kind or "").strip().lower()
    if k == "page":
        return f"page:{(query or '').strip()[:500]}"
    return f"{k}:{norm(query)[:180]}"


async def _ext_cache_get(
    db: Any | None,
    cache_key: str,
    *,
    ttl_found: timedelta = TTL_FOUND,
    ttl_empty: timedelta = TTL_EMPTY,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    if db is None or not cache_key:
        return None
    try:
        async with _use(db) as conn:
            if not hasattr(conn, "fetchrow"):
                return None
            r = await conn.fetchrow(
                "SELECT payload, fetched_at FROM music_lore_ext_cache WHERE cache_key = $1",
                cache_key,
            )
    except Exception:  # noqa: BLE001 — 缓存不可用时不阻断联网查询
        return None
    if not r:
        return None
    payload = r["payload"] if not isinstance(r["payload"], str) else json.loads(r["payload"])
    if not isinstance(payload, dict):
        return None
    has_data = bool(payload.get("items") or payload.get("images") or payload.get("results") or payload.get("text"))
    age = (now or datetime.now(timezone.utc)) - r["fetched_at"]
    if age >= (ttl_found if has_data else ttl_empty):
        return None
    return dict(payload, cached=True)


async def _ext_cache_put(db: Any | None, cache_key: str, *, kind: str, query: str, payload: dict[str, Any]) -> None:
    if db is None or not cache_key or not viewer.writes_allowed():
        return
    try:
        async with _use(db) as conn:
            if not hasattr(conn, "execute"):
                return
            await conn.execute(
                """INSERT INTO music_lore_ext_cache(cache_key, kind, query, payload, fetched_at)
                   VALUES ($1, $2, $3, $4, now())
                   ON CONFLICT (cache_key) DO UPDATE SET
                     kind = EXCLUDED.kind,
                     query = EXCLUDED.query,
                     payload = EXCLUDED.payload,
                     fetched_at = now()""",
                cache_key, kind[:40], query[:240], payload,
            )
    except Exception:  # noqa: BLE001 — 缓存写失败不影响主链路
        return


async def search_media_and_refs(
    query: str,
    *,
    kind: str = "song",
    title: str = "",
    artist: str = "",
    album: str = "",
    db: Any | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """查歌曲 / 作品 / 角色与虚拟歌手背景，顺带收集官方条目图与人物图 URL（免密公开 API，结果本地缓存 30 天）。"""
    q = (query or "").strip()[:160] or f"{title} {artist}".strip()[:160]
    if not q:
        return {"facts": [], "items": [], "images": []}
    k = (kind or "song").strip().lower()
    ck = _ext_cache_key(k, q) if k != "song" else ""
    if ck:
        hit = await _ext_cache_get(db, ck)
        if hit is not None:
            if isinstance(hit.get("images"), list):
                hit = dict(
                    hit,
                    images=[
                        im for im in hit["images"]
                        if isinstance(im, dict) and _is_usable_ref_image_url(str(im.get("url") or ""))
                    ],
                )
            return hit
    facts_out: list[dict[str, Any]] = []
    items_out: list[dict[str, Any]] = []

    async with httpx.AsyncClient(timeout=TIMEOUT, headers={"User-Agent": _user_agent()}, transport=transport, follow_redirects=True) as http:
        if k == "song" and title.strip():
            try:
                res = await lookup(db, title.strip(), artist.strip(), album.strip(), transport=transport)
                facts_out = res.get("facts") or []
            except Exception:  # noqa: BLE001
                facts_out = []

        elif k in ("character", "artist"):
            async def bgm_chars() -> list[dict[str, Any]]:
                out: list[dict[str, Any]] = []
                r = await http.post("https://api.bgm.tv/v0/search/characters", params={"limit": "8"}, json={"keyword": q})
                if r.status_code != 200:
                    return out
                for c in (r.json().get("data") or [])[:8]:
                    cid = c.get("id")
                    name = str(c.get("name") or "")
                    name_cn = str(c.get("name_cn") or "")
                    out.append({
                        "name": name, "name_cn": name_cn,
                        "summary": _snip(str(c.get("summary") or ""), 200),
                        "url": f"https://bgm.tv/character/{cid}" if cid else "",
                        "image_url": _bgm_image(c.get("images")),
                        "source": "Bangumi 角色",
                    })
                return out

            async def bgm_persons() -> list[dict[str, Any]]:
                out: list[dict[str, Any]] = []
                r = await http.post("https://api.bgm.tv/v0/search/persons", params={"limit": "6"}, json={"keyword": q})
                if r.status_code != 200:
                    return out
                for p in (r.json().get("data") or [])[:6]:
                    pid = p.get("id")
                    career = [str(x).strip().lower() for x in (p.get("career") or []) if str(x).strip()]
                    out.append({
                        "name": str(p.get("name") or ""), "name_cn": "",
                        "career": career,
                        "summary": _snip(str(p.get("summary") or ""), 200),
                        "url": f"https://bgm.tv/person/{pid}" if pid else "",
                        "image_url": _bgm_image(p.get("images")),
                        "source": "Bangumi 人物",
                    })
                return out

            async def db_artists(host: str, source_name: str) -> list[dict[str, Any]]:
                out: list[dict[str, Any]] = []
                d = await _get(http, f"https://{host}/api/artists", params={
                    "query": q, "fields": "MainPicture,AdditionalNames,Description,WebLinks",
                    "nameMatchMode": "Auto", "maxResults": "4",
                })
                for a in (d.get("items") or [])[:4]:
                    aid = a.get("id")
                    pic = a.get("mainPicture") if isinstance(a.get("mainPicture"), dict) else {}
                    img = str(pic.get("urlOriginal") or pic.get("urlThumb") or "").strip()
                    img = img if _is_usable_ref_image_url(img) else ""
                    links = [
                        {"title": str(w.get("description") or w.get("category") or ""), "url": str(w.get("url") or "").strip()}
                        for w in (a.get("webLinks") or [])
                        if isinstance(w, dict) and not w.get("disabled") and str(w.get("url") or "").strip().startswith("http")
                    ][:4]
                    out.append({
                        "name": str(a.get("defaultName") or a.get("name") or ""),
                        "name_cn": "",
                        "aliases": str(a.get("additionalNames") or ""),
                        "artist_type": str(a.get("artistType") or ""),
                        "summary": _snip(str(a.get("description") or ""), 200),
                        "url": f"https://{host}/Ar/{aid}" if aid else "",
                        "image_url": img,
                        "web_links": links,
                        "source": source_name,
                    })
                return out

            async def wiki_chars() -> list[dict[str, Any]]:
                out: list[dict[str, Any]] = []
                for lang in ("ja", "zh"):
                    for p in (await _wiki_search_with_images(http, lang, q, limit=3))[:3]:
                        out.append({
                            "name": str(p.get("title") or ""), "name_cn": "",
                            "summary": _snip(str(p.get("extract") or ""), 200),
                            "url": str(p.get("fullurl") or ""),
                            "image_url": _wiki_image(p),
                            "source": f"{lang}.wikipedia",
                        })
                return out

            batches = await asyncio.gather(
                db_artists("vocadb.net", "VocaDB 歌手"),
                db_artists("utaitedb.net", "UtaiteDB 歌手"),
                bgm_persons(),
                bgm_chars(),
                wiki_chars(),
                return_exceptions=True,
            )
            for batch in batches:
                if isinstance(batch, list):
                    items_out.extend(batch)
            qn = norm(q)
            items_out = [
                it for _, it in sorted(
                    enumerate(items_out),
                    key=lambda pair: (_item_match_rank(qn, pair[1]), pair[0]),
                )
            ]

        else:  # work / general（不返回带大字的海报/CD封面图，只返回作品设定摘要）
            async def bgm_works() -> None:
                r = await http.post("https://api.bgm.tv/v0/search/subjects", params={"limit": "6"},
                                    json={"keyword": q, "sort": "match", "filter": {"type": [2, 4]}})
                if r.status_code != 200:
                    return
                for s in (r.json().get("data") or [])[:6]:
                    sid = s.get("id")
                    name = str(s.get("name") or "")
                    name_cn = str(s.get("name_cn") or "")
                    summary = _snip(str(s.get("summary") or ""), 220)
                    url = f"https://bgm.tv/subject/{sid}" if sid else ""
                    items_out.append({"name": name, "name_cn": name_cn, "summary": summary, "url": url, "source": "Bangumi"})

            async def wiki_works() -> None:
                for lang in ("ja", "zh", "en"):
                    for p in (await _wiki_search(http, lang, q))[:3]:
                        items_out.append({
                            "name": str(p.get("title") or ""), "name_cn": "",
                            "summary": _snip(str(p.get("extract") or ""), 220),
                            "url": str(p.get("fullurl") or ""), "source": f"{lang}.wikipedia",
                        })

            await asyncio.gather(bgm_works(), wiki_works(), return_exceptions=True)

    images: list[dict[str, str]] = []
    seen_img: set[str] = set()
    for it in items_out:
        u = str(it.get("image_url") or "").strip()
        if not u or u in seen_img or not _is_usable_ref_image_url(u):
            continue
        seen_img.add(u)
        name = str(it.get("name") or "")
        name_cn = str(it.get("name_cn") or "")
        label = f"{name}{f'（{name_cn}）' if name_cn else ''}"
        images.append({"url": u, "label": label[:120], "source": str(it.get("source") or "")[:60]})

    out = {"facts": facts_out[:MAX_FACTS], "items": items_out[:12], "images": images[:12]}
    if ck:
        await _ext_cache_put(db, ck, kind=k, query=q, payload=out)
    return out


class _PageImageParser(HTMLParser):
    """从公开网页提取疑似正文立绘/视觉图 URL，跳过极小图标与装饰徽标。"""

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.images: list[dict[str, str]] = []
        self._seen: set[str] = set()

    @staticmethod
    def _pick_srcset(raw: str) -> str:
        best_u, best_w = "", -1
        for part in raw.split(","):
            seg = part.strip().split()
            if not seg:
                continue
            w = 0
            if len(seg) >= 2 and seg[-1].endswith("w") and seg[-1][:-1].isdigit():
                w = int(seg[-1][:-1])
            if w > best_w or not best_u:
                best_u, best_w = seg[0], w
        return best_u

    @staticmethod
    def _too_small(val: str) -> bool:
        s = val.strip().rstrip("px")
        return s.isdigit() and int(s) < 120

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "img" or len(self.images) >= 12:
            return
        amap = {k.lower(): (v or "").strip() for k, v in attrs if k}
        if self._too_small(amap.get("width", "")) or self._too_small(amap.get("height", "")):
            return
        raw = (
            amap.get("data-src")
            or amap.get("data-lazy-src")
            or amap.get("data-original")
            or (self._pick_srcset(amap.get("srcset", "")) if amap.get("srcset") else "")
            or amap.get("src")
            or ""
        )
        if not raw or raw.startswith("data:"):
            return
        full = urljoin(self.base_url, html.unescape(raw))
        if not _is_usable_ref_image_url(full) or full in self._seen:
            return
        self._seen.add(full)
        self.images.append({"url": full, "alt": amap.get("alt", "")[:120]})


def _collect_page_images(raw_html: str, base_url: str, og_image: str) -> list[dict[str, str]]:
    parser = _PageImageParser(base_url)
    try:
        parser.feed(raw_html)
        parser.close()
    except Exception:  # noqa: BLE001
        pass
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    if og_image and _is_usable_ref_image_url(og_image):
        seen.add(og_image)
        out.append({"url": og_image, "alt": "og:image"})
    for item in parser.images:
        if item["url"] in seen:
            continue
        seen.add(item["url"])
        out.append(item)
        if len(out) >= 12:
            break
    return out


async def read_public_page(
    url: str,
    *,
    db: Any | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """安全读取公开网页文本摘要、og:image 与页面内视觉图片列表（SSRF 防护 + 本地缓存 30 天 + 遇到 403/验证码静默跳过）。"""
    validate_url, is_gated, blocked_err, max_hops = _active_web_guard()

    current = str(url or "").strip()
    if not current.startswith(("http://", "https://")):
        return {"ok": False, "error": "只支持 http/https 网址"}
    ck = _ext_cache_key("page", current)
    hit = await _ext_cache_get(db, ck)
    if hit is not None:
        return hit
    allow_test = transport is not None
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(10.0, connect=6.0), follow_redirects=False, trust_env=False,
        headers={"User-Agent": _BROWSER_UA, "Accept-Language": "ja,zh-CN;q=0.9,en;q=0.8"}, transport=transport,
    ) as client:
        for _ in range(max_hops + 1):
            try:
                await asyncio.to_thread(validate_url, current, allow_offline_test_host=allow_test)
            except blocked_err as exc:
                return {"ok": False, "error": f"地址不允许访问：{exc}"}
            try:
                resp = await client.get(current)
            except httpx.HTTPError as exc:
                return {"ok": False, "error": f"网页读取失败：{type(exc).__name__}"}
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = (resp.headers.get("location") or "").strip()
                if not loc:
                    return {"ok": False, "error": "重定向地址为空"}
                current = urljoin(current, loc)
                continue
            raw_text = resp.text[:500_000]
            if resp.status_code >= 400 or is_gated(resp.status_code, raw_text, resp.headers):
                return {"ok": False, "error": f"页面受限或需要验证（HTTP {resp.status_code}）"}
            title_m = _TITLE_RE.search(raw_text)
            page_title = html.unescape(re.sub(r"\s+", " ", title_m.group(1))).strip() if title_m else ""
            og_m = _OG_IMAGE_RE.search(raw_text) or _OG_IMAGE_REV_RE.search(raw_text)
            og_image = urljoin(current, html.unescape(og_m.group(1).strip())) if og_m else ""
            page_images = _collect_page_images(raw_text, current, og_image)
            cleaned = _HTML_STRIP_RE.sub(" ", raw_text)
            cleaned = _TAG_RE.sub(" ", cleaned)
            cleaned = re.sub(r"\s+", " ", html.unescape(cleaned)).strip()[:2500]
            out = {
                "ok": True,
                "url": current,
                "title": page_title[:160],
                "image_url": og_image,
                "images": page_images,
                "text": cleaned,
            }
            await _ext_cache_put(db, ck, kind="page", query=current, payload=out)
            return out
    return {"ok": False, "error": "重定向次数过多"}


_INLINE_TAG_RE = re.compile(r"</?(?:b|strong|em|i|u|span|mark|small|font|a)\b[^>]*>", re.I)


def _clean_html_snippet(raw: str, limit: int = 200) -> str:
    txt = _INLINE_TAG_RE.sub("", str(raw or ""))
    txt = _TAG_RE.sub(" ", txt)
    return " ".join(html.unescape(txt).split())[:limit]


def _extract_yahoo_algos(raw_html: str) -> list[dict[str, str]]:
    m = _NEXT_DATA_RE.search(raw_html)
    if not m:
        return []
    try:
        doc = json.loads(m.group(1))
    except ValueError:
        return []
    page_data = (doc.get("props") or {}).get("pageProps", {}).get("initialProps", {}).get("pageData") or {}
    algos = page_data.get("algos") if isinstance(page_data, dict) else None
    candidates: list[dict[str, Any]] = list(algos) if isinstance(algos, list) else []
    if not candidates:
        def walk(node: Any) -> None:
            if isinstance(node, dict):
                u = node.get("url")
                if isinstance(u, str) and u.startswith("http") and "title" in node:
                    candidates.append(node)
                    return
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node[:30]:
                    walk(v)
        walk(page_data or doc)
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in candidates:
        if not isinstance(item, dict):
            continue
        u = str(item.get("url") or "").strip()
        host = (urlparse(u).hostname or "").lower()
        if not u.startswith(("http://", "https://")) or not host or host.endswith(("yahoo.co.jp", "yimg.jp")) or u in seen:
            continue
        title = _clean_html_snippet(item.get("title") or "", 140)
        if not title:
            continue
        seen.add(u)
        snippet = _clean_html_snippet(item.get("description") or item.get("summary") or "", 220)
        out.append({"title": title, "url": u, "snippet": snippet})
    return out


class _BingSearchParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict[str, str]] = []
        self._in_algo = False
        self._depth = 0
        self._in_link = False
        self._in_p = False
        self._cur_url = ""
        self._cur_title: list[str] = []
        self._cur_snip: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        amap = {k.lower(): (v or "") for k, v in attrs if k}
        if t == "li" and "b_algo" in amap.get("class", "").split():
            self._in_algo, self._depth = True, 1
            self._cur_url, self._cur_title, self._cur_snip = "", [], []
            return
        if not self._in_algo:
            return
        if t == "li":
            self._depth += 1
        elif t == "a" and not self._cur_url:
            href = amap.get("href", "").strip()
            if href.startswith(("http://", "https://")) and "bing.com" not in (urlparse(href).hostname or "").lower():
                self._cur_url = href
                self._in_link = True
        elif t == "p":
            self._in_p = True

    def handle_endtag(self, tag: str) -> None:
        if not self._in_algo:
            return
        t = tag.lower()
        if t == "a" and self._in_link:
            self._in_link = False
        elif t == "p":
            self._in_p = False
        elif t == "li":
            self._depth -= 1
            if self._depth <= 0:
                title = " ".join("".join(self._cur_title).split())[:140]
                if self._cur_url and title:
                    self.results.append({
                        "title": title,
                        "url": self._cur_url,
                        "snippet": " ".join("".join(self._cur_snip).split())[:220],
                    })
                self._in_algo = False

    def handle_data(self, data: str) -> None:
        if self._in_link:
            self._cur_title.append(data)
        elif self._in_p:
            self._cur_snip.append(data)


async def search_public_web(
    query: str,
    *,
    limit: int = 8,
    db: Any | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """公开网页自由搜索（Yahoo!検索为主源，Bing 备源；命中结果本地缓存 7 天，避免高频重复搜触发 429）。"""
    _validate_url, is_gated, _blocked_err, _max_hops = _active_web_guard()

    q = (query or "").strip()[:160]
    if not q:
        return {"ok": False, "query": "", "results": [], "error": "搜索词不能为空"}
    max_n = max(1, min(int(limit or 8), 15))
    ck = _ext_cache_key("web", q)
    hit = await _ext_cache_get(db, ck, ttl_found=TTL_WEB, ttl_empty=TTL_EMPTY)
    if hit is not None and hit.get("ok"):
        return dict(hit, results=list(hit.get("results") or [])[:max_n])
    headers = {"User-Agent": _BROWSER_UA, "Accept-Language": "ja,zh-CN;q=0.9,en;q=0.8"}
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(8.0, connect=5.0), follow_redirects=False, trust_env=False,
        headers=headers, transport=transport,
    ) as client:
        sources = (
            ("yahoo_jp", "https://search.yahoo.co.jp/search", {"p": q}),
            ("bing", "https://www.bing.com/search", {"q": q}),
        )
        for name, endpoint, params in sources:
            try:
                resp = await client.get(endpoint, params=params)
            except httpx.HTTPError:
                continue
            body = resp.text[:700_000]
            if resp.status_code != 200 or is_gated(resp.status_code, body, resp.headers):
                continue
            if name == "yahoo_jp":
                items = _extract_yahoo_algos(body)
            else:
                parser = _BingSearchParser()
                try:
                    parser.feed(body)
                    parser.close()
                except Exception:  # noqa: BLE001
                    pass
                items = parser.results
            if items:
                out = {"ok": True, "query": q, "source": name, "results": items[:max_n]}
                await _ext_cache_put(db, ck, kind="web", query=q, payload=out)
                return out
    return {"ok": False, "query": q, "results": [], "error": "公开搜索引擎暂时没有返回可用结果"}
