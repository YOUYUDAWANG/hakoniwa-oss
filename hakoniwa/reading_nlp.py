"""箱庭跨语言确定性阅读理解与句法误读检测引擎（v2，2026-12-08 重构）。

设计原则：
1. 真实离线词典 + 真实语料词频优先：接入 `reading_dict`（Tomoshi JMdict 简体中文 217k + KANJIDIC2 +
   9.9k 中日辨析 + ECDICT 250k + CC-CEDICT 125k + `wordfreq` Zipf 词频）与 `SudachiPy (core)`；
2. 全章 100% 覆盖、精准段落偏移锚定：绝不再截断前 300 词或前 160 句；每条词条与误读线索都带精确
   `(p_idx, offset)`，支持全章所有页的精准匹配与分层抽样；
3. 零单书硬编码、零误匹配：去掉所有针对特定书籍的硬编码提示语，概念匹配采用词边界/复合词核验
   （杜绝「空」匹配「空気」、「影」匹配「影響」）；
4. 零崩溃降级：精简测试环境缺少词典文件或 core 字典时自动降级到 small/正则/内置警戒表。
"""

from __future__ import annotations

import re
from typing import Any

import jieba

from . import reading_dict

try:
    import lemminflect as _lemminflect
except ImportError:  # pragma: no cover
    _lemminflect = None

try:
    from sudachipy import Dictionary as _SudachiDictionary
    from sudachipy import SplitMode as _SudachiSplitMode
except ImportError:  # pragma: no cover
    _SudachiDictionary = None
    _SudachiSplitMode = None

_SUDACHI_TOKENIZER: Any = None
_SUDACHI_DICT_KIND = "none"
_SUDACHI_PROBED = False


def _get_sudachi() -> Any:
    global _SUDACHI_TOKENIZER, _SUDACHI_DICT_KIND, _SUDACHI_PROBED
    if not _SUDACHI_PROBED:
        _SUDACHI_PROBED = True
        if _SudachiDictionary is not None:
            for kind in ("core", "small"):
                try:
                    _SUDACHI_TOKENIZER = _SudachiDictionary(dict=kind).tokenizer()
                    _SUDACHI_DICT_KIND = kind
                    break
                except Exception:
                    continue
    return _SUDACHI_TOKENIZER


def sudachi_dict_kind() -> str:
    _get_sudachi()
    return _SUDACHI_DICT_KIND


def kata_to_hira(text: str) -> str:
    out: list[str] = []
    for ch in text or "":
        code = ord(ch)
        if 0x30A1 <= code <= 0x30F6:
            out.append(chr(code - 0x60))
        else:
            out.append(ch)
    return "".join(out)


def has_kanji(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in (text or ""))


def is_kanji_compound(text: str) -> bool:
    t = (text or "").strip()
    return len(t) >= 2 and all("\u4e00" <= ch <= "\u9fff" or ch == "々" for ch in t)


# 兼容对外暴露的名称（由 reading_dict 的通用中日同形异义警戒表提供）
JA_SEMANTIC_DRIFT = reading_dict.JA_FALSE_FRIEND_CAUTIONS
JA_CURATED_LEXICON = reading_dict.JA_FALSE_FRIEND_CAUTIONS

# 跨语言共享思想与学科概念注册表（强词边界匹配，避免单字误命中）
# exact_aliases: 必须词边界/多字精确命中；context_aliases: 仅当段内同时出现语境共现词才触发
CONCEPT_ALIASES: dict[str, dict[str, Any]] = {
    "kant_epistemology": {
        "label": "康德先验认识论与物自体",
        "aliases": ("先验", "先験", "先验认识", "物自体", "自在之物", "ding an sich", "a priori", "transcendental"),
    },
    "plato_forms": {
        "label": "柏拉图理念论",
        "aliases": ("理念论", "理念論", "イデア論", "theory of forms", "platonic form"),
    },
    "nietzsche_transvaluation": {
        "label": "尼采价值重估与超人",
        "aliases": ("价值重估", "価値転換", "価値の転換", "übermensch", "ubermensch", "transvaluation"),
    },
    "sartre_existentialism": {
        "label": "萨特存在先于本质",
        "aliases": ("存在先于本质", "実存は本質に先立つ", "existence precedes essence"),
    },
    "marx_alienation": {
        "label": "异化 / 疎外",
        "aliases": ("异化", "異化", "疎外", "alienation", "estrangement"),
    },
    "unreliable_narrator": {
        "label": "不可靠叙述者",
        "aliases": ("不可靠叙述", "信頼できない語り手", "unreliable narrator"),
    },
    "buddhist_emptiness_dependent_origination": {
        "label": "佛学「空 · 无我 · 缘起」边界",
        "aliases": ("缘起", "縁起", "性空", "缘起性空", "無我", "无我", "無自性", "dependent origination", "sunyata"),
    },
    "zen_thought": {
        "label": "禅宗思想",
        "aliases": ("禅宗", "公案", "禅堂", "禅師", "臨済", "曹洞", "zen buddhism", "koan"),
    },
    "nihilism_vs_pessimism": {
        "label": "虚无主义 vs 悲观主义",
        "aliases": ("虚无主义", "虚無主義", "ニヒリズム", "nihilism", "悲观主义", "厭世主義", "pessimism"),
    },
    "freud_structural_model": {
        "label": "弗洛伊德精神分析结构",
        "aliases": ("本我", "超我", "精神分析", "超自我", "psychoanalysis", "superego"),
    },
    "jung_shadow": {
        "label": "荣格心理阴影与集体无意识",
        "aliases": ("集体无意识", "集合的無意識", "shadow archetype", "collective unconscious"),
    },
    "aesthetic_distance": {
        "label": "审美距离与陌生化",
        "aliases": ("审美距离", "陌生化", "美的距離", "審美的距離", "aesthetic distance", "defamiliarization"),
    },
    "japan_pre_postwar_structure": {
        "label": "日本战前战后历史与精神结构",
        "aliases": ("战前战后", "戦前戦後", "敗戦後", "战后精神", "postwar japan"),
    },
    "meiji_restoration": {
        "label": "明治维新",
        "aliases": ("明治维新", "明治維新", "meiji restoration"),
    },
    "stream_of_consciousness": {
        "label": "意识流",
        "aliases": ("意识流", "意識の流れ", "stream of consciousness"),
    },
}

ZH_CONCEPT_LEXICON: dict[str, dict[str, str]] = {
    "先验": {"gloss": "康德意义上先于经验并使经验成为可能的认识条件（a priori）", "caution": "须区分「先验（构成经验的条件）」与「超验（越出经验界限之外）」。"},
    "超验": {"gloss": "超出一切可能经验界限的对象（transcendent）", "caution": "与「先验（transcendental / a priori）」词义严格不同。"},
    "物自体": {"gloss": "独立于感性直观形式而存在的自在之物（Ding an sich）", "caution": "在康德体系中只可思议而不可作为经验现象认识。"},
    "缘起": {"gloss": "一切法皆依因缘条件聚合而生灭，无独立孤存之自性", "caution": "因依赖条件生起，故不同于断灭虚无主义。"},
    "性空": {"gloss": "自性本空（无固定不变实体自性），并非空无一物", "caution": "指无独立自性，不是否定现象世界与伦理行动。"},
    "异化": {"gloss": "主体创造物反过来成为独立并支配主体的外在力量", "caution": "哲学史中注意与艺术技巧层面的「陌生化」区分。"},
    "陌生化": {"gloss": "打破习惯化感知、使熟悉之物重新显现异样感的文学戏剧手法", "caution": "俄国形式主义与布莱希特体系术语，与社会哲学异化分属不同脉络。"},
    "不可靠叙述": {"gloss": "叙述者的视角局限、记忆偏差或审美美化使字面陈述偏离文本真实", "caution": "需区分叙述人物声称的理由与文本反证线索。"},
}


# ---------- 句子切分与偏移辅助 ----------

_JA_SENT_RE = re.compile(r"[^。！？!?…\n]+(?:[。！？!?…]+|$)")
_ZH_SENT_RE = re.compile(r"[^。！？；;!?\n]+(?:[。！？；;!?]+|$)")
_EN_SENT_RE = re.compile(r"[^.!?\n]+(?:[.!?]+|$)")


def split_sentences_with_offsets(text: str, lang: str) -> list[tuple[int, str]]:
    pat = _JA_SENT_RE if lang == "ja" else (_ZH_SENT_RE if lang == "zh" else _EN_SENT_RE)
    out: list[tuple[int, str]] = []
    for m in pat.finditer(text or ""):
        seg = m.group(0).strip()
        if seg:
            lead = len(m.group(0)) - len(m.group(0).lstrip())
            out.append((m.start() + lead, seg))
    if not out and text and text.strip():
        out.append((0, text.strip()))
    return out


def split_sentences(text: str, lang: str) -> list[str]:
    return [s for _, s in split_sentences_with_offsets(text, lang)]


def _match_concepts_in_text(text: str, lang: str) -> list[tuple[str, str, str]]:
    """严格词边界概念匹配：英文要求单词边界，中日文仅匹配多字明确术语，不误伤普通单字。"""
    hits: list[tuple[str, str, str]] = []
    low = text.lower()
    for ckey, cinfo in CONCEPT_ALIASES.items():
        for alias in cinfo["aliases"]:
            al = alias.lower()
            if al.isascii():
                if re.search(rf"\b{re.escape(al)}\b", low):
                    hits.append((ckey, cinfo["label"], alias))
                    break
            else:
                if len(alias) >= 2 and alias in text:
                    hits.append((ckey, cinfo["label"], alias))
                    break
    return hits


# ---------- 日语通用句法误读检测器（无单书硬编码） ----------

_JA_DOUBLE_NEG_RE = re.compile(
    r"ということにほかならない|にほかならない|ないわけにはいかない|ざるをえない|ざるを得ない|ないではいられない|なくはない|ないことはない"
)
_JA_GENITIVE_FALLBACK_RE = re.compile(
    r"([一-龥ぁ-んァ-ヶ]{1,8}(?:者|師|家|父|母|敵)|彼|私|彼女|父|母|老師|支配者|権力者|強者|弱者|人間)の"
    r"([一-龥ぁ-ん]{0,4}(?:媚び|批判|崇拝|蔑み|恐れ|裁き|誤解|愛|憎悪|期待|嘲笑|支配|抑圧|拒絶|賞賛))"
)
_JA_VOICE_BENEF_RE = re.compile(r"させられ|てくれ|てもら|ていただ|られ[たるて]")
_JA_ACTION_NOUNS = frozenset({
    "媚びる", "媚び", "批判", "崇拝", "蔑み", "恐れ", "裁き", "誤解",
    "愛", "憎悪", "期待", "嘲笑", "支配", "抑圧", "拒絶", "賞賛", "軽蔑", "信頼",
})


def _detect_ja_syntax_traps(sentence: str, tokens: list[dict[str, Any]]) -> list[dict[str, Any]]:
    traps: list[dict[str, Any]] = []
    if m := _JA_DOUBLE_NEG_RE.search(sentence):
        phrase = m.group(0)
        if "にほかならない" in phrase:
            explain = "「〜にほかならない」是强断言等价结构（＝说到底正是…、无非就是…）。若前半句刚否定某个表层原因，后半句通过双重否定把真正原因锁死在肯定结论上，阅读时注意核对正反逻辑。"
            short = "双重否定强断言：＝「无非正是…」"
        elif "なくはない" in phrase or "ないことはない" in phrase:
            explain = "「〜なくはない / 〜ないことはない」是委婉的部分肯定（倒也并非完全不…），带保留语气，不可读成彻底否定。"
            short = "委婉双重否定：并非全无"
        else:
            explain = f"「{phrase}」以双重否定表不得已或必然义务（不能不…、只好…），最终落脚为肯定动作。"
            short = f"必然双重否定：「{phrase}」"
        traps.append({
            "pattern_key": "ja.double_neg_equivalence",
            "label": "双重否定与逻辑反转",
            "anchor": phrase,
            "rel_offset": m.start(),
            "short": short,
            "explain": explain,
        })

    # 基于 SudachiPy 词性检出「主体 + の + 动作/态度名词」施受方向歧义
    genitive_hit = ""
    genitive_rel = -1
    for idx in range(len(tokens) - 2):
        t0, t1, t2 = tokens[idx], tokens[idx + 1], tokens[idx + 2]
        if t1["surface"] != "の":
            continue
        is_actor = t0.get("pos0") in ("名詞", "代名詞", "接尾辞") and not t0["surface"].isdigit()
        actor_surf = t0["surface"]
        if t0.get("pos0") == "接尾辞" and idx > 0 and tokens[idx - 1].get("pos0") == "名詞":
            actor_surf = tokens[idx - 1]["surface"] + t0["surface"]
        is_action_target = (t2.get("pos0") == "動詞" and len(t2["surface"]) >= 2) or (
            t2["lemma"] in _JA_ACTION_NOUNS or t2["surface"] in _JA_ACTION_NOUNS
        )
        if is_actor and is_action_target and (
            actor_surf.endswith(("者", "師", "家", "父", "母", "私", "彼", "彼女", "敵", "友", "人"))
            or t2["lemma"] in _JA_ACTION_NOUNS
        ):
            genitive_hit = f"{actor_surf}の{t2['surface']}"
            genitive_rel = sentence.find(genitive_hit)
            break
    if not genitive_hit:
        if gm := _JA_GENITIVE_FALLBACK_RE.search(sentence):
            genitive_hit = gm.group(0)
            genitive_rel = gm.start()
    if genitive_hit:
        traps.append({
            "pattern_key": "ja.genitive_agent_patient",
            "label": "N1のN2 领属施事/受事方向歧义",
            "anchor": genitive_hit,
            "rel_offset": max(0, genitive_rel),
            "short": f"警惕「{genitive_hit}」施受方向",
            "explain": (
                f"「{genitive_hit}」里的格助词「の」既可能表施事（前者主动做出的态度/动作），"
                "也可能表受事对象（指向前者做出的态度/动作）。请结合本句主语与上下文确认谁是动作发出者。"
            ),
        })

    # 长定语多重连体修饰：拆出实际话题段与句末谓语段（避免机械截断）
    wa_idx = sentence.find("は")
    if len(sentence) >= 40 and ("という" in sentence or (wa_idx >= 8 and ("のせい" in sentence or "こと" in sentence)) or sentence.count("、") >= 3):
        topic_head = sentence[: min(wa_idx + 1, 20)] if 1 <= wa_idx <= 24 else ""
        # 找最后一个逗号后的收束谓语
        last_comma = sentence.rfind("、")
        pred_tail = sentence[last_comma + 1 :] if 0 < last_comma < len(sentence) - 4 else sentence[-22:]
        anchor_m = re.search(r"[一-龥ぁ-んァ-ヶ]{2,12}(?:こと|もの|せい|わけ|理由|瞬間|構造)", sentence)
        anchor = anchor_m.group(0) if anchor_m else (topic_head or pred_tail[:12])
        rel = anchor_m.start() if anchor_m else (0 if topic_head else max(0, len(sentence) - len(pred_tail)))
        if topic_head:
            explain = f"长句含多层修饰：先抓话题「{topic_head}」，跳过中间连体修饰从句，直接对接句末收束谓语「{pred_tail}」。"
        else:
            explain = f"长句含多层连体修饰：注意先看核心收束谓语「{pred_tail}」，再回溯前面修饰成分的归属对象。"
        traps.append({
            "pattern_key": "ja.multilayer_modifier",
            "label": "多重连体修饰与主谓对齐",
            "anchor": anchor,
            "rel_offset": max(0, rel),
            "short": "长连体修饰：先对齐话题与句末谓语",
            "explain": explain,
        })

    if not traps and (vm := _JA_VOICE_BENEF_RE.search(sentence)) and len(sentence) >= 28:
        traps.append({
            "pattern_key": "ja.voice_benefactive",
            "label": "被动/使役/授受视角转换",
            "anchor": vm.group(0),
            "rel_offset": vm.start(),
            "short": "注意态与授受视角主体",
            "explain": f"句内出现「{vm.group(0)}」，注意动作发起者、承受者与说话人立场是否发生对调。",
        })
    return traps


def _is_ja_reading_common(dict_info: dict[str, Any], surf: str, zipf: float) -> bool:
    """判断一个日语汉字词的读音是否属于日常熟词（文库本级克制：过滤 N5/N4/N3 与常见高频汉音词，只留真难读/文学/训读词）。"""
    if dict_info.get("is_false_friend"):
        return False
    jlpt = str(dict_info.get("jlpt") or "").upper()
    if jlpt in ("N5", "N4", "N3"):
        return True
    rank = dict_info.get("freq_rank")
    if rank is not None and int(rank) <= 4500 and zipf >= 3.85:
        return True
    return zipf >= 3.90


# ---------- 日语 / 英语 / 中文 全章确定性分析 ----------

def analyze_japanese_chapter(text_paragraphs: list[dict[str, Any]]) -> dict[str, Any]:
    tokenizer = _get_sudachi()
    token_index: dict[tuple[str, str], dict[str, Any]] = {}
    misread_cues: list[dict[str, Any]] = []
    sentences_out: list[dict[str, Any]] = []
    concepts_found: list[dict[str, Any]] = []
    seen_concepts: set[str] = set()

    for p in text_paragraphs:
        p_idx = int(p.get("p_idx", 0))
        ptext = str(p.get("text") or "")
        if not ptext:
            continue
        pub_rubies = set(p.get("ruby_surfaces") or [])

        para_tokens: list[dict[str, Any]] = []
        if tokenizer is not None:
            try:
                ms = tokenizer.tokenize(ptext, _SudachiSplitMode.C)
                cursor = 0
                for m in ms:
                    surf = m.surface()
                    lemma = m.dictionary_form()
                    pos = m.part_of_speech()
                    pos0 = pos[0] if pos else ""
                    pos1 = pos[1] if len(pos) > 1 else ""
                    hira = kata_to_hira(m.reading_form())
                    pos_at = ptext.find(surf, cursor)
                    if pos_at >= 0:
                        cursor = pos_at + len(surf)
                    para_tokens.append({
                        "surface": surf,
                        "lemma": lemma,
                        "reading": hira,
                        "pos0": pos0,
                        "pos1": pos1,
                        "offset": max(0, pos_at),
                    })
            except Exception:
                para_tokens = []

        seen_in_para_drift: set[str] = set()
        for tok in para_tokens:
            surf = tok["surface"]
            lemma = tok["lemma"]
            pos0 = tok["pos0"]
            if pos0 in ("補助記号", "助詞", "助動詞", "空白", "記号"):
                continue
            if tok.get("pos1") == "数詞":
                continue
            has_k = has_kanji(surf)
            # 保留：含汉字实词、或长度 >= 2 的假名实词/副词/形容词/动词、或高危同形词
            is_interesting = bool(
                has_k
                or (len(surf) >= 2 and pos0 in ("副詞", "形容詞", "形状詞", "動詞", "名詞"))
                or lemma in JA_SEMANTIC_DRIFT
                or surf in JA_SEMANTIC_DRIFT
            )
            if not is_interesting:
                continue

            has_pub_ruby = surf in pub_rubies or any(surf in r or r in surf for r in pub_rubies)
            key = (lemma, surf)
            existing = token_index.get(key)
            if existing is None:
                dinfo = reading_dict.lookup_ja(surf, lemma)
                reading = tok["reading"] if (tok["reading"] and tok["reading"] != surf and not has_kanji(tok["reading"])) else (dinfo.get("reading") or tok["reading"])
                if not reading or reading == "*":
                    reading = dinfo.get("reading") or ""
                is_drift = bool(dinfo.get("is_false_friend"))
                zipf = float(dinfo.get("zipf") or 0.0)
                kanji_transparent = is_kanji_compound(surf) and not is_drift
                reading_common = _is_ja_reading_common(dinfo, surf, zipf)
                existing = {
                    "lang": "ja",
                    "p_idx": p_idx,
                    "offset": tok["offset"],
                    "surface": surf,
                    "lemma": lemma,
                    "reading": reading,
                    "pos": dinfo.get("pos") or pos0,
                    "has_kanji": has_k,
                    "has_publisher_ruby": has_pub_ruby,
                    "kanji_transparent": kanji_transparent,
                    "reading_common": reading_common,
                    "semantic_drift": is_drift,
                    "gloss": dinfo.get("gloss_zh") or "",
                    "senses": dinfo.get("senses_zh") or [],
                    "caution": dinfo.get("contrast_note") or "",
                    "jlpt": dinfo.get("jlpt") or "",
                    "freq_rank": dinfo.get("freq_rank"),
                    "zipf": zipf,
                    "kanji_breakdown": dinfo.get("kanji_breakdown") or [],
                    "occurrences": [[p_idx, tok["offset"], 1 if has_pub_ruby else 0]],
                }
                token_index[key] = existing
            else:
                if len(existing["occurrences"]) < 24:
                    existing["occurrences"].append([p_idx, tok["offset"], 1 if has_pub_ruby else 0])
                if has_pub_ruby:
                    existing["has_publisher_ruby"] = True

            if existing["semantic_drift"] and surf not in seen_in_para_drift:
                seen_in_para_drift.add(surf)
                misread_cues.append({
                    "kind": "semantic_drift",
                    "p_idx": p_idx,
                    "offset": tok["offset"],
                    "surface": surf,
                    "lemma": lemma,
                    "reading": existing["reading"],
                    "pattern_key": f"ja.drift.{lemma}",
                    "short": f"中日异义「{surf}」≠ 中文字面",
                    "explain": existing["caution"] or existing["gloss"],
                    "gloss": existing["gloss"],
                })

        # 兜底：若 Sudachi 把高危复合词切开，或极精简无 Sudachi 环境，仍检出高危同形词
        for word, info in JA_SEMANTIC_DRIFT.items():
            pos_at = ptext.find(word)
            if pos_at < 0:
                continue
            key = (word, word)
            has_pub_ruby = word in pub_rubies or any(word in r or r in word for r in pub_rubies)
            if key not in token_index:
                dinfo = reading_dict.lookup_ja(word, word)
                token_index[key] = {
                    "lang": "ja",
                    "p_idx": p_idx,
                    "offset": pos_at,
                    "surface": word,
                    "lemma": word,
                    "reading": dinfo.get("reading") or info["reading"],
                    "pos": dinfo.get("pos") or "词汇",
                    "has_kanji": has_kanji(word),
                    "has_publisher_ruby": has_pub_ruby,
                    "kanji_transparent": False,
                    "reading_common": False,
                    "semantic_drift": True,
                    "gloss": dinfo.get("gloss_zh") or info["gloss"],
                    "senses": dinfo.get("senses_zh") or [info["gloss"]],
                    "caution": dinfo.get("contrast_note") or info["caution"],
                    "jlpt": dinfo.get("jlpt") or "",
                    "freq_rank": dinfo.get("freq_rank"),
                    "zipf": float(dinfo.get("zipf") or 0.0),
                    "kanji_breakdown": dinfo.get("kanji_breakdown") or [],
                    "occurrences": [[p_idx, pos_at, 1 if has_pub_ruby else 0]],
                }
            if word not in seen_in_para_drift:
                seen_in_para_drift.add(word)
                misread_cues.append({
                    "kind": "semantic_drift",
                    "p_idx": p_idx,
                    "offset": pos_at,
                    "surface": word,
                    "lemma": word,
                    "reading": info["reading"],
                    "pattern_key": f"ja.drift.{word}",
                    "short": f"中日异义「{word}」≠ 中文字面",
                    "explain": info["caution"],
                    "gloss": info["gloss"],
                })

        # 全段分句与句法误读检测
        for s_idx, (s_off, sent) in enumerate(split_sentences_with_offsets(ptext, "ja")):
            s_end = s_off + len(sent)
            sent_tokens = [t for t in para_tokens if s_off <= t["offset"] < s_end]
            traps = _detect_ja_syntax_traps(sent, sent_tokens)
            concept_in_sent = bool(_match_concepts_in_text(sent, "ja"))
            worthy = bool(traps) or len(sent) >= 58 or concept_in_sent
            sentences_out.append({
                "p_idx": p_idx,
                "s_idx": s_idx,
                "offset": s_off,
                "text": sent,
                "traps": traps,
                "worthy": worthy,
            })
            for tr in traps:
                misread_cues.append({
                    "kind": "syntax_trap",
                    "p_idx": p_idx,
                    "offset": s_off + int(tr.get("rel_offset") or 0),
                    "surface": tr["anchor"],
                    "sentence": sent,
                    "pattern_key": tr["pattern_key"],
                    "short": tr["short"],
                    "explain": tr["explain"],
                })

        for ckey, label, alias in _match_concepts_in_text(ptext, "ja"):
            if ckey not in seen_concepts:
                seen_concepts.add(ckey)
                concepts_found.append({"concept_key": ckey, "label": label, "surface": alias, "p_idx": p_idx})

    return {
        "lang": "ja",
        "dict_ready": reading_dict.dict_status()["ready"],
        "tokens": list(token_index.values()),
        "misread_cues": misread_cues,
        "sentences": sentences_out,
        "concepts": concepts_found,
    }


def _lemmatize_en(word: str) -> str:
    low = word.lower()
    if _lemminflect is not None:
        try:
            lemmas = _lemminflect.getAllLemmas(low)
            for tag in ("VERB", "NOUN", "ADJ", "ADV"):
                if tag in lemmas and lemmas[tag]:
                    return str(lemmas[tag][0]).lower()
        except Exception:
            pass
    if len(low) > 4 and low.endswith("ies"):
        return low[:-3] + "y"
    if len(low) > 4 and low.endswith("ing"):
        return low[:-3]
    if len(low) > 3 and low.endswith("ed"):
        return low[:-2]
    return low


_EN_INVERSION_RE = re.compile(
    r"\b(?:Had\s+it\s+not\s+been\s+for|Were\s+it\s+not\s+for|Not\s+only\s+(?:does|did|is|are|can|will|has|have)|Seldom\s+(?:have|has|do|did)|Never\s+(?:have|has|did)|Little\s+(?:did|do|does))\b"
)
_EN_CONNECTOR_RE = re.compile(
    r"\b(?:insofar\s+as|notwithstanding|albeit|lest|vis-à-vis|whereas|prior\s+to|inasmuch\s+as|heretofore|thereby)\b",
    re.I,
)
_EN_STOPWORDS = frozenset({
    "the", "and", "for", "that", "with", "this", "from", "are", "was", "were", "been",
    "have", "has", "had", "not", "but", "they", "their", "them", "his", "her", "she",
    "you", "your", "our", "its", "can", "will", "would", "could", "should", "may",
    "into", "onto", "upon", "over", "under", "about", "more", "most", "some", "such",
    "than", "then", "when", "where", "which", "while", "what", "who", "whom", "there",
    "these", "those", "also", "very", "just", "only", "even", "here", "much", "many",
})


def analyze_english_chapter(text_paragraphs: list[dict[str, Any]]) -> dict[str, Any]:
    token_index: dict[tuple[str, str], dict[str, Any]] = {}
    misread_cues: list[dict[str, Any]] = []
    sentences_out: list[dict[str, Any]] = []
    concepts_found: list[dict[str, Any]] = []
    seen_concepts: set[str] = set()

    for p in text_paragraphs:
        p_idx = int(p.get("p_idx", 0))
        ptext = str(p.get("text") or "")
        if not ptext:
            continue

        for m in re.finditer(r"\b[A-Za-z][A-Za-z\-']{2,}\b", ptext):
            surf = m.group(0).strip("'-")
            low = surf.lower()
            if len(low) < 3 or low in _EN_STOPWORDS:
                continue
            lemma = _lemmatize_en(low)
            key = (lemma, low)
            existing = token_index.get(key)
            if existing is None:
                dinfo = reading_dict.lookup_en(surf, lemma)
                zipf = float(dinfo.get("zipf") or 0.0)
                is_logic = lemma in reading_dict.EN_LOGIC_CAUTIONS or low in reading_dict.EN_LOGIC_CAUTIONS
                # 全章纳入真实查到的非极高频基础词，或含特殊逻辑警戒的词
                if not dinfo["found"] and not is_logic and (zipf == 0 or zipf >= 4.4):
                    continue
                if zipf >= 5.2 and not is_logic:
                    continue
                is_domain = bool(dinfo.get("is_academic_or_rare")) and not is_logic
                existing = {
                    "lang": "en",
                    "p_idx": p_idx,
                    "offset": m.start(),
                    "surface": surf,
                    "lemma": lemma,
                    "reading": dinfo.get("phonetic") or "",
                    "pos": dinfo.get("pos") or ("TERM" if is_domain else "LEX"),
                    "has_kanji": False,
                    "has_publisher_ruby": False,
                    "kanji_transparent": False,
                    "reading_common": zipf >= 4.7,
                    "semantic_drift": is_logic,
                    "domain_term": is_domain,
                    "gloss": dinfo.get("gloss_zh") or "",
                    "senses": dinfo.get("senses_zh") or [],
                    "senses_en": dinfo.get("senses_en") or [],
                    "caution": dinfo.get("contrast_note") or "",
                    "tags": dinfo.get("tags") or [],
                    "collins": dinfo.get("collins") or 0,
                    "zipf": zipf,
                    "occurrences": [[p_idx, m.start(), 0]],
                }
                token_index[key] = existing
                if is_logic:
                    misread_cues.append({
                        "kind": "logic_connector",
                        "p_idx": p_idx,
                        "offset": m.start(),
                        "surface": surf,
                        "pattern_key": "en.connector_inversion",
                        "short": f"逻辑界定/反折词「{surf}」",
                        "explain": existing["caution"] or existing["gloss"],
                        "gloss": existing["gloss"],
                    })
            else:
                if len(existing["occurrences"]) < 24:
                    existing["occurrences"].append([p_idx, m.start(), 0])

        for s_idx, (s_off, sent) in enumerate(split_sentences_with_offsets(ptext, "en")):
            traps: list[dict[str, Any]] = []
            if inv := _EN_INVERSION_RE.search(sent):
                traps.append({
                    "pattern_key": "en.counterfactual_inversion",
                    "label": "倒装条件/强调句式",
                    "anchor": inv.group(0),
                    "rel_offset": inv.start(),
                    "short": f"倒装句式「{inv.group(0)}」",
                    "explain": "省略 if 或否定副词前置导致的倒装结构（非普通疑问句），注意主句与条件边界。",
                })
            if conn_m := _EN_CONNECTOR_RE.search(sent):
                traps.append({
                    "pattern_key": "en.long_clause_connector",
                    "label": "学术逻辑限定连词",
                    "anchor": conn_m.group(0),
                    "rel_offset": conn_m.start(),
                    "short": f"逻辑限定「{conn_m.group(0)}」",
                    "explain": "高密度限定/让步连词，注意分辨主句核心断言与限定成立的条件边界。",
                })
            worthy = bool(traps) or len(sent.split()) >= 28 or bool(_match_concepts_in_text(sent, "en"))
            sentences_out.append({
                "p_idx": p_idx,
                "s_idx": s_idx,
                "offset": s_off,
                "text": sent,
                "traps": traps,
                "worthy": worthy,
            })
            for tr in traps:
                misread_cues.append({
                    "kind": "syntax_trap",
                    "p_idx": p_idx,
                    "offset": s_off + int(tr.get("rel_offset") or 0),
                    "surface": tr["anchor"],
                    "sentence": sent,
                    "pattern_key": tr["pattern_key"],
                    "short": tr["short"],
                    "explain": tr["explain"],
                })

        for ckey, label, alias in _match_concepts_in_text(ptext, "en"):
            if ckey not in seen_concepts:
                seen_concepts.add(ckey)
                concepts_found.append({"concept_key": ckey, "label": label, "surface": alias, "p_idx": p_idx})

    return {
        "lang": "en",
        "dict_ready": reading_dict.dict_status()["ready"],
        "tokens": list(token_index.values()),
        "misread_cues": misread_cues,
        "sentences": sentences_out,
        "concepts": concepts_found,
    }


_ZH_CONTRAST_RE = re.compile(r"并非.{2,24}而是|与其说是.{2,20}不如说是|若将.{2,18}混同于|绝非.{2,20}乃")
_ZH_STOPWORDS = frozenset({"我们", "他们", "她们", "它们", "什么", "因为", "所以", "但是", "然而", "如果", "虽然", "已经", "没有", "一个", "这种", "这个", "那个"})


def analyze_chinese_chapter(text_paragraphs: list[dict[str, Any]]) -> dict[str, Any]:
    token_index: dict[tuple[str, str], dict[str, Any]] = {}
    misread_cues: list[dict[str, Any]] = []
    sentences_out: list[dict[str, Any]] = []
    concepts_found: list[dict[str, Any]] = []
    seen_concepts: set[str] = set()

    for p in text_paragraphs:
        p_idx = int(p.get("p_idx", 0))
        ptext = str(p.get("text") or "")
        if not ptext:
            continue

        # 1. 哲学/社科精确概念词条
        for term, info in ZH_CONCEPT_LEXICON.items():
            pos_at = ptext.find(term)
            if pos_at < 0:
                continue
            key = (term, term)
            if key not in token_index:
                token_index[key] = {
                    "lang": "zh",
                    "p_idx": p_idx,
                    "offset": pos_at,
                    "surface": term,
                    "lemma": term,
                    "reading": "",
                    "pos": "概念",
                    "has_kanji": True,
                    "has_publisher_ruby": False,
                    "kanji_transparent": True,
                    "reading_common": True,
                    "semantic_drift": term in ("先验", "超验", "异化", "性空"),
                    "domain_term": True,
                    "gloss": info["gloss"],
                    "senses": [info["gloss"]],
                    "caution": info["caution"],
                    "zipf": reading_dict.word_zipf(term, "zh"),
                    "occurrences": [[p_idx, pos_at, 0]],
                }
            elif len(token_index[key]["occurrences"]) < 24:
                token_index[key]["occurrences"].append([p_idx, pos_at, 0])

        # 2. 用 jieba + wordfreq + CC-CEDICT 索引全章生僻词、成语、典故与低频专业词
        cursor = 0
        for w in jieba.cut(ptext):
            ws = w.strip()
            pos_at = ptext.find(ws, cursor)
            if pos_at >= 0:
                cursor = pos_at + len(ws)
            if len(ws) < 2 or ws in _ZH_STOPWORDS or not has_kanji(ws):
                continue
            key = (ws, ws)
            if key in token_index:
                if len(token_index[key]["occurrences"]) < 24:
                    token_index[key]["occurrences"].append([p_idx, max(0, pos_at), 0])
                continue
            zipf = reading_dict.word_zipf(ws, "zh")
            # 母语中文只索引真正有查词价值的低频书面语/成语/术语（不把普通白话词塞满索引）
            if zipf >= 3.9 and len(ws) < 4:
                continue
            dinfo = reading_dict.lookup_zh(ws)
            if not dinfo["found"] and len(ws) < 3:
                continue
            token_index[key] = {
                "lang": "zh",
                "p_idx": p_idx,
                "offset": max(0, pos_at),
                "surface": ws,
                "lemma": ws,
                "reading": dinfo.get("pinyin") or "",
                "pos": "成语/书面" if len(ws) == 4 else "词汇",
                "has_kanji": True,
                "has_publisher_ruby": False,
                "kanji_transparent": True,
                "reading_common": zipf >= 3.2,
                "semantic_drift": False,
                "domain_term": zipf < 2.8,
                "gloss": dinfo.get("gloss") or "",
                "senses": dinfo.get("senses") or [],
                "caution": "",
                "zipf": zipf,
                "occurrences": [[p_idx, max(0, pos_at), 0]],
            }

        for s_idx, (s_off, sent) in enumerate(split_sentences_with_offsets(ptext, "zh")):
            traps: list[dict[str, Any]] = []
            if cm := _ZH_CONTRAST_RE.search(sent):
                traps.append({
                    "pattern_key": "zh.conceptual_distinction",
                    "label": "论证概念划界",
                    "anchor": cm.group(0)[:20],
                    "rel_offset": cm.start(),
                    "short": "概念辨析划界（勿混同对立项）",
                    "explain": f"作者以「{cm.group(0)[:22]}」明确排除表面相似的误读，界定概念成立边界。",
                })
            worthy = bool(traps) or len(sent) >= 52 or bool(_match_concepts_in_text(sent, "zh"))
            sentences_out.append({
                "p_idx": p_idx,
                "s_idx": s_idx,
                "offset": s_off,
                "text": sent,
                "traps": traps,
                "worthy": worthy,
            })
            for tr in traps:
                misread_cues.append({
                    "kind": "argument_boundary",
                    "p_idx": p_idx,
                    "offset": s_off + int(tr.get("rel_offset") or 0),
                    "surface": tr["anchor"],
                    "sentence": sent,
                    "pattern_key": tr["pattern_key"],
                    "short": tr["short"],
                    "explain": tr["explain"],
                })

        for ckey, label, alias in _match_concepts_in_text(ptext, "zh"):
            if ckey not in seen_concepts:
                seen_concepts.add(ckey)
                concepts_found.append({"concept_key": ckey, "label": label, "surface": alias, "p_idx": p_idx})

    return {
        "lang": "zh",
        "dict_ready": reading_dict.dict_status()["ready"],
        "tokens": list(token_index.values()),
        "misread_cues": misread_cues,
        "sentences": sentences_out,
        "concepts": concepts_found,
    }


def analyze_chapter_deterministic(text_paragraphs: list[dict[str, Any]], *, lang: str) -> dict[str, Any]:
    lg = (lang or "zh").strip().lower()
    if lg.startswith("ja"):
        return analyze_japanese_chapter(text_paragraphs)
    if lg.startswith("en"):
        return analyze_english_chapter(text_paragraphs)
    return analyze_chinese_chapter(text_paragraphs)


def lookup_word_deterministic(surface: str, *, lang: str) -> dict[str, Any]:
    """实时 Tap-to-Lookup 单字/单词 0 模型毫秒级查询：覆盖全书任意词，不受任何章节截断限制。"""
    q = " ".join(str(surface or "").split()).strip()
    lg = (lang or "ja").strip().lower()
    if not q:
        return {"found": False, "lang": lg, "surface": "", "lemma": "", "reading": "", "gloss": ""}

    if lg.startswith("ja"):
        lemma = q
        reading = ""
        pos = ""
        tokenizer = _get_sudachi()
        if tokenizer is not None and len(q) <= 24:
            try:
                ms = list(tokenizer.tokenize(q, _SudachiSplitMode.C))
                if len(ms) == 1:
                    lemma = ms[0].dictionary_form()
                    reading = kata_to_hira(ms[0].reading_form())
                    pos = ms[0].part_of_speech()[0] if ms[0].part_of_speech() else ""
            except Exception:
                pass
        dinfo = reading_dict.lookup_ja(q, lemma)
        if not dinfo["found"] and lemma != q:
            dinfo = reading_dict.lookup_ja(q, q)
        eff_reading = dinfo.get("reading") or (reading if reading != "*" else "")
        return {
            "found": bool(dinfo["found"] or eff_reading),
            "lang": "ja",
            "surface": q,
            "lemma": dinfo.get("headword") or lemma,
            "reading": eff_reading,
            "pos": dinfo.get("pos") or pos,
            "gloss": dinfo.get("gloss_zh") or "",
            "senses": dinfo.get("senses_zh") or [],
            "senses_en": dinfo.get("senses_en") or [],
            "caution": dinfo.get("contrast_note") or "",
            "is_false_friend": bool(dinfo.get("is_false_friend")),
            "kanji_transparent": is_kanji_compound(q) and not dinfo.get("is_false_friend"),
            "kanji_breakdown": dinfo.get("kanji_breakdown") or [],
            "jlpt": dinfo.get("jlpt") or "",
            "zipf": dinfo.get("zipf") or 0.0,
            "source": dinfo.get("source") or "sudachi",
        }

    if lg.startswith("en"):
        lemma = _lemmatize_en(q)
        dinfo = reading_dict.lookup_en(q, lemma)
        return {
            "found": bool(dinfo["found"]),
            "lang": "en",
            "surface": q,
            "lemma": lemma,
            "reading": dinfo.get("phonetic") or "",
            "pos": dinfo.get("pos") or "",
            "gloss": dinfo.get("gloss_zh") or "",
            "senses": dinfo.get("senses_zh") or [],
            "senses_en": dinfo.get("senses_en") or [],
            "caution": dinfo.get("contrast_note") or "",
            "tags": dinfo.get("tags") or [],
            "collins": dinfo.get("collins") or 0,
            "domain_term": bool(dinfo.get("is_academic_or_rare")),
            "zipf": dinfo.get("zipf") or 0.0,
            "source": dinfo.get("source") or "none",
        }

    # zh
    if q in ZH_CONCEPT_LEXICON:
        c = ZH_CONCEPT_LEXICON[q]
        return {
            "found": True,
            "lang": "zh",
            "surface": q,
            "lemma": q,
            "reading": "",
            "pos": "概念",
            "gloss": c["gloss"],
            "senses": [c["gloss"]],
            "caution": c["caution"],
            "domain_term": True,
            "zipf": reading_dict.word_zipf(q, "zh"),
            "source": "zh_concept",
        }
    dinfo = reading_dict.lookup_zh(q)
    return {
        "found": bool(dinfo["found"]),
        "lang": "zh",
        "surface": q,
        "lemma": q,
        "reading": dinfo.get("pinyin") or "",
        "pos": "",
        "gloss": dinfo.get("gloss") or "",
        "senses": dinfo.get("senses") or [],
        "caution": "",
        "zipf": dinfo.get("zipf") or 0.0,
        "source": dinfo.get("source") or "none",
    }


def select_worthy_passages_for_llm(lexical: dict[str, Any], *, max_items: int = 16) -> list[dict[str, Any]]:
    """分层抽样覆盖全章高价值难句：不再只取章首 25 段，确保长章前中后段均匀进入深析。"""
    sents = [s for s in (lexical.get("sentences") or []) if s.get("worthy")]
    if not sents:
        return []
    max_p = max((int(s.get("p_idx", 0)) for s in sents), default=0)
    # 按章节位置分成最多 4 个区段，每段按「句法陷阱数 + 句子复杂度」择优，再合拼按原文顺序返回
    bins = 4 if max_p >= 12 else (2 if max_p >= 4 else 1)
    per_bin = max(2, (max_items + bins - 1) // bins)
    chosen: list[dict[str, Any]] = []
    seen_keys: set[tuple[int, int]] = set()
    for b in range(bins):
        lo = (max_p + 1) * b / bins
        hi = (max_p + 1) * (b + 1) / bins
        bucket = [s for s in sents if lo <= int(s.get("p_idx", 0)) < hi or (b == bins - 1 and int(s.get("p_idx", 0)) >= lo)]
        bucket.sort(key=lambda s: (len(s.get("traps") or []) * 40 + min(len(s.get("text") or ""), 160)), reverse=True)
        for item in bucket[:per_bin]:
            key = (int(item.get("p_idx", 0)), int(item.get("s_idx", 0)))
            if key not in seen_keys:
                seen_keys.add(key)
                chosen.append(item)
    chosen.sort(key=lambda s: (int(s.get("p_idx", 0)), int(s.get("s_idx", 0))))
    return chosen[:max_items]
