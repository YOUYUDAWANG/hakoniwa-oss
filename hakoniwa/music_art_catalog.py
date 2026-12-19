"""曲绘画风目录与变体名称，由听歌、曲绘画册和对话共用。"""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
from collections.abc import Sequence
from typing import Any

import asyncpg

from . import music_cast_catalog as mcc
from .seal import Sealer

SUBJECT_KEY = "music.song_art.subject"
CAST_KEY = "music.song_art.cast"
COUNT_KEY = "music.song_art.count"
FAVORITES_KEY = "music.song_art.cast_favorites"
STYLE_KEY = "music.song_art.style"
POOL_KEY = "music.song_art.style_pool"
FIXED_KEY = "music.song_art.style_fixed"
OUTFIT_KEY = "music.song_art.default_outfit"
STORY_MODE_KEY = "music.song_art.story_mode"
STORY_SCENES_KEY = "music.song_art.story_scenes"
DEFAULT_SUBJECT = "song"
DEFAULT_STYLE = "auto"
DEFAULT_OUTFIT = "original"
DEFAULT_OUTFITS = ("original", "casual", "stage", "lounge", "uniform", "seasonal")
STORY_DEFAULT_MODES = ("auto", "film", "comic4", "montage")
STORY_DEFAULT_SCENES = 6

SUBJECT_MODES = {"song": "这首歌", "character": "原作角色", "scenery": "风景", "nijika_cast": "虹夏同框", "mix": "角色混搭"}
STYLE_NAMES = {"auto": "按歌挑", "preset": "固定一种", "rotate": "轮换", "limited": "限定范围"}
STYLES = tuple(STYLE_NAMES)

# 曲绘 2.0 第一期（2026-11-27 用户确认 ref）：三组轻量导演筹码（不点 = 自由发挥，点亮 = 明确偏向）
DIRECTOR_CHIPS: dict[str, tuple[str, str, str]] = {
    "casual": ("outfit", "日常私服", "人物穿贴合歌曲氛围的日常私服"),
    "stage": ("outfit", "演出舞台", "人物处于演出或舞台演唱状态，穿舞台服装与配饰"),
    "lounge": ("outfit", "居家慵懒", "居家放松慵懒状态，穿舒适轻便居家服"),
    "uniform": ("outfit", "制服", "穿校园制服或学院风着装"),
    "seasonal": ("outfit", "季节衣装", "穿贴合季节氛围的特色衣装（如大衣、针织或夏装浴衣）"),
    "dawn": ("mood", "清晨逆光", "清晨微亮逆光，空气清透微凉"),
    "sunset": ("mood", "黄昏橘调", "傍晚黄昏暖橘逆光与拉长光影"),
    "rain_night": ("mood", "雨夜霓虹", "雨夜微湿反光与城市霓虹灯影"),
    "snow": ("mood", "雪景", "冬日飘雪与清冷通透空气感"),
    "dreamy": ("mood", "梦幻意象", "略带超现实梦幻光影与诗意象征元素"),
    "wide": ("camera", "大远景留白", "中远景或大远景，环境开阔、人物尺度自然、留白充足"),
    "closeup": ("camera", "近景特写", "中近景或情绪特写，聚焦人物神情与光影细节"),
    "frame_in_frame": ("camera", "画中画窗景", "采用画中画框景构图：透过窗、门或其他取景框看主体"),
    "low_angle": ("camera", "低角度张力", "低角度仰拍构图，增强空间纵深与张力"),
    "overhead": ("camera", "俯拍", "高角度俯拍视角，画面层次舒展"),
}


def merge_director_note(note: Any, chips: Any, *, max_len: int = 1000) -> str:
    """把选中的轻量导演筹码自然合并到重画意见里；不选时原样返回。"""
    clean = " ".join(str(note or "").split())[:max_len]
    if not isinstance(chips, (list, tuple)):
        return clean
    hints: list[str] = []
    seen: set[str] = set()
    for raw in chips:
        k = str(raw or "").strip().lower()
        if k in DIRECTOR_CHIPS and k not in seen:
            seen.add(k)
            hints.append(DIRECTOR_CHIPS[k][2])
    if not hints:
        return clean
    prefix = "导演倾向：" + "；".join(hints) + "。"
    merged = f"{prefix} {clean}" if clean else prefix
    return " ".join(merged.split())[:max_len]


def apply_outfit_to_note(
    note: Any,
    *,
    outfit: str = "",
    default_outfit: str = DEFAULT_OUTFIT,
    max_len: int = 1000,
) -> str:
    """将显式服装或全局默认服装自然并入画图备注（显式传 original 时跳过全局默认服装）。"""
    clean = " ".join(str(note or "").split())[:max_len]
    req = str(outfit or "").strip().lower()
    if req == "original":
        return clean
    if req in DIRECTOR_CHIPS and DIRECTOR_CHIPS[req][0] == "outfit":
        return clean if DIRECTOR_CHIPS[req][2] in clean else merge_director_note(clean, [req], max_len=max_len)
    eff = str(default_outfit or DEFAULT_OUTFIT).strip().lower()
    if eff in DIRECTOR_CHIPS and DIRECTOR_CHIPS[eff][0] == "outfit":
        if not any(v[2] in clean for v in DIRECTOR_CHIPS.values() if v[0] == "outfit"):
            return merge_director_note(clean, [eff], max_len=max_len)
    return clean


async def promote_repaired_cover(conn: asyncpg.Connection, *, song_id: str, version_id: int, image_id: int) -> None:
    """修图完成后：原图是本曲主封面时换成新图，原图归档隐藏（2026-12-06 用户「也不是覆盖原图 会保留原来的错图」）。"""
    ver_params = await conn.fetchval("SELECT params FROM atelier_versions WHERE id = $1", int(version_id))
    if isinstance(ver_params, str):
        try:
            ver_params = json.loads(ver_params)
        except ValueError:
            ver_params = {}
    raw = ver_params.get("repair_of") if isinstance(ver_params, dict) else None
    repair_of = int(raw) if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0 else 0
    if repair_of <= 0:
        return
    await conn.execute(
        """UPDATE music_song_art_song_prefs
              SET cover_image_id = CASE WHEN cover_image_id = $2 THEN $3 ELSE cover_image_id END,
                  portrait_cover_image_id = CASE WHEN portrait_cover_image_id = $2 THEN $3 ELSE portrait_cover_image_id END,
                  updated_at = now()
            WHERE song_id = $1 AND (cover_image_id = $2 OR portrait_cover_image_id = $2)""",
        song_id, repair_of, int(image_id),
    )
    await conn.execute(
        "UPDATE atelier_images SET archived_at = COALESCE(archived_at, now()) WHERE id = $1 AND id <> $2",
        repair_of, int(image_id),
    )

SLENDER_ZH = "精致小脸、约 6 头身纤细轻盈少女比例（華奢なシルエット），头小窄肩，纯 2D 手绘结构，手足自然。"
BAN_ZH = "文字、logo、水印"
BAN_CHAR_ZH = ""
BAN_SCENERY_ZH = "任何人物、人影、剪影"
ANIME_PROPORTION_ZH = "人物精致小脸、约 6 头身纤细轻盈少女比例，头小、肩宽协调，纯 2D 手绘结构，姿态与手足自然。"
REF_USE_ZH = "参考图只用来认五官、发色发型和瞳色，彻底褪去原图商业油腻高光与光滑塑料上色，完全按本次画风纸感与笔触重画，头身比、服装和动作按本次描述。"
REF_SENTENCE = REF_USE_ZH
REF_CAST_ONLY_SENTENCE = (
    "附上的立绘仅用来认同框角色的五官、发色发型和瞳色，不要套到伊地知虹夏身上；彻底褪去原图商业油腻高光与光滑塑料上色，头身比、画法、服装和动作按本次描述。"
)


def mix_ref_sentence(official_names: list[str] | tuple[str, ...]) -> str:
    if not official_names:
        return REF_SENTENCE
    parts = []
    for i, name in enumerate(official_names, 1):
        hint = mcc.OFFICIAL_ART_REF_HINTS.get(name)
        parts.append(f"第 {i} 张对应{name}（{hint}）" if hint else f"第 {i} 张对应{name}")
    mapping = "、".join(parts)
    return f"附官方立绘（{mapping}），{REF_USE_ZH}"

FILM_ZH = (
    "纪实 35mm 胶片实景与纯 2D 纸本水彩手绘结合的画集插画（Fujifilm Natura 1600 / Kodak Portra 400 胶片质感）："
    "环境具真实日本纪实摄影的空间层次与有机 35mm 胶片颗粒，柔和的高光光晕，褪色哑光、带怀旧感的暗部与粗纹水彩纸肌理；"
    "人物（若有）为 100% 纯 2D 日系动画手绘（绝无 2.5D/3D 脸），采用 XilmO（@xilmo1）粗糙画纸上有触感的哑光冷暖笔触对比，"
    "与 Rella 细腻线条及受光处半透明发丝散射质感；大色块干净透气，绝不要光滑塑料感上色。"
)
FILM_COOL_ZH = (
    "纪实 35mm 清透冷调胶片实景与纯 2D 纸本水彩手绘结合的画集插画（Fujifilm Pro 400H / Fujichrome Provia 清冽海风青蓝银盐质感，区别于暖黄怀旧滤镜）："
    "环境具真实日本纪实摄影的空间层次与细腻 35mm 银盐胶片颗粒，清澈通透的青蓝海空暗调、柔和克制的高光光晕与粗纹水彩纸肌理；"
    "人物（若有）为 100% 纯 2D 日系动画手绘，采用 XilmO（@xilmo1）粗糙画纸上带触感的哑光笔触与 Rella 清透发丝逆光散射质感；整体色调清冽干净透气，绝无光滑数码塑料感。"
)
FILM_NIGHT_ZH = (
    "纪实 35mm 夜色电影胶片实景与纯 2D 纸本水彩手绘结合的画集插画（CineStill 800T 钨丝灯夜色青蓝暗部与微润霓虹散射质感）："
    "环境具真实日本夜街或雨夜纪实摄影的景深层次、细腻 35mm 胶片银盐颗粒与路灯/车窗柔和光晕，深邃墨蓝青灰暗部配粗纹水彩纸肌理；"
    "人物（若有）为 100% 纯 2D 日系动画手绘，采用 XilmO（@xilmo1）哑光冷暖笔触对比与 Rella 逆光发丝透光质感，绝无廉价塑料反光。"
)

# 2026-12-08 用户基于全历史战绩拍板定稿的 13 款主力画风池（保留 8 款既有高分款 + 捞回 5 款，隐藏 nihonga / movie / editorial 等 13 款实验风）：
# - 保留 8 款：film / bonnard / oil / pencil / pastel / cel90s / monotype / oilpastel；
# - 捞回 5 款：signac / shinhanga / xilmo / impasto / pissarro；
# - 其余画风统一退入 LEGACY_STYLE_CATALOG（历史作品与手动选择 100% 兼容）。
STYLE_CATALOG: dict[str, tuple[str, str]] = {
    "film": ("胶片水彩", FILM_ZH),
    "bonnard": (
        "色粉斑驳点彩",
        "皮埃尔·博纳尔（Pierre Bonnard）与维亚尔式的纳比派干色粉松散点彩手绘：在质感浓郁的粗纹色粉纸上，完全摒弃机械圆点与生硬商业勾线，"
        "用干色粉笔侧锋与笔尖随手轻拍出大小错落、边缘毛茸松散的粉质色斑点簇；疏密大开大合，在光影、环境与人物发丝衣裙上松散交织斑驳色粉点簇，温柔松弛、纸感十足；"
        "多人或远景时仍保持人物面部清秀精细，不被粗点彩吃掉五官。",
    ),
    "oil": (
        "柔润古典油彩",
        "柔润古典纸本油彩插画风（Soft Luminous Classical Oil on Paper）：在细腻纹理纸面上以温润绵密、略带松弛笔触的古典薄油彩叠画，"
        "逆光发丝、白纱与窗光通透清亮、冷暖光影柔和克制；人物五官清秀软萌、肤色干净透亮，绝不暗沉糊脸，绝无光滑数码塑料反光。",
    ),
    "pencil": (
        "彩铅水粉绘本",
        "偏暖灰粗纹厚棉纸上的粗粝彩铅叠厚涂水粉绘本插画风（Raw Tactile Colored Pencil & Opaque Gouache on Heavy Cold-Pressed Grey-Warm Paper）："
        "保留强烈可见的粗纹纸齿凹凸颗粒（heavy rough paper tooth）与奔放松弛的手绘原始感，绝不磨平变滑；"
        "彩色铅笔笔触粗犷清晰、留有干涩颗粒感排线与手绘草图韵味（形准而笔松），暗部透出暖灰纸底呼吸，受光处与衣褶用带明显笔刷肌理的厚实哑光不透明水粉大笔点出块面；"
        "人物五官清秀但同样保留明显彩铅颗粒与纸纹触感。",
    ),
    "pastel": (
        "炭笔色粉速写",
        "粗纹绒面色粉纸上的炭笔与干色粉手绘速写（Matte Dry Soft Pastel & Charcoal Sketch）："
        "整幅从衣褶、背景到人物头发与肌肤 100% 统一为干燥毛茸的哑光色粉绒面质感（100% matte dry chalky pastel powder on velvety toothy paper, "
        "ZERO glossy hair highlights, ZERO shiny anime specular streaks）；"
        "偏暖灯柔光与通透微光的中近景或半身表现，用松散温润的炭笔勾出清秀软萌少女五官，发丝以干色粉侧锋扫出蓬松毛茸哑光粉感，笔触缝隙透出粗纹绒面纸底，不做暗冷沉闷远景全身。",
    ),
    # 2026-11-28 用户看对比样图选定 AB 结合版：质感照旧，脸改成小巧圆润、大眼清透（用正面描述，不写年代和老作品名，模型会连那年代的脸型一起抄）
    "cel90s": ("90年代赛璐珞", "厚涂海报水粉手绘美术背景，笔刷肌理清楚；偏暖的复古胶片配色，细密胶片颗粒与高光处的暖红晕光。"
               "若有人物：赛璐珞平涂配暖色色指定影线，按现代日系插画画脸，脸型小巧、脸颊圆润柔软、下巴短而收，眼睛又大又清透、带层次高光、位置略偏下，鼻子和嘴小而淡，神情鲜活可爱。"),
    "monotype": (
        "单版滚墨画",
        "埃德加·德加（Edgar Degas）晚期实验单版画与油墨转印手稿风（Monotype）：在版面上用胶辊滚出松透油墨底，趁湿用布团擦拭、用笔杆刮出受光亮部与灵动轮廓，"
        "再压印到粗纹纯棉版画纸上；画面带有独特的油墨压印颗粒、自然渗边与偶然呼吸感，受光处叠印克制的点睛色块。",
    ),
    "oilpastel": (
        "油画棒刮画",
        "申内利尔（Sennelier）重彩油画棒结合传统「刮画法（Sgraffito）」的率性绘本插画风：在粗纹卡纸上用软糯厚重、带明显蜡质膏体颗粒的油画棒"
        "做大刀阔斧的松散叠色涂抹（绝不抹平磨光，笔触缝隙自然透出底纸呼吸）；再用细木签尖在厚油画棒色层上随性刮刻出清脆透亮的受光细线与微光。",
    ),
    "signac": (
        "水彩点彩手稿",
        "保罗·西涅克（Paul Signac）晚期旅行速写本式的松散水彩点彩手稿：在带明显自然纸纹颗粒的粗纹水彩纸上，先用极松散轻快的炭铅起稿线框准人物与场景结构；"
        "绝不画密集整齐的机械圆点，而是用含水毛笔尖随性点染出大小不一、边缘带水渍呼吸感的半透明色斑与短促点触，点与点之间留出底纸透气。",
    ),
    "shinhanga": (
        "新版画木刻",
        "川瀬巴水（Kawase Hasui）与吉田博气韵的现代日本新版画木刻水印插画风（Shin-hanga woodblock print）："
        "浓郁沉稳的套色版画色彩对比——深邃群青靛蓝暮空、浓碧松绿与温润朱红柿橙灯火形成鲜明雅致的色块碰撞；"
        "印在带长纤维的越前和纸上，天空与水面清晰透出手工擦印的天然樱木板木纹（木目摺り）与「ぼかし（Bokashi）」套色晕染、温润深墨棕木刻骨线与微错位套色边缘；"
        "人物保持现代清秀日系少女五官，融入浓郁版画套色块面中。",
    ),
    "xilmo": (
        "夕末厚涂画布",
        "XilmO（@xilmo1，夕末）与 Rella 结合的纯 2D 粗纹画纸厚涂叙事插画（不使用实景照片底）：整幅铺在带细腻纹理的画纸上，衣褶、发丝、云层与水面上都有清晰可见、"
        "富有触感的哑光厚涂笔触肌理（绝无廉价光滑塑料高光）；兼具 Rella 半透明发丝逆光散射的空气感与 XilmO 高张力的冷暖笔触对比。",
    ),
    "impasto": (
        "印象阔笔油画",
        "莫奈（Claude Monet）与约翰·辛格·萨金特（John Singer Sargent）结合的一气呵成（Alla Prima）外光写生油画风：不抠琐碎细节，"
        "在粗纹亚麻画布上用宽大、松弛、果断的猪鬃画笔阔笔横扫，寥寥数道精准的粗笔触框定光影反射与衣褶体积；边缘松散透气、留有画布底色呼吸感，人物不勾生硬赛璐珞黑线。",
    ),
    "pissarro": (
        "干笔散点写生",
        "卡米耶·毕沙罗（Camille Pissarro）印象派写生手稿式的干笔短促散点画风：在粗糙有颗粒感的画纸上，用半干的短猪鬃画笔随性轻点、轻擦出长短不一、"
        "带飞白肌理的哑光水粉散点与短碎笔触（严禁规整圆点阵列）；保留轻快松散的木炭起稿痕迹，笔触疏朗透气、边缘像未完成写生般自然散开。",
    ),
}

# 历史变体兼容表：旧版已生成的 preset.<key> 曲绘与存量设置继续 100% 可读可画，不出现在首屏精选面板里刷屏。
LEGACY_STYLE_CATALOG: dict[str, tuple[str, str]] = {
    "movie": (
        "清透剧场美术",
        "静谧褪色胶片感手绘剧场版水粉美术画风（山本二三式冷压粗纹纸海报水粉背景，去商业动画 CG 光感）："
        "背景在粗纹画纸上以哑光低饱和不透明水粉厚实手绘出清冷空气透视与柔和微光，整幅罩一层细腻 35mm 银幕胶片颗粒；"
        "人物采用细腻温暖的深棕色动画线稿与克制低饱和两阶平涂阴影，五官清秀柔和，整体安静克制、绝无塑料反光或油腻炫光。",
    ),
    "nihonga": (
        "岩彩烧银箔",
        "现代日本画·天然矿物岩彩配烧银箔插画风（Nihonga）：在带温润天然纤维感的云肌麻纸上，"
        "以群青、浅蓝灰与胡粉等天然矿物岩绘具薄施出哑光通透、微带细腻矿砂颗粒的大色块，受光边缘与衣褶间隐约透出斑驳温润的烧银箔与淡金微光；"
        "人物采用现代日系插画的清秀精致五官（小巧圆润脸型、清透柔和眼眸、温润淡墨细线稿），兼具手绘纸感温度，不做古画僵硬脸。",
    ),
    "editorial": (
        "杂志编辑风",
        "日系画集杂志编辑风纸本插画：在带天然颗粒的暖白粗纹纸上，用流畅利落、略带手绘温度的深褐墨色细线勾勒人物与日常场景，"
        "只用两三种柔和低饱和的水彩与色粉块面做透气点缀，留出舒展纸面呼吸感；人物五官清秀灵动、比例匀称修长。",
    ),
    "mineral": (
        "麻纸枯墨散点",
        "东方写意速写与印象派散点融合的粗麻纸枯笔与矿物水粉疏落点染画风（麻纸枯墨）：在天然长纤维肌理鲜明的手作麻纸上，以松散苍劲、带飞白的炭墨速写线锁住人物骨相与神态；"
        "色彩不涂满，以胡粉米白、淡珊瑚朱、群青与藤黄的哑光矿物水粉做疏密有致的散点拍染与飞白，大面积留出麻纸底色呼吸；若有人物，双手自然清晰露在身前或道具上，不藏在衣褶后面扶家具。",
    ),
    "genga": (
        "粗铅原画草图",
        "日本剧场版原画师（吉成曜 / 冲浦启之 / 井上俊之修正原画质感）的 4B 粗铅笔原画草图叠松散淡彩画风：在有色速写纸上保留原汁原味、"
        "松散自信的 4B 粗铅笔与彩铅起稿结构线、复线与轻快排线（严禁清理成死板成稿线）；人体重心与神态精准，仅在受光处松散扫上几笔半透明水色与粉笔高光。",
    ),
    "fechin": (
        "炭条刮刀速写",
        "清透暖纸底炭条与刮刀淡彩写生风（Light Fechin Sketch）：在米白粗纹棉纸上，用松弛利落的炭铅结构线精准勾出清秀日系少女与空间透视（保留呼吸感与未画满的纸面留白），"
        "再用刮刀与干刷在衣褶与景物上轻拍低饱和雾蓝、米杏与暖金哑光色块；去暗黑压抑，整体明亮通透、松弛有手绘温度。",
    ),
    "croquis": (
        "枯笔错位淡彩",
        "旅行速写风格的粗粝枯笔墨线快写配松散错位淡彩（Expressive Dry-Brush Ink Croquis）：在粗纹棉纸上，用带飞白毛刺感的枯笔毛笔与粗头钢笔快速勾勒——"
        "笔触松散跳跃，但人物比例、衣褶张力与神态稳准；色块采用随性松弛的大笔淡彩与白粉点染，故意不严丝合缝填在线框内，留出自然错位与纸面呼吸。",
    ),
    "aquatint": (
        "铜版蚀刻淡彩",
        "欧洲古典文学插画与莫兰迪（Giorgio Morandi）气韵的铜版蚀刻结合松香砂目淡彩画风（Aquatint）：在手工棉绒版画纸上，"
        "用富有手绘轻重变化的深褐墨蚀刻细针线条与疏朗排线勾勒人物（若有）与建筑器物；暗部铺展天鹅绒般细腻颗粒的松香砂目墨调，受光处轻染低饱和淡彩。",
    ),
    "papercut": (
        "和纸叠层影箱",
        "日本现代「切り絵（Kirie）」手工和纸叠层结合背光影箱的纸艺插画风：由多层带天然长纤维毛边与手作纸纹的染色和纸手工裁切叠压而成，"
        "不画生硬数码描边；纸层之间投下柔和真实的微距浅阴影，温暖背光从受光层的半透明薄和纸纤维后方透射出来，大色块干净通透。",
    ),
    "cyanotype": ("蓝晒金泥手稿", "19世纪古法铁盐蓝晒（Cyanotype）与金泥点缀结合的纸本插画风：粗纹纯棉水彩纸上呈现深浅氤氲的普鲁士蓝与青蓝铁盐水洗层次，配合松弛铅笔底稿，仅在关键受光边缘点缀少量真金泥微光。"),
    "riso": ("复古丝网画报", "现代 Risograph 孔版丝网印刷平涂画报风插画：用珊瑚橘红、薄荷青蓝、深靛青与奶油米白等三四种克制专色做利落的大色块平涂与几何光影，带有复古纸张油墨颗粒网点与轻微套色错位质感。"),
    "hechima": ("へちま", "へちま（Hechima）风格：干净的日系动画风格，温暖的深棕色细线稿，利落明快的赛璐珞色块与高光，通透温暖的肤色，灵动有神的眼睛。"),
    "rella": ("Rella", "Rella 风格：戏剧性的唯美逆光和轮廓光，光线穿过半透明发丝散射发亮，细腻精致的线条，粗纹画纸上的诗意电影感光影层次。"),
    "mignon": ("mignon", "mignon 风格：通透水润、带暖玫瑰血色感的皮肤，细腻柔和的绘画感上色，针织与衬衫布料张力与自然褶皱刻画考究。"),
    "marker": ("马克笔速写", "酒精马克笔速写插画风：颜色叠出明显的马克笔宽头笔触，软头毛笔勾出粗细变化，带现场速写的利落感。"),
    "tv": ("TV 动画", "日本 TV 动画本篇截图般的赛璐珞画风：干净均匀的细线稿，两阶克制平涂阴影，背景是手绘水粉质感的动画美术背景。"),
    "citypop": ("City Pop", "80 年代 City Pop 唱片封面式插画（永井博、鈴木英人式）：深海蓝夜底配硬边大色块平涂，珊瑚粉、薄荷青与奶油白，极简留白。"),
    "watercolor": ("透明水彩", "湿画法水彩插画：粗纹纯棉水彩纸上自然渗化出水彩沉淀颗粒与柔和羽毛状水花晕染边缘，通透空灵。"),
    "popmanga": ("波普漫画", "复古印刷波普漫画风：利落粗墨线，三四种明快专色块配复古网点阴影，构图张力鲜明。"),
    "gouache": ("水粉手绘", "不透明哑光水粉手绘画风：冷压粗棉纸上从环境到人物统一采用看得见干湿笔触的哑光水粉块面，温润厚实。"),
}
ALL_STYLE_CATALOG: dict[str, tuple[str, str]] = {**LEGACY_STYLE_CATALOG, **STYLE_CATALOG}
DEFAULT_POOL = tuple(STYLE_CATALOG)
AUTO_PRIMARY_STYLES: tuple[str, ...] = ("film", "bonnard")
AUTO_PRIMARY_RATIO: float = 0.40
AUTO_STYLE_HISTORY = 10
AUTO_SECONDARY_STYLES: tuple[str, ...] = tuple(k for k in STYLE_CATALOG if k not in AUTO_PRIMARY_STYLES)
DEFAULT_FAVORITE_STYLES = ("film", "bonnard", "pencil", "cel90s")
_LEGACY_DEFAULT_POOL_SET = frozenset({
    "film", "hechima", "xilmo", "rella", "mignon", "pencil", "pastel", "marker",
    "tv", "movie", "citypop", "watercolor", "editorial", "popmanga", "gouache", "riso",
})
_PREV_14_DEFAULT_POOL_SET = frozenset({
    "film", "pencil", "pastel", "signac", "bonnard", "pissarro", "mineral",
    "impasto", "genga", "fechin", "croquis", "xilmo", "movie", "riso",
})
_PREV_19_DEFAULT_POOL_SET = frozenset({
    "film", "bonnard", "editorial", "pastel", "shinhanga", "nihonga", "pencil",
    "cel90s", "monotype", "oilpastel", "signac", "pissarro", "mineral", "impasto",
    "genga", "fechin", "croquis", "xilmo", "movie",
})
_PREV_18_DEFAULT_POOL_SET = frozenset(k for k in _PREV_19_DEFAULT_POOL_SET if k != "xilmo")
_PREV_20_DEFAULT_POOL_SET = frozenset({
    *(k for k in _PREV_19_DEFAULT_POOL_SET if k != "editorial"), "aquatint", "papercut",
})
_PREV_22_DEFAULT_POOL_SET = frozenset({*_PREV_20_DEFAULT_POOL_SET, "cyanotype", "riso"})
_PREV_11_DEFAULT_POOL_SET = frozenset({
    "film", "bonnard", "oil", "pencil", "cel90s", "movie",
    "monotype", "oilpastel", "nihonga", "pastel", "editorial",
})


def clean_pool(raw: Any) -> tuple[str, ...]:
    """画风范围：只认目录里有的，至少留一种；未设过或仍停在旧版默认全选时自动升级到最新主力精选池。"""
    if raw is None or raw == "":
        return DEFAULT_POOL
    items = raw if isinstance(raw, (list, tuple)) else str(raw).split(",")
    picked_set = {str(x).strip() for x in items if str(x).strip()}
    if picked_set in (
        _LEGACY_DEFAULT_POOL_SET,
        _PREV_14_DEFAULT_POOL_SET,
        _PREV_18_DEFAULT_POOL_SET,
        _PREV_19_DEFAULT_POOL_SET,
        _PREV_20_DEFAULT_POOL_SET,
        _PREV_22_DEFAULT_POOL_SET,
        _PREV_11_DEFAULT_POOL_SET,
    ):
        return DEFAULT_POOL
    got = tuple(k for k in ALL_STYLE_CATALOG if k in picked_set)
    ordered = tuple(k for k in STYLE_CATALOG if k in picked_set) + tuple(k for k in LEGACY_STYLE_CATALOG if k in picked_set)
    return ordered if got else DEFAULT_POOL


def auto_style_slot_choices(
    slot_count: int,
    *,
    recent_style_keys: Sequence[str] = (),
    seed_text: str = "",
    preferred_styles: Sequence[str] = (),
) -> list[tuple[str, ...]]:
    """按用户 2026-11-29 拍板规则为「按歌挑」分配每个槽位的画风候选：
    - 主力 2 款（胶片水彩 film / 色粉斑驳点彩 bonnard）整体占约 40%；
    - 其余非主力款全部按随机均匀抽样参与（约 60%），每槽给出 3 款不撞车的随机候选供分镜按歌挑，避免模型偏食某两三种画风。
    - 用户高频 5 星好评的画风（preferred_styles）会优先进入未近期撞车的候选前排，真正参与按歌挑。
    """
    n = max(1, int(slot_count or 1))
    recent = [k for k in recent_style_keys if k in STYLE_CATALOG]
    recent_window = recent[:AUTO_STYLE_HISTORY]
    recent_primary_ratio = (
        sum(1 for k in recent_window if k in AUTO_PRIMARY_STYLES) / len(recent_window)
        if recent_window else AUTO_PRIMARY_RATIO
    )
    digest = hashlib.sha256(f"{seed_text}|{','.join(recent[:5])}|{n}".encode("utf-8")).digest()
    rng = random.Random(int.from_bytes(digest[:8], "big"))

    if n == 1:
        # 滚动纠偏：近期主力占比低于 40% 时提升主力命中率，高于 40% 时走随机其他画风
        if recent_window and recent_primary_ratio < AUTO_PRIMARY_RATIO - 0.08:
            use_primary = True
        elif recent_window and recent_primary_ratio > AUTO_PRIMARY_RATIO + 0.12:
            use_primary = False
        else:
            use_primary = rng.random() < AUTO_PRIMARY_RATIO
        primary_slots = 1 if use_primary else 0
    else:
        exact = n * AUTO_PRIMARY_RATIO
        base = int(exact)
        frac = exact - base
        if recent_window and recent_primary_ratio < AUTO_PRIMARY_RATIO - 0.05:
            primary_slots = min(n, base + (1 if frac > 0 else 0))
        elif recent_window and recent_primary_ratio > AUTO_PRIMARY_RATIO + 0.05:
            primary_slots = base
        else:
            primary_slots = base + (1 if rng.random() < frac else 0)
        primary_slots = max(1, min(n - 1, primary_slots)) if n >= 2 else primary_slots

    # 优先从未出现在最近几张里的其他画风里洗牌抽取，高评分偏好画风排进前段保底露面
    recent_sec = set(recent[:6])
    pref_set = {str(k).strip() for k in preferred_styles if str(k).strip() in AUTO_SECONDARY_STYLES}
    pref_fresh = [k for k in AUTO_SECONDARY_STYLES if k in pref_set and k not in recent_sec]
    fresh = [k for k in AUTO_SECONDARY_STYLES if k not in pref_set and k not in recent_sec]
    pref_stale = [k for k in AUTO_SECONDARY_STYLES if k in pref_set and k in recent_sec]
    stale = [k for k in AUTO_SECONDARY_STYLES if k not in pref_set and k in recent_sec]
    rng.shuffle(pref_fresh)
    rng.shuffle(fresh)
    rng.shuffle(pref_stale)
    rng.shuffle(stale)
    bag = pref_fresh + fresh + pref_stale + stale

    secondary_slots = n - primary_slots
    if n == 1 and primary_slots == 1 and recent_window and recent_window[0] in AUTO_PRIMARY_STYLES:
        alt_primary = tuple(k for k in AUTO_PRIMARY_STYLES if k != recent_window[0])
        out: list[tuple[str, ...]] = [alt_primary or AUTO_PRIMARY_STYLES]
    else:
        out = [AUTO_PRIMARY_STYLES for _ in range(primary_slots)]
    cursor = 0
    group_size = 3
    for _ in range(secondary_slots):
        picked: list[str] = []
        while len(picked) < min(group_size, len(bag)):
            if cursor >= len(bag):
                rng.shuffle(bag)
                cursor = 0
            cand = bag[cursor]
            cursor += 1
            if cand not in picked:
                picked.append(cand)
        out.append(tuple(picked))
    rng.shuffle(out)
    return out


def favorite_styles_from_scores(scores: dict[str, int], *, limit: int = 4) -> list[str]:
    ranked = [
        k for k, sc in sorted(
            ((k, sc) for k, sc in scores.items() if k in STYLE_CATALOG and sc > 0),
            key=lambda kv: (-kv[1], list(STYLE_CATALOG).index(kv[0])),
        )
    ]
    out = ranked[:limit]
    for d in DEFAULT_FAVORITE_STYLES:
        if len(out) >= limit:
            break
        if d in STYLE_CATALOG and d not in out:
            out.append(d)
    for k in STYLE_CATALOG:
        if len(out) >= limit:
            break
        if k not in out:
            out.append(k)
    return out

DEFAULT_FIXED = "film"
BOUND_PREFIX = "bound."

FILM_LOOK_CLASSIC = "画风固定为胶片水彩，即 35mm 胶片实景与纸本水彩（preset:film，程序按场景光线匹配胶片色调），style 写空串。"
_COOL_FILM_CUES = re.compile(r"清冽|青蓝|海风|清晨|黎明|雨后|雪|晴空|初夏|冰|Pro 400H|Provia", re.I)
_NIGHT_FILM_CUES = re.compile(r"霓虹|深夜|雨夜|夜景|夜街|车灯|街灯夜色|CineStill", re.I)
_WARM_FILM_CUES = re.compile(r"黄昏|夕阳|晚霞|暖橘|琥珀|怀旧暖|Portra|Natura", re.I)

# 2026-12-05 需求：「我不太喜欢看男的 所以不要轻易的画男的的图片」
FEMALE_DEFAULT_ZH = "原创人物画日系动画少女（脸小、五官清秀、身形小巧），不画成年女人；画面里的配角（家人、同伴、路人近景）也是女性，发型和穿着要一眼看得出是女性；只有原作角色本身是男性时才画男性。"

WHO_TEXT = {
    "nijika": "主角是《ぼっち・ざ・ろっく！》的伊地知虹夏（下北泽高中）。外貌已由程序写好，不要重复描述；refs 写 []。",
    "song": "画谁、画不画人由你决定。三次元真人歌手不画写实人像，用原创动画人物或景物。" + FEMALE_DEFAULT_ZH,
    "character": "画原作角色或歌手本人的 2D 官方形象；4～5 人乐队可按歌选全员或 1～2 人，超过 5 人的学园偶像团只挑 1～3 人登场。三次元真人歌手改画契合歌曲的原创动画人物。" + FEMALE_DEFAULT_ZH,
    "scenery": "只画风景：画面里不能出现任何人物、人影或剪影；refs 写 []。",
    "nijika_cast": "主角是伊地知虹夏（外貌已由程序写好），她和这首歌的原作角色或歌手形象同框互动；认不出角色就画她与歌中意象互动。" + FEMALE_DEFAULT_ZH,
}


def resolve_film_stock(*, scene: str = "", camera: str = "", film_seed: str = "", auto_vary: bool = True) -> tuple[str, str]:
    """为胶片水彩（film）按场景情绪与多抽槽位在暖金、清冽青蓝、夜色霓虹三款底片间匹配提示词与暗房后处理，告别千篇一律暖黄滤镜。"""
    if not auto_vary:
        return FILM_ZH, "film"
    ctx = f"{scene} {camera}"
    if _NIGHT_FILM_CUES.search(ctx):
        return FILM_NIGHT_ZH, "cool_film"
    if _COOL_FILM_CUES.search(ctx):
        return FILM_COOL_ZH, "cool_film"
    if _WARM_FILM_CUES.search(ctx) or not film_seed:
        return FILM_ZH, "film"
    tail = film_seed.rsplit(":", 1)[-1]
    if tail.isdigit() and int(tail) >= 1:
        idx = int(tail) % 3
        if idx in (1, 2):
            return (FILM_COOL_ZH if idx == 1 else FILM_NIGHT_ZH), "cool_film"
    return FILM_ZH, "film"


def film_postprocess_mode(*, style: str = "", style_key: str = "", variant: str = "", style_text: str = "") -> str:
    """返回画桌生图后应执行的暗房胶片后处理类型（'film' / 'cool_film' / ''）。
    仅对胶片水彩（style_key == 'film'）启用，避免 movie 等含胶片颗粒词的其他画风被误叠重暗房滤镜。"""
    st = str(style_text or "").strip()
    sk = str(style_key or "").strip().lower()
    if sk:
        if sk != "film":
            return ""
        if "Pro 400H" in st or "CineStill" in st or "清透冷调胶片" in st or "夜色电影胶片" in st:
            return "cool_film"
        return "film"
    if style and style != "auto":
        if style in ("rotate", "limited"):
            return ""
        if "Pro 400H" in st or "CineStill" in st or "清透冷调胶片" in st or "夜色电影胶片" in st:
            return "cool_film"
        return "film"
    if st:
        if "35mm" in st and "胶片" in st and not any(tok in st for tok in ("山本二三", "剧场版", "水粉美术", "赛璐珞")):
            return "cool_film" if ("Pro 400H" in st or "CineStill" in st or "清冽" in st) else "film"
        return ""
    return "film" if (variant and variant.endswith("-preset")) else ""


def should_apply_film_postprocess(*, style: str = "", style_key: str = "", variant: str = "", style_text: str = "") -> bool:
    return bool(film_postprocess_mode(style=style, style_key=style_key, variant=variant, style_text=style_text))


def is_classic_film(style: str, style_key: str = "") -> bool:
    if style == "preset":
        return (style_key or "film") == "film"
    return style == "rotate" and style_key == "film"


def look_text(
    style: str, *, style_key: str = "", pool: tuple[str, ...] = DEFAULT_POOL,
    preferred_styles: tuple[str, ...] | list[str] = (),
    auto_choices: Sequence[str] = (),
) -> str:
    if style == "preset":
        if is_classic_film(style, style_key):
            return FILM_LOOK_CLASSIC
        name, text = ALL_STYLE_CATALOG.get(style_key or "film", STYLE_CATALOG["film"])
        return f"画风已固定为「{name}」：{text} JSON 里 style 请写空串，camera 的主辅光色要适配这种画风、自然融入场景时刻。"
    if style == "rotate":
        first_fallback = ALL_STYLE_CATALOG.get(pool[0], STYLE_CATALOG["film"]) if pool else STYLE_CATALOG["film"]
        name, text = ALL_STYLE_CATALOG.get(style_key) or first_fallback
        return f"画风这次由程序轮到「{name}」：{text} JSON 里 style 写空串，camera 的光色要适配这种画风。"
    if style == "limited":
        opts = "\n".join(f"- {k}：{ALL_STYLE_CATALOG[k][0]}——{ALL_STYLE_CATALOG[k][1]}" for k in pool if k in ALL_STYLE_CATALOG)
        return ("画风只能从用户圈定的下面几种里挑一种最适合这首歌的，在 JSON 里把 \"style_key\" 填成它的编号（冒号前那个英文词），"
                "style 写空串：\n" + opts)
    chosen_keys = tuple(k for k in auto_choices if k in ALL_STYLE_CATALOG)
    if chosen_keys:
        opts = "\n".join(f"- {k}：{ALL_STYLE_CATALOG[k][0]}，{ALL_STYLE_CATALOG[k][1]}" for k in chosen_keys)
        return ("请从下面分配给本张的画风候选里挑一种最适合这首歌的，在 JSON 里把 \"style_key\" 填成对应编号，style 写空串：\n" + opts)
    curated_opts = "\n".join(f"- {k}：{v[0]}，{v[1]}" for k, v in STYLE_CATALOG.items())
    pref_labels = [STYLE_CATALOG[k][0] for k in preferred_styles if k in STYLE_CATALOG]
    pref_tail = f"\n用户常好评：{'、'.join(pref_labels[:4])}（切合曲风且没有和最近几张连撞时可参考）。" if pref_labels else ""
    return ("按这首歌的气质挑一种最合适的画风，style_key 填编号、style 写空串；对照下方「最近画过的」里的［画风：…］，别连着用同一款：\n"
            + curated_opts + pref_tail + "\n都不合适时才不填 style_key，在 style 里手写画风。")


def bound_variant(image_id: int) -> str:
    return f"{BOUND_PREFIX}{int(image_id)}"


def subject_keys() -> tuple[str, ...]:
    return (*SUBJECT_MODES, *mcc.CAST_CATALOG, *mcc.LEGACY_LABELS)


def subject_label(key: str) -> str:
    entry = mcc.CAST_CATALOG.get(key)
    return entry.label if entry else SUBJECT_MODES.get(key, mcc.LEGACY_LABELS.get(key, ""))


def preference_subject(raw: object) -> str | None:
    """专辑与单次覆盖允许一个模式、团或角色，存规范名称。"""
    if not isinstance(raw, str):
        return None
    key = raw.strip()
    if key in SUBJECT_MODES:
        return key
    hit = mcc.resolve_cast_name(key)
    return (hit[1] or hit[0]) if hit else None


def cast_drawings(selection: mcc.CastSelection) -> mcc.CastSelection:
    """以成图主体键索引候选成员，虹夏单人沿用专用变体。"""
    return {mcc.drawing_subject(key, names): names for key, names in selection.items()}


def prefs_with_subject(prefs: dict[str, Any], subject: str) -> dict[str, Any]:
    """单次画图或专辑覆盖，解析后只给本次绘制使用。"""
    hit = mcc.resolve_cast_name(subject)
    if hit:
        key, name = hit
        names = [name] if name else None
        return dict(prefs, subject=mcc.drawing_subject(key, names), member_names=names)
    return dict(prefs, subject=subject, member_names=None) if subject in SUBJECT_MODES else prefs


def apply_batch_draw_intent(
    prefs: dict[str, Any], album: dict[str, Any], subjects: Any, styles: Any, raw: Any = None,
) -> tuple[dict[str, Any], Any, Any]:
    """Freeze one manual draw; retain legacy clients and the album defaults for automatic choices."""
    if raw is not None:
        if not isinstance(raw, dict):
            raise ValueError("曲绘参数快照无效，请重新打开再画")
        subject, count, style, fixed = (raw.get(k) for k in ("subject", "cast_count", "style", "style_fixed"))
        pool = raw.get("style_pool")
        if (subject not in (*SUBJECT_MODES, "cast") or count not in mcc.CAST_COUNTS or style not in STYLES
                or not isinstance(fixed, str) or fixed not in ALL_STYLE_CATALOG or not isinstance(pool, list)
                or not 1 <= len(pool) <= len(ALL_STYLE_CATALOG)
                or any(not isinstance(x, str) or x not in ALL_STYLE_CATALOG for x in pool)):
            raise ValueError("曲绘参数快照无效，请重新打开再画")
        cast = mcc.normalize_draw_cast(raw.get("cast"))
        if subject == "cast" and not cast:
            raise ValueError("当前没有选定的角色，请确认后再画")
        moment = raw.get("moment", prefs["moment"])
        if not isinstance(moment, bool):
            raise ValueError("曲绘参数快照无效，请重新打开再画")
        prefs = dict(prefs, subject=subject, cast=cast if subject in ("cast", "mix") else {}, count=count,
                     style=style, style_fixed=fixed, style_pool=list(dict.fromkeys(pool)), moment=moment,
                     draw_snapshot=True, member_names=None)
    default_subj = not subjects or subjects == ["song"]
    if default_subj and album.get("subject") and (raw is None or prefs["subject"] == "song"):
        prefs = prefs_with_subject(prefs, album["subject"])
        subjects = None
    default_style = not styles or styles == ["auto"]
    if (prefs["style"] != "preset" and album.get("style_key") in ALL_STYLE_CATALOG and default_style
            and (raw is None or prefs["style"] == "auto")):
        prefs = dict(prefs, style="preset", style_fixed=album["style_key"])
        styles = None
    return prefs, subjects, styles


def apply_single_draw_intent(
    prefs: dict[str, Any], album: dict[str, Any], raw: Any, subject: str | None, style: str | None,
    fixed: str | None, reuse: bool | None,
) -> dict[str, Any]:
    if raw is not None:
        prefs, _, _ = apply_batch_draw_intent(prefs, album, None, None, raw)
        if subject:
            prefs = prefs_with_subject(prefs, subject)
    else:
        prefs = prefs_with_subject(prefs, subject or album.get("subject", ""))
        if prefs["style"] != "preset" and album.get("style_key") in ALL_STYLE_CATALOG and style is None and fixed is None:
            prefs.update(style="preset", style_fixed=album["style_key"])
    if style in STYLES:
        prefs["style"] = style
    if fixed in ALL_STYLE_CATALOG:
        prefs["style_fixed"] = fixed
    if reuse is not None:
        prefs["album_reuse"] = bool(reuse)
    return prefs


def draw_plan_context(prefs: dict[str, Any], token: str) -> dict[str, Any] | None:
    extra = {"idea_cast": prefs["idea_cast"], "idea_token": token} if prefs.get("idea_cast") else {}
    if prefs.get("draw_snapshot"):
        extra["draw_snapshot"] = {k: prefs[k] for k in ("style_fixed", "style_pool", "moment")}
        extra["draw_token"] = token
    if prefs.get("form_plan"):
        extra["form_plan"] = prefs["form_plan"]
        extra["draw_token"] = token
    if prefs.get("art_form", "classic") != "classic":
        extra["art_form"] = prefs["art_form"]
    if look := prefs.get("look_snapshot"):
        extra["look_snapshot"] = {"params": dict(look["params"]), "note": look["note"]}
    return extra or None


def restore_draw_snapshot(prefs: dict[str, Any], plan: dict[str, Any]) -> None:
    snap = plan.get("draw_snapshot")
    if not isinstance(snap, dict):
        return
    # The variant is already the resolved style; only restore its original pool and non-preset fallback.
    if isinstance(snap.get("style_pool"), list):
        prefs.update(draw_snapshot=True, style_pool=snap["style_pool"], moment=snap.get("moment", prefs["moment"]))
    fixed = snap.get("style_fixed")
    if prefs["style"] != "preset" and isinstance(fixed, str) and fixed in ALL_STYLE_CATALOG:
        prefs["style_fixed"] = fixed


def is_draw_variant(variant: str) -> bool:
    subject, _, rest = variant.partition("-")
    mode, dot, fixed = rest.partition(".")
    return subject in subject_keys() and mode in STYLES and (
        not dot or (mode == "preset" and fixed != DEFAULT_FIXED and fixed in ALL_STYLE_CATALOG)
    )


def is_valid_variant(variant: str) -> bool:
    v = str(variant or "").strip()
    return is_draw_variant(v) or (v.startswith(BOUND_PREFIX) and v[len(BOUND_PREFIX):].isdigit())


def variant_of(subject: str, style: str, fixed: str = DEFAULT_FIXED) -> str:
    if style == "preset" and fixed in ALL_STYLE_CATALOG and fixed != DEFAULT_FIXED:
        return f"{subject}-preset.{fixed}"
    return f"{subject}-{style}"


def variant_label(variant: str) -> str:
    """「画什么 · 画风」给人看的叫法；固定画风时写画风的名字。认不出返回空串。"""
    raw = str(variant or "").strip()
    if raw.startswith(BOUND_PREFIX):
        return "画桌选定"
    subject, _, style = raw.partition("-")
    mode, _, fixed = style.partition(".")
    label = subject_label(subject)
    if not label or mode not in STYLE_NAMES:
        return ""
    name = ALL_STYLE_CATALOG.get(fixed or DEFAULT_FIXED, ("",))[0] if mode == "preset" else STYLE_NAMES[mode]
    return f"{label} · {name}" if name else ""


_STYLE_SIGNATURES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("cel90s", ("90年代日本经典剧场版", "色トレス", "色指定影线")),
    ("papercut", ("切り絵", "Kirie", "和纸叠层", "手工和纸剪裁叠层")),
    ("monotype", ("晚期实验单版画", "Monotype", "胶辊滚出", "德加式单版滚墨转印版画")),
    ("nihonga", ("天然矿物岩彩", "烧银箔", "Nihonga")),
    ("oilpastel", ("Sgraffito", "刮画法", "重彩油画棒", "油画棒厚涂加刮画")),
    ("aquatint", ("Aquatint", "铜版蚀刻", "松香砂目")),
    ("shinhanga", ("Shin-hanga", "新版画", "木目摺り")),
    ("cyanotype", ("Cyanotype", "铁盐蓝晒", "真金泥", "古法蓝晒：普鲁士蓝")),
    ("signac", ("Paul Signac", "西涅克", "水彩点彩手稿")),
    ("bonnard", ("Pierre Bonnard", "博纳尔", "干色粉松散点彩", "纳比派干色粉斑驳点簇")),
    ("oil", ("Soft Luminous Classical Oil", "柔润古典纸本油彩", "柔润古典油彩")),
    ("pissarro", ("Camille Pissarro", "毕沙罗", "干笔短促散点", "印象派干笔短触散点写生")),
    ("mineral", ("粗麻纸枯笔", "麻纸枯墨", "胡粉米白", "麻纸上的枯笔炭墨速写线")),
    ("impasto", ("Alla Prima", "莫奈（Claude Monet）", "猪鬃画笔阔笔横扫", "萨金特与莫奈式一气呵成的阔笔外光油画")),
    ("genga", ("吉成曜", "修正原画质感", "4B 粗铅笔", "粗铅笔原画草图叠松散淡彩")),
    ("fechin", ("Nicolai Fechin", "Light Fechin Sketch", "费钦", "木炭条起稿结合粗犷刮刀", "费钦式木炭起稿加刮刀干刷写生", "炭条与刮刀淡彩写生风")),
    ("croquis", ("Expressive Dry-Brush Ink Croquis", "枯笔墨线快写", "错位淡彩")),
    ("hechima", ("へちま（Hechima）", "Hechima style")),
    ("rella", ("Rella 风格：", "Rella style:")),
    ("mignon", ("mignon 风格：", "mignon style:")),
    ("xilmo", ("XilmO（@xilmo1，夕末）与 Rella 结合的纯 2D", "XilmO（@xilmo1，夕末）风格：", "XilmO（夕末）与 Rella 的纯 2D 粗纹画纸厚涂")),
    ("marker", ("酒精马克笔", "马克笔速写插画风")),
    ("tv", ("日本 TV 动画本篇截图",)),
    ("movie", ("山本二三", "新海誠 / CoMix Wave Films", "新海誠式剧场版背景美术", "日本动画电影剧照")),
    ("citypop", ("City Pop 唱片封面",)),
    ("watercolor", ("湿画法水彩插画", "透明水彩手绘绘本画风")),
    ("editorial", ("日系画集杂志编辑风", "日系杂志内页插画风", "日系杂志编辑风插画")),
    ("popmanga", ("复古印刷波普漫画风", "平涂波普漫画风")),
    ("gouache", ("不透明哑光水粉", "不透明水粉手绘画风")),
    ("riso", ("Risograph 孔版",)),
    ("pastel", ("Matte Dry Soft Pastel", "劳特累克式的印象派炭笔", "炭笔与色粉", "干色粉笔速写", "炭笔起稿加干色粉疏朗排线", "炭笔与干色粉手绘速写")),
    ("pencil", ("Raw Tactile Colored Pencil", "彩色铅笔叠加不透明水粉", "彩色铅笔叠不透明水粉", "粗粝彩铅叠厚涂水粉")),
    ("film", ("35mm", "Natura 1600", "Provia", "CineStill 800T")),
)


def infer_style_key_from_text(style_text: str) -> str:
    txt = str(style_text or "").strip()
    if not txt:
        return ""
    for sk, (_lbl, prompt_body) in ALL_STYLE_CATALOG.items():
        if prompt_body and prompt_body in txt:
            return sk
    for sk, needles in _STYLE_SIGNATURES:
        if any(nd in txt for nd in needles):
            return sk
    return ""


def style_key_from_variant_or_board(variant: str, board_raw: str = "", sealer: Sealer | None = None) -> str:
    _, _, rest = str(variant or "").partition("-")
    mode, _, fixed = rest.partition(".")
    if mode == "preset":
        return fixed or DEFAULT_FIXED
    if board_raw and sealer is not None:
        try:
            sk = str(json.loads(sealer.open(board_raw)).get("style_key") or "").strip().lower()
            if sk in ALL_STYLE_CATALOG:
                return sk
        except Exception:  # noqa: BLE001
            pass
    return ""


def queue_label(label: str, client_token: str = "") -> str:
    if (client_token or "").startswith("opt-blind-idea-"):
        return "命运盲盒"
    return "画风盲盒" if (client_token or "").startswith("opt-blind-") else label


def extract_version_style_key(raw_params: Any) -> str:
    """兼容 atelier_versions.params 存成 dict 或二次序列化 JSON 字符串两种形态，安全提取真实 style_key。"""
    if isinstance(raw_params, dict):
        d = raw_params
    elif isinstance(raw_params, str) and raw_params.strip().startswith("{"):
        try:
            parsed = json.loads(raw_params)
            d = parsed if isinstance(parsed, dict) else {}
        except Exception:  # noqa: BLE001
            d = {}
    else:
        d = {}
    sk = str(d.get("style_key") or "").strip().lower()
    return sk if sk in ALL_STYLE_CATALOG else ""


async def get_album_art_prefs(conn: asyncpg.Connection, album_id: str) -> dict[str, Any]:
    """读取这张专辑绑定的默认连载画风与主体。"""
    if not album_id:
        return {"album_id": "", "style_key": "", "style_label": "", "subject": ""}
    row = await conn.fetchrow(
        "SELECT album_id, album_name, artist_name, style_key, subject FROM music_song_art_album_prefs WHERE album_id = $1",
        album_id,
    )
    if row is None:
        return {"album_id": album_id, "style_key": "", "style_label": "", "subject": ""}
    sk = str(row["style_key"] or "")
    slabel = ALL_STYLE_CATALOG.get(sk, ("",))[0] if sk in ALL_STYLE_CATALOG else ""
    return {
        "album_id": str(row["album_id"]),
        "album_name": str(row["album_name"] or ""),
        "artist_name": str(row["artist_name"] or ""),
        "style_key": sk if slabel else "",
        "style_label": slabel,
        "subject": preference_subject(row["subject"]) or "",
    }


SIZE = "1536x1024"
PORTRAIT_SIZE = "852x1846"
PORTRAIT_POSTER_SIZE = "1024x1536"
_LEGACY_PORTRAIT_SIZES = frozenset({"1024x1824"})
_KNOWN_ART_SIZES = frozenset({SIZE, PORTRAIT_SIZE, PORTRAIT_POSTER_SIZE, "1024x1024", "auto"} | _LEGACY_PORTRAIT_SIZES)


def art_orientation(width: Any, height: Any) -> str:
    """按成图真实宽高区分竖屏（portrait）与横屏（landscape）。"""
    try:
        w, h = int(width or 0), int(height or 0)
    except (TypeError, ValueError):
        return "landscape"
    return "portrait" if h > w > 0 else "landscape"


def size_orientation(raw: Any) -> str:
    """将画幅尺寸参数映射为 portrait / landscape。"""
    key = str(raw or "").strip().lower()
    if key in ("portrait", "mobile", "vertical", "phone", "9:16", "9:19.5", "2:3", PORTRAIT_SIZE, PORTRAIT_POSTER_SIZE) or key in _LEGACY_PORTRAIT_SIZES:
        return "portrait"
    m = re.fullmatch(r"(\d+)x(\d+)", key)
    if m and int(m.group(2)) > int(m.group(1)):
        return "portrait"
    return "landscape"


def normalize_orientation(raw: Any) -> str:
    """归一化查询参数 orientation：只认 portrait / landscape，其余视作不筛（空串）。"""
    key = str(raw or "").strip().lower()
    if key in ("portrait", "vertical", "mobile", "phone"):
        return "portrait"
    if key in ("landscape", "horizontal", "desktop", "wide"):
        return "landscape"
    return ""


def resolve_art_size(raw: Any, *, allowed_sizes: Any = None) -> str:
    """将客户端传入的画幅规格归一化为画桌支持的尺寸（默认桌面横幅 1536x1024，手机竖屏默认原生 9:19.5 852x1846，亦可选 2:3 1024x1536）。"""
    key = str(raw or "").strip().lower()
    if key in ("portrait", "mobile", "vertical", "phone", "9:19.5", "9:16", "native", PORTRAIT_SIZE) or key in _LEGACY_PORTRAIT_SIZES:
        return PORTRAIT_SIZE
    if key in ("2:3", "poster", PORTRAIT_POSTER_SIZE):
        return PORTRAIT_POSTER_SIZE
    if key in ("square", "1:1", "1024x1024"):
        return "1024x1024"
    if key in (allowed_sizes if allowed_sizes is not None else _KNOWN_ART_SIZES):
        return key
    return SIZE


def canvas_direction(size: str) -> str:
    """告诉分镜导演本次画幅方向，避免画手机竖屏时写出 16:10 横幅或旧 9:16 自相矛盾。"""
    draw_size = resolve_art_size(size)
    if draw_size == PORTRAIT_SIZE:
        return "画幅方向：9:19.5 iPhone 手机全屏竖屏（高远大于宽，高度约为宽度的 2.17 倍）。camera 必须按超修长竖屏构图写机位与上下留白，严禁写横幅、16:10 或 9:16。"
    if draw_size == PORTRAIT_POSTER_SIZE:
        return "画幅方向：2:3 竖幅手机海报（高大于宽）。camera 必须按竖屏构图写机位与构图，严禁写横幅或 16:10。"
    if draw_size == "1024x1024":
        return "画幅方向：1:1 方幅构图，camera 不要写横幅或竖幅比例。"
    return "画幅方向：16:10 桌面横幅（宽大于高），camera 按横幅构图设计。"


def sanitize_camera_orientation(camera: str, draw_size: str) -> str:
    """兜底清除分镜 camera 中与本次目标画幅冲突的比例词，避免生图模型被末尾横竖词带偏。"""
    text = str(camera or "").strip()
    if not text or draw_size == "1024x1024":
        return text
    if size_orientation(draw_size) == "portrait":
        cleaned = re.sub(r"(?:16\s*[:：]\s*(?:10|9)|3\s*[:：]\s*2)\s*", "", text)
        if draw_size == PORTRAIT_SIZE:
            cleaned = re.sub(r"9\s*[:：]\s*16\s*", "", cleaned)
        cleaned = re.sub(r"(?:横幅|横屏|宽画幅|宽银幕)[，,、\s]*", "", cleaned).strip("，,、 ")
        if cleaned != text:
            return f"竖屏构图，{cleaned}" if cleaned else "竖屏构图"
        return text
    cleaned = re.sub(r"(?:9\s*[:：]\s*(?:16|19\.5)|2\s*[:：]\s*3)\s*", "", text)
    cleaned = re.sub(r"(?:竖幅|竖屏)[，,、\s]*", "", cleaned).strip("，,、 ")
    if cleaned != text:
        return f"横幅构图，{cleaned}" if cleaned else "横幅构图"
    return text


def orient_img_sql(orient: str, alias: str = "i") -> str:
    """生成 atelier_images 表的横竖朝向 SQL 条件片段。"""
    return f"{alias}.height > {alias}.width" if orient == "portrait" else f"COALESCE({alias}.height, 1024) <= COALESCE({alias}.width, 1536)"


def orient_art_row_sql(orient: str, art_alias: str = "o", img_alias: str = "ai") -> str:
    """生成 music_song_art JOIN atelier_images 行的朝向与可用性 SQL 条件片段。"""
    if orient == "portrait":
        return f"({img_alias}.id IS NOT NULL AND {img_alias}.archived_at IS NULL AND {img_alias}.height > {img_alias}.width)"
    return (
        f"(CASE WHEN {art_alias}.atelier_image_id IS NOT NULL "
        f"THEN ({img_alias}.id IS NOT NULL AND {img_alias}.archived_at IS NULL AND COALESCE({img_alias}.height, 1024) <= COALESCE({img_alias}.width, 1536)) "
        f"ELSE ({art_alias}.image IS NOT NULL OR {art_alias}.blob_key IS NOT NULL OR {art_alias}.gallery_media_id IS NOT NULL) END)"
    )


async def annotate_or_filter_pin(
    conn: asyncpg.Connection,
    pin: dict[str, str],
    *,
    orientation: str = "",
) -> dict[str, str] | None:
    """查明 pinned 曲绘真实宽高朝向：未传 orientation 时保持兼容结构；传 orientation 时严格过滤不符朝向并附带 orientation。"""
    orient = normalize_orientation(orientation)
    if not orient:
        return pin
    url = str(pin.get("url") or "")
    img_row = None
    m = re.match(r"^/api/atelier/images/(\d+)/image(?:\?.*)?$", url)
    if m:
        img_row = await conn.fetchrow("SELECT width, height, archived_at FROM atelier_images WHERE id = $1", int(m.group(1)))
        if img_row is None or img_row["archived_at"] is not None:
            return None
    elif pin.get("song_id") and pin.get("variant"):
        img_row = await conn.fetchrow(
            """SELECT ai.width, ai.height, ai.archived_at
                 FROM music_song_art m LEFT JOIN atelier_images ai ON ai.id = m.atelier_image_id
                WHERE m.song_id = $1 AND m.variant = $2 AND m.status = 'ready'""",
            str(pin["song_id"]), str(pin["variant"]),
        )
        if img_row is not None and img_row["archived_at"] is not None:
            return None
    pin_orient = art_orientation(img_row["width"], img_row["height"]) if (img_row is not None and img_row["width"] and img_row["height"]) else "landscape"
    if pin_orient != orient:
        return None
    return {**pin, "orientation": pin_orient}


def _finite_num(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        x = float(val)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def format_audio_profile(row: Any) -> str:
    """将 music_audio_features 声学指标（energy/calm: 0..100, brightness: Hz）与百科标签翻译成直观分镜听感画像。"""
    if not row:
        return ""
    try:
        get_v = (lambda k: row.get(k)) if isinstance(row, dict) else (lambda k: row[k])
        bpm = _finite_num(get_v("bpm"))
        energy = _finite_num(get_v("energy"))
        calm = _finite_num(get_v("calm"))
        brightness = _finite_num(get_v("brightness"))
        raw_genres = get_v("genres")
        raw_moods = get_v("moods")
        genres = [str(g).strip() for g in raw_genres if str(g).strip()] if isinstance(raw_genres, (list, tuple)) else []
        moods = [str(m).strip() for m in raw_moods if str(m).strip()] if isinstance(raw_moods, (list, tuple)) else []
        related = str(get_v("related_work") or "").strip()
    except (KeyError, TypeError, IndexError):
        return ""

    vals_ec = [v for v in (energy, calm) if v is not None]
    if vals_ec and max(vals_ec) <= 1.0 and any(v > 0 for v in vals_ec):
        energy = energy * 100.0 if energy is not None else None
        calm = calm * 100.0 if calm is not None else None

    bits: list[str] = []
    if bpm is not None and 10.0 <= bpm <= 320.0:
        pace = "疾速高燃" if bpm >= 152 else "明快律动" if bpm >= 118 else "中速舒展" if bpm >= 88 else "舒缓慢板"
        bits.append(f"节拍约 {round(bpm)} BPM（{pace}）")
    if energy is not None and calm is not None:
        if calm >= 68.0 and energy <= 38.0:
            bits.append(f"声学质感安静克制（安静度 {round(calm)}/100 · 能量 {round(energy)}/100）")
        elif energy >= 68.0:
            bits.append(f"声学能量充沛有冲击力（能量 {round(energy)}/100）")
        else:
            bits.append(f"声学能量适中（能量 {round(energy)}/100 · 安静度 {round(calm)}/100）")
    elif energy is not None:
        tag = "声学能量充沛有冲击力" if energy >= 68.0 else "声学质感安静克制" if energy <= 35.0 else "声学能量适中"
        bits.append(f"{tag}（能量 {round(energy)}/100）")
    elif calm is not None:
        tag = "声学质感安静克制" if calm >= 68.0 else "声学律动鲜明" if calm <= 32.0 else "声学氛围平和"
        bits.append(f"{tag}（安静度 {round(calm)}/100）")
    if brightness is not None and brightness > 0:
        if brightness <= 1.0:
            tone = "清亮通透" if brightness >= 0.62 else "低沉温润" if brightness <= 0.38 else "冷暖均衡"
        else:
            tone = "清亮通透" if brightness >= 2600.0 else "低沉温润" if brightness <= 1450.0 else "冷暖均衡"
        bits.append(f"音色{tone}")
    if genres:
        bits.append("曲风：" + " / ".join(genres[:5]))
    if moods:
        bits.append("情绪：" + "、".join(moods[:5]))
    if related:
        bits.append(f"关联作品：{related}")
    return "；".join(bits)


async def recent_result_styles(conn: asyncpg.Connection, limit: int = AUTO_STYLE_HISTORY) -> list[str]:
    """按成图时间统计，每张图使用所属版本的画风。"""
    rows = await conn.fetch(
        """SELECT v.params->>'style_key' AS style_key
             FROM atelier_images i
             JOIN atelier_versions v ON v.id=i.version_id
             JOIN atelier_works w ON w.id=v.work_id
            WHERE i.role='result' AND w.author='song_art' AND v.params->>'style_key' = ANY($1::text[])
            ORDER BY i.created_at DESC, i.id DESC LIMIT $2""",
        list(STYLE_CATALOG), limit,
    )
    return [r["style_key"] for r in rows]
