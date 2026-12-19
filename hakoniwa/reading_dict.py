"""跨语言离线词典与词频引擎（2026-12-08 重构）。

统一管理三语离线词典（只读静态语言学数据，不存任何个人数据）与真实语料词频：
1. 日语（JA）：基于 Tomoshi Open Data Layer（JMdict 217k 词条简体中文逐义项释义 + KANJIDIC2 13k 汉字 +
   9.9k 中日译法辨析 cn_contrast + JLPT/词频排行，CC BY-SA 4.0）与 `wordfreq`；
2. 英语（EN）：基于 ECDICT（MIT 许可，精选去噪 ~250k 实用英语词条：音标、简洁中文释义、英文定义、
   柯林斯星级、牛津 3000、BNC/FRQ 频次与词形变换）与 `wordfreq`；
3. 中文（ZH）：基于 CC-CEDICT（CC BY-SA 4.0，~125k 简繁词条与拼音）与 `wordfreq`。

无词典文件时（如 CI 精简测试环境）优雅降级至内置基础高危同形异义词表与 `wordfreq`，永不崩溃。
同步构建命令：`python scripts/build_reading_dicts.py sync`
"""

from __future__ import annotations

import atexit
import json
import logging
import math
import os
import sqlite3
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

from .config import Settings, get_settings

try:
    from wordfreq import get_frequency_dict as _get_frequency_dict
    from wordfreq import zipf_frequency as _zipf_frequency
except ImportError:  # pragma: no cover - 精简环境降级
    _get_frequency_dict = None
    _zipf_frequency = None

log = logging.getLogger("hakoniwa.reading_dict")

DICT_DB_FILENAME = "reading_dicts.db"
DICT_SCHEMA_VERSION = 1

# 高危中日同形异义 / 语境易误读补充警戒（通用语言学事实，不含任何单书硬编码）
JA_FALSE_FRIEND_CAUTIONS: dict[str, dict[str, str]] = {
    "遠慮": {"reading": "えんりょ", "gloss": "客气、拘束、顾忌；婉拒", "caution": "与中文「深谋远虑」相反，现代日语主指因顾忌他人而克制、客气或谢绝。"},
    "面倒": {"reading": "めんどう", "gloss": "麻烦、棘手；照料（面倒を見る）", "caution": "不仅指「麻烦事」，配「を見る」时是「照顾、照看」。"},
    "始末": {"reading": "しまつ", "gloss": "善后收拾、处理；糟糕的结局/下场；事情经纬", "caution": "叙述句末常表「结果闹成那样糟糕收场」，并非单纯中性经过。"},
    "体裁": {"reading": "ていさい", "gloss": "体面、外观、门面（非「文学体裁」）", "caution": "主要指外在体面与顾及面子，不是中文的文体样式。"},
    "分別": {"reading": "ふんべつ", "gloss": "懂事理的辨别力、分寸感", "caution": "读 ふんべつ 指明辨是非的分寸考量，非「离别分别」。"},
    "有様": {"reading": "ありさま", "gloss": "（常带唏嘘或狼狈感的）光景、惨状、现状模样", "caution": "书面常含「这副模样/落魄景象」的情感色彩。"},
    "因縁": {"reading": "いんねん", "gloss": "宿缘；找茬生事（因縁をつける）", "caution": "除佛教/宿命因缘外，口语常指借故纠缠找碴。"},
    "無心": {"reading": "むしん", "gloss": "无杂念/天真；伸手要钱（無心する）", "caution": "既可指禅意纯真，也常指厚颜向人索求财物。"},
    "我慢": {"reading": "がまん", "gloss": "忍耐、克制、硬撑", "caution": "非中文「骄傲自满」，而是克制忍耐。"},
    "手紙": {"reading": "てがみ", "gloss": "书信、信件", "caution": "指书信，非卫生纸。"},
    "丈夫": {"reading": "じょうぶ", "gloss": "结实、健康、牢固", "caution": "形容身体硬朗或物品结实，非配偶。"},
    "娘": {"reading": "むすめ", "gloss": "女儿；年轻姑娘", "caution": "指女儿或姑娘，非母亲。"},
    "愛人": {"reading": "あいじん", "gloss": "情人、婚外恋人", "caution": "现代日语多指婚外情对象，不可直译成合法配偶。"},
    "一応": {"reading": "いちおう", "gloss": "姑且、大致上、先试着（含保留余地）", "caution": "常隐含「虽不完全满意但姑且如此」的退步语气。"},
    "結構": {"reading": "けっこう", "gloss": "足够了/不必了（婉拒）；相当不错", "caution": "对话中「結構です」多为婉拒「不用了」，并非夸赞。"},
    "適当": {"reading": "てきとう", "gloss": "敷衍应付；正式语境指「恰当」", "caution": "评价人或行为时常带负面「随便应付」，须依上下文辨正负。"},
    "微妙": {"reading": "びみょう", "gloss": "难说、有点悬/耐人寻味；精细微妙", "caution": "现代叙事常含「不太好直说/有点尴尬」。"},
    "迷惑": {"reading": "めいわく", "gloss": "给别人添的麻烦、困扰", "caution": "非心理上的「疑惑不解」，而是打扰麻烦别人。"},
    "深刻": {"reading": "しんこく", "gloss": "事态严峻、沉重棘手", "caution": "多指危机严重沉重，一般不用于夸思想深邃。"},
    "必死": {"reading": "ひっし", "gloss": "拼尽全力、拚命", "caution": "强调竭尽全力投入，未必字面赴死。"},
    "処分": {"reading": "しょぶん", "gloss": "处理掉（物品/职务）、处分", "caution": "日常丢弃或处理旧物也用「処分」。"},
    "切ない": {"reading": "せつない", "gloss": "揪心、酸楚、郁结难言", "caution": "非「切近/恳切」。"},
    "地道": {"reading": "じみち", "gloss": "踏踏实实、稳扎稳打", "caution": "与中文「地道正宗」无关。"},
    "工作": {"reading": "こうさく", "gloss": "手工制作；暗中活动策反", "caution": "非中文泛指的职业「工作」。"},
    "怪我": {"reading": "けが", "gloss": "受伤、外伤", "caution": "非「责怪我」。"},
    "得意": {"reading": "とくい", "gloss": "拿手擅长；沾沾自喜", "caution": "除自鸣得意外，最高频义项是「擅长、拿手」。"},
    "邪魔": {"reading": "じゃま", "gloss": "妨碍、打扰、碍事", "caution": "多指妨碍打扰，非中文「妖魔邪祟」。"},
    "おもむろに": {"reading": "おもむろに", "gloss": "慢慢地、从容不慌不忙地", "caution": "原义是「从容徐缓地」，切勿按现代误用读成「突然」。"},
    "あくまで": {"reading": "あくまで", "gloss": "归根到底不过是；坚持到底", "caution": "有「限定本质（说到底只是…）」与「彻底贯彻（抗争到底）」双向义，须按上下文辨清。"},
    "素直": {"reading": "すなお", "gloss": "坦率顺从、不拧巴矫情", "caution": "非中文「朴素老实」，重在心理通透不别扭。"},
    "世間": {"reading": "せけん", "gloss": "世俗社会目光、周围人情世态", "caution": "日语语境重「周围人的目光与舆论共同体」。"},
    "執着": {"reading": "しゅうちゃく", "gloss": "执念、放不下的强烈依恋", "caution": "可读 しゅうちゃく 或 しゅうじゃく。"},
    "異化": {"reading": "いか", "gloss": "陌生化/使熟悉之物显得异样疏离", "caution": "文学美学重「陌生化」，社会哲学中的马克思异化在日语里多作「疎外」。"},
    "疎外": {"reading": "そがい", "gloss": "疏离、异化（社会哲学核心译词）", "caution": "日语哲学中「疎外」对应中文社会哲学的「异化」。"},
    "あえて": {"reading": "あえて", "gloss": "偏偏、故意、明知有阻力仍刻意为之", "caution": "带「顶着阻碍刻意去做」的语气张力。"},
    "さほど": {"reading": "さほど", "gloss": "（多接否定）并不怎么、谈不上多么", "caution": "常呼应句末否定。"},
    "ろくに": {"reading": "ろくに", "gloss": "（接否定）没能像样地、连起码的…都没", "caution": "常与否定搭配表未达正常水准。"},
    "もっぱら": {"reading": "もっぱら", "gloss": "专门、一味只顾着；主要传闻", "caution": "提示注意力或议论高度集中于单一方向。"},
    "ひたすら": {"reading": "ひたすら", "gloss": "一个劲儿地、一心一意只是", "caution": "强调动作或情绪纯粹单一。"},
    "いかにも": {"reading": "いかにも", "gloss": "果然名不虚传、摆明一副…模样", "caution": "表达典型得一眼确认的语气。"},
    "おろそか": {"reading": "おろそか", "gloss": "马虎、疏忽轻慢", "caution": "常见「おろそかにする」＝轻视敷衍。"},
    "うつろ": {"reading": "うつろ", "gloss": "空洞、恍惚、失去实质的空虚", "caution": "常形容目光或内心空虚失神。"},
    "しみじみ": {"reading": "しみじみ", "gloss": "深切地、由衷沁入心底地体味", "caution": "安静而绵长的深切感触。"},
    "わだかまり": {"reading": "わだかまり", "gloss": "心头芥蒂、解不开的疙瘩", "caution": "指潜伏心底的隔阂与不满。"},
    "いたたまれない": {"reading": "いたたまれない", "gloss": "愧疚尴尬或难受得待不住、无地自容", "caution": "字面源于「居る＋堪る」否定。"},
    "そっけない": {"reading": "そっけない", "gloss": "冷淡、生硬缺乏温情", "caution": "形容态度简短冷漠。"},
    "何気ない": {"reading": "なにげない", "gloss": "若无其事的、看似随口无心的", "caution": "叙事中常反衬表面无心而暗藏机锋。"},
    "かろうじて": {"reading": "かろうじて", "gloss": "好不容易才、勉强差一点失败", "caution": "强调仅剩一线余地。"},
    "むしろ": {"reading": "むしろ", "gloss": "倒不如说、反而", "caution": "降级前项并强化后项判断。"},
    "せめて": {"reading": "せめて", "gloss": "哪怕至少、退一步说好歹", "caution": "退守最低限度愿望。"},
    "いっそ": {"reading": "いっそ", "gloss": "索性、干脆还不如", "caution": "带破釜沉舟的切换语气。"},
    "とりわけ": {"reading": "とりわけ", "gloss": "尤其是、特别突出地", "caution": "书面加强版的「特に」。"},
    "やむをえず": {"reading": "やむをえず", "gloss": "万不得已、迫于无奈只好", "caution": "汉字写作「止むを得ず」。"},
    "うしろめたい": {"reading": "うしろめたい", "gloss": "心里发虚、问心有愧", "caution": "含怕被人知晓的愧怍感。"},
    "人並み": {"reading": "ひとなみ", "gloss": "常人水准、和普通人一样", "caution": "常用于比较平凡与自卑语境。"},
}

EN_LOGIC_CAUTIONS: dict[str, dict[str, str]] = {
    "insofar": {"gloss": "在…的范围/程度之内", "caution": "常与 as 连用，给出命题成立的精确条件边界。"},
    "notwithstanding": {"gloss": "尽管有…、即使面临…", "caution": "强让步介词（可前置也可后置），切勿把让步顺读成因果。"},
    "albeit": {"gloss": "虽然、尽管", "caution": "压缩式让步词，后面常跟决定实质成立范围的限定成分。"},
    "lest": {"gloss": "唯恐、以免、防止…", "caution": "自带否定目的（= so that ... not），切勿顺读成积极目的。"},
    "whereas": {"gloss": "然而、鉴于、反观…", "caution": "对比转折或法律/学术前提引导词，注意前后命题对立方向。"},
}

_LOCAL = threading.local()
_OVERRIDE_DIR: Path | None = None


def set_dicts_dir_override(path: Path | str | None) -> None:
    """测试可指定独立词典目录，传 None 恢复默认。"""
    global _OVERRIDE_DIR
    _OVERRIDE_DIR = Path(path) if path is not None else None
    reset_connections()


def reset_connections() -> None:
    conns = getattr(_LOCAL, "conns", None)
    if isinstance(conns, dict):
        for c in conns.values():
            try:
                c.close()
            except Exception:
                pass
        conns.clear()
    lookup_ja.cache_clear()
    lookup_en.cache_clear()
    lookup_zh.cache_clear()


def dicts_dir(settings: Settings | None = None) -> Path:
    if _OVERRIDE_DIR is not None:
        return _OVERRIDE_DIR
    env_dir = os.environ.get("HAKONIWA_READING_DICTS_DIR", "").strip()
    if env_dir:
        return Path(os.path.expanduser(env_dir))
    s = settings or get_settings()
    raw = str(getattr(s, "reading_dicts_dir", "") or "~/.hakoniwa/dicts")
    return Path(os.path.expanduser(raw))


def dict_db_path(settings: Settings | None = None) -> Path:
    return dicts_dir(settings) / DICT_DB_FILENAME


def _get_conn(settings: Settings | None = None) -> sqlite3.Connection | None:
    path = dict_db_path(settings)
    if not path.is_file():
        return None
    conns = getattr(_LOCAL, "conns", None)
    if conns is None:
        conns = {}
        _LOCAL.conns = conns
    key = str(path.resolve())
    conn = conns.get(key)
    if conn is not None:
        return conn
    try:
        conn = sqlite3.connect(f"file:{key}?mode=ro", uri=True, check_same_thread=False)
        conn.execute("PRAGMA query_only = ON")
        conn.row_factory = sqlite3.Row
        conns[key] = conn
        return conn
    except sqlite3.Error as exc:
        log.warning("打开离线词典失败 (%s): %s", key, exc)
        return None


atexit.register(reset_connections)


_JA_FREQ_DICT: dict[str, float] | None = None
_JA_FREQ_LOADED = False


def _ja_raw_zipf(word: str) -> float:
    global _JA_FREQ_DICT, _JA_FREQ_LOADED
    if not _JA_FREQ_LOADED:
        _JA_FREQ_LOADED = True
        if _get_frequency_dict is not None:
            try:
                _JA_FREQ_DICT = _get_frequency_dict("ja")
            except Exception:
                _JA_FREQ_DICT = None
    if not _JA_FREQ_DICT:
        return 0.0
    freq = _JA_FREQ_DICT.get(word)
    if not freq or freq <= 0:
        return 0.0
    return max(0.0, round(math.log10(freq) + 9.0, 2))


def word_zipf(word: str, lang: str) -> float:
    """返回真实语料 Zipf 词频（0.0~8.0，越高越常见；无词频库时返回 0.0）。"""
    w = (word or "").strip()
    if not w:
        return 0.0
    lg = (lang or "ja").strip().lower()
    if lg == "ja":
        # wordfreq 的 zipf_frequency("ja") 依赖 mecab；直接查预加载的日语词频表，零额外依赖且 <0.01ms
        z = _ja_raw_zipf(w)
        if z > 0:
            return z
    if _zipf_frequency is None:
        return 0.0
    if lg not in ("ja", "zh", "en"):
        lg = "en"
    try:
        return float(_zipf_frequency(w, lg))
    except Exception:
        return 0.0


def dict_status(settings: Settings | None = None) -> dict[str, Any]:
    path = dict_db_path(settings)
    conn = _get_conn(settings)
    if conn is None:
        return {
            "ready": False,
            "path": str(path),
            "ja_entries": 0,
            "en_entries": 0,
            "zh_entries": 0,
            "wordfreq_ready": _zipf_frequency is not None,
        }
    meta = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta")}
    return {
        "ready": True,
        "path": str(path),
        "size_mb": round(path.stat().st_size / (1024 * 1024), 1),
        "schema_version": int(meta.get("schema_version") or 1),
        "ja_entries": int(meta.get("ja_entries") or 0),
        "ja_contrast": int(meta.get("ja_contrast") or 0),
        "en_entries": int(meta.get("en_entries") or 0),
        "zh_entries": int(meta.get("zh_entries") or 0),
        "wordfreq_ready": _zipf_frequency is not None,
    }


def _short_pos_ja(pos_list: list[str]) -> str:
    if not pos_list:
        return ""
    joined = " ".join(pos_list).lower()
    if "adverb" in joined:
        return "副词"
    if "i-adjective" in joined or "keiyoushi" in joined:
        return "形容词"
    if "adjectival noun" in joined or "keiyodoshi" in joined:
        return "形容动词"
    if "verb" in joined and "noun" not in joined:
        return "动词"
    if "noun" in joined:
        return "名词"
    if "conjunction" in joined:
        return "接续词"
    if "expression" in joined:
        return "惯用表达"
    return pos_list[0][:16]


@lru_cache(maxsize=8192)
def lookup_ja(surface: str, lemma: str = "") -> dict[str, Any]:
    """查询日语词汇（Tomoshi JMdict 简体中文释义 + 中日辨析 + KANJIDIC2 + 词频）。"""
    surf = (surface or "").strip()
    lem = (lemma or "").strip() or surf
    caution_info = JA_FALSE_FRIEND_CAUTIONS.get(lem) or JA_FALSE_FRIEND_CAUTIONS.get(surf)
    zipf = max(word_zipf(lem, "ja"), word_zipf(surf, "ja"))
    conn = _get_conn()
    if conn is not None:
        candidates = [lem] if lem == surf else [lem, surf]
        row = None
        for cand in candidates:
            if not cand:
                continue
            row = conn.execute(
                """SELECT e.entry_id, e.headword, e.reading, e.is_common, e.freq_rank, e.jlpt,
                          e.pos, e.senses_zh, e.senses_en, e.sense_notes, e.variant_note, e.verb_pair_note,
                          c.cn_word, c.summary AS c_summary, c.note AS c_note, c.register AS c_reg,
                          c.collocation AS c_colloc, c.pitfall AS c_pitfall
                   FROM ja_forms f
                   JOIN ja_entries e ON e.entry_id = f.entry_id
                   LEFT JOIN ja_contrast c ON c.entry_id = e.entry_id
                   WHERE f.form = ?
                   ORDER BY e.is_common DESC, COALESCE(e.freq_rank, 999999) ASC, f.is_kana ASC
                   LIMIT 1""",
                (cand,),
            ).fetchone()
            if row is not None:
                break
        if row is not None:
            senses_zh = json.loads(row["senses_zh"] or "[]")
            senses_en = json.loads(row["senses_en"] or "[]")
            sense_notes = json.loads(row["sense_notes"] or "[]")
            pos_list = json.loads(row["pos"] or "[]")
            kanji_chars = [ch for ch in (row["headword"] or surf) if "\u4e00" <= ch <= "\u9fff"]
            kanji_breakdown: list[dict[str, Any]] = []
            seen_k: set[str] = set()
            for ch in kanji_chars[:4]:
                if ch in seen_k:
                    continue
                seen_k.add(ch)
                kr = conn.execute(
                    "SELECT literal, on_readings, kun_readings, gloss_zh FROM ja_kanji WHERE literal = ?",
                    (ch,),
                ).fetchone()
                if kr is not None:
                    kanji_breakdown.append({
                        "char": kr["literal"],
                        "on": json.loads(kr["on_readings"] or "[]")[:3],
                        "kun": json.loads(kr["kun_readings"] or "[]")[:3],
                        "gloss_zh": kr["gloss_zh"] or "",
                    })
            contrast_parts: list[str] = []
            if caution_info and caution_info.get("caution"):
                contrast_parts.append(caution_info["caution"])
            if row["c_note"]:
                reg = f"（{row['c_reg']}）" if row["c_reg"] else ""
                colloc = f" 例：{row['c_colloc']}" if row["c_colloc"] else ""
                contrast_parts.append(f"中日辨析{reg}：{row['c_note']}{colloc}")
            elif row["c_summary"]:
                contrast_parts.append(f"中日辨析：{row['c_summary']}")
            if row["c_pitfall"]:
                contrast_parts.append(f"常见误用：{row['c_pitfall']}")
            if row["variant_note"] and len(contrast_parts) < 2:
                contrast_parts.append(str(row["variant_note"])[:180])
            if row["verb_pair_note"] and len(contrast_parts) < 2:
                contrast_parts.append(str(row["verb_pair_note"])[:180])

            primary_gloss = senses_zh[0] if senses_zh else (senses_en[0] if senses_en else "")
            if caution_info and caution_info.get("gloss"):
                # 若辞书首义标明「不规范」或存在高危中日同形偏移，优先展示精准原义/语境主义，原辞书全义项保留在 senses_zh
                if (sense_notes and "不规范" in str(sense_notes[0])) or not primary_gloss:
                    primary_gloss = caution_info["gloss"]
            elif not primary_gloss and caution_info:
                primary_gloss = caution_info["gloss"]
            return {
                "found": True,
                "source": "tomoshi_jmdict",
                "entry_id": row["entry_id"],
                "headword": row["headword"] or lem,
                "reading": row["reading"] or (caution_info["reading"] if caution_info else ""),
                "pos": _short_pos_ja(pos_list),
                "gloss_zh": primary_gloss,
                "senses_zh": senses_zh[:5],
                "senses_en": senses_en[:3],
                "sense_notes": sense_notes[:3],
                "contrast_note": " ".join(contrast_parts)[:360],
                "is_false_friend": bool(caution_info),
                "is_common": bool(row["is_common"]),
                "freq_rank": int(row["freq_rank"]) if row["freq_rank"] is not None else None,
                "jlpt": str(row["jlpt"] or ""),
                "zipf": round(zipf, 2),
                "kanji_breakdown": kanji_breakdown,
            }

    if caution_info is not None:
        return {
            "found": True,
            "source": "builtin_caution",
            "entry_id": "",
            "headword": lem,
            "reading": caution_info["reading"],
            "pos": "",
            "gloss_zh": caution_info["gloss"],
            "senses_zh": [caution_info["gloss"]],
            "senses_en": [],
            "sense_notes": [],
            "contrast_note": caution_info["caution"],
            "is_false_friend": True,
            "is_common": False,
            "freq_rank": None,
            "jlpt": "",
            "zipf": round(zipf, 2),
            "kanji_breakdown": [],
        }

    return {
        "found": False,
        "source": "none",
        "entry_id": "",
        "headword": lem,
        "reading": "",
        "pos": "",
        "gloss_zh": "",
        "senses_zh": [],
        "senses_en": [],
        "sense_notes": [],
        "contrast_note": "",
        "is_false_friend": False,
        "is_common": zipf >= 4.7,
        "freq_rank": None,
        "jlpt": "",
        "zipf": round(zipf, 2),
        "kanji_breakdown": [],
    }


@lru_cache(maxsize=8192)
def lookup_en(surface: str, lemma: str = "") -> dict[str, Any]:
    """查询英语词汇（ECDICT 音标/中英释义/柯林斯/牛津/BNC/FRQ + wordfreq）。"""
    surf = (surface or "").strip()
    lem = (lemma or "").strip() or surf.lower()
    low_surf = surf.lower()
    low_lem = lem.lower()
    caution_info = EN_LOGIC_CAUTIONS.get(low_lem) or EN_LOGIC_CAUTIONS.get(low_surf)
    zipf = max(word_zipf(low_lem, "en"), word_zipf(low_surf, "en"))
    conn = _get_conn()
    if conn is not None:
        row = None
        for cand in dict.fromkeys([low_surf, low_lem]):
            if not cand:
                continue
            row = conn.execute(
                """SELECT word, display_word, phonetic, gloss_zh, definition_en, pos,
                          collins, oxford, tag, bnc, frq, exchange
                   FROM en_entries WHERE word = ? LIMIT 1""",
                (cand,),
            ).fetchone()
            if row is not None:
                break
        if row is not None:
            raw_zh = str(row["gloss_zh"] or "").strip()
            senses_zh = [ln.strip() for ln in raw_zh.splitlines() if ln.strip()][:5]
            raw_en = str(row["definition_en"] or "").strip()
            senses_en = [ln.strip() for ln in raw_en.splitlines() if ln.strip()][:3]
            primary_zh = "；".join(senses_zh[:2]) if senses_zh else ""
            if not primary_zh and caution_info:
                primary_zh = caution_info["gloss"]
            tags = str(row["tag"] or "").split()
            return {
                "found": True,
                "source": "ecdict",
                "word": row["display_word"] or row["word"],
                "lemma": low_lem,
                "phonetic": str(row["phonetic"] or ""),
                "gloss_zh": primary_zh,
                "senses_zh": senses_zh,
                "senses_en": senses_en,
                "pos": str(row["pos"] or ""),
                "collins": int(row["collins"] or 0),
                "oxford": bool(row["oxford"]),
                "tags": tags,
                "bnc": int(row["bnc"] or 0),
                "frq": int(row["frq"] or 0),
                "exchange": str(row["exchange"] or ""),
                "contrast_note": caution_info["caution"] if caution_info else "",
                "is_academic_or_rare": bool(
                    (zipf > 0 and zipf < 4.1)
                    or "gre" in tags
                    or "toefl" in tags
                    or (int(row["bnc"] or 0) > 8000)
                ),
                "zipf": round(zipf, 2),
            }

    if caution_info is not None:
        return {
            "found": True,
            "source": "builtin_caution",
            "word": surf,
            "lemma": low_lem,
            "phonetic": "",
            "gloss_zh": caution_info["gloss"],
            "senses_zh": [caution_info["gloss"]],
            "senses_en": [],
            "pos": "",
            "collins": 0,
            "oxford": False,
            "tags": [],
            "bnc": 0,
            "frq": 0,
            "exchange": "",
            "contrast_note": caution_info["caution"],
            "is_academic_or_rare": True,
            "zipf": round(zipf, 2),
        }

    return {
        "found": False,
        "source": "none",
        "word": surf,
        "lemma": low_lem,
        "phonetic": "",
        "gloss_zh": "",
        "senses_zh": [],
        "senses_en": [],
        "pos": "",
        "collins": 0,
        "oxford": False,
        "tags": [],
        "bnc": 0,
        "frq": 0,
        "exchange": "",
        "contrast_note": "",
        "is_academic_or_rare": 0 < zipf < 4.1,
        "zipf": round(zipf, 2),
    }


@lru_cache(maxsize=8192)
def lookup_zh(surface: str) -> dict[str, Any]:
    """查询中文词条（CC-CEDICT 简繁拼音与释义 + wordfreq）。"""
    surf = (surface or "").strip()
    zipf = word_zipf(surf, "zh")
    conn = _get_conn()
    if conn is not None and surf:
        row = conn.execute(
            "SELECT headword, traditional, pinyin, gloss FROM zh_entries WHERE headword = ? OR traditional = ? LIMIT 1",
            (surf, surf),
        ).fetchone()
        if row is not None:
            glosses = [g.strip() for g in str(row["gloss"] or "").split("/") if g.strip()][:5]
            return {
                "found": True,
                "source": "cc_cedict",
                "headword": row["headword"],
                "traditional": row["traditional"],
                "pinyin": row["pinyin"],
                "gloss": "；".join(glosses[:3]),
                "senses": glosses,
                "zipf": round(zipf, 2),
            }
    return {
        "found": False,
        "source": "none",
        "headword": surf,
        "traditional": surf,
        "pinyin": "",
        "gloss": "",
        "senses": [],
        "zipf": round(zipf, 2),
    }
