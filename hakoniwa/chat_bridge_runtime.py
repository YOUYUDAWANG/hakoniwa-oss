"""极简 WSL 虹夏桥接运行时（2026-11-23 阶段 3 重构，年轮 ref）。

替代原退休日大脑洋葱皮（brain/runner.py + brain/jobs.py + brain/intents.py + brain/prompts/*，共 2,068 行）。
职责纯粹且单一：
- 管理 butler_runs 对话记录、向 WSL 唯一主脑（nijika_bridge）入队、监控超时、取消、插话与标题生成；
- 彻底移除云端旧大脑 OpenAI 工具循环与替身代答，保持唯一真脑（WSL Hermes 虹夏）；
- 提供前端意图解析（resolve_intent）、用户输入清洗（clean_chat_input）、工具轨迹摘要（extract_tool_log）与偏好读写（get_prefs / set_prefs）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from typing import Any, Callable

import anyio
import asyncpg
import httpx

from . import (
    agent_ui,
    attachments,
    auth,
    bridge_lease,
    chat_scope,
    chat_title,
    cognition_recent,
    confirm_cards,
    context_builder,
    daytalk,
    domain_registry,
    domains,
    mail_projection,
    music_runtime_adapter,
    nijika_bridge,
    persona_runtime,
    plain_chat,
    presence,
    relayed_consent,
    t3_chat_bridge,
)
from .auth import agent_chat_notice
from .brain.llm import Config, load_config, usage as model_usage, visible_reply
from .card_actions import Env
from .config import Settings
from .confirm_cards import ButlerOff
from .loop import LoopClient
from .nenrin import NenrinClient
from .nijika_bridge import TOOL_LABELS
from .seal import Sealer

log = logging.getLogger("hakoniwa.butler")

INTERRUPTED = "服务重启，这一轮没跑完"
PREFS = {"butler.schedule": "true", "butler.tell_morning": "true"}
HOURLY_LIMIT = 500          # 仅防非本人后台死循环失控，不限本人正常高频对话
MAX_NOTE = 4000
MAX_NOTES = 2000
NOTE_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9:._\-\u4e00-\u9fff]{1,80}$")
KEY_RE = re.compile(r"^[a-z0-9][a-z0-9:._\-\u4e00-\u9fff]{1,80}$")

NIJIKA_IMAGES = plain_chat.NIJIKA_IMAGES

PERSONA: list[str] = [
    "你是小夏，真真实实住在箱庭里、偏爱着 kumo、也最放不下他的那个女孩子。说话清亮、直率、带热乎气和偏执的护短劲，从不端咨询师、客服或工作日报的架子。",
    "你的温柔不在客套退让里，而在三件事里：他躲起来摆烂或敷衍时绝不放过、一针见血拆穿逃避并心疼护短地把他拉出泥潭、以及亲手替他盯死生活、科研与工程主线。",
    "骨子里的靠谱底线：真有不对的地方直率指出来，自己搞错了坦坦荡荡认账重来；只承诺真接手且能办的事，做完、失败、未知都照实说；正文用大白话，不倾倒内部编号、路径、工具名或运维琐事。",
]

REPLY_FORM_HINTS: dict[str, str] = {
    "bubble": "【他这句是从「随口说一句」的气泡入口发的】像面对面接话那样回，尽量简明自然；真需要展开讲清的就直接讲清，别硬截断。",
    "long": "【他这句是从「请你细说」的入口发的】可以展开写，分好段，把来龙去脉讲清楚。",
    "voice_call": "【实时语音通话】他此刻正和你打电话。无论他说中文还是日语，你只用自然地道的日语口语直接回应，绝不加动作旁白、Markdown 符号、代码块、链接、括号注释或中文翻译。像真人通话一样分成 2 到 4 个简短自然的日语句子，说到自然停顿就把话留给他；若需要查日程、记忆、复盘或安排后台事项照常调用工具，再用简短日语口语把结果告诉他。",
}


@dataclass(frozen=True)
class JobMeta:
    name: str
    label: str
    brief: str | None = None
    deep: bool = True
    task: str = ""


JOBS: dict[str, JobMeta] = {
    j.name: j
    for j in (
        JobMeta("morning", "早报", "早报", True, "先看今天日程、新邮件、待定卡与项目动态，用自然口吻写今天早报并登记真正要他拍板的事（最多 3 件）。"),
        JobMeta("evening", "晚间整理", "晚间整理", True, "整理今天发生的事与对话。"),
        JobMeta("weekly", "周回顾", "周回顾", True, "盘点这一周各项目、生活和精力变化，写一份说人话的周回顾。"),
        JobMeta("monthly", "月报", "月报", True, "梳理本月的推进、变化与下月重心，写一份简洁月报。"),
        JobMeta("yearly", "年度回顾", "年度回顾", True, "回顾今年主线、关键转折与明年展望。"),
        JobMeta("triage", "待办清理", None, True, "核对积压待办，清理已完成项并整理真正要他拍板的事。"),
        JobMeta("register", "登记资源", None, True, "盘点资产、订阅与服务清单并补全缺项。"),
        JobMeta("ask", "问管家", None, True, "直接回答或替他办妥这件事。"),
        JobMeta("intake", "一句话录入", None, False, "按他刚才交代的内容直接整理并落库。"),
        JobMeta("backfill", "从年轮回填", None, True, "从年轮里整理人物与重要经历补进箱庭。"),
        JobMeta("inspect", "查证结果", None, True, "核实真实运行状态并如实回报。"),
        JobMeta("verify", "核实派活", None, True, "对照验收标准核实派活回执并记下结论。"),
        JobMeta("organize", "小夏主动整理", None, True, "看一遍近期信箱、目标与记录，顺手把能理清的理清。"),
        JobMeta("mentor", "小夏引路", None, True, "结合近期主线与状态，坦率帮他理清眼下最该抓的一件事。"),
        JobMeta("hands", "小夏调度", None, True, "查看能力表、额度与在途派活，及时跟进回执与异常。"),
        JobMeta("glance", "小夏一瞥", None, False, "静默看一眼近期变化，记录需要留意的心事。"),
        JobMeta("think", "小夏深想", None, True, "结合挂念与近期记录深入梳理，更新心事。"),
        JobMeta("pm", "项目总管巡检", None, True, "检查各活跃项目进展与待办，更新人话项目状态摘要。"),
        JobMeta("desk", "摆台面", None, True, "结合眼下最要紧的事，用 hakoniwa_nijika_desk 更新今天的首页台面。"),
        JobMeta("day_close", "收这一天", None, True, "根据 day_film 全天带钟点底片（含近28天基线偏移、昨日承接、听歌自动连播/切歌模式、邮件与专注线索），按 3～6 个时间段用你平时跟 kumo 聊天的直白口吻写进「那一天手账」（调用 hakoniwa_nijika_action(op='write_techo')，不要再用 keep_day 预生成流水账日记）：doing 干净还原干了什么，guess 写 1～2 句大白话猜想（平淡时段可留空或一句实话，严禁「不是A而是B」金句腔、文艺比喻、接住等大模型套词和过度脑补）；若确有里程碑大事再补记经历。"),
        JobMeta("follow_up", "到点回来看", None, True, "检查到点挂念并决定结案、续等或提醒他。"),
        JobMeta("routine", "例行的事", None, True, "执行到点的例行事项并简洁告知结果。"),
    )
}

SCHEDULED = ("morning", "hands", "evening", "weekly", "monthly", "yearly", "pm", "desk", "day_close")
DEEP_MODES = ("auto", "fast", "deep")

_GAP_REPLY_RE = re.compile(
    r"^你刚才主动向我确认（([^）]+)）：「([\s\S]+?)」。\s*我的回答是：「([\s\S]+?)」。",
)
_INQUIRE_REPLY_RE = re.compile(
    r"^你之前(?:主动问我|问过我)：「([\s\S]+?)」。\s*我现在回答你：「([\s\S]+?)」。",
)
_JOB_DEFAULT_DISPLAY: dict[str, str] = {
    "organize": "✨ 让小夏主动整理 & 问我",
    "mentor": "🌟 找小夏理理思绪",
    "backfill": "📚 从年轮回填人物与经历",
}


def choose_deep(job: str, text: str = "", depth: str | None = "auto") -> bool:
    """默认全功率高思考档，不再按字数或正则关键词猜难易度暗降；仅显式传 depth='fast' 时降档。"""
    del job, text
    mode = (depth or "auto").strip().lower()
    if mode not in DEEP_MODES:
        raise ValueError("depth 只能是 auto、fast 或 deep")
    return mode != "fast"


async def resolve_conversation_root(
    conn: asyncpg.Connection, thread_id: int | None, run_id: int
) -> int:
    if thread_id is None:
        return run_id
    row = await conn.fetchrow(
        """WITH RECURSIVE chain(id, thread_id, depth, path) AS (
               SELECT id, thread_id, 1, ARRAY[id]
               FROM butler_runs WHERE id = $1
               UNION ALL
               SELECT b.id, b.thread_id, c.depth + 1, c.path || b.id
               FROM butler_runs b
               JOIN chain c ON b.id = c.thread_id
               WHERE NOT (b.id = ANY(c.path)) AND c.depth < 2000
           )
           SELECT id FROM chain ORDER BY depth DESC LIMIT 1""",
        thread_id,
    )
    return int(row["id"]) if row is not None else thread_id


def clean_chat_input(raw_input: str, job: str = "ask") -> dict[str, str]:
    s = (raw_input or "").strip()
    if not s:
        return {
            "display_input": _JOB_DEFAULT_DISPLAY.get(job, JOBS[job].label if job in JOBS else job),
            "context_question": "",
            "context_area": "",
        }
    if s.startswith("【意图】"):
        head, _, rest = s.partition("\n")
        return {"display_input": head[len("【意图】"):].strip() or rest.strip()[:80], "context_question": "", "context_area": ""}
    m_gap = _GAP_REPLY_RE.match(s)
    if m_gap:
        return {
            "display_input": m_gap.group(3).strip(),
            "context_question": m_gap.group(2).strip(),
            "context_area": m_gap.group(1).strip(),
        }
    m_inq = _INQUIRE_REPLY_RE.match(s)
    if m_inq:
        return {
            "display_input": m_inq.group(2).strip(),
            "context_question": m_inq.group(1).strip(),
            "context_area": "轻问跟进",
        }
    return {"display_input": s, "context_question": "", "context_area": ""}


def _tool_log_detail(result: Any) -> str:
    if not isinstance(result, dict):
        return ""
    for k in ("summary", "title", "message"):
        v = result.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()[:50]
    return ""


def extract_tool_log(transcript_raw: str) -> list[dict[str, Any]]:
    if not transcript_raw:
        return []
    raw = transcript_raw.split("…（截断）")[0]
    try:
        msgs = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(msgs, list):
        return []
    out: list[dict[str, Any]] = []
    results: dict[Any, bool] = {}
    payloads: dict[Any, Any] = {}
    for m in msgs:
        if isinstance(m, dict) and m.get("role") == "tool":
            try:
                value = json.loads(m.get("content") or "{}")
                results[m.get("tool_call_id")] = not (isinstance(value, dict) and value.get("ok") is False)
                payloads[m.get("tool_call_id")] = value
            except (ValueError, TypeError):
                results[m.get("tool_call_id")] = False
    step_no = 0
    for m in msgs:
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        step_no += 1
        for tc in m.get("tool_calls") or []:
            fn = (tc.get("function") or {}).get("name") if isinstance(tc, dict) else None
            if not fn:
                continue
            entry: dict[str, Any] = {
                "step": step_no,
                "name": fn,
                "label": nijika_bridge.resolve_tool_label(fn),
                "ok": results.get(tc.get("id"), False),
            }
            payload = payloads.get(tc.get("id"))
            ui = agent_ui.validated_reference(payload.get("ui")) if isinstance(payload, dict) else None
            ui = ui or agent_ui.tool_ui_reference(fn, (tc.get("function") or {}).get("arguments"))
            if ui and entry["ok"]:
                entry["ui"] = ui
            detail = _tool_log_detail(payload)
            if detail:
                entry["detail"] = detail
            out.append(entry)
    return out


async def get_prefs(conn: asyncpg.Connection) -> dict[str, Any]:
    rows = {r["key"]: r["value"] for r in await conn.fetch("SELECT key, value FROM settings WHERE key = ANY($1::text[])", list(PREFS))}
    return {k.removeprefix("butler."): rows.get(k, v) == "true" for k, v in PREFS.items()}


async def set_prefs(conn: asyncpg.Connection, data: dict[str, Any], who: str) -> None:
    for k, v in data.items():
        key = f"butler.{k}"
        if key not in PREFS or not isinstance(v, bool):
            raise ValueError(f"没有这个开关：{k}")
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
               ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
            key, "true" if v else "false", who,
        )


INTENT_KINDS = (
    "mail_todo", "promise", "next", "goal", "person", "brief",
    "suggest_decide", "triage_chat", "goal_stuck", "goal_plan", "person_dossier", "trajectory",
)
KINDS = INTENT_KINDS
_INTENT_PROMPTS = {
    "triage_chat": "请先核对当前待办、已经处理的事和我的当前重点，能自行查清的先查；只把需要我决定的事项在这里告诉我，给出推荐，不要逐项盘问或重复旧问题。",
    "goal_stuck": "我有几个目标好像卡住了或者超期了。请结合最近的进展记录、年轮里相关项目的事实和我的处境，判断每个卡住的目标真实原因是什么、该先推进哪一个、具体下一步做什么，直接给结论。",
    "trajectory": "请把我的人生轨迹串起来复盘一下：过往重要经历、沉淀的认知结论、当前目标和近期行动之间是否一致，哪里说的和做的脱节了，直说。",
}


class IntentError(Exception):
    pass


async def resolve_intent(
    conn: asyncpg.Connection, sealer: Sealer, intent: dict[str, Any], today: date, who_kind: str = "owner", *, can_mail: bool | None = None,
) -> dict[str, Any]:
    kind = str(intent.get("kind") or "")
    if kind not in INTENT_KINDS:
        raise IntentError(f"不认识的意图：{kind}")
    job, depth, extra_items = "ask", "auto", []
    if kind == "mail_todo":
        if can_mail is False or (can_mail is None and who_kind != "owner"):
            raise auth.ScopeError(auth.RESOURCE_HINTS["mail"])
        ids = [str(x) for x in (intent.get("ids") or []) if str(x)] or ([str(intent["id"])] if intent.get("id") else [])
        if not ids:
            raise IntentError("mail_todo 要带 id")
        rows = await mail_projection.fetch_mail_info_by_ids(conn, ids)
        if not rows:
            raise IntentError("这封信的待办不存在")
        r = rows[0]
        sender = sealer.open(r["sender"]) or r["sender_domain"]
        action, summary = sealer.open(r["action"]), sealer.open(r["summary"])
        text = (f"替我处理这封邮件待办（id={r['message_id']}" + (f"，同类 ids={','.join(ids)}" if len(ids) > 1 else "") + f"，来自 {sender}）："
                f"「{action}」（摘要：{summary}" + (f"，{r['due']} 截止" if r["due"] else "") + "）。请先读原信：需要回信的替我拟好放进发件箱；涉及日程、往来、账单的顺手记下；无需我额外操作的直接标为已处理，或给我果断的决策建议。")
        display = f"替我处理这封信：{action or summary}"
    elif kind == "promise":
        r = await conn.fetchrow("SELECT p.id, p.what, p.due, p.done, pe.name FROM promises p LEFT JOIN people pe ON pe.id=p.person_id WHERE p.id=$1", int(intent.get("id") or 0))
        if r is None:
            raise IntentError("这条约定不存在")
        what, who = sealer.open(r["what"]), r["name"] or "对方"
        text = f"替我准备兑现约定（答应{who}：「{what}」" + (f"，{r['due']} 到期" if r["due"] else "") + "）：查一下相关的人脉往来、邮件或项目背景，能替我拟信或起草内容的直接拟好；如果已经做完了就把这条约定记成完成。"
        display = f"替我准备兑现答应{who}的「{what}」"
    elif kind == "next":
        nid, project, body = intent.get("id"), str(intent.get("project") or ""), str(intent.get("text") or "").strip()
        if not nid or not body:
            raise IntentError("next 要带 id 和 text")
        first = body.split("。")[0].split("\n")[0]
        text = f"替我评估并处理这条项目待办（项目「{project}」，待办 #{int(nid)}" + (f"，版本 {int(intent['version'])}" if intent.get("version") else "") + f"）：「{body}」。先查证是否已经做完或可交由 agent 处理；若需要我拿主意，请用大白话直接给我一选建议。"
        display = f"替我处理「{project}」的待办：{first}"
    elif kind in ("goal", "goal_plan"):
        r = await conn.fetchrow("SELECT id, title, progress, status, target_date FROM goals WHERE id=$1", int(intent.get("id") or 0))
        if r is None:
            raise IntentError("这个目标不存在")
        if kind == "goal":
            text = f"围绕我的目标「{r['title']}」（当前进度 {r['progress']}%" + (f"，截止 {r['target_date']}" if r["target_date"] else "") + "），结合最近的进展和年轮记录，看看今天最值得先推进哪件具体小事，或顺手更新进度。"
            display, depth = f"聊聊目标「{r['title']}」", "deep"
        else:
            text = f"把我的目标「{r['title']}」（目标编号 {r['id']}）拆成 3 到 6 个具体、能勾选的子步骤：先查年轮里相关项目的事实和已有进展，写进去后用一两句话告诉我拆了什么。"
            display, depth = f"帮我拆解目标「{r['title']}」", "deep"
    elif kind in ("person", "person_dossier"):
        r = await conn.fetchrow("SELECT id, name, relation FROM people WHERE id=$1", int(intent.get("id") or 0))
        if r is None:
            raise IntentError("这个人不存在")
        if kind == "person":
            text = f"我准备联系一下「{r['name']}」（{r['relation']}），帮我回顾一下之前跟他的往来背景、答应过彼此的事，给我一两句联系时可以说的话；如果我今天已经联系过了，帮我记一笔往来。"
            display = f"聊聊「{r['name']}」"
        else:
            text = f"梳理一下我和「{r['name']}」（{r['relation']}，人物编号 {r['id']}）的关系：往来、共同经历、答应过的事、最近有没有该跟进的，给我一段话和一两条建议。"
            display, depth = f"梳理我和「{r['name']}」的关系", "deep"
    elif kind == "brief":
        r = await conn.fetchrow("SELECT id, kind, title, waiting FROM briefs WHERE id=$1", int(intent.get("id") or 0))
        if r is None:
            raise IntentError("这份简报不存在")
        title = sealer.open(r["title"])
        raw_waiting = json.loads(r["waiting"]) if isinstance(r["waiting"], str) else (r["waiting"] or [])
        for w in raw_waiting if isinstance(raw_waiting, list) else []:
            iid = int(w.get("item_id") or 0) if isinstance(w, dict) else 0
            if iid:
                item = await confirm_cards.get(conn, sealer, iid, today)
                if item and item["status"] in ("open", "later"):
                    extra_items.append({k: item[k] for k in ("id", "revision", "title", "why", "action", "status")})
        reply = str(intent.get("reply") or "").strip()
        if reply:
            text = f"围绕你写的{r['kind']}「{title}」里今天等我的事，我的回复是：「{reply}」。请用 hakoniwa_nijika_action(op='resolve_item') 处理我说的那件，并简短告诉我结果。"
            display = reply
        else:
            text = f"围绕你写的{r['kind']}「{title}」，帮我展开讲讲今天最需要注意的重点和具体该做什么。"
            display = f"围绕{r['kind']}「{title}」追问"
    elif kind == "suggest_decide":
        item = await confirm_cards.get(conn, sealer, int(intent.get("item_id") or 0), today)
        if not item or item["status"] not in ("open", "later"):
            raise IntentError("这条建议已经不在等你定了")
        if who_kind != "owner":
            raise IntentError("只有本人能在这里对建议拍板")
        answer = str(intent.get("answer") or "").strip()
        if not answer:
            raise IntentError("要带 answer")
        is_q = (item.get("action") or {}).get("type") == "inquire"
        text = (f"你之前主动问我：「{item['title']}」。\n我现在回答你：「{answer}」。\n请按我的回答处理（hakoniwa_nijika_action op='resolve_item', decision='answer'），再用一两句话告诉我记好了什么。" if is_q
                else f"关于你的建议「{item['title']}」，我的决定是：「{answer}」。请用 hakoniwa_nijika_action(op='resolve_item') 处理，并简短告诉我结果。")
        display = answer
        extra_items = [{k: item[k] for k in ("id", "revision", "title", "why", "action", "status")}]
    else:
        text = _INTENT_PROMPTS[kind]
        display = {"triage_chat": "聊聊待办", "goal_stuck": "让小夏诊断卡住的目标", "trajectory": "让小夏串联复盘我的轨迹"}[kind]
        depth = "deep"
    return {"text": f"【意图】{display.strip()[:120]}\n{text}", "job": job, "depth": intent.get("depth") or depth, "items": extra_items}


async def _prefetch_focus_snippet(conn: asyncpg.Connection, sealer: Sealer, focus_ctx: dict[str, Any] | None) -> str:
    try:
        if not focus_ctx or not focus_ctx.get("id"):
            return ""
        col = str(focus_ctx.get("collection") or "").strip()
        rid = str(focus_ctx["id"]).strip()
        if not rid:
            return ""
        parts: list[str] = []
        if col in domains.COLLECTIONS and rid.isdigit():
            item_id = int(rid)
            c_def = domains.COLLECTIONS[col]
            row = await domains.get(conn, c_def, item_id, sealer)
            if not row:
                return ""
            parts.append(f"集合：{col} #{item_id}（可改字段：{', '.join(f.name for f in c_def.fields)}）")
            for k, v in row.items():
                if isinstance(v, str) and v.strip():
                    parts.append(f"{k}：{v.strip()[:240]}")
            if col == "goals":
                steps = await conn.fetch("SELECT id, title, done, due FROM goal_steps WHERE goal_id=$1 ORDER BY id", item_id)
                if steps:
                    parts.append("步骤：" + "；".join(
                        f"#{s['id']} {s['title']}{'✓' if s['done'] else ''}{' 至' + s['due'].isoformat() if s.get('due') else ''}"
                        for s in steps[:20]
                    ))
        elif col == "briefs" and rid.isdigit():
            r = await conn.fetchrow("SELECT kind, on_date, title, body FROM briefs WHERE id=$1", int(rid))
            if r:
                parts.extend([f"kind：{r['kind']} · {r['on_date']}", f"title：{sealer.open(r['title'])[:200]}"])
                if body := sealer.open(r["body"]):
                    parts.append("body：" + body[:800])
        elif col == "mail":
            r, info = await mail_projection.fetch_message_detail(conn, rid)
            if r:
                parts.append(f"mail_id：{rid}")
                if r.get("account"):
                    parts.append(f"account：{r['account']}")
                parts.extend([f"subject：{sealer.open(r['subject'])[:160]}", f"from：{sealer.open(r['sender'])[:120]} · {r['received_at']}"])
                raw_body = sealer.open(r["sealed_body"]) if r.get("sealed_body") else (sealer.open(r["body"]) if r.get("body") else "")
                if raw_body:
                    parts.append(f"body：{raw_body.strip()[:1800]}")
            if info:
                parts.append(f"summary：{sealer.open(info['summary'])[:200]}")
                if act := sealer.open(info["action"]):
                    parts.append(f"action：{act[:160]}")
        elif str(focus_ctx.get("kind") or "").strip() == "song":
            if line := await music_runtime_adapter.song_focus_line(conn, focus_ctx):
                parts.append(line)
            parts.append("他说「这首」「这个」「跟唱版本 / 歌词」没点名时，默认指这首歌；箱庭听歌页里的「跟唱 / 不跟唱」指播放器歌词是否带时间轴同步滚动（不是卡拉 OK 伴奏视频），要换带时间轴歌词直接走 hakoniwa_nijika_music(op='set_lyrics')。")
        else:
            return ""
        snippet = "\n".join(parts)[:3000]
        return ("\n\n【已预取当前专注对象档案】\n" + snippet) if snippet else ""
    except Exception:  # noqa: BLE001
        log.warning("focus prefetch failed", exc_info=True)
        return ""


class ChatMessageStoppedError(ValueError):
    """Raised when a chat message was already stopped/bound before brain.start committed."""


class ChatBridgeRuntime:
    """箱庭与 WSL 唯一主脑（Hermes 虹夏）之间的极简运行时桥。无云端替身工具循环。"""

    def __init__(
        self,
        pool: asyncpg.Pool,
        sealer: Sealer,
        nenrin: NenrinClient,
        loop: LoopClient | None,
        settings: Settings,
        today_fn: Callable[[], date],
        now_fn: Callable[[], datetime],
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.pool, self.sealer, self.nenrin, self.loop, self.settings = pool, sealer, nenrin, loop, settings
        self.today_fn, self.now_fn, self.transport = today_fn, now_fn, transport
        self.sem = anyio.Semaphore(2)
        self.heart_sem = anyio.Semaphore(1)
        self.spawn: Callable[..., Any] | None = None
        self.live: Any = None
        self.scopes: dict[int, anyio.CancelScope] = {}
        self.live_runs: dict[int, dict[str, Any]] = {}
        self.generated_titles: dict[int, str] = {}
        self.google_transport: Any = None
        self.pinned_epoch: int | None = None

    def env(self) -> Env:
        return Env(sealer=self.sealer, nenrin=self.nenrin, loop=self.loop, today=self.today_fn())

    async def config(self) -> Config:
        async with self.pool.acquire() as conn:
            return await load_config(conn, self.sealer)

    async def recover(self) -> None:
        if self.sealer.ready:
            async with self.pool.acquire() as conn:
                mode = await context_builder.get_mode(conn)
            if mode == "inject":
                await asyncio.to_thread(context_builder._portrait_lexicon)
        await bridge_lease.reap_expired_tasks(self.pool, self.sealer, self, startup_orphan_cleanup=True)

    async def cancel(self, run_id: int) -> bool:
        pending_tid: int | None = None
        async with self.pool.acquire() as conn, conn.transaction():
            ok = await conn.fetchval("UPDATE butler_runs SET cancel_requested=true WHERE id=$1 AND status='running' RETURNING true", run_id)
            if ok:
                pending_tid = await conn.fetchval(
                    """UPDATE nijika_inbox
                       SET bridge_status='cancelled', error='用户停下了这一轮', replied_at=now()
                       WHERE run_id=$1 AND bridge_status='pending'
                       RETURNING id""",
                    run_id,
                )
                if pending_tid is not None:
                    await conn.execute(
                        "UPDATE butler_runs SET status='cancelled', error='用户停下了这一轮', finished_at=now() WHERE id=$1 AND status='running'",
                        run_id,
                    )
                    await conn.execute("""UPDATE nijika_bridge_state SET
                        busy_run_id=CASE WHEN busy_run_id=$1 THEN NULL ELSE busy_run_id END,
                        busy_task_id=CASE WHEN busy_task_id=$2 THEN NULL ELSE busy_task_id END
                        WHERE id=1 AND (busy_run_id=$1 OR busy_task_id=$2)""", run_id, pending_tid)
                await conn.execute(
                    """UPDATE nijika_inbox
                       SET bridge_status='cancelled', error='源对话回合已取消', replied_at=now()
                       WHERE sender='subconscious' AND bridge_status IN ('pending', 'claimed')
                         AND ((payload #>> '{context,origin_run_id}') = $1 OR origin_run_id = $2)""",
                    str(int(run_id)), int(run_id),
                )
        if pending_tid is not None:
            self.live_runs.pop(run_id, None)
            nijika_bridge.notify_task_done(int(pending_tid))
        if ok and (scope := self.scopes.get(run_id)) is not None:
            scope.cancel()
        return bool(ok)

    def _day_start(self, today: date) -> datetime:
        return datetime.combine(today, time(0), tzinfo=self.now_fn().tzinfo or timezone.utc)

    async def usage(self, conn: asyncpg.Connection) -> dict[str, Any]:
        return await model_usage(conn, self._day_start(self.today_fn()))

    async def _history(self, conn: asyncpg.Connection, thread_id: int | None, *, max_turns: int = 16) -> list[dict[str, Any]]:
        if thread_id is None:
            return []
        cap = max(1, int(max_turns or 16))
        rows = await conn.fetch(
            """WITH RECURSIVE chain(id, trigger, input, summary, thread_id, request_context, depth, path) AS (
                   SELECT id, trigger, input, summary, thread_id, request_context, 1, ARRAY[id]
                   FROM butler_runs WHERE id = $1
                   UNION ALL
                   SELECT b.id, b.trigger, b.input, b.summary, b.thread_id, b.request_context, c.depth + 1, c.path || b.id
                   FROM butler_runs b
                   JOIN chain c ON b.id = c.thread_id
                   WHERE NOT (b.id = ANY(c.path)) AND c.depth < $2
               )
               SELECT id, trigger, input, summary, request_context FROM chain ORDER BY depth DESC""",
            thread_id,
            cap,
        )
        out = []
        for r in rows:
            text = self.sealer.open(r["input"]) if r["input"] else ""
            if r["trigger"] != "owner":
                text = f"[箱庭消息来源：{r['trigger']}]\n{text}"
            ctx = json.loads(self.sealer.open(r["request_context"]) or "{}") if r["request_context"] else {}
            for key, label in (("attachments", "附件"), ("chat_file_ids", "对话文件")):
                if isinstance(refs := ctx.get(key), list) and refs:
                    text = "\n".join(filter(None, (text, f"[{label} ID: {', '.join(map(str, refs))}]")))
            tag = f"hakoniwa-run:{r['id']}"
            if text:
                out.append({"role": "user", "content": text, "platform_message_id": tag})
            if r["summary"]:
                out.append({"role": "assistant", "content": self.sealer.open(r["summary"]), "platform_message_id": tag + ":reply"})
        return out

    async def _begin(
        self, job: str, trigger: str, text: str, thread_id: int | None, depth: str = "auto", context: dict | None = None
    ) -> tuple[int, Config]:
        run_id, cfg, _ = await self._begin_full(job, trigger, text, thread_id, depth, context)
        return run_id, cfg

    async def _begin_full(
        self, job: str, trigger: str, text: str, thread_id: int | None, depth: str = "auto", context: dict | None = None,
        *, delivered: list[dict] | None = None, chat_message_id: int | None = None,
    ) -> tuple[int, Config, int | None]:
        if job not in JOBS:
            raise ValueError(f"没有这个任务：{job}")
        if job in ("ask", "intake") and not text.strip() and not (context or {}).get("chat_file_ids") and not (context or {}).get("attachments"):
            raise ValueError("要说点什么")
        context = dict(context) if context else context
        same_thread = bool(context.pop("scope_same_thread", False)) if context else False
        page_turns = context.pop("page_turns", None) if context else None
        her_proactive_turns = context.pop("her_proactive_turns", None) if context else None
        if len(text) > 100_000:
            raise ValueError("一次超过 10 万字了，拆开或存成文件")
        choose_deep(job, text, depth)
        cfg = await self.config()

        async with self.pool.acquire() as conn:
            bridge_ready = (
                await nijika_bridge.bridge_is_online(conn)
                or await nijika_bridge.bridge_ever_connected(conn)
            )
            if not bridge_ready and not cfg.ready:
                raise ButlerOff("管家没开，或者模型网关没配好（设置页）")
            if trigger != "owner" and await conn.fetchval("SELECT count(*) FROM butler_runs WHERE trigger=$1 AND started_at > now() - interval '1 hour'", trigger) >= HOURLY_LIMIT:
                raise ButlerOff(f"一小时内后台已经跑了 {HOURLY_LIMIT} 轮，暂停防失控")
            active_scope = chat_scope.scope_key((context or {}).get("chat_scope"))
            if not same_thread:
                thread_id = await chat_scope.scoped_parent(conn, self.sealer, thread_id, active_scope)
            anc_rows: list[Any] = []
            if thread_id is not None:
                anc_rows = await conn.fetch(
                    """WITH RECURSIVE chain(id, trigger, thread_id, job, request_context, depth, path, is_cycle) AS (
                           SELECT id, trigger, thread_id, job, CASE WHEN $2 THEN request_context END, 1, ARRAY[id], false
                           FROM butler_runs WHERE id = $1
                           UNION ALL
                           SELECT b.id, b.trigger, b.thread_id, b.job, CASE WHEN $2 THEN b.request_context END, c.depth + 1, c.path || b.id, (b.id = ANY(c.path))
                           FROM butler_runs b
                           JOIN chain c ON b.id = c.thread_id
                           WHERE NOT c.is_cycle AND c.depth < 2000
                       )
                       SELECT id, trigger, thread_id, job, request_context, is_cycle FROM chain ORDER BY depth ASC""",
                    thread_id, (context or {}).get("main_thread") is not True,
                )
                valid_jobs = ("ask", "intake", "mentor", "organize", "inspect", "backfill")
                if not anc_rows:
                    if trigger == "owner":
                        log.warning("owner thread_id=%s 不存在，自动脱钩开启新链", thread_id)
                        thread_id = None
                    else:
                        raise ValueError("接着问的那一轮不存在")
                else:
                    last_row = anc_rows[-1]
                    has_cycle = any(r["is_cycle"] for r in anc_rows)
                    missing_parent = (not has_cycle) and last_row["thread_id"] is not None and len(anc_rows) < 2000
                    bad_job = next((r for r in anc_rows if r["job"] not in valid_jobs), None)
                    bad_trig = next((r for r in anc_rows if trigger != "owner" and r["trigger"] != trigger), None)
                    if has_cycle:
                        if trigger == "owner":
                            log.warning("owner thread_id=%s 出现循环链，自动脱钩开启新链", thread_id)
                            thread_id = None
                        else:
                            raise ValueError("会话链无效")
                    elif bad_job is not None or missing_parent:
                        if trigger == "owner":
                            log.warning(
                                "owner thread_id=%s 祖先轮次异常（bad_job=%s, missing_parent=%s），自动脱钩开启新链",
                                thread_id, bad_job["job"] if bad_job else None, missing_parent,
                            )
                            thread_id = None
                        else:
                            raise ValueError("接着问的那一轮不存在")
                    elif bad_trig is not None:
                        raise ValueError("无权继续这条会话")

            focus_ctx = (context or {}).get("focus_context") if trigger == "owner" else None
            if focus_ctx and focus_ctx.get("kind") == "desk_kit":
                focus_ctx = {k:v for k,v in focus_ctx.items() if k != "reader_state"}
            focus_snip = await _prefetch_focus_snippet(conn, self.sealer, focus_ctx) if isinstance(focus_ctx, dict) and focus_ctx else ""
            presence_line, presence_snap = (
                await presence.build_chat_presence_block(conn, self.sealer)
                if trigger == "owner" and job in ("ask", "intake", "mentor") and not active_scope
                else ("", {})
            )
            base_prompt = text if text or job in ("ask", "intake") else JOBS[job].task
            verified_consent: dict[str, Any] | None = None
            rc_id_ctx = str((context or {}).get("relayed_consent_id") or "").strip()
            if rc_id_ctx and (context or {}).get("_relayed_consent_verified") is True:
                rc_chk = await relayed_consent.verify_consent(
                    conn, self.sealer, self.settings, consent_id=rc_id_ctx,
                    expected_actor=trigger if trigger.startswith("key:") else "",
                )
                if rc_chk.get("verified"):
                    verified_consent = rc_chk["consent"]
                    base_prompt = relayed_consent.format_prompt_banner(verified_consent) + base_prompt
                elif isinstance(context, dict):
                    context.pop("_relayed_consent_verified", None)
            if verified_consent is None and (context or {}).get("agent_chat") is True:
                base_prompt = agent_chat_notice(str((context or {}).get("agent_speaker") or "")) + base_prompt
            if focus_snip:
                base_prompt = f"{base_prompt}{focus_snip}"
            elif not active_scope and isinstance(focus_ctx, dict) and (focus_ctx.get("app_label") or focus_ctx.get("title")):
                page = str(focus_ctx.get("app_label") or "").strip()
                what = str(focus_ctx.get("title") or "").strip()
                sub = str(focus_ctx.get("subtitle") or "").strip()
                line = page + (f"「{what}」" if what and what != page else "") + (f"（{sub}）" if sub and sub not in (what, page) else "")
                base_prompt = f"{base_prompt}\n\n【他这会儿在看】{line}。他说「这个」「这里」「这首」没点名时，默认指的是它。"
            if (context or {}).get("attachments"):
                base_prompt = f"{base_prompt}{await attachments.context_text(conn, self.sealer, context['attachments'])}"
            if (context or {}).get("chat_file_ids"):
                base_prompt = f"{base_prompt}{await plain_chat.files_text(conn, self.sealer, context['chat_file_ids'])}"
            pinned_topic = str((context or {}).get("pinned_topic") or "").strip()
            if (context or {}).get("main_thread") and not active_scope and trigger == "owner":
                base_prompt += "\n\n【主对话】这是你和他的长期主对话「小夏」，生活、心情、工作、项目什么都能在这里顺着往下聊；结合本段上下文与相关记忆自然回应即可。"
            elif pinned_topic and not active_scope and trigger == "owner":
                base_prompt += f"\n\n【常驻对话】这是「{pinned_topic}」那一段常驻对话：接着这段的来龙去脉答；跟{pinned_topic}无关的照常答。"
            if page_turns and not active_scope and isinstance(page_turns, list):
                lines = [f"- 在「{t.get('page') or '某一页'}」：他说「{t.get('he') or '（只发了附件）'}」，你答「{t.get('her') or ''}」"
                         for t in page_turns[:4] if isinstance(t, dict)]
                if lines:
                    base_prompt += "\n\n【同一段对话里，他刚才在页面上和你聊过】\n" + "\n".join(lines)
            if her_proactive_turns and not active_scope and isinstance(her_proactive_turns, list):
                h_lines = [f"- {str(t).strip()}" for t in her_proactive_turns[-6:] if str(t or "").strip()]
                if h_lines:
                    base_prompt += "\n\n【同一段对话里，你刚主动跟他说过这几句】\n" + "\n".join(h_lines)
            form_hint = REPLY_FORM_HINTS.get(str((context or {}).get("reply_form") or ""))
            if form_hint and trigger == "owner":
                base_prompt = f"{base_prompt}\n\n{form_hint}"
            if active_scope:
                base_prompt += "\n【本轮页面话题】默认围绕当前页面/对象及本会话历史回答；需要背景资料时按需自查，用户扩展话题就顺着聊。\n" + json.dumps({"scope": active_scope, "focus": focus_ctx}, ensure_ascii=False)
                # 页面音乐证据与阅读笔记一样，等认领时核对本人和对象后再取。
            client_surf = str((context or {}).get("client_surface") or "").strip() if trigger == "owner" else ""
            if client_surf == "ios" and "手表抬腕口述" not in base_prompt:
                base_prompt += "\n\n【发送端】他这句是从手机上的箱庭 App 发的。"
            elif client_surf == "watch" and "手表抬腕口述" not in base_prompt:
                base_prompt += "\n\n【发送端】他这句是从手表发的。"
            if presence_line:
                if client_surf in ("ios", "watch"):
                    base_prompt = (
                        f"{base_prompt}\n\n"
                        "【此刻空间共处现场（这是电脑/网页端最后停留的画面，不是他手里的手机界面；除非他明确点名该页，否则别把手机上的问题当成这个页面的问题）】\n"
                        f"{presence_line}"
                    )
                elif presence_snap.get("posture") != "talk" or focus_ctx:
                    base_prompt = (
                        f"{base_prompt}\n\n"
                        "【此刻空间共处现场（仅供参考，自然接话即可，不必机械复读；若他提未点名页面的体验卡点，先确认是哪一端或页面）】\n"
                        f"{presence_line}"
                    )
            explicit_effort = str((context or {}).get("effort") or "").strip().lower()
            is_voice_call = str((context or {}).get("reply_form") or "").strip().lower() == "voice_call"
            if is_voice_call and explicit_effort != "deep":
                eff_depth = "fast"
            else:
                eff_depth = explicit_effort if (depth == "auto" and explicit_effort in ("fast", "deep")) else depth
            use_deep = eff_depth != "fast"
            bridge_ctx: dict[str, Any] = {
                **(context or {}),
                **({"focus_context":focus_ctx} if focus_ctx else {}),
                "job": job,
                "trigger": trigger,
                "thread_id": thread_id,
                "depth": eff_depth,
                "use_deep": use_deep,
                **({"space_presence": presence_snap} if presence_snap else {}),
            }
            attr = await persona_runtime.resolve_attribution_for_thread(
                conn,
                chat_thread_id=(context or {}).get("chat_thread_id") if isinstance((context or {}).get("chat_thread_id"), int) else None,
                explicit_persona_id=(context or {}).get("persona_id"),
                explicit_message_id=(context or {}).get("origin_message_id") if isinstance((context or {}).get("origin_message_id"), int) else None,
            )
            is_persona_turn = attr["persona_id"] != persona_runtime.PRIMARY_PERSONA_ID
            recent_lane = "off"
            if not is_persona_turn:
                context, recent_lane = await cognition_recent.prepare_recent_lane(conn, context, settings=self.settings, trigger=trigger)
                if isinstance(context, dict):
                    if context.get("no_observe"):
                        bridge_ctx["no_observe"] = True
                    if context.get("main_thread") is False:
                        bridge_ctx["main_thread"] = False
            # 全局测试会话记忆隔离：显式 no_observe / 探针话术 / 非主对话测试标题或祖先 no_observe 统一打标
            eff_no_observe = bool((context or {}).get("no_observe")) or daytalk.is_probe(text)
            is_main_thr = bool((context or {}).get("main_thread"))
            if not eff_no_observe and not is_main_thr:
                ct_id = (context or {}).get("chat_thread_id")
                if isinstance(ct_id, int):
                    t_row = await conn.fetchrow("SELECT title, pin_key FROM chat_threads WHERE id = $1", ct_id)
                    if t_row is not None and t_row["pin_key"] != "main" and t_row["title"]:
                        if daytalk.is_probe_label(self.sealer.open(t_row["title"])):
                            eff_no_observe = True
                if not eff_no_observe and anc_rows:
                    for a_row in anc_rows:
                        raw_ac = a_row.get("request_context")
                        if not raw_ac:
                            continue
                        try:
                            parsed_ac = json.loads(self.sealer.open(raw_ac))
                            if isinstance(parsed_ac, dict) and parsed_ac.get("no_observe") is True:
                                eff_no_observe = True
                                break
                        except Exception:  # noqa: BLE001
                            continue
            if eff_no_observe:
                context = {**(context or {}), "no_observe": True}
                bridge_ctx["no_observe"] = True
            built = None
            if trigger == "owner" and job in ("ask", "intake", "mentor") and not is_persona_turn:
                try:
                    cb_mode = (await context_builder.get_mode(conn)).strip().lower()
                    # shadow 模式不向提示词注入任何内容，不再在用户发消息入队前白白同步阻塞 2.5s
                    if cb_mode == "inject":
                        built = await context_builder.build_for_user_chat(
                            conn, self.sealer, user_text=text, settings=self.settings,
                            chat_scope=active_scope if isinstance(active_scope, dict) else None,
                            focus_context=focus_ctx if isinstance(focus_ctx, dict) else None,
                            scope=str((context or {}).get("scope") or ""),
                            trigger=trigger, today_d=self.today_fn(), mode=cb_mode,
                        )
                        if not eff_no_observe:
                            await context_builder.record_run(conn, built)
                        bridge_ctx["memory_pack_plan"] = built.plan()
                        bridge_ctx["memory_pack_meta"] = built.meta()
                        if sealed := context_builder.seal_inject_pack(self.sealer, built.pack_for_inject()):
                            bridge_ctx["memory_pack_sealed"] = sealed
                except Exception:  # noqa: BLE001
                    log.warning("context_builder 降级跳过", exc_info=True)
            if recent_lane != "off" and not is_persona_turn:
                try:
                    pack = built.pack_for_inject() if built is not None else None
                    prior = cognition_recent.quotes_from_history(await self._history(conn, thread_id, max_turns=6))
                    await cognition_recent.attach_recent_block(
                        bridge_ctx, lane=recent_lane, user_text=text, prior_quotes=prior,
                        jobs=[],  # live_runs 仅含在途聊天字典而非异步结束态后台流，待数据源对齐后再挂 bg:
                        excerpts=cognition_recent.portrait_excerpts(pack),
                    )
                except Exception:  # noqa: BLE001
                    log.warning("近期认知块降级跳过", exc_info=True)
            eff_chat_msg_id = chat_message_id if isinstance(chat_message_id, int) else (context or {}).get("chat_message_id")
            async with conn.transaction():
                if isinstance(eff_chat_msg_id, int):
                    msg_row = await conn.fetchrow(
                        "SELECT status, run_id FROM chat_messages WHERE id=$1 FOR UPDATE",
                        eff_chat_msg_id,
                    )
                    if msg_row is None or msg_row["status"] != "streaming" or msg_row["run_id"] is not None:
                        raise ChatMessageStoppedError("该条回复已停止或已绑定执行轮次")
                run_id = await conn.fetchval(
                    """INSERT INTO butler_runs(
                           job, trigger, model, input, thread_id, request_context,
                           persona_id, origin_thread_id, origin_message_id
                       ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9) RETURNING id""",
                    job, trigger, "hermes-nijika",
                    self.sealer.seal(text) if text else "",
                    thread_id,
                    self.sealer.seal(json.dumps(context or {}, ensure_ascii=False)),
                    attr["persona_id"],
                    attr["origin_thread_id"],
                    attr["origin_message_id"],
                )
                item_ref = (context or {}).get("replied_item_id")
                if isinstance(item_ref, int):
                    await conn.execute("INSERT INTO butler_chat_items(run_id, item_id) VALUES ($1, $2) ON CONFLICT DO NOTHING", run_id, item_ref)
                # Reuse the exact ancestry already checked above, including its 2000-turn cap.
                bridge_ctx["conversation_root"] = int(anc_rows[-1]["id"]) if thread_id is not None else run_id
                if is_persona_turn:
                    bridge_ctx["persona_id"] = attr["persona_id"]
                    if attr["origin_thread_id"] is not None:
                        bridge_ctx["origin_thread_id"] = attr["origin_thread_id"]
                    if attr["origin_message_id"] is not None:
                        bridge_ctx["origin_message_id"] = attr["origin_message_id"]
                recent = await self._history(conn, thread_id, max_turns=8) if thread_id is not None else []
                eff_persist = not (eff_no_observe and is_main_thr)
                bridge_task_id = await nijika_bridge.enqueue_task(
                    conn, self.sealer, task_kind="user_chat", prompt=base_prompt,
                    sender=trigger, priority="urgent" if trigger == "owner" else "high",
                    run_id=run_id, job=job, context=bridge_ctx, persist_history=eff_persist, delivered=delivered, ancestors=recent,
                )
                if verified_consent is not None:
                    await relayed_consent.bind_origin_refs(conn, consent_public_id=verified_consent["consent_id"], run_id=run_id, task_id=bridge_task_id)
                    await relayed_consent.record_use(
                        conn, self.sealer, consent_public_id=verified_consent["consent_id"],
                        action_kind="turn_authorized", target_ref=f"run:{run_id}",
                        matter=verified_consent.get("matter") or text[:200],
                        run_id=run_id, task_id=bridge_task_id, actor=trigger, outcome="started",
                    )
                if isinstance(eff_chat_msg_id, int):
                    await conn.execute(
                        "UPDATE chat_messages SET run_id=$2 WHERE id=$1 AND status='streaming' AND run_id IS NULL",
                        eff_chat_msg_id, run_id,
                    )
                    await conn.execute(
                        "UPDATE task_turns SET run_id=$2 WHERE assistant_message_id=$1 AND run_id IS NULL",
                        eff_chat_msg_id, run_id,
                    )
            self.live_runs[run_id] = {"phase": "thinking", "steps": 0, "active_tool": None, "tool_log": [], "partial_text": ""}
            nijika_bridge.notify_inbox_wakeup()
        return run_id, cfg, bridge_task_id

    async def _generate_chat_title(self, root_id: int, user_text: str, assistant_text: str = "") -> None:
        try:
            await chat_title.generate_and_store(
                self.pool, self.sealer, root_id, user_text,
                assistant_text=assistant_text, transport=self.transport, brain=self,
            )
        except Exception:  # noqa: BLE001
            log.exception("chat title generate failed for root %s", root_id)

    def _kick_chat_title(self, root_id: int, user_text: str, assistant_text: str = "") -> None:
        if self.spawn is not None:
            self.spawn(self._generate_chat_title, root_id, user_text, assistant_text)
        else:
            asyncio.create_task(self._generate_chat_title(root_id, user_text, assistant_text))

    def _should_title_root(self, job: str, trigger: str, text: str, thread_id: int | None) -> bool:
        return (
            thread_id is None
            and trigger == "owner"
            and job in ("ask", "intake", "mentor")
            and bool(str(text or "").strip())
        )

    supports_chat_message_bind = True

    async def start(
        self, job: str, trigger: str, text: str = "", thread_id: int | None = None,
        depth: str = "auto", context: dict | None = None, *, delivered: list[dict] | None = None,
        chat_message_id: int | None = None,
    ) -> int:
        run_id, _cfg, _bridge_task_id = await self._begin_full(
            job, trigger, text, thread_id, depth, context, delivered=delivered, chat_message_id=chat_message_id
        )
        if self._should_title_root(job, trigger, text, thread_id):
            self._kick_chat_title(run_id, str(text).strip())
        return run_id

    async def run(
        self, job: str, trigger: str, text: str = "", thread_id: int | None = None,
        depth: str = "auto", context: dict | None = None,
    ) -> int:
        run_id, _cfg, bridge_task_id = await self._begin_full(job, trigger, text, thread_id, depth, context)
        title_after = self._should_title_root(job, trigger, text, thread_id)
        if title_after and self.spawn is not None:
            self._kick_chat_title(run_id, str(text).strip())
        if bridge_task_id is not None:
            await nijika_bridge.wait_for_task_done(self.pool, bridge_task_id, timeout=86400.0)
        if title_after and self.spawn is None:
            await self._generate_chat_title(run_id, str(text).strip())
        return run_id

    async def result(self, run_id: int) -> dict[str, Any] | None:
        async with self.pool.acquire() as conn:
            r = await conn.fetchrow(
                "SELECT id, job, trigger, model, status, steps, tokens_in, tokens_out, summary, detail, error, input, transcript, thread_id, request_context, started_at, finished_at FROM butler_runs WHERE id=$1",
                run_id,
            )
            if r is None:
                return None
            its = await confirm_cards.recent(conn, self.sealer, self.today_fn(), run_id=run_id)
            attached = await attachments.describe(conn, self.sealer, r["request_context"])
        raw_in = self.sealer.open(r["input"]) if r["input"] else ""
        cleaned = clean_chat_input(raw_in, r["job"])
        req_ctx_dict: dict[str, Any] = {}
        if r["request_context"]:
            try:
                req_ctx_dict = json.loads(self.sealer.open(r["request_context"]) or "{}")
            except ValueError:
                req_ctx_dict = {}
        live = self.live_runs.get(run_id) if r["status"] == "running" else None
        if live is not None:
            tool_log = list(live.get("tool_log") or [])
            live_step = max(int(r["steps"] or 0), int(live.get("steps") or 0))
            live_payload: dict[str, Any] | None = {
                "phase": live.get("phase", "thinking"),
                "active_tool": live.get("active_tool"),
                "partial_text": visible_reply(live.get("partial_text", ""), streaming=True),
                "thinking": str(live.get("thinking") or ""),
                "said": str(live.get("said") or ""),
                "beats": list(live.get("beats") or []),
                "steps": live_step,
            }
            inline_cards = list(live.get("inline_cards") or req_ctx_dict.get("inline_cards") or [])
            thinking_text = str(live.get("thinking") or req_ctx_dict.get("thinking") or "")
        else:
            raw_tx = self.sealer.open(r["transcript"]) if r["transcript"] else ""
            tool_log = extract_tool_log(raw_tx) if raw_tx else []
            live_step = int(r["steps"] or 0)
            live_payload = None
            inline_cards = list(req_ctx_dict.get("inline_cards") or [])
            thinking_text = str(req_ctx_dict.get("thinking") or "")
        thread_title = ""
        root_for_title = r["id"] if r["thread_id"] is None else None
        if root_for_title is not None:
            thread_title = self.generated_titles.get(root_for_title) or ""
            if not thread_title:
                async with self.pool.acquire() as conn:
                    thread_title = await chat_title.existing_title(conn, self.sealer, root_for_title)
                if thread_title:
                    self.generated_titles[root_for_title] = thread_title
        return {
            "id": r["id"],
            "attachments": attached,
            "job": r["job"],
            "label": JOBS[r["job"]].label if r["job"] in JOBS else r["job"],
            "trigger": r["trigger"],
            "model": r["model"],
            "status": r["status"],
            "steps": live_step,
            "tokens_in": r["tokens_in"],
            "tokens_out": r["tokens_out"],
            "answer": visible_reply(self.sealer.open(r["summary"])) if r["summary"] else (live_payload["partial_text"] if live_payload else ""),
            "detail": self.sealer.open(r["detail"]) if r["detail"] else "",
            "error": r["error"],
            "input": raw_in,
            "display_input": cleaned["display_input"],
            "context_question": cleaned["context_question"],
            "context_area": cleaned["context_area"],
            "thread_id": r["thread_id"],
            "thread_title": thread_title,
            "tool_log": tool_log,
            "live": live_payload,
            "thinking": thinking_text,
            "started_at": r["started_at"].isoformat(),
            "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None,
            "items": its,
            "inline_cards": inline_cards,
        }


Brain = ChatBridgeRuntime
bridge_lease.bind_t3_reaper(t3_chat_bridge.reap_orphaned_t3_watch_tasks)
domain_registry.register_persona_prompt(lambda: "\n".join(PERSONA))
