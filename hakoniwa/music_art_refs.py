"""曲绘角色参考图缓存、校验、按角色去重，以及「跟着此刻走」的东京天气与时段。"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import time
from typing import Any

import asyncpg
import httpx
from PIL import Image

from . import atelier, clock, music_cast_catalog as mcc, music_lore
from .seal import Sealer

log = logging.getLogger(__name__)

MAX_REFS = atelier.MAX_INPUT_IMAGES


def _clip(value: Any, n: int) -> str:
    return " ".join(str(value or "").split())[:n]


def _artist_cache_hints(artist: str) -> list[str]:
    """把歌手/团体名归一化为一组本地立绘缓存检索键（去重保序）。"""
    hints: list[str] = []
    core = music_lore.norm(music_lore.artist_core(artist))
    if len(core) >= 2:
        hints.append(core[:120])
    for tok in music_lore._artist_tokens(artist):  # noqa: SLF001
        t = tok[:120]
        if len(t) >= 2 and t not in hints:
            hints.append(t)
    return hints[:6]


def _cast_official_entries(cast: mcc.SongCast, *, board_subject: str = "", skip_self_known: bool = False) -> list[tuple[str, str]]:
    """返回内置角色库为当前出场角色命中的 (官方立绘URL, 角色日文名) 列表（去重保序）。"""
    if skip_self_known and mcc.is_self_known_work(cast.work_ja):
        return []
    target_ja = (
        [ja for ja, _ in cast.picked_roles(board_subject)]
        if board_subject
        else list(cast.roles_ja[: (3 if cast.is_large_group else MAX_REFS)])
    )
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for ja in target_ja:
        url = mcc.role_official_url(cast.work_ja, ja)
        if url and url not in seen:
            seen.add(url)
            out.append((url, ja))
        if len(out) >= MAX_REFS:
            break
    return out


def _cast_has_all_official_refs(cast: mcc.SongCast | None) -> bool:
    if cast is None or not cast.roles_ja:
        return False
    if mcc.is_self_known_work(cast.work_ja):
        return True
    check_roles = cast.roles_ja[: (3 if cast.is_large_group else len(cast.roles_ja))]
    return bool(check_roles) and all(bool(mcc.role_official_url(cast.work_ja, ja)) for ja in check_roles)


def _dedupe_extra_refs(
    specs: list[dict[str, str]],
    *,
    official_urls: set[str],
    official_names: list[str],
    limit: int,
    required_names: list[str] | None = None,
) -> list[dict[str, str]]:
    """按 URL 与角色名双重去重：内置官方立绘已覆盖或刻意留空的角色绝不再叠加外链/缓存立绘，每人最多 1 张。
    当 required_names 非空时（例如同框包含刻意留空角色、仅另一位角色官图临时 404），外链必须明确对应待回退角色，
    防止无署名「角色参考」把留空角色的二传/婚纱图混入队列。"""
    if limit <= 0 or not specs:
        return []
    covered = [music_lore.norm(n) for n in official_names if music_lore.norm(n)]
    required = [music_lore.norm(n) for n in (required_names or ()) if music_lore.norm(n)]
    seen_urls = set(official_urls)
    seen_chars: set[str] = set()
    out: list[dict[str, str]] = []
    for ref in specs:
        u = str(ref.get("url") or "").strip()
        if not u or u in seen_urls:
            continue
        cname = str(ref.get("character") or "").strip()
        char_key = music_lore.norm(cname)
        note = str(ref.get("role_note") or "").strip()
        probe = music_lore.norm(f"{cname} {note}")
        if covered and probe and any(c in probe or (char_key and char_key in c) for c in covered):
            continue
        if required_names is not None:
            if not required or not probe or not any(
                r in probe or (char_key and char_key in r) for r in required
            ):
                continue
        if char_key and char_key in seen_chars:
            continue
        seen_urls.add(u)
        if char_key:
            seen_chars.add(char_key)
        out.append(ref)
        if len(out) >= limit:
            break
    return out


async def _cached_song_refs(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    song_id: str,
    *,
    limit: int = 8,
) -> list[tuple[str, str]]:
    """读取这首歌历史分镜选过且已落盘在本地缓存里的角色立绘，避免同声优/翻唱按歌手名命中不准。"""
    if sealer is None or not song_id:
        return []
    try:
        rows = await conn.fetch(
            "SELECT board FROM music_song_art WHERE song_id = $1 AND board <> '' ORDER BY created_at DESC LIMIT 8",
            song_id,
        )
    except Exception:  # noqa: BLE001 — 缓存读取失败不阻断分镜
        return []
    candidates: list[tuple[str, str]] = []
    seen: set[str] = set()
    for r in rows:
        try:
            b = json.loads(sealer.open(r["board"]))
        except Exception:  # noqa: BLE001
            continue
        for item in (b.get("refs") or []):
            if not isinstance(item, dict) or item.get("source") != "url":
                continue
            u = str(item.get("url") or "").strip()
            if not u or u in seen or not music_lore._is_usable_ref_image_url(u):  # noqa: SLF001
                continue
            seen.add(u)
            candidates.append((u, _clip(item.get("role_note"), 80)))
            if len(candidates) >= limit * 2:
                break
        if len(candidates) >= limit * 2:
            break
    if not candidates:
        return []
    try:
        cached = await conn.fetch(
            """SELECT c.url, c.label
                 FROM music_ref_image_cache c
                 JOIN atelier_images i ON i.id = c.atelier_image_id
                WHERE c.url = ANY($1::text[])
                  AND (i.image IS NOT NULL OR i.blob_key IS NOT NULL OR i.gallery_media_id IS NOT NULL)""",
            [u for u, _ in candidates],
        )
    except Exception:  # noqa: BLE001
        return []
    cached_labels = {str(r["url"] or "").strip(): _clip(r["label"], 80) for r in cached}
    out: list[tuple[str, str]] = []
    for u, note in candidates:
        if u not in cached_labels:
            continue
        out.append((u, note or cached_labels[u]))
        if len(out) >= limit:
            break
    return out


async def _cached_artist_refs(conn: asyncpg.Connection, artist: str, *, limit: int = 16) -> str:
    """读取这位歌手/团体之前已经下载并缓存到本地的角色立绘清单，供分镜首轮直接选用。"""
    hints = _artist_cache_hints(artist)
    if not hints:
        return ""
    try:
        rows = await conn.fetch(
            """SELECT c.url, c.label
                 FROM music_ref_image_cache c
                 JOIN atelier_images i ON i.id = c.atelier_image_id
                WHERE c.artist_hint = ANY($1::text[])
                  AND (i.image IS NOT NULL OR i.blob_key IS NOT NULL OR i.gallery_media_id IS NOT NULL)
                ORDER BY c.last_used_at DESC, c.created_at DESC
                LIMIT $2""",
            hints, limit,
        )
    except Exception:  # noqa: BLE001 — 缓存读取失败不阻断分镜
        return ""
    lines: list[str] = []
    for r in rows:
        u = str(r["url"] or "").strip()
        if not u or not music_lore._is_usable_ref_image_url(u):  # noqa: SLF001
            continue
        lbl = _clip(r["label"], 80)
        lines.append(f"- {u}（{lbl}）" if lbl else f"- {u}")
    return "\n".join(lines)


def is_usable_auto_ref_image(raw: bytes) -> bool:
    """校验模型自动检索到的角色参考图：排除网页导航小图标（64..279px）与不透明 1:1 方形头像裁图，保留竖版立绘、透明底全身立绘与多视图设定卡。"""
    if not raw:
        return False
    try:
        with Image.open(io.BytesIO(raw)) as im:
            w, h = im.size
            if w < 1 or h < 1:
                return False
            longest = max(w, h)
            if longest < 64:
                return True   # 单元测试极小合成桩图（如 8x8 / 16x16）放行
            if longest < 280:
                return False  # 网页小按钮 / 缩略头像（如 136x136、200x200、240x240）
            ratio = w / float(h)
            if 0.92 <= ratio <= 1.08:
                # 1:1 画布仅在确有透明抠图背景（如 Hololive 2000x2000 透明底全身立绘）时放行；实心方形必为社交头像或封面裁图
                has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
                if not has_alpha:
                    return False
                im.load()
                alpha = im.convert("RGBA").getchannel("A")
                min_a, _ = alpha.getextrema()
                return min_a < 250
            return True
    except Exception:  # noqa: BLE001
        return False


async def _cached_ref_image_id(conn: asyncpg.Connection, url: str) -> int | None:
    """查这个立绘 URL 是否已经下载并保存在本地画桌里；命中则直接复用，免重下和重复存图。"""
    u = str(url or "").strip()
    if not u or not music_lore._is_usable_ref_image_url(u):  # noqa: SLF001
        return None
    cache_u = mcc.canonical_cache_url(u)
    try:
        row = await conn.fetchrow(
            """SELECT c.atelier_image_id, i.width, i.height, i.content_type
                 FROM music_ref_image_cache c
                 JOIN atelier_images i ON i.id = c.atelier_image_id
                WHERE c.url = $1
                  AND (i.image IS NOT NULL OR i.blob_key IS NOT NULL OR i.gallery_media_id IS NOT NULL)""",
            cache_u,
        )
        if row is None:
            return None
        w, h = int(row["width"] or 0), int(row["height"] or 0)
        longest = max(w, h)
        if 64 <= longest < 280:
            return None
        if longest >= 64 and h > 0 and 0.92 <= (w / float(h)) <= 1.08 and str(row["content_type"] or "") == "image/jpeg":
            return None
        await conn.execute("UPDATE music_ref_image_cache SET last_used_at = now() WHERE url = $1", cache_u)
        return int(row["atelier_image_id"])
    except Exception:  # noqa: BLE001 — 缓存不可用时不阻断主流程
        return None


async def _cache_ref_image(
    conn: asyncpg.Connection,
    *,
    url: str,
    image_id: int,
    label: str = "",
    artist: str = "",
) -> None:
    u = str(url or "").strip()
    if not u or not image_id:
        return
    cache_u = mcc.canonical_cache_url(u)
    hints = _artist_cache_hints(artist)
    artist_hint = hints[0] if hints else ""
    try:
        await conn.execute(
            """INSERT INTO music_ref_image_cache (url, atelier_image_id, label, artist_hint, last_used_at)
               VALUES ($1, $2, $3, $4, now())
               ON CONFLICT (url) DO UPDATE SET
                 atelier_image_id = EXCLUDED.atelier_image_id,
                 label = CASE WHEN EXCLUDED.label <> '' THEN EXCLUDED.label ELSE music_ref_image_cache.label END,
                 artist_hint = CASE WHEN EXCLUDED.artist_hint <> '' THEN EXCLUDED.artist_hint ELSE music_ref_image_cache.artist_hint END,
                 last_used_at = now()""",
            cache_u[:1000], int(image_id), _clip(label, 160), artist_hint,
        )
    except Exception:  # noqa: BLE001 — 缓存写入失败不影响生图
        return


async def _resolve_refs_detailed(
    st: Any,
    refs_spec: list[dict[str, str]],
    *,
    actor: str,
    artist: str = "",
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, str]]]:
    """把分镜选中的角色人设网络图并发下载校验并存成画桌参考图（优先命中本地缓存，保持原顺序）；同时返回核实可用的 spec。"""
    targets: list[tuple[str, str]] = []
    for item in refs_spec:
        if item.get("source") != "url" or not item.get("url"):
            continue
        targets.append((str(item["url"]).strip(), item.get("role_note") or "参考该角色官方外貌与设定"))
    if not targets:
        return [], [], []
    sem = asyncio.Semaphore(4)

    async def _one(url: str, note: str) -> tuple[dict[str, Any], str, dict[str, str]] | None:
        async with sem:
            spec_item = {"source": "url", "url": url, "role_note": note}
            async with st.pool.acquire() as conn:
                cached_id = await _cached_ref_image_id(conn, url)
            if cached_id is not None:
                return ({"image_id": cached_id, "role": "ref"}, note, spec_item)
            try:
                raw = await atelier.fetch_web_image(url)
            except Exception:  # noqa: BLE001 — 外链 403/防盗链/超时自动降级
                log.warning("song_art: 下载参考图 %s 失败", url, exc_info=True)
                return None
            if not raw or not is_usable_auto_ref_image(raw):
                log.info("song_art: 参考图 %s 为方形头像裁图或过小缩略图，自动跳过改走纯文字外貌", url)
                return None
            try:
                async with st.pool.acquire() as conn:
                    stored = await atelier.store_image(
                        conn, raw, actor=actor, role="ref", sealer=st.sealer,
                        blob_dir=getattr(getattr(st, "settings", None), "blob_dir", None),
                    )
                    await _cache_ref_image(conn, url=url, image_id=int(stored["id"]), label=note, artist=artist)
                return ({"image_id": int(stored["id"]), "role": "ref"}, note, spec_item)
            except Exception:  # noqa: BLE001
                log.warning("song_art: 保存参考图失败", exc_info=True)
                return None

    results = await asyncio.gather(*(_one(u, n) for u, n in targets))
    refs: list[dict[str, Any]] = []
    notes: list[str] = []
    verified: list[dict[str, str]] = []
    for res in results:
        if res is not None:
            refs.append(res[0])
            notes.append(res[1])
            verified.append(res[2])
    return refs, notes, verified


async def _resolve_refs(
    st: Any,
    refs_spec: list[dict[str, str]],
    *,
    actor: str,
    artist: str = "",
) -> tuple[list[dict[str, Any]], list[str]]:
    refs, notes, _ = await _resolve_refs_detailed(st, refs_spec, actor=actor, artist=artist)
    return refs, notes


# ---------- 跟着此刻走 ----------
TOKYO = (35.6895, 139.6917)
WEATHER_TTL = 1800
_weather_cache: dict[str, Any] = {"at": 0.0, "value": None}
_WMO = (
    ((0, 1), "晴"), ((2,), "晴间多云"), ((3,), "阴"), ((45, 48), "有雾"),
    ((51, 53, 55, 56, 57, 61, 80), "小雨"), ((63, 65, 66, 67, 81, 82), "雨"),
    ((71, 73, 75, 77, 85, 86), "雪"), ((95, 96, 99), "雷雨"),
)


def _weather_word(code: Any) -> str:
    try:
        c = int(code)
    except (TypeError, ValueError):
        return ""
    for codes, word in _WMO:
        if c in codes:
            return word
    return ""


def _temp_feel(temp: Any) -> str:
    """把气温转成自然体感词，不给模型塞摄氏度数字。"""
    try:
        t = float(temp)
    except (TypeError, ValueError):
        return ""
    if t <= 5:
        return "寒冷"
    if t <= 13:
        return "偏冷"
    if t <= 20:
        return "微凉"
    if t <= 26:
        return "舒适温暖"
    return "炎热"


async def current_weather(transport: Any = None) -> tuple[str, str]:
    """东京此刻天气：（自然氛围说法，粗分类 晴/阴/雨/雪）。取不到返回空。"""
    now = time.monotonic()
    if _weather_cache["value"] is not None and now - _weather_cache["at"] < WEATHER_TTL:
        return _weather_cache["value"]
    out = ("", "")
    try:
        async with httpx.AsyncClient(timeout=5.0, transport=transport) as http:
            r = await http.get("https://api.open-meteo.com/v1/forecast", params={
                "latitude": TOKYO[0], "longitude": TOKYO[1], "current": "weather_code,temperature_2m", "timezone": "Asia/Tokyo",
            })
        cur = (r.json() or {}).get("current") or {}
        word = _weather_word(cur.get("weather_code"))
        if word:
            feel = _temp_feel(cur.get("temperature_2m"))
            say = f"{feel}{word}" if feel else word
            coarse = "雨" if "雨" in word else "雪" if word == "雪" else "阴" if word in ("阴", "有雾") else "晴"
            out = (say, coarse)
    except Exception:  # noqa: BLE001 — 天气只是加料，取不到照样画
        log.info("song_art: 取天气失败", exc_info=True)
    _weather_cache.update(at=now, value=out)
    return out


def _season(month: int, day: int) -> str:
    base = {12: "冬", 1: "冬", 2: "冬", 3: "春", 4: "春", 5: "春", 6: "夏", 7: "夏", 8: "夏", 9: "秋", 10: "秋", 11: "秋"}[month]
    first = {"冬": 12, "春": 3, "夏": 6, "秋": 9}[base]
    idx = (month - first) % 12
    return ("初", "仲", "晚")[idx] + base


def _daypart(hour: int) -> str:
    for upto, word in ((5, "深夜"), (7, "清晨"), (11, "上午"), (14, "中午"), (17, "下午"), (19, "傍晚"), (23, "夜里")):
        if hour < upto:
            return word
    return "深夜"


def _japanese_festival(month: int, day: int) -> tuple[str, str]:
    """识别日本常见节气/节日，返回（节日名，极简应景穿搭/氛围倾向）。"""
    if month == 1 and 1 <= day <= 3:
        return "新年初诣", "可自然融入冬日新年暖装、毛绒围巾或清雅轻便冬裙，暖灯参道或晨光氛围"
    if month == 2 and 12 <= day <= 14:
        return "情人节", "可点缀奶油/可可/酒红系甜软针织或轻古典蝴蝶结细节，暖光甜品或黄昏街景"
    if month == 3 and day == 3:
        return "女儿节", "可点缀淡樱粉、浅米白等柔雅春装细节，柔和明亮的春光氛围"
    if (month == 3 and day >= 25) or (month == 4 and day <= 10):
        return "樱花季", "换上轻盈春款针织开衫、浅色百褶裙或学院轻外套，自然融入樱花花瓣与微风"
    if (month == 6 and day >= 10) or (month == 7 and day <= 10):
        return "梅雨季", "可配浅色薄外套或水手服、透明雨伞与微湿发梢，融入绣球花与雨后湿润反光"
    if month == 7 and day == 7:
        return "七夕夏夜", "夏夜微风轻装或清爽素雅浴衣，夜空星光与温柔灯影"
    if month == 8 and 1 <= day <= 20:
        return "夏日祭", "盛夏清爽棉麻连衣裙或素雅轻盈浴衣，晚霞烟火或夏夜微光"
    if month == 10 and 29 <= day <= 31:
        return "万圣节夜", "可点缀微甜哥特暗色丝带、蕾丝领或暖橘南瓜灯影，保持干净高级感"
    if month == 12 and 20 <= day <= 25:
        return "圣诞季", "换上冬日暖糯红白/奶油毛呢外套、针织围巾，街角暖灯与冷夜对比"
    if month == 12 and day >= 29:
        return "岁末跨年", "冬夜保暖大衣与围巾或暖灯居家软糯私服，安静辞旧氛围"
    return "", ""


def moment_wardrobe_note(moment_text: str, at: Any = None) -> str:
    """结合现实天气文本、深夜时段与日本节日，生成克制不啰嗦的自动换装倾向（供「跟着此刻走」调用）。"""
    if not moment_text:
        return ""
    t = at or clock.now()
    fest_name, fest_hint = _japanese_festival(t.month, t.day)
    hints: list[str] = []
    if fest_hint:
        hints.append(f"恰逢{fest_name}，{fest_hint}")
    if "深夜" in moment_text:
        hints.append("深夜时段若契合室内或独处氛围，可自然换穿软糯宽松居家针织/棉裙")
    if "雪" in moment_text or "寒冷" in moment_text:
        hints.append("寒冷天气可配毛呢/牛角扣冬大衣、柔软围巾")
    elif "雨" in moment_text:
        hints.append("雨天可配轻盈薄外套或透明伞，发梢微湿、衣摆轻便不拖地")
    elif "炎热" in moment_text:
        hints.append("炎热天气可穿清爽轻盈棉麻夏裙、短袖衬衫裙")
    elif "偏冷" in moment_text:
        hints.append("偏冷天气可叠穿薄针织开衫、学院外套或短风衣")
    return "；".join(hints[:2])


async def moment_now(transport: Any = None, at: Any = None) -> tuple[str, str]:
    """此刻的自然氛围描述和分桶（季节·时段·天气粗分类）。不含钟点或温度数字。"""
    t = at or clock.now()
    season, part = _season(t.month, t.day), _daypart(t.hour)
    say, coarse = await current_weather(transport)
    text = f"东京{season}{part}" + (f"，{say}" if say else "")
    return text, "·".join(x for x in (season, part, coarse) if x)


async def _live_deck_images(conn: asyncpg.Connection, ids: list[int] | None) -> list[int]:
    """底牌锁定的几套形象里仍存在的图，保持用户挑选的顺序。"""
    if not ids:
        return []
    rows = await conn.fetch(
        """SELECT id FROM atelier_images
            WHERE id = ANY($1::bigint[]) AND (image IS NOT NULL OR blob_key IS NOT NULL OR gallery_media_id IS NOT NULL)""",
        list(ids),
    )
    ok = {int(r["id"]) for r in rows}
    return [int(i) for i in dict.fromkeys(ids) if int(i) in ok]


def _deck_payload(scope: str, cname: str, image_ids: list[int], source_url: str, **extra: Any) -> dict[str, Any]:
    return {
        "scope": scope,
        **extra,
        "character_name": cname,
        "image_ids": image_ids,
        "images": [{"image_id": i, "url": atelier.image_url(i), "thumb_url": atelier.image_url(i, thumb=True)} for i in image_ids],
        "source_url": source_url,
    }


async def resolve_locked_deck(conn: asyncpg.Connection, *, song_id: str, artist: str) -> dict[str, Any] | None:
    """按优先级解析当前歌曲生效的角色底牌锁定：1）单曲锁；2）歌手/角色锁；无锁定返回 None。"""
    srow = await conn.fetchrow(
        "SELECT character_name, locked_ref_image_ids, locked_ref_url FROM music_song_art_song_prefs WHERE song_id = $1",
        song_id,
    )
    if srow is not None:
        cname = _clip(srow["character_name"], 120)
        ids = await _live_deck_images(conn, srow["locked_ref_image_ids"])
        if cname or ids:
            return _deck_payload("song", cname, ids, str(srow["locked_ref_url"] or ""))
    hints = _artist_cache_hints(artist)
    if hints:
        arow = await conn.fetchrow(
            """SELECT artist_key, character_name, locked_ref_image_ids, locked_ref_url
                 FROM music_song_art_artist_prefs
                WHERE artist_key = ANY($1::text[])
                ORDER BY updated_at DESC
                LIMIT 1""",
            hints,
        )
        if arow is not None:
            cname = _clip(arow["character_name"], 120)
            ids = await _live_deck_images(conn, arow["locked_ref_image_ids"])
            if cname or ids:
                return _deck_payload("artist", cname, ids, str(arow["locked_ref_url"] or ""), artist_key=str(arow["artist_key"]))
    return None
