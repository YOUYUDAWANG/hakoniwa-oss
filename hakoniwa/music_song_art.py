"""听歌时的曲绘背景（v2：解绑自由创作与构图 + 工具联网查歌 + 角色立绘参考图 + 画桌队列 + 胶片暗房后处理）。

用户在播放页点「曲绘」才画（2026-11-16 需求说明：「曲绘感觉还是手动点击触发吧 不设上限」），收藏的歌可自动画，不设每日上限。
曲绘只盖在背景上、不往壁纸表里写，用户自己挂的壁纸也照样盖（同日：「听歌时盖过壁纸」）。壁纸卡带被锁时不换背景。

设置（2026-11-16 / 2026-11-17 用户拍板）：
- 画什么 subject：song / character / nijika / example_band / scenery / nijika_cast。
  曲库对得上的角色曲、团体曲（song / character / nijika_cast），程序写作品和角色的日文原名；
  每个人都有官方立绘时把立绘当参考图（一次最多 4 张），有人没有或图下不来就只写日文名。
  nijika、example_band、scenery 绝不挂载外部动漫角色立绘。
- 参考图边界（2026-11-17 用户决定）：停用专辑封面原图参考（避免封面大字、边框与商业赛璐珞污染胶片画风），配色只用文字写；
  参考图仅留给角色官方立绘与人设图。
- 跟着此刻走 moment（2026-11-17 用户决定）：默认关闭；手动开启时才严格按此刻的东京季节、时段与天气绘制。
- 画风 style：auto / preset / rotate / limited。选到「胶片水彩」（film）时，生成后自动执行三步 PIL 暗房胶片纸纹后处理，
  其余画师风格保留生图原图（2026-11-17 用户决定）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import unicodedata
from typing import Any, NamedTuple
from urllib.parse import quote, urlparse

import asyncpg
import httpx
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import atelier, blobstore, clock, music, music_lore, music_media, music_mv, nijika_drawings, space_wallpaper
from .auth import Principal
from .seal import Sealer
from .streams import publish_space_event
from .brain.llm import LLM, LLMError
from .brain.llm import load_config
from . import gphotos
from . import music_history

log = logging.getLogger(__name__)

SIZE = "1536x1024"
ALBUM_KEY = "music.song_art.album_reuse"
SUBJECT_KEY = "music.song_art.subject"
STYLE_KEY = "music.song_art.style"
POOL_KEY = "music.song_art.style_pool"
MOMENT_KEY = "music.song_art.moment"
AUTO_FAV_KEY = "music.song_art.auto_favorites"
# 「自动曲绘」：开着时每首歌都自动画（画过的直接盖上），不只收藏的歌。默认关；放满多久才画沿用收藏自动画。
AUTO_ALL_KEY = "music.song_art.auto_all"
# 自动画要先听满多少秒（0 是一放就画）。默认 10 秒，设置面板里可调；用来挡住快速切歌时白画。
AUTO_AFTER_KEY = "music.song_art.auto_after"
DEFAULT_AUTO_AFTER = 10
AUTO_AFTER_MAX = 600
# 「曲绘也盖住其他页面」：开着（默认）时去别的页也盖着；关了只在听歌页盖，离开回到原壁纸、回来再盖上。
EVERYWHERE_KEY = "music.song_art.everywhere"
# 「曲绘留作桌面」：开着时曲绘盖上后换歌、放完都不变回去，一直当桌面，直到下一张曲绘盖上或用户自己换壁纸。默认关。
# 现在留着的是哪张记在 PINNED_KEY（歌、设置、图片地址），刷新页面或换设备打开还是它。
KEEP_KEY = "music.song_art.keep"
PINNED_KEY = "music.song_art.pinned"
_PIN_URL_RE = re.compile(r"^/api/(?:music/song-art/[^/?#]{1,300}/image\?v=[a-z_\-.]{3,40}(?:&t=\d{1,12})?|atelier/images/\d{1,12}/image)$")
# 2026-11-16 用户点选（年轮 ）：画什么加「原作角色 / 歌手形象」「乐队群像四人」「只画风景不画人」「助手和歌里的角色同框」；
# 画风加「每次换一种」「按歌挑但限定范围」；加「跟着此刻走」「一首歌多张可切换」「收藏的歌自动画」。
SUBJECTS = ("song", "nijika", "character", "example_band", "scenery", "nijika_cast")
STYLES = ("auto", "preset", "rotate", "limited")
DEFAULT_SUBJECT = "song"
DEFAULT_STYLE = "auto"
_LOCK_KEY = 8726410516
_ID_RE = re.compile(r"^(?:[A-Za-z0-9_\-.]{1,96}|online:[a-z0-9_-]{2,24}:[A-Za-z0-9_\-.|=:]{1,140})$")

NIJIKA_LOOK = (
    "原创 2D 插画风格的箱庭默认陪伴角色（简洁温暖的日常气质，自然柔和的光影与干净的线条），"
    "穿搭与姿态随当前歌曲的氛围、季节与情绪自然变化。"
)
SLENDER_ZH = (
    "清新自然的 2D 动画插画比例与简洁流畅的线条轮廓，画面留白舒适、色彩柔和。"
)
SLENDER_FAR_ZH = "清新自然的 2D 动画远景人物轮廓，融入环境氛围。"
FILM_ZH = (
    "纪实 35mm 胶片实景与纯 2D 纸本水彩手绘结合的画集插画（Fujifilm Natura 1600 / Kodak Portra 400 胶片质感）："
    "环境具真实胶片摄影的空间层次与有机颗粒，柔和的高光光晕，褪色哑光、带怀旧感的暗部与粗纹水彩纸肌理；"
    "人物（若有）为 100% 纯 2D 动画手绘，采用粗糙画纸上有触感的哑光冷暖笔触对比与细腻受光半透明发丝散射质感；"
    "大色块干净透气，绝不要光滑塑料感上色。"
)
BAN_ZH = "画面崩坏、多指畸形、低画质涂抹、廉价塑料3D感、水印、杂乱文字"
BAN_SCENERY_ZH = "任何人物、人影、背影、手部、剪影、人脸、低画质涂抹、水印、杂乱文字、全画面背景重度虚化"

STYLE_CATALOG: dict[str, tuple[str, str]] = {
    "film": ("胶片水彩", FILM_ZH),
    "hechima": ("暖色赛璐珞", "干净的 2D 动画插画风格，温暖的深棕色细线稿，利落明快的赛璐珞色块与高光，"
                              "通透温暖的色调，灵动有神的双眼与自然环境反射光。"),
    "xilmo": ("厚涂笔触", "绘画厚涂笔触与赛璐珞结合，衣褶和发丝上有清晰可见、带触感的哑光笔触肌理，"
                          "温暖主光对冷调蓝紫阴影的张力对比，大色块舒展、带着风吹过的叙事氛围。"),
    "rella": ("逆光光影", "戏剧性的唯美逆光和轮廓光，光线穿过半透明发丝散射发亮，细腻精致的线条，诗意的电影感光影层次，情绪上的静谧感。"),
    "mignon": ("柔焦手绘", "柔和细腻的赛璐珞绘画感上色，针织与衬衫布料自然褶皱刻画考究，温暖生动的近景氛围。"),
    "pencil": ("彩铅水粉绘本", "彩色铅笔叠加不透明水粉的绘本插画风：画在偏灰的有色纸上，铅笔线条柔软细碎、留着笔触纹理，用色低饱和、灰调通透，"
                              "高光用白色水粉轻轻点出，整体安静克制；人物是干净的纯 2D 动画画风。"),
    "pastel": ("色粉笔手绘", "柔和的色粉笔手绘插画风：纸面带细腻的颗粒质感，线条用彩色铅笔勾得细而轻，颜色之间用指腹晕开的渐变过渡，"
                            "整体低饱和、雾面柔光，亮处点一点白色粉笔高光；人物是干净的纯 2D 动画画风。"),
    "marker": ("马克笔速写", "酒精马克笔速写插画风：颜色一层层叠出明显的笔触，线条用软头毛笔勾出粗细变化，高光处留出纸面白底，"
                            "整体饱和度高、干净通透，带一点现场速写的利落感；人物是干净的纯 2D 动画画风。"),
    "tv": ("TV 动画", "现代 TV 动画截图般的赛璐珞画风：干净均匀的细线稿，两到三阶的平涂阴影，明快清爽但不刺眼的配色，"
                      "背景是手绘水粉质感的动画美术背景，整体干净利落。"),
    "movie": ("动画电影", "剧场版动画电影剧照般的画风：通透高远的天空与云层，细腻的光线与空气透视，背景美术精细，"
                          "人物是干净的赛璐珞上色，色彩清澈，逆光处带一点柔和的镜头光晕。"),
    "citypop": ("City Pop", "80 年代复古 City Pop 唱片封面式插画：硬边大色块平涂，极简线稿，清澈的天蓝、薄荷绿、珊瑚粉与奶油白，"
                            "强烈而干净的日光与阴影，画面极简、留白充足。"),
    "watercolor": ("透明水彩", "透明水彩手绘绘本画风：纸面留白当高光，颜色水润晕染、边缘自然渗开，铅笔淡线稿若隐若现，配色清淡柔和，"
                              "画面通透有空气感，四周自然留出纸白。"),
    "editorial": ("杂志编辑风", "杂志编辑风插画：米白色纸底，流畅利落的墨色线稿，只用两三种低饱和点缀色做局部平涂，大面积留白，"
                                "像杂志内页的一幅插图，干净克制。"),
    "popmanga": ("波普漫画", "平涂波普漫画风：粗黑墨线，暖米白底色，只用三四种明快的色块，阴影用网点表现，构图利落，带一点复古漫画印刷感。"),
    "gouache": ("水粉手绘", "不透明水粉手绘背景美术画风：哑光厚实的色块，看得见的笔触，温暖饱满的自然色，"
                            "云、树和建筑有手绘的体积感；人物是干净的 2D 动画线稿与平涂。"),
    "riso": ("孔版印刷", "Risograph 孔版印刷风插画：只用两到三种专色叠印（珊瑚粉、青蓝、暖黄），带颗粒网点和轻微的套印错位，"
                         "大色块、少细节，有纸张的粗糙质感，构图简洁。"),
}
DEFAULT_POOL = tuple(STYLE_CATALOG)
# 画风设成「固定一种」（preset）时用哪一种，记在 FIXED_KEY，默认胶片水彩。每首歌按「画什么-画风」各存一张：
# 固定的是胶片时还叫 xxx-preset（和以前画的接得上），固定成别的画风时叫 xxx-preset.画风编号，换一种固定画风不会拿到另一种的旧图。
FIXED_KEY = "music.song_art.style_fixed"
DEFAULT_FIXED = "film"
VARIANTS = tuple(f"{a}-{b}" for a in SUBJECTS for b in STYLES) + tuple(
    f"{a}-preset.{k}" for a in SUBJECTS for k in STYLE_CATALOG if k != DEFAULT_FIXED)
KESSOKU_LOOK = (
    "原创四人独立乐队插画（纯 2D 动画画风）：四位风格各异的乐手在音乐空间或街景中自然同框，构图松弛有故事感。"
)

SONG_ART = "song_art"
SUBJECT_NAMES = {"song": "这首歌", "nijika": "助手形象", "character": "歌中人物", "example_band": "乐队群像",
                 "scenery": "风景", "nijika_cast": "助手同框"}
STYLE_NAMES = {"auto": "按歌挑", "preset": "固定一种", "rotate": "轮换", "limited": "限定范围"}

BOARD_PURPOSE = "music.song_art"
IMAGE_PURPOSE = "image.song_art"
RECENT_BOARDS = 8
LYRICS_MAX = 3000
BOARD_FIELD_MAX = 1500
USER_NOTE_MAX = 1000
# 写分镜一次回答的输出上限。有的模型把思考也算进输出，4096 会被思考占满、分镜正文写不出来。
BOARD_MAX_TOKENS = 12000
MAX_TOOL_ROUNDS = 8
MAX_REFS = 4

_TASKS: dict[tuple[str, str], asyncio.Task[Any]] = {}

_IMAGE_HEADERS = {
    "Cache-Control": "private, max-age=86400",
    "CDN-Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}


def _clip(value: Any, n: int) -> str:
    return " ".join(str(value or "").split())[:n]


def _clip_sentence(value: Any, n: int) -> str:
    """太长时截在最后一个完整句子处，不留半个词；整段没有句号才按词边界截断。"""
    text = " ".join(str(value or "").split())
    if len(text) <= n:
        return text
    head = text[:n]
    cut = max(head.rfind(c) for c in (". ", "。", "! ", "? ", "; ", "！", "？", "；"))
    return head[: cut + 1].strip() if cut >= n // 2 else head.rsplit(" ", 1)[0].rstrip(",;:")


def _check_id(value: Any, *, allow_empty: bool = False) -> str | None:
    text = str(value or "").strip()
    if not text and allow_empty:
        return ""
    if not _ID_RE.match(text) or ".." in text:
        return None
    return text


# 曲库里的歌手、专辑对得上才认出作品角色，写日文原名。对不上、或对上的只有助手，就返回 None。
# 拉丁别名要全名，避免「Saki」「Hiro」这类短词误伤。
class _Role:
    def __init__(self, ja: str, aliases: tuple[str, ...], *, nijika: bool = False) -> None:
        self.ja = ja
        self.aliases = (ja,) + aliases
        self.nijika = nijika


class _Work:
    def __init__(
        self,
        ja: str,
        short: str,
        aliases: tuple[str, ...],
        roles: tuple[_Role, ...],
        units: tuple[tuple[str, tuple[str, ...]], ...] = (),
    ) -> None:
        self.ja = ja
        self.short = short
        self.aliases = (ja,) + ((short,) if short else ()) + aliases
        self.roles = roles
        self.units = units


def _roles(*rows: tuple[str, tuple[str, ...]]) -> tuple[_Role, ...]:
    return tuple(_Role(ja, aliases) for ja, aliases in rows)


_WORKS: tuple[_Work, ...] = ()

_OFFICIAL_ART: dict[tuple[str, str], str] = {}

_REF_SENTENCE = (
    "已按角色名字顺序附上参考图：请对齐每位角色的五官、发色发型、服装配色与头身比例，"
    "动作与构图按本次画面重新绘制，不要照搬参考原图。"
)
_REF_CAST_ONLY_SENTENCE = (
    "已按同框角色顺序附上参考图（仅用于对齐同框角色的外貌与服装配色，不要照搬原图站姿）。"
)

_LATIN_ALIAS = re.compile(r"^[a-z0-9][a-z0-9 '&!.+-]*$")


class SongCast(NamedTuple):
    work_ja: str
    short: str
    roles_ja: tuple[str, ...]

    @property
    def line(self) -> str:
        names = " と ".join(self.roles_ja)
        head = f"『{self.work_ja}』"
        if self.short:
            head += f"（{self.short}）"
        return f"{head}の{names}"


def _fold(text: str) -> str:
    folded = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return re.sub(r"\s+", " ", folded).strip()


def _span(hay: str, alias: str) -> tuple[int, int] | None:
    needle = _fold(alias)
    if len(needle) < 2 or not hay:
        return None
    if _LATIN_ALIAS.match(needle):
        found = re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", hay)
        return (found.start(), found.end()) if found else None
    at = hay.find(needle)
    return (at, at + len(needle)) if at >= 0 else None


class _Hit(NamedTuple):
    start: int
    end: int
    kind: str
    work: _Work
    role: _Role | None
    members: tuple[str, ...]


def _hits(text: str) -> list[_Hit]:
    folded = _fold(text)
    found: list[_Hit] = []
    for work in _WORKS:
        for alias in work.aliases:
            span = _span(folded, alias)
            if span:
                found.append(_Hit(span[0], span[1], "work", work, None, ()))
        for role in work.roles:
            for alias in role.aliases:
                span = _span(folded, alias)
                if span:
                    found.append(_Hit(span[0], span[1], "role", work, role, ()))
        for alias, members in work.units:
            span = _span(folded, alias)
            if span:
                found.append(_Hit(span[0], span[1], "unit", work, None, members))
    found.sort(key=lambda hit: (hit.start - hit.end, hit.start))
    taken: list[_Hit] = []
    for hit in found:
        if any(hit.start < prev.end and prev.start < hit.end for prev in taken):
            continue
        taken.append(hit)
    taken.sort(key=lambda hit: hit.start)
    return taken


def library_cast(artist: str, album: str) -> SongCast | None:
    """从曲库的歌手、专辑里认出作品和角色。对不上、或对上的只有助手，就返回 None。"""
    artist_hits = _hits(artist)
    album_hits = _hits(album)
    works: list[_Work] = []
    for hit in artist_hits + album_hits:
        if hit.kind == "work" and hit.work not in works:
            works.append(hit.work)
    chosen: list[tuple[_Work, _Role]] = []
    seen: set[str] = set()

    def take(work: _Work, role: _Role) -> None:
        if role.ja in seen:
            return
        seen.add(role.ja)
        chosen.append((work, role))

    for hit in artist_hits + album_hits:
        if hit.kind == "role" and hit.role is not None:
            take(hit.work, hit.role)
    if not chosen:
        for hit in artist_hits + album_hits:
            if hit.kind != "unit":
                continue
            by_ja = {role.ja: role for role in hit.work.roles}
            for ja in hit.members:
                role = by_ja.get(ja)
                if role is not None:
                    take(hit.work, role)
    if not chosen:
        return None
    role_works = {work for work, _role in chosen}
    if len(role_works) != 1:
        return None
    work = next(iter(role_works))
    if any(other is not work for other in works):
        return None
    roles = tuple(role for _work, role in chosen)
    if all(role.nijika for role in roles):
        return None
    return SongCast(work.ja, work.short, tuple(role.ja for role in roles))


def _urls_for_cast(cast: SongCast) -> list[str]:
    """有谁的官方立绘就带谁的（不再一人缺图全员连坐），按登场顺序最多四张。"""
    urls: list[str] = []
    for ja in cast.roles_ja:
        url = _OFFICIAL_ART.get((cast.work_ja, ja))
        if url:
            urls.append(url)
    return urls[: atelier.MAX_INPUT_IMAGES]


def official_art_urls(artist: str, album: str) -> list[str]:
    """曲库快捷表对上的官方立绘地址（作为补充，不阻断模型联网找图）。"""
    cast = library_cast(artist, album)
    if cast is None:
        return []
    return _urls_for_cast(cast)


async def _official_images(artist: str, album: str) -> list[tuple[str, bytes, str]]:
    """下载能拿到的官方立绘：单张下不来就跳过，不再整组连坐清空。"""
    urls = official_art_urls(artist, album)
    if not urls:
        return []
    images: list[tuple[str, bytes, str]] = []
    for url in urls:
        try:
            raw = await atelier.fetch_web_image(url)
        except atelier.AtelierError as exc:
            log.info("曲绘官方立绘下不来，跳过该张：%s", exc)
            continue
        mime = space_wallpaper.sniff_image(raw)
        if mime is None:
            log.info("曲绘官方立绘不是 jpg、png 或 webp，跳过该张")
            continue
        images.append((url, raw, mime))
    return images


def variant_of(subject: str, style: str, fixed: str = "film") -> str:
    if style == "preset" and fixed in STYLE_CATALOG and fixed != "film":
        return f"{subject}-preset.{fixed}"
    return f"{subject}-{style}"


def variant_label(variant: str) -> str:
    """「画什么 · 画风」给人看的叫法；固定画风时写画风的名字。认不出返回空串。"""
    subject, _, style = str(variant).partition("-")
    mode, _, fixed = style.partition(".")
    if subject not in SUBJECT_NAMES or mode not in STYLE_NAMES:
        return ""
    name = STYLE_CATALOG.get(fixed or "film", ("",))[0] if mode == "preset" else STYLE_NAMES[mode]
    return f"{SUBJECT_NAMES[subject]} · {name}"


def image_url(song_id: str, variant: str, *, stamp: str = "") -> str:
    base = f"/api/music/song-art/{quote(song_id, safe='')}/image?v={quote(variant, safe='')}"
    return f"{base}&t={quote(stamp, safe='')}" if stamp else base


def atelier_title(title: str, variant: str) -> str:
    label = variant_label(variant)
    name = _clip(title, 40) or "未命名"
    return f"曲绘 · {name}" + (f"（{label}）" if label else "")


def _publish_song_art(song_id: str, variant: str) -> None:

    publish_space_event("resource_changed", {"collection": "song_art", "song_id": song_id, "variant": variant})


# ---------- 分镜导演与联网工具 ----------

BOARD_SYSTEM = """你是箱庭听歌空间的插画分镜师。先读懂这首歌的意象、情绪或所属作品，再写出直接交给生图模型的画面描述。必要时可调工具查歌词、作品设定或角色立绘。

核心审美与原则（你写的 subject / scene / camera / style 会直接拼进最终生图提示词，生图模型听不到歌，也看不到前几张图）：
1. 贴合歌曲灵魂，拒绝万金油套路：画面必须长在这首歌独有的意象、叙事或作品世界里，与「最近画过的」拉开景别、光线、季节与动作，但不要在画面描述里写「和最近几张拉开」这类元解释。
2. 大色块、充足留白与松弛感：干净的日系动画审美聚焦 1 个视觉中心和少量点睛器物，留出舒展的天空、墙面、水面、光影或地面大色块；左下角保持相对简洁透气以衬托浮字歌词；背景保持自然空间层次，不要整张背景全糊掉。
3. 画面不出现可读文字：不要在 subject / scene / camera / style 里引用歌词原句、台词、歌名或专辑名，一律转化为纯粹的视觉动作与神情。画面内不出现可读文字、字幕、招牌字、logo 或水印。
4. 角色与表达自然贴合歌曲：
   - 用自然中文写（用户要看得懂），作品名与角色名保留准确的日文原名，胶片型号、画师名保留原文。
   - 人物景别优先中近景、半身、中全景或有前景框景的鲜活瞬间，动作与表情跟着这首歌的情绪自然发挥。
5. 参考图 refs（可选，最多 4 张）：
   - 不使用专辑封面、单曲封面、MV 缩略图或带大字的海报当参考图；色彩与氛围在 camera 里用文字写清。
   - 画具体动漫/游戏角色、V家、VTuber、虚拟歌手或有固定二次元官方形象的唱见时，可自由组合 `search_music_lore`、`search_web` 与 `read_public_page` 找干净的角色/歌手官方立绘或主视觉直链：`{"source": "url", "url": "https://...", "role_note": "仅参考××的发色发型与五官，服装与动作按本次描述重画"}`。不要编造未在工具返回中出现过的 URL；三次元真人歌手不使用真人照当参考图。
   - 主体为「助手」「乐队群像」「风景」时，`refs` 写 `[]`。

查完资料后，只输出唯一一个合法的 JSON 对象（字符串内部如需引号请用「」，切勿使用未转义的英文双引号 `"`），不要附加任何前后说明：
{
  "summary": "一句中文，20字以内，这张画的是什么",
  "subject": "中文：主体的姿态、动作、神情与穿搭，或风景的核心视觉主体",
  "scene": "中文：具体地点、季节天色、留白大色块与关键景物",
  "camera": "中文：景别、机位、构图、主辅光线和主配色",
  "style": "中文：具体的画风、媒材、线条与色彩质感（非按歌挑模式写空串 \"\"）",
  "style_key": "仅在「限定范围」模式下填写所选画风编号，其余模式省略或写空串",
  "avoid": "中文：本张额外需避开的元素（没有可写空串 \"\"）",
  "refs": []
}"""

FILM_LOOK_CLASSIC = "画风已锁定用户的 35mm 胶片实景与纸本水彩预设（preset:film），JSON 里 style 请写空串，camera 的主辅光色要自然融入场景时刻。"


def should_apply_film_postprocess(*, style: str = "", style_key: str = "", variant: str = "", style_text: str = "") -> bool:
    """统一的胶片暗房后处理判定口径（自动分镜与助手直画共用）。
    助手直画若已自行写了非胶片画风，绝不按 variant 名强加 PIL 胶片颗粒。"""
    if style and style != "auto":
        return (style_key or "film") == "film"
    st = str(style_text or "").strip()
    if st:
        return "35mm" in st and "胶片" in st
    return bool(variant and variant.endswith("-preset"))


def is_classic_film(style: str, style_key: str = "") -> bool:
    """这一张是不是胶片水彩预设。"""
    if style == "preset":
        return (style_key or "film") == "film"
    return style == "rotate" and style_key == "film"


_BOARD_TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_lyrics",
        "description": "获取这首歌的完整歌词（带译文如有）。若本地未缓存，会当场向音乐库和外网拉取。",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "search_music_lore",
        "description": "检索 Wikipedia、Bangumi（作品/角色/人物歌手）、VocaDB 与 UtaiteDB；kind=\"character\" 或 \"artist\" 时并发返回角色与虚拟歌手立绘 URL 及官网链接。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词（歌曲名、作品名、角色名或歌手名）。搜当前歌曲时可留空。"},
                "kind": {"type": "string", "enum": ["song", "work", "character", "artist"], "description": "song=查这首歌，work=查动画/游戏/企划作品，character/artist=查角色或歌手/虚拟歌手外貌、立绘与官网"},
            },
            "required": ["kind"],
        },
    },
    {
        "name": "search_web",
        "description": "公开网页自由搜索（查歌手/企划官网、翻唱原曲出处、角色设定页等，返回标题、网址与摘要）。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词（日文或中文均可，例如「花譜 公式 プロフィール」）"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_mv_context",
        "description": "获取这首歌在 YouTube 上的 MV 标题以及上传者字幕摘要。",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "read_public_page",
        "description": "读取公开 https 网页正文摘要、og:image 与页面内提取的视觉/立绘图片地址列表 images（遇到受限或验证页会跳过）。",
        "parameters": {
            "type": "object",
            "properties": {"url": {"type": "string", "description": "https:// 开头的公开网页地址"}},
            "required": ["url"],
        },
    },
]


class BoardError(Exception):
    """分镜没写成：模型没接上，或没按格式回。"""


def _format_lyrics_lines(lines: Any) -> str:
    if isinstance(lines, str):
        try:
            lines = json.loads(lines)
        except json.JSONDecodeError:
            lines = []
    texts: list[str] = []
    for ln in lines if isinstance(lines, list) else []:
        text = str(ln.get("text") or "") if isinstance(ln, dict) else str(ln)
        sub = str(ln.get("sub") or "") if isinstance(ln, dict) else ""
        if text.strip():
            texts.append(text.strip() + (f" / {sub.strip()}" if sub.strip() else ""))
    return "\n".join(texts)[:LYRICS_MAX]


async def _fetch_live_lyrics(st: Any, song_id: str) -> str:
    """当本地没有歌词缓存时，按 music_media 链路现场拉一次（最多 15 秒）。"""
    async with st.pool.acquire() as conn:
        conf = await music.load(conn, st.sealer, st.settings)
    if not conf.ready:
        return ""
    media_tr = getattr(st, "music_media_transport", None)
    ext_on = media_tr is not None or getattr(st, "music_transport", None) is None
    online = music_bring_online(st, conf) if ext_on else None
    client = music.Client(conf, transport=getattr(st, "music_transport", None))
    try:
        doc = await asyncio.wait_for(
            music_media.resolve_lyrics(
                st.pool, client, song_id,
                settings=st.settings, online=online, media_transport=media_tr, external_enabled=ext_on,
            ),
            timeout=15.0,
        )
        return _format_lyrics_lines(doc.get("lines") if isinstance(doc, dict) else [])
    except Exception:  # noqa: BLE001 — 拉歌词失败不阻断分镜
        log.warning("song_art: 现场拉取 %s 歌词失败", song_id, exc_info=True)
        return ""
    finally:
        await client.aclose()
        if online is not None:
            await online.aclose()


def music_bring_online(st: Any, conf: music.Conf) -> Any:
    del st, conf
    return None


async def song_material(conn: asyncpg.Connection, *, song_id: str, title: str, artist: str, album: str) -> dict[str, str]:
    """读取已缓存的歌词、资料与 MV 信息（快路径先给模型）。"""
    row = await conn.fetchrow("SELECT lines FROM music_lyrics_cache WHERE song_id = $1", song_id)
    lyrics = _format_lyrics_lines(row["lines"] if row else [])
    lore = ""
    try:
        got = await music_lore.cached(conn, title, artist)
        lore = music_lore.render(got, limit=6) if got else ""
    except Exception:  # noqa: BLE001
        log.exception("song_art: 读歌曲资料缓存失败")
    mv_row = await conn.fetchrow(
        "SELECT video_id, candidates FROM music_mv WHERE song_id = $1 ORDER BY checked_at DESC LIMIT 1", song_id,
    )
    mv_info = ""
    if mv_row and mv_row["video_id"]:
        vid = str(mv_row["video_id"])
        cands = mv_row["candidates"]
        if isinstance(cands, str):
            try:
                cands = json.loads(cands)
            except ValueError:
                cands = []
        mv_title = next((str(c.get("title") or "") for c in (cands or []) if isinstance(c, dict) and c.get("id") == vid), "")
        mv_info = f"MV：{mv_title}（YouTube {vid}）"
    return {"lyrics": lyrics, "lore": lore, "mv": mv_info}


async def recent_boards(conn: asyncpg.Connection, sealer: Sealer, limit: int = RECENT_BOARDS) -> list[str]:
    """最近几张曲绘的分镜概要（新的在前），给分镜师参考以拉开画面。"""
    rows = await conn.fetch(
        "SELECT title, variant, board FROM music_song_art WHERE board <> '' ORDER BY created_at DESC LIMIT $1", limit,
    )
    out: list[str] = []
    for r in rows:
        try:
            b = json.loads(sealer.open(r["board"]))
        except Exception:  # noqa: BLE001
            continue
        style_note = _clip(b.get("style"), 80)
        parts = [f"《{_clip(r['title'], 40)}》{_clip(b.get('summary'), 40)}", _clip(b.get("scene"), 140), _clip(b.get("camera"), 110)]
        if style_note:
            parts.append(style_note)
        out.append("｜".join(p for p in parts if p))
    return out


_FAR_SHOT_RE = re.compile(r"大远景|全景远眺|极远景")


def _clean_refs(raw: Any, *, allow_refs: bool = True) -> list[dict[str, str]]:
    """2026-11-17 用户决定：停用专辑封面原图参考，也排除带大字的 MV 缩略图与无效 SVG 占位图；
    仅保留允许使用角色/歌手人设参考图时的公开图片直链。"""
    out: list[dict[str, str]] = []
    if not allow_refs or not isinstance(raw, list):
        return out
    for item in raw:
        if not isinstance(item, dict):
            continue
        src = str(item.get("source") or "").strip().lower()
        note = _clip(item.get("role_note") or item.get("note") or "", 200)
        if src == "url":
            u = str(item.get("url") or "").strip()
            if music_lore._is_usable_ref_image_url(u):  # noqa: SLF001
                out.append({"source": "url", "url": u, "role_note": note or "仅参考该角色造型特征，重新构图与绘制动作"})
        if len(out) >= MAX_REFS:
            break
    return out


def _extract_board_dict(text: str) -> dict[str, Any]:
    raw = str(text or "").strip()
    if not raw:
        raise BoardError("模型没按格式回")
    candidates: list[str] = [m.group(1) for m in re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.S | re.I)]
    candidates.append(raw)
    decoder = json.JSONDecoder()
    fallback: dict[str, Any] | None = None
    for chunk in candidates:
        pos = 0
        while True:
            idx = chunk.find("{", pos)
            if idx < 0:
                break
            try:
                obj, end = decoder.raw_decode(chunk, idx)
            except json.JSONDecodeError:
                pos = idx + 1
                continue
            if isinstance(obj, dict):
                if "subject" in obj or "scene" in obj or "summary" in obj:
                    return obj
                fallback = obj
            pos = max(idx + 1, end)
    if fallback is not None:
        return fallback
    raise BoardError("模型没按格式回")


def parse_board(
    text: str,
    *,
    style: str,
    allow_refs: bool = True,
    allow_cover: bool | None = None,   # 兼容旧调用签名；封面传图已全局停用
    pool: tuple[str, ...] = DEFAULT_POOL,
) -> dict[str, Any]:
    del allow_cover
    d = _extract_board_dict(text)
    board: dict[str, Any] = {
        "summary": _clip(d.get("summary"), 40),
        "subject": _clip_sentence(d.get("subject"), BOARD_FIELD_MAX),
        "scene": _clip_sentence(d.get("scene"), BOARD_FIELD_MAX),
        "camera": _clip_sentence(d.get("camera"), BOARD_FIELD_MAX),
        "style": _clip_sentence(d.get("style"), BOARD_FIELD_MAX) if style == "auto" else "",
        "avoid": _clip_sentence(d.get("avoid"), 300),
        "refs": _clean_refs(d.get("refs"), allow_refs=allow_refs),
    }
    need = ["summary", "subject", "scene", "camera"] + (["style"] if style == "auto" else [])
    if any(not board[k] for k in need):
        raise BoardError("分镜缺了几项")
    if style == "limited":
        key = str(d.get("style_key") or "").strip().lower()
        if key not in pool:
            raise BoardError("没从圈定的画风里挑")
        board["style_key"] = key
    return board


async def _run_board_tool(
    st: Any, name: str, args: dict[str, Any], *, song_id: str, title: str, artist: str, album: str,
) -> dict[str, Any]:
    lore_tr = getattr(st, "lore_transport", None)
    try:
        if name == "get_lyrics":
            async with st.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT lines FROM music_lyrics_cache WHERE song_id = $1", song_id)
            cached_text = _format_lyrics_lines(row["lines"] if row else [])
            if cached_text:
                return {"lyrics": cached_text, "source": "cache"}
            live = await _fetch_live_lyrics(st, song_id)
            return {"lyrics": live, "source": "fetched" if live else "none"}

        if name == "search_music_lore":
            kind = str(args.get("kind") or "song").strip().lower()
            if kind not in ("song", "work", "character", "artist"):
                kind = "song"
            query = str(args.get("query") or "").strip()
            res = await music_lore.search_media_and_refs(
                query, kind=kind, title=title, artist=artist, album=album, db=st.pool, transport=lore_tr,
            )
            return res

        if name == "search_web":
            query = str(args.get("query") or "").strip()
            return await music_lore.search_public_web(query, transport=lore_tr)

        if name == "get_mv_context":
            async with st.pool.acquire() as conn:
                mv_row = await conn.fetchrow(
                    "SELECT video_id, candidates FROM music_mv WHERE song_id = $1 ORDER BY checked_at DESC LIMIT 1", song_id,
                )
            vid = str(mv_row["video_id"]) if mv_row and mv_row["video_id"] else ""
            mv_title = ""
            if mv_row and mv_row["candidates"]:
                cands = mv_row["candidates"]
                if isinstance(cands, str):
                    try:
                        cands = json.loads(cands)
                    except ValueError:
                        cands = []
                mv_title = next((str(c.get("title") or "") for c in (cands or []) if isinstance(c, dict) and c.get("id") == vid), "")
            if not vid:
                # 若入库服务可用，尝试现场搜一下 MV
                async with st.pool.acquire() as conn:
                    conf = await music.load(conn, st.sealer, st.settings)
                online = music_bring_online(st, conf) if conf.ready else None
                if online is not None:
                    try:
                        async with st.pool.acquire() as conn:
                            found = await asyncio.wait_for(
                                music_mv.find(conn, online, "owner", {"id": song_id, "title": title, "artist": artist, "album": album}),
                                timeout=12.0,
                            )
                        v = found.get("video") or {}
                        vid = str(v.get("id") or "")
                        mv_title = str(v.get("title") or "")
                    except Exception:  # noqa: BLE001
                        vid = ""
                    finally:
                        await online.aclose()
            if not vid:
                return {"found": False}
            sub_excerpt = ""
            async with st.pool.acquire() as conn:
                sub_row = await conn.fetchrow("SELECT lines FROM music_mv_subs WHERE video_id = $1", vid)
            if sub_row and sub_row["lines"]:
                sub_excerpt = _format_lyrics_lines(sub_row["lines"])[:1200]
            return {
                "found": True,
                "video_id": vid,
                "title": mv_title,
                "subtitles": sub_excerpt,
            }

        if name == "read_public_page":
            url = str(args.get("url") or "").strip()
            return await music_lore.read_public_page(url, transport=lore_tr)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"工具执行失败：{type(exc).__name__}"}
    return {"ok": False, "error": f"未知工具：{name}"}


WHO_TEXT = {
    "nijika": (
        "主角是箱庭的默认陪伴角色（基础设定已写在开头，不要重复描写外貌，也不附外部参考图），"
        "重点描绘她在这首歌意境里的瞬间动作、神情与当季穿搭。"
    ),
    "song": (
        "主体设置是「这首歌本身（song）」：根据歌曲自由决定画契合曲风的原创 2D 人物、意象场景或纯景物意境。"
    ),
    "character": (
        "主体设置是「歌中人物」：根据歌曲意境与演唱者气质，描写一位契合其音乐氛围的原创 2D 动画角色，不使用真人照片。"
    ),
    "example_band": (
        "主体是原创四人独立乐队群像同框（基础设定已写在开头），直接写四位乐手在歌曲氛围下的站位、动作、微表情与穿搭；refs 写 []。"
    ),
    "scenery": (
        "主体设置是「只画风景」：画面里绝对不能出现任何人物、人影、背影、手部或剪影；"
        "只用契合这首歌的地点、季节天色、大色块建筑或自然景物以及 1～2 件点睛器物讲情绪；refs 写 []。"
    ),
    "nijika_cast": (
        "主角是箱庭默认陪伴角色与歌曲意象中的人物自然同框互动，画面温暖简洁、富有故事感。"
    ),
}


def look_text(style: str, *, style_key: str = "", pool: tuple[str, ...] = DEFAULT_POOL) -> str:
    if style == "preset":
        if is_classic_film(style, style_key):
            return FILM_LOOK_CLASSIC
        name, text = STYLE_CATALOG.get(style_key or "film", STYLE_CATALOG["film"])
        return f"画风已固定为「{name}」：{text} JSON 里 style 请写空串，camera 的主辅光色要适配这种画风、自然融入场景时刻。"
    if style == "rotate":
        name, text = STYLE_CATALOG.get(style_key, STYLE_CATALOG[pool[0]])
        return f"画风这次由程序轮到「{name}」：{text} JSON 里 style 写空串，camera 的光色要适配这种画风。"
    if style == "limited":
        opts = "\n".join(f"- {k}：{STYLE_CATALOG[k][0]}——{STYLE_CATALOG[k][1]}" for k in pool)
        return ("画风只能从用户圈定的下面几种里挑一种最适合这首歌的，在 JSON 里把 \"style_key\" 填成它的编号（冒号前那个英文词），"
                "style 写空串：\n" + opts)
    return "画风设置是「按歌挑（auto）」：根据歌的曲风、年代、情绪与作品调性挑最贴切、干净通透的日系插画画风，写清媒材、线条与用色质感，并与最近画过的拉开。"


async def storyboard(
    st: Any,
    cfg: Any,
    *,
    song_id: str,
    title: str,
    artist: str,
    album: str,
    subject: str,
    style: str,
    cast: SongCast | None = None,
    has_cover: bool = False,
    material: dict[str, str],
    recent: list[str],
    user_note: str = "",
    transport: Any = None,
    style_key: str = "",
    pool: tuple[str, ...] = DEFAULT_POOL,
    moment_text: str = "",
    interactive: bool = True,
) -> dict[str, Any]:
    """调深模型写分镜（可多轮调工具查歌词/背景/角色人设图）。"""

    del has_cover   # 2026-11-17 用户决定停用专辑封面原图参考
    if not getattr(cfg, "ready", False):
        raise BoardError("文字模型还没开")
    official_urls = _urls_for_cast(cast) if cast else []
    allow_refs = subject in ("song", "character", "nijika_cast")
    # 认得出角色曲时写明已知作品与角色日文原名作为锚点，同时允许模型继续联网补充参考图
    if cast is not None and subject in ("song", "character"):
        ref_hint = f"（程序已备好 {len(official_urls)} 张官方立绘作为快捷参考，若还有缺图角色可继续在 refs 里补充）" if official_urls else ""
        who = (
            f"这首歌是作品角色唱的：{cast.line}。作品名与角色全名已由程序写在提示词开头{ref_hint}，你不要改名；"
            "直接用角色简称写他们这一张的姿态、神情与穿搭。"
        )
    elif cast is not None and subject == "nijika_cast":
        ref_hint = f"（同框角色已有 {len(official_urls)} 张快捷官方立绘，缺图角色可在 refs 里补充）" if official_urls else ""
        who = (
            f"主角是箱庭助手（外观已由程序写在开头），与这首歌的作品角色 {cast.line} 同框互动{ref_hint}；"
            "双方名称已由程序写明，你直接写她们各自的动作、神情、穿搭与互动。"
        )
    else:
        who = WHO_TEXT.get(subject, WHO_TEXT["song"])
    look = look_text(style, style_key=style_key, pool=pool)
    system = BOARD_SYSTEM
    info = {"歌名": title, "歌手": artist, "专辑": album}
    parts = [
        "这首歌：" + json.dumps({k: v for k, v in info.items() if v not in ("", None)}, ensure_ascii=False),
        "主体自由度：" + who,
        "画风要求：" + look,
        "歌词（本地缓存）：\n" + (material.get("lyrics") or "（本地暂无缓存：如需看歌词请调 get_lyrics 获取）"),
    ]
    if material.get("lore"):
        parts.append("背景资料（本地缓存）：\n" + material["lore"])
    else:
        parts.append("背景资料（本地缓存）：（暂空，若不熟这首歌或不确定是否为角色曲，请调 search_music_lore 查证）")
    if material.get("mv"):
        parts.append("MV 信息：\n" + material["mv"])
    if moment_text:
        parts.append(
            "此刻（用户开了「跟着此刻走」）：" + moment_text
            + "\n按此刻的季节、时段天色与天气定场景与衣物，再与这首歌结合。"
        )
    if user_note:
        parts.append("用户重画意见（优先采纳）：\n" + _clip(user_note, USER_NOTE_MAX))
    parts.append("最近画过的（请明显拉开景别、光线时段、场景和画风，但不要在输出里写对比解释）：\n"
                 + ("\n".join(f"- {x}" for x in recent) if recent else "（还没有）"))

    model = cfg.model(deep=True)
    llm = LLM(cfg, transport=transport, timeout=120, purpose=BOARD_PURPOSE, interactive=interactive)
    messages: list[dict[str, Any]] = [{"role": "user", "content": "\n\n".join(parts)}]
    reply = None
    try:
        for _ in range(MAX_TOOL_ROUNDS):
            reply = await llm.chat(model, system, messages, _BOARD_TOOLS, max_tokens=BOARD_MAX_TOKENS)
            if not reply.tool_calls:
                break
            messages.append(reply.raw_assistant)
            for tc in reply.tool_calls:
                res = await _run_board_tool(
                    st, tc.name, tc.args if isinstance(tc.args, dict) else {},
                    song_id=song_id, title=title, artist=artist, album=album,
                )
                content = json.dumps(res, ensure_ascii=False)[:12000]
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": content})
        if reply is not None and reply.tool_calls:
            messages.append({"role": "user", "content": "不要再调用工具，请直接根据已有材料输出最终分镜 JSON。"})
            reply = await llm.chat(model, system, messages, [], max_tokens=BOARD_MAX_TOKENS)
        raw_text = reply.text if reply else ""
        try:
            board = parse_board(raw_text, style=style, allow_refs=allow_refs, pool=pool)
        except BoardError:
            if reply is not None and "{" in raw_text:
                messages.append(reply.raw_assistant)
                messages.append({
                    "role": "user",
                    "content": "上一段 JSON 解析失败或缺少必填项（字符串内部请用「」而不要用未转义英文双引号；限定范围模式必填合法的 style_key）。请只重新输出唯一一个合法的分镜 JSON 对象。",
                })
            elif reply is not None and (reply.truncated or not raw_text.strip()):
                # 思考占满了输出上限、正文没写出来（会把思考算进输出的模型上常见）：不带那段空回复，直接再要一次
                messages.append({"role": "user", "content": "上一次没有输出分镜正文。请不要展开思考过程，直接只输出唯一一个合法的分镜 JSON 对象。"})
            else:
                raise
            reply_fix = await llm.chat(model, system, messages, [], max_tokens=BOARD_MAX_TOKENS)
            board = parse_board(reply_fix.text if reply_fix else "", style=style, allow_refs=allow_refs, pool=pool)
    except LLMError as exc:
        raise BoardError(f"文字模型没接上（{_clip(str(exc), 120)}）") from exc
    finally:
        await llm.aclose()
    if style == "rotate":
        board["style_key"] = style_key if style_key in STYLE_CATALOG else pool[0]
    elif style == "preset":
        board["style_key"] = style_key if style_key in STYLE_CATALOG else "film"
    return board


def _join_sentences(parts: list[str]) -> str:
    out: list[str] = []
    for raw in parts:
        s = str(raw or "").strip()
        if not s:
            continue
        if s[-1] not in "。！？.!?":
            s += "。"
        if out and out[-1][-1] in ".!?":
            out.append(" " + s)
        else:
            out.append(s)
    return "".join(out)


def build_segments(
    *,
    title: str = "",
    artist: str = "",
    album: str = "",
    subject: str,
    style: str,
    board: dict[str, Any],
    ref_notes: list[str] | None = None,
    attach_official: bool = False,
    official_count: int | None = None,
) -> dict[str, str]:
    """把分镜 JSON 与程序硬约束组装成画桌 5 段提示词。

    - 正向提示词不塞歌名与专辑名，避免诱发画面出字；
    - 仅在 song / character / nijika_cast 时识别曲库角色并按需附官方立绘说明，风景与乐队群像绝不串入外部角色立绘；
    - 远景自动简化 5.5 头身骨相描述，中近景保留完整锁骨与手腕清瘦锚点；
    - 风景模式使用专属禁词表，不混入人物肤质与身材词。
    """
    del title   # 歌名只用于画桌作品标题，不再写进生图正向提示词
    cast = library_cast(artist, album) if subject in ("song", "character", "nijika_cast") else None
    far_shot = bool(_FAR_SHOT_RE.search(str(board.get("camera") or "")))
    slender_text = SLENDER_FAR_ZH if far_shot else SLENDER_ZH

    subj_parts: list[str] = []
    if subject == "nijika":
        subj_parts.append(f"{NIJIKA_LOOK}{slender_text}")
    elif subject == "nijika_cast":
        subj_parts.append(f"{NIJIKA_LOOK}{slender_text}")
        if cast is not None:
            subj_parts.append(f"同框角色：{cast.line}，严格按原作官方设计绘制。")
            if attach_official:
                subj_parts.append(_REF_CAST_ONLY_SENTENCE)
    elif subject == "example_band":
        subj_parts.append(KESSOKU_LOOK)
    elif cast is not None and subject in ("song", "character"):
        subj_parts.append(f"{cast.line}，严格按原作官方设计绘制（100% 纯 2D 日系动画角色）。")
        if attach_official:
            subj_parts.append(_REF_SENTENCE)
    if ref_notes:
        if official_count is not None:
            start = (int(official_count) + 1) if attach_official else 1
        else:
            start = (len(_urls_for_cast(cast)) + 1) if (attach_official and cast is not None) else 1
        lines = "；".join(f"第 {start + i} 张：{note}" for i, note in enumerate(ref_notes))
        subj_parts.append(f"参考图说明（{lines}）——请画一张全新构图的原创横幅插画，不要照搬参考图的构图、姿势、边框和文字。")
    subj_parts.append(board["subject"])

    scene_text = _join_sentences([
        "用作音乐播放器背景的 16:10 横幅插画，大色块干净透气、留白充足，左下角要相对安静简洁以衬托浮字歌词；远近景层次清楚，不要把整张背景全部虚化糊掉。",
        board["scene"],
    ])
    if style == "auto":
        style_text = board.get("style", "")
    else:
        style_text = STYLE_CATALOG.get(board.get("style_key") or "film", STYLE_CATALOG["film"])[1]

    if subject == "scenery":
        avoid_parts = ["文字、字母、符号、logo、水印、说明文字", BAN_SCENERY_ZH]
    else:
        avoid_parts = ["文字、字母、符号、logo、水印、说明文字、写实人脸", BAN_ZH]
    if attach_official or ref_notes:
        avoid_parts.append("照搬参考图的构图、姿势、边框、画框和参考图上的文字")
    extra_avoid = _clip(board.get("avoid") or "", 300)
    if extra_avoid:
        avoid_parts.append(extra_avoid)

    return atelier.normalize_segments({
        "subject": _join_sentences(subj_parts),
        "scene": scene_text,
        "style": style_text,
        "light": board["camera"],
        "avoid": "、".join(p for p in avoid_parts if p),
    })


def prompt_segments(prompt: str) -> dict[str, str]:
    """兼容旧图回填：将旧纯文本提示词拆进画桌分段；认不出标记就整段放进主体。"""
    mark_re = re.compile(r"\b(SUBJECT|SCENE|LIGHT|STYLE|Mood|AVOID):\s*")
    text = " ".join(str(prompt or "").split())
    marks = list(mark_re.finditer(text))
    if not marks or not any(m.group(1) == "SUBJECT" for m in marks):
        return atelier.normalize_segments({"subject": text})
    bag: dict[str, list[str]] = {"subject": [], "scene": [], "style": [], "light": [], "avoid": []}
    head = text[: marks[0].start()].strip()
    if head:
        bag["scene"].append(head)
    for i, m in enumerate(marks):
        body = text[m.end(): marks[i + 1].start() if i + 1 < len(marks) else len(text)].strip()
        if not body:
            continue
        key = {"SUBJECT": "subject", "STYLE": "style", "AVOID": "avoid", "LIGHT": "light"}.get(m.group(1), "scene")
        bag[key].append(("Mood: " + body) if m.group(1) == "Mood" else body)
    return atelier.normalize_segments({k: " ".join(v) for k, v in bag.items()})


# ---------- 参考图解析与下载 ----------

async def _resolve_refs(
    st: Any,
    refs_spec: list[dict[str, str]],
    *,
    actor: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    """把分镜选中的角色人设网络图下载校验并存成画桌参考图；单张失败不阻断生图（2026-11-17 已停用专辑封面传图）。"""
    refs: list[dict[str, Any]] = []
    notes: list[str] = []
    for item in refs_spec[:MAX_REFS]:
        if item.get("source") != "url" or not item.get("url"):
            continue
        try:
            raw = await atelier.fetch_web_image(item["url"])
        except Exception:  # noqa: BLE001 — 外链 403/防盗链/超时自动降级
            log.warning("song_art: 下载参考图 %s 失败", item["url"], exc_info=True)
            continue
        if not raw:
            continue
        try:
            async with st.pool.acquire() as conn:
                stored = await atelier.store_image(conn, raw, actor=actor, role="ref", sealer=st.sealer)
            refs.append({"image_id": int(stored["id"]), "role": "ref"})
            notes.append(item.get("role_note") or "仅参考该角色外貌特征，重新构图")
        except Exception:  # noqa: BLE001
            log.warning("song_art: 保存参考图失败", exc_info=True)
    return refs, notes


# ---------- 跟着此刻走、画风轮换 ----------
# 「跟着此刻走」（）：画面带上听歌这一刻的季节、时段和天气。时间按用户时区（clock）；天气取 Open-Meteo 的东京当前天气
# （免费、不要钥匙，只发东京市中心的公共坐标，半小时缓存，取不到就只给季节和时段）。以上做法是 agent 定的。
# 同一首在别的季节、时段或天气画过的，按「此刻」再画一张新的（旧的还在，能切换）。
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


async def moment_now(transport: Any = None, at: Any = None) -> tuple[str, str]:
    """此刻的自然氛围描述和分桶（季节·时段·天气粗分类）。不含钟点或温度数字。"""
    t = at or clock.now()
    season, part = _season(t.month, t.day), _daypart(t.hour)
    say, coarse = await current_weather(transport)
    text = f"东京{season}{part}" + (f"，{say}" if say else "")
    return text, "·".join(x for x in (season, part, coarse) if x)


async def pick_rotation(conn: asyncpg.Connection, sealer: Sealer, pool: tuple[str, ...]) -> str:
    """「每次换一种」：在范围里挑最久没用过的那种（看最近 30 张曲绘的画风）。"""
    rows = await conn.fetch("SELECT board FROM music_song_art WHERE board <> '' ORDER BY created_at DESC LIMIT 30")
    seen: list[str] = []
    for r in rows:
        try:
            k = json.loads(sealer.open(r["board"])).get("style_key") or ""
        except Exception:  # noqa: BLE001
            continue
        if k:
            seen.append(k)
    return max(pool, key=lambda k: (len(seen) if k not in seen else seen.index(k), -pool.index(k)))


# ---------- 设置读写与状态 ----------

async def read_prefs(conn: asyncpg.Connection) -> dict[str, Any]:
    rows = await conn.fetch(
        "SELECT key, value FROM settings WHERE key = ANY($1::text[])",
        [ALBUM_KEY, SUBJECT_KEY, STYLE_KEY, POOL_KEY, MOMENT_KEY, AUTO_FAV_KEY, AUTO_ALL_KEY, EVERYWHERE_KEY, KEEP_KEY, PINNED_KEY, FIXED_KEY, AUTO_AFTER_KEY],
    )
    bag = {r["key"]: r["value"] for r in rows}
    raw_after = str(bag.get(AUTO_AFTER_KEY) or "")
    auto_after = int(raw_after) if raw_after.isdigit() and int(raw_after) <= AUTO_AFTER_MAX else DEFAULT_AUTO_AFTER
    subject = bag.get(SUBJECT_KEY) if bag.get(SUBJECT_KEY) in SUBJECTS else DEFAULT_SUBJECT
    style = bag.get(STYLE_KEY) if bag.get(STYLE_KEY) in STYLES else DEFAULT_STYLE
    pool = clean_pool(bag.get(POOL_KEY))
    return {
        "ok": True, "album_reuse": bag.get(ALBUM_KEY) == "1", "subject": subject, "style": style,
        "style_pool": list(pool),
        "style_fixed": bag.get(FIXED_KEY) if bag.get(FIXED_KEY) in STYLE_CATALOG else DEFAULT_FIXED,
        # 2026-11-17 用户决定：「跟着此刻走」默认关掉，手动打开才严格按此刻季节和钟点画；收藏自动画默认开
        "moment": bag.get(MOMENT_KEY, "0") == "1",
        "auto_favorites": bag.get(AUTO_FAV_KEY, "1") != "0",
        "auto_all": bag.get(AUTO_ALL_KEY, "0") == "1",
        "auto_after": auto_after,
        "everywhere": bag.get(EVERYWHERE_KEY, "1") != "0",
        "keep": bag.get(KEEP_KEY, "0") == "1",
        "pinned": _read_pin(bag.get(PINNED_KEY)) if bag.get(KEEP_KEY, "0") == "1" else None,
        "subjects": [[k, SUBJECT_NAMES[k]] for k in SUBJECTS],
        "styles": [[k, STYLE_NAMES[k]] for k in STYLES],
        "style_catalog": [[k, v[0]] for k, v in STYLE_CATALOG.items()],
    }


def _read_pin(raw: Any) -> dict[str, str] | None:
    try:
        d = json.loads(raw) if raw else None
    except ValueError:
        return None
    if not isinstance(d, dict) or not _PIN_URL_RE.match(str(d.get("url") or "")):
        return None
    return {"song_id": str(d.get("song_id") or ""), "variant": str(d.get("variant") or ""), "url": str(d["url"])}


async def write_pin(conn: asyncpg.Connection, *, song_id: str, variant: str, url: str, actor: str) -> dict[str, str] | None:
    """记下（或清掉）留作桌面的那张曲绘。url 为空就是清掉；只认曲绘和画桌自己的图片地址。"""
    pin = _read_pin(json.dumps({"song_id": song_id, "variant": variant, "url": url})) if url else None
    if url and pin is None:
        raise ValueError("图片地址不对")
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
           ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
        PINNED_KEY, json.dumps(pin, ensure_ascii=False) if pin else "", actor[:200],
    )
    return pin


def clean_pool(raw: Any) -> tuple[str, ...]:
    """画风范围：只认目录里有的，至少留一种；没设过就五种全选。"""
    if raw is None or raw == "":
        return DEFAULT_POOL
    items = raw if isinstance(raw, (list, tuple)) else str(raw).split(",")
    got = tuple(k for k in STYLE_CATALOG if k in {str(x).strip() for x in items})
    return got or DEFAULT_POOL


async def write_prefs(
    conn: asyncpg.Connection,
    *,
    album_reuse: bool | None = None,
    subject: str | None = None,
    style: str | None = None,
    style_pool: list[str] | None = None,
    moment: bool | None = None,
    auto_favorites: bool | None = None,
    auto_all: bool | None = None,
    everywhere: bool | None = None,
    keep: bool | None = None,
    style_fixed: str | None = None,
    auto_after: int | None = None,
    actor: str,
) -> dict[str, Any]:
    """几项设置写在同一个事务里，没传的保持原样。"""
    pairs = []
    if auto_after is not None:
        pairs.append((AUTO_AFTER_KEY, str(int(auto_after))))
    if style_fixed is not None:
        pairs.append((FIXED_KEY, style_fixed))
    if keep is not None:
        pairs.append((KEEP_KEY, "1" if keep else "0"))
        if not keep:
            pairs.append((PINNED_KEY, ""))   # 关掉就不再留着哪张
    if everywhere is not None:
        pairs.append((EVERYWHERE_KEY, "1" if everywhere else "0"))
    if auto_all is not None:
        pairs.append((AUTO_ALL_KEY, "1" if auto_all else "0"))
    if style_pool is not None:
        pairs.append((POOL_KEY, ",".join(clean_pool(style_pool))))
    if moment is not None:
        pairs.append((MOMENT_KEY, "1" if moment else "0"))
    if auto_favorites is not None:
        pairs.append((AUTO_FAV_KEY, "1" if auto_favorites else "0"))
    if album_reuse is not None:
        pairs.append((ALBUM_KEY, "1" if album_reuse else "0"))
    if subject is not None:
        pairs.append((SUBJECT_KEY, subject))
    if style is not None:
        pairs.append((STYLE_KEY, style))
    async with conn.transaction():
        for key, value in pairs:
            await conn.execute(
                """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
                   ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
                key, value, actor[:200],
            )
        return await read_prefs(conn)


async def _locked(conn: asyncpg.Connection) -> bool:
    locked = await conn.fetchval("SELECT is_locked FROM stage_cartridges WHERE is_active = true LIMIT 1")
    return bool(locked)


def _art_body(
    *,
    song_id: str,
    variant: str,
    reason: str,
    generated: bool,
    prefs: dict[str, Any],
    atelier_work_id: int | None = None,
    stamp: str = "",
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": True,
        "mode": "art",
        "reason": reason,
        "url": image_url(song_id, variant, stamp=stamp),
        "generated": generated,
        "song_id": song_id,
        "variant": variant,
        "subject": prefs["subject"],
        "style": prefs["style"],
        "album_reuse": bool(prefs["album_reuse"]),
    }
    if atelier_work_id:
        out["atelier_work_id"] = int(atelier_work_id)
    return out


# ---------- 占位、异步队列与画桌联动 ----------

async def _claim(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    song_id: str,
    variant: str,
    title: str,
    artist: str,
    album: str,
    album_id: str,
    album_reuse: bool,
    redraw: bool,
    moment_bucket: str = "",
) -> dict[str, Any]:
    """占一个画这首（这种设置）的位置，或发现可以复用。开了「跟着此刻走」时，画过的那张不是这个此刻画的就再画一张。"""

    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock($1)", _LOCK_KEY)
        await conn.execute(
            """UPDATE music_song_art SET status = 'failed', error = '生成超时，请再点一次'
                WHERE status = 'pending' AND created_at < now() - interval '15 minutes'"""
        )
        row = await conn.fetchrow(
            """SELECT status, source, origin_song_id, atelier_work_id, created_at, board,
                      (image IS NOT NULL OR blob_key IS NOT NULL OR gallery_media_id IS NOT NULL OR atelier_image_id IS NOT NULL) AS has_image
                 FROM music_song_art
                WHERE song_id = $1 AND variant = $2 FOR UPDATE""",
            song_id, variant,
        )
        if moment_bucket and row is not None and row["status"] == "ready" and row["source"] == "generated":
            try:
                drawn_at = json.loads(sealer.open(row["board"])).get("moment") if row["board"] else ""
            except Exception:  # noqa: BLE001
                drawn_at = ""
            if drawn_at != moment_bucket:
                redraw = True   # 不是这个此刻画的：再画一张（加在同一个画桌作品下，旧的还能切回去）
        if row is not None and row["status"] == "pending":
            return {"action": "pending"}
        if not redraw and row is not None and row["status"] == "ready":
            # 关掉同专辑共用后，之前因同专辑复用生成的条目允许重新按自己这首歌画一次
            if row["source"] == "album" and not album_reuse:
                pass
            elif row["has_image"] or row["source"] == "album":
                reason = "album" if row["source"] == "album" else "cached"
                stamp = str(int(row["created_at"].timestamp())) if row["created_at"] else ""
                return {
                    "action": "ready",
                    "reason": reason,
                    "atelier_work_id": int(row["atelier_work_id"]) if row["atelier_work_id"] else None,
                    "stamp": stamp,
                }
        if not redraw and album_reuse and album_id:
            origin = await conn.fetchrow(
                """SELECT song_id, created_at FROM music_song_art
                    WHERE album_id = $1 AND variant = $2 AND song_id <> $3 AND status = 'ready'
                      AND (image IS NOT NULL OR blob_key IS NOT NULL OR gallery_media_id IS NOT NULL OR atelier_image_id IS NOT NULL)
                    ORDER BY created_at ASC, song_id ASC LIMIT 1""",
                album_id, variant, song_id,
            )
            if origin:
                await conn.execute(
                    """INSERT INTO music_song_art
                       (song_id, variant, album_id, title, artist, album, content_type, prompt, source, origin_song_id, status, error, atelier_work_id)
                       VALUES ($1, $2, $3, $4, $5, $6, '', '', 'album', $7, 'ready', '', NULL)
                       ON CONFLICT (song_id, variant) DO UPDATE SET
                         album_id = EXCLUDED.album_id,
                         source = 'album',
                         origin_song_id = EXCLUDED.origin_song_id,
                         status = 'ready',
                         error = '',
                         image = NULL,
                         blob_key = NULL,
                         content_type = '',
                         atelier_work_id = NULL,
                         atelier_image_id = NULL,
                         gallery_media_id = NULL""",
                    song_id, variant, album_id, title, artist, album, origin["song_id"],
                )
                return {"action": "ready", "reason": "album", "atelier_work_id": None, "stamp": ""}

        cfg = await load_config(conn, sealer)
        model = space_wallpaper.resolve_image_model(cfg.model_image, None)
        if not model:
            return {"action": "unconfigured", "error": "请先在设置里选生图模型"}
        if not cfg.base_url or not cfg.api_key:
            return {"action": "unconfigured", "error": "请先在设置里保存模型网关"}
        if not cfg.ready:
            return {"action": "unconfigured", "error": "文字模型还没开"}

        existing_work_id = int(row["atelier_work_id"]) if row and row["atelier_work_id"] else None
        await conn.execute(
            """INSERT INTO music_song_art
               (song_id, variant, album_id, title, artist, album, content_type, prompt, source, origin_song_id, status, error)
               VALUES ($1, $2, $3, $4, $5, $6, '', '', 'generated', '', 'pending', '')
               ON CONFLICT (song_id, variant) DO UPDATE SET
                 album_id = EXCLUDED.album_id,
                 title = EXCLUDED.title,
                 artist = EXCLUDED.artist,
                 album = EXCLUDED.album,
                 source = 'generated',
                 origin_song_id = '',
                 status = 'pending',
                 error = '',
                 created_at = now()""",
            song_id, variant, album_id, title, artist, album,
        )
        return {
            "action": "generate",
            "cfg": cfg,
            "existing_work_id": existing_work_id,
        }


async def _mark_failed(st: Any, song_id: str, variant: str, error: str) -> None:
    msg = _clip(error, 300) or "没画成"
    async with st.pool.acquire() as conn:
        await conn.execute(
            "UPDATE music_song_art SET status = 'failed', error = $3 WHERE song_id = $1 AND variant = $2 AND status = 'pending'",
            song_id, variant, msg,
        )
    _publish_song_art(song_id, variant)


async def _prepare_and_enqueue(st: Any, *, song_id: str, variant: str, **kw: Any) -> None:
    """后台任务的外壳：里面任何一步意外出错都记成失败、告诉页面，不让这一行一直卡在「画着」。
    （2026-11-16 线上：取专辑封面时抛了 AttributeError，任务死掉，行停在 pending 也没有报错。）"""
    try:
        await _prepare_and_enqueue_inner(st, song_id=song_id, variant=variant, **kw)
    except Exception as exc:  # noqa: BLE001
        log.exception("song_art: 准备画图意外失败 %s/%s", song_id, variant)
        try:
            await _mark_failed(st, song_id, variant, f"准备画图时出错（{type(exc).__name__}），再点一次试试")
        except Exception:  # noqa: BLE001 — 连标记失败都做不了，只能留给 15 分钟的过期清理
            log.exception("song_art: 标记失败也失败了 %s/%s", song_id, variant)


async def _prepare_and_enqueue_inner(
    st: Any,
    *,
    song_id: str,
    variant: str,
    prefs: dict[str, Any],
    cfg: Any,
    title: str,
    artist: str,
    album: str,
    album_id: str,
    cover_id: str,
    existing_work_id: int | None,
    user_note: str,
    actor: str,
    moment_text: str = "",
    moment_bucket: str = "",
    auto: bool = False,
) -> None:
    """后台跑：分镜（带联网工具）→ 下官方立绘和角色人设参考图 → 建/扩画桌作品并进画桌队列。

    画风选了轮换时，先从风格池里挑最久没用的一种。官方立绘仅在 song / character / nijika_cast 时下载；
    助手、乐队群像与纯风景绝不下载外部角色立绘。选到胶片水彩（film）时挂上暗房三步后处理标记。
    """
    del cover_id   # 已停用专辑封面参考图
    pool = clean_pool(prefs.get("style_pool"))
    cast = library_cast(artist, album) if prefs["subject"] in ("song", "character", "nijika_cast") else None
    try:
        async with st.pool.acquire() as conn:
            material = await song_material(conn, song_id=song_id, title=title, artist=artist, album=album)
            style_key = await pick_rotation(conn, st.sealer, pool) if prefs["style"] == "rotate" else ""
            if prefs["style"] == "preset":
                style_key = prefs.get("style_fixed") or "film"
            recent = await recent_boards(conn, st.sealer)
        board = await storyboard(
            st, cfg,
            song_id=song_id, title=title, artist=artist, album=album,
            subject=prefs["subject"], style=prefs["style"], cast=cast,
            material=material, recent=recent,
            user_note=user_note, transport=getattr(st, "llm_transport", None),
            style_key=style_key, pool=pool, moment_text=moment_text, interactive=not auto,
        )
        if moment_bucket:
            board["moment"] = moment_bucket
    except BoardError as exc:
        await _mark_failed(st, song_id, variant, f"没读成这首歌：{exc}")
        return
    except Exception as exc:  # noqa: BLE001
        log.exception("song_art: 分镜意外失败 %s/%s", song_id, variant)
        await _mark_failed(st, song_id, variant, f"分镜出错：{type(exc).__name__}")
        return

    official: list[tuple[str, bytes, str]] = []
    if cast is not None:
        official = await _official_images(artist, album)
    official_items: list[dict[str, Any]] = []
    official_urls_used: set[str] = set()
    for url, raw, _mime in official:
        try:
            async with st.pool.acquire() as conn:
                stored = await atelier.store_image(conn, raw, actor=actor, role="ref", sealer=st.sealer)
            official_items.append({"image_id": int(stored["id"]), "role": "ref"})
            official_urls_used.add(url)
        except Exception:  # noqa: BLE001 — 单张存不进去跳过，不再整组连坐
            log.warning("song_art: 保存官方立绘失败，跳过该张", exc_info=True)
    # 合并去重：快捷官方立绘 + 模型自己联网找回来的 board["refs"]，最多 MAX_INPUT_IMAGES 张
    room = max(0, atelier.MAX_INPUT_IMAGES - len(official_items))
    model_spec = [
        item for item in (board.get("refs") or [])
        if item.get("url") and item["url"] not in official_urls_used
    ][: min(MAX_REFS, room)]
    ref_items, ref_notes = await _resolve_refs(st, model_spec, actor=actor)
    ref_items = official_items + ref_items
    segments = build_segments(
        title=title, artist=artist, album=album,
        subject=prefs["subject"], style=prefs["style"],
        board=board, ref_notes=ref_notes, attach_official=bool(official_items),
        official_count=len(official_items),
    )
    composed = atelier.compose_prompt(segments)
    is_film = should_apply_film_postprocess(
        style=prefs["style"], style_key=str(board.get("style_key") or ""),
        variant=variant, style_text=segments.get("style") or "",
    )
    params = dict(atelier.DEFAULT_PARAMS, size=SIZE, quality="high", n=1, postprocess="film" if is_film else "")
    work_title = atelier_title(title, variant)

    try:
        async with st.pool.acquire() as conn, conn.transaction():
            work_id, _version_id = await atelier.enqueue_work_version(
                conn, st.sealer, existing_work_id=existing_work_id, title=work_title, author=SONG_ART,
                segments=segments, params=params, refs=ref_items, actor=actor,
                purpose=IMAGE_PURPOSE, awaiting=False, note=user_note or "听歌时画的曲绘",
            )
            await conn.execute(
                """UPDATE music_song_art
                      SET prompt = $3, board = $4, atelier_work_id = $5
                    WHERE song_id = $1 AND variant = $2 AND status = 'pending'""",
                song_id, variant, st.sealer.seal(composed),
                st.sealer.seal(json.dumps(board, ensure_ascii=False)), work_id,
            )
    except Exception as exc:  # noqa: BLE001
        log.exception("song_art: 入画桌队列失败 %s/%s", song_id, variant)
        await _mark_failed(st, song_id, variant, f"排不上画桌：{type(exc).__name__}")
        return

    atelier._changed(work_id)
    atelier.kick(st)


def _spawn_task(st: Any, key: tuple[str, str], coro: Any) -> None:
    old = _TASKS.get(key)
    if old is not None and not old.done():
        return
    task = asyncio.create_task(coro)
    _TASKS[key] = task
    task.add_done_callback(lambda t: _TASKS.pop(key, None) if _TASKS.get(key) is t else None)


RESUME_MAX = 6   # 重启后最多接着画这么多张，其余记成失败让人再点


def _prefs_for_variant(prefs: dict[str, Any], variant: str) -> dict[str, Any] | None:
    """按这一行存下的设置组合（如 character-preset.tv）还原当时的「画什么」「画风」；认不出返回 None。"""
    subject, _, rest = str(variant).partition("-")
    mode, _, fixed = rest.partition(".")
    if subject not in SUBJECTS or mode not in STYLES or (fixed and fixed not in STYLE_CATALOG):
        return None
    out = dict(prefs, subject=subject, style=mode)
    if mode == "preset":
        out["style_fixed"] = fixed or DEFAULT_FIXED
    return out


async def resume_pending(st: Any) -> int:
    """服务启动时调：上次进程退出时还停在写分镜这一步的曲绘，接着做。

    写分镜是进程里的后台任务，服务一重启就没了，那一行却还标着「画着」，页面会一直显示构思，直到 15 分钟后才判超时。
    已经排进画桌队列的不归这里管（画桌自己会接着画）；太久以前的和超出 RESUME_MAX 的记成失败。返回接着做的张数。
    """

    async with st.pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT m.song_id, m.variant, m.title, m.artist, m.album, m.album_id, m.atelier_work_id,
                      m.created_at > now() - interval '15 minutes' AS fresh
                 FROM music_song_art m
                WHERE m.status = 'pending'
                  AND NOT EXISTS (
                        SELECT 1 FROM atelier_jobs j JOIN atelier_versions v ON v.id = j.version_id
                         WHERE v.work_id = m.atelier_work_id AND j.state IN ('queued', 'running', 'awaiting'))
                ORDER BY m.created_at DESC"""
        )
        if not rows:
            return 0
        prefs = await read_prefs(conn)
        cfg = await load_config(conn, st.sealer)
    moment_text, moment_bucket = ("", "")
    if prefs["moment"]:
        try:
            moment_text, moment_bucket = await moment_now(getattr(st, "weather_transport", None))
        except Exception:  # noqa: BLE001 — 取不到此刻就不带
            pass
    resumed = 0
    for r in rows:
        song_id, variant = str(r["song_id"]), str(r["variant"])
        row_prefs = _prefs_for_variant(prefs, variant)
        if row_prefs is None or not r["fresh"] or resumed >= RESUME_MAX or not getattr(cfg, "ready", False):
            await _mark_failed(st, song_id, variant, "服务重启时打断了，再点一次")
            continue
        async with st.pool.acquire() as conn:
            await conn.execute(
                "UPDATE music_song_art SET created_at = now() WHERE song_id = $1 AND variant = $2 AND status = 'pending'",
                song_id, variant,
            )
        _spawn_task(
            st, (song_id, variant),
            _prepare_and_enqueue(
                st, song_id=song_id, variant=variant, prefs=row_prefs, cfg=cfg,
                title=str(r["title"] or ""), artist=str(r["artist"] or ""), album=str(r["album"] or ""),
                album_id=str(r["album_id"] or ""), cover_id="",
                existing_work_id=int(r["atelier_work_id"]) if r["atelier_work_id"] else None,
                user_note="", actor="owner", moment_text=moment_text, moment_bucket=moment_bucket, auto=True,
            ),
        )
        resumed += 1
    if resumed:
        log.info("song_art: 重启后接着画 %s 张", resumed)
    return resumed


async def wait_for(song_id: str, variant: str, timeout: float = 30.0) -> None:
    """给测试用：等这一首当前正在跑的后台任务结束。"""
    t = _TASKS.get((song_id, variant))
    if t is not None and not t.done():
        await asyncio.wait_for(asyncio.shield(t), timeout=timeout)


async def _upload_song_art_gphotos(
    st: Any,
    *,
    image_id: int,
    raw: bytes,
    mime: str,
    title: str,
) -> int | None:
    """尽量把曲绘存进 Google Photos；没连或失败返回 None，由调用方兜底存本地。"""

    transport = getattr(st, "google_transport", None)
    try:
        async with httpx.AsyncClient(timeout=60.0, transport=transport) as http, st.pool.acquire() as conn:
            mirrored = await gphotos.mirror_song_art(
                conn, st.sealer, http,
                image_id=int(image_id), raw=raw, mime=mime, title=title, who=SONG_ART,
            )
        return int(mirrored["id"]) if mirrored and mirrored.get("id") else None
    except Exception:  # noqa: BLE001 — 相册不可用时不能挡曲绘落库
        log.warning("song_art: 上传 Google Photos 失败 image_id=%s", image_id, exc_info=True)
        return None


async def on_atelier_job_finished(st: Any, *, version_id: int, image_id: int | None, error: str = "") -> None:
    """画桌队列画完一张 `image.song_art` 时回调：优先存进 Google Photos 并清空本地原图以省空间。"""
    async with st.pool.acquire() as conn:
        work_id = await conn.fetchval("SELECT work_id FROM atelier_versions WHERE id = $1", int(version_id))
        if not work_id:
            return
        target = await conn.fetchrow(
            """SELECT song_id, variant, title, status FROM music_song_art
                WHERE atelier_work_id = $1 AND status IN ('pending', 'failed')
                ORDER BY created_at DESC LIMIT 1""",
            int(work_id),
        )
        if target is None:
            return
        song_id, variant = str(target["song_id"]), str(target["variant"])
        song_title = str(target["title"] or song_id)
        if error or not image_id:
            if target["status"] == "pending":
                await conn.execute(
                    """UPDATE music_song_art SET status = 'failed', error = $3
                        WHERE song_id = $1 AND variant = $2 AND status = 'pending'""",
                    song_id, variant, _clip(error, 300) or "没画成",
                )
                _publish_song_art(song_id, variant)
            return
        img_row = await conn.fetchrow("SELECT image, blob_key, content_type FROM atelier_images WHERE id = $1", int(image_id))
        img_bytes = (
            await blobstore.read_or_fallback(
                img_row["blob_key"], img_row["image"], "atelier_images",
                sealer=getattr(st, "sealer", None),
                blob_dir=getattr(getattr(st, "settings", None), "blob_dir", None),
            )
            if img_row is not None else None
        )
        if img_row is None or img_bytes is None:
            await conn.execute(
                """UPDATE music_song_art SET status = 'failed', error = '画桌里找不到生成的图'
                    WHERE song_id = $1 AND variant = $2 AND status IN ('pending', 'failed')""",
                song_id, variant,
            )
            _publish_song_art(song_id, variant)
            return
        raw = nijika_drawings.shrink_if_needed(img_bytes)
        mime = str(img_row["content_type"] or "image/png")

    gallery_media_id = await _upload_song_art_gphotos(
        st, image_id=int(image_id), raw=raw, mime=mime, title=atelier_title(song_title, variant),
    )

    async with st.pool.acquire() as conn:
        if gallery_media_id is not None:
            await conn.execute(
                """UPDATE music_song_art
                      SET image = NULL, blob_key = NULL, content_type = $3, gallery_media_id = $5,
                          status = 'ready', error = '', source = 'generated',
                          origin_song_id = '', atelier_image_id = $4, created_at = now()
                    WHERE song_id = $1 AND variant = $2 AND status IN ('pending', 'failed')""",
                song_id, variant, mime, int(image_id), gallery_media_id,
            )
            await conn.execute(
                "UPDATE atelier_images SET image = NULL, blob_key = NULL, gallery_media_id = $2 WHERE id = $1",
                int(image_id), gallery_media_id,
            )
        else:
            # 零拷贝引用 atelier_images.id，不再往 music_song_art 重复保存第二份图片二进制
            await conn.execute(
                """UPDATE music_song_art
                      SET image = NULL, blob_key = NULL, content_type = $3, gallery_media_id = NULL,
                          status = 'ready', error = '', source = 'generated',
                          origin_song_id = '', atelier_image_id = $4, created_at = now()
                    WHERE song_id = $1 AND variant = $2 AND status IN ('pending', 'failed')""",
                song_id, variant, mime, int(image_id),
            )
    _publish_song_art(song_id, variant)


async def consider(
    st: Any,
    *,
    song_id: str,
    title: str,
    artist: str,
    album: str,
    album_id: str,
    cover_id: str = "",
    redraw: bool = False,
    note: str = "",
    actor: str = "owner",
    auto: bool | str = False,
    subject_override: str | None = None,
    style_override: str | None = None,
) -> dict[str, Any]:
    """用户点了「曲绘」或「重画这一张」，或放到收藏的歌（auto）：命中缓存立刻返回，需要新画时立刻入队列并返回 wait。"""
    async with st.pool.acquire() as conn:
        prefs = await read_prefs(conn)
        if subject_override in SUBJECTS:
            prefs["subject"] = subject_override
        if style_override in STYLES:
            prefs["style"] = style_override
        # 自动请求：auto="all" 是「自动曲绘」开着时每首都画；auto=True / "favorite" 是收藏的歌自动画（自动曲绘开着也算）
        if auto == "all" and not prefs["auto_all"]:
            return {"ok": True, "mode": "off", "reason": "auto_off"}
        if auto and auto != "all" and not (prefs["auto_favorites"] or prefs["auto_all"]):
            return {"ok": True, "mode": "off", "reason": "auto_off"}
        if await _locked(conn):
            return {"ok": True, "mode": "hold", "reason": "locked", **{k: prefs[k] for k in ("subject", "style", "album_reuse")}}
    variant = variant_of(prefs["subject"], prefs["style"], prefs["style_fixed"])
    moment_text, moment_bucket = ("", "")
    if prefs["moment"]:
        # 先释放 PG 连接再发 Open-Meteo 天气外网请求，拿到后再短借连接占位
        moment_text, moment_bucket = await moment_now(getattr(st, "weather_transport", None))
    async with st.pool.acquire() as conn:
        if await _locked(conn):
            return {"ok": True, "mode": "hold", "reason": "locked", **{k: prefs[k] for k in ("subject", "style", "album_reuse")}}
        claim = await _claim(
            conn, st.sealer,
            song_id=song_id, variant=variant,
            title=title, artist=artist, album=album, album_id=album_id,
            album_reuse=bool(prefs["album_reuse"]), redraw=redraw, moment_bucket=moment_bucket,
        )
    action = claim["action"]
    if action == "ready":
        return _art_body(
            song_id=song_id, variant=variant, reason=claim["reason"], generated=False, prefs=prefs,
            atelier_work_id=claim.get("atelier_work_id"), stamp=claim.get("stamp") or "",
        )
    if action == "unconfigured":
        return {"ok": False, "error": claim["error"]}
    if action == "generate":
        _spawn_task(
            st,
            (song_id, variant),
            _prepare_and_enqueue(
                st,
                song_id=song_id, variant=variant, prefs=prefs, cfg=claim["cfg"],
                title=title, artist=artist, album=album, album_id=album_id, cover_id=cover_id,
                existing_work_id=claim.get("existing_work_id"), user_note=_clip(note, USER_NOTE_MAX), actor=actor,
                moment_text=moment_text, moment_bucket=moment_bucket, auto=auto,
            ),
        )
    return {"ok": True, "mode": "wait", "reason": "pending", "variant": variant, "song_id": song_id}


async def song_images(conn: asyncpg.Connection, sealer: Sealer, song_id: str, limit: int = 30) -> list[dict[str, Any]]:
    """一首歌画过的曲绘（「一首歌多张可切换」）：它各种设置的画桌作品里画出来的每一张，新的在前。"""
    rows = await conn.fetch(
        """SELECT i.id, i.created_at, a.variant
             FROM music_song_art a
             JOIN atelier_versions v ON v.work_id = a.atelier_work_id
             JOIN atelier_images i ON i.version_id = v.id AND i.role = 'result'
            WHERE a.song_id = $1 AND a.atelier_work_id IS NOT NULL
            ORDER BY i.created_at DESC, i.id DESC LIMIT $2""",
        song_id, limit,
    )
    out = []
    for r in rows:
        out.append({
            "image_id": int(r["id"]), "url": atelier.image_url(int(r["id"])), "variant": r["variant"],
            "label": variant_label(r["variant"]) or str(r["variant"]),
            "created_at": r["created_at"].isoformat() if r["created_at"] else "",
        })
    return out


async def status_of(conn: asyncpg.Connection, song_id: str, variant: str) -> dict[str, Any]:
    """查询某一首某个设置的生成进度或结果（供前端轮询，只读）。"""
    prefs = await read_prefs(conn)
    row = await conn.fetchrow(
        """SELECT status, source, error, atelier_work_id, created_at,
                  (image IS NOT NULL OR blob_key IS NOT NULL OR gallery_media_id IS NOT NULL OR atelier_image_id IS NOT NULL) AS has_image
             FROM music_song_art
            WHERE song_id = $1 AND variant = $2""",
        song_id, variant,
    )
    if row is None:
        return {"ok": True, "mode": "none", "variant": variant}
    if row["status"] == "pending":
        stage = "queued" if row["atelier_work_id"] else "storyboarding"
        return {"ok": True, "mode": "wait", "reason": "pending", "stage": stage, "variant": variant, "song_id": song_id}
    if row["status"] == "failed":
        return {"ok": False, "mode": "failed", "error": row["error"] or "没画成，再点一次试试", "variant": variant}
    if row["status"] == "ready" and (row["has_image"] or row["source"] == "album"):
        stamp = str(int(row["created_at"].timestamp())) if row["created_at"] else ""
        return _art_body(
            song_id=song_id, variant=variant,
            reason="album" if row["source"] == "album" else "cached",
            generated=row["source"] == "generated", prefs=prefs,
            atelier_work_id=int(row["atelier_work_id"]) if row["atelier_work_id"] else None,
            stamp=stamp,
        )
    return {"ok": True, "mode": "none", "variant": variant}


# ---------- 旧图回填进画桌（兼容升级） ----------

async def link_to_atelier(conn: asyncpg.Connection, sealer: Sealer, song_id: str, variant: str, *, actor: str = SONG_ART) -> int | None:
    """把以前画过、还没并进画桌的曲绘并进画桌。已经并过、同专辑共用的、还没画好的都不动。"""
    row = await conn.fetchrow(
        """SELECT song_id, variant, title, prompt, image, blob_key, created_at, atelier_image_id, atelier_work_id FROM music_song_art
            WHERE song_id = $1 AND variant = $2 AND status = 'ready' AND source = 'generated'
              AND (image IS NOT NULL OR blob_key IS NOT NULL)""",
        song_id, variant,
    )
    if row is None:
        return None
    if row["atelier_image_id"]:
        if not row["atelier_work_id"]:
            await conn.execute(
                """UPDATE music_song_art m
                      SET atelier_work_id = v.work_id
                     FROM atelier_images i JOIN atelier_versions v ON v.id = i.version_id
                    WHERE i.id = $3 AND m.song_id = $1 AND m.variant = $2""",
                song_id, variant, int(row["atelier_image_id"]),
            )
        return int(row["atelier_image_id"])
    prompt = sealer.open(row["prompt"]) if row["prompt"] else ""
    segs = prompt_segments(prompt)
    params = dict(atelier.DEFAULT_PARAMS, size=SIZE)
    title = atelier_title(row["title"], variant)
    async with conn.transaction():
        locked = await conn.fetchval(
            "SELECT atelier_image_id FROM music_song_art WHERE song_id = $1 AND variant = $2 FOR UPDATE", song_id, variant,
        )
        if locked:
            return int(locked)
        work_id = await conn.fetchval(
            "INSERT INTO atelier_works (title, author, created_at, updated_at) VALUES ($1, $2, $3, $3) RETURNING id",
            sealer.seal(title), SONG_ART, row["created_at"],
        )
        version_id = await conn.fetchval(
            """INSERT INTO atelier_versions (work_id, parent_id, segments, params, refs, change, created_by, created_at)
               VALUES ($1, NULL, $2, $3::jsonb, '[]'::jsonb, $4, $5, $6) RETURNING id""",
            work_id, sealer.seal(json.dumps(segs, ensure_ascii=False)), json.dumps(params), sealer.seal("听歌时画的曲绘"),
            actor[:200], row["created_at"],
        )
        raw_art = await blobstore.read_or_fallback(row["blob_key"], row["image"], "music_song_art", sealer=sealer)
        if not raw_art:
            return None
        img = await atelier.store_image(
            conn, raw_art, actor=actor, role="result", version_id=version_id,
            sent_size=SIZE, prompt=prompt, sealer=sealer,
        )
        await conn.execute("UPDATE atelier_images SET created_at = $2 WHERE id = $1", img["id"], row["created_at"])
        await conn.execute("UPDATE atelier_works SET cover_id = $2 WHERE id = $1", work_id, img["id"])
        await conn.execute(
            "UPDATE music_song_art SET atelier_image_id = $3, atelier_work_id = $4 WHERE song_id = $1 AND variant = $2",
            song_id, variant, img["id"], work_id,
        )
    atelier._changed(int(work_id))
    return int(img["id"])


async def backfill_atelier(conn: asyncpg.Connection, sealer: Sealer) -> int:
    """以前画的、还没并进画桌的曲绘，一张张并进去。启动时跑一次。"""
    if not sealer.ready:
        return 0
    n = 0
    rows = await conn.fetch(
        """SELECT song_id, variant FROM music_song_art
            WHERE (atelier_image_id IS NULL OR atelier_work_id IS NULL)
              AND status = 'ready' AND source = 'generated'
              AND (image IS NOT NULL OR blob_key IS NOT NULL)
            ORDER BY created_at""",
    )
    for r in rows:
        try:
            if await link_to_atelier(conn, sealer, r["song_id"], r["variant"]):
                n += 1
        except Exception:  # noqa: BLE001
            log.exception("song_art: %s/%s 回填画桌失败", r["song_id"], r["variant"])
    return n


async def image_bytes(conn: asyncpg.Connection, song_id: str, variant: str, *, state: Any = None) -> tuple[bytes, str] | None:
    row = await conn.fetchrow(
        """SELECT COALESCE(a.blob_key, o.blob_key) AS blob_key,
                  COALESCE(a.image, o.image) AS image,
                  COALESCE(a.atelier_image_id, o.atelier_image_id) AS atelier_image_id,
                  COALESCE(a.gallery_media_id, o.gallery_media_id) AS gallery_media_id,
                  COALESCE(NULLIF(a.content_type, ''), o.content_type) AS content_type
             FROM music_song_art a
             LEFT JOIN music_song_art o
               ON o.song_id = a.origin_song_id AND o.variant = a.variant AND o.status = 'ready'
            WHERE a.song_id = $1 AND a.variant = $2 AND a.status = 'ready'""",
        song_id, variant,
    )
    if row is None:
        return None
    sealer = getattr(state, "sealer", None)
    blob_dir = getattr(getattr(state, "settings", None), "blob_dir", None)
    raw = await blobstore.read_or_fallback(row["blob_key"], row["image"], "music_song_art", sealer=sealer, blob_dir=blob_dir)
    if raw is not None:
        return raw, str(row["content_type"] or "image/png")
    if row["atelier_image_id"]:
        ar = await atelier.image_bytes(conn, int(row["atelier_image_id"]), state=state, sealer=sealer, blob_dir=blob_dir)
        if ar is not None:
            return ar
    if row["gallery_media_id"] and state is not None:
        return await atelier._fetch_gphotos_bytes(conn, int(row["gallery_media_id"]), state)
    return None


async def migrate_to_gphotos(st: Any, *, limit: int = 20) -> dict[str, Any]:
    """把已存在本地数据库里的曲绘迁进 Google Photos，并清空本地 bytea 释放空间。"""
    n = max(1, min(int(limit or 20), 50))
    async with st.pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT m.song_id, m.variant, m.title, m.image, m.blob_key, m.content_type, m.atelier_image_id
                 FROM music_song_art m
                WHERE m.status = 'ready' AND m.source = 'generated'
                  AND (m.image IS NOT NULL OR m.blob_key IS NOT NULL)
                  AND m.gallery_media_id IS NULL
                ORDER BY m.created_at ASC LIMIT $1""",
            n,
        )
    migrated = 0
    failed = 0
    for r in rows:
        img_id = int(r["atelier_image_id"] or 0)
        if img_id <= 0:
            async with st.pool.acquire() as conn:
                linked = await link_to_atelier(conn, st.sealer, str(r["song_id"]), str(r["variant"]))
            img_id = int(linked or 0)
        if img_id <= 0:
            failed += 1
            continue
        raw = await blobstore.read_or_fallback(
            r["blob_key"], r["image"], "music_song_art",
            sealer=st.sealer,
            blob_dir=getattr(getattr(st, "settings", None), "blob_dir", None),
        )
        if raw is None:
            failed += 1
            continue
        mime = str(r["content_type"] or "image/png")
        media_id = await _upload_song_art_gphotos(
            st, image_id=img_id, raw=raw, mime=mime, title=atelier_title(str(r["title"] or r["song_id"]), str(r["variant"])),
        )
        if media_id is None:
            failed += 1
            continue
        async with st.pool.acquire() as conn:
            await conn.execute(
                "UPDATE music_song_art SET image = NULL, blob_key = NULL, gallery_media_id = $3 WHERE song_id = $1 AND variant = $2",
                r["song_id"], r["variant"], media_id,
            )
            await conn.execute(
                "UPDATE atelier_images SET image = NULL, blob_key = NULL, gallery_media_id = $2 WHERE id = $1",
                img_id, media_id,
            )
        migrated += 1
    return {"ok": True, "migrated": migrated, "failed": failed, "scanned": len(rows)}


async def _resolve_song_target(
    st: Any,
    *,
    song_id: str,
    title: str,
    artist: str,
    album: str,
    music_owner: str,
) -> dict[str, str]:
    """解析目标歌曲信息：优先参数 -> 当前在放 -> 最近播放，并尽量从已有记录/曲库补全。"""

    sid = _check_id(song_id, allow_empty=True)
    if sid is None:
        raise ValueError("song_id 格式不对")
    t, a, al, al_id = _clip(title, 120), _clip(artist, 120), _clip(album, 120), ""
    async with st.pool.acquire() as conn:
        if not sid:
            sess_row = await conn.fetchrow(
                f"SELECT snapshot FROM music_sessions WHERE updated_at > now() - interval '{music_history.SESSION_ACTIVE_SECONDS} seconds' ORDER BY updated_at DESC LIMIT 1"
            )
            snap = (sess_row["snapshot"] if sess_row and isinstance(sess_row["snapshot"], dict) else {})
            playing = snap.get("song") if isinstance(snap.get("song"), dict) else {}
            if playing.get("id"):
                sid = str(playing["id"])
                t = t or _clip(playing.get("title"), 120)
                a = a or _clip(playing.get("artist"), 120)
                al = al or _clip(playing.get("album"), 120)
        if not sid and music_owner:
            rec = await music_history.recent(conn, music_owner, limit=1)
            if rec:
                sid = str(rec[0].get("song_id") or "")
                t = t or _clip(rec[0].get("title"), 120)
                a = a or _clip(rec[0].get("artist"), 120)
                al = al or _clip(rec[0].get("album"), 120)
                al_id = _clip(rec[0].get("album_id"), 96)
        if sid and not (t and a and al):
            prev = await conn.fetchrow(
                "SELECT title, artist, album, album_id FROM music_song_art WHERE song_id = $1 ORDER BY created_at DESC LIMIT 1",
                sid,
            )
            if prev:
                t = t or _clip(prev["title"], 120)
                a = a or _clip(prev["artist"], 120)
                al = al or _clip(prev["album"], 120)
                al_id = al_id or _clip(prev["album_id"], 96)
    if sid and not (t and a and al_id):
        try:
            async with st.pool.acquire() as conn:
                conf = await music.load(conn, st.sealer, st.settings)
            if conf.ready:
                async with music.Client(conf, transport=getattr(st, "music_transport", None)) as client:
                    raw = (await client.call("getSong", id=sid)).get("song")
                if isinstance(raw, dict):
                    s = music._song(raw)  # noqa: SLF001
                    t = t or _clip(s.get("title"), 120)
                    a = a or _clip(s.get("artist"), 120)
                    al = al or _clip(s.get("album"), 120)
                    al_id = al_id or _clip(s.get("albumId"), 96)
        except Exception:  # noqa: BLE001
            pass
    return {"song_id": sid, "title": t, "artist": a, "album": al, "album_id": al_id}


def _normalize_direct_refs(raw_refs: Any) -> tuple[list[Any], list[dict[str, str]]]:
    if not raw_refs:
        return [], []
    if isinstance(raw_refs, (str, int)):
        items = [raw_refs]
    elif isinstance(raw_refs, (list, tuple)):
        items = list(raw_refs)
    else:
        raise ValueError("refs 必须是图片地址/编号列表")
    sources: list[Any] = []
    meta_list: list[dict[str, str]] = []
    for item in items[: atelier.MAX_INPUT_IMAGES]:
        if isinstance(item, dict):
            src = item.get("url") or item.get("image") or item.get("image_id") or ""
            note = _clip(item.get("role_note") or item.get("note") or "", 200)
        else:
            src, note = item, ""
        if src in ("", None):
            continue
        sources.append(src)
        meta_list.append({"source": str(src), "role_note": note})
    return sources, meta_list


async def _nijika_direct_draw(
    st: Any,
    who: Principal,
    *,
    song: dict[str, str],
    prefs: dict[str, Any],
    target_variant: str,
    segments: dict[str, Any] | None,
    prompt: str,
    refs: Any,
    note: str,
) -> dict[str, Any]:

    seg_in = dict(segments) if isinstance(segments, dict) else {}
    if "camera" in seg_in and "light" not in seg_in:
        seg_in["light"] = seg_in.pop("camera")
    if not seg_in and prompt.strip():
        seg_in = {"subject": prompt.strip()}
    segs = atelier.normalize_segments(seg_in)
    if not any(segs.values()):
        raise ValueError("action='draw' 时请提供 segments 或 prompt 描述画面")
    if not segs["avoid"] and "avoid" not in seg_in:
        segs["avoid"] = "文字、字母、符号、logo、水印、说明文字、写实人脸、照搬参考图的构图与边框"
    ref_srcs, ref_meta = _normalize_direct_refs(refs)
    async with st.pool.acquire() as conn:
        cfg = await load_config(conn, st.sealer)
        if not space_wallpaper.resolve_image_model(cfg.model_image, None):
            return {"ok": False, "error": "请先在设置里选生图模型"}
        if not cfg.base_url or not cfg.api_key:
            return {"ok": False, "error": "请先在设置里保存模型网关"}
        try:
            prepared_refs = [await atelier.prepare_image(conn, st.sealer, src) for src in ref_srcs]
        except atelier.AtelierError as exc:
            return {"ok": False, "error": str(exc)}
        composed = atelier.compose_prompt(segs)
        board_doc = {"summary": _clip(note or segs["subject"], 40), "subject": segs["subject"],
                     "scene": segs["scene"], "camera": segs["light"], "style": segs["style"],
                     "avoid": segs["avoid"], "refs": ref_meta, "by": "nijika"}
        is_film = should_apply_film_postprocess(variant=target_variant, style_text=segs["style"])
        params = dict(atelier.DEFAULT_PARAMS, size=SIZE, quality="high", n=1, postprocess="film" if is_film else "")
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock($1)", _LOCK_KEY)
            row = await conn.fetchrow(
                "SELECT status, atelier_work_id FROM music_song_art WHERE song_id = $1 AND variant = $2 FOR UPDATE",
                song["song_id"], target_variant,
            )
            if row is not None and row["status"] == "pending":
                return {"ok": True, "mode": "wait", "reason": "pending", "song_id": song["song_id"], "variant": target_variant}
            ref_items = [
                {"image_id": await atelier.materialize_image(conn, st.sealer, p, actor=who.actor), "role": "ref"}
                for p in prepared_refs
            ]
            existing_work_id = int(row["atelier_work_id"]) if row and row["atelier_work_id"] else 0
            work_id, version_id = await atelier.enqueue_work_version(
                conn, st.sealer, existing_work_id=existing_work_id or None,
                title=atelier_title(song["title"], target_variant), author=SONG_ART,
                segments=segs, params=params, refs=ref_items, actor=who.actor,
                purpose=IMAGE_PURPOSE, awaiting=False, note=_clip(note, USER_NOTE_MAX) or "助手亲手画的曲绘",
            )
            await conn.execute(
                """INSERT INTO music_song_art
                   (song_id, variant, album_id, title, artist, album, content_type, prompt, board, source, origin_song_id, status, error, atelier_work_id)
                   VALUES ($1, $2, $3, $4, $5, $6, '', $7, $8, 'generated', '', 'pending', '', $9)
                   ON CONFLICT (song_id, variant) DO UPDATE SET
                     album_id = EXCLUDED.album_id, title = EXCLUDED.title, artist = EXCLUDED.artist, album = EXCLUDED.album,
                     prompt = EXCLUDED.prompt, board = EXCLUDED.board, source = 'generated', origin_song_id = '',
                     status = 'pending', error = '', atelier_work_id = EXCLUDED.atelier_work_id, created_at = now()""",
                song["song_id"], target_variant, song["album_id"], song["title"], song["artist"], song["album"],
                st.sealer.seal(composed), st.sealer.seal(json.dumps(board_doc, ensure_ascii=False)), work_id,
            )
    atelier._changed(work_id)
    atelier.kick(st)
    return {
        "ok": True, "mode": "wait", "reason": "pending", "action": "draw",
        "song_id": song["song_id"], "title": song["title"], "artist": song["artist"],
        "variant": target_variant, "work_id": work_id, "version_id": version_id,
        "ref_count": len(ref_items), "atelier_url": f"#/space/atelier?work={work_id}&v={version_id}",
    }


async def nijika_song_art(
    st: Any,
    who: Principal,
    *,
    action: str = "status",
    song_id: str = "",
    title: str = "",
    artist: str = "",
    album: str = "",
    note: str = "",
    variant: str = "",
    subject: str | None = None,
    style: str | None = None,
    style_pool: list[str] | None = None,
    moment: bool | None = None,
    auto_favorites: bool | None = None,
    auto_all: bool | None = None,
    album_reuse: bool | None = None,
    segments: dict[str, Any] | None = None,
    prompt: str = "",
    refs: Any = None,
    music_owner: str = "",
) -> dict[str, Any]:
    """助手 MCP 专属曲绘操作：settings / status / generate / redraw / draw。"""
    act = (action or "status").strip().lower()
    if act not in ("settings", "status", "generate", "redraw", "draw"):
        return {"ok": False, "error": "action 只能是 status、generate、redraw、draw 或 settings"}
    subj = subject.strip() if isinstance(subject, str) and subject.strip() else None
    sty = style.strip() if isinstance(style, str) and style.strip() else None
    if subj is not None and subj not in SUBJECTS:
        return {"ok": False, "error": "subject 只能是 " + " / ".join(SUBJECTS)}
    if sty is not None and sty not in STYLES:
        return {"ok": False, "error": "style 只能是 " + " / ".join(STYLES)}
    if act == "settings":
        async with st.pool.acquire() as conn:
            if any(v is not None for v in (subj, sty, style_pool, moment, auto_favorites, auto_all, album_reuse)):
                return await write_prefs(
                    conn, album_reuse=album_reuse, subject=subj, style=sty, style_pool=style_pool,
                    moment=moment, auto_favorites=auto_favorites, auto_all=auto_all, actor=who.actor,
                )
            return await read_prefs(conn)

    song = await _resolve_song_target(st, song_id=song_id, title=title, artist=artist, album=album, music_owner=music_owner)
    if not song["song_id"]:
        return {"ok": False, "error": "需要 song_id（当前没有正在播放或最近播放的歌）"}
    async with st.pool.acquire() as conn:
        prefs = await read_prefs(conn)
        if act == "status":
            rows = await conn.fetch(
                "SELECT variant, status, source, error, atelier_work_id, atelier_image_id, board, created_at FROM music_song_art WHERE song_id = $1 ORDER BY created_at DESC",
                song["song_id"],
            )
            items = []
            for r in rows:
                b: dict[str, Any] = {}
                if r["board"]:
                    try:
                        b = json.loads(st.sealer.open(r["board"]))
                    except Exception:  # noqa: BLE001
                        b = {}
                items.append({
                    "variant": r["variant"], "status": r["status"], "source": r["source"], "error": r["error"],
                    "work_id": r["atelier_work_id"], "image_id": r["atelier_image_id"],
                    "summary": b.get("summary") or "", "refs": b.get("refs") or [],
                    "created_at": r["created_at"].isoformat() if r["created_at"] else "",
                })
            return {
                "ok": True, "song": song, "prefs": prefs,
                "active_variant": variant_of(prefs["subject"], prefs["style"], prefs["style_fixed"]),
                "variants": items, "images": await song_images(conn, st.sealer, song["song_id"]),
            }

    if act in ("generate", "redraw"):
        return await consider(
            st, song_id=song["song_id"], title=song["title"], artist=song["artist"],
            album=song["album"], album_id=song["album_id"], redraw=(act == "redraw"),
            note=_clip(note, USER_NOTE_MAX), actor=who.actor, subject_override=subj, style_override=sty,
        )

    target_var = variant.strip() if isinstance(variant, str) and variant.strip() in VARIANTS else variant_of(subj or prefs["subject"], sty or prefs["style"], prefs["style_fixed"])
    return await _nijika_direct_draw(
        st, who, song=song, prefs=prefs, target_variant=target_var,
        segments=segments, prompt=prompt, refs=refs, note=note,
    )


def build_routes(*, api_wrap: Any, state: Any, json_fn: Any, body_fn: Any) -> list[Route]:
    @api_wrap("read", owner_only=True)
    async def api_settings(request: Request, who: Principal) -> Response:
        async with state.pool.acquire() as conn:
            return json_fn(200, await read_prefs(conn))

    @api_wrap("write", owner_only=True)
    async def api_settings_set(request: Request, who: Principal) -> Response:
        body = await body_fn(request)
        album = body.get("album_reuse") if "album_reuse" in body else None
        subject = body.get("subject") if "subject" in body else None
        style = body.get("style") if "style" in body else None
        pool = body.get("style_pool") if "style_pool" in body else None
        moment = body.get("moment") if "moment" in body else None
        auto_fav = body.get("auto_favorites") if "auto_favorites" in body else None
        auto_all = body.get("auto_all") if "auto_all" in body else None
        everywhere = body.get("everywhere") if "everywhere" in body else None
        keep = body.get("keep") if "keep" in body else None
        fixed = body.get("style_fixed") if "style_fixed" in body else None
        after = body.get("auto_after") if "auto_after" in body else None
        if after is not None and (isinstance(after, bool) or not isinstance(after, int) or not 0 <= after <= AUTO_AFTER_MAX):
            return json_fn(400, {"ok": False, "error": f"听满几秒再画要是 0 到 {AUTO_AFTER_MAX} 的整数"})
        if fixed is not None and fixed not in STYLE_CATALOG:
            return json_fn(400, {"ok": False, "error": "没有这种画风"})
        for name, val in (("album_reuse", album), ("moment", moment), ("auto_favorites", auto_fav), ("auto_all", auto_all),
                          ("everywhere", everywhere), ("keep", keep)):
            if val is not None and not isinstance(val, bool):
                return json_fn(400, {"ok": False, "error": f"{name} 要是开或关"})
        if subject is not None and subject not in SUBJECTS:
            return json_fn(400, {"ok": False, "error": "画什么只能是 " + " / ".join(SUBJECTS)})
        if style is not None and style not in STYLES:
            return json_fn(400, {"ok": False, "error": "画风只能是 " + " / ".join(STYLES)})
        if pool is not None and (not isinstance(pool, list) or not any(x in STYLE_CATALOG for x in pool)):
            return json_fn(400, {"ok": False, "error": "画风范围至少要选一种"})
        if all(v is None for v in (album, subject, style, pool, moment, auto_fav, auto_all, everywhere, keep, fixed, after)):
            return json_fn(400, {"ok": False, "error": "没有要改的设置"})
        async with state.pool.acquire() as conn:
            out = await write_prefs(conn, album_reuse=album, subject=subject, style=style, style_pool=pool,
                                    moment=moment, auto_favorites=auto_fav, auto_all=auto_all, everywhere=everywhere, keep=keep,
                                    style_fixed=fixed, auto_after=after, actor=who.actor)
        out["ok"] = True
        return json_fn(200, out)

    @api_wrap("write", owner_only=True)
    async def api_consider(request: Request, who: Principal) -> Response:
        body = await body_fn(request)
        song_id = _check_id(body.get("song_id"))
        if song_id is None:
            return json_fn(400, {"ok": False, "error": "编号不对"})
        album_id = _check_id(body.get("album_id"), allow_empty=True)
        if album_id is None:
            return json_fn(400, {"ok": False, "error": "专辑编号不对"})
        cover_id = _check_id(body.get("cover_id"), allow_empty=True) or ""
        out = await consider(
            state,
            song_id=song_id,
            title=_clip(body.get("title"), 120),
            artist=_clip(body.get("artist"), 120),
            album=_clip(body.get("album"), 120),
            album_id=album_id,
            cover_id=cover_id,
            redraw=bool(body.get("redraw")),
            note=_clip(body.get("note"), USER_NOTE_MAX),
            actor=who.actor,
            auto="all" if body.get("auto") == "all" else body.get("auto") is True,
        )
        return json_fn(200, out)

    @api_wrap("write", owner_only=True)
    async def api_pin(request: Request, who: Principal) -> Response:
        """「曲绘留作桌面」开着时，页面盖上一张就记下是哪张；用户自己换壁纸或收起时清掉（url 传空）。"""
        body = await body_fn(request)
        url = str(body.get("url") or "")
        song_id = _check_id(body.get("song_id"), allow_empty=True)
        variant = str(body.get("variant") or "")
        if song_id is None or (variant and variant not in VARIANTS):
            return json_fn(400, {"ok": False, "error": "编号不对"})
        try:
            async with state.pool.acquire() as conn:
                pin = await write_pin(conn, song_id=song_id, variant=variant, url=url, actor=who.actor)
        except ValueError as exc:
            return json_fn(400, {"ok": False, "error": str(exc)})
        return json_fn(200, {"ok": True, "pinned": pin})

    @api_wrap("read", owner_only=True)
    async def api_images(request: Request, who: Principal) -> Response:
        """这首歌画过的所有曲绘（各种设置、每次重画），新的在前；播放页「换一张」用。"""
        song_id = _check_id(request.path_params.get("song_id"))
        if song_id is None:
            return json_fn(404, {"ok": False, "error": "not_found"})
        async with state.pool.acquire() as conn:
            return json_fn(200, {"ok": True, "images": await song_images(conn, state.sealer, song_id)})

    @api_wrap("read", owner_only=True)
    async def api_status(request: Request, who: Principal) -> Response:
        song_id = _check_id(request.path_params.get("song_id"))
        variant = request.query_params.get("v") or variant_of(DEFAULT_SUBJECT, DEFAULT_STYLE)
        if song_id is None or variant not in VARIANTS:
            return json_fn(404, {"ok": False, "error": "not_found"})
        async with state.pool.acquire() as conn:
            return json_fn(200, await status_of(conn, song_id, variant))

    @api_wrap("read", owner_only=True)
    async def api_image(request: Request, who: Principal) -> Response:
        song_id = _check_id(request.path_params.get("song_id"))
        variant = request.query_params.get("v") or variant_of(DEFAULT_SUBJECT, DEFAULT_STYLE)
        if song_id is None or variant not in VARIANTS:
            return json_fn(404, {"error": "not_found"})
        async with state.pool.acquire() as conn:
            got = await image_bytes(conn, song_id, variant, state=state)
        if got is None:
            return json_fn(404, {"error": "not_found", "detail": "还没有这首的曲绘"})
        raw, mime = got
        return Response(raw, media_type=mime, headers=_IMAGE_HEADERS)

    @api_wrap("write", owner_only=True)
    async def api_migrate_gphotos(request: Request, who: Principal) -> Response:
        body = await body_fn(request)
        limit = int(body.get("limit") or 20) if isinstance(body, dict) else 20
        return json_fn(200, await migrate_to_gphotos(state, limit=limit))

    return [
        Route("/api/music/song-art/settings", api_settings, methods=["GET"]),
        Route("/api/music/song-art/settings", api_settings_set, methods=["POST"]),
        Route("/api/music/song-art/migrate-gphotos", api_migrate_gphotos, methods=["POST"]),
        Route("/api/music/song-art", api_consider, methods=["POST"]),
        Route("/api/music/song-art/pin", api_pin, methods=["POST"]),
        Route("/api/music/song-art/{song_id}/status", api_status, methods=["GET"]),
        Route("/api/music/song-art/{song_id}/images", api_images, methods=["GET"]),
        Route("/api/music/song-art/{song_id}/image", api_image, methods=["GET"]),
    ]
