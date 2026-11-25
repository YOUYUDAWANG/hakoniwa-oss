"""Small, non-sensitive UI references derived from completed tool arguments.

Never ship arbitrary tool payloads or generated code through the progress stream.
The owner UI resolves these pointers through its existing authenticated APIs.

Two kinds of pointer, both only ever an id or a page name, never the amounts, notes or code behind them:
- creation: a sanctuary work (slug) — 「打开作品」
- page: a space page助手 just wrote into (calendar / ledger / rhythm) — 「去看看」「刚改了什么」
"""
from __future__ import annotations

import json
import re
from typing import Any

# 页面指针只给「去看看」用；金额/备注从不进这里。顶栏新页也要认，否则助手指过去没反应（ / ）。
PAGES = {
    "calendar": "日历", "ledger": "个人生活账", "rhythm": "身心节律",
    "music": "听歌", "gallery": "看图", "cinema": "放映厅", "atelier": "画桌",
    "mail": "邮箱", "review": "复盘", "desk": "台面", "talk": "对话",
    "sanctuary": "自留地", "mercari": "煤炉经营", "economy": "经济",
    "screen": "助手的屏幕", "projects": "项目", "fleet": "机器", "growth": "成长",
    "decide": "等你定",
}
# 「人生」集合落在哪个页面（只列空间里有对应页面的）
PAGE_OF_COLLECTION = {
    "transactions": "ledger", "accounts": "ledger", "balance_snapshots": "ledger", "budgets": "ledger",
    "manual_subscriptions": "ledger",
    "health_metrics": "rhythm", "health_records": "rhythm",
}
_WRITE_TYPES = ("add", "update", "batch_add", "batch_update")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_SLUG = re.compile(r"[a-zA-Z0-9_.-]{1,100}")


def _page_ref(page: str, date: Any = None, *, slug: Any = None, work_id: Any = None) -> dict[str, Any]:
    ref: dict[str, Any] = {"kind": "page", "page": page}
    # 日历 / 身心节律：带日期好翻到那天（金额备注从不进这里）
    if page in ("calendar", "rhythm", "review") and isinstance(date, str) and _DATE.fullmatch(date):
        ref["date"] = date
    # 自留地造物 / 画桌作品：只带安全指针（）
    if page == "sanctuary" and slug and _SLUG.fullmatch(str(slug)):
        ref["slug"] = str(slug)
    if page == "atelier":
        try:
            wid = int(work_id)
        except (TypeError, ValueError):
            wid = 0
        if wid > 0:
            ref["work_id"] = wid
    return ref


def _record_action(args: dict[str, Any]) -> dict[str, Any] | None:
    action = args.get("action")
    return action if isinstance(action, dict) else None


def _data_on_date(payload: Any) -> str | None:
    """从 add/update 的 data 里取 on_date（YYYY-MM-DD），没有就空。"""
    if not isinstance(payload, dict):
        return None
    raw = payload.get("on_date")
    return raw if isinstance(raw, str) and _DATE.fullmatch(raw) else None


def tool_ui_reference(name: str, args: Any) -> dict[str, Any] | None:
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except (ValueError, TypeError):
            return None
    if not isinstance(args, dict):
        return None
    if "nijika_sanctuary" in name and args.get("op") in ("create", "update"):
        slug = args.get("slug") or args.get("creation_id")
        if slug and _SLUG.fullmatch(str(slug)):
            return {"kind": "creation", "id": str(slug)}
    # 管家的「直接做一件能撤销的小事」：日程写入、账本/身心记录。只带页面名和日期，不带金额、备注。
    is_record_call = (
        name == "record"
        or (
            bool(re.search(r"(?:^|_)(?:hakoniwa|alife)_nijika_action$", name))
            and str(args.get("op") or "").strip().lower() == "record"
        )
    )
    if is_record_call:
        action = _record_action(args)
        if action:
            kind = action.get("type")
            if kind in ("schedule_add", "schedule_update"):
                return _page_ref("calendar", action.get("date"))
            if kind in _WRITE_TYPES and PAGE_OF_COLLECTION.get(str(action.get("collection"))):
                page = PAGE_OF_COLLECTION[str(action["collection"])]
                return _page_ref(page, _data_on_date(action.get("data")) if page == "rhythm" else None)
    # 外部 agent 经 MCP 写「箱庭」：hakoniwa_add / hakoniwa_update（含 alife_ 旧别名）
    if re.search(r"(?:hakoniwa|alife)_(?:add|update)$", name):
        page = PAGE_OF_COLLECTION.get(str(args.get("collection")))
        if page:
            data = args.get("data") if isinstance(args.get("data"), dict) else args
            return _page_ref(page, _data_on_date(data) if page == "rhythm" else None)
    return None


# 她答话里点到名的地方（「煤炉那边」「项目里」「日历上」）：答案下面给「去看看」，不用自己去顶栏找。
# 只认这些地方本身的叫法，按第一次出现的先后，最多三处；不跟着自动打开（自动打开只给她真去写过的 goto）。
MENTION_WORDS: tuple[tuple[str, str], ...] = (
    ("等你定", "decide"),
    ("煤炉", "mercari"), ("日历", "calendar"), ("日程", "calendar"), ("邮箱", "mail"), ("邮件", "mail"),
    ("项目", "projects"), ("放映厅", "cinema"), ("画桌", "atelier"), ("看图", "gallery"), ("自留地", "sanctuary"),
    ("复盘", "review"), ("机器", "fleet"), ("额度", "fleet"), ("歌单", "music"), ("听歌", "music"),
    ("记账", "ledger"), ("账本", "ledger"), ("经济", "economy"),
)
MENTION_MAX = 3


def has_open_inline_approval(parts: list[dict[str, Any]] | None) -> bool:
    """消息部件里是否已挂有未结的内联拍板卡（open 的 approval 卡或 items 里的 ask 项）。"""
    for p in parts or ():
        if not isinstance(p, dict):
            continue
        ptype = p.get("type")
        if ptype == "approval":
            if str(p.get("state") or "open") in ("open", "ask"):
                return True
        elif ptype == "items":
            for it in p.get("items") or ():
                if isinstance(it, dict) and it.get("state") == "ask":
                    return True
    return False


def page_mentions(text: str, skip: set[str] | None = None, *, has_open_approval: bool = False) -> list[dict[str, Any]]:
    """她的回答里点到的页面 → [{type: mention, page, label}]；
    skip 里的（这一轮已经有 goto 的）不重复给；has_open_approval=True 时不重复给 decide。"""
    found: list[tuple[int, str]] = []
    for word, page in MENTION_WORDS:
        at = text.find(word)
        if at >= 0:
            found.append((at, page))
    out: list[dict[str, Any]] = []
    seen = set(skip or ())
    if has_open_approval:
        seen.add("decide")
    for _, page in sorted(found):
        if page in seen or page not in PAGES:
            continue
        seen.add(page)
        out.append({"type": "mention", "page": page, "label": PAGES[page]})
        if len(out) >= MENTION_MAX:
            break
    return out


def validated_reference(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    if value.get("kind") == "creation":
        ident = str(value.get("id") or "")
        return {"kind": "creation", "id": ident} if _SLUG.fullmatch(ident) else None
    if value.get("kind") == "page" and value.get("page") in PAGES:
        return _page_ref(
            str(value["page"]),
            value.get("date"),
            slug=value.get("slug") or value.get("id"),
            work_id=value.get("work_id") or value.get("workId"),
        )
    return None
