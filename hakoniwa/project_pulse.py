"""全活跃项目脉络（年轮 /v1/project-pulse 单一出处，2026-11-23）。

统一为观测台（observatory）、项目底册抽屉（cellar）与虹夏上下文（nijika_mcp）提供
外部 AI 对话与年轮事实聚合出的各项目推进脉络、暴露欠缺、待办下一步与交互闭环：
- 60 秒内存热缓存，避免同屏多次请求；
- 年轮连不上或未配置时诚实返回 ok=False + unavailable，绝不假装空结果；
- 过滤非工程类元项目（如「用户画像与偏好」），保留全部真实工作/研发活跃项目。
"""

from __future__ import annotations

import logging
import time
from typing import Any

from .nenrin import NenrinClient, NenrinError

log = logging.getLogger("hakoniwa.project_pulse")

CACHE_TTL_SEC = 60.0
_CACHE: dict[tuple[int, int, int], tuple[float, dict[str, Any]]] = {}

# 年轮里用于画像/偏好等元分类的项目不作为独立工程项目展示在「项目」看板里
NON_PROJECT_NAMES = frozenset({"用户画像与偏好", "个人资源"})


def clear_cache() -> None:
    _CACHE.clear()


def _clip(text: Any, n: int = 120) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


async def fetch(
    nenrin: NenrinClient | None,
    *,
    days: int = 14,
    limit: int = 30,
    force: bool = False,
) -> dict[str, Any]:
    """拉取年轮全项目脉络；失败或未配置时返回 ok=False + unavailable。"""
    if nenrin is None:
        return {"ok": False, "unavailable": "年轮未连接", "sampled_at": None, "projects": []}
    key = (id(nenrin), int(days), int(limit))
    now_m = time.monotonic()
    if not force:
        hit = _CACHE.get(key)
        if hit is not None and (now_m - hit[0]) < CACHE_TTL_SEC:
            return hit[1]
    try:
        raw = await nenrin.project_pulse(days=days, limit=limit, include_pending=True)
    except (NenrinError, Exception) as exc:  # noqa: BLE001
        log.warning("fetch nenrin project-pulse failed: %s", exc)
        return {
            "ok": False,
            "unavailable": "年轮项目脉络暂不可读",
            "sampled_at": None,
            "projects": [],
        }
    projects = [p for p in (raw.get("projects") or []) if isinstance(p, dict)]
    out = {
        "ok": True,
        "unavailable": "",
        "sampled_at": raw.get("sampled_at"),
        "window_days": int(raw.get("window_days") or days),
        "totals": raw.get("totals") or {},
        "projects": projects,
    }
    _CACHE[key] = (now_m, out)
    return out


def match_project(
    pulse_data: dict[str, Any] | None,
    canonical_name: str,
    aliases: list[str] | tuple[str, ...] = (),
) -> dict[str, Any] | None:
    """按项目规范名或别名（不区分大小写）找到对应的年轮脉络项。"""
    if not isinstance(pulse_data, dict) or not pulse_data.get("ok"):
        return None
    wanted = {x.strip().lower() for x in [canonical_name, *aliases] if x and str(x).strip()}
    if not wanted:
        return None
    for p in pulse_data.get("projects") or []:
        if not isinstance(p, dict):
            continue
        names = {str(p.get("project") or "").strip().lower()}
        for a in p.get("aliases") or []:
            if a:
                names.add(str(a).strip().lower())
        if wanted & names:
            return p
    return None


def is_display_project(entry: dict[str, Any]) -> bool:
    name = str(entry.get("project") or "").strip()
    return bool(name) and name not in NON_PROJECT_NAMES


def compact_for_nijika(
    pulse_data: dict[str, Any] | None,
    *,
    max_projects: int = 12,
) -> dict[str, Any]:
    """压成适合进 hakoniwa_nijika_context 的全项目近期脉络（含欠缺、下一步和 Vibe Coding 交互闭环）。"""
    if not isinstance(pulse_data, dict) or not pulse_data.get("ok"):
        return {
            "unavailable": (pulse_data or {}).get("unavailable") or "年轮项目脉络暂不可读",
            "sampled_at": None,
            "projects": [],
        }
    items: list[dict[str, Any]] = []
    for p in pulse_data.get("projects") or []:
        if not isinstance(p, dict) or not is_display_project(p):
            continue
        fails = [_clip(x.get("text"), 140) for x in (p.get("open_failures") or [])[:4] if isinstance(x, dict)]
        nexts = [_clip(x.get("text"), 140) for x in (p.get("open_next") or [])[:4] if isinstance(x, dict)]
        vers = [_clip(x.get("text"), 120) for x in (p.get("recent_verified") or [])[:3] if isinstance(x, dict)]
        arcs = [
            {
                "at": str(a.get("at") or "")[:16],
                "user_said": _clip(a.get("user_said"), 150),
                "model_before": _clip(a.get("assistant_context"), 130) if a.get("assistant_context") else "",
            }
            for a in (p.get("recent_arcs") or [])[:4]
            if isinstance(a, dict) and a.get("user_said")
        ]
        items.append({
            "project": str(p.get("project") or ""),
            "status": str(p.get("status") or "active"),
            "last_activity_at": p.get("last_activity_at"),
            "open_failures": fails,
            "open_next": nexts,
            "recent_verified": vers,
            "recent_arcs": arcs,
        })
        if len(items) >= max_projects:
            break
    return {
        "sampled_at": pulse_data.get("sampled_at"),
        "window_days": pulse_data.get("window_days", 14),
        "projects": items,
        "note": (
            "来自年轮的近两周全部活跃项目真实脉络（含 T3/外部 AI 对话闭环、待办下一步与近期避坑经验；"
            "open_failures 仅为近期踩坑教训参考，不等同于未修故障）。"
            "既可用于梳理 Vibe Coding 主线与『想要 vs 表达的出入』，也可对授权项目直接派活推进。"
        ),
    }


def format_sheet_items(entry: dict[str, Any] | None) -> list[dict[str, Any]]:
    """转为 cellar 项目抽屉可展示的人话条目列表（下一步 → 近期对话闭环 → 最近推进 → 近期避坑经验）。"""
    if not isinstance(entry, dict):
        return []
    out: list[dict[str, Any]] = []
    for n in (entry.get("open_next") or [])[:6]:
        if not isinstance(n, dict):
            continue
        out.append({
            "id": f"pulse-next-{n.get('id', '')}",
            "kind": "note",
            "title": _clip(n.get("text"), 160),
            "subtitle": "下一步待推进",
            "amount": None,
            "at": str(n.get("evidence_date") or n.get("created_at") or "")[:16],
        })
    for a in (entry.get("recent_arcs") or [])[:6]:
        if not isinstance(a, dict) or not a.get("user_said"):
            continue
        ctx = _clip(a.get("assistant_context"), 110) if a.get("assistant_context") else ""
        sub = f"对话推进（接续：{ctx}）" if ctx else "对话推进原话"
        out.append({
            "id": f"pulse-arc-{a.get('id', '')}",
            "kind": "note",
            "title": _clip(a.get("user_said"), 160),
            "subtitle": sub,
            "amount": None,
            "at": str(a.get("at") or "")[:16],
        })
    for v in (entry.get("recent_verified") or [])[:4]:
        if not isinstance(v, dict):
            continue
        out.append({
            "id": f"pulse-ver-{v.get('id', '')}",
            "kind": "note",
            "title": _clip(v.get("text"), 160),
            "subtitle": "近期已验证推进",
            "amount": None,
            "at": str(v.get("evidence_date") or v.get("created_at") or "")[:16],
        })
    for f in (entry.get("open_failures") or [])[:6]:
        if not isinstance(f, dict):
            continue
        out.append({
            "id": f"pulse-fail-{f.get('id', '')}",
            "kind": "note",
            "title": _clip(f.get("text"), 160),
            "subtitle": "近期避坑经验 · " + ("待审发现" if f.get("source") == "candidate" else "已记入年轮"),
            "amount": None,
            "at": str(f.get("evidence_date") or f.get("created_at") or "")[:16],
        })
    return out
