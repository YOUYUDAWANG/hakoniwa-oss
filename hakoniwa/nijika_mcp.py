"""助手主脑受控 MCP 手脚（Step 1A）与外部 Agent 留话收口（）。

所有工具要求调用方具备 `nijika` 或 `write` 作用域（或本人会话），100% 复用服务端 Python 门禁：
1. `nijika_context_op`       — 一次性拉取 `waiting_today` Top-3、`butler_notes`、`heart_concerns`、`portrait`、项目摘要、`busy_run_id`，以及最近 48 小时录音摘录、今天和昨天的地点与足迹、手机/电脑时长和 32 项健康；`day` 另给某一天的转写原文和足迹时间线
2. `nijika_note_op`          — `list | set | delete` 统一读写 `butler_notes`；`list` 的非空 key 只返回这一条
3. `nijika_concern_op`       — `list | upsert | resolve` 统一读写 `concerns`（原 `heart_concerns`）
4. `nijika_portrait_op`      — `read | propose | seen` 复用 `portrait.py`（保留每日 3 条与原话核验，解除仅晚间锁）
5. `nijika_action_op`        — `record | suggest | inquire | resolve_item | keep_day`（遵循  眼下三件事上限，只数要拍板的提案和叩问，kind 为提醒或 charge-big:* 不占名额；解除晚间锁，自动绑定 `busy_run_id`）
6. `nijika_dispatch_op`      — `hands_status | dispatch | hand_report | verify_dispatch`（复用 `hands.py` 门禁，支持 `parent_item_id`）
7. `nijika_brief_op`         — `write_brief | write_project_digest | deliver_making`（`morning` 当日幂等合并，防双早报）
8. `nijika_music_op`         — `recent | taste | bring | search | ingest | sync | pick | control | set_lyrics | lore | song_art` 复用 `music_*` 全链路；`lore` 自由查歌/作品/角色/虚拟歌手立绘/公开网页/读网页取图；`song_art` 查看、触发重画、或带查好参考图与分镜直画当前歌曲曲绘
9. `nijika_cinema_op`        — `search | library | save | status | subscribe | subscriptions | popular | ops | routine` 复用 Alice `alice_media`（点播 + MoviePilot 订新番 + PopularSubscribe）与 `cinema_media_jobs` / `cinema_subscriptions` / `routines.action`；`ops`/`machines` 只读影音机器面；`routine` 教一次成例行到点先执行再口述；不回裸链接
10. `nijika_space_op`         — `state | control` 看图/放映厅操纵，复用 `space_control`（对齐 music 心跳会话）；切页用 `nijika_stage_op` 的 `goto`
11. `nijika_insight_op`       — `read | propose` 复用 `insight.py` / `portrait.py`
12. `note_to_nijika_op`       — 外部 Agent 给助手留话，直入 `nijika_inbox(task_kind='agent_note')` 并触发内存唤醒
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from pathlib import Path
from . import cinema_ops, daytalk, domains, feedback, hands, heart, insight, loop as looping, music, music_control, music_history, music_lore, music_media, music_online, music_picks, music_recs, music_song_art, music_talk, offers, ops_health, overview, pm, portrait, quotas, space_control, t3_dispatch
from . import card_actions as actions, chat_bridge_runtime, confirm_cards as butler_items
from . import nijika_bridge, pack_fit, plain_chat
from . import clock as _clk
from . import auth as auth_gate
from .auth import NIJIKA_SCOPE_HINT, Principal, can_nijika
from .nenrin import NenrinError
from .seal import Sealer
from .brain import plain
from . import desk_pack, life_sense
from .music_picks import PickError
from . import sanctuary
from . import cinema as _cinema
from .brain.llm import LLM
from . import action_lifecycle
from . import intent_loop
from . import routines
from . import data_sources
from . import events as _events
from . import day_page
from . import project_pulse
from . import sense_sync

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


_SHARE_PREFIXES = ("pref:", "habit:", "style:")
_SHARE_PROJECT = "用户画像与偏好"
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


async def _share_note_to_nenrin(st: Any, key: str, text: str, prev: Any) -> dict[str, Any]:
    env = st.brain.env()
    args: dict[str, Any] = {"project": _SHARE_PROJECT, "category": "background", "text": text[:600], "evidence_date": env.today.isoformat(), "source_kind": "agent_report"}
    tries = [args | {"supersedes": prev["nenrin_fact"], "expected_version": prev["nenrin_version"] or 1}, args] if prev and prev["nenrin_fact"] else [args]
    last_err = ""
    for a in tries:
        try:
            res = await env.nenrin.write_fact(**a)
        except NenrinError as exc:
            last_err = str(exc)[:200]
            if "duplicate_of" in last_err or "重复" in last_err:
                return {"ok": True, "note": "年轮里已经有同样的了"}
            continue
        fact = res.get("fact") or {}
        async with st.pool.acquire() as conn:
            await conn.execute("UPDATE butler_notes SET nenrin_fact=$2, nenrin_version=$3 WHERE key=$1", key, fact.get("id"), fact.get("version"))
        return {"ok": True, "fact": fact.get("id")}
    return {"ok": False, "error": f"本地记了，年轮没收：{last_err}"}


def _normalize_note_key(raw_key: str) -> str:
    """自动规范化随身笔记 key（小写、空白换 -），不再因大小写或空格直接拒收。"""
    cleaned = re.sub(r"\s+", "-", (raw_key or "").strip().lower())
    cleaned = re.sub(r"[^a-z0-9:._\-\u4e00-\u9fff]+", "-", cleaned).strip("-")
    return cleaned[:80]


async def _mcp_note_write(st: Any, key: str, body: str, share: bool = False) -> dict[str, Any]:
    key = _normalize_note_key(key)
    if not chat_bridge_runtime.NOTE_KEY_RE.match(key or ""):
        return {"ok": False, "error": "key 不能为空，至少 2 个字符，比如 pref:早报长度"}
    if share and not key.startswith(_SHARE_PREFIXES):
        return {"ok": False, "error": f"要共享到年轮的笔记 key 得以 {'、'.join(_SHARE_PREFIXES)} 开头"}
    body = (body or "").strip()
    async with st.pool.acquire() as conn:
        prev = await conn.fetchrow("SELECT by_user, nenrin_fact, nenrin_version FROM butler_notes WHERE key=$1", key)
        if prev and prev["by_user"]:
            return {"ok": False, "error": "这条笔记是用户亲自写或改过的，以用户的为准，不能改也不能删"}
        if not body:
            n = await conn.execute("DELETE FROM butler_notes WHERE key=$1", key)
            out: dict[str, Any] = {"ok": True, "deleted": n == "DELETE 1"}
            if prev and prev["nenrin_fact"]:
                out["nenrin"] = await _share_note_to_nenrin(st, key, f"管家此前的观察「{key}」已撤回，不再作数。", prev)
            return out
        if len(body) > chat_bridge_runtime.MAX_NOTE:
            return {"ok": False, "error": f"一条笔记不超过 {chat_bridge_runtime.MAX_NOTE} 字"}
        if not prev and key.startswith(chat_bridge_runtime.MIRROR_PREFIX):
            return {"ok": False, "error": f"{chat_bridge_runtime.MIRROR_PREFIX} 开头的 key 留给年轮自动镜像"}
        if not prev and await conn.fetchval("SELECT count(*) FROM butler_notes WHERE key NOT LIKE $1", chat_bridge_runtime.MIRROR_PREFIX + "%") >= chat_bridge_runtime.MAX_NOTES:
            return {"ok": False, "error": f"笔记满 {chat_bridge_runtime.MAX_NOTES} 条了，先合并或删掉旧的"}
        await conn.execute(
            "INSERT INTO butler_notes(key, body) VALUES ($1, $2) ON CONFLICT (key) DO UPDATE SET body=EXCLUDED.body, updated_at=now()",
            key, st.sealer.seal(body),
        )
    out = {"ok": True, "updated" if prev else "created": key}
    if share or (prev and prev["nenrin_fact"]):
        out["nenrin"] = await _share_note_to_nenrin(st, key, f"管家观察（{key.split(':', 1)[1] if ':' in key else key}）：{body}", prev)
    return out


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
            async with conn.transaction():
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
    recommend: int | None = None, due: str = "", run_id: int | None = None,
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
    card: dict[str, Any] = {"did": did or "", "evidence": plain.clean_evidence(evidence) or [], "due": _parse_due(due)}
    if a["type"] == "login_help":
        card["choices"] = [
            {"label": "去她的屏幕登录", "does": "accept", "then": f"登好在屏幕上点「交还」，她接着做：{a['resume']}"[:plain.OPTION_THEN_MAX], "url": f"{st.settings.origin.rstrip('/')}/#/space/screen"},
            {"label": "先不登", "does": "reject"},
        ]
        card["recommend"] = 1
    elif a["type"] != "inquire":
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
            why=(why or "")[:1000], action=a, status="open", detail=detail or "", **card,
        )
    extra = ("；历史参考：" + "；".join(hints)) if hints else ""
    out = {"ok": True, "item": iid, "note": "放进「等你定」了，用户会在那里看到这张卡" + extra}
    if dropped:
        out["dropped"] = f"去掉了 {len(dropped)} 项：" + "；".join(sorted(set(dropped.values())))
    return out


async def _mcp_inquire(
    st: Any, *, key: str, title: str, why: str = "", options: list[Any] | None = None, context: str = "",
    detail: str = "", did: str = "", evidence: list[dict[str, Any]] | None = None,
    recommend: int | None = None, due: str = "", run_id: int | None = None,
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
        detail=detail, did=did, evidence=evidence, recommend=recommend, due=due, run_id=run_id,
    )
    env = st.brain.env()
    if res.get("ok") and env.loop is not None and env.loop.s.loop_source_key.get_secret_value():
        try:
            res["outside"] = await looping.ask_once(st.pool, env.loop, f"inquire-{key}-{env.today.isoformat()}", clean_title, clean_why[:200], opts)
        except looping.LoopError as exc:
            log.warning("inquire outside: %s", exc)
    if res.get("ok"):
        res["note"] = "已向用户发出主动叩问（含一键候选项与输入框）"
    return res


async def _mcp_resolve_item(
    st: Any, *, item_id: int, decision: str, quote: str, until: str | None = None, reason: str = "",
    run_id: int | None = None, user_text: str = "", chat_ctx: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ctx = chat_ctx or {}
    meta = nijika_bridge.current_mcp_turn_meta() or {}
    if meta.get("lane") == "bg":
        return {"ok": False, "error": "后台回合不能冒充本人采纳或处理待定卡片"}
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
        # 仅涉及不可逆物理红线的动作（邀请码、人工登录、开发合并/撤回、高危生产派活）必须由本人在网页卡片上亲自点击确认；
        # 普通派活（如调研、开发单）允许本人在当面聊天中明确说同意后由助手代为放行
        if decision == "accept" and atype in ("invite", "login_help", "dev_merge", "dev_revert"):
            return {"ok": False, "error": "这类高危操作只能由本人在网页卡片上亲自点击确认"}
        if decision == "accept" and atype == "dispatch":
            act = current.get("action") or {}
            if await hands.paused(conn):
                return {"ok": False, "error": "派活总开关已暂停，请先在网页恢复后再确认"}
            proj_low = str(act.get("project") or "").strip().lower()
            task_low = str(act.get("task") or "").strip().lower()
            if any(tok in f"{proj_low} {task_low}" for tok in ("production", "billing", "payment")):
                return {"ok": False, "error": "涉及生产敏感域的高危派活只能由本人在网页卡片亲自确认"}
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
    conn: asyncpg.Connection,
    st: Any,
    who: Principal,
    explicit_run_id: int | None = None,
) -> Principal:
    """当桥接主脑代表外部 API key 运行当前回合时，将 Principal 作用域按该外部调用方真实权限收窄（规范 5）。"""
    if who.kind == "owner" or not who.can("nijika"):
        return who
    caller = await nijika_bridge.active_caller_scopes(conn, getattr(st, "sealer", None), explicit_run_id=explicit_run_id)
    if caller is None:
        return who
    narrowed = (who.scopes & caller) | frozenset({"nijika"})
    return Principal(kind=who.kind, name=who.name, scopes=narrowed, via=who.via)


async def _resolve_effective_run(
    conn: asyncpg.Connection,
    st: Any,
    explicit_run_id: int | None,
) -> tuple[int | None, str, str, dict[str, Any]]:
    """解析动作挂接的 `run_id`（未显式传则自动取 `nijika_bridge_state.busy_run_id`；传 `<=0` 显式表示后台回合不挂接对话气泡），并还原该轮的设计说明与待确认卡片上下文。"""
    if explicit_run_id is not None and int(explicit_run_id) <= 0:
        return None, "", "", {}
    turn_meta = nijika_bridge.current_mcp_turn_meta() or {}
    if explicit_run_id is None and str(turn_meta.get("lane") or "").strip().lower() == "bg":
        meta_rid = turn_meta.get("run_id")
        if meta_rid is None or int(meta_rid) <= 0:
            return None, "", "", {}
    eff_explicit = explicit_run_id if explicit_run_id is not None else turn_meta.get("run_id")
    rid = int(eff_explicit) if eff_explicit is not None else await nijika_bridge.get_busy_run_id(conn)
    if rid is None or rid <= 0:
        return None, "", "", {}
    r = await conn.fetchrow("SELECT id, job, trigger, input, request_context FROM butler_runs WHERE id = $1", rid)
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
    chat_ctx: dict[str, Any] = {"items": shown, "external": is_ext}
    if is_ext:
        raw_sc = rc.get("_caller_scopes")
        chat_ctx["caller_scopes"] = frozenset(str(x) for x in raw_sc if isinstance(x, str) and x) if isinstance(raw_sc, list) else frozenset()
    return int(r["id"]), user_text, answered_quote, chat_ctx


NOTE_CLIP = 1000
STANDING_PREFIXES = ("rule:", "pref:", "style:", "pattern:", "people:")   # rule: 是她立的规矩（成长回路第 3 步），排最前，永不静默丢弃
STANDING_CLIP, STANDING_TOTAL = 1200, 16000


def _note_view(sealer: Sealer, r: Any, clip: int = NOTE_CLIP) -> dict[str, Any]:
    """一条管家笔记给她看的样子：管家自己记的太长就截断并告诉她怎么看全文，用户亲笔写的不截。"""
    full_body = sealer.open(r["body"])
    is_user = bool(r["by_user"])
    shown = full_body if is_user or len(full_body) <= clip else full_body[:clip] + f"…（全文调 hakoniwa_nijika_note(op='list', key='{r['key']}')）"
    return {"key": r["key"], "body": shown, "by_user": is_user, "updated_at": r["updated_at"].isoformat()}


async def standing_notes(conn: asyncpg.Connection, sealer: Sealer) -> list[dict[str, Any]]:
    """每轮聊天都带上的短笔记：用户亲笔写的、rule:* 规矩与偏好/风格/模式/人物笔记；rule:* 与用户亲笔永不静默丢弃。"""
    rows = await conn.fetch(
        "SELECT key, body, by_user, updated_at FROM butler_notes "
        "WHERE by_user OR key LIKE ANY($1::text[]) ORDER BY (key LIKE 'rule:%') DESC, by_user DESC, updated_at DESC",
        [p + "%" for p in STANDING_PREFIXES],
    )
    out: list[dict[str, Any]] = []
    omitted: list[str] = []
    total = 0
    for r in rows:
        v = _note_view(sealer, r, STANDING_CLIP)
        must_keep = bool(v["by_user"]) or str(v["key"]).startswith("rule:")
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
    return out


# ---------- 1. hakoniwa_nijika_context ----------

CONTEXT_SECTIONS = frozenset({
    "waiting", "notes", "concerns", "portrait", "projects", "life", "mail", "qq", "dispatches", "insight",
})


def _parse_context_sections(sections: str) -> set[str] | None:
    raw = [s.strip().lower() for s in re.split(r"[,，\s]+", sections or "") if s.strip()]
    if not raw:
        return None
    bad = [s for s in raw if s not in CONTEXT_SECTIONS]
    if bad:
        raise ValueError(f"sections 含未知段落 {bad}，可选：{sorted(CONTEXT_SECTIONS)}")
    return set(raw)


async def nijika_context_op(st: Any, who: Principal, day: str = "", scope: str = "full", sections: str = "") -> dict[str, Any]:
    check_nijika_scope(who)
    if scope not in ("full", "work"):
        raise ValueError("scope 只能是 full 或 work")
    if scope == "work":
        async with st.pool.acquire() as conn:
            rows = await conn.fetch("SELECT key,body,updated_at FROM butler_notes WHERE key LIKE 'lesson:%' ORDER BY updated_at DESC LIMIT 20")
        return {"ok": True, "today": st.brain.today_fn().isoformat(), "scope": "work",
                "learning": {"lessons": [{"key": r["key"], "body": st.sealer.open(r["body"]), "updated_at": r["updated_at"].isoformat()} for r in rows]},
                "note": "这是工作经验包（含 lesson:exec:* / lesson:ux:* / lesson:care:* / lesson:life:*）。项目现状用 brief(pm_pack, project)，执行结果用 dispatch(history, project/item_id)。没有附带日常生活明细；需要理解用户近况与真实体感时用默认 full 上下文。"}
    selected = _parse_context_sections(sections)
    want = CONTEXT_SECTIONS if selected is None else selected
    on = life_sense.parse_day(day)
    now_dt = st.brain.now_fn()
    today_d = st.brain.today_fn()
    diary_d = daytalk.diary_date(now_dt)
    tz_name = getattr(getattr(st.brain, "settings", None), "timezone", None) or getattr(getattr(st, "settings", None), "timezone", None) or "Asia/Tokyo"

    pending_items: list[dict[str, Any]] = []
    open_total = 0
    lessons: list[dict[str, Any]] = []
    notes: list[dict[str, Any]] = []
    profile_mirrors: list[dict[str, Any]] = []
    concerns: list[dict[str, Any]] = []
    portrait_items: list[dict[str, Any]] = []
    portrait_summary = ""
    projects: list[dict[str, Any]] = []
    project_pulse_pack: Any = None
    freshness: Any = None
    github_7d: Any = None
    recordings: Any = None
    rhythm: Any = None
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
            open_total = await butler_items.decision_open_count(conn, today_d)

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
            # 年轮画像镜像（nenrin:）另算名额：2026-11-16 实测 12 个名额里 8 个被镜像占掉，偏好和人物笔记排不进
            note_rows = await conn.fetch(
                "SELECT key, body, by_user, updated_at FROM butler_notes WHERE key NOT LIKE 'lesson:%' AND key NOT LIKE 'nenrin:%' "
                "ORDER BY by_user DESC, updated_at DESC LIMIT 12"
            )
            mirror_rows = await conn.fetch(
                "SELECT key, body, by_user, updated_at FROM butler_notes WHERE key LIKE 'nenrin:%' ORDER BY updated_at DESC LIMIT 4"
            )
            notes = [_note_view(st.sealer, r) for r in note_rows]
            profile_mirrors = [_note_view(st.sealer, r) for r in mirror_rows]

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
                   ORDER BY updated_at DESC LIMIT 16"""
            )
            projects = [
                {
                    "project": r["project"],
                    "status": r["status"],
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

        eff_who = await scoped_principal(conn, st, who) if (on is not None or "mail" in want) else who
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
    if "insight" in want and eff_settings is not None and getattr(eff_settings, "insight_url", None):
        try:
            insight_sketch = await insight.brief(eff_settings)
        except Exception:  # noqa: BLE001
            insight_sketch = ""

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
        out["nenrin_profile_mirrors"] = profile_mirrors
        out["learning"] = {
            "lessons": lessons,
            "workflow": "新经验（含正向经验与踩坑边界）可用 dispatch(op='learn') 更新。",
        }
    if "concerns" in want:
        out["heart_concerns"] = concerns
        out["pursuing"] = pursuing
    if "dispatches" in want:
        out["inflight_dispatches"] = inflight_slim
        out["goal_steps_open"] = goal_steps_open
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
    out["recall_hint"] = "查旧日记/邮件/录音/微信聊天/QQ said/健康序列用 hakoniwa_nijika_recall(query=...)。不要每轮全量灌历史。"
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
    from . import calendar_hub, domains as _domains, gcal, mail as _mail, screen_time, sense_distill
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
        items = [i for i in await _mail.info(conn, st.sealer, days=days, limit=200) if str(i.get("received_at") or "")[:10] == on.isoformat()]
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
        rows = await conn.fetch("""SELECT title, artist, count(*) AS n FROM music_plays WHERE started_at >= $1 AND started_at < $2
                                   GROUP BY title, artist ORDER BY n DESC, max(started_at) DESC LIMIT 10""", start, end)
        return [f"《{r['title']}》{r['artist']}" + (f" ×{r['n']}" if r["n"] > 1 else "") for r in rows]

    async def watching_day() -> Any:
        return await _cinema.day_watches(conn, start, end)

    async def with_her() -> Any:
        rows = await conn.fetch("""SELECT parts FROM chat_messages WHERE role='user' AND created_at >= $1 AND created_at < $2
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
    projects, mirrors = pack.get("projects"), pack.get("nenrin_profile_mirrors")
    changed = False
    if isinstance(projects, list) and (len(projects) > 10 or any(isinstance(p, dict) and len(p.get("recent_progress") or []) > 1 for p in projects)):
        pack["projects"] = [{**p, "recent_progress": list(p.get("recent_progress") or [])[:1]} if isinstance(p, dict) else p for p in projects[:10]]
        changed = True
    if isinstance(mirrors, list) and len(mirrors) > 2:
        pack["nenrin_profile_mirrors"] = mirrors[:2]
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
    ("nenrin_profile_mirrors", "别的 agent 记下的画像观察，用年轮 search_facts 查"),
    ("projects", "各项目现状用 hakoniwa_nijika_brief(op='pm_pack', project='…')"),
    ("learning", "经验用 hakoniwa_nijika_context(scope='work')"),
    ("butler_notes", "随身笔记用 hakoniwa_nijika_note(op='list')"),
    ("heart_concerns", "挂念用 hakoniwa_nijika_concern(op='list')；最要紧的十件在 pursuing"),
)


# ---------- 2. hakoniwa_nijika_note ----------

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
                {
                    "key": r["key"],
                    "body": st.sealer.open(r["body"]),
                    "by_user": bool(r["by_user"]),
                    "updated_at": r["updated_at"].isoformat(),
                }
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
    """她这会儿在答的那句话属于哪段对话：桥上正在跑的是一轮前台对话（ask）时才有。后台车道（lane='bg'）一律返回 None，绝不串台。"""
    turn_meta = nijika_bridge.current_mcp_turn_meta() or {}
    if str(turn_meta.get("lane") or "").strip().lower() == "bg":
        meta_rid = turn_meta.get("run_id")
        if meta_rid is None or int(meta_rid) <= 0:
            return None
    meta_rid = turn_meta.get("run_id")
    run_id = int(meta_rid) if meta_rid is not None and int(meta_rid) > 0 else await nijika_bridge.get_busy_run_id(conn)
    if run_id is None:
        return None
    return await conn.fetchval(
        """SELECT m.thread_id FROM chat_messages m JOIN butler_runs r ON r.id = m.run_id
           WHERE m.run_id = $1 AND r.job = 'ask' AND r.status = 'running' ORDER BY m.id DESC LIMIT 1""", run_id)


async def nijika_concern_op(
    st: Any,
    who: Principal,
    *,
    op: str,
    concern_id: int | None = None,
    key: str = "",
    origin: str = "self",
    title: str = "",
    why: str = "",
    view: str = "",
    confidence: str = "",
    question: str = "",
    to_say: str = "",
    waiting_for: str = "",
    weight: float | None = None,
    status: str = "",
    note: str = "",
    include_closed: bool = False,
    next_look: str = "",
    watch_kind: str = "",
    watch_anchor: str = "",
    evidence: str = "",
) -> dict[str, Any]:
    check_nijika_scope(who)
    act = (op or "").strip().lower()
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

    if act == "list":
        statuses = ("open", "waiting", "closed", "dropped", "paused") if include_closed else ("open", "waiting", "paused")
        async with st.pool.acquire() as conn:
            items = await heart.listing(conn, st.sealer, statuses)
        return {"ok": True, "concerns": items}

    if act == "pause":
        async with st.pool.acquire() as conn, conn.transaction():
            try:
                concern = await heart.set_paused(conn, st.sealer, concern_id, key, True, now_dt, note=note)
            except heart.HeartError as exc:
                return {"ok": False, "error": str(exc)}
        return {"ok": True, "concern": concern, "note": "已暂停：关联未完成派活不会自动续派"}

    if act == "resume":
        async with st.pool.acquire() as conn, conn.transaction():
            try:
                concern = await heart.set_paused(conn, st.sealer, concern_id, key, False, now_dt, note=note)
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
            if target["watch_kind"] and resolve_st == "closed":
                if evidence.startswith("message:"):
                    verified = await _watch_owner_quote(conn, st.sealer, evidence, target, note.strip())
                else:
                    verified = any(r["evidence"] == evidence for r in await _watch_receipts(conn, st, who, target))
                if not note.strip() or not verified:
                    return {"ok": False, "error": "缺少可以核对的完成凭据。保持等待，不要把受理或预计完成当成结果。"}
                note = f"{evidence} · {note.strip()}"
            new_log = heart._log_add(st.sealer, target["log"], "resolve", (note or "挂念已解决").strip(), now_dt)  # noqa: SLF001
            updated = await conn.fetchrow(
                "UPDATE concerns SET status = $2, log = $3, next_look = NULL, updated_at = now() WHERE id = $1 RETURNING *",
                int(target["id"]),
                resolve_st,
                new_log,
            )
        return {"ok": True, "concern": heart._open(st.sealer, updated)}  # noqa: SLF001

    return {"ok": False, "error": "op 只能是 list、watch、check、upsert、resolve、pause 或 resume"}


async def _watch_receipts(conn, st, who, target) -> list[dict[str, Any]]:
    """Only return candidates tied to the anchor recorded when the user delegated."""
    kind = target["watch_kind"]
    anchor = st.sealer.open(target["watch_anchor"]) if target["watch_anchor"] else ""
    source, _, ref = anchor.partition(":")
    if not ref:
        return []
    if source == "mail" and kind in ("reply", "delivery"):
        if not auth_gate.allows(await scoped_principal(conn, st, who), "mail"):
            raise PermissionError(auth_gate.RESOURCE_HINTS["mail"])
        rows = await conn.fetch(
            """SELECT m.id, m.subject, m.sender FROM mail_messages m JOIN mail_messages orig
               ON m.account=orig.account AND m.thread_id=orig.thread_id
               WHERE orig.id=$1 AND m.id<>orig.id AND m.thread_id<>''
               AND m.received_at >= $2 AND m.received_at > orig.received_at ORDER BY m.received_at DESC LIMIT 20""",
            ref, target["created_at"])
        return [{"evidence": f"mail:{r['id']}", "subject": st.sealer.open(r["subject"]) if r["subject"] else "",
                 "sender": st.sealer.open(r["sender"]) if r["sender"] else ""} for r in rows]
    if source == "ledger" and kind == "refund":
        auth_gate.require(await scoped_principal(conn, st, who), "sealed_data")
        rows = await conn.fetch(
            """SELECT id, amount, currency, merchant FROM transactions WHERE direction='收入' AND amount>0
               AND dup_of IS NULL AND source IN ('paypay','wechat','alipay','csv') AND ext_id=$1
               AND on_date >= ($2::timestamptz AT TIME ZONE 'Asia/Tokyo')::date""", ref, target["created_at"])
        return [{"evidence": f"transaction:{r['id']}", "amount": str(r["amount"]), "currency": r["currency"],
                 "merchant": r["merchant"]} for r in rows]
    if source == "deliverable" and kind == "delivery" and ref.isascii() and ref.isdecimal() and len(ref) <= 18:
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
    wechat_session_id: int | None = None,
    seg_start: int = 0,
    seg_end: int | None = None,
) -> dict[str, Any]:
    """按话题检索日记/录音/邮件/微信聊天/QQ said/健康；结果带引用。nijika 或 write+sealed；邮件域另需 mail。

    若传 recording_id 或 wechat_session_id，则按偏移再读转写或微信对话原文片段（核验用），不跑主题检索。
    """
    check_nijika_scope(who)
    from . import life_recall, sense_distill, wechat_archive
    if (recording_id or "").strip():
        async with st.pool.acquire() as conn:
            return await life_recall.get_recording_segment(
                conn, st.sealer, client_id=recording_id.strip(),
                start=seg_start, end=seg_end,
            )
    if wechat_session_id is not None:
        async with st.pool.acquire() as conn:
            return await wechat_archive.get_session_segment(
                conn, st.sealer, session_id=int(wechat_session_id),
                start=seg_start, end=seg_end,
            )
    wanted = {d.strip().lower() for d in (domains or []) if d and d.strip()}
    eff_settings = getattr(st, "settings", None) or getattr(getattr(st, "brain", None), "settings", None)
    async with st.pool.acquire() as conn:
        eff_who = await scoped_principal(conn, st, who)
        has_mail = auth_gate.allows(eff_who, "mail")
        if wanted == {"mail"} and not has_mail:
            raise PermissionError(auth_gate.RESOURCE_HINTS["mail"])
        # 无 mail 作用域时从召回域里拿掉 mail，避免越权
        eff_domains = list(wanted) if wanted else None
        if not has_mail:
            if eff_domains is not None:
                eff_domains = [d for d in eff_domains if d != "mail"]
            else:
                eff_domains = [d for d in sense_distill.ALL_DOMAINS if d != "mail"]
        return await sense_distill.recall(
            conn, st.sealer, query=query, domains=eff_domains, day=day,
            from_day=from_day, to_day=to_day, limit=limit,
            settings=eff_settings, use_semantic=use_semantic, nenrin=getattr(st, "nenrin", None),
        )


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
            raise PermissionError("403 只有助手的本人对话可以确认理解")
        meta = nijika_bridge.current_mcp_turn_meta() or {}
        rid = meta.get("run_id")
        if meta.get("lane") != "chat" or not rid or not meta.get("task_id") or run_id not in (None, rid):
            return {"ok": False, "error": "只能在当前本人对话里确认或纠正理解"}
        if not item_id:
            return {"ok": False, "error": "需要 item_id"}
        quote = (quotes[0].strip() if quotes and quotes[0] else "").strip()
        today = daytalk.diary_date(st.brain.now_fn().astimezone(ZoneInfo(st.settings.timezone)))
        async with st.pool.acquire() as conn:
            async with conn.transaction():
                raw = await conn.fetchval(
                    """SELECT r.input FROM butler_runs r JOIN nijika_inbox i ON i.run_id=r.id
                       WHERE r.id=$1 AND i.id=$2 AND r.status='running' AND r.trigger='owner'
                       AND i.task_kind='user_chat' AND i.sender='owner' AND i.bridge_status='claimed'
                       FOR SHARE OF r,i""",
                    int(rid), int(meta["task_id"]),
                )
                if not raw:
                    return {"ok": False, "error": "只能在当前本人对话里确认或纠正理解"}
                if not quote:
                    quote = st.sealer.open(raw).strip()[:600]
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
) -> dict[str, Any]:
    check_nijika_scope(who)
    act = (op or "").strip().lower()

    open_cnt = 0
    async with st.pool.acquire() as conn:
        eff_run_id, user_text, answered_quote, chat_ctx = await _resolve_effective_run(conn, st, run_id)
        if act in ("suggest", "inquire"):
            open_cnt = await butler_items.decision_open_count(conn, st.brain.today_fn())

    # 2026-11-23 解绑（年轮 ）：表单字段宽容兜底，不再因为少填内部 key 或随口写个分类名就报错打回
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
            did=did, evidence=evidence, options=options, recommend=recommend, due=due, run_id=eff_run_id,
        )
        if res.get("ok") and eff_run_id is not None:
            res["run_id"] = eff_run_id
        return _with_open_hint(res)

    if act == "inquire":
        raw_opts = [x for x in (options or []) if (isinstance(x, dict) and str(x.get("label") or "").strip()) or (not isinstance(x, dict) and str(x).strip())] if options else None
        res = await _mcp_inquire(
            st, key=eff_key, title=eff_title, why=why, options=raw_opts, context=context, detail=detail,
            did=did, evidence=evidence, recommend=recommend, due=due, run_id=eff_run_id,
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

    if act == "keep_day":
        res = await _mcp_keep_day(st, body=body, quotes=list(quotes or []), mood=mood, on_date=on_date, run_id=eff_run_id)
        if res.get("ok") and eff_run_id is not None:
            res["run_id"] = eff_run_id
        return res

    return {"ok": False, "error": "op 只能是 record、suggest、inquire、resolve_item、withdraw_item 或 keep_day"}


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
    concern_key: str = "",
    lesson_key: str = "",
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
        """返回挂念/派单的原始状态与意图快照，由助手自行决定下一步。"""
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
        for i in q["items"]:
            if i["status"] != "archived":
                by_service.setdefault(str(i["service"]).lower(), []).append(
                    {k: i[k] for k in ("name", "remaining", "total", "unit", "resets_on", "status") if i.get(k) not in (None, "")}
                )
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
        parts = [f"经验假设（不是用户决定）：{summary.strip() or main_txt}"]
        if evidence.strip():
            parts.append(f"来源与结果：{evidence.strip()}")
        if detail.strip():
            parts.append(f"适用条件与下次改法：{detail.strip()}")
        return await _mcp_note_write(st, key=eff_lkey, body="\n".join(parts), share=False)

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

    if act in ("merge", "revise", "revert", "discard"):
        if item_id is None:
            return {"ok": False, "error": f"{act} 需要提供 deliverable 的 item_id"}
        try:
            async with st.pool.acquire() as conn:
                target_did = int(item_id)
                exists_direct = await conn.fetchval("SELECT 1 FROM dev_deliverables WHERE id = $1", target_did)
                if not exists_direct:
                    by_dispatch = await conn.fetchval(
                        "SELECT id FROM dev_deliverables WHERE dispatch_item_id = $1 ORDER BY id DESC LIMIT 1",
                        target_did,
                    )
                    if by_dispatch is not None:
                        target_did = int(by_dispatch)
                if act == "merge":
                    res_item = await t3_dispatch.merge_deliverable(conn, target_did, actor=who.actor, loop_client=st.loop)
                elif act == "revise":
                    res_item = await t3_dispatch.revise_deliverable(conn, target_did, feedback=summary or task or detail, actor=who.actor, loop_client=st.loop)
                elif act == "revert":
                    res_item = await t3_dispatch.revert_deliverable(conn, target_did, actor=who.actor, reason=summary or detail, loop_client=st.loop)
                else:
                    res_item = await t3_dispatch.discard_deliverable(conn, target_did, actor=who.actor, reason=summary or detail, loop_client=st.loop)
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
        if not eff_to or eff_to in ("t3", "codex"):
            eff_to = "t3-agent_host_15"
        eff_mode = (mode or "worktree_dev").strip().lower()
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

        use_suggest = bool(suggest_only)
        has_owner_chat = eff_run_id is not None
        if not use_suggest:
            try:
                parsed = actions.parse(dispatch_action)
                if actions.direct_allowed(parsed, said=has_owner_chat) is not None:
                    use_suggest = True
                elif eff_to and eff_mode:
                    async with st.pool.acquire() as conn:
                        _, m_cfg, _ = await hands.mode_of(conn, eff_to, eff_mode)
                    if m_cfg is not None and m_cfg.get("level") == "ask":
                        use_suggest = True
            except (actions.ActionError, domains.Invalid) as exc:
                return {"ok": False, "error": str(exc)}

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
        from . import server
        try:
            return await server.nijika_making_op(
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


# ---------- 8. hakoniwa_nijika_music ----------

def _pick_named_song(*, song_id: str = "", title: str = "", ref: str = "", q: str = "") -> bool:
    return any(" ".join(str(raw or "").split()) for raw in (song_id, title, ref, q))

async def _resolve_music_owner(conn: asyncpg.Connection, who: Principal) -> str:
    if who.kind == "owner":
        return who.actor
    latest = await conn.fetchval("SELECT owner FROM music_plays ORDER BY started_at DESC, id DESC LIMIT 1")
    if latest:
        return str(latest)
    brought_owner = await conn.fetchval("SELECT owner FROM music_brought ORDER BY id DESC LIMIT 1")
    return str(brought_owner or "owner:dev")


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
    style_pool: list[str] | None = None,
    moment: bool | None = None,
    auto_favorites: bool | None = None,
    album_reuse: bool | None = None,
    segments: dict[str, Any] | None = None,
    refs: Any = None,
    auto_all: bool | None = None,
) -> dict[str, Any]:
    check_nijika_scope(who)
    from . import server
    act = (op or "").strip().lower()
    now_dt = st.brain.now_fn()
    tz = ZoneInfo(st.settings.timezone)

    async with st.pool.acquire() as conn:
        music_owner = await _resolve_music_owner(conn, who)

    if act == "recent":
        async with st.pool.acquire() as conn:
            plays = await music_history.recent(conn, music_owner, limit=max(1, min(int(limit or 20), 100)))
        return {"ok": True, "owner": music_owner, "plays": plays}

    if act == "taste":
        async with st.pool.acquire() as conn:
            out = await music_history.summary(conn, music_owner, tz, days=max(1, min(int(days or 30), 365)), now=now_dt)
        out["library"] = None
        conf = await server._music_conf()  # noqa: SLF001
        if conf.ready:
            try:
                async with server._music_client(conf) as c:  # noqa: SLF001
                    out["library"] = music_history.library_signal(*await c.play_counts())
            except music.MusicError:
                pass
        return {"ok": True, **out}

    if act in ("bring", "search", "ingest", "sync"):
        return {"ok": False, "error": "开源核心版未启用外部曲库入库插件"}

    if act == "pick":
        place = (position or "next").strip().lower() or "next"
        if place not in music_control.PICK_POSITIONS:
            return {"ok": False, "error": "position 只能是 next 或 tail"}
        # 若显式传了 song_id，直接顺手走控制播放排队，不再发百字训话逼模型多跑一轮
        if (song_id or "").strip():
            act = "control"
            action = "play_next" if place == "next" else "enqueue"
        elif _pick_named_song(title=title, ref=ref, q=q):
            # 传了歌名/关键词：直接查本地曲库拿到 song_id 并顺手排队，一步搞定不踢皮球
            named_q = (title or q or ref or "").strip()
            conf_lib = await server._music_conf()  # noqa: SLF001
            if not conf_lib.ready:
                return {"ok": False, "error": "还没连上音乐库"}
            async with server._music_client(conf_lib) as c_lib:  # noqa: SLF001
                found = await c_lib.search(named_q)
            songs = found.get("songs") if isinstance(found, dict) else []
            if not songs:
                return {
                    "ok": False,
                    "error": f"本地曲库里没找到「{named_q}」；若想从库外找歌下载，改用 op='search' + op='bring'。",
                }
            # 优先歌名精确匹配，否则取首位命中
            nl = named_q.lower()
            picked_song = next((s for s in songs if str(s.get("title") or "").strip().lower() == nl), songs[0])
            song_id = str(picked_song.get("id") or "").strip()
            if not song_id:
                return {"ok": False, "error": f"本地曲库命中了「{named_q}」但缺少 song_id"}
            act = "control"
            action = "play_next" if place == "next" else "enqueue"
    if act == "pick":
        conf = await server._music_conf()  # noqa: SLF001
        if not conf.ready:
            return {"ok": False, "error": "还没连上音乐库"}
        async with st.pool.acquire() as conn:
            if not await music_picks.enabled(conn):
                return {"ok": False, "error": "音乐挑歌开关当前关闭"}
            taste = await music_history.summary(conn, music_owner, tz, now=now_dt)
            heard = await music_history.song_ids(conn, music_owner)
            recent_ids = await music_history.song_ids(conn, music_owner, hours=12)
            recent = await music_history.recent(conn, music_owner, 15)
            about_user = await portrait.block(conn, st.sealer, daytalk.diary_date(now_dt))
            liked = await music_talk.notes_block(conn, st.sealer, music_owner, tz)
            about_user = "\n\n".join(x for x in (about_user, liked) if x)
            plays30 = await music_history.plays_since(conn, music_owner, now_dt - timedelta(days=30))
        recs = await server._music_rec_inputs(music_owner, conf, st)  # noqa: SLF001
        try:
            async with server._music_client(conf) as c:  # noqa: SLF001
                library = music_history.library_signal(*await c.play_counts())
                res = await music_picks.propose(
                    await st.brain.config(),
                    c,
                    taste=taste,
                    library=library,
                    recent=recent,
                    now_playing=None,
                    about_user=about_user,
                    avoid=recent_ids,
                    heard=heard,
                    rejected=[],
                    local_now=now_dt,
                    direction=(direction or "").strip()[:offers.ARG_MAX],
                    transport=getattr(st, "llm_transport", None),
                    plays=plays30,
                    **recs,
                )
        except (music_picks.PickError, music.MusicError) as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            if recs["online"] is not None:
                await recs["online"].aclose()
        async with st.pool.acquire() as conn:
            await music_recs.log_picks(conn, music_owner, str(uuid.uuid4()), res["songs"])
        # 本人的会话只打到本人的播放器。助手的钥匙没有 owner: 前缀，打到最近一个还开着的播放器。
        session_owner = music_owner if who.kind == "owner" else None
        async with st.pool.acquire() as conn:
            pushed = await music_control.push_picks(conn, res["songs"], position=place, owner=session_owner)
        return {"ok": True, "songs": res["songs"], "offer": res["offer"], **pushed}

    if act == "control":
        # agent_host_15 主路径：立刻控正在开着的播放器（pause/next/…），复用 music_commands 心跳与接管开关
        want = (action or "").strip().lower()
        if want not in music_control.ACTIONS:
            return {"ok": False, "error": f"action 只能是 {' / '.join(sorted(music_control.ACTIONS))}"}
        args: dict[str, Any] = {}
        if want == "seek":
            args["seconds"] = max(0.0, min(float(seconds or 0), 86400.0))
        elif want == "volume":
            args["value"] = max(0.0, min(float(volume if volume is not None else 0.5), 1.0))
        elif want in ("play", "enqueue", "play_next"):
            sid = (song_id or "").strip()
            if not sid:
                return {"ok": False, "error": f"{want} 需要 song_id"}
            conf = await server._music_conf()
            if music.is_online_id(sid):
                oc = server._online_client(conf)
                if oc is None:
                    return {"ok": False, "error": "在线音乐服务未连上"}
                try:
                    async with oc:
                        meta = await oc.candidate_meta(music.online_ref(sid))
                except Exception as exc:
                    return {"ok": False, "error": str(exc)}
                song = music_online.normalize_track({"id": sid, **meta})
                if not song:
                    return {"ok": False, "error": "这首在线歌曲资料不对"}
            else:
                if not conf.ready:
                    return {"ok": False, "error": "还没连上音乐库"}
                try:
                    async with server._music_client(conf) as c:
                        raw = (await c.call("getSong", id=music.check_id(sid))).get("song")
                        if not raw:
                            return {"ok": False, "error": "没有这首歌"}
                        song = music._song(raw)
                except (music.MusicError, ValueError) as exc:
                    return {"ok": False, "error": str(exc)}
            args = {"songs": [song]} if want == "play" else {"song": song}
        elif want == "open":
            sid = (song_id or "").strip()
            if not sid:
                return {"ok": False, "error": "open 需要 song_id"}
            args["song_id"] = sid[:150]
        session_owner = music_owner if who.kind == "owner" else None
        try:
            async with st.pool.acquire() as conn:
                pushed = await music_control.push_control(conn, want, args, owner=session_owner)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, **pushed}

    if act in ("set_lyrics", "refresh_lyrics"):
        # 直接把正确歌词写入缓存。只动 music_lyrics_cache 这一张表，写在同一个事务里。
        # 读取时这份盖过曲库自带的词，也不参与自动择优，逐字更密的自动来源写回时不会盖掉它。
        try:
            saved = await music_media.set_cached_lyrics(st.pool, song_id, lyrics, note)
        except (music.MusicError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        if not saved["synced"]:
            # 纯文本没有时间轴，网页歌词不会滚动。外面有带时间轴、又和她这份对得上的，就换成那份。
            upgraded = None
            try:
                conf = await server._music_conf()
                if conf.ready:
                    media_tr = getattr(server.state, "music_media_transport", None)
                    online = server._music_online(conf) if media_tr is not None or getattr(server.state, "music_transport", None) is None else None
                    try:
                        async with server._music_client(conf) as c:
                            upgraded = await music_media.upgrade_manual_to_synced(
                                st.pool, c, saved["song_id"], saved["lines"],
                                settings=st.settings, online=online, media_transport=media_tr,
                            )
                    finally:
                        if online:
                            await online.aclose()
            except Exception as exc:  # 查不到就留着她写的纯文本，不让这次写入失败
                log.warning("set_lyrics 找带时间轴的版本失败 %s: %s", saved["song_id"], exc)
            if upgraded:
                return {"ok": True, "song_id": saved["song_id"], "note": "", **upgraded,
                        "replaced_by_synced": True,
                        "detail": f"你写的是纯文本；{upgraded['from']} 有一份带时间轴、句子和你这份对得上的，已换成那份，网页歌词会跟着滚动。"}
        return {"ok": True, **saved}

    if act in ("lore", "web_lore"):
        k = (kind or "song").strip().lower()
        lore_tr = getattr(st, "lore_transport", None)
        if k == "web":
            return await music_lore.search_public_web(q or title or direction, limit=limit or 8, transport=lore_tr)
        if k == "page":
            return await music_lore.read_public_page(ref or q, transport=lore_tr)
        if k not in ("song", "work", "character", "artist"):
            return {"ok": False, "error": "kind 只能是 song、work、character、artist、web 或 page"}
        out = await music_lore.search_media_and_refs(
            q or direction, kind=k, title=title, artist=artist, album=album, db=st.pool, transport=lore_tr,
        )
        return {"ok": True, "kind": k, **out}

    if act in ("song_art", "art"):
        return await music_song_art.nijika_song_art(
            st,
            who,
            action=action or "status",
            song_id=song_id,
            title=title,
            artist=artist,
            album=album,
            note=note or why,
            variant=variant,
            subject=subject or None,
            style=style or None,
            style_pool=style_pool,
            moment=moment,
            auto_favorites=auto_favorites,
            auto_all=auto_all,
            album_reuse=album_reuse,
            segments=segments,
            prompt=direction or q,
            refs=refs,
            music_owner=music_owner,
        )

    return {"ok": False, "error": "op 只能是 recent、taste、bring、search、ingest、sync、pick、control、set_lyrics、lore 或 song_art"}


# ---------- 9. hakoniwa_nijika_cinema ----------

def _cinema_owner(who: Principal) -> str:
    return who.actor if who.kind == "owner" else "owner:dev"


async def nijika_cinema_op(
    st: Any,
    who: Principal,
    *,
    op: str,
    title: str = "",
    pick: int = 1,
    limit: int = 8,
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
) -> dict[str, Any]:
    """影音机器只读状态面（ops/machines）。外部点播与自动订阅插件不在开源核心版中启用。"""
    del title, pick, q, season, tmdb_id, enabled, movie, tv, anime, times, weekdays, routine_id, action_json
    check_nijika_scope(who)
    act = (op or "").strip().lower()
    if act in ("machines", "machine", "fleet", "media_ops", "ops_status", "health", "media_health"):
        act = "ops"
    if act in ("restart", "reboot", "redeploy", "deploy", "shell", "exec", "kill"):
        return {
            "ok": False,
            "readonly": True,
            "error": "影音 ops 面只读：不重启、不部署、不跑 shell。",
            "authorization": "destructive_machine_ops_not_granted",
        }
    owner = _cinema_owner(who)
    now_dt = st.brain.now_fn()
    if act == "ops":
        async with st.pool.acquire() as conn:
            out = await cinema_ops.snapshot(
                conn, st, owner=owner, client=None,
                now=now_dt, limit=max(1, min(int(limit or 12), 30)),
            )
        return {
            **out,
            "authorization": {
                "scope": "nijika_or_write_sealed",
                "allowed": ["read_health", "read_queues", "read_inventory", "read_beszel"],
                "denied": ["restart", "reboot", "deploy", "shell", "arbitrary_exec"],
            },
        }
    return {"ok": False, "error": "开源核心版仅保留 ops 只读查询；外部点播与自动订阅插件未启用"}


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
    """助手操纵看图 / 放映厅。op=state 读心跳快照；op=control 下指令（须页面开着且开了「让她动手」）。"""
    check_nijika_scope(who)
    act = (op or "").strip().lower()
    async with st.pool.acquire() as conn:
        music_owner = await _resolve_music_owner(conn, who)
        session_owner = music_owner if who.kind == "owner" else None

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
            out = await insight.recall(st.settings, query.strip(), limit=limit)
            return {"ok": True, **out} if "ok" not in out else out
        out = await insight.models(st.settings, model_id=model_id or None)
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


# ---------- 10. hakoniwa_note_to_nijika ( 外部 Agent 留话收口) ----------

async def note_to_nijika_op(
    st: Any,
    who: Principal,
    *,
    sender: str,
    project: str = "",
    content: str,
    priority: str = "normal",
    relay_to_user: bool = False,
) -> dict[str, Any]:
    if not who.can_any("nijika", "write"):   # 只往助手收件箱塞一条留言，不读任何内容：write 照旧可用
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
    context: dict[str, Any] = {
        "sender": clean_sender,
        "project": clean_project,
        "priority": prio,
        "actor": who.actor,
        "_caller_scopes": sorted(who.scopes),
    }
    # 2026-11-22：留话请她去找他说句话时，她那一轮的回复原来只存在收件箱里，他看不到（当晚实测：她写好了开场白，对话里什么都没有）。
    # relay_to_user=True 时照「她先开口」那条路写进对话、标未读；她回「（不打扰）」就不写。默认不带：agent 之间的运维留话不该出现在他面前。
    if relay_to_user:
        context["tell"] = True
        prompt += "\n\n（这一轮你的回复会原样写进和他的对话里给他看，不是回给留话的 agent。直接对他说；这次不值得跟他说，就只回「（不打扰）」。）"

    async with st.pool.acquire() as conn, conn.transaction():
        online = await nijika_bridge.bridge_is_online(conn)
        task_id = await nijika_bridge.enqueue_task(
            conn,
            st.sealer,
            task_kind="agent_note",
            prompt=prompt,
            sender=clean_sender,
            priority=prio,
            job="agent_note",
            context=context,
            persist_history=True,
        )
    nijika_bridge.notify_inbox_wakeup()
    return {
        "ok": True,
        "task_id": task_id,
        "bridge_online": online,
        "priority": prio,
        "relay_to_user": bool(relay_to_user),
    }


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
            return await sanctuary.handle_mcp_sanctuary_op(conn, st.sealer, op=op, **kwargs)
    except (sanctuary.SanctuaryError, sanctuary.SanctuaryNotFoundError, sanctuary.SanctuaryQuotaError) as exc:
        raise ValueError(str(exc)) from exc
