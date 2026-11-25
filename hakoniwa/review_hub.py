"""复盘模块（一日复盘 + 录音复盘 + 足迹地图，2026-11-14 年轮  / ）。

核心设计原则：
1. 自然日切日窗口：[当日 00:00, 次日 00:00)。
2. 聚块成场（Session Merging）：将碎切片 day_recordings 聚成 recording_sessions，仅极短空白/测麦归为 noise，其余交由强模型清洗与定级。
3. 原话锚点校验：优先按原生 turn_idx 回锚剧本行，其次按 _best_anchor_similarity 匹配真实原话。
4. 跨时间前后矛盾比对：关联 people.id 时拉取过往 interactions、promises 及近期 mail_info（仅具 mail 权限时）核验。
5. 清醒导师模式：零鸡汤，未跑模型时仅展示客观实测事实，不编造说教模板。
6. 一键可撤销入库：所有落库动作统一经 actions.execute + butler_items 单事务记录撤销快照。
"""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import json
import logging
import math
import re
import sys
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

import asyncpg
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import calendar_hub, daytalk, domains, gdrive, life_sense, living_desk, observatory, place_names, footprint, recording_text, review_analysis, review_auto, review_day24, review_footprints, review_rhythm, screen_time, transcript_clean, viewer, voice
from .auth import Principal
# 录音逐句的读法、拼行、说话人代号和清洗指纹都在 recording_text（规范 4：录音一个出处）；这里留原名给调用方
from .recording_text import GENERIC_SPEAKER, TURN_BREAK_GAP_S, TURN_MAX_CHARS, attach_sentences, turns_hash, voice_label  # noqa: F401
from . import card_actions as actions, confirm_cards as butler_items
from .brain import llm as brain_llm
from .config import Settings
from .seal import Sealer

log = logging.getLogger("hakoniwa.review_hub")

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MIN_ANCHOR_SIMILARITY = 0.68
MERGE_GAP_DIRECT = timedelta(minutes=12)
MERGE_GAP_SAME_PLACE = timedelta(minutes=30)
MAX_SESSION_SPAN = timedelta(minutes=75)        # 还没按内容判过的：挨着就并，但一场最多这么长
HARD_SESSION_SPAN = timedelta(hours=4)          # 按内容判成「还是同一件事」的：一场最多这么长
CUTS_KEY = "review.cuts:{d}"                    # 一天的切点判定：{录音块: {"after": 它前面那块, "same": 接着 / 另起}}
CUT_SINCE_KEY = "review.cut_since"              # 从哪一天起按内容切场；更早的日子不动（已经洗过、剖析过的不为换切法重做）
CUT_DIGEST_HEAD, CUT_DIGEST_TAIL = 1500, 1000   # W2-4：判切点时每块给模型看开头 1500 字和结尾 1000 字
CUT_CONTEXT_CHUNKS = 2                          # 待判的块前面带几块已经判过的当上文
_WEEKDAY_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_HEALTH_CATEGORY_ORDER = (
    "睡眠与恢复",
    "日常活动",
    "心血管与呼吸",
    "听觉与环境",
    "身体成分",
    "其他体征",
)

# 说话人前缀识别：如「说话人A：」「[02:14] 说话人 1:」「我：」「导师：」「Speaker B:」
_SPEAKER_LINE_RE = recording_text.SPEAKER_LINE_RE
_SELF_LABELS = recording_text.SELF_LABELS
_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_MEANINGFUL_CHAR_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ffA-Za-z0-9]")
_NOISE_FILLER_RE = re.compile(r"^[\s，。！？、…,.!?嗯啊哦呃唔えーあーうんテスト测试喂哈嘿]+$")


class ReviewError(Exception):
    """复盘业务校验错误（返回 400 / 404 / 409）。"""

    def __init__(self, detail: str, status_code: int = 400, code: str = "review_error") -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code
        self.code = code


def review_window(on_d: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """复盘自然日窗口：[当日 00:00, 次日 00:00)。"""
    lo = datetime(on_d.year, on_d.month, on_d.day, 0, 0, tzinfo=tz)
    return lo, lo + timedelta(days=1)


def logical_review_date(dt: datetime, tz: ZoneInfo) -> date:
    """自然日归属：按所在时区的真实日历日归属。"""
    return dt.astimezone(tz).date()


def parse_target_date(raw: str | None, today_d: date) -> date:
    s = (raw or "").strip()
    if s and DATE_RE.match(s):
        try:
            d = date.fromisoformat(s)
            if 1970 <= d.year <= 2100:
                return d
        except ValueError:
            pass
    return today_d


def _safe_open(sealer: Sealer, val: str | None) -> str:
    if not val:
        return ""
    try:
        return sealer.open(val) or ""
    except Exception:  # noqa: BLE001
        return ""


def _fmt_yen_or_cur(amount: float, currency: str = "JPY") -> str:
    cur = (currency or "JPY").upper()
    if cur == "JPY":
        return f"¥{int(round(amount)):,}"
    if float(amount).is_integer():
        return f"{int(amount):,} {cur}"
    return f"{amount:,.2f} {cur}"


def _clean_mentor_text(raw: str) -> str:
    """W2-5：不再用 _PLATITUDE_RE 正则删改模型正文，仅整理多余空行。"""
    return re.sub(r"\n{3,}", "\n\n", (raw or "").strip()).strip()


def _build_session_chapters_and_stats(
    chunks: list[dict[str, Any]],
    turns: list[dict[str, Any]],
    tz: ZoneInfo,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """为多切片对话生成 15 分钟切片章节锚点与说话人发言占比统计。"""
    first_turn_by_cid: dict[str, int] = {}
    for t in turns:
        cid = str(t.get("chunk_id") or "")
        if cid and cid not in first_turn_by_cid:
            first_turn_by_cid[cid] = int(t["idx"])

    chapters: list[dict[str, Any]] = []
    if len(chunks) > 1:
        for i, ch in enumerate(chunks):
            cid = str(ch.get("client_id") or "")
            st = ch.get("started_at")
            et = ch.get("ended_at")
            st_lbl = st.astimezone(tz).strftime("%H:%M") if isinstance(st, datetime) else ""
            et_lbl = et.astimezone(tz).strftime("%H:%M") if isinstance(et, datetime) else ""
            t_idx = first_turn_by_cid.get(cid)
            if t_idx is None:
                continue
            chapters.append({
                "index": i + 1,
                "chunk_id": cid,
                "start_time": st_lbl,
                "end_time": et_lbl,
                "label": f"{st_lbl}–{et_lbl}" if (st_lbl and et_lbl) else (st_lbl or f"片段 {i + 1}"),
                "turn_idx": t_idx,
                "flagged": bool(ch.get("flagged")),
            })

    bucket: dict[str, dict[str, Any]] = {}
    total_chars = 0
    for t in turns:
        raw_key = str(t.get("raw_speaker") or t.get("speaker_label") or "原声记录")
        lbl = str(t.get("speaker_label") or "原声记录")
        c_len = max(1, len(_MEANINGFUL_CHAR_RE.findall(t.get("text") or "")))
        total_chars += c_len
        ent = bucket.get(raw_key)
        if ent is None:
            ent = {
                "speaker_label": lbl,
                "raw_speaker": raw_key,
                "is_self": bool(t.get("is_self")),
                "person_id": t.get("person_id"),
                "trust": str(t.get("trust") or SPEAKER_TRUST_ANON),
                "hint_person_id": t.get("hint_person_id"),
                "hint_name": t.get("hint_name") or "",
                "turn_count": 0,
                "char_count": 0,
            }
            bucket[raw_key] = ent
        ent["turn_count"] += 1
        ent["char_count"] += c_len
        if t.get("person_id") and not ent.get("person_id"):
            ent["person_id"] = t.get("person_id")
        if t.get("is_self"):
            ent["is_self"] = True
        # 同槽多行取最高信任；建议提示保留首次非空
        trust = str(t.get("trust") or SPEAKER_TRUST_ANON)
        rank = {SPEAKER_TRUST_ANON: 0, SPEAKER_TRUST_HINT: 1, SPEAKER_TRUST_DURABLE: 2, SPEAKER_TRUST_SESSION: 3}
        if rank.get(trust, 0) >= rank.get(str(ent.get("trust") or ""), 0):
            ent["trust"] = trust
            ent["speaker_label"] = lbl
        if t.get("hint_person_id") and not ent.get("hint_person_id"):
            ent["hint_person_id"] = t.get("hint_person_id")
            ent["hint_name"] = t.get("hint_name") or ""

    stats = sorted(bucket.values(), key=lambda x: (-x["char_count"], -x["turn_count"]))
    for s in stats:
        s["share_pct"] = int(round((s["char_count"] / max(1, total_chars)) * 100))
    return chapters, stats


def _detect_ja_metrics(text: str, lang_col: str = "") -> tuple[float, str]:
    """统计假名与日文句子占比：纯中文不含平片假名，有假名的行计入日文字符。"""
    meaningful = len(_MEANINGFUL_CHAR_RE.findall(text or ""))
    if meaningful == 0:
        hint = "ja" if str(lang_col or "").lower().startswith("ja") else ""
        return (1.0 if hint == "ja" else 0.0), hint
    ja_chars = 0
    total_line_chars = 0
    for ln in (text or "").splitlines():
        chars = len(_MEANINGFUL_CHAR_RE.findall(ln))
        if chars == 0:
            continue
        total_line_chars += chars
        if _KANA_RE.search(ln):
            ja_chars += chars
    ratio = round(ja_chars / max(1, total_line_chars), 3)
    if str(lang_col or "").lower().startswith("ja") and ratio < 0.25 and _KANA_RE.search(text or ""):
        ratio = max(ratio, 0.3)
    lang_hint = "ja" if (ratio >= 0.25 or str(lang_col or "").lower().startswith("ja")) else "zh"
    return ratio, lang_hint


def _is_self_speaker(raw_speaker: str, mapped_entry: dict[str, Any] | None = None) -> bool:
    if mapped_entry and mapped_entry.get("is_self"):
        return True
    norm = (raw_speaker or "").strip().lower()
    return norm in _SELF_LABELS


_is_generic_speaker_label = recording_text.is_generic_speaker_label


# 说话人归属信任水位（2026-11-15 用户同意落地）：
# anonymous=未认；suggested=撞上姓名/aka，仅提示；session=本场点过；durable=常驻称呼。
# 标题与人脉增量只认 session / durable。
SPEAKER_TRUST_ANON = "anonymous"
SPEAKER_TRUST_HINT = "suggested"
SPEAKER_TRUST_SESSION = "session"
SPEAKER_TRUST_DURABLE = "durable"
# voice=这一段的声音对上了用户在确认页上认过的声纹（2026-11-15 声纹第二期）。算认了：人是用户点的，对上声纹是程序按整段判的。
SPEAKER_TRUST_VOICE = "voice"
_CONFIRMED_SPEAKER_TRUST = frozenset({SPEAKER_TRUST_SESSION, SPEAKER_TRUST_DURABLE, SPEAKER_TRUST_VOICE})
_VOICE_LABEL_RE = re.compile(r"^声纹\s*(\d+)$")


def _speaker_confirmed(turn: dict[str, Any]) -> bool:
    if turn.get("is_self"):
        return True
    return str(turn.get("trust") or "") in _CONFIRMED_SPEAKER_TRUST and bool(turn.get("person_id"))


def _resolve_speaker(
    raw_speaker: str,
    speaker_map: dict[str, Any],
    aliases: dict[str, dict[str, Any]],
    people_by_id: dict[int, dict[str, Any]],
    people_by_name: dict[str, int],
    people_by_aka: dict[str, int] | None = None,
) -> dict[str, Any]:
    """解析 ASR 标签 → 展示名 / 人物 / 信任水位。

    返回 dict：label, person_id, is_self, trust, hint_person_id, hint_name。
    person_id 仅在 session/durable 时非空；姓名/aka 撞车只填 hint_*。
    """
    raw = (raw_speaker or "").strip()
    aka_map = people_by_aka or {}

    def _hit(label: str, *, pid: int | None, is_self: bool, trust: str,
             hint_pid: int | None = None, hint_name: str = "") -> dict[str, Any]:
        return {
            "label": label,
            "person_id": pid,
            "is_self": is_self,
            "trust": trust,
            "hint_person_id": hint_pid,
            "hint_name": hint_name,
        }

    if not raw:
        return _hit("未标说话人", pid=None, is_self=False, trust=SPEAKER_TRUST_ANON)

    entry = speaker_map.get(raw) if isinstance(speaker_map, dict) else None
    if isinstance(entry, dict):
        if entry.get("unbound"):
            return _hit(raw, pid=None, is_self=False, trust=SPEAKER_TRUST_ANON)
        if entry.get("is_self"):
            return _hit(entry.get("name") or "我", pid=None, is_self=True, trust=SPEAKER_TRUST_SESSION)
        pid = int(entry["person_id"]) if entry.get("person_id") else None
        if pid and pid in people_by_id:
            return _hit(entry.get("name") or people_by_id[pid]["name"], pid=pid, is_self=False, trust=SPEAKER_TRUST_SESSION)
        if entry.get("name"):
            name = str(entry["name"])
            if _is_self_speaker(name, entry):
                return _hit(name, pid=None, is_self=True, trust=SPEAKER_TRUST_SESSION)
            # 本场写了展示名但没绑人：仍算本场确认的显示，不升 person
            return _hit(name, pid=None, is_self=False, trust=SPEAKER_TRUST_SESSION)

    if _is_self_speaker(raw):
        return _hit("我", pid=None, is_self=True, trust=SPEAKER_TRUST_SESSION)

    # 通用代号只认本场 speaker_map，不走全局别名
    if _is_generic_speaker_label(raw):
        return _hit(raw, pid=None, is_self=False, trust=SPEAKER_TRUST_ANON)

    alias = aliases.get(raw)
    if alias:
        pid = alias.get("person_id")
        if pid and pid in people_by_id:
            return _hit(
                alias.get("display_name") or people_by_id[pid]["name"],
                pid=int(pid), is_self=False, trust=SPEAKER_TRUST_DURABLE,
            )
        if alias.get("display_name"):
            disp = str(alias["display_name"])
            if _is_self_speaker(disp):
                return _hit(disp, pid=None, is_self=True, trust=SPEAKER_TRUST_DURABLE)
            return _hit(disp, pid=None, is_self=False, trust=SPEAKER_TRUST_DURABLE)

    # 姓名或 aka 撞车：只建议，不自动认人（饭耳会把别人也标成「示例联系人」）
    key = raw.lower()
    hint_pid = people_by_name.get(key) or aka_map.get(key)
    if hint_pid and hint_pid in people_by_id:
        hint_name = people_by_id[hint_pid]["name"]
        return _hit(
            raw, pid=None, is_self=False, trust=SPEAKER_TRUST_HINT,
            hint_pid=hint_pid, hint_name=hint_name,
        )

    return _hit(raw, pid=None, is_self=False, trust=SPEAKER_TRUST_ANON)


_sentence_units = recording_text.sentence_units


def _chunk_digest(chunks: list[dict[str, Any]]) -> str:
    """这一场转写的指纹：哪几块、标没标重点、每块的文字。"""
    digest_src = "|".join(
        f"{x['client_id']}:{int(bool(x['flagged']))}:{hashlib.sha1((x.get('plain_transcript') or '').encode('utf-8')).hexdigest()[:12]}"
        for x in chunks
    )
    return hashlib.sha1(digest_src.encode("utf-8")).hexdigest()


def parse_transcript_turns(
    chunks: list[dict[str, Any]],
    tz: ZoneInfo,
    *,
    speaker_map: dict[str, Any] | None = None,
    aliases: dict[str, dict[str, Any]] | None = None,
    people_by_id: dict[int, dict[str, Any]] | None = None,
    people_by_name: dict[str, int] | None = None,
    people_by_aka: dict[str, int] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """把同一场的录音块拆成有序剧本行，并记录每行在合并全文里的精确偏移。

    块上挂了逐句转写（attach_sentences）就按句子拼行，每行带真实的起止时刻；没有就从整段文字按「说话人：」拆行，时刻只有这一块的开头。
    """
    smap = speaker_map or {}
    amap = aliases or {}
    p_by_id = people_by_id or {}
    p_by_name = people_by_name or {}
    p_by_aka = people_by_aka or {}

    turns: list[dict[str, Any]] = []
    full_parts: list[str] = []
    cursor = 0

    for ch in chunks:
        ch_flagged = bool(ch.get("flagged"))
        cid = str(ch.get("client_id") or "")

        # 拆行和「合成说话人的碎句照旧用本场认过的代号」都在 recording_text.chunk_lines，给助手的录音文字也是这一套
        for ln in recording_text.chunk_lines(ch, smap):
            raw_spk, utter, m, st, et = ln["who"], ln["text"], ln["explicit"], ln["started_at"], ln["ended_at"]
            seq_from, seq_to, voice_kind, vp = ln["seq_from"], ln["seq_to"], ln["voice"], ln["unit"]
            t_lbl = st.astimezone(tz).strftime("%H:%M") if isinstance(st, datetime) else ""
            hit = _resolve_speaker(raw_spk, smap, amap, p_by_id, p_by_name, p_by_aka)
            if vp and vp.get("voice_id") and not isinstance(smap.get(raw_spk), dict):
                # 这一行的声音对上了声纹。顺序：本场按声纹认过 > 确认页上已认过的声纹 > 本场以前按饭耳占位名认过 > 只有编号
                if vp["voice_person"] in p_by_id:
                    hit = {**hit, "label": p_by_id[vp["voice_person"]]["name"], "person_id": vp["voice_person"], "trust": SPEAKER_TRUST_VOICE}
                elif vp["voice_name"]:
                    hit = {**hit, "label": vp["voice_name"], "trust": SPEAKER_TRUST_VOICE}
                elif isinstance(smap.get(vp["fanear_who"]), dict):
                    hit = _resolve_speaker(vp["fanear_who"], smap, amap, p_by_id, p_by_name, p_by_aka)
            disp_spk = str(hit["label"])
            pid = hit["person_id"]
            is_self = bool(hit["is_self"])
            line_flagged = ch_flagged or ("★" in utter) or ("[重点]" in utter)
            rendered = f"{disp_spk}：{utter}" if m else utter
            start_off = cursor
            end_off = start_off + len(rendered)
            turns.append({
                "idx": len(turns),
                "chunk_id": cid,
                "time_label": t_lbl,
                "started_at": st.astimezone(tz).isoformat() if isinstance(st, datetime) else None,
                "ended_at": et.astimezone(tz).isoformat() if isinstance(et, datetime) else None,
                "sentence_from": seq_from,
                "sentence_to": seq_to,
                "voice_kind": voice_kind,
                "voice_score": vp.get("voice_score") if vp else None,
                "voice_id": vp.get("voice_id") if vp else None,
                "raw_speaker": raw_spk,
                "speaker_label": disp_spk,
                "person_id": pid,
                "is_self": is_self,
                "trust": hit["trust"],
                "hint_person_id": hit.get("hint_person_id"),
                "hint_name": hit.get("hint_name") or "",
                "has_explicit_speaker": bool(m),
                "text": utter,
                "rendered": rendered,
                "flagged": line_flagged,
                "char_start": start_off,
                "char_end": end_off,
            })
            full_parts.append(rendered)
            cursor = end_off + 1

    return turns, "\n".join(full_parts)


_DELIV_NOISE_TITLE_RE = review_day24.DELIV_NOISE_RE


def _is_real_deliverable(dv: dict[str, Any]) -> bool:
    """只把真正上线且标题可读的功能交付放进「一天」，过滤复查超时等运维中间状态。"""
    if dv.get("state") not in ("deployed", "verified"):
        return False
    title = str(dv.get("title") or "").strip()
    return bool(title) and not _DELIV_NOISE_TITLE_RE.search(title)


def _session_worth_for_day(session: dict[str, Any]) -> bool:
    """一场录音是否值得放进「一日总览」的时间块与时间线（尊重强模型清洗出的 show_in_day 判断）。"""
    if session.get("flagged"):
        return True
    kind = str(session.get("session_kind") or "")
    if kind == "noise":
        return False
    if session.get("show_in_day") is not None:
        return bool(session["show_in_day"])
    if kind == "substantive":
        return True
    if kind == "monologue":
        return session.get("analysis_source") == "llm_verified"
    return False


def classify_session_kind(
    turns: list[dict[str, Any]],
    full_text: str,
    *,
    flagged: bool = False,
) -> tuple[str, int]:
    """轻量初判场型：仅过滤空文本/纯标点/极短无义拟声，不设字数/关键词白名单截杀；细粒度归类交由强模型。"""
    del full_text
    speech_turns = [t for t in turns if not transcript_clean.is_hard_nonspeech(t)]
    utter_blob = "".join(t["text"] for t in speech_turns)
    char_count = len(_MEANINGFUL_CHAR_RE.findall(utter_blob))
    has_self = any(bool(t.get("is_self")) for t in speech_turns)
    if char_count < 6 or _NOISE_FILLER_RE.match(utter_blob) or (len(speech_turns) <= 1 and not flagged and not has_self and char_count < 16):
        return "noise", char_count

    explicit_speakers = {t["raw_speaker"] for t in speech_turns if t.get("has_explicit_speaker")}
    non_self = {t["raw_speaker"] for t in speech_turns if t.get("has_explicit_speaker") and not t.get("is_self")}
    if (explicit_speakers and not non_self) or (not explicit_speakers and len(speech_turns) <= 2):
        if not non_self and len(explicit_speakers) <= 1:
            return "monologue", char_count

    has_confirmed_other = any(bool(t.get("person_id")) for t in speech_turns if not t.get("is_self"))
    if explicit_speakers and all(_is_generic_speaker_label(sp) for sp in explicit_speakers) and not has_self and not has_confirmed_other and not flagged:
        return "casual", char_count
    if flagged or has_self or has_confirmed_other or char_count >= 25:
        return "substantive", char_count
    return "casual", char_count


_ANCHOR_PUNCT_RE = review_analysis._ANCHOR_PUNCT_RE
_norm_anchor_text = review_analysis._norm_anchor_text
_extract_verbatim_span = review_analysis._extract_verbatim_span
_best_anchor_similarity = review_analysis._best_anchor_similarity
locate_quote_anchor = review_analysis.locate_quote_anchor


async def _load_people_maps(
    conn: asyncpg.Connection,
    sealer: Sealer,
) -> tuple[dict[int, dict[str, Any]], dict[str, int], dict[str, dict[str, Any]], dict[str, int]]:
    """返回 people_by_id, people_by_name, speaker_aliases, people_by_aka。

    name/aka 只用于 suggested 提示，不自动写成 person_id（见 _resolve_speaker）。
    """
    p_rows = await conn.fetch(
        "SELECT id, name, aka, relation, contact, note, archived FROM people ORDER BY archived ASC, id ASC"
    )
    people_by_id: dict[int, dict[str, Any]] = {}
    people_by_name: dict[str, int] = {}
    people_by_aka: dict[str, int] = {}
    for r in p_rows:
        pid = int(r["id"])
        name = (r["name"] or "").strip()
        aka = (r["aka"] or "").strip()
        people_by_id[pid] = {
            "id": pid,
            "name": name,
            "aka": aka,
            "relation": r["relation"] or "",
            "contact": _safe_open(sealer, r["contact"]),
            "note": _safe_open(sealer, r["note"]),
            "archived": bool(r["archived"]),
        }
        if not r["archived"] and name:
            people_by_name.setdefault(name.lower(), pid)
            for part in domains.split_aka(aka):
                p_clean = part.strip().lower()
                if p_clean and p_clean != name.lower():
                    people_by_aka.setdefault(p_clean, pid)

    alias_rows = await conn.fetch("SELECT alias_name, person_id, display_name FROM speaker_aliases")
    aliases: dict[str, dict[str, Any]] = {}
    for ar in alias_rows:
        aliases[str(ar["alias_name"])] = {
            "person_id": int(ar["person_id"]) if ar["person_id"] is not None else None,
            "display_name": ar["display_name"] or "",
        }
    return people_by_id, people_by_name, aliases, people_by_aka


load_counterparty_context = review_analysis.load_counterparty_context
load_cross_session_context = review_analysis.load_cross_session_context
find_mentioned_person_ids = review_analysis.find_mentioned_person_ids


def _place_town(place_plain: str) -> str:
    plain = (place_plain or "").strip()
    if not plain:
        return ""
    return re.sub(r"\d+丁目.*$", "", plain).strip() or plain


def _format_duration_zh(minutes: int) -> str:
    mins = max(0, int(minutes or 0))
    if mins < 60:
        return f"{mins} 分钟"
    h, m = divmod(mins, 60)
    if m == 0:
        return f"{h} 小时"
    return f"{h} 小时 {m} 分钟"


def _clean_prefers_place(clean: dict[str, Any] | None) -> bool:
    """清洗结果里旁音/路上明显多于留下的正事谈话时，标题改写地点轨迹更合适（2026-11-15）。"""
    turns = (clean or {}).get("turns") if isinstance(clean, dict) else None
    if not turns:
        return False
    place_n = sum(1 for t in turns if t.get("scene") in ("transit", "media", "ambient", "bystander"))
    conv_n = sum(1 for t in turns if t.get("scene") == "conversation" and t.get("keep"))
    return place_n >= max(3, conv_n)


def _place_trajectory_title(
    place_plain: str,
    *,
    prev_place: str = "",
    duration_minutes: int = 0,
    moving: bool = False,
) -> str:
    town = _place_town(place_plain)
    prev = _place_town(prev_place)
    dur = _format_duration_zh(duration_minutes) if duration_minutes > 0 else ""
    if prev and town and prev != town:
        base = f"{prev} → {town}"
        if dur:
            return f"{base} · {'路上约' if moving else '约'} {dur}"
        return base
    if town:
        if dur:
            return f"在{town} · {'路过约' if moving else '待了约'} {dur}"
        return f"在{town}"
    if dur:
        return f"{'路上约' if moving else '待了约'} {dur}"
    return ""


def _default_session_title(
    turns: list[dict[str, Any]],
    session_kind: str,
    started_local: datetime,
    place_plain: str,
    fanear_titles: list[str],
    *,
    prev_place: str = "",
    duration_minutes: int = 0,
    clean: dict[str, Any] | None = None,
) -> str:
    # 2026-11-15 用户：饭耳整理弃掉——标题不再用它的时段卡/片段小结（会整晚盖成「晚上看科普视频」）
    del fanear_titles
    clock = started_local.strftime("%H:%M")
    if session_kind == "noise":
        return f"{clock} 环境碎片段"
    clean_title = transcript_clean.derive_clean_title(clean)
    if session_kind == "monologue":
        if clean_title:
            return clean_title
        head = turns[0]["text"][:22] if turns else "随口闪念"
        return f"{clock} 独白 · {head}"

    # 只写本场已确认（session/durable）的人；suggested/anonymous 不进标题（2026-11-15）
    known: list[str] = []
    for t in turns:
        if t.get("is_self") or not _speaker_confirmed(t):
            continue
        lbl = str(t.get("speaker_label") or "").strip()
        if not lbl or lbl == "原声记录" or _is_generic_speaker_label(lbl):
            continue
        if lbl not in known:
            known.append(lbl)
    who_part = "、".join(known[:2])
    town = _place_town(place_plain)
    prefer_place = _clean_prefers_place(clean) or session_kind in ("casual",)
    moving = prefer_place and bool(clean) and sum(
        1 for t in (clean.get("turns") or []) if t.get("scene") == "transit"
    ) >= 3

    if clean_title and not who_part:
        return clean_title
    if prefer_place or not who_part:
        place_title = _place_trajectory_title(
            place_plain, prev_place=prev_place, duration_minutes=duration_minutes, moving=moving,
        )
        if place_title:
            return place_title[:80]
        if who_part:
            return f"和{who_part}的对话"
        return f"{clock} 的录音"

    if town and who_part:
        return f"在{town}和{who_part}的对话"
    if who_part:
        return f"和{who_part}的对话"
    if town:
        return f"在{town}的对话"
    return f"{clock} 的对话"


SCRIPT_CHAR_BUDGET = review_analysis.SCRIPT_CHAR_BUDGET
ANALYSIS_VERSION = review_analysis.ANALYSIS_VERSION
ANALYSIS_MAX_TOKENS = review_analysis.ANALYSIS_MAX_TOKENS
ANALYSIS_TIMEOUT_S = review_analysis.ANALYSIS_TIMEOUT_S
_item_key = review_analysis._item_key
_QuoteKeys = review_analysis._QuoteKeys
_build_deterministic_session_analysis = review_analysis._build_deterministic_session_analysis
validate_and_anchor_analysis = review_analysis.validate_and_anchor_analysis
reanchor_analysis = review_analysis.reanchor_analysis
_clean_self_speaker = review_analysis._clean_self_speaker
_extract_json_object = transcript_clean._extract_json_object
_call_session_llm_analysis = review_analysis._call_session_llm_analysis




def _is_quiet_chunk(ch: dict[str, Any]) -> bool:
    """判定单个录音切片是否为空白/环境杂音切片：先拆出静音切片，防止连续后台录音把几小时对话粘成一整坨。"""
    if ch.get("flagged"):
        return False
    plain = (ch.get("plain_transcript") or "").strip()
    if not plain or _NOISE_FILLER_RE.match(plain):
        return True
    meaningful = len(_MEANINGFUL_CHAR_RE.findall(plain))
    if meaningful < 18:
        return True
    return False


def _dedupe_overlapping_fanear_chunks(chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """读时双向防重：同一时间段同时存在非饭耳主源（手表/手机直传/网盘）与饭耳录音时，
    滤掉与主源时间重叠（重叠占比 >= 50% 或起始时间差 <= 120s）的饭耳重复块。"""
    primary_windows: list[tuple[datetime, datetime]] = []
    for ch in chunks:
        if (ch.get("device") or "") != "饭耳":
            st, et = ch.get("started_at"), ch.get("ended_at")
            if isinstance(st, datetime):
                primary_windows.append((st, et if isinstance(et, datetime) and et > st else st + timedelta(seconds=30)))
    if not primary_windows:
        return chunks

    kept: list[dict[str, Any]] = []
    for ch in chunks:
        if (ch.get("device") or "") != "饭耳":
            kept.append(ch)
            continue
        st, et = ch.get("started_at"), ch.get("ended_at")
        if not isinstance(st, datetime):
            kept.append(ch)
            continue
        end = et if isinstance(et, datetime) and et > st else st + timedelta(seconds=30)
        dur = max(1.0, (end - st).total_seconds())
        duplicated = False
        for p_st, p_et in primary_windows:
            ov = (min(end, p_et) - max(st, p_st)).total_seconds()
            if ov > 0 and (ov / dur >= 0.5 or abs((st - p_st).total_seconds()) <= 120.0):
                duplicated = True
                break
        if not duplicated:
            kept.append(ch)
    return kept


async def _load_day_chunks(
    conn: asyncpg.Connection,
    sealer: Sealer,
    on_d: date,
    tz: ZoneInfo,
) -> list[dict[str, Any]]:
    """纯只读拉取自然日 [00:00, 24:00) 窗口内的 day_recordings 与 place_visits：按时间排好的录音块，挂好逐句和所在的停留点。"""
    win_lo, win_hi = review_window(on_d, tz)

    raw_rows = await conn.fetch(
        """SELECT id, client_id, device, started_at, ended_at, on_date, lang, transcript, flagged
           FROM day_recordings
           WHERE (started_at >= $1 AND started_at < $2)
              OR on_date = $3
           ORDER BY started_at ASC, id ASC""",
        win_lo,
        win_hi,
        on_d,
    )

    # 严格按 04:00 切日归属去重（例如 on_date=11-15 但 started_at=11-15 01:30 归入 11-14 复盘）
    chunks: list[dict[str, Any]] = []
    seen_cids: set[str] = set()
    for r in raw_rows:
        cid = str(r["client_id"])
        if cid in seen_cids:
            continue
        st = r["started_at"]
        if isinstance(st, datetime):
            if logical_review_date(st, tz) != on_d:
                continue
        elif r["on_date"] != on_d:
            continue
        seen_cids.add(cid)
        plain = _safe_open(sealer, r["transcript"])
        spk_set = {
            m.group("speaker").strip()
            for ln in plain.splitlines()
            if (m := _SPEAKER_LINE_RE.match(ln.strip()))
        }
        ch_obj = {
            "id": int(r["id"]),
            "client_id": cid,
            "device": r["device"] or "",
            "started_at": r["started_at"],
            "ended_at": r["ended_at"],
            "lang": r["lang"] or "",
            "plain_transcript": plain,
            "flagged": bool(r["flagged"]),
            "speakers": spk_set,
        }
        ch_obj["is_quiet"] = _is_quiet_chunk(ch_obj)
        chunks.append(ch_obj)
    chunks = _dedupe_overlapping_fanear_chunks(chunks)
    await attach_sentences(conn, sealer, chunks)

    visit_rows = await conn.fetch(
        """SELECT id, arrived_at, departed_at, name, area
           FROM place_visits
           WHERE on_date = $1 OR (arrived_at >= $2 AND arrived_at < $3)
           ORDER BY arrived_at ASC""",
        on_d,
        win_lo - timedelta(hours=2),
        win_hi,
    )
    visits: list[dict[str, Any]] = []
    for vr in visit_rows:
        vname = place_names.name(_safe_open(sealer, vr["name"]))
        varea = place_names.area(_safe_open(sealer, vr["area"]))
        label = vname or varea
        visits.append({
            "id": int(vr["id"]),
            "arrived_at": vr["arrived_at"],
            "departed_at": vr["departed_at"] or (vr["arrived_at"] + timedelta(hours=2)),
            "label": label,
        })

    def _visit_for(st: datetime, et: datetime) -> dict[str, Any] | None:
        for v in visits:
            if v["arrived_at"] - timedelta(minutes=15) <= et and v["departed_at"] + timedelta(minutes=15) >= st:
                return v
        return None

    for ch in chunks:
        ch["visit"] = _visit_for(ch["started_at"], ch["ended_at"])
    return chunks


def _chunks_near(prev_grp: list[dict[str, Any]], ch: dict[str, Any]) -> bool:
    """这一块和前面那组挨不挨着：相邻 <=12 分钟，或同一个停留点、说话人有重叠且 <=30 分钟。两边都得是有人说话的块。"""
    if bool(prev_grp[0].get("is_quiet")) or bool(ch.get("is_quiet")):
        return False
    gap = ch["started_at"] - max(x["ended_at"] for x in prev_grp)
    prev_visit, cur_visit = prev_grp[-1].get("visit"), ch.get("visit")
    same_visit = bool(prev_visit and cur_visit and prev_visit["id"] == cur_visit["id"])
    prev_speakers = set().union(*(x["speakers"] for x in prev_grp))
    speaker_overlap = bool(prev_speakers and ch["speakers"] and (prev_speakers & ch["speakers"]))
    return gap <= MERGE_GAP_DIRECT or (same_visit and speaker_overlap and gap <= MERGE_GAP_SAME_PLACE)


def _cut_entry(cuts: dict[str, Any] | None, prev_cid: str, cid: str) -> tuple[bool, bool] | None:
    """返回 (same, is_manual)；未判过或前序切片已变化返回 None。"""
    row = (cuts or {}).get(cid)
    if isinstance(row, dict) and row.get("after") == prev_cid and isinstance(row.get("same"), bool):
        return bool(row["same"]), bool(row.get("manual"))
    return None


def _cut_decision(cuts: dict[str, Any] | None, prev_cid: str, cid: str) -> bool | None:
    """这一块接不接着上一块，按内容判过没有：True 接着、False 另起一场、None 还没判（或者它前面那块已经不是当时那块了）。"""
    ent = _cut_entry(cuts, prev_cid, cid)
    return ent[0] if ent is not None else None


def _group_chunks(chunks: list[dict[str, Any]], cuts: dict[str, Any] | None = None) -> list[list[dict[str, Any]]]:
    """聚块成场：
    1) 用户手工合并/拆分（manual=True）优先级最高：手工合并可跨静音与大间隔，手工拆分永久断开；
    2) 自动聚块时静音/环境空切片（is_quiet=True）与有效对话物理隔离，绝不充当过桥切片把前后两场对话粘连；
    3) 挨着的两块（_chunks_near）按内容判过的照判定来：还是同一件事就并，换了事就另起一场（一场最长 HARD_SESSION_SPAN）；
    4) 还没判过的按老规矩：挨着就并，单场跨度上限 75 分钟。
    """
    groups: list[list[dict[str, Any]]] = []
    for ch in chunks:
        if not groups:
            groups.append([ch])
            continue
        prev_grp = groups[-1]
        ent = _cut_entry(cuts, str(prev_grp[-1]["client_id"]), str(ch["client_id"]))
        if ent is not None and ent[1]:
            if ent[0]:
                prev_grp.append(ch)
            else:
                groups.append([ch])
            continue
        prev_is_quiet = bool(prev_grp[0].get("is_quiet"))
        cur_is_quiet = bool(ch.get("is_quiet"))
        if prev_is_quiet or cur_is_quiet:
            gap = ch["started_at"] - max(x["ended_at"] for x in prev_grp)
            if prev_is_quiet and cur_is_quiet and gap <= MERGE_GAP_DIRECT:
                prev_grp.append(ch)
            else:
                groups.append([ch])
            continue
        proposed_span = ch["ended_at"] - min(x["started_at"] for x in prev_grp)
        decided = ent[0] if ent is not None else None
        if decided is None:
            join = proposed_span <= MAX_SESSION_SPAN and _chunks_near(prev_grp, ch)
        else:
            join = decided and proposed_span <= HARD_SESSION_SPAN and _chunks_near(prev_grp, ch)
        if join:
            prev_grp.append(ch)
        else:
            groups.append([ch])
    return groups


async def save_session_cuts(
    conn: asyncpg.Connection,
    on_d: date,
    new_entries: dict[str, Any],
    full_cuts: dict[str, Any],
    *,
    actor: str = "review.tidy",
) -> None:
    """持久化切点裁定（优先写入 review_day_cuts，缺表时回落 settings）。"""
    if not new_entries:
        return
    try:
        async with conn.transaction():
            await conn.execute(
                """INSERT INTO review_day_cuts(on_date, cuts_json, updated_by, updated_at)
                   VALUES ($1, $2::jsonb, $3, now())
                   ON CONFLICT (on_date) DO UPDATE
                   SET cuts_json = CASE WHEN jsonb_typeof(review_day_cuts.cuts_json) = 'object'
                                        THEN review_day_cuts.cuts_json || EXCLUDED.cuts_json
                                        ELSE $4::jsonb END,
                       updated_by = EXCLUDED.updated_by, updated_at = now()""",
                on_d, new_entries, actor, full_cuts,
            )
    except asyncpg.UndefinedTableError:
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
               ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now(), updated_by = EXCLUDED.updated_by""",
            CUTS_KEY.format(d=on_d.isoformat()), json.dumps(full_cuts, ensure_ascii=False), actor,
        )


async def _load_cuts(conn: asyncpg.Connection, on_d: date) -> dict[str, Any]:
    try:
        async with conn.transaction():
            row_val = await conn.fetchval("SELECT cuts_json FROM review_day_cuts WHERE on_date = $1", on_d)
        if isinstance(row_val, list):
            merged: dict[str, Any] = {}
            for it in row_val:
                merged.update(_json_dict(it))
            if merged:
                return merged
        else:
            obj = _json_dict(row_val)
            if obj:
                return obj
    except (asyncpg.UndefinedTableError, ValueError):
        pass
    return _json_dict(await conn.fetchval("SELECT value FROM settings WHERE key = $1", CUTS_KEY.format(d=on_d.isoformat())))


def _chunk_cut_digest(ch: dict[str, Any]) -> tuple[str, list[str]]:
    """判切点时给模型看的一块：开头和结尾的听写稿（仅过滤硬非人声，保留已有清晰长句的转写）、说话的人。"""
    lines = [
        ln for ln in recording_text.chunk_lines(ch)
        if not transcript_clean.is_hard_nonspeech({"text": ln.get("text") or "", "voice_kind": ln.get("voice") or "", "voice_score": ln.get("voice_score")})
    ]
    text = " ".join(f"{ln['who']}：{ln['text']}" if ln.get("explicit") else str(ln["text"]) for ln in lines)
    if len(text) > CUT_DIGEST_HEAD + CUT_DIGEST_TAIL + 20:
        text = text[:CUT_DIGEST_HEAD] + " ……（中间略）…… " + text[-CUT_DIGEST_TAIL:]
    return text, list(dict.fromkeys(str(ln["who"]) for ln in lines if ln.get("explicit")))[:6]


async def decide_session_cuts(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Settings,
    on_d: date,
    now: datetime,
    *,
    settle_minutes: int = 20,
    max_ask: int = 36,
    dry_run: bool = False,
    llm_transport: Any = None,
) -> dict[str, Any]:
    """按内容判这一天挨着的录音块是不是同一件事，存进 settings（review.cuts:<日期>）；聚块成场时照着切。

    判过的不再改：场次不会今天一个样、明天又一个样。只判还没判过、而且已经录完 settle_minutes 的块。
    dry_run：从零判一遍、不存，返回里带 cuts，给试跑看效果用。
    """
    tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
    chunks = await _load_day_chunks(conn, sealer, on_d, tz)
    cuts: dict[str, Any] = {} if dry_run else await _load_cuts(conn, on_d)
    pending = [
        i for i in range(1, len(chunks))
        if _chunks_near([chunks[i - 1]], chunks[i])
        and _cut_decision(cuts, str(chunks[i - 1]["client_id"]), str(chunks[i]["client_id"])) is None
        and chunks[i]["ended_at"] <= now - timedelta(minutes=settle_minutes)
    ][:max_ask]
    if not pending:
        return {"asked": 0, "decided": 0, "cuts": cuts}
    ask = set(pending)
    items: list[dict[str, Any]] = []
    for i in range(max(0, pending[0] - CUT_CONTEXT_CHUNKS), pending[-1] + 1):
        ch = chunks[i]
        text, speakers = _chunk_cut_digest(ch)
        gap = (ch["started_at"] - chunks[i - 1]["ended_at"]).total_seconds() / 60 if i else 0
        items.append({
            "n": i + 1, "ask": i in ask, "quiet": bool(ch.get("is_quiet")), "text": text, "speakers": speakers,
            "time": f"{ch['started_at'].astimezone(tz):%H:%M}–{ch['ended_at'].astimezone(tz):%H:%M}",
            "gap_min": gap if gap >= 2 else 0,
            "place": str((ch.get("visit") or {}).get("label") or ""),
        })
    got = await transcript_clean.call_llm_session_cuts(
        items=items, on_d=on_d.isoformat(), conn=conn, sealer=sealer, llm_transport=llm_transport)
    stamp = now.isoformat()
    new_entries: dict[str, Any] = {}
    for i in pending:
        if (i + 1) in got:
            entry = {"after": str(chunks[i - 1]["client_id"]), "same": got[i + 1], "at": stamp}
            cuts[str(chunks[i]["client_id"])] = entry
            new_entries[str(chunks[i]["client_id"])] = entry
    if new_entries and not dry_run:
        await save_session_cuts(conn, on_d, new_entries, cuts, actor=TIDY_ACTOR)
    return {"asked": len(pending), "decided": len(got), "cuts": cuts}


async def cut_since(conn: asyncpg.Connection, today: date) -> date:
    """从哪一天起按内容切场。第一次问的时候定成昨天：更早的日子已经洗过、剖析过，不为换切法把它们重做一遍。"""
    raw = await conn.fetchval("SELECT value FROM settings WHERE key = $1", CUT_SINCE_KEY)
    try:
        return date.fromisoformat(str(raw).strip().strip('"'))
    except ValueError:
        since = today - timedelta(days=1)
        await conn.execute(
            "INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3) ON CONFLICT (key) DO NOTHING",
            CUT_SINCE_KEY, since.isoformat(), TIDY_ACTOR)
        return since


async def _load_day_recording_groups(
    conn: asyncpg.Connection,
    sealer: Sealer,
    on_d: date,
    tz: ZoneInfo,
) -> tuple[list[list[dict[str, Any]]], list[str], list[str]]:
    """纯只读拉取这一天的录音块并聚块成场（切点判定读存下的，没有就按老规矩）。"""
    chunks = await _load_day_chunks(conn, sealer, on_d, tz)
    groups = _group_chunks(chunks, await _load_cuts(conn, on_d))
    return groups, [], []


def _json_dict(val: Any) -> dict[str, Any]:
    if isinstance(val, dict):
        return dict(val)
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            return dict(parsed) if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


async def sync_recording_sessions(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Settings,
    on_d: date,
) -> list[dict[str, Any]]:
    """把 [04:00, 次日 04:00) 窗口内的 day_recordings 确定性聚块成场并写入 recording_sessions。

    并发防重：加事务级 pg_advisory_xact_lock 串行化同一天的会话同步；
    补传合并：按 session_key 与 chunk_ids 交集召回旧行，吸收合并 speaker_map 与 applied_items，绝不丢状态。
    """
    tz_name = settings.timezone or "Asia/Tokyo"
    tz = ZoneInfo(tz_name)
    groups, fanear_titles, fanear_bodies = await _load_day_recording_groups(conn, sealer, on_d, tz)
    people_by_id, people_by_name, aliases, people_by_aka = await _load_people_maps(conn, sealer)
    active_group_indices = [i for i, g in enumerate(groups) if not bool(g[0].get("is_quiet"))]
    single_active_idx = active_group_indices[0] if len(active_group_indices) == 1 else -1

    can_persist = viewer.writes_allowed()
    if not can_persist:
        # 只读旁观请求（default_transaction_read_only = on）：不写库，已有同切片持久化行则直接读，否则在内存即时组装摘要
        existing_rows = await conn.fetch(
            "SELECT * FROM recording_sessions WHERE on_date = $1 ORDER BY started_at ASC, id ASC",
            on_d,
        )
        transient_out: list[dict[str, Any]] = []
        claimed_ro: set[int] = set()
        prev_place_ro = ""
        for idx, grp in enumerate(groups):
            chunk_ids = [x["client_id"] for x in grp]
            session_key = f"{on_d.isoformat()}:{chunk_ids[0]}"
            candidates = [
                r
                for r in existing_rows
                if int(r["id"]) not in claimed_ro
                and str(r["session_key"]) == session_key
                and list(r["chunk_ids"] or []) == chunk_ids
            ]
            if candidates:
                existing = candidates[0]
                claimed_ro.add(int(existing["id"]))
                transient_out.append(_serialize_session_summary(existing, sealer, tz))
                place_keep = _safe_open(sealer, existing["place_label"]) if existing["place_label"] else ""
                if place_keep:
                    prev_place_ro = place_keep
                continue
            st_at = min(x["started_at"] for x in grp)
            et_at = max(x["ended_at"] for x in grp)
            flagged = any(x["flagged"] for x in grp)
            turns, full_text = parse_transcript_turns(
                grp, tz, speaker_map={}, aliases=aliases, people_by_id=people_by_id,
                people_by_name=people_by_name, people_by_aka=people_by_aka,
            )
            session_kind, char_count = classify_session_kind(turns, full_text, flagged=flagged)
            ja_ratio, lang_hint = _detect_ja_metrics(full_text, grp[0].get("lang") or "")
            visit_obj = next((x["visit"] for x in grp if x.get("visit") and x["visit"].get("label")), None)
            place_plain = visit_obj["label"] if visit_obj else ""
            use_day_fanear = idx == single_active_idx
            det_analysis = _build_deterministic_session_analysis(
                session_kind=session_kind,
                turns=turns,
                full_text=full_text,
                ja_ratio=ja_ratio,
                lang_hint=lang_hint,
                on_d=on_d,
                history_catalog={},
            )
            dur_m = max(1, int((et_at - st_at).total_seconds() // 60))
            title_plain = _default_session_title(
                turns, session_kind, st_at.astimezone(tz), place_plain, [],
                prev_place=prev_place_ro, duration_minutes=dur_m,
            )
            if place_plain:
                prev_place_ro = place_plain
            transient_out.append(
                _serialize_session_summary(
                    {
                        "id": -(idx + 1),
                        "session_key": session_key,
                        "on_date": on_d,
                        "started_at": st_at,
                        "ended_at": et_at,
                        "session_kind": session_kind,
                        "chunk_ids": chunk_ids,
                        "char_count": char_count,
                        "flagged": flagged,
                        "ja_ratio": ja_ratio,
                        "lang_hint": lang_hint,
                        "place_label": sealer.seal(place_plain) if place_plain else "",
                        "title": sealer.seal(title_plain),
                        "review_state": "pending",
                        "analysis_sealed": sealer.seal(json.dumps(det_analysis, ensure_ascii=False)),
                        "speaker_map": {},
                    },
                    sealer,
                    tz,
                )
            )
        return transient_out

    kept_ids: list[int] = []
    async with conn.transaction():
        # 按复盘逻辑日加事务级互斥锁，防止 daily 与 sessions 并发首刷同时 INSERT 撞上 UNIQUE(session_key)
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"review_sync:{on_d.isoformat()}")
        existing_rows = await conn.fetch(
            "SELECT * FROM recording_sessions WHERE on_date = $1 ORDER BY started_at ASC, id ASC FOR UPDATE",
            on_d,
        )

        claimed_ids: set[int] = set()
        prev_place_plain = ""
        for idx, grp in enumerate(groups):
            chunk_ids = [x["client_id"] for x in grp]
            chunk_set = set(chunk_ids)
            first_cid = chunk_ids[0]
            session_key = f"{on_d.isoformat()}:{first_cid}"

            candidates = [
                r
                for r in existing_rows
                if int(r["id"]) not in claimed_ids
                and (str(r["session_key"]) == session_key or bool(set(r["chunk_ids"] or []) & chunk_set))
            ]
            existing: asyncpg.Record | None = None
            siblings: list[asyncpg.Record] = []
            smap: dict[str, Any] = {}
            merged_applied: dict[str, Any] = {}

            if candidates:
                ordered = sorted(
                    candidates,
                    key=lambda r: (
                        0 if _json_dict(r["applied_items"]) else 1,
                        0 if str(r["session_key"]) == session_key else 1,
                        int(r["id"]),
                    ),
                )
                existing = ordered[0]
                siblings = ordered[1:]
                for r in ordered:
                    claimed_ids.add(int(r["id"]))
                # 从低优先兄弟往主行合并，确保主行已有绑定和入库记录优先，同时不丢任何被吞并旧行的状态
                for r in reversed(ordered):
                    smap.update(_json_dict(r["speaker_map"]))
                    merged_applied.update(_json_dict(r["applied_items"]))

            st_at = min(x["started_at"] for x in grp)
            et_at = max(x["ended_at"] for x in grp)
            flagged = any(x["flagged"] for x in grp)
            chunk_digest = _chunk_digest(grp)

            turns, full_text = parse_transcript_turns(
                grp,
                tz,
                speaker_map=smap,
                aliases=aliases,
                people_by_id=people_by_id,
                people_by_name=people_by_name,
                people_by_aka=people_by_aka,
            )
            session_kind, char_count = classify_session_kind(turns, full_text, flagged=flagged)
            ja_ratio, lang_hint = _detect_ja_metrics(full_text, grp[0].get("lang") or "")

            visit_obj = next((x["visit"] for x in grp if x.get("visit") and x["visit"].get("label")), None)
            place_plain = visit_obj["label"] if visit_obj else ""
            dur_m = max(1, int((et_at - st_at).total_seconds() // 60))
            raw_clean_obj = _load_clean_obj(sealer, _row_clean_sealed(existing)) if existing else {}
            clean_obj = _clean_for_turns(raw_clean_obj, turns)
            user_rescued = bool(raw_clean_obj.get("user_rescued"))
            if clean_obj.get("source") == "llm_clean":
                clean_eval = transcript_clean.evaluate_clean_session(turns, clean_obj, flagged=flagged)
                if clean_eval.get("evaluated"):
                    session_kind = str(clean_eval["recommended_kind"])
            elif (
                existing is not None
                and existing["chunk_digest"] == chunk_digest
                and raw_clean_obj.get("source") == "llm_clean"
                and isinstance(raw_clean_obj.get("session_eval"), dict)
                and raw_clean_obj["session_eval"].get("recommended_kind")
            ):
                # R1-5：原始录音未变（chunk_digest 相同）时，保留模型已裁定的场型（防止已判 noise 的碎片段因声纹微调反复回弹主列表）
                session_kind = str(raw_clean_obj["session_eval"]["recommended_kind"])
            if user_rescued and session_kind == "noise":
                session_kind = "substantive"

            need_rebuild = (
                existing is None
                or existing["chunk_digest"] != chunk_digest
                or not existing["analysis_sealed"]
            )

            existing_title = _safe_open(sealer, existing["title"]) if existing else ""
            existing_analysis: dict[str, Any] | None = None
            if existing and existing["analysis_sealed"]:
                try:
                    existing_analysis = json.loads(_safe_open(sealer, existing["analysis_sealed"]) or "{}")
                except ValueError:
                    existing_analysis = None

            # 「已记下」只看还有效的入库：撤销过的不算（2026-11-15：撤销后下一次同步又被标回「已记下」，
            # 原来只要 applied_items 里有过记录、或者以前标过 reviewed，就一直是「已记下」）
            live_applied = await _resolve_applied_status(conn, sealer, merged_applied) if merged_applied else {}
            has_reviewed_state = any(v.get("active") for v in live_applied.values())
            use_day_fanear = idx == single_active_idx
            # 程序初筛（不是模型剖析）每次同步都按当前规则重算：便宜，且解析规则改了以后旧结果不会自己变（2026-11-15）
            if existing_analysis is not None and existing_analysis.get("source") != "llm_verified":
                need_rebuild = True
            # 模型剖析过的不拿程序初筛盖掉（2026-11-15）：原来转写一变就换成初筛，11-14 第 1 场记下过 5 条，那次剖析就这样没了。
            # 现在留着，标上 stale_llm（转写在剖析之后变过），每晚的自动剖析会重做；旧的那份在 review_runs 里。
            if existing and not (existing_analysis and existing_analysis.get("source") == "llm_verified"):
                # 几场并成一场时，主行没剖析过、被并掉的那行剖析过：把那份带过来（原来随被并掉的行一起删了）
                for sib in siblings:
                    sib_obj = _load_clean_obj(sealer, sib["analysis_sealed"])
                    if sib_obj.get("source") == "llm_verified":
                        sib_obj.setdefault("chunk_digest", str(sib["chunk_digest"] or ""))
                        existing_analysis = sib_obj
                        if not _row_title_manual(existing):
                            existing_title = _safe_open(sealer, sib["title"]) or existing_title
                        break
            llm_kept = bool(existing and existing_analysis and existing_analysis.get("source") == "llm_verified")
            if llm_kept:
                need_rebuild = False
                existing_analysis = dict(existing_analysis)
                made_from = str(existing_analysis.get("chunk_digest") or existing["chunk_digest"] or "")
                existing_analysis["chunk_digest"] = made_from      # 钉住它是照哪份转写做的：行上的指纹这次同步就会换成新的
                if made_from != chunk_digest:
                    existing_analysis["stale_llm"] = True
                else:
                    existing_analysis.pop("stale_llm", None)
                cur_hash = turns_hash(turns)
                if existing_analysis.get("input_hash") != cur_hash:   # 行号是照旧的对话行记的：按原话重新对一遍
                    reanchor_analysis(existing_analysis, turns)
                    existing_analysis["input_hash"] = cur_hash
            same_chunks = bool(existing and list(existing["chunk_ids"] or []) == chunk_ids)
            title_manual = bool(existing and _row_title_manual(existing))
            title_kwargs = dict(
                prev_place=prev_place_plain, duration_minutes=dur_m, clean=clean_obj or None,
            )
            fallback_title = _default_session_title(
                turns, session_kind, st_at.astimezone(tz), place_plain, [], **title_kwargs,
            )
            if not need_rebuild and existing_analysis:
                analysis_obj = existing_analysis
                prev_state = str(existing["review_state"] or "pending")
                if prev_state == "reviewed":
                    prev_state = "ready" if existing_analysis.get("source") == "llm_verified" else "pending"
                review_state = "reviewed" if has_reviewed_state else prev_state
            else:
                bound_pids = [int(t["person_id"]) for t in turns if t.get("person_id")]
                hist_cat = await load_counterparty_context(conn, sealer, bound_pids, people_by_id, can_mail=False)
                analysis_obj = _build_deterministic_session_analysis(
                    session_kind=session_kind,
                    turns=turns,
                    full_text=full_text,
                    ja_ratio=ja_ratio,
                    lang_hint=lang_hint,
                    on_d=on_d,
                    history_catalog=hist_cat,
                )
                review_state = "reviewed" if has_reviewed_state else "pending"
            title_plain, _ = review_analysis.resolve_session_title_and_summary(
                session_kind=session_kind,
                existing_title=existing_title if (title_manual or same_chunks or llm_kept) else "",
                title_manual=title_manual,
                analysis_obj=analysis_obj,
                clean_obj=clean_obj,
                fallback_title=fallback_title,
                start_clock=st_at.astimezone(tz).strftime("%H:%M"),
            )
            if place_plain:
                prev_place_plain = place_plain

            sealed_title = sealer.seal(title_plain)
            sealed_place = sealer.seal(place_plain) if place_plain else ""
            sealed_analysis = sealer.seal(json.dumps(analysis_obj, ensure_ascii=False))

            if existing:
                if siblings:
                    sib_ids = [int(s["id"]) for s in siblings]
                    await conn.execute("DELETE FROM recording_sessions WHERE id = ANY($1::bigint[])", sib_ids)
                sid = int(existing["id"])
                await conn.execute(
                    """UPDATE recording_sessions
                       SET session_key = $2,
                           on_date = $3,
                           started_at = $4,
                           ended_at = $5,
                           session_kind = $6,
                           chunk_ids = $7,
                           chunk_digest = $8,
                           place_label = $9,
                           flagged = $10,
                           char_count = $11,
                           ja_ratio = $12,
                           lang_hint = $13,
                           title = $14,
                           analysis_sealed = $15,
                           review_state = $16,
                           speaker_map = $17,
                           applied_items = $18,
                           updated_at = now()
                       WHERE id = $1""",
                    sid,
                    session_key,
                    on_d,
                    st_at,
                    et_at,
                    session_kind,
                    chunk_ids,
                    chunk_digest,
                    sealed_place,
                    flagged,
                    char_count,
                    ja_ratio,
                    lang_hint,
                    sealed_title,
                    sealed_analysis,
                    review_state,
                    smap,
                    merged_applied,
                )
            else:
                sid = int(
                    await conn.fetchval(
                        """INSERT INTO recording_sessions (
                               session_key, on_date, started_at, ended_at, session_kind,
                               chunk_ids, chunk_digest, place_label, speaker_map, flagged,
                               char_count, ja_ratio, lang_hint, title, analysis_sealed, review_state, applied_items
                           ) VALUES (
                               $1, $2, $3, $4, $5,
                               $6, $7, $8, $9, $10,
                               $11, $12, $13, $14, $15, $16, $17
                           )
                           ON CONFLICT (session_key) DO UPDATE
                           SET on_date = EXCLUDED.on_date,
                               started_at = EXCLUDED.started_at,
                               ended_at = EXCLUDED.ended_at,
                               session_kind = EXCLUDED.session_kind,
                               chunk_ids = EXCLUDED.chunk_ids,
                               chunk_digest = EXCLUDED.chunk_digest,
                               place_label = EXCLUDED.place_label,
                               flagged = EXCLUDED.flagged,
                               char_count = EXCLUDED.char_count,
                               ja_ratio = EXCLUDED.ja_ratio,
                               lang_hint = EXCLUDED.lang_hint,
                               title = EXCLUDED.title,
                               analysis_sealed = EXCLUDED.analysis_sealed,
                               review_state = EXCLUDED.review_state,
                               updated_at = now()
                           RETURNING id""",
                        session_key,
                        on_d,
                        st_at,
                        et_at,
                        session_kind,
                        chunk_ids,
                        chunk_digest,
                        sealed_place,
                        smap,
                        flagged,
                        char_count,
                        ja_ratio,
                        lang_hint,
                        sealed_title,
                        sealed_analysis,
                        review_state,
                        merged_applied,
                    )
                )
            kept_ids.append(sid)

        # 清理不再对应任何有效切片的陈旧空行（已应用过条目的保留不误删）
        if existing_rows:
            stale_ids = [
                int(r["id"])
                for r in existing_rows
                if int(r["id"]) not in kept_ids
                and int(r["id"]) not in claimed_ids
                and not _json_dict(r["applied_items"])
            ]
            if stale_ids:
                await conn.execute("DELETE FROM recording_sessions WHERE id = ANY($1::bigint[])", stale_ids)

    final_rows = await conn.fetch(
        "SELECT * FROM recording_sessions WHERE on_date = $1 ORDER BY started_at ASC, id ASC",
        on_d,
    )
    return [_serialize_session_summary(r, sealer, tz) for r in final_rows]


def _serialize_session_summary(r: asyncpg.Record | dict[str, Any], sealer: Sealer, tz: ZoneInfo) -> dict[str, Any]:
    st_loc = r["started_at"].astimezone(tz)
    et_loc = r["ended_at"].astimezone(tz)
    dur_min = max(1, int(round((et_loc - st_loc).total_seconds() / 60.0)))
    win_lo, _ = review_window(r["on_date"], tz)
    offset_hours = max(0.0, min(24.0, (st_loc - win_lo).total_seconds() / 3600.0))
    span_hours = max(0.25, min(24.0 - offset_hours, (et_loc - st_loc).total_seconds() / 3600.0))

    analysis_obj: dict[str, Any] = {}
    if r["analysis_sealed"]:
        try:
            analysis_obj = json.loads(_safe_open(sealer, r["analysis_sealed"]) or "{}")
        except ValueError:
            analysis_obj = {}

    analysis_obj = trusted_analysis(analysis_obj)
    concs = analysis_obj.get("conclusions") or []
    promises = analysis_obj.get("promises") or []
    fd = analysis_obj.get("four_dimensions") or {}
    my_gaps = (fd.get("my_gaps") or {}).get("items") or []
    cp_gaps = (fd.get("counterparty_gaps") or {}).get("items") or []

    smap = _json_dict(r["speaker_map"])
    clean_obj = _load_clean_obj(sealer, _row_clean_sealed(r)) if "clean_sealed" in r else {}
    clean_eval = clean_obj.get("session_eval") if isinstance(clean_obj.get("session_eval"), dict) else {}
    show_in_day = clean_eval.get("show_in_day") if "show_in_day" in clean_eval else None
    t_manual = _row_title_manual(r)
    stored_title = _safe_open(sealer, r["title"]) or "对话记录"
    resolved_title, resolved_summary = review_analysis.resolve_session_title_and_summary(
        session_kind=str(r["session_kind"] or ""),
        existing_title=stored_title,
        title_manual=t_manual,
        analysis_obj=analysis_obj,
        clean_obj=clean_obj,
        fallback_title=stored_title,
        start_clock=st_loc.strftime("%H:%M"),
    )
    scene_profile = str(analysis_obj.get("scene_profile") or "") if analysis_obj.get("source") == "llm_verified" else ""
    scene_label = str(analysis_obj.get("scene_label") or "") if analysis_obj.get("source") == "llm_verified" else ""

    return {
        "id": int(r["id"]),
        "session_key": r["session_key"],
        "on_date": r["on_date"].isoformat(),
        "started_at": st_loc.isoformat(),
        "ended_at": et_loc.isoformat(),
        "start_time": st_loc.strftime("%H:%M"),
        "end_time": et_loc.strftime("%H:%M"),
        "duration_minutes": dur_min,
        "offset_pct": round((offset_hours / 24.0) * 100.0, 2),
        "span_pct": round((span_hours / 24.0) * 100.0, 2),
        "session_kind": r["session_kind"],
        "scene_profile": scene_profile,
        "scene_label": scene_label,
        "show_in_day": show_in_day,
        "chunk_count": len(r["chunk_ids"] or []),
        "chunk_ids": [str(c) for c in (r["chunk_ids"] or [])],
        "char_count": int(r["char_count"] or 0),
        "flagged": bool(r["flagged"]),
        "ja_ratio": round(float(r["ja_ratio"] or 0.0), 3),
        "ja_active": bool(float(r["ja_ratio"] or 0.0) >= 0.25 or r["lang_hint"] == "ja"),
        "place": _safe_open(sealer, r["place_label"]),
        "title": resolved_title,
        "title_manual": t_manual,
        "summary": resolved_summary,
        "review_state": r["review_state"],
        "analysis_source": analysis_obj.get("source") or "deterministic",
        "lead_conclusion": concs[0]["text"] if concs else "",
        "promise_count": len(promises),
        "gap_count": len(my_gaps) + len(cp_gaps),
        "speaker_map": smap,
    }


trusted_analysis = review_analysis.trusted_analysis
_sanitize_analysis_for_scope = review_analysis._sanitize_analysis_for_scope


async def _resolve_applied_status(
    conn: asyncpg.Connection,
    sealer: Sealer,
    raw_applied: Any,
) -> dict[str, dict[str, Any]]:
    """把 applied_items 里的 butler_item_id 与 butler_items 实时状态对齐（解密 undo 快照准确判断 can_undo）。"""
    applied = _json_dict(raw_applied)
    item_ids = [
        int(v["butler_item_id"])
        for v in applied.values()
        if isinstance(v, dict) and isinstance(v.get("butler_item_id"), int)
    ]
    if not item_ids:
        return {}

    rows = await conn.fetch(
        "SELECT id, status, result, undo FROM butler_items WHERE id = ANY($1::bigint[])",
        item_ids,
    )
    by_id = {int(r["id"]): r for r in rows}
    out: dict[str, dict[str, Any]] = {}
    for k, v in applied.items():
        if not isinstance(v, dict) or not isinstance(v.get("butler_item_id"), int):
            continue
        bid = int(v["butler_item_id"])
        br = by_id.get(bid)
        if not br:
            continue
        st = str(br["status"])
        undo_dict: dict[str, Any] = {}
        if br["undo"]:
            try:
                parsed_u = json.loads(_safe_open(sealer, br["undo"]) or "{}")
                if isinstance(parsed_u, dict):
                    undo_dict = parsed_u
            except ValueError:
                undo_dict = {}
        out[str(k)] = {
            "butler_item_id": bid,
            "status": st,
            "active": st in ("done", "accepted"),
            "can_undo": st in ("done", "accepted") and bool(undo_dict),
            "result": br["result"] or "",
        }
    return out


async def get_session_detail(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Settings,
    session_ref: int | str,
    *,
    on_d_hint: date | None = None,
    session_key_hint: str = "",
    can_mail: bool = False,
) -> dict[str, Any]:
    tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
    ref_str = str(session_ref).strip()
    sid_int: int | None = None
    try:
        sid_int = int(ref_str)
    except ValueError:
        sid_int = None

    r: asyncpg.Record | None = None
    if sid_int is not None and sid_int > 0:
        r = await conn.fetchrow("SELECT * FROM recording_sessions WHERE id = $1", sid_int)
    if r is None and session_key_hint:
        r = await conn.fetchrow("SELECT * FROM recording_sessions WHERE session_key = $1", session_key_hint)
    if r is None and ":" in ref_str:
        r = await conn.fetchrow("SELECT * FROM recording_sessions WHERE session_key = $1", ref_str)

    people_by_id, people_by_name, aliases, people_by_aka = await _load_people_maps(conn, sealer)

    # 只读旁观（如 hk_view）打开尚未持久化的场次（负临时 ID 或 session_key）：在内存只读拼装完整原话与初筛，绝不 404 或写库报错
    if r is None:
        inferred_d = on_d_hint
        for key_cand in (session_key_hint, ref_str):
            if inferred_d is None and len(key_cand) >= 11 and key_cand[10] == ":" and DATE_RE.match(key_cand[:10]):
                inferred_d = date.fromisoformat(key_cand[:10])
        if inferred_d is not None:
            groups, fanear_titles, fanear_bodies = await _load_day_recording_groups(conn, sealer, inferred_d, tz)
            want_key = session_key_hint or (ref_str if ":" in ref_str else "")
            matched_idx = -1
            for idx, grp in enumerate(groups):
                skey = f"{inferred_d.isoformat()}:{grp[0]['client_id']}"
                if want_key and skey == want_key:
                    matched_idx = idx
                    break
                if sid_int is not None and sid_int < 0 and idx == (-sid_int - 1):
                    matched_idx = idx
                    break
            if 0 <= matched_idx < len(groups):
                grp = groups[matched_idx]
                chunk_ids = [x["client_id"] for x in grp]
                skey = f"{inferred_d.isoformat()}:{chunk_ids[0]}"
                st_at = min(x["started_at"] for x in grp)
                et_at = max(x["ended_at"] for x in grp)
                flagged = any(x["flagged"] for x in grp)
                turns, full_text = parse_transcript_turns(
                    grp, tz, speaker_map={}, aliases=aliases, people_by_id=people_by_id,
                    people_by_name=people_by_name, people_by_aka=people_by_aka,
                )
                session_kind, char_count = classify_session_kind(turns, full_text, flagged=flagged)
                ja_ratio, lang_hint = _detect_ja_metrics(full_text, grp[0].get("lang") or "")
                visit_obj = next((x["visit"] for x in grp if x.get("visit") and x["visit"].get("label")), None)
                place_plain = visit_obj["label"] if visit_obj else ""
                det_analysis = _build_deterministic_session_analysis(
                    session_kind=session_kind,
                    turns=turns,
                    full_text=full_text,
                    ja_ratio=ja_ratio,
                    lang_hint=lang_hint,
                    on_d=inferred_d,
                    history_catalog={},
                )
                dur_m = max(1, int((et_at - st_at).total_seconds() // 60))
                title_plain = _default_session_title(
                    turns, session_kind, st_at.astimezone(tz), place_plain, [],
                    duration_minutes=dur_m,
                )
                transient_row = {
                    "id": sid_int if (sid_int is not None and sid_int < 0) else -(matched_idx + 1),
                    "session_key": skey,
                    "on_date": inferred_d,
                    "started_at": st_at,
                    "ended_at": et_at,
                    "session_kind": session_kind,
                    "chunk_ids": chunk_ids,
                    "char_count": char_count,
                    "flagged": flagged,
                    "ja_ratio": ja_ratio,
                    "lang_hint": lang_hint,
                    "place_label": sealer.seal(place_plain) if place_plain else "",
                    "title": sealer.seal(title_plain),
                    "review_state": "pending",
                    "analysis_sealed": sealer.seal(json.dumps(det_analysis, ensure_ascii=False)),
                    "speaker_map": {},
                }
                speakers: list[dict[str, Any]] = []
                seen_raw: set[str] = set()
                for t in turns:
                    raw_s = t["raw_speaker"]
                    if not t.get("has_explicit_speaker") or raw_s in seen_raw or transcript_clean.is_hard_nonspeech(t):
                        continue
                    seen_raw.add(raw_s)
                    speakers.append({
                        "raw_speaker": raw_s,
                        "speaker_label": t["speaker_label"],
                        "person_id": t["person_id"],
                        "is_self": t["is_self"],
                        "trust": t.get("trust") or SPEAKER_TRUST_ANON,
                        "hint_person_id": t.get("hint_person_id"),
                        "hint_name": t.get("hint_name") or "",
                        "voice_id": t.get("voice_id"),
                    })
                summary = _serialize_session_summary(transient_row, sealer, tz)
                chapters, speaker_stats = _build_session_chapters_and_stats(grp, turns, tz)
                cfg = await brain_llm.load_config(conn, sealer)
                return {
                    "ok": True,
                    "session": {
                        **summary,
                        "speakers": speakers,
                        "speaker_stats": speaker_stats,
                        "chapters": chapters,
                        "turns": turns,
                        "clean": {
                            "ready": False,
                            "source": "",
                            "usable_summary": "",
                            "scenes_present": [],
                            "kept_count": len(turns),
                            "dropped_count": 0,
                        },
                        "analysis": _sanitize_analysis_for_scope(det_analysis, can_mail=can_mail),
                        "applied_items": {},
                        "llm_ready": cfg.ready,
                    },
                    "people": [
                        {"id": p["id"], "name": p["name"], "relation": p["relation"]}
                        for p in people_by_id.values()
                        if not p["archived"]
                    ],
                }
        raise ReviewError("找不到这场对话记录", 404, "not_found")

    chunks = await recording_text.load_chunks(conn, sealer, r["chunk_ids"] or [])

    smap = _json_dict(r["speaker_map"])
    turns, _ = parse_transcript_turns(
        chunks,
        tz,
        speaker_map=smap,
        aliases=aliases,
        people_by_id=people_by_id,
        people_by_name=people_by_name,
        people_by_aka=people_by_aka,
    )

    analysis_obj: dict[str, Any] = {}
    if r["analysis_sealed"]:
        try:
            analysis_obj = json.loads(_safe_open(sealer, r["analysis_sealed"]) or "{}")
        except ValueError:
            analysis_obj = {}
    analysis_obj = _sanitize_analysis_for_scope(trusted_analysis(analysis_obj), can_mail=can_mail)
    clean_obj = _clean_for_turns(_load_clean_obj(sealer, _row_clean_sealed(r)), turns)
    if clean_obj.get("source") in ("llm_clean", "heuristic") and clean_obj.get("turns"):
        turns = _attach_clean_to_turns(turns, clean_obj)
    else:
        clean_obj = transcript_clean.voice_preclean(turns)       # 还没让模型清洗：声纹判成不是人声的先收起
        if clean_obj.get("source") == "heuristic":
            turns = _attach_clean_to_turns(turns, clean_obj)

    # 收集去重后的说话人列表，供前端一键改名或关联人物
    speakers = []
    seen_raw = set()
    for t in turns:
        raw_s = t["raw_speaker"]
        # 硬非人声（<4字/纯打呼杂音）不进说话人名单；声纹误判但有有效句子的保留
        if not t.get("has_explicit_speaker") or raw_s in seen_raw or transcript_clean.is_hard_nonspeech(t):
            continue
        seen_raw.add(raw_s)
        speakers.append({
            "raw_speaker": raw_s,
            "speaker_label": t["speaker_label"],
            "person_id": t["person_id"],
            "is_self": t["is_self"],
            "trust": t.get("trust") or SPEAKER_TRUST_ANON,
            "hint_person_id": t.get("hint_person_id"),
            "hint_name": t.get("hint_name") or "",
            "voice_id": t.get("voice_id"),
        })

    applied_live = await _resolve_applied_status(conn, sealer, r["applied_items"])
    summary = _serialize_session_summary(r, sealer, tz)
    chapters, speaker_stats = _build_session_chapters_and_stats(chunks, turns, tz)
    cfg = await brain_llm.load_config(conn, sealer)

    return {
        "ok": True,
        "session": {
            **summary,
            "speakers": speakers,
            "speaker_stats": speaker_stats,
            "chapters": chapters,
            "turns": turns,
            "clean": {
                "ready": clean_obj.get("source") in ("llm_clean", "heuristic"),
                "source": clean_obj.get("source") or "",
                # 通读全场写的那一段摘要优先；没有才用清洗时每批各写一句拼起来的
                "usable_summary": transcript_clean.own_voice(str((clean_obj.get("brief") or {}).get("summary") or clean_obj.get("usable_summary") or "")),
                "scenes_present": clean_obj.get("scenes_present") or [],
                "kept_count": int(clean_obj.get("kept_count") or 0),
                "dropped_count": int(clean_obj.get("dropped_count") or 0),
                # 整理稿与 V3 正式对话实录
                "tidy_ready": transcript_clean.tidy_ready(clean_obj),
                "filler_count": int((clean_obj.get("tidy") or {}).get("filler") or 0) if transcript_clean.tidy_ready(clean_obj) else 0,
                "dialogue_ready": transcript_clean.dialogue_ready(clean_obj),
                "dialogue": clean_obj.get("dialogue") if transcript_clean.dialogue_ready(clean_obj) else None,
                "note": str((clean_obj.get("dialogue") or {}).get("note") or ""),
            },
            "analysis": analysis_obj,
            "applied_items": applied_live,
            "llm_ready": cfg.ready,
        },
        "people": [
            {"id": p["id"], "name": p["name"], "relation": p["relation"]}
            for p in people_by_id.values()
            if not p["archived"]
        ],
    }


def _row_clean_sealed(row: Any) -> str:
    try:
        return str(row["clean_sealed"] or "")
    except (KeyError, TypeError):
        return ""


def _row_title_manual(row: Any) -> bool:
    try:
        return bool(row["title_manual"])
    except (KeyError, TypeError):
        return False


def _load_clean_obj(sealer: Sealer, sealed: str | None) -> dict[str, Any]:
    if not sealed:
        return {}
    try:
        obj = json.loads(_safe_open(sealer, sealed) or "{}")
    except ValueError:
        return {}
    return obj if isinstance(obj, dict) else {}


def _clean_for_turns(clean: dict[str, Any] | None, turns: list[dict[str, Any]]) -> dict[str, Any]:
    """清洗结果还对不对得上现在的对话行；对不上返回空（当作没清洗过，下次剖析前会重洗，旧的那份在 review_runs 里）。

    清洗按行号给每一行打标签。转写改了、或者拼行的规则变了，行号就错位：11-14 第 2 场清洗后多出 6 行，标签全挪了位置。
    怎么判对得上在 recording_text.clean_matches：给助手的录音文字用同一条规则决定收不收清洗收起的行。
    """
    if not clean or not clean.get("turns"):
        return clean or {}
    return clean if recording_text.clean_matches(clean, turns) else {}


async def _archive_run(
    conn: asyncpg.Connection, sealer: Sealer, row: Any, kind: str, obj: dict[str, Any],
) -> None:
    """清洗 / 剖析跑出来的结果留一份档（review_runs，只追加）。同一份内容不重复存。"""
    payload = json.dumps(obj, ensure_ascii=False, sort_keys=True)
    await conn.execute(
        """INSERT INTO review_runs(session_id, session_key, kind, processor_version, input_hash, chunk_digest, model, payload, payload_digest)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
           ON CONFLICT (session_key, kind, payload_digest) DO NOTHING""",
        int(row["id"]), str(row["session_key"]), kind, int(obj.get("version") or 0), str(obj.get("input_hash") or ""),
        str(obj.get("chunk_digest") or row["chunk_digest"] or ""), str(obj.get("model") or "")[:120],
        sealer.seal(payload), hashlib.sha1(payload.encode("utf-8")).hexdigest(),
    )


async def archive_current_runs(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, int]:
    """把各场次上现存的模型清洗和模型剖析补进 review_runs（086 之前跑出来的没留档）。可以重复跑。"""
    out = {"analysis": 0, "clean": 0}
    for r in await conn.fetch("SELECT * FROM recording_sessions ORDER BY id"):
        for kind, sealed, want in (("analysis", r["analysis_sealed"], "llm_verified"), ("clean", _row_clean_sealed(r), "llm_clean")):
            obj = _load_clean_obj(sealer, sealed)
            if obj.get("source") == want:
                await _archive_run(conn, sealer, r, kind, obj)
                out[kind] += 1
    return out


def _attach_clean_to_turns(turns: list[dict[str, Any]], clean: dict[str, Any] | None) -> list[dict[str, Any]]:
    return transcript_clean.annotate_turns_for_analysis(turns, clean)


async def _owner_clean_hint(conn: asyncpg.Connection, sealer: Sealer) -> str:
    """拉取极简已确认本人背景线索（供无声纹混录时区分哪条第一人称是主人，查不到返回空）。"""
    try:
        rows = await conn.fetch(
            """SELECT facet, text FROM portrait_items
               WHERE status='confirmed' AND facet IN ('focus', 'want', 'drive', 'state')
               ORDER BY seen_at DESC, id DESC LIMIT 4"""
        )
    except Exception:  # noqa: BLE001
        return ""
    bits: list[str] = []
    for r in rows:
        txt = _safe_open(sealer, r["text"]).strip()
        if txt:
            bits.append(txt[:60])
    return "；".join(bits)[:240]


async def clean_recording_session(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Settings,
    session_id: int,
    *,
    force: bool = False,
    note: str = "",
    rescue: bool = False,
    can_mail: bool = False,
    llm_transport: Any = None,
) -> dict[str, Any]:
    """V3 正式对话清洗：整场精读纠错分节（带近 3 天跨场记忆与熟人档案）+ 混说拆轮正式对话实录；原转写不动。"""
    del can_mail
    tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
    r = await conn.fetchrow("SELECT * FROM recording_sessions WHERE id = $1", session_id)
    if r is None:
        raise ReviewError("找不到这场对话记录", 404, "not_found")
    # W2-4：解除程序初判 noise 对手动清洗的 400 硬拒，交由强模型按真实原话判断

    chunks = await recording_text.load_chunks(conn, sealer, r["chunk_ids"] or [])
    people_by_id, people_by_name, aliases, people_by_aka = await _load_people_maps(conn, sealer)
    turns, _ = parse_transcript_turns(
        chunks,
        tz,
        speaker_map=_json_dict(r["speaker_map"]),
        aliases=aliases,
        people_by_id=people_by_id,
        people_by_name=people_by_name,
        people_by_aka=people_by_aka,
    )
    raw_existing = _load_clean_obj(sealer, _row_clean_sealed(r))
    existing = _clean_for_turns(raw_existing, turns)
    on_d = r["on_date"].isoformat() if hasattr(r["on_date"], "isoformat") else str(r["on_date"])
    place = _safe_open(sealer, r["place_label"]) if r["place_label"] else ""
    user_note = (note or "").strip()[:300]
    if user_note or rescue:
        force = True
    reuse = not force and existing.get("source") == "llm_clean" and bool(existing.get("turns"))
    if reuse and transcript_clean.tidy_complete(existing):
        out = await get_session_detail(conn, sealer, settings, session_id)
        out["note"] = "已有清洗结果"
        return out
    tidy_note = ""
    if not turns:
        clean = transcript_clean.empty_clean([])
        clean["source"] = "empty"
        clean["usable_summary"] = "没有可清洗的原话"
    else:
        names = [str(p["name"]) for p in people_by_id.values() if not p["archived"] and p["name"]]
        owner_hint = await _owner_clean_hint(conn, sealer)
        cross_ctx = await load_cross_session_context(
            conn,
            sealer,
            session_id=session_id,
            on_d=r["on_date"],
            started_at=r["started_at"],
            tz=tz,
            turns=turns,
            people_by_id=people_by_id,
            user_note=user_note,
            clean_obj=existing,
            can_mail=False,
        )
        existing_plan = existing.get("v3_plan") if reuse and not force and isinstance(existing.get("v3_plan"), dict) else None
        clean_v3, err_note = await transcript_clean.clean_session_v3(
            turns=turns,
            on_d=on_d,
            place=place,
            names=names,
            user_note=user_note,
            owner_hint=owner_hint,
            cross_context=cross_ctx["clean_context_block"],
            existing_plan=existing_plan,
            conn=conn,
            sealer=sealer,
            llm_transport=llm_transport,
        )
        if clean_v3 is None:
            raise ReviewError(
                err_note or "清洗失败",
                503,
                "rate_limited" if err_note == transcript_clean.RATE_LIMITED_NOTE else "clean_failed",
            )
        if reuse and err_note and not transcript_clean.tidy_ready(clean_v3):
            raise ReviewError(err_note, 503, "clean_failed")
        tidy_note = err_note
        clean = clean_v3
    if rescue or raw_existing.get("user_rescued"):
        clean["user_rescued"] = True
    clean["input_hash"] = turns_hash(turns)
    clean["chunk_digest"] = _chunk_digest(chunks)
    clean_eval = transcript_clean.evaluate_clean_session(turns, clean, flagged=bool(r["flagged"]))
    new_kind = str(r["session_kind"] or "")
    new_title_sealed = r["title"]
    if clean_eval.get("evaluated"):
        clean["session_eval"] = clean_eval
        new_kind = str(clean_eval["recommended_kind"])
        if clean.get("user_rescued") and new_kind == "noise":
            new_kind = "substantive"
            clean["session_eval"] = {**clean_eval, "recommended_kind": "substantive", "show_in_day": True}
    old_title = _safe_open(sealer, r["title"])
    an_obj = _load_clean_obj(sealer, r["analysis_sealed"])
    resolved_t, _ = review_analysis.resolve_session_title_and_summary(
        session_kind=new_kind,
        existing_title=old_title,
        title_manual=_row_title_manual(r),
        analysis_obj=an_obj,
        clean_obj=clean,
        fallback_title=old_title,
        start_clock=r["started_at"].astimezone(tz).strftime("%H:%M"),
    )
    if resolved_t and resolved_t != old_title:
        new_title_sealed = sealer.seal(resolved_t)
    if clean.get("source") == "llm_clean":
        await _archive_run(conn, sealer, r, "clean", clean)

    await conn.execute(
        """UPDATE recording_sessions
           SET clean_sealed = $2,
               session_kind = $3,
               title = $4,
               updated_at = now()
           WHERE id = $1""",
        session_id,
        sealer.seal(json.dumps(clean, ensure_ascii=False)),
        new_kind,
        new_title_sealed,
    )
    out = await get_session_detail(conn, sealer, settings, session_id)
    if tidy_note and not transcript_clean.tidy_ready(clean):
        out["note"] = "旁音标好了，文字这次没整理成，稍后会再试"
        out["tidy_rate_limited"] = tidy_note == transcript_clean.RATE_LIMITED_NOTE
    return out


TIDY_ACTOR = review_auto.TIDY_ACTOR
TIDY_TRIES = review_auto.TIDY_TRIES
_should_auto_analyze_daytime = review_auto.should_auto_analyze_daytime
_session_needs_clean = review_auto.session_needs_clean


async def tidy_pending_sessions(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Settings,
    now: datetime,
    *,
    days: int = 2,
    limit: int = 6,
    settle_minutes: int = 20,
    backlog_days: int = 0,
    auto_analyze_important: bool = True,
    can_mail: bool = True,
    llm_transport: Any = None,
) -> dict[str, Any]:
    return await review_auto.tidy_pending_sessions(
        sys.modules[__name__], conn, sealer, settings, now,
        days=days, limit=limit, settle_minutes=settle_minutes, backlog_days=backlog_days,
        auto_analyze_important=auto_analyze_important, can_mail=can_mail, llm_transport=llm_transport,
    )


async def analyze_recording_session(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Settings,
    session_id: int,
    *,
    skip_clean: bool = False,
    can_mail: bool = False,
    llm_transport: Any = None,
) -> dict[str, Any]:
    """对单场录音执行深度参谋剖析 + 跨场连续剧记忆核验 + 原话锚点校验。"""
    tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
    r = await conn.fetchrow("SELECT * FROM recording_sessions WHERE id = $1", session_id)
    if r is None:
        raise ReviewError("找不到这场对话记录", 404, "not_found")

    if not skip_clean:
        try:
            await clean_recording_session(
                conn, sealer, settings, session_id, force=False, llm_transport=llm_transport,
            )
            r = await conn.fetchrow("SELECT * FROM recording_sessions WHERE id = $1", session_id)
            if r is None:
                raise ReviewError("找不到这场对话记录", 404, "not_found")
        except ReviewError as exc:
            if exc.code not in ("clean_failed", "noise_session", "rate_limited"):
                raise
            log.warning("analyze proceeds without clean: %s", exc.detail)

    chunks = await recording_text.load_chunks(conn, sealer, r["chunk_ids"] or [])

    people_by_id, people_by_name, aliases, people_by_aka = await _load_people_maps(conn, sealer)
    smap = _json_dict(r["speaker_map"])

    turns, full_text = parse_transcript_turns(
        chunks,
        tz,
        speaker_map=smap,
        aliases=aliases,
        people_by_id=people_by_id,
        people_by_name=people_by_name,
        people_by_aka=people_by_aka,
    )
    clean_obj = _clean_for_turns(_load_clean_obj(sealer, _row_clean_sealed(r)), turns)
    turns_for_llm = _attach_clean_to_turns(turns, clean_obj)
    ja_ratio, lang_hint = _detect_ja_metrics(full_text, chunks[0]["lang"] if chunks else "")
    ja_active = bool(ja_ratio >= 0.25 or lang_hint == "ja")
    saved_note = str((clean_obj.get("dialogue") or {}).get("note") or "")

    # R1-3：跨场连续剧记忆（近 3 天有效场次摘要 + 已绑定及对话提及的熟人档案与历史往来/承诺/邮件）
    cross_ctx = await load_cross_session_context(
        conn,
        sealer,
        session_id=session_id,
        on_d=r["on_date"],
        started_at=r["started_at"],
        tz=tz,
        turns=turns,
        people_by_id=people_by_id,
        user_note=saved_note,
        clean_obj=clean_obj,
        can_mail=can_mail,
    )
    history_catalog = cross_ctx["history_catalog"]

    llm_raw, fallback_note = await _call_session_llm_analysis(
        conn,
        sealer,
        turns=turns_for_llm,
        session_kind=r["session_kind"],
        ja_active=ja_active,
        on_d=r["on_date"],
        history_catalog=history_catalog,
        fixes=(clean_obj.get("brief") or {}).get("fixes") if isinstance(clean_obj.get("brief"), dict) else None,
        clean_obj=clean_obj,
        cross_context_block=cross_ctx["analysis_context_block"],
        user_note=saved_note,
        llm_transport=llm_transport,
    )

    if llm_raw is not None:
        verified = validate_and_anchor_analysis(
            llm_raw,
            turns=turns,
            full_text=full_text,
            session_kind=r["session_kind"],
            ja_active=ja_active,
            history_catalog=history_catalog,
            people_by_id=people_by_id,
            clean_obj=clean_obj,
        )
        llm_title = str(llm_raw.get("title") or "").strip()[:80]
        verified.update({
            "title": llm_title,
            "version": ANALYSIS_VERSION,
            "model": str(llm_raw.get("_model") or ""),
            "at": datetime.now(timezone.utc).isoformat(),
            "input_hash": turns_hash(turns),
            "chunk_digest": _chunk_digest(chunks),
            "clean_version": int(clean_obj.get("version") or 0) if clean_obj else 0,
            "cross_sessions_used": len(cross_ctx["recent_sessions"]),
        })
        await _archive_run(conn, sealer, r, "analysis", verified)
        old_t = _safe_open(sealer, r["title"])
        new_title, _ = review_analysis.resolve_session_title_and_summary(
            session_kind=str(r["session_kind"] or ""),
            existing_title=old_t,
            title_manual=_row_title_manual(r),
            analysis_obj=verified,
            clean_obj=clean_obj,
            fallback_title=old_t,
            start_clock=r["started_at"].astimezone(tz).strftime("%H:%M"),
        )
        next_state = "ready" if r["review_state"] == "pending" else r["review_state"]
    else:
        existing_verified: dict[str, Any] = {}
        try:
            prev_a = json.loads(_safe_open(sealer, r["analysis_sealed"]) or "{}")
            if isinstance(prev_a, dict) and prev_a.get("source") == "llm_verified":
                existing_verified = prev_a
        except ValueError:
            existing_verified = {}
        if existing_verified:
            out = await get_session_detail(conn, sealer, settings, session_id, can_mail=can_mail)
            if fallback_note:
                out["note"] = fallback_note
            return out
        verified = _build_deterministic_session_analysis(
            session_kind=r["session_kind"],
            turns=turns,
            full_text=full_text,
            ja_ratio=ja_ratio,
            lang_hint=lang_hint,
            on_d=r["on_date"],
            history_catalog=history_catalog,
            fanear_bodies=[],
        )
        verified["note"] = fallback_note
        new_title = _safe_open(sealer, r["title"])
        next_state = r["review_state"]

    async with conn.transaction():
        await conn.execute(
            """UPDATE recording_sessions
               SET title = $2,
                   ja_ratio = $3,
                   lang_hint = $4,
                   analysis_sealed = $5,
                   review_state = $6,
                   updated_at = now()
               WHERE id = $1""",
            session_id,
            sealer.seal(new_title),
            ja_ratio,
            lang_hint,
            sealer.seal(json.dumps(verified, ensure_ascii=False)),
            next_state,
        )
        await _sync_analysis_items(conn, sealer, session_id, r["on_date"], verified)

    out = await get_session_detail(conn, sealer, settings, session_id, can_mail=can_mail)
    if fallback_note:
        out["note"] = fallback_note
    return out


async def organize_recording_session(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Settings,
    session_id: int,
    *,
    force_clean: bool = False,
    note: str = "",
    rescue: bool = False,
    can_mail: bool = False,
    llm_transport: Any = None,
    on_stage: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """R1-4 / R3-1 统一整理通道：一次触发「V3 精洗对话 → 深度复盘剖析」，彻底消除左右两栏不同步。"""
    if on_stage:
        on_stage("cleaning")
    cleaned = await clean_recording_session(
        conn,
        sealer,
        settings,
        session_id,
        force=force_clean or bool((note or "").strip()),
        note=note,
        rescue=rescue,
        can_mail=can_mail,
        llm_transport=llm_transport,
    )
    sess = cleaned.get("session") or {}
    if not sess.get("turns") or (sess.get("session_kind") == "noise" and not rescue and not sess.get("flagged")):
        return cleaned
    if on_stage:
        on_stage("analyzing")
    return await analyze_recording_session(
        conn,
        sealer,
        settings,
        session_id,
        skip_clean=True,
        can_mail=can_mail,
        llm_transport=llm_transport,
    )


from . import review_trends
_sync_analysis_items = review_trends.sync_analysis_items
build_audio_trends = review_trends.build_audio_trends


# ---- 每晚自动剖析（2026-11-15 需求说明：「要，每晚剖析」） ----
# hakoniwa-review.timer 在 22:30、23:30 剖析当天已有的正事录音，04:30、05:30 补前一天后来新录的；
# 一次把该剖析的都剖析完，同一场最多试 3 次（模型不通时不反复打）。
# 只剖析正事场和标了重点的；闲聊、自言自语、杂音不剖析。约定、往来照旧要用户点「记下」才入库。
AUTO_ANALYZE_TRIES = review_auto.AUTO_ANALYZE_TRIES
AUTO_ANALYZE_ACTOR = review_auto.AUTO_ANALYZE_ACTOR
AUTO_REVIEW_LOCK = review_auto.AUTO_REVIEW_LOCK
auto_analyze_target = review_auto.auto_analyze_target


async def auto_review_cycle(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Settings,
    now: datetime,
    *,
    days: int = 2,
    limit: int = 1,
    settle_minutes: int = 20,
    force_mentor: bool = False,
    llm_transport: Any = None,
) -> dict[str, Any]:
    return await review_auto.auto_review_cycle(
        sys.modules[__name__], conn, sealer, settings, now,
        days=days, limit=limit, settle_minutes=settle_minutes, force_mentor=force_mentor, llm_transport=llm_transport,
    )


async def auto_analyze(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Settings,
    now: datetime,
    *,
    limit: int = 12,
    force: bool = False,
    refresh_daily_mentor: bool = False,
    llm_transport: Any = None,
) -> dict[str, Any]:
    return await review_auto.auto_analyze(
        sys.modules[__name__], conn, sealer, settings, now,
        limit=limit, force=force, refresh_daily_mentor=refresh_daily_mentor, llm_transport=llm_transport,
    )


def _sync_dialogue_speaker(
    clean_obj: dict[str, Any],
    turns: list[dict[str, Any]],
    *,
    raw_spk: str,
    prev_label: str,
    dialogue_speaker: str,
    display_name: str,
    is_self: bool,
    unbind: bool,
    turn_idxs: list[int] | None = None,
) -> bool:
    """R1-4 / R3-2：把本场改名/认人同步回 V3 正式对话实录（dialogue.sections & participants），确保左右两栏即时一致。"""
    if not transcript_clean.dialogue_ready(clean_obj):
        return False
    dlg = clean_obj.get("dialogue")
    if not isinstance(dlg, dict):
        return False
    raw_turn_idxs = {int(t["idx"]) for t in turns if raw_spk and str(t.get("raw_speaker") or "") == raw_spk}
    explicit_idxs = {int(i) for i in (turn_idxs or []) if isinstance(i, int)}
    target_names = {x for x in (dialogue_speaker.strip(), prev_label.strip(), raw_spk.strip()) if x}
    changed = False
    for sec in dlg.get("sections") or []:
        if not isinstance(sec, dict):
            continue
        for e in sec.get("entries") or []:
            if not isinstance(e, dict):
                continue
            e_spk = str(e.get("speaker") or "").strip()
            e_idxs = [int(i) for i in (e.get("idxs") or []) if isinstance(i, int)]
            match_by_name = bool(dialogue_speaker and e_spk == dialogue_speaker.strip())
            match_by_raw = bool(raw_turn_idxs and e_idxs and all(i in raw_turn_idxs for i in e_idxs))
            match_by_prev = bool(not dialogue_speaker and target_names and e_spk in target_names)
            if not (match_by_name or match_by_raw or match_by_prev):
                if not (explicit_idxs and e_idxs and set(e_idxs) & explicit_idxs and e_spk in target_names):
                    continue
            if unbind:
                e["speaker"] = raw_spk or e_spk
                e["is_self"] = False
                e["inferred"] = True
            else:
                e["speaker"] = "我" if is_self else display_name
                e["is_self"] = bool(is_self)
                e["inferred"] = False
            changed = True
    if changed and isinstance(dlg.get("participants"), list):
        for p in dlg["participants"]:
            if not isinstance(p, dict):
                continue
            pl = str(p.get("label") or "").strip()
            if (dialogue_speaker and pl == dialogue_speaker.strip()) or (not dialogue_speaker and pl in target_names):
                p["label"] = (raw_spk or pl) if unbind else ("我" if is_self else display_name)
                p["is_self"] = False if unbind else bool(is_self)
    return changed


async def bind_session_speaker(
    conn: asyncpg.Connection, sealer: Sealer, settings: Settings, *,
    session_id: int, raw_speaker: str = "", person_id: int | None = None,
    new_person_name: str = "", new_person_relation: str = "",
    is_self: bool = False, unbind: bool = False, remember_alias: bool = True,
    dialogue_speaker: str = "", turn_idxs: list[int] | None = None,
    voice_id: int | None = None, remember_voice: bool = False,
    actor: str = "owner", can_mail: bool = False,
) -> dict[str, Any]:
    """把剧本或精洗对话里的说话人绑定到已有/新建人物档案（或标为本人/解除绑定），
    同步刷新 V3 正式对话实录、声纹库（可选）与左侧分析里的人物归属。"""
    raw_spk = (raw_speaker or "").strip()
    dlg_spk = (dialogue_speaker or "").strip()
    if not raw_spk and not dlg_spk:
        raise ReviewError("缺少要绑定的说话人代号")

    tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
    async with conn.transaction():
        srow = await conn.fetchrow("SELECT * FROM recording_sessions WHERE id = $1 FOR UPDATE", session_id)
        if srow is None:
            raise ReviewError("找不到这场对话记录", 404, "not_found")

        smap = _json_dict(srow["speaker_map"])
        prev_entry = smap.get(raw_spk) if raw_spk else None
        prev_label = str(prev_entry.get("name") or "") if isinstance(prev_entry, dict) else ""
        resolved_pid: int | None = None
        display_name = ""

        if unbind:
            display_name = raw_spk or dlg_spk
            if raw_spk:
                smap[raw_spk] = {"name": raw_spk, "person_id": None, "is_self": False, "unbound": True}
        elif is_self:
            display_name = "我"
            if raw_spk:
                smap[raw_spk] = {"name": "我", "person_id": None, "is_self": True}
        elif person_id is not None:
            prow = await conn.fetchrow("SELECT id, name FROM people WHERE id = $1", int(person_id))
            if prow is None:
                raise ReviewError("所选人物不存在", 404, "person_not_found")
            resolved_pid, display_name = int(prow["id"]), str(prow["name"])
            if raw_spk:
                smap[raw_spk] = {"name": display_name, "person_id": resolved_pid, "is_self": False}
        elif new_person_name.strip():
            clean_name = new_person_name.strip()[:60]
            existing_pid = await conn.fetchval("SELECT id FROM people WHERE lower(name) = lower($1) LIMIT 1", clean_name)
            if existing_pid:
                resolved_pid, display_name = int(existing_pid), clean_name
            else:
                raw_rel = new_person_relation.strip()[:40]
                rel_aliases = {"导师": "老师", "教授": "老师", "老师/导师": "老师", "同学": "朋友", "室友": "朋友", "队友": "伙伴", "乐队伙伴": "伙伴"}
                valid_rels = ("家人", "伴侣", "朋友", "伙伴", "合伙人", "同事", "老师", "客户", "其他")
                mapped_rel = rel_aliases.get(raw_rel, raw_rel)
                person_payload: dict[str, Any] = {"name": clean_name}
                if mapped_rel in valid_rels:
                    person_payload["relation"] = mapped_rel
                    if raw_rel and raw_rel != mapped_rel:
                        person_payload["note"] = f"关系备注：{raw_rel}"
                elif raw_rel:
                    person_payload["relation"], person_payload["note"] = "其他", f"关系备注：{raw_rel}"
                created = await domains.create(conn, domains.COLLECTIONS["people"], person_payload, sealer, actor, "review")
                resolved_pid, display_name = int(created["id"]), str(created["name"])
            if raw_spk:
                smap[raw_spk] = {"name": display_name, "person_id": resolved_pid, "is_self": False}
        else:
            raise ReviewError("请选择要关联的人物、填写新人物姓名，或标记为本人")

        # 代号是声纹（「声纹 12」）或显式勾选「记住这个声音」+ 传了 voice_id：反哺声纹库
        vm = _VOICE_LABEL_RE.match(raw_spk) if raw_spk else None
        target_vid = int(vm.group(1)) if vm else (int(voice_id) if voice_id and remember_voice else None)
        if target_vid:
            try:
                pre_chunks = await recording_text.load_chunks(conn, sealer, srow["chunk_ids"] or [])
                stale_fanear_keys = {
                    str(u["fanear_who"]) for pch in pre_chunks for ln in recording_text.chunk_lines(pch, smap)
                    for u in (ln.get("unit") or {},) if u.get("voice_id") == target_vid and u.get("fanear_who")
                }
                if unbind:
                    await voice.confirm(conn, sealer, target_vid, as_="pending", who=actor)
                else:
                    await voice.confirm(conn, sealer, target_vid, as_="self" if is_self else "person", person_id=resolved_pid, name=display_name, who=actor)
                    if vm and raw_spk:
                        smap.pop(raw_spk, None)
                for fk in stale_fanear_keys:
                    smap.pop(fk, None)
            except (voice.VoiceError, ImportError):
                pass

        if raw_spk:
            if unbind:
                if not _is_generic_speaker_label(raw_spk):
                    await conn.execute("DELETE FROM speaker_aliases WHERE alias_name = $1", raw_spk)
            elif remember_alias and not _is_generic_speaker_label(raw_spk):
                await conn.execute(
                    "INSERT INTO speaker_aliases (alias_name, person_id, display_name, updated_at) VALUES ($1, $2, $3, now()) "
                    "ON CONFLICT (alias_name) DO UPDATE SET person_id = EXCLUDED.person_id, display_name = EXCLUDED.display_name, updated_at = now()",
                    raw_spk, resolved_pid, display_name,
                )

        chunks = await recording_text.load_chunks(conn, sealer, srow["chunk_ids"] or [])
        people_by_id, people_by_name, aliases, people_by_aka = await _load_people_maps(conn, sealer)
        turns, full_text = parse_transcript_turns(
            chunks, tz, speaker_map=smap, aliases=aliases, people_by_id=people_by_id,
            people_by_name=people_by_name, people_by_aka=people_by_aka,
        )

        # R1-4：同步更新 V3 正式对话实录中的说话人名，避免改完名后正式对话仍显示旧名
        clean_sealed_next = _row_clean_sealed(srow)
        clean_obj = _load_clean_obj(sealer, clean_sealed_next)
        if clean_obj and _sync_dialogue_speaker(
            clean_obj,
            turns,
            raw_spk=raw_spk,
            prev_label=prev_label,
            dialogue_speaker=dlg_spk,
            display_name=display_name,
            is_self=is_self,
            unbind=unbind,
            turn_idxs=turn_idxs,
        ):
            clean_sealed_next = sealer.seal(json.dumps(clean_obj, ensure_ascii=False))

        old_analysis: dict[str, Any] = {}
        if srow["analysis_sealed"]:
            try:
                old_analysis = json.loads(_safe_open(sealer, srow["analysis_sealed"]) or "{}")
            except ValueError:
                old_analysis = {}

        if old_analysis.get("source") == "llm_verified":
            if unbind and str(old_analysis.get("self_speaker") or "") in ({raw_spk, prev_label, dlg_spk} - {""}):
                old_analysis["self_speaker"] = ""
            old_analysis["speaker_changed"] = True
            cur_hash, old_hash = turns_hash(turns), str(old_analysis.get("input_hash") or "")
            if old_hash and old_hash != cur_hash:
                old_analysis["stale_llm"] = True
                next_analysis, next_title = old_analysis, _safe_open(sealer, srow["title"])
            else:
                non_self_pids = list({int(t["person_id"]) for t in turns if t.get("person_id") and not t.get("is_self")})
                fd = old_analysis.get("four_dimensions") if isinstance(old_analysis.get("four_dimensions"), dict) else {}
                cg = fd.get("counterparty_gaps") if isinstance(fd.get("counterparty_gaps"), dict) else {}
                if isinstance(cg.get("items"), list):
                    next_cp = []
                    for cp in cg["items"]:
                        t_idx = cp.get("turn_idx") if isinstance(cp, dict) else None
                        if isinstance(t_idx, int) and 0 <= t_idx < len(turns):
                            if turns[t_idx].get("is_self") and not dlg_spk:
                                continue
                            if turns[t_idx].get("person_id"):
                                cp = {**cp, "person_id": turns[t_idx]["person_id"], "speaker": turns[t_idx]["speaker_label"]}
                            elif dlg_spk and str(cp.get("speaker") or "").strip() == dlg_spk:
                                cp = {**cp, "person_id": resolved_pid, "speaker": display_name}
                            elif unbind and raw_spk and turns[t_idx].get("raw_speaker") == raw_spk:
                                cp = {**cp, "person_id": None, "speaker": turns[t_idx]["speaker_label"]}
                        next_cp.append(cp)
                    cg["items"] = next_cp
                if isinstance(old_analysis.get("promises"), list):
                    for pr in old_analysis["promises"]:
                        t_idx = pr.get("turn_idx") if isinstance(pr, dict) else None
                        if isinstance(t_idx, int) and 0 <= t_idx < len(turns):
                            if dlg_spk and str(pr.get("speaker") or "").strip() == dlg_spk:
                                pr["speaker"] = display_name
                                pr["person_id"] = resolved_pid
                            else:
                                pr["speaker"] = turns[t_idx]["speaker_label"]
                                if turns[t_idx].get("person_id"):
                                    pr["person_id"] = turns[t_idx]["person_id"]
                                elif unbind and raw_spk and turns[t_idx].get("raw_speaker") == raw_spk:
                                    pr["person_id"] = None
                                elif turns[t_idx].get("is_self") and pr.get("person_id") is None and len(non_self_pids) == 1:
                                    pr["person_id"] = non_self_pids[0]
                if isinstance(old_analysis.get("people_increments"), list):
                    next_pi = []
                    for pi in old_analysis["people_increments"]:
                        t_idx = pi.get("turn_idx") if isinstance(pi, dict) else None
                        if isinstance(t_idx, int) and 0 <= t_idx < len(turns):
                            if turns[t_idx].get("is_self") and not pi.get("person_id") and not dlg_spk:
                                continue
                            if dlg_spk and str(pi.get("person_name") or "").strip() == dlg_spk:
                                pi = {**pi, "person_id": resolved_pid, "person_name": display_name}
                            elif turns[t_idx].get("person_id"):
                                pi = {**pi, "person_id": turns[t_idx]["person_id"], "person_name": turns[t_idx]["speaker_label"]}
                            elif unbind and raw_spk and turns[t_idx].get("raw_speaker") == raw_spk:
                                pi = {**pi, "person_id": None, "person_name": turns[t_idx]["speaker_label"]}
                        next_pi.append(pi)
                    old_analysis["people_increments"] = next_pi
                next_analysis, next_title = old_analysis, _safe_open(sealer, srow["title"])
        else:
            bound_pids = [int(t["person_id"]) for t in turns if t.get("person_id")]
            hist_cat = await load_counterparty_context(conn, sealer, bound_pids, people_by_id, can_mail=False)
            next_analysis = _build_deterministic_session_analysis(
                session_kind=srow["session_kind"], turns=turns, full_text=full_text,
                ja_ratio=float(srow["ja_ratio"] or 0.0), lang_hint=str(srow["lang_hint"] or ""),
                on_d=srow["on_date"], history_catalog=hist_cat, fanear_bodies=[],
            )
            place_plain = _safe_open(sealer, srow["place_label"])
            dur_m = max(1, int((srow["ended_at"] - srow["started_at"]).total_seconds() // 60))
            fallback_t = _default_session_title(
                turns, srow["session_kind"], srow["started_at"].astimezone(tz), place_plain, [],
                duration_minutes=dur_m, clean=_clean_for_turns(clean_obj, turns) or None,
            )
            next_title, _ = review_analysis.resolve_session_title_and_summary(
                session_kind=str(srow["session_kind"] or ""),
                existing_title=_safe_open(sealer, srow["title"]),
                title_manual=_row_title_manual(srow),
                analysis_obj=next_analysis,
                clean_obj=_clean_for_turns(clean_obj, turns),
                fallback_title=fallback_t,
                start_clock=srow["started_at"].astimezone(tz).strftime("%H:%M"),
            )

        await conn.execute(
            """UPDATE recording_sessions
               SET speaker_map = $2,
                   title = $3,
                   analysis_sealed = $4,
                   clean_sealed = $5,
                   updated_at = now()
               WHERE id = $1""",
            session_id, smap, sealer.seal(next_title), sealer.seal(json.dumps(next_analysis, ensure_ascii=False)), clean_sealed_next,
        )

    return await get_session_detail(conn, sealer, settings, session_id, can_mail=can_mail)


# ============================================================================
# 一日复盘（自然日 00:00 → 24:00 客观底片 + 助手清醒导师对账）
# ============================================================================


_build_deterministic_mentor_critique = review_analysis._build_deterministic_mentor_critique
_call_daily_mentor_llm = review_analysis._call_daily_mentor_llm
resolve_session_title_and_summary = review_analysis.resolve_session_title_and_summary


async def _load_sleep_evidence_bundle(
    conn: asyncpg.Connection,
    scan_lo: datetime,
    scan_hi: datetime,
    tz: ZoneInfo,
) -> list[tuple[datetime, datetime, str]]:
    """一次查询拉取 [scan_lo, scan_hi) 及其跨午夜邻域内的真实睡眠与卧床分段样本（统一复用 domains.load_sleep_sample_segments）。"""
    return await domains.load_sleep_sample_segments(conn, scan_lo, scan_hi, tz, kinds=("睡眠", "卧床时间"))


def _cross_midnight_activity_hints(st: Any, win_lo: datetime, win_hi: datetime, now_loc: datetime) -> tuple[str, str]:
    """检测跨 00:00 / 24:00 午夜边界的连续屏幕活跃，生成首尾不断裂标注时刻。"""
    def _active_at_hour(h_dt: datetime) -> bool:
        if h_dt >= now_loc:
            return False
        m_mins = sum(x.minutes for x in st.mac_hours(h_dt, h_dt + timedelta(hours=1)))
        p_mins = sum(x.minutes for x in st.phone_hours(h_dt, h_dt + timedelta(hours=1)))
        return (m_mins + p_mins) >= 10.0

    prev_since = ""
    if _active_at_hour(win_lo) and _active_at_hour(win_lo - timedelta(hours=1)):
        earliest = win_lo - timedelta(hours=1)
        for back in range(2, 7):
            cand = win_lo - timedelta(hours=back)
            if _active_at_hour(cand):
                earliest = cand
            else:
                break
        prev_since = earliest.strftime("%H:%M")

    next_until = ""
    if now_loc > win_hi and _active_at_hour(win_hi - timedelta(hours=1)) and _active_at_hour(win_hi):
        latest_end = win_hi + timedelta(hours=1)
        for fwd in range(1, 6):
            cand = win_hi + timedelta(hours=fwd)
            if _active_at_hour(cand):
                latest_end = cand + timedelta(hours=1)
            else:
                break
        next_until = latest_end.strftime("%H:%M")
    return prev_since, next_until


async def build_daily_review(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Settings,
    *,
    on_d: date,
    today_d: date,
    now_dt: datetime,
    refresh_mentor: bool = False,
    llm_transport: Any = None,
) -> dict[str, Any]:
    """构建自然日 [当日 00:00, 次日 00:00) 的一日复盘完整快照与 30 秒收口动作。"""
    tz_name = settings.timezone or "Asia/Tokyo"
    tz = ZoneInfo(tz_name)
    win_lo, win_hi = review_window(on_d, tz)
    now_loc = now_dt.astimezone(tz)

    # 1. 先同步当日录音场次，区分录音复盘列表（active_sessions）与值得进入「一日总览」的精选场次（day_sessions）
    all_sessions = await sync_recording_sessions(conn, sealer, settings, on_d)
    active_sessions = [s for s in all_sessions if s["session_kind"] != "noise"]
    day_sessions = [s for s in active_sessions if _session_worth_for_day(s)]
    noise_sessions = [s for s in all_sessions if s["session_kind"] == "noise"]

    # 2. 组装 24h 时间光谱（offset 0..23 对应 00:00, 01:00, ..., 23:00）
    # 电脑和手机每小时多久都从 screen_time 取（后端规范 4）：手机同一小时同步那一路有数就用它，没有才用实时那一路，不相加
    st = await screen_time.load(
        conn, sealer, win_lo - timedelta(hours=7), win_hi + timedelta(hours=7), now=now_dt, tz=tz
    )
    mac_slot_min: dict[int, float] = {i: 0.0 for i in range(24)}
    mac_slot_apps: dict[int, dict[str, float]] = {i: {} for i in range(24)}
    mac_hours = st.mac_hours(win_lo, win_hi)
    for h in mac_hours:
        slot = int((h.start - win_lo).total_seconds() // 3600)
        if 0 <= slot < 24:
            mac_slot_min[slot] = h.minutes
            mac_slot_apps[slot] = dict(h.apps)
    mac_synced = bool(mac_hours)

    phone_slot_min: dict[int, float] = {i: 0.0 for i in range(24)}
    phone_slot_app: dict[int, str] = {}
    phone_slot_live: dict[int, bool] = {}
    phone_usage = st.phone_day(win_lo, win_hi)
    phone_synced = phone_usage is not None
    if phone_usage:
        for h_entry in phone_usage.get("hours") or []:
            h_clock = int(h_entry["hour"])
            slot = h_clock % 24
            phone_slot_min[slot] = float(h_entry.get("minutes") or 0.0)
            phone_slot_app[slot] = str(h_entry.get("top_app") or "")
            phone_slot_live[slot] = bool(h_entry.get("live"))

    # 足迹停留点
    visit_rows = await conn.fetch(
        """SELECT id, arrived_at, departed_at, name, area
           FROM place_visits
           WHERE on_date = $1 OR (arrived_at >= $2 AND arrived_at < $3)
           ORDER BY arrived_at ASC""",
        on_d,
        win_lo,
        win_hi,
    )
    places: list[dict[str, Any]] = []
    place_slots: dict[int, str] = {}
    for vr in visit_rows:
        arr = vr["arrived_at"].astimezone(tz)
        if arr < win_lo - timedelta(hours=2) or arr >= win_hi:
            continue
        dep = (vr["departed_at"] or (vr["arrived_at"] + timedelta(hours=1))).astimezone(tz)
        name = place_names.name(_safe_open(sealer, vr["name"]))
        lbl = name or place_names.area(_safe_open(sealer, vr["area"]))
        area = place_names.area(_safe_open(sealer, vr["area"]), label=lbl)
        if not lbl:
            continue
        places.append({
            "id": int(vr["id"]),
            "label": lbl,
            "area": area if area != lbl else "",
            "start_time": arr.strftime("%H:%M"),
            "end_time": dep.strftime("%H:%M") if vr["departed_at"] else "",
        })
        s_slot = max(0, int((max(arr, win_lo) - win_lo).total_seconds() // 3600))
        e_slot = min(23, int((min(dep, win_hi - timedelta(seconds=1)) - win_lo).total_seconds() // 3600))
        for sl in range(s_slot, max(s_slot, e_slot) + 1):
            if 0 <= sl < 24:
                place_slots[sl] = lbl

    # 身体指标（睡眠、步数、静息心率：绝不伪造默认值）
    hm_rows = await conn.fetch(
        """SELECT kind, value, unit, note
           FROM health_metrics
           WHERE on_date = $1
           ORDER BY id DESC""",
        on_d,
    )
    hm_by_kind: dict[str, dict[str, Any]] = {}
    for hr in hm_rows:
        hm_by_kind.setdefault(str(hr["kind"]), {
            "value": float(hr["value"]),
            "unit": hr["unit"] or "",
            "note": _safe_open(sealer, hr["note"]),
        })
    sleep_hours = round(hm_by_kind["睡眠"]["value"], 1) if "睡眠" in hm_by_kind else None
    steps_val = int(round(hm_by_kind["步数"]["value"])) if "步数" in hm_by_kind else None
    resting_hr = int(round(hm_by_kind["静息心率"]["value"])) if "静息心率" in hm_by_kind else None

    # 读取前一日、当日、次日的真实睡眠备注与真实分段样本（只认真实睡眠/卧床记录，绝不靠心率或熄屏臆测）
    prev_d = on_d - timedelta(days=1)
    next_d = on_d + timedelta(days=1)
    sleep_note_rows = await conn.fetch(
        """SELECT on_date, note FROM health_samples
           WHERE kind = ANY($1::text[]) AND on_date = ANY($2::date[]) AND note <> ''
           ORDER BY id DESC LIMIT 30""",
        ["睡眠", "卧床时间"],
        [prev_d, on_d, next_d],
    )
    adj_hm_rows = await conn.fetch(
        "SELECT on_date, note FROM health_metrics WHERE on_date = ANY($1::date[]) AND kind = '睡眠' AND note <> ''",
        [prev_d, next_d],
    )
    prev_sleep_notes: list[str] = []
    cur_sleep_notes = [hm_by_kind["睡眠"]["note"]] if ("睡眠" in hm_by_kind and hm_by_kind["睡眠"]["note"]) else []
    nxt_sleep_notes: list[str] = []
    for ahr in adj_hm_rows:
        nt_plain = _safe_open(sealer, ahr["note"])
        if nt_plain:
            (prev_sleep_notes if ahr["on_date"] == prev_d else nxt_sleep_notes).append(nt_plain)
    for snr in sleep_note_rows:
        nt_plain = _safe_open(sealer, snr["note"])
        if not nt_plain:
            continue
        if snr["on_date"] == prev_d:
            prev_sleep_notes.append(nt_plain)
        elif snr["on_date"] == on_d:
            cur_sleep_notes.append(nt_plain)
        else:
            nxt_sleep_notes.append(nt_plain)

    active_spans_for_sleep: list[tuple[datetime, datetime]] = []
    for h_obj in st.phone_hours(win_lo - timedelta(hours=6), win_hi + timedelta(hours=4)):
        if h_obj.minutes >= 4.0:
            active_spans_for_sleep.append((h_obj.start, h_obj.start + timedelta(minutes=max(15, round(h_obj.minutes)))))
    for _, ls_dt, le_dt in st.phone_spans_in(win_lo - timedelta(hours=6), win_hi + timedelta(hours=4), tz):
        if (le_dt - ls_dt) >= timedelta(minutes=2):
            active_spans_for_sleep.append((ls_dt, le_dt))
    for vr in visit_rows:
        v_arr = vr["arrived_at"].astimezone(tz)
        active_spans_for_sleep.append((v_arr - timedelta(minutes=5), v_arr + timedelta(minutes=10)))
        if vr["departed_at"] is not None:
            v_dep = vr["departed_at"].astimezone(tz)
            active_spans_for_sleep.append((v_dep - timedelta(minutes=10), v_dep + timedelta(minutes=5)))
            if (v_dep - v_arr) <= timedelta(minutes=75):
                active_spans_for_sleep.append((v_arr, v_dep))
    for s_act in active_sessions:
        s_off = review_day24.clock_offset_minutes(str(s_act.get("start_time") or ""))
        if s_off is not None:
            s_st = win_lo + timedelta(minutes=s_off)
            active_spans_for_sleep.append((s_st, s_st + timedelta(minutes=max(10, int(s_act.get("duration_minutes") or 15)))))
    for h_obj in st.mac_hours(win_lo - timedelta(hours=6), win_hi + timedelta(hours=4)):
        if h_obj.minutes >= 4.0:
            active_spans_for_sleep.append((h_obj.start, h_obj.start + timedelta(minutes=max(15, round(h_obj.minutes)))))

    phone_horizon_daily = st.phone_horizon(tz)
    sample_segs_daily = await _load_sleep_evidence_bundle(
        conn, win_lo - timedelta(hours=6), win_hi + timedelta(hours=6), tz
    )
    sleep_spans = review_day24.resolve_day_sleep_spans(
        win_lo=win_lo,
        win_hi=win_hi,
        now_loc=now_loc,
        tz=tz,
        sleep_hours=sleep_hours,
        sleep_notes=cur_sleep_notes,
        prev_sleep_notes=prev_sleep_notes,
        next_sleep_notes=nxt_sleep_notes,
        sample_segments=sample_segs_daily,
        active_spans=active_spans_for_sleep,
    )
    sleep_inferred_tag = ""
    sleep_extends_only = False
    sleep_extends_label = ""
    sleep_mentor_note = ""
    if sleep_spans and any(sp["source"] in ("health_segments", "health_window", "in_bed") for sp in sleep_spans):
        # 24h 时间轴按自然日切片展示，但睡眠 KPI 与导师评价一律按完整整觉时长（醒来日归属），绝不拿午夜腰斩后的半截报睡眠不足
        slp_sum = review_day24.summarize_day_sleep(sleep_spans, on_d)
        sleep_hours = slp_sum["eval_hours"]
        sleep_inferred_tag = slp_sum["tag"]
        sleep_extends_only = bool(slp_sum["extends_only"])
        sleep_extends_label = str(slp_sum["extends_label"] or "")
        sleep_mentor_note = str(slp_sum["mentor_note"] or "")
    elif sleep_hours is None and "卧床时间" in hm_by_kind and hm_by_kind["卧床时间"]["value"] > 0:
        sleep_hours = round(hm_by_kind["卧床时间"]["value"], 1)
        sleep_inferred_tag = "按卧床记录"

    # 睡眠在光谱上的估算段：按还原出的真实睡眠时段对齐小时槽位
    sleep_slots: set[int] = set()
    for sl in range(24):
        sl_lo = win_lo + timedelta(hours=sl)
        sl_hi = sl_lo + timedelta(hours=1)
        if any(review_day24._overlap_minutes(sl_lo, sl_hi, sp["start"], sp["end"]) >= 25.0 for sp in sleep_spans):  # noqa: SLF001
            sleep_slots.add(sl)

    slots: list[dict[str, Any]] = []
    mac_deep_total = 0.0
    mac_active_total = 0.0
    for sl in range(24):
        slot_dt = win_lo + timedelta(hours=sl)
        clock_lbl = f"{slot_dt.hour:02d}:00"
        is_future = slot_dt > now_loc
        m_min = 0.0 if is_future else round(mac_slot_min[sl], 1)
        p_min = 0.0 if is_future else round(phone_slot_min[sl], 1)
        top_mac = max(mac_slot_apps[sl].items(), key=lambda kv: kv[1])[0] if (mac_slot_apps[sl] and m_min > 0) else ""
        mac_kind = observatory.classify_app(top_mac) if top_mac else ("general" if m_min > 0 else "rest")
        mac_deep_total += observatory.deep_minutes(mac_slot_apps[sl], m_min) if not is_future else 0.0
        mac_active_total += m_min

        if is_future:
            track = "future"
        elif sl in sleep_slots and p_min < 5 and (
            m_min < 5 or any(sp["source"] in ("health_segments", "health_window", "in_bed") for sp in sleep_spans)
        ):
            track = "sleep"
        elif mac_kind in ("deep_code", "reading") and m_min >= p_min:
            track = "mac_deep"
        elif m_min >= 5 and m_min >= p_min:
            track = "mac_light"
        elif p_min >= 5:
            track = "phone"
        elif sl in place_slots:
            track = "place"
        else:
            track = "rest"

        tip_parts = [clock_lbl]
        if track == "sleep":
            tip_parts.append("睡眠段")
        if m_min > 0:
            tip_parts.append(f"Mac {top_mac + ' ' if top_mac else ''}{int(round(m_min))}分")
        if p_min > 0:
            tip_parts.append(f"手机 {phone_slot_app.get(sl, '') + ' ' if phone_slot_app.get(sl) else ''}{int(round(p_min))}分")
        if sl in place_slots:
            tip_parts.append(f"在 {place_slots[sl]}")

        slots.append({
            "slot": sl,
            "hour_label": clock_lbl,
            "track": track,
            "future": is_future,
            "mac_minutes": m_min,
            "mac_app": top_mac,
            "phone_minutes": p_min,
            "phone_app": phone_slot_app.get(sl, ""),
            "place": place_slots.get(sl, ""),
            "tooltip": " · ".join(tip_parts),
        })

    # 3. 计划 vs 实况对账（日程、未完顺延约定/步骤、编程手交付）
    day_lo_cal = datetime.combine(on_d, time.min, tz)
    day_hi_cal = day_lo_cal + timedelta(days=1)
    ev_rows = await conn.fetch(
        """SELECT * FROM calendar_events
           WHERE status <> 'cancelled' AND start_at < $2
             AND (end_at > $1 OR (end_at IS NULL AND start_at >= $1))
           ORDER BY all_day DESC, start_at ASC, id ASC""",
        day_lo_cal,
        day_hi_cal,
    )
    events = [calendar_hub.serialize_event_row(er, sealer, tz) for er in ev_rows if er["start_at"]]

    # 未兑现约定与连续顺延天数检测
    people_rows = await conn.fetch("SELECT id, name FROM people")
    p_names = {int(pr["id"]): str(pr["name"]) for pr in people_rows}
    open_prom_rows = await conn.fetch(
        """SELECT id, person_id, direction, what, due, created_at
           FROM promises
           WHERE NOT done
             AND (due <= $1 OR (due IS NULL AND created_at < $2))
           ORDER BY due ASC NULLS LAST, id ASC
           LIMIT 12""",
        on_d,
        win_hi,
    )
    carryovers: list[dict[str, Any]] = []
    for pr in open_prom_rows:
        what_txt = _safe_open(sealer, pr["what"]).strip()
        if not what_txt:
            continue
        anchor_d = pr["due"] or pr["created_at"].astimezone(tz).date()
        overdue_days = max(0, (on_d - anchor_d).days)
        pname = p_names.get(int(pr["person_id"])) if pr["person_id"] else ""
        carryovers.append({
            "kind": "promise",
            "id": int(pr["id"]),
            "title": what_txt,
            "direction": pr["direction"],
            "person_name": pname,
            "due": pr["due"].isoformat() if pr["due"] else "",
            "overdue_days": overdue_days,
        })

    # 今日编程手交付（dev_deliverables）
    deliv_rows = await conn.fetch(
        """SELECT id, project, title, state, test_passed, test_failed, updated_at
           FROM dev_deliverables
           WHERE updated_at >= $1 AND updated_at < $2
           ORDER BY updated_at DESC LIMIT 12""",
        win_lo,
        win_hi,
    )
    deliverables = [
        {
            "id": int(dr["id"]),
            "project": dr["project"] or "箱庭",
            "title": dr["title"] or "代码交付",
            "state": dr["state"] or "",
            "test_passed": int(dr["test_passed"] or 0),
            "test_failed": int(dr["test_failed"] or 0),
            "updated_time": dr["updated_at"].astimezone(tz).strftime("%H:%M") if dr["updated_at"] else "",
        }
        for dr in deliv_rows
    ]

    # 4. 个人花销（只算「个人收支」这本账：煤炉生意和代购都不混进来；退货了的不算）
    tx_rows = await conn.fetch(
        """SELECT id, direction, amount, currency, category, merchant, note
           FROM transactions
           WHERE dup_of IS NULL AND void_reason = '' AND book = '个人收支' AND on_date = $1
           ORDER BY id DESC LIMIT 40""",
        on_d,
    )
    tx_items: list[dict[str, Any]] = []
    exp_jpy = 0.0
    inc_jpy = 0.0
    other_cur_bag: dict[str, float] = {}
    inc_other_bag: dict[str, float] = {}
    for tr in tx_rows:
        amt = float(tr["amount"] or 0.0)
        cur = (tr["currency"] or "JPY").upper()
        if tr["direction"] == "支出":
            if cur == "JPY":
                exp_jpy += amt
            else:
                other_cur_bag[cur] = other_cur_bag.get(cur, 0.0) + amt
        elif tr["direction"] == "收入":
            if cur == "JPY":
                inc_jpy += amt
            else:
                inc_other_bag[cur] = inc_other_bag.get(cur, 0.0) + amt
        sign = "-" if tr["direction"] == "支出" else ("+" if tr["direction"] == "收入" else "")
        tx_items.append({
            "id": int(tr["id"]),
            "direction": tr["direction"],
            "amount": amt,
            "currency": cur,
            "amount_text": f"{sign}{_fmt_yen_or_cur(amt, cur)}",
            "title": (tr["merchant"] or tr["category"] or "日常流水").strip(),
            "category": tr["category"] or "日常",
            "note": _safe_open(sealer, tr["note"])[:120],
        })

    # 4b. 煤炉（公司）账当天的支出：只汇总给人看、给点评用，不混进个人账（2026-11-15：11-14 用煤炉信用卡买水和饭、
    #     场贩买卡是合伙进货，个人账一笔没有，页面写「¥0」、点评说成没花钱）
    biz_rows = await conn.fetch(
        """SELECT amount, currency, category, merchant FROM transactions
           WHERE dup_of IS NULL AND void_reason = '' AND owner = '公司' AND on_date = $1 AND direction = '支出'
           ORDER BY id DESC LIMIT 40""",
        on_d,
    )
    biz_exp_jpy = sum(float(r["amount"] or 0.0) for r in biz_rows if (r["currency"] or "JPY").upper() == "JPY")
    biz_items = [str(r["merchant"] or r["category"] or "").strip()[:40] for r in biz_rows[:5]]

    # 5. 今日聊天原话与已存日记（按自然日 00:00–24:00 窗口拉取）
    talk_lines = await daytalk.lines(conn, sealer, on_d, tz, window_override=(win_lo, win_hi))
    j_rows = await conn.fetch(
        "SELECT id, mood, body, tags FROM journal WHERE on_date = $1 ORDER BY id DESC LIMIT 5",
        on_d,
    )
    journals = [
        {
            "id": int(jr["id"]),
            "mood": int(jr["mood"]) if jr["mood"] is not None else None,
            "body": _safe_open(sealer, jr["body"]),
            "tags": jr["tags"] or "",
        }
        for jr in j_rows
    ]
    web_cnt = sum(1 for ln in talk_lines if (ln.get("where") or "对话") in ("对话", "助手书房"))
    qq_cnt = sum(1 for ln in talk_lines if (ln.get("where") or "对话") not in ("对话", "助手书房"))

    # 收集今日录音里尚未入库的承诺（供右侧一键收口胶囊使用）
    pending_session_promises: list[dict[str, Any]] = []
    sess_rows = await conn.fetch(
        "SELECT id, analysis_sealed, applied_items FROM recording_sessions WHERE on_date = $1 AND session_kind <> 'noise' ORDER BY started_at ASC",
        on_d,
    )
    for sr in sess_rows:
        applied_live = await _resolve_applied_status(conn, sealer, sr["applied_items"])
        try:
            a_obj = trusted_analysis(json.loads(_safe_open(sealer, sr["analysis_sealed"]) or "{}"))
        except ValueError:
            a_obj = {}
        for pr in a_obj.get("promises") or []:
            ik = str(pr.get("item_key") or "")
            if ik and applied_live.get(ik, {}).get("active"):
                continue
            pending_session_promises.append({**pr, "session_id": int(sr["id"])})

    # 6. 清醒导师短评（优先读已缓存或刷新调用模型，兜底确定性直球文案）
    existing_dr = await conn.fetchrow("SELECT * FROM daily_reviews WHERE on_date = $1", on_d)
    applied_daily = await _resolve_applied_status(conn, sealer, existing_dr["applied_items"]) if existing_dr else {}

    det_mentor = _build_deterministic_mentor_critique(
        on_d=on_d,
        is_today=(on_d == today_d),
        events=events,
        carryovers=carryovers,
        mac_synced=mac_synced,
        mac_total_min=int(round(mac_active_total)),
        mac_deep_min=int(round(mac_deep_total)),
        phone_synced=phone_synced,
        phone_min=int(round(phone_usage["minutes"])) if phone_usage else 0,
        sleep_hours=sleep_hours,
        sleep_note=sleep_mentor_note,
        sessions=day_sessions,
        unapplied_promise_count=len(pending_session_promises),
        expense_jpy=int(round(exp_jpy)),
    )

    mac_app_totals: dict[str, float] = {}
    for _apps in mac_slot_apps.values():
        for _app_name, _app_min in _apps.items():
            mac_app_totals[_app_name] = mac_app_totals.get(_app_name, 0.0) + float(_app_min or 0.0)
    mac_top_apps = [{"app": k, "minutes": int(round(v))} for k, v in sorted(mac_app_totals.items(), key=lambda kv: -kv[1])[:8] if round(v) > 0]
    real_deliverables = [{"project": d["project"], "title": d["title"], "state": d["state"]} for d in deliverables if _is_real_deliverable(d)][:10]
    llm_facts = {
        "date": on_d.isoformat(),
        "scheduled_events": [{"title": e["title"], "start_time": e["start_time"]} for e in events[:10]],
        "carryovers": carryovers[:8],
        "mac_screen": {"synced": mac_synced, "total_minutes": int(round(mac_active_total)) if mac_synced else "没同步",
                       "deep_minutes": int(round(mac_deep_total)) if mac_synced else "没同步", "top_apps": mac_top_apps},
        "phone_screen": {"synced": phone_synced, "minutes": int(round(phone_usage["minutes"])) if phone_usage else "没同步",
                         "top_apps": [{**a, "minutes": int(round(float(a.get("minutes") or 0)))} for a in (phone_usage.get("top_apps") or [])[:5]] if phone_usage else []},
        "places": [{"label": p["label"], "start_time": p["start_time"], "end_time": p["end_time"]} for p in places[:12]],
        "sleep_hours": sleep_hours if sleep_hours is not None else (sleep_mentor_note or "没测"),
        "steps": steps_val if steps_val is not None else "没测",
        "personal_expense_jpy": int(round(exp_jpy)) if tx_items else "没记账",
        "personal_expense_recorded": bool(tx_items),
        "business_expense_jpy": int(round(biz_exp_jpy)) if biz_rows else "没记账",
        "business_expense_items": biz_items,
        "recording_sessions": [
            {
                "title": s_["title"],
                "start_time": s_["start_time"],
                **({"summary": s_["summary"]} if s_.get("summary") else {}),
                **({"lead_conclusion": s_["lead_conclusion"]} if s_.get("lead_conclusion") else {}),
            }
            for s_ in day_sessions
        ],
        "unapplied_promises_count": len(pending_session_promises),
        "shipped_changes_count": len(real_deliverables),
        "deliverables": real_deliverables,
        "journals": [{"mood": j["mood"], "body": (j["body"] or "")[:2000]} for j in journals],
        "talk_highlights": [str(ln.get("text") or "")[:400] for ln in talk_lines if str(ln.get("text") or "").strip()],
        "context_notes": ["メルカリ（煤炉）是他自己的生意，在メルカリ上花的时间多半是在工作，不是在逛。"],
    }
    facts_hash = hashlib.sha256(json.dumps(llm_facts, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]

    mentor_obj = det_mentor
    cached_fresh = False
    if existing_dr and existing_dr["mentor_critique"]:
        try:
            cached = json.loads(_safe_open(sealer, existing_dr["mentor_critique"]) or "{}")
            if isinstance(cached, dict) and cached.get("headline") and cached.get("source") == "llm":
                mentor_obj = cached
                cached_fresh = cached.get("facts_hash") == facts_hash
        except ValueError:
            mentor_obj = det_mentor

    if refresh_mentor and not cached_fresh:
        llm_mentor = await _call_daily_mentor_llm(conn, sealer, llm_facts, llm_transport=llm_transport)
        if llm_mentor:
            llm_mentor["facts_hash"] = facts_hash
            mentor_obj = llm_mentor

    # 7. 组装 1～3 个无框 30 秒收口胶囊（每个都走可撤销入库）
    wrapup_actions: list[dict[str, Any]] = []
    if carryovers:
        top_co = carryovers[0]
        next_day_iso = (max(on_d, today_d) + timedelta(days=1)).isoformat()
        co_key = f"daily_postpone_promise:{top_co['id']}:{next_day_iso}"
        wrapup_actions.append({
            "item_key": co_key,
            "label": f"将「{top_co['title'][:20]}」顺延至 {next_day_iso[5:]}",
            "sub": f"已经拖了 {top_co['overdue_days']} 天" if top_co["overdue_days"] > 0 else "没做完的约定挪到明天",
            "payload": {
                "scope": "daily",
                "on_date": on_d.isoformat(),
                "item_key": co_key,
                "kind": "postpone_promise",
                "title": f"顺延约定：{top_co['title'][:40]}",
                "promise_id": top_co["id"],
                "due": next_day_iso,
            },
            "applied": applied_daily.get(co_key),
        })

    if pending_session_promises:
        batch_key = f"daily_batch_promises:{on_d.isoformat()}"
        rows_data = []
        for pp in pending_session_promises[:6]:
            row_d: dict[str, Any] = {
                "direction": pp.get("direction") or "我答应的",
                "what": str(pp.get("what") or "")[:240],
            }
            if pp.get("due") and DATE_RE.match(str(pp["due"])):
                row_d["due"] = str(pp["due"])
            raw_pp_pid = pp.get("person_id")
            if isinstance(raw_pp_pid, int) and not isinstance(raw_pp_pid, bool) and raw_pp_pid in p_names:
                row_d["person_id"] = raw_pp_pid
            rows_data.append(row_d)
        wrapup_actions.append({
            "item_key": batch_key,
            "label": f"把今天录音里答应的 {len(rows_data)} 件事记下",
            "sub": f"首项：{rows_data[0]['what'][:26]}",
            "payload": {
                "scope": "daily",
                "on_date": on_d.isoformat(),
                "item_key": batch_key,
                "kind": "batch_promises",
                "title": f"录入 {on_d.isoformat()} 录音提炼的 {len(rows_data)} 项约定",
                "rows": rows_data,
            },
            "applied": applied_daily.get(batch_key),
        })

    # 不再预生成硬拼的 AI 假日记：没有日记时改为「先和助手聊聊今天」，由她采访出本人的思考后再整理落库
    has_day_substance = bool(day_sessions or events or places or mac_active_total >= 30)
    if not journals and has_day_substance:
        clues: list[str] = []
        if day_sessions:
            clues.append("重点对话：" + "、".join(s["title"][:24] for s in day_sessions[:3]))
        if events:
            clues.append("日程：" + "、".join(str(e.get("title") or "")[:20] for e in events[:3]))
        non_home_places = [
            str(p.get("label") or "")
            for p in places
            if str(p.get("label") or "").strip() not in ("", "家", "家里", "家中", "住所", "Home", "home")
        ]
        if non_home_places:
            clues.append("去过：" + "、".join(dict.fromkeys(non_home_places[:3])))
        clue_text = "；".join(clues)
        interview_sub = (
            f"围绕今天的{len(day_sessions)}场重点对话和行程聊几句，把你的想法聊完再写成日记"
            if day_sessions
            else "先让助手问你几个关于今天的问题，聊完你的想法再整理成日记"
        )
        interview_prompt = (
            f"帮我做一下 {on_d.isoformat()} 的日记采访。"
            + (f"今天的主要轨迹：{clue_text}。" if clue_text else "")
            + "请不要先替我预生成日记：先围绕今天真正发生的事，用自然聊天的语气问我 2 到 3 个问题（比如最在意的事、当时的想法或现在回头看的感受），等我回答完以后，再把我的思考和今天的经历加工成一篇第一人称日记记下来。"
        )
        j_key = f"daily_diary_interview:{on_d.isoformat()}"
        wrapup_actions.append({
            "item_key": j_key,
            "label": "聊聊今天，写成日记",
            "sub": interview_sub,
            "payload": {
                "scope": "daily",
                "on_date": on_d.isoformat(),
                "item_key": j_key,
                "kind": "diary_interview",
                "title": f"{on_d.isoformat()} 日记采访",
                "prompt": interview_prompt,
            },
            "applied": None,
        })

    spectrum_snapshot = {
        "window_start": win_lo.isoformat(),
        "window_end": win_hi.isoformat(),
        "slots": slots,
        "places": places,
    }
    if viewer.writes_allowed():
        sealed_spec = sealer.seal(json.dumps(spectrum_snapshot, ensure_ascii=False))
        sealed_mentor = sealer.seal(json.dumps(mentor_obj, ensure_ascii=False))
        await conn.execute(
            """INSERT INTO daily_reviews (on_date, spectrum_sealed, mentor_critique, updated_at)
               VALUES ($1, $2, $3, now())
               ON CONFLICT (on_date) DO UPDATE
               SET spectrum_sealed = EXCLUDED.spectrum_sealed,
                   mentor_critique = EXCLUDED.mentor_critique,
                   updated_at = now()""",
            on_d,
            sealed_spec,
            sealed_mentor,
        )

    cfg = await brain_llm.load_config(conn, sealer)

    exp_parts: list[str] = []
    if exp_jpy > 0:
        exp_parts.append(_fmt_yen_or_cur(exp_jpy, "JPY"))
    for cur_k, cur_v in other_cur_bag.items():
        exp_parts.append(_fmt_yen_or_cur(cur_v, cur_k))

    inc_parts: list[str] = []
    if inc_jpy > 0:
        inc_parts.append(f"+{_fmt_yen_or_cur(inc_jpy, 'JPY')}")
    for cur_k, cur_v in inc_other_bag.items():
        inc_parts.append(f"+{_fmt_yen_or_cur(cur_v, cur_k)}")

    # 2026-11-15 用户：饭耳整理弃掉——仍入库原转写，复盘不再露出时段卡/片段小结/随身总结
    day_notes: list[dict[str, Any]] = []
    ribbon_14d = await _build_signal_ribbon(conn, sealer, on_d=on_d, today_d=today_d, tz=tz, days=14, now_dt=now_dt)
    day_footprints = await _build_day_footprint_summary(
        conn,
        sealer,
        on_d=on_d,
        tz=tz,
        active_sessions=active_sessions,
        compact=True,
    )
    # 一日总览仅保留本人在书房/对话里说的话（不再用脆弱正则猜闲聊/指令）
    day_talk_lines = [
        ln for ln in talk_lines
        if (ln.get("where") or "对话") in ("对话", "助手书房") and str(ln.get("text") or "").strip()
    ]
    real_deliverables = [d for d in deliverables if _is_real_deliverable(d)]
    timeline = _build_day_timeline(
        events=events,
        places=places,
        sessions=day_sessions,
        day_notes=day_notes,
        deliverables=real_deliverables,
        talk_lines=day_talk_lines,
        journals=journals,
    )

    if sleep_hours is not None:
        sleep_disp = f"{sleep_hours:.1f}h"
        base_bits: list[str] = []
        if sleep_inferred_tag:
            base_bits.append(sleep_inferred_tag)
        if steps_val is not None:
            base_bits.append(f"步数 {steps_val:,}")
        if resting_hr:
            base_bits.append(f"静息 {resting_hr} bpm")
        sleep_sub = " · ".join(base_bits) if base_bits else "已同步今日睡眠"
    elif sleep_extends_only:
        sleep_disp = sleep_extends_label or "已早睡"
        base_bits = [sleep_inferred_tag] if sleep_inferred_tag else []
        if steps_val is not None:
            base_bits.append(f"步数 {steps_val:,}")
        if resting_hr:
            base_bits.append(f"静息 {resting_hr} bpm")
        sleep_sub = " · ".join(base_bits) if base_bits else "当晚提前入睡至次日"
    elif steps_val is not None:
        sleep_disp = f"{steps_val:,} 步"
        sleep_sub = "当日无睡眠记录" + (f" · 静息 {resting_hr} bpm" if resting_hr else "")
    elif resting_hr is not None:
        sleep_disp = f"{resting_hr} bpm"
        sleep_sub = "静息心率 · 当日无睡眠记录"
    else:
        sleep_disp = "未同步"
        sleep_sub = "身体数据待同步"

    conv_sub_parts: list[str] = []
    if pending_session_promises:
        conv_sub_parts.append(f"{len(pending_session_promises)} 件约定待记下")
    extra_audio = len(active_sessions) - len(day_sessions)
    if extra_audio > 0:
        conv_sub_parts.append(f"另有 {extra_audio} 段零碎独白在录音页")

    tap_rows = await conn.fetch(
        """SELECT tapped_at, card, merchant, amount, station_name
           FROM transit_taps
           WHERE tapped_at >= $1 AND tapped_at < $2
           ORDER BY tapped_at ASC LIMIT 20""",
        win_lo,
        win_hi,
    )
    timed_spends = [
        {
            "time": tr["tapped_at"].astimezone(tz).strftime("%H:%M"),
            "badge": str(tr["card"] or "刷卡"),
            "title": str(tr["merchant"] or tr["station_name"] or "交通刷卡"),
            "amount_text": f"-{_fmt_yen_or_cur(float(tr['amount'] or 0.0), 'JPY')}" if float(tr["amount"] or 0.0) > 0 else "",
        }
        for tr in tap_rows
    ]

    prev_act_since, next_act_until = _cross_midnight_activity_hints(st, win_lo, win_hi, now_loc)
    computer_detail = await screen_time.load_computer_detail(conn, sealer, win_lo, win_hi)
    day24_pack = review_day24.build_day_24h_reconstruction(
        win_lo=win_lo,
        win_hi=win_hi,
        now_loc=now_loc,
        sleep_spans=sleep_spans,
        mac_slot_min=mac_slot_min,
        mac_slot_apps=mac_slot_apps,
        mac_synced=mac_synced,
        phone_slot_min=phone_slot_min,
        phone_slot_app=phone_slot_app,
        phone_slot_live=phone_slot_live,
        phone_live_spans=st.phone_spans_in(win_lo, win_hi, tz),
        phone_horizon=phone_horizon_daily,
        places=places,
        footprints=day_footprints,
        sessions=day_sessions,
        events=events,
        deliverables=real_deliverables,
        talk_lines=day_talk_lines,
        tx_items=tx_items,
        timed_spends=timed_spends,
        resting_hr=resting_hr,
        prev_active_since=prev_act_since,
        next_active_until=next_act_until,
        computer_detail=computer_detail,
    )

    phone_horizon_hm = (
        phone_horizon_daily.astimezone(tz).strftime("%H:%M")
        if phone_horizon_daily is not None and win_lo <= phone_horizon_daily < min(win_hi, now_loc) - timedelta(hours=1)
        else ""
    )
    phone_base_sub = (
        " · ".join(f"{a['app']} {int(round(a['minutes']))}m" for a in (phone_usage.get("top_apps") or [])[:2])
        if phone_usage and phone_usage.get("top_apps")
        else ("今日手机屏幕活跃" if phone_usage else "等待手机屏幕记录同步")
    )
    phone_sub_final = f"截至 {phone_horizon_hm} 同步（手机待续传）" if phone_horizon_hm else phone_base_sub

    return {
        "ok": True,
        "date": on_d.isoformat(),
        "weekday": _WEEKDAY_ZH[on_d.weekday()],
        "today": today_d.isoformat(),
        "is_today": on_d == today_d,
        "cutoff_label": "00:00 – 24:00",
        "llm_ready": cfg.ready,
        "ribbon_14d": ribbon_14d,
        "day_notes": day_notes,
        "timeline": timeline,
        "day_blocks": day24_pack["day_blocks"],
        "computer_detail": computer_detail,
        "footprints": day_footprints,
        "spectrum": {
            "window_start": win_lo.isoformat(),
            "window_end": win_hi.isoformat(),
            "slots": slots,
            "segments": day24_pack["segments"],
            "place_spans": day24_pack["place_spans"],
            "sleep_spans": day24_pack["sleep_spans"],
            "places": places,
            "session_anchors": [
                {
                    "id": s["id"],
                    "title": s["title"],
                    "start_time": s["start_time"],
                    "end_time": s["end_time"],
                    "offset_pct": s["offset_pct"],
                    "span_pct": s["span_pct"],
                    "flagged": s["flagged"],
                    "session_kind": s["session_kind"],
                }
                for s in day_sessions
            ],
        },
        "kpis": {
            "mac_screen": {
                "synced": mac_synced,
                "total_minutes": int(round(mac_active_total)) if mac_synced else None,
                "deep_minutes": int(round(mac_deep_total)) if mac_synced else None,
                "display": f"{mac_deep_total / 60.0:.1f}h" if mac_synced else "未同步",
                "sub": f"总亮屏 {int(round(mac_active_total))} 分钟" if mac_synced else "等待 Mac 采集器上报",
            },
            "phone_screen": {
                "synced": phone_synced,
                "minutes": int(round(phone_usage["minutes"])) if phone_usage else None,
                "display": f"{int(round(phone_usage['minutes']))}m" if phone_usage else "未同步",
                "sub": phone_sub_final,
                "synced_until": phone_horizon_daily.astimezone(tz).isoformat() if phone_horizon_daily is not None else None,
                "pending_after": phone_horizon_hm or None,
            },
            "sleep": {
                "synced": bool(sleep_hours is not None or sleep_extends_only),
                "any_body_synced": bool(sleep_hours is not None or sleep_extends_only or steps_val is not None or resting_hr is not None),
                "hours": sleep_hours,
                "steps": steps_val,
                "resting_hr": resting_hr,
                "display": sleep_disp,
                "sub": sleep_sub,
            },
            "conversations": {
                "session_count": len(day_sessions),
                "total_session_count": len(active_sessions),
                "note_count": len(day_notes),
                "talk_lines": len(talk_lines),
                "display": f"{len(day_sessions)} 场",
                "sub": " · ".join(conv_sub_parts[:2]) if conv_sub_parts else ("当日无重点录音" if not day_sessions else "已整理进时间轴"),
            },
            "personal_spend": {
                "expense_jpy": int(round(exp_jpy)),
                "income_jpy": int(round(inc_jpy)),
                "other_currencies": other_cur_bag,
                "other_income_currencies": inc_other_bag,
                "tx_count": len(tx_items),
                "recorded": bool(tx_items),
                "business_expense_jpy": int(round(biz_exp_jpy)),
                # 一笔没记时写「没记」，不写 ¥0：没记账不等于没花钱
                "display": (" + ".join(exp_parts) if exp_parts else _fmt_yen_or_cur(0, "JPY")) if tx_items else "没记",
                "sub": " · ".join(x for x in (
                    f"个人账 {len(tx_items)} 笔" if tx_items else "点一下跟助手说花了什么",
                    f"煤炉账 {_fmt_yen_or_cur(biz_exp_jpy, 'JPY')}" if biz_rows else "",
                ) if x),
            },
        },
        "reconcile": {
            "events": events,
            "carryovers": carryovers,
            "deliverables": deliverables,
        },
        "finance": {
            "items": tx_items,
            "expense_text": " + ".join(exp_parts),
            "income_text": " ".join(inc_parts),
        },
        "sessions": {
            "items": active_sessions,
            "noise_count": len(noise_sessions),
        },
        "daytalk": {
            "total_lines": len(talk_lines),
            "web_lines": web_cnt,
            "qq_lines": qq_cnt,
            "samples": [
                {"at": ln["at"], "where": ln.get("where") or "对话", "text": ln["text"][:140]}
                for ln in talk_lines[:6]
            ],
            "journals": journals,
        },
        "mentor": mentor_obj,
        "wrapup_actions": wrapup_actions[:3],
    }

# ---------- 外拆子模块公开符号兼容导出（Wave C） ----------
ANALYZE_WAIT_S = 80.0
_GPS_MAX_FILE_BYTES = review_footprints._GPS_MAX_FILE_BYTES
_load_gps_days_bundle = review_footprints._load_gps_days_bundle
_build_day_footprint_summary = review_footprints._build_day_footprint_summary
_event_for_stop = review_footprints._event_for_stop
_prefer_primary_route_source = review_footprints._prefer_primary_route_source
build_footprints_review = review_footprints.build_footprints_review
_review_clock_minutes = review_rhythm._review_clock_minutes
_resolve_window_bounds = review_rhythm._resolve_window_bounds
_build_day_timeline = review_rhythm._build_day_timeline
_build_signal_ribbon = review_rhythm._build_signal_ribbon
build_rhythm_review = review_rhythm.build_rhythm_review
_SPEAKER_CODE_RE = re.compile(r"^(?:说话人|声音|Speaker|原声记录)\s*\S{0,4}$", re.I)
