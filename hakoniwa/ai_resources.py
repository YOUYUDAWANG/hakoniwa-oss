"""箱庭的助手名册。岗位是候选建议，额度始终引用统一对账窗口。"""
from __future__ import annotations

from datetime import datetime, timedelta

from . import ai_benchmarks, clock, collab_letters, http_core, private_ai, quotas, status, workshop_kettu


WORK = {
    "调研": ("grok", "antigravity", "claude-code"),
    "开发": ("antigravity", "cursor", "grok", "codex", "claude-code"),
    "复核": ("grok", "claude-code", "antigravity", "codex"),
    "排障": ("codex", "claude-code", "antigravity", "grok"),
}
MAILBOX = {"chatgpt-web": "chatgpt", "muse-web": "muse"}


def profiles() -> list[dict]:
    entries = [
        ("chatgpt-web", "ChatGPT 网页版", "对话", "全局规划、研发决策、成果审查", "免费对话额度与 Codex 分开核对", "", ()),
        ("muse-web", "Meta Muse 网页版", "对话", "个人资料梳理、独立调研、体验评议", "私人助手 · 网页额度单独核对", "", ()),
        ("grokbot", "GrokBot", "机器人", "执行协调、独立实验、跟踪反馈", "Cursor 分项 · 与总额的关系待核实", "cursor", ("grok_bot",)),
        ("duet", "Claude Duet", "机器人", "方案对照、独立复核", "本人反馈额度充足 · 与 Claude Code 的关系待核实", "", ()),
        ("grok", "Grok", "工坊", "批量调研、测试、反例探索", "优先利用富余额度", "grok", ("weekly",)),
        ("antigravity", "Gemini", "工坊", "日常开发、长文分析、视觉验收", "仅显示 Antigravity 的 Gemini 额度，不适用于其他模型", "antigravity", ("gemini_5h", "gemini_weekly")),
        ("codex", "Codex", "工坊", "疑难排障、复杂实现", "为关键任务预留", "codex", ("five_hour", "weekly")),
        ("claude-code", "Claude Code", "工坊", "复杂重构、架构审查", "为关键任务预留", "claude", ("five_hour", "weekly")),
        ("cursor", "Cursor", "工坊", "局部修改、快速迭代", "总额和各模型分项分别核对", "cursor", ("total", "cursor_models", "other_models")),
        ("devin", "Devin", "工坊", "独立工程任务", "", "", ()),
    ]
    return [
        dict(id=key, name=name, channel=channel, suggested_work=work, note=note,
             provider=provider, windows=list(windows))
        for key, name, channel, work, note, provider, windows in entries
    ]


def _reading(raw, now):
    w = dict(raw)
    if w.get("resets_at") and datetime.fromisoformat(w["resets_at"]) <= now:
        w.update(remaining=None, status="past_reset", reason="已过重置点，等待新读数")
    elif w["status"] not in ("ok", "low", "exhausted"):
        w["remaining"] = None
    elif w["status"] == "exhausted":
        w["remaining"] = 0
    return w


def capacity(profile, accounts, now, aliases=()):
    """只比较同一账号的时间窗口。不同模型分项不限制 Cursor 总额。"""
    keys = set(profile["windows"])
    required = {"total"} if profile["provider"] == "cursor" and "total" in keys else keys
    rows = []
    for account in accounts:
        if account["provider"] != profile["provider"]:
            continue
        windows = []
        for raw in account["windows"]:
            if raw["window"] not in keys:
                continue
            w = _reading(raw, now)
            if w.get("unit") != "%":
                w["remaining"] = None
            windows.append(w)
        if not windows:
            continue
        valid = [w for w in windows if w["window"] in required and w.get("remaining") is not None]
        limit = min(valid, key=lambda w: (w["remaining"], w.get("resets_at") or "never"), default={})
        if limit.get("remaining") != 0 and {w["window"] for w in valid} != required:
            limit = {}
        rows.append(dict(name=account["account"], aliases=account.get("aliases", []), plan=account.get("plan"),
                         observed_at=limit.get("observed_at"), source=limit.get("source"),
                         windows=windows, remaining=limit.get("remaining"), resets_at=limit.get("resets_at")))
    # 工坊不能切换额度账号。只认唯一同名入口，不能拿别的账号的最高值派活。
    names = {s.strip().casefold() for s in aliases if s}
    matched = [r for r in rows if names.intersection(r["aliases"])
               or (not r["aliases"] and r["name"] and r["name"].strip().casefold() in names)]
    if len(matched) == 1:
        current = matched[0]
    elif len(rows) == 1 and "~" not in profile["id"] and not (
            profile["provider"] == "antigravity" and names - {"antigravity", "gemini"}):
        current = rows[0]
    else:
        current = {}
    return dict(accounts=[current] if current else rows, remaining=current.get("remaining"),
                observed_at=current.get("observed_at"), source=current.get("source"),
                account_matched=len(matched) == 1,
                resets_at=current.get("resets_at"), quota_account=current.get("name"),
                ambiguous=bool(rows and not current))


def recommend(rows, work, now, *, effort="日常", exclude="", available=None):
    choices = []
    for r in rows:
        pct = r["remaining"]
        if not r.get("ready") or pct is None or not 0 < pct <= 100:
            continue
        base = r["id"].split("~")[0]
        if base == exclude:
            continue
        scarce = pct <= float(quotas.WARN_RATIO) * 100
        if (effort == "批量" and pct < 50) or (scarce and effort != "关键" and work != "排障"):
            continue
        models = [m["id"] for m in r["models"] if base != "antigravity" or m["id"].startswith("gemini-")]
        if not models:
            continue
        # 没有个人样本时仅按候选岗位和额度安排，不把会话结束当作采纳。
        for model in models:
            scores = [s for s in r["reviews"] if s["work"] == work and s["model"] == model]
            hits = sum(s["accepted"] for s in scores)
            # 一次返工降低置信度，但不封杀原有候选；跨岗位仍需要正向证据。
            if base not in WORK[work] and not hits:
                continue
            if available is not None:
                available[r["id"]] = pct
            reset = r["resets_at"]
            soon = bool(reset and timedelta(0) < datetime.fromisoformat(reset) - now <= timedelta(hours=6) and pct >= 50)
            priority = WORK[work].index(base) if base in WORK[work] else len(WORK[work])
            # 小样本平滑；关键任务先看个人表现，批量工作优先消化快重置的余量。
            quality = (hits + 1) / (len(scores) + 2)
            if effort == "关键":
                rank = (quality, base in ("codex", "claude-code"), -priority, pct)
            elif effort == "批量":
                rank = (quality, soon, pct, -priority)
            else:
                rank = (not scarce, quality, soon and work in ("调研", "复核"), -priority, pct)
            reason = (f"同类任务采纳 {hits}/{len(scores)}" if scores else r["suggested_work"])
            if scarce:
                reason += " · 余量紧张"
            elif soon:
                reason += " · 余量充足，即将重置"
            choices.append((rank, dict(id=r["id"], model=model, reason=reason, remaining=pct,
                                       observed_at=r.get("observed_at"), source=r.get("source"),
                                       account_matched=r.get("account_matched", False),
                                       resets_at=reset, accepted=hits, samples=len(scores))))
    return max(choices, key=lambda x: x[0])[1] if choices else None


def _workshop(now, st=None):
    snap = workshop_kettu.get_snapshot() if workshop_kettu.enabled(st) else {}
    try:
        sampled = datetime.fromisoformat(snap.get("sampled_at") or "")
    except (TypeError, ValueError):
        sampled = None
    if sampled and (not sampled.tzinfo or sampled > now + timedelta(seconds=30)):
        sampled = None
    health = status.machine_state(sampled, now, stale_after=timedelta(seconds=60),
                                  source_alive=bool(snap.get("online")))
    return snap, health["online"]


async def board(conn, accounts, *, summary=False, st=None):
    now = clock.now()
    snap, online = _workshop(now, st)
    stamp = snap.get("sampled_at")
    agents = {a["id"]: a for a in snap.get("agents", [])}
    roster = {p["id"]: p for p in profiles() if not summary or p["channel"] == "工坊"}
    for key, agent in agents.items():
        if key not in roster:
            base = roster.get(key.split("~")[0], {})
            roster[key] = dict(base, id=key, channel="工坊", name=base.get("name") or agent.get("name") or key,
                               provider=base.get("provider", ""), windows=base.get("windows", []),
                               suggested_work=base.get("suggested_work", "待评测"))
    reviews = await conn.fetch(
        """SELECT session_id,agent,model,work,accepted FROM ai_resource_reviews
           WHERE updated_at >= now() - interval '90 days' ORDER BY updated_at DESC""")
    mailboxes = await private_ai.owner_mailboxes(conn) if not summary else {}
    for key, p in roster.items():
        a = agents.get(key, {})
        p.update(capacity(p, accounts, now, (a.get("name"), key.partition("~")[2])))
        if key in MAILBOX:
            p.update(mailbox=MAILBOX[key] in mailboxes, last_sent=mailboxes.get(MAILBOX[key]))
        elif key == "grokbot":
            p.update(relay=collab_letters.enabled())
        if p["channel"] != "工坊":
            continue
        if a.get("name") and a["name"] != p["name"]:
            p["name"] += " · " + a["name"]
        p["models"] = [{"id": m["id"], "name": m.get("name") or m["id"]}
                       for m in a.get("models", []) if m.get("id")]
        p["ready"] = online and a.get("status") == "ready" and bool(p["models"])
        p["reviews"] = [dict(r) for r in reviews if r["agent"] == key]
        if not summary:
            p["sessions"] = [{k: t.get(k) for k in ("thread_id", "title", "status", "model", "updated_at")}
                             for t in snap.get("threads", []) if t.get("agent") == key and not t.get("is_subagent")]
    rows = list(roster.values())
    available = {work: {} for work in WORK}
    picks = {work: recommend(rows, work, now, available=available[work]) for work in WORK}
    plans = {effort: {work: recommend(rows, work, now, effort=effort) for work in WORK}
             for effort in ("批量", "关键")}
    for work, pick in plans["关键"].items():
        if pick and work != "复核":
            pick["reviewer"] = recommend(rows, "复核", now, exclude=pick["id"].split("~")[0])
    if summary:
        gaps = {}
        for p in rows:
            if not p["ready"] or not p["provider"] or p["remaining"] is not None:
                continue
            missing = {w["status"] for a in p["accounts"] for w in a["windows"] if w["remaining"] is None}
            gaps[p["id"]] = ["ambiguous_account"] if p["ambiguous"] else sorted(missing) or ["missing_window"]
        referenced = {m["id"] for p in rows for m in p.get("models", [])}
        return dict(suggestions=picks, available=available, quota_gaps=gaps, plans=plans,
                    kettu_online=online, kettu_sampled_at=stamp,
                    public_benchmarks={k: v for k, v in ai_benchmarks.RESULTS.items() if k in referenced},
                    note="基于候选岗位、余量和近90天本人评价。建议不代表授权，独立复核仅在有价值时选用。")
    # 订阅属于账号，不因没有对应的工坊入口而消失。只给本人页面返回展示字段。
    providers = {p["provider"] for p in rows if p["provider"]}
    subscriptions = [dict(provider=a["provider"], name=a["account"], plan=a.get("plan"),
                          aliases=a.get("aliases", []),
                          windows=[_reading(w, now) for w in a["windows"]])
                     for a in accounts if a["windows"] and a["provider"] in providers]
    return dict(rows=rows, subscriptions=subscriptions, suggestions=picks, plans=plans,
                public_benchmarks=ai_benchmarks.catalog(),
                online=online, workshop_at=stamp, sampled_at=now.isoformat())


@http_core.api("write", owner_only=True)
async def review(request, who):
    data = await http_core._body(request)
    work, accepted = data.get("work"), data.get("accepted")
    if not isinstance(work, str) or work not in WORK or not isinstance(accepted, bool):
        raise ValueError("请选择任务和评价")
    snap, online = _workshop(clock.now())
    if not online:
        raise ValueError("工坊清单已过期，刷新后再评价")
    sessions = snap["threads"]
    t = next((t for t in sessions if t["thread_id"] == data.get("session_id")), None)
    if (not t or t.get("status") not in ("completed", "idle", "failed") or not t.get("agent")
            or not t.get("model") or t.get("is_subagent") or t["model"] != data.get("model")
            or t["agent"] != data.get("agent")):
        raise ValueError("会话状态或模型有变化，请刷新后核对")
    await http_core.state.pool.execute(
        """INSERT INTO ai_resource_reviews(session_id,agent,model,work,accepted,updated_by)
           VALUES ($1,$2,$3,$4,$5,$6) ON CONFLICT(session_id) DO UPDATE SET
           agent=excluded.agent,model=excluded.model,work=excluded.work,
           accepted=excluded.accepted,updated_by=excluded.updated_by,updated_at=now()""",
        t["thread_id"], t["agent"], t["model"], work, accepted, who.actor)
    return http_core._json(200, {"ok": True})


@http_core.api("write", owner_only=True)
async def letter(request, who):
    data = await http_core._body(request)
    result = await private_ai.leave_from_owner(http_core.state, who, MAILBOX.get(str(data.get("id"))),
                                               str(data.get("text") or ""), str(data.get("request_id") or ""))
    return http_core._json(200, result)


@http_core.api("sealed", owner_only=True)
async def receipt(request, who):
    letter_id = int(request.query_params.get("id") or 0)
    return http_core._json(200, await private_ai.owner_receipt(http_core.state, who, letter_id))
