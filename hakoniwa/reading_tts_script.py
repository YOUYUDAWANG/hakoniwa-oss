"""箱庭听书单章多角色剧本分角引擎、全书角色配音记忆与语种默认方案。

设计边界：
1. 严格单章隔离：每次分角只读当前章节句表，绝不偷看后文（严守防剧透原则）；
2. 一次分角、永久缓存：按章节文本内容哈希缓存至 `~/.hakoniwa/books/tts_cache/script_*.json`，二次重听 <2ms；
3. 跨章声线记忆：同一本书的角色名→声线映射存在 PG `settings`（`books.tts_cast.<book_id>`），手动改角永不被覆盖；
4. 离线/无模型优雅兜底：零延迟确定性规则分角（识别说话人线索与相邻对话交替），永不阻塞起播。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from typing import Any

import asyncpg

from . import books, reading_compile, reading_tts_presets, viewer
from .brain.llm import LLM, LLMError, load_config
from .config import Settings
from .seal import Sealer

log = logging.getLogger("hakoniwa.reading_tts_script")

TTS_DEFAULTS_SETTINGS_KEY = "books.tts_defaults"
_MAX_SCRIPT_SENTENCES = 1200
ALLOWED_EMOTION_TAGS = frozenset({
    "whispering", "sighing", "excited", "nervous",
    "sad", "angry", "laughing", "soft",
})
_EMOTION_ALIASES: dict[str, str] = {
    "whisper": "whispering",
    "sigh": "sighing",
    "laugh": "laughing",
    "chuckle": "laughing",
    "gentle": "soft",
    "tender": "soft",
    "happy": "excited",
    "joyful": "excited",
    "anxious": "nervous",
    "scared": "nervous",
    "crying": "sad",
    "sorrow": "sad",
    "furious": "angry",
    "shouting": "angry",
}


def _normalize_emotion_tag(raw: Any) -> str:
    tag = str(raw or "").strip().lower().strip("[]<> ")
    if not tag:
        return ""
    tag = _EMOTION_ALIASES.get(tag, tag)
    return tag if tag in ALLOWED_EMOTION_TAGS else ""

_JA_MALE_END_RE = re.compile(r"(?:だぜ|だぞ|だろ(?:う)?|俺|オレ|僕|ボク|おい|なあ|じゃねえ|頼むよ|すまん)[。！？!?\s」』]*$")
_JA_FEMALE_END_RE = re.compile(r"(?:わよ|わね|かしら|なのよ|だわ|あたし|わたし|ねえ|なのね|ますわ)[。！？!?\s」』]*$")
_ZH_MALE_CUE_RE = re.compile(r"(?:老兄|兄弟|哥们|小子|老夫|俺|老子)")
_ZH_FEMALE_CUE_RE = re.compile(r"(?:人家|讨厌啦|姐姐|妹妹|姑娘|小姐)")
_SPEAKER_TAG_RE = re.compile(
    r"(?:^|[。！？!?\n])([\u4e00-\u9fff\u3040-\u30ffA-Za-z]{1,8})(?:[はがも](?:言|答|訊|聞|尋|叫|呟|囁|つぶや|ささや)|说道|问道|答道|笑道|喊道|低声说|[说问答喊][：:])"
)
_QUOTE_OPENERS = {"「": "」", "『": "』", "“": "”"}
_SENTENCE_SPLIT_RE = re.compile(r"[^。！？!?\n]+(?:[。！？!?]+[」』”’\"'）)》】]*|\n)?")
_SPEECH_TAG_NEAR_RE = re.compile(
    r"(?:と言[っいうわえ]|と答[え]|と尋[ね]|と聞[いく]|と叫[んぶ]|と呟[いく]|とつぶや|と話[しす]|と語[っる]|と笑[っう]|と返[しす]|と訊[いく]|と囁[いく]|とささや|と怒鳴|と言いかけ|说道|问道|笑道|答道|喊道|叹道|低声说|轻声说|冷声说|说[：:]|问[：:]|答[：:]|喊[：:])"
)
_INLINE_AFTER_CLAUSE_RE = re.compile(
    r"^(?:と(?:いう|いっ|思|おも|言|い|答|尋|聞|叫|呟|つぶや|話|語|笑|返|訊|囁|ささや|怒鳴|感|かん|考|かんが|書|か|呼|よ|見|み|き|は|も|の|だけ)|って|なんて|[のをがはにでもか、，,])"
)
_BEFORE_CHINESE_INTRO_RE = re.compile(r"(?:说道|问道|笑道|答道|喊道|叹道|低声说|轻声说|冷声说|[说问答喊道])[，,：:]$")
_DASH_RUN_RE = re.compile(r"[—―─]{2,}")
_HAS_JA_KANA_RE = re.compile(r"[\u3041-\u3096\u309d-\u309f\u30a1-\u30fa\u30fd-\u30ff\uff66-\uff9f]")
_CJK_ANY_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
_READABLE_CHAR_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fffA-Za-z0-9]")
_FOOTNOTE_BRACKET_RE = re.compile(r"[\[\〔]\s*\d{1,3}\s*[\]\〕]")
_FOOTNOTE_NOTE_RE = re.compile(r"[【（(]\s*(?:注|註)\s*\d{1,3}\s*[】）)]")
_FOOTNOTE_SUP_RE = re.compile(r"[①-⑳⑴-⒇¹²³⁴⁵⁶⁷⁸⁹⁰]+")
_FOOTNOTE_KOME_RE = re.compile(r"※\s*\d{1,3}")
_URL_RE = re.compile(r"\b(?:https?://|www\.)\S+", re.IGNORECASE)
_INLINE_ROMAN_REF_RE = re.compile(
    r"(?:(?:比较|参见|另见|亦见|见|cf\.?|ibid\.?)\s*)?[IVXLCDM]{1,6}\s*\.\s*\d+"
    r"(?:\s*[—–\-~～]\s*\d+)?(?:\s*[,，]\s*(?:(?:比较|参见|cf\.?)\s*)?(?:[IVXLCDM]{1,6}\s*\.\s*)?\d+"
    r"(?:\s*[—–\-~～]\s*\d+)?)*\s*",
    re.IGNORECASE,
)
_CJK_OR_NOISE_JA_PARTICLES = frozenset({"で", "に", "を", "は", "が", "と", "も", "の", "へ", "や", "か", "ね", "よ", "な", "わ"})
_SPEAKER_PLACEHOLDERS = frozenset({"角色a", "角色b", "角色c", "角色 a", "角色 b", "角色 c", "男声", "女声", "少年", "少女", "旁白"})
_SPEAKER_PRONOUNS = frozenset({"わたし", "私", "僕", "俺", "あたし", "自分", "わたくし", "オレ", "ボク"})
_SPEAKER_BAD_PUNCT_RE = re.compile(r"[。！？!?、，,「」『』（）()…—]")
_SPEAKER_BAD_PREFIX_RE = re.compile(r"^(?:だけど|しかし|けれど|そして|だから|なぜだか|わたしの|僕の|俺の|その|この|あの)")
_SPEAKER_BAD_SUFFIX_RE = re.compile(r"(?:ない|だった|ていた|ている|から|けど|ので|のに)$")


def is_valid_speaker_name(raw: Any) -> bool:
    """校验角色名，过滤占位符、单字助词、代词及旧版分角误收入的正文句子残片。"""
    nm = " ".join(str(raw or "").split()).strip()
    if not nm or len(nm) > 16:
        return False
    if nm.casefold() in _SPEAKER_PLACEHOLDERS:
        return False
    if nm in _CJK_OR_NOISE_JA_PARTICLES or nm in _SPEAKER_PRONOUNS:
        return False
    if _SPEAKER_BAD_PUNCT_RE.search(nm):
        return False
    if _SPEAKER_BAD_PREFIX_RE.search(nm) or _SPEAKER_BAD_SUFFIX_RE.search(nm):
        return False
    return True


def _is_academic_citation_paren(inner: str) -> bool:
    s = str(inner or "").strip()
    if not s:
        return True
    has_cue = re.search(
        r"(?:^|[\s,，;；(（])(?:[IVXLCDM]{1,6}\s*\.\s*\d|cf\.?|ibid\.?|op\.?\s*cit\.?|pp?\.?\s*\d|vols?\.?\s*\d|ch(?:ap)?\.?\s*[\dIVX]+|比较|参见|另见|亦见|见\s*第|同上|第\s*\d+\s*[—–\-~～]?\s*\d*\s*页)",
        s,
        re.IGNORECASE,
    )
    if not has_cue:
        return False
    stripped = re.sub(r"(?:op\.?\s*cit\.?|et\s+seq\.?|ibid\.?|cf\.?|pp?\.?|vols?\.?|ch(?:ap)?\.?|sec\.?|no\.?)", "", s, flags=re.I)
    stripped = re.sub(r"(?:比较|参见|另见|亦见|见|同上|原注|注|第|页|卷|章|节)", "", stripped)
    stripped = re.sub(r"\b[IVXLCDM]{1,6}\b", "", stripped)
    stripped = re.sub(r"[\d.,;:—–\-~～/\s，；：、（）()]", "", stripped)
    return len(stripped) == 0


def _book_cast_key(book_id: int) -> str:
    return f"books.tts_cast.{int(book_id)}"


def _normalize_engine_key(model: str) -> str:
    m = str(model or "").strip().lower()
    if m in ("edge", "edge-tts", "edge_tts", "edge-neural", "microsoft", "ms-edge"):
        return reading_tts_presets.EDGE_TTS_MODEL
    return "fish-audio"


async def load_tts_defaults(conn: asyncpg.Connection) -> dict[str, Any]:
    row = await conn.fetchrow("SELECT value FROM settings WHERE key=$1", TTS_DEFAULTS_SETTINGS_KEY)
    base: dict[str, Any] = {"ja": {}, "zh": {}, "en": {}, "cast_pool": []}
    if not row or not row["value"]:
        return base
    try:
        raw = json.loads(row["value"])
        if not isinstance(raw, dict):
            return base
    except ValueError:
        return base
    for lang in ("ja", "zh", "en"):
        item = raw.get(lang)
        if isinstance(item, dict):
            base[lang] = {
                "model": str(item.get("model") or "s3-pro-free")[:40],
                "voice": str(item.get("voice") or "")[:120],
                "rate": max(0.75, min(2.0, float(item.get("rate") or 1.0))),
                "dual_voice": bool(item.get("dual_voice", True)),
                "multi_voice": bool(item.get("multi_voice", True)),
                "dialogue_voice": str(item.get("dialogue_voice") or "")[:120],
                "emotion_tags": bool(item.get("emotion_tags", True)),
            }
    pool = raw.get("cast_pool")
    if isinstance(pool, list):
        base["cast_pool"] = [str(x).strip()[:120] for x in pool if str(x).strip()][:80]
    return base


async def save_tts_defaults(
    conn: asyncpg.Connection,
    *,
    lang: str = "",
    profile: dict[str, Any] | None = None,
    cast_pool: list[str] | None = None,
    actor: str = "owner",
) -> dict[str, Any]:
    if not viewer.writes_allowed():
        raise books.BooksError("只读旁观模式不能修改听书默认方案")
    cur = await load_tts_defaults(conn)
    clean_lang = str(lang or "").strip().lower()[:2]
    if clean_lang in ("ja", "zh", "en") and isinstance(profile, dict):
        cur[clean_lang] = {
            "model": str(profile.get("model") or cur[clean_lang].get("model") or "s3-pro-free")[:40],
            "voice": str(profile.get("voice") if "voice" in profile else cur[clean_lang].get("voice", ""))[:120],
            "rate": max(0.75, min(2.0, float(profile.get("rate") or cur[clean_lang].get("rate") or 1.0))),
            "dual_voice": bool(profile.get("dual_voice", cur[clean_lang].get("dual_voice", True))),
            "multi_voice": bool(profile.get("multi_voice", cur[clean_lang].get("multi_voice", True))),
            "dialogue_voice": str(
                profile.get("dialogue_voice") if "dialogue_voice" in profile else cur[clean_lang].get("dialogue_voice", "")
            )[:120],
            "emotion_tags": bool(profile.get("emotion_tags", cur[clean_lang].get("emotion_tags", True))),
        }
    if cast_pool is not None:
        seen: set[str] = set()
        clean_pool: list[str] = []
        for x in cast_pool:
            s = str(x or "").strip()[:120]
            if s and s not in seen:
                seen.add(s)
                clean_pool.append(s)
        cur["cast_pool"] = clean_pool[:80]

    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
           ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
        TTS_DEFAULTS_SETTINGS_KEY,
        json.dumps(cur, ensure_ascii=False),
        actor,
    )
    return cur


async def load_book_cast_store(conn: asyncpg.Connection, book_id: int) -> dict[str, Any]:
    row = await conn.fetchrow("SELECT value FROM settings WHERE key=$1", _book_cast_key(book_id))
    return _decode_cast(row["value"] if row else "")


def _decode_cast(value: str) -> dict[str, Any]:
    empty: dict[str, Any] = {"fish-audio": {}, "edge-neural": {}, "manual": {}, "traits": {}}
    if not value:
        return empty
    try:
        raw = json.loads(value)
        if not isinstance(raw, dict):
            return empty
    except ValueError:
        return empty
    for eng in ("fish-audio", "edge-neural"):
        if isinstance(raw.get(eng), dict):
            empty[eng] = {
                str(k): str(v)
                for k, v in raw[eng].items()
                if is_valid_speaker_name(k) and str(v or "").strip()
            }
    if isinstance(raw.get("manual"), dict):
        empty["manual"] = {
            str(ek): [str(x) for x in xs if is_valid_speaker_name(x)]
            for ek, xs in raw["manual"].items()
            if isinstance(xs, list)
        }
    if isinstance(raw.get("traits"), dict):
        empty["traits"] = {
            str(k): v
            for k, v in raw["traits"].items()
            if is_valid_speaker_name(k) and isinstance(v, dict)
        }
    return empty


async def _previous_cast(conn: asyncpg.Connection, rec: dict, engine: str) -> dict[str, str]:
    """只沿书架同一作品向前找。旧版无身份标记的自动分角可能是整段旁白，不跨卷。"""
    series = rec.get("series")
    if not series or series["volume"] <= 1:
        return {}
    rows = await conn.fetch(
        """SELECT b.title, b.authors, s.value FROM book_downloads b
           JOIN settings s ON s.key = 'books.tts_cast.' || b.id::text
           WHERE b.language = $1 ORDER BY b.id""", rec["language"])
    prior = []
    for row in rows:
        hint = books._series_hint(row["title"], row["authors"])
        if hint and hint["key"] == series["key"] and hint["volume"] < series["volume"]:
            prior.append((hint["volume"], _decode_cast(row["value"])))
    result = {}
    for _, store in sorted(prior, key=lambda item: item[0]):
        for name, voice in store[engine].items():
            if name in store["manual"].get(engine, []) or store["traits"].get(name, {}).get("named"):
                result[name] = voice
    return result


async def _write_book_cast_store(
    conn: asyncpg.Connection,
    book_id: int,
    store: dict[str, Any],
    *,
    actor: str = "owner",
) -> None:
    if not viewer.writes_allowed():
        return
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
           ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
        _book_cast_key(book_id),
        json.dumps(store, ensure_ascii=False),
        actor,
    )


async def update_book_tts_cast(
    conn: asyncpg.Connection,
    book_id: int,
    *,
    model: str = "s3-pro-free",
    speaker: str = "",
    voice_id: str = "",
    reset: bool = False,
    actor: str = "owner",
) -> dict[str, Any]:
    if not viewer.writes_allowed():
        raise books.BooksError("只读旁观模式不能修改角色配音表")
    eng = _normalize_engine_key(model)
    async with conn.transaction():
        await conn.fetchval("SELECT id FROM book_downloads WHERE id=$1 FOR UPDATE", book_id)
        store = await load_book_cast_store(conn, book_id)
        if reset:
            store[eng] = {}
            store["manual"][eng] = []
        else:
            spk = str(speaker or "").strip()[:40]
            vid = str(voice_id or "").strip()[:120]
            if not spk:
                raise books.BooksError("请指定要调整配音的角色名")
            if vid:
                store[eng][spk] = vid
                manual_list = list(store["manual"].get(eng) or [])
                if spk not in manual_list:
                    manual_list.append(spk)
                store["manual"][eng] = manual_list
            else:
                store[eng].pop(spk, None)
                store["manual"][eng] = [x for x in (store["manual"].get(eng) or []) if x != spk]
        await _write_book_cast_store(conn, book_id, store, actor=actor)
    return {"ok": True, "book_id": int(book_id), "engine": eng, "cast": dict(store[eng])}


def _clean_input_sentences(raw: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in (raw or [])[:_MAX_SCRIPT_SENTENCES]:
        if not isinstance(item, dict):
            continue
        txt = " ".join(str(item.get("text") or "").split()).strip()
        if not txt:
            continue
        sid = int(item.get("id", len(out)))
        p_idx = int(item.get("p_idx", item.get("pIdx", 0)))
        is_dlg = bool(item.get("is_dialogue", item.get("isDialogue", False)))
        if not is_dlg and txt[:1] in ("「", "『", "“"):
            is_dlg = True
        out.append({"id": sid, "p_idx": p_idx, "text": txt[:400], "is_dialogue": is_dlg})
    return out


def heuristic_chapter_script(sentences: list[dict[str, Any]], *, lang: str = "ja") -> tuple[list[dict[str, Any]], dict[str, str]]:
    """零延迟确定性兜底分角：识别说话人线索、语尾性别与相邻段落轮流发言，避免所有人共用一嗓。"""
    assignments: dict[str, str] = {}
    speakers_meta: dict[str, dict[str, Any]] = {}
    last_speaker = ""
    last_dlg_p_idx: int | None = None
    turn_idx = 0
    fallback_slots = [
        ("角色A", "female", "female_gentle", "主要对话角色"),
        ("角色B", "male", "male_calm", "对手戏对话角色"),
        ("角色C", "female", "female_lively", "次要对话角色"),
    ]

    for i, s in enumerate(sentences):
        if not s["is_dialogue"]:
            continue
        txt = s["text"]
        p_idx = s["p_idx"]
        # 同段落连续对话句沿用同一说话人
        if last_dlg_p_idx == p_idx and last_speaker:
            assignments[str(s["id"])] = last_speaker
            continue

        chosen = ""
        gender = "neutral"
        arch = "female_gentle"
        trait = "对话角色"

        # 先看前后相邻旁白有没有明确的说话人名字
        for nbr in (i - 1, i + 1):
            if 0 <= nbr < len(sentences) and not sentences[nbr]["is_dialogue"]:
                m = _SPEAKER_TAG_RE.search(sentences[nbr]["text"])
                if m:
                    cand = m.group(1).strip()
                    if cand not in ("これ", "それ", "あれ", "こと", "もの", "とき", "そこ", "ここ", "みんな", "人们", "他们", "大家"):
                        chosen = cand
                        break

        if _JA_MALE_END_RE.search(txt) or (lang == "zh" and _ZH_MALE_CUE_RE.search(txt)):
            gender, arch = "male", "male_calm"
        elif _JA_FEMALE_END_RE.search(txt) or (lang == "zh" and _ZH_FEMALE_CUE_RE.search(txt)):
            gender, arch = "female", "female_gentle"

        if not chosen:
            slot = fallback_slots[turn_idx % len(fallback_slots)]
            if slot[0] == last_speaker:
                turn_idx += 1
                slot = fallback_slots[turn_idx % len(fallback_slots)]
            chosen, slot_gender, slot_arch, trait = slot
            if gender == "neutral":
                gender, arch = slot_gender, slot_arch
            turn_idx += 1
        elif gender == "neutral":
            gender, arch = ("male", "male_calm") if (len(speakers_meta) % 2 == 1) else ("female", "female_gentle")

        assignments[str(s["id"])] = chosen
        if chosen not in speakers_meta:
            speakers_meta[chosen] = {"name": chosen, "gender": gender, "archetype": arch, "trait": trait}
        last_speaker = chosen
        last_dlg_p_idx = p_idx

    return list(speakers_meta.values()), assignments


def _chunk_script_sentences(sentences: list[dict[str, Any]], *, max_chars: int = 4000, max_sents: int = 90) -> list[list[dict[str, Any]]]:
    chunks: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    acc = 0
    for s in sentences:
        cost = len(s["text"]) + 16
        if cur and (acc + cost > max_chars or len(cur) >= max_sents):
            chunks.append(cur)
            cur = []
            acc = 0
        cur.append(s)
        acc += cost
    if cur:
        chunks.append(cur)
    return chunks


async def _llm_tag_chapter_speakers(
    conn: asyncpg.Connection | None,
    sealer: Sealer | None,
    *,
    book_title: str,
    lang: str,
    sentences: list[dict[str, Any]],
    known_speakers: list[str],
    transport: Any = None,
    llm_cfg: Any = None,
) -> tuple[list[dict[str, Any]], dict[str, str], dict[str, str]] | None:
    cfg = llm_cfg
    if cfg is None:
        if sealer is None or conn is None:
            return None
        try:
            cfg = await load_config(conn, sealer)
        except Exception:
            return None
    if not getattr(cfg, "ready", False):
        return None
    model = cfg.model_fast or cfg.model_deep
    if not model:
        return None

    chunks = _chunk_script_sentences(sentences)
    if not chunks:
        return None

    sys_prompt = (
        "你是有声书剧本分角导演。严格只根据给出的单章台词与旁白上下文，判断每条带 [D] 标记的对话句是谁说的。\n"
        "严禁编造正文未出现的角色；未知路人可用简洁称谓（如「男客」「店员」）。同一人必须前后统一称呼。\n"
        "只对明确的有名人物填 named=true，使用人物表中的统一姓名。路人、代词、称谓不算人名。"
        "文学、写实作品或需要日常自然表演的人物标 natural=true，偏好朴素朗读声线。"
        "仅当确信有动画改编且知道其日本声优时填 voice_actor 的日文全名，否则留空。\n"
        "只返回严格 JSON：{\"speakers\":[{\"name\":\"角色名\",\"gender\":\"female|male|neutral\","
        "\"archetype\":\"female_young|female_lively|female_gentle|female_calm|female_cool|female_mature|"
        "male_teen|male_young|male_calm|male_mature|male_deep|male_elder|robot_flat|child\","
        "\"named\":true,\"natural\":false,\"voice_actor\":\"\",\"trait\":\"6字内声音气质\"}],\"lines\":{\"句子ID\":\"角色名\"},"
        "\"emotions\":{\"句子ID\":\"whispering|sighing|excited|nervous|sad|angry|laughing|soft\"}}。\n"
        "注意：\n"
        "1. lines 只包含带 [D] 的对话句 ID，不要包含旁白 [N]。\n"
        "2. emotions 必须极其克制：对白按原文表现。轻小说 [N] 旁白若是第一人称内心独白、吐槽、反问、迟疑，可按语境给少量关键句加 soft、sighing、nervous 等；不要把被描述人物的情绪转移给旁白。普通叙述、景物说明留白，严肃文学从简。\n"
        "3. 遇到第一人称（「私」「僕」「俺」「あたし」「我」）的对话时，请依据本章上下文与已知人物表还原说话人的真实姓名，不要直接标成「私」或「我」，避免交替视角章节跨章撞名。"
    )

    merged_speakers: dict[str, dict[str, Any]] = {}
    merged_lines: dict[str, str] = {}
    merged_emotions: dict[str, str] = {}
    discovered = list(known_speakers[:16])

    llm = LLM(cfg, transport=transport, purpose="books.tts_script", interactive=False)
    try:
        for idx, chunk in enumerate(chunks[:10]):
            dlg_ids = {str(s["id"]) for s in chunk if s["is_dialogue"]}
            chunk_ids = {str(s["id"]) for s in chunk}
            body_lines = [
                f"{s['id']}|{'D' if s['is_dialogue'] else 'N'}|{s['text'][:240]}"
                for s in chunk
            ]
            hint = f"已知人物（同名请沿用）：{', '.join(discovered[:16])}\n" if discovered else ""
            user_msg = (
                f"书名：《{book_title}》 语种：{lang}（第 {idx + 1}/{len(chunks)} 片段）\n"
                f"{hint}句表（格式：ID|D对话或N旁白|文本）：\n" + "\n".join(body_lines)
            )
            reply = await llm.chat(model, sys_prompt, [{"role": "user", "content": user_msg}], [], max_tokens=2200)
            parsed = reading_compile.parse_loose_json(reply.text)
            if not isinstance(parsed, dict):
                continue
            for sp in (parsed.get("speakers") or [])[:20]:
                if not isinstance(sp, dict):
                    continue
                nm = str(sp.get("name") or "").strip()[:32]
                if not nm or nm == "旁白":
                    continue
                if nm not in merged_speakers:
                    merged_speakers[nm] = {
                        "name": nm,
                        "gender": str(sp.get("gender") or "neutral").strip().lower()[:12],
                        "archetype": str(sp.get("archetype") or "").strip().lower()[:24],
                        "named": sp.get("named") is True,
                        "natural": sp.get("natural") is True,
                        "voice_actor": str(sp.get("voice_actor") or "").strip()[:32],
                        "trait": str(sp.get("trait") or "").strip()[:30],
                    }
                    if nm not in discovered:
                        discovered.append(nm)
            raw_lines = parsed.get("lines") if parsed.get("lines") is not None else parsed.get("assignments")
            line_pairs: list[tuple[str, str]] = []
            if isinstance(raw_lines, dict):
                line_pairs = [(str(k).strip(), str(v or "").strip()[:32]) for k, v in raw_lines.items()]
            elif isinstance(raw_lines, list):
                for entry in raw_lines:
                    if isinstance(entry, dict):
                        line_pairs.append((
                            str(entry.get("id", "")).strip(),
                            str(entry.get("speaker") or entry.get("name") or "").strip()[:32],
                        ))
            for key, nm in line_pairs:
                if key in dlg_ids and nm and nm != "旁白":
                    merged_lines[key] = nm
                    if nm not in merged_speakers:
                        merged_speakers[nm] = {"name": nm, "gender": "neutral", "archetype": "", "trait": ""}
            raw_emos = parsed.get("emotions")
            if isinstance(raw_emos, dict):
                for key, raw_tag in raw_emos.items():
                    sk = str(key).strip()
                    norm_tag = _normalize_emotion_tag(raw_tag)
                    if sk in chunk_ids and norm_tag:
                        merged_emotions[sk] = norm_tag
    except LLMError as exc:
        log.warning("books.tts_script LLM 降级 (%s)", exc)
        return None
    finally:
        await llm.aclose()

    if not merged_lines and any(s["is_dialogue"] for s in sentences):
        return None
    return list(merged_speakers.values()), merged_lines, merged_emotions


def _slice_focus_window(
    sentences: list[dict[str, Any]],
    focus_start_id: int | None,
    *,
    before: int = 4,
    after: int = 28,
    min_dialogues: int = 10,
    max_after: int = 64,
) -> list[dict[str, Any]]:
    if not sentences:
        return []
    anchor = 0
    if focus_start_id is not None:
        for idx, s in enumerate(sentences):
            if int(s["id"]) >= int(focus_start_id):
                anchor = idx
                break
    lo = max(0, anchor - before)
    hi = min(len(sentences), anchor + after)
    # 若首屏窗口内对话较少（例如章节开头有大段背景旁白），顺延至覆盖首批对话，但上限不超过 max_after
    max_hi = min(len(sentences), anchor + max_after)
    dlg_count = sum(1 for s in sentences[lo:hi] if s["is_dialogue"])
    while hi < max_hi and dlg_count < min_dialogues:
        if sentences[hi]["is_dialogue"]:
            dlg_count += 1
        hi += 1
    return sentences[lo:hi]


def _norm_match_text(raw: Any) -> str:
    return "".join(ch.lower() for ch in str(raw or "") if ch.isalnum() or 0x3040 <= ord(ch) <= 0x30FF or 0x4E00 <= ord(ch) <= 0x9FFF)


def _match_prepared_variant(
    script: dict[str, Any],
    sentences: list[Any],
    fallback_norm_texts: list[str] | None = None,
) -> dict[str, Any] | None:
    """严格指纹优先，若前端仅因超长分句/括注清洗有微差则单调文本对齐，避免整章顶配台本作废。"""
    variants = script.get("variants")
    if not isinstance(variants, dict) or not variants:
        return None
    sequential = all(
        isinstance(line, dict) and line.get("id") == i and isinstance(line.get("text"), str)
        for i, line in enumerate(sentences)
    )
    if sequential:
        exact = variants.get(_script_digest(sentences))
        if isinstance(exact, dict):
            return exact

    req_cnt = len(sentences)
    if req_cnt == 0:
        return None

    # A) 长度完全一致的 variant（例如极少数标点规则不同）
    for v in variants.values():
        if isinstance(v, dict) and isinstance(v.get("roles"), list) and len(v["roles"]) == req_cnt:
            return v

    # B) 单调文本对齐（如 >240 字在客户端多拆了一刀，或跳过注脚行）
    client_norms = [_norm_match_text(s.get("text") if isinstance(s, dict) else "") for s in sentences]
    best_cand: dict[str, Any] | None = None
    best_bases: list[str] = []
    for v in variants.values():
        if not isinstance(v, dict) or not isinstance(v.get("roles"), list):
            continue
        bases = v.get("norm_texts") if isinstance(v.get("norm_texts"), list) else fallback_norm_texts
        if not isinstance(bases, list) or len(bases) != len(v["roles"]):
            continue
        if abs(len(bases) - req_cnt) <= max(6, int(max(len(bases), req_cnt) * 0.2)):
            best_cand = v
            best_bases = [str(x or "") for x in bases]
            break
    if best_cand is None:
        return None

    base_roles: list[str] = list(best_cand.get("roles") or [])
    base_iro: list[str] | None = best_cand.get("irodori_lines") if isinstance(best_cand.get("irodori_lines"), list) else None
    base_styles: list[str] | None = best_cand.get("style_captions") if isinstance(best_cand.get("style_captions"), list) else None
    base_emos: list[str] | None = best_cand.get("emotions") if isinstance(best_cand.get("emotions"), list) else None
    base_uncertain = set(best_cand.get("uncertain") or [])

    mapped_roles: list[str] = []
    mapped_iro: list[str] | None = [] if base_iro is not None else None
    mapped_styles: list[str] | None = [] if base_styles is not None else None
    mapped_emos: list[str] | None = [] if base_emos is not None else None
    mapped_uncertain: list[int] = []
    used_base_iro: set[int] = set()

    j = 0
    matched = 0
    nb = len(best_bases)
    for ci, cn in enumerate(client_norms):
        picked = -1
        for probe in range(j, min(nb, j + 6)):
            bn = best_bases[probe]
            if not bn or not cn:
                continue
            if cn == bn or (len(cn) >= 2 and cn in bn) or (len(bn) >= 2 and bn in cn):
                picked = probe
                matched += 1
                if cn == bn or cn.endswith(bn[-min(6, len(bn)) :]):
                    j = probe + 1
                else:
                    # 同一句被客户端拆成多段时暂不跳过，后续段继续继承同一说话人与情绪
                    j = probe
                break
        if picked < 0:
            picked = min(j, nb - 1)
            j = min(nb - 1, j + 1)
        mapped_roles.append(base_roles[picked] if picked < len(base_roles) else "旁白")
        if picked in base_uncertain:
            mapped_uncertain.append(ci)
        if mapped_iro is not None and base_iro is not None:
            # 1 拆 2 时只让第一段保留完整改写文本，避免整句被复读两次
            if picked < len(base_iro) and picked not in used_base_iro:
                mapped_iro.append(base_iro[picked])
                used_base_iro.add(picked)
            else:
                mapped_iro.append("")
        if mapped_styles is not None and base_styles is not None:
            mapped_styles.append(base_styles[picked] if picked < len(base_styles) else "")
        if mapped_emos is not None and base_emos is not None:
            mapped_emos.append(base_emos[picked] if picked < len(base_emos) else "")

    if matched < max(1, int(req_cnt * 0.8)):
        return None
    out_var: dict[str, Any] = {"roles": mapped_roles, "uncertain": mapped_uncertain}
    if mapped_iro is not None:
        out_var["irodori_lines"] = mapped_iro
    if mapped_styles is not None:
        out_var["style_captions"] = mapped_styles
    if mapped_emos is not None:
        out_var["emotions"] = mapped_emos
    return out_var


def _script_digest(lines: list[dict[str, Any]]) -> str:
    # The foreground reader collapses consecutive Japanese commas and Unicode spaces.
    def normalize(text: str) -> str:
        text = re.sub(r"\b(?:https?://|www\.)\S+", "", text, flags=re.I)
        return re.sub("、+", "、", " ".join(text.split()))[:400]
    text = "\n".join(normalize(s["text"]) for s in lines)
    return hashlib.sha256(text.encode()).hexdigest()


def _prepared_key(book_id: int, chapter_index: int) -> str:
    return f"books.tts_prepared.{book_id}.{chapter_index}"


async def save_prepared_script(conn: asyncpg.Connection, book_id: int, chapter_index: int,
                               data: dict[str, Any], *, actor: str, settings: Settings | None = None) -> int:
    """Import an entire verified chapter. Store roles and fingerprints, never a second copy of the book."""
    chapter = await get_chapter_tts_sentences(conn, book_id, chapter_index, settings=settings)
    lines = chapter["sentences"]
    roles = data.get("roles")
    if not lines or data.get("digest") != _script_digest(lines):
        raise books.BooksError("章节内容不一致，请重新核对句表")
    if not isinstance(roles, list) or len(roles) != len(lines) or any(
        not isinstance(r, str) or not r.strip() or len(r) > 40 for r in roles
    ):
        raise books.BooksError("每句都需要对应的角色或旁白")
    metadata = data.get("speakers") or {}
    if not isinstance(metadata, dict):
        raise books.BooksError("角色表格式不正确")
    speakers = []
    for name in dict.fromkeys(roles):
        if name == "旁白":
            continue
        info = metadata.get(name, {})
        if not isinstance(info, dict):
            raise books.BooksError("角色信息格式不正确")
        gender = info.get("gender")
        arch = str(info.get("archetype") or "").strip().lower()[:24]
        speakers.append(dict(name=name, gender=gender if gender in ("male","female") else "neutral",
                             archetype=arch,
                             named=info.get("named") is True, trait=str(info.get("trait") or "")[:32]))
    doubts = data.get("uncertain") or []
    if not isinstance(doubts, list) or any(type(i) is not int or not 0 <= i < len(lines) for i in doubts):
        raise books.BooksError("存疑句编号不在本章内")
    raw_iro_lines = data.get("irodori_lines")
    iro_lines: list[str] | None = None
    if isinstance(raw_iro_lines, list) and len(raw_iro_lines) == len(lines):
        iro_lines = [str(x or "").strip()[:520] for x in raw_iro_lines]
    raw_styles = data.get("style_captions")
    style_caps: list[str] | None = None
    if isinstance(raw_styles, list) and len(raw_styles) == len(lines):
        style_caps = [str(x or "").strip()[:200] for x in raw_styles]
    raw_emos = data.get("emotions")
    emo_list: list[str] | None = None
    if isinstance(raw_emos, list) and len(raw_emos) == len(lines):
        emo_list = [_normalize_emotion_tag(x) for x in raw_emos]
    director_version = str(data.get("director_version") or "").strip()[:40]
    rich_ratio = data.get("rich_ratio")
    # WebKit skips punctuation-only lines. Keep both orders, including the tail omitted
    # from older clients' 1200-line requests. A mismatched fingerprint never uses these IDs.
    readable = [i for i, line in enumerate(lines) if re.search(r"[ぁ-ヿ一-鿿A-Za-z0-9]", line["text"])]
    variants = {}
    for indices in (range(len(lines)), readable):
        if not indices:
            continue
        selected = [lines[i] for i in indices]
        variant: dict[str, Any] = {
            "roles": [roles[i] for i in indices],
            "uncertain": [j for j, i in enumerate(indices) if i in doubts],
        }
        if iro_lines is not None:
            variant["irodori_lines"] = [iro_lines[i] for i in indices]
        if style_caps is not None:
            variant["style_captions"] = [style_caps[i] for i in indices]
        if emo_list is not None:
            variant["emotions"] = [emo_list[i] for i in indices]
        variants[_script_digest(selected)] = variant
        if len(selected) > _MAX_SCRIPT_SENTENCES:
            trunc_sel = selected[:_MAX_SCRIPT_SENTENCES]
            # 对超出 1200 句的老客户端截断请求，保留整章 variant 映射以兼容旧端按完整下标回查全章台本，同时保证字段存在
            variants[_script_digest(trunc_sel)] = variant
        variant["norm_texts"] = [_norm_match_text(s["text"]) for s in selected]
    payload: dict[str, Any] = {"speakers": speakers, "variants": variants}
    if director_version:
        payload["director_version"] = director_version
    if isinstance(rich_ratio, (int, float)):
        payload["rich_ratio"] = round(max(0.0, min(1.0, float(rich_ratio))), 3)
    await conn.execute(
        """INSERT INTO settings(key,value,updated_by) VALUES ($1,$2,$3)
           ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value,updated_by=EXCLUDED.updated_by,updated_at=now()""",
        _prepared_key(book_id, chapter_index),
        json.dumps(payload, ensure_ascii=False), actor)
    return len(lines)


async def analyze_chapter_tts_script(
    conn: asyncpg.Connection | None,
    sealer: Sealer | None,
    *,
    pool: asyncpg.Pool | None = None,
    book_id: int,
    chapter_index: int,
    lang: str = "ja",
    model: str = "s3-pro-free",
    narrator_voice: str = "",
    sentences: list[Any],
    refresh: bool = False,
    window_only: bool = False,
    focus_start_id: int | None = None,
    settings: Settings | None = None,
    transport: Any = None,
    actor: str = "owner",
) -> dict[str, Any]:
    """为单章生成并缓存多角色剧本、情绪演技与声线分配表（支持首屏快速窗、无剧透预分角与 pool 短连不占池）。"""
    eng = _normalize_engine_key(model)

    async def _load_phase1(c: asyncpg.Connection) -> tuple[Any, ...]:
        rec_local = await books.get_library_record(c, int(book_id))
        if rec_local is None:
            raise books.BooksNotFound("找不到这本书")
        sents_local = sentences
        server_norm_texts: list[str] | None = None
        if not sents_local:
            loaded = await get_chapter_tts_sentences(c, int(book_id), int(chapter_index), settings=settings)
            sents_local = loaded.get("sentences") or []
        norm_l = (lang or rec_local.get("language") or "ja").strip().lower()[:2]
        if norm_l not in ("ja", "zh", "en"):
            norm_l = "ja"
        c_store = await load_book_cast_store(c, book_id)
        prep_raw = await c.fetchval("SELECT value FROM settings WHERE key=$1", _prepared_key(book_id, chapter_index))
        prep_obj = json.loads(prep_raw) if prep_raw else {}
        if prep_obj and isinstance(prep_obj.get("variants"), dict) and sents_local:
            # 若已有老版本精标台本且不含 norm_texts，在需要容错对齐时再读一次章节句表
            exact_hit = all(isinstance(line, dict) and line.get("id") == i and isinstance(line.get("text"), str)
                            for i, line in enumerate(sents_local)) and (
                _script_digest(sents_local) in prep_obj["variants"]
            )
            has_norms = any(isinstance(v, dict) and isinstance(v.get("norm_texts"), list)
                            for v in prep_obj["variants"].values())
            if not exact_hit and not has_norms:
                try:
                    loaded_base = await get_chapter_tts_sentences(c, int(book_id), int(chapter_index), settings=settings)
                    server_norm_texts = [_norm_match_text(s["text"]) for s in (loaded_base.get("sentences") or [])]
                except Exception:
                    server_norm_texts = None
        prev_local = await _previous_cast(c, rec_local, eng)
        custom_local: list[dict[str, Any]] = []
        vrow = await c.fetchrow("SELECT value FROM settings WHERE key='books.tts_voices'")
        if vrow and vrow["value"]:
            try:
                raw_custom = json.loads(vrow["value"])
                if isinstance(raw_custom, list):
                    custom_local = [v for v in raw_custom if isinstance(v, dict)]
            except ValueError:
                custom_local = []
        defs_local = await load_tts_defaults(c)
        series_meta_local: dict[str, Any] = {}
        try:
            sm_row = await c.fetchrow("SELECT value FROM settings WHERE key=$1", reading_tts_presets.series_meta_key(rec_local))
            if sm_row and sm_row["value"]:
                raw_sm = json.loads(sm_row["value"])
                if isinstance(raw_sm, dict):
                    series_meta_local = raw_sm
        except Exception:
            series_meta_local = {}
        cfg_local = None
        if sealer is not None:
            try:
                cfg_local = await load_config(c, sealer)
            except Exception:
                cfg_local = None
        return rec_local, sents_local, norm_l, c_store, prep_obj, server_norm_texts, prev_local, custom_local, defs_local, series_meta_local, cfg_local

    if conn is not None:
        rec, sentences, norm_lang, cast_store, script, server_norm_texts, previous, custom_voices, defaults, series_meta, llm_cfg = await _load_phase1(conn)
    elif pool is not None:
        async with pool.acquire() as c1:
            rec, sentences, norm_lang, cast_store, script, server_norm_texts, previous, custom_voices, defaults, series_meta, llm_cfg = await _load_phase1(c1)
    else:
        raise ValueError("analyze_chapter_tts_script requires conn or pool")

    clean_sents = _clean_input_sentences(sentences)
    dlg_sents = [s for s in clean_sents if s["is_dialogue"]]
    existing_cast = dict(cast_store.get(eng) or {})

    variant = _match_prepared_variant(script, sentences, server_norm_texts) if script else None
    if not variant and not dlg_sents and (not sealer or eng == "edge-neural" or not clean_sents):
        return {
            "ok": True,
            "book_id": int(book_id),
            "chapter_index": int(chapter_index),
            "engine": eng,
            "mode": "narration_only",
            "cache_hit": True,
            "partial": False,
            "speakers": [],
            "assignments": {},
            "emotions": {},
            "cast": existing_cast,
        }

    credits = reading_tts_presets.cast_credits((rec.get("series") or {}).get("title", rec["title"])) if norm_lang == "ja" else {}
    named = [name for name in existing_cast if name in cast_store["manual"].get(eng, [])
             or cast_store["traits"].get(name, {}).get("named")]
    known = list(dict.fromkeys([*(pair[0] for pair in credits.values()), *named, *previous]))
    h = hashlib.sha256()
    h.update(f"script-v3|{book_id}|{chapter_index}|{norm_lang}\n".encode("utf-8"))
    for s in clean_sents:
        h.update(f"{s['id']}:{int(s['is_dialogue'])}:{s['text']}\n".encode("utf-8"))
    cdir = books.books_dir(settings) / "tts_cache"
    cdir.mkdir(parents=True, exist_ok=True)
    cache_path = cdir / f"script_{h.hexdigest()[:28]}.json"

    mode = "heuristic"
    cache_hit = False
    is_partial = False
    raw_speakers: list[dict[str, Any]] = []
    assignments: dict[str, str] = {}
    emotions: dict[str, str] = {}

    if not refresh and cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and isinstance(cached.get("assignments"), dict):
                raw_speakers = list(cached.get("speakers") or [])
                assignments = {str(k): str(v) for k, v in cached["assignments"].items()}
                raw_emo = cached.get("emotions")
                if isinstance(raw_emo, dict):
                    emotions = {
                        str(k): norm
                        for k, v in raw_emo.items()
                        if (norm := _normalize_emotion_tag(v))
                    }
                mode = str(cached.get("mode") or "llm")
                cache_hit = True
        except Exception:
            cache_hit = False

    uncertain = []
    irodori_lines: dict[str, str] = {}
    style_captions: dict[str, str] = {}
    director_version = ""
    if variant:
        raw_speakers = script["speakers"]
        assignments = {str(i): name for i, name in enumerate(variant["roles"])}
        uncertain = variant["uncertain"]
        director_version = str(script.get("director_version") or "")
        if isinstance(variant.get("irodori_lines"), list):
            irodori_lines = {
                str(i): str(v)
                for i, v in enumerate(variant["irodori_lines"])
                if isinstance(v, str) and v.strip()
            }
        if isinstance(variant.get("style_captions"), list):
            style_captions = {
                str(i): str(v)
                for i, v in enumerate(variant["style_captions"])
                if isinstance(v, str) and v.strip()
            }
        if isinstance(variant.get("emotions"), list):
            emotions = {
                str(i): norm
                for i, v in enumerate(variant["emotions"])
                if (norm := _normalize_emotion_tag(v))
            }
        mode, cache_hit = "prepared", True

    if not cache_hit:
        use_window = bool(window_only and len(clean_sents) > 36)
        target_sents = _slice_focus_window(clean_sents, focus_start_id) if use_window else clean_sents
        target_dlg_sents = [s for s in target_sents if s["is_dialogue"]]
        is_partial = use_window

        llm_res = await _llm_tag_chapter_speakers(
            None,
            sealer,
            book_title=str(rec.get("title") or ""),
            lang=norm_lang,
            sentences=target_sents,
            known_speakers=known,
            transport=transport,
            llm_cfg=llm_cfg,
        )
        if llm_res is not None:
            raw_speakers, assignments, emotions = llm_res
            mode = "llm"
            # 补齐漏标对话句（极少数 LLM 漏行时用前一句或兜底角色补全）
            h_spks, h_assign = heuristic_chapter_script(target_sents, lang=norm_lang)
            h_meta = {x["name"]: x for x in h_spks}
            known_names = {x["name"] for x in raw_speakers}
            for ds in target_dlg_sents:
                sid = str(ds["id"])
                if sid not in assignments and sid in h_assign:
                    nm = h_assign[sid]
                    assignments[sid] = nm
                    if nm not in known_names and nm in h_meta:
                        raw_speakers.append(h_meta[nm])
                        known_names.add(nm)
        else:
            raw_speakers, assignments = heuristic_chapter_script(target_sents, lang=norm_lang)
            emotions = {}
            mode = "heuristic"

        # 只有全章分析结果才写入永久缓存，首屏快窗结果绝不覆盖全章缓存
        if not is_partial and mode == "llm":
            try:
                tmp = cache_path.with_suffix(f".{uuid.uuid4().hex[:6]}.tmp")
                tmp.write_text(
                    json.dumps(
                        {"mode": mode, "speakers": raw_speakers, "assignments": assignments, "emotions": emotions},
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                tmp.replace(cache_path)
            except OSError:
                pass

    # 统一角色别称（合并官方 credits、系列元数据和同 irodori 原声映射）。未出现的系列人物不在本卷返回，也不预写到本卷。
    s_title = (rec.get("series") or {}).get("title") or reading_tts_presets.series_base_title(rec)
    alias_map, _ = reading_tts_presets.build_series_alias_map(
        s_title,
        series_meta=series_meta,
        cast_map=existing_cast,
        is_valid_name=is_valid_speaker_name,
    )

    def canonical(name: str) -> str:
        return reading_tts_presets.canonicalize_speaker_name(name, alias_map)

    assignments = {sid: canonical(name) for sid, name in assignments.items()}
    line_counts: dict[str, int] = {}
    for name in assignments.values():
        line_counts[name] = line_counts.get(name, 0) + 1
    people: dict[str, dict[str, Any]] = {}
    for sp in raw_speakers:
        name = canonical(sp["name"])
        if name not in line_counts or name == "旁白":
            continue
        cur_p = people.get(name) or {}
        g_val = str(sp.get("gender") or cur_p.get("gender") or "").strip().lower()
        arch_val = str(sp.get("archetype") or cur_p.get("archetype") or "").strip().lower()
        trait_val = str(sp.get("trait") or cur_p.get("trait") or "").strip()
        person = {
            **cur_p,
            **sp,
            "name": name,
            "gender": g_val if g_val in ("male", "female") else (cur_p.get("gender") or "neutral"),
            "archetype": arch_val or cur_p.get("archetype", ""),
            "trait": trait_val,
            "named": bool(sp.get("named") or cur_p.get("named", False)),
        }
        if name in credits and credits[name][1]:
            person.update(named=True, voice_actor=credits[name][1])
        people[name] = person
    for name in line_counts:
        if name and name != "旁白" and name not in people:
            g, arch = reading_tts_presets.infer_speaker_profile(name)
            person = {"name": name, "gender": g, "archetype": arch, "named": name in credits, "trait": ""}
            if name in credits and credits[name][1]:
                person.update(named=True, voice_actor=credits[name][1])
            people[name] = person
    ordered_speakers = sorted(people.values(), key=lambda sp: (-line_counts[sp["name"]], sp["name"]))

    prefer_iro_sup = bool(
        eng == "fish-audio"
        and norm_lang == "ja"
        and (
            str(model or "").strip().lower() in ("irodori", "irodori-v5", "irodori_v5", "irodori-tts")
            or str(narrator_voice or "").strip().startswith("irodori:")
            or any(str(v or "").startswith("irodori:") for v in existing_cast.values())
        )
    )
    builtin_fish_ids = {v["id"] for v in reading_tts_presets.DEFAULT_VOICE_PRESETS if v["id"]}

    async def _finalize_cast(c: asyncpg.Connection, *, persist: bool) -> dict[str, str]:
        async with c.transaction():
            await c.fetchval("SELECT id FROM book_downloads WHERE id=$1 FOR UPDATE", book_id)
            cur_store = await load_book_cast_store(c, book_id)
            cur_existing = cur_store[eng]
            manual = cur_store["manual"].get(eng, [])
            fixed = dict(cur_existing)
            for name, sp in people.items():
                override = cur_existing.get(name) if name in manual else next(
                    (cur_existing[k] for k in manual if canonical(k) == name and k in cur_existing), None
                )
                irodori_bound = next(
                    (cur_existing[k] for k in (name, *(k for k in cur_existing if canonical(k) == name))
                     if str(cur_existing.get(k) or "").startswith("irodori:")),
                    None,
                )
                if override:
                    fixed[name] = override
                elif irodori_bound:
                    fixed[name] = irodori_bound
                elif name in previous:
                    fixed[name] = previous[name]
                elif sp.get("voice_actor") and (
                    not cur_store["traits"].get(name, {}).get("named")
                    or (variant and eng == "fish-audio" and any(
                        sp["voice_actor"] in reading_tts_presets._voice_names(v.get("name") or "")
                        for v in custom_voices if v.get("lang") in (norm_lang, "auto")
                    ))
                ):
                    fixed.pop(name, None)
                elif prefer_iro_sup and fixed.get(name) in builtin_fish_ids:
                    # Irodori v5 书籍把旧自动随机分配的内置 Fish 预设平滑升级到 8 档原生通用配角池，保留用户自定义 Fish 收藏（如声优收藏）
                    fixed.pop(name, None)
            merged = reading_tts_presets.assign_cast_voices(
                ordered_speakers, lang=norm_lang, engine=eng, narrator_voice=narrator_voice,
                existing_cast=fixed, custom_voices=custom_voices, preferred_pool=defaults.get("cast_pool") or [],
                prefer_irodori_supporting=prefer_iro_sup,
            )
            traits = {
                name: {k: sp.get(k) for k in ("gender", "archetype", "trait", "named")}
                for name, sp in people.items()
                if is_valid_speaker_name(name) and (sp.get("named") or name in previous or (mode == "llm" and "named" in sp))
            }
            # 首屏快窗 (window_only) 绝不写入持久化角色库；临时占位符亦绝不落库
            if persist:
                persisted = {
                    k: v for k, v in merged.items()
                    if is_valid_speaker_name(k) and (k in cur_existing or k in traits)
                }
                if persisted != cur_existing or any(cur_store["traits"].get(k) != v for k, v in traits.items()):
                    cur_store[eng] = persisted
                    cur_store["traits"].update(traits)
                    await _write_book_cast_store(c, book_id, cur_store, actor=actor)
            return merged

    # 首屏快窗不落库，且无需锁表；全章/精标结果短借连接落盘
    if is_partial:
        merged_cast = reading_tts_presets.assign_cast_voices(
            ordered_speakers, lang=norm_lang, engine=eng, narrator_voice=narrator_voice,
            existing_cast=existing_cast, custom_voices=custom_voices, preferred_pool=defaults.get("cast_pool") or [],
            prefer_irodori_supporting=prefer_iro_sup,
        )
    elif conn is not None:
        merged_cast = await _finalize_cast(conn, persist=True)
    else:
        assert pool is not None
        async with pool.acquire() as c3:
            merged_cast = await _finalize_cast(c3, persist=True)

    out_speakers = [
        {
            "name": sp["name"],
            "gender": sp.get("gender", "neutral"),
            "archetype": sp.get("archetype", ""),
            "trait": sp.get("trait", ""),
            "voice_actor": sp.get("voice_actor", ""),
            "voice_id": merged_cast.get(sp["name"], ""),
            "line_count": line_counts.get(sp["name"], 0),
        }
        for sp in ordered_speakers
        if line_counts.get(sp["name"], 0) > 0
    ]

    return {
        "ok": True,
        "book_id": int(book_id),
        "chapter_index": int(chapter_index),
        "engine": eng,
        "mode": mode,
        "director_version": director_version,
        "cache_hit": cache_hit,
        "partial": is_partial,
        "uncertain": uncertain,
        "speakers": out_speakers,
        "assignments": assignments,
        "emotions": emotions,
        "irodori_lines": irodori_lines,
        "style_captions": style_captions,
        "cast": merged_cast,
    }


def _sanitize_tts_spoken_piece(raw: str) -> str:
    """与前端 sanitizeTextForSpeech 全口径对齐：去脚标/URL/学术或外文对照夹注 + 破折号与空格整理。"""
    text = str(raw or "").strip()
    if not text:
        return ""

    text = _FOOTNOTE_BRACKET_RE.sub("", text)
    text = _FOOTNOTE_NOTE_RE.sub("", text)
    text = _FOOTNOTE_SUP_RE.sub("", text)
    text = _FOOTNOTE_KOME_RE.sub("", text)
    text = _URL_RE.sub("", text)

    is_cjk = bool(_CJK_ANY_RE.search(text))
    is_ja = bool(_HAS_JA_KANA_RE.search(text))

    def _paren_sub(m: re.Match[str]) -> str:
        whole = m.group(0)
        trimmed = str(m.group(1) or "").strip()
        if not trimmed:
            return ""
        if _is_academic_citation_paren(trimmed):
            return ""
        if is_cjk:
            without_cit = _INLINE_ROMAN_REF_RE.sub("", trimmed)
            without_cit = re.sub(r"(?:比较|参见|另见|亦见|同上|cf\.?|ibid\.?)", "", without_cit, flags=re.I).strip()
            if not without_cit:
                return ""
            if re.search(r"[A-Za-z]", without_cit) and not _CJK_ANY_RE.search(without_cit):
                return ""
            cleaned_inner = re.sub(
                r"^(?:(?:比较|参见|另见|亦见|见|cf\.?)\s*)?[IVXLCDM]{1,6}\s*\.\s*\d+(?:\s*[—–\-~～,，]\s*(?:[IVXLCDM]{1,6}\s*\.\s*)?\d+)*\s*[：:,，]?\s*",
                "",
                trimmed,
                flags=re.I,
            )
            cleaned_inner = re.sub(
                r"[\s,，;；]*(?:(?:比较|参见|另见|亦见|见|cf\.?)\s*)?[IVXLCDM]{1,6}\s*\.\s*\d+(?:\s*[—–\-~～,，]\s*(?:[IVXLCDM]{1,6}\s*\.\s*)?\d+)*$",
                "",
                cleaned_inner,
                flags=re.I,
            ).strip()
            if not cleaned_inner:
                return ""
            return whole if cleaned_inner == trimmed else f"（{cleaned_inner}）"
        return whole

    text = re.sub(r"[（(]([^（）()]{1,160})[）)]", _paren_sub, text)

    def _dash_sub(m: re.Match[str]) -> str:
        before = text[: m.start()].strip()
        after = text[m.end() :].strip()
        if not before or not after:
            return ""
        if before[-1] in "，,、。！？!?;；：:":
            return ""
        return "、" if is_ja else ("，" if is_cjk else ", ")

    text = _DASH_RUN_RE.sub(_dash_sub, text)
    text = re.sub(r"…{2,}|\.{4,}", "…", text)
    text = re.sub(r"\s+([，。、！？：；」』”’）)])", r"\1", text)
    text = re.sub(r"([「『“‘（(])\s+", r"\1", text)
    text = re.sub(r"([，,、])\s*[，,、]+", r"\1", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    if not _READABLE_CHAR_RE.search(text):
        return ""
    return text


def _split_dialogue_spans(src: str) -> list[tuple[str, bool]]:
    """与前端 books-core.js 的 splitParagraphDialogueSpans 同口径：拆离独立对话，不硬切句中嵌入引用。"""
    if not src or not src.strip():
        return []
    trimmed_head = src.lstrip()
    head_offset = len(src) - len(trimmed_head)
    starts_with_opener = bool(trimmed_head and trimmed_head[0] in _QUOTE_OPENERS)

    spans: list[tuple[str, bool]] = []
    i = 0
    nar_start = 0
    n = len(src)
    while i < n:
        ch = src[i]
        closer = _QUOTE_OPENERS.get(ch)
        if not closer:
            i += 1
            continue
        depth = 1
        j = i + 1
        while j < n and depth > 0:
            if src[j] == ch:
                depth += 1
            elif src[j] == closer:
                depth -= 1
            j += 1
        q_end = j
        inner = src[i + 1 : (q_end - 1 if depth == 0 else q_end)].strip()
        after_peek = src[q_end : q_end + 18]
        before_peek = src[max(0, i - 18) : i]
        before_trim = src[nar_start:i].rstrip()
        before_hard = (not before_trim) or (before_trim[-1] in "。！？!?：:\n")
        before_zh_intro = bool(_BEFORE_CHINESE_INTRO_RE.search(before_trim))
        before_comma = bool(before_trim and before_trim[-1] in "、，,")
        after_clause = bool(_INLINE_AFTER_CLAUSE_RE.match(after_peek))
        is_inline_embedded = (depth == 0) and not before_hard and not before_zh_intro and (
            (not before_comma) or (after_clause and len(inner) < 16 and not any(c in inner for c in "。！？!?"))
        )
        is_real_dialogue = (not is_inline_embedded) and (
            (starts_with_opener and i == head_offset)
            or (depth > 0)
            or (len(inner) >= 6)
            or any(c in inner for c in "。！？!?…")
            or bool(_SPEECH_TAG_NEAR_RE.search(after_peek) or _SPEECH_TAG_NEAR_RE.search(before_peek))
        )
        if is_real_dialogue and inner:
            if i > nar_start:
                spans.append((src[nar_start:i], False))
            spans.append((src[i:q_end], True))
            nar_start = q_end
        i = q_end

    if nar_start < n:
        spans.append((src[nar_start:], False))
    return spans or [(src, False)]


def _split_para_for_tts(p_idx: int, text: str, start_id: int, *, spoken_text: str = "") -> list[dict[str, Any]]:
    """拆开独立对话与旁白，再按句号/问叹号切成自然朗读句；保留原书 `<ruby>` 的 `spoken_text`。"""
    def _extract_pieces(src: str) -> list[tuple[str, bool]]:
        pieces: list[tuple[str, bool]] = []
        for part, is_dlg in _split_dialogue_spans(src):
            trimmed = part.strip()
            if not trimmed:
                continue
            for m in _SENTENCE_SPLIT_RE.finditer(trimmed):
                seg = m.group(0).strip()
                if not seg:
                    continue
                if len(seg) <= 240:
                    pieces.append((seg, is_dlg or (seg[:1] in ("「", "『", "“") and is_dlg)))
                else:
                    pos = 0
                    while pos < len(seg):
                        cut = min(len(seg), pos + 200)
                        if cut < len(seg):
                            comma = max(
                                seg.rfind("、", pos, cut),
                                seg.rfind("，", pos, cut),
                                seg.rfind(",", pos, cut),
                                seg.rfind(" ", pos, cut),
                            )
                            if comma > pos + 60:
                                cut = comma + 1
                        sub = seg[pos:cut].strip()
                        if sub:
                            pieces.append((sub, is_dlg))
                        pos = cut
        return pieces

    base_pieces = _extract_pieces(text)
    spoken_pieces = _extract_pieces(spoken_text) if spoken_text and spoken_text != text else []
    use_spoken = len(spoken_pieces) == len(base_pieces) and bool(spoken_pieces)

    out: list[dict[str, Any]] = []
    for idx, (seg, is_dlg) in enumerate(base_pieces):
        display = _sanitize_tts_spoken_piece(seg)
        if not display:
            continue
        raw_sp = spoken_pieces[idx][0] if use_spoken else seg
        spoken = _sanitize_tts_spoken_piece(raw_sp) or display
        out.append({
            "id": start_id + len(out),
            "p_idx": p_idx,
            "start": 0,
            "end": len(display),
            "text": display,
            "spoken_text": spoken,
            "is_dialogue": is_dlg,
            "visible": True,
        })
    return out


async def get_chapter_tts_sentences(
    conn: asyncpg.Connection,
    book_id: int,
    chapter_index: int,
    *,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """供锁屏与后台跨章连播使用：脱离 WebView 直接返回指定章节的朗读句表与下一章信息（保留原书 <ruby> 注音）。"""
    rec = await books.get_library_record(conn, int(book_id))
    if rec is None:
        raise books.BooksNotFound("找不到这本书")
    lang, _, ch = await reading_compile._load_chapter_for_compile(
        conn, rec, int(book_id), int(chapter_index), settings=settings,
    )
    comp = await conn.fetchrow("SELECT chapter_count FROM book_compilations WHERE book_id=$1", int(book_id))
    total_chapters = int(comp["chapter_count"] or 0) if comp else 0
    if ch is None:
        return {
            "ok": True,
            "book_id": int(book_id),
            "chapter_index": int(chapter_index),
            "chapter_title": "",
            "language": lang,
            "total_chapters": total_chapters,
            "has_next": False,
            "sentences": [],
        }

    paras = list(ch.get("paragraphs") or [])
    # 旧编译缓存不含 spoken_text 时，若本章存在原书 <ruby>，直接按章节路径 1ms 重读原书段落补回振假名
    needs_ruby_hydrate = any(p.get("ruby_surfaces") and not p.get("spoken_text") for p in paras)
    if needs_ruby_hydrate and str(rec.get("extension") or "").lower() == "epub" and ch.get("section_href"):
        try:
            fp = books._safe_book_path(rec.get("_file_path") or "", settings)
            fresh_paras = books.extract_epub_section_paragraphs(fp, str(ch["section_href"]))
            if len(fresh_paras) == len(paras):
                paras = fresh_paras
        except Exception:
            pass

    sents: list[dict[str, Any]] = []
    for p in paras:
        txt = str(p.get("text") or "").strip()
        if not txt:
            continue
        sp_txt = str(p.get("spoken_text") or "").strip()
        sents.extend(_split_para_for_tts(int(p.get("p_idx", 0)), txt, len(sents), spoken_text=sp_txt))

    has_next = (chapter_index + 1 < total_chapters) if total_chapters > 0 else bool(sents)
    return {
        "ok": True,
        "book_id": int(book_id),
        "chapter_index": int(chapter_index),
        "chapter_title": str(ch.get("chapter_title") or ""),
        "language": lang,
        "total_chapters": total_chapters,
        "has_next": has_next,
        "sentences": sents,
    }
