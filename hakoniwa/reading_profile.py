"""个人阅读认知画像、证据权重更新与自适应重投射层（v2，2026-12-08 重构）。

核心原则：
1. 书籍无关的长期演化模型：按中/日/英分别建模词汇与句法，按跨语言共享概念建构 8 阶思想深度，
   并严格拆分日语汉字「词义理解（meaning_state）」与「读音熟练度（reading_state）」；
2. 词典真释义驱动，拒绝空壳模板：展示真实词典义项、读音、中日辨析与汉字拆解；对汉字直通词优先给
   紧凑读音与关键语境区别，对日常高频 N5/N4 词绝不乱糊假名；
3. 诚实纠偏分轨：区分「我本来就认识（锁定不再打扰）」与「AI 这条讲错了（记下纠偏但绝不把生词错标成已精通）」；
   严格区分 `known_reading` / `known_meaning` / `lookup_reading_only` / `skip_cue`；
4. 精准选区匹配：单词/短语选区绝不被无关长句劫持，整句选区绝不被句内一个 2 字词敷衍。
"""

from __future__ import annotations

import json
import re
from typing import Any

import asyncpg

from . import reading_dict, reading_nlp, viewer
from .seal import Sealer

INITIAL_LEXICON_SEED: tuple[tuple[str, str, str, str, str, str, float, bool, bool, str], ...] = (
    # (lang, lemma, reading, meaning_state, reading_state, evidence_strength, confidence, needs_verification, user_locked, note)
    # 1. 日语语境可稳推基线词汇
    ("ja", "むしろ", "むしろ", "context_inferred", "known", "initial_calibration", 0.72, False, False, "初期校准：副词基线，能随语境判断转折递进"),
    ("ja", "せめて", "せめて", "context_inferred", "known", "initial_calibration", 0.70, False, False, "初期校准：基线熟词"),
    ("ja", "いっそ", "いっそ", "context_inferred", "known", "initial_calibration", 0.70, False, False, "初期校准：基线熟词"),
    ("ja", "とりわけ", "とりわけ", "context_inferred", "known", "initial_calibration", 0.72, False, False, "初期校准：书面「尤其」"),
    ("ja", "やむをえず", "やむをえず", "context_inferred", "known", "initial_calibration", 0.70, False, False, "初期校准：万不得已"),
    ("ja", "うしろめたい", "うしろめたい", "context_inferred", "known", "initial_calibration", 0.68, False, False, "初期校准：心里发虚有愧"),
    ("ja", "人並み", "ひとなみ", "recognized", "known", "initial_calibration", 0.74, False, False, "初期校准：常人水准"),
    ("ja", "執着", "しゅうちゃく", "recognized", "known", "initial_calibration", 0.78, False, False, "初期校准：常见核心词"),
    ("ja", "素直", "すなお", "recognized", "known", "initial_calibration", 0.75, False, False, "初期校准：坦率顺直"),
    ("ja", "世間", "せけん", "recognized", "known", "initial_calibration", 0.78, False, False, "初期校准：世俗人情目光"),
    # 2. 日语汉字「看字懂义、读音未稳」分离基线
    ("ja", "権力者", "けんりょくしゃ", "kanji_inferred", "unknown", "initial_calibration", 0.72, False, False, "汉字懂义，读音按需提示"),
    ("ja", "崇拝", "すうはい", "kanji_inferred", "unknown", "initial_calibration", 0.72, False, False, "汉字懂义，读音按需提示"),
    ("ja", "異化", "いか", "kanji_inferred", "unknown", "initial_calibration", 0.74, False, False, "懂汉字概念义；注意区分美学陌生化与社会哲学疎外"),
    # 3. 本人明确纠偏铁证：绝对锁定，禁止标成能力缺陷
    ("ja", "初対面", "しょたいめん", "recognized", "known", "user_correction", 0.96, False, True,
     "本人明确纠正：此前因中文转述歧义被 AI 误判为误读，实际完全理解词义，禁止记为能力缺陷"),
    # 4. 日语待真实语境复核候选（副词 / 纯假名 / 态度词）
    ("ja", "あえて", "あえて", "partial", "known", "initial_calibration", 0.48, True, False, "待在完整句中核验语感与逆接张力"),
    ("ja", "さほど", "さほど", "partial", "known", "initial_calibration", 0.46, True, False, "待核验否定呼应语感"),
    ("ja", "ろくに", "ろくに", "partial", "known", "initial_calibration", 0.45, True, False, "待核验接否定细节义"),
    ("ja", "もっぱら", "もっぱら", "partial", "known", "initial_calibration", 0.46, True, False, "待核验「一味/主要」边界"),
    ("ja", "あくまで", "あくまで", "partial", "known", "initial_calibration", 0.44, True, False, "须区分「归根到底不过是」与「坚持到底」双向义"),
    ("ja", "ひたすら", "ひたすら", "partial", "known", "initial_calibration", 0.48, True, False, "待核验"),
    ("ja", "おもむろに", "おもむろに", "seen_unfamiliar", "known", "initial_calibration", 0.42, True, False, "易与「突然」混淆，原义指从容徐缓地"),
    ("ja", "いかにも", "いかにも", "partial", "known", "initial_calibration", 0.46, True, False, "待核验"),
    ("ja", "おろそか", "おろそか", "seen_unfamiliar", "known", "initial_calibration", 0.42, True, False, "待核验「轻慢疏忽」"),
    ("ja", "うつろ", "うつろ", "seen_unfamiliar", "known", "initial_calibration", 0.45, True, False, "待核验「空洞恍惚」"),
    ("ja", "しみじみ", "しみじみ", "partial", "known", "initial_calibration", 0.48, True, False, "待核验"),
    ("ja", "わだかまり", "わだかまり", "seen_unfamiliar", "known", "initial_calibration", 0.42, True, False, "待核验「心结芥蒂」"),
    ("ja", "いたたまれない", "いたたまれない", "seen_unfamiliar", "known", "initial_calibration", 0.40, True, False, "待核验「愧疚尴尬待不住」"),
    ("ja", "そっけない", "そっけない", "seen_unfamiliar", "known", "initial_calibration", 0.42, True, False, "待核验「冷淡生硬」"),
    ("ja", "何気ない", "なにげない", "partial", "uncertain", "initial_calibration", 0.50, True, False, "表面若无其事"),
    ("ja", "かろうじて", "かろうじて", "seen_unfamiliar", "known", "initial_calibration", 0.44, True, False, "待核验「好不容易勉强」"),
    # 5. 中日同形语义偏移高危候选（待真阅读验证）
    ("ja", "面倒", "めんどう", "partial", "known", "initial_calibration", 0.48, True, False, "中日同形多义：兼有麻烦与照料"),
    ("ja", "始末", "しまつ", "partial", "known", "initial_calibration", 0.44, True, False, "中日同形偏移：善后处理/糟糕结局"),
    ("ja", "無心", "むしん", "partial", "known", "initial_calibration", 0.45, True, False, "兼有禅意无杂念与伸手讨要二义"),
    ("ja", "遠慮", "えんりょ", "partial", "known", "initial_calibration", 0.46, True, False, "实指客气推辞/顾忌，非中文深谋远虑"),
    ("ja", "体裁", "ていさい", "partial", "known", "initial_calibration", 0.45, True, False, "指面子体面，非文体格式"),
    ("ja", "分別", "ふんべつ", "partial", "uncertain", "initial_calibration", 0.44, True, False, "指分寸明辨（ふんべつ）"),
    ("ja", "有様", "ありさま", "partial", "known", "initial_calibration", 0.46, True, False, "指现场景象/落魄光景"),
    ("ja", "因縁", "いんねん", "partial", "known", "initial_calibration", 0.46, True, False, "宿缘或找茬生事"),
)

INITIAL_GRAMMAR_SEED: tuple[tuple[str, str, str, str, str, float, str], ...] = (
    ("ja", "ja.multilayer_modifier", "多重定语修饰与话题-谓语对齐", "partial", "high", 0.48,
     "初始校准：长连体修饰从句中需先对齐话题「は」与句末核心谓语"),
    ("ja", "ja.double_neg_equivalence", "「〜ということは…にほかならない」双重否定反转", "partial", "high", 0.46,
     "初始校准：前句铺垫后接「にほかならない」时易把肯定核心结论读反"),
    ("ja", "ja.genitive_agent_patient", "「N1のN2」领属格施事/受事方向歧义", "partial", "high", 0.42,
     "初始校准：名词领属结构需结合上下文确认动作施事与受事方向"),
    ("ja", "ja.voice_benefactive", "使役/被动与授受视角翻转", "context_inferred", "medium", 0.58,
     "初始校准：长句中态与授受交叠时需盯紧主语视角"),
)

INITIAL_CONCEPT_SEED: tuple[tuple[str, str, dict[str, list[str]], str, bool, bool, bool, bool, bool, bool, bool, float, str], ...] = (
    ("plato_forms", "柏拉图理念论", {"zh": ["理念论"], "ja": ["理念論", "イデア論"], "en": ["Theory of Forms"]}, "philosophy",
     True, True, True, True, False, False, False, 0.78, "已理解核心思想，讲解时直接进入文本具体变体"),
    ("kant_epistemology", "康德先验认识条件与物自体", {"zh": ["先验", "物自体"], "ja": ["先験", "物自体"], "en": ["a priori", "Ding an sich"]}, "philosophy",
     True, True, True, True, True, False, False, 0.80, "核心已通，跳过入门定义，聚焦认识限度与文本具体张力"),
    ("nietzsche_transvaluation", "尼采价值重估与超人", {"zh": ["价值重估", "超人"], "ja": ["価値転換", "超人"], "en": ["transvaluation", "Übermensch"]}, "philosophy",
     True, True, True, True, False, False, False, 0.78, "核心已理解"),
    ("sartre_existentialism", "萨特存在先于本质", {"zh": ["存在先于本质"], "ja": ["実存は本質に先立つ"], "en": ["existence precedes essence"]}, "philosophy",
     True, True, True, True, False, False, False, 0.78, "核心已理解"),
    ("marx_alienation", "异化 / 疎外（区分哲学劳动异化与文学陌生化）", {"zh": ["异化"], "ja": ["異化", "疎外"], "en": ["alienation", "estrangement"]}, "philosophy",
     True, True, True, True, True, False, False, 0.76, "掌握社会哲学异化；跨学科时重点标明美学陌生化与社会疎外差异"),
    ("unreliable_narrator", "不可靠叙述者", {"zh": ["不可靠叙述者", "不可靠叙述"], "ja": ["信頼できない語り手"], "en": ["unreliable narrator"]}, "literature",
     True, False, True, True, True, True, True, 0.82,
     "术语与能力分离：虽先前未记术语，但阅读中已具备识别第一人称主观投射与叙述美化的实际分析力"),
    ("buddhist_emptiness_dependent_origination", "佛学「空 · 无我 · 缘起」精细边界", {"zh": ["缘起", "性空", "无我"], "ja": ["縁起", "空", "無我"], "en": ["dependent origination", "sunyata"]}, "philosophy",
     True, True, True, False, False, False, False, 0.56,
     "已知「缘起」基础脉络，但「空 vs 无我 vs 缘起」哲学边界仍需在具体文本语境中辨析"),
    ("zen_thought", "禅宗思想体系", {"zh": ["禅宗", "公案"], "ja": ["禅", "禅宗", "公案"], "en": ["Zen"]}, "philosophy",
     True, True, False, False, False, False, False, 0.40, "涉及禅宗公案时提供紧贴文本且免剧透的脉络补齐"),
    ("nihilism_vs_pessimism", "虚无主义 vs 悲观主义", {"zh": ["虚无主义", "悲观主义"], "ja": ["ニヒリズム", "虚無主義", "厭世主義"], "en": ["nihilism", "pessimism"]}, "philosophy",
     True, True, False, False, False, False, False, 0.45, "需在使用时厘清两者概念边界"),
    ("freud_structural_model", "弗洛伊德「本我 · 自我 · 超我」", {"zh": ["本我", "自我", "超我"], "ja": ["エス", "自我", "超自我"], "en": ["id", "ego", "superego"]}, "psychology",
     True, True, False, False, False, False, False, 0.48, "概念待精细深化"),
    ("jung_shadow", "荣格心理阴影与集体无意识", {"zh": ["阴影", "集体无意识"], "ja": ["影", "集合的無意識"], "en": ["shadow archetype"]}, "psychology",
     True, True, False, False, False, False, False, 0.42, "部分接触"),
    ("romanticism_vs_realism", "浪漫主义 vs 现实主义", {"zh": ["浪漫主义", "现实主义"], "ja": ["ロマン主義", "リアリズム"], "en": ["romanticism", "realism"]}, "literature",
     True, True, False, False, False, False, False, 0.50, "边界待进一步文本对比"),
    ("modernism_vs_postmodernism", "现代主义 vs 后现代主义", {"zh": ["现代主义", "后现代主义"], "ja": ["モダニズム", "ポストモダニズム"], "en": ["modernism", "postmodernism"]}, "literature",
     True, True, False, False, False, False, False, 0.46, "边界待深化"),
    ("aesthetic_distance", "审美距离", {"zh": ["审美距离"], "ja": ["美的距離", "審美的距離"], "en": ["aesthetic distance"]}, "literature",
     True, True, False, False, False, False, False, 0.45, "部分掌握"),
    ("japan_pre_postwar_structure", "日本战前战后社会精神结构", {"zh": ["战前", "战后"], "ja": ["戦前", "戦後"], "en": ["prewar and postwar Japan"]}, "history",
     True, True, False, False, False, False, False, 0.42, "需在具体史论与文学作品中补足制度与心理转折背景"),
    ("meiji_restoration", "明治维新历史意义", {"zh": ["明治维新"], "ja": ["明治維新"], "en": ["Meiji Restoration"]}, "history",
     True, True, True, False, False, False, False, 0.72, "掌握核心历史意义"),
    ("stream_of_consciousness", "意识流叙事", {"zh": ["意识流"], "ja": ["意識の流れ"], "en": ["stream of consciousness"]}, "literature",
     True, True, True, True, False, False, False, 0.76, "掌握核心概念"),
)


async def ensure_initial_profile_seeded(conn: asyncpg.Connection) -> None:
    """幂等初始化本人初始认知校准证据；绝不覆盖后续真实演化、反馈或 user_locked 条目。"""
    if not viewer.writes_allowed():
        return
    has_tbl = bool(await conn.fetchval("SELECT to_regclass('public.cognitive_lexicon_items') IS NOT NULL"))
    if not has_tbl:
        return
    async with conn.transaction():
        for lang, lemma, reading, m_state, r_state, strength, conf, needs_ver, locked, note in INITIAL_LEXICON_SEED:
            await conn.execute(
                """INSERT INTO cognitive_lexicon_items
                     (lang, lemma, reading, sense_key, meaning_state, reading_state, confidence, evidence_strength,
                      needs_verification, user_locked, note, evidence_json)
                   VALUES ($1, $2, $3, '', $4, $5, $6, $7, $8, $9, $10, $11)
                   ON CONFLICT (lang, lemma, sense_key) DO NOTHING""",
                lang, lemma, reading, m_state, r_state, conf, strength, needs_ver, locked, note,
                json.dumps([{"kind": strength, "note": note}], ensure_ascii=False),
            )
        for lang, pkey, label, state, risk, conf, note in INITIAL_GRAMMAR_SEED:
            await conn.execute(
                """INSERT INTO cognitive_grammar_items
                     (lang, pattern_key, label, state, misread_risk, confidence, note, evidence_json)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                   ON CONFLICT (lang, pattern_key) DO NOTHING""",
                lang, pkey, label, state, risk, conf, note,
                json.dumps([{"kind": "initial_calibration", "note": note}], ensure_ascii=False),
            )
        for ckey, label, aliases, domain, heard, knows_t, core, ex, app, dist, crit, conf, note in INITIAL_CONCEPT_SEED:
            await conn.execute(
                """INSERT INTO cognitive_concepts
                     (concept_key, canonical_label, aliases_json, domain, heard, knows_term, understands_core,
                      can_exemplify, can_apply, can_distinguish, can_critique, confidence, evidence_json)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
                   ON CONFLICT (concept_key) DO NOTHING""",
                ckey, label, json.dumps(aliases, ensure_ascii=False), domain,
                heard, knows_t, core, ex, app, dist, crit, conf,
                json.dumps([{"kind": "initial_calibration", "note": note}], ensure_ascii=False),
            )


async def load_profile_snapshot(conn: asyncpg.Connection) -> dict[str, Any]:
    """读取个人全部认知画像，供 <5ms 内存个人化投射与画像页面展示。"""
    if viewer.writes_allowed():
        await ensure_initial_profile_seeded(conn)
    lex_rows = await conn.fetch(
        """SELECT lang, lemma, reading, sense_key, meaning_state, reading_state, confidence,
                  evidence_strength, needs_verification, user_locked, note, seen_count, updated_at
           FROM cognitive_lexicon_items"""
    )
    gram_rows = await conn.fetch(
        "SELECT lang, pattern_key, label, state, misread_risk, confidence, user_locked, note, updated_at FROM cognitive_grammar_items"
    )
    conc_rows = await conn.fetch("SELECT * FROM cognitive_concepts ORDER BY domain, concept_key")

    lex_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    lex_by_sense: dict[tuple[str, str, str], dict[str, Any]] = {}
    for r in lex_rows:
        item = dict(r)
        sk = str(item.get("sense_key") or "")
        lex_by_sense[(item["lang"], item["lemma"], sk)] = item
        if sk == "" or (item["lang"], item["lemma"]) not in lex_by_key:
            lex_by_key[(item["lang"], item["lemma"])] = item

    gram_by_key = {r["pattern_key"]: dict(r) for r in gram_rows}
    concepts_by_key: dict[str, dict[str, Any]] = {}
    for r in conc_rows:
        d = dict(r)
        try:
            d["aliases"] = json.loads(d.get("aliases_json") or "{}")
        except ValueError:
            d["aliases"] = {}
        try:
            d["evidence"] = json.loads(d.get("evidence_json") or "[]")
        except ValueError:
            d["evidence"] = []
        concepts_by_key[d["concept_key"]] = d

    en_measured_count = sum(1 for (lg, _), it in lex_by_key.items() if lg == "en" and it.get("evidence_strength") != "none")
    latest_ts = max(
        (str(it.get("updated_at") or "") for it in [*lex_by_key.values(), *gram_by_key.values(), *concepts_by_key.values()]),
        default="0",
    )
    return {
        "lexicon": lex_by_key,
        "lexicon_senses": lex_by_sense,
        "grammar": gram_by_key,
        "concepts": concepts_by_key,
        "en_measured": en_measured_count > 0,
        "rev": f"{len(lex_by_sense)}:{len(gram_by_key)}:{len(concepts_by_key)}:{latest_ts[:19]}",
    }


def _bump_evidence(existing_json: str, entry: dict[str, Any]) -> str:
    try:
        arr = json.loads(existing_json or "[]")
        if not isinstance(arr, list):
            arr = []
    except ValueError:
        arr = []
    arr.append(entry)
    return json.dumps(arr[-12:], ensure_ascii=False)


async def record_observation_and_update(
    conn: asyncpg.Connection,
    sealer: Sealer | None = None,
    *,
    signal_kind: str,
    lang: str = "",
    target_kind: str,
    target_key: str,
    reading: str = "",
    sense_key: str = "",
    correction_kind: str = "already_known",
    book_id: int | None = None,
    chapter_index: int | None = None,
    quote: str = "",
    detail: str = "",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """按证据强度与词义/读音双通道谨慎更新个人认知画像：
    - skip_cue：绝不自动升为 mastered；
    - lookup_reading_only：只记读音不确定，绝不拉低 meaning_state；
    - known_reading：独立标为读音已掌握（停止该词 smart 注音），不篡改 meaning_state；
    - mastered_less / known_meaning：标词义已掌握，不盲目把未知读音标成已知；
    - correct_ai：区分 already_known（我本来就懂，锁定不再标）与 wrong_explanation（AI 讲错了，记下纠偏但绝不把生词锁成已懂）。
    """
    await ensure_initial_profile_seeded(conn)
    sk = (signal_kind or "").strip().lower()
    t_kind = (target_kind or "lexicon").strip().lower()
    t_key = (target_key or "").strip()[:160]
    s_key = (sense_key or "").strip()[:80]
    c_kind = (correction_kind or "already_known").strip().lower()
    eff_lang = (lang or "ja").strip().lower()
    if not t_key:
        return {"ok": False, "error": "缺少目标标识 target_key"}

    strong_signals = {
        "correct_ai", "mastered_less", "known_meaning", "known_reading",
        "misread_caught", "user_explain", "calibration_pass", "too_basic",
    }
    strength = "strong" if sk in strong_signals else "weak"
    sealed_payload = ""
    if (quote or detail) and sealer is not None:
        sealed_payload = sealer.seal(json.dumps({"quote": quote[:500], "detail": detail[:500], "correction_kind": c_kind}, ensure_ascii=False))

    async with conn.transaction():
        if idempotency_key:
            inserted = await conn.fetchval(
                """INSERT INTO cognitive_observations
                     (signal_kind, strength, lang, target_kind, target_key, book_id, chapter_index, payload_sealed, idempotency_key)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                   ON CONFLICT (idempotency_key) WHERE idempotency_key IS NOT NULL DO NOTHING
                   RETURNING id""",
                sk, strength, eff_lang, t_kind, t_key, book_id, chapter_index, sealed_payload, idempotency_key,
            )
            if inserted is None:
                return {"ok": True, "duplicate": True}
        else:
            await conn.execute(
                """INSERT INTO cognitive_observations
                     (signal_kind, strength, lang, target_kind, target_key, book_id, chapter_index, payload_sealed)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8)""",
                sk, strength, eff_lang, t_kind, t_key, book_id, chapter_index, sealed_payload,
            )

        if sk == "skip_cue":
            return {"ok": True, "updated": False, "reason": "skip_never_promotes_mastered"}

        if t_kind == "lexicon":
            cur = await conn.fetchrow(
                "SELECT * FROM cognitive_lexicon_items WHERE lang=$1 AND lemma=$2 AND sense_key=$3",
                eff_lang, t_key, s_key,
            )
            if cur is not None and cur["user_locked"] and sk not in ("correct_ai", "known_reading"):
                return {"ok": True, "updated": False, "locked": True}
            if sk == "correct_ai":
                if c_kind == "wrong_explanation":
                    # AI 这条解释讲错了：保留现有掌握态（绝不把生词错标成已认识），仅记入纠偏证据
                    ev = _bump_evidence(cur["evidence_json"] if cur else "[]", {"kind": "ai_explanation_corrected", "note": detail[:240] or "AI 解释有误"})
                    cur_m = cur["meaning_state"] if cur else "partial"
                    cur_r = cur["reading_state"] if cur else "uncertain"
                    await conn.execute(
                        """INSERT INTO cognitive_lexicon_items
                             (lang, lemma, reading, sense_key, meaning_state, reading_state, confidence,
                              evidence_strength, needs_verification, user_locked, note, evidence_json, updated_at)
                           VALUES ($1, $2, $3, $4, $5, $6, 0.55, 'user_correction', TRUE, FALSE, $7, $8, now())
                           ON CONFLICT (lang, lemma, sense_key) DO UPDATE SET
                               note = COALESCE(NULLIF(EXCLUDED.note, ''), cognitive_lexicon_items.note),
                               evidence_json = EXCLUDED.evidence_json,
                               updated_at = now()""",
                        eff_lang, t_key, reading[:80], s_key, cur_m, cur_r, detail[:240] or "用户指出 AI 解释有误", ev,
                    )
                else:
                    ev = _bump_evidence(cur["evidence_json"] if cur else "[]", {"kind": "user_correction", "note": detail[:240] or "本人纠偏锁定"})
                    await conn.execute(
                        """INSERT INTO cognitive_lexicon_items
                             (lang, lemma, reading, sense_key, meaning_state, reading_state, confidence,
                              evidence_strength, needs_verification, user_locked, note, evidence_json, updated_at)
                           VALUES ($1, $2, $3, $4, 'recognized', 'known', 0.95, 'user_correction', FALSE, TRUE, $5, $6, now())
                           ON CONFLICT (lang, lemma, sense_key) DO UPDATE SET
                               reading = COALESCE(NULLIF(EXCLUDED.reading, ''), cognitive_lexicon_items.reading),
                               meaning_state = 'recognized',
                               reading_state = CASE WHEN EXCLUDED.reading <> '' THEN 'known' ELSE cognitive_lexicon_items.reading_state END,
                               confidence = 0.95,
                               evidence_strength = 'user_correction',
                               needs_verification = FALSE,
                               user_locked = TRUE,
                               note = COALESCE(NULLIF(EXCLUDED.note, ''), cognitive_lexicon_items.note),
                               evidence_json = EXCLUDED.evidence_json,
                               updated_at = now()""",
                        eff_lang, t_key, reading[:80], s_key, detail[:240] or "本人主动纠正", ev,
                    )
            elif sk == "known_reading":
                # 独立读音通道：标读音已稳，不动词义掌握态
                cur_m = cur["meaning_state"] if cur else ("kanji_inferred" if reading_nlp.is_kanji_compound(t_key) else "partial")
                ev = _bump_evidence(cur["evidence_json"] if cur else "[]", {"kind": "known_reading", "note": detail[:160] or "读音已熟"})
                await conn.execute(
                    """INSERT INTO cognitive_lexicon_items
                         (lang, lemma, reading, sense_key, meaning_state, reading_state, confidence,
                          evidence_strength, needs_verification, user_locked, evidence_json, updated_at)
                       VALUES ($1, $2, $3, $4, $5, 'known', 0.85, 'strong', FALSE, FALSE, $6, now())
                       ON CONFLICT (lang, lemma, sense_key) DO UPDATE SET
                           reading = COALESCE(NULLIF(EXCLUDED.reading, ''), cognitive_lexicon_items.reading),
                           reading_state = 'known',
                           evidence_json = EXCLUDED.evidence_json,
                           updated_at = now()""",
                    eff_lang, t_key, reading[:80], s_key, cur_m, ev,
                )
            elif sk in ("mastered_less", "known_meaning", "too_basic"):
                ev = _bump_evidence(cur["evidence_json"] if cur else "[]", {"kind": sk, "note": detail[:160]})
                init_r = "known" if (not reading_nlp.has_kanji(t_key) or eff_lang != "ja") else "uncertain"
                await conn.execute(
                    """INSERT INTO cognitive_lexicon_items
                         (lang, lemma, reading, sense_key, meaning_state, reading_state, confidence,
                          evidence_strength, needs_verification, user_locked, evidence_json, updated_at)
                       VALUES ($1, $2, $3, $4, 'recognized', $5, 0.86, 'strong', FALSE, FALSE, $6, now())
                       ON CONFLICT (lang, lemma, sense_key) DO UPDATE SET
                           meaning_state = 'recognized',
                           confidence = LEAST(0.95, GREATEST(cognitive_lexicon_items.confidence, 0.85)),
                           needs_verification = FALSE,
                           evidence_strength = 'strong',
                           evidence_json = $6,
                           updated_at = now()""",
                    eff_lang, t_key, reading[:80], s_key, init_r, ev,
                )
            elif sk == "lookup_reading_only":
                cur_m = cur["meaning_state"] if cur else ("kanji_inferred" if reading_nlp.is_kanji_compound(t_key) else "seen_unfamiliar")
                await conn.execute(
                    """INSERT INTO cognitive_lexicon_items
                         (lang, lemma, reading, sense_key, meaning_state, reading_state, confidence, evidence_strength, updated_at)
                       VALUES ($1, $2, $3, $4, $5, 'uncertain', 0.55, 'weak', now())
                       ON CONFLICT (lang, lemma, sense_key) DO UPDATE SET
                           reading = COALESCE(NULLIF($3, ''), cognitive_lexicon_items.reading),
                           reading_state = CASE WHEN cognitive_lexicon_items.reading_state = 'mastered' THEN 'known' ELSE 'uncertain' END,
                           seen_count = cognitive_lexicon_items.seen_count + 1,
                           last_seen_at = now(), updated_at = now()""",
                    eff_lang, t_key, reading[:80], s_key, cur_m,
                )
            elif sk in ("lookup_meaning", "misread_caught"):
                new_m = "partial" if sk == "misread_caught" else (cur["meaning_state"] if cur else "seen_unfamiliar")
                await conn.execute(
                    """INSERT INTO cognitive_lexicon_items
                         (lang, lemma, reading, sense_key, meaning_state, reading_state, confidence, evidence_strength, needs_verification, updated_at)
                       VALUES ($1, $2, $3, $4, $5, 'uncertain', 0.50, $6, TRUE, now())
                       ON CONFLICT (lang, lemma, sense_key) DO UPDATE SET
                           meaning_state = CASE WHEN cognitive_lexicon_items.user_locked THEN cognitive_lexicon_items.meaning_state ELSE $5 END,
                           needs_verification = TRUE,
                           seen_count = cognitive_lexicon_items.seen_count + 1,
                           last_seen_at = now(), updated_at = now()""",
                    eff_lang, t_key, reading[:80], s_key, new_m, strength,
                )
        elif t_kind == "grammar":
            if sk in ("mastered_less", "correct_ai", "too_basic"):
                if sk == "correct_ai" and c_kind == "wrong_explanation":
                    await conn.execute(
                        "UPDATE cognitive_grammar_items SET note=$2, updated_at=now() WHERE pattern_key=$1",
                        t_key, detail[:240],
                    )
                else:
                    await conn.execute(
                        """INSERT INTO cognitive_grammar_items (lang, pattern_key, label, state, misread_risk, confidence, user_locked, note, updated_at)
                           VALUES ($1, $2, $2, 'recognized', 'low', 0.85, $3, $4, now())
                           ON CONFLICT (lang, pattern_key) DO UPDATE SET
                               state = 'recognized',
                               misread_risk = 'low',
                               confidence = 0.85,
                               user_locked = cognitive_grammar_items.user_locked OR $3,
                               updated_at = now()""",
                        eff_lang, t_key, sk == "correct_ai", detail[:240],
                    )
            elif sk == "misread_caught":
                await conn.execute(
                    """INSERT INTO cognitive_grammar_items (lang, pattern_key, label, state, misread_risk, confidence, updated_at)
                       VALUES ($1, $2, $2, 'partial', 'high', 0.55, now())
                       ON CONFLICT (lang, pattern_key) DO UPDATE SET
                           misread_risk = 'high',
                           confidence = GREATEST(0.35, LEAST(0.65, cognitive_grammar_items.confidence)),
                           updated_at = now()""",
                    eff_lang, t_key,
                )
        elif t_kind == "concept":
            cur = await conn.fetchrow("SELECT * FROM cognitive_concepts WHERE concept_key=$1", t_key)
            if cur is not None:
                updates: list[str] = ["updated_at = now()"]
                if sk in ("user_explain", "calibration_pass", "too_basic"):
                    updates.extend(["heard = TRUE", "knows_term = TRUE", "understands_core = TRUE", "can_distinguish = TRUE", "confidence = GREATEST(confidence, 0.82)"])
                elif sk == "correct_ai" and c_kind != "wrong_explanation":
                    updates.extend(["user_locked = TRUE", "understands_core = TRUE", "confidence = 0.90"])
                await conn.execute(f"UPDATE cognitive_concepts SET {', '.join(updates)} WHERE concept_key=$1", t_key)

    return {"ok": True, "updated": True, "strength": strength}


def _concept_tier(c: dict[str, Any]) -> str:
    if c.get("has_misconception"):
        return "misconception"
    if c.get("can_critique") or (c.get("understands_core") and c.get("can_distinguish")):
        return "deep"
    if c.get("understands_core"):
        return "core_known_nuance_needed"
    if c.get("knows_term") or c.get("heard"):
        return "partial"
    return "unfamiliar"


def format_word_lookup_entry(
    tok: dict[str, Any],
    *,
    profile: dict[str, Any],
    lang: str,
) -> dict[str, Any]:
    """把词典/词法条目结合个人画像格式化为简洁、无废话的 L1–L2 查词卡片条目。"""
    lex_map: dict[tuple[str, str], dict[str, Any]] = profile.get("lexicon") or {}
    surf = str(tok.get("surface") or "").strip()
    lemma = str(tok.get("lemma") or surf).strip()
    p_entry = lex_map.get((lang, lemma)) or lex_map.get((lang, surf))
    is_drift = bool(tok.get("semantic_drift") or tok.get("is_false_friend"))
    m_state = (p_entry or {}).get("meaning_state") or (
        "kanji_inferred" if tok.get("kanji_transparent") else "unknown"
    )
    r_state = (p_entry or {}).get("reading_state") or (
        "known" if (tok.get("has_publisher_ruby") or not tok.get("has_kanji") or tok.get("reading_common")) else "uncertain"
    )
    locked = bool(p_entry and p_entry.get("user_locked"))
    reading = (p_entry or {}).get("reading") or tok.get("reading") or ""
    gloss = str(tok.get("gloss") or "").strip()
    senses = [str(s).strip() for s in (tok.get("senses") or []) if str(s).strip()]
    caution = str(tok.get("caution") or "").strip()
    pos = str(tok.get("pos") or "").strip()
    kanji_bk = tok.get("kanji_breakdown") or []

    # L1：一行直击（优先读音 + 真实词典中文释义；绝不输出敷衍模板！）
    if lang == "ja":
        r_prefix = f"{reading} · " if (reading and reading != surf) else ""
        if gloss:
            l1 = f"{r_prefix}{gloss}"
        elif reading and reading != surf:
            l1 = f"{reading}{f'（{pos}）' if pos else ''}"
        else:
            l1 = f"{surf}{f'（{pos}）' if pos else ''}"
    elif lang == "en":
        ph = f"/{reading}/ · " if reading else ""
        l1 = f"{ph}{gloss}" if gloss else f"{surf}（{pos or 'EN'}）"
    else:
        py = f"[{reading}] · " if reading else ""
        l1 = f"{py}{gloss}" if gloss else f"{surf}"

    # L2：多义项展开 + 中日辨析/警戒 + 汉字拆解（精炼）
    l2_parts: list[str] = []
    if caution:
        l2_parts.append(caution)
    if len(senses) > 1:
        extra_senses = " / ".join(f"{i + 1}. {s}" for i, s in enumerate(senses[:4]))
        if extra_senses and extra_senses not in l1:
            l2_parts.append(f"义项：{extra_senses}")
    if lang == "ja" and kanji_bk and (r_state in ("unknown", "uncertain") or is_drift):
        kb_str = "；".join(
            f"{k['char']}（{k.get('gloss_zh', '')[:16]}）"
            for k in kanji_bk[:3] if k.get("gloss_zh")
        )
        if kb_str:
            l2_parts.append(f"字义：{kb_str}")
    if lang == "en" and tok.get("senses_en"):
        en_def = "; ".join(str(x) for x in tok["senses_en"][:2])
        if en_def:
            l2_parts.append(f"EN: {en_def[:200]}")

    hint_channel = (
        "reading_only"
        if (lang == "ja" and m_state in ("kanji_inferred", "recognized", "mastered") and not is_drift and r_state in ("unknown", "uncertain"))
        else ("misread_risk" if is_drift else "meaning")
    )

    return {
        "target_kind": "lexicon",
        "target_key": lemma,
        "lang": lang,
        "surface": surf,
        "lemma": lemma,
        "reading": reading,
        "pos": pos,
        "meaning_state": m_state,
        "reading_state": r_state,
        "hint_channel": hint_channel,
        "user_locked": locked,
        "domain_term": bool(tok.get("domain_term")),
        "jlpt": str(tok.get("jlpt") or ""),
        "zipf": float(tok.get("zipf") or 0.0),
        "senses": senses[:5],
        "l1": l1,
        "l2": "\n".join(l2_parts),
        "l3": "",
        "l4": "",
    }


def project_personalized_chapter(
    *,
    lexical: dict[str, Any],
    semantic: dict[str, Any] | None,
    digest: dict[str, Any] | None,
    profile: dict[str, Any],
    explained_cache: dict[str, Any] | None = None,
    genre: str = "general",
    lang: str = "ja",
    furigana_mode: str = "smart",
    aid_mode: str = "adaptive",
) -> dict[str, Any]:
    """纯内存个人认知投射（<8ms）：全章按段落偏移精准映射，绝不截断前 28 词，绝不给日常高频词乱糊假名。"""
    if aid_mode == "off":
        return {
            "inline_cues": [],
            "furigana_cues": [],
            "lookup": {},
            "concepts": [],
            "chapter_digest": digest or {},
            "genre": genre,
            "stats": {"misread_count": 0, "furigana_count": 0, "redundant_suppressed": 0},
        }

    lex_map: dict[tuple[str, str], dict[str, Any]] = profile.get("lexicon") or {}
    gram_map: dict[str, dict[str, Any]] = profile.get("grammar") or {}
    conc_map: dict[str, dict[str, Any]] = profile.get("concepts") or {}
    sem_passages = {
        (int(p.get("p_idx", -1)), str(p.get("anchor") or p.get("surface") or "")): p
        for p in ((semantic or {}).get("passages") or [])
        if isinstance(p, dict)
    }

    inline_cues: list[dict[str, Any]] = []
    furigana_cues: list[dict[str, Any]] = []
    lookup: dict[str, dict[str, Any]] = {}
    redundant_suppressed = 0

    # 1. 全章词汇与汉字读音/词义双通道分流
    for tok in lexical.get("tokens") or []:
        surf = str(tok.get("surface") or "").strip()
        lemma = str(tok.get("lemma") or surf).strip()
        if not surf:
            continue
        p_entry = lex_map.get((lang, lemma)) or lex_map.get((lang, surf))
        is_drift = bool(tok.get("semantic_drift"))
        m_state = (p_entry or {}).get("meaning_state") or (
            "kanji_inferred" if tok.get("kanji_transparent") else "unknown"
        )
        tok_common = bool(tok.get("reading_common")) or (
            not is_drift and (
                str(tok.get("jlpt") or "").upper() in ("N5", "N4", "N3")
                or (tok.get("freq_rank") is not None and int(tok["freq_rank"]) <= 4500 and float(tok.get("zipf") or 0.0) >= 3.85)
                or float(tok.get("zipf") or 0.0) >= 3.90
            )
        )
        r_state = (p_entry or {}).get("reading_state") or (
            "known" if (tok.get("has_publisher_ruby") or not tok.get("has_kanji") or tok_common) else "uncertain"
        )
        locked = bool(p_entry and p_entry.get("user_locked"))
        reading = (p_entry or {}).get("reading") or tok.get("reading") or ""

        if locked or (m_state in ("recognized", "mastered") and not is_drift and not (p_entry and p_entry.get("needs_verification"))):
            redundant_suppressed += 1

        # 按需假名注音（覆盖全章所有段落！smart 模式下严格按文库本级克制，过滤日常 N5–N3 高频汉字词与原书自带 <ruby> 的出现点）
        if lang == "ja" and tok.get("has_kanji") and reading and surf != reading and not reading_nlp.has_kanji(reading):
            want_furi = (
                furigana_mode == "all"
                or (
                    furigana_mode == "smart"
                    and r_state in ("unknown", "uncertain")
                    and not locked
                    and (not tok_common or (p_entry is not None and p_entry.get("reading_state") in ("unknown", "uncertain")))
                )
            )
            if want_furi:
                raw_occs = tok.get("occurrences") or [[int(tok.get("p_idx", 0)), int(tok.get("offset", 0)), 1 if tok.get("has_publisher_ruby") else 0]]
                # 只对原书本身没有 <ruby> 的出现点标假名；每词在整章里按段首次出现最多标 6 处，避免同一高频词刷屏
                clean_occs: list[list[int]] = []
                seen_p: set[int] = set()
                for occ in raw_occs:
                    op, ooff = int(occ[0]), int(occ[1])
                    ohas_pub = bool(occ[2]) if len(occ) > 2 else False
                    if ohas_pub or op in seen_p:
                        continue
                    seen_p.add(op)
                    clean_occs.append([op, ooff])
                    if len(clean_occs) >= 6:
                        break
                if clean_occs and len(furigana_cues) < 260:
                    furigana_cues.append({
                        "surface": surf,
                        "lemma": lemma,
                        "reading": reading,
                        "p_idx": clean_occs[0][0],
                        "offset": clean_occs[0][1],
                        "occurrences": clean_occs,
                        "meaning_known": m_state in ("kanji_inferred", "context_inferred", "recognized", "mastered"),
                    })

        if surf not in lookup:
            lookup[surf] = format_word_lookup_entry(tok, profile=profile, lang=lang)

    # 2. 句法与高危误读风险投射（保持文学版面克制，绝不把文学书画成试卷）
    genre_cap = 0 if genre == "casual" else (10 if genre == "literature" else (16 if genre in ("philosophy", "stem_academic") else 12))
    candidate_cues: list[dict[str, Any]] = []
    existing_cue_anchors: set[tuple[int, str]] = set()

    # 优先纳入深度语义编译产出的锚点线索（不靠单书硬编码，任何书籍由深层模型识别的真难句/歧义锚点均优先呈现）
    for p in (semantic or {}).get("passages") or []:
        if not isinstance(p, dict):
            continue
        anchor = str(p.get("anchor") or "").strip()
        sent = str(p.get("sentence") or "").strip()
        p_idx = int(p.get("p_idx", 0))
        if not anchor or not p.get("l2_syntax") or (p_idx, anchor) in existing_cue_anchors:
            continue
        lex_state = lex_map.get((lang, anchor))
        if lex_state and (lex_state.get("user_locked") or lex_state.get("meaning_state") in ("recognized", "mastered")):
            redundant_suppressed += 1
            continue
        candidate_cues.append({
            "id": f"sem:{p_idx}:{anchor[:16]}",
            "kind": "semantic_anchor",
            "p_idx": p_idx,
            "offset": 0,
            "surface": anchor,
            "sentence": sent,
            "pattern_key": str(p.get("pattern_key") or "semantic_deep"),
            "l1": str(p.get("l1_gloss") or anchor),
            "l2": str(p.get("l2_syntax") or ""),
            "l3": str(p.get("l3_context") or ""),
            "l4": str(p.get("l4_thought") or ""),
        })
        existing_cue_anchors.add((p_idx, anchor))

    # 句法陷阱优先于单词漂移提示；具体逻辑反转陷阱优先于泛化长定语提示，避免重叠乱标
    def _cue_rank(c: dict[str, Any]) -> tuple[int, int, int]:
        knd = str(c.get("kind") or "")
        pk = str(c.get("pattern_key") or "")
        if knd in ("syntax_trap", "grammar"):
            tier = 1 if pk == "ja.multilayer_modifier" else 0
        else:
            tier = 2
        return (tier, int(c.get("p_idx", 0)), int(c.get("offset", 0)))

    sorted_lex_cues = sorted(lexical.get("misread_cues") or [], key=_cue_rank)
    for cue in sorted_lex_cues:
        surf = str(cue.get("surface") or "").strip()
        pkey = str(cue.get("pattern_key") or "")
        p_idx = int(cue.get("p_idx", 0))
        offset = int(cue.get("offset", 0))
        if not surf or (p_idx, surf) in existing_cue_anchors:
            continue
        gram_state = gram_map.get(pkey)
        lex_state = lex_map.get((lang, surf))
        if (gram_state and (gram_state.get("user_locked") or gram_state.get("misread_risk") == "low")) or (
            lex_state and (lex_state.get("user_locked") or lex_state.get("meaning_state") in ("recognized", "mastered"))
        ):
            redundant_suppressed += 1
            continue

        sem_hit = sem_passages.get((p_idx, surf)) or sem_passages.get((p_idx, str(cue.get("sentence") or "")))
        l2_text = str((sem_hit or {}).get("l2_syntax") or cue.get("explain") or "")
        l3_text = str((sem_hit or {}).get("l3_context") or "")
        l4_text = str((sem_hit or {}).get("l4_thought") or "")

        candidate_cues.append({
            "id": f"cue:{p_idx}:{offset}:{pkey}:{surf[:12]}",
            "kind": cue.get("kind") or "misread",
            "p_idx": p_idx,
            "offset": offset,
            "surface": surf,
            "sentence": cue.get("sentence") or "",
            "pattern_key": pkey,
            "l1": cue.get("short") or cue.get("gloss") or surf,
            "l2": l2_text,
            "l3": l3_text,
            "l4": l4_text,
        })
        existing_cue_anchors.add((p_idx, surf))

        # 合并至查词索引
        for key_str in (surf, cue.get("sentence") or ""):
            ks = str(key_str).strip()
            if not ks:
                continue
            existing = lookup.get(ks) or {
                "target_kind": "grammar" if pkey.startswith(("ja.", "en.", "zh.")) else "lexicon",
                "target_key": pkey or surf,
                "lang": lang,
                "surface": ks,
                "reading": cue.get("reading") or "",
                "l1": cue.get("short") or cue.get("gloss") or ks[:30],
                "l2": l2_text,
                "l3": l3_text,
                "l4": l4_text,
            }
            if l2_text and not existing.get("l2"):
                existing["l2"] = l2_text
            if l3_text and not existing.get("l3"):
                existing["l3"] = l3_text
            if l4_text and not existing.get("l4"):
                existing["l4"] = l4_text
            lookup[ks] = existing

    # 每段最多 2 条不同且不重叠锚点的行内虚点线（保持文学版面呼吸感）；超过上限时跨全章均匀抽样
    per_para_cues: list[dict[str, Any]] = []
    para_cue_surfs: dict[int, list[str]] = {}
    for c in candidate_cues:
        surfs = para_cue_surfs.setdefault(c["p_idx"], [])
        if len(surfs) >= 2:
            continue
        if any(c["surface"] in prev or prev in c["surface"] for prev in surfs):
            continue
        surfs.append(c["surface"])
        per_para_cues.append(c)
    if genre_cap > 0:
        if len(per_para_cues) <= genre_cap:
            inline_cues = per_para_cues
        else:
            step = len(per_para_cues) / genre_cap
            inline_cues = [per_para_cues[int(i * step)] for i in range(genre_cap)]

    # 3. 跨语言共享概念 8 阶适配
    concepts_out: list[dict[str, Any]] = []
    for cm in lexical.get("concepts") or []:
        ckey = cm.get("concept_key") or ""
        c_prof = conc_map.get(ckey) or {}
        tier = _concept_tier(c_prof)
        if tier in ("deep", "core_known_nuance_needed"):
            note = next((e.get("note") for e in reversed(c_prof.get("evidence") or []) if isinstance(e, dict) and e.get("note")), "")
            tailored = note or f"已掌握基础核心：跳过入门定义，直接聚焦文本中的具体边界与张力（{c_prof.get('domain') or '思想脉络'}）。"
        elif tier == "partial":
            tailored = f"概念边界待深化（{c_prof.get('canonical_label') or cm.get('label')}）：聚焦区分相近对立概念，不从零科普。"
        else:
            tailored = f"结合当前段落脉络切入「{cm.get('label')}」。"
        concepts_out.append({
            "concept_key": ckey,
            "label": cm.get("label") or c_prof.get("canonical_label") or ckey,
            "surface": cm.get("surface") or "",
            "p_idx": int(cm.get("p_idx", 0)),
            "tier": tier,
            "knows_term": bool(c_prof.get("knows_term")),
            "understands_core": bool(c_prof.get("understands_core")),
            "can_distinguish": bool(c_prof.get("can_distinguish")),
            "tailored_guidance": tailored,
        })
        surf_c = str(cm.get("surface") or "").strip()
        if surf_c:
            cur_lu = lookup.get(surf_c) or {
                "target_kind": "concept", "target_key": ckey, "lang": lang, "surface": surf_c,
                "l1": cm.get("label") or surf_c, "l2": "", "l3": "", "l4": "",
            }
            cur_lu["target_kind"] = "concept"
            cur_lu["target_key"] = ckey
            cur_lu["l3"] = tailored if not cur_lu.get("l3") else f"{cur_lu['l3']}\n{tailored}"
            cur_lu["concept_tier"] = tier
            lookup[surf_c] = cur_lu

    # 4. 注入深度语义分析段落 + 历史现查回写缓存
    for p in (semantic or {}).get("passages") or []:
        if not isinstance(p, dict):
            continue
        sent = str(p.get("sentence") or "").strip()
        if not sent:
            continue
        entry = {
            "target_kind": str(p.get("target_kind") or "grammar"),
            "target_key": str(p.get("pattern_key") or "passage"),
            "lang": lang,
            "surface": sent[:80],
            "p_idx": int(p.get("p_idx", 0)),
            "l1": str(p.get("l1_gloss") or ""),
            "l2": str(p.get("l2_syntax") or ""),
            "l3": str(p.get("l3_context") or ""),
            "l4": str(p.get("l4_thought") or ""),
        }
        lookup[sent] = entry
        anchor = str(p.get("anchor") or "").strip()
        if anchor and anchor not in lookup:
            lookup[anchor] = {**entry, "surface": anchor}

    for q_key, cached in (explained_cache or {}).items():
        if isinstance(cached, dict) and q_key:
            lookup[q_key] = cached

    return {
        "inline_cues": inline_cues,
        "furigana_cues": furigana_cues,
        "lookup": lookup,
        "concepts": concepts_out,
        "chapter_digest": digest or {},
        "genre": genre,
        "stats": {
            "misread_count": len(inline_cues),
            "furigana_count": len(furigana_cues),
            "redundant_suppressed": redundant_suppressed,
        },
    }


_SENTENCE_PUNCT_RE = re.compile(r"[。！？!?；;，,、.\n]")


def _is_sentence_like(q: str) -> bool:
    return len(q) > 14 or (" " in q and len(q.split()) >= 3) or bool(_SENTENCE_PUNCT_RE.search(q))


def match_selection_from_lookup(
    quote: str,
    lookup: dict[str, dict[str, Any]],
    *,
    concept_hits: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """精准选区匹配：
    - 单词/短词选区：只匹配精确词条或长度相当的短词（绝不被 80 字无关长句抢答）；
    - 整句/长段选区：只匹配精确整句或重叠率 >= 0.65 的预编译难句（绝不被句内一个 2 字词敷衍）。
    """
    q = " ".join(str(quote or "").split()).strip()
    if not q or not isinstance(lookup, dict):
        return None
    if q in lookup:
        return lookup[q]

    sentence_mode = _is_sentence_like(q)
    best: tuple[float, dict[str, Any]] | None = None

    for k, v in lookup.items():
        if not k:
            continue
        if sentence_mode:
            # 整句选区：只允许命中同样是长句/高重叠的条目
            if len(k) < max(10, int(len(q) * 0.55)):
                continue
            if k in q or q in k:
                overlap = min(len(k), len(q)) / max(len(k), len(q))
                if overlap >= 0.60 and (best is None or overlap > best[0]):
                    best = (overlap, v)
        else:
            # 单词选区：只允许命中精确词、词形接近或词典短语，拒绝命中一整句长文
            if _is_sentence_like(k) and len(k) > len(q) * 2.2:
                continue
            if k == q:
                return v
            if k in q or q in k:
                overlap = min(len(k), len(q)) / max(len(k), len(q))
                if overlap >= 0.60 and (best is None or overlap > best[0]):
                    best = (overlap, v)

    if best is not None:
        return best[1]

    if not sentence_mode:
        for c in concept_hits or []:
            surf = str(c.get("surface") or "").strip()
            if surf and (surf == q or (len(surf) >= 2 and (surf in q or q in surf) and min(len(surf), len(q)) / max(len(surf), len(q)) >= 0.6)):
                return {
                    "target_kind": "concept",
                    "target_key": str(c.get("concept_key") or ""),
                    "surface": surf,
                    "l1": str(c.get("label") or surf),
                    "l2": "",
                    "l3": str(c.get("tailored_guidance") or ""),
                    "l4": "",
                }
    return None


def build_profile_summary(profile: dict[str, Any], *, include_detail: bool = False) -> dict[str, Any]:
    """生成可供用户查看与虹夏参考的个人认知画像透明摘要（绝不输出虚假等级分数）。"""
    lex = list((profile.get("lexicon") or {}).values())
    conc = list((profile.get("concepts") or {}).values())
    gram = list((profile.get("grammar") or {}).values())
    locked = [it for it in lex if it.get("user_locked")]
    kanji_only_reading = [it for it in lex if it.get("meaning_state") == "kanji_inferred" and it.get("reading_state") in ("unknown", "uncertain")]
    needs_ver = [it for it in lex if it.get("needs_verification")]
    out: dict[str, Any] = {
        "ok": True,
        "dict_status": reading_dict.dict_status(),
        "languages": {
            "ja": {
                "tracked_words": sum(1 for it in lex if it.get("lang") == "ja"),
                "user_locked": [{"lemma": it["lemma"], "note": it["note"]} for it in locked if it.get("lang") == "ja"],
                "kanji_known_reading_gap_count": len(kanji_only_reading),
                "verification_pending_count": sum(1 for it in needs_ver if it.get("lang") == "ja"),
                "high_misread_patterns": [g["label"] for g in gram if g.get("lang") == "ja" and g.get("misread_risk") == "high"],
            },
            "zh": {"tracked_words": sum(1 for it in lex if it.get("lang") == "zh")},
            "en": {
                "measured": bool(profile.get("en_measured")),
                "tracked_words": sum(1 for it in lex if it.get("lang") == "en"),
                "note": "已有真实阅读观测样本" if profile.get("en_measured") else "尚未采集足够真实英文阅读样本，待阅读中自然沉淀",
            },
        },
        "concepts": [
            {
                "concept_key": c["concept_key"],
                "label": c["canonical_label"],
                "domain": c["domain"],
                "tier": _concept_tier(c),
                "knows_term": bool(c.get("knows_term")),
                "understands_core": bool(c.get("understands_core")),
                "can_apply": bool(c.get("can_apply")),
                "can_distinguish": bool(c.get("can_distinguish")),
                "can_critique": bool(c.get("can_critique")),
            }
            for c in conc
        ],
    }
    if include_detail:
        out["lexicon_items"] = [
            {
                "lang": it["lang"],
                "lemma": it["lemma"],
                "reading": it.get("reading") or "",
                "meaning_state": it.get("meaning_state") or "unknown",
                "reading_state": it.get("reading_state") or "unknown",
                "needs_verification": bool(it.get("needs_verification")),
                "user_locked": bool(it.get("user_locked")),
                "note": it.get("note") or "",
            }
            for it in sorted(lex, key=lambda x: (x.get("lang", ""), not bool(x.get("user_locked")), not bool(x.get("needs_verification")), x.get("lemma", "")))[:120]
        ]
        out["grammar_items"] = [
            {
                "lang": g["lang"],
                "pattern_key": g["pattern_key"],
                "label": g["label"],
                "state": g["state"],
                "misread_risk": g["misread_risk"],
                "user_locked": bool(g.get("user_locked")),
                "note": g.get("note") or "",
            }
            for g in gram
        ]
    return out
