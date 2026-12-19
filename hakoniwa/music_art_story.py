"""箱庭曲绘 · 生成式音乐叙事（多幕故事导演、A2 首幕视觉锚点并发流水线、分叉与重画）。"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from typing import Any

import asyncpg
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import atelier, music, music_art_presets as art_presets, music_bring, music_cast_catalog as mcc, music_lore, music_media, space_wallpaper
from .auth import Principal
from .brain.llm import LLM, LLMError, load_config
from .music_art_catalog import (
    ALL_STYLE_CATALOG,
    ANIME_PROPORTION_ZH,
    AUTO_PRIMARY_STYLES,
    BAN_ZH,
    CAST_KEY,
    COUNT_KEY,
    DEFAULT_FIXED,
    DEFAULT_OUTFIT,
    DEFAULT_OUTFITS,
    DEFAULT_POOL,
    DEFAULT_STYLE,
    DEFAULT_SUBJECT,
    DIRECTOR_CHIPS,
    FAVORITES_KEY,
    FIXED_KEY,
    OUTFIT_KEY,
    POOL_KEY,
    PORTRAIT_SIZE,
    REF_USE_ZH,
    SIZE,
    STORY_DEFAULT_MODES,
    STORY_DEFAULT_SCENES,
    STORY_MODE_KEY,
    STORY_SCENES_KEY,
    STYLE_CATALOG,
    STYLE_KEY,
    SUBJECT_KEY,
    SUBJECT_MODES,
    apply_outfit_to_note,
    auto_style_slot_choices,
    clean_pool,
    extract_version_style_key,
    format_audio_profile,
    get_album_art_prefs,
    merge_director_note,
    normalize_orientation,
    recent_result_styles,
    resolve_film_stock,
    sanitize_camera_orientation,
)
from .music_art_ideas import BoardError
from .music_art_refs import (
    _cache_ref_image,
    _cached_ref_image_id,
    resolve_locked_deck,
)
from .seal import Sealer
from .streams import publish_space_event

log = logging.getLogger(__name__)

SONG_ART = "song_art"
BOARD_PURPOSE = "music.song_art"
IMAGE_PURPOSE = "image.song_art"
BOARD_MAX_TOKENS = 24000
BOARD_TIMEOUT = 240.0
SCENE_CHARS_MIN = 100
SCENE_CHARS_MAX = 420
NARRATIVE_MODES = ("auto", "film", "comic4", "montage")
NARRATIVE_LABELS = {
    "auto": "智能适配",
    "film": "短篇电影",
    "comic4": "四格漫画",
    "montage": "梦境蒙太奇",
}
DIALOGUE_MODES = ("none", "minimal")
TRANSITIONS = ("dissolve", "cut", "drift", "breath")

_ID_RE = re.compile(r"^(?:[A-Za-z0-9_\-.]{1,96}|online:[a-z0-9_-]{2,24}:[A-Za-z0-9_\-.|=:]{1,140})$")
_BUBBLE_LEAK_RE = re.compile(r"[，,。；;]*[^，,。；;]*?(?:对白框|对白气泡|漫画气泡)[^。]*")
_LYRIC_TRANSLATOR_WATERMARK_RE = re.compile(r"以下歌词翻译由.+?提供")
_LORE_ARTIST_HINT_RE = re.compile(r"(?:艺术家|演唱|歌手|角色|作品)[：:\s]+([^；;\n（(]+)")
_FULL_FIGURE_CUE_RE = re.compile(r"全身|半身|膝上|中景|中全景|远景|少女|少年|女孩|男孩|人物|角色|身影|侧脸|正脸|回望|站|坐|走|奔跑|靠|抱|蹲|蹲姿|身穿|校服|裙|大衣")
_DETAIL_ONLY_CUE_RE = re.compile(r"极近景|特写|只见|只有.{0,6}(手|掌|指|脚|鞋|物|影)|两只手|掌心|指尖|无人物|没有人|空无一人|静物")

_STORY_TASKS: dict[int, asyncio.Task[Any]] = {}
_STORY_LOCK_BASE = 8726410900

DIRECTOR_SYSTEM = """你是为音乐创作连续视觉故事的导演与分镜师。你必须深度读懂这首歌的音乐结构、节奏、情绪走向、歌曲背景与带时间轴歌词意象，结合出场角色（若已指定）的性格与关系，创作一部紧扣这首歌、有因果推进、镜头节奏和余韵的多幕连续视觉故事。

必须严格遵守的硬准则：
0. 紧扣当前歌曲（第一原则，最高优先级）：
   - 整部故事的主题、核心道具、场景与情绪弧线必须直接从这首歌的歌词意象、歌曲背景与音乐情绪中生长出来。
   - 若提供了歌词，请结合整首歌的主旨、意象与情绪起承转合来安排每一幕；严禁脱离歌曲另编无关日常，严禁只抓歌名单个字做廉价文字游戏。
   - 若出场演员表为空且非纯风景模式，说明本曲没有内置指定角色：请完全贴合这首歌的气质，塑造 1～2 位原创动画人物贯穿全片（并在 story_bible.outfit_lock 中写清发色、发型、瞳色与固定穿搭），或采用纯景物/意象叙事；严禁擅自引入其他动漫作品角色客串，三次元真人歌手也绝不画写实真人。
1. 单幅静帧铁律（极其重要）：
   - 每一幕画面只描述一个定格的决定性瞬间！
   - 严禁在 subject 或 camera 里写「先……再……最后……」「然后转头」「紧接着」等多阶段连续动作或连续推拉摇移运镜，否则生图模型会把单张图裂成上下/左右多格拼图！
   - 若想表现过渡与变化，靠前后两幕之间不同的景别与光影对比来体现。
2. 真正连续的因果与避坑：
   - 优先通过清晰肢体动作、眼神交流、表情反差、中大轮廓手持道具与光影/空间推移讲故事。
   - 避开极易被画歪的复杂物理机关或光学错觉（不要写「远景物体借位正好被嘴咬住」「牌子翻出背面且箭头反向」「多面反光透视叠影」）。
   - 避开悲伤少女/黄昏窗边/雨夜孤独的固定套路；轻喜剧要真幽默，纯器乐用重复视觉母题与空间情绪呼应。
   - 根据她们各自的性格想清楚谁先注意到什么、另一人如何回应。镜头也可以留给环境或歌词中的事件，让人物只在远处点景。
3. 首幕锚点与穿搭道具锁：
   - 让首幕的季节、环境色和光源方向在同场景中延续，转场时用一处光色或意象呼应；细节集中在叙事动作周围，给环境留下舒展的大色块。
   - 第 1 幕将作为全片视觉锚点，在清晰稳定的中景/中远景里确立主角与核心道具，尽量让已设定的全片角色在第 1 幕同框或明确建立环境风格。
   - 依已有故事设定和指定穿搭，其次用角色穿搭守则，其余默认沿用「穿立绘里的原版服装（帽子头饰也照立绘）」。换装时在 story_bible 统一记下，并在每幕 subject 写清「头上只戴……，角色本身的头部特征照立绘」或「头上不戴帽子，角色本身的头部特征照立绘」。
4. 镜头与防人体畸形：
   - 相邻两幕主动变换景别（远景/中景/近景/道具或手部特写）与机位角度，禁止第 2 幕后重复第 1 幕站位与中景平拍；全片仍以清晰中景和自然肢体为主。
   - 四条落点：左右手顺站位就近落点，不让远侧手跨身体去够；有遮挡写清左右手各自位置；细物用整掌轻扶；不背身硬拧正脸，多人接触只写一处主要接触。选 mineral（麻纸枯墨）画风时，手自然露在身前或道具上。原创路人默认女性（除非原作角色为男性）。
5. 词长与纯净对白字段：
   - 每幕 subject + scene + camera 合计严格控制在 180～260 个汉字；纯手部/静物特写（无人脸）设 is_detail_shot=true。
   - 若需漫画极简对白，只写在 dialogue_bubble（≤6字，无则空串），绝不把气泡/对白框文字说明写入 subject/scene/camera。
6. 画面转场：
   - 为每幕从 dissolve / cut / drift / breath 挑选合适的切幕转场方式（故事分幕与歌曲播放时间相互独立，不需要按秒切分时间轴）。

用中文写作，作品名与角色名保留日文原名。只输出一个合法 JSON 对象（字符串内部使用「」而非未转义英文双引号）。"""


def _clip(value: Any, n: int) -> str:
    return " ".join(str(value or "").split())[:n]


def _check_id(value: Any, *, allow_empty: bool = False) -> str | None:
    s = str(value or "").strip()
    if not s:
        return "" if allow_empty else None
    return s if _ID_RE.match(s) else None


def _publish_story_event(song_id: str, story_id: int, **details: Any) -> None:
    publish_space_event(
        "resource_changed",
        {"collection": "song_art", "kind": "story", "song_id": song_id, "story_id": int(story_id), **details},
    )


def _join_sentences(parts: list[str]) -> str:
    out: list[str] = []
    for raw in parts:
        s = str(raw or "").strip()
        if not s:
            continue
        if s[-1] not in "。！？.!?":
            s += "。"
        out.append((" " + s) if (out and out[-1][-1] in ".!?") else s)
    return "".join(out)


def _scene_prompt_chars(sc: dict[str, Any]) -> int:
    return sum(len(str(sc.get(k) or "").strip()) for k in ("subject", "scene", "camera"))


def _extract_story_json(raw_text: str) -> dict[str, Any]:
    text = str(raw_text or "").strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.I)
    chunks = [fence.group(1).strip()] if fence else []
    chunks.append(text)
    decoder = json.JSONDecoder()
    fallback: dict[str, Any] | None = None
    for chunk in chunks:
        pos = 0
        while pos < len(chunk):
            idx = chunk.find("{", pos)
            if idx < 0:
                break
            try:
                obj, end = decoder.raw_decode(chunk, idx)
            except json.JSONDecodeError:
                pos = idx + 1
                continue
            if isinstance(obj, dict):
                if "scenes" in obj:
                    return obj
                fallback = obj
            pos = max(idx + 1, end)
    if fallback is not None:
        return fallback
    raise BoardError("故事分镜 JSON 解析失败")


def _role_record(team_key: str, work: mcc.Work, role: mcc.Role, *, image_id: int | None = None) -> dict[str, Any]:
    return {
        "team": team_key,
        "work": work.ja,
        "name": role.ja,
        "look": role.look,
        "official_url": mcc.role_official_url(work.ja, role.ja),
        "image_id": image_id,
    }


def _target_cast_count(count_mode: str, fallback: int = 2) -> int:
    cm = str(count_mode or "auto").strip().lower()
    if cm == "all":
        return 4
    if cm == "few":
        return 2
    return max(1, min(4, int(fallback or 2)))


def select_fair_cast(
    *,
    artist: str = "",
    album: str = "",
    title: str = "",
    lore: str = "",
    req_subject: str = "",
    req_cast: Any = None,
    prefs: dict[str, Any] | None = None,
    locked_deck: dict[str, Any] | None = None,
    count: int | None = None,
    rng: random.Random | None = None,
) -> list[dict[str, Any]]:
    """严格遵循用户画图参数与曲目原作选出故事角色：按歌模式未命中原作时返回空列表，绝不从全库随机塞无关动漫角色。"""
    del title
    picker = rng or random.SystemRandom()
    subj = str(req_subject or (prefs or {}).get("subject") or "auto").strip().lower()
    if subj == "scenery":
        return []

    target_count = (
        max(1, min(4, int(count)))
        if count is not None
        else _target_cast_count(str((prefs or {}).get("count") or "auto"), fallback=2)
    )
    chosen: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    def _add(team_key: str, work: mcc.Work, role: mcc.Role, image_id: int | None = None) -> None:
        if role.ja in seen_names or len(chosen) >= 4:
            return
        seen_names.add(role.ja)
        chosen.append(_role_record(team_key, work, role, image_id=image_id))

    def _add_by_name(team_hint: str, name_hint: str, image_id: int | None = None) -> bool:
        resolved = mcc.resolve_cast_name(name_hint)
        if resolved is None:
            return False
        r_team, r_name = resolved
        target_team = team_hint if team_hint in mcc.CAST_CATALOG else (r_team if r_team in mcc.CAST_CATALOG else "")
        entries = [(target_team, mcc.CAST_CATALOG[target_team])] if target_team else list(mcc.CAST_CATALOG.items())
        for tk, work in entries:
            if not r_name:
                if work.members:
                    _add(tk, work, picker.choice(work.members), image_id=image_id)
                    return True
                continue
            for role in work.members:
                if role.ja == r_name:
                    _add(tk, work, role, image_id=image_id)
                    return True
        return False

    def _add_from_cast_dict(raw_cast: dict[str, Any], *, limit: int) -> None:
        coerced = {k: (None if isinstance(v, list) and len(v) == 0 else v) for k, v in raw_cast.items()}
        norm = mcc.normalize_cast(coerced)
        if not norm:
            return
        # 1) 先收集用户显式点名的具体成员
        named_roles: list[tuple[str, mcc.Work, mcc.Role]] = []
        whole_teams: list[tuple[str, mcc.Work, list[mcc.Role]]] = []
        for team_key, names in norm.items():
            work = mcc.CAST_CATALOG.get(team_key)
            if not work:
                continue
            if names:
                for n in names:
                    for role in work.members:
                        if role.ja == n:
                            named_roles.append((team_key, work, role))
            else:
                whole_teams.append((team_key, work, list(work.members)))

        if named_roles:
            # 用户明确挑了 1~4 人：原样保留，绝不硬塞随机路人
            picked_named = named_roles if len(named_roles) <= 4 else picker.sample(named_roles, min(4, limit))
            for tk, work, role in picked_named:
                _add(tk, work, role)

        rem = max(0, limit - len(chosen))
        if whole_teams and rem > 0:
            # 对整团选中（空列表代表该团全员可选）：均匀按团抽选，严禁溢出到别的动漫
            buckets: list[list[tuple[str, mcc.Work, mcc.Role]]] = []
            for tk, work, members in whole_teams:
                pool_m = [(tk, work, r) for r in members if r.ja not in seen_names]
                picker.shuffle(pool_m)
                if pool_m:
                    buckets.append(pool_m)
            while rem > 0 and any(buckets):
                for b in buckets:
                    if rem <= 0:
                        break
                    if b:
                        tk, work, role = b.pop()
                        _add(tk, work, role)
                        rem -= 1

    def _add_from_song_library(*, limit: int) -> bool:
        lib = mcc.library_cast(artist, album)
        if lib is None and lore and not mcc.is_known_real_artist(artist, album):
            hints = [m.group(1).strip() for m in _LORE_ARTIST_HINT_RE.finditer(lore) if m.group(1).strip()]
            if hints:
                lib = mcc.library_cast("、".join(hints), album)
        if lib is None or not lib.work_ja:
            return False
        pool_names = set(lib.roles_ja or ())
        catalog_cands: list[tuple[str, mcc.Work, mcc.Role]] = []
        for tk, work in mcc.CAST_CATALOG.items():
            if work.ja == lib.work_ja:
                for r in work.members:
                    if not pool_names or r.ja in pool_names:
                        catalog_cands.append((tk, work, r))
        if catalog_cands:
            cands = catalog_cands
            if len(cands) > limit:
                cands = picker.sample(cands, limit)
            for tk, work, role in cands:
                _add(tk, work, role)
            return bool(chosen)
        # 兼容 OTHER_WORKS（不在 CAST_CATALOG 但命中内置人设卡）
        looks_map = dict(lib.looks or ())
        role_names = list(lib.roles_ja or ())
        if len(role_names) > limit:
            role_names = picker.sample(role_names, limit)
        for rname in role_names:
            if rname in seen_names or len(chosen) >= 4:
                continue
            seen_names.add(rname)
            chosen.append({
                "team": "library",
                "work": lib.work_ja,
                "name": rname,
                "look": looks_map.get(rname, ""),
                "official_url": mcc.role_official_url(lib.work_ja, rname),
                "image_id": None,
            })
        return bool(chosen)

    # 1. 本次请求显式传入 cast
    if isinstance(req_cast, list):
        for item in req_cast:
            if isinstance(item, dict):
                _add_by_name(str(item.get("team") or ""), str(item.get("name") or ""), image_id=item.get("image_id"))
            elif isinstance(item, str):
                _add_by_name("", item)
        if chosen:
            return chosen
    elif isinstance(req_cast, dict) and req_cast:
        _add_from_cast_dict(req_cast, limit=target_count)
        if chosen:
            return chosen

    # 1.5 本次请求或专辑直接指定了团键或角色名（如 "kessoku" / "伊地知虹夏"）
    raw_subj_text = str(req_subject or (prefs or {}).get("subject") or "").strip()
    if raw_subj_text and subj not in (*SUBJECT_MODES, "cast", "auto", ""):
        resolved_subj = mcc.resolve_cast_name(raw_subj_text)
        if resolved_subj is not None:
            r_team, r_name = resolved_subj
            if r_team in mcc.CAST_CATALOG:
                _add_from_cast_dict({r_team: [r_name] if r_name else None}, limit=target_count)
                if chosen:
                    return chosen

    # 2. 用户在「画谁」里明确设定了指定阵容 / 混搭阵容
    saved_cast = (prefs or {}).get("cast")
    if subj in ("cast", "mix"):
        if isinstance(saved_cast, dict) and saved_cast:
            _add_from_cast_dict(saved_cast, limit=target_count)
            if chosen:
                return chosen
        for fav in (prefs or {}).get("favorites") or []:
            if len(chosen) >= target_count:
                break
            _add_by_name("", str(fav))
        return chosen

    # 3. 虹夏同框模式：必带伊地知虹夏 + 优先搭档本曲原作角色或用户自选/收藏角色（绝不全库盲抽路人）
    if subj == "nijika_cast":
        _add_by_name("", "伊地知虹夏")
        if target_count > 1:
            _add_from_song_library(limit=max(1, target_count - len(chosen)))
            if len(chosen) < target_count and isinstance(saved_cast, dict) and saved_cast:
                _add_from_cast_dict(saved_cast, limit=target_count)
            for fav in (prefs or {}).get("favorites") or []:
                if len(chosen) >= target_count:
                    break
                _add_by_name("", str(fav))
        return chosen

    # 4. 单曲 / 歌手已锁定角色参考底牌（Deck）
    if isinstance(locked_deck, dict) and locked_deck.get("image_ids"):
        deck_name = str(locked_deck.get("character_name") or "").strip()
        first_img_id = int(locked_deck["image_ids"][0])
        if deck_name and _add_by_name("", deck_name, image_id=first_img_id):
            return chosen
        if deck_name:
            return [{
                "team": "deck",
                "work": "",
                "name": deck_name,
                "look": "",
                "official_url": "",
                "image_id": first_img_id,
            }]

    # 5. 按歌 / 原作角色模式：只匹配本曲原作角色；未命中时返回空列表，交由导演按歌曲原创人物或纯景物，严禁乱抽无关角色
    if subj in ("song", "character", "auto", ""):
        _add_from_song_library(limit=target_count)
        return chosen

    return chosen


async def resolve_cast_refs(
    st: Any,
    cast_roles: list[dict[str, Any]],
    *,
    actor: str,
    artist: str = "",
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for role in cast_roles:
        rec = dict(role)
        if rec.get("image_id"):
            out.append(rec)
            continue
        url = str(rec.get("official_url") or "").strip()
        if not url:
            out.append(rec)
            continue
        async with st.pool.acquire() as conn:
            cached_id = await _cached_ref_image_id(conn, url)
        if cached_id is not None:
            rec["image_id"] = int(cached_id)
            out.append(rec)
            continue
        try:
            raw = await atelier.fetch_web_image(url)
            if raw and space_wallpaper.sniff_image(raw) is not None:
                async with st.pool.acquire() as conn:
                    stored = await atelier.store_image(
                        conn, raw, actor=actor, role="ref", sealer=st.sealer,
                        blob_dir=getattr(getattr(st, "settings", None), "blob_dir", None),
                    )
                    await _cache_ref_image(conn, url=url, image_id=int(stored["id"]), label=rec.get("name", ""), artist=artist)
                rec["image_id"] = int(stored["id"])
        except Exception:  # noqa: BLE001 — 单张立绘拉取失败自动降级纯文字设定
            log.info("story: 官方立绘 %s 下载跳过", rec.get("name"), exc_info=True)
        out.append(rec)
    return out


async def _read_story_prefs(conn: asyncpg.Connection) -> dict[str, Any]:
    rows = await conn.fetch(
        "SELECT key, value FROM settings WHERE key = ANY($1::text[])",
        [SUBJECT_KEY, CAST_KEY, COUNT_KEY, FAVORITES_KEY, STYLE_KEY, POOL_KEY, FIXED_KEY, OUTFIT_KEY, STORY_MODE_KEY, STORY_SCENES_KEY],
    )
    bag = {r["key"]: r["value"] for r in rows}
    subject = bag.get(SUBJECT_KEY, DEFAULT_SUBJECT)
    cast = mcc.normalize_cast(bag.get(CAST_KEY)) if subject in ("cast", "mix", "nijika_cast") else {}
    raw_scenes = str(bag.get(STORY_SCENES_KEY) or "")
    story_scenes = int(raw_scenes) if raw_scenes.isdigit() and 2 <= int(raw_scenes) <= 8 else STORY_DEFAULT_SCENES
    return {
        "subject": subject if subject in (*SUBJECT_MODES, "cast") else DEFAULT_SUBJECT,
        "cast": cast,
        "count": bag.get(COUNT_KEY) if bag.get(COUNT_KEY) in mcc.CAST_COUNTS else "auto",
        "favorites": mcc.normalize_favorites(bag.get(FAVORITES_KEY)),
        "style": bag.get(STYLE_KEY) or DEFAULT_STYLE,
        "style_pool": list(clean_pool(bag.get(POOL_KEY))),
        "style_fixed": bag.get(FIXED_KEY) if bag.get(FIXED_KEY) in ALL_STYLE_CATALOG else DEFAULT_FIXED,
        "default_outfit": bag.get(OUTFIT_KEY) if bag.get(OUTFIT_KEY) in DEFAULT_OUTFITS else DEFAULT_OUTFIT,
        "story_mode": bag.get(STORY_MODE_KEY) if bag.get(STORY_MODE_KEY) in STORY_DEFAULT_MODES else "auto",
        "story_scenes": story_scenes,
    }


def _to_int_ms(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        ms = int(round(float(val)))
        return ms if ms >= 0 else None
    except (TypeError, ValueError):
        return None


def _format_timed_lyrics(raw_lines: Any) -> tuple[str, int, bool]:
    lines = raw_lines
    if isinstance(lines, str):
        try:
            lines = json.loads(lines)
        except json.JSONDecodeError:
            lines = []
    if not isinstance(lines, list):
        return "", 0, False
    out_rows: list[str] = []
    max_ms = 0
    for ln in lines:
        if isinstance(ln, dict):
            txt = str(ln.get("text") or "").strip()
            sub = _LYRIC_TRANSLATOR_WATERMARK_RE.sub("", str(ln.get("sub") or ln.get("translation") or "")).strip()
            s_ms = _to_int_ms(ln.get("startMs"))
            if s_ms is None:
                s_ms = _to_int_ms(ln.get("t"))
            e_ms = _to_int_ms(ln.get("endMs"))
            if e_ms is None and s_ms is not None:
                dur = _to_int_ms(ln.get("d"))
                if dur is not None and dur > 0:
                    e_ms = s_ms + dur
            if e_ms is not None:
                max_ms = max(max_ms, e_ms)
            elif s_ms is not None:
                max_ms = max(max_ms, s_ms + 4000)
            if not txt:
                continue
            out_rows.append(f"{txt}" + (f"（{sub}）" if sub else ""))
        elif str(ln).strip():
            out_rows.append(str(ln).strip())
    if not out_rows:
        return "", max_ms, False
    budget = 4800
    full_text = "\n".join(out_rows)
    if len(full_text) <= budget:
        return full_text, max_ms, True
    # 超长歌词按全曲均匀抽行（覆盖开头、中段副歌与结尾），不截断丢掉高潮与尾声
    step = max(1, len(out_rows) / 64.0)
    sampled: list[str] = []
    idx = 0.0
    used: set[int] = set()
    while int(idx) < len(out_rows):
        i = int(idx)
        if i not in used:
            used.add(i)
            sampled.append(out_rows[i])
        idx += step
    if (len(out_rows) - 1) not in used:
        sampled.append(out_rows[-1])
    return "\n".join(sampled)[:budget], max_ms, True


async def _collect_story_material(
    conn: asyncpg.Connection,
    st: Any,
    *,
    song_id: str,
    title: str,
    artist: str,
    album: str = "",
    duration_ms: int,
) -> dict[str, Any]:
    hidden = False
    try:
        hidden = bool(await conn.fetchval("SELECT 1 FROM music_lyrics_hidden WHERE song_id = $1", song_id))
    except Exception:  # noqa: BLE001
        hidden = False

    allow_live_ext = (
        getattr(st, "music_media_transport", None) is not None
        or (getattr(st, "music_transport", None) is None and getattr(st, "llm_transport", None) is None)
    )

    lyrics_text, lyric_end_ms, has_lyrics = ("", 0, False)
    if not hidden:
        row = await conn.fetchrow("SELECT lines FROM music_lyrics_cache WHERE song_id = $1", song_id)
        if row and row["lines"]:
            lyrics_text, lyric_end_ms, has_lyrics = _format_timed_lyrics(row["lines"])
        if not lyrics_text:
            try:
                conf = await music.load(conn, st.sealer, st.settings)
                if conf.ready:
                    media_tr = getattr(st, "music_media_transport", None)
                    online = (
                        music_bring.Online.from_settings(st.settings, conf.user, getattr(st, "online_transport", None))
                        if allow_live_ext
                        else None
                    )
                    client = music.Client(conf, transport=getattr(st, "music_transport", None))
                    try:
                        doc = await asyncio.wait_for(
                            music_media.resolve_lyrics(
                                st.pool,
                                client,
                                song_id,
                                settings=st.settings,
                                online=online,
                                media_transport=media_tr,
                                external_enabled=allow_live_ext,
                            ),
                            timeout=10.0,
                        )
                        if isinstance(doc, dict) and doc.get("lines"):
                            lyrics_text, lyric_end_ms, has_lyrics = _format_timed_lyrics(doc["lines"])
                    finally:
                        await client.aclose()
                        if online is not None:
                            await online.aclose()
            except Exception:  # noqa: BLE001
                pass

    audio_row = None
    audio_profile = ""
    try:
        audio_row = await conn.fetchrow(
            "SELECT bpm, energy, calm, brightness, genres, moods, related_work FROM music_audio_features WHERE song_id = $1",
            song_id,
        )
        audio_profile = format_audio_profile(audio_row)
    except Exception:  # noqa: BLE001
        audio_row = None

    lore = ""
    try:
        got = await music_lore.cached(conn, title, artist)
        if not got and title and (getattr(st, "lore_transport", None) is not None or allow_live_ext):
            try:
                got = await asyncio.wait_for(
                    music_lore.lookup(
                        st.pool,
                        title,
                        artist,
                        album,
                        transport=getattr(st, "lore_transport", None),
                    ),
                    timeout=6.0,
                )
            except Exception:  # noqa: BLE001
                got = None
        lore = music_lore.render(got, limit=6) if got else ""
    except Exception:  # noqa: BLE001
        lore = ""

    mv_info = ""
    try:
        mv_row = await conn.fetchrow(
            "SELECT video_id, candidates FROM music_mv WHERE song_id = $1 ORDER BY checked_at DESC LIMIT 1",
            song_id,
        )
        if mv_row and mv_row["video_id"]:
            vid = str(mv_row["video_id"])
            cands = _as_json(mv_row["candidates"], [])
            mv_title = next(
                (str(c.get("title") or "") for c in (cands if isinstance(cands, list) else []) if isinstance(c, dict) and c.get("id") == vid),
                "",
            )
            if mv_title:
                mv_info = f"{mv_title}（YouTube {vid}）"
    except Exception:  # noqa: BLE001
        mv_info = ""

    eff_dur = max(int(duration_ms or 0), int(lyric_end_ms or 0), 180000 if duration_ms <= 0 else 0)
    return {
        "lyrics": lyrics_text,
        "has_lyrics": has_lyrics,
        "audio_profile": audio_profile,
        "energy": float(audio_row["energy"]) if audio_row and audio_row["energy"] is not None else None,
        "calm": float(audio_row["calm"]) if audio_row and audio_row["calm"] is not None else None,
        "lore": lore,
        "mv": mv_info,
        "duration_ms": max(30000, eff_dur),
    }


def resolve_narrative_mode(
    req_mode: str,
    *,
    has_lyrics: bool,
    energy: float | None,
    calm: float | None,
    scene_count: int | None = None,
) -> str:
    m = str(req_mode or "auto").strip().lower()
    if m in ("film", "comic4", "montage"):
        return m
    if scene_count == 4:
        return "comic4"
    e = energy * 100.0 if (energy is not None and 0 < energy <= 1.0) else energy
    c = calm * 100.0 if (calm is not None and 0 < calm <= 1.0) else calm
    if not has_lyrics or (c is not None and c >= 62.0 and (e is None or e <= 45.0)):
        return "montage"
    return "film"


def _resolve_style_key(
    req_style: str,
    prefs: dict[str, Any],
    *,
    req_pool: list[str] | None = None,
    album_style_key: str = "",
    recent_styles: list[str] | tuple[str, ...] = (),
    rng: random.Random | None = None,
) -> str:
    picker = rng or random.SystemRandom()
    sk = str(req_style or "").strip().lower()
    if sk in ALL_STYLE_CATALOG:
        return sk
    if req_pool:
        clean_req_pool = [k for k in req_pool if k in ALL_STYLE_CATALOG]
        if clean_req_pool:
            return picker.choice(clean_req_pool)
    alb_sk = str(album_style_key or "").strip().lower()
    if alb_sk in ALL_STYLE_CATALOG:
        return alb_sk
    style_mode = str(prefs.get("style") or DEFAULT_STYLE).strip().lower()
    if style_mode == "preset" and prefs.get("style_fixed") in ALL_STYLE_CATALOG:
        return str(prefs["style_fixed"])
    if style_mode in ("limited", "rotate"):
        pool = [k for k in (prefs.get("style_pool") or DEFAULT_POOL) if k in ALL_STYLE_CATALOG] or list(STYLE_CATALOG)
        return picker.choice(pool)
    # 按歌挑（auto）：遵循用户定稿的 40% 主力（胶片水彩/色粉点彩）+ 60% 其余随机，而非盲目全池平铺
    slot = auto_style_slot_choices(1, recent_style_keys=recent_styles, seed_text=f"{picker.random()}")[0]
    pool = [k for k in slot if k in STYLE_CATALOG] or list(AUTO_PRIMARY_STYLES)
    return picker.choice(pool)


def _scene_refs_for(
    scene: dict[str, Any],
    cast_spec: list[dict[str, Any]],
    *,
    anchor_image_id: int | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    raw_chars = scene.get("characters")
    if isinstance(raw_chars, list) and len(raw_chars) == 0:
        present = []
    elif isinstance(raw_chars, list):
        wanted = {str(n).strip() for n in raw_chars}
        present = [c for c in cast_spec if c.get("name") in wanted] or list(cast_spec)
    else:
        present = list(cast_spec)
    with_img = [c for c in present if c.get("image_id")]
    refs: list[dict[str, Any]] = [{"image_id": int(c["image_id"]), "role": "ref"} for c in with_img]
    if anchor_image_id:
        refs.append({"image_id": int(anchor_image_id), "role": "ref"})
    return with_img, refs


def compose_story_segments(
    *,
    scene: dict[str, Any],
    style_key: str,
    orientation: str,
    cast_names: list[str],
    has_anchor: bool,
    dialogue_mode: str,
    film_seed: str = "",
    user_note: str = "",
) -> tuple[dict[str, str], dict[str, Any]]:
    """按 Macro-to-Micro 与 Stage 1 五条铁律组装单幕画桌段落和生图参数。"""
    orient = normalize_orientation(orientation) or "landscape"
    draw_size = PORTRAIT_SIZE if orient == "portrait" else SIZE
    fields = scene.get("prompt_fields") if isinstance(scene.get("prompt_fields"), dict) else scene
    raw_subj = _BUBBLE_LEAK_RE.sub("", str(fields.get("subject") or scene.get("subject") or "")).strip()
    raw_scene = str(fields.get("scene") or scene.get("scene") or "").strip()
    raw_cam = sanitize_camera_orientation(str(fields.get("camera") or scene.get("camera") or "").strip(), draw_size)
    is_detail = bool(scene.get("is_detail_shot")) or (
        bool(_DETAIL_ONLY_CUE_RE.search(f"{raw_subj} {raw_cam}"))
        and not bool(_FULL_FIGURE_CUE_RE.search(f"{raw_subj} {raw_cam}"))
    )

    subj_parts: list[str] = []
    if cast_names:
        mapping = "、".join(f"第 {i} 张对应{name}" for i, name in enumerate(cast_names, 1))
        if not has_anchor:
            subj_parts.append(f"附官方立绘（{mapping}），{REF_USE_ZH}")
        else:
            idx = len(cast_names) + 1
            subj_parts.append(
                f"附参考图（{mapping}；第 {idx} 张是本故事第 1 幕的视觉锚点，仅用来保持服装款式、关键道具外形与笔触色调一致，"
                f"切勿复制第 {idx} 张的构图、机位、视角或人物站姿，本幕必须按下方新景别与新动作重新构图）。"
                f"前 {len(cast_names)} 张官方立绘只用来认五官、发色发型和瞳色，头身比与动作按本幕描述。"
            )
    elif has_anchor:
        if is_detail:
            subj_parts.append(
                "附参考图（第 1 张是本故事第 1 幕的视觉锚点，仅用来保持关键道具外形、环境材质与笔触色调一致，"
                "切勿复制原构图，也勿在特写或空镜中凭空加入多余人物）。"
            )
        else:
            subj_parts.append(
                "附参考图（第 1 张是本故事第 1 幕的视觉锚点，用来保持同一原创人物的五官发色发型、服装款式、关键道具外形与笔触色调一致，"
                "切勿复制第 1 张的构图、机位、视角或人物站姿，本幕必须按下方新景别与新动作重新构图；若本幕为空镜则勿凭空加入人物）。"
            )

    if not is_detail:
        subj_parts.append(ANIME_PROPORTION_ZH)
    subj_parts.append(raw_subj)
    if style_key == "mineral" and not is_detail and "露" not in raw_subj:
        subj_parts.append("人物双手自然清晰露在身前或道具上，手部完整自然。")

    bubble = _clip(scene.get("dialogue_bubble") or "", 6) if dialogue_mode == "minimal" else ""
    if bubble and bubble not in raw_subj:
        subj_parts.append(f"在画面合适留白处放一枚简洁干净的手绘白色漫画对白气泡，里面清晰写着「{bubble}」")

    canvas_lead = (
        "9:19.5 竖屏全幅插画，单幅完整画面完全铺满无边框"
        if orient == "portrait"
        else "16:10 横幅插画，单幅完整画面完全铺满无边框"
    )
    scene_full = _join_sentences([canvas_lead, raw_scene])

    eff_sk = style_key if style_key in ALL_STYLE_CATALOG else "editorial"
    if eff_sk == "film":
        style_text, post = resolve_film_stock(scene=raw_scene, camera=raw_cam, film_seed=film_seed, auto_vary=True)
    else:
        style_text = ALL_STYLE_CATALOG[eff_sk][1]
        post = ""

    base_avoid = "多格分镜、拼图、边框、暗角框、多余的手和肢体"
    avoid_text = f"logo、水印、{base_avoid}" if bubble else f"{BAN_ZH}、{base_avoid}"
    note_clean = _clip(user_note, 180)
    light_text = f"{raw_cam}（氛围倾向：{note_clean}）" if note_clean else raw_cam

    segs = atelier.normalize_segments({
        "style": style_text,
        "scene": scene_full,
        "subject": _join_sentences(subj_parts),
        "light": light_text,
        "avoid": avoid_text,
    })
    params = dict(
        atelier.DEFAULT_PARAMS,
        size=draw_size,
        quality="medium",
        n=1,
        postprocess=post,
        style_key=eff_sk,
    )
    return segs, params


def _build_director_prompt(
    *,
    title: str,
    artist: str,
    album: str = "",
    material: dict[str, Any],
    cast_spec: list[dict[str, Any]],
    subject_mode: str = "song",
    narrative_mode: str,
    dialogue_mode: str,
    style_key: str,
    scene_count: int,
    orientation: str,
    user_note: str = "",
    start_ms: int = 0,
    parent_bible: dict[str, Any] | None = None,
    prefix_scenes: list[dict[str, Any]] | None = None,
    start_scene_no: int = 1,
    has_existing_anchor: bool = False,
    anchor_summary: str = "",
    look_prompt: str = "",
) -> str:
    style_name = ALL_STYLE_CATALOG.get(style_key, ALL_STYLE_CATALOG["editorial"])[0]
    mode_label = NARRATIVE_LABELS.get(narrative_mode, narrative_mode)
    duration_ms = int(material["duration_ms"])
    orient_line = (
        "画幅方向：9:19.5 手机竖屏全幅（camera 请设计纵向构图与上下留白，禁止横幅）"
        if orientation == "portrait"
        else "画幅方向：16:10 桌面横幅（camera 按横向景深构图，禁止竖屏）"
    )
    if cast_spec:
        cast_lines = "\n".join(
            f"{i}. 《{c['work']}》 {c['name']}（外貌特征：{c['look'] or '照官方立绘'}）"
            for i, c in enumerate(cast_spec, 1)
        )
    elif str(subject_mode or "").strip().lower() == "scenery":
        cast_lines = "（本故事为纯粹空镜与风景氛围叙事：严禁出现任何人物、人影或剪影，全部 characters 留空数组 []。）"
    else:
        cast_lines = (
            "（本曲未指定内置二次元演员：请完全紧扣这首歌的歌词意象、情绪与背景，决定画 1～2 位原创动画人物贯穿全片"
            "或采用纯景物/意象叙事；若画原创人物，默认女性、绝不画三次元写实真人，并在 story_bible.outfit_lock 中写清发色、发型、瞳色与固定穿搭，"
            "各幕 characters 留空数组 []，严禁擅自拉其他动漫作品角色客串。）"
        )

    if dialogue_mode == "minimal":
        dial_rule = (
            "对白策略（极简漫画气泡）：仅通过 dialogue_bubble 字段给出 ≤6 字点睛短对白（或留空串），"
            "严禁把对白框、气泡文字说明写入 subject/scene/camera。"
        )
    else:
        dial_rule = "对白策略（纯视觉无字叙事）：画面绝不能出现任何文字或气泡，dialogue_bubble 全部留空串。"

    mode_guide = {
        "film": "按音乐段落起伏构思完整短篇电影（起-承-转-余韵），通过动作因果与光线推进故事。",
        "comic4": "按经典四格轻喜剧节奏（起-承-转-爆笑意外落点），充分发挥出场角色反差萌或乌龙制造喜剧感。",
        "montage": "采用诗意非线性梦境蒙太奇（时间倒叙、重复视觉母题、空间/光色 match cut 首尾呼应）；若为纯器乐切忌编造歌词剧情。",
    }.get(narrative_mode, "创作结构清晰、画面因果明确的多幕连续故事。")

    if has_existing_anchor and start_scene_no == 1:
        anchor_detail = f"：{anchor_summary}" if anchor_summary else ""
        anchor_line = (
            f"- 第 1 幕将直接锚定已有开场曲绘（不得推翻画面主体、穿搭与色调{anchor_detail}）；"
            "请准确概括第 1 幕开场定格，并让第 2~N 幕顺着该开场画面的光影、空间与情绪因果继续推进。"
        )
    else:
        anchor_line = (
            "- 第 1 幕必须在清晰稳定的中景/中远景里确立全片穿搭与关键道具，供后续锚点参考。"
            if start_scene_no == 1
            else f"- 这是从第 {start_scene_no - 1} 幕结束处分叉的平行后半程：严禁更改 story_bible 里的穿搭与道具，第 {start_scene_no} 幕必须切换与第 {start_scene_no - 1} 幕不同的景别和机位视角！"
        )

    schema = (
        '{\n'
        '  "story_title": "12字以内的故事标题",\n'
        '  "logline": "一句话概括整部故事的核心转折或情绪弧线",\n'
        '  "story_bible": {\n'
        '    "song_connection": "一句话说明本故事的核心意象、情绪弧线与这首歌歌词/主题的直接关联",\n'
        '    "outfit_lock": "全故事统一服装设定（原创人物须写清发色、发型、瞳色与固定穿搭）",\n'
        '    "key_props": ["贯穿全片的关键道具（1~2件源自歌曲意象、清晰好画的物品）"],\n'
        '    "spatial_arc": "空间与时间从首幕到末幕如何推移",\n'
        '    "color_arc": "光线与色调情绪变化弧线"\n'
        '  },\n'
        '  "scenes": [\n'
        '    {\n'
        f'      "scene_no": {start_scene_no},\n'
        '      "summary": "18字以内本幕概要",\n'
        '      "section_id": "intro|verse|chorus|bridge|interlude|outro",\n'
        '      "transition": "dissolve | cut | drift | breath",\n'
        '      "shot_type": "远景 / 中景 / 近景 / 局部特写 / 过肩 等",\n'
        '      "is_detail_shot": false,\n'
        '      "characters": ["本幕实际出场的角色日文原名"],\n'
        '      "dialogue_bubble": "",\n'
        '      "subject": "单一静止瞬间的谁与做什么（左右手落点清楚，绝不写多步连续动作）、神情与穿搭",\n'
        '      "scene": "地点、时间、环境",\n'
        '      "camera": "景别、机位角度、光线与主色（不写连续推拉运镜和画幅比例数字）"\n'
        '    }\n'
        '  ]\n'
        '}'
    )

    song_head = f"歌曲：《{title or '未命名'}》 — {artist or '未知歌手'}"
    if album and album.strip() and album.strip() != (title or "").strip():
        song_head += f"｜专辑：《{album.strip()}》"
    song_grounding_rule = (
        "- 紧扣歌曲铁律：整部故事的场景、道具、意象与情绪起承转合必须直接回应歌词与歌曲主题，严禁脱离歌词另编无关故事或只抓歌名单个字做文字游戏。"
        if material.get("lyrics")
        else "- 紧扣歌曲铁律：本曲无歌词，请严格贴合曲名、声学听感、歌曲背景与专辑气质构建视觉母题，切忌生编脱离曲风的无关日常。"
    )
    parts = [
        song_head,
        f"声学听感：{material['audio_profile']}" if material.get("audio_profile") else "声学听感：暂缺，请结合歌词/曲名氛围判断",
        ("歌词：\n" + material["lyrics"]) if material.get("lyrics") else "歌词：本曲暂无歌词或为纯器乐，请纯粹按音乐情绪、速度与标题氛围构思。",
        f"歌曲背景资料：\n{material['lore']}" if material.get("lore") else "",
        f"MV 线索：{material['mv']}" if material.get("mv") else "",
        f"出场演员：\n{cast_lines}",
        mcc.acting_notes([c["name"] for c in cast_spec]),
        "" if parent_bible or has_existing_anchor else mcc.cast_outfit_rules([c["name"] for c in cast_spec]),
        f"叙事形态：{mode_label}（{scene_count} 幕）｜指定画风：{style_key}（{style_name}）｜{orient_line}",
        mode_guide,
        dial_rule,
        f"硬约束：\n"
        f"{song_grounding_rule}\n"
        f"- scenes 严格输出 {scene_count} 幕，scene_no 从 {start_scene_no} 连续递增。\n"
        f"{anchor_line}\n"
        f"- 每幕只写一个定格瞬间，严禁「先…再…最后…」多段运镜/多阶段动作，绝不拆出分格。\n"
        f"- 每幕 subject+scene+camera 合计严格控制在 180～260 字；纯手部/静物无脸特写设 is_detail_shot=true。",
    ]
    if parent_bible and prefix_scenes:
        brief_pre = [{"scene_no": s["scene_no"], "summary": s["summary"], "shot_type": s.get("shot_type"), "subject": s["prompt_fields"]["subject"]} for s in prefix_scenes]
        parts.append(
            f"既有 story_bible（分叉必须严格继承）：\n{json.dumps(parent_bible, ensure_ascii=False)}\n"
            f"前 {len(prefix_scenes)} 幕既定剧情：\n{json.dumps(brief_pre, ensure_ascii=False)}"
        )
    if look_prompt:
        parts.append(look_prompt + "写进 story_bible 的穿搭，每幕保持一致；镜头仍按剧情每幕变化。")
    if user_note:
        parts.append(f"用户附加构想/分支要求：{user_note}")
    parts.append("请严格输出合法 JSON：\n" + schema)
    return "\n\n".join(p for p in parts if p)


def _check_plan_errors(doc: dict[str, Any], *, expected_count: int, start_ms: int, duration_ms: int, dialogue_mode: str) -> list[str]:
    del start_ms, duration_ms
    errs: list[str] = []
    scenes = doc.get("scenes")
    if not isinstance(scenes, list) or len(scenes) != expected_count:
        got = len(scenes) if isinstance(scenes, list) else 0
        return [f"scenes 数量为 {got}，必须严格等于 {expected_count}"]
    for i, sc in enumerate(scenes):
        if not isinstance(sc, dict):
            errs.append(f"第 {i + 1} 幕不是对象")
            continue
        chars = _scene_prompt_chars(sc)
        if chars < SCENE_CHARS_MIN or chars > SCENE_CHARS_MAX:
            errs.append(f"第 {i + 1} 幕文案总长 {chars} 字不在允许区间（目标 180~260，容差 {SCENE_CHARS_MIN}~{SCENE_CHARS_MAX}）")
        if dialogue_mode == "minimal" and len(_clip(sc.get("dialogue_bubble"), 20)) > 8:
            errs.append(f"第 {i + 1} 幕气泡对白超过 6 字上限")
    return errs


def _normalize_scenes(
    doc: dict[str, Any],
    *,
    expected_count: int,
    start_ms: int,
    duration_ms: int,
    start_scene_no: int,
    dialogue_mode: str,
    allowed_names: set[str],
) -> list[dict[str, Any]]:
    del start_ms, duration_ms
    raw_scenes = [s for s in (doc.get("scenes") or []) if isinstance(s, dict)][:expected_count]
    if len(raw_scenes) != expected_count:
        raise BoardError(f"分镜幕数不符（期望 {expected_count}，实际 {len(raw_scenes)}）")
    out: list[dict[str, Any]] = []
    for i, sc in enumerate(raw_scenes):
        no = start_scene_no + i
        trans = str(sc.get("transition") or "dissolve").strip().lower()
        if trans not in TRANSITIONS:
            trans = "dissolve"
        chars = [str(x).strip() for x in (sc.get("characters") or []) if str(x).strip() in allowed_names] if isinstance(sc.get("characters"), list) else []
        if isinstance(sc.get("characters"), list) and len(sc["characters"]) == 0:
            chars = []
        bubble = _clip(sc.get("dialogue_bubble"), 6) if dialogue_mode == "minimal" else ""
        subj = str(sc.get("subject") or "").strip()
        if dialogue_mode != "minimal":
            subj = _BUBBLE_LEAK_RE.sub("", subj).strip()
        out.append({
            "scene_no": no,
            "summary": _clip(sc.get("summary") or f"第{no}幕", 24),
            "section_id": _clip(sc.get("section_id") or "", 40),
            "start_ms": 0,
            "end_ms": 0,
            "transition": trans,
            "shot_type": _clip(sc.get("shot_type") or "", 32),
            "is_detail_shot": bool(sc.get("is_detail_shot")),
            "characters": chars,
            "dialogue_bubble": bubble,
            "prompt_fields": {
                "subject": subj[:450],
                "scene": str(sc.get("scene") or "").strip()[:300],
                "camera": str(sc.get("camera") or "").strip()[:300],
            },
        })
    return out


async def _plan_scenes_with_llm(
    st: Any,
    cfg: Any,
    prompt: str,
    *,
    expected_count: int,
    start_ms: int,
    duration_ms: int,
    start_scene_no: int,
    dialogue_mode: str,
    allowed_names: set[str],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if not getattr(cfg, "ready", False):
        raise BoardError("文字模型还没开")
    model = cfg.song_art_model()
    llm = LLM(cfg, transport=getattr(st, "llm_transport", None), timeout=BOARD_TIMEOUT, purpose=BOARD_PURPOSE, interactive=False, reasoning_effort="low")
    messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
    try:
        reply = await llm.chat(model, DIRECTOR_SYSTEM, messages, [], max_tokens=BOARD_MAX_TOKENS)
        raw_text = reply.text if reply else ""
        doc: dict[str, Any] | None = None
        errs: list[str] = []
        try:
            doc = _extract_story_json(raw_text)
            errs = _check_plan_errors(doc, expected_count=expected_count, start_ms=start_ms, duration_ms=duration_ms, dialogue_mode=dialogue_mode)
        except BoardError as exc:
            errs = [str(exc)]
        if errs or doc is None:
            if raw_text.strip() and getattr(reply, "raw_assistant", None):
                messages.append(reply.raw_assistant)
            messages.append({
                "role": "user",
                "content": "上次分镜有以下问题，请修正并只输出完整合法 JSON：\n" + "\n".join(f"- {e}" for e in errs),
            })
            reply2 = await llm.chat(model, DIRECTOR_SYSTEM, messages, [], max_tokens=BOARD_MAX_TOKENS)
            doc = _extract_story_json(reply2.text if reply2 else "")
            errs2 = _check_plan_errors(doc, expected_count=expected_count, start_ms=start_ms, duration_ms=duration_ms, dialogue_mode=dialogue_mode)
            if errs2:
                raise BoardError("；".join(errs2[:3]))
        scenes = _normalize_scenes(
            doc,
            expected_count=expected_count,
            start_ms=start_ms,
            duration_ms=duration_ms,
            start_scene_no=start_scene_no,
            dialogue_mode=dialogue_mode,
            allowed_names=allowed_names,
        )
        return doc, scenes
    except LLMError as exc:
        raise BoardError(f"文字模型没接上（{_clip(str(exc), 120)}）") from exc
    finally:
        await llm.aclose()


def _as_json(val: Any, default: Any) -> Any:
    if isinstance(val, str):
        try:
            return json.loads(val)
        except ValueError:
            return default
    return val if val is not None else default


def _scene_row_to_dict(r: asyncpg.Record) -> dict[str, Any]:
    iid = int(r["atelier_image_id"]) if r["atelier_image_id"] else None
    return {
        "id": int(r["id"]),
        "scene_no": int(r["scene_no"]),
        "summary": str(r["summary"] or ""),
        "section_id": str(r["section_id"] or ""),
        "start_ms": int(r["start_ms"] or 0),
        "end_ms": int(r["end_ms"] or 0),
        "transition": str(r["transition"] or "dissolve"),
        "shot_type": str(r["shot_type"] or ""),
        "is_detail_shot": bool(r["is_detail_shot"]),
        "characters": _as_json(r["characters"], []),
        "dialogue_bubble": str(r["dialogue_bubble"] or ""),
        "prompt_fields": _as_json(r["prompt_fields"], {}),
        "image_id": iid,
        "url": atelier.image_url(iid) if iid else "",
        "thumb_url": atelier.image_url(iid, thumb=True) if iid else "",
        "status": str(r["status"] or "pending"),
        "error": str(r["error"] or ""),
    }


def _story_row_to_dict(r: asyncpg.Record, scenes: list[asyncpg.Record]) -> dict[str, Any]:
    sc_list = [_scene_row_to_dict(s) for s in scenes]
    return {
        "id": int(r["id"]),
        "song_id": str(r["song_id"]),
        "title": str(r["title"] or ""),
        "artist": str(r["artist"] or ""),
        "orientation": str(r["orientation"] or "landscape"),
        "narrative_mode": str(r["narrative_mode"] or "film"),
        "narrative_label": NARRATIVE_LABELS.get(str(r["narrative_mode"] or "film"), "连续故事"),
        "dialogue_mode": str(r["dialogue_mode"] or "none"),
        "style_key": str(r["style_key"] or "film"),
        "story_title": str(r["story_title"] or "") or f"{r['title'] or '这首歌'}的连续故事",
        "logline": str(r["logline"] or ""),
        "story_bible": _as_json(r["story_bible"], {}),
        "cast_spec": _as_json(r["cast_spec"], []),
        "scene_count": int(r["scene_count"] or len(sc_list)),
        "duration_ms": int(r["duration_ms"] or 0),
        "parent_story_id": int(r["parent_story_id"]) if r["parent_story_id"] else None,
        "branch_from_scene": int(r["branch_from_scene"]) if r["branch_from_scene"] else None,
        "atelier_work_id": int(r["atelier_work_id"]) if r["atelier_work_id"] else None,
        "anchor_image_id": int(r["anchor_image_id"]) if r["anchor_image_id"] else None,
        "status": str(r["status"] or "planning"),
        "error": str(r["error"] or ""),
        "user_note": str(r["user_note"] or ""),
        "ready_count": sum(1 for s in sc_list if s["status"] == "ready"),
        "created_at": r["created_at"].isoformat() if getattr(r["created_at"], "isoformat", None) else str(r["created_at"] or ""),
        "scenes": sc_list,
    }


async def get_story(conn: asyncpg.Connection, story_id: int) -> dict[str, Any] | None:
    row = await conn.fetchrow("SELECT * FROM music_art_stories WHERE id = $1", int(story_id))
    if row is None:
        return None
    scenes = await conn.fetch(
        "SELECT * FROM music_art_story_scenes WHERE story_id = $1 ORDER BY scene_no ASC",
        int(story_id),
    )
    return _story_row_to_dict(row, scenes)


async def list_stories(
    conn: asyncpg.Connection,
    *,
    song_id: str = "",
    orientation: str = "",
    limit: int = 20,
) -> list[dict[str, Any]]:
    lim = max(1, min(50, int(limit or 20)))
    conds: list[str] = []
    args: list[Any] = []
    if song_id:
        args.append(song_id)
        conds.append(f"song_id = ${len(args)}")
    if orientation:
        args.append(orientation)
        conds.append(f"orientation = ${len(args)}")
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    args.append(lim)
    rows = await conn.fetch(
        f"SELECT * FROM music_art_stories {where} ORDER BY created_at DESC, id DESC LIMIT ${len(args)}",
        *args,
    )
    if not rows:
        return []
    ids = [int(r["id"]) for r in rows]
    sc_rows = await conn.fetch(
        "SELECT * FROM music_art_story_scenes WHERE story_id = ANY($1::bigint[]) ORDER BY story_id, scene_no ASC",
        ids,
    )
    by_sid: dict[int, list[asyncpg.Record]] = {i: [] for i in ids}
    for s in sc_rows:
        by_sid.setdefault(int(s["story_id"]), []).append(s)
    return [_story_row_to_dict(r, by_sid.get(int(r["id"]), [])) for r in rows]


def _spawn_story_task(story_id: int, coro: Any) -> None:
    task = asyncio.create_task(coro)
    _STORY_TASKS[int(story_id)] = task
    task.add_done_callback(lambda t: _STORY_TASKS.pop(int(story_id), None) if _STORY_TASKS.get(int(story_id)) is t else None)


async def wait_for_story(story_id: int, timeout: float = 30.0) -> None:
    task = _STORY_TASKS.get(int(story_id))
    if task is not None and not task.done():
        await asyncio.wait_for(asyncio.shield(task), timeout=timeout)


async def _fail_story(st: Any, story_id: int, song_id: str, error: str) -> None:
    msg = _clip(error, 300) or "连续故事没做成"
    async with st.pool.acquire() as conn:
        await conn.execute(
            "UPDATE music_art_stories SET status = 'failed', error = $2, updated_at = now() WHERE id = $1",
            int(story_id), msg,
        )
    _publish_story_event(song_id, story_id, status="failed", error=msg)


async def _enqueue_scenes_rows(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    story_row: dict[str, Any] | asyncpg.Record,
    scenes_rows: list[asyncpg.Record],
    cast_spec: list[dict[str, Any]],
    anchor_image_id: int | None,
    actor: str,
    note_override: str = "",
) -> int | None:
    work_id = int(story_row["atelier_work_id"]) if story_row["atelier_work_id"] else None
    story_title = str(story_row["story_title"] or story_row["title"] or "连续故事")
    total = int(story_row["scene_count"] or len(scenes_rows))
    film_seed = f"story:{story_row['id']}"
    look_params, _ = await art_presets.active_look(conn)
    for sc in scenes_rows:
        sc_dict = {
            "scene_no": int(sc["scene_no"]),
            "summary": str(sc["summary"] or ""),
            "is_detail_shot": bool(sc["is_detail_shot"]),
            "characters": _as_json(sc["characters"], []),
            "dialogue_bubble": str(sc["dialogue_bubble"] or ""),
            "prompt_fields": _as_json(sc["prompt_fields"], {}),
        }
        has_anchor = bool(anchor_image_id and int(sc["scene_no"]) > 1)
        no_char_refs = str(look_params.get("ref_mode") or "auto").strip().lower() == "none"
        if no_char_refs:
            ordered_cast = []
            refs = [{"image_id": int(anchor_image_id), "role": "ref"}] if has_anchor else []
        else:
            ordered_cast, refs = _scene_refs_for(
                sc_dict, cast_spec, anchor_image_id=int(anchor_image_id) if has_anchor else None,
            )
        segs, params = compose_story_segments(
            scene=sc_dict,
            style_key=str(story_row["style_key"] or "film"),
            orientation=str(story_row["orientation"] or "landscape"),
            cast_names=[str(c["name"]) for c in ordered_cast],
            has_anchor=has_anchor,
            dialogue_mode=str(story_row["dialogue_mode"] or "none"),
            film_seed=film_seed,
            user_note=note_override or str(story_row["user_note"] or ""),
        )
        if not has_anchor and not no_char_refs:
            _, ref_exec_prm = art_presets.resolve_ref_execution(
                look_params.get("ref_mode", "auto"),
                outfit_key=look_params.get("outfit", "auto"),
                board_subject=str(segs.get("subject") or ""),
                has_refs=bool(refs),
            )
            if ref_exec_prm:
                params = dict(params, **ref_exec_prm)
        tag = "锚点" if not has_anchor else "分镜"
        job_note = f"{story_title} · 第{sc['scene_no']}/{total}幕（{tag}）"
        work_id, version_id = await atelier.enqueue_work_version(
            conn, sealer,
            existing_work_id=work_id,
            title=f"故事 · {_clip(story_title, 28)}",
            author=SONG_ART,
            segments=segs,
            params=params,
            refs=refs,
            actor=actor,
            purpose=IMAGE_PURPOSE,
            awaiting=False,
            note=job_note,
        )
        await conn.execute(
            "UPDATE music_art_story_scenes SET atelier_version_id = $2, status = 'pending', error = '', updated_at = now() WHERE id = $1",
            int(sc["id"]), int(version_id),
        )
    if work_id and not story_row["atelier_work_id"]:
        await conn.execute(
            "UPDATE music_art_stories SET atelier_work_id = $2 WHERE id = $1 AND atelier_work_id IS NULL",
            int(story_row["id"]), int(work_id),
        )
    return work_id


async def _describe_anchor_image(
    conn: asyncpg.Connection,
    sealer: Sealer,
    anchor_image_id: int,
) -> tuple[str, str]:
    row = await conn.fetchrow(
        """SELECT i.id, v.params, v.segments
             FROM atelier_images i
             JOIN atelier_versions v ON v.id = i.version_id
            WHERE i.id = $1 AND i.archived_at IS NULL""",
        int(anchor_image_id),
    )
    if row is None:
        raise ValueError("参考画作不存在")
    sk = extract_version_style_key(row["params"])
    summary = ""
    if row["segments"] and sealer and sealer.ready:
        try:
            segs = json.loads(sealer.open(row["segments"]))
            if isinstance(segs, dict):
                parts = [
                    _clip(segs.get("subject"), 100),
                    _clip(segs.get("scene"), 100),
                ]
                summary = "；".join(p for p in parts if p)[:220]
        except Exception:  # noqa: BLE001
            summary = ""
    return sk, summary


async def start_story(
    st: Any,
    *,
    song_id: str,
    title: str = "",
    artist: str = "",
    album: str = "",
    album_id: str = "",
    orientation: str = "landscape",
    narrative_mode: str = "auto",
    dialogue_mode: str = "auto",
    style_key: str = "",
    style_pool: list[str] | None = None,
    subject: str = "",
    cast: Any = None,
    outfit: str = "",
    scene_count: int | None = None,
    duration_ms: int = 0,
    user_note: str = "",
    anchor_image_id: int | None = None,
    actor: str = "owner",
) -> dict[str, Any]:
    sid = _check_id(song_id)
    if sid is None:
        raise ValueError("歌曲编号不对")
    aid = _check_id(album_id, allow_empty=True) or ""
    orient = normalize_orientation(orientation) or "landscape"
    raw_mode = str(narrative_mode or "auto").strip().lower()
    if raw_mode not in NARRATIVE_MODES:
        raise ValueError("叙事形态不对")
    raw_dial = str(dialogue_mode or "auto").strip().lower()
    if raw_dial not in ("auto", *DIALOGUE_MODES):
        raise ValueError("对白模式不对")

    req_count = None
    if scene_count is not None:
        req_count = max(2, min(8, int(scene_count)))

    req_pool = [str(k).strip().lower() for k in (style_pool or []) if str(k).strip().lower() in ALL_STYLE_CATALOG] or None

    eff_anchor_id = int(anchor_image_id) if anchor_image_id is not None else None
    if eff_anchor_id is not None and eff_anchor_id <= 0:
        raise ValueError("锚点图编号不对")

    async with st.pool.acquire() as conn:
        anchor_style = ""
        anchor_summary = ""
        if eff_anchor_id is not None:
            anchor_style, anchor_summary = await _describe_anchor_image(conn, st.sealer, eff_anchor_id)
        prefs = await _read_story_prefs(conn)
        alb_pref = await get_album_art_prefs(conn, aid) if aid else {"style_key": "", "subject": ""}
        alb_style = str(alb_pref.get("style_key") or "").strip().lower()
        req_sk = str(style_key or "").strip().lower()
        recent_styles = await recent_result_styles(conn)
        if req_sk in ALL_STYLE_CATALOG:
            init_style = req_sk
        elif anchor_style in ALL_STYLE_CATALOG:
            init_style = anchor_style
        else:
            init_style = _resolve_style_key("", prefs, req_pool=req_pool, album_style_key=alb_style, recent_styles=recent_styles)
        eff_raw_mode = raw_mode if raw_mode != "auto" else str(prefs.get("story_mode") or "auto")
        if req_count is not None:
            eff_req_count = req_count
        elif eff_raw_mode == "comic4":
            eff_req_count = None
        else:
            eff_req_count = int(prefs["story_scenes"]) if prefs.get("story_scenes") else None
        init_mode = eff_raw_mode if eff_raw_mode != "auto" else ("comic4" if eff_req_count == 4 else "film")
        init_dial = raw_dial if raw_dial in DIALOGUE_MODES else ("minimal" if init_mode == "comic4" else "none")
        init_count = eff_req_count or (4 if init_mode == "comic4" else 6)
        row = await conn.fetchrow(
            """INSERT INTO music_art_stories
               (song_id, title, artist, orientation, narrative_mode, dialogue_mode, style_key,
                scene_count, duration_ms, anchor_image_id, status, user_note)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, 'planning', $11)
               RETURNING *""",
            sid, _clip(title, 120), _clip(artist, 120), orient,
            init_mode, init_dial, init_style, init_count, max(0, int(duration_ms or 0)),
            eff_anchor_id, _clip(user_note, 300),
        )
        story = _story_row_to_dict(row, [])

    story_id = int(story["id"])
    _publish_story_event(sid, story_id, status="planning")
    _spawn_story_task(
        story_id,
        _run_story_pipeline(
            st,
            story_id=story_id,
            song_id=sid,
            title=_clip(title, 120),
            artist=_clip(artist, 120),
            album=_clip(album, 120),
            album_id=aid,
            orientation=orient,
            raw_mode=eff_raw_mode,
            raw_dial=raw_dial,
            req_style=req_sk or anchor_style or init_style,
            req_pool=req_pool,
            req_subject=subject,
            req_cast=cast,
            req_outfit=outfit,
            req_count=eff_req_count,
            duration_ms=max(0, int(duration_ms or 0)),
            user_note=_clip(user_note, 300),
            anchor_image_id=eff_anchor_id,
            anchor_summary=anchor_summary,
            actor=actor,
        ),
    )
    return story


async def _run_story_pipeline(
    st: Any,
    *,
    story_id: int,
    song_id: str,
    title: str,
    artist: str,
    album: str,
    album_id: str = "",
    orientation: str,
    raw_mode: str,
    raw_dial: str,
    req_style: str,
    req_pool: list[str] | None = None,
    req_subject: str,
    req_cast: Any,
    req_outfit: str = "",
    req_count: int | None,
    duration_ms: int,
    user_note: str,
    anchor_image_id: int | None = None,
    anchor_summary: str = "",
    actor: str,
) -> None:
    try:
        async with st.pool.acquire() as conn:
            cfg = await load_config(conn, st.sealer)
            prefs = await _read_story_prefs(conn)
            alb_pref = await get_album_art_prefs(conn, album_id) if album_id else {"style_key": "", "subject": ""}
            locked_deck = await resolve_locked_deck(conn, song_id=song_id, artist=artist)
            recent_styles = await recent_result_styles(conn)
            material = await _collect_story_material(
                conn, st, song_id=song_id, title=title, artist=artist, album=album, duration_ms=duration_ms,
            )
            look_params, look_note = await art_presets.active_look(conn)
        if not getattr(cfg, "ready", False):
            raise BoardError("文字模型还没开")

        mode = resolve_narrative_mode(
            raw_mode, has_lyrics=bool(material["has_lyrics"]),
            energy=material.get("energy"), calm=material.get("calm"), scene_count=req_count,
        )
        count = req_count or (4 if mode == "comic4" else 6)
        dial = raw_dial if raw_dial in DIALOGUE_MODES else ("minimal" if mode == "comic4" else "none")
        style_key = _resolve_style_key(
            req_style, prefs,
            req_pool=req_pool,
            album_style_key=str(alb_pref.get("style_key") or ""),
            recent_styles=recent_styles,
        )
        eff_subject = req_subject or str(alb_pref.get("subject") or "")
        resolved_subject = str(eff_subject or prefs.get("subject") or "song").strip().lower()
        cast_raw = select_fair_cast(
            artist=artist, album=album, title=title, lore=str(material.get("lore") or ""),
            req_subject=eff_subject, req_cast=req_cast,
            prefs=prefs, locked_deck=locked_deck,
        )
        cast_spec = await resolve_cast_refs(st, cast_raw, actor=actor, artist=artist)
        allowed_names = {str(c["name"]) for c in cast_spec}
        effective_note = apply_outfit_to_note(
            user_note,
            outfit=req_outfit,
            default_outfit=str(prefs.get("default_outfit") or DEFAULT_OUTFIT),
            max_len=300,
        )
        director_prompt = _build_director_prompt(
            title=title, artist=artist, album=album, material=material, cast_spec=cast_spec,
            subject_mode=resolved_subject,
            narrative_mode=mode, dialogue_mode=dial, style_key=style_key,
            scene_count=count, orientation=orientation, user_note=effective_note,
            has_existing_anchor=anchor_image_id is not None,
            anchor_summary=anchor_summary,
            look_prompt=art_presets.build_preset_prompt(look_params, look_note),
        )
        doc, scenes = await _plan_scenes_with_llm(
            st, cfg, director_prompt,
            expected_count=count, start_ms=0, duration_ms=int(material["duration_ms"]),
            start_scene_no=1, dialogue_mode=dial, allowed_names=allowed_names,
        )
        if scenes and allowed_names and not scenes[0]["characters"] and not scenes[0]["is_detail_shot"]:
            scenes[0]["characters"] = sorted(allowed_names)

        bible = doc.get("story_bible") if isinstance(doc.get("story_bible"), dict) else {}
        story_title = _clip(doc.get("story_title") or f"{title or '这首歌'}的故事", 24)
        logline = _clip(doc.get("logline") or "", 180)
        work_id: int | None = None
        next_status = (
            ("ready" if len(scenes) <= 1 else "generating")
            if anchor_image_id is not None
            else "anchoring"
        )
        async with st.pool.acquire() as conn, conn.transaction():
            s_row = await conn.fetchrow(
                """UPDATE music_art_stories
                      SET narrative_mode = $2, dialogue_mode = $3, style_key = $4,
                          story_title = $5, logline = $6, story_bible = $7::jsonb, cast_spec = $8::jsonb,
                          scene_count = $9, duration_ms = $10, status = $11, error = '', updated_at = now()
                    WHERE id = $1
                    RETURNING *""",
                story_id, mode, dial, style_key, story_title, logline,
                json.dumps(bible, ensure_ascii=False), json.dumps(cast_spec, ensure_ascii=False),
                len(scenes), int(material["duration_ms"]), next_status,
            )
            if s_row is None:
                return
            for sc in scenes:
                is_preanchored = anchor_image_id is not None and int(sc["scene_no"]) == 1
                await conn.execute(
                    """INSERT INTO music_art_story_scenes
                       (story_id, scene_no, summary, section_id, start_ms, end_ms, transition,
                        shot_type, is_detail_shot, characters, dialogue_bubble, prompt_fields,
                        atelier_image_id, status)
                       VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10::jsonb, $11, $12::jsonb, $13, $14)""",
                    story_id, sc["scene_no"], sc["summary"], sc["section_id"], sc["start_ms"], sc["end_ms"],
                    sc["transition"], sc["shot_type"], sc["is_detail_shot"],
                    json.dumps(sc["characters"], ensure_ascii=False), sc["dialogue_bubble"],
                    json.dumps(sc["prompt_fields"], ensure_ascii=False),
                    int(anchor_image_id) if is_preanchored else None,
                    "ready" if is_preanchored else "pending",
                )
            if anchor_image_id is not None:
                rest_rows = await conn.fetch(
                    "SELECT * FROM music_art_story_scenes WHERE story_id = $1 AND scene_no >= 2 ORDER BY scene_no",
                    story_id,
                )
                if rest_rows:
                    work_id = await _enqueue_scenes_rows(
                        conn, st.sealer, story_row=s_row, scenes_rows=rest_rows,
                        cast_spec=cast_spec, anchor_image_id=int(anchor_image_id), actor=actor,
                    )
            else:
                first_row = await conn.fetchrow(
                    "SELECT * FROM music_art_story_scenes WHERE story_id = $1 AND scene_no = 1", story_id,
                )
                if first_row is not None:
                    work_id = await _enqueue_scenes_rows(
                        conn, st.sealer, story_row=s_row, scenes_rows=[first_row],
                        cast_spec=cast_spec, anchor_image_id=None, actor=actor,
                    )
        if work_id:
            atelier._changed(work_id)
            atelier.kick(st)
        _publish_story_event(song_id, story_id, status=next_status)
    except Exception as exc:  # noqa: BLE001
        log.warning("story: 创作流程失败 story_id=%s", story_id, exc_info=True)
        await _fail_story(st, story_id, song_id, str(exc))


async def on_atelier_job_finished(st: Any, *, version_id: int, image_id: int | None, error: str = "") -> bool:
    """画桌完成一张故事分镜图时的原子状态机：首幕成功后自动以它为视觉锚点并发入队第 2~N 幕。"""
    kick_work_id: int | None = None
    event_payload: tuple[str, int, str, int, int | None] | None = None

    async with st.pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            """SELECT s.id AS scene_id, r.id AS id, s.story_id, s.scene_no,
                      r.song_id, r.story_title, r.title, r.style_key, r.orientation, r.dialogue_mode,
                      r.cast_spec, r.scene_count, r.atelier_work_id, r.anchor_image_id,
                      r.status AS story_status, r.user_note
                 FROM music_art_story_scenes s
                 JOIN music_art_stories r ON r.id = s.story_id
                WHERE s.atelier_version_id = $1
                FOR UPDATE OF s, r""",
            int(version_id),
        )
        if row is None:
            return False

        story_id = int(row["story_id"])
        scene_id = int(row["scene_id"])
        scene_no = int(row["scene_no"])
        song_id = str(row["song_id"])

        if error or not image_id:
            err_msg = _clip(error, 300) or "没画成"
            await conn.execute(
                "UPDATE music_art_story_scenes SET status = 'failed', error = $2, updated_at = now() WHERE id = $1",
                scene_id, err_msg,
            )
            if row["story_status"] == "anchoring" and row["anchor_image_id"] is None and scene_no == 1:
                await conn.execute(
                    "UPDATE music_art_story_scenes SET status = 'failed', error = '首幕锚点没画成', updated_at = now() WHERE story_id = $1 AND scene_no > 1 AND status = 'pending'",
                    story_id,
                )
                final_status = "failed"
            else:
                st_list = [r["status"] for r in await conn.fetch("SELECT status FROM music_art_story_scenes WHERE story_id = $1", story_id)]
                if "pending" in st_list:
                    final_status = "generating"
                else:
                    final_status = "partial" if "ready" in st_list else "failed"
            await conn.execute(
                "UPDATE music_art_stories SET status = $2, error = $3, updated_at = now() WHERE id = $1",
                story_id, final_status, err_msg if final_status == "failed" else "",
            )
            event_payload = (song_id, story_id, final_status, scene_no, None)
        else:
            iid = int(image_id)
            await conn.execute(
                "UPDATE music_art_story_scenes SET atelier_image_id = $2, status = 'ready', error = '', updated_at = now() WHERE id = $1",
                scene_id, iid,
            )
            anchored = None
            if scene_no == 1:
                anchored = await conn.fetchval(
                    """UPDATE music_art_stories
                          SET anchor_image_id = $2, status = 'generating', error = '', updated_at = now()
                        WHERE id = $1 AND anchor_image_id IS NULL
                        RETURNING id""",
                    story_id, iid,
                )
                if anchored is None:
                    await conn.execute(
                        "UPDATE music_art_stories SET anchor_image_id = $2, updated_at = now() WHERE id = $1",
                        story_id, iid,
                    )
            if anchored is not None:
                rem = await conn.fetch(
                    "SELECT * FROM music_art_story_scenes WHERE story_id = $1 AND scene_no > 1 AND status = 'pending' AND atelier_version_id IS NULL ORDER BY scene_no ASC",
                    story_id,
                )
                if rem:
                    cast_spec = _as_json(row["cast_spec"], [])
                    kick_work_id = await _enqueue_scenes_rows(
                        conn, st.sealer, story_row=row, scenes_rows=rem,
                        cast_spec=cast_spec, anchor_image_id=iid, actor=SONG_ART,
                    )
                    final_status = "generating"
                else:
                    await conn.execute("UPDATE music_art_stories SET status = 'ready', updated_at = now() WHERE id = $1", story_id)
                    final_status = "ready"
            else:
                st_list = [r["status"] for r in await conn.fetch("SELECT status FROM music_art_story_scenes WHERE story_id = $1", story_id)]
                if "pending" in st_list:
                    final_status = "generating"
                elif "failed" in st_list:
                    final_status = "partial" if "ready" in st_list else "failed"
                else:
                    final_status = "ready"
                await conn.execute(
                    "UPDATE music_art_stories SET status = $2, error = '', updated_at = now() WHERE id = $1",
                    story_id, final_status,
                )
            event_payload = (song_id, story_id, final_status, scene_no, iid)

    if kick_work_id:
        atelier._changed(kick_work_id)
        atelier.kick(st)
    if event_payload is not None:
        psid, pid, pstat, pno, piid = event_payload
        _publish_story_event(psid, pid, status=pstat, scene_no=pno, **({"image_id": piid} if piid else {}))
    return True


async def branch_story(
    st: Any,
    *,
    parent_story_id: int,
    from_scene: int,
    note: str = "",
    actor: str = "owner",
) -> dict[str, Any]:
    async with st.pool.acquire() as conn:
        parent = await get_story(conn, parent_story_id)
        if parent is None:
            raise LookupError("找不到母故事")
        total = int(parent["scene_count"])
        k = int(from_scene)
        if k < 1 or k >= total:
            raise ValueError(f"只能从第 1 到第 {max(1, total - 1)} 幕之间分叉")
        prefix = [s for s in parent["scenes"] if s["scene_no"] <= k]
        if len(prefix) != k or any(s["status"] != "ready" or not s["image_id"] for s in prefix):
            raise ValueError("前几幕还没全部画完，暂时不能从这里分叉")
        anchor_id = parent["anchor_image_id"] or prefix[0]["image_id"]

        async with conn.transaction():
            row = await conn.fetchrow(
                """INSERT INTO music_art_stories
                   (song_id, title, artist, orientation, narrative_mode, dialogue_mode, style_key,
                    story_title, logline, story_bible, cast_spec, scene_count, duration_ms,
                    parent_story_id, branch_from_scene, anchor_image_id, status, user_note)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10::jsonb, $11::jsonb, $12, $13, $14, $15, $16, 'planning', $17)
                   RETURNING *""",
                parent["song_id"], parent["title"], parent["artist"], parent["orientation"],
                parent["narrative_mode"], parent["dialogue_mode"], parent["style_key"],
                _clip(f"{parent['story_title']}（分支）", 28), parent["logline"],
                json.dumps(parent["story_bible"], ensure_ascii=False),
                json.dumps(parent["cast_spec"], ensure_ascii=False),
                total, parent["duration_ms"], int(parent["id"]), k,
                int(anchor_id) if anchor_id else None, _clip(note, 300),
            )
            bid = int(row["id"])
            for ps in prefix:
                await conn.execute(
                    """INSERT INTO music_art_story_scenes
                       (story_id, scene_no, summary, section_id, start_ms, end_ms, transition,
                        shot_type, is_detail_shot, characters, dialogue_bubble, prompt_fields,
                        atelier_image_id, status)
                       VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10::jsonb, $11, $12::jsonb, $13, 'ready')""",
                    bid, ps["scene_no"], ps["summary"], ps["section_id"], ps["start_ms"], ps["end_ms"],
                    ps["transition"], ps["shot_type"], ps["is_detail_shot"],
                    json.dumps(ps["characters"], ensure_ascii=False), ps["dialogue_bubble"],
                    json.dumps(ps["prompt_fields"], ensure_ascii=False), int(ps["image_id"]),
                )
        story = await get_story(conn, bid)

    _publish_story_event(parent["song_id"], bid, status="planning", parent_story_id=int(parent["id"]))
    _spawn_story_task(
        bid,
        _run_branch_pipeline(st, branch_id=bid, parent=parent, prefix=prefix, note=_clip(note, 300), actor=actor),
    )
    return story  # type: ignore[return-value]


async def _run_branch_pipeline(
    st: Any,
    *,
    branch_id: int,
    parent: dict[str, Any],
    prefix: list[dict[str, Any]],
    note: str,
    actor: str,
) -> None:
    song_id = str(parent["song_id"])
    try:
        from_no = len(prefix)
        rem_count = int(parent["scene_count"]) - from_no
        start_ms = int(prefix[-1]["end_ms"])
        duration_ms = max(start_ms + rem_count * 1000, int(parent["duration_ms"]))
        async with st.pool.acquire() as conn:
            cfg = await load_config(conn, st.sealer)
            material = await _collect_story_material(
                conn, st, song_id=song_id, title=parent["title"], artist=parent["artist"], duration_ms=duration_ms,
            )
            material["duration_ms"] = duration_ms
        if not getattr(cfg, "ready", False):
            raise BoardError("文字模型还没开")

        cast_spec = list(parent["cast_spec"] or [])
        allowed_names = {str(c["name"]) for c in cast_spec if c.get("name")}
        prompt = _build_director_prompt(
            title=parent["title"], artist=parent["artist"], material=material, cast_spec=cast_spec,
            narrative_mode=parent["narrative_mode"], dialogue_mode=parent["dialogue_mode"],
            style_key=parent["style_key"], scene_count=rem_count, orientation=parent["orientation"],
            user_note=note or "给出一个情绪明显转向、耐人寻味的全新后半程结局",
            start_ms=start_ms, parent_bible=parent["story_bible"], prefix_scenes=prefix,
            start_scene_no=from_no + 1,
        )
        doc, new_scenes = await _plan_scenes_with_llm(
            st, cfg, prompt,
            expected_count=rem_count, start_ms=start_ms, duration_ms=duration_ms,
            start_scene_no=from_no + 1, dialogue_mode=parent["dialogue_mode"], allowed_names=allowed_names,
        )
        new_title = _clip(doc.get("story_title") or f"{parent['story_title']} · 另一条路", 28)
        new_logline = _clip(doc.get("logline") or parent["logline"], 180)
        work_id: int | None = None
        async with st.pool.acquire() as conn, conn.transaction():
            s_row = await conn.fetchrow(
                """UPDATE music_art_stories
                      SET story_title = $2, logline = $3, duration_ms = $4, status = 'generating', error = '', updated_at = now()
                    WHERE id = $1
                    RETURNING *""",
                branch_id, new_title, new_logline, duration_ms,
            )
            if s_row is None:
                return
            for sc in new_scenes:
                await conn.execute(
                    """INSERT INTO music_art_story_scenes
                       (story_id, scene_no, summary, section_id, start_ms, end_ms, transition,
                        shot_type, is_detail_shot, characters, dialogue_bubble, prompt_fields, status)
                       VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10::jsonb, $11, $12::jsonb, 'pending')""",
                    branch_id, sc["scene_no"], sc["summary"], sc["section_id"], sc["start_ms"], sc["end_ms"],
                    sc["transition"], sc["shot_type"], sc["is_detail_shot"],
                    json.dumps(sc["characters"], ensure_ascii=False), sc["dialogue_bubble"],
                    json.dumps(sc["prompt_fields"], ensure_ascii=False),
                )
            rem_rows = await conn.fetch(
                "SELECT * FROM music_art_story_scenes WHERE story_id = $1 AND scene_no > $2 ORDER BY scene_no ASC",
                branch_id, from_no,
            )
            anchor_id = int(s_row["anchor_image_id"]) if s_row["anchor_image_id"] else None
            work_id = await _enqueue_scenes_rows(
                conn, st.sealer, story_row=s_row, scenes_rows=rem_rows,
                cast_spec=cast_spec, anchor_image_id=anchor_id, actor=actor,
            )
        if work_id:
            atelier._changed(work_id)
            atelier.kick(st)
        _publish_story_event(song_id, branch_id, status="generating")
    except Exception as exc:  # noqa: BLE001
        log.warning("story: 分叉失败 branch_id=%s", branch_id, exc_info=True)
        await _fail_story(st, branch_id, song_id, str(exc))


async def redraw_scene(
    st: Any,
    *,
    story_id: int,
    scene_no: int,
    note: str = "",
    actor: str = "owner",
) -> dict[str, Any]:
    work_id: int | None = None
    async with st.pool.acquire() as conn, conn.transaction():
        s_row = await conn.fetchrow("SELECT * FROM music_art_stories WHERE id = $1 FOR UPDATE", int(story_id))
        if s_row is None:
            raise LookupError("找不到故事")
        if s_row["status"] == "planning":
            raise ValueError("故事还在构思中，请稍等")
        if int(scene_no) > 1 and s_row["anchor_image_id"] is None:
            raise ValueError("首幕锚点还在生成，请先等第 1 幕完成后再重画后续分镜")
        sc_row = await conn.fetchrow(
            "SELECT * FROM music_art_story_scenes WHERE story_id = $1 AND scene_no = $2 FOR UPDATE",
            int(story_id), int(scene_no),
        )
        if sc_row is None:
            raise LookupError("找不到那一幕")
        if sc_row["atelier_version_id"]:
            busy = await conn.fetchval(
                "SELECT 1 FROM atelier_jobs WHERE version_id = $1 AND state IN ('queued','running','awaiting')",
                int(sc_row["atelier_version_id"]),
            )
            if busy:
                raise ValueError("这一幕正在画，请稍等")
        anchor_id = None if int(scene_no) == 1 else (int(s_row["anchor_image_id"]) if s_row["anchor_image_id"] else None)
        next_story_status = "anchoring" if (int(scene_no) == 1 and anchor_id is None) else "generating"
        await conn.execute(
            "UPDATE music_art_stories SET status = $2, error = '', updated_at = now() WHERE id = $1",
            int(story_id), next_story_status,
        )
        cast_spec = _as_json(s_row["cast_spec"], [])
        work_id = await _enqueue_scenes_rows(
            conn, st.sealer, story_row=s_row, scenes_rows=[sc_row],
            cast_spec=cast_spec, anchor_image_id=anchor_id, actor=actor, note_override=_clip(note, 180),
        )
        out = await get_story(conn, int(story_id))
    if work_id:
        atelier._changed(work_id)
        atelier.kick(st)
    if out is not None:
        _publish_story_event(out["song_id"], int(story_id), status=out["status"], scene_no=int(scene_no))
    return out  # type: ignore[return-value]


async def delete_story(st: Any, *, story_id: int) -> bool:
    sid = int(story_id)
    running = _STORY_TASKS.get(sid)
    if running is not None and running is not asyncio.current_task() and not running.done():
        running.cancel()
        try:
            await running
        except BaseException:
            pass
    async with st.pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            "SELECT id, song_id, atelier_work_id FROM music_art_stories WHERE id = $1 FOR UPDATE", sid,
        )
        if row is None:
            return False
        song_id = str(row["song_id"])
        work_id = int(row["atelier_work_id"]) if row["atelier_work_id"] is not None else None
        vers = await conn.fetch(
            "SELECT atelier_version_id FROM music_art_story_scenes WHERE story_id = $1 AND atelier_version_id IS NOT NULL",
            sid,
        )
        vids = [int(v["atelier_version_id"]) for v in vers]
        if vids:
            await conn.execute(
                """UPDATE atelier_jobs
                      SET state = 'canceled', finished_at = now(), request_started_at = NULL, error = '故事已删除'
                    WHERE version_id = ANY($1::bigint[]) AND state IN ('queued','running','awaiting')""",
                vids,
            )
        await conn.execute("DELETE FROM music_art_stories WHERE id = $1", sid)
        if work_id is not None:
            ref_other = await conn.fetchval(
                """SELECT 1 FROM music_art_stories WHERE atelier_work_id = $1
                   UNION ALL
                   SELECT 1 FROM music_song_art WHERE atelier_work_id = $1
                   UNION ALL
                   SELECT 1 FROM atelier_images i
                     JOIN atelier_versions v ON v.id = i.version_id
                    WHERE v.work_id = $1
                      AND (
                          i.starred_at IS NOT NULL
                          OR EXISTS (SELECT 1 FROM music_art_story_scenes s WHERE s.atelier_image_id = i.id)
                          OR EXISTS (SELECT 1 FROM music_art_stories r WHERE r.anchor_image_id = i.id)
                          OR EXISTS (SELECT 1 FROM music_song_art a WHERE a.atelier_image_id = i.id)
                      )
                   LIMIT 1""",
                work_id,
            )
            if ref_other is None:
                await conn.execute("DELETE FROM atelier_works WHERE id = $1", work_id)
    _publish_story_event(song_id, sid, status="deleted")
    return True


async def _reconcile_terminal_story_jobs(st: Any, *, story_id: int | None = None, song_id: str | None = None) -> int:
    """把已进入终态（done/failed/canceled）但尚未回调场景表的一线画桌任务补投递给状态机。"""
    async with st.pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT s.atelier_version_id, j.state, j.last_image_id, j.error AS job_error
                 FROM music_art_story_scenes s
                 JOIN music_art_stories r ON r.id = s.story_id
                 CROSS JOIN LATERAL (
                     SELECT state, last_image_id, error
                       FROM atelier_jobs
                      WHERE version_id = s.atelier_version_id
                      ORDER BY id DESC
                      LIMIT 1
                 ) j
                WHERE s.status = 'pending'
                  AND s.atelier_version_id IS NOT NULL
                  AND r.status IN ('anchoring', 'generating')
                  AND ($1::bigint IS NULL OR r.id = $1)
                  AND ($2::text IS NULL OR r.song_id = $2)
                  AND j.state IN ('done', 'failed', 'canceled')
                ORDER BY s.story_id, s.scene_no""",
            story_id, song_id,
        )
    settled = 0
    for row in rows:
        iid = int(row["last_image_id"]) if row["last_image_id"] else None
        err = "" if iid else (str(row["job_error"] or "").strip() or "画桌任务未完成")
        if await on_atelier_job_finished(st, version_id=int(row["atelier_version_id"]), image_id=iid, error=err):
            settled += 1
    return settled


async def resume_pending_stories(st: Any) -> int:
    """服务启动后清理中断的故事任务、补收已出图未回调分镜并恢复卡在首幕交接点的故事。"""
    recovered = await _reconcile_terminal_story_jobs(st)
    async with st.pool.acquire() as conn:
        stuck_planning = await conn.fetch(
            "SELECT id, song_id FROM music_art_stories WHERE status = 'planning'"
        )
        for r in stuck_planning:
            if int(r["id"]) in _STORY_TASKS:
                continue
            await conn.execute(
                "UPDATE music_art_stories SET status = 'failed', error = '服务重启时中断，请重新创作', updated_at = now() WHERE id = $1",
                int(r["id"]),
            )
            recovered += 1

        anchoring_ready = await conn.fetch(
            """SELECT s.atelier_version_id, s.atelier_image_id
                 FROM music_art_stories r
                 JOIN music_art_story_scenes s ON s.story_id = r.id AND s.scene_no = 1
                WHERE r.status = 'anchoring' AND r.anchor_image_id IS NULL
                  AND s.status = 'ready' AND s.atelier_image_id IS NOT NULL AND s.atelier_version_id IS NOT NULL"""
        )
    for row in anchoring_ready:
        if await on_atelier_job_finished(st, version_id=int(row["atelier_version_id"]), image_id=int(row["atelier_image_id"])):
            recovered += 1
    async with st.pool.acquire() as conn:
        anchoring_dead = await conn.fetch(
            """SELECT r.id, r.song_id
                 FROM music_art_stories r
                 JOIN music_art_story_scenes s ON s.story_id = r.id AND s.scene_no = 1
                WHERE r.status = 'anchoring' AND r.anchor_image_id IS NULL
                  AND s.status = 'pending'
                  AND NOT EXISTS (
                      SELECT 1 FROM atelier_jobs j
                       WHERE j.version_id = s.atelier_version_id AND j.state IN ('queued','running','awaiting')
                  )"""
        )
        for r in anchoring_dead:
            sid = int(r["id"])
            if sid in _STORY_TASKS:
                continue
            await conn.execute(
                "UPDATE music_art_story_scenes SET status = 'failed', error = '服务重启时中断，请重画首幕', updated_at = now() WHERE story_id = $1 AND status = 'pending'",
                sid,
            )
            await conn.execute(
                "UPDATE music_art_stories SET status = 'failed', error = '服务重启时中断，请重画首幕', updated_at = now() WHERE id = $1",
                sid,
            )
            recovered += 1

        gen_rows = await conn.fetch("SELECT id FROM music_art_stories WHERE status = 'generating'")
        for gr in gen_rows:
            sid = int(gr["id"])
            open_cnt = await conn.fetchval(
                """SELECT count(*) FROM music_art_story_scenes s
                     JOIN atelier_jobs j ON j.version_id = s.atelier_version_id
                    WHERE s.story_id = $1 AND s.status = 'pending' AND j.state IN ('queued','running','awaiting')""",
                sid,
            )
            if int(open_cnt or 0) > 0:
                continue
            await conn.execute(
                "UPDATE music_art_story_scenes SET status = 'failed', error = '服务重启时队列丢失，请重画此幕', updated_at = now() WHERE story_id = $1 AND status = 'pending'",
                sid,
            )
            st_list = [r["status"] for r in await conn.fetch("SELECT status FROM music_art_story_scenes WHERE story_id = $1", sid)]
            final_s = "ready" if st_list and all(x == "ready" for x in st_list) else ("partial" if "ready" in st_list else "failed")
            await conn.execute(
                "UPDATE music_art_stories SET status = $2, error = $3, updated_at = now() WHERE id = $1",
                sid, final_s, "" if final_s == "ready" else "部分分镜中断",
            )
            recovered += 1
    return recovered


def build_routes(*, api_wrap: Any, state: Any, json_fn: Any, body_fn: Any) -> list[Route]:
    @api_wrap("read", owner_only=True)
    async def api_stories_list(request: Request, who: Principal) -> Response:
        del who
        raw_sid = request.query_params.get("song_id") or ""
        sid = _check_id(raw_sid, allow_empty=True)
        if sid is None:
            return json_fn(404, {"ok": False, "error": "not_found"})
        orient = normalize_orientation(request.query_params.get("orientation"))
        raw_lim = request.query_params.get("limit") or "20"
        lim = int(raw_lim) if raw_lim.isdigit() else 20
        async with state.pool.acquire() as conn:
            items = await list_stories(conn, song_id=sid, orientation=orient, limit=lim)
        if any(it.get("status") in ("anchoring", "generating") for it in items):
            if await _reconcile_terminal_story_jobs(state, song_id=sid or None):
                async with state.pool.acquire() as conn:
                    items = await list_stories(conn, song_id=sid, orientation=orient, limit=lim)
        return json_fn(200, {"ok": True, "stories": items})

    @api_wrap("read", owner_only=True)
    async def api_story_get(request: Request, who: Principal) -> Response:
        del who
        raw_id = str(request.path_params.get("story_id") or "")
        if not raw_id.isdigit():
            return json_fn(404, {"ok": False, "error": "not_found"})
        sid = int(raw_id)
        async with state.pool.acquire() as conn:
            story = await get_story(conn, sid)
        if story is None:
            return json_fn(404, {"ok": False, "error": "not_found"})
        if story.get("status") in ("anchoring", "generating"):
            if await _reconcile_terminal_story_jobs(state, story_id=sid):
                async with state.pool.acquire() as conn:
                    story = await get_story(conn, sid)
                if story is None:
                    return json_fn(404, {"ok": False, "error": "not_found"})
        return json_fn(200, {"ok": True, "story": story})

    @api_wrap("write", owner_only=True)
    async def api_story_create(request: Request, who: Principal) -> Response:
        body = await body_fn(request)
        if not isinstance(body, dict):
            return json_fn(400, {"ok": False, "error": "参数不对"})
        raw_count = body.get("scene_count")
        if raw_count is not None and (isinstance(raw_count, bool) or not isinstance(raw_count, int)):
            return json_fn(400, {"ok": False, "error": "幕数要是整数"})
        raw_dur = body.get("duration_ms") or 0
        try:
            dur_ms = max(0, int(raw_dur))
        except (TypeError, ValueError):
            dur_ms = 0
        raw_anchor = body.get("anchor_image_id")
        anchor_image_id: int | None = None
        if raw_anchor not in (None, ""):
            if isinstance(raw_anchor, bool) or not isinstance(raw_anchor, int) or raw_anchor <= 0:
                return json_fn(400, {"ok": False, "error": "锚点图编号不对"})
            anchor_image_id = int(raw_anchor)
        raw_pool = body.get("style_pool")
        style_pool_arg = raw_pool if isinstance(raw_pool, list) else None
        try:
            story = await start_story(
                state,
                song_id=str(body.get("song_id") or ""),
                title=str(body.get("title") or ""),
                artist=str(body.get("artist") or ""),
                album=str(body.get("album") or ""),
                album_id=str(body.get("album_id") or ""),
                orientation=str(body.get("orientation") or "landscape"),
                narrative_mode=str(body.get("narrative_mode") or "auto"),
                dialogue_mode=str(body.get("dialogue_mode") or "auto"),
                style_key=str(body.get("style_key") or ""),
                style_pool=style_pool_arg,
                subject=str(body.get("subject") or ""),
                cast=body.get("cast"),
                outfit=str(body.get("outfit") or ""),
                scene_count=raw_count,
                duration_ms=dur_ms,
                user_note=str(body.get("note") or body.get("user_note") or ""),
                anchor_image_id=anchor_image_id,
                actor=who.actor,
            )
        except ValueError as exc:
            return json_fn(400, {"ok": False, "error": str(exc)})
        return json_fn(200, {"ok": True, "story": story})

    @api_wrap("write", owner_only=True)
    async def api_story_branch(request: Request, who: Principal) -> Response:
        raw_id = str(request.path_params.get("story_id") or "")
        if not raw_id.isdigit():
            return json_fn(404, {"ok": False, "error": "not_found"})
        body = await body_fn(request)
        if not isinstance(body, dict):
            body = {}
        raw_from = body.get("from_scene")
        if isinstance(raw_from, bool) or not isinstance(raw_from, int):
            return json_fn(400, {"ok": False, "error": "要写清从第几幕分叉"})
        try:
            story = await branch_story(
                state, parent_story_id=int(raw_id), from_scene=raw_from,
                note=str(body.get("note") or ""), actor=who.actor,
            )
        except LookupError as exc:
            return json_fn(404, {"ok": False, "error": str(exc)})
        except ValueError as exc:
            return json_fn(400, {"ok": False, "error": str(exc)})
        return json_fn(200, {"ok": True, "story": story})

    @api_wrap("write", owner_only=True)
    async def api_scene_redraw(request: Request, who: Principal) -> Response:
        raw_id = str(request.path_params.get("story_id") or "")
        raw_no = str(request.path_params.get("scene_no") or "")
        if not raw_id.isdigit() or not raw_no.isdigit():
            return json_fn(404, {"ok": False, "error": "not_found"})
        body = await body_fn(request)
        note = str(body.get("note") or "") if isinstance(body, dict) else ""
        try:
            story = await redraw_scene(
                state, story_id=int(raw_id), scene_no=int(raw_no), note=note, actor=who.actor,
            )
        except LookupError as exc:
            return json_fn(404, {"ok": False, "error": str(exc)})
        except ValueError as exc:
            return json_fn(400, {"ok": False, "error": str(exc)})
        return json_fn(200, {"ok": True, "story": story})

    @api_wrap("write", owner_only=True)
    async def api_story_delete(request: Request, who: Principal) -> Response:
        del who
        raw_id = str(request.path_params.get("story_id") or "")
        if not raw_id.isdigit():
            return json_fn(404, {"ok": False, "error": "not_found"})
        ok = await delete_story(state, story_id=int(raw_id))
        if not ok:
            return json_fn(404, {"ok": False, "error": "not_found"})
        return json_fn(200, {"ok": True, "story_id": int(raw_id)})

    return [
        Route("/api/music/song-art/stories", api_stories_list, methods=["GET"]),
        Route("/api/music/song-art/stories", api_story_create, methods=["POST"]),
        Route("/api/music/song-art/stories/{story_id}", api_story_get, methods=["GET"]),
        Route("/api/music/song-art/stories/{story_id}", api_story_delete, methods=["DELETE"]),
        Route("/api/music/song-art/stories/{story_id}/branch", api_story_branch, methods=["POST"]),
        Route("/api/music/song-art/stories/{story_id}/scenes/{scene_no}/redraw", api_scene_redraw, methods=["POST"]),
    ]
