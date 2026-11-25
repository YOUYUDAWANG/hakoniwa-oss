"""录音复盘深度剖析、原话锚定与跨场连续剧记忆（由 review_hub.py 外拆，R1-2/R1-3/R1-6）。

职责边界：
- 原话精确/滑窗锚定（locate_quote_anchor / reanchor_analysis）；
- 跨场记忆汇聚（近 3 天有效场次摘要 + 本场提及/已绑定熟人档案与历史往来/承诺/邮件）；
- 场次深度剖析（流式调用防长场次超时、解除 0 句声纹本人硬阉割、场景自适应结构校验）。
"""
from __future__ import annotations

import difflib
import hashlib
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from . import domains, transcript_clean
from .brain import llm as brain_llm
from .seal import Sealer

log = logging.getLogger("hakoniwa.review_analysis")

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MIN_ANCHOR_SIMILARITY = 0.68
_ANCHOR_PUNCT_RE = re.compile(r"[\s，。！？、…,.!?「」『』\"'“”（）()【】\[\]:：;；·・—\-]+")
_GENERIC_MENTION_WORDS = frozenset({"对方", "朋友", "老师", "同事", "老板", "客户", "同学", "家人", "自己", "本人", "大家", "他们", "我们"})

SPEAKER_TRUST_ANON = "anonymous"
SPEAKER_TRUST_HINT = "suggested"
SPEAKER_TRUST_SESSION = "session"
SPEAKER_TRUST_DURABLE = "durable"
SPEAKER_TRUST_VOICE = "voice"
_CONFIRMED_SPEAKER_TRUST = frozenset({SPEAKER_TRUST_SESSION, SPEAKER_TRUST_DURABLE, SPEAKER_TRUST_VOICE})

SCRIPT_CHAR_BUDGET = 150_000
ANALYSIS_VERSION = 4             # 4：流式剖析 + 跨场连续剧记忆 + 语境推断本人解绑 + 场景自适应（R2-1）
ANALYSIS_MAX_TOKENS = 32_000     # 网关上的模型先思考再写 JSON，思考也算输出额度
ANALYSIS_TIMEOUT_S = 300.0

SCENE_PROFILES: dict[str, str] = {
    "negotiation": "商务博弈",
    "social": "叙旧交流",
    "monologue": "思路独白",
    "casual_info": "日常沟通",
}

_GENERIC_DELTA_SUMMARIES = frozenset({
    "待深度参谋剖析",
    "环境碎片段，不计有效信息增量。",
    "已拆出可核验的事实与待跟进事项。",
})


def resolve_session_title_and_summary(
    *,
    session_kind: str,
    existing_title: str = "",
    title_manual: bool = False,
    analysis_obj: dict[str, Any] | None = None,
    clean_obj: dict[str, Any] | None = None,
    fallback_title: str = "",
    start_clock: str = "",
) -> tuple[str, str]:
    """R2-3 标题与摘要单一真源。

    标题优先级：用户手动改名 > LLM 剖析标题 > V3 精洗标题 > 地点/人物兜底；
    摘要优先级：LLM 剖析首条结论/delta > V3 精洗摘要 > 空串（绝不拿程序初筛原话充结论）。
    """
    an = analysis_obj if isinstance(analysis_obj, dict) else {}
    cl = clean_obj if isinstance(clean_obj, dict) else {}
    is_llm_an = an.get("source") == "llm_verified"
    is_llm_cl = cl.get("source") == "llm_clean"
    ex = (existing_title or "").strip()[:80]
    fb = (fallback_title or "").strip()[:80] or (f"{start_clock} 环境碎片段" if session_kind == "noise" and start_clock else "对话记录")

    if title_manual and ex:
        title = ex
    elif is_llm_an and (str(an.get("title") or "").strip() or ex):
        title = str(an.get("title") or "").strip()[:80] or ex
    elif session_kind == "noise":
        title = f"{start_clock} 环境碎片段" if start_clock else (ex or fb)
    elif is_llm_cl:
        derived = transcript_clean.derive_clean_title(cl)
        title = derived[:80] if derived else (ex or fb)
    else:
        title = fb or ex or "对话记录"

    summary = ""
    if is_llm_an:
        concs = an.get("conclusions") or []
        if concs and isinstance(concs[0], dict) and str(concs[0].get("text") or "").strip():
            summary = str(concs[0]["text"]).strip()[:200]
        else:
            fd = an.get("four_dimensions") if isinstance(an.get("four_dimensions"), dict) else {}
            ia = fd.get("info_analysis") if isinstance(fd.get("info_analysis"), dict) else {}
            d_sum = str((ia.get("delta") or {}).get("summary") or "").strip() if isinstance(ia.get("delta"), dict) else ""
            if d_sum and d_sum not in _GENERIC_DELTA_SUMMARIES:
                summary = d_sum[:200]
    if not summary and is_llm_cl:
        dlg_sum = str((cl.get("dialogue") or {}).get("summary") or "").strip() if isinstance(cl.get("dialogue"), dict) else ""
        brief_sum = str((cl.get("brief") or {}).get("summary") or "").strip() if isinstance(cl.get("brief"), dict) else ""
        usable_sum = str(cl.get("usable_summary") or "").strip()
        cand = dlg_sum or brief_sum or usable_sum
        if cand and not cand.startswith("其中 ") and "听声音不是人在说话" not in cand:
            summary = transcript_clean.own_voice(cand)[:200]
    return title, summary


def _safe_open(sealer: Sealer, val: str | None) -> str:
    if not val:
        return ""
    try:
        return sealer.open(val) or ""
    except Exception:  # noqa: BLE001
        return ""


def _clean_mentor_text(raw: str) -> str:
    return re.sub(r"\n{3,}", "\n\n", (raw or "").strip()).strip()


def _speaker_confirmed(turn: dict[str, Any]) -> bool:
    if turn.get("is_self"):
        return True
    return str(turn.get("trust") or "") in _CONFIRMED_SPEAKER_TRUST and bool(turn.get("person_id"))


def _norm_anchor_text(s: str) -> str:
    """原话锚点归一化：去除空白与句读标点，只比对实质文字序列。"""
    return _ANCHOR_PUNCT_RE.sub("", (s or "").lower())


def _extract_verbatim_span(raw_text: str, nq: str) -> str | None:
    """若归一化引文 nq 逐字出现在 raw_text 中，反查并返回原话里的精确片段。"""
    if not raw_text or not nq:
        return None
    norm_chars: list[str] = []
    orig_indices: list[int] = []
    for i, ch in enumerate(raw_text):
        if _ANCHOR_PUNCT_RE.match(ch):
            continue
        norm_chars.append(ch.lower())
        orig_indices.append(i)
    norm_str = "".join(norm_chars)
    pos = norm_str.find(nq)
    if pos < 0:
        return None
    start_i = orig_indices[pos]
    end_i = orig_indices[pos + len(nq) - 1] + 1
    return raw_text[start_i:end_i]


def _best_anchor_similarity(nq: str, nt: str, *, min_similarity: float = MIN_ANCHOR_SIMILARITY) -> float:
    """在归一化台词 nt 上寻找与引文 nq 相似度最高的局部滑窗，返回 [0, 1] 相似度。"""
    if not nq or not nt:
        return 0.0
    if nq in nt:
        return 1.0
    w = len(nq)
    if len(nt) <= w + 4:
        return difflib.SequenceMatcher(None, nq, nt, autojunk=False).ratio()
    step = max(1, w // 6)
    best = max(
        (difflib.SequenceMatcher(None, nq, nt[i : i + w], autojunk=False).ratio() for i in range(0, len(nt) - w + 1, step)),
        default=0.0,
    )
    best = max(best, difflib.SequenceMatcher(None, nq, nt[-w:], autojunk=False).ratio())
    if best >= min_similarity - 0.12 and step > 1 and best < 0.96:
        best = max(best, *(difflib.SequenceMatcher(None, nq, nt[i : i + w], autojunk=False).ratio() for i in range(0, len(nt) - w + 1)))
    return best


def locate_quote_anchor(
    quote: str,
    turns: list[dict[str, Any]],
    full_text: str,
    *,
    min_similarity: float = MIN_ANCHOR_SIMILARITY,
) -> dict[str, Any] | None:
    """用滑窗编辑距离核验 quote_anchor 是否真在剧本里；仅匹配纯台词 t['text']。"""
    del full_text
    q_clean = " ".join((quote or "").split()).strip("「」『』\"'“”")
    nq = _norm_anchor_text(q_clean)
    if len(nq) < 6 or not turns:
        return None

    best_turn_idx = -1
    best_sim = 0.0
    best_verbatim = ""

    for t in turns:
        candidate = t["text"]
        nt = _norm_anchor_text(candidate)
        if not nt:
            continue
        if len(nq) < 8 and len(nt) > 12:
            continue
        span = _extract_verbatim_span(candidate, nq)
        if span is not None:
            return {"valid": True, "similarity": 1.0, "turn_idx": t["idx"], "matched_quote": span[:200]}
        if len(nq) >= 8:
            sim = _best_anchor_similarity(nq, nt, min_similarity=min_similarity)
            if sim > best_sim:
                best_sim = sim
                best_turn_idx = t["idx"]
                best_verbatim = candidate

    if best_sim >= min_similarity and best_turn_idx >= 0:
        return {"valid": True, "similarity": round(best_sim, 3), "turn_idx": best_turn_idx, "matched_quote": best_verbatim[:200]}

    if len(nq) >= 8:
        for idx in range(len(turns) - 1):
            pair_txt = f"{turns[idx]['text']} {turns[idx + 1]['text']}"
            nt = _norm_anchor_text(pair_txt)
            if not nt:
                continue
            span = _extract_verbatim_span(pair_txt, nq)
            if span is not None:
                return {"valid": True, "similarity": 1.0, "turn_idx": turns[idx]["idx"], "matched_quote": span[:200]}
            sim = _best_anchor_similarity(nq, nt, min_similarity=min_similarity)
            if sim > best_sim:
                best_sim = sim
                best_turn_idx = turns[idx]["idx"]
                best_verbatim = pair_txt

        if best_sim >= min_similarity and best_turn_idx >= 0:
            return {"valid": True, "similarity": round(best_sim, 3), "turn_idx": best_turn_idx, "matched_quote": best_verbatim[:200]}

    return None


def reanchor_analysis(analysis_obj: dict[str, Any], turns: list[dict[str, Any]]) -> int:
    """对话行变了以后，按每条存下的原话重新找它现在在第几行。找不到时清空行号保留条目。"""
    lost = 0

    def walk(node: Any) -> None:
        nonlocal lost
        if isinstance(node, dict):
            if "quote_anchor" in node and "turn_idx" in node:
                loc = locate_quote_anchor(str(node.get("quote_anchor") or ""), turns, "")
                if loc is not None:
                    node["turn_idx"] = loc["turn_idx"]
                else:
                    node["turn_idx"] = None
                    lost += 1
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(analysis_obj)
    return lost


# ============================================================================
# 跨场连续剧记忆（R1-3：近 3 天有效场次摘要 + 本场提及/已绑定熟人档案与历史往来）
# ============================================================================


def find_mentioned_person_ids(
    text_blob: str,
    people_by_id: dict[int, dict[str, Any]],
    *,
    limit: int = 10,
) -> list[int]:
    """按人名与别名扫描本场原话与补充背景，自动命中被提及的熟人（不依赖声纹绑定）。"""
    hay = (text_blob or "").strip().lower()
    if not hay or not people_by_id:
        return []
    scored: list[tuple[int, int, int]] = []
    for pid, p in people_by_id.items():
        if p.get("archived"):
            continue
        tokens: list[str] = []
        name = str(p.get("name") or "").strip()
        if len(name) >= 2 and name not in _GENERIC_MENTION_WORDS:
            tokens.append(name)
        for aka in domains.split_aka(str(p.get("aka") or "")):
            a = aka.strip()
            if len(a) >= 2 and a not in _GENERIC_MENTION_WORDS and a not in tokens:
                tokens.append(a)
        hits = 0
        max_len = 0
        for tok in tokens:
            cnt = hay.count(tok.lower())
            if cnt > 0:
                hits += cnt
                max_len = max(max_len, len(tok))
        if hits > 0:
            scored.append((hits, max_len, int(pid)))
    scored.sort(key=lambda x: (-x[0], -x[1], x[2]))
    return [pid for _, _, pid in scored[:limit]]


async def load_counterparty_context(
    conn: asyncpg.Connection,
    sealer: Sealer,
    person_ids: list[int],
    people_by_id: dict[int, dict[str, Any]],
    *,
    can_mail: bool = False,
) -> dict[str, dict[str, Any]]:
    """拉取本场关联或提及人物的过往 interactions、promises 与近期邮件摘要，供跨期前后矛盾核验。"""
    clean_ids = sorted({int(pid) for pid in person_ids if pid and int(pid) in people_by_id})
    if not clean_ids:
        return {}

    catalog: dict[str, dict[str, Any]] = {}

    inter_rows = await conn.fetch(
        """SELECT id, person_id, on_date, kind, summary
           FROM interactions
           WHERE person_id = ANY($1::bigint[])
           ORDER BY on_date DESC, id DESC
           LIMIT 24""",
        clean_ids,
    )
    for ir in inter_rows:
        pid = int(ir["person_id"])
        pname = people_by_id[pid]["name"]
        summary = _safe_open(sealer, ir["summary"]).strip()
        if not summary:
            continue
        ref = f"interaction:{ir['id']}"
        d_str = ir["on_date"].isoformat() if ir["on_date"] else ""
        catalog[ref] = {
            "ref": ref,
            "kind": "interaction",
            "row_id": int(ir["id"]),
            "person_id": pid,
            "person_name": pname,
            "date": d_str,
            "label": f"{d_str} {pname} · {ir['kind'] or '往来'}".strip(),
            "excerpt": summary[:260],
        }

    prom_rows = await conn.fetch(
        """SELECT id, person_id, direction, what, due, done, created_at
           FROM promises
           WHERE person_id = ANY($1::bigint[])
           ORDER BY done ASC, due DESC NULLS LAST, id DESC
           LIMIT 20""",
        clean_ids,
    )
    for pr in prom_rows:
        pid = int(pr["person_id"])
        pname = people_by_id[pid]["name"]
        what = _safe_open(sealer, pr["what"]).strip()
        if not what:
            continue
        ref = f"promise:{pr['id']}"
        d_str = pr["due"].isoformat() if pr["due"] else pr["created_at"].date().isoformat()
        state_word = "已兑现" if pr["done"] else "未兑现"
        catalog[ref] = {
            "ref": ref,
            "kind": "promise",
            "row_id": int(pr["id"]),
            "person_id": pid,
            "person_name": pname,
            "date": d_str,
            "label": f"{pname} · {pr['direction']}（{state_word}）",
            "excerpt": what[:240],
        }

    if can_mail:
        mail_rows = await conn.fetch(
            """SELECT message_id, received_at, sender, summary, action
               FROM mail_info
               ORDER BY received_at DESC
               LIMIT 60"""
        )
        for mr in mail_rows:
            sender = _safe_open(sealer, mr["sender"])
            summary = _safe_open(sealer, mr["summary"])
            if not summary:
                continue
            sender_low = sender.lower()
            for pid in clean_ids:
                p = people_by_id[pid]
                pname = p["name"]
                contact = (p.get("contact") or "").strip().lower()
                email_hit = bool(contact and "@" in contact and contact in sender_low)
                name_hit = bool(pname and len(pname) >= 2 and pname.lower() in sender_low)
                if email_hit or name_hit:
                    ref = f"mail:{mr['message_id']}"
                    d_str = mr["received_at"].date().isoformat() if mr["received_at"] else ""
                    act = _safe_open(sealer, mr["action"])
                    excerpt = f"{summary}" + (f"（待办：{act}）" if act else "")
                    catalog[ref] = {
                        "ref": ref,
                        "kind": "mail",
                        "row_id": str(mr["message_id"]),
                        "person_id": pid,
                        "person_name": pname,
                        "date": d_str,
                        "label": f"{d_str} {pname} 来信",
                        "excerpt": excerpt[:260],
                    }
                    break

    return catalog


async def load_cross_session_context(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    session_id: int,
    on_d: date,
    started_at: datetime | None,
    tz: ZoneInfo,
    turns: list[dict[str, Any]],
    people_by_id: dict[int, dict[str, Any]],
    user_note: str = "",
    clean_obj: dict[str, Any] | None = None,
    can_mail: bool = False,
    lookback_days: int = 3,
) -> dict[str, Any]:
    """R1-3：汇聚跨场连续剧记忆（供清洗与剖析共用）：
    1) 近 3 天有效场次的标题与核心结论/概览摘要；
    2) 本场已绑定 + 对话/背景中按人名/别名自动命中的熟人档案、近期往来与未结承诺。
    """
    since_d = on_d - timedelta(days=max(1, lookback_days))
    recent_rows = await conn.fetch(
        """SELECT id, on_date, started_at, title, place_label, clean_sealed, analysis_sealed
           FROM recording_sessions
           WHERE on_date >= $1 AND on_date <= $2
             AND id <> $3
             AND session_kind <> 'noise'
           ORDER BY started_at DESC, id DESC
           LIMIT 12""",
        since_d,
        on_d,
        int(session_id or 0),
    )
    recent_sessions: list[dict[str, str]] = []
    for r in recent_rows:
        r_st = r["started_at"]
        if started_at is not None and isinstance(r_st, datetime) and r_st > started_at + timedelta(minutes=5):
            continue
        title = _safe_open(sealer, r["title"]).strip()
        place = _safe_open(sealer, r["place_label"]).strip()
        summary_bits: list[str] = []
        if r["analysis_sealed"]:
            try:
                a_obj = json.loads(_safe_open(sealer, r["analysis_sealed"]) or "{}")
            except ValueError:
                a_obj = {}
            if isinstance(a_obj, dict) and a_obj.get("source") == "llm_verified":
                for c in (a_obj.get("conclusions") or [])[:2]:
                    txt = str((c or {}).get("text") or "").strip()
                    if txt:
                        summary_bits.append(txt[:110])
                if not summary_bits:
                    d_sum = str((((a_obj.get("four_dimensions") or {}).get("info_analysis") or {}).get("delta") or {}).get("summary") or "").strip()
                    if d_sum:
                        summary_bits.append(d_sum[:140])
        if not summary_bits and r["clean_sealed"]:
            try:
                c_obj = json.loads(_safe_open(sealer, r["clean_sealed"]) or "{}")
            except ValueError:
                c_obj = {}
            if isinstance(c_obj, dict):
                dlg_s = str((c_obj.get("dialogue") or {}).get("summary") or (c_obj.get("brief") or {}).get("summary") or c_obj.get("usable_summary") or "").strip()
                if dlg_s:
                    summary_bits.append(dlg_s[:140])
        if not title and not summary_bits:
            continue
        t_lbl = r_st.astimezone(tz).strftime("%m-%d %H:%M") if isinstance(r_st, datetime) else str(r["on_date"])
        recent_sessions.append({
            "time": t_lbl,
            "title": title or "对话记录",
            "place": place,
            "summary": "；".join(summary_bits)[:220],
        })
        if len(recent_sessions) >= 8:
            break

    # 扫描本场原文、已清洗摘要与补充背景中的熟人姓名/别名
    scan_parts = [user_note or ""]
    if isinstance(clean_obj, dict):
        dlg = clean_obj.get("dialogue") if isinstance(clean_obj.get("dialogue"), dict) else {}
        if dlg.get("summary"):
            scan_parts.append(str(dlg["summary"]))
        for p in dlg.get("participants") or []:
            if isinstance(p, dict) and p.get("label"):
                scan_parts.append(str(p["label"]))
    for t in turns:
        if not transcript_clean.is_hard_nonspeech(t):
            scan_parts.append(str(t.get("speaker_label") or ""))
            scan_parts.append(str(t.get("text") or ""))
    blob = "\n".join(scan_parts)

    bound_pids = [int(t["person_id"]) for t in turns if t.get("person_id")]
    mentioned_pids = find_mentioned_person_ids(blob, people_by_id, limit=10)
    merged_pids = list(dict.fromkeys([*bound_pids, *mentioned_pids]))[:12]

    history_catalog = await load_counterparty_context(
        conn, sealer, merged_pids, people_by_id, can_mail=can_mail,
    )

    # 拼装轻量上下文文本块（同时喂给 V3 精洗与深度剖析）
    sections_txt: list[str] = []
    if recent_sessions:
        lines = [
            f"- {rs['time']}《{rs['title']}》"
            + (f"（{rs['place']}）" if rs["place"] else "")
            + (f"：{rs['summary']}" if rs["summary"] else "")
            for rs in recent_sessions
        ]
        sections_txt.append("【近 3 天相关场次记忆】\n" + "\n".join(lines))

    profile_lines: list[str] = []
    for pid in merged_pids:
        p = people_by_id.get(pid)
        if not p or p.get("archived"):
            continue
        aka_s = f"（别名：{p['aka']}）" if p.get("aka") else ""
        rel_s = f" · {p['relation']}" if p.get("relation") else ""
        note_s = f"：{p['note'].strip()[:140]}" if (p.get("note") or "").strip() else ""
        profile_lines.append(f"- {p['name']}{aka_s}{rel_s}{note_s}")
    if profile_lines:
        sections_txt.append("【本场参与或提及的熟人档案】\n" + "\n".join(profile_lines))

    clean_hist_lines = [
        f"- {h['label']}：{h['excerpt'][:120]}"
        for h in list(history_catalog.values())[:8]
    ]
    clean_block_parts = list(sections_txt)
    if clean_hist_lines:
        clean_block_parts.append("【近期往来与未结承诺线索（供纠错人名/业务词）】\n" + "\n".join(clean_hist_lines))

    return {
        "recent_sessions": recent_sessions,
        "person_ids": merged_pids,
        "history_catalog": history_catalog,
        "clean_context_block": "\n\n".join(clean_block_parts)[:2400],
        "analysis_context_block": "\n\n".join(sections_txt)[:2200],
    }


# ============================================================================
# 确定性占位、可信过滤与原话锚定校验
# ============================================================================


def _item_key(prefix: str, text: str, idx: int = 0) -> str:
    h = hashlib.sha1(f"{prefix}|{idx}|{text}".encode("utf-8")).hexdigest()[:10]
    return f"{prefix}:{h}"


class _QuoteKeys:
    """模型剖析出的条目的幂等键：类别 + 对上的那句原话（同一句原话下的第几条）。"""

    def __init__(self) -> None:
        self._seen: dict[str, int] = {}

    def key(self, prefix: str, quote: str) -> str:
        base = f"{prefix}|{_norm_anchor_text(quote)}"
        n = self._seen.get(base, 0)
        self._seen[base] = n + 1
        return _item_key(prefix, base, n)


def _build_deterministic_session_analysis(
    *,
    session_kind: str,
    turns: list[dict[str, Any]],
    full_text: str,
    ja_ratio: float,
    lang_hint: str,
    on_d: date,
    history_catalog: dict[str, dict[str, Any]],
    fanear_bodies: list[str] = (),
) -> dict[str, Any]:
    """未跑大模型剖析时的客观待剖析占位：只保留用户手动标记的原话书签与已确认人物。"""
    del full_text, fanear_bodies
    turns = [t for t in turns if not transcript_clean.is_hard_nonspeech(t)]
    if session_kind == "noise" or not turns:
        return {
            "source": "deterministic",
            "conclusions": [],
            "four_dimensions": {
                "my_expression": {"conclusion_first": None, "hedging_and_fillers": [], "ja_corrections": []},
                "my_gaps": {"items": []},
                "counterparty_gaps": {"items": []},
                "info_analysis": {"facts": [], "verify": [], "subtext": [], "delta": {"score": "zero", "summary": "环境碎片段，不计有效信息增量。"}},
            },
            "promises": [],
            "people_increments": [],
        }

    flagged_turns = sorted([t for t in turns if t.get("flagged")], key=lambda x: x["idx"])[:3]
    conclusions = [
        {"text": t["text"][:140], "quote_anchor": t["text"], "turn_idx": t["idx"]}
        for t in flagged_turns
    ]

    people_increments: list[dict[str, Any]] = []
    seen_speakers: set[str] = set()
    for t in turns:
        if t.get("is_self") or not _speaker_confirmed(t) or t["speaker_label"] == "原声记录":
            continue
        spk = t["speaker_label"]
        if spk in seen_speakers:
            continue
        seen_speakers.add(spk)
        people_increments.append({
            "item_key": _item_key("inter", f"{spk}:{on_d.isoformat()}", t["idx"]),
            "person_id": t.get("person_id"),
            "person_name": spk,
            "kind": "见面",
            "summary": f"与{spk}对话：{t['text'][:100]}",
            "note_append": "",
            "quote_anchor": t["text"],
            "turn_idx": t["idx"],
        })

    return {
        "source": "deterministic",
        "ja_active": bool(ja_ratio >= 0.25 or lang_hint == "ja"),
        "conclusions": conclusions,
        "four_dimensions": {
            "my_expression": {"conclusion_first": None, "hedging_and_fillers": [], "ja_corrections": []},
            "my_gaps": {"items": []},
            "counterparty_gaps": {"items": []},
            "info_analysis": {
                "facts": [],
                "verify": [],
                "subtext": [],
                "delta": {"score": "high" if flagged_turns else "low", "summary": "待深度参谋剖析"},
            },
        },
        "promises": [],
        "people_increments": people_increments,
        "history_refs_checked": len(history_catalog),
    }


def trusted_analysis(analysis_obj: Any) -> dict[str, Any]:
    """读出库里的剖析时，去掉程序初筛猜出来、不该给人一键入库的东西。"""
    if not isinstance(analysis_obj, dict):
        return {}
    if analysis_obj.get("source") == "llm_verified":
        return analysis_obj
    out = dict(analysis_obj)
    out["promises"] = []
    out["people_increments"] = [
        p for p in (out.get("people_increments") or []) if isinstance(p, dict) and p.get("person_id")
    ]
    return out


def _sanitize_analysis_for_scope(analysis_obj: dict[str, Any], *, can_mail: bool) -> dict[str, Any]:
    """权限隔离：当调用方不具备 mail 作用域时，隐藏从 mail_info 命中的跨期邮件历史正文与编号。"""
    if can_mail or not isinstance(analysis_obj, dict):
        return analysis_obj
    fd = analysis_obj.get("four_dimensions")
    if not isinstance(fd, dict):
        return analysis_obj
    cg = fd.get("counterparty_gaps")
    if not isinstance(cg, dict) or not isinstance(cg.get("items"), list):
        return analysis_obj
    out = dict(analysis_obj)
    new_fd = dict(fd)
    new_cg = dict(cg)
    cleaned_items: list[dict[str, Any]] = []
    for item in cg["items"]:
        if isinstance(item, dict) and str(item.get("history_ref") or "").startswith("mail:"):
            cleaned_items.append({
                **item,
                "history_ref": "",
                "history_label": "",
                "history_excerpt": "",
            })
        else:
            cleaned_items.append(item)
    new_cg["items"] = cleaned_items
    new_fd["counterparty_gaps"] = new_cg
    out["four_dimensions"] = new_fd
    return out


def _clean_self_speaker(
    raw: Any,
    turns: list[dict[str, Any]],
    *,
    clean_obj: dict[str, Any] | None = None,
) -> str:
    lbl = str(raw or "").strip()
    if not lbl or any(t.get("is_self") for t in turns):
        return ""
    labels = {str(t.get("speaker_label") or "") for t in turns if t.get("has_explicit_speaker")}
    if lbl in labels:
        return lbl
    # R1-2：若 V3 精洗对话已用角色名（如「我」）分出本人线，也接受对话中的说话人名
    if transcript_clean.dialogue_ready(clean_obj):
        dlg = (clean_obj or {}).get("dialogue") or {}
        dlg_labels = {str(p.get("label") or "").strip() for p in (dlg.get("participants") or []) if isinstance(p, dict)}
        for sec in dlg.get("sections") or []:
            for e in (sec.get("entries") or []) if isinstance(sec, dict) else []:
                if isinstance(e, dict) and e.get("speaker"):
                    dlg_labels.add(str(e["speaker"]).strip())
        if lbl in dlg_labels:
            return lbl
    return ""


def validate_and_anchor_analysis(
    raw: dict[str, Any],
    *,
    turns: list[dict[str, Any]],
    full_text: str,
    session_kind: str,
    ja_active: bool,
    history_catalog: dict[str, dict[str, Any]],
    people_by_id: dict[int, dict[str, Any]] | None = None,
    clean_obj: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """对模型返回的 JSON 执行原话锚定：优先按原生 turn_idx 精准回锚原文，兼容仅给 quote_anchor；
    R1-2：当 V3 精洗已按语境分出本人发言线或模型识别 self_speaker 时正常放行自我复盘并标 self_inferred；
    R2-1：支持 scene_profile 场景自适应（negotiation/social/monologue/casual_info）及独白脉络/待决问题锚定。"""
    dropped_anchors = 0
    keys = _QuoteKeys()
    dialogue_self_idxs, dialogue_other_idxs = transcript_clean.dialogue_self_turn_indices(clean_obj)
    inferred_self = _clean_self_speaker(raw.get("self_speaker"), turns, clean_obj=clean_obj)
    has_confirmed_self = any(bool(t.get("is_self")) for t in turns)

    def _is_self_turn(t_obj: dict[str, Any]) -> bool:
        idx_i = int(t_obj.get("idx", -1))
        return (
            bool(t_obj.get("is_self"))
            or idx_i in dialogue_self_idxs
            or (bool(inferred_self) and str(t_obj.get("speaker_label") or "") == inferred_self)
        )

    def _is_other_turn(t_obj: dict[str, Any]) -> bool:
        idx_i = int(t_obj.get("idx", -1))
        return (not _is_self_turn(t_obj)) or (idx_i in dialogue_other_idxs)

    has_self = has_confirmed_self or bool(dialogue_self_idxs) or bool(inferred_self)
    self_inferred = (not has_confirmed_self) and bool(dialogue_self_idxs or inferred_self)
    has_other = any(_is_other_turn(t) for t in turns)
    has_polarized_speakers = has_self and has_other
    turns_by_idx = {int(t["idx"]): t for t in turns}

    raw_profile = str(raw.get("scene_profile") or "").strip().lower()
    if raw_profile in SCENE_PROFILES:
        scene_profile = raw_profile
    elif session_kind == "monologue" or not has_other:
        scene_profile = "monologue"
    elif session_kind == "casual":
        scene_profile = "casual_info"
    else:
        scene_profile = "negotiation"
    scene_label = str(raw.get("scene_label") or "").strip()[:16] or SCENE_PROFILES[scene_profile]

    def _clean_pid(raw_pid: Any, fallback_pid: Any = None) -> int | None:
        for cand in (raw_pid, fallback_pid):
            if isinstance(cand, int) and not isinstance(cand, bool) and cand > 0:
                if people_by_id is None or cand in people_by_id:
                    return cand
        return None

    def _role_mismatch(t_obj: dict[str, Any], expect_self: bool | None) -> bool:
        if expect_self is True:
            # 仅当明确已绑定他人档案且不在混说本人集合中时才拦截
            return bool(t_obj.get("person_id")) and not _is_self_turn(t_obj)
        if expect_self is False:
            idx_i = int(t_obj.get("idx", -1))
            return has_polarized_speakers and _is_self_turn(t_obj) and idx_i not in dialogue_other_idxs
        return False

    def _anchor(item: Any, *, expect_self: bool | None = None) -> dict[str, Any] | None:
        nonlocal dropped_anchors
        if not isinstance(item, dict):
            return None
        q = str(item.get("quote_anchor") or "").strip()
        raw_tidx = item.get("turn_idx")
        if isinstance(raw_tidx, int) and not isinstance(raw_tidx, bool) and raw_tidx in turns_by_idx:
            t_obj = turns_by_idx[raw_tidx]
            raw_txt = str(t_obj.get("text") or "")
            nq = _norm_anchor_text(q)
            verbatim = _extract_verbatim_span(raw_txt, nq) if nq else None
            # 若模型写偏了 turn_idx（例如插了新行或错位 1 行），但 quote_anchor 在别的真实行里精准命中，自动纠偏到真正那一行
            if verbatim is None and len(nq) >= 6:
                nt = _norm_anchor_text(raw_txt)
                if _best_anchor_similarity(nq, nt, min_similarity=0.5) < 0.5:
                    better = locate_quote_anchor(q, turns, full_text)
                    if better is not None:
                        bt = turns_by_idx.get(better["turn_idx"], {})
                        if not _role_mismatch(bt, expect_self):
                            return better
            if _role_mismatch(t_obj, expect_self):
                dropped_anchors += 1
                return None
            return {
                "valid": True,
                "similarity": 1.0,
                "turn_idx": raw_tidx,
                "matched_quote": (verbatim or raw_txt or q)[:200],
            }
        if not q:
            dropped_anchors += 1
            return None
        loc = locate_quote_anchor(q, turns, full_text)
        if loc is None:
            loc = locate_quote_anchor(q, turns, full_text, min_similarity=0.5)
        if loc is None:
            dropped_anchors += 1
            return None
        if expect_self is not None:
            t_obj = turns_by_idx.get(loc["turn_idx"], {})
            if _role_mismatch(t_obj, expect_self):
                dropped_anchors += 1
                return None
        return loc

    # 1. 核心结论
    conclusions: list[dict[str, Any]] = []
    for c in (raw.get("conclusions") or [])[:12]:
        loc = _anchor(c)
        txt = str(c.get("text") or "").strip() if isinstance(c, dict) else ""
        if not loc or not txt:
            continue
        conclusions.append({
            "text": txt[:400],
            "quote_anchor": loc["matched_quote"],
            "turn_idx": loc["turn_idx"],
            "similarity": loc["similarity"],
        })

    fd = raw.get("four_dimensions") if isinstance(raw.get("four_dimensions"), dict) else {}

    # 2. 维度一：我的表达能力 + 日语订正
    expr_raw = fd.get("my_expression") if isinstance(fd.get("my_expression"), dict) else {}
    cf_out = None
    cf_raw = expr_raw.get("conclusion_first")
    if isinstance(cf_raw, dict) and str(cf_raw.get("verdict") or "").strip():
        loc = _anchor(cf_raw, expect_self=True)
        if loc:
            cf_out = {
                "verdict": str(cf_raw.get("verdict") or "").strip()[:400],
                "opening_rewrite": str(cf_raw.get("opening_rewrite") or "").strip()[:400],
                "quote_anchor": loc["matched_quote"],
                "turn_idx": loc["turn_idx"],
            }

    hedging_out: list[dict[str, Any]] = []
    for h in (expr_raw.get("hedging_and_fillers") or [])[:12]:
        loc = _anchor(h, expect_self=True)
        issue = str(h.get("issue") or "").strip() if isinstance(h, dict) else ""
        if not loc or not issue:
            continue
        hedging_out.append({
            "issue": issue[:300],
            "better": str(h.get("better") or "").strip()[:300],
            "quote_anchor": loc["matched_quote"],
            "turn_idx": loc["turn_idx"],
        })

    ja_out: list[dict[str, Any]] = []
    for jc in (expr_raw.get("ja_corrections") or [])[:12]:
        loc = _anchor(jc, expect_self=True)
        if not loc or not isinstance(jc, dict):
            continue
        hint = str(jc.get("hint") or "").strip()
        natural_ja = str(jc.get("natural_ja") or "").strip()
        if not hint or not natural_ja:
            continue
        orig = loc["matched_quote"]
        ja_out.append({
            "item_key": keys.key("ja_expr", loc["matched_quote"]),
            "original": orig[:240],
            "hint": hint[:240],
            "natural_ja": natural_ja[:300],
            "why": str(jc.get("why") or "").strip()[:300],
            "quote_anchor": orig,
            "turn_idx": loc["turn_idx"],
        })

    # 3. 维度二：我的漏洞
    my_gaps_out: list[dict[str, Any]] = []
    mg_raw = fd.get("my_gaps") if isinstance(fd.get("my_gaps"), dict) else {}
    raw_gap_list = mg_raw.get("items") if isinstance(mg_raw.get("items"), list) else (fd.get("my_gaps") if isinstance(fd.get("my_gaps"), list) else [])
    for g in (raw_gap_list or [])[:12]:
        loc = _anchor(g, expect_self=True)
        point = str(g.get("point") or "").strip() if isinstance(g, dict) else ""
        if not loc or not point:
            continue
        cat = str(g.get("category") or "逻辑与应对").strip()[:24]
        followup = str(g.get("followup_draft") or g.get("remedy") or "").strip()[:360]
        my_gaps_out.append({
            "item_key": keys.key("my_gap", loc["matched_quote"]),
            "category": cat,
            "point": point[:400],
            "remedy": str(g.get("remedy") or "").strip()[:360],
            "followup_draft": followup,
            "quote_anchor": loc["matched_quote"],
            "turn_idx": loc["turn_idx"],
        })

    # 4. 维度三：对方的漏洞
    cp_gaps_out: list[dict[str, Any]] = []
    if has_other and scene_profile != "monologue":
        cg_raw = fd.get("counterparty_gaps") if isinstance(fd.get("counterparty_gaps"), dict) else {}
        raw_cp_list = cg_raw.get("items") if isinstance(cg_raw.get("items"), list) else (fd.get("counterparty_gaps") if isinstance(fd.get("counterparty_gaps"), list) else [])
        for g in (raw_cp_list or [])[:12]:
            loc = _anchor(g, expect_self=False)
            point = str(g.get("point") or "").strip() if isinstance(g, dict) else ""
            if not loc or not point:
                continue
            href = str(g.get("history_ref") or "").strip()
            hist = history_catalog.get(href) if href else None
            turn_obj = turns_by_idx.get(loc["turn_idx"], {})
            pid = _clean_pid(hist["person_id"] if hist else None, turn_obj.get("person_id"))
            spk = str(g.get("speaker") or turn_obj.get("speaker_label") or "对方").strip()[:30]
            cat = str(g.get("category") or ("跨期前后矛盾" if hist else "回避与假设")).strip()[:24]
            cp_gaps_out.append({
                "item_key": keys.key("cp_gap", loc["matched_quote"]),
                "category": cat,
                "speaker": spk,
                "person_id": pid,
                "point": point[:400],
                "quote_anchor": loc["matched_quote"],
                "turn_idx": loc["turn_idx"],
                "history_ref": hist["ref"] if hist else "",
                "history_label": hist["label"] if hist else "",
                "history_excerpt": hist["excerpt"] if hist else "",
            })

    # 5. 维度四：对信息的分析
    ia_raw = fd.get("info_analysis") if isinstance(fd.get("info_analysis"), dict) else {}
    facts_out: list[dict[str, Any]] = []
    for f in (ia_raw.get("facts") or [])[:12]:
        loc = _anchor(f)
        txt = str(f.get("text") or "").strip() if isinstance(f, dict) else ""
        if not loc or not txt:
            continue
        dom = str(f.get("domain") or "综合").strip()
        if dom not in ("目标", "人", "经历", "健康", "钱", "综合"):
            dom = "综合"
        facts_out.append({
            "item_key": keys.key("fact", loc["matched_quote"]),
            "text": txt[:360],
            "domain": dom,
            "quote_anchor": loc["matched_quote"],
            "turn_idx": loc["turn_idx"],
        })

    verify_out: list[dict[str, Any]] = []
    for v in (ia_raw.get("verify") or [])[:12]:
        loc = _anchor(v)
        txt = str(v.get("text") or "").strip() if isinstance(v, dict) else ""
        if not loc or not txt:
            continue
        verify_out.append({
            "item_key": keys.key("verify", loc["matched_quote"]),
            "text": txt[:360],
            "quote_anchor": loc["matched_quote"],
            "turn_idx": loc["turn_idx"],
        })

    subtext_out: list[dict[str, Any]] = []
    for s in (ia_raw.get("subtext") or [])[:12]:
        loc = _anchor(s)
        txt = str(s.get("text") or "").strip() if isinstance(s, dict) else ""
        if not loc or not txt:
            continue
        subtext_out.append({
            "text": txt[:360],
            "quote_anchor": loc["matched_quote"],
            "turn_idx": loc["turn_idx"],
        })

    delta_raw = ia_raw.get("delta") if isinstance(ia_raw.get("delta"), dict) else {}
    d_score = str(delta_raw.get("score") or "low").strip().lower()
    if d_score not in ("high", "low", "zero"):
        d_score = "low"
    d_summary = _clean_mentor_text(str(delta_raw.get("summary") or ""))[:400]
    if not d_summary:
        d_summary = "本场沟通未改变核心判断，有效信息增量偏低。" if d_score == "zero" else "已拆出可核验的事实与待跟进事项。"

    # 6. 双向承诺与人物增量
    promises_out: list[dict[str, Any]] = []
    for p in (raw.get("promises") or [])[:12]:
        loc = _anchor(p)
        what = str(p.get("what") or "").strip() if isinstance(p, dict) else ""
        if not loc or not what:
            continue
        direction = str(p.get("direction") or "我答应的").strip()
        if direction not in ("我答应的", "对方答应的"):
            direction = "我答应的"
        due_raw = str(p.get("due") or "").strip()
        due_clean = due_raw if DATE_RE.match(due_raw) else ""
        turn_obj = turns_by_idx.get(loc["turn_idx"], {})
        pid = _clean_pid(p.get("person_id"), turn_obj.get("person_id"))
        promises_out.append({
            "item_key": keys.key("promise", loc["matched_quote"]),
            "direction": direction,
            "what": what[:360],
            "due": due_clean,
            "person_id": pid,
            "speaker": str(p.get("speaker") or turn_obj.get("speaker_label") or "").strip()[:30],
            "quote_anchor": loc["matched_quote"],
            "turn_idx": loc["turn_idx"],
        })

    people_out: list[dict[str, Any]] = []
    for pi in (raw.get("people_increments") or [])[:12]:
        loc = _anchor(pi)
        summary = str(pi.get("summary") or "").strip() if isinstance(pi, dict) else ""
        if not loc or not summary:
            continue
        turn_obj = turns_by_idx.get(loc["turn_idx"], {})
        pid = _clean_pid(pi.get("person_id"), turn_obj.get("person_id"))
        pname = str(pi.get("person_name") or turn_obj.get("speaker_label") or "").strip()[:40]
        kind = str(pi.get("kind") or "见面").strip()
        if kind not in ("见面", "聊天", "电话", "消息", "帮忙", "礼物", "其他"):
            kind = "见面"
        people_out.append({
            "item_key": keys.key("person_inc", loc["matched_quote"]),
            "person_id": pid,
            "person_name": pname,
            "kind": kind,
            "summary": summary[:360],
            "note_append": str(pi.get("note_append") or "").strip()[:360],
            "quote_anchor": loc["matched_quote"],
            "turn_idx": loc["turn_idx"],
        })

    # 7. R2-1 独白脉络与待决问题（monologue 场景核心产出，其余场景如模型确有提炼也照常锚定保留）
    outline_out: list[dict[str, Any]] = []
    for item in (raw.get("monologue_outline") or [])[:10]:
        loc = _anchor(item)
        if not loc or not isinstance(item, dict):
            continue
        topic = str(item.get("topic") or "").strip()[:120]
        raw_pts = item.get("points")
        pts = [str(x).strip()[:200] for x in (raw_pts if isinstance(raw_pts, list) else []) if str(x).strip()][:6]
        if not topic and not pts:
            continue
        outline_out.append({
            "topic": topic or pts[0][:40],
            "points": pts,
            "quote_anchor": loc["matched_quote"],
            "turn_idx": loc["turn_idx"],
        })

    open_q_out: list[dict[str, Any]] = []
    for q_it in (raw.get("open_questions") or [])[:10]:
        loc = _anchor(q_it)
        if not loc or not isinstance(q_it, dict):
            continue
        q_txt = str(q_it.get("question") or "").strip()[:240]
        if not q_txt:
            continue
        open_q_out.append({
            "question": q_txt,
            "why": str(q_it.get("why") or "").strip()[:240],
            "quote_anchor": loc["matched_quote"],
            "turn_idx": loc["turn_idx"],
        })

    return {
        "source": "llm_verified",
        "scene_profile": scene_profile,
        "scene_label": scene_label,
        "ja_active": ja_active,
        "self_unidentified": not has_self,
        "self_inferred": self_inferred,
        "dropped_hallucinated_anchors": dropped_anchors,
        "history_refs_checked": len(history_catalog),
        "conclusions": conclusions,
        "monologue_outline": outline_out,
        "open_questions": open_q_out,
        "four_dimensions": {
            "my_expression": {
                "conclusion_first": cf_out,
                "hedging_and_fillers": hedging_out,
                "ja_corrections": ja_out,
            },
            "my_gaps": {"items": my_gaps_out},
            "counterparty_gaps": {"items": cp_gaps_out},
            "info_analysis": {
                "facts": facts_out,
                "verify": verify_out,
                "subtext": subtext_out,
                "delta": {"score": d_score, "summary": d_summary},
            },
        },
        "promises": promises_out,
        "people_increments": people_out,
        "self_speaker": inferred_self,
    }


async def _call_session_llm_analysis(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    turns: list[dict[str, Any]],
    session_kind: str,
    ja_active: bool,
    on_d: date,
    history_catalog: dict[str, dict[str, Any]],
    fixes: list[dict[str, str]] | None = None,
    clean_obj: dict[str, Any] | None = None,
    cross_context_block: str = "",
    user_note: str = "",
    llm_transport: Any = None,
) -> tuple[dict[str, Any] | None, str]:
    """调用箱庭模型网关生成深度参谋 JSON（R1-2 流式防长场次网关断线 + R1-3 跨场连续剧记忆）。"""
    cfg = await brain_llm.load_config(conn, sealer)
    if not cfg.ready:
        return None, "模型网关尚未启用，当前展示原话确定性初筛"
    known_rows = await conn.fetch("SELECT name, aka FROM people WHERE NOT archived ORDER BY id DESC LIMIT 200")
    known_people_block = "、".join(
        f"{r['name']}（{r['aka']}）" if (r["aka"] or "").strip() else str(r["name"]) for r in known_rows
    ) or "（还没有）"

    if sum(len(t["text"]) for t in turns) <= SCRIPT_CHAR_BUDGET:
        sampled_turns = turns
    else:
        mid = len(turns) // 2
        picked_indices = sorted(
            {t["idx"] for t in turns[:75]}
            | {t["idx"] for t in turns[max(75, mid - 30) : min(len(turns), mid + 30)]}
            | {t["idx"] for t in turns[-55:]}
            | {t["idx"] for t in turns if t.get("flagged")}
        )[:190]
        by_idx = {t["idx"]: t for t in turns}
        sampled_turns = [by_idx[i] for i in picked_indices if i in by_idx]

    sampled_turns = [t for t in sampled_turns if not transcript_clean.is_hard_nonspeech(t)]
    dialogue_lines = transcript_clean.script_lines_from_dialogue(clean_obj, sampled_turns)
    if dialogue_lines:
        script_lines = dialogue_lines
    elif any("clean_scene" in t for t in sampled_turns):
        script_lines = transcript_clean.script_lines_for_analysis(sampled_turns)
    else:
        script_lines = [
            f"[{t['idx']}] ({t['time_label']}) {t['speaker_label']}"
            f"{' [本人]' if t['is_self'] else ''}"
            f"{' [声纹提示:疑似非人声]' if t.get('voice_kind') == 'nonspeech' else ''}"
            f"{' [★重点标记]' if t['flagged'] else ''}：{t['text']}"
            for t in sampled_turns
        ]
    hist_lines = [
        f"- [{h['ref']}] {h['label']}：{h['excerpt']}"
        for h in list(history_catalog.values())[:24]
    ]
    hist_block = "\n".join(hist_lines) if hist_lines else "（暂无已绑定或提及人物的过往记录）"
    fix_block = "；".join(f"{f['heard']} → {f['should']}" for f in (fixes or []) if f.get("heard") and f.get("should"))

    system_prompt = (
        "你是用户的私人博弈与表达参谋（清醒导师模式）。零客套、零安慰鸡汤、严禁编造凑数。\n"
        "铁律：\n"
        "1. 【场景自适应（先判场景，再选重点）】先判断本场真实对话性质，在 `scene_profile` 中选择最贴切的一类：\n"
        "   - `negotiation`（商务博弈 / 合作面谈 / 研究室汇报 / 重要交涉）：完整运用四维视角（我的表达与结论先行、我的漏洞、对方漏洞与跨期矛盾、情报分析、约定与人物增量）。\n"
        "   - `social`（朋友聚餐 / 叙旧交流 / 行业八卦与人脉信息交换）：重点提炼 `conclusions`、`info_analysis`（硬事实/待核实/弦外之音/增量）、`people_increments`、`promises` 与必要时的 `my_gaps`；"
        "不要对朋友闲聊强行说教「结论不前置/口头禅」（`conclusion_first` 设 `null`，无硬伤时 `hedging_and_fillers` 与 `counterparty_gaps` 均返回 `[]`）。\n"
        "   - `monologue`（个人独白 / 语音记事 / 自言自语理思路）：重点产出 `monologue_outline`（思路脉络树）与 `open_questions`（待决问题/待验证假设），辅以 `my_gaps`（逻辑盲区）与 `promises`（自己立的待办）；"
        "`counterparty_gaps` 留空 `[]`，`conclusion_first` 设 `null`。\n"
        "   - `casual_info`（短事务沟通 / 日常问询）：精简提炼 `conclusions`、`promises` 与 `info_analysis`，无硬伤维度一律返回 `[]` 或 `null`。\n"
        "2. 你输出的每一条结论、思路脉络、待决问题、表达点评、日语订正、漏洞、情报与承诺，都必须带 `turn_idx`（对应下方剧本行首 `[idx]` 的整数行号）与 `quote_anchor`（该句原话或修正听写错字后的可读片段），服务端优先按 `turn_idx` 精准锚定原文。\n"
        "3. 某维度确实没有破绽或当前场景不适用时，直接返回空数组 `[]` 或 `null`（界面会自动隐藏空板块），严禁硬编凑数。\n"
        "4. 日语表达订正（仅 ja_active=true 或本人实际说了需优化的日语时输出 1-3 条）："
        "`hint` 只给简短重译提示词/语法点让用户先自己想，绝不在 `hint` 里直接写出答案；`natural_ja` 写母语级自然表达，`why` 写分寸差异。\n"
        "5. 对方的漏洞若与过往记录矛盾，必须在 `history_ref` 中原样填入下方给出的 `[interaction:ID]`、`[promise:ID]` 或 `[mail:ID]` 编号；"
        "如本场内容关联到【近 3 天相关场次记忆】或【熟人档案】中的人/事，请自然串联出跨场线索与跟进提醒。\n"
        "6. `promises` 只收说完之后还要去兑现、值得记下来跟进的事：谁答应给谁做什么（最好有时间）。"
        "当场顺手的动作（「我来吧」「我给你拿杯子」）、讲过去的事、客套话都不算；没有就返回 `[]`。\n"
        "7. 剧本行若标了「旁音·…·剖析时忽略」，那是视频/电车/旁人声，禁止据此下结论或摘 quote_anchor。\n"
        "8. 只输出一个合法 JSON 对象，不要任何额外解释。"
    )
    dialogue_self_idxs, _ = transcript_clean.dialogue_self_turn_indices(clean_obj)
    has_confirmed_self = any(t.get("is_self") for t in sampled_turns)
    if has_confirmed_self:
        self_guard_line = ""
    elif dialogue_self_idxs:
        self_guard_line = (
            "【提示】本场声纹暂未确认本人，但正式对话实录已结合语境分出「我 [语境推断本人]」的发言线。"
            "请据此正常产出 `my_expression` 和 `my_gaps`（锚定对应 `turn_idx`），不要因为缺声纹而交白卷；"
            "如某位原始说话人整体是本人，也可在 `self_speaker` 中标出。\n\n"
        )
    else:
        self_guard_line = (
            "【提示】本场声纹暂未标注 `[本人]`：若你能从对话语境清晰判断出哪位说话人是录音主人本人，"
            "请在 `self_speaker` 中照抄其说话人名，并据此正常产出 `my_expression` 与 `my_gaps`；"
            "仅在彻底分不清谁是本人时将 `self_speaker` 留空且不要臆测本人点评。\n\n"
        )
    user_prompt = (
        f"日期：{on_d.isoformat()} | 场型：{session_kind} | 日语订正激活：{str(ja_active).lower()}\n\n"
        + (f"【用户补充背景】{user_note.strip()[:300]}\n\n" if user_note and user_note.strip() else "")
        + self_guard_line
        + (f"{cross_context_block.strip()}\n\n" if cross_context_block and cross_context_block.strip() else "")
        + f"【过往历史核对底册】\n{hist_block}\n\n"
        f"【他已经认识的人（名字/别名）】\n{known_people_block}\n"
        "people_increments 里如果是这些人，person_name 用这里的名字；转写同音错字（如「张姐」「章姐」）按同一人处理。\n\n"
        + (f"【这一场里听错的词（听写 → 应为）】\n{fix_block}\n"
           "理解内容、写标题和结论时按右边的来，并优先用准确的 `turn_idx` 定位对应行。\n\n" if fix_block else "")
        + "【本场对话剧本】\n" + "\n".join(script_lines) + "\n\n"
        "请严格按以下 JSON 结构返回：\n"
        "{\n"
        '  "scene_profile": "negotiation|social|monologue|casual_info",\n'
        '  "scene_label": "4~6字中文场景名，如 商务博弈 / 叙旧交流 / 思路独白 / 日常沟通",\n'
        '  "title": "不超过24字的精炼场次标题",\n'
        '  "conclusions": [{"text": "核心结论句", "turn_idx": 0, "quote_anchor": "对应原话片段"}],\n'
        '  "monologue_outline": [{"topic": "思路脉络主题（独白必填，其余场景可空数组）", "points": ["要点1", "要点2"], "turn_idx": 0, "quote_anchor": "原话片段"}],\n'
        '  "open_questions": [{"question": "待决问题或下一步要验证的假设（独白常用，其余场景可空数组）", "why": "卡点或验证价值", "turn_idx": 0, "quote_anchor": "原话片段"}],\n'
        '  "four_dimensions": {\n'
        '    "my_expression": {\n'
        '      "conclusion_first": {"verdict": "结论是否前置的一针见血点评", "opening_rewrite": "重来一次第一句该怎么说", "turn_idx": 0, "quote_anchor": "原话片段"} 或 null,\n'
        '      "hedging_and_fillers": [{"issue": "气势损耗或冗余口头禅", "better": "更利落的说法", "turn_idx": 0, "quote_anchor": "原话片段"}],\n'
        '      "ja_corrections": [{"hint": "不剧透答案的短提示", "natural_ja": "地道日语表达", "why": "敬语/语感说明", "turn_idx": 0, "quote_anchor": "本人说的日语原句"}]\n'
        '    },\n'
        '    "my_gaps": {"items": [{"category": "逻辑断层|过度承诺|底牌早泄|漏追问", "point": "具体破绽", "remedy": "当场或事后补救法", "followup_draft": "可一键发出的追问句", "turn_idx": 0, "quote_anchor": "原话片段"}]},\n'
        '    "counterparty_gaps": {"items": [{"category": "回避焦点|偷换概念|跨期前后矛盾|单方施压", "speaker": "说话人", "point": "具体漏洞分析", "history_ref": "interaction:12 或空串", "turn_idx": 0, "quote_anchor": "对方原话片段"}]},\n'
        '    "info_analysis": {\n'
        '      "facts": [{"text": "已确认硬事实", "domain": "目标|人|经历|健康|钱|综合", "turn_idx": 0, "quote_anchor": "原话片段"}],\n'
        '      "verify": [{"text": "待核实的单方说法", "turn_idx": 0, "quote_anchor": "原话片段"}],\n'
        '      "subtext": [{"text": "言外真实意图或顾虑", "turn_idx": 0, "quote_anchor": "原话片段"}],\n'
        '      "delta": {"score": "high|low|zero", "summary": "这场沟通真正改变了什么判断；若有效增量为零请直接点破无效会议"}\n'
        '    }\n'
        '  },\n'
        '  "promises": [{"direction": "我答应的|对方答应的", "what": "具体承诺事项", "due": "YYYY-MM-DD或空串", "speaker": "说话人", "turn_idx": 0, "quote_anchor": "原话片段"}],\n'
        '  "people_increments": [{"person_name": "人物姓名", "kind": "见面|聊天|电话", "summary": "本次往来增量摘要", "note_append": "值得补进档案备注的新近况（可空）", "turn_idx": 0, "quote_anchor": "原话片段"}],\n'
        '  "self_speaker": "剧本里哪个说话人是他本人（照抄剧本里的说话人名，如 声音 29 或 我）；看不出来就空串"\n'
        "}"
    )

    # R1-2：改走流式通道（on_text=_stream_noop），彻底消除长对话超过 100 秒被网关静默掐断的问题
    review_model = cfg.review_model()
    client = brain_llm.LLM(cfg, transport=llm_transport, timeout=ANALYSIS_TIMEOUT_S, purpose="review.analyze")
    try:
        reply = await client.chat(
            review_model,
            system_prompt,
            [{"role": "user", "content": user_prompt}],
            [],
            max_tokens=ANALYSIS_MAX_TOKENS,
            on_text=transcript_clean._stream_noop,
        )
        parsed = transcript_clean._extract_json_object(reply.text)
        parsed["_model"] = str(review_model)
        return parsed, ""
    except Exception as exc:  # noqa: BLE001
        log.warning("review session llm analysis failed, fallback to deterministic: %s", exc)
        return None, f"模型剖析暂未返回（{str(exc)[:120]}），已保留原话初筛"
    finally:
        await client.aclose()


def _build_deterministic_mentor_critique(
    *,
    on_d: date,
    is_today: bool,
    events: list[dict[str, Any]],
    carryovers: list[dict[str, Any]],
    mac_synced: bool,
    mac_total_min: int,
    mac_deep_min: int,
    phone_synced: bool,
    phone_min: int,
    sleep_hours: float | None,
    sleep_note: str = "",
    sessions: list[dict[str, Any]],
    unapplied_promise_count: int,
    expense_jpy: int,
) -> dict[str, str]:
    """未跑大模型点评时的纯客观事实摘要：只报实测数字，不套写死说教模板。"""
    del on_d, is_today, expense_jpy
    facts: list[str] = []
    if events:
        facts.append(f"日程 {len(events)} 项")
    if mac_synced:
        facts.append(f"Mac 活跃 {mac_total_min}m（深度 {mac_deep_min}m）")
    if phone_synced:
        facts.append(f"手机 {phone_min}m")
    if sleep_hours is not None and sleep_hours > 0:
        facts.append(f"睡眠 {sleep_hours:.1f}h")
    elif sleep_note:
        facts.append(sleep_note)
    substantive_cnt = sum(1 for s in sessions if s["session_kind"] != "noise")
    if substantive_cnt:
        facts.append(f"录音 {substantive_cnt} 场")
    if carryovers:
        facts.append(f"顺延未结 {len(carryovers)} 项")
    if unapplied_promise_count:
        facts.append(f"待记承诺 {unapplied_promise_count} 条")
    headline = " · ".join(facts) if facts else "暂无足够轨迹记录"
    return {"headline": headline, "body": "", "calibration": "", "source": "deterministic"}


async def _call_daily_mentor_llm(
    conn: asyncpg.Connection,
    sealer: Sealer,
    facts_payload: dict[str, Any],
    *,
    llm_transport: Any = None,
) -> dict[str, str] | None:
    cfg = await brain_llm.load_config(conn, sealer)
    if not cfg.ready:
        return None

    system_prompt = (
        "你是箱庭里的助手，当前处于「复盘·清醒导师模式」。\n"
        "原则：\n"
        "1. 真实、清醒、直接，不敷衍、不堆砌空泛客套。\n"
        "2. 只能引用下方 JSON 给出的真实测量数字与事实（含 Mac 具体应用、代码交付标题、足迹、当天聊天与日记）；值为「没同步」「没测」「没记账」的指标绝不编造数字。\n"
        "3. 对照计划日程、真实投入软件、交付产出、录音对话、花销与拖延项，点出最核心的反差或推进亮点，并给出一条具体可执行的明日校准建议。\n"
        "4. 只输出 JSON：{\"headline\": \"主判断\", \"body\": \"具体事实与反差分析\", \"calibration\": \"明日具体校准建议\"}"
    )
    client = brain_llm.LLM(cfg, transport=llm_transport, timeout=90.0, purpose="review.mentor")
    try:
        reply = await client.chat(
            cfg.model(deep=True),
            system_prompt,
            [{"role": "user", "content": json.dumps(facts_payload, ensure_ascii=False)}],
            [],
            max_tokens=4096,
            on_text=transcript_clean._stream_noop,
        )
        obj = transcript_clean._extract_json_object(reply.text)
        headline = _clean_mentor_text(str(obj.get("headline") or ""))[:300]
        if not headline:
            return None
        return {
            "headline": headline,
            "body": _clean_mentor_text(str(obj.get("body") or ""))[:1200],
            "calibration": _clean_mentor_text(str(obj.get("calibration") or ""))[:500],
            "source": "llm",
        }
    except Exception as exc:  # noqa: BLE001
        log.warning("daily mentor llm fallback: %s", str(exc)[:160])
        return None
    finally:
        await client.aclose()
