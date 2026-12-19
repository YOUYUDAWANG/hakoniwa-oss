"""管家的动作：哪些能直接做、哪些只能建议，由程序决定，模型说了不算。

动作是一个 JSON：
  {"type": "add", "collection": "interactions", "data": {...}}          「人生」加一条
  {"type": "update", "collection": "people", "id": 3, "data": {...}}    「人生」改一条（只改传了的字段）
  {"type": "nenrin_fact", "project": "...", "category": "next", "text": "...", "supersedes": 123, "expected_version": 2}
  {"type": "dispatch", "project": "...", "task": "...", "next": 1306}   交给 agent 去做（经中台）；next 是它来自的年轮待办，做完由 agent 取代它
  {"type": "dispatch", ..., "to": "grok-build", "mode": "research", "done_when": "..."}
                                                                        交给能力表（hands）里的一只手、用哪种方式、怎么算做完；
                                                                        那种方式的等级是 auto 的，管家可以直接派（record，每天有上限）
  {"type": "close_nexts", "items": [{"id": 1306, "version": 2, "outcome": "done|drop|rewrite", "text": "..."}]}
                                                                        一批年轮待办：做完了、不用做了、改写成剩下的部分
  {"type": "none"}                                                      纯建议，采纳只是记下

- 直接做（record，2026-11-23 Wave B 解绑）：只守不可逆物理安全底线，其余自带 undo / row_history 的本地可逆增改
  （含日程 schedule_add/update/delete、例行 routine_add、目标、收支分类、年轮普通事实与非敏感交付流转 dev_revise/dev_discard）均可直接执行。
  - 邀请码（invite）：只能建议，必须本人在网页卡片点采纳才生成；不进库、不经过模型。
  - 开发合并（dev_merge）：直接执行复用 t3_dispatch.direct_merge_block_reason 全量准入检查（状态须为 ready、零跳过测试、自动合并开关开、仓库允许自动合并且未触发 is_sensitive / sensitive_always_ask / 生产与底层文件红线）；不满足一律须走本人卡片确认。
  - 派活（dispatch）：仍受能力表 level=auto 与 hands.paused 开关约束，高危（level=ask）必须走建议卡片。
- 年轮「用户决定」（user_decision）：仅在当轮存在真实设计约定 answered_quote 时才记为 user_decision 并写入原话；模型自行起草的 source_quote 一律按 agent_report 记入，绝不冒充设计约定。
- 删除：没有通用删除动作。撤销一条 add 会删掉那一条，那是用户点的；那一条之后被改过、或者已经有别的记录挂在它下面，就不撤。
- 每个动作的「对象」由程序算（targets）：用户拒绝过的对象 90 天内不再提，模型换 key 也绕不过去。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date
from typing import Any

import asyncpg

from decimal import Decimal, InvalidOperation

from . import action_lifecycle, cinema_runtime_adapter, config, domains, gcal, goal_sync, hands, heart, mail_runtime_adapter, t3_dispatch
from .auth import Principal, ScopeError
from .brain import plain
from .domain_action import ActionContext, ActionNotFound
from .goal_step_actions import GOAL_STEP_UPDATE, GOAL_STEPS_ADD, preflight_goal_step_card
from .person_actions import PERSON_DONE_PROMISE, PERSON_LOG_CONTACT
from .loop import LoopClient, LoopError
from .nenrin import NenrinClient, NenrinError
from .passkeys import create_invite
from .seal import Sealer
from .views import norm

# 每件派出去的活都带上的规矩（ref 用户已废除旧的「禁止读爱丽丝提示词」限制）
DISPATCH_RULES = ""

_ROUTINE_HM = re.compile(r"^(\d{1,2}):(\d{2})$")
_ROUTINE_WEEK = "一二三四五六日"

def _clean_routine_times(raw: Any) -> list[str]:
    its = raw if isinstance(raw, (list, tuple)) else [raw]
    out: set[str] = set()
    for x in its:
        m = _ROUTINE_HM.match(str(x or "").strip())
        if not m or not (0 <= int(m.group(1)) <= 23 and 0 <= int(m.group(2)) <= 59):
            raise ActionError("时间要写成 HH:MM，比如 08:30")
        out.add(f"{int(m.group(1)):02d}:{int(m.group(2)):02d}")
    if not 1 <= len(out) <= 6:
        raise ActionError("一天写 1 到 6 个时间")
    return sorted(out)

def _clean_routine_weekdays(raw: Any) -> list[int]:
    if raw in (None, "", []):
        return []
    its = raw if isinstance(raw, (list, tuple)) else [raw]
    out: set[int] = set()
    for x in its:
        s = str(x).strip().replace("周", "").replace("星期", "")
        if s in _ROUTINE_WEEK:
            out.add(_ROUTINE_WEEK.index(s))
        elif s.isdigit() and 0 <= int(s) <= 6:
            out.add(int(s))
        else:
            raise ActionError("周几写 0–6（0 是周一）或「周一」这样的字")
    return sorted(out)

def _routine_when_text(times: list[str], weekdays: list[int]) -> str:
    days = "每天" if not weekdays else "、".join(f"周{_ROUTINE_WEEK[d]}" for d in weekdays)
    return f"{days} {'、'.join(times)}"

DEV_ACTIONS = ("dev_merge", "dev_revise", "dev_revert", "dev_discard")
T3_ACTIONS = ("t3_respond", "t3_send", "t3_settle")
_T3_EXECUTOR: Any = None
_CINEMA_STATE: Any = None
_MAIL_STATE: Any = None


def set_t3_executor(fn: Any) -> None:
    """由服务启动层注册工坊动作执行器，避免 card_actions 反向依赖高层路由模块。"""
    global _T3_EXECUTOR
    _T3_EXECUTOR = fn


def set_cinema_state(st: Any) -> None:
    """绑定影音客户端上下文（settings 与测试注入 transport），避免反向导入 http_core。"""
    global _CINEMA_STATE
    _CINEMA_STATE = st
    cinema_runtime_adapter.set_runtime_state(st)


def set_mail_state(st: Any) -> None:
    """绑定邮箱运行时上下文（settings 与测试注入 transport），避免反向导入 http_core。"""
    global _MAIL_STATE
    _MAIL_STATE = st
    mail_runtime_adapter.set_runtime_state(st)


DEV_ACTION_ALIASES = {
    "worktree_merge": "dev_merge",
    "worktree_revise": "dev_revise",
    "worktree_rollback": "dev_revert",
    "worktree_revert": "dev_revert",
    "worktree_discard": "dev_discard",
}
TYPES = ("add", "update", "batch_add", "batch_update", "schedule_add", "schedule_update", "schedule_delete", "routine_add", "goal_steps_add", "goal_step_done", "mail_done", "merge_people", "nenrin_fact", "dispatch", "close_nexts", "write_facts", *DEV_ACTIONS, *T3_ACTIONS, "cinema_maintain", "inquire", "invite", "none")
SECRET = "secret"   # execute 返回的 exec 里这一键只给本次网页回应，不进库（邀请码）
INVITE_MINUTES = 10
# 2026-11-08 收编：拆目标步骤、勾步骤、标邮件待办处理了，原来是三个直接写库的工具，绕过了撤销、拒绝记忆和记账，现在走同一条管线
DIRECT_SPECIAL = ("goal_steps_add", "goal_step_done", "mail_done")
OUTCOMES = {"done": "做完了", "drop": "不用再做", "rewrite": "改写成剩下的"}
DIRECT = ("add", "update", "batch_add", "batch_update")
BATCH_LIMIT = 200
PARTIAL_TYPES = ("close_nexts", "write_facts", "batch_update", "batch_add", "cinema_maintain")
_ROW_META = ("source", "ext_id")


def update_fields(c: domains.C, said: bool) -> set[str]:
    """2026-11-23 解绑：本地可逆记录统一自带 undo 快照与 row_history，不再按白名单截留常规字段。"""
    del said
    return {f.name for f in c.fields}


def _parse_ids(raw: Any, what: str) -> list[int]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= BATCH_LIMIT:
        raise ActionError(f"{what} 要带 ids：1 到 {BATCH_LIMIT} 个整数")
    out, seen = [], set()
    for x in raw:
        if isinstance(x, bool) or not (isinstance(x, int) or (isinstance(x, str) and re.fullmatch(r"\d+", x.strip()))):
            raise ActionError(f"{what} 的 ids 里要是正整数")
        i = int(x.strip()) if isinstance(x, str) else x
        if i <= 0:
            raise ActionError(f"{what} 的 ids 里要是正整数")
        if i in seen:
            raise ActionError(f"id {i} 写了两次")
        seen.add(i)
        out.append(i)
    return out


def _snap_fields(c: domains.C, fields: list[str]) -> list[str]:
    if c.name == "transactions" and "not_dup" in fields and "dup_of" not in fields:
        return sorted([*fields, "dup_of"])
    return fields


def _business_row(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if k not in _ROW_META}


def _tx_source(row: dict[str, Any]) -> str:
    s = str(row.get("source") or "butler_batch").strip()[:40]
    return s or "butler_batch"


def _tx_ext(row: dict[str, Any]) -> str:
    return str(row.get("ext_id") or "").strip()[:80]


def is_partial(t: str) -> bool:
    return t in PARTIAL_TYPES


def has_parts(a: dict[str, Any]) -> bool:
    t = a["type"]
    if t == "close_nexts":
        return bool(a.get("items"))
    if t == "write_facts":
        return bool(a.get("facts"))
    if t in ("mail_done", "batch_update"):
        return bool(a.get("ids"))
    if t == "batch_add":
        return bool(a.get("rows"))
    if t == "cinema_maintain":
        return a.get("mode") == "popular_on" or bool(a.get("items"))
    return True
FACT_CATEGORIES = ("decision", "constraint", "verified", "failure", "next", "background")
BUTLER = Principal(kind="butler", name="管家", scopes=frozenset({"read", "write", "sealed"}), via="internal")


class ActionError(Exception):
    pass


class UncertainEffectError(ActionError):
    """外部副作用已发出但回执未知（如超时/断线）：携带必须落盘保留的 effect_state='unknown' 字段，禁止擦除幂等键。"""

    def __init__(self, message: str, *, exec_patch: dict[str, Any]):
        super().__init__(message)
        self.exec_patch = exec_patch


@dataclass
class Env:
    """动作执行要用的东西。"""
    sealer: Sealer
    nenrin: NenrinClient
    loop: LoopClient | None
    today: date


_ISO_DT_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[T ](\d{1,2}:\d{2})(?::(\d{2})(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?$"
)


def _clock(raw: Any, what: str) -> str:
    s = str(raw or "").strip()
    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", s)
    if not m:
        raise ActionError(f"{what}要是 HH:MM")
    hour, minute = int(m.group(1)), int(m.group(2))
    sec = int(m.group(3)) if m.group(3) is not None else 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= sec <= 59):
        raise ActionError(f"{what}要是 HH:MM")
    return f"{hour:02d}:{minute:02d}"


def _unwrap_dt_raw(val: Any) -> str:
    if isinstance(val, dict):
        val = val.get("dateTime") or val.get("datetime") or val.get("date") or ""
    return str(val or "").strip()


def _split_iso_datetime(s: str, what: str) -> tuple[str, str] | None:
    """识别 ISO 日期时间（YYYY-MM-DDTHH:MM[:SS][tz] 或 YYYY-MM-DD HH:MM），拆成 (YYYY-MM-DD, HH:MM)。"""
    m = _ISO_DT_RE.fullmatch(s)
    if not m:
        return None
    try:
        d = date.fromisoformat(m.group(1)).isoformat()
    except ValueError as exc:
        raise ActionError("date 要是 YYYY-MM-DD") from exc
    if m.group(3) is not None and not (0 <= int(m.group(3)) <= 59):
        raise ActionError(f"{what}要是 HH:MM")
    return d, _clock(m.group(2), what)


def _first_nonempty(raw: dict[str, Any], *keys: str) -> str:
    for k in keys:
        if s := _unwrap_dt_raw(raw.get(k)):
            return s
    return ""


def _parse_schedule_when(raw: dict[str, Any], *, require_date: bool) -> tuple[str, str, str]:
    """统一解析日程日期与起止时间，兼容 on_date/start_date、start/start_time、end_time 与 ISO 日期时间。"""
    date_raw = _first_nonempty(raw, "date", "on_date", "start_date")
    time_raw = _first_nonempty(raw, "time", "start_time", "start")
    end_raw = _first_nonempty(raw, "end", "end_time")

    on, start_t, end_t = "", "", ""

    if date_raw:
        if split := _split_iso_datetime(date_raw, "time"):
            on, start_t = split
        else:
            try:
                on = date.fromisoformat(date_raw).isoformat()
            except ValueError as exc:
                raise ActionError("date 要是 YYYY-MM-DD") from exc

    if time_raw:
        if split := _split_iso_datetime(time_raw, "time"):
            if not on:
                on = split[0]
            start_t = split[1]
        elif not on and re.fullmatch(r"\d{4}-\d{2}-\d{2}", time_raw):
            try:
                on = date.fromisoformat(time_raw).isoformat()
            except ValueError as exc:
                raise ActionError("date 要是 YYYY-MM-DD") from exc
        else:
            start_t = _clock(time_raw, "time")

    if end_raw:
        if split := _split_iso_datetime(end_raw, "end"):
            if on and split[0] != on:
                raise ActionError("结束时间需与开始日期在同一天（HH:MM）")
            if not on:
                on = split[0]
            end_t = split[1]
        else:
            end_t = _clock(end_raw, "end")

    if require_date and not on:
        raise ActionError("date 要是 YYYY-MM-DD")
    return on, start_t, end_t


def _clip_text(raw: Any, n: int) -> str:
    return " ".join(str(raw or "").split())[:n]


def guard_schedule(a: dict[str, Any]) -> None:
    """日程不走通用的集合增改：新增用 schedule_add，改删用 schedule_update / schedule_delete（计划阶段 4.2，能撤销）。
    schedule_add 不带 id：带了多半是想改已有的那件，让她换成 schedule_update。"""
    if a.get("collection") in _SCHEDULE_COLLECTIONS and a.get("type") in ("add", "update", "delete", "batch_add", "batch_update"):
        raise ActionError("日程不走集合增改：新的用 schedule_add，改用 schedule_update，删用 schedule_delete")
    if a.get("type") == "schedule_add" and (a.get("id") or a.get("event_id")):
        raise ActionError("schedule_add 只新增；要改已有的那件用 schedule_update（带 id）")


def _parse_schedule(raw: dict[str, Any], *, fallback_title: str = "") -> dict[str, Any]:
    guard_schedule({"type": "schedule_add", "id": raw.get("id"), "event_id": raw.get("event_id")})
    title = _clip_text(raw.get("title") or raw.get("summary") or fallback_title, 300)
    if not title:
        raise ActionError("日程要有标题")
    on, time, end = _parse_schedule_when(raw, require_date=True)
    if end and not time:
        raise ActionError("写了结束时间就要写开始时间")
    if time and end and end <= time:
        raise ActionError("结束时间要晚于开始时间")
    note_raw = raw.get("note")
    if not str(note_raw or "").strip():
        note_raw = raw.get("description")
    out: dict[str, Any] = {"type": "schedule_add", "title": title, "date": on,
                           "location": _clip_text(raw.get("location"), 300), "note": _clip_text(note_raw, gcal.DESC_MAX)}
    if time:
        out["time"] = time
    if end:
        out["end"] = end
    return out


def _parse_schedule_change(t: str, raw: dict[str, Any]) -> dict[str, Any]:
    """改、删他日程里的一件（计划阶段 4.2）。id 是查日程时给的那个（行号或 uid）；改的只写要改的字段。"""
    ref = str(raw.get("id") or raw.get("event_id") or raw.get("uid") or "").strip()[:300]
    if not ref:
        raise ActionError(f"{t} 要带 id（查日程时那件事的 id）")
    if t == "schedule_delete":
        return {"type": t, "id": ref}
    out: dict[str, Any] = {"type": t, "id": ref}
    if title := _clip_text(raw.get("title") or raw.get("summary"), 300):
        out["title"] = title
    on, start_t, end_t = _parse_schedule_when(raw, require_date=False)
    if on:
        out["date"] = on
    if raw.get("all_day") is True:
        out["all_day"] = True
    else:
        if start_t:
            out["time"] = start_t
        if end_t:
            out["end"] = end_t
        if out.get("time") and out.get("end") and out["end"] <= out["time"]:
            raise ActionError("结束时间要晚于开始时间")
    if "location" in raw:
        out["location"] = _clip_text(raw.get("location"), 300)
    if "note" in raw or "description" in raw:
        out["note"] = _clip_text(raw.get("note") if "note" in raw else raw.get("description"), gcal.DESC_MAX)
    if len(out) == 2:
        raise ActionError("schedule_update 至少要改一样：title、date、time、end、all_day、location、note")
    return out


def parse(raw: Any, *, fallback_title: str = "") -> dict[str, Any]:
    """收口模型给的动作：类型对、字段齐、长度不超。"""
    if not isinstance(raw, dict):
        raise ActionError("action 要是一个对象，比如 {\"type\": \"none\"}")
    raw_t = raw.get("type")
    t = _SCHEDULE_ALIASES.get(str(raw_t or ""), DEV_ACTION_ALIASES.get(str(raw_t or ""), raw_t))
    if t not in TYPES:
        raise ActionError(f"action.type 只能是：{'、'.join(TYPES)}")
    if t == "schedule_add":
        return _parse_schedule(raw, fallback_title=fallback_title)
    if t in ("schedule_update", "schedule_delete"):
        return _parse_schedule_change(t, raw)
    if t == "routine_add":   # 计划阶段 4.3：她替他定期做的事（每天或周几、几点、做什么）
        title = _clip_text(raw.get("title"), 120)
        if not title:
            raise ActionError("例行要写清做什么（title）")
        times = _clean_routine_times(raw.get("times") or raw.get("time"))
        weekdays = _clean_routine_weekdays(raw.get("weekdays"))
        out = {"type": "routine_add", "title": title, "prompt": _clip_text(raw.get("prompt"), 2000) or title,
               "times": times, "weekdays": weekdays}
        if str(raw.get("pin") or "") in ("mercari", "hakoniwa", "music"):
            out["pin"] = str(raw["pin"])
        if isinstance(raw.get("tell_thread"), int):
            out["tell_thread"] = raw["tell_thread"]
        return out
    if t in ("add", "update", "batch_add", "batch_update"):
        if str(raw.get("collection") or "") in _SCHEDULE_COLLECTIONS:
            raise ActionError("日程不走集合增改：新的用 schedule_add，改用 schedule_update，删用 schedule_delete")
        c = domains.get_collection(str(raw.get("collection") or ""))
        if t == "batch_add":
            rows = raw.get("rows")
            if not isinstance(rows, list) or not 1 <= len(rows) <= BATCH_LIMIT:
                raise ActionError(f"batch_add 要带 rows：1 到 {BATCH_LIMIT} 条")
            clean = []
            for i, row in enumerate(rows):
                if not isinstance(row, dict) or not _business_row(row):
                    raise ActionError(f"batch_add 第 {i + 1} 条要是带业务字段的对象")
                clean.append(dict(row))
            return {"type": "batch_add", "collection": c.name, "rows": clean}
        if t == "batch_update":
            data = raw.get("data")
            if not isinstance(data, dict) or not data:
                raise ActionError("batch_update 要带 data（字段名 → 值）")
            return {"type": "batch_update", "collection": c.name, "ids": _parse_ids(raw.get("ids"), "batch_update"), "data": data}
        data = raw.get("data")
        if not isinstance(data, dict) or not data:
            raise ActionError("add/update 要带 data（字段名 → 值）")
        out: dict[str, Any] = {"type": t, "collection": c.name, "data": data}
        if t == "update":
            try:
                out["id"] = int(raw.get("id"))
            except (TypeError, ValueError) as exc:
                raise ActionError("update 要带 id") from exc
        return out
    if t == "goal_steps_add":
        try:
            clean = GOAL_STEPS_ADD.validate({"goal_id": raw.get("goal_id"), "steps": raw.get("steps")})
        except domains.Invalid as exc:
            raise ActionError(str(exc)) from exc
        return {"type": t, "goal_id": clean["goal_id"], "steps": clean["steps"]}
    if t == "goal_step_done":
        try:
            clean = GOAL_STEP_UPDATE.validate({"step_id": raw.get("step_id"), "patch": {"done": True}})
        except domains.Invalid as exc:
            raise ActionError(str(exc)) from exc
        return {"type": t, "step_id": clean["step_id"]}
    if t == "mail_done":
        ids = [str(x).strip() for x in (raw.get("ids") or []) if str(x).strip()] if isinstance(raw.get("ids"), list) else []
        if not ids or len(ids) > 50:
            raise ActionError("mail_done 要带 1 到 50 个邮件 id")
        return {"type": t, "ids": sorted(set(ids))}
    if t == "merge_people":
        try:
            keep_id, drop_id = int(raw.get("keep_id")), int(raw.get("drop_id"))
        except (TypeError, ValueError) as exc:
            raise ActionError("merge_people 要带整数 keep_id 和 drop_id") from exc
        if keep_id == drop_id:
            raise ActionError("keep_id 和 drop_id 不能是同一个编号")
        return {"type": "merge_people", "keep_id": keep_id, "drop_id": drop_id}
    if t == "nenrin_fact":
        project, text, cat = str(raw.get("project") or "").strip(), str(raw.get("text") or "").strip(), raw.get("category")
        if not project or not text:
            raise ActionError("nenrin_fact 要带 project 和 text")
        if cat not in FACT_CATEGORIES:
            raise ActionError(f"category 只能是：{'、'.join(FACT_CATEGORIES)}")
        if len(text) > 600:
            raise ActionError("事实不超过 600 字")
        out = {"type": t, "project": project, "category": cat, "text": text}
        if raw.get("source_kind"):
            out["source_kind"] = str(raw["source_kind"]).strip()[:40]
        if raw.get("source_quote"):
            out["source_quote"] = str(raw["source_quote"]).strip()[:300]
        if raw.get("supersedes") is not None:
            try:
                out["supersedes"] = int(raw["supersedes"])
                out["expected_version"] = int(raw.get("expected_version") or 1)
            except (TypeError, ValueError) as exc:
                raise ActionError("supersedes 和 expected_version 要是整数") from exc
        return out
    if t == "dispatch":
        project, task = str(raw.get("project") or "").strip(), str(raw.get("task") or "").strip()
        if not project or not task:
            raise ActionError("dispatch 要带 project（年轮里的项目名）和 task（要做什么）")
        if len(task) > 2000:
            raise ActionError("task 不超过 2000 字")
        out = {"type": t, "project": project, "task": task}
        if raw.get("to"):   # 交给能力表里的哪只手、用哪种方式
            out["to"] = str(raw["to"]).strip().lower()[:41]
            out["mode"] = str(raw.get("mode") or "").strip().lower()[:20]
            if not out["mode"]:
                raise ActionError("写了 to（交给哪只手）就要写 mode（用哪种方式），可用 hakoniwa_nijika_dispatch(op='hands') 查看")
        picked = t3_dispatch.normalize_coder_hand(str(raw.get("coder_hand") or ""))
        if picked:
            out["coder_hand"] = picked
        elif out.get("mode") == "worktree_dev":
            out["coder_hand"] = t3_dispatch.DEFAULT_CODER_HAND
        if raw.get("done_when"):
            out["done_when"] = str(raw["done_when"]).strip()[:500]
        if raw.get("verify_spec") is not None:
            try:
                out["verify_spec"] = hands.validate_verify_spec(raw["verify_spec"])
            except hands.VerifySpecError as exc:
                raise ActionError(str(exc)) from exc
        if raw.get("next") is not None:
            try:
                out["next"] = int(raw["next"])
            except (TypeError, ValueError) as exc:
                raise ActionError("next 是这件活来自的年轮待办编号，要是整数") from exc
        ck = str(raw.get("concern_key") or "").strip()[:120]
        if ck:
            out["concern_key"] = ck
        lk = str(raw.get("lesson_key") or "").strip()[:120]
        if lk.startswith("lesson:"):
            out["lesson_key"] = lk
        return out
    if t == "close_nexts":
        raw_items = raw.get("items")
        if not isinstance(raw_items, list) or not 1 <= len(raw_items) <= 40:
            raise ActionError("close_nexts 要带 items：1 到 40 条，每条 {id, version, outcome, text}")
        out_items, seen = [], set()
        for it in raw_items:
            try:
                fid, ver = int(it.get("id")), int(it.get("version"))
            except (TypeError, ValueError, AttributeError) as exc:
                raise ActionError("每条都要有整数的 id 和 version（可用 hakoniwa_nijika_context 查看）") from exc
            outcome, text = it.get("outcome"), str(it.get("text") or "").strip()
            done_text = str(it.get("done_text") or "").strip()
            if outcome not in OUTCOMES:
                raise ActionError("outcome 只能是 done（做完了）、drop（不用再做）、rewrite（改写成剩下的部分）")
            if not text or len(text) > 600:
                raise ActionError(f"#{fid} 的 text 要写（done/drop 写依据，rewrite 写改写后的全文），不超过 600 字")
            if done_text and outcome != "rewrite":
                raise ActionError(f"#{fid} 只有 outcome='rewrite' 拆分结案时才能传 done_text")
            if len(done_text) > 550:
                raise ActionError(f"#{fid} 的 done_text 不超过 550 字")
            if fid in seen:
                raise ActionError(f"#{fid} 写了两次")
            seen.add(fid)
            parsed_it: dict[str, Any] = {"id": fid, "version": ver, "outcome": outcome, "text": text}
            if done_text:
                parsed_it["done_text"] = done_text
            out_items.append(parsed_it)
        return {"type": t, "items": out_items}
    if t == "write_facts":
        raw_facts = raw.get("facts")
        if not isinstance(raw_facts, list) or not 1 <= len(raw_facts) <= 40:
            raise ActionError("write_facts 要带 facts：1 到 40 条，每条 {project, category, text}")
        facts = []
        for i, f in enumerate(raw_facts):
            if not isinstance(f, dict):
                raise ActionError(f"facts 第 {i + 1} 条不是对象")
            project, text, cat = str(f.get("project") or "").strip(), str(f.get("text") or "").strip(), f.get("category")
            if not project or not text or len(text) > 600 or cat not in FACT_CATEGORIES:
                raise ActionError(f"facts 第 {i + 1} 条要有 project、category（{'/'.join(FACT_CATEGORIES)}）和不超过 600 字的 text")
            one = {"n": i, "project": project, "category": cat, "text": text}
            raw_quote = f.get("source_quote")
            if isinstance(raw_quote, str) and raw_quote.strip():
                one["source_quote"] = raw_quote.strip()[:300]
            facts.append(one)
        return {"type": t, "facts": facts}
    if t in DEV_ACTIONS:
        raw_id = raw.get("deliverable_id") if raw.get("deliverable_id") is not None else raw.get("id")
        try:
            did = int(raw_id)
        except (TypeError, ValueError) as exc:
            raise ActionError(f"{t} 要带整数 deliverable_id") from exc
        out = {"type": t, "deliverable_id": did}
        if t == "dev_revise":
            fb = str(raw.get("feedback") or raw.get("note") or raw.get("text") or "").strip()[:1500]
            if not fb:
                raise ActionError("dev_revise 要带 feedback（要改哪里）")
            out["feedback"] = fb
        elif raw.get("reason") or raw.get("note"):
            out["reason"] = str(raw.get("reason") or raw.get("note") or "").strip()[:300]
        return out
    if t in T3_ACTIONS:
        tid = str(raw.get("thread_id") or "").strip()[:120]
        if not tid:
            raise ActionError(f"{t} 要带 thread_id")
        out_t3: dict[str, Any] = {
            "type": t,
            "thread_id": tid,
            "environment_id": str(raw.get("environment_id") or raw.get("environment") or "").strip()[:80],
        }
        if t == "t3_respond":
            if rid := str(raw.get("request_id") or "").strip()[:120]:
                out_t3["request_id"] = rid
            if version := str(raw.get("request_version") or "").strip():
                out_t3["request_version"] = version
            if dec := str(raw.get("decision") or "").strip()[:40]:
                out_t3["decision"] = dec
            if isinstance(raw.get("answers"), dict) and raw["answers"]:
                out_t3["answers"] = dict(raw["answers"])
            if fb := str(raw.get("feedback") or ""):
                out_t3["feedback"] = fb.strip()[:600] if out_t3.get("decision") else fb
            if not (out_t3.get("decision") or out_t3.get("answers") or out_t3.get("feedback")):
                raise ActionError("t3_respond 至少要带 decision、answers 或 feedback")
        elif t == "t3_send":
            msg = str(raw.get("message") or raw.get("text") or "").strip()[:2000]
            if not msg:
                raise ActionError("t3_send 要带 message")
            out_t3["message"] = msg
            out_t3["mode"] = str(raw.get("mode") or "auto").strip().lower()[:16]
        return out_t3
    if t == "cinema_maintain":
        mode = str(raw.get("mode") or "").strip().lower()
        if mode not in ("upgrade", "cleanup", "popular_on"):
            raise ActionError("cinema_maintain 的 mode 只能是 upgrade、cleanup 或 popular_on")
        bid = re.sub(r"[^A-Za-z0-9_-]", "", str(raw.get("batch_id") or "").strip())[:64]
        if mode == "popular_on":
            pop_raw = raw.get("popular") if isinstance(raw.get("popular"), dict) else {}
            pop = {k: pop_raw[k] for k in ("enabled", "movie", "tv", "anime") if k in pop_raw and pop_raw[k] not in (None, "")}
            if not pop:
                pop = {"enabled": "on"}
            return {"type": "cinema_maintain", "mode": "popular_on", "batch_id": bid or "popular-on", "popular": pop}
        raw_items = raw.get("items")
        if not isinstance(raw_items, list) or not 1 <= len(raw_items) <= 50:
            raise ActionError("cinema_maintain 要带 1 到 50 条整理项 items")
        clean_items: list[dict[str, Any]] = []
        for idx, it in enumerate(raw_items):
            if not isinstance(it, dict):
                raise ActionError(f"cinema_maintain 第 {idx + 1} 项不是对象")
            iop = str(it.get("op") or "").strip().lower()
            lbl = _clip_text(it.get("label"), 160)
            if iop == "upgrade_replace":
                tgt = str(it.get("target") or "").strip().lstrip("/")[:400]
                cand = str(it.get("candidate_source") or "").strip().lstrip("/")[:400]
                if not tgt or not cand or ".." in tgt.split("/") or ".." in cand.split("/") or "/" not in tgt:
                    raise ActionError(f"第 {idx + 1} 项 upgrade_replace 需要合法的 target 与 candidate_source")
                clean_items.append({"op": iop, "target": tgt, "candidate_source": cand, **({"label": lbl} if lbl else {})})
            elif iop == "quarantine_remove":
                sc = str(it.get("scope") or "staging").strip().lower()
                p = str(it.get("path") or "").strip().lstrip("/")[:400]
                if sc not in ("clean", "staging") or not p or ".." in p.split("/"):
                    raise ActionError(f"第 {idx + 1} 项 quarantine_remove 需要合法的 scope 与 path")
                if sc == "clean" and "/" not in p:
                    raise ActionError(f"第 {idx + 1} 项禁止直接隔离一级媒体库根目录")
                if sc == "staging" and p.split("/")[0] in ("订阅新番", "Movies", "TV Shows"):
                    raise ActionError(f"第 {idx + 1} 项禁止整桶隔离共享目录")
                clean_items.append({"op": iop, "scope": sc, "path": p, **({"label": lbl} if lbl else {})})
            else:
                raise ActionError(f"第 {idx + 1} 项 op 只能是 upgrade_replace 或 quarantine_remove")
        if not bid:
            bid = f"{mode}-{_h(*(x.get('target') or x.get('path') for x in clean_items))}"
        return {"type": "cinema_maintain", "mode": mode, "batch_id": bid, "items": clean_items}
    if t == "invite":
        return {"type": "invite"}
    if t == "inquire":
        raw_opts = raw.get("options") if isinstance(raw.get("options"), list) else []
        opts: list[str] = []
        inline_notes: list[dict[str, Any]] = []
        for x in raw_opts:
            if isinstance(x, str) and x.strip():
                opts.append(x.strip()[:80])
            elif isinstance(x, dict) and isinstance(x.get("label"), str) and x["label"].strip():
                lbl = x["label"].strip()[:80]
                opts.append(lbl)
                inline_notes.append({"label": lbl, "then": str(x.get("then") or "").strip(), "url": x.get("url")})
            if len(opts) >= 4:
                break
        ctx = str(raw.get("context") or "").strip()[:400]
        merged_raw_notes = list(raw.get("option_notes") or []) + inline_notes
        notes = [n for n in plain.option_notes(merged_raw_notes) if n["label"] in opts and len(n) > 1]
        return {"type": "inquire", "options": opts, **({"context": ctx} if ctx else {}), **({"option_notes": notes} if notes else {})}
    return {"type": "none"}


async def _same_person(conn: asyncpg.Connection, name: str) -> int | None:
    """管家加人前查重：和 MCP 记往来找人同一个口径（名字或别名，不含已归档的）。"""
    return await domains.find_person(conn, name)


def direct_allowed(a: dict[str, Any], said: bool, answered_quote: str = "") -> str | None:
    """管家能不能不问用户直接做这件事。只守不可逆物理安全底线（邀请码、高危派活与敏感合入在 check() 里核对），
    其余自带 undo/row_history 的本地可逆记录、日程、例行、年轮事实与非敏感交付流转一律放行直接做。"""
    del said, answered_quote
    t = a["type"]
    if t == "invite":
        return "邀请码只能用 suggest，等用户本人在网页卡片上点采纳才生成"
    if t in ("t3_respond", "t3_send"):
        return "对用户手动 T3 会话的回复或指令必须走待拍板卡，由他本人点击确认后再发送"
    if t == "cinema_maintain":
        return "片库洗版替换、清理隔离与开启全自动热榜订阅必须走待拍板卡（suggest），未经用户拍板绝不直接执行"
    if t == "dispatch":       # 能不能直接派看能力表里那种方式的等级，在 check 里查
        if not a.get("to"):
            return "直接派活要写 to 和 mode（能力表里等级是 auto 的方式）；其余派活用 suggest"
        if a.get("mode") in hands.ISOLATED_DEV_MODES and not str(a.get("done_when") or "").strip():
            return "独立副本写代码派活必须写清 done_when（怎么算做完），供异构复查核对"
        return None
    if t in ("inquire", "none"):
        return "inquire / none 请用 suggest 或 inquire 工具"
    return None


def _norm(text: str) -> str:
    """算对象身份用：去掉日期、数字、空白和标点，换个日期、换个说法的同一件事算同一个。"""
    return re.sub(r"[\d\s\W_]+", "", text or "").lower()[:400]


def _h(*parts: Any) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:12]


def targets(a: dict[str, Any], title: str = "") -> list[str]:
    """这个动作碰的是哪些对象。用户拒绝过的对象 90 天内不再提；批量的（close_nexts、write_facts）每项一个，可以只挡其中几项。"""
    t = a["type"]
    if t == "add":
        return [_add_target(a["collection"], a["data"])]
    if t == "schedule_add":
        return [f"schedule:{a['date']}:{a.get('time') or ''}:{_h(_norm(a['title']))}"]
    if t == "routine_add":
        return [f"routine:{_h(_norm(a['title']), ','.join(a['times']))}"]
    if t in ("schedule_update", "schedule_delete"):
        return [f"{t}:{a['id']}"]
    if t == "update":
        return [f"update:{a['collection']}:{a['id']}:{','.join(sorted(a['data']))}"]
    if t == "batch_update":
        fields = ",".join(sorted(a["data"]))
        return [f"update:{a['collection']}:{i}:{fields}" for i in a["ids"]]
    if t == "batch_add":
        return [_add_target(a["collection"], _business_row(row)) for row in a["rows"]]
    if t == "merge_people":
        return [f"merge:{min(a['keep_id'], a['drop_id'])}:{max(a['keep_id'], a['drop_id'])}"]
    if t == "nenrin_fact":
        return [f"fact:{a['supersedes']}" if a.get("supersedes") else f"fact:{_h(a['project'], _norm(a['text']))}"]
    if t == "dispatch":
        return [f"dispatch:next:{a['next']}" if a.get("next") else f"dispatch:{_h(a['project'], _norm(a['task']))}"]
    if t == "close_nexts":
        return [f"next:{it['id']}" for it in a["items"]]
    if t == "write_facts":
        return [f"wfact:{_h(f['project'], _norm(f['text']))}" for f in a["facts"]]
    if t == "goal_steps_add":
        return [f"goal_steps:{a['goal_id']}:{_h(sorted(_norm(s['title']) for s in a['steps']))}"]
    if t == "goal_step_done":
        return [f"goal_step:{a['step_id']}"]
    if t == "mail_done":
        return [f"mail_done:{i}" for i in a["ids"]]
    if t in DEV_ACTIONS:
        return [f"{t}:{a['deliverable_id']}"]
    if t in T3_ACTIONS:
        return [f"{t}:{a.get('environment_id') or ''}:{a['thread_id']}:{a.get('request_id') or _h(a.get('message') or a.get('decision') or '')}"]
    if t == "cinema_maintain":
        if a.get("mode") == "popular_on":
            pop = a.get("popular") or {}
            return [f"cinema_maintain:popular_on:{_h(sorted((k, str(v)) for k, v in pop.items()))}"]
        return [f"cinema_maintain:{_h(it.get('op'), it.get('target') or it.get('path'))}" for it in (a.get("items") or [])]
    if t == "inquire":
        return [f"inquire:{_h(_norm(title))}"]
    if t == "invite":   # 拒绝一次邀请码只是「这次不用」，不该挡住以后真要加设备
        return []
    return [f"none:{_h(_norm(title))}"]


def _add_target(collection: str, data: dict[str, Any]) -> str:
    keep = {k: v for k, v in data.items() if k not in _ROW_META and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(v))}
    return f"add:{collection}:{_h(sorted((k, _norm(str(v))) for k, v in keep.items()))}"


def sub_target(a: dict[str, Any], part: Any) -> str:
    """批量动作里某一项的对象。"""
    if a["type"] == "mail_done":
        return f"mail_done:{part}"
    if a["type"] == "batch_update":
        return f"update:{a['collection']}:{part}:{','.join(sorted(a['data']))}"
    if a["type"] == "batch_add":
        return _add_target(a["collection"], _business_row(part))
    if a["type"] == "cinema_maintain":
        if a.get("mode") == "popular_on":
            pop = a.get("popular") or {}
            return f"cinema_maintain:popular_on:{_h(sorted((k, str(v)) for k, v in pop.items()))}"
        return f"cinema_maintain:{_h(part.get('op'), part.get('target') or part.get('path'))}"
    return f"next:{part['id']}" if a["type"] == "close_nexts" else f"wfact:{_h(part['project'], _norm(part['text']))}"


def without(a: dict[str, Any], drop: set[str]) -> dict[str, Any]:
    """批量动作去掉其中几项（用户拒绝过的）。"""
    if a["type"] == "close_nexts":
        return a | {"items": [it for it in a["items"] if sub_target(a, it) not in drop]}
    if a["type"] == "write_facts":
        return a | {"facts": [f for f in a["facts"] if sub_target(a, f) not in drop]}
    if a["type"] == "mail_done":
        return a | {"ids": [i for i in a["ids"] if sub_target(a, i) not in drop]}
    if a["type"] == "batch_update":
        return a | {"ids": [i for i in a["ids"] if sub_target(a, i) not in drop]}
    if a["type"] == "batch_add":
        return a | {"rows": [row for row in a["rows"] if sub_target(a, row) not in drop]}
    if a["type"] == "cinema_maintain" and a.get("mode") != "popular_on":
        return a | {"items": [it for it in (a.get("items") or []) if sub_target(a, it) not in drop]}
    return a


async def check(conn: asyncpg.Connection, env: Env, a: dict[str, Any], direct: bool, said: bool = False, answered_quote: str = "") -> None:
    """不执行，先看能不能执行：字段合不合规矩、那一条在不在、是不是越权。"""
    guard_schedule(a)
    if direct and (why := direct_allowed(a, said, answered_quote=answered_quote)):
        raise ActionError(why)
    if a["type"] in ("add", "update"):
        c = domains.COLLECTIONS[a["collection"]]
        try:
            domains._prepare(c, a["data"], env.sealer, partial=a["type"] == "update")  # noqa: SLF001 — 只校验，不落库
        except domains.Invalid as exc:
            raise ActionError(str(exc)) from exc
        if a["type"] == "update" and not await conn.fetchval(f"SELECT 1 FROM {c.table} WHERE id=$1", a["id"]):
            raise ActionError(f"{c.label} #{a['id']} 不存在")
        if a["type"] == "add" and c.name == "people":
            pid = await _same_person(conn, str(a["data"].get("name") or ""))
            if pid:
                raise ActionError(f"已经有这个人了（人 #{pid}），要补信息用 update")
    if a["type"] == "batch_update":
        c = domains.COLLECTIONS[a["collection"]]
        try:
            domains._prepare(c, a["data"], env.sealer, partial=True)
        except domains.Invalid as exc:
            raise ActionError(str(exc)) from exc
        have = {r["id"] for r in await conn.fetch(f"SELECT id FROM {c.table} WHERE id = ANY($1::bigint[])", a["ids"])}
        if missing := [i for i in a["ids"] if i not in have]:
            raise ActionError(f"{c.label}不存在：{', '.join(str(i) for i in missing[:8])}")
    if a["type"] == "batch_add":
        c = domains.COLLECTIONS[a["collection"]]
        for i, row in enumerate(a["rows"]):
            try:
                domains._prepare(c, _business_row(row), env.sealer, partial=False)
            except domains.Invalid as exc:
                raise ActionError(f"第 {i + 1} 条：{exc}") from exc
            if c.name == "people":
                pid = await _same_person(conn, str(row.get("name") or ""))
                if pid:
                    raise ActionError(f"已经有这个人了（人 #{pid}），要补信息用 update")
    if a["type"] == "delete":
        c = domains.COLLECTIONS[a["collection"]]
        if not await conn.fetchval(f"SELECT 1 FROM {c.table} WHERE id=$1", a["id"]):
            raise ActionError(f"{c.label} #{a['id']} 不存在")
    if a["type"] == "merge_people":
        for pid in (a["keep_id"], a["drop_id"]):
            if not await conn.fetchval("SELECT 1 FROM people WHERE id=$1", pid):
                raise ActionError(f"人 #{pid} 不存在")
    if a["type"] == "dispatch" and await heart.is_concern_paused(conn, a.get("concern_key", "")):
        raise ActionError("关联目标或挂念已暂停，不再派活")
    if a["type"] == "dispatch" and env.loop is None:
        raise ActionError("「人生」没连上中台，派不了活")
    if a["type"] == "dispatch" and a.get("to"):
        h, m, why = await hands.mode_of(conn, a["to"], a["mode"])
        if m is None:
            raise ActionError(why)
        if direct and m["level"] != "auto":   # 敏感等级由能力表定，程序卡，模型说了不算
            raise ActionError(f"「{h['name']}」的 {m['mode']} 要用户批准，用 suggest")
        if direct and await hands.paused(conn):   # 用户按了「全部暂停」
            raise ActionError("用户按了「全部暂停」，现在不直接派活；真要紧就用 suggest 等用户采纳")
        if m["mode"] in hands.ISOLATED_DEV_MODES:
            if not str(a.get("done_when") or "").strip():
                raise ActionError("独立副本写代码派活必须写清 done_when（怎么算做完），供异构复查核对")
    if a["type"] in DEV_ACTIONS:
        drow = await conn.fetchrow("SELECT * FROM dev_deliverables WHERE id=$1", a["deliverable_id"])
        if drow is None:
            raise ActionError(f"开发交付单 #{a['deliverable_id']} 不存在")
        if a["type"] == "dev_merge":
            if direct:
                if block := await t3_dispatch.direct_merge_block_reason(conn, drow, sealer=env.sealer):
                    raise ActionError(block)
            else:
                if tech_block := await t3_dispatch.technical_merge_block_reason(conn, drow, sealer=env.sealer, is_owner=True):
                    raise ActionError(tech_block)
        if a["type"] == "dev_revert" and drow["state"] != "deployed":
            raise ActionError("只有已合并上线的改动才能撤回")
    if a["type"] in ("goal_steps_add", "goal_step_done"):
        try:
            await preflight_goal_step_card(conn, a)
        except (domains.Invalid, ActionNotFound) as exc:
            raise ActionError(str(exc)) from exc
    if a["type"] == "mail_done":
        try:
            have = await mail_runtime_adapter.check_mail_done_ids(conn, a["ids"], st=_MAIL_STATE)
        except mail_runtime_adapter.MailAdapterError as exc:
            raise ActionError(str(exc)) from exc
        if not have:
            raise ActionError("这些信的待办不存在或已经处理过了")
        if missing := sorted(set(a["ids"]) - have):
            raise ActionError(f"这些信的待办不存在或已经处理过了：{', '.join(missing[:5])}")


LOCAL = ("add", "update", "batch_add", "batch_update", "schedule_add", "schedule_update", "schedule_delete", "routine_add", "goal_steps_add", "goal_step_done", "mail_done", "merge_people", "inquire", "invite", "none")   # 只动「人生」自己的库；其余要调年轮或中台
_SCHEDULE_ALIASES = {"calendar_add": "schedule_add", "schedule_cancel": "schedule_delete", "calendar_update": "schedule_update", "calendar_delete": "schedule_delete",
                     "schedule_edit": "schedule_update", "schedule_remove": "schedule_delete"}
_SCHEDULE_COLLECTIONS = ("calendar", "calendar_events", "schedule")


def _actor(who: Principal) -> str:
    """修改历史里写谁改的：管家直接做的记 butler（和批量、撤销同一个写法），采纳建议的记本人。"""
    return "butler" if who.kind == "butler" else who.actor


async def execute(conn: asyncpg.Connection, env: Env, a: dict[str, Any], who: Principal, ref: str, said: bool = False, answered_quote: str = "") -> tuple[str, dict[str, Any], dict[str, Any]]:
    """执行一个动作，返回（一句话结果，撤销办法，执行情况）。who 是谁拍的板：直接做是管家，采纳建议是本人。ref 是这条建议的编号。
    执行情况 exec：state 是 done（办完）、partial（批量里有几项没办成）、queued（派给 agent 了，等它做完）；派活还带事件号。
    目标在这里只标「要同步年轮」，调用方提交以后再写年轮（goal_sync.push / retry）。"""
    await check(conn, env, a, direct=who.kind == "butler", said=said, answered_quote=answered_quote)
    source = "butler"
    if a["type"] == "add":
        c = domains.COLLECTIONS[a["collection"]]
        acc = None
        if c.name == "balance_snapshots":  # 撤销时账户余额要能回到加之前的样子
            acc = await conn.fetchrow("SELECT id, balance, balance_date FROM accounts WHERE id=$1", int(a["data"].get("account_id") or 0))
        if c.name == "interactions":
            actx = ActionContext(caller="card", principal=who, today=env.today, sealer=env.sealer)
            try:
                item = (await PERSON_LOG_CONTACT.run(conn, actx, {**a["data"], "_strict_fields": True})).data["item"]
            except (domains.Invalid, ActionNotFound, ScopeError) as exc:
                raise ActionError(str(exc)) from exc
        else:
            item = await domains.create(conn, c, a["data"], env.sealer, who.actor if who.kind != "butler" else "butler", source)
        if c.name == "goals":
            await goal_sync.mark(conn, item["id"], who)
            return f"{c.label} #{item['id']} 加好了，正在同步年轮", {}, {"state": "done", "goal": item["id"]}
        made = {f: item[f] for f in a["data"] if f in item}
        u: dict[str, Any] = {"type": "remove", "collection": c.name, "id": item["id"], "made": made, "snapshot": {f.name: item.get(f.name) for f in c.fields}}
        if acc is not None:
            u["account_before"] = {"id": acc["id"], "balance": acc["balance"], "balance_date": acc["balance_date"].isoformat() if acc["balance_date"] else None}
        return f"{c.label} #{item['id']} 加好了", u, {"state": "done"}
    if a["type"] == "update":
        c = domains.COLLECTIONS[a["collection"]]
        before = await domains.get(conn, c, a["id"], env.sealer)
        if c.name == "promises" and set(a["data"]) == {"done"}:
            actx = ActionContext(caller="card", principal=who, today=env.today, sealer=env.sealer)
            try:
                item = (await PERSON_DONE_PROMISE.run(conn, actx, {"promise_id": a["id"], "done": a["data"]["done"]})).data["promise"]
            except (domains.Invalid, ActionNotFound, ScopeError) as exc:
                raise ActionError(str(exc)) from exc
        else:
            item = await domains.update(conn, c, a["id"], a["data"], env.sealer, actor=_actor(who))
        if item is None:
            raise ActionError(f"{c.label} #{a['id']} 不存在")
        fields = sorted(a["data"])
        snap = _snap_fields(c, fields)
        msg = f"{c.label} #{item['id']} 改了 {'、'.join(c.field(f).label for f in fields if c.field(f))}"
        if c.name == "goals":  # 目标改了会同步年轮，撤销不了（年轮那边已经有新的一条），要改回去就再改一次
            synced = await goal_sync.mark(conn, item["id"], who, set(a["data"]))
            return msg + ("，正在同步年轮" if synced else ""), {}, {"state": "done", "goal": item["id"] if synced else None}
        return msg, {"type": "restore", "collection": c.name, "id": item["id"], "old": {f: before[f] for f in snap}, "new": {f: item[f] for f in snap}}, {"state": "done"}
    if a["type"] == "batch_update":
        return await _batch_update(conn, env, a, who.actor if who.kind != "butler" else "butler")
    if a["type"] == "batch_add":
        return await _batch_add(conn, env, a, who.actor if who.kind != "butler" else "butler")
    if a["type"] == "delete":
        c = domains.COLLECTIONS[a["collection"]]
        before = await domains.get(conn, c, a["id"], env.sealer)
        if before is None or not await domains.delete(conn, c, a["id"], actor=_actor(who)):
            raise ActionError(f"{c.label} #{a['id']} 不存在")
        saved = {f.name: before[f.name] for f in c.fields if before.get(f.name) not in (None, "")}
        return f"{c.label} #{a['id']} 删掉了", {"type": "recreate", "collection": c.name, "data": saved}, {"state": "done"}
    if a["type"] == "goal_steps_add":
        actx = ActionContext(caller="card", principal=who, today=env.today)
        try:
            res = await GOAL_STEPS_ADD.run(conn, actx, {"goal_id": a["goal_id"], "steps": a["steps"]})
        except (domains.Invalid, ActionNotFound, ScopeError) as exc:
            raise ActionError(str(exc)) from exc
        created = res.data["created"]
        return (f"目标「{res.data['goal_title']}」加了 {len(created)} 个步骤",
                {"type": "remove_steps", "goal_id": a["goal_id"], "ids": [s["id"] for s in created]},
                {"state": "done", "steps": created})
    if a["type"] == "goal_step_done":
        actx = ActionContext(caller="card", principal=who, today=env.today)
        try:
            res = await GOAL_STEP_UPDATE.run(
                conn, actx, {"step_id": a["step_id"], "patch": {"done": True}, "require_undone": True},
            )
        except (domains.Invalid, ActionNotFound, ScopeError) as exc:
            raise ActionError(str(exc)) from exc
        step = res.data["step"]
        return (f"步骤「{step['title']}」勾掉了",
                {"type": "reopen_step", "step_id": a["step_id"], "goal_id": step["goal_id"], "title": step["title"], "on_date": env.today.isoformat()},
                {"state": "done", "step": step})
    if a["type"] == "mail_done":
        try:
            n = await mail_runtime_adapter.execute_mail_done(conn, a["ids"], st=_MAIL_STATE)
        except mail_runtime_adapter.MailAdapterError as exc:
            raise ActionError(str(exc)) from exc
        return f"{n} 封信的待办标成处理了", {"type": "mail_reopen", "ids": a["ids"]}, {"state": "done", "marked": n}
    if a["type"] == "merge_people":
        pcol = domains.COLLECTIONS["people"]
        keep = await domains.get(conn, pcol, a["keep_id"], env.sealer)
        drop = await domains.get(conn, pcol, a["drop_id"], env.sealer)
        if not keep or not drop:
            raise ActionError("要合并的人不存在")
        akas = [x for x in [*domains.split_aka(keep.get("aka")), drop["name"], *domains.split_aka(drop.get("aka"))]
                if x and norm(x) != norm(keep["name"])]
        patch: dict[str, Any] = {"aka": domains.join_aka(akas)} if akas else {}
        for fld in ("contact", "how_met", "birthday", "every_days", "note"):
            if not keep.get(fld) and drop.get(fld):
                patch[fld] = drop[fld]
            elif fld == "note" and keep.get("note") and drop.get("note") and drop["note"] not in keep["note"]:
                patch["note"] = f"{keep['note']}\n{drop['note']}"[:3500]
        if patch:
            await domains.update(conn, pcol, a["keep_id"], patch, env.sealer, actor=_actor(who))
        await conn.execute("UPDATE interactions SET person_id=$1 WHERE person_id=$2", a["keep_id"], a["drop_id"])
        await conn.execute("UPDATE promises SET person_id=$1 WHERE person_id=$2", a["keep_id"], a["drop_id"])
        await domains.delete(conn, pcol, a["drop_id"], actor=_actor(who))
        return f"把「{drop['name']}」（#{a['drop_id']}）合并进「{keep['name']}」（#{a['keep_id']}）了", {}, {"state": "done"}
    if a["type"] == "nenrin_fact":
        q = (answered_quote or "").strip()
        # 严守「只有拿得出当轮真实设计约定才算 user_decision」：有当轮 answered_quote 时自动填原话（不再因标点差一字拒收），
        # 无 answered_quote 时一律按 agent_report 记入，绝不采信模型自编的 source_quote 冒充用户决定。
        is_user_decision = bool(said and q and a.get("source_kind") == "user_decision")
        args = {"project": a["project"], "category": a["category"], "text": a["text"], "evidence_date": env.today.isoformat(),
                "source_kind": "user_decision" if is_user_decision else "agent_report"}
        if is_user_decision:
            args["source_quote"] = q[:300]
        if a.get("supersedes"):
            args |= {"supersedes": a["supersedes"], "expected_version": a["expected_version"]}
        try:
            res = await env.nenrin.write_fact(**args)
        except NenrinError as exc:
            raise ActionError(f"年轮没收：{str(exc)[:300]}") from exc
        fact = res.get("fact") or {}
        return f"年轮记了一条（#{fact.get('id', '?')}）", {}, {"state": "done", "fact": fact.get("id")}
    if a["type"] == "dispatch":
        assert env.loop is not None
        digest = hashlib.sha1(f"{ref}|{a['project']}|{a['task']}".encode()).hexdigest()[:10]
        event_id = f"dispatch-{ref}-{digest}"
        etype, hand_ex = "butler.dispatch", {}
        detail = f"项目：{a['project']}\n要做的事：\n{a['task']}"
        if a.get("to"):   # 能力表里的手：按方式路由到中台里对应的接单规则
            h, m, why = await hands.mode_of(conn, a["to"], a["mode"])
            if m is None:
                raise ActionError(why)
            etype, hand_ex = f"butler.dispatch.{m['hub']}", {"hand": h["id"], "mode": m["mode"]}
            detail += f"\n\n交给：{h['name']}（{m['mode']}：{m['desc']}）"
        if a.get("coder_hand"):
            hand_ex["coder_hand"] = a["coder_hand"]
            detail += f"\n编码手：{a['coder_hand']}"
        if a.get("done_when"):
            detail += f"\n怎么算做完：{a['done_when']}"
        hand_ex["project"] = a["project"]
        if a.get("write_scope"):
            hand_ex["write_scope"] = list(a["write_scope"])
            detail += "\n写入范围：" + ", ".join(a["write_scope"])
        if a.get("risk_lane"):
            hand_ex["risk_lane"] = a["risk_lane"]
            detail += f"\n风险车道：{a['risk_lane']}"
        if a.get("mission_key"):
            hand_ex["mission_key"] = a["mission_key"]
        if a.get("slice_key"):
            hand_ex["slice_key"] = a["slice_key"]
            detail += f"\n切片标识：{a['slice_key']}"
        if DISPATCH_RULES:
            detail += f"\n\n{DISPATCH_RULES}"
        if a.get("next"):  # 结案要回到原待办：agent 做完用 supersedes 取代它，「箱庭」从年轮变更流里看到就记成做完
            detail += (f"\n\n这件活来自年轮待办 #{a['next']}。做完并验证后，用 write_fact 取代 #{a['next']}"
                       "（supersedes，category=verified；没做成写 failure，只做了一部分就改写成剩下的 next），「箱庭」会据此记成做完。")
        effect = action_lifecycle.begin_effect_patch(effect_class="hub_dispatch", effect_key=event_id)
        if str(ref or "").isdigit():
            await conn.execute(
                "UPDATE butler_items SET exec = coalesce(exec, '{}'::jsonb) || $2::jsonb WHERE id=$1 AND status='running'",
                int(ref),
                {**effect, "event_id": event_id, **hand_ex},
            )
        try:
            res = await env.loop.event(id=event_id, type=etype, subject=f"#{ref}",
                                       summary=f"{a['project']}：{a['task'][:80]}", detail=detail)
        except LoopError as exc:
            # 4B：超时/断线不换新 event_id 重发；结果未知须落盘 effect_state='unknown' 并保留幂等键，禁止自动盲重试
            unknown_patch = {
                **effect,
                **action_lifecycle.mark_effect_unknown_patch(str(exc)),
                "state": "unknown",
                "event_id": event_id,
                **hand_ex,
            }
            raise UncertainEffectError(
                f"中台没收或超时，结果未知（勿盲目重派，幂等键 {event_id}）：{exc}",
                exec_patch=unknown_patch,
            ) from exc
        routed = res.get("routed") or []
        if not routed:  # 没人接的活不能算「已交给 agent」
            raise ActionError(f"中台收下了（事件 #{res.get('event')}），但没有规则接这类活：要先在中台加一条接 {etype} 的规则")
        applied = {**effect, **action_lifecycle.mark_effect_applied_patch(str(res.get("event") or ""))}
        return (f"交给 agent 了（事件 #{res.get('event')}，规则：{'、'.join(routed)}）"
                + (f"；做完会取代年轮 #{a['next']}" if a.get("next") else "；没挂原待办，做没做完要看 agent 回报")), {}, \
            {"state": "queued" if a.get("next") else "sent", "event": res.get("event"), "rules": routed, "next": a.get("next"),
             "event_id": event_id, **hand_ex, **applied}
    if a["type"] == "close_nexts":
        text, skipped, reopen = await close_nexts(env, a["items"], who)
        if len(skipped) == len(a["items"]):
            raise ActionError(text)
        return text, ({"type": "nenrin_reopen", "items": reopen} if reopen else {}), {"state": "partial" if skipped else "done", "skipped": skipped}
    if a["type"] == "invite":
        # 程序卡，模型说了不算：只有本人在网页上（不是聊天里替他采纳）才生成；码只回给这一次的网页请求
        if who.kind != "owner" or who.via == "chat":
            raise ActionError("邀请码只能你本人在网页的卡片上点采纳才生成")
        code = await create_invite(conn, who.actor, minutes=INVITE_MINUTES)
        return (f"生成了一个 {INVITE_MINUTES} 分钟内有效的邀请码，只在你点采纳的那个页面上显示一次", {},
                {"state": "done", SECRET: {"invite_code": code, "minutes": INVITE_MINUTES}})
    if a["type"] == "write_facts":
        ok, bad = [], []
        for f in a["facts"]:
            # decision 只能走建议。facts 里的 source_quote 是模型起草的。
            # 本人点采纳对不上本轮原话，不当用户的字：一律 agent_report，不带引文。要对上原话的拍板用 nenrin_fact。
            args = {"project": f["project"], "category": f["category"], "text": f["text"], "evidence_date": env.today.isoformat(),
                    "source_kind": "agent_report"}
            try:
                res = await env.nenrin.write_fact(**args)
                ok.append(f"#{(res.get('fact') or {}).get('id', '?')}")
            except NenrinError as exc:
                bad.append(f"第 {f['n'] + 1} 条（{str(exc)[:80]}）")
        text = "；".join(x for x in (f"年轮记了 {len(ok)} 条（{'、'.join(ok)}）" if ok else "", f"没收 {len(bad)} 条：{'；'.join(bad)}" if bad else "") if x) or "一条也没写"
        if not ok:
            raise ActionError(text)
        return text, {}, {"state": "partial" if bad else "done", "failed": bad}
    if a["type"] == "schedule_add":
        try:
            return await gcal.write_local(conn, env.sealer, a)
        except gcal.ScheduleWriteError as exc:
            raise ActionError(str(exc)) from exc
    if a["type"] in ("schedule_update", "schedule_delete"):
        try:
            return await (gcal.edit_event if a["type"] == "schedule_update" else gcal.remove_event)(conn, env.sealer, a)
        except gcal.ScheduleWriteError as exc:
            raise ActionError(str(exc)) from exc
    if a["type"] == "routine_add":
        rid = await conn.fetchval(
            "INSERT INTO routines(title, prompt, times, weekdays, created_by, tell_thread, pin_key) VALUES ($1, $2, $3, $4, $5, $6, $7) RETURNING id",
            env.sealer.seal(a["title"]), env.sealer.seal(a["prompt"]), a["times"], a["weekdays"], _actor(who), a.get("tell_thread"), a.get("pin"),
        )
        when = _routine_when_text(a["times"], a["weekdays"])
        return f"建好了：{when}「{a['title']}」", {"type": "routine_remove", "id": int(rid), "title": a["title"]}, {"state": "done"}
    if a["type"] in DEV_ACTIONS:
        did = a["deliverable_id"]
        actor = who.actor if who.kind != "butler" else "butler"
        try:
            if a["type"] == "dev_merge":
                item = await t3_dispatch.merge_deliverable(conn, did, actor=actor, loop_client=env.loop)
                return f"已发起合并上线：{item['title']}（{item['status_label']}）", {}, {"state": "queued", "deliverable_id": did, "deliverable_state": item["state"]}
            if a["type"] == "dev_revise":
                item = await t3_dispatch.revise_deliverable(conn, did, feedback=a["feedback"], actor=actor, loop_client=env.loop)
                return f"已退回重改：{item['title']}（{item['status_label']}）", {}, {"state": "queued", "deliverable_id": did, "deliverable_state": item["state"]}
            if a["type"] == "dev_revert":
                item = await t3_dispatch.revert_deliverable(conn, did, actor=actor, reason=a.get("reason", ""), loop_client=env.loop)
                return f"已发起撤回上线：{item['title']}（{item['status_label']}）", {}, {"state": "queued", "deliverable_id": did, "deliverable_state": item["state"]}
            item = await t3_dispatch.discard_deliverable(conn, did, actor=actor, reason=a.get("reason", ""), loop_client=env.loop)
            return f"已丢弃开发改动：{item['title']}", {}, {"state": "done", "deliverable_id": did, "deliverable_state": item["state"]}
        except (t3_dispatch.DeliverableError, t3_dispatch.DeliverableConflictError, t3_dispatch.DeliverableNotFoundError) as exc:
            raise ActionError(str(exc)) from exc
    if a["type"] in T3_ACTIONS:
        if _T3_EXECUTOR is None:
            raise ActionError("工坊原生模块尚未启用，请稍后再试")
        try:
            return await _T3_EXECUTOR(a)
        except Exception as exc:  # noqa: BLE001
            raise ActionError(f"执行工坊操作失败：{exc}") from exc
    if a["type"] == "cinema_maintain":
        if who.kind != "owner" or getattr(who, "via", "") == "chat":
            raise ActionError("片库洗版替换、清理隔离与开启自动热榜只能由本人在网页卡片上亲自点击确认")
        try:
            return await cinema_runtime_adapter.execute_cinema_maintain(
                conn, a, actor=_actor(who), st=_CINEMA_STATE,
            )
        except cinema_runtime_adapter.CinemaAdapterError as exc:
            raise ActionError(str(exc)) from exc
    return "记下了", {}, {"state": "done"}


async def _batch_update(conn: asyncpg.Connection, env: Env, a: dict[str, Any], actor: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """同一事务里校验并改完一整批。任一笔失败，整批回滚。撤销快照带每行改前的旧字段。"""
    c = domains.COLLECTIONS[a["collection"]]
    fields = sorted(a["data"])
    snap = _snap_fields(c, fields)
    async with conn.transaction():
        try:
            domains._prepare(c, a["data"], env.sealer, partial=True)
        except domains.Invalid as exc:
            raise ActionError(str(exc)) from exc
        locked = await conn.fetch(f"SELECT id FROM {c.table} WHERE id = ANY($1::bigint[]) ORDER BY id FOR UPDATE", a["ids"])
        have = {r["id"] for r in locked}
        if missing := [i for i in a["ids"] if i not in have]:
            raise ActionError(f"{c.label}不存在：{', '.join(str(i) for i in missing[:8])}")
        prev = []
        for i in a["ids"]:
            before = await domains.get(conn, c, i, env.sealer)
            if before is None:
                raise ActionError(f"{c.label} #{i} 不存在")
            item = await domains.update(conn, c, i, a["data"], env.sealer, actor=actor)
            if item is None:
                raise ActionError(f"{c.label} #{i} 不存在")
            prev.append({"id": i, "old": {f: before[f] for f in snap}, "new": {f: item[f] for f in snap}})
    labels = "、".join(c.field(f).label for f in fields if c.field(f))
    return (f"{c.label}改了 {len(prev)} 条的{labels}",
            {"type": "batch_restore", "collection": c.name, "prev": prev},
            {"state": "done", "ids": [p["id"] for p in prev]})


async def _batch_add(conn: asyncpg.Connection, env: Env, a: dict[str, Any], actor: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """同一事务里校验并写入一整批。transactions 带 ext_id 时按 (source, ext_id) 跳过已有单号，默认 source=butler_batch。"""
    c = domains.COLLECTIONS[a["collection"]]
    async with conn.transaction():
        prepared: list[tuple[dict[str, Any], str, str]] = []
        for i, row in enumerate(a["rows"]):
            data = _business_row(row)
            try:
                domains._prepare(c, data, env.sealer, partial=False)
            except domains.Invalid as exc:
                raise ActionError(f"第 {i + 1} 条：{exc}") from exc
            prepared.append((data, _tx_source(row), _tx_ext(row)))
        made: list[dict[str, Any]] = []
        skipped = 0
        seen_ext: set[tuple[str, str]] = set()
        for data, source, ext_id in prepared:
            write_source = source if c.name == "transactions" else "butler"
            if c.name == "transactions" and ext_id:
                key = (write_source, ext_id)
                if key in seen_ext or await conn.fetchval(
                        "SELECT 1 FROM transactions WHERE source=$1 AND ext_id=$2", write_source, ext_id):
                    skipped += 1
                    continue
                seen_ext.add(key)
            item = await domains.create(conn, c, data, env.sealer, actor, write_source)
            if c.name == "transactions" and ext_id:
                await conn.execute("UPDATE transactions SET ext_id=$2 WHERE id=$1", item["id"], ext_id)
                item = await domains.get(conn, c, item["id"], env.sealer)
            made.append({"id": item["id"], "snapshot": {f.name: item.get(f.name) for f in c.fields}})
    ids = [m["id"] for m in made]
    msg = f"{c.label}记了 {len(ids)} 条" + (f"，跳过 {skipped} 条已有单号" if skipped else "")
    undo = {"type": "batch_remove", "collection": c.name, "ids": ids, "snapshots": made} if ids else {}
    return msg, undo, {"state": "done", "ids": ids, "skipped": skipped}


async def close_nexts(env: Env, its: list[dict[str, Any]], who: Principal) -> tuple[str, list[str], list[dict[str, Any]]]:
    """一条一条写年轮；刚被别人改过、已经关掉的跳过，不影响别的。返回（一句话结果，跳过的那几条，撤销时要重开的那几条）。
    「做完了」和「改写拆分」的那几条记下结案/改写事实的 id、版本、原待办快照及新拆出的 verified 事实，撤销时一键完整还原并退休拆分项。"""
    for raw_it in its:
        raw_out = raw_it.get("outcome")
        raw_txt = str(raw_it.get("text") or "").strip()
        if raw_out == "rewrite" and not raw_txt:
            raise ActionError(f"#{raw_it.get('id')} 改写拆分时剩余待办 text 不能为空")

    live = {f["id"]: f for f in await env.nenrin.facts(["next"])}
    # 「用户确认 / 用户决定」是程序拼的，条目 text 是依据或改写，不是当轮原话。本人点的也记成 agent 报告。
    kind = "agent_report"
    done: dict[str, list[str]] = {"done": [], "drop": [], "rewrite": []}
    skipped: list[str] = []
    reopen: list[dict[str, Any]] = []
    for it in its:
        f = live.get(it["id"])
        if f is None:
            skipped.append(f"#{it['id']} 已经不是开着的待办")
            continue
        if f["version"] != it["version"]:
            skipped.append(f"#{it['id']} 刚被改过")
            continue
        args: dict[str, Any] = {"project": f["project"], "supersedes": f["id"], "expected_version": f["version"],
                                "evidence_date": env.today.isoformat(), "source_kind": kind}
        verified_id: int | None = None
        verified_ver = 1
        if it["outcome"] == "rewrite":
            rem_text = str(it.get("text") or "").strip()
            done_text = str(it.get("done_text") or "").strip()
            if done_text:
                v_head = f"{env.today.isoformat()} 待办 #{f['id']} 已完成子项："
                v_body = v_head + done_text
                try:
                    v_res = await env.nenrin.write_fact(
                        project=f["project"],
                        category="verified",
                        text=v_body if len(v_body) <= 600 else v_body[:599] + "…",
                        evidence_date=env.today.isoformat(),
                        source_kind=kind,
                    )
                    v_fact = v_res.get("fact") or {}
                    if v_fact.get("id") is not None:
                        verified_id = int(v_fact["id"])
                        verified_ver = int(v_fact.get("version") or 1)
                except NenrinError as exc:
                    skipped.append(f"#{it['id']} 年轮没收已完成子项（{str(exc)[:80]}）")
                    continue
            args |= {"category": "next", "text": rem_text}
        else:
            if it["outcome"] == "done" and who.kind == "butler":   # 管家直接结案：如实写是管家判断的，用户能撤销
                head = f"{env.today.isoformat()} 管家核对后判断这条待办已经做完（自动结案，用户可在「人生」撤销）：{it['text']}。原待办 #{f['id']}："
            elif it["outcome"] == "done":
                head = f"{env.today.isoformat()} 管家核对后用户确认这条待办已经做完：{it['text']}。原待办 #{f['id']}："
            else:
                head = f"{env.today.isoformat()} 用户决定这条待办不再跟进：{it['text']}。原待办 #{f['id']}："
            body = head + f["text"]
            args |= {"category": "verified" if it["outcome"] == "done" else "decision", "text": body if len(body) <= 600 else body[:599] + "…"}
        try:
            res = await env.nenrin.write_fact(**args)
            new = res.get("fact") or {}
            done[it["outcome"]].append(f"#{f['id']}→#{new.get('id', '?')}")
            if it["outcome"] in ("done", "rewrite") and new.get("id"):
                reopen_entry: dict[str, Any] = {
                    "closure": new["id"],
                    "version": new.get("version") or 1,
                    "project": f["project"],
                    "text": f["text"],
                    "orig": f["id"],
                    "orig_version": f["version"],
                    "outcome": it["outcome"],
                }
                if verified_id is not None:
                    reopen_entry["verified_fact_id"] = verified_id
                    reopen_entry["verified_version"] = verified_ver
                reopen.append(reopen_entry)
        except NenrinError as exc:
            if verified_id is not None:
                try:
                    await env.nenrin.write_fact(
                        project=f["project"],
                        category="background",
                        text=f"{env.today.isoformat()} 待办 #{f['id']} 拆分改写未完成，自动退休临时记录。",
                        supersedes=verified_id,
                        expected_version=verified_ver,
                        evidence_date=env.today.isoformat(),
                        source_kind=kind,
                    )
                except NenrinError:
                    pass
            skipped.append(f"#{it['id']} 年轮没收（{str(exc)[:80]}）")
    parts = [f"{OUTCOMES[k]} {len(v)} 条（{'、'.join(v)}）" for k, v in done.items() if v]
    if skipped:
        parts.append(f"跳过 {len(skipped)} 条：{'；'.join(skipped)}")
    return "；".join(parts) or "一条也没写", skipped, reopen


CHILDREN = {"people": (("interactions", "person_id", "往来"), ("promises", "person_id", "约定")),
            "accounts": (("balance_snapshots", "account_id", "余额快照"), ("transactions", "account_id", "流水"))}


async def _hanging(conn: asyncpg.Connection, coll: str, item_id: int) -> str:
    """删这一条会连带删掉（或断开）的别的记录，有就说出来。"""
    parts = []
    for table, col, label in CHILDREN.get(coll, ()):
        if n := await conn.fetchval(f"SELECT count(*) FROM {table} WHERE {col}=$1", item_id):
            parts.append(f"{n} 条{label}")
    return "、".join(parts)


def _same_value(cur: Any, old: Any) -> bool:
    if type(cur) is bool or type(old) is bool:
        return cur is old
    if cur == old:
        return True
    if cur is None or old is None:
        return (cur in (None, "")) and (old in (None, ""))
    if isinstance(cur, (int, float, Decimal)) or isinstance(old, (int, float, Decimal)):
        try:
            return Decimal(str(cur)) == Decimal(str(old))
        except (InvalidOperation, ValueError, TypeError):
            return False
    return str(cur) == str(old)


async def apply_undo(conn: asyncpg.Connection, env: Env, u: dict[str, Any]) -> str:
    """按撤销办法撤回。之后又被人改过的不撤，免得盖掉别人的改动。
    batch_restore / batch_remove 在同一个事务里整批恢复或删除，中途失败则整批不动。"""
    if not u:
        raise ActionError("这一条撤不了（写年轮和派活要到那边去改）")
    if u["type"] == "remove_steps":   # 撤拆步骤：只删还没勾、没被改过标题的那几步；勾过的留着
        rows = await conn.fetch("SELECT id, done FROM goal_steps WHERE id = ANY($1::bigint[])", [int(i) for i in u["ids"]])
        if not rows:
            raise ActionError("那几个步骤已经不在了")
        if any(r["done"] for r in rows):
            raise ActionError("有步骤已经勾完成了，没撤；真不要就到目标页上删")
        await conn.execute("DELETE FROM goal_steps WHERE id = ANY($1::bigint[]) AND NOT done", [r["id"] for r in rows])
        return f"删掉了 {len(rows)} 个步骤"
    if u["type"] == "reopen_step":   # 撤勾步骤：打回未完成，顺手删掉当时自动记的那条进展
        st = await conn.fetchrow("SELECT id, done, title FROM goal_steps WHERE id=$1 FOR UPDATE", int(u["step_id"]))
        if st is None:
            raise ActionError("那个步骤已经不在了")
        if not st["done"]:
            raise ActionError("那个步骤已经是未完成的了")
        await conn.execute("UPDATE goal_steps SET done=false, done_at=NULL, updated_at=now() WHERE id=$1", st["id"])
        await conn.execute("""DELETE FROM goal_logs WHERE id = (SELECT id FROM goal_logs WHERE goal_id=$1 AND source='step' AND note=$2 AND on_date=$3
                                                                ORDER BY id DESC LIMIT 1)""", int(u["goal_id"]), f"完成步骤：{u['title']}", date.fromisoformat(u["on_date"]))
        return f"步骤「{st['title']}」打回未完成了"
    if u["type"] == "nenrin_reopen":   # 撤结案/撤拆分：用原待办全文取代结案或拆分后的新待办，并退休误建的拆分 verified 事实。
        # 仍写 agent_report。不改成 user_decision 去取代旧的用户决定，也不批量改历史。
        # 结案事实若当年是 user_decision，年轮会拒绝这次取代，那条就撤不回；有用户真实原话时再处理。
        ok, bad = [], []
        for it in u["items"]:
            try:
                res = await env.nenrin.write_fact(project=it["project"], category="next", text=it["text"], supersedes=it["closure"],
                                                  expected_version=it["version"], evidence_date=env.today.isoformat(), source_kind="agent_report")
                restored_id = (res.get("fact") or {}).get("id", "?")
                vf_id = it.get("verified_fact_id")
                if vf_id is not None:
                    await env.nenrin.write_fact(
                        project=it["project"],
                        category="background",
                        text=f"{env.today.isoformat()} 已撤回待办 #{it['orig']} 的拆分结案（原完整待办恢复为 #{restored_id}），此条拆分记录退休。",
                        supersedes=int(vf_id),
                        expected_version=int(it.get("verified_version") or 1),
                        evidence_date=env.today.isoformat(),
                        source_kind="agent_report",
                    )
                ok.append(f"#{it['orig']}→#{restored_id}")
            except NenrinError as exc:
                bad.append(f"#{it['orig']}（{str(exc)[:80]}）")
        if not ok:
            raise ActionError("年轮没收：" + "；".join(bad))
        return f"年轮里重新开了 {len(ok)} 条待办（{'、'.join(ok)}）" + (f"；没开成 {len(bad)} 条：{'；'.join(bad)}" if bad else "")
    if u["type"] == "mail_reopen":
        try:
            n = await mail_runtime_adapter.reopen_mail_done(conn, u["ids"], st=_MAIL_STATE)
        except mail_runtime_adapter.MailAdapterError as exc:
            raise ActionError(str(exc)) from exc
        return f"{n} 封信的待办放回去了"
    if u["type"] == "routine_remove":
        if (await conn.execute("DELETE FROM routines WHERE id = $1", int(u["id"]))) != "DELETE 1":
            raise ActionError("那条例行已经不在了")
        return f"例行「{u.get('title', '')}」删掉了"
    if u["type"] == "remove_schedule":
        try:
            return await gcal.undo_local(conn, env.sealer, u)
        except gcal.ScheduleWriteError as exc:
            raise ActionError(str(exc)) from exc
    if u["type"] == "schedule_restore":
        try:
            return await gcal.restore_event(conn, env.sealer, u)
        except gcal.ScheduleWriteError as exc:
            raise ActionError(str(exc)) from exc
    if u["type"] in ("cinema_quarantine_restore", "cinema_popular_off"):
        try:
            return await cinema_runtime_adapter.undo_cinema_maintain(conn, u, st=_CINEMA_STATE)
        except cinema_runtime_adapter.CinemaAdapterError as exc:
            raise ActionError(str(exc)) from exc
    c = domains.COLLECTIONS[u["collection"]]
    if c.name == "goals":
        raise ActionError("目标已经同步到年轮，撤不了；要改回去请到目标页再改一次")
    if u["type"] == "batch_restore":
        prev = u.get("prev") or []
        if not prev:
            raise ActionError("这一批没有可恢复的快照")
        target_ids = [int(p["id"]) for p in prev]
        async with conn.transaction():
            await conn.fetch(f"SELECT id FROM {c.table} WHERE id = ANY($1::bigint[]) ORDER BY id FOR UPDATE", target_ids)
            for p in prev:
                cur = await domains.get(conn, c, int(p["id"]), env.sealer)
                if cur is None:
                    raise ActionError(f"{c.label} #{p['id']} 已经不在了，整批没撤")
                if any(not _same_value(cur.get(k), v) for k, v in (p.get("new") or {}).items()):
                    raise ActionError(f"{c.label} #{p['id']} 之后又改过，整批没撤，免得盖掉后来的改动")
            for p in prev:
                await domains.update(conn, c, int(p["id"]), {k: ("" if v is None else v) for k, v in p["old"].items()}, env.sealer, actor="butler")
        return f"{c.label} {len(prev)} 条改回去了"
    if u["type"] == "batch_remove":
        ids = [int(i) for i in (u.get("ids") or [])]
        snaps = {int(s["id"]): s.get("snapshot") or {} for s in (u.get("snapshots") or [])}
        if not ids:
            raise ActionError("这一批没有新写入的，撤不了")
        async with conn.transaction():
            await conn.fetch(f"SELECT id FROM {c.table} WHERE id = ANY($1::bigint[]) ORDER BY id FOR UPDATE", ids)
            for i in ids:
                cur = await domains.get(conn, c, i, env.sealer)
                if cur is None:
                    raise ActionError(f"{c.label} #{i} 已经不在了，整批没撤")
                snap = snaps.get(i)
                if snap is None:
                    raise ActionError("没有完整撤销快照，整批没撤")
                if any(not _same_value(cur.get(k), v) for k, v in snap.items()):
                    raise ActionError(f"{c.label} #{i} 之后又被改过，整批没撤，免得删掉后来补的内容")
                if hanging := await _hanging(conn, c.name, i):
                    raise ActionError(f"{c.label} #{i} 下面已经挂了 {hanging}，整批没撤")
            for i in ids:
                await domains.delete(conn, c, i, actor="butler")
        return f"{c.label}删掉了 {len(ids)} 条"
    if u["type"] in ("remove", "restore"):
        await conn.fetchrow(f"SELECT id FROM {c.table} WHERE id=$1 FOR UPDATE", u["id"])
    if u["type"] == "remove":
        cur = await domains.get(conn, c, u["id"], env.sealer)
        if cur is None:
            raise ActionError(f"{c.label} #{u['id']} 已经不在了")
        snapshot = u.get("snapshot")
        if snapshot is None:
            raise ActionError("早期记录没有完整撤销快照，请核对后手动处理")
        if any(not _same_value(cur.get(k), v) for k, v in snapshot.items()):
            raise ActionError(f"{c.label} #{u['id']} 加了以后又被改过，没撤，免得删掉后来补的内容；真不要就到那一条上删")
        if hanging := await _hanging(conn, c.name, u["id"]):
            raise ActionError(f"{c.label} #{u['id']} 下面已经挂了 {hanging}，没撤；真不要就先处理那些")
        await domains.delete(conn, c, u["id"], actor="butler")  # 余额快照删了，账户余额按剩下的快照重算
        if (ab := u.get("account_before")) and not await conn.fetchval("SELECT 1 FROM balance_snapshots WHERE account_id=$1", ab["id"]):
            await conn.execute("UPDATE accounts SET balance=$2, balance_date=$3, updated_at=now() WHERE id=$1 AND balance=$4 AND balance_date IS NOT DISTINCT FROM $5",
                               ab["id"], ab["balance"], date.fromisoformat(ab["balance_date"]) if ab["balance_date"] else None, cur.get("balance"),
                               date.fromisoformat(cur["on_date"]) if isinstance(cur.get("on_date"), str) else cur.get("on_date"))
        return f"{c.label} #{u['id']} 删掉了"
    if u["type"] == "restore":
        cur = await domains.get(conn, c, u["id"], env.sealer)
        if cur is None:
            raise ActionError(f"{c.label} #{u['id']} 已经不在了")
        if any(not _same_value(cur.get(k), v) for k, v in u["new"].items()):
            raise ActionError(f"{c.label} #{u['id']} 之后又改过，没撤，免得盖掉后来的改动")
        await domains.update(conn, c, u["id"], {k: ("" if v is None else v) for k, v in u["old"].items()}, env.sealer, actor="butler")
        return f"{c.label} #{u['id']} 改回去了"
    if u["type"] == "recreate":
        restored = await domains.create(conn, c, u["data"], env.sealer, "butler", "butler")
        return f"{c.label} 恢复了（#{restored['id']}）"
    raise ActionError("不认识的撤销办法")


async def undo_action(conn: asyncpg.Connection, env: Env, u: dict[str, Any]) -> str:
    """一键撤销入口。批量快照在 apply_undo 里原子恢复。"""
    return await apply_undo(conn, env, u)


async def undo(conn: asyncpg.Connection, env: Env, u: dict[str, Any]) -> str:
    return await undo_action(conn, env, u)
