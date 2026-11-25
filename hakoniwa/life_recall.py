"""历史资料可靠检索：日记跨年 +（后续）录音分段；复用 PG 原文与 Hindsight 语义。

原始记录是真源。observation 标 nijika_hypothesis，不得冒充 user_confirmed。
Hindsight 不可用时降级到原文关键词扫描，不伪造命中。
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime
from typing import Any

import asyncpg

from . import insight, life_sense, recording_text
from .config import Settings
from .seal import Sealer

# transport 仅测试注入 Fake Hindsight 时使用

log = logging.getLogger("hakoniwa.life_recall")

EXCERPT_CHARS = 420
JOURNAL_SCAN_CAP = 5000  # 解密扫描上限；当前生产约 228 篇
JOURNAL_HIT_CAP = 12


def _clip(text: str, n: int = EXCERPT_CHARS) -> str:
    s = " ".join((text or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _tokens(query: str) -> list[str]:
    q = " ".join((query or "").split())
    return [p for p in re.split(r"[\s,，、|+]+", q.lower()) if len(p) >= 2]


def _require_all(query: str) -> bool:
    """多关键词默认 AND；用 | 表示 OR。"""
    return "|" not in (query or "")


def _body_match(body: str, query: str, tokens: list[str], *, require_all: bool) -> bool:
    bl = (body or "").lower()
    ql = " ".join((query or "").split()).lower()
    if ql and ql in bl:
        return True
    if not tokens:
        return False
    if all(t in bl for t in tokens) if require_all else any(t in bl for t in tokens):
        return True
    # 无空格长中文问句（如「上周和导师讨论毕业论文进度」）：拆成内容词再匹配，避免整句一字不差导致 0 命中
    if len(tokens) == 1 and len(tokens[0]) >= 6:
        sub = [t.lower() for t in recording_content_terms(ql) if len(t) >= 2 and t.lower() != tokens[0]]
        if sub:
            return all(t in bl for t in sub)
    return False


_RECORDING_FRAME = re.compile(
    r"饭耳里聊|录音里聊|饭耳里|饭耳|录音里|语音里|那段语音|这段语音|那段录音|这段录音"
    r"|在说什么|说了什么|怎么说的|怎么说|聊了什么|聊过|聊到|聊起|的时候"
    r"|有没有提到过|有没有提到|有没有说|有没有|提到过|提到"
    r"|你怎么|我们聊|我们|你们|他们|上次|那次|那段|这段|这通|那通"
    r"|里面|里的|关于|一下|记得|帮我|请问|能不能|是不是|到底|什么|怎么|那个|这个"
)
_RECORDING_PUNCT = re.compile(r"[的了吗呢啊呀吧？?！!。，,、|]")
_RECORDING_PIECE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*|[\u4e00-\u9fff]+")


def recording_content_terms(query: str) -> list[str]:
    """仅剥离纯问句/渠道外壳，保留「会议」等真实主题词；若全句仅问近期录音则返回空列表。"""
    raw = " ".join((query or "").split())
    if not raw:
        return []
    cleaned = _RECORDING_PUNCT.sub(" ", _RECORDING_FRAME.sub(" ", raw))
    terms: list[str] = []
    seen: set[str] = set()
    for part in cleaned.split():
        for piece in _RECORDING_PIECE.findall(part):
            if len(piece) < 2 or piece in seen:
                continue
            seen.add(piece)
            terms.append(piece)
            if len(terms) >= 8:
                return terms
    if terms in (["录音"], ["语音"]):
        return []
    return terms


def _recording_terms_match(text: str, query: str, terms: list[str]) -> bool:
    bl = (text or "").lower()
    ql = " ".join((query or "").split()).lower()
    if ql and len(ql) >= 2 and ql in bl:
        return True
    if not terms:
        return False
    return all(t.lower() in bl for t in terms)


def hit(
    *,
    domain: str,
    ref: str,
    on_date: str | None,
    excerpt: str,
    trust: str,
    match: str,
    completeness: str = "full",
    uncertain: bool = False,
    verify: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """统一召回结果契约。"""
    out: dict[str, Any] = {
        "id": ref,
        "domain": domain,
        "ref": ref,
        "on_date": on_date,
        "excerpt": excerpt,
        "trust": trust,
        "match": match,  # exact | keyword | semantic
        "completeness": completeness,  # full | truncated | missing_source | unavailable
        "uncertain": bool(uncertain),
        "verify": verify or {"ok": True, "via": "primary"},
    }
    if extra:
        out.update(extra)
    return out


async def search_journals_keyword(
    conn: asyncpg.Connection,
    sealer: Sealer,
    query: str,
    *,
    on: date | None = None,
    from_day: date | None = None,
    to_day: date | None = None,
    limit: int = 8,
) -> dict[str, Any]:
    """跨年关键词/多词检索日记正文（封存列解密扫描，不限最近 80 篇）。"""
    q = " ".join((query or "").split())
    if not q:
        return {"ok": False, "error": "query 为空", "hits": []}
    tokens = _tokens(q)
    require_all = _require_all(q)
    rows = await conn.fetch(
        """SELECT id, on_date, mood, body FROM journal
           WHERE ($1::date IS NULL OR on_date = $1)
             AND ($2::date IS NULL OR on_date >= $2)
             AND ($3::date IS NULL OR on_date <= $3)
           ORDER BY on_date DESC NULLS LAST, id DESC
           LIMIT $4""",
        on, from_day, to_day, JOURNAL_SCAN_CAP,
    )
    scanned = len(rows)
    truncated_scan = scanned >= JOURNAL_SCAN_CAP
    hits: list[dict[str, Any]] = []
    for r in rows:
        try:
            body = sealer.open(r["body"]) if r["body"] else ""
        except Exception:  # noqa: BLE001
            continue
        mood = str(r["mood"] or "")
        blob = f"{body}\n{mood}"
        if not _body_match(blob, q, tokens, require_all=require_all):
            continue
        exact = q.lower() in body.lower()
        body_flat = " ".join((body or "").split())
        hits.append(hit(
            domain="journal",
            ref=f"journal:{r['id']}",
            on_date=r["on_date"].isoformat() if r["on_date"] else None,
            excerpt=_clip(body),
            trust="user_confirmed",
            match="exact" if exact else "keyword",
            completeness="truncated" if len(body_flat) > EXCERPT_CHARS else "full",
            uncertain=False,
            verify={"ok": True, "via": "postgres_body", "journal_id": int(r["id"])},
        ))
        if len(hits) >= max(1, min(limit, JOURNAL_HIT_CAP)):
            break
    return {
        "ok": True,
        "hits": hits,
        "scanned": scanned,
        "scan_truncated": truncated_scan,
        "match_mode": "and" if require_all else "or",
    }


def _parse_journal_id(source: str | None) -> int | None:
    s = (source or "").strip()
    if not s.startswith("journal:"):
        return None
    try:
        return int(s.split(":", 1)[1])
    except ValueError:
        return None


async def _load_journal(conn: asyncpg.Connection, sealer: Sealer, jid: int) -> dict[str, Any] | None:
    r = await conn.fetchrow("SELECT id, on_date, mood, body FROM journal WHERE id=$1", jid)
    if r is None:
        return None
    try:
        body = sealer.open(r["body"]) if r["body"] else ""
    except Exception:  # noqa: BLE001
        return None
    return {
        "id": int(r["id"]),
        "on_date": r["on_date"].isoformat() if r["on_date"] else None,
        "body": body,
    }


async def search_journals_semantic(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Settings | None,
    query: str,
    *,
    on: date | None = None,
    from_day: date | None = None,
    to_day: date | None = None,
    limit: int = 8,
    transport: Any = None,
) -> dict[str, Any]:
    """Hindsight 语义召回 → 仅采纳可回指 journal:* 的结果，并与 PG 原文核对。"""
    if settings is None or not insight.enabled(settings):
        return {"ok": False, "error": "insight_disabled", "hits": [], "degraded": True}
    try:
        pack = await insight.recall(settings, query, limit=max(limit * 3, 12), transport=transport)
    except insight.InsightError as exc:
        log.info("life_recall semantic unavailable: %s", str(exc)[:120])
        return {"ok": False, "error": type(exc).__name__, "detail": str(exc)[:160], "hits": [], "degraded": True}
    except Exception as exc:  # noqa: BLE001
        log.info("life_recall semantic failed: %s", type(exc).__name__)
        return {"ok": False, "error": type(exc).__name__, "hits": [], "degraded": True}

    tokens = _tokens(query)
    hits: list[dict[str, Any]] = []
    for row in pack.get("results") or []:
        typ = str(row.get("type") or "")
        src = str(row.get("source") or "")
        text = str(row.get("text") or "")
        jid = _parse_journal_id(src)
        when = row.get("when")
        on_date = str(when)[:10] if when else None

        if typ == "observation" and jid is None:
            # 模型综合认识：可返回但标明不确定、无原文锚点
            hits.append(hit(
                domain="journal",
                ref=f"observation:{hash(text) & 0xFFFFFFFF:x}",
                on_date=on_date,
                excerpt=_clip(text, 280),
                trust="nijika_hypothesis",
                match="semantic",
                completeness="missing_source",
                uncertain=True,
                verify={"ok": False, "reason": "observation_without_document_id"},
                extra={"kind": "observation", "note": "思考层综合认识，不是设计说明；须另用关键词或带 journal: 的结果核原文"},
            ))
            continue

        if jid is None:
            continue
        primary = await _load_journal(conn, sealer, jid)
        if primary is None:
            hits.append(hit(
                domain="journal",
                ref=f"journal:{jid}",
                on_date=on_date,
                excerpt=_clip(text, 200),
                trust="nijika_hypothesis",
                match="semantic",
                completeness="missing_source",
                uncertain=True,
                verify={"ok": False, "reason": "journal_row_missing", "journal_id": jid},
            ))
            continue

        # 日期窗过滤（语义结果可能跨窗）
        try:
            jd = date.fromisoformat(primary["on_date"]) if primary["on_date"] else None
        except ValueError:
            jd = None
        if on is not None and jd != on:
            continue
        if from_day is not None and jd is not None and jd < from_day:
            continue
        if to_day is not None and jd is not None and jd > to_day:
            continue

        body = primary["body"]
        token_ok = _body_match(body, query, tokens, require_all=False) if tokens else True
        # 语义命中但原文对不上查询词 → 仍返回原文摘录，标 uncertain
        uncertain = not token_ok
        hits.append(hit(
            domain="journal",
            ref=f"journal:{jid}",
            on_date=primary["on_date"],
            excerpt=_clip(body),
            trust="user_confirmed",
            match="semantic",
            completeness="full",
            uncertain=uncertain,
            verify={
                "ok": True,
                "via": "hindsight_then_postgres",
                "journal_id": jid,
                "semantic_type": typ,
                "query_terms_in_body": token_ok,
                "semantic_claim": _clip(text, 160) if uncertain else "",
            },
            extra={"kind": "primary"},
        ))
        if len(hits) >= max(1, min(limit, JOURNAL_HIT_CAP)):
            break

    return {
        "ok": True,
        "hits": hits,
        "degraded": False,
        "insight_note": pack.get("note") or "",
    }


def _merge_journal_hits(keyword_hits: list[dict], semantic_hits: list[dict], *, limit: int) -> list[dict]:
    """精确/关键词优先；同 ref 不重复。observation 放最后。"""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for bucket in (keyword_hits, [h for h in semantic_hits if h.get("kind") != "observation"],
                   [h for h in semantic_hits if h.get("kind") == "observation"]):
        for h in bucket:
            ref = str(h.get("ref") or "")
            if ref in seen:
                continue
            seen.add(ref)
            out.append(h)
            if len(out) >= limit:
                return out
    return out


async def recall_journals(
    conn: asyncpg.Connection,
    sealer: Sealer,
    query: str,
    *,
    day: str = "",
    from_day: str = "",
    to_day: str = "",
    limit: int = 8,
    settings: Settings | None = None,
    use_semantic: bool = True,
) -> dict[str, Any]:
    """日记召回：关键词全库扫描 + 可选 Hindsight 语义并核原文。"""
    q = " ".join((query or "").split())
    if not q or len(q) > 200:
        raise ValueError("query 要 1–200 字")
    lim = max(1, min(int(limit or 8), JOURNAL_HIT_CAP))
    on = life_sense.parse_day(day) if day else None
    from_d = life_sense.parse_day(from_day) if from_day else None
    to_d = life_sense.parse_day(to_day) if to_day else None

    kw = await search_journals_keyword(
        conn, sealer, q, on=on, from_day=from_d, to_day=to_d, limit=lim,
    )
    sem: dict[str, Any] = {"ok": False, "hits": [], "degraded": True}
    if use_semantic:
        sem = await search_journals_semantic(
            conn, sealer, settings, q, on=on, from_day=from_d, to_day=to_d, limit=lim,
        )

    hits = _merge_journal_hits(kw.get("hits") or [], sem.get("hits") or [], limit=lim)
    return {
        "ok": True,
        "domain": "journal",
        "query": q,
        "day": on.isoformat() if on else "",
        "from_day": from_d.isoformat() if from_d else "",
        "to_day": to_d.isoformat() if to_d else "",
        "hits": hits,
        "hit_count": len(hits),
        "keyword": {
            "scanned": kw.get("scanned"),
            "scan_truncated": kw.get("scan_truncated"),
            "match_mode": kw.get("match_mode"),
            "n": len(kw.get("hits") or []),
        },
        "semantic": {
            "ok": sem.get("ok"),
            "degraded": sem.get("degraded", False),
            "error": sem.get("error"),
            "n": len(sem.get("hits") or []),
        },
        "note": (
            "日记原文 trust=user_confirmed；Hindsight observation 为 nijika_hypothesis 且 uncertain。"
            "语义与原文词面不一致时 verify.query_terms_in_body=false，请读 excerpt 原文。"
        ),
    }


# ---------- 录音 / 会议转写 ----------

RECORDING_SCAN_CAP = 400
CHUNK_CHARS = 900
CHUNK_OVERLAP = 120
SEG_HIT_CAP = 12


def chunk_transcript(text: str, *, size: int = CHUNK_CHARS, overlap: int = CHUNK_OVERLAP) -> list[dict[str, Any]]:
    """长转写切段：优先按空行/说话人行切，再按字符窗；每段带 start/end 偏移。"""
    raw = text or ""
    if not raw.strip():
        return []
    # 先按明显段落切
    parts = re.split(r"\n{2,}|(?=^[^：\n]{1,20}：)", raw, flags=re.M)
    pieces: list[str] = []
    for p in parts:
        p = p.strip("\n")
        if not p.strip():
            continue
        if len(p) <= size:
            pieces.append(p)
        else:
            step = max(1, size - overlap)
            for i in range(0, len(p), step):
                pieces.append(p[i : i + size])
                if i + size >= len(p):
                    break
    # 映射回原文偏移
    out: list[dict[str, Any]] = []
    cursor = 0
    for idx, piece in enumerate(pieces):
        at = raw.find(piece, cursor)
        if at < 0:
            at = cursor
        start, end = at, at + len(piece)
        out.append({
            "seg": idx,
            "start": start,
            "end": end,
            "text": piece,
            "truncated": len(piece) >= size or end < len(raw) and idx == len(pieces) - 1 and end < len(raw),
        })
        cursor = max(cursor, end - overlap)
    # 修正最后一段 truncated：若未覆盖全文尾
    if out and out[-1]["end"] < len(raw):
        out[-1]["truncated"] = True
    elif out:
        out[-1]["truncated"] = False
    return out


async def search_recordings(
    conn: asyncpg.Connection,
    sealer: Sealer,
    query: str,
    *,
    on: date | None = None,
    from_day: date | None = None,
    to_day: date | None = None,
    limit: int = 8,
) -> dict[str, Any]:
    """历史录音转写检索：不限 14 天；命中返回分段偏移与截断状态。"""
    q = " ".join((query or "").split())
    if not q:
        return {"ok": False, "error": "query 为空", "hits": []}
    terms = recording_content_terms(q)
    recent_only = not terms
    cap = max(1, min(limit, SEG_HIT_CAP))
    hits: list[dict[str, Any]] = []

    # 1. 优先查复盘精炼后的场次结论与约定（recording_sessions），避免原始碎片转写把高质量场次结论挤出上限
    session_scanned = 0
    if await conn.fetchval("SELECT to_regclass('public.recording_sessions') IS NOT NULL"):
        sess_rows = await conn.fetch(
            """SELECT id, on_date, started_at, ended_at, session_kind, place_label, title, analysis_sealed
               FROM recording_sessions
               WHERE session_kind <> 'noise'
                 AND ($1::date IS NULL OR on_date = $1)
                 AND ($2::date IS NULL OR on_date >= $2)
                 AND ($3::date IS NULL OR on_date <= $3)
               ORDER BY on_date DESC NULLS LAST, started_at DESC NULLS LAST
               LIMIT 120""",
            on, from_day, to_day,
        )
        session_scanned = len(sess_rows)
        for sr in sess_rows:
            if len(hits) >= cap:
                break
            try:
                title_plain = sealer.open(sr["title"]) if sr["title"] else ""
                place_plain = sealer.open(sr["place_label"]) if sr["place_label"] else ""
                raw_analysis = sealer.open(sr["analysis_sealed"]) if sr["analysis_sealed"] else ""
            except Exception:  # noqa: BLE001
                continue
            summary_parts = [title_plain, place_plain]
            if raw_analysis:
                try:
                    import json as _json

                    from .review_hub import trusted_analysis  # 旧的程序初筛约定是猜的，不给回忆用
                    a_obj = trusted_analysis(_json.loads(raw_analysis))
                    for c_item in (a_obj.get("conclusions") or [])[:3]:
                        if isinstance(c_item, dict) and c_item.get("text"):
                            summary_parts.append(str(c_item["text"]))
                    for p_item in (a_obj.get("promises") or [])[:3]:
                        if isinstance(p_item, dict) and p_item.get("what"):
                            summary_parts.append(f"{p_item.get('direction', '')}：{p_item['what']}")
                except ValueError:
                    pass
            blob = " · ".join(p for p in summary_parts if p).strip()
            if not blob:
                continue
            if not recent_only and not _recording_terms_match(blob, q, terms):
                continue
            sid = int(sr["id"])
            hits.append(hit(
                domain="recording",
                ref=f"recording_session:{sid}",
                on_date=sr["on_date"].isoformat() if sr["on_date"] else None,
                excerpt=_clip(blob),
                trust="source_extracted",
                match="recent" if recent_only else ("exact" if q.lower() in blob.lower() else "keyword"),
                completeness="full",
                uncertain=False,
                verify={"ok": True, "via": "recording_sessions", "session_id": sid, "session_kind": sr["session_kind"]},
                extra={
                    "kind": "recording_session",
                    "title": title_plain,
                    "started_at": sr["started_at"].isoformat() if sr["started_at"] else None,
                    "ended_at": sr["ended_at"].isoformat() if sr["ended_at"] else None,
                },
            ))

    # 2. 饭耳笔记：历史不限 14 天
    note_rows = await conn.fetch(
        """SELECT note_key, kind, title, on_date, body FROM fanear_notes
           WHERE kind = ANY($1::text[])
             AND ($2::date IS NULL OR on_date = $2)
             AND ($3::date IS NULL OR on_date >= $3)
             AND ($4::date IS NULL OR on_date <= $4)
           ORDER BY on_date DESC NULLS LAST, updated_at DESC
           LIMIT 200""",
        list(life_sense.NOTE_KINDS), on, from_day, to_day,
    )
    for r in note_rows:
        if len(hits) >= cap:
            break
        try:
            body = sealer.open(r["body"]) if r["body"] else ""
        except Exception:  # noqa: BLE001
            continue
        if not body.strip():
            continue
        if not recent_only and not _recording_terms_match(body, q, terms):
            continue
        key = str(r["note_key"] or r["title"] or r["on_date"] or "note")
        hits.append(hit(
            domain="recording",
            ref=f"fanear_note:{key}",
            on_date=r["on_date"].isoformat() if r["on_date"] else None,
            excerpt=_clip(body),
            trust="source_extracted",
            match="recent" if recent_only else "keyword",
            completeness="full",
            uncertain=False,
            verify={"ok": True, "via": "fanear_notes", "note_key": key, "kind": r["kind"]},
            extra={"kind": "fanear_note", "title": r["title"] or ""},
        ))

    # 3. 录音原文切片（从 recording_text 读，说话人按声纹、偏移与 get_recording_segment 一致）
    rows = await recording_text.recordings_between(
        conn, sealer, on=on, from_day=from_day, to_day=to_day, order="day_newest", limit=RECORDING_SCAN_CAP)
    scanned = len(rows)
    for r in rows:
        if len(hits) >= cap:
            break
        text = recording_text.as_text(r["lines"])
        if not text.strip():
            continue
        if recent_only:
            chunks = chunk_transcript(text)
            matched = chunks[:1]
            if not matched:
                continue
        elif not _recording_terms_match(text, q, terms):
            continue
        else:
            chunks = chunk_transcript(text)
            matched = [c for c in chunks if _recording_terms_match(c["text"], q, terms)]
        if not recent_only and not matched:
            ql = q.lower()
            at = text.lower().find(ql) if ql else -1
            if at < 0:
                for t in terms:
                    at = text.lower().find(t.lower())
                    if at >= 0:
                        break
            if at < 0:
                continue
            start = max(0, at - 80)
            end = min(len(text), at + max(len(q), 40) + 200)
            matched = [{"seg": 0, "start": start, "end": end, "text": text[start:end], "truncated": end < len(text) or start > 0}]
        for c in matched[:3]:
            cid = str(r["id"])
            hits.append(hit(
                domain="recording",
                ref=f"recording:{cid}#seg={c['seg']}",
                on_date=r["on_date"].isoformat() if r["on_date"] else None,
                excerpt=_clip(c["text"]),
                trust="source_extracted",
                match=(
                    "recent" if recent_only
                    else "exact" if q.lower() in c["text"].lower()
                    else "keyword"
                ),
                completeness="truncated" if c.get("truncated") or len(text) > CHUNK_CHARS else "full",
                uncertain=False,
                verify={
                    "ok": True,
                    "via": "recording_text",
                    "client_id": cid,
                    "seg": c["seg"],
                    "start": c["start"],
                    "end": c["end"],
                    "transcript_chars": len(text),
                },
                extra={
                    "kind": "segment",
                    "device": r["device"] or "",
                    "speaker_basis": r["speaker_basis"],
                    "started_at": r["started_at"].isoformat() if r["started_at"] else None,
                    "ended_at": r["ended_at"].isoformat() if r["ended_at"] else None,
                },
            ))
            if len(hits) >= cap:
                break

    return {
        "ok": True,
        "hits": hits[:cap],
        "scanned_recordings": scanned,
        "scan_truncated": scanned >= RECORDING_SCAN_CAP,
        "empty_corpus": scanned == 0 and not note_rows and session_scanned == 0,
    }


async def recall_recordings(
    conn: asyncpg.Connection,
    sealer: Sealer,
    query: str,
    *,
    day: str = "",
    from_day: str = "",
    to_day: str = "",
    limit: int = 8,
) -> dict[str, Any]:
    q = " ".join((query or "").split())
    if not q or len(q) > 200:
        raise ValueError("query 要 1–200 字")
    lim = max(1, min(int(limit or 8), SEG_HIT_CAP))
    on = life_sense.parse_day(day) if day else None
    from_d = life_sense.parse_day(from_day) if from_day else None
    to_d = life_sense.parse_day(to_day) if to_day else None
    pack = await search_recordings(
        conn, sealer, q, on=on, from_day=from_d, to_day=to_d, limit=lim,
    )
    return {
        "ok": True,
        "domain": "recording",
        "query": q,
        "day": on.isoformat() if on else "",
        "from_day": from_d.isoformat() if from_d else "",
        "to_day": to_d.isoformat() if to_d else "",
        "hits": pack.get("hits") or [],
        "hit_count": len(pack.get("hits") or []),
        "scanned_recordings": pack.get("scanned_recordings"),
        "scan_truncated": pack.get("scan_truncated"),
        "empty_corpus": pack.get("empty_corpus"),
        "note": (
            "录音转写 trust=source_extracted（非用户亲口确认的日记）。"
            "ref 含 #seg= 与 verify.start/end 可定位；completeness=truncated 表示未返回全文。"
            "empty_corpus=true 表示库中无匹配窗口内的转写，不是检索失败。"
            + (
                " match=recent 表示问句里没有可对上正文的词，返回的是该范围内较新的一段，不是按主题命中。"
                if any(str(h.get("match")) == "recent" for h in (pack.get("hits") or []))
                else ""
            )
        ),
    }


async def get_recording_segment(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    client_id: str,
    start: int = 0,
    end: int | None = None,
    max_chars: int = 4000,
) -> dict[str, Any]:
    """按偏移再读一段转写（供核验）；不把全文默认塞进召回。"""
    cid = (client_id or "").strip()
    if not cid:
        return {"ok": False, "error": "要 client_id"}
    got = await recording_text.recordings_by_id(conn, sealer, [cid])
    if not got:
        return {"ok": False, "error": "missing_source", "completeness": "missing_source"}
    r = got[0]
    text = recording_text.as_text(r["lines"])      # 和 search_recordings 给的偏移是同一份文字
    if not text:
        return {"ok": False, "error": "empty_transcript", "completeness": "unavailable"}
    s = max(0, int(start or 0))
    e = int(end) if end is not None else min(len(text), s + max_chars)
    e = max(s, min(len(text), e, s + max_chars))
    chunk = text[s:e]
    return {
        "ok": True,
        "ref": f"recording:{cid}",
        "on_date": r["on_date"].isoformat() if r["on_date"] else None,
        "start": s,
        "end": e,
        "excerpt": chunk,
        "completeness": "truncated" if e < len(text) or s > 0 else "full",
        "transcript_chars": len(text),
        "trust": "source_extracted",
    }
