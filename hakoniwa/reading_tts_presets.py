"""箱庭听书内置精品音色表（57 款实测核验 Fish Audio + 8 款微软极稳）与多角色智能选声。"""

from __future__ import annotations

import hashlib
import re
import unicodedata
import zlib
from typing import Any, Callable

EDGE_TTS_MODEL = "edge-neural"
IRODORI_TTS_MODEL = "irodori-v5"

# (id, name, lang, category, gender, archetype, description)
_FISH_ROWS: tuple[tuple[str, str, str, str, str, str, str], ...] = (
    ("", "Fish 默认声线", "auto", "default", "neutral", "narrator", "不指定音色 ID，由模型自动匹配声线"),
    ("ccdb58867c584a329a38a7bf44243b73", "伊地知虹夏", "ja", "anime", "female", "female_lively", "孤独摇滚 · 元气温暖日语少女音"),
    ("6b6dff0862d1454f84f99147e3475f79", "後藤ひとり (波奇)", "ja", "anime", "female", "female_young", "孤独摇滚 · 轻柔怯生生的粉色吉他少女音"),
    ("93ce6c71c6194044b98d3cc72340d0bb", "喜多郁代", "ja", "anime", "female", "female_lively", "孤独摇滚 · 明亮清脆的阳光主唱少女音"),
    ("5a7a3dec0d9c415db57e9a7ce2ecee51", "芙莉莲 (フリーレン)", "ja", "anime", "female", "female_calm", "淡然沉静精灵感日语女声，长文极耐听"),
    ("5fcac466aff940f2a15608e5f711e7a8", "菲伦 (フェルン)", "ja", "anime", "female", "female_calm", "葬送的芙莉莲 · 端庄克制的礼貌女声"),
    ("fb8007507aee4f568cba0fc10c8faa7d", "早見沙織", "ja", "anime", "female", "female_gentle", "清透温润声优声线，文艺叙事与女主绝配"),
    ("9d6c4f3cc3c4447daf14b44d521f4fd9", "月見ヤチヨ (超辉夜姬)", "ja", "anime", "female", "female_lively", "超辉夜姬 · 早见沙织清亮灵动声线"),
    ("32ae408651164b5fa23edb5f585cd3da", "花澤香菜", "ja", "anime", "female", "female_gentle", "柔和甜润的经典声优女声，长听轻松"),
    ("1073daa4bcb44ca38d9e656fb7c7e0e3", "薇尔莉特 (Violet)", "ja", "anime", "female", "female_calm", "紫罗兰永恒花园 · 沉静克制的书信朗读感"),
    ("37aeb9c533b5420ca5d3261633c7fb10", "香風智乃 (チノ)", "ja", "anime", "female", "female_young", "点兔 · 轻柔安静的小女孩声线"),
    ("c4974128a82e4a488c213014754ecd11", "井ノ上たきな", "ja", "anime", "female", "female_cool", "莉可丽丝 · 清冷利落的少女声线"),
    ("1166f92a08984751be3141c02fa694a8", "天童アリス", "ja", "anime", "female", "female_lively", "蔚蓝档案 · 清亮可爱元气少女音"),
    ("b9b76d45a2934d03a054234cd0128ae4", "聖園ミカ", "ja", "anime", "female", "female_gentle", "蔚蓝档案 · 轻软带气声的甜美少女音"),
    ("43882917c81846d7a7c180af0ca617d4", "アロナ", "ja", "anime", "female", "female_young", "蔚蓝档案 · 俏皮活泼的助手少女音"),
    ("0ca0eccd5186452b8fcae005d2fad8a6", "杜野凛世", "ja", "anime", "female", "female_calm", "闪耀色彩 · 古典雅致的大和抚子声线"),
    ("5379e4a6a06e4ddebfb534b7008624cf", "樋口円香", "ja", "anime", "female", "female_cool", "闪耀色彩 · 冷静自然、不甜腻的少女音"),
    ("44e631ff693443a0b7fc97c3b7a9fffa", "宵崎奏", "ja", "anime", "female", "female_calm", "25時 · 轻缓安静的深夜透明声线"),
    ("202a2e1f7aaa4422ac7ea259bc195816", "暁山瑞希", "ja", "anime", "female", "female_lively", "25時 · 明快灵动、情绪鲜活的少女音"),
    ("4bd087e7d27043fb8757575594779dfa", "長﨑そよ (日配)", "ja", "anime", "female", "female_gentle", "MyGO · 柔和优雅的温婉大小姐声线"),
    ("c980231d66b34d178ddd4e526f0c3549", "豊川祥子 (日配)", "ja", "anime", "female", "female_cool", "Ave Mujica · 凛然果决的大小姐声线"),
    ("63968837b9ea45c2a3dd0d44af51c09b", "井芹仁菜 (日配)", "ja", "anime", "female", "female_lively", "GBC · 率真鲜活、有情绪张力的少女音"),
    ("c2598fac864e4412acd58f8e64cf2620", "椎名真昼", "ja", "anime", "female", "female_gentle", "邻家天使 · 澄澈温柔的日常女声"),
    ("dbb7d501cb154cf19287437e05326de4", "平沢唯", "ja", "anime", "female", "female_lively", "轻音少女 · 松弛可爱的元气日常少女音"),
    ("dc553a4c656843bf849b03be6f9b52e2", "中野梓", "ja", "anime", "female", "female_young", "轻音少女 · 清脆认真的学妹少女音"),
    ("d1a1a920956c40c0bac4ef6a92c92a20", "东海帝王 (Tokai Teio)", "ja", "anime", "female", "female_lively", "赛马娘 · 清亮活泼元气少女音"),
    ("0c7771ca5910484e8a4933068017fcee", "蕾姆 (レム)", "ja", "anime", "female", "female_gentle", "Re:0 · 温柔轻柔日语少女音"),
    ("3ae335faf7b4498993d63ad9185ea6db", "星街すいせい", "ja", "anime", "female", "female_cool", "清亮明快带英气的偶像女声"),
    ("0089dce5fefb4c6ba9b9f2f0debe1ddc", "落ち着いた女性", "ja", "narration", "female", "narrator", "温润沉静的日语文学朗读女声，长听极稳"),
    ("5da7f24e9e274f91b2b677669c818ce9", "しおり Shiori", "ja", "narration", "female", "female_gentle", "柔和放松的日常治愈朗读女声"),
    ("de56b131b471497ba561293cead2ddea", "おっとり女性", "ja", "narration", "female", "female_gentle", "温软亲切、节奏舒缓的日语女声"),
    ("bf3da65f433a45759b4e07d56fee41fd", "つむぎ", "ja", "narration", "female", "female_young", "自然通透的 17 岁 JK 感女声，不夹不腻"),
    ("297a6fd278df47c3b9da9bfdf55ac89a", "さとる Satoru", "ja", "narration", "male", "male_young", "清爽沉静的日语青年男声，适合旁白或男主"),
    ("45c5d3723c9c42f598e4776dcfd5f02d", "落ち着いた男性", "ja", "supporting", "male", "male_calm", "知性稳重的成年日语男声"),
    ("d738c70d206149e69f8e3b6fc8af9d96", "じん Jin", "ja", "supporting", "male", "male_mature", "温厚亲切的中年男声，适合店长/前辈/大叔"),
    ("c3f03b898d1948ff96872bc324687b93", "朗読おじさん", "ja", "supporting", "male", "male_mature", "沉静老练的故事大叔声线"),
    ("6b3310e2778747ccbd831bd511ad9824", "津田健次郎", "ja", "supporting", "male", "male_deep", "低沉富有磁性的成熟日语男声"),
    ("2ba82b7fce4e46aebabba64225a5c7e6", "中村悠一", "ja", "supporting", "male", "male_calm", "从容稳健的经典男主声优声线"),
    ("827be896a6954a8199ce4b2baad6af36", "五条悟", "ja", "supporting", "male", "male_young", "慵懒磁性的二次元日语男声"),
    ("ed3a1c523b524870a85a5a76cb1e0c3d", "10代元気少年", "ja", "supporting", "male", "male_teen", "清爽活泼的日语少年角色声线"),
    ("181b18271bb744088eadc12be37ab637", "达妮娅 · 娅娅", "zh", "anime", "female", "female_gentle", "鸣潮 · 甜润温柔带神秘感的少女音"),
    ("80a90b9484c84d388151045c8feac19e", "西格莉卡 · 粑粑柑", "zh", "anime", "female", "female_lively", "鸣潮 · 灿烂元气活泼少女音"),
    ("e488ebeadd83496b97a3cd472dcd04ab", "天童爱丽丝 (中配)", "zh", "anime", "female", "female_young", "蔚蓝档案 · 清脆可爱的中文少女音"),
    ("f4aef0e2531b44bb84b22eff166b90b8", "小鸟游星野", "zh", "anime", "female", "female_calm", "蔚蓝档案 · 轻软慵懒的治愈中文少女音"),
    ("c5c17c9709384ba9a4b294662a2af0b1", "千早爱音", "zh", "anime", "female", "female_lively", "MyGO · 灵动自然的中文二次元少女音"),
    ("b4f70fdef5f943c2bf43db00e80ad680", "高松灯", "zh", "anime", "female", "female_young", "MyGO · 纤细真挚的中文二次元少女音"),
    ("adf4c48fa2e944ec8c8c743b4aa2e003", "长崎素世", "zh", "anime", "female", "female_gentle", "MyGO · 温婉柔和的中文女声"),
    ("8ce20e146c9545619e5f6f4c95564a2d", "丰川祥子", "zh", "anime", "female", "female_cool", "Ave Mujica · 清晰明快的大小姐中文女声"),
    ("4ca68a299cb24ae599dbb828dc31a73c", "井芹仁菜", "zh", "anime", "female", "female_lively", "GBC · 情绪鲜明的中文二次元少女音"),
    ("79b9954c15f24deeab2319ec5f44f3b0", "流萤", "zh", "anime", "female", "female_gentle", "崩铁 · 温柔清甜的中文少女音，长听柔和"),
    ("1929ea04f2c141e0bd5625610f95a150", "芙宁娜", "zh", "anime", "female", "female_lively", "原神 · 俏皮灵动带舞台感的中文女声"),
    ("5a9fc65e513245698fe1f9f77617b849", "八重神子", "zh", "anime", "female", "female_mature", "原神 · 优雅从容的中文御姐声线"),
    ("faccba1a8ac54016bcfc02761285e67f", "温柔动听女声", "zh", "narration", "female", "narrator", "抑扬顿挫、温柔耐听的中文小说叙事女声"),
    ("7708bff4633b4f55a636fa8075160eca", "灵动少女幻音", "zh", "narration", "female", "female_young", "清亮感性的中文轻小说叙事女声"),
    ("4d0e64e39e4b4f31a816f133795c0db5", "冯老师 · 温暖磁性", "zh", "narration", "male", "narrator", "沉静温厚的中文男声旁白，读社科与文学极稳"),
    ("6fc59d2b56cf402eb572934114c8d8aa", "平稳叙事男声", "zh", "supporting", "male", "male_mature", "情绪平稳的成熟中文故事男声"),
    ("e3eadb0f35df4c4b98cf0e4e1c6b302a", "沉稳青年男声", "zh", "supporting", "male", "male_young", "年轻沉稳、清晰自然的中文男声"),
    ("933563129e564b19a115bedd57b7406a", "Sarah", "en", "narration", "female", "narrator", "自然生动的英文朗读女声"),
)

_EDGE_ROWS: tuple[tuple[str, str, str, str, str, str, str], ...] = (
    ("ja-JP-NanamiNeural", "七海 Nanami", "ja", "narration", "female", "narrator", "微软极稳 · 自然温润日语女声，长听零突兀"),
    ("ja-JP-KeitaNeural", "圭太 Keita", "ja", "supporting", "male", "male_calm", "微软极稳 · 清爽沉稳日语男声，适合旁白或男主"),
    ("zh-CN-XiaoxiaoNeural", "晓晓", "zh", "narration", "female", "narrator", "微软极稳 · 温暖自然的中文小说女声，长听不累"),
    ("zh-CN-YunxiNeural", "云希", "zh", "supporting", "male", "male_young", "微软极稳 · 流畅自然中文小说男声"),
    ("zh-CN-XiaoyiNeural", "晓伊", "zh", "anime", "female", "female_young", "微软极稳 · 轻快柔和少女叙事女声"),
    ("zh-CN-YunjianNeural", "云健", "zh", "supporting", "male", "male_mature", "微软极稳 · 沉稳有磁性的小说播音男声"),
    ("zh-CN-YunyangNeural", "云扬", "zh", "narration", "male", "narrator", "微软极稳 · 专业电台新闻播音腔"),
    ("en-US-AvaMultilingualNeural", "Ava", "en", "narration", "female", "narrator", "微软极稳 · 自然流畅英文及多语朗读女声"),
)

DEFAULT_VOICE_PRESETS: tuple[dict[str, Any], ...] = tuple(
    {
        "id": vid,
        "reference_id": vid,
        "name": name,
        "lang": lang,
        "category": cat,
        "gender": gender,
        "archetype": arch,
        "description": desc,
        "sample_audio": f"/api/books/tts/preview?model=fish-audio&voice={vid}" if vid else "",
        "provider": "fish-audio",
        "builtin": True,
    }
    for vid, name, lang, cat, gender, arch, desc in _FISH_ROWS
)

EDGE_VOICE_PRESETS: tuple[dict[str, Any], ...] = tuple(
    {
        "id": vid,
        "reference_id": vid,
        "name": name,
        "lang": lang,
        "category": cat,
        "gender": gender,
        "archetype": arch,
        "description": desc,
        "sample_audio": f"/api/books/tts/preview?model={EDGE_TTS_MODEL}&voice={vid}",
        "provider": EDGE_TTS_MODEL,
        "builtin": True,
    }
    for vid, name, lang, cat, gender, arch, desc in _EDGE_ROWS
)

_IRODORI_SUPPORTING_ROWS: tuple[tuple[str, str, str, str, str, str, str], ...] = (
    ("irodori:sup_child_girl", "通用配角 · 小学女孩", "ja", "supporting", "female", "child", "Irodori 原生配角 · 元气可爱小学生女孩"),
    ("irodori:sup_female_young", "通用配角 · 女高中生", "ja", "supporting", "female", "female_young", "Irodori 原生配角 · 清爽自然女高中生"),
    ("irodori:sup_female_gentle", "通用配角 · 温柔女生", "ja", "supporting", "female", "female_gentle", "Irodori 原生配角 · 柔和温润年轻女性"),
    ("irodori:sup_female_mature", "通用配角 · 温和母亲", "ja", "supporting", "female", "female_mature", "Irodori 原生配角 · 包容温和成年母亲/女士"),
    ("irodori:sup_male_teen", "通用配角 · 男高中生", "ja", "supporting", "male", "male_teen", "Irodori 原生配角 · 爽朗自然男高中生"),
    ("irodori:sup_male_calm", "通用配角 · 沉稳青年", "ja", "supporting", "male", "male_calm", "Irodori 原生配角 · 沉稳知性青年男性"),
    ("irodori:sup_male_mature", "通用配角 · 稳重中年", "ja", "supporting", "male", "male_mature", "Irodori 原生配角 · 稳重中年父亲/教师"),
    ("irodori:sup_male_elder", "通用配角 · 慈祥长者", "ja", "supporting", "male", "male_elder", "Irodori 原生配角 · 温厚深沉老绅士/校长"),
)

IRODORI_SUPPORTING_VOICES: tuple[dict[str, Any], ...] = tuple(
    {
        "id": vid,
        "reference_id": vid,
        "name": name,
        "lang": lang,
        "category": cat,
        "gender": gender,
        "archetype": arch,
        "description": desc,
        "sample_audio": f"/api/books/tts/preview?model={IRODORI_TTS_MODEL}&voice={vid}",
        "provider": IRODORI_TTS_MODEL,
        "builtin": True,
    }
    for vid, name, lang, cat, gender, arch, desc in _IRODORI_SUPPORTING_ROWS
)

_ARCHETYPE_FALLBACKS: dict[str, tuple[str, ...]] = {
    "female_young": ("female_young", "female_lively", "female_gentle", "female_calm", "female_cool"),
    "female_lively": ("female_lively", "female_young", "female_gentle", "female_cool", "female_calm"),
    "female_gentle": ("female_gentle", "female_calm", "female_young", "female_lively", "narrator"),
    "female_calm": ("female_calm", "female_gentle", "female_cool", "narrator", "female_young"),
    "female_cool": ("female_cool", "female_calm", "female_mature", "female_gentle"),
    "female_mature": ("female_mature", "female_cool", "female_calm", "female_gentle", "narrator"),
    "robot_flat": ("female_calm", "female_cool", "female_young", "narrator"),
    "child": ("child", "female_young", "male_teen", "female_lively"),
    "male_teen": ("male_teen", "male_young", "male_calm", "male_mature"),
    "male_young": ("male_young", "male_calm", "male_teen", "male_mature", "male_deep"),
    "male_calm": ("male_calm", "male_young", "male_mature", "male_deep", "narrator"),
    "male_mature": ("male_mature", "male_deep", "male_calm", "male_young", "narrator"),
    "male_deep": ("male_deep", "male_mature", "male_calm", "male_young"),
    "male_elder": ("male_elder", "male_mature", "male_deep", "male_calm", "narrator"),
    "narrator": ("narrator", "female_calm", "male_calm", "female_gentle"),
}


# 仅记录核对过的演职员关系与官方常见别名，声音本身从当前可用库解析。
# https://mediaarts-db.artmuseums.go.jp/id/C14902
_CREDITS = {
    "変態王子と笑わない猫": (
        ("小倉唯", ("筒隠月子", "筒隐月子", "月子", "ツキコ", "筒隠")),
        ("梶裕貴", ("横寺陽人", "横寺", "陽人", "横寺くん")),
        ("石原夏織", ("小豆梓", "小豆", "梓", "あずさ")),
        ("田村ゆかり", ("筒隠つくし", "つくし", "鋼鉄の王")),
        ("野島裕史", ("ポン太", "朋太", "ポンた")),
        ("寺川愛美", ("エミ", "エマヌエーラ", "エマヌエーラ・ポルラローラ")),
    ),
    "安達としまむら": (
        ("伊藤美来", ("しまむら", "島村", "島村抱月", "抱月", "ほうげつ")),
        ("鬼頭明里", ("安達", "安達桜", "あだち", "桜", "さくら")),
        ("沼倉愛美", ("日野", "日野晶", "ひの", "晶", "あきら")),
        ("上田麗奈", ("永藤", "永藤妙子", "ながふじ", "妙子", "たえこ")),
        ("佐伯伊織", ("ヤシロ", "知我麻社", "社", "知我麻", "ちかま", "宇宙人")),
        ("茅野愛衣", ("樽見", "たるみ")),
        ("", ("しまむら妹", "しまむらの妹", "島村の妹", "島村妹")),
        ("", ("しまむら母", "しまむらの母", "島村の母", "島村母", "しまむらの母親", "島村の母親")),
        ("", ("安達母", "安達の母", "安達の母親", "安達母親")),
        ("", ("永藤母", "永藤の母", "永藤の母親")),
    ),
    "物語シリーズ": (
        ("神谷浩史", ("阿良々木暦", "阿良々木", "暦", "阿良々木くん", "阿良々木先輩")),
        ("斎藤千和", ("戦場ヶ原ひたぎ", "戦場ヶ原", "ひたぎ", "ガハラ", "戦場ヶ原さん")),
        ("堀江由衣", ("羽川翼", "羽川", "翼", "羽川さん", "ブラック羽川")),
        ("沢城みゆき", ("神原駿河", "神原", "駿河", "神原さん")),
        ("坂本真綾", ("忍野忍", "忍", "キスショット", "キスショット・アセロラオリオン・ハートアンダーブレード")),
        ("喜多村英梨", ("阿良々木火憐", "火憐", "かれん")),
        ("井口裕香", ("阿良々木月火", "月火", "つきひ")),
        ("加藤英美里", ("八九寺真宵", "八九寺", "真宵")),
        ("花澤香菜", ("千石撫子", "千石", "撫子")),
        ("櫻井孝宏", ("忍野メメ", "メメ")),
        ("三木眞一郎", ("貝木泥舟", "貝木")),
        ("早見沙織", ("斧乃木余接", "斧乃木", "余接")),
        ("白石涼子", ("影縫余弦", "影縫", "余弦")),
        ("水橋かおり", ("忍野扇", "扇")),
        ("井上麻里奈", ("老倉育", "老倉", "育")),
        ("ゆきのさつき", ("臥煙伊豆湖", "臥煙", "伊豆湖")),
    ),
}


def cast_credits(title: str) -> dict[str, tuple[str, str]]:
    work = unicodedata.normalize("NFKC", title).strip().rstrip("。")
    entries = _CREDITS.get(work)
    if entries is None and work:
        for k, v in _CREDITS.items():
            if k in work or work in k:
                entries = v
                break
    return {alias: (names[0], actor) for actor, names in (entries or ()) for alias in names}


def infer_speaker_profile(
    name: str,
    gender: str = "",
    archetype: str = "",
    trait: str = "",
) -> tuple[str, str]:
    """根据角色名与气质特征补全缺失的性别与音色画像，避免小学生/母亲/老师等小配角随机撞错声线。"""
    g = str(gender or "").strip().lower()
    if g not in ("male", "female"):
        g = "neutral"
    arch = str(archetype or "").strip().lower()
    if arch not in _ARCHETYPE_FALLBACKS:
        arch = ""
    text = f"{str(name or '').strip()} {str(trait or '').strip()}"

    if not arch or g == "neutral":
        if any(k in text for k in ("妹", "幼女", "小学生", "少女幼", "幼児", "娘（幼", "女の子", "ちび")):
            if g == "neutral":
                g = "female"
            if not arch:
                arch = "child"
        elif any(k in text for k in ("母", "ママ", "おかあさん", "お母さん", "夫人", "おばさん", "おばあちゃん", "祖母", "奥さん")):
            if g == "neutral":
                g = "female"
            if not arch:
                arch = "female_mature"
        elif any(k in text for k in ("校長", "祖父", "おじいさん", "爺", "老人", "長老", "老紳士", "老")):
            if g == "neutral":
                g = "male"
            if not arch:
                arch = "male_elder"
        elif any(k in text for k in ("父", "お父さん", "パパ", "教師", "先生", "主任", "店長", "部長", "マスター", "おじさん", "叔父", "伯父", "課長", "編集", "中年", "ダルマ")):
            if g == "neutral":
                g = "male"
            if not arch:
                arch = "male_mature"
        elif any(k in text for k in ("男子", "男生徒", "少年", "弟", "不良", "部員", "同級生男", "男の子")):
            if g == "neutral":
                g = "male"
            if not arch:
                arch = "male_teen"
        elif any(k in text for k in ("女子", "女生徒", "姉", "お姉さん", "娘", "女客", "クラスメイト女")):
            if g == "neutral":
                g = "female"
            if not arch:
                arch = "female_young"
        elif any(k in text for k in ("青年", "男性", "男客", "男店員", "店員男", "医者", "運転手")):
            if g == "neutral":
                g = "male"
            if not arch:
                arch = "male_calm"
        elif any(k in text for k in ("女性", "女店員", "ウェイトレス", "看護師", "受付")):
            if g == "neutral":
                g = "female"
            if not arch:
                arch = "female_gentle"

    if not arch:
        arch = "male_calm" if g == "male" else "female_gentle"
    return g, arch


def canonicalize_speaker_name(name: str, alias_map: dict[str, str]) -> str:
    """将角色称呼折叠为唯一规范名，并归一「Xの母親 / Xの母 / X母」与「Xの妹 / X妹」等常见属格分裂。"""
    clean = " ".join(str(name or "").split()).strip()
    if not clean or clean == "旁白":
        return clean
    compact = "".join(clean.split())
    hit = alias_map.get(compact) or alias_map.get(clean)
    if hit:
        return hit
    # 属格称谓归一：如「島村の妹」「しまむらの妹」→「しまむら妹」，「安達の母親」→「安達母」
    for suffix_in, suffix_out in (
        ("の母親", "母"),
        ("母親", "母"),
        ("の母", "母"),
        ("の妹", "妹"),
        ("の父親", "父"),
        ("父親", "父"),
        ("の父", "父"),
        ("の姉", "姉"),
        ("の兄", "兄"),
        ("の弟", "弟"),
    ):
        if compact.endswith(suffix_in) and len(compact) > len(suffix_in):
            stem = compact[: -len(suffix_in)]
            canon_stem = alias_map.get(stem)
            if canon_stem:
                cand = f"{canon_stem}{suffix_out}"
                return alias_map.get(cand, cand)
    return clean


def series_base_title(rec: dict[str, Any]) -> str:
    series = rec.get("series")
    if isinstance(series, dict) and series.get("title"):
        return str(series["title"]).strip()
    raw = str(rec.get("title") or "").strip()
    raw = re.sub(r"[\(（【\[].*?[\)）】\]]", "", raw)
    raw = re.sub(r"[\s　]*[0-9０-９一二三四五六七八九十]+(?:巻|卷)?\s*$", "", raw)
    return raw.strip(" 。・-_　") or str(rec.get("title") or "").strip()


def series_meta_key(rec: dict[str, Any]) -> str:
    series = rec.get("series")
    if isinstance(series, dict) and series.get("key"):
        raw_k = str(series["key"]).strip()
    else:
        norm = re.sub(r"[\s　。、！？!?・\-_：:「」『』()（）【】\[\]]+", "", series_base_title(rec)).lower()
        raw_k = norm or f"book_{rec.get('id', 0)}"
    digest = hashlib.sha1(raw_k.encode("utf-8")).hexdigest()[:16]
    return f"books.tts_series_meta.{digest}"


def build_series_alias_map(
    series_title: str,
    *,
    series_meta: dict[str, Any] | None = None,
    cast_map: dict[str, str] | None = None,
    is_valid_name: Callable[[Any], bool] | None = None,
) -> tuple[dict[str, str], list[str]]:
    """构建同系列规范角色别名表与去重后的已知规范角色列表（绝不把同一角色的多个别名同时喂给模型）。"""
    valid_fn = is_valid_name or (lambda s: bool(str(s or "").strip()) and str(s).strip() != "旁白")
    alias_map: dict[str, str] = {}
    canonical_order: list[str] = []

    def _add_canonical(name: str) -> None:
        if name and name not in canonical_order and valid_fn(name):
            canonical_order.append(name)

    credits = cast_credits(series_title)
    for alias, (canon, _) in credits.items():
        if alias and canon:
            alias_map["".join(alias.split())] = canon
            alias_map["".join(canon.split())] = canon
            _add_canonical(canon)

    meta_canon_by_alias: dict[str, str] = {}
    for ch in ((series_meta or {}).get("characters") or []):
        if not isinstance(ch, dict):
            continue
        raw_name = str(ch.get("name") or "").strip()
        raw_aliases = [str(a).strip() for a in (ch.get("aliases") or []) if str(a).strip()]
        group = [x for x in [raw_name, *raw_aliases] if x]
        if not group:
            continue
        canon = next((alias_map["".join(g.split())] for g in group if "".join(g.split()) in alias_map), "")
        if not canon:
            canon = raw_name if valid_fn(raw_name) else group[0]
        _add_canonical(canon)
        for g in group:
            cg = "".join(g.split())
            if cg and cg not in alias_map:
                alias_map[cg] = canon
            if cg:
                meta_canon_by_alias[cg] = canon

    for extra_sp in ((series_meta or {}).get("discovered_speakers") or []):
        nm = str(extra_sp or "").strip()
        if nm and valid_fn(nm):
            canon = canonicalize_speaker_name(nm, alias_map)
            _add_canonical(canon)

    by_iro: dict[str, list[str]] = {}
    for nm, vid in (cast_map or {}).items():
        sv = str(vid or "").strip()
        if sv.startswith("irodori:") and not sv.startswith("irodori:sup_") and sv != "irodori:aris":
            by_iro.setdefault(sv, []).append(str(nm).strip())
    for group in by_iro.values():
        valid_group = [g for g in group if g and valid_fn(g)]
        if not valid_group:
            continue
        canon = next((alias_map["".join(g.split())] for g in valid_group if "".join(g.split()) in alias_map), "")
        if not canon:
            canon = next((meta_canon_by_alias["".join(g.split())] for g in valid_group if "".join(g.split()) in meta_canon_by_alias), "")
        if not canon:
            canon = valid_group[0]
        _add_canonical(canon)
        for g in valid_group:
            cg = "".join(g.split())
            if cg and cg not in alias_map:
                alias_map[cg] = canon

    for nm in (cast_map or {}).keys():
        if valid_fn(nm):
            canon = canonicalize_speaker_name(nm, alias_map)
            _add_canonical(canon)

    return alias_map, canonical_order


def _voice_names(name: str) -> set[str]:
    return {"".join(part.split()).casefold() for part in unicodedata.normalize("NFKC", name).split("·") if part.strip()}


def assign_cast_voices(
    speakers: list[dict[str, Any]],
    *,
    lang: str = "ja",
    engine: str = "fish-audio",
    narrator_voice: str = "",
    existing_cast: dict[str, str] | None = None,
    custom_voices: list[dict[str, Any]] | None = None,
    preferred_pool: list[str] | None = None,
    prefer_irodori_supporting: bool = False,
) -> dict[str, str]:
    """按角色画像与性别为本章人物分配互不撞声的声线，并保留本书历史已定角色配音。"""
    norm_lang = (lang or "ja").strip().lower()[:2]
    if norm_lang not in ("ja", "zh", "en"):
        norm_lang = "ja"
    is_edge = engine == EDGE_TTS_MODEL
    base_pool = list(EDGE_VOICE_PRESETS) if is_edge else [dict(v) for v in DEFAULT_VOICE_PRESETS if v["id"]]
    iro_sup_pool: list[dict[str, Any]] = []
    if prefer_irodori_supporting and not is_edge and norm_lang == "ja":
        iro_sup_pool = [dict(v) for v in IRODORI_SUPPORTING_VOICES]
        seen_sup = {v["id"] for v in base_pool}
        for sv in iro_sup_pool:
            if sv["id"] not in seen_sup:
                base_pool.append(sv)
                seen_sup.add(sv["id"])
    if not is_edge and custom_voices:
        seen_ids = {v["id"] for v in base_pool}
        for cv in custom_voices:
            vid = str(cv.get("reference_id") or cv.get("id") or "").strip()
            if vid and vid not in seen_ids:
                base_pool.append({
                    "id": vid,
                    "name": str(cv.get("name") or ""),
                    "lang": norm_lang if cv.get("lang") == "auto" else str(cv.get("lang") or norm_lang).lower()[:2],
                    "gender": str(cv.get("gender") or "neutral").lower(),
                    "archetype": str(cv.get("archetype") or "").lower(),
                })
                seen_ids.add(vid)

    lang_pool = [v for v in base_pool if v.get("lang") == norm_lang] or base_pool
    valid_ids = {v["id"] for v in base_pool}
    pref_set = {str(x).strip() for x in (preferred_pool or []) if str(x).strip() in valid_ids}

    cast: dict[str, str] = {}
    used: set[str] = set()
    active_names = {sp.get("name") for sp in speakers}
    if narrator_voice:
        used.add(narrator_voice)
    for spk, vid in (existing_cast or {}).items():
        clean_spk = str(spk or "").strip()
        clean_vid = str(vid or "").strip()
        if clean_spk and clean_vid and (clean_vid in valid_ids or not is_edge):
            cast[clean_spk] = clean_vid
            if clean_spk in active_names:
                used.add(clean_vid)

    def _pick_from(cands: list[dict[str, Any]], allow_reuse: bool = False) -> str | None:
        ordered = [v for v in cands if v["id"] in pref_set] + [v for v in cands if v["id"] not in pref_set]
        for v in ordered:
            if allow_reuse or v["id"] not in used:
                return v["id"]
        return None

    # 先留出明确匹配的声音，避免路人先按音色占用主角声线。
    if not is_edge:
        for sp in speakers:
            name = str(sp.get("name") or "").strip()
            if not name or name in cast or name == "旁白":
                continue
            for label in (sp.get("voice_actor"), name):
                if not label or len(label) < 2:
                    continue
                matches = [v for v in lang_pool if _voice_names(label) & _voice_names(v["name"])]
                picked = _pick_from(matches)
                if picked:
                    cast[name] = picked
                    used.add(picked)
                    break

    # Only an explicit match may reclaim an off-stage voice. Keep the whole cast distinct for general picks.
    used.update(cast.values())
    for sp in speakers:
        name = str(sp.get("name") or "").strip()
        if not name or name == "旁白" or name in cast:
            continue
        gender, arch = infer_speaker_profile(
            name,
            gender=str(sp.get("gender") or ""),
            archetype=str(sp.get("archetype") or ""),
            trait=str(sp.get("trait") or ""),
        )
        chain = _ARCHETYPE_FALLBACKS.get(arch, (arch,))
        picked: str | None = None
        # Irodori v5 日语听书优先按性别与年龄画像从 8 个原生常驻通用配角池精准配音，杜绝随机串性别与临时 fish_* 桥接堆积
        if iro_sup_pool:
            for want_arch in chain:
                sup_cands = [v for v in iro_sup_pool if v.get("archetype") == want_arch and (gender == "neutral" or v.get("gender") == gender)]
                picked = _pick_from(sup_cands)
                if picked:
                    break
            if not picked and gender in ("male", "female"):
                picked = _pick_from([v for v in iro_sup_pool if v.get("gender") == gender])
            if not picked:
                for want_arch in chain:
                    sup_cands = [v for v in iro_sup_pool if v.get("archetype") == want_arch and (gender == "neutral" or v.get("gender") == gender)]
                    picked = _pick_from(sup_cands, allow_reuse=True)
                    if picked:
                        break
            if not picked and gender in ("male", "female"):
                picked = _pick_from([v for v in iro_sup_pool if v.get("gender") == gender], allow_reuse=True)
        if not picked and sp.get("natural"):
            natural = [v for v in lang_pool if v.get("category") in ("narration", "supporting")
                       and (gender == "neutral" or v.get("gender") == gender)]
            picked = _pick_from([v for v in natural if v["archetype"] == arch]) or _pick_from(natural)
        for want_arch in (() if picked else chain):
            cands = [v for v in lang_pool if v.get("archetype") == want_arch and (gender == "neutral" or v.get("gender") == gender)]
            picked = _pick_from(cands)
            if picked:
                break
        if not picked and gender in ("male", "female"):
            picked = _pick_from([v for v in lang_pool if v.get("gender") == gender])
        if not picked:
            picked = _pick_from([v for v in lang_pool if v.get("gender") == "neutral"])
        if not picked and gender == "neutral":
            picked = _pick_from(lang_pool)
        if not picked and gender in ("male", "female"):
            picked = _pick_from([v for v in lang_pool if v.get("gender") == gender], allow_reuse=True)
        if not picked and lang_pool:
            picked = _pick_from(lang_pool, allow_reuse=True)
        if picked:
            cast[name] = picked
            used.add(picked)
    return cast


_DEFAULT_LANG_FISH_VOICE: dict[str, str] = {
    "ja": "5da7f24e9e274f91b2b677669c818ce9",
    "zh": "faccba1a8ac54016bcfc02761285e67f",
    "en": "933563129e564b19a115bedd57b7406a",
}
_JA_FISH_FEMALE_IDS: tuple[str, ...] = tuple(
    v["id"] for v in DEFAULT_VOICE_PRESETS if v["id"] and v["lang"] == "ja" and v["gender"] == "female"
)
_JA_FISH_MALE_IDS: tuple[str, ...] = tuple(
    v["id"] for v in DEFAULT_VOICE_PRESETS if v["id"] and v["lang"] == "ja" and v["gender"] == "male"
)


def fallback_fish_voice(raw_voice: str, lang: str, gender: str = "") -> str:
    """为离线回退的 irodori 声线按性别稳定分流到不同 Fish 音色，并为默认空声线固定每语种旁白音。"""
    norm_lang = (lang or "ja").strip().lower()[:2]
    if norm_lang not in ("ja", "zh", "en"):
        norm_lang = "ja"
    v = str(raw_voice or "").strip()
    if not v:
        return _DEFAULT_LANG_FISH_VOICE.get(norm_lang, "")
    if v.startswith("irodori:"):
        if norm_lang != "ja":
            return _DEFAULT_LANG_FISH_VOICE.get(norm_lang, "")
        g = str(gender or "").strip().lower()
        if not g:
            low = v.lower()
            if any(k in low for k in ("araragi_koyomi", "yokodera", "ponta", "satoru", "keita", "_boy", "_man", "_male", "sup_male_")):
                g = "male"
            else:
                g = "female"
        pool = _JA_FISH_MALE_IDS if (g == "male" and _JA_FISH_MALE_IDS) else _JA_FISH_FEMALE_IDS
        if pool:
            return pool[zlib.crc32(v.encode("utf-8")) % len(pool)]
        return _DEFAULT_LANG_FISH_VOICE["ja"]
    return v
