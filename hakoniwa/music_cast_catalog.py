"""曲绘选角与按歌识别共用的人设名单。"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

_LATIN_ALIAS = re.compile(r"^[a-z0-9][a-z0-9 '&!.+-]*$")
_CJK_CHAR = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")
_FULL_BAND_CUE_RE = re.compile(r"全员|全員|[四五45]\s*(?:个人|名成员|人|位)")
# 2026-12-01 194 张实测：生图底模已高度熟悉的作品日常出图不再自动挂外站站姿立绘（保留在 OFFICIAL_ART 供角色底牌手动选用），
# 以释放姿态自由度并减少立绘姿态锁死。
SELF_KNOWN_WORKS: frozenset[str] = frozenset({"ぼっち・ざ・ろっく！"})


def is_self_known_work(work_ja: str) -> bool:
    return str(work_ja or "").strip() in SELF_KNOWN_WORKS


def fold_text(text: str) -> str:
    folded = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return re.sub(r"\s+", " ", folded).strip()


def _strip_cjk_spaces_with_map(text: str) -> tuple[str, list[int]]:
    chars: list[str] = []
    idx_map: list[int] = []
    n = len(text)
    for i, ch in enumerate(text):
        if ch == " " and chars and i + 1 < n and _CJK_CHAR.match(chars[-1]) and _CJK_CHAR.match(text[i + 1]):
            continue
        chars.append(ch)
        idx_map.append(i)
    return "".join(chars), idx_map


def match_span(hay: str, alias: str) -> tuple[int, int] | None:
    needle = fold_text(alias)
    if len(needle) < 2 or not hay:
        return None
    if _LATIN_ALIAS.match(needle):
        found = re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", hay)
        return (found.start(), found.end()) if found else None
    at = hay.find(needle)
    if at >= 0:
        return (at, at + len(needle))
    if " " in hay or " " in needle:
        compact_needle, _ = _strip_cjk_spaces_with_map(needle)
        if len(compact_needle) >= 2:
            compact_hay, idx_map = _strip_cjk_spaces_with_map(hay)
            c_at = compact_hay.find(compact_needle)
            if c_at >= 0:
                end_idx = c_at + len(compact_needle) - 1
                return (idx_map[c_at], idx_map[end_idx] + 1)
    return None


@dataclass(frozen=True)
class Role:
    ja: str
    aliases: tuple[str, ...] = ()
    look: str = ""
    single_re: re.Pattern[str] | None = None
    nicknames: tuple[str, ...] = ()

    @property
    def names(self) -> tuple[str, ...]:
        return (self.ja, *self.aliases, *self.nicknames)

    @property
    def persona(self) -> str:
        return f"{self.ja}（{self.look}）" if self.look else self.ja


@dataclass(frozen=True)
class Work:
    ja: str
    short: str
    aliases: tuple[str, ...]
    members: tuple[Role, ...]
    label: str = ""
    group: str = ""
    unit_ja: str = ""
    unit_aliases: tuple[str, ...] = ()
    scene_hint: str = ""
    subunits: tuple[tuple[str, tuple[str, ...]], ...] = ()
    extra_roles: tuple[Role, ...] = ()
    extra_units: tuple[tuple[str, tuple[str, ...]], ...] = ()
    match_unit: bool = True
    max_per_shot: int = 5
    pair_seeds: tuple[tuple[str, ...], ...] = ()

    @property
    def roles(self) -> tuple[Role, ...]:
        return self.members + self.extra_roles

    @property
    def material_name(self) -> str:
        return self.label if self.label == self.unit_ja else f"{self.label}（{self.unit_ja}）"

    @property
    def material_body(self) -> str:
        if self.pair_seeds:
            return f"《{self.ja}》的{self.unit_ja}（纯 2D 日系动画角色）：{_material_choices(self.pair_seeds, self.members)}。"
        return band_look(self, self.members)


def _roles(*rows: tuple | Role) -> tuple[Role, ...]:
    return tuple(row if isinstance(row, Role) else Role(*row) for row in rows)


NIJIKA = Role('伊地知虹夏', ('Nijika Ijichi', 'Ijichi Nijika'), '明亮金发，发梢带暖珊瑚粉渐变，头顶小三角呆毛，温暖琥珀眼，深红三角形发带蝴蝶结（未特别说明发型或帽饰时扎左侧高马尾）', nicknames=('虹夏',))


CAST_CATALOG: dict[str, Work] = {
    "kessoku": Work(
        'ぼっち・ざ・ろっく！', 'ぼざろ', ('Bocchi the Rock!', 'Bocchi the Rock'),
        _roles(
            Role('後藤ひとり', ('Hitori Gotoh', 'Gotoh Hitori', 'Hitori Gotou'), '粉色长发、右侧蓝黄方块发饰、水蓝色眼眸', nicknames=('后藤一里', 'ひとり', '波奇', 'ぼっち', 'hitori')),
            NIJIKA,
            Role('山田リョウ', ('Ryo Yamada', 'Yamada Ryo', 'Yamada Ryou'), '蓝色短发、右侧发卡、金色半垂眼眸', nicknames=('山田凉', 'リョウ', 'ryo')),
            Role('喜多郁代', ('Ikuyo Kita', 'Kita Ikuyo'), '亮红色半扎侧马尾、黄绿色内层挑染与眼眸', nicknames=('喜多',)),
        ),
        label='结束バンド', group='孤独摇滚', unit_ja='結束バンド',
        scene_hint='下北泽街道、STARRY 地下展演厅、江之岛海堤与放学电车',
        unit_aliases=('Kessoku Band',),
    ),
    "muse": Work(
        'ラブライブ！', '', ('School idol project',),
        _roles(
            Role('高坂穂乃果', ('Honoka Kosaka', 'Kosaka Honoka'), '暖橙棕及肩发、右侧高扎发束、亮蓝眼眸', nicknames=('高坂穗乃果', '穂乃果', 'honoka')),
            ('絢瀬絵里', ('Eli Ayase', 'Ayase Eli'), '金色高马尾、冰蓝眼眸'),
            Role('南ことり', ('Kotori Minami', 'Minami Kotori'), '灰亚麻长发、侧扎高马尾与翘起的发环、琥珀眼眸', nicknames=('南小鸟', 'ことり', 'kotori')),
            Role('園田海未', ('Umi Sonoda', 'Sonoda Umi'), '深海绀蓝色齐腰长直发、琥珀棕色凛然眼眸', nicknames=('园田海未', '海未', 'umi')),
            ('星空凛', ('Rin Hoshizora', 'Hoshizora Rin'), '橘色短发、黄绿色眼眸'),
            Role('西木野真姫', ('Maki Nishikino', 'Nishikino Maki'), '绯红色微卷及肩发、深紫罗兰色眼眸', nicknames=('真姫',)),
            ('東條希', ('Nozomi Tojo', 'Tojo Nozomi'), '紫罗兰色双低马尾长发、青绿色温柔眼眸'),
            ('小泉花陽', ('Hanayo Koizumi', 'Koizumi Hanayo'), '金茶棕色柔顺短发、紫色眼眸'),
            Role('矢澤にこ', ('Nico Yazawa', 'Yazawa Nico'), '乌黑高双马尾配红丝带、鲜红色眼眸、娇小身形', nicknames=('矢泽妮可', 'にこ', 'nico')),
        ),
        label="μ's", group='LoveLive!', unit_ja="μ's", unit_aliases=("μ’s", "ミューズ"),
        scene_hint='音乃木坂学院的石阶、神田明神与秋叶原街道',
        subunits=(
            ('Printemps', ('高坂穂乃果', '南ことり', '小泉花陽')),
            ('BiBi', ('絢瀬絵里', '西木野真姫', '矢澤にこ')),
            ('lily white', ('園田海未', '星空凛', '東條希')),
        ),
        max_per_shot=3,
    ),
    "aqours": Work(
        'ラブライブ！サンシャイン!!', '', ('Love Live! Sunshine!!',),
        _roles(
            Role('高海千歌', ('Chika Takami', 'Takami Chika'), '蜜柑橙短发配呆毛与发辫、紫红色明亮眼眸', nicknames=('千歌',)),
            Role('桜内梨子', ('Riko Sakurauchi', 'Sakurauchi Riko'), '酒红茶色顺滑长发、暖金琥珀色眼眸', nicknames=('樱内梨子', '梨子', 'riko')),
            Role('松浦果南', ('Kanan Matsuura', 'Matsuura Kanan'), '深海蓝高马尾长发、紫蓝色爽朗眼眸', nicknames=('果南',)),
            Role('黒澤ダイヤ', ('Dia Kurosawa', 'Kurosawa Dia'), '乌黑齐刘海姬发长直发、嘴角美人痣、翠绿色眼眸', nicknames=('黑泽黛雅', 'ダイヤ', 'dia')),
            Role('渡辺曜', ('You Watanabe', 'Watanabe You'), '浅灰棕微卷及肩短发、蓝眼眸', nicknames=('渡边曜', '小曜')),
            Role('津島善子', ('Yoshiko Tsushima', 'Tsushima Yoshiko'), '深绀蓝黑长发配左侧丸子发髻、紫红色眼眸', nicknames=('津岛善子', '善子', 'ヨハネ', 'yoshiko')),
            Role('国木田花丸', ('Hanamaru Kunikida', 'Kunikida Hanamaru'), '暖茶棕披肩长发、金黄色眼眸', nicknames=('花丸',)),
            Role('小原鞠莉', ('Mari Ohara', 'Ohara Mari'), '明亮金发、侧边环形发辫、黄绿色眼眸', nicknames=('鞠莉',)),
            Role('黒澤ルビィ', ('Ruby Kurosawa', 'Kurosawa Ruby'), '玫红色双马尾短发、翠绿色圆润眼眸、娇小可爱', nicknames=('黑泽露比', 'ルビィ', 'ruby')),
        ),
        label='Aqours', group='LoveLive!', unit_ja='Aqours',
        scene_hint='沼津内浦海堤、蜜柑坡道与海边校舍',
        subunits=(
            ('CYaRon!', ('高海千歌', '渡辺曜', '黒澤ルビィ')),
            ('AZALEA', ('松浦果南', '黒澤ダイヤ', '国木田花丸')),
            ('Guilty Kiss', ('桜内梨子', '津島善子', '小原鞠莉')),
        ),
        max_per_shot=3,
    ),
    "nijigasaki": Work(
        'ラブライブ！虹ヶ咲学園スクールアイドル同好会', '虹ヶ咲', ('Love Live! Nijigasaki High School Idol Club', 'Nijigasaki'),
        _roles(
            ('上原歩夢', ('Ayumu Uehara', 'Uehara Ayumu', '上原步梦', '歩夢'), '珊瑚棕色及肩发、单侧小丸子、金黄泛绿眼眸'),
            ('中須かすみ', ('Kasumi Nakasu', 'Nakasu Kasumi', '中须霞', 'かすみ'), '灰亚麻色不对称短波波头、黄绿泛金茶色眼眸'),
            ('桜坂しずく', ('Shizuku Osaka', 'Osaka Shizuku', '樱坂雫', 'しずく'), '深茶棕长发、侧边丝带发饰、蓝眼眸'),
            ('朝香果林', ('Karin Asaka', 'Asaka Karin', '果林'), '深绀蓝短发、发尾微翘、深蓝眼眸'),
            ('宮下愛', ('Ai Miyashita', 'Miyashita Ai', '宫下爱'), '浅金发侧扎、侧边细编发、暖金棕眼眸'),
            ('近江彼方', ('Kanata Konoe', 'Konoe Kanata', '彼方'), '蜂蜜茶棕色波浪长发、淡紫眼眸'),
            ('優木せつ菜', ('Setsuna Yuki', 'Yuki Setsuna', '优木雪菜', 'せつ菜', '中川菜々'), '深蓝黑色长直发、侧边红色发饰、深灰蓝色眼眸'),
            ('エマ・ヴェルデ', ('Emma Verde', '艾玛·维尔德', 'エマ'), '红棕色双麻花辫、淡雀斑、青蓝眼眸'),
            ('天王寺璃奈', ('Rina Tennoji', 'Tennoji Rina', '璃奈'), '亮粉色外翘短发与呆毛、浅金橄榄色眼眸、代表性表情板「璃奈ちゃんボード」'),
            ('三船栞子', ('Shioriko Mifune', 'Mifune Shioriko', '栞子'), '深青黑短发、双菱形发夹、暗红眼眸'),
            ('ミア・テイラー', ('Mia Taylor', '米娅·泰勒', 'ミア'), '浅亚麻色短发、长斜刘海遮住右眼、淡紫眼眸'),
            ('鐘嵐珠', ('Lanzhu Zhong', 'Zhong Lanzhu', '钟岚珠', 'ランジュ'), '灰粉色长发、侧边发辫、青蓝眼眸'),
        ),
        label='虹咲', group='LoveLive!', unit_ja='虹ヶ咲学園スクールアイドル同好会',
        unit_aliases=('虹ヶ咲', 'Nijigasaki'),
        scene_hint='台场海风栈桥、虹桥与虹咲学园天台',
        subunits=(
            ('A・ZU・NA', ('上原歩夢', '桜坂しずく', '優木せつ菜')),
            ('DiverDiva', ('朝香果林', '宮下愛')),
            ('QU4RTZ', ('中須かすみ', '近江彼方', 'エマ・ヴェルデ', '天王寺璃奈')),
            ('R3BIRTH', ('三船栞子', 'ミア・テイラー', '鐘嵐珠')),
        ),
        max_per_shot=3,
    ),
    "liella": Work(
        'ラブライブ！スーパースター!!', '', ('Love Live! Superstar!!',),
        _roles(
            Role('澁谷かのん', ('Kanon Shibuya', 'Shibuya Kanon'), '金橙万寿菊色及肩发、紫罗兰色眼眸', nicknames=('涩谷香音', 'かのん')),
            Role('唐可可', ('Keke Tang', 'Tang Keke'), '灰茶色内扣短波波头、内层淡紫挑染、水蓝眼眸', nicknames=('可可',)),
            Role('嵐千砂都', ('Chisato Arashi', 'Arashi Chisato'), '银白微泛樱粉色双丸子头、樱花粉眼眸', nicknames=('岚千砂都', '千砂都', 'chisato')),
            Role('平安名すみれ', ('Sumire Heanna', 'Heanna Sumire'), '浅金长发、蜜瓜翠绿色眼眸', nicknames=('すみれ',)),
            Role('葉月恋', ('Ren Hazuki', 'Hazuki Ren'), '乌黑色高马尾长发、金琥珀眼眸', nicknames=('叶月恋', '葉月')),
            Role('桜小路きな子', ('Kinako Sakurakoji', 'Sakurakoji Kinako'), '栗棕色齐刘海、双低辫、翠绿眼眸', nicknames=('きな子',)),
            Role('米女メイ', ('Mei Yoneme', 'Yoneme Mei'), '鲜红微翘短发、清亮水蓝色锐利眼眸', nicknames=('米女芽衣',)),
            Role('若菜四季', ('Shiki Wakana', 'Wakana Shiki'), '深青蓝色短发、斜刘海一侧遮眼、浅琥珀眼眸', nicknames=('四季',)),
            Role('鬼塚夏美', ('Natsumi Onitsuka', 'Onitsuka Natsumi'), '浅金长发带粉色发梢、卷发、亮粉眼眸', nicknames=('夏美',)),
            Role('ウィーン・マルガレーテ', ('Wien Margarete',), '淡紫色长发、发尾略卷、青绿色眼眸', nicknames=('マルガレーテ',)),
            Role('鬼塚冬毬', ('Tomari Onitsuka', 'Onitsuka Tomari'), '薄荷蓝绿色双麻花辫、玫红眼眸', nicknames=('冬毬',)),
        ),
        label='Liella!', group='LoveLive!', unit_ja='Liella!',
        scene_hint='表参道银杏街、结丘学园天台与香音家的咖啡厅',
        subunits=(
            ('CatChu!', ('澁谷かのん', '平安名すみれ', '米女メイ')),
            ('KALEIDOSCORE', ('唐可可', '葉月恋', 'ウィーン・マルガレーテ')),
            ('5yncri5e!', ('嵐千砂都', '桜小路きな子', '若菜四季', '鬼塚夏美', '鬼塚冬毬')),
        ),
        max_per_shot=3,
    ),
    "hasunosora": Work(
        'ラブライブ！蓮ノ空女学院スクールアイドルクラブ', '蓮ノ空', ('Hasunosora',),
        _roles(
            Role('日野下花帆', ('Kaho Hinoshita', 'Hinoshita Kaho'), '浅杏橙色及肩发配侧编发、青绿色眼眸', nicknames=('花帆',)),
            Role('村野さやか', ('Sayaka Murano', 'Murano Sayaka'), '深绀蓝色双低马尾长发、蓝色眼眸', nicknames=('さやか',)),
            Role('乙宗梢', ('Kozue Otomune', 'Otomune Kozue'), '深紫色长发侧扎高马尾、绿色眼眸', nicknames=('梢',)),
            Role('夕霧綴理', ('Tsuzuri Yugiri', 'Yugiri Tsuzuri'), '银灰短发配鲜红内层挑染、红粉色慵懒眼眸', nicknames=('綴理',)),
            Role('大沢瑠璃乃', ('Rurino Osawa', 'Osawa Rurino'), '浅金渐变薄荷色双束长发、蓝色眼眸', nicknames=('瑠璃乃',)),
            Role('藤島慈', ('Megumi Fujishima', 'Fujishima Megumi'), '灰橄榄棕长发、淡藤紫色眼眸', nicknames=('慈',)),
            ('百生吟子', ('Ginko Momose', 'Momose Ginko'), '深墨绿近黑色齐刘海短波波头、绿色眼眸'),
            ('徒町小鈴', ('Kosuzu Kachimachi', 'Kachimachi Kosuzu'), '金茶棕齐刘海及肩短发、玫粉眼眸'),
            ('安養寺姫芽', ('Hime Anyoji', 'Anyoji Hime'), '淡粉色波浪长发侧扎、发梢渐变浅金、青蓝眼眸'),
            ('セラス 柳田 リリエンフェルト', ('Ceras Yanagida Lilienfelt', 'セラス柳田リリエンフェルト', 'セラス'), '浅亚麻金色及肩卷发、内层淡粉挑染、冰青色眼眸'),
            ('桂城泉', ('Izumi Katsuragi', 'Katsuragi Izumi', '桂城 泉'), '深灰紫短发层次与脑后低束长马尾、金色发夹、琥珀眼眸'),
            ('錦上マイカ', ('Kinjo Maika', '錦上 マイカ', 'マイカ'), '赤茶红长直发、侧别蓝色发夹、清澈蓝眼眸'),
            ('令沢葵', ('Reisawa Aoi', '令沢 葵'), '靛蓝及下颌短波波头、玫粉渐变暖金眼眸'),
            ('紫輪みおん', ('Shinowa Mion', 'みおん'), '深灰黑色双丸子头配细垂发束、内层粉色挑染、浅紫眼眸'),
        ),
        label='蓮ノ空', group='LoveLive!', unit_ja='蓮ノ空女学院スクールアイドルクラブ',
        scene_hint='金泽茶屋古街、湖畔与莲之空校舍',
        subunits=(
            ('スリーズブーケ', ('日野下花帆', '乙宗梢', '百生吟子')),
            ('DOLLCHESTRA', ('村野さやか', '夕霧綴理', '徒町小鈴')),
            ('みらくらぱーく！', ('大沢瑠璃乃', '藤島慈', '安養寺姫芽')),
            ('Edel Note', ('セラス 柳田 リリエンフェルト', '桂城泉')),
        ),
        max_per_shot=3,
    ),
    "mygo": Work(
        "BanG Dream! It's MyGO!!!!!", '', ("It's MyGO!!!!!",),
        _roles(
            Role('高松燈', ('Tomori Takamatsu', 'Takamatsu Tomori'), '灰藕粉短发、紫红色大眼眸、纤弱内敛气质', re.compile(r'(?<![街路台车彩明聚追霓虹])燈|(?<![街路台车彩明聚追霓虹])灯(?![光火笼泡影塔])'), nicknames=('高松灯',)),
            Role('千早愛音', ('Anon Chihaya', 'Chihaya Anon'), '珊瑚粉微卷长发、灰蓝色眼眸、俏皮小虎牙', nicknames=('千早爱音', '愛音', '爱音', 'anon')),
            Role('要楽奈', ('Rana Kaname', 'Kaname Rana'), '银白色凌乱短发、右眼金黄左眼青蓝异色猫眼、娇小随性', nicknames=('要乐奈', '楽奈', '乐奈', 'rana')),
            Role('長崎そよ', ('Soyo Nagasaki', 'Nagasaki Soyo'), '亚麻棕柔和长发、深青蓝色眼眸、温婉大小姐气质', nicknames=('长崎素世', '长崎爽世', 'そよ', '素世', '爽世', 'soyo')),
            Role('椎名立希', ('Taki Shiina', 'Shiina Taki'), '黑紫色长发、左眼下泪痣、紫红色锐利眼眸', nicknames=('立希',)),
        ),
        label='MyGO!!!!!', group='BanG Dream!', unit_ja='MyGO!!!!!',
        scene_hint='池袋天桥、阳光水族馆、RiNG 练习室与雨夜街头',
        unit_aliases=('MyGO',),
    ),
    "mujica": Work(
        'BanG Dream! Ave Mujica', '', (),
        _roles(
            Role('三角初華', ('Uika Misumi', 'Misumi Uika'), '浅奶油金顺滑及肩波波长发、紫红色眼眸', nicknames=('三角初华', '初華', '初华', 'ドロリス', 'doloris', 'uika')),
            Role('若葉睦', ('Mutsumi Wakaba', 'Wakaba Mutsumi'), '淡灰绿色半扎长发配黑色丝带蝴蝶结、琥珀金色眼眸、沉静瓷娃娃气质', re.compile(r'(?<!和)睦(?![邻友])'), nicknames=('若叶睦', 'モーティス', 'mortis', 'mutsumi')),
            Role('八幡海鈴', ('Umiri Yahata', 'Yahata Umiri'), '深黑色及肩中长直发、翠绿色冷静眼眸', nicknames=('八幡海铃', '海鈴', '海铃', 'ティモリス', 'timoris', 'umiri')),
            Role('祐天寺にゃむ', ('Nyamu Yutenji', 'Yutenji Nyamu'), '紫罗兰色微卷短发、亮粉紫色眼眸', nicknames=('祐天寺若麦', 'にゃむ', '若麦', '喵梦', 'アモーリス', 'amoris', 'nyamu')),
            Role('豊川祥子', ('Sakiko Togawa', 'Togawa Sakiko'), '冰水蓝色双螺旋垂肩长卷发、琥珀金色眼眸、大小姐气场', nicknames=('丰川祥子', '祥子', 'オブリビオニス', 'oblivionis', 'sakiko')),
        ),
        label='Ave Mujica', group='BanG Dream!', unit_ja='Ave Mujica',
        scene_hint='古典剧院假面舞会（黑金酒红哥特礼服与蕾丝半面具）或欧式豪宅雨窗、古董穿衣镜、日常学园反差瞬间',
    ),
    "togenashi": Work(
        'ガールズバンドクライ', 'ガルクラ', ('Girls Band Cry',),
        _roles(
            Role('井芹仁菜', ('Nina Iseri', 'Iseri Nina'), '深棕红色微乱双低短马尾配呆毛、蓝色倔强眼眸', nicknames=('仁菜',)),
            Role('河原木桃香', ('Momoka Kawaragi', 'Kawaragi Momoka'), '银灰奶茶色层次中长狼尾发、浅灰蓝色潇洒眼眸', nicknames=('桃香',)),
            Role('安和すばる', ('Subaru Awa', 'Awa Subaru'), '顺滑乌黑长发或高马尾、紫色眼眸', nicknames=('安和昴', 'すばる', 'subaru')),
            Role('海老塚智', ('Tomo Ebizuka', 'Ebizuka Tomo'), '灰褐色齐肩发配双侧小发束、鲜红色眼眸、娇小身形', re.compile(r'(?<![理心才明])智(?![慧能商力])'), nicknames=('小智',)),
            Role('ルパ', ('Rupa (Girls Band Cry)',), '灰棕色清爽齐耳短发、黄绿色温柔眼眸', nicknames=('璐帕',)),
        ),
        label='GBC 刺团', group='少女乐队', unit_ja='トゲナシトゲアリ',
        scene_hint='川崎雨夜天桥、车站街头路演、吉野家暖灯、排练室与屋顶天台；带刺而鲜活的少女摇滚气质',
        unit_aliases=('Togenashi Togeari',),
    ),
    "htt": Work(
        'けいおん！', '', ('K-ON!', 'けいおん!!'),
        _roles(
            Role('平沢唯', ('Yui Hirasawa', 'Hirasawa Yui'), '栗棕色及肩软发、右侧两枚黄色一字发卡、棕红色圆润眼眸', re.compile(r'唯(?![一美独有恐])'), nicknames=('平泽唯', '小唯', 'yui')),
            Role('秋山澪', ('Mio Akiyama', 'Akiyama Mio'), '乌黑顺滑齐腰长直发、齐刘海、灰蓝色清冷眼眸', re.compile(r'澪'), nicknames=('小澪',)),
            Role('田井中律', ('Ritsu Tainaka', 'Tainaka Ritsu'), '浅茶色短发配黄色发箍露出额头、琥珀色元气眼眸', re.compile(r'(?<![旋节规自法音韵])律(?![动师])'), nicknames=('小律',)),
            Role('琴吹紬', ('Tsumugi Kotobuki', 'Kotobuki Tsumugi'), '奶油浅金色蓬松微卷长发、圆润粗眉、深蓝色温柔眼眸', re.compile(r'紬'), nicknames=('小紬', 'tsumugi', 'mugi')),
            Role('中野梓', ('Azusa Nakano', 'Nakano Azusa'), '蓝黑色高双马尾长发、酒红色眼眸、略娇小学妹身形', re.compile(r'梓'), nicknames=('梓喵', 'あずにゃん', 'azusa')),
        ),
        label='轻音 HTT', group='少女乐队', unit_ja='放課後ティータイム',
        scene_hint='樱丘高中轻音部木质活动室、午后红茶与草莓蛋糕、放学后河堤台阶与夕阳铁桥，温暖松弛',
        unit_aliases=('Ho-Kago Tea Time',),
        subunits=(
            ('桜高軽音部', ('平沢唯', '秋山澪', '田井中律', '琴吹紬')),
        ),
    ),
    "jelee": Work(
        '夜のクラゲは泳げない', 'ヨルクラ', ("Jellyfish Can't Swim in the Night",),
        _roles(
            Role('光月まひる', ('Mahiru Kozuki', 'Kozuki Mahiru'), '浅棕色齐耳柔和短波波头、暖棕色眼眸', nicknames=('光月真昼', 'まひる', '真昼', '海月ヨル', 'mahiru')),
            Role('山ノ内花音', ('Kanon Yamanouchi', 'Yamanouchi Kanon'), '明亮金黄色长直发、清亮蓝色眼眸', nicknames=('山之内花音', '花音', '橘ののか', 'kanon')),
            Role('渡瀬キウイ', ('Kiui Watase', 'Watase Kiui'), '鲜亮粉色齐耳短发配黄色小发饰、青绿色眼眸', nicknames=('渡濑绮羽衣', 'キウイ', '绮羽衣', '竜ヶ崎ノクス', 'kiui')),
            Role('高梨・キム・アヌーク・めい', ('Mei Takanashi', 'Kim Anouk Mei'), '乌黑齐刘海姬发式长直发、紫色眼眸', nicknames=('高梨芽衣', '木村ちゃん', 'アヌーク', 'めい')),
        ),
        label='JELEE', group='少女乐队', unit_ja='JELEE',
        scene_hint='涩谷深夜霓虹街头、发光水母涂鸦壁画、天台夜风与深夜家庭餐厅，潮流多变私服',
    ),
    "gakumas": Work(
        '学園アイドルマスター', '学マス', ('Gakuen Idolmaster', 'Idolmaster Gakuen', 'Gakumas', '初星学園'),
        _roles(
            Role('花海咲季', ('Saki Hanami', 'Hanami Saki'), '赤茶色微卷双马尾、蓝紫眼眸', nicknames=('咲季',)),
            Role('月村手毬', ('Temari Tsukimura', 'Tsukimura Temari'), '深青灰色披肩长发、层次发梢、黄绿眼眸', nicknames=('手毬',)),
            Role('藤田ことね', ('Kotone Fujita', 'Fujita Kotone'), '金色双麻花辫、金棕眼眸', nicknames=('ことね',)),
            Role('有村麻央', ('Mao Arimura', 'Arimura Mao'), '浅藕粉色侧分短波波头、蓝紫眼眸', nicknames=('麻央',)),
            Role('葛城リーリヤ', ('Lilja Katsuragi', 'Katsuragi Lilja', 'Katsuragi Lilya'), '银白及下颌短波波头、浅蓝丝带发夹、冰蓝眼眸', nicknames=('リーリヤ',)),
            Role('倉本千奈', ('China Kuramoto', 'Kuramoto China'), '暖浅茶棕长直发、侧分刘海配金色发饰、暖茶棕色眼眸', nicknames=('千奈',)),
            Role('紫雲清夏', ('Sumika Shiun', 'Shiun Sumika'), '鲜橙色长发、侧边细编发、翠绿眼眸', nicknames=('清夏',)),
            ('篠澤広', ('Hiro Shinosawa', 'Shinosawa Hiro', '篠沢広'), '浅米金长直发、发尾深灰外翻、黑色交叉发卡、琥珀眼眸'),
            Role('姫崎莉波', ('Rinami Himesaki', 'Himesaki Rinami'), '浅茶棕及腰长发、侧编发、蓝紫眼眸', nicknames=('莉波',)),
            Role('花海佑芽', ('Ume Hanami', 'Hanami Ume'), '暖栗红短发、侧发束与呆毛、琥珀眼眸', nicknames=('佑芽',)),
            Role('十王星南', ('Sena Juo', 'Juo Sena'), '淡金渐变粉色的波浪长发、蓝紫眼眸', nicknames=('星南',)),
            Role('秦谷美鈴', ('Misuzu Hataya', 'Hataya Misuzu'), '深绀紫齐下颌短发、波波头别白花、淡紫灰眼眸', nicknames=('美鈴',)),
            ('雨夜燕', ('Tsubame Amaya', 'Amaya Tsubame', '雨夜 燕'), '深青黑高马尾、深色发结、蓝绿眼眸'),
            ('氷渡香名江', ('Kanae Hiwatari', 'Hiwatari Kanae', '氷渡 香名江'), '灰亚麻色低盘发、白蕾丝发箍、浅橄榄灰眼眸'),
        ),
        label='学偶', group='偶像大师', unit_ja='初星学園', match_unit=False,
        scene_hint='初星学园练习室镜前、夕阳天台、学园林荫道、咖啡厅小憩或闪耀舞台追光',
        max_per_shot=3,
        pair_seeds=(
            ('花海咲季', '月村手毬'),
            ('葛城リーリヤ', '紫雲清夏'),
            ('十王星南', '秦谷美鈴'),
            ('花海咲季', '花海佑芽'),
            ('篠澤広', '倉本千奈'),
            ('有村麻央', '姫崎莉波'),
            ('月村手毬',),
            ('藤田ことね',),
        ),
    ),
    "imas_cg": Work(
        'アイドルマスター シンデレラガールズ', 'デレマス',
        ('Cinderella Girls', 'THE IDOLM@STER CINDERELLA GIRLS', 'デレステ'),
        _roles(
            Role('依田芳乃', ('Yoshino Yoda', 'Yoda Yoshino'), '浅茶色柔和波浪长发配双侧小辫与淡花小饰、灰绿色温润清透眼眸、娇小空灵古韵少女气质', nicknames=('芳乃', 'よしのん', 'yoshino')),
            Role('久川凪', ('Nagi Hisakawa', 'Hisakawa Nagi'), '银白长发，齐刘海与单侧细编发，脸侧蓬松，耳下用黑色蝴蝶结系成低双马尾，两束长发垂在肩前卷至腰间、红棕色淡然眼眸、懒散软萌双子姐姐', nicknames=('凪', 'nagi', 'なー')),
            Role('久川颯', ('Hayate Hisakawa', 'Hisakawa Hayate'), '暖米茶色及腰微卷长发自然披散，侧分刘海露额，发际一侧有细辫、清透浅蓝色明亮眼眸、元气灵动软萌双子妹妹', nicknames=('颯', '飒', 'hayate', 'はー')),
            Role('藤原肇', ('Hajime Fujiwara', 'Fujiwara Hajime'), '深茶棕色柔和披肩长直发、温润深棕色眼眸、沉静秀雅的陶艺少女气质', nicknames=('肇', 'hajime')),
            Role('橘ありす', ('Arisu Tachibana', 'Tachibana Arisu'), '深茶棕色顺滑及腰长直发配侧分齐刘海、深红棕色认真清澈眼眸、娇小端庄早熟少女气质', nicknames=('橘爱丽丝', 'ありす', 'arisu')),
            Role('櫻井桃華', ('Momoka Sakurai', 'Sakurai Momoka'), '明亮柔和金黄色及肩微卷发配左侧细麻花辫与发箍、清透翠绿色优雅温柔眼眸、娇小精致千金大小姐气质', nicknames=('樱井桃华', '桃華', '桃华', 'momoka')),
            Role('双葉杏', ('Anzu Futaba', 'Futaba Anzu'), '浅杏金色及腰顺滑长直发、暖棕色慵懒软萌大眼眸、139cm 极致娇小摆烂少女身形', nicknames=('双叶杏', 'あんず', 'anzu')),
            Role('輿水幸子', ('Sachiko Koshimizu', 'Koshimizu Sachiko'), '浅淡薰衣草紫灰色蓬松齐耳短波波头、柔和紫灰色自信微俏眼眸、142cm 娇小傲娇可爱少女身形', nicknames=('舆水幸子', '幸子', 'sachiko')),
            Role('神崎蘭子', ('Ranko Kanzaki', 'Kanzaki Ranko'), '银灰色微卷高位双马尾长发、深绯红色明亮眼眸、娇小精致古典少女气质', nicknames=('神崎兰子', '蘭子', '兰子', 'ranko')),
            Role('鷺沢文香', ('Fumika Sagisawa', 'Sagisawa Fumika'), '乌黑柔顺过肩长直发配柔和微长刘海、清澈宝蓝色沉静温柔眼眸、知性内敛文学少女气质', nicknames=('鹭泽文香', '文香', 'fumika')),
            Role('諸星きらり', ('Kirari Moroboshi', 'Moroboshi Kirari'), '暖橘金色蓬松大波浪中长卷发、暖茶棕色元气温柔大眼眸、186cm 超级高挑却软萌甜美的少女气质', nicknames=('诸星琪拉莉', '琪拉莉', 'きらり', 'kirari')),
            Role('二宮飛鳥', ('Asuka Ninomiya', 'Ninomiya Asuka'), '珊瑚橘粉色层次中短发配双侧渐变浅蓝细长编发、亮紫红色凛然清冷眼眸、帅气俊美中性酷系少女气质', nicknames=('二宫飞鸟', '飛鳥', '飞鸟', 'asuka')),
            Role('白坂小梅', ('Koume Shirasaka', 'Shirasaka Koume'), '浅金黄色齐耳短波波头、长斜刘海自然遮住右眼、柔和茶褐色怯生生大眼眸、142cm 娇小纤细少女身形', nicknames=('小梅', 'koume')),
            Role('星輝子', ('Syoko Hoshi', 'Hoshi Syoko', 'Shoko Hoshi'), '银白微泛浅灰的长直发配头顶长呆毛与左侧洋红挑染、浅灰红色大眼眸、142cm 娇小少女身形', nicknames=('星辉子', '輝子', '辉子', 'syoko')),
        ),
        label='灰姑娘女孩', group='偶像大师', unit_ja='シンデレラガールズ', match_unit=False,
        scene_hint='雨后山间木廊与清澈溪畔、东京街角甜品店与旧书店、晴朗天台、洋馆红茶露台与放学站台',
        subunits=(
            ('miroir', ('久川凪', '久川颯')),
            ('山紫水明', ('依田芳乃', '藤原肇')),
            ('U149', ('橘ありす', '櫻井桃華')),
            ('あんきら', ('双葉杏', '諸星きらり')),
            ('Dark Illuminate', ('神崎蘭子', '二宮飛鳥')),
            ("142's", ('輿水幸子', '白坂小梅', '星輝子')),
            ('文香＆ありす', ('鷺沢文香', '橘ありす')),
        ),
        max_per_shot=3,
        pair_seeds=(
            ('久川凪', '久川颯'),
            ('橘ありす', '櫻井桃華'),
            ('双葉杏', '諸星きらり'),
            ('神崎蘭子', '二宮飛鳥'),
            ('輿水幸子', '白坂小梅', '星輝子'),
            ('鷺沢文香', '橘ありす'),
            ('依田芳乃', '藤原肇'),
            ('橘ありす',),
            ('櫻井桃華',),
            ('双葉杏',),
            ('輿水幸子',),
            ('神崎蘭子',),
            ('鷺沢文香',),
            ('依田芳乃',),
        ),
    ),
    "imas_ml": Work(
        'アイドルマスター ミリオンライブ！', 'ミリマス',
        ('Million Live!', 'THE IDOLM@STER MILLION LIVE!', 'ミリシタ', 'MLTD'),
        _roles(
            Role('周防桃子', ('Momoko Suou', 'Suou Momoko', 'Momoko Suo'), '浅蜂蜜茶棕色及肩微卷发、清澈天蓝色认真傲娇眼眸、娇小早熟少女身形', nicknames=('桃子', 'momoko')),
            Role('箱崎星梨花', ('Serika Hakozaki', 'Hakozaki Serika'), '浅栗棕色蓬松长双马尾配清秀丝带与头顶呆毛、柔和灰棕色纯真大小姐大眼眸、娇小软萌气质', nicknames=('星梨花', 'serika')),
            Role('望月杏奈', ('Anna Mochizuki', 'Mochizuki Anna'), '浅紫罗兰色顺滑长直发配头顶小呆毛、清澈青绿色明亮大眼眸、娇小灵动少女气质', nicknames=('杏奈', 'あんな')),
            Role('七尾百合子', ('Yuriko Nanao', 'Nanao Yuriko'), '深青蓝色及肩短中发、暖金棕色清澈大眼眸、爱幻想的元气少女气质', nicknames=('百合子', 'yuriko')),
            Role('中谷育', ('Iku Nakatani', 'Nakatani Iku'), '乌黑柔和齐肩短波波头、明亮深棕色懂事大眼眸、娇小可爱小学生身形', nicknames=('小育', 'いく', 'iku')),
            Role('北沢志保', ('Shiho Kitazawa', 'Kitazawa Shiho'), '深茶棕色微卷过肩长发、暖灰棕色凛然认真眼眸、外冷内热的清秀少女气质', nicknames=('北泽志保', '志保', 'shiho')),
        ),
        label='百万现场', group='偶像大师', unit_ja='765プロライブ劇場', match_unit=False,
        scene_hint='765 剧场练习室与休息区沙发、放学黄昏商业街、甜品咖啡厅窗边、旧书店与微风天台',
        subunits=(
            ('成長Chu→LOVER!!', ('望月杏奈', '七尾百合子')),
            ('桃子＆育', ('周防桃子', '中谷育')),
            ('星梨花＆志保', ('箱崎星梨花', '北沢志保')),
        ),
        max_per_shot=3,
        pair_seeds=(
            ('望月杏奈', '七尾百合子'),
            ('周防桃子', '中谷育'),
            ('箱崎星梨花', '北沢志保'),
            ('周防桃子', '箱崎星梨花'),
            ('周防桃子',),
            ('箱崎星梨花',),
            ('望月杏奈',),
            ('七尾百合子',),
        ),
    ),
    "imas_sc": Work(
        'アイドルマスター シャイニーカラーズ', 'シャニマス',
        ('Shiny Colors', 'THE IDOLM@STER SHINY COLORS', 'シャニソン', '283プロ'),
        _roles(
            Role('杜野凛世', ('Rinze Morino', 'Morino Rinze'), '深绀蓝黑色柔和短波波头（或低扎发束）配素雅小发夹、深绯红色清澈含情眼眸、大和抚子般古典温婉深情气质', nicknames=('凛世', 'rinze')),
            Role('福丸小糸', ('Koito Fukumaru', 'Fukumaru Koito'), '深紫绀色微卷双马尾配两侧细编发、莓紫红色清澈怯生生大眼眸、娇小努力家少女气质', nicknames=('小糸', 'koito')),
            Role('浅倉透', ('Toru Asakura', 'Asakura Toru', 'Tooru Asakura'), '深茶灰微泛青调清爽层次短发、清冷通透浅青蓝渐变琥珀眼眸、自然随性清澈少女气质', nicknames=('浅仓透', '透', 'toru')),
            Role('樋口円香', ('Madoka Higuchi', 'Higuchi Madoka'), '暖栗棕色微卷齐下巴短发配左侧细发卡、左眼下小泪痣、浅莓紫清冷眼眸', nicknames=('樋口圆香', '円香', '圆香', 'madoka')),
            Role('市川雛菜', ('Hinana Ichikawa', 'Ichikawa Hinana'), '暖浅茶金色蓬松卷双马尾配细丝带、柔和灰棕色笑眼、甜软明朗气质', nicknames=('市川雏菜', '雛菜', '雏菜', 'hinana')),
            Role('小宮果穂', ('Kaho Komiya', 'Komiya Kaho'), '暖珊瑚红色外翘层次中长发配头顶呆毛、红棕色灿烂元气大眼眸、天真热血的高挑小学生少女气质', nicknames=('小宫果穗', '果穂', '果穗', 'kaho')),
            Role('大崎甜花', ('Tenka Osaki', 'Osaki Tenka'), '暖枣红栗色及腰顺滑长直发、暖金琥珀色温和圆润眼眸、软萌宅系温柔姐姐气质', nicknames=('甜花', 'tenka')),
            Role('大崎甘奈', ('Amana Osaki', 'Osaki Amana'), '暖枣红栗色双低扎发束长发配深色大发圈、暖金琥珀色明亮笑眼、甜美时尚温柔妹妹气质', nicknames=('甘奈', 'amana')),
            Role('西城樹里', ('Juri Saijo', 'Saijo Juri', 'Juri Saijou'), '明亮浅金色清爽齐耳层次短发、亮紫红色爽朗英气又带温柔感的眼眸', nicknames=('西城树里', '樹里', '树里', 'juri')),
            Role('桑山千雪', ('Chiyuki Kuwayama', 'Kuwayama Chiyuki'), '深亚麻棕色柔顺过肩长发配单侧长麻花辫与头顶呆毛、暖浅茶棕色温柔包容眼眸', nicknames=('千雪', 'chiyuki')),
        ),
        label='闪耀色彩', group='偶像大师', unit_ja='283プロダクション', match_unit=False,
        scene_hint='夏末海堤与无人车站、雨天旧音乐室、微雪旧书茶室、商店街夕阳与放学坡道',
        subunits=(
            ('ノクチル', ('浅倉透', '樋口円香', '福丸小糸', '市川雛菜')),
            ('放課後クライマックスガールズ', ('小宮果穂', '杜野凛世', '西城樹里')),
            ('アルストロメリア', ('大崎甘奈', '大崎甜花', '桑山千雪')),
            ('甜甘姉妹', ('大崎甜花', '大崎甘奈')),
        ),
        max_per_shot=4,
        pair_seeds=(
            ('大崎甜花', '大崎甘奈'),
            ('小宮果穂', '西城樹里'),
            ('小宮果穂', '杜野凛世', '西城樹里'),
            ('大崎甘奈', '大崎甜花', '桑山千雪'),
            ('浅倉透', '樋口円香'),
            ('福丸小糸', '市川雛菜'),
            ('杜野凛世', '福丸小糸'),
            ('浅倉透', '樋口円香', '福丸小糸', '市川雛菜'),
            ('小宮果穂',),
            ('大崎甜花',),
            ('杜野凛世',),
        ),
    ),
    "niigo": Work(
        'プロジェクトセカイ カラフルステージ！ feat. 初音ミク', 'プロセカ', ('Project SEKAI',),
        _roles(
            Role('宵崎奏', ('Kanade Yoisaki', 'Yoisaki Kanade'), '银白微泛淡蓝超长发、清透青蓝色眼眸、娇小纤薄骨相', re.compile(r'(?<![演合伴独弹吹前间变节重])奏(?![乐曲响])'), nicknames=('小奏',)),
            Role('朝比奈まふゆ', ('Mafuyu Asahina', 'Asahina Mafuyu'), '深紫蓝色侧马尾长发、深紫蓝色沉静眼眸', nicknames=('朝比奈真冬', 'まふゆ', '真冬', 'mafuyu')),
            Role('東雲絵名', ('Ena Shinonome', 'Shinonome Ena'), '暖栗棕色外翘及肩波波头配侧边细编发、琥珀棕色眼眸', nicknames=('东云绘名', '絵名', '绘名', 'ena')),
            Role('暁山瑞希', ('Mizuki Akiyama', 'Mizuki Akiyama'), '柔粉色侧马尾微卷发配蝴蝶结发饰、粉红色灵动眼眸', nicknames=('晓山瑞希', '瑞希', 'mizuki')),
        ),
        label='25時', group='虚拟歌手', unit_ja='25時、ナイトコードで。',
        scene_hint='凌晨一点（25:00）的双屏电脑微光房间、深夜便利店、无人天桥与空旷清冷的「何もないセカイ」',
        unit_aliases=('Nightcord at 25:00',),
    ),
    "vwp": Work(
        'KAMITSUBAKI STUDIO', '神椿', ('SINSEKAI STUDIO', 'V.W.P -Virtual Witch Phenomenon-', '音楽的同位体'),
        _roles(
            Role('花譜', ('KAF (KAMITSUBAKI)',), '樱粉色齐刘海头发（短波波头或耳后对称低编发）、蓝紫色通透眼眸', nicknames=('花谱',)),
            Role('理芽', ('RIM (KAMITSUBAKI)',), '深宝蓝至靛蓝色齐下巴内扣波波头短发（斜分齐刘海、脑后带红蓝细发束）、深紫蓝色眼眸、双耳菱形几何耳坠、清冷酷感少女气质', nicknames=('rim',)),
            ('春猿火', ('Harusaruhi',), '深蓝黑色长直发配洋红与亮青蓝双色挑染及右侧细麻花辫、琥珀金色眼眸、常戴头戴式耳机'),
            Role('ヰ世界情緒', ('Isekaijoucho', 'Isekai Joucho'), '浅银白至淡象牙白超长微卷发、长刘海轻遮右眼、淡灰紫至浅灰蓝清透左瞳、头侧花朵与黑色丝带发饰', nicknames=('异世界情绪', '情緒')),
            Role('幸祜', ('KOKO (KAMITSUBAKI)',), '深蓝黑色分层超长直发配浅紫蓝内层挑染、蓝紫色锐利眼眸、双耳黑色几何耳饰', nicknames=('koko',)),
        ),
        label='神椿 V.W.P', group='虚拟歌手', unit_ja='V.W.P',
        scene_hint='都市废墟与晴空交界、雨夜天台、漂浮花瓣或暗黑童话舞台',
        extra_roles=_roles(
            ('CIEL', (), '浅天空蓝至淡灰蓝色齐肩微卷中短发、中分偏斜刘海、淡灰蓝色清透眼眸、左耳上方黑金羽翼蝴蝶结发饰'),
            ('明透', ('ASU (SINSEKAI)',), '暖棕茶褐色微卷短发配浅色高光挑染、翠绿色灵动眼眸、耳侧细长耳饰'),
            ('存流', ('ARU (SINSEKAI)',), '深靛蓝至蓝黑色蓬松内扣波波头短发、黄绿色眼眸、发箍与弧形耳饰'),
            ('可不', ('KAFU',), '纯白银色齐颈波波头短发配齐刘海与后颈两缕细长白发、紫蓝外圈带洋红瞳心的清透眼眸、右侧头顶黑色带黄三角发卡'),
            ('裏命', ('RIME (Isotope)',), '纯白色齐下巴波波头短发配斜分刘海与左侧内层深宝蓝挑染、深蓝紫带粉紫瞳心眼眸、右侧黑底红点菱形发饰'),
            ('星界', ('SEKAI (Isotope)',), '象牙白至浅银灰色超长微卷发、浓密长刘海遮住右眼、浅青蓝色清透左瞳、左侧黑饰配紫色长流苏发带'),
            ('羽累', ('HARU (Isotope)',), '纯白银色超长直发配齐刘海与右侧单条细麻花辫、青蓝渐变粉紫双色眼眸、头戴式耳机'),
            ('狐子', ('COKO (Isotope)',), '银白向冰蓝渐变的凌乱中短碎发、冰蓝色清透眼眸、头顶一对白底冰蓝渐变大狐狸耳与冰蓝菱形耳坠'),
        ),
        extra_units=(
            ('Albemuth', ('明透', '存流')),
        ),
    ),
    "vsinger": Work(
        'バーチャルシンガー', '', ('VOCALOID', 'Synthesizer V'),
        _roles(
            Role('鹿乃', ('鹿乃まほろ', 'Kano Mahoro'), '浅茶棕至亚麻棕色及肩微卷短发（内层可带淡天蓝挑染与侧细辫）、头顶一对小巧米棕色小鹿角与垂耳小鹿耳、蓝紫渐变清透大眼眸、娇小甜美气质', nicknames=('kano',)),
            Role('湊あくあ', ('Minato Aqua', 'Aqua Minato'), '樱花粉配内层天蓝渐变挑染的高双马尾与弯弧呆毛、粉紫色大眼眸、船锚白蕾丝头饰与深蓝蝴蝶结发饰', nicknames=('凑阿库娅', '阿夸', 'あくあ')),
            Role('星街すいせい', ('Hoshimachi Suisei', 'Suisei Hoshimachi'), '彗星冰蓝色侧马尾长发配星形发饰、宝石蓝色眼眸', nicknames=('星街彗星', '星街', 'すいせい')),
            Role('初音ミク', ('Hatsune Miku', 'Miku Hatsune'), '标志性葱青绿蓝超长双马尾、青蓝色清澈眼眸', nicknames=('初音未来', '初音', 'miku')),
            Role('名取さな', ('Natori Sana', 'Sana Natori'), '浅蜂蜜米金色顺滑及腰长发配高双小发束与粉白蝴蝶结发饰、清亮绯红玫瑰色大眼眸、纤细娇小俏皮少女气质', nicknames=('名取', 'さな', 'natori')),
        ),
        label='歌姬与V', group='虚拟歌手', unit_ja='バーチャルシンガー', match_unit=False, max_per_shot=2,
        scene_hint='星空窗边、夜色天台、录音室暖光或清透舞台追光',
        extra_roles=_roles(
            ('東雪蓮', ('Azuma Seren', 'Seren Azuma'), '银白色中长发配高位两小撮短双马尾与头顶弯弧呆毛、浅银蓝色眼眸、蓝紫与粉蓝花朵流苏发饰、银色十字架耳坠'),
            ('稀羽すう', ('Usuha Su',), '雾霾灰蓝色不对称柔顺短中发、头顶蓝色花朵与米白蝴蝶结发箍、淡紫蓝色清透眼眸、腰后洁白大羽翼'),
            ('ダズビー', ('DAZBEE',), '蜂蜜茶金色长发常梳成蓬松粗麻花辫、发丝内层带薄荷绿挑染与头顶小呆毛、清澈薄荷蓝绿色眼眸'),
            ('ナナヲアカリ', ('Nanawo Akari', 'ダ天使'), '亮桃粉至淡紫粉色齐刘海中短发（双丸子头或披肩发别粉色 X 形发夹）、头顶浮空天使光环与背后小巧白色天使翅膀、紫蓝粉渐变慵懒大眼眸'),
            ('Akie秋绘', ('Akie秋絵',), '暖杏桃粉橘色及腰长发配头顶小呆毛、暖琥珀红棕色大眼眸、白色细发箍与左侧红枫叶蝴蝶结发饰'),
            ('田中ヒメ', ('Tanaka Hime',), '樱花粉高马尾长发配中式双丸子发髻与红粉丝带、紫红色元气眼眸'),
            ('鈴木ヒナ', ('Suzuki Hina',), '浅金色波浪长发配几缕蓝色挑染、紫粉色清亮眼眸'),
            ('戌亥とこ', ('Inui Toko',), '深棕黑色蓬松及肩发配一对竖起黑褐色尖犬耳、金琥珀色温和眼眸'),
            ('町田ちま', ('Machita Chima',), '浅金色蓬松大波浪长卷发、紫灰色温柔眼眸、娇小身形'),
            ('キズナアイ', ('Kizuna AI',), '浅茶棕长发配内层亮粉挑染与头顶晃动粉色心形双瓣发箍、蓝绿色清澈眼眸'),
            ('P丸様。', ('P丸様｡',), '金黄渐变珊瑚粉色双马尾配呆毛、橙金暖棕色灵动眼眸、头顶常趴一只圆润黄色小鸡'),
            ('雨衣', ('Adeliae',), '米白至浅奶白色齐下颌短波波头配白色毛绒耳罩头饰、红色清澈眼眸'),
            ('GUMI', ('Megpoid',), '鲜亮草绿色外翘短发配耳前细长鬓发、头顶红紫镜片银框护目镜、翠绿色大眼眸'),
            ('洛天依', ('Luo Tianyi',), '银灰色短发配头顶双环发髻与胸前两条细长发辫、浅蓝花形发饰、翡翠绿色大眼眸'),
            ('鏡音リン', ('Kagamine Rin',), '亮金黄色齐肩波波短发配头顶大白色蝴蝶结发带与右侧白发夹、青蓝色大眼眸'),
            ('鏡音レン', ('Kagamine Len',), '亮金黄色蓬松外翘短发配脑后小短马尾、青蓝色大眼眸'),
            ('巡音ルカ', ('Megurine Luka',), '淡樱粉色及腰长直发配金色链环头饰、清澈矢车菊蓝色眼眸'),
        ),
        extra_units=(
            ('HIMEHINA', ('田中ヒメ', '鈴木ヒナ')),
            ('Nornis', ('戌亥とこ', '町田ちま')),
        ),
    ),
    "ba_sweets": Work(
        'ブルーアーカイブ', 'ブルアカ', ('Blue Archive',),
        _roles(
            Role('柚鳥ナツ', ('Natsu Yutori', 'Yutori Natsu'), '浅牛奶粉色及肩发配右侧高扎侧马尾、白色丝带发饰与头顶呆毛、粉白色光环、深莓红色微困半垂眼眸、娇小慵懒少女气质', nicknames=('柚鸟夏', '小夏', 'ナツ')),
            Role('杏山カズサ', ('Kazusa Kyouyama', 'Kyouyama Kazusa'), '深紫黑色及肩短发配粉紫内层挑染、一对深色竖猫耳与猫尾、红粉色锐利又带傲娇感的眼眸', nicknames=('杏山和纱', '和纱', 'カズサ')),
            Role('伊原木ヨシミ', ('Yoshimi Ibaraki', 'Ibaraki Yoshimi'), '金色蓬松大双马尾配粉橘挑染与黄色兔耳形光环、暖棕色灵动眼眸、娇小傲娇少女身形', nicknames=('伊原木好美', '好美', 'ヨシミ')),
            Role('栗村アイリ', ('Airi Kurimura', 'Kurimura Airi'), '深巧克力棕色中长发配薄荷绿发带蝴蝶结、薄荷绿色温柔眼眸、文静甜美少女气质', nicknames=('栗村爱莉', '爱莉', 'アイリ')),
        ),
        label='放课后甜点部', group='游戏少女', unit_ja='放課後スイーツ部',
        unit_aliases=('After-School Sweets Club',),
        scene_hint='圣三一商店街午后甜品店卡座、蛋糕橱窗、牛奶杯与放学夕阳街道',
    ),
    "ba_gamedev": Work(
        'ブルーアーカイブ', 'ブルアカ', ('Blue Archive',),
        _roles(
            Role('天童アリス', ('Alice Tendou', 'Tendou Alice', 'Aris Tendou'), '超长顺滑深海蓝黑色直发垂至脚踝、头顶方形科技感蓝色光环、清澈天蓝色眼眸', nicknames=('天童爱丽丝',)),
            Role('才羽モモイ', ('Momoi Saiba', 'Saiba Momoi'), '金色短波波头配粉色猫耳耳机发箍与粉色猫尾、桃粉色元气眼眸', nicknames=('才羽桃井', '桃井', 'モモイ')),
            Role('才羽ミドリ', ('Midori Saiba', 'Saiba Midori'), '金色短波波头配绿色猫耳耳机发箍与猫尾、翠绿色文静眼眸', nicknames=('才羽绿', 'ミドリ')),
            Role('花岡ユズ', ('Yuzu Hanaoka', 'Hanaoka Yuzu'), '绯红至洋红色蓬松及腰长卷发、蓝紫至粉紫色害羞怯生生的大眼眸、娇小身形', nicknames=('花冈柚子', 'ユズ')),
        ),
        label='游戏开发部', group='游戏少女', unit_ja='ゲーム開発部',
        unit_aliases=('Game Development Department',),
        scene_hint='堆满复古 CRT 显示器与游戏卡带的千年学园游戏开发部活动室、街机厅微光',
    ),
    "ba_trinity": Work(
        'ブルーアーカイブ', 'ブルアカ', ('Blue Archive',),
        _roles(
            Role('白洲アズサ', ('Azusa Shirasu', 'Shirasu Azusa'), '纯白银色顺滑长发配紫黑色蝴蝶结发饰与金色菱形光环、紫红色清冷认真眼眸、背后小巧银白羽翼', nicknames=('白洲梓',)),
            Role('聖園ミカ', ('Mika Misono', 'Misono Mika'), '樱花粉长发挽成单侧柔和侧卷发束、发尾微泛浅金、金琥珀色明亮眼眸、背后洁白天使羽翼与星轨光环', nicknames=('圣园未花', '未花', 'ミカ')),
            Role('伊落マリー', ('Mari Iochi', 'Iochi Mari'), '暖蜜橘色中长发、头顶一对深色三角猫耳与金色光环、浅蓝色温柔眼眸', nicknames=('伊落玛丽', '玛丽', 'マリー')),
            Role('下江コハル', ('Koharu Shimoe', 'Shimoe Koharu'), '草莓粉及肩中短发配呆毛、粉红色光环、头部两侧与腰间小巧黑色羽翼、玫红色慌张害羞眼眸', nicknames=('下江小春', '小春', 'コハル')),
            Role('阿慈谷ヒフミ', ('Hifumi Ajitani', 'Ajitani Hifumi'), '浅奶茶米金色柔顺长发配单侧细编发与金色光环、珊瑚橘粉色温和眼眸', nicknames=('阿慈谷日富美', '日富美', 'ヒフミ')),
        ),
        label='圣三一与补习部', group='游戏少女', unit_ja='トリニティ・補習授業部', match_unit=False, max_per_shot=3,
        scene_hint='圣三一古典回廊、礼拜堂彩窗光影、茶会庭院与补习部老教室',
        subunits=(
            ('補習授業部', ('白洲アズサ', '下江コハル', '阿慈谷ヒフミ')),
        ),
    ),
    "ba_kivotos": Work(
        'ブルーアーカイブ', 'ブルアカ', ('Blue Archive',),
        _roles(
            Role('小鳥遊ホシノ', ('Hoshino Takanashi', 'Takanashi Hoshino'), '柔和樱花粉长发配头顶长呆毛、一金一蓝异色慵懒半垂眼眸、粉色光环、娇小身形', nicknames=('小鸟游星野', '星野', 'ホシノ')),
            Role('砂狼シロコ', ('Shiroko Sunaookami', 'Sunaookami Shiroko'), '银灰白色及肩短发配一对灰色竖狼耳与青蓝双环光环、冰青蓝色沉静眼眸', nicknames=('砂狼白子', '白子', 'シロコ')),
            Role('アロナ', ('Arona (Blue Archive)',), '清透天空蓝短波波头配侧边白色大蝴蝶结发夹、刘海遮住左眼、倾斜的青蓝圆环光环、蔚蓝色元气眼眸', nicknames=('阿洛娜',)),
            Role('プラナ', ('Plana (Blue Archive)',), '纯白银灰长发与遮过眉眼的碎刘海、淡粉色光环、星空灰紫色安静眼眸', nicknames=('普拉娜',)),
            Role('春原ココナ', ('Kokona Sunohara', 'Sunohara Kokona'), '银灰白色长发配一对白色竖起兽耳与浅蓝光环、金琥珀色认真又娇憨的大眼眸、娇小幼态身形', nicknames=('春原心奈', '心奈', 'ココナ')),
            Role('丹花イブキ', ('Ibuki Tanga', 'Tanga Ibuki'), '亮金色柔顺长发配小巧黑色恶魔角、金色尖芒光环、小巧黑色蝠翼与桃心尾巴、金黄色天真大眼眸、娇小幼态身形', nicknames=('丹花伊吹', '伊吹', 'イブキ')),
        ),
        label='阿拜多斯与什亭之匣', group='游戏少女', unit_ja='アビドス・シッテムの箱', match_unit=False, max_per_shot=3,
        scene_hint='晴空浅滩水面の教室窗边、阿拜多斯夕阳天台、海边骑行公路与雨后街道',
        subunits=(
            ('アロナとプラナ', ('アロナ', 'プラナ')),
            ('アビドス', ('小鳥遊ホシノ', '砂狼シロコ')),
        ),
    ),
    "zzz_aod": Work(
        'ゼンレスゾーンゼロ', 'ゼンゼロ', ('Zenless Zone Zero', '绝区零'),
        _roles(
            Role('千夏', ('Chinatsu (ZZZ)', 'ちなつ'), '薄荷浅绿色蓬松侧高半马尾微卷发、斜刘海配黑色小发卡与青绿蝴蝶结发饰、清透黄绿色微傲娇眼眸', nicknames=('千夏（绝区零）', '妄想天使', '妄想エンジェル', 'Angels of Delusion')),
            Role('席德', ('Seed (ZZZ)', 'シード', '芙罗拉', 'Flora (ZZZ)'), '清透冰水蓝色微卷短发配左侧单条麻花辫、头顶呆毛与四叶草发卡、翠青色澄澈眼眸、153cm 娇小纤细身形', nicknames=('席德（绝区零）',)),
        ),
        label='千夏与席德', group='游戏少女', unit_ja='新エリー都', match_unit=False,
        unit_aliases=('妄想天使与席德',),
        scene_hint='新艾利都六分街复古音像店、霓虹地下 Live 舞台、街头涂鸦巷与机工整备角落',
        subunits=(('妄想天使', ('千夏',)),),
        extra_units=(('妄想エンジェル', ('千夏',)), ('Angels of Delusion', ('千夏',))),
    ),
    "wuthering": Work(
        '鳴潮', '鸣潮', ('Wuthering Waves', '星炬学院', '星炬学園'),
        _roles(
            Role('达妮娅', ('ダーニャ', 'Denia', '達妮婭'), '柔和浅樱粉至淡粉白渐变超长微卷发、发尾内层冰蓝白挑染、头顶小呆毛与黑色花边发箍、左侧小侧马尾配白蓝翼形发饰与细编发、淡紫蓝渐变微垂慵懒眼眸、温柔带一点神秘感的精致少女气质', nicknames=('娅娅', '妮娅', 'daniya')),
            Role('西格莉卡', ('シグリカ', 'Sigrika'), '鲜亮柑橘橙色丰盈长发编成双侧蓬松灯笼结麻花辫、配白色星翼发饰与深色丝带、精灵尖耳、清澈薄荷青绿泛琥珀的明亮大眼眸、灿烂元气活泼少女气质', nicknames=('粑粑柑', '耙耙柑', '橘橘宝', 'xigelika')),
        ),
        label='鸣潮', group='游戏少女', unit_ja='星炬学院', match_unit=False,
        scene_hint='拉海洛星炬学院阳光走廊与窗边课桌、午后甜品咖啡馆、微风天台与星夜长廊',
        subunits=(
            ('星炬学院', ('达妮娅', '西格莉卡')),
        ),
        max_per_shot=2,
        pair_seeds=(
            ('达妮娅', '西格莉卡'),
            ('达妮娅',),
            ('西格莉卡',),
        ),
    ),
    "gochiusa": Work(
        'ご注文はうさぎですか？', 'ごちうさ', ('Gochiusa', '请问您今天要来点兔子吗'),
        _roles(
            Role('香風智乃', ('Chino Kafuu', 'Kafuu Chino'), '冰水蓝微泛淡紫的柔顺及腰长直发、两侧交叉发卡、清澈宝蓝色眼眸、可伴随白色毛茸茸安哥拉兔提比（ティッピー）、娇小安静少女气质', nicknames=('香风智乃', '智乃', 'チノ', 'chino')),
            Role('保登心愛', ('Cocoa Hoto', 'Hoto Cocoa'), '暖杏橘粉色微翘及肩鲍伯短发、左侧樱花形发卡、紫罗兰色明亮元气眼眸', nicknames=('保登心爱', '心愛', '心爱', 'ココア', 'cocoa')),
            Role('天々座理世', ('Rize Tedeza', 'Tedeza Rize', '天天座理世'), '深紫罗兰色高双马尾长发、紫蓝色干练又温柔的眼眸', nicknames=('理世', 'リゼ', 'rize')),
            Role('宇治松千夜', ('Chiya Ujimatsu', 'Ujimatsu Chiya'), '深棕黑色柔顺长直发配侧边小花发饰、祖母绿色温婉眼眸', nicknames=('千夜', 'チヤ', 'chiya')),
            Role('桐間紗路', ('Syaro Kirima', 'Kirima Syaro', 'Kirima Sharo'), '奶油浅金色微卷及肩短发配黑色发箍蝴蝶结、湛蓝色眼眸', nicknames=('桐间纱路', '紗路', '纱路', 'シャロ', 'syaro')),
        ),
        label='点兔', group='芳文与萌系', unit_ja='ラビットハウス',
        scene_hint='欧风木筋小镇石板街、Rabbit House 木质吧台手冲咖啡与午后花茶庭院',
        subunits=(
            ('智乃与心爱', ('香風智乃', '保登心愛')),
        ),
    ),
    "onimai": Work(
        'お兄ちゃんはおしまい！', 'おにまい', ('Onimai', '别当欧尼酱了', '别当哥哥了'),
        _roles(
            Role('緒山まひろ', ('Mahiro Oyama', 'Oyama Mahiro'), '浅奶茶粉米色柔顺长发配珊瑚粉内层挑染与头顶蓬松大呆毛、暖琥珀金色圆润无辜大眼眸、娇小软萌少女骨相', nicknames=('绪山真寻', '真寻', 'まひろ')),
            Role('緒山みはり', ('Mihari Oyama', 'Oyama Mihari'), '深茶褐色双侧扎小发束长直发配头顶呆毛、酒红色笑眯眯眼眸', nicknames=('绪山美波里', '美波里', 'みはり')),
            Role('穂月もみじ', ('Momiji Hozuki', 'Hozuki Momiji'), '茶褐色短发配耳侧细发夹、琥珀红棕色清爽眼眸、略带少年感又可爱的少女气质', nicknames=('穗月枫', 'もみじ')),
        ),
        label='别当哥哥了', group='芳文与萌系', unit_ja='緒山家',
        scene_hint='温暖榻榻米房间、冬日被炉、放学夕阳便利店与商店街小路',
    ),
    "kinmoza": Work(
        'きんいろモザイク', 'きんモザ', ('Kinmoza', 'Kiniro Mosaic', '黄金拼图'),
        _roles(
            Role('九条カレン', ('Karen Kujou', 'Kujou Karen'), '璀璨淡金色长发配十字发卡、灰琥珀色明亮眼眸', nicknames=('九条可怜', '可怜')),
            Role('アリス・カータレット', ('Alice Cartelet',), '柔和金黄色微卷双马尾配粉色簪花发饰、澄澈碧蓝色大眼眸、如英国陶瓷洋娃娃般娇小精致的少女', nicknames=('爱丽丝·卡塔雷特',)),
            Role('大宮忍', ('Shinobu Oomiya', 'Oomiya Shinobu'), '乌黑齐肩内扣波波头、深海蓝色温柔眼眸、端庄沉静的少女气质', nicknames=('大宫忍', 'しのぶ')),
        ),
        label='黄金拼图', group='芳文与萌系', unit_ja='きんモザ',
        scene_hint='英伦科茨沃尔德田园石屋、日式庭院缘侧与洒满阳光的放学坡道',
    ),
    "machikado": Work(
        'まちカドまぞく', '', ('The Demon Girl Next Door', '街角魔族'),
        _roles(
            Role('吉田優子', ('Yuuko Yoshida', 'Yoshida Yuuko'), '红栗棕色及腰波浪长发、头顶一对小巧弯曲的羊角状魔族小角与随心情摇晃的细尾巴、金琥珀色大眼眸、娇小呆萌气质', nicknames=('吉田优子', '夏美子', 'シャミ子')),
            Role('千代田桃', ('Momo Chiyoda', 'Chiyoda Momo'), '浅樱花粉色整齐短波波头、右侧别深色小发卡、蓝绿色平静半垂眼眸', nicknames=('千代田桃',)),
        ),
        label='街角魔族', group='芳文与萌系', unit_ja='まちカドまぞく',
        scene_hint='多摩川夕阳河堤台阶、老商店街自动贩卖机与学校天台',
    ),
    "wataten": Work(
        '私に天使が舞い降りた！', 'わたてん', ('Wataten', '天使降临到我身边'),
        _roles(
            Role('白咲花', ('Hana Shirosaki', 'Shirosaki Hana'), '深灰蓝黑色及腰长直发配头侧白色小花发饰、深紫蓝色清透大眼眸、娇小软萌少女气质', nicknames=('小花',)),
            Role('星野ひなた', ('Hinata Hoshino', 'Hoshino Hinata'), '暖蜜橘色短发配左侧小短马尾、暖茶红色元气眼眸、阳光开朗的小女孩气质', nicknames=('星野日向', 'ひなた')),
            Role('姫坂乃愛', ('Noa Himesaka', 'Himesaka Noa'), '蓬松奶油金色长卷发双马尾配红色大蝴蝶结发饰、清澈蓝色灵动大眼眸、洋娃娃般可爱的小少女', nicknames=('姬坂乃爱', '乃爱', '乃愛')),
        ),
        label='天使降临', group='芳文与萌系', unit_ja='わたてん',
        scene_hint='摆满手作蛋糕与茶点的温馨客厅、院子草坪与放学小路',
    ),
    "nonnon": Work(
        'のんのんびより', 'のんのん', ('Non Non Biyori', '悠哉日常大王'),
        _roles(
            Role('一条蛍', ('Hotaru Ichijou', 'Ichijou Hotaru'), '乌黑顺滑长发或优雅侧低马尾、焦糖棕色温柔大眼眸', nicknames=('一条萤', 'ほたる')),
            Role('越谷小鞠', ('Komari Koshigaya', 'Koshigaya Komari'), '栗茶棕色披肩长发配单侧细编发、深绿色眼眸、娇小玲珑身形', nicknames=('小鞠', 'こまり')),
        ),
        label='悠哉日常大王', group='芳文与萌系', unit_ja='旭丘分校',
        scene_hint='乡间无人木造公交站、盛夏碧绿水田、铁道木桥与粗点心店',
    ),
    "luckystar": Work(
        'らき☆すた', '', ('Lucky Star', '幸运星'),
        _roles(
            Role('泉こなた', ('Konata Izumi', 'Izumi Konata'), '海蓝色及膝超长直发配头顶长呆毛、左眼下小泪痣、翠绿色狡黠慵懒眼眸、娇小身形', nicknames=('泉此方', '此方', 'こなた')),
            Role('柊かがみ', ('Kagami Hiiragi', 'Hiiragi Kagami'), '浅紫罗兰色长双马尾配丝带蝴蝶结、蓝紫色傲娇眼眸', nicknames=('柊镜', 'かがみ')),
            Role('柊つかさ', ('Tsukasa Hiiragi', 'Hiiragi Tsukasa'), '浅紫罗兰色柔和短波波头配额前黄色发带蝴蝶结、蓝紫色天然呆温顺大眼眸', nicknames=('柊司', 'つかさ')),
        ),
        label='幸运星', group='芳文与萌系', unit_ja='らき☆すた',
        scene_hint='鹫宫神社鸟居参道、放学教室窗边、夏日祭典与卧室漫画桌',
    ),
    "seitokai_ana": Work(
        '生徒会にも穴はある！', '生穴', ('学生会也有洞',),
        _roles(
            Role('陸奥こまろ', ('Komaro Michinoku', 'Michinoku Komaro'), '柔和浅鲑鱼粉色微卷长发、斜刘海、深青蓝色半垂困倦小动物感眼眸、131cm 极致娇小软萌身形', nicknames=('陆奥驹吕', 'こまろ', '驹吕')),
            Role('照井有栖', ('Arisu Terui', 'Terui Arisu'), '乌黑顺滑齐刘海姬发式直发、深灰黑色清凛眼眸、端庄大小姐气质的高挑少女', nicknames=('有栖',)),
            Role('古都吹寿子', ('Hisako Kotobuki', 'Kotobuki Hisako'), '暖栗棕色长发束成左侧高马尾配左侧刘海细麻花辫、金琥珀色明亮温柔眼眸', nicknames=('寿子',)),
            Role('尾鳥たん', ('Tan Otori', 'Otori Tan', '尾鳥綻'), '淡薄荷青绿色清爽短波波头、暖红棕色灵动大眼眸', nicknames=('尾鸟绽', '尾鸟坦')),
        ),
        label='学生会也有洞', group='青春与日常', unit_ja='藤成学園生徒会',
        scene_hint='藤成学园木质学生会活动室长桌、午后茶水间、夕阳走廊与放学列车',
    ),
    "chokaguya": Work(
        '超かぐや姫！', '', ('Cho Kaguya-hime', '超辉夜姬'),
        _roles(
            Role('かぐや', ('Kaguya (Cho Kaguya-hime)',), '明亮浅金色及腰顺滑长直发、暖红琥珀色大眼眸、手腕戴纤细银色手镯的现代少女（绝不画兔耳与古风和服）', nicknames=('常服辉夜', '辉夜（超辉夜姬）')),
            Role('酒寄彩葉', ('Iroha Sakayori', 'Sakayori Iroha'), '深紫黑色短中发在脑后低挽成清爽发髻、两侧垂下修饰脸型的发束、青绿色沉静眼眸（绝不画兽耳与忍者装）', nicknames=('酒寄彩叶', '彩葉', '彩叶')),
            Role('綾紬芦花', ('Roka Ayatsumugi', 'Ayatsumugi Roka'), '柔和灰玫瑰粉色及肩中长发、清透浅蓝色眼眸（绝不画鹿角）', nicknames=('绫紬芦花', '芦花', 'ROKA')),
            Role('諌山真実', ('Mami Isayama', 'Isayama Mami'), '暖栗茶色及肩发配右侧单条细麻花辫与绿色小发卡、金橄榄色温柔眼眸（绝不画兽耳与尾巴）', nicknames=('谏山真实', '真実', 'まみまみ')),
        ),
        label='超辉夜姬', group='青春与日常', unit_ja='彩葉とかぐや',
        scene_hint='东京放学街头、天台夕阳、公寓阳台的键盘与夜色霓虹灯牌',
        subunits=(
            ('常服JK三人组', ('酒寄彩葉', '綾紬芦花', '諌山真実')),
        ),
        extra_roles=_roles(
            ('月見ヤチヨ', ('Yachiyo Tsukimi', 'Tsukimi Yachiyo'), '银白渐变淡薰衣草紫色超长发挽成标志性大圆环发髻、清透紫银色神秘眼眸'),
        ),
    ),
    "makeine": Work(
        '負けヒロインが多すぎる！', 'マケイン', ('Makeine', 'Too Many Losing Heroines', '败北女角太多了'),
        _roles(
            Role('八奈見杏菜', ('Anna Yanami', 'Yanami Anna'), '海蓝色蓬松微卷及肩发配头顶两侧小发辫束、湛蓝色灵动大眼眸、鲜活元气少女气质', nicknames=('八奈见杏菜', '杏菜')),
            Role('小鞠知花', ('Chika Komari', 'Komari Chika'), '红褐色齐刘海及肩短发配单侧小麻花辫、头顶呆毛、金琥珀色羞怯大眼眸、娇小纤细身形', nicknames=('知花',)),
            Role('焼塩檸檬', ('Lemon Yakishio', 'Yakishio Lemon'), '深黑褐色利落短发配发卡、翠绿色明亮爽朗眼眸、健康阳光的小麦色肌肤', nicknames=('烧盐柠檬', '柠檬')),
        ),
        label='败北女角', group='青春与日常', unit_ja='石蕗高校文芸部',
        scene_hint='丰桥车站前街道、家庭餐厅卡座、学校旧文艺部室、楼梯间饮水机与海边防波堤',
    ),
    "lycoris": Work(
        'リコリス・リコイル', 'リコリコ', ('Lycoris Recoil', '莉可丽丝'),
        _roles(
            Role('錦木千束', ('Chisato Nishikigi', 'Nishikigi Chisato'), '浅奶油金色及肩波波短发、左侧系鲜红色丝带蝴蝶结、宝石红色灿烂眼眸', nicknames=('锦木千束', '千束', 'ちさと')),
            Role('井ノ上たきな', ('Takina Inoue', 'Inoue Takina'), '乌黑顺滑及腰长直发、齐刘海、蓝紫色清冷认真眼眸', nicknames=('井之上泷奈', '泷奈', 'たきな')),
        ),
        label='莉可丽丝', group='青春与日常', unit_ja='喫茶リコリコ',
        scene_hint='墨田川晴空塔夜风河岸、水族馆发光水母窗前与和风咖啡厅吧台',
    ),
    "eupho": Work(
        '響け！ユーフォニアム', 'ユーフォ', ('リズと青い鳥', 'Sound! Euphonium', '莉兹与青鸟', '吹响吧悠风号'),
        _roles(
            Role('黄前久美子', ('Kumiko Oumae', 'Oumae Kumiko'), '栗棕色蓬松微卷及肩发（或束成马尾）、暖金琥珀色眼眸', nicknames=('久美子',)),
            Role('高坂麗奈', ('Reina Kousaka', 'Kousaka Reina'), '乌黑柔顺及腰长直发、紫罗兰色凛然清澈眼眸', nicknames=('高坂丽奈', '麗奈', '丽奈')),
            Role('鎧塚みぞれ', ('Mizore Yoroizuka', 'Yoroizuka Mizore'), '深蓝黑色过肩柔顺长直发、浅蓝灰色安静内敛眼眸、纤薄清冷气质', nicknames=('铠塚霙', 'みぞれ', '霙')),
            Role('傘木希美', ('Nozomi Kasaki', 'Kasaki Nozomi'), '乌黑高马尾长发、深青蓝色明朗眼眸、清爽灵动气质', nicknames=('伞木希美',)),
        ),
        label='吹响与青鸟', group='青春与日常', unit_ja='北宇治高校吹奏楽部',
        scene_hint='宇治川黄昏木长椅、大吉山夜景展望台与飘着白窗纱的理科音乐教室',
        subunits=(
            ('久美子与丽奈', ('黄前久美子', '高坂麗奈')),
            ('莉兹与青鸟', ('鎧塚みぞれ', '傘木希美')),
        ),
    ),
    "kyokai": Work(
        '境界の彼方', '', ('Beyond the Boundary', '境界的彼方'),
        _roles(
            Role('栗山未来', ('Mirai Kuriyama', 'Kuriyama Mirai'), '淡灰樱花粉蓬松短波波头、齐刘海与修饰脸颊的微长侧发、戴标志性大号红色圆框眼镜、琥珀茶色大眼眸、娇小身形', nicknames=('未来',)),
        ),
        label='境界的彼方', group='青春与日常', unit_ja='文芸部',
        scene_hint='文艺部黄昏活动室窗边、秋日银杏坡道、铁道道口与屋顶天台',
    ),
    "tonikawa": Work(
        'トニカクカワイイ', 'トニカワ', ('Tonikawa', '总之就是非常可爱'),
        _roles(
            Role('由崎司', ('Tsukasa Yuzaki', 'Yuzaki Tsukasa', '月読司'), '樱花般柔顺的浅粉红及腰长直发、两侧对称发卡、清澈酒红色温柔大眼眸、娇小清丽少女气质', nicknames=('小司', '由崎つかさ')),
        ),
        label='总之就是非常可爱', group='青春与日常', unit_ja='由崎家',
        scene_hint='月光下的东京夜街、銭汤暖帘、洒满晨光的小公寓厨房与神社石阶',
    ),
    "otonari": Work(
        'お隣の天使様にいつの間にか駄目人間にされていた件', 'お隣の天使様', ('邻家天使',),
        _roles(
            Role('椎名真昼', ('Mahiru Shiina', 'Shiina Mahiru'), '柔顺亚麻浅金色及腰长直发、焦糖琥珀色温柔眼眸、端庄清纯少女气质', nicknames=('真昼（邻家天使）',)),
        ),
        label='邻家天使', group='青春与日常', unit_ja='お隣の天使様',
        scene_hint='雨后公园秋千、暖光沙发客厅、厨房热汤与阳台晚风',
    ),
    "akebi": Work(
        '明日ちゃんのセーラー服', '', ("Akebi's Sailor Uniform", '明日酱的水手服'),
        _roles(
            Role('明日小路', ('Komichi Akebi', 'Akebi Komichi'), '顺滑乌黑及腰长直发、清澈明亮的大眼眸、充满生命力的清纯少女气质', nicknames=('小路',)),
        ),
        label='明日酱的水手服', group='青春与日常', unit_ja='蠟梅学園',
        scene_hint='乡间青草田野小路、木造校舍走廊、树荫微风与夏日溪流',
    ),
    "yurucamp": Work(
        'ゆるキャン△', '', ('Yuru Camp', 'Laid-Back Camp', '摇曳露营'),
        _roles(
            Role('志摩リン', ('Rin Shima', 'Shima Rin'), '海蓝色长发挽成标志性高丸子头、紫蓝色沉静眼眸', nicknames=('志摩凛', 'リン')),
            Role('各務原なでしこ', ('Nadeshiko Kagamihara', 'Kagamihara Nadeshiko'), '樱花粉色及腰微卷长发配呆毛、碧蓝色天真烂漫大眼眸', nicknames=('各务原抚子', '抚子', 'なでしこ')),
        ),
        label='摇曳露营', group='旅途与奇幻', unit_ja='野クル',
        scene_hint='冬日本栖湖畔晨雾富士山、黄昏松林篝火、折叠椅与热可可',
    ),
    "frieren": Work(
        '葬送のフリーレン', 'フリーレン', ('Frieren', '葬送的芙莉莲'),
        _roles(
            Role('フリーレン', ('Frieren',), '银白色高双马尾长发、尖尖的精灵耳与红宝石吊坠耳环、翠绿色清冷澄澈眼眸、娇小纤细身形', nicknames=('芙莉莲',)),
            Role('フェルン', ('Fern',), '深紫罗兰色顺滑及腰长发、侧边别蝶形银发饰、紫水晶色沉静眼眸', nicknames=('菲伦',)),
        ),
        label='葬送的芙莉莲', group='旅途与奇幻', unit_ja='フリーレン一行',
        scene_hint='晨雾旷野苍月草花田、古老石桥遗迹、旅馆木窗雨景与星空篝火',
    ),
    "shuumatsu": Work(
        '少女終末旅行', '少終', ("Girls' Last Tour", '少女终末旅行'),
        _roles(
            Role('チト', ('Chito',), '乌黑短发扎成双低小辫、深色认真沉静眼眸、娇小圆润脸庞', nicknames=('千都',)),
            Role('ユーリ', ('Yuuri',), '暖金色微乱及肩短发、天蓝色悠闲无忧眼眸、圆润柔和少女脸庞', nicknames=('尤莉',)),
        ),
        label='少女终末旅行', group='旅途与奇幻', unit_ja='チトとユーリ',
        scene_hint='空旷寂静的巨大混凝土几何都市遗迹、铁管避雨处、雪夜火堆与静谧星空',
    ),
    "majotabi": Work(
        '魔女の旅々', '', ('Wandering Witch', '魔女之旅'),
        _roles(
            Role('イレイナ', ('Elaina',), '灰白色柔顺及腰长发与侧边麻花细编发、琉璃紫蓝色灵动眼眸', nicknames=('伊蕾娜',)),
        ),
        label='魔女之旅', group='旅途与奇幻', unit_ja='灰の魔女',
        scene_hint='风车花田高坡、异国石板钟楼小镇、雨夜旅馆窗边茶杯与手写日记本',
    ),
    "sumpoke": Work(
        'Summer Pockets', 'サマポケ', ('夏日口袋',),
        _roles(
            Role('鳴瀬しろは', ('Shiroha Naruse', 'Naruse Shiroha'), '纯白银色及腰柔顺长直发、头顶纤细呆毛、清澈冰蓝色内向眼眸', nicknames=('鸣濑白羽', '白羽', 'しろは')),
            Role('空門蒼', ('Ao Sorakado', 'Sorakado Ao'), '淡紫蓝色及腰披肩长发配单侧红蓝小发饰、粉紫色灵动眼眸', nicknames=('空门苍',)),
            Role('久島鴎', ('Kamome Kushima', 'Kushima Kamome'), '深蓝黑色及腰顺滑长直发、明亮金黄色大眼眸、温柔神秘的夏日少女气质', nicknames=('久岛鸥',)),
        ),
        label='Summer Pockets', group='旅途与奇幻', unit_ja='鳥白島',
        scene_hint='盛夏海岛白色灯塔、向日葵海岸坡道、夕阳防波堤西瓜冰棒与夏夜萤火神社',
    ),
    "umamusume": Work(
        'ウマ娘 プリティーダービー', 'ウマ娘', ('Uma Musume', '赛马娘'),
        _roles(
            Role('ライスシャワー', ('Rice Shower',), '深褐黑色顺滑短中发、斜刘海遮住右眼、一对高耸灵动马耳与右侧蓝色蔷薇发饰、玫瑰紫红色怯生生大眼眸、娇小纤细身形', nicknames=('米浴',)),
            Role('マヤノトップガン', ('Mayano Top Gun',), '暖杏橘棕色亮丽高马尾与马耳、暖金棕色闪亮元气眼眸、娇小俏皮少女气质', nicknames=('摩耶重炮',)),
            Role('サトノダイヤモンド', ('Satono Diamond',), '栗棕色柔顺长发配马耳与菱形翠绿发饰、暖金琥珀色温婉大小姐眼眸', nicknames=('里见光钻',)),
            Role('キタサンブラック', ('Kitasan Black',), '乌黑微翘短中发配右额前标志性一缕白色挑染与马耳、暗红棕色明朗大眼眸', nicknames=('北部玄驹',)),
        ),
        label='赛马娘', group='旅途与奇幻', unit_ja='トレセン学園', match_unit=False, max_per_shot=3,
        scene_hint='特雷森学园夕阳河堤跑道、林荫木长椅、图书室窗边与草地微风',
    ),
}

_IMAS765 = Work(
    "THE IDOLM@STER", "アイマス", ("765PRO",),
    _roles(
        ("天海春香", ("Haruka Amami", "Amami Haruka"), "暖栗棕色短发配双侧红丝带蝴蝶结、翠绿色明亮眼眸"),
        ("如月千早", ("Chihaya Kisaragi", "Kisaragi Chihaya"), "深蓝色及腰顺滑长直发、深蓝色清冷眼眸、纤细清瘦骨相"),
        ("星井美希", ("Miki Hoshii", "Hoshii Miki"), "明亮蜂蜜金蓬松长发配呆毛、草绿色慵懒眼眸"),
        ("萩原雪歩", ("Yukiho Hagiwara", "Hagiwara Yukiho"), "浅奶茶亚麻色内扣短波波头、温润茶褐色眼眸"),
        ("四条貴音", ("Takane Shijou", "Shijou Takane"), "银白微泛淡紫的大波浪公主头长发、绯红色高雅眼眸"),
        ("三浦あずさ", ("Azusa Miura", "Miura Azusa"), "深蓝紫色柔和短发、紫蓝色温柔眼眸"),
    ),
    subunits=(("765PRO ALLSTARS", ("天海春香", "如月千早", "星井美希", "萩原雪歩", "四条貴音", "三浦あずさ")),),
)
_HOLOLIVE = Work(
    "ホロライブ", "hololive", ("hololive DEV_IS",),
    _roles(
        ("音乃瀬奏", ("Kanade Otonose", "Otonose Kanade"), "明亮浅金发（发尾带珊瑚橘渐变）配左侧白暖色丝带结与音符发饰、暖粉金色眼眸、清亮元气音乐少女"),
        ("一条莉々華", ("Ririka Ichijou", "Ichijou Ririka"), "珊瑚亮粉色微卷长发、明亮金琥珀色眼眸"),
        ("儒烏風亭らでん", ("Raden Juufuutei", "Juufuutei Raden"), "乌黑挑染银白色的古典姬发长发、琥珀金眼眸"),
        ("轟はじめ", ("Hajime Todoroki", "Todoroki Hajime"), "奶油浅白金色短波波头、淡蓝紫色灵动眼眸"),
        ("火威青", ("Ao Hiodoshi", "Hiodoshi Ao"), "深藏青色中短狼尾碎发（内层亮钴蓝高光）、清澈亮天蓝色眼眸、左耳银色耳骨夹"),
        ("AZKi", (), "深黑棕色及腰长直发配大面积亮洋红粉内层挑染、亮紫色温柔眼眸、左侧花叶发饰"),
    ),
    subunits=(("ReGLOSS", ("音乃瀬奏", "一条莉々華", "儒烏風亭らでん", "轟はじめ", "火威青")),),
)
_TAKAGI = Work(
    "からかい上手の高木さん", "", ("Teasing Master Takagi-san",),
    _roles(("高木さん", ("Takagi-san",), "深红棕色露出光洁额头的顺滑长直发、暖棕红色带狡黠笑意的眼眸、娇小清瘦少女身形"),),
)
_CLARIS = Work(
    "ClariS", "", (),
    _roles(
        ("クララ", ("Clara (ClariS)",), "露额头偏分柔和奶茶棕大波浪长卷发、柔和粉红暖棕瞳孔、标志性粉色月牙花朵或蝴蝶结发饰"),
        ("カレン", ("Karen (ClariS)",), "齐刘海深茶棕或淡蓝绿渐变长直发、清澈薄荷绿瞳孔、标志性浅绿色五角星发饰"),
    ),
    subunits=(("ClariS", ("クララ", "カレン")),),
)

OTHER_WORKS = (
    _IMAS765, _HOLOLIVE, _TAKAGI, _CLARIS,
)
LEGACY_LABELS = {"nijika": "虹夏", "lovelive": "LoveLive!"}
NIJIKA_LOOK = (
    f"《{CAST_CATALOG['kessoku'].ja}》的{NIJIKA.ja}（100% 纯 2D 日系动画角色，绝不画成 2.5D 或 3D 半写实脸），"
    f"严格按原作特征：{NIJIKA.look}。"
)


def _gakumas_art(slug: str) -> str:
    return f"https://gakuen.idolmaster-official.jp/assets/img/idol/{slug}/default.png"


OFFICIAL_ART: dict[tuple[str, str], str] = {
    **{
        ("学園アイドルマスター", ja): _gakumas_art(slug)
        for ja, slug in (
            ("葛城リーリヤ", "lilja"), ("紫雲清夏", "sumika"), ("藤田ことね", "kotone"), ("花海咲季", "saki"),
            ("月村手毬", "temari"), ("有村麻央", "mao"), ("倉本千奈", "china"), ("十王星南", "sena"),
            ("姫崎莉波", "rinami"), ("秦谷美鈴", "misuzu"), ("篠澤広", "hiro"), ("花海佑芽", "ume"),
            ("雨夜燕", "tsubame"), ("氷渡香名江", "kanae"),
        )
    },
    ("KAMITSUBAKI STUDIO", "花譜"): "https://prcdn.freetls.fastly.net/release_image/106737/191/106737-191-bdfcc96029e643a8f2a7568ca253f408-3000x2237.jpg",
    ("KAMITSUBAKI STUDIO", "ヰ世界情緒"): "https://isekaijoucho.kamitsubaki.jp/s3/skiyaki/uploads/artist_photo/image/27383/14998_profile.png",
    ("KAMITSUBAKI STUDIO", "春猿火"): "https://prcdn.freetls.fastly.net/release_image/106737/26/106737-26-fa15ae55ab61d3c1ce49d5d7b482d9c2-1726x2000.jpg",
    ("KAMITSUBAKI STUDIO", "理芽"): "https://prcdn.freetls.fastly.net/release_image/106737/7/106737-7-b2410a266d78ac8e8e9479d784665ed5-3000x1863.jpg",
    ("KAMITSUBAKI STUDIO", "幸祜"): "https://prcdn.freetls.fastly.net/release_image/106737/32/106737-32-81419b1ef4c9a1646b5f59be09e2707d-2000x1260.png",
    ("KAMITSUBAKI STUDIO", "CIEL"): "https://prcdn.freetls.fastly.net/release_image/106737/99/106737-99-e583174941da64bd77d6970d1a00ca81-1122x1500.png",
    ("KAMITSUBAKI STUDIO", "明透"): "https://prcdn.freetls.fastly.net/release_image/106737/175/106737-175-74a29a5b77b5e04c9805ef6708587fe8-709x1000.png",
    ("KAMITSUBAKI STUDIO", "可不"): "https://prcdn.freetls.fastly.net/release_image/70277/37/70277-37-c744b9fe2db2ab23c4fc61ff4229c35d-1909x2700.png",
    ("KAMITSUBAKI STUDIO", "裏命"): "https://prcdn.freetls.fastly.net/release_image/70277/37/70277-37-03df78a2f73fbe60ee7c6ab12e07ea6d-1909x2700.png",
    ("KAMITSUBAKI STUDIO", "星界"): "https://prcdn.freetls.fastly.net/release_image/70277/37/70277-37-8cd4d7fb3095f2c927ebab851fe13493-1909x2700.jpg",
    ("KAMITSUBAKI STUDIO", "羽累"): "https://prcdn.freetls.fastly.net/release_image/70277/39/70277-39-7c77f0cccb837f177ba87228cd76c0eb-1161x2700.png",
    ("KAMITSUBAKI STUDIO", "狐子"): "https://prcdn.freetls.fastly.net/release_image/70277/37/70277-37-b8d28b9154d9ebbb5811ca7a697d8e9d-1823x2700.jpg",
    ("ホロライブ", "音乃瀬奏"): "https://hololive.hololivepro.com/wp-content/uploads/2023/09/Otonose-Kanade_pr-img_01_a.png",
    ("ホロライブ", "一条莉々華"): "https://hololive.hololivepro.com/wp-content/uploads/2023/09/Ichijou-Ririka_pr-img_01_a.webp",
    ("ホロライブ", "儒烏風亭らでん"): "https://hololive.hololivepro.com/wp-content/uploads/2023/09/Juufuutei-Raden_pr-img_01_a.webp",
    ("ホロライブ", "轟はじめ"): "https://hololive.hololivepro.com/wp-content/uploads/2023/09/Todoroki-Hajime_pr-img_01_a.webp",
    ("ホロライブ", "火威青"): "https://hololive.hololivepro.com/wp-content/uploads/2023/09/Hiodoshi-Ao_pr-img_01_a.png",
    ("ホロライブ", "AZKi"): "https://hololive.hololivepro.com/wp-content/uploads/2020/06/AZKi_pr-img_01.webp",
    ("バーチャルシンガー", "鹿乃"): "https://storage.googleapis.com/studio-design-asset-files/projects/6kq9B6lgap/s-3772x5333_v-frms_webp_004ff11f-b834-43e8-8f3b-312619739047.png",
    ("バーチャルシンガー", "湊あくあ"): "https://hololive.hololivepro.com/wp-content/uploads/2023/09/Minato-Aqua_pr-img_01.png",
    ("バーチャルシンガー", "星街すいせい"): "https://hololive.hololivepro.com/wp-content/uploads/2020/06/Hoshimachi-Suisei_pr-img_01.png",
    ("バーチャルシンガー", "初音ミク"): "https://sonicwire.com/images/sp/cv/mikunt/img_illust_mikunt.png",
    ("バーチャルシンガー", "東雪蓮"): "https://lain.bgm.tv/pic/crt/l/30/d3/105455_crt_1IE41.jpg?r=1683616907",
    ("バーチャルシンガー", "稀羽すう"): "https://www.v-react.com/wp-content/uploads/2022/03/UsuhaSu-1451x2048.png",
    ("バーチャルシンガー", "戌亥とこ"): "https://www.nornis.com/images/bu_toko.png",
    ("バーチャルシンガー", "町田ちま"): "https://www.nornis.com/images/bu_chima.png",
    ("バーチャルシンガー", "田中ヒメ"): "https://himehina.jp/images/tanaka_bs.png",
    ("バーチャルシンガー", "鈴木ヒナ"): "https://himehina.jp/images/suzuki_bs.png",
    ("バーチャルシンガー", "キズナアイ"): "https://kizunaai.com/2026/wp-content/uploads/2026/02/RegularAI_c.jpg",
    ("バーチャルシンガー", "P丸様。"): "https://pmarusama.com/images/profile-img.png",
    ("バーチャルシンガー", "雨衣"): "https://www.ui-roid.com/wordpress/wp-content/uploads/2025/05/01-1-760x1338.png",
    ("バーチャルシンガー", "GUMI"): "https://www.ssw.co.jp/products/vocaloid6/megpoid/images/v6Gumi_nbg.png",
    ("バーチャルシンガー", "洛天依"): "https://luotianyi.jp/assets/img/profile_sp.png",
    ("バーチャルシンガー", "鏡音リン"): "https://pjsekai.sega.jp/assets/data/webp/character/virtualsinger/rin/now/img.png.webp",
    ("バーチャルシンガー", "鏡音レン"): "https://pjsekai.sega.jp/assets/data/webp/character/virtualsinger/len/now/img.png.webp",
    ("バーチャルシンガー", "巡音ルカ"): "https://pjsekai.sega.jp/assets/data/webp/character/virtualsinger/luka/now/img.png.webp",
    ("THE IDOLM@STER", "天海春香"): "https://millionlive-anime.idolmaster-official.jp/Is370IbVyq/wp-content/themes/ani-million-v2/assets/character/haruka/character.png",
    ("THE IDOLM@STER", "如月千早"): "https://millionlive-anime.idolmaster-official.jp/Is370IbVyq/wp-content/themes/ani-million-v2/assets/character/chihaya/character.png",
    ("THE IDOLM@STER", "星井美希"): "https://millionlive-anime.idolmaster-official.jp/Is370IbVyq/wp-content/themes/ani-million-v2/assets/character/miki/character.png",
    ("THE IDOLM@STER", "萩原雪歩"): "https://millionlive-anime.idolmaster-official.jp/Is370IbVyq/wp-content/themes/ani-million-v2/assets/character/yukiho/character.png",
    ("THE IDOLM@STER", "四条貴音"): "https://millionlive-anime.idolmaster-official.jp/Is370IbVyq/wp-content/themes/ani-million-v2/assets/character/takane/character.png",
    ("THE IDOLM@STER", "三浦あずさ"): "https://millionlive-anime.idolmaster-official.jp/Is370IbVyq/wp-content/themes/ani-million-v2/assets/character/azusa/character.png",
    ("からかい上手の高木さん", "高木さん"): "https://takagi3.me/2nd/images/character/character-main01.jpg",
    ("お隣の天使様にいつの間にか駄目人間にされていた件", "椎名真昼"): "https://otonarino-tenshisama.jp/wordpress/wp-content/themes/otonari/images/characterS2-2.png",
    ("超かぐや姫！", "かぐや"): "https://www.cho-kaguyahime.com/assets/img/character/character_0main_2.png",
    ("超かぐや姫！", "酒寄彩葉"): "https://www.cho-kaguyahime.com/assets/img/character/character_1main_2.png",
    ("超かぐや姫！", "綾紬芦花"): "https://www.cho-kaguyahime.com/assets/img/character/character_8main_2.png",
    ("超かぐや姫！", "諌山真実"): "https://www.cho-kaguyahime.com/assets/img/character/character_9main_2.png",
    ("超かぐや姫！", "月見ヤチヨ"): "https://www.cho-kaguyahime.com/assets/img/character/character_2main.png",
    ("ぼっち・ざ・ろっく！", "後藤ひとり"): "https://lain.bgm.tv/pic/crt/l/b1/9c/87968_crt_z9LaF.jpg",
    ("ぼっち・ざ・ろっく！", "伊地知虹夏"): "https://lain.bgm.tv/pic/crt/l/6c/af/87973_crt_3iKWh.jpg",
    ("ぼっち・ざ・ろっく！", "山田リョウ"): "https://lain.bgm.tv/pic/crt/l/63/6b/87974_crt_WflM9.jpg",
    ("ぼっち・ざ・ろっく！", "喜多郁代"): "https://lain.bgm.tv/pic/crt/l/d4/f4/87975_crt_ADa0q.jpg",
    ("ラブライブ！", "高坂穂乃果"): "https://www.lovelive-anime.jp/otonokizaka/img/member/member01_01.png",
    ("ラブライブ！", "絢瀬絵里"): "https://www.lovelive-anime.jp/otonokizaka/img/member/member02_01.png",
    ("ラブライブ！", "南ことり"): "https://www.lovelive-anime.jp/otonokizaka/img/member/member03_01.png",
    ("ラブライブ！", "園田海未"): "https://www.lovelive-anime.jp/otonokizaka/img/member/member04_01.png",
    ("ラブライブ！", "星空凛"): "https://www.lovelive-anime.jp/otonokizaka/img/member/member05_01.png",
    ("ラブライブ！", "西木野真姫"): "https://www.lovelive-anime.jp/otonokizaka/img/member/member06_01.png",
    ("ラブライブ！", "東條希"): "https://www.lovelive-anime.jp/otonokizaka/img/member/member07_01.png",
    ("ラブライブ！", "小泉花陽"): "https://www.lovelive-anime.jp/otonokizaka/img/member/member08_01.png",
    ("ラブライブ！", "矢澤にこ"): "https://www.lovelive-anime.jp/otonokizaka/img/member/member09_01.png",
    ("ラブライブ！サンシャイン!!", "高海千歌"): "https://lovelive-as.bushimo.jp/wp-content/uploads/2019/09/chara_01_school.png",
    ("ラブライブ！サンシャイン!!", "桜内梨子"): "https://lovelive-as.bushimo.jp/wp-content/uploads/2019/09/chara_02_school.png",
    ("ラブライブ！サンシャイン!!", "松浦果南"): "https://lovelive-as.bushimo.jp/wp-content/uploads/2019/09/chara_03_school.png",
    ("ラブライブ！サンシャイン!!", "黒澤ダイヤ"): "https://lovelive-as.bushimo.jp/wp-content/uploads/2019/09/chara_04_school.png",
    ("ラブライブ！サンシャイン!!", "渡辺曜"): "https://lovelive-as.bushimo.jp/wp-content/uploads/2019/09/chara_05_school-1.png",
    ("ラブライブ！サンシャイン!!", "津島善子"): "https://lovelive-as.bushimo.jp/wp-content/uploads/2019/09/chara_06_school-1.png",
    ("ラブライブ！サンシャイン!!", "国木田花丸"): "https://lovelive-as.bushimo.jp/wp-content/uploads/2019/09/chara_07_school-1.png",
    ("ラブライブ！サンシャイン!!", "小原鞠莉"): "https://lovelive-as.bushimo.jp/wp-content/uploads/2019/09/chara_08_school-1.png",
    ("ラブライブ！サンシャイン!!", "黒澤ルビィ"): "https://lovelive-as.bushimo.jp/wp-content/uploads/2019/09/chara_09_school-1.png",
    ("ラブライブ！虹ヶ咲学園スクールアイドル同好会", "上原歩夢"): "https://www.lovelive-anime.jp/nijigasaki/img/tv/member/c02.png",
    ("ラブライブ！虹ヶ咲学園スクールアイドル同好会", "中須かすみ"): "https://www.lovelive-anime.jp/nijigasaki/img/tv/member/c03.png",
    ("ラブライブ！虹ヶ咲学園スクールアイドル同好会", "桜坂しずく"): "https://www.lovelive-anime.jp/nijigasaki/img/tv/member/c04.png",
    ("ラブライブ！虹ヶ咲学園スクールアイドル同好会", "朝香果林"): "https://www.lovelive-anime.jp/nijigasaki/img/tv/member/c05.png",
    ("ラブライブ！虹ヶ咲学園スクールアイドル同好会", "宮下愛"): "https://www.lovelive-anime.jp/nijigasaki/img/tv/member/c06.png",
    ("ラブライブ！虹ヶ咲学園スクールアイドル同好会", "近江彼方"): "https://www.lovelive-anime.jp/nijigasaki/img/tv/member/c07.png",
    ("ラブライブ！虹ヶ咲学園スクールアイドル同好会", "優木せつ菜"): "https://www.lovelive-anime.jp/nijigasaki/img/tv/member/c08.png",
    ("ラブライブ！虹ヶ咲学園スクールアイドル同好会", "エマ・ヴェルデ"): "https://www.lovelive-anime.jp/nijigasaki/img/tv/member/c09.png",
    ("ラブライブ！虹ヶ咲学園スクールアイドル同好会", "天王寺璃奈"): "https://www.lovelive-anime.jp/nijigasaki/img/tv/member/c10.png",
    ("ラブライブ！虹ヶ咲学園スクールアイドル同好会", "三船栞子"): "https://www.lovelive-anime.jp/nijigasaki/img/tv/member/c11.png",
    ("ラブライブ！虹ヶ咲学園スクールアイドル同好会", "ミア・テイラー"): "https://www.lovelive-anime.jp/nijigasaki/img/tv/member/c12.png",
    ("ラブライブ！虹ヶ咲学園スクールアイドル同好会", "鐘嵐珠"): "https://www.lovelive-anime.jp/nijigasaki/img/tv/member/c13.png",
    ("ラブライブ！スーパースター!!", "澁谷かのん"): "https://www.lovelive-anime.jp/yuigaoka/member/img/c01a.png",
    ("ラブライブ！スーパースター!!", "唐可可"): "https://www.lovelive-anime.jp/yuigaoka/member/img/c02a.png",
    ("ラブライブ！スーパースター!!", "嵐千砂都"): "https://www.lovelive-anime.jp/yuigaoka/member/img/c03a.png",
    ("ラブライブ！スーパースター!!", "平安名すみれ"): "https://www.lovelive-anime.jp/yuigaoka/member/img/c04a.png",
    ("ラブライブ！スーパースター!!", "葉月恋"): "https://www.lovelive-anime.jp/yuigaoka/member/img/c05a.png",
    ("ラブライブ！スーパースター!!", "桜小路きな子"): "https://www.lovelive-anime.jp/yuigaoka/member/img/c06a.png",
    ("ラブライブ！スーパースター!!", "米女メイ"): "https://www.lovelive-anime.jp/yuigaoka/member/img/c07a.png",
    ("ラブライブ！スーパースター!!", "若菜四季"): "https://www.lovelive-anime.jp/yuigaoka/member/img/c08a.png",
    ("ラブライブ！スーパースター!!", "鬼塚夏美"): "https://www.lovelive-anime.jp/yuigaoka/member/img/c09a.png",
    ("ラブライブ！スーパースター!!", "ウィーン・マルガレーテ"): "https://www.lovelive-anime.jp/yuigaoka/member/img/c10a.png",
    ("ラブライブ！スーパースター!!", "鬼塚冬毬"): "https://www.lovelive-anime.jp/yuigaoka/member/img/c11a.png",
    ("ラブライブ！蓮ノ空女学院スクールアイドルクラブ", "日野下花帆"): "https://www.lovelive-anime.jp/hasunosora/103-105/shared/img/member/01_visual.png",
    ("ラブライブ！蓮ノ空女学院スクールアイドルクラブ", "村野さやか"): "https://www.lovelive-anime.jp/hasunosora/103-105/shared/img/member/02_visual.png",
    ("ラブライブ！蓮ノ空女学院スクールアイドルクラブ", "乙宗梢"): "https://www.lovelive-anime.jp/hasunosora/103-105/shared/img/member/03_visual.png",
    ("ラブライブ！蓮ノ空女学院スクールアイドルクラブ", "夕霧綴理"): "https://www.lovelive-anime.jp/hasunosora/103-105/shared/img/member/04_visual.png",
    ("ラブライブ！蓮ノ空女学院スクールアイドルクラブ", "大沢瑠璃乃"): "https://www.lovelive-anime.jp/hasunosora/103-105/shared/img/member/05_visual.png",
    ("ラブライブ！蓮ノ空女学院スクールアイドルクラブ", "藤島慈"): "https://www.lovelive-anime.jp/hasunosora/103-105/shared/img/member/06_visual.png",
    ("ラブライブ！蓮ノ空女学院スクールアイドルクラブ", "百生吟子"): "https://www.lovelive-anime.jp/hasunosora/shared/img/member/07_visual.png",
    ("ラブライブ！蓮ノ空女学院スクールアイドルクラブ", "徒町小鈴"): "https://www.lovelive-anime.jp/hasunosora/shared/img/member/08_visual.png",
    ("ラブライブ！蓮ノ空女学院スクールアイドルクラブ", "安養寺姫芽"): "https://www.lovelive-anime.jp/hasunosora/shared/img/member/09_visual.png",
    ("ラブライブ！蓮ノ空女学院スクールアイドルクラブ", "セラス 柳田 リリエンフェルト"): "https://www.lovelive-anime.jp/hasunosora/shared/img/member/10_visual.png",
    ("ラブライブ！蓮ノ空女学院スクールアイドルクラブ", "桂城泉"): "https://www.lovelive-anime.jp/hasunosora/shared/img/member/11_visual.png",
    ("ラブライブ！蓮ノ空女学院スクールアイドルクラブ", "錦上マイカ"): "https://www.lovelive-anime.jp/hasunosora/shared/img/member/12_visual.png",
    ("ラブライブ！蓮ノ空女学院スクールアイドルクラブ", "令沢葵"): "https://www.lovelive-anime.jp/hasunosora/shared/img/member/13_visual.png",
    ("ラブライブ！蓮ノ空女学院スクールアイドルクラブ", "紫輪みおん"): "https://www.lovelive-anime.jp/hasunosora/shared/img/member/14_visual.png",
    ("BanG Dream! It's MyGO!!!!!", "高松燈"): "https://anime.bang-dream.com/mygo/wordpress/wp-content/themes/mygo_v1/assets/images/common/character/body_tomori.png",
    ("BanG Dream! It's MyGO!!!!!", "千早愛音"): "https://anime.bang-dream.com/mygo/wordpress/wp-content/themes/mygo_v1/assets/images/common/character/body_anon.png",
    ("BanG Dream! It's MyGO!!!!!", "要楽奈"): "https://anime.bang-dream.com/mygo/wordpress/wp-content/themes/mygo_v1/assets/images/common/character/body_rana.png",
    ("BanG Dream! It's MyGO!!!!!", "長崎そよ"): "https://anime.bang-dream.com/mygo/wordpress/wp-content/themes/mygo_v1/assets/images/common/character/body_soyo.png",
    ("BanG Dream! It's MyGO!!!!!", "椎名立希"): "https://anime.bang-dream.com/mygo/wordpress/wp-content/themes/mygo_v1/assets/images/common/character/body_taki.png",
    ("BanG Dream! Ave Mujica", "三角初華"): "https://avemujica-movie.bang-dream.com/wordpress/wp-content/themes/avemujica-movie/assets/webp/common/character/img_full_uika.webp",
    ("BanG Dream! Ave Mujica", "若葉睦"): "https://anime.bang-dream.com/mygo/wordpress/wp-content/uploads/2023/06/26125141/character_sub-mutsumi-Ns65x8yK.png",
    ("BanG Dream! Ave Mujica", "八幡海鈴"): "https://anime.bang-dream.com/mygo/wordpress/wp-content/uploads/2023/07/04175600/character_sub-umiri-c4CQKDhx.png",
    ("BanG Dream! Ave Mujica", "祐天寺にゃむ"): "https://avemujica-movie.bang-dream.com/wordpress/wp-content/themes/avemujica-movie/assets/webp/common/character/img_full_nyamu.webp",
    ("BanG Dream! Ave Mujica", "豊川祥子"): "https://anime.bang-dream.com/mygo/wordpress/wp-content/uploads/2023/06/26125143/character_sub-sakiko-pP7Qra2N.png",
    ("ガールズバンドクライ", "井芹仁菜"): "https://girls-band-cry.com/wp-content/themes/gbc_v2/assets/images/common/character/img_body-nina.png",
    ("ガールズバンドクライ", "河原木桃香"): "https://girls-band-cry.com/wp-content/themes/gbc_v2/assets/images/common/character/img_body-momoka.png",
    ("ガールズバンドクライ", "安和すばる"): "https://girls-band-cry.com/wp-content/themes/gbc_v2/assets/images/common/character/img_body-subaru.png",
    ("ガールズバンドクライ", "海老塚智"): "https://girls-band-cry.com/wp-content/themes/gbc_v2/assets/images/common/character/img_body-tomo.png",
    ("ガールズバンドクライ", "ルパ"): "https://girls-band-cry.com/wp-content/themes/gbc_v2/assets/images/common/character/img_body-rupa.png",
    ("けいおん！", "平沢唯"): "https://lain.bgm.tv/pic/crt/l/17/ad/466_crt_yeyF2.jpg",
    ("けいおん！", "秋山澪"): "https://lain.bgm.tv/pic/crt/l/2c/b7/467_crt_xTYj0.jpg",
    ("けいおん！", "田井中律"): "https://lain.bgm.tv/pic/crt/l/76/86/468_crt_qRE66.jpg",
    ("けいおん！", "琴吹紬"): "https://lain.bgm.tv/pic/crt/l/3a/14/469_crt_g6Z0U.jpg",
    ("けいおん！", "中野梓"): "https://lain.bgm.tv/pic/crt/l/49/89/604_crt_PB055.jpg",
    ("夜のクラゲは泳げない", "光月まひる"): "https://yorukura-anime.com/assets/images/character/img_01.png",
    ("夜のクラゲは泳げない", "山ノ内花音"): "https://yorukura-anime.com/assets/images/character/img_02.png",
    ("夜のクラゲは泳げない", "渡瀬キウイ"): "https://yorukura-anime.com/assets/images/character/img_03.png",
    ("夜のクラゲは泳げない", "高梨・キム・アヌーク・めい"): "https://yorukura-anime.com/assets/images/character/img_04.png",
    ("プロジェクトセカイ カラフルステージ！ feat. 初音ミク", "宵崎奏"): "https://pjsekai.sega.jp/assets/data/webp/character/unite05/kanade/now/img.png.webp",
    ("プロジェクトセカイ カラフルステージ！ feat. 初音ミク", "朝比奈まふゆ"): "https://pjsekai.sega.jp/assets/data/webp/character/unite05/mafuyu/now/img.png.webp",
    ("プロジェクトセカイ カラフルステージ！ feat. 初音ミク", "東雲絵名"): "https://pjsekai.sega.jp/assets/data/webp/character/unite05/ena/now/img.png.webp",
    ("プロジェクトセカイ カラフルステージ！ feat. 初音ミク", "暁山瑞希"): "https://pjsekai.sega.jp/assets/data/webp/character/unite05/mizuki/now/img.png.webp",
    ("ブルーアーカイブ", "柚鳥ナツ"): "https://webusstatic.yo-star.com/bluearchive-jp/5th-anniversary-3dlive-ba/main/web/assets/img3-7-0167c0af.png",
    ("ブルーアーカイブ", "杏山カズサ"): "https://webusstatic.yo-star.com/bluearchive-jp/5th-anniversary-3dlive-ba/main/web/assets/img3-6-ac00f39a.png",
    ("ブルーアーカイブ", "伊原木ヨシミ"): "https://webusstatic.yo-star.com/bluearchive-jp/5th-anniversary-3dlive-ba/main/web/assets/img3-8-ff5207b0.png",
    ("ブルーアーカイブ", "栗村アイリ"): "https://webusstatic.yo-star.com/bluearchive_jp_web/img/c11.3a07cfda.png",
    ("ブルーアーカイブ", "天童アリス"): "https://webcnstatic.yostar.net/ba_cn_web/prod/web/assets/aris.740714b6.png",
    ("ブルーアーカイブ", "才羽モモイ"): "https://webcnstatic.yostar.net/ba_cn_web/prod/web/assets/momoi.2aa07a74.png",
    ("ブルーアーカイブ", "才羽ミドリ"): "https://webcnstatic.yostar.net/ba_cn_web/prod/web/assets/midori.9eae1a3c.png",
    ("ブルーアーカイブ", "花岡ユズ"): "https://webusstatic.yo-star.com/bluearchive-jp/5th-anniversary-3dlive-ba/main/web/assets/img4-5-965701ce.png",
    ("ブルーアーカイブ", "白洲アズサ"): "https://webusstatic.yo-star.com/bluearchive-jp/5th-anniversary-3dlive-ba/main/web/assets/img3-2-86bbd43a.png",
    ("ブルーアーカイブ", "聖園ミカ"): "https://lain.bgm.tv/pic/crt/l/69/3d/114601_crt_x4DvV.jpg",
    ("ブルーアーカイブ", "伊落マリー"): "https://lain.bgm.tv/pic/crt/l/42/61/115861_crt_xxB1W.jpg",
    ("ブルーアーカイブ", "下江コハル"): "https://webusstatic.yo-star.com/bluearchive-jp/5th-anniversary-3dlive-ba/main/web/assets/img3-4-b01bb556.png",
    ("ブルーアーカイブ", "阿慈谷ヒフミ"): "https://webusstatic.yo-star.com/bluearchive_jp_web/img/c8.23c6c134.png",
    ("ブルーアーカイブ", "小鳥遊ホシノ"): "https://webusstatic.yo-star.com/bluearchive_jp_web/img/c2.d55bf5c5.png",
    ("ブルーアーカイブ", "砂狼シロコ"): "https://webusstatic.yo-star.com/bluearchive_jp_web/img/c1.902d2ae5.png",
    ("ブルーアーカイブ", "アロナ"): "https://sh-anime.shochiku.co.jp/bluearchive-anime/assets/images/common/character/arona/chara-arona-front_03.png",
    ("ブルーアーカイブ", "プラナ"): "https://lain.bgm.tv/pic/crt/l/fe/88/126786_crt_xX8N5.jpg",
    ("ブルーアーカイブ", "春原ココナ"): "https://lain.bgm.tv/pic/crt/l/22/37/115880_crt_7fSiP.jpg",
    ("ブルーアーカイブ", "丹花イブキ"): "https://lain.bgm.tv/pic/crt/l/73/b1/115879_crt_LGdo0.jpg",
    ("ゼンレスゾーンゼロ", "千夏"): "https://fastcdn.hoyoverse.com/content-v2/nap/161791/a434b4e933780b981ddb5f3921021f96_1662707093912015375.png",
    ("ゼンレスゾーンゼロ", "席德"): "https://fastcdn.hoyoverse.com/content-v2/nap/157829/786878e538b5fd6b6f9ef7243b8a6723_1739271543517907710.png",
    ("鳴潮", "达妮娅"): "https://wutheringwaves.kurogames.com/static4.0/assets/daniya-75aaa333.webp",
    ("鳴潮", "西格莉卡"): "https://wutheringwaves.kurogames.com/static4.0/assets/xigelika-b2752f6e.webp",
    ("ご注文はうさぎですか？", "香風智乃"): "https://gochiusa.com/core_sys/images/main/cont/chara/chino_body.png",
    ("ご注文はうさぎですか？", "保登心愛"): "https://gochiusa.com/core_sys/images/main/cont/chara/cocoa_body.png",
    ("ご注文はうさぎですか？", "天々座理世"): "https://gochiusa.com/core_sys/images/main/cont/chara/rize_body.png",
    ("ご注文はうさぎですか？", "宇治松千夜"): "https://gochiusa.com/core_sys/images/main/cont/chara/chiya_body.png",
    ("ご注文はうさぎですか？", "桐間紗路"): "https://gochiusa.com/core_sys/images/main/cont/chara/syaro_body.png",
    ("お兄ちゃんはおしまい！", "緒山まひろ"): "https://onimai.jp/assets/img/character/chara1_main.png",
    ("お兄ちゃんはおしまい！", "緒山みはり"): "https://onimai.jp/assets/img/character/chara2_main.png",
    ("お兄ちゃんはおしまい！", "穂月もみじ"): "https://onimai.jp/assets/img/character/chara4_main.png",
    ("きんいろモザイク", "九条カレン"): "https://kinmosa.com/assets/character/c/5.png",
    ("きんいろモザイク", "アリス・カータレット"): "https://kinmosa.com/assets/character/c/2.png",
    ("きんいろモザイク", "大宮忍"): "https://kinmosa.com/assets/character/c/1.png",
    ("まちカドまぞく", "吉田優子"): "https://www.tbs.co.jp/anime/machikado/1st/character/img/chara_img_01.png",
    ("まちカドまぞく", "千代田桃"): "https://www.tbs.co.jp/anime/machikado/1st/character/img/chara_img_02.png",
    ("私に天使が舞い降りた！", "白咲花"): "https://watatentv.com/images2/chara/p_001.png",
    ("私に天使が舞い降りた！", "星野ひなた"): "https://watatentv.com/images2/chara/p_003.png",
    ("私に天使が舞い降りた！", "姫坂乃愛"): "https://watatentv.com/images2/chara/p_004.png",
    ("のんのんびより", "一条蛍"): "https://nonnontv.com/tvanime/wp-content/themes/nonnon_tvanime/assets/img/page/character/individual/hotaru/ph_front_01.png",
    ("のんのんびより", "越谷小鞠"): "https://nonnontv.com/tvanime/wp-content/themes/nonnon_tvanime/assets/img/page/character/individual/komari/ph_front_01.png",
    ("らき☆すた", "泉こなた"): "https://lain.bgm.tv/pic/crt/l/e9/de/275_crt_Cb3dp.jpg",
    ("生徒会にも穴はある！", "陸奥こまろ"): "https://nama-anaru.com/teaser_assets/img/chara/char_03_v2.png",
    ("生徒会にも穴はある！", "照井有栖"): "https://nama-anaru.com/teaser_assets/img/chara/char_05_v2.png",
    ("生徒会にも穴はある！", "古都吹寿子"): "https://nama-anaru.com/teaser_assets/img/chara/char_04_v2.png",
    ("生徒会にも穴はある！", "尾鳥たん"): "https://nama-anaru.com/teaser_assets/img/chara/char_02_v2.png",
    ("負けヒロインが多すぎる！", "八奈見杏菜"): "https://lain.bgm.tv/pic/crt/l/87/fc/111328_crt_mW5Z8.jpg",
    ("負けヒロインが多すぎる！", "小鞠知花"): "https://lain.bgm.tv/pic/crt/l/8e/66/111330_crt_C5zCe.jpg",
    ("負けヒロインが多すぎる！", "焼塩檸檬"): "https://lain.bgm.tv/pic/crt/l/95/e0/111329_crt_lAAxq.jpg",
    ("リコリス・リコイル", "錦木千束"): "https://lain.bgm.tv/pic/crt/l/64/38/108663_crt_jS7Xi.jpg",
    ("リコリス・リコイル", "井ノ上たきな"): "https://lain.bgm.tv/pic/crt/l/5e/a4/108664_crt_0ZBrr.jpg",
    ("響け！ユーフォニアム", "黄前久美子"): "https://anime-eupho.com/img/mv4r/character/popup-kumiko.webp",
    ("響け！ユーフォニアム", "高坂麗奈"): "https://anime-eupho.com/img/mv4r/character/popup-reina.webp",
    ("響け！ユーフォニアム", "鎧塚みぞれ"): "https://tv2nd.anime-eupho.com/img/character/figure/mizore01.png",
    ("響け！ユーフォニアム", "傘木希美"): "https://tv2nd.anime-eupho.com/img/character/figure/nozomi01.png",
    ("境界の彼方", "栗山未来"): "https://anime-kyokai.com/img/character/mirai.png",
    ("トニカクカワイイ", "由崎司"): "https://tonikawa.com/assets/images/pc/character/img_tsukasa-yuzaki.png",
    ("明日ちゃんのセーラー服", "明日小路"): "https://akebi-chan.jp/assets/img/character/chara_akebi.png",
    ("ゆるキャン△", "志摩リン"): "https://yurucamp.jp/third/assets/img/character/character2main.png",
    ("ゆるキャン△", "各務原なでしこ"): "https://yurucamp.jp/third/assets/img/character/character1main.png",
    ("葬送のフリーレン", "フリーレン"): "https://frieren-anime.jp/wp-content/uploads/2023/08/chara01_full1.png",
    ("葬送のフリーレン", "フェルン"): "https://frieren-anime.jp/wp-content/uploads/2023/08/chara02_full1.png",
    ("少女終末旅行", "チト"): "https://girls-last-tour.com/assets/character/1.png",
    ("少女終末旅行", "ユーリ"): "https://girls-last-tour.com/assets/character/2.png",
    ("魔女の旅々", "イレイナ"): "https://majotabi.jp/images/top-main/1/chara-a.png",
    ("Summer Pockets", "鳴瀬しろは"): "https://summerpockets-anime.jp/wp_summer/wp-content/themes/summerpocket_thema/img/chara/chara02.png",
    ("Summer Pockets", "空門蒼"): "https://summerpockets-anime.jp/wp_summer/wp-content/themes/summerpocket_thema/img/chara/chara03.png",
    ("Summer Pockets", "久島鴎"): "https://summerpockets-anime.jp/wp_summer/wp-content/themes/summerpocket_thema/img/chara/chara04.png",
    ("ウマ娘 プリティーダービー", "ライスシャワー"): "https://images.microcms-assets.io/assets/973fc097984b400db8729642ddff5938/6613c28c407243db9019b8e26745e823/riceshower_01.png",
    ("ウマ娘 プリティーダービー", "マヤノトップガン"): "https://images.microcms-assets.io/assets/973fc097984b400db8729642ddff5938/dfae1a48395f4fce90a202a6181993f8/mayanotopgun_01.png",
    ("ウマ娘 プリティーダービー", "サトノダイヤモンド"): "https://images.microcms-assets.io/assets/973fc097984b400db8729642ddff5938/0ab3350bc8e844839654e07ef2fca62d/satonodiamond_01.png",
    ("ウマ娘 プリティーダービー", "キタサンブラック"): "https://images.microcms-assets.io/assets/973fc097984b400db8729642ddff5938/95f1e817ead3483da05b949f24b46fb0/kitasanblack_01.png",
    ("アイドルマスター シンデレラガールズ", "依田芳乃"): "https://cinderellagirls.idolmaster-official.jp/assets/img/idol/yoshino/idol_detail.png",
    ("アイドルマスター シンデレラガールズ", "久川凪"): "https://cinderellagirls.idolmaster-official.jp/assets/img/idol/nagi/idol_detail.png",
    ("アイドルマスター シンデレラガールズ", "久川颯"): "https://cinderellagirls.idolmaster-official.jp/assets/img/idol/hayate/idol_detail.png",
    ("アイドルマスター シンデレラガールズ", "藤原肇"): "https://cinderellagirls.idolmaster-official.jp/assets/img/idol/hajime/idol_detail.png",
    ("アイドルマスター シンデレラガールズ", "橘ありす"): "https://idolmaster-official.jp/cinderellagirls/u149_anime/assets/images/common/character/chara_img_1.png",
    ("アイドルマスター シンデレラガールズ", "櫻井桃華"): "https://idolmaster-official.jp/cinderellagirls/u149_anime/assets/images/common/character/chara_img_2.png",
    ("アイドルマスター シンデレラガールズ", "双葉杏"): "https://cinderellagirls.idolmaster-official.jp/assets/img/idol/anzu/idol_detail.png",
    ("アイドルマスター シンデレラガールズ", "輿水幸子"): "https://cinderellagirls.idolmaster-official.jp/assets/img/idol/sachiko/idol_detail.png",
    ("アイドルマスター シンデレラガールズ", "神崎蘭子"): "https://cinderellagirls.idolmaster-official.jp/assets/img/idol/ranko/idol_detail.png",
    ("アイドルマスター シンデレラガールズ", "鷺沢文香"): "https://cinderellagirls.idolmaster-official.jp/assets/img/idol/fumika/idol_detail.png",
    ("アイドルマスター シンデレラガールズ", "諸星きらり"): "https://cinderellagirls.idolmaster-official.jp/assets/img/idol/kirari/idol_detail.png",
    ("アイドルマスター シンデレラガールズ", "二宮飛鳥"): "https://cinderellagirls.idolmaster-official.jp/assets/img/idol/asuka/idol_detail.png",
    ("アイドルマスター シンデレラガールズ", "白坂小梅"): "https://cinderellagirls.idolmaster-official.jp/assets/img/idol/koume/idol_detail.png",
    ("アイドルマスター シンデレラガールズ", "星輝子"): "https://cinderellagirls.idolmaster-official.jp/assets/img/idol/syoko/idol_detail.png",
    ("アイドルマスター ミリオンライブ！", "周防桃子"): "https://millionlive-anime.idolmaster-official.jp/Is370IbVyq/wp-content/themes/ani-million-v2/assets/character/momoko/character.png",
    ("アイドルマスター ミリオンライブ！", "箱崎星梨花"): "https://millionlive-anime.idolmaster-official.jp/Is370IbVyq/wp-content/themes/ani-million-v2/assets/character/serika/character.png",
    ("アイドルマスター ミリオンライブ！", "望月杏奈"): "https://millionlive-anime.idolmaster-official.jp/Is370IbVyq/wp-content/themes/ani-million-v2/assets/character/anna/character.png",
    ("アイドルマスター ミリオンライブ！", "七尾百合子"): "https://millionlive-anime.idolmaster-official.jp/Is370IbVyq/wp-content/themes/ani-million-v2/assets/character/yuriko/character.png",
    ("アイドルマスター ミリオンライブ！", "中谷育"): "https://millionlive-anime.idolmaster-official.jp/Is370IbVyq/wp-content/themes/ani-million-v2/assets/character/iku/character.png",
    ("アイドルマスター ミリオンライブ！", "北沢志保"): "https://millionlive-anime.idolmaster-official.jp/Is370IbVyq/wp-content/themes/ani-million-v2/assets/character/shiho/character.png",
    ("アイドルマスター シャイニーカラーズ", "杜野凛世"): "https://campaign-shinycolors-song-for-prism.idolmaster-official.jp/283prostyle/assets/img/collection/rinze-kaidanshiki/style_01.png",
    ("アイドルマスター シャイニーカラーズ", "福丸小糸"): "https://campaign-shinycolors-song-for-prism.idolmaster-official.jp/283prostyle/assets/img/collection/koito-fuku/style_01.png",
    ("アイドルマスター シャイニーカラーズ", "浅倉透"): "https://campaign-shinycolors-song-for-prism.idolmaster-official.jp/283prostyle/assets/img/collection/toru-mawaru/style_01.png",
    ("アイドルマスター シャイニーカラーズ", "樋口円香"): "https://lain.bgm.tv/pic/crt/l/8c/00/76321_crt_NAucH.jpg?r=1584966517",
    ("アイドルマスター シャイニーカラーズ", "市川雛菜"): "https://campaign-shinycolors-song-for-prism.idolmaster-official.jp/283prostyle/assets/img/collection/hinana-signature/style_01.png",
    ("アイドルマスター シャイニーカラーズ", "小宮果穂"): "https://campaign-shinycolors-song-for-prism.idolmaster-official.jp/283prostyle/assets/img/collection/kaho-mamemaru/style_01.png",
    ("アイドルマスター シャイニーカラーズ", "大崎甜花"): "https://campaign-shinycolors-song-for-prism.idolmaster-official.jp/283prostyle/assets/img/collection/tenka-monogatari/style_01.png",
    ("アイドルマスター シャイニーカラーズ", "大崎甘奈"): "https://campaign-shinycolors-song-for-prism.idolmaster-official.jp/283prostyle/assets/img/collection/amana-longing/style_01.png",
    ("アイドルマスター シャイニーカラーズ", "西城樹里"): "https://campaign-shinycolors-song-for-prism.idolmaster-official.jp/283prostyle/assets/img/collection/juri-sketch/style_01.png",
    ("アイドルマスター シャイニーカラーズ", "桑山千雪"): "https://campaign-shinycolors-song-for-prism.idolmaster-official.jp/283prostyle/assets/img/collection/chiyuki-secret/style_01.png",
}

# 纯白底全身标准人设参考图库（含 U149 / 蔚蓝档案 / 少女终末旅行第一方官图全身原件，以及按 U149 5.2 头身小孩标尺 / 七尾百合子 5.8 头身少女标尺 / 186cm 高挑标尺与官方基础私服校准补全的 TV 动画设定画）
CANONICAL_REFS_DIR: Path = Path(__file__).resolve().parent / "assets" / "canonical_refs"
CANONICAL_REF_FILES: dict[tuple[str, str], str] = {
    ("アイドルマスター シンデレラガールズ", "依田芳乃"): "cg_yoshino.webp",
    ("アイドルマスター シンデレラガールズ", "久川凪"): "cg_nagi.webp",
    ("アイドルマスター シンデレラガールズ", "久川颯"): "cg_hayate.webp",
    ("アイドルマスター シンデレラガールズ", "藤原肇"): "cg_hajime.webp",
    ("アイドルマスター シンデレラガールズ", "橘ありす"): "cg_arisu.webp",
    ("アイドルマスター シンデレラガールズ", "櫻井桃華"): "cg_momoka.webp",
    ("アイドルマスター シンデレラガールズ", "双葉杏"): "cg_anzu.webp",
    ("アイドルマスター シンデレラガールズ", "輿水幸子"): "cg_sachiko.webp",
    ("アイドルマスター シンデレラガールズ", "神崎蘭子"): "cg_ranko.webp",
    ("アイドルマスター シンデレラガールズ", "鷺沢文香"): "cg_fumika.webp",
    ("アイドルマスター シンデレラガールズ", "諸星きらり"): "cg_kirari.webp",
    ("アイドルマスター シンデレラガールズ", "二宮飛鳥"): "cg_asuka.webp",
    ("アイドルマスター シンデレラガールズ", "白坂小梅"): "cg_koume.webp",
    ("アイドルマスター シンデレラガールズ", "星輝子"): "cg_syoko.webp",
    ("KAMITSUBAKI STUDIO", "花譜"): "vwp_kaf.webp",
    ("KAMITSUBAKI STUDIO", "理芽"): "vwp_rim.webp",
    ("KAMITSUBAKI STUDIO", "春猿火"): "vwp_harusaruhi.webp",
    ("KAMITSUBAKI STUDIO", "幸祜"): "vwp_koko.webp",
    ("ブルーアーカイブ", "柚鳥ナツ"): "ba_natsu.webp",
    ("ブルーアーカイブ", "杏山カズサ"): "ba_kazusa.webp",
    ("ブルーアーカイブ", "伊原木ヨシミ"): "ba_yoshimi.webp",
    ("ブルーアーカイブ", "花岡ユズ"): "ba_yuzu.webp",
    ("ブルーアーカイブ", "白洲アズサ"): "ba_azusa.webp",
    ("ブルーアーカイブ", "下江コハル"): "ba_koharu.webp",
    ("ブルーアーカイブ", "聖園ミカ"): "ba_mika.webp",
    ("ブルーアーカイブ", "伊落マリー"): "ba_mari.webp",
    ("ブルーアーカイブ", "春原ココナ"): "ba_kokona.webp",
    ("ブルーアーカイブ", "丹花イブキ"): "ba_ibuki.webp",
    ("バーチャルシンガー", "鹿乃"): "vsinger_kano.webp",
    ("鳴潮", "达妮娅"): "ww_daniya.webp",
    ("鳴潮", "西格莉卡"): "ww_sigrika.webp",
    ("ゼンレスゾーンゼロ", "席德"): "zzz_seed.webp",
    ("少女終末旅行", "チト"): "shuumatsu_chito.webp",
    ("少女終末旅行", "ユーリ"): "shuumatsu_yuuri.webp",
}

# 小孩 / ~140cm 级娇小体型角色与超高挑角色：默认头身比（auto）跟随角色真实体型（对齐 U149 / 周防桃子 ~5.2 头身，避免被一刀切拉成 6 头身 OOC）
PETITE_ROLES: frozenset[str] = frozenset({
    "橘ありす", "櫻井桃華", "双葉杏", "輿水幸子", "白坂小梅", "星輝子",
    "周防桃子", "中谷育",
    "春原ココナ", "丹花イブキ", "伊原木ヨシミ", "アロナ", "プラナ",
    "チト", "ユーリ",
    "陸奥こまろ", "古都吹寿子", "尾鳥たん",
    "香風智乃", "白咲花", "星野ひなた", "姫坂乃愛", "越谷小鞠",
})
TALL_ROLES: frozenset[str] = frozenset({"諸星きらり"})


def auto_proportion_anchor_zh(role_names: Sequence[str], default_zh: str) -> str:
    """头身比选「自动」时按实际出场角色体型分级：全员娇小小孩按 U149/桃子约 5.2 头身，娇小与常规/高挑同框时写明身高差，常规少女保持默认约 6 头身。"""
    clean = [str(n or "").strip() for n in role_names if str(n or "").strip()]
    if not clean:
        return default_zh
    has_petite = any(n in PETITE_ROLES for n in clean)
    has_tall = any(n in TALL_ROLES for n in clean)
    all_petite = all(n in PETITE_ROLES for n in clean)
    if all_petite:
        return "人物面庞圆润清秀、约 5.2 头身娇小幼态比例（贴合角色原本娇小体型设定，不要拉长成高挑长腿，也不要画成 Q 版大头娃娃），纯 2D 手绘结构，姿态与手足自然。"
    if has_petite or has_tall:
        return "人物面庞精致清秀，头身比严格贴合各自身高体型设定（娇小角色约 5.2 头身、普通少女约 5.8～6 头身、高挑角色更修长，同框身高差自然分明，不画成 Q 版大头娃娃），纯 2D 手绘结构，姿态与手足自然。"
    return default_zh


@lru_cache(maxsize=64)
def _url_to_canonical_file() -> dict[str, Path]:
    mapping: dict[str, Path] = {}
    for key, fname in CANONICAL_REF_FILES.items():
        url = OFFICIAL_ART.get(key)
        p = CANONICAL_REFS_DIR / fname
        if url and p.is_file():
            mapping[url] = p
    return mapping


def canonical_sheet_bytes_for_url(url: str) -> bytes | None:
    """若该官方立绘 URL 已具备本地烘焙的纯净全身标准设定图，直接返回本地 WebP 字节。"""
    p = _url_to_canonical_file().get(str(url or "").strip())
    if p is None:
        return None
    try:
        return p.read_bytes()
    except OSError:
        return None


def canonical_cache_url(url: str) -> str:
    """对存在本地烘焙设定图的 URL 附加文件内容短哈希后缀，自动绕过数据库里缓存的旧版半身/SSR/海报脏图。"""
    u = str(url or "").strip()
    p = _url_to_canonical_file().get(u)
    if p is None:
        return u
    try:
        digest = hashlib.sha256(p.read_bytes()).hexdigest()[:10]
        return f"{u}#canonical={digest}"
    except OSError:
        return u


# 按角色默认脱掉夸张/繁复公式服，按歌曲季节场景设计符合角色性格的日常穿搭（不诱导偷懒照搬原立绘衣服）
ROLE_OUTFIT_RULES: dict[str, str] = {
    "千夏": "随季节与场景换舒适低调的私服，保留薄荷色侧马尾和小发卡，去掉演出服与背翼",
    "花譜": "默认脱掉繁复夸张的舞台公式服，按本曲季节与场景设计带少年感与少女轻盈层次的日系日常私服（不跨曲重复同一套衣服），保留樱粉波波头配耳后对称细编发与蓝紫眼眸，头上不戴帽饰",
    "理芽": "默认脱掉繁复夸张的舞台公式服，按本曲季节与场景搭配清冷都市感又带少女细节的日常私服，保留靛蓝短发与菱形耳坠",
    "春猿火": "默认脱掉繁复夸张的舞台公式服，按本曲季节与场景搭配清爽有层次的日系街头少女私服，保留双色挑染长发与耳机特征",
    "ヰ世界情緒": "默认脱掉繁复夸张的舞台公式服，按本曲季节与场景换穿柔和空灵的日系少女日常私服，保留银白长发遮右眼与清透左瞳",
    "幸祜": "默认脱掉繁复夸张的舞台公式服，按本曲季节与场景换穿简洁轻盈带冷感的日系日常私服，保留深蓝黑分层长发与耳饰",
    "依田芳乃": "默认脱掉厚重繁复的和服公式服，按本曲季节与场景搭配轻盈清透的森系或淡雅日系少女私服，守住空灵清澈软糯古韵气质",
    "月見ヤチヨ": "默认脱掉繁复笨重的和服与红伞公式服，改穿优雅轻便的现代或幻想感私服，保留银粉渐变长发与清透紫银眼眸",
    "杜野凛世": "换穿应景私服时必须守住大和抚子般的古典温婉与含蓄深情气质，不画随意路人睡裤装",
    "久川凪": "去掉舞台贝雷帽，按本曲季节与场景设计文艺松弛又软萌的日系少女日常私服，不洗成三次元成人路人穿搭",
    "久川颯": "按本曲季节与场景设计时尚甜美灵动的日系少女日常私服，与姐姐久川凪呼应又不撞衫，不洗成三次元成人路人穿搭",
    "福丸小糸": "保持娇小软萌的少女比例，按本曲季节与场景搭配符合努力家性格的清爽可爱日常私服（不照搬立绘粉毛球开衫），发色为深紫绀色微卷双马尾配莓紫红眼眸",
    "橘ありす": "默认脱掉华丽舞台演出礼服与皇冠，也不要跨曲照搬立绘深蓝短袖连衣裙；按本曲季节气温与场景重新搭配乖巧端庄、色彩清雅透气的少女日常穿搭（冬雪穿暖厚冬大衣与围巾连裤袜），保持 141cm 娇小早熟气质",
    "櫻井桃華": "默认脱掉繁复舞台大礼服，按本曲季节与场景搭配精致柔和的大小姐日常裙装或冬日斗篷大衣（不反复照搬同一套背心裙），保持 145cm 娇小端庄千金感",
    "双葉杏": "默认脱掉花哨舞台打歌服与大帽饰，按本曲季节与场景搭配慵懒软萌的居家或日常宽松少女穿搭，严格保持 139cm 幼态娇小约 5.2 头身比例",
    "輿水幸子": "默认脱掉繁复紫色舞台礼服与皇冠，按本曲季节与场景搭配精致可爱带傲娇大小姐细节的日常穿搭，保持 142cm 娇小身形",
    "神崎蘭子": "默认脱掉繁复哥特舞台大礼服、洋伞与背后黑紫羽翼，按本曲季节与场景换穿轻盈精致的轻哥特或古典日系少女日常私服，保留银灰双马尾与绯红眼眸",
    "鷺沢文香": "默认脱掉华丽舞台礼服与发带，也不要每张固定穿沉闷深藏青长披肩；按本曲季节与场景搭配素雅知性、色彩柔和透气的文学少女日常私服，守住沉静书卷气",
    "諸星きらり": "默认脱掉夸张露腰甜品舞台装，按本曲季节与场景搭配甜美柔和的日系少女日常私服，保留 186cm 高挑元气体态与橘金大波浪卷发",
    "二宮飛鳥": "默认脱掉繁复露腰绑带舞台装，按本曲季节与场景换穿利落酷系又保留少女质感的日常私服，保留橘粉层次短发与渐变浅蓝细辫",
    "白坂小梅": "默认脱掉华丽万圣节舞台礼服与骷髅礼帽，按本曲季节与场景换穿柔和微暗黑系或清爽安静的日系少女日常穿搭，保留 142cm 娇小身形与金短发长斜刘海遮右眼",
    "星輝子": "默认脱掉重金属舞台铆钉皮衣并去掉脸上红色星形油彩，按本曲季节与场景搭配松软自然带一点轻摇滚细节的素颜日常私服，保留 142cm 娇小身形、银白长发洋红挑染与长呆毛",
    "藤原肇": "默认脱掉舞台礼服与头巾，按本曲季节与场景搭配素雅清秀的自然系少女日常穿搭，守住沉静温润气质",
    "周防桃子": "默认脱掉舞台打歌服，按本曲季节与场景换穿清爽可爱的日系少女日常私服，保持 140cm 娇小约 5.2 头身比例",
    "箱崎星梨花": "默认脱掉舞台打歌服，按本曲季节与场景换穿清纯甜美的千金少女日常裙装或暖装，保持纯真大小姐气质",
    "望月杏奈": "默认脱掉舞台打歌服与兔耳礼帽，按本曲季节与场景自由搭配软萌轻盈或宅系连帽衫等日系少女日常穿搭，保留浅紫罗兰长发、头顶小呆毛与青绿眼眸",
    "七尾百合子": "默认脱掉舞台打歌服，按本曲季节与场景换穿清新文艺的学院或日系少女日常穿搭，保留深青蓝及肩发与暖金棕眼眸",
    "中谷育": "默认脱掉舞台打歌服，按本曲季节与场景换穿清爽元气又乖巧的日系日常少女穿搭，保持娇小小学生比例",
    "北沢志保": "默认脱掉舞台打歌服，按本曲季节与场景换穿简洁利落带沉静少女感的日系日常私服，守住外冷内热气质",
    "大崎甜花": "按本曲季节与场景搭配软糯温暖的宅系甜美少女日常私服，保持温柔圆润气质",
    "大崎甘奈": "日常换装时不照搬参考图棒球帽，按本曲季节与场景搭配精致甜美的日系时尚少女私服，细节精致可爱且与甜花呼应",
    "达妮娅": "默认脱掉繁复战斗礼服与红色手套，按本曲季节与场景换穿轻盈柔美的日系少女日常私服，保留粉白渐变长发（内层冰蓝挑染）、黑色花边发箍与淡紫蓝微垂眼眸",
    "西格莉卡": "默认脱掉繁复战斗服与头纱帽饰，按本曲季节与场景换穿轻盈元气的日系少女日常私服，保留柑橘橙色双侧蓬松灯笼麻花辫、精灵尖耳与青绿明亮大眼眸",
    "鹿乃": "日常换装时不照搬旧舞台贝雷帽，按本曲季节与场景换穿轻盈甜美的日系日常少女私服，保留浅茶棕微卷及肩发、头顶小巧米棕色小鹿角与垂耳小鹿耳及蓝紫渐变大眼眸",
}


# 选镜时的倾向，不进画师的外貌描述。不给现成的场景、表情或动作。
_ACTING = {
    "柚鳥ナツ": "会把日常里的小发现当成浪漫的大事，很认真地想和大家分享",
    "杏山カズサ": "觉得平常的日子就很好，嘴上嫌同伴异想天开，行动上却舍不得扫兴",
    "チト": "先弄懂事情，有把发生过的事留下来的习惯，关心人也有些嘴硬",
    "ユーリ": "想到什么就直说，遇上新鲜事，常常身体比疑问先动",
    "千夏": "面对人群容易退缩，自己的曲子被同伴唱出来时又有了勇气",
}


def acting_notes(names: Sequence[str]) -> str:
    cues = [f"{name}：{_ACTING[name]}" for name in dict.fromkeys(names) if name in _ACTING]
    return "只供理解出场者，按当下的处境取舍。" + "。".join(cues) + "。" if cues else ""


def cast_outfit_rules(names: Sequence[str]) -> str:
    """汇总出场角色专属的穿搭与气质守则（命中才输出，零冗余）。"""
    seen: set[str] = set()
    notes: list[str] = []
    for raw in names:
        nm = str(raw or "").strip()
        if not nm or nm in seen:
            continue
        rule = ROLE_OUTFIT_RULES.get(nm)
        if rule:
            seen.add(nm)
            notes.append(f"{nm}：{rule}")
    return "角色穿搭与气质守则（除非用户明确要求原版公式服）：" + "；".join(notes) + "。" if notes else ""

# 多视图/双形态官方原图显式指定参考侧，避免把背影或第二形态画成第二个人
OFFICIAL_ART_REF_HINTS: dict[str, str] = {
    "鎧塚みぞれ": "仅参考左侧正面人物",
    "傘木希美": "仅参考左侧正面人物",
}


def role_official_url(work_ja: str, role_ja: str) -> str:
    """按 (work_ja, role_ja) 精确查官图，跨作品合唱时按角色名回退到所属作品官图。"""
    url = OFFICIAL_ART.get((work_ja, role_ja))
    if url:
        return url
    return next((v for (_w, rj), v in OFFICIAL_ART.items() if rj == role_ja), "")


def role_all_names(role_ja: str) -> tuple[str, ...]:
    """返回目录内该角色的日文原名、全部外文别名与中文昵称，用于去重与屏蔽外链覆盖。"""
    out: list[str] = [role_ja]
    for w in (*CAST_CATALOG.values(), *OTHER_WORKS):
        for r in (*w.roles, *w.extra_roles):
            if r.ja == role_ja:
                out.extend((*r.aliases, *r.nicknames))
    return tuple(dict.fromkeys(n for n in out if n))


def character_names(*names: str) -> tuple[str, ...]:
    """给定歌手名或角色名，连同目录里同一角色的日文原名、外文名和昵称一起返回；是团体名时连成员一起（立绘候选按名字认人用）。"""
    out: list[str] = []
    for name in names:
        q = fold_text(name)
        if not q:
            continue
        out.append(name)
        cast = library_cast(name, "")
        for ja in cast.roles_ja if cast else ():
            out.extend(role_all_names(ja))
        for w in (*CAST_CATALOG.values(), *OTHER_WORKS):
            for r in w.roles:
                if any(fold_text(alias) == q for alias in r.names):
                    out.extend(role_all_names(r.ja))
    return tuple(dict.fromkeys(n for n in out if len(fold_text(n)) >= 2))


_NAME_CHAR = re.compile(r"[\w\u3040-\u30ff\u3400-\u9fff]")


def label_names(label: str, names: tuple[str, ...] | list[str]) -> bool:
    """立绘标签是不是在说这个人。三字以上的日文/中文全名出现即算（分镜写的「仅参考澁谷かのん发色」）；
    两字名和外文名要求两侧不是别的字（「鹿乃（私服）」算，「山中鹿乃子」「鹿乃子のこ」不算，kano 不认 kanon）。"""
    hay = fold_text(label)
    for name in names:
        needle = fold_text(name)
        if len(needle) < 2 or not hay:
            continue
        if hay == needle or (len(needle) >= 3 and not needle.isascii() and needle in hay):
            return True
        at = hay.find(needle)
        while at >= 0:
            before = hay[at - 1] if at > 0 else ""
            after = hay[at + len(needle)] if at + len(needle) < len(hay) else ""
            if not (before and _NAME_CHAR.match(before)) and not (after and _NAME_CHAR.match(after)):
                return True
            at = hay.find(needle, at + 1)
    return False


def curated_no_art_role(name: str) -> Role | None:
    """若给定名称/别名命中目录内「刻意留空（无合格官网图）」的角色，返回该 Role，否则返回 None。"""
    q = fold_text(name)
    if not q:
        return None
    for w in (*CAST_CATALOG.values(), *OTHER_WORKS):
        for r in (*w.roles, *w.extra_roles):
            if role_official_url(w.ja, r.ja):
                continue
            if any(fold_text(alias) == q for alias in (r.ja, *r.aliases, *r.nicknames)):
                return r
    return None


class SongCast(NamedTuple):
    work_ja: str
    short: str
    roles_ja: tuple[str, ...]
    looks: tuple[tuple[str, str], ...] = ()

    @property
    def line(self) -> str:
        names = " と ".join(self.roles_ja)
        head = f"『{self.work_ja}』"
        if self.short:
            head += f"（{self.short}）"
        return f"{head}の{names}"

    @property
    def is_large_group(self) -> bool:
        return len(self.roles_ja) > 5

    @property
    def persona_text(self) -> str:
        return "；".join(f"{ja}（{lk}）" for ja, lk in self.looks if lk)

    def picked_roles(self, board_subject: str) -> list[tuple[str, str]]:
        raw = str(board_subject or "").strip()
        pairs = list(self.looks) if self.looks else [(ja, "") for ja in self.roles_ja]
        if not pairs:
            return []
        folded = fold_text(raw)
        hit = [(ja, lk) for ja, lk in pairs if ja in raw or match_span(folded, ja) is not None]
        if self.is_large_group:
            return (hit or pairs[:2])[:3]
        if not raw or _FULL_BAND_CUE_RE.search(raw) or not hit or len(hit) >= len(pairs):
            return pairs
        return hit

    def segment_look(self, board_subject: str) -> str:
        picked = self.picked_roles(board_subject)
        if self.is_large_group and picked:
            head = f"『{self.work_ja}』" + (f"（{self.short}）" if self.short else "")
            desc = "、".join(f"{ja}（{lk}）" if lk else ja for ja, lk in picked)
            return f"{head}の{' と '.join(ja for ja, _ in picked)}（100% 纯 2D 日系动画角色，外貌按原作设定，本次画面仅画这 {len(picked)} 人：{desc}）。"
        if picked and len(picked) < len(self.roles_ja):
            head = f"『{self.work_ja}』" + (f"（{self.short}）" if self.short else "")
            desc = "、".join(f"{ja}（{lk}）" if lk else ja for ja, lk in picked)
            return f"{head}の{' と '.join(ja for ja, _ in picked)}（外貌按原作设定，本次仅画这 {len(picked)} 人：{desc}）。"
        tail = f"：{self.persona_text}" if self.persona_text else ""
        return f"{self.line}（外貌按原作设定{tail}）。"


class _Hit(NamedTuple):
    start: int
    end: int
    kind: str
    work: Work
    role: Role | None
    members: tuple[str, ...]


_KIND_RANK = {"role": 0, "unit": 1, "work": 2}


def _hits(text: str) -> list[_Hit]:
    folded = fold_text(text)
    found: list[_Hit] = []
    for work in (*CAST_CATALOG.values(), *OTHER_WORKS):
        for alias in (work.ja, work.short, *work.aliases):
            span = match_span(folded, alias)
            if span:
                found.append(_Hit(span[0], span[1], "work", work, None, ()))
        for role in work.roles:
            for alias in (role.ja, *role.aliases):
                span = match_span(folded, alias)
                if span:
                    found.append(_Hit(span[0], span[1], "role", work, role, ()))
        units = work.subunits + work.extra_units
        if work.unit_ja and work.match_unit:
            members = tuple(role.ja for role in work.members)
            units += tuple((alias, members) for alias in (work.unit_ja, *work.unit_aliases))
        for alias, members in units:
            span = match_span(folded, alias)
            if span:
                found.append(_Hit(span[0], span[1], "unit", work, None, members))
    found.sort(key=lambda hit: (hit.start - hit.end, _KIND_RANK[hit.kind], hit.start))
    taken: list[_Hit] = []
    for hit in found:
        if any(hit.start < prev.end and prev.start < hit.end for prev in taken):
            continue
        taken.append(hit)
    taken.sort(key=lambda hit: hit.start)
    return taken


def library_cast(artist: str, album: str) -> SongCast | None:
    """从曲库歌手、专辑直接命中内置作品与角色人设卡。对不上、跨作品冲突、或只有虹夏一人时返回 None。"""
    artist_hits = _hits(artist)
    album_hits = _hits(album)
    works: list[Work] = []
    for hit in artist_hits + album_hits:
        if hit.kind == "work" and hit.work not in works:
            works.append(hit.work)
    chosen: list[tuple[Work, Role]] = []
    seen: set[str] = set()

    def take(work: Work, role: Role) -> None:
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
    if any(other not in role_works for other in works):
        return None
    if len(role_works) > 1 and works:
        return None
    primary = chosen[0][0]
    roles = tuple(role for _work, role in chosen)
    if all(role == NIJIKA for role in roles):
        return None
    return SongCast(
        primary.ja,
        primary.short if len(role_works) == 1 else "",
        tuple(role.ja for role in roles),
        tuple((role.ja, role.look) for role in roles),
    )


def urls_for_cast(cast: SongCast, *, max_images: int = 16, board_subject: str = "", skip_self_known: bool = False) -> list[str]:
    if skip_self_known and is_self_known_work(cast.work_ja):
        return []
    target_ja = [ja for ja, _ in cast.picked_roles(board_subject)] if board_subject else list(cast.roles_ja[: (3 if cast.is_large_group else max_images)])
    urls: list[str] = []
    for ja in target_ja:
        url = OFFICIAL_ART.get((cast.work_ja, ja))
        if not url:
            url = next((v for (_w, rj), v in OFFICIAL_ART.items() if rj == ja), "")
        if url and url not in urls:
            urls.append(url)
    return urls[:max_images]


KNOWN_REAL_VOCALISTS: tuple[str, ...] = (
    "NewJeans", "IVE", "KiiiKiii", "YOASOBI", "Aimer", "やなぎなぎ", "milet", "Annabel",
    "许巍", "王菲", "周杰伦", "陈奕迅", "藤井風", "KOKIA", "Duca", "茶太", "鎖那",
    "ラブリーサマーちゃん", "笹川真生", "Lamp", "Goose house", "ゴンチチ", "岸部眞明",
    "Earth, Wind & Fire", "Earth， Wind & Fire", "Ellie Goulding", "市川淳", "日向萌",
)


def is_known_real_artist(artist: str, album: str = "") -> bool:
    """命中常听三次元歌手/纯音乐人且专辑未指向内置二次元作品时返回 True，免去分镜模型白搜歌手身份。"""
    if not artist or library_cast(artist, album) is not None:
        return False
    if any(h.kind == "work" for h in _hits(album)):
        return False
    folded = fold_text(artist)
    return any(match_span(folded, name) is not None for name in KNOWN_REAL_VOCALISTS)


CAST_COUNTS = ("auto", "all", "pick", "few")
type CastSelection = dict[str, list[str] | None]


def resolve_cast_name(raw: object) -> tuple[str, str | None] | None:
    """将团键、团名或角色名归一为（团键，角色原名）；团名优先于别名。"""
    if not isinstance(raw, str) or not raw.strip():
        return None
    name = fold_text(raw)
    if name == "nijika":
        return "kessoku", NIJIKA.ja
    for key, work in CAST_CATALOG.items():
        if name in map(fold_text, (key, work.label, work.unit_ja, *work.unit_aliases)):
            return key, None
    compact = name.replace(" ", "")
    for key, work in CAST_CATALOG.items():
        for role in work.members:
            if any(compact == fold_text(alias).replace(" ", "") for alias in role.names):
                return key, role.ja
    return None


def normalize_cast(raw: object, *, strict: bool = False) -> CastSelection:
    """持久格式为 JSON 对象；调用方也可用团键或角色名列表。空成员列表等于移除该团。"""
    if raw is None:
        return {}
    if isinstance(raw, str) and not strict:
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    chosen: CastSelection = {}

    def invalid() -> None:
        if strict:
            raise ValueError("选角范围里有不认识的团或角色")

    if isinstance(raw, dict):
        for key, names in raw.items():
            if key not in CAST_CATALOG or (names is not None and not isinstance(names, list)):
                invalid()
                continue
            if names is None:
                chosen[key] = None
                continue
            picked = []
            for item in names:
                hit = resolve_cast_name(item)
                if not hit or hit[0] != key or hit[1] is None:
                    invalid()
                elif hit[1] not in picked:
                    picked.append(hit[1])
            if picked:
                chosen[key] = picked
    elif isinstance(raw, list):
        for item in raw:
            hit = resolve_cast_name(item)
            if not hit:
                invalid()
                continue
            key, name = hit
            if name is None:
                chosen[key] = None
            elif key not in chosen:
                chosen[key] = [name]
            elif (names := chosen[key]) is not None and name not in names:
                names.append(name)
    else:
        invalid()
    return {key: chosen[key] for key in CAST_CATALOG if key in chosen}


def normalize_favorites(raw: object, *, strict: bool = False) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str) and not strict:
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    if isinstance(raw, list):
        hits = [resolve_cast_name(item) for item in raw]
        if not strict or all(hit and hit[1] for hit in hits):
            return list(dict.fromkeys(hit[1] for hit in hits if hit and hit[1]))
    if strict:
        raise ValueError("我的推里有不认识的角色")
    return []


def drawing_subject(key: str, names: list[str] | None) -> str:
    return "nijika" if key == "kessoku" and names == [NIJIKA.ja] else key


def candidate_pool(work: Work, names: list[str] | None) -> tuple[Role, ...]:
    return work.members if names is None else tuple(role for role in work.members if role.ja in names)


def _shot_limits(work: Work, members: tuple[Role, ...], count: str) -> tuple[bool, int]:
    full = len(members) == 1 or count == "all" or (count == "auto" and len(members) <= 5)
    limit = len(members) if full else min(len(members), 2 if count == "few" else work.max_per_shot)
    return full, limit


def mentioned_members(work: Work, text: str) -> set[Role]:
    folded = fold_text(text)
    hits = []
    for role in work.members:
        for alias in role.names:
            if span := match_span(folded, alias):
                hits.append((*span, role))
        if role.single_re and (single := role.single_re.search(folded)):
            hits.append((*single.span(), role))
    used: list[tuple[int, int]] = []
    selected: set[Role] = set()
    for start, end, role in sorted(hits, key=lambda h: h[0] - h[1]):
        if not any(start < right and left < end for left, right in used):
            used.append((start, end))
            selected.add(role)
    return selected


def pick_band_members(
    subject: str, board_subject: str, *, seed_text: str = "",
    names: list[str] | None = None, count: str = "auto",
) -> tuple[Role, ...]:
    work = CAST_CATALOG[subject]
    pool = candidate_pool(work, names)
    full, limit = _shot_limits(work, pool, count)
    if full:
        return pool
    if limit == len(pool) and _FULL_BAND_CUE_RE.search(board_subject):
        return pool
    hits = mentioned_members(work, board_subject)
    if picked := tuple(role for role in pool if role in hits):
        return picked[:limit]
    if limit == len(pool) and count != "few":
        return pool
    groups = work.pair_seeds or tuple(members for _, members in work.subunits)
    in_pool = {role.ja: role for role in pool}
    choices = [group for group in groups if all(name in in_pool for name in group)]
    if choices:
        seed = hashlib.sha256((seed_text or board_subject or subject).encode()).digest()
        return tuple(in_pool[name] for name in choices[int.from_bytes(seed[:4]) % len(choices)][:limit])
    return pool[:min(2, limit)]


def band_look(work: Work, picked: tuple[Role, ...]) -> str:
    looks = "、".join(role.persona for role in picked)
    return f"《{work.ja}》的{work.unit_ja}（仅画这 {len(picked)} 人）：{looks}。"


def band_who_text(work: Work, *, names: list[str] | None = None, count: str = "auto") -> str:
    pool = candidate_pool(work, names)
    full, limit = _shot_limits(work, pool, count)
    roster = "、".join(role.ja for role in pool)
    if full:
        rule = f"同一画面必须画齐这 {len(pool)} 位成员，远景里可凭轮廓和位置区分。"
    elif limit == len(pool) and count != "few":
        rule = "依歌曲选全员或最贴合的 1～2 人出场。"
    else:
        rule = f"根据歌曲挑最贴合的 1～{limit} 人出场。"
    rules = cast_outfit_rules([role.ja for role in pool])
    tail = f"\n{rules}" if rules else ""
    return (
        f"出场人选来自《{work.ja}》的「{work.unit_ja}」。候选成员仅限：{roster}。"
        f"{rule}请写明实际登场的成员日文全名；"
        f"其余成员不要出现（包括背景）。外貌由程序补齐；refs 写 []。{tail}"
    )


def band_official_refs(
    work: Work, members: tuple[Role, ...], *, max_images: int = 5, skip_self_known: bool = False,
) -> list[tuple[str, str]]:
    if skip_self_known and is_self_known_work(work.ja):
        return []
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for role in members:
        url = OFFICIAL_ART.get((work.ja, role.ja))
        if url and url not in seen:
            seen.add(url)
            out.append((url, role.ja))
            if len(out) >= max_images:
                break
    return out


def band_official_urls(work: Work, members: tuple[Role, ...], *, max_images: int = 5) -> list[str]:
    return [url for url, _ in band_official_refs(work, members, max_images=max_images)]


type MixGroup = tuple[str, Work, tuple[Role, ...]]


def mix_groups(selection: CastSelection) -> tuple[list[MixGroup], list[MixGroup]]:
    picked = [
        (k, CAST_CATALOG[k], pool)
        for k, names in selection.items()
        if k in CAST_CATALOG and (pool := candidate_pool(CAST_CATALOG[k], names))
    ]
    if len(picked) >= 2:
        return picked, []
    if len(picked) == 1:
        only_key = picked[0][0]
        return picked, [(k, w, w.members) for k, w in CAST_CATALOG.items() if k != only_key]
    return [], [(k, w, w.members) for k, w in CAST_CATALOG.items()]



def normalize_draw_cast(raw: object) -> CastSelection:
    """The browser sends canonical group-key/name pairs, not global aliases."""
    if not isinstance(raw, dict) or len(raw) > len(CAST_CATALOG):
        raise ValueError("曲绘选角快照无效")
    out: CastSelection = {}
    for key, names in raw.items():
        group = CAST_CATALOG.get(key)
        if not group:
            raise ValueError("曲绘选角快照的团体已失效")
        if names is None:
            out[key] = None
            continue
        members = {role.ja for role in group.members}
        if not isinstance(names, list) or not names or len(names) > len(members) or any(
            not isinstance(name, str) or name not in members for name in names
        ):
            raise ValueError("曲绘选角快照中有不属于该团的角色")
        out[key] = list(dict.fromkeys(names))
    return out


def normalize_idea_cast(raw: object) -> CastSelection:
    """One-off storyboard cast: one to three named canonical roles, never a whole group."""
    if not isinstance(raw, dict) or not raw or len(raw) > 3:
        raise ValueError("灵感要指定 1 到 3 位角色")
    cast: CastSelection = {}
    for key, names in raw.items():
        group = CAST_CATALOG.get(key)
        members = {role.ja for role in group.members} if group else set()
        if not isinstance(names, list) or not names or len(names) > 3 or any(
            not isinstance(name, str) or name not in members for name in names
        ):
            raise ValueError("灵感名单有不属于该团的角色")
        cast[key] = list(dict.fromkeys(names))
    if sum(len(names or []) for names in cast.values()) > 3:
        raise ValueError("灵感要指定 1 到 3 位角色")
    return cast


def idea_cast_from_version(raw: object) -> CastSelection | None:
    try:
        params = json.loads(raw) if isinstance(raw, str) else raw
        return normalize_idea_cast(params.get("idea_cast")) if isinstance(params, dict) and params.get("idea_cast") else None
    except (ValueError, TypeError):
        return None


def _mix_shot_limits(anchors: list[MixGroup], partners: list[MixGroup], count: str) -> tuple[bool, int]:
    del partners
    if len(anchors) >= 2:
        total = sum(len(roles) for _, _, roles in anchors)
        full = (count == "all" and total <= 6) or (count == "auto" and total <= 5)
        if full:
            return True, total
        if count == "all":
            return False, min(total, 5)
        return False, (2 if count == "few" else min(total, 4))
    if len(anchors) == 1:
        if count == "few":
            return False, 2
        if count == "all":
            return False, min(5, len(anchors[0][2]) + 2)
        return False, 4
    return False, (2 if count == "few" else (5 if count == "all" else 4))


def _seeded_order(items: list, seed_text: str) -> list:
    if len(items) <= 1:
        return list(items)
    keyed = [
        (hashlib.sha256(f"{seed_text}:{i}".encode()).digest()[:8], i, item)
        for i, item in enumerate(items)
    ]
    keyed.sort(key=lambda row: (row[0], row[1]))
    return [row[2] for row in keyed]


def mentioned_mix_entries(groups: list[MixGroup], text: str) -> list[tuple[str, Work, Role]]:
    folded = fold_text(text)
    if not folded:
        return []
    hits: list[tuple[int, int, str, Work, Role]] = []
    for key, work, roles in groups:
        for role in roles:
            for alias in role.names:
                if span := match_span(folded, alias):
                    hits.append((span[0], span[1], key, work, role))
            if role.single_re and (single := role.single_re.search(folded)):
                hits.append((single.start(), single.end(), key, work, role))
    used: list[tuple[int, int]] = []
    ordered: list[tuple[int, str, Work, Role]] = []
    for start, end, key, work, role in sorted(hits, key=lambda h: (h[0] - h[1], h[0])):
        if not any(start < right and left < end for left, right in used):
            used.append((start, end))
            ordered.append((start, key, work, role))
    ordered.sort(key=lambda row: row[0])
    out: list[tuple[str, Work, Role]] = []
    seen: set[tuple[str, str]] = set()
    for _, key, work, role in ordered:
        sig = (key, role.ja)
        if sig not in seen:
            seen.add(sig)
            out.append((key, work, role))
    return out


def pick_mix_members(
    selection: CastSelection, board_subject: str, *, seed_text: str = "", count: str = "auto",
) -> tuple[tuple[Work, Role], ...]:
    anchors, partners = mix_groups(selection)
    all_groups = anchors + partners
    full, limit = _mix_shot_limits(anchors, partners, count)
    if full:
        return tuple((work, role) for _, work, roles in anchors for role in roles)
    seed_base = seed_text or board_subject or "mix"
    hits = mentioned_mix_entries(all_groups, board_subject)
    chosen: list[tuple[str, Work, Role]] = []
    seen_roles: set[tuple[str, str]] = set()
    seen_units: set[str] = set()

    def take(key: str, work: Work, role: Role) -> None:
        sig = (key, role.ja)
        if sig not in seen_roles and len(chosen) < limit:
            seen_roles.add(sig)
            seen_units.add(key)
            chosen.append((key, work, role))

    if len(anchors) == 1:
        akey, awork, aroles = anchors[0]
        anchor_hits = [(k, w, r) for k, w, r in hits if k == akey]
        partner_hits = [(k, w, r) for k, w, r in hits if k != akey]
        if anchor_hits:
            take(*anchor_hits[0])
        else:
            pick_r = _seeded_order(list(aroles), f"{seed_base}:anchor")[0]
            take(akey, awork, pick_r)
        for k, w, r in partner_hits:
            if k not in seen_units:
                take(k, w, r)
        if len(seen_units) < 2 and partners:
            pk, pw, proles = _seeded_order(partners, f"{seed_base}:partner")[0]
            take(pk, pw, _seeded_order(list(proles), f"{seed_base}:{pk}")[0])
        for k, w, r in anchor_hits[1:] + partner_hits:
            take(k, w, r)
    else:
        for k, w, r in hits:
            if k not in seen_units:
                take(k, w, r)
        for k, w, r in hits:
            if len(seen_units) < 2 and len(chosen) >= limit - 1:
                break
            take(k, w, r)
        min_units = 3 if (not anchors and count == "all") else 2
        for k, w, roles in _seeded_order(all_groups, f"{seed_base}:units"):
            if len(seen_units) >= min_units and len(chosen) >= 2:
                break
            if k not in seen_units and roles:
                take(k, w, _seeded_order(list(roles), f"{seed_base}:{k}")[0])
                if len(chosen) >= limit:
                    break
    return tuple((work, role) for _, work, role in chosen[:limit])


def mix_look(picked: tuple[tuple[Work, Role], ...]) -> str:
    entries = "；".join(f"《{work.ja}》的{role.persona}" for work, role in picked)
    return f"跨作品角色混搭同框（仅画这 {len(picked)} 人，各自按原作特征区分、画风统一）：{entries}。"


def mix_who_text(
    selection: CastSelection, *, count: str = "auto", seed_text: str = "", batch_slot: int | None = None,
) -> str:
    anchors, partners = mix_groups(selection)
    full, limit = _mix_shot_limits(anchors, partners, count)
    anchor_rules = cast_outfit_rules([r.ja for _, _, roles in anchors for r in roles])
    rules_tail = f"\n{anchor_rules}" if anchor_rules else ""
    slot_note = f"（本张是连抽第 {batch_slot + 1} 张，请与其他张错开出场角色组合。）" if batch_slot is not None else ""
    if full:
        roster = "；".join(f"《{w.ja}》的{'、'.join(r.ja for r in roles)}" for _, w, roles in anchors)
        return (
            f"角色混搭模式：候选角色仅限：{roster}。同一画面必须让这 {limit} 位跨作品角色全部同框，远景里可凭轮廓和位置区分。"
            "请写明每位角色的日文全名；其余角色不要出现（包括背景）。"
            f"外貌由程序补齐；refs 写 []。{rules_tail}"
        )
    if len(anchors) >= 2:
        ordered = _seeded_order(anchors, seed_text or "mix")
        roster = "；".join(f"《{w.ja}》「{w.unit_ja or w.label}」（{'、'.join(r.ja for r in roles)}）" for _, w, roles in ordered)
        rule = (
            "请从至少 2 个不同组合中各挑 1 人，共 2 人跨作品同框互动。"
            if count == "few" else
            f"请从不同组合中跨团挑 4～{limit} 人同框群像（至少覆盖 2 个不同组合）。"
            if count == "all" else
            f"请按歌曲气质从至少 2 个不同组合中跨团挑 2～{limit} 人同框互动。"
        )
        return (
            f"角色混搭模式（跨组合/跨作品同框）。候选池仅限：{roster}。{rule}{slot_note}"
            "请写明每位实际登场角色的日文全名；"
            f"候选池外的角色不要出现（包括背景）。外貌由程序补齐；refs 写 []。{rules_tail}"
        )
    ordered_partners = _seeded_order(partners, seed_text or "mix")
    spotlight = ordered_partners[:4]
    spot_text = "；".join(f"《{w.ja}》「{w.unit_ja or w.label}」（{'、'.join(r.ja for r in roles[:6])}）" for _, w, roles in spotlight)
    rest_text = "、".join(f"{w.label}（{'/'.join(r.ja for r in roles[:3])}{'等' if len(roles) > 3 else ''}）" for _, w, roles in ordered_partners[4:])
    if len(anchors) == 1:
        _, aw, aroles = anchors[0]
        anames = "、".join(r.ja for r in aroles)
        span = "共 2 人" if count == "few" else f"共 2～{limit} 人"
        return (
            f"角色混搭模式：必须包含《{aw.ja}》的 {anames} 至少 1 人，并搭配其他不同作品/组合的角色，{span}在同一画面同框互动。{slot_note}"
            f"本张优先推荐搭档池：{spot_text}" + (f"（或选用其他内置组合：{rest_text}）。" if rest_text else "。")
            + f"请写明每位实际登场角色的日文全名；外貌由程序补齐；refs 写 []。{rules_tail}"
        )
    rule = (
        "请跨不同作品/组合挑 2 位角色同框互动（必须来自 2 个不同组合）。"
        if count == "few" else
        "请跨不同作品/组合挑 4～5 位角色同框群像（至少来自 3 个不同组合）。"
        if count == "all" else
        "请按歌曲气质跨不同作品/组合挑 2～4 位角色同框互动（必须来自至少 2 个不同组合）。"
    )
    return (
        f"角色混搭模式（不同组合、不同作品的角色跨界同框）。{rule}{slot_note}"
        f"本张优先推荐从这几组跨作品撮合：{spot_text}"
        + (f"；若歌词或用户想法点名了其他内置组合（{rest_text}）也可直接选用。" if rest_text else "。")
        + "请写明每位实际登场角色的日文全名；外貌由程序补齐；refs 写 []。"
    )


def mix_official_refs(
    picked: tuple[tuple[Work, Role], ...], *, max_images: int = 5, skip_self_known: bool = False,
) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for work, role in picked:
        if skip_self_known and is_self_known_work(work.ja):
            continue
        url = OFFICIAL_ART.get((work.ja, role.ja))
        if url and url not in seen:
            seen.add(url)
            out.append((url, role.ja))
            if len(out) >= max_images:
                break
    return out


def _material_choices(groups: tuple[tuple[str, ...], ...], roles: tuple[Role, ...]) -> str:
    personas = {role.ja: role.persona for role in roles}
    return "{" + "|".join("与".join(personas[name] for name in group) for group in groups) + "}"


def band_materials() -> list[dict[str, str]]:
    old_groups = (
        ("高海千歌", "桜内梨子", "渡辺曜"), ("澁谷かのん", "唐可可"),
        ("日野下花帆", "乙宗梢"), ("高坂穂乃果", "南ことり", "園田海未"),
    )
    old_choices = _material_choices(old_groups, tuple(role for work in CAST_CATALOG.values() for role in work.members))
    return [
        {"key": "nijika", "name": LEGACY_LABELS["nijika"], "body": NIJIKA_LOOK},
        *({"key": key, "name": work.material_name, "body": work.material_body} for key, work in CAST_CATALOG.items()),
        {"key": "lovelive", "name": "LoveLive!（随机 2～3 人组合）",
         "body": f"《ラブライブ！シリーズ》学园偶像（纯 2D 日系动画角色，画面仅登场这组角色）：{old_choices}。"},
    ]


def cast_catalog() -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for key, work in CAST_CATALOG.items():
        groups.setdefault(work.group, []).append({
            "key": key, "label": work.label,
            "aliases": list(dict.fromkeys((work.ja, work.short, work.unit_ja, *work.aliases, *work.unit_aliases))),
            "members": [
                {"name": role.ja, "aliases": [*role.aliases, *role.nicknames],
                 "solo_variant": drawing_subject(key, [role.ja])}
                for role in work.members
            ],
            "subunits": [{"label": label, "members": list(names)} for label, names in work.subunits],
        })
    return [{"label": group, "units": units} for group, units in groups.items()]
