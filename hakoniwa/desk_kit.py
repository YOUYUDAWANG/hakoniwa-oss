"""主页手头工具组件库：固定类型 + JSON 规格，宿主原生渲染。

产品线（2026-11-14）：主页不是让模型现编 HTML iframe，而是选库里的类型、填今天的内容。
自由 HTML 只进自留地 library；desk 必须带 widget_type，且同时最多一块。
"""

from __future__ import annotations

import json
import re
from typing import Any

WIDGET_TYPES = frozenset({"checklist", "countdown"})
MAX_DESK_TOOLS = 1
MAX_CHECKLIST_ITEMS = 24
MAX_TITLE_LEN = 40
MAX_LABEL_LEN = 80
MAX_NOTE_LEN = 60
MAX_COUNTDOWN_SECONDS = 24 * 3600
ID_PAT = re.compile(r"^[a-zA-Z0-9_.-]{1,32}$")

DESK_KIT_GUIDE = """【主页：先排好主句文字，少做清单组件】
氛围（日期/音乐）程序已有。「今天一件事」写在台面主句：短标题 + 分段说明（地址、时间、怎么付、要买什么分行写）。
多数情况排好字就够用，不要为代买/行程自动生成 checklist——他 2026-11-14 说清单难看，文字排版就行。
只有他明确说「要勾选」「倒计时」这类现场反复点的操作，才用 hakoniwa_nijika_sanctuary create/update：
  placement="desk"，widget_type="checklist" 或 "countdown"，widget_spec=对应 JSON（见下）。
不要写 code_html 占主页；自由 HTML 只能 placement="library"。做完或他不用了改 library 收起。
同一件事不要主句一大段说明又再摆一块清单。

【checklist】仅当他要现场勾。例：
{"title":"今天代买","items":[{"id":"towel","label":"毛巾","note":"","qty":"2"}],"allow_add":false}
【countdown】例：{"title":"番茄钟","seconds":1500,"label":"专注 25 分钟"}

先 op=design 可再读。更新先 get 同 slug。规则用于实现，不要向他复述。
"""


class DeskKitError(ValueError):
    """组件规格或主页门禁失败。"""


def _clip(text: Any, limit: int) -> str:
    return str(text or "").strip()[:limit]


def _parse_spec(raw: Any) -> dict[str, Any]:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8")
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise DeskKitError("widget_spec 必须是合法 JSON 对象") from exc
        if not isinstance(data, dict):
            raise DeskKitError("widget_spec 必须是 JSON 对象")
        return data
    raise DeskKitError("widget_spec 类型不对")


def normalize_widget_type(value: str | None) -> str | None:
    if value is None:
        return None
    t = str(value).strip().lower()
    if not t:
        return None
    if t not in WIDGET_TYPES:
        raise DeskKitError(f"widget_type 只支持 {', '.join(sorted(WIDGET_TYPES))}")
    return t


def validate_widget_spec(widget_type: str, raw_spec: Any) -> dict[str, Any]:
    """校验并清洗规格；返回可落库的 dict。"""
    wtype = normalize_widget_type(widget_type)
    if not wtype:
        raise DeskKitError("主页组件必须带 widget_type")
    spec = _parse_spec(raw_spec)
    title = _clip(spec.get("title"), MAX_TITLE_LEN)
    if not title:
        raise DeskKitError("widget_spec.title 不能为空")

    if wtype == "checklist":
        items_in = spec.get("items")
        if not isinstance(items_in, list) or not items_in:
            raise DeskKitError("checklist 至少要有一条 items")
        if len(items_in) > MAX_CHECKLIST_ITEMS:
            raise DeskKitError(f"checklist 最多 {MAX_CHECKLIST_ITEMS} 条")
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for i, row in enumerate(items_in):
            if not isinstance(row, dict):
                raise DeskKitError(f"items[{i}] 必须是对象")
            iid = _clip(row.get("id") or f"i{i+1}", 32)
            if not ID_PAT.match(iid):
                raise DeskKitError(f"items[{i}].id 仅允许英数、下划线、短横线与点")
            if iid in seen:
                raise DeskKitError(f"items 里 id 重复：{iid}")
            seen.add(iid)
            label = _clip(row.get("label") or row.get("name"), MAX_LABEL_LEN)
            if not label:
                raise DeskKitError(f"items[{i}].label 不能为空")
            note = _clip(row.get("note"), MAX_NOTE_LEN)
            qty_raw = row.get("qty")
            qty = None
            if qty_raw is not None and str(qty_raw).strip() != "":
                qty = _clip(qty_raw, 16)
            items.append({"id": iid, "label": label, "note": note, "qty": qty})
        return {
            "title": title,
            "items": items,
            "allow_add": bool(spec.get("allow_add", False)),
        }

    # countdown
    try:
        seconds = int(spec.get("seconds"))
    except (TypeError, ValueError) as exc:
        raise DeskKitError("countdown.seconds 必须是整数秒") from exc
    if seconds < 1 or seconds > MAX_COUNTDOWN_SECONDS:
        raise DeskKitError(f"countdown.seconds 须在 1～{MAX_COUNTDOWN_SECONDS}")
    label = _clip(spec.get("label"), MAX_LABEL_LEN)
    out: dict[str, Any] = {"title": title, "seconds": seconds}
    if label:
        out["label"] = label
    return out


def kit_placeholder_html(widget_type: str) -> str:
    return f"<!-- desk-kit:{widget_type} -->"


def is_kit_creation(row: dict[str, Any] | None) -> bool:
    if not row:
        return False
    return bool(normalize_widget_type(row.get("widget_type")))


async def enforce_desk_placement(
    conn: Any,
    *,
    placement: str,
    widget_type: str | None,
    exclude_id: int | None = None,
) -> None:
    """主页放置：desk 必须是库组件；若主页槽位已有旧工具，自动收回到 library，不再抛错卡住模型。"""
    if placement != "desk":
        return
    if not widget_type:
        raise DeskKitError(
            "主页只接受组件库类型（checklist / countdown）。"
            "自由 HTML 请用 placement=library；或补上 widget_type 与 widget_spec。"
        )
    normalize_widget_type(widget_type)  # raise if bad
    if exclude_id is None:
        await conn.execute(
            "UPDATE sanctuary_creations SET placement = 'library', updated_at = now() WHERE placement = 'desk'"
        )
    else:
        await conn.execute(
            """
            UPDATE sanctuary_creations SET placement = 'library', updated_at = now()
            WHERE placement = 'desk' AND id <> $1
            """,
            exclude_id,
        )
