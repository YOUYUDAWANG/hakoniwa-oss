"""主页手头工具组件库（Mini-PageKit）：预制声明式组件 + JSON 规格 + 双向状态回传，Web / iOS 原生同源渲染。

支持 6 类组件：
- checklist：可勾行动清单（支持 allow_add 现场临时加项）
- countdown：专注倒计时 / 番茄钟
- metrics：关键指标卡（大数字 + 增减趋势色标）
- compare：对比决策卡（2~4 个候选方案，点选即持久化偏好）
- schedule：今日节奏时间轴（按时段排布，点击标记完成）
- board：组合任务板（按当天任务在一块板里拼装 1~4 个异构块 + 底部快捷动作胶囊）

自由 HTML 只进自留地 library；主页 desk 必须带 widget_type，保证审美统一、无边框、双向状态跨端同步。
"""

from __future__ import annotations

import json
import re
from typing import Any

WIDGET_TYPES = frozenset({"checklist", "countdown", "metrics", "compare", "schedule", "board"})
BOARD_SECTION_TYPES = frozenset({"metrics", "checklist", "compare", "schedule", "note"})
METRIC_TONES = frozenset({"up", "down", "neutral"})
MAX_DESK_TOOLS = 1
MAX_CHECKLIST_ITEMS = 24
MAX_METRIC_ITEMS = 6
MAX_COMPARE_OPTIONS = 4
MAX_SCHEDULE_BLOCKS = 12
MAX_BOARD_SECTIONS = 4
MAX_ACTIONS = 3
MAX_TITLE_LEN = 48
MAX_SUBTITLE_LEN = 100
MAX_LABEL_LEN = 80
MAX_NOTE_LEN = 120
MAX_PROMPT_LEN = 240
MAX_COUNTDOWN_SECONDS = 24 * 3600
ID_PAT = re.compile(r"^[a-zA-Z0-9_.-]{1,32}$")
SAFE_URL_PAT = re.compile(r"^https?://[^\s]{3,500}$", re.I)

DESK_KIT_GUIDE = """【主页动态小组件（Mini-PageKit，Web 主页与 iOS 今天页同源渲染）】
普通一句话提醒继续排台面主句文字即可；当他今天有需要**现场勾选、比价选方案、盯关键指标、按时间推进或组合看多块信息**的任务时，用 `hakoniwa_nijika_sanctuary(op="create"|"update", placement="desk", widget_type=..., widget_spec=...)` 摆一块趁手小组件上主页。不要写 code_html 来占主页（自由 HTML 仍只放 `placement="library"`）。

支持 6 类 `widget_type`：
1. `checklist`：`{"title":"今天收尾","items":[{"id":"a","label":"发快递","note":"顺丰","qty":"2"}],"allow_add":true,"actions":[...]}`
2. `countdown`：`{"title":"专注 25 分钟","seconds":1500,"label":"把引言写完"}`
3. `metrics`：`{"title":"煤炉今日","items":[{"id":"rev","label":"净利","value":"¥18,400","delta":"+12%","tone":"up","hint":"5 单"}]}`
4. `compare`：`{"title":"挑耳机","options":[{"id":"a","title":"方案 A","badge":"推荐","price":"¥24,800","pros":["轻","降噪好"],"cons":["续航短"],"url":"https://..."}]}`
5. `schedule`：`{"title":"下午节奏","blocks":[{"id":"s1","time":"14:00","title":"组会","note":"带实验图"}]}`
6. `board`（最常用：把 1~4 块自由拼成今天专属任务板）：
   `{"title":"今天推进","subtitle":"三件大事","sections":[{"id":"m","type":"metrics","items":[...]},{"id":"c","type":"checklist","items":[...],"allow_add":true},{"id":"n","type":"note","text":"要点提醒"}],"actions":[{"id":"sync","label":"按现在进度帮我排下一步","prompt":"看我主页小组件最新勾选进度，帮我定下一步"}]}`

双向活态与局部刷新：
- 他在网页或 iPhone 上勾完条目、选定方案或加了新项后，状态会自动加密保存；你调 `get` 或 `list` 时会直接附带 `reader_state` 字段，能一眼看到他刚点过的最新状态。
- 原地刷新指标或小改内容时传 `op='update'` + `patch=True`，只改传入的字段，绝不弄丢他已经勾好的 `reader_state`。
- 任务做完后把 `placement` 改回 `library` 收起，保持主页清爽。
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


def _clean_id(raw: Any, fallback: str, seen: set[str], field: str) -> str:
    iid = _clip(raw or fallback, 32)
    if not ID_PAT.match(iid):
        raise DeskKitError(f"{field} 仅允许英数、下划线、短横线与点")
    if iid in seen:
        raise DeskKitError(f"{field} 重复：{iid}")
    seen.add(iid)
    return iid


def _clean_actions(raw_actions: Any) -> list[dict[str, str]]:
    if not raw_actions:
        return []
    if not isinstance(raw_actions, list):
        raise DeskKitError("actions 必须是数组")
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for i, item in enumerate(raw_actions[:MAX_ACTIONS]):
        if not isinstance(item, dict):
            raise DeskKitError(f"actions[{i}] 必须是对象")
        aid = _clean_id(item.get("id"), f"act{i+1}", seen, f"actions[{i}].id")
        label = _clip(item.get("label"), 24)
        prompt = _clip(item.get("prompt") or label, MAX_PROMPT_LEN)
        if not label:
            raise DeskKitError(f"actions[{i}].label 不能为空")
        out.append({"id": aid, "label": label, "prompt": prompt})
    return out


def _clean_checklist_items(items_in: Any) -> list[dict[str, Any]]:
    if not isinstance(items_in, list) or not items_in:
        raise DeskKitError("checklist 至少要有一条 items")
    if len(items_in) > MAX_CHECKLIST_ITEMS:
        raise DeskKitError(f"checklist 最多 {MAX_CHECKLIST_ITEMS} 条")
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, row in enumerate(items_in):
        if not isinstance(row, dict):
            raise DeskKitError(f"items[{i}] 必须是对象")
        iid = _clean_id(row.get("id"), f"i{i+1}", seen, f"items[{i}].id")
        label = _clip(row.get("label") or row.get("name"), MAX_LABEL_LEN)
        if not label:
            raise DeskKitError(f"items[{i}].label 不能为空")
        note = _clip(row.get("note"), MAX_NOTE_LEN)
        qty_raw = row.get("qty")
        qty = _clip(qty_raw, 16) if qty_raw is not None and str(qty_raw).strip() != "" else None
        items.append({"id": iid, "label": label, "note": note, "qty": qty})
    return items


def _clean_metrics_items(items_in: Any) -> list[dict[str, Any]]:
    if not isinstance(items_in, list) or not items_in:
        raise DeskKitError("metrics 至少要有一条 items")
    if len(items_in) > MAX_METRIC_ITEMS:
        raise DeskKitError(f"metrics 最多 {MAX_METRIC_ITEMS} 项")
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, row in enumerate(items_in):
        if not isinstance(row, dict):
            raise DeskKitError(f"metrics.items[{i}] 必须是对象")
        mid = _clean_id(row.get("id"), f"m{i+1}", seen, f"metrics.items[{i}].id")
        label = _clip(row.get("label"), 24)
        value = _clip(row.get("value"), 32)
        if not label or not value:
            raise DeskKitError(f"metrics.items[{i}] 需要 label 与 value")
        tone = str(row.get("tone") or "neutral").strip().lower()
        if tone not in METRIC_TONES:
            tone = "neutral"
        entry: dict[str, Any] = {"id": mid, "label": label, "value": value, "tone": tone}
        if delta := _clip(row.get("delta"), 24):
            entry["delta"] = delta
        if hint := _clip(row.get("hint"), 48):
            entry["hint"] = hint
        items.append(entry)
    return items


def _clean_compare_options(opts_in: Any) -> list[dict[str, Any]]:
    if not isinstance(opts_in, list) or len(opts_in) < 2:
        raise DeskKitError("compare 至少要有 2 个 options")
    if len(opts_in) > MAX_COMPARE_OPTIONS:
        raise DeskKitError(f"compare 最多 {MAX_COMPARE_OPTIONS} 个 options")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, row in enumerate(opts_in):
        if not isinstance(row, dict):
            raise DeskKitError(f"options[{i}] 必须是对象")
        oid = _clean_id(row.get("id"), f"opt{i+1}", seen, f"options[{i}].id")
        title = _clip(row.get("title") or row.get("name"), MAX_TITLE_LEN)
        if not title:
            raise DeskKitError(f"options[{i}].title 不能为空")
        entry: dict[str, Any] = {"id": oid, "title": title}
        if badge := _clip(row.get("badge"), 16):
            entry["badge"] = badge
        if price := _clip(row.get("price"), 24):
            entry["price"] = price
        if note := _clip(row.get("note"), MAX_NOTE_LEN):
            entry["note"] = note
        pros = [_clip(x, 60) for x in (row.get("pros") or []) if _clip(x, 60)][:4] if isinstance(row.get("pros"), list) else []
        cons = [_clip(x, 60) for x in (row.get("cons") or []) if _clip(x, 60)][:4] if isinstance(row.get("cons"), list) else []
        if pros:
            entry["pros"] = pros
        if cons:
            entry["cons"] = cons
        raw_url = str(row.get("url") or "").strip()
        if raw_url and SAFE_URL_PAT.match(raw_url):
            entry["url"] = raw_url
        out.append(entry)
    return out


def _clean_schedule_blocks(blocks_in: Any) -> list[dict[str, Any]]:
    if not isinstance(blocks_in, list) or not blocks_in:
        raise DeskKitError("schedule 至少要有 1 条 blocks")
    if len(blocks_in) > MAX_SCHEDULE_BLOCKS:
        raise DeskKitError(f"schedule 最多 {MAX_SCHEDULE_BLOCKS} 条")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, row in enumerate(blocks_in):
        if not isinstance(row, dict):
            raise DeskKitError(f"blocks[{i}] 必须是对象")
        bid = _clean_id(row.get("id"), f"b{i+1}", seen, f"blocks[{i}].id")
        tm = _clip(row.get("time"), 16)
        title = _clip(row.get("title") or row.get("label"), MAX_LABEL_LEN)
        if not title:
            raise DeskKitError(f"blocks[{i}].title 不能为空")
        entry: dict[str, Any] = {"id": bid, "time": tm, "title": title}
        if note := _clip(row.get("note"), MAX_NOTE_LEN):
            entry["note"] = note
        out.append(entry)
    return out


def _clean_board_sections(sections_in: Any) -> list[dict[str, Any]]:
    if not isinstance(sections_in, list) or not sections_in:
        raise DeskKitError("board 至少要有 1 个 sections")
    if len(sections_in) > MAX_BOARD_SECTIONS:
        raise DeskKitError(f"board 最多 {MAX_BOARD_SECTIONS} 个 sections")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, sec in enumerate(sections_in):
        if not isinstance(sec, dict):
            raise DeskKitError(f"sections[{i}] 必须是对象")
        stype = str(sec.get("type") or "").strip().lower()
        if stype not in BOARD_SECTION_TYPES:
            raise DeskKitError(f"sections[{i}].type 只支持 {', '.join(sorted(BOARD_SECTION_TYPES))}")
        sid = _clean_id(sec.get("id"), f"sec{i+1}", seen, f"sections[{i}].id")
        clean_sec: dict[str, Any] = {"id": sid, "type": stype}
        if title := _clip(sec.get("title"), MAX_TITLE_LEN):
            clean_sec["title"] = title
        if stype == "metrics":
            clean_sec["items"] = _clean_metrics_items(sec.get("items"))
        elif stype == "checklist":
            clean_sec["items"] = _clean_checklist_items(sec.get("items"))
            clean_sec["allow_add"] = bool(sec.get("allow_add", False))
        elif stype == "compare":
            clean_sec["options"] = _clean_compare_options(sec.get("options"))
            clean_sec["allow_pick"] = bool(sec.get("allow_pick", True))
        elif stype == "schedule":
            clean_sec["blocks"] = _clean_schedule_blocks(sec.get("blocks"))
        elif stype == "note":
            text = _clip(sec.get("text") or sec.get("body"), 360)
            if not text:
                raise DeskKitError(f"sections[{i}].text 不能为空")
            clean_sec["text"] = text
        out.append(clean_sec)
    return out


def validate_widget_spec(widget_type: str, raw_spec: Any) -> dict[str, Any]:
    """校验并清洗规格；返回可落库的 dict。"""
    wtype = normalize_widget_type(widget_type)
    if not wtype:
        raise DeskKitError("主页组件必须带 widget_type")
    spec = _parse_spec(raw_spec)
    title = _clip(spec.get("title"), MAX_TITLE_LEN)
    if not title:
        raise DeskKitError("widget_spec.title 不能为空")

    out: dict[str, Any] = {"title": title}
    if subtitle := _clip(spec.get("subtitle"), MAX_SUBTITLE_LEN):
        out["subtitle"] = subtitle
    actions = _clean_actions(spec.get("actions"))
    if actions:
        out["actions"] = actions

    if wtype == "checklist":
        out["items"] = _clean_checklist_items(spec.get("items"))
        out["allow_add"] = bool(spec.get("allow_add", False))
        return out

    if wtype == "countdown":
        try:
            seconds = int(spec.get("seconds"))
        except (TypeError, ValueError) as exc:
            raise DeskKitError("countdown.seconds 必须是整数秒") from exc
        if seconds < 1 or seconds > MAX_COUNTDOWN_SECONDS:
            raise DeskKitError(f"countdown.seconds 须在 1～{MAX_COUNTDOWN_SECONDS}")
        out["seconds"] = seconds
        if label := _clip(spec.get("label"), MAX_LABEL_LEN):
            out["label"] = label
        return out

    if wtype == "metrics":
        out["items"] = _clean_metrics_items(spec.get("items"))
        return out

    if wtype == "compare":
        out["options"] = _clean_compare_options(spec.get("options"))
        out["allow_pick"] = bool(spec.get("allow_pick", True))
        return out

    if wtype == "schedule":
        out["blocks"] = _clean_schedule_blocks(spec.get("blocks"))
        return out

    # board
    out["sections"] = _clean_board_sections(spec.get("sections"))
    return out


def merge_widget_spec(base_spec: Any, patch_spec: Any) -> dict[str, Any]:
    """局部合并组件规格：保留未传字段，board 按 section.id 原地更新或追加，绝不丢失用户已有交互状态。"""
    base = _parse_spec(base_spec)
    patch = _parse_spec(patch_spec)
    merged = dict(base)
    for k, v in patch.items():
        if k == "sections" and isinstance(base.get("sections"), list) and isinstance(v, list):
            by_id = {str(s.get("id")): dict(s) for s in base["sections"] if isinstance(s, dict) and s.get("id")}
            order = [str(s.get("id")) for s in base["sections"] if isinstance(s, dict) and s.get("id")]
            for ps in v:
                if not isinstance(ps, dict):
                    continue
                sid = str(ps.get("id") or "")
                if sid and sid in by_id:
                    by_id[sid] = {**by_id[sid], **ps}
                elif sid:
                    by_id[sid] = dict(ps)
                    order.append(sid)
            merged["sections"] = [by_id[sid] for sid in order if sid in by_id]
        else:
            merged[k] = v
    return merged


def kit_placeholder_html(widget_type: str) -> str:
    return f"<!-- desk-kit:{widget_type} -->"


def is_kit_creation(row: dict[str, Any] | None) -> bool:
    if not row:
        return False
    try:
        return bool(normalize_widget_type(row.get("widget_type")))
    except DeskKitError:
        return False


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
        allowed = " / ".join(sorted(WIDGET_TYPES))
        raise DeskKitError(
            f"主页只接受组件库类型（{allowed}）。"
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
