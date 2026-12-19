"""对话耗时统计唯一出处（2026-11-22 架构整改阶段 2.1 / 评分表 E1）。

从 `nijika_inbox`（及关联 `butler_runs`）按步数分桶输出总耗时、排队、首条进度、首字可见、
模型调用次数、工具耗时与按模型分布。CLI `hakoniwa chat-timing` 与后续评测均调用此处。
"""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any

import asyncpg


def _percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    xs = sorted(values)
    if len(xs) == 1:
        return xs[0]
    k = (len(xs) - 1) * p
    lo = math.floor(k)
    hi = math.ceil(k)
    if lo == hi:
        return xs[lo]
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def _bucket_of(steps: int | None) -> str:
    s = int(steps or 0)
    if s <= 2:
        return "1-2"
    if s <= 5:
        return "3-5"
    return "6+"


def _parse_timing(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    return {}


def _round_opt(val: float | None, digits: int = 2) -> float | None:
    return None if val is None else round(val, digits)


_TURN_SQL = """
    SELECT i.id, i.created_at,
           extract(epoch FROM i.replied_at - i.created_at) AS total_s,
           extract(epoch FROM i.replied_at - i.claimed_at) AS exec_s,
           extract(epoch FROM i.claimed_at - i.created_at) AS wait_s,
           i.timing, r.steps
      FROM nijika_inbox i
      LEFT JOIN butler_runs r ON r.id = i.run_id
     WHERE i.task_kind = 'user_chat'
       AND i.replied_at IS NOT NULL AND i.claimed_at IS NOT NULL
"""


async def summarize_chat_timing(conn: asyncpg.Connection, *, days: int = 7) -> dict[str, Any]:
    """CLI 保留所有来源的近 days 天总览。"""
    days = max(1, min(int(days), 365))
    rows = await conn.fetch(
        _TURN_SQL + " AND i.created_at > now() - ($1::int * interval '1 day') ORDER BY i.created_at DESC",
        days,
    )
    return {"days": days, **summarize_rows(rows)}


async def owner_turns(conn: asyncpg.Connection, since: datetime, until: datetime) -> list[asyncpg.Record]:
    """反馈只看本窗口内发起并已完成的本人回合，不把外部入口的耗时归给本人。"""
    return await conn.fetch(
        _TURN_SQL + """ AND r.trigger = 'owner' AND i.created_at > $1 AND i.replied_at <= $2
                        ORDER BY i.created_at DESC, i.id DESC""",
        since, until,
    )


def summarize_rows(rows: list[asyncpg.Record], *, tool_limit: int | None = 15) -> dict[str, Any]:
    totals: list[float] = []
    waits: list[float] = []
    waited_gt_2s = 0
    first_prog_all: list[float] = []
    first_vis_all: list[float] = []
    api_calls_all: list[float] = []
    tool_turn_first_prog: list[float] = []
    timed_n = 0

    bucket_data: dict[str, dict[str, list[float]]] = {
        b: {"total_s": [], "exec_s": [], "first_progress_ms": [], "first_visible_ms": [], "api_calls": []}
        for b in ("1-2", "3-5", "6+")
    }
    tool_ms: dict[str, list[float]] = defaultdict(list)
    tool_counts: Counter[str] = Counter()
    first_tool_12: Counter[str] = Counter()
    turns_12_with_tools = 0
    model_totals: dict[str, list[float]] = defaultdict(list)

    for row in rows:
        tot = max(0.0, float(row["total_s"] or 0.0))
        exe = max(0.0, float(row["exec_s"] or 0.0))
        wt = max(0.0, float(row["wait_s"] or 0.0))
        totals.append(tot)
        waits.append(wt)
        if wt > 2.0:
            waited_gt_2s += 1

        timing = _parse_timing(row["timing"])
        bname = _bucket_of(row["steps"])
        bd = bucket_data[bname]
        bd["total_s"].append(tot)
        bd["exec_s"].append(exe)

        has_timing = False
        fp = timing.get("first_progress_ms")
        if isinstance(fp, (int, float)) and not isinstance(fp, bool):
            fp_f = max(0.0, float(fp))
            first_prog_all.append(fp_f)
            bd["first_progress_ms"].append(fp_f)
            has_timing = True
        fv = timing.get("first_visible_ms")
        if isinstance(fv, (int, float)) and not isinstance(fv, bool):
            fv_f = max(0.0, float(fv))
            first_vis_all.append(fv_f)
            bd["first_visible_ms"].append(fv_f)
            has_timing = True
        ac = timing.get("api_calls")
        if isinstance(ac, (int, float)) and not isinstance(ac, bool):
            ac_f = max(0.0, float(ac))
            api_calls_all.append(ac_f)
            bd["api_calls"].append(ac_f)
            has_timing = True
        mdl = str(timing.get("served_model") or "").strip()
        if mdl:
            model_totals[mdl].append(tot)
            has_timing = True

        tools = timing.get("tools")
        if isinstance(tools, list) and tools:
            has_timing = True
            if isinstance(fp, (int, float)) and not isinstance(fp, bool):
                tool_turn_first_prog.append(max(0.0, float(fp)))
            first_name = ""
            for t in tools:
                if not isinstance(t, dict):
                    continue
                tn = str(t.get("name") or t.get("tool") or "").strip()
                if not tn:
                    continue
                if not first_name:
                    first_name = tn
                tool_counts[tn] += 1
                tms = t.get("ms")
                if isinstance(tms, (int, float)) and not isinstance(tms, bool):
                    tool_ms[tn].append(max(0.0, float(tms)))
            if bname == "1-2" and first_name:
                turns_12_with_tools += 1
                first_tool_12[first_name] += 1

        if has_timing:
            timed_n += 1

    buckets_out = []
    for b in ("1-2", "3-5", "6+"):
        bd = bucket_data[b]
        buckets_out.append({
            "bucket": b,
            "n": len(bd["total_s"]),
            "p50_s": _round_opt(_percentile(bd["total_s"], 0.5)),
            "p90_s": _round_opt(_percentile(bd["total_s"], 0.9)),
            "exec_p50_s": _round_opt(_percentile(bd["exec_s"], 0.5)),
            "exec_p90_s": _round_opt(_percentile(bd["exec_s"], 0.9)),
            "first_progress_p50_ms": _round_opt(_percentile(bd["first_progress_ms"], 0.5), 0),
            "first_visible_p50_ms": _round_opt(_percentile(bd["first_visible_ms"], 0.5), 0),
            "api_calls_p50": _round_opt(_percentile(bd["api_calls"], 0.5), 1),
        })

    tools_out = []
    for tn, cnt in tool_counts.most_common(tool_limit):
        ms_list = tool_ms.get(tn, [])
        tools_out.append({
            "name": tn,
            "count": cnt,
            "first_in_1_2": first_tool_12.get(tn, 0),
            "p50_ms": _round_opt(_percentile(ms_list, 0.5), 0),
            "p90_ms": _round_opt(_percentile(ms_list, 0.9), 0),
        })

    models_out = [
        {
            "model": mdl,
            "n": len(vals),
            "p50_s": _round_opt(_percentile(vals, 0.5)),
            "p90_s": _round_opt(_percentile(vals, 0.9)),
        }
        for mdl, vals in sorted(model_totals.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    ]

    return {
        "n": len(totals),
        "timed_n": timed_n,
        "p50_s": _round_opt(_percentile(totals, 0.5)),
        "p90_s": _round_opt(_percentile(totals, 0.9)),
        "wait90_s": _round_opt(_percentile(waits, 0.9)),
        "waited_gt_2s": waited_gt_2s,
        "first_progress_p50_ms": _round_opt(_percentile(first_prog_all, 0.5), 0),
        "first_progress_p90_ms": _round_opt(_percentile(first_prog_all, 0.9), 0),
        "tool_turn_first_progress_p50_ms": _round_opt(_percentile(tool_turn_first_prog, 0.5), 0),
        "first_visible_p50_ms": _round_opt(_percentile(first_vis_all, 0.5), 0),
        "first_visible_p90_ms": _round_opt(_percentile(first_vis_all, 0.9), 0),
        "api_calls_p50": _round_opt(_percentile(api_calls_all, 0.5), 1),
        "turns_1_2_with_tools": turns_12_with_tools,
        "buckets": buckets_out,
        "tools": tools_out,
        "models": models_out,
    }


def _fmt(v: float | int | None, unit: str = "") -> str:
    if v is None:
        return "-"
    if isinstance(v, float) and v.is_integer():
        return f"{int(v)}{unit}"
    return f"{v}{unit}"


def format_chat_timing(report: dict[str, Any]) -> str:
    lines = [
        f"对话耗时统计（近 {report['days']} 天，共 {report['n']} 句，其中含埋点 {report['timed_n']} 句）",
        (
            f"总览: p50={_fmt(report['p50_s'], 's')}  p90={_fmt(report['p90_s'], 's')}  "
            f"排队p90={_fmt(report['wait90_s'], 's')}  领走前等>2s={report['waited_gt_2s']} 句"
        ),
        (
            f"埋点: 首条进度p50={_fmt(report['first_progress_p50_ms'], 'ms')}（调工具轮p50={_fmt(report['tool_turn_first_progress_p50_ms'], 'ms')}）  "
            f"首字可见p50={_fmt(report['first_visible_p50_ms'], 'ms')}  p90={_fmt(report['first_visible_p90_ms'], 'ms')}  "
            f"模型来回p50={_fmt(report['api_calls_p50'])}"
        ),
        "",
        "| 步数分桶 | 句数 | 总耗时 p50 | 总耗时 p90 | 执行 p50 | 首条进度 p50 | 首字可见 p50 | 模型来回 p50 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for b in report["buckets"]:
        lines.append(
            f"| {b['bucket']} | {b['n']} | {_fmt(b['p50_s'], 's')} | {_fmt(b['p90_s'], 's')} | "
            f"{_fmt(b['exec_p50_s'], 's')} | {_fmt(b['first_progress_p50_ms'], 'ms')} | "
            f"{_fmt(b['first_visible_p50_ms'], 'ms')} | {_fmt(b['api_calls_p50'])} |"
        )
    if report["tools"]:
        lines += [
            "",
            f"工具耗时前 15（1-2 步中含工具共 {report['turns_1_2_with_tools']} 轮）：",
            "| 工具 | 次数 | 1-2步首调 | p50 | p90 |",
            "|---|---:|---:|---:|---:|",
        ]
        for t in report["tools"]:
            lines.append(
                f"| {t['name']} | {t['count']} | {t['first_in_1_2']} | {_fmt(t['p50_ms'], 'ms')} | {_fmt(t['p90_ms'], 'ms')} |"
            )
    if report["models"]:
        lines += [
            "",
            "按模型分布：",
            "| 模型 | 句数 | p50 | p90 |",
            "|---|---:|---:|---:|",
        ]
        for m in report["models"]:
            lines.append(f"| {m['model']} | {m['n']} | {_fmt(m['p50_s'], 's')} | {_fmt(m['p90_s'], 's')} |")
    return "\n".join(lines)
