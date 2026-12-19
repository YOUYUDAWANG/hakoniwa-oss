"""复盘跨场四维剖析趋势索引与聚合模块。"""

from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta
from typing import Any

import asyncpg

from .seal import Sealer, open_if_sealed as _safe_open

# 学习向条目各自取，不跟高频表达习惯抢同一条 LIMIT。数字是原来的展示上限。
_SAMPLE_LIMIT = 400
_JA_FLOOR = 20
_GAP_SAMPLES = 12
_HABIT_SAMPLES = 12
_CP_FLOOR = 400

_ITEM_SQL = """SELECT i.session_id, i.on_date, i.dimension, i.category, i.person_id, i.speaker_label,
                      i.pattern_tag, i.summary_sealed
               FROM review_analysis_items i
               WHERE i.on_date >= $1 AND i.on_date <= $2 AND i.dimension = $3
               ORDER BY i.on_date DESC, i.id DESC
               LIMIT $4"""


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


def _open_body(sealer: Sealer, sealed: str | None) -> dict[str, Any]:
    try:
        body = json.loads(_safe_open(sealer, sealed) or "{}")
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _on_iso(value: Any) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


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
    total_items = 0
    total_sessions = 0
    recent_sessions: list[dict[str, Any]] = []
    rows: list[Any] = []
    ja_rows: list[Any] = []
    gap_rows: list[Any] = []
    gap_count_rows: list[Any] = []
    cp_rows: list[Any] = []
    dim_rows: list[Any] = []
    try:
        cnt_row = await conn.fetchrow(
            """SELECT count(*)::int AS total, count(DISTINCT session_id)::int AS sess_cnt
               FROM review_analysis_items WHERE on_date >= $1 AND on_date <= $2""",
            since_d, today_d,
        )
        if cnt_row:
            total_items = int(cnt_row["total"] or 0)
            total_sessions = int(cnt_row["sess_cnt"] or 0)
        rows = await conn.fetch(
            """SELECT i.session_id, i.on_date, i.dimension, i.category, i.person_id, i.speaker_label,
                      i.pattern_tag, i.summary_sealed
               FROM review_analysis_items i
               WHERE i.on_date >= $1 AND i.on_date <= $2
               ORDER BY i.on_date DESC, i.id DESC
               LIMIT $3""",
            since_d,
            today_d,
            _SAMPLE_LIMIT,
        )
        dim_rows = await conn.fetch(
            """SELECT dimension, count(*)::int AS n
               FROM review_analysis_items
               WHERE on_date >= $1 AND on_date <= $2
               GROUP BY dimension""",
            since_d, today_d,
        )
        ja_rows = await conn.fetch(_ITEM_SQL, since_d, today_d, "ja_correction", _JA_FLOOR)
        gap_count_rows = await conn.fetch(
            """SELECT category, count(*)::int AS n
               FROM review_analysis_items
               WHERE on_date >= $1 AND on_date <= $2 AND dimension = 'my_gap'
               GROUP BY category""",
            since_d, today_d,
        )
        gap_rows = await conn.fetch(_ITEM_SQL, since_d, today_d, "my_gap", _GAP_SAMPLES)
        cp_rows = await conn.fetch(_ITEM_SQL, since_d, today_d, "counterparty_gap", _CP_FLOOR)
        rs_rows = await conn.fetch(
            """SELECT i.session_id, i.on_date, count(*)::int AS item_count, s.title
               FROM review_analysis_items i
               LEFT JOIN recording_sessions s ON s.id = i.session_id
               WHERE i.on_date >= $1 AND i.on_date <= $2
               GROUP BY i.session_id, i.on_date, s.title
               ORDER BY i.on_date DESC, i.session_id DESC
               LIMIT 6""",
            since_d, today_d,
        )
        for rs in rs_rows:
            recent_sessions.append({
                "session_id": int(rs["session_id"]),
                "on_date": _on_iso(rs["on_date"]),
                "title": _safe_open(sealer, rs["title"]) or "对话复盘",
                "item_count": int(rs["item_count"] or 0),
            })
    except asyncpg.UndefinedTableError:
        rows = []

    session_ids: set[int] = set()
    expr_samples: list[dict[str, Any]] = []
    ja_book: list[dict[str, Any]] = []
    my_gap_samples: list[dict[str, Any]] = []
    cp_by_person: dict[str, dict[str, Any]] = {}

    for r in rows:
        session_ids.add(int(r["session_id"]))
        if str(r["dimension"] or "") != "expression_habit":
            continue
        if len(expr_samples) >= _HABIT_SAMPLES:
            continue
        body = _open_body(sealer, r["summary_sealed"])
        expr_samples.append({
            "session_id": int(r["session_id"]),
            "date": _on_iso(r["on_date"]),
            "issue": body.get("issue") or "",
            "better": body.get("better") or "",
        })

    for r in ja_rows:
        body = _open_body(sealer, r["summary_sealed"])
        ja_book.append({
            "session_id": int(r["session_id"]),
            "date": _on_iso(r["on_date"]),
            "original": body.get("original") or "",
            "hint": body.get("hint") or "",
            "natural_ja": body.get("natural_ja") or "",
            "why": body.get("why") or "",
        })

    for r in gap_rows:
        body = _open_body(sealer, r["summary_sealed"])
        my_gap_samples.append({
            "session_id": int(r["session_id"]),
            "date": _on_iso(r["on_date"]),
            "category": str(r["category"] or ""),
            "point": body.get("point") or "",
            "remedy": body.get("remedy") or "",
        })

    for r in cp_rows:
        body = _open_body(sealer, r["summary_sealed"])
        cat = str(r["category"] or "")
        key = f"p:{r['person_id']}" if r["person_id"] else f"s:{r['speaker_label']}"
        bucket = cp_by_person.setdefault(key, {
            "person_id": r["person_id"],
            "speaker": str(r["speaker_label"] or "对方"),
            "count": 0,
            "categories": {},
            "recent": [],
        })
        bucket["count"] += 1
        bucket["categories"][cat] = bucket["categories"].get(cat, 0) + 1
        if len(bucket["recent"]) < 4:
            bucket["recent"].append({
                "session_id": int(r["session_id"]),
                "date": _on_iso(r["on_date"]),
                "category": cat,
                "point": body.get("point") or "",
            })

    my_gap_counts = {str(r["category"] or ""): int(r["n"] or 0) for r in gap_count_rows}
    dim_totals = {str(r["dimension"] or ""): int(r["n"] or 0) for r in dim_rows}
    sampled_by_dim: dict[str, int] = {}
    for r in rows:
        dim = str(r["dimension"] or "")
        sampled_by_dim[dim] = sampled_by_dim.get(dim, 0) + 1
    # 独立查询已经收全的维度，不再说成被 400 行窗口截掉。
    rescued = {
        dim for dim, n in dim_totals.items()
        if (dim == "ja_correction" and len(ja_rows) >= n)
        or (dim == "my_gap")
        or (dim == "counterparty_gap" and len(cp_rows) >= n)
    }
    truncated_dimensions = [
        dim for dim, n in sorted(dim_totals.items())
        if n > sampled_by_dim.get(dim, 0) and dim not in rescued
    ]
    sampled_items = len(rows)
    return {
        "days": span,
        "since": since_d.isoformat(),
        "until": today_d.isoformat(),
        "sessions_covered": total_sessions or len(session_ids),
        "total_items": total_items or sampled_items,
        "sampled_items": sampled_items,
        "truncated": sampled_items < total_items,
        "truncated_dimensions": truncated_dimensions,
        "my_gaps_top": [{"category": k, "count": v} for k, v in sorted(my_gap_counts.items(), key=lambda kv: (-kv[1], kv[0]))],
        "my_gap_samples": my_gap_samples,
        "expression_habits": expr_samples,
        "ja_corrections": ja_book,
        "recent_sessions": recent_sessions,
        "counterparty_patterns": sorted(cp_by_person.values(), key=lambda x: -x["count"])[:10],
    }
