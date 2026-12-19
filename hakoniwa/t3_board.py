"""工坊全局状态板：把各台机器上的 T3 会话按「在跑 / 等你 / 已完成」三栏排好。

思路取自 kettu 的看板（features/board）：一眼看清哪些在干活、哪些卡在等人、哪些做完了。
这里只做分组，不发请求。状态只在这一个函数里算，前端照着 `lane` 字段画，不自己再判断。

- 每栏内部按机器分组，机器的在线状态取自同一次采样。
- 子代理会话挂在父会话下面。子会话在等你或在跑时，父会话跟着上浮到那一栏，并标明是子任务带上来的。
- 找不到父会话的子代理单独列出，标 `parent_missing`，不丢。
- 认不出的状态归到 `unknown`，不猜成已完成。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from . import status as _status

LANES: tuple[tuple[str, str], ...] = (
    ("running", "在跑"),
    ("waiting", "等你"),
    ("done", "已完成"),
)

_RUNNING = frozenset({"running", "starting", "queued", "preparing"})
_DONE = frozenset({"completed", "idle", "interrupted", "cancelled"})
_RANK = {"waiting": 3, "running": 2, "unknown": 1, "done": 0}

# 已完成一栏只留最近的这么多条，免得整页被历史会话占满。
DONE_LIMIT = 30


def classify(th: dict[str, Any]) -> tuple[str, str]:
    """返回 (lane, reason)。reason 是给人看的一句短话，说明为什么在这一栏。"""
    status = str(th.get("status") or "").strip().lower()
    pending = th.get("pending_request") if isinstance(th.get("pending_request"), dict) else None
    if pending or th.get("has_pending_request") or status == "waiting":
        kind = str((pending or {}).get("kind") or "").lower()
        if "approv" in kind or "permission" in kind:
            return "waiting", "等你批准"
        return "waiting", "等你回答"
    if status == "failed":
        if th.get("settled"):
            return "done", "出错（已处理）"
        return "waiting", "出错了，等你看"
    if status in _RUNNING:
        return "running", "排队中" if status == "queued" else ("准备中" if status in ("starting", "preparing") else "在跑")
    if th.get("has_actionable_plan") and not th.get("settled"):
        return "waiting", "方案等你定"
    if status in _DONE:
        if status == "interrupted":
            return "done", "被打断"
        if status == "cancelled":
            return "done", "已取消"
        return "done", "已收尾" if th.get("settled") else "做完了"
    return "unknown", f"状态未知（{status}）" if status else "状态未知"


def _key(th: dict[str, Any]) -> tuple[str, str]:
    return (str(th.get("environment_id") or ""), str(th.get("thread_id") or ""))


def _ago(iso: str, now: datetime | None) -> str:
    if not iso or now is None:
        return ""
    try:
        t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if t.tzinfo is None:
        return ""
    return _status.ago(now - t)


def _item(th: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    lane, reason = classify(th)
    pending = th.get("pending_request") if isinstance(th.get("pending_request"), dict) else None
    return {
        "thread_id": str(th.get("thread_id") or ""),
        "environment_id": str(th.get("environment_id") or ""),
        "environment_label": str(th.get("environment_label") or ""),
        "title": str(th.get("title") or "未命名会话"),
        "project": str(th.get("project") or ""),
        "status": str(th.get("status") or ""),
        "lane": lane,
        "reason": reason,
        "question": str((pending or {}).get("prompt") or (pending or {}).get("title") or "")[:200],
        "provider_label": str(th.get("provider_label") or ""),
        "branch": str(th.get("branch") or ""),
        "latest_message": str(th.get("latest_message") or "")[:200],
        "last_error": str(th.get("last_error") or "")[:200],
        "updated_at": str(th.get("updated_at") or ""),
        "updated_ago": _ago(str(th.get("updated_at") or ""), now),
        "pinned": bool(th.get("pinned")),
        "is_subagent": bool(th.get("is_subagent")),
        "parent_missing": False,
        "lane_from_child": False,
        "children": [],
    }


def _machines(environment: dict[str, Any] | None, primary_reachable: bool, peers: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    env = environment if isinstance(environment, dict) else {}
    eid = str(env.get("id") or "")
    if eid:
        out[eid] = {"environment_id": eid, "label": str(env.get("label") or "家里电脑"), "online": bool(primary_reachable)}
    for p in peers or []:
        if not isinstance(p, dict):
            continue
        pid = str(p.get("environment_id") or "")
        if not pid or pid in out:
            continue
        out[pid] = {"environment_id": pid, "label": str(p.get("label") or pid), "online": bool(p.get("connected"))}
    return out


def build_board(
    threads: list[dict[str, Any]],
    subagents: list[dict[str, Any]] | None = None,
    *,
    environment: dict[str, Any] | None = None,
    primary_reachable: bool = False,
    peers: list[dict[str, Any]] | None = None,
    sampled_at: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """把一次采样里的顶层会话和子代理会话排成三栏看板。只用传进来的数据，不补不猜。"""
    machines = _machines(environment, primary_reachable, peers or [])

    parents: dict[tuple[str, str], dict[str, Any]] = {}
    order: list[dict[str, Any]] = []
    for th in threads or []:
        if not isinstance(th, dict) or not th.get("thread_id") or th.get("archived"):
            continue
        k = _key(th)
        if k in parents:
            continue
        it = _item(th, now)
        parents[k] = it
        order.append(it)

    # 同一台机器上按 id 找父会话；同 id 只在一台机器上出现时，也接受跨机挂靠。
    by_tid: dict[str, list[dict[str, Any]]] = {}
    for it in order:
        by_tid.setdefault(it["thread_id"], []).append(it)

    orphans: list[dict[str, Any]] = []
    seen_sub: set[tuple[str, str]] = set()
    for th in subagents or []:
        if not isinstance(th, dict) or not th.get("thread_id") or th.get("archived"):
            continue
        k = _key(th)
        if k in seen_sub or k in parents:
            continue
        seen_sub.add(k)
        child = _item(th, now)
        child["is_subagent"] = True
        ptid = str(th.get("parent_thread_id") or "")
        parent = parents.get((child["environment_id"], ptid))
        if parent is None and len(by_tid.get(ptid, [])) == 1:
            parent = by_tid[ptid][0]
        if parent is None:
            child["parent_missing"] = True
            orphans.append(child)
            continue
        parent["children"].append(child)

    for it in order:
        if not it["children"]:
            continue
        it["children"].sort(key=lambda c: (_RANK[c["lane"]], c["updated_at"]), reverse=True)
        top = max(it["children"], key=lambda c: _RANK[c["lane"]])
        if _RANK[top["lane"]] > _RANK[it["lane"]]:
            it["lane"] = top["lane"]
            it["lane_from_child"] = True
            it["reason"] = f"子任务{top['reason']}"

    items = order + orphans
    counts = {key: 0 for key, _ in LANES}
    counts["unknown"] = 0
    for it in items:
        counts[it["lane"]] += 1

    lanes_out: list[dict[str, Any]] = []
    for key, label in (*LANES, ("unknown", "状态未知")):
        lane_items = [it for it in items if it["lane"] == key]
        lane_items.sort(key=lambda it: (it["pinned"], it["updated_at"]), reverse=True)
        truncated = 0
        if key == "done" and len(lane_items) > DONE_LIMIT:
            truncated = len(lane_items) - DONE_LIMIT
            lane_items = lane_items[:DONE_LIMIT]
        groups: dict[str, dict[str, Any]] = {}
        for it in lane_items:
            eid = it["environment_id"]
            g = groups.get(eid)
            if g is None:
                m = machines.get(eid) or {
                    "environment_id": eid,
                    "label": it["environment_label"] or eid or "未知机器",
                    "online": None,
                }
                g = {**m, "items": []}
                groups[eid] = g
            g["items"].append(it)
        if key == "unknown" and not lane_items:
            continue
        lanes_out.append({
            "key": key,
            "label": label,
            "count": counts[key],
            "truncated": truncated,
            "machines": list(groups.values()),
        })

    return {
        "ok": True,
        "sampled_at": sampled_at,
        "primary_reachable": bool(primary_reachable),
        "counts": counts,
        "machines": list(machines.values()),
        "lanes": lanes_out,
    }
