"""复盘跨场四维剖析趋势索引与聚合模块。"""

from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta
from typing import Any

import asyncpg

from .seal import Sealer


def _safe_open(sealer: Sealer, val: str | None) -> str:
    if not val:
        return ""
    try:
        return sealer.open(val) or ""
    except Exception:  # noqa: BLE001
        return ""


async def sync_analysis_items(
    conn: asyncpg.Connection,
    sealer: Sealer,
    session_id: int,
    on_d: date,
    analysis: dict[str, Any],
) -> None:
    """将已核验的四维剖析条目同步至 review_analysis_items，供 7/30 天跨场汇总。"""
    if analysis.get("source") != "llm_verified":
        return
    fd = analysis.get("four_dimensions") if isinstance(analysis.get("four_dimensions"), dict) else {}
    rows: list[tuple[Any, ...]] = []

    def _qhash(txt: str) -> str:
        return hashlib.sha1((txt or "").strip().encode("utf-8")).hexdigest()[:16]

    expr = fd.get("my_expression") if isinstance(fd.get("my_expression"), dict) else {}
    for h in expr.get("hedging_and_fillers") or []:
        if not isinstance(h, dict):
            continue
        issue = str(h.get("issue") or "").strip()
        if issue:
            rows.append((
                session_id, on_d, "expression_habit", "表达与口头禅", None, "我",
                issue[:48], sealer.seal(json.dumps({"issue": issue[:200], "better": str(h.get("better") or "")[:200]}, ensure_ascii=False)),
                _qhash(str(h.get("quote_anchor") or issue)),
            ))
    for jc in expr.get("ja_corrections") or []:
        if not isinstance(jc, dict):
            continue
        orig = str(jc.get("original") or jc.get("quote_anchor") or "").strip()
        nat = str(jc.get("natural_ja") or "").strip()
        if orig and nat:
            rows.append((
                session_id, on_d, "ja_correction", "日语订正", None, "我",
                str(jc.get("hint") or orig)[:48],
                sealer.seal(json.dumps({"original": orig[:200], "hint": str(jc.get("hint") or "")[:180], "natural_ja": nat[:220], "why": str(jc.get("why") or "")[:220]}, ensure_ascii=False)),
                _qhash(orig),
            ))
    mg = fd.get("my_gaps") if isinstance(fd.get("my_gaps"), dict) else {}
    for g in mg.get("items") or []:
        if not isinstance(g, dict):
            continue
        pt = str(g.get("point") or "").strip()
        if pt:
            cat = str(g.get("category") or "逻辑与应对")[:24]
            rows.append((
                session_id, on_d, "my_gap", cat, None, "我",
                cat, sealer.seal(json.dumps({"category": cat, "point": pt[:260], "remedy": str(g.get("remedy") or "")[:240]}, ensure_ascii=False)),
                _qhash(str(g.get("quote_anchor") or pt)),
            ))
    cg = fd.get("counterparty_gaps") if isinstance(fd.get("counterparty_gaps"), dict) else {}
    for g in cg.get("items") or []:
        if not isinstance(g, dict):
            continue
        pt = str(g.get("point") or "").strip()
        if pt:
            cat = str(g.get("category") or "回避与假设")[:24]
            pid = g.get("person_id") if isinstance(g.get("person_id"), int) else None
            spk = str(g.get("speaker") or "对方")[:40]
            rows.append((
                session_id, on_d, "counterparty_gap", cat, pid, spk,
                cat, sealer.seal(json.dumps({"category": cat, "speaker": spk, "point": pt[:260]}, ensure_ascii=False)),
                _qhash(str(g.get("quote_anchor") or pt)),
            ))
    try:
        async with conn.transaction():
            await conn.execute("DELETE FROM review_analysis_items WHERE session_id = $1", session_id)
            if rows:
                await conn.executemany(
                    """INSERT INTO review_analysis_items
                       (session_id, on_date, dimension, category, person_id, speaker_label, pattern_tag, summary_sealed, quote_hash)
                       VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)""",
                    rows,
                )
    except asyncpg.UndefinedTableError:
        pass


async def build_audio_trends(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    today_d: date,
    days: int = 30,
) -> dict[str, Any]:
    """跨场四维剖析趋势汇总：近 N 天高频表达习惯、日语订正错题集、本人漏洞分类排行、对象漏洞模式。"""
    span = max(7, min(90, int(days or 30)))
    since_d = today_d - timedelta(days=span - 1)
    try:
        rows = await conn.fetch(
            """SELECT i.session_id, i.on_date, i.dimension, i.category, i.person_id, i.speaker_label,
                      i.pattern_tag, i.summary_sealed
               FROM review_analysis_items i
               WHERE i.on_date >= $1 AND i.on_date <= $2
               ORDER BY i.on_date DESC, i.id DESC
               LIMIT 400""",
            since_d,
            today_d,
        )
    except asyncpg.UndefinedTableError:
        rows = []

    session_ids: set[int] = set()
    my_gap_counts: dict[str, int] = {}
    my_gap_samples: list[dict[str, Any]] = []
    expr_samples: list[dict[str, Any]] = []
    ja_book: list[dict[str, Any]] = []
    cp_by_person: dict[str, dict[str, Any]] = {}

    for r in rows:
        sid = int(r["session_id"])
        session_ids.add(sid)
        dim = str(r["dimension"] or "")
        cat = str(r["category"] or "")
        d_iso = r["on_date"].isoformat() if hasattr(r["on_date"], "isoformat") else str(r["on_date"])
        try:
            body = json.loads(_safe_open(sealer, r["summary_sealed"]) or "{}")
        except ValueError:
            body = {}
        if dim == "my_gap":
            my_gap_counts[cat] = my_gap_counts.get(cat, 0) + 1
            if len(my_gap_samples) < 12:
                my_gap_samples.append({"session_id": sid, "date": d_iso, "category": cat, "point": body.get("point") or "", "remedy": body.get("remedy") or ""})
        elif dim == "expression_habit":
            if len(expr_samples) < 12:
                expr_samples.append({"session_id": sid, "date": d_iso, "issue": body.get("issue") or "", "better": body.get("better") or ""})
        elif dim == "ja_correction":
            if len(ja_book) < 20:
                ja_book.append({
                    "session_id": sid, "date": d_iso,
                    "original": body.get("original") or "", "hint": body.get("hint") or "",
                    "natural_ja": body.get("natural_ja") or "", "why": body.get("why") or "",
                })
        elif dim == "counterparty_gap":
            key = f"p:{r['person_id']}" if r["person_id"] else f"s:{r['speaker_label']}"
            bucket = cp_by_person.setdefault(key, {"person_id": r["person_id"], "speaker": str(r["speaker_label"] or "对方"), "count": 0, "categories": {}, "recent": []})
            bucket["count"] += 1
            bucket["categories"][cat] = bucket["categories"].get(cat, 0) + 1
            if len(bucket["recent"]) < 4:
                bucket["recent"].append({"session_id": sid, "date": d_iso, "category": cat, "point": body.get("point") or ""})

    return {
        "days": span,
        "since": since_d.isoformat(),
        "until": today_d.isoformat(),
        "sessions_covered": len(session_ids),
        "total_items": len(rows),
        "my_gaps_top": [{"category": k, "count": v} for k, v in sorted(my_gap_counts.items(), key=lambda kv: (-kv[1], kv[0]))],
        "my_gap_samples": my_gap_samples,
        "expression_habits": expr_samples,
        "ja_corrections": ja_book,
        "counterparty_patterns": sorted(cp_by_person.values(), key=lambda x: -x["count"])[:10],
    }
