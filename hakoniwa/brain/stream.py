"""聊天的类型化事件流（2026-11-08）：把一轮结果的两次快照之差变成 delta / tool / item / done / error 事件。
网页、iOS 以后都吃这一条流；快照事件 run 照旧发，老客户端不受影响。建议和叩问是结构化事件，不靠正文约定格式。"""

from __future__ import annotations

import json
from typing import Any

EVENT_KEYS = ("status", "steps", "tokens_in", "tokens_out", "error", "model", "answer")


def _text_of(run: dict[str, Any] | None) -> str:
    if not run:
        return ""
    live = run.get("live") or {}
    return str(run.get("answer") or live.get("partial_text") or "")


def _item_sig(i: dict[str, Any]) -> tuple[Any, ...]:
    ex = i.get("exec") or {}
    return (i.get("status"), i.get("revision"), ex.get("state"), ex.get("processing_status"), i.get("result"))


def diff_events(prev: dict[str, Any] | None, cur: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """prev 是上一次快照（None 表示刚开始），cur 是这一次。返回要发的事件，按先后。"""
    out: list[tuple[str, dict[str, Any]]] = []
    run_id = cur.get("id")
    # 正文增量
    before, after = _text_of(prev), _text_of(cur)
    if after != before:
        if after.startswith(before):
            out.append(("delta", {"run": run_id, "text": after[len(before):], "offset": len(before)}))   # offset：客户端按它拼，快照先到时不会重复
        else:
            out.append(("delta", {"run": run_id, "text": after, "reset": True}))
    # 工具：tool_log 只增不减；phase=tool 时还有正在跑的那个
    plog = list((prev or {}).get("tool_log") or [])
    clog = list(cur.get("tool_log") or [])
    for entry in clog[len(plog):]:
        out.append(("tool", {"run": run_id, "name": entry.get("name"), "label": entry.get("label"), "ok": entry.get("ok", True), "step": entry.get("step"), "done": True}))
    live = cur.get("live") or {}
    plive = (prev or {}).get("live") or {}
    if live.get("phase") == "tool" and live.get("active_tool") and live.get("active_tool") != plive.get("active_tool"):
        at = live["active_tool"]
        out.append(("tool", {"run": run_id, "name": at.get("name"), "label": at.get("label"), "step": at.get("step"), "done": False}))
    # 事项：新出现的或状态/版本变了的；叩问另发 ask 事件，客户端想做成内联芯片就有结构可用
    pitems = {i["id"]: i for i in (prev or {}).get("items") or [] if isinstance(i, dict) and "id" in i}
    for i in cur.get("items") or []:
        if not isinstance(i, dict) or "id" not in i:
            continue
        old = pitems.get(i["id"])
        if old is None or _item_sig(old) != _item_sig(i):
            out.append(("item", {"run": run_id, "item": i}))
            if old is None and (i.get("action") or {}).get("type") == "inquire" and i.get("status") == "open":
                out.append(("ask", {"run": run_id, "item_id": i["id"], "title": i.get("title"), "why": i.get("why"),
                                    "options": list((i.get("action") or {}).get("options") or [])}))
            elif old is None and i.get("mode") == "done":
                out.append(("recorded", {"run": run_id, "item_id": i["id"], "title": i.get("title"), "result": i.get("result"), "can_undo": bool(i.get("can_undo"))}))
    # 结束
    status = cur.get("status")
    if status and status != "running" and (prev is None or prev.get("status") == "running"):
        if status == "failed":
            out.append(("error", {"run": run_id, "message": cur.get("error") or "这一轮没跑通"}))
        out.append(("done", {"run": run_id, **{k: cur.get(k) for k in EVENT_KEYS}}))
    return out


def sse(event: str, data: str) -> str:
    return f"event: {event}\ndata: {data}\n\n"


# ---- AG-UI 标准事件（2026-11-14）：`?protocol=ag-ui` 的订阅者拿到的是标准事件，不再混发 delta / tool 这些自定义名字 ----
# 同一次 run_id 的任何入口（整页、气泡、以后的原生端）按同一套事件就能跟：RUN_STARTED → 正文 TEXT_MESSAGE_* 与工具 TOOL_CALL_* 增量
# → STATE_SNAPSHOT（整轮快照，永远是真相，放在同一批增量的后面）→ RUN_FINISHED / RUN_ERROR。
# 事项、叩问、已记录这类 AG-UI 没有对应物的结构化事件走 CUSTOM（name 同上面的 item / ask / recorded）。
# 工具只送 id、名字、标签、成败；原始参数和返回值不进事件（见 agent_ui 的同一条规矩）。
AGUI_FINAL = ("RUN_FINISHED", "RUN_ERROR")


def agui_events(prev: dict[str, Any] | None, cur: dict[str, Any], state: dict[str, Any]) -> list[dict[str, Any]]:
    """prev / cur 同 diff_events；state 是订阅者自己的一个空 dict，函数在里面记「正文开了没有、哪些工具还开着」。"""
    run_id = str(cur.get("id"))
    thread = str(cur.get("root_id") or cur.get("thread_id") or run_id)
    out: list[dict[str, Any]] = []
    if not state.get("started"):
        state["started"] = True
        out.append({"type": "RUN_STARTED", "threadId": thread, "runId": run_id})
    msg = lambda: f"run-{run_id}-{state.get('msg', 0)}"   # noqa: E731
    tool_base = lambda d: f"run{run_id}-{d.get('step') or 0}-{d.get('name') or 'tool'}"   # noqa: E731
    open_tools: list[str] = state.setdefault("tools_open", [])
    seen_tool_counts: dict[str, int] = state.setdefault("tools_seen", {})

    def close_text() -> None:
        if state.get("open"):
            out.append({"type": "TEXT_MESSAGE_END", "messageId": msg()})
            state["open"] = False

    def close_open_tools() -> None:
        while open_tools:
            tid = open_tools.pop(0)
            out.append({"type": "TOOL_CALL_END", "toolCallId": tid})
            out.append({
                "type": "TOOL_CALL_RESULT",
                "messageId": f"{tid}-result",
                "toolCallId": tid,
                "role": "tool",
                "content": json.dumps({"ok": False, "aborted": True}, ensure_ascii=False),
            })

    for name, data in diff_events(prev, cur):
        if name == "delta":
            if data.get("reset"):   # 正文被重写（工具开始前的铺垫被收回）：关掉这一条，之后的字另开一条
                close_text()
                state["msg"] = state.get("msg", 0) + 1
            text = str(data.get("text") or "")
            if text:
                if not state.get("open"):
                    out.append({"type": "TEXT_MESSAGE_START", "messageId": msg(), "role": "assistant"})
                    state["open"] = True
                out.append({"type": "TEXT_MESSAGE_CONTENT", "messageId": msg(), "delta": text})
        elif name == "tool":
            base_id = tool_base(data)
            meta = {"label": data.get("label"), "step": data.get("step")}
            if not data.get("done"):
                idx = seen_tool_counts.get(base_id, 0)
                tid = base_id if idx == 0 else f"{base_id}-{idx}"
                if tid not in open_tools:
                    seen_tool_counts[base_id] = idx + 1
                    open_tools.append(tid)
                    out.append({"type": "TOOL_CALL_START", "toolCallId": tid, "toolCallName": str(data.get("name") or "tool"), "rawEvent": meta})
            else:
                matched = next((t for t in open_tools if t == base_id or t.startswith(f"{base_id}-")), None)
                if matched is not None:
                    tid = matched
                    open_tools.remove(matched)
                else:
                    idx = seen_tool_counts.get(base_id, 0)
                    tid = base_id if idx == 0 else f"{base_id}-{idx}"
                    seen_tool_counts[base_id] = idx + 1
                    out.append({"type": "TOOL_CALL_START", "toolCallId": tid, "toolCallName": str(data.get("name") or "tool"), "rawEvent": meta})
                out.append({"type": "TOOL_CALL_END", "toolCallId": tid})
                out.append({"type": "TOOL_CALL_RESULT", "messageId": f"{tid}-result", "toolCallId": tid, "role": "tool",
                            "content": json.dumps({"ok": bool(data.get("ok", True)), **{k: v for k, v in meta.items() if v is not None}}, ensure_ascii=False)})
        elif name in ("item", "ask", "recorded"):
            out.append({"type": "CUSTOM", "name": name, "value": data})
        elif name == "done":
            close_text()
            close_open_tools()
            if data.get("status") == "failed":
                out.append({"type": "RUN_ERROR", "message": str(data.get("error") or "这一轮没跑通")})
            else:
                out.append({"type": "RUN_FINISHED", "threadId": thread, "runId": run_id, "result": {"status": data.get("status")}})
        # name == "error"：RUN_ERROR 由 done 一并给出，不重复
    return out


def agui_sse(event: dict[str, Any]) -> str:
    return "event: message\ndata: " + json.dumps(event, ensure_ascii=False, default=str) + "\n\n"
