"""补充歌词来源：AMLL 社区精校逐字库（TTML）与日本 PetitLyrics（逐字 WSY）。

- AMLL（amll-dev/amll-ttml-db）：社区手工打轴的逐字 TTML + 中文翻译库，按天本地缓存一份索引（< 2 MB），
  查询零限流、不拖慢未命中曲目；匹配到曲目后拉取单首 TTML 并严格校验歌名、歌手与时长。
- PetitLyrics（プチリリ）：日本老牌官方逐字歌词库（仅取明文 XML 的 lyricsType=3 逐字格式，不碰加密的 type=2），
  作为日系逐字兜底与多源交叉印证来源，严格校验歌名、歌手与时长。
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import tempfile
import time
import urllib.parse as U
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable

import httpx

AMLL_INDEX_URL = "https://raw.githubusercontent.com/amll-dev/amll-ttml-db/main/metadata/raw-lyrics-index.jsonl"
AMLL_RAW_BASE_URL = "https://raw.githubusercontent.com/amll-dev/amll-ttml-db/main/raw-lyrics/"
AMLL_CACHE_TTL_S = 86_400.0
AMLL_RETRY_BACKOFF_S = 1800.0

PETIT_API_URL = "https://p1.petitlyrics.com/api/GetPetitLyricsData.php"
PETIT_CLIENT_APP_ID = "p1110417"

MAX_WORDS_PER_LINE = 240
_TIME_MS_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*ms$", re.I)
_TIME_S_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*s$", re.I)
_TIME_CLOCK_RE = re.compile(r"^(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)$")
_TIME_NUM_RE = re.compile(r"^(\d+(?:\.\d+)?)$")
_TTM_NS = "{http://www.w3.org/ns/ttml#metadata}"
_XML_NS = "{http://www.w3.org/XML/1998/namespace}"

_AMLL_LOCK = asyncio.Lock()
_AMLL_INDEX: dict[str, Any] | None = None
_AMLL_LOADED_AT = 0.0
_AMLL_RETRY_AFTER = 0.0


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def parse_ttml_time(raw: str | None) -> int | None:
    """解析 TTML 时间字符串（HH:MM:SS.mmm / MM:SS.mmm / SS.mmm / Xs / Xms）为毫秒。"""
    s = str(raw or "").strip()
    if not s:
        return None
    if m := _TIME_MS_RE.match(s):
        return max(0, int(round(float(m.group(1)))))
    if m := _TIME_S_RE.match(s):
        return max(0, int(round(float(m.group(1)) * 1000.0)))
    if m := _TIME_CLOCK_RE.match(s):
        hours = int(m.group(1) or 0)
        minutes = int(m.group(2))
        seconds = float(m.group(3))
        return max(0, int(round((hours * 3600 + minutes * 60 + seconds) * 1000.0)))
    if m := _TIME_NUM_RE.match(s):
        return max(0, int(round(float(m.group(1)) * 1000.0)))
    return None


def _extract_ttml_spans(
    container: ET.Element,
    *,
    norm_fn: Callable[[Any], str],
    allow_bg: bool = False,
) -> tuple[list[tuple[int, int, str]], list[str], str, list[dict[str, Any]], int]:
    """抽取 <p> 或 <span ttm:role="x-bg"> 内的逐字片段、译文与嵌套背景和声。"""
    words_raw: list[tuple[int, int, str]] = []
    plain_parts: list[str] = []
    bg_items: list[dict[str, Any]] = []
    max_end = 0
    if container.text and container.text.strip():
        plain_parts.append(container.text)
    zh_sub = ""
    fallback_sub = ""

    for child in container:
        if _local(child.tag) != "span":
            continue
        role = child.attrib.get(f"{_TTM_NS}role") or child.attrib.get("role") or ""
        if role == "x-translation":
            sub_txt = "".join(child.itertext()).strip()
            if sub_txt:
                lang = (child.attrib.get(f"{_XML_NS}lang") or child.attrib.get("lang") or "").lower()
                if lang.startswith("zh") and not zh_sub:
                    zh_sub = sub_txt
                elif not fallback_sub:
                    fallback_sub = sub_txt
            continue
        if role == "x-roman":
            continue
        if role == "x-bg":
            if allow_bg:
                bg_item, bg_end = _parse_ttml_bg_elem(child, norm_fn=norm_fn)
                if bg_item is not None:
                    bg_items.append(bg_item)
                if bg_end > max_end:
                    max_end = bg_end
            continue
        ws = parse_ttml_time(child.attrib.get("begin"))
        we = parse_ttml_time(child.attrib.get("end"))
        piece = "".join(child.itertext())
        tail = child.tail or ""
        if tail and not tail.strip():
            if piece and not piece[-1].isspace():
                piece += " "
        if piece:
            plain_parts.append(piece)
        if ws is not None and piece.strip():
            end_v = we if (we is not None and we >= ws) else ws
            words_raw.append((ws, end_v, piece))
            if end_v > max_end:
                max_end = end_v

    return words_raw, plain_parts, (zh_sub or fallback_sub), bg_items, max_end


def _finalize_ttml_line(
    p_start: int | None,
    p_end: int | None,
    words_raw: list[tuple[int, int, str]],
    plain_parts: list[str],
    sub: str,
    *,
    norm_fn: Callable[[Any], str],
) -> tuple[dict[str, Any] | None, int]:
    """将抽取出的 TTML 片段组装为单行歌词字典 {t, text, d?, w?, sub?}。"""
    max_end = p_end or 0
    if words_raw:
        words_clean = list(words_raw)
        first_ws, first_we, first_txt = words_clean[0]
        words_clean[0] = (first_ws, first_we, first_txt.lstrip())
        last_ws, last_we, last_txt = words_clean[-1]
        words_clean[-1] = (last_ws, last_we, last_txt.rstrip())
        words_clean = [w for w in words_clean if w[2]]
        text = "".join(w[2] for w in words_clean).strip()
        if not text:
            return None, max_end
        start_ms = p_start if p_start is not None else words_clean[0][0]
        end_ms = p_end if (p_end is not None and p_end > start_ms) else max(w[1] for w in words_clean)
        if end_ms > max_end:
            max_end = end_ms
        item: dict[str, Any] = {"t": start_ms, "text": text}
        word_entries = [[max(0, ws - start_ms), max(0, we - ws), wt] for ws, we, wt in words_clean]
        if end_ms > start_ms:
            item["d"] = end_ms - start_ms
        if 1 < len(word_entries) <= MAX_WORDS_PER_LINE and "".join(w[2] for w in word_entries) == text:
            item["d"] = max(0, end_ms - start_ms) if end_ms > start_ms else (word_entries[-1][0] + word_entries[-1][1])
            item["w"] = word_entries
    else:
        text = "".join(plain_parts).strip()
        if not text or p_start is None:
            return None, max_end
        item = {"t": p_start, "text": text}
        if p_end is not None and p_end > p_start:
            item["d"] = p_end - p_start

    if sub and norm_fn(sub) != norm_fn(item["text"]) and sub not in ("//", "/"):
        item["sub"] = sub
    return item, max_end


def _parse_ttml_bg_elem(elem: ET.Element, *, norm_fn: Callable[[Any], str]) -> tuple[dict[str, Any] | None, int]:
    """解析 AMLL TTML 的背景和声元素（行内 <span ttm:role="x-bg"> 或独立 <p ttm:role="x-bg">）。"""
    b_start = parse_ttml_time(elem.attrib.get("begin"))
    b_end = parse_ttml_time(elem.attrib.get("end"))
    words_raw, plain_parts, sub, _, span_max_end = _extract_ttml_spans(elem, norm_fn=norm_fn, allow_bg=False)
    item, max_end = _finalize_ttml_line(b_start, b_end, words_raw, plain_parts, sub, norm_fn=norm_fn)
    return item, max(max_end, span_max_end)


def parse_amll_ttml(raw_xml: str, *, norm_fn: Callable[[Any], str], meaningful_fn: Callable[[list[dict[str, Any]]], bool]) -> tuple[dict[str, Any] | None, float]:
    """解析 AMLL TTML 为箱庭歌词行格式（含双人对唱 duet 与背景和声 bg），同时返回时长（秒）。"""
    if not raw_xml or len(raw_xml) > 512_000:
        return None, 0.0
    try:
        root = ET.fromstring(raw_xml)
    except ET.ParseError:
        return None, 0.0

    body_dur_ms: int | None = None
    agent_types: dict[str, str] = {}
    parsed_rows: list[tuple[dict[str, Any], str]] = []
    max_end_ms = 0

    for elem in root.iter():
        lname = _local(elem.tag)
        if lname == "agent":
            aid = (elem.attrib.get(f"{_XML_NS}id") or elem.attrib.get("id") or "").strip()
            atype = (elem.attrib.get("type") or "").strip().lower()
            if aid:
                agent_types[aid] = atype
            continue
        if lname == "body":
            body_dur_ms = parse_ttml_time(elem.attrib.get("dur"))
            continue
        if lname != "p":
            continue
        p_role = elem.attrib.get(f"{_TTM_NS}role") or elem.attrib.get("role") or ""
        if p_role in ("x-roman", "x-translation"):
            continue
        if p_role == "x-bg":
            bg_item, bg_end = _parse_ttml_bg_elem(elem, norm_fn=norm_fn)
            if bg_end > max_end_ms:
                max_end_ms = bg_end
            if bg_item is not None and parsed_rows:
                host = parsed_rows[-1][0]
                host_end = int(host["t"]) + int(host.get("d") or 0)
                # 独立 <p ttm:role="x-bg"> 与前一句时间重叠或紧随（<= 1.2s）时挂为前一句的背景和声
                if int(bg_item["t"]) <= max(int(host["t"]), host_end) + 1200:
                    host.setdefault("bg", []).append(bg_item)
            continue

        p_start = parse_ttml_time(elem.attrib.get("begin"))
        p_end = parse_ttml_time(elem.attrib.get("end"))
        if p_end is not None and p_end > max_end_ms:
            max_end_ms = p_end

        words_raw, plain_parts, sub, bg_items, span_max_end = _extract_ttml_spans(elem, norm_fn=norm_fn, allow_bg=True)
        if span_max_end > max_end_ms:
            max_end_ms = span_max_end

        item, line_max_end = _finalize_ttml_line(p_start, p_end, words_raw, plain_parts, sub, norm_fn=norm_fn)
        if line_max_end > max_end_ms:
            max_end_ms = line_max_end
        if item is None:
            continue
        if bg_items:
            bg_items.sort(key=lambda b: int(b.get("t") or 0))
            item["bg"] = bg_items

        agent = (elem.attrib.get(f"{_TTM_NS}agent") or elem.attrib.get("agent") or "").strip()
        parsed_rows.append((item, agent))

    # 识别真实双人/多人对唱：排除齐唱 group（含 Apple Music 惯例 v1000），全曲至少出现 2 个个人声部才标副唱 duet=True
    solo_agents: list[str] = []
    for _, agent in parsed_rows:
        if not agent or agent == "v1000" or agent_types.get(agent) == "group":
            continue
        if agent not in solo_agents:
            solo_agents.append(agent)
    if len(solo_agents) >= 2:
        primary_agent = "v1" if "v1" in solo_agents else solo_agents[0]
        for item, agent in parsed_rows:
            if agent and agent != primary_agent and agent != "v1000" and agent_types.get(agent) != "group":
                item["duet"] = True

    lines = [item for item, _ in parsed_rows]
    lines.sort(key=lambda ln: int(ln.get("t") or 0))
    if not meaningful_fn(lines):
        return None, 0.0
    dur_ms = body_dur_ms or max_end_ms
    return {"synced": True, "lines": lines}, (dur_ms / 1000.0 if dur_ms else 0.0)


def _parse_amll_index_text(
    raw_text: str,
    *,
    norm_fn: Callable[[Any], str],
    extract_title_fn: Callable[[str], tuple[str, list[str], list[str]]],
) -> dict[str, Any]:
    by_title: dict[str, list[dict[str, Any]]] = {}
    by_ncm: dict[str, list[dict[str, Any]]] = {}
    for line in raw_text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        raw_file = str(obj.get("rawLyricFile") or "").strip()
        if not raw_file:
            continue
        meta = {str(k): [str(x).strip() for x in v if str(x).strip()] for k, v in (obj.get("metadata") or []) if isinstance(v, list)}
        names = meta.get("musicName") or []
        artists = meta.get("artists") or []
        if not names:
            continue
        entry = {"file": raw_file, "names": names, "artists": artists, "albums": meta.get("album") or [], "ncm": meta.get("ncmMusicId") or []}
        seen_keys: set[str] = set()
        for nm in names:
            for cand in (nm, extract_title_fn(nm)[0]):
                k = norm_fn(cand)
                if k and k not in seen_keys:
                    seen_keys.add(k)
                    by_title.setdefault(k, []).append(entry)
        for ncm_id in entry["ncm"]:
            if ncm_id.isdigit():
                by_ncm.setdefault(ncm_id, []).append(entry)
    return {"by_title": by_title, "by_ncm": by_ncm}


def _amll_cache_path() -> Path:
    custom = os.environ.get("HAKONIWA_AMLL_CACHE", "").strip()
    return Path(custom) if custom else (Path(tempfile.gettempdir()) / "hakoniwa-amll-index.jsonl")


async def _load_amll_index(
    http: httpx.AsyncClient,
    *,
    user_agent: str,
    use_cache: bool,
    norm_fn: Callable[[Any], str],
    extract_title_fn: Callable[[str], tuple[str, list[str], list[str]]],
) -> dict[str, Any] | None:
    global _AMLL_INDEX, _AMLL_LOADED_AT, _AMLL_RETRY_AFTER
    if not use_cache:
        try:
            resp = await http.get(AMLL_INDEX_URL, headers={"User-Agent": user_agent}, timeout=8.0)
            if resp.status_code != 200:
                return None
            return _parse_amll_index_text(resp.text, norm_fn=norm_fn, extract_title_fn=extract_title_fn)
        except (httpx.HTTPError, ValueError):
            return None

    now = time.monotonic()
    if _AMLL_INDEX is not None and (now - _AMLL_LOADED_AT) < AMLL_CACHE_TTL_S:
        return _AMLL_INDEX
    async with _AMLL_LOCK:
        now = time.monotonic()
        if _AMLL_INDEX is not None and (now - _AMLL_LOADED_AT) < AMLL_CACHE_TTL_S:
            return _AMLL_INDEX
        cache_file = _amll_cache_path()
        stale_text = ""
        if cache_file.exists():
            try:
                age = time.time() - cache_file.stat().st_mtime
                stale_text = cache_file.read_text("utf-8", errors="replace")
                if age < AMLL_CACHE_TTL_S and stale_text:
                    _AMLL_INDEX = _parse_amll_index_text(stale_text, norm_fn=norm_fn, extract_title_fn=extract_title_fn)
                    _AMLL_LOADED_AT = now
                    return _AMLL_INDEX
            except OSError:
                stale_text = ""
        if now >= _AMLL_RETRY_AFTER:
            try:
                resp = await http.get(AMLL_INDEX_URL, headers={"User-Agent": user_agent}, timeout=12.0)
                if resp.status_code == 200 and resp.text:
                    parsed = _parse_amll_index_text(resp.text, norm_fn=norm_fn, extract_title_fn=extract_title_fn)
                    try:
                        cache_file.parent.mkdir(parents=True, exist_ok=True)
                        tmp = cache_file.with_suffix(".tmp")
                        tmp.write_text(resp.text, encoding="utf-8")
                        os.replace(tmp, cache_file)
                    except OSError:
                        pass
                    _AMLL_INDEX = parsed
                    _AMLL_LOADED_AT = now
                    return _AMLL_INDEX
            except (httpx.HTTPError, ValueError):
                pass
            _AMLL_RETRY_AFTER = now + AMLL_RETRY_BACKOFF_S
        if stale_text:
            _AMLL_INDEX = _parse_amll_index_text(stale_text, norm_fn=norm_fn, extract_title_fn=extract_title_fn)
            _AMLL_LOADED_AT = now - AMLL_CACHE_TTL_S + AMLL_RETRY_BACKOFF_S
            return _AMLL_INDEX
        return _AMLL_INDEX


async def fetch_amll_lyrics(
    http: httpx.AsyncClient,
    track: dict[str, Any],
    *,
    user_agent: str,
    use_cache: bool,
    norm_fn: Callable[[Any], str],
    extract_title_fn: Callable[[str], tuple[str, list[str], list[str]]],
    title_matches_fn: Callable[[dict[str, Any], str], tuple[bool, bool]],
    version_conflict_fn: Callable[[dict[str, Any], str], bool],
    artists_match_fn: Callable[..., bool],
    compatible_fn: Callable[..., tuple[bool, tuple[int, int, int, float]]],
    meaningful_fn: Callable[[list[dict[str, Any]]], bool],
    quality_fn: Callable[[dict[str, Any] | None, int], tuple[int, ...]],
) -> tuple[dict[str, Any] | None, int, bool]:
    index = await _load_amll_index(
        http, user_agent=user_agent, use_cache=use_cache, norm_fn=norm_fn, extract_title_fn=extract_title_fn,
    )
    if not index:
        return None, 0, False

    entries: list[tuple[bool, dict[str, Any]]] = []
    seen_files: set[str] = set()
    raw_tid = str(track.get("id") or "")
    if raw_tid.startswith("online:netease:"):
        ne_id = raw_tid.split(":", 2)[-1]
        for entry in index["by_ncm"].get(ne_id, []):
            if entry["file"] not in seen_files:
                seen_files.add(entry["file"])
                entries.append((True, entry))

    title = str(track.get("title") or "")
    raw_title = str(track.get("raw_title") or "")
    base_title = extract_title_fn(title)[0]
    for cand_title in (title, base_title, raw_title):
        k = norm_fn(cand_title)
        if not k:
            continue
        for entry in index["by_title"].get(k, []):
            if entry["file"] not in seen_files:
                seen_files.add(entry["file"])
                entries.append((False, entry))

    matched: list[tuple[int, str, str, dict[str, Any]]] = []
    track_artist = str(track.get("artist") or "")
    for by_ncm, entry in entries:
        best_name = ""
        for nm in entry["names"]:
            if title_matches_fn(track, nm)[0] and not version_conflict_fn(track, nm):
                best_name = nm
                break
        if not best_name:
            if not by_ncm:
                continue
            best_name = entry["names"][0]
        joined_artists = " / ".join(entry["artists"])
        direct = artists_match_fn(track_artist, title, joined_artists, best_name, include_origin=False)
        origin = direct or artists_match_fn(track_artist, title, joined_artists, best_name, include_origin=True)
        if not (by_ncm or origin):
            continue
        matched.append((2 if (by_ncm or direct) else 1, by_ncm, best_name, joined_artists, entry))

    matched.sort(key=lambda item: item[0], reverse=True)
    best_doc: dict[str, Any] | None = None
    best_rank = 0
    track_dur = float(track.get("duration") or 0)

    for _prio, by_ncm, cand_name, cand_artist, entry in matched[:2]:
        try:
            url = AMLL_RAW_BASE_URL + U.quote(entry["file"])
            resp = await http.get(url, headers={"User-Agent": user_agent}, timeout=8.0)
            if resp.status_code != 200:
                continue
        except httpx.HTTPError:
            continue
        parsed, cand_dur = parse_amll_ttml(resp.text, norm_fn=norm_fn, meaningful_fn=meaningful_fn)
        if not parsed:
            continue
        # AMLL <body dur> 常记录最后一句歌词结束时刻，可能比带尾奏的音频短几秒；
        # 只要不长于原曲 >3.5s 且不短于原曲 55%（排掉 TV Size / 错版），视为时长兼容。
        if track_dur > 0 and cand_dur > 0:
            if cand_dur > track_dur + 3.5 or (track_dur > 90 and cand_dur < track_dur * 0.55):
                continue
            check_dur = cand_dur if abs(cand_dur - track_dur) <= 3.5 else 0.0
        else:
            check_dur = cand_dur
        cand_album = (entry.get("albums") or [""])[0]
        ok, score = compatible_fn(track, cand_name, cand_artist, check_dur, synced=True, cand_album=cand_album, same_provider=by_ncm)
        if not ok:
            continue
        doc = parsed | {
            "source": "amll",
            "version_match": "same_version",
            "match_title": cand_name,
            "match_artist": cand_artist,
            "match_album": cand_album,
            "match_id": f"amll:{entry['file']}",
        }
        if by_ncm:
            doc["same_provider"] = True
        if track_dur > 0 and cand_dur > 0 and abs(cand_dur - track_dur) <= 3.5:
            doc["dur_diff"] = round(abs(cand_dur - track_dur), 3)
        if quality_fn(doc, score[0]) > quality_fn(best_doc, best_rank):
            best_doc, best_rank = doc, score[0]
    return best_doc, best_rank, False


def parse_petitlyrics_wsy(raw_xml: str, *, meaningful_fn: Callable[[list[dict[str, Any]]], bool]) -> dict[str, Any] | None:
    """解析 PetitLyrics lyricsType=3 的明文 <wsy> 逐字 XML。"""
    if not raw_xml or "<wsy" not in raw_xml or len(raw_xml) > 512_000:
        return None
    try:
        root = ET.fromstring(raw_xml)
    except ET.ParseError:
        return None
    if _local(root.tag) != "wsy":
        return None

    lines: list[dict[str, Any]] = []
    for line_el in root.findall("line"):
        raw_words: list[tuple[int, int, str]] = []
        for word_el in line_el.findall("word"):
            wstr = word_el.findtext("wordstring") or ""
            st_raw = word_el.findtext("starttime")
            en_raw = word_el.findtext("endtime")
            if not wstr or st_raw is None:
                continue
            try:
                ws = int(st_raw)
                we = int(en_raw) if en_raw is not None else ws
            except ValueError:
                continue
            if ws < 0:
                continue
            raw_words.append((ws, max(ws, we), wstr))
        if not raw_words:
            continue
        first_ws, first_we, first_txt = raw_words[0]
        raw_words[0] = (first_ws, first_we, first_txt.lstrip())
        last_ws, last_we, last_txt = raw_words[-1]
        raw_words[-1] = (last_ws, last_we, last_txt.rstrip())
        raw_words = [w for w in raw_words if w[2]]
        text = "".join(w[2] for w in raw_words).strip()
        if not text:
            continue
        start_ms = raw_words[0][0]
        end_ms = max(w[1] for w in raw_words)
        item: dict[str, Any] = {"t": start_ms, "text": text}
        word_entries = [[max(0, ws - start_ms), max(0, we - ws), wt] for ws, we, wt in raw_words]
        if 1 < len(word_entries) <= MAX_WORDS_PER_LINE and "".join(w[2] for w in word_entries) == text:
            item["d"] = max(0, end_ms - start_ms) if end_ms > start_ms else (word_entries[-1][0] + word_entries[-1][1])
            item["w"] = word_entries
        lines.append(item)

    lines.sort(key=lambda ln: int(ln.get("t") or 0))
    if not meaningful_fn(lines):
        return None
    return {"synced": True, "lines": lines}


async def fetch_petitlyrics(
    http: httpx.AsyncClient,
    track: dict[str, Any],
    *,
    extract_title_fn: Callable[[str], tuple[str, list[str], list[str]]],
    split_artists_fn: Callable[[str], list[str]],
    artist_aliases_fn: Callable[[str], list[str]],
    compatible_fn: Callable[..., tuple[bool, tuple[int, int, int, float]]],
    meaningful_fn: Callable[[list[dict[str, Any]]], bool],
    quality_fn: Callable[[dict[str, Any] | None, int], tuple[int, ...]],
) -> tuple[dict[str, Any] | None, int, bool]:
    base_title, feats, origins = extract_title_fn(str(track.get("title") or ""))
    title = base_title or str(track.get("title") or "").strip()
    if not title:
        return None, 0, False

    artists = split_artists_fn(str(track.get("artist") or "")) + feats
    artist_candidates: list[str] = []
    for a in artists[:2]:
        if a and a not in artist_candidates:
            artist_candidates.append(a)
        for al in artist_aliases_fn(a)[:1]:
            if al and al not in artist_candidates:
                artist_candidates.append(al)
    for o in origins[:1]:
        if o and o not in artist_candidates:
            artist_candidates.append(o)
    if not artist_candidates:
        artist_candidates = [""]

    best_doc: dict[str, Any] | None = None
    best_rank = 0
    best_score: tuple[int, int, int, float] = (-1, 0, 0, -9999.0)

    for artist_q in artist_candidates[:2]:
        form = {
            "key_title": title,
            "lyricsType": "3",
            "terminalType": "0",
            "clientAppId": PETIT_CLIENT_APP_ID,
        }
        if artist_q:
            form["key_artist"] = artist_q
        try:
            resp = await http.post(
                PETIT_API_URL,
                data=form,
                headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/x-www-form-urlencoded"},
                timeout=8.0,
            )
            if resp.status_code != 200:
                continue
            root = ET.fromstring(resp.text)
        except (httpx.HTTPError, ET.ParseError, ValueError):
            continue

        for song_el in root.findall(".//song")[:8]:
            if (song_el.findtext("lyricsType") or "").strip() != "3":
                continue
            b64_data = (song_el.findtext("lyricsData") or "").strip()
            if not b64_data:
                continue
            try:
                decoded = base64.b64decode(b64_data).decode("utf-8", "replace")
            except Exception:
                continue
            parsed = parse_petitlyrics_wsy(decoded, meaningful_fn=meaningful_fn)
            if not parsed:
                continue
            cand_title = (song_el.findtext("title") or "").strip()
            cand_artist = (song_el.findtext("artist") or "").strip()
            cand_album = (song_el.findtext("album") or "").strip()
            cand_id = (song_el.findtext("lyricsId") or "").strip()
            dur_raw = (song_el.findtext("duration") or "").strip()
            cand_dur = int(dur_raw) / 1000.0 if dur_raw.isdigit() else 0.0
            ok, score = compatible_fn(track, cand_title, cand_artist, cand_dur, synced=True, cand_album=cand_album)
            if not ok:
                continue
            doc = parsed | {
                "source": "petitlyrics",
                "version_match": "same_version",
                "match_title": cand_title,
                "match_artist": cand_artist,
                "match_album": cand_album,
                "match_id": f"petitlyrics:{cand_id}" if cand_id else "",
            }
            track_dur = float(track.get("duration") or 0)
            if track_dur > 0 and cand_dur > 0:
                doc["dur_diff"] = round(abs(cand_dur - track_dur), 3)
            if quality_fn(doc, score[0]) > quality_fn(best_doc, best_rank) or (
                quality_fn(doc, score[0]) == quality_fn(best_doc, best_rank) and score > best_score
            ):
                best_doc, best_rank, best_score = doc, score[0], score
        if best_doc and best_rank >= 2:
            break

    return best_doc, best_rank, False
