"""Small, non-sensitive UI references derived from completed tool arguments.

Never ship arbitrary tool payloads or generated code through the progress stream.
The owner UI resolves these pointers through its existing authenticated APIs.

Two kinds of pointer, both only ever an id or a page name, never the amounts, notes or code behind them:
- creation: a sanctuary work (slug) — 「打开作品」
- page: a space page虹夏 just wrote into (calendar / ledger / rhythm) — 「去看看」「刚改了什么」
"""
from __future__ import annotations

import json
import re
from typing import Any

# 页面指针只给「去看看」用；金额/备注从不进这里。顶栏新页也要认，否则虹夏指过去没反应（ref / ref）。
# 2026-11-15 / 12-04：已退役的「个人生活账 / 煤炉经营 / 身心节律」统一归并为现行顶栏标准名「经济 / 复盘」并保留内部定位参数。
PAGES = {
    "calendar": "日历",
    "music": "听歌", "gallery": "看图", "cinema": "放映厅", "atelier": "画桌",
    "mail": "邮箱", "review": "复盘", "desk": "台面", "talk": "对话",
    "sanctuary": "自留地", "economy": "经济",
    "projects": "项目", "fleet": "机器", "growth": "成长",
    "workshop": "工坊", "books": "阅读", "decide": "等你定",
}
_RETIRED_PAGE_TARGETS: dict[str, tuple[str, dict[str, str]]] = {
    "ledger": ("economy", {"track": "personal"}),
    "mercari": ("economy", {"track": "partner"}),
    "rhythm": ("review", {"tab": "rhythm"}),
}
# 「人生」集合落在哪个页面（只列空间里有对应页面的；people 保持不在表内，单测明确要求不跳）
PAGE_OF_COLLECTION = {
    "transactions": "ledger", "accounts": "ledger", "balance_snapshots": "ledger", "budgets": "ledger",
    "manual_subscriptions": "ledger",
    "health_metrics": "rhythm", "health_records": "rhythm",
    "goals": "projects", "goal_steps": "projects", "goal_logs": "projects",
    "journal": "review", "life_events": "review",
}
_WRITE_TYPES = ("add", "update", "batch_add", "batch_update")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_SLUG = re.compile(r"[a-zA-Z0-9_:.-]{1,100}")
_SAFE_SLUG = re.compile(r"[a-zA-Z0-9_.-]{1,100}")
_TRACKS = frozenset({"personal", "company", "mercari", "partner"})


def _pos_int(raw: Any) -> int:
    try:
        v = int(raw)
    except (TypeError, ValueError):
        return 0
    return v if v > 0 else 0


def _page_ref(
    page: str,
    date: Any = None,
    *,
    slug: Any = None,
    work_id: Any = None,
    version_id: Any = None,
    thread_id: Any = None,
    env_id: Any = None,
    message_id: Any = None,
    session_id: Any = None,
    tab: Any = None,
    track: Any = None,
    item_id: Any = None,
) -> dict[str, Any]:
    if page in _RETIRED_PAGE_TARGETS:
        std_page, defaults = _RETIRED_PAGE_TARGETS[page]
        page = std_page
        if track is None and "track" in defaults:
            track = defaults["track"]
        if tab is None and "tab" in defaults:
            tab = defaults["tab"]
    ref: dict[str, Any] = {"kind": "page", "page": page}
    # 日历 / 复盘（含身心节律）：带日期好翻到那天（金额备注从不进这里）
    if page in ("calendar", "review") and isinstance(date, str) and _DATE.fullmatch(date):
        ref["date"] = date
    # 自留地造物 / 画桌作品 / 工坊会话 / 邮箱信件 / 复盘录音 / 经济轨道：只带安全定位符（ref）
    if page == "sanctuary" and slug and _SAFE_SLUG.fullmatch(str(slug)):
        ref["slug"] = str(slug)
    if page == "workshop":
        if thread_id and _SLUG.fullmatch(str(thread_id)):
            ref["thread_id"] = str(thread_id)
        if env_id and _SAFE_SLUG.fullmatch(str(env_id)):
            ref["env_id"] = str(env_id)
    if page == "atelier":
        if (wid := _pos_int(work_id)) > 0:
            ref["work_id"] = wid
        if (vid := _pos_int(version_id)) > 0:
            ref["version_id"] = vid
    if page == "mail" and message_id and _SLUG.fullmatch(str(message_id)):
        ref["message_id"] = str(message_id)
    if page == "review":
        if (sid := _pos_int(session_id)) > 0:
            ref["session_id"] = sid
        if tab and _SAFE_SLUG.fullmatch(str(tab)):
            ref["tab"] = str(tab)
    if page == "economy" and isinstance(track, str) and track in _TRACKS:
        ref["track"] = track
    if page == "projects" and (iid := _pos_int(item_id)) > 0:
        ref["item_id"] = iid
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
    if "nijika_sanctuary" in name and str(args.get("op") or "").strip().lower() in ("create", "update", "inline", "show"):
        slug = str(args.get("slug") or args.get("creation_id") or "").strip().lower()
        if _SAFE_SLUG.fullmatch(slug):
            return {"kind": "creation", "id": str(slug)}
    if "nijika_t3" in name and str(args.get("op") or "").strip().lower() in (
        "send", "steer", "reply", "start", "create", "new", "interrupt", "stop", "respond", "organize", "focus",
    ):
        return _page_ref("workshop", thread_id=args.get("thread_id"), env_id=args.get("env_id") or args.get("environment"))
    if re.search(r"(?:^|_)(?:hakoniwa_)?atelier$", name) and str(args.get("op") or "").strip().lower() == "draw":
        return _page_ref("atelier", work_id=args.get("work_id"), version_id=args.get("version_id"))
    if re.search(r"(?:^|_)(?:mail_draft|mail_info_done)$", name):
        mid = args.get("reply_to") or args.get("id")
        return _page_ref("mail", message_id=mid if isinstance(mid, str) else None)
    if "nijika_growth" in name and str(args.get("op") or "").strip().lower() in (
        "rule", "drop_rule", "propose_improvement", "resolve_improvement",
    ):
        return _page_ref("growth")
    if "nijika_concern" in name and str(args.get("op") or "").strip().lower() in ("upsert", "resolve"):
        anchor = str(args.get("watch_anchor") or "").strip()
        if anchor.startswith("mail:") and len(anchor) > 5:
            return _page_ref("mail", message_id=anchor[5:])
    if re.search(r"(?:^|_)(?:hakoniwa_|alife_)?nijika_music$", name):
        op = str(args.get("op") or "").strip().lower()
        act = str(args.get("action") or "").strip().lower()
        if op in ("pick", "ingest", "set_lyrics"):
            return _page_ref("music")
        if op == "control" and act in ("play", "open", "resume", "next", "previous", "queue", "seek"):
            return _page_ref("music")
        if op == "song_art" and act in ("draw", "redraw"):
            return _page_ref("music")
    if re.search(r"(?:^|_)(?:hakoniwa_|alife_)?nijika_stage$", name) and str(args.get("op") or "").strip().lower() == "goto":
        raw_posture = str(args.get("posture") or "").strip().lower()
        stage_aliases = {v: k for k, v in PAGES.items()} | {
            "画室": "music", "音乐": "music", "算力": "fleet",
            "壁纸": "gallery", "鉴赏": "gallery", "电影": "cinema",
            "煤炉": "mercari", "煤炉经营": "mercari",
            "账本": "ledger", "个人生活账": "ledger",
            "身心节律": "rhythm",
        }
        target_page = (
            raw_posture
            if (raw_posture in PAGES or raw_posture in _RETIRED_PAGE_TARGETS)
            else stage_aliases.get(raw_posture)
        )
        if target_page:
            return _page_ref(target_page)
    # 管家的「直接做一件能撤销的小事」：日程写入、账本/身心/目标/日记记录。只带页面名和日期，不带金额、备注。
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
            if kind == "mail_done":
                ids = action.get("ids")
                first_id = ids[0] if isinstance(ids, list) and ids else None
                return _page_ref("mail", message_id=first_id)
            if kind in _WRITE_TYPES and PAGE_OF_COLLECTION.get(str(action.get("collection"))):
                page = PAGE_OF_COLLECTION[str(action["collection"])]
                return _page_ref(page, _data_on_date(action.get("data")) if page in ("rhythm", "review") else None)
    # 外部 agent 经 MCP 写「箱庭」：hakoniwa_add / hakoniwa_update（含 alife_ 旧别名）
    if re.search(r"(?:hakoniwa|alife)_(?:add|update)$", name):
        page = PAGE_OF_COLLECTION.get(str(args.get("collection")))
        if page:
            data = args.get("data") if isinstance(args.get("data"), dict) else args
            return _page_ref(page, _data_on_date(data) if page in ("rhythm", "review") else None)
    return None


# 她答话里点到名的地方（「日历上」「邮箱里」「自留地」）：答案下面给「去看看」，不用自己去顶栏找。
# 只认高区分度页面专名，按第一次出现的先后，最多三处；不跟着自动打开（自动打开只给她真去写过的 goto）。
# 日常高频多义词（听歌/歌单、机器/额度、看图、经济/煤炉/记账/账本、项目、复盘、工作台）不再盲扫正文，避免排查/闲聊/引用截图误挂按钮；
# 它们仅在用户明确要求打开、正文明确指向该箱庭页面，或结构化工具调用成功时才挂入口。
MENTION_WORDS: tuple[tuple[str, str], ...] = (
    ("等你定", "decide"),
    ("日历", "calendar"), ("日程", "calendar"), ("邮箱", "mail"), ("邮件", "mail"),
    ("工坊", "workshop"),
    ("放映厅", "cinema"), ("画桌", "atelier"),
)
MENTION_MAX = 3
_CLAUSE_SPLIT_RE = re.compile(r"[，,。！？!?；;：:\n]+")
_BUTTON_LITERAL_RE = re.compile(
    r"「[^「」\n]{0,4}(?:去|打开)\s*『[^「『」』\n]{1,12}』\s*(?:看看)?\s*›?[^「」\n]{0,4}」"
    r"|『[^『』\n]{0,4}(?:去|打开)\s*「[^「『」』\n]{1,12}」\s*(?:看看)?\s*›?[^『』\n]{0,4}』"
)
_ASSISTANT_NON_NAV_RE = re.compile(
    r"(?:光凭截图|截图里|截图中|旧提示|"
    r"不用去|别去|不要去|不必去|不用打开|别打开|不要打开|没让你去|不是让你去|不用看|别看|"
    r"(?:为什么|为何|怎么会|哪来的).{0,16}(?:导航|按钮|链接|入口)|瞎触发|误挂|误触发|修掉|去掉|删掉|关掉)"
)
_CONTEXTUAL_PAGE_POINTERS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "fleet",
        re.compile(
            r"(?:箱庭的?)?机器页"
            r"|(?:去|进|点开|打开|切到|切去|在|到)\s*[「『]机器[」』]\s*(?:页|里|那边|看看|看下|看一下|看一眼)?"
            r"|(?:去|点开|打开|切到|切去)\s*机器\s*(?:看看|看下|看一下|看一眼)"
        ),
    ),
    ("gallery", re.compile(r"(?:箱庭的?)?(?:看图|壁纸)页|(?:去|进|点开|打开|切到|切去|在|到|放进|收进)\s*[「『]?看图[」』]?\s*(?:页|里|那边|看看|看下|挑|翻)")),
    (
        "economy",
        re.compile(
            r"(?:箱庭的?)?经济页"
            r"|(?:去|进|点开|打开|切到|切去|放进|记进|整理到|汇总到|(?<![看想说聊提查碰找拿])[在到])\s*[「『]?经济[」』]?\s*(?:页|里|那边|看看|看下|看一下|看一眼|核对|核)"
            r"|(?:去|进|点开|打开|切到|切去|(?<![看想说聊提查碰找拿])[在到])\s*[「『]经济[」』]"
        ),
    ),
    (
        "ledger",
        re.compile(
            r"(?:箱庭的?)?(?:个人生活账|经济账本|账本|记账)页"
            r"|(?:去|进|点开|打开|切到|切去|放进|记进|写进|记入|整理到|汇总到)\s*[「『]?(?:个人生活账|经济账本|账本)[」』]?\s*(?:页|里|那边|看看|看下|看一下|看一眼|核对|核)?"
            r"|(?:去|进|点开|打开|切到|切去|(?<![看想说聊提查碰找拿])[在到])\s*[「『](?:个人生活账|经济账本|账本|记账)[」』]\s*(?:页|里|那边|看看|看下|看一下|看一眼|核对)?"
            r"|(?<![看想说聊提查碰找拿])[在到]\s*(?:个人生活账|经济账本|账本)(?:页|里|那边)\s*(?:看看|看下|看一下|看一眼|核对)"
        ),
    ),
    (
        "mercari",
        re.compile(
            r"(?:箱庭的?)?煤炉(?:经营)?(?:台|页)"
            r"|(?:去|进|点开|打开|切到|切去|(?<![看想说聊提查碰找拿])[在到])\s*[「『]?煤炉(?:经营)?[」』]?\s*(?:台|页|里|那边|看看|看下|看一下|看一眼|核对)"
            r"|(?:去|进|点开|打开|切到|切去|(?<![看想说聊提查碰找拿])[在到])\s*[「『]煤炉(?:经营)?[」』]"
        ),
    ),
    (
        "projects",
        re.compile(
            r"(?:箱庭的?)?项目页"
            r"|(?:去|进|点开|打开|切到|切去|放进|收进|挂进|加进|(?<![看想说聊提查碰找拿])[在到])\s*[「『]项目[」』]\s*(?:页|里|那边|看看|看下|看一下|看一眼)?"
            r"|(?:去|进|点开|打开|切到|切去|放进|收进|挂进|加进)\s*项目\s*(?:页|里|那边|看看|看下|看一下|看一眼)"
            r"|(?<![看想说聊提查碰找拿])[在到]\s*项目(?:页|里|那边)\s*(?:能看到|可以看到|看得到|排好了|挂着|记着|列着|看看|看下|核对)"
        ),
    ),
    ("review", re.compile(r"(?:箱庭的?)?复盘页|(?:去|进|点开|打开|切到|切去|在|到|放进|收进)\s*[「『]?复盘[」』]?\s*(?:页|里|那边|看看|看下|看一眼)")),
    ("workshop", re.compile(r"(?:箱庭的?)?工作台页|(?:去|进|点开|打开|切到|切去|在|到)\s*[「『]?工作台[」』]?\s*(?:页|里|那边|看看|看下)")),
)
_USER_OPEN_NEG_RE = re.compile(
    r"(?:别|不要|不用|不必|不是|没让|没叫|不该|去掉|删掉|关掉|取消|修掉|修复|误挂|误触发|"
    r"为什么|为何|怎么会|哪来的|干嘛|导航|按钮|链接|入口|截图里|截图中|旧提示)"
)
_USER_OPEN_VERB = (
    r"(?:打开|切到|切去|切换(?:到|去)?|进入|进|带我去|帮我开|开一下|开启|跳转(?:到)?|我想去|我想打开|去|点开)"
    r"\s*(?:一下|个|那个)?\s*[「『]?"
)
_USER_STRICT_OPEN_VERB = (
    r"(?:打开|切到|切去|切换(?:到|去)?|进入|进|带我去|帮我开|开一下|开启|跳转(?:到)?|我想打开|点开)"
    r"\s*(?:一下|个|那个)?\s*[「『]?"
)
_SURFACE_TAIL = r"(?:页|[」』]|那边|看看|看下|看一下|看一眼|查|里|吧|呗|啊|吗|\s|$)"
_USER_PAGE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "music",
        re.compile(
            _USER_STRICT_OPEN_VERB + r"(?:画室听歌|听歌页?|音乐页?|歌单页?)[」』]?"
            r"|(?:我想去|去)\s*(?:一下|个|那个)?\s*[「『]?(?:(?:画室听歌|听歌页|音乐页|歌单页?)[」』]?|听歌[」』]?\s*(?:看看|看下|看一下|那边))"
        ),
    ),
    ("fleet", re.compile(_USER_OPEN_VERB + r"(?:箱庭)?(?:机器|算力|运行与维护)" + _SURFACE_TAIL)),
    ("gallery", re.compile(_USER_OPEN_VERB + r"(?:看图|壁纸库?)" + _SURFACE_TAIL)),
    ("economy", re.compile(_USER_OPEN_VERB + r"经济" + _SURFACE_TAIL)),
    ("review", re.compile(_USER_OPEN_VERB + r"(?:复盘|一日复盘)" + _SURFACE_TAIL)),
    ("calendar", re.compile(_USER_OPEN_VERB + r"(?:日历|日程)" + _SURFACE_TAIL)),
    ("mail", re.compile(_USER_OPEN_VERB + r"邮箱" + _SURFACE_TAIL)),
    ("mercari", re.compile(_USER_OPEN_VERB + r"煤炉(?:经营)?" + _SURFACE_TAIL)),
    ("projects", re.compile(_USER_OPEN_VERB + r"项目" + _SURFACE_TAIL)),
    ("workshop", re.compile(_USER_OPEN_VERB + r"(?:工坊|工作台)" + _SURFACE_TAIL)),
    ("cinema", re.compile(_USER_OPEN_VERB + r"放映厅" + _SURFACE_TAIL)),
    ("atelier", re.compile(_USER_OPEN_VERB + r"画桌" + _SURFACE_TAIL)),
    ("ledger", re.compile(_USER_OPEN_VERB + r"(?:个人生活账|账本|记账)" + _SURFACE_TAIL)),
    ("rhythm", re.compile(_USER_OPEN_VERB + r"身心节律" + _SURFACE_TAIL)),
    ("decide", re.compile(_USER_OPEN_VERB + r"等你定[」』]?")),
)


def _canonical_page(raw_page: str) -> str | None:
    if raw_page in _RETIRED_PAGE_TARGETS:
        return _RETIRED_PAGE_TARGETS[raw_page][0]
    return raw_page if raw_page in PAGES else None


def _mention_item(raw_page: str) -> dict[str, Any] | None:
    if raw_page in _RETIRED_PAGE_TARGETS:
        std_page, extra = _RETIRED_PAGE_TARGETS[raw_page]
        return {"type": "mention", "page": std_page, "label": PAGES[std_page], **extra}
    if raw_page in PAGES:
        return {"type": "mention", "page": raw_page, "label": PAGES[raw_page]}
    return None


def _strip_button_literals(raw: str) -> str:
    """讨论/引用按钮字面（如「把『去「机器」看看』去掉」）时先剥离引号内按钮文字，避免自指触发。"""
    if "去" not in raw and "打开" not in raw:
        return raw
    return _BUTTON_LITERAL_RE.sub(
        lambda m: "" if any(q in m.group(0) for q in ("「", "『")) else m.group(0),
        raw,
    )


def _user_requested_raw_pages(user_text: str) -> list[str]:
    raw = str(user_text or "").strip()
    if not raw:
        return []
    hits: list[tuple[int, str]] = []
    offset = 0
    for clause in _CLAUSE_SPLIT_RE.split(raw):
        c = clause.strip()
        if c and not _USER_OPEN_NEG_RE.search(c):
            cleaned = _strip_button_literals(c)
            for page, pat in _USER_PAGE_PATTERNS:
                m = pat.search(cleaned)
                if m is not None:
                    hits.append((offset + m.start(), page))
        offset += len(clause) + 1
    out: list[str] = []
    seen_std: set[str] = set()
    for _, raw_page in sorted(hits):
        std = _canonical_page(raw_page)
        if std and std not in seen_std:
            seen_std.add(std)
            out.append(raw_page)
    return out


def user_requested_pages(user_text: str) -> list[str]:
    """用户本轮原话明确要求打开/切到的箱庭页面列表（按首次出现顺序归一化为现行顶栏页面并去重）。"""
    return [_canonical_page(p) for p in _user_requested_raw_pages(user_text) if _canonical_page(p)]  # type: ignore[misc]


def user_requested_music(user_text: str) -> bool:
    """用户本轮原话是否明确要求打开/切到听歌页（排除否定、追问与仅提及）。"""
    return "music" in user_requested_pages(user_text)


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


def page_mentions(
    text: str,
    skip: set[str] | None = None,
    *,
    has_open_approval: bool = False,
    user_text: str = "",
) -> list[dict[str, Any]]:
    """她的回答里明确指向的页面 → [{type: mention, page, label, ...}]；
    退役名统一归并至现行标准页（经济/复盘，保留内部 track/tab 定位参数）并按目标路由去重；
    skip 里的（这一轮已经有 goto 的）不重复给；has_open_approval=True 时不重复给 decide。"""
    out: list[dict[str, Any]] = []
    seen = {_canonical_page(s) or s for s in (skip or ())}
    if has_open_approval:
        seen.add("decide")
    for raw_page in _user_requested_raw_pages(user_text):
        if len(out) >= MENTION_MAX:
            break
        item = _mention_item(raw_page)
        if not item or item["page"] in seen:
            continue
        seen.add(item["page"])
        out.append(item)
    found: list[tuple[int, str]] = []
    offset = 0
    for clause in _CLAUSE_SPLIT_RE.split(text or ""):
        c = clause.strip()
        if c and not _ASSISTANT_NON_NAV_RE.search(c):
            cleaned = _strip_button_literals(c)
            for word, page in MENTION_WORDS:
                at = cleaned.find(word)
                if at >= 0:
                    found.append((offset + at, page))
            for page, pat in _CONTEXTUAL_PAGE_POINTERS:
                m = pat.search(cleaned)
                if m is not None:
                    found.append((offset + m.start(), page))
        offset += len(clause) + 1
    for _, raw_page in sorted(found):
        if len(out) >= MENTION_MAX:
            break
        item = _mention_item(raw_page)
        if not item or item["page"] in seen:
            continue
        seen.add(item["page"])
        out.append(item)
    return out


def normalize_assistant_mentions(
    parts: list[dict[str, Any]],
    *,
    had_structured_meta: bool,
    user_text: str = "",
) -> list[dict[str, Any]]:
    """读回助手消息时按现行 page_mentions 策略统一规范化推断 mention：
    保留并升级结构化 goto；历史已落库的退役页面名与误推断 mention 无损收口去重；老纯文本无损补全。"""
    upgraded_parts: list[dict[str, Any]] = []
    for p in parts:
        if p.get("type") == "goto" and str(p.get("page") or "") in _RETIRED_PAGE_TARGETS:
            std_page, extra = _RETIRED_PAGE_TARGETS[str(p["page"])]
            upgraded_parts.append({**extra, **p, "page": std_page, "label": PAGES[std_page]})
        else:
            upgraded_parts.append(p)
    has_open_appr = has_open_inline_approval(upgraded_parts)
    msg_text = "\n".join(str(p.get("text") or "") for p in upgraded_parts if p.get("type") == "text").strip()
    skip_pages = {str(p.get("page")) for p in upgraded_parts if p.get("type") == "goto" and p.get("page")}
    recomputed = page_mentions(msg_text, skip_pages, has_open_approval=has_open_appr, user_text=user_text)
    by_page = {str(p["page"]): p for p in recomputed if p.get("page")}
    out: list[dict[str, Any]] = []
    emitted_mentions: set[str] = set()
    for p in upgraded_parts:
        if p.get("type") != "mention":
            out.append(p)
            continue
        std = _canonical_page(str(p.get("page") or ""))
        if std and std in by_page and std not in emitted_mentions:
            emitted_mentions.add(std)
            out.append(by_page[std])
    if not had_structured_meta and msg_text:
        for m in recomputed:
            if m["page"] not in emitted_mentions:
                emitted_mentions.add(m["page"])
                out.append(m)
    return out


def validated_reference(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    if value.get("kind") == "creation":
        ident = str(value.get("id") or "")
        return {"kind": "creation", "id": ident} if _SAFE_SLUG.fullmatch(ident) else None
    raw_page = str(value.get("page") or "")
    if value.get("kind") == "page" and (raw_page in PAGES or raw_page in _RETIRED_PAGE_TARGETS):
        return _page_ref(
            raw_page,
            value.get("date"),
            slug=value.get("slug") or value.get("id"),
            work_id=value.get("work_id") or value.get("workId"),
            version_id=value.get("version_id") or value.get("versionId"),
            thread_id=value.get("thread_id") or value.get("threadId"),
            env_id=value.get("env_id") or value.get("envId"),
            message_id=value.get("message_id") or value.get("messageId"),
            session_id=value.get("session_id") or value.get("sessionId"),
            tab=value.get("tab"),
            track=value.get("track"),
            item_id=value.get("item_id") or value.get("itemId"),
        )
    return None


def begin_live_tool(live: dict[str, Any], start: dict[str, Any], name: str, label: str) -> None:
    """进度只留当轮待匹配的安全指针；最后启动的工具不一定最先交回作品。"""
    calls = live.setdefault("_pending_calls", {})
    call_id = str(start.get("id") or "")
    step = int(live.get("steps") or 0) + 1
    # 旧客户端的无编号单步仍可用；同一个编号在途重复时不借用任何一方的指针。
    tool = {"id": call_id or f"call_{step}", "name": name, "label": label, "step": step,
            "ui": tool_ui_reference(name, start.get("ui_args")) if call_id not in calls else None}
    calls[call_id] = tool
    live.update(steps=step, phase="tool", active_tool=tool)


def finish_live_tool(live: dict[str, Any], done: dict[str, Any]) -> dict[str, Any]:
    """只把本次成功对应的入口交给页面；不按同名、到达顺序或上一件成品猜。"""
    calls = live.get("_pending_calls") or {}
    call_id = str(done.get("id") or "")
    tool = calls.pop(call_id, {})
    live["active_tool"] = next(reversed(calls.values()), None)
    if live.get("phase") in ("tool", "thinking"):
        live["phase"] = "tool" if calls else "thinking"
    name = done.get("tool") or done.get("name")
    if (name and name != tool.get("name")) or (not call_id and calls):
        return {}
    return tool
