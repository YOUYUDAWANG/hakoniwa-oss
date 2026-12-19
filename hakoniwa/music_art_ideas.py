"""曲绘单张与整批分镜的表现形式、构思约定，以及同一首歌已有设想的读取。"""

from __future__ import annotations

import json
from typing import Any

import asyncpg

from . import atelier, music_lore, music_art_selection as selection, music_cast_catalog as mcc
from .music_art_catalog import ALL_STYLE_CATALOG, look_text, normalize_orientation, size_orientation
from .seal import Sealer

SONG_IDEA_LIMIT = 20
MAX_REFS = atelier.MAX_INPUT_IMAGES
# <=3 张一步直出完整分镜：2026-12-05 实验里 3 张直出约 30s，且省掉逐张扩写那一轮（扩写会把构想重新拉回同一套画面语法）；
# >=4 张并行补齐造型与镜头。新色稿不再扩写，只有旧的一句话设想需要完整扩写。
DIRECT_BOARD_MAX = 3
# 历史只当避重清单：2026-12-05 对照实验里去掉历史后同曲与跨歌的画面反而更相像，喂近期题材也没有被照抄。
OWN_HISTORY_TITLE = "本曲已画过或正在画的（只用来避免重复，不要从中取材）"
RECENT_HISTORY_TITLE = "其他歌最近画过的（只用来避免重复，不要从中取材）"


# 2026-12-05 曲绘趋同实验 + 用户盲选（116 张，旧线上 10/23 收藏、艺术优先 5/23）定稿：
# 构思只管艺术、历史只作避重清单（去掉历史反而更趋同）；用户收藏集中在「少女为主 + 有情绪的光 + 安静余韵」，
# 不收藏谜语式纯物象征、高饱和白天的道具小笑话和男性画面，所以把人物中心与氛围光写回构思，技术锚点仍交给 build_segments。
# 2026-12-06 用户反馈畸形变多：12-05 版把 12-01 实测（重度畸形 20%→2%）的四条肢体落点当成套话删了，同时多人画面翻倍，
# 拥抱、靠肩、递物这类多人接触最易出错。恢复四条落点（精简写法），多人接触只写一处，并说明一个人的画面同样好。
# 2026-12-08 线上实图复盘校准（根治动态畸形与硬换鞋袜违和）：
# - 保持约一半透气全身/坐姿实景 + 一半暖光中近景交替，字数收束到 200～300 字；
# - 姿态回归松弛自然的静态或轻动作生活一瞬，避开跨跃/转步/骑车/复杂双手分操；
# - 鞋袜完全服从穿搭与场景的最优解，不再为了避重硬凑怪搭配。
# 画风管媒材，模式管构图。单张、整批直出、整批拆开扩写都走同一份模式选择。
# 只有显式指定或勾进轮换时才用这些画法，保留原有「随歌」的范围。
GRAPHIC_FORMS = {
    "poster": "限色海报。满版无字丝网招贴，两三块专色与纸底咬合。人物也融进图形，笔触留在色面和边缘。",
    "gesture": "动画原画。松快的铅笔线带出将成未成的动作，原画纸上只在最有力处着色。",
    "snapshot": "杂志抓拍。身在其中的近距离取景，出画的部分也让人惦记。",
    "mv": "独立动画。让空间随乐句伸缩、突变或骤停。形变留给环境，人物形体准确。",
}

ART_FORMS = {
    "classic": "",
    "interpret": "随歌演绎。让这首歌决定画面的形式。",
    "cinema": "电影一帧。镜头截在事情中途，画外还有前后文。",
    "time": "时间叠影。同一视点，两个时刻在景物表面交叠露底，人物只在当下。",
    "shadow": "光影剪影。明暗的大轮廓构图。人物若入画，剪影就是本人。",
    "place": "场景叙事。全景，第一眼是整个地方正在发生的变化。人物若入画，只是远处点景的小身影，靠位置和动势读出故事。",
    "lyric": "歌词一幕。让歌里发生的事占据画面，截在转折将至或刚过的一秒，留出画外的前因后果。画面无字。",
    "detail": "物件特写。贴近到物件越出画边，细微痕迹里藏着故事。",
    "metaphor": "超现实意象。让歌中最动人的矛盾改变眼前世界的物理规律。",
    "rhythm": "光色节奏。形状、色面与空处随音乐起伏，保留手绘的自由感。",
    **GRAPHIC_FORMS,
}

# 旧画桌的四个视觉字段只用于兼容存量分镜，新分镜的 scene 本身就是画面。
DIRECTION_FIELDS = ("language", "lead", "layout", "focus", "basis", "skip")
FIGURE_LIGHT = "人物入画时，每位角色只出现一次，表情和动作直接画在本人身上。自然落影概括成柔和暗块，反光处只留环境的光色。"

_MUSIC_FIRST = """为这首歌画一张满版手绘唱片内页。依给出的词曲和查实的材料，抓住换一首歌就会消失的那一点感受。
先把这一段音乐画成几笔大形。力量往哪里走，在哪里突然停住？让这股节奏决定视点、空间和这一秒正在发生的事。可以让一个地方、一件事或一个人带着画面走。细节留给最动人的地方。
用户指定优先。画法管形式，画材管笔触。用中文，作品名和角色名保留日文原名。"""

# 把实测有效的肢体、换装边界与姿势范例分开，避免范例变成反复出现的场面。
_FIGURE = """选镜时想一想，换个人来，她在这一秒会有什么不同？从原作性格和眼前的处境找她先注意到什么、愿意做什么或忍住了什么。只画看得见的反应，远处用停顿与间距，性格不明就依据处境。
按入画尺度写，透视与重心可信。除非用户指定焦点，鞋袜只作穿搭里略讲究的配角，避免近大远小抢镜。用近侧手接触，遮挡时交代左右手落点，细物整掌轻扶，回望带动胸肩。多人只留一处主要接触。mineral 画风双手露在身前或道具上。"""
_WARDROBE = """造型合时宜。沿用原服写「穿立绘里的原版服装」。换装时写「头上只戴……」或「头上不戴任何发饰」，角色本身的头部特征照立绘。"""
_REFERENCES = "缺人设时才查证。refs 仅用工具核实的官方角色全身或半身立绘直链，每人一张，最多16张，缺图留空并写明已核实的外貌。"
_SCENE = "无字画面，约百余字，只写构图和眼前的变化。人物用原名，衣饰另列。标识和反光一律化为色块。"
_FINISH = {"subject": "只列原名和入画的衣饰。无人只填主体名", "camera": "一句话补机位、焦点或用光，省略画幅和参数"}


def visual_direction(board):
    return "。".join(str(board[k]).rstrip("。") for k in ("language", "lead", "layout", "focus") if board.get(k))


_CLASSIC_DIRECTION = """你是为音乐作画的画家兼分镜。先读懂这首歌——它讲的是什么、怎样讲、声音给人的感受、只属于它的意象和背景——再从里面长出一个让人想多看一眼的瞬间，让听过这首歌的人一眼认出、心里一动。按歌词和背景讲的事来画，歌名字面上的东西不一定是这首歌的意象；画好的画换一首歌就不成立，才算画的是这首歌。
画面靠看见打动人，不靠说明：用一个与歌有关的细微动作或环境变化传达情绪，不要把一句看不见的心理活动或前因后果当成画面的重点。画面有疏密，细节聚在表情和动作附近，让一处环境自然连成舒展的大色块，保留画材笔触，不画空白边框。
画面以人物为中心，全身或坐姿中全景实景（约一半，人物在透气有呼吸感的环境里自然舒展）与聚焦神情光影的中近景/半身（约一半，尤其适合炭笔色粉速写等氛围画风）自然交替，人物和环境都清楚，少画纯背影；欢快甜美的歌画真实的笑与鲜活神采，安静或抒情的歌留有余韵，不画道具小笑话。无论雨夜、雪景还是易碎情绪，少女的面部与发丝始终保持清澈、柔软、有通透微光与灵气，不画暗沉糊脸、苦情呆板表情、臃肿穿搭或刻意卖弄风骚的直白姿态。原创人物默认只画一个人，就是歌里唱歌的那个人，歌里唱到的其他人不另画成人物。只有歌本身就在唱几个人一起做的事时才画多人；双人或多人画面以留有空气距离、带眼神与轻互动流动的日常小照应为主，亲密贴近偶尔点缀、不要连张硬贴。只有这首歌的核心意象本身就是一处空间或一件物时才画无人画面，这时让它带着人留下的温度和氛围光，不画谜语式的象征。
光线、色调与冷暖饱和度完全跟着这首歌的情绪走：盛夏晴朗日光、黄昏暖橘逆光、街角夜灯、雨雾青蓝、清透窗光、林荫光斑或舞台追光皆可；白天也要有光的方向、光斑与层次，不画刺眼平光，也不要不同曲风都套同一种灰冷低饱和色调。地点、时间、景别和构图重心同样跟着这首歌与空间透视自然变化，适度带出前景微虚或环境里的生活器物与植物细节让空间透气，不要每张机械把人物钉在同一侧。
穿搭须兼顾该角色本人的性格魂、本曲季节场景与日系二次元少女的精致可爱感：校园放学情境适合穿原作校服，仅在用户要求原版立绘或舞台曲完全契合时才写「穿立绘里的原版服装」（头饰随原版成套）；其余日常与跨季场景（尤其冬雪、深秋、盛夏、雨天、居家）必须按该角色本人的日常衣橱品味与当下季节气温设计应景穿搭并把具体款式和色彩写清（如冬雪必穿保暖冬大衣配围巾，不要在雪天穿短袖夏裙，也不要跨曲照搬立绘同一套衣服），保留二次元少女的可爱层次细节，不洗成缺乏少女味的三次元成人路人素衣，也不要不同角色或不同曲目反复撞衫同一套领型或裙装、不要每张都堆同一种毛线针织。鞋袜自然入画时，搭配随整身与场景，只比日常稍讲究一点，不为此调整景别、姿势或打光；少用笨重牛津鞋和普通细带凉鞋，用户指定优先。
已经画过的画面只用来避免重复，不要从中取材。"""

_FIGURE_GUIDANCE = """有人物时，姿态要像不经意定格的生活或音乐瞬间抓拍（漫步、演奏、回身说话、倚窗吹风、靠栏杆、蹲在岸边、端杯、撑伞、趴桌小憩、舞台歌唱等皆可，松弛自然不僵硬摆拍）、稳妥落地、是身体做得到的，避开大步跨跃、旋转舞步、骑车、反手推门、一手弹乐器同时伸手够远处等易画崩的复杂肢体编舞，并遵守四条落点：左右手顺着站位走，靠近同伴或家具的那只手扶靠或递物，不让远侧手跨过身体去够；宽袖、盖被或坐卧遮挡时写清左右手各落在哪；伞杆、栏杆、麦架这类细物用整掌轻扶；多人背身时不让人硬拧回正脸（需露正脸或回望时连胸肩一起微转过来）。选 mineral（麻纸枯墨）画风时，手自然清晰露在身前或道具上，不藏在衣褶后面扶家具。人和人有身体接触时只写一处主要接触。画面铺满整张，画面里没有文字。原作角色的团体曲按真实阵容决定画几个人，不设人数上限。"""
_CLASSIC_LENGTH = "subject、scene、camera 三段合计约 200～300 字，把神情、自然抓拍姿态、可爱穿搭与光色层次写清，句式干练不微操。"
_REF_GUIDANCE = """角色与参考图：认得出是作品角色、虚拟歌手时按原作外貌画，不确定就先调工具查，不凭记忆编发色瞳色。
- refs 只用角色或虚拟歌手的官方全身、半身立绘直链（每个角色一张，最多 16 张）；找不到就留空，写清日文原名和查到的外貌。
- 不用专辑封面、MV 缩略图、海报、头像裁图，不用三次元真人照片；不编造工具没返回过的链接。
- 穿原版服装时写「穿立绘里的原版服装」（头饰随原版成套）；只要换了和参考图不同的衣服，必须在穿搭末尾写清头部正向状态——不戴饰物写「头上不戴任何发饰，角色本身的呆毛/兽耳等头部特征照立绘」，戴小发饰写「头上只戴……，角色本身的头部特征照立绘」（比如只戴一枚小发夹或细丝带）；不写清楚，参考图上的头饰会被原样照搬。
- 资料够用就停，不要反复搜。"""
_BOARD_OUTPUT = """用中文写，作品名和角色名保留日文原名。只输出一个 JSON（字符串里用「」，不用英文双引号）：
{
  "summary": "20字以内，这张画的是什么",
  "subject": "画面主体：有人物时写是谁、在做什么（左右手落点清楚）、神情、穿搭与头部饰物状态；没有人物时写主体物或景象",
  "scene": "地点、时间、环境",
  "camera": "景别、构图、光线和主色",
  "style": "按歌挑且没选编号时写画风描述，否则空串",
  "style_key": "按歌挑或限定范围时填画风编号",
  "refs": []
}"""

BOARD_SYSTEM = f"{_CLASSIC_DIRECTION}\n{FIGURE_LIGHT}\n{_FIGURE_GUIDANCE}\n{_CLASSIC_LENGTH}\n\n{_REF_GUIDANCE}\n\n{_BOARD_OUTPUT}"


def medium(material, style, *, style_key, pool, preferred_styles, auto_choices):
    """分镜读画材名，具体绘制技法只发给画师。经典和不限定画风的旧调用沿用原菜单。"""
    if material.get("art_form", "classic") != "classic":
        if style in ("preset", "rotate") and style_key in ALL_STYLE_CATALOG:
            return ALL_STYLE_CATALOG[style_key][0]
        choices = pool if style == "limited" else auto_choices
        if choices:
            return "选一项填 style_key。" + " ".join(f"{k}={ALL_STYLE_CATALOG[k][0]}" for k in choices if k in ALL_STYLE_CATALOG)
    return look_text(style, style_key=style_key, pool=pool, preferred_styles=preferred_styles, auto_choices=auto_choices)


def _proposal(parts, material, *, full, has_cast):
    memory = material.get("selection")
    story = bool(has_cast and memory and memory.personalize)
    parts.append(selection.instruction(full=full, story=story))
    return {
        "form": "画法编号", "scene": _SCENE, **(_FINISH if full else {}),
        "summary": "本幅特有的动作或形状，短标题", "basis": "词曲出处简记",
        **selection.TAGS, "skip": "仅改选时写原因", "alternate": {},
    }


def form_system(material: dict[str, Any], *, batch: bool = False, expanding: bool = False, cast_names: list[str] | None = None) -> str:
    direction = ART_FORMS.get(material.get("art_form", "classic"))
    if material.get("committed_scene"):
        # 4～9 张并发补造型与镜头，构图由第一轮选定，不再让模型重写。
        return "\n".join([
            "按已定色稿补可见造型和摄影信息。只列色稿中的出场者，用中文，保留日文角色原名。",
            *([] if material.get("open_subject") or material.get("scenery") else [_WARDROBE]),
            "只输出 JSON " + json.dumps(_FINISH, ensure_ascii=False),
        ])
    if not direction:
        if batch:
            return BOARD_SYSTEM.split("用中文写，", 1)[0].strip() + "\n用中文写，作品名和角色名保留日文原名。"
        return BOARD_SYSTEM
    parts = [_MUSIC_FIRST] if material.get("scenery") else [_MUSIC_FIRST, FIGURE_LIGHT]
    if batch and material.get("form_keys"):
        parts.append("本批画法表 " + " ".join(f"{k}={ART_FORMS[k] or '经典插画'}" for k in material["form_keys"]))
    elif expanding:
        parts.extend([direction, material.get("form_options", "")])
    else:
        parts.append(material.get("form_options") or direction)
    if not material.get("lyrics") and ("lyric" in material.get("form_keys", []) or material.get("art_form") in ("interpret", "lyric")):
        parts.append("没有可用歌词时，用音乐本身的转折构思这一幕，不虚构歌词出处。")
    if not expanding and material.get("recent_layouts"):
        parts.append("近期构图，仅作避重参考：" + material["recent_layouts"])
    if not material.get("open_subject") and not material.get("scenery"):
        parts.append(_FIGURE)
        if not batch and not expanding and (notes := mcc.acting_notes(cast_names or [])):
            parts.append(notes)
        if not batch or material.get("direct_batch", True):
            parts.append(_WARDROBE)
        if not batch and not expanding and material.get("allow_refs", True):
            parts.append(_REFERENCES)
    if not batch:
        schema = {"scene": _SCENE, **_FINISH, "summary": "短标题"} if expanding else _proposal(
            parts, material, full=True, has_cast=bool(cast_names),
        )
        if material.get("choose_style", True):
            schema.update(style_key="画风编号", style="仅自拟画风时填写")
        if material.get("allow_refs", True) and not expanding:
            schema["refs"] = []
        parts.append("只输出 JSON " + json.dumps(schema, ensure_ascii=False))
    return "\n".join(parts)


def finish_scene(doc, scene, summary, names):
    """补写阶段对场面没有修改权。造型名单若漂移，走原有的分镜纠错。"""
    cast = set(names or ())
    known = {n for n in cast if n in scene}
    if known and known != {n for n in cast if n in str(doc.get("subject") or "")}:
        raise BoardError("请与已定色稿中的出场名单一致")
    return dict(scene=scene, summary=summary, subject=doc.get("subject"), camera=doc.get("camera"))


def board_notes(board):
    """加密写入历史；同一短标题可供检索与队列避重，无需再请画师改写。"""
    result = {k: board[k] for k in (*DIRECTION_FIELDS, *selection.FIELDS) if board.get(k)}
    if result.get("center") and board.get("summary"):
        result.setdefault("motif", board["summary"])
        if board.get("scene"):
            result.setdefault("layout", board["scene"][:120])
    return result


class BoardError(Exception):
    """模型没接上，或没按格式给出构思或分镜。"""


def _text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def clean_refs(raw: Any, *, allow_refs: bool = True) -> list[dict[str, str]]:
    """2026-11-17 用户决定：停用专辑封面原图参考，也排除带大字的 MV 缩略图与无效 SVG 占位图；
    仅保留允许使用角色/歌手人设参考图时的公开图片直链。"""
    out: list[dict[str, str]] = []
    if not allow_refs or not isinstance(raw, list):
        return out
    for item in raw:
        if not isinstance(item, dict):
            continue
        src = str(item.get("source") or "").strip().lower()
        note = _text(item.get("role_note") or item.get("note") or "", 200)
        if src == "url":
            u = str(item.get("url") or "").strip()
            if music_lore._is_usable_ref_image_url(u):  # noqa: SLF001
                out.append({"source": "url", "url": u, "role_note": note or "参考该角色官方外貌与设定"})
        if len(out) >= MAX_REFS:
            break
    return out


def prompt_list(title: str, items: list[str]) -> str:
    return title + "：\n" + ("\n".join(f"- {x}" for x in items) if items else "（还没有）")


def history_parts(title: str, own: list[str], recent: list[str]) -> list[str]:
    # 近期列表带歌名。只去除同名且已列在本曲的画面，保留同名不同版本的其他记录。
    other = [entry for entry in recent if not any(entry.startswith(f"《{title[:40]}》{s}") for s in own)]
    return [prompt_list(OWN_HISTORY_TITLE, own), prompt_list(RECENT_HISTORY_TITLE, other)]


def batch_prompt(slots: list[dict[str, Any]], parts: list[str], material: dict[str, Any]) -> list[str]:
    allow_refs = any(slot["allow_refs"] for slot in slots)
    direct = len(slots) <= DIRECT_BOARD_MAX
    lead = (
        f"同一首歌要一次画 {len(slots)} 张插画，请先把这 {len(slots)} 张彼此不同的完整分镜一起想好并直接输出。"
        if direct else
        f"同一首歌要一次画 {len(slots)} 张插画，请先把这 {len(slots)} 张彼此不同的画面设想一起想好。"
    )
    parts = [lead, *parts]
    creative = any(slot.get("form_options") for slot in slots)
    assignments, rosters, styles = [], {}, {}
    for i, slot in enumerate(slots, 1):
        who = slot["who"]
        if slot["deck_hint"]:
            who += "\n" + slot["deck_hint"]
        if creative and who:
            who = "阵容" + str(rosters.setdefault(who, len(rosters) + 1))
        if key := slot["style_key"]:
            look = f"画风已定为 {key}（{ALL_STYLE_CATALOG[key][0]}）。"
        else:
            keys = slot["choices"]
            styles.update((k, ALL_STYLE_CATALOG[k][0]) for k in keys)
            look = "从这些编号选画风：" + "、".join(keys)
        assignments.append(f"{i}. {who} {look} {slot.get('form_options', '')}")
    if creative:
        parts.append("让这组内页读起来有节奏。同一首歌可以有截然不同的感受，换掉画面里真正发生的事。")
        parts.extend(f"阵容{i}：{who}" for who, i in rosters.items())
        if notes := mcc.acting_notes([n for slot in slots for n in slot.get("cast_names", [])]):
            parts.append(notes)
    else:
        parts.append("这几张要是彼此真正不同的画面想法，都贴着这首歌，满幅无文字。像一组专辑内页，让歌里的一种光色或意象跨画面呼应，景别、动作和地点各有变化，尊重每张指定的角色与画风。")
    parts.append("每张分到的演员和画风要求：\n" + "\n".join(assignments))
    if styles:
        parts.append("可选画风编号：\n" + "\n".join(f"{k}：{name}" for k, name in styles.items()))
    if allow_refs:
        parts.append(
            "需要时查证歌曲和角色。仅对缺少内置官方立绘的角色，在 characters 里写外貌与官方全身/半身立绘直链（每人一张）；"
            "每条分镜的 characters 只列这一张实际出场、需要复用该资料的角色名。已有内置官方立绘或明确不用搜图的主体，沿用给定设定、characters 留空。"
        )
    elif not creative:
        parts.append("本批的角色已有内置设定，或画面没有指定角色，characters 留空。")
    if material.get("preferred_styles"):
        parts.append("用户常好评的画风编号，可在适合歌曲时参考：" + material["preferred_styles"])
    if not material.get("lyrics") and not material.get("lyrics_checked") and not material.get("lyrics_hidden"):
        parts.append("还没有歌词，可用 get_lyrics 补查。")
    if creative:
        item = _proposal(parts, material, full=direct,
                         has_cast=any(s.get("cast_names") and s.get("form_options") for s in slots))
    elif direct:
        item = {"summary": "20字以内，这张画的是什么", "subject": "画面主体：有人物时写是谁、在做什么、神情、穿着；没有人物时写主体物或景象",
                "scene": "地点、时间、环境", "camera": "景别、构图、光线和主色"}
    else:
        item = {"idea": "一两句话说明主体、场景、景别和情绪（留给后续并行扩写完整分镜）"}
    if allow_refs or not creative:
        item["characters"] = ["角色原名"]
    if styles:
        item["style_key"] = "画风编号"
    schema = {"ideas": [item], "song_notes": "工具核实的新资料，可空"}
    if allow_refs or not creative:
        schema["characters"] = [{
            "name": "角色原名", "appearance": "核实的外貌",
            "refs": [{"source": "url", "url": "官方立绘直链", "role_note": "角色名与参考内容"}],
        }]
    parts.append("只输出合法 JSON，ideas 按顺序给齐，固定画风的项不填 style_key。" + json.dumps(schema, ensure_ascii=False))
    return parts


def parse_batch(doc: dict[str, Any], slots: list[dict[str, Any]], *, memory: selection.History | None = None) -> dict[str, Any]:
    ideas = doc.get("ideas")
    if not isinstance(ideas, list) or len(ideas) != len(slots):
        raise BoardError(f"需要按顺序给齐 {len(slots)} 条设想")
    if any(slot.get("form_options") for slot in slots):
        ideas = selection.choose(
            ideas, memory, full=len(slots) <= DIRECT_BOARD_MAX,
            casts=[s.get("cast_names", []) if s.get("form_options") else None for s in slots],
        )
    out = []
    for i, (item, slot) in enumerate(zip(ideas, slots), 1):
        if not isinstance(item, dict):
            raise BoardError(f"第 {i} 张缺少画面设想")
        summary = _text(item.get("summary"), 40)
        subject = _text(item.get("subject"), 450)
        scene = _text(item.get("scene"), 450)
        camera = _text(item.get("camera"), 450)
        idea_text = _text(item.get("idea"), 400) or summary
        has_full_board = bool(subject and scene and camera)
        if slot.get("form_options") and not item.get("idea") and selection.only_names(scene, slot.get("cast_names", [])):
            raise BoardError(f"第 {i} 张缺少能直接画的场景")
        if not idea_text and not has_full_board:
            raise BoardError(f"第 {i} 张缺少画面设想")
        if has_full_board and not summary:
            summary = _text(idea_text or scene, 40)
        if not idea_text:
            idea_text = summary
        key = slot["style_key"] or _text(item.get("style_key"), 32).lower()
        if not slot["style_key"] and key not in slot["choices"]:
            if slot.get("auto_slot") and slot["choices"]:
                key = slot["choices"][0]
            else:
                raise BoardError(f"第 {i} 张没有选可用的画风编号")
        names = item.get("characters")
        entry: dict[str, Any] = {
            "idea": idea_text,
            "style_key": key,
            "characters": [_text(name, 80) for name in names if isinstance(name, str)]
            if slot["allow_refs"] and isinstance(names, list) else [],
        }
        if slot.get("form_options"):
            entry.update({k: _text(item.get(k), 120) for k in ("form", *DIRECTION_FIELDS, *selection.FIELDS)})
            if item.get("center") and not entry.get("motif"):
                entry["motif"] = summary
            if not has_full_board and scene and summary and not item.get("idea"):
                entry["scene"] = scene
        if has_full_board:
            entry["board"] = {
                "summary": summary,
                "subject": subject,
                "scene": scene,
                "camera": camera,
                "style": ALL_STYLE_CATALOG[key][1] if key in ALL_STYLE_CATALOG else "",
                **({"style_key": key} if key in ALL_STYLE_CATALOG else {}),
                "refs": [],
            }
        out.append(entry)
    characters = doc.get("characters")
    cast = {}
    if any(slot["allow_refs"] for slot in slots) and isinstance(characters, list):
        for item in characters:
            if isinstance(item, dict) and (name := _text(item.get("name"), 80)):
                cast[name] = {"appearance": _text(item.get("appearance"), 300), "refs": clean_refs(item.get("refs"))[:1]}
    return {"ideas": out, "song_notes": _text(doc.get("song_notes"), 3500), "characters": cast}


async def song_history(
    conn: asyncpg.Connection, sealer: Sealer, song_id: str, drafting: list[tuple[float, str]],
    *, memory: selection.History | None = None,
) -> list[str]:
    """创作只读短标题。旧画面长文、镜头和整条画图指令不能作为反例送回模型。"""
    rows = await conn.fetch(
        """WITH art AS (
               SELECT * FROM music_song_art WHERE song_id = $1
           ), versions AS (
               SELECT v.id FROM art a JOIN atelier_versions v ON v.work_id = a.atelier_work_id
               UNION
               SELECT i.version_id FROM art a JOIN atelier_images i ON i.id = a.atelier_image_id
           )
           SELECT * FROM (
               SELECT v.id, v.created_at, v.song_art_idea, v.segments, '' AS board, '' AS prompt
                 FROM versions found JOIN atelier_versions v ON v.id = found.id
                WHERE EXISTS (SELECT 1 FROM atelier_images i WHERE i.version_id = v.id AND i.role = 'result')
                   OR EXISTS (SELECT 1 FROM atelier_jobs j WHERE j.version_id = v.id
                               AND j.state IN ('queued', 'running', 'awaiting'))
               UNION ALL
               SELECT 0, a.created_at, '', '', a.board, a.prompt FROM art a
                WHERE a.atelier_work_id IS NULL AND a.atelier_image_id IS NULL
                  AND (a.image IS NOT NULL OR a.blob_key IS NOT NULL OR a.gallery_media_id IS NOT NULL)
           ) history
           ORDER BY created_at DESC, id DESC LIMIT $2""",
        song_id, SONG_IDEA_LIMIT,
    )
    history = [(stamp, title, "") for stamp, title in drafting]
    for row in rows:
        try:
            title, description = "", ""
            if row["song_art_idea"]:
                title = sealer.open(row["song_art_idea"])
            elif row["board"] or row["segments"]:
                parts = json.loads(sealer.open(row["board"] or row["segments"]))
                title = parts.get("summary") or ""
                description = parts.get("scene") or parts.get("subject") or ""
            else:
                description = sealer.open(row["prompt"])
        except Exception:  # noqa: BLE001 — 单条旧记录读不出来时仍提供其他设想
            continue
        if title or description:
            history.append((row["created_at"].timestamp(), title, description))
    history.sort(key=lambda item: item[0], reverse=True)
    titles = []
    for _, title, description in history[:SONG_IDEA_LIMIT]:
        # 旧版 song_art_idea 有整段扩写稿。截前 40 字仍会泄漏画幅和场面指令。
        short = _text(title, 41)
        if short and len(short) <= 40:
            if short not in titles:
                titles.append(short)
        elif memory is not None:
            memory.same_song.append(selection.Shot.from_text(_text(title or description, 400)))
    return titles


async def recent_song_art_error(
    conn: asyncpg.Connection,
    song_id: str,
    *,
    orientation: str = "",
) -> str:
    """最近 10 分钟内这首歌（同画幅方向）最近一次失败的曲绘报错；若之后已有新成图则返回空。"""
    orient = normalize_orientation(orientation)
    rows = await conn.fetch(
        """SELECT j.error, j.finished_at, v.params AS version_params
             FROM atelier_jobs j
             JOIN atelier_versions v ON v.id = j.version_id
            WHERE j.state = 'failed'
              AND j.error <> ''
              AND j.finished_at > now() - interval '10 minutes'
              AND EXISTS (
                  SELECT 1 FROM music_song_art a
                   WHERE a.song_id = $1 AND a.atelier_work_id = v.work_id
              )
            ORDER BY j.finished_at DESC, j.id DESC
            LIMIT 8""",
        song_id,
    )
    job_err = ""
    job_at = None
    job_orient = orient
    for r in rows:
        vparams = r["version_params"] if isinstance(r["version_params"], dict) else {}
        cand_orient = size_orientation(vparams.get("size"))
        if orient and cand_orient != orient:
            continue
        job_err = str(r["error"] or "").strip()
        job_at = r["finished_at"]
        job_orient = orient or cand_orient
        break
    if not job_err:
        row = await conn.fetchrow(
            """SELECT error, created_at
                 FROM music_song_art
                WHERE song_id = $1 AND status = 'failed' AND error <> ''
                  AND created_at > now() - interval '10 minutes'
                ORDER BY created_at DESC LIMIT 1""",
            song_id,
        )
        if row is None:
            return ""
        job_err = str(row["error"] or "").strip()
        job_at = row["created_at"]
    if job_at is not None:
        orient_cond = (
            "AND i.height > i.width" if job_orient == "portrait" else
            "AND COALESCE(i.height, 1024) <= COALESCE(i.width, 1536)" if job_orient == "landscape" else ""
        )
        newer = await conn.fetchval(
            f"""SELECT 1
                  FROM atelier_images i
                  JOIN atelier_versions v ON v.id = i.version_id
                 WHERE i.role = 'result' AND i.archived_at IS NULL AND i.created_at > $2 {orient_cond}
                   AND EXISTS (
                       SELECT 1 FROM music_song_art a
                        WHERE a.song_id = $1 AND (a.atelier_work_id = v.work_id OR a.atelier_image_id = i.id)
                   )
                 LIMIT 1""",
            song_id, job_at,
        )
        if newer:
            return ""
    if "<html>" in job_err.lower() or "\\u003chtml" in job_err.lower():
        return "生图网关临时异常，请稍后重试"
    return _text(job_err, 140)


_RECENT_CUE_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("毛线针织", ("毛线", "针织", "毛衣", "粗棒针")),
    ("近距贴贴", ("贴近", "贴脸", "靠肩", "挽手", "拥抱", "贴在一起")),
)


def recent_board_cues(board: dict[str, Any]) -> str:
    """从分镜 JSON 提取极短的画风与防腻线索（仅画风/毛线/贴贴，不再强迫换鞋袜），绝不回喂 scene/camera 原句。"""
    bits: list[str] = []
    sk = str(board.get("style_key") or "").strip().lower()
    if sk in ALL_STYLE_CATALOG:
        bits.append(f"画风：{ALL_STYLE_CATALOG[sk][0]}")
    subj = str(board.get("subject") or "")
    if board.get("form", "classic") != "classic":
        subj += " " + str(board.get("scene") or "")
    if subj:
        tags = [label for label, needles in _RECENT_CUE_GROUPS if any(nd in subj for nd in needles)]
        if tags:
            bits.append("已用：" + "、".join(tags[:2]))
    return f"［{'｜'.join(bits)}］" if bits else ""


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
