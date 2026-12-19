"""给虹夏的材料包要整份到得了她手里。

她那边的 repeat_guard 插件对过长的只读结果只留头尾。2026-11-18 查实：上下文包线上约 8.8 万字、
摆台面的材料包约 6 万字，她那边的上限分别是 16000 和 6000，截完只剩 13% 和 7%。被截掉的中间正好是她对他的理解、
思考层的速写、他的反应、经验和挂念，她手里只剩足迹坐标和项目摘要。各个会话往包里加栏目时没人量过总长。

做法：每个包有一个预算，比她那边的上限小一截；超了就按固定顺序瘦身，先去掉最不值得占地方的明细，
瘦过哪几处、去哪取全文写在包里的 slimmed；还超就把排在最后的整栏换成一句去哪取。
tests/test_pack_fits.py 守两件事：包不超过预算；预算留够余量、不超过她那边的上限。
往包里加栏目的人不用再算总长，但要想清楚它排在瘦身顺序的哪一位。
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Sequence
from typing import Any

# 压紧后的 JSON 字数预算（2026-11-23 repeat_guard 退役后放宽至 96,000，保留超长兜底瘦身防上下文暴涨）。
PACK_BUDGET = 96000          # 上下文包和摆台面的材料包共用
GUARD_HEADROOM = 1.25

Step = Callable[[dict[str, Any]], "str | None"]


def tight_len(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str))


def _clip(text: Any, n: int) -> str:
    s = str(text or "")
    return s if len(s) <= n else s[:n] + "…"


def slim_footprints(pack: dict[str, Any]) -> str | None:
    """足迹：连着停在同一个地方的并成一行，去掉经纬度和来源。坐标给不了她判断，地名和时间才有用。"""
    rhythm = pack.get("rhythm")
    feet = rhythm.get("footprints") if isinstance(rhythm, dict) else None
    if not isinstance(feet, dict):
        return None
    changed = False
    new_feet = dict(feet)
    for day in ("today", "yesterday"):
        points = feet.get(day)
        if not isinstance(points, list) or not points or not all(isinstance(p, dict) for p in points):
            continue
        merged: list[dict[str, Any]] = []
        for p in points:
            name = (p.get("place_name") or "").strip()
            if not name:
                # 坐标已裁掉，保留空地名行只会在停留之间插幽灵噪声并打断同名合并
                changed = True
                continue
            if merged and merged[-1]["place_name"] == name:
                merged[-1]["departed_at"] = p.get("departed_at") or p.get("at") or merged[-1].get("departed_at")
                changed = True
            else:
                merged.append({"place_name": name, "at": p.get("at"), "departed_at": p.get("departed_at")})
                if len(p) != 3 or p.get("place_name") != name:
                    changed = True
        new_feet[day] = merged
    if not changed:
        return None
    pack["rhythm"] = {**rhythm, "footprints": new_feet}
    return "rhythm.footprints：连着的同一个地方并成了一行，没带坐标；某一天完整的时间线带 day='YYYY-MM-DD' 再读一次"


_HEALTH_ALWAYS = ("睡眠", "步数")


def slim_health(pack: dict[str, Any]) -> str | None:
    """健康：只留有明显波动、有变化方向、数据不全的，和睡眠、步数。其余三十来项平常的数不占地方。"""
    rhythm = pack.get("rhythm")
    health = rhythm.get("health") if isinstance(rhythm, dict) else None
    metrics = health.get("metrics") if isinstance(health, dict) else None
    if not isinstance(metrics, list) or not all(isinstance(m, dict) for m in metrics):
        return None
    kept = [m for m in metrics if m.get("anomaly") or m.get("shift") or m.get("partial") or m.get("kind") in _HEALTH_ALWAYS]
    if len(kept) == len(metrics):
        return None
    pack["rhythm"] = {**rhythm, "health": {**health, "metrics": kept, "metrics_ordinary_left_out": len(metrics) - len(kept)}}
    return "rhythm.health.metrics：只留了有波动的和睡眠、步数；其余平常的数用 hakoniwa_nijika_recall 查健康"


_RECORDING_META = ("on_date", "lang", "speaker_basis", "dropped", "chars")


def slim_recording_meta(pack: dict[str, Any]) -> str | None:
    """录音每段只留时间、设备、说话人、摘要和摘录。两天三十几段时，光这些附带字段就有几千字。"""
    rec = pack.get("recordings")
    items = rec.get("items") if isinstance(rec, dict) else None
    if not isinstance(items, list) or not any(isinstance(r, dict) and any(k in r for k in _RECORDING_META) for r in items):
        return None
    pack["recordings"] = {**rec, "items": [
        {k: v for k, v in r.items() if k not in _RECORDING_META and not (k == "flagged" and not v)} if isinstance(r, dict) else r for r in items]}
    return "recordings.items：每段只留时间、设备、说话人、摘要和摘录"


def slim_excerpts(n: int) -> Step:
    """录音摘录和饭耳整理截到 n 字。原文本来就不在包里，要看全文是带 day 再读一次。"""

    def step(pack: dict[str, Any]) -> str | None:
        rec = pack.get("recordings")
        if not isinstance(rec, dict):
            return None
        changed = False
        new_rec = dict(rec)
        for name in ("items", "fanear"):
            rows = rec.get(name)
            if not isinstance(rows, list):
                continue
            new_rows = []
            for r in rows:
                if isinstance(r, dict) and isinstance(r.get("excerpt"), str) and len(r["excerpt"]) > n + 1:
                    r = {**r, "excerpt": _clip(r["excerpt"], n)}
                    changed = True
                new_rows.append(r)
            new_rec[name] = new_rows
        if not changed:
            return None
        pack["recordings"] = new_rec
        return f"recordings：每段摘录只留开头 {n} 字；某一天的转写原文带 day='YYYY-MM-DD' 再读一次"

    return step


def _total_len(pack: dict[str, Any], notes: list[str]) -> int:
    return tight_len({**pack, "slimmed": notes}) if notes else tight_len(pack)


def fit(pack: dict[str, Any], budget: int, steps: Sequence[Step], droppable: Sequence[tuple[str, str]] = ()) -> dict[str, Any]:
    """超预算时依次瘦身，还超就从 droppable 的第一个起把整栏换成一句去哪取。瘦过什么写进 slimmed。没超预算原样返回。"""
    if tight_len(pack) <= budget:
        return pack
    pack = dict(pack)
    notes: list[str] = []
    for step in steps:
        cand = copy.deepcopy(pack)
        hint = step(cand)
        if hint:
            next_notes = [*notes, hint]
            # 只有确实缩小总字节数才采纳该瘦身步，避免 slimmed 说明本身把包撑得更大
            if _total_len(cand, next_notes) < _total_len(pack, notes):
                pack = cand
                notes = next_notes
        if _total_len(pack, notes) <= budget:
            break
    for name, where in droppable:
        if _total_len(pack, notes) <= budget:
            break
        if name in pack:
            cand = dict(pack)
            cand[name] = {"left_out": where}
            next_notes = [*notes, f"{name}：这次整栏没放。{where}"]
            if _total_len(cand, next_notes) < _total_len(pack, notes):
                pack = cand
                notes = next_notes
    if notes:
        pack["slimmed"] = notes
    return pack
