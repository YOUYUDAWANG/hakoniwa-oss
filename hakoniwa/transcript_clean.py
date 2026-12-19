"""录音原转写二段清洗（2026-11-15 用户决定）。

饭耳全天麦收到的字很脏：电车、视频旁音、语音输入、正事谈话、餐厅旁人声搅在一起。
本模块用箱庭 LLM 做两步：
1. 清洗：给每句打场景标签并标 keep，旁音收起来；
2. 整理（2026-11-18）：留下的句子逐行加标点、去掉结巴和口头禅、改回明显听错的字，存在每行的 tidy 里。
   只做第 1 步时页面上「可用句」还是机器听写的样子：没有标点，一行「嗯」一行「啊」，同音错字都在。
原话一个字不动：整理稿是另存的，剖析的锚点仍核 day_recordings 原话，页面上随时能切回原话。
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from datetime import datetime, timezone
from typing import Any

from hakoniwa.brain import llm as brain_llm

log = logging.getLogger("hakoniwa.transcript_clean")

CLEAN_VERSION = 2   # 2：整场分批都给模型看，按连续的段落标（1 是超过 220 行就隔几行抽一行）
LINE_CLIP = 2400       # 一行给模型看的上限（W2-1：放宽至 2400 字）
CONCURRENCY = 3        # 同时跑几批

# keep 默认：正事谈话 / 有价值的自言备忘 / 吃不准 → 留；语音输入 / 零碎口头禅自语 / 旁音类 → 丢
SCENE_KEEP_DEFAULT: dict[str, bool] = {
    "conversation": True,
    "self_note": True,
    "unclear": True,
    "chitchat": False,
    "voice_input": False,
    "self_chatter": False,
    "media": False,
    "transit": False,
    "bystander": False,
    "ambient": False,
}

SCENE_LABELS_ZH: dict[str, str] = {
    "conversation": "正事谈话",
    "self_note": "自言备忘",
    "chitchat": "饭桌插曲",
    "voice_input": "语音输入",
    "self_chatter": "零碎自语",
    "media": "视频旁音",
    "transit": "电车路上",
    "bystander": "旁人闲话",
    "ambient": "环境杂音",
    "unclear": "待辨别",
}

_VALID_SCENES = frozenset(SCENE_KEEP_DEFAULT)
_PLAN_KIND_TO_SCENE: dict[str, str] = {
    "topic": "conversation",
    "conversation": "conversation",
    "self_note": "self_note",
    "chitchat": "chitchat",
    "self_chatter": "self_chatter",
    "voice_input": "voice_input",
    "media": "media",
    "transit": "transit",
    "bystander": "bystander",
    "ambient": "ambient",
    "unclear": "unclear",
}

# 整理稿与 V3 正式对话精洗
DIALOGUE_VERSION = 3       # 3：整场精读规划 + 混说拆轮 + 话题分节正式对话实录
PLAN_MAX_TOKENS = 12288
DIALOGUE_MAX_TOKENS = 16384
DIALOGUE_BATCH_CHARS = 5000   # 控制单批输出 JSON 远低于 DIALOGUE_MAX_TOKENS，且长场次可走 CONCURRENCY=3 并发
DIALOGUE_BATCH_TURNS = 160    # 防止短句密集录音（如 600+ 行）虽未满字数仍把单批 JSON 撑爆截断
SHORT_CLEAN_MAX_CHARS = 3200  # R1a：短且低歧义录音单次合并规划+精洗上限（超出则走完整二段深度处理）
SHORT_CLEAN_MAX_TURNS = 80
SHORT_CLEAN_MAX_SPEAKERS = 4
SHORT_CLEAN_MAX_MIXED_RATIO = 0.35
SHORT_CLEAN_MAX_TOKENS = 16384
_GENERIC_SPEAKER_LABELS = frozenset({"", "说话人", "原声记录", "多人混着说", "未知"})
_UNSEPARATED_SPK_RE = re.compile(r"^(?:说话人\s*\d*|原声记录|多人混着说|未知)?$")
_NUM_EXPR_RE = re.compile(r"(?:\d+(?:\.\d+)?|[一二两三四五六七八九十百千万亿]{2,})")
TIDY_VERSION = 2           # 保持 2 避免后台自动重洗全部历史场次；新场次与手动重洗均产出 V3 dialogue
TIDY_SOURCE = "llm_tidy"
RATE_LIMITED_NOTE = "模型网关在限流，过一阵再整理"
TIDY_BATCH_TRIES = 2       # 一批没成当场再问几次（含第一次）
CUTS_MAX_TOKENS = 8192


def empty_clean(turns: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    rows = []
    for t in turns or []:
        idx = int(t.get("idx", 0))
        rows.append({"idx": idx, "scene": "unclear", "keep": True, "reason": ""})
    return {
        "source": "",
        "version": CLEAN_VERSION,
        "at": "",
        "usable_summary": "",
        "scenes_present": [],
        "turns": rows,
        "kept_count": len(rows),
        "dropped_count": 0,
    }


VOICE_REASON = "声音不是人在说话"
_PUNCT_RE = re.compile(r"[\s，。！？、；：,.!?;:…~～\-—「」『』“”\"'（）()]+")
NONSPEECH_MIN_SPEECH_CHARS = 4       # R1-1：声纹降级为软参考——只要 ASR 转出 >= 4 有效字（非纯单双字拟声重复），一律送模型裁决，永不静默删句
_HARD_NS_MEANINGFUL_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ffA-Za-z0-9]")
_DIGIT_RE = re.compile(r"[0-9一二三四五六七八九十百千万亿两]")


def _bare(text: str) -> str:
    return _PUNCT_RE.sub("", text or "")


def is_hard_nonspeech(t: dict[str, Any]) -> bool:
    """R1-1：取消声纹一票否决权。
    仅当声纹判成 nonspeech 且几乎没有有效文字（< 4 个有效字符），或纯 1～2 字无数字的拟声/打呼重复（如「呼噜呼噜呼噜」「啊啊啊」）时才物理收起；
    其余有效句子一律保留并附带声纹弱提示交由强模型结合上下文判断，不再按 voice_score 强行吞句。"""
    if t.get("voice_kind") != "nonspeech":
        return False
    txt = str(t.get("text") or "")
    chars = _HARD_NS_MEANINGFUL_RE.findall(txt)
    if len(chars) < NONSPEECH_MIN_SPEECH_CHARS:
        return True
    if len({c.lower() for c in chars}) <= 2 and not _DIGIT_RE.search(txt):
        return True
    return False


def voice_preclean(turns: list[dict[str, Any]]) -> dict[str, Any]:
    """还没让模型清洗时的默认：声纹判成非人声且无清晰长句的行收起来，别的都留。一行非人声都没有就和 empty_clean 一样。"""
    out = empty_clean(turns)
    dropped = 0
    for row, t in zip(out["turns"], turns):
        if is_hard_nonspeech(t):
            row.update({"scene": "ambient", "keep": False, "reason": VOICE_REASON})
            dropped += 1
        else:
            row["scene"] = ""        # 留下的行还没人判过场景：不贴「待辨别」的标签（页面上每行都挂一个，很吵）
    if dropped:
        out.update({"source": "heuristic", "scenes_present": ["ambient"],
                    "kept_count": len(out["turns"]) - dropped, "dropped_count": dropped,
                    "usable_summary": f"其中 {dropped} 行听声音不是人在说话（环境声、打呼之类），先收起来了。"})
    return out


def _extract_json_object(text: str) -> dict[str, Any]:
    cleaned = (text or "").strip()
    m = re.search(r"```(?:json)?\s*(\{[\s\S]*\})\s*```", cleaned)
    if m:
        cleaned = m.group(1)
    else:
        i = cleaned.find("{")
        j = cleaned.rfind("}")
        if i >= 0 and j > i:
            cleaned = cleaned[i : j + 1]
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("JSON 顶层不是对象")
    return parsed


def validate_transcript_clean(
    raw: dict[str, Any] | None,
    turns: list[dict[str, Any]],
) -> dict[str, Any]:
    """把模型输出收成稳定结构；缺句补 unclear+keep，非法 scene 回退。"""
    turn_idxs = [int(t["idx"]) for t in turns]
    by_idx: dict[int, dict[str, Any]] = {}
    known = set(turn_idxs)
    if isinstance(raw, dict):
        for row in list(raw.get("turns") or []) + list(raw.get("segments") or []):
            if not isinstance(row, dict):
                continue
            try:
                if row.get("from") is not None or row.get("to") is not None:      # 一段：from..to 都是这个场景
                    lo = int(row.get("from", row.get("to")))
                    hi = int(row.get("to", row.get("from")))
                    idxs = [i for i in turn_idxs if min(lo, hi) <= i <= max(lo, hi)]
                else:
                    idxs = [int(row.get("idx", row.get("turn_idx")))]
            except (TypeError, ValueError):
                continue
            scene = str(row.get("scene") or "unclear").strip().lower()
            if scene not in _VALID_SCENES:
                scene = "unclear"
            keep_raw = row.get("keep")
            if keep_raw is None:
                keep = SCENE_KEEP_DEFAULT[scene]
            else:
                keep = bool(keep_raw)
            reason = str(row.get("reason") or "").strip()[:80]
            for idx in idxs:
                if idx in known:
                    by_idx[idx] = {"idx": idx, "scene": scene, "keep": keep, "reason": reason}

    for t in turns:       # 仅对无清晰长句文字的声纹非人声直接收起；有清晰长句文字的尊重模型判断
        if is_hard_nonspeech(t):
            by_idx[int(t["idx"])] = {"idx": int(t["idx"]), "scene": "ambient", "keep": False, "reason": VOICE_REASON}

    out_turns: list[dict[str, Any]] = []
    unlabeled = 0
    for idx in turn_idxs:
        if idx in by_idx:
            out_turns.append(by_idx[idx])
        else:
            unlabeled += 1
            out_turns.append({"idx": idx, "scene": "unclear", "keep": True, "reason": ""})

    scenes = sorted({r["scene"] for r in out_turns})
    kept = sum(1 for r in out_turns if r["keep"])
    summary = ""
    if isinstance(raw, dict):
        summary = str(raw.get("usable_summary") or raw.get("summary") or "").strip()[:240]
    source = "llm_clean"
    if isinstance(raw, dict) and raw.get("source"):
        source = str(raw["source"])[:40]

    return {
        "source": source,
        "version": CLEAN_VERSION,
        "at": (
            str(raw.get("at") or "")[:40]
            if isinstance(raw, dict)
            else ""
        ) or datetime.now(timezone.utc).isoformat(),
        "usable_summary": summary,
        "scenes_present": scenes,
        "turns": out_turns,
        "kept_count": kept,
        "dropped_count": max(0, len(out_turns) - kept),
        "unlabeled_count": unlabeled,     # 模型没标到、按「待辨别」补上的行数；和它自己判成待辨别的分开记
    }


def kept_turn_indices(clean: dict[str, Any] | None) -> set[int] | None:
    """有清洗结果时返回应保留的 turn idx；无结果返回 None（表示不过滤）。"""
    if not clean or not clean.get("turns") or clean.get("source") not in ("llm_clean", "heuristic"):
        return None
    return {int(r["idx"]) for r in clean["turns"] if r.get("keep")}


def annotate_turns_for_analysis(
    turns: list[dict[str, Any]],
    clean: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """给剖析剧本行加场景标记；丢弃句仍保留索引，方便锚点，但标明旁音。"""
    if not clean or not clean.get("turns"):
        return turns
    meta = {int(r["idx"]): r for r in clean["turns"]}
    tidied = tidy_ready(clean)
    out: list[dict[str, Any]] = []
    for t in turns:
        row = dict(t)
        m = meta.get(int(t["idx"]))
        if m:
            row["clean_scene"] = m["scene"]
            row["clean_keep"] = bool(m["keep"])
            row["clean_label"] = SCENE_LABELS_ZH.get(m["scene"], m["scene"])
            # 整理稿只给页面看：text 还是原话，剖析和锚点照旧按原话核
            if m.get("tidy") and tidied:
                row["clean_tidy"] = strip_lead(str(m["tidy"]))
            if m.get("filler") and tidied:
                row["clean_filler"] = True
        out.append(row)
    return out


def script_lines_for_analysis(turns: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for t in turns:
        keep = t.get("clean_keep")
        scene = t.get("clean_label") or ""
        tag = ""
        if keep is False:
            tag = f" [旁音·{scene}·剖析时忽略]"
        elif scene:
            tag = f" [{scene}]"
        lines.append(
            f"[{t['idx']}] ({t.get('time_label') or ''}) "
            f"{t.get('speaker_label') or ''}"
            f"{' [本人]' if t.get('is_self') else ''}"
            f"{' [★重点]' if t.get('flagged') else ''}{tag}：{t['text']}"
        )
    return lines


def _script_line(t: dict[str, Any]) -> str:
    text = str(t.get("text") or "")
    if len(text) > LINE_CLIP:
        text = text[:LINE_CLIP] + "…"
    ns_hint = " [声纹提示:疑似非人声]" if t.get("voice_kind") == "nonspeech" else ""
    return (
        f"[{t['idx']}] ({t.get('time_label') or ''}) "
        f"{t.get('speaker_label') or ''}"
        f"{' [本人]' if t.get('is_self') else ''}{ns_hint}：{text}"
    )


# ---------- 整理稿兼容读写（V3 回填与历史 V1/V2 读取共用） ----------


def tidy_candidates(turns: list[dict[str, Any]], clean: dict[str, Any] | None) -> list[dict[str, Any]]:
    """哪些行要整理：清洗留下的、非硬杂音的、有字的。"""
    kept = kept_turn_indices(clean)
    return [
        t for t in turns
        if not is_hard_nonspeech(t) and str(t.get("text") or "").strip()
        and (kept is None or int(t["idx"]) in kept)
    ]


def strip_lead(text: str | None) -> str:
    """整理稿开头多出来的冒号去掉：模型有时把「说话人：」只抄回一个冒号（线上见过「: 就在现在这个时候……」）。"""
    return (text or "").strip().lstrip("：:").strip()


def accept_tidy(original: str, tidied: str, speaker: str = "") -> tuple[str, bool] | None:
    """一行整理稿作不作数。返回 (文字, 是不是整行应声)；不作数返回 None（这一行照旧显示原话）。

    W2-2：取消 0.25 字符重合度与 0.35 收缩比拒收——支持跨语种谐音纠错（如中文谐音改回英文/日文，字符重合度 0%）
    和去掉大量重复口癖；仅保留防模型凭空编造大幅膨胀（> 3.0x + 20）的物理底线。
    """
    orig = (original or "").strip()
    new = strip_lead(tidied)
    for who in dict.fromkeys((speaker, speaker.replace(" ", ""), "我")):
        if who and new.startswith((f"{who}：", f"{who}:")) and not orig.startswith(who):
            new = strip_lead(new[len(who) + 1:])
            break
    n_orig, n_new = len(_bare(orig)), len(_bare(new))
    if not n_new:
        if n_orig <= 4:
            return ("", True)
        return None
    if n_new > n_orig * 3.0 + 20:         # 物理底线：防止模型凭空编造扩写多倍内容
        return None
    return new, False


def apply_tidy(clean: dict[str, Any], turns: list[dict[str, Any]], got: dict[int, str], *,
               model: str = "", batches: int = 0, failed_batches: int = 0,
               preserve_existing: bool = False) -> dict[str, Any]:
    """把整理稿并进清洗结果：每行多一个 tidy（和原话不一样才存）或 filler（整行应声）。
    preserve_existing=True 时保留先前已整理好的行，只合并本次补齐的批次。"""
    by_idx = {int(t["idx"]): t for t in tidy_candidates(turns, clean)}
    changed = filler = missed = 0
    for row in clean.get("turns") or []:
        ridx = int(row["idx"])
        t = by_idx.get(ridx)
        if not preserve_existing:
            row.pop("tidy", None)
            row.pop("filler", None)
        if t is None:
            continue
        if preserve_existing and ridx not in got and (row.get("tidy") or row.get("filler")):
            if row.get("filler"):
                filler += 1
            elif row.get("tidy"):
                changed += 1
            continue
        ok = accept_tidy(str(t.get("text") or ""), got[ridx], str(t.get("speaker_label") or "")) \
            if ridx in got else None
        if ok is None:
            if not preserve_existing:
                missed += 1
            else:
                missed += 1
        elif ok[1]:
            row.pop("tidy", None)
            row["filler"] = True
            filler += 1
        elif ok[0] != str(t.get("text") or "").strip():
            row.pop("filler", None)
            row["tidy"] = ok[0]
            changed += 1
        else:
            row.pop("tidy", None)
            row.pop("filler", None)
    clean["tidy"] = {
        "source": TIDY_SOURCE, "version": TIDY_VERSION, "at": datetime.now(timezone.utc).isoformat(), "model": model,
        "lines": len(by_idx), "changed": changed, "filler": filler, "missed": missed,
        "batches": batches, "failed_batches": failed_batches,
    }
    return clean


def tidy_ready(clean: dict[str, Any] | None) -> bool:
    """这份清洗结果带没带整理稿（哪一版都算）：有就给页面和虹夏看。旧版的要不要重做看 tidy_complete。"""
    meta = (clean or {}).get("tidy")
    return isinstance(meta, dict) and meta.get("source") == TIDY_SOURCE and int(meta.get("version") or 0) >= 1


def tidy_complete(clean: dict[str, Any] | None) -> bool:
    """整理稿是不是现行做法、每一批都成了、且长场次带通读摘要。旧版或缺失底稿的自动整理会再补。"""
    meta = (clean or {}).get("tidy") or {}
    if not (tidy_ready(clean) and int(meta.get("version") or 0) >= TIDY_VERSION and not int(meta.get("failed_batches") or 0)):
        return False
    if int(meta.get("lines") or 0) >= 8:
        brief = (clean or {}).get("brief")
        if not isinstance(brief, dict) or len(_bare(str(brief.get("summary") or ""))) < 6:
            return False
    return True


def rate_limited(exc: BaseException) -> bool:
    """模型网关在限流（账号的速率额度用完、在冷却）。这时候再问也一样，还会把额度拖得更久。"""
    text = str(exc).lower()
    return "429" in text or "rate limit" in text or "rate_limit" in text or "cooldown" in text or "cooling down" in text


def tidy_by_idx(clean: dict[str, Any] | None) -> tuple[dict[int, str], set[int]]:
    """读整理稿：({行号: 整理后的文字}, 整行应声的行号)。没整理过两个都是空的。"""
    if not tidy_ready(clean):
        return {}, set()
    rows = (clean or {}).get("turns") or []
    return ({int(r["idx"]): strip_lead(str(r["tidy"])) for r in rows if r.get("tidy")},
            {int(r["idx"]) for r in rows if r.get("filler")})


BRIEF_MAX_CHARS = 120000   # W2-1：放宽通读上限至 12 万字，长场次不再在 4 万字处腰斩中间段
BRIEF_MAX_FIXES = 40
BRIEF_MAX_NAMES = 80


def own_voice(summary: str) -> str:
    """摘要是写给录音的主人自己看的：只把明确指代本人的「用户本人」改回「我」，不再盲目替换「用户体验/新用户」。"""
    return (summary or "").strip().replace("用户本人", "我")


def validate_brief(raw: dict[str, Any] | None, turns: list[dict[str, Any]]) -> dict[str, Any]:
    """通读的结果收成稳定结构。fixes 只留稿子里真有的、两边不一样的、不长的。"""
    if not isinstance(raw, dict):
        return {}
    text = "\n".join(str(t.get("text") or "") for t in turns)
    fixes: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in raw.get("fixes") or []:
        if not isinstance(row, dict):
            continue
        heard, should = str(row.get("heard") or "").strip(), str(row.get("should") or "").strip()
        # 一个字的不收：「他 → 她」这种一换全场都错
        if len(heard) < 2 or not should or heard == should or len(heard) > 20 or len(should) > 30 or heard in seen or heard not in text:
            continue
        seen.add(heard)
        fixes.append({"heard": heard, "should": should})
        if len(fixes) >= BRIEF_MAX_FIXES:
            break
    return {"summary": own_voice(str(raw.get("summary") or ""))[:200], "fixes": fixes}


_MEANINGFUL_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ffA-Za-z0-9]")


def evaluate_clean_session(
    turns: list[dict[str, Any]],
    clean: dict[str, Any] | None,
    *,
    flagged: bool = False,
) -> dict[str, Any]:
    """根据二段清洗后的有效句重新定级场型与是否值得展示到「一日总览」。

    解决「清洗前 3000 字全是视频旁音/口头禅/语音输入，清洗后只剩几句零碎语却仍当正式对话占满一天」的问题。
    """
    if not isinstance(clean, dict) or clean.get("source") not in ("llm_clean", "empty"):
        return {"evaluated": False}
    by_idx = {
        int(row["idx"]): row
        for row in (clean.get("turns") or [])
        if isinstance(row, dict) and "idx" in row
    }
    kept_turns: list[tuple[dict[str, Any], str]] = []
    for t in turns:
        if is_hard_nonspeech(t):
            continue
        row = by_idx.get(int(t.get("idx", -1)))
        if row is None or not row.get("keep") or row.get("filler"):
            continue
        txt = str(row.get("tidy") or t.get("text") or "").strip()
        if not txt:
            continue
        kept_turns.append((t, str(row.get("scene") or "unclear")))

    kept_chars = sum(len(_MEANINGFUL_RE.findall(str(t.get("text") or ""))) for t, _ in kept_turns)
    conv_chars = sum(len(_MEANINGFUL_RE.findall(str(t.get("text") or ""))) for t, sc in kept_turns if sc == "conversation")
    conv_turns = sum(1 for _, sc in kept_turns if sc == "conversation")
    self_note_turns = sum(1 for _, sc in kept_turns if sc == "self_note")
    has_self = any(bool(t.get("is_self")) for t, _ in kept_turns)
    non_self_spks = {
        str(t.get("raw_speaker") or t.get("speaker_label") or "")
        for t, _ in kept_turns
        if not t.get("is_self") and (t.get("raw_speaker") or t.get("speaker_label"))
    }

    # W2-2：尊重模型清洗后的 scene / keep 判断，不再用 60/120/180/220/260 字硬阈值二次覆盖模型场型
    if flagged:
        kind = "substantive" if conv_turns > 0 else "monologue"
        show_in_day = True
    elif not kept_turns:
        kind = "noise"
        show_in_day = False
    elif conv_turns > 0:
        kind = "substantive"
        show_in_day = True
    elif self_note_turns > 0:
        kind = "monologue"
        show_in_day = True
    elif non_self_spks:
        kind = "casual"
        show_in_day = False
    else:
        kind = "monologue"
        show_in_day = bool(has_self)

    return {
        "evaluated": True,
        "recommended_kind": kind,
        "show_in_day": show_in_day,
        "kept_turns": len(kept_turns),
        "kept_chars": kept_chars,
        "conv_turns": conv_turns,
        "conv_chars": conv_chars,
    }


def derive_clean_title(clean: dict[str, Any] | None, *, max_len: int = 26) -> str:
    """从清洗摘要（V3 dialogue.title 优先，其次 brief.summary / usable_summary）提炼一句干净短标题。"""
    if not isinstance(clean, dict):
        return ""
    dlg = clean.get("dialogue") if isinstance(clean.get("dialogue"), dict) else {}
    dlg_title = str(dlg.get("title") or "").strip()
    if len(dlg_title) >= 4:
        return dlg_title[:max_len]
    brief = clean.get("brief") if isinstance(clean.get("brief"), dict) else {}
    raw = str(brief.get("summary") or clean.get("usable_summary") or "").strip()
    if not raw:
        return ""
    # 去掉常见说明性前缀（支持连续组合如「本场主要是」）
    raw = re.sub(r"^(?:(?:这一段|本场|这段|整场|全是有用的|主要是|有用的是|核心是)[:：]?\s*)+", "", raw)
    # 若摘要明确说几乎全是旁音/没有内容，不生成正事标题
    if any(k in raw[:28] for k in ("全是旁音", "基本没有内容", "没有可清洗", "不是人在说话", "几乎全是杂音")):
        return ""
    first = re.split(r"[。！？；;\n]", raw, maxsplit=1)[0].strip(" ，,：:")
    if len(first) < 4:
        return ""
    return first[:max_len]


# ---------- 按内容切场 ----------
# 随身录音是连着录的，15 分钟一块。原来挨着的块满 75 分钟就硬切一场：一顿两小时的饭被切成两场、各起一个标题，
# 在家待一晚上被切成七场「待了约 1 小时」。这里让模型看每块的开头和结尾，判断是接着同一件事还是换了一件事。

_CUTS_SYSTEM_PROMPT = (
    "下面是一个人随身录音里连着的一段，按 15 分钟一块切好了，每块给了时间、地点、说话的人和开头结尾的听写稿（机器听写，有错字）。\n"
    "请判断标了【待判断】的每一块：它是在接着上一块的同一件事，还是开始了另一件事。\n"
    "「同一件事」指同一个场合、同一拨人、同一个活动：一顿饭、一次会议、一通电话、一段独自干活、一段路上。"
    "话题变了、中间冷场了一会儿，只要还是那拨人在那个场合，就还是同一件事。\n"
    "换了地方、换了一拨人、电话挂了开始干别的、从和人说话变成自己看视频或直播，才算另一件事。\n"
    "变化发生在一块中间时：这一块大半还在上一件事里就算接着，大半已经是新的事就算另起。拿不准就算接着。\n"
    "只输出一个 JSON 对象，键是 cuts（数组，每项有 n：块号，same：true 表示接着上一块、false 表示另起一件事）。"
    "每个【待判断】的块都要有一条，别的块不要输出。"
)


async def call_llm_session_cuts(
    *,
    items: list[dict[str, Any]],
    on_d: str,
    cfg: Any = None,
    conn: Any = None,
    sealer: Any = None,
    llm_transport: Any = None,
) -> dict[int, bool]:
    """items：[{n 块号, time, gap_min 和上一块隔几分钟, place, speakers, text, ask 要不要判, quiet 几乎没人说话}]。
    返回 {块号: 是不是接着上一块}，只含 ask 的块里模型答了的；没成返回空字典（那些块照老规矩切，下一轮再判）。"""
    want = {int(it["n"]) for it in items if it.get("ask")}
    if not want:
        return {}
    if cfg is None:
        if conn is None or sealer is None:
            return {}
        cfg = await brain_llm.load_config(conn, sealer)
    if not cfg.ready:
        return {}
    blocks: list[str] = []
    for it in items:
        head = (
            f"第 {it['n']} 块{'【待判断】' if it.get('ask') else ''} {it.get('time') or ''}"
            + (f" | 和上一块隔 {int(it['gap_min'])} 分钟" if it.get("gap_min") else "")
            + (f" | 地点：{it['place']}" if it.get("place") else "")
            + (f" | 说话的人：{'、'.join(it['speakers'])}" if it.get("speakers") else "")
        )
        blocks.append(head + "\n" + ("（这一块几乎没人说话）" if it.get("quiet") else str(it.get("text") or "")))
    user_prompt = f"日期：{on_d}\n\n" + "\n\n".join(blocks)
    client = brain_llm.LLM(cfg, transport=llm_transport, timeout=300.0, purpose="review.clean")
    try:
        reply = await client.chat(cfg.review_model(), _CUTS_SYSTEM_PROMPT, [{"role": "user", "content": user_prompt}], [],
                                  max_tokens=CUTS_MAX_TOKENS)
        raw = _extract_json_object(reply.text)
    except Exception as exc:  # noqa: BLE001
        log.warning("session cuts failed: %s", str(exc)[:180])
        return {}
    finally:
        await client.aclose()
    out: dict[int, bool] = {}
    for row in raw.get("cuts") or []:
        if not isinstance(row, dict) or not isinstance(row.get("same"), bool):
            continue
        try:
            n = int(row.get("n"))
        except (TypeError, ValueError):
            continue
        if n in want:
            out[n] = bool(row["same"])
    return out


# ---------- V3：整场精读规划 + 混说拆轮 + 话题分节正式对话实录（2026-11-23） ----------

_V3_PLAN_PROMPT = (
    "你是一位顶级的中文/中日双语随身录音速记与精校专家。\n"
    "用户戴着随身录音设备，机器听写（ASR）稿常没有标点、口吃重复、存在严重同音错字或外语/行业谐音，"
    "且嘈杂环境下常把两个人的连续一问一答粘成同一条「多人混着说」。\n\n"
    "请先通读整场原始听写稿，为第二步生成「正式对话实录」做好全局规划，只输出一个合法 JSON 对象：\n"
    "1. `title`（≤24 字）：精炼具体的场次标题（写清核心谈话对象或议题）。\n"
    "2. `summary`（80–220 字）：写给录音主人自己看的全场概览（主人在稿子里叫「我」，不要写「用户」）。\n"
    "3. `participants`（数组）：识别本场真正参与对话的人，每项含 `label`（简洁干净的人名或角色名，如「我」「郭子豪」「唐延」「对方」，"
    "不要把「（推断）」「（身份待核）」写进 label）、`is_self`（bool）、`clues`（一句话说明其发言线/业务线特征）。纯独白只列「我」。\n"
    "4. `fixes`（数组，最多 40 条）：听写错词对照表，每项 `{\"heard\": \"原稿错词（≥2字，原样出现在稿中）\", \"should\": \"正确写法\", \"certain\": true/false}`。\n"
    "   大胆动用生活、商业、签证、税务、科技与日语/英语常识抓错字，不要因保守漏掉明显谐音错字：\n"
    "   - 行业/商业谐音（如「开间的事→开店的事」「发车就抵掉了→开发票就抵掉了」「挂名不上→挂网上」「服务员儿→服务器」「梅炉→煤炉」「正销员→正社员」「记忆游/GO→GEO」「抛离空间→套利空间」「股权设计→谷圈社交」）；\n"
    "   - 日本生活/外语谐音（如「再留→在留」「泰斗演讲→TED 演讲」「高乐扫描法调到三千万→经营管理签新政调到三千万」「卡拉OK→唐揚げ」「有助/涌入→永住」）；\n"
    "   - 语意不通的同音字、前后同一事物听成不同字（如「做舞剧的→做模具的」「全全都加了→全都是假的」）、口吃数字乱码（如「八九九九十个小时→八九、十个小时」）。\n"
    "   90% 以上确定标 `certain: true`，合理语境推测标 `certain: false`。\n"
    "5. `sections`（数组）：把整场所有行号划成连续、首尾相接的段落，每项含 `from`、`to`、`kind`、`keep`、`title`：\n"
    "   - `kind` 只能是：`topic`（有实质内容的对话话题）、`self_note`（有实质思考/计划/备忘价值的独白）、"
    "`chitchat`（饭桌点菜/点酒水/算串数/找碟子/吃撑/落座寒暄）、`self_chatter`（无实质碎碎念/测麦）、"
    "`voice_input`（对 AI/手机语音下指令）、`media`（视频/播客/歌曲旁音）、`bystander`（邻桌旁人/店员闲话）、`transit`（交通广播）、`ambient`（杂音/满屏听不清的破碎残句）。\n"
    "   - 只有 `topic` 和 `self_note` 标 `keep: true`，其余一律 `keep: false`。\n"
    "   - 【防误杀与防切碎】：夹在正事里的短报价/数字/事实（如「做美容」「一个三千块钱，一个五千块钱」）必须留在正事 `topic` 里绝不误杀；"
    "标有 `[声纹提示:疑似非人声]` 的行在嘈杂餐馆常被声纹误判，请完全按语义和上下文裁决：只要是真对话/报价/信息就保留，只有真正的环境杂音/打呼/旁音才折叠；"
    "反之，餐馆开头十几分钟纯点菜、满屏听不清的碎残句、邻桌日语闲聊、刷视频旁音必须标 `keep: false` 收起；"
    "按真正的大议题分章（1 小时谈话通常 4–10 章），中间只夹 1–3 行短插曲不要把同一话题切碎成单句小章。"
)

_V3_DIALOGUE_PROMPT = (
    "你是一位顶级的中文/中日双语随身录音精洗与对话还原专家。\n"
    "任务：把给定正事话题段落的原始听写行，整理成像顶尖人工速记校对过一样的「正式对话实录」。\n\n"
    "核心原则：\n"
    "1. 【彻底拆开混说与未分离问答】：当原始说话人是「多人混着说」或未区分的「说话人」，且一行内包含两人一问一答、插话、视角切换或不同业务线时，"
    "必须拆分成多条独立发言对象，按全局人物发言线标清每条说话人；已通过声纹/手动绑定认出真名或 `[本人]` 的尊重原归属。"
    "`speaker` 只写干净人名或简洁角色名（如「我」「对方」「唐延」），绝不写「（推断）」「（身份待核）」后缀，用 `inferred: true/false` 表达是否推断。"
    "纯独白（`self_note`）不要凭空编第二个人，全归「我」。\n"
    "2. 【合并同人碎句、去口吃废话、100% 忠实原意】：合并同人被切碎的连续句子；去掉结巴重复、纯无意义语气词、孤立的 2–5 字断头残句（如「但是……」「他就在……」）、"
    "以及穿插在正事里无意义的吃菜/点菜插嘴；绝不删减真实事实、数字、报价、人名、立场、情绪和逻辑；绝不改写成干瘪书面总结、不脑补没说过的话；中/日/英混说各保留原语言不翻译。\n"
    "3. 【深度语境纠错】：应用提供的深度纠错词典并顺手修正漏掉的同音/谐音错字；高度确定直接改对，合理推测但不 100% 确定写成 `推测词〔原听写：原词〕`，彻底乱码写 `〔听不清〕`。\n"
    "4. 【精确回溯原始行号】：每条发言必须带 `idxs`（升序整数数组，写明它来自哪些原始 `[行号]`，单行拆多条问答时各条可共用该行号）。\n\n"
    "只输出一个合法 JSON 对象：\n"
    '{"sections": [{"title": "话题标题", "from": 98, "to": 115, "entries": ['
    '{"speaker": "我", "is_self": true, "inferred": false, "time": "17:25", "idxs": [98], "text": "干净口语实录"}]}]}'
)

_V3_SHORT_MERGED_PROMPT = (
    "你是一位顶级的中文/中日双语随身录音速记、精校与对话还原专家。\n"
    "本次是一段较短且结构清晰的随身录音原始听写稿（ASR 稿常缺标点、有口吃或同音错字）。"
    "请在一次通读中同时完成「全局规划」与「正式对话实录精洗」，只输出一个合法 JSON 对象：\n"
    "1. `title`（≤24 字）：精炼具体的场次标题（写清核心谈话对象或议题）。\n"
    "2. `summary`（60–220 字）：写给录音主人自己看的全场概览（主人在稿子里叫「我」，不要写「用户」）。\n"
    "3. `participants`（数组）：识别真正参与对话的人，每项含 `label`（简洁人名或角色名，不带「（推断）」后缀）、`is_self`（bool）、`clues`（发言线特征）。纯独白只列「我」。\n"
    "4. `fixes`（数组，最多 40 条）：听写错词对照表 `{\"heard\": \"原稿错词（≥2字）\", \"should\": \"正确写法\", \"certain\": true/false}`。\n"
    "5. `sections`（数组）：把整场所有行号划成连续段落，每项含 `from`、`to`、`kind`、`keep`、`title`。\n"
    "   - `kind` 只能是：`topic`、`self_note`、`chitchat`、`self_chatter`、`voice_input`、`media`、`bystander`、`transit`、`ambient`；仅 `topic` 和 `self_note` 标 `keep: true`。\n"
    "   - 夹在正事里的短报价、数字、约定、截止时间必须留在 `topic` 内绝不误杀；标有 `[声纹提示:疑似非人声]` 的行按语义裁决。\n"
    "6. `dialogue_sections`（数组）：对所有 `keep: true` 的段落产出「正式对话实录」（若整场均无 `keep: true` 段落，输出 `[]`）：\n"
    "   - 每项为 `{\"title\": \"话题标题\", \"from\": 起始行号, \"to\": 结束行号, \"entries\": [{\"speaker\": \"我\", \"is_self\": true, \"inferred\": false, \"time\": \"17:25\", \"idxs\": [0], \"text\": \"干净口语实录\"}]}`。\n"
    "   - 必须 100% 保留所有承诺/约定、金额/报价、截止日期/时间点、人名与说话人归属（用 `inferred: true/false` 标注是否推断，已确认 `[本人]` 或绑定姓名尊重原归属）；\n"
    "   - 合并同人碎句、拆开混说问答、去掉口吃与无意义语气词，绝不改写成干瘪总结、不脑补未说过的话、中/日/英混说保留原语言；\n"
    "   - 高度确定的同音错字直接改对；合理推测但不 100% 确定写成 `推测词〔原听写：原词〕`；听不清写 `〔听不清〕`；每条发言必须带升序 `idxs` 精确回溯原始 `[行号]`。"
)


def is_short_clean_eligible(
    turns: list[dict[str, Any]],
    *,
    existing_plan: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """判定一场录音是否适合 R1a 单次合并清洗（短且低歧义）；复杂长场次、混说/未分离多说话人或已有规划断点一律走完整二段深度处理。"""
    if isinstance(existing_plan, dict) and existing_plan.get("sections"):
        return False, "existing_plan"
    speech = [t for t in turns if not is_hard_nonspeech(t) and str(t.get("text") or "").strip()]
    if not speech:
        return False, "empty"
    if len(speech) > SHORT_CLEAN_MAX_TURNS:
        return False, "too_many_turns"
    total_chars = sum(min(len(str(t.get("text") or "")), LINE_CLIP) for t in speech)
    if total_chars > SHORT_CLEAN_MAX_CHARS:
        return False, "too_long"
    # 同时检查 speaker_label 与 raw_speaker：任何短场次出现混说或长于 4 行时混说比例超阈，均走二段深度拆轮
    mixed = sum(
        1 for t in speech
        if "混" in str(t.get("speaker_label") or "") or "混" in str(t.get("raw_speaker") or "")
    )
    if mixed > 0 and (len(speech) <= 4 or (mixed / len(speech)) >= SHORT_CLEAN_MAX_MIXED_RATIO):
        return False, "high_mixed_speaker_ratio"
    # 未分离的匿名「说话人/说话人 1/2」占主体（>=3 行且半数以上为非本人未分离行）需要二段全局人物线规划
    unseparated_non_self = sum(
        1 for t in speech
        if not t.get("is_self")
        and _UNSEPARATED_SPK_RE.match(str(t.get("speaker_label") or t.get("raw_speaker") or "").strip()) is not None
    )
    if len(speech) >= 3 and unseparated_non_self >= 2 and (unseparated_non_self / len(speech)) >= 0.5:
        return False, "unseparated_speakers"
    speakers: set[str] = set()
    for t in speech:
        lbl = str(t.get("speaker_label") or "").strip()
        raw = str(t.get("raw_speaker") or "").strip()
        chosen = raw if (lbl in _GENERIC_SPEAKER_LABELS and raw) else (lbl or raw)
        if chosen and chosen not in _GENERIC_SPEAKER_LABELS:
            speakers.add(chosen)
    if len(speakers) > SHORT_CLEAN_MAX_SPEAKERS:
        return False, "too_many_speakers"
    return True, "short_unambiguous"


def _clean_speaker_label(name: str) -> str:
    s = re.sub(r"[（(](?:推断|身份待核|待确认|未知)[）)]", "", str(name or "")).strip()
    return s[:24] or "说话人"


def _normalize_plan_sections(raw_secs: Any, turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把规划段落收成连续且只包含有效行号的规范列表；无清晰长句的非人声自动标 ambient/False。"""
    nonspeech = {int(t["idx"]) for t in turns if is_hard_nonspeech(t)}
    valid_idxs = [int(t["idx"]) for t in turns if int(t["idx"]) not in nonspeech]
    if not valid_idxs:
        return []
    lo_all, hi_all = valid_idxs[0], valid_idxs[-1]
    out: list[dict[str, Any]] = []
    if isinstance(raw_secs, list):
        for s in raw_secs:
            if not isinstance(s, dict):
                continue
            try:
                f_i = max(lo_all, min(hi_all, int(s.get("from", s.get("to")))))
                t_i = max(lo_all, min(hi_all, int(s.get("to", s.get("from")))))
            except (TypeError, ValueError):
                continue
            if f_i > t_i:
                f_i, t_i = t_i, f_i
            kind = str(s.get("kind") or s.get("scene") or "unclear").strip().lower()
            scene = _PLAN_KIND_TO_SCENE.get(kind, "unclear")
            keep = bool(s["keep"]) if "keep" in s and s["keep"] is not None else SCENE_KEEP_DEFAULT[scene]
            out.append({
                "from": f_i,
                "to": t_i,
                "kind": kind if kind in _PLAN_KIND_TO_SCENE else scene,
                "scene": scene,
                "keep": keep,
                "title": str(s.get("title") or s.get("reason") or "").strip()[:80],
            })
    out.sort(key=lambda x: (x["from"], x["to"]))
    return out


async def call_llm_session_plan(
    *,
    turns: list[dict[str, Any]],
    on_d: str,
    place: str = "",
    names: list[str] | None = None,
    user_note: str = "",
    owner_hint: str = "",
    cross_context: str = "",
    cfg: Any = None,
    conn: Any = None,
    sealer: Any = None,
    llm_transport: Any = None,
) -> tuple[dict[str, Any] | None, str]:
    """V3 第 1 步：通读整场非杂音原话，一次产出标题、概览、人物线、深度纠错表与话题分节。"""
    if cfg is None:
        if conn is None or sealer is None:
            return None, "缺少模型配置"
        cfg = await brain_llm.load_config(conn, sealer)
    if not cfg.ready:
        return None, "模型网关尚未启用"
    speech = [t for t in turns if not is_hard_nonspeech(t) and str(t.get("text") or "").strip()]
    if not speech:
        return {"title": "", "summary": "", "participants": [], "fixes": [], "sections": [], "_model": ""}, ""

    script_lines = [_script_line(t) for t in speech]
    script = "\n".join(script_lines)
    if len(script) > BRIEF_MAX_CHARS:
        half = BRIEF_MAX_CHARS // 2
        script = script[:half] + "\n……（中间略）……\n" + script[-half:]
    known = [n for n in dict.fromkeys(x.strip() for x in (names or []) if x and x.strip())][:BRIEF_MAX_NAMES]
    lo_i, hi_i = int(speech[0]["idx"]), int(speech[-1]["idx"])
    user_prompt = (
        f"日期：{on_d} | 地点：{place or '未知'} | 行号范围：{lo_i} ~ {hi_i}（共 {len(speech)} 行）\n"
        + (f"【录音主人背景线索】{owner_hint.strip()[:300]}\n" if owner_hint and owner_hint.strip() else "")
        + (f"【用户补充背景】{user_note.strip()[:300]}\n" if user_note and user_note.strip() else "")
        + (f"{cross_context.strip()}\n" if cross_context and cross_context.strip() else "")
        + (f"【已知人名】{'、'.join(known)}\n" if known else "")
        + "\n【整场原始听写稿】\n"
        + script
    )
    model = cfg.review_model()
    client = brain_llm.LLM(cfg, transport=llm_transport, timeout=300.0, purpose="review.clean")
    try:
        for attempt in range(2):
            try:
                reply = await client.chat(
                    model, _V3_PLAN_PROMPT, [{"role": "user", "content": user_prompt}], [],
                    max_tokens=PLAN_MAX_TOKENS,
                )
                parsed = _extract_json_object(reply.text)
                parsed["_model"] = str(model)
                return parsed, ""
            except brain_llm.OverBudget as exc:
                return None, f"额度不足：{str(exc)[:120]}"
            except brain_llm.LLMError as exc:
                log.warning("v3 session plan gateway error: %s", str(exc)[:180])
                if rate_limited(exc):
                    return None, RATE_LIMITED_NOTE
                return None, f"整场精读规划请求失败：{str(exc)[:120]}"
            except Exception as exc:  # noqa: BLE001
                log.warning("v3 session plan parse failed (try %s): %s", attempt + 1, str(exc)[:180])
                if rate_limited(exc):
                    return None, RATE_LIMITED_NOTE
        return None, "整场精读规划未返回合法结果"
    finally:
        await client.aclose()


async def call_llm_dialogue_clean(
    *,
    turns: list[dict[str, Any]],
    plan: dict[str, Any],
    sections: list[dict[str, Any]],
    on_d: str,
    place: str = "",
    user_note: str = "",
    cross_context: str = "",
    cfg: Any = None,
    conn: Any = None,
    sealer: Any = None,
    llm_transport: Any = None,
) -> tuple[dict[str, Any] | None, str]:
    """V3 第 2 步：对保留的正事章节按 ≤5000 字且 ≤160 行切小批并发精洗，产出分话题、拆好说话人的正式对话实录。"""
    if cfg is None:
        if conn is None or sealer is None:
            return None, "缺少模型配置"
        cfg = await brain_llm.load_config(conn, sealer)
    if not cfg.ready:
        return None, "模型网关尚未启用"
    kept_secs = [s for s in sections if s.get("keep")]
    model = cfg.review_model()
    if not kept_secs:
        return {"sections": [], "_model": str(model), "batches": 0, "failed_batches": 0}, ""

    by_idx = {int(t["idx"]): t for t in turns}
    speech_idxs = [int(t["idx"]) for t in turns if not is_hard_nonspeech(t) and str(t.get("text") or "").strip()]
    pos_map = {idx: pos for pos, idx in enumerate(speech_idxs)}
    line_map = {int(t["idx"]): _script_line(t) for t in turns}

    unit_secs: list[dict[str, Any]] = []
    for sec in kept_secs:
        sec_idxs = [i for i in speech_idxs if sec["from"] <= i <= sec["to"]]
        if not sec_idxs:
            continue
        sub_start, sub_chars, sub_turns = sec_idxs[0], 0, 0
        prev_i = sec_idxs[0]
        for i in sec_idxs:
            c_len = min(len(str((by_idx.get(i) or {}).get("text") or "")), LINE_CLIP)
            if i > sub_start and (
                sub_chars + c_len > DIALOGUE_BATCH_CHARS - 200
                or sub_turns >= DIALOGUE_BATCH_TURNS
            ):
                unit_secs.append({**sec, "from": sub_start, "to": prev_i})
                sub_start, sub_chars, sub_turns = i, 0, 0
            sub_chars += c_len
            sub_turns += 1
            prev_i = i
        unit_secs.append({**sec, "from": sub_start, "to": sec_idxs[-1]})

    batches: list[list[dict[str, Any]]] = []
    cur_b: list[dict[str, Any]] = []
    cur_chars = 0
    cur_turns = 0
    for sec in unit_secs:
        sec_idxs = [i for i in speech_idxs if sec["from"] <= i <= sec["to"]]
        sec_chars = sum(min(len(str((by_idx.get(i) or {}).get("text") or "")), LINE_CLIP) for i in sec_idxs)
        sec_turns = len(sec_idxs)
        if cur_b and (
            cur_chars + sec_chars > DIALOGUE_BATCH_CHARS
            or cur_turns + sec_turns > DIALOGUE_BATCH_TURNS
        ):
            batches.append(cur_b)
            cur_b, cur_chars, cur_turns = [], 0, 0
        cur_b.append(sec)
        cur_chars += sec_chars
        cur_turns += sec_turns
    if cur_b:
        batches.append(cur_b)

    participants_txt = json.dumps(plan.get("participants") or [], ensure_ascii=False)
    fixes_txt = "\n".join(
        f"- {f.get('heard')} → {f.get('should')}" + ("" if f.get("certain", True) else "（语境推测）")
        for f in (plan.get("fixes") or [])
        if isinstance(f, dict) and f.get("heard") and f.get("should")
    )
    summary_txt = own_voice(str(plan.get("summary") or ""))[:400]
    client = brain_llm.LLM(cfg, transport=llm_transport, timeout=300.0, purpose="review.clean")
    gate = asyncio.Semaphore(CONCURRENCY)
    limited: list[int] = []

    async def one(n: int, secs: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
        blocks: list[str] = []
        for sec in secs:
            f_i, t_i = int(sec["from"]), int(sec["to"])
            first_pos = pos_map.get(f_i, 0)
            ctx_idxs = speech_idxs[max(0, first_pos - 4):first_pos]
            body_idxs = [i for i in speech_idxs if f_i <= i <= t_i]
            b = f"### 话题段落：{sec.get('title') or ''}（行号 {f_i} ~ {t_i}，类型：{sec.get('kind')}）\n"
            if ctx_idxs:
                b += "（前文衔接，仅供参考不要输出）\n" + "\n".join(line_map[i] for i in ctx_idxs if i in line_map) + "\n"
            b += "（以下为需要精洗输出的原始行）\n" + "\n".join(line_map[i] for i in body_idxs if i in line_map)
            blocks.append(b)
        user_msg = (
            f"日期：{on_d} | 地点：{place or '未知'}\n"
            + (f"【用户补充背景】{user_note.strip()[:300]}\n" if user_note and user_note.strip() else "")
            + (f"{cross_context.strip()[:1200]}\n" if cross_context and cross_context.strip() else "")
            + (f"【整场概览】{summary_txt}\n" if summary_txt else "")
            + f"【人物与发言线】{participants_txt}\n"
            + (f"【深度纠错词典】\n{fixes_txt}\n" if fixes_txt else "")
            + "\n"
            + "\n\n".join(blocks)
        )
        for attempt in range(TIDY_BATCH_TRIES):
            async with gate:
                try:
                    reply = await client.chat(
                        model, _V3_DIALOGUE_PROMPT, [{"role": "user", "content": user_msg}], [],
                        max_tokens=DIALOGUE_MAX_TOKENS,
                    )
                    if reply.truncated:
                        raise ValueError(f"输出在 max_tokens={DIALOGUE_MAX_TOKENS} 处截断（{len(reply.text)} 字）")
                    parsed = _extract_json_object(reply.text)
                    got_secs = [x for x in (parsed.get("sections") or []) if isinstance(x, dict)]
                    if got_secs:
                        return got_secs
                except brain_llm.OverBudget as exc:
                    log.warning("v3 dialogue batch %s/%s over budget: %s", n + 1, len(batches), str(exc)[:160])
                    return None
                except Exception as exc:  # noqa: BLE001
                    log.warning("v3 dialogue batch %s/%s failed (try %s): %s", n + 1, len(batches), attempt + 1, str(exc)[:180])
                    if rate_limited(exc):
                        limited.append(1)
                        return None
        return None

    try:
        parts = await asyncio.gather(*(one(n, b) for n, b in enumerate(batches)))
    finally:
        await client.aclose()
    if limited:
        return None, RATE_LIMITED_NOTE
    failed = sum(1 for x in parts if x is None)
    if failed * 2 > len(batches):
        return None, f"精洗模型有 {failed}/{len(batches)} 段没返回"
    merged: list[dict[str, Any]] = []
    for p in parts:
        if p:
            merged.extend(p)
    return {"sections": merged, "_model": str(model), "batches": len(batches), "failed_batches": failed}, ""


async def call_llm_short_session_clean(
    *,
    turns: list[dict[str, Any]],
    on_d: str,
    place: str = "",
    names: list[str] | None = None,
    user_note: str = "",
    owner_hint: str = "",
    cross_context: str = "",
    cfg: Any = None,
    conn: Any = None,
    sealer: Any = None,
    llm_transport: Any = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str]:
    """R1a 短且低歧义录音单次合并清洗：一次模型调用同时产出全局规划与正式对话实录。

    返回 (plan, dialogue_raw, err)：
    - 成功：plan 与 dialogue_raw 均非 None，err == ""；
    - 仅规划完整但对话实录缺失/覆盖不足：返回 (plan, None, "dialogue_incomplete")，由上层复用 plan 仅补跑 Step 2（绝不浪费规划）；
    - 限流/超预算：返回 (None, None, err) 立即终止；
    - 解析失败或截断：返回 (None, None, "fallback") 交由上层平滑回退至二段深度处理。
    """
    if cfg is None:
        if conn is None or sealer is None:
            return None, None, "缺少模型配置"
        cfg = await brain_llm.load_config(conn, sealer)
    if not cfg.ready:
        return None, None, "模型网关尚未启用"
    speech = [t for t in turns if not is_hard_nonspeech(t) and str(t.get("text") or "").strip()]
    if not speech:
        empty_plan = {"title": "", "summary": "", "participants": [], "fixes": [], "sections": [], "_model": ""}
        return empty_plan, {"sections": [], "_model": "", "batches": 0, "failed_batches": 0, "mode": "short_single_pass"}, ""

    script = "\n".join(_script_line(t) for t in speech)
    known = [n for n in dict.fromkeys(x.strip() for x in (names or []) if x and x.strip())][:BRIEF_MAX_NAMES]
    lo_i, hi_i = int(speech[0]["idx"]), int(speech[-1]["idx"])
    user_prompt = (
        f"日期：{on_d} | 地点：{place or '未知'} | 行号范围：{lo_i} ~ {hi_i}（共 {len(speech)} 行）\n"
        + (f"【录音主人背景线索】{owner_hint.strip()[:300]}\n" if owner_hint and owner_hint.strip() else "")
        + (f"【用户补充背景】{user_note.strip()[:300]}\n" if user_note and user_note.strip() else "")
        + (f"{cross_context.strip()}\n" if cross_context and cross_context.strip() else "")
        + (f"【已知人名】{'、'.join(known)}\n" if known else "")
        + "\n【整场原始听写稿】\n"
        + script
    )
    model = cfg.review_model()
    client = brain_llm.LLM(cfg, transport=llm_transport, timeout=300.0, purpose="review.clean")
    try:
        try:
            reply = await client.chat(
                model, _V3_SHORT_MERGED_PROMPT, [{"role": "user", "content": user_prompt}], [],
                max_tokens=SHORT_CLEAN_MAX_TOKENS,
            )
            if reply.truncated:
                log.warning("r1a short clean truncated at max_tokens=%s, falling back to staged v3", SHORT_CLEAN_MAX_TOKENS)
                return None, None, "fallback"
            parsed = _extract_json_object(reply.text)
        except brain_llm.OverBudget as exc:
            return None, None, f"额度不足：{str(exc)[:120]}"
        except brain_llm.LLMError as exc:
            log.warning("r1a short clean gateway error: %s", str(exc)[:180])
            if rate_limited(exc):
                return None, None, RATE_LIMITED_NOTE
            return None, None, f"整场精读规划请求失败：{str(exc)[:120]}"
        except Exception as exc:  # noqa: BLE001
            log.warning("r1a short clean parse failed, falling back to staged v3: %s", str(exc)[:180])
            if rate_limited(exc):
                return None, None, RATE_LIMITED_NOTE
            return None, None, "fallback"
    finally:
        await client.aclose()

    sections = _normalize_plan_sections(parsed.get("sections"), turns)
    if not sections:
        return None, None, "fallback"
    plan = {
        "title": parsed.get("title") or "",
        "summary": parsed.get("summary") or "",
        "participants": parsed.get("participants") or [],
        "fixes": parsed.get("fixes") or [],
        "sections": parsed.get("sections") or [],
        "_model": str(model),
    }
    kept_secs = [s for s in sections if s.get("keep")]
    if not kept_secs:
        return plan, {"sections": [], "_model": str(model), "batches": 0, "failed_batches": 0, "mode": "short_single_pass"}, ""

    raw_dlg = parsed.get("dialogue_sections")
    if not isinstance(raw_dlg, list) or not raw_dlg:
        return plan, None, "dialogue_incomplete"

    speech_by_idx = {int(t["idx"]): t for t in speech}
    speech_idx_set = set(speech_by_idx)
    kept_speech_idxs = {i for s in kept_secs for i in speech_idx_set if s["from"] <= i <= s["to"]}
    subst_kept_turns = [
        speech_by_idx[i] for i in sorted(kept_speech_idxs)
        if len(_MEANINGFUL_RE.findall(str(speech_by_idx[i].get("text") or ""))) >= 6
    ]
    subst_idxs = {int(t["idx"]) for t in subst_kept_turns}
    valid_secs: list[dict[str, Any]] = []
    covered_idxs: set[int] = set()
    valid_entries: list[dict[str, Any]] = []
    for ds in raw_dlg:
        if not isinstance(ds, dict):
            continue
        ents = [e for e in (ds.get("entries") or []) if isinstance(e, dict) and strip_lead(str(e.get("text") or ""))]
        if not ents:
            continue
        for e in ents:
            valid_entries.append(e)
            for raw_i in (e.get("idxs") or []):
                try:
                    ii = int(raw_i)
                except (TypeError, ValueError):
                    continue
                if ii in speech_idx_set:
                    covered_idxs.add(ii)
        valid_secs.append(ds)

    if not valid_entries:
        return plan, None, "dialogue_incomplete"

    # 1) 实质正事行号覆盖度门禁：<=4 行要求 100% 覆盖，>4 行要求 >=85% 覆盖，杜绝静默丢句
    if subst_idxs:
        min_cov = len(subst_idxs) if len(subst_idxs) <= 4 else math.ceil(len(subst_idxs) * 0.85)
        if len(covered_idxs & subst_idxs) < min_cov:
            log.warning(
                "r1a short clean incomplete coverage (%d/%d substantive kept turns), reusing plan for step 2",
                len(covered_idxs & subst_idxs), len(subst_idxs),
            )
            return plan, None, "dialogue_incomplete"

    # 2) 反过度浓缩/吞内容门禁：输出有效字数低于实质原话 45% 时拒收单次结果，改走二段精洗
    dlg_all_text = "\n".join(strip_lead(str(e.get("text") or "")) for e in valid_entries)
    subst_chars = sum(len(_MEANINGFUL_RE.findall(str(t.get("text") or ""))) for t in subst_kept_turns)
    dlg_chars = len(_MEANINGFUL_RE.findall(dlg_all_text))
    if subst_chars >= 40 and dlg_chars < int(subst_chars * 0.45):
        log.warning("r1a short clean over-compressed (%d/%d chars), reusing plan for step 2", dlg_chars, subst_chars)
        return plan, None, "dialogue_incomplete"

    # 3) 数字/金额/日期保真门禁：实质原话含数字/金额表达时，输出不能清空或大幅丢失数字密度
    in_nums = [m for t in subst_kept_turns for m in _NUM_EXPR_RE.findall(str(t.get("text") or ""))]
    out_nums = _NUM_EXPR_RE.findall(dlg_all_text)
    if in_nums and len(out_nums) < max(1, len(in_nums) // 2):
        log.warning("r1a short clean lost numeric details (%d -> %d), reusing plan for step 2", len(in_nums), len(out_nums))
        return plan, None, "dialogue_incomplete"

    # 4) 说话人归属防坍塌门禁：实质保留行同时含已确认本人与已确认他人时，输出不得全部塌缩到同一侧
    has_confirmed_self = any(bool(t.get("is_self")) for t in subst_kept_turns)
    has_confirmed_other = any(
        (not t.get("is_self")) and str(t.get("speaker_label") or "").strip() not in _GENERIC_SPEAKER_LABELS
        for t in subst_kept_turns
    )
    if has_confirmed_self and has_confirmed_other:
        out_has_self = any(bool(e.get("is_self")) or _clean_speaker_label(str(e.get("speaker") or "")) == "我" for e in valid_entries)
        out_has_other = any(not (bool(e.get("is_self")) or _clean_speaker_label(str(e.get("speaker") or "")) == "我") for e in valid_entries)
        if not (out_has_self and out_has_other):
            log.warning("r1a short clean collapsed speaker attribution, reusing plan for step 2")
            return plan, None, "dialogue_incomplete"

    return plan, {"sections": valid_secs, "_model": str(model), "batches": 1, "failed_batches": 0, "mode": "short_single_pass"}, ""


def dialogue_ready(clean: dict[str, Any] | None) -> bool:
    """清洗结果是否包含可用的 V3 正式对话实录。"""
    dlg = (clean or {}).get("dialogue")
    return isinstance(dlg, dict) and int(dlg.get("version") or 0) >= DIALOGUE_VERSION and isinstance(dlg.get("sections"), list)


def build_v3_clean(
    turns: list[dict[str, Any]],
    plan: dict[str, Any],
    dialogue_raw: dict[str, Any] | None,
    *,
    user_note: str = "",
) -> dict[str, Any]:
    """把 V3 规划与正式对话实录收成兼容旧接口（turns/brief/tidy）的稳定 clean 对象。"""
    by_idx = {int(t["idx"]): t for t in turns}
    known_idxs = set(by_idx)
    sections = _normalize_plan_sections(plan.get("sections"), turns)
    raw_for_validate = {
        "source": "llm_clean",
        "usable_summary": own_voice(str(plan.get("summary") or ""))[:240],
        "segments": [
            {"from": s["from"], "to": s["to"], "scene": s["scene"], "keep": s["keep"], "reason": s["title"]}
            for s in sections
        ],
    }
    clean = validate_transcript_clean(raw_for_validate, turns)
    model = str((dialogue_raw or {}).get("_model") or plan.get("_model") or "")
    clean["model"] = model

    brief = validate_brief({"summary": plan.get("summary") or "", "fixes": plan.get("fixes") or []}, turns)
    if brief.get("summary") or brief.get("fixes"):
        clean["brief"] = brief

    norm_participants: list[dict[str, Any]] = []
    for p in plan.get("participants") or []:
        if not isinstance(p, dict):
            continue
        label = _clean_speaker_label(str(p.get("label") or ""))
        norm_participants.append({
            "label": label,
            "is_self": bool(p.get("is_self")),
            "clues": str(p.get("clues") or "").strip()[:160],
        })

    norm_sections: list[dict[str, Any]] = []
    # 同标题相邻子批（因单章 >2800 字被切分）自动合并，保持阅读顺滑
    raw_dlg_secs = (dialogue_raw or {}).get("sections") or []
    for ds in raw_dlg_secs:
        if not isinstance(ds, dict):
            continue
        entries: list[dict[str, Any]] = []
        for e in ds.get("entries") or []:
            if not isinstance(e, dict):
                continue
            txt = strip_lead(str(e.get("text") or ""))
            if not txt:
                continue
            idxs_clean: list[int] = []
            for raw_i in (e.get("idxs") or []):
                try:
                    ii = int(raw_i)
                except (TypeError, ValueError):
                    continue
                if ii in known_idxs and ii not in idxs_clean:
                    idxs_clean.append(ii)
            idxs_clean.sort()
            first_t = by_idx.get(idxs_clean[0]) if idxs_clean else None
            spk = _clean_speaker_label(str(e.get("speaker") or (first_t.get("speaker_label") if first_t else "")))
            time_lbl = str(e.get("time") or (first_t.get("time_label") if first_t else "") or "").strip()[:16]
            entries.append({
                "speaker": spk,
                "is_self": bool(e.get("is_self")) or spk == "我",
                "inferred": bool(e.get("inferred")),
                "time": time_lbl,
                "idxs": idxs_clean,
                "text": txt,
            })
        if not entries:
            continue
        title = str(ds.get("title") or "").strip()[:80]
        f_i = min((e["idxs"][0] for e in entries if e["idxs"]), default=int(ds.get("from") or 0))
        t_i = max((e["idxs"][-1] for e in entries if e["idxs"]), default=int(ds.get("to") or f_i))
        if norm_sections and title and norm_sections[-1]["title"] == title:
            norm_sections[-1]["entries"].extend(entries)
            norm_sections[-1]["to"] = max(norm_sections[-1]["to"], t_i)
        else:
            norm_sections.append({"title": title or "对话记录", "from": f_i, "to": t_i, "entries": entries})

    dropped_sections = [
        {"from": s["from"], "to": s["to"], "scene": s["scene"], "label": SCENE_LABELS_ZH.get(s["scene"], s["scene"]), "title": s["title"]}
        for s in sections if not s.get("keep")
    ]
    if dialogue_raw is not None:
        clean["dialogue"] = {
            "version": DIALOGUE_VERSION,
            "model": model,
            "title": str(plan.get("title") or "").strip()[:40],
            "summary": own_voice(str(plan.get("summary") or ""))[:400],
            "note": (user_note or "").strip()[:300],
            "participants": norm_participants,
            "sections": norm_sections,
            "dropped": dropped_sections,
        }
        # 回填 turns[].tidy / filler，保证 recording_text（虹夏上下文与回忆检索）与旧接口无缝读取精洗后的干净文本
        per_idx_entries: dict[int, list[dict[str, Any]]] = {}
        absorbed_idxs: set[int] = set()
        for sec in norm_sections:
            for e in sec["entries"]:
                if not e["idxs"]:
                    continue
                head = e["idxs"][0]
                per_idx_entries.setdefault(head, []).append(e)
                for tail in e["idxs"][1:]:
                    absorbed_idxs.add(tail)
        changed = filler = 0
        for row in clean.get("turns") or []:
            ridx = int(row["idx"])
            if not row.get("keep"):
                continue
            es = per_idx_entries.get(ridx)
            if es:
                if len(es) == 1:
                    row["tidy"] = es[0]["text"]
                else:
                    row["tidy"] = "\n".join(f"{x['speaker']}：{x['text']}" for x in es)
                changed += 1
            elif ridx in absorbed_idxs:
                row["filler"] = True
                filler += 1
        clean["tidy"] = {
            "source": TIDY_SOURCE,
            "version": max(TIDY_VERSION, DIALOGUE_VERSION),
            "at": datetime.now(timezone.utc).isoformat(),
            "model": model,
            "lines": sum(1 for r in (clean.get("turns") or []) if r.get("keep")),
            "changed": changed,
            "filler": filler,
            "missed": 0,
            "batches": int(dialogue_raw.get("batches") or 0),
            "failed_batches": int(dialogue_raw.get("failed_batches") or 0),
            "mode": str(dialogue_raw.get("mode") or "staged_v3"),
        }
    clean["v3_plan"] = {
        "title": str(plan.get("title") or "").strip()[:40],
        "summary": own_voice(str(plan.get("summary") or ""))[:400],
        "participants": norm_participants,
        "fixes": brief.get("fixes") or [],
        "sections": sections,
        "_model": str(plan.get("_model") or model),
    }
    return clean


async def clean_session_v3(
    *,
    turns: list[dict[str, Any]],
    on_d: str,
    place: str = "",
    names: list[str] | None = None,
    user_note: str = "",
    owner_hint: str = "",
    cross_context: str = "",
    existing_plan: dict[str, Any] | None = None,
    on_plan: Any = None,
    allow_short_merge: bool = True,
    cfg: Any = None,
    conn: Any = None,
    sealer: Any = None,
    llm_transport: Any = None,
) -> tuple[dict[str, Any] | None, str]:
    """V3 统一精洗入口：
    - 短且低歧义场次（R1a）：默认单次合并产出规划与正式对话实录；若对话部分不完整则复用已产出规划仅补跑 Step 2，若失败则平滑回退二段深度处理；
    - 长/复杂/高混说场次或已有规划断点：走完整 Step 1 整场精读规划（on_plan 落盘）+ Step 2 并发混说拆轮精洗。"""
    plan: dict[str, Any] | None = None
    if isinstance(existing_plan, dict) and existing_plan.get("sections"):
        plan = existing_plan
    elif allow_short_merge and is_short_clean_eligible(turns, existing_plan=existing_plan)[0]:
        s_plan, s_dlg, s_err = await call_llm_short_session_clean(
            turns=turns, on_d=on_d, place=place, names=names,
            user_note=user_note, owner_hint=owner_hint, cross_context=cross_context,
            cfg=cfg, conn=conn, sealer=sealer, llm_transport=llm_transport,
        )
        if s_err == RATE_LIMITED_NOTE or s_err.startswith(("额度不足：", "整场精读规划请求失败：")) or s_err in ("缺少模型配置", "模型网关尚未启用"):
            return None, s_err
        if s_plan is not None and s_dlg is not None:
            return build_v3_clean(turns, s_plan, s_dlg, user_note=user_note), ""
        if s_plan is not None:
            plan = s_plan
            if on_plan is not None:
                await on_plan(plan)

    if plan is None:
        plan, err = await call_llm_session_plan(
            turns=turns, on_d=on_d, place=place, names=names,
            user_note=user_note, owner_hint=owner_hint, cross_context=cross_context,
            cfg=cfg, conn=conn, sealer=sealer, llm_transport=llm_transport,
        )
        if plan is None:
            return None, err
        if on_plan is not None:
            await on_plan(plan)
    sections = _normalize_plan_sections(plan.get("sections"), turns)
    dialogue_raw, d_err = await call_llm_dialogue_clean(
        turns=turns, plan=plan, sections=sections,
        on_d=on_d, place=place, user_note=user_note, cross_context=cross_context,
        cfg=cfg, conn=conn, sealer=sealer, llm_transport=llm_transport,
    )
    if dialogue_raw is None:
        if d_err == RATE_LIMITED_NOTE:
            return None, d_err
        return build_v3_clean(turns, plan, None, user_note=user_note), d_err
    return build_v3_clean(turns, plan, dialogue_raw, user_note=user_note), ""


def dialogue_self_turn_indices(clean: dict[str, Any] | None) -> tuple[set[int], set[int]]:
    """从 V3 正式对话实录中提取归属于本人（is_self=True）和归属于他人（is_self=False）的原始行号集合。
    混说行拆轮后可能同时出现在两个集合中，供深度剖析精准放行本人与对方维度锚定。"""
    self_idxs: set[int] = set()
    other_idxs: set[int] = set()
    if not dialogue_ready(clean):
        return self_idxs, other_idxs
    for sec in (clean or {}).get("dialogue", {}).get("sections") or []:
        if not isinstance(sec, dict):
            continue
        for e in sec.get("entries") or []:
            if not isinstance(e, dict):
                continue
            is_self = bool(e.get("is_self")) or str(e.get("speaker") or "").strip() == "我"
            bucket = self_idxs if is_self else other_idxs
            for raw_i in e.get("idxs") or []:
                try:
                    bucket.add(int(raw_i))
                except (TypeError, ValueError):
                    continue
    return self_idxs, other_idxs


def script_lines_from_dialogue(clean: dict[str, Any] | None, turns: list[dict[str, Any]]) -> list[str] | None:
    """若存在 V3 正式对话实录，生成带原始 [idx] 锚定行号的干净剧本供深度剖析使用；无则返回 None。"""
    if not dialogue_ready(clean):
        return None
    secs = (clean or {}).get("dialogue", {}).get("sections") or []
    if not secs:
        return None
    by_idx = {int(t["idx"]): t for t in turns}
    lines: list[str] = []
    for sec in secs:
        title = str(sec.get("title") or "").strip()
        if title:
            lines.append(f"=== 话题：{title} ===")
        for e in sec.get("entries") or []:
            idxs = [int(i) for i in (e.get("idxs") or []) if int(i) in by_idx]
            anchor_idx = idxs[0] if idxs else None
            orig_t = by_idx.get(anchor_idx) if anchor_idx is not None else {}
            orig_t = orig_t or {}
            confirmed_self = any(bool((by_idx.get(i) or {}).get("is_self")) for i in idxs)
            inferred_self = bool(e.get("is_self")) or str(e.get("speaker") or "").strip() == "我"
            flagged = any(bool((by_idx.get(i) or {}).get("flagged")) for i in idxs)
            time_lbl = e.get("time") or orig_t.get("time_label") or ""
            spk = e.get("speaker") or orig_t.get("speaker_label") or "说话人"
            if confirmed_self:
                role_tag = " [本人]"
            elif inferred_self:
                role_tag = " [语境推断本人]"
            elif e.get("inferred"):
                role_tag = " [推断]"
            else:
                role_tag = ""
            idx_prefix = f"[{anchor_idx}] " if anchor_idx is not None else ""
            lines.append(
                f"{idx_prefix}({time_lbl}) {spk}"
                f"{role_tag}"
                f"{' [★重点]' if flagged else ''}：{e.get('text') or ''}"
            )
    return lines or None
