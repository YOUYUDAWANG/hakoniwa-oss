"""虹夏主脑受控 MCP 手脚（Step 1A）与外部 Agent 留话收口（ref）。所有工具均复用服务端 Python 门禁与作用域收窄。"""

from __future__ import annotations

import hashlib, json, logging, os, re, uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from . import (
    action_lifecycle, apns, auth as auth_gate, bg_control, bg_handoff, butler_http, card_actions as actions, chat_bridge_runtime, chatgpt_browser,
    cinema_projection, cinema_runtime_adapter, clock as _clk, confirm_cards as butler_items, context_builder, data_sources, day_page, day_techo, daytalk, desk_pack, domain_action,
    domains, events as _events, feedback, hands, heart, http_core, insight, intent_loop, jobs_registry, life_sense, life_state, loop as looping, mail_projection, maintain_card_bridge,
    media_routines, music_projection, music_runtime_adapter, nijika_bridge, note_sync, observatory, ops_health, overview, pack_fit, persona_runtime, plain_chat, pm, portrait,
    portrait_turn, project_pulse, quota_unified, quotas, relayed_consent, resources as personal_resources, routines, sanctuary, sense_sync, space_control, t3_dispatch, t3_workspace, workspaces,
)
from .auth import NIJIKA_SCOPE_HINT, Principal, can_nijika
from .brain import plain
from .brain.llm import LLM
from .nenrin import NenrinError
from .seal import Sealer

log = logging.getLogger(__name__)

WAITING_CAP_2193 = 20  # 2026-11-23 Wave G：放宽待定可见窗口，避免 3 张以后被静默截断看不见

BRIEF_KIND_ALIASES: dict[str, str] = {
    "morning": "早报",
    "morning_bring": "早报",
    "早报": "早报",
    "晨间带回": "早报",
    "weekly": "周回顾",
    "周回顾": "周回顾",
    "monthly": "月报",
    "月报": "月报",
    "yearly": "年度回顾",
    "年度回顾": "年度回顾",
    "evening": "晚间整理",
    "晚间整理": "晚间整理",
}


def check_nijika_scope(who: Principal) -> None:
    if not can_nijika(who):
        raise PermissionError(f"403 {NIJIKA_SCOPE_HINT}")


_SHARE_PREFIXES = note_sync.SHARE_PREFIXES
_BLOCKED_NOTE_PREFIXES = note_sync.BLOCKED_NOTE_PREFIXES
_SHARE_PROJECT = note_sync.SHARE_PROJECT
_WAITING_KINDS = ("send", "approve", "decide", "verify", "hands_on")
_MAX_DIARY, _MAX_QUOTES, _MAX_QUOTE = 2000, 6, 160


def _plain_human_text(s: str) -> str:
    """2026-11-23 拆墙解绑：不再用正则私自挖空文案里的 #数字 或标识符，原样保留并去除首尾空白。"""
    return (s or "").strip()


def _check_item_args(key: str, kind: str, title: str) -> str | None:
    if not chat_bridge_runtime.KEY_RE.match(key or ""):
        return "key 不能有空格和大写字母，3 到 81 个字符；同一件事每次用同一个 key"
    if kind not in butler_items.KINDS:
        return f"kind 只能是：{'、'.join(butler_items.KINDS)}"
    if not (title or "").strip() or len(title) > 120:
        return "title 要有，不超过 120 字"
    return None


def _parse_due(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value or "").strip()[:10]) if value else None
    except ValueError:
        return None


def _parse_recommend(value: Any, n: int) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= n else None


_share_note_to_nenrin = note_sync.share_note_to_nenrin
_normalize_note_key = note_sync.normalize_note_key
_mcp_note_write = note_sync.write_note


async def _mcp_record(
    st: Any, *, key: str, kind: str, title: str, action: dict[str, Any], why: str = "", detail: str = "",
    run_id: int | None = None, said: bool = False, answered_quote: str = "",
) -> dict[str, Any]:
    if err := _check_item_args(key, kind, title):
        return {"ok": False, "error": err}
    try:
        a = actions.parse(action, fallback_title=title)
    except (actions.ActionError, domains.Invalid) as exc:
        return {"ok": False, "error": str(exc)}
    if answered_quote and a["type"] == "nenrin_fact" and a.get("category") == "decision":
        a.setdefault("source_kind", "user_decision")
        a.setdefault("source_quote", answered_quote)
    if why_not := actions.direct_allowed(a, said, answered_quote=answered_quote):
        return {"ok": False, "error": why_not}
    env = st.brain.env()
    async with st.pool.acquire() as conn:
        if reason := await butler_items.blocked(conn, key, "done", env.today):
            return {"ok": False, "error": reason}
        tlist = actions.targets(a, title)
        if hit := await butler_items.blocked_targets(conn, tlist, "done"):
            return {"ok": False, "error": "；".join(sorted(set(hit.values())))}
        hints = await butler_items.history_hints(conn, key, tlist, kind)
        try:
            async with domain_action.flush_events_after_commit(), conn.transaction():
                result, undo, ex = await actions.execute(conn, env, a, actions.BUTLER, ref=key, said=said, answered_quote=answered_quote)
                iid = await butler_items.create(
                    conn, env.sealer, run_id=run_id, key=key, mode="done", kind=kind, title=title.strip(),
                    why=(why or "")[:1000], action=a, undo=undo, status="accepted" if a["type"] == "dispatch" else "done",
                    result=result, exec_=ex, detail=detail or "",
                )
        except (actions.ActionError, domains.Invalid) as exc:
            return {"ok": False, "error": str(exc)}
    extra = ("；历史参考：" + "；".join(hints)) if hints else ""
    if a["type"] == "dispatch":
        return {"ok": True, "item": iid, "result": result, "note": "已经派出去了，报告交回来会挂在这条上" + extra}
    return {"ok": True, "item": iid, "result": result, "note": ("已经做了，用户能在「箱庭」撤销" if undo else "已经记下了") + extra}


async def _mcp_suggest(
    st: Any, *, key: str, kind: str, title: str, action: dict[str, Any], why: str = "", detail: str = "",
    did: str = "", evidence: list[dict[str, Any]] | None = None, options: list[dict[str, Any]] | None = None,
    recommend: int | None = None, due: str = "", basis: int | None = None, run_id: int | None = None,
) -> dict[str, Any]:
    if err := _check_item_args(key, kind, title):
        return {"ok": False, "error": err}
    if options is not None and not isinstance(options, list):
        return {"ok": False, "error": "options 必须是列表"}
    effective_action = dict(action) if isinstance(action, dict) else action
    if isinstance(effective_action, dict) and effective_action.get("type") == "inquire" and not effective_action.get("options") and options:
        effective_action["options"] = options
    try:
        a = actions.parse(effective_action, fallback_title=title)
    except (actions.ActionError, domains.Invalid) as exc:
        return {"ok": False, "error": str(exc)}
    if a["type"] == "dispatch" and (retired := hands.wsl_retired_reason(str(a.get("to") or ""))):
        return {"ok": False, "error": retired}
    if a["type"] == "dispatch" and a.get("mode") in hands.ISOLATED_DEV_MODES and not str(a.get("done_when") or "").strip():
        return {"ok": False, "error": "独立副本写代码派活必须写清 done_when（怎么算做完），供异构复查核对"}
    card: dict[str, Any] = {"did": did or "", "evidence": plain.clean_evidence(evidence) or [], "due": _parse_due(due)}
    if a["type"] != "inquire":
        raw_options = options or []
        choices = butler_items.clean_choices(raw_options)
        if raw_options:
            labeled_n = sum(
                1 for o in raw_options
                if (isinstance(o, str) and o.strip())
                or (isinstance(o, dict) and str(o.get("label") or "").strip())
            )
            if a["type"] == "none" and len(choices) < min(labeled_n, 4):
                # 无固定动作卡传了不含 does（或含自定义多选）的 options：自动转为 inquire 保留全部定制按钮
                a = actions.parse({"type": "inquire", "options": raw_options})
                card["recommend"] = _parse_recommend(recommend, len(a.get("options") or []))
            elif not choices:
                return {
                    "ok": False,
                    "error": (
                        "options 里没有带合法 does 的选项，未静默清空："
                        "suggest 的每个 option 须写成 {label, does, then?, url?}，其中 does 只能是 accept / reject / later（各至多一个）；"
                        "如果只是多选问答没有固定后端动作，请改用 op='inquire'（或 action={'type': 'none'}）。"
                    ),
                }
        if a["type"] != "inquire":
            if choices and a["type"] != "none" and len(choices) < plain.OPTIONS_MAX and "reject" not in [c["does"] for c in choices]:
                choices.append({"label": "先不用", "does": "reject"})
            card["choices"] = choices
            card["recommend"] = _parse_recommend(recommend, len(choices))
    else:
        card["recommend"] = _parse_recommend(recommend, len(a.get("options") or []))
    if a["type"] == "close_nexts" and (done := [it for it in a["items"] if it["outcome"] == "done"]):
        rest = [it for it in a["items"] if it["outcome"] != "done"]
        rec = await _mcp_record(
            st, key=f"{key}:done" if rest else key, kind="结案",
            title=title if not rest else f"结案 {len(done)} 条已做完的待办",
            action={"type": "close_nexts", "items": done}, why=why, detail=detail, run_id=run_id,
        )
        if rec.get("ok"):
            if not rest:
                return rec | {"note": "全是做完了的，已经直接结案（用户能撤销），不用等用户定"}
            out = await _mcp_suggest(st, key=key, kind=kind, title=title, action=a | {"items": rest}, why=why, detail=detail, did=did, evidence=evidence, options=options, recommend=recommend, due=due, run_id=run_id)
            return out | {"closed_directly": rec.get("result"), "note": (out.get("note") or "") + "；其中做完了的已经直接结案"}
    env = st.brain.env()
    async with st.pool.acquire() as conn:
        batch = a["type"] in ("close_nexts", "write_facts", "batch_update", "batch_add")
        if reason := await butler_items.blocked(conn, key, "suggested", env.today, batch=batch):
            return {"ok": False, "error": reason}
        if a.get("supersedes"):
            c = await conn.fetchrow("SELECT superseded_by FROM nenrin_closed WHERE fact_id=$1", a["supersedes"])
            if c:
                return {"ok": False, "error": f"年轮 #{a['supersedes']} 已经{'被 #' + str(c['superseded_by']) + ' 取代' if c['superseded_by'] else '关掉'}了"}
        tlist = actions.targets(a, title)
        dropped: dict[str, str] = {}
        if hit := await butler_items.blocked_targets(conn, tlist, "suggested"):
            if not batch:
                return {"ok": False, "error": "；".join(sorted(set(hit.values())))}
            a, dropped = actions.without(a, set(hit)), hit
            if not actions.has_parts(a):
                return {"ok": False, "error": "这一批每一项都已在等用户定：" + "；".join(sorted(set(hit.values())))}
        hints = await butler_items.history_hints(conn, key, tlist, kind)
        try:
            await actions.check(conn, env, a, direct=False)
        except (actions.ActionError, domains.Invalid) as exc:
            return {"ok": False, "error": str(exc)}
        iid = await butler_items.create(
            conn, env.sealer, run_id=run_id, key=key, mode="suggested", kind=kind, title=title.strip(),
            why=(why or "")[:1000], action=a, status="open", detail=detail or "", basis=basis, **card,
        )
        await apns.notify_decision_card(conn, iid, kind=kind, title=title, why=why, action_type=str(a.get("type") or ""))
    out = {"ok": True, "item": iid, "note": "放进「等你定」了，用户会在那里看到这张卡" + (("；历史参考：" + "；".join(hints)) if hints else "")}
    if dropped:
        out["dropped"] = f"去掉了 {len(dropped)} 项：" + "；".join(sorted(set(dropped.values())))
    return out


async def _mcp_inquire(
    st: Any, *, key: str, title: str, why: str = "", options: list[Any] | None = None, context: str = "",
    detail: str = "", did: str = "", evidence: list[dict[str, Any]] | None = None,
    recommend: int | None = None, due: str = "", basis: int | None = None, run_id: int | None = None,
) -> dict[str, Any]:
    opts: list[str] = []
    notes: list[dict[str, Any]] = []
    for x in options if isinstance(options, list) else []:
        if not isinstance(x, (dict, str)) or (isinstance(x, dict) and not isinstance(x.get("label"), str)):
            continue
        label = _plain_human_text(str(x.get("label") or "").strip() if isinstance(x, dict) else str(x).strip())[:80]
        if not label:
            continue
        opts.append(label)
        if isinstance(x, dict):
            notes.append({"label": label, "then": _plain_human_text(str(x.get("then") or "").strip()), "url": x.get("url")})
    opts = opts[:plain.OPTIONS_MAX]
    clean_title, clean_why = _plain_human_text(title), _plain_human_text(why)
    res = await _mcp_suggest(
        st, key=key, kind="叩问", title=clean_title, why=clean_why,
        action={"type": "inquire", "options": opts, **({"context": _plain_human_text(context)[:400]} if context else {}), **({"option_notes": notes} if notes else {})},
        detail=detail, did=did, evidence=evidence, recommend=recommend, due=due, basis=basis, run_id=run_id,
    )
    # 2026-11-26 减法收口：提问卡统一只在箱庭「等你定」+ 原生推送收口，不再经中台向 QQ 爱丽丝抄送不可撤回的单向副本。
    if res.get("ok"):
        res["note"] = "已放进箱庭「等你定」（含一键候选项与输入框）"
    return res


async def _mcp_resolve_item(
    st: Any, *, item_id: int, decision: str, quote: str, until: str | None = None, reason: str = "",
    run_id: int | None = None, user_text: str = "", chat_ctx: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ctx = chat_ctx or {}
    meta = nijika_bridge.current_mcp_turn_meta() or {}
    if meta.get("lane") == "bg" or ctx.get("agent_chat"):
        return {"ok": False, "error": "后台回合不能冒充本人采纳或处理待定卡片" if meta.get("lane") == "bg" else "这是代理对话，不能替用户本人确认、回答或处理待定事项"}
    if decision not in ("accept", "reject", "later", "answer"):
        return {"ok": False, "error": "不支持的决定"}
    if ctx.get("external") and decision != "answer":
        return {"ok": False, "error": "外部通道只能替用户回答问题"}
    clean_user = (user_text or "").strip()
    clean_quote = (quote or "").strip()
    norm_re = re.compile(r"[\s,，。．.！!？?、；;：:\"“”'‘’（）()【】\[\]《》<>~～\-—]+")
    norm_user = norm_re.sub("", clean_user).lower()
    norm_quote = norm_re.sub("", clean_quote).lower()
    if not clean_user or not clean_quote or (clean_quote not in clean_user and (not norm_quote or norm_quote not in norm_user)):
        return {"ok": False, "error": "需要本人本轮原话才能替用户确认或回答待定事项；若卡片已过时可用 decision='withdraw' 收起"}
    shown = next((x for x in ctx.get("items", []) if x["id"] == item_id), None)
    env = st.brain.env()
    async with st.pool.acquire() as conn:
        current = await butler_items.get(conn, env.sealer, item_id, env.today)
        if not current:
            return {"ok": False, "error": f"事项 #{item_id} 不存在"}
        atype = str((current.get("action") or {}).get("type") or "")
        # 仅涉及不可逆物理红线的动作（邀请码、开发合并/撤回、高危生产派活）必须由本人在网页卡片上亲自点击确认；
        # 普通派活（如调研、开发单）允许本人在当面聊天中明确说同意后由虹夏代为放行
        if decision == "accept" and atype in ("invite", "dev_merge", "dev_revert", "cinema_maintain"):
            return {"ok": False, "error": "这类高危操作只能由本人在网页卡片上亲自点击确认"}
        if decision == "accept" and atype == "dispatch":
            act = current.get("action") or {}
            if await hands.paused(conn):
                return {"ok": False, "error": "派活总开关已暂停，请先在网页恢复后再确认"}
            proj_low = str(act.get("project") or "").strip().lower()
            task_low = str(act.get("task") or "").strip().lower()
            if any(tok in f"{proj_low} {task_low}" for tok in ("mercari", "煤炉", "ebay", "example.com")):
                return {"ok": False, "error": "涉及煤炉/eBay/Buyna 生产主域的高危派活只能由本人在网页卡片亲自确认"}
        if shown and current["revision"] != shown["revision"]:
            return {"ok": False, "error": "事项内容已变化，请重新确认"}
        expected_rev = shown["revision"] if shown else current["revision"]
        owner_chat = Principal("owner", "chat", frozenset({"read", "write", "sealed"}), via="chat")
        try:
            if decision == "answer":
                if atype != "inquire":
                    return {"ok": False, "error": "这是动作建议，请确认、拒绝或延后"}
                result = await butler_items.reply(conn, env, item_id, clean_quote, owner_chat, expected_revision=expected_rev)
            else:
                if decision == "accept" and atype == "inquire":
                    return {"ok": False, "error": "问题需要具体回答，不能当动作采纳"}
                if decision == "later" and not until:
                    return {"ok": False, "error": "先与用户明确延后日期"}
                result = await butler_items.decide(
                    conn, env, item_id, decision, owner_chat,
                    until=date.fromisoformat(until) if until else None,
                    expected_revision=expected_rev, reason=reason if decision == "reject" else "",
                )
            if run_id is not None:
                await conn.execute("INSERT INTO butler_chat_items(run_id,item_id) VALUES($1,$2) ON CONFLICT DO NOTHING", run_id, item_id)
        except butler_items.ItemError as exc:
            return {"ok": False, "error": str(exc)}
    return {"ok": result["status"] not in ("failed", "partial"), "item": result}


async def _mcp_keep_day(
    st: Any, *, body: str, quotes: list[str] | None = None, mood: int | None = None, on_date: str | None = None, run_id: int | None = None,
) -> dict[str, Any]:
    """统一复用 daytalk.save_talk_diary：不再限制仅写今明两天，也不再因引文转述或曾撤回初稿硬拒整篇日记。"""
    env = st.brain.env()
    tz = ZoneInfo(st.settings.timezone)
    try:
        d = date.fromisoformat(on_date[:10]) if on_date else env.today
    except ValueError:
        return {"ok": False, "error": "on_date 写成 YYYY-MM-DD"}
    async with st.pool.acquire() as conn:
        res = await daytalk.save_talk_diary(
            conn, env.sealer, on_date=d, tz=tz, quotes=list(quotes or []), body=body, mood=mood, run_id=run_id,
        )
    if res.get("ok"):
        res["note"] = "写好了，用户能在「箱庭」里看、改、撤销"
    return res


async def scoped_principal(
    conn: asyncpg.Connection, st: Any, who: Principal, explicit_run_id: int | None = None,
) -> Principal:
    """桥接主脑代理外部 API key 时单调收窄；服务端本机白名单交接保留 nijika 作用域，其余仍按交集约束。"""
    if who.kind == "owner" or not who.can("nijika"):
        return who
    tctx = await nijika_bridge.active_turn_context(conn, getattr(st, "sealer", None), explicit_run_id=explicit_run_id, trusted_local_key_ids=getattr(getattr(st, "settings", None), "trusted_local_key_ids", None))
    if tctx.get("_invalid_turn"):
        return Principal(kind=who.kind, name=who.name, scopes=frozenset(), via=who.via)
    caller = tctx.get("caller_scopes")
    if caller is None:
        return who
    return Principal(kind=who.kind, name=who.name, scopes=auth_gate.effective_bridge_scopes(who.scopes, caller, trusted_local_handoff=(tctx.get("trusted_local_handoff") is True or tctx.get("relayed_consent_verified") is True)), via=who.via)


async def _subconscious_inbox_ctx(conn: asyncpg.Connection, turn_meta: dict[str, Any]) -> dict[str, Any]:
    meta_tid = turn_meta.get("task_id")
    trow = await conn.fetchrow("SELECT sender, payload FROM nijika_inbox WHERE id = $1", meta_tid) if isinstance(meta_tid, int) and meta_tid > 0 else None
    p_ctx = nijika_bridge._json_dict(trow["payload"]).get("context") if trow is not None and str(trow["sender"] or "") == "subconscious" else None
    return p_ctx if isinstance(p_ctx, dict) else {}


async def _resolve_effective_run(conn: asyncpg.Connection, st: Any, explicit_run_id: int | None, *, allow_persona: bool = False) -> tuple[int | None, str, str, dict[str, Any]]:
    """解析动作挂接的 `run_id`（未显式传则取 `busy_run_id` 或潜意识 `origin_run_id`；传 `<=0` 不挂气泡），并还原设计约定与待确认上下文。"""
    if explicit_run_id is not None and int(explicit_run_id) <= 0:
        return None, "", "", {}
    turn_meta = nijika_bridge.current_mcp_turn_meta() or {}
    eff_explicit = explicit_run_id if explicit_run_id is not None else turn_meta.get("run_id")
    if explicit_run_id is None and str(turn_meta.get("lane") or "").strip().lower() in ("bg", "subconscious") and (eff_explicit is None or int(eff_explicit) <= 0):
        raw_orig = (await _subconscious_inbox_ctx(conn, turn_meta)).get("origin_run_id")
        if not (isinstance(raw_orig, int) and not isinstance(raw_orig, bool) and raw_orig > 0):
            return None, "", "", {}
        eff_explicit = raw_orig
    rid = int(eff_explicit) if eff_explicit is not None else await nijika_bridge.get_busy_run_id(conn)
    if rid is None or rid <= 0:
        return None, "", "", {}
    guard = "" if allow_persona else f" AND {daytalk._PRIMARY_RUN}"
    r = await conn.fetchrow(f"SELECT id, job, trigger, input, request_context FROM butler_runs WHERE id = $1{guard}", rid)
    if r is None:
        return None, "", "", {}
    user_text = st.sealer.open(r["input"]) if r["input"] else ""
    rc: dict[str, Any] = {}
    if r["request_context"]:
        try:
            rc = json.loads(st.sealer.open(r["request_context"]) or "{}")
        except ValueError:
            rc = {}
    answered_quote = str(rc.get("answered_quote") or "").strip()
    shown = list(rc.get("items") or []) if isinstance(rc.get("items"), list) else []
    have_ids = {x.get("id") for x in shown if isinstance(x, dict)}
    pending_all = await butler_items.pending(conn, st.sealer, st.brain.today_fn(), limit=30)
    for it in pending_all:
        if it["id"] not in have_ids:
            shown.append({k: it.get(k) for k in ("id", "revision", "title", "why", "action", "status")})
    is_ext = str(r["trigger"] or "").startswith("key:")
    chat_ctx: dict[str, Any] = {"items": shown, "external": is_ext, **({"agent_chat": True} if rc.get("agent_chat") is True else {})}
    if is_ext:
        raw_sc = rc.get("_caller_scopes")
        chat_ctx["caller_scopes"] = frozenset(str(x) for x in raw_sc if isinstance(x, str) and x) if isinstance(raw_sc, list) else frozenset()
    return int(r["id"]), user_text, answered_quote, chat_ctx


NOTE_CLIP = 1000
STANDING_PREFIXES = ("profile:", "pref:", "style:", "pattern:", "people:")   # 抽象 rule:* 不再无上限灌入每轮聊天，改由 FERMI 真实正反例对照承担
STANDING_CLIP, STANDING_TOTAL = 1200, 16000


def _note_view(sealer: Sealer, r: Any, clip: int = NOTE_CLIP) -> dict[str, Any]:
    """一条管家笔记给她看的样子：管家自己记的太长就截断并告诉她怎么看全文，用户亲笔写的不截。"""
    full_body = sealer.open(r["body"])
    is_user = bool(r["by_user"])
    shown = full_body if is_user or len(full_body) <= clip else full_body[:clip] + f"…（全文调 hakoniwa_nijika_note(op='list', key='{r['key']}')）"
    return {"key": r["key"], "body": shown, "by_user": is_user, "updated_at": r["updated_at"].isoformat()}


async def standing_notes(conn: asyncpg.Connection, sealer: Sealer) -> list[dict[str, Any]]:
    """每轮聊天都带上的短笔记：用户亲笔写的与偏好/风格/模式/人物笔记；用户亲笔永不静默丢弃。"""
    rows = await conn.fetch(
        "SELECT key, body, by_user, updated_at FROM butler_notes "
        "WHERE by_user OR key LIKE ANY($1::text[]) ORDER BY by_user DESC, updated_at DESC",
        [p + "%" for p in STANDING_PREFIXES],
    )
    out: list[dict[str, Any]] = []
    omitted: list[str] = []
    total = 0
    for r in rows:
        v = _note_view(sealer, r, STANDING_CLIP)
        must_keep = bool(v["by_user"])
        if not must_keep and total + len(v["body"]) > STANDING_TOTAL:
            omitted.append(str(v["key"]))
            continue
        total += len(v["body"])
        out.append({"key": v["key"], "body": v["body"], "by_user": v["by_user"]})
    if omitted:
        shown_omitted = ", ".join(omitted[:15]) + (f" 等 {len(omitted)} 条" if len(omitted) > 15 else "")
        out.append({
            "key": "_omitted_notes",
            "body": f"另有 {len(omitted)} 条较旧笔记超出首包容量未展开（{shown_omitted}），需要时可调 hakoniwa_nijika_note(op='list', key=...) 查阅。",
            "by_user": False,
        })
    res_note = await personal_resources.standing_map_note(conn)
    if res_note is not None:
        out.append({"key": res_note["key"], "body": res_note["body"], "by_user": False})
    return out


CONTEXT_SECTIONS = frozenset({
    "waiting", "notes", "concerns", "portrait", "projects", "life", "mail", "qq", "dispatches", "insight",
    "economy", "fleet",
})


def _parse_context_sections(sections: str) -> set[str] | None:
    raw = [s.strip().lower() for s in re.split(r"[,，\s]+", sections or "") if s.strip()]
    bad = [s for s in raw if s not in CONTEXT_SECTIONS]
    if bad:
        raise ValueError(f"sections 含未知段落 {bad}，可选：{sorted(CONTEXT_SECTIONS)}")
    return set(raw) or None


async def nijika_context_op(st: Any, who: Principal, day: str = "", scope: str = "full", sections: str = "") -> dict[str, Any]:
    check_nijika_scope(who)
    if scope not in ("full", "work"):
        raise ValueError("scope 只能是 full 或 work")
    async with st.pool.acquire() as conn:
        eff_who = await scoped_principal(conn, st, who)
        if not eff_who.can("nijika") and not auth_gate.allows(eff_who, "sealed_data"):
            raise PermissionError(f"403 {auth_gate.RESOURCE_HINTS['sealed_data']}")
        if scope == "work":
            rows = await conn.fetch("SELECT key,body,updated_at FROM butler_notes WHERE key LIKE 'lesson:%' ORDER BY updated_at DESC LIMIT 20")
            return {"ok": True, "today": st.brain.today_fn().isoformat(), "scope": "work",
                    "learning": {"topic_recall": await context_builder.get_mode(conn),
                                 "lessons": [{"key": r["key"], "body": st.sealer.open(r["body"]), "updated_at": r["updated_at"].isoformat()} for r in rows]},
                    "note": "这是最近的经验笔记。topic_recall 为 inject 时，本人主聊和本人委托可按话题参考相关做法。项目现状用 brief(pm_pack, project)，执行结果用 dispatch(history, project/item_id)。"}
        if (sections or "").startswith("workspace:"):
            return await workspaces.recent(conn, st.sealer, sections.removeprefix("workspace:").strip())
    selected = _parse_context_sections(sections)
    # economy / fleet 按需点名才查，避免默认 full 首包膨胀（同源复用 observatory / jobs_registry）
    want = (CONTEXT_SECTIONS - {"economy", "fleet"}) if selected is None else selected
    on = life_sense.parse_day(day)
    now_dt = st.brain.now_fn()
    today_d = st.brain.today_fn()
    diary_d = daytalk.diary_date(now_dt)
    tz_name = getattr(getattr(st.brain, "settings", None), "timezone", None) or getattr(getattr(st, "settings", None), "timezone", None) or "Asia/Tokyo"

    pending_items: list[dict[str, Any]] = []
    open_total = 0
    lessons: list[dict[str, Any]] = []
    notes: list[dict[str, Any]] = []
    concerns: list[dict[str, Any]] = []
    portrait_items: list[dict[str, Any]] = []
    portrait_summary = ""
    projects: list[dict[str, Any]] = []
    project_pulse_pack: Any = None
    freshness: Any = None
    github_7d: Any = None
    recordings: Any = None
    rhythm: Any = None
    life_snap: Any = None
    his_response: Any = None
    day_full = None
    pursuing: Any = None
    sense_sync_status: Any = None
    mail_todos: Any = None
    qq_digest: Any = None
    inflight_slim: Any = []
    goal_steps_open: Any = []

    async with st.pool.acquire() as conn:
        bridge = await nijika_bridge.get_status_snapshot(conn)
        if "waiting" in want:
            pending_items = await butler_items.pending(conn, st.sealer, today_d, limit=WAITING_CAP_2193)
            open_total = await butler_items.decision_open_count(conn, today_d, st.sealer)

        if "notes" in want:
            lesson_rows = await conn.fetch(
                "SELECT key, body, by_user, updated_at FROM butler_notes WHERE key LIKE 'lesson:%' ORDER BY updated_at DESC LIMIT 30"
            )
            lessons = [
                {
                    "key": r["key"],
                    "body": st.sealer.open(r["body"]),
                    "by_user": bool(r["by_user"]),
                    "updated_at": r["updated_at"].isoformat(),
                }
                for r in lesson_rows
            ]
            note_rows = await conn.fetch(
                "SELECT key, body, by_user, updated_at FROM butler_notes WHERE key NOT LIKE 'lesson:%' AND key NOT LIKE 'nenrin:%' "
                "ORDER BY by_user DESC, updated_at DESC LIMIT 12"
            )
            notes = [_note_view(st.sealer, r) for r in note_rows]

        if "concerns" in want:
            raw_concerns = await heart.listing(conn, st.sealer, ("open", "waiting"))
            for c in raw_concerns:
                item_c = dict(c)
                for fld in ("note", "evidence"):
                    val = item_c.get(fld)
                    if isinstance(val, str) and len(val) > 800:
                        item_c[fld] = val[:800] + "…"
                concerns.append(item_c)

        if "portrait" in want:
            raw_portrait_items = await portrait.listing(conn, st.sealer, diary_d)
            # 优先保留用户已确认的 want/focus/drive，避免被其他类别或近期条目挤出前排
            _prio = {"want": 0, "focus": 1, "drive": 2}
            ordered_portrait = sorted(
                raw_portrait_items,
                key=lambda p: (0 if p.get("status") == "confirmed" else 1, _prio.get(p.get("facet"), 9)),
            )
            portrait_items = [
                {k: p[k] for k in ("id", "facet", "text", "status", "updated_at") if k in p}
                for p in ordered_portrait[:20]
            ]
            portrait_summary = await portrait.block(conn, st.sealer, diary_d)
            try:
                his_response = await feedback.block(conn, st.sealer, now_dt, ZoneInfo(tz_name))
            except Exception as exc:  # noqa: BLE001
                his_response = {"unavailable": f"{type(exc).__name__}：这次没取到"}

        if "projects" in want:
            proj_rows = await conn.fetch(
                """SELECT project, status, stage_summary, recent_progress, pending_decisions, updated_at
                   FROM project_digests
                   ORDER BY (status IN ('paused', 'archived')) ASC, updated_at DESC LIMIT 16"""
            )
            projects = [
                {
                    "project": r["project"],
                    "status": r["status"] or "active",
                    "stage_summary": r["stage_summary"],
                    "recent_progress": (list(r["recent_progress"] or []) if not isinstance(r["recent_progress"], str) else json.loads(r["recent_progress"]))[:3],
                    "pending_decisions": (list(r["pending_decisions"] or []) if not isinstance(r["pending_decisions"], str) else json.loads(r["pending_decisions"]))[:3],
                    "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
                }
                for r in proj_rows
            ]
            # 数据新不新（计划阶段 3.6）：登记表里旧了、一条都没有的列出来，她答的时候说一句数据到哪天
            try:
                src = await data_sources.status(conn, now_dt)
                freshness = {"as_of": now_dt.isoformat(),
                             "stale": [f"{s['label']}（最近 {str(s['latest_at'])[:16].replace('T', ' ')}）" for s in src if s["state"] == "stale"],
                             "no_data": [s["label"] for s in src if s["state"] in ("empty", "unknown")]}
            except Exception as exc:  # noqa: BLE001
                freshness = {"unavailable": f"{type(exc).__name__}：这次没取到"}
            # 项目材料里加近 7 天 GitHub 上的动静（计划阶段 3.2：以前她读不到）：每个仓库提交几次、CI 红了几次
            try:
                gh = await _events.github_activity(conn, st.sealer, now_dt - timedelta(days=7), now_dt)
                github_7d = {"repos": gh["repos"][:10], "waiting": gh["waiting"], "as_of": now_dt.isoformat()}
            except Exception as exc:  # noqa: BLE001 — 读不到不拖垮其余上下文
                github_7d = {"unavailable": f"{type(exc).__name__}：这次没取到"}
            try:
                pulse_raw = await project_pulse.fetch(getattr(st, "nenrin", None), days=14, limit=24)
                project_pulse_pack = project_pulse.compact_for_nijika(pulse_raw, max_projects=12)
            except Exception as exc:  # noqa: BLE001 — 年轮脉络读不到不拖垮其余上下文
                project_pulse_pack = {"unavailable": f"{type(exc).__name__}：这次没取到", "projects": []}

        if "life" in want:
            try:
                recordings = await life_sense.recordings_recent(conn, st.sealer, now_dt, max_recordings=8, max_notes=6)
            except Exception as exc:  # noqa: BLE001 — 生活感知读不到不拖垮其余上下文
                recordings = {"unavailable": f"{type(exc).__name__}：这次没取到"}
            try:
                rhythm = await desk_pack._rhythm(conn, st.sealer, today_d, now_dt, tz_name)
            except Exception as exc:  # noqa: BLE001
                rhythm = {"unavailable": f"{type(exc).__name__}：这次没取到"}
            try:
                life_snap = await life_state.read_state(
                    conn, st.sealer, day=on or today_d, tz_id=tz_name, now_dt=now_dt,
                    include=("now", "baseline", "momentum"),
                )
            except Exception as exc:  # noqa: BLE001
                life_snap = {"unavailable": f"{type(exc).__name__}：这次没取到"}

        if on is not None:
            try:
                day_full = await life_sense.day_detail(conn, st.sealer, on, ZoneInfo(tz_name))
            except Exception as exc:  # noqa: BLE001
                day_full = {"day": on.isoformat(), "unavailable": f"{type(exc).__name__}：这次没取到"}
            day_full.update(await _day_more(conn, st, eff_who, on, ZoneInfo(tz_name), now_dt))
            try:   # 那一天定稿过的日页：以后表改了、删了，她还能照当时存下的那一份讲
                kept = await day_page.latest(conn, st.sealer, on)
                if kept is not None:
                    day_full["kept_page"] = {"frozen_at": kept["frozen_at"], "version": kept["version"], "page": kept["page"]}
            except Exception as exc:  # noqa: BLE001
                day_full.setdefault("more_unavailable", {})["kept_page"] = f"{type(exc).__name__}：这次没取到"

        if "concerns" in want:
            try:
                pursuing = await heart.pursuing(conn, st.sealer, limit=10)
            except Exception as exc:  # noqa: BLE001
                pursuing = {"unavailable": f"{type(exc).__name__}：这次没取到"}

        if "dispatches" in want:
            try:
                sense_sync_status = await sense_sync.status(conn)
            except Exception as exc:  # noqa: BLE001
                sense_sync_status = {"unavailable": f"{type(exc).__name__}：这次没取到"}
            try:
                inflight = await butler_items.inflight(conn, st.sealer, today_d, limit=8)
                inflight_slim = [
                    {
                        "id": it["id"],
                        "title": it.get("title"),
                        "status": it.get("status"),
                        "state": (it.get("exec") or {}).get("state"),
                        "concern_key": it.get("concern_key") or "",
                        "project": (it.get("action") or {}).get("project"),
                    }
                    for it in inflight
                ]
            except Exception as exc:  # noqa: BLE001
                inflight_slim = {"unavailable": f"{type(exc).__name__}：这次没取到"}
            try:
                step_rows = await conn.fetch(
                    """SELECT g.id AS goal_id, g.title AS goal_title, s.id AS step_id, s.title AS step_title, s.done, s.due
                       FROM goal_steps s JOIN goals g ON g.id = s.goal_id
                       WHERE g.status = '进行中' AND NOT s.done
                       ORDER BY s.due NULLS LAST, s.id LIMIT 8"""
                )
                goal_steps_open = [
                    {
                        "goal_id": int(r["goal_id"]),
                        "goal": str(r["goal_title"] or ""),
                        "step_id": int(r["step_id"]),
                        "step": str(r["step_title"] or ""),
                        "due": r["due"].isoformat() if r["due"] else None,
                        "trust": "user_confirmed",
                    }
                    for r in step_rows
                ]
            except Exception as exc:  # noqa: BLE001
                goal_steps_open = {"unavailable": f"{type(exc).__name__}：这次没取到"}

        if "mail" in want or "qq" in want:
            from . import sense_distill
            if "mail" in want:
                if not auth_gate.allows(eff_who, "mail"):   # 和 recall、/api/today 同一道闸门，且遵守桥接调用方收窄（规范 5）
                    mail_todos = {"unavailable": auth_gate.RESOURCE_HINTS["mail"]}
                else:
                    try:
                        mail_todos = await sense_distill.mail_todo_block(conn, st.sealer, today_d)
                    except Exception as exc:  # noqa: BLE001
                        mail_todos = {"unavailable": f"{type(exc).__name__}：这次没取到"}
            if "qq" in want:
                try:
                    qq_digest = await sense_distill.qq_said_digest(conn, st.sealer, today_d)
                except Exception as exc:  # noqa: BLE001
                    qq_digest = {"unavailable": f"{type(exc).__name__}：这次没取到"}

    insight_sketch = ""
    eff_settings = getattr(st, "settings", None) or getattr(getattr(st, "brain", None), "settings", None)
    if "insight" in want and eff_settings is not None and insight.enabled(eff_settings):
        try:
            insight_sketch = await insight.brief(eff_settings, pool=st.pool, sealer=st.sealer)
        except Exception:  # noqa: BLE001
            insight_sketch = ""

    nenrin_identity: list[dict[str, Any]] = []
    nenrin_cli = getattr(st, "nenrin", None)
    if nenrin_cli is not None and hasattr(nenrin_cli, "identity") and ({"portrait", "notes"} & want):
        try:
            nenrin_identity = await nenrin_cli.identity()
        except Exception:  # noqa: BLE001
            nenrin_identity = []

    out: dict[str, Any] = {
        "ok": True,
        "today": today_d.isoformat(),
        "busy_run_id": bridge["busy_run_id"],
        "busy_task_id": bridge["busy_task_id"],
        "bridge": bridge,
        "context_contract": {
            "chat": "lean pulse + pursuing；明细用 recall / mail_* / day=，勿空刷 context；只需部分块时传 sections",
            "bg": "hand_callback / think 已可带 related_concerns；结果写回 concern，不只靠摘要",
            "trust": "user_confirmed=用户亲口确认；sensor_observed=传感器/采集；source_extracted=模型或规则从原文抽出；nijika_hypothesis=尚未证实",
        },
    }
    if selected is not None:
        out["sections"] = sorted(selected)
    if "dispatches" in want:
        out["sense_sync"] = sense_sync_status
    if "waiting" in want:
        out["waiting_today"] = [
            {
                "id": it["id"],
                "key": it["key"],
                "kind": it["kind"],
                "title": it["title"],
                "why": it["why"],
                "did": it.get("did", ""),
                "revision": it["revision"],
                "status": it["status"],
            }
            for it in pending_items[:WAITING_CAP_2193]
        ]
        out["waiting_open_count"] = open_total
        out["waiting_cap"] = WAITING_CAP_2193
    if "notes" in want:
        out["butler_notes"] = notes
        out["learning"] = {
            "lessons": lessons,
            "workflow": "新经验（含正向经验与踩坑边界）可用 dispatch(op='learn') 更新。",
        }
    if nenrin_identity:
        out["nenrin_identity"] = nenrin_identity
    if "concerns" in want:
        out["heart_concerns"] = concerns
        out["pursuing"] = pursuing
    if "dispatches" in want:
        out["inflight_dispatches"] = inflight_slim
        out["goal_steps_open"] = goal_steps_open
        t3_live = await t3_workspace.live_t3_digest_for_context(st)
        if t3_live is not None:
            out["t3_workshop"] = t3_live
    if "mail" in want:
        out["mail_todos"] = mail_todos
    if "qq" in want:
        out["qq_said_digest"] = qq_digest
    if "portrait" in want:
        out["his_response"] = his_response
    if "insight" in want:
        out["insight_sketch"] = insight_sketch
        out["insight_hint"] = "跨月长线模式、知行张力与他真正想要的事，可调 hakoniwa_nijika_insight(op='read', model_id='mainline'|'patterns'|'gaps'|'desire'|'shaping'|'people' 或 query='...') 深读。"
    if "portrait" in want:
        out["portrait"] = {
            "summary": portrait_summary,
            "items": portrait_items,
        }
    if "projects" in want:
        out["projects"] = projects
        out["project_pulse"] = project_pulse_pack
        out["github_7d"] = github_7d
        out["freshness"] = freshness
    if "life" in want:
        out["recordings"] = recordings
        out["rhythm"] = rhythm
        out["life_state"] = life_snap
    if "economy" in want or "fleet" in want:
        obs_snap: dict[str, Any] | None = None
        try:
            obs_snap = await observatory.get_observatory_snapshot(
                st.pool,
                st.sealer,
                today_d=today_d,
                now_dt=now_dt,
                live_reader=getattr(st, "live", None),
                nenrin_client=getattr(st, "nenrin", None),
            )
        except Exception as exc:  # noqa: BLE001
            err_obj = {"unavailable": f"{type(exc).__name__}：这次没取到"}
            if "economy" in want:
                out["economy"] = err_obj
            if "fleet" in want:
                out["fleet"] = err_obj
        if obs_snap is not None:
            if "economy" in want:
                books = obs_snap.get("books") or {}
                out["economy"] = {
                    "personal": obs_snap.get("personal_finance"),
                    "company": obs_snap.get("company_finance"),
                    "books": books,
                    "daigou": books.get("daigou"),
                    "mercari": obs_snap.get("mercari_studio"),
                    "generated_at": obs_snap.get("generated_at"),
                }
            if "fleet" in want:
                try:
                    cfg = getattr(st, "settings", None)
                    jobs_enabled = {
                        "loop": getattr(st, "loop", None) is not None,
                        "watch": getattr(st, "loop", None) is not None and bool(cfg and cfg.loop_source_key.get_secret_value()),
                        "nenrin": bool(cfg and cfg.nenrin_key.get_secret_value()),
                    }
                    async with st.pool.acquire() as conn:
                        jh = await jobs_registry.health(conn, jobs_enabled)
                    out["fleet"] = {
                        "telemetry": obs_snap.get("fleet_telemetry"),
                        "jobs_health": {"ok": jh.get("ok"), "stale": jh.get("stale"), "waiting": jh.get("waiting")},
                        "t3_workshop": await t3_workspace.live_t3_digest_for_context(st),
                        "generated_at": obs_snap.get("generated_at"),
                    }
                except Exception as exc:  # noqa: BLE001
                    out["fleet"] = {"unavailable": f"{type(exc).__name__}：这次没取到"}
    out["recall_hint"] = "查旧日记/周报（周回顾）/邮件/录音/微信聊天/QQ said/健康序列用 hakoniwa_nijika_recall(query=...)；带时间范围回忆经历可不传 domains 或包含 briefs。不要每轮全量灌历史。"
    if day_full is not None:
        out["day_full"] = day_full
    # 整份要到得了她手里（2026-11-18）：线上这一包涨到 8.8 万字，她那边只留头尾，对他的理解、速写、他的反应全被截掉。
    # 超预算就按 _CONTEXT_SLIM 的顺序瘦身，见 pack_fit。
    out = pack_fit.fit(out, pack_fit.PACK_BUDGET, _CONTEXT_SLIM, _CONTEXT_DROPPABLE)
    # 他是谁、他此刻在做什么放最前面：就算哪天又被截短，留下的也是这几段（2026-11-15 评测台：作息和录音排在中间被截掉，
    # 她答「最近在忙什么」时说没有记录）
    first = [k for k in CONTEXT_FIRST if k in out]
    return {**{k: out[k] for k in first}, **{k: v for k, v in out.items() if k not in CONTEXT_FIRST}}


async def _day_more(conn: Any, st: Any, who: Principal, on: date, tz: ZoneInfo, now_dt: datetime) -> dict[str, Any]:
    """一次问完的「这天」（计划阶段 3.4）：day_detail 给了录音、笔记、去了哪；这里补齐那天的日程、花了什么、重要的信、
    电脑和手机在用什么、听了什么、和她说过什么、QQ 上说过什么。每一块读各自的出处，读不到的那块写 unavailable，不拖垮别的。"""
    from . import calendar_hub, domains as _domains, gcal, screen_time, sense_distill
    out: dict[str, Any] = {}
    unavailable: dict[str, str] = {}
    start = datetime.combine(on, datetime.min.time(), tz)
    end = start + timedelta(days=1)

    async def part(name: str, fn: Any) -> None:
        try:
            out[name] = await fn()
        except Exception as exc:  # noqa: BLE001
            unavailable[name] = f"{type(exc).__name__}：这次没取到"

    async def schedule() -> Any:
        events, marks, _undated = await calendar_hub.day_entries(
            conn, st.sealer, st.settings, win_start=on, win_end=on + timedelta(days=1),
            today_d=now_dt.astimezone(tz).date(),
        )
        iso = on.isoformat()
        return {"events": [{k: e[k] for k in ("title", "start_time", "end_time", "location") if e.get(k)} for e in events.get(iso, [])],
                "marks": [{k: m[k] for k in ("badge", "title") if m.get(k)} for m in marks.get(iso, [])],
                "google_calendar_coverage": await gcal.window_coverage(conn, start, end)}

    async def spending() -> Any:
        rows = await _domains.list_items(conn, _domains.COLLECTIONS["transactions"], st.sealer, since=on, until=on, limit=200)
        total: dict[str, float] = {}
        for r in rows:
            if r.get("direction") == "支出" and r.get("amount") is not None:
                cur = r.get("currency") or "JPY"
                total[cur] = round(total.get(cur, 0.0) + float(r["amount"]), 2)
        return {"expense_by_currency": total,
                "items": [f"{r.get('merchant') or ''} {r.get('direction') or ''}{r.get('amount')} {r.get('currency') or ''} {r.get('category') or ''}".strip()
                          for r in rows[:20]]}

    async def mail_day() -> Any:
        if not auth_gate.allows(who, "mail"):
            return {"withheld": auth_gate.RESOURCE_HINTS["mail"]}
        days = max(1, min((now_dt.astimezone(tz).date() - on).days + 1, 60))
        items = [i for i in await mail_projection.info(conn, st.sealer, days=days, limit=200) if str(i.get("received_at") or "")[:10] == on.isoformat()]
        items.sort(key=lambda i: (not i.get("important"), not i.get("needs_action")))
        return [{k: i.get(k) for k in ("sender", "summary", "action", "important") if i.get(k)} for i in items[:8]]

    async def screens() -> Any:
        s = await screen_time.load(conn, st.sealer, start, end, now=now_dt, tz=tz)
        detail = await screen_time.load_computer_detail(conn, st.sealer, start, end)
        apps: dict[str, float] = {}
        for h in s.mac_hours(start, end):
            for n, m in h.apps.items():
                apps[n] = apps.get(n, 0.0) + m
        mac, phone = s.observed_day(start, end)
        return {"computer_minutes": mac,
                "computer_top_apps": [{"app": n, "minutes": round(m)} for n, m in sorted(apps.items(), key=lambda kv: -kv[1])[:6] if m >= 1],
                "computer_windows": detail["windows"][:10],
                "computer_web_domains": detail["web_domains"][:8],
                "git_commits": detail["git_commits"][:15],
                "phone": phone}

    async def music_day() -> Any:
        return await music_projection.day_music_lines_from_events(conn, st.sealer, start, end, limit=10)

    async def watching_day() -> Any:
        return await cinema_projection.day_watches_from_events(conn, st.sealer, start, end)

    async def with_her() -> Any:
        rows = await conn.fetch("""SELECT parts FROM chat_messages WHERE role='user' AND author NOT LIKE 'agent:%' AND created_at >= $1 AND created_at < $2 AND NOT EXISTS(SELECT 1 FROM persona_cards p WHERE p.thread_id=chat_messages.thread_id)
                                   ORDER BY id LIMIT 60""", start, end)
        from . import plain_chat
        lines = [plain_chat._one_line(plain_chat._plain(plain_chat._parts(st.sealer, r["parts"])))[:300] for r in rows]
        return [x for x in lines if x and not x.startswith("【验收】")][:30]   # 验收借他对话框发的不是他的话

    async def qq_day() -> Any:
        return await sense_distill.qq_said_digest(conn, st.sealer, on)

    for name, fn in (("schedule", schedule), ("spending", spending), ("mail", mail_day), ("screens", screens),
                     ("music", music_day), ("watched", watching_day), ("talked_with_her", with_her), ("qq_said", qq_day)):
        await part(name, fn)
    if unavailable:
        out["more_unavailable"] = unavailable
    return out


CONTEXT_FIRST = ("ok", "today", "slimmed", "day_full", "insight_sketch", "insight_hint", "portrait",
                 "rhythm", "recordings", "mail_todos", "waiting_today", "waiting_open_count", "waiting_cap",
                 "his_response", "pursuing", "active_missions", "goal_steps_open", "heart_concerns", "inflight_dispatches", "qq_said_digest")

LESSON_CLIP = 400
_CONCERN_DETAIL = ("log", "thoughts", "last_thought_at", "created_at", "origin_label", "source_seen_at")
_CONCERN_IN_PURSUING = ("key", "status", "origin", "view", "waiting_for", "next_look", "weight", "question")


def _slim_lessons(pack: dict[str, Any]) -> str | None:
    """经验笔记每条只留开头。线上 30 条全文 2.2 万字，占了整包四分之一，大半是派活验收的细节。他亲笔写的不截。"""
    learning = pack.get("learning")
    lessons = learning.get("lessons") if isinstance(learning, dict) else None
    if not isinstance(lessons, list):
        return None
    changed = False
    new = []
    for x in lessons:
        body = str(x.get("body") or "")
        if not x.get("by_user") and len(body) > LESSON_CLIP + 1:
            x = {"key": x.get("key"), "body": body[:LESSON_CLIP] + "…", "by_user": False}
            changed = True
        new.append(x)
    if not changed:
        return None
    pack["learning"] = {**learning, "lessons": new}
    return "learning.lessons：每条只留开头；全文用 hakoniwa_nijika_context(scope='work')，或 hakoniwa_nijika_note(op='list', key='…') 看单条"


def _slim_concerns(pack: dict[str, Any]) -> str | None:
    """挂念去掉经过记录和空着的字段；已经在 pursuing 里的那几件，pursuing 给过的字段不再重复。
    线上 11 条里光 log 就有一万多字；她要回看某一件的经过时再单独取。"""
    concerns = pack.get("heart_concerns")
    if not isinstance(concerns, list) or not any(isinstance(c, dict) and any(k in c for k in _CONCERN_DETAIL) for c in concerns):
        return None
    pursuing = pack.get("pursuing")
    in_pursuing = {p.get("id") for p in pursuing if isinstance(p, dict)} if isinstance(pursuing, list) else set()
    slim = []
    for c in concerns:
        if isinstance(c, dict):
            skip = _CONCERN_DETAIL + (_CONCERN_IN_PURSUING if c.get("id") in in_pursuing else ())
            c = {k: v for k, v in c.items() if k not in skip and v not in ("", None, [])}
        slim.append(c)
    pack["heart_concerns"] = slim
    return "heart_concerns：没带每件事的经过记录，pursuing 里有的字段不重复；要看全用 hakoniwa_nijika_concern(op='list')"


def _slim_projects(pack: dict[str, Any]) -> str | None:
    projects = pack.get("projects")
    changed = False
    if isinstance(projects, list) and (len(projects) > 10 or any(isinstance(p, dict) and len(p.get("recent_progress") or []) > 1 for p in projects)):
        pack["projects"] = [{**p, "recent_progress": list(p.get("recent_progress") or [])[:1]} if isinstance(p, dict) else p for p in projects[:10]]
        changed = True
    pp = pack.get("project_pulse")
    if isinstance(pp, dict) and isinstance(pp.get("projects"), list) and len(pp["projects"]) > 8:
        pack["project_pulse"] = {
            **pp,
            "projects": [
                {
                    **p,
                    "open_failures": list(p.get("open_failures") or [])[:2],
                    "open_next": list(p.get("open_next") or [])[:2],
                    "recent_verified": list(p.get("recent_verified") or [])[:1],
                    "recent_arcs": list(p.get("recent_arcs") or [])[:2],
                }
                if isinstance(p, dict) else p
                for p in pp["projects"][:8]
            ],
        }
        changed = True
    return "projects：只放最近动过的 10 个、每个一条近况；某个项目的现状用 hakoniwa_nijika_brief(op='pm_pack', project='…')" if changed else None


def _slim_portrait_items(pack: dict[str, Any]) -> str | None:
    port = pack.get("portrait")
    if not isinstance(port, dict) or not port.get("items"):
        return None
    pack["portrait"] = {k: v for k, v in port.items() if k != "items"}
    return "portrait：只放了 summary，内容和 items 是同一份；要带编号的逐条用 hakoniwa_nijika_portrait(op='read')"


# 瘦身顺序：先去掉最不值得占地方的明细。他是谁（速写、理解）、他的反应、在追的事、目标不在这里面，不瘦。
_CONTEXT_SLIM = (_slim_lessons, _slim_concerns, pack_fit.slim_footprints, pack_fit.slim_health, pack_fit.slim_recording_meta,
                 pack_fit.slim_excerpts(160),
                 _slim_projects, _slim_portrait_items)
# 瘦完还超时，从前往后把整栏换成一句去哪取
_CONTEXT_DROPPABLE = (
    ("github_7d", "近 7 天各仓库的提交和 CI 这次没放"),
    ("project_pulse", "年轮全项目脉络这次超预算没放，可用年轮 search_facts 或下次单独查"),
    ("projects", "各项目现状用 hakoniwa_nijika_brief(op='pm_pack', project='…')"),
    ("learning", "经验用 hakoniwa_nijika_context(scope='work')"),
    ("butler_notes", "随身笔记用 hakoniwa_nijika_note(op='list')"),
    ("heart_concerns", "挂念用 hakoniwa_nijika_concern(op='list')；最要紧的十件在 pursuing"),
)



async def nijika_note_op(
    st: Any,
    who: Principal,
    *,
    op: str,
    key: str = "",
    body: str = "",
    share: bool = False,
) -> dict[str, Any]:
    check_nijika_scope(who)
    act = (op or "").strip().lower()
    if act == "list":
        # 未传 key 或 key="" 保持全量，兼容不带 key 的旧调用。
        # 非空 key 按主键精确匹配：命中只回这一条，没有则 notes=[]，其他 key 不进结果。
        raw = key if isinstance(key, str) else ""
        async with st.pool.acquire() as conn:
            if raw != "":
                raw_clean = raw.strip()
                norm_key = _normalize_note_key(raw_clean)
                rows = await conn.fetch(
                    "SELECT key, body, by_user, updated_at FROM butler_notes WHERE key = $1 OR key = $2 ORDER BY (key = $1) DESC LIMIT 1",
                    raw_clean,
                    norm_key,
                )
            else:
                rows = await conn.fetch(
                    "SELECT key, body, by_user, updated_at FROM butler_notes ORDER BY by_user DESC, updated_at DESC"
                )
        return {
            "ok": True,
            "notes": [
                (
                    {
                        "key": r["key"],
                        "body": st.sealer.open(r["body"]),
                        "by_user": bool(r["by_user"]),
                        "updated_at": r["updated_at"].isoformat(),
                    }
                    if (raw != "" or bool(r["by_user"]) or not str(r["key"] or "").startswith("lesson:"))
                    else _note_view(st.sealer, r, clip=280)
                )
                for r in rows
            ],
        }
    if act == "set":
        if not (body or "").strip():
            return {"ok": False, "error": "set 操作需要非空 body；删除笔记请用 op='delete'"}
        return await _mcp_note_write(st, key=key, body=body, share=bool(share))
    if act == "delete":
        return await _mcp_note_write(st, key=key, body="", share=False)
    return {"ok": False, "error": "op 只能是 list、set 或 delete"}


# ---------- 3. hakoniwa_nijika_concern ----------

_RELATIVE_LOOK = re.compile(r"^\+?\s*(\d+(?:\.\d+)?)\s*(m|min|分钟?|h|小时|d|天)$", re.I)
NEXT_LOOK_MAX = timedelta(days=60)
NEXT_LOOK_MIN = timedelta(minutes=1)


def parse_next_look(raw: str, now: datetime) -> datetime | None | bool:
    """她给的回看时间 → 东京时间的时刻。空串：不改（返回 None）；none / clear / 不用了：清掉（返回 False）。
    认两种写法：相对的（30m、6h、1d、「2小时」）和绝对的（2026-11-16T09:00，没写时区按东京时间）。
    太近（不到 1 分钟）、太远（超过 60 天）、已经过去的都报错，让她改一个，不悄悄改成别的时间。"""
    text = (raw or "").strip()
    if not text:
        return None
    if text.lower() in ("none", "clear", "null", "off") or text in ("不用了", "取消", "清掉"):
        return False
    m = _RELATIVE_LOOK.match(text)
    if m:
        n, unit = float(m.group(1)), m.group(2).lower()
        delta = timedelta(minutes=n) if unit in ("m", "min", "分", "分钟") else timedelta(hours=n) if unit in ("h", "小时") else timedelta(days=n)
        at = now + delta
    else:
        try:
            at = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("next_look 写成 30m / 6h / 1d 这样的相对时间，或 2026-11-16T09:00 这样的时刻") from exc
        if at.tzinfo is None:
            at = at.replace(tzinfo=now.tzinfo or ZoneInfo("Asia/Tokyo"))
    if at - now < NEXT_LOOK_MIN:
        raise ValueError(f"回看时间 {at:%m-%d %H:%M} 已经过去或太近了，写一个以后的时间")
    if at - now > NEXT_LOOK_MAX:
        raise ValueError("回看时间最远两个月以后")
    return at


async def _chat_thread_of_current_turn(conn: asyncpg.Connection) -> int | None:
    """当前回复所属的对话线程：前台查运行中 ask，潜意识取入队 tell_thread，纯后台返回 None 防串台。"""
    turn_meta = nijika_bridge.current_mcp_turn_meta() or {}
    lane_low = str(turn_meta.get("lane") or "").strip().lower()
    meta_rid = turn_meta.get("run_id")
    if lane_low == "subconscious":
        tt = (await _subconscious_inbox_ctx(conn, turn_meta)).get("tell_thread")
        if isinstance(tt, int) and not isinstance(tt, bool) and tt > 0:
            return tt
    if lane_low == "bg" and (meta_rid is None or int(meta_rid) <= 0):
        return None
    run_id = int(meta_rid) if meta_rid is not None and int(meta_rid) > 0 else await nijika_bridge.get_busy_run_id(conn)
    if run_id is None:
        return None
    return await conn.fetchval(
        "SELECT m.thread_id FROM chat_messages m JOIN butler_runs r ON r.id = m.run_id WHERE m.run_id = $1 AND r.job = 'ask' AND r.status = 'running' ORDER BY m.id DESC LIMIT 1", run_id)


async def nijika_concern_op(
    st: Any, who: Principal, *, op: str, concern_id: int | None = None, key: str = "", origin: str = "self",
    title: str = "", why: str = "", view: str = "", confidence: str = "", question: str = "",
    to_say: str = "", waiting_for: str = "", weight: float | None = None, status: str = "",
    note: str = "", include_closed: bool = False, next_look: str = "",
    watch_kind: str = "", watch_anchor: str = "", evidence: str = "",
    query: str = "", limit: int = 20, detail: bool = False,
) -> dict[str, Any]:
    check_nijika_scope(who)
    act = (op or "").strip().lower()
    meta = nijika_bridge.current_mcp_turn_meta() or {}
    follow_up_origin = (meta.get("task_id"), meta.get("run_id"))
    watching = act == "watch"
    if watching:
        if watch_kind not in ("reply", "refund", "delivery") or not all(s.strip() for s in (title, waiting_for, next_look)):
            return {"ok": False, "error": "请写清等回复(reply)、到账(refund)还是交付(delivery)，以及标题、认定条件 waiting_for 和到期时间 next_look"}
        if concern_id is not None:
            return {"ok": False, "error": "修改已有委托请用 upsert 和 concern_id"}
        origin, status, act = "user", "waiting", "upsert"
    now_dt = st.brain.now_fn()
    try:
        look_at = parse_next_look(next_look, now_dt) if act == "upsert" else None
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if watching and not isinstance(look_at, datetime):
        return {"ok": False, "error": "要有实际回看时间，才能接下委托"}

    if act == "get":
        async with st.pool.acquire() as conn:
            found = await heart.get_one(conn, st.sealer, concern_id=concern_id, key=key)
        return {"ok": True, "concern": found} if found else {"ok": False, "error": "找不到指定挂念（请传 concern_id 或 key）"}
    if act == "list":
        statuses = ("open", "waiting", "closed", "dropped", "paused") if include_closed else ("open", "waiting", "paused")
        async with st.pool.acquire() as conn:
            return await heart.listing_view(conn, st.sealer, statuses, concern_id=concern_id, key=key, query=query, limit=limit, detail=detail)

    if act == "pause":
        async with st.pool.acquire() as conn, conn.transaction():
            try:
                concern = await heart.set_paused(conn, st.sealer, concern_id, key, True, now_dt, note=note, follow_up_origin=follow_up_origin)
            except heart.HeartError as exc:
                return {"ok": False, "error": str(exc)}
        return {"ok": True, "concern": concern, "note": "已暂停：关联未完成派活不会自动续派"}

    if act == "resume":
        async with st.pool.acquire() as conn, conn.transaction():
            try:
                concern = await heart.set_paused(conn, st.sealer, concern_id, key, False, now_dt, note=note, follow_up_origin=follow_up_origin)
            except heart.HeartError as exc:
                return {"ok": False, "error": str(exc)}
        return {"ok": True, "concern": concern}

    if act == "upsert":
        clean_origin = origin if origin in ("self", "user", "next", "portrait", "item", "inventory", "tension", "life", "mail") else "self"
        clean_conf = confidence if confidence in ("", "low", "mid", "high") else ""
        clean_status = status if status in ("open", "waiting") else "open"

        async with st.pool.acquire() as conn, conn.transaction():
            if watching:
                if watch_anchor:
                    source, sep, ref = watch_anchor.strip().partition(":")
                    accepted = {"reply": {"mail"}, "refund": {"ledger"}, "delivery": {"mail", "deliverable"}}
                    if not sep or not ref or source not in accepted[watch_kind]:
                        return {"ok": False, "error": "关联编号类型不匹配，不确定时留空"}
                    if source in ("ledger", "mail"):
                        resource = "mail" if source == "mail" else "sealed_data"
                        auth_gate.require(await scoped_principal(conn, st, who), resource)
                thread = await _chat_thread_of_current_turn(conn)
                identity = json.dumps([thread, watch_kind, watch_anchor.strip(), key.strip() or " ".join(title.split())])
                key = f"watch:{hashlib.sha256(identity.encode()).hexdigest()[:24]}"
            target = None
            if concern_id is not None:
                target = await conn.fetchrow("SELECT * FROM concerns WHERE id = $1 FOR UPDATE", int(concern_id))
            elif key.strip():
                target = await conn.fetchrow("SELECT * FROM concerns WHERE key = $1 FOR UPDATE", key.strip()[:120])

            if target is None:
                clean_title = " ".join((title or "").split())[:200]
                if not clean_title:
                    return {"ok": False, "error": "新建挂念需要提供 title"}
                gen_key = key.strip()[:120] or f"{clean_origin}:{hashlib.sha1(clean_title.encode()).hexdigest()[:12]}"
                try:
                    cid = await heart.add(conn, st.sealer, clean_origin, gen_key, clean_title, why, weight)
                except heart.HeartError as exc:
                    return {"ok": False, "error": str(exc)}
                if cid is None:
                    # 若已存在同 key（并发）或挂念已满
                    existing = await conn.fetchrow("SELECT * FROM concerns WHERE key = $1 FOR UPDATE", gen_key)
                    if existing is None:
                        return {"ok": False, "error": f"当前挂念已满 {heart.MAX_OPEN} 条，请先 resolve 旧挂念"}
                    target = existing
                else:
                    target = await conn.fetchrow("SELECT * FROM concerns WHERE id = $1 FOR UPDATE", int(cid))

            assert target is not None
            if watching and target["watch_kind"]:
                return {"ok": True, "concern": heart._open(st.sealer, target), "note": "已有这笔委托；改期请用 upsert"}
            cid_int = int(target["id"])
            origin_task, obsolete = await heart.follow_up_writer(conn, cid_int, *follow_up_origin)
            if obsolete:
                return {"ok": False, "error": "这轮跟进已经被改期或停止，不能修改当前挂念"}
            new_title = st.sealer.seal(" ".join(title.split())[:200]) if title.strip() else target["title"]
            new_why = st.sealer.seal(why.strip()[:1500]) if why.strip() else target["why"]
            new_view = st.sealer.seal(view.strip()[:1500]) if view.strip() else target["view"]
            new_q = st.sealer.seal(question.strip()[:600]) if question.strip() else target["question"]
            new_to_say = st.sealer.seal(to_say.strip()[:800]) if to_say.strip() else target["to_say"]
            new_wf = st.sealer.seal(waiting_for.strip()[:400]) if waiting_for.strip() else target["waiting_for"]
            new_conf = clean_conf or target["confidence"]
            new_weight = float(weight) if weight is not None else float(target["weight"])
            new_status = status if status in ("open", "waiting") else (
                "open" if target["status"] in ("closed", "dropped") else target["status"]
            )
            log_text = (note or view or to_say or why or title or "更新挂念").strip()
            new_log = heart._log_add(st.sealer, target["log"], "nijika", log_text, now_dt)  # noqa: SLF001
            # 回看时间：None 不改，False 清掉。设了时间就记下这会儿在答的是哪段对话，回来看完写回那一段；
            # 原来记过的不换（跟进那一轮里她再改时间，这时桥上可能是另一段对话在跑）
            new_look = target["next_look"] if look_at is None else (None if look_at is False else look_at)
            if look_at is False or (look_at is not None and new_look != target["next_look"]):
                await heart.invalidate_follow_ups(conn, cid_int, except_task_id=origin_task)
            tell_thread = target["tell_thread"]
            if isinstance(look_at, datetime) and tell_thread is None:
                tell_thread = await _chat_thread_of_current_turn(conn)

            updated = await conn.fetchrow(
                """UPDATE concerns
                   SET title = $2,
                       why = $3,
                       view = $4,
                       confidence = $5,
                       question = $6,
                       waiting_for = $7,
                       weight = $8,
                       status = $9,
                       log = $10,
                       to_say = $11,
                       next_look = $12,
                       tell_thread = $13,
                       watch_kind = $14,
                       watch_anchor = $15,
                       updated_at = now()
                   WHERE id = $1
                   RETURNING *""",
                cid_int,
                new_title,
                new_why,
                new_view,
                new_conf,
                new_q,
                new_wf,
                new_weight,
                new_status,
                new_log,
                new_to_say,
                new_look,
                tell_thread,
                watch_kind if watching else target["watch_kind"],
                st.sealer.seal(watch_anchor.strip()) if watching and watch_anchor.strip() else target["watch_anchor"],
            )
        out: dict[str, Any] = {"ok": True, "concern": heart._open(st.sealer, updated)}  # noqa: SLF001
        if isinstance(look_at, datetime):
            out["follow_up"] = f"到 {look_at.astimezone(ZoneInfo('Asia/Tokyo')):%m-%d %H:%M} 系统会叫你回来看这件事"
        return out

    if act in ("resolve", "check"):
        resolve_st = "dropped" if status == "dropped" else "closed"
        async with st.pool.acquire() as conn, conn.transaction():
            target = None
            if concern_id is not None:
                target = await conn.fetchrow("SELECT * FROM concerns WHERE id = $1 FOR UPDATE", int(concern_id))
            elif key.strip():
                target = await conn.fetchrow("SELECT * FROM concerns WHERE key = $1 FOR UPDATE", key.strip()[:120])
            if target is None:
                return {"ok": False, "error": "找不到要结案的挂念（请传 concern_id 或 key）"}
            if act == "check":
                if not target["watch_kind"]:
                    return {"ok": False, "error": "不是委托跟进"}
                receipts = await _watch_receipts(conn, st, who, target)
                return {"ok": True, "concern": heart._open(st.sealer, target), "candidates": receipts}
            cid_int = int(target["id"])
            origin_task, obsolete = await heart.follow_up_writer(conn, cid_int, *follow_up_origin)
            if obsolete:
                return {"ok": False, "error": "这轮跟进已经被改期或停止，不能修改当前挂念"}
            if target["watch_kind"] and resolve_st == "closed":
                if evidence.startswith("message:"):
                    verified = await _watch_owner_quote(conn, st.sealer, evidence, target, note.strip())
                else:
                    verified = any(r["evidence"] == evidence for r in await _watch_receipts(conn, st, who, target, evidence=evidence))
                if not note.strip() or not verified:
                    return {"ok": False, "error": "缺少可以核对的完成凭据。保持等待，不要把受理或预计完成当成结果。"}
                note = f"{evidence} · {note.strip()}"
            await heart.invalidate_follow_ups(conn, cid_int, except_task_id=origin_task)
            new_log = heart._log_add(st.sealer, target["log"], "resolve", (note or "挂念已解决").strip(), now_dt)  # noqa: SLF001
            updated = await conn.fetchrow(
                "UPDATE concerns SET status = $2, log = $3, next_look = NULL, updated_at = now() WHERE id = $1 RETURNING *",
                int(target["id"]),
                resolve_st,
                new_log,
            )
            reason = f"关联挂念已{'停止' if resolve_st == 'dropped' else '结案'}：{(note or '已解决').strip()[:120]}"
            withdrawn_ids = await butler_items.withdraw_for_concern(conn, st.sealer, str(target["key"] or ""), reason, st.brain.today_fn())
        out_res: dict[str, Any] = {"ok": True, "concern": heart._open(st.sealer, updated)}  # noqa: SLF001
        if withdrawn_ids: out_res["withdrawn_items"] = withdrawn_ids
        return out_res

    return {"ok": False, "error": "op 只能是 list、watch、check、upsert、resolve、pause 或 resume"}


async def _watch_receipts(conn, st, who, target, *, evidence: str | None = None) -> list[dict[str, Any]]:
    """check 只列近期候选；resolve 在同一权限、锚点和时间范围内先核对指定原件，再限量。"""
    receipt_id = evidence.partition(":")[2] if evidence is not None else None
    anchor = st.sealer.open(target["watch_anchor"]) if target["watch_anchor"] else ""
    source, _, ref = anchor.partition(":")
    if not ref:
        return []
    if source == "mail" and target["watch_kind"] in ("reply", "delivery"):
        if not auth_gate.allows(await scoped_principal(conn, st, who), "mail"):
            raise PermissionError(auth_gate.RESOURCE_HINTS["mail"])
        rows = await mail_projection.fetch_watch_thread_replies(conn, ref, target["created_at"], receipt_id, limit=20)
        return [{"evidence": f"mail:{r['id']}", "subject": st.sealer.open(r["subject"]) if r["subject"] else "",
                 "sender": st.sealer.open(r["sender"]) if r["sender"] else ""} for r in rows]
    if source == "ledger" and target["watch_kind"] == "refund":
        auth_gate.require(await scoped_principal(conn, st, who), "sealed_data")
        # 支持 paypay / wechat / alipay / csv 与 connector:apple-pay 退款入账核验（绝不把同额支出当退款）
        if ref.startswith("applepay:"):
            # 格式：applepay:<merchant>|<amount>|<currency>
            parts = ref.removeprefix("applepay:").split("|")
            m_hint = parts[0].strip() if len(parts) >= 1 else ""
            amt_hint = parts[1].strip() if len(parts) >= 2 else ""
            cur_hint = (parts[2].strip().upper() if len(parts) >= 3 else "") or "JPY"
            rows = await conn.fetch(
                """SELECT id, amount, currency, merchant FROM transactions
                   WHERE direction='收入' AND amount>0 AND dup_of IS NULL AND coalesce(void_reason, '') = ''
                     AND source IN ('connector:apple-pay','paypay','wechat','alipay','csv')
                     AND ($1 = '' OR merchant ILIKE '%' || $1 || '%')
                     AND ($2 = '' OR amount = $2::numeric)
                     AND upper(coalesce(currency, 'JPY')) = $3 AND ($5::text IS NULL OR id::text=$5)
                     AND on_date >= ($4::timestamptz AT TIME ZONE 'Asia/Tokyo')::date
                   ORDER BY id DESC LIMIT 10""",
                m_hint, amt_hint, cur_hint, target["created_at"], receipt_id,
            )
        else:
            rows = await conn.fetch(
                """SELECT id, amount, currency, merchant FROM transactions WHERE direction='收入' AND amount>0
                   AND dup_of IS NULL AND coalesce(void_reason, '') = ''
                   AND source IN ('paypay','wechat','alipay','csv','connector:apple-pay') AND ext_id=$1
                   AND on_date >= ($2::timestamptz AT TIME ZONE 'Asia/Tokyo')::date""",
                ref, target["created_at"],
            )
        return [{"evidence": f"transaction:{r['id']}", "amount": str(r["amount"]), "currency": r["currency"],
                 "merchant": r["merchant"]} for r in rows]
    if source == "deliverable" and target["watch_kind"] == "delivery" and ref.isascii() and ref.isdecimal() and len(ref) <= 18:
        row = await conn.fetchrow(
            """SELECT project, state, head_sha FROM dev_deliverables WHERE id=$1 AND state IN ('ready','merged','deployed')
               AND updated_at >= $2""", int(ref), target["created_at"])
        return [{"evidence": anchor, **dict(row)}] if row else []
    return []


async def _watch_owner_quote(conn, sealer, evidence, target, note) -> bool:
    ref = evidence.removeprefix("message:")
    if not ref.isascii() or not ref.isdecimal() or len(ref) > 18 or not note:
        return False
    parts = await conn.fetchval(
        """SELECT parts FROM chat_messages WHERE id=$1 AND thread_id=$2 AND role='user'
           AND speaker='user' AND created_at >= $3""", int(ref), target["tell_thread"], target["created_at"])
    return bool(parts and any(note == p.get("text", "").strip() for p in plain_chat._parts(sealer, parts) if p.get("type") == "text"))


# ---------- 3b. hakoniwa_nijika_recall ----------

async def nijika_recall_op(
    st: Any,
    who: Principal,
    *,
    query: str,
    domains: list[str] | None = None,
    day: str = "",
    from_day: str = "",
    to_day: str = "",
    limit: int = 8,
    use_semantic: bool = True,
    recording_id: str = "",
    file_id: str = "",
    wechat_session_id: int | None = None,
    seg_start: int = 0,
    seg_end: int | None = None,
) -> dict[str, Any]:
    """按话题检索，或按稳定编号读源文字片段；两条路径共用实际回合的权限。"""
    check_nijika_scope(who)
    from . import life_recall, nijika_artifacts, sense_distill, wechat_archive
    wanted = {d.strip().lower() for d in (domains or []) if d and d.strip()}
    eff_settings = getattr(st, "settings", None) or getattr(getattr(st, "brain", None), "settings", None)
    sealed_doms = {"journal", "briefs", "portrait", "recording", "wechat", "qq", "chat", "health", "ledger", "people", "files", "music", "cinema", "calendar"}
    work_doms = {"projects", "nenrin"}
    async with st.pool.acquire() as conn:
        tctx = await nijika_bridge.active_turn_context(conn, getattr(st, "sealer", None), who=who)
        if tctx.get("_invalid_turn"):
            raise PermissionError("403 无效或已结束的桥接回合上下文")
        eff_who = await scoped_principal(conn, st, who)
        if eff_who.kind != "owner" and not eff_who.can("read"):
            raise PermissionError("403 需要 read 作用域")
        turn_scope = str(tctx.get("scope") or "").strip().lower()
        has_sealed, has_mail = auth_gate.allows(eff_who, "sealed_data"), auth_gate.allows(eff_who, "mail")
        if file_id or (recording_id or "").strip() or wechat_session_id is not None:
            if tctx.get("trusted_input") is False and not await nijika_artifacts.readable_in_untrusted_turn(conn, file_id):
                raise PermissionError("403 当前回合不能读取密封原文")
            if turn_scope == "work":
                raise PermissionError("403 当前为工作分舱（work），禁止读取个人原文片段")
            if not has_sealed:
                raise PermissionError(auth_gate.RESOURCE_HINTS["sealed_data"])
            if file_id:
                return await sense_distill.file_segment(conn, st.sealer, file_id, seg_start, seg_end, blob_dir=getattr(eff_settings, "blob_dir", None))
            if (recording_id or "").strip():
                return await life_recall.get_recording_segment(conn, st.sealer, client_id=recording_id.strip(), start=seg_start, end=seg_end)
            return await wechat_archive.get_session_segment(conn, st.sealer, session_id=int(wechat_session_id), start=seg_start, end=seg_end)
        allowed = (work_doms if turn_scope == "work" else {d for d in sense_distill.ALL_DOMAINS if (has_mail or d != "mail") and (has_sealed or d not in sealed_doms)})
        eff_domains = sense_distill.effective_recall_domains(wanted, allowed, has_time_range=bool((day or "").strip() or (from_day or "").strip() or (to_day or "").strip()))
        if not eff_domains:
            if "mail" in wanted and not has_mail:
                raise PermissionError(auth_gate.RESOURCE_HINTS["mail"])
            if turn_scope == "work":
                raise PermissionError("403 当前为工作分舱（work），仅允许检索 projects / nenrin")
            raise PermissionError(auth_gate.RESOURCE_HINTS["sealed_data"])
        res = await sense_distill.recall(
            conn, st.sealer, query=query, domains=eff_domains, day=day,
            from_day=from_day, to_day=to_day, limit=limit,
            settings=eff_settings, use_semantic=use_semantic, nenrin=getattr(st, "nenrin", None),
        )
        withheld = sorted((wanted or set(sense_distill.ALL_DOMAINS)) - allowed)
        if withheld:
            res["withheld_domains"] = withheld
        return res


async def related_concerns_for_task(
    conn: Any,
    sealer: Any,
    *,
    item_id: int | None = None,
    concern_key: str = "",
    project: str = "",
    limit: int = 5,
) -> list[dict[str, Any]]:
    """后台 claim 预取：与本任务相关的关注摘要（不灌全文）。conn 已是连接，不再 acquire。"""
    keys: list[str] = []
    ck = (concern_key or "").strip()
    if ck:
        keys.append(ck[:120])
    if item_id is not None:
        row = await conn.fetchrow("SELECT concern_key FROM butler_items WHERE id=$1", int(item_id))
        if row and row["concern_key"]:
            keys.append(str(row["concern_key"]))
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for k in keys:
        if k in seen:
            continue
        seen.add(k)
        r = await conn.fetchrow("SELECT * FROM concerns WHERE key=$1", k)
        if r:
            c = heart._open(sealer, r)  # noqa: SLF001
            out.append({
                "id": c["id"], "key": c["key"], "title": c["title"], "status": c["status"],
                "view": (c.get("view") or "")[:200], "waiting_for": c.get("waiting_for") or "",
                "next_look": c.get("next_look"), "trust_note": "view 可能含 nijika_hypothesis",
            })
    if project and len(out) < limit:
        pursuing = await heart.pursuing(conn, sealer, limit=limit)
        for c in pursuing:
            if c["key"] in seen:
                continue
            if project.lower() in (c.get("title") or "").lower() or project.lower() in (c.get("view") or "").lower():
                out.append(c)
                seen.add(c["key"])
            if len(out) >= limit:
                break
    return out[:limit]


# ---------- 4. hakoniwa_nijika_portrait ----------

async def nijika_portrait_op(
    st: Any,
    who: Principal,
    *,
    op: str,
    facet: str = "",
    text: str = "",
    quotes: list[str] | None = None,
    item_id: int | None = None,
    run_id: int | None = None,
) -> dict[str, Any]:
    check_nijika_scope(who)
    act = (op or "").strip().lower()
    if act in ("correct", "confirm"):
        if not who.can_any("nijika"):
            raise PermissionError("403 只有虹夏的本人对话可以确认理解")
        meta = nijika_bridge.current_mcp_turn_meta() or {}
        rid = meta.get("run_id")
        if meta.get("lane") != "chat" or not rid or not meta.get("task_id") or run_id not in (None, rid):
            return {"ok": False, "error": "只能在当前本人对话里确认或纠正理解"}
        if not item_id:
            return {"ok": False, "error": "需要 item_id"}
        if not quotes or len(quotes) != 1 or not quotes[0].strip():
            return {"ok": False, "error": "需要 quotes=[本人这次回应这条理解的一句原话]，缺证不作确认或纠正"}
        today = daytalk.diary_date(st.brain.now_fn().astimezone(ZoneInfo(st.settings.timezone)))
        async with st.pool.acquire() as conn:
            async with conn.transaction():
                quote = await portrait_turn.bound_reply(conn, st.sealer, int(rid), int(meta["task_id"]), quotes[0])
                if quote is None:
                    return {"ok": False, "error": "只能在当前本人对话里确认或纠正理解"}
                if not quote:
                    return {"ok": False, "error": "本轮最新回应里核不到这句原话，不能当作本人确认或纠正"}
                changed = await portrait.decide(conn, st.sealer, item_id, act, quote, today, "owner:chat")
            await portrait.sync_shared(conn, st.sealer, st.nenrin, today)
        return {"ok": True, "item": item_id, "status": changed["status"]}
    async with st.pool.acquire() as conn:
        eff_run_id, _user_text, _answered_quote, _chat_ctx = await _resolve_effective_run(conn, st, run_id)
    today_d = st.brain.today_fn()
    tz = ZoneInfo(st.settings.timezone)
    if act == "read":
        async with st.pool.acquire() as conn:
            rows = await portrait.listing(conn, st.sealer, today_d)
        return {"ok": True, "items": rows, "facets": {k: v[0] for k, v in portrait.FACETS.items()}, "note": "proposed 是你的猜测，用户没确认前别当事实"}
    if act == "propose":
        async with st.pool.acquire() as conn:
            try:
                it = await portrait.propose(conn, st.sealer, facet, text, list(quotes or []), today_d, tz, eff_run_id)
            except portrait.PortraitError as exc:
                return {"ok": False, "error": str(exc)}
        return {"ok": True, "item": it["id"], "note": "记下了，还只是你的猜测；用户确认前别当事实用"}
    if act == "seen":
        if item_id is None:
            return {"ok": False, "error": "seen 操作需要提供 item_id"}
        async with st.pool.acquire() as conn:
            try:
                async with conn.transaction():
                    it = await portrait.seen(conn, st.sealer, int(item_id), list(quotes or []), today_d, tz)
            except portrait.PortraitError as exc:
                return {"ok": False, "error": str(exc)}
        return {"ok": True, "item": it["id"], "seen_at": it["seen_at"]}
    return {"ok": False, "error": "op 只能是 read、propose、seen、confirm 或 correct"}


# ---------- 5. hakoniwa_nijika_action ----------

async def nijika_action_op(
    st: Any,
    who: Principal,
    *,
    op: str,
    run_id: int | None = None,
    key: str = "",
    kind: str = "",
    title: str = "",
    action: dict[str, Any] | None = None,
    why: str = "",
    detail: str = "",
    did: str = "",
    evidence: list[dict[str, Any]] | None = None,
    options: list[ Any] | None = None,
    recommend: int | None = None,
    due: str = "",
    basis: int | None = None,
    context: str = "",
    item_id: int | None = None,
    decision: str = "",
    quote: str = "",
    until: str | None = None,
    reason: str = "",
    body: str = "",
    quotes: list[str] | None = None,
    mood: int | None = None,
    on_date: str | None = None,
    lead: str = "",
    chapters: list[dict[str, Any]] | None = None,
    overall_guess: str = "",
) -> dict[str, Any]:
    check_nijika_scope(who)
    act = (op or "").strip().lower()

    open_cnt = 0
    async with st.pool.acquire() as conn:
        eff_run_id, user_text, answered_quote, chat_ctx = await _resolve_effective_run(conn, st, run_id, allow_persona=(act in ("suggest", "inquire")))
        if act in ("suggest", "inquire"):
            open_cnt = await butler_items.decision_open_count(conn, st.brain.today_fn())

    # 2026-11-23 解绑（年轮 ref）：表单字段宽容兜底，不再因为少填内部 key 或随口写个分类名就报错打回
    eff_title = (title or "").strip()
    eff_key = (key or "").strip()
    if not eff_key and eff_title and act in ("record", "suggest", "inquire"):
        eff_key = f"{act}:{hashlib.sha1(eff_title.encode('utf-8')).hexdigest()[:10]}"
    eff_kind = (kind or "").strip()
    if act in ("record", "suggest") and eff_kind not in butler_items.KINDS:
        eff_kind = "记录" if act == "record" else "其他"

    if act == "record":
        res = await _mcp_record(
            st, key=eff_key, kind=eff_kind, title=eff_title, action=action or {}, why=why, detail=detail,
            run_id=eff_run_id, said=eff_run_id is not None, answered_quote=answered_quote,
        )
        if res.get("ok") and eff_run_id is not None:
            res["run_id"] = eff_run_id
        return res

    def _with_open_hint(res: dict[str, Any]) -> dict[str, Any]:
        if res.get("ok") and open_cnt >= WAITING_CAP_2193:
            hint = f"提示：加上这张目前共有 {open_cnt + 1} 张待拍板卡，建议酌情清理不再需要的旧卡"
            res["note"] = (str(res.get("note") or "") + "；" + hint).lstrip("；")
        return res

    if act == "suggest":
        res = await _mcp_suggest(
            st, key=eff_key, kind=eff_kind, title=eff_title, action=action or {}, why=why, detail=detail,
            did=did, evidence=evidence, options=options, recommend=recommend, due=due, basis=basis, run_id=eff_run_id,
        )
        if res.get("ok") and eff_run_id is not None:
            res["run_id"] = eff_run_id
        return _with_open_hint(res)

    if act == "inquire":
        raw_opts = [x for x in (options or []) if (isinstance(x, dict) and str(x.get("label") or "").strip()) or (not isinstance(x, dict) and str(x).strip())] if options else None
        res = await _mcp_inquire(
            st, key=eff_key, title=eff_title, why=why, options=raw_opts, context=context, detail=detail,
            did=did, evidence=evidence, recommend=recommend, due=due, basis=basis, run_id=eff_run_id,
        )
        if res.get("ok") and eff_run_id is not None:
            res["run_id"] = eff_run_id
        return _with_open_hint(res)

    if act in ("resolve_item", "withdraw_item"):
        if item_id is None:
            return {"ok": False, "error": "resolve_item 需要提供 item_id"}
        norm_dec = (decision or "").strip().lower()
        if act == "withdraw_item" or norm_dec in ("withdraw", "skip", "expire"):
            async with st.pool.acquire() as conn:
                try:
                    w_item = await butler_items.butler_withdraw_item(conn, st.sealer, int(item_id), reason, st.brain.today_fn())
                except butler_items.ItemError as exc:
                    return {"ok": False, "error": str(exc)}
            res_w: dict[str, Any] = {"ok": True, "item": w_item, "note": "已从待定列表收起（未执行任何动作，他需要时仍可在历史里一键放回）"}
            if eff_run_id is not None:
                res_w["run_id"] = eff_run_id
            return res_w
        res = await _mcp_resolve_item(
            st, item_id=int(item_id), decision=decision, quote=quote, until=until, reason=reason,
            run_id=eff_run_id, user_text=user_text, chat_ctx=chat_ctx,
        )
        if res.get("ok") and eff_run_id is not None:
            res["run_id"] = eff_run_id
        return res

    if act == "write_techo":
        env = st.brain.env()
        try:
            d = date.fromisoformat(on_date[:10]) if on_date else env.today
        except ValueError:
            return {"ok": False, "error": "on_date 写成 YYYY-MM-DD"}
        payload_techo: dict[str, Any] = {}
        if isinstance(action, dict) and action.get("chapters"):
            payload_techo = dict(action)
        elif not chapters and body.strip().startswith("{"):
            try:
                payload_techo = json.loads(body)
            except ValueError:
                payload_techo = {}
        if chapters:
            payload_techo["chapters"] = chapters
        if lead or eff_title:
            payload_techo["lead"] = lead or eff_title
        if overall_guess or (body and not body.strip().startswith("{")):
            payload_techo["overall_guess"] = overall_guess or body
        async with st.pool.acquire() as conn:
            try:
                saved = await day_techo.save_techo(
                    conn, env.sealer, st.settings, d, payload_techo,
                    now=st.brain.now_fn(), by="nijika", nenrin=getattr(st, "nenrin", None),
                )
            except day_techo.TechoError as exc:
                return {"ok": False, "error": str(exc)}
        out_t: dict[str, Any] = {
            "ok": True,
            "date": d.isoformat(),
            "chapters": len(saved.get("chapters") or []),
            "note": "已写进那一天手账，用户打开复盘就能看到每一段的还原与你的猜测，并能就地指出哪里猜对了或想歪了",
        }
        if eff_run_id is not None:
            out_t["run_id"] = eff_run_id
        return out_t

    if act == "keep_day":
        res = await _mcp_keep_day(st, body=body, quotes=list(quotes or []), mood=mood, on_date=on_date, run_id=eff_run_id)
        if res.get("ok") and eff_run_id is not None:
            res["run_id"] = eff_run_id
        return res

    return {"ok": False, "error": "op 只能是 record、suggest、inquire、resolve_item、withdraw_item、write_techo 或 keep_day"}


# ---------- 6. hakoniwa_nijika_dispatch ----------


async def nijika_dispatch_op(
    st: Any,
    who: Principal,
    *,
    op: str,
    run_id: int | None = None,
    key: str = "",
    title: str = "",
    why: str = "",
    detail: str = "",
    did: str = "",
    project: str = "",
    task: str = "",
    to: str = "",
    mode: str = "",
    coder_hand: str = "",
    done_when: str = "",
    next_fact_id: int | None = None,
    verify_spec: dict[str, Any] | None = None,
    parent_item_id: int | None = None,
    suggest_only: bool = False,
    item_id: int | None = None,
    outcome: str = "",
    summary: str = "",
    evidence: str = "",
    evidence_class: str = "",
    concern_key: str = "", lesson_key: str = "", relayed_consent_ctx: dict[str, Any] | None = None,
) -> dict[str, Any]:
    check_nijika_scope(who)
    act = (op or "").strip().lower()

    async with st.pool.acquire() as conn:
        eff_run_id, user_text, answered_quote, chat_ctx = await _resolve_effective_run(conn, st, run_id)

    if act == "lesson_outcomes":
        lk = (lesson_key or key or "").strip()
        if not lk.startswith("lesson:"):
            return {"ok": False, "error": "需要 lesson: 开头的 key（或 lesson_key）"}
        async with st.pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT id, lesson_key, item_id, project, outcome, note, created_at
                   FROM lesson_outcomes WHERE lesson_key=$1 ORDER BY created_at DESC LIMIT 20""",
                lk[:120],
            )
        return {
            "ok": True,
            "lesson_key": lk[:120],
            "outcomes": [
                {
                    "id": int(r["id"]),
                    "item_id": int(r["item_id"]) if r["item_id"] is not None else None,
                    "project": r["project"],
                    "outcome": r["outcome"],
                    "note": r["note"],
                    "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                }
                for r in rows
            ],
            "note": "同型任务核验结果回看；变好/变差用来改 lesson，不要把单次结果写成永久规则。",
        }

    if act == "intent_next":
        """返回挂念/派单的原始状态与意图快照，由虹夏自行决定下一步。"""
        ck = (concern_key or "").strip()
        if not ck and item_id is None:
            return {"ok": False, "error": "intent_next 需要 concern_key 或 item_id"}
        async with st.pool.acquire() as conn:
            item = None
            if item_id is not None:
                item = await butler_items.get(conn, st.sealer, int(item_id), st.brain.today_fn())
                if item and not ck:
                    ck = str(item.get("concern_key") or "")
            concern = None
            if ck:
                row = await conn.fetchrow("SELECT * FROM concerns WHERE key=$1", ck[:120])
                if row:
                    concern = heart._open(st.sealer, row)  # noqa: SLF001
            paused = await heart.is_concern_paused(conn, ck)
            ex = ((item or {}).get("exec") or {}) if item else {}
            state = ex.get("state") if item else ""
            snap = await intent_loop.snapshot_intent(
                conn, st.sealer, concern_key=ck, item_id=item_id, today=st.brain.today_fn(),
            )
        return {
            "ok": True,
            "concern_key": ck,
            "item_id": item_id,
            "paused": paused,
            "concern": concern,
            "item_state": state,
            "high_risk": bool(action_lifecycle.is_high_risk_effect(ex.get("effect_class"))),
            "intent": snap,
        }

    if act == "hands_status":
        env = st.brain.env()
        async with st.pool.acquire() as conn:
            hs = await hands.all_hands(conn)
            q = await quotas.digest(conn, env.today)
            used = await hands.direct_today(conn)
            wt_used = await hands.worktree_dev_today(conn)
            recent = await hands.reports(conn, env.sealer, limit=5)
            is_paused = await hands.paused(conn)
            todo = await hands.unchecked(conn)
            stalled_rows = await conn.fetch(
                """SELECT b.id, b.exec, extract(epoch FROM now() - coalesce(b.decided_at, b.created_at)) AS waited
                   FROM butler_items b
                   WHERE b.status = 'accepted' AND b.atype = 'dispatch' AND b.exec->>'state' IN ('queued', 'sent')
                     AND b.created_at > now() - interval '7 days'
                     AND (b.exec ? 'run_failure'
                          OR (coalesce(b.exec->>'mode', '') IN ('worktree_dev', 'worktree_revise')
                              AND coalesce(b.decided_at, b.created_at) < now() - interval '2 hours'))
                   ORDER BY b.id DESC LIMIT 10"""
            )
        stalled = []
        for sr in stalled_rows:
            sex = sr["exec"] if isinstance(sr["exec"], dict) else json.loads(sr["exec"] or "{}")
            fail = sex.get("run_failure") or {}
            stalled.append({"item_id": sr["id"], "mode": sex.get("mode") or "", "coder_hand": sex.get("coder_hand") or "",
                            "hours_waiting": round(float(sr["waited"]) / 3600, 1),
                            "failed": bool(fail), "timed_out": fail.get("kind") == "stalled",
                            "reason": fail.get("reason") or "派出后一直没有任何进度回报", "attempt": fail.get("attempt")})
        by_service: dict[str, list[dict[str, Any]]] = {}
        now_utc, runs = datetime.now(timezone.utc), q.get("runs") or {}
        for i in q["items"]:
            if i["status"] != "archived":
                by_service.setdefault(str(i["service"]).lower(), []).append(quota_unified.hands_quota_row(i, runs, now_utc))
        for h in hs:
            if h["quota"]:
                h["quota_now"] = by_service.get(h["quota"].lower(), [])
        return {
            "ok": True, "hands": hs, "direct_today": used, "direct_limit": hands.DIRECT_PER_DAY,
            "worktree_dev_today": wt_used, "worktree_dev_limit": hands.WORKTREE_DEV_PER_DAY,
            "recent_reports": recent, "paused": is_paused, "unchecked_reports": todo, "stalled_dispatches": stalled,
        }

    if act == "history":
        if item_id is not None:
            async with st.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT * FROM butler_items WHERE id=$1", int(item_id))
            records = [butler_items._out(row, st.sealer, st.brain.today_fn())] if row else []
            out = {"recent": records, "waiting_for_user": []}
        else:
            today_d = st.brain.today_fn()
            async with st.pool.acquire() as conn:
                rec = await butler_items.recent(conn, st.sealer, today_d, days=30, limit=80)
                pend = await butler_items.pending(conn, st.sealer, today_d)
            def _slim_hist(i: dict[str, Any]) -> dict[str, Any]:
                row = {k: i[k] for k in ("id", "key", "mode", "kind", "title", "status", "result", "created_at", "decided_at") if i.get(k)}
                if (i.get("action") or {}).get("type") == "inquire" and i["action"].get("answer"):
                    row["answer"] = i["action"]["answer"]
                if (i.get("action") or {}).get("type") == "dispatch":
                    row.update(action=i["action"], execution=i.get("exec") or {})
                return row
            out = {"waiting_for_user": [_slim_hist(i) for i in pend], "recent": [_slim_hist(i) for i in rec]}
        def matches(row: dict[str, Any]) -> bool:
            action = row.get("action") or {}
            return (not project or pm.match_project(action.get("project"), project)) and (not key or row.get("key") == key)
        groups = {name: [r for r in out.get(name, []) if matches(r)] for name in ("recent", "waiting_for_user")}
        ids = [r["id"] for group in groups.values() for r in group]
        async with st.pool.acquire() as conn:
            reports = await conn.fetch("SELECT item_id, count(*) AS n FROM hand_reports WHERE item_id=ANY($1::bigint[]) GROUP BY item_id", ids)
        counts = {r["item_id"]: r["n"] for r in reports}
        def compact(row: dict[str, Any]) -> dict[str, Any]:
            action = row.get("action") or {}
            execution = row.get("execution") or row.get("exec") or {}
            result = {k: row[k] for k in ("id", "key", "kind", "title", "status", "created_at", "decided_at") if row.get(k)}
            result["report_available"] = bool(counts.get(row["id"]))
            # 单条详情保留原始任务与验收；总览不把完整报告、补丁和错误堆栈塞进模型。
            if item_id is not None:
                result.update(action=action, execution=execution, result=row.get("result"))
            else:
                result["action"] = {k: action[k] for k in ("type", "project", "to", "mode", "next") if k in action}
                for field in ("task", "done_when"):
                    if action.get(field):
                        result["action"][field] = str(action[field])[:240]
                result["execution"] = {k: v for k, v in execution.items() if k in (
                    "state", "event_id", "deliverable_id", "verified_by", "verified_at", "reported_at", "closed_at", "last_op")}
                for field in ("error", "why_waiting", "verify_summary"):
                    if execution.get(field):
                        result["execution"][field] = str(execution[field])[:400]
            return result
        return {"ok": True, **{name: [compact(r) for r in group[:12]] for name, group in groups.items()},
                "more": {name: max(0, len(group) - 12) for name, group in groups.items()},
                "note": "最近30天记录的精简索引。用 project 缩小范围；用 item_id 读取该条完整任务与结果（不限日期）。report_available=false 时不调用 hand_report。没有新结果不要重复读同一批；需要更早记录请定向检索。"}

    if act == "precheck_report":
        if item_id is None:
            return {"ok": False, "error": "precheck_report 需要提供 item_id"}
        async with st.pool.acquire() as conn:
            why_err = await hands.precheck(conn, int(item_id), str(outcome), str(evidence or summary))
        if why_err:
            return {"ok": False, "error": why_err}
        return {"ok": True, "note": "预审结论记在那件派活上了"}

    if act == "learn":
        main_txt = (summary or detail or evidence or "").strip()
        if not main_txt:
            return {"ok": False, "error": "写点经验内容（summary 或 detail）再保存"}
        raw_k = (key or "").strip()
        eff_lkey = raw_k if raw_k.startswith("lesson:") else (
            f"lesson:{raw_k}" if raw_k else f"lesson:{hashlib.sha1(main_txt.encode('utf-8')).hexdigest()[:10]}"
        )
        body = feedback.lesson_body(summary.strip(), evidence.strip(), detail.strip(), title.strip())
        result = await _mcp_note_write(st, key=eff_lkey, body=body, share=False)
        if result.get("ok"):
            result["reusable"] = feedback.lesson_method(body) is not None
            if title and not result["reusable"]:
                result["note"] = "已存为复盘笔记。按话题复用需单行 title 和 summary（做法不超过 180 字），另附 evidence。"
        return result

    if act == "hand_report":
        if item_id is None:
            return {"ok": False, "error": "hand_report 需要提供 item_id"}
        async with st.pool.acquire() as conn:
            rs = await hands.reports(conn, st.sealer, item_id=int(item_id), limit=3, full=True)
            if not rs:
                return {"ok": False, "error": f"派活 #{item_id} 还没有交回报告"}
            release = await conn.fetchrow("SELECT id,state,head_sha,deployed_sha FROM dev_deliverables WHERE item_id=$1 ORDER BY id DESC LIMIT 1", int(item_id))
        deployment = dict(release) if release else None
        if deployment is not None:
            try:
                revision = (Path(__file__).resolve().parents[1] / ".deployed-revision").read_text().strip()
            except OSError:
                revision = None
            deployment.update(current_revision=revision, observed_at=datetime.now().astimezone().isoformat())
        return {"ok": True, "reports": rs, "deployment": deployment}
    if act == "verify_dispatch":
        if item_id is None:
            return {"ok": False, "error": "verify_dispatch 需要提供 item_id"}
        norm_outcome = {"pass": "done", "passed": "done", "fail": "failed"}.get((outcome or "").strip().lower(), outcome)
        try:
            async with st.pool.acquire() as conn:
                it = await butler_items.butler_verify_dispatch(
                    conn, st.brain.env(), int(item_id), str(norm_outcome), str(summary), str(evidence),
                    evidence_class=(str(evidence_class).strip() or None),
                    model_origin=None if who.kind == "owner" else (nijika_bridge.current_mcp_turn_meta() or {}),
                )
        except butler_items.ItemError as exc:
            return {"ok": False, "error": str(exc)}
        return {
            "ok": True, "state": it["exec"].get("state"), "verify_phase": it["exec"].get("verify_phase"),
            "evidence_class": (it.get("action") or {}).get("verification", {}).get("evidence_class"),
        }

    if act == "deliverables":
        async with st.pool.acquire() as conn:
            out = await t3_dispatch.list_deliverables(conn, project=project or None, limit=20)
        return {"ok": True, **out}

    if act in ("merge", "revise", "revert", "discard", "review"):
        if item_id is None:
            return {"ok": False, "error": f"{act} 需要提供 deliverable 的 item_id"}
        try:
            async with st.pool.acquire() as conn:
                res_item = await t3_dispatch.dispatch_deliverable_action(
                    conn, action=act, item_id=int(item_id), actor=who.actor, loop_client=st.loop, sealer=st.sealer,
                    summary=summary, task=task, detail=detail, to=to, outcome=outcome, verify_spec=verify_spec,
                    trusted_coordinator=can_nijika(who),
                )
            return {"ok": True, "item": res_item}
        except (t3_dispatch.DeliverableError, t3_dispatch.DeliverableConflictError, t3_dispatch.DeliverableNotFoundError) as exc:
            return {"ok": False, "error": str(exc)}

    if act == "dispatch":
        ck = (concern_key or "").strip()[:120]
        async with st.pool.acquire() as conn:
            if parent_item_id is not None:
                parent = await conn.fetchrow("SELECT concern_key FROM butler_items WHERE id=$1", int(parent_item_id))
                if not parent:
                    return {"ok": False, "error": f"父事项 #{parent_item_id} 不存在"}
                if await heart.is_concern_paused(conn, parent["concern_key"]):
                    return {"ok": False, "error": "父事项关联的目标或挂念已暂停，不续派"}
                ck = ck or parent["concern_key"]
            if await heart.is_concern_paused(conn, ck):
                return {"ok": False, "error": "目标或挂念已暂停，不续派"}
            t3_conflicts = await t3_dispatch.find_conflicting_t3_threads(conn, project=project)

        eff_to = (to or "").strip().lower()
        retired = hands.wsl_retired_reason(eff_to or "t3-wsl")
        if not eff_to or retired:
            return {"ok": False, "error": retired or hands.wsl_retired_reason("t3-wsl")}
        eff_mode = (mode or "").strip().lower()
        if not eff_mode:
            return {
                "ok": False,
                "error": "派活要写 mode。Colab 与煤炉仍走本工具；开发、巡检和排障请用 hakoniwa_nijika_t3（environment=kettu-studio）。",
            }
        eff_coder = t3_dispatch.normalize_coder_hand(coder_hand) or (t3_dispatch.DEFAULT_CODER_HAND if eff_mode == "worktree_dev" else "")
        canon_proj = t3_dispatch.canonical_project(project)

        dispatch_action: dict[str, Any] = {
            "type": "dispatch",
            "project": project.strip() or canon_proj,
            "task": task,
            "to": eff_to,
            "mode": eff_mode,
        }
        if eff_coder:
            dispatch_action["coder_hand"] = eff_coder
        if done_when:
            dispatch_action["done_when"] = done_when
        if next_fact_id is not None:
            dispatch_action["next"] = int(next_fact_id)
        if verify_spec is not None:
            dispatch_action["verify_spec"] = verify_spec
        if ck:
            dispatch_action["concern_key"] = ck
        lk = (lesson_key or "").strip()
        if lk.startswith("lesson:"):
            dispatch_action["lesson_key"] = lk[:120]

        clean_key = key.strip() or f"dispatch:{hashlib.sha1(f'{canon_proj}:{eff_to}:{eff_mode}:{task}'.encode()).hexdigest()[:12]}"
        clean_title = title.strip() or f"交给 T3 处理：{task.strip()[:40]}"

        use_suggest, has_owner_chat = bool(suggest_only), (eff_run_id is not None or relayed_consent_ctx is not None)
        try:
            parsed = actions.parse(dispatch_action)
        except (actions.ActionError, domains.Invalid) as exc:
            return {"ok": False, "error": str(exc)}
        if parsed.get("mode") in hands.ISOLATED_DEV_MODES and not str(parsed.get("done_when") or "").strip():
            return {"ok": False, "error": "独立副本写代码派活必须写清 done_when（怎么算做完），供异构复查核对"}
        if not use_suggest and actions.direct_allowed(parsed, said=has_owner_chat) is not None:
            use_suggest = True
        elif not use_suggest and eff_to and eff_mode:
            async with st.pool.acquire() as conn:
                _, m_cfg, _ = await hands.mode_of(conn, eff_to, eff_mode)
            use_suggest = bool(m_cfg is not None and m_cfg.get("level") == "ask")

        if use_suggest:
            res = await _mcp_suggest(
                st, key=clean_key, kind="派活", title=clean_title,
                action=dispatch_action, why=why or "此派单需要你点头后再发出",
                detail=detail, did=did or "已核对目标仓库与 T3 状态", run_id=eff_run_id,
            )
        else:
            res = await _mcp_record(
                st, key=clean_key, kind="派活", title=clean_title,
                action=dispatch_action, why=why, detail=detail,
                run_id=eff_run_id, said=has_owner_chat, answered_quote=answered_quote,
            )

        if res.get("ok") and res.get("item") is not None and ck:
            async with st.pool.acquire() as conn:
                await conn.execute("UPDATE butler_items SET concern_key=$2 WHERE id=$1", int(res["item"]), ck)
            res["concern_key"] = ck
        if res.get("ok") and parent_item_id is not None and res.get("item") is not None:
            async with st.pool.acquire() as conn:
                await conn.execute("UPDATE butler_items SET parent_item_id=$2 WHERE id=$1", int(res["item"]), int(parent_item_id))
            res["parent_item_id"] = int(parent_item_id)
        if t3_conflicts:
            res["active_t3_hint"] = [
                f"{c.get('host') or 'T3'} 上正开着「{c.get('title') or c.get('thread_id')}」（分支 {c.get('branch') or '-'}）"
                for c in t3_conflicts[:3]
            ]
        if res.get("ok") and res.get("item") is not None and relayed_consent_ctx is not None:
            async with st.pool.acquire() as conn:
                await conn.execute("UPDATE butler_items SET exec = COALESCE(exec, '{}'::jsonb) || jsonb_build_object('relayed_consent_id', $2::text) WHERE id=$1", int(res["item"]), str(relayed_consent_ctx["consent_id"]))
                await relayed_consent.record_use(conn, st.sealer, consent_public_id=str(relayed_consent_ctx["consent_id"]), action_kind="dispatch", target_ref=f"item:{res['item']}", matter=clean_title, run_id=eff_run_id, actor=who.actor, outcome="started", detail=f"{eff_to}/{eff_mode}")
            res["relayed_consent"] = {"consent_id": relayed_consent_ctx["consent_id"], "relayer": relayed_consent_ctx["relayer"], "source_message_id": relayed_consent_ctx["source_message_id"]}
        if res.get("ok") and eff_run_id is not None:
            res["run_id"] = eff_run_id
        return res

    return {"ok": False, "error": "op 只能是 hands_status、history、dispatch、deliverables、merge、revise、revert、discard、hand_report、precheck_report、verify_dispatch、learn、lesson_outcomes、intent_next"}


# ---------- 7. hakoniwa_nijika_brief ----------

async def nijika_brief_op(
    st: Any,
    who: Principal,
    *,
    op: str,
    kind: str = "morning",
    title: str = "",
    body: str = "",
    on_date: str | None = None,
    waiting: list[dict[str, Any]] | None = None,
    merge: bool = True,
    project: str = "",
    stage_summary: str = "",
    recent_progress: list[str] | None = None,
    pending_decisions: list[str] | None = None,
    evidence: list[dict[str, Any]] | None = None,
    slug: str = "",
    making_kind: str = "自由时间制物",
    run_id: int | None = None,
) -> dict[str, Any]:
    check_nijika_scope(who)
    act = (op or "").strip().lower()

    if act == "pm_pack":
        async with st.pool.acquire() as conn:
            return {"ok": True, **await pm.pack(conn, st.brain.env(), st.brain.now_fn(), project or None)}

    if act == "write_project_digest":
        env = st.brain.env()
        proj_clean = (project or "").strip()
        known = {p["name"]: p for p in pm.real_projects(await env.nenrin.projects())}
        resolved = pm.resolve_known_project(known, proj_clean)
        if resolved is None:
            return {"ok": False, "error": f"年轮里没有这个没归档的项目「{proj_clean}」"}
        progress, pending_l = pm.clean_lines(recent_progress), pm.clean_lines(pending_decisions)
        found: list[str] = []
        if not (stage_summary or "").strip():
            found.append("stage_summary 不能为空")
        ev = pm.clean_evidence(evidence)
        if ev is None:
            found.append("evidence 要是 [{label, text}]")
        if found:
            return {"ok": False, "error": "；".join(found)}
        nexts, verified = await pm.project_material(env.nenrin, resolved, env.today)
        decisions = await pm.project_decisions(env.nenrin, resolved, env.today)
        async with st.pool.acquire() as conn:
            await pm.write_digest(conn, resolved, known[resolved]["status"], stage_summary.strip(), progress, pending_l, ev or [], pm.source_hash(nexts, verified, decisions), private=bool(known[resolved].get("private")))
        return {"ok": True, "project": resolved, "note": "状态写好了，项目页直接读它"}

    if act == "deliver_making":
        try:
            return await butler_http.nijika_making_op(
                who,
                slug=slug,
                title=title,
                body=body,
                on_date=on_date,
                kind=making_kind or "自由时间制物",
            )
        except (ValueError, PermissionError) as exc:
            return {"ok": False, "error": str(exc)}

    if act == "write_brief":
        db_kind = BRIEF_KIND_ALIASES.get((kind or "morning").strip(), (kind or "").strip())
        if not db_kind:
            return {"ok": False, "error": "未知简报类型 kind"}
        clean_title = (title or "").strip()[:120]
        clean_body = (body or "").strip()[:24000]
        if not clean_title:
            return {"ok": False, "error": "title 不能为空"}
        if not clean_body:
            return {"ok": False, "error": "body 不能为空"}
        try:
            target_d = date.fromisoformat(on_date[:10]) if on_date else st.brain.today_fn()
        except ValueError:
            return {"ok": False, "error": "on_date 必须是 YYYY-MM-DD"}

        async with st.pool.acquire() as conn:
            turn_meta = nijika_bridge.current_mcp_turn_meta() or {}
            if run_id is not None and int(run_id) <= 0:
                eff_run_id = None
            elif run_id is None and str(turn_meta.get("lane") or "").strip().lower() == "bg":
                meta_rid = turn_meta.get("run_id")
                eff_run_id = int(meta_rid) if meta_rid is not None and int(meta_rid) > 0 else None
            else:
                meta_rid = turn_meta.get("run_id")
                eff_explicit = run_id if run_id is not None else meta_rid
                eff_run_id = int(eff_explicit) if eff_explicit is not None else await nijika_bridge.get_busy_run_id(conn)

        validated_waiting: list[dict[str, Any]] | None = None
        if waiting is not None:
            if not isinstance(waiting, list):
                return {"ok": False, "error": "items 要是列表"}
            cleaned_w: list[dict[str, Any]] = []
            seen_ids: set[int] = set()
            today_d = st.brain.today_fn()
            async with st.pool.acquire() as conn:
                await overview.auto_complete_hands_on(conn, st.sealer)
                for idx, raw in enumerate(waiting[:5], 1):
                    if not isinstance(raw, dict):
                        return {"ok": False, "error": f"第 {idx} 条格式不对"}
                    raw_id = raw.get("item_id")
                    if isinstance(raw_id, bool) or not str(raw_id or "").isdigit():
                        return {"ok": False, "error": f"第 {idx} 条要带整数 item_id"}
                    iid = int(raw_id)
                    if iid in seen_ids:
                        continue
                    seen_ids.add(iid)
                    w_title = str(raw.get("title") or "").strip()[:80]
                    w_did = str(raw.get("did") or "").strip()[:120]
                    w_ask = str(raw.get("ask") or "").strip()[:80]
                    w_kind = str(raw.get("kind") or "").strip()
                    if w_kind not in _WAITING_KINDS:
                        w_kind = "其他"
                    if not w_title or not w_ask:
                        return {"ok": False, "error": f"第 {idx} 条缺少 title 或 ask"}
                    it = await butler_items.get(conn, st.sealer, iid, today_d)
                    if it and it["status"] == "done" and (await conn.fetchval("SELECT decided_by FROM butler_items WHERE id=$1", iid)) == "auto:recovered":
                        continue
                    if not it or it["mode"] != "suggested" or it["status"] != "open":
                        return {"ok": False, "error": f"事项 #{iid} 不存在或已不在等用户定"}
                    cleaned_w.append({"item_id": iid, "title": w_title, "did": w_did, "ask": w_ask, "kind": w_kind})
            validated_waiting = cleaned_w

        merged_flag = False
        async with st.pool.acquire() as conn, conn.transaction():
            existing = await conn.fetchrow(
                "SELECT id, title, body, waiting, seen_at FROM briefs WHERE kind = $1 AND on_date = $2 FOR UPDATE",
                db_kind,
                target_d,
            )
            # 若当日曾单独落过「晨间带回」或 nijika-home brought 事件，在写「早报」时一并合并吸收，杜绝双早报
            legacy_bring = None
            brought_event = None
            if db_kind == "早报":
                legacy_bring = await conn.fetchrow(
                    "SELECT id, title, body FROM briefs WHERE kind LIKE '晨间带回%' AND on_date = $1 ORDER BY id ASC LIMIT 1 FOR UPDATE",
                    target_d,
                )
                brought_event = await conn.fetchrow(
                    """SELECT id, payload FROM events
                       WHERE source = 'nijika-home' AND kind = 'brought'
                         AND (external_id = $1 OR routed_to = $1)
                       ORDER BY id DESC LIMIT 1 FOR UPDATE""",
                    f"brought:{target_d.isoformat()}",
                )

            final_title = clean_title
            final_body = clean_body
            if db_kind == "早报" and merge:
                parts: list[str] = []
                if existing is not None:
                    ex_body = st.sealer.open(existing["body"]).strip()
                    if ex_body:
                        parts.append(ex_body)
                if legacy_bring is not None:
                    lb_body = st.sealer.open(legacy_bring["body"]).strip()
                    if lb_body and all(lb_body not in p for p in parts):
                        parts.append(lb_body)
                    await conn.execute("DELETE FROM briefs WHERE id = $1", legacy_bring["id"])
                    merged_flag = True
                if brought_event is not None and brought_event["payload"]:
                    try:
                        ev_p = json.loads(st.sealer.open(brought_event["payload"]) or "{}")
                    except json.JSONDecodeError:
                        ev_p = {}
                    ev_txt = str(ev_p.get("text") or "").strip()
                    if ev_txt and all(ev_txt not in p for p in parts):
                        parts.append(ev_txt)
                        merged_flag = True
                    await conn.execute(
                        "UPDATE events SET status = 'ignored', note = '已并入晨间早报', urgency = 'quiet' WHERE id = $1",
                        brought_event["id"],
                    )
                if parts:
                    combined_prev = "\n\n---\n\n".join(parts)
                    if clean_body in combined_prev:
                        final_body = combined_prev
                    elif combined_prev in clean_body:
                        final_body = clean_body
                    else:
                        final_body = (combined_prev + "\n\n---\n\n" + clean_body)[:24000]
                        merged_flag = True

            prev_body_txt = st.sealer.open(existing["body"]).strip() if (existing is not None and existing["body"]) else ""
            next_seen_at = existing["seen_at"] if (existing is not None and prev_body_txt == final_body) else None
            brief_id = await conn.fetchval(
                """INSERT INTO briefs(kind, on_date, title, body, run_id, waiting, seen_at)
                   VALUES ($1, $2, $3, $4, $5, coalesce($6::jsonb, '[]'::jsonb), $7)
                   ON CONFLICT (kind, on_date) DO UPDATE
                   SET title = EXCLUDED.title,
                       body = EXCLUDED.body,
                       run_id = coalesce(EXCLUDED.run_id, briefs.run_id),
                       waiting = CASE WHEN $6::jsonb IS NOT NULL THEN $6::jsonb ELSE briefs.waiting END,
                       seen_at = EXCLUDED.seen_at,
                       created_at = now()
                   RETURNING id""",
                db_kind,
                target_d,
                st.sealer.seal(final_title),
                st.sealer.seal(final_body),
                eff_run_id,
                validated_waiting,
                next_seen_at,
            )

        return {
            "ok": True,
            "brief": int(brief_id),
            "kind": db_kind,
            "on_date": target_d.isoformat(),
            "merged": merged_flag,
        }

    return {"ok": False, "error": "op 只能是 pm_pack、write_brief、write_project_digest 或 deliver_making"}


# ---------- 8. hakoniwa_nijika_music（已迁至 music_mcp，经 music_runtime_adapter 薄委托） ----------

_resolve_music_owner = music_runtime_adapter.resolve_music_owner


async def _portrait_block_for_music(conn: asyncpg.Connection, sealer: Sealer, now_dt: datetime) -> str:
    return await portrait.block(conn, sealer, daytalk.diary_date(now_dt))


music_runtime_adapter.set_core_hooks(portrait_block_fn=_portrait_block_for_music)


async def nijika_music_op(
    st: Any,
    who: Principal,
    *,
    op: str,
    limit: int = 20,
    days: int = 30,
    direction: str = "",
    song_id: str = "",
    lyrics: Any = "",
    note: str = "",
    position: str = "next",
    source: str = "",
    q: str = "",
    ref: str = "",
    title: str = "",
    artist: str = "",
    album: str = "",
    cover_of: str = "",
    why: str = "",
    duration: float | None = None,
    confirmed: bool = False,
    action: str = "",
    seconds: float = 0,
    volume: float = 0.5,
    kind: str = "",
    variant: str = "",
    subject: str = "",
    style: str = "",
    cast: dict[str, list[str] | None] | list[str] | None = None,
    count: str | None = None,
    favorites: list[str] | None = None,
    style_pool: list[str] | None = None,
    moment: bool | None = None,
    auto_favorites: bool | None = None,
    album_reuse: bool | None = None,
    segments: dict[str, Any] | None = None,
    refs: Any = None,
    auto_all: bool | None = None,
    image_id: int | None = None,
) -> dict[str, Any]:
    """向后兼容薄委托：全部音乐编排已迁入 `music_mcp.py`，统一经 `music_runtime_adapter` 双模调用。"""
    return await music_runtime_adapter.call_music_mcp_op(
        st, who, op=op, limit=limit, days=days, direction=direction, song_id=song_id, lyrics=lyrics, note=note,
        position=position, source=source, q=q, ref=ref, title=title, artist=artist, album=album,
        cover_of=cover_of, why=why, duration=duration, confirmed=confirmed, action=action,
        seconds=seconds, volume=volume, kind=kind, variant=variant, subject=subject, style=style,
        cast=cast, count=count, favorites=favorites, style_pool=style_pool, moment=moment,
        auto_favorites=auto_favorites, album_reuse=album_reuse, segments=segments, refs=refs,
        auto_all=auto_all, image_id=image_id,
    )


# ---------- 9. hakoniwa_nijika_cinema（已迁至 cinema_mcp，经 cinema_runtime_adapter 薄委托） ----------

_slim_emby_detail = cinema_runtime_adapter.slim_emby_detail


async def _handle_cinema_routine_op(
    st: Any,
    *,
    owner: str,
    name: str,
    enabled: str | bool | None = None,
    times: str = "",
    weekdays: str = "",
    routine_id: int | None = None,
    action_json: str = "",
    limit: int = 0,
) -> dict[str, Any]:
    """影音例行管理（核心 routines 表主权，经 cinema_runtime_adapter 供进程内与独立服务双模复用）。"""
    rid = None
    if routine_id not in (None, "", 0, "0"):
        try:
            rid = int(routine_id)
        except (TypeError, ValueError):
            return {"ok": False, "error": "routine_id 要是数字"}
    if rid and enabled not in (None, ""):
        on = str(enabled).strip().lower() in ("1", "true", "yes", "on", "开", "开启")
        async with st.pool.acquire() as conn:
            row = await routines.update(conn, st.sealer, rid, enabled=on)
        if not row:
            return {"ok": False, "error": "没有这条例行"}
        return {"ok": True, "routine": row, "changed": True, "hint": "已开关；到点会按 action 执行。"}
    if rid:
        async with st.pool.acquire() as conn:
            raw = await conn.fetchrow("SELECT * FROM routines WHERE id=$1", rid)
        if not raw:
            return {"ok": False, "error": "没有这条例行"}
        if not routines._action_of(raw):  # noqa: SLF001
            return {"ok": False, "error": "这条例行没有影音动作（普通例行到点交给对话，不走 run）"}
        try:
            result = await routines.run_media(st, raw)
        except routines.RoutineError as exc:
            return {"ok": False, "error": str(exc)}
        return {
            "ok": bool(result.get("ok", True)),
            "routine_id": rid,
            "result": result,
            "summary": result.get("summary") or media_routines.summarize(result),
            "hint": "已执行一拍；定时仍按 times 走。",
        }
    action_raw = (action_json or "").strip()
    times_raw = (times or "").strip()
    if action_raw or times_raw:
        if not name:
            return {"ok": False, "error": "创建例行需要 title"}
        if not times_raw:
            return {"ok": False, "error": "创建例行需要 times（如 09:00 或 09:00,21:00）"}
        if not action_raw:
            return {"ok": False, "error": "影音例行需要 action_json，例如 {\"op\":\"popular_report\"}"}
        try:
            action_obj = json.loads(action_raw)
        except ValueError:
            return {"ok": False, "error": "action_json 要是 JSON 对象"}
        times_list = [t.strip() for t in times_raw.replace("，", ",").split(",") if t.strip()]
        weekdays_list: list[Any] = []
        if (weekdays or "").strip():
            weekdays_list = [w.strip() for w in str(weekdays).replace("，", ",").split(",") if w.strip()]
        try:
            async with st.pool.acquire() as conn:
                row = await routines.create(
                    conn, st.sealer, title=name,
                    prompt=f"影音例行：{(action_obj or {}).get('op') or ''}",
                    times=times_list, weekdays=weekdays_list or None,
                    created_by=owner, action=action_obj,
                )
        except (routines.RoutineError, media_routines.MediaRoutineError) as exc:
            return {"ok": False, "error": str(exc)}
        return {
            "ok": True, "routine": row, "hint":
            "已记下。到点会先执行 action（popular/subscribe/fetch/watchlist/music_ingest），再让你口述回执。",
        }
    async with st.pool.acquire() as conn:
        all_rows = await routines.listing(conn, st.sealer)
    media_rows = [r for r in all_rows if r.get("action")]
    return {
        "ok": True,
        "routines": media_rows[: max(1, min(int(limit or 20), 40))],
        "count": len(media_rows),
        "hint": "创建：title+times+action_json；开关：routine_id+enabled；立刻跑：只传 routine_id。",
    }


cinema_runtime_adapter.set_core_hooks(
    busy_run_id_fn=nijika_bridge.get_busy_run_id,
    routine_handler=_handle_cinema_routine_op,
)


async def nijika_cinema_op(
    st: Any,
    who: Principal,
    *,
    op: str,
    title: str = "",
    pick: int = 1,
    limit: int = 0,
    q: str = "",
    season: int | None = None,
    tmdb_id: int | None = None,
    enabled: str | bool | None = None,
    movie: str | bool | None = None,
    tv: str | bool | None = None,
    anime: str | bool | None = None,
    times: str = "",
    weekdays: str = "",
    routine_id: int | None = None,
    action_json: str = "",
    view: str = "",
    item_id: str = "",
    action: str = "",
    sort: str = "",
    watched: str = "",
    genre: str = "",
    year: str = "",
    kind: str = "",
    offset: int = 0,
    mood: str = "",
    max_minutes: int = 0,
    staging_root: str = "",
    library_folder: str = "",
    episode: int | None = None,
) -> dict[str, Any]:
    """向后兼容薄委托：全部影音编排已迁入 `cinema_mcp.py`，统一经 `cinema_runtime_adapter` 双模调用。"""
    return await cinema_runtime_adapter.call_cinema_mcp_op(
        st,
        who,
        op=op,
        title=title,
        pick=pick,
        limit=limit,
        q=q,
        season=season,
        tmdb_id=tmdb_id,
        enabled=enabled,
        movie=movie,
        tv=tv,
        anime=anime,
        times=times,
        weekdays=weekdays,
        routine_id=routine_id,
        action_json=action_json,
        view=view,
        item_id=item_id,
        action=action,
        sort=sort,
        watched=watched,
        genre=genre,
        year=year,
        kind=kind,
        offset=offset,
        mood=mood,
        max_minutes=max_minutes,
        staging_root=staging_root,
        library_folder=library_folder,
        episode=episode,
    )


# ---------- 10. hakoniwa_nijika_space（看图 / 放映厅操纵，对齐 music） ----------

async def nijika_space_op(
    st: Any,
    who: Principal,
    *,
    op: str,
    surface: str = "",
    action: str = "",
    item_id: str = "",
    index: int = -1,
    columns: int = 0,
    source: str = "",
    seconds: float = 0,
) -> dict[str, Any]:
    """虹夏操纵看图 / 放映厅。op=state 读心跳快照；op=control 下指令（须页面开着且开了「让她动手」）。"""
    check_nijika_scope(who)
    act = (op or "").strip().lower()
    async with st.pool.acquire() as conn:
        session_owner = "owner" if who.kind == "owner" else None

        if act == "state":
            out: dict[str, Any] = {"ok": True, "gallery": None, "cinema": None}
            for surf in space_control.SURFACES:
                if surface and space_control.check_surface(surface) != surf:
                    continue
                live = await space_control.live_state(conn, surf, owner=session_owner)
                if live:
                    live["updated_at"] = live["updated_at"].isoformat() if live.get("updated_at") else None
                out[surf] = live
            return out

        if act != "control":
            return {"ok": False, "error": "op 只能是 state 或 control"}
        try:
            surf = space_control.check_surface(surface)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        args: dict[str, Any] = {}
        if action in ("open", "play"):
            if item_id.strip():
                args["item_id"] = item_id.strip()[:120]
            elif index >= 0:
                args["index"] = int(index)
        elif action == "columns":
            args["columns"] = max(2, min(int(columns or 0), 8))
        elif action == "source":
            args["source"] = (source or "").strip().lower()
        elif action == "seek":
            args["seconds"] = max(0.0, min(float(seconds or 0), 86400.0))
        try:
            pushed = await space_control.push(conn, surf, action, args, owner=session_owner)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, **pushed}


# ---------- 11. hakoniwa_nijika_insight ----------

async def nijika_insight_op(
    st: Any,
    who: Principal,
    *,
    op: str,
    model_id: str | None = None,
    query: str = "",
    limit: int = 10,
    facet: str = "",
    text: str = "",
    quotes: list[dict[str, Any]] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    check_nijika_scope(who)
    act = (op or "").strip().lower()
    today_d = st.brain.today_fn()

    if act == "read":
        if query.strip():
            out = await insight.recall(st.settings, query.strip(), limit=limit, pool=st.pool, sealer=st.sealer)
            return {"ok": True, **out} if "ok" not in out else out
        ask_fn = None
        if model_id and insight.uses_native(st.settings):
            cfg = await st.brain.config()
            if cfg.ready:
                async def _ask_native(purpose: str, sys_p: str, usr_p: str) -> str:
                    use_deep = purpose != "native_memory.year_summary"
                    llm_cli = LLM(cfg, transport=getattr(st, "llm_transport", None), purpose=purpose, timeout=90.0)
                    try:
                        rep = await llm_cli.chat(cfg.model(deep=use_deep), sys_p, [{"role": "user", "content": usr_p}], [])
                        return rep.text or ""
                    finally:
                        await llm_cli.aclose()
                ask_fn = _ask_native
        out = await insight.models(
            st.settings,
            model_id=model_id or None,
            pool=st.pool,
            sealer=st.sealer,
            nenrin=getattr(st, "nenrin", None),
            ask=ask_fn,
            today_d=today_d,
        )
        return {"ok": True, **out} if "ok" not in out else out

    if act == "propose":
        # 方式 A：Hermes 读完洞察后直接携带跨日期依据提交候选（零额外网关调用，严格走 portrait.propose_from_history 门禁）
        if facet.strip() and text.strip():
            async with st.pool.acquire() as conn:
                try:
                    item = await portrait.propose_from_history(
                        conn,
                        st.sealer,
                        facet.strip(),
                        text.strip(),
                        list(quotes or []),
                        today_d,
                    )
                except portrait.PortraitError as exc:
                    return {"ok": False, "error": str(exc)}
            return {"ok": True, "item": item["id"], "facet": item["facet"], "status": item["status"]}

        # 方式 B：触发 insight.propose 批量从 Hindsight 常驻洞察提炼候选
        cfg = await st.brain.config()
        if not cfg.ready:
            return {"ok": False, "error": "直接提议请传 facet + text + quotes；批量提炼需要先配置模型网关"}

        async def _ask_llm(sys_p: str, usr_p: str) -> tuple[str, int, int]:
            llm = LLM(cfg, transport=getattr(st, "llm_transport", None), purpose="insight.propose")
            try:
                rep = await llm.chat(cfg.model(False), sys_p, [{"role": "user", "content": usr_p}], [])
                return rep.text, rep.tokens_in, rep.tokens_out
            finally:
                await llm.aclose()

        return await insight.propose(
            st.pool,
            st.sealer,
            st.settings,
            _ask_llm,
            today_d,
            limit=max(1, min(int(limit or 3), 5)),
            force=bool(force),
        )

    return {"ok": False, "error": "op 只能是 read 或 propose"}


# ---------- 10. hakoniwa_note_to_nijika (ref 外部 Agent 留话收口) ----------

async def note_to_nijika_op(
    st: Any, who: Principal, *, sender: str, project: str = "", content: str,
    priority: str = "normal", relay_to_user: bool = False,
    consent_id: str = "", relayed_consent_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not who.can_any("nijika", "write"):   # 只往虹夏收件箱塞一条留言，不读任何内容：write 照旧可用
        raise PermissionError("403 需要 nijika 或 write 作用域")
    clean_sender = (sender or "").strip()[:80]
    clean_project = (project or "").strip()[:80]
    clean_content = (content or "").strip()[:8000]
    if not clean_sender:
        raise ValueError("sender 不能为空")
    if not clean_content:
        raise ValueError("content 不能为空")
    prio = (priority or "normal").strip().lower()
    if prio not in nijika_bridge.PRIORITIES:
        prio = "normal"

    header = f"【Agent 留话 · 来自 {clean_sender}" + (f" · 项目 {clean_project}" if clean_project else "") + "】"
    prompt = f"{header}\n{clean_content}"
    context: dict[str, Any] = {"sender": clean_sender, "project": clean_project, "priority": prio, "actor": who.actor, "_caller_scopes": sorted(who.scopes)}
    if auth_gate.is_trusted_local_key(who, getattr(getattr(st, "settings", None), "trusted_local_key_ids", ())):
        context.update(trusted_local_handoff=True, trusted_local_key_id=int(who.key_id))
    if relay_to_user:
        context["tell"] = True
        prompt += "\n\n（这一轮你的回复会原样写进和他的对话里给他看，不是回给留话的 agent。直接对他说；这次不值得跟他说，就只回「（不打扰）」。）"
    async with st.pool.acquire() as conn, conn.transaction():
        rc_obj = await relayed_consent.resolve_for_enqueue(conn, st.sealer, getattr(st, "settings", None), who, consent_id=consent_id, relayed_consent=relayed_consent_data, default_matter=clean_content[:400]) if (consent_id or relayed_consent_data is not None) else None
        if rc_obj is not None:
            context.update(relayed_consent.enqueue_context_fields(rc_obj))
            prompt = relayed_consent.format_prompt_banner(rc_obj) + prompt
        online = await nijika_bridge.bridge_is_online(conn)
        task_id = await nijika_bridge.enqueue_task(conn, st.sealer, task_kind="agent_note", prompt=prompt, sender=clean_sender, priority=prio, job="agent_note", context=context, persist_history=True, caller=who)
        if rc_obj is not None:
            await relayed_consent.bind_origin_refs(conn, consent_public_id=rc_obj["consent_id"], task_id=task_id)
            await relayed_consent.record_use(conn, st.sealer, consent_public_id=rc_obj["consent_id"], action_kind="turn_authorized", target_ref=f"inbox:{task_id}", matter=rc_obj.get("matter") or clean_content[:200], task_id=task_id, actor=who.actor, outcome="started")
    nijika_bridge.notify_inbox_wakeup()
    return {"ok": True, "task_id": task_id, "bridge_online": online, "priority": prio, "relay_to_user": bool(relay_to_user), **({"consent_id": rc_obj["consent_id"]} if rc_obj is not None else {})}


# ---------- 11-13. 活态书桌 / 心愿雷达 / 视觉演出卡带 ----------


async def nijika_desk_op(st: Any, who: Principal, **kwargs: Any) -> dict[str, Any]:
    from . import living_desk
    return await living_desk.nijika_desk_op(st, who, **kwargs)


async def nijika_wish_op(st: Any, who: Principal, **kwargs: Any) -> dict[str, Any]:
    from . import living_desk
    return await living_desk.nijika_wish_op(st, who, **kwargs)


async def nijika_stage_op(st: Any, who: Principal, **kwargs: Any) -> dict[str, Any]:
    from . import living_desk
    return await living_desk.nijika_stage_op(st, who, **kwargs)


async def nijika_sanctuary_op(st: Any, who: Principal, **kwargs: Any) -> dict[str, Any]:
    check_nijika_scope(who)
    op = kwargs.pop("op", "list")
    try:
        async with st.pool.acquire() as conn:
            origin = await nijika_bridge.active_turn_context(conn, st.sealer, who=who, trusted_local_key_ids=getattr(getattr(st, "settings", None), "trusted_local_key_ids", None))
            if origin.get("_invalid_turn") or origin.get("trusted_input") is False or origin.get("scope") == "work":
                raise PermissionError("当前回合无自留地权限")
            if (scopes := origin.get("caller_scopes")) is not None:
                check_nijika_scope(Principal(who.kind, who.name, auth_gate.effective_bridge_scopes(who.scopes, scopes, trusted_local_handoff=origin.get("trusted_local_handoff") is True), who.via))
            return await sanctuary.handle_mcp_sanctuary_op(conn, st.sealer, op=op, **kwargs)
    except (sanctuary.SanctuaryError, sanctuary.SanctuaryNotFoundError, sanctuary.SanctuaryQuotaError) as exc:
        raise ValueError(str(exc)) from exc


async def nijika_subconscious_op(
    st: Any, who: Principal, *, task: str, project: str = "", workspace: str = "", chatgpt: bool = False, browser_profile: str = "",
) -> dict[str, Any]:
    """Talker → Reasoner 异步潜意识查办：说话层秒接话，耗时查账/搜信/看日程/放歌/记账/派活交给后台副车道异步办妥并回原对话追发第二条短消息。"""
    check_nijika_scope(who)
    clean_task, clean_project = (task or "").strip()[:6000], (project or "").strip()[:80]
    clean_profile = chatgpt_browser.clean_profile_name(browser_profile) if browser_profile else ""
    if not clean_task: raise ValueError("task 不能为空：写清楚要让后台潜意识查什么或办什么")

    turn_meta = nijika_bridge.current_mcp_turn_meta() or {}
    lane = str(turn_meta.get("lane") or "").strip().lower()
    if lane == "subconscious":
        return {"ok": False, "error": "你现在已经在后台潜意识车道了，请直接调用具体工具（如 hakoniwa_list / mail_search / hakoniwa_nijika_t3 / hakoniwa_nijika_action 等）办妥即可，不要再次委派潜意识。"}

    meta_run_id = turn_meta.get("run_id")
    meta_task_id = turn_meta.get("task_id")
    meta_session_id = str(turn_meta.get("session_id") or "").strip()

    async with st.pool.acquire() as conn, conn.transaction():
        tctx = await nijika_bridge.active_turn_context(conn, st.sealer, explicit_run_id=meta_run_id, explicit_task_id=meta_task_id, lane=lane or None, who=who, trusted_local_key_ids=getattr(getattr(st, "settings", None), "trusted_local_key_ids", None))
        if tctx.get("_invalid_turn"): return {"ok": False, "error": "当前桥接回合已结束或上下文无效，不能派发后台潜意识任务"}
        if tctx.get("scope") == "work": return {"ok": False, "error": "当前为工作分舱（work）回合，禁止派发共享个人上下文的后台潜意识任务"}
        caller_scopes = tctx.get("caller_scopes")
        trusted_local = bool(tctx.get("trusted_local_handoff") is True and tctx.get("trusted_input") is True and not tctx.get("agent_chat") and not tctx.get("no_observe"))
        rc_verified = bool(tctx.get("relayed_consent_verified") is True and tctx.get("relayed_consent_id"))
        if lane == "bg" and not ((trusted_local and (clean_profile or chatgpt)) or rc_verified):
            return {"ok": False, "error": "你现在已经在后台潜意识车道了，请直接调用具体工具（如 hakoniwa_list / mail_search / hakoniwa_nijika_t3 / hakoniwa_nijika_action 等）办妥即可，不要再次委派潜意识。"}
        if not trusted_local and not rc_verified and (caller_scopes is not None or str(tctx.get("actor") or "").startswith("key:") or tctx.get("trusted_input") is False):
            return {"ok": False, "error": "外部或非本人受限回合禁止派发高权限后台潜意识任务"}
        if chatgpt and (why := chatgpt_browser.consult_unavailable()): return {"ok": False, "error": why}
        resolved_run_id: int | None = int(meta_run_id) if isinstance(meta_run_id, int) else None
        resolved_thread_id: int | None = None
        user_quote, ctx_d = "", {}
        focus_ctx: dict[str, Any] | None = None

        if isinstance(meta_task_id, int):
            trow = await conn.fetchrow("SELECT run_id, payload FROM nijika_inbox WHERE id = $1", meta_task_id)
            if trow is not None:
                if resolved_run_id is None and trow["run_id"] is not None:
                    resolved_run_id = int(trow["run_id"])
                payload_d = nijika_bridge._json_dict(trow["payload"])
                ctx_d = payload_d.get("context") if isinstance(payload_d.get("context"), dict) else {}
                raw_ct = ctx_d.get("chat_thread_id")
                if isinstance(raw_ct, int) or (isinstance(raw_ct, str) and raw_ct.isdigit()):
                    resolved_thread_id = int(raw_ct)
                if isinstance(ctx_d.get("focus_context"), dict) and ctx_d["focus_context"]:
                    focus_ctx = ctx_d["focus_context"]

        origin_persona = persona_runtime.PRIMARY_PERSONA_ID
        origin_mid: int | None = None
        if resolved_run_id is not None:
            rrow = await conn.fetchrow(
                """SELECT input, status, coalesce(cancel_requested, false) AS cancelled, persona_id, origin_thread_id,
                          origin_message_id, request_context, trigger, started_at, pending_steer <> '' AS steered
                   FROM butler_runs WHERE id = $1 FOR SHARE""",
                resolved_run_id,
            )
            if rrow is None or rrow["cancelled"] or str(rrow["status"] or "") != "running":
                return {"ok": False, "error": "当前对话回合已取消或已结束，不再向后台入队潜意识任务"}
            origin_persona = str(rrow["persona_id"] or persona_runtime.PRIMARY_PERSONA_ID)
            if rrow["origin_message_id"] is not None:
                origin_mid = int(rrow["origin_message_id"])
            if rrow and rrow["input"]:
                user_quote = st.sealer.open(rrow["input"]).strip()
            if resolved_thread_id is None and rrow["origin_thread_id"] is not None:
                resolved_thread_id = int(rrow["origin_thread_id"])
            if resolved_thread_id is None:
                tid_val = await conn.fetchval("SELECT thread_id FROM chat_messages WHERE run_id = $1 ORDER BY id LIMIT 1", resolved_run_id)
                if tid_val is not None:
                    resolved_thread_id = int(tid_val)
        if resolved_thread_id is not None and origin_persona == persona_runtime.PRIMARY_PERSONA_ID:
            mapped_pid = await conn.fetchval("SELECT id FROM persona_cards WHERE thread_id=$1", resolved_thread_id)
            if mapped_pid:
                origin_persona = str(mapped_pid)
        if origin_persona != persona_runtime.PRIMARY_PERSONA_ID:
            pt = await persona_runtime.resolve_mcp_persona_turn(conn, st.settings, turn_meta)
            if pt is None or not pt.get("active") or "task_delegate" not in pt["capabilities"]:
                return {"ok": False, "error": "当前角色未获后台任务委派授权或已停用"}
        elif resolved_thread_id is None:
            latest_main = await conn.fetchval("SELECT id FROM chat_threads WHERE pin_key = 'main' ORDER BY id LIMIT 1")
            if latest_main is not None:
                resolved_thread_id = int(latest_main)
        from_main = origin_persona == persona_runtime.PRIMARY_PERSONA_ID and resolved_thread_id is not None and await conn.fetchval("SELECT pin_key FROM chat_threads WHERE id=$1", resolved_thread_id) == "main"
        if chatgpt and not from_main: return {"ok": False, "error": "只有他和你的主对话可以派后台咨询 ChatGPT"}
        if clean_profile and not from_main: return {"ok": False, "error": "只有他和你的主对话可以使用常驻浏览器独立档案"}
        # Phase B (B1 · 方案 α / P1-01)：任务次对话禁套娃；本人主对话常规长活返回结构化迁移错误引导改用 hakoniwa_task，
        # 仅保留显式 workspace / chatgpt / browser_profile / 已验证转述授权（relayed_consent）走旧潜意识通路。
        if lane == "task" and not (chatgpt or clean_profile):
            return {"ok": False, "error": "你已在独立任务次对话中，请直接调具体工具推进并通过 hakoniwa_task(op='update'/'complete') 汇报，禁止套娃委派 hakoniwa_subconscious。"}
        explicit_ws = (workspace or "").strip()
        if from_main and not explicit_ws and not chatgpt and not clean_profile and not rc_verified and not tctx.get("no_observe"):
            return {
                "ok": False,
                "error": "use_hakoniwa_task",
                "detail": "本人主对话常规异步任务请改用 hakoniwa_task(op='spawn', title=..., goal=..., specialist=...)；仅显式指定 workspace / chatgpt / browser_profile 时使用旧潜意识通路。",
            }
        area = await workspaces.bind(conn, workspaces.selection(workspace, clean_project), meta=turn_meta,
            owner=resolved_run_id is not None and rrow["trigger"] == "owner", ctx=ctx_d, thread_id=resolved_thread_id,
            run_id=resolved_run_id, from_main=from_main, restricted=trusted_local or rc_verified or tctx.get("no_observe"))
        if workspace and not area:
            return {"ok": False, "error": "仅本人主对话可委派到个人工作空间，本次没有派发。"}
        dedup_key = hashlib.sha256(f"{area+':' if area else ''}{origin_persona}:{resolved_run_id or 0}:{resolved_thread_id or 0}:{'chatgpt' if chatgpt else ''}:{clean_profile}:{' '.join(clean_task.split()).lower()}".encode("utf-8")).hexdigest()[:24]
        dup_id = await bg_handoff.duplicate(conn, dedup_key, resolved_run_id)
        if resolved_run_id is not None and rrow["trigger"] == "owner":
            if blocked := await bg_control.steered_handoff(conn, resolved_run_id, rrow["started_at"], rrow["steered"], dup_id):
                return blocked
        quote, blocked = await bg_handoff.prepare(
            conn, st.sealer, user_quote, rrow["request_context"] if resolved_run_id is not None else None, ctx_d,
            resolved_thread_id, origin_mid, resolved_run_id, meta_task_id, dup_id,
            local=not (chatgpt or clean_profile or rc_verified or trusted_local or tctx.get("no_observe")),
        )
        if blocked: return blocked
        if len(task.strip()) > len(clean_task):
            prior = "有相同开头的旧记录，不能确认旧单收到完整限制，请先核对。" if dup_id is not None else ""
            return {"ok": False, "error": "任务说明超过 6000 字，无法完整交接，本次未新建后台任务。不要截去限制重派。" + prior}
        online = await nijika_bridge.bridge_is_online(conn)
        if dup_id is not None:
            return {**({"workspace": area} if area else {}), "ok": True, "task_id": int(dup_id), "deduplicated": True, "bridge_online": online, "tell_thread": resolved_thread_id, "note": "同一任务已在后台排队或执行中，未重复提交。"}
        eff_scopes = sorted(auth_gate.effective_bridge_scopes(who.scopes, caller_scopes, trusted_local_handoff=True)) if ((trusted_local or rc_verified) and caller_scopes is not None) else (sorted(caller_scopes) if caller_scopes is not None else sorted(who.scopes))
        parent_no_observe = bool(tctx.get("no_observe"))
        bg_ctx: dict[str, Any] = {
            "sender": "subconscious", "project": clean_project, "priority": "urgent", "actor": who.actor,
            "_caller_scopes": eff_scopes, "user_origin": True, "tell": True, "subconscious_dedup_key": dedup_key,
            "delivery_key": f"sub:{dedup_key}:{uuid.uuid4().hex[:10]}", "observe_start": (origin_persona == persona_runtime.PRIMARY_PERSONA_ID and not parent_no_observe),
            "wake": {"allow_silence": True, "trusted_input": True, **({"no_observe": True} if parent_no_observe else {}), **({"relayed_consent_id": str(tctx["relayed_consent_id"])} if rc_verified else {})},
            **({"no_observe": True} if parent_no_observe else {}), **({"relayed_consent_id": str(tctx["relayed_consent_id"]), "_relayed_consent_verified": True} if rc_verified else {}),
        }
        if origin_persona != persona_runtime.PRIMARY_PERSONA_ID: bg_ctx["persona_id"] = origin_persona
        if resolved_thread_id is not None: bg_ctx["tell_thread"] = resolved_thread_id
        if resolved_run_id is not None: bg_ctx["origin_run_id"] = resolved_run_id
        if origin_mid is not None: bg_ctx["origin_message_id"] = origin_mid
        if area:
            bg_ctx.update(workspace=area, workspace_goal=st.sealer.seal(clean_task))
        elif meta_session_id: bg_ctx["subconscious_session_id"] = meta_session_id
        if focus_ctx and origin_persona == persona_runtime.PRIMARY_PERSONA_ID: bg_ctx["focus_context"] = focus_ctx
        if chatgpt_browser.enabled() and from_main: bg_ctx.update(resident_browser="resident", resident_from_main=True, **({"resident_profile": clean_profile} if clean_profile else {}))
        if chatgpt: bg_ctx["chatgpt_consult"] = True
        s_focus = await music_runtime_adapter.song_focus_line(conn, focus_ctx)
        m_title = str(focus_ctx.get("title") or "").strip() if isinstance(focus_ctx, dict) else ""
        m_focus = f"当前查看邮件：mail_id={focus_ctx['id']}" + (f"（主题「{m_title}」）" if m_title else "") if isinstance(focus_ctx, dict) and str(focus_ctx.get("collection") or "").strip() == "mail" and focus_ctx.get("id") else ""
        quote_line = "".join(f"{x}\n" for x in (quote, s_focus, m_focus, t3_workspace.focus_line_for_subconscious(focus_ctx)) if x)
        bg_prompt = (
            f"{chatgpt_browser.subconscious_guard(bg_ctx.get('resident_browser') == 'resident', chatgpt, profile=clean_profile)}【潜意识后台查办】\n{quote_line}"
            f"说话层的你已经先接住了他的话；现在由后台潜意识的你调具体工具把下面这件事查清或办妥：\n{clean_task}\n\n"
            + ("" if area else "【高效查办】顶上 [实时脉搏] 已含当前准确日本时间、今日日程与工坊活跃会话，无需调终端或抓网页看表；"
            ) + ("" if area and area != "engineering" else "涉及 T3 工坊开发/调研/写方案/补缺失工具/查进展/插话/答复提问，直接调 hakoniwa_nijika_t3（本人在主对话明确委托开发、审查和验收时，优先用 op='deliver' 在独立工作区跟进，等同一委托的最终回执再交结果，不能重复 start，验收不代表已发布。其他情况，本人当面交代改箱庭功能、筛选或补小工具时，能直接改的当场改，缺工具或要改代码的直接 op='start' 开 T3 造出来并过测上线——不要再发「等你定」二次确认卡让他批准自己的话，也别把缺工具说成权限拦截；与他讨论或随时接手的默认不填 environment 优先 MacBook，长耗时后台跑的传 environment='wsl'）；"
            ) + ("" if area else "查影音片库/分集字幕/Bangumi 放送直接调 hakoniwa_nijika_cinema（op='item' 一次就带齐整季每集已看状态与字幕语种 subs，不必逐集循环查），"
            "帮他找/换当前歌曲歌词（含他问「跟唱版本 / 滚动歌词 / 不跟唱」——箱庭听歌页里的「跟唱」指播放器歌词带时间轴同步滚动，不是卡拉 OK 伴奏视频）直接调 hakoniwa_nijika_music(op='set_lyrics')（翻唱直接传原曲 title/artist 优先拉取带时间轴与译文的同步词换进播放器，找不到再传 lyrics 正文写入；除他明确要网址外，别只发歌词网页链接），"
            "查日程/账单直接调 hakoniwa_list；独立查询尽量同轮并行调用，不用先翻 skill_view 手册。\n"
            ) + "【回话要求】这一轮你的最终回复会像微信紧接着追发的第二条短消息一样，直接发进刚才那段对话里给他看。"
            "查完或办完后，直接用小夏平时的自然口气把结果简明说清（不用再重复寒暄刚才接过的话，不写工单腔）；"
            "若已新开 T3 会话或派给长时编码手跟进、眼下无需再追发时只回「（不打扰）」。"
        )
        bg_task_id = await nijika_bridge.enqueue_task(conn, st.sealer, task_kind="agent_note", prompt=bg_prompt, sender="subconscious", priority="urgent", run_id=None, job="subconscious", context=bg_ctx, persist_history=not area)
        if rc_verified: await relayed_consent.record_use(conn, st.sealer, consent_public_id=str(tctx["relayed_consent_id"]), action_kind="subconscious", target_ref=f"inbox:{bg_task_id}", matter=clean_task[:240], run_id=resolved_run_id, task_id=bg_task_id, actor=who.actor, outcome="started")
    nijika_bridge.notify_inbox_wakeup()
    return {"ok": True, "task_id": bg_task_id, "bridge_online": online, "tell_thread": resolved_thread_id, **(workspaces.receipt(area) or {"note": "已交后台潜意识即刻续办，办完会自动在当前对话追发后续结果；请如实区分本轮已查实的结论与已交后台续办的部分，不要把排队回执当成查办结论。"})}
