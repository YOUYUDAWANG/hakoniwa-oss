"""放映厅增强引擎（2026-11-27 重构）：高命中弹幕聚合、原子级按剧偏好与片头记忆、追番放送表。

设计准则：
- 根治 302/412：共享开启 follow_redirects 的客户端，统一维护 buvid3/buvid4 指纹并在 412 时自动刷新重试；
- 高命中多源：Bangumi 别名扩展 + bangumi-data 磁盘/内存双缓存（大陆+港澳台）+ B 站番剧区 + UGC 分 P 视频（过滤 PV/解说，严格核对话数与片长，绝不越界硬取最后一 P）；
- 原子持久化：PostgreSQL jsonb 单语句合并更新每部剧的片头区间与播放偏好（弹幕源/偏移/开关/字幕/超分），杜绝并发覆盖。
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import json
import math
from pathlib import Path
import re
import time
from typing import Any
import xml.etree.ElementTree as ET
import zlib

import httpx

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/203.0.113.1 Safari/537.36"
)
BANGUMI_DATA_URL = "https://unpkg.com/bangumi-data@0.3/dist/data.json"
BANGUMI_CALENDAR_URL = "https://api.bgm.tv/calendar"
BANGUMI_SEARCH_URL = "https://api.bgm.tv/v0/search/subjects"
BGDATA_DISK_CACHE = Path("/tmp/hakoniwa-bangumi-data-v1.json")

INTROS_SETTING_KEY = "cinema.series_intros"
PREFS_SETTING_KEY = "cinema.series_prefs"

_BGM_DATA_CACHE: dict[str, Any] = {"at": 0.0, "items": []}
_CALENDAR_CACHE: dict[str, Any] = {"at": 0.0, "days": []}
_BUVID_CACHE: dict[str, Any] = {"at": 0.0, "b3": "", "b4": ""}
_ALIAS_CACHE: OrderedDict[str, list[str]] = OrderedDict()
_DM_XML_CACHE: OrderedDict[str, tuple[float, list[dict[str, Any]], int]] = OrderedDict()

_OP_RX = re.compile(r"^(op|opening|intro|片头|片頭|主题曲|主題曲)(\s*\d*|\b)", re.I)
_ED_RX = re.compile(r"^(ed|ending|outro|credits|片尾|演职员|スタッフ)(\s*\d*|\b)", re.I)
_BV_RX = re.compile(r"\b(BV[0-9A-Za-z]{10})\b")
_SS_RX = re.compile(r"(?:^|\b|/)(?:pgc:)?ss(\d+)", re.I)
_MD_RX = re.compile(r"(?:^|\b|/)md(\d+)", re.I)
_EP_RX = re.compile(r"(?:^|\b|/)ep(\d+)", re.I)
_NOISE_RX = re.compile(
    r"(?:\bPV\d*\b|预告|預告|先导|特报|特報|CM\b|NCOP|NCED|解读|解说|解說|吐槽|盘点|混剪|MAD|手书|切片|reaction|杂谈|OP\b|ED\b)",
    re.I,
)
_SUMMARY_PART_RX = re.compile(r"(?:合集|总集|周更|汇总|待更|完结撒花)")
_EP_PATTERNS = (
    re.compile(r"第\s*0*(\d{1,3})\s*[话集話回期]"),
    re.compile(r"\b(?:EP?|Episode)\s*\.?\s*0*(\d{1,3})\b", re.I),
    re.compile(r"(?:^|[\s\[\(【（#\-_])0*(\d{1,3})(?:$|[\s\]\)】）话集話回])"),
)


def _norm(text: str) -> str:
    s = re.sub(r"<[^>]+>", "", str(text or ""))
    return re.sub(r"[\s·•・:：\-—_!！?？,，.。'\"「」『』（）()【】\[\]~～《》<>]+", "", s).lower()


def _strip_tags(text: str) -> str:
    return re.sub(r"<[^>]+>", "", str(text or "")).strip()


def _parse_duration_sec(raw: Any) -> int:
    """解析 B 站视频时长（'294:51' / '24:10' / 整数秒）。"""
    if isinstance(raw, (int, float)):
        return max(0, int(raw))
    s = str(raw or "").strip()
    if not s:
        return 0
    if s.isdigit():
        return int(s)
    parts = s.split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return 0
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    if len(nums) == 3:
        return nums[0] * 3600 + nums[1] * 60 + nums[2]
    return 0


# ---------- 自适应片头 / 片尾与按剧偏好（PostgreSQL jsonb 原子更新） ----------

def infer_intro_from_chapters(chapters: list[dict[str, Any]], duration: float | None = None) -> dict[str, Any] | None:
    """从 Emby 标记或 MKV 章节（OP/Opening/Intro/ED）自动提炼片头/片尾区间。"""
    if not chapters:
        return None
    intro_start: float | None = None
    intro_end: float | None = None
    outro_start: float | None = None
    source = ""
    for ch in chapters:
        mk = str(ch.get("marker") or "")
        st = float(ch.get("start") or 0)
        if mk == "IntroStart":
            intro_start, source = st, "emby"
        elif mk == "IntroEnd":
            intro_end, source = st, "emby"
        elif mk == "CreditsStart":
            outro_start = st
    if intro_end is None:
        for i, ch in enumerate(chapters):
            name = str(ch.get("name") or "").strip()
            st = float(ch.get("start") or 0)
            if _OP_RX.match(name) and st <= 360:
                nxt = float(chapters[i + 1]["start"]) if i + 1 < len(chapters) else st + 90.0
                if 20 <= nxt - st <= 180:
                    intro_start, intro_end, source = round(st, 2), round(nxt, 2), "chapter"
                    break
    if outro_start is None:
        for ch in reversed(chapters):
            name = str(ch.get("name") or "").strip()
            st = float(ch.get("start") or 0)
            if _ED_RX.match(name) and (not duration or st >= duration * 0.65):
                outro_start = round(st, 2)
                break
    if intro_end is None and outro_start is None:
        return None
    return {
        "start": round(intro_start, 2) if intro_start is not None else 0.0,
        "end": round(intro_end, 2) if intro_end is not None else None,
        "outro": round(outro_start, 2) if outro_start is not None else None,
        "source": source or "chapter",
    }


def merge_intro(chapter_intro: dict[str, Any] | None, learned: dict[str, Any] | None) -> dict[str, Any] | None:
    if not chapter_intro and not learned:
        return None
    if chapter_intro and chapter_intro.get("end") is not None:
        out = dict(chapter_intro)
        if out.get("outro") is None and learned and learned.get("outro") is not None:
            out["outro"] = learned["outro"]
        return out
    if learned and learned.get("end") is not None:
        return {
            "start": float(learned.get("start") or 0.0),
            "end": float(learned["end"]),
            "outro": learned.get("outro") if learned.get("outro") is not None else (chapter_intro or {}).get("outro"),
            "source": "learned",
        }
    return chapter_intro


async def _load_json_entry(conn: Any, setting_key: str, sub_key: str) -> dict[str, Any] | None:
    if not sub_key:
        return None
    row = await conn.fetchrow("SELECT value FROM settings WHERE key = $1", setting_key)
    if not row or not row["value"]:
        return None
    try:
        data = json.loads(row["value"])
        entry = data.get(str(sub_key)) if isinstance(data, dict) else None
        return entry if isinstance(entry, dict) else None
    except ValueError:
        return None


async def _merge_json_entry(
    conn: Any, setting_key: str, sub_key: str, patch: dict[str, Any], *, actor: str = "owner"
) -> dict[str, Any]:
    """在数据库单条 SQL 内原子合并 settings[setting_key][sub_key]，消除并发读写丢更新。"""
    sid = str(sub_key or "").strip()[:64]
    patch_json = json.dumps(patch, ensure_ascii=False)
    row = await conn.fetchrow(
        """
        INSERT INTO settings(key, value, updated_by)
        VALUES ($1, jsonb_build_object($2::text, $3::text::jsonb)::text, $4)
        ON CONFLICT (key) DO UPDATE SET
          value = (
            (CASE WHEN left(ltrim(COALESCE(settings.value, '')), 1) = '{' THEN settings.value::jsonb ELSE '{}'::jsonb END)
            || jsonb_build_object(
                 $2::text,
                 COALESCE(
                   ((CASE WHEN left(ltrim(COALESCE(settings.value, '')), 1) = '{' THEN settings.value::jsonb ELSE '{}'::jsonb END) -> ($2::text)),
                   '{}'::jsonb
                 ) || ($3::text::jsonb)
               )
          )::text,
          updated_by = EXCLUDED.updated_by,
          updated_at = now()
        RETURNING value
        """,
        setting_key, sid, patch_json, actor,
    )
    try:
        full = json.loads(row["value"]) if row and row["value"] else {}
        return full.get(sid) if isinstance(full, dict) and isinstance(full.get(sid), dict) else patch
    except ValueError:
        return patch


async def load_series_intro(conn: Any, series_id: str) -> dict[str, Any] | None:
    return await _load_json_entry(conn, INTROS_SETTING_KEY, series_id)


async def save_series_intro(
    conn: Any,
    series_id: str,
    *,
    start: float | None = None,
    end: float | None = None,
    outro: float | None = None,
    actor: str = "owner",
) -> dict[str, Any]:
    patch: dict[str, Any] = {"updated_at": int(time.time())}
    if start is not None:
        patch["start"] = round(max(0.0, min(600.0, float(start))), 1)
    if end is not None:
        patch["end"] = round(max(5.0, min(900.0, float(end))), 1)
        if start is None:
            patch["start"] = max(0.0, round(patch["end"] - 90.0, 1))
    if outro is not None:
        patch["outro"] = round(max(60.0, min(14400.0, float(outro))), 1)
    return await _merge_json_entry(conn, INTROS_SETTING_KEY, series_id, patch, actor=actor)


async def load_series_prefs(conn: Any, series_id: str) -> dict[str, Any]:
    return await _load_json_entry(conn, PREFS_SETTING_KEY, series_id) or {}


async def save_series_prefs(
    conn: Any, series_id: str, prefs: dict[str, Any], *, actor: str = "owner"
) -> dict[str, Any]:
    allowed = ("dm_source", "dm_offset", "dm_on", "sub_offset", "audio_lang", "sub_lang", "sec_sub_lang", "anime4k")
    clean: dict[str, Any] = {"updated_at": int(time.time())}
    for k in allowed:
        if k in prefs and prefs[k] is not None:
            v = prefs[k]
            if k in ("dm_offset", "sub_offset"):
                clean[k] = round(max(-120.0, min(120.0, float(v))), 2)
            elif k == "dm_on":
                clean[k] = bool(v)
            else:
                clean[k] = str(v)[:120]
    item_id = str(prefs.get("sub_offset_item") or "").strip()[:32]
    if item_id and "sub_offset" in clean:
        existing = await load_series_prefs(conn, series_id)
        ep_map_raw = existing.get("ep_sub_offsets")
        ep_map: dict[str, float] = {}
        if isinstance(ep_map_raw, dict):
            for ek, ev in list(ep_map_raw.items())[-80:]:
                try:
                    ep_map[str(ek)[:32]] = round(max(-120.0, min(120.0, float(ev))), 2)
                except (TypeError, ValueError):
                    continue
        off_val = float(clean.pop("sub_offset"))
        if abs(off_val) < 0.02:
            ep_map.pop(item_id, None)
        else:
            ep_map[item_id] = off_val
        while len(ep_map) > 80:
            ep_map.pop(next(iter(ep_map)))
        clean["ep_sub_offsets"] = ep_map
    return await _merge_json_entry(conn, PREFS_SETTING_KEY, series_id, clean, actor=actor)


# ---------- B 站弹幕客户端、Bangumi 别名扩展与多源分级匹配 ----------

def _make_http(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=transport,
        follow_redirects=True,
        timeout=14.0,
        headers={"User-Agent": UA, "Referer": "https://www.bilibili.com/"},
    )


async def _ensure_buvid(http: httpx.AsyncClient, *, force: bool = False) -> str:
    now = time.monotonic()
    if not force and _BUVID_CACHE["b3"] and now - _BUVID_CACHE["at"] < 21600:
        b4 = _BUVID_CACHE.get("b4") or ""
        return f"buvid3={_BUVID_CACHE['b3']}" + (f"; buvid4={b4}" if b4 else "")
    try:
        r = await http.get("https://api.bilibili.com/x/frontend/finger/spi", timeout=8.0)
        if r.status_code == 200:
            d = (r.json() or {}).get("data") or {}
            b3, b4 = str(d.get("b_3") or ""), str(d.get("b_4") or "")
            if b3:
                _BUVID_CACHE.update(at=now, b3=b3, b4=b4)
                return f"buvid3={b3}" + (f"; buvid4={b4}" if b4 else "")
    except (httpx.HTTPError, ValueError):
        pass
    return f"buvid3={_BUVID_CACHE['b3']}" if _BUVID_CACHE.get("b3") else ""


async def _bili_json(http: httpx.AsyncClient, url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """统一带 buvid Cookie 与 Referer 调 B 站 JSON 接口；遇 412 自动刷新 buvid 重试一次。"""
    for attempt in range(2):
        cookie = await _ensure_buvid(http, force=(attempt > 0))
        headers = {"Cookie": cookie} if cookie else {}
        try:
            r = await http.get(url, params=params, headers=headers)
        except httpx.HTTPError as exc:
            if attempt == 0:
                continue
            raise RuntimeError(f"网络请求失败：{type(exc).__name__}") from exc
        if r.status_code == 412 and attempt == 0:
            continue
        if r.status_code != 200:
            raise RuntimeError(f"上游返回 HTTP {r.status_code}")
        try:
            data = r.json()
        except ValueError as exc:
            if attempt == 0:
                continue
            raise RuntimeError("上游返回非 JSON 页面（可能被风控拦截）") from exc
        if isinstance(data, dict) and data.get("code") not in (None, 0):
            # -404 等业务码返回空字典交给上层判断，-412 重试
            if data.get("code") == -412 and attempt == 0:
                continue
        return data if isinstance(data, dict) else {}
    return {}


async def _load_bangumi_data(http: httpx.AsyncClient) -> list[dict[str, Any]]:
    now = time.monotonic()
    if _BGM_DATA_CACHE["items"] and now - _BGM_DATA_CACHE["at"] < 86400:
        return _BGM_DATA_CACHE["items"]
    if BGDATA_DISK_CACHE.exists():
        try:
            age = time.time() - BGDATA_DISK_CACHE.stat().st_mtime
            if age < 86400 * 3:
                items = (json.loads(BGDATA_DISK_CACHE.read_text(encoding="utf-8")) or {}).get("items") or []
                if items:
                    _BGM_DATA_CACHE.update(at=now, items=items)
                    return items
        except (OSError, ValueError):
            pass
    r = await http.get(BANGUMI_DATA_URL, timeout=18.0)
    r.raise_for_status()
    raw_text = r.text
    items = (json.loads(raw_text) or {}).get("items") or []
    if items:
        _BGM_DATA_CACHE.update(at=now, items=items)
        try:
            BGDATA_DISK_CACHE.write_text(raw_text, encoding="utf-8")
        except OSError:
            pass
    return items


async def _expand_bangumi_aliases(http: httpx.AsyncClient, queries: list[str]) -> list[str]:
    """用 Bangumi 搜索补全日文原名与常用中译名（如《学生会也有洞！》→《脑洞学生会》《生徒会にも穴はある！》）。"""
    seed = next((q.strip() for q in queries if q and q.strip()), "")
    if not seed:
        return queries
    if seed in _ALIAS_CACHE:
        merged = list(dict.fromkeys([*queries, *_ALIAS_CACHE[seed]]))
        return merged[:8]
    extra: list[str] = []
    try:
        r = await http.post(
            BANGUMI_SEARCH_URL,
            params={"limit": 5},
            json={"keyword": seed, "filter": {"type": [2]}},
            headers={"User-Agent": "Hakoniwa-Cinema/2.0"},
            timeout=6.0,
        )
        if r.status_code == 200:
            rows = (r.json() or {}).get("data") or []
            seed_n = _norm(seed)
            for row in rows[:3]:
                n_jp = str(row.get("name") or "").strip()
                n_cn = str(row.get("name_cn") or "").strip()
                if not n_jp and not n_cn:
                    continue
                if seed_n and any(_norm(x) == seed_n or seed_n in _norm(x) or _norm(x) in seed_n for x in (n_jp, n_cn) if x):
                    for x in (n_cn, n_jp):
                        if x and x not in extra:
                            extra.append(x)
                # 顺便从 bangumi-data 查同日文原名的全部中文译名
            if extra and _BGM_DATA_CACHE["items"]:
                jp_norms = {_norm(x) for x in extra if _norm(x)}
                for it in _BGM_DATA_CACHE["items"]:
                    if _norm(it.get("title") or "") in jp_norms:
                        tr = it.get("titleTranslate") or {}
                        for k in ("zh-Hans", "zh-Hant"):
                            for alias in tr.get(k) or []:
                                if alias and alias not in extra:
                                    extra.append(str(alias))
    except (httpx.HTTPError, ValueError):
        pass
    _ALIAS_CACHE[seed] = extra[:6]
    while len(_ALIAS_CACHE) > 200:
        _ALIAS_CACHE.popitem(last=False)
    return list(dict.fromkeys([*queries, *extra]))[:8]


def _bili_candidates_from_bgdata(
    items: list[dict[str, Any]], queries: list[str], *, season_num: int | None = None, limit: int = 8
) -> list[dict[str, Any]]:
    norms = [_norm(q) for q in queries if _norm(q)]
    if not norms:
        return []
    scored: list[tuple[float, dict[str, Any]]] = []
    seen: set[str] = set()
    for it in items:
        bili_sites = [s for s in (it.get("sites") or []) if s.get("site") in ("bilibili", "bilibili_hk_mo_tw") and s.get("id")]
        if not bili_sites:
            continue
        names = [str(it.get("title") or "")]
        tr = it.get("titleTranslate") or {}
        for k in ("zh-Hans", "zh-Hant", "en"):
            names.extend(str(x) for x in (tr.get(k) or []))
        best = 0.0
        for raw_n in names:
            nn = _norm(raw_n)
            if not nn:
                continue
            for qn in norms:
                if nn == qn:
                    best = max(best, 100.0)
                elif len(qn) >= 3 and (qn in nn or nn in qn):
                    ratio = min(len(qn), len(nn)) / max(len(qn), len(nn))
                    if ratio >= 0.5:
                        best = max(best, 55.0 + ratio * 40.0)
        if best <= 0:
            continue
        # 季号辅助加分：防止第 2 季误落回第 1 季
        joined_title = " ".join(names)
        if season_num and season_num >= 2:
            season_tokens = [f"第{season_num}", f"Season {season_num}", f"S{season_num}", f"{season_num}期"]
            if season_num == 2:
                season_tokens.extend(["Ⅱ", "II"])
            if any(tok in joined_title for tok in season_tokens):
                best += 35.0
        elif season_num == 1:
            if any(tok in joined_title for tok in ("第2", "第二季", "Season 2", "2期", "第3", "第三季")):
                best -= 20.0
        zh_name = (tr.get("zh-Hans") or tr.get("zh-Hant") or [it.get("title") or ""])[0]
        # 同时保留大陆站和港澳台站候选（大陆版可能删减或下架）
        for site_obj in bili_sites:
            mid = str(site_obj.get("id") or "")
            if not mid or mid in seen:
                continue
            seen.add(mid)
            site_name = str(site_obj.get("site") or "bilibili")
            tag = "B站港澳台" if site_name == "bilibili_hk_mo_tw" else "B站番剧"
            scored.append((best + (1.0 if site_name == "bilibili" else 0.0), {
                "source_key": f"md:{mid}",
                "media_id": mid,
                "season_id": "",
                "bvid": "",
                "title": str(zh_name or it.get("title") or ""),
                "original": str(it.get("title") or ""),
                "site": site_name,
                "source_tag": tag,
                "begin": str(it.get("begin") or "")[:10],
            }))
    scored.sort(key=lambda x: -x[0])
    return [row for _, row in scored[:limit]]


def parse_bilibili_danmaku_xml(raw: bytes, *, cap: int = 3000) -> tuple[list[dict[str, Any]], int] | None:
    """解析 B 站弹幕 XML；若不是合法的 <i> 弹幕文档则返回 None（严禁将 412/报错 HTML 伪装成 0 条成功）。"""
    if not raw:
        return None
    payload = raw
    if not payload.lstrip().startswith(b"<"):
        decompressed = None
        for wbits in (-zlib.MAX_WBITS, zlib.MAX_WBITS | 32, zlib.MAX_WBITS):
            try:
                decompressed = zlib.decompress(raw, wbits)
                break
            except zlib.error:
                continue
        if decompressed is None:
            return None
        payload = decompressed
    text_xml = payload.decode("utf-8", errors="ignore").lstrip()
    if not text_xml.startswith("<?xml") and not text_xml.startswith("<i"):
        return None
    try:
        root = ET.fromstring(text_xml)
    except ET.ParseError:
        return None
    if root.tag != "i":
        return None
    out: list[dict[str, Any]] = []
    for node in root.findall("d"):
        text = (node.text or "").strip()
        if not text:
            continue
        parts = str(node.attrib.get("p") or "").split(",")
        if len(parts) < 4:
            continue
        try:
            raw_t = float(parts[0])
            if not math.isfinite(raw_t):
                continue
            t = round(raw_t, 2)
            mode = int(parts[1])
            color_int = int(parts[3])
        except ValueError:
            continue
        if mode not in (1, 2, 3, 4, 5):
            continue
        norm_mode = 4 if mode == 4 else (5 if mode == 5 else 1)
        out.append({"t": max(0.0, t), "m": norm_mode, "c": f"#{color_int & 0xFFFFFF:06x}", "s": text[:120]})
    out.sort(key=lambda x: x["t"])
    total = len(out)
    if total > cap:
        step = total / cap
        out = [out[int(i * step)] for i in range(cap)]
    return out, total


def _extract_ep_num(label: str) -> int | None:
    s = str(label or "").strip()
    if not s or _NOISE_RX.search(s) or _SUMMARY_PART_RX.search(s):
        return None
    for rx in _EP_PATTERNS:
        if m := rx.search(s):
            val = int(m.group(1))
            if 1 <= val <= 999:
                return val
    return None


def _duration_ok(cand_sec: int, target_sec: float | None) -> bool:
    if cand_sec <= 0 or not target_sec or target_sec <= 180:
        return True
    # 兼容 UP 主防审片尾拼黑屏（最长放宽 +480s），同时拒绝 3 分钟切片或数小时总剪辑单 P
    return (target_sec * 0.62) <= cand_sec <= max(target_sec * 1.45, target_sec + 480)


def _pick_pgc_episode(eps: list[dict[str, Any]], episode_num: int | None, target_sec: float | None) -> dict[str, Any] | None:
    clean = [
        e for e in eps
        if e.get("cid")
        and "预告" not in str(e.get("badge") or "")
        and not _NOISE_RX.search(f"{e.get('title') or ''} {e.get('long_title') or ''}")
    ]
    if not clean:
        return None
    want = max(1, int(episode_num or 1))
    for e in clean:
        raw_t = str(e.get("title") or "").strip()
        if raw_t.isdigit() and int(raw_t) == want:
            return e
        if _extract_ep_num(raw_t) == want:
            return e
    # 仅在所有分集均无数字编号（如剧场版或单集 OVA）且 want 在范围内时按位置取，绝不越界取最后一集
    has_numeric = any(str(e.get("title") or "").strip().isdigit() for e in clean)
    if not has_numeric and want <= len(clean):
        cand = clean[want - 1]
        dur_ms = int(cand.get("duration") or 0)
        cand_sec = dur_ms // 1000 if dur_ms > 10000 else dur_ms
        if _duration_ok(cand_sec, target_sec):
            return cand
    return None


def _pick_bv_page(
    video_title: str, pages: list[dict[str, Any]], episode_num: int | None, target_sec: float | None
) -> dict[str, Any] | None:
    if not pages:
        return None
    want = max(1, int(episode_num or 1))
    if len(pages) == 1:
        p = pages[0]
        if _NOISE_RX.search(video_title) and want == 1:
            return None
        dur = int(p.get("duration") or 0)
        if not _duration_ok(dur, target_sec):
            return None
        if episode_num and episode_num >= 2:
            ep_in_title = _extract_ep_num(video_title) or _extract_ep_num(str(p.get("part") or ""))
            if ep_in_title != want:
                return None
        return p

    valid: list[tuple[int | None, dict[str, Any]]] = []
    for p in pages:
        part = str(p.get("part") or "").strip()
        dur = int(p.get("duration") or 0)
        if _NOISE_RX.search(part) or _SUMMARY_PART_RX.search(part):
            continue
        if target_sec and target_sec >= 900 and 0 < dur < 480:
            continue
        if not _duration_ok(dur, target_sec):
            continue
        valid.append((_extract_ep_num(part), p))
    if not valid:
        return None
    for ep_n, p in valid:
        if ep_n == want:
            return p
    # 若没有任何分 P 标明数字话数，才在范围合法时按顺序对齐（超出长度直接返回 None）
    if all(ep_n is None for ep_n, _ in valid) and want <= len(valid):
        return valid[want - 1][1]
    return None


def parse_source_key(raw: str) -> dict[str, str]:
    s = str(raw or "").strip()
    if not s:
        return {}
    if s.startswith("cid:") and s[4:].isdigit():
        return {"cid": s[4:]}
    if m := _BV_RX.search(s):
        out = {"bvid": m.group(1)}
        if pm := re.search(r"[?&]p=(\d+)", s):
            out["page"] = pm.group(1)
        return out
    if m := _SS_RX.search(s):
        return {"season_id": m.group(1)}
    if m := _MD_RX.search(s):
        return {"media_id": m.group(1)}
    if m := _EP_RX.search(s):
        return {"ep_id": m.group(1)}
    return {}


async def search_danmaku_sources(
    query: str,
    *,
    extra_queries: list[str] | None = None,
    season_num: int | None = None,
    episode_num: int | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[dict[str, Any]]:
    """按片名、别名、BV号或 B 站链接搜索 PGC + UGC 弹幕源候选列表。"""
    q = str(query or "").strip()
    if not q:
        return []
    direct = parse_source_key(q)
    if direct.get("bvid"):
        return [{"source_key": f"bv:{direct['bvid']}", "bvid": direct["bvid"], "title": f"B 站视频 {direct['bvid']}", "source_tag": "手动BV"}]
    if direct.get("season_id"):
        return [{"source_key": f"ss:{direct['season_id']}", "season_id": direct["season_id"], "title": f"B 站番剧 ss{direct['season_id']}", "source_tag": "手动番剧"}]
    if direct.get("media_id"):
        return [{"source_key": f"md:{direct['media_id']}", "media_id": direct["media_id"], "title": f"B 站番剧 md{direct['media_id']}", "source_tag": "手动番剧"}]
    if direct.get("ep_id"):
        return [{"source_key": f"ep:{direct['ep_id']}", "ep_id": direct["ep_id"], "title": f"B 站单集 ep{direct['ep_id']}", "source_tag": "手动单集"}]

    async with _make_http(transport) as http:
        bg_items: list[dict[str, Any]] = []
        try:
            bg_items = await _load_bangumi_data(http)
        except (httpx.HTTPError, ValueError):
            bg_items = []
        queries = await _expand_bangumi_aliases(http, [q, *(extra_queries or [])])
        out = _bili_candidates_from_bgdata(bg_items, queries, season_num=season_num, limit=6) if bg_items else []
        seen_keys = {c["source_key"] for c in out}

        # 1. B 站番剧/影视区在线搜索（补 bangumi-data 之外的剧场版、新番或港澳台番）
        for stype in ("media_bangumi", "media_ft"):
            if len(out) >= 6:
                break
            try:
                sj = await _bili_json(
                    http,
                    "https://api.bilibili.com/x/web-interface/search/type",
                    {"search_type": stype, "keyword": queries[0][:60]},
                )
                for row in ((sj.get("data") or {}).get("result") or [])[:4]:
                    sid = str(row.get("season_id") or "")
                    key = f"ss:{sid}"
                    if not sid or key in seen_keys:
                        continue
                    seen_keys.add(key)
                    out.append({
                        "source_key": key,
                        "season_id": sid,
                        "media_id": str(row.get("media_id") or ""),
                        "bvid": "",
                        "title": _strip_tags(row.get("title") or ""),
                        "source_tag": "B站番剧" if stype == "media_bangumi" else "B站影视",
                    })
            except RuntimeError:
                pass

        # 2. UGC 视频区搜索（覆盖《学生会也有洞！》等大陆未买正版的高弹幕分 P 合集与单集）
        ugc_terms: list[str] = []
        for name in queries[:3]:
            clean_n = name.strip()
            if not clean_n:
                continue
            ugc_terms.append(f"{clean_n} 全集" if episode_num else clean_n)
            if episode_num:
                ugc_terms.append(f"{clean_n} 第{episode_num}话")
        ugc_scored: list[tuple[float, dict[str, Any]]] = []
        norms = [_norm(x) for x in queries if _norm(x)]
        for kw in list(dict.fromkeys(ugc_terms))[:3]:
            try:
                vj = await _bili_json(
                    http,
                    "https://api.bilibili.com/x/web-interface/search/type",
                    {"search_type": "video", "keyword": kw[:60]},
                )
            except RuntimeError:
                continue
            for row in ((vj.get("data") or {}).get("result") or [])[:10]:
                bvid = str(row.get("bvid") or "")
                key = f"bv:{bvid}"
                if not bvid or key in seen_keys:
                    continue
                title = _strip_tags(row.get("title") or "")
                if _NOISE_RX.search(title):
                    continue
                tn = _norm(title)
                if norms and not any(qn[:4] in tn or tn in qn for qn in norms if len(qn) >= 2):
                    continue
                dur_sec = _parse_duration_sec(row.get("duration"))
                if 0 < dur_sec < 480:
                    continue
                dm_cnt = int(row.get("danmaku") or row.get("video_review") or 0)
                seen_keys.add(key)
                score = math.log1p(max(0, dm_cnt)) * 12.0 + (15.0 if ("全" in title or "合集" in title or "未删减" in title) else 0.0)
                ugc_scored.append((score, {
                    "source_key": key,
                    "bvid": bvid,
                    "season_id": "",
                    "media_id": "",
                    "title": title,
                    "danmaku_count": dm_cnt,
                    "duration": dur_sec,
                    "source_tag": "B站合集/UP",
                }))
        ugc_scored.sort(key=lambda x: -x[0])
        out.extend(row for _, row in ugc_scored[:6])
        return out[:12]


async def _resolve_candidate_cid(
    http: httpx.AsyncClient,
    cand: dict[str, Any],
    *,
    episode_num: int | None,
    target_duration: float | None,
    explicit_page: int | None = None,
) -> dict[str, Any] | None:
    """把单个候选源解析到具体某一集的 cid，失败或不匹配该集返回 None。"""
    if cand.get("cid"):
        return {
            "cid": str(cand["cid"]),
            "source_key": cand.get("source_key") or f"cid:{cand['cid']}",
            "matched_title": str(cand.get("title") or ""),
            "episode_title": str(cand.get("part_title") or ""),
            "source_tag": str(cand.get("source_tag") or "B站"),
        }
    bvid = str(cand.get("bvid") or "")
    if bvid:
        vj = await _bili_json(http, "https://api.bilibili.com/x/web-interface/view", {"bvid": bvid})
        d = vj.get("data") or {}
        pages = d.get("pages") or []
        v_title = str(d.get("title") or cand.get("title") or bvid)
        chosen = None
        if explicit_page and 1 <= explicit_page <= len(pages):
            chosen = pages[explicit_page - 1]
        else:
            chosen = _pick_bv_page(v_title, pages, episode_num, target_duration)
        if not chosen or not chosen.get("cid"):
            return None
        return {
            "cid": str(chosen["cid"]),
            "source_key": f"bv:{bvid}",
            "matched_title": v_title,
            "episode_title": str(chosen.get("part") or ""),
            "duration": int(chosen.get("duration") or 0),
            "source_tag": str(cand.get("source_tag") or "B站合集/UP"),
        }

    media_id = str(cand.get("media_id") or "")
    season_id = str(cand.get("season_id") or "")
    ep_id = str(cand.get("ep_id") or "")
    title = str(cand.get("title") or "")

    if media_id and not season_id:
        rj = await _bili_json(http, "https://api.bilibili.com/pgc/review/user", {"media_id": media_id})
        med = ((rj.get("result") or {}).get("media")) or {}
        season_id = str(med.get("season_id") or "")
        title = title or str(med.get("title") or "")

    if season_id or ep_id:
        params = {"ep_id": ep_id} if (ep_id and not season_id) else {"season_id": season_id}
        sj = await _bili_json(http, "https://api.bilibili.com/pgc/view/web/season", params)
        res = sj.get("result") or {}
        title = title or str(res.get("season_title") or res.get("title") or "")
        eps = res.get("episodes") or []
        chosen = None
        if ep_id:
            chosen = next((e for e in eps if str(e.get("id")) == ep_id and e.get("cid")), None)
        if not chosen:
            chosen = _pick_pgc_episode(eps, episode_num, target_duration)
        if not chosen or not chosen.get("cid"):
            return None
        ep_label = " ".join(x for x in (str(chosen.get("title") or ""), str(chosen.get("long_title") or "")) if x).strip()
        return {
            "cid": str(chosen["cid"]),
            "source_key": f"ss:{season_id}" if season_id else f"ep:{ep_id}",
            "matched_title": title,
            "episode_title": ep_label,
            "source_tag": str(cand.get("source_tag") or "B站番剧"),
        }
    return None


async def _fetch_cid_danmaku(http: httpx.AsyncClient, cid: str) -> tuple[list[dict[str, Any]], int]:
    """按 cid 拉取并解析弹幕 XML（带进程内 2 小时 LRU 缓存；412 自动刷新 buvid 重试）。"""
    now = time.monotonic()
    cached = _DM_XML_CACHE.get(cid)
    if cached and now - cached[0] < 7200:
        _DM_XML_CACHE.move_to_end(cid)
        return cached[1], cached[2]
    last_err = "弹幕响应无效"
    for attempt in range(2):
        cookie = await _ensure_buvid(http, force=(attempt > 0))
        headers = {"Cookie": cookie} if cookie else {}
        try:
            r = await http.get("https://api.bilibili.com/x/v1/dm/list.so", params={"oid": cid}, headers=headers)
        except httpx.HTTPError as exc:
            last_err = f"弹幕拉取网络异常：{type(exc).__name__}"
            continue
        if r.status_code == 412 and attempt == 0:
            continue
        if r.status_code != 200:
            last_err = f"弹幕接口返回 HTTP {r.status_code}"
            continue
        parsed = parse_bilibili_danmaku_xml(r.content)
        if parsed is None:
            last_err = "上游未返回有效弹幕数据（可能受风控限制）"
            if attempt == 0:
                continue
            break
        items, total = parsed
        _DM_XML_CACHE[cid] = (now, items, total)
        while len(_DM_XML_CACHE) > 64:
            _DM_XML_CACHE.popitem(last=False)
        return items, total
    raise RuntimeError(last_err)


async def fetch_danmaku(
    *,
    queries: list[str],
    season_num: int | None = None,
    episode_num: int | None = None,
    duration: float | None = None,
    source_key: str = "",
    media_id: str = "",
    season_id: str = "",
    ep_id: str = "",
    bvid: str = "",
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """自动匹配或按指定源拉取该集完整弹幕，并同时返回可选候选源列表供内联面板一键换源。"""
    explicit_page: int | None = None
    if source_key:
        parsed_k = parse_source_key(source_key)
        bvid = parsed_k.get("bvid", bvid)
        season_id = parsed_k.get("season_id", season_id)
        media_id = parsed_k.get("media_id", media_id)
        ep_id = parsed_k.get("ep_id", ep_id)
        if parsed_k.get("page") and parsed_k["page"].isdigit():
            explicit_page = int(parsed_k["page"])

    async with _make_http(transport) as http:
        candidates: list[dict[str, Any]] = []
        primary_q = next((q.strip() for q in queries if q and q.strip()), "")
        if primary_q and not parse_source_key(primary_q):
            candidates = await search_danmaku_sources(
                primary_q, extra_queries=queries[1:], season_num=season_num, episode_num=episode_num, transport=transport
            )

        try_list: list[dict[str, Any]] = []
        if bvid or season_id or media_id or ep_id:
            try_list.append({
                "bvid": bvid, "season_id": season_id, "media_id": media_id, "ep_id": ep_id,
                "title": primary_q, "source_tag": "已选源",
            })
        elif primary_q and (direct := parse_source_key(primary_q)):
            if direct.get("page") and direct["page"].isdigit():
                explicit_page = int(direct["page"])
            try_list.append({**direct, "title": primary_q, "source_tag": "手动指定"})
        try_list.extend(candidates[:6])

        if not try_list:
            return {
                "ok": False,
                "error": "没搜到匹配的弹幕源，可在弹幕面板输入番剧别名或粘贴 B 站 BV 号",
                "items": [],
                "candidates": [],
            }

        last_error = "未找到对应这一话的弹幕源"
        for idx, cand in enumerate(try_list[:5]):
            try:
                resolved = await _resolve_candidate_cid(
                    http, cand,
                    episode_num=episode_num,
                    target_duration=duration,
                    explicit_page=explicit_page if idx == 0 else None,
                )
            except RuntimeError as exc:
                last_error = str(exc)
                continue
            if not resolved:
                continue
            try:
                dm_items, total_cnt = await _fetch_cid_danmaku(http, resolved["cid"])
            except RuntimeError as exc:
                last_error = str(exc)
                continue
            # 如果首选源刚好是 0 条且后面还有高弹幕候选，继续看下一个有弹幕的源
            if not dm_items and idx < len(try_list) - 1 and not (bvid or season_id or media_id or ep_id):
                continue
            return {
                "ok": True,
                "source_key": resolved["source_key"],
                "source_tag": resolved.get("source_tag") or "B站",
                "matched_title": resolved["matched_title"],
                "episode_title": resolved["episode_title"],
                "cid": resolved["cid"],
                "count": len(dm_items),
                "total_count": total_cnt,
                "items": dm_items,
                "candidates": candidates[:8],
            }

        return {
            "ok": False,
            "error": last_error,
            "items": [],
            "candidates": candidates[:8],
        }


# ---------- 追番 / 本周放送表（HTTPS 封面 + 精准归一化比对） ----------

def _https_poster(url: str) -> str:
    u = str(url or "").strip()
    if u.startswith("http://lain.bgm.tv/"):
        return "https://" + u[len("http://"):]
    return u


async def fetch_bangumi_calendar(*, transport: httpx.AsyncBaseTransport | None = None) -> list[dict[str, Any]]:
    now = time.monotonic()
    if _CALENDAR_CACHE["days"] and now - _CALENDAR_CACHE["at"] < 21600:
        return _CALENDAR_CACHE["days"]
    async with httpx.AsyncClient(
        transport=transport, follow_redirects=True, timeout=15.0, headers={"User-Agent": "Hakoniwa-Cinema/2.0"}
    ) as http:
        r = await http.get(BANGUMI_CALENDAR_URL)
        r.raise_for_status()
        raw = r.json() or []
    days: list[dict[str, Any]] = []
    for d in raw:
        wd = d.get("weekday") or {}
        items = []
        for it in d.get("items") or []:
            imgs = it.get("images") or {}
            rating = it.get("rating") or {}
            poster = _https_poster(imgs.get("large") or imgs.get("common") or imgs.get("medium") or "")
            items.append({
                "bgm_id": it.get("id"),
                "name": str(it.get("name_cn") or it.get("name") or ""),
                "name_jp": str(it.get("name") or ""),
                "air_date": str(it.get("air_date") or ""),
                "score": rating.get("score"),
                "poster": poster,
                "url": str(it.get("url") or ""),
            })
        days.append({"id": int(wd.get("id") or 0), "label": str(wd.get("cn") or ""), "items": items})
    _CALENDAR_CACHE.update(at=now, days=days)
    return days


def _match_by_norm(keys: list[str], index: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    for k in keys:
        nk = _norm(k)
        if not nk:
            continue
        if nk in index:
            return index[nk]
    for k in keys:
        nk = _norm(k)
        if len(nk) < 4:
            continue
        for ek, val in index.items():
            if len(ek) >= 4 and (nk in ek or ek in nk):
                if min(len(nk), len(ek)) / max(len(nk), len(ek)) >= 0.78:
                    return val
    return None


def enrich_schedule(
    days: list[dict[str, Any]],
    *,
    emby_series: list[dict[str, Any]],
    subscriptions: list[dict[str, Any]],
) -> dict[str, Any]:
    """交叉比对每周放送表、Emby 片库与在追订阅，提炼『我在追』首栏与每日更新。"""
    emby_by_norm: dict[str, dict[str, Any]] = {}
    for s in emby_series:
        for k in (s.get("name"), s.get("original")):
            nk = _norm(k or "")
            if nk:
                emby_by_norm[nk] = s
    sub_by_norm: dict[str, dict[str, Any]] = {}
    for sub in subscriptions:
        nk = _norm(sub.get("name") or sub.get("title") or "")
        if nk:
            sub_by_norm[nk] = sub

    following: list[dict[str, Any]] = []
    seen_follow: set[str] = set()
    out_days: list[dict[str, Any]] = []

    for d in days:
        enriched = []
        for it in d.get("items") or []:
            keys = [it.get("name") or "", it.get("name_jp") or ""]
            hit = _match_by_norm(keys, emby_by_norm)
            sub_hit = _match_by_norm(keys, sub_by_norm)
            row = {
                **it,
                "weekday_id": d.get("id"),
                "weekday_label": d.get("label"),
                "in_library": bool(hit),
                "emby_id": hit["id"] if hit else "",
                "unplayed": hit.get("unplayed") if hit else None,
                "subscribed": bool(sub_hit),
            }
            enriched.append(row)
            if (hit or sub_hit) and row["name"] not in seen_follow:
                seen_follow.add(row["name"])
                following.append(row)
        out_days.append({**d, "items": enriched})

    for sub in subscriptions:
        sname = str(sub.get("name") or sub.get("title") or "").strip()
        if not sname or sname in seen_follow:
            continue
        hit = _match_by_norm([sname], emby_by_norm)
        seen_follow.add(sname)
        following.append({
            "bgm_id": None,
            "name": sname,
            "name_jp": "",
            "air_date": "",
            "score": None,
            "poster": _https_poster(sub.get("poster") or ""),
            "url": "",
            "weekday_id": 0,
            "weekday_label": f"第{sub['season']}季" if sub.get("season") else "订阅",
            "in_library": bool(hit),
            "emby_id": hit["id"] if hit else "",
            "unplayed": hit.get("unplayed") if hit else None,
            "subscribed": True,
        })

    return {
        "days": out_days,
        "following": following,
        "subscriptions": [
            {
                "id": s.get("id"),
                "name": s.get("name") or s.get("title") or "",
                "season": s.get("season"),
                "poster": _https_poster(s.get("poster") or ""),
                "total_episode": s.get("total_episode"),
                "lack_episode": s.get("lack_episode"),
                "state": s.get("state") or "",
            }
            for s in subscriptions[:24]
        ],
    }
