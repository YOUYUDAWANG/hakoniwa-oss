"""人生轨迹：按时间和领域汇集可追溯记录，不凭分类或记录数量推断因果与动机。"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import asyncpg

from . import domains
from .nenrin import NenrinClient
from .seal import Sealer

MOOD_LABELS = ("", "很差", "不太好", "一般", "不错", "很好")

# 把各种分类/项目名归一到人生主线领域，方便把经历、结论、决定和目标对齐在同一张卡片里
AREA_MAP = {
    "学习": "学习与成长",
    "学业": "学习与成长",
    "教育": "学习与成长",
    "科研": "学习与成长",
    "工作": "工作与事业",
    "目标": "工作与事业",
    "综合": "工作与事业",
    "职业": "工作与事业",
    "生意": "工作与事业",
    "创业": "工作与事业",
    "公司": "工作与事业",
    "项目": "工作与事业",
    "健康": "身心健康",
    "运动": "身心健康",
    "医疗": "身心健康",
    "钱": "财务与资产",
    "财务": "财务与资产",
    "投资": "财务与资产",
    "消费": "财务与资产",
    "人际": "关系与联结",
    "人": "关系与联结",
    "感情": "关系与联结",
    "家庭": "关系与联结",
    "家人": "关系与联结",
    "伴侣": "关系与联结",
    "朋友": "关系与联结",
    "合伙人": "关系与联结",
    "老师": "关系与联结",
    "生活": "生活与体验",
    "经历": "生活与体验",
    "旅行": "生活与体验",
    "搬家": "生活与体验",
    "居住": "生活与体验",
    "里程碑": "人生里程碑",
    "转折": "人生里程碑",
}


def normalize_area(raw: str | None, fallback: str = "生活与体验") -> str:
    if not raw:
        return fallback
    t = raw.strip()
    if t in AREA_MAP:
        return AREA_MAP[t]
    for k, v in AREA_MAP.items():
        if len(k) > 1 and k in t:
            return v
    return fallback


def _first_line(text: str | None, max_len: int = 72) -> str:
    s = (text or "").strip().split("\n")[0].strip()
    return (s[:max_len] + "…") if len(s) > max_len else s


async def build(pool: asyncpg.Pool, nenrin: NenrinClient, sealer: Sealer, d: date, sealed: bool) -> dict[str, Any]:
    """合成人生轨迹：
    - summary：总体刻度统计
    - stream / years：跨领域统一时间流（经历、决定、认知结论、日记、目标进展、重要往来）按年份聚合
    - threads：按人生领域串联「过往经历 → 认知原则 → 当前目标与近 30 天行动」
    - insights：记录覆盖与近期心境提示；不是行为或动机诊断"""
    since_30d = d - timedelta(days=30)

    # 1. 年轮里的关键决定（decision）
    warnings: list[str] = []
    try:
        # 只要用户本人的决定：agent 报告、本轮验证记录也是 decision 类，但不是「你做的决定」，
        # 原来一并进了回忆时间线（2026-11-09 线上 220 条里 58 条是 agent 写的）
        raw_decisions = [f for f in await nenrin.facts(["decision"], limit=300) if f.get("source_kind", "user_decision") == "user_decision"][:120]
    except Exception:  # noqa: BLE001
        raw_decisions = []
        warnings.append("年轮决定暂时读取失败，轨迹材料不完整")

    async with pool.acquire() as conn:
        ev_rows = await conn.fetch("SELECT * FROM life_events ORDER BY on_date DESC, id DESC LIMIT 300")
        events = [domains._row(domains.COLLECTIONS["life_events"], r, sealer) for r in ev_rows]  # noqa: SLF001

        goals = await domains.goals_digest(conn, d)
        all_goal_rows = await conn.fetch("SELECT * FROM goals ORDER BY status = '进行中' DESC, target_date NULLS LAST, id DESC LIMIT 200")
        all_goals = [domains._row(domains.COLLECTIONS["goals"], r, sealer) for r in all_goal_rows]  # noqa: SLF001
        goal_by_id = {g["id"]: g for g in all_goals}
        excluded = {r["id"]: set(r["excluded_event_ids"]) for r in all_goal_rows}

        log_rows = await conn.fetch("SELECT * FROM goal_logs ORDER BY on_date DESC, id DESC LIMIT 200")
        goal_logs = [domains._row(domains.COLLECTIONS["goal_logs"], r, sealer) for r in log_rows]  # noqa: SLF001

        journals: list[dict[str, Any]] = []
        conclusions: list[dict[str, Any]] = []
        interactions: list[dict[str, Any]] = []
        people_by_id: dict[int, dict[str, Any]] = {}
        if sealed:
            j_rows = await conn.fetch("SELECT * FROM journal ORDER BY on_date DESC, id DESC LIMIT 120")
            journals = [domains._row(domains.COLLECTIONS["journal"], r, sealer) for r in j_rows]  # noqa: SLF001
            c_rows = await conn.fetch("SELECT * FROM conclusions ORDER BY on_date DESC, id DESC LIMIT 120")
            conclusions = [domains._row(domains.COLLECTIONS["conclusions"], r, sealer) for r in c_rows]  # noqa: SLF001
            p_rows = await conn.fetch("SELECT * FROM people WHERE NOT archived")
            people_by_id = {r["id"]: domains._row(domains.COLLECTIONS["people"], r, sealer) for r in p_rows}  # noqa: SLF001
            i_rows = await conn.fetch("SELECT * FROM interactions ORDER BY on_date DESC, id DESC LIMIT 120")
            interactions = [domains._row(domains.COLLECTIONS["interactions"], r, sealer) for r in i_rows]  # noqa: SLF001

    stream: list[dict[str, Any]] = []

    # 经历节点
    for e in events:
        area = normalize_area(e.get("kind"), "生活与体验")
        stream.append({
            "uid": f"event:{e['id']}",
            "type": "event",
            "badge": "经历",
            "on_date": e["on_date"],
            "end_date": e.get("end_date"),
            "title": e["title"],
            "subtitle": " · ".join(x for x in [e.get("kind"), e.get("place"), f"与 {e['people']}" if e.get("people") else ""] if x),
            "detail": e.get("detail") or "",
            "area": area,
            "collection": "life_events",
            "raw_id": e["id"],
        })

    # 认知结论节点
    for c in conclusions:
        area = normalize_area(c.get("domain"), "工作与事业")
        stream.append({
            "uid": f"conclusion:{c['id']}",
            "type": "conclusion",
            "badge": "认知",
            "on_date": c["on_date"],
            "title": c["title"],
            "subtitle": f"领域结论 · {c.get('domain') or '未分类'}",
            "detail": c.get("body") or "",
            "area": area,
            "collection": "conclusions",
            "raw_id": c["id"],
        })

    # 私密日记节点
    for j in journals:
        mood_val = j.get("mood")
        mood_txt = MOOD_LABELS[mood_val] if isinstance(mood_val, int) and 1 <= mood_val <= 5 else ""
        stream.append({
            "uid": f"journal:{j['id']}",
            "type": "journal",
            "badge": "随笔",
            "on_date": j["on_date"],
            "title": _first_line(j.get("body"), 64),
            "subtitle": " · ".join(x for x in [f"心情：{mood_txt}" if mood_txt else "", j.get("tags") or ""] if x),
            "detail": j.get("body") or "",
            "mood": mood_val,
            "area": normalize_area(j.get("tags"), "生活与体验"),
            "collection": "journal",
            "raw_id": j["id"],
        })

    # 年轮关键决定节点
    for f in raw_decisions:
        ev_date = str(f.get("evidence_date") or "")[:10]
        if not ev_date:
            continue
        proj = f.get("project") or ""
        stream.append({
            "uid": f"decision:{f['id']}",
            "type": "decision",
            "badge": "决定",
            "on_date": ev_date,
            "title": _first_line(f.get("text"), 68),
            "subtitle": f"{proj} · 你定的" if proj else "你定的",
            "detail": f.get("text") or "",
            "area": normalize_area(proj, "未归类"),
            "fact_id": f["id"],
        })

    # 目标推进节点
    for l in goal_logs:
        g = goal_by_id.get(l["goal_id"]) or {}
        g_title = g.get("title") or f"目标 #{l['goal_id']}"
        amt_str = f"{l['amount']}{l.get('unit') or ''}" if l.get("amount") is not None else ""
        stream.append({
            "uid": f"goal_log:{l['id']}",
            "type": "goal_log",
            "badge": "进展",
            "on_date": l["on_date"],
            "title": f"{g_title}：{_first_line(l.get('note') or amt_str or '记录进展', 64)}",
            "subtitle": " · ".join(x for x in [g.get("area") or "目标", amt_str] if x),
            "detail": l.get("note") or "",
            "area": normalize_area(g.get("area"), "学习与成长"),
            "collection": "goal_logs",
            "raw_id": l["id"],
            "goal_id": l["goal_id"],
        })

    # 重要往来节点
    for i in interactions:
        p = people_by_id.get(i["person_id"]) or {}
        p_name = p.get("name") or f"联系人 #{i['person_id']}"
        stream.append({
            "uid": f"interaction:{i['id']}",
            "type": "interaction",
            "badge": "往来",
            "on_date": i["on_date"],
            "title": f"与 {p_name}：{ _first_line(i.get('summary'), 52) }",
            "subtitle": " · ".join(x for x in [i.get("kind") or "往来", p.get("relation") or ""] if x),
            "detail": i.get("summary") or "",
            "area": "关系与联结",
            "collection": "interactions",
            "raw_id": i["id"],
            "person_id": i["person_id"],
        })

    TYPE_PRIORITY = {"event": 0, "conclusion": 1, "decision": 2, "journal": 3, "goal_log": 4, "interaction": 5}
    stream.sort(key=lambda x: (x["on_date"], -TYPE_PRIORITY.get(x["type"], 9)), reverse=True)

    # 2. 按年份分章
    years_map: dict[str, dict[str, Any]] = {}
    for item in stream:
        y = (item["on_date"] or "")[:4] or "未知"
        bucket = years_map.setdefault(y, {
            "year": y,
            "counts": {"event": 0, "conclusion": 0, "decision": 0, "journal": 0, "goal_log": 0, "interaction": 0},
            "items": [],
        })
        bucket["counts"][item["type"]] = bucket["counts"].get(item["type"], 0) + 1
        bucket["items"].append(item)
    years = sorted(years_map.values(), key=lambda b: b["year"], reverse=True)

    # 3. 按人生领域串联「过去经历 → 认知原则 → 当下目标与近 30 天行动」
    threads_map: dict[str, dict[str, Any]] = {}

    def ensure_thread(area_name: str) -> dict[str, Any]:
        return threads_map.setdefault(area_name, {
            "area": area_name,
            "relationship": "same_area_only",
            "past_events": [],
            "principles": [],
            "active_goals": [],
            "completed_goals": [],
            "paused_goals": [],
            "actions_30d": 0,
        })

    for e in events:
        t = ensure_thread(normalize_area(e.get("kind"), "生活与体验"))
        if len(t["past_events"]) < 5:
            t["past_events"].append({"id": e["id"], "collection": "life_events", "on_date": e["on_date"], "title": e["title"], "kind": e.get("kind") or ""})
        if since_30d.isoformat() <= e["on_date"] <= d.isoformat():
            t["actions_30d"] += 1

    for c in conclusions:
        t = ensure_thread(normalize_area(c.get("domain"), "工作与事业"))
        if len(t["principles"]) < 5:
            t["principles"].append({"id": c["id"], "collection": "conclusions", "on_date": c["on_date"], "title": c["title"], "body": c.get("body") or "", "domain": c.get("domain") or ""})

    digest_by_id = {g["id"]: g for g in goals}
    for g in all_goals:
        t = ensure_thread(normalize_area(g.get("area"), "学习与成长"))
        if g.get("status") == "进行中":
            dg = digest_by_id.get(g["id"]) or {}
            t["active_goals"].append({
                "id": g["id"],
                "title": g["title"],
                "progress": g.get("progress") or 0,
                "target_date": g.get("target_date"),
                "why": g.get("why") or "",
                "measure": g.get("measure") or "",
                "stuck": dg.get("stuck", False),
                "late": dg.get("late", False),
                "week_logs": dg.get("week_logs", 0),
                "days_quiet": dg.get("days_quiet"),
                "suggested_event_ids": [e["id"] for e in t["past_events"] if e["id"] not in excluded[g["id"]]],
            })
        elif g.get("status") == "暂停":
            t["paused_goals"].append({"id": g["id"], "title": g["title"]})
        elif g.get("status") == domains.GOAL_DONE:
            t["completed_goals"].append({"id": g["id"], "title": g["title"], "progress": g.get("progress") or 100})

    for l in goal_logs:
        if since_30d.isoformat() <= l["on_date"] <= d.isoformat():
            g = goal_by_id.get(l["goal_id"]) or {}
            t = ensure_thread(normalize_area(g.get("area"), "学习与成长"))
            t["actions_30d"] += 1

    for i in interactions:
        if since_30d.isoformat() <= i["on_date"] <= d.isoformat():
            ensure_thread("关系与联结")["actions_30d"] += 1

    for t in threads_map.values():
        # 领域共用的建议不能把某个目标已纠正的关联重新并排呈现；原经历仍在年份时间线。
        hidden = set().union(*(excluded[g["id"]] for g in t["active_goals"] + t["paused_goals"]))
        t["past_events"] = [e for e in t["past_events"] if e["id"] not in hidden]
    threads = sorted(
        threads_map.values(),
        key=lambda t: (len(t["active_goals"]) == 0, -len(t["active_goals"]), -len(t["principles"]), -len(t["past_events"])),
    )

    # 4. 知行对照洞察（Insights）
    insights: list[dict[str, Any]] = []
    for t in threads:
        # a) 有进行中目标但近 30 天该领域零行动
        if t["active_goals"] and t["actions_30d"] == 0:
            g_names = "、".join(f"「{g['title']}」" for g in t["active_goals"][:3])
            insights.append({
                "kind": "record_gap",
                "severity": "info",
                "area": t["area"],
                "title": f"在「{t['area']}」立了目标 {g_names}，但近 30 天没有任何行动或经历记录",
                "detail": "这里只能确认没有相关记录，不能判断是否实际行动。先核对已有进展和当前优先级。",
                "action_label": "去目标页记一笔",
                "href": "#/goals",
            })
        # b) 近 30 天高频投入（>=3 次）但该领域从未沉淀过认知结论
        if sealed and t["actions_30d"] >= 3 and not t["principles"]:
            insights.append({
                "kind": "review_material",
                "severity": "info",
                "area": t["area"],
                "title": f"近 30 天「{t['area']}」有 {t['actions_30d']} 条活动记录，暂未收录领域结论",
                "detail": "这些记录可供复盘，不代表你没有思考或必须补写结论。",
                "action_label": "写一条领域结论",
                "href": "#/life",
            })
    # d) 心境走势洞察
    mood_journals = [j for j in journals if since_30d.isoformat() <= j["on_date"] <= d.isoformat() and isinstance(j.get("mood"), int) and 1 <= j["mood"] <= 5]
    if len(mood_journals) >= 2:
        recent_moods = [j["mood"] for j in mood_journals[:7]]
        avg_mood = round(sum(recent_moods) / len(recent_moods), 1)
        if avg_mood <= 2.5:
            insights.append({
                "kind": "mood_trend",
                "severity": "warn",
                "area": "身心健康",
                "title": f"近期 {len(recent_moods)} 篇随笔的平均心境偏低（{avg_mood}/5）",
                "detail": f"最近一篇（{mood_journals[0]['on_date']}）：{_first_line(mood_journals[0].get('body'), 90)}。状态低迷时宜做减法，先保睡眠与核心主线。",
                "action_label": "查看健康与随笔",
                "href": "#/health",
            })

    return {
        "today": d.isoformat(),
        "warnings": warnings,
        "coverage": "有上限的近期记录视图，不是完整人生档案",
        "interpretation": "仅按领域归类，不证明经历、原则与目标存在因果关系。缺少记录不等于没有行动。",
        "summary": {
            "events": len(events),
            "conclusions": len(conclusions),
            "journals": len(journals),
            "decisions": len(raw_decisions),
            "active_goals": len(goals),
            "completed_goals": sum(1 for g in all_goals if g.get("status") == domains.GOAL_DONE),
            "goal_logs": len(goal_logs),
            "interactions": len(interactions),
        },
        "insights": insights,
        "threads": threads,
        "years": years,
    }
