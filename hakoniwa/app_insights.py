"""全站真 Agent 洞察与专注画面伴随（箱庭高智能重塑第三版 · 第 4 块）。

核心原则：
1. GET /api/os/insights：0ms 直读 app_insights 缓存表；后台按真实数据指纹变化调用轻量模型生成一句自然洞察，指纹不变绝不重算，没事可说留空串 ""。
2. POST /api/os/focus-glance：接收左侧当前点中的对象；can_agent_act===False / human_only / 无把握 / 免打扰阻尼时直接返回 {line: "", options: []} 安静陪伴；
   有把握帮忙时用轻量模型生成一句自然话 + 0~3 个经 offers.offer() 白名单过滤的真实可执行动作，并原子落库 nijika_offers 以衔接执行与撤销。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from datetime import date, datetime
from typing import Any

import asyncpg
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import domains, mail_projection, offers, quotas, say, viewer, views
from . import confirm_cards as brain_items
from .brain.llm import LLM, Config, LLMError
from .nenrin import NenrinClient, NenrinError
from .seal import Sealer

log = logging.getLogger(__name__)

APP_IDS: tuple[str, ...] = (
    "today",
    "projects",
    "goals",
    "mail",
    "people",
    "money",
    "health",
    "memories",
    "devices",
)

LINE_MAX = 160
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)
_FIRST_BRACE_RE = re.compile(r"\{.*\}", re.S)
_REFRESH_MIN_GAP_SEC = 45.0
_bg_lock = asyncio.Lock()
_last_bg_trigger: float = 0.0

INSIGHT_SYSTEM = (
    "你是箱庭里的小夏。根据当前窗口的真实数据快照，决定要不要留一句简短、有分寸的观察（最多 48 字）。\n"
    "硬规矩：\n"
    "1. 绝对不要复读界面上已经摆着的数字统计（例如不要说「你有 3 个目标、2 封邮件」）。\n"
    "2. 绝对不要出现 #编号、提交号、文件路径、下划线变量名或反引号。\n"
    "3. 数据残缺（partial / unconfigured / stale）不要当成异常报警。\n"
    "4. 如果一切平稳、没什么值得专门点一句的，必须返回空串 line: \"\"。\n"
    "5. 只输出严格 JSON：{\"line\": \"...\", \"options\": []}\n"
    "6. 按需开启的临时隧道或算力节点（如 Colab GPU / Comfy）不在线属正常待机，绝不提示连接断开。"
)

GLANCE_SYSTEM = (
    "你是箱庭里的小夏，正陪用户在桌面右侧看他左侧点开的具体条目。\n"
    "硬规矩：\n"
    "1. 仔细判断这件事你能不能真正帮上忙：如果只是通知、快递单号、本人去外部网站还款/实名认证/线下办理，或者你没把握给出有价值的判断，"
    "必须安静陪伴，直接输出 {\"line\": \"\", \"options\": []}。\n"
    "2. 如果确实能顺手帮他推进或点出关键利害，写一句自然口语（最多 56 字，严禁带 #编号、提交号、路径、代码），"
    "并从允许动作列表里挑 0~3 个最贴切的选项（label 最多 10 字，写清点击后的结果；需要 arg 的填准确参数；关键改动填简短 confirm）。\n"
    "3. 严禁编造不在允许动作列表里的 action。\n"
    "4. 只输出严格 JSON：{\"line\": \"...\", \"options\": [{\"label\": \"...\", \"action\": \"...\", \"arg\": \"...\"}]}"
)

_DOMAIN_ALIASES: dict[str, str] = {
    "goal": "goal",
    "goals": "goal",
    "event": "event",
    "events": "event",
    "life_event": "event",
    "life_events": "event",
    "memories": "event",
    "film": "event",
    "person": "person",
    "people": "person",
    "contact": "person",
    "finance": "finance",
    "transaction": "finance",
    "transactions": "finance",
    "tx": "finance",
    "money": "finance",
    "ledger": "finance",
}


def _decode_jsonb(val: Any, default: Any) -> Any:
    if val is None:
        return default
    if isinstance(val, (dict, list)):
        return val
    if isinstance(val, str):
        try:
            return json.loads(val)
        except ValueError:
            return default
    return default


def _fingerprint(snapshot: dict[str, Any]) -> str:
    raw = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _clean_line(raw_line: Any, *, max_len: int = LINE_MAX) -> str:
    """W3-5：移除 plain.problems() 整句吞白，只做空白规整与温和长度保护。"""
    line = " ".join(str(raw_line or "").strip().split())
    if not line:
        return ""
    if len(line) > max_len:
        line = line[:max_len].rstrip("，,、；; ") + "。"
    return line


def _parse_llm_json(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    if not raw:
        return {"line": "", "options": []}
    m = _JSON_FENCE_RE.search(raw)
    candidate = m.group(1) if m else None
    if not candidate:
        m2 = _FIRST_BRACE_RE.search(raw)
        candidate = m2.group(0) if m2 else ""
    if not candidate:
        return {"line": "", "options": []}
    try:
        parsed = json.loads(candidate)
    except ValueError:
        return {"line": "", "options": []}
    if not isinstance(parsed, dict):
        return {"line": "", "options": []}
    return parsed


def _actions_prompt(allowed: tuple[str, ...], facts: dict[str, Any]) -> str:
    if not allowed:
        return "允许动作列表：[]（本次仅可给出一句观察或留空，options 必须为 []）"
    lines = ["允许动作列表（只能从以下 action 中挑选，严禁自造）："]
    for act in allowed:
        desc = offers.ACTIONS.get(act, "")
        hint = ""
        if act == "goal.step_done" and isinstance(facts.get("next_step"), dict):
            hint = f"（必填 arg=\"{facts['next_step']['id']}\"，对应步骤「{facts['next_step']['title']}」）"
        elif act == "goal.defer_target" and facts.get("suggested_defer_date"):
            hint = f"（必填 arg=\"{facts['suggested_defer_date']}\"，并填 confirm 确认语）"
        elif act == "person.done_promise" and isinstance(facts.get("open_promise"), dict):
            hint = f"（必填 arg=\"{facts['open_promise']['id']}\"，对应约定「{facts['open_promise']['what']}」）"
        elif act == "person.log_contact":
            hint = "（必填 arg，如 \"消息\" 或 \"见面\"）"
        elif act == "event.set_kind":
            hint = "（必填 arg，写具体经历分类，如 \"学业\" / \"工作\" / \"旅行\" / \"人际\" / \"健康\" / \"生活\"）"
        elif act == "finance.change_category":
            hint = "（必填 arg，写具体账目分类，如 \"餐饮\" / \"交通\" / \"通讯订阅\" / \"数码\" / \"日用\" / \"住房\"，并填 confirm 确认语）"
        lines.append(f"- {act}: {desc}{hint}")
    return "\n".join(lines)


async def read_insights_cache(conn: asyncpg.Connection) -> dict[str, Any]:
    """0ms 直读 app_insights 缓存表，不阻塞请求、不调模型。"""
    rows = await conn.fetch(
        "SELECT app_id, line, options, data_fingerprint, updated_at FROM app_insights ORDER BY app_id"
    )
    by_app: dict[str, dict[str, Any]] = {
        app_id: {"app_id": app_id, "line": "", "options": [], "updated_at": None}
        for app_id in APP_IDS
    }
    non_empty: list[dict[str, Any]] = []
    for r in rows:
        aid = str(r["app_id"])
        opts = _decode_jsonb(r["options"], [])
        item = {
            "app_id": aid,
            "line": str(r["line"] or ""),
            "options": opts if isinstance(opts, list) else [],
            "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
        }
        by_app[aid] = item
        if item["line"]:
            non_empty.append(item)
    return {"items": by_app, "list": non_empty}


async def _collect_single_app_snapshot(
    conn: asyncpg.Connection,
    sealer: Sealer,
    nenrin: NenrinClient | None,
    app_id: str,
    today_: date,
) -> tuple[dict[str, Any], bool]:
    """采集单个 App 的真实业务状态摘要，返回 (snapshot_dict, has_meaningful_data)。"""
    if app_id == "goals":
        gs = await domains.goals_digest(conn, today_)
        slim = [
            {
                "title": g["title"],
                "progress": g["progress"],
                "days_quiet": g["days_quiet"],
                "days_left": g["days_left"],
                "late": g["late"],
                "week_logs": g["week_logs"],
            }
            for g in gs[:8]
        ]
        return {"today": str(today_), "active_goals": slim}, bool(slim)

    if app_id == "mail":
        todos = await mail_projection.todo_groups(conn, sealer, today_)
        drafts = (await mail_projection.outbox(conn, sealer)).get("pending") or []
        slim_todos = [
            {
                "from": t.get("from") or t.get("domain") or "",
                "kind": t.get("kind") or "",
                "summary": t.get("summary") or "",
                "action": t.get("action") or "",
                "due": t.get("due") or "",
                "important": bool(t.get("important")),
            }
            for t in todos[:8]
        ]
        slim_drafts = [
            {
                "to": ", ".join(addr for addr in (d.get("to") or []) if addr),
                "subject": d.get("subject") or "",
            }
            for d in drafts[:5]
        ]
        return {"open_todos": slim_todos, "pending_drafts": slim_drafts}, bool(slim_todos or slim_drafts)

    if app_id == "people":
        pd = await domains.people_digest(conn, sealer, today_)
        promises = [
            {"person": p.get("person") or "", "what": p.get("what") or "", "in_days": p.get("in_days")}
            for p in (pd.get("promises") or [])[:6]
        ]
        stale = [
            {"name": c.get("name") or "", "days_quiet": c.get("days_quiet")}
            for c in (pd.get("due") or [])[:5]
        ]
        return {"promises": promises, "quiet_people": stale}, bool(promises or stale)

    if app_id == "money":
        fd = await domains.finance_digest(conn, sealer, today_)
        alerts = [
            {
                "category": b.get("category") or "",
                "spent": b.get("spent"),
                "limit": b.get("monthly_limit"),
                "currency": b.get("currency") or "JPY",
                "over": b.get("over"),
            }
            for b in (fd.get("budgets") or [])
            if (b.get("owner") or "个人") == "个人" and (b.get("over") or b.get("warn"))
        ]
        dup_cnt = int(
            await conn.fetchval(
                "SELECT count(*) FROM transactions WHERE owner = '个人' AND dup_of IS NOT NULL AND NOT coalesce(not_dup, false)"
            )
            or 0
        )
        spent_map = ((fd.get("period") or {}).get("expense_by_owner") or {}).get("个人") or {}
        has_data = bool(alerts or dup_cnt or spent_map)
        return {"month_spent": spent_map, "budget_alerts": alerts[:5], "suspected_duplicates": dup_cnt}, has_data

    if app_id == "health":
        hd = await domains.health_digest(conn, today_)
        sleep = hd.get("sleep") or {}
        due = [
            {"title": c.get("title") or "", "in_days": c.get("in_days")}
            for c in (hd.get("due") or [])[:5]
        ]
        has_data = bool(due or sleep.get("state") in ("fresh", "stale"))
        return {"sleep": sleep, "checkups_due": due}, has_data

    if app_id == "memories":
        ev_rows = await conn.fetch(
            "SELECT on_date, kind, title FROM life_events ORDER BY on_date DESC, id DESC LIMIT 5"
        )
        evs = [
            {"on_date": str(r["on_date"]), "kind": r["kind"] or "", "title": sealer.open(r["title"] or "")}
            for r in ev_rows
        ]
        j_cnt = int(
            await conn.fetchval("SELECT count(*) FROM journal WHERE on_date > $1::date - 7", today_) or 0
        )
        return {"recent_events": evs, "journal_7d_count": j_cnt}, bool(evs or j_cnt)

    if app_id == "devices":
        from . import views
        quiet_keys: set[str] = set()
        if nenrin is not None:
            import contextlib
            with contextlib.suppress(Exception):
                quiet_keys = set(views.quiet_endpoints(await nenrin.graph(views.GRAPH_TYPES)))
        qd = await quotas.digest(conn, today_)
        q_alerts = [a.get("text") or "" for a in (qd.get("alerts") or [])[:5]]
        ws_rows = await conn.fetch(
            "SELECT key, fails, since FROM watch_state WHERE fails > 0 ORDER BY since LIMIT 10"
        )
        down = [r["key"] for r in ws_rows if r["key"] not in quiet_keys and not str(r["key"]).startswith("comfy.")]
        return {"quota_alerts": q_alerts, "down_heartbeats": down}, bool(q_alerts or down)

    if app_id == "projects":
        if nenrin is None:
            return {"active": [], "paused_count": 0}, False
        try:
            raw_projects = await nenrin.projects()
            held_set = views.held_projects(raw_projects)
            next_facts = [n for n in views.nexts(await nenrin.facts(["next"])) if n["project"] not in held_set]
            projs, _ = views.projects(raw_projects, next_facts, today_)
        except (NenrinError, Exception):
            return {"active": [], "paused_count": 0}, False
        active = [
            {"name": p["name"], "days_quiet": p.get("days_quiet"), "waiting": p.get("waiting", 0)}
            for p in projs
            if p.get("status") == "active"
        ][:8]
        paused_cnt = sum(1 for p in projs if p.get("status") != "active")
        return {"active": active, "paused_count": paused_cnt}, bool(active)

    if app_id == "today":
        pending = say.waiting(await brain_items.pending(conn, sealer, today_))
        todos = await mail_projection.todo_groups(conn, sealer, today_)
        drafts = (await mail_projection.outbox(conn, sealer)).get("pending") or []
        pd = await domains.people_digest(conn, sealer, today_)
        due_promises = [
            {"person": p.get("person") or "", "what": p.get("what") or "", "in_days": p.get("in_days")}
            for p in (pd.get("promises") or [])
            if p.get("direction") == "我答应的" and p.get("in_days") is not None and p["in_days"] <= 3
        ][:4]
        snap = {
            "decisions": [str(i.get("title") or "")[:200] for i in pending[:5]],
            "urgent_mail": [str(t.get("action") or t.get("summary") or "")[:200] for t in todos[:4]],
            "drafts_count": len(drafts),
            "due_promises": due_promises,
        }
        has_data = any([snap["decisions"], snap["urgent_mail"], snap["drafts_count"], snap["due_promises"]])
        return snap, has_data

    return {}, False


async def _upsert_insight_row(
    conn: asyncpg.Connection,
    app_id: str,
    line: str,
    options: list[dict[str, Any]],
    fingerprint: str,
) -> None:
    async with conn.transaction():
        await conn.execute(
            """INSERT INTO app_insights(app_id, line, options, data_fingerprint, updated_at)
               VALUES ($1, $2, $3::jsonb, $4, now())
               ON CONFLICT (app_id) DO UPDATE
               SET line = EXCLUDED.line,
                   options = EXCLUDED.options,
                   data_fingerprint = EXCLUDED.data_fingerprint,
                   updated_at = now()""",
            app_id,
            line,
            options,
            fingerprint,
        )


async def refresh_app_insights(
    pool: asyncpg.Pool,
    llm_cfg: Config | None,
    sealer: Sealer,
    nenrin: NenrinClient | None,
    *,
    today_: date,
    transport: Any = None,
    app_ids: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """按各 App 真实数据指纹增量刷新洞察缓存（指纹未变零次调模型；无数据零次调模型置空）。"""
    targets = tuple(a for a in (app_ids or APP_IDS) if a in APP_IDS)
    async with pool.acquire() as conn:
        existing_rows = await conn.fetch("SELECT app_id, data_fingerprint FROM app_insights")
        existing_fp = {str(r["app_id"]): str(r["data_fingerprint"] or "") for r in existing_rows}
        to_call: list[tuple[str, str, dict[str, Any]]] = []
        skipped_unchanged = 0
        cleared_empty = 0

        for aid in targets:
            snap, has_data = await _collect_single_app_snapshot(conn, sealer, nenrin, aid, today_)
            fp = _fingerprint(snap)
            if existing_fp.get(aid) == fp:
                skipped_unchanged += 1
                continue
            if not has_data:
                await _upsert_insight_row(conn, aid, "", [], fp)
                cleared_empty += 1
                continue
            to_call.append((aid, fp, snap))

    refreshed = 0
    if to_call and llm_cfg is not None and llm_cfg.ready:
        model_name = llm_cfg.model(deep=False)
        client = LLM(llm_cfg, transport=transport, timeout=45, purpose="insights.refresh")
        sem = asyncio.Semaphore(3)

        async def _refresh_one(aid: str, fp: str, snap: dict[str, Any]) -> bool:
            user_msg = (
                f"窗口：{aid}\n"
                f"真实数据快照：{json.dumps(snap, ensure_ascii=False, default=str)}\n\n"
                "请给出该窗口的一句话洞察 JSON（没什么值得专门提醒时 line 留空 \"\"）："
            )
            async with sem:
                try:
                    reply = await client.chat(
                        model_name,
                        INSIGHT_SYSTEM,
                        [{"role": "user", "content": user_msg}],
                        [],
                        max_tokens=1024,
                    )
                except LLMError as exc:
                    log.warning("app_insights refresh failed for %s: %s", aid, exc)
                    return False
            parsed = _parse_llm_json(reply.text)
            clean_line = _clean_line(parsed.get("line"))
            raw_opts = parsed.get("options") if isinstance(parsed.get("options"), list) else []
            filtered = offers.offer(f"insight.{aid}", clean_line, raw_opts)
            async with pool.acquire() as conn:
                await _upsert_insight_row(conn, aid, filtered["line"], filtered["options"], fp)
            return True

        try:
            results = await asyncio.gather(*(_refresh_one(aid, fp, snap) for aid, fp, snap in to_call))
            refreshed = sum(1 for ok in results if ok)
        finally:
            await client.aclose()

    return {
        "refreshed": refreshed,
        "skipped_unchanged": skipped_unchanged,
        "cleared_empty": cleared_empty,
    }


def schedule_background_refresh(
    pool: asyncpg.Pool,
    get_llm_cfg: Any,
    sealer: Sealer,
    nenrin: NenrinClient | None,
    today_fn: Any,
    transport_fn: Any = None,
) -> None:
    """非阻塞触发后台增量刷新，节流防抖，绝不拖慢 GET /api/os/insights 的 0ms 响应。"""
    if not viewer.writes_allowed():
        return
    global _last_bg_trigger
    now_mono = time.monotonic()
    if _bg_lock.locked() or (now_mono - _last_bg_trigger < _REFRESH_MIN_GAP_SEC):
        return
    _last_bg_trigger = now_mono

    async def _runner() -> None:
        if _bg_lock.locked():
            return
        async with _bg_lock:
            try:
                cfg = await get_llm_cfg()
                tr = transport_fn() if callable(transport_fn) else None
                await refresh_app_insights(pool, cfg, sealer, nenrin, today_=today_fn(), transport=tr)
            except Exception as exc:  # pragma: no cover - defensive background guard
                log.debug("background app_insights refresh skipped: %s", exc)

    try:
        asyncio.get_running_loop().create_task(_runner())
    except RuntimeError:
        pass


async def generate_domain_offer(
    llm_cfg: Config,
    *,
    kind: str,
    facts: dict[str, Any],
    allowed: tuple[str, ...],
    extra_context: dict[str, Any] | None = None,
    transport: Any = None,
) -> dict[str, Any]:
    """基于真实领域数据与允许动作白名单，调用轻量模型生成单条顺手提议。"""
    if not llm_cfg.ready:
        return {"offer": None, "usage": {}}
    model_name = llm_cfg.model(deep=False)
    payload_info = dict(facts)
    if extra_context:
        payload_info["ui_focus"] = extra_context
    user_msg = (
        f"当前点选对象事实：{json.dumps(payload_info, ensure_ascii=False, default=str)}\n\n"
        f"{_actions_prompt(allowed, facts)}\n\n"
        "请输出严格 JSON："
    )
    client = LLM(llm_cfg, transport=transport, timeout=45, purpose="insights.offer")
    try:
        reply = await client.chat(
            model_name,
            GLANCE_SYSTEM,
            [{"role": "user", "content": user_msg}],
            [],
            max_tokens=1024,
        )
    except LLMError as exc:
        log.warning("generate_domain_offer LLM error (%s): %s", kind, exc)
        return {"offer": None, "usage": {}}
    finally:
        await client.aclose()

    parsed = _parse_llm_json(reply.text)
    clean_line = _clean_line(parsed.get("line"))
    raw_opts = parsed.get("options") if isinstance(parsed.get("options"), list) else []
    built = offers.offer(kind, clean_line, raw_opts, allowed=allowed)
    usage = {"model": model_name, "tokens_in": reply.tokens_in, "tokens_out": reply.tokens_out}
    if not built["line"] and not built["options"]:
        return {"offer": None, "usage": usage}
    return {"offer": built, "usage": usage}


async def _is_human_only_mail(conn: asyncpg.Connection, raw_id: Any) -> bool:
    """核查邮件待办是否在 mail_info 表里标记为仅限本人办理（action_kind='human_only' 或 can_agent_act=false）。"""
    sid = str(raw_id or "").strip()
    if not sid:
        return False
    row = await mail_projection.fetch_mail_info_action_meta(conn, sid)
    if row is None:
        return False
    if row["can_agent_act"] is False:
        return True
    if str(row["action_kind"] or "").strip().lower() == "human_only":
        return True
    return False


async def focus_glance(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    owner: str,
    payload: dict[str, Any],
    llm_cfg: Config | None,
    today_: date,
    now_: datetime,
    transport: Any = None,
) -> dict[str, Any]:
    """处理 POST /api/os/focus-glance：左侧焦点切换时右侧伴侣的真实判断与动作过滤。
    W3-5：解除对 human_only / can_agent_act===False 邮件的完全静音——仅禁自动执行按钮（allowed=()），仍允许提醒关键事实。"""
    action_kind = str(payload.get("action_kind") or "").strip().lower()
    raw_kind = str(payload.get("kind") or "").strip().lower()
    app_name = str(payload.get("app") or "").strip().lower()
    raw_domain = str(payload.get("domain") or "").strip().lower()
    raw_id = payload.get("target_id") if payload.get("target_id") is not None else payload.get("id")

    disallow_actions = (
        payload.get("can_agent_act") is False
        or action_kind == "human_only"
        or raw_kind == "human_only"
    )
    if not disallow_actions and (raw_kind in ("mail", "mail_todo", "message") or app_name == "mail"):
        disallow_actions = await _is_human_only_mail(conn, raw_id)

    resolved_domain = _DOMAIN_ALIASES.get(raw_domain) or _DOMAIN_ALIASES.get(raw_kind) or _DOMAIN_ALIASES.get(app_name) or ""
    target_int = 0
    if raw_id is not None and not isinstance(raw_id, bool):
        try:
            target_int = int(str(raw_id).strip())
        except ValueError:
            target_int = 0

    offer_kind = offers.DOMAIN_KINDS.get(resolved_domain, "os.focus") if (resolved_domain and target_int > 0) else "os.focus"
    if held_reason := await offers.held(conn, owner, offer_kind, now_):
        return {"line": "", "options": [], "offer": None, "quiet_reason": held_reason}

    if llm_cfg is None or not getattr(llm_cfg, "ready", False):
        return {"line": "", "options": [], "offer": None, "quiet_reason": "llm_unready"}

    ui_meta = {
        k: str(payload.get(k) or "").strip()[:160]
        for k in ("app", "kind", "title", "subtitle", "summary")
        if str(payload.get(k) or "").strip()
    }

    if resolved_domain in offers.DOMAIN_KINDS and target_int > 0:
        bundle = await offers.collect_domain_facts(conn, sealer, resolved_domain, target_int, today_)
        if bundle is None:
            return {"line": "", "options": [], "offer": None, "quiet_reason": "nothing_needed"}
        gen = await generate_domain_offer(
            llm_cfg,
            kind=offer_kind,
            facts=bundle["facts"],
            allowed=() if disallow_actions else bundle["allowed"],
            extra_context=ui_meta,
            transport=transport,
        )
        draft = gen.get("offer")
        if not draft or (not draft["line"] and not draft["options"]):
            return {"line": "", "options": [], "offer": None}
        logged = None
        if draft["options"]:
            logged = await offers.record_context_offer(
                conn,
                owner=owner,
                draft=draft,
                domain=resolved_domain,
                target_id=target_int,
                now_=now_,
                extra_usage=gen.get("usage"),
            )
        return {
            "line": draft["line"],
            "options": draft["options"],
            "offer": logged,
        }

    if not ui_meta.get("title") and not ui_meta.get("summary"):
        return {"line": "", "options": [], "offer": None}

    gen = await generate_domain_offer(
        llm_cfg,
        kind="os.focus",
        facts={"object": ui_meta, "id": str(raw_id or "")[:60]},
        allowed=(),
        transport=transport,
    )
    draft = gen.get("offer")
    if not draft or not draft["line"]:
        return {"line": "", "options": [], "offer": None}
    logged = await offers.record_context_offer(
        conn,
        owner=owner,
        draft=draft,
        domain=app_name or "os",
        target_id=max(target_int, 1),
        now_=now_,
        extra_usage=gen.get("usage"),
    )
    return {"line": draft["line"], "options": draft["options"], "offer": logged}


# ---------- 兄弟模块（第 1 / 2 / 3 块）未合入前的兼容路由兜底 ----------
# 说明：仅当 server.py 中尚未挂载对应路径时才注册，合并后自动让位给第 1/2/3 块的真实路由。

_CLEAN_HASH_RE = re.compile(r"\b[0-9a-f]{7,40}\b|#\d+")


def _strip_tech_noise(text: str) -> str:
    cleaned = _CLEAN_HASH_RE.sub("", str(text or ""))
    return " ".join(cleaned.split()).strip()


def build_routes(
    *,
    api_wrap: Any,
    state: Any,
    body_fn: Any,
    json_fn: Any,
    today_fn: Any,
    now_fn: Any,
) -> list[Route]:
    """构建第 4 块正式路由：GET /api/os/insights 与 POST /api/os/focus-glance。"""

    @api_wrap("sealed", owner_only=True)
    async def api_os_insights(request: Request, who: Any) -> Response:
        force = (
            request.query_params.get("refresh") == "1"
            and viewer.writes_allowed()
            and who.can("write")
        )
        if force:
            cfg = await state.brain.config()
            await refresh_app_insights(
                state.pool,
                cfg,
                state.sealer,
                state.nenrin,
                today_=today_fn(),
                transport=getattr(state, "llm_transport", None),
            )
        async with state.pool.acquire() as conn:
            cached = await read_insights_cache(conn)
        if not force:
            schedule_background_refresh(
                state.pool,
                state.brain.config,
                state.sealer,
                state.nenrin,
                today_fn,
                lambda: getattr(state, "llm_transport", None),
            )
        return json_fn(200, cached)

    @api_wrap("sealed", owner_only=True)
    async def api_os_focus_glance(request: Request, who: Any) -> Response:
        b = await body_fn(request)
        if not isinstance(b, dict):
            return json_fn(400, {"error": "invalid", "detail": "请求体必须是 JSON 对象"})
        cfg = await state.brain.config()
        try:
            async with state.pool.acquire() as conn:
                out = await focus_glance(
                    conn,
                    state.sealer,
                    owner=who.actor,
                    payload=b,
                    llm_cfg=cfg,
                    today_=today_fn(),
                    now_=now_fn(),
                    transport=getattr(state, "llm_transport", None),
                )
        except offers.OfferActionError as exc:
            return json_fn(400, {"error": "invalid", "detail": str(exc)})
        return json_fn(200, out)

    return [
        Route("/api/os/insights", api_os_insights, methods=["GET"]),
        Route("/api/os/focus-glance", api_os_focus_glance, methods=["POST"]),
    ]
