"""近期原话叙事、三向行动与单行后台状态。

只作为本轮动态块，不建第二套画像库，也不再渲染一份 WORKING_STATE。
和 C2 的长期画像互补：已经出现在长期摘录里的原话不再写进叙事清单。
模糊相对时间保持未解析，不编具体日期。
"""

from __future__ import annotations

import math
import os
import re
from datetime import date, timedelta
from typing import Any, Mapping, Sequence

from . import clock

BG_TOKEN_BUDGET = 120
_OFF = {"", "0", "false", "off", "no"}
_ON = {"1", "*", "true", "on", "yes"}
_ALL = {"all"}
_OPEN_RE = re.compile(r"要不要|还没定|还没决定|未拍板|先不定")
_WAIT_RE = re.compile(r"在等(?!我)|还没交|还没做完|未交|没交完")
_SELF_RE = re.compile(r"我得|我要去|我答应|我来办|我去办|帮我记|记一下")
_PAST_RE = re.compile(r"以前(?:总|一直|老)?(?:觉得|以为)|过去(?:总|一直)?(?:觉得|以为)|那时候(?:总)?觉得")
_VETO_RE = re.compile(r"别替我|别写进|先不动我|不要记成|别记成|别帮我记|没答应|没松口|没接茬|没接话|婉拒了")
_RETRACT_RE = re.compile(r"算了|不去了|取消了?|口误|作废|说错了|不对不对|不是.{1,10}也不是|不用我自己")
_WHO_BEFORE = re.compile(r"([0-9A-Za-z\u4e00-\u9fff]{1,12})(?:还没交|还没做完|未交|没交完)")
_WHO_AFTER = re.compile(r"在等(?!我)([0-9A-Za-z\u4e00-\u9fff]{1,12})")
_AGENT_HEAD = re.compile(r"^([0-9A-Za-z\u4e00-\u9fff]{1,6}?)(?:那份|那版|那边|那套|那张|的).+$")
_DISCOURSE = re.compile(r"^(?:反倒是|倒是|反倒|不过|只是|但是|可是|而且|另外|其实)")
_PRONOUNS = frozenset({"我", "你", "他", "她", "它", "自己", "咱们", "我们", "他们", "她们"})
_AMBIGUOUS = ("过阵子", "这阵子", "那阵子", "前阵子", "过几天", "改天", "最近", "回头", "以后", "有空")
_WD = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_BG_OK = {"running", "completed", "failed", "cancelled", "stale", "permission_revoked", "concurrent_callback"}


def _off(raw: Any) -> bool:
    return str(raw).strip().lower() in _OFF


def recent_setting(settings: Any = None, env: Mapping[str, str] | None = None) -> str:
    source = os.environ if env is None else env
    raw = source.get("HAKONIWA_COGNITION_RECENT_BLOCK")
    if raw is None and settings is not None:
        raw = getattr(settings, "cognition_recent_block", None)
    return "0" if raw is None else str(raw).strip()


def decide_recent_lane(
    thread_id: Any,
    *,
    main_thread: Any,
    settings: Any = None,
    env: Mapping[str, str] | None = None,
    trigger: str = "owner",
) -> str:
    """off：不挂块。side：本人、有整数线程号、且不是主线程。main：白名单点名的主线程。

    定时任务和没有线程号的后台回合保持 off，避免被当成侧线程。
    """
    raw = recent_setting(settings, env)
    if _off(raw):
        return "off"
    if str(trigger or "") != "owner":
        return "off"
    if type(thread_id) is not int or thread_id <= 0:
        return "off"
    if raw.lower() in _ALL:
        return "main" if main_thread is True else "side"
    if raw.lower() in _ON:
        return "off" if main_thread is True else "side"
    allowed = {part.strip() for part in raw.split(",") if part.strip()}
    if str(thread_id) in allowed:
        return "main" if main_thread is True else "side"
    if any(part.lower() in _ON for part in allowed) and main_thread is not True:
        return "side"
    return "off"


async def prepare_recent_lane(
    conn: Any,
    context: dict[str, Any] | None,
    *,
    settings: Any = None,
    trigger: str = "owner",
) -> tuple[dict[str, Any] | None, str]:
    """本人侧线程只决定近期块车道。不写 no_observe。

    no_observe 是敏感分舱和次角色共享记忆隔离用的，近期块不能顺手把它打开，
    否则本人侧线程原有的画像检索会被一起掐掉。pin_key=main 的永久主会话仍否决侧线程车道。
    """
    ctx = context if isinstance(context, dict) else None
    thread_id = ctx.get("chat_thread_id") if ctx else None
    main_thread = ctx.get("main_thread") if ctx else None
    lane = decide_recent_lane(thread_id, main_thread=main_thread, settings=settings, trigger=trigger)
    if lane != "side":
        return context, lane
    if conn is not None:
        try:
            is_main = await conn.fetchval(
                "SELECT 1 FROM chat_threads WHERE id=$1 AND pin_key='main'", thread_id,
            )
        except Exception:
            return context, "off"
        if is_main:
            return context, "off"
    if ctx is None:
        ctx = {}
    if ctx.get("main_thread") is not True:
        ctx["main_thread"] = False
    return ctx, "side"


def token_ceiling(text: str) -> int:
    cjk = ascii_chars = 0
    for ch in text or "":
        if ch.isspace():
            continue
        if ord(ch) > 127:
            cjk += 1
        else:
            ascii_chars += 1
    return cjk + (math.ceil(ascii_chars / 4) if ascii_chars else 0)


def classify_actions(text: str) -> frozenset[str]:
    raw = str(text or "")
    veto = bool(_VETO_RE.search(raw))
    past = bool(_PAST_RE.search(raw))
    if _OPEN_RE.search(raw):
        return frozenset() if veto else frozenset({"open_decision"})
    roles: set[str] = set()
    if _WAIT_RE.search(raw):
        roles.add("waiting_for")
    if _SELF_RE.search(raw) and not veto and not past:
        roles.add("self")
    return frozenset(roles)


def waiting_who(text: str) -> str:
    found: list[str] = []
    for pattern in (_WHO_BEFORE, _WHO_AFTER):
        match = pattern.search(str(text or ""))
        if match:
            found.append(match.group(1))
    for candidate in found:
        trimmed = _DISCOURSE.sub("", candidate) or candidate
        head = _AGENT_HEAD.match(trimmed)
        actor = head.group(1) if head else trimmed
        if actor not in _PRONOUNS:
            return actor
    return found[0] if found else ""


def resolve_relative_dates(text: str, anchor: date | None = None) -> list[dict[str, Any]]:
    """明确的相对日可以落成日期。过几天、最近这类模糊说法只标未解析。"""
    today = anchor or clock.today()
    monday = today - timedelta(days=today.weekday())
    results: list[dict[str, Any]] = []
    seen: set[tuple[int, int]] = set()

    def add(span: tuple[int, int], raw: str, resolved: date | None, ambiguous: bool) -> None:
        if any(not (span[1] <= old[0] or span[0] >= old[1]) for old in seen):
            return
        seen.add(span)
        results.append({
            "raw_phrase": raw,
            "resolved_date": None if ambiguous or resolved is None else resolved.isoformat(),
            "ambiguous": ambiguous or resolved is None,
        })

    for match in re.finditer(r"(上周|本周|这周|下周)([一二三四五六日天])", text):
        offset = -7 if match.group(1) == "上周" else (7 if match.group(1) == "下周" else 0)
        add(match.span(), match.group(0), monday + timedelta(days=offset + _WD[match.group(2)]), False)
    for word, delta in (("大后天", 3), ("大前天", -3), ("前天", -2), ("昨天", -1), ("昨日", -1),
                        ("今天", 0), ("今日", 0), ("明天", 1), ("明日", 1), ("后天", 2)):
        for match in re.finditer(re.escape(word), text):
            add(match.span(), match.group(0), today + timedelta(days=delta), False)
    for match in re.finditer(r"(\d{1,2})月(\d{1,2})[日号]", text):
        try:
            add(match.span(), match.group(0), date(today.year, int(match.group(1)), int(match.group(2))), False)
        except ValueError:
            add(match.span(), match.group(0), None, True)
    for word in _AMBIGUOUS:
        for match in re.finditer(re.escape(word), text):
            add(match.span(), match.group(0), None, True)
    return results


def quotes_from_history(rows: Sequence[Mapping[str, Any]] | None) -> list[str]:
    quotes: list[str] = []
    for row in rows or []:
        if row.get("role") != "user":
            continue
        text = str(row.get("content") or "").strip()
        if text.startswith("[箱庭消息来源："):
            text = text.split("\n", 1)[-1].strip()
        if text and (not quotes or quotes[-1] != text):
            quotes.append(text)
    return quotes[-6:]


def portrait_excerpts(pack: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(pack, Mapping):
        return []
    out: list[str] = []
    for item in pack.get("items") or []:
        if isinstance(item, Mapping) and item.get("domain") == "portrait" and item.get("excerpt"):
            out.append(str(item["excerpt"]))
    return out


def _already_in_portrait(quote: str, excerpts: Sequence[str]) -> bool:
    raw = " ".join(quote.split())
    if len(raw) < 2:
        return False
    for excerpt in excerpts:
        other = " ".join(str(excerpt).split())
        if raw and (raw in other or (len(other) >= 8 and other in raw)):
            return True
    return False


def _status(job: Mapping[str, Any]) -> str:
    raw = str(job.get("status") or job.get("phase") or "running").strip().lower()
    raw = {"done": "completed", "error": "failed", "canceled": "cancelled"}.get(raw, raw)
    return raw if raw in _BG_OK else "running"


def render_bg_line(jobs: Sequence[Mapping[str, Any]]) -> str:
    rows = [job for job in list(jobs)[:4] if isinstance(job, Mapping)]
    if not rows:
        return ""

    def build(extra: bool) -> str:
        lines = ["bg:"]
        for job in rows:
            status = _status(job)
            tool = " ".join(str(job.get("tool") or job.get("kind") or "-").split())[:24]
            job_id = " ".join(str(job.get("job_id") or job.get("id") or "job").split())[:24]
            suffix = ""
            if extra and status == "completed" and job.get("result_brief"):
                suffix = " brief=" + " ".join(str(job["result_brief"]).split())[:32]
            elif extra and status == "failed" and job.get("reason"):
                suffix = " why=" + " ".join(str(job["reason"]).split())[:24]
            elif extra and status == "permission_revoked":
                suffix = " withheld=1"
            lines.append(f"{job_id}|{status}|{tool}{suffix}")
        return "\n".join(lines)

    text = build(True)
    if token_ceiling(text) >= BG_TOKEN_BUDGET:
        text = build(False)
    while rows and token_ceiling(text) >= BG_TOKEN_BUDGET:
        rows.pop()
        text = build(False)
    return text if token_ceiling(text) < BG_TOKEN_BUDGET else "bg:"


def compose_recent_block(
    *,
    quotes: Sequence[str],
    jobs: Sequence[Mapping[str, Any]] | None = None,
    portrait_excerpts: Sequence[str] | None = None,
    today: date | None = None,
) -> str:
    excerpts = list(portrait_excerpts or [])
    lines = ["【近期】", "叙事"]
    narrative = 0
    actions: list[str] = []
    clocks: list[str] = []
    for index, quote in enumerate(list(quotes)[-6:], start=1):
        text = " ".join(str(quote).split())
        if not text:
            continue
        if not _already_in_portrait(text, excerpts):
            lines.append(f"- t{index} 「{text}」")
            narrative += 1
        if _RETRACT_RE.search(text):
            # 后续改口/撤销/口误时撤掉前置旧 self 行动，避免把已作废事项继续标为待办（原话仍完整留在叙事中）
            actions = [a for a in actions if not a.startswith("- self ")]
        roles = classify_actions(text)
        if "waiting_for" in roles:
            who = waiting_who(text) or "对方"
            actions.append(f"- waiting_for {who} {text}")
        if "open_decision" in roles:
            actions.append(f"- open_decision {text}")
        if "self" in roles:
            actions.append(f"- self {text}")
        for item in resolve_relative_dates(text, today):
            phrase = item["raw_phrase"]
            if item["ambiguous"] or not item["resolved_date"]:
                clocks.append(f"- clock {phrase} 未解析")
            else:
                clocks.append(f"- clock {phrase}={item['resolved_date']}")
    if narrative == 0:
        lines.append("- （没有新的原话）")
    lines.append("行动")
    lines.extend(actions or ["- self 无"])
    lines.extend(clocks)
    bg = render_bg_line(jobs or [])
    if bg:
        lines.append(bg)
    block = "\n".join(lines)
    if "WORKING_STATE" in block:
        raise RuntimeError("近期块不能再叠一份 WORKING_STATE")
    return block


def jobs_from_live(live_runs: Mapping[Any, Any] | None) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    for run_id, state in list((live_runs or {}).items())[:4]:
        row = state if isinstance(state, Mapping) else {}
        raw_tool = row.get("active_tool")
        if isinstance(raw_tool, Mapping):
            tool_name = str(raw_tool.get("name") or raw_tool.get("tool") or "-")
        else:
            tool_name = str(raw_tool or "-")
        jobs.append({
            "job_id": run_id,
            "status": row.get("phase") or row.get("status") or "running",
            "tool": tool_name,
        })
    return jobs


async def attach_recent_block(
    bridge_ctx: dict[str, Any],
    *,
    lane: str,
    user_text: str,
    prior_quotes: Sequence[str] | None = None,
    jobs: Sequence[Mapping[str, Any]] | None = None,
    excerpts: Sequence[str] | None = None,
) -> str:
    del user_text  # 本轮提问已在最终 user message 中，不送进前序叙事与行动抽提，避免把问句误抽为待办/等对方
    bridge_ctx.pop("cognition_recent_block", None)
    if lane == "off":
        return ""
    quotes = [" ".join(str(q).split()) for q in (prior_quotes or []) if " ".join(str(q).split())]
    job_list = list(jobs or [])
    if not quotes and not job_list:
        return ""
    block = compose_recent_block(quotes=quotes, jobs=job_list, portrait_excerpts=excerpts or [])
    if block:
        bridge_ctx["cognition_recent_block"] = block
    return block
